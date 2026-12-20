"""Qt-free operational core of PolyKybdHost (headless-core plan, H1).

``PolyCore`` owns the device stack and all operational background work:
the :class:`HidWorker` thread and its periodics (reconnect probe, console
reads, daylight brightness), the overlay send/command jobs, the overlay
mapping + handler, the sunlight model, MRU persistence and the sleep
listener. It communicates results exclusively through observer callbacks —
``emit(name, payload)`` with JSON-serializable payloads (contracts in
:mod:`polyhost.core.events`).

Threading contract: observer callbacks fire on core/worker threads.
Clients marshal to their own loop — the Qt client forwards every event
verbatim into ``WorkerBridge.job_done`` (a queued signal), which is why
the event names match the GUI's existing dispatch.

This module (and everything it imports) must stay importable without
PyQt5 and without a display: window tracking (pywinctl) is imported
lazily and degrades to "off" with a warning (plan §5.4).
"""
import logging
import os
import pathlib
import sys
import threading
import time

from polyhost._version import __version__, __protocol__
# Imported for its side effect: installs Logger.debug_detailed (used by the
# device code, e.g. poly_kybd). The Qt GUI gets this via host.py's log_util
# import; the headless process and bare tests would otherwise hit
# 'Logger' object has no attribute 'debug_detailed'. log_util is Qt-free.
import polyhost.util.log_util  # noqa: F401
from polyhost.core import events
from polyhost.core.decisions import decide_probe_publish, decide_reconnect_apply
from polyhost.device import bulk_pipe
from polyhost.device.poly_kybd import (MIN_SUPPORTED_PROTOCOL, SPLIT_VBUS_FLAG_MIN_PROTOCOL,
                                       LEGACY_ICON_SLOT_SIZE, LEGACY_ASIA_SLOT_SIZE,
                                     TURN_OFF_REFUSED, protocol_supports)
from polyhost.device.device_manager import DeviceManager
from polyhost.device.device_settings import DeviceSettings
from polyhost.device import hid_fw_up
from polyhost.device import hid_fontpack
from polyhost.device.hid_worker import HidWorker
from polyhost.device.poly_kybd import PolyKybd
from polyhost.handler.common import (
    OverlayCommand, Underlay, as_underlay_path, os_match_keys)
from polyhost.services import telemetry as telemetry_svc
from polyhost.services.sleep_listener import install_sleep_listener
from polyhost.services.sunlight_helper import Sunlight
from polyhost.settings import PolySettings
from polyhost.services.crash_report import CrashRecord, CrashScanner
from polyhost.services import problem_scan
from polyhost.services import dark_wake
from polyhost.services.agents.controller import AgentKeysController
from polyhost.services.agents.registry import AgentRegistry
from polyhost.util.observable import Observable
from polyhost.core.window_timing import NEW_WINDOW_ACCEPT_TIME_MSEC

RECONNECT_CYCLE_MSEC = 1000
# After an overlay/MRU send the keyboard goes deaf for a few hundred ms while it
# bridges the images/mapping to the slave half over UART, so a probe landing in
# that window gets an EMPTY REPLY (harmless — the debounce absorbs it, but it's
# log noise and a wasted query). Skip the probe for one cycle's worth of time
# after the last overlay activity; a genuine disconnect is still caught once the
# window lapses (sends stop, so the timestamp goes stale within this window).
OVERLAY_PROBE_COOLDOWN_S = 1.0
# Steady-state reconnect probes (1 s apart) that re-look for the bulk pipe
# after a connect that found none, for the tty node arriving late.
PIPE_PROBE_RETRIES = 5
UPDATE_CYCLE_MSEC = 250
#: Retry wait after a timed user-overlay set could not be written when it
#: expired: the first retry after this many seconds, doubled after each further
#: failure up to EXPIRY_RETRY_MAX_S, back to normal after a write that works
#: (maintainer's choice, 2026-12-03).
EXPIRY_RETRY_FIRST_S = 1
EXPIRY_RETRY_MAX_S = 60


def _retry_wait(retries):
    """Seconds to wait before retry number `retries` + 1 (0-based)."""
    return min(EXPIRY_RETRY_FIRST_S * 2 ** retries, EXPIRY_RETRY_MAX_S)
PERIODIC_10MIN_CYCLE_MSEC = 1000 * 60 * 10
# A window-tracking tick slower than this, or a pause this long between two
# ticks, is logged as a warning. Nothing else in the log can tell "the tick
# thread was stuck" from "no window change happened" (field, 2026-09-30: 87 s
# with no window detected while the user switched between several windows).
SLOW_TICK_WARN_S = 2.0

# The refusal of a feature call while the keyboard runs restricted (newer firmware,
# the user chose safe mode). _reported_capabilities() turns the same features off.
SAFE_MODE_REFUSAL = ("The keyboard runs in restricted mode (its firmware is newer than "
                     "this app), so this feature is off.")

_RES_DIR = pathlib.Path(__file__).parent.parent.resolve() / "res"


#: `PolyCore._generic_on_device` when a clear failed PART WAY through a
#: multi-keyboard send: some devices were cleared and some were not, so neither
#: the old signature nor `None` is true. It compares unequal to every real
#: signature, so the next send always proceeds, and it is not `None`, so the
#: clear stays armed and retries. A plain object() rather than a string: a
#: signature is a tuple, but only identity makes "never equal to anything"
#: structural rather than a coincidence of the current signature shape.
GENERIC_STATE_UNKNOWN = object()


def get_overlay_path(filepath):
    """Absolute path of a shipped overlay template (polyhost/res/overlays), or of
    the copy redrawn from a game installed here when there is one
    (`services/game_assets`).

    An Underlay name (a browser's file under a website's) stays an Underlay, so the
    send path can still ask the keyboard to draw it dimmed."""
    from polyhost.services import game_assets
    local = game_assets.override_for(filepath)
    return as_underlay_path(filepath, local or os.path.join(_RES_DIR, "overlays", filepath))


def strip_key_injection(lines):
    """Drop the ``press``/``release`` key-injection commands from a script.

    Returns ``(kept_lines, dropped_count)``. Used to enforce that a non-debug
    host never drives arbitrary keystrokes on the keyboard via a command file
    or the ``commands.execute`` control RPC (see ``PolyCore.execute_commands``).
    """
    kept = [ln for ln in lines
            if ln.strip().split(" ", 1)[0] not in ("press", "release")]
    return kept, len(lines) - len(kept)


def flash_progress_relay(emit, cancel, kind):
    """Build the ``(progress_cb, cancel_flag)`` pair every font-pack-transport
    flash hands to its engine.

    ``cancel_flag`` is a one-element **list** because the flash engines poll it
    by reference between chunks — a plain bool could never reach them — and the
    only thing that ever raises it is a progress callback noticing the worker's
    cancel Event (a supersede or a ``suspend()``). Getting that wiring wrong
    fails silently: the flash simply becomes uncancellable, which is why it
    lives in one place rather than being re-typed at each of the five call
    sites. Takes ``emit`` rather than a core so it stays a plain function.
    """
    cancel_flag = [False]

    def _progress(pct, m):
        if cancel.is_set():
            cancel_flag[0] = True      # relay supersede/suspend to the engine
        emit("fontpack_flash_progress", {"pct": pct, "msg": m, "kind": kind})

    return _progress, cancel_flag


# Nothing submitted yet for the per-application keycap face (None is a valid
# 'restore the user's face' request, so it cannot be the marker).
_NOT_SENT = object()


def focused_entry(handler):
    """The focused window's mapping entry, its program name and its URL.

    A forwarded window: the local entry is the `remote:` wrapper, and the forwarded
    application's own match is on the remote handler."""
    entry = getattr(handler, "current_entry", None)
    is_remote = getattr(handler, "is_remote_mapping_entry", None)
    if entry is not None and is_remote is not None and is_remote():
        rh = getattr(handler, "remote_handler", None)
        return (getattr(rh, "current_entry", None), getattr(rh, "name", None),
                getattr(rh, "current_url", None))
    return entry, getattr(handler, "app_name", None), getattr(handler, "current_url", None)

def _load_tutorials(assistant=True):
    """(tutorials by id, errors) from the shipped, user and assistant folders."""
    from polyhost.services.tutorials import loader
    return loader.load_all(user_directory=loader.user_dir(),
                           assistant_directory=loader.assistant_dir() if assistant else None)



def _acked(result) -> bool:
    """True for a raw ``send_and_read_validate`` result whose reply carries the ACK
    marker. ``expect()`` matches a NACK too, so the prefix alone proves nothing."""
    return (isinstance(result, tuple) and len(result) == 2 and result[0] is True
            and isinstance(result[1], (bytes, bytearray)) and result[1][2:3] == b".")


def _accepted(result) -> bool:
    """True for an (ok, payload) result whose ok is true; a mock or None is not."""
    return isinstance(result, tuple) and bool(result) and result[0] is True

