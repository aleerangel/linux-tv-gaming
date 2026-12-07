#!/usr/bin/env python3
import json
import re
import shutil
import subprocess
from pathlib import Path

STEAM_ROOT = Path.home() / ".local/share/Steam"
HEROIC_DIR = Path.home() / ".var/app/com.heroicgameslauncher.hgl/config/heroic"
LAUNCH_CMD = f"{Path.home() / '.local/bin/game_launch.sh'} %command%"

SKIP_PREFIXES = (
    "proton ",
    "proton-",
    "steam linux runtime",
    "steamworks common",
    "steamvr",
)


def get_library_paths() -> list[Path]:
    vdf = STEAM_ROOT / "steamapps/libraryfolders.vdf"
    paths = [STEAM_ROOT]
    if vdf.exists():
        text = vdf.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = Path(m.group(1))
            if p not in paths:
                paths.append(p)
    return paths


def get_installed_game_appids() -> dict[str, str]:
    """Retorna {appid: name} dos jogos instalados nas bibliotecas Steam."""
    games: dict[str, str] = {}
    for lib in get_library_paths():
        steamapps = lib / "steamapps"
        if not steamapps.is_dir():
            continue
        for acf in steamapps.glob("appmanifest_*.acf"):
            text = acf.read_text(encoding="utf-8", errors="ignore")
            m_id = re.search(r'"appid"\s+"(\d+)"', text)
            m_name = re.search(r'"name"\s+"([^"]+)"', text)
            if not m_id:
                continue
            appid = m_id.group(1)
            name = m_name.group(1) if m_name else ""
            if any(name.lower().startswith(p) for p in SKIP_PREFIXES):
                continue
            games[appid] = name
    return games


def _find_apps_block_range(lines: list[str]) -> tuple[int, int] | None:
    """Encontra o bloco `"apps"` dentro de Software -> Valve -> Steam (indentação 4 tabs)."""
    for idx, line in enumerate(lines):
        if line.rstrip("\r\n") == '\t\t\t\t"apps"' and idx + 1 < len(lines) and lines[idx + 1].strip() == "{":
            depth = 0
            for j in range(idx + 1, len(lines)):
                stripped = lines[j].strip()
                if stripped == "{":
                    depth += 1
                elif stripped == "}":
                    depth -= 1
                    if depth == 0:
                        return idx + 1, j
    return None


def update_localconfig(vdf_path: Path, appids: dict[str, str], dry_run: bool = False) -> list[str]:
    """
    Garante que todos os `appids` tenham `game_launch.sh` em LaunchOptions.
    Retorna a lista de appids que precisam/foram atualizados.
    """
    text = vdf_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines(keepends=True)
    block = _find_apps_block_range(lines)
    if not block:
        return []

    open_brace_idx, close_brace_idx = block
    # Mapeia blocos de appid diretos (depth 1 dentro de "apps")
    app_blocks: dict[str, tuple[int, int]] = {}
    depth = 0
    cur_appid = None
    cur_open = None

    for i in range(open_brace_idx + 1, close_brace_idx):
        stripped = lines[i].strip()
        if depth == 0:
            m_app = re.match(r'^"(\d+)"$', stripped)
            if m_app and i + 1 < close_brace_idx and lines[i + 1].strip() == "{":
                cur_appid = m_app.group(1)
                cur_open = i + 1
                continue
        if stripped == "{":
            depth += 1
        elif stripped == "}":
            depth -= 1
            if depth == 0 and cur_appid is not None and cur_open is not None:
                app_blocks[cur_appid] = (cur_open, i)
                cur_appid = None
                cur_open = None

    updated: list[str] = []
    # Aplica edições de baixo para cima para não deslocar índices
    edits: list[tuple[int, int, str]] = []

    for appid in sorted(appids.keys(), key=int):
        if appid in app_blocks:
            b_start, b_end = app_blocks[appid]
            launch_line_idx = None
            has_wrapper = False
            inner_depth = 0
            for k in range(b_start + 1, b_end):
                s = lines[k].strip()
                if s == "{":
                    inner_depth += 1
                elif s == "}":
                    inner_depth -= 1
                elif inner_depth == 0:
                    m_lo = re.match(r'^"LaunchOptions"\s+"(.*)"$', s)
                    if m_lo:
                        launch_line_idx = k
                        if "game_launch.sh" in m_lo.group(1):
                            has_wrapper = True
                        break

            if has_wrapper:
                continue

            updated.append(appid)
            if not dry_run:
                new_line = f'\t\t\t\t\t\t"LaunchOptions"\t\t"{LAUNCH_CMD}"\n'
                if launch_line_idx is not None:
                    edits.append((launch_line_idx, launch_line_idx + 1, new_line))
                else:
                    edits.append((b_end, b_end, new_line))
        else:
            updated.append(appid)
            if not dry_run:
                new_block = (
                    f'\t\t\t\t\t"{appid}"\n'
                    f'\t\t\t\t\t{{\n'
                    f'\t\t\t\t\t\t"LaunchOptions"\t\t"{LAUNCH_CMD}"\n'
                    f'\t\t\t\t\t}}\n'
                )
                edits.append((close_brace_idx, close_brace_idx, new_block))

    if not dry_run and edits:
        shutil.copy2(vdf_path, vdf_path.with_suffix(".vdf.bak"))
        edits.sort(key=lambda e: e[0], reverse=True)
        for start, end, content in edits:
            lines[start:end] = [content]
        vdf_path.write_text("".join(lines), encoding="utf-8")

    return updated


