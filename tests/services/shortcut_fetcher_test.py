"""The harvest queue: never block the caller, never re-walk a proven-empty app.

The properties worth pinning are the ones whose failure only shows up under a
real workload — a lookup that blocks the window tick, a duplicate harvest per
poll, a negative result that is not cached — so every test drives the real
queue with the slow half stubbed out.
"""

import threading
import time
import types
import unittest
from unittest.mock import patch

from polyhost.services import shortcut_fetcher
from polyhost.services.shortcut_fetcher import ShortcutIconFetcher

MASKS = {"@sc:save:32lower_left": {(1, 0x16): "MASK"}}


def _sc():
    from polyhost.services.shortcut_source.model import Shortcut
    return Shortcut(label="Save", role="", accel="", mods=1, keysym="",
                    hid=0x16, displayable=True)


def _plan():
    from polyhost.services.shortcut_overlays import Plan, Slot
    return Plan([Slot(modifier=1, keycode=0x16, concept="save", icon="save",
                      label="Save", confidence=1.0)], {})


def settled(fetcher, app, timeout=2.0, **kw):
    """Poll `overlays_for` until the thread has answered, or give up.

    ⚠️ RE-READS after seeing the cache filled, rather than returning the `out`
    from the top of the loop. Those are two different instants: the worker
    routinely finishes in between, and the stale `out` is then `{}` while the
    real answer sits in the cache -- which reads as "the fetcher returned
    nothing" and fails the test for a reason that is entirely the helper's.
    Measured at ~1 run in 5, and recorded as an unexplained flake for a while
    before the two reads were noticed.
    """
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        out = fetcher.overlays_for(app, **kw)
        if out:
            return out
        with fetcher._lock:
            done = any(k.startswith(app + "\x00") for k in fetcher._overlays)
        if done:
            return fetcher.overlays_for(app, **kw)
        time.sleep(0.01)
    return None


class QueueTest(unittest.TestCase):

    def setUp(self):
        self.ready = []
        self.fetcher = ShortcutIconFetcher(on_ready=self.ready.append)
        self.addCleanup(self.fetcher.stop)

    def test_the_FIRST_lookup_never_blocks_and_returns_nothing(self):
        """⚠️ The whole reason this class exists: the caller is the window tick,
        and the work behind it is a tree walk over another process plus a
        possible download."""
        with patch.object(self.fetcher, "_resolve", side_effect=lambda *a: MASKS):
            started = time.monotonic()
            self.assertEqual(self.fetcher.overlays_for("mousepad"), {})
            self.assertLess(time.monotonic() - started, 0.2)
            self.assertEqual(settled(self.fetcher, "mousepad"), MASKS)

    def test_the_answer_reaches_on_ready(self):
        """Without it the icons appear only the SECOND time you focus an app."""
        with patch.object(self.fetcher, "_resolve", side_effect=lambda *a: MASKS):
            settled(self.fetcher, "mousepad")
        self.assertEqual(self.ready, ["mousepad"])

    def test_an_app_is_harvested_ONCE_not_once_per_poll(self):
        """⚠️ A name is neither queued nor cached while it is in flight, so
        without the `_inflight` set the tick re-queues it every time — a
        duplicate tree walk and a duplicate re-send. Measured on the app-icon
        fetcher, where the first cut fired the callback twice."""
        calls = []

        def slow(app, height, placement):
            calls.append(app)
            time.sleep(0.05)
            return MASKS

        with patch.object(self.fetcher, "_resolve", side_effect=slow):
            for _ in range(20):
                self.fetcher.overlays_for("mousepad")
            settled(self.fetcher, "mousepad")
        self.assertEqual(calls, ["mousepad"])

    def test_an_EMPTY_result_is_cached(self):
        """Most apps yield nothing — a modern toolkit exposes no accelerator at
        all — so a re-walk per window switch would be the normal case."""
        calls = []
        with patch.object(self.fetcher, "_resolve",
                          side_effect=lambda a, h, p: calls.append(a) or {}):
            self.fetcher.overlays_for("gedit")
            settled(self.fetcher, "gedit")
            for _ in range(5):
                self.assertEqual(self.fetcher.overlays_for("gedit"), {})
            time.sleep(0.05)
        self.assertEqual(calls, ["gedit"])

    def test_an_empty_result_does_NOT_fire_on_ready(self):
        """A re-send that can only draw the same nothing is pure cost."""
        with patch.object(self.fetcher, "_resolve", side_effect=lambda *a: {}):
            self.fetcher.overlays_for("gedit")
            settled(self.fetcher, "gedit")
            time.sleep(0.05)
        self.assertEqual(self.ready, [])

    def test_a_RENDER_SETTING_change_re_harvests(self):
        """⚠️ The cached masks were drawn at the old size, and `source_name()`
        alone would not be consulted again — so height and corner are part of
        this cache's key as well as the keyboard's."""
        seen = []
        with patch.object(self.fetcher, "_resolve",
                          side_effect=lambda a, h, p: seen.append((h, p)) or MASKS):
            with patch.object(shortcut_fetcher.icon_catalog, "icon_height",
                              return_value=32):
                self.fetcher.overlays_for("mousepad")
                settled(self.fetcher, "mousepad")
            with patch.object(shortcut_fetcher.icon_catalog, "icon_height",
                              return_value=16):
                self.fetcher.overlays_for("mousepad")
                time.sleep(0.2)
        self.assertEqual([h for h, _ in seen], [32, 16])

    def test_the_switch_OFF_asks_nothing(self):
        """Off means another process's accessibility tree is never read."""
        with patch.object(shortcut_fetcher, "enabled", return_value=False):
            with patch.object(self.fetcher, "_resolve") as resolve:
                self.assertEqual(self.fetcher.overlays_for("mousepad"), {})
                time.sleep(0.05)
                resolve.assert_not_called()

    def test_a_raising_on_ready_never_reaches_the_EXCEPTHOOK(self):
        """⚠️ This is the property, and it is NOT "the queue keeps working" —
        `_ensure_thread` restarts a dead thread on the next lookup, so a suite
        that only re-queries passes with the `except` deleted. Measured: that
        mutation escaped until this test watched the hook instead.

        What the `except` is really for: an escape reaches
        `threading.excepthook`, and this app installs one that writes
        crash_log.txt — so a failing observer would put a spurious crash in
        every later problem report.
        """
        seen = []
        previous = threading.excepthook
        threading.excepthook = seen.append
        self.addCleanup(lambda: setattr(threading, "excepthook", previous))
        boom = ShortcutIconFetcher(on_ready=lambda app: 1 / 0)
        self.addCleanup(boom.stop)
        with patch.object(boom, "_resolve", side_effect=lambda *a: MASKS):
            self.assertEqual(settled(boom, "mousepad"), MASKS)
            self.assertEqual(settled(boom, "gedit"), MASKS)
        time.sleep(0.05)
        self.assertEqual([type(e.exc_value).__name__ for e in seen], [])

    def test_stop_is_idempotent_and_blocks_a_restart(self):
        """⚠️ One-way flag under the lock the start path takes, or a window
        switch landing concurrently restarts the thread after shutdown."""
        self.fetcher.overlays_for("mousepad")
        self.fetcher.stop()
        self.fetcher.stop()
        self.fetcher.overlays_for("kate")
        self.assertIsNone(self.fetcher._thread)

    def test_forget_makes_the_next_focus_re_harvest(self):
        calls = []
        with patch.object(self.fetcher, "_resolve",
                          side_effect=lambda a, h, p: calls.append(a) or {}):
            self.fetcher.overlays_for("gedit")
            settled(self.fetcher, "gedit")
            self.fetcher.forget()
            self.fetcher.overlays_for("gedit")
            time.sleep(0.2)
        self.assertEqual(calls, ["gedit", "gedit"])


