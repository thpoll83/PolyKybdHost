import functools
from collections import namedtuple
import logging
from logging.handlers import RotatingFileHandler
import os
import platform
import subprocess
import sys
import threading
import time

from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtWidgets import (
    QApplication,
    QSystemTrayIcon,
    QMenu,
    QAction,
    QDialog,
    QMessageBox,
    QProgressDialog, )

from polyhost.gui import message_box
from polyhost import i18n
from polyhost.i18n import _, _f, _nf, N_, translate_message
from polyhost.core.events import FLASH_KIND_DOOMPACK, FLASH_KIND_DOOMWAD, FLASH_KIND_FONTPACK
from polyhost.core.window_timing import NEW_WINDOW_ACCEPT_TIME_MSEC
from polyhost.device import bulk_pipe
from polyhost.device.split_link import is_split_link_failure
from polyhost.gui.file_dialogs import get_open_file_name
from polyhost.gui.get_icon import get_icon
from polyhost.gui import i18n_qt
from polyhost.services import log_bundle
from polyhost.gui.theme import apply_theme
from polyhost.services import os_theme
from polyhost.services.os_theme import THEME_AUTO
from polyhost.services.fw_keymap_changes import keymap_changes
from polyhost.settings import read_setting
from polyhost.gui.update_ui import UpdateProgressController, update_headline
from polyhost.gui.update_dialog import confirm_update
from polyhost.gui.tray_notify import (balloons_are_delivered, updates_menu_title,
                                      updates_tooltip)

from polyhost.gui import keyboard_settings
from polyhost.gui.ui_kit import px
from polyhost.gui.icon_state_manager import IconStateManager
from polyhost.gui.qt_crash import install_qt_message_handler
from polyhost.gui.tray_wait import TrayVisibilityWaiter
from polyhost.gui.log_viewer import LogViewerDialog
from polyhost.gui.keyboard_editor import ICONS, KEYS, LANGUAGES, KeyboardEditor
from polyhost.gui.layout_dialog.kb_layout_dialog import KbLayoutDialog
from polyhost.gui.settings_dialog import SettingsDialog
from polyhost.gui.cmd_menu import CommandsSubMenu
from polyhost.gui.menu_fetch import MenuFetcher, ok_value
from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
from polyhost.input.macos_helper import MacOSInputHelper
from polyhost.input.win_helper import WindowsInputHelper
from polyhost.input.unicode_input import wincompose_running
from polyhost.services import linux_udev, wincompose_install
from polyhost.services.lang_regions import LANG_REGION_ORDER, custom_flag, home_country, layout_note, region_of
from polyhost.services.unicode_cache import UnicodeCache
from polyhost._version import __version__, __protocol__

from polyhost.services.updater import (
    UpdateChecker, UpdateInstaller, FwUpDownloader, discard_fw_download,
    AUTO_CHECK_INTERVAL_S, claim_automatic_check, fix_commands_from_message,
    dialog_release_name, format_release_date)
from polyhost.gui.hid_fw_up_dialog import HidFwUpDialog
from polyhost.gui.split_link_dialog import show_split_link_help
from polyhost.gui.progress_dialog import StableProgressDialog
from polyhost.gui.dialog_util import bring_to_front, position_near_tray
from polyhost.gui import about_dialog
from polyhost.gui.worker_bridge import WorkerBridge
from polyhost.server.control_server import ControlServer

IS_PLASMA = os.getenv("XDG_CURRENT_DESKTOP") == "KDE"

# Project links are in gui/about_dialog (PROJECT_LINKS), shared with the
# forwarder, so the two About dialogs cannot drift.

UPDATE_CYCLE_MSEC = 250
RECONNECT_CYCLE_MSEC = 1000
PERIODIC_10MIN_CYCLE_MSEC = 1000*60*10

def sort_by_country_abc(item):
    return home_country(item)


def get_lang_and_country(combined : str):
    return combined[:2], combined[2:]


from polyhost.gui.error_dialog import show_copyable_error
from polyhost.util.log_util import DEBUG_DETAILED, MultiLineFormatter, make_stream_handler, make_collapse_handler


# Shared size of the update, firmware and WinCompose progress dialogs: fits
# three wrapped label lines, the bar and Cancel.
_UPD_DLG_W = 400
_UPD_DLG_H = 120


def _fw_version_str(version):
    """The keyboard's firmware version as a ``"1.9.0"`` string, or None.

    ⚠️ In-process, ``PolyCore.kb_sw_version`` is a LIST of ints; in client mode
    the status' ``fw_version`` is a STRING. ``check_fw_latest`` calls
    ``.lstrip`` and crashes on the list."""
    if isinstance(version, (list, tuple)):
        return ".".join(str(x) for x in version) or None
    return str(version) if version else None


def _msgbox(icon, title: str, text: str,
            buttons=QMessageBox.Ok, default=None) -> int:
    """A modal message box with no parent; see ``gui/message_box.py``."""
    return message_box.message(icon, title, text, buttons, default)


