#!/usr/bin/env python3
"""
Monitora janelas X11 de jogos (Proton/Wine/Nativos via SteamAppId ou WM_CLASS)
sem usar gamescope, movendo e fixando cada janela do jogo (splash + janela principal)
na TV (HDMI-1 1920x1080) ou no Monitor 34" (DP-1 3440x1440) com os 4 monitores ativos.
"""
import ctypes
import json
import os
import sys
import time
import traceback
from pathlib import Path

LOG_FILE = Path("/tmp/x11_pin.log")
STATE_FILE = Path("/tmp/game_mode_state.json")

x11 = ctypes.CDLL("/lib64/libX11.so.6")
xinerama = ctypes.CDLL("/lib64/libXinerama.so.1")


class XineramaScreenInfo(ctypes.Structure):
    _fields_ = [
        ("screen_number", ctypes.c_int),
        ("x_org", ctypes.c_short),
        ("y_org", ctypes.c_short),
        ("width", ctypes.c_short),
        ("height", ctypes.c_short),
    ]


class XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", ctypes.c_long * 5),
        ("pad", ctypes.c_long * 12),
    ]


ERROR_HANDLER_T = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_ignore_x_error = ERROR_HANDLER_T(lambda dpy, err: 0)

x11.XSetErrorHandler.argtypes = [ERROR_HANDLER_T]
x11.XSetErrorHandler.restype = ctypes.c_void_p
x11.XSetErrorHandler(_ignore_x_error)

x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
x11.XCloseDisplay.restype = ctypes.c_int
x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
x11.XDefaultRootWindow.restype = ctypes.c_ulong
x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
x11.XInternAtom.restype = ctypes.c_ulong
x11.XGetWindowProperty.argtypes = [
    ctypes.c_void_p,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_long,
    ctypes.c_long,
    ctypes.c_int,
    ctypes.c_ulong,
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.POINTER(ctypes.c_void_p),
]
x11.XGetWindowProperty.restype = ctypes.c_int
x11.XFree.argtypes = [ctypes.c_void_p]
x11.XFree.restype = ctypes.c_int
x11.XFlush.argtypes = [ctypes.c_void_p]
x11.XFlush.restype = ctypes.c_int
x11.XSendEvent.argtypes = [
    ctypes.c_void_p,
    ctypes.c_ulong,
    ctypes.c_int,
    ctypes.c_long,
    ctypes.POINTER(XClientMessageEvent),
]
x11.XSendEvent.restype = ctypes.c_int
x11.XMoveResizeWindow.argtypes = [
    ctypes.c_void_p,
    ctypes.c_ulong,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
    ctypes.c_uint,
]
x11.XMoveResizeWindow.restype = ctypes.c_int
x11.XTranslateCoordinates.argtypes = [
    ctypes.c_void_p,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_ulong),
]
x11.XTranslateCoordinates.restype = ctypes.c_int
x11.XGetGeometry.argtypes = [
    ctypes.c_void_p,
    ctypes.c_ulong,
    ctypes.POINTER(ctypes.c_ulong),
    ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_uint),
]
x11.XGetGeometry.restype = ctypes.c_int

xinerama.XineramaQueryScreens.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
xinerama.XineramaQueryScreens.restype = ctypes.POINTER(XineramaScreenInfo)

CLIENT_MESSAGE = 33
EVENT_MASK = (1 << 19) | (1 << 20)

IGNORE_CLASSES = (
    "steam",
    "steamwebhelper",
    "yad",
    "zenity",
    "ptyxis",
    "gnome-shell",
    "nautilus",
    "code",
    "firefox",
    "slack",
    "spotify",
)


def log(msg: str) -> None:
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def get_screens(dpy: int) -> list[dict]:
    count = ctypes.c_int(0)
    ptr = xinerama.XineramaQueryScreens(dpy, ctypes.byref(count))
    screens = []
    if ptr and count.value > 0:
        for i in range(count.value):
            s = ptr[i]
            screens.append({
                "idx": i,
                "screen_number": s.screen_number,
                "x": s.x_org,
                "y": s.y_org,
                "w": s.width,
                "h": s.height,
            })
        x11.XFree(ptr)
    return screens