class PolyCore(Observable):
    """Operational facade: commands in, events out. No Qt, no widgets."""

    def __init__(self, log, ignore_version=False, start_worker=True,
                 apply_reconnect_in_core=False, allow_key_injection=False,
                 telemetry_mode="in-process", agent_store=False):
        self.log = log
        # Keep the agent registry in agents.json across restarts (services/agents/
        # store.py). Only the app entry points turn it on, so a test that builds a
        # core neither reads nor writes the user's config folder.
        self._agent_store_on = agent_store
        self.ignore_version = ignore_version
        # SECURITY: the `press`/`release` script commands inject real keystrokes
        # on the keyboard (firmware HID cmd 14 -> the keyboard types into the
        # host's focused app). That is a demo/dev capability, so it is honoured
        # only when the owning process runs in developer mode (--dev, or the
        # persisted developer_mode setting). The
        # firmware also NACKs cmd 14 unless DB_TOGG is on; this is the host half.
        self.allow_key_injection = allow_key_injection
        # When True (headless, no GUI to render), the reconnect periodic
        # applies its own snapshot (state + post-connect + status_changed).
        # The Qt client leaves this False and applies in _apply_reconnect_result.
        self.apply_reconnect_in_core = apply_reconnect_in_core

        # Connection state. `connected` means present AND protocol/version
        # compatible (only the reconnect decision tree may set it).
        # `device_present` means a device answers protocol-independent
        # queries (GET_ID) — firmware flash/apply keys off this so a
        # mismatched keyboard can always be updated.
        self.connected = False
        self.device_present = False
        self.paused = False
        # Newer-firmware policy (session-only, like ignore_version): when the
        # keyboard's protocol is NEWER than this host, the user chooses in a dialog
        # whether to connect fully ("ignore") or run restricted ("safe"). None =
        # undecided (defaults to safe + prompts). Remembered for the session, keyed
        # to the protocol it was chosen for so a re-flash re-asks.
        self.safe_mode = False
        # The keyboard's hardware IDs for the telemetry ping (cmd 50, v37): see
        # _hw_id_read_job. Numbered per connection, so a read for an earlier
        # keyboard can never fill the cache of the one connected now.
        self._hw_ids = None
        self._hw_id_conn = 0
        self._hw_id_reads_left = 0
        self._hw_id_seen_generation = None
        self._hw_id_pending = False
        self._hw_id_want_other = False
        self._newer_fw_policy = None
        self._newer_fw_policy_proto = None
        # Worker-side reconnect bookkeeping. `last_applied_connected` is the
        # host's last APPLIED state: the worker reads it, the applying client
        # writes it (a bool read/write is atomic under the GIL).
        self.last_applied_connected = False
        self._probe_fail_streak = 0
        self._pipe_probes_left = 0
        # monotonic timestamp of the last overlay/MRU send or enable/disable, so
        # the reconnect probe can skip the keyboard's post-send deaf window.
        self._last_overlay_activity = 0.0
        # Firmware version (parsed) of the connected keyboard, for update checks.
        self.kb_sw_version = None
        # Set on a fresh connect; consumed by the first applied snapshot after
        # it so the overlay state on the keyboard is cleared exactly once.
        self.needs_overlay_reset = False
        # Last OS value pushed to the keyboard (an OsType.value int, or None). The
        # window-tracking tick re-asserts the local OS when local windows drive the
        # display and the forwarder's OS when a remote-forwarded window is active,
        # deduped against this so set_os only fires on an actual change.
        self._last_pushed_os = None
        # The last brightness level the host sent and whether it was a daylight
        # value, for status.get: the keyboard has no brightness query. None until
        # the host sends one (a manual level stored on the keyboard is unknown).
        self._last_brightness = None
        self._last_brightness_daylight = False
        # The generic overlay set -- the app's own mark on ESC plus a shortcut
        # icon on every key its accessibility tree named. Two fetch queues, each
        # built on first use so a headless run that never tracks a window never
        # starts either thread, and a signature of what is currently on the
        # device, which dedupes the per-tick send.
        self._app_icons = None
        self._shortcut_icons = None
        self._generic_on_device = None
        # Without a window handler: the files of the last explicit overlay send,
        # or None when nothing the host sent is on the keyboard. A change to the
        # user's "*" set sends them again (_refresh_headless_overlays).
        self._headless_sent = None
        # Per-application keycap face (overlay-mapping `glyph_script` keys). The
        # user's own face is remembered in a file so a host that stops mid-override
        # can still give it back on the next connect.
        from polyhost.services.keycap_face import KeycapFace, restore_path
        self._keycap_face = KeycapFace(restore_path(), log)
        self._keycap_face_sent = _NOT_SENT
        self._keycap_face_entry_seen = None
        self._keycap_face_wanted = None
        # First-time MIDI guide (overlay-mapping `midi: true`): the program in front,
        # and whether a guide this host started may still be ringing.
        from polyhost.services.midi_guide import SeenPrograms, seen_path
        self._midi_seen = SeenPrograms(seen_path(), log)
        self._midi_guide_key = None
        # (program key, monotonic deadline, _manual_ring_seq at its start) of the
        # guide this host started and that may still ring; None once it ended, was
        # cancelled or never started.
        self._midi_guide_owner = None
        # Counts the manual ring requests the keyboard accepted (key attention, its
        # cancel, polyctl attention --midi). Bumped and compared on the worker only:
        # a guide cancel that runs after such a request, even one that jumped the
        # queue (run_sync goes to the front), sees a newer count and does nothing.
        self._manual_ring_seq = 0
        # The running tutorial (services/tutorials), touched on the worker only, and
        # the last state() it emitted, read from any thread (a reference swap).
        self._tutorial_run = None
        self._tutorial_state = None
        # Apps already told they get no shortcut icons because they are
        # forwarded -- one line each, not one per window change.
        self._told_no_remote_shortcuts = set()
        # Apps already told their RESOLVED program mark was dropped for want of
        # shortcuts. Same one-line-each discipline, and see `_say_mark_dropped`
        # for why the line has to exist at INFO at all.
        self._told_mark_dropped = set()
        # Last unicode input method pushed to the keyboard (an InputMethod, or
        # None). The WinCompose settle watcher re-probes after a connect and pushes
        # only on a real change; see _start_wincompose_settle.
        self._last_pushed_unicode_mode = None
        # The mode of a push that is queued but whose device result is not in yet.
        # Separate from _last_pushed_unicode_mode so a FAILED push does not stay
        # deduped: only a confirmed one suppresses a retry.
        self._queued_unicode_mode = None
        # Whether the last confirmed / in-flight push was RAM-only. A volatile
        # push has to be re-asserted persistently once the logon window closes,
        # so "same mode" alone cannot decide whether a push is a duplicate.
        self._last_push_was_volatile = False
        self._queued_push_is_volatile = False
        self._wincompose_shutting_down = False
        self._wincompose_stop = threading.Event()
        self._wincompose_thread = None
        self._wincompose_fast_until = 0.0
        self._wincompose_lock = threading.Lock()
        # macOS: the keyboard event tap behind InputMethod.MacCompose. Created here,
        # once, because the mode push runs on several threads (post-connect,
        # settings change, refresh_unicode_mode) and a lazy creation there could
        # make two taps (Revix on #1009). Creating it starts no thread and imports
        # no pyobjc; MacComposeTap.start() has its own lock.
        from polyhost.input.mac_compose import MacComposeTap
        self._mac_compose = MacComposeTap(log=self.log)
        # combos_set reads, writes and commits the keyboard's RAM records in several
        # calls; a second save in between would see and restore the first one's records.
        self._combos_lock = threading.Lock()
        # The user's overlay sets: one read-modify-write at a time (control-socket
        # connections each run on their own thread), and the hand-over of a changed
        # mapping to the tick thread.
        self._user_overlay_lock = threading.Lock()
        # time.time() at which the next timed user-overlay binding ends, or None
        # (services/user_overlays.expire); the tick checks it.
        self._overlay_expiry_at = None
        # One assistant change (read, write, log) at a time (services/assistant_changes).
        self._assistant_lock = threading.Lock()
        # Every write of a user language slot, so an assistant's read, write and log
        # (and undo's compare and put back) are not interleaved with another client's.
        self._user_lang_lock = threading.Lock()
        self._pending_mapping_lock = threading.Lock()
        # When THIS PROCESS started, which is what the logon race is measured
        # against — not when the keyboard connected. See _unicode_mode_is_ambiguous.
        self._started_at = time.monotonic()
        # Re-entrancy guard for the font-pack auto-flash: True only while a flash
        # is actually running, so a connection flap mid-flash can't start a second
        # one — but it is cleared on completion, so each fresh connect (e.g. a
        # physical reconnect after a wipe) re-checks and flashes any stale bundles.
        # decide_stale_bundles keeps it self-terminating: once the device is
        # current, a reconnect finds nothing to do.
        self._fontpack_flash_in_progress = False
        # The connect-time check waits while Eden owns the keycaps (GET_ID 'A'
        # block, v28); the probe releases it (_release_held_fontpack_check).
        self._fontpack_check_held = False
        # The version block the last font-pack check (or notice) was queued for, and
        # the last GET_ID 'G' counter the probe saw. A steady probe whose counter
        # moved re-runs the check when the block differs from the checked one
        # (_recheck_fontpack_on_generation).
        self._fontpack_checked_versions = None
        self._fontpack_seen_generation = None
        # Bundles whose last flash attempt genuinely failed: {slot index: message}.
        # Re-flashed on the next pass regardless of the version comparison, because a
        # bundle can report a failure and still read as current (see
        # _fontpack_flash_bundles_job). In-memory only — a daemon restart re-reads the
        # device versions anyway, and a persisted failure could outlive its cause.
        self._fontpack_failed = {}
        # One "update the firmware" notice per run when the keyboard is on another
        # font-pack ABI (_fontpack_flash_bundles_job).
        self._fontpack_abi_notified = False

        self.poly_settings = PolySettings()
        self.device_settings = DeviceSettings()
        mock_primary = bool(self.poly_settings.get("dev_mock_primary"))
        self._mock_primary = mock_primary
        if mock_primary:
            # No hardware at all: the mock IS the keyboard. Imported here for the
            # same reason as the secondary below (numpy on the startup path).
            from polyhost.device.poly_kybd_mock import PolyKybdMock
            self.keeb = PolyKybdMock(
                self.device_settings, self.poly_settings, version=__version__,
                protocol=int(self.poly_settings.get("dev_mock_protocol") or 0) or None,
                keymap="board")
            self.log.warning("dev_mock_primary: no keyboard is used; the mock emulates "
                             "a protocol-%d keyboard.", self.keeb.protocol_version)
        else:
            self.keeb = PolyKybd(self.device_settings, self.poly_settings)

        self.device_mgr = DeviceManager(self.device_settings)
        self.device_mgr.add(self.keeb, "PolyKybdMock" if mock_primary else "PolyKybd",
                            is_primary=True)
        if self.poly_settings.get("dev_mock_enabled") and not mock_primary:
            # Imported here, not at module top: the mock pulls in overlay_sim ->
            # numpy, which is otherwise dead weight on the daemon's startup import
            # path (the mock is only used when dev_mock_enabled is set).
            from polyhost.device.poly_kybd_mock import PolyKybdMock
            mock = PolyKybdMock(self.device_settings, self.poly_settings,
                                version=__version__)
            self.device_mgr.add(mock, "PolyKybdMock", is_primary=False)
            self.log.info("Mock device added as secondary.")

        connected = self.keeb.connect()
        self.device_present = connected
        self.device_mgr.connect_secondaries()
        self.device_mgr.reset_all_caches()
        if connected:
            self.log.info("Connected to PolyKybd.")
        else:
            self.log.info("Not yet connected to PolyKybd...")

        # Observers: each is a callable(name, payload). Callbacks must be
        # fast and exception-safe from the caller's perspective; Observable
        # isolates one raising observer from the rest and from this thread.
        Observable.__init__(self, log)

        # Overlay mapping + active-window handler. pywinctl hard-fails at
        # import without a display, so the handler is created lazily and
        # window tracking degrades to "off" (plan §5.4) — explicit overlay
        # sends still work.
        self.mapping = {}
        self.overlay_handler = None
        # Which window-tracking backend active_window selected, for the
        # telemetry census. "" while the handler has not been created, and
        # STAYS "" when its import fails (headless, or no display) — which is
        # the state worth seeing, since such a daemon does no window tracking
        # at all and nothing else reports that.
        self.window_backend = ""
        # Focused-browser active-tab URL, so overlays can key off the website
        # (browser web-apps defeat window-title matching). Fed by the browser
        # extension via the loopback report server below, and/or the macOS
        # AppleScript fallback consulted inside current_url.
        from polyhost.handler.browser_url_source import BrowserUrlSource
        # Shared with the forwarder, which needs the same receiver+provider pair
        # to put the URL on the wire — one implementation, so the two roles
        # cannot drift. `on_change` re-drives an SPA route change (no title
        # change, so the window tick would otherwise see nothing).
        self.browser_url_source = BrowserUrlSource(
            self.log, settings_get=self.poly_settings.get,
            on_change=self._on_browser_url_changed)
        self.load_overlay_mapping(str(_RES_DIR / "overlay-mapping.poly.yaml"))
        self._create_overlay_handler()
        self._pending_mapping = None     # the handler was just built with it
        self.browser_url_source.start()

        self.sunlight = Sunlight(
            self.poly_settings.get("brightness_allow_online_location_lookup"),
            self.poly_settings.get("brightness_allow_online_irradiance_request"))

        self.worker = HidWorker(log=self.log)
        self.worker.add_periodic("reconnect", RECONNECT_CYCLE_MSEC / 1000.0,
                                 self._reconnect_periodic)
        self._crash_scanner = CrashScanner()   # firmware crash lines in the console stream
        # Pending connect-time crash-record reads (cmd 39): (due monotonic s, half).
        # Armed when the host sees a keyboard boot, drained by the periodic below.
        self._crash_checks = []
        self._crash_checks_lock = threading.Lock()
        self.worker.add_periodic("crash_autocheck", 1.0, self._crash_autocheck_periodic)
        self._init_boot_loop_state()
        # Known-bad console lines, and this process's own WARNING/ERROR records
        # (services/problem_scan.py). The handler sits on the ROOT logger, so in
        # in-process mode it covers the GUI's logging too; a daemon client GUI
        # installs its own (host.py).
        self._problem_scanner = problem_scan.ConsoleProblemScanner()
        self._problem_log_handler = problem_scan.HostLogProblemHandler(
            self._report_problem,
            level_cb=lambda: self._problem_setting("problem_scan_level",
                                                   problem_scan.LEVEL_ERRORS),
            enabled_cb=lambda: bool(self._problem_setting("problem_scan_host_logs", True)))
        logging.getLogger().addHandler(self._problem_log_handler)
        self.worker.add_periodic("console", UPDATE_CYCLE_MSEC / 1000.0,
                                 self._console_periodic)
        self.worker.add_periodic("brightness", PERIODIC_10MIN_CYCLE_MSEC / 1000.0,
                                 self._brightness_periodic)
        self.worker.add_periodic("tutorial", 0.5, self._tutorial_periodic)
        # macOS DarkWake: the USB resume lights the keycaps while the display stays
        # asleep (services/dark_wake.py). Only macOS can tell, so only macOS runs it.
        self._dark_wake = dark_wake.DarkWakeGuard()
        if sys.platform == "darwin":
            self.worker.add_periodic("dark_wake", 1.0, self._dark_wake_periodic)
        self._init_agents()

        # Persist the keyboard MRU just before the system sleeps (Linux/logind).
        # The callback fires on the listener's daemon thread; save_mru only
        # logs and enqueues a worker job, so that is safe. Installed after the
        # worker exists so the callback always has a queue to submit to.
        self._sleep_listener = install_sleep_listener(self.save_mru, self.log)

        # Optional core-owned window-tracking tick (headless mode, H3). The Qt
        # client drives tick_window_tracking() from its main-thread QTimer
        # instead (pywinctl/macOS), so it never starts this.
        self._tick_thread = None
        self._tick_stop = threading.Event()
        self._tick_lock = threading.Lock()
        # When the previous window-tracking tick ended, for the slow-tick and
        # tick-gap warnings (see `tick_window_tracking`). None until one ran.
        self._tick_ended_at = None

        # Anonymous usage census. Created unconditionally (so `polyctl telemetry
        # status/preview` answers even when it is off) but only *started* by
        # start_telemetry(), which the owning host calls alongside worker.start()
        # — so the many short-lived PolyCore instances in the test suite never
        # spawn a thread.
        self.telemetry = self._create_telemetry(telemetry_mode)
        self.telemetry.note("sessions")
        self._log_telemetry_notice()
        if start_worker:
            self.worker.start()
            self.start_telemetry()

    # ------------------------------------------------------------------
    # Observer plumbing
    # ------------------------------------------------------------------

    # subscribe() / emit() come from Observable (polyhost/util/observable.py) —
    # the same seam RemoteCore exposes, so PolyHost can consume either.

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def set_paused(self, paused):
        """Pause/resume all device traffic. Pausing drops the connection
        state so the next resume goes through a full fresh-connect apply."""
        self.paused = paused
        if paused:
            self.connected = False
            self.last_applied_connected = False
            # suspend() is idempotent, so toggling pause while already
            # suspended (e.g. a flash holds exclusive()) is safe.
            self.worker.suspend()
        else:
            self.worker.resume()

    def set_newer_firmware_policy(self, choice):
        """Record the session choice for a keyboard whose firmware protocol is
        NEWER than this host: "ignore" (connect fully) or "safe" (restricted).

        Thread-agnostic (no Qt / no device I/O) — called in-process on the Qt main
        thread or, in daemon mode, on a control-server thread over RPC. Forces a
        prompt re-apply by dropping ``last_applied_connected`` so the next ~1 s
        reconnect probe re-runs the decision tree with the new policy (a bool write,
        atomic under the GIL; mirrors set_paused)."""
        if choice not in ("ignore", "safe"):
            return False, f"Unknown newer-firmware policy: {choice!r}"
        self._newer_fw_policy = choice
        self._newer_fw_policy_proto = self.keeb.get_protocol_version()
        self.last_applied_connected = False
        self.log.info("Newer-firmware policy set to '%s'.", choice)
        return True, {"choice": choice}

    def start_window_tracking(self, interval_s=UPDATE_CYCLE_MSEC / 1000.0):
        """Run the active-window tick on a core-owned daemon thread.

        For headless mode (H3): there is no Qt main-thread QTimer to drive
        ``tick_window_tracking``. Without a window handler (no display) the
        tick ends timed user-overlay drawings and, after a change to the user's
        sets, sends the last explicit overlay send again
        (_refresh_headless_overlays); explicit overlay sends via the API still work. The Qt
        client must NOT call this (it drives the tick from the main thread to
        satisfy the pywinctl/macOS constraint)."""
        if self.overlay_handler is None:
            # The tick still runs: it ends timed user-overlay drawings
            # (_expire_user_overlays), refreshes an explicit send after a set
            # change (_refresh_headless_overlays) and makes no window query.
            self.log.info("No window handler — core window tracking stays off; "
                          "the tick only ends timed overlay drawings and "
                          "re-sends an explicit send after a set change.")

        def _loop():
            # pywinctl talks COM on Windows; a freshly-spawned thread must
            # initialize COM or getActiveWindow() fails with "Invalid syntax"
            # (0x80040E14). The Qt GUI gets this free on its main thread, but
            # this core-owned tick thread (headless / H3) does not.
            com_inited = False
            if sys.platform == "win32":
                try:
                    import pythoncom
                    pythoncom.CoInitialize()
                    com_inited = True
                except Exception:
                    self.log.warning("COM init for window tracking failed", exc_info=True)
            try:
                while not self._tick_stop.is_set():
                    try:
                        self.tick_window_tracking()
                    except Exception:
                        self.log.exception("Window-tracking tick failed")
                    self._tick_stop.wait(interval_s)
            finally:
                if com_inited:
                    try:
                        import pythoncom
                        pythoncom.CoUninitialize()
                    except Exception:
                        pass

        # Guard the check-and-create so two callers can't start two threads.
        with self._tick_lock:
            if self._tick_thread is not None:
                return
            self._tick_stop.clear()
            self._tick_thread = threading.Thread(
                target=_loop, name="poly-window-tick", daemon=True)
            self._tick_thread.start()
        self.log.info("Core-owned window tracking started.")

    def shutdown(self):
        """Orderly stop: persist MRU, stop listeners/threads. Never raises.

        Persist the keyboard's MRU recents on a clean shutdown (the firmware
        only writes if they changed). USB suspend covers the sleep case; this
        covers a clean quit/logout where USB suspend may not fire. Run it
        synchronously (short bounded wait) BEFORE stopping the worker, but
        never let it block shutdown."""
        handler = getattr(self, "_problem_log_handler", None)
        if handler is not None:
            logging.getLogger().removeHandler(handler)
        titles = getattr(self, "_agent_titles", None)
        if titles is not None:
            titles.stop()     # no title-scan report may reach the registry after this
        self._stop_cloud_relay()
        store = getattr(self, "_agent_store", None)
        if store is not None:
            store.save_if_changed()     # the agents of this run, for the next start
        self._tick_stop.set()
        if self._tick_thread is not None:
            self._tick_thread.join(timeout=1)
            self._tick_thread = None
        # After the tick: a window poll would start a new hub. Only a tiling
        # window manager ever started one, and only when the module was loaded.
        tiling = sys.modules.get("polyhost.handler.tiling_wm_reporter")
        if tiling is not None:
            tiling.stop_hubs()
        # Never started unless a window was tracked; stop() is idempotent and
        # never raises, and a daemon thread must still be told to stand down
        # so it cannot resolve an app into a stopped worker.
        if self._app_icons is not None:
            self._app_icons.stop()
        if self._shortcut_icons is not None:
            self._shortcut_icons.stop()
        # Under the same lock as _start_wincompose_settle, and with a one-way
        # flag: otherwise a reconnect landing here concurrently would clear the
        # stop Event and start a fresh watcher AFTER shutdown, which would then
        # hold the core and submit to a stopped worker for up to 15 minutes.
        self._mac_compose.stop()
        with self._wincompose_lock:
            self._wincompose_shutting_down = True
            self._wincompose_stop.set()
            wincompose_thread = self._wincompose_thread
            self._wincompose_thread = None
        if wincompose_thread is not None:
            wincompose_thread.join(timeout=1)
        face = getattr(self, "_keycap_face", None)
        if face is not None:
            # run_sync jumps the queue, so a face job already queued would run
            # after this restore: close() turns it into a no-op first. The
            # restore runs even with nothing remembered yet, in case an apply
            # was running while we looked; with nothing remembered it returns.
            face.close()
        if face is not None and self.connected:
            try:
                self.worker.run_sync("keycap_face_restore",
                                     lambda c: face.restore(self.keeb), timeout=2)
            except Exception as e:  # never let it break shutdown; the next connect retries
                self.log.debug("Keycap face restore failed: %s: %s", type(e).__name__, e)
        # Before the clear: the worker runs due periodics after every job, so
        # the agents periodic could run after the clear (after save_mru or the
        # console flush below) and send the states again. The keys then stayed
        # lit with no host running.
        self._agents_stopped = True
        self._clear_agent_keys(sync=True)
        try:
            self.worker.run_sync("save_mru", lambda c: self.keeb.save_mru(), timeout=2)
        except Exception as e:  # never let a save attempt break shutdown
            self.log.debug("MRU save request failed: %s: %s", type(e).__name__, e)
        self._flush_console_remainder()
        if self._sleep_listener is not None:
            self._sleep_listener.close()
        self.telemetry.stop()
        self.worker.stop()
        self.browser_url_source.close()
        if self.overlay_handler is not None:
            self.overlay_handler.close()

    def _flush_console_remainder(self):
        """Publish the console text PolyKybd still holds for an unfinished line
        (``PolyKybd.get_console_output`` keeps it up to
        ``CONSOLE_PARTIAL_LINE_HOLD_S`` for its newline). No poll follows a
        shutdown, so without this the last fragment would never reach the
        log. On the worker, which owns the device object. Never raises."""
        try:
            rest = self.worker.run_sync(
                "console_flush", lambda c: self.keeb.flush_console(), timeout=1)
        except Exception as e:  # never let it break shutdown
            self.log.debug("Console flush failed: %s: %s", type(e).__name__, e)
            return
        if isinstance(rest, str) and rest:
            self.emit("console", (None, rest))

    def save_mru(self):
        """Best-effort request to persist the keyboard's emoji/language MRU.

        Safe to call when disconnected — the HID layer just reports failure
        and we swallow any error so shutdown/sleep is never blocked.
        Submitted as a normal worker job (device I/O stays on the worker)."""
        try:
            if self.keeb:
                self.worker.submit("save_mru", lambda c: self.keeb.save_mru())
        except Exception as e:  # never let a save attempt break shutdown/sleep
            self.log.debug("MRU save request failed: %s: %s", type(e).__name__, e)

    # ------------------------------------------------------------------
    # Overlay mapping / active-window handler
    # ------------------------------------------------------------------

    def load_overlay_mapping(self, path):
        import yaml
        try:
            with open(path, encoding="utf-8") as f:
                # safe_load: the mapping file is plain title→overlay-name data;
                # never instantiate arbitrary Python objects from it.
                loaded = yaml.safe_load(f) or {}
            if not isinstance(loaded, dict):
                self.log.warning("Overlay mapping %s is not a mapping; ignoring.", path)
                loaded = {}
        except (OSError, yaml.YAMLError) as e:
            self.log.warning("Could not read overlay mapping %s: %s", path, e)
            loaded = {}
        # The file as read; the user's overlay sets are laid over a copy of it.
        self._shipped_mapping = loaded
        self._apply_user_overlays()

    def _apply_user_overlays(self):
        """Lay the user's overlay sets (services/user_overlays) over the loaded
        mapping and hand the result to the window handler, which then re-sends
        the focused app's overlays. Called at load and after a set changes."""
        from polyhost.services import game_assets, user_overlays
        try:
            self.mapping = user_overlays.merged_mapping(
                getattr(self, "_shipped_mapping", {}) or {}, log=self.log)
        except Exception as e:  # noqa: BLE001 -- a broken user set must not stop the app
            self.log.warning("User overlay sets not applied: %s", e)
            self.mapping = dict(getattr(self, "_shipped_mapping", {}) or {})
        try:
            self._overlay_expiry_at = user_overlays.next_expiry()
        except Exception as e:  # noqa: BLE001 -- as above
            self.log.warning("Timed user overlays not read: %s", e)
            self._overlay_expiry_at = None
        # Entries with `game_assets:` are redrawn from installed games on first send.
        game_assets.register_mapping(self.mapping)
        # ⚠️ Not handed to the window handler here: a control-socket thread calls
        # this while the tick thread may be inside handle_active_window. The next
        # tick takes it (`_take_pending_mapping`) on the thread that owns the handler.
        with self._pending_mapping_lock:
            self._pending_mapping = self.mapping

    def _take_pending_mapping(self, handler):
        """On the tick thread: give the handler a mapping the user's overlay sets
        changed, and drop the generic set's dedupe so a changed "*" set is sent."""
        if getattr(self, "_pending_mapping", None) is None:
            return      # nothing stored; one stored now is taken on the next tick
        with self._pending_mapping_lock:   # a newer mapping stored meanwhile is never lost
            mapping, self._pending_mapping = self._pending_mapping, None
        if mapping is None or handler is None:
            return
        # Read BEFORE set_mapping: its force_resend forgets the matched entry.
        had_template = bool(handler.get_overlay_data())
        handler.set_mapping(mapping)
        self._generic_on_device = None
        if had_template or not self.connected or self.safe_mode:
            return      # the template's resend carries the "*" set (_with_star_set)
        # ⚠️ No template for the window in front (often the terminal the assistant
        # runs in). The handler sees no change there, and a DISABLE on a board it
        # already thinks is off is dropped as redundant, so a changed "*" set would
        # wait for the next app switch. Send it now, or take a removed one down.
        if self.send_overlay_files([]):
            self._note_overlay_state(True)
        else:
            self.submit_overlay_cmd(OverlayCommand.DISABLE)
            self._note_overlay_state(False)

    # Without a window handler, `_headless_sent` is the file list of the last
    # explicit overlay send (a new list object per send), or None when nothing the
    # host sent is on the keyboard. It is read and written under
    # `_pending_mapping_lock`, and a send is recorded and queued under the same
    # lock, so the queue order matches the record. Each queued job carries the
    # record it was queued for and does nothing once that record is no longer the
    # current one (a newer send, or a disable or reset forgot it).

    def _headless(self):
        return getattr(self, "overlay_handler", None) is None

    def _note_headless_result(self, ok, rec, action):
        """On the worker: after a headless send or DISABLE. A failed one is tried
        again by the tick after the expiry retry wait (1 s doubling to 60 s), as
        long as `rec` is still the current record. `action` is what the retry
        does: "refresh" (send the current record again) or "disable"."""
        with self._pending_mapping_lock:
            if ok:
                self._headless_send_failures = 0
                return
            if getattr(self, "_headless_sent", None) is not rec:
                return      # superseded: the newer job reports for itself
            failures = getattr(self, "_headless_send_failures", 0)
            self._headless_send_failures = failures + 1
            self._headless_retry_at = time.time() + _retry_wait(failures)
            self._headless_retry_action = action

    def _queue_send(self, files):
        """Queue an overlay send; without a window handler also record it."""
        files = list(files)
        if not self._headless():
            self.worker.submit("overlay",
                               lambda cancel: self._overlay_send_job(files, cancel),
                               coalesce_key="overlay", on_done=self.emit)
            return
        with self._pending_mapping_lock:
            self._headless_sent = rec = list(files)
            self._headless_retry_at = None
            self._headless_gen = getattr(self, "_headless_gen", 0) + 1
            self.worker.submit("overlay",
                               lambda cancel: self._overlay_send_job(files, cancel, rec),
                               coalesce_key="overlay", on_done=self.emit)

    def _refresh_headless_overlays(self):
        """On the tick, without a window handler: after a change to the user's
        overlay sets (an expiry, a drawing, a delete), send the last explicit
        overlay send again so the keyboard gets the new "*" set, or take the
        overlays down when nothing is left to send. Nothing is sent when no
        explicit send put anything on the keyboard. Also runs a due retry."""
        if getattr(self, "_pending_mapping", None) is None and getattr(
                self, "_headless_retry_at", None) is None:
            return      # idle: no lock
        if not self.connected or self.safe_mode:
            return      # kept: tried again once connected
        with self._pending_mapping_lock:
            # Decided under the lock: a send queued meanwhile cleared the retry.
            retry_at = getattr(self, "_headless_retry_at", None)
            retry_due = retry_at is not None and time.time() >= retry_at
            if getattr(self, "_pending_mapping", None) is None and not retry_due:
                return
            self._pending_mapping = None
            rec = getattr(self, "_headless_sent", None)
            if retry_due and getattr(self, "_headless_retry_action", None) == "disable":
                self._headless_retry_at = None      # the job reports again
                gen = getattr(self, "_headless_gen", 0)
                self.worker.submit("overlay", lambda c: self._overlay_cmd_job(
                    OverlayCommand.DISABLE, c, rec, "disable", gen), coalesce_key="overlay")
                return
            if rec is None:
                return      # a pending DISABLE retry stays scheduled
            self._headless_retry_at = None          # the job below reports again
            if self._with_star_set(list(rec)):
                files = list(rec)
                self.emit("overlay_activity", {"state": "thinking"})
                self.worker.submit("overlay",
                                   lambda cancel: self._overlay_send_job(files, cancel, rec),
                                   coalesce_key="overlay", on_done=self.emit)
            else:   # nothing left to show; the record stays for a later set change
                gen = getattr(self, "_headless_gen", 0)
                self.worker.submit("overlay", lambda c: self._overlay_cmd_job(
                    OverlayCommand.DISABLE, c, rec, "refresh", gen), coalesce_key="overlay")

    def _expire_user_overlays(self):
        """End the timed user-overlay bindings whose time has come (on the tick).
        Cheap while none is due: one comparison."""
        at = getattr(self, "_overlay_expiry_at", None)
        if at is None or time.time() < at:
            return
        from polyhost.services import user_overlays
        try:
            with self._user_overlay_lock:
                now = time.time()
                result = user_overlays.expire(now)
                if result["changed"]:
                    self._apply_user_overlays()     # sets _overlay_expiry_at
                # A set that could not be written keeps its due time (next_at is
                # then in the past). Try it again after a growing wait, not on every
                # tick; a binding of another set that ends sooner still ends on time.
                at = result["next_at"]
                if result["failed"]:
                    retries = getattr(self, "_overlay_expiry_retries", 0)
                    self._overlay_expiry_retries = retries + 1
                    if at is None or at <= now:
                        at = now + _retry_wait(retries)
                        later = result.get("later_at")
                        if later is not None:
                            at = min(at, later)
                else:
                    self._overlay_expiry_retries = 0
                self._overlay_expiry_at = at
        except Exception as e:  # noqa: BLE001 -- the tick must go on
            self.log.warning("Timed user overlays not ended: %s", e)
            self._overlay_expiry_at = None
            return
        failed = tuple(result["failed"])
        if failed and failed != getattr(self, "_overlay_expiry_failed", ()):
            self.log.warning("Timed user overlays of %s not ended yet (a file could not be "
                             "written); trying again later", ", ".join(failed))
        self._overlay_expiry_failed = failed

    def _overlay_expiry_in_s(self):
        at = getattr(self, "_overlay_expiry_at", None)
        return None if at is None else max(0, round(at - time.time()))

    def _with_star_set(self, files, star=None):
        """`files` with the user's "*" set in FRONT: the send keeps the last image
        per key, so every app image wins over it and it fills the keys they leave
        empty (docs/mcp-server-plan.md, version 2). `star` replaces the stored set's
        files (a preview of bindings not stored)."""
        from polyhost.services import user_overlays
        if star is None:
            try:
                star = user_overlays.star_files()
            except Exception as e:  # noqa: BLE001
                self.log.warning("The user's \"*\" overlay set is not sent: %s", e)
                star = []
        # The tiling window manager's bindings go LAST: the window manager takes
        # those key and modifier combinations before any app sees them, so its
        # image wins over the focused app's (services/wm_bindings.py).
        wm = list(getattr(self, "_wm_files", ()) or ())
        return (list(star) + [f for f in files if f not in star and f not in wm]
                + [f for f in wm if f not in star])

    def _refresh_wm_overlays(self):
        """On the tick: read the tiling window manager's key bindings when they may
        have changed (a reload event, niri's config file time, see
        wm_bindings.ChangeWatcher), and resend the overlays when their images did."""
        if getattr(self, "_wm_absent", False):
            return
        source = getattr(self, "_wm_overlays", None)
        if source is None:
            # Once, before any clock is read: no tiling window manager, nothing to watch.
            from polyhost.handler import tiling_wm_reporter
            if sys.platform != "linux" or tiling_wm_reporter.detect() is None:
                self._wm_absent = True      # never looked for again
                return
            from polyhost.services import wm_bindings
            source = self._wm_overlays = wm_bindings.WmOverlays(watch=True)
        # time.time(), not monotonic(): the tick's own timing reads monotonic() and
        # its tests pin those readings.
        if not source.due(time.time()):
            return
        try:
            changed = source.refresh()
        except Exception as e:  # noqa: BLE001 -- the tick must go on
            self.log.warning("Window manager key bindings not drawn: %s", e)
            # A write that failed part way can have removed files of the last list:
            # send without those (the next poll writes again, see WmOverlays.refresh).
            kept = [f for f in getattr(self, "_wm_files", ()) or () if os.path.isfile(f)]
            if kept == list(getattr(self, "_wm_files", ()) or ()):
                return
            self._wm_files = kept
            with self._pending_mapping_lock:
                self._pending_mapping = self.mapping
            return
        if not changed:
            return
        self._wm_files = list(source.files)
        # The same route as a changed user overlay set: the next tick hands the
        # mapping to the handler, which re-sends the focused app's overlays.
        with self._pending_mapping_lock:
            self._pending_mapping = self.mapping

    def save_overlay_mapping(self, path):
        import yaml
        with open(path, "w", encoding="utf-8") as f:
            # The loaded file, without the user's sets laid over it.
            f.write(yaml.dump(getattr(self, "_shipped_mapping", self.mapping)))

    def _create_overlay_handler(self):
        try:
            from polyhost.handler.active_window import _BACKEND_NAME, OverlayHandler
            # url_provider lets the matcher key overlays off the focused
            # browser's website; None-safe (returns None for non-browsers / when
            # no reporter is present, so matching is unchanged without it).
            # Always the lookup: it answers None while detection is off, and
            # turning detection on later then works without a restart.
            url_lookup = self.browser_url_source.current_url
            self.overlay_handler = OverlayHandler(
                self.mapping, url_provider=url_lookup,
                enable_legacy_relay=bool(self.settings_get("dev_legacy_plaintext_relay")),
                rpc_relay_enabled=bool(self.settings_get("window_report_network_enabled")))
            self.window_backend = _BACKEND_NAME
        except Exception as e:
            # Headless / no display: pywinctl cannot load. Window-driven
            # overlay switching stays off; explicit sends still work.
            self.overlay_handler = None
            self.log.warning("Window tracking unavailable (%s: %s) — "
                             "active-window overlay switching disabled.",
                             type(e).__name__, e)

    def _on_browser_url_changed(self):
        """A real URL change arrived: nudge window tracking so an SPA route
        change (which moves no window title) still swaps overlays."""
        if self.overlay_handler is not None:
            self.overlay_handler.invalidate_window_cache()

    # ------------------------------------------------------------------
    # Overlay jobs (HID worker)
    # ------------------------------------------------------------------

    def send_overlay_files(self, files):
        """Queue a (coalesced) overlay send of resolved paths. With the user's "*"
        set an empty list still sends that set; with no "*" set it sends nothing."""
        if not self._with_star_set(list(files)):
            return False
        self.emit("overlay_activity", {"state": "thinking"})
        self._queue_send(files)
        return True

    def send_overlay_data(self, data):
        """Queue a (coalesced) overlay send for one or more template names."""
        files = []
        if isinstance(data, str):
            files.append(get_overlay_path(data))
        else:
            for overlay in data:
                files.append(get_overlay_path(overlay))

        if len(files) == 0:
            return False
        # Device I/O runs on the worker; coalesce_key="overlay" supersedes a
        # pending/in-flight send so rapid alt-tabbing doesn't replay transfers.
        # A client renders "thinking" off this event and clears it on the
        # "overlay" completion event.
        self.emit("overlay_activity", {"state": "thinking"})
        self._queue_send(files)
        return True

    @staticmethod
    def _template_files(handler) -> tuple:
        """The template overlay paths covering the focused window, right now.

        ⚠️ From `get_overlay_data()`, the same source `covered_by_template()`
        reads, and NEVER from what `handle_active_window` returned -- that is
        non-None only on the tick the window changes, while the gap fill runs on
        the tick the shortcuts resolve, several later. A list taken from `data`
        would therefore be empty exactly when it is needed, the fill would send
        the synthetic sources alone, and `send_overlays_mru`'s reset would blank
        every hand-made keycap. That is the 2026-09-18 field bug, reachable
        again through a different door.
        """
        data = handler.get_overlay_data()
        if not data:
            return ()
        names = [data] if isinstance(data, str) else list(data)
        return tuple(get_overlay_path(name) for name in names)

    def tick_window_tracking(self, update_cycle_msec=UPDATE_CYCLE_MSEC,
                             new_window_accept_msec=NEW_WINDOW_ACCEPT_TIME_MSEC):
        """One active-window poll: switch overlays for the focused app.

        NO direct device I/O — pushes go through the worker. The active-window
        query (pywinctl) runs on the CALLER's thread: the GUI calls this from
        its main-thread QTimer (pywinctl/macOS must stay main-thread, per the
        worker refactor); headless mode calls it from the core's own tick
        thread (H3). When there is no window handler (no display) this is a
        no-op — explicit overlay sends via the API still work."""
        started = time.monotonic()
        self._tick_query_s = 0.0
        ended_at = getattr(self, "_tick_ended_at", None)
        if ended_at is not None and started - ended_at > SLOW_TICK_WARN_S:
            # The caller sleeps one cycle between ticks, so anything much
            # longer means the thread (or the Qt main loop) was not scheduled.
            self.log.warning(
                "Window-tracking tick started %.1f s after the previous one "
                "ended (expected %.2f s): the tick thread was not scheduled.",
                started - ended_at, update_cycle_msec / 1000)
        try:
            self._tick_window_tracking(update_cycle_msec, new_window_accept_msec)
        finally:
            ended = time.monotonic()
            self._tick_ended_at = ended
            took = ended - started
            if took > SLOW_TICK_WARN_S:
                # Split in two because they block on different things: the
                # query talks to the window system (pywinctl), the rest is
                # matching and the generic-overlay lookups.
                query = getattr(self, "_tick_query_s", 0.0)
                self.log.warning(
                    "Window-tracking tick took %.1f s (active-window query and "
                    "match %.1f s, overlay decision %.1f s).",
                    took, query, took - query)

    def _request_game_assets(self, data, handler):
        """Start drawing any of these templates from an installed game. The
        folder of the focused window's executable is the first place to look;
        it is read on the build thread, and only when a build starts."""
        from polyhost.handler.win_process import process_dir
        from polyhost.services import game_assets
        names = [str(n) for n in (data if isinstance(data, (list, tuple)) else [data])]
        names = [n for n in names if game_assets.wants(n, self.poly_settings.get)]
        if not names:
            return          # no window-system query on a switch to any other app
        pid = handler.focused_pid()
        for name in names:
            game_assets.request(name, self.poly_settings.get, hint=lambda: process_dir(pid))

    def _tick_window_tracking(self, update_cycle_msec, new_window_accept_msec):
        """The body of `tick_window_tracking`, which adds the timing warnings."""
        # Before the handler check: a timed drawing ends also without a display.
        self._expire_user_overlays()
        self._refresh_wm_overlays()
        handler = self.overlay_handler
        if handler is None:
            self._refresh_headless_overlays()
            return
        self._take_pending_mapping(handler)
        # safe_mode (newer firmware, user chose restricted): connected but no
        # operational overlay/OS traffic — only firmware-update + debugging.
        if self.connected and not self.safe_mode:
            from polyhost.services import game_assets
            if game_assets.take_changed():
                # A copy redrawn from game files is ready, or gone: the window
                # in front did not change, so nothing else would re-send it.
                handler.force_resend()
            query_started = time.monotonic()
            data, cmd = handler.handle_active_window(update_cycle_msec, new_window_accept_msec)
            self._tick_query_s = time.monotonic() - query_started
            shortcut_icons = getattr(self, "_shortcut_icons", None)
            if shortcut_icons is not None:
                # Every tick, not only on the generic path: a shortcut read of
                # an app focus has left is cancelled by it (shortcut_fetcher).
                shortcut_icons.note_focus(handler.focused_app()[0])
            if (cmd == OverlayCommand.DISABLE
                    and self._generic_on_device is not None
                    and self.poly_settings.get("generic_overlays_enabled")
                    and handler.focused_app()[0]):
                # ⚠️ A GENERIC SET IS UP, SO THE GENERIC PATH BELOW OWNS THE
                # BOARD, and a DISABLE here only blanks it for a moment. The
                # handler answers DISABLE on every title change of a window no
                # template matches, so a terminal whose title animates (an AI
                # agent's spinner, once a second) blanked all 36 keycaps and
                # re-sent the identical set on every frame: the ESC mark
                # flickered (field, 2026-09-24, over a forwarder -- 135 cycles
                # in 15 minutes). Dropping it is safe because the generic path
                # runs on this same tick and settles every case itself: the
                # same signature sends nothing, a different one re-sends
                # (`prepare_for_mru_send` resets the mapping), and nothing to
                # draw runs `_clear_generic_overlays`. A template-only board
                # has `_generic_on_device` None, so its DISABLE still goes out.
                #
                # ⚠️ Only while the handler can NAME the focused app. With no
                # name (no window and no frontmost app) the generic path
                # returns before its clear, so the DISABLE is the only thing
                # that takes the last app's icons down (CodeRabbit, #271).
                #
                # The handler already recorded the DISABLE as sent, so tell it
                # the board is still on, or its redundancy guard would swallow
                # the next real ENABLE.
                self._note_overlay_state(True)
                cmd = OverlayCommand.NONE
            if cmd == OverlayCommand.DISABLE and self._with_star_set([]):
                # ⚠️ No overlay for this window, but the user's "*" set draws on
                # every app: send it alone instead of blanking the keycaps. The
                # generic path below still runs and, when it has icons, sends a
                # superset that carries the "*" set too (`_with_star_set`). The
                # handler recorded the DISABLE as sent, so tell it the board is on.
                self._generic_on_device = None
                self._note_overlay_state(True)
                cmd = OverlayCommand.NONE
                self.send_overlay_files([])
            if cmd in (OverlayCommand.DISABLE, OverlayCommand.ENABLE):
                if cmd == OverlayCommand.DISABLE:
                    # ⚠️ A DISABLE blanks the keycaps, so whatever generic set we
                    # believed was on the device is gone with it -- the same
                    # reasoning as the template send below, and needed for the
                    # same reason: without this the dedupe keeps claiming the set
                    # is there, so coming back to that application sends nothing
                    # and its icons never return.
                    self._generic_on_device = None
                self.submit_overlay_cmd(cmd)
            if data and cmd == OverlayCommand.OFF_ON:
                self._request_game_assets(data, handler)
                # A template send re-programs the whole pool, so whatever
                # generic overlays were on the device are gone with it. Cleared
                # BEFORE the send so the gap fill below cannot dedupe against
                # the set this send replaces.
                self._generic_on_device = None
                # ⚠️ ONE send when the gap fill is already known. Sending the
                # template alone here and letting the next tick add the fill
                # re-mapped every keycap twice, 200-400 ms apart, on every
                # switch to Chrome/Slack/Outlook -- even when the mark had
                # been cached for minutes (field log, 2026-09-30). The fill's
                # own send carries the templates first, so it is a superset.
                if not self._send_template_with_fill(handler):
                    self.send_overlay_data(data)
            elif not self.poly_settings.get("generic_overlays_enabled"):
                pass                      # the whole generic path is switched off
            elif handler.covered_by_template():
                # ⚠️ A TEMPLATE COVERS THIS WINDOW, and asking the HANDLER is the
                # only way to know, because `handle_active_window` returns the
                # template filenames ONLY on the tick the window changes. Reading
                # "a template is active" off `data` therefore saw it once and
                # then believed there was none, so the very next tick sent the
                # generic set, `send_overlays_mru` reset the mapping the template
                # had just committed, and every hand-made keycap went blank about
                # a second after it appeared (field, 2026-09-18).
                #
                # The same trap decides where the FILL gets its file list from:
                # `get_overlay_data()`, never `data`, for exactly that reason.
                if self.poly_settings.get("generic_overlays_fill_gaps"):
                    self._maybe_send_generic_overlays(
                        handler, template_files=self._template_files(handler))
                else:
                    self.log.debug_detailed(
                        "Generic overlays stood down: a template covers this window")
            else:
                # ⚠️ Every tick, not only on a change. `overlay_for` is a dict
                # lookup by contract precisely so this is cheap, and it is what
                # makes a SLOW lookup land: the first sighting returns nothing
                # and queues the fetch, and the tick after it resolves picks the
                # mask up. No completion callback has to race the focus.
                self._maybe_send_generic_overlays(handler)
            self._track_active_os(handler)
            self._track_keycap_face(handler)
            self._track_midi_guide(handler)
            self._track_agent_focus(handler)
        elif self.poly_settings.get("dev_run_window_detection_if_not_connected_to_poly_kybd"):
            handler.handle_active_window(update_cycle_msec, new_window_accept_msec)

    def _track_agent_focus(self, handler):
        """An agent whose window or browser tab is in front does not blink: it
        becomes seen (idle) as soon as it turns done or waiting, as a key press
        would make it. Checked only when the focused window or an agent changed."""
        agents = getattr(self, "agents", None)
        if agents is None or not self.poly_settings.get("agents_enabled"):
            self._agent_focus_key = None
            return
        from polyhost.services.agents.model import AgentState
        handle = str(getattr(handler, "handle", "") or "")
        title = str(getattr(handler, "title", "") or "")
        url = str(getattr(handler, "current_url", "") or "")
        # Everything the match reads, of every agent it could change: a new window,
        # pid or address does not change the registry's version.
        key = (handle, title, url, tuple(
            (a.key, a.state, a.window, a.pid, a.url, a.label, a.headline, a.cwd, a.machine)
            for a in agents.agents() if a.state in (AgentState.DONE, AgentState.WAITING)))
        if key == getattr(self, "_agent_focus_key", None):
            return
        from polyhost.handler.browser_url import is_browser_app
        from polyhost.services.agents.raiser import shows_agent
        pid = handler._win_pid() if handle and hasattr(handler, "_win_pid") else None
        browser = is_browser_app(str(getattr(handler, "app_name", "") or ""))
        seen = agents.mark_seen_where(lambda a: shows_agent(a, handle, pid, title, url, browser))
        for agent in seen:
            self.log.info("Agents: %s %s is in front, so it is seen", agent.vendor,
                          agent.display_headline)
        # After a change the next tick looks again (with the agents as they are then).
        self._agent_focus_key = None if seen else key

    def _track_keycap_face(self, handler):
        """Queue the focused entry's keycap face (or the user's own) when it changes.

        Only on a change, so a still window costs a dict lookup per tick. The
        worker applies it, and `KeycapFace.apply` is itself a no-op when the
        keyboard already shows that face."""
        if getattr(self, "_keycap_face", None) is None:
            return          # a core built without __init__ (tests)
        from polyhost.services.keycap_face import wanted_face
        entry = focused_entry(handler)[0]
        wanted = wanted_face(entry, self.log) if entry is not self._keycap_face_entry_seen else \
            self._keycap_face_wanted
        self._keycap_face_entry_seen, self._keycap_face_wanted = entry, wanted
        if wanted == self._keycap_face_sent:
            return
        self._keycap_face_sent = wanted
        self.worker.submit("keycap_face",
                           lambda c, w=wanted: self._keycap_face.apply(w, self.keeb),
                           coalesce_key="keycap_face")

    def _track_midi_guide(self, handler):
        """Start the MIDI guide the first time a `midi: true` program is in front,
        and cancel it when that program leaves the front before the guide ended.

        Only on a change of program, so a still window costs a dict lookup per tick.
        Firmware below protocol 34 gets nothing."""
        if getattr(self, "_midi_seen", None) is None:
            return          # a core built without __init__ (tests)
        from polyhost.services.midi_guide import is_midi_entry, program_key
        entry, app, url = focused_entry(handler)
        key = program_key(app, entry, url) if is_midi_entry(entry, app) else None
        if key == self._midi_guide_key:
            return
        self._midi_guide_key = key
        owner, self._midi_guide_owner = self._midi_guide_owner, None
        # Only a guide that can still be ringing is cancelled: after its ripples
        # ran out the keyboard is idle, and a cancel then would end someone
        # else's request (polyctl attention). Its own coalesce key, so a guide
        # queued for the next program cannot replace the cancel.
        if owner is not None and time.monotonic() < owner[1]:
            self.worker.submit("midi_guide_cancel",
                               lambda c, s=owner[2]: self._cancel_midi_guide(s),
                               coalesce_key="midi_guide_cancel")
        if key is None or self._midi_seen.has(key):
            return
        if getattr(self, "_tutorial_state", None) is not None:
            return          # a tutorial owns the ring; the program gets it next time
        if not protocol_supports(self.keeb.protocol_version, "key_guide"):
            return
        self.worker.submit("midi_guide", lambda c, k=key: self._run_midi_guide(k),
                           coalesce_key="midi_guide")

    def _cancel_midi_guide(self, seq):
        """Worker: cancel the guide that started at count `seq`, unless a manual
        request took the ring since."""
        if self._manual_ring_seq != seq:
            return True, "a manual request owns the ring"
        return self.keeb.key_attention_cancel()

    def _manual_ring(self, fn):
        """Worker: run a manual ring request and, once the keyboard took it, mark the
        ring as no longer the guide's."""
        ok, msg = fn()
        if ok:
            self._manual_ring_seq += 1
        return ok, msg

    def _run_midi_guide(self, key):
        """Worker: start the guide for `key` if it is still the program in front, and
        remember the program once the keyboard took it."""
        from polyhost.services.midi_guide import GUIDE_SECONDS, run_guide
        if key != self._midi_guide_key:
            return False, "focus moved on"
        ok, msg = run_guide(self.keeb, self.log)
        if not ok:
            # Leaves `_midi_guide_owner` alone: it may belong to a newer guide.
            self.log.info("MIDI guide for %s not started: %s", key, msg)
            return ok, msg
        self._midi_seen.add(key)
        if key == self._midi_guide_key:
            self._midi_guide_owner = (key, time.monotonic() + GUIDE_SECONDS,
                                      self._manual_ring_seq)
            self.log.info("MIDI guide started for %s", key)
        else:
            # The program left while the request was on the wire.
            self.keeb.key_attention_cancel()
        return ok, msg

    def midi_guide(self, reset=False):
        """Run the MIDI guide now (polyctl attention --midi); `reset` also forgets
        which programs had it, so each one gets it again. (ok, msg)."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if reset:
            self._midi_seen.clear()
        from polyhost.services.midi_guide import run_guide
        ok, msg = self._device_call(
            "midi_guide", lambda c: self._manual_ring(lambda: run_guide(self.keeb, self.log)))
        if ok:
            self._midi_guide_owner = None
        return ok, msg

    # ---- tutorials (services/tutorials, docs/tutorials-plan.md) ---------------------

    def tutorials_list(self):
        """The tutorial scripts, read from disk on each call so a file just put in
        the user folder shows up. No device I/O."""
        from polyhost.services.tutorials import loader
        found, errors = _load_tutorials()
        return {
            "tutorials": [t.to_dict() for t in sorted(found.values(),
                                                      key=lambda t: (t.category, t.id))],
            "errors": errors,
            "protocol": self.keeb.get_protocol_version(),
            "user_dir": loader.user_dir(),
            "assistant_dir": loader.assistant_dir(),
            "running": self._tutorial_state,
        }

    def tutorial_get(self, tutorial_id):
        """One script's YAML text, for an assistant to read as an example. A user's
        own script is not returned: it may hold notes the tutorial never shows. No
        device I/O. (ok, {"id", "source", "yaml"} | msg)."""
        from polyhost.services.tutorials import loader
        tutorial = _load_tutorials()[0].get(str(tutorial_id))
        if tutorial is None:
            return False, f"No tutorial {tutorial_id!r}"
        if tutorial.user:
            return False, f"{tutorial_id!r} is the user's own tutorial; read a shipped one"
        try:
            text = loader.read_source(tutorial)
        except loader.ScriptError as e:
            return False, str(e)
        return True, {"id": tutorial.id, "source": tutorial.source, "yaml": text}

    def tutorial_save(self, text):
        """Check `text` as a script and save it as an assistant tutorial. No device
        I/O. (ok, {"tutorial", "replaced"} | the reason it was refused)."""
        from polyhost.services.tutorials import loader
        taken = set(_load_tutorials(assistant=False)[0])
        try:
            tutorial, replaced = loader.save_assistant(text, taken, loader.assistant_dir())
        except loader.ScriptError as e:
            return False, str(e)
        except OSError as e:
            return False, f"cannot write the tutorial: {e}"
        self.log.info("Assistant tutorial %s saved", tutorial.id)
        return True, {"tutorial": tutorial.to_dict(), "replaced": replaced}

    # ---- changes an AI assistant makes, with undo (services/assistant_changes) -------

    def _matrix(self):
        ds = self.keeb.device_settings
        return int(ds.MATRIX_ROWS), int(ds.MATRIX_COLUMNS)

    def assistant_keys_set(self, changes):
        """Write keys for an AI assistant (the MCP server's set_key, set_keys,
        swap_keys). Every change is checked before the first write; a write that
        fails puts the earlier ones back; the group goes into the undo log.
        (ok, {"changes": [{layer, row, col, keycode, previous}]}) or (False, reason)."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if not isinstance(changes, list) or not changes:
            return False, "changes is a non-empty list"
        with self._assistant_lock:
            ok, count = self.keymap_layer_count()
            if not ok:
                return False, count
            ok, buffer = self.keymap_buffer()
            if not ok or buffer is None:
                return False, buffer or "cannot read the keymap"
            rows, cols = self._matrix()
            plan, seen = [], set()
            try:
                for c in changes:
                    layer, row, col, code = (int(c["layer"]), int(c["row"]), int(c["col"]),
                                             int(c["keycode"]))
                    if not (0 <= layer < int(count) and 0 <= row < rows and 0 <= col < cols
                            and 0 <= code <= 0xFFFF):
                        return False, f"key out of range: layer {layer}, row {row}, col {col}"
                    if (layer, row, col) in seen:
                        return False, f"the key at row {row}, col {col} is changed twice"
                    seen.add((layer, row, col))
                    previous = buffer[layer * rows * cols + row * cols + col]
                    plan.append((layer, row, col, code, previous))
            except (KeyError, TypeError, ValueError, IndexError) as e:
                return False, f"invalid change: {e}"
            from polyhost.services import assistant_changes
            for i, (layer, row, col, code, _prev) in enumerate(plan):
                ok, msg = self._device_call(
                    "keymap_set", lambda c, a=(layer, row, col, code):
                    self.keeb.set_dynamic_keycode(*a))
                if not ok:
                    # A write whose reply was lost may have changed the key all the
                    # same, so its own key is put back too.
                    return False, self._assistant_keys_put_back(plan[:i + 1], msg)
            try:
                assistant_changes.record([
                    {"kind": "key", "target": {"layer": l, "row": r, "col": c},
                     "before": prev, "after": code} for l, r, c, code, prev in plan])
            except OSError as e:
                # No undo record: the change must not stay on the keyboard.
                return False, self._assistant_keys_put_back(
                    plan, f"cannot write the undo log ({e})")
            layer, row, col = plan[0][:3]
            self._device_call("ring", lambda c: (self._ring_edited_key(layer, row, col),
                                                 (True, "ok"))[1])
            return True, {"changes": [{"layer": l, "row": r, "col": c, "keycode": code,
                                       "previous": prev} for l, r, c, code, prev in plan]}

    def _assistant_keys_put_back(self, plan, reason):
        """Write the previous keycodes of `plan` back. Returns the message for the
        caller: "no key was changed", or the keys that could not be put back (those
        go into the undo log, so undo can try again)."""
        from polyhost.services import assistant_changes
        left = []
        for layer, row, col, code, prev in plan:
            ok, _msg = self._device_call("keymap_set", lambda c, a=(layer, row, col, prev):
                                         self.keeb.set_dynamic_keycode(*a))
            if not ok:
                left.append((layer, row, col, code, prev))
        if not left:
            return f"{reason}; no key was changed"
        where = ", ".join(f"layer {l} row {r} col {c}" for l, r, c, _code, _p in left)
        try:
            # Unconfirmed: the key may hold either value, so this never folds.
            assistant_changes.record([
                {"kind": "key", "target": {"layer": l, "row": r, "col": c},
                 "before": prev, "after": code} for l, r, c, code, prev in left],
                fold=False)
        except OSError as e:
            from polyhost.services.keycode_text import keycode_text
            old = ", ".join(f"layer {l} row {r} col {c} was {keycode_text(p, empty='KC_NO')}"
                            for l, r, c, _code, p in left)
            return (f"{reason}; these keys may still be changed and the undo log cannot "
                    f"be written ({e}), so set them back by hand: {old}")
        return f"{reason}; these keys may still be changed: {where} (undo tries again)"

    def assistant_combo_set(self, kind, slot, words):
        """Write one combo (kind "combo": four keys and a result) or tap dance
        ("tap_dance": four actions and a term) for an AI assistant, and log it.
        All-zero words clear the slot. (ok, {"previous": [5 words]})."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        from polyhost.device.command_ids import Combos
        kinds = {"combo": Combos.KIND_COMBO, "tap_dance": Combos.KIND_TAP_DANCE}
        if kind not in kinds:
            return False, "kind is combo or tap_dance"
        try:
            slot = int(slot)
            words = [int(w) for w in words]
        except (TypeError, ValueError):
            return False, "slot and words must be numbers"
        if len(words) != 5:
            return False, "a record has five words"
        if kind == "combo":
            # The keyboard stores the keys without gaps; log what is written.
            keys = [w for w in words[:4] if w]
            if not keys and words[4]:
                return False, ("a combo needs at least one trigger key; send all zeros "
                               "to clear the slot")
            words = keys + [0] * (4 - len(keys)) + [words[4] if keys else 0]
        with self._assistant_lock:
            ok, before = self._device_call(
                "combo_get", lambda c: self.keeb.get_combo_record(kinds[kind], slot))
            if not ok:
                return False, before
            ok, msg = self._combos_write(kind, slot, words)
            after = words
            confirmed = True
            if not ok:
                # A failed write can still have reached the keyboard (a commit with
                # no answer keeps the new record in RAM), so the slot is read back
                # and logged when it changed. A refused record leaves it as it was.
                read_ok, now = self._device_call(
                    "combo_get", lambda c: self.keeb.get_combo_record(kinds[kind], slot))
                if not read_ok:
                    put_back, _m = self._combos_write(kind, slot, list(before))
                    if put_back:
                        return False, (f"{msg}; the slot could not be read back, so the "
                                       "old record was put back")
                    # The new record may be on the keyboard: log it as written, so a
                    # later undo puts `before` back if the slot holds it, and skips
                    # the slot if it does not.
                    msg = (f"{msg}; the slot could not be read back and putting the "
                           "old record back failed too")
                    confirmed = False
                elif list(now) == list(before):
                    return False, msg
                else:
                    after = list(now)
            from polyhost.services import assistant_changes
            try:
                assistant_changes.record([{"kind": kind, "target": {"slot": slot},
                                           "before": list(before), "after": after}],
                                         fold=confirmed)
            except OSError as e:
                put_back, _m = self._combos_write(kind, slot, list(before))
                return False, (f"cannot write the undo log ({e}); "
                               + ("the slot was put back" if put_back
                                  else "the slot may still be changed"))
            if not ok:
                return False, f"{msg}; the slot changed and the change is in the undo log"
            return True, {"previous": list(before)}

    # ---- User language slots for an AI assistant (logged, undoable) -----------------

    def _user_lang_state(self, slot, restorable=False):
        """(ok, None for an empty slot, or {"tag", "override", "keys"}).
        restorable=True refuses a slot whose legends do not encode back to the bytes
        the keyboard holds (damaged flash): undo could not put such a slot back."""
        from polyhost.services import user_languages
        ok, info = self._device_call("user_lang_info", lambda c: self.keeb.get_user_lang_info(slot))
        if not ok:
            return False, info
        if not info["filled"]:
            return True, None
        ok, cells = self._device_call("user_lang_read", lambda c: self.keeb.read_user_lang(slot))
        if not ok:
            return False, cells
        keys = user_languages.decode(cells)
        if restorable:
            try:
                same = user_languages.encode(keys or {"KC_A": ""}) == bytes(cells)
            except user_languages.UserLanguageError:
                same = False
            if not same:
                return False, (f"slot {slot} holds legends the host cannot restore (damaged "
                               f"data), so the change could not be undone; clear the slot "
                               f"first with: polyctl lang clear {slot}")
        return True, {"tag": info["tag"], "override": info["override"], "keys": keys}

    def _user_lang_put(self, slot, state):
        """Write `state` (None empties the slot) without logging; the caller holds
        _user_lang_lock. A slot whose legends are all empty is written as one empty
        legend (encode() needs a key). `state` was read from the keyboard or checked
        by assistant_user_language_define, so it encodes."""
        from polyhost.services import user_languages
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if state is None:
            return self._user_lang_clear_locked(slot)
        keys = state["keys"] or {"KC_A": ""}
        try:
            cells = user_languages.encode(keys)
        except user_languages.UserLanguageError as e:
            return False, str(e)
        if "tag" not in state:   # logged by a host before protocol 48, under a code
            return False, "this change was logged with a language code; a slot now takes a language tag"
        return self._user_lang_define_locked(slot, state["tag"], keys, cells, state["override"])

    def _assistant_user_lang(self, slot, after):
        """Write slot `slot` to `after` (None: empty) and log the change."""
        from polyhost.services import assistant_changes
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot <= 2:
            return False, "slot is 0, 1 or 2"
        with self._assistant_lock, self._user_lang_lock:
            ok, before = self._user_lang_state(slot, restorable=True)
            if not ok:
                return False, before
            ok, res = self._user_lang_put(slot, after)
            if not ok:
                # A failed upload after BEGIN leaves the slot empty on the keyboard:
                # read it back and log the change when the slot is no longer what it
                # was.
                read_ok, now = self._user_lang_state(slot)
                if read_ok and now == before:
                    return False, res
                if not read_ok and before is None and after is None:
                    return False, res
                # Unread: the slot holds `before`, is empty (BEGIN ran) or holds
                # `after` (only the reply was lost). Log `after` as uncertain: undo
                # puts `before` back when it finds `after` or an empty slot.
                after_logged = now if read_ok else after
                uncertain = not read_ok
            else:
                ok_now, now = self._user_lang_state(slot)
                after_logged = now if ok_now else after
                uncertain = False
            change = {"kind": "user_lang", "target": {"slot": slot},
                      "before": before, "after": after_logged}
            if uncertain:
                change["uncertain"] = True
            try:
                assistant_changes.record([change], fold=not uncertain)
            except OSError as e:
                back_ok, back_msg = self._user_lang_put(slot, before)
                if back_ok:
                    return False, f"cannot write the undo log ({e}); the slot was put back"
                return False, (f"cannot write the undo log ({e}), and putting the slot back "
                               f"failed ({back_msg}); the slot had {self._describe_user_lang(before)}")
            if not ok:
                return False, f"{res}; the slot changed and the change is in the undo log"
            out = dict(res) if isinstance(res, dict) else {}
            out["previous"] = None if before is None else {"tag": before["tag"],
                                                           "override": before["override"]}
            return True, out

    @staticmethod
    def _describe_user_lang(state):
        if state is None:
            return "no language"
        import json
        return json.dumps(state, ensure_ascii=False)

    def assistant_user_language_define(self, slot, tag, keys, override=False):
        """Store a language in a slot for an AI assistant, and log it.
        (ok, {"slot", "tag", "override", "missing", "previous"})."""
        from polyhost.services import user_languages
        try:
            keys = user_languages.decode(user_languages.encode(keys))   # as the keyboard stores it
            user_languages.check_tag(tag)
        except user_languages.UserLanguageError as e:
            return False, str(e)
        return self._assistant_user_lang(slot, {"tag": tag, "override": bool(override), "keys": keys})

    def assistant_user_language_clear(self, slot):
        """Empty a slot for an AI assistant, and log it. (ok, {"previous"})."""
        return self._assistant_user_lang(slot, None)

    def _combos_write(self, kind, slot, words):
        if kind == "combo":
            keys = [w for w in words[:4] if w]
            return self.combos_set(combos=[{"slot": slot, "keys": keys,
                                            "result": words[4] if keys else 0}])
        return self.combos_set(tap_dances=[dict(zip(
            ("on_tap", "on_hold", "on_double_tap", "on_tap_hold", "term_ms"), words),
            slot=slot)])

    def assistant_macros(self):
        """The macros as an AI assistant may see them: id, label, size, empty. Never
        the text, which can hold a password. (ok, {"capacity", "used", "macros"})."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        ok, info = self.macro_list()
        if not ok:
            return False, info
        return True, {"capacity": info.get("capacity"), "used": info.get("used"),
                      "macros": [{"id": m["id"], "label": m.get("label", ""),
                                  "bytes": m.get("bytes", 0), "empty": not m.get("steps")}
                                 for m in info.get("macros") or []]}

    def _macro_state(self, macro_id):
        ok, info = self.macro_list(strict=True)
        if not ok:
            return False, info
        found = next((m for m in info.get("macros") or [] if m["id"] == macro_id), None)
        if found is None:
            return False, f"no macro {macro_id}"
        return True, {"steps": found.get("steps") or [], "label": found.get("label", ""),
                      "style": found.get("style", 0), "icon": found.get("icon", 0)}

    def assistant_macro_set(self, macro_id, text, label=None, replace=False):
        """Set one macro's text (and label) for an AI assistant, and log it. A macro
        that is not empty is replaced only with `replace`. (ok, {"id", "label"}).

        No newline or tab: a newline types Enter, so a macro could run a command in a
        terminal with one key press. Without it the user sees the typed text and
        presses Enter themselves (docs/mcp-server-plan.md, maintainer, 2026-12-01)."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        try:
            macro_id = int(macro_id)
        except (TypeError, ValueError):
            return False, f"Invalid macro id: {macro_id!r}"
        if not isinstance(text, str):
            return False, "text is a string"
        if "\n" in text or "\r" in text or "\t" in text:
            return False, ("a macro from an AI assistant cannot contain a line break or a "
                           "tab: the user presses Enter themselves. Add line breaks in "
                           "the host's macro editor.")
        with self._assistant_lock:
            ok, before = self._macro_state(macro_id)
            if not ok:
                return False, before
            if before["steps"] and not replace:
                return False, (f"macro {macro_id} is not empty; pass replace to overwrite "
                               "it, or pick an empty one (list_macros)")
            ok, msg = self.macro_set(macro_id, text=text, label=label)
            return self._log_macro(macro_id, before, ok, msg)

    def assistant_macro_clear(self, macro_id):
        """Empty one macro for an AI assistant, and log it."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        try:
            macro_id = int(macro_id)
        except (TypeError, ValueError):
            return False, f"Invalid macro id: {macro_id!r}"
        with self._assistant_lock:
            ok, before = self._macro_state(macro_id)
            if not ok:
                return False, before
            ok, msg = self.macro_clear(macro_id)
            return self._log_macro(macro_id, before, ok, msg)

    def assistant_macro_review(self):
        """For the tray's "Made by AI assistants" dialog, never for the MCP server: the
        macros an assistant wrote that still hold what it wrote, with their text and
        the keys that play them. (ok, {"macros": [{id, label, text, keys}]})."""
        from polyhost.services import assistant_changes, macro_body
        newest = {}
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        for e in assistant_changes.load():
            if e.get("kind") == "macro" and isinstance(e.get("target"), dict):
                newest[e["target"].get("id")] = e
        if not newest:
            return True, {"macros": []}
        ok, info = self.macro_list(strict=True)
        if not ok:
            return False, info
        ok, count = self.keymap_layer_count()
        if not ok:
            return False, count
        ok, buffer = self.keymap_buffer()
        if not ok or buffer is None:
            return False, buffer or "cannot read the keymap"
        rows, cols = self._matrix()
        out = []
        for m in info.get("macros") or []:
            entry = newest.get(m["id"])
            state = {"steps": m.get("steps") or [], "label": m.get("label", ""),
                     "style": m.get("style", 0), "icon": m.get("icon", 0)}
            if entry is None or not state["steps"] or state != entry.get("after"):
                continue
            code = macro_body.QK_MACRO + m["id"]
            keys = [{"layer": i // (rows * cols), "row": i % (rows * cols) // cols,
                     "col": i % cols}
                    for i, kc in enumerate(buffer[:int(count) * rows * cols]) if kc == code]
            out.append({"id": m["id"], "label": state["label"], "text": m.get("text"),
                        "keys": keys})
        return True, {"macros": out}

    def _log_macro(self, macro_id, before, write_ok, write_msg):
        """Log a macro write by what the keyboard now holds, also after a write that
        failed part-way (the body written, the look not), so undo can put `before`
        back. A change that cannot be logged is put back."""
        from polyhost.services import assistant_changes
        ok, after = self._macro_state(macro_id)
        if not ok:
            # Without a read-back the change cannot be logged, so the old macro is
            # written back: it is the state before this call, safe in every case.
            b = before
            put_back, _m = self.macro_set(macro_id, steps=b["steps"], label=b["label"],
                                          style=b["style"], icon=b["icon"])
            return False, (f"the macro could not be read back ({after}), so the change "
                           "could not be logged for undo; "
                           + ("the old macro was put back, try again"
                              if put_back else "putting the old macro back failed too"))
        if after != before:
            try:
                assistant_changes.record([{"kind": "macro", "target": {"id": macro_id},
                                           "before": before, "after": after}])
            except OSError as e:
                b = before
                put_back, _m = self.macro_set(macro_id, steps=b["steps"], label=b["label"],
                                              style=b["style"], icon=b["icon"])
                return False, (f"cannot write the undo log ({e}); "
                               + ("the macro was put back" if put_back
                                  else "the macro may still be changed"))
        if not write_ok:
            if after == before:
                return False, write_msg
            return False, f"{write_msg}; part of the change was written and is in the undo log"
        return True, {"id": macro_id, "label": after["label"]}

    def _undo_keys_worker(self, entries):
        """Worker: put back the logged keys that still hold what was written. One
        buffer read for all of them (the firmware has no single-key read), and the
        comparison and every write in this one call, so no other keymap write comes
        between. (True, {"results": ["undone" | "skipped", ...], "error": None | msg})."""
        ok, buffer = self.keeb.get_dynamic_buffer()
        if not ok or buffer is None:
            return True, {"results": [], "error": "cannot read the keymap"}
        rows, cols = self._matrix()
        results = []
        for e in entries:
            t = e["target"]
            index = t["layer"] * rows * cols + t["row"] * cols + t["col"]
            if index >= len(buffer) or int(buffer[index]) != int(e["after"]):
                results.append("skipped")
                continue
            ok, msg = self.keeb.set_dynamic_keycode(t["layer"], t["row"], t["col"],
                                                    e["before"])
            if not ok:
                return True, {"results": results,
                              "error": msg or f"cannot write the key at row {t['row']}, "
                                              f"col {t['col']}"}
            results.append("undone")
        return True, {"results": results, "error": None}

    def _undo_keys_put_back(self, entries):
        """The logged keys that hold their old value now, read after an undo call that
        failed. Empty when the keymap cannot be read either."""
        ok, buffer = self.keymap_buffer()
        if not ok or buffer is None:
            return []
        rows, cols = self._matrix()
        done = []
        for e in entries:
            t = e["target"]
            index = t["layer"] * rows * cols + t["row"] * cols + t["col"]
            if (index < len(buffer) and int(e["before"]) != int(e["after"])
                    and int(buffer[index]) == int(e["before"])):
                done.append(e)
        return done

    def assistant_changes(self):
        """The undo log, newest last, without macro texts. No device I/O."""
        from polyhost.services import assistant_changes
        return True, {"changes": [assistant_changes.public(e)
                                  for e in assistant_changes.load()],
                      "max": assistant_changes.MAX_ENTRIES}

    def assistant_forget(self, group=None):
        """For the user only (the tray dialog, polyctl): remove one group of the undo
        log, or the whole log when `group` is None. Nothing on the keyboard changes.
        (ok, {"forgotten": entries removed})."""
        from polyhost.services import assistant_changes
        if group is not None:
            if isinstance(group, bool):
                return False, f"Invalid group: {group!r}"
            try:
                group = int(group)
            except (TypeError, ValueError):
                return False, f"Invalid group: {group!r}"
        with self._assistant_lock:
            return True, {"forgotten": assistant_changes.forget(group)}

    def assistant_undo(self):
        """Put back the newest group of assistant changes. A change that something
        else changed since is skipped and named. (ok, {"undone", "skipped"})."""
        from polyhost.device.command_ids import Combos
        from polyhost.services import assistant_changes
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        with self._assistant_lock:
            group = assistant_changes.newest_group()
            if not group:
                return True, {"undone": [], "skipped": []}
            undone, skipped = [], []
            keys = [e for e in group if e["kind"] == "key"]
            if keys:
                ok, res = self._device_call(
                    "keymap_undo", lambda c, k=keys: self._undo_keys_worker(k))
                if not ok:
                    # A missed deadline does not stop the worker: it can still write
                    # keys. The worker runs one job at a time, so this read runs after
                    # it, and every key that now holds its old value leaves the log.
                    done = self._undo_keys_put_back(keys)
                    assistant_changes.drop_entries([e["seq"] for e in done])
                    return False, f"undo stopped after {len(done)} change(s): {res}"
                for e, outcome in zip(keys, res["results"]):
                    (undone if outcome == "undone" else skipped).append(
                        assistant_changes.public(e))
                if res["error"]:
                    assistant_changes.drop_entries([u["seq"] for u in undone])
                    return False, f"undo stopped after {len(undone)} change(s): {res['error']}"
            for e in group:
                kind, t = e["kind"], e["target"]
                if kind == "key":
                    continue
                if kind in ("combo", "tap_dance"):
                    k = Combos.KIND_COMBO if kind == "combo" else Combos.KIND_TAP_DANCE
                    ok, now = self._device_call(
                        "combo_get", lambda c, k=k, s=t["slot"]: self.keeb.get_combo_record(k, s))
                    if not ok:
                        return False, now
                    if list(now) != list(e["after"]):
                        skipped.append(assistant_changes.public(e))
                        continue
                    ok, msg = self._combos_write(kind, t["slot"], e["before"])
                elif kind == "user_lang":
                    with self._user_lang_lock:
                        ok, now = self._user_lang_state(t["slot"])
                        if not ok:
                            return False, now
                        found = now == e["after"] or (e.get("uncertain") and now is None)
                        if not found or now == e["before"]:
                            skipped.append(assistant_changes.public(e))
                            continue
                        ok, msg = self._user_lang_put(t["slot"], e["before"])
                        if not ok:
                            # BEGIN may have emptied the slot: log what it holds now,
                            # so a retry still puts `before` back.
                            read_ok, now = self._user_lang_state(t["slot"])
                            # Unread: the slot holds `after` (the put was refused)
                            # or is empty (BEGIN ran). Keep `after`, mark it uncertain.
                            assistant_changes.set_after(e["seq"], now if read_ok else e["after"],
                                                        uncertain=not read_ok)
                else:  # macro
                    ok, now = self._macro_state(t["id"])
                    if not ok:
                        return False, now
                    if now != e["after"]:
                        skipped.append(assistant_changes.public(e))
                        continue
                    b = e["before"]
                    ok, msg = self.macro_set(t["id"], steps=b["steps"], label=b["label"],
                                             style=b["style"], icon=b["icon"])
                if not ok:
                    # What was put back leaves the log, so a retry does not report it
                    # as changed since.
                    assistant_changes.drop_entries([u["seq"] for u in undone])
                    return False, f"undo stopped after {len(undone)} change(s): {msg}"
                undone.append(assistant_changes.public(e))
            assistant_changes.drop_group(group[0]["group"])
            return True, {"undone": undone, "skipped": skipped}

    def tutorial_delete(self, tutorial_id):
        """Remove an assistant tutorial; shipped and user scripts stay. No device
        I/O. (ok, {"removed"} | msg)."""
        from polyhost.services.tutorials import loader
        try:
            removed = loader.delete_assistant(tutorial_id, loader.assistant_dir())
        except loader.ScriptError as e:
            return False, str(e)
        except OSError as e:
            return False, f"cannot remove the tutorial: {e}"
        return True, {"removed": removed}

    def tutorial_state(self):
        """The running tutorial's state, or None. No device I/O."""
        return self._tutorial_state

    def tutorial_start(self, tutorial_id):
        """Start the tutorial `tutorial_id`, ending one that runs. (ok, state|msg)."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        found, _errors = _load_tutorials()
        tutorial = found.get(str(tutorial_id))
        if tutorial is None:
            return False, f"No tutorial {tutorial_id!r}"
        return self._device_call(
            "tutorial", lambda c, t=tutorial: self._tutorial_begin(t))

    def tutorial_action(self, action):
        """`next`, `back` or `stop` on the running tutorial. (ok, state|msg)."""
        if action not in ("next", "back", "stop"):
            return False, f"Unknown tutorial action {action!r}"
        return self._device_call(
            "tutorial", lambda c, a=action: self._tutorial_step(a))

    def _tutorial_begin(self, tutorial):
        """Worker: end a running tutorial, then start `tutorial`."""
        from polyhost.services.tutorials.runner import TutorialRun
        if self._tutorial_run is not None and not self._tutorial_run.finished:
            self._tutorial_run.stop()
            # Publish the stop now: it clears _tutorial_run and _tutorial_state, so a
            # start that fails below leaves no stale run behind (the MIDI guide would
            # stay suppressed and tutorial_state() would report the old tutorial).
            self._tutorial_publish()
        run = TutorialRun(tutorial, self.keeb, self.log)
        ok, msg = run.start()
        if not ok:
            return False, msg
        self._tutorial_run = run
        self.log.info("Tutorial %s started", tutorial.id)
        return True, self._tutorial_publish()

    def _tutorial_step(self, action):
        run = self._tutorial_run
        if run is None or run.finished:
            return False, "No tutorial is running"
        getattr(run, action)()
        return True, self._tutorial_publish()

    def _tutorial_periodic(self, _cancel=None):
        """Worker: end a `seconds` step whose time is up, and POLL the keyboard (cmd 49):
        that keeps its 10 s session watchdog fed and ends a step whose key or layer
        event happened."""
        run = self._tutorial_run
        if run is None:
            return
        if run.tick() or run.poll():
            self._tutorial_publish()

    def _tutorial_publish(self):
        """Worker: store and emit the run's state; drop a finished run."""
        run = self._tutorial_run
        state = run.state()
        # The run's ring is a manual request: a queued MIDI guide cancel must not end it.
        self._manual_ring_seq += 1
        if run.finished:
            self._tutorial_run = None
            self._tutorial_state = None
        else:
            self._tutorial_state = state
        self.emit("tutorial", state)
        return state

    def _send_template_with_fill(self, handler):
        """Send the focused window's templates WITH the generic gap fill.

        True when that send was queued. False when the fill is switched off,
        no template covers the window, or the fill has nothing resolved yet
        (first sighting: the mark and the harvest are still being fetched) --
        the caller then sends the templates alone and the tick that resolves
        the fill sends the combined set, as before.
        """
        if not (self.poly_settings.get("generic_overlays_enabled")
                and self.poly_settings.get("generic_overlays_fill_gaps")
                and handler.covered_by_template()):
            return False
        return self._maybe_send_generic_overlays(
            handler, template_files=self._template_files(handler))

    def _maybe_send_generic_overlays(self, handler, template_files=()):
        """Draw the focused app's OWN icon on ESC, and an icon per shortcut key.

        The generic fall-back, in two halves that ship as ONE send: the
        application's own mark on ESC plus whatever its accessibility tree could
        tell us about its keyboard shortcuts.

        ⚠️ **`template_files` is what makes the TEMPLATE win, and it wins per
        KEY rather than per window.** Passed non-empty (the `fill_gaps` branch),
        the hand-made overlays ride the same send ahead of the synthetic
        sources, and `send_overlays_mru` skips a synthetic source on any
        (modifier, keycode) a real one already drew -- so a template keeps every
        key it draws and the generic icons reach only the ones it leaves blank.
        Empty (no template covers this window) is the original behaviour.

        Returns True when the set is on the device or a send for it was
        queued, False when nothing was sent (nothing resolved, or a clear).

        ⚠️ **ONE send, not two, and that is forced rather than tidy.**
        `send_overlays_mru` calls `prepare_for_mru_send()`, which RESETS the
        firmware's whole display->pool mapping, and then commits the mapping it
        built from the filenames it was given. So a second call does not add to
        the first -- it replaces it. Sending the mark and then the shortcut icons
        would leave only the shortcut icons, with the mark's upload wasted.

        ⚠️ Nothing here does I/O. Both `overlay_for` and `overlays_for` are dict
        lookups and a queue append; the lookups themselves (a file read, an HTTP
        GET at a 15 s timeout, and for shortcuts a tree walk over another
        process) happen on the fetchers' own threads. This runs on the GUI main
        thread in the tray and on the core tick thread headless, and neither may
        block.
        """
        if self._app_icons is None:
            from polyhost.services.app_icon_fetcher import AppIconFetcher
            self._app_icons = AppIconFetcher(on_ready=lambda slug: None)
        if self._shortcut_icons is None:
            from polyhost.services.shortcut_fetcher import ShortcutIconFetcher
            # ⚠️ No completion callback on either fetcher, deliberately. The tick
            # re-asks every cycle, so the pass after a resolution picks the
            # answer up on its own -- and a callback would have to race the focus
            # to be correct, since the app it resolved may no longer be the one
            # in front of the user.
            self._shortcut_icons = ShortcutIconFetcher(on_ready=lambda app: None)
        name, identity = handler.focused_app()
        if not name:
            # ⚠️ Silent until 2026-09-17, and that cost a hardware round: with
            # no line here and none from the fetcher (which only speaks once it
            # has RESOLVED something), "no mark appeared" and "this code never
            # ran" look identical in the log. debug_detailed because the tick
            # runs continuously.
            self.log.debug_detailed(
                "No generic overlays: the handler names no focused app "
                "(remote=%s)", handler.is_remote_mapping_entry())
            return False
        # `identity` is set only for a FORWARDED window, where the other machine
        # already resolved it — see AppAwareHandler.focused_app.
        # ⚠️ `pid` is what makes the OS-icon route reachable at all -- see
        # `OverlayHandler.focused_pid`. It is None for a forwarded window,
        # where `identity` is the answer instead.
        # The OS of the machine RUNNING the app, which for a forwarded window
        # is the forwarder's: an OS-qualified shipped mark (`photos.windows`)
        # depends on it, and one app name can mean two programs.
        focused_os = getattr(handler, "focused_os", None)
        os_keys = tuple(os_match_keys(focused_os())) if callable(focused_os) else ()
        mask, slug = self._app_icons.overlay_for(
            name, pid=handler.focused_pid(), identity=identity, os_keys=os_keys)
        if mask is None or not slug:
            slug = None
        # ⚠️ **A FORWARDED window's shortcuts CANNOT be harvested here, and
        # asking anyway is worse than not asking.** The harvest reads the
        # application's accessibility tree through a LOCAL backend -- AT-SPI on
        # Linux, UI Automation on Windows -- and a forwarded app is running on
        # the OTHER machine. So the lookup walks this machine's tree, never
        # finds the app, and reports "the app exposes no accelerators", which is
        # indistinguishable from an app that genuinely has none.
        #
        # Measured from a real log (2026-09-18): a Windows daemon with a Linux
        # forwarder drew `mark 'si:gnometerminal' on ESC, 0 shortcut icon(s)`
        # for a gnome-terminal whose own machine exposes SIXTEEN, every one
        # displayable.
        #
        # So the harvest is RELAYED, exactly as the program mark's identity is:
        # the forwarder harvests its own machine and sends the shortcuts as text
        # (`services.shortcut_relay`), and everything after the harvest still
        # happens here, because only this machine knows the icon catalog, the
        # keycap height and the corner.
        #
        # {source_name: {(modifier_value, keycode): mask}} -- one entry per
        # CONCEPT, shared across every key that concept lands on and across
        # applications, which is what makes Save cost one pool slot board-wide.
        if template_files and not self.poly_settings.get(
                "generic_overlays_fill_shortcuts"):
            # ⚠️ A TEMPLATE covers this app: fill the ESC mark only, and read
            # no shortcuts (`generic_overlays_fill_shortcuts` off; on by default).
            # The rule in `_generic_signature` lets a mark ride with a template
            # and no shortcuts, so ESC keeps the app's logo; what is skipped is
            # the read, which on Chrome took minutes for a handful of page
            # shortcuts (field, 2026-10-15).
            shortcuts = {}
        elif handler.is_remote_mapping_entry():
            remote = getattr(handler, "remote_handler", None)
            relayed = (remote.forwarded_shortcuts(name)
                       if remote is not None else None)
            if relayed is None:
                # ⚠️ NOT `overlays_for(name, harvested=())`. An empty result is
                # cached, so feeding in "has not answered yet" as "found
                # nothing" would pin that answer for the life of the process and
                # the relay would arrive to a cache that no longer asks.
                self._say_no_remote_shortcuts(name)
                shortcuts = {}
            else:
                shortcuts = self._shortcut_icons.overlays_for(
                    name, harvested=relayed)
        else:
            # ⚠️ The SAME pid the OS-icon route took above. Without it the
            # macOS backend harvests whatever NSWorkspace calls frontmost,
            # which is frozen on the fetcher's worker thread -- measured in the
            # field as every app but one reporting a focus race that had not
            # happened (2026-09-21).
            # `title` re-harvests when the window retitles: Kate's menus gain
            # Save/Undo/Copy only once a document opens (shortcut_fetcher).
            # getattr: test doubles and older handlers have no focused_title.
            title_of = getattr(handler, "focused_title", None)
            # `hwnd` makes the Windows harvest read THIS window rather than
            # whatever has focus when the read runs (shortcut_fetcher).
            handle_of = getattr(handler, "focused_handle", None)
            shortcuts = self._shortcut_icons.overlays_for(
                name, pid=handler.focused_pid(),
                title=title_of() if callable(title_of) else None,
                hwnd=handle_of() if callable(handle_of) else None)
        # ⚠️ A PROGRAM INSIDE A TERMINAL (nano, Vim, an AI CLI) covers the keys
        # with its template, and the fill is the TERMINAL's harvested shortcuts,
        # which still work because the terminal reads them first. They are drawn
        # dimmed then, as a browser's own set is under a website, so the keycaps
        # show which program a shortcut belongs to. The same for a forwarded
        # terminal, whose shortcuts were relayed above.
        hosted = getattr(handler, "template_is_hosted", None)
        dim = bool(template_files) and callable(hosted) and hosted() is True
        signature = self._generic_signature(slug, shortcuts, template_files)
        if signature is not None and dim:
            signature = (signature, "dim")
        if signature is None:
            if mask is not None and not shortcuts:
                # ⚠️ The ONE case the detailed line below is not enough for: a
                # mark that RESOLVED and was then discarded by the
                # mark-needs-shortcuts rule. At INFO the log then said only
                # `Program icon for 'terminal': os:Terminal.icns` -- which is
                # the FETCHER reporting a built mask, not anything reaching the
                # keyboard -- and nothing at all about the drop, so a blank
                # keycap looked like the icon having failed rather than having
                # been suppressed on purpose (field, macOS, 2026-09-21).
                self._say_mark_dropped(name, slug)
            # Both halves are normal on the first sighting (the fetches were
            # just queued) and both fetchers report a real miss themselves, so
            # this stays at the detailed level -- it exists to prove the path RAN.
            self.log.debug_detailed(
                "No generic overlays for '%s' yet: mask=%s slug=%s shortcuts=%d "
                "forwarded_identity=%s", name, mask is not None, slug,
                len(shortcuts), identity is not None)
            # ⚠️ NOTHING TO DRAW IS NOT NOTHING TO DO. The previous application's
            # generic set is still mapped on the keycaps, and only a send resets
            # it -- returning here is what left gnome-terminal's 21 shortcut
            # icons up on Calculator and on Videos, both of which relayed none
            # (field, 2026-09-21).
            self._clear_generic_overlays(name, template_files)
            return False
        if signature == self._generic_on_device:
            return True
        return self._send_generic_overlays(name, signature, slug, mask,
                                           shortcuts, template_files, dim=dim)

    def _note_overlay_state(self, enabled):
        """Tell the window handler what the DEVICE is showing, if there is one.

        The handler suppresses a redundant ENABLE/DISABLE against its own
        `overlays_enabled`, and the generic path changes that state without
        going through an `OverlayCommand` -- so every generic send and every
        generic clear has to say so here or the guard is reasoning about a
        board that moved underneath it.

        The None check is INERT on today's paths and kept for the same reason
        `_overlay_cmd_job` keeps its own: every caller reaches here only after
        `tick_window_tracking` found a handler, so a mutation removing it
        escapes the sweep. Noted rather than pinned by a test that could only
        assert a no-op.
        """
        if self.overlay_handler is not None:
            self.overlay_handler.note_overlay_state(enabled)

    def _clear_generic_overlays(self, app, template_files=()):
        """Take a previous application's generic set back off the keycaps.

        ⚠️ **This sends the TEMPLATE FILES, not an empty list, and that is the
        whole subtlety.** `send_overlays_mru` opens with `prepare_for_mru_send()`,
        which resets the firmware's mapping AND clears every use_overlay bit --
        so under `fill_gaps`, where a hand-made template is on the board beside
        the generic icons, clearing with an empty list would blank the template
        too. Re-sending the templates alone is what removes the generic half and
        leaves the hand-made keycaps exactly as their author drew them. With no
        template (the ordinary case) the list is empty and the reset IS the
        clear: nothing is mapped and nothing draws.

        ⚠️ Armed by `_generic_on_device`, so an application that resolves nothing
        costs no HID at all unless something is actually up there. Without that
        guard every tick on an unsupported app -- which is most of macOS and
        every GTK4 < 4.18 application on Linux -- would queue a reset.
        """
        if self._generic_on_device is None:
            return
        previous = self._generic_on_device
        # Forgotten BEFORE the submit, so a tick landing mid-flight does not
        # queue a second clear; the failure path puts it back so the next tick
        # retries rather than leaving stale icons nobody will ever remove.
        self._generic_on_device = None
        self.log.info(
            "Clearing the generic overlays: '%s' resolved nothing to draw%s.",
            app, f" beyond its {len(template_files)} template file(s)"
            if template_files else "")
        self.emit("overlay_activity", {"state": "thinking"})
        self.worker.submit(
            "overlay",
            lambda cancel: self._generic_clear_job(previous, cancel, template_files),
            coalesce_key="overlay",
            on_done=self.emit)

    def _generic_clear_job(self, previous, cancel, template_files=()):
        """Worker-thread half of `_clear_generic_overlays`. Mirrors the send."""
        # The user's "*" set stays up when the generic set comes down.
        files = self._with_star_set(list(template_files))
        try:
            for entry in self.device_mgr.all_entries:
                if cancel.is_set():
                    # Superseded -- by a template send, another application's
                    # generic set, or a DISABLE. Every one of those re-programs
                    # the board and sets the handler state itself, so leaving
                    # both alone here is right: re-arming `_generic_on_device`
                    # would make the superseding set look stale.
                    return
                entry.device.send_overlays_mru(
                    files, entry.cache, cancel, synthetic={})
            self._note_overlay_state(bool(files))
        except Exception as e:
            # ⚠️ NOT `previous`, and not `None` either -- see
            # GENERIC_STATE_UNKNOWN. With two keyboards attached the first can
            # have cleared before the second raised, so `previous` would claim
            # a set that is no longer on the cleared one: returning to that
            # application matches the signature, the send is skipped, and that
            # keyboard stays blank. `None` is what the SEND path uses and is
            # wrong here for the opposite reason -- it is also what arms the
            # clear, so the retry would stop.
            self._generic_on_device = GENERIC_STATE_UNKNOWN
            msg = f"Failed to clear the generic overlays: {e}"
            self.log.warning(msg)
            self.emit("overlay_warning", msg)
        self._wake_after_overlay()

    def _say_no_remote_shortcuts(self, name):
        """Say it once per app, at INFO, because it is not a failure to debug.

        The same level and shape as `ShortcutIconFetcher._say`: this feature
        decides on its own what to draw on ~20 keycaps, so "it drew nothing"
        needs a reason a user can read without developer mode. Bounded by how
        many forwarded applications get focused, not by how long the session
        runs.
        """
        if name in self._told_no_remote_shortcuts:
            return
        self._told_no_remote_shortcuts.add(name)
        self.log.info(
            "No shortcut icons for '%s' yet: it runs on the FORWARDER, so its "
            "shortcuts have to be harvested there and relayed. Either the "
            "answer is still in flight (it arrives on a later report) or that "
            "forwarder predates the relay and will never send them -- the "
            "program mark is unaffected either way.", name)

    def _say_mark_dropped(self, name, slug):
        """Say ONCE per app that a resolved mark was dropped, and why.

        The rule it reports is deliberate: no shortcuts AND no template means no
        send, INCLUDING the mark, because a mark alone reads as "this app has
        icons" and the next glance disproves it. A template's keycaps count as
        those icons, so a templated app keeps its mark (see _generic_signature). But the rule was invisible from the log --
        the only INFO line was the fetcher announcing a mark it had built, so
        the user saw a success and a blank keyboard and nothing joining them.

        Once per app, like `_say_no_remote_shortcuts`: this runs on the window
        tick, so a per-tick line would be thousands for one unsupported app.
        """
        if name in self._told_mark_dropped:
            return
        self._told_mark_dropped.add(name)
        self.log.info(
            "Nothing drawn for '%s': its program mark resolved (%s) but the "
            "app exposes no shortcut icons and no template covers it, and a "
            "mark is not sent on its own "
            "-- it would promise keycaps that are not there. The mark appears "
            "as soon as any shortcut does.", name, slug or "no name")

    @staticmethod
    def _generic_signature(slug, shortcuts, template_files=()):
        """What a send would put on the device, or None when that is nothing.

        ⚠️ `template_files` is part of it because the gap fill sends them, so
        two apps whose generic halves resolve identically -- same mark, same
        shortcuts on the same keys -- but whose templates differ would otherwise
        share a signature, and the second would be reported as already on the
        device while its template was never sent.

        ⚠️ The shortcut half must carry its KEYS and not just its source names.
        Two applications routinely resolve the same concepts -- Save, Copy, Paste
        -- while binding them to different chords, so a name-only signature would
        report the second app as already on the device and its icons would land
        on the first app's keys, or nowhere. The names alone are what the MRU
        cache keys on, and that is correct there for exactly the opposite reason:
        the PIXELS do not depend on the key.
        """
        # The ONE mark exempt from the rule below: PolyHost's own logo on
        # PolyHost's own windows. It is not a claim about another program's
        # shortcuts, and on macOS our Qt windows expose none to the harvest, so
        # under the rule it could never be drawn there (measured 2026-09-23:
        # `mask=True slug=res:polykybd@1 shortcuts=0`, nothing sent).
        from polyhost.services.app_icons import POLYKYBD_SLUG
        # ⚠️ A TEMPLATE counts as the icons the rule asks for. Its keycaps are
        # the promise the mark confirms, so dropping the mark there leaves ESC
        # blank on exactly the apps a template covers -- a template that leaves
        # ESC to the program mark (Chrome, JetBrains) showed no mark at all
        # whenever the harvest found no accelerators (field, CLion, 2026-09-29).
        if not shortcuts and slug != POLYKYBD_SLUG and not (slug and template_files):
            # ⚠️ NO SHORTCUTS AND NO TEMPLATE MEANS NO SEND -- **including the
            # mark**, which is the one case where "what we could resolve" and
            # "what is worth drawing" come apart.
            #
            # The mark alone says only "this app was recognised", and the person
            # reading the board takes it for "this app has icons": it is the
            # confirmation that the rest of the keycaps mean something. Drawn
            # over a board that gained nothing else, it promises what the next
            # glance disproves -- so it is worse than blank, which at least says
            # nothing.
            #
            # ⚠️ The consequence is deliberate and it is LARGE: where the
            # harvest can never answer, the feature is silent. That is all of
            # macOS (no backend built) and every Linux app whose menus live in a
            # hamburger rather than a menu bar. Those are exactly the cases
            # where the mark was standing in for a promise nothing could keep.
            #
            # ⚠️ Also correct for the first tick of an app that DOES have
            # shortcuts: the harvest is asynchronous, so this is "not yet"
            # rather than "never", and the tick that resolves them sends both
            # together. A mark that appears alone and is joined a second later
            # by its icons would read as the board changing its mind.
            return None
        return (slug, tuple(sorted(
            (source, tuple(sorted(keys))) for source, keys in shortcuts.items())),
            tuple(template_files))

    def _send_generic_overlays(self, app, signature, slug, mask, shortcuts,
                               template_files=(), dim=False):
        """Queue the mark and the shortcut icons for every attached device.

        ⚠️ The converters are built HERE, on the caller's thread, and one PER
        DEVICE. `OverlayData` derives its message counts from that device's
        `DeviceSettings`, so a single instance shared between two keyboards
        would report the wrong transfer cost for at least one of them — and
        `send_overlays_mru` runs on the HID worker, which must not be the thread
        that builds them.

        ⚠️ The mark goes FIRST among the SYNTHETIC sources, so it keeps ESC.
        Both are synthetic and `send_overlays_mru` gives an earlier synthetic
        source the key: the mark is the "which application is this" anchor and
        the one keycap that means the same thing in every app, so a shortcut
        concept that happened to land on Escape must not displace it. The loser
        is logged as deferred, like a template deferral.

        ⚠️ And the TEMPLATES go ahead of both, because the precedence in
        `send_overlays_mru` is positional: it is a real source, so it claims its
        (modifier, keycode) pairs into `covered` unconditionally, and every
        synthetic source after it skips them. Put them last and a template with
        a baked `program_icon:` would lose ESC to the mark -- the opposite of
        "the hand-made design always wins".
        """
        from polyhost.device.keys import KeyCode
        from polyhost.device.synthetic_overlay import (
            program_converter, program_name, shortcut_converter)
        built = []
        for entry in self.device_mgr.all_entries:
            sources = []
            if slug:
                converter = program_converter(entry.device.device_settings,
                                              KeyCode.KC_ESCAPE.value, mask)
                if converter is not None:
                    sources.append((program_name(slug), converter))
            for source, keys in sorted(shortcuts.items()):
                converter = shortcut_converter(entry.device.device_settings, keys)
                if converter is not None:
                    # `dim`: the terminal's own shortcuts under a program's
                    # template (see `_maybe_send_generic_overlays`). The mark
                    # stays full strength, and ESC is never dimmed anyway.
                    sources.append((Underlay(source) if dim else source, converter))
            if sources:
                built.append((entry, sources))
        if not built:
            return False
        drawn = sum(len(keys) for keys in shortcuts.values())
        # ⚠️ Say which mode this was. The two differ in what the keycaps end up
        # showing AND in what the send costs, and a log that reads the same for
        # both makes "the template lost a key" and "the fill never ran"
        # indistinguishable -- the failure this whole branch is most likely to
        # produce. The per-key verdicts are `send_overlays_mru`'s `deferred`.
        self.log.info(
            "Generic overlays for '%s': %s, %d shortcut icon(s) on %d key(s) "
            "(%s).",
            app, f"mark '{slug}' on ESC" if slug else "no mark",
            len(shortcuts), drawn,
            f"filling the gaps in {len(template_files)} template file(s)"
            + (", the terminal's shortcuts dimmed under the program's, " if dim else ", ")
            + ("shortcut filling on" if self.poly_settings.get(
                "generic_overlays_fill_shortcuts") else
               "shortcuts not read: generic_overlays_fill_shortcuts is off")
            if template_files else "no template overlay")
        # Recorded BEFORE the send so a tick landing mid-flight does not queue a
        # second copy of the same set; a failed send clears it again.
        self._generic_on_device = signature
        # ⚠️ AND TELL THE HANDLER, or its next DISABLE is swallowed as redundant
        # and the keycaps can never be cleared again. `send_overlays_mru` ends
        # with `enable_overlays()`, so after this the DEVICE is showing overlays
        # -- but the generic path is driven by no `OverlayCommand`, so nothing
        # advanced the handler's `overlays_enabled` and it still reads False.
        # `_is_redundant_overlay_cmd` then drops the DISABLE that leaving this
        # application would otherwise issue. Optimistic here and reverted on a
        # failed send, exactly as `handle_active_window` does for its own
        # commands.
        self._note_overlay_state(True)
        self.emit("overlay_activity", {"state": "thinking"})
        self.worker.submit(
            "overlay",
            lambda cancel: self._generic_overlay_job(built, cancel, template_files),
            coalesce_key="overlay",
            on_done=self.emit)
        return True

    def _generic_overlay_job(self, built, cancel, template_files=()):
        """Worker-thread send of the generic set. Mirrors _overlay_send_job.

        ONE `send_overlays_mru` per device carrying the templates and the
        synthetic sources together -- never two calls. `prepare_for_mru_send()`
        resets the firmware's whole display->pool mapping, so a second call
        replaces the first rather than adding to it, and the template's images
        would be uploaded and then unmapped.
        """
        try:
            for entry, sources in built:
                if cancel.is_set():
                    # Superseded by a real overlay set or another app: forget
                    # what we claimed to have sent, or the set can never be
                    # re-sent for this app.
                    self._generic_on_device = None
                    return
                # The user's "*" set is a real source in front: the generic icons
                # (synthetic) skip the keys it draws, the templates win over it.
                filenames = self._with_star_set(list(template_files)) + [name for name, _ in sources]
                entry.device.send_overlays_mru(
                    filenames, entry.cache, cancel,
                    synthetic=dict(sources))
        except Exception as e:
            self._generic_on_device = None
            # `prepare_for_mru_send()` cleared the firmware's use_overlay bits
            # before anything was mapped, so a send that died partway leaves the
            # keycaps blank whether or not `enable_overlays()` was reached.
            # Re-arm the handler to match, or the DISABLE it would issue next is
            # suppressed against a state that never happened.
            self._note_overlay_state(False)
            msg = f"Failed to send the generic overlays: {e}"
            self.log.warning(msg)
            self.emit("overlay_warning", msg)
        self._wake_after_overlay()
        # Same as `_overlay_send_job`: this send now also carries the
        # templates on a window switch, so it must mark the deaf window too.
        self._last_overlay_activity = time.monotonic()

    def _track_active_os(self, handler):
        """Keep the keyboard's OS in sync with the machine currently driving the
        display: the forwarder's OS while a remote-forwarded window is active, else
        the local OS. This is what makes the OS feature follow a forwarded session
        (the keyboard reflects whichever computer you're working on), and revert to
        the local OS when local window tracking takes back over. Deduped via
        ``_push_os`` so set_os only fires on an actual change."""
        from polyhost.input.unicode_input import get_host_os
        from polyhost.device.command_ids import OsType
        forwarded = None
        rh = getattr(handler, "remote_handler", None)
        if rh is not None and handler.is_remote_mapping_entry():
            forwarded = getattr(rh, "forwarded_os", None)
        # A forwarded UNKNOWN(0)/None means the forwarder didn't report an OS — keep
        # the local OS rather than blanking the keyboard back to auto/unknown.
        desired = get_host_os()
        if isinstance(forwarded, int) and forwarded:
            try:
                desired = OsType(forwarded)
            except ValueError:
                pass  # unknown wire value — fall back to the local OS
        self._push_os(desired)

    def _push_os(self, os):
        """Submit a host-auto OS push to the keyboard, deduped against the last one.

        Accepts an OsType (or int); a no-op when it matches what was last pushed.
        set_os self-gates on protocol v7+, so this is harmless on older firmware."""
        from polyhost.device.command_ids import OsType as _OsType
        value = os.value if isinstance(os, _OsType) else int(os)
        if value == self._last_pushed_os:
            return
        self._last_pushed_os = value
        self.log.info("Pushing OS %s to keyboard.", _OsType(value))
        self.worker.submit("set_os", lambda c, v=value: self.keeb.set_os(v))

    # ------------------------------------------------------------------
    # Unicode input method
    # ------------------------------------------------------------------

    # WinCompose's start time at logon is unknown and machine-dependent
    # ("sometimes it needs a while", field), so rather than guess a cut-off the
    # watch simply never ends: 10 s probes for the first 10 minutes after a
    # connect, then one a minute for as long as the core lives. A TASKLIST spawn
    # is ~50 ms on a background thread, so the steady state is well under a
    # tenth of a percent of one core.
    WINCOMPOSE_FAST_SECONDS = 600   # the boot window, at the short interval
    WINCOMPOSE_FAST_INTERVAL = 10
    WINCOMPOSE_SLOW_INTERVAL = 60

    def _push_unicode_mode(self, mode, persist=True):
        """Submit a unicode-input-method push (HID cmd 20), deduped.

        Device I/O, so it goes on the worker — which means ``submit`` only
        QUEUES it and the result arrives later.

        ``persist=False`` applies the mode in RAM only (firmware protocol 17+),
        for a reading the host is not yet sure of — see
        ``_unicode_mode_is_ambiguous``.

        ⚠️ The mode is recorded as pushed in ``on_done``, only when the keyboard
        reports success. Recording it here would dedupe a push the device never
        took (paused, mid-flash, unplugged), and the settle watcher would then
        skip the retry and exit as soon as it saw WinCompose — leaving the
        keyboard on the wrong mode for the session, which is the very bug this
        watcher exists to fix. ``_queued_unicode_mode`` suppresses a duplicate
        submission while one is in flight and is cleared either way.

        ⚠️ The dedupe is over (mode, persist), not the mode alone: re-asserting
        the SAME mode to make a volatile one stick is the whole point of the
        window closing, and a mode-only dedupe would swallow it."""
        if ((mode, persist) in ((self._last_pushed_unicode_mode,
                                 not self._last_push_was_volatile),
                                (self._queued_unicode_mode,
                                 not self._queued_push_is_volatile))):
            return False
        self._queued_unicode_mode = mode
        self._queued_push_is_volatile = not persist
        self.log.info("Pushing unicode input mode %s to keyboard (%s).", mode.name,
                      "persist" if persist else "volatile")
        self.worker.submit(
            "set_unicode_mode",
            lambda c, m=mode, p=persist: self.keeb.set_unicode_mode(m, persist=p),
            on_done=lambda _name, result, m=mode, p=persist:
                self._unicode_mode_pushed(m, result, p))
        return True

    def _unicode_mode_pushed(self, mode, result, persist=True):
        """HID-worker callback: record the push only if the device took it.

        ``result`` is the job's return value — the device layer's ``(ok, msg)``
        — or the exception the job raised, which the worker catches and stores
        rather than re-raising."""
        if self._queued_unicode_mode == mode:
            self._queued_unicode_mode = None
            self._queued_push_is_volatile = False
        ok = isinstance(result, tuple) and len(result) == 2 and bool(result[0])
        if ok:
            self._last_pushed_unicode_mode = mode
            self._last_push_was_volatile = not persist
        else:
            self.log.warning(
                "Unicode input mode %s was not applied (%r); it will be retried "
                "while the settle watcher is running.", mode.name, result)

    def _unicode_mode_is_ambiguous(self, mode):
        """True while a plain-``Windows`` reading cannot yet be believed.

        Every other reading is a positive observation — wincompose.exe is
        running, or the platform is not Windows at all. A plain ``Windows`` is
        the one that is an ABSENCE, and just after logon "no wincompose.exe" is
        equally consistent with "WinCompose has not finished starting", which is
        the race this whole watcher exists for. Pushing it anyway costs every
        WinCompose user a wrong mode plus a keycap flicker on every single
        logon, and two EEPROM writes, to correct a state the keyboard was
        already in. Waiting costs a keyboard whose stored mode is stale (moved
        machines, or WinCompose uninstalled) up to one window — ONCE, since the
        push at the end of the window persists.

        ⚠️ Measured from the PROCESS start, not from the connect. WinCompose
        races the logon; it does not race a replug three hours later, and
        treating a reconnect as ambiguous would delay the re-assert that exists
        to catch a different keyboard being plugged in."""
        from polyhost.input.unicode_input import InputMethod
        return (sys.platform == "win32" and mode is InputMethod.Windows
                and time.monotonic() - self._started_at < self.WINCOMPOSE_FAST_SECONDS)

    def _unicode_mode_for_keyboard(self, mode):
        """The mode to push for the host's reading ``mode``: MacCompose in place
        of Mac when the keyboard and the event tap can do it.

        MacCompose (firmware protocol 38+) has the keyboard hold F20 instead of
        Option, and the host's event tap types the character, so Unicode works
        with every input source. Plain Mac needs "Unicode Hex Input" selected,
        which the host's language switching deselects. Without the tap (no
        Accessibility grant, no pyobjc) or on older firmware it stays Mac.

        Reads the CACHED protocol, like _apply_unicode_mode: no device I/O here.
        Starting the tap waits at most 0.5 s, once."""
        from polyhost.input.unicode_input import InputMethod
        if (mode is not InputMethod.Mac or sys.platform != "darwin"
                or not protocol_supports(self.keeb.protocol_version, "mac_compose")):
            return mode
        return InputMethod.MacCompose if self._mac_compose.start() else mode

    def _apply_unicode_mode(self, mode):
        """Push ``mode``, letting the ambiguity rule decide whether it is STORED.

        Three outcomes, and the middle one is why the volatile flag exists:

        * unambiguous -> push and persist, as always;
        * ambiguous, firmware protocol 17+ -> push VOLATILE. While WinCompose is
          not running, plain ``Windows`` is genuinely how the keyboard should
          type, so applying it is correct; what would be wrong is *storing* a
          reading that may just mean "WinCompose has not started yet". The
          re-assert once the window closes then persists it, and if WinCompose
          turns up first the keyboard's stored mode was never disturbed
          (``eeprom_update_byte`` skips a write when the value is unchanged, so
          re-asserting the mode it already had costs nothing);
        * ambiguous, older firmware -> HOLD it. There is no way to apply without
          storing, so the choice is between a wrong stored value and a delay,
          and the delay is recoverable.

        Reads the CACHED protocol (``protocol_supports``) rather than
        ``keeb.supports()``, which lazily does device I/O — this runs on the
        settle watcher's own thread, which must never touch the device."""
        mode = self._unicode_mode_for_keyboard(mode)
        if not self._unicode_mode_is_ambiguous(mode):
            return self._push_unicode_mode(mode, persist=True)
        if protocol_supports(self.keeb.protocol_version, "unicode_mode_volatile"):
            return self._push_unicode_mode(mode, persist=False)
        self.log.debug("Holding back the %s unicode mode: the reading is ambiguous "
                       "and this firmware cannot apply one without storing it.",
                       mode.name)
        return False

    def _start_wincompose_settle(self):
        """Re-probe the unicode input method for a bounded window after a connect.

        The mode is otherwise detected exactly once, in the post-connect flow —
        and at logon that lands in a race the host usually loses: autostart brings
        PolyKybdHost up before WinCompose, so ``get_input_method()`` sees no
        wincompose.exe and reports plain ``Windows``. The keyboard is then told to
        type Windows-style Alt+numpad sequences for the rest of the session, which
        cannot produce an emoji. The only existing correction is the tray's
        menu-open probe, which needs the user to open the menu; a headless daemon
        has none at all.

        Windows-only: everywhere else ``get_input_method()`` is a constant
        function of ``sys.platform`` and cannot change under us. Runs on its own
        thread because the probe shells out to TASKLIST (~50 ms), which must not
        sit on the HID worker between the reconnect probe and the console read.
        Runs for the life of the core once started; a later connect only re-opens
        the fast-probe window (see _wincompose_settle_loop)."""
        if sys.platform != "win32":
            return
        with self._wincompose_lock:
            if self._wincompose_shutting_down:
                return   # shutdown() already set the stop Event — see below
            # A reconnect re-opens the boot window: it may be a replug on a
            # machine that has just come up, and the probes are cheap.
            self._wincompose_fast_until = (
                time.monotonic() + self.WINCOMPOSE_FAST_SECONDS)
            if self._wincompose_thread is not None and self._wincompose_thread.is_alive():
                return   # already watching; the deadline above extends it
            self._wincompose_stop.clear()
            self._wincompose_thread = threading.Thread(
                target=self._wincompose_settle_loop, name="poly-wincompose-settle",
                daemon=True)
            self._wincompose_thread.start()

    def _wincompose_settle_loop(self):
        """Watch the unicode input method for the life of the core.

        ⚠️ It deliberately does NOT stop once WinCompose is seen, and has no
        deadline. Stopping there would make the watch one-directional — it would
        catch WinCompose starting late and never notice it being QUIT, which
        leaves the keyboard emitting compose sequences that produce nothing.
        Only the tray's menu-open probe covers that today, and a headless daemon
        has no tray. A deadline would just be another guess at how slow a logon
        can be."""
        from polyhost.input.unicode_input import get_input_method
        while True:
            # Re-read the phase each pass: a reconnect re-opens the boot window.
            interval = (self.WINCOMPOSE_FAST_INTERVAL
                        if time.monotonic() < self._wincompose_fast_until
                        else self.WINCOMPOSE_SLOW_INTERVAL)
            if self._wincompose_stop.wait(interval):
                return
            if not self.poly_settings.get("unicode_send_composition_mode"):
                continue   # re-check: the setting can be turned back on
            if not self.connected:
                # Nothing to push to, and the post-connect flow re-asserts the
                # mode anyway — so a disconnected keyboard is not a reason to
                # log a failed push once a minute.
                continue
            try:
                mode = get_input_method()
            except Exception:
                self.log.debug("WinCompose probe failed", exc_info=True)
                continue
            # Deduped inside _push_unicode_mode over (mode, persist), so a
            # steady state is silent AND the volatile push made during the logon
            # window is re-asserted persistently on the first pass after it closes.
            self._apply_unicode_mode(mode)

    def report_window(self, handle, name, title, os=None, url=None,
                      names=(), icon_key=None, icon=None, shortcuts=None, machine=None):
        """Inject an external active-window report into remote window tracking
        (the ``window.report`` RPC / ``polyctl window report``).

        ``os`` (optional, an OsType value int) is the forwarder's host OS, stored
        on the remote handler so the window-tracking tick can push it to the
        keyboard while the forwarded window is the active overlay driver.

        Mirrors what the cross-machine TCP relay does, but over the control
        socket — a local client (or a future unified transport) can feed the
        daemon's remote window matching without the bespoke TCP. No device I/O
        and no worker needed: it just stores the report; the next
        window-tracking tick applies it if a remote-mapping entry is active.
        ⚠️ This is the ONE sink both RPC entry points reach -- the network
        ``WindowReportServer`` and the control socket -- so a parameter missing
        here is missing from both. ``url`` was accepted and silently dropped
        until 2026-09-17; ``names``/``icon_key``/``icon`` raised TypeError at
        the forwarder, which is the louder half of the same omission.

        ``shortcuts`` is the forwarded app's harvested accelerators, decoded by
        `services.shortcut_relay`. Like ``names``/``icon`` it is resolved on the
        forwarder because it cannot be resolved here -- the application's
        accessibility tree lives on the machine running it.

        Returns the uniform ``(ok, payload)`` the RPC layer unwraps."""
        handler = self.overlay_handler
        if handler is None or getattr(handler, "remote_handler", None) is None:
            return False, "window tracking unavailable"
        ret = handler.remote_handler.report_window(
            handle, name, title, os=os, url=url,
            names=names, icon_key=icon_key, icon=icon, shortcuts=shortcuts)
        payload = {"reported": True}
        # The handler answers "send me the icon" here and nowhere else, so
        # dropping this makes the forwarder's follow-up unreachable and the app
        # mark never appears -- the failure looks like a dead feature, not a
        # lost field.
        if isinstance(ret, dict):
            payload.update(ret)
        # Agents on the forwarder's machine: a queued raise and the 1 s heartbeat
        # ride this reply, the only channel that reaches the forwarder.
        if machine and getattr(self, "_agent_remote_raises", None) is not None:
            payload.update(self.agent_relay_for(str(machine)[:64]))
        return True, payload

    def submit_overlay_cmd(self, cmd):
        """Queue an enable/disable of overlays (coalesces with sends). Without a
        window handler a DISABLE forgets the remembered send at once (a later set
        change must not show it again) and is tried again until the keyboard
        confirms it."""
        if cmd == OverlayCommand.DISABLE and self._headless():
            with self._pending_mapping_lock:
                self._headless_sent = None
                self._headless_retry_at = None
                gen = getattr(self, "_headless_gen", 0)
                self.worker.submit("overlay", lambda c: self._overlay_cmd_job(
                    cmd, c, None, "disable", gen), coalesce_key="overlay")
            return
        self.worker.submit("overlay", lambda c, cmd=cmd: self._overlay_cmd_job(cmd, c),
                           coalesce_key="overlay")

    def _overlay_send_job(self, files, cancel, rec=None):
        """Worker-thread overlay send. Reset/enable that accompany a send stay
        inside this job so ordering is preserved, and the cancel event is
        forwarded through."""
        try:
            # MRU is the only overlay path. The old direct path never programmed
            # overlay_map[] — it relied on the firmware's identity mapping, which
            # now covers only the first NUM_OVERLAY_SLOTS (600) of the 810 flat
            # (slot, variant) indices, so the high modifier variants would all
            # fold onto pool slot 0. Mapping is therefore mandatory, and the
            # per-device toggles that used to select between the two are gone.
            if rec is not None and getattr(self, "_headless_sent", None) is not rec:
                # Headless, and the record this send was queued for is gone: a
                # disable or reset ran ahead of it (run_sync jumps the queue), or a
                # newer send replaced it. It must not turn the overlays on again.
                return
            ok = True
            for entry in self.device_mgr.all_entries:
                if cancel.is_set():
                    return
                if entry.device.send_overlays_mru(self._with_star_set(files), entry.cache,
                                                  cancel) is False:
                    ok = False
            if cancel.is_set():
                return
            if rec is not None:
                self._note_headless_result(ok, rec, "refresh")
        except Exception as e:
            if rec is not None:
                self._note_headless_result(False, rec, "refresh")
            msg = f"Failed to send overlays '{files}': {e}"
            self.log.warning(msg)
            # Runs on the worker thread — clients marshal this to their own
            # loop (the Qt client shows a tray warning).
            self.emit("overlay_warning", msg)

        self._wake_after_overlay()
        # The send + enable just bridged data to the slave; mark the deaf window
        # so the next reconnect probe skips it (avoids the EMPTY REPLY).
        self._last_overlay_activity = time.monotonic()

    def _overlay_cmd_job(self, cmd, cancel, rec=None, retry=None, gen=None):
        """Worker-thread enable/disable of overlays on every device entry.

        On a confirmed device-call FAILURE, re-arm the window handler (revert
        its optimistic overlays_enabled) so the next poll re-issues the command
        instead of the handler's redundant-command guard suppressing the retry —
        a failed DISABLE must not leave the keyboard showing overlays while the
        host believes they are off (and vice-versa). Success advances the state
        the handler already set, so nothing to do."""
        if gen is not None:
            with self._pending_mapping_lock:
                if getattr(self, "_headless_gen", 0) != gen:
                    return      # a send or a confirmed ENABLE came after it was queued
        ok = True
        for entry in self.device_mgr.all_entries:
            if cancel.is_set():
                return
            # A device call can RAISE (e.g. an HID write on a disconnected
            # handle), not just return (False, …). Treat a raise as a failed
            # result and keep going so every entry is attempted and the re-arm
            # below still runs — otherwise the exception would escape the job
            # before note_overlay_state() and the retry would be suppressed.
            try:
                if cmd == OverlayCommand.DISABLE:
                    res = entry.device.disable_overlays()
                elif cmd == OverlayCommand.ENABLE:
                    res = entry.device.enable_overlays()
                else:
                    continue
                if not (res is None or res[0]):
                    ok = False
            except Exception as e:
                self.log.warning("Overlay %s failed: %s", cmd, e)
                ok = False
        if not ok and self.overlay_handler is not None:
            # Revert to the pre-command state (failed DISABLE -> "enabled",
            # failed ENABLE -> "disabled") so the next tick retries.
            self.overlay_handler.note_overlay_state(cmd == OverlayCommand.DISABLE)
        if retry is not None:
            # Headless DISABLE: a failed one is tried again while `rec` is current.
            self._note_headless_result(ok, rec, retry)
        elif cmd == OverlayCommand.ENABLE and ok and self._headless():
            self._cancel_headless_disable_retry()
        # enable/disable force-syncs state to the slave too — same deaf window.
        self._last_overlay_activity = time.monotonic()

    # ------------------------------------------------------------------
    # Worker periodics: reconnect probe, console/serial reads, brightness
    # ------------------------------------------------------------------

    def _reconnect_periodic(self, cancel):
        """Worker periodic (1 s): probe the device, publish the snapshot to
        observers. Skipped automatically while suspended."""
        snapshot = self._reconnect_probe(cancel)
        if snapshot is not None:
            # Headless: no GUI calls apply_reconnect, so the core applies its
            # own snapshot (settles state + runs post-connect, emits
            # status_changed). The Qt client applies it itself and leaves the
            # flag False, so this never double-applies.
            if self.apply_reconnect_in_core:
                try:
                    self.apply_reconnect(snapshot)
                except Exception:
                    # Never let an apply failure swallow the reconnect event —
                    # subscribers (e.g. ControlServer's fan-out to polyctl
                    # watch) must still see it.
                    self.log.exception("apply_reconnect failed in core periodic")
            self.emit("reconnect", snapshot)

    def _reconnect_probe(self, cancel):
        """Runs on the WORKER thread. Performs all device I/O for a reconnect
        and returns a plain dict snapshot (or None to publish nothing) — no
        UI access.

        Only re-queries version/lang info when the probed connectivity differs
        from the last applied state (read atomically under the GIL)."""
        # Skip the probe inside the post-send deaf window: while we still think
        # we're connected and an overlay/MRU send just bridged to the slave, the
        # GET_ID would get an EMPTY REPLY. Publishing nothing leaves state and
        # the fail-streak untouched; the next cycle (window lapsed) probes for
        # real, and a genuine disconnect is caught then since sends have stopped.
        if (self.last_applied_connected
                and time.monotonic() - self._last_overlay_activity
                < OVERLAY_PROBE_COOLDOWN_S):
            return None
        connected_now = False
        present_now = False
        response = ""
        if self.keeb.hid is not None:
            # Flush replies that arrived after their command gave up waiting
            # (the keyboard answers late while it syncs a large overlay
            # transfer to the slave half) — otherwise they get misread as the
            # replies to this probe's queries.
            self.keeb.hid.drain_replies(timeout_ms=2)
        if self.keeb.connect():
            # connect() succeeding (GET_ID answered / interface re-opened)
            # already proves a flashable device is present, even if the
            # GET_LANG probe below fails on a busy keyboard.
            present_now = True
            connected_now, response = self.keeb.query_current_lang()

        # Debounce: a busy keyboard misses probes without being disconnected.
        publish, self._probe_fail_streak = decide_probe_publish(
            connected_now, self.last_applied_connected, self._probe_fail_streak)
        if not publish:
            return None

        snapshot = {
            "connected_now": connected_now,
            "device_present": present_now,
            "lang": response,
            "state_changed": connected_now != self.last_applied_connected,
            # Popped on every successful probe: the firmware sets the fresh-boot
            # marker on any reboot, including ones too fast for the host to see a
            # disconnect (watchdog reset, firmware apply). Consuming it only on
            # connectivity changes would leave a stale MRU cache. Not popped on a
            # failed probe so the marker survives until a probe that gets applied.
            "fresh_boot": self.keeb.pop_fresh_boot() if connected_now else False,
        }
        # ⚠️ A FRESH BOOT must re-read the version block even when connectivity
        # never appeared to change. A firmware apply reboots the keyboard INSIDE
        # the flash's own suspend/long-job window, so the probe never observes a
        # disconnect: connected before, connected after, state_changed False.
        # Returning here left `keeb.protocol_version` at its PRE-FLASH value, so
        # everything computed from it -- per-feature capabilities, the
        # newer-firmware decision, the editor's feature gates -- kept describing
        # the firmware that had just been replaced, until the app was restarted.
        # The marker is popped once per keyboard boot, so this costs one extra
        # version+lang query per reboot and nothing in steady state.
        # Bulk pipe (optional second channel): probed on a fresh connect (below,
        # after the version block), and re-probed on the next few steady-state
        # probes while HID only, because on Linux the tty node can appear after
        # the hidraw node. A port that is absent, busy or mute is "hid"; see
        # device/bulk_pipe.py. This runs BEFORE the steady-state return so the
        # retries happen and every published snapshot names the transport: the
        # tray reads it from each one, and a snapshot without the key would
        # clear the mark one second after connect.
        if not connected_now:
            self.keeb.forget_bulk_pipe()
        elif self._hid_link_forced():
            self.keeb.use_hid_only()
        elif snapshot["state_changed"] or snapshot["fresh_boot"]:
            self.keeb.forget_bulk_pipe()
            self._pipe_probes_left = PIPE_PROBE_RETRIES
        elif (self.keeb.get_transport() != bulk_pipe.TRANSPORT_PIPE
              and self._pipe_probes_left > 0):
            self._pipe_probes_left -= 1
            self.keeb.probe_bulk_pipe()
        snapshot["transport"] = self.keeb.get_transport()
        snapshot["link_rate_mbps"] = self.keeb.get_link_rate_mbps()
        # Only a steady-state probe may release a held check. A reboot or a
        # connectivity change drops it instead: the connect that follows reads
        # the new firmware's version first, and queues its own check only when
        # it is compatible (a newer firmware may be held in safe mode).
        steady = (connected_now and not snapshot["state_changed"]
                  and not snapshot["fresh_boot"])
        self._release_held_fontpack_check(steady)
        self._recheck_fontpack_on_generation(steady)
        self._recheck_hw_ids(steady)
        if not snapshot["state_changed"] and not snapshot["fresh_boot"]:
            return snapshot

        if not connected_now:
            # Going disconnected: do NOT query version/languages — stale late
            # replies from the failed probe can make query_version_info
            # "succeed" and fake a fresh connect (cache reset + full overlay
            # resend) against a device that just failed to answer GET_LANG.
            snapshot.update({
                "version_ok": False,
                "version_msg": "Could not read reply from PolyKybd",
                "kb_version": None, "kb_proto": None, "kb_sw_version": None,
                "name": None, "hw_version": None,
                "lang_list": None, "current_lang": None,
            })
            return snapshot

        version_ok, version_msg = self.keeb.query_version_info()
        snapshot["transport"] = (self.keeb.use_hid_only() if self._hid_link_forced()
                                 else self.keeb.probe_bulk_pipe())
        snapshot["link_rate_mbps"] = self.keeb.get_link_rate_mbps()
        snapshot.update({
            "version_ok": version_ok,
            "version_msg": version_msg,
            "kb_version": self.keeb.get_sw_version(),
            "kb_proto": self.keeb.get_protocol_version(),
            "kb_sw_version": self.keeb.get_sw_version_number(),
            "name": self.keeb.get_name(),
            "hw_version": self.keeb.get_hw_version(),
        })
        # Enumerate languages for the menu rebuild (apply consumes the list).
        if version_ok or self.ignore_version:
            enum_ok, _ = self.keeb.enumerate_lang()
            snapshot["lang_list"] = self.keeb.get_lang_list() if enum_ok else None
            snapshot["current_lang"] = self.keeb.get_current_lang() if enum_ok else None
        else:
            snapshot["lang_list"] = None
            snapshot["current_lang"] = None
        return snapshot

    def apply_reconnect(self, snapshot):
        """Apply a probe snapshot: the OPERATIONAL half of the reconnect.

        Updates core connection state, runs the version/protocol decision
        tree, and on a fresh compatible connect performs the post-connect
        work (unicode mode push, cache resets, window-handler resend).
        Returns an ``applied`` dict the calling client renders from (status
        text/icon, menu rebuild, OS-language switch); the same data is
        emitted as a ``status_changed`` event for passive observers.

        Thread-agnostic: no UI access; device work goes through worker jobs.
        """
        if self.paused:
            return None
        connected_now = snapshot["connected_now"]
        # Presence (= flashable) comes from the probe's connect()/GET_ID, not
        # from the GET_LANG result: a keyboard that answers GET_ID but misses
        # the language probe (busy syncing the slave half) and one that fails
        # the protocol/version check below must both keep firmware actions
        # available. Fall back to connected_now for snapshots without the key.
        self.device_present = snapshot.get("device_present", connected_now)

        applied = {
            "state_changed": snapshot["state_changed"],
            "connected_now": connected_now,
            "lang": snapshot["lang"],
            "decision": None,
            "do_overlay_reset": False,
            "fresh_boot": False,
        }
        caches_reset = False

        # `fresh_boot` joins `state_changed` here for the reboot-with-no-observed-
        # disconnect case above. Note the block below already MEANT to cover it --
        # its first comment says "e.g. after a firmware flash" -- but sat behind a
        # guard a firmware flash cannot satisfy, and read `kb_proto` which the
        # probe only fills in when it gets this far.
        if snapshot["state_changed"] or snapshot["fresh_boot"]:
            # Forget a remembered newer-firmware choice if the device's protocol
            # changed (e.g. after a firmware flash) so the user is asked again for
            # the new firmware rather than silently reusing the old decision.
            if (self._newer_fw_policy_proto is not None
                    and snapshot.get("kb_proto") != self._newer_fw_policy_proto):
                self._newer_fw_policy = None
                self._newer_fw_policy_proto = None
            if not connected_now and getattr(self, "_keycap_face", None) is not None:
                # What the keyboard shows is unknown from here on.
                self._keycap_face.note_disconnected()
                self._keycap_face_sent = _NOT_SENT
            decision = decide_reconnect_apply(
                snapshot, __protocol__, __version__, self.ignore_version,
                min_supported=MIN_SUPPORTED_PROTOCOL,
                newer_fw_policy=self._newer_fw_policy)
            applied["decision"] = decision
            self.safe_mode = decision.get("safe_mode", False)
            if connected_now:
                # Before self.connected is set: the telemetry snapshot must never
                # pair this connection with the previous keyboard's IDs.
                self._start_hw_id_reads()

            # Mirror the original warning logs.
            if not snapshot["version_ok"] and self.ignore_version:
                self.log.warning(
                    "FW version string could not be parsed (%s) — continuing via --ignore-version",
                    snapshot["version_msg"])
            if "version_warning" in decision:
                expected, kb_version = decision["version_warning"]
                self.log.warning("Warning! Version mismatch, expected '%s', got '%s'.",
                                 expected, kb_version)
            if "ignore_bypass_msg" in decision:
                self.log.warning("Version/protocol mismatch bypassed via --ignore-version: %s",
                                 decision["ignore_bypass_msg"])

            self.connected = decision["connected"]
            # Census counters: a fresh connect vs losing one already-connected
            # keyboard. The flap count is the one number that would actually
            # tell us a tester's link is unhealthy without asking them.
            if connected_now:
                self.telemetry.note("connects")
                self._submit_hw_id_read()
            else:
                self.telemetry.note("reconnect_flaps")
            if snapshot["version_ok"] or self.ignore_version:
                self.kb_sw_version = snapshot["kb_sw_version"]

            if decision["do_post_connect"]:
                if connected_now and self.poly_settings.get("unicode_send_composition_mode"):
                    from polyhost.input.unicode_input import get_input_method
                    # Force the push (last_pushed reset) so a reconnect always
                    # re-asserts — this may be a different keyboard, or one whose
                    # EEPROM was reset since. Same idiom as _push_os below.
                    self._last_pushed_unicode_mode = None
                    self._queued_unicode_mode = None
                    # Armed FIRST: at logon this detection races WinCompose's own
                    # autostart and usually loses, and the watcher is what corrects it.
                    self._start_wincompose_settle()
                    self._apply_unicode_mode(get_input_method())
                if connected_now:
                    # Push the host OS (independent of the unicode mode). The keyboard
                    # applies it only in auto mode (a manual pin / Android wins), and
                    # set_os self-gates on protocol v7+, so this is a no-op on older
                    # firmware. Re-asserted on every connect — host wins when present.
                    # Force the push (last_pushed reset) so a reconnect always re-syncs.
                    from polyhost.input.unicode_input import get_host_os
                    self._last_pushed_os = None
                    self._push_os(get_host_os())
                self.device_mgr.reset_all_caches()
                caches_reset = True
                # The agent keys live in the keyboard's RAM only: send them again.
                # (getattr: a test fixture may build the core without __init__.)
                if getattr(self, "_agent_keys", None) is not None:
                    self._agent_keys.forget_device()
                # ⚠️ The MRU cache is now empty and the keyboard's pool is about
                # to be cleared, so whatever generic overlays we believed were on
                # the device are NOT. Without this the dedupe kept claiming they
                # were and the tick never re-sent them: the mark and every
                # shortcut icon stayed missing until the user switched
                # application. Latent since the mark shipped.
                self._generic_on_device = None
                self._headless_sent = None      # the keyboard's pool is cleared
                self._headless_retry_at = None
                if self.overlay_handler is not None:
                    self.overlay_handler.force_resend()
                self.needs_overlay_reset = True
                self.log.info("Connected: active window resend queued.")
                # A face left from a host that stopped while an application's
                # face was on goes back first; the next tick then applies the
                # focused application's face again, if it has one.
                # The restore is queued BEFORE the marker is reset, so a tick in
                # between cannot queue the application's face ahead of it.
                if getattr(self, "_keycap_face", None) is not None:
                    self.worker.submit("keycap_face_restore",
                                       lambda c: self._keycap_face.restore(self.keeb))
                    self._keycap_face_sent = _NOT_SENT
                # Re-assert the host's brightness mode on the freshly-connected
                # keyboard (its auto mode is RAM-only and defaults off on boot):
                # engage daylight-auto + push the current value, or send AUTO_OFF
                # so it uses its stored manual brightness. Queued on the worker.
                self.refresh_daylight_brightness()
                # Auto-flash the bundled font pack if the keyboard's is missing
                # or older (queued on the worker; self-terminating — see below).
                # Gated on the font-pack capability (v6+ reports bundle versions in
                # GET_ID): older firmware can't tell us what it has, so we must not
                # blindly mass-flash it now that we connect across protocols.
                if self.keeb.supports("fontpack"):
                    self._maybe_auto_flash_fontpack()

        # The applying client owns the applied-connection state the worker reads.
        self.last_applied_connected = self.connected

        if not connected_now:
            self.log.warning("Reconnect failed: '%s'",
                             snapshot["lang"] if snapshot["lang"] else "NO RESPONSE")

        if self.connected:
            # ⚠️ A FRESH BOOT clears the keyboard too, not only a state change.
            # The marker can reach the host AFTER a connect that already filled
            # the pool: on 2026-10-08 a firmware apply rebooted the keyboard, the
            # 13:53:58 reconnect cleared it and uploaded ~110 images, and the
            # marker arrived at 13:54:02. Resetting only the host cache then made
            # every one of those slots read as clean, so the next ROI upload
            # (OverlayMRUCache.slot_is_clean) left the old image around the new
            # one on the ESC keycap. One extra report per keyboard boot.
            #
            # Independent of state_changed: a fast reboot (no observed
            # disconnect) still must invalidate the host-side MRU cache.
            # Post-connect already does it on the paths where it runs, so this
            # is the fallback for the ones where it does not (a reboot into
            # firmware this host refuses, or into safe mode) -- not a second
            # reset on top of it.
            fresh_boot = bool(snapshot.get("fresh_boot"))
            if fresh_boot and not caches_reset:
                self.device_mgr.reset_all_caches()
                self.needs_overlay_reset = True
            if (snapshot["state_changed"] or fresh_boot) and self.needs_overlay_reset:
                self.needs_overlay_reset = False
                applied["do_overlay_reset"] = True
                # We just reset our OWN MRU cache (reset_all_caches above) to
                # empty, but the keyboard kept whatever pool it had — a fresh
                # host process (or daemon restart) connects to a keyboard that
                # never rebooted, so its overlay pool is still populated. Unless
                # we clear it, the empty host cache and the stale keyboard pool
                # are desynced and a later cache-hit ("0 upload") send maps
                # display positions onto slots the new session never wrote —
                # icons from a previous app/session bleed through.
                #
                # The GUI consumes do_overlay_reset and calls core.reset_overlays()
                # itself. Headless (apply_reconnect_in_core) ignores the returned
                # `applied`, so nothing cleared the keyboard there. Do it now —
                # we're on the worker thread, so call the device directly
                # (reset_overlays() would worker.run_sync and deadlock the worker
                # on itself).
                if self.apply_reconnect_in_core:
                    try:
                        self.keeb.reset_overlays_and_usage()
                        self.log.info("Connected: keyboard overlay state cleared.")
                    except Exception as e:
                        self.log.warning("Connect-time overlay reset failed: %s", e)
            if fresh_boot:
                self.log.info("Firmware restart detected — overlay MRU cache reset.")
                applied["fresh_boot"] = True
                # Ask the keyboard itself whether the boot before this one crashed.
                # Keyed on the fresh-boot marker, not on a connect: see
                # _arm_crash_autocheck for why that makes it "new crashes only".
                if self.keeb.supports("crash_record"):
                    self._arm_crash_autocheck()
                # The boot-loop diagnostic waits on exactly this: the keyboard came
                # back from a reboot (the GET_ID marker, not a reconnect, which a
                # fast reboot may never show as a disconnect).
                self._boot_seen.set()

        self.emit("status_changed", {
            "connected": self.connected,
            "device_present": self.device_present,
            "paused": self.paused,
            "state_changed": snapshot["state_changed"],
            "text": (applied["decision"] or {}).get("text"),
            "icon": (applied["decision"] or {}).get("icon"),
            "lang": snapshot["lang"],
            # Carry the device protocol + per-feature capabilities so a --connect
            # client can gate feature menus the same way the in-process app does
            # (the steady-state event, unlike status.get, otherwise omits them).
            "protocol": self.keeb.get_protocol_version(),
            "capabilities": self._reported_capabilities(),
            # ⚠️ The device identity, on every event. A client seeds these from
            # status.get once, at start; without them here a firmware update
            # never reached the client's cache, so its update check compared the
            # PRE-flash version with the latest release and offered the update
            # just installed, again and again, until the tray app restarted.
            "name": self.keeb.get_name(),
            "fw_version": self.keeb.get_sw_version(),
            "hw_version": self.keeb.get_hw_version(),
            # Newer-firmware safe mode + whether the user still needs to be
            # prompted (drives the client's newer-firmware dialog off the status
            # seam — no separate event needed, and a late-attaching client sees it).
            "safe_mode": self.safe_mode,
            "newer_fw_pending": bool(
                (applied["decision"] or {}).get("newer_fw_pending")),
            # Which channel the host has to the keyboard: "pipe" (bulk pipe
            # found and answering), "hid" (raw HID only), None while
            # disconnected. The tray colours its mark by it.
            "transport": self.keeb.get_transport(),
            "link_rate_mbps": self.keeb.get_link_rate_mbps(),
        })
        return applied

    def _reported_capabilities(self):
        """Per-feature capabilities as reported to clients. In safe mode every
        gated feature reads False so the UI (feature submenus, glyph-reset button,
        `polyctl status`) disables them with no extra mode-specific code."""
        caps = self.keeb.capabilities()
        if self.safe_mode:
            return {k: False for k in caps}
        return caps

    def _console_periodic(self, cancel):
        """Worker periodic (250 ms): read serial + console; publish."""
        kb_serial = self.keeb.read_serial()
        kb_log = self.keeb.get_console_output()
        if kb_serial or kb_log:
            self.emit("console", (kb_serial, kb_log))
        if kb_log:
            # getattr: a test fixture may build the core without __init__.
            agent_keys = getattr(self, "_agent_keys", None)
            if agent_keys is not None:
                agent_keys.note_console(kb_log)
            self._scan_console_for_crashes(kb_log)
            self._scan_console_for_problems(kb_log)

    def _scan_console_for_crashes(self, chunk):
        """Watch the console stream for the firmware's crash line and alert once.

        The keyboard prints `crash: side=… kind=…` with its boot banner when the
        previous run ended in a fault or a watchdog timeout (and again, as
        `side=slave`, for the other half). Reading the log by hand is how it would
        otherwise be found — so it is surfaced as an event the tray turns into a
        dialog and `polyctl watch` prints. The scanner reassembles report-sized
        fragments into lines and dedupes the banner's own re-emits."""
        try:
            records = self._crash_scanner.feed(chunk)
        except Exception:  # noqa: BLE001 — a scanner bug must not kill the console read
            self.log.warning("Crash-record scan failed", exc_info=True)
            return
        for rec in records:
            self.log.warning("Keyboard firmware crash record: %s", rec.line)
            self.emit("crash_detected", rec.to_dict())

    # When each half is asked, in seconds after the boot is seen. The master's read
    # is retried because right after a boot the worker is busy with the overlay
    # resend and the keyboard can be deaf for hundreds of ms after a large transfer;
    # a failed read with no retry would lose the very crash this exists to report.
    # The slave is asked again because the master pulls the slave's record over the
    # split link once per link-up (three tries, 2 s apart), so a read in the first
    # second usually finds nothing there yet.
    CRASH_MASTER_RECHECK_S = (0.0, 4.0, 10.0)
    CRASH_SLAVE_RECHECK_S = (0.0, 8.0, 20.0)

    def _arm_crash_autocheck(self):
        """Queue cmd 39 reads of both halves after the host sees a keyboard boot.

        ⚠️ The crash dialog used to be raised ONLY by the console line, which is
        lossy: the firmware prints it with the boot banner and a few re-emits in
        the first ~30 s, and after a watchdog reset the keyboard re-enumerates
        while the host's probe is still debouncing. A recovered boot stall at
        "63%, 4 / 4" (fw 1.3.2, phase 1:0x16e1, 2026-10-02) was archived on the
        keyboard and never reported. The record itself is durable, so read it.
        Only a FRESH record (from the boot before this one) raises the alert;
        older ones are history for `polyctl crash show`. The scanner's dedupe
        covers both sources, so a crash the console also delivered alerts once.

        ⚠️ New crashes only, which is why this is armed on the GET_ID fresh-boot
        marker and not on every connect. A record stays fresh for the WHOLE keyboard
        boot, so a connect-time read would re-alert the same crash after a host
        restart, a pause/resume or a sleep/wake. The firmware clears the marker on
        the first GET_ID after it boots, so exactly one host connect per keyboard
        boot sees it. The scanner's per-process dedupe cannot do that job alone: it
        does not survive a restart, and two stalls at the same breadcrumb produce
        byte-identical records."""
        now = time.monotonic()
        checks = ([(now + d, 0) for d in self.CRASH_MASTER_RECHECK_S]
                  + [(now + d, 1) for d in self.CRASH_SLAVE_RECHECK_S])
        with self._crash_checks_lock:
            self._crash_checks = checks

    def _crash_autocheck_periodic(self, cancel):
        """Worker periodic (1 s): run whichever queued crash-record reads are due.

        Nothing is dropped while the keyboard is away: a due read waits for the
        next tick that finds it connected, because no new boot marker will arrive
        to re-arm a read that a brief pause or flap threw away."""
        if not self.connected or self.paused:
            return
        now = time.monotonic()
        with self._crash_checks_lock:
            due = sorted({w for t, w in self._crash_checks if t <= now})
        for which in due:
            if cancel.is_set():
                return
            with self._crash_checks_lock:
                # Consume only what is due for this half; a later re-check stays.
                self._crash_checks = [(t, w) for t, w in self._crash_checks
                                      if w != which or t > now]
            if self._crash_autocheck_one(which):
                with self._crash_checks_lock:
                    self._crash_checks = [(t, w) for t, w in self._crash_checks
                                          if w != which]

    def _crash_autocheck_one(self, which):
        """One cmd 39 read; True when this half needs no further re-check.

        The master is done on any answer. The slave is done only once a record
        arrives, since an empty answer may mean the master has not pulled it yet."""
        try:
            ok, payload = self.keeb.get_crash_record(which)
        except Exception:  # noqa: BLE001 — a failed read must not kill the periodic
            self.log.debug("Connect-time crash record read failed", exc_info=True)
            return False
        if not ok:
            return False
        if not payload:
            return which == 0
        rec = CrashRecord.from_dict(payload)
        if rec.fresh and self._crash_scanner.note(rec):
            self.log.warning("Keyboard firmware crash record (read over HID): %s", rec.key())
            self.emit("crash_detected", rec.to_dict())
        return True

    def _problem_setting(self, key, default):
        try:
            return self.poly_settings.get(key)
        except Exception:  # noqa: BLE001 — a settings file without the key yet
            return default

    def _scan_console_for_problems(self, chunk):
        """Match whole console lines against the known-bad patterns.

        The scanner always runs so its line buffer stays in step with the stream;
        the switch decides only whether a match is reported."""
        scanner = getattr(self, "_problem_scanner", None)
        if scanner is None:
            return
        try:
            found = scanner.feed(chunk, self._problem_setting(
                "problem_scan_level", problem_scan.LEVEL_ERRORS))
        except Exception:  # noqa: BLE001 — a scanner bug must not kill the console read
            self.log.debug("Problem scan failed", exc_info=True)
            return
        if found and self._problem_setting("problem_scan_keyboard_console", True):
            for prob in found:
                self._report_problem(prob)

    def _report_problem(self, prob):
        """Publish one problem. Called from the console scan and from the log
        handler (on whatever thread logged), so it only emits."""
        self.emit("problem_detected", prob.to_dict())

    # HID SET_BRIGHTNESS flag bits — mirror firmware base/com.h (protocol >= 5).
    # On older firmware the flags byte is ignored (plain persisted set), so we
    # only send flags when the device advertises support.
    _BR_FLAG_VOLATILE = 1 << 0   # daylight value: applied only in auto mode, never persisted
    _BR_FLAG_AUTO_ON  = 1 << 1   # engage host-driven (auto) brightness
    _BR_FLAG_AUTO_OFF = 1 << 2   # leave auto mode, revert to the keyboard's stored manual level
    _BRIGHTNESS_FLAGS_PROTOCOL = 5

    def _brightness_flags_supported(self):
        return (self.keeb.get_protocol_version() or 0) >= self._BRIGHTNESS_FLAGS_PROTOCOL

    def _compute_daylight_value(self):
        """Map the current daylight irradiance to a device value (2..50),
        applying the perceptual gamma. The keycap OLEDs are driven near the
        bottom of their contrast range (firmware caps at 49/50 for current/
        burn-in), where perceived brightness ~ luminance^(1/3), so a linear
        value feels uneven; gamma>1 evens out the perceived steps (1.0 = the
        old linear behaviour). Endpoints (0->2, 1->50) are preserved."""
        min_val = self.poly_settings.get("irradiance_min")
        max_val = self.poly_settings.get("irradiance_max")
        prescaler = self.poly_settings.get("irradiance_prescaler")
        brightness = self.sunlight.get_brightness_now(min_val, max_val, prescaler)
        gamma = self.poly_settings.get("brightness_gamma")
        if gamma and gamma > 0:
            brightness = brightness ** gamma
        return 2 + brightness * 48

    def _brightness_periodic(self, cancel):
        """Worker periodic (10 min): daylight-dependent brightness incl. the
        network lookups — kept entirely off any client thread. Sends a VOLATILE
        update only (never AUTO_ON): if the user has taken manual control on the
        keyboard the firmware ignores it, so a background tick can't override a
        deliberate choice. Engaging auto is a deliberate act (see _engage)."""
        # Skip while disconnected: there is no keyboard to set, and the compute
        # step does live network lookups (irradiance/location) that would run
        # for nothing on the 10-min tick.
        if not self.connected:
            return
        if self.poly_settings.get("brightness_set_daylight_dependent"):
            val = self._compute_daylight_value()
            flags = self._BR_FLAG_VOLATILE if self._brightness_flags_supported() else 0
            if _accepted(self.keeb.set_brightness(val, flags)):
                self._note_brightness(val, daylight=True)

    def _dark_wake_periodic(self, _cancel=None, *, now=None, mono=None, display_asleep=None):
        """Worker periodic (1 s, macOS): turn the keyboard displays off when the
        system wakes with the display asleep, and back on when the display wakes.
        ``now``, ``mono`` and ``display_asleep`` are for tests."""
        if now is None:
            now, mono = time.time(), time.monotonic()
        if display_asleep is None:
            display_asleep = dark_wake.main_display_asleep()
        action = self._dark_wake.tick(now, display_asleep, mono)
        if (action is None or not self.connected or self.safe_mode
                or not self.keeb.supports("turn_off")):
            return
        if action == dark_wake.OFF:
            self.log.info("The system woke with the display asleep (a macOS DarkWake): "
                          "turning the keyboard displays off.")
            result = self.keeb.turn_off_now()
            refused = isinstance(result, tuple) and result[1:] == (TURN_OFF_REFUSED,)
            if refused:
                self.log.info("The keyboard kept its displays on: %s.", TURN_OFF_REFUSED)
            self._dark_wake.sent(action, _accepted(result), refused=refused)
            return
        self.log.info("The display woke: waking the keyboard displays.")
        self._dark_wake.sent(action, _acked(self.keeb.set_idle(False)))

    def _wake_after_overlay(self):
        """The `set_idle(False)` every overlay send ends in, except while the
        DarkWake guard keeps the keyboard off: a resend after the wake's reconnect
        would otherwise light the keycaps again with the display still asleep."""
        guard = getattr(self, "_dark_wake", None)   # absent on a core built without __init__
        if guard is not None and guard.holds_off:
            return
        self.keeb.set_idle(False)

    def _engage_brightness(self, cancel):
        """Deliberate (re-)assert of the host's brightness mode — runs on a
        settings change or on connect. Daylight on -> engage auto mode and push
        the current value (VOLATILE|AUTO_ON); daylight off -> tell the keyboard
        to leave auto mode and fall back to its stored manual brightness
        (AUTO_OFF). Both clear any prior keyboard manual override, which is the
        intended 'the host re-takes control' semantics."""
        supported = self._brightness_flags_supported()
        if self.poly_settings.get("brightness_set_daylight_dependent"):
            val = self._compute_daylight_value()
            flags = (self._BR_FLAG_VOLATILE | self._BR_FLAG_AUTO_ON) if supported else 0
            if _accepted(self.keeb.set_brightness(val, flags)):
                self._note_brightness(val, daylight=True)
        elif supported:
            # Daylight disabled: leave auto mode; the keyboard restores its own
            # persisted manual brightness (level byte ignored on AUTO_OFF). On
            # pre-v5 firmware there is no auto mode, so there is nothing to do.
            if _accepted(self.keeb.set_brightness(0, self._BR_FLAG_AUTO_OFF)):
                self._note_brightness(None, daylight=False)   # the stored level: unknown

    def _note_brightness(self, level, daylight):
        """Record a level the keyboard accepted, as the device command sends it (an
        int clamped to 0..50; PolyKybd.set_brightness). Called on the worker, in send
        order. None: the keyboard uses its stored manual level, unknown here."""
        self._last_brightness = None if level is None else max(0, min(50, int(level)))
        self._last_brightness_daylight = bool(daylight)

    def _send_manual_brightness(self, v):
        """The worker job of set_brightness: the send, and its record when accepted."""
        result = self.keeb.set_brightness(v)
        if _accepted(result):
            self._note_brightness(v, daylight=False)
        return result

    # Settings whose change should immediately recompute + retransmit the
    # daylight brightness rather than waiting for the next 10-min periodic.
    _BRIGHTNESS_SETTING_KEYS = frozenset({
        "brightness_set_daylight_dependent",
        "irradiance_min", "irradiance_max", "irradiance_prescaler",
        "brightness_gamma",
        "brightness_allow_online_irradiance_request",
        "brightness_allow_online_location_lookup",
    })

    def refresh_daylight_brightness(self):
        """(Re-)assert the host brightness mode on the device now, instead of
        waiting for the next 10-min periodic — used on a settings change and on
        connect. Runs on the worker so it never blocks the caller; coalesces so
        a burst of setting changes results in a single push."""
        # Keep the Sunlight lookup permissions in sync with the live settings,
        # so toggling the online-lookup options takes effect immediately too.
        self.sunlight.allow_online_lookup(
            bool(self.poly_settings.get("brightness_allow_online_irradiance_request")))
        self.sunlight.allow_location_lookup(
            bool(self.poly_settings.get("brightness_allow_online_location_lookup")))
        self.worker.submit("brightness_now", self._engage_brightness,
                           coalesce_key="brightness_now")
        # (ok, payload) like every other command-API method, so the control
        # socket and the in-process caller see the same shape. It is a submit,
        # not a run_sync, so "queued" is all there is to report.
        return True, "queued"

    # ------------------------------------------------------------------
    # Command API — the surface clients (CLI / RPC / GUI) drive (H2).
    #
    # Each device-touching call goes through the worker: short
    # request/response commands use run_sync (bounded block, raises while
    # suspended); long/coalescing ones (overlay send, command scripts) use
    # submit. Return shapes are plain JSON-serializable values/dicts so the
    # in-process observer and the socket transport are identical.
    # ------------------------------------------------------------------

    DEVICE_CALL_TIMEOUT = 5  # seconds for a bounded run_sync device command

    # ---- AI agents on the number row (services/agents, cmd 45/46, v31+) --------

    def _agent_card_cache(self):
        """The primary keyboard's MRU cache. The agent cards borrow pool slots from
        it as "aside" entries (OverlayMRUCache.allocate_aside), so no slot is
        reserved and the per-app image limit stays 600: a switch evicts a card
        before any app image, and the next agents pass uploads it again."""
        primary = self.device_mgr.primary
        return primary.cache if primary is not None else None

    def _init_agents(self):
        """The registry always exists, so hooks and `polyctl agents list` work with
        the feature off; only the keyboard side waits for `agents_enabled`."""
        from polyhost.services.agents import dictation
        from polyhost.services.agents.raiser import raise_agent
        from polyhost.services.agents.titles import TitleScanner
        from polyhost.services.agents.procs import is_alive
        def limits():
            def minutes(name, default):
                try:
                    return max(0, int(self.poly_settings.get(name))) * 60
                except (TypeError, ValueError):
                    return default
            from polyhost.services.agents.registry import FORGET_AFTER_S, STALE_AFTER_S
            return (minutes("agents_stale_minutes", STALE_AFTER_S),
                    minutes("agents_forget_minutes", FORGET_AFTER_S))
        self.agents = AgentRegistry(is_alive=is_alive, limits=limits)
        self._agent_store = None
        if self._agent_store_on:
            from polyhost.server import protocol
            from polyhost.services.agents.store import AgentStore
            self._agent_store = AgentStore(self.agents, protocol.agents_store_path(), self.log)
            self._agent_store.load()

        def dictate():
            return dictation.send_shortcut(dictation.shortcut_for(
                self.poly_settings.get("agents_dictation_shortcut")))
        from polyhost.services.agents import card as agent_card
        agent_card.MISSING_FONT_HOOK = self._download_card_font
        self._agent_keys = AgentKeysController(
            self.agents, self._agent_card_cache, raise_agent=raise_agent, log=self.log,
            dictate=dictate)
        from polyhost.services.agents.remote import RemoteRaiseQueue
        self._agent_remote_raises = RemoteRaiseQueue()
        self._agent_keys.raise_remote = self._agent_remote_raises.request

        def raise_viewer(machine):
            from polyhost.services.agents.raiser import raise_viewer as _raise_viewer
            from polyhost.services.agents.viewer import mapping_viewer_apps
            return _raise_viewer(machine, mapping_viewer_apps(self.mapping))
        self._agent_keys.raise_viewer = raise_viewer
        self._agent_keys.raise_cloud = self._raise_cloud_session
        # No window for a cloud session: the tray asks whether to open its page
        # (host.py _on_agent_open_request). Without a tray nobody answers, and
        # nothing opens.
        self._agent_keys.ask_open = lambda agent: self.emit(
            "agent_open_request", {"url": agent.url, "title": agent.display_headline})
        self._agent_limits = limits
        self._cloud_relay = None
        # Start and stop of the client, with the reads they decide on.
        self._cloud_relay_lock = threading.Lock()
        # Connect and disconnect (network I/O, up to 15 s): never under the lock
        # above, which a settings change takes on the caller's thread.
        self._cloud_channel_lock = threading.Lock()
        self._apply_cloud_relay()
        self.worker.add_periodic("agents", 1.0, self._agents_periodic)
        if self._agent_store is not None:
            self.worker.add_periodic("agents_store", 5.0,
                                     lambda cancel: self._agent_store.save_if_changed())
        self._agent_titles = TitleScanner(
            self.agents, self.log,
            enabled=lambda: bool(self.poly_settings.get("agents_enabled")
                                 and self.poly_settings.get("agents_title_scan")))
        # Started by _agents_periodic once scanning is enabled, not here.

    def _download_card_font(self, entry) -> bool:
        """card.MISSING_FONT_HOOK: download a fallback font that an agent title
        needs (services/agents/card.py, FALLBACK_FONTS) on its own thread, while
        the agent keys and agents_download_fonts are on. True when it started."""
        if not (self.poly_settings.get("agents_enabled")
                and self.poly_settings.get("agents_download_fonts")):
            return False
        from polyhost.services import font_downloader
        from polyhost.services.agents import card
        spec = card.download_spec(entry)
        if spec is None:
            return False

        def run():
            try:
                font_downloader.download_font(spec, timeout=60)
            except Exception as e:  # noqa: BLE001 - the card shows boxes; tried again later
                self.log.warning("Agent cards: font %s not downloaded: %s", entry.name, e)
                return
            self.log.info("Agent cards: downloaded the font %s", entry.name)
            card.fonts_changed()
        threading.Thread(target=run, name="agent-card-font", daemon=True).start()
        return True

    def _agents_active(self) -> bool:
        """The keyboard side runs when the feature is on and the keyboard speaks v31."""
        return (bool(self.poly_settings.get("agents_enabled"))
                and self.connected and not self.paused
                and self.keeb.supports("agent_keys"))

    def _agents_periodic(self, cancel):
        """Worker periodic (1 s): read key presses, push the shown page.
        Nothing once shutdown() has started to clear the keys."""
        if getattr(self, "_agents_stopped", False):
            return
        titles = getattr(self, "_agent_titles", None)
        if titles is not None:
            titles.start_if_enabled()
        if not self._agents_active():
            return
        self._agent_keys.note_state_generation(getattr(self.keeb, "state_generation", None))
        self._agent_keys.sync(self.keeb, cancel)

    def _clear_agent_keys(self, sync: bool = False) -> None:
        """Turn the agent keys off on a connected keyboard that has them (host
        shutdown, feature turned off). Never raises."""
        ctl = getattr(self, "_agent_keys", None)
        if ctl is None or not self.connected or not self.keeb.supports("agent_keys"):
            return
        try:
            if sync:
                self.worker.run_sync("agents_clear", lambda c: ctl.clear_keyboard(self.keeb),
                                     timeout=2)
            else:
                self.worker.submit("agents_clear", lambda c: ctl.clear_keyboard(self.keeb))
        except Exception as e:  # never let it break shutdown; the keyboard clears at suspend
            self.log.debug("Agent keys clear failed: %s: %s", type(e).__name__, e)

    def agents_list(self) -> dict:
        """No device I/O: the registry and the page the keyboard shows."""
        return {"agents": self.agents.snapshot(), "page": self._agent_keys.page,
                "pages": self.agents.page_count(),
                "enabled": bool(self.poly_settings.get("agents_enabled")),
                "active": self._agents_active(),
                "last_press": self._agent_keys.last_press}

    def agents_report(self, params: dict):
        """A report from polyctl (a hook adapter or a user). (ok, agent or reason)."""
        from polyhost.services.agents.model import ENDED
        try:
            state = params.get("state")
            if state not in (None, ENDED):
                from polyhost.services.agents.model import AgentState
                state = AgentState.parse(state)
            agent = self.agents.report(
                params.get("vendor", ""), params.get("session_id", ""), state,
                event=params.get("event", ""), headline=params.get("headline"),
                cwd=params.get("cwd"), surface=params.get("surface"),
                machine=params.get("machine"), pid=params.get("pid"))
        except (ValueError, TypeError) as e:
            return False, str(e)
        return True, agent

    def agents_report_remote(self, params):
        """An `agents.report` from the NETWORK endpoint (a forwarder's machine).
        Every field is bounded first (services/agents/remote.sanitize_report); the
        machine name it carries keeps the agent out of the local process check and
        sends its raise back to that forwarder. (ok, agent or reason)."""
        from polyhost.services.agents.remote import sanitize_report
        if not self._agents_remote_on():
            # The hook on the other computer must print nothing, so this log line
            # is the only place the refusal shows. Once per computer per run.
            machine = str((params or {}).get("machine") or "remote")[:64] \
                if isinstance(params, dict) else "remote"
            refused = self.__dict__.setdefault("_agents_remote_refused", set())
            if machine not in refused and len(refused) < 32:
                refused.add(machine)
                self.log.info("Agent report from %s refused: turn on Settings > AI agents > "
                              "\"Agents from other computers\" (agents_remote_enabled)",
                              machine)
            return False, ("agents from other computers are off "
                           "(settings agents_enabled and agents_remote_enabled)")
        clean = sanitize_report(params)
        if clean is None:
            return False, "invalid agents.report"
        if clean["machine"] == "local":
            clean["machine"] = "remote"     # "local" means THIS computer
        return self.agents_report(clean)

    def _agents_remote_on(self) -> bool:
        """Agents from a forwarder's machine are an explicit second opt-in, off by
        default: they add a sink and a raise channel to the NETWORK endpoint
        (security audit HOST-6), so agents_enabled alone does not turn them on."""
        return bool(self.poly_settings.get("agents_enabled")
                    and self.poly_settings.get("agents_remote_enabled"))

    def agent_relay_for(self, machine):
        """What the reply to a forwarder's window.report adds for `machine`: the
        newest raise queued for it, and whether it should report every second
        because it has agents on the keys. Nothing while remote agents are off."""
        if not machine or not self._agents_remote_on():
            return {}
        out = {}
        pending = self._agent_remote_raises.for_machine(machine)
        if pending is not None:
            out["agent_raise"] = pending
        if any(a.machine == machine for a in self.agents.agents()):
            out["agents_fast"] = True
        return out

    # ---- Claude Code cloud sessions (services/agents/cloud_relay.py) ----------

    def _cloud_relay_path(self) -> str:
        from polyhost.server import protocol
        return protocol.cloud_relay_path()

    def _apply_cloud_relay(self) -> None:
        """Run the relay connection while the agent keys are on and a channel
        exists; stop it otherwise. Never raises."""
        from polyhost.services.agents import cloud_relay
        lock = getattr(self, "_cloud_relay_lock", None)
        if lock is None:
            return
        with lock:
            # Read under the lock: a decision made before it could start a client
            # after a later call had turned the keys off or deleted the channel.
            try:
                channel = cloud_relay.load_channel(self._cloud_relay_path())
            except Exception as e:  # noqa: BLE001 - an optional feature must not stop the start
                self.log.warning("Cloud relay: could not read the channel: %s", e)
                channel = None
            wanted = channel is not None and bool(self.poly_settings.get("agents_enabled"))
            client = self._cloud_relay
            if client is not None and (not wanted or client.channel != channel):
                client.stop()
                client = self._cloud_relay = None
            if wanted and client is None:
                self._cloud_relay = cloud_relay.RelayClient(
                    channel, self.agents, limits=self._agent_limits, log_=self.log)
                self._cloud_relay.start()

    def _stop_cloud_relay(self) -> None:
        lock = getattr(self, "_cloud_relay_lock", None)
        if lock is None:
            return
        with lock:
            client, self._cloud_relay = self._cloud_relay, None
        if client is not None:
            client.stop()

    def agents_cloud_status(self) -> dict:
        """No network I/O: whether a channel exists, the connection's state and,
        with a channel, what the user enters in the cloud environment."""
        from polyhost.services.agents import cloud_relay
        channel = cloud_relay.load_channel(self._cloud_relay_path())
        out = {"configured": channel is not None,
               "agents_enabled": bool(self.poly_settings.get("agents_enabled")),
               "connection": {"state": "stopped", "error": "", "connected_since": 0}}
        client = getattr(self, "_cloud_relay", None)
        if client is not None:
            out["connection"] = client.status()
        if channel is not None:
            out["setup"] = cloud_relay.setup_text(channel)
        return out

    def agents_cloud_connect(self):
        """Create a channel on the relay when there is none, and start listening.
        Network I/O: runs on the caller's thread (a control-server thread, or the
        tray's click thread), never the HID worker. (ok, status or reason)."""
        from polyhost.services.agents import cloud_relay
        path = self._cloud_relay_path()
        with self._cloud_channel_lock:      # two clients: one channel, not two
            if cloud_relay.load_channel(path) is None:
                try:
                    cloud_relay.create_channel(path)
                except (cloud_relay.RelayError, OSError) as e:
                    return False, str(e)
                self.log.info("Cloud relay: channel created")
            self._apply_cloud_relay()
        return True, self.agents_cloud_status()

    def agents_cloud_join_code(self):
        """The channel's join code, for another computer (cloud_relay.join_code).
        A secret like the channel file. No network I/O. (ok, code or reason)."""
        from polyhost.services.agents import cloud_relay
        channel = cloud_relay.load_channel(self._cloud_relay_path())
        if channel is None:
            return False, "no cloud channel on this computer: connect first"
        return True, cloud_relay.join_code(channel)

    def agents_cloud_join(self, code: str, replace: bool = False):
        """Join the channel of another computer's join code. Network I/O (one
        request to check the channel): never on the HID worker. With a different
        channel here, only when `replace`. (ok, status or reason)."""
        from polyhost.services.agents import cloud_relay
        path = self._cloud_relay_path()
        try:
            joined = cloud_relay.parse_join_code(code)
        except ValueError as e:
            return False, str(e)
        with self._cloud_channel_lock:
            current = cloud_relay.load_channel(path)
            # The same channel means the same relay too: a code for this channel ID
            # on another relay replaces the configuration like any other channel.
            other = current is not None and (current["url"], current["channel"]) != (
                joined["url"], joined["channel"])
            if other and not replace:
                return False, ("this computer has its own cloud channel: leave it first "
                               "(Disconnect This Computer), or replace it")
            try:
                cloud_relay.join_channel(path, code)
            except (ValueError, cloud_relay.RelayError, OSError) as e:
                return False, str(e)
            if other:
                self._stop_cloud_relay()
                cloud_relay.RelaySink(self.agents, b"").forget_all()
            self._apply_cloud_relay()
        self.log.info("Cloud relay: joined a channel from a join code")
        return True, self.agents_cloud_status()

    def agents_cloud_leave(self):
        """Disconnect only this computer: remove the channel file here and the cloud
        agents, and keep the channel on the relay for the other computers and the
        cloud environment. No network I/O. (ok, what happened)."""
        from polyhost.services.agents import cloud_relay
        path = self._cloud_relay_path()
        with self._cloud_channel_lock:
            had = cloud_relay.load_channel(path) is not None
            self._stop_cloud_relay()
            try:
                cloud_relay.remove_channel_file(path)
            except OSError as e:
                self._apply_cloud_relay()     # the file stays: so does the connection
                return False, f"could not remove {path}: {e}"
            self._apply_cloud_relay()
            cloud_relay.RelaySink(self.agents, b"").forget_all()
        self.log.info("Cloud relay: this computer left the channel")
        return True, "left the channel" if had else "no channel"

    def agents_cloud_disconnect(self):
        """Delete the channel on the relay and here, and remove the cloud agents.
        The cloud environment's hooks then fail quietly. (ok, what happened)."""
        from polyhost.services.agents import cloud_relay
        path = self._cloud_relay_path()
        with self._cloud_channel_lock:
            channel = cloud_relay.load_channel(path)
            self._stop_cloud_relay()
            try:
                result = cloud_relay.delete_channel(path, channel)
            except OSError as e:
                return False, f"could not remove {path}: {e}"
            # A settings change between the stop and the delete could have
            # started the client again; with the file gone this stops it.
            self._apply_cloud_relay()
            # Under the lock: a connect waiting for it must not have its new
            # channel's sessions removed by this cleanup.
            cloud_relay.RelaySink(self.agents, b"").forget_all()
        self.log.info("Cloud relay: disconnected by the user (%s)", result)
        return True, result

    def _raise_cloud_session(self, agent):
        """A cloud session's key press (on its own thread, never the worker):
        the browser extension switches to the tab with the session's exact URL,
        then the window that now shows it comes to the front (the extension's
        own focus can be refused by Windows). Without the extension: a browser
        window whose title names the session. Nothing found: the caller offers to
        open the session's page (controller._raise_cloud)."""
        from polyhost.services.agents.cloud_relay import is_session_url
        from polyhost.services.agents.raiser import raise_cloud
        found, tab_title = None, ""
        source = getattr(self, "browser_url_source", None)
        if source is not None and is_session_url(agent.url):
            found, tab_title = source.focus_tab(agent.url)
        # One line per press: a press that ends in the question looks the same
        # whether the extension is missing or found no tab.
        extension = {None: "browser extension not listening (version 1.1.0, port "
                           "browser_report_port?)",
                     False: "browser extension: no tab has this session",
                     True: "browser extension: tab switched"}[found]
        self.log.info("Cloud key %s: %s", agent.session_id[:8], extension)
        if found:
            time.sleep(0.3)     # the window title follows the new active tab
            result = raise_cloud(agent, tab_title=tab_title)
            if result is False:
                # The tab is active, but no window with its title came forward:
                # not "raised", and no question either (the page is open).
                return "tab switched; its browser window was not brought forward"
            return result
        return raise_cloud(agent)

    def agents_raise(self, vendor, session_id):
        """Bring an agent's window forward (the tray's agent list). The raise runs
        on its own thread; (True, "raising") means it was started."""
        agent = next((a for a in self.agents.agents()
                      if a.vendor == vendor and a.session_id == session_id), None)
        if agent is None:
            return False, "No such agent"
        self.agents.mark_seen(vendor, session_id)
        self._agent_keys.raise_now(agent)
        return True, "raising"

    def agents_label(self, vendor, session_id, text):
        ok = self.agents.label(vendor, session_id, text)
        return ok, ("ok" if ok else "No such agent")

    def agents_forget(self, vendor, session_id):
        """Remove one agent and free its key. A cloud agent is removed on the
        relay too (network I/O, on the caller's thread): a deleted cloud session
        sends no last report, and the relay would send it again on reconnect."""
        agent = next((a for a in self.agents.agents()
                      if a.vendor == vendor and a.session_id == session_id), None)
        ok = self.agents.forget(vendor, session_id)
        if ok and agent is not None and agent.machine == "cloud":
            self._forget_on_relay([session_id])
        return ok, ("ok" if ok else "No such agent")

    def agents_forget_inactive(self):
        """Remove every agent that is not working or waiting (idle, done, stale):
        the tray's "Remove All Inactive". (True, how many were removed)."""
        gone = self.agents.forget_inactive()
        cloud = [a.session_id for a in gone if a.machine == "cloud"]
        if cloud:
            self._forget_on_relay(cloud)
        if gone:
            self.log.info("Agents: removed %d inactive agent(s) by the user", len(gone))
        return True, len(gone)

    def _forget_on_relay(self, keys):
        from polyhost.services.agents import cloud_relay
        channel = cloud_relay.load_channel(self._cloud_relay_path())
        if channel is None:
            return
        for k in keys:
            cloud_relay.delete_session(channel, k)

    def _device_call(self, name, fn):
        """run_sync wrapper returning a uniform (ok, payload) result.

        Normalizes the two operational failure modes into a clean error
        instead of an exception: worker suspended (paused / firmware flash
        holds exclusive()) and timeout."""
        try:
            result = self.worker.run_sync(name, fn, timeout=self.DEVICE_CALL_TIMEOUT)
        except RuntimeError as e:       # suspended / stopping
            return False, str(e)
        except TimeoutError as e:
            return False, str(e)
        except Exception as e:          # device exception re-raised by run_sync
            self.log.debug("Device call %s failed: %s", name, e)
            return False, f"{type(e).__name__}: {e}"
        if isinstance(result, tuple) and len(result) == 2:
            ok, payload = result
            return bool(ok), payload
        return True, result

    def get_status(self):
        """Snapshot of connection state — no device I/O (reads cached state)."""
        return {
            "connected": self.connected,
            "device_present": self.device_present,
            "paused": self.paused,
            "name": self.keeb.get_name(),
            "fw_version": self.keeb.get_sw_version(),
            "protocol": self.keeb.get_protocol_version(),
            "capabilities": self._reported_capabilities(),
            "safe_mode": self.safe_mode,
            # Undecided newer-firmware state: safe mode with no policy chosen yet.
            # Lets a late-attaching client (status.get) still raise the dialog.
            "newer_fw_pending": self.safe_mode and self._newer_fw_policy is None,
            "hw_version": self.keeb.get_hw_version(),
            "current_lang": self.keeb.get_current_lang(),
            "host_version": __version__,
            "window_backend": self.window_backend,
            "transport": self.keeb.get_transport(),
            "link_rate_mbps": self.keeb.get_link_rate_mbps(),
            "pipe": self.keeb.get_pipe_info(),
            "overlays": self._overlay_status(),
            # Cached, no device I/O: what the host last sent. The keyboard cannot
            # report its brightness, and the OS and unicode mode are the host's pushes.
            "brightness": {"level": getattr(self, "_last_brightness", None),
                           "daylight": getattr(self, "_last_brightness_daylight", False)},
            "host_os": self._os_name(getattr(self, "_last_pushed_os", None)),
            "unicode_mode": getattr(getattr(self, "_last_pushed_unicode_mode", None),
                                    "name", None),
        }

    @staticmethod
    def _os_name(value):
        from polyhost.device.command_ids import OsType
        try:
            return None if value is None else OsType(value).name
        except ValueError:
            return None

    def _overlay_status(self):
        """What the overlay side shows now, from cached state (no device I/O):
        `shown` is whether overlays are switched on on the keyboard (None without a
        window handler), `app` the focused app the handler matched."""
        handler = self.overlay_handler
        shown, app = None, None
        if handler is not None:
            shown = bool(getattr(handler, "overlays_enabled", False))
            try:
                app = handler.focused_app()[0]
            except Exception:  # noqa: BLE001 -- a status read must not fail on this
                app = None
        return {"shown": shown, "app": app,
                "generic_overlays_enabled": bool(
                    self.poly_settings.get("generic_overlays_enabled")),
                "next_expiry_in_s": self._overlay_expiry_in_s()}

    def list_languages(self):
        """Cached language list from the last enumeration (no device I/O)."""
        return list(self.keeb.get_lang_list() or [])

    def set_language(self, lang):
        """Change the keyboard language; emits ``lang_changed`` on success."""
        ok, payload = self._device_call(
            "lang_set", lambda c, l=lang: self.keeb.change_language(l))
        if ok:
            self.emit("lang_changed", {"lang": lang})
        return ok, payload

    def set_brightness(self, value):
        # Validate before _device_call so a bad value returns the uniform
        # (False, msg) contract instead of raising past it (the lambda default
        # was evaluated at call-construction time, outside _device_call's guard).
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid brightness value: {value!r}"
        return self._device_call(
            "brightness_set", lambda c, v=v: self._send_manual_brightness(v))

    def set_idle(self, idle):
        # Reject non-bool input rather than bool()-coercing it: bool("false")
        # is True, which would silently invert the caller's intent over RPC.
        if not isinstance(idle, bool):
            return False, f"Invalid idle flag: {idle!r}"
        return self._device_call(
            "idle_set", lambda c, i=idle: self.keeb.set_idle(i))

    def set_idle_style(self, value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid idle style: {value!r}"
        return self._device_call(
            "idle_style_set", lambda c, v=v: self.keeb.set_idle_style(v))

    def get_idle_style(self):
        return self._device_call(
            "idle_style_get", lambda c: self.keeb.get_idle_style())

    def set_idle_timeout(self, value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid idle timeout: {value!r}"
        return self._device_call(
            "idle_timeout_set", lambda c, v=v: self.keeb.set_idle_timeout(v))

    def get_idle_timeout(self):
        """(ok, (preset index, seconds)). The seconds are the KEYBOARD's, so a
        preset this host does not know still renders as a duration."""
        return self._device_call(
            "idle_timeout_get", lambda c: self.keeb.get_idle_timeout())

    def set_turn_off(self, value):
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid turn-off preset: {value!r}"
        return self._device_call(
            "turn_off_set", lambda c, v=v: self.keeb.set_turn_off(v))

    def get_turn_off(self):
        """(ok, (preset index, seconds)), the seconds as the KEYBOARD reports them.

        ``(True, None)`` when the firmware has no such setting (before v44). The
        device layer answers ``(False, None)`` there; it is turned into a success
        here because the control socket sends a failure as an error text, and a
        client could then not tell "no such setting" from a failed read."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        ok, value = self._device_call(
            "turn_off_get", lambda c: self.keeb.get_turn_off())
        if not ok and value is None:
            return True, None
        return ok, value

    def turn_off_now(self):
        """Turn the keycap displays off now (cmd 15 value 2, v44+)."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        return self._device_call(
            "turn_off_now", lambda c: self.keeb.turn_off_now())

    def set_tap_terms(self, tapping_term=None, flow_tap_term=None,
                      auto_shift=None, auto_shift_ms=None):
        """Set the tapping term, the Flow Tap term, Auto Shift on/off and the Auto
        Shift timeout (None keeps one). (ok, settings after the change) or
        (False, reason)."""
        try:
            tap = None if tapping_term is None else int(tapping_term)
            flow = None if flow_tap_term is None else int(flow_tap_term)
            as_ms = None if auto_shift_ms is None else int(auto_shift_ms)
        except (TypeError, ValueError):
            return False, (f"Invalid tap terms: {tapping_term!r}, {flow_tap_term!r}, "
                           f"{auto_shift_ms!r}")
        as_on = None if auto_shift is None else bool(auto_shift)
        return self._device_call(
            "tap_terms_set",
            lambda c, t=tap, f=flow, a=as_on, m=as_ms: self.keeb.set_tap_terms(
                tapping_term=t, flow_tap_term=f, auto_shift=a, auto_shift_ms=m))

    def key_attention(self, row, col, count=3, period_ms=4000):
        """The focus ripple on the key at matrix (row, col), `count` times (0 = until
        cancelled). (ok, msg)."""
        try:
            row, col, count, period_ms = int(row), int(col), int(count), int(period_ms)
        except (TypeError, ValueError):
            return False, f"Invalid key attention request: {row!r}, {col!r}"
        ok, msg = self._device_call(
            "key_attention",
            lambda c: self._manual_ring(
                lambda: self.keeb.key_attention(row, col, count, period_ms)))
        if ok:
            # This request replaced any MIDI guide: leaving that program must not
            # cancel it.
            self._midi_guide_owner = None
        return ok, msg

    def key_attention_cancel(self):
        ok, msg = self._device_call(
            "key_attention_cancel",
            lambda c: self._manual_ring(self.keeb.key_attention_cancel))
        if ok:
            self._midi_guide_owner = None
        return ok, msg

    # ---- Screen effects (cmd 52, protocol v42+) ------------------------------------

    def screen_effect(self, effect, seconds=60, spec=None):
        """Draw a particle effect over every keycap for `seconds` (1..300): a preset by
        name ("snow", "rain", ...), or "custom" with `spec` (services/screen_fx). "off"
        stops the running one. (ok, msg)."""
        from polyhost.services import screen_fx
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if effect == "off":
            return self._device_call("screen_effect", lambda c: self.keeb.screen_effect(None))
        try:
            if effect == "custom":
                if spec is None:
                    raise ValueError("a custom effect needs a spec")
            else:
                if spec is not None:
                    raise ValueError("a spec goes with effect 'custom' only")
                spec = screen_fx.preset(effect)
            payload = screen_fx.encode(spec, seconds)
        except ValueError as exc:
            return False, str(exc)
        return self._device_call("screen_effect", lambda c: self.keeb.screen_effect(payload))

    # ---- Runtime combos and tap dance (cmd 48, protocol v33+) ---------------------

    def combos_get(self):
        """(ok, {"available", "combo_term_ms", "combos": [...], "tap_dances": [...]}).

        combos[i] = {"slot": i, "keys": [..2..4 keycodes..], "result": kc}, empty slots
        with keys [] and result 0. tap_dances[i] = {"slot": i, "on_tap", "on_hold",
        "on_double_tap", "on_tap_hold", "term_ms"}; slot i is the keycode TD(i). One
        call, 33 reads, so an editor or polyctl does not pay a worker round trip each."""
        from polyhost.device.command_ids import Combos
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        ok, info = self._device_call("combo_info", lambda c: self.keeb.get_combo_info())
        if not ok:
            return False, info
        out = {"available": info["available"], "combo_term_ms": info.get("combo_term_ms", 0),
               "combos": [], "tap_dances": []}
        if not info["available"]:
            return True, out
        for i in range(info["combo_slots"]):
            ok, w = self._device_call(
                "combo_get", lambda c, i=i: self.keeb.get_combo_record(Combos.KIND_COMBO, i))
            if not ok:
                return False, w
            out["combos"].append({"slot": i, "keys": [k for k in w[:4] if k], "result": w[4]})
        for i in range(info["tap_dance_slots"]):
            ok, w = self._device_call(
                "tap_dance_get", lambda c, i=i: self.keeb.get_combo_record(Combos.KIND_TAP_DANCE, i))
            if not ok:
                return False, w
            out["tap_dances"].append({"slot": i, "on_tap": w[0], "on_hold": w[1],
                                      "on_double_tap": w[2], "on_tap_hold": w[3], "term_ms": w[4]})
        return True, out

    # ---- User language slots (cmd 51, v41+) ---------------------------------------

    def user_languages_get(self, with_keys=False):
        """(ok, {"available", "slots": [...]}). Each slot: {"slot", "filled", "tag", "code",
        "override", "lang_number", "other_half"}, plus "keys" (the legends, as
        services/user_languages.decode() gives them) for a filled slot when
        `with_keys`."""
        from polyhost.device.command_ids import UserLang
        from polyhost.services import user_languages
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        with self._user_lang_lock:
            return self._user_languages_get_locked(with_keys)

    def _user_languages_get_locked(self, with_keys):
        """user_languages_get with _user_lang_lock held: a slot's code and legends
        are read without another client's write between them."""
        from polyhost.device.command_ids import UserLang
        from polyhost.services import user_languages
        out = {"available": False, "slots": []}
        for slot in range(UserLang.SLOTS):
            ok, info = self._device_call(
                "user_lang_info", lambda c, s=slot: self.keeb.get_user_lang_info(s))
            if not ok:
                return False, info
            out["available"] = info["available"]
            if not info["available"]:
                return True, {"available": False, "slots": []}
            entry = {k: info[k] for k in ("slot", "filled", "tag", "code", "override",
                                          "lang_number", "other_half")}
            if with_keys and info["filled"]:
                ok, cells = self._device_call(
                    "user_lang_read", lambda c, s=slot: self.keeb.read_user_lang(s))
                if not ok:
                    return False, cells
                entry["keys"] = user_languages.decode(cells)
            out["slots"].append(entry)
        return True, out

    def user_language_define(self, slot, tag, keys, override=False):
        """Store a language in slot 0..2 under its language tag ("kw-GB", "haw-US"):
        `keys` maps key names to legends (services/user_languages.py).
        (ok, {"slot", "tag", "override", "missing"}):
        "missing" lists the characters no resident font or shipped font pack draws."""
        from polyhost.services import user_languages
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if not isinstance(slot, int) or isinstance(slot, bool):
            return False, "slot is 0, 1 or 2"
        try:
            cells = user_languages.encode(keys)
            user_languages.check_tag(tag)
        except user_languages.UserLanguageError as e:
            return False, str(e)
        with self._user_lang_lock:
            return self._user_lang_define_locked(slot, tag, keys, cells, override)

    def _user_lang_define_locked(self, slot, tag, keys, cells, override):
        """The device write of user_language_define; the caller holds _user_lang_lock."""
        from polyhost.services import user_languages
        ok, msg = self._device_call(
            "user_lang_write",
            lambda c: self.keeb.write_user_lang(slot, tag, cells, bool(override)))
        if not ok:
            return False, msg
        missing = user_languages.missing_glyphs(user_languages.characters(keys))
        return True, {"slot": slot, "tag": tag, "override": bool(override), "missing": missing}

    def user_language_clear(self, slot):
        """Empty slot 0..2. A slot that overrode a built-in brings it back."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        if not isinstance(slot, int) or isinstance(slot, bool):
            return False, "slot is 0, 1 or 2"
        with self._user_lang_lock:
            return self._user_lang_clear_locked(slot)

    def _user_lang_clear_locked(self, slot):
        """The device clear of user_language_clear; the caller holds _user_lang_lock."""
        return self._device_call("user_lang_clear", lambda c: self.keeb.clear_user_lang(slot))

    def combos_set(self, combos=None, tap_dances=None):
        with self._combos_lock:
            return self._combos_set_locked(combos, tap_dances)

    def _combos_set_locked(self, combos=None, tap_dances=None):
        """Write the given slots, then store them on the keyboard (both halves).

        combos: [{"slot", "keys", "result"}], tap_dances: [{"slot", "on_tap", "on_hold",
        "on_double_tap", "on_tap_hold", "term_ms"}]; a slot with no keys / no actions is
        cleared. Every record is validated before the first one is sent, so a bad entry
        changes nothing. (ok, {"other_half": bool}) or (False, reason)."""
        from polyhost.device.command_ids import Combos
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        records = []
        try:
            for c in combos or []:
                keys = [int(k) for k in c.get("keys", [])]
                result = int(c.get("result", 0)) if keys else 0
                words = (keys + [0] * Combos.MAX_KEYS)[:Combos.MAX_KEYS] + [result]
                slot = int(c["slot"])
                if len(keys) > Combos.MAX_KEYS or not 0 <= slot < Combos.COMBO_SLOTS \
                        or not Combos.combo_valid(words[:4], words[4]):
                    return False, f"Combo {slot + 1}: needs 2 to 4 keys and a result"
                records.append((Combos.KIND_COMBO, slot, words))
            for t in tap_dances or []:
                words = [int(t.get(k, 0)) for k in
                         ("on_tap", "on_hold", "on_double_tap", "on_tap_hold", "term_ms")]
                slot = int(t["slot"])
                if not 0 <= slot < Combos.TAP_DANCE_SLOTS or not Combos.tap_dance_valid(*words):
                    return False, (f"Tap dance {slot + 1}: actions must be plain or modified "
                                   f"keys, MO, TO or TG, and the term 0 or "
                                   f"{Combos.TERM_MIN_MS}..{Combos.TERM_MAX_MS} ms")
                records.append((Combos.KIND_TAP_DANCE, slot, words))
        except (KeyError, TypeError, ValueError) as e:
            return False, f"Invalid combo / tap dance entry: {e}"
        # A SET changes the keyboard's RAM only, and the next COMMIT (from any save)
        # stores whatever RAM holds. So the old records are read first, and a write
        # that fails part-way puts the ones already written back before reporting.
        before = []
        for kind, slot, _words in records:
            ok, old = self._device_call(
                "combo_get", lambda c, k=kind, s=slot: self.keeb.get_combo_record(k, s))
            if not ok:
                return False, old
            before.append((kind, slot, list(old)))
        for i, (kind, slot, words) in enumerate(records):
            ok, msg = self._device_call(
                "combo_set", lambda c, k=kind, s=slot, w=words: self.keeb.set_combo_record(k, s, w))
            if not ok:
                # A SET whose reply was lost may have changed RAM all the same, so its
                # own record is put back too.
                return False, self._combos_restore(before[:i + 1], msg)
        ok, res = self._device_call("combo_commit", lambda c: self.keeb.commit_combos())
        if ok:
            return ok, res
        from polyhost.device.poly_kybd import COMBO_COMMIT_NO_ANSWER, COMBO_COMMIT_REFUSED
        if res == COMBO_COMMIT_REFUSED:
            # The flash still holds the old records, so RAM goes back to them.
            return False, self._combos_restore(before, res)
        if res == COMBO_COMMIT_NO_ANSWER:
            # The flash write may have happened. RAM keeps the new records, so a
            # later commit stores them either way.
            # A read-back shows RAM, not flash, so it cannot settle this; a second
            # COMMIT can.
            return False, (f"{res}. The records may or may not be stored. Save again to "
                           f"store them.")
        return False, res

    def _combos_restore(self, before, msg):
        """Write the old records back to the keyboard's RAM after a failed save, so the
        next COMMIT from any save does not store the failed one. Returns the message
        for the caller, with the count of records that could not be put back."""
        unrestored = 0
        for k, s, w in before:
            restored, _unused = self._device_call(
                "combo_set", lambda c, k=k, s=s, w=w: self.keeb.set_combo_record(k, s, w))
            unrestored += not restored
        if unrestored:
            return (f"{msg}. {unrestored} record(s) could not be put back, so the unsaved "
                    f"tables mix old and new records. Save again before saving anything else.")
        return msg

    def get_tap_terms(self):
        """(ok, {"tapping_term", "flow_tap_term", "flow_tap_available",
        "auto_shift_available", "auto_shift", "auto_shift_ms"})."""
        return self._device_call("tap_terms_get", lambda c: self.keeb.get_tap_terms())

    def refresh_unicode_mode(self):
        """Re-detect the host's unicode input method and push it to the keyboard.

        The mode is otherwise pushed only in the post-connect flow, but it can
        change mid-session — installing (or quitting) WinCompose on Windows flips
        it between ``WinCompose`` and ``Windows``. Without this the keyboard keeps
        emitting the previous mode's sequences until the next replug, so the tray
        calls it when it notices WinCompose appear. Honours the
        ``unicode_send_composition_mode`` setting, like the connect path does."""
        if not self.poly_settings.get("unicode_send_composition_mode"):
            return False, "Sending the unicode composition mode is disabled in the settings."
        from polyhost.input.unicode_input import get_input_method
        mode = self._unicode_mode_for_keyboard(get_input_method())
        if mode == self._last_pushed_unicode_mode and not self._last_push_was_volatile:
            # The tray re-sends on its first menu open (see host.py
            # _refresh_wincompose_action); say so, since "persist" reads as a
            # flash write and eeprom_update_byte skips an unchanged byte.
            self.log.info("Re-applying unicode mode %s (unchanged; the keyboard "
                          "writes EEPROM only when the mode differs)", mode)
        else:
            self.log.info("Re-applying unicode mode %s", mode)
        ok, payload = self._device_call(
            "set_unicode_mode", lambda c, m=mode: self.keeb.set_unicode_mode(m))
        if not ok:
            # Don't record a push the keyboard never took, or the settle watcher
            # (and the next explicit refresh) would dedupe against a mode that
            # never landed.
            return False, payload
        # Unconditional, unlike _push_unicode_mode: an explicit refresh is a user
        # asking for the mode to be re-asserted, so it always reaches the device.
        # Recording it keeps the watcher's dedupe honest.
        self._last_pushed_unicode_mode = mode
        # An explicit refresh always persists, so it also clears a volatile push
        # the watcher would otherwise still be waiting to make stick.
        self._last_push_was_volatile = False
        return True, {"mode": mode.name}

    def set_glyph_script(self, value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid glyph script: {value!r}"
        result = self._device_call(
            "glyph_script_set", lambda c, v=v: self.keeb.set_glyph_script(v))
        # Chosen by hand while an application's face is on: restore THIS one later.
        # Only a script the keyboard accepted: a refused one would fail every restore.
        if result[0] and getattr(self, "_keycap_face", None) is not None:
            self._keycap_face.note_user_choice(script=v)
        return result

    def get_glyph_script(self):
        return self._device_call(
            "glyph_script_get", lambda c: self.keeb.get_glyph_script())

    def set_glyph_placement(self, value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid glyph-script placement: {value!r}"
        # A closed range: an unknown value would be NACKed by the keyboard, and
        # remembered below as the face to restore, failing every later restore.
        from polyhost.device.command_ids import GlyphPlacement
        if v not in {p.value for p in GlyphPlacement}:
            return False, f"Invalid glyph-script placement: {value!r}"
        if getattr(self, "_keycap_face", None) is not None:
            self._keycap_face.note_user_choice(place=v)
        return self._device_call(
            "glyph_placement_set", lambda c, v=v: self.keeb.set_glyph_placement(v))

    def get_glyph_placement(self):
        return self._device_call(
            "glyph_placement_get", lambda c: self.keeb.get_glyph_placement())

    def set_glyph_size(self, value):
        try:
            v = int(value)
        except (TypeError, ValueError):
            return False, f"Invalid glyph size: {value!r}"
        return self._device_call(
            "glyph_size_set", lambda c, v=v: self.keeb.set_glyph_size(v))

    def get_glyph_size(self):
        return self._device_call(
            "glyph_size_get", lambda c: self.keeb.get_glyph_size())

    # --- firmware crash records ----------------------------------------------
    def get_crash_record(self, which=0):
        """The archived crash record of one half (0 master, 1 slave), or None."""
        try:
            w = int(which)
        except (TypeError, ValueError):
            return False, f"Invalid half: {which!r}"
        if w not in (0, 1):
            return False, f"Invalid half: {which!r} (0 = master, 1 = slave)"
        return self._device_call(
            "crash_get", lambda c, w=w: self.keeb.get_crash_record(w))

    def get_hw_ids(self):
        """The flash unique IDs of both halves (cmd 50, v37+), read now."""
        return self._device_call("hw_ids_get", lambda c: self.keeb.get_hw_ids())

    # --- VIA values (legacy raw HID ids, protocol v39+) ---------------------

    # VIA's device indication: six toggles, 200 ms apart, so the RGB matrix ends
    # as it started.
    INDICATE_TOGGLES = 6
    INDICATE_INTERVAL_S = 0.2

    def get_rgb_matrix(self):
        """The RGB matrix state: enabled, effect, brightness, speed, hue, sat."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        return self._device_call("rgb_matrix_get", lambda c: self.keeb.get_rgb_matrix())

    def set_rgb_matrix(self, values):
        """Change the RGB matrix in RAM. ``values`` is a dict of enabled, effect,
        brightness, speed, hue, sat (PolyKybd.set_rgb_matrix). A reboot restores the
        stored settings."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        values = dict(values)
        return self._device_call("rgb_matrix_set", lambda c: self.keeb.set_rgb_matrix(**values))

    def get_uptime_ms(self):
        """Milliseconds since boot of the half the host talks to."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        return self._device_call("uptime_get", lambda c: self.keeb.get_uptime_ms())

    def indicate_device(self):
        """Blink the RGB matrix so the user can see which keyboard this is."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        def blink(c):
            ok, before = self.keeb.get_rgb_matrix()
            if not ok:
                return False, before
            for i in range(self.INDICATE_TOGGLES):
                if i:
                    time.sleep(self.INDICATE_INTERVAL_S)
                ok, msg = self.keeb.indicate_device(i)
                if not ok:
                    # A refused or lost reply can follow an applied toggle: read the
                    # state and switch it back only if it differs, never toggle blind.
                    ok_now, now = self.keeb.get_rgb_matrix()
                    if ok_now and now.get("enabled") != before.get("enabled"):
                        self.keeb.set_rgb_matrix(enabled=bool(before.get("enabled")))
                    return False, msg
            return True, "ok"
        return self._device_call("indicate_device", blink)

    def get_switch_matrix(self):
        """Which keys are down, one int per matrix row. The keyboard answers only
        while its debug mode is on."""
        if self.safe_mode:
            return False, SAFE_MODE_REFUSAL
        return self._device_call("switch_matrix_get", lambda c: self.keeb.get_switch_matrix())

    # Reads per connection: the first, plus retries after a failed read or when
    # the other half appears later (a slave that joins after the master).
    HW_ID_READS_PER_CONNECTION = 4
    # apply_reconnect runs on the Qt thread in the GUI and on the worker headless,
    # the read always on the worker: the reset and the job's check-and-store take
    # this lock, so a reset can never fall between the job's check and its store.
    _hw_id_lock = threading.Lock()

    def _start_hw_id_reads(self):
        """A new connection: forget the previous keyboard's IDs and allow new reads."""
        with self._hw_id_lock:
            self._hw_ids = None
            self._hw_id_conn = getattr(self, "_hw_id_conn", 0) + 1
            self._hw_id_reads_left = self.HW_ID_READS_PER_CONNECTION
            self._hw_id_pending = False
            self._hw_id_want_other = False
            self._hw_id_seen_generation = getattr(self.keeb, "state_generation", None)

    def _hw_id_read_allowed(self) -> bool:
        # The CACHED protocol: this runs on the Qt thread in the GUI, and
        # keeb.supports() does a GET_ID when the protocol is unknown. The job
        # checks supports() again on the worker.
        return (self.connected and not self.safe_mode and not self.paused
                and getattr(self, "_hw_id_reads_left", 0) > 0
                and protocol_supports(self.keeb.protocol_version, "hw_id"))

    def _submit_hw_id_read(self):
        # Check, reserve a read and capture the connection in one step: the Qt
        # thread (apply_reconnect) and the worker probe can both get here.
        with self._hw_id_lock:
            if getattr(self, "_hw_id_pending", False) or not self._hw_id_read_allowed():
                return
            self._hw_id_reads_left -= 1
            self._hw_id_pending = True
            conn = self._hw_id_conn
        self.worker.submit("hw_id_read", lambda cancel: self._hw_id_read_job(cancel, conn),
                           coalesce_key="hw_id_read")

    def _recheck_hw_ids(self, steady: bool):
        """From the probe: read the IDs again after a failed read, or when the
        other half is missing and GET_ID's 'G' counter moved (the master counts a
        split link change there). Bounded by HW_ID_READS_PER_CONNECTION."""
        if not steady or getattr(self, "_hw_id_reads_left", 0) <= 0:
            return
        gen = getattr(self.keeb, "state_generation", None)
        ids = getattr(self, "_hw_ids", None)
        if gen != getattr(self, "_hw_id_seen_generation", None):
            self._hw_id_seen_generation = gen
            if ids is not None and ids.get("other") is None:
                # Stays set until a read brings the other half, so a timeout
                # after the counter moved is retried (within the budget).
                self._hw_id_want_other = True
        if ids is None or getattr(self, "_hw_id_want_other", False):
            self._submit_hw_id_read()

    def _hw_id_read_job(self, cancel, conn):
        """Worker job: read the hardware IDs for the telemetry snapshot, which reads
        only ``self._hw_ids``. Checks again here: the connection, safe mode or the
        keyboard can change between submit and run."""
        try:
            self._hw_id_read(cancel, conn)
        finally:
            with self._hw_id_lock:
                if conn == self._hw_id_conn:
                    self._hw_id_pending = False

    def _hw_id_read(self, cancel, conn):
        if (cancel.is_set() or conn != self._hw_id_conn or not self.connected
                or self.safe_mode or not self.keeb.supports("hw_id")):
            return
        ok, ids = self.keeb.get_hw_ids()
        if not ok:
            self.log.debug("Hardware ID read failed (%d reads left): %s",
                           self._hw_id_reads_left, ids)
            return
        with self._hw_id_lock:
            if conn == self._hw_id_conn:
                self._hw_ids = dict(ids)
                if ids.get("other") is not None:
                    self._hw_id_want_other = False

    def clear_crash_record(self):
        """Erase the keyboard's crash archive; a cleared record can be reported again."""
        ok, payload = self._device_call(
            "crash_clear", lambda c: self.keeb.clear_crash_record())
        if ok:
            self._crash_scanner.forget()
        return ok, payload

    # --- boot-loop diagnostic ---------------------------------------------
    #
    # Reboot (cmd 43), wait for the keyboard to come back, read cmd 39 on both
    # halves, repeat. It looks for the intermittent boot stall that the late-boot
    # watchdog guard recovers from: such a boot resets once and archives a FRESH
    # `kind=watchdog phase=boot` record, which a deliberate reboot never does
    # (shutdown_user() disarms the watchdog first). Runs on its own thread, not as
    # a worker job: the reconnect probe that notices the keyboard coming back runs
    # on the worker too, so one long job would block the very thing it waits for.

    BOOT_LOOP_DEFAULT_ROUNDS = 50
    # Long soak runs are the point once a fix is in: a hang at 1 in 100 boots needs
    # ~300 rounds to rule out.
    BOOT_LOOP_MAX_ROUNDS = 9999
    # A boot plus one watchdog recovery (8 s) fits easily; longer means the board
    # wedged where the guard does not reach, or did not re-enumerate.
    BOOT_LOOP_RECONNECT_TIMEOUT_S = 60.0
    # The master pulls the slave's record over the split link a few seconds after
    # link-up (three tries, 2 s apart), so its record is polled for this long.
    BOOT_LOOP_SLAVE_WAIT_S = 8.0
    BOOT_LOOP_POLL_S = 1.0

    def _init_boot_loop_state(self):
        self._boot_seen = threading.Event()
        self._boot_loop_thread = None
        self._boot_loop_cancel = threading.Event()
        self._boot_loop_crashes = []      # fresh records reported while a round runs
        self._boot_loop_listening = False

    def reboot_keyboard(self):
        """Reboot both halves (cmd 43, protocol v22+); nothing is persisted."""
        return self._device_call("reboot", lambda c: self.keeb.reboot())

    def boot_loop_running(self):
        t = self._boot_loop_thread
        return bool(t is not None and t.is_alive())

    def start_boot_loop(self, rounds=BOOT_LOOP_DEFAULT_ROUNDS):
        """Start the boot-loop diagnostic; progress and the verdict arrive as events.

        Stops at the first fresh crash record, when the keyboard does not come back
        within BOOT_LOOP_RECONNECT_TIMEOUT_S, on cancel_boot_loop(), on a failed
        reboot request, or after ``rounds`` clean reboots (1..BOOT_LOOP_MAX_ROUNDS)."""
        try:
            rounds = int(rounds)
        except (TypeError, ValueError):
            return False, f"Invalid round count: {rounds!r}"
        if not 1 <= rounds <= self.BOOT_LOOP_MAX_ROUNDS:
            return False, f"Rounds must be 1..{self.BOOT_LOOP_MAX_ROUNDS}, got {rounds}"
        if not self.connected or self.paused:
            return False, "No PolyKybd connected (or paused)."
        # Pure check: this runs off the worker, and keeb.supports() may do I/O.
        if not protocol_supports(self.keeb.protocol_version, "reboot"):
            return False, ("Firmware protocol too old to reboot on request "
                           "(need v22+). Please update the PolyKybd firmware.")
        if self.boot_loop_running():
            return False, "A boot-loop test is already running."
        if not self._boot_loop_listening:
            # Observable has no unsubscribe, so one listener for the core's life;
            # it only collects while a round is running.
            self.subscribe(self._boot_loop_on_event)
            self._boot_loop_listening = True
        self._boot_loop_cancel = threading.Event()
        self._boot_loop_thread = threading.Thread(
            target=self._boot_loop_run, args=(rounds, self._boot_loop_cancel),
            name="boot-loop", daemon=True)
        self._boot_loop_thread.start()
        return True, {"rounds": rounds}

    def cancel_boot_loop(self):
        if not self.boot_loop_running():
            return False, "No boot-loop test is running."
        self._boot_loop_cancel.set()
        return True, "cancelling"

    def _boot_loop_on_event(self, name, payload):
        # The console path and any other reader of cmd 39 may report the crash
        # first, and a read of the slave's record can retire its FRESH bit for
        # later readers, so the loop listens as well as reads.
        if name == events.CRASH_DETECTED and self.boot_loop_running() and payload:
            if payload.get("fresh", True):
                self._boot_loop_crashes.append(dict(payload))

    def _boot_loop_progress(self, n, rounds, msg, **extra):
        self.log.info("Boot loop %d/%d: %s", n, rounds, msg)
        self.emit(events.BOOT_LOOP_PROGRESS, dict({"round": n, "rounds": rounds, "msg": msg}, **extra))

    def _boot_loop_finish(self, result, msg, rounds_done, boot_times, record=None):
        level = logging.WARNING if result in ("crash", "timeout", "error") else logging.INFO
        self.log.log(level, "Boot loop finished (%s): %s", result, msg)
        self.emit(events.BOOT_LOOP_DONE, {
            "ok": result == "clean", "result": result, "msg": msg,
            "rounds_done": rounds_done, "boot_times": [round(t, 2) for t in boot_times],
            "record": record})

    # Failed cmd 39 reads tolerated per half before the round is an error. Right
    # after a boot the keyboard can miss a read; a read that never succeeds means
    # the round proved nothing, which must not be reported as clean.
    BOOT_LOOP_READ_ATTEMPTS = 3

    def _boot_loop_fresh_record(self, cancel):
        """(read_ok, record): the first fresh crash record on either half after a
        reboot (or None), or (False, message) when a half could not be read."""
        if self._boot_loop_crashes:
            return True, self._boot_loop_crashes[0]
        err = None
        for _ in range(self.BOOT_LOOP_READ_ATTEMPTS):
            ok, payload = self._device_call(
                "crash_get", lambda c: self.keeb.get_crash_record(0))
            if ok:
                break
            err = payload
            if cancel.wait(self.BOOT_LOOP_POLL_S):
                return True, None
        else:
            return False, f"master crash record unreadable: {err}"
        if payload and payload.get("fresh"):
            return True, payload
        deadline = time.monotonic() + self.BOOT_LOOP_SLAVE_WAIT_S
        failures, slave_read = 0, False
        while True:
            if self._boot_loop_crashes:
                return True, self._boot_loop_crashes[0]
            ok, payload = self._device_call(
                "crash_get", lambda c: self.keeb.get_crash_record(1))
            if ok:
                slave_read = True
                if payload:
                    # Present means the master has pulled it this link-up; fresh or
                    # not, waiting longer cannot change the answer.
                    return True, (payload if payload.get("fresh") else None)
            else:
                failures, err = failures + 1, payload
            if time.monotonic() >= deadline or cancel.wait(self.BOOT_LOOP_POLL_S):
                if self._boot_loop_crashes:
                    return True, self._boot_loop_crashes[0]
                if not slave_read and failures:
                    return False, f"slave crash record unreadable: {err}"
                return True, None

    def _boot_loop_run(self, rounds, cancel):
        boot_times = []
        try:
            for n in range(1, rounds + 1):
                if cancel.is_set():
                    self._boot_loop_finish("cancelled", f"Cancelled after {n - 1} reboot(s).",
                                           n - 1, boot_times)
                    return
                self._boot_loop_crashes.clear()
                self._boot_seen.clear()
                self._boot_loop_progress(n, rounds, "rebooting")
                ok, msg = self.reboot_keyboard()
                if not ok:
                    self._boot_loop_finish("error", f"Round {n}: the reboot request failed: {msg}",
                                           n - 1, boot_times)
                    return
                t0 = time.monotonic()
                deadline = t0 + self.BOOT_LOOP_RECONNECT_TIMEOUT_S
                while not self._boot_seen.is_set():
                    if cancel.is_set():
                        self._boot_loop_finish(
                            "cancelled", f"Cancelled in round {n}, while the keyboard was rebooting.",
                            n - 1, boot_times)
                        return
                    if time.monotonic() >= deadline:
                        self._boot_loop_finish(
                            "timeout",
                            f"Round {n}: the keyboard did not come back within "
                            f"{self.BOOT_LOOP_RECONNECT_TIMEOUT_S:.0f} s. A boot hang the "
                            f"watchdog did not reset: note the status panel's percentage, then "
                            f"unplug and replug, and read the crash record afterwards.",
                            n - 1, boot_times)
                        return
                    self._boot_seen.wait(0.25)
                boot_times.append(time.monotonic() - t0)
                read_ok, record = self._boot_loop_fresh_record(cancel)
                if not read_ok:
                    self._boot_loop_finish(
                        "error", f"Round {n}: {record}. The round proves nothing, so "
                                 f"it is not counted as clean.", n - 1, boot_times)
                    return
                if record:
                    self._boot_loop_finish(
                        "crash", f"Round {n}: a boot problem was recorded (fresh "
                                 f"{record.get('kind', '?')} record on the "
                                 f"{record.get('side', '?')} half).",
                        n, boot_times, record=record)
                    return
                self._boot_loop_progress(n, rounds, f"clean boot in {boot_times[-1]:.1f} s",
                                         boot_s=round(boot_times[-1], 2))
            self._boot_loop_finish(
                "clean", f"{rounds} reboot(s), no boot problem. Boot took "
                         f"{min(boot_times):.1f}–{max(boot_times):.1f} s.",
                rounds, boot_times)
        except Exception as e:  # noqa: BLE001 — a bug here must still end the run visibly
            self.log.exception("Boot loop failed")
            self._boot_loop_finish("error", f"Boot loop failed: {type(e).__name__}: {e}",
                                   len(boot_times), boot_times)

    # --- dynamic macros ---------------------------------------------------
    #
    # Deliberately whole-buffer rather than per-macro: the bodies share one NUL
    # delimited buffer, so writing macro 3 means rewriting everything after it. Reading
    # it, editing in memory and writing it back is the only shape that cannot corrupt a
    # neighbour, and at ~2 KB it is a handful of reports either way.

    def macro_list(self, strict=False):
        """Every macro: label, decoded steps, and the plain text when it is text.

        A look that cannot be read shows as no label; with `strict` it fails the call
        instead, for the assistant's undo log, which must not record a made-up look.

        One call, because an editor needs all of it to draw a list and the alternative
        is sixteen round trips through the worker for something that is two reads.
        """
        from polyhost.services import macro_body

        ok, info = self._device_call("macro_info", lambda c: self.keeb.get_macro_info())
        if not ok:
            return False, info
        ok, buf = self._device_call(
            "macro_read", lambda c, n=info["capacity"]: self.keeb.read_macro_buffer(n))
        if not ok:
            return False, buf
        bodies = macro_body.split_buffer(buf, info["count"])
        macros = []
        for i, body in enumerate(bodies):
            ok_l, look = self._device_call(
                "macro_look_get", lambda c, i=i: self.keeb.get_macro_look(i))
            if not ok_l or not isinstance(look, dict):
                if strict:
                    return False, f"cannot read the look of macro {i}: {look}"
                look = {"label": "", "style": 0, "icon": 0}
            steps = macro_body.decode(body)
            macros.append({
                "id": i,
                "label": look.get("label", ""),
                "style": look.get("style", 0),
                "icon": look.get("icon", 0),
                "bytes": len(body),
                "text": macro_body.to_text(steps),
                "steps": [{"kind": s.kind, "code": s.code, "ms": s.ms} for s in steps],
            })
        return True, {**info, "macros": macros}

    def macro_set(self, macro_id, *, text=None, steps=None, label=None,
                  style=None, icon=None):
        """Replace one macro's body and/or its keycap look.

        `text` and `steps` are alternatives; passing neither leaves the body alone,
        which is how a look-only edit avoids re-streaming the whole buffer.

        The look is caption + style + icon and travels as ONE write, so it can never be
        half-applied. Passing only some of the three therefore has to read the current
        look first and carry the rest forward, rather than defaulting the omitted
        fields -- otherwise setting a caption would silently reset the style.
        """
        from polyhost.services import macro_body

        try:
            macro_id = int(macro_id)
        except (TypeError, ValueError):
            return False, f"Invalid macro id: {macro_id!r}"

        if text is not None or steps is not None:
            ok, info = self._device_call("macro_info", lambda c: self.keeb.get_macro_info())
            if not ok:
                return False, info
            if not 0 <= macro_id < info["count"]:
                return False, f"macro {macro_id} out of range (0..{info['count'] - 1})"
            ok, buf = self._device_call(
                "macro_read", lambda c, n=info["capacity"]: self.keeb.read_macro_buffer(n))
            if not ok:
                return False, buf
            bodies = macro_body.split_buffer(buf, info["count"])
            try:
                if steps is not None:
                    bodies[macro_id] = macro_body.encode_steps(
                        [macro_body.Step(**s) for s in steps])
                else:
                    bodies[macro_id] = macro_body.encode_text(text)
                packed = macro_body.join_buffer(bodies, info["capacity"])
            except (macro_body.MacroError, TypeError) as e:
                return False, str(e)
            ok, msg = self._device_call(
                "macro_write", lambda c, d=packed: self.keeb.write_macro_buffer(d))
            if not ok:
                return False, msg

        if label is not None or style is not None or icon is not None:
            cur = {"label": "", "style": 0, "icon": 0}
            if label is None or style is None or icon is None:
                ok, got = self._device_call(
                    "macro_look_get", lambda c, i=macro_id: self.keeb.get_macro_look(i))
                if not ok:
                    return False, got
                if isinstance(got, dict):
                    cur = got
            new_label = cur.get("label", "") if label is None else label
            new_style = cur.get("style", 0) if style is None else int(style)
            new_icon = cur.get("icon", 0) if icon is None else int(icon)
            ok, msg = self._device_call(
                "macro_look_set",
                lambda c, i=macro_id, t=new_label, st=new_style, ic=new_icon:
                    self.keeb.set_macro_look(i, t, st, ic))
            if not ok:
                return False, msg
        return True, "ok"

    # The look the firmware gives an empty slot (poly_macro_seed_defaults() in
    # keys_com/poly_macro.c): the slot's Mayan numeral (U+1D2E0 + id) over "Macro".
    # The firmware seeds it only at boot, so a clear writes it itself.
    STOCK_MACRO_LABEL = "Macro"
    STOCK_MACRO_ICON_BASE = 0x1D2E0

    def macro_clear(self, macro_id):
        """Empty one macro's body and give its keycap the stock look back."""
        from polyhost.device.command_ids import MacroStyle
        try:
            macro_id = int(macro_id)
        except (TypeError, ValueError):
            return False, f"Invalid macro id: {macro_id!r}"
        return self.macro_set(macro_id, text="", label=self.STOCK_MACRO_LABEL,
                              style=MacroStyle.ICON.value,
                              icon=self.STOCK_MACRO_ICON_BASE + macro_id)

    def mock_keycaps(self, modifier=0):
        """What the mock keyboard shows on its keycaps under ``modifier``, for the
        developer board view (gui/mock_board_dialog.py).

        The mock is the primary device (``dev_mock_primary``) or the secondary one
        (``dev_mock_enabled``). JSON-serializable, so a ``--connect`` client gets the
        same answer over RPC; read on the worker, so a send in progress is never
        seen half done. ``(False, msg)`` when no mock is running."""
        mock = next((e.device for e in self.device_mgr.all_entries
                     if hasattr(e.device, "firmware")), None)
        if mock is None:
            return False, ("No mock keyboard is running. Enable dev_mock_enabled "
                           "(beside the keyboard) or dev_mock_primary (instead of it).")

        def read(cancel):
            import base64
            from polyhost.device.keys import Modifier
            mod = Modifier(int(modifier))
            images = {}
            for kc in list(range(0x04, 0x66)) + list(range(0xE0, 0xE8)):
                bitmap = mock.get_display_bitmap(kc, mod)
                if bitmap:
                    images[str(kc)] = base64.b64encode(bitmap).decode("ascii")
            fw = mock.firmware
            return True, {
                "primary": mock is self.keeb,
                "protocol": mock.protocol_version,
                "overlays_enabled": fw.overlays_enabled,
                "modifier": mod.value,
                "images": images,
                "base_layer": mock.base_layer(),
                "stats": {"image_reports": fw.image_reports, "fill_reports": fw.fill_reports,
                          "mapping_reports": fw.mapping_reports,
                          "control_reports": fw.control_reports},
                "refused": [r.reason for r in fw.refused][-20:],
            }
        return self._device_call("mock_keycaps", read)

    def replay_startup_anim(self):
        return self._device_call(
            "replay_startup_anim", lambda c: self.keeb.replay_startup_anim())

    def enable_overlays(self):
        def job(_cancel):
            result = self.keeb.enable_overlays()
            ok = result[0] if isinstance(result, tuple) and len(result) == 2 else True
            if ok and self._headless():
                self._cancel_headless_disable_retry()
            return result
        return self._device_call("enable_overlays", job)

    def _cancel_headless_disable_retry(self):
        """On the worker: a confirmed ENABLE ends a pending DISABLE retry, and a
        DISABLE queued before it no longer runs (the generation changes)."""
        with self._pending_mapping_lock:
            self._headless_gen = getattr(self, "_headless_gen", 0) + 1
            if getattr(self, "_headless_retry_action", None) == "disable":
                self._headless_retry_at = None

    def disable_overlays(self):
        before = getattr(self, "_headless_sent", None)
        return self._device_call("disable_overlays", lambda c: self._forget_headless_send(
            before, self.keeb.disable_overlays()))

    def reset_overlays(self):
        before = getattr(self, "_headless_sent", None)
        return self._device_call("reset_overlays_and_usage", lambda c: self._forget_headless_send(
            before, self.keeb.reset_overlays_and_usage()))

    def _forget_headless_send(self, before, result):
        """On the worker, inside the disable or reset job (so before a queued send
        can run): after a disable or reset the keyboard confirmed, nothing the host
        sent is shown, and a later set change must not send it again. `before` is
        the send recorded when the call started; a newer one recorded meanwhile
        (each send stores a new list) is kept."""
        ok = result[0] if isinstance(result, tuple) and len(result) == 2 else True
        if ok and getattr(self, "overlay_handler", None) is None:
            with self._pending_mapping_lock:
                if getattr(self, "_headless_sent", None) is before:
                    self._headless_sent = None
                    self._headless_retry_at = None
        return result

    def keymap_layer_count(self):
        return self._device_call(
            "keymap_layer_count", lambda c: self.keeb.get_dynamic_layer_count())

    def keymap_layer_names(self):
        """Names for the host-remappable layers, straight from the keyboard (v14+).

        Empty list on firmware too old to answer; the layout editor then falls back
        to the shipped LAYER_TAGS fallback."""
        return self._device_call(
            "keymap_layer_names", lambda c: self.keeb.get_layer_names())

    def keymap_default_layer(self):
        return self._device_call(
            "keymap_default_layer", lambda c: self.keeb.get_default_layer())

    def keymap_buffer(self):
        return self._device_call(
            "keymap_buffer", lambda c: self.keeb.get_dynamic_buffer())

    def keymap_set(self, layer, row, col, keycode):
        """Write one key and, when it is on the default layer, ring it once so the
        change is visible on the board (docs/tutorials-plan.md, step 1)."""
        try:
            layer, row, col, keycode = int(layer), int(row), int(col), int(keycode)
        except (TypeError, ValueError):
            return False, f"Invalid key: {layer!r}, {row!r}, {col!r}, {keycode!r}"
        return self._device_call(
            "keymap_set", lambda c: self._keymap_set_and_ring(layer, row, col, keycode))

    def _keymap_set_and_ring(self, layer, row, col, keycode):
        """Worker: the write, then the ring. A ring that is refused or not supported
        does not change the write's result."""
        ok, msg = self.keeb.set_dynamic_keycode(layer, row, col, keycode)
        if ok:
            self._ring_edited_key(layer, row, col)
        return ok, msg

    def _ring_edited_key(self, layer, row, col):
        """Worker: one ripple on (row, col), only on the default layer. On another
        layer the keycap shows the old legend until that layer is held."""
        if not self.keeb.supports("key_attention"):
            return
        ok, base = self.keeb.get_default_layer()
        if not ok or base != layer:
            return
        from polyhost.device.poly_kybd import KEY_ATTENTION_PERIOD_MIN_MS
        rok, rmsg = self._manual_ring(
            lambda: self.keeb.key_attention(row, col, 1, KEY_ATTENTION_PERIOD_MIN_MS))
        if not rok:
            self.log.debug("No ring on the edited key (%d, %d): %s", row, col, rmsg)

    def get_fw_version(self):
        """Firmware version read LIVE from the keyboard (HID cmd 0x43).

        ⚠️ This deliberately does device I/O rather than returning the cached
        ``keeb.get_sw_version()`` string parsed at the last GET_ID. The whole
        reason to ask is to find out what is *running right now* — typically
        straight after a flash — and a cache cannot answer that: the reconnect
        probe is suspended for the duration of a flash (``worker.exclusive()``),
        so the cached value is pinned to the state before it. It reported the
        pre-flash version after a firmware update had demonstrably installed, and
        was believed (field, 2026-08-05).

        Failing loudly is part of the fix: while the worker is suspended
        ``_device_call`` returns the "suspended" error instead of a stale string,
        which is the honest answer to "what is on the keyboard" mid-flash.
        """
        ok, payload = self._device_call(
            "fw_version", lambda c: hid_fw_up.get_fw_version(self.keeb.hid))
        if not ok:
            return False, payload
        if not payload:
            return False, "The keyboard did not answer the firmware-version query."
        return True, payload

    def execute_commands(self, lines):
        """Queue a (cancel-aware) command script across every device entry.

        Unless key injection is allowed (host in developer mode), the
        ``press``/``release`` commands are stripped here so a command file (or
        the ``commands.execute`` control RPC) can never drive arbitrary
        keystrokes on a production host.
        """
        lines = list(lines)
        if not self.allow_key_injection:
            lines, dropped = strip_key_injection(lines)
            if dropped:
                self.log.warning(
                    "Ignoring %d key-injection command(s) (press/release): host "
                    "not running in developer mode (--dev).", dropped)

        def _job(cancel):
            for entry in self.device_mgr.all_entries:
                if cancel.is_set():
                    return
                entry.device.execute_commands(list(lines), cancel)
        self.worker.submit("execute_commands", _job)
        return True

    # ------------------------------------------------------------------
    # User overlay sets (services/user_overlays, docs/mcp-server-plan.md v2)
    # ------------------------------------------------------------------

    def user_overlay_list(self):
        """[{app, keys}] of the user's overlay sets. No device I/O."""
        from polyhost.services import user_overlays
        return True, user_overlays.list_sets()

    def user_overlay_get(self, app):
        """The bindings of `app`'s set, or None when it has none."""
        from polyhost.services import user_overlays
        try:
            data = user_overlays.load_set(app)
        except user_overlays.UserOverlayError as e:
            return False, str(e)
        return True, (data or {}).get("bindings")

    def user_overlay_set(self, app, bindings, merge=False, expires_in_s=None):
        """Write `app`'s set (merge: add to it, a binding for the same key and
        modifiers replaces the old one) and send it if that app is in front.

        `expires_in_s` (1..MAX_EXPIRY_S) makes the new bindings timed: they are
        merged in, and after that many seconds the binding each replaced comes back
        (user_overlays.expire, run by the tick). The time is stored in the set file,
        so it also ends after a restart."""
        from polyhost.services import user_overlays
        # expires_at and restore are written by the store only (save_set); a
        # caller sets a time with expires_in_s, which has the bound below.
        if any(isinstance(b, dict) and {"expires_at", "restore"} & set(b)
               for b in (bindings or [])):
            return False, "a binding has no expires_at or restore; use expires_in_s"
        expires_at = None
        if expires_in_s is not None:
            limit = user_overlays.MAX_EXPIRY_S
            if (isinstance(expires_in_s, bool) or not isinstance(expires_in_s, (int, float))
                    or not 1 <= expires_in_s <= limit):
                return False, f"expires_in_s is a number of seconds from 1 to {limit}"
            expires_at = time.time() + expires_in_s
            merge = True
        try:
            # The whole load-merge-save under one lock: two connections merging at
            # once would otherwise both read the old set and one binding be lost.
            # The rebuild is under the lock too, so two edits publish their
            # mappings in the order they wrote their sets.
            with self._user_overlay_lock:
                keep = None
                if merge:
                    keep = (user_overlays.load_set(app) or {}).get("bindings") or []
                    bindings = list(bindings or [])
                result = user_overlays.save_set(app, bindings, keep=keep,
                                                expires_at=expires_at)
                self._apply_user_overlays()
        except user_overlays.UserOverlayError as e:
            return False, str(e)
        except OSError as e:
            return False, f"cannot write the overlay set: {e}"
        return True, result

    def user_overlay_clear(self, app, key=None, mods=None):
        """Remove one binding of `app`'s set, or the whole set when `key` is None."""
        from polyhost.services import user_overlays
        try:
            with self._user_overlay_lock:
                removed = self._user_overlay_clear_locked(user_overlays, app, key, mods)
                if removed:
                    self._apply_user_overlays()
        except user_overlays.UserOverlayError as e:
            return False, str(e)
        except OSError as e:
            return False, f"cannot change the overlay set: {e}"
        return True, {"removed": removed}

    @staticmethod
    def _user_overlay_clear_locked(user_overlays, app, key, mods):
        """Remove `app`'s set, or one binding of it. Call with _user_overlay_lock held."""
        if key is None:
            return user_overlays.remove_set(app)
        # A keycode name with mods, or a physical key name (follow "key").
        return user_overlays.remove_binding(app, key, mods)

    def user_overlay_preview(self, app, mods=None, layer=0, bindings=None):
        """PNG bytes (base64) of both halves as `app` would show them: the image of
        every key while `layer` is active. Reads the keymap from the keyboard.

        `bindings` (a dry run) are drawn as if merged into `app`'s set, in a temporary
        folder: nothing is stored and nothing is sent to the keyboard."""
        from polyhost.services import user_overlays, overlay_preview
        try:
            app = user_overlays.check_app(app)
            mod = user_overlays.modifier(mods)
            layer = int(layer or 0)
        except user_overlays.UserOverlayError as e:
            return False, str(e)
        except (TypeError, ValueError):
            return False, f"Invalid layer: {layer!r}"
        if bindings is not None:
            import tempfile
            with tempfile.TemporaryDirectory(prefix="polykybd-preview-") as tmp:
                try:
                    keep = (user_overlays.load_set(app) or {}).get("bindings") or []
                    user_overlays.save_set(app, list(bindings), root=tmp, keep=keep)
                    trial = user_overlays.files_for(app, tmp)
                    stored = user_overlays.files_for(app)
                except user_overlays.UserOverlayError as e:
                    return False, str(e)
                except OSError as e:
                    return False, f"cannot draw the preview: {e}"
                return self._user_overlay_preview(app, mod, layer, stored, trial)
        return self._user_overlay_preview(app, mod, layer)

    def _user_overlay_preview(self, app, mod, layer, stored=(), trial=None):
        """The body of user_overlay_preview. With `trial`, those files take the
        place of the stored set's files (`stored`)."""
        from polyhost.services import user_overlays, overlay_preview
        ok, count = self.keymap_layer_count()
        if not ok:
            return False, count
        if not 0 <= layer < int(count):
            return False, f"layer {layer} out of range (0..{int(count) - 1})"
        ok, buffer = self.keymap_buffer()
        if not ok:
            return False, buffer
        rows, cols = self._matrix()
        cells = rows * cols
        full = list(buffer or [])
        buffer = full[layer * cells:(layer + 1) * cells]
        if layer:
            # A transparent key shows the key of the layer below. With one layer held
            # over the default layer, that is the default layer's key.
            from polyhost.device.keys import KeyCode
            ok, base = self.keymap_default_layer()
            if not ok:
                return False, base
            if isinstance(base, bool) or not isinstance(base, int) or not 0 <= base < int(count):
                return False, f"the keyboard reported default layer {base!r}"
            under = full[base * cells:(base + 1) * cells]
            buffer = [under[i] if code == KeyCode.KC_TRANSPARENT.value and i < len(under)
                      else code for i, code in enumerate(buffer)]
        files = []
        if app != user_overlays.ALL_APPS:
            entry = self.mapping.get(overlay_preview.entry_key(app, self.mapping) or "", {})
            names = entry.get("overlay") or []
            names = [names] if isinstance(names, str) else list(names)
            files = [get_overlay_path(n) for n in names]
        star = None
        if trial is not None:
            if app == user_overlays.ALL_APPS:
                star = trial
            else:
                files = [f for f in files if f not in stored] + list(trial)
        files = self._with_star_set(files, star)
        try:
            png = overlay_preview.render_board(files, buffer, mod)
        except Exception as e:  # noqa: BLE001 -- a preview must not take the core down
            self.log.warning("Overlay preview failed: %s", e)
            return False, f"the preview failed: {e}"
        import base64
        return True, {"png_base64": base64.b64encode(png).decode("ascii")}

    def settings_get(self, key):
        return self.poly_settings.get(key)

    def settings_list(self):
        """All settings as a plain dict (for the client's settings dialog)."""
        return dict(self.poly_settings.get_all())

    def settings_set(self, key, value, source="core"):
        """Set one known setting and persist. Returns (ok, msg). ``source`` names
        the writer in the settings log line (``PolySettings.save``)."""
        alls = self.poly_settings.get_all()
        if key not in alls:
            return False, f"Unknown setting '{key}'"
        alls[key] = value
        saved = self.poly_settings.set_all(alls, source=source)
        self.note_settings_changed([key])
        if not saved:
            # Applied in this process, but anything reading the FILE (the
            # tray's own read_setting() calls, the next start) still sees the
            # old value, so the caller must not report it as saved.
            return False, (f"'{key}' is applied but could not be saved to the "
                           "settings file; see the log")
        return True, key

    def note_settings_changed(self, keys=None):
        """Apply the side effects a settings change has on the live device.

        ⚠️ Both writers land here, and there are exactly two: ``settings_set``
        (polyctl and the client-mode dialog) and the in-process settings dialog,
        which writes the file directly and then calls this. A side effect added
        to only one of them is a setting that behaves differently depending on
        whether the GUI happens to be a daemon client — which is how enabling
        ``unicode_send_composition_mode`` mid-session came to do nothing at all
        until the next reconnect.

        ``keys`` None means "anything in the dialog may have changed", which is
        all the in-process dialog knows."""
        if keys is None or self._BRIGHTNESS_SETTING_KEYS.intersection(keys):
            # Takes effect now instead of on the next 10-min cycle.
            self.refresh_daylight_brightness()
        if keys is None or "unicode_send_composition_mode" in keys:
            self._refresh_unicode_watch()
        if keys is None or self._GENERIC_ICON_SETTING_KEYS.intersection(keys):
            self._forget_generic_overlays()
        if keys is None or "dev_force_hid_link" in keys:
            self._refresh_link_choice()
        if (keys is not None and "emoji_search_dict_file" in keys
                and self.poly_settings.get("emoji_search_dict_file")):
            # A newly set dictionary file goes on the retry list, whichever writer
            # set it and whether or not a keyboard is connected now: the pass then
            # writes it even when its version equals what slot 9 reports (two user
            # builds share one). The list is cleared only by a successful write,
            # so it survives a reconnect, and the pass skips it on a keyboard
            # without slot 9.
            from polyhost.services import emojidict
            self._fontpack_failed[emojidict.BUNDLE_ID] = "dictionary file chosen, not written yet"
        if (keys is not None and {"emoji_search_dict", "emoji_search_dict_file"}.intersection(keys)
                and self._fw_actions_allowed() and self._has_emojidict_slot()):
            # Flash the newly chosen dictionary now. The shared bundle pass picks it
            # because slot 9 no longer matches (or from the retry list above); it is
            # a deliberate choice, so it runs even with fontpack_auto_flash off. Not
            # on keys None: every writer names the keys it changed (the in-process
            # dialog too). Not on firmware without slot 9: the pass would flash only
            # the OTHER stale bundles.
            self.sync_fontpack()
        if ((keys is None or "agents_enabled" in keys)
                and getattr(self, "_agent_keys", None) is not None
                and not self.poly_settings.get("agents_enabled")):
            # Turned off: the periodic stops, so it cannot clear the keys itself.
            self._clear_agent_keys()
        if ((keys is None or "agents_enabled" in keys)
                and getattr(self, "_cloud_relay_lock", None) is not None):
            self._apply_cloud_relay()
        if ((keys is None or {"browser_url_detection", "browser_report_local_enabled",
                              "browser_report_port", "browser_report_token"} & set(keys))
                and getattr(self, "browser_url_source", None) is not None):
            # A new port or token applies at once: the extension's Options and
            # the host can be changed together without restarting the app.
            self.browser_url_source.restart_if_changed()
        from polyhost.services import game_assets
        if keys is None or game_assets.SETTING_KEYS.intersection(keys):
            # The next send of an opted-in overlay builds again; reset() makes
            # the window tick re-send, so that happens now if the game is in front.
            game_assets.reset(self.poly_settings.get)

    def _hid_link_forced(self) -> bool:
        """The ``dev_force_hid_link`` setting: raw HID only, no pipe probe."""
        return bool(self.poly_settings.get("dev_force_hid_link"))

    def pipe_port_for_update(self):
        """The serial port a firmware update sends its chunks on, or None for
        HID. The one place every flash path asks, and it reads the setting
        itself: a probe already running on the worker when the setting was
        turned on can still write the port into the cache after
        _refresh_link_choice() cleared it, so the cache alone is not the
        answer while the setting is on."""
        if self._hid_link_forced():
            return None
        return (self.keeb.get_pipe_info() or {}).get("port")

    def _refresh_link_choice(self):
        """Apply ``dev_force_hid_link`` to the live connection: forced on, the
        keyboard reads as HID only at once; forced off, the cached transport is
        dropped and the next steady-state probes look for the pipe again, so
        neither direction needs a reconnect. Runs on whichever thread the
        settings writer is on; the keyboard layer's two setters touch no
        device, and the probe itself happens on the worker's next cycle."""
        if self._hid_link_forced():
            self.keeb.use_hid_only()
        else:
            self.keeb.forget_bulk_pipe()
            self._pipe_probes_left = PIPE_PROBE_RETRIES

    _GENERIC_ICON_SETTING_KEYS = frozenset({
        # ⚠️ The two outer switches belong here as much as the inner ones, and
        # for the SAME reason rather than for tidiness: turning `fill_gaps` on
        # mid-session changes what a templated app should be showing, and the
        # tick would otherwise read the cached signature and report it as
        # already on the device. `_forget_generic_overlays` clears exactly that.
        "generic_overlays_enabled", "generic_overlays_fill_gaps",
        # And `fill_shortcuts`, for the same reason: the client-mode dialog
        # sends one key at a time (`settings_set`), so a switch missing here
        # took effect only at the next app switch.
        "generic_overlays_fill_shortcuts",
        "shortcut_icons_enabled", "shortcut_icon_auto_fetch",
        "shortcut_icon_height", "shortcut_icon_placement",
    })

    def _forget_generic_overlays(self):
        """Re-harvest and re-render after a settings change.

        ⚠️ Both caches AND the device signature, because each one alone leaves
        the change invisible. A plan built while auto-fetch was off carries no
        icons and nothing would ever ask again; and a height or corner change
        alters the PIXELS while the source names the signature is built from may
        be unchanged, so the tick would report the new masks as already on the
        device. (`shortcut_overlays.source_name` puts the height and corner in
        the MRU key for the same reason, one layer down.)
        """
        if self._app_icons is not None:
            # ⚠️ `forget_misses`, NOT `forget` -- which does not exist on this
            # fetcher and raised AttributeError here, BEFORE the two lines
            # below, so no generic-icon setting took effect at all mid-session
            # (Greptile, #240). The suite missed it because the fixture is a
            # bare MagicMock, which answers any attribute; the tests now pass
            # `spec=` so a nonexistent method fails there too.
            self._app_icons.forget_misses()
        if self._shortcut_icons is not None:
            self._shortcut_icons.forget()
        self._generic_on_device = None
        # ⚠️ And make the BOARD follow, not just the host's caches. Turning a
        # switch OFF means no generic send will happen, so whatever is already
        # mapped on the keycaps stays there until the next app switch -- a
        # setting that visibly does nothing, which is the failure this repo
        # keeps recording. `force_resend` makes the next tick re-evaluate the
        # window as if it had changed, so a templated app re-sends its template
        # (which re-programs the pool) and an untemplated one disables overlays.
        #
        # Unconditional rather than only-on-OFF: whether anything generic will
        # be drawn under the new settings is the tick's job to work out, not
        # this hook's. The cost is one overlay send per Settings-dialog OK.
        if self.overlay_handler is not None:
            self.overlay_handler.force_resend()

    def _refresh_unicode_watch(self):
        """Start the settle watcher and re-assert the mode after the setting was
        turned on mid-session.

        The watcher is otherwise armed only in the post-connect flow, and only
        when the setting was already on — so a user who connects with it off and
        enables it later had no watcher, and the keyboard kept whatever unicode
        mode it was last told, indefinitely. Turning it OFF stops nothing on
        purpose: the watcher re-reads the setting every pass (it can be turned
        back on) and pushes nothing while it is off."""
        if not self.poly_settings.get("unicode_send_composition_mode"):
            return
        self._start_wincompose_settle()
        if not self.connected:
            return   # the post-connect flow will assert it
        from polyhost.input.unicode_input import get_input_method
        self._apply_unicode_mode(get_input_method())

    # ------------------------------------------------------------------
    # Telemetry (anonymous usage census)
    # ------------------------------------------------------------------

    def _create_telemetry(self, mode):
        """Build the reporter, minting + persisting the install id on first use.

        The id is generated here rather than at first ping so that
        `polyctl telemetry status` can show the user exactly what identifies
        their install before anything is ever sent."""
        install_id = self.poly_settings.get("telemetry_install_id")
        if not install_id:
            install_id = telemetry_svc.new_install_id()
            try:
                self.settings_set("telemetry_install_id", install_id, source="telemetry")
            except Exception:  # a read-only config must not break startup
                self.log.debug("Could not persist telemetry install id",
                               exc_info=True)
        return telemetry_svc.TelemetryReporter(
            self.log, install_id,
            snapshot_fn=self._telemetry_snapshot,
            enabled_fn=lambda: bool(self.poly_settings.get("telemetry_enabled")),
            endpoint_fn=lambda: self.poly_settings.get("telemetry_endpoint") or "",
            mode=mode)

    def _telemetry_snapshot(self):
        """(status, fontpack versions) — both read from cache, no device I/O,
        so the reporter thread can call this without touching the worker."""
        # getattr, matching fontpack_bundle_status and _fontpack_autocheck_job.
        # PolyKybd always defines the attribute, so this is consistency rather
        # than a live bug — but the callers swallow exceptions, so if a device
        # object ever lacked it the whole device block would vanish from the
        # ping with no trace, and all three reads should fail the same way.
        status = dict(self.get_status())
        # Raw IDs; build_payload() hashes them and sends only the hashes. The
        # emulated primary (dev_mock_primary) is not a keyboard: it sends none.
        hw_ids = {} if getattr(self, "_mock_primary", False) else (
            getattr(self, "_hw_ids", None) or {})
        status["hw_ids"] = [v for v in (hw_ids.get("own"), hw_ids.get("other")) if v]
        return (status,
                dict(getattr(self.keeb, "fontpack_bundle_versions", None) or {}))

    def _log_telemetry_notice(self):
        """One INFO line per start saying what the telemetry state is.

        ⚠️ This line is part of the DISCLOSURE, not debug output — since the
        first-run dialog was removed there is no in-app consent step, so this and
        the release notes are how a user learns telemetry is on. Do not gate it
        on an "already told them" flag, downgrade it to debug, or drop it in a
        logging cleanup: repeating it every start is the point, and it is the
        only disclosure a headless daemon can make. See docs/telemetry.md."""
        if self.poly_settings.get("telemetry_enabled") and \
                self.poly_settings.get("telemetry_endpoint"):
            self.log.info(
                "Telemetry: ON — one anonymous ping/day (host+firmware version, "
                "OS, event counts; no window titles, app names or location). "
                "Turn off in Settings or `polyctl telemetry disable`; see what "
                "would be sent with `polyctl telemetry preview`.")
        else:
            self.log.info("Telemetry: off.")

    def start_telemetry(self):
        """Start the census thread. Call it wherever ``worker.start()`` is
        called (the hosts construct the core with ``start_worker=False`` and
        start it themselves once their own wiring is in place)."""
        self.telemetry.start()

    def telemetry_status(self):
        return self.telemetry.status()

    def telemetry_preview(self):
        return self.telemetry.preview()

    def telemetry_set_enabled(self, enabled):
        return self.settings_set("telemetry_enabled", bool(enabled))

    def telemetry_send_now(self):
        """Force a ping now (ignores the daily throttle). Used by
        `polyctl telemetry send` to verify an endpoint works."""
        ok, msg = self.telemetry.maybe_send(force=True)
        return bool(ok), msg

    # ------------------------------------------------------------------
    # Firmware flash + host self-update (headless / polyctl)
    # ------------------------------------------------------------------

    def _fw_actions_allowed(self):
        """Firmware flash/apply gate: a present device (even on a mismatched
        protocol) that isn't paused. Mirrors PolyHost._fw_actions_allowed —
        do NOT gate on self.connected (a protocol-mismatched keyboard must
        still be flashable)."""
        return (self.connected or self.device_present) and not self.paused

    def flash_firmware(self, path, apply=False):
        """Flash a firmware ``.bin`` (optionally apply it) as a worker job.

        Gating + file validation happen synchronously and return the uniform
        ``(ok, payload)`` contract — a bad file / absent device fails fast.
        Once accepted the upload runs on the HID worker (its single thread
        naturally blocks the reconnect probe for the duration, so no
        ``exclusive()`` is needed) and streams progress as
        ``fw_flash_progress`` / ``fw_apply_progress`` events with a terminal
        ``fw_flash_done`` / ``fw_apply_done``."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused) — cannot flash."
        try:
            with open(path, "rb") as f:
                fw_bytes = f.read()
        except OSError as e:
            return False, f"Cannot read firmware file: {e}"
        ok, msg = hid_fw_up.validate_rp2040_firmware(fw_bytes)
        if not ok:
            return False, f"Not a valid RP2040 image: {msg}"
        ok, msg = hid_fw_up.validate_polykybd_firmware(fw_bytes)
        if not ok:
            return False, f"Not a PolyKybd firmware: {msg}"
        # Counts the ATTEMPT, not the outcome — whether it worked is already
        # visible in the next ping's fw_version, and an attempt that never
        # produces a new version is exactly the case worth seeing.
        self.telemetry.note("fw_flashes")

        def _job(cancel):
            cancel_flag = [False]

            def _flash_progress(pct, m):
                if cancel.is_set():
                    cancel_flag[0] = True      # relay supersede/suspend to hid_fw_up
                self.emit("fw_flash_progress", {"pct": pct, "msg": m})

            # The chunks go over the bulk pipe when the probe found one (the port
            # is a plain string, so the job needs no device object for it); BEGIN,
            # SIGNATURE, COMMIT and APPLY stay on HID. hid_fw_up falls back to HID
            # from the keyboard's cursor if the pipe stops mid-stream.
            pipe_port = self.pipe_port_for_update()
            fok, fmsg = hid_fw_up.flash_firmware(
                self.keeb.hid, path, progress_cb=_flash_progress, cancel_flag=cancel_flag,
                pipe_port=pipe_port)
            self.emit("fw_flash_done", {"ok": bool(fok), "msg": fmsg})
            if fok and apply:
                aok, amsg = hid_fw_up.apply_staged_firmware(
                    self.keeb.hid,
                    progress_cb=lambda pct, m: self.emit(
                        "fw_apply_progress", {"pct": pct, "msg": m}))
                self.emit("fw_apply_done", {"ok": bool(aok), "msg": amsg})

        # No coalesce_key: a flash must never be superseded by a later job.
        self.worker.submit("fw_flash", _job)
        return True, {"queued": True, "apply": bool(apply)}

    def _flash_resource(self, path, *, job_name, noun, validate, run, kind,
                        telemetry_counter=None):
        """Shared body of every resource flash that rides the font-pack transport.

        The font-pack bundle, the doom game data (``.whx``) and the doom engine
        pack (``.plyx``) all take the same route to the keyboard (BEGIN and COMMIT
        over HID, the chunks over the bulk pipe when :meth:`pipe_port_for_update`
        names one, else over HID) and differ in
        only four things — the "cannot read" noun, the validator, how the flash
        engine is invoked, and the ``kind`` tag on the events. Everything else is
        identical and lives here: the firmware-action gate, fail-fast reading +
        validation returning the uniform ``(ok, payload)`` contract, the
        **uncoalesced** worker job, the cancel relay into the flash engine, and
        the ``fontpack_flash_progress`` / ``fontpack_flash_done`` event pair that
        ``polyctl`` and the tray render their wording from (via ``kind``).

        ``run(data, progress_cb, cancel_flag)`` performs the actual upload and
        returns the engines' ``(ok, msg, commit_status)``; it is a closure rather
        than a set of flags because the engines genuinely disagree on their
        argument (``flash_fontpack`` re-opens the path, the doom flashers take the
        read bytes). The ``commit_status`` is discarded here on purpose: only the
        multi-bundle pass (``_fontpack_flash_bundles_job``) acts on it, to tell a
        lost COMMIT acknowledgement apart from a real refusal and decide whether to
        queue a retry. A single explicit flash has nothing to retry into — its
        caller asked for exactly this one upload and gets the plain verdict."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused) — cannot flash."
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            return False, f"Cannot read {noun}: {e}"
        ok, msg = validate(data)
        if not ok:
            return False, msg
        if telemetry_counter is not None:
            self.telemetry.note(telemetry_counter)

        def _job(cancel):
            progress, cancel_flag = flash_progress_relay(self.emit, cancel, kind)
            fok, fmsg, _status = run(data, progress, cancel_flag)
            self.emit("fontpack_flash_done",
                      {"ok": bool(fok), "msg": fmsg, "kind": kind})

        # No coalesce_key: a flash must never be superseded by a later job.
        self.worker.submit(job_name, _job)
        return True, {"queued": True}

    def flash_fontpack(self, path, bundle_id=0):
        """Flash an external-flash ``.plyf`` font-pack bundle as a worker job.

        ``bundle_id`` selects the fixed flash slot (the bundle's index in
        res/fontpack/bundles.json); 0 by default. Same shape as
        :meth:`flash_firmware` minus the apply step — the firmware re-loads fonts
        in place on COMMIT (no reboot). Gating + header validation happen
        synchronously (uniform ``(ok, payload)``); the upload then streams
        ``fontpack_flash_progress`` events with a terminal ``fontpack_flash_done``."""
        return self._flash_resource(
            path,
            job_name="fontpack_flash",
            noun="font-pack file",
            validate=hid_fontpack.validate_fontpack,
            # The bundle flasher re-opens the path itself (it streams the file).
            run=lambda data, progress, flag: self._flash_fontpack_checked(
                path, bundle_id, progress, flag),
            kind=events.FLASH_KIND_FONTPACK,
            # Counts the ATTEMPT, not the outcome — see flash_firmware.
            telemetry_counter="fontpack_flashes")

    def install_doomwad(self, path):
        """Install the doom easter egg's WHX game data (both halves) as a worker job.

        Rides the font-pack transport with the DOOMWAD pseudo bundle — the firmware
        routes it to the WHX slot at the top of the resource region and bridges the
        slave's copy in the same pass. Same event stream as a font-pack flash
        (``fontpack_flash_progress``/``fontpack_flash_done``), so ``polyctl`` and the
        tray progress surfaces work unchanged. Old firmware without the DOOMWAD
        target NACKs the BEGIN — reported as a plain error, nothing bricks."""
        return self._flash_resource(
            path,
            job_name="doomwad_install",
            noun="game-data file",
            validate=hid_fontpack.validate_doomwad,
            run=lambda data, progress, flag: hid_fontpack.flash_doomwad(
                self.keeb.hid, data, progress_cb=progress, cancel_flag=flag,
                pipe_port=self.pipe_port_for_update()),
            kind=events.FLASH_KIND_DOOMWAD)

    def install_doompack(self, path):
        """Install the doom easter egg's executable engine pack (.plyx, both
        halves — the slave's lockstep drone runs the same engine) as a worker
        job. The DoomPack half of the shipping-shape split (qmk repo,
        keyboards/polykybd/docs/design/doom-pack.md): same transport, events and error model as
        :meth:`install_doomwad`, with the DOOMPACK pseudo bundle routing it
        to the engine-pack slot. Old firmware without the target NACKs the
        BEGIN — plain error, nothing bricks."""
        return self._flash_resource(
            path,
            job_name="doompack_install",
            noun="engine-pack file",
            validate=hid_fontpack.validate_doompack,
            run=lambda data, progress, flag: hid_fontpack.flash_doompack(
                self.keeb.hid, data, progress_cb=progress, cancel_flag=flag,
                pipe_port=self.pipe_port_for_update()),
            kind=events.FLASH_KIND_DOOMPACK)

    def flash_fontpack_bundle(self, bundle):
        """Flash one shipped bundle (by id, e.g. ``"emoji"``, or its slot index) to
        its slot — forced, even if the keyboard is already up to date. Resolves the
        bundle to its res/fontpack/<id>.plyf and delegates to :meth:`flash_fontpack`."""
        manifest = self._bundle_manifest()
        if manifest is None:
            return False, "No font-pack bundles shipped with this host."
        b = self._find_bundle(manifest, bundle)
        if b is None:
            ids = ", ".join(str(x["id"]) for x in manifest["bundles"])
            return False, f"Unknown bundle {bundle!r}. Available: {ids}."
        if not self._bundle_fits_device(b):
            protocol, slot = (43, "128 KB") if b.get("id") == "asia" else (27, "256 KB")
            return False, (f"The {b['id']} bundle ({b['size']:,} B) needs firmware with "
                           f"protocol {protocol} or later; this keyboard's slot holds {slot}. "
                           f"Update the firmware first.")
        return self.flash_fontpack(b["path"], bundle_id=b["index"])

    def _bundle_manifest(self):
        """The shipped font-pack bundles plus the selected emoji search dictionary
        (slot 9, services/emojidict.py) as one more bundle, so every bundle pass
        (connect-time flash, status, forced re-flash, wipe) covers it too. None
        when nothing is shipped."""
        from polyhost.services import emojidict, fontpack_bundle
        manifest = fontpack_bundle.load_bundle_manifest()
        user_file = self.poly_settings.get("emoji_search_dict_file")
        if user_file:
            # A user's own dictionary. When it cannot be used, nothing is flashed
            # to slot 9: replacing it with a shipped one would discard the user's.
            entry, err = emojidict.user_entry(user_file)
            if entry is None:
                self.log.warning("Emoji search dictionary file not used: %s", err)
        else:
            try:
                entry = emojidict.bundle_entry(emojidict.load_manifest(),
                                               self.poly_settings.get("emoji_search_dict")
                                               or emojidict.DEFAULT_DICT)
            except OSError as e:
                self.log.warning("Emoji search dictionary not available: %s", e)
                entry = None
        if entry is None:
            return manifest
        manifest = dict(manifest or {"bundles": []})
        manifest["bundles"] = [b for b in manifest["bundles"] if b["index"] != entry["index"]] + [entry]
        return manifest

    def emoji_search_status(self):
        """The emoji search dictionaries: which one is selected, which one the
        keyboard holds (read from the cached GET_ID version block, no device I/O),
        whether the keyboard has the slot at all, and the shipped list."""
        from polyhost.services import emojidict
        manifest = emojidict.load_manifest()
        user_file = self.poly_settings.get("emoji_search_dict_file") or ""
        file_error = emojidict.user_entry(user_file)[1] if user_file else ""
        if manifest is None:
            return True, {"shipped": False, "dictionaries": [],
                          "file": user_file, "file_error": file_error}
        dev = dict(getattr(self.keeb, "fontpack_bundle_versions", {}) or {})
        held, revision = emojidict.identify(manifest, dev.get(emojidict.BUNDLE_ID, 0))
        selected = self.poly_settings.get("emoji_search_dict") or emojidict.DEFAULT_DICT
        return True, {
            "shipped": True,
            "supported": emojidict.BUNDLE_ID in dev,
            "selected": selected,
            "file": user_file,
            "file_error": file_error,
            "device": ({"id": held["id"], "revision": revision,
                        "user": revision == emojidict.USER_REVISION} if held
                       else ({"id": None, "version": dev.get(emojidict.BUNDLE_ID, 0)}
                             if dev.get(emojidict.BUNDLE_ID) else None)),
            "dictionaries": [{"id": e["id"], "label": emojidict.label(e), "name": e["name"],
                              "native": e["native"], "revision": e["revision"], "size": e["size"]}
                             for e in manifest["dictionaries"]]}

    def _has_emojidict_slot(self) -> bool:
        """Whether the keyboard's GET_ID version block lists slot 9 (font-pack
        layout v4). Cached; no device I/O."""
        from polyhost.services import emojidict
        return emojidict.BUNDLE_ID in (getattr(self.keeb, "fontpack_bundle_versions", {}) or {})

    def emoji_search_choose(self, dict_id=None, path=None, source="core"):
        """Choose the emoji search dictionary: a shipped one by id (which also
        stops using a dictionary file), or a hand-built ``.plyd`` file by path
        (``""`` stops using the file). The change is flashed through
        note_settings_changed(). Choosing the file already in use flashes it
        again, so an edited and rebuilt file reaches the keyboard: its version
        does not change between builds.

        A chosen file is put on the pass's retry list, so the pass writes it even
        when its version equals what slot 9 reports, and a failed write stays on
        that list for the next pass."""
        from polyhost.services import emojidict
        alls = self.poly_settings.get_all()
        if dict_id is not None:
            if emojidict.find(emojidict.load_manifest(), dict_id) is None:
                return False, f"Unknown emoji search dictionary '{dict_id}'"
            alls["emoji_search_dict"] = dict_id
            alls["emoji_search_dict_file"] = ""
        elif path is None:
            return False, "Name a dictionary id or a dictionary file"
        else:
            if path:
                entry, err = emojidict.user_entry(path)
                if entry is None:
                    return False, err
                path = os.path.realpath(entry["path"])
                if path == alls.get("emoji_search_dict_file"):
                    # No settings change, so note_settings_changed() would not run:
                    # queue the write here, the same way it does.
                    if not self._has_emojidict_slot():
                        return False, "This keyboard's firmware has no emoji search dictionary slot"
                    self._fontpack_failed[emojidict.BUNDLE_ID] = "dictionary file chosen, not written yet"
                    ok, msg = self.sync_fontpack()
                    return (True, path) if ok else (False, msg)
            alls["emoji_search_dict_file"] = path
        saved = self.poly_settings.set_all(alls, source=source)
        self.note_settings_changed(["emoji_search_dict", "emoji_search_dict_file"])
        if not saved:
            return False, ("The emoji search dictionary is applied but could not be "
                           "saved to the settings file; see the log")
        return True, dict_id if dict_id is not None else path

    def _bundle_fits_device(self, b) -> bool:
        """False for a bundle larger than its slot on the connected firmware, which
        refuses it at BEGIN, on every connect; the keyboard keeps its old bundle
        until it is updated:
        - an icon library over 256 KB below protocol 27 (font-pack layout v2);
        - an asia bundle over 128 KB below protocol 43 (font-pack layout v5).
        Reads the CACHED protocol only (no device I/O), because the status
        snapshot calls it; an unread protocol counts as too old."""
        protocol = getattr(self.keeb, "protocol_version", None)
        size = b.get("size", 0)
        if b.get("kind") == "icons" and size > LEGACY_ICON_SLOT_SIZE:
            return protocol_supports(protocol, "icon_slot_512k")
        if b.get("id") == "asia" and size > LEGACY_ASIA_SLOT_SIZE:
            return protocol_supports(protocol, "asia_slot_256k")
        return True

    @staticmethod
    def _find_bundle(manifest, bundle):
        key = str(bundle)
        for b in manifest["bundles"]:
            if b["id"] == key or str(b["index"]) == key:
                return b
        return None

    def sync_fontpack(self, force=False):
        """Flash font-pack bundles manually.

        Default: the same targets the on-connect auto-check picks — stale bundles plus
        anything a previous attempt failed on. ``force=True`` re-flashes EVERY shipped
        bundle regardless of version, which is the only way to recover a bundle the
        keyboard reports as current but renders wrong (a version comparison cannot see
        that, so without a force there was no route back at all)."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused) — cannot flash."
        self.worker.submit(
            "fontpack_sync",
            lambda cancel: self._fontpack_flash_bundles_job(cancel, force_all=bool(force)))
        return True, {"queued": True, "force": bool(force)}

    def wipe_fontpack(self):
        """Wipe every font-pack slot — flash the empty-pack sentinel to each shipped
        bundle's slot, so the keyboard renders resident-only fonts again. Streams the
        same ``fontpack_flash_progress``/``fontpack_flash_done`` events as a flash, so
        the tray surfaces it. The next connect re-flashes the bundles (auto-check sees
        device version 0 < shipped), which is the intended "reset to ship state" flow."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused) — cannot wipe."
        self.worker.submit("fontpack_wipe", self._fontpack_wipe_job)
        return True, {"queued": True}

    def _fontpack_wipe_job(self, cancel):
        """Flash the empty-pack sentinel to every shipped bundle slot (sequential),
        clearing the external-flash font pack. Mirrors `_fontpack_autocheck_job`'s
        progress/guard handling."""
        import os, tempfile
        manifest = self._bundle_manifest()
        # With no shipped manifest, fall back to wiping the current 6 fixed slots.
        slots = (manifest["bundles"] if manifest
                 else [{"id": str(i), "index": i} for i in range(6)])
        if self._fontpack_flash_in_progress:
            return
        # The wipe sentinel carries this host's ABI. A keyboard on another ABI
        # erases each slot at BEGIN and then refuses the sentinel at COMMIT, so
        # the wipe would end as "failed" on every slot. Refuse it up front, like
        # every other font-pack write.
        msg = self._fontpack_abi_mismatch(self._device_fontpack_abi())
        if msg:
            self.log.warning("Font pack wipe skipped: %s", msg)
            self.emit("fontpack_flash_done",
                      {"ok": False, "msg": msg, "auto": False, "abi_mismatch": True,
                       "kind": events.FLASH_KIND_FONTPACK, "split_link_down": False})
            return
        self._fontpack_flash_in_progress = True
        _progress, cancel_flag = flash_progress_relay(
            self.emit, cancel, events.FLASH_KIND_FONTPACK)

        fd, path = tempfile.mkstemp(suffix=".plyf", prefix="polykybd_wipe_")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(hid_fontpack.build_empty_pack())
            n = len(slots)
            wiped, failed = [], []
            for i, b in enumerate(slots):
                self.log.info("Font pack wipe: bundle %s (slot %d) — wiping (%d/%d).",
                              b["id"], b["index"], i + 1, n)
                fok, fmsg, _status = hid_fontpack.flash_fontpack(
                    self.keeb.hid, path, progress_cb=_progress,
                    cancel_flag=cancel_flag, bundle_id=b["index"],
                    pipe_port=self.pipe_port_for_update())
                # Carry on through a failure, like the flash pass: one slot refusing
                # says nothing about the rest, and stopping leaves a half-wiped pack
                # with no report of which slots were reached.
                (wiped if fok else failed).append(b["id"])
                if not fok:
                    self.log.warning("Font pack wipe failed for slot %s: %s", b["id"], fmsg)
                if cancel_flag[0]:
                    break
            msg = f"Wiped {len(wiped)} font-pack slot(s)."
            if failed:
                msg += f" Failed: {', '.join(failed)}."
            self.emit("fontpack_flash_done",
                      {"ok": not failed, "msg": msg,
                       "kind": events.FLASH_KIND_FONTPACK})
        finally:
            self._fontpack_flash_in_progress = False
            try:
                os.unlink(path)
            except OSError:
                pass

    def fontpack_bundle_status(self):
        """Per-bundle status: device version (from the GET_ID block) vs the shipped
        version, and whether each is stale. ``shipped`` is False with no bundles."""
        manifest = self._bundle_manifest()
        if manifest is None:
            return True, {"shipped": False, "bundles": []}
        dev = dict(getattr(self.keeb, "fontpack_bundle_versions", {}) or {})
        # "retry" is separate from "stale" on purpose: a bundle whose flash failed can
        # still read as current, so a UI that only looks at `stale` shows "up to date"
        # over a bundle that needs another attempt.
        bundles = [{"id": b["id"], "index": b["index"],
                    "device_version": dev.get(b["index"], 0),
                    "shipped_version": b["content_version"],
                    "stale": (hid_fontpack.bundle_is_stale(b, dev.get(b["index"], 0))
                              and hid_fontpack.device_has_slot(dev, b)
                              and self._bundle_fits_device(b)),
                    "retry": b["index"] in self._fontpack_failed,
                    "last_error": self._fontpack_failed.get(b["index"], "")}
                   for b in manifest["bundles"]]
        return True, {"shipped": True, "bundles": bundles,
                      "failed": [b["id"] for b in bundles if b["retry"]],
                      "auto_flash": bool(self.poly_settings.get("fontpack_auto_flash"))}

    def get_fontpack_status(self):
        """Query the keyboard's currently-loaded font pack (present / abi /
        content_version / font_count). Bounded device read on the worker."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused)."
        try:
            ok, info = self.worker.run_sync(
                "fontpack_status",
                lambda c: hid_fontpack.get_fontpack_status(self.keeb.hid),
                timeout=self.DEVICE_CALL_TIMEOUT)
        except (RuntimeError, TimeoutError) as e:
            return False, f"Font-pack status query failed: {e}"
        if not ok:
            return False, "Keyboard did not report font-pack status (firmware too old?)."
        return True, info

    def _maybe_auto_flash_fontpack(self):
        """Queue the font-pack auto-check on a fresh connect (if enabled).

        Self-terminating: the check only flashes when the keyboard's pack is
        missing or strictly older than the bundled one, and a successful flash
        makes the versions equal — so it never loops. The actual decision +
        flash run on the worker (`_fontpack_autocheck_job`) so they don't block
        the caller (apply_reconnect may be on the Qt thread)."""
        # getattr: tests build cores without __init__ and drive the probe.
        self._fontpack_checked_versions = dict(
            getattr(self.keeb, "fontpack_bundle_versions", None) or {})
        if not self.poly_settings.get("fontpack_auto_flash"):
            # Off: flash nothing, but say when the keyboard is behind. Without
            # this a keyboard fell behind by four bundles on two computers and
            # nothing told the user (2026-11-08).
            self.worker.submit("fontpack_stale_notice", self._fontpack_stale_notice_job)
            return
        if self._eden_owns_keycaps():
            # A flash during the boot intro drew the master's legends over Eden and
            # left the slave in it (field, 2026-11-09). The 1 s probe re-reads the
            # block and releases the check once Eden is done.
            if not getattr(self, "_fontpack_check_held", False):
                self.log.info("Font pack auto-check held: Eden owns the keycaps "
                              "(animation state %s).", self.keeb.anim_state)
            self._fontpack_check_held = True
            return
        self._fontpack_check_held = False
        self.worker.submit("fontpack_autocheck", self._fontpack_autocheck_job)

    def _eden_owns_keycaps(self) -> bool:
        """The GET_ID 'A' block reads INTRO or IDLE. False on firmware before v28."""
        return getattr(self.keeb, "anim_state", None) in (hid_fontpack.ANIM_INTRO,
                                                         hid_fontpack.ANIM_IDLE)

    def _release_held_fontpack_check(self, steady: bool):
        """From the probe: run the held connect-time check once Eden has ended.

        `steady` is a connected probe with no reboot and no connectivity change.
        Anything else drops the hold, because the connect that follows queues its
        own check after its compatibility decision."""
        # getattr: tests build cores without __init__ and drive the probe.
        if not getattr(self, "_fontpack_check_held", False):
            return
        if not steady:
            self._fontpack_check_held = False
        elif not self._eden_owns_keycaps():
            self.log.info("Font pack auto-check released: Eden has ended.")
            # Cleared first: with Auto Flash turned off meanwhile, the call below
            # takes the notice branch, which does not touch the hold, and every
            # later probe would queue the notice again.
            self._fontpack_check_held = False
            self._maybe_auto_flash_fontpack()

    def _recheck_fontpack_on_generation(self, steady: bool):
        """From the probe: run the font-pack check again when the version block moved.

        The connect-time check reads the block once. The master reports its own
        versions until it has read the slave's, and changes the block again after a
        link drop or a COMMIT; each change increments GET_ID's 'G' counter. So a
        steady probe whose counter moved compares the block with the one the last
        check was queued for, and checks again only when it differs: a keymap edit
        or a setting also moves the counter and must not start a check. Costs one
        integer comparison per probe (the probe already reads both blocks)."""
        # getattr: tests build cores without __init__ and drive the probe.
        gen = getattr(self.keeb, "state_generation", None)
        if not steady or gen is None or gen == getattr(self, "_fontpack_seen_generation", None):
            self._fontpack_seen_generation = gen
            return
        if (getattr(self, "_fontpack_check_held", False)
                or getattr(self, "_fontpack_flash_in_progress", False)):
            # Not consumed: the counter stays unseen, so the first probe after the
            # flash or the hold compares the block again. Recording it here lost a
            # change that arrived during a flash once the block was stable.
            return
        self._fontpack_seen_generation = gen
        if not self.keeb.supports("fontpack"):
            return
        versions = dict(getattr(self.keeb, "fontpack_bundle_versions", None) or {})
        checked = getattr(self, "_fontpack_checked_versions", None)
        if checked is None or versions == checked:
            return
        self.log.info("Font pack versions changed on the keyboard (%s -> %s); "
                      "checking again.", checked, versions)
        self._maybe_auto_flash_fontpack()

    def _fontpack_stale_notice_job(self, cancel):
        """With Auto Flash off: log and emit FONTPACK_STALE when bundles are stale.

        Reads the cached GET_ID version block (``fontpack_bundle_status``), so it
        does no device I/O. Flashes nothing."""
        ok, info = self.fontpack_bundle_status()
        if not ok or not info.get("shipped"):
            return
        stale = [b["id"] for b in info["bundles"] if b["stale"]]
        if not stale:
            return
        self.log.warning("Font pack: %d bundle(s) out of date (%s), and Auto Flash "
                         "(fontpack_auto_flash) is off, so nothing is flashed. "
                         "Updates -> Update keyboard fonts, or `polyctl fontpack sync`.",
                         len(stale), ", ".join(stale))
        self.emit(events.FONTPACK_STALE, {"bundles": stale})

    def _fontpack_autocheck_job(self, cancel):
        """Flash any font-pack bundles the keyboard is missing, behind on, or that
        failed a previous attempt.

        Compares the device's per-bundle versions (the GET_ID version block,
        captured by the reconnect probe into keeb.fontpack_bundle_versions)
        against the shipped bundles.json. ⚠️ That comparison alone is NOT enough to
        decide what to flash: a flash that streamed fine and only lost its COMMIT
        acknowledgement leaves the slot valid and current, so the version check
        reports it as up to date and it is never retried (field 2026-08-17 — the
        `symbol` bundle reported a failure and was then skipped on every later
        connect and manual sync). Anything a previous attempt genuinely failed is
        therefore remembered and re-flashed regardless of its version."""
        self._fontpack_flash_bundles_job(cancel, auto=True)

    def _fontpack_flash_bundles_job(self, cancel, auto=False, force_all=False):
        """The shared bundle-flash pass: pick the targets, flash them all, report once.

        Targets are the stale bundles ∪ the ones a previous pass failed on, or every
        shipped bundle when ``force_all``."""
        manifest = self._bundle_manifest()
        if manifest is None:
            return   # no bundles shipped with this host — feature inert
        if self._fontpack_flash_in_progress:
            return   # a flash is already running (connection flapped) — don't double-flash
        # The keyboard refuses every bundle whose header ABI is not its own (icon
        # library and emoji dictionary included), after BEGIN has erased the slot.
        # So flash nothing to a keyboard on another font-pack ABI: it keeps what it
        # has until its firmware matches this host (field 2026-12-17: host 1.35.0's
        # ABI 3 icon library sent to firmware 1.19.2, refused, slot left empty).
        device_abi = self._device_fontpack_abi()
        msg = self._fontpack_abi_mismatch(device_abi)
        if msg:
            self.log.warning("Font pack flash skipped: device ABI %s, host ABI %d.",
                             device_abi, hid_fontpack.FONTPACK_ABI_VERSION)
            if not auto or not self._fontpack_abi_notified:
                self._fontpack_abi_notified = True
                # ok False: the tray shows its "font update failed" text with msg,
                # not "fonts updated".
                self.emit("fontpack_flash_done",
                          {"ok": False, "msg": msg, "auto": auto, "abi_mismatch": True,
                           "kind": events.FLASH_KIND_FONTPACK, "split_link_down": False})
            return
        device_versions = dict(getattr(self.keeb, "fontpack_bundle_versions", {}) or {})
        if force_all:
            targets = [b for b in manifest["bundles"]
                       if hid_fontpack.device_has_slot(device_versions, b)
                       and self._bundle_fits_device(b)]
        else:
            stale = [b for b in hid_fontpack.decide_stale_bundles(device_versions,
                                                                  manifest["bundles"])
                     if self._bundle_fits_device(b)]
            stale_idx = {b["index"] for b in stale}
            # Re-add anything a previous pass failed on even though its version now
            # reads current — see the docstring above. The slot check applies
            # here too: a keyboard flashed back below protocol 20 has no slot 8.
            retry = [b for b in manifest["bundles"]
                     if b["index"] in self._fontpack_failed and b["index"] not in stale_idx
                     and hid_fontpack.device_has_slot(device_versions, b)
                     and self._bundle_fits_device(b)]
            targets = sorted(stale + retry, key=lambda b: b["index"])
        if not targets:
            self.log.info("Font pack auto-check: all %d bundle(s) up to date.",
                          len(manifest["bundles"]))
            return

        self._fontpack_flash_in_progress = True
        _progress, cancel_flag = flash_progress_relay(
            self.emit, cancel, events.FLASH_KIND_FONTPACK)

        try:
            n = len(targets)
            done, failed, caveats = [], [], []
            skipped = []        # not attempted: the split link was found dead
            split_link = False
            for i, b in enumerate(targets):
                dev = device_versions.get(b["index"], 0)
                self.log.info("Font pack flash: bundle %s (slot %d) device v%d -> v%d "
                              "(%d/%d).", b["id"], b["index"], dev, b["content_version"],
                              i + 1, n)
                fok, fmsg, fstatus = hid_fontpack.flash_fontpack(
                    self.keeb.hid, b["path"], progress_cb=_progress,
                    cancel_flag=cancel_flag, bundle_id=b["index"],
                    pipe_port=self.pipe_port_for_update())
                if fok:
                    done.append(b["id"])
                    self._fontpack_failed.pop(b["index"], None)
                else:
                    landed, note = self._verify_flashed_bundle(b, fstatus, fmsg)
                    if landed:
                        done.append(b["id"])
                        caveats.append(note)
                        if fstatus == hid_fontpack.COMMIT_NO_SLAVE:
                            # Possibly verified on the MASTER only (the version block is
                            # the lower of both halves only once the master has read the
                            # slave's versions, protocol v20+) — and the firmware cannot tell
                            # us whether the slave lost its ACK or explicitly refused its
                            # own finalize (both surface as SYNC_CRC32_ERR over the
                            # bridge). So keep it queued: a re-flash on the next pass is
                            # one bundle's worth of traffic, whereas trusting it leaves
                            # the halves silently rendering different glyph sets.
                            self._fontpack_failed[b["index"]] = fmsg
                        else:
                            self._fontpack_failed.pop(b["index"], None)
                    else:
                        failed.append(b["id"])
                        self._fontpack_failed[b["index"]] = fmsg
                        # Keep going: one bundle's failure says nothing about the
                        # next one's, and aborting here cost six perfectly good
                        # bundles a re-flash on the next connect (field 2026-08-17).
                        self.log.warning("Font pack flash failed for bundle %s (%s): %s",
                                         b["id"], fstatus, fmsg)
                if cancel_flag[0]:
                    self.log.info("Font pack flash cancelled after bundle %s.", b["id"])
                    break
                if fstatus == hid_fontpack.STATUS_SPLIT_LINK:
                    split_link = True
                    # Unlike a bundle's own failure, this says the NEXT bundle will
                    # fail too: its BEGIN waits on the same silent half for another
                    # 90 s, with the keyboard busy the whole time. The tester's
                    # board (2026-10-01) spent nine minutes failing seven bundles
                    # this way. The skipped ones stay behind on version, so the
                    # next connect retries them.
                    skipped = [t["id"] for t in targets[i + 1:]]
                    self.log.warning("Font pack flash stopped: the other keyboard half "
                                     "is not answering; %d bundle(s) not attempted.",
                                     len(skipped))
                    break
            self._emit_fontpack_summary(done, failed, caveats, auto,
                                        skipped=skipped, split_link=split_link)
        finally:
            self._fontpack_flash_in_progress = False

    @staticmethod
    def _fontpack_abi_mismatch(device_abi):
        """'' when the keyboard's font-pack ABI matches this host's, else the reason
        to write nothing: an older keyboard needs a firmware update, a newer one a
        newer host, and an unknown ABI (None) is not taken as a match.

        ⚠️ Unknown is refused: every firmware with the font-pack transport answers
        FONTPACK_STATUS, and a keyboard on another ABI erases the slot at BEGIN
        before it refuses the image at COMMIT. A lost status reply does not mean the
        BEGIN is lost too. The next connect asks again."""
        if device_abi == hid_fontpack.FONTPACK_ABI_VERSION:
            return ""
        if device_abi is None:
            return ("Keyboard fonts not updated: the keyboard did not report its "
                    "font-pack format. Reconnect the keyboard to try again.")
        fix = ("Update the keyboard firmware" if device_abi < hid_fontpack.FONTPACK_ABI_VERSION
               else "Update PolyKybd Host")
        return (f"Keyboard fonts not updated: the keyboard firmware uses font-pack format "
                f"{device_abi}, this host ships format {hid_fontpack.FONTPACK_ABI_VERSION}. "
                f"{fix} to get matching fonts and icons.")

    def _flash_fontpack_checked(self, path, bundle_id, progress, flag):
        """hid_fontpack.flash_fontpack behind the ABI check: every single flash
        (polyctl fontpack flash, the inspector, a file) goes through here, and a
        keyboard on another ABI would erase the slot at BEGIN and refuse at COMMIT."""
        msg = self._fontpack_abi_mismatch(self._device_fontpack_abi())
        if msg:
            return False, msg, "validate"
        return hid_fontpack.flash_fontpack(
            self.keeb.hid, path, progress_cb=progress, cancel_flag=flag,
            bundle_id=bundle_id, pipe_port=self.pipe_port_for_update())

    _ABI_STATUS_TRIES = 3

    def _device_fontpack_abi(self):
        """The keyboard's FONTPACK_ABI_VERSION (FONTPACK_STATUS, cmd 0x53), or None
        when it does not answer in _ABI_STATUS_TRIES tries: then nothing is written
        (_fontpack_abi_mismatch)."""
        for _ in range(self._ABI_STATUS_TRIES):
            ok, info = hid_fontpack.get_fontpack_status(self.keeb.hid)
            if ok:
                return info.get("abi")
        return None

    def _verify_flashed_bundle(self, bundle, status, msg):
        """After a failed COMMIT, ask the keyboard whether the bundle landed anyway.

        Re-reads the GET_ID version block (the same cheap query the reconnect probe
        uses) and reports ``(landed, note)``. This is what stops a lost
        acknowledgement being reported as a failed flash — and, just as important,
        stops it being silently forgotten, since ``landed`` also clears the retry
        entry. Two things it deliberately does NOT do:

        * A ``rejected`` status is never verified. The keyboard told us it refused
          the data, so re-reading a version could only mislead.
        * The version block is the lower of both halves only once the master has
          read the slave's versions (protocol v20+), and the master's alone before
          that, so it cannot always prove the slave got the bundle. On a
          ``slave-unconfirmed`` status the note says so rather than claiming success
          outright.

        Safe to run next to the reconnect probe: this is the worker thread (the flash
        job owns it), and ``query_id`` only ever *sets* the firmware's one-shot
        fresh-boot flag — only ``pop_fresh_boot`` clears it — so if this query is the
        one that happens to see the ``*`` marker, the next probe still pops it."""
        if status == hid_fontpack.COMMIT_REJECTED:
            return False, ""
        if bundle.get("user_file"):
            # Every build of a user's dictionary file has the same version, so a
            # matching version cannot tell the new build from the old one: keep
            # the retry rather than count a failed write as done.
            return False, ""
        try:
            ok, _ = self.keeb.query_id()
        except Exception as exc:                      # noqa: BLE001 — a probe must not mask the flash error
            self.log.debug("Post-flash verification query failed: %s", exc)
            return False, ""
        if not ok:
            return False, ""
        dev = dict(getattr(self.keeb, "fontpack_bundle_versions", {}) or {}).get(bundle["index"], 0)
        # The bundle's own staleness rule: a font may read newer than shipped, an
        # emoji dictionary must match exactly (another one can have a higher number).
        if hid_fontpack.bundle_is_stale(bundle, dev):
            return False, ""
        if status == hid_fontpack.COMMIT_NO_SLAVE:
            note = (f"{bundle['id']}: stored (v{dev}), but the other half never confirmed — "
                    f"it should pick the glyphs up at the next reboot")
        else:
            note = f"{bundle['id']}: stored (v{dev}); only the confirmation was lost"
        self.log.warning("Font pack bundle %s reported a failed COMMIT (%s) but the keyboard "
                         "now reports v%d — treating it as stored. %s", bundle["id"], status,
                         dev, msg)
        return True, note

    def _emit_fontpack_summary(self, done, failed, caveats, auto, skipped=(),
                               split_link=False):
        """One terminal ``fontpack_flash_done`` for the whole pass, naming every
        bundle that failed — a per-bundle abort used to hide the rest."""
        parts = []
        if done:
            parts.append(f"Flashed {len(done)} font-pack bundle(s): {', '.join(done)}.")
        if caveats:
            parts.append("Unconfirmed: " + "; ".join(caveats) + ".")
        if failed:
            parts.append(f"Failed: {', '.join(failed)} — retried automatically on the "
                         f"next connect, or from Updates → Retry keyboard fonts.")
        if skipped:
            parts.append(f"Not attempted, because the other keyboard half is not "
                         f"answering: {', '.join(skipped)}.")
        msg = " ".join(parts) or "Nothing to flash."
        if failed:
            self.log.warning("Font pack flash finished with failures: %s", msg)
        else:
            self.log.info("Font pack flash complete: %s", msg)
        # split_link_down lets the GUI offer the .uf2 recovery: the summary text
        # no longer carries the per-bundle message that is_split_link_failure()
        # would recognise.
        self.emit("fontpack_flash_done",
                  {"ok": not failed, "msg": msg, "auto": auto,
                   "kind": events.FLASH_KIND_FONTPACK,
                   "split_link_down": bool(split_link)})

    def check_update(self):
        """Check GitHub for a newer host release (synchronous HTTP — runs on
        the caller's control-server thread, never the worker). Returns
        ``(ok, payload)``: ``(True, {"available", "version", "url"})`` or
        ``(False, msg)`` on an API/network error."""
        from polyhost.services import updater
        try:
            rel = updater.check_latest()
        except updater.UpdateCheckError as e:
            return False, str(e)
        except Exception as e:                      # network/parse failure
            return False, f"{type(e).__name__}: {e}"
        if rel is None:
            return True, {"available": False, "version": __version__}
        return True, {"available": True, "version": rel.version, "url": rel.html_url,
                      "name": getattr(rel, "name", ""), "notes": getattr(rel, "notes", "")}

    def install_update(self):
        """Find the latest host release and apply it in the background.

        Streams ``update_progress`` and a terminal ``update_finished_ok`` /
        ``update_relay_needed`` / ``update_failed`` (JSON payloads). The core
        never restarts the process itself — the owning host (HeadlessHost /
        PolyHost) reacts to the terminal event. Returns ``(ok, payload)``:
        ``(False, msg)`` when already up to date or the check failed; else
        ``(True, {"queued", "version"})``."""
        from polyhost.services import updater
        try:
            rel = updater.check_latest()
        except updater.UpdateCheckError as e:
            return False, f"Update check failed: {e}"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
        if rel is None:
            return False, "Already up to date."
        inst = updater.UpdateInstaller(
            rel,
            on_progress=lambda pct, m: self.emit("update_progress", {"pct": pct, "msg": m}),
            on_finished_ok=lambda: self.emit("update_finished_ok", {"version": rel.version}),
            on_relay_needed=lambda p: self.emit("update_relay_needed", {"relay_path": p}),
            on_failed=lambda m: self.emit("update_failed", {"msg": m}))
        inst.start()
        self.telemetry.note("update_installs")
        return True, {"queued": True, "version": rel.version}

    # ------------------------------------------------------------------
    # Advanced device commands (the GUI "All PolyKybd Commands" submenu)
    # ------------------------------------------------------------------

    def reset_dynamic_keymap(self):
        return self._device_call("reset_dynamic_keymap",
                                 lambda c: self.keeb.reset_dynamic_keymap())

    def reset_overlay_buffers(self):
        return self._device_call("reset_overlays",
                                 lambda c: self.keeb.reset_overlays())

    def reset_overlay_mapping(self):
        return self._device_call("reset_overlay_mapping",
                                 lambda c: self.keeb.reset_overlay_mapping())

    def reset_overlay_usage(self):
        return self._device_call("reset_overlay_usage",
                                 lambda c: self.keeb.reset_overlay_usage())

    def set_all_overlay_usage(self):
        return self._device_call("set_all_overlay_usage",
                                 lambda c: self.keeb.set_all_overlay_usage())

    def send_overlay_mapping(self, mapping):
        # Over JSON-RPC the dict keys arrive as strings; coerce back to int so
        # the in-process and client paths behave identically.
        m = {int(k): int(v) for k, v in dict(mapping).items()}
        return self._device_call("send_overlay_mapping",
                                  lambda c: self.keeb.send_overlay_mapping(m))

    def activate_bootloader(self):
        """Send-only (the device resets without replying)."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused)."
        self.worker.submit("activate_bootloader", lambda c: self.keeb.activate_bootloader())
        return True, {"queued": True}

    def set_handedness(self, master_is_left, split_vbus=None):
        """Send-only (both halves reboot onto the new handedness).

        ``split_vbus`` sets/clears the Rev.2 board flag of the connected half
        (protocol 24); ``None`` keeps it. Refused here, not on the worker, so the
        caller hears about an old firmware instead of a {"queued": True}."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused)."
        if split_vbus is not None and not protocol_supports(
                self.keeb.protocol_version, "split_vbus_flag"):
            return False, ("Firmware too old for the Rev.2 board flag "
                           f"(needs protocol {SPLIT_VBUS_FLAG_MIN_PROTOCOL}).")
        sv = None if split_vbus is None else bool(split_vbus)
        self.worker.submit("set_handedness",
                           lambda c, m=bool(master_is_left), s=sv: self.keeb.set_handedness(m, s))
        return True, {"queued": True}

    def apply_staged_firmware(self):
        """Apply a previously-staged firmware on the worker; streams
        fw_apply_progress / fw_apply_done (same events as flash_firmware's apply
        step). Returns (ok, payload): (False, msg) if unavailable; else
        (True, {"queued": True})."""
        if not self._fw_actions_allowed():
            return False, "No PolyKybd present (or paused) — cannot apply firmware."

        def _job(cancel):
            aok, amsg = hid_fw_up.apply_staged_firmware(
                self.keeb.hid,
                progress_cb=lambda pct, m: self.emit("fw_apply_progress", {"pct": pct, "msg": m}))
            self.emit("fw_apply_done", {"ok": bool(aok), "msg": amsg})

        self.worker.submit("apply_staged_firmware", _job)
        return True, {"queued": True}
