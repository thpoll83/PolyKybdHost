import logging
import os
import platform
import re
import subprocess
import time
import unicodedata
from urllib.parse import urlsplit

from polyhost.handler.common import (
    OverlayCommand, Flags, find_matching_entry, mapping_key, OS,
    TITLE, TITLE_SW, TITLE_EW, TITLE_HAS, TITLE_RE, URL, URL_HAS, FLAGS,
)
from polyhost.handler.browser_url import (
    context_reporter_for, hosted_in_terminal, is_terminal_app)
from polyhost.handler.remote_window import RemoteHandler
from polyhost.handler.own_process import (
    own_app_name, own_front_app, window_pid,
)
from polyhost.handler.win_process import app_name_for
from polyhost.handler.win_shell import shell_app_name

IS_PLASMA = os.getenv("XDG_CURRENT_DESKTOP") == "KDE"
_IS_WAYLAND = os.getenv("XDG_SESSION_TYPE") == "wayland"
#: Read once: `platform.system()` is the hot path's own cost otherwise, and the
#: tests patch this name to exercise the macOS early-out off a Mac.
_IS_MACOS = platform.system() == "Darwin"

#: Aliased so a test can replace THIS module's clock: patching `time.monotonic`
#: is process-wide and this suite runs threads (Revix, #397).
_monotonic = time.monotonic

#: The title/URL flags. An entry carrying any of them needs the window title on
#: every tick, so the macOS early-out below never skips one.
_TITLE_FLAGS = (
    Flags.HAS_TITLE, Flags.HAS_TITLES_STARTS_W, Flags.HAS_TITLES_ENDS_W,
    Flags.HAS_TITLES_CONTAINS, Flags.HAS_TITLES_MATCH, Flags.HAS_URL,
    Flags.HAS_URLS_CONTAINS,
    # ⚠️ `HAS_OS` too, conservatively: an `os:` branch holds its own entries
    # with their own flags (3 in the shipped mapping, all of them carrying
    # `urls-contains`), and reading the parent's flags would answer for a level
    # that never matches anything itself.
    Flags.HAS_OS,
)

from polyhost.handler import tiling_wm_reporter as _tiling_wm

if IS_PLASMA:
    _BACKEND_NAME = "kde_win_reporter"
    import polyhost.handler.kde_win_reporter as pwc
elif _tiling_wm.has_backend():
    # Sway, Hyprland, niri: each compositor's own IPC socket. Checked before the
    # Wayland branch, whose GNOME Shell extension does not run on them.
    _BACKEND_NAME = "tiling_wm_reporter"
    pwc = _tiling_wm
elif _IS_WAYLAND:
    _BACKEND_NAME = "gnome_wayland_reporter"
    # pywinctl can't see native Wayland windows; use the PolyKybd Window Reporter
    # GNOME Shell extension (Integrations -> GNOME installs it). X11 is unaffected.
    import polyhost.handler.gnome_wayland_reporter as pwc
else:
    _BACKEND_NAME = "pywinctl"
    # Before pywinctl opens its X connection: see xlib_randr_errors.
    from polyhost.util import xlib_randr_errors
    xlib_randr_errors.install()
    import pywinctl as pwc


#: AppleScript is the LIVE answer on any thread: `System Events` is asked fresh
#: each time (see `frontmost_app`). The bare `try` mirrors pywinctl's query: a
#: failure leaves the defaults, so the caller sees an empty name, not an error.
_FRONTMOST_SCRIPT = """on run
    set procName to ""
    set procID to 0
    try
        tell application "System Events"
            set proc to first application process whose frontmost is true
            set procName to name of proc
            set procID to unix id of proc
        end tell
    end try
    return (procID as text) & linefeed & procName
end run"""

#: Bounds the one blocking call this module adds. The tick is ~600 ms and
#: `pywinctl` already spawns two or three `osascript` processes per poll with NO
#: timeout at all, so this is stricter than the code beside it, not looser.
_FRONTMOST_TIMEOUT_S = 2.0


