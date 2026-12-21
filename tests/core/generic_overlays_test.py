"""The generic overlay set: the app's mark on ESC plus an icon per shortcut key.

Used where no template covers the focused app; the template always takes
priority. Both halves go in ONE send, because a second `send_overlays_mru`
resets the mapping the first one committed.
"""
import logging
import threading
import unittest
from unittest.mock import MagicMock

import numpy as np

from polyhost.core.poly_core import PolyCore
from polyhost.settings import DEFAULT_SETTINGS
from polyhost.handler.common import OverlayCommand
from tests.core.spec_keyboard import spec_keyboard


def _mask():
    m = np.zeros((38, 38), dtype=bool)
    m[8:30, 8:30] = True
    return m


# ⚠️ One key is pinned against its shipped default: `note_settings_changed(None)`
# runs every branch, and the real `unicode_send_composition_mode` would start the
# unicode watcher, which this file does not fixture.
_FIXTURE_SETTINGS = {"unicode_send_composition_mode": False}


def make_core(*, app=("gimp", None), mask=None, slug="si:gimp", shortcuts=None,
              settings=None):
    core = PolyCore.__new__(PolyCore)
    core.log = logging.getLogger("test.polycore.mark")
    core.connected = True
    core.safe_mode = False
    core._observers = []
    core._observers_lock = threading.Lock()
    core.worker = MagicMock()
    core.device_mgr = MagicMock()
    core.keeb = spec_keyboard()
    core.overlay_handler = MagicMock()
    core.overlay_handler.is_remote_mapping_entry.return_value = False
    core.overlay_handler.focused_app.return_value = app
    # No hand-made overlay set covers this window unless a test says so; a bare
    # MagicMock would answer TRUTHY and silently stand the generic half down.
    core.overlay_handler.covered_by_template.return_value = False
    core.overlay_handler.template_is_hosted.return_value = False
    core.poly_settings = MagicMock()
    # ⚠️ The shipped defaults, not a blanket False: False for every key turned off
    # each feature whose default is True, and the tests failed for the wrong reason.
    overrides = dict(_FIXTURE_SETTINGS, **(settings or {}))
    core.poly_settings.get.side_effect = (
        lambda k: overrides[k] if k in overrides else DEFAULT_SETTINGS.get(k, False))
    # `note_settings_changed(None)` -- what the in-process dialog sends -- runs
    # the brightness branch first, so the fixture has to mirror that too.
    core.sunlight = MagicMock()
    from polyhost.input.unicode_input import get_host_os
    core._last_pushed_os = get_host_os().value

    core._generic_on_device = None
    core._told_no_remote_shortcuts = set()
    core._told_mark_dropped = set()
    # ⚠️ spec'd: a bare MagicMock accepted `_app_icons.forget()`, a method the
    # fetcher does not have, which raised AttributeError in the real app (Greptile, #240).
    from polyhost.services.app_icon_fetcher import AppIconFetcher
    from polyhost.services.shortcut_fetcher import ShortcutIconFetcher
    core._app_icons = MagicMock(spec=AppIconFetcher)
    core._app_icons.overlay_for.return_value = (mask, slug)
    core._shortcut_icons = MagicMock(spec=ShortcutIconFetcher)
    core._shortcut_icons.overlays_for.return_value = shortcuts or {}
    # One device, whose settings the converter is built against.
    entry = MagicMock()
    from polyhost.device.device_settings import DeviceSettings
    entry.device.device_settings = DeviceSettings()
    core.device_mgr.all_entries = [entry]
    return core


def _tick(core, data=None, cmd=OverlayCommand.NONE):
    core.overlay_handler.handle_active_window.return_value = (data, cmd)
    core.tick_window_tracking()


class TemplateWinsTest(unittest.TestCase):

    def test_a_TEMPLATE_match_sends_no_generic_mark(self):
        core = make_core(mask=_mask())
        _tick(core, data="gimp_template.mods.png", cmd=OverlayCommand.OFF_ON)
        core._app_icons.overlay_for.assert_not_called()

    def test_a_template_send_FORGETS_what_is_on_the_device(self):
        # ⚠️ The template re-programs the whole pool; without this clear, the second
        # switch template-app -> generic-app would skip the generic send.
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)                                        # generic mark sent
        self.assertEqual(core._generic_on_device[0], "si:gimp")
        _tick(core, data="x.mods.png", cmd=OverlayCommand.OFF_ON)
        self.assertIsNone(core._generic_on_device)


OFF = {"generic_overlays_fill_gaps": False}


class TemplatePriorityTest(unittest.TestCase):
    """A hand-made set takes priority, and keeps it after tick 1.

    ⚠️ Scoped to `generic_overlays_fill_gaps: False` (a shipped setting): a
    templated app shows only what its author drew. The ON setting is
    `TemplateGapFillTest`.
    """

    def test_the_generic_set_does_NOT_overwrite_a_live_template(self):
        # ⚠️ The regression: after the change tick `handle_active_window` answers
        # (None, NONE), the old `else` branch sent the generic set, and
        # `send_overlays_mru` blanked the template about a second after it appeared.
        core = make_core(mask=_mask(), shortcuts=_sc(), settings=OFF)
        core.overlay_handler.covered_by_template.return_value = True
        _tick(core, data="gimp_template.mods.png", cmd=OverlayCommand.OFF_ON)
        self.assertEqual(core.worker.submit.call_count, 1)      # the template
        for _ in range(5):
            _tick(core)                                         # same window
        self.assertEqual(core.worker.submit.call_count, 1)      # and nothing else

    def test_it_is_asked_the_HANDLER_not_the_returned_data(self):
        # The data is the tell that a template was JUST SENT; the handler is the
        # only thing that knows one is STILL ACTIVE.
        core = make_core(mask=_mask(), shortcuts=_sc(), settings=OFF)
        core.overlay_handler.covered_by_template.return_value = True
        _tick(core)                       # no data, no command, template active
        core.worker.submit.assert_not_called()

    def test_leaving_a_templated_app_hands_the_board_BACK_to_the_generic_set(self):
        core = make_core(mask=_mask(), shortcuts=_sc(), settings=OFF)
        core.overlay_handler.covered_by_template.return_value = True
        _tick(core)
        core.worker.submit.assert_not_called()
        core.overlay_handler.covered_by_template.return_value = False
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_a_covered_window_costs_NO_fetch_at_all(self):
        # Not merely "sends nothing": a template-covered app must not walk
        # another process's accessibility tree either.
        core = make_core(mask=_mask(), shortcuts=_sc(), settings=OFF)
        core.overlay_handler.covered_by_template.return_value = True
        _tick(core)
        core._app_icons.overlay_for.assert_not_called()
        core._shortcut_icons.overlays_for.assert_not_called()