class RelayedHarvestTest(unittest.TestCase):
    """A forwarded app's shortcuts are harvested on the OTHER machine.

    Only the harvest moves. Which concept a label means, which catalog subset to
    fetch and what height and corner to raster at are all knowable only here,
    so everything after the harvest runs unchanged.
    """

    def setUp(self):
        self.fetcher = ShortcutIconFetcher()
        self.addCleanup(self.fetcher.stop)

    def test_a_RELAYED_harvest_never_touches_the_local_backend(self):
        """⚠️ The whole point. The local backend would walk THIS machine's tree,
        never find the app, and report "exposes no accelerators" — which is
        indistinguishable from an app that genuinely has none. Measured from a
        real log: a Windows daemon reported 0 icons for a gnome-terminal whose
        own machine exposes 16."""
        relayed = [_sc()]
        with patch.object(shortcut_fetcher.shortcut_source, "harvest") as harvest, \
             patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason") as why, \
             patch.object(shortcut_fetcher.shortcut_overlays, "plan_report",
                          return_value=_plan()), \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          return_value={"save": 1}), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          return_value="f.ttf"), \
             patch.object(shortcut_fetcher.shortcut_overlays, "render",
                          return_value=MASKS):
            self.assertEqual(settled(self.fetcher, "gnome-terminal",
                                     harvested=relayed), MASKS)
            harvest.assert_not_called()
            # ⚠️ And the availability probe is not consulted either: a keyboard
            # machine with NO backend at all (macOS, or a venv that cannot see
            # PyGObject) must still draw a forwarded app's icons. Gating on it
            # would make the relay useless on exactly the setups that need it.
            why.assert_not_called()

    def test_the_RELAYED_shortcuts_are_what_gets_PLANNED(self):
        relayed = [_sc(), _sc()]
        with patch.object(shortcut_fetcher.shortcut_overlays, "plan_report",
                          return_value=_plan()) as plan, \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          return_value={"save": 1}), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          return_value="f.ttf"), \
             patch.object(shortcut_fetcher.shortcut_overlays, "render",
                          return_value=MASKS):
            settled(self.fetcher, "gnome-terminal", harvested=relayed)
        self.assertEqual(plan.call_args.args[0], tuple(relayed))

    def test_an_EMPTY_relayed_harvest_says_WHOSE_answer_it_is(self):
        # A user reading "the app exposes no accelerators" on a forwarded app
        # goes and checks the wrong machine.
        said = []
        self.fetcher._say = lambda app, reason: said.append(reason)
        self.fetcher._harvested["gedit"] = ()
        self.assertEqual(self.fetcher._resolve("gedit", 32, "lower_left"), {})
        self.assertEqual(len(said), 1)
        self.assertIn("forwarder", said[0])

    def test_the_relayed_answer_SURVIVES_forget(self):
        # `forget()` invalidates masks drawn at the old size; it does not
        # invalidate the other machine's answer about its own application, and
        # nothing would ever ask for it again.
        self.fetcher.overlays_for("gnome-terminal", harvested=[_sc()])
        self.fetcher.forget()
        self.assertIn("gnome-terminal", self.fetcher._harvested)


class BackendReasonTest(unittest.TestCase):
    """The log has to say WHICH of the three causes, not a flat platform claim."""

    def test_the_REASON_reaches_the_log_verbatim(self):
        # ⚠️ It used to say "no accessibility backend on this platform" whatever
        # the cause -- true on macOS, and misleading for the commonest case,
        # which is an interpreter that cannot see the system PyGObject. A user
        # reading that line installs a package they already have.
        f = ShortcutIconFetcher()
        said = []
        f._say = lambda app, reason: said.append((app, reason))
        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                               return_value="this virtualenv cannot see the "
                                            "system PyGObject"):
            self.assertEqual(f._resolve("gimp", 32, "lower_left"), {})
        self.assertEqual(len(said), 1)
        self.assertIn("virtualenv", said[0][1])

    def test_a_USABLE_backend_gets_past_the_gate(self):
        f = ShortcutIconFetcher()
        said = []
        f._say = lambda app, reason: said.append(reason)
        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                               return_value=None), \
             patch.object(shortcut_fetcher.shortcut_source, "harvest", return_value=[]):
            self.assertEqual(f._resolve("gimp", 32, "lower_left"), {})
        # It reached the NEXT refusal, which is a different sentence entirely.
        self.assertEqual(said, ["the app exposes no accelerators"])


