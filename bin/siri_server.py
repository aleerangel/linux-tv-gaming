#!/usr/bin/env python3
"""
Servidor HTTP leve (0% CPU em repouso) para integração com a Siri (App Atalhos no iPhone).
Token secreto salvo localmente fora do Git em ~/.config/linux-tv-gaming/siri_token (0600).
"""
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import controller_hotkey  # noqa: E402
import settings  # noqa: E402

_CFG = settings.load_config()
BIND_ADDR = str(_CFG["siri"]["bind"])
PORT = int(_CFG["siri"]["port"])

TOKEN_FILE = Path.home() / ".config/linux-tv-gaming/siri_token"
STATE_FILE = Path("/tmp/game_mode_state.json")

GAME_MODE_PY = SCRIPT_DIR / "game_mode.py"
ROKU_CONTROL_PY = SCRIPT_DIR / "roku_control.py"


def get_or_create_token() -> str:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_urlsafe(12)
    TOKEN_FILE.write_text(tok + "\n", encoding="utf-8")
    os.chmod(TOKEN_FILE, 0o600)
    return tok


TOKEN = get_or_create_token()

ACTIONS: dict[str, tuple[str, list[str]]] = {
    "/tv": ("Modo Jogo na TV iniciado", [str(GAME_MODE_PY), "--tv"]),
    "/pc": ("Modo Jogo no PC iniciado", [str(GAME_MODE_PY), "--pc"]),
    "/toggle": ("Alternando Modo Jogo", [str(GAME_MODE_PY), "--controller-toggle"]),
    "/sair": ("Saindo do Modo Jogo", [str(GAME_MODE_PY), "--exit"]),
    "/tv-on": ("Ligando a TV no HDMI 1", [str(ROKU_CONTROL_PY), "pc"]),
    "/tv-off": ("Desligando a TV e restaurando PC", [str(ROKU_CONTROL_PY), "off"]),
    "/vol-up": ("Aumentando volume da TV", [str(ROKU_CONTROL_PY), "volup", "5"]),
    "/vol-down": ("Abaixando volume da TV", [str(ROKU_CONTROL_PY), "voldown", "5"]),
    "/mute": ("Alternando mudo da TV", [str(ROKU_CONTROL_PY), "mute"]),
}


def get_local_addresses() -> list[str]:
    addrs: list[str] = []
    # IP da rede local primeiro (funciona mesmo em roteadores que filtram mDNS)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        lan_ip = s.getsockname()[0]
        s.close()
        if lan_ip and lan_ip not in addrs:
            addrs.append(lan_ip)
    except Exception:
        pass

    # Hostname mDNS (.local via Avahi)
    hn = socket.gethostname()
    if hn and hn not in ("localhost", "sandbox"):
        mdns = f"{hn}.local"
        if mdns not in addrs:
            addrs.append(mdns)

    # IP do Tailscale (se ativo)
    try:
        ts = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=1.5)
        if ts.returncode == 0:
            ts_ip = ts.stdout.strip().splitlines()[0].strip()
            if ts_ip and ts_ip not in addrs:
                addrs.append(ts_ip)
    except Exception:
        pass

    return addrs or ["fedora.local"]


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        # Dual-stack: aceita tanto IPv4 (10.x / 192.168.x) quanto IPv6 (fedora.local no iPhone!)
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


class SiriWebhookHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        # Silencia logs repetitivos no journald
        return

    def _check_auth(self, query: dict[str, list[str]]) -> bool:
        q_key = (query.get("key") or [""])[0]
        auth_hdr = self.headers.get("Authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            h_key = auth_hdr[7:].strip()
        else:
            h_key = self.headers.get("X-API-Key", "").strip()

        candidate = q_key or h_key
        return bool(candidate) and hmac.compare_digest(candidate, TOKEN)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_setup_html(self) -> None:
        host = self.headers.get("Host") or f"{get_local_addresses()[0]}:{PORT}"
        rows = []
        phrases = {
            "/tv": '"Jogar na TV"',
            "/pc": '"Jogar no PC"',
            "/sair": '"Sair do jogo"',
            "/tv-on": '"Ligar a TV"',
            "/tv-off": '"Desligar a TV"',
            "/vol-up": '"Aumentar volume da TV"',
            "/vol-down": '"Abaixar volume da TV"',
            "/mute": '"Mutar a TV"',
        }
        for path, (desc, _) in ACTIONS.items():
            if path == "/toggle":
                continue
            url = f"http://{host}{path}?key={TOKEN}"
            phrase = phrases.get(path, path)
            rows.append(
                f"<div class='card'><b>{phrase}</b><small>{desc}</small>"
                f"<input id='u_{path.strip('/')}' readonly value='{url}' onclick='this.select()'/>"
                f"<button onclick=\"const i=document.getElementById('u_{path.strip('/')}');i.select();i.setSelectionRange(0,999);document.execCommand('copy');this.innerText='Copiado!'\">Copiar URL</button></div>"
            )
        html = (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Configurar Siri</title>"
            "<style>body{font-family:-apple-system,sans-serif;background:#111;color:#eee;padding:16px;max-width:520px;margin:auto}"
            ".card{background:#1e1e1e;padding:14px;border-radius:12px;margin-bottom:12px}"
            "b{display:block;font-size:17px;margin-bottom:4px}small{color:#aaa;display:block;margin-bottom:8px}"
            "input{width:100%;box-sizing:border-box;padding:8px;border-radius:8px;border:1px solid #333;background:#000;color:#0f0;font-size:12px;margin-bottom:8px}"
            "button{width:100%;padding:10px;border:0;border-radius:8px;background:#0a84ff;color:#fff;font-weight:600;font-size:15px}</style></head>"
            "<body><h2>🎙️ Atalhos da Siri</h2>"
            "<p style='color:#bbb;font-size:14px'>No app <b>Atalhos</b> do iPhone: toque em <b>+</b> &rarr; adicione <b>Obter Conteúdo de URL</b> &rarr; cole a URL abaixo e dê o nome que vai falar pra Siri:</p>"
            + "".join(rows)
            + "</body></html>"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.end_headers()
        self.wfile.write(html)

    def _handle(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if not self._check_auth(query):
            self._send_json(401, {"ok": False, "error": "Token inválido"})
            return

        route = parsed.path.rstrip("/") or "/"

        if route == "/setup":
            self._send_setup_html()
            return

        if route == "/status":
            mode = None
            if STATE_FILE.exists():
                try:
                    mode = json.loads(STATE_FILE.read_text()).get("mode")
                except Exception:
                    pass
            self._send_json(200, {"ok": True, "active": mode is not None, "mode": mode})
            return

        if route in ACTIONS:
            msg, cmd = ACTIONS[route]
            env = controller_hotkey.get_graphical_env()
            subprocess.Popen(
                cmd,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._send_json(200, {"ok": True, "message": msg})
            return

        self._send_json(404, {"ok": False, "error": f"Rota desconhecida: {route}"})

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()


def print_info() -> None:
    addrs = get_local_addresses()
    primary_host = addrs[0]
    print("=== Servidor Siri (linux-tv-gaming) ===")
    print(f"Porta: {PORT}")
    print(f"Token (local, fora do Git): {TOKEN}")
    print("\nAbra este link no Safari do seu iPhone para copiar os comandos com 1 toque:")
    for h in addrs:
        print(f"  http://{h}:{PORT}/setup?key={TOKEN}")
    print("\nOu use diretamente no app Atalhos ('Obter Conteúdo de URL'):")
    for route, (desc, _) in ACTIONS.items():
        if route == "/toggle":
            continue
        print(f"  {desc:35s} -> http://{primary_host}:{PORT}{route}?key={TOKEN}")


def main() -> None:
    if "--info" in sys.argv:
        print_info()
        return

    bind_host = "::" if BIND_ADDR in ("0.0.0.0", "::", "") else BIND_ADDR
    server = ReusableThreadingHTTPServer((bind_host, PORT), SiriWebhookHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