def pick_screen(screens: list[dict], target: str) -> dict | None:
    if not screens:
        return None
    if target == "tv":
        candidates_16_9 = [
            s for s in screens
            if s["h"] > 0 and abs((s["w"] / s["h"]) - (16.0 / 9.0)) < 0.08
        ]
        if candidates_16_9:
            return max(candidates_16_9, key=lambda s: s["x"])
        return max(screens, key=lambda s: s["x"])
    else:
        ultrawides = [
            s for s in screens
            if s["h"] > 0 and (s["w"] / s["h"]) > 2.1
        ]
        if ultrawides:
            return ultrawides[0]
    return screens[0]


def get_ulong_prop(dpy: int, win: int, atom: int) -> list[int]:
    actual_type = ctypes.c_ulong()
    actual_format = ctypes.c_int()
    nitems = ctypes.c_ulong()
    bytes_after = ctypes.c_ulong()
    prop = ctypes.c_void_p()
    rc = x11.XGetWindowProperty(
        dpy, win, atom, 0, 4096, 0, 0,
        ctypes.byref(actual_type),
        ctypes.byref(actual_format),
        ctypes.byref(nitems),
        ctypes.byref(bytes_after),
        ctypes.byref(prop),
    )
    vals: list[int] = []
    if rc == 0 and prop.value and actual_format.value == 32 and nitems.value > 0:
        arr = ctypes.cast(prop, ctypes.POINTER(ctypes.c_ulong))
        vals = [arr[i] for i in range(nitems.value)]
    if prop.value:
        x11.XFree(prop)
    return vals


def get_string_prop(dpy: int, win: int, atom: int) -> str:
    actual_type = ctypes.c_ulong()
    actual_format = ctypes.c_int()
    nitems = ctypes.c_ulong()
    bytes_after = ctypes.c_ulong()
    prop = ctypes.c_void_p()
    rc = x11.XGetWindowProperty(
        dpy, win, atom, 0, 1024, 0, 0,
        ctypes.byref(actual_type),
        ctypes.byref(actual_format),
        ctypes.byref(nitems),
        ctypes.byref(bytes_after),
        ctypes.byref(prop),
    )
    res = ""
    if rc == 0 and prop.value and actual_format.value == 8 and nitems.value > 0:
        raw = ctypes.string_at(prop.value, nitems.value)
        res = raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
    if prop.value:
        x11.XFree(prop)
    return res


def send_client_msg(dpy: int, root: int, win: int, msg_atom: int, d0: int, d1: int, d2: int, d3: int, d4: int) -> None:
    ev = XClientMessageEvent()
    ev.type = CLIENT_MESSAGE
    ev.serial = 0
    ev.send_event = 1
    ev.display = dpy
    ev.window = win
    ev.message_type = msg_atom
    ev.format = 32
    ev.data[0] = d0
    ev.data[1] = d1
    ev.data[2] = d2
    ev.data[3] = d3
    ev.data[4] = d4
    x11.XSendEvent(dpy, root, 0, EVENT_MASK, ctypes.byref(ev))


def get_win_pos(dpy: int, root: int, win: int) -> tuple[int, int] | None:
    dx = ctypes.c_int(0)
    dy = ctypes.c_int(0)
    child = ctypes.c_ulong(0)
    if x11.XTranslateCoordinates(dpy, win, root, 0, 0, ctypes.byref(dx), ctypes.byref(dy), ctypes.byref(child)):
        return dx.value, dy.value
    return None


def on_target_screen(pos: tuple[int, int] | None, screen: dict) -> bool:
    if not pos:
        return False
    px, py = pos
    return (screen["x"] - 80 <= px < screen["x"] + screen["w"]) and (screen["y"] - 80 <= py < screen["y"] + screen["h"])


