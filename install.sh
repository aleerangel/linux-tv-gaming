#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DST="$HOME/.local/bin"
CONFIG_DST="$HOME/.config"
SYSTEMD_DST="$HOME/.config/systemd/user"
EXT_UUID="game-tv-mover@local"
EXT_DST="$HOME/.local/share/gnome-shell/extensions/$EXT_UUID"

echo "==> Instalando linux-tv-gaming a partir de $REPO_DIR"

mkdir -p "$BIN_DST" "$CONFIG_DST" "$SYSTEMD_DST/gnome-session.target.wants" "$(dirname "$EXT_DST")"
chmod +x "$REPO_DIR"/bin/*.py "$REPO_DIR"/bin/game_launch.sh

# 1. Links simbólicos dos scripts em ~/.local/bin
for script in game_mode.py roku_control.py x11_pin_monitor.py controller_hotkey.py siri_server.py sync_steam_launch_options.py settings.py game_launch.sh; do
    ln -sfn "$REPO_DIR/bin/$script" "$BIN_DST/$script"
done
echo "  [OK] Scripts vinculados em $BIN_DST"

# 2. Config do GameMode
ln -sfn "$REPO_DIR/config/gamemode.ini" "$CONFIG_DST/gamemode.ini"
echo "  [OK] gamemode.ini vinculado em $CONFIG_DST/gamemode.ini"

# 3. Extensão do GNOME Shell (copiada como diretório real para descoberta pelo GNOME)
rm -rf "$EXT_DST"
cp -r "$REPO_DIR/gnome-extension/$EXT_UUID" "$EXT_DST"
echo "  [OK] Extensão GNOME instalada em $EXT_DST"

# 4. Serviços systemd (atalho no controle + servidor Siri)
for svc in controller-hotkey.service siri-webhook.service; do
    ln -sfn "$REPO_DIR/config/systemd/$svc" "$SYSTEMD_DST/$svc"
    ln -sfn "../$svc" "$SYSTEMD_DST/gnome-session.target.wants/$svc"
done
if systemctl --user daemon-reload 2>/dev/null; then
    systemctl --user restart controller-hotkey.service siri-webhook.service 2>/dev/null || true
    echo "  [OK] Serviços controller-hotkey.service e siri-webhook.service ativos"
fi

# 5. Ativa extensão e atalhos de teclado F6-F10 no GNOME (se dconf/gsettings estiver acessível)
if command -v gsettings >/dev/null 2>&1 && [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]]; then
    python3 - "$BIN_DST" "$EXT_UUID" <<'PY'
import ast
import subprocess
import sys

bin_dst, ext_uuid = sys.argv[1], sys.argv[2]

def gget(schema, key):
    return subprocess.check_output(["gsettings", "get", schema, key], text=True).strip()

def gset(schema, key, val):
    subprocess.run(["gsettings", "set", schema, key, val], check=True)

# Habilita extensão na lista do GNOME Shell
raw_exts = gget("org.gnome.shell", "enabled-extensions")
exts = list(ast.literal_eval(raw_exts)) if raw_exts != "@as []" else []
if ext_uuid not in exts:
    exts.append(ext_uuid)
    gset("org.gnome.shell", "enabled-extensions", str(exts))

# Configura/atualiza atalhos F6..F10 sem apagar outros atalhos do usuário
desired = [
    ("Modo Jogo", "F6", f"{bin_dst}/game_mode.py"),
    ("Ligar TV", "F7", f"{bin_dst}/roku_control.py pc"),
    ("Desligar TV", "F8", f"{bin_dst}/roku_control.py off"),
    ("Abaixar volume TV", "F9", f"{bin_dst}/roku_control.py voldown"),
    ("Aumentar volume TV", "F10", f"{bin_dst}/roku_control.py volup"),
]

base = "org.gnome.settings-daemon.plugins.media-keys"
sub_schema = f"{base}.custom-keybinding"
raw_paths = gget(base, "custom-keybindings")
paths = list(ast.literal_eval(raw_paths)) if raw_paths != "@as []" else []

existing_by_binding = {}
for p in paths:
    try:
        b = ast.literal_eval(gget(f"{sub_schema}:{p}", "binding"))
        existing_by_binding[b] = p
    except Exception:
        pass

next_idx = 0
for name, binding, cmd in desired:
    if binding in existing_by_binding:
        target_path = existing_by_binding[binding]
    else:
        while f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom{next_idx}/" in paths:
            next_idx += 1
        target_path = f"/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom{next_idx}/"
        paths.append(target_path)
    gset(f"{sub_schema}:{target_path}", "name", repr(name))
    gset(f"{sub_schema}:{target_path}", "binding", repr(binding))
    gset(f"{sub_schema}:{target_path}", "command", repr(cmd))

gset(base, "custom-keybindings", str(paths))
PY
    echo "  [OK] Extensão GNOME e atalhos F6-F10 registrados no gsettings"
else
    echo "  [!] Sessão D-Bus não detectada: rode ./install.sh dentro do terminal do GNOME para registrar atalhos gsettings."
fi

echo ""
echo "Instalação concluída! (Se for a primeira instalação da extensão GNOME, faça logout/login uma vez)."
