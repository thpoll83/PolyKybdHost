import hashlib
import logging
from logging.handlers import RotatingFileHandler
import os
import ipaddress
import socket
import sys
import time


from PyQt5.QtCore import QTimer, QObject, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QMessageBox,
    QSystemTrayIcon,
    QDialog,
    QMenu,
    QAction)
from polyhost.gui import message_box
from polyhost.gui.ui_kit import px
from polyhost._version import __version__, __protocol__
from polyhost.services import problem_report
from polyhost.services.relay_health import RelayHealth
from polyhost.services import shortcut_relay
from polyhost.gui.get_icon import get_icon
from polyhost.i18n import _, _f, N_, translate_message
from polyhost.gui.progress_dialog import StableProgressDialog
from polyhost.services import log_bundle
from polyhost.gui import about_dialog
from polyhost.gui.dialog_util import bring_to_front, position_near_tray
from polyhost.gui.theme import apply_theme
from polyhost.services.os_theme import THEME_AUTO
from polyhost.settings import read_setting
from polyhost.gui.update_ui import UpdateProgressController, update_headline
from polyhost.gui.error_dialog import show_copyable_error
from polyhost.gui.icon_state_manager import IconStateManager
from polyhost.gui.qt_crash import install_qt_message_handler
from polyhost.gui.tray_wait import TrayVisibilityWaiter
from polyhost.gui.log_viewer import LogViewerDialog
from polyhost.handler.remote_window import TCP_PORT
from polyhost.handler.browser_url_source import BrowserUrlSource
from polyhost.handler.browser_url_source import SETTING_DEFAULTS as _URL_SETTINGS
from polyhost.handler.own_process import (
    describe_python_owner, is_python_runtime, own_app_name, window_pid)
from polyhost.handler.win_process import app_name_for
from polyhost.handler.win_shell import shell_app_name


IS_PLASMA = os.getenv("XDG_CURRENT_DESKTOP") == "KDE"
_IS_WAYLAND = os.getenv("XDG_SESSION_TYPE") == "wayland"

from polyhost.handler import tiling_wm_reporter as _tiling_wm

if IS_PLASMA:
    import polyhost.handler.kde_win_reporter as pwc
elif _tiling_wm.has_backend():
    # Sway, Hyprland, niri: each compositor's own IPC socket (same order as
    # handler/active_window.py).
    pwc = _tiling_wm
elif _IS_WAYLAND:
    # pywinctl can't see native Wayland windows; use the PolyKybd Window Reporter
    # GNOME Shell extension (Integrations -> GNOME installs it). X11 is unaffected.
    import polyhost.handler.gnome_wayland_reporter as pwc
else:
    # Before pywinctl opens its X connection: see xlib_randr_errors.
    from polyhost.util import xlib_randr_errors
    xlib_randr_errors.install()
    import pywinctl as pwc

UPDATE_CYCLE_MSEC = 250
HEARTBEAT_MSEC = 15000  # resend current window state periodically so the host can catch up
# The reason a report fails while the forwarder has no host to send to yet.
NO_HOST_REASON = "no host to report to"
# While this machine has agents on the keyboard's keys, the host asks for a report
# every second: a key press for one of them reaches this forwarder only in a reply
# (services/agents/remote.py), so the heartbeat is the raise's latency.
AGENT_HEARTBEAT_MSEC = 1000


# The settings the forwarder actually acts on. It owns no keyboard, so the vast
# majority of settings.yaml (brightness, unicode mode, font pack, daemon mode)
# would be rows that silently do nothing on this machine — worse than no dialog
# at all. `ui_theme` is read at startup here and `ui_language` in main_app,
# since each machine follows its own OS language; the browser-URL keys drive
# BrowserUrlSource, which the forwarder runs for the machine it sits on.
# `log_detail` sets this machine's log level at startup (main_app.resolve_dev).
FORWARDER_SETTING_KEYS = ("ui_theme", "ui_language", "shortcut_icons_enabled",
                          "shortcut_enable_accessibility", "log_detail",
                          "agents_raise_here", "agents_anonymize",
                          "forwarder_detect_host", "start_as_forwarder") + tuple(_URL_SETTINGS)

from polyhost.util.log_util import DEBUG_DETAILED, make_stream_handler, make_collapse_handler  # noqa: F401  (registers debug_detailed on import)
from polyhost.handler.active_window import log_env_info
from polyhost.core.window_timing import NEW_WINDOW_ACCEPT_TIME_MSEC

class _UpdateBridge(QObject):
    """Marshals the updater threads' callbacks (which fire off the Qt thread) back
    onto the Qt main thread via queued signals — the forwarder has no WorkerBridge."""
    available = pyqtSignal(object)
    no_update = pyqtSignal()
    error = pyqtSignal(str)
    progress = pyqtSignal(int, str)
    finished_ok = pyqtSignal()
    relay_needed = pyqtSignal(str)
    failed = pyqtSignal(str)