def pin_window_to_screen(dpy: int, root: int, win: int, screen: dict, atoms: dict[str, int]) -> None:
    idx = screen["idx"]
    win_states = set(get_ulong_prop(dpy, win, atoms["wm_state"]))
    is_fs = atoms["fs_state"] in win_states

    # 1. Define monitor de fullscreen no Mutter (_NET_WM_FULLSCREEN_MONITORS)
    send_client_msg(dpy, root, win, atoms["fs_monitors"], idx, idx, idx, idx, 2)
    if not is_fs:
        # Se for borderless/janela, move direto para as coordenadas da tela alvo
        flags = (1 << 8) | (1 << 9) | (1 << 10) | (1 << 11) | (2 << 12)
        send_client_msg(dpy, root, win, atoms["moveresize"], flags, screen["x"], screen["y"], screen["w"], screen["h"])
        x11.XMoveResizeWindow(dpy, win, screen["x"], screen["y"], screen["w"], screen["h"])
    send_client_msg(dpy, root, win, atoms["active_win"], 2, 0, 0, 0, 0)
    x11.XFlush(dpy)
    time.sleep(0.15)

    pos = get_win_pos(dpy, root, win)
    if not on_target_screen(pos, screen):
        log(f"Forçando reposicionamento de 0x{win:x} (pos={pos} -> ({screen['x']}, {screen['y']}))")
        send_client_msg(dpy, root, win, atoms["wm_state"], 0, atoms["fs_state"], 0, 2, 0)
        x11.XFlush(dpy)
        time.sleep(0.08)

        flags = (1 << 8) | (1 << 9) | (1 << 10) | (1 << 11) | (2 << 12)
        send_client_msg(dpy, root, win, atoms["moveresize"], flags, screen["x"], screen["y"], screen["w"], screen["h"])
        x11.XMoveResizeWindow(dpy, win, screen["x"], screen["y"], screen["w"], screen["h"])
        x11.XFlush(dpy)
        time.sleep(0.08)

        send_client_msg(dpy, root, win, atoms["fs_monitors"], idx, idx, idx, idx, 2)
        send_client_msg(dpy, root, win, atoms["wm_state"], 1, atoms["fs_state"], 0, 2, 0)
        send_client_msg(dpy, root, win, atoms["active_win"], 2, 0, 0, 0, 0)
        x11.XFlush(dpy)
        time.sleep(0.15)
        log(f"Nova posição de 0x{win:x}: {get_win_pos(dpy, root, win)}")


def is_game_window(
    dpy: int,
    w: int,
    initial_wins: set[int],
    target_pid: int,
    steam_appid: str,
    atoms: dict[str, int],
) -> tuple[bool, str]:
    w_cls = get_string_prop(dpy, w, atoms["wm_class"])
    cls_lower = w_cls.lower()
    pids = get_ulong_prop(dpy, w, atoms["wm_pid"])
    w_pid = pids[0] if pids else 0
    steam_game_vals = get_ulong_prop(dpy, w, atoms["steam_game"])
    steam_game_id = str(steam_game_vals[0]) if steam_game_vals else ""

    if steam_appid:
        if f"steam_app_{steam_appid}" in cls_lower or steam_game_id == steam_appid:
            return True, f"appid={steam_appid} class='{w_cls}'"

    if "steam_app_" in cls_lower or ".exe" in cls_lower:
        return True, f"game_class='{w_cls}'"

    if w_pid == target_pid and w_pid != 0:
        return True, f"pid={w_pid} class='{w_cls}'"

    if w not in initial_wins and cls_lower:
        tokens = cls_lower.split()
        if not any(tok in IGNORE_CLASSES for tok in tokens):
            return True, f"new_win class='{w_cls}'"

    return False, ""


