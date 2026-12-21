"""Harvest the focused app's shortcuts and render their icons, off the tick.

The sibling of `AppIconFetcher`, with heavier work:

* the HARVEST walks another process's tree: AT-SPI is a D-Bus round trip per
  node (budget 4000), UIA one cross-process `FindAllBuildCache`;
* a catalog subset may be downloaded (15 s timeout);
* every icon is rasterised through Pillow.

None of that may touch the HID worker or the Qt main thread. `overlays_for()`
is a dict lookup: an unseen app is queued and the answer arrives via
`on_ready`, so the core can re-send while the app is still focused.

⚠️ AN EMPTY RESULT IS CACHED: most apps expose nothing, and every window
switch would otherwise re-walk the tree.

⚠️ A WINDOW TITLE CHANGE RE-HARVESTS: menus change under a cached answer
(Kate adds Save/Undo/Copy once a document is open). Three guards bound the
cost (measured with `tools/atspi_event_probe.py`):

* one harvest in flight per app, so a burst of titles (Kate retitles on every
  keystroke) collapses into one follow-up;
* a re-harvest returning the SAME shortcuts backs off, 5 s doubling to
  2 min; different shortcuts reset it;
* a FLOOR of 3 s between re-harvests of one app whatever the result (a
  clock in the title would reset the backoff). A title change inside the
  floor is taken once it passes.

A NEW PID for a cached app re-harvests once, past all three guards: a fresh
instance starts on its own page.

The old answer is served until the new one lands. An event listener was
rejected: Qt emits no object:children-changed when menus are rebuilt.

⚠️ EVERY ANSWER IS ALSO KEPT PER TITLE for `TITLE_CACHE_SECONDS` (30 min), so
returning to a title costs no harvest (a browser retitles per tab). An older entry is read again on next focus.

A harvest still running when focus leaves its app is CANCELLED (`_resolve`
passes `cancel`); only the out-of-process UIA harvest honours it (see
`shortcut_source.out_of_process`).
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import sys
import threading
import time

from polyhost.services import icon_catalog, shortcut_overlays, shortcut_source

IDLE_SECONDS = 30.0

#: Backoff for a title-triggered re-harvest that found nothing new: the first
#: wait, and the cap it doubles towards. See the module docstring.
REHARVEST_BACKOFF_FIRST = 5.0
REHARVEST_BACKOFF_MAX = 120.0
#: The floor between two re-harvests of one app, whatever they returned.
REHARVEST_MIN_GAP = 3.0
#: How long an answer is served for a title it was harvested under. The
#: maintainer's number (2026-10-15): see the module docstring.
TITLE_CACHE_SECONDS = 30 * 60


#: Keys `title_tag`'s hash. Random per process and never written anywhere, so a
#: log reader cannot test guessed titles against a logged hash (Sourcery, #393).
_TITLE_KEY = os.urandom(16)


def title_tag(title: str | None) -> str:
    """A window title as the log may show it: a short keyed hash and the length.

    ⚠️ Never the title itself: the log bundle masks titles only in lines it
    knows. The length matches `<redacted:N chars>`; the hash links lines for one
    title within a run. ⚠️ Keyed (HMAC with `_TITLE_KEY`) so a guessed title
    cannot be confirmed offline.
    """
    if title is None:
        return "no title"
    digest = hmac.new(_TITLE_KEY, title.encode("utf-8", "replace"),
                      hashlib.sha256).hexdigest()[:6]
    return f"title #{digest} ({len(title)} chars)"


def _now() -> float:
    """The re-harvest clock. A function so tests can move it."""
    return time.monotonic()


def _signature(overlays: dict) -> frozenset:
    """What a harvest drew, without the pixels: which icon on which key."""
    return frozenset((source, frozenset(keys)) for source, keys in overlays.items())


def _auto_fetch_enabled() -> bool:
    """May the icon fonts be downloaded? The same switch as the app logos."""
    try:
        from polyhost.services import app_icons
        return app_icons.auto_fetch_enabled()
    except Exception:   # noqa: BLE001
        return True


def enabled() -> bool:
    """Is the shortcut fall-back switched on?

    Separate from `shortcut_icon_auto_fetch` (network only): this governs
    whether another application's accessibility tree is read at all.
    """
    try:
        from polyhost.settings import read_setting
        return bool(read_setting("shortcut_icons_enabled", True))
    except Exception:
        return True


class ShortcutIconFetcher:
    """A work queue over harvest → plan → fetch → render, cached per app."""

    def __init__(self, on_ready=None, cache_dir: str | None = None):
        self.log = logging.getLogger("PolyHost")
        self._on_ready = on_ready
        self._cache_dir = cache_dir
        self._overlays: dict[str, dict] = {}     # app -> {source_name: {(mod, kc): mask}}
        self._queue: list[str] = []
        self._inflight: set[str] = set()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._shutting_down = False
        self._told: set[tuple] = set()
        # app -> shortcuts harvested on the forwarder's machine. Keyed on the app
        # alone (only the drawing depends on height/corner) and kept across
        # `forget()`.
        self._harvested: dict[str, tuple] = {}
        # app -> the pid it was focused as. ⚠️ On macOS this decides whether the
        # harvest reads the intended app or NSWorkspace's stale frontmost. See
        # `shortcut_source.macos._frontmost_name`.
        self._pids: dict[str, int] = {}
        # Title-triggered re-harvest (module docstring). `_titles`: latest title per
        # app; the rest is per cache KEY: harvest title, what it drew, and the
        # (interval, not_before) backoff.
        self._titles: dict[str, str] = {}
        self._harvest_title: dict[str, str] = {}
        self._drew: dict[str, frozenset] = {}
        self._backoff: dict[str, tuple[float, float]] = {}
        self._harvested_at: dict[str, float] = {}
        # Keys whose app came back under a NEW pid: one re-harvest each, past the
        # title test, the floor and the backoff.
        self._restarted: set[str] = set()
        # key -> {title: (overlays, signature, harvested_at)} for TITLE_CACHE_SECONDS.
        # `_overlays` is the answer being served; revisited titles come from here.
        self._by_title: dict[str, dict[str, tuple]] = {}
        # The focused app, from `note_focus` (every tick) and `overlays_for`.
        # A harvest of any other app is cancelled (`_resolve`).
        self._focused: str | None = None
        # The window handle the harvest in flight was asked for, taken with
        # its title when it was dequeued (`_run_queue`). Only the one harvest
        # thread reads or writes it.
        self._harvest_hwnd: int | None = None
        # app -> the focused window's handle (Windows): which window to read.
        self._hwnds: dict[str, int] = {}

    # ------------------------------------------------------------------

    def overlays_for(self, app: str, harvested=None, pid: int | None = None,
                     title: str | None = None, hwnd: int | None = None) -> dict:
        """{source_name: {(modifier, keycode): mask}} for an app; {} until known.

        ⚠️ Keyed on the app AND the render settings: a height or corner change must
        invalidate the masks.

        `harvested` supplies the shortcuts for an app on the FORWARDER's machine
        (relayed as text, `services.shortcut_relay`); everything after the harvest
        happens here.

        ⚠️ Pass `()` only for "the other machine found nothing", never for "no answer
        yet": an empty result is cached for the life of the process.
        `RemoteHandler.forwarded_shortcuts` answers None until it knows.

        `title`: a change from the cached answer's title queues a re-harvest while
        the cached answer is returned. None never re-harvests.

        `hwnd` (Windows): the harvest reads THAT window, not whatever has focus
        when it runs.
        Not part of the cache key, like `pid`.
        """
        if not app or not enabled():
            return {}
        if harvested is not None:
            self._harvested[app] = tuple(harvested)
        self._focused = app
        key = f"{app}\x00{icon_catalog.icon_height()}\x00{icon_catalog.icon_placement()}"
        with self._lock:
            # Under the lock with `_titles`, which `_run_queue` snapshots
            # together with it: written outside, a dequeue in between could
            # pair the new window with the old title (Revix, #393).
            if hwnd is not None:
                self._hwnds[app] = int(hwnd)
            else:
                # ⚠️ Not the previous window's handle: the harvest would read
                # a window that is no longer the focused one (Revix, #393).
                self._hwnds.pop(app, None)
            if pid is not None:
                # ⚠️ Not part of the cache key, like `_harvested`: a pid says which process to
                # read. A new pid re-harvests once (`_restarted`), keeping the old answer on
                # screen meanwhile.
                previous_pid = self._pids.get(app)
                self._pids[app] = int(pid)
                if previous_pid is not None and previous_pid != int(pid):
                    prefix = f"{app}\x00"
                    # A failed FIRST read has a backoff and no answer: the
                    # new process must not inherit it (Greptile, #393).
                    for k in [k for k in self._backoff
                              if k.startswith(prefix) and k not in self._overlays]:
                        del self._backoff[k]
                    for k in self._overlays:
                        if k.startswith(prefix):
                            self._restarted.add(k)
                            self._backoff.pop(k, None)
                            # The old process's per-title answers say nothing
                            # about the new one's pages.
                            self._by_title.pop(k, None)
            if title is not None:
                self._titles[app] = title
            if key in self._overlays:
                if title is not None:
                    self._serve_title(key, title)
                cached = self._overlays[key]
                why = self._reharvest_reason(key, title)
                if why is None:
                    return cached
                self.log.info("Shortcut icons for '%s': reading it again (%s)",
                              app, why)
                self._queue.append(key)
            else:
                cached = {}
                _, not_before = self._backoff.get(key, (0.0, 0.0))
                if (key not in self._queue and key not in self._inflight
                        and _now() >= not_before):
                    self._queue.append(key)
        self._ensure_thread()
        self._wake.set()
        return cached

    def note_focus(self, app: str | None):
        """The app the window tracker sees focused NOW, called on every tick.

        `overlays_for` is not called for every focus (template without gap filling,
        no app named). This cancels a read of an app focus has LEFT (`_resolve`'s
        `cancel`) (#393). None also cancels.
        """
        self._focused = app

    def _serve_title(self, key: str, title: str):
        """Under `_lock`: serve the cached answer for `title`, if it has one.

        Switches `_overlays[key]` and its harvest title, so `_wants_reharvest` asks
        nothing. An entry past TITLE_CACHE_SECONDS is dropped and the title reads as
        new.
        """
        if self._harvest_title.get(key) == title or key in self._restarted:
            return
        entry = self._title_entry(key, title)
        if entry is None:
            return
        self._overlays[key], self._drew[key], at = entry
        self._harvest_title[key] = title
        self.log.info("Shortcut icons for '%s': %s served from the cache "
                      "(read %d s ago, %d icon source(s)), no read",
                      key.split("\x00", 1)[0], title_tag(title), _now() - at,
                      len(entry[0]))

    def _title_entry(self, key: str, title: str):
        """Under `_lock`: the fresh per-title entry, or None. Drops a stale one."""
        titles = self._by_title.get(key)
        entry = titles.get(title) if titles else None
        if entry is None:
            return None
        if _now() - entry[2] >= TITLE_CACHE_SECONDS:
            del titles[title]
            self.log.info("Shortcut icons for '%s': the cached answer for %s is "
                          "%d min old, dropped", key.split("\x00", 1)[0],
                          title_tag(title), (_now() - entry[2]) // 60)
            return None
        return entry

    def _remember_title(self, key: str, title: str, overlays: dict):
        """Under `_lock`: keep this answer for `title`, and evict the expired."""
        now = _now()
        titles = self._by_title.setdefault(key, {})
        for old in [t for t, e in titles.items()
                    if now - e[2] >= TITLE_CACHE_SECONDS]:
            del titles[old]
        titles[title] = (overlays, self._drew[key], now)

    def _wants_reharvest(self, key: str, title: str | None) -> bool:
        """Under `_lock`: has the title or the process moved on from the
        cached answer's? See `_reharvest_reason`."""
        return self._reharvest_reason(key, title) is not None

    def _reharvest_reason(self, key: str, title: str | None) -> str | None:
        """Under `_lock`: why the cached answer must be read again, or None.

        A new pid skips the title test and the floor, not the backoff. The reason is
        a sentence for the log line.
        """
        if key in self._queue or key in self._inflight:
            return None
        _, not_before = self._backoff.get(key, (0.0, 0.0))
        if key in self._restarted:
            return "the app runs as a new process" if _now() >= not_before else None
        if title is None:
            return None
        harvested_under = self._harvest_title.get(key)
        if harvested_under is None:
            return None
        if harvested_under == title:
            # Read again once aged out of the per-title cache, or if it never entered it
            # (a window that changed mid-read; Revix, #393).
            entry = self._by_title.get(key, {}).get(title)
            if entry is not None and _now() - entry[2] < TITLE_CACHE_SECONDS:
                return None
            why = (f"the answer for {title_tag(title)} was not cached"
                   if entry is None else
                   f"the answer for {title_tag(title)} is over "
                   f"{TITLE_CACHE_SECONDS // 60} min old")
        else:
            why = f"new {title_tag(title)}, not cached"
        not_before = max(not_before,
                         self._harvested_at.get(key, 0.0) + REHARVEST_MIN_GAP)
        return why if _now() >= not_before else None

    def _note_result(self, key: str, overlays: dict | None, title: str | None,
                     remember: bool = True):
        """Under `_lock`: record a harvest and move the backoff.

        Only a RE-harvest's answer moves it. None ("did not look") always backs off,
        first read included, but records nothing else, so the pending title or pid
        is retried after the backoff.
        """
        restarted = key in self._restarted
        # A new process: its answer is a first answer, not a repeat.
        previous = None if restarted else self._drew.get(key)
        self._harvested_at[key] = _now()
        if overlays is None:
            # ⚠️ Every time, the FIRST read too: `overlays_for` re-queues an uncached app
            # on every tick, so a failing first read would repeat every 250 ms (Greptile,
            # #393).
            self._back_off(key)
            return
        self._restarted.discard(key)
        self._overlays[key] = overlays
        self._drew[key] = _signature(overlays)
        # "" for a harvest made under no title, so a title that appears later
        # still differs from it. `focused_title()` never reports "".
        self._harvest_title[key] = title if title is not None else ""
        if remember:
            self._remember_title(key, self._harvest_title[key], overlays)
        if previous is None:
            self._backoff.pop(key, None)
            return
        if self._drew[key] != previous:
            self._backoff[key] = (0.0, 0.0)
            return
        self._back_off(key)

    def _back_off(self, key: str):
        """Under `_lock`: double the key's backoff, 5 s to 2 min."""
        interval, _ = self._backoff.get(key, (0.0, 0.0))
        interval = min(max(REHARVEST_BACKOFF_FIRST, interval * 2),
                       REHARVEST_BACKOFF_MAX)
        self._backoff[key] = (interval, _now() + interval)

    def forget(self):
        """Drop every cached answer, so the next focus re-harvests.

        Called on settings change or device reconnect: a plan built with auto-fetch
        off has no icons.
        """
        with self._lock:
            self._overlays.clear()
            self._harvest_title.clear()
            self._drew.clear()
            self._backoff.clear()
            self._harvested_at.clear()
            self._restarted.clear()
            self._by_title.clear()
        self._told.clear()

    def stop(self):
        """Stop the thread. Safe twice, never raises — see AppIconFetcher.stop."""
        with self._lock:
            self._shutting_down = True
            self._stop.set()
            thread = self._thread
            self._thread = None
        self._wake.set()
        if thread is not None:
            thread.join(timeout=2)
        # The harvest helper process, if this process ever started one. Looked up
        # rather than imported: a platform that never harvested out of process
        # has nothing to stop.
        helper = sys.modules.get("polyhost.services.shortcut_source.out_of_process")
        if helper is not None:
            helper.stop()

    # ------------------------------------------------------------------

    def _say(self, app: str, reason: str):
        key = (app, reason)
        if key in self._told:
            return
        self._told.add(key)
        self.log.info("No shortcut icons for '%s' (%s)", app, reason)

    def _ensure_thread(self):
        with self._lock:
            if self._shutting_down:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop,
                                            name="poly-shortcut-icons", daemon=True)
            self._thread.start()

    def _loop(self):
        # ⚠️ This thread ends after IDLE_SECONDS; what the harvest backend built here
        # (on Windows a COM apartment and IUIAutomation) must be released HERE. Handing
        # it to the next thread crashed the daemon (see `shortcut_source.uia`).
        try:
            self._run_queue()
        finally:
            shortcut_source.release_thread()

    def _run_queue(self):
        while not self._stop.is_set():
            with self._lock:
                key = self._queue.pop(0) if self._queue else None
                if key is not None:
                    self._inflight.add(key)
                    # The title this harvest answers for: the newest one, read
                    # as it STARTS. A title that arrives mid-walk is newer than
                    # the answer and queues the one follow-up.
                    harvesting_title = self._titles.get(key.split("\x00", 1)[0])
                    harvesting_pid = self._pids.get(key.split("\x00", 1)[0])
                    # ⚠️ Taken WITH the title, under the same lock: a handle
                    # read later could name a newer window than the title the
                    # answer is filed under (Sourcery, #393).
                    self._harvest_hwnd = self._hwnds.get(key.split("\x00", 1)[0])
            if key is None:
                self._wake.clear()
                if not self._wake.wait(IDLE_SECONDS):
                    return
                continue
            app, height, placement = key.split("\x00")
            overlays = self._resolve(app, int(height), placement)
            with self._lock:
                # ⚠️ None means "never LOOKED" and must not be cached; an empty dict IS
                # cached, so storing None as one would pin "no shortcuts" forever.
                # ⚠️ Kept per title only if title and process held for the whole read:
                # Chrome's tabs share one window handle (Greptile, #393), and an old process
                # must not refill a cache its restart cleared (Sourcery, #393). Still served
                # now.
                held = (self._titles.get(app) == harvesting_title
                        and self._pids.get(app) == harvesting_pid)
                if overlays is not None and not held:
                    self.log.info("Shortcut icons for '%s': the window changed "
                                  "during the read (%s), answer not cached",
                                  app, title_tag(harvesting_title))
                self._note_result(key, overlays, harvesting_title, remember=held)
                self._inflight.discard(key)
                if (overlays is not None
                        and self._pids.get(app) != harvesting_pid):
                    # The app restarted mid-walk: this answer is the OLD
                    # process's, so the new one is still owed a harvest.
                    self._restarted.add(key)
            if overlays and self._on_ready is not None:
                try:
                    self._on_ready(app)
                except Exception:
                    # An escape would reach threading.excepthook, which this app
                    # routes into crash_log.txt — a failing observer would then
                    # put a spurious crash in every later problem report.
                    self.log.debug("shortcut-icon ready callback failed",
                                   exc_info=True)

    def _resolve(self, app: str, height: int, placement: str) -> dict | None:
        """Everything slow, on this thread. `{}` for a failure, None to retry.

        The log separates three causes of `{}`, which need different fixes: backend
        unusable (install the bridge / grant Accessibility on macOS), app exposes
        nothing, nothing matched a concept (curation). See
        `shortcut_source.harvest` for macOS.

        ⚠️ **None means "did not look"**, and `_loop` must not cache it.
        """
        relayed = self._harvested.get(app)
        if relayed is not None:
            # Forwarded app: harvested on its own machine. The local backend would never
            # find it here.
            shortcuts = relayed
            if not shortcuts:
                self._say(app, "the forwarder harvested it and it exposes no "
                               "accelerators")
                return {}
        else:
            unusable = shortcut_source.unavailable_reason()
            if unusable is not None:
                # ⚠️ Log the REASON: the usual causes are an interpreter that cannot see the
                # system PyGObject, or an ungranted macOS permission, and both read as "no
                # shortcuts" otherwise.
                self._say(app, unusable)
                return {}
            reason: dict = {}
            # ⚠️ Cancelled once focus has left this app: a read that took two
            # minutes on a long Chrome tab otherwise ran on for a tab nobody
            # was looking at any more (2026-10-15).
            shortcuts = shortcut_source.harvest(
                app, reason=reason, pid=self._pids.get(app),
                cancel=lambda: self._focused != app,
                hwnd=self._harvest_hwnd)
            if not shortcuts:
                # ⚠️ The backend's own sentence when it has one: "exposes no accelerators" is
                # only one of six ways the macOS backend returns [].
                self._say(app, reason.get("why")
                          or "the app exposes no accelerators")
                # Nothing was learned about this app, so do not cache it;
                # `_loop` reads the None, and its comment says why.
                return None if reason.get("retry") else {}
        # ⚠️ Load the codepoint table BEFORE planning: the planner uses it to reject
        # derived names the catalog lacks. Failure is not fatal (that fall-back is
        # skipped).
        # Icon fonts are downloads, so `shortcut_icon_auto_fetch` governs them too;
        # off means cache-only.
        allow_network = _auto_fetch_enabled()
        try:
            codepoints = icon_catalog.load_codepoints(
                self._cache_dir, allow_network=allow_network)
        except Exception:
            self.log.debug("shortcut codepoints unavailable for '%s'", app,
                           exc_info=True)
            codepoints = {}
        report = shortcut_overlays.plan_report(shortcuts, known_names=codepoints,
                                               app=app)
        slots = report.slots
        self._report(app, shortcuts, report)
        if not slots:
            self._say(app, f"none of its {len(shortcuts)} shortcut labels "
                           "matched an icon concept")
            return {}
        # ⚠️ ONE FETCH AND ONE RENDER PER CATALOG: Fluent and Material are fetched
        # differently (named subset vs whole font), so `render` draws one face and the
        # results merge here.
        by_face = shortcut_overlays.icon_names_by_face(slots)
        # ⚠️ Request the WHOLE LEXICON plus this app's derived names: `subset_path`
        # caches per name set, so a per-app set would be a new download for every app.
        floor = shortcut_overlays.lexicon_names_by_face()
        overlays: dict = {}
        for face, names in sorted(by_face.items()):
            wanted = sorted(set(names) | set(floor.get(face, ())))
            reasons: dict = {}
            try:
                font = icon_catalog.fetch_subset(wanted, self._cache_dir, face=face,
                                                 allow_network=allow_network,
                                                 reasons=reasons)
                lexicon = sorted(floor.get(face, ()))
                if not font and not allow_network and lexicon and wanted != lexicon:
                    # ⚠️ Offline, a subset with derived names was never fetched; draw from the
                    # cached lexicon-only subset. `render` skips names it lacks.
                    font = icon_catalog.fetch_subset(lexicon, self._cache_dir,
                                                     face=face, allow_network=False)
                table = (codepoints if face == icon_catalog.MATERIAL
                         else icon_catalog.load_codepoints(
                             self._cache_dir, allow_network=allow_network,
                             face=face))
            except Exception:
                self.log.debug("shortcut icon subset failed for '%s' (%s)", app,
                               face, exc_info=True)
                continue
            if not font or not table:
                # ⚠️ Per face, not fatal: one face failing must not blank the other.
                # ⚠️ Name WHICH is missing; the causes (refused download, unwritable cache,
                # proxy page with 200, stylesheet without url) need different fixes.
                missing = ("the font" if not font else "the codepoint table")
                self._say(app, f"the {face} icons are neither cached nor "
                               f"reachable -- {missing} is missing"
                               + (f" ({reasons[face]})" if reasons.get(face) else ""))
                continue
            try:
                overlays.update(shortcut_overlays.render(
                    slots, font, table, height=height, placement=placement,
                    face=face))
            except Exception:
                self.log.debug("shortcut icon render failed for '%s' (%s)", app,
                               face, exc_info=True)
        if not overlays:
            return {}
        drawn = sum(len(v) for v in overlays.values())
        if drawn < len(slots):
            # A concept the subset font did not carry — planned, then dropped at
            # render time. Worth its own line: it is the one refusal the plan
            # report above cannot predict.
            self.log.info("  %d icon(s) planned for '%s' were not in the "
                          "fetched font and were skipped", len(slots) - drawn, app)
        return overlays

    def _report(self, app, shortcuts, report):
        """What this app's harvest produced, in a form that can be pasted back.

        ⚠️ INFO, not debug: the user needs to see which key got which icon and which
        labels were refused, and debug needs `--dev 2`. Three lines per app, once
        per session (cached).
        """
        self.log.info("Shortcut icons for '%s': %d shortcut(s) harvested -> %s",
                      app, len(shortcuts), report.summary())
        if report.slots:
            drawn = " ".join(
                f"{shortcut_overlays.pretty_key(s.modifier, s.keycode)}={s.concept}"
                for s in sorted(report.slots, key=lambda s: (s.modifier, s.keycode)))
            self.log.info("  drawn: %s", drawn)
        for why, items in sorted(report.refused.items()):
            self.log.info("  no icon (%s): %s", why, " ".join(items))
