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

#: How often, and how far apart, a save retries ``os.replace`` on Windows.
#: ⚠️ Windows refuses to replace a file any process holds open without
#: delete sharing (``WinError 5``): the daemon's ``read_setting()``, a virus
#: scanner or the indexer. Holders let go within ms, so ~1 s of retries is enough.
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

# Telemetry ingest URL (telemetry-collector/, Cloudflare Worker + D1). An empty
# string disables sending: blank it in a release to stop clients as they update.
#
# ⚠️ PERMANENT once released: field clients keep posting here.
#   * The hostname must stay ours, or whoever registers it gets the pings.
#   * `*.workers.dev` is blocked on some corporate networks: a known, accepted
#     under-count. A Custom Domain helps only later releases, so the Worker
#     must keep answering here.
# Per-install override: `polyctl settings set telemetry_endpoint https://…/v1/ping`.
TELEMETRY_ENDPOINT = "https://polyhost-telemetry.polykybd.workers.dev/v1/ping"


def settings_path():
    """Path of the persisted settings file (no side effects)."""
    return os.path.join(user_config_dir(APP_NAME), CONFIG_FILENAME)


def read_setting(name, default=None):
    """Read ONE persisted setting straight from the YAML file.

    Does not construct :class:`PolySettings` (creates the config dir, re-saves,
    logs a dump): main_app needs ``developer_mode`` early.

    ⚠️ A key the file does not hold answers the SHIPPED default
    (`DEFAULT_SETTINGS`); the caller's ``default`` only for keys that table does
    not know. Absent is the normal case, and a disagreeing caller fallback would
    override a changed default.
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




# ⚠️ Module level so callers (tests above all) can read a shipped default
# without constructing PolySettings. A test stub answering False to every `get`
# disables every default-True feature, and the failure looks like a broken
# feature.
#
# ⚠️ Hand out COPIES: `restore_defaults` assigns this to `collection`, so a
# shared reference lets a settings write mutate the defaults.
#
# ⚠️ Evaluated at IMPORT: every name a value references (`TELEMETRY_ENDPOINT`)
# must be defined ABOVE it.
DEFAULT_SETTINGS = {
        "unicode_send_composition_mode": True,
        # Languages the host does not offer to turn on a system layout for ("deDE,ruRU"):
        # the last button of gui/os_layout_offer.py ("Don't ask again", "Keep <layout>").
        "os_layout_never_offer": "",
        # Languages the keyboard types itself also when a layout is installed for them
        # ("de-DE,haw-US"), core/language_typing.py.
        "type_as_unicode": "",
        # Kanji for the Japanese that the keyboard types itself (core/text_conversion.py).
        # Turning it on downloads 36 MB (services/ime/packages.py).
        "kanji_conversion": False,
        "brightness_set_daylight_dependent": True,
        "brightness_allow_online_irradiance_request": True,
        "brightness_allow_online_location_lookup": True,
        # Regional flags on the language keys (cmd 54, services/regional_flags.py),
        # shown only where the location is known and does not block them. The location
        # comes from services/location_service.py; its online lookup is the setting
        # above, shared with the daylight brightness.
        "regional_flags": True,
        # Maps solar irradiance (W/m^2) to keycap brightness:
        # perceived = ln(1+irr)*prescaler, clamped to [min, max], scaled to 2..50.
        # irradiance_min=1.8: dimmest below ~10 W/m^2 (twilight/night).
        # irradiance_max=5.2 = ln(1+1000)*0.75: clear-sky noon reaches full brightness.
        "irradiance_min": 1.8,
        "irradiance_max": 5.2,
        "irradiance_prescaler": 0.75,
        # Perceptual gamma on the daylight brightness before scaling to 2..50 (see
        # PolyCore._brightness_periodic). Tuned by eye: >1 evens the perceived ramp
        # but dims the mid-range, <1 brightens it. 1.0 = linear. Endpoints unaffected.
        "brightness_gamma": 1.0,
        # Generic overlays: for an app with no hand-made template, draw its own icon
        # on ESC and an icon per shortcut from its accessibility tree.
        #
        # ⚠️ FIVE switches forming a ladder; turning an outer one off makes the inner
        # ones moot:
        #
        #   generic_overlays_enabled          draw anything generic at all
        #   generic_overlays_fill_gaps        ...also the ESC mark on an app a
        #                                     template covers
        #   generic_overlays_fill_shortcuts   ...and its shortcut icons too
        #   shortcut_icons_enabled            read another process at all
        #   shortcut_icon_auto_fetch          fetch the icon catalog over the net
        #
        # `generic_overlays_fill_gaps`: on, a key a template leaves blank gets a
        # generic icon and the template wins every key it draws (per cell, in
        # `send_overlays_mru`); off, a templated app shows only its template.
        # `shortcut_icons_enabled` alone governs reading another process; the network
        # switch only limits fetching.
        "generic_overlays_enabled": True,
        "generic_overlays_fill_gaps": True,
        # On by the maintainer's call; the read runs in a helper process
        # (docs/generic-icons-plan.md).
        "generic_overlays_fill_shortcuts": True,
        "shortcut_icons_enabled": True,
        "shortcut_icon_auto_fetch": True,
        # AI agents on the number row (docs/agent-registry-plan.md, firmware
        # protocol v31+). Off by default. No pool slots are reserved: the 12 agent
        # cards borrow slots the program in front is not showing.
        "agents_enabled": False,
        # Also find agents from terminal window titles (not on macOS).
        "agents_title_scan": True,
        # Download a font the first time an agent title needs one that is not bundled
        # (services/agents/card.py, FALLBACK_FONTS). Only with agents_enabled. Off:
        # downloaded fonts are still used; other scripts show boxes.
        "agents_download_fonts": True,
        # The shortcut the '-' key sends in AI mode to start dictation, in pynput's
        # syntax ("<cmd>+h"). Empty: Win+H on Windows, nothing elsewhere.
        "agents_dictation_shortcut": "",
        # Agents on a forwarder's machine report over the network window-report
        # endpoint; key presses are relayed in its replies. Needs agents_enabled.
        # See the security audit, HOST-6.
        "agents_remote_enabled": False,
        # On a forwarder's computer: a key press also brings the agent's window
        # forward here. Off: only the keyboard computer's viewer window (NoMachine,
        # Remote Desktop, VNC) comes forward. See HOST-6.
        "agents_raise_here": False,
        # On a forwarder's computer without --host-file: find the keyboard computer's
        # address from the NoMachine (4000) or Remote Desktop (3389) connection
        # (services/session_peer.py). Same as --detect-host.
        "forwarder_detect_host": False,
        # A plain launch (no --host, --host-file, --detect-host, --headless or
        # --connect) starts as a forwarder. Written by the tray's "Switch to
        # Forwarder" / "Switch to Keyboard mode"; `--no-forwarder` ignores it for one
        # run (services/start_mode.py).
        "start_as_forwarder": False,
        # On a forwarder's computer: agents report no title, folder or path-based
        # session id, so keys show the vendor's name ("Claude Code 1"). The computer's
        # name is still sent (it finds the viewer window). Cloud sessions use
        # POLYKYBD_CLOUD_ANONYMOUS.
        "agents_anonymize": False,
        # A working agent with no event for this many minutes shows as stale; an
        # idle or stale one is removed after agents_forget_minutes. 0 turns it off.
        "agents_stale_minutes": 30,
        "agents_forget_minutes": 240,
        # Linux only: before the first harvest, set org.a11y.Status.IsEnabled; Qt apps
        # join the AT-SPI bus only while it is set and Plasma leaves it off
        # (shortcut_source/atspi.py). Lasts until logout.
        "shortcut_enable_accessibility": True,
        "max_hid_message_before_delay": 15,
        "delay_time_after_max_hid_messages": 0.3,
        "hid_reconnect_retries": 5,
        # Developer mode: shows the Developer submenu and the `dev_` settings, and
        # allows key injection. Persisted because autostart launches the tray with no
        # flags. `--dev N` overrides it for one run (`--dev 0` forces it off).
        # Tray/dialog theme: "auto" follows the desktop (services/os_theme),
        # "light"/"dark" pin it. A desktop that does not answer gets dark.
        "ui_theme": "auto",
        # UI language of the tray and the forwarder: "auto" follows the OS, a code
        # from polyhost.i18n.LANGUAGES pins it. Read at startup (main_app).
        "ui_language": "auto",
        "developer_mode": False,
        "log_detail": "normal",
        "dev_mock_enabled": False,
        # Developer > Keycap tuner (services/keycap_tuner.py): the qmk_firmware
        # checkout for the local tuner (empty: a sibling folder, else asked once) and
        # the remote tuner link (empty: asked once).
        "dev_tuner_qmk_path": "",
        "dev_tuner_remote_url": "",
        # Run with NO keyboard: the mock (device/poly_kybd_mock.py over
        # device/mock_firmware.py) is the primary device, so all flows work without
        # hardware. dev_mock_protocol picks the emulated firmware generation (0 = the
        # newest known), to see what an older keyboard gets.
        "dev_mock_primary": False,
        "dev_mock_protocol": 0,
        "dev_run_window_detection_if_not_connected_to_poly_kybd": False,
        "dev_win_native_set_language": False,
        # Off until the generated layout DLL is tested on a real Windows 11 x64 computer:
        # the Windows kernel reads it (input/win_install.py).
        "dev_win_layout_install": False,
        # Legacy window relay (remote_window.receive_from_forwarder, plaintext TCP
        # 50162). UNAUTHENTICATED and binds all interfaces, so OFF by default;
        # superseded by window.report (`window_report_network_enabled` + a forwarder
        # with --report-rpc).
        "dev_legacy_plaintext_relay": False,
        # Raw HID only: the bulk pipe is not probed and firmware chunks go over HID.
        # For testing the HID path. Applies on the next probe (~1 s).
        "dev_force_hid_link": False,
        # Daemon-by-default: a plain GUI launch runs the core in a headless daemon
        # (spawned if needed) and attaches as a client, so the core survives GUI
        # restarts. False: the GUI owns the device in-process. Spawn/connect failure
        # falls back to in-process; --no-daemon opts out per launch.
        "daemon_mode": True,
        # Window-report network endpoint: an auth-gated AF_INET listener serving ONLY
        # `window.report` (WINDOW_REPORT_PORT) for a forwarder with `--report-rpc`.
        # Off by default because it opens a network port. Never exposes device
        # control (separate registry + authkey).
        "window_report_network_enabled": False,
        # The MCP server (`polyctl mcp`, docs/mcp-server-plan.md): while False, the
        # control server refuses MCP-client connections. Off by default: text an
        # assistant reads elsewhere can make it call a tool (SECURITY_AUDIT HOST-9).
        "mcp_enabled": False,
        # Font pack auto-flash: on a fresh connect, flash the bundled "PlyF" pack if
        # the keyboard's content_version is older or missing (once per process, never
        # downgrades; see PolyCore). False: manual only (polyctl fontpack flash).
        "fontpack_auto_flash": True,
        # Emoji search dictionary flashed to font-pack slot 9 (services/emojidict.py):
        # the id of one of the shipped polyhost/res/emojidict dictionaries, e.g. "de",
        # "zh-HK@cangjie". Changing it flashes the new one (note_settings_changed).
        "emoji_search_dict": "en",
        "emoji_search_dict_file": "",
        # Game art from installed games (polyhost/services/game_assets): redraw a
        # game's overlays from its local files into the cache instead of the shipped
        # open-licence art. Files are only read.
        "game_assets_enabled": True,
        # Each reader adds its own settings after this dict (game_assets/<reader>/__init__.py).
        # Optional explicit path to the font pack .plyf to flash. Empty =
        # use the pack shipped in polyhost/res/fontpack/ (if any).
        "fontpack_path": "",
        # Browser website detection: resolve the focused browser's tab URL so
        # overlays can match a `url` / `urls-contains` entry. Sources: the browser
        # extension via the loopback receiver below, and an AppleScript fallback on
        # macOS. Off: app name + title only.
        "browser_url_detection": True,
        # Loopback receiver for the browser extension. Bound to 127.0.0.1 only and no
        # device control, so on by default.
        "browser_report_local_enabled": True,
        # Loopback port for the browser-report receiver. Must match the
        # extension's configured port (its options page).
        "browser_report_port": 50164,
        # Optional shared token: when non-empty a report must present the same
        # token (set it in the extension options too). Defence-in-depth
        # against other local processes; empty = accept any loopback report.
        "browser_report_token": "",
        # Anonymous usage census (polyhost/services/telemetry.py): one JSON POST per
        # install per day (host + firmware version, OS, event counters; never titles,
        # app names or location). See docs/telemetry.md; `polyctl telemetry preview`
        # prints the payload.
        "telemetry_enabled": True,
        # Where the ping goes. Kept a setting so a self-hoster can repoint it
        # (or blank it, which disables sending as surely as the flag above).
        "telemetry_endpoint": TELEMETRY_ENDPOINT,
        # Random per-install id (uuid4, no fingerprint) for once-per-day counting.
        # Stored here so it is visible and erasable.
        "telemetry_install_id": "",
        # Problem scan (polyhost/services/problem_scan.py): watch the keyboard console
        # and this app's log for errors and offer Report a Problem once per session.
        # Nothing is sent by itself. The level is "errors" or "errors_and_warnings".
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
    shipped default from `DEFAULT_SETTINGS`.** A changed default reaches every
    user who never set that key.

    "Chosen" means changed by this process (`save()`'s per-key diff) or already
    in the file, even if equal to today's default.

    An old-format file (every key written) is migrated once: values equal to
    today's default are dropped, differing ones kept. Older hosts still read the
    new file (`_normalize` fills the defaults).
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

        # Set when the file exists but cannot be parsed. The constructor saves right
        # after, so without this a corrupted file would be replaced by defaults.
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

    def mirror(self, name, value):
        """Take over a value that another process (the daemon) stored. It is not a change
        of this process: the baseline moves too, so a later save() here does not write it
        over a newer value in the file."""
        self.collection[name] = value
        self._baseline[name] = value

    def set_all(self, new_settings, source=None):
        """Replace the settings and persist them. Returns whether they reached disk.

        ``source`` names the writer (``"Settings dialog"``, ``"polyctl"``) in the
        log line each changed key gets (``_log_changes``)."""
        self.collection = new_settings
        return self.save(source=source)

    def load(self):
        # At load an unreadable file means "start from defaults" (unlike save()). The
        # caller is told, because the defaults will overwrite it.
        raw = self._read_file()
        self._load_failed = raw is None
        chosen = self._chosen_values(raw or {})
        self._chosen = set(chosen)
        self.collection = self._normalize(chosen)
        self._baseline = dict(self.collection)

    def _preserve_unreadable(self):
        """Move an unparseable settings file aside instead of overwriting it.

        The constructor saves right after loading defaults, so without this a bad
        write would leave nothing to recover. Keeps the original byte-for-byte.

        Returns True when the original is aside. ⚠️ **On False the callers differ**:
        `_save_merged` must NOT replace the file (the only copy); the constructor
        must return a usable PolySettings, so it logs and continues."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        kept = None
        try:
            # ⚠️ Unique by CONSTRUCTION (`mkstemp`), not by timestamp: `strftime` has
            # 1 s resolution and `os.replace` overwrites, so two corruptions in one second
            # destroyed the kept copy. A concurrent mover makes our `os.replace` raise
            # FileNotFoundError, handled below.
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

        See :meth:`_read_file_ex` for absent vs unreadable.

        ``{}`` (file holds nothing) and ``None`` (cannot see it) differ: merging a
        save against ``{}`` resets every key this process did not change.

        Never raises: the save path calls it on every write."""
        return self._read_file_ex()[0]

    #: `_read_file_ex` second element: the file parsed into a dict.
    READ_OK = "ok"
    #: There is no settings file. Nothing to merge against and nothing to lose.
    READ_ABSENT = "absent"
    #: A file IS there and we cannot see inside it. Its contents are at risk.
    READ_UNREADABLE = "unreadable"

    def _read_file_ex(self):
        """``(data_or_None, one of READ_OK / READ_ABSENT / READ_UNREADABLE)``.

        ⚠️ **The save path needs both facts.** Neither can be merged against, but the
        final `os.replace` over an unreadable file destroys its only copy, while over
        an absent one it costs nothing (see `_preserve_unreadable`).

        Never raises, for the reason `_read_file` gives."""
        try:
            with open(self.path, encoding='utf-8') as f:
                data = yaml.safe_load(f) or {}
        except FileNotFoundError:
            return None, self.READ_ABSENT
        except (OSError, yaml.YAMLError, UnicodeDecodeError):
            # ⚠️ `UnicodeDecodeError` is a **ValueError**, not an OSError; uncaught it
            # took the constructor down on a corrupt file (#246) and raised from `save()`.
            # Listed explicitly: catching `ValueError` would hide bugs. A write truncated
            # mid multi-byte character produces it.
            return None, self.READ_UNREADABLE
        if not isinstance(data, dict):
            # Valid YAML of the wrong shape -- a list, a bare string. There ARE
            # bytes here that we cannot use, so it is the unreadable case.
            return None, self.READ_UNREADABLE
        return data, self.READ_OK

    def _chosen_values(self, raw):
        """The chosen {key: value} a raw file dict holds, in either format.

        Old files hold every key; values equal to today's default are not chosen
        (migration, see class docstring). Legacy renames applied, unknown keys
        dropped.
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
        # The baseline moves too, so `mine` in `_save_merged` is what changed SINCE
        # the reset; a failed reset save stays pending with later changes (CodeRabbit,
        # #393).
        self._baseline = dict(self.defaults)
        self._reset_pending = True
        self.save()

    def save(self, source=None):
        """Persist this process's changes without discarding anyone else's.

        The daemon and the tray client both hold settings; a whole-file rewrite from
        a stale copy reverts the other's writes (e.g. a freshly saved telemetry
        install id).

        So the merge is per KEY: re-read the file, keep its value for every key this
        process did not change, apply our changes, and update `collection` to the
        result.

        Written via a temp file + ``os.replace``, so no reader sees a half-written
        file."""
        # Cross-process lock around read -> merge -> replace: unlocked, six concurrent
        # writers of six keys lost 3-4 per run. Best effort: a save that cannot take
        # the lock still runs.
        with filelock.exclusive(f"{self.path}.lock", timeout=SAVE_LOCK_TIMEOUT_S) as locked:
            if not locked:
                self.log.debug("Settings lock busy; saving unsynchronised.")
            try:
                return self._save_merged(source)
            except OSError as e:
                # ⚠️ A failed save must not kill the process: the constructor saves on every
                # start, and a raise from a
                # dialog slot is a Qt abort. `collection` and `_baseline` keep the change for
                # the next save.
                self.log.error("Could not save settings to %s (%s: %s). The "
                               "change is kept in memory and will be saved "
                               "with the next change.",
                               self.path, type(e).__name__, e)
                # ⚠️ Reported, not raised, so a caller can tell the user. The value is live in
                # THIS process only; `read_setting()` readers still see the file (CodeRabbit,
                # #278).
                return False

    def _save_merged(self, source=None):
        """Merge against the file and replace it. Call under the settings lock."""
        mine = {k: v for k, v in self.collection.items()
                if k not in self._baseline or self._baseline[k] != v}
        on_disk, state = self._read_file_ex()
        if self._reset_pending:
            # restore_defaults(): nothing stays chosen except what this process changed
            # after the reset. ⚠️ An UNREADABLE file is still moved aside first (Revix,
            # #393).
            if state == self.READ_UNREADABLE and not self._preserve_unreadable():
                self.log.error(
                    "Not resetting settings: %s could not be read and could "
                    "not be moved aside, so writing would destroy it.", self.path)
                return False
            on_disk, state = {SETTINGS_FORMAT_KEY: SETTINGS_FORMAT}, self.READ_OK
        if on_disk is None:
            # Cannot see the current file: merging against defaults would reset other
            # keys, so write what we hold.
            #
            # ⚠️ FIRST move an UNREADABLE file aside: the `os.replace` below would destroy
            # content this process has never seen.
            if state == self.READ_UNREADABLE and not self._preserve_unreadable():
                # ⚠️ STAND DOWN rather than replace it: the unparseable file's only value is
                # hand-recovery, while a lost save costs one setting change. The change stays
                # in `self.collection` for the next save.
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
                # The settings file is untouched; report the original failure.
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