def is_strict_game_window(dpy: int, w: int, atoms: dict[str, int]) -> tuple[bool, str]:
    """Identifica positivamente janelas de jogos (Steam Big Picture, Proton, Heroic/UMU, Wine .exe) sem afetar apps comuns."""
    w_cls = get_string_prop(dpy, w, atoms["wm_class"])
    cls_lower = w_cls.lower()
    if not cls_lower:
        return False, ""

    # Captura a janela do Steam Big Picture sem precisar reiniciar a Steam!
    if "steam" in cls_lower:
        w_name = get_string_prop(dpy, w, atoms["wm_name"]).lower()
        win_states = set(get_ulong_prop(dpy, w, atoms["wm_state"]))
        if "big picture" in w_name or (atoms["fs_state"] in win_states and "steam" in cls_lower):
            return True, f"steam_big_picture name='{w_name}'"

    tokens = cls_lower.split()
    if any(tok in IGNORE_CLASSES for tok in tokens):
        return False, ""

    steam_game_vals = get_ulong_prop(dpy, w, atoms["steam_game"])
    if steam_game_vals and steam_game_vals[0] > 0:
        return True, f"STEAM_GAME={steam_game_vals[0]} class='{w_cls}'"

    if "steam_app_" in cls_lower or ".exe" in cls_lower or "heroic" in cls_lower:
        return True, f"game_class='{w_cls}'"

    return False, ""


def run_daemon(display_name: bytes) -> None:
    """Roda enquanto /tmp/game_mode_state.json existir, cobrindo Steam + Heroic + Launchers."""
    LOG_FILE.write_text("")
    log(f"Iniciando x11_pin_monitor em modo --daemon no display {display_name.decode('utf-8', 'ignore')}")

    dpy = x11.XOpenDisplay(display_name)
    if not dpy:
        log("Falha no XOpenDisplay (daemon).")
        sys.exit(1)

    try:
        root = x11.XDefaultRootWindow(dpy)
        atoms = {
            "client_list": x11.XInternAtom(dpy, b"_NET_CLIENT_LIST", 0),
            "wm_pid": x11.XInternAtom(dpy, b"_NET_WM_PID", 0),
            "wm_class": x11.XInternAtom(dpy, b"WM_CLASS", 0),
            "wm_name": x11.XInternAtom(dpy, b"_NET_WM_NAME", 0),
            "steam_game": x11.XInternAtom(dpy, b"STEAM_GAME", 0),
            "fs_monitors": x11.XInternAtom(dpy, b"_NET_WM_FULLSCREEN_MONITORS", 0),
            "wm_state": x11.XInternAtom(dpy, b"_NET_WM_STATE", 0),
            "fs_state": x11.XInternAtom(dpy, b"_NET_WM_STATE_FULLSCREEN", 0),
            "moveresize": x11.XInternAtom(dpy, b"_NET_MOVERESIZE_WINDOW", 0),
            "active_win": x11.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0),
        }

        pinned_at: dict[int, float] = {}

        while STATE_FILE.exists():
            try:
                state = json.loads(STATE_FILE.read_text())
                target_mode = state.get("mode", "pc")
            except Exception:
                time.sleep(0.5)
                continue

            screens = get_screens(dpy)
            screen = pick_screen(screens, target_mode)
            if not screen:
                time.sleep(0.5)
                continue

            current_wins = get_ulong_prop(dpy, root, atoms["client_list"])
            now = time.time()

            for w in current_wins:
                matched, reason = is_strict_game_window(dpy, w, atoms)
                if not matched:
                    continue

                if w not in pinned_at:
                    pinned_at[w] = now
                    log(f"[daemon] Jogo detectado: 0x{w:x} ({reason}) -> tela {screen}")
                    pin_window_to_screen(dpy, root, w, screen, atoms)
                elif (now - pinned_at[w]) < 45.0:
                    pos = get_win_pos(dpy, root, w)
                    if not on_target_screen(pos, screen):
                        log(f"[daemon] Janela 0x{w:x} saiu da tela ({pos}), reaplicando...")
                        pin_window_to_screen(dpy, root, w, screen, atoms)

            time.sleep(0.4)

        log("STATE_FILE removido, encerrando daemon.")
    finally:
        x11.XCloseDisplay(dpy)