class PolyForwarder(QApplication):
    def __init__(self, log_level, host=None, host_file=None,
                 report_rpc=False, report_port=None, report_authkey_file=None,
                 detect_host=False, launched_by_setting=False):
        super().__init__(sys.argv)
        # Tray-only app: keep it out of the macOS Dock (no-op elsewhere).
        from polyhost.util.macos_ui import hide_dock_icon
        hide_dock_icon()
        # ⚠️ Directly after it, because it is the COST of the line above: an
        # accessory app is never promoted to active by opening a window, so
        # without this every dialog the tray opens lands behind whatever the
        # user was in. One filter rather than a call at each `show()` -- there
        # are a dozen sites across the two apps and `.exec_()` modals among
        # them. See `gui.dialog_util.install_front_on_show`.
        from polyhost.gui.dialog_util import install_front_on_show
        install_front_on_show(self)
        self.host = host
        self.host_file = os.path.expanduser(host_file) if host_file else None
        # The keyboard computer's address from the remote-desktop connection to this
        # computer (services/session_peer.py): --detect-host, or the setting
        # forwarder_detect_host. The watcher is made on first use.
        self._detect_flag = bool(detect_host)
        # True when this is a forwarder only because the start_as_forwarder setting is on
        # (services/start_mode.py). Then "Switch to Keyboard Mode" can undo it; a
        # forwarder started with --host, --host-file or --detect-host is switched back by
        # taking the option out of the startup command.
        self._launched_by_setting = bool(launched_by_setting)
        self._detect_checked = (0.0, False)
        self._client_watcher = None

        # H4d: optionally push the active window over the authenticated network
        # window-report endpoint instead of the plaintext TCP relay. ⚠️ The RPC
        # transport is unit-tested but UNTESTED on hardware / cross-machine; the
        # default (report_rpc False) keeps the proven TCP path untouched.
        self._report_rpc = report_rpc
        self._report_port = report_port
        self._report_session = None
        self._report_authkey = None
        self._report_authkey_file = (os.path.abspath(report_authkey_file)
                                     if report_authkey_file else None)
        self._agent_target = None     # the host last written for this machine's hooks

        # This machine's OS, forwarded alongside the active window so the keyboard
        # reflects the OS of the computer you are working on (not just the one it is
        # plugged into). Constant for the process lifetime. An OsType value int.
        from polyhost.input.unicode_input import get_host_os
        self._os_value = get_host_os().value

        fmt = "[%(asctime)s] %(levelname)-7s {%(filename)s:%(lineno)d} - %(message)s"
        file_handler = RotatingFileHandler(
            filename="forwarder_log.txt",
            maxBytes=10 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(fmt))
        logging.basicConfig(level=log_level, handlers=[
            make_collapse_handler(file_handler),
            make_collapse_handler(make_stream_handler(fmt)),
        ])
        self.log = logging.getLogger("PolyForwarder")
        install_qt_message_handler(self.log)
        log_env_info(self.log)
        # A failure of the python-xlib fix at import time had no log file yet.
        from polyhost.util import xlib_randr_errors as _xlib_fix
        _xlib_fix.report_failures(self.log)

        if self._report_rpc:
            from polyhost.server import protocol as _proto
            if report_authkey_file:
                try:
                    with open(report_authkey_file, "rb") as f:
                        self._report_authkey = f.read().strip()
                except OSError as e:
                    self.log.error("Could not read report authkey file %s: %s",
                                   report_authkey_file, e)
            if not self._report_authkey:
                self._report_authkey = _proto.load_or_create_authkey(
                    _proto.window_report_authkey_path())
                self.log.warning(
                    "Using this machine's local window-report authkey; for a "
                    "different keyboard machine pass --report-authkey-file with "
                    "its polykybd-winreport.authkey.")
            from polyhost.server.window_report_client import WindowReportSession
            self._report_session = WindowReportSession(
                self._report_port, self._report_authkey)
            # Agent keys (services/agents/remote.py): this machine's name goes with
            # every report, the hooks here use the same name, and a raise for one
            # of this machine's agents comes back in a reply.
            from polyhost.services.agents.remote import RemoteRaiseFollower
            self._agent_machine = socket.gethostname()
            self._agent_follower = RemoteRaiseFollower()
            self._agents_fast = False
            self.log.info("Forwarder using the authenticated window-report endpoint (H4d).")

        # Browser-URL feed for THIS machine. The extension is already willing to
        # report here — it POSTs to 127.0.0.1 on whatever machine it runs on —
        # but in forwarder mode nothing was listening, so its /ping failed and a
        # forwarded browser could only ever match on its window title.
        self._url_dirty = False
        self._url_source = BrowserUrlSource(
            self.log, on_change=self._on_browser_url_changed)
        if self._url_source.start():
            self.log.info("Browser-URL reporting enabled for forwarded windows.")

        # Create the tray
        self.tray = QSystemTrayIcon(parent=self)
        # prefix="f": the forwarder's mark spells an F where the tray app's
        # spells a P. Both are trays, and forwarding to your own keyboard
        # machine puts the two side by side in the same notification area.
        self.icon_manager = IconStateManager(
            self, False, self._tray_tooltip(), prefix="f")
        self._tray_waiter = TrayVisibilityWaiter(
            show=lambda: self.tray.setVisible(True),
            is_available=QSystemTrayIcon.isSystemTrayAvailable,
            log=self.log)
        self._tray_waiter.start()
        
        self.setQuitOnLastWindowClosed(False)
        self.win = None
        self.prev_win = None
        self.is_closing = False
        # Set when a self-update lands: main_app re-execs into the new version
        # *after* exec_() returns (from a clean, fully-unwound event loop),
        # mirroring how the headless daemon restarts — rather than calling
        # os.execv from inside a live Qt slot with the tray/timer still up.
        self.wants_restart = False
        self.title = None
        self.last_update_msec = 0
        # When the previous tick ran, so the accept timer and the heartbeat
        # count real time (see `active_window_reporter`).
        self._last_tick_at = None
        # Whether the last report reached the keyboard machine. None = nothing
        # sent yet. The tray icon and the status row both read it, so a relay
        # that is quietly failing is visible without opening the log — the
        # forwarder used to declare itself connected at startup and never
        # revisit it, whatever the socket did afterwards.
        self.relay_ok = None
        # Should we attempt a report now, and is this failure worth a line?
        # ⚠️ Pure and in its own module because THIS file cannot be tested (it
        # imports pywinctl at module load), and the backoff/transition rules are
        # exactly the part worth testing. The transport records a reason here
        # and never logs it itself.
        self._relay = RelayHealth()
        self._send_error = None
        # True after a report failed for lack of a host (no host file yet, or no
        # remote-desktop client found yet): the current window is sent again as soon as
        # a host exists, not at the next window change or heartbeat.
        self._resend_when_host = False
        # app name -> what the local OS says it is. One lookup per app; see
        # _identity_for. Unbounded is fine here: the keys are app names from
        # THIS machine's own window manager, not remote input.
        self._identity_cache = {}
        # Python windows already explained in the log, by pid.
        self._told_python_owner = set()
        # The shortcuts THIS machine's accessibility tree exposes, per app --
        # same one-lookup-per-app contract as `_identity_cache` and the same
        # reason it is resolved here rather than on the keyboard machine: a
        # forwarded app's tree is only readable from the computer running it.
        #
        # ⚠️ The logic lives in a Qt-free module because THIS file cannot be
        # tested (it imports pywinctl at module load), and the three-state
        # answer, the in-flight guard and the privacy gate are exactly the parts
        # worth testing -- the same split as `RelayHealth` above.
        self._shortcuts = shortcut_relay.RelaySource(
            self.log, on_ready=self._shortcuts_ready)
        # Forwarding paused by the user. The window poll keeps running (so the
        # log still shows what is focused) but nothing leaves this machine —
        # this is the privacy switch, and it mirrors the tray app's Pause.
        self.paused = False

        self.heartbeat_msec = 0

        self._tray_waiter.start()
        self.set_style()

        # The menu follows the tray app's shape (docs/tray-ui.md): a status row
        # you can click, Pause, then the "get something newer" row, Settings and
        # one Help & About group holding the read-only corner. It used to be
        # seven flat rows in no particular order, so the same four support
        # entries sat in different places depending on which app you opened.
        self.menu = QMenu()

        self.status = QAction(get_icon("sync.svg"), _("Starting…"), parent=self)
        self.status.setToolTip(_("Press to pause forwarding"))
        # noinspection PyUnresolvedReferences
        self.status.triggered.connect(self.toggle_pause)
        self.menu.addAction(self.status)

        self.pause_action = QAction(get_icon("pause_circle.svg"), _("Pause"), parent=self)
        self.pause_action.setToolTip(
            _("Stop sending this machine's active window to the keyboard machine."))
        # noinspection PyUnresolvedReferences
        self.pause_action.triggered.connect(self.toggle_pause)
        self.menu.addAction(self.pause_action)

        self.menu.addSeparator()

        # --- Updates: same submenu, icon and labels as the tray app's ---------
        # A forwarder owns no keyboard, so it has only the host update row.
        # It stays a submenu so the row sits at the same depth as in the tray app.
        self.updates_menu = self.menu.addMenu(get_icon("update.svg"), _("Updates"))

        self.update_action = QAction(get_icon("browser_updated.svg"),
                                     _("Check for host update\u2026"), parent=self)
        # noinspection PyUnresolvedReferences
        self.update_action.triggered.connect(self._on_update_clicked)
        self.updates_menu.addAction(self.update_action)

        # The editor plugins copied by Integrations > Editors are refreshed
        # from this installation on a thread at every start
        # (services/editor_plugins.py).
        from polyhost.services import editor_plugins
        editor_plugins.start_refresh_thread()
        # A browser extension copied by Integrations > Browser gets the version
        # of this install, as in the tray app (services/browser_extension.py).
        import threading
        from polyhost.services import browser_extension
        threading.Thread(target=browser_extension.update_if_outdated,
                         name="browser-extension-update", daemon=True).start()
        self.pair_action = QAction(get_icon("sync_alt.svg"), _("Pair with the Keyboard Computer…"),
                                   parent=self)
        # noinspection PyUnresolvedReferences
        self.pair_action.triggered.connect(self._pair_clicked)
        self.menu.addAction(self.pair_action)

        self.keyboard_mode_action = None
        if self._launched_by_setting:
            self.keyboard_mode_action = QAction(get_icon("keyboard.svg"),
                                                _("Switch to Keyboard Mode…"), parent=self)
            # noinspection PyUnresolvedReferences
            self.keyboard_mode_action.triggered.connect(self._switch_to_keyboard_mode)
            self.menu.addAction(self.keyboard_mode_action)

        # The same Integrations dialog as the tray app, for THIS computer: the
        # forwarder reports its window titles and the browser URL from its own
        # BrowserUrlSource, and its agents' hooks report to the keyboard
        # computer (services/agents/remote.py).
        self.integrations_dialog = None
        self.integrations_action = QAction(get_icon("extension.svg"), _("Integrations…"),
                                           parent=self)
        # noinspection PyUnresolvedReferences
        self.integrations_action.triggered.connect(lambda: self.open_integrations())
        self.menu.addAction(self.integrations_action)

        self.settings_action = QAction(get_icon("settings.svg"), _("Settings..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.settings_action.triggered.connect(self.open_settings)
        self.menu.addAction(self.settings_action)

        # --- Help & About: the read-only, always-available corner -------------
        # The forwarder runs on a DIFFERENT machine from the keyboard, so its
        # logs can never appear in a bundle collected host-side — and its
        # failure modes (which window backend this desktop selects, the report
        # transport, the authkey) are exactly the log-diagnosable kind. Every
        # entry here is worth as much as it is in the tray app.
        self.about = QAction(get_icon("info.svg"), _("About"), parent=self)
        # noinspection PyUnresolvedReferences
        self.about.triggered.connect(self.show_about_dialog)

        self.log_dialog = QAction(get_icon("log.svg"), _("Log file..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.log_dialog.triggered.connect(self.open_log)
        self.log_viewer = None

        self.report_problem_action = QAction(get_icon("feedback.svg"),
                                             _("Report a Problem..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.report_problem_action.triggered.connect(self.open_report_problem)
        self.report_problem_dialog = None

        self.collect_logs_action = QAction(get_icon("archive.svg"),
                                           _("Collect logs..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.collect_logs_action.triggered.connect(self.open_log_bundle)
        self.log_bundle_dialog = None

        self.open_config_action = QAction(get_icon("file_open.svg"),
                                          _("Open config folder"), parent=self)
        # noinspection PyUnresolvedReferences
        self.open_config_action.triggered.connect(self._open_config_folder)

        self.help_menu = self.menu.addMenu(get_icon("help.svg"), _("Help && About"))
        self.help_menu.addAction(self.about)
        self.help_menu.addAction(self.report_problem_action)
        self.help_menu.addAction(self.log_dialog)
        self.help_menu.addAction(self.collect_logs_action)
        self.help_menu.addAction(self.open_config_action)

        self.exit = QAction(get_icon("power.svg"), _("Quit"), parent=self)
        # noinspection PyUnresolvedReferences
        self.exit.triggered.connect(self.quit_app)
        self.menu.addAction(self.exit)

        # Update plumbing (host-app update only — the forwarder has no device).
        self._update_bridge = _UpdateBridge()
        self._update_bridge.available.connect(self._on_update_available)
        self._update_bridge.no_update.connect(self._on_no_update)
        self._update_bridge.error.connect(self._on_check_error)
        self._update_bridge.progress.connect(self._on_update_progress)
        self._update_bridge.finished_ok.connect(self._on_update_done)
        self._update_bridge.relay_needed.connect(self._on_relay_needed)
        self._update_bridge.failed.connect(self._on_update_failed)
        self._update_checker = None
        self._update_installer = None
        self._update_ui = UpdateProgressController(self.log)

        self.tray.setContextMenu(self.menu)
        self.refresh_status()

        QTimer.singleShot(1000, self.active_window_reporter)
        if self._launched_by_setting:
            from polyhost.services import start_mode
            # Always consumed, offered only while unpaired.
            if start_mode.take_pair_prompt() and not self._report_rpc:
                QTimer.singleShot(1500, self._offer_to_pair)

    # ------------------------------------------------------------------
    # Status row, tray tooltip and the pause switch
    # ------------------------------------------------------------------
    def _target_text(self) -> str:
        """What this forwarder is aiming at, for a tooltip or a menu row."""
        host = self._resolve_host()
        if host:
            return host
        if self._detect_enabled():
            if not self._report_rpc:
                return _("no host (finding the keyboard computer needs a paired forwarder)")
            return _("no host (waiting for a Remote Desktop or NoMachine connection)")
        if self.host_file:
            return _f("no host (waiting for {path})", path=self.host_file)
        return _("no host configured")

    def _tray_tooltip(self) -> str:
        return _f("PolyKybdHost {version} (forwarder) \u2192 {target}",
                  version=__version__, target=self._target_text())

    def _status_text(self) -> str:
        if self.paused:
            return _("Forwarding paused")
        target = self._target_text()
        if self.relay_ok is None:
            return _f("Forwarding to {target}\u2026", target=target)
        if self.relay_ok:
            return _f("Forwarding to {target}", target=target)
        return _f("Cannot reach {target}", target=target)

    def refresh_status(self):
        """Re-label the status row and repaint the tray icon from the current
        relay state.

        The colour mark means *reaching the keyboard machine*, not *the process
        is alive*: the forwarder used to call set_connected() once at startup
        and never touch it again, so a relay that had been refusing connections
        for hours still wore the connected icon."""
        self.status.setText(self._status_text())
        self.pause_action.setText(_("Resume") if self.paused else _("Pause"))
        self.pause_action.setIcon(get_icon(
            "play_circle.svg" if self.paused else "pause_circle.svg"))
        self.tray.setToolTip(self._tray_tooltip())
        if self.relay_ok and not self.paused:
            self.icon_manager.set_connected()
        else:
            self.icon_manager.set_disconnected()

    def toggle_pause(self):
        """Stop/resume sending the active window to the keyboard machine.

        The window poll keeps running either way — only send_to_host is skipped
        — so resuming pushes the current window on the next tick instead of
        waiting for the user to switch app."""
        self.paused = not self.paused
        self.log.info("Forwarding %s", "paused" if self.paused else "resumed")
        if self.paused:
            # Drop the RPC connection: a paused forwarder holding an open
            # authenticated session to the keyboard machine is exactly what
            # somebody pausing it would not expect.
            if self._report_session is not None:
                self._report_session.close()
            # And stop this computer's agent hooks reporting through it; the next
            # report after Resume writes the target again.
            self._note_agent_target(None)
        else:
            # Force the next tick to re-send rather than dedupe against the
            # window it was already showing when pause was pressed.
            self.win = None
            self.title = None
            self.relay_ok = None
            # ⚠️ And drop any backoff: pressing Resume must not sit out a 30 s
            # retry timer left over from before the pause.
            self._relay.reset()
        self.refresh_status()

    def set_style(self):
        """Fusion, dark or light per the OS — shared with PolyHost
        (gui/theme.py). Read once at startup: unlike the tray app this menu has
        no aboutToShow hook to re-follow from, and the forwarder's few dialogs
        are short-lived."""
        apply_theme(self, read_setting("ui_theme", THEME_AUTO))

    def _on_browser_url_changed(self):
        """A tab switch / SPA navigation changed the URL. The window-change test
        below is handle+title, which such a change does not move, so flag it and
        let the next 250 ms tick re-send instead of waiting for the heartbeat.

        Called from the receiver's HTTP thread, so it deliberately does nothing
        but set a bool — no Qt objects, no send from off the main thread."""
        self._url_dirty = True

    def _warn_detect_unpaired(self):
        if not getattr(self, "_warned_detect_unpaired", False):
            self._warned_detect_unpaired = True
            self.log.warning("Finding the keyboard computer from the connection needs the "
                             "authenticated connection: pair this forwarder with the "
                             "keyboard computer, or start it with --report-rpc. Not using "
                             "a found address.")

    def _detect_enabled(self) -> bool:
        """--detect-host, or the setting forwarder_detect_host (read at most every
        5 seconds: this is asked for every report)."""
        if self._detect_flag:
            return True
        import time
        checked, value = self._detect_checked
        now = time.monotonic()
        if now - checked >= 5.0:
            value = bool(read_setting("forwarder_detect_host", False))
            self._detect_checked = (now, value)
        return value

    def _host_file_text(self):
        """The text of --host-file, or None when there is none or it is absent (no
        active session)."""
        if not self.host_file:
            return None
        try:
            with open(self.host_file) as f:
                return f.read()
        except OSError:
            return None

    def _watcher(self):
        """The watcher that finds the keyboard computer, or None when the detection is
        off or this forwarder is not on the authenticated connection.

        ⚠️ A found address is used only over the authenticated connection (paired, or
        --report-rpc): any computer that can reach port 3389 or 4000 gets a TCP
        connection before it authenticates, and the legacy relay would send it the
        window titles."""
        from polyhost.services import session_peer
        if not self._detect_enabled():
            return None
        if not self._report_rpc:
            self._warn_detect_unpaired()
            return None
        if self._client_watcher is None:
            self._client_watcher = session_peer.ClientAddressWatcher()
        return self._client_watcher

    def _resolve_host(self):
        """Return the target host string, or None: the host-file (priority) or --host,
        and with the detection on and neither naming one, the address of the
        remote-desktop client connected to this computer."""
        from polyhost.services import session_peer
        return session_peer.resolve_host(
            self.host, bool(self.host_file), self._host_file_text(),
            self._detect_enabled(), self._watcher(), authenticated=self._report_rpc)

    def _waiting_for_found_address(self):
        """True when the target is meant to come from the remote-desktop connection and
        none has been found yet."""
        from polyhost.services import session_peer
        return bool(self._detect_enabled() and self._report_rpc
                    and not session_peer.named_host(
                        self.host, bool(self.host_file), self._host_file_text()))

    def _found_address_in_use(self):
        """True when reports go to an address found from the connection."""
        from polyhost.services import session_peer
        watcher = self._watcher()
        return bool(watcher and watcher.address()
                    and not session_peer.named_host(
                        self.host, bool(self.host_file), self._host_file_text()))

    def _send_via_rpc(self, handle, title, name, url=None):
        """Push the active window over the authenticated window-report endpoint
        (H4d). `WindowReportSession` keeps the connection, reconnecting when it
        fails *or when the resolved host changes* — with `--host-file` the
        target can be rewritten between two reports."""
        host = self._resolve_host()
        if not host:
            # The host-file is gone, i.e. no active session. Drop the
            # connection: when the file returns it may name a different
            # machine, and a stale connection would keep serving the old one.
            if self._report_session is not None:
                self._report_session.close()
            self._note_agent_target(None)
            return self._note_send_failure(NO_HOST_REASON)
        ident = self._identity_for(name)
        try:
            result = self._report_session.report(
                host, handle, name, title, os=self._os_value, url=url,
                names=ident.get("names"), icon_key=ident.get("icon_key"),
                machine=getattr(self, "_agent_machine", None))
            self._follow_agent_relay(result)
            self._note_agent_target(host)
            # ⚠️ The RECEIVER decides, and it is asked on every report. See
            # RemoteHandler._note_identity for why a sender-side "already sent"
            # flag cannot be trusted: its daemon restarts, --host-file repoints
            # us at a different machine, entries get evicted.
            asked = result or {}
            send_icon = bool(asked.get("want_icon") and ident.get("icon"))
            # ⚠️ `None` means "not harvested yet", `[]` means "harvested, this
            # app exposes nothing" -- and the difference is what stops the
            # receiver asking forever. So the emptiness test below is
            # `is not None`, never truthiness.
            shortcuts = (self._shortcuts.shortcuts_for(name)
                         if asked.get("want_shortcuts") else None)
            if send_icon or shortcuts is not None:
                # Follow up NOW rather than waiting for the next window change:
                # otherwise the mark appears only once the user switches away
                # and back, which reads as the feature not working.
                #
                # ⚠️ Guarded SEPARATELY, and the report above has already
                # landed. This second call carries nothing the keyboard needs to
                # track the window, so a rejected decoration must not be reported
                # as a failed window report -- that is the tray mark going red
                # and `send_to_host` retrying over a keycap decoration.
                try:
                    self._report_session.report(
                        host, handle, name, title, os=self._os_value, url=url,
                        names=ident.get("names"), icon_key=ident.get("icon_key"),
                        icon=ident["icon"] if send_icon else None,
                        shortcuts=shortcuts)
                except Exception as e:
                    # Drop it for this app rather than re-offering forever: the
                    # receiver asks on every report, so an icon it will not
                    # accept would otherwise be re-sent on every window change.
                    self.log.warning(
                        "Could not send the app icon/shortcuts for %r (%d B, %s"
                        " shortcut(s)) to %s: %s -- window reporting is"
                        " unaffected", name, len(ident.get("icon") or b""),
                        "-" if shortcuts is None else len(shortcuts), host, e)
                    # ⚠️ Only the half that was actually offered. Attributing a
                    # failure to the icon when this call carried no icon would
                    # throw away a good one over an unrelated refusal.
                    if send_icon:
                        ident.pop("icon", None)
                        ident.pop("icon_key", None)
            return True
        except Exception as e:
            return self._note_send_failure("RPC to %s: %s" % (host, e))

    def _agent_hooks_note(self):
        """Shown after the hooks were written: what the keyboard computer needs, and
        that reports need --report-rpc."""
        if not self._report_rpc:
            return _("The hooks are written, but this forwarder runs without "
                     "--report-rpc, so it cannot pass agent reports on. Start it with "
                     "--report-rpc to show this computer's agents on the keys.")
        return _("The hooks are written. On the keyboard computer, turn on "
                 "Settings > AI agents > \"Agents from other computers\".")

    def _note_agent_target(self, host):
        """Tell this machine's agent hooks where to report: the host this forwarder
        reached last (services/agents/remote.py). Rewritten only when it changes,
        so a --host-file that points elsewhere moves the hooks with it. Never
        raises: window reporting must not depend on it."""
        if host == self._agent_target:
            return
        try:
            from polyhost.services.agents import remote
            if host:
                remote.write_forwarder_target(host, self._report_port,
                                              self._report_authkey_file,
                                              getattr(self, "_agent_machine", None))
            else:
                remote.clear_forwarder_target()
            self._agent_target = host
        except Exception as e:  # noqa: BLE001 - see the docstring
            self.log.warning("Could not write the agent hooks' target: %s", e)

    def _follow_agent_relay(self, result):
        """A raise for one of this machine's agents, and the heartbeat speed, from a
        window.report reply. Never raises: window reporting must not depend on it."""
        try:
            reply = result if isinstance(result, dict) else {}
            self._agents_fast = bool(reply.get("agents_fast"))
            # A new connection (the keyboard computer's host may have restarted
            # and counts raises from 0 again): its first reply is a new baseline.
            session = getattr(self, "_report_session", None)
            connections = getattr(session, "connections", 0)
            if connections != getattr(self, "_agent_follower_connection", connections):
                from polyhost.services.agents.remote import RemoteRaiseFollower
                self._agent_follower = RemoteRaiseFollower()
            self._agent_follower_connection = connections
            payload = self._agent_follower.follow(reply)
            if payload is None:
                return
            import threading
            from polyhost.services.agents.raiser import raise_agent
            from polyhost.services.agents.remote import RemoteAgent
            agent = RemoteAgent.from_payload(payload)
            # ⚠️ Opt-in on THIS computer (HOST-6): a reply is authenticated only
            # at the handshake, so without the setting a reply never moves a
            # window here; the keyboard's computer raises its viewer instead.
            if not read_setting("agents_raise_here", False):
                self.log.info("Agent key for %s %s: not raised here "
                              "(agents_raise_here is off)", agent.vendor,
                              agent.display_headline)
                return
            self.log.info("Agent key: raising %s %s", agent.vendor, agent.display_headline)

            def run():
                try:
                    self.log.info("Agent key raise: %s", raise_agent(agent))
                except Exception as e:   # noqa: BLE001
                    self.log.info("Agent key raise failed: %s", e)
            threading.Thread(target=run, name="agent-raise", daemon=True).start()
        except Exception as e:   # noqa: BLE001
            self.log.debug("Agent relay reply ignored: %s", e)

    def _identity_for(self, name):
        """What THIS machine's OS says the app is -- cached, one lookup per app.

        ⚠️ Resolved here because it cannot be resolved there. `app_identity`
        reads a `.desktop` entry / PE resources and the process behind the
        window, all of which exist only on the machine running the application;
        the keyboard machine may not even be the same OS.

        ⚠️ Cached because it does FILE I/O and this runs on the window tick. One
        lookup per application, not per report -- the same reason
        `AppIconFetcher` caches on the receiving side.

        Never raises: a cosmetic feature must not break window reporting.
        """
        key = str(name or "")
        if not key:
            return {}
        cached = self._identity_cache.get(key)
        if cached is not None:
            return cached
        ident = {}
        try:
            from polyhost.services import os_app_icon
            got = os_app_icon.app_identity(self._pid_for_window(), key)
            if got.names:
                ident["names"] = list(got.names)
            if got.icon:
                # ⚠️ SHRUNK before it goes anywhere near the wire. A stock VS
                # Code icon is 512x512 / ~220 KB, which the window-report
                # endpoint refuses outright (it bounds its one network-reachable
                # method on purpose) -- so the whole report failed and the mark
                # never arrived. The receiver reduces to a 38 px box regardless.
                from polyhost.services import icon_binarise
                icon = icon_binarise.shrink_for_transport(got.icon)
                ident["icon"] = icon
                # A content hash, so a theme change or an app update yields a
                # DIFFERENT key and the receiver re-fetches. A path would not.
                # Taken over the bytes we SEND, so the key names what the
                # receiver actually holds.
                ident["icon_key"] = hashlib.sha256(icon).hexdigest()[:16]
                self.log.info(
                    "App identity for %r: icon %s %d B (%d B on disk), key %s,"
                    " names=%s", key, got.icon_path or "<no path>", len(icon),
                    len(got.icon), ident["icon_key"],
                    ", ".join(got.names) or "<none>")
        except Exception as e:
            self.log.debug("No OS identity for %r: %s", key, e)
        if not ident.get("icon"):
            # ⚠️ Said out loud because the keyboard machine cannot say it. When
            # no icon travels, the daemon has only the names to work with and
            # its log reports a CATALOG miss -- which reads as "the catalog is
            # thin" when the real answer is that this machine never found an
            # icon to send.
            self.log.info("App identity for %r: no icon to send, names=%s",
                          key, ", ".join(ident.get("names") or ()) or "<none>")
        self._identity_cache[key] = ident
        return ident

    def _shortcuts_ready(self, name):
        """A harvest finished; make the next poll re-send so it goes out now.

        ⚠️ Nudges the heartbeat rather than waiting it out. The receiver only
        learns the answer on the next report, and plain waiting is up to
        HEARTBEAT_MSEC (15 s) of a focused app with no icons -- which reads as
        the feature not working. The poll may reset the counter first, in which
        case the real heartbeat still delivers, so this is an accelerator and
        never the only path.
        """
        self.heartbeat_msec = HEARTBEAT_MSEC

    def _pid_for_window(self):
        """The focused window's pid, or 0.

        ⚠️ `app_identity` uses it to read `/proc/<pid>/exe`, which is the ONLY
        rank that resolves an app whose desktop-entry stem does not reduce to its
        process name -- measured: GNOME Text Editor reports the comm
        `gnome-text-edit` (kernel-truncated at 15) and resolves through the exe
        alone.
        """
        try:
            return int(self.win._win.getPid()) if self.win is not None else 0
        except Exception:
            return 0

    def _note_send_failure(self, reason: str) -> bool:
        """Record WHY a report failed. Always returns False, and never logs.

        ⚠️ Deliberately silent. Every transport path used to log its own ERROR,
        which is correct once and wrong on the two-hundredth consecutive
        attempt; `RelayHealth` owns the up/down transition and so is the only
        thing that can tell those apart.
        """
        self._send_error = reason
        return False

    def send_to_host(self, handle, title, name, url=None):
        """Report one window, and record whether it landed.

        The status row and the tray mark read `relay_ok`, so every exit path of
        the transport below has to run through here — that is why the actual
        socket work sits in _send_to_host and this wrapper does nothing but
        remember the verdict.

        ⚠️ It also SKIPS the attempt while the relay is backing off. That is not
        only about the log: the attempt blocks the window poll for the whole
        socket timeout, so a dead daemon used to stall the tick by 3 s on every
        focus change. The cost is that a window change during the backoff is not
        reported — harmless, because the heartbeat re-sends the current window
        within HEARTBEAT_MSEC of the relay coming back.
        """
        now = time.monotonic()
        if not self._relay.should_attempt(now):
            self._say(self._relay.tick(now))
            return False
        ok = self._send_to_host(handle, title, name, url=url)
        if not ok and self._found_address_in_use():
            self._client_watcher.request_look()    # the client may have changed
        if not ok and self._send_error == NO_HOST_REASON:
            self._resend_when_host = True
        self._say(self._relay.note(ok, now, self._send_error))
        if ok != self.relay_ok:
            self.relay_ok = ok
            self.refresh_status()
        return ok

    def _say(self, verdict) -> None:
        """Emit what RelayHealth decided is worth saying, naming the host."""
        if not verdict:
            return
        level, message = verdict
        if level == "error" and self._send_error == NO_HOST_REASON \
                and self._waiting_for_found_address():
            level = "info"      # expected while no remote-desktop client is connected
        getattr(self.log, level)(
            "Window %s (%s)", message, self._resolve_host() or "no host set")

    def _send_to_host(self, handle, title, name, url=None):
        # ⚠️ `url` rides the authenticated RPC path ONLY. The legacy relay's
        # framing is positional `handle;name;title;os` with the free-text field
        # in the middle, so a title containing ';' already truncates the title
        # and kills the os field — a fifth field would deepen a live bug on a
        # transport that is off by default.
        if self._report_rpc:
            return self._send_via_rpc(handle, title, name, url=url)
        host = self._resolve_host()
        if not host:
            return self._note_send_failure(NO_HOST_REASON)
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = socket.gethostbyname(host)
        except OSError as err:
            return self._note_send_failure("could not resolve %s: %s" % (host, err))
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(3.0)
            s.connect((str(ip), TCP_PORT))
            # 4th field = this machine's OS (an OsType value int); older daemons
            # split on ';' and read the first three fields, ignoring the extra one.
            # pywinctl gives None for a window without a title; it must arrive
            # as an empty title, not as the text "None" (field log, 2026-11-05).
            title_text = "" if title is None else title
            s.send(f"{handle};{name};{title_text};{self._os_value}".encode("utf-8"))
            s.close()
            return True
        except socket.timeout as err:
            return self._note_send_failure("connection timed out: %s" % err)
        except ConnectionRefusedError as err:
            return self._note_send_failure("connection refused: %s" % err)
        except ConnectionAbortedError as err:
            return self._note_send_failure("connection aborted: %s" % err)
        except ConnectionResetError as err:
            return self._note_send_failure("connection reset: %s" % err)
        except ConnectionError as err:
            return self._note_send_failure("connection error: %s" % err)

    def _diagnostics_text(self) -> str:
        """Diagnostics for a forwarder report.

        Composition lives in the Qt-free `problem_report` module: this file
        imports pywinctl at module load, so anything left here cannot be tested
        in the documented environment (the forwarder smoke mode skips without
        it). This method only supplies the state.
        """
        return problem_report.forwarder_diagnostics(
            __version__, host=self.host, host_file=self.host_file,
            report_rpc=self._report_rpc, report_port=self._report_port,
            detect_host=self._detect_enabled())

    def open_report_problem(self):
        """Guided problem report (retained instance — see PolyHost.open_report_problem)."""
        from polyhost.gui.report_problem_dialog import ReportProblemDialog
        if self.report_problem_dialog is None:
            self.report_problem_dialog = ReportProblemDialog(
                parent=None, diagnostics_cb=self._diagnostics_text)
        self.report_problem_dialog.show()
        bring_to_front(self.report_problem_dialog)

    def open_log_bundle(self):
        """Log-collection dialog (retained instance — see PolyHost.open_log_bundle)."""
        from polyhost.gui.log_bundle_dialog import LogBundleDialog
        if self.log_bundle_dialog is None:
            self.log_bundle_dialog = LogBundleDialog(
                parent=None, diagnostics_cb=self._diagnostics_text)
        self.log_bundle_dialog.show()
        bring_to_front(self.log_bundle_dialog)

    def open_integrations(self, category=None):
        """Integrations for this computer (kept instance, see
        PolyHost.open_integrations)."""
        from polyhost.gui.integrations_dialog import open_integrations
        open_integrations(self, category=category, agent_note=self._agent_hooks_note)

    def open_log(self):
        # assignment is needed otherwise the dialog would go away immediately
        delta = time.perf_counter()
        # See host.py: one declaration in log_bundle.LOG_SOURCES feeds the
        # bundle, the clipboard text and both viewers' tabs.
        log_files = log_bundle.viewer_files(always=("forwarder",))
        self.log_viewer = LogViewerDialog(log_files, collect_cb=self.open_log_bundle)
        self.log_viewer.show()
        delta = time.perf_counter() - delta
        self.log.info("Opened log dialog in '%f' sec", delta)
        
    def _open_config_folder(self):
        """Open the config directory (settings.yaml) in the file manager.

        The forwarder reads the same settings.yaml as the tray app, out of the
        same platformdirs location nobody can guess — and on this machine it is
        the only PolyKybd process there is, so nothing else would open it."""
        import platformdirs
        from PyQt5.QtGui import QDesktopServices
        from PyQt5.QtCore import QUrl
        path = platformdirs.user_config_dir("PolyHost")
        self.log.info("Opening config folder %s", path)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            message_box.information(None, _("Config folder"), path)

    def open_settings(self):
        """Settings, narrowed to the keys that do something on this machine.

        ⚠️ The dialog renders whatever dict it is handed, so passing the whole
        of settings.yaml here would show brightness, unicode-mode and font-pack
        rows on a machine with no keyboard attached — every one of them a
        control that writes a value and changes nothing. FORWARDER_SETTING_KEYS
        is the allow-list; a value absent from the file falls back to the same
        default the reader uses.
        """
        from polyhost.gui.settings_dialog import SettingsDialog
        from polyhost.settings import PolySettings
        settings = PolySettings()
        current = dict(settings.get_all())
        shown = {k: current[k] for k in FORWARDER_SETTING_KEYS if k in current}
        dlg = SettingsDialog()
        dlg.setup(shown)
        if dlg.exec_() == QDialog.Accepted:
            updated = dlg.get_updated_settings()
            changed = {k: v for k, v in updated.items() if current.get(k) != v}
            saved = True
            if changed:
                # set_all over the FULL dict: the dialog only saw a slice, so
                # writing `updated` alone would drop every key it was not shown.
                current.update(changed)
                saved = settings.set_all(current, source="forwarder Settings dialog")
                if saved:
                    self.log.info("Forwarder settings changed: %s",
                                  ", ".join(sorted(changed)))
                    # A new receiver port or token applies now (it reads the file).
                    self._url_source.restart_if_changed()
                else:
                    # This PolySettings is thrown away when the dialog closes,
                    # and the forwarder reads everything back from the file, so
                    # an unsaved change here is simply lost. save() no longer
                    # raises, so say so rather than close as if it worked.
                    message_box.warning(
                        None, _("PolyForwarder settings"),
                        _("The settings could not be saved to the settings file, "
                          "so they will not take effect. Another program may be "
                          "holding it open. Try again, or see the log."))
            # `ui_theme` may be among them — apply it now rather than at the
            # next restart.
            self.set_style()
            if "ui_language" in changed and saved:
                from polyhost.gui import i18n_qt
                i18n_qt.offer_language_restart(changed["ui_language"], self._restart_for_language)
        dlg.close()

    def _pair_clicked(self):
        """Save the keyboard computer's code; RPC mode with it needs a restart."""
        from polyhost.gui.forwarder_pairing import ask_pairing_code
        if not ask_pairing_code(log=self.log):
            return
        answer = QMessageBox.question(
            None, _("Pair with the Keyboard Computer"),
            _("Paired. The forwarder uses the authenticated connection from its next "
              "start. Restart it now?"))
        if answer == QMessageBox.Yes:
            self.log.info("Restarting the forwarder to use the pairing.")
            self.wants_restart = True
            self.quit_app()

    def _switch_to_keyboard_mode(self):
        """Clear start_as_forwarder and restart: this computer then starts as the tray app
        that owns a keyboard (main_app re-execs once the loop unwinds)."""
        from polyhost.services import start_mode
        from polyhost.settings import PolySettings
        answer = QMessageBox.question(
            None, _("Switch to Keyboard Mode"),
            _("This computer will stop reporting its windows to a keyboard computer, and "
              "start as the PolyKybd tray app for a keyboard plugged in here. Restart now?"))
        if answer != QMessageBox.Yes:
            return
        if not start_mode.set_start_as_forwarder(PolySettings(), False,
                                                 source="Switch to Keyboard Mode"):
            message_box.warning(
                None, _("Switch to Keyboard Mode"),
                _("The settings could not be saved to the settings file, so they will not take "
                  "effect. Another program may be holding it open. Try again, or see the "
                  "log."))
            return
        self.log.info("Switching to keyboard mode: restarting.")
        self.wants_restart = True
        self.quit_app()

    def _offer_to_pair(self):
        """After "Switch to Forwarder": a forwarder finds the keyboard computer only over
        the paired connection, so offer to pair now instead of leaving the status row at
        "needs a paired forwarder"."""
        answer = QMessageBox.question(
            None, _("Pair with the Keyboard Computer"),
            _("This computer now reports its windows to a keyboard computer. Pair it with "
              "that computer now? You need the code from AI Agents → Pair a Forwarder… in "
              "the keyboard computer's tray menu."))
        if answer == QMessageBox.Yes:
            self._pair_clicked()

    def _restart_for_language(self):
        """Restart the forwarder (main_app re-execs once the loop unwinds)."""
        self.log.info("Restarting the forwarder to apply the UI language.")
        self.wants_restart = True
        self.quit_app()

    def _about_info_html(self):
        """The boxed block: what this forwarder is relaying, and how."""
        transport = (_f("authenticated RPC (port {port})", port=self._report_port)
                     if self._report_rpc
                     else _("legacy plaintext TCP relay"))
        # TRANSLATORS: the forwarder's relay state, shown in brackets after its target
        state = (_("paused") if self.paused else
                 _("reaching the keyboard machine") if self.relay_ok else
                 _("not reaching the keyboard machine") if self.relay_ok is False
                 else _("starting up"))
        rows = [
            _("<b>Mode:</b> forwarder — no keyboard attached to this machine"),
            _f("<b>Target:</b> {target}", target=self._target_text())
            + f" <span style='color:gray;'>({state})</span>",
            _f("<b>Window reports:</b> {transport}", transport=transport),
        ]
        if self.host_file:
            rows.append(_f("<b>Host file:</b> {path}", path=self.host_file))
        if self._found_address_in_use():
            rows.append(_("<b>Keyboard computer:</b> found from the Remote Desktop or "
                          "NoMachine connection"))
        return about_dialog.rows_html(rows)

    def _about_env_html(self):
        import platformdirs
        return about_dialog.rows_html([
            _f("<b>Config:</b> {path}", path=platformdirs.user_config_dir('PolyHost')),
            _f("<b>Logs:</b> {path}", path=os.getcwd()),
        ], muted=True)

    def show_about_dialog(self):
        """The same About dialog the tray app shows, with forwarder content.

        It used to be a webbrowser.open() straight to ko-fi, which told a user
        on the forwarder machine nothing about the version, the relay target or
        the transport — the three things every forwarding problem turns out to
        be about. The Discord link that "Get Support" used to be is one of the
        project links in here."""
        import platform
        from PyQt5.QtCore import qVersion
        dlg = about_dialog.build_about_dialog(
            title=_("About PolyKybdHost (forwarder)"),
            icon_name="fcolor.png",
            heading=about_dialog.heading_html(
                __version__,
                " &nbsp;·&nbsp; " + _f("HID protocol P{protocol}", protocol=__protocol__),
                f"Python {platform.python_version()} · Qt {qVersion()} · "
                # TRANSLATORS: the run mode in the About dialog's environment line
                f"{platform.system()} · {_('forwarder')}"),
            description=_(
                "Forwarder mode: this machine has no keyboard. It watches the "
                "active window here and relays it to the PolyKybdHost running "
                "on the machine the keyboard is plugged into."),
            boxed=self._about_info_html(),
            muted=self._about_env_html(),
            diagnostics_cb=self._diagnostics_text,
            clipboard=self.clipboard())
        QTimer.singleShot(0, lambda: position_near_tray(dlg, self.tray))
        dlg.exec_()


    # ------------------------------------------------------------------
    # Host-app update (mirrors the tray app's flow, host-only — no firmware,
    # since the forwarder has no device). Threads marshal back via _update_bridge.
    # ------------------------------------------------------------------
    def _on_update_clicked(self):
        from polyhost.services.updater import UpdateChecker
        if self._update_installer is not None and self._update_installer.is_alive():
            return
        if self._update_checker is not None and self._update_checker.is_alive():
            return
        self.update_action.setText(_("Checking for updates..."))
        ub = self._update_bridge
        self._update_checker = UpdateChecker(
            current_fw_version=None,   # host-only: the forwarder owns no keyboard
            on_update_available=lambda rel: ub.available.emit(rel),
            on_host_no_update=lambda: ub.no_update.emit(),
            on_error=lambda msg: ub.error.emit(msg),
        )
        self._update_checker.start()

    def _on_update_available(self, release):
        from polyhost.gui.update_dialog import confirm_update
        from polyhost.services.updater import dialog_release_name
        self.update_action.setText(_("Check for updates..."))
        message = _f("Version {version} is available.", version=release.version)
        if not confirm_update(_("Update PolyKybdHost"), message,
                              notes=getattr(release, "notes", ""),
                              html_url=getattr(release, "html_url", ""),
                              release_name=dialog_release_name(release),
                              question=_("Download, install, and restart the forwarder now?")):
            return
        self._run_update_installer(release)

    def _on_no_update(self):
        self.update_action.setText(_("Check for updates..."))
        message_box.information(
            None, _("PolyKybdHost Update"),
            _f("You are running the latest version (v{version}).", version=__version__))

    def _on_check_error(self, msg):
        self.update_action.setText(_("Check for updates..."))
        message_box.warning(
            None, _("PolyKybdHost Update"),
            _f("Could not check for updates:\n\n{error}\n\nRun with --dev 1 for details.",
               error=msg))

    def _run_update_installer(self, release):
        from polyhost.services.updater import UpdateInstaller
        if self._update_installer is not None and self._update_installer.is_alive():
            return
        self.update_action.setEnabled(False)
        dlg = StableProgressDialog(
            _f("Downloading v{version}…", version=release.version), "", 0, 100)
        dlg.setWindowTitle(_("PolyKybdHost Update"))
        dlg.set_headline(update_headline(release.version))
        dlg.setCancelButton(None)
        dlg.setMinimumDuration(0)
        # Same size as the tray's update dialog. The label no longer resizes
        # the dialog, so it needs room for the longest message up front.
        dlg.setFixedSize(px(400), px(120))
        dlg.show()
        self._update_ui.attach(dlg)
        ub = self._update_bridge
        self._update_installer = UpdateInstaller(
            release,
            on_progress=lambda pct, m: ub.progress.emit(pct, m),
            on_finished_ok=lambda: ub.finished_ok.emit(),
            on_relay_needed=lambda path: ub.relay_needed.emit(path),
            on_failed=lambda m: ub.failed.emit(m),
        )
        self._update_installer.start()

    def _on_update_progress(self, percent, message):
        self._update_ui.on_progress(percent, message)

    def _on_update_done(self):
        self._update_ui.close()
        self.log.info("Update applied, restarting forwarder...")
        # Re-exec from a clean state after the event loop exits (see
        # `wants_restart` and main_app), not with os.execv from inside this
        # slot while the tray/timer are still live — exactly like the daemon.
        self.wants_restart = True
        self.quit_app()

    def _on_relay_needed(self, relay_path):
        """Windows: some files were locked; a relay script finishes the copy
        once we exit. Spawned through the shared controller so it gets the
        normalised (windowless) interpreter and updater.spawn_detached — this
        used to be a bare Popen on sys.executable, which left the restarted
        forwarder owning a console window and dying with any job object."""
        if not self._update_ui.stage_relay(relay_path):
            # Nothing will finish the locked-file copy if we exit now, and the
            # tree is already partially rewritten — surface it and stay up.
            # The log keeps the English; the dialog shows the translation.
            relay_failed = N_("Could not start the update relay; the update is "
                              "incomplete. See the log for details.")
            self._on_update_failed(relay_failed, shown=_(relay_failed))
            return
        # Brief pause so the user sees the "Restarting" label before we vanish.
        QTimer.singleShot(1200, self.quit)

    def _on_update_failed(self, message, shown=None):
        self._update_ui.close()
        self.update_action.setEnabled(True)
        self.log.error("Update failed: %s", message)
        from polyhost.services.updater import fix_commands_from_message
        show_copyable_error(_("Update failed"), _("The update did not finish."),
                            translate_message(message) if shown is None else shown,
                            commands=fix_commands_from_message(message))

    def quit_app(self):
        self.icon_manager.set_disconnected()
        self.is_closing = True
        if self._report_session is not None:
            self._report_session.close()
        self._note_agent_target(None)
        self._url_source.close()
        # Tear the tray icon down before the loop exits so a re-exec (update
        # restart) doesn't leave a stale icon behind / a doubled tray.
        try:
            self.tray.hide()
        except Exception:  # noqa: BLE001 — tray teardown must never block quit
            pass
        self.quit()

    def active_window_reporter(self):
        """One tick of the window reporter, which never raises.

        ⚠️ This is a self-re-arming QTimer loop. PyQt5 turns an exception in a slot into
        `sys.excepthook` and then `qFatal()`, and the re-arm sits at the END of the tick,
        so one exception ended the forwarder for good: 2026-11-25, the GNOME/Wayland
        reporter returned a reply the window backend could not read, the call at the top
        of the tick raised, and the process died at 11:26:49 with the keyboard machine
        left on the last window."""
        try:
            self._active_window_tick()
        except Exception as e:  # noqa: BLE001 - one bad tick must not end the loop
            now = time.monotonic()
            if now - getattr(self, "_reporter_error_at", float("-inf")) >= 60.0:
                self._reporter_error_at = now
                self.log.warning("Window reporter tick failed: %s: %s "
                                 "(logged at most once a minute)", type(e).__name__, e,
                                 exc_info=True)
            if not self.is_closing:
                QTimer.singleShot(UPDATE_CYCLE_MSEC, self.active_window_reporter)

    def _active_window_tick(self):
        if self.paused:
            # Keep the timer alive but send nothing. The window state is
            # deliberately NOT tracked while paused: self.win/self.title stay
            # where they were, and toggle_pause clears them so resuming
            # re-sends immediately rather than deduping against a window the
            # keyboard machine never heard about.
            if not self.is_closing:
                QTimer.singleShot(UPDATE_CYCLE_MSEC, self.active_window_reporter)
            return
        # ⚠️ The accept timer counts REAL time, floored at the nominal cycle.
        # Adding the nominal alone assumed the tick cost nothing: it takes six
        # ticks to accept a switch, so on macOS, where pywinctl spends two
        # `osascript` processes per `getActiveWindow()` and a tick measured
        # 2.30 s median, a 1 s debounce became 15 s and any app the user left
        # sooner never reached the keyboard at all (field bundle 2026-10-16).
        # The same fix and the same reasoning as
        # `handler.active_window.OverlayHandler._tick_elapsed_msec` -- this is
        # the second copy of that timer, on the other machine.
        #
        # `heartbeat_msec` counts the same way, and had the same inflation:
        # HEARTBEAT_MSEC is 15 s, and 60 ticks of 2.5 s made the resend that
        # lets the keyboard machine catch up fire every 150 s instead.
        now = time.monotonic()
        previous, self._last_tick_at = self._last_tick_at, now
        elapsed = (UPDATE_CYCLE_MSEC if previous is None
                   else max(UPDATE_CYCLE_MSEC, int((now - previous) * 1000)))
        self.last_update_msec += elapsed
        self.heartbeat_msec += elapsed
        win = pwc.getActiveWindow()
        if win:
            try:
                if self.prev_win != win:
                    self.prev_win = win
                    self.last_update_msec = 0
                if self.last_update_msec >= NEW_WINDOW_ACCEPT_TIME_MSEC:
                    #just to limit the time value:
                    self.last_update_msec = NEW_WINDOW_ACCEPT_TIME_MSEC * 2
                    # PolyHost's own windows travel as `polyhost`, not as
                    # the interpreter, so the keyboard draws our mark for them.
                    # `activeWindow()` is Qt's own answer to "is one of OUR
                    # windows focused" and needs no pid.
                    pid = window_pid(win)
                    app_name = own_app_name(app_name_for(win), pid,
                                            self.activeWindow() is not None)
                    # Same rename as the handler: the taskbar and desktop are
                    # explorer.exe but must not get File Explorer's keycaps.
                    app_name = shell_app_name(app_name, win.getHandle())
                    if is_python_runtime(app_name) and pid not in self._told_python_owner:
                        self._told_python_owner.add(pid)
                        self.log.info("Window '%s' belongs to a Python process"
                                      " that is not PolyHost (%s)", win.title,
                                      describe_python_owner(pid))
                    # None for every non-browser app, and for a browser whose
                    # extension report is stale/unfocused — so a URL can never
                    # linger onto the wrong window.
                    url = self._url_source.current_url(app_name)
                    changed = (
                        self.win is None
                        or win.getHandle() != self.win.getHandle()
                        or win.title != self.title
                        or self._url_dirty
                    )
                    heartbeat = (AGENT_HEARTBEAT_MSEC if getattr(self, "_agents_fast", False)
                                 else HEARTBEAT_MSEC)
                    resend = False
                    if self._resend_when_host and self._resolve_host():
                        # A host exists now, and the last report found none: send this
                        # window at once. The relay's backoff is cleared on purpose,
                        # because the host it was waiting for has just appeared.
                        self._resend_when_host = False
                        self._relay.reset()
                        resend = True
                    if changed or resend or self.heartbeat_msec >= heartbeat:
                        self.win = win
                        self.title = win.title
                        self._url_dirty = False
                        handle = win.getHandle()
                        if changed:
                            # Someone uses this computer: let the watcher look for
                            # the connection (a heartbeat does not count).
                            watcher = self._watcher()
                            if watcher:
                                watcher.touch()
                        self.send_to_host(handle, self.title, app_name, url=url)
                        if changed:
                            # ⚠️ %s, never %d -- the handle is a TUPLE on macOS
                            # (pywinctl `MacOSWindow.getHandle()`), and the
                            # TypeError lands in the `except` below, which
                            # reports it as "Exception in window reporter" and
                            # relays nothing. Same defect, and the same one-line
                            # fix, as `ActiveWindow.log_win`.
                            self.log.info("Active App: '%s' %s %s", self.title, app_name, handle)
                        else:
                            self.log.debug("Heartbeat: '%s' %s %s", self.title, app_name, handle)
                        self.heartbeat_msec = 0
            except Exception as e:
                self.log.warning("Exception in window reporter: %s", e)
        elif self.win:
            # ⚠️ A lost window waits for the same accept delay as a new one,
            # as `OverlayHandler._decide_active_window` does since #531. On
            # KDE Wayland the backend reports no window for ONE tick and then
            # the same window again, about every 10 s. Sent at once, the empty
            # report and the window that follows are two remote changes on the
            # keyboard machine: a DISABLE, then the whole overlay set again,
            # whose `set_idle(False)` takes the keyboard out of Eden.
            if self.prev_win is not None:
                self.prev_win = None
                self.last_update_msec = 0
            if self.last_update_msec >= NEW_WINDOW_ACCEPT_TIME_MSEC:
                self.log.info("No active window")
                self.win = None
                self.title = None
                self.heartbeat_msec = 0
                self.send_to_host(0, "", "")

        if not self.is_closing:
            QTimer.singleShot(UPDATE_CYCLE_MSEC, self.active_window_reporter)
        else:
            self.log.info("No more active window reporting.")
