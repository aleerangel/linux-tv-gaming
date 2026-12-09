import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import { Extension } from 'resource:///org/gnome/shell/extensions/extension.js';

const STATE_PATH = '/tmp/game_mode_state.json';
const EXIT_STAMP_PATH = '/tmp/game_mode_exit_pc.stamp';
const KNOWN_CONNECTORS = ['DP-1', 'DP-3', 'eDP-2', 'HDMI-1', 'DP-2', 'HDMI-2', 'eDP-1'];

const DBUS_IFACE = `
<node>
  <interface name="org.gnome.Shell.Extensions.GameTvMover">
    <method name="SnapshotWindows"/>
    <method name="RestoreWindows"/>
  </interface>
</node>`;

export default class GameTvMoverExtension extends Extension {
    enable() {
        this._timeouts = new Set();
        this._savedWindowMonitors = new Map();

        this._dbusImpl = Gio.DBusExportedObject.wrapJSObject(DBUS_IFACE, this);
        this._dbusImpl.export(Gio.DBus.session, '/org/gnome/Shell/Extensions/GameTvMover');

        this._winCreatedId = global.display.connect('window-created', (_display, win) => {
            this._handleWindow(win);
        });
    }

    disable() {
        if (this._winCreatedId) {
            global.display.disconnect(this._winCreatedId);
            this._winCreatedId = 0;
        }
        if (this._dbusImpl) {
            this._dbusImpl.unexport();
            this._dbusImpl = null;
        }
        for (const id of this._timeouts) {
            GLib.source_remove(id);
        }
        this._timeouts.clear();
        this._savedWindowMonitors.clear();
    }

    _getIndexToConnectorMap(monitorManager) {
        const map = new Map();
        for (const conn of KNOWN_CONNECTORS) {
            const idx = monitorManager.get_monitor_for_connector(conn);
            if (idx >= 0)
                map.set(idx, conn);
        }
        return map;
    }

    SnapshotWindows() {
        this._savedWindowMonitors.clear();
        const monitorManager = global.backend.get_monitor_manager();
        const idxToConn = this._getIndexToConnectorMap(monitorManager);

        for (const actor of global.get_window_actors()) {
            const win = actor.meta_window;
            if (!win || this._isGameWindow(win))
                continue;
            const wmClass = (win.get_wm_class() || '').toLowerCase();
            if (wmClass === 'steam')
                continue;
            const conn = idxToConn.get(win.get_monitor());
            if (conn)
                this._savedWindowMonitors.set(win.get_id(), conn);
        }
    }

    RestoreWindows() {
        if (this._savedWindowMonitors.size === 0)
            return;

        const monitorManager = global.backend.get_monitor_manager();
        const actorsById = new Map();
        for (const actor of global.get_window_actors()) {
            if (actor.meta_window)
                actorsById.set(actor.meta_window.get_id(), actor.meta_window);
        }

        for (const [winId, conn] of this._savedWindowMonitors.entries()) {
            const win = actorsById.get(winId);
            if (!win)
                continue;
            const targetIdx = monitorManager.get_monitor_for_connector(conn);
            if (targetIdx >= 0 && win.get_monitor() !== targetIdx) {
                try {
                    win.move_to_monitor(targetIdx);
                } catch (_e) {
                    // Ignora janela fechada/transitória
                }
            }
        }
        this._savedWindowMonitors.clear();
    }

    _getTargetConnector() {
        try {
            const file = Gio.File.new_for_path(STATE_PATH);
            if (!file.query_exists(null))
                return null;
            const [ok, bytes] = file.load_contents(null);
            if (!ok)
                return null;
            const text = new TextDecoder().decode(bytes);
            const data = JSON.parse(text);
            if (data.mode === 'tv')
                return 'HDMI-1';
            if (data.mode === 'pc')
                return 'DP-1';
            if (data.mode === 'notebook')
                return 'eDP-2';
        } catch (_e) {
            return null;
        }
        return null;
    }

    _isGameWindow(win) {
        const wmClass = (win.get_wm_class() || '').toLowerCase();
        const wmInstance = (win.get_wm_class_instance() || '').toLowerCase();
        const title = (win.get_title() || '').toLowerCase();

        if (wmClass.startsWith('steam_app_') || wmInstance.startsWith('steam_app_'))
            return true;
        if (wmClass.endsWith('.exe') || wmInstance.endsWith('.exe'))
            return true;
        if (wmClass.includes('gamescope') || wmClass.includes('heroic'))
            return true;
        if (wmClass.includes('steam') && (title.includes('big picture') || win.is_fullscreen()))
            return true;

        return false;
    }

    _isRecentExitToPc() {
        try {
            const file = Gio.File.new_for_path(EXIT_STAMP_PATH);
            if (!file.query_exists(null))
                return false;
            const [ok, bytes] = file.load_contents(null);
            if (!ok)
                return false;
            const ts = parseFloat(new TextDecoder().decode(bytes).trim());
            return !Number.isNaN(ts) && (Date.now() / 1000 - ts) < 12;
        } catch (_e) {
            return false;
        }
    }

    _moveIfNeeded(win) {
        const connector = this._getTargetConnector();
        const wmClass = (win.get_wm_class() || '').toLowerCase();
        const title = (win.get_title() || '').toLowerCase();

        // Ao sair do Big Picture, traz a janela normal da Steam direto para o Monitor 34" (DP-1)
        if (!connector && wmClass === 'steam' && !title.includes('big picture') && this._isRecentExitToPc()) {
            const monitorManager = global.backend.get_monitor_manager();
            const dpIdx = monitorManager.get_monitor_for_connector('DP-1');
            if (dpIdx >= 0 && win.get_monitor() !== dpIdx) {
                win.move_to_monitor(dpIdx);
            }
            return;
        }

        if (!connector || !this._isGameWindow(win))
            return;

        const monitorManager = global.backend.get_monitor_manager();
        const monIdx = monitorManager.get_monitor_for_connector(connector);
        if (monIdx >= 0 && win.get_monitor() !== monIdx) {
            win.move_to_monitor(monIdx);
        }
    }

    _handleWindow(win) {
        this._moveIfNeeded(win);

        // Jogos Proton/DX12 costumam definir WM_CLASS ou fullscreen alguns ms após criar a janela
        for (const delayMs of [150, 600, 1800, 4000]) {
            const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delayMs, () => {
                this._timeouts.delete(id);
                try {
                    this._moveIfNeeded(win);
                } catch (_e) {
                    // Janela já foi fechada
                }
                return GLib.SOURCE_REMOVE;
            });
            this._timeouts.add(id);
        }
    }
}
