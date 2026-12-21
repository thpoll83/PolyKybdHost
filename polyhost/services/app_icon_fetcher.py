"""Resolve the focused app to a rendered mark, off the caller's thread.

⚠️ THE THREAD IS REQUIRED: `fetch_icon` is an HTTP GET with a 15 s timeout,
forbidden on both other candidates:

* the **HID worker** (1 s reconnect probe, 250 ms console read);
* the **GUI main thread** (`wincompose_install.find_installer()` froze the
  tray ~10 s this way).

`overlay_for()` is a dict lookup; an unseen name is queued, and the answer
comes on a later call or via `on_ready`, so the core can re-send while the
app is still focused.

Misses are cached as None: one resolution per process, not per switch.

⚠️ **Keyed on the APP NAME**: the candidate list now needs
`os_app_icon.app_identity()` (file I/O, process access on Windows), which the
window tick must not do. The identity is a function of the name.
"""

from __future__ import annotations

import logging
import threading

from polyhost.services import app_icons, os_app_icon

# How long a fetch thread lingers with nothing to do before ending. It restarts
# on the next unseen app, so this is only about not holding a thread for the
# life of a session that has settled.
IDLE_SECONDS = 30.0


def _identity_signature(given):
    """What this identity CARRIES, or None when it carries nothing.

    An empty dict (a report before the forwarder resolved anything) is not an
    identity. The signature lets a later report that adds the icon count as new
    information.
    """
    if given is None:
        return None
    if isinstance(given, dict):
        names = tuple(given.get("names") or ())
        key = given.get("icon_key") or ""
        has_icon = bool(given.get("icon"))
        return (names, key, has_icon) if (names or key or has_icon) else None
    names = tuple(getattr(given, "names", ()) or ())
    has_icon = bool(getattr(given, "icon", None))
    return (names, getattr(given, "icon_path", ""), has_icon) \
        if (names or has_icon) else None


def _as_identity(given, app_name=""):
    """A forwarded identity as an `AppIdentity`, whatever shape it arrived in.

    ⚠️ THE FORWARDED ONE IS A DICT (`{"names": (...), "icon": b"...",
    "icon_key": "..."}`), while consumers use `getattr(identity, "names", ())`. A
    dict was silently discarded: `OS names: <none>` for apps the forwarder had
    resolved.

    Raises on any other type rather than degrading silently.
    """
    if given is None or isinstance(given, os_app_icon.AppIdentity):
        return given
    if isinstance(given, dict):
        # ⚠️ A STAND-IN PATH: the real one is on the other machine, and an empty path
        # gave every forwarded app the slug `"os:"`, so switching apps sent nothing.
        # The key is a content hash, so a changed icon changes the slug.
        # `app_icons.os_slug` now adds its own digest; this still names the source
        # ("forwarded@<key>") in the log.
        path = given.get("icon_path", "")
        if not path and given.get("icon"):
            key = given.get("icon_key") or ""
            path = "%s@%s" % (app_name or "forwarded", key[:12]) if key else app_name
        return os_app_icon.AppIdentity(
            icon=given.get("icon"),
            icon_path=path,
            names=tuple(given.get("names") or ()))
    raise TypeError("a forwarded identity must be a dict or an AppIdentity, "
                    "got %r" % (type(given).__name__,))