class EmptyHarvestReasonTest(unittest.TestCase):
    """What the backend said about an empty harvest, and what is cached.

    ⚠️ *"The app exposes no accelerators"* is true of exactly ONE of the six
    ways the macOS backend returns [], and reads as settled fact for the other
    five. Four macOS apps reported it on a machine where Chrome harvested 65 in
    the same session (field, 2026-09-21).
    """

    def resolve(self, harvested=(), reason=None):
        f = ShortcutIconFetcher()
        self.addCleanup(f.stop)
        said = []
        f._say = lambda app, why: said.append(why)

        def harvest(app, reason=None, pid=None, cancel=None, hwnd=None):
            if reason is not None and self._reason:
                reason.update(self._reason)
            return list(harvested)

        self._reason = reason or {}
        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                          return_value=None), \
             patch.object(shortcut_fetcher.shortcut_source, "harvest", harvest):
            got = f._resolve("gimp", 32, "lower_left")
        return got, said

    def test_the_BACKENDS_sentence_wins_over_the_generic_one(self):
        got, said = self.resolve(reason={"why": "focus moved to 'Xcode' before "
                                                "the harvest ran", "retry": True})
        self.assertEqual(said, ["focus moved to 'Xcode' before the harvest ran"])
        self.assertIsNone(got)

    def test_a_BACKEND_WITHOUT_a_sentence_keeps_the_generic_one(self):
        """AT-SPI and UIA fill nothing, so their behaviour must not change."""
        got, said = self.resolve()
        self.assertEqual(said, ["the app exposes no accelerators"])
        self.assertEqual(got, {})

    def test_a_DID_NOT_LOOK_answer_is_NOT_CACHEABLE(self):
        """⚠️ None, not {}. `_resolve`'s empty dict IS cached by `_loop`, so a
        harvest that never looked would pin "this app has no shortcuts" for the
        life of the process — the same trap `overlays_for` warns about for the
        relay, one layer down."""
        got, _ = self.resolve(reason={"why": "the AX API failed", "retry": True})
        self.assertIsNone(got)

    def test_a_REAL_empty_menu_IS_cacheable(self):
        """The one correct empty answer. Caching it is the point — without the
        negative cache every window switch re-walks a tree already proven
        empty."""
        got, _ = self.resolve(reason={"why": "not one key equivalent in them",
                                      "retry": False})
        self.assertEqual(got, {})


class PidPassThroughTest(unittest.TestCase):
    """⚠️ The pid must reach the backend, or macOS harvests the wrong app.

    Without it the macOS backend falls back to `NSWorkspace.frontmostApplication`,
    which is frozen on this fetcher's worker thread — measured in the field as
    every app but one reporting a focus race that had not happened.
    """

    def resolve(self, pid=None):
        f = ShortcutIconFetcher()
        self.addCleanup(f.stop)
        f._say = lambda *a: None
        seen = {}

        def harvest(app, reason=None, pid=None, cancel=None, hwnd=None):
            seen["pid"] = pid
            return []

        if pid is not None:
            f.overlays_for("gimp", pid=pid)
        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                          return_value=None), \
             patch.object(shortcut_fetcher.shortcut_source, "harvest", harvest):
            f._resolve("gimp", 32, "lower_left")
        return seen

    def test_the_pid_reaches_the_backend(self):
        self.assertEqual(self.resolve(pid=4242)["pid"], 4242)

    def test_NO_pid_is_still_None_not_an_error(self):
        """A forwarded window and the headless paths have no pid; the backend
        falls back to frontmost, which is correct off the worker thread."""
        self.assertIsNone(self.resolve()["pid"])

    def test_the_pid_is_NOT_part_of_the_cache_key(self):
        """⚠️ The same app restarted under a new pid exposes the same
        shortcuts, so keying on it would re-harvest every app on every restart
        and never hit the cache."""
        f = ShortcutIconFetcher()
        self.addCleanup(f.stop)
        # ⚠️ No worker, or it drains the queue between the two calls and the
        # comparison reads whatever the thread left behind.
        f._ensure_thread = lambda: None
        f.overlays_for("gimp", pid=1)
        first = list(f._queue)
        self.assertEqual(len(first), 1, first)
        f.overlays_for("gimp", pid=999)
        self.assertEqual(list(f._queue), first)
        self.assertEqual(f._pids["gimp"], 999)   # the newest pid still wins


class LoopCacheTest(unittest.TestCase):
    """⚠️ `_loop` decides what is remembered, and the two answers look alike."""

    def _one_pass(self, f, answer):
        """Run `_loop` for exactly one queued item.

        ⚠️ Setting `_stop` BEFORE the call runs zero passes, not one -- the
        `while` tests it first -- so the flag is set from inside `_resolve`,
        after the body has done its work.
        """
        def resolve(*_a, **_k):
            f._stop.set()
            return answer

        f._resolve = resolve
        f._loop()

    def run_once(self, answer):
        f = ShortcutIconFetcher()
        self.addCleanup(f.stop)
        key = "gimp\x0032\x00lower_left"
        with f._lock:
            f._queue.append(key)
        self._one_pass(f, answer)
        return f._overlays, key

    def test_an_EMPTY_result_IS_remembered(self):
        overlays, key = self.run_once({})
        self.assertIn(key, overlays)

    def test_a_DID_NOT_LOOK_result_is_NOT_remembered(self):
        """So the next focus re-harvests instead of reading back a non-answer."""
        overlays, key = self.run_once(None)
        self.assertNotIn(key, overlays)

    def test_a_DID_NOT_LOOK_result_still_clears_INFLIGHT(self):
        """Or the app is wedged: `overlays_for` refuses to re-queue a key it
        believes is already being worked on, so it would never ask again."""
        f = ShortcutIconFetcher()
        self.addCleanup(f.stop)
        key = "gimp\x0032\x00lower_left"
        with f._lock:
            f._queue.append(key)
        self._one_pass(f, None)
        self.assertEqual(f._inflight, set())

    def test_a_DID_NOT_LOOK_result_does_not_fire_the_READY_callback(self):
        ready = []
        f = ShortcutIconFetcher(on_ready=ready.append)
        self.addCleanup(f.stop)
        with f._lock:
            f._queue.append("gimp\x0032\x00lower_left")
        self._one_pass(f, None)
        self.assertEqual(ready, [])