def frontmost_app():
    """``(name, pid)`` for the focused application, or ``(None, None)``.

    Fall-back for when ``pywinctl.getActiveWindow()`` returns None, which it
    does for some macOS apps. The overlay path needs only the app's NAME and
    PID, not the window.

    ⚠️ **NOT `NSWorkspace.frontmostApplication`: it is STALE off the main
    thread** (a KVO property published through the main run loop; the headless
    daemon has no run loop at all). A wrong app is worse than no app.

    ⚠️ macOS only; ``(None, None)`` elsewhere.

    ⚠️ It never raises: a fall-back must not kill the poll.
    """
    try:
        if platform.system() != "Darwin":
            return None, None
        out = subprocess.run(
            ["osascript", "-"], input=_FRONTMOST_SCRIPT, text=True,
            capture_output=True, timeout=_FRONTMOST_TIMEOUT_S).stdout
        # `procID` first because a process NAME may contain anything, including
        # whitespace; the pid is digits and ends at the first newline.
        pid, _, name = (out or "").strip().partition("\n")
        name = name.strip()
        if not name:
            return None, None
        try:
            # 0 is the script's "not resolved" default, never a real pid. The OS
            # icon and AX harvest handle a None pid.
            return name, (int(pid) or None)
        except ValueError:
            return name, None
    except Exception:  # noqa: BLE001 - a fall-back must never raise
        return None, None


#: Accessibility attribute naming the app with keyboard focus. Spelled out (as
#: in `services/shortcut_source/macos.py`) so a typo fails a unit test.
_AX_FOCUSED_APPLICATION = "AXFocusedApplication"
_AX_ERROR_SUCCESS = 0


def _ax_system_wide_api():
    """The three pyobjc symbols the focus detector needs, imported late.

    This module loads on every OS; pyobjc must not load on Linux or Windows.
    """
    from ApplicationServices import (
        AXUIElementCopyAttributeValue, AXUIElementCreateSystemWide,
        AXUIElementGetPid)
    return (AXUIElementCreateSystemWide, AXUIElementCopyAttributeValue,
            AXUIElementGetPid)


def focused_app_pid():
    """The pid of the application holding keyboard focus on macOS, or None.

    The tick's change detector: one in-process Accessibility read. pywinctl's
    `getActiveWindow()` costs two `osascript` processes, 1.6 s median against a
    250 ms cycle.

    ⚠️ **NOT the Quartz window list**: it answers about a WINDOW, so activating
    an app whose windows are all minimized would never be seen.
    `AXFocusedApplication` tracks the APPLICATION.

    ⚠️ **NOT `NSWorkspace.frontmostApplication`**: stale off the main thread
    (see `frontmost_app`).

    ⚠️ Needs the Accessibility grant; answers None without it, and the caller
    then takes the slow path. No `AXIsProcessTrusted` probe or prompt: see
    `services.shortcut_source.macos._trusted`.

    ⚠️ It never raises: an escaping exception in the Qt slot driving window
    tracking aborts the process.
    """
    try:
        if not _IS_MACOS:
            return None
        create_system_wide, copy_attr, get_pid = _ax_system_wide_api()
        err, app = copy_attr(create_system_wide(),
                             _AX_FOCUSED_APPLICATION, None)
        if err != _AX_ERROR_SUCCESS or app is None:
            return None
        err, pid = get_pid(app, None)
        return pid if err == _AX_ERROR_SUCCESS and pid else None
    except Exception:  # noqa: BLE001 - a detector must never raise
        # ⚠️ Warn ONCE: otherwise a pyobjc upgrade or AX rename silently reverts
        # to the slow path (Revix, #397). A missing grant returns None above and
        # stays quiet. The once-flag is on the FUNCTION, not a module global
        # (CodeQL py/unused-global-variable, #397).
        if not getattr(focused_app_pid, "warned_broken", False):
            focused_app_pid.warned_broken = True
            logging.getLogger("PolyHost").warning(
                "The macOS focus detector raised, so the window tick falls "
                "back to querying pywinctl every time (slower switches). This "
                "is a broken detector, not a missing Accessibility grant.",
                exc_info=True)
        return None


def _log_safe(text):
    r"""`text` with its CONTROL characters escaped, everything else intact.

    ⚠️ A window title is attacker-influenceable and is logged into a support
    bundle; a newline would forge a log line (Greptile, #397).

    ⚠️ NOT `text.encode("utf-8")`: it mangles non-ASCII titles into `\xNN`.
    ⚠️ NOT `str.isprintable()`: it is False for NBSP and U+3000, which appear in
    ordinary titles (Revix, #397).

    So Unicode category `C*` is escaped (Cc, Cf including bidi overrides,
    Cs/Co/Cn); `Zs` separators are kept.
    """
    if text is None:
        return None
    return "".join(c if unicodedata.category(c)[0] != "C" else repr(c)[1:-1]
                   for c in str(text))


def _handle_identifies(handle):
    """True when ``handle`` names a particular window.

    ⚠️ On macOS it often does NOT: ``MacOSWindow.getHandle()`` returns
    ``("", "")`` whenever the title is empty (no ``AXTitle``). Two untitled apps
    would then look identical and the switch would be missed. Windows and the
    Linux reporters return a non-empty int id.
    """
    if handle is None:
        return False
    if isinstance(handle, tuple):
        return any(handle)
    return True