class AppIconFetcher:
    """A small work queue over `app_icons`, with an in-memory result cache."""

    def __init__(self, on_ready=None, cache_dir: str | None = None):
        self.log = logging.getLogger("PolyHost")
        self._on_ready = on_ready
        self._cache_dir = cache_dir
        self._masks: dict[str, tuple] = {}       # app name -> (mask, resolved name)
        self._queue: list[str] = []
        # ⚠️ Slugs being fetched: without this the poll re-queues them every tick,
        # duplicating the request and the `on_ready` re-send.
        self._inflight: set[str] = set()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._shutting_down = False
        self._told: set[tuple] = set()           # (app, reason) already logged
        # Why a miss missed, recorded on the FETCH thread. ⚠️ Not re-derived in
        # `overlay_for`: that would read the settings file per poll, and the setting
        # as it is now, not when refused.
        self._why: dict[str, str] = {}
        # The pid an app was first seen with, so the fetch thread can resolve
        # the identity the window tick was not allowed to.
        self._asked_for: dict[str, object] = {}
        # app name -> an AppIdentity the CALLER already resolved (forwarder
        # mode). Absent for a local app, which this side resolves itself.
        self._given_identity: dict[str, object] = {}
        self._given_identity_sig: dict[str, object] = {}
        # app name -> the OS keys of the machine running it, for an
        # OS-qualified shipped mark (`app_icons.candidates`).
        self._os_keys: dict[str, tuple] = {}

    # ------------------------------------------------------------------

    def overlay_for(self, app_name: str, pid=None, identity=None, os_keys=()):
        """(mask, resolved name) for an app, without blocking. mask is None until known.

        A None mask means "still resolving" or "nothing can draw it"; both mean draw
        nothing now, and only the first calls `on_ready`.

        ⚠️ NO I/O: the window tick calls this continuously.

        `os_keys`: the OS running the app. One name can run on two machines (a local
        `photos` and a forwarded Mac's), so a cache entry for another OS is dropped.
        """
        if not app_name:
            return None, None
        os_keys = tuple(os_keys or ())
        with self._lock:
            if self._os_keys.get(app_name, os_keys) != os_keys:
                # ANOTHER machine's app under the same name: everything known
                # about the old one goes, the forwarded identity and the pid
                # included, or a local `photos` resolves with a forwarded Mac's
                # icon and names.
                self._masks.pop(app_name, None)
                self._why.pop(app_name, None)
                self._given_identity.pop(app_name, None)
                self._given_identity_sig.pop(app_name, None)
                self._asked_for.pop(app_name, None)
            self._os_keys[app_name] = os_keys
            # ⚠️ A FORWARDED app is resolved on its own machine and the identity comes
            # with the report. Recorded BEFORE the cache is read (race below).
            # ⚠️ Keyed on what the identity CONTAINS: names and icon arrive in separate
            # reports, so "already had one" would ignore the icon.
            richer = _identity_signature(identity)
            first_identity = (richer is not None
                              and richer != self._given_identity_sig.get(app_name))
            if first_identity:
                self._given_identity[app_name] = _as_identity(identity,
                                                              app_name)
                self._given_identity_sig[app_name] = richer
            if app_name in self._masks:
                mask, resolved = self._masks[app_name]
                # ⚠️ A MISS RESOLVED BEFORE THE IDENTITY ARRIVED IS RETRIED. The forwarder's
                # first report has no identity (resolving takes ~100-300 ms), and the daemon's
                # tick can resolve first and cache the miss. Only a MISS is dropped: a late identity never
                # removes a working mark.
                if mask is None and first_identity:
                    del self._masks[app_name]
                    self._why.pop(app_name, None)
                    self._told = {(a, r) for (a, r) in self._told
                                  if a != app_name}
                else:
                    if mask is None:
                        self._say(app_name, self._why.get(
                            app_name, "nothing could draw a mark for it"))
                    return mask, resolved
            self._asked_for.setdefault(app_name, pid)
            if app_name not in self._queue and app_name not in self._inflight:
                self._queue.append(app_name)
        self._ensure_thread()
        self._wake.set()
        return None, None

    def forget_misses(self):
        """Drop the negative cache, so a slug looked up while offline is retried.

        ⚠️ Otherwise turning `shortcut_icon_auto_fetch` back ON has no effect until a
        restart. The log dedupe is cleared too, so a repeated miss is reported once
        more.
        """
        with self._lock:
            for key in [k for k, (mask, _) in self._masks.items() if mask is None]:
                del self._masks[key]
                # Bookkeeping, not behaviour: `_why` is read only for a key that
                # HAS a cached miss, and a re-fetch overwrites it -- so leaving
                # it behind is unobservable (mutation-checked). Dropped anyway so
                # the negative cache and its explanation cannot disagree.
                self._why.pop(key, None)
        self._told.clear()

    def stop(self):
        """Stop the fetch thread. Safe to call twice, and never raises.

        ⚠️ One-way flag under the same lock the start path takes, or a window
        switch landing here concurrently restarts the thread after shutdown —
        the same race `_start_wincompose_settle` guards.
        """
        with self._lock:
            self._shutting_down = True
            self._stop.set()
            thread = self._thread
            self._thread = None
        self._wake.set()
        if thread is not None:
            thread.join(timeout=1)

    # ------------------------------------------------------------------

    def _say(self, app_name: str, reason: str):
        """One INFO line per (app, reason).

        ⚠️ Deduped because the window tick runs continuously: undeduped this is
        one line per poll for any app with no mark, which is most of them.
        """
        key = (app_name, reason)
        if key in self._told:
            return
        self._told.add(key)
        self.log.info("No program icon for '%s' (%s)", app_name, reason)

    def _ensure_thread(self):
        with self._lock:
            if self._shutting_down:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop,
                                            name="poly-app-icons", daemon=True)
            self._thread.start()

    def _loop(self):
        while not self._stop.is_set():
            with self._lock:
                key = self._queue.pop(0) if self._queue else None
                if key is not None:
                    self._inflight.add(key)
                    # Read in the SAME hold that marks it in flight: from the
                    # moment it is in flight, what it resolves for is fixed.
                    pid = self._asked_for.get(key)
                    given = self._given_identity.get(key)
                    os_keys = self._os_keys.get(key, ())
            if key is None:
                self._wake.clear()
                if not self._wake.wait(IDLE_SECONDS):
                    return          # nothing left to do; restarted on demand
                continue
            mask, resolved, why = self._resolve(key, pid, given, os_keys)
            with self._lock:
                self._inflight.discard(key)
                # ⚠️ The app arrived from ANOTHER OS while this lookup ran (a
                # local `photos` and a forwarded Mac's). `overlay_for` had no
                # answer to drop then, so caching this one would serve the old
                # OS's mark for the new OS for good: resolve it again instead.
                stale = self._os_keys.get(key, ()) != os_keys
                if stale:
                    if key not in self._queue:
                        self._queue.append(key)
                else:
                    self._masks[key] = (mask, resolved)
                    if why is not None:
                        self._why[key] = why
            if stale:
                continue
            if mask is not None and self._on_ready is not None:
                try:
                    self._on_ready(resolved)
                except Exception:
                    # ⚠️ Not for the queue (_ensure_thread restarts a dead thread): an escaping
                    # exception reaches `threading.excepthook`, which writes crash_log.txt and
                    # would put a spurious crash in every later report.
                    self.log.debug("app-icon ready callback failed", exc_info=True)

    def _resolve(self, app_name: str, pid=None, given=None, os_keys=()):
        """(mask, resolved_name, why_it_missed) -- `why` is None when one drew.

        Runs on the fetch thread, the only place allowed to do I/O.

        ⚠️ **ONE `app_identity()` call**, handed whole to `program_overlay`, so mark
        and logged name describe the same app (and Windows parses the process once).

        The ORDER is in `program_overlay`; this decides only what to log.
        """
        if given is not None:
            # Already resolved, on the machine that is actually running the app.
            identity = given
        else:
            try:
                identity = os_app_icon.app_identity(pid, app_name)
            except Exception:
                # Never raises by contract, but a backend is three platforms of
                # file parsing and a miss here must cost the catalog route, not
                # the whole lookup.
                self.log.debug("app identity failed for '%s'", app_name,
                               exc_info=True)
                identity = os_app_icon.app_identity(None, "")
        try:
            mask, resolved = app_icons.program_overlay(
                app_name, identity, self._cache_dir, os_keys=os_keys)
        except Exception:
            self.log.debug("program mark failed for '%s'", app_name, exc_info=True)
            return None, None, "resolving it raised"
        if mask is not None:
            self.log.info("Program icon for '%s': %s", app_name, self._describe(resolved))
            return mask, resolved, None
        return None, resolved, self._why_missed(app_name, identity, resolved)

    def _describe(self, resolved: str) -> str:
        """`Inkscape (si:inkscape)` — the brand name beside the catalog name.

        An `os:` mark names a file and has no brand title to look up, and mdi
        SVGs carry no `<title>` at all, so a bare `title or name` would print the
        name twice.
        """
        if not resolved or resolved.startswith(("os:", "res:")):
            return resolved or "?"
        try:
            path = app_icons.icon_path(resolved, self._cache_dir)
            title = app_icons.title_of(path)
        except Exception:
            return resolved
        return f"{title} ({resolved})" if title and title.lower() != resolved.lower() else resolved

    def _why_missed(self, app_name: str, identity, resolved) -> str:
        """Why nothing drew, decided HERE because this is the only place that knows.

        ⚠️ With auto-fetch OFF a miss is a refusal to ask: do not claim "no catalog
        carries si:notepad".
        """
        if not resolved:
            return "no catalog name could be derived from it"
        if getattr(identity, "icon", None):
            return "its own icon does not survive a 1-bit keycap"
        if not app_icons.auto_fetch_enabled():
            return ("not cached, and auto-fetch is off -- enable "
                    "'shortcut_icon_auto_fetch' to look it up")
        names = app_icons.candidates(app_name, getattr(identity, "names", ()))
        return "no catalog carries " + ", ".join(names)