class ResolveTest(unittest.TestCase):
    """`_resolve` is the slow half; every failure in it must cost {} and a line."""

    def setUp(self):
        self.fetcher = ShortcutIconFetcher()
        self.addCleanup(self.fetcher.stop)

    def test_no_backend_is_reported_as_such(self):
        with patch.object(shortcut_fetcher.shortcut_source, "pick", return_value=None):
            self.assertEqual(self.fetcher._resolve("mousepad", 32, "lower_left"), {})

    def test_a_render_that_raises_costs_nothing(self):
        with patch.object(shortcut_fetcher.shortcut_source, "pick", return_value=object()), \
             patch.object(shortcut_fetcher.shortcut_source, "harvest",
                          return_value=[object()]), \
             patch.object(shortcut_fetcher.shortcut_overlays, "plan",
                          return_value=["slot"]), \
             patch.object(shortcut_fetcher.shortcut_overlays, "icon_names",
                          return_value=["save"]), \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          return_value={"save": 1}), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          return_value="f.ttf"), \
             patch.object(shortcut_fetcher.shortcut_overlays, "render",
                          side_effect=OSError("boom")):
            self.assertEqual(self.fetcher._resolve("mousepad", 32, "lower_left"), {})

    def test_an_unreachable_subset_costs_nothing(self):
        with patch.object(shortcut_fetcher.shortcut_source, "pick", return_value=object()), \
             patch.object(shortcut_fetcher.shortcut_source, "harvest",
                          return_value=[object()]), \
             patch.object(shortcut_fetcher.shortcut_overlays, "plan",
                          return_value=["slot"]), \
             patch.object(shortcut_fetcher.shortcut_overlays, "icon_names",
                          return_value=["save"]), \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          return_value={"save": 1}), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          return_value=None), \
             patch.object(shortcut_fetcher.shortcut_overlays, "render") as render:
            self.assertEqual(self.fetcher._resolve("mousepad", 32, "lower_left"), {})
            # ⚠️ Asserting the RETURN alone is not enough: the real renderer
            # swallows a None font path and answers {} of its own accord, so the
            # guard could be deleted and this would still pass. What must hold is
            # that nothing is asked to draw from a font that does not exist.
            render.assert_not_called()


class TheIconFontsFollowTheAutoFetchSetting(unittest.TestCase):
    """`shortcut_icon_auto_fetch` covers the icon fonts as well as the app
    logos. Before this, the fonts were fetched with `allow_network` left at its
    default True, so the switch stopped only the logo downloads."""

    def setUp(self):
        self.fetcher = shortcut_fetcher.ShortcutIconFetcher(cache_dir="/tmp")

    def _run(self, icon, auto_fetch, subset):
        from polyhost.services.shortcut_overlays import Plan, Slot
        plan = Plan([Slot(modifier=1, keycode=0x16, concept="save", icon=icon,
                          label="Save", confidence=1.0)], {})
        subsets, tables = [], []

        def fetch_subset(names, *a, **kw):
            subsets.append((tuple(names), kw.get("face"), kw.get("allow_network")))
            return subset(tuple(names), kw.get("face"))

        def load_codepoints(*a, **kw):
            tables.append(kw.get("allow_network"))
            return {"save": 1}

        with patch.object(shortcut_fetcher, "_auto_fetch_enabled",
                          return_value=auto_fetch), \
             patch.object(shortcut_fetcher.shortcut_overlays, "plan_report",
                          return_value=plan), \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          side_effect=load_codepoints), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          side_effect=fetch_subset), \
             patch.object(shortcut_fetcher.shortcut_overlays, "render",
                          return_value=MASKS) as render:
            self.fetcher._harvested["app"] = (_sc(),)
            out = self.fetcher._resolve("app", 32, "lower_left")
        return out, subsets, tables, render

    def test_setting_ON_allows_the_network(self):
        out, subsets, tables, _ = self._run("save", True, lambda n, f: "f.ttf")
        self.assertEqual(out, MASKS)
        self.assertTrue(subsets)
        self.assertTrue(all(allow is True for _, _, allow in subsets))
        self.assertTrue(tables and all(allow is True for allow in tables))

    def test_setting_OFF_fetches_nothing_new(self):
        out, subsets, tables, _ = self._run("save", False, lambda n, f: "f.ttf")
        self.assertEqual(out, MASKS)          # cached fonts keep drawing
        self.assertTrue(all(allow is False for _, _, allow in subsets))
        self.assertTrue(tables and all(allow is False for allow in tables))

    def test_OFFLINE_a_name_outside_the_lexicon_falls_back_to_the_cached_lexicon(self):
        """⚠️ Without the fall-back the whole Material face is dropped for an
        app that derived one unusual name, Save and Copy included."""
        from polyhost.services import shortcut_overlays as so
        lexicon = tuple(sorted(so.lexicon_names_by_face()["material"]))
        derived = "zz_not_in_the_lexicon"
        self.assertNotIn(derived, lexicon)
        out, subsets, _, render = self._run(
            "material:" + derived, False,
            lambda names, face: "lexicon.ttf" if names == lexicon else None)
        self.assertEqual(out, MASKS)
        self.assertEqual(subsets[-1], (lexicon, "material", False))
        self.assertEqual(render.call_args.args[1], "lexicon.ttf")

    def test_ONLINE_there_is_no_fall_back_request(self):
        from polyhost.services import shortcut_overlays as so
        lexicon = tuple(sorted(so.lexicon_names_by_face()["material"]))
        _, subsets, _, render = self._run(
            "material:zz_not_in_the_lexicon", True, lambda names, face: None)
        self.assertNotIn((lexicon, "material", False), subsets)
        render.assert_not_called()


class TheSubsetRequestIsStableAcrossApps(unittest.TestCase):
    """⚠️ `icon_catalog.subset_path` keys its cache on the SET of names asked
    for, so asking for only the names one app needs is a new cache file and a
    fresh HTTPS round-trip on first sight of every application, for the life of
    the machine. `_resolve` therefore asks for the whole lexicon as well."""

    def setUp(self):
        self.fetcher = shortcut_fetcher.ShortcutIconFetcher(cache_dir="/tmp")

    def _asked(self, icon):
        from polyhost.services.shortcut_overlays import Plan, Slot
        plan = Plan([Slot(modifier=1, keycode=0x16, concept="save", icon=icon,
                          label="Save", confidence=1.0)], {})
        seen = []
        with patch.object(shortcut_fetcher.shortcut_overlays, "plan_report",
                          return_value=plan), \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          return_value={"save": 1}), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          side_effect=lambda names, *a, **kw:
                              (seen.append((kw.get("face"), tuple(names))), "f.ttf")[1]), \
             patch.object(shortcut_fetcher.shortcut_overlays, "render",
                          return_value=MASKS):
            self.fetcher._harvested["app"] = (_sc(),)
            self.fetcher._resolve("app", 32, "lower_left")
        return dict(seen)

    def test_two_apps_with_DIFFERENT_lexicon_icons_ask_for_the_same_names(self):
        from polyhost.services import shortcut_overlays as so
        material = so.lexicon_names_by_face()["material"]
        one = self._asked("material:" + material[0])
        two = self._asked("material:" + material[-1])
        self.assertEqual(one["material"], two["material"])
        self.assertEqual(set(one["material"]), set(material))

    def test_a_name_OUTSIDE_the_lexicon_is_still_requested(self):
        """The floor must not swallow a derived name, or its icon never draws."""
        asked = self._asked("material:rocket_launch")
        self.assertIn("rocket_launch", asked["material"])

