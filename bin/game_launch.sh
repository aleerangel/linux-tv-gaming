#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(dirname "$(readlink -f "$0")")"
CONFIG_FILE="$(dirname "$SCRIPT_DIR")/config.json"

DRI_PRIME_VAL="1"
VK_DEV_VAL="1002:7480"
TV_CONN="HDMI-1"

if [[ -f "$CONFIG_FILE" ]]; then
    p="$(sed -n 's/.*"dri_prime": *"\([^"]*\)".*/\1/p' "$CONFIG_FILE" | head -n1)"
    v="$(sed -n 's/.*"vulkan_device": *"\([^"]*\)".*/\1/p' "$CONFIG_FILE" | head -n1)"
    t="$(sed -n 's/.*"tv": *"\([^"]*\)".*/\1/p' "$CONFIG_FILE" | head -n1)"
    [[ -n "$p" ]] && DRI_PRIME_VAL="$p"
    [[ -n "$v" ]] && VK_DEV_VAL="$v"
    [[ -n "$t" ]] && TV_CONN="$t"
fi

export DRI_PRIME="$DRI_PRIME_VAL"
[[ -n "$VK_DEV_VAL" ]] && export MESA_VK_DEVICE_SELECT="$VK_DEV_VAL"

STATE_FILE="/tmp/game_mode_state.json"
HOST_DISPLAY="${DISPLAY:-:0}"
PIN_SCRIPT="$SCRIPT_DIR/x11_pin_monitor.py"
APP_ID="${SteamAppId:-}"

is_tv_mode() {
    [[ -f "$STATE_FILE" ]] || return 1
    grep -q '"mode": *"tv"' "$STATE_FILE" || return 1
    gdctl show 2>/dev/null | grep -B 3 "$TV_CONN" | grep -q "Primary: yes"
}

is_notebook_only() {
    [[ -f "$STATE_FILE" ]] && grep -q '"mode": *"notebook"' "$STATE_FILE"
}

if is_tv_mode; then
    "$PIN_SCRIPT" "$HOST_DISPLAY" "$$" "tv" "$APP_ID" >/dev/null 2>&1 &
elif ! is_notebook_only; then
    "$PIN_SCRIPT" "$HOST_DISPLAY" "$$" "pc" "$APP_ID" >/dev/null 2>&1 &
fi

# Roda 100% nativo sem gamescope (zero limite artificial de FPS)
exec gamemoderun "$@"
