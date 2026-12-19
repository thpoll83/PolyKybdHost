import logging
import os
import sys
import tempfile
import time

import yaml
from platformdirs import user_config_dir

from polyhost.services.game_assets.readers import reader_defaults
from polyhost.util import filelock

APP_NAME = "PolyHost"
CONFIG_FILENAME = "settings.yaml"

#: How long a save waits for the settings lock before writing anyway. Only ever
#: contended for the length of one read + replace, so a wait this long means the
#: holder is wedged rather than slow.
SAVE_LOCK_TIMEOUT_S = 2.0

#: How often, and how far apart, a save retries the final ``os.replace`` on
#: Windows. ⚠️ Windows refuses to replace a file that ANY process has open
#: without delete sharing, and Python's ``open()`` never grants it -- so the
#: daemon's unlocked ``read_setting()`` calls, a virus scanner or the search
#: indexer opening the fresh file is enough to fail it with ``WinError 5``.
#: That killed the tray at startup twice in a row (field, 2026-09-25). Those
#: holders let go within milliseconds, so ~1 s of retries covers them.
REPLACE_ATTEMPTS = 10
REPLACE_RETRY_S = 0.1


def _replace(src, dst, platform=None, sleep=time.sleep):
    """``os.replace``, retried on Windows while another process holds ``dst``.

    Only ``PermissionError`` on Windows is retried: there it means "open
    elsewhere right now", which passes. Everywhere else it means the
    permissions really are wrong, so retrying would only delay the error."""
    if platform is None:
        platform = sys.platform
    attempts = REPLACE_ATTEMPTS if platform == "win32" else 1
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            sleep(REPLACE_RETRY_S)

# Telemetry ingest URL — the collector in telemetry-collector/ (Cloudflare Worker
# + D1), verified end to end 2026-08-07. An empty string disables sending entirely,
# which is the escape hatch if the collector ever has to be taken down: blank this
# in a release and clients stop as they update.
#
# ⚠️ This string is effectively PERMANENT once a release ships with it — clients in
# the field cannot be told about a new address, and they keep posting here for as
# long as they run. Two consequences to keep in mind before changing it:
#   * the hostname must stay ours. Never point it at a domain we have not
#     registered, or whoever registers it starts receiving the pings;
#   * `*.workers.dev` is blanket-blocked on some corporate/filtered networks, so a
#     share of installs will silently never reach us. That is a known, accepted
#     under-count — not evidence of fewer users. Moving to a Custom Domain
#     (telemetry.polykybd.org) fixes it for clients released after the move, and
#     leaves older ones on this address, so the Worker must keep answering here.
# Per-install override: `polyctl settings set telemetry_endpoint https://…/v1/ping`.
TELEMETRY_ENDPOINT = "https://polyhost-telemetry.polykybd.workers.dev/v1/ping"


def settings_path():
    """Path of the persisted settings file (no side effects)."""
    return os.path.join(user_config_dir(APP_NAME), CONFIG_FILENAME)


def read_setting(name, default=None):
    """Read ONE persisted setting straight from the YAML file.

    Deliberately does not construct :class:`PolySettings` — that creates the
    config dir, merges + re-saves the defaults and logs the whole settings dump,
    which is far too much for a single early-startup lookup (main_app needs
    ``developer_mode`` before it knows which launch path it is even taking).

    ⚠️ A key the file does not hold answers the SHIPPED default
    (`DEFAULT_SETTINGS`), and the caller's ``default`` only for a key that table
    does not know. The file holds only what someone chose (see PolySettings),
    so an absent key is the normal case, and a caller's own fallback that
    disagreed with the table would silently override a changed default.
    """
    fallback = DEFAULT_SETTINGS.get(name, default)
    try:
        with open(settings_path(), encoding='utf-8') as f:
            data = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        return fallback
    if not isinstance(data, dict):
        return fallback
    return data.get(name, fallback)