class UnreachableFontReasonTest(unittest.TestCase):
    """⚠️ "the <face> icons are neither cached nor reachable" is FOUR causes.

    A refused download, an unwritable cache, a proxy page served with a 200 and
    a stylesheet carrying no font url all produced that one sentence, and they
    need four different remedies. Nothing below INFO said anything at all.
    Measured on macOS 2026-09-21: 65 shortcuts harvested, 20 matched a concept,
    and NOTHING was drawn because both faces failed — with the log unable to
    narrow it.
    """

    def _said(self, font=None, table=None, reason=None):
        f = ShortcutIconFetcher()
        self.addCleanup(f.stop)
        said = []
        f._say = lambda app, why: said.append(why)

        def fake_fetch(names, cache_dir, face=None, reasons=None, **kw):
            if reason is not None and reasons is not None:
                reasons[face] = reason
            return font

        report = types.SimpleNamespace(slots=["slot"])
        f._report = lambda *a, **k: None
        with patch.object(shortcut_fetcher.shortcut_source, "pick",
                          return_value=object()), \
             patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                          return_value=None), \
             patch.object(shortcut_fetcher.shortcut_source, "harvest",
                          return_value=[object()]), \
             patch.object(shortcut_fetcher.shortcut_overlays, "plan_report",
                          return_value=report), \
             patch.object(shortcut_fetcher.shortcut_overlays, "icon_names_by_face",
                          return_value={"material": ["save"]}), \
             patch.object(shortcut_fetcher.icon_catalog, "fetch_subset",
                          side_effect=fake_fetch), \
             patch.object(shortcut_fetcher.icon_catalog, "load_codepoints",
                          return_value=table):
            f._resolve("gimp", 32, "lower_left")
        return said

    def test_the_REASON_reaches_the_line(self):
        said = [w for w in self._said(reason="download failed: proxy refused")
                if "neither cached" in w]
        self.assertTrue(said, "no unreachable-font line at all")
        self.assertIn("proxy refused", said[0])

    def test_it_names_WHICH_HALF_is_missing(self):
        """The font and the codepoint table are separate fetches from separate
        URLs, so "neither cached nor reachable" was ambiguous even before the
        reason: either one alone produces it."""
        said = [w for w in self._said(font=None, table={"save": 1})
                if "neither cached" in w]
        self.assertTrue(said)
        self.assertIn("the font is missing", said[0])

    def test_a_missing_TABLE_is_named_as_the_TABLE(self):
        said = [w for w in self._said(font="/tmp/f.ttf", table={})
                if "neither cached" in w]
        self.assertTrue(said)
        self.assertIn("the codepoint table is missing", said[0])

    def test_NO_reason_still_produces_a_usable_line(self):
        """`reasons` is best effort — an empty one must not append "()"."""
        said = [w for w in self._said(reason=None) if "neither cached" in w]
        self.assertTrue(said)
        self.assertNotIn("()", said[0])