def find_localconfigs() -> list[Path]:
    return sorted(STEAM_ROOT.glob("userdata/*/config/localconfig.vdf"))


def needs_sync() -> bool:
    appids = get_installed_game_appids()
    if not appids:
        return False
    for cfg in find_localconfigs():
        if update_localconfig(cfg, appids, dry_run=True):
            return True
    return False


def sync_heroic_config() -> bool:
    """
    Garante que o Heroic (Flatpak) esconda sua janela ao ser chamado por atalho da Steam
    (`hideWindowOnProtocolLaunch: true`) e não fique salvo nas coordenadas (0,0) da tela do note.
    """
    store_cfg = HEROIC_DIR / "store/config.json"
    root_cfg = HEROIC_DIR / "config.json"
    if not store_cfg.exists() and not root_cfg.exists():
        return False

    needs_fix = False
    for p, key_root in ((store_cfg, "settings"), (root_cfg, "defaultSettings")):
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            sec = data.get(key_root, {})
            if not sec.get("hideWindowOnProtocolLaunch") or not sec.get("nvidiaPrime"):
                needs_fix = True
                break
        except Exception:
            pass

    if not needs_fix:
        return False

    # Encerra o Heroic se estiver aberto em bandeja para o Electron não sobrescrever o JSON ao sair
    subprocess.run(
        ["flatpak", "kill", "com.heroicgameslauncher.hgl"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    for p, key_root in ((store_cfg, "settings"), (root_cfg, "defaultSettings")):
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            sec = data.setdefault(key_root, {})
            sec["hideWindowOnProtocolLaunch"] = True
            sec["minimizeOnLaunch"] = True
            sec["nvidiaPrime"] = True
            env_opts = sec.setdefault("enviromentOptions", [])
            if not any(isinstance(x, dict) and x.get("key") == "MESA_VK_DEVICE_SELECT" for x in env_opts):
                env_opts.append({"key": "MESA_VK_DEVICE_SELECT", "value": "1002:7480"})
            if "window-props" in data and isinstance(data["window-props"], dict):
                if data["window-props"].get("x", 0) < 1920:
                    data["window-props"]["x"] = 1920
                    data["window-props"]["y"] = 0
            p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except Exception:
            pass

    return True


def sync_all() -> list[str]:
    sync_heroic_config()
    appids = get_installed_game_appids()
    if not appids:
        return []
    all_updated: list[str] = []
    for cfg in find_localconfigs():
        all_updated.extend(update_localconfig(cfg, appids, dry_run=False))
    return all_updated


if __name__ == "__main__":
    import sys
    dry = "--dry-run" in sys.argv
    appids = get_installed_game_appids()
    print(f"Jogos encontrados: {appids}")
    for cfg in find_localconfigs():
        res = update_localconfig(cfg, appids, dry_run=dry)
        print(f"{cfg}: {'atualizaria' if dry else 'atualizados'} {res}")