def get_win_size(dpy: int, win: int) -> tuple[int, int] | None:
    root_ret = ctypes.c_ulong(0)
    x_ret = ctypes.c_int(0)
    y_ret = ctypes.c_int(0)
    w_ret = ctypes.c_uint(0)
    h_ret = ctypes.c_uint(0)
    bw_ret = ctypes.c_uint(0)
    d_ret = ctypes.c_uint(0)
    if x11.XGetGeometry(
        dpy, win,
        ctypes.byref(root_ret),
        ctypes.byref(x_ret),
        ctypes.byref(y_ret),
        ctypes.byref(w_ret),
        ctypes.byref(h_ret),
        ctypes.byref(bw_ret),
        ctypes.byref(d_ret),
    ):
        return int(w_ret.value), int(h_ret.value)
    return None


def place_steam_on_pc(display_name: bytes) -> None:
    """
    Ao sair do Big Picture, aguarda a janela desktop da Steam aparecer/redimensionar
    e centraliza ela perfeitamente dentro do Monitor 34" (DP-1).
    """
    dpy = x11.XOpenDisplay(display_name)
    if not dpy:
        return

    try:
        root = x11.XDefaultRootWindow(dpy)
        atoms = {
            "client_list": x11.XInternAtom(dpy, b"_NET_CLIENT_LIST", 0),
            "wm_class": x11.XInternAtom(dpy, b"WM_CLASS", 0),
            "wm_name": x11.XInternAtom(dpy, b"_NET_WM_NAME", 0),
            "wm_state": x11.XInternAtom(dpy, b"_NET_WM_STATE", 0),
            "fs_state": x11.XInternAtom(dpy, b"_NET_WM_STATE_FULLSCREEN", 0),
            "max_v": x11.XInternAtom(dpy, b"_NET_WM_STATE_MAXIMIZED_VERT", 0),
            "max_h": x11.XInternAtom(dpy, b"_NET_WM_STATE_MAXIMIZED_HORZ", 0),
            "moveresize": x11.XInternAtom(dpy, b"_NET_MOVERESIZE_WINDOW", 0),
        }

        deadline = time.time() + 12.0
        placed_count = 0

        while time.time() < deadline:
            screens = get_screens(dpy)
            if len(screens) <= 1:
                return
            pc_screen = pick_screen(screens, "pc")
            if not pc_screen:
                return

            for w in get_ulong_prop(dpy, root, atoms["client_list"]):
                w_cls = get_string_prop(dpy, w, atoms["wm_class"]).lower()
                if "steam" not in w_cls.split():
                    continue
                w_name = get_string_prop(dpy, w, atoms["wm_name"]).lower()
                if "big picture" in w_name:
                    continue

                win_states = set(get_ulong_prop(dpy, w, atoms["wm_state"]))
                if atoms["fs_state"] in win_states:
                    continue

                sz = get_win_size(dpy, w)
                if not sz or sz[0] < 600 or sz[1] < 400:
                    continue

                cur_w, cur_h = sz
                max_w = int(pc_screen["w"] * 0.85)
                max_h = int(pc_screen["h"] * 0.88)
                target_w = min(cur_w, max_w)
                target_h = min(cur_h, max_h)
                target_x = pc_screen["x"] + (pc_screen["w"] - target_w) // 2
                target_y = pc_screen["y"] + (pc_screen["h"] - target_h) // 2

                pos = get_win_pos(dpy, root, w)
                already_inside = (
                    pos is not None
                    and pos[0] >= pc_screen["x"]
                    and pos[1] >= pc_screen["y"]
                    and (pos[0] + cur_w) <= (pc_screen["x"] + pc_screen["w"] + 20)
                    and (pos[1] + cur_h) <= (pc_screen["y"] + pc_screen["h"] + 20)
                )

                if not already_inside:
                    # Remove maximização antiga antes de reposicionar para o Mutter aceitar as coordenadas
                    send_client_msg(dpy, root, w, atoms["wm_state"], 0, atoms["max_v"], atoms["max_h"], 2, 0)
                    x11.XFlush(dpy)
                    time.sleep(0.05)

                    flags = (1 << 8) | (1 << 9) | (1 << 10) | (1 << 11) | (2 << 12)
                    send_client_msg(dpy, root, w, atoms["moveresize"], flags, target_x, target_y, target_w, target_h)
                    x11.XMoveResizeWindow(dpy, w, target_x, target_y, target_w, target_h)
                    x11.XFlush(dpy)
                    log(f"[steam-pc] Steam centralizada no Monitor 34: ({target_x}, {target_y}, {target_w}x{target_h})")
                    placed_count += 1

            if placed_count >= 2:
                break
            time.sleep(0.35)
    finally:
        x11.XCloseDisplay(dpy)


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--place-steam-pc":
        disp = (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("DISPLAY", ":0")).encode("utf-8")
        place_steam_on_pc(disp)
        return

    if len(sys.argv) >= 2 and sys.argv[1] == "--daemon":
        disp = (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("DISPLAY", ":0")).encode("utf-8")
        run_daemon(disp)
        return

    if len(sys.argv) < 4:
        sys.exit(1)

    display_name = sys.argv[1].encode("utf-8")
    target_pid = int(sys.argv[2])
    target_mode = sys.argv[3]
    steam_appid = sys.argv[4] if len(sys.argv) > 4 else ""

    LOG_FILE.write_text("")
    log(f"Iniciando x11_pin_monitor: display={sys.argv[1]} pid={target_pid} mode={target_mode} appid='{steam_appid}'")

    dpy = x11.XOpenDisplay(display_name)
    if not dpy:
        log("Falha no XOpenDisplay.")
        sys.exit(1)

    try:
        root = x11.XDefaultRootWindow(dpy)
        atoms = {
            "client_list": x11.XInternAtom(dpy, b"_NET_CLIENT_LIST", 0),
            "wm_pid": x11.XInternAtom(dpy, b"_NET_WM_PID", 0),
            "wm_class": x11.XInternAtom(dpy, b"WM_CLASS", 0),
            "wm_name": x11.XInternAtom(dpy, b"_NET_WM_NAME", 0),
            "steam_game": x11.XInternAtom(dpy, b"STEAM_GAME", 0),
            "fs_monitors": x11.XInternAtom(dpy, b"_NET_WM_FULLSCREEN_MONITORS", 0),
            "wm_state": x11.XInternAtom(dpy, b"_NET_WM_STATE", 0),
            "fs_state": x11.XInternAtom(dpy, b"_NET_WM_STATE_FULLSCREEN", 0),
            "moveresize": x11.XInternAtom(dpy, b"_NET_MOVERESIZE_WINDOW", 0),
            "active_win": x11.XInternAtom(dpy, b"_NET_ACTIVE_WINDOW", 0),
        }

        initial_wins = set(get_ulong_prop(dpy, root, atoms["client_list"]))
        deadline = time.time() + 120.0
        first_found_at: float | None = None
        seen_wins: set[int] = set()

        while time.time() < deadline and pid_alive(target_pid):
            # Recarrega telas a cada ciclo caso a escala tenha acabado de mudar
            screens = get_screens(dpy)
            screen = pick_screen(screens, target_mode)
            if not screen:
                time.sleep(0.25)
                continue

            for w in get_ulong_prop(dpy, root, atoms["client_list"]):
                matched, reason = is_game_window(dpy, w, initial_wins, target_pid, steam_appid, atoms)
                if not matched:
                    continue

                if w not in seen_wins:
                    seen_wins.add(w)
                    if first_found_at is None:
                        first_found_at = time.time()
                    log(f"Janela do jogo detectada: 0x{w:x} ({reason}) -> tela {screen}")
                    pin_window_to_screen(dpy, root, w, screen, atoms)
                else:
                    pos = get_win_pos(dpy, root, w)
                    if not on_target_screen(pos, screen):
                        log(f"Janela 0x{w:x} saiu da tela alvo ({pos}), reaplicando...")
                        pin_window_to_screen(dpy, root, w, screen, atoms)

            # Após encontrar a janela principal, monitora por mais 45s (cobre splash -> jogo DX12) e encerra
            if first_found_at and (time.time() - first_found_at) > 45.0:
                log("Monitoramento inicial concluído com sucesso.")
                break

            time.sleep(0.25)
    finally:
        x11.XCloseDisplay(dpy)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        log(f"ERRO FATAL:\n{traceback.format_exc()}")
        sys.exit(1)