class ThreadReleaseTest(unittest.TestCase):
    """⚠️ The harvest thread must release the backend's per-thread state on its
    way out. On Windows that is a COM apartment plus an IUIAutomation object,
    and leaving them for the next thread crashed the daemon (2026-09-23)."""

    def setUp(self):
        self.released = []
        p = patch.object(shortcut_fetcher.shortcut_source, "release_thread",
                         side_effect=lambda: self.released.append(
                             threading.current_thread().name))
        p.start()
        self.addCleanup(p.stop)
        idle = patch.object(shortcut_fetcher, "IDLE_SECONDS", 0.05)
        idle.start()
        self.addCleanup(idle.stop)
        self.fetcher = ShortcutIconFetcher()
        self.addCleanup(self.fetcher.stop)

    def _wait_for_exit(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            thread = self.fetcher._thread
            if thread is None or not thread.is_alive():
                return
            time.sleep(0.01)
        self.fail("fetcher thread did not exit")

    def test_an_idle_exit_releases_ON_the_harvest_thread(self):
        with patch.object(self.fetcher, "_resolve", side_effect=lambda *a: MASKS):
            self.assertEqual(settled(self.fetcher, "gedit"), MASKS)
            self._wait_for_exit()
        self.assertEqual(self.released, ["poly-shortcut-icons"])

    def test_a_harvest_that_raises_still_releases(self):
        def boom(*_a):
            raise RuntimeError("backend blew up")
        with patch.object(self.fetcher, "_resolve", side_effect=boom), \
             patch.object(threading, "excepthook", lambda _args: None):
            self.fetcher.overlays_for("gedit")
            self._wait_for_exit()
        self.assertEqual(self.released, ["poly-shortcut-icons"])


WELCOME = {"@sc:a": {(1, 0x16): "MASK"}}
DOCUMENT = {"@sc:a": {(1, 0x16): "MASK"}, "@sc:b": {(1, 0x06): "MASK"}}


class TitleReharvestTest(unittest.TestCase):
    """A title change re-harvests, so Kate's menus are re-read once a document
    opens (its welcome page has no Save/Undo/Copy). The cost guards are the
    point of most of these: Kate retitles an unsaved document on every
    keystroke, and a clock or a progress counter can retitle every second.

    The clock is `shortcut_fetcher._now`, moved by hand; `_resolve` answers
    from `self.answers` in order, repeating the last one.
    """

    def setUp(self):
        self.now = 1000.0
        clock = patch.object(shortcut_fetcher, "_now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.calls = []
        self.answers = [WELCOME]
        self.gate = None
        self.fetcher = ShortcutIconFetcher()
        self.addCleanup(self.fetcher.stop)
        resolve = patch.object(self.fetcher, "_resolve", side_effect=self._resolve)
        resolve.start()
        self.addCleanup(resolve.stop)

    def _resolve(self, app, height, placement):
        self.calls.append(self.fetcher._titles.get(app))
        if self.gate is not None and len(self.calls) == 2:
            self.gate.wait(2)
        return self.answers[min(len(self.calls), len(self.answers)) - 1]

    def ask(self, title):
        return self.fetcher.overlays_for("kate", title=title)

    def idle(self):
        end = time.monotonic() + 2
        while time.monotonic() < end:
            with self.fetcher._lock:
                if not self.fetcher._queue and not self.fetcher._inflight:
                    return
            time.sleep(0.005)
        self.fail("the fetcher never went idle")

    def first(self, title="Welcome - Kate"):
        self.ask(title)
        self.idle()
        self.assertEqual(self.ask(title), WELCOME)

    def test_the_SAME_title_never_re_harvests(self):
        self.first()
        for _ in range(5):
            self.now += 60
            self.ask("Welcome - Kate")
        self.idle()
        self.assertEqual(len(self.calls), 1)

    def test_a_NEW_title_re_harvests_and_the_old_answer_is_served_meanwhile(self):
        self.answers = [WELCOME, DOCUMENT]
        self.first()
        self.now += 10
        self.assertEqual(self.ask("Untitled - Kate"), WELCOME)
        self.idle()
        self.assertEqual(self.ask("Untitled - Kate"), DOCUMENT)
        self.assertEqual(self.calls, ["Welcome - Kate", "Untitled - Kate"])

    def test_inside_the_FLOOR_a_change_is_deferred_not_dropped(self):
        self.first()
        self.now += 1
        self.ask("Untitled - Kate")
        self.idle()
        self.assertEqual(len(self.calls), 1)
        self.now += shortcut_fetcher.REHARVEST_MIN_GAP
        self.ask("Untitled - Kate")
        self.idle()
        self.assertEqual(len(self.calls), 2)

    def test_an_UNCHANGED_result_backs_off_and_doubles(self):
        self.first()
        self.now += 10
        self.ask("t1")                     # re-harvest 1, unchanged -> 5 s
        self.idle()
        self.now += 4
        self.ask("t2")                     # inside 5 s
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.now += 2
        self.ask("t2")                     # re-harvest 2, unchanged -> 10 s
        self.idle()
        self.assertEqual(len(self.calls), 3)
        self.now += 8
        self.ask("t3")
        self.idle()
        self.assertEqual(len(self.calls), 3)
        self.now += 3
        self.ask("t3")
        self.idle()
        self.assertEqual(len(self.calls), 4)

    def test_the_backoff_CAPS(self):
        self.first()
        for i in range(12):
            self.now += 1000
            self.ask(f"clock {i}")
            self.idle()
        key = next(iter(self.fetcher._backoff))
        self.assertEqual(self.fetcher._backoff[key][0],
                         shortcut_fetcher.REHARVEST_BACKOFF_MAX)

    def test_a_CHANGED_result_resets_the_backoff_but_not_the_floor(self):
        self.answers = [WELCOME, WELCOME, DOCUMENT]
        self.first()
        self.now += 10
        self.ask("t1")                     # unchanged -> backoff 5 s
        self.idle()
        self.now += 6
        self.ask("t2")                     # DOCUMENT: changed -> reset
        self.idle()
        self.now += 1
        self.ask("t3")                     # reset, but inside the 3 s floor
        self.idle()
        self.assertEqual(len(self.calls), 3)
        self.now += 2.5
        self.ask("t3")
        self.idle()
        self.assertEqual(len(self.calls), 4)

    def test_a_typing_BURST_while_in_flight_queues_ONE_follow_up(self):
        """Kate retitles per keystroke: nine titles in 0.6 s (2026-10-09)."""
        self.answers = [WELCOME, DOCUMENT, WELCOME]
        self.gate = threading.Event()
        self.first()
        self.now += 10
        self.ask("Untitled (s) * - Kate")  # re-harvest starts and blocks
        end = time.monotonic() + 2
        while len(self.calls) < 2 and time.monotonic() < end:
            time.sleep(0.005)
        for word in ("sd", "sdf", "sdfs", "sdfsd", "sdfsdf"):
            self.ask(f"Untitled ({word}) * - Kate")
        with self.fetcher._lock:
            self.assertEqual(self.fetcher._queue, [])
        self.gate.set()
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.now += shortcut_fetcher.REHARVEST_MIN_GAP
        self.ask("Untitled (sdfsdf) * - Kate")
        self.idle()
        self.assertEqual(self.calls[-1], "Untitled (sdfsdf) * - Kate")
        self.assertEqual(len(self.calls), 3)

    def test_NO_title_never_re_harvests(self):
        """A forwarded window has no local title; its harvest is relayed."""
        self.first()
        self.now += 60
        self.fetcher.overlays_for("kate")
        self.idle()
        self.assertEqual(len(self.calls), 1)

    def test_forget_drops_the_title_state_too(self):
        self.first()
        self.fetcher.forget()
        self.assertEqual((self.fetcher._harvest_title, self.fetcher._drew,
                          self.fetcher._backoff, self.fetcher._harvested_at,
                          self.fetcher._restarted),
                         ({}, {}, {}, {}, set()))

    def ask_as(self, pid, title):
        return self.fetcher.overlays_for("kate", pid=pid, title=title)

    def test_a_NEW_pid_re_harvests_past_the_backoff_and_the_title(self):
        """A second Kate inherited the first one's 20 s backoff and showed its
        97 shortcuts on the welcome page for 12 s (Plasma, 2026-10-09)."""
        self.answers = [DOCUMENT, DOCUMENT, DOCUMENT, WELCOME]
        self.ask_as(100, "Welcome - Kate")
        self.idle()
        for t in ("t1", "t2"):             # two unchanged: backoff 10 s
            self.now += 20
            self.ask_as(100, t)
            self.idle()
        self.assertEqual(len(self.calls), 3)
        self.now += 1                      # inside the floor AND the backoff,
        self.assertEqual(self.ask_as(200, "t2"), DOCUMENT)   # same title
        self.idle()
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.ask_as(200, "t2"), WELCOME)

    def test_the_new_pid_answer_is_a_FIRST_answer(self):
        self.answers = [DOCUMENT, DOCUMENT, WELCOME]
        self.ask_as(100, "a")
        self.idle()
        self.now += 20
        self.ask_as(100, "b")              # unchanged: backoff 5 s
        self.idle()
        self.ask_as(200, "b")
        self.idle()
        self.assertEqual(self.fetcher._backoff, {})
        self.assertEqual(self.fetcher._restarted, set())

    def test_a_title_that_appears_AFTER_a_titleless_harvest_re_harvests(self):
        self.answers = [WELCOME, DOCUMENT]
        self.fetcher.overlays_for("kate")
        self.idle()
        self.now += 10
        self.assertEqual(self.ask("Untitled - Kate"), WELCOME)
        self.idle()
        self.assertEqual(self.ask("Untitled - Kate"), DOCUMENT)

    def test_a_DID_NOT_LOOK_result_keeps_the_title_pending(self):
        self.answers = [WELCOME, None, DOCUMENT]
        self.first()
        self.now += 10
        self.ask("Untitled - Kate")        # None: backoff 5 s, title pending
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.now += 4
        self.ask("Untitled - Kate")        # inside the backoff
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.now += 2
        self.assertEqual(self.ask("Untitled - Kate"), WELCOME)
        self.idle()
        self.assertEqual(self.ask("Untitled - Kate"), DOCUMENT)

    def test_a_DID_NOT_LOOK_result_keeps_the_restart_pending(self):
        self.answers = [DOCUMENT, None, WELCOME]
        self.ask_as(100, "a")
        self.idle()
        self.ask_as(200, "a")              # None: backoff 5 s, still owed
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.ask_as(200, "a")
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.now += 5
        self.ask_as(200, "a")
        self.idle()
        self.assertEqual(self.ask_as(200, "a"), WELCOME)

    def test_a_restart_DURING_a_harvest_is_still_owed_one(self):
        """The walk that was in flight read the OLD process."""
        self.answers = [DOCUMENT, WELCOME]
        self.gate = threading.Event()
        self.calls.append("pre")           # make the FIRST harvest the gated one
        self.ask_as(100, "a")
        end = time.monotonic() + 2
        while len(self.calls) < 2 and time.monotonic() < end:
            time.sleep(0.005)
        self.ask_as(200, "a")              # uncached and in flight: nothing marked
        self.gate.set()
        self.idle()
        self.ask_as(200, "a")
        self.idle()
        self.assertEqual(len(self.calls), 3)

    def test_the_SAME_pid_is_not_a_restart(self):
        self.ask_as(100, "a")
        self.idle()
        for _ in range(3):
            self.now += 60
            self.ask_as(100, "a")
        self.idle()
        self.assertEqual(len(self.calls), 1)

    # -- the per-title cache (2026-10-15: 31 walks of Chrome in 38 min) ------

    def test_a_REVISITED_title_is_served_without_a_harvest(self):
        """A browser retitles per tab; switching back to a tab is free."""
        self.answers = [WELCOME, DOCUMENT]
        self.first("tab A")
        self.now += 10
        self.ask("tab B")
        self.idle()
        self.assertEqual(self.ask("tab B"), DOCUMENT)
        for _ in range(3):
            self.now += 10
            self.assertEqual(self.ask("tab A"), WELCOME)
            self.assertEqual(self.ask("tab B"), DOCUMENT)
        self.idle()
        self.assertEqual(self.calls, ["tab A", "tab B"])

    def test_a_title_cached_LONGER_than_30_min_is_read_again(self):
        self.answers = [WELCOME, DOCUMENT, DOCUMENT]
        self.first("tab A")
        self.now += 10
        self.ask("tab B")
        self.idle()
        self.now += shortcut_fetcher.TITLE_CACHE_SECONDS
        self.assertEqual(self.ask("tab A"), DOCUMENT)   # stale: not served
        self.idle()
        self.assertEqual(self.calls, ["tab A", "tab B", "tab A"])

    def test_the_FOCUSED_title_is_read_again_after_30_min(self):
        self.answers = [WELCOME, DOCUMENT]
        self.first()
        self.now += shortcut_fetcher.TITLE_CACHE_SECONDS - 1
        self.ask("Welcome - Kate")
        self.idle()
        self.assertEqual(len(self.calls), 1)
        self.now += 1
        self.assertEqual(self.ask("Welcome - Kate"), WELCOME)  # served meanwhile
        self.idle()
        self.assertEqual(self.ask("Welcome - Kate"), DOCUMENT)
        self.assertEqual(len(self.calls), 2)

    def test_expired_titles_are_EVICTED(self):
        self.first("tab A")
        self.now += shortcut_fetcher.TITLE_CACHE_SECONDS
        self.ask("tab B")
        self.idle()
        key = next(iter(self.fetcher._by_title))
        self.assertEqual(set(self.fetcher._by_title[key]), {"tab B"})

    def test_a_NEW_pid_drops_the_per_title_answers(self):
        self.answers = [WELCOME, DOCUMENT, DOCUMENT]
        self.ask_as(100, "tab A")
        self.idle()
        self.now += 10
        self.ask_as(100, "tab B")
        self.idle()
        self.now += 10
        self.ask_as(200, "tab A")          # restart: tab A is NOT served cached
        self.idle()
        self.assertEqual(self.calls, ["tab A", "tab B", "tab A"])

    def test_the_log_names_a_title_by_HASH_never_by_text(self):
        """Titles name documents; the bundle masks only lines it knows."""
        self.answers = [WELCOME, DOCUMENT]
        self.first("Secret plan.docx - Word")
        self.now += 10
        with self.assertLogs("PolyHost", "INFO") as logs:
            self.ask("Budget.xlsx - Excel")
            self.idle()
            self.now += 10
            self.ask("Secret plan.docx - Word")
        text = "\n".join(logs.output)
        self.assertNotIn("Secret", text)
        self.assertNotIn("Budget", text)
        self.assertIn(shortcut_fetcher.title_tag("Budget.xlsx - Excel"), text)
        self.assertIn("reading it again (new title #", text)
        self.assertIn("served from the cache", text)

    def test_an_expired_answer_SAYS_it_was_dropped(self):
        self.first("tab A")
        self.now += 10
        self.ask("tab B")
        self.idle()
        self.now += shortcut_fetcher.TITLE_CACHE_SECONDS
        with self.assertLogs("PolyHost", "INFO") as logs:
            self.ask("tab A")
        self.assertTrue(any("min old, dropped" in x for x in logs.output),
                        logs.output)

    def test_a_title_that_CHANGED_during_the_read_is_not_cached(self):
        """Chrome's tabs share one window: a tab switch mid-read gives tab B's
        answer, which must not be filed under tab A (Greptile, #393)."""
        self.answers = [WELCOME, DOCUMENT]
        self.gate = threading.Event()
        self.calls.append("pre")           # gate the FIRST real harvest
        self.ask("tab A")
        end = time.monotonic() + 2
        while len(self.calls) < 2 and time.monotonic() < end:
            time.sleep(0.005)
        self.ask("tab B")                  # the tab switches mid-read
        self.gate.set()
        self.idle()
        key = next(iter(self.fetcher._overlays))
        self.assertNotIn("tab A", self.fetcher._by_title.get(key, {}))
        self.assertEqual(self.ask("tab B"), DOCUMENT, "still served meanwhile")
        # Back on tab A, the uncached answer (tab B's, read under A) must not
        # stand for A: it is read again once the floor passes (Revix, #393).
        self.now += shortcut_fetcher.REHARVEST_MIN_GAP
        self.ask("tab A")
        self.idle()
        self.assertEqual(self.calls[-1], "tab A")
        self.assertEqual(len(self.calls), 3)

    def test_an_OLD_process_answer_does_not_refill_the_cache(self):
        self.answers = [DOCUMENT, WELCOME]
        self.gate = threading.Event()
        self.calls.append("pre")
        self.ask_as(100, "tab A")
        end = time.monotonic() + 2
        while len(self.calls) < 2 and time.monotonic() < end:
            time.sleep(0.005)
        self.ask_as(200, "tab A")          # restarted mid-read
        self.gate.set()
        self.idle()
        key = next(iter(self.fetcher._overlays))
        self.assertNotIn("tab A", self.fetcher._by_title.get(key, {}))

    def test_a_FAILING_first_read_backs_off_instead_of_repeating(self):
        """It used to re-queue on every tick (250 ms) (Greptile, #393)."""
        self.answers = [None, WELCOME]
        self.ask("tab A")
        self.idle()
        for _ in range(5):                 # ticks inside the backoff
            self.ask("tab A")
            self.idle()
        self.assertEqual(len(self.calls), 1)
        self.now += shortcut_fetcher.REHARVEST_BACKOFF_FIRST
        self.ask("tab A")
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.ask("tab A"), WELCOME)

    def test_a_RESTART_drops_a_failed_first_reads_backoff(self):
        self.answers = [None, WELCOME]
        self.ask_as(100, "tab A")
        self.idle()
        self.assertEqual(self.ask_as(200, "tab A"), {})   # new process, at once
        self.idle()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.ask_as(200, "tab A"), WELCOME)

    def test_the_title_hash_is_KEYED(self):
        """An unkeyed hash lets a bundle reader confirm a guessed title."""
        import hashlib
        title = "Secret plan.docx - Word"
        plain = hashlib.sha1(title.encode()).hexdigest()[:6]
        tag = shortcut_fetcher.title_tag(title)
        self.assertNotIn(plain, tag)
        self.assertEqual(tag, shortcut_fetcher.title_tag(title), "stable in a run")
        with patch.object(shortcut_fetcher, "_TITLE_KEY", b"another key"):
            self.assertNotEqual(shortcut_fetcher.title_tag(title), tag)

    def test_forget_drops_the_per_title_answers(self):
        self.first()
        self.fetcher.forget()
        self.assertEqual(self.fetcher._by_title, {})