def _progress_dlg(label: str, title: str, tray_icon=None, on_cancel=None,
                  headline: str = "") -> QProgressDialog:
    dlg = StableProgressDialog(label, None, 0, 100, None)
    dlg.setWindowTitle(title)
    if headline:
        dlg.set_headline(headline)
    dlg.setWindowFlag(Qt.WindowStaysOnTopHint, True)
    dlg.setMinimumDuration(0)
    dlg.setAutoClose(False)
    if on_cancel is not None:
        # Keep the dialog on screen after Cancel is pressed (showing "Cancelling…")
        # until the worker actually stops and the caller closes it.
        dlg.setAutoReset(False)
        dlg.setCancelButtonText(_("Cancel"))
        dlg.canceled.connect(on_cancel)
    else:
        dlg.setCancelButton(None)
    dlg.setValue(0)
    dlg.setFixedSize(px(_UPD_DLG_W), px(_UPD_DLG_H))
    layout = dlg.layout()
    if layout is not None:
        m = layout.contentsMargins()
        layout.setContentsMargins(m.left(), m.top(), m.right(),
                                  m.bottom() + px(_UPD_DLG_H) // 10)
    dlg.show()
    # Snap to the tray corner like HidFwUpDialog (defer a tick so the WM has
    # finalised the frame size); harmless when no tray icon is available.
    QTimer.singleShot(0, lambda: position_near_tray(dlg, tray_icon))
    return dlg



# The font-pack transport also carries the doom game data and engine pack.
# One full message per kind, not a noun inserted into one sentence: gender and
# article change the sentence in most languages.
_FlashTexts = namedtuple("_FlashTexts", "start progress done failed")
_FLASH_TEXTS = {
    FLASH_KIND_FONTPACK: _FlashTexts(
        start=N_("Updating keyboard font pack — please wait, do not unplug…"),
        progress=N_("PolyKybd — updating font pack ({percent}%)"),
        done=N_("Keyboard font pack is up to date."),
        failed=N_("Font pack update failed: {error}"),
    ),
    FLASH_KIND_DOOMWAD: _FlashTexts(
        start=N_("Updating keyboard game data — please wait, do not unplug…"),
        progress=N_("PolyKybd — updating game data ({percent}%)"),
        done=N_("Keyboard game data is up to date."),
        failed=N_("Game data update failed: {error}"),
    ),
    FLASH_KIND_DOOMPACK: _FlashTexts(
        start=N_("Updating keyboard engine pack — please wait, do not unplug…"),
        progress=N_("PolyKybd — updating engine pack ({percent}%)"),
        done=N_("Keyboard engine pack is up to date."),
        failed=N_("Engine pack update failed: {error}"),
    ),
}


def _flash_kind(payload):
    """The payload's flash kind, a font pack when absent or unknown (older cores)."""
    kind = (payload or {}).get("kind")
    return kind if kind in _FLASH_TEXTS else FLASH_KIND_FONTPACK


class PolyHost(QApplication):
    def __init__(self, log_level, verbosity=0, developer=False, ignore_version=False,
                 client_mode=False, endpoint=None, connect_retry=False, dev_source="setting"):
        super().__init__(sys.argv)
        # Wall-clock start, for the About dialog's uptime line.
        self._start_time = time.monotonic()
        # Per-feature support of the connected firmware (feature -> bool), from the
        # reconnect/status payload. See self.supports().
        self._capabilities = {}
        # Newer-firmware dialog guard (see _maybe_prompt_newer_firmware): the ~1 s
        # reconnect probe must not re-raise or stack the modal.
        self._newer_fw_prompt_open = False
        self._newer_fw_prompted_proto = None
        # The Developer submenu (created only in developer mode), kept reachable
        # so it stays enabled in newer-firmware safe mode. None when off.
        self._developer_menu = None
        # Tray-only app: keep it out of the macOS Dock (no-op elsewhere).
        from polyhost.util.macos_ui import hide_dock_icon
        hide_dock_icon()
        # ⚠️ An accessory app is never made active by opening a window, so without
        # this filter every tray dialog opens behind the current app. One filter covers
        # all show()/exec_() sites. See `gui.dialog_util.install_front_on_show`.
        from polyhost.gui.dialog_util import install_front_on_show
        install_front_on_show(self)
        from polyhost.gui.app_events import favour_gui_thread
        favour_gui_thread()
        # `verbosity` is the log level (--dev N); `developer` shows the developer tools
        # (--dev or the developer_mode setting). Kept separate so the setting does not
        # turn the log to DEBUG.
        fmt = "[%(asctime)s] %(levelname)-7s {%(filename)s:%(lineno)d} %(message)s" if verbosity>0 else "[%(asctime)s] %(levelname)-7s %(message)s"
        level = DEBUG_DETAILED if verbosity>1 else log_level

        file_handler = RotatingFileHandler(
            filename="host_log.txt",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8"
        )
        file_handler.setFormatter(logging.Formatter(fmt))

        stream_handler = make_collapse_handler(make_stream_handler(fmt))
        file_handler = make_collapse_handler(file_handler)

        logging.basicConfig(level=level, handlers=[file_handler, stream_handler])
        self.log = logging.getLogger('PolyHost')
        # Qt diagnostics (including PyQt's qFatal before an abort) go to stderr, which
        # is /dev/null under pythonw. Route them to the log.
        install_qt_message_handler(self.log)

        # Not shown unconditionally: at logon the notification area may not exist yet,
        # and an icon added then is lost for the session (see gui/tray_wait.py).
        self.tray = QSystemTrayIcon(parent=self)
        # The tray's resting tooltip, and what _refresh_tray_tooltip falls back
        # to once a flash or a pending update stops claiming it.
        self._idle_tooltip = f"PolyKybdHost {__version__}"
        # Channel to the keyboard as the core last reported it: "pipe", "hid"
        # or None. Colours the tray mark and names itself in the tooltip.
        self._transport = None
        self._link_rate_mbps = None
        self.icon_manager = IconStateManager(self, False, self._idle_tooltip)
        self._tray_waiter = TrayVisibilityWaiter(
            show=lambda: self.tray.setVisible(True),
            is_available=QSystemTrayIcon.isSystemTrayAvailable,
            log=self.log)
        self._tray_waiter.start()

        self.keeb_log = logging.getLogger("PolyKybdConsole")
        self.keeb_log.setLevel(logging.INFO)  # Set log level for logger 'b'

        # Write the keyboard console to a file only when this process owns the device.
        # In --connect client mode the daemon writes polykybd_console.txt; a second
        # RotatingFileHandler on the same file would fight its rotation.
        if client_mode:
            self.keeb_log.addHandler(logging.NullHandler())
        else:
            file_handler = RotatingFileHandler(
                filename="polykybd_console.txt",  # Separate log file for 'b'
                maxBytes=5 * 1024 * 1024,  # 5 MB
                backupCount=3,
                encoding="utf-8"
            )
            file_handler.setFormatter(MultiLineFormatter(fmt="[%(asctime)s] %(message)s"))
            self.keeb_log.addHandler(file_handler)
        self.keeb_log.propagate = False

        self._ignore_version = ignore_version
        if ignore_version:
            self.log.warning("--ignore-version active: firmware version/protocol checks will be bypassed")

        # Core events fire on core/worker threads; the bridge's queued signal moves them
        # to the Qt main thread. Event names must match _on_job_done
        # (polyhost/core/events.py).
        self.bridge = WorkerBridge()
        # noinspection PyUnresolvedReferences
        self.bridge.job_done.connect(self._on_job_done)

        # In-process: a Qt-free PolyCore owns the device stack and HID worker. Client
        # mode (`--connect`): RemoteCore proxies the core of another process over the
        # control socket; there are no device objects here.
        self.client_mode = client_mode
        if client_mode:
            from polyhost.client.remote_core import RemoteCore
            from polyhost.cli.polyctl import RpcError
            from polyhost.settings import PolySettings
            from polyhost.device.device_settings import DeviceSettings
            if connect_retry:
                # The daemon was just spawned and may still be booting: connect in the
                # background so the tray appears now.
                self.core = RemoteCore.connect_deferred(self.log, address=endpoint or None)
            else:
                try:
                    self.core = RemoteCore.connect(self.log, address=endpoint or None)
                except (RpcError, OSError, EOFError) as e:
                    self.log.error("Cannot reach a running PolyKybdHost core (%s)", e)
                    print(f"error: cannot connect to a PolyKybdHost core ({e}). "
                          "Start one first (e.g. `python -m polyhost --headless`).",
                          file=sys.stderr)
                    sys.exit(1)
            # The daemon owns the device objects. Client-side settings feed the input helper.
            self.keeb = None
            self.worker = None
            self.device_mgr = None
            self.overlay_handler = None
            self.poly_settings = PolySettings()
            self.device_settings = DeviceSettings()
            # Whether the first connected status render (language-menu build) has
            # run — the client likely missed the daemon's fresh-connect event.
            self._remote_connected_rendered = False
        else:
            # Imported here: PolyCore pulls in pvlib/pandas/scipy, which client mode does
            # not need and which delays the tray.
            from polyhost.core.poly_core import PolyCore
            # numpy and Pillow load on the first overlay decode; load them now
            # instead, while the keyboard connects (util/preload.py).
            from polyhost.util import preload
            preload.start(self.log)
            self.core = PolyCore(log=self.log, ignore_version=ignore_version,
                                 start_worker=False,
                                 allow_key_injection=developer, agent_store=True)
            self.keeb = self.core.keeb
            self.worker = self.core.worker
            self.device_mgr = self.core.device_mgr
            self.poly_settings = self.core.poly_settings
            self.device_settings = self.core.device_settings
            self.overlay_handler = self.core.overlay_handler
        self.core.subscribe(self._on_core_event)
        # No first-run telemetry dialog, on purpose. See docs/telemetry.md.

        self.setApplicationName('PolyHost')

        self.setQuitOnLastWindowClosed(False)
        self.is_closing = False
        # Set when a self-update lands: main_app re-execs after exec_() returns
        # (clean, fully-unwound loop) instead of os.execv from inside a slot.
        self.wants_restart = False
        self.developer_mode = developer
        # "setting" when developer mode and the log detail came from the
        # settings, else the flag that set them for this run ("--dev").
        self.dev_source = dev_source

        # Create the menu
        self.log.debug("Building menu...")
        self.set_style()
        self.menu = QMenu()

        self.status = QAction(get_icon("sync.svg"), _("Waiting for PolyKybd..."), parent=self)
        self.status.setToolTip(_("Press to pause connection"))
        # noinspection PyUnresolvedReferences
        self.status.triggered.connect(self.pause)
        self.exit = QAction(get_icon("power.svg"), _("Quit"), parent=self)
        # noinspection PyUnresolvedReferences
        self.exit.triggered.connect(self.quit_app)
        # Client mode only: plain Quit leaves the daemon running; this action stops it too.
        self.exit_with_daemon = None
        self._daemon_stop_pending = False   # a shutdown request is waiting for its reply
        if client_mode:
            self.exit_with_daemon = QAction(get_icon("power_off.svg"),
                                            _("Quit && stop background daemon"), parent=self)
            # noinspection PyUnresolvedReferences
            self.exit_with_daemon.triggered.connect(self.quit_app_and_daemon)
        # "Get Support" is no longer a separate menu item — its Discord link now
        # lives in the About dialog (keeps the tray menu shorter).
        self.about = QAction(get_icon("info.svg"), _("About"), parent=self)
        # noinspection PyUnresolvedReferences
        self.about.triggered.connect(self.show_about_dialog)

        # Integrations (gui/integrations_dialog.py): local files only, no keyboard needed.
        self.integrations_dialog = None
        self.integrations_action = QAction(get_icon("extension.svg"), _("Integrations…"),
                                           parent=self)
        # noinspection PyUnresolvedReferences
        self.integrations_action.triggered.connect(lambda: self.open_integrations())

        self.settings_dialog = QAction(get_icon("settings.svg"), _("Settings..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.settings_dialog.triggered.connect(self.open_settings)

        self.log_dialog = QAction(get_icon("log.svg"), _("Log file..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.log_dialog.triggered.connect(self.open_log)
        self.log_viewer = None

        # Guided report: describe the problem, bundle the logs, open a pre-filled
        # issue. "Collect logs..." is the manual path.
        self.report_problem_action = QAction(get_icon("feedback.svg"),
                                             _("Report a Problem..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.report_problem_action.triggered.connect(self.open_report_problem)
        self.report_problem_dialog = None
        self.crash_alert_dialog = None
        self.boot_loop_dialog = None
        self.problem_alert_dialog = None
        self._client_problem_handler = None
        if self.client_mode:
            # The tray is a separate process from the daemon, so its errors need their own
            # handler. In-process, the core's root-logger handler covers the GUI.
            self._install_client_problem_handler()

        # The logs are several rotating files, and in daemon mode the daemon's
        # matter most: this bundles them.
        self.collect_logs_action = QAction(get_icon("archive.svg"),
                                           _("Collect logs..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.collect_logs_action.triggered.connect(self.open_log_bundle)
        self.log_bundle_dialog = None

        # Reads both crash-record halves on demand (cmd 39) and copies the text, for a
        # record the alert missed. Gated in managed_connection_status.
        self.crash_record_action = QAction(get_icon("bug_report.svg"),
                                           _("Read keyboard crash record"), parent=self)
        self.crash_record_action.setToolTip(
            _("Read the keyboard's last crash record from both halves and copy it "
              "to the clipboard."))
        # noinspection PyUnresolvedReferences
        self.crash_record_action.triggered.connect(self.read_crash_records)

        self.fontpack_inspector_action = QAction(get_icon("frame_inspect.svg"), _("Inspect Font Packs..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.fontpack_inspector_action.triggered.connect(self.open_fontpack_inspector)

        self.current_lang = None
        self._os_typing = {}       # core.layout_types_language(): can the keyboard type it
        self._os_user_tag = None   # the user language the OS was switched for, else None
        self.keeb_lang_menu = None
        self.debug_lang_menu = None

        self.unicode_cache = UnicodeCache()
        #self.reconnect()
        self.menu.addAction(self.status)
        # Explicit menu entry; clicking the status line also pauses.
        # TRANSLATORS: menu action (verb): pause the keyboard connection.
        self.pause_action = QAction(get_icon("pause_circle.svg"), _("Pause"), parent=self)
        # noinspection PyUnresolvedReferences
        self.pause_action.triggered.connect(self.pause)
        self.menu.addAction(self.pause_action)
        # Re-opens the newer-firmware dialog so a user can leave safe mode without a
        # restart. Visible only while safe mode is on.
        self.newer_fw_action = QAction(get_icon("sync_problem.svg"),
                                       _("Firmware newer than this app \u2014 safe mode\u2026"),
                                       parent=self)
        self.newer_fw_action.setToolTip(_("Choose how to handle a keyboard whose firmware "
                                          "is newer than this host app."))
        # noinspection PyUnresolvedReferences
        self.newer_fw_action.triggered.connect(self._on_newer_fw_action)
        self.newer_fw_action.setVisible(False)
        self.menu.addAction(self.newer_fw_action)
        self.menu.addSeparator()
        # No language enumeration here: self.connected is still False, so the first
        # worker probe runs the full fresh-connect flow (enumerate_lang,
        # add_supported_lang, unicode mode, cache reset). Doing it here too ran it twice.
        # The language menu inserts itself at the top of the device group when created.

        # Device commands: Maintenance for normal users, the rest under Developer. Both
        # use CommandsSubMenu, which routes through the core so they work in both modes.
        # Submenus that show device state ask the core off the GUI thread
        # (gui/menu_fetch.py), so a stalled daemon cannot freeze the tray.
        self._menu_fetch = MenuFetcher(self, self.log)
        self.cmdMenu = CommandsSubMenu(self)
        # Refreshes a copied browser extension to this install's version
        # (services/browser_extension.py). On a thread; never raises.
        import threading
        from polyhost.services import browser_extension
        threading.Thread(target=browser_extension.update_if_outdated,
                         name="browser-extension-update", daemon=True).start()


        # AI agents on the number row (services/agents, firmware v31+). The registry is
        # host state, so the submenu works with no keyboard. Fixed entries are built
        # once; on open, core.agents_list() (off the GUI thread) updates only the switch
        # and agent rows.
        self.agents_menu = self.menu.addMenu(get_icon("terminal.svg"), _("AI Agents"))
        # The lazily built language menu inserts itself before this anchor, at the top
        # of the device group.
        self._lang_anchor = self.agents_menu.menuAction()
        self._build_agents_menu()
        # noinspection PyUnresolvedReferences
        self.agents_menu.aboutToShow.connect(self.refresh_agents_menu)

        # Drives the device through core.keymap_*, so it works in both modes.
        self.layout_editor = QAction(get_icon(ICONS[KEYS]), _("Configure Keymap"), parent=self)
        # noinspection PyUnresolvedReferences
        self.layout_editor.triggered.connect(self.open_layout_editor)
        self.menu.addAction(self.layout_editor)

        # The dialog says so when no keyboard is connected or its firmware is too old.
        self.user_languages_action = QAction(get_icon(ICONS[LANGUAGES]),
                                             _("Custom languages…"), parent=self)
        # noinspection PyUnresolvedReferences
        self.user_languages_action.triggered.connect(self.open_user_languages)
        self.keyboard_editor = None          # the window of both entries
        self.menu.addAction(self.user_languages_action)

        # Tutorials (gui/tutorials_dialog.py): YAML scripts that point at keys with the
        # focus ring (cmd 47, v32+). Top level so new users find them.
        self.tutorials_action = QAction(get_icon("school.svg"), _("Tutorials…"), parent=self)
        # noinspection PyUnresolvedReferences
        self.tutorials_action.triggered.connect(self.open_tutorials)
        self.tutorials_dialog = None
        self.tutorial_panel = None
        self.os_layout_offer = None
        self._related_layout = None      # InputHelper.related_layout() of the last switch
        self.menu.addAction(self.tutorials_action)

        self.menu.addSeparator()

        # --- Updates: every "get something newer" path in one place -------------
        self.updates_menu = self.menu.addMenu(get_icon("update.svg"), _("Updates"))

        self.update_action = QAction(get_icon("browser_updated.svg"), _("Check for host update..."), parent=self)
        # noinspection PyUnresolvedReferences
        self.update_action.triggered.connect(self._on_update_clicked)
        self.updates_menu.addAction(self.update_action)
        self._pending_release = None
        # Versions already offered through the no-balloon fallback dialog this session,
        # so the 6 h check timer does not reopen the modal for the same release.
        self._auto_prompted_host_version = None
        self._auto_prompted_fw_version = None
        # One check reports host THEN firmware, and a modal dialog dispatches
        # the second event while the first is open — see _fallback_prompt.
        self._fallback_prompt_busy = False
        self._fallback_prompt_queue = []
        self._update_checker = None
        # A firmware check asked for while a host-only check was in flight;
        # `_on_update_check_finished` runs it once that check ends.
        self._update_check_fw_retry = False
        # A manual "Check for updates" asked for while an automatic check was
        # in flight; `_on_update_check_finished` re-runs it as a manual check.
        self._update_manual_retry = False
        # The same for a click on the firmware row.
        self._update_manual_fw_retry = False
        # Part of the check a firmware click started failed. If the click has no answer
        # when the check ends, `_on_update_check_finished` offers the known release.
        self._manual_fw_check_failed = False
        # Client mode: the firmware version the last status render knew, None without a
        # keyboard. See `_check_updates_on_connect`.
        self._fw_version_rendered = None
        self._update_installer = None
        self._update_ui = UpdateProgressController(self.log)
        self._await_manual_prompt = False
        # Per-check closures set by _start_update_check; called on the Qt main thread
        # via the bridge (see _on_job_done), as checker callbacks fire on its thread.
        self._update_check_error = None
        self._update_host_no_update = None
        self._update_fw_no_update = None


        # Checks GitHub for a newer firmware, downloads the .bin, then flashes it. In
        # client mode the download happens here and the daemon flashes the temp file
        # via the fw.flash RPC (see _on_fw_download_done).
        self.firmware_update_action = QAction(get_icon("memory.svg"),
                                              _("Check for firmware update\u2026"), parent=self)
        # noinspection PyUnresolvedReferences
        self.firmware_update_action.triggered.connect(self._on_fw_up_clicked)
        self.updates_menu.addAction(self.firmware_update_action)

        # The comparison is local (cached GET_ID block vs the shipped manifest), so the
        # entry can show the answer when the menu opens.
        self.fontpack_update_action = QAction(get_icon("font_download.svg"),
                                              _("Keyboard fonts"), parent=self)
        # noinspection PyUnresolvedReferences
        self.fontpack_update_action.triggered.connect(self._on_sync_fontpack_clicked)
        self.updates_menu.addAction(self.fontpack_update_action)
        # noinspection PyUnresolvedReferences
        self.updates_menu.aboutToShow.connect(self._refresh_fontpack_action)
        self._pending_fw_release = None
        # The tray tooltip has two writers (font-pack flash percentage, pending update);
        # only _refresh_tray_tooltip calls setToolTip.
        self._fontpack_flashing = False
        self._split_link_help_shown = False   # see _maybe_show_split_link_help
        self._fontpack_stale_shown = False    # see _on_fontpack_stale
        self._fontpack_tooltip = ""
        self._fw_up_downloader = None
        self._fw_up_progress = None
        # Mutable one-element cancel flag shared with the firmware-download thread
        # (set True to abort the GitHub .bin download); None while no download runs.
        self._fw_download_cancel = None
        self._await_manual_fw_prompt = False
        # Set in client mode to the downloaded temp .bin that the daemon flashes
        # asynchronously — cleaned up on the terminal flash event (_on_flash_done).
        self._pending_fw_tmp_path = None

        # WinCompose gives full unicode output on Windows (polyhost/input/unicode_input.py).
        # Offered only on Windows while it is not running. Works in client mode.
        self.wincompose_action = None
        self._wincompose_downloader = None
        self._wincompose_progress = None
        self._wincompose_cancel = None
        self._wincompose_was_running = None
        if platform.system() == "Windows":
            self.wincompose_action = QAction(get_icon("arrow_circle_down.svg"),
                                             _("Install WinCompose\u2026"), parent=self)
            # noinspection PyUnresolvedReferences
            self.wincompose_action.triggered.connect(self._on_install_wincompose_clicked)
            self.wincompose_action.setVisible(False)   # until the first probe
            self.updates_menu.addAction(self.wincompose_action)
            # Re-probe on menu open so the entry hides once WinCompose runs, without polling.
            # noinspection PyUnresolvedReferences
            self.menu.aboutToShow.connect(self._refresh_wincompose_action)

        # Linux: the udev rule that lets a non-root process open the keyboard's HID and
        # serial ports. Offered while the installed rule is missing a line of the
        # shipped file (services/linux_udev.py). Works in client mode.
        self.udev_action = None
        self._udev_thread = None
        self._udev_status = None
        if linux_udev.is_linux():
            self.udev_action = QAction(get_icon("usb.svg"),
                                       _("Allow access to the keyboard (udev rule)\u2026"),
                                       parent=self)
            # noinspection PyUnresolvedReferences
            self.udev_action.triggered.connect(self._on_install_udev_clicked)
            self.udev_action.setVisible(False)   # until the first check
            self.updates_menu.addAction(self.udev_action)
            # noinspection PyUnresolvedReferences
            self.menu.aboutToShow.connect(self._refresh_udev_action)

        # Editor plugins installed by Integrations > Editors are refreshed from this
        # install on a thread at every start (services/editor_plugins.py).
        from polyhost.services import editor_plugins
        editor_plugins.start_refresh_thread()

        # The OS theme can change while the tray runs; re-follow it on menu open.
        # noinspection PyUnresolvedReferences
        self.menu.aboutToShow.connect(self._refresh_theme)

        # --- Maintenance: the rare-but-legitimate repair actions ---------------
        self.cmdMenu.build_maintenance_menu(self.menu)

        # --- Developer: everything diagnostic / bulk, off by default -----------
        if developer:
            debug_menu = self.menu.addMenu(get_icon("bug_report.svg"), _("Developer"))
            self._developer_menu = debug_menu
            self.debug_lang_menu = debug_menu.addMenu(get_icon("translate.svg"), _("Change System Input Language"))
            # Font-pack inspector: offline tool (no device needed), so it's
            # available in both modes — kept behind developer mode.
            debug_menu.addAction(self.fontpack_inspector_action)
            if not self.client_mode:
                # The MRU inspector reads the in-process device_mgr.
                mru_action = QAction(get_icon("history.svg"), _("Inspect MRU Cache..."), parent=self)
                # noinspection PyUnresolvedReferences
                mru_action.triggered.connect(self.open_mru_inspector)
                debug_menu.addAction(mru_action)
            # The mock keyboard's keycaps, over core.mock_keycaps -- so, unlike the
            # bitmap dump it replaced, it works as a --connect client too.
            mock_action = QAction(get_icon("image.svg"), _("Mock Keyboard..."), parent=self)
            # noinspection PyUnresolvedReferences
            mock_action.triggered.connect(self.open_mock_board)
            debug_menu.addAction(mock_action)
            # Keycap tuner (tools/gen_keycap_tuner.py): local offline copy or a remote link
            # (gui/keycap_tuner_dialog.py).
            tuner_action = QAction(get_icon("keyboard.svg"), _("Keycap tuner..."), parent=self)
            # noinspection PyUnresolvedReferences
            tuner_action.triggered.connect(self.open_keycap_tuner)
            debug_menu.addAction(tuner_action)
            # Re-run two automatic steps after the environment changed (a fresh WinCompose
            # install; flushing the MRU cache to disk).
            unicode_action = QAction(get_icon("translate.svg"),
                                     _("Refresh unicode input mode"), parent=self)
            # noinspection PyUnresolvedReferences
            unicode_action.triggered.connect(self._refresh_unicode_mode_clicked)
            debug_menu.addAction(unicode_action)
            mru_save_action = QAction(get_icon("history.svg"), _("Save MRU cache now"), parent=self)
            # noinspection PyUnresolvedReferences
            mru_save_action.triggered.connect(self._save_mru_clicked)
            debug_menu.addAction(mru_save_action)

            debug_menu.addSeparator()
            # The device-command half that no normal user should meet: overlay
            # resets, idle start/stop, font-pack wipe, staged-firmware handling.
            self.cmdMenu.build_developer_menus(debug_menu)

        self.menu.addSeparator()
        self.menu.addAction(self.integrations_action)
        self.menu.addAction(self.settings_dialog)

        # --- Help & About: the read-only, always-available corner --------------
        self.help_menu = self.menu.addMenu(get_icon("help.svg"), _("Help && About"))
        self.help_menu.addAction(self.about)
        self.help_menu.addAction(self.report_problem_action)
        self.help_menu.addAction(self.log_dialog)
        self.help_menu.addAction(self.collect_logs_action)
        # settings.yaml + overlay-mapping.poly.yaml live in a platformdirs path
        # nobody can guess; editing a mapping meant reading it out of About first.
        self.open_config_action = QAction(get_icon("file_open.svg"),
                                          _("Open config folder"), parent=self)
        # noinspection PyUnresolvedReferences
        self.open_config_action.triggered.connect(self._open_config_folder)
        # Open config folder works with no keyboard, so Maintenance stays enabled; the
        # crash record has its own gate. A computer reached through NoMachine or Remote
        # Desktop runs the forwarder instead (services/start_mode.py).
        # The pairing code is for every forwarder, also one that reports no AI agents.
        self.pair_forwarder_action = QAction(get_icon("sync_alt.svg"),
                                             _("Pair a Forwarder…"), parent=self)
        # noinspection PyUnresolvedReferences
        self.pair_forwarder_action.triggered.connect(self._show_pairing_code)
        self.switch_to_forwarder_action = QAction(get_icon("sync_alt.svg"),
                                                  _("Switch to Forwarder…"), parent=self)
        # noinspection PyUnresolvedReferences
        self.switch_to_forwarder_action.triggered.connect(self._switch_to_forwarder)
        # Overlay sets and tutorials an AI assistant made (gui/user_overlays_dialog.py).
        # Under Maintenance: the top level stays the simplified set
        # (tests/gui/host_client_test.py). No device I/O, so always enabled.
        self.user_overlays_action = QAction(get_icon("edit.svg"),
                                            _("Made by AI assistants…"), parent=self)
        # noinspection PyUnresolvedReferences
        self.user_overlays_action.triggered.connect(self.open_user_overlays)
        self.user_overlays_dialog = None
        # The layouts of this computer (gui/installed_layouts_dialog.py): needs no keyboard.
        self.installed_layouts_action = QAction(get_icon("keyboard.svg"),
                                                _("Remove keyboard layouts…"), parent=self)
        # noinspection PyUnresolvedReferences
        self.installed_layouts_action.triggered.connect(self.open_installed_layouts)
        self.installed_layouts_dialog = None
        self.cmdMenu.add_always_enabled_maintenance_action(
            self.crash_record_action, self.open_config_action,
            self.pair_forwarder_action, self.switch_to_forwarder_action, self.user_overlays_action,
            self.installed_layouts_action)

        if self.exit_with_daemon is not None:
            # Client mode: the GUI-only quit goes under Maintenance, because users clicked
            # it when they meant to stop the daemon too.
            self.exit.setText(_("Only quit GUI"))
            self.cmdMenu.add_always_enabled_maintenance_action(self.exit)
            self.menu.addAction(self.exit_with_daemon)
        else:
            self.menu.addAction(self.exit)

        self.log.debug("Create OS dependent input helper...")
        self.helper = None
        if platform.system() == "Windows":
            self.helper = WindowsInputHelper(self.poly_settings)
            if self.client_mode:
                from polyhost.input import layout_installer
                layout_installer.still_allowed = self._layout_install_on
        elif platform.system() == "Linux":
            if IS_PLASMA:
                self.helper = LinuxPlasmaHelper()
            else:
                self.helper = LinuxGnomeInputHelper()
        elif platform.system() == "Darwin":
            self.helper = MacOSInputHelper()
            self.log.info(
                "macOS: PolyKybd needs 'Input Monitoring' (HID access to the "
                "keyboard) and 'Accessibility' (Unicode input + window tracking) "
                "in System Settings > Privacy & Security. This is a one-time grant "
                "(see the macOS permissions note in the README).")

        if not self.helper:
            self.log.error("Unsupported OS! Exiting...")
            sys.exit(-1)
        self.log.info("Input helper: %s", type(self.helper).__name__)

        # OS input language detection runs PowerShell on Windows (hundreds of ms) and is
        # only needed once a keyboard connects. Probe on a thread so the tray appears now.
        threading.Thread(target=self._probe_input_language, args=(developer,),
                         name="input-language-probe", daemon=True).start()

        self.managed_connection_status()
        
        self.log.debug("Display tray...")
        # Add the menu to the tray
        # self.tray.activated.connect(self.on_activated)
        self.tray.setContextMenu(self.menu)
        # noinspection PyUnresolvedReferences
        self.tray.messageClicked.connect(self._on_balloon_clicked)
        if not self._balloons_reach_user():
            self.log.info("Tray balloons are not delivered on this platform; "
                          "update prompts open directly and the Updates menu "
                          "row carries the version.")
        # Re-assert now that the icon has its menu; a no-op while the waiter is
        # still waiting, so this can never start a second retry chain.
        self._tray_waiter.start()

        QTimer.singleShot(15_000, self._start_update_check)
        self._update_timer = QTimer(self)
        # noinspection PyUnresolvedReferences
        self._update_timer.timeout.connect(self._start_update_check)
        # Same interval as the throttle: a running session learns of a release within
        # 6 h; the throttle stops restarts from costing a request.
        self._update_timer.start(int(AUTO_CHECK_INTERVAL_S * 1000))

        # Client mode: the daemon owns the worker, window poll and control socket.
        self.control_server = None
        if not self.client_mode:
            # After __init__, only the worker thread (or worker.exclusive()) calls the device.
            self.log.debug("Starting cyclic checks...")
            self.core.worker.start()
            self.core.start_telemetry()
            QTimer.singleShot(UPDATE_CYCLE_MSEC * 2, self.active_window_reporter)

            # Control socket: JSON-RPC server for polyctl / headless clients.
            # host.shutdown fires on a server thread, so hop to Qt via the bridge.
            try:
                self.control_server = ControlServer(
                    self.core, __version__, self.log,
                    on_shutdown=lambda: self.bridge.job_done.emit("host_shutdown", None))
                self.control_server.start()
            except Exception as e:
                # A failed control socket must never stop the tray app running.
                self.log.warning("Control server not started (%s: %s).", type(e).__name__, e)
 

    # ------------------------------------------------------------------
    # Core adapter: events + shared connection state
    # ------------------------------------------------------------------

    def _probe_input_language(self, want_debug_menu):
        """Background-thread input-language probe (PowerShell on Windows is
        slow). Posts the result to the Qt main thread; never touches Qt here."""
        try:
            entries = self.helper.get_languages()
            result, info = self.helper.get_current_language()
        except Exception as e:  # noqa: BLE001 — a probe failure must not crash the GUI
            self.log.warning("Input-language probe failed: %s", e)
            return
        self.bridge.job_done.emit("input_language_probe", {
            "entries": entries or [], "ok": bool(result), "info": info,
            "debug": want_debug_menu})

    def _apply_input_language_probe(self, result):
        """Main-thread half of the input-language probe (see _probe_input_language)."""
        if result.get("ok"):
            self.log.info("Current System Language: %s", result["info"])
            self.current_lang = result["info"]
        else:
            self.icon_manager.set_warning(_("System language query not supported for this platform."), 5000)
            self.log.warning("System language query not supported for this platform: '%s'",
                             result.get("info"))
        if result.get("debug") and self.debug_lang_menu is not None:
            for e in result.get("entries", []):
                self.log.info(" - Enumerating input language %s", e)
                self.debug_lang_menu.addAction(e, self.change_system_language)

    def _on_core_event(self, name, payload):
        """Core observer (fires on core/worker threads): hop to the Qt main
        thread via the bridge's queued signal. Never touch Qt here."""
        self.bridge.job_done.emit(name, payload)

    def _emit_done(self, name, result):
        """Worker-thread on_done shim: forward to the main thread via the bridge."""
        self.bridge.job_done.emit(name, result)

    # Connection state is owned by the core; these properties read and write it.
    @property
    def connected(self):
        return self.core.connected

    @connected.setter
    def connected(self, value):
        self.core.connected = value

    @property
    def device_present(self):
        return self.core.device_present

    @device_present.setter
    def device_present(self, value):
        self.core.device_present = value

    @property
    def safe_mode(self):
        """Newer-firmware restricted mode (core is the source of truth; RemoteCore
        mirrors it from the daemon's status)."""
        return getattr(self.core, "safe_mode", False)

    @property
    def paused(self):
        return self.core.paused

    @property
    def _last_applied_connected(self):
        return self.core.last_applied_connected

    @_last_applied_connected.setter
    def _last_applied_connected(self, value):
        self.core.last_applied_connected = value

    @property
    def mapping(self):
        return self.core.mapping

    @property
    def kb_sw_version(self):
        return self.core.kb_sw_version

    def set_style(self):
        """Fusion, dark or light per the OS — shared with PolyForwarder
        (gui/theme.py). `ui_theme` ('auto' by default) overrides the desktop."""
        self._theme = apply_theme(self, read_setting("ui_theme", THEME_AUTO))

    def _refresh_theme(self):
        """Re-follow the OS theme without a restart. Called on tray menu open and
        after the settings dialog.

        Glyph-script previews are pixmaps rendered for the old palette, so drop them
        and let the submenu rebuild them."""
        os_theme.forget_detected()
        theme = apply_theme(self, read_setting("ui_theme", THEME_AUTO))
        if theme != getattr(self, "_theme", None):
            self.log.info("Switched to the %s theme.", theme)
            self._theme = theme

    @property
    def _update_progress(self):
        """The live update progress dialog, owned by ``_update_ui``.

        A property so the controller is the single owner; a second attribute could
        leave the dialog on screen after the update finished."""
        return self._update_ui.dialog

    @_update_progress.setter
    def _update_progress(self, dialog):
        self._update_ui.dialog = dialog

    def _fw_actions_allowed(self):
        """Firmware flash must work whenever a device is present, including on a
        protocol mismatch. The firmware handles hid_fw_up independently of
        PROTOCOL_VERSION."""
        return (self.connected or self.device_present) and not self.paused

    def supports(self, feature):
        """Whether the connected firmware's protocol supports ``feature``.

        Reads the capabilities cached from the status payload
        (``poly_kybd.FEATURE_MIN_PROTOCOL`` names). A mismatched keyboard still
        connects, so features its firmware is too old for are hidden."""
        return bool(self._capabilities.get(feature))

    def _maybe_prompt_newer_firmware(self, pending, proto, name, fw):
        """Raise the newer-firmware dialog when the status reports
        ``newer_fw_pending``. Once per protocol per session; a newly flashed protocol
        prompts again."""
        if (not pending or proto is None
                or self._newer_fw_prompt_open
                or self._newer_fw_prompted_proto == proto):
            return
        self._newer_fw_prompted_proto = proto
        self._newer_fw_prompt_open = True
        try:
            from polyhost.gui.newer_firmware_dialog import confirm_newer_firmware
            choice = confirm_newer_firmware(__protocol__, proto, name, fw)
        finally:
            self._newer_fw_prompt_open = False
        if choice == "update":
            # Stay in safe mode until a matching host is installed, via the same path as the
            # Updates menu row (a private check ignored a release already found and only
            # raised a balloon).
            self.core.set_newer_firmware_policy("safe")
            self._on_update_clicked()
        else:
            # "ignore" -> connect fully; "safe" (or dismissed) -> stay restricted.
            self.core.set_newer_firmware_policy(choice if choice == "ignore" else "safe")

    def _on_newer_fw_action(self):
        """Re-open the newer-firmware choice from the tray.

        Clears the once-per-protocol guard and uses the CURRENT status: the user may
        have re-flashed since.
        """
        st = {}
        try:
            st = self.core.get_status() or {}
        except Exception as exc:  # noqa: BLE001 — never let a status read kill the menu
            self.log.warning("Could not read status for the newer-firmware prompt: %s", exc)
        proto = st.get("protocol")
        if proto is None:
            self.log.info("Newer-firmware prompt: no keyboard protocol known, ignoring.")
            return
        self._newer_fw_prompted_proto = None
        self._maybe_prompt_newer_firmware(True, proto,
                                          st.get("name") or "PolyKybd",
                                          st.get("fw_version") or "?")

    def _refresh_fontpack_action(self):
        """Label the font entry with the actual answer, on menu open.

        `fontpack_bundle_status` needs no device I/O, so it is cheap on every open.
        Hidden when there is nothing to say (no device, no bundles, older core).
        """
        action = self.fontpack_update_action
        getter = getattr(self.core, "fontpack_bundle_status", None)
        if getter is None or not self.device_present:
            action.setVisible(False)
            return
        self._menu_fetch.fetch("fontpack", getter, self._apply_fontpack_action)

    def _apply_fontpack_action(self, result):
        action = self.fontpack_update_action
        ok, info = ok_value(result)
        if not ok or not isinstance(info, dict) or not info.get("shipped"):
            action.setVisible(False)
            return
        stale = [b for b in info.get("bundles", []) if b.get("stale")]
        # A bundle whose flash failed can still report a current version; without this
        # it shows as "up to date" and cannot be retried.
        retry = [b for b in info.get("bundles", []) if b.get("retry") and not b.get("stale")]
        action.setVisible(True)
        if stale or retry:
            todo = stale + retry
            if retry and not stale:
                action.setText(_nf("Retry keyboard fonts ({n} failed)\u2026",
                                   "Retry keyboard fonts ({n} failed)\u2026", len(retry)))
                tip = _f("Re-flash the font bundles whose last attempt failed: {bundles}",
                         bundles=", ".join(b["id"] for b in retry))
                last = [b.get("last_error") for b in retry if b.get("last_error")]
                if last:
                    tip += "\n" + last[0]
            else:
                action.setText(_nf("Update keyboard fonts ({n})\u2026",
                                   "Update keyboard fonts ({n})\u2026", len(todo)))
                tip = _f("Flash the font bundles the keyboard is missing, behind on, or "
                         "failed to take: {bundles}", bundles=", ".join(b["id"] for b in todo))
            action.setToolTip(tip)
            action.setEnabled(self._fw_actions_allowed())
        else:
            action.setText(_("Keyboard fonts: up to date"))
            action.setToolTip(_("Every shipped font bundle is already on the keyboard.\n"
                                "Developer \u2192 Font Pack \u2192 Re-flash all bundles forces a "
                                "re-send if the keycaps still render wrong."))
            action.setEnabled(False)

    def _on_sync_fontpack_clicked(self):
        self.cmdMenu.sync_fontpack()

    def _core_click(self, fn, done):
        """A menu click's core call: ``fn`` runs off the GUI thread, in click
        order (gui/menu_fetch.py), then ``done(ok, msg)`` runs on the GUI thread."""
        self._menu_fetch.call(fn, lambda result: done(*ok_value(result)))

    def _refresh_unicode_mode_clicked(self):
        def done(ok, msg):
            if ok:
                self.log.info("Unicode input mode refreshed: %s", msg)
            else:
                self.report_device_result("Error", f"Could not refresh the unicode mode: {msg}")

        self._core_click(lambda: self.core.refresh_unicode_mode(), done)

    def _save_mru_clicked(self):
        self._menu_fetch.call(self.core.save_mru, lambda _r: self.log.info("MRU cache saved."))

    def _open_config_folder(self):
        """Open the config directory (settings.yaml + overlay-mapping.poly.yaml)
        in the desktop's file manager."""
        import platformdirs
        from PyQt5.QtGui import QDesktopServices
        from PyQt5.QtCore import QUrl
        path = platformdirs.user_config_dir("PolyHost")
        self.log.info("Opening config folder %s", path)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
            # No file manager (headless-ish desktop, missing xdg-open): the path
            # itself is the useful part, so show it instead of failing silently.
            _msgbox(QMessageBox.Information, _("Config folder"), path)

    def managed_connection_status(self):
        # Newer-firmware safe mode: connected but operationally restricted — only
        # the firmware-update mechanism + debugging stay live, like a mismatch.
        enabled = self.connected and not self.paused and not self.safe_mode
        fw_enabled = self._fw_actions_allowed()
        for action in self.menu.actions():
            action.setEnabled(enabled)
        # Re-enable the firmware actions inside the commands submenu (the loop
        # above just disabled its parent action on a mismatch). Both modes.
        self.cmdMenu.update_enabled(enabled, fw_enabled)
        self.firmware_update_action.setEnabled(fw_enabled)
        # Host state and the user's own hook files: usable with no keyboard.
        self.agents_menu.menuAction().setEnabled(True)
        self.tutorials_action.setEnabled(enabled and self.supports("key_attention"))
        # The Developer parent stays enabled always: some entries are offline tools,
        # and a disabled parent hides the whole submenu. Device-coupled children are
        # gated by cmdMenu.update_enabled.
        if self._developer_menu is not None:
            self._developer_menu.menuAction().setEnabled(True)
        # Available in both modes (driven via core methods).
        self.layout_editor.setEnabled(True)
        self.user_languages_action.setEnabled(True)  # the window says what is missing
        self.settings_dialog.setEnabled(True)
        self.integrations_action.setEnabled(True)    # local files only
        self.log_dialog.setEnabled(True)
        self.fontpack_inspector_action.setEnabled(True)   # inspects shipped bundles offline
        self.update_action.setEnabled(True)
        # Re-enable group parents the loop above greyed out; their children are gated
        # individually. Updates: host update needs no keyboard. Help & About: read-only.
        self.updates_menu.menuAction().setEnabled(True)
        self.help_menu.menuAction().setEnabled(True)
        # Needs the device and cmd 39 (v16+). Enabled in safe mode too: read-only, and
        # newer firmware has cmd 39 even though all capabilities read False there.
        self.crash_record_action.setEnabled(
            self.connected and not self.paused
            and (bool(self.safe_mode) or self.supports("crash_record")))
        # Developer > Firmware > Boot-loop test: needs cmd 43 (v22+). Inside a
        # submenu, so the blanket loop above never reaches it.
        if self.cmdMenu.boot_loop_action is not None:
            self.cmdMenu.boot_loop_action.setEnabled(enabled and self.supports("reboot"))
        # Maintenance > Fix Left/Right Side > Rev.2 mark: cmd 25's board byte (v24+).
        for action in self.cmdMenu.split_vbus_actions:
            action.setEnabled(enabled and self.supports("split_vbus_flag"))
        self.pause_action.setEnabled(True)
        # Only meaningful while the core is actually holding the keyboard at
        # arm's length; it disappears again once the situation is resolved.
        self.newer_fw_action.setVisible(bool(self.safe_mode))
        self.newer_fw_action.setEnabled(True)
        self.status.setEnabled(True)
        self.about.setEnabled(True)
        self.exit.setEnabled(True)
        if self.exit_with_daemon is not None:
            # Always available — stopping/quitting must work even when the device
            # is disconnected or the menu is otherwise greyed out.
            self.exit_with_daemon.setEnabled(True)
        if self.connected:
            self.icon_manager.set_transport(self._transport)
            self.icon_manager.set_connected()
        else:
            self.icon_manager.set_disconnected()

    def _set_transport(self, transport, rate_mbps=None):
        """Record the channel ("pipe" / "hid" / None) and measured rate, and refresh
        the mark's colour and the resting tooltip. Fed in both modes."""
        if transport == self._transport and rate_mbps == self._link_rate_mbps:
            return
        self._transport = transport
        self._link_rate_mbps = rate_mbps
        self._refresh_tray_tooltip()

    def _link_text(self, transport, rate_mbps) -> str:
        """What the user reads about the link: the fast channel's measured rate, or
        the HID ceiling. Never a protocol name. The fast channel is optional, so HID
        is a state, not a fault."""
        if transport == "pipe" and rate_mbps:
            # TRANSLATORS: {rate} is like "0.6 MB/s"; the fast USB link's measured speed.
            return _f("{rate} link", rate=bulk_pipe.rate_label(rate_mbps))
        # TRANSLATORS: {kbps} is the HID channel's ceiling in KB/s (64).
        return _f("HID link, up to {kbps} KB/s", kbps=bulk_pipe.HID_LINK_KBPS)

    def _transport_tooltip(self) -> str:
        """The resting tooltip's second line, naming the link in use."""
        if not self.connected or self._transport is None:
            return ""
        # TRANSLATORS: tray tooltip line; {link} is "0.6 MB/s link" or "HID link, up to 64 KB/s".
        return _f("Connected: {link}", link=self._link_text(self._transport, self._link_rate_mbps))

    def report_device_result(self, title, msg, result=False):
        # Logs only; no UI popup. Errors go to warning, anything else to info.
        if not result:
            level = logging.WARNING if title == "Error" else logging.INFO
            self.log.log(level, "%s: %s", title, msg)

    def pause(self):
        target = not self.paused
        self._menu_fetch.call(lambda: self.core.set_paused(target),
                              lambda _r: self._after_pause())

    def _after_pause(self):
        if self.paused:
            # TRANSLATORS: status row while paused; clicking it reconnects (verb).
            self.status.setText(_("Reconnect"))
            self.status.setToolTip("")
            # TRANSLATORS: menu action (verb): resume the keyboard connection.
            self.pause_action.setText(_("Resume"))
            self.pause_action.setIcon(get_icon("play_circle.svg"))
        else:
            self.status.setToolTip(_("Press to pause connection"))
            # TRANSLATORS: menu action (verb): pause the keyboard connection.
            self.pause_action.setText(_("Pause"))
            self.pause_action.setIcon(get_icon("pause_circle.svg"))
        self.managed_connection_status()

    # ------------------------------------------------------------------
    # Reconnect: worker-side probe + main-thread apply
    # ------------------------------------------------------------------

    def _apply_reconnect_result(self, snapshot):
        """Runs on the MAIN thread. Reproduces the original reconnect decision
        tree exactly, then drives the language-changed flow."""
        if self.paused:
            return
        # Operational half (state, decision tree, post-connect jobs, cache
        # resets) is the core's; this method renders the result: status
        # entry, language menu, OS-language switch, update-check kick-off.
        applied = self.core.apply_reconnect(snapshot)
        # After apply_reconnect, so the tooltip it refreshes sees the new
        # connection state: before it, a fresh connect reads as disconnected and
        # the "Connected: … link" line never appears.
        self._set_transport(snapshot.get("transport"), snapshot.get("link_rate_mbps"))
        if applied is None:
            return
        # Refresh capabilities from the core's reported view, so safe mode masks them
        # to all-False as a --connect client sees.
        self._capabilities = self.core._reported_capabilities()
        connected_now = applied["connected_now"]
        response = applied["lang"]
        decision = applied["decision"]
        # Prompt for a newer-firmware choice off the same decision the core made
        # (mirrors the client path, which reads it from the status payload).
        if decision is not None:
            self._maybe_prompt_newer_firmware(
                decision.get("newer_fw_pending"), snapshot.get("kb_proto"),
                snapshot.get("name") or "", snapshot.get("kb_version") or "")

        if decision is not None:
            if decision["icon"] is not None:
                self.status.setIcon(get_icon(decision["icon"]))
            if decision["text"] is not None:
                self.status.setText(decision["text"])
            if decision["do_post_connect"]:
                self.add_supported_lang(self.menu, snapshot["lang_list"], snapshot["current_lang"])
                if connected_now and self.poly_settings.get("unicode_send_composition_mode"):
                    self.update_ui_on_lang_change(response)
                QTimer.singleShot(0, self._start_update_check)

        self.managed_connection_status()
        self.icon_manager.update()

        kb_lang = response if connected_now else self.current_lang

        if not self.connected:
            return

        if applied["do_overlay_reset"]:
            self.core.reset_overlays()   # reset overlays + usage (in-process)
            self.log.info("Connected: overlay state cleared.")

        # Language-changed flow (helper.set_language stays on the main thread).
        # A user language that replaces a built-in has its code: compare the tag too.
        user_tag = self.keeb.user_lang_tag(kb_lang)
        if kb_lang and (self.current_lang, self._os_user_tag) != (kb_lang, user_tag):
            self.icon_manager.set_thinking()
            # The probe reports the keyboard's language every cycle; redraw the menu so a
            # language changed on the keyboard (its _LL layer) does not leave it stale.
            self.update_ui_on_lang_change(kb_lang)
            self._close_os_layout_offer()
            success, msg = self._switch_os_language(kb_lang, user_tag)
            if success:
                self._resend_overlay_data()
                if self._related_layout:
                    self._offer_os_layout(kb_lang, user_tag)
            else:
                self.icon_manager.set_warning(
                    _f("Could not change OS language {language}.", language=kb_lang), 5000)
                self.log.warning("Could not change OS language %s. (%s)", kb_lang, msg)
                self._offer_os_layout(kb_lang, user_tag)
            self.current_lang, self._os_user_tag = kb_lang, user_tag
            self.icon_manager.set_idle()

    # ------------------------------------------------------------------
    # Client mode (H4a): render from the daemon's status_changed events
    # ------------------------------------------------------------------

    def _switch_os_language(self, code, user_tag):
        """Switch the OS to the keyboard's language. A user language takes the layout
        installed for it when there is one, else the OS layout of its code, else US
        English: the keyboard types what differs from that (core/language_typing.py). A
        language that the user chose to type from the keyboard takes US English.

        Sets _related_layout when a built-in language got a layout that lacks letters."""
        self._related_layout = None
        chosen = self._keyboard_types_by_choice(code, user_tag)
        language = get_lang_and_country(code)
        if chosen:
            ok, msg = False, "the keyboard types it (the user's choice)"
        elif user_tag:
            ok, msg = self.helper.set_user_language(user_tag)
        else:
            ok, msg = self.helper.set_generated_language(*language)
            if not ok:
                ok, msg = self.helper.set_language(*language)
                self._related_layout = self.helper.related_layout(*language) if ok else None
        typed, us = ok, False
        if not ok and (chosen or user_tag):
            self.log.info("Language %s: %s", user_tag or code, msg)
            if not chosen:
                ok, msg = self.helper.set_language(*language)
            if not ok:
                ok, msg = self.helper.set_language("en", "US")
            us = self.helper.us_layout_active()
        _ok, typing = self.core.layout_types_language(code, typed, us)
        self._os_typing = typing if isinstance(typing, dict) else {}
        # The keyboard types every character as Unicode when US English is not active.
        return ok or chosen, msg

    def _keyboard_types_by_choice(self, code, user_tag):
        """Did the user choose that the keyboard types this language, and can it?"""
        from polyhost.core import language_typing
        return self._keyboard_can_type() and language_typing.chosen(
            self.core.settings_get(language_typing.SETTING), code, user_tag,
            self._keyboard_protocol())

    def _keyboard_can_type(self):
        """Can the connected keyboard type a language itself (protocol 52)?"""
        from polyhost.device.poly_kybd import protocol_supports
        return protocol_supports(self._keyboard_protocol(), "user_lang_outputs")

    def _keyboard_protocol(self):
        return self.keeb.protocol_version if self.keeb is not None \
            else self.core.status_snapshot().get("protocol")

    def _resend_overlay_data(self):
        """The keyboard needs the overlay of the focused program again after a language
        switch. In client mode the daemon sends it."""
        data = self.overlay_handler.get_overlay_data() if self.overlay_handler else None
        if data:
            self.send_overlay_data(data)

    def _offer_os_layout(self, code, user_tag):
        """Offer to turn on the system's layout for a built-in language that no active
        layout types, or only one that lacks letters, or to type it from the keyboard. A user
        language has its own window for that."""
        from polyhost.core.language_typing import can_type
        if user_tag:
            return
        if self.os_layout_offer is None:
            from polyhost.gui.os_layout_offer import OsLayoutOffer
            self.os_layout_offer = OsLayoutOffer(self.helper, self.core,
                                                 self._os_layout_turned_on)
        self.os_layout_offer.offer(code, from_keyboard=can_type(
            code, self._keyboard_protocol()) and bool(
            self._os_typing.get("supported") and self._os_typing.get("unicode_ready")),
            related=self._related_layout)

    def _close_os_layout_offer(self):
        if self.os_layout_offer is not None:
            self.os_layout_offer.close()

    def _os_layout_turned_on(self, code):
        if (self.current_lang, self._os_user_tag) != (code, None):
            return                       # the keyboard has another language by now
        if self.paused or not self.connected:
            self.current_lang = None     # the next status of the keyboard switches
            return
        ok, msg = self._switch_os_language(code, None)
        if ok:
            self._resend_overlay_data()
        else:
            self.icon_manager.set_warning(
                _f("Could not change OS language {language}.", language=code), 5000)
            self.log.warning("Layout of %s turned on, but not selected. (%s)", code, msg)

    def _render_remote_status(self, payload):
        """Client-mode status renderer for the daemon's status_changed events.
        Mirrors the rendering half of _apply_reconnect_result, including the
        client-side OS-language switch.

        Only state changes carry text/icon, and a late client missed the
        fresh-connect event: synthesize the status from cached device info and build
        the language menu on the first connected render."""
        if self.paused or not isinstance(payload, dict):
            return
        self._set_transport(payload.get("transport"), payload.get("link_rate_mbps"))
        # Capabilities arrive on every status_changed; fall back to the snapshot for a
        # late-attaching client.
        caps = payload.get("capabilities")
        if caps is None:
            caps = self.core.status_snapshot().get("capabilities")
        if caps is not None:
            self._capabilities = caps
        connected = bool(payload.get("connected"))
        self.status.setIcon(get_icon(payload.get("icon") or
                                     ("sync.svg" if connected else "sync_disabled.svg")))
        self.status.setText(payload.get("text") or self._remote_status_text(connected))

        lang = payload.get("lang") or payload.get("current_lang")
        if connected and (payload.get("state_changed") or not self._remote_connected_rendered):
            langs = self.core.list_languages()
            if langs:
                self.add_supported_lang(self.menu, langs, lang)
            self._remote_connected_rendered = True
        elif not connected:
            self._remote_connected_rendered = False

        self.managed_connection_status()
        self.icon_manager.update()

        self._check_updates_on_connect()

        # The snapshot fills fields a steady-state event omits.
        snap = self.core.status_snapshot()
        self._maybe_prompt_newer_firmware(
            payload.get("newer_fw_pending", snap.get("newer_fw_pending")),
            payload.get("protocol", snap.get("protocol")),
            snap.get("name") or "", snap.get("fw_version") or "")

        user_tag = payload.get("user_lang_tag")
        if connected and lang and (self.current_lang, self._os_user_tag) != (lang, user_tag):
            self.icon_manager.set_thinking()
            self.update_ui_on_lang_change(lang)
            self._close_os_layout_offer()
            success, msg = self._switch_os_language(lang, user_tag)
            if not success:
                self.icon_manager.set_warning(
                    _f("Could not change OS language {language}.", language=lang), 5000)
                self.log.warning("Could not change OS language %s. (%s)", lang, msg)
            if not success or self._related_layout:
                self._offer_os_layout(lang, user_tag)
            self.current_lang, self._os_user_tag = lang, user_tag
            self.icon_manager.set_idle()

    def _check_updates_on_connect(self):
        """Client mode: start a (throttled) check once the keyboard's firmware version
        is known, as `_apply_reconnect_result` does in-process. Without it a keyboard
        that the daemon opens after the 15 s startup check waited for the 6 h timer."""
        known = _fw_version_str(self.kb_sw_version) if self._fw_actions_allowed() else None
        if known and known != self._fw_version_rendered:
            QTimer.singleShot(0, self._start_update_check)
        self._fw_version_rendered = known

    def _remote_status_text(self, connected):
        """Descriptive status line from the cached device info (client mode)."""
        if not connected:
            return _("Waiting for PolyKybd...")
        st = self.core.status_snapshot()
        name = st.get("name") or "PolyKybd"
        hw = st.get("hw_version") or ""
        fw = st.get("fw_version") or "?"
        proto = st.get("protocol")
        if proto is not None:
            return f"PolyKybd {name} {hw} (FW {fw}, P{proto})"
        return f"PolyKybd {name} {hw} ({fw})"

    def _client_flash_firmware(self, apply=True):
        """Client-mode firmware flash: pick a local .bin and have the daemon flash it.
        The daemon must be able to read the path (same machine). Progress arrives as
        fw_flash_*/fw_apply_* events."""
        # TRANSLATORS: file-dialog filter; keep "(*.bin)" unchanged.
        bin_filter = _("Firmware image (*.bin)")
        path, _filter = get_open_file_name(None, _("Select firmware .bin"), "", bin_filter)
        if not path:
            return
        # Same dialog as the in-process flash, fed by the daemon's events (external=True).
        self._flash_dialog = HidFwUpDialog(
            None, path, parent=None, apply_after=apply, tray_icon=self.tray, external=True)
        self._flash_dialog.show()
        ok, payload = self.core.flash_firmware(path, apply=apply)
        if not ok:
            self._flash_dialog.feed_finished(False, str(payload))

    def _client_apply_staged(self):
        """Client-mode 'apply staged firmware' over RPC, with the event-driven
        progress dialog (fw_apply_* events)."""
        self._flash_dialog = HidFwUpDialog(
            None, "", parent=None, tray_icon=self.tray, external=True, apply_only=True)
        self._flash_dialog.show()
        ok, payload = self.core.apply_staged_firmware()
        if not ok:
            self._flash_dialog.feed_apply_finished(False, str(payload))

    def _on_flash_progress(self, name, payload):
        dlg = getattr(self, "_flash_dialog", None)
        if dlg is None or not isinstance(payload, dict):
            return
        pct = payload.get("pct")
        pct = pct if isinstance(pct, int) and pct >= 0 else 0
        msg = payload.get("msg", "")
        if name == "fw_apply_progress":
            dlg.feed_apply_progress(pct, msg)
        else:
            dlg.feed_progress(pct, msg)

    def _on_flash_done(self, name, payload):
        dlg = getattr(self, "_flash_dialog", None)
        payload = payload or {}
        ok = bool(payload.get("ok"))
        msg = payload.get("msg", "")
        # The dialog drives its own staging→apply chaining (apply_after=True) and
        # finalizes itself (showing a Close button), so we just feed the result.
        if dlg is not None:
            if name == "fw_flash_done":
                dlg.feed_finished(ok, msg)
            else:  # fw_apply_done
                dlg.feed_apply_finished(ok, msg)
        if ok:
            self.icon_manager.set_idle()
        else:
            self.icon_manager.set_warning(
                _("Firmware apply failed") if name == "fw_apply_done"
                else _("Firmware flash failed"), 5000)
        # The downloaded temp .bin must stay until the daemon's flash/apply ends.
        # Remove it at a terminal state; _pending_fw_tmp_path keeps the user's own file
        # from a manual flash untouched.
        if self._pending_fw_tmp_path and (
                name == "fw_apply_done" or (name == "fw_flash_done" and not ok)):
            self._cleanup_fw_release_tmp()
            # The async client-mode flash is done — restore the manual
            # "Check for firmware update…" action (it was hidden while flashing).
            self._pending_fw_release = None
            self._reset_fw_update_action()

    @staticmethod
    def langcode_to_flag(lang_code):
        # macOS renders a regional-indicator pair as a flag emoji, which duplicates the
        # flag icon. Show the plain country code there ("de AT").
        if platform.system() == "Darwin":
            return lang_code.upper()
        result = ""
        for ch in lang_code:
            num = 0x1F1E6 + ord(ch.upper()) - ord('A')
            result = f"{result}{chr(num)}"
        return result

    @classmethod
    def lang_flag_text(cls, lang):
        # Home-country flag plus the layout code where it differs ("ja 🇯🇵 US"). A
        # drawn flag (Yiddish) has no emoji: show the code as text.
        note = layout_note(lang)
        from polyhost.services.regional_flags import load
        default = (load().get("defaults") or {}).get(f"{lang[:2]}-{lang[2:]}")
        if default:
            flag = cls.langcode_to_flag(default)
            # The flag is another country's (fr-NC shows France): keep the code's
            # country as the note, so fr-NC and fr-FR stay tellable apart.
            if lang[2:].upper() != default.upper():
                note = lang[2:].upper()
        else:
            flag = lang[2:].upper() if custom_flag(lang) else cls.langcode_to_flag(home_country(lang))
        return f"{flag} {note}" if note else flag

    def _regional_mask(self) -> int:
        """The regional flag mask the keyboard last confirmed: the tray shows a regional
        flag only while its bit is set. The core's value in-process; in client mode the
        last regional_mask event, else the daemon's status."""
        seen = getattr(self, "_regional_mask_seen", None)
        if seen is not None:
            return seen
        if self.client_mode:
            return int(self.core.status_snapshot().get("regional_mask") or 0)
        return int(getattr(self.core, "regional_mask_sent", 0) or 0)

    def _refresh_lang_icons(self):
        """Set the language menu's flag icons again after the regional mask changed."""
        menu = getattr(self, "keeb_lang_menu", None)
        if menu is None:
            return
        mask = self._regional_mask()
        for top in menu.actions():
            sub = top.menu()
            for item in (sub.actions() if sub is not None else ()):
                lang = item.data()
                if isinstance(lang, str) and len(lang) == 4:
                    item.setIcon(self.unicode_cache.get_icon_for_lang(lang, mask))

    def add_supported_lang(self, menu, lang_list, current_lang):
        # Uses the reconnect snapshot; never queries the device here.
        # ⚠️ Does NOT touch self.current_lang: it tracks the OS language, which
        # _apply_reconnect_result compares with the keyboard's. Setting it here made the
        # comparison always equal and skipped the OS switch on reconnect.
        if lang_list is not None and current_lang is not None:
            title = _f("Selected Language: {language} {country}",
                       language=current_lang[:2], country=self.lang_flag_text(current_lang))
            if self.keeb_lang_menu is None:
                # Created lazily after the rest of the menu, so insert at the anchor (top of
                # the device group) instead of appending.
                self.keeb_lang_menu = QMenu(title)
                self.keeb_lang_menu.menuAction().setIcon(get_icon("language.svg"))
                anchor = getattr(self, "_lang_anchor", None)
                if anchor is not None:
                    menu.insertMenu(anchor, self.keeb_lang_menu)
                else:
                    menu.addMenu(self.keeb_lang_menu)
            else:
                self.keeb_lang_menu.setTitle(title)
                self.keeb_lang_menu.clear()

            # Group by region, preserving alphabetical-by-country order within each.
            all_languages = sorted(lang_list, key=sort_by_country_abc)
            self.log.debug("Adding %s to language menu", all_languages)
            by_region: dict[str, list] = {}
            for lang in all_languages:
                region = region_of(lang)
                by_region.setdefault(region, []).append(lang)

            for region in LANG_REGION_ORDER + (["Other"] if "Other" in by_region else []):
                langs = by_region.get(region)
                if not langs:
                    continue
                # A menu title reads "&" as a mnemonic and hides it ("Middle East & Caucasus").
                sub = self.keeb_lang_menu.addMenu(_(region).replace("&", "&&"))
                for lang in langs:
                    text = f"{lang[:2]} {lang[2:].upper()}"
                    if lang == current_lang:
                        text = f"{text} {chr(0x2714)}"
                    item = sub.addAction(text, self.change_keeb_language)
                    item.setData(lang)
                    item.setIcon(self.unicode_cache.get_icon_for_lang(lang, self._regional_mask()))
        else:
            self.log.warning("Enumerating PolyKybd languages failed")

    def _lang_actions(self):
        """Iterate every language QAction across all region submenus."""
        if not self.keeb_lang_menu:
            return
        for region_action in self.keeb_lang_menu.actions():
            sub = region_action.menu()
            if sub is not None:
                yield from sub.actions()

    def update_ui_on_lang_change(self, new_lang):
        if self.keeb_lang_menu:
            self.keeb_lang_menu.setTitle(_f("Selected Language: {language} {country}",
                                            language=new_lang[:2],
                                            country=self.lang_flag_text(new_lang)))
            for action in self._lang_actions():
                lang = action.data()
                text = f"{lang[:2]} {self.lang_flag_text(lang)}"
                if lang == new_lang:
                    text = f"{text} {chr(0x2714)}"
                action.setText(text)

    def open_layout_editor(self):
        # Driven through the core's keymap_* methods, so it works in-process
        # (worker run_sync) and in client mode (RPC) alike.
        self._open_keyboard_editor(KEYS)

    def open_user_languages(self):
        self._open_keyboard_editor(LANGUAGES)

    def _open_keyboard_editor(self, tab):
        if self.keyboard_editor is None or not self.keyboard_editor.isVisible():
            # New each time: another keyboard can be connected by now.
            self.keyboard_editor = KeyboardEditor(
                lambda: KbLayoutDialog(self.core, self.device_settings), self._user_languages_tab)
        self.keyboard_editor.open(tab)

    def _user_languages_tab(self):
        from polyhost.gui.user_languages_tab import UserLanguagesTab
        return UserLanguagesTab(
            self.core, self._core_click, on_changed=self._reload_language_menu,
            on_layout_changed=self._user_layout_changed)

    def open_tutorials(self):
        from polyhost.gui.tutorials_dialog import TutorialsDialog
        if self.tutorials_dialog is not None and self.tutorials_dialog.isVisible():
            self.tutorials_dialog.raise_()
            self.tutorials_dialog.activateWindow()
            return
        self.tutorials_dialog = TutorialsDialog(self.core, self._core_click,
                                                self._show_tutorial_panel)
        self.tutorials_dialog.show()
        self.tutorials_dialog.load()

    def open_user_overlays(self):
        from polyhost.gui.user_overlays_dialog import UserOverlaysDialog
        if self.user_overlays_dialog is not None and self.user_overlays_dialog.isVisible():
            self.user_overlays_dialog.raise_()
            self.user_overlays_dialog.activateWindow()
            return
        self.user_overlays_dialog = UserOverlaysDialog(self.core, self._core_click)
        self.user_overlays_dialog.show()
        self.user_overlays_dialog.load()

    def open_installed_layouts(self):
        from polyhost.gui.installed_layouts_dialog import InstalledLayoutsDialog
        if self.installed_layouts_dialog is None:
            self.installed_layouts_dialog = InstalledLayoutsDialog(
                self.helper, on_changed=self._user_layout_changed)
        self.installed_layouts_dialog.show()
        self.installed_layouts_dialog.raise_()
        self.installed_layouts_dialog.activateWindow()
        if not self.installed_layouts_dialog.busy:
            self.installed_layouts_dialog.load()

    def _layout_install_on(self):
        """The daemon's dev_win_layout_install, which polyctl can have changed since this
        process took it over. False when the daemon does not answer."""
        value = self.core.settings_get("dev_win_layout_install")
        if value is not None:
            self.poly_settings.mirror("dev_win_layout_install", bool(value))
        return bool(value)

    def _user_layout_changed(self):
        """A layout was installed or removed: select the one of the active language again. For
        a built-in language only when the user chose to type it from the keyboard: that
        depends on the US English layout, which can be the one that was removed."""
        if self.current_lang and (self._os_user_tag
                                  or self._keyboard_types_by_choice(self.current_lang, None)):
            ok, msg = self._switch_os_language(self.current_lang, self._os_user_tag)
            if not ok:
                self.log.warning("Could not change OS language %s. (%s)", self.current_lang, msg)

    def _select_layout_again(self):
        """The user changed which languages the keyboard types itself."""
        if self.current_lang and self.connected and not self.paused:
            self._close_os_layout_offer()        # its text names the layout before this switch
            ok, _msg = self._switch_os_language(self.current_lang, self._os_user_tag)
            if not ok or self._related_layout:
                self._offer_os_layout(self.current_lang, self._os_user_tag)

    def _reload_language_menu(self):
        """Show the languages the keyboard lists after a user language changed."""
        def done(ok, found):
            languages, current = found if ok else (None, None)
            if languages and current:
                self.add_supported_lang(self.menu, languages, current)
        self._core_click(lambda: (True, (self.core.list_languages(),
                                         self.core.get_status().get("current_lang"))), done)

    def _show_tutorial_panel(self, state):
        """Open (or reuse) the step panel for a started tutorial."""
        from polyhost.gui.tutorials_dialog import TutorialPanel
        if self.tutorial_panel is None:
            self.tutorial_panel = TutorialPanel(self.core, self._core_click)
        self.tutorial_panel.update_state(state)
        if state and not state.get("finished"):
            self.tutorial_panel.show()
            self.tutorial_panel.raise_()

    def _on_tutorial_event(self, state):
        """The core's "tutorial" event: a step changed, by a click, a timer or
        polyctl. A tutorial started from polyctl opens the panel too."""
        if self.tutorial_panel is None and (not state or state.get("finished")):
            return
        self._show_tutorial_panel(state)

    def open_settings(self):
        dlg = SettingsDialog()
        # Client mode edits the DAEMON's settings over RPC (the local file may
        # be shared when co-located, but the daemon holds the live copy).
        current = self.core.settings_list() if self.client_mode else self.poly_settings.get_all()
        dlg.setup(current, self.developer_mode,
                  flag_source=None if self.dev_source == "setting" else self.dev_source,
                  keyboard=True)
        # Read keyboard-stored values off the GUI thread; the answer goes to whichever
        # dialog is open when it arrives.
        self._settings_dlg = dlg
        dlg.indicate_requested.connect(self._indicate_clicked)
        self._menu_fetch.fetch("keyboard_settings", lambda: keyboard_settings.read_all(self.core),
                               self._apply_keyboard_reads)
        accepted = dlg.exec_() == QDialog.Accepted
        self._settings_dlg = None
        if accepted:
            self._send_keyboard_changes(dlg.keyboard_changes(), dlg.keyboard_read())
            updated = dlg.get_updated_settings()
            saved = True
            if self.client_mode:
                for key, value in updated.items():
                    if current.get(key) != value:
                        ok, _msg = self.core.settings_set(key, value,
                                                          source="Settings dialog")
                        saved = saved and ok
                        if ok:       # the input helper reads this process's copy
                            self.poly_settings.mirror(key, value)
            else:
                saved = self.poly_settings.set_all(updated, source="Settings dialog")
                # In-process mode writes settings directly, so tell the core the changed keys:
                # it owns their side effects on the live device.
                self.core.note_settings_changed(
                    [k for k, v in updated.items() if current.get(k) != v])
            if updated.get("type_as_unicode") != current.get("type_as_unicode"):
                self._select_layout_again()
            # `ui_theme` may be among them — apply it now rather than at the
            # next restart.
            self._refresh_theme()
            # The language is read at startup: offer a restart only after a successful save.
            new_language = updated.get("ui_language", i18n.SETTING_AUTO)
            if not saved:
                # save() does not raise; this is the only warning that the change will not
                # survive a restart (privacy switches are read from the file).
                message_box.warning(
                    None, _("PolyHost settings"),
                    _("The settings are applied, but they could not be saved to "
                      "the settings file. Another program may be holding it open. "
                      "Change a setting again later to retry, or see the log."))
            elif current.get("ui_language") != new_language:
                i18n_qt.offer_language_restart(new_language, self._restart_for_language)
        dlg.close()

    def _apply_keyboard_reads(self, reads):
        dlg = getattr(self, "_settings_dlg", None)
        if dlg is not None:
            dlg.set_keyboard_reads(reads)

    def _indicate_clicked(self):
        """Settings > Keyboard > Find this keyboard: blink the key lighting."""
        def done(ok, msg):
            if not ok:
                self.report_device_result("Error", f"Could not blink the key lighting: {msg}")
        self._core_click(lambda: self.core.indicate_device(), done)

    def _send_keyboard_changes(self, changes, read=None):
        """Send the Settings > Keyboard changes, one core call each, in order
        (the tap-hold values in one call). A refusal is reported like the tray
        menus did."""
        kbd = keyboard_settings
        calls = [(kbd.IDLE_STYLE, "set_idle_style", _("Idle Display")),
                 (kbd.IDLE_TIMEOUT, "set_idle_timeout", _("Idle After")),
                 (kbd.TURN_OFF, "set_turn_off", _("Displays off after")),
                 (kbd.GLYPH_SCRIPT, "set_glyph_script", _("Keycap Script")),
                 (kbd.GLYPH_PLACEMENT, "set_glyph_placement", _("Script placement")),
                 (kbd.GLYPH_SIZE, "set_glyph_size", _("Keycap Size"))]
        failed = []

        def done_for(key, label):
            def done(ok, msg):
                if ok:
                    self.log.info("Keyboard setting %s set to %s.", key, changes[key]
                                  if key in changes else "the new tap-hold values")
                else:
                    self.report_device_result("Error", f"Could not set {key}: {msg}")
                    failed.append(label)
                    if len(failed) == 1:
                        # open(), not exec_(): this runs from a click callback.
                        box = message_box.MessageBox(
                            QMessageBox.Warning, _("PolyKybd Settings"),
                            _f("The keyboard did not accept this setting: {setting}",
                               setting=label))
                        box.setAttribute(Qt.WA_DeleteOnClose)
                        box.open()
                        self._keyboard_settings_message = box
            return done

        for key, method, label in calls:
            if key in changes:
                value = changes[key]
                self._core_click(lambda m=method, v=value: getattr(self.core, m)(v),
                                 done_for(key, label))
        if kbd.BRIGHTNESS in changes:
            level = changes[kbd.BRIGHTNESS]
            # Automatic re-engages the daemon's daylight drive; a preset is a manual level.
            call = ((lambda: self.core.refresh_daylight_brightness())
                    if level == kbd.BRIGHTNESS_AUTO else
                    (lambda: self.core.set_brightness(level)))
            self._core_click(call, done_for(kbd.BRIGHTNESS, _("Keycap brightness")))
        rgb = kbd.rgb_matrix_call(changes, read or {})
        if rgb is not None:
            # Firmware before v57 cannot store it: there the change lasts until a restart.
            if self.supports("rgb_save"):
                rgb["save"] = True
            self._core_click(lambda: self.core.set_rgb_matrix(rgb),
                             done_for(kbd.RGB_ENABLED, _("Key lighting")))
        tap = kbd.tap_terms_call(changes)
        if tap is not None:
            self._core_click(lambda: self.core.set_tap_terms(*tap),
                             done_for(kbd.TAPPING_TERM, _("Tap-Hold Timing")))

    def _switch_to_forwarder(self):
        """Set start_as_forwarder and restart as a forwarder. A daemon that owns the
        keyboard is asked to stop, best effort: after DAEMON_SHUTDOWN_WAIT_S the
        restart goes on and the daemon keeps running until stopped by hand."""
        from polyhost.services import start_mode
        if self._daemon_stop_pending:
            return              # a Quit that stops the daemon is already waiting
        answer = QMessageBox.question(
            None, _("Switch to Forwarder"),
            _("Use this computer as a forwarder? It will stop controlling a keyboard, and "
              "report its windows to the keyboard computer instead. This is for a computer "
              "with no keyboard, reached through NoMachine or Remote Desktop. Restart now?"))
        if answer != QMessageBox.Yes:
            return
        if not start_mode.set_start_as_forwarder(self.poly_settings, True,
                                                 source="Switch to Forwarder"):
            message_box.warning(
                None, _("Switch to Forwarder"),
                _("The settings could not be saved to the settings file, so they will not take "
                  "effect. Another program may be holding it open. Try again, or see the "
                  "log."))
            return
        self.log.info("Switching to forwarder mode: restarting.")

        def restart():
            # The relaunch repeats this run's options. --connect and --no-forwarder would
            # make the new process a keyboard client again, so drop them for this restart.
            sys.argv[1:] = start_mode.strip_options(sys.argv[1:], connect=True)
            self.wants_restart = True
            self.quit_app()
        if self.exit_with_daemon is not None:
            self._stop_daemon_then(restart)
        else:
            restart()

    def _restart_for_language(self):
        """Restart the tray (main_app re-execs once the loop unwinds). In
        client mode the daemon keeps running and keeps the keyboard."""
        self.log.info("Restarting the tray to apply the UI language.")
        self.wants_restart = True
        self.quit_app()

    def open_log(self):
        # assignment is needed otherwise the dialog would go away immediately
        delta = time.perf_counter()
        # From log_bundle.LOG_SOURCES so both tray apps list the same files (daemon,
        # startup and crash logs once they exist).
        log_files = log_bundle.viewer_files(always=("host", "keyboard-console"))
        self.log_viewer = LogViewerDialog(log_files, collect_cb=self.open_log_bundle)
        self.log_viewer.show()
        delta = time.perf_counter() - delta
        self.log.info("Opened log dialog in '%f' sec", delta)

    def open_report_problem(self):
        """Open the guided problem-report dialog.

        Retained like open_log_bundle: a rebuild could destroy a running collection
        QThread and lose a half-written description."""
        from polyhost.gui.report_problem_dialog import ReportProblemDialog
        if self.report_problem_dialog is None:
            self.report_problem_dialog = ReportProblemDialog(
                parent=None,
                diagnostics_cb=lambda: self._diagnostics_text(self._gather_about_info()))
        self.report_problem_dialog.show()
        bring_to_front(self.report_problem_dialog)

    def open_boot_loop_dialog(self):
        """Developer > Firmware > "Boot-loop test…" (modeless, retained)."""
        from polyhost.gui.boot_loop_dialog import BootLoopDialog
        if self.boot_loop_dialog is None:
            self.boot_loop_dialog = BootLoopDialog(self.core)
        self.boot_loop_dialog.show()
        bring_to_front(self.boot_loop_dialog)

    def _on_crash_detected(self, payload):
        """The core found a firmware crash record in the keyboard's console.

        One modeless dialog per session; a further record is appended to it."""
        from polyhost.services.crash_report import CrashRecord
        try:
            rec = CrashRecord.from_dict(payload or {})
        except Exception:  # noqa: BLE001 — a malformed payload must not take the tray down
            self.log.warning("Ignoring an unreadable crash record: %r", payload, exc_info=True)
            return
        self.log.warning("Keyboard crash record: %s", rec.as_console_line())
        dialog = self._crash_dialog()
        dialog.add_record(rec)
        dialog.show()
        bring_to_front(dialog)

    def _crash_dialog(self):
        """The one retained crash dialog, shared by the alert and the manual readout."""
        from polyhost.gui.crash_alert_dialog import CrashAlertDialog
        if self.crash_alert_dialog is None:
            self.crash_alert_dialog = CrashAlertDialog(
                parent=None,
                diagnostics_cb=lambda: self._diagnostics_text(self._gather_about_info()),
                report_cb=self._open_report_with_crash,
                host_version=__version__,
                clear_cb=self.core.clear_crash_record)
        return self.crash_alert_dialog

    def read_crash_records(self):
        """Help & About > "Read keyboard crash record": cmd 39 for both halves.

        Shows any archived record and copies the report text to the clipboard. The
        alert only fires for a FRESH record; this reaches older or missed ones."""
        from polyhost.services.crash_report import CrashRecord
        records, errors = [], []
        for which, side in ((0, "master"), (1, "slave")):
            try:
                ok, payload = self.core.get_crash_record(which)
            except Exception as e:  # noqa: BLE001 — an exception in a slot aborts the tray
                ok, payload = False, f"{type(e).__name__}: {e}"
            if not ok:
                errors.append(f"{side}: {payload}")
            elif payload:
                try:
                    records.append(CrashRecord.from_dict(payload))
                except Exception:  # noqa: BLE001 — same reason
                    errors.append(_f("{side}: unreadable record {record}",
                                     side=side, record=repr(payload)))
        if not records:
            text = _("Neither keyboard half holds a crash record.")
            if errors:
                text = _f("Could not read the crash record.\n\n{errors}",
                          errors="\n".join(errors))
            message_box.information(None, _("Keyboard crash record"), text)
            return
        dialog = self._crash_dialog()
        for rec in records:
            dialog.add_record(rec)
        dialog.show()
        bring_to_front(dialog)
        dialog.copy_to_clipboard()
        if errors:
            dialog.status.setText(_f("Copied to the clipboard. Not read: {errors}",
                                     errors="; ".join(errors)))

    def _install_client_problem_handler(self):
        """Watch this client process's own log for the problem scan.

        Settings are read from the file per WARNING+ record, so daemon or polyctl
        changes apply here too."""
        from polyhost.services import problem_scan
        from polyhost.settings import read_setting
        self._client_problem_handler = problem_scan.HostLogProblemHandler(
            lambda prob: self.bridge.job_done.emit("problem_detected", prob.to_dict()),
            level_cb=lambda: read_setting("problem_scan_level", problem_scan.LEVEL_ERRORS),
            enabled_cb=lambda: bool(read_setting("problem_scan_host_logs", True)),
            origin="tray")
        logging.getLogger().addHandler(self._client_problem_handler)

    def _on_problem_detected(self, payload):
        """The problem scan saw something worth reporting.

        One modeless dialog per session, raised for the FIRST problem only; later
        ones are appended without stealing focus."""
        from polyhost.services.problem_scan import Problem
        from polyhost.gui.problem_alert_dialog import ProblemAlertDialog
        try:
            prob = Problem.from_dict(payload or {})
        except Exception:  # noqa: BLE001 — a malformed payload must not take the tray down
            self.log.info("Ignoring an unreadable problem report: %r", payload)
            return
        first = self.problem_alert_dialog is None
        if first:
            self.problem_alert_dialog = ProblemAlertDialog(
                parent=None, report_cb=self._open_report_with_problems)
        self.problem_alert_dialog.add_problem(prob)
        if first:
            self.problem_alert_dialog.show()
            bring_to_front(self.problem_alert_dialog)

    def _open_report_with_problems(self, description: str, title: str) -> None:
        """Open Report-a-Problem with the detected problems in the description."""
        self.open_report_problem()
        self.report_problem_dialog.set_description(description, title)

    def _open_report_with_crash(self, description: str, title: str) -> None:
        """Open Report-a-Problem with the crash written into the description."""
        self.open_report_problem()
        self.report_problem_dialog.set_description(description, title)

    def open_log_bundle(self):
        """Open the log-collection dialog (bundle .zip / clipboard).

        Stored on self: a local would be garbage-collected with its window.

        ⚠️ The instance is REUSED. It is parentless and owns its collection QThread,
        so a rebuild mid-collection can destroy a running thread. Reuse also keeps
        the timeframe/redaction choice."""
        from polyhost.gui.log_bundle_dialog import LogBundleDialog
        if self.log_bundle_dialog is None:
            # Embeds the same text as About's "Copy diagnostics".
            self.log_bundle_dialog = LogBundleDialog(
                parent=None,
                diagnostics_cb=lambda: self._diagnostics_text(self._gather_about_info()))
        self.log_bundle_dialog.show()
        bring_to_front(self.log_bundle_dialog)

    def open_integrations(self, category=None):
        """Integrations (gui/integrations_dialog.py). Modeless and kept, like
        open_log_bundle: the page status QThreads are parented to it, so a
        rebuild while PowerShell is being asked would destroy a running thread."""
        from polyhost.gui.integrations_dialog import open_integrations
        open_integrations(self, category=category)

    def open_fontpack_inspector(self):
        from polyhost.gui.fontpack_inspector_dialog import FontPackInspectorDialog
        # Inspects the bundles shipped with the host (no device needed), so it
        # works in normal, client and disconnected states alike.
        dlg = FontPackInspectorDialog(parent=None)
        dlg.exec_()

    def open_mru_inspector(self):
        from polyhost.gui.mru_inspector_dialog import MRUInspectorDialog
        caches = [(e.name, e.cache) for e in self.device_mgr.all_entries if e.cache is not None]
        if not caches:
            message_box.information(None, _("MRU Cache"), _("MRU cache is not active (device not connected or MRU mode disabled)."))
            return
        dlg = MRUInspectorDialog(caches, self.device_settings)
        dlg.exec_()

    # --- Keycap tuner (Developer menu) -----------------------------------------
    def open_keycap_tuner(self):
        """One instance, kept after it is closed, so a running build goes on."""
        from polyhost.gui.keycap_tuner_dialog import KeycapTunerDialog
        if getattr(self, "_tuner_dialog", None) is None:
            self._tuner_dialog = KeycapTunerDialog(self.poly_settings)
        else:
            self._tuner_dialog.reload_from_settings()
        self._tuner_dialog.show()
        bring_to_front(self._tuner_dialog)

    def open_mock_board(self):
        from polyhost.gui.mock_board_dialog import MockBoardDialog

        def done(ok, payload):
            if not ok:
                message_box.information(None, _("Mock keyboard"), str(payload))
                return
            self._mock_board = MockBoardDialog(self.core)
            self._mock_board.show()
            bring_to_front(self._mock_board)

        self._core_click(lambda: self.core.mock_keycaps(0), done)

    def _format_uptime(self) -> str:
        """Human-readable time since this process started (for the About dialog)."""
        secs = max(0, int(time.monotonic() - self._start_time))
        d, rem = divmod(secs, 86400)
        h, rem = divmod(rem, 3600)
        m, s = divmod(rem, 60)
        if d:
            return f"{d}d {h}h {m}m"
        if h:
            return f"{h}h {m}m"
        if m:
            return f"{m}m {s}s"
        return f"{s}s"

    def _gather_about_info(self) -> dict:
        """Collect everything the About dialog + diagnostics text show, in one
        place. Reads only cached status (no device I/O; works in client mode over
        RPC too) and never raises — a failed read just yields blanks/defaults."""
        import platformdirs
        from PyQt5.QtCore import qVersion
        try:
            st = self.core.get_status() or {}
        except Exception:  # noqa: BLE001 — a status read must never break About
            st = {}
        try:
            n_lang = len(self.core.list_languages() or [])
        except Exception:  # noqa: BLE001
            n_lang = 0
        n_maps = len(getattr(self.core, "mapping", {}) or {})
        return {
            "version": __version__,
            "host_protocol": __protocol__,
            # English on purpose: the diagnostics text goes into support bundles;
            # the About dialog translates it with _() where it is shown.
            "mode": N_("daemon client") if self.client_mode else N_("standalone"),
            "python": platform.python_version(),
            "qt": qVersion(),
            "os": f"{platform.system()} {platform.release()}".strip(),
            "uptime": self._format_uptime(),
            "present": bool(st.get("device_present")),
            "connected": bool(st.get("connected")),
            "paused": bool(st.get("paused")),
            "name": st.get("name") or "PolyKybd",
            "fw": st.get("fw_version") or "?",
            "hw": st.get("hw_version") or "?",
            "lang": st.get("current_lang") or "?",
            "n_lang": n_lang,
            "kb_proto": st.get("protocol"),
            "transport": st.get("transport"),
            "link_rate_mbps": st.get("link_rate_mbps"),
            "n_maps": n_maps,
            "config_dir": platformdirs.user_config_dir("PolyHost"),
            "log_dir": os.getcwd(),
            "fontpack": self._fontpack_summary(),
            "unsupported": ", ".join(
                sorted(f for f, ok in (st.get("capabilities") or {}).items() if not ok)),
        }

    def _fontpack_summary(self) -> str:
        """One line of per-bundle font-pack state, or '' when unknown.

        No device I/O. A bundle can read as current and still have failed to flash,
        so failures are named separately from staleness."""
        getter = getattr(self.core, "fontpack_bundle_status", None)
        if getter is None:
            return ""
        try:
            ok, info = getter()
        except Exception as exc:  # noqa: BLE001 — diagnostics must never break About
            self.log.debug("Font-pack status unavailable for diagnostics: %s", exc)
            return ""
        if not ok or not isinstance(info, dict) or not info.get("shipped"):
            return ""
        bundles = info.get("bundles") or []
        if not bundles:
            return ""
        stale = [b.get("id") for b in bundles if b.get("stale")]
        failed = [b.get("id") for b in bundles if b.get("last_error")]
        parts = [f"{len(bundles)} bundles"]
        parts.append(f"stale: {', '.join(stale)}" if stale else "all current")
        if failed:
            parts.append(f"FAILED: {', '.join(failed)}")
        return " · ".join(parts)

    @staticmethod
    def _about_state_word(info: dict) -> str:
        # English: the diagnostics text uses it as is; the About dialog
        # translates it with _() where it is shown.
        if info["paused"]:
            # TRANSLATORS: keyboard connection state (adjective).
            return N_("paused")
        if info["connected"]:
            return N_("connected")
        return N_("present — not connected (protocol/version)")

    def _about_status_html(self, info: dict) -> str:
        """Keyboard-status block: name, firmware + its protocol (flagged when it
        mismatches the host), hardware, language count, and connection state.
        Degrades to 'No keyboard connected' when nothing is present."""
        if not info["present"]:
            return (f"<b>{_('Keyboard')}</b><br>"
                    f"<span style='color:gray;'>{_('No keyboard connected.')}</span>")
        kb_proto = info["kb_proto"]
        proto_txt = f"P{kb_proto}" if kb_proto is not None else "P?"
        if kb_proto is not None and kb_proto != info["host_protocol"]:
            proto_txt += f" <span style='color:#c0392b;'>{_('⚠ mismatch')}</span>"
        lang_line = info["lang"] + (
            " · " + _nf("{n} languages loaded", "{n} languages loaded", info["n_lang"])
            if info["n_lang"] else "")
        rows = [
            _f("<b>Connected keyboard:</b> {name} {state}", name=info["name"],
               state=f"<span style='color:gray;'>({_(self._about_state_word(info))})</span>"),
            _f("<b>Firmware:</b> {firmware} &nbsp;·&nbsp; protocol {protocol}",
               firmware=info["fw"], protocol=proto_txt),
            _f("<b>Hardware:</b> {hardware}", hardware=info["hw"]),
            _f("<b>Language:</b> {language}", language=lang_line),
        ]
        if info.get("transport"):
            rows.append(_f("<b>Link:</b> {link}",
                           link=self._link_text(info["transport"], info.get("link_rate_mbps"))))
        return about_dialog.rows_html(rows)

    def _about_env_html(self, info: dict) -> str:
        """Host environment block: uptime, overlay-mapping count (when known),
        and the config + log-file locations (handy for support)."""
        rows = [_f("<b>Uptime:</b> {uptime}", uptime=info["uptime"])]
        if info["n_maps"]:
            rows.append(_nf("<b>Overlay mappings:</b> {n} apps",
                            "<b>Overlay mappings:</b> {n} apps", info["n_maps"]))
        rows.append(_f("<b>Config:</b> {path}", path=info["config_dir"]))
        rows.append(_f("<b>Logs:</b> {path}", path=info["log_dir"]))
        return about_dialog.rows_html(rows, muted=True)

    def _diagnostics_text(self, info: dict) -> str:
        """Plain-text version of the About info, for the clipboard button."""
        lines = [
            f"PolyKybdHost {info['version']} (HID protocol P{info['host_protocol']})",
            f"Mode: {info['mode']}  |  Uptime: {info['uptime']}",
            f"Python {info['python']} · Qt {info['qt']} · {info['os']}",
        ]
        if info["present"]:
            kb_proto = info["kb_proto"]
            proto = f"P{kb_proto}" if kb_proto is not None else "P?"
            if kb_proto is not None and kb_proto != info["host_protocol"]:
                proto += " (MISMATCH)"
            lines += [
                f"Keyboard: {info['name']} ({self._about_state_word(info)})",
                f"  Firmware {info['fw']} · protocol {proto}",
                f"  Hardware {info['hw']} · Language {info['lang']}"
                + (f" ({info['n_lang']} loaded)" if info["n_lang"] else ""),
            ]
        else:
            lines.append("Keyboard: not connected")
        if info["n_maps"]:
            lines.append(f"Overlay mappings: {info['n_maps']} apps")
        # Local reads only (cached GET_ID block vs manifest, protocol-gate table), safe
        # on the GUI thread. They answer "the glyphs are wrong" (stale or failed
        # font-pack) and "this menu is greyed out" (firmware too old).
        if info.get("fontpack"):
            lines.append(f"Font pack: {info['fontpack']}")
        if info.get("unsupported"):
            lines.append(f"Features unavailable on this firmware: {info['unsupported']}")
        lines += [f"Config: {info['config_dir']}", f"Logs: {info['log_dir']}"]
        return "\n".join(lines)

    def _build_about_dialog(self) -> QDialog:
        """Construct the About dialog (host + keyboard info, links, buttons).

        The chrome is shared with the forwarder (`gui/about_dialog.build_about_dialog`).
        Split from :meth:`show_about_dialog` so tests can build it without
        ``exec_()``. No device access, so it works in client mode."""
        info = self._gather_about_info()
        # A variable, not _(info["mode"]): Babel would extract the dict key
        # "mode" as a msgid. The values are N_() marked where they are set.
        mode = info["mode"]
        return about_dialog.build_about_dialog(
            heading=about_dialog.heading_html(
                info["version"],
                " &nbsp;·&nbsp; " + _f("HID protocol P{protocol}",
                                       protocol=info["host_protocol"]),
                f"Python {info['python']} · Qt {info['qt']} · "
                f"{platform.system()} · {_(mode)}"),
            description=_(
                "Host software for the PolyKybd split keyboard with per-keycap "
                "OLED displays — tracks the active window and pushes overlays, "
                "language and keymap updates to the keyboard."),
            # The keyboard's protocol sits next to the host's, so a mismatch is visible here.
            boxed=self._about_status_html(info),
            muted=self._about_env_html(info),
            diagnostics_cb=lambda: self._diagnostics_text(
                self._gather_about_info()),
            clipboard=self.clipboard())

    def show_about_dialog(self):
        """Show the modal About dialog, snapped near the tray icon."""
        dlg = self._build_about_dialog()
        QTimer.singleShot(0, lambda: position_near_tray(dlg, self.tray))
        dlg.exec_()

    def change_system_language(self):
        self.icon_manager.set_thinking()
        
        requested_lang = self.sender().text()
        lang, country = get_lang_and_country(requested_lang)
        result, output = self.helper.set_language(lang, country)
        if not result:
            self.icon_manager.set_warning(
                _f("Changing input language to '{language}' failed with:\n\"{error}\"",
                   language=requested_lang, error=output))
            self.report_device_result(
                "Error", f"Changing input language to '{requested_lang}' failed with:\n\"{output}\"")
        else:
            self.log.info("Change input language to '%s'.", requested_lang)
        
        self.icon_manager.set_idle()

    def change_keeb_language(self):
        lang = self.sender().data()

        if self.client_mode:
            # Change it via the daemon. Update the checkmark now; the next status_changed
            # confirms it.
            def done(ok, msg):
                if ok:
                    self.update_ui_on_lang_change(lang)
                elif self.keeb_lang_menu is not None:
                    self.keeb_lang_menu.setTitle(_f("Could not set {language}: {error}",
                                                    language=lang, error=msg))

            self._core_click(lambda: self.core.set_language(lang), done)
            return

        def _job(cancel):
            result, msg = self.keeb.change_language(lang)
            return (lang, result, msg)

        self.worker.submit("change_keeb_language", _job, on_done=self._emit_done)

    def _on_change_keeb_language_done(self, result):
        lang, ok, msg = result
        if ok and msg == lang:
            self.update_ui_on_lang_change(lang)
        else:
            self.keeb_lang_menu.setTitle(_f("Could not set {language}: {error}",
                                            language=lang, error=msg))

    def refresh_agents_menu(self):
        self._menu_fetch.fetch("agents", self.core.agents_list, self._apply_agents_menu)

    def _build_agents_menu(self):
        """The fixed part of AI Agents: the switch, a placeholder row, Remove
        Agent, Set Up Hooks and Connect Cloud Sessions. _apply_agents_menu() changes only the switch and the
        rows between the separators. A full rebuild left the menu empty until the
        answer came, and on Windows could empty an open popup."""
        from polyhost.gui.integrations_dialog import AGENTS
        menu = self.agents_menu
        self._agents_toggle = QAction(_("Show on the Number Row"), parent=menu, checkable=True)
        # noinspection PyUnresolvedReferences
        self._agents_toggle.triggered.connect(self._toggle_agents_enabled)
        menu.addAction(self._agents_toggle)
        menu.addSeparator()
        self._agents_rows = []
        self._agents_end = menu.addSeparator()
        # Removing an agent frees its key. Needed most for a deleted cloud session:
        # it sends no last report (services/agents/cloud_relay.py).
        self._agents_remove_menu = QMenu(_("Remove Agent"), menu)
        self._agents_remove_menu.setIcon(get_icon("delete.svg"))
        menu.addMenu(self._agents_remove_menu)
        # Opens Integrations at its AI agents page, where the browser extension
        # is set up too (Integrations > Browser).
        hooks = QAction(get_icon("terminal.svg"), _("Set Up Hooks…"), parent=menu)
        # noinspection PyUnresolvedReferences
        hooks.triggered.connect(lambda: self.open_integrations(AGENTS))
        menu.addAction(hooks)
        cloud = QAction(get_icon("cloud.svg"), _("Connect Cloud Sessions…"), parent=menu)
        # noinspection PyUnresolvedReferences
        cloud.triggered.connect(self._show_cloud_sessions)
        menu.addAction(cloud)
        self._set_agent_rows([])

    def _set_agent_rows(self, agents):
        """Replace the agent rows (between the two separators) with `agents`."""
        from polyhost.services.agents.model import vendor as agent_vendor
        menu = self.agents_menu
        for act in self._agents_rows:
            menu.removeAction(act)
            act.deleteLater()
        self._agents_rows = []
        if not agents:
            empty = QAction(_("No agents reported"), parent=menu)
            empty.setEnabled(False)
            self._agents_rows.append(empty)
        states = {"working": _("working"), "waiting": _("waiting"), "done": _("done"),
                  "idle": _("idle"), "stale": _("stale")}
        for agent in agents:
            key = (agent.get("key", 0) + 1) % 10
            text = _f("Key {key}: {name}, {state}, {title}",
                      key=key, name=agent_vendor(agent.get("vendor", "")).name,
                      state=states.get(agent.get("state"), agent.get("state", "")),
                      title=agent.get("headline", ""))
            if agent.get("page"):
                text = _f("Page {page}, {text}", page=agent["page"] + 1, text=text)
            act = QAction(text, parent=menu)
            act.setData((agent.get("vendor"), agent.get("session_id")))
            # noinspection PyUnresolvedReferences
            act.triggered.connect(self._raise_agent_clicked)
            self._agents_rows.append(act)
        for act in self._agents_rows:
            menu.insertAction(self._agents_end, act)
        self._set_remove_rows(agents)

    def _set_remove_rows(self, agents):
        """Remove Agent ▸: one entry per agent (the row's own text), then Remove
        All Inactive (idle, done and stale agents)."""
        remove = self._agents_remove_menu
        remove.clear()
        remove.setEnabled(bool(agents))
        for row, agent in zip(self._agents_rows, agents):
            act = remove.addAction(row.text())
            act.setData((agent.get("vendor"), agent.get("session_id")))
            # noinspection PyUnresolvedReferences
            act.triggered.connect(self._forget_agent_clicked)
        if agents:
            remove.addSeparator()
            inactive = remove.addAction(_("Remove All Inactive"))
            inactive.setEnabled(any(a.get("state") in ("idle", "done", "stale") for a in agents))
            # noinspection PyUnresolvedReferences
            inactive.triggered.connect(self._forget_inactive_clicked)

    def _forget_agent_clicked(self):
        vendor_id, session_id = self.sender().data()

        def done(ok, msg):
            if not ok:
                self.log.info("Could not remove the agent: %s", msg)
        self._core_click(lambda: self.core.agents_forget(vendor_id, session_id), done)

    def _forget_inactive_clicked(self):
        def done(ok, msg):
            if not ok:
                self.log.info("Could not remove the inactive agents: %s", msg)
        self._core_click(self.core.agents_forget_inactive, done)

    def _apply_agents_menu(self, info):
        """The answer of core.agents_list(): the switch and the agent rows. A
        failed call (an exception or no dict) keeps what the menu shows."""
        if not isinstance(info, dict):
            return
        self._agents_toggle.setChecked(bool(info.get("enabled")))
        self._set_agent_rows(info.get("agents") or [])

    def _show_pairing_code(self):
        """The window-report key as a code, for a forwarder on another computer
        (services/forwarder_pairing.py). A local file read: no core needed."""
        from polyhost.gui.forwarder_pairing import show_pairing_code
        show_pairing_code()

    def _show_cloud_sessions(self):
        """Claude Code cloud sessions on the keys (services/agents/cloud_relay.py).
        One dialog at a time; it is not modal, so the tray keeps working."""
        from polyhost.gui.cloud_sessions_dialog import CloudSessionsDialog
        dialog = getattr(self, "_cloud_dialog", None)
        if dialog is None or not dialog.isVisible():
            dialog = self._cloud_dialog = CloudSessionsDialog(self.core, self._core_click)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_agent_open_request(self, payload):
        """A cloud session's key found no window (services/agents/controller.py):
        offer to open its page. Shown without exec_(): a modal from a bridge event
        would dispatch other queued events. A newer press replaces an open question."""
        from PyQt5.QtCore import QUrl
        from PyQt5.QtGui import QDesktopServices
        from polyhost.gui.message_box import MessageBox
        from polyhost.services.agents.cloud_relay import is_session_url
        url = (payload or {}).get("url") if isinstance(payload, dict) else None
        if not is_session_url(url):
            self.log.info("Agent keys: ignored a request to open %r", url)
            return
        title = str(payload.get("title") or "")[:80]
        old = getattr(self, "_agent_open_box", None)
        if old is not None:
            old.close()
        box = self._agent_open_box = MessageBox(
            QMessageBox.Question, _("Open Cloud Session"),
            _f("No browser tab or Claude app window shows the cloud session "
               "\"{title}\". Open it in the browser?", title=title),
            QMessageBox.Cancel, informative=url)
        # The title comes from the session report: shown as text, never as rich
        # text, so it cannot add a link of its own (the box's labels open links).
        box.text.setTextFormat(Qt.PlainText)
        box.informative.setTextFormat(Qt.PlainText)
        self._agent_open_button = box.add_button(_("Open in Browser"),
                                                 QMessageBox.AcceptRole, "open")
        box.set_default(self._agent_open_button)

        def finished(_code):
            if box.clicked_button() is self._agent_open_button:
                QDesktopServices.openUrl(QUrl(url))
        # noinspection PyUnresolvedReferences
        box.finished.connect(finished)
        box.show()
        bring_to_front(box)

    def _toggle_agents_enabled(self, checked):
        def done(ok, msg):
            if not ok:
                self.report_device_result("Error", f"Could not change the setting: {msg}")
        self._core_click(lambda: self.core.settings_set("agents_enabled", bool(checked),
                                                        source="tray"), done)

    def _raise_agent_clicked(self):
        vendor_id, session_id = self.sender().data()

        def done(ok, msg):
            if not ok:
                self.log.info("Could not raise the agent: %s", msg)
        self._core_click(lambda: self.core.agents_raise(vendor_id, session_id), done)

    def read_overlay_mapping_file(self, file):
        if not file:
            # TRANSLATORS: file-dialog filter; keep "(*.poly.yaml)" unchanged.
            mapping_filter = _("PolyKybd overlay mapping (*.poly.yaml)")
            file, _filter = get_open_file_name(None, _('Open file'), '', mapping_filter)
        if file:
            self.core.load_overlay_mapping(file)

    def save_overlay_mapping_file(self, filename="overlay-mapping.poly.yaml"):
        self.core.save_overlay_mapping(filename)

    def _start_update_check(self, on_no_update=None, on_check_error=None, force=False,
                            fw_any=False):
        """Start a background update check.

        ``on_no_update``: the check succeeded and found nothing newer.
        ``on_check_error`` (message): the API/network call failed.
        Both are None for the silent automatic check.
        ``force`` bypasses the throttle (menu checks).
        ``fw_any`` (manual firmware check): with the firmware version unknown,
        compare against "0" so the newest release is offered; otherwise the menu
        stayed on "Checking for firmware update…" with no answer.
        """
        # Throttle AUTOMATIC checks (startup / 6 h timer / on-connect). GitHub's
        # unauthenticated API allows ~60 requests/hour per IP, and every firmware flash
        # reconnects. The throttle is persisted (wall clock, updater cache) so restarts
        # do not reset it, and the stamp is written before the request, so a 403 also
        # backs off 6 h. A manual check passes force=True.
        #
        # device_present, not connected: on a protocol mismatch the version is known
        # and an update must be offered. self.kb_sw_version works in both modes.
        fw_version = _fw_version_str(self.kb_sw_version) if self._fw_actions_allowed() else None
        if fw_any and fw_version is None and self._fw_actions_allowed():
            self.log.info("Firmware version not known: the manual check offers the newest release.")
            fw_version = "0"
        if self._update_checker is not None and self._update_checker.is_alive():
            # A check is already running with its own auto callbacks: do not start a
            # second. Returns False so a manual caller does not enter a "checking…" state
            # it cannot clear.
            #
            # ⚠️ Tested BEFORE the throttle claims anything, and a firmware ask that lands
            # here is REMEMBERED. Typical case: the 15 s startup check is still running
            # host-only when the keyboard connects; claiming first left firmware unchecked
            # for the whole throttle window (CodeRabbit, #271).
            if fw_version and not force and not self._update_checker.checks_firmware:
                self._update_check_fw_retry = True
            return False
        # ⚠️ Decided AFTER the firmware version is read, with a separate firmware
        # stamp: a check before the version is known must not throttle the firmware
        # check (see `claim_automatic_check`).
        if not force and not claim_automatic_check(time.time(), bool(fw_version)):
            self.log.debug("Update check throttled (firmware %s)",
                           "known" if fw_version else "not known yet")
            return False
        self.log.debug("Starting update check (firmware %s)...", fw_version or "not known")

        # An error before host_no_update suppresses the "no update" callback. The
        # closures run on the main thread via the bridge (_on_job_done), so they are
        # stored on self.
        _error_seen = [False]

        def _on_error(msg):
            self.log.warning("Update check error: %s", msg)
            # Set before the callback: it can open a dialog, whose event loop delivers
            # this check's host_no_update while the dialog is open (CodeRabbit, #1268).
            first_error = not _error_seen[0]
            _error_seen[0] = True
            if first_error and on_check_error is not None:
                on_check_error(msg)
            # Host and firmware errors emit the same event. A firmware click is settled
            # when the check ends (`_on_update_check_finished`): after a failed host check
            # the firmware check still runs and can answer it.
            if self._await_manual_fw_prompt:
                self._manual_fw_check_failed = True

        def _host_no_update():
            if _error_seen[0]:
                return  # error was already surfaced via on_check_error
            if self._pending_release is not None:
                # A release reported earlier this session is gone (withdrawn or replaced): drop
                # it, or the menu installs from a URL that now 404s. Only a successful check
                # does this; an unreachable GitHub says nothing about the release.
                self.log.info("Previously reported host update %s is no longer offered",
                              self._pending_release.version)
                self._pending_release = None
                self._auto_prompted_host_version = None
                self.update_action.setText(_("Check for updates..."))
                self._refresh_updates_marker()
            self.log.debug("No host update available")
            if on_no_update is not None:
                on_no_update()

        def _fw_no_update(blocked=None):
            if blocked is not None:
                self.log.warning("Firmware %s is newer but has no flashable .bin",
                                 getattr(blocked, "version", "?"))
            elif self._pending_fw_release is not None:
                # Not in the `blocked` branch: there the newest release has no .bin, but the
                # one we hold is still flashable.
                self.log.info("Previously reported firmware update %s is no longer offered",
                              self._pending_fw_release.version)
                self._pending_fw_release = None
                self._auto_prompted_fw_version = None
                self._reset_fw_update_action()   # also refreshes the marker
            else:
                self.log.debug("No firmware update available")
            if self._await_manual_fw_prompt:
                self._await_manual_fw_prompt = False
                self._on_manual_no_fw_update(blocked)

        self._update_check_error = _on_error
        self._update_host_no_update = _host_no_update
        self._update_fw_no_update = _fw_no_update

        b = self.bridge
        self._update_checker = UpdateChecker(
            current_fw_version=fw_version,
            on_update_available=lambda r: b.job_done.emit("update_available", r),
            on_fw_up_available=lambda r: b.job_done.emit("fw_up_available", r),
            on_host_no_update=lambda: b.job_done.emit("update_host_no_update", None),
            on_fw_no_update=lambda blocked=None: b.job_done.emit("update_fw_no_update", blocked),
            on_error=lambda msg: b.job_done.emit("update_check_error", msg),
            on_finished=lambda: b.job_done.emit("update_check_finished", None),
        )
        self._update_checker.start()
        return True

    def _on_update_check_finished(self):
        """Run what arrived while a check was busy: a click, or a firmware check
        behind a host-only one.

        The finished event is emitted inside the checker's `run()`, so the thread can
        still read alive; a short join is enough.
        """
        check_failed, self._manual_fw_check_failed = self._manual_fw_check_failed, False
        if check_failed and self._await_manual_fw_prompt:
            # GitHub did not answer the click. The release found earlier is still
            # installable, so offer that one.
            self._await_manual_fw_prompt = False
            self._reset_fw_update_action()
            release = self._pending_fw_release
            if release is not None:
                self.firmware_update_action.setText(
                    _f("Update firmware to v{version}…", version=release.version))
                self._fallback_prompt(self._prompt_and_flash, release)
        if self._update_manual_retry or self._update_manual_fw_retry:
            # A forced manual check also covers firmware, so it replaces a
            # queued firmware retry.
            host_click, self._update_manual_retry = self._update_manual_retry, False
            fw_click, self._update_manual_fw_retry = self._update_manual_fw_retry, False
            self._update_check_fw_retry = False
            if self._update_checker is not None:
                self._update_checker.join(timeout=2)
            if host_click:
                self._on_update_clicked()
            if fw_click:
                self._on_fw_up_clicked()
            return
        if not self._update_check_fw_retry:
            return
        self._update_check_fw_retry = False
        if self._update_checker is not None:
            self._update_checker.join(timeout=2)
        self._start_update_check()

    def _on_update_available(self, release):
        self._pending_release = release
        self.update_action.setText(_f("Update to v{version} available", version=release.version))
        self._refresh_updates_marker()
        self.log.info("Update available: %s", release.version)
        if self._await_manual_prompt or self._update_manual_retry:
            # The user asked: open the dialog rather than a balloon. Clearing
            # the retry stops the finished event from running a second check.
            self._await_manual_prompt = False
            self._update_manual_retry = False
            self._fallback_prompt(self._prompt_and_install, release)
        elif self._balloons_reach_user():
            self.show_balloon(
                _("PolyKybdHost Update"),
                _f("Version {version} is available. Click the tray icon to update.",
                   version=release.version),
            )
        elif self._auto_prompted_host_version != release.version:
            # No balloon on this platform: open the dialog the click would have opened, as
            # the forwarder does.
            self._auto_prompted_host_version = release.version
            self._fallback_prompt(self._prompt_and_install, release)

    def _on_update_clicked(self):
        if self._update_installer is not None and self._update_installer.is_alive():
            return
        # ⚠️ Ask GitHub on every click, also with a release already found. The app can
        # have found it hours ago; offering that one installed an outdated version and
        # needed a second update (field report, 2026-12-22).
        #
        # Enter "checking" mode only if a run started; an in-flight silent auto-check
        # would leave the action stuck on "Checking…".
        if self._start_update_check(
            on_no_update=self._on_manual_no_update,
            on_check_error=self._on_manual_check_error,
            force=True,
        ):
            self.update_action.setText(_("Checking for updates..."))
            self._await_manual_prompt = True
        elif self._update_checker is not None and self._update_checker.is_alive():
            # An automatic check is running with silent callbacks. Remember the click: a
            # found release opens the install dialog, otherwise the finished event reruns
            # this as a manual check so "no update" and failures are reported.
            self._update_manual_retry = True

    def _on_manual_no_update(self):
        self._await_manual_prompt = False
        self.update_action.setText(_("No updates available"))
        _msgbox(QMessageBox.Information, _("PolyKybdHost Update"),
                _f("You are running the latest version (v{version}).", version=__version__))
        self.update_action.setText(_("Check for updates..."))

    def _on_manual_check_error(self, msg: str):
        if self._pending_release is not None:
            if self._await_manual_prompt:
                # GitHub did not answer. The release found earlier is still installable.
                self._await_manual_prompt = False
                self.update_action.setText(_f("Update to v{version} available",
                                              version=self._pending_release.version))
                self._fallback_prompt(self._prompt_and_install, self._pending_release)
            # Otherwise only the firmware half failed: this check already offered the
            # host release.
            return
        self._await_manual_prompt = False
        self.update_action.setText(_("Check for updates..."))
        _msgbox(QMessageBox.Warning, _("PolyKybdHost Update"),
                _f("Could not check for updates:\n\n{error}\n\n"
                   "Run with --dev 1 for details.", error=msg))

    def _prompt_and_install(self, release):
        date_str = format_release_date(release.published_at)
        info = _f("Released: {date}", date=date_str) + "\n" if date_str else ""
        message = _f("Version {version} is available.", version=release.version) + "\n" + info
        if not confirm_update(_("Update PolyKybdHost"), message,
                              notes=getattr(release, "notes", ""),
                              html_url=getattr(release, "html_url", ""),
                              release_name=dialog_release_name(release),
                              question=_("Download, install, and restart now?")):
            return
        self._run_update_installer(release)

    def _run_update_installer(self, release):
        if self._update_installer is not None and self._update_installer.is_alive():
            self.log.debug("Update installer already running; ignoring re-entry")
            return

        self.update_action.setEnabled(False)
        self._update_progress = _progress_dlg(
            _f("Downloading v{version}…", version=release.version), _("PolyKybdHost Update"),
            tray_icon=self.tray, headline=update_headline(release.version))

        if self.client_mode:
            # The daemon owns the device and the protocol gate (its loaded
            # `_version.__protocol__`), so it must install and re-exec. A GUI-side install
            # left the daemon on the old protocol, rejecting the keyboard until restarted.
            # Its update_* events reach the same _on_job_done handlers. The release is
            # re-resolved daemon-side.
            ok, payload = self.core.install_update()
            if not ok:
                self._on_update_failed(str(payload))
            elif isinstance(payload, dict) and payload.get("version"):
                self._update_ui.set_version(payload["version"])
            return

        b = self.bridge
        self._update_installer = UpdateInstaller(
            release,
            on_progress=lambda pct, msg: b.job_done.emit("update_progress", (pct, msg)),
            on_finished_ok=lambda: b.job_done.emit("update_finished_ok", None),
            on_relay_needed=lambda path: b.job_done.emit("update_relay_needed", path),
            on_failed=lambda msg: b.job_done.emit("update_failed", msg),
            on_newer=lambda rel: b.job_done.emit("update_newer", rel),
        )
        self._update_installer.start()

    def _on_update_progress(self, percent, message):
        self._update_ui.on_progress(percent, message)

    def _on_update_done(self):
        if self._update_progress is not None:
            self._update_progress.close()
            self._update_progress = None
        if self.client_mode:
            # The daemon re-execs itself on the new code (headless.py `_on_update_event`).
            # Wait for it to go down and rebind before reconnecting: restarting now would
            # re-attach to the old daemon or race its re-exec into a second daemon. See
            # _await_daemon_restart_then_relaunch.
            self.log.info("Update applied by the daemon; waiting for it to restart…")
            self._await_daemon_restart_then_relaunch()
            return
        self.log.info("Update applied, restarting...")
        # Re-exec after the event loop unwinds (main_app checks wants_restart), not via
        # os.execv inside this slot.
        self.wants_restart = True
        self.quit_app()

    def _await_daemon_restart_then_relaunch(self):
        """Client mode: after a daemon self-update, poll the control endpoint until
        the daemon has gone down and come back LIVE, then relaunch this GUI. The
        down→up transition stops a re-attach to the old daemon; waiting for LIVE
        stops a race that spawns a second daemon."""
        from polyhost.server import instance as inst
        address = getattr(self.core, "_address", None)
        authkey = getattr(self.core, "_authkey", None)
        interval_ms = 400
        state = {"saw_down": False, "elapsed_ms": 0}

        def _relaunch(reason):
            self.log.info("Relaunching GUI to reconnect to the core daemon (%s).", reason)
            self.wants_restart = True
            self.quit_app()

        def poll():
            if self.is_closing:
                return
            try:
                outcome = inst.probe_existing(address, authkey, timeout=0.3)
            except Exception:  # noqa: BLE001 — a probe error means "not reachable"
                outcome = inst.STALE
            if not state["saw_down"]:
                if outcome != inst.LIVE:
                    state["saw_down"] = True
            elif outcome == inst.LIVE:
                _relaunch("daemon back up on the new version")
                return
            state["elapsed_ms"] += interval_ms
            if state["elapsed_ms"] >= 30000:
                # No clean transition seen. Relaunch anyway: main_app spawns a daemon if none
                # is live.
                _relaunch("timed out waiting for the daemon restart")
                return
            QTimer.singleShot(interval_ms, poll)

        QTimer.singleShot(interval_ms, poll)

    def _on_relay_needed(self, relay_path: str):
        """Windows: some files (e.g. hidapi.dll) were locked by the running process.

        A relay script copies them after we exit, then relaunches the app. All
        other files were already copied.
        """
        if self.client_mode:
            # The daemon ran the installer, so its own `_on_update_event` spawns the relay.
            # This GUI must NOT spawn it too; it only reconnects once the daemon is back.
            self.log.info("Daemon staged a locked-file relay (%s); "
                          "waiting for it to restart.", relay_path)
            if self._update_progress is not None:
                self._update_progress.close()
                self._update_progress = None
            self._await_daemon_restart_then_relaunch()
            return
        self.log.info("Relay restart needed for locked files: %s", relay_path)
        # Detached + windowless (updater.spawn_detached): the relay must outlive this
        # process, have no console, and not die with a job object (VS Code debugger).
        if not self._update_ui.stage_relay(relay_path):
            # Nothing would finish the copy and the tree is partly rewritten: report it and
            # stay up. The log keeps the English.
            relay_failed = N_("Could not start the update relay; the update is "
                              "incomplete. See the log for details.")
            self._on_update_failed(relay_failed, shown=_(relay_failed))
            return
        # Brief pause so the user sees the "Restarting" label before the window vanishes.
        QTimer.singleShot(1200, self.quit)

    def _on_update_failed(self, message, shown=None):
        """``message`` is logged as is; ``shown``, when given, is what the
        dialog displays instead (a translation of a message of our own)."""
        if self._update_progress is not None:
            self._update_progress.close()
            self._update_progress = None
        self.update_action.setEnabled(True)
        self.log.error("Update failed: %s", message)
        show_copyable_error(_("Update failed"), _("The update did not finish."),
                            translate_message(message) if shown is None else shown,
                            commands=fix_commands_from_message(message))

    # ------------------------------------------------------------------
    # Balloon notifications
    # ------------------------------------------------------------------

    def _fallback_prompt(self, prompt, release):
        """Open a no-balloon fallback dialog, never two at once.

        ⚠️ One check reports the host release, then the firmware release, both as
        queued events. A modal's nested event loop dispatches the second while the
        first is open, so dialogs stack, and accepting the host update can restart
        during a firmware flash. Queue the second and run it when the first closes.

        ⚠️ **EVERY update prompt goes through here: grep for
        `_prompt_and_install(` / `_prompt_and_flash(`; this method should be the only
        caller.** Serializing only the automatic path left the manual
        `_await_manual_*` paths stacking dialogs (CodeRabbit, #257, third time).

        ⚠️ **A dialog the user ACCEPTED ends the drain.** `_prompt_and_install`
        returns once the installer has STARTED, so draining further would open the
        firmware prompt during the install (CodeRabbit, #257). Dropped prompts stay
        on the Updates row."""
        if self._fallback_prompt_busy:
            self._fallback_prompt_queue.append((prompt, release))
            return
        self._fallback_prompt_busy = True
        try:
            prompt(release)
            while self._fallback_prompt_queue and not self._update_in_flight():
                queued_prompt, queued_release = self._fallback_prompt_queue.pop(0)
                queued_prompt(queued_release)
            self._fallback_prompt_queue.clear()
        finally:
            self._fallback_prompt_busy = False

    def _update_in_flight(self):
        """True once an accepted dialog has started a download/install/flash. Both
        progress dialogs exist exactly while such work runs."""
        return self._update_progress is not None or self._fw_up_progress is not None

    def _balloons_reach_user(self):
        """Whether ``show_balloon`` is seen at all. False on macOS unless we
        are running from a real .app bundle — see `gui/tray_notify`."""
        return QSystemTrayIcon.supportsMessages() and balloons_are_delivered()

    def show_balloon(self, title: str, message: str, msec: int = 8000):
        if not self._balloons_reach_user():
            # Still call showMessage, but log it: otherwise a log bundle cannot show what
            # the user was never told.
            self.log.debug("Balloon not delivered on this platform: %s — %s",
                           title, message)
        self.tray.showMessage(title, message, QSystemTrayIcon.Information, msec)

    def _refresh_updates_marker(self):
        """Put the pending versions on the top-level ``Updates`` row, where a user
        who never saw a balloon will look."""
        self.updates_menu.setTitle(updates_menu_title(
            getattr(self._pending_release, "version", None),
            getattr(self._pending_fw_release, "version", None)))
        self._refresh_tray_tooltip()

    def _refresh_tray_tooltip(self):
        """Decide the tray's resting tooltip and hand it to ``IconStateManager``.

        Priority: a running font-pack flash (live percentage), a pending update, the
        idle version line. ⚠️ Use ``set_base_tooltip``, not ``tray.setToolTip``:
        ``IconStateManager`` restores its own stored tooltip when a warning expires,
        so a direct write is lost (CodeRabbit, #257)."""
        resting = (self._fontpack_tooltip
                   or updates_tooltip(getattr(self._pending_release, "version", None),
                                      getattr(self._pending_fw_release, "version", None))
                   or self._idle_tooltip)
        transport = self._transport_tooltip()
        self.icon_manager.set_base_tooltip(f"{resting}\n{transport}" if transport else resting)

    # ------------------------------------------------------------------
    # Font-pack flash progress (auto on connect, or manual via polyctl)
    # ------------------------------------------------------------------

    def _on_fontpack_progress(self, result):
        """Show a font-pack transfer in the tray. Keys do not work while flashing,
        so announce it once and keep a live percentage in the tooltip.

        The doom game data / engine pack use the same events; the wording comes from
        the payload's "kind"."""
        result = result or {}
        texts = _FLASH_TEXTS[_flash_kind(result)]
        if not self._fontpack_flashing:
            self._fontpack_flashing = True
            self.show_balloon("PolyKybd",  # i18n: skip
                              _(texts.start), 5000)
        pct = result.get("pct")
        if pct is not None:
            self._fontpack_tooltip = _f(texts.progress, percent=pct)
            self._refresh_tray_tooltip()

    def _on_fontpack_done(self, result):
        result = result or {}
        texts = _FLASH_TEXTS[_flash_kind(result)]
        self._fontpack_flashing = False
        self._fontpack_tooltip = ""
        self._refresh_tray_tooltip()
        if result.get("ok"):
            self.show_balloon("PolyKybd",  # i18n: skip
                              _(texts.done), 4000)
        else:
            self.tray.showMessage("PolyKybd",  # i18n: skip
                                  _f(texts.failed, error=result.get('msg', '')),
                                  QSystemTrayIcon.Warning, 6000)
            self._maybe_show_split_link_help(result)

    def _on_fontpack_stale(self, result):
        """Auto Flash is off and the keyboard is behind on font bundles.

        Once per session. The Updates menu row says the same on every platform,
        which matters because balloons never reach macOS users."""
        if self._fontpack_stale_shown:
            return
        self._fontpack_stale_shown = True
        bundles = (result or {}).get("bundles") or []
        self.show_balloon("PolyKybd",  # i18n: skip
                          _nf("{n} keyboard font bundle is out of date, and Auto Flash is "
                              "off. Use Updates \u2192 Update keyboard fonts.",
                              "{n} keyboard font bundles are out of date, and Auto Flash is "
                              "off. Use Updates \u2192 Update keyboard fonts.",
                              len(bundles)), 8000)

    def _maybe_show_split_link_help(self, result):
        """Open the .uf2 recovery help when a flash found the other half silent.

        The automatic font-pack pass opens it only once per session; a user-started
        firmware update opens it every time (HidFwUpDialog._finalize). ⚠️ The tray
        message alone is not enough: it never reaches macOS users
        (_balloons_reach_user)."""
        msg = result.get("msg", "")
        if not (result.get("split_link_down") or is_split_link_failure(msg)):
            return
        if self._split_link_help_shown:
            return
        self._split_link_help_shown = True
        self.log.warning("Font pack flash: the other keyboard half did not confirm; "
                         "opening the .uf2 recovery help.")
        # Deferred a tick: this runs from a bridge event, see split_link_dialog.
        QTimer.singleShot(0, functools.partial(show_split_link_help, msg))

    def _on_balloon_clicked(self):
        if self._update_installer is not None and self._update_installer.is_alive():
            return
        # The menu rows' handlers: a balloon click needs the same fresh check.
        if self._pending_release is not None:
            self._on_update_clicked()
        elif self._pending_fw_release is not None:
            self._on_fw_up_clicked()

    # ------------------------------------------------------------------
    # Firmware update
    # ------------------------------------------------------------------

    def _on_fw_up_available(self, release):
        self._pending_fw_release = release
        self.firmware_update_action.setText(_f("Update firmware to v{version}…",
                                               version=release.version))
        self.firmware_update_action.setVisible(True)
        self._refresh_updates_marker()
        self.managed_connection_status()
        self.log.info("Firmware update available: %s", release.version)
        if self._await_manual_fw_prompt or self._update_manual_fw_retry:
            self._await_manual_fw_prompt = False
            self._update_manual_fw_retry = False
            self._fallback_prompt(self._prompt_and_flash, release)
        elif self._balloons_reach_user():
            self.show_balloon(
                _("PolyKybd Firmware Update"),
                _f("New firmware v{version} is available. Click the tray icon to update.",
                   version=release.version),
            )
        elif self._auto_prompted_fw_version != release.version:
            self._auto_prompted_fw_version = release.version
            self._fallback_prompt(self._prompt_and_flash, release)

    def _on_fw_up_clicked(self):
        if self._fw_up_downloader is not None and self._fw_up_downloader.is_alive():
            return
        if not self._fw_actions_allowed():
            # Without a keyboard the check could only run host-only, and nothing
            # would ever answer this click. Say why instead.
            _msgbox(QMessageBox.Warning, _("Firmware Update"),
                    _("The keyboard must be connected to update the firmware."))
            return
        # The firmware result comes via _await_manual_fw_prompt and _fw_no_update.
        # Checks also with a release already found, and flips the UI only if a run
        # started (both: see _on_update_clicked).
        if self._start_update_check(force=True, fw_any=True):
            self.firmware_update_action.setText(_("Checking for firmware update…"))
            self.firmware_update_action.setEnabled(False)
            self._await_manual_fw_prompt = True
        elif self._update_checker is not None and self._update_checker.is_alive():
            self._update_manual_fw_retry = True

    def _on_manual_no_fw_update(self, blocked=None):
        self._await_manual_fw_prompt = False
        self.firmware_update_action.setText(_("Check for firmware update…"))
        self.firmware_update_action.setEnabled(self._fw_actions_allowed())
        known = _fw_version_str(self.kb_sw_version) if self._fw_actions_allowed() else None
        fw_version = known or _("unknown")
        if blocked is not None:
            # The newest release has no .bin; "you are running the latest" would be false
            # and hide a broken release.
            _msgbox(QMessageBox.Warning, _("PolyKybd Firmware"),
                    _f("Firmware v{version} has been released, but it does not "
                       "include a downloadable firmware file, so it cannot be installed "
                       "yet.\n\nYour keyboard is on v{current}. This usually means the "
                       "release build failed — the release page will get its firmware "
                       "once that is fixed.", version=blocked.version, current=fw_version)
                    + (f"\n\n{blocked.html_url}" if blocked.html_url else ""))
            return
        if known is None:
            # Asked against "0", so "no update" means no release was found at all.
            _msgbox(QMessageBox.Warning, _("PolyKybd Firmware"),
                    _("No firmware release could be found."))
            return
        _msgbox(QMessageBox.Information, _("PolyKybd Firmware"),
                _f("You are running the latest firmware (v{version}).", version=fw_version))

    def _prompt_and_flash(self, release, replaces=None):
        """``replaces``: the version the user accepted before, when ``release`` turned out
        to be the latest one right before the download."""
        # Deliberately NOT gated on self.connected: a protocol-mismatched
        # keyboard reports connected=False but must remain updatable.
        if not self._fw_actions_allowed():
            _msgbox(QMessageBox.Warning, _("Firmware Update"),
                    _("The keyboard must be connected to update the firmware."))
            return
        date_str = format_release_date(release.published_at)
        info = _f("Released: {date}", date=date_str) + "\n" if date_str else ""
        current = _fw_version_str(self.kb_sw_version)
        installed = (_f("Installed: v{version}", version=current) if current
                     else _("Installed: unknown (the keyboard did not report its version)"))
        message = (_f("Firmware {version} is available.", version=release.version) + "\n"
                   + info + installed + "\n\n"
                   + _("Both halves update over HID and reboot automatically."))
        if replaces:
            message = (_f("You chose v{old}, but v{version} is the latest release now.",
                          old=replaces, version=release.version) + "\n\n" + message)
        skipped = getattr(release, "skipped_broken", "")
        if skipped:
            # The newest release has no firmware file (a failed release build); this
            # is the newest one before it that has one.
            message += "\n\n" + _f("Firmware v{newer} has been released without a "
                                    "firmware file, so this offers v{version}, the newest "
                                    "release that has one.",
                                    newer=skipped, version=release.version)
        changes = keymap_changes(current, release.version)
        if changes:
            message += ("\n\n" + _("This update changes your stored keymap once:")
                        + "".join("\n• " + _(text) for text in changes) + "\n"
                        + _("Keys you remapped and your macros stay as they are."))
        if not confirm_update(_("Update PolyKybd Firmware"), message,
                              notes=getattr(release, "notes", ""),
                              html_url=getattr(release, "html_url", ""),
                              release_name=dialog_release_name(release),
                              question=_("Download and flash now?")):
            return
        self._run_fw_up_downloader(release)

    def _run_fw_up_downloader(self, release):
        if self._fw_up_downloader is not None and self._fw_up_downloader.is_alive():
            return

        self.firmware_update_action.setEnabled(False)
        self._fw_download_cancel = [False]
        self._fw_up_progress = _progress_dlg(
            _f("Downloading firmware v{version}…", version=release.version),
            _("Firmware Update"),
            tray_icon=self.tray, on_cancel=self._on_fw_download_cancel)

        b = self.bridge
        self._fw_up_downloader = FwUpDownloader(
            release,
            on_progress=lambda pct, msg: b.job_done.emit("fw_download_progress", (pct, msg)),
            on_finished=lambda ok, err, path: b.job_done.emit("fw_download_done", (ok, err, path)),
            cancel_flag=self._fw_download_cancel,
            on_newer=lambda rel: b.job_done.emit("fw_download_newer", rel),
            current_fw_version=_fw_version_str(self.kb_sw_version) or "0",
        )
        self._fw_up_downloader.start()

    def _on_fw_download_newer(self, release):
        """Another firmware release is the latest since the user accepted the dialog, and
        nothing was downloaded. Ask again: each version has its own notes and keymap
        changes."""
        if self._fw_download_cancel is not None and self._fw_download_cancel[0]:
            self._on_fw_download_done(False, "", "")   # Cancel, pressed meanwhile
            return
        self._fw_download_cancel = None
        if self._fw_up_progress is not None:
            self._fw_up_progress.close()
            self._fw_up_progress = None
        accepted = self._fw_up_downloader.release.version
        # The event is emitted inside the thread's run(), and a thread that still reads
        # alive would block the next download.
        self._fw_up_downloader.join(timeout=2)
        self._pending_fw_release = release
        self._auto_prompted_fw_version = release.version
        self.firmware_update_action.setText(
            _f("Update firmware to v{version}…", version=release.version))
        self.firmware_update_action.setEnabled(self._fw_actions_allowed())
        self._refresh_updates_marker()
        self._prompt_and_flash(release, replaces=accepted)

    def _on_fw_download_cancel(self):
        """User pressed Cancel while the .bin was downloading from GitHub.

        Nothing was sent to the keyboard yet, so this is always safe. The thread
        aborts on the next chunk and _on_fw_download_done resets the UI."""
        if self._fw_download_cancel is not None:
            self._fw_download_cancel[0] = True
        if self._fw_up_progress is not None:
            self._fw_up_progress.setLabelText(_("Cancelling…"))

    def _on_fw_download_progress(self, percent: int, message: str):
        if self._fw_up_progress is None:
            return
        # Don't overwrite the "Cancelling…" label with late download progress.
        if self._fw_download_cancel is not None and self._fw_download_cancel[0]:
            return
        self._fw_up_progress.setLabelText(translate_message(message))
        self._fw_up_progress.setValue(percent)

    def _on_fw_download_done(self, ok: bool, error: str, bin_path: str):
        cancelled = bool(self._fw_download_cancel and self._fw_download_cancel[0])
        self._fw_download_cancel = None
        if self._fw_up_progress is not None:
            self._fw_up_progress.close()
            self._fw_up_progress = None

        if cancelled:
            # Discard the partial temp file and its .sig. Nothing reached the keyboard.
            discard_fw_download(bin_path)
            self.log.info("Firmware download cancelled by user.")
            if self._pending_fw_release is not None:
                self.firmware_update_action.setText(
                    _f("Update firmware to v{version}…",
                       version=self._pending_fw_release.version))
                self.firmware_update_action.setVisible(True)
                self.firmware_update_action.setEnabled(self._fw_actions_allowed())
            else:
                self._reset_fw_update_action()
            return

        if not ok:
            self.firmware_update_action.setEnabled(True)
            self.log.error("Firmware download failed: %s", error)
            _msgbox(QMessageBox.Warning, _("Firmware Update Failed"),
                    _f("Could not download the firmware:\n\n{error}",
                       error=translate_message(error)))
            return

        if self.client_mode:
            # The daemon owns the device: flash over the fw.flash RPC. It queues async, so
            # the temp file must outlive this call; it is removed on the terminal
            # fw_apply_done / failed fw_flash_done (_on_flash_done, _pending_fw_tmp_path).
            self._pending_fw_tmp_path = bin_path
            self._flash_dialog = HidFwUpDialog(
                None, bin_path, parent=None, apply_after=True,
                tray_icon=self.tray, external=True)
            self._flash_dialog.show()
            ok2, payload = self.core.flash_firmware(bin_path, apply=True)
            if not ok2:
                # Never queued, so no terminal event will reset the action: do it here.
                self._flash_dialog.feed_finished(False, str(payload))
                self._cleanup_fw_release_tmp()
                self._pending_fw_release = None
                self._reset_fw_update_action()
                return
            # Queued OK: hide the "Update firmware to vX…" prompt while the daemon
            # flashes; the terminal event restores the action (see _on_flash_done).
            self._pending_fw_release = None
            self._refresh_updates_marker()
            self.firmware_update_action.setVisible(False)
            self.managed_connection_status()
            return

        import os
        # Hold the worker off for the whole flash + apply: the reconnect probe would
        # re-acquire the re-enumerating device and corrupt the transfer. exclusive()
        # suspends periodics and waits for the running job.
        with self.worker.exclusive():
            try:
                dlg = HidFwUpDialog(self.keeb.hid, bin_path, parent=None, apply_after=True,
                                   tray_icon=self.tray,
                                   pipe_port=self.core.pipe_port_for_update(),
                                   max_size=self.core.fw_up_max_size())
                dlg.exec_()
            finally:
                discard_fw_download(bin_path)

        self._pending_fw_release = None
        self._reset_fw_update_action()
        self.managed_connection_status()

    def _reset_fw_update_action(self):
        """Return the firmware action to its idle 'Check for firmware update…'
        state after a flash ends, so the entry is never left hidden (both modes)."""
        self.firmware_update_action.setText(_("Check for firmware update…"))
        self.firmware_update_action.setVisible(True)
        self.firmware_update_action.setEnabled(self._fw_actions_allowed())
        self._refresh_updates_marker()

    def _cleanup_fw_release_tmp(self):
        """Remove the temp .bin (and its .sig) downloaded for the client-mode
        GitHub update flow. No-op when there's nothing pending (the manual client
        flash uses the user's own file, so it never sets _pending_fw_tmp_path)."""
        path = self._pending_fw_tmp_path
        if not path:
            return
        self._pending_fw_tmp_path = None
        discard_fw_download(path)

    # udev rule install (Linux)
    def _refresh_udev_action(self):
        """Show the udev entry while the installed rule is missing or lacks a line
        of the shipped file. Two file reads per menu open. Logged once per change."""
        if self.udev_action is None:
            return
        try:
            status = linux_udev.rule_status()
        except OSError as exc:
            # The shipped file itself is unreadable: nothing to install, and
            # an exception here would keep the menu from opening at all.
            status = linux_udev.STATUS_OK
            if self._udev_status != status:
                self.log.warning("udev rule check skipped, %s unreadable: %s",
                                 linux_udev.RULES_SRC, exc)
        self.udev_action.setVisible(status != linux_udev.STATUS_OK)
        if status != self._udev_status:
            if status != linux_udev.STATUS_OK:
                self.log.info("udev rule %s: %s is %s, offering the install in the tray.",
                              status, linux_udev.RULES_DST, status)
            self._udev_status = status

    def _on_install_udev_clicked(self):
        """Explain the rule, then install it as root through pkexec on a thread
        (the call blocks while the password prompt is open)."""
        if self._udev_thread is not None and self._udev_thread.is_alive():
            return
        if _msgbox(QMessageBox.Question, _("Allow access to the keyboard"),
                   _("On Linux a udev rule lets this app open the keyboard without "
                     "root: its HID interface, and its serial port for faster "
                     "firmware and font-pack updates. The rule file is "
                     "/etc/udev/rules.d/99-hid.rules.\n\n"
                     "The system will ask for your password (PolicyKit). Afterwards, "
                     "unplug the keyboard and plug it in again."),
                   buttons=QMessageBox.Yes | QMessageBox.Cancel,
                   default=QMessageBox.Yes) != QMessageBox.Yes:
            return
        self.udev_action.setEnabled(False)
        b = self.bridge

        def work():
            # Always emit, or the entry stays disabled until the next start.
            try:
                ok, err = linux_udev.install_rules()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("udev rule install raised")
                ok, err = False, linux_udev.MSG_NOT_STARTED.format(error=exc)
            b.job_done.emit("udev_install_done", (ok, err))

        self._udev_thread = threading.Thread(target=work, name="udev-install", daemon=True)
        self._udev_thread.start()

    def _on_udev_install_done(self, ok: bool, error: str):
        if self.udev_action is not None:
            self.udev_action.setEnabled(True)
        if ok:
            self._udev_status = None    # re-log on the next menu open
            self._fallback_prompt(self._udev_installed_dialog, None)
            return
        if error == linux_udev.MSG_DISMISSED:
            return      # the user closed the prompt: nothing to report
        self._fallback_prompt(self._udev_failed_dialog, error)

    # Both result dialogs open from a bridge event, so they go through
    # _fallback_prompt (#257).
    def _udev_installed_dialog(self, _release):
        _msgbox(QMessageBox.Information, _("Allow access to the keyboard"),
                _("The udev rule is installed.\n\n"
                  "Unplug the keyboard and plug it in again so the new "
                  "permissions apply."))

    def _udev_failed_dialog(self, error):
        # The same dialog as a failed update: the details can be copied, and
        # "Copy Fix Commands" puts the terminal equivalent on the clipboard.
        show_copyable_error(_("Allow access to the keyboard"),
                            _("The udev rule was not installed."),
                            _f("{error}\n\nYou can also run these commands in a terminal:\n{commands}",
                               error=translate_message(error),
                               commands=linux_udev.manual_commands()),
                            commands=linux_udev.manual_commands())

    # WinCompose install (Windows)
    # ------------------------------------------------------------------

    def _refresh_wincompose_action(self):
        """Show 'Install WinCompose…' exactly while WinCompose is NOT running.

        Runs on every tray-menu open (~50 ms TASKLIST; no polling). When WinCompose
        started or stopped since the last look, re-push the unicode input mode: the
        core only sends it on connect.

        ⚠️ The FIRST probe counts too: at logon the core probes before WinCompose
        starts and pushes plain Windows, so the first menu open is the first chance
        to fix it. A redundant push costs one HID command; EEPROM is written only on
        change.

        ⚠️ It fires in BOTH directions: after WinCompose quits, its sequences
        produce nothing."""
        if self.wincompose_action is None:
            return
        running = wincompose_running()
        self.wincompose_action.setVisible(not running)
        # Any change of state, including the first probe (was_running is None) —
        # see the two notes above.
        if self._wincompose_was_running != running:
            self.log.info("WinCompose is %srunning — re-applying the unicode input mode.",
                          "" if running else "no longer ")
            # ⚠️ OFF the Qt main thread: refresh_unicode_mode ends in a bounded run_sync
            # (5 s) or a daemon RPC, which would freeze the menu on a paused or flashing
            # keyboard. RemoteCore takes its own _rpc_lock, so this is thread-safe.
            threading.Thread(target=self._reapply_unicode_mode,
                             name="poly-unicode-refresh", daemon=True).start()
        self._wincompose_was_running = running

    def _reapply_unicode_mode(self):
        """Re-push the unicode input mode; runs on its own thread (see caller)."""
        try:
            ok, payload = self.core.refresh_unicode_mode()
        except Exception as e:  # noqa: BLE001 — no keyboard / daemon not up yet
            ok, payload = False, e
        if not ok:
            self.log.warning("Could not re-apply the unicode input mode: %s", payload)

    def _on_install_wincompose_clicked(self):
        """Explain what WinCompose is, then download + start its installer.

        Falls back to the releases page when no installer asset can be resolved."""
        if self._wincompose_downloader is not None and self._wincompose_downloader.is_alive():
            return
        if _msgbox(QMessageBox.Question, _("Install WinCompose"),
                   _("WinCompose lets your PolyKybd type any unicode character on "
                     "Windows — emoji, accents and the language layers all go through "
                     "it. Without it the keyboard falls back to the far more limited "
                     "native Windows input.\n\n"
                     "PolyKybd's build of WinCompose will be downloaded from GitHub and "
                     "its installer started (Windows will ask you to confirm)."),
                   buttons=QMessageBox.Yes | QMessageBox.Cancel,
                   default=QMessageBox.Yes) != QMessageBox.Yes:
            return

        self.wincompose_action.setEnabled(False)
        self._wincompose_cancel = [False]
        self._wincompose_progress = _progress_dlg(
            _("Looking for the latest WinCompose release…"), _("Install WinCompose"),
            tray_icon=self.tray, on_cancel=self._on_wincompose_cancel)

        # The release lookup makes two HTTP requests, so it runs on the download thread.
        b = self.bridge
        self._wincompose_downloader = wincompose_install.InstallerDownloader(
            on_progress=lambda pct, msg: b.job_done.emit("wincompose_download_progress",
                                                         (pct, msg)),
            on_finished=lambda ok, err, path: b.job_done.emit("wincompose_download_done",
                                                              (ok, err, path)),
            cancel_flag=self._wincompose_cancel,
        )
        self._wincompose_downloader.start()

    def _on_wincompose_cancel(self):
        """User pressed Cancel while the installer downloaded. Only a temp file
        has been written and nothing has been executed, so this is always safe."""
        if self._wincompose_cancel is not None:
            self._wincompose_cancel[0] = True
        if self._wincompose_progress is not None:
            self._wincompose_progress.setLabelText(_("Cancelling…"))

    def _on_wincompose_download_progress(self, percent: int, message: str):
        if self._wincompose_progress is None:
            return
        # Don't overwrite "Cancelling…" with late progress from the download thread.
        if self._wincompose_cancel is not None and self._wincompose_cancel[0]:
            return
        self._wincompose_progress.setLabelText(translate_message(message))
        self._wincompose_progress.setValue(percent)

    def _on_wincompose_download_done(self, ok: bool, error: str, path: str):
        cancelled = bool(self._wincompose_cancel and self._wincompose_cancel[0])
        self._wincompose_cancel = None
        if self._wincompose_progress is not None:
            self._wincompose_progress.close()
            self._wincompose_progress = None
        if self.wincompose_action is not None:
            self.wincompose_action.setEnabled(True)

        if error == wincompose_install.NO_INSTALLER:
            # No release published yet (or the lookup failed) — point the user at
            # the releases page rather than reporting a failure.
            self.log.info("No WinCompose installer asset found — opening the releases page.")
            _msgbox(QMessageBox.Information, _("Install WinCompose"),
                    _("No ready-made installer was found for download.\n\n"
                      "The releases page will open in your browser — download and run "
                      "the setup from there."))
            wincompose_install.open_releases_page()
            return

        if cancelled or not ok:
            if not cancelled:
                _msgbox(QMessageBox.Warning, _("Install WinCompose"),
                        _f("The download failed:\n\n{error}", error=translate_message(error)))
            return

        started, err = wincompose_install.launch_installer(path)
        if not started:
            _msgbox(QMessageBox.Warning, _("Install WinCompose"),
                    _f("The installer could not be started:\n\n{error}\n\nIt was saved to:\n{path}",
                       error=err, path=path))
            return
        # The installer runs detached (UAC). The next menu open re-probes
        # (_refresh_wincompose_action).
        self.show_balloon(
            "PolyKybd",  # i18n: skip
            _("The WinCompose installer has started. Once it finishes and WinCompose "
              "is running, PolyKybd will switch to it automatically."), 8000)

    def quit_app_and_daemon(self):
        """Client mode: ask the daemon to exit too, then quit this GUI. Must run
        BEFORE quit_app closes the client sockets the request travels over."""
        self.log.info("Quit requested including the background daemon.")
        self._stop_daemon_then(self.quit_app)

    #: Seconds a click waits for the daemon's shutdown reply. A healthy daemon
    #: answers in ms; 5 s matches `MenuFetcher.wait_idle`.
    DAEMON_SHUTDOWN_WAIT_S = 5.0

    def _stop_daemon_then(self, then):
        """Client mode: ask the core daemon to exit, then call `then()` on the GUI thread.

        The RPC has no timeout, so it runs off the GUI thread. `then` runs on the
        reply or after DAEMON_SHUTDOWN_WAIT_S, whichever is first; quit_app must not
        close the sockets earlier. A second click while waiting does nothing."""
        if self._daemon_stop_pending:
            return
        self._daemon_stop_pending = True
        state = {"done": False}
        timer = QTimer(self)
        timer.setSingleShot(True)

        def finish(result):
            if state["done"]:
                return              # the reply came after the wait ended
            state["done"] = True
            timer.stop()
            if isinstance(result, Exception):
                self.log.warning("Could not ask the core daemon to shut down: %s", result)
            elif isinstance(result, dict) and result.get("error"):
                self.log.warning("Daemon shutdown request returned: %s", result["error"])
            then()

        def timed_out():
            self.log.warning("The core daemon did not answer the shutdown request within "
                             "%.0f s; continuing without it.", self.DAEMON_SHUTDOWN_WAIT_S)
            finish(None)
        timer.timeout.connect(timed_out)
        timer.start(int(self.DAEMON_SHUTDOWN_WAIT_S * 1000))
        # Own thread (fetch, not call): `call` serializes clicks, so a slow earlier
        # click would delay the request until the sockets were closed.
        self._menu_fetch.fetch("daemon_stop", self.core.request_host_shutdown, finish)

    def quit_app(self):
        self.icon_manager.set_disconnected()
        self.is_closing = True
        # Best effort, never block.
        if getattr(self, "control_server", None) is not None:
            self.control_server.stop()
        if getattr(self, "_client_problem_handler", None) is not None:
            logging.getLogger().removeHandler(self._client_problem_handler)
        self.core.shutdown()
        self.quit()

    def save_keeb_mru(self):
        """Best-effort MRU persist — delegated to the core (worker job)."""
        self._menu_fetch.call(self.core.save_mru)

    # noinspection PyPep8Naming
    def closeEvent(self, _):
        self.cmdMenu.disable_overlays()

    def send_overlay_data(self, data):
        # Device I/O runs on the core's worker (coalesced). The tray icon is
        # driven by the core's "overlay_activity"/"overlay" events, not set here.
        self.core.send_overlay_data(data)

    def active_window_reporter(self):
        # The active-window poll (pywinctl) must stay on the Qt main thread (macOS).
        #
        # ⚠️ The guard is required: an exception in a Qt slot reaches PyQt5's
        # `qFatal()` and ABORTS the process (`util/crash_log`), and the re-arm below
        # would be skipped. The headless `PolyCore._tick_loop` has the same guard. On
        # macOS `MacOSWindow.title`/`getHandle()` parse `osascript` output, and a
        # truncated reply raises through this slot.
        try:
            self.core.tick_window_tracking(UPDATE_CYCLE_MSEC,
                                           NEW_WINDOW_ACCEPT_TIME_MSEC)
        except Exception:  # noqa: BLE001 - one bad poll must not end polling
            self.log.exception("Window-tracking tick failed")
        if not self.is_closing:
            QTimer.singleShot(UPDATE_CYCLE_MSEC, self.active_window_reporter)

    def _on_job_done(self, name, result):
        """Main-thread slot for the bridge's job_done signal."""
        if name == "reconnect":
            # Client mode renders from status_changed (RemoteCore has no apply_reconnect).
            if not self.client_mode:
                self._apply_reconnect_result(result)
        elif name == "input_language_probe":
            self._apply_input_language_probe(result)
        elif name == "status_changed":
            if self.client_mode:
                self._render_remote_status(result)
        elif name == "regional_mask":
            self._regional_mask_seen = int((result or {}).get("mask") or 0)
            self._refresh_lang_icons()
        elif name in ("fw_flash_progress", "fw_apply_progress"):
            self._on_flash_progress(name, result)
        elif name in ("fw_flash_done", "fw_apply_done"):
            self._on_flash_done(name, result)
        elif name == "fontpack_flash_progress":
            self._on_fontpack_progress(result)
        elif name == "fontpack_flash_done":
            self._on_fontpack_done(result)
        elif name == "fontpack_stale":
            self._on_fontpack_stale(result)
        elif name == "wincompose_download_progress":
            self._on_wincompose_download_progress(*result)
        elif name == "wincompose_download_done":
            self._on_wincompose_download_done(*result)
        elif name == "udev_install_done":
            self._on_udev_install_done(*result)
        elif name == "host_shutdown":
            # A control client (polyctl shutdown) asked the app to quit; the
            # request arrived on a server thread and was hopped here.
            self.quit_app()
        elif name == "crash_detected":
            self._on_crash_detected(result)
        elif name in ("boot_loop_progress", "boot_loop_done"):
            if self.boot_loop_dialog is not None:
                if name == "boot_loop_progress":
                    self.boot_loop_dialog.feed_progress(result)
                else:
                    self.boot_loop_dialog.feed_done(result)
        elif name == "tutorial":
            self._on_tutorial_event(result)
        elif name == "problem_detected":
            self._on_problem_detected(result)
        elif name == "agent_open_request":
            self._on_agent_open_request(result)
        elif name == "console":
            kb_serial, kb_log = result
            if kb_serial:
                self.log.info("Received serial communication: %s", kb_serial)
            if kb_log:
                self.keeb_log.info(kb_log)
        elif name == "overlay_activity":
            # Core signalled a send was queued — show the thinking icon.
            if isinstance(result, dict) and result.get("state") == "thinking":
                self.icon_manager.set_thinking()
        elif name == "overlay":
            # A coalesced (superseded) overlay send leaves the icon thinking;
            # the superseding send's on_done settles it.
            self.icon_manager.set_idle()
        elif name == "overlay_warning":
            self.icon_manager.set_warning(result, 5000)
        elif name == "change_keeb_language":
            if not isinstance(result, BaseException):
                self._on_change_keeb_language_done(result)
        elif name == "cmd_result":
            self.report_device_result(*result)
        # Updater threads fire callbacks on their own thread; they emit through the
        # bridge so these handlers run on the main thread.
        elif name == "update_available":
            self._on_update_available(result)
        elif name == "fw_up_available":
            self._on_fw_up_available(result)
        elif name == "update_host_no_update":
            if self._update_host_no_update is not None:
                self._update_host_no_update()
        elif name == "update_fw_no_update":
            if self._update_fw_no_update is not None:
                self._update_fw_no_update(result)
        elif name == "update_check_error":
            if self._update_check_error is not None:
                self._update_check_error(result)
        elif name == "update_check_finished":
            self._on_update_check_finished()
        elif name == "update_progress":
            # Local UpdateInstaller emits a (pct, msg) tuple; the daemon's core
            # event (client mode) carries a {"pct","msg"} dict — accept both.
            if isinstance(result, dict):
                self._on_update_progress(result.get("pct", -1), result.get("msg", ""))
            else:
                self._on_update_progress(*result)
        elif name == "update_newer":
            self._update_ui.set_version(result.version)
        elif name == "update_finished_ok":
            self._on_update_done()
        elif name == "update_relay_needed":
            path = result.get("relay_path") if isinstance(result, dict) else result
            self._on_relay_needed(path)
        elif name == "update_failed":
            msg = result.get("msg") if isinstance(result, dict) else result
            self._on_update_failed(msg)
        elif name == "fw_download_progress":
            self._on_fw_download_progress(*result)
        elif name == "fw_download_newer":
            self._on_fw_download_newer(result)
        elif name == "fw_download_done":
            self._on_fw_download_done(*result)
