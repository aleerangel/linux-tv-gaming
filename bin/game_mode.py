#!/usr/bin/env python3
import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

# Permite importar módulos do mesmo diretório
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import roku_control  # noqa: E402
import settings  # noqa: E402
import sync_steam_launch_options  # noqa: E402

_CFG = settings.load_config()

STATE_FILE = Path("/tmp/game_mode_state.json")
TV_CONNECTOR = _CFG["monitors"]["tv"]
PC_CONNECTOR = _CFG["monitors"]["pc"]
NOTEBOOK_CONNECTOR = _CFG["monitors"]["notebook"]
MENU_TIMEOUT = int(_CFG["ui"]["menu_timeout_seconds"])
PC_HDMI_PORT = _CFG["roku"]["pc_hdmi_port"]


def notify(title: str, body: str) -> None:
    subprocess.run(
        ["notify-send", title, body],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def get_show_banners() -> bool:
    res = subprocess.run(
        ["gsettings", "get", "org.gnome.desktop.notifications", "show-banners"],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        return res.stdout.strip().lower() != "false"
    return True


def set_show_banners(enabled: bool) -> None:
    val = "true" if enabled else "false"
    subprocess.run(
        ["gsettings", "set", "org.gnome.desktop.notifications", "show-banners", val],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def get_default_sink() -> str | None:
    res = subprocess.run(
        ["pactl", "get-default-sink"],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        sink = res.stdout.strip()
        return sink or None
    return None


def parse_gdctl_show() -> tuple[dict[str, str], list[dict]]:
    res = subprocess.run(["gdctl", "show"], capture_output=True, text=True)
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"Falha ao executar 'gdctl show': {res.stderr.strip()}")

    modes: dict[str, str] = {}
    logical_monitors: list[dict] = []

    section = None
    current_mon = None
    in_current_mode = False
    current_logical = None
    in_logical_monitors_list = False

    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        if line == "Monitors:":
            section = "monitors"
            continue
        if line == "Logical monitors:":
            section = "logical"
            current_mon = None
            in_current_mode = False
            continue

        if section == "monitors":
            m_conn = re.search(r"Monitor\s+(\S+)\s+\(", line)
            if m_conn:
                current_mon = m_conn.group(1)
                in_current_mode = False
                continue
            if current_mon and "Current mode" in line:
                in_current_mode = True
                continue
            if current_mon and in_current_mode:
                m_mode = re.search(r"(\d+x\d+@[\d.]+)", line)
                if m_mode:
                    modes[current_mon] = m_mode.group(1)
                    in_current_mode = False

        elif section == "logical":
            if "Logical monitor #" in line:
                if current_logical:
                    logical_monitors.append(current_logical)
                current_logical = {
                    "x": 0,
                    "y": 0,
                    "scale": "1.0",
                    "transform": "normal",
                    "primary": False,
                    "connectors": [],
                }
                in_logical_monitors_list = False
                continue

            if not current_logical:
                continue

            m_pos = re.search(r"Position:\s*\((-?\d+),\s*(-?\d+)\)", line)
            if m_pos:
                current_logical["x"] = int(m_pos.group(1))
                current_logical["y"] = int(m_pos.group(2))
                continue

            m_scale = re.search(r"Scale:\s*([\d.]+)", line)
            if m_scale:
                current_logical["scale"] = m_scale.group(1)
                continue

            m_trans = re.search(r"Transform:\s*(\S+)", line)
            if m_trans:
                current_logical["transform"] = m_trans.group(1)
                continue

            m_prim = re.search(r"Primary:\s*(yes|no)", line)
            if m_prim:
                current_logical["primary"] = m_prim.group(1) == "yes"
                continue

            if "Monitors:" in line:
                in_logical_monitors_list = True
                continue

            if in_logical_monitors_list:
                m_c = re.search(r"[└├]──(\S+)\s+\(", line)
                if m_c:
                    current_logical["connectors"].append(m_c.group(1))

    if current_logical:
        logical_monitors.append(current_logical)

    return modes, logical_monitors


def has_external_monitors(modes: dict[str, str] | None = None) -> bool:
    """Retorna True se houver qualquer monitor externo conectado (DP-* ou HDMI-*)."""
    if modes is None:
        try:
            modes, _ = parse_gdctl_show()
        except Exception:
            modes = {}

    if any(not conn.startswith("eDP-") for conn in modes):
        return True

    # Verifica também conectores físicos no DRM (cobre TV conectada no cabo HDMI mas em standby)
    drm_dir = Path("/sys/class/drm")
    if drm_dir.is_dir():
        for status_file in drm_dir.glob("card*-*/status"):
            name = status_file.parent.name
            if "-eDP-" in name or "Writeback" in name:
                continue
            try:
                if status_file.read_text().strip() == "connected":
                    return True
            except Exception:
                pass
    return False


def wait_for_connector(target_connector: str, timeout: float = 10.0) -> bool:
    """Aguarda até `timeout` segundos pelo conector aparecer ativo no `gdctl show` (ex.: TV ligando)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            modes, logical_monitors = parse_gdctl_show()
            if target_connector in modes and any(target_connector in lm["connectors"] for lm in logical_monitors):
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _build_gdctl_cmd(
    modes: dict[str, str],
    logical_monitors: list[dict],
    target_primary: str | None = None,
    normalize_edp_scale: bool = False,
) -> list[str]:
    cmd = ["gdctl", "set", "-l", "logical"]

    # Se normalizar eDP-2 de escala 1.333 (largura lógica 1920) para escala 1.0 mantendo 2560x1600@240Hz,
    # desloca em +640px os monitores à direita do eDP-2 para não sobrepor coordenadas!
    x_shift = 0
    edp_x = 0
    if normalize_edp_scale:
        for lm in logical_monitors:
            if NOTEBOOK_CONNECTOR in lm.get("connectors", []) and str(lm["scale"]) not in ("1.0", "1"):
                cur_mode = modes.get(NOTEBOOK_CONNECTOR, "")
                m_w = re.match(r"^(\d+)x", cur_mode)
                if m_w:
                    phys_w = int(m_w.group(1))
                    logical_w = round(phys_w / float(lm["scale"]))
                    x_shift = max(0, phys_w - logical_w)
                    edp_x = int(lm["x"])
                break

    for lm in logical_monitors:
        conns = lm.get("connectors", [])
        scale = str(lm["scale"])
        x_pos = int(lm["x"])

        if normalize_edp_scale:
            if NOTEBOOK_CONNECTOR in conns and scale not in ("1.0", "1"):
                scale = "1.0"
            elif x_shift > 0 and x_pos > edp_x:
                x_pos += x_shift

        cmd.extend([
            "--logical-monitor",
            "--x", str(x_pos),
            "--y", str(lm["y"]),
            "--scale", scale,
            "--transform", str(lm["transform"]),
        ])
        is_primary = (target_primary in conns) if target_primary else bool(lm.get("primary"))
        if is_primary:
            cmd.append("--primary")

        for conn in conns:
            cmd.extend(["--monitor", conn])
            if conn in modes:
                cmd.extend(["--mode", modes[conn]])
    return cmd


def apply_gaming_display_layout(target_connector: str) -> None:
    """
    Define `target_connector` como primário e normaliza escala 1.0 no eDP-2
    (evita resolução duplicada 2x no XWayland tanto na mesa quanto só no notebook).
    Só chama `gdctl set` se realmente precisar mudar algo, evitando piscar a tela à toa.
    """
    modes, logical_monitors = parse_gdctl_show()
    target_found = any(target_connector in lm["connectors"] for lm in logical_monitors)
    if not target_found:
        raise RuntimeError(f"Monitor '{target_connector}' não encontrado ativo em 'gdctl show'.")

    already_primary = any(
        lm.get("primary") and target_connector in lm.get("connectors", [])
        for lm in logical_monitors
    )
    all_scale_one = all(str(lm.get("scale")) in ("1.0", "1") for lm in logical_monitors)

    if not (already_primary and all_scale_one):
        cmd_norm = _build_gdctl_cmd(modes, logical_monitors, target_primary=target_connector, normalize_edp_scale=True)
        res = subprocess.run(cmd_norm, capture_output=True, text=True)
        if res.returncode != 0:
            cmd_orig = _build_gdctl_cmd(modes, logical_monitors, target_primary=target_connector, normalize_edp_scale=False)
            res = subprocess.run(cmd_orig, capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(f"Erro no 'gdctl set': {res.stderr.strip()}")

    subprocess.run(
        ["xrandr", "--output", target_connector, "--primary"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def restore_monitor_layout(layout: dict) -> None:
    saved_modes = dict(layout.get("modes", {}))
    saved_lms = list(layout.get("logical_monitors", []))
    if not saved_lms:
        return

    try:
        cur_modes, cur_lms = parse_gdctl_show()
    except Exception:
        cur_modes, cur_lms = saved_modes, saved_lms

    # Filtra apenas monitores que continuam conectados e inclui novos (ex.: TV ligada durante a sessão)
    merged_lms: list[dict] = []
    seen_conns: set[str] = set()

    for lm in saved_lms:
        active_conns = [c for c in lm.get("connectors", []) if c in cur_modes]
        if active_conns:
            lm_copy = dict(lm)
            lm_copy["connectors"] = active_conns
            merged_lms.append(lm_copy)
            seen_conns.update(active_conns)

    for cur_lm in cur_lms:
        extra_conns = [c for c in cur_lm.get("connectors", []) if c not in seen_conns and c in cur_modes]
        if extra_conns:
            lm_copy = dict(cur_lm)
            lm_copy["connectors"] = extra_conns
            lm_copy["primary"] = False
            merged_lms.append(lm_copy)
            seen_conns.update(extra_conns)
            for c in extra_conns:
                saved_modes.setdefault(c, cur_modes[c])

    if not merged_lms:
        return

    # Garante que haja exatamente 1 primário
    if not any(lm.get("primary") for lm in merged_lms):
        merged_lms[0]["primary"] = True

    cmd = _build_gdctl_cmd(saved_modes, merged_lms, target_primary=None, normalize_edp_scale=False)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Erro ao restaurar layout no 'gdctl set': {res.stderr.strip()}")

    for lm in merged_lms:
        if lm.get("primary") and lm.get("connectors"):
            subprocess.run(
                ["xrandr", "--output", lm["connectors"][0], "--primary"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            break


def is_steam_running() -> bool:
    return subprocess.run(
        ["pgrep", "-x", "steam"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0


def shutdown_steam_if_running() -> bool:
    if not is_steam_running():
        return False
    subprocess.run(
        ["steam", "-shutdown"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return True


def wait_steam_exit(timeout: float = 6.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_steam_running():
            return
        time.sleep(0.3)


def start_pin_daemon() -> None:
    subprocess.run(
        ["pkill", "-f", "x11_pin_monitor.py --daemon"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    pin_script = SCRIPT_DIR / "x11_pin_monitor.py"
    disp = subprocess.os.environ.get("DISPLAY", ":0")
    subprocess.Popen(
        [str(pin_script), "--daemon", disp],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def call_extension_dbus(method: str) -> None:
    subprocess.run(
        [
            "gdbus", "call", "--session",
            "--dest", "org.gnome.Shell",
            "--object-path", "/org/gnome/Shell/Extensions/GameTvMover",
            "--method", f"org.gnome.Shell.Extensions.GameTvMover.{method}",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def open_big_picture() -> None:
    subprocess.Popen(
        ["steam", "steam://open/bigpicture"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def ask_choice() -> str | None:
    res = subprocess.run(
        [
            "yad",
            "--list",
            "--title=Modo Jogo",
            "--text=<span size='x-large' weight='bold'>Onde você quer jogar?</span>\n"
            f"<span size='medium'>Use ↑/↓ e Enter para confirmar (abre na TV em {MENU_TIMEOUT}s)</span>",
            "--column=ID",
            "--column=Opção",
            "--hide-column=1",
            "--print-column=1",
            "--separator=",
            "--no-headers",
            "--width=640",
            "--height=340",
            "--borders=20",
            "--fontname=Sans 16",
            f"--timeout={MENU_TIMEOUT}",
            "--timeout-indicator=bottom",
            "--button=Confirmar:0",
            "--button=Cancelar:1",
            "--center",
            "--on-top",
            "tv", f"📺  Jogar na TV ({TV_CONNECTOR})",
            "pc", "🖥️  Jogar no PC (Monitor 34\")",
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode == 70:
        return "tv"
    if res.returncode == 0:
        choice = res.stdout.strip()
        if choice in ("tv", "pc"):
            return choice
    return None


def enter_game_mode(forced_choice: str | None = None) -> None:
    modes, logical_monitors = parse_gdctl_show()
    prev_layout = {"modes": modes, "logical_monitors": logical_monitors}
    prev_banners = get_show_banners()
    sync_steam_launch_options.sync_heroic_config()

    # Caso 1: Notebook desconectado dos monitores externos -> direto na tela do note sem perguntar
    if not has_external_monitors(modes):
        target_conn = NOTEBOOK_CONNECTOR if NOTEBOOK_CONNECTOR in modes else next(iter(modes))
        apply_gaming_display_layout(target_conn)
        STATE_FILE.write_text(json.dumps({
            "mode": "notebook",
            "prev_layout": prev_layout,
            "prev_banners": prev_banners,
        }))
        if sync_steam_launch_options.needs_sync():
            if shutdown_steam_if_running():
                wait_steam_exit(timeout=6.0)
            sync_steam_launch_options.sync_all()
        open_big_picture()
        notify("Modo Jogo", "Steam Big Picture aberto no Notebook (2560x1600 nativo).")
        set_show_banners(False)
        return

    # Caso 2: Conectado aos monitores -> usa escolha forçada (ex.: controle = TV) ou abre seleção
    choice = forced_choice or ask_choice()
    if not choice:
        return

    if choice == "pc":
        call_extension_dbus("SnapshotWindows")
        target_conn = PC_CONNECTOR if PC_CONNECTOR in modes else next(iter(modes))
        apply_gaming_display_layout(target_conn)
        STATE_FILE.write_text(json.dumps({
            "mode": "pc",
            "prev_layout": prev_layout,
            "prev_banners": prev_banners,
        }))
        start_pin_daemon()
        # Só reinicia a Steam se houver jogo recém-instalado precisando de LaunchOptions!
        if sync_steam_launch_options.needs_sync():
            if shutdown_steam_if_running():
                wait_steam_exit(timeout=6.0)
            sync_steam_launch_options.sync_all()
        open_big_picture()
        notify("Modo Jogo", "Steam Big Picture aberto no PC (3440x1440 nativo).")
        set_show_banners(False)
        return

    if choice == "tv":
        call_extension_dbus("SnapshotWindows")
        prev_sink = get_default_sink()
        need_steam_sync = sync_steam_launch_options.needs_sync()
        was_running = shutdown_steam_if_running() if need_steam_sync else False

        tv_already_detected = (
            TV_CONNECTOR in modes
            and any(TV_CONNECTOR in lm.get("connectors", []) for lm in logical_monitors)
        )

        if tv_already_detected:
            # Dispara comandos de rede da Roku TV em paralelo enquanto já abre o Big Picture!
            roku_thread = threading.Thread(
                target=roku_control.turn_on_and_switch,
                args=(PC_HDMI_PORT, True),
            )
            roku_thread.start()
        else:
            # TV estava desligada sem sinal HDMI: liga primeiro e aguarda hotplug
            roku_control.turn_on_and_switch(PC_HDMI_PORT, set_tv_audio=True)
            wait_for_connector(TV_CONNECTOR, timeout=10.0)
            roku_thread = None

        apply_gaming_display_layout(TV_CONNECTOR)

        STATE_FILE.write_text(json.dumps({
            "mode": "tv",
            "prev_layout": prev_layout,
            "prev_sink": prev_sink,
            "prev_banners": prev_banners,
        }))
        start_pin_daemon()

        if need_steam_sync:
            if was_running:
                wait_steam_exit(timeout=6.0)
            sync_steam_launch_options.sync_all()

        open_big_picture()
        notify("Modo Jogo", "Modo TV ativado (HDMI-1 1920x1080 nativo + Steam Big Picture).")
        set_show_banners(False)

        if roku_thread is not None:
            roku_thread.join(timeout=8.0)


def exit_game_mode() -> None:
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        state = {}

    STATE_FILE.unlink(missing_ok=True)
    Path("/tmp/game_mode_exit_pc.stamp").write_text(str(time.time()))

    # 1. Restaura o layout dos monitores primeiro para o 34" (DP-1) já estar na posição final
    prev_layout = state.get("prev_layout")
    if prev_layout:
        try:
            restore_monitor_layout(prev_layout)
        except Exception as e:
            set_show_banners(True)
            notify("Modo Jogo", f"Aviso ao restaurar monitores: {e}")

    if state.get("mode") == "tv":
        prev_sink = state.get("prev_sink")
        roku_control.restore_or_fallback_audio(prev_sink)

    time.sleep(0.35)
    call_extension_dbus("RestoreWindows")

    # 2. Reinicia a Steam em background após restaurar a escala do eDP-2,
    # evitando que a interface desktop da Steam fique minúscula (1x dentro do XWayland 2x)
    if shutdown_steam_if_running():
        wait_steam_exit(timeout=6.0)
    subprocess.Popen(
        ["steam"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    pin_script = SCRIPT_DIR / "x11_pin_monitor.py"
    disp = subprocess.os.environ.get("DISPLAY", ":0")
    subprocess.Popen(
        [str(pin_script), "--place-steam-pc", disp],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    set_show_banners(True)

    notify("Modo Jogo", "Big Picture encerrado. Configurações restauradas.")


def _current_mode() -> str | None:
    if not STATE_FILE.exists():
        return None
    try:
        return json.loads(STATE_FILE.read_text()).get("mode")
    except Exception:
        return None


def main() -> None:
    try:
        if "--exit" in sys.argv:
            if STATE_FILE.exists():
                exit_game_mode()
            else:
                set_show_banners(True)
                subprocess.Popen(
                    ["steam", "steam://close/bigpicture"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return

        if "--tv" in sys.argv:
            cur = _current_mode()
            if cur == "tv":
                open_big_picture()
                return
            if cur is not None:
                exit_game_mode()
            enter_game_mode(forced_choice="tv")
            return

        if "--pc" in sys.argv:
            cur = _current_mode()
            if cur == "pc":
                open_big_picture()
                return
            if cur is not None:
                exit_game_mode()
            enter_game_mode(forced_choice="pc")
            return

        is_controller = "--controller-toggle" in sys.argv
        if STATE_FILE.exists():
            exit_game_mode()
        else:
            enter_game_mode(forced_choice="tv" if is_controller else None)
    except Exception as e:
        set_show_banners(True)
        Path("/tmp/game_mode.log").write_text(f"{e}\n")
        notify("Modo Jogo - Erro", str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