class CancelTest(unittest.TestCase):
    """A harvest is cancelled once focus has left its app."""

    def test_cancel_turns_true_when_ANOTHER_app_is_focused(self):
        fetcher = ShortcutIconFetcher()
        self.addCleanup(fetcher.stop)
        seen = {}

        def harvest(app, reason=None, pid=None, cancel=None, hwnd=None):
            seen["before"] = cancel()
            fetcher._focused = "slack"
            seen["after"] = cancel()
            return []

        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                          return_value=None), \
                patch.object(shortcut_fetcher.shortcut_source, "harvest", harvest):
            fetcher.overlays_for("chrome")
            end = time.monotonic() + 2
            while "after" not in seen and time.monotonic() < end:
                time.sleep(0.01)
        self.assertEqual(seen, {"before": False, "after": True})

    def test_the_WINDOW_HANDLE_reaches_the_harvest(self):
        fetcher = ShortcutIconFetcher()
        self.addCleanup(fetcher.stop)
        seen = {}

        def harvest(app, reason=None, pid=None, cancel=None, hwnd=None):
            seen.update(pid=pid, hwnd=hwnd)
            return []

        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                          return_value=None), \
                patch.object(shortcut_fetcher.shortcut_source, "harvest", harvest):
            fetcher.overlays_for("zoom", pid=7, hwnd=198342)
            end = time.monotonic() + 2
            while not seen and time.monotonic() < end:
                time.sleep(0.01)
        self.assertEqual(seen, {"pid": 7, "hwnd": 198342})

    def test_note_focus_CANCELS_a_read_of_the_app_left(self):
        """Focus can move to a window `overlays_for` is never called for
        (template-covered, unnamed): the core reports it every tick."""
        fetcher = ShortcutIconFetcher()
        self.addCleanup(fetcher.stop)
        seen = []

        def harvest(app, reason=None, pid=None, cancel=None, hwnd=None):
            seen.append(cancel())
            fetcher.note_focus("explorer")
            seen.append(cancel())
            fetcher.note_focus(None)
            seen.append(cancel())
            return []

        with patch.object(shortcut_fetcher.shortcut_source, "unavailable_reason",
                          return_value=None), \
                patch.object(shortcut_fetcher.shortcut_source, "harvest", harvest):
            fetcher.overlays_for("chrome")
            end = time.monotonic() + 2
            while len(seen) < 3 and time.monotonic() < end:
                time.sleep(0.01)
        self.assertEqual(seen, [False, True, True])

    def test_a_call_WITHOUT_a_handle_drops_the_old_one(self):
        fetcher = ShortcutIconFetcher()
        self.addCleanup(fetcher.stop)
        with patch.object(fetcher, "_resolve", side_effect=lambda *a: {}):
            fetcher.overlays_for("zoom", hwnd=1)
            fetcher.overlays_for("zoom")
        self.assertNotIn("zoom", fetcher._hwnds)

    def test_stop_ends_the_HELPER_when_one_was_started(self):
        from polyhost.services.shortcut_source import out_of_process
        fetcher = ShortcutIconFetcher()
        with patch.object(out_of_process, "stop") as stop:
            fetcher.stop()
        stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