def log_env_info(log):
    """Log OS, desktop environment, session type, display vars, and the selected
    active-window backend. Call once at startup from any entry point that does
    window tracking (OverlayHandler on the keyboard machine, PolyForwarder on
    remote machines)."""
    log.info(
        "Platform: %s %s | Desktop: %s | Session: %s | "
        "DISPLAY: %s | WAYLAND_DISPLAY: %s | Window backend: %s",
        platform.system(), platform.release(),
        os.getenv("XDG_CURRENT_DESKTOP", "n/a"),
        os.getenv("XDG_SESSION_TYPE", "n/a"),
        os.getenv("DISPLAY", "n/a"),
        os.getenv("WAYLAND_DISPLAY", "n/a"),
        _BACKEND_NAME,
    )


# TITLE/TITLE_SW/TITLE_EW/TITLE_HAS/FLAGS are imported from common (shared with
# the matcher and RemoteHandler).
INDEX = "index"
OVERLAY = "overlay"
REMOTE = "remote"


class OverlayHandler:
    """Reads the overlay mapping file and provides information which overlay
    should be displayed depending on the program context."""

    def __init__(self, mapping, url_provider=None, enable_legacy_relay=False,
                 rpc_relay_enabled=False):
        self.log = logging.getLogger("PolyHost")
        log_env_info(self.log)
        self.last_update_msec = 0
        self.prev_win = None
        self.win = None
        self.title = None
        self.handle = None
        # url_provider(app_name) -> Optional[str] (BrowserUrlProvider.current_url,
        # injected by PolyCore); None disables URL matching. current_url holds
        # the value of the most recent match, for logging.
        self.url_provider = url_provider
        self.current_url = None
        self.current_entry = None
        # The focused app's NORMALISED name as the matcher saw it, so the
        # generic-icon path asks about the same application.
        self.app_name = None
        # The same two facts for an application the window backend cannot see at
        # all -- name and pid straight from the OS, no window and so no title.
        # See the no-window branch of `_decide_active_window`.
        self.windowless_app = None
        self.windowless_pid = None
        self.last_entry = None
        # Tracks whether overlays are currently enabled on the device, so a
        # same-app title change doesn't re-issue an ENABLE that's already in
        # effect (see handle_active_window).
        self.overlays_enabled = False
        # When the previous tick ran, so the accept timer can count REAL time
        # rather than the nominal cycle (see `_tick_elapsed_msec`).
        self._last_tick_at = None
        # The focused application's pid as the last non-skipped tick read it,
        # and whether the full path has RESOLVED focus for it. Both only matter
        # on macOS; see `_macos_can_skip_tick`.
        self._macos_front = None
        self._macos_resolved = False
        self.mapping = self.annotate(mapping.items())
        self.remote_handler = RemoteHandler(
            self.mapping, enable_legacy_relay=enable_legacy_relay,
            rpc_relay_enabled=rpc_relay_enabled)

    def annotate(self, entries, return_copy=True):
        """Annotate the yaml mapping for fast program-overlay lookup.

        Args:
            entries (dict_items): The deserialized yaml
            return_copy (bool, optional): Used internally, do not set
        """
        result = {}
        for keys, entry in entries:
            has_overlay = OVERLAY in entry.keys()
            has_remote = REMOTE in entry.keys()
            has_title = TITLE in entry.keys()
            has_starts_with = TITLE_SW in entry.keys() and entry[TITLE_SW]
            has_ends_with = TITLE_EW in entry.keys() and entry[TITLE_EW]
            has_contains = TITLE_HAS in entry.keys() and entry[TITLE_HAS]
            has_url = URL in entry.keys()
            has_urls_contains = URL_HAS in entry.keys() and entry[URL_HAS]
            has_os = OS in entry.keys() and entry[OS]
            has_match = TITLE_RE in entry.keys() and entry[TITLE_RE]

            entry[FLAGS] = [
                has_overlay,
                has_remote,
                has_title,
                has_starts_with,
                has_ends_with,
                has_contains,
                has_url,
                has_urls_contains,
                has_os,
                has_match,
            ]
            if has_starts_with:
                self.annotate(entry[TITLE_SW].items(), False)
            if has_ends_with:
                self.annotate(entry[TITLE_EW].items(), False)
            if has_contains:
                self.annotate(entry[TITLE_HAS].items(), False)
            if has_urls_contains:
                self.annotate(entry[URL_HAS].items(), False)
            if has_os:
                self.annotate(entry[OS].items(), False)
            if has_match:
                self.annotate(entry[TITLE_RE].items(), False)

            if return_copy:
                keys = keys.split(",")
                for key in keys:
                    result[key.strip().lower()] = entry

        return result

    def set_win(self, win=None, title=None, handle=None):
        """Set the active window.

        ⚠️ **Clears `app_name` too.** No argument means "no focused window";
        keeping the last app made `focused_app()` name an app no longer in
        front, and `PolyCore._maybe_send_generic_overlays` re-sent its icons.
        """
        self.win = win
        self.title = title
        self.handle = handle
        self.app_name = None
        # ⚠️ The URL belongs to the WINDOW. The windowless match reads
        # `self.current_url`, so a stale one could draw a web-app overlay for an
        # unrelated windowless app (Revix, #397).
        self.current_url = None
        # The window path and the windowless one are alternatives, never both:
        # whichever ran last is the answer, so entering one clears the other.
        self.windowless_app = None
        self.windowless_pid = None

    def _active_os(self):
        """OS of the machine running the focused app, for the mapping's `os` branch.

        Mirrors PolyCore._track_active_os: a forwarded window uses the
        FORWARDER's OS. Falls back to the local OS when nothing is forwarded or
        the forwarder reported UNKNOWN."""
        rh = getattr(self, "remote_handler", None)
        if rh is not None and self.is_remote_mapping_entry():
            forwarded = getattr(rh, "forwarded_os", None)
            if forwarded:
                return forwarded
        try:
            from polyhost.input.unicode_input import get_host_os
            return get_host_os()
        except Exception:            # never let OS detection break window matching
            return None

    def try_to_match_window(self, name, entry, title_known=True):
        # Matching is in common.find_matching_entry; here: re-entering the same
        # entry is ENABLE, a different one is OFF_ON. `title_known=False` is the
        # windowless path.
        try:
            matched = find_matching_entry(self.title, entry, self.current_url,
                                          self._active_os(),
                                          title_known=title_known)
        except re.error as e:
            self.log.warning(
                "Cannot match entry '%s': %s, because '%s'@%d with '%s'",
                name, entry, e.msg, e.pos, e.pattern,
            )
            return False, OverlayCommand.NONE

        if matched is None:
            return False, OverlayCommand.NONE
        if self.last_entry == matched:
            self.current_entry = matched
            return True, OverlayCommand.ENABLE
        self.current_entry = matched
        self.last_entry = matched
        return True, OverlayCommand.OFF_ON

    def log_win(self, raw_app_name, title=None, handle=None):
        """Log active window.

        ⚠️ `title` and `handle` are PASSED IN: on macOS each read is an
        `osascript` subprocess.

        ⚠️ The handle is formatted with **%s, never %d**. On macOS it is a tuple
        `(app name, window title)`; `%d` raised inside the `try`, so every Mac
        reported no active window at all.
        """
        self.log.info("Active App Changed: \"%s\", Title: \"%s\"  Handle: %s",
                      raw_app_name, _log_safe(title), handle)

    def _is_redundant_overlay_cmd(self, cmd):
        """True when ``cmd`` asks for the overlay state the device is already in
        (ENABLE while on, DISABLE while off). The caller drops it instead of
        paying a slave bridge-sync + 72-keycap refresh. DISABLE repeats every
        poll for an unmapped window whose title animates (a CLI spinner)."""
        return ((cmd == OverlayCommand.ENABLE and self.overlays_enabled)
                or (cmd == OverlayCommand.DISABLE and not self.overlays_enabled))

    def note_overlay_state(self, enabled):
        """Set the tracked device overlay state. PolyCore calls this after the
        device command; on failure it reverts the state so the next poll retries
        instead of ``_is_redundant_overlay_cmd`` dropping it."""
        self.overlays_enabled = enabled

    def handle_active_window(self, update_cycle_time_msec, accept_time_msec):
        """Decide the overlay action for the focused window, suppressing a
        redundant re-ENABLE/re-DISABLE. The state advances optimistically and
        ``PolyCore._overlay_cmd_job`` re-arms it (``note_overlay_state``) if the
        device call fails."""
        data, cmd = self._decide_active_window(update_cycle_time_msec, accept_time_msec)
        if self._is_redundant_overlay_cmd(cmd):
            return None, OverlayCommand.NONE
        if cmd in (OverlayCommand.ENABLE, OverlayCommand.OFF_ON):
            self.overlays_enabled = True
        elif cmd == OverlayCommand.DISABLE:
            self.overlays_enabled = False
        return data, cmd

    def _tick_elapsed_msec(self, update_cycle_time_msec):
        """How long the accept timer should count for this tick, in ms.

        ⚠️ The real elapsed time, not the nominal cycle: a macOS tick takes
        ~2.3 s, so six nominal 250 ms steps turned a 1 s debounce into 15 s
.

        ⚠️ The nominal cycle is the FLOOR: tests tick with no delay and would
        otherwise never accept anything.
        """
        now = _monotonic()
        previous, self._last_tick_at = self._last_tick_at, now
        if previous is None:
            return update_cycle_time_msec
        return max(update_cycle_time_msec, int((now - previous) * 1000))

    def _focused_entry_needs_title(self):
        """Does the focused app's mapping entry match on a title or a URL?

        Asked of the MAPPING, not `current_entry`: an unmatched title entry
        leaves `current_entry` None and must keep reading the title.
        """
        if self.is_remote_mapping_entry():
            # A forwarder reports the other machine's window; its changes do
            # not move this machine's topmost window at all.
            return True
        key = mapping_key(self.app_name, self.mapping) if self.app_name else None
        if key is None:
            return False
        flags = self.mapping[key].get(FLAGS) or ()
        return any(flags[f.value] for f in _TITLE_FLAGS if f.value < len(flags))

    def _macos_can_skip_tick(self):
        """True when this macOS tick can skip the pywinctl query entirely.

        pywinctl's `getActiveWindow()` costs two `osascript` processes (1.6 s
        median); `focused_app_pid()` is one in-process AX read. All three are
        needed:

        - the focused pid is UNCHANGED since the last read (None never is);
        - the full path has RESOLVED that pid: the marker is set only once the
          accept timer matures, so a pending switch is never skipped;
        - the app's entry does not match on a title or URL (a pid does not
          change on a retitle or tab switch).

        ⚠️ No cross-check with `getPID()`: it is one more `osascript`.

        ⚠️ A retitle on a title-independent app is seen only on the next
        unskipped tick, which can delay the shortcut re-harvest. A change of
        APPLICATION is never delayed.
        """
        front = focused_app_pid()
        if front is None or front != self._macos_front:
            self._macos_front = front
            self._macos_resolved = False
            return False
        if not self._macos_resolved:
            return False
        return not self._focused_entry_needs_title()

    def _decide_active_window(self, update_cycle_time_msec, accept_time_msec):
        self.last_update_msec = (self.last_update_msec
                                 + self._tick_elapsed_msec(update_cycle_time_msec))
        # Before the macOS skip, which would otherwise answer "same app,
        # nothing changed" for ever.
        self._recheck_context_url()
        if _IS_MACOS and self._macos_can_skip_tick():
            return None, OverlayCommand.NONE
        win = None
        # macOS only, None elsewhere: our own window, which pywinctl cannot
        # see there (see `own_process.own_front_app`). It takes the
        # windowless path below, named `polyhost`.
        own = own_front_app()
        if own is None:
            try:
                win = pwc.getActiveWindow()
            except Exception as e:
                self.log.warning("Failed retrieving active window: %s", e)

        if win:
            if self.prev_win != win:
                self.prev_win = win
                self.last_update_msec = 0
            if self.last_update_msec >= accept_time_msec:
                self.last_update_msec = accept_time_msec  * 2 #just to limit that
                # The handler commits to a focused window here, so the macOS
                # early-out may trust its identity from the next tick on. Set
                # BEFORE the early returns below, which are decisions too.
                self._macos_resolved = True
                # ⚠️ Read each ONCE: on macOS every access is an `osascript`
                # subprocess. Deriving the handle from the title instead was
                # NOT done: it would depend on pywinctl internals.
                handle = win.getHandle()
                title = win.title
                if not title and not _handle_identifies(handle):
                    # The window identifies nothing, so fall back to the app the
                    # window belongs to (see `_handle_identifies`). On macOS
                    # `getAppName()` is a cached attribute read, not another
                    # AppleScript call.
                    handle = win.getAppName()
                local_win_changed = (
                    self.win is None
                    or handle != self.handle
                    or title != self.title
                )

                if local_win_changed:
                    # remember active window
                    self.set_win(win, title, handle)
                    if title == "PolyHost":
                        return None, OverlayCommand.NONE
                    try:
                        raw_app_name = app_name_for(self.win)
                        self.log_win(raw_app_name, title, handle)
                        if self.mapping:
                            found = False
                            if platform.system() == 'Windows':
                                app_name = raw_app_name.split(".",-1)[0].lower()
                            else:
                                app_name = raw_app_name.lower()
                            # PolyHost's own windows report the interpreter
                            # (`pythonw`, `python3`); name them as ours so the
                            # ESC mark is the PolyKybd logo, not Python's.
                            app_name = own_app_name(app_name, self._win_pid())
                            # The taskbar and desktop are explorer.exe too, and
                            # File Explorer's keycaps do nothing there.
                            app_name = shell_app_name(app_name, handle)
                            self.app_name = app_name
                            # For a browser, resolve the focused tab's URL so the
                            # matcher can key overlays off the website (see
                            # handler/browser_url.py). None for non-browsers or
                            # when no reporter is available — matching then falls
                            # back to app-name + title exactly as before.
                            self.current_url = (
                                self.url_provider(app_name) if self.url_provider else None
                            )
                            if self.current_url:
                                # Log only the origin (scheme+host): the full URL
                                # can carry PII in the path/query (account ids,
                                # ticket numbers). Matching still uses the full
                                # self.current_url.
                                origin = urlsplit(self.current_url)
                                self.log.debug_detailed(
                                    "Browser URL for %s: %s://%s", app_name,
                                    origin.scheme, origin.netloc)
                            key = mapping_key(app_name, self.mapping)
                            if key is not None:
                                found, cmd = self.try_to_match_window(
                                    app_name, self.mapping[key]
                                )
                                if found:
                                    self.log.info("Changing to %s", app_name)
                                    data = self.get_overlay_data()
                                    if data is None:
                                        # ⚠️ A match with nothing to draw (a
                                        # `remote:` entry whose forwarder has
                                        # not reported) must not leave the last
                                        # app's keycaps up.
                                        # `current_entry` stays set for a later
                                        # forwarder report; `last_entry` is
                                        # dropped so returning is a full OFF_ON.
                                        self.last_entry = None
                                        return None, OverlayCommand.DISABLE
                                    return data, cmd
                                self.log.debug("App '%s' in mapping but title did not match (title='%s')", app_name, self.title)
                            if self.current_entry and not found:
                                self.current_entry = None
                                self.log.info("Nothing active")
                                return None, OverlayCommand.DISABLE
                    except Exception as e:
                        self.log.warning("Failed retrieving active window: %s", e)
                    self.log.info("No match")
                    return None, OverlayCommand.DISABLE
                elif self.is_remote_mapping_entry():
                    self.log.debug_detailed("Remote forwarder active (current_entry='%s'), checking for changes", self.current_entry.get("remote") if self.current_entry else None)
                    if self.remote_handler.remote_changed(self.current_entry):
                        self.log.info("Remote window changed")
                        if self.remote_handler.has_overlay():
                            return self.get_overlay_data(), OverlayCommand.OFF_ON
                        else:
                            return None, OverlayCommand.DISABLE
        else:
            # ⚠️ "No window" gets the same accept delay as a new window. KDE
            # Wayland reports no window for one tick every ~10 s; acting on it
            # resent all overlays and stopped Eden 21 times in 30 minutes
            #.
            if self.prev_win is not None:
                self.prev_win = None
                self.last_update_msec = 0
            if self.win is not None and self.last_update_msec < accept_time_msec:
                # Keep the query paid on macOS until the loss is decided, or the
                # skip would answer "same app" and the loss would never be seen.
                self._macos_resolved = False
                return None, OverlayCommand.NONE
            # ⚠️ NO WINDOW IS NOT NO APPLICATION. `getActiveWindow()` returns
            # None for some macOS apps (Photos, Notes, Freeform); the overlay
            # path needs only the name and pid from `frontmost_app()`. Only the
            # TITLE is lost, so the match runs with `title_known=False`: a
            # title-constrained entry fails, an app-name-only entry fires
            # (VS Code's `os: macos:` branch has no `title:` on purpose).
            name, pid = own if own is not None else frontmost_app()
            app = own_app_name(name.lower(), pid) if name else None
            # ⚠️ Do NOT arm the macOS skip here: a pid does not change when an
            # app GAINS a window, so the window would never be seen again
            # (Greptile P1, #397).
            #
            # ⚠️ Exception: PolyHost's OWN window. Without the skip every tick
            # paid `own_front_app()` on the Qt main thread and PolyHost dialogs
            # stuttered. `focused_app_pid()` still
            # moves when another app is activated. Use the pid the AX read
            # cached: focus can move before `own_front_app()` (CodeRabbit on
            # #1181).
            self._macos_resolved = own is not None and own[1] == self._macos_front
            if self.win is not None or app != self.windowless_app:
                self.set_win()
                self.windowless_app, self.windowless_pid = app, pid
                if own is not None:
                    self.log.info("Active App Changed: PolyHost's own window "
                                  "(pid %s)", pid)
                elif app:
                    self.log.info(
                        "No active window: the window backend (%s) reports none "
                        "while '%s' is frontmost -- drawing it from the app "
                        "name, without a title", _BACKEND_NAME, name)
                else:
                    self.log.info("No active window")
                # ⚠️ DISABLE whether or not a TEMPLATE was active: a generically
                # drawn app has no `current_entry`, and its mark and shortcut
                # icons stayed up. `_is_redundant_overlay_cmd`
                # drops a DISABLE while overlays are already off.
                self.current_entry = None
                # The app name is all this path has, and for an entry that
                # declares no title it is all the matcher needs. `self.app_name`
                # is set so the generic path asks about the same application the
                # mapping was tested against -- the reason that field exists.
                self.app_name = app
                key = mapping_key(app, self.mapping) if app else None
                if key is not None:
                    found, cmd = self.try_to_match_window(
                        app, self.mapping[key], title_known=False)
                    if found:
                        data = self.get_overlay_data()
                        if data is not None:
                            self.log.info(
                                "Changing to %s (no window, matched on the app "
                                "name alone)", app)
                            return data, cmd
                        # ⚠️ A match with nothing to draw must not leave the
                        # last app's keycaps up -- the same rule as the window
                        # branch, and `last_entry` is dropped for the same
                        # reason: returning here must be a full OFF_ON, never an
                        # ENABLE of a mapping another app left behind.
                        self.last_entry = None
                        self.current_entry = None
                return None, OverlayCommand.DISABLE

        return None, OverlayCommand.NONE

    def focused_app(self):
        """``(name, identity)`` for the focused application, or ``(None, None)``.

        ``identity`` is an :class:`AppIdentity` only for a FORWARDED window.

        ⚠️ Both come from here so "no template covers this app" and "draw a
        generic mark for this app" always mean the same application.
        """
        rh = getattr(self, "remote_handler", None)
        if rh is not None and self.is_remote_mapping_entry():
            name = getattr(rh, "name", None)
            if name:
                return name, rh.forwarded_identity(name)
            return None, None
        # ⚠️ `windowless_app` is the SAME question answered without a window
        # (see the no-window branch of `_decide_active_window`). It must be
        # consulted here rather than at the caller, so "which app is focused"
        # has one answer -- the mark and the shortcut harvest would otherwise be
        # able to disagree about it.
        return self.app_name or self.windowless_app, None

    def focused_os(self):
        """OS of the machine running the focused app (see `_active_os`): the
        forwarder's for a forwarded window, this machine's otherwise. The ESC
        mark needs it as well as the mapping, because one app name can mean two
        programs (`photos` on Windows and on macOS)."""
        return self._active_os()

    def focused_pid(self):
        """The focused LOCAL window's process id, or None.

        The OS-icon route (`app_icon_fetcher.overlay_for()`,
        `os_app_icon.app_identity()`) needs it and resolves none itself.

        ⚠️ **None for a FORWARDED window**: a local pid would name an unrelated
        process; `focused_app` returns the forwarded identity.

        Guarded: a cosmetic lookup must not take the overlay send with it.
        """
        rh = getattr(self, "remote_handler", None)
        if rh is not None and self.is_remote_mapping_entry():
            return None
        if self.win:
            return self._win_pid()
        # No window, but possibly still an app -- and the pid is what makes the
        # OS icon and the macOS AX harvest reachable, so losing it here would
        # leave a windowless app with a name and nothing to draw.
        return self.windowless_pid

    def focused_title(self):
        """The focused LOCAL window's title, or None.

        The shortcut harvest re-harvests on a retitle (see
        `services.shortcut_fetcher`). None for a forwarded or windowless app.
        """
        rh = getattr(self, "remote_handler", None)
        if rh is not None and self.is_remote_mapping_entry():
            return None
        if not self.win:
            return None
        title = self.title
        if isinstance(title, bytes):
            title = title.decode("utf-8", "replace")
        return title or None

    def focused_handle(self):
        """The focused LOCAL window's handle on Windows, or None.

        The UIA harvest reads this window instead of whatever has focus when the
        queued read runs. None elsewhere and for a forwarded window.
        """
        if platform.system() != "Windows":
            return None
        rh = getattr(self, "remote_handler", None)
        if rh is not None and self.is_remote_mapping_entry():
            return None
        if not self.win:
            return None
        try:
            handle = self.win.getHandle()
            return int(handle) if handle else None
        except Exception:
            return None

    def _win_pid(self):
        """The focused local window's pid, or None if it cannot be read."""
        return window_pid(self.win) if self.win else None

    def is_remote_mapping_entry(self):
        return (
            self.current_entry
            and self.current_entry[FLAGS][Flags.HAS_REMOTE.value]
        )  # 0 for remote

    def get_overlay_data(self):
        if (
            self.current_entry
            and self.current_entry[FLAGS][Flags.HAS_OVERLAY.value]
        ):  # 0 for overlay
            return self.current_entry[OVERLAY]
        # ⚠️ Only while a `remote:` entry is focused: the forwarder keeps
        # reporting after local focus moves on, and an ungated fallback kept a
        # forwarded app's template on the board.
        elif self.is_remote_mapping_entry() and self.remote_handler.has_overlay():
            return self.remote_handler.get_overlay_data()
        return None

    def covered_by_template(self) -> bool:
        """Does a hand-made overlay set cover the focused window RIGHT NOW?

        ⚠️ Not "did one just get sent": `handle_active_window` returns the
        template only on the tick the window CHANGES. Reading it off the return
        would let the generic fall-back overwrite the template a tick later.

        Answered from `get_overlay_data()` so it agrees with what a send carries.
        """
        return self.get_overlay_data() is not None

    def template_is_hosted(self) -> bool:
        """Is the covering template a PROGRAM INSIDE a terminal (nano, Vim, an AI
        CLI) rather than the terminal's own set?

        Then the terminal's shortcuts stay on the keycaps dimmed: Windows
        Terminal's through `_layered`, others' harvested shortcuts through
        `PolyCore._send_generic_overlays`. Answered for a forwarded window when
        a `remote:` entry shows it."""
        if self.is_remote_mapping_entry() and self.remote_handler.has_overlay():
            return self.remote_handler.template_is_hosted()
        return hosted_in_terminal(self.app_name, self.current_entry, self.mapping)

    def _recheck_context_url(self):
        """Re-match when the URL a mode reporter gave this window has changed.

        A report expiring (8 s) changes the answer with no event (an editor
        killed with ``kill -9``). Only for mode-reporter apps (Blender, GUI Vim
        and Emacs, terminals): a browser's lookup may call AppleScript on macOS,
        which must not run every tick."""
        if not self.current_url or self.url_provider is None or not self.app_name:
            return
        if context_reporter_for(self.app_name) is None and not is_terminal_app(self.app_name):
            return
        if self.url_provider(self.app_name) != self.current_url:
            self.invalidate_window_cache()

    def invalidate_window_cache(self):
        """Force the next poll to re-evaluate the focused window even if the OS
        reports no window/title change.

        A browser SPA can change URL without changing its title. Drops the
        cached title so ``local_win_changed`` trips next tick; the accept-time
        debounce is untouched."""
        self.title = None
        self.handle = None
        # ⚠️ And disarm the macOS skip, or it answers "same app, nothing
        # changed" and returns before the re-match this exists to force.
        self._macos_resolved = False

    def set_mapping(self, mapping):
        """Use a new overlay mapping (the user's overlay sets changed) and send
        the focused window's overlays again on the next tick."""
        self.mapping = self.annotate(mapping.items())
        self.remote_handler.mapping = self.mapping
        # A new mapping does not change what the DEVICE shows, so keep its state:
        # force_resend() marks overlays off, and a DISABLE for a window the new
        # mapping no longer matches would then be dropped as redundant, leaving a
        # removed user set's images on the keys.
        enabled = self.overlays_enabled
        self.force_resend()
        self.overlays_enabled = enabled

    def force_resend(self):
        """Reset window tracking so the next cycle triggers a fresh OFF_ON resend."""
        self.win = None
        self.title = None
        self.handle = None
        self.last_entry = None
        self.last_update_msec = 0
        # The device's overlays were reset/cleared on (re)connect, so the next
        # match must be allowed to enable them again (don't suppress).
        self.overlays_enabled = False
        # ⚠️ Same reason as `invalidate_window_cache`, and worse here: the
        # keyboard has just been CLEARED. The macOS skip would have returned
        # before the window query on every tick while the same title-independent
        # app stayed in front, so the board stayed blank until the user switched
        # apps (Greptile P1 and CodeRabbit, independently, #397).
        self._macos_resolved = False
        # ⚠️ And the WINDOWLESS app, for the same reason one level up: that
        # branch only runs when `win` exists or the app differs from
        # `windowless_app`, so leaving this set skipped the branch entirely and
        # the template it had matched was never resent (Greptile P1, #397).
        self.windowless_app = None
        self.windowless_pid = None
        self.remote_handler.reset_for_resend()

    def close(self):
        self.remote_handler.close()
