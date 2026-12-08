#!/usr/bin/env python3
"""Carrega config.json da raiz do repositório (com defaults seguros)."""
import json
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_DIR / "config.json"

DEFAULTS = {
    "monitors": {
        "tv": "HDMI-1",
        "pc": "DP-1",
        "notebook": "eDP-2",
    },
    "gpu": {
        "dri_prime": "1",
        "vulkan_device": "1002:7480",
    },
    "audio": {
        "tv_sink": "alsa_output.pci-0000_03_00.1.hdmi-stereo-extra1",
        "default_sink": "alsa_output.pci-0000_68_00.6.analog-stereo",
    },
    "roku": {
        "pc_hdmi_port": "hdmi1",
        "console_hdmi_port": "hdmi2",
    },
    "ui": {
        "menu_timeout_seconds": 8,
    },
    "controller": {
        "hold_seconds": 0.45,
        "cooldown_seconds": 3.0,
    },
    "siri": {
        "bind": "0.0.0.0",
        "port": 8787,
    },
}


def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if CONFIG_PATH.exists():
        try:
            user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for section, values in user_cfg.items():
                if isinstance(values, dict) and isinstance(cfg.get(section), dict):
                    cfg[section].update(values)
                else:
                    cfg[section] = values
        except Exception:
            pass
    return cfg