class GenericMarkTest(unittest.TestCase):

    def test_no_template_and_a_mask_QUEUES_the_mark(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        self.assertEqual(core.worker.submit.call_args.args[0], "overlay")
        self.assertEqual(core.worker.submit.call_args.kwargs["coalesce_key"],
                         "overlay")
        self.assertEqual(core._generic_on_device[0], "si:gimp")

    def test_it_emits_THINKING_like_any_other_overlay_send(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        events = []
        core.subscribe(lambda n, p: events.append((n, p)))
        _tick(core)
        self.assertIn(("overlay_activity", {"state": "thinking"}), events)

    def test_the_SAME_app_is_not_resent_every_tick(self):
        # The tick runs continuously; only a change may cost a transfer.
        core = make_core(mask=_mask(), shortcuts=_sc())
        for _ in range(5):
            _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_a_DIFFERENT_app_is_sent(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core._app_icons.overlay_for.return_value = (_mask(), "si:inkscape")
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 2)
        self.assertEqual(core._generic_on_device[0], "si:inkscape")

    def test_a_mark_with_NO_shortcuts_is_NOT_drawn(self):
        """⚠️ The mark is confirmation, not recognition.

        Alone on the board it reads as "this app has icons", which is false; blank
        says nothing.
        """
        core = make_core(mask=_mask(), shortcuts={})
        _tick(core)
        core.worker.submit.assert_not_called()
        self.assertIsNone(core._generic_on_device)

    def test_the_POLYKYBD_mark_on_our_own_window_IS_drawn_alone(self):
        """The one exemption: our logo on our window promises nothing about
        another program, and on macOS our windows expose no shortcuts."""
        from polyhost.services.app_icons import POLYKYBD_SLUG
        core = make_core(app=("polyhost", None), mask=_mask(),
                         slug=POLYKYBD_SLUG, shortcuts={})
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)
        self.assertEqual(core._generic_on_device[0], POLYKYBD_SLUG)

    def test_the_mark_IS_drawn_once_a_single_shortcut_resolves(self):
        """The control. Without it the test above passes for a mark that is
        never drawn at all."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)
        self.assertEqual(core._generic_on_device[0], "si:gimp")

    def test_shortcuts_with_NO_mark_still_send(self):
        """⚠️ One-directional: icons without a mark are fine, a mark without icons
        is not. An app the catalogs do not carry still gets its icons."""
        core = make_core(mask=None, slug=None, shortcuts=_sc())
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_NO_mask_yet_sends_nothing_and_claims_nothing(self):
        # First sighting: the fetch was queued, nothing is drawable yet. The
        # tick after it resolves is what sends — no callback races the focus.
        core = make_core(mask=None)
        _tick(core)
        core.worker.submit.assert_not_called()
        self.assertIsNone(core._generic_on_device)

    def test_an_app_we_cannot_NAME_is_skipped(self):
        core = make_core(app=(None, None), mask=_mask())
        _tick(core)
        core._app_icons.overlay_for.assert_not_called()


def _sc(concept="save", modifier=1, keycode=0x16):
    """One rendered shortcut icon, in the shape `shortcut_overlays.render` makes."""
    return {f"@sc:{concept}:32lower_left": {(modifier, keycode): _mask()}}


class ShortcutIconTest(unittest.TestCase):
    """The second generic source: an icon on every key the app named."""

    def test_shortcut_icons_ride_the_SAME_send_as_the_mark(self):
        # ⚠️ `send_overlays_mru` resets the firmware's display->pool mapping, so a
        # second call replaces the first: mark and icons must go in one send.
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)
        core.worker.submit.call_args.args[1](threading.Event())
        entry = core.device_mgr.all_entries[0]
        self.assertEqual(entry.device.send_overlays_mru.call_count, 1)
        names = entry.device.send_overlays_mru.call_args.args[0]
        self.assertEqual(names, ["@prog:si:gimp", "@sc:save:32lower_left"])

    def test_the_MARK_goes_first_so_it_keeps_ESC(self):
        # `send_overlays_mru` gives an earlier synthetic source the key, so the order
        # decides who owns Escape.
        core = make_core(mask=_mask(),
                         shortcuts=_sc(concept="close", keycode=0x29))   # KC_ESCAPE
        _tick(core)
        core.worker.submit.call_args.args[1](threading.Event())
        names = core.device_mgr.all_entries[0].device.send_overlays_mru.call_args.args[0]
        self.assertEqual(names[0], "@prog:si:gimp")

    def test_shortcuts_ALONE_still_send_when_the_app_has_no_mark(self):
        # The two halves are independent: an app whose own icon does not survive
        # 1-bit can still have a readable accessibility tree.
        core = make_core(mask=None, slug=None, shortcuts=_sc())
        _tick(core)
        core.worker.submit.call_args.args[1](threading.Event())
        names = core.device_mgr.all_entries[0].device.send_overlays_mru.call_args.args[0]
        self.assertEqual(names, ["@sc:save:32lower_left"])

    def test_NEITHER_half_sends_nothing_and_claims_nothing(self):
        core = make_core(mask=None, slug=None, shortcuts={})
        _tick(core)
        core.worker.submit.assert_not_called()
        self.assertIsNone(core._generic_on_device)

    def test_the_same_app_is_not_resent_every_tick(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        for _ in range(5):
            _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_the_signature_carries_the_KEYS_not_just_the_concepts(self):
        # ⚠️ Two apps resolve the same concepts to different chords; a name-only
        # signature would treat the second app as already on the device.
        core = make_core(mask=_mask(), shortcuts=_sc(keycode=0x16))
        _tick(core)
        core._shortcut_icons.overlays_for.return_value = _sc(keycode=0x17)
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 2)

    def test_a_shortcut_appearing_LATER_is_sent_without_the_app_changing(self):
        """The harvest runs off the tick, so the first sighting resolves nothing;
        the pass after the tree walk must send, or icons appear only on the second
        focus. ⚠️ The first tick sends nothing, not the mark alone
        (`_generic_signature`)."""
        core = make_core(mask=_mask(), shortcuts={})
        _tick(core)
        core.worker.submit.assert_not_called()
        core._shortcut_icons.overlays_for.return_value = _sc()
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_every_key_of_one_concept_rides_ONE_source(self):
        # The pixels do not depend on the key, so a concept is one pool slot however
        # many chords it is on; hence a different tuple from the signature.
        core = make_core(mask=None, slug=None, shortcuts={
            "@sc:save:32lower_left": {(1, 0x16): _mask(), (3, 0x16): _mask()}})
        _tick(core)
        core.worker.submit.call_args.args[1](threading.Event())
        call = core.device_mgr.all_entries[0].device.send_overlays_mru.call_args
        self.assertEqual(call.args[0], ["@sc:save:32lower_left"])
        self.assertEqual(len(call.kwargs["synthetic"]["@sc:save:32lower_left"]), 2)

    def test_a_template_match_asks_the_shortcut_fetcher_NOTHING(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core, data="gimp_template.mods.png", cmd=OverlayCommand.OFF_ON)
        core._shortcut_icons.overlays_for.assert_not_called()


class ShutdownTest(unittest.TestCase):

    def test_BOTH_fetcher_threads_are_told_to_stand_down(self):
        # ⚠️ Both are daemon threads; an unstopped fetcher can resolve an app into a
        # stopped worker after shutdown.
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core._tick_stop = threading.Event()
        core._tick_thread = None
        core._wincompose_lock = threading.Lock()
        try:
            core.shutdown()
        except Exception:
            pass                   # the rest of shutdown() is not under test
        core._app_icons.stop.assert_called_once()
        core._shortcut_icons.stop.assert_called_once()


class SettingsChangeTest(unittest.TestCase):
    """A settings change has to reach BOTH caches and the device signature."""

    def _core(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        return core

    def test_turning_the_feature_off_re_harvests(self):
        core = self._core()
        core.note_settings_changed({"shortcut_icons_enabled"})
        core._shortcut_icons.forget.assert_called_once()
        # ⚠️ `forget_misses`: the old `forget` passed against an unspec'd MagicMock.
        core._app_icons.forget_misses.assert_called_once()

    def test_a_SIZE_change_forgets_what_is_on_the_device(self):
        # ⚠️ A height change alters the pixels while the source names may be
        # identical, so the caches alone would leave the new masks undrawn.
        core = self._core()
        self.assertIsNotNone(core._generic_on_device)
        core.note_settings_changed({"shortcut_icon_height"})
        self.assertIsNone(core._generic_on_device)

    def test_the_FILL_SHORTCUTS_switch_takes_effect_at_once(self):
        # The client-mode dialog sends one key at a time (`settings_set`).
        core = self._core()
        core.note_settings_changed({"generic_overlays_fill_shortcuts"})
        self.assertIsNone(core._generic_on_device)

    def test_an_UNRELATED_setting_costs_no_re_harvest(self):
        core = self._core()
        core.note_settings_changed({"ui_theme"})
        core._shortcut_icons.forget.assert_not_called()
        self.assertIsNotNone(core._generic_on_device)

    def test_a_dialog_that_names_NOTHING_re_harvests(self):
        # `keys=None` is all the in-process dialog knows.
        core = self._core()
        core.note_settings_changed(None)
        core._shortcut_icons.forget.assert_called_once()


class ForwardedShortcutsTest(unittest.TestCase):
    """A forwarded app runs on the other machine, so its tree is read there.

    ⚠️ The local accessibility backend walks the wrong tree and finds nothing;
    the forwarder relays the shortcuts as text. Pins the three relay states.
    """

    def _remote(self, relayed=None, **kw):
        core = make_core(**kw)
        core.overlay_handler.is_remote_mapping_entry.return_value = True
        core.overlay_handler.remote_handler.forwarded_shortcuts.return_value = relayed
        return core

    def test_nothing_relayed_YET_asks_the_local_backend_NOTHING(self):
        core = self._remote(relayed=None, mask=_mask())
        _tick(core)
        core._shortcut_icons.overlays_for.assert_not_called()

    def test_a_RELAYED_harvest_is_planned_and_rendered_here(self):
        # The division of labour: the other machine harvests, this one decides
        # what each label means and rasters it at this keyboard's height.
        relayed = ({"label": "Save"},)
        core = self._remote(relayed=relayed, mask=_mask())
        _tick(core)
        core._shortcut_icons.overlays_for.assert_called_once_with(
            "gimp", harvested=relayed)

    def test_an_EMPTY_relayed_harvest_is_still_an_ANSWER(self):
        # ⚠️ `()` means the forwarder looked and found nothing, and must reach the
        # fetcher; None means not yet. Skipping `()` makes the core ask every tick.
        core = self._remote(relayed=(), mask=_mask())
        _tick(core)
        core._shortcut_icons.overlays_for.assert_called_once_with(
            "gimp", harvested=())

    def test_NOTHING_goes_out_while_the_relay_is_in_flight(self):
        """⚠️ A forwarded app whose relay has not answered gets no mark: the mark
        confirms that icons follow, and a relay in flight cannot be told apart from
        a forwarder too old to send them."""
        core = self._remote(relayed=None, mask=_mask())
        _tick(core)
        core.worker.submit.assert_not_called()

    def test_the_mark_and_the_RELAYED_icons_arrive_TOGETHER(self):
        """The other half: once the relay answers, both go in one send."""
        core = self._remote(relayed=[[1, 22, "Save"]], mask=_mask())
        core._shortcut_icons.overlays_for.return_value = _sc()
        _tick(core)
        core.worker.submit.call_args.args[1](threading.Event())
        names = core.device_mgr.all_entries[0].device.send_overlays_mru.call_args.args[0]
        self.assertEqual(names[0], "@prog:si:gimp")
        self.assertGreater(len(names), 1, "the icons must ride the same send")

    def test_it_says_WHY_at_INFO_once_per_app(self):
        # Not a failure to debug: this feature decides on its own what to draw
        # on ~20 keycaps, so "it drew nothing" needs a readable reason.
        core = self._remote(relayed=None, mask=_mask())
        with self.assertLogs("test.polycore.mark", level="INFO") as caught:
            for _ in range(4):
                _tick(core)
        said = [m for m in caught.output if "runs on the FORWARDER" in m]
        self.assertEqual(len(said), 1, said)

    def test_a_LOCAL_window_is_still_harvested(self):
        core = make_core(mask=_mask())
        _tick(core)
        # ⚠️ No `harvested=` kwarg: a local app's tree IS readable here, and
        # passing one would route it down the relay path and never look.
        call = core._shortcut_icons.overlays_for.call_args
        self.assertEqual(call.args, ("gimp",))
        self.assertNotIn("harvested", call.kwargs)

    def test_a_LOCAL_window_passes_its_HANDLE_to_the_HARVEST(self):
        """The Windows harvest reads this window, not whatever has focus when
        the read runs (2026-10-15: Chrome's shortcuts filed under Zoom)."""
        core = make_core(mask=_mask())
        core.overlay_handler.focused_handle.return_value = 198342
        _tick(core)
        self.assertEqual(
            core._shortcut_icons.overlays_for.call_args.kwargs["hwnd"], 198342)

    def test_EVERY_tick_reports_focus_even_with_generic_overlays_OFF(self):
        """A shortcut read of an app focus left is cancelled by this, so it
        must not depend on the generic path running (#393)."""
        core = make_core(mask=_mask(), settings={"generic_overlays_enabled": False})
        _tick(core)
        core._shortcut_icons.note_focus.assert_called_once_with("gimp")
        core._shortcut_icons.overlays_for.assert_not_called()

    def test_a_LOCAL_window_passes_its_PID_to_the_HARVEST_too(self):
        """⚠️ The same pid as the OS-icon route; without it the macOS backend
        harvests the stale NSWorkspace frontmost app."""
        core = make_core(mask=_mask())
        core.overlay_handler.focused_pid.return_value = 4242
        _tick(core)
        self.assertEqual(
            core._shortcut_icons.overlays_for.call_args.kwargs["pid"], 4242)


class ForwardedTest(unittest.TestCase):

    def test_a_FORWARDED_identity_is_passed_to_the_fetcher(self):
        # ⚠️ The app runs on the other machine, so its identity was resolved there;
        # re-resolving here would read the wrong computer.
        from polyhost.services.os_app_icon import AppIdentity
        ident = AppIdentity(icon=b"PNG", icon_path="/x.png", names=("GIMP",))
        core = make_core(app=("gimp", ident), mask=_mask())
        _tick(core)
        self.assertIs(core._app_icons.overlay_for.call_args.kwargs["identity"],
                      ident)

    def test_a_LOCAL_window_passes_no_identity(self):
        core = make_core(app=("gimp", None), mask=_mask())
        _tick(core)
        self.assertIsNone(core._app_icons.overlay_for.call_args.kwargs["identity"])

    def test_a_DROPPED_mark_says_so_ONCE_at_INFO(self):
        """⚠️ No shortcuts means no send, including the mark, and this must be
        logged: otherwise a blank keycap reads as a failed icon."""
        core = make_core(app=("terminal", None), mask=_mask())
        core._shortcut_icons.overlays_for.return_value = {}
        with self.assertLogs(core.log, level="INFO") as captured:
            _tick(core)
            _tick(core)                       # the SECOND tick must stay quiet
        dropped = [l for l in captured.output if "Nothing drawn for 'terminal'" in l]
        self.assertEqual(len(dropped), 1, captured.output)
        self.assertIn("not sent on its own", dropped[0])

    def test_an_app_with_NO_mark_at_all_is_not_told(self):
        """The fetchers report their own misses. This line is only for the case
        where something WAS built and then discarded."""
        core = make_core(app=("terminal", None), mask=None)
        core._shortcut_icons.overlays_for.return_value = {}
        core._app_icons.overlay_for.return_value = (None, None)
        with self.assertLogs(core.log, level="INFO") as captured:
            core.log.info("marker")           # assertLogs needs at least one
            _tick(core)
        self.assertFalse([l for l in captured.output if "Nothing drawn" in l],
                         captured.output)

    def test_a_LOCAL_window_passes_its_PID(self):
        """⚠️ The production caller passed no pid for a local window.

        `app_identity` resolves no pid itself, so every local app logged
        `(OS names: <none>)` and the OS-icon route was dead on every platform.
        """
        core = make_core(app=("gimp", None), mask=_mask())
        core.overlay_handler.focused_pid.return_value = 4242
        _tick(core)
        self.assertEqual(core._app_icons.overlay_for.call_args.kwargs["pid"], 4242)


class FailurePathTest(unittest.TestCase):

    def test_a_CANCELLED_send_forgets_the_mark_so_it_can_be_retried(self):
        # ⚠️ The slug is recorded before the send, so a superseded job must put it
        # back, or the app is never marked.
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        job = core.worker.submit.call_args.args[1]
        cancel = threading.Event()
        cancel.set()
        job(cancel)
        self.assertIsNone(core._generic_on_device)

    def test_a_RAISING_send_forgets_the_mark_and_warns(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        events = []
        core.subscribe(lambda n, p: events.append(n))
        _tick(core)
        entry = core.device_mgr.all_entries[0]
        entry.device.send_overlays_mru.side_effect = RuntimeError("boom")
        core.worker.submit.call_args.args[1](threading.Event())
        self.assertIsNone(core._generic_on_device)
        self.assertIn("overlay_warning", events)

    def test_the_send_names_the_SYNTHETIC_source(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core.worker.submit.call_args.args[1](threading.Event())
        entry = core.device_mgr.all_entries[0]
        args, kwargs = entry.device.send_overlays_mru.call_args
        self.assertEqual(args[0][0], "@prog:si:gimp")      # the mark keeps ESC
        self.assertIn("@prog:si:gimp", kwargs["synthetic"])
        self.assertLessEqual(set(args[0]), set(kwargs["synthetic"]))




class TemplateGapFillTest(unittest.TestCase):
    """`generic_overlays_fill_gaps` ON: both go in ONE send.

    ⚠️ Precedence is in `send_overlays_mru` (a synthetic source skips keys a
    real one claimed). This class pins the core's half: the template files are
    found from the handler and go first.
    """

    def test_a_covered_window_IS_filled(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_the_TEMPLATE_files_go_FIRST_in_the_send(self):
        """⚠️ Positional: a real source claims its keys in list order, so a
        template last would lose ESC to the generic mark."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)
        entry = core.device_mgr.all_entries[0]
        sent = entry.device.send_overlays_mru.call_args
        if sent is None:                       # the send runs on the worker
            core.worker.submit.call_args.args[1](threading.Event())
            sent = entry.device.send_overlays_mru.call_args
        filenames, synthetic = sent.args[0], sent.kwargs["synthetic"]
        self.assertTrue(filenames[0].endswith("gimp_template.mods.png"))
        self.assertNotIn(filenames[0], synthetic)
        self.assertLessEqual(set(filenames[1:]), set(synthetic))

    def test_the_file_list_comes_from_the_HANDLER_not_the_returned_data(self):
        """⚠️ `handle_active_window` returns filenames only on the change tick and
        the fill runs ticks later; taken from `data`, the list would be empty and
        `prepare_for_mru_send` would blank every hand-made keycap."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)                            # NO data on this tick
        entry = core.device_mgr.all_entries[0]
        core.worker.submit.call_args.args[1](threading.Event())
        filenames = entry.device.send_overlays_mru.call_args.args[0]
        self.assertTrue(any("gimp_template" in f for f in filenames))

    def test_a_template_with_NOTHING_generic_to_add_is_not_re_sent(self):
        """⚠️ No mark and no shortcuts is not "send the template again" — it is
        already on the device from the change tick, and a send would pay a full
        mapping rebuild to change nothing."""
        core = make_core(mask=None, slug=None, shortcuts={})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)
        core.worker.submit.assert_not_called()

    def test_a_template_with_a_MARK_and_no_shortcuts_still_sends_the_mark(self):
        """⚠️ Field, CLion 2026-09-29: the JetBrains template leaves ESC to the
        program mark, the UIA harvest found no accelerators, and the
        mark-needs-shortcuts rule dropped the mark -- so ESC stayed blank. The
        template's own keycaps are the shortcuts that rule asks for."""
        core = make_core(mask=_mask(), shortcuts={})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "jetbrains_template.mods.png"
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)
        self.assertEqual(core._told_mark_dropped, set())
        entry = core.device_mgr.all_entries[0]
        core.worker.submit.call_args.args[1](threading.Event())
        filenames, synthetic = (entry.device.send_overlays_mru.call_args.args[0],
                                entry.device.send_overlays_mru.call_args.kwargs["synthetic"])
        self.assertTrue(filenames[0].endswith("jetbrains_template.mods.png"))
        self.assertEqual(len(synthetic), 1, "the mark, and nothing else")

    def _sent(self, core):
        entry = core.device_mgr.all_entries[0]
        core.worker.submit.call_args.args[1](threading.Event())
        call = entry.device.send_overlays_mru.call_args
        return call.args[0], call.kwargs["synthetic"]

    def test_with_fill_shortcuts_OFF_a_covered_app_gets_the_MARK_and_NO_read(self):
        """`generic_overlays_fill_shortcuts` off: the template draws the app's
        shortcuts, ESC still gets the app's logo, and nothing is read."""
        core = make_core(mask=_mask(), shortcuts=_sc(),
                         settings={"generic_overlays_fill_shortcuts": False})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "chrome_template.mods.png"
        _tick(core)
        core._shortcut_icons.overlays_for.assert_not_called()
        filenames, synthetic = self._sent(core)
        self.assertTrue(filenames[0].endswith("chrome_template.mods.png"))
        self.assertEqual(list(synthetic), ["@prog:si:gimp"], "the mark only")

    def test_by_DEFAULT_a_covered_app_is_read_and_drawn(self):
        """On by default again since 2026-10-16, after the hardware trial."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "chrome_template.mods.png"
        _tick(core)
        core._shortcut_icons.overlays_for.assert_called_once()
        _, synthetic = self._sent(core)
        self.assertGreater(len(synthetic), 1, "mark and shortcut icons")

    def _summary(self, core):
        with self.assertLogs(core.log, level="INFO") as caught:
            _tick(core)
        return [m for m in caught.output if "Generic overlays for" in m]

    def test_the_summary_SAYS_the_read_was_skipped(self):
        """The line must tell "not read" from "read and found nothing"."""
        core = make_core(mask=_mask(), shortcuts=_sc(),
                         settings={"generic_overlays_fill_shortcuts": False})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "chrome_template.mods.png"
        said = self._summary(core)
        self.assertEqual(len(said), 1, said)
        self.assertIn("shortcuts not read: generic_overlays_fill_shortcuts is off",
                      said[0])

    def test_the_summary_SAYS_filling_is_on(self):
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "chrome_template.mods.png"
        said = self._summary(core)
        self.assertEqual(len(said), 1, said)
        self.assertIn("template file(s), shortcut filling on)", said[0])

    def test_an_app_with_NO_template_is_still_read(self):
        """The switch is about template-covered apps only."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core._shortcut_icons.overlays_for.assert_called_once()

    def test_NO_template_a_mark_and_no_shortcuts_is_still_dropped(self):
        """The rule itself stands where no template covers the app."""
        self.assertIsNone(PolyCore._generic_signature("si:gimp", {}, ()))

    def test_the_signature_separates_two_apps_with_the_SAME_generic_half(self):
        """Same mark, same shortcuts, different template: the second must still
        send, or its template never reaches the device."""
        sig_a = PolyCore._generic_signature("si:gimp", _sc(), ("a.mods.png",))
        sig_b = PolyCore._generic_signature("si:gimp", _sc(), ("b.mods.png",))
        self.assertNotEqual(sig_a, sig_b)


class HostedTerminalFillTest(unittest.TestCase):
    """A program inside a terminal covers the keys with its template; the
    terminal's harvested shortcuts still work, so they go in the send as dimmed
    Underlays. Relayed shortcuts of a forwarded terminal get the same."""

    def _sent(self, core):
        entry = core.device_mgr.all_entries[0]
        core.worker.submit.call_args.args[1](threading.Event())
        sent = entry.device.send_overlays_mru.call_args
        return sent.args[0], sent.kwargs["synthetic"]

    def _covered(self, core, hosted):
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "claude_code_cli_template.mods.png"
        core.overlay_handler.template_is_hosted.return_value = hosted
        return core

    def test_a_program_in_a_terminal_dims_the_terminals_shortcuts(self):
        core = self._covered(make_core(app=("gnome-terminal-server", None),
                                       mask=_mask(), shortcuts=_sc()), hosted=True)
        _tick(core)
        filenames, synthetic = self._sent(core)
        shortcut_sources = [f for f in filenames if str(f).startswith("@sc:")]
        self.assertEqual(len(shortcut_sources), 1)
        self.assertTrue(all(getattr(f, "underlay", False) for f in shortcut_sources))
        # The synthetic converters are still found under the Underlay names.
        self.assertTrue(all(f in synthetic for f in shortcut_sources))
        # The template itself stays full strength.
        self.assertFalse(getattr(filenames[0], "underlay", False))

    def test_an_apps_own_template_keeps_its_fill_full_strength(self):
        core = self._covered(make_core(mask=_mask(), shortcuts=_sc()), hosted=False)
        _tick(core)
        filenames, _ = self._sent(core)
        self.assertFalse(any(getattr(f, "underlay", False) for f in filenames))

    def test_a_forwarded_terminal_dims_the_relayed_shortcuts(self):
        core = self._covered(make_core(app=("gnome-terminal-server", None),
                                       mask=_mask(), shortcuts=_sc()), hosted=True)
        core.overlay_handler.is_remote_mapping_entry.return_value = True
        core.overlay_handler.remote_handler.forwarded_shortcuts.return_value = (
            {"label": "New Tab"},)
        _tick(core)
        core._shortcut_icons.overlays_for.assert_called_once_with(
            "gnome-terminal-server", harvested=({"label": "New Tab"},))
        filenames, _ = self._sent(core)
        self.assertTrue(all(getattr(f, "underlay", False)
                            for f in filenames if str(f).startswith("@sc:")))

    def test_a_mock_answer_is_not_taken_as_hosted(self):
        """Only a real True dims: an object that is merely truthy does not."""
        core = self._covered(make_core(mask=_mask(), shortcuts=_sc()), hosted=MagicMock())
        _tick(core)
        filenames, _ = self._sent(core)
        self.assertFalse(any(getattr(f, "underlay", False) for f in filenames))

    def test_starting_a_program_re_sends_the_same_fill_dimmed(self):
        """Same template files, same shortcuts, only the hosted answer changed:
        the signature differs, so the dimmed set is sent."""
        core = self._covered(make_core(mask=_mask(), shortcuts=_sc()), hosted=False)
        _tick(core)
        first = core._generic_on_device
        core.overlay_handler.template_is_hosted.return_value = True
        _tick(core)
        self.assertNotEqual(core._generic_on_device, first)
        self.assertEqual(core.worker.submit.call_count, 2)


class GenericOverlayMasterSwitchTest(unittest.TestCase):

    def test_OFF_draws_nothing_on_an_app_with_no_template(self):
        core = make_core(mask=_mask(), shortcuts=_sc(),
                         settings={"generic_overlays_enabled": False})
        _tick(core)
        core.worker.submit.assert_not_called()
        core._app_icons.overlay_for.assert_not_called()
        core._shortcut_icons.overlays_for.assert_not_called()

    def test_OFF_also_stops_the_gap_fill(self):
        """⚠️ The master switch is outside the fill branch, so it takes priority
        whatever `fill_gaps` says."""
        core = make_core(mask=_mask(), shortcuts=_sc(),
                         settings={"generic_overlays_enabled": False,
                                   "generic_overlays_fill_gaps": True})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)
        core.worker.submit.assert_not_called()

    def test_OFF_does_not_stop_a_TEMPLATE_send(self):
        """It governs the generic path only — a hand-made overlay is not it."""
        core = make_core(settings={"generic_overlays_enabled": False})
        _tick(core, data="gimp_template.mods.png", cmd=OverlayCommand.OFF_ON)
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_BOTH_ship_ON(self):
        """The shipped defaults, asserted: the feature is invisible if either flips."""
        self.assertIs(DEFAULT_SETTINGS["generic_overlays_enabled"], True)
        self.assertIs(DEFAULT_SETTINGS["generic_overlays_fill_gaps"], True)
        self.assertIs(DEFAULT_SETTINGS["generic_overlays_fill_shortcuts"], True)

    def test_it_drops_the_NEGATIVE_cache_of_the_mark_fetcher(self):
        """⚠️ `forget_misses`: `forget` does not exist on `AppIconFetcher`, and the
        call raised before the lines after it."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.note_settings_changed({"shortcut_icon_auto_fetch"})
        core._app_icons.forget_misses.assert_called_once_with()
        core._shortcut_icons.forget.assert_called_once_with()

    def test_it_makes_the_BOARD_follow_not_just_the_caches(self):
        """⚠️ Turning a switch off sends nothing, so the mapped icons would stay
        until the next app switch; `force_resend` re-evaluates the window."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.note_settings_changed({"generic_overlays_enabled"})
        core.overlay_handler.force_resend.assert_called_once_with()

    def test_it_survives_having_NO_window_handler(self):
        """Headless with no display: `overlay_handler` is None and a settings
        change must not raise."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        core.overlay_handler = None
        core.note_settings_changed({"generic_overlays_enabled"})
        self.assertIsNone(core._generic_on_device)

    def test_TOGGLING_either_one_re_evaluates(self):
        """⚠️ Without this the tick reads `_generic_on_device` and reports the set
        as already there; `_forget_generic_overlays` clears it."""
        for key in ("generic_overlays_enabled", "generic_overlays_fill_gaps"):
            with self.subTest(key=key):
                core = make_core(mask=_mask(), shortcuts=_sc())
                core._generic_on_device = ("something", (), ())
                core.note_settings_changed({key})
                self.assertIsNone(core._generic_on_device)




class StaleGenericClearTest(unittest.TestCase):
    """Leaving an app whose generic set is on the device must clear the keycaps.

    A forwarded terminal's icons stayed up after switching to apps that relayed
    0 shortcuts; the two causes are pinned separately.
    """

    def test_a_generic_send_TELLS_THE_HANDLER_overlays_are_now_on(self):
        """⚠️ The desync that kept the icons up.

        `send_overlays_mru` ends with `enable_overlays()`, but the handler's
        `overlays_enabled` was not told, so `_is_redundant_overlay_cmd` swallowed the
        DISABLE that would clear them.
        """
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core.overlay_handler.note_overlay_state.assert_called_once_with(True)

    def test_an_app_with_NOTHING_generic_clears_what_the_last_one_left(self):
        """Nothing to draw is not nothing to do: the previous app's icons are
        still mapped, and only a send with an empty source list resets them."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)                                   # terminal: 21 shortcuts
        self.assertIsNotNone(core._generic_on_device)
        core.worker.submit.reset_mock()

        core._app_icons.overlay_for.return_value = (_mask(), "os:calculator")
        core._shortcut_icons.overlays_for.return_value = {}   # calc: none
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1,
                         "the stale set was left on the keycaps")
        self.assertIsNone(core._generic_on_device)

    def test_it_does_NOT_send_when_the_board_is_already_clear(self):
        """The clear is armed by `_generic_on_device`, so an unsupported app costs
        no HID on every tick."""
        core = make_core(mask=_mask(), shortcuts={})
        _tick(core)
        core.worker.submit.assert_not_called()

    def test_a_DISABLE_forgets_what_it_wiped(self):
        """⚠️ Like the template send at OFF_ON: a DISABLE blanks the board, so a
        held signature would dedupe the return to that app and its icons would
        never come back."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        self.assertIsNotNone(core._generic_on_device)
        # Master switch off isolates the DISABLE branch; the generic path would re-send
        # the set under test on the same tick.
        core.poly_settings.get.side_effect = (
            lambda k: False if k == "generic_overlays_enabled"
            else DEFAULT_SETTINGS.get(k, False))
        _tick(core, cmd=OverlayCommand.DISABLE)
        self.assertIsNone(core._generic_on_device)

    def test_the_fill_case_clears_the_GENERIC_half_and_keeps_the_TEMPLATE(self):
        """⚠️ The clear re-sends the template files, not an empty list:
        `prepare_for_mru_send()` resets the whole mapping."""
        core = make_core(mask=_mask(), shortcuts=_sc(),
                         settings={"generic_overlays_fill_gaps": True})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)
        self.assertIsNotNone(core._generic_on_device)
        core.worker.submit.reset_mock()

        core._shortcut_icons.overlays_for.return_value = {}
        core._app_icons.overlay_for.return_value = (None, None)
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1)
        self.assertIsNone(core._generic_on_device)

        # ⚠️ What is sent, not only that something was: an empty list passes the count
        # above and wipes every hand-made keycap.
        core.worker.submit.call_args.args[1](threading.Event())
        entry = core.device_mgr.all_entries[0]
        args, kwargs = entry.device.send_overlays_mru.call_args
        from polyhost.core.poly_core import get_overlay_path
        self.assertEqual(args[0], [get_overlay_path("gimp_template.mods.png")])
        self.assertEqual(kwargs["synthetic"], {})

    def test_the_ordinary_clear_sends_an_empty_list(self):
        """No template, so the reset inside `send_overlays_mru` IS the clear:
        nothing is mapped and no keycap draws."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core.worker.submit.reset_mock()
        core._shortcut_icons.overlays_for.return_value = {}
        _tick(core)
        core.worker.submit.call_args.args[1](threading.Event())
        entry = core.device_mgr.all_entries[0]
        args, kwargs = entry.device.send_overlays_mru.call_args
        self.assertEqual(args[0], [])
        self.assertEqual(kwargs["synthetic"], {})

    def test_a_FAILED_clear_is_retried_rather_than_forgotten(self):
        """⚠️ The signature is dropped before the submit, so a clear that raises
        must re-arm it, or the stale icons stay up.

        ⚠️ Asserted as "armed", not as "the old signature came back": restoring
        `previous` is the partial-clear defect below."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        events = []
        core.subscribe(lambda n, p: events.append(n))
        _tick(core)
        core._shortcut_icons.overlays_for.return_value = {}
        _tick(core)
        entry = core.device_mgr.all_entries[0]
        entry.device.send_overlays_mru.side_effect = RuntimeError("boom")
        core.worker.submit.call_args.args[1](threading.Event())
        self.assertIsNotNone(core._generic_on_device)     # the retry is armed
        self.assertIn("overlay_warning", events)

        core.worker.submit.reset_mock()
        _tick(core)                                       # …and it fires
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_a_FAILED_send_re_arms_the_handler_too(self):
        """`prepare_for_mru_send()` clears use_overlay first, so a send that died
        partway leaves the keycaps blank; the optimistic True must be taken back."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        entry = core.device_mgr.all_entries[0]
        entry.device.send_overlays_mru.side_effect = RuntimeError("boom")
        core.overlay_handler.note_overlay_state.reset_mock()
        core.worker.submit.call_args.args[1](threading.Event())
        core.overlay_handler.note_overlay_state.assert_called_once_with(False)

    def test_the_clear_reports_the_state_the_BOARD_is_left_in(self):
        """⚠️ Under `fill_gaps` the clear re-sends the template and leaves overlays
        ON; reporting them off would suppress the next DISABLE. With no template,
        off is correct."""
        core = make_core(mask=_mask(), shortcuts=_sc(),
                         settings={"generic_overlays_fill_gaps": True})
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = "gimp_template.mods.png"
        _tick(core)
        core._shortcut_icons.overlays_for.return_value = {}
        core._app_icons.overlay_for.return_value = (None, None)
        _tick(core)
        core.overlay_handler.note_overlay_state.reset_mock()
        core.worker.submit.call_args.args[1](threading.Event())
        core.overlay_handler.note_overlay_state.assert_called_once_with(True)

        bare = make_core(mask=_mask(), shortcuts=_sc())
        _tick(bare)
        bare._shortcut_icons.overlays_for.return_value = {}
        _tick(bare)
        bare.overlay_handler.note_overlay_state.reset_mock()
        bare.worker.submit.call_args.args[1](threading.Event())
        bare.overlay_handler.note_overlay_state.assert_called_once_with(False)

    def test_a_PARTIAL_clear_does_not_claim_the_old_set_is_still_up(self):
        """⚠️ Two keyboards, and the second one fails after the first cleared.

        Restoring `previous` would claim the set is on the keyboard that cleared,
        so a return to the app is deduped and it stays blank. `None` cannot be used
        because it arms the clear; the sentinel never equals a real signature and is
        not None (Greptile P1, #240).
        """
        core = make_core(mask=_mask(), shortcuts=_sc())
        second = MagicMock()
        from polyhost.device.device_settings import DeviceSettings
        second.device.device_settings = DeviceSettings()
        core.device_mgr.all_entries.append(second)
        _tick(core)
        signature = core._generic_on_device
        core.worker.submit.call_args.args[1](threading.Event())   # the real send

        core._shortcut_icons.overlays_for.return_value = {}
        _tick(core)
        ok, bad = core.device_mgr.all_entries
        bad.device.send_overlays_mru.side_effect = RuntimeError("boom")
        core.worker.submit.call_args.args[1](threading.Event())

        # The first keyboard really was cleared, so the old signature is a lie.
        self.assertNotEqual(core._generic_on_device, signature)
        # ...and the clear is still armed, so the failed device is retried.
        self.assertIsNotNone(core._generic_on_device)

        # The decisive half: going back to that application must SEND again.
        core.worker.submit.reset_mock()
        core._shortcut_icons.overlays_for.return_value = _sc()
        _tick(core)
        self.assertEqual(core.worker.submit.call_count, 1,
                         "the cleared keyboard would stay blank")

    def test_a_CANCELLED_clear_leaves_the_board_to_whatever_superseded_it(self):
        """A cancel means another send or a DISABLE is on its way and sets the
        handler state itself; re-arming here would suppress it."""
        core = make_core(mask=_mask(), shortcuts=_sc())
        _tick(core)
        core._shortcut_icons.overlays_for.return_value = {}
        _tick(core)
        cancel = threading.Event()
        cancel.set()
        core.worker.submit.call_args.args[1](cancel)
        self.assertIsNone(core._generic_on_device)
        entry = core.device_mgr.all_entries[0]
        entry.device.send_overlays_mru.assert_not_called()


class TitleTickDoesNotFlickerTest(unittest.TestCase):
    """A DISABLE while a generic set is up is left to the generic path.

    A spinner in a forwarded terminal's title made every frame answer DISABLE,
    then the same set was re-sent, so the ESC mark flickered.
    """

    def _core_with_generic_set_up(self, **kw):
        core = make_core(mask=_mask(), shortcuts=_sc(), **kw)
        core.submit_overlay_cmd = MagicMock()
        _tick(core)                                    # the terminal's set
        self.assertIsNotNone(core._generic_on_device)
        core.worker.submit.reset_mock()
        core.overlay_handler.note_overlay_state.reset_mock()
        return core

    def test_a_title_tick_on_the_SAME_app_sends_nothing(self):
        core = self._core_with_generic_set_up()
        before = core._generic_on_device
        for _ in range(5):
            _tick(core, cmd=OverlayCommand.DISABLE)    # spinner frames
        core.submit_overlay_cmd.assert_not_called()
        core.worker.submit.assert_not_called()
        self.assertEqual(core._generic_on_device, before)

    def test_the_handler_is_told_the_board_is_STILL_ON(self):
        # It recorded the DISABLE as sent; left alone, its redundancy guard
        # would believe the board is off and swallow the next real ENABLE.
        core = self._core_with_generic_set_up()
        _tick(core, cmd=OverlayCommand.DISABLE)
        core.overlay_handler.note_overlay_state.assert_called_once_with(True)

    def test_moving_to_an_app_with_NOTHING_generic_still_clears(self):
        core = self._core_with_generic_set_up()
        core._app_icons.overlay_for.return_value = (None, None)
        core._shortcut_icons.overlays_for.return_value = {}
        _tick(core, cmd=OverlayCommand.DISABLE)
        core.submit_overlay_cmd.assert_not_called()
        self.assertEqual(core.worker.submit.call_count, 1, "the clear")
        self.assertIsNone(core._generic_on_device)

    def test_moving_to_an_app_with_a_DIFFERENT_set_sends_it_once(self):
        core = self._core_with_generic_set_up()
        core._app_icons.overlay_for.return_value = (_mask(), "si:inkscape")
        _tick(core, cmd=OverlayCommand.DISABLE)
        core.submit_overlay_cmd.assert_not_called()
        self.assertEqual(core.worker.submit.call_count, 1)
        self.assertEqual(core._generic_on_device[0], "si:inkscape")

    def test_a_board_with_NO_generic_set_still_gets_its_DISABLE(self):
        # Leaving a template-only app: nothing generic is up, so the generic
        # path would not touch the board and the DISABLE is what clears it.
        core = make_core(mask=None, slug=None, shortcuts={})
        core.submit_overlay_cmd = MagicMock()
        _tick(core, cmd=OverlayCommand.DISABLE)
        core.submit_overlay_cmd.assert_called_once_with(OverlayCommand.DISABLE)

    def test_losing_the_focused_app_ENTIRELY_still_gets_its_DISABLE(self):
        # No window and no frontmost app: the generic path cannot name an app,
        # returns before its clear, and only the DISABLE takes the icons down.
        core = self._core_with_generic_set_up()
        core.overlay_handler.focused_app.return_value = (None, None)
        _tick(core, cmd=OverlayCommand.DISABLE)
        core.submit_overlay_cmd.assert_called_once_with(OverlayCommand.DISABLE)
        self.assertIsNone(core._generic_on_device)

    def test_with_the_generic_path_OFF_the_DISABLE_still_goes_out(self):
        core = self._core_with_generic_set_up()
        core.poly_settings.get.side_effect = (
            lambda k: False if k == "generic_overlays_enabled"
            else DEFAULT_SETTINGS.get(k, False))
        _tick(core, cmd=OverlayCommand.DISABLE)
        core.submit_overlay_cmd.assert_called_once_with(OverlayCommand.DISABLE)


class OneSendOnATemplateSwitchTest(unittest.TestCase):
    """⚠️ A switch to a template app sends ONCE when the gap fill is known.

    Otherwise the template went alone on the change tick and template plus mark
    on the next: two full mapping rebuilds per switch.
    """

    TEMPLATE = "chrome_template.mods.png"

    def _switch(self, core):
        core.overlay_handler.covered_by_template.return_value = True
        core.overlay_handler.get_overlay_data.return_value = self.TEMPLATE
        core.send_overlay_data = MagicMock()
        _tick(core, data=self.TEMPLATE, cmd=OverlayCommand.OFF_ON)
        return core

    def _sent(self, core):
        entry = core.device_mgr.all_entries[0]
        core.worker.submit.call_args.args[1](threading.Event())
        sent = entry.device.send_overlays_mru.call_args
        return sent.args[0], sent.kwargs["synthetic"]

    def test_a_CACHED_mark_rides_the_switch_in_ONE_send(self):
        core = self._switch(make_core(mask=_mask(), shortcuts={}))
        core.send_overlay_data.assert_not_called()
        self.assertEqual(core.worker.submit.call_count, 1)
        filenames, synthetic = self._sent(core)
        self.assertTrue(filenames[0].endswith(self.TEMPLATE))
        self.assertEqual(len(synthetic), 1, "the mark, and nothing else")

    def test_the_NEXT_tick_sends_nothing_more(self):
        core = self._switch(make_core(mask=_mask(), shortcuts=_sc()))
        _tick(core)                            # the tick after the switch
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_it_sends_even_when_the_SAME_set_was_on_the_device(self):
        """Coming back to an app re-sends: the template OFF_ON re-programs the
        pool, so a dedupe against the old signature would send nothing."""
        from polyhost.core.poly_core import get_overlay_path
        core = make_core(mask=_mask(), shortcuts={})
        core._generic_on_device = PolyCore._generic_signature(
            "si:gimp", {}, (get_overlay_path(self.TEMPLATE),))
        self._switch(core)
        core.send_overlay_data.assert_not_called()
        self.assertEqual(core.worker.submit.call_count, 1)

    def test_an_UNRESOLVED_fill_sends_the_template_alone(self):
        """First sighting: the mark is still being fetched. The template must
        not wait for it."""
        core = self._switch(make_core(mask=None, slug=None, shortcuts={}))
        core.send_overlay_data.assert_called_once_with(self.TEMPLATE)
        core.worker.submit.assert_not_called()

    def test_fill_gaps_OFF_sends_the_template_alone(self):
        core = self._switch(make_core(
            mask=_mask(), shortcuts=_sc(),
            settings={"generic_overlays_fill_gaps": False}))
        core.send_overlay_data.assert_called_once_with(self.TEMPLATE)
        core.worker.submit.assert_not_called()


class _FakeClock:
    """Stands in for the `time` module inside poly_core: `monotonic()` answers
    from a list, so a test states exactly how long each part of a tick took."""

    def __init__(self, *readings):
        self._readings = list(readings)

    def monotonic(self):
        return self._readings.pop(0)


class SlowTickWarningTest(unittest.TestCase):
    """The only log line that tells "the tick thread was stuck" from "no window
    changed"."""

    def _tick_at(self, core, *readings):
        from unittest.mock import patch
        with patch("polyhost.core.poly_core.time", _FakeClock(*readings)):
            _tick(core)

    def test_a_SLOW_tick_is_logged_with_its_split(self):
        core = make_core()
        # start, query start, query end, end
        with self.assertLogs(core.log, level="WARNING") as captured:
            self._tick_at(core, 100.0, 100.0, 102.5, 103.0)
        self.assertIn("took 3.0 s", captured.output[0])
        self.assertIn("query and match 2.5 s", captured.output[0])
        self.assertIn("overlay decision 0.5 s", captured.output[0])

    def test_a_GAP_between_ticks_is_logged(self):
        core = make_core()
        core._tick_ended_at = 100.0
        with self.assertLogs(core.log, level="WARNING") as captured:
            self._tick_at(core, 190.0, 190.0, 190.0, 190.1)
        self.assertEqual(len(captured.output), 1)
        self.assertIn("90.0 s after the previous one", captured.output[0])

    def test_a_NORMAL_tick_logs_nothing(self):
        core = make_core()
        core._tick_ended_at = 100.0
        with self.assertNoLogs(core.log, level="WARNING"):
            self._tick_at(core, 100.25, 100.25, 100.26, 100.3)
        self.assertEqual(core._tick_ended_at, 100.3)


if __name__ == "__main__":
    unittest.main()