# ⚠️ Module level so a caller can read a shipped default WITHOUT constructing
# PolySettings, which creates the config dir, merges and re-saves the file and
# logs the whole settings dump. Tests are the caller that matters: a fixture
# that answers False to every `get` silently stands down every feature whose
# default is True, and the failure reads as the feature being broken rather
# than as the stub being wrong (measured: 25 core tests, all reporting 'nothing
# was submitted', when `generic_overlays_enabled` landed).
#
# ⚠️ Hand out COPIES, never this dict -- `restore_defaults` assigns it straight
# to `collection`, so a shared reference would let an ordinary settings write
# mutate the defaults for the life of the process.
#
# ⚠️ It is evaluated at IMPORT, where it used to be evaluated inside __init__, so
# every name a value references (`TELEMETRY_ENDPOINT`) must already be defined
# ABOVE it. That holds today and the failure is a loud import-time NameError
# rather than a wrong default, but it is a constraint the old position did not
# have -- a value referencing something defined further down the module worked
# there and cannot work here.
DEFAULT_SETTINGS = {
        "unicode_send_composition_mode": True,
        "brightness_set_daylight_dependent": True,
        "brightness_allow_online_irradiance_request": True,
        "brightness_allow_online_location_lookup": True,
        # Maps solar irradiance (W/m^2) to keycap brightness via
        # perceived = ln(1+irr)*prescaler, clamped to [min, max] then
        # scaled to the device's 2..50 range. irradiance_min=1.8 floors to
        # the dimmest value below ~10 W/m^2 (true twilight/night).
        # irradiance_max=5.2 = ln(1+1000)*0.75, so a clear-sky noon
        # (~1000 W/m^2) reaches full brightness — the old 6.5 needed an
        # unreachable ~5800 W/m^2, capping sunny-day brightness at ~36/50.
        "irradiance_min": 1.8,
        "irradiance_max": 5.2,
        "irradiance_prescaler": 0.75,
        # Perceptual gamma applied to the daylight brightness before it is
        # scaled to the keyboard's 2..50 range (see PolyCore._brightness_
        # periodic). The keycap OLEDs run near the bottom of their contrast
        # range where perceived brightness ~ luminance^(1/3). This is a
        # by-eye tuning knob: gamma>1 evens out the perceived ramp but DIMS
        # the mid-range (e.g. midday can drop noticeably); gamma<1 brightens
        # it. Default 1.0 = the plain linear mapping (no dimming) — raise it
        # toward ~2.2 if the ramp feels too steep at low light, lower it if
        # daytime ends up too dim. Endpoints (0->2, 1->50) are unaffected.
        "brightness_gamma": 1.0,
        # Generic overlays: for an application with no hand-made template,
        # draw its own icon on ESC and an icon per keyboard shortcut read
        # from its accessibility tree.
        #
        # ⚠️ FIVE switches, and they are a ladder rather than a set -- each
        # answers a narrower question than the one above it, so turning an
        # outer one off makes the inner ones moot rather than wrong:
        #
        #   generic_overlays_enabled          draw anything generic at all
        #   generic_overlays_fill_gaps        ...also the ESC mark on an app a
        #                                     template covers
        #   generic_overlays_fill_shortcuts   ...and its shortcut icons too
        #   shortcut_icons_enabled            read another process at all
        #   shortcut_icon_auto_fetch          fetch the icon catalog over the net
        #
        # The middle two are the ones with a real trade behind them.
        # `generic_overlays_fill_gaps` decides what happens on an app that
        # HAS a template: on, a key the template leaves blank gets a generic
        # icon and the template still wins every key it draws (the precedence
        # is per cell, in `send_overlays_mru`); off, a templated app is
        # exactly what its author drew and nothing else. Neither is
        # obviously right -- a blank key on a curated template may be a
        # decision rather than a gap -- so this ships on and is meant to be
        # judged on hardware. `shortcut_icons_enabled` is the question on a
        # locked-down machine, since it alone governs reading another
        # process; the network switch leaves the harvest running and serves
        # whatever is already cached.
        "generic_overlays_enabled": True,
        "generic_overlays_fill_gaps": True,
        # ON again since 2026-10-16 (maintainer's call, after a hardware
        # trial). It was off for a day because a read of one long Chrome tab
        # froze the host for over two minutes. With the read in the helper
        # process, 1 h of field logs showed every read at 0.03-0.44 s and no
        # stalled tick, and the reads added 7 icons on VS Code and 4 on the
        # Claude Code tab over their templates (docs/generic-icons-plan.md).
        "generic_overlays_fill_shortcuts": True,
        "shortcut_icons_enabled": True,
        "shortcut_icon_auto_fetch": True,
        # AI agents on the number row (docs/agent-registry-plan.md, firmware
        # protocol v31+). Off by default. No pool slots are reserved: the 12 agent
        # cards borrow slots the program in front is not showing.
        "agents_enabled": False,
        # Also find agents from terminal window titles (not on macOS).
        "agents_title_scan": True,
        # Download a font the first time an agent title needs one that is not
        # bundled (Chinese, Hindi, Thai, Armenian, Hebrew, Arabic), into the font
        # cache (services/agents/card.py, FALLBACK_FONTS). Only while
        # agents_enabled is on. Off: nothing is downloaded; fonts downloaded before
        # are still used, and a title in a script without a font shows boxes.
        "agents_download_fonts": True,
        # The shortcut the '-' key sends in AI mode to start dictation, in pynput's
        # syntax ("<cmd>+h"). Empty: Win+H on Windows, nothing elsewhere.
        "agents_dictation_shortcut": "",
        # Agents on a forwarder's machine (a second computer): their hooks report
        # over the network window-report endpoint, and a key press is relayed back
        # in its replies. Off by default, and only with agents_enabled on too;
        # see the security audit, HOST-6.
        "agents_remote_enabled": False,
        # On a forwarder's computer: a key press on one of this computer's agents
        # also brings the agent's own window forward here. Off: the keyboard's
        # computer brings forward only its viewer window showing this computer
        # (NoMachine, Remote Desktop, VNC). See the security audit, HOST-6.
        "agents_raise_here": False,
        # On a forwarder's computer: with no --host-file address to use, find the
        # keyboard computer's address from the NoMachine (port 4000) or Remote Desktop
        # (port 3389) connection to this computer (services/session_peer.py). Same as
        # starting the forwarder with --detect-host.
        "forwarder_detect_host": False,
        # A plain launch (no --host, --host-file, --detect-host, --headless or
        # --connect) starts as a forwarder: it reports this computer's windows to the
        # keyboard computer, found from the NoMachine or Remote Desktop connection.
        # The tray's "Switch to Forwarder" / "Switch to Keyboard mode" write it and
        # restart; `--no-forwarder` ignores it for one run (services/start_mode.py).
        "start_as_forwarder": False,
        # On a forwarder's computer: this computer's agents report no title, no
        # folder and no path-based session id to the keyboard's computer, so the keys
        # show the vendor's name ("Claude Code 1", "Claude Code 2"). The computer's
        # name still goes with the report: the keyboard's computer finds the viewer
        # window by it. The cloud sessions' own switch is POLYKYBD_CLOUD_ANONYMOUS.
        "agents_anonymize": False,
        # A working agent with no event for this many minutes shows as stale; an
        # idle or stale one is removed after agents_forget_minutes. 0 turns it off.
        "agents_stale_minutes": 30,
        "agents_forget_minutes": 240,
        # Linux only: before the first harvest, switch the session's
        # accessibility flag (org.a11y.Status.IsEnabled) on, because a Qt app
        # joins the AT-SPI bus only while it is set and Plasma leaves it off
        # (shortcut_source/atspi.py). Lasts until logout. Off = harvest only
        # what is already on the bus.
        "shortcut_enable_accessibility": True,
        "max_hid_message_before_delay": 15,
        "delay_time_after_max_hid_messages": 0.3,
        "hid_reconnect_retries": 5,
        # Developer mode: reveals the tray's Developer submenu and the
        # `dev_`-prefixed settings below, and allows key injection. Formerly
        # implied by `--debug`; it is a persisted setting because under
        # daemon-by-default the tray GUI is launched by autostart with no
        # flags, so there was no way to reach the developer tools without
        # starting the app by hand. `--dev N` overrides it for one run (in
        # both directions — `--dev 0` forces it off).
        # Tray/dialog theme: "auto" follows the desktop's own light/dark
        # setting (see services/os_theme), "light"/"dark" pin it. Before this
        # the apps were dark unconditionally, so a light Windows desktop got a
        # dark tray menu against light windows. A desktop that does not answer
        # falls back to dark, which is what the app has always looked like.
        "ui_theme": "auto",
        # User-interface language of the tray app and the forwarder: "auto"
        # follows the OS UI language, a code from polyhost.i18n.LANGUAGES
        # pins it. Read once at startup (main_app), so a change applies when
        # the tray restarts; the settings dialog offers that restart.
        "ui_language": "auto",
        "developer_mode": False,
        "log_detail": "normal",
        "dev_mock_enabled": False,
        # Developer > Keycap tuner (services/keycap_tuner.py): the qmk_firmware
        # checkout the local tuner is built from (empty: a qmk_firmware folder
        # beside this checkout, else asked once), and the link of a remote tuner
        # (empty: asked once). Both are per developer, so nothing is filled in.
        "dev_tuner_qmk_path": "",
        "dev_tuner_remote_url": "",
        # Run with NO keyboard: the mock (device/poly_kybd_mock.py over the
        # firmware emulator in device/mock_firmware.py) becomes the primary
        # device, so the tray, polyctl, the editors and the font-pack and
        # firmware-update flows all work without hardware. dev_mock_protocol
        # picks the firmware generation it emulates (0 = the newest this host
        # knows), which is how to see what an older keyboard gets: the gated
        # menus grey out and the wire carries that protocol's encodings.
        "dev_mock_primary": False,
        "dev_mock_protocol": 0,
        "dev_run_window_detection_if_not_connected_to_poly_kybd": False,
        "dev_win_native_set_language": False,
        # Legacy cross-machine window relay (remote_window.receive_from_forwarder,
        # plaintext TCP port 50162). It is UNAUTHENTICATED and binds all
        # interfaces, so it is OFF by default and superseded by the authenticated
        # window.report path (`window_report_network_enabled` + a forwarder run
        # with --report-rpc). Enable this only if you rely on the old plaintext
        # forwarder and understand the exposure. `dev_`-prefixed, so it is hidden
        # in the settings dialog unless developer mode is on.
        "dev_legacy_plaintext_relay": False,
        # Use raw HID only, as if the keyboard had no fast link: the bulk pipe
        # is not probed and the firmware update's chunks go over HID. For
        # testing the HID path and the fallback by hand. Takes effect on the
        # next probe (about a second), no reconnect needed.
        "dev_force_hid_link": False,
        # Daemon-by-default (headless-core H4b): when True, a plain GUI
        # launch runs the operational core in a separate headless daemon and
        # attaches this GUI to it as a client (spawning the daemon if none is
        # running), so the core survives GUI restarts. When False, the GUI
        # owns the device in-process exactly as before. Default True (H4b-2);
        # spawn/connect failure falls back to in-process, and a per-launch
        # --no-daemon (or this setting) opts out — e.g. for development, where
        # in-process keeps your code edits in the same process as the GUI.
        "daemon_mode": True,
        # Window-report network endpoint (headless-core H4d): when True the
        # daemon/host opens a separate, auth-gated AF_INET listener that
        # serves ONLY `window.report` (port WINDOW_REPORT_PORT), so a remote
        # forwarder can push the active window over an authenticated control
        # connection instead of the legacy unauthenticated plaintext TCP
        # relay. Default False — it opens a network port; opt in only when
        # using a forwarder with `--report-rpc`. The device-control surface
        # is never exposed (separate registry + separate authkey).
        "window_report_network_enabled": False,
        # The MCP server for AI assistants (`polyctl mcp`, docs/mcp-server-plan.md):
        # while False the control server refuses every request on a connection
        # that named itself an MCP client. Off by default, because text an
        # assistant reads elsewhere can make it call a tool (SECURITY_AUDIT HOST-9).
        "mcp_enabled": False,
        # Font pack auto-flash: when True, on a fresh keyboard connect the
        # host compares the keyboard's loaded "PlyF" font pack content_version
        # against the pack bundled with this host release and, if the keyboard
        # is older / has no pack, flashes it automatically (once per process;
        # never downgrades, so it's self-terminating — see PolyCore). Set
        # False to manage the pack only manually (polyctl fontpack flash).
        "fontpack_auto_flash": True,
        # Emoji search dictionary flashed to font-pack slot 9 (services/emojidict.py):
        # the id of one of the shipped polyhost/res/emojidict dictionaries, e.g. "de",
        # "zh-HK@cangjie". Changing it flashes the new one (note_settings_changed).
        "emoji_search_dict": "en",
        "emoji_search_dict_file": "",
        # Game art from installed games (polyhost/services/game_assets): when a
        # game's own files are on this machine, overlays for it are redrawn
        # from them into the cache directory, in place of the shipped
        # open-licence art. The files are only read; nothing leaves the
        # machine except the overlay sent to the keyboard. Off = always the
        # shipped overlays.
        "game_assets_enabled": True,
        # Each reader adds its own settings after this dict (game_assets/<reader>/__init__.py).
        # Optional explicit path to the font pack .plyf to flash. Empty =
        # use the pack shipped in polyhost/res/fontpack/ (if any).
        "fontpack_path": "",
        # Browser website detection: when True, for a focused browser the
        # host resolves the active tab's URL so overlays can key off the
        # website (a `url` / `urls-contains` mapping entry) instead of the
        # unreliable window title. Two sources feed it — the browser
        # extension (browser-extension/) via the loopback receiver below,
        # and, on macOS, an AppleScript fallback (no install). Off → matching
        # is app-name + title only, exactly as before.
        "browser_url_detection": True,
        # Run the loopback HTTP receiver the browser extension POSTs reports
        # to. Bound to 127.0.0.1 ONLY (unreachable off-machine) and reaches
        # no device control, so it defaults on. Clear it to rely solely on
        # the macOS AppleScript fallback (or to disable the port entirely).
        "browser_report_local_enabled": True,
        # Loopback port for the browser-report receiver. Must match the
        # extension's configured port (its options page).
        "browser_report_port": 50164,
        # Optional shared token: when non-empty a report must present the same
        # token (set it in the extension options too). Defence-in-depth
        # against other local processes; empty = accept any loopback report.
        "browser_report_token": "",
        # Anonymous usage census (polyhost/services/telemetry.py): one small
        # JSON POST per install per day carrying the host + firmware version,
        # OS, and a few event counters — never window titles, app names or
        # location. ON by default, with the first-run notice in the tray GUI
        # and this switch to turn it off; see docs/telemetry.md for the exact
        # payload. `polyctl telemetry preview` prints what would be sent.
        "telemetry_enabled": True,
        # Where the ping goes. Kept a setting so a self-hoster can repoint it
        # (or blank it, which disables sending as surely as the flag above).
        "telemetry_endpoint": TELEMETRY_ENDPOINT,
        # Random per-install id (uuid4, generated on first ping, no machine
        # fingerprint) so a ping can be counted once per day. Delete it to
        # become a new install; it is stored here rather than hidden in a
        # cache file precisely so it is visible and erasable.
        "telemetry_install_id": "",
        # Problem scan (polyhost/services/problem_scan.py): watch the keyboard's
        # console and this app's own log for errors, and offer the guided
        # Report a Problem the first time one appears in a session. Nothing is
        # sent by itself. The two switches pick the sources; the level picks
        # what counts ("errors", or "errors_and_warnings" for both).
        "problem_scan_keyboard_console": True,
        "problem_scan_host_logs": True,
        "problem_scan_level": "errors",
}
# The settings of each game-asset reader this host has: its folder and its
# options (the C&C faction). Adding a reader adds its settings.
DEFAULT_SETTINGS.update(reader_defaults())


