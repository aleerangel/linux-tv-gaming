#!/usr/bin/env python3
"""
Daemon leve (0% CPU em repouso) que detecta controles conectados (Bluetooth/USB)
e aciona o Modo Jogo (TV por padrão, ou F6 para restaurar) ao segurar Select + Start (~0.45s).
"""
import os
import re
import select
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import settings  # noqa: E402

_CFG = settings.load_config()

EV_KEY = 0x01
# BTN_SELECT (314) + KEY_BACK (158, usado por controles Xbox via Bluetooth sem xpadneo)
SELECT_CODES = {314, 158}
# BTN_START (315)
START_CODES = {315}

HOLD_SECONDS = float(_CFG["controller"]["hold_seconds"])
COOLDOWN_SECONDS = float(_CFG["controller"]["cooldown_seconds"])
EVENT_STRUCT = struct.Struct("llHHi")  # 24 bytes em Linux 64-bit

IGNORE_NAMES = (
    "rustdesk",
    "touchpad",
    "mouse",
    "keyboard",
    "asus",
    "power button",
    "sleep button",
    "video bus",
    "hdmi",
    "lid switch",
)

GAME_MODE_SCRIPT = Path(__file__).resolve().parent / "game_mode.py"


def discover_gamepad_events() -> set[str]:
    """Lê /proc/bus/input/devices e retorna os caminhos /dev/input/eventX de controles reais."""
    devices_file = Path("/proc/bus/input/devices")
    if not devices_file.exists():
        return set()

    text = devices_file.read_text(encoding="utf-8", errors="ignore")
    found: set[str] = set()

    for block in text.split("\n\n"):
        if not block.strip():
            continue
        m_name = re.search(r'^N:\s*Name="([^"]*)"', block, re.MULTILINE)
        name = (m_name.group(1) if m_name else "").lower()
        if any(bad in name for bad in IGNORE_NAMES):
            continue

        m_handlers = re.search(r"^H:\s*Handlers=(.+)$", block, re.MULTILINE)
        if not m_handlers:
            continue
        handlers = m_handlers.group(1).split()

        # Todo controle real no Linux registra jsX + eventY
        has_js = any(h.startswith("js") for h in handlers)
        if not has_js:
            continue

        for h in handlers:
            if h.startswith("event"):
                dev_path = f"/dev/input/{h}"
                if os.path.exists(dev_path):
                    found.add(dev_path)

    return found


def get_graphical_env() -> dict[str, str]:
    """Obtém DISPLAY, XAUTHORITY e WAYLAND_DISPLAY reais da sessão gráfica ativa do GNOME."""
    uid = os.getuid()
    runtime_dir = f"/run/user/{uid}"
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime_dir}/bus")

    # 1. Importa variáveis atualizadas do systemd --user (exportadas pelo GNOME Shell após o login)
    try:
        res = subprocess.run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    if k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP"):
                        env[k] = v
    except Exception:
        pass

    # 2. Fallback direto no disco para XAUTHORITY do Mutter/XWayland
    if not env.get("XAUTHORITY") or not os.path.exists(env["XAUTHORITY"]):
        auth_files = sorted(
            Path(runtime_dir).glob(".mutter-Xwaylandauth.*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if auth_files:
            env["XAUTHORITY"] = str(auth_files[0])

    # 3. Fallback direto para DISPLAY e WAYLAND_DISPLAY
    if not env.get("DISPLAY"):
        x_socks = sorted(Path("/tmp/.X11-unix").glob("X*"))
        if x_socks:
            env["DISPLAY"] = f":{x_socks[0].name[1:]}"
        else:
            env["DISPLAY"] = ":0"

    if not env.get("WAYLAND_DISPLAY"):
        wl_socks = sorted(Path(runtime_dir).glob("wayland-*"))
        wl_socks = [p for p in wl_socks if not p.name.endswith(".lock")]
        if wl_socks:
            env["WAYLAND_DISPLAY"] = wl_socks[0].name

    return env


def trigger_toggle() -> None:
    env = get_graphical_env()
    subprocess.Popen(
        [str(GAME_MODE_SCRIPT), "--controller-toggle"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main() -> None:
    open_fds: dict[int, str] = {}
    pressed: dict[int, set[int]] = {}
    combo_since: dict[int, float | None] = {}
    combo_fired: dict[int, bool] = {}

    last_scan = 0.0
    last_trigger = 0.0

    while True:
        now = time.monotonic()

        # Reescaneia /proc/bus/input/devices a cada 3s para pegar controles ligados na hora
        if now - last_scan >= 3.0:
            last_scan = now
            desired_paths = discover_gamepad_events()
            current_paths = set(open_fds.values())

            for path in desired_paths - current_paths:
                try:
                    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                    open_fds[fd] = path
                    pressed[fd] = set()
                    combo_since[fd] = None
                    combo_fired[fd] = False
                except OSError:
                    pass

        if not open_fds:
            time.sleep(2.5)
            continue

        # Se Select+Start estiverem segurados em algum controle, acorda a cada 0.08s para checar HOLD_SECONDS
        any_holding = any(ts is not None and not combo_fired.get(fd, False) for fd, ts in combo_since.items())
        timeout = 0.08 if any_holding else 3.0

        try:
            rlist, _, _ = select.select(list(open_fds.keys()), [], [], timeout)
        except (OSError, ValueError):
            rlist = list(open_fds.keys())

        now = time.monotonic()
        dead_fds: list[int] = []

        for fd in rlist:
            try:
                data = os.read(fd, EVENT_STRUCT.size * 32)
                if not data:
                    dead_fds.append(fd)
                    continue
            except BlockingIOError:
                continue
            except OSError:
                dead_fds.append(fd)
                continue

            for offset in range(0, len(data) - (len(data) % EVENT_STRUCT.size), EVENT_STRUCT.size):
                _, _, ev_type, code, value = EVENT_STRUCT.unpack_from(data, offset)
                if ev_type != EV_KEY:
                    continue
                if code not in SELECT_CODES and code not in START_CODES:
                    continue

                if value == 1:  # Pressionado
                    pressed[fd].add(code)
                elif value == 0:  # Solto
                    pressed[fd].discard(code)

                has_select = bool(pressed[fd] & SELECT_CODES)
                has_start = bool(pressed[fd] & START_CODES)

                if has_select and has_start:
                    if combo_since[fd] is None:
                        combo_since[fd] = now
                        combo_fired[fd] = False
                else:
                    combo_since[fd] = None
                    combo_fired[fd] = False

        for fd in dead_fds:
            try:
                os.close(fd)
            except OSError:
                pass
            open_fds.pop(fd, None)
            pressed.pop(fd, None)
            combo_since.pop(fd, None)
            combo_fired.pop(fd, None)

        # Dispara assim que completar HOLD_SECONDS segurando Select + Start
        now = time.monotonic()
        for fd, ts in list(combo_since.items()):
            if ts is not None and not combo_fired.get(fd, False) and (now - ts) >= HOLD_SECONDS:
                combo_fired[fd] = True
                if (now - last_trigger) >= COOLDOWN_SECONDS:
                    last_trigger = now
                    trigger_toggle()


if __name__ == "__main__":
    main()