#: Marks a settings file that holds only CHOSEN values (format 2). A file
#: without it is the old format, which wrote every default out on every save.
SETTINGS_FORMAT_KEY = "settings_format"


def _printable(text):
    """`text` with control characters escaped, so a caller-supplied writer name
    (the control socket's ``source``) cannot add lines to the log."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(text))


def _is_private_setting(key):
    """A key whose value must not reach a log line: tokens and the install id."""
    return "token" in key or key == "telemetry_install_id"

SETTINGS_FORMAT = 2


class PolySettings:
    """Stores program specific settings.

    ⚠️ **The file holds only the values someone CHOSE; everything else is the
    shipped default, read from `DEFAULT_SETTINGS` at every start.** So changing
    a default reaches every user who never set that key, on their next start.
    The old format wrote every default into the file on every save, which
    pinned it there: a default changed in code reached fresh installs only
    (2026-10-15, `generic_overlays_fill_gaps`).

    "Chosen" means changed by this process (`save()`'s per-key diff against
    what it loaded) or already in the file. Choosing the value that is the
    default today still counts: it stays pinned if the default moves.

    An old-format file is migrated once, on the first load or save that sees
    it: a stored value EQUAL to today's default is dropped, so it follows the
    default from then on; a value that differs is kept as a choice. Nothing
    reads as changed for that start, since every dropped value was the default
    anyway. A host that predates this still reads the new file: its own
    `_normalize` fills in the defaults.
    """
    def __init__(self):
        self.collection = None
        self.log = logging.getLogger('PolyHost')
        self.APP_NAME = APP_NAME
        self.CONFIG_FILENAME = CONFIG_FILENAME

        # Get the user-specific config directory
        directory = user_config_dir(self.APP_NAME)
        self.path = os.path.join(directory, self.CONFIG_FILENAME)

        # Ensure config directory exists
        os.makedirs(directory, exist_ok=True)

        # Default settings
        self.defaults = dict(DEFAULT_SETTINGS)
        self._legacy_key_renames = {
            "debug_window_detection_if_not_connected_to_poly_kybd": "dev_run_window_detection_if_not_connected_to_poly_kybd",
        }

        # What we last saw on disk. `save()` diffs against it to work out which
        # keys THIS process actually changed, so a concurrent writer's keys are
        # merged rather than overwritten — see save().
        self._baseline = {}
        # The keys the file holds: the CHOSEN ones (class docstring).
        self._chosen = set()
        # Set by restore_defaults(): the next save drops every chosen key.
        self._reset_pending = False

        # Set by load() when the file is there but cannot be parsed. The
        # constructor saves immediately afterwards, so without this the very
        # first startup after a corrupted write would replace the user's file
        # with defaults and destroy any chance of hand-recovery.
        self._load_failed = False

        # Load settings
        if os.path.exists(self.path):
            self.load()
            if self._load_failed:
                self._preserve_unreadable()
        else:
            # A copy: aliasing `defaults` would make every later write to
            # `collection` mutate the defaults table this process compares
            # against, including save()'s merge.
            self.collection = dict(self.defaults)
            # Nothing here is a choice yet: with an empty baseline the save
            # below would count every default as changed and pin them all.
            self._baseline = dict(self.collection)
        self.save()

        self.log.info("\nCurrent settings:\n====================================\n%s", yaml.dump(
            self.collection, default_flow_style=False))

    def get(self, name):
        return self.collection[name]

    def get_all(self):
        return self.collection

    def set_all(self, new_settings, source=None):
        """Replace the settings and persist them. Returns whether they reached disk.

        ``source`` names the writer (``"Settings dialog"``, ``"polyctl"``) in the
        log line each changed key gets (``_log_changes``)."""
        self.collection = new_settings
        return self.save(source=source)

    def load(self):
        # At load there is no prior state to protect, so an unreadable file
        # legitimately means "start from the defaults" — unlike save(), where
        # the same `None` must not be allowed to overwrite what we hold. The
        # caller is told, because the defaults are about to be written over
        # whatever could not be read.
        raw = self._read_file()
        self._load_failed = raw is None
        chosen = self._chosen_values(raw or {})
        self._chosen = set(chosen)
        self.collection = self._normalize(chosen)
        self._baseline = dict(self.collection)

    def _preserve_unreadable(self):
        """Move an unparseable settings file aside instead of overwriting it.

        Starting up on a corrupted `settings.yaml` used to raise out of the
        constructor; it now degrades to the defaults, which is kinder — but the
        constructor saves straight afterwards, so without this the first launch
        after a bad write would replace the file with defaults and leave the
        user nothing to recover from. Renaming costs one file and keeps the
        original byte-for-byte.

        Returns True when the original is safely aside. ⚠️ **The callers have
        opposite obligations on False**: `_save_merged` must NOT go on to
        replace the file (that destroys the only copy), while the constructor
        cannot abort at all -- it has to hand back a usable PolySettings -- so
        it logs and continues, as it always has."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        kept = None
        try:
            # ⚠️ The kept name must be unique by CONSTRUCTION, not by the
            # timestamp. `strftime` resolves to one second and `os.replace`
            # silently overwrites, so two corruptions inside the same second
            # preserved the first copy and then destroyed it with the second --
            # losing exactly the file this function exists to keep. `mkstemp`
            # reserves the name atomically, which also closes the check-then-act
            # a bare `os.path.exists` test would leave open.
            #
            # The concurrent case was already safe and stays that way: the
            # second process's `os.replace` raises FileNotFoundError once the
            # first has moved the file, and lands in the `except` below.
            fd, kept = tempfile.mkstemp(
                prefix=f"{os.path.basename(self.path)}.unreadable-{stamp}.",
                dir=os.path.dirname(self.path) or ".")
            os.close(fd)
            os.replace(self.path, kept)
        except OSError as e:
            if kept is not None:
                try:
                    os.unlink(kept)
                except OSError:
                    # Best effort. The reservation is an empty file and the
                    # error below is the one worth reporting; failing to tidy
                    # it up must not mask that.
                    pass
            # Could not move it; leave it alone rather than risk clobbering.
            # The save that follows will overwrite it, which is the outcome
            # this guards against — so say so loudly.
            self.log.error("Settings file at %s is unreadable and could not be "
                           "preserved (%s).", self.path, e)
            return False
        self.log.warning("Settings file at %s could not be parsed; kept a copy "
                         "at %s and starting from defaults.", self.path, kept)
        return True

    def _read_file(self):
        """Raw settings dict from disk, or ``None`` when it cannot be read.

        See :meth:`_read_file_ex` for the absent-vs-unreadable distinction; this
        wrapper is for the callers that legitimately treat both the same.

        ``{}`` and ``None`` mean different things here and the difference is
        destructive. ``{}`` is "the file is there and holds nothing"; ``None``
        is "we cannot see what is in it". Merging a save against ``{}`` fills
        every key this process did not change with a DEFAULT, so one transient
        read error would silently reset the user's other settings — the exact
        loss this merge exists to prevent, arriving by another door.

        Never raises: the save path calls it on every write, and an unreadable
        file must not take the host down."""
        return self._read_file_ex()[0]

    #: `_read_file_ex` second element: the file parsed into a dict.
    READ_OK = "ok"
    #: There is no settings file. Nothing to merge against and nothing to lose.
    READ_ABSENT = "absent"
    #: A file IS there and we cannot see inside it. Its contents are at risk.
    READ_UNREADABLE = "unreadable"

    def _read_file_ex(self):
        """``(data_or_None, one of READ_OK / READ_ABSENT / READ_UNREADABLE)``.

        ⚠️ **ABSENT and UNREADABLE are different facts and the save path needs
        both.** `_read_file` collapses them into one `None`, which is right for
        the merge -- neither can be merged against -- and wrong for what happens
        to the file afterwards: the save ends in `os.replace`, so writing over
        an absent file costs nothing while writing over an unreadable one
        destroys the only copy of whatever was in it. Startup already draws this
        distinction (`_preserve_unreadable`); the save path could not, so the
        same corrupt file was kept on one path and shredded on the other.

        Never raises, for the reason `_read_file` gives."""
        try:
            with open(self.path, encoding='utf-8') as f:
                data = yaml.safe_load(f) or {}
        except FileNotFoundError:
            return None, self.READ_ABSENT
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            # ⚠️ `UnicodeDecodeError` is a **ValueError**, not an OSError, so
            # it was caught by neither arm and escaped this function entirely
            # -- taking the CONSTRUCTOR down on a corrupt file (the #246 defect
            # through a door that fix did not close) and raising out of
            # `save()`. Pre-existing rather than new, and listed explicitly
            # rather than as `ValueError`, which would also swallow bugs.
            #
            # It is not an exotic case: a write truncated mid multi-byte
            # character produces exactly this, and a file that cannot be
            # decoded is the definition of unreadable.
            return None, self.READ_UNREADABLE
        if not isinstance(data, dict):
            # Valid YAML of the wrong shape -- a list, a bare string. There ARE
            # bytes here that we cannot use, so it is the unreadable case.
            return None, self.READ_UNREADABLE
        return data, self.READ_OK

    def _chosen_values(self, raw):
        """The chosen {key: value} a raw file dict holds, in either format.

        Format 2 holds only chosen values. An old file holds every key, so
        the ones equal to today's default are not counted as chosen (the
        one-time migration, class docstring). Legacy renames are applied and
        unknown keys dropped either way.
        """
        raw = dict(raw)
        fmt = raw.pop(SETTINGS_FORMAT_KEY, None)
        for old_key, new_key in self._legacy_key_renames.items():
            if old_key in raw and new_key not in raw:
                raw[new_key] = raw.pop(old_key)
        known = {k: v for k, v in raw.items() if k in self.defaults}
        if fmt == SETTINGS_FORMAT:
            return known
        chosen = {k: v for k, v in known.items() if v != self.defaults[k]}
        if len(chosen) != len(known):
            self.log.info("Settings: %d stored value(s) equal to the shipped "
                          "default now follow it; %d chosen value(s) kept "
                          "(one-time migration of %s).",
                          len(known) - len(chosen), len(chosen), self.path)
        return chosen

    def _normalize(self, data):
        """Apply the legacy key renames, fill in defaults, drop unknown keys."""
        data = dict(data)
        for old_key, new_key in self._legacy_key_renames.items():
            if old_key in data and new_key not in data:
                data[new_key] = data.pop(old_key)
        for key, value in self.defaults.items():
            data.setdefault(key, value)
        return {k: v for k, v in data.items() if k in self.defaults}

    def _log_changes(self, mine, source):
        """One INFO line per key this save changes: old value, new value, writer.

        A setting that changed with nobody remembering it (Auto Flash off on two
        computers, 2026-11-08) left no trace, because the file holds no dates.
        Secret or identifying values are not written to the log."""
        for key in sorted(mine):
            if key not in self.defaults:
                continue
            old = self._baseline.get(key, self.defaults[key])
            new = mine[key]
            if _is_private_setting(key):
                old = new = "<redacted>"
            self.log.info("Settings: %s changed from %r to %r (by %s).",
                          key, old, new, _printable(source or "this process"))

    def restore_defaults(self):
        # A COPY: `self.defaults` is seeded from the module constant, so
        # aliasing it here would let the next ordinary settings write mutate the
        # shipped defaults for the life of the process.
        self.collection = dict(self.defaults)
        # The baseline moves to the defaults too, so `mine` in `_save_merged`
        # is what changed SINCE the reset. A reset whose save fails stays
        # pending, and a setting changed before the retry must ride along
        # with it rather than be wiped (CodeRabbit, #393).
        self._baseline = dict(self.defaults)
        self._reset_pending = True
        self.save()

    def save(self, source=None):
        """Persist this process's changes without discarding anyone else's.

        Two processes hold settings at once under daemon-by-default — the
        daemon and the tray client — and a whole-file rewrite from a stale
        in-memory copy silently reverts whatever the other one wrote in the
        meantime. In the field that cost the telemetry install id: the GUI
        generated and saved it at 11:44:47, the daemon still held the empty
        value it had loaded at 11:44:45, and the daemon's next save at 11:53:16
        wiped it — so the following run generated a fresh id and the machine
        counted as two installs (2026-09-19).

        So the merge is per KEY, not per file: re-read the file, keep its value
        for every key this process did not itself change, and impose only our
        own changes on top. `collection` is then updated to the merged result,
        which is also how this process picks up the other one's edits.

        The write itself goes through a temp file + ``os.replace`` so a reader
        (or a crash) can never see a half-written settings file — the plain
        truncating write left that window open on every save."""
        # The read -> merge -> replace below is itself a read-modify-write, so
        # it runs under a cross-process lock: without one, two hosts saving at
        # the same moment both read the same base and the second `os.replace`
        # discards the first's update — the lost-update bug again, in a
        # narrower window. Measured: six concurrent writers of six different
        # keys lose 3-4 of them per run unlocked, and none locked. Best effort
        # by design: a save that cannot take the lock still happens, because
        # losing the write outright is worse than the rare interleaving.
        with filelock.exclusive(f"{self.path}.lock", timeout=SAVE_LOCK_TIMEOUT_S) as locked:
            if not locked:
                self.log.debug("Settings lock busy; saving unsynchronised.")
            try:
                return self._save_merged(source)
            except OSError as e:
                # ⚠️ Never let a save that did not land take the process with
                # it. The constructor saves on every start, so a raise here
                # killed the tray before it had a window (WinError 5, field,
                # 2026-09-25), and a raise from a settings dialog slot is a Qt
                # abort. The values stay in `collection`, and `_baseline` is
                # untouched, so the next save still sees them as this process's
                # changes and writes them.
                self.log.error("Could not save settings to %s (%s: %s). The "
                               "change is kept in memory and will be saved "
                               "with the next change.",
                               self.path, type(e).__name__, e)
                # ⚠️ Reported, not raised: a caller that tells the user a
                # setting was saved must be able to say it was not. The value
                # is live in THIS process only; `read_setting()` readers (the
                # shortcut harvest's privacy switch among them) still see the
                # file (CodeRabbit, #278).
                return False

    def _save_merged(self, source=None):
        """Merge against the file and replace it. Call under the settings lock."""
        mine = {k: v for k, v in self.collection.items()
                if k not in self._baseline or self._baseline[k] != v}
        on_disk, state = self._read_file_ex()
        if self._reset_pending:
            # restore_defaults(): nothing stays chosen, in any process's file,
            # except what this process changed after the reset. Other
            # processes' choices go too; that is what a reset means.
            # ⚠️ An UNREADABLE file is still moved aside first, as on every
            # other save: the reset discards choices, not the only copy of a
            # file nobody could read (Revix, #393).
            if state == self.READ_UNREADABLE and not self._preserve_unreadable():
                self.log.error(
                    "Not resetting settings: %s could not be read and could "
                    "not be moved aside, so writing would destroy it.", self.path)
                return False
            on_disk, state = {SETTINGS_FORMAT_KEY: SETTINGS_FORMAT}, self.READ_OK
        if on_disk is None:
            # We cannot see the current file. Merging against defaults would
            # reset every key we did not ourselves change, so write what we
            # hold — the best reconstruction available, and what this did
            # before the per-key merge existed.
            #
            # ⚠️ But FIRST move an UNREADABLE one aside, because the `os.replace`
            # at the end of this method is about to destroy it. An absent file
            # has nothing to preserve; an unreadable one is holding content this
            # process has never seen — another host's newer values, or the
            # user's whole file after a bad write — and this is the last moment
            # it exists. Startup has always done this; the save path could not,
            # because `_read_file` answers `None` to both states.
            if state == self.READ_UNREADABLE and not self._preserve_unreadable():
                # ⚠️ STAND DOWN rather than replace it. The `os.replace` at the
                # end of this method would destroy the only copy of a file we
                # could not read and could not move aside -- and the trade is
                # not symmetric: the file is unparseable, so its sole value is
                # hand-recovery, while a save that does not land costs one
                # setting change the user can simply make again. The change
                # stays in `self.collection`, so the next save persists it once
                # whatever is obstructing the backup name is gone.
                self.log.error(
                    "Not saving settings: %s could not be read and could not be "
                    "moved aside, so writing would destroy it. The change is "
                    "kept in memory and will be saved once that is resolved.",
                    self.path)
                return False
            chosen = {k: self.collection[k] for k in self._chosen | set(mine)
                      if k in self.defaults and k in self.collection}
        else:
            chosen = self._chosen_values(on_disk)
            # Only known keys: one that is not in `defaults` would otherwise
            # ride into the file on the back of the delta and never be dropped
            # again (Greptile, #246).
            chosen.update({k: v for k, v in mine.items() if k in self.defaults})
        merged = self._normalize(chosen)
        to_write = {SETTINGS_FORMAT_KEY: SETTINGS_FORMAT, **chosen}

        # Unique per SAVE, not per process. The lock is best effort, so two
        # threads in one process can both be here — a shared pid-based name
        # would have them writing and replacing the same temp file.
        fd, tmp = tempfile.mkstemp(
            dir=os.path.dirname(self.path) or ".",
            prefix=f"{self.CONFIG_FILENAME}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding='utf-8') as f:
                yaml.safe_dump(to_write, f)
                f.flush()
                os.fsync(f.fileno())
            _replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                # The temp file was never created, or is already gone. Either
                # way the settings file itself is untouched, which is the point
                # of writing beside it — so report the original failure rather
                # than this cleanup's.
                pass
            raise
        # After the replace, before the baseline moves: a save that did not
        # land logs nothing, and the next save, which retries it, logs it once.
        self._log_changes(mine, source)
        self.collection = merged
        self._baseline = dict(merged)
        self._chosen = set(chosen)
        self._reset_pending = False
        self.log.info("Saved settings to %s (%d chosen value(s), the rest "
                      "follow the shipped defaults)", self.path, len(chosen))
        return True

