"""OverlayHandler.handle_active_window: suppression of a redundant ENABLE or DISABLE.

A repeated ENABLE or DISABLE would make the keyboard redo a blocking bridge-sync and
full refresh on every title change; real transitions and re-armed retries still fire.
Imports pywinctl/Xlib at load, so it skips without a display.
"""
import itertools
import logging
import os
import subprocess
import time
import unittest
from unittest.mock import MagicMock, PropertyMock, patch

try:
    from polyhost.handler.active_window import (
        OverlayHandler, _handle_identifies,
        focused_app_pid as aw_focused_app_pid,
        frontmost_app as aw_frontmost_app,
        _AX_FOCUSED_APPLICATION, _FRONTMOST_SCRIPT,
    )
    from polyhost.handler.common import OverlayCommand
    _IMPORT_ERR = None
except Exception as e:  # pragma: no cover - headless/no-display env
    _IMPORT_ERR = e


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TestCoveredByTemplate(unittest.TestCase):
    """What the generic fall-back asks before standing down."""

    def _handler(self):
        return OverlayHandler({})

    def _entry(self, *, overlay=True, remote=False):
        from polyhost.handler.common import FLAGS, Flags
        from polyhost.handler.active_window import OVERLAY
        flags = [False] * len(Flags)
        flags[Flags.HAS_OVERLAY.value] = overlay
        flags[Flags.HAS_REMOTE.value] = remote
        entry = {FLAGS: flags}
        if overlay:
            entry[OVERLAY] = ["gimp.mods.png"]
        return entry

    def test_a_matched_overlay_entry_COVERS_the_window(self):
        h = self._handler()
        h.current_entry = self._entry()
        self.assertTrue(h.covered_by_template())

    def test_nothing_matched_covers_NOTHING(self):
        h = self._handler()
        h.current_entry = None
        h.remote_handler.has_overlay = lambda: False
        self.assertFalse(h.covered_by_template())

    def test_a_matched_entry_with_NO_overlay_covers_nothing(self):
        # An entry can match on title alone with no overlay, so `current_entry` being
        # truthy is not the question.
        h = self._handler()
        h.current_entry = self._entry(overlay=False)
        h.remote_handler.has_overlay = lambda: False
        self.assertFalse(h.covered_by_template())

    def test_a_forwarder_overlay_covers_a_REMOTE_entry(self):
        h = self._handler()
        h.current_entry = self._entry(overlay=False, remote=True)
        h.remote_handler.has_overlay = lambda: True
        h.remote_handler.get_overlay_data = lambda: ["jetbrains_linux_template.mods.png"]
        self.assertTrue(h.covered_by_template())
        self.assertEqual(h.get_overlay_data(), ["jetbrains_linux_template.mods.png"])

    def test_a_STALE_forwarder_overlay_covers_no_LOCAL_window(self):
        # ⚠️ A stale forwarder report must not cover a window no entry matched, or the
        # core re-sends CLion's template there.
        h = self._handler()
        h.current_entry = None
        h.remote_handler.has_overlay = lambda: True
        h.remote_handler.get_overlay_data = lambda: ["jetbrains_linux_template.mods.png"]
        self.assertFalse(h.covered_by_template())
        self.assertIsNone(h.get_overlay_data())

    def test_nor_a_LOCAL_entry_with_no_overlay(self):
        h = self._handler()
        h.current_entry = self._entry(overlay=False)
        h.remote_handler.has_overlay = lambda: True
        h.remote_handler.get_overlay_data = lambda: ["jetbrains_linux_template.mods.png"]
        self.assertFalse(h.covered_by_template())

    def test_it_survives_the_tick_that_reports_NO_change(self):
        # ⚠️ `handle_active_window` returns filenames only on the tick the window
        # changes; the caller must still learn on later ticks that a template is live.
        h = self._handler()
        h._decide_active_window = lambda *a: (["gimp.mods.png"], OverlayCommand.OFF_ON)
        h.current_entry = self._entry()
        data, cmd = h.handle_active_window(0, 0)
        self.assertEqual(cmd, OverlayCommand.OFF_ON)
        h._decide_active_window = lambda *a: (None, OverlayCommand.NONE)
        data, cmd = h.handle_active_window(0, 0)
        self.assertIsNone(data)                     # the tell the caller used
        self.assertTrue(h.covered_by_template())    # the tell it should use


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TestReEnableSuppression(unittest.TestCase):

    def _handler(self):
        return OverlayHandler({})

    def test_redundant_enable_downgraded_to_none(self):
        h = self._handler()
        h._decide_active_window = lambda *a: (["x.png"], OverlayCommand.OFF_ON)
        data, cmd = h.handle_active_window(0, 0)
        self.assertEqual(cmd, OverlayCommand.OFF_ON)
        self.assertTrue(h.overlays_enabled)
        # Same app, new title: ENABLE while already on is suppressed to NONE.
        h._decide_active_window = lambda *a: (None, OverlayCommand.ENABLE)
        data, cmd = h.handle_active_window(0, 0)
        self.assertEqual(cmd, OverlayCommand.NONE)
        self.assertIsNone(data)
        self.assertTrue(h.overlays_enabled)

    def test_first_disable_is_a_real_transition(self):
        h = self._handler()
        h._decide_active_window = lambda *a: (["x.png"], OverlayCommand.OFF_ON)
        h.handle_active_window(0, 0)
        self.assertTrue(h.overlays_enabled)
        h._decide_active_window = lambda *a: (None, OverlayCommand.DISABLE)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.DISABLE)
        self.assertFalse(h.overlays_enabled)

    def test_redundant_disable_downgraded_to_none(self):
        h = self._handler()
        # A no-overlay window whose title keeps changing (terminal spinner) gives
        # DISABLE on every poll; with overlays already off each one is downgraded.
        h._decide_active_window = lambda *a: (None, OverlayCommand.DISABLE)
        for _ in range(3):
            data, cmd = h.handle_active_window(0, 0)
            self.assertEqual(cmd, OverlayCommand.NONE)
            self.assertIsNone(data)
            self.assertFalse(h.overlays_enabled)

    def test_enable_after_disable_is_not_suppressed(self):
        h = self._handler()
        h._decide_active_window = lambda *a: (["x.png"], OverlayCommand.OFF_ON)
        h.handle_active_window(0, 0)
        h._decide_active_window = lambda *a: (None, OverlayCommand.DISABLE)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.DISABLE)
        self.assertFalse(h.overlays_enabled)
        h._decide_active_window = lambda *a: (None, OverlayCommand.ENABLE)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.ENABLE)
        self.assertTrue(h.overlays_enabled)

    def test_failed_disable_rearm_retries(self):
        h = self._handler()
        h._decide_active_window = lambda *a: (["x.png"], OverlayCommand.OFF_ON)
        h.handle_active_window(0, 0)
        h._decide_active_window = lambda *a: (None, OverlayCommand.DISABLE)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.DISABLE)
        self.assertFalse(h.overlays_enabled)
        # PolyCore re-armed the handler after a failed DISABLE; the next DISABLE must
        # not be suppressed.
        h.note_overlay_state(True)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.DISABLE)
        self.assertFalse(h.overlays_enabled)

    def test_failed_enable_rearm_retries(self):
        h = self._handler()
        h._decide_active_window = lambda *a: (["x.png"], OverlayCommand.OFF_ON)
        h.handle_active_window(0, 0)
        h._decide_active_window = lambda *a: (None, OverlayCommand.DISABLE)
        h.handle_active_window(0, 0)
        h._decide_active_window = lambda *a: (None, OverlayCommand.ENABLE)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.ENABLE)
        self.assertTrue(h.overlays_enabled)
        # Device ENABLE failed and was re-armed; the next ENABLE retries.
        h.note_overlay_state(False)
        self.assertEqual(h.handle_active_window(0, 0)[1], OverlayCommand.ENABLE)
        self.assertTrue(h.overlays_enabled)

    def test_force_resend_clears_enabled_state(self):
        h = self._handler()
        h._decide_active_window = lambda *a: (["x.png"], OverlayCommand.OFF_ON)
        h.handle_active_window(0, 0)
        self.assertTrue(h.overlays_enabled)
        # A reconnect resets the device overlays, so the next enable must not be suppressed.
        h.force_resend()
        self.assertFalse(h.overlays_enabled)

@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class FocusedAppTest(unittest.TestCase):
    """`OverlayHandler.focused_app` — name and identity from ONE place."""

    def _handler(self):
        handler = OverlayHandler.__new__(OverlayHandler)
        handler.app_name = "gimp"
        handler.remote_handler = None
        return handler

    def test_a_LOCAL_window_answers_its_own_name_and_NO_identity(self):
        handler = self._handler()
        handler.is_remote_mapping_entry = lambda: False
        self.assertEqual(handler.focused_app(), ("gimp", None))

    def test_a_FORWARDED_window_answers_the_REMOTE_name_and_its_identity(self):
        """⚠️ The app runs on the other machine, so the local `app_name` is wrong
        and would draw the forwarder's own mark."""
        remote = MagicMock()
        remote.name = "Code.exe"
        remote.forwarded_identity.return_value = "IDENTITY"
        handler = self._handler()
        handler.remote_handler = remote
        handler.is_remote_mapping_entry = lambda: True
        self.assertEqual(handler.focused_app(), ("Code.exe", "IDENTITY"))
        remote.forwarded_identity.assert_called_once_with("Code.exe")

    def test_a_FORWARDED_window_with_NO_name_yet_answers_NOTHING(self):
        """⚠️ No local-name fallback: it would draw the wrong mark for one tick,
        which the signature then latches as sent."""
        remote = MagicMock()
        remote.name = None
        handler = self._handler()
        handler.remote_handler = remote
        handler.is_remote_mapping_entry = lambda: True
        self.assertEqual(handler.focused_app(), (None, None))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class MacOSTupleHandleTest(unittest.TestCase):
    """⚠️ The window handle is an opaque token, not a number.

    On macOS `getHandle()` returns a tuple; `log_win` formatted it with `%d`, the
    TypeError aborted every poll, and no Mac reported an active window.
    """

    @staticmethod
    def _win(handle):
        win = MagicMock()
        win.title = "Safari"
        win.getHandle.return_value = handle
        return win

    def _poll(self, handle):
        """Two ticks: the first notices the change, the second accepts it.

        ⚠️ Patched by string target: a second import form is flagged by CodeQL
        (`py/import-and-import-from`).
        """
        handler = OverlayHandler({})          # empty mapping: stop after log_win
        win = self._win(handle)
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=win), \
             patch(mod + ".app_name_for", return_value="Safari"), \
             self.assertLogs(handler.log, level="INFO") as captured:
            handler._decide_active_window(10, 5)
            handler._decide_active_window(10, 5)
        return captured.output

    def test_a_TUPLE_handle_still_reports_the_active_window(self):
        lines = self._poll((1234, 5))
        self.assertTrue(any("Active App Changed" in l for l in lines), lines)
        self.assertFalse(any("Failed retrieving active window" in l for l in lines),
                         lines)

    def test_an_INT_handle_is_unchanged(self):
        lines = self._poll(98765)
        self.assertTrue(any("Active App Changed" in l for l in lines), lines)
        self.assertTrue(any("98765" in l for l in lines), lines)


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class FocusedPidTest(unittest.TestCase):
    """The pid the OS-icon route needs, and the one case it must NOT give."""

    def _handler(self, pid=1234, raises=False, remote=False):
        h = OverlayHandler({})
        h.win = MagicMock()
        if raises:
            h.win.getPID.side_effect = OSError("gone")
        else:
            h.win.getPID.return_value = pid
        h.is_remote_mapping_entry = lambda: remote
        h.remote_handler = MagicMock() if remote else None
        return h

    def test_a_LOCAL_window_answers_its_pid(self):
        self.assertEqual(self._handler().focused_pid(), 1234)

    def test_a_FORWARDED_window_answers_NOTHING(self):
        """⚠️ The app runs on the other machine, so a local pid names an unrelated
        process."""
        self.assertIsNone(self._handler(remote=True).focused_pid())

    def test_NO_window_answers_nothing(self):
        h = self._handler()
        h.win = None
        self.assertIsNone(h.focused_pid())

    def test_a_RAISING_backend_does_not_take_the_overlay_send_with_it(self):
        self.assertIsNone(self._handler(raises=True).focused_pid())


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class FocusedTitleTest(unittest.TestCase):
    """The title the shortcut harvest re-harvests on (shortcut_fetcher)."""

    def _handler(self, title="Untitled - Kate", remote=False):
        h = OverlayHandler({})
        h.win = MagicMock()
        h.title = title
        h.is_remote_mapping_entry = lambda: remote
        h.remote_handler = MagicMock() if remote else None
        return h

    def test_a_LOCAL_window_answers_its_title(self):
        self.assertEqual(self._handler().focused_title(), "Untitled - Kate")

    def test_a_BYTES_title_is_decoded(self):
        """Some backends hand back bytes (the log prints b'...')."""
        self.assertEqual(self._handler(title="Welcome \u2014 Kate".encode()).focused_title(),
                         "Welcome \u2014 Kate")

    def test_a_FORWARDED_window_answers_NOTHING(self):
        """Its shortcuts are harvested on the other machine."""
        self.assertIsNone(self._handler(remote=True).focused_title())

    def test_NO_window_answers_nothing(self):
        h = self._handler()
        h.win = None
        self.assertIsNone(h.focused_title())

    def test_an_EMPTY_title_answers_nothing(self):
        self.assertIsNone(self._handler(title="").focused_title())


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class FocusedHandleTest(unittest.TestCase):
    """The window the Windows shortcut harvest reads (a read queued for Zoom
    once ran on Chrome)."""

    def _handler(self, handle=198342, remote=False, raises=False):
        h = OverlayHandler({})
        h.win = MagicMock()
        if raises:
            h.win.getHandle.side_effect = RuntimeError("gone")
        else:
            h.win.getHandle.return_value = handle
        h.is_remote_mapping_entry = lambda: remote
        h.remote_handler = MagicMock() if remote else None
        return h

    def on(self, system):
        return patch("polyhost.handler.active_window.platform.system",
                     return_value=system)

    def test_a_LOCAL_window_on_Windows_answers_its_handle(self):
        with self.on("Windows"):
            self.assertEqual(self._handler().focused_handle(), 198342)

    def test_OTHER_platforms_answer_nothing(self):
        """macOS derives the handle from the title; it names no window."""
        for system in ("Darwin", "Linux"):
            with self.on(system):
                self.assertIsNone(self._handler().focused_handle(), system)

    def test_a_FORWARDED_window_answers_nothing(self):
        with self.on("Windows"):
            self.assertIsNone(self._handler(remote=True).focused_handle())

    def test_NO_window_and_a_RAISING_backend_answer_nothing(self):
        with self.on("Windows"):
            h = self._handler()
            h.win = None
            self.assertIsNone(h.focused_handle())
            self.assertIsNone(self._handler(raises=True).focused_handle())


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class _TickIsNeverSkipped:
    """Mixin: the handler runs the window query on every tick.

    On macOS `_macos_can_skip_tick` skips a tick while the frontmost app is
    unchanged; these classes change only the window, so they disable the skip."""

    def setUp(self):
        super().setUp()
        patcher = patch("polyhost.handler.active_window._IS_MACOS", False)
        patcher.start()
        self.addCleanup(patcher.stop)


class LosingTheWindowTest(_TickIsNeverSkipped, unittest.TestCase):
    """What happens when the backend stops reporting a window at all.

    ⚠️ Switching to an app the handler could not see left the previous app's mark
    and shortcut icons on the board; both causes are pinned here.
    """

    @staticmethod
    def _win():
        win = MagicMock()
        win.title = "Terminal"
        win.getHandle.return_value = (1234, 5)
        return win

    def _handler_on_an_app(self):
        """A handler that has accepted a window and named its app.

        ⚠️ The mapping must be non-empty: `app_name` is only set under
        `if self.mapping:`, so with `{}` the clear tests pass vacuously.
        """
        handler = OverlayHandler({"someotherapp": {}})   # present, never matches
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=self._win()), \
             patch(mod + ".app_name_for", return_value="Terminal"):
            handler._decide_active_window(10, 5)
            handler._decide_active_window(10, 5)
        return handler

    def _lose_the_window(self, handler):
        """⚠️ `frontmost_app` is patched to answer nothing, deliberately.

        A windowless app the OS can name is still drawn (see
        `AWindowlessAppIsStillAnAppTest`); these cases cover the other half, and off
        macOS they would otherwise depend on the test machine's platform.
        """
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=None), \
             patch(mod + ".frontmost_app", return_value=(None, None)):
            # A loss is accepted only after `accept_time_msec` (see `OneTickWithNoWindowTest`).
            handler._decide_active_window(10, 5)
            return handler._decide_active_window(10, 5)

    def test_the_handler_stops_NAMING_the_app_it_can_no_longer_see(self):
        """`focused_app()` drives the generic overlays; a stale name re-affirms the
        icons of an app the user has left."""
        handler = self._handler_on_an_app()
        self.assertEqual(handler.win.title, "Terminal")
        self._lose_the_window(handler)
        self.assertEqual(handler.focused_app(), (None, None))

    def test_losing_the_window_DISABLES_even_with_no_template_active(self):
        """⚠️ The guard was `if self.current_entry`; a generically drawn app has
        none, so the board kept drawing it."""
        handler = self._handler_on_an_app()
        self.assertIsNone(handler.current_entry)
        _, cmd = self._lose_the_window(handler)
        self.assertEqual(cmd, OverlayCommand.DISABLE)

    def test_it_costs_NOTHING_when_the_board_is_already_blank(self):
        """`_is_redundant_overlay_cmd` drops the DISABLE before the bridge-sync when
        overlays are already off."""
        handler = self._handler_on_an_app()
        handler.overlays_enabled = False
        with patch("polyhost.handler.active_window.pwc.getActiveWindow",
                   return_value=None):
            handler.handle_active_window(10, 5)   # held by the accept delay
            _, cmd = handler.handle_active_window(10, 5)
        self.assertEqual(cmd, OverlayCommand.NONE)

    def test_a_REGAINED_window_names_its_app_again(self):
        """The clear must not be a one-way door."""
        handler = self._handler_on_an_app()
        self._lose_the_window(handler)
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=self._win()), \
             patch(mod + ".app_name_for", return_value="Terminal"):
            handler._decide_active_window(10, 5)
            handler._decide_active_window(10, 5)
        self.assertEqual(handler.focused_app(), ("terminal", None))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class OneTickWithNoWindowTest(_TickIsNeverSkipped, unittest.TestCase):
    """⚠️ A single tick with no window must not reach the keyboard.

    KDE Wayland blipped to no window every ~10 s; each blip sent DISABLE and the
    full set and called `set_idle(False)`. A loss now waits for the accept delay.
    """

    MOD = "polyhost.handler.active_window"

    def _handler_on_an_app(self):
        handler = OverlayHandler({"someotherapp": {}})
        with patch(self.MOD + ".pwc.getActiveWindow",
                   return_value=LosingTheWindowTest._win()), \
             patch(self.MOD + ".app_name_for", return_value="Terminal"):
            handler.handle_active_window(10, 5)
            handler.handle_active_window(10, 5)
        self.assertEqual(handler.focused_app(), ("terminal", None))
        # Generic icons are drawn: the core sends them, not this handler.
        handler.overlays_enabled = True
        return handler

    def _tick(self, handler, win):
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=win), \
             patch(self.MOD + ".frontmost_app", return_value=(None, None)), \
             patch(self.MOD + ".app_name_for", return_value="Terminal"):
            return handler.handle_active_window(10, 5)

    def test_one_tick_with_no_window_sends_nothing(self):
        handler = self._handler_on_an_app()
        self.assertEqual(self._tick(handler, None), (None, OverlayCommand.NONE))
        self.assertTrue(handler.overlays_enabled)
        self.assertEqual(handler.focused_app(), ("terminal", None))

    def test_the_same_window_coming_back_sends_nothing(self):
        handler = self._handler_on_an_app()
        win = LosingTheWindowTest._win()
        self._tick(handler, None)
        for _ in range(3):
            self.assertEqual(self._tick(handler, win)[1], OverlayCommand.NONE)
        self.assertTrue(handler.overlays_enabled)

    def test_a_loss_that_LASTS_still_disables(self):
        handler = self._handler_on_an_app()
        self._tick(handler, None)
        self.assertEqual(self._tick(handler, None)[1], OverlayCommand.DISABLE)
        self.assertFalse(handler.overlays_enabled)


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class AnUntitledWindowStillNamesItsAppTest(_TickIsNeverSkipped, unittest.TestCase):
    """⚠️ On macOS an untitled window identifies nothing, so two apps look identical.

    `getHandle()` returns `("", "")` for an empty title, so switching between two
    untitled apps was not a change and the previous app's icons stayed, unlogged.
    The app name tells them apart.
    """

    @staticmethod
    def _win(app, title, handle):
        win = MagicMock()
        win.title = title
        win.getHandle.return_value = handle
        win.getAppName.return_value = app
        return win

    def _switch(self, first, second):
        """Focus `first`, then `second`; return the app names that got reported.

        Two ticks per window. Patched by string target (`py/import-and-import-from`).
        """
        handler = OverlayHandler({})          # empty mapping: stop after log_win
        mod = "polyhost.handler.active_window"
        seen = []
        with self.assertLogs(handler.log, level="INFO") as captured:
            for win in (first, first, second, second):
                with patch(mod + ".pwc.getActiveWindow", return_value=win), \
                     patch(mod + ".app_name_for",
                           side_effect=lambda w: w.getAppName()):
                    handler._decide_active_window(10, 5)
        for line in captured.output:
            if "Active App Changed" in line:
                seen.append(line.split('"')[1])
        return seen

    def test_two_UNTITLED_apps_in_a_row_are_both_reported(self):
        chess = self._win("Chess", "", ("", ""))
        maps = self._win("Maps", "", ("", ""))
        self.assertEqual(self._switch(chess, maps), ["Chess", "Maps"])

    def test_the_SAME_untitled_app_is_still_reported_once(self):
        # Every poll must not become a change: that would re-send the whole generic set.
        chess = self._win("Chess", "", ("", ""))
        self.assertEqual(self._switch(chess, chess), ["Chess"])

    def test_a_TITLED_window_keeps_using_its_handle(self):
        # The fallback is conditional: two windows of one app sharing a title are told
        # apart only by the handle.
        a = self._win("Notepad", "Untitled - Notepad", 4321)
        b = self._win("Notepad", "Untitled - Notepad", 8765)
        self.assertEqual(self._switch(a, b), ["Notepad", "Notepad"])

    def test_handle_identifies_answers_for_each_backend(self):
        self.assertTrue(_handle_identifies(98765))            # Windows HWND
        self.assertTrue(_handle_identifies(("Safari", "Docs")))  # macOS, titled
        self.assertFalse(_handle_identifies(("", "")))        # macOS, untitled
        self.assertFalse(_handle_identifies(None))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class AWindowlessAppIsStillAnAppTest(unittest.TestCase):
    """⚠️ No window is not no application.

    `pywinctl.getActiveWindow()` returns None for some macOS apps (Photos, Notes,
    Freeform); the overlay path needs only the app's name and pid. An entry that
    matches on a title must fail (`title_known=False`); with an empty mapping the
    generic path draws and the template path sends DISABLE.
    """

    MOD = "polyhost.handler.active_window"

    def _tick(self, handler, app, times=1):
        """Poll `times` with no window while `app` = (name, pid) is frontmost."""
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=None), \
             patch(self.MOD + ".frontmost_app", return_value=app):
            for _ in range(times):
                out = handler._decide_active_window(10, 5)
        return out

    def test_the_app_is_NAMED_even_with_no_window(self):
        handler = OverlayHandler({})
        self._tick(handler, ("Photos", 4242))
        self.assertEqual(handler.focused_app(), ("photos", None))

    def test_the_PID_survives_too(self):
        # Without the pid the OS icon and the macOS AX harvest are unreachable.
        handler = OverlayHandler({})
        self._tick(handler, ("Photos", 4242))
        self.assertEqual(handler.focused_pid(), 4242)

    def test_it_DISABLES_so_a_stale_template_cannot_survive(self):
        handler = OverlayHandler({})
        _, cmd = self._tick(handler, ("Photos", 4242))
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        self.assertIsNone(handler.current_entry)

    def test_switching_between_two_WINDOWLESS_apps_is_noticed(self):
        # With no window to compare, the name is the only thing that tells the apps apart.
        handler = OverlayHandler({})
        self._tick(handler, ("Photos", 4242))
        self._tick(handler, ("Notes", 77))
        self.assertEqual(handler.focused_app(), ("notes", None))
        self.assertEqual(handler.focused_pid(), 77)

    def test_the_SAME_windowless_app_does_not_refire_every_tick(self):
        # A DISABLE per tick would blank the generic set drawn on every tick.
        handler = OverlayHandler({})
        with self.assertLogs(handler.log, level="INFO") as caught:
            self._tick(handler, ("Photos", 4242), times=4)
        lines = [l for l in caught.output if "No active window" in l]
        self.assertEqual(len(lines), 1, caught.output)
        self.assertIn("Photos", lines[0])

    def test_regaining_a_real_window_CLEARS_the_windowless_identity(self):
        # A leftover windowless name would answer for a forwarded window and the next app.
        handler = OverlayHandler({})
        self._tick(handler, ("Photos", 4242))
        win = MagicMock()
        win.title = "Terminal"
        win.getHandle.return_value = (1234, 5)
        win.getAppName.return_value = "Terminal"
        win.getPID.return_value = 5          # the pid, NOT the handle's tail
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=win), \
             patch(self.MOD + ".app_name_for", return_value="Terminal"):
            handler._decide_active_window(10, 5)
            handler._decide_active_window(10, 5)
        self.assertIsNone(handler.windowless_app)
        self.assertIsNone(handler.windowless_pid)
        self.assertEqual(handler.focused_pid(), 5)

    def test_an_app_the_OS_cannot_name_either_is_still_NOTHING(self):
        handler = OverlayHandler({})
        _, cmd = self._tick(handler, (None, None))
        self.assertEqual(handler.focused_app(), (None, None))
        self.assertIsNone(handler.focused_pid())
        # NONE, not DISABLE: nothing was drawn. `LosingTheWindowTest` covers the transition.
        self.assertEqual(cmd, OverlayCommand.NONE)

    def test_LOSING_a_windowless_app_to_nothing_disables(self):
        handler = OverlayHandler({})
        self._tick(handler, ("Photos", 4242))
        _, cmd = self._tick(handler, (None, None))
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        self.assertEqual(handler.focused_app(), (None, None))

    @staticmethod
    def _osascript(stdout):
        """Stand in for the `osascript` subprocess `frontmost_app` shells out to."""
        return MagicMock(return_value=MagicMock(stdout=stdout))

    def test_frontmost_app_reads_the_name_AND_the_pid(self):
        """⚠\ufe0f Every other test fakes `frontmost_app`, so only this one checks
        what the real one returns."""
        run = self._osascript("4242\nPhotos\n")
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run", run):
            self.assertEqual(aw_frontmost_app(), ("Photos", 4242))

    def test_it_asks_SYSTEM_EVENTS_rather_than_the_AppKit_property(self):
        """⚠\ufe0f Pins which source is asked: System Events, not AppKit.

        `NSWorkspace.frontmostApplication` is stale off the main thread and froze
        on one app; a stale read returns a well-formed name, so only the source
        can be asserted."""
        run = self._osascript("1\nPhotos\n")
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run", run):
            aw_frontmost_app()
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "osascript", argv)
        script = run.call_args.kwargs["input"]
        self.assertIn("System Events", script)
        self.assertIn("frontmost is true", script)

    def test_the_SCRIPT_and_the_PARSER_agree_on_the_order(self):
        """\u26a0\ufe0f The script and the parser must agree on the order; every
        other case fakes the output, so only this test catches a swap.

        The pid leads because an app name may contain spaces.
        """
        ret = [l for l in _FRONTMOST_SCRIPT.splitlines()
               if l.strip().startswith("return ")]
        self.assertEqual(len(ret), 1, ret)
        self.assertLess(ret[0].index("procID"), ret[0].index("procName"), ret[0])

    def test_a_process_name_containing_SPACES_survives(self):
        # The pid leads, so the name is whatever is left.
        run = self._osascript("77\nActivity Monitor\n")
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run", run):
            self.assertEqual(aw_frontmost_app(), ("Activity Monitor", 77))

    def test_a_name_with_NO_usable_pid_is_still_a_name(self):
        # 0 is the AppleScript's unresolved default; the name alone still picks a template.
        run = self._osascript("0\nPhotos\n")
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run", run):
            self.assertEqual(aw_frontmost_app(), ("Photos", None))

    def test_frontmost_app_answers_nothing_when_no_app_is_frontmost(self):
        # An empty name is how "could not resolve" arrives, not an exception.
        run = self._osascript("0\n\n")
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run", run):
            self.assertEqual(aw_frontmost_app(), (None, None))

    def test_frontmost_app_answers_nothing_off_macOS(self):
        """macOS-only on purpose.

        ⚠\ufe0f A working osascript is faked; otherwise the test passes on Linux
        because the command is absent."""
        run = self._osascript("4242\nPhotos\n")
        with patch(self.MOD + ".platform.system", return_value="Linux"), \
             patch(self.MOD + ".subprocess.run", run):
            self.assertEqual(aw_frontmost_app(), (None, None))
        run.assert_not_called()

    def test_frontmost_app_never_raises(self):
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run",
                   side_effect=RuntimeError("osascript is unwell")):
            self.assertEqual(aw_frontmost_app(), (None, None))

    def test_a_HUNG_osascript_does_not_hang_the_tick(self):
        # The window tick is a ~600 ms loop; an unbounded wait would stop focus tracking.
        run = MagicMock(side_effect=subprocess.TimeoutExpired("osascript", 2.0))
        with patch(self.MOD + ".platform.system", return_value="Darwin"), \
             patch(self.MOD + ".subprocess.run", run):
            self.assertEqual(aw_frontmost_app(), (None, None))
        self.assertIsNotNone(run.call_args.kwargs.get("timeout"))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class PolyHostsOwnWindowTest(unittest.TestCase):
    """PolyHost runs as `python -m polyhost`; its windows are renamed `polyhost`
    so ESC shows the PolyKybd mark, not the Python logo."""

    MOD = "polyhost.handler.active_window"

    def _focus(self, pid, app="python3"):
        # `app_name` is only derived with a non-empty mapping.
        handler = OverlayHandler({"someapp": {}})
        win = MagicMock()
        win.title = "PolyKybd Settings"
        win.getHandle.return_value = 777
        win.getPID.return_value = pid
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=win), \
             patch(self.MOD + ".app_name_for", return_value=app):
            handler._decide_active_window(10, 5)
            handler._decide_active_window(10, 5)
        return handler

    def test_a_polyhost_window_is_named_polyhost(self):
        handler = self._focus(os.getpid())
        self.assertEqual(handler.focused_app(), ("polyhost", None))

    def test_another_python_window_keeps_the_interpreter_name(self):
        with patch("polyhost.handler.own_process.process_argv",
                   return_value=["python3", "other.py"]):
            handler = self._focus(os.getpid() + 1)
        self.assertEqual(handler.focused_app(), ("python3", None))

    def test_macOS_own_front_window_skips_pywinctl(self):
        """System Events cannot see our window on macOS, so the window-server
        answer takes over."""
        handler = OverlayHandler({})
        with patch(self.MOD + ".own_front_app", return_value=("polyhost", 4242)), \
             patch(self.MOD + ".pwc.getActiveWindow") as get_active, \
             patch(self.MOD + ".frontmost_app") as frontmost:
            handler._decide_active_window(10, 5)
        get_active.assert_not_called()
        frontmost.assert_not_called()
        self.assertEqual(handler.focused_app(), ("polyhost", None))
        self.assertEqual(handler.focused_pid(), 4242)

    def test_a_windowless_polyhost_is_named_polyhost_too(self):
        handler = OverlayHandler({})
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=None), \
             patch(self.MOD + ".frontmost_app",
                   return_value=("Python", os.getpid())):
            handler._decide_active_window(10, 5)
        self.assertEqual(handler.focused_app(), ("polyhost", None))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class AMatchWithNothingToDrawDisablesTest(unittest.TestCase):
    """⚠️ A mapped window with no overlay must not leave the last app's keycaps up.

    NoMachine's chooser matched the `remote:` entry with no forwarder report; the
    match returned OFF_ON with no data and Chrome's overlays stayed up.
    """

    MAPPING = {
        "nxplayer": {"remote": True, "title": " - NoMachine$"},
        "notepad": {"overlay": "notepad_template.mods.png"},
    }

    @staticmethod
    def _win(app, title, handle):
        win = MagicMock()
        win.title = title
        win.getHandle.return_value = handle
        win.getAppName.return_value = app
        return win

    def _focus(self, handler, win):
        """Two ticks: the first rearms the accept timer, the second decides."""
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=win), \
             patch(mod + ".app_name_for", side_effect=lambda w: w.getAppName()):
            handler._decide_active_window(10, 5)
            return handler._decide_active_window(10, 5)

    def test_a_remote_entry_with_NO_forwarder_report_DISABLES(self):
        handler = OverlayHandler(self.MAPPING)
        self.addCleanup(handler.close)
        data, cmd = self._focus(handler, self._win("nxplayer", "myhost - NoMachine", 11))
        self.assertIsNone(data)
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        # Still the current entry (a later forwarder report switches through the remote
        # branch), but not the last entry, so returning is a full OFF_ON.
        self.assertTrue(handler.is_remote_mapping_entry())
        self.assertIsNone(handler.last_entry)

    def test_a_template_entry_still_switches_with_its_files(self):
        handler = OverlayHandler(self.MAPPING)
        self.addCleanup(handler.close)
        data, cmd = self._focus(handler, self._win("notepad", "a.txt", 12))
        self.assertEqual(cmd, OverlayCommand.OFF_ON)
        self.assertIn("notepad_template.mods.png", data)


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class NoMachineChooserIsNotASessionTest(unittest.TestCase):
    """The shipped `nxplayer` entry matches a session window only.

    A session window is titled `<host> - NoMachine`; the chooser is `NoMachine` alone.
    """

    def _handler(self):
        import pathlib
        import yaml
        res = pathlib.Path(__file__).resolve().parents[2] / "polyhost" / "res"
        with open(res / "overlay-mapping.poly.yaml", encoding="utf-8") as f:
            shipped = yaml.safe_load(f)
        handler = OverlayHandler({"nxplayer": shipped["nxplayer"]})
        self.addCleanup(handler.close)
        return handler

    def _focus(self, handler, title):
        return AMatchWithNothingToDrawDisablesTest._focus(
            self, handler,
            AMatchWithNothingToDrawDisablesTest._win("nxplayer", title, 21))

    def test_a_SESSION_window_is_the_remote_entry(self):
        handler = self._handler()
        self._focus(handler, "myhost - NoMachine")
        self.assertTrue(handler.is_remote_mapping_entry())

    def test_the_connection_CHOOSER_is_not(self):
        handler = self._handler()
        data, cmd = self._focus(handler, "NoMachine")
        self.assertFalse(handler.is_remote_mapping_entry())
        self.assertEqual(cmd, OverlayCommand.DISABLE)



@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class RemoteDesktopConnectionIsARemoteEntryTest(unittest.TestCase):
    """The shipped `mstsc` entry matches a session window only.

    A session window is titled `<computer> - <address> - Remote Desktop Connection`;
    the connection dialog is titled `Remote Desktop Connection` alone.
    """

    def _handler(self):
        import pathlib
        import yaml
        res = pathlib.Path(__file__).resolve().parents[2] / "polyhost" / "res"
        with open(res / "overlay-mapping.poly.yaml", encoding="utf-8") as f:
            shipped = yaml.safe_load(f)
        handler = OverlayHandler({"mstsc": shipped["mstsc"]})
        self.addCleanup(handler.close)
        return handler

    def _focus(self, handler, title):
        return AMatchWithNothingToDrawDisablesTest._focus(
            self, handler,
            AMatchWithNothingToDrawDisablesTest._win("mstsc", title, 22))

    def test_a_SESSION_window_is_the_remote_entry(self):
        handler = self._handler()
        self._focus(handler, "build-ws01 - 192.0.2.10 - Remote Desktop Connection")
        self.assertTrue(handler.is_remote_mapping_entry())

    def test_the_connection_DIALOG_is_not(self):
        handler = self._handler()
        data, cmd = self._focus(handler, "Remote Desktop Connection")
        self.assertFalse(handler.is_remote_mapping_entry())
        self.assertEqual(cmd, OverlayCommand.DISABLE)

    def test_the_entry_is_a_viewer_for_the_agent_raise(self):
        from polyhost.services.agents.viewer import mapping_viewer_apps
        import pathlib
        import yaml
        res = pathlib.Path(__file__).resolve().parents[2] / "polyhost" / "res"
        with open(res / "overlay-mapping.poly.yaml", encoding="utf-8") as f:
            shipped = yaml.safe_load(f)
        self.assertIn("mstsc", mapping_viewer_apps(shipped))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TheAcceptTimerCountsREALTimeTest(unittest.TestCase):
    """⚠️ The accept timer adds the real tick time, not the nominal cycle.

    A macOS tick costs ~2.3 s (two `osascript` per `getActiveWindow()`), so six
    nominal ticks were 15 s and short app visits never reached the keyboard. The
    nominal cycle stays the floor because these tests tick with no delay.
    """

    @staticmethod
    def _win(app):
        win = MagicMock()
        win.title = ""
        win.getHandle.return_value = ("", "")
        win.getAppName.return_value = app
        return win

    def _switches_after(self, clock, accept_msec=1000):
        """Ticks spent before a switch to a second app is reported.

        ⚠️ Patches the module's `_monotonic` alias, not `time.monotonic`, which the
        whole threaded process shares (Revix, #397). The clock must be unbounded.
        """
        handler = OverlayHandler({})
        mod = "polyhost.handler.active_window"
        first, second = self._win("Chess"), self._win("Maps")
        with patch(mod + "._monotonic", side_effect=clock), \
             patch(mod + ".app_name_for", side_effect=lambda w: w.getAppName()), \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + "._IS_MACOS", False):
            with patch(mod + ".pwc.getActiveWindow", return_value=first):
                for _ in range(8):
                    handler._decide_active_window(250, accept_msec)
            with patch(mod + ".pwc.getActiveWindow", return_value=second), \
                 self.assertLogs(handler.log, level="INFO") as captured:
                for ticks in range(1, 9):
                    handler._decide_active_window(250, accept_msec)
                    if any("Active App Changed: \"Maps\"" in line
                           for line in captured.output):
                        return ticks
        return None

    def test_a_SLOW_tick_accepts_the_switch_in_two_ticks(self):
        # 2.5 s per tick (measured on macOS): one tick passes the 1000 ms threshold.
        clock = itertools.count(0.0, 2.5)          # unbounded
        self.assertEqual(self._switches_after(lambda: next(clock)), 2)

    def test_the_faked_clock_does_NOT_leak_into_the_process(self):
        """⚠️ Patching the module's own `time.monotonic` alias must not reach other
        threads (Revix, #397)."""
        mod = "polyhost.handler.active_window"
        real = time.monotonic
        with patch(mod + "._monotonic", return_value=1.0):
            self.assertIs(time.monotonic, real, "the process clock was replaced")
            self.assertNotEqual(time.monotonic(), 1.0)

    def test_the_shipped_delay_accepts_after_500_ms_not_750(self):
        # 500 ms: the reset tick, then two 250 ms steps reach it (`>=`).
        from polyhost.core.window_timing import NEW_WINDOW_ACCEPT_TIME_MSEC
        self.assertEqual(self._switches_after(lambda: 100.0, NEW_WINDOW_ACCEPT_TIME_MSEC), 3)

    def test_the_NOMINAL_cycle_is_still_the_floor(self):
        # A faster caller keeps the nominal count: reset, then four 250 ms steps (`>=`).
        self.assertEqual(self._switches_after(lambda: 100.0), 5)


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TheMacOSTickSkipsTheAppleScriptQueryTest(unittest.TestCase):
    """The Accessibility early-out: is the same application still in front?

    `focused_app_pid()` replaces two `osascript` calls per tick with one AX read.
    ⚠️ A pid does not change on a retitle, so each condition below is required.
    """

    MAPPING = {
        "finder": {"overlay": "finder.png"},
        "google chrome": {"titles-contains": {"github": {"overlay": "gh.png"}}},
    }

    def _settled(self, app="finder", pid=4321):
        """A handler that already resolved `app`, as a settled board has."""
        handler = OverlayHandler(dict(self.MAPPING))
        win = MagicMock()
        win.getPID.return_value = pid
        handler.set_win(win, "", app.title())
        handler.app_name = app
        handler._macos_front = pid
        handler._macos_resolved = True
        return handler

    @staticmethod
    def _gate(handler, identity):
        mod = "polyhost.handler.active_window"
        with patch(mod + ".focused_app_pid", return_value=identity):
            return handler._macos_can_skip_tick()

    def test_an_UNCHANGED_front_app_skips_the_query(self):
        handler = self._settled()
        self.assertTrue(self._gate(handler, 4321))

    def test_a_CHANGED_front_app_spends_the_query(self):
        handler = self._settled()
        self.assertFalse(self._gate(handler, 9999))

    def test_an_entry_matching_on_TITLES_never_skips(self):
        # Chrome's overlay is keyed on `titles-contains`; a tab switch retitles only.
        handler = self._settled(app="google chrome")
        self.assertFalse(self._gate(handler, 4321))

    def test_an_UNRESOLVED_identity_spends_the_query(self):
        # ⚠️ Starvation: a changed identity clears the marker, which is set again only
        # after the accept timer matures, so the debounce ticks must keep querying.
        handler = self._settled()
        self.assertFalse(self._gate(handler, 9999))   # clears it
        self.assertFalse(self._gate(handler, 9999))   # still owed

    def test_it_never_asks_pywinctl_for_the_PID(self):
        # `window_pid` is another `osascript`; a cross-check would cost the saving.
        handler = self._settled()
        handler.win.getPID.reset_mock()
        self.assertTrue(self._gate(handler, 4321))
        handler.win.getPID.assert_not_called()

    def test_an_UNGRANTED_accessibility_read_spends_the_query(self):
        # None is never "unchanged": no grant behaves as before the detector.
        handler = self._settled()
        self.assertFalse(self._gate(handler, None))
        self.assertFalse(self._gate(handler, None))

    def test_NONE_stays_unskippable_even_after_a_resolve(self):
        # ⚠️ The `front is None` guard: None == None would read "unchanged" and,
        # without an Accessibility grant, skip every tick forever.
        handler = self._settled()
        self.assertFalse(self._gate(handler, None))   # stores None
        handler._macos_resolved = True                # the full path resolved
        self.assertFalse(self._gate(handler, None))

    def test_the_FIRST_tick_of_a_session_spends_the_query(self):
        handler = OverlayHandler(dict(self.MAPPING))
        self.assertFalse(self._gate(handler, 4321))

    def test_a_resolved_tick_ARMS_the_skip_for_the_next_one(self):
        # The window branch sets the marker where it commits to a window.
        handler = OverlayHandler(dict(self.MAPPING))
        win = MagicMock()
        win.title = ""
        win.getHandle.return_value = ("", "")
        win.getAppName.return_value = "Finder"
        mod = "polyhost.handler.active_window"
        with patch(mod + "._IS_MACOS", True), \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + ".app_name_for", return_value="Finder"), \
             patch(mod + ".focused_app_pid", return_value=4321), \
             patch(mod + ".pwc.getActiveWindow", return_value=win) as query:
            for _ in range(8):
                handler._decide_active_window(250, 1000)
        # Five ticks to accept (reset, then four 250 ms steps), then the rest skip.
        self.assertEqual(query.call_count, 5)

    def test_a_skipped_tick_does_NOT_call_getActiveWindow(self):
        handler = self._settled()
        mod = "polyhost.handler.active_window"
        with patch(mod + "._IS_MACOS", True), \
             patch(mod + ".focused_app_pid", return_value=4321), \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + ".pwc.getActiveWindow") as query:
            data, cmd = handler._decide_active_window(250, 1000)
        query.assert_not_called()
        self.assertIsNone(data)
        self.assertEqual(cmd, OverlayCommand.NONE)

    def test_OTHER_platforms_never_consult_it(self):
        handler = self._settled()
        mod = "polyhost.handler.active_window"
        with patch(mod + "._IS_MACOS", False), \
             patch(mod + ".focused_app_pid") as quartz, \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + ".pwc.getActiveWindow", return_value=None):
            handler._decide_active_window(250, 1000)
        quartz.assert_not_called()


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class LoggingTheWindowCostsNoExtraAppleScriptTest(unittest.TestCase):
    """⚠️ `log_win` must not re-read the window: on macOS each read is an
    `osascript`, and the caller already holds title and handle.
    """

    def test_the_tick_reads_title_and_handle_ONCE_each(self):
        # ⚠️ `title` is a PropertyMock so reads are counted; a plain attribute let a
        # re-read of `win.title` pass (Revix, #397).
        win = MagicMock()
        title = PropertyMock(return_value="Notes")
        type(win).title = title
        win.getHandle.return_value = ("Notes", "Notes")
        win.getAppName.return_value = "Notes"
        handler = OverlayHandler({})
        mod = "polyhost.handler.active_window"
        with patch(mod + "._IS_MACOS", False), \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + ".app_name_for", return_value="Notes"), \
             patch(mod + ".pwc.getActiveWindow", return_value=win):
            for _ in range(5):
                handler._decide_active_window(250, 1000)
        self.assertEqual(win.getHandle.call_count, 1, "handle read more than once")
        self.assertEqual(title.call_count, 1, "title read more than once")

    def test_the_title_is_logged_as_TEXT_not_as_a_bytes_repr(self):
        # `.encode('utf-8')` logged titles as `b'...'`.
        handler = OverlayHandler({})
        handler.win = MagicMock()
        with self.assertLogs(handler.log, level="INFO") as captured:
            handler.log_win("nxrunner", "NoMachine Software Update", ("", ""))
        self.assertIn('Title: "NoMachine Software Update"', captured.output[0])
        self.assertNotIn("b'", captured.output[0])


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TheFocusDetectorTest(unittest.TestCase):
    """`focused_app_pid()`: the one call a skipped macOS tick makes.

    ⚠️ Not the Quartz window list (misses an app with all windows minimized) and
    not `NSWorkspace.frontmostApplication` (stale off the main thread).
    """

    def _read(self, err=0, app=object(), pid_err=0, pid=4321, macos=True):
        mod = "polyhost.handler.active_window"
        api = (MagicMock(return_value="systemwide"),
               MagicMock(return_value=(err, app)),
               MagicMock(return_value=(pid_err, pid)))
        with patch(mod + "._IS_MACOS", macos), \
             patch(mod + "._ax_system_wide_api", return_value=api) as factory:
            return aw_focused_app_pid(), api, factory

    def test_it_answers_the_focused_application_pid(self):
        found, api, _ = self._read()
        self.assertEqual(found, 4321)
        api[1].assert_called_once_with("systemwide", _AX_FOCUSED_APPLICATION, None)

    def test_it_asks_for_the_FOCUSED_APPLICATION_not_a_window(self):
        # A window attribute would miss an app activated with every window minimized.
        self.assertEqual(_AX_FOCUSED_APPLICATION, "AXFocusedApplication")

    def test_an_AX_ERROR_answers_NOTHING(self):
        # -25211 is kAXErrorAPIDisabled: no Accessibility grant.
        self.assertIsNone(self._read(err=-25211, app=None)[0])

    def test_a_FAILED_pid_read_answers_NOTHING(self):
        self.assertIsNone(self._read(pid_err=-25200)[0])

    def test_pid_ZERO_answers_NOTHING(self):
        # 0 is never a real pid.
        self.assertIsNone(self._read(pid=0)[0])

    def test_OTHER_platforms_never_import_pyobjc(self):
        found, _, factory = self._read(macos=False)
        self.assertIsNone(found)
        factory.assert_not_called()

    def test_a_RAISING_read_answers_NOTHING(self):
        mod = "polyhost.handler.active_window"
        with patch(mod + "._IS_MACOS", True), \
             patch(mod + "._ax_system_wide_api",
                   side_effect=ImportError("no pyobjc")):
            self.assertIsNone(aw_focused_app_pid())

    def test_a_BROKEN_detector_says_so_ONCE(self):
        """⚠️ A broken detector must log once per process (Revix, #397).

        Otherwise a pyobjc upgrade silently brings back the multi-second switch lag.
        """
        mod = "polyhost.handler.active_window"
        with patch.object(aw_focused_app_pid, "warned_broken", False,
                          create=True), \
             patch(mod + "._IS_MACOS", True), \
             patch(mod + "._ax_system_wide_api",
                   side_effect=RuntimeError("AX gone")):
            with self.assertLogs("PolyHost", level="WARNING") as captured:
                for _ in range(3):
                    self.assertIsNone(aw_focused_app_pid())
        self.assertEqual(len(captured.output), 1, captured.output)
        self.assertIn("not a missing Accessibility grant", captured.output[0])

    def test_a_MISSING_grant_stays_quiet(self):
        # kAXErrorAPIDisabled (-25211) is normal without a grant; no warning.
        mod = "polyhost.handler.active_window"
        api = (MagicMock(return_value="sw"),
               MagicMock(return_value=(-25211, None)),
               MagicMock())
        with patch.object(aw_focused_app_pid, "warned_broken", False,
                          create=True), \
             patch(mod + "._IS_MACOS", True), \
             patch(mod + "._ax_system_wide_api", return_value=api):
            logger = logging.getLogger("PolyHost")
            with patch.object(logger, "warning") as warn:
                self.assertIsNone(aw_focused_app_pid())
        warn.assert_not_called()


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TheWindowlessBranchStillMatchesATemplateTest(unittest.TestCase):
    """An app pywinctl cannot see still gets its hand-made artwork.

    ⚠️ The windowless branch skipped the template path entirely, but VS Code's
    `os: macos:` branch has templates and no `title:`, so it never drew.
    """

    MOD = "polyhost.handler.active_window"

    def _tick(self, mapping, app=("Code", 909), times=1):
        # ⚠️ One tick by default: a second tick answers NONE and masks the decision.
        handler = OverlayHandler(mapping)
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=None), \
             patch(self.MOD + ".own_front_app", return_value=None), \
             patch(self.MOD + ".frontmost_app", return_value=app):
            for _ in range(times):
                out = handler._decide_active_window(10, 5)
        return handler, out

    def test_an_APP_NAME_only_entry_is_drawn(self):
        handler, (data, cmd) = self._tick({"code": {"overlay": "vscode.png"}})
        self.assertEqual(cmd, OverlayCommand.OFF_ON)
        self.assertIsNotNone(data)
        self.assertEqual(handler.current_entry["overlay"], "vscode.png")

    def test_a_TITLE_constrained_entry_is_NOT_drawn(self):
        # With no title the constraint cannot be tested, so it fails.
        handler, (data, cmd) = self._tick(
            {"code": {"overlay": "vscode.png", "title": ".* Visual Studio Code"}})
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        self.assertIsNone(data)
        self.assertIsNone(handler.current_entry)

    def test_an_app_with_NO_entry_still_disables_for_the_generic_path(self):
        handler, (data, cmd) = self._tick({"other": {"overlay": "x.png"}})
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        self.assertEqual(handler.focused_app()[0], "code")

    def test_the_matched_app_name_is_the_one_the_generic_path_asks_about(self):
        # "No template covers this app" and "draw a generic mark" must name the same app.
        handler, _ = self._tick({"code": {"overlay": "vscode.png"}})
        self.assertEqual(handler.app_name, "code")

    def test_force_resend_RESENDS_a_windowless_app_template(self):
        """⚠️ `force_resend()` must forget the windowless app too.

        Otherwise after a reconnect with the same windowless app focused the branch
        is skipped and the template is never resent (Greptile P1, #397).
        """
        handler, (data, cmd) = self._tick({"code": {"overlay": "vscode.png"}})
        self.assertEqual(cmd, OverlayCommand.OFF_ON)
        handler.force_resend()
        mod = self.MOD
        with patch(mod + ".pwc.getActiveWindow", return_value=None), \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + ".frontmost_app", return_value=("Code", 909)):
            again, cmd_again = handler._decide_active_window(250, 1000)
        self.assertEqual(cmd_again, OverlayCommand.OFF_ON,
                         "the resend never reached the windowless app")
        self.assertIsNotNone(again)

    def test_a_match_with_NOTHING_to_draw_does_not_keep_the_last_app_up(self):
        # As in the window branch, `last_entry` is dropped so returning is a full OFF_ON.
        handler, (data, cmd) = self._tick({"code": {"remote": "1.2.3.4"}})
        self.assertIsNone(data)
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        self.assertIsNone(handler.last_entry)

    def _real_mapping_tick(self, os_type):
        """The reported case, end to end, on the shipped mapping.

        ⚠️ The handler supplies the OS (`_active_os`), which picks the branch of
        `code:`, so a matcher-level probe is not enough.
        """
        import yaml
        # ⚠️ String target: CodeQL `py/import-and-import-from`.
        mod = "polyhost.handler.active_window"
        with open("polyhost/res/overlay-mapping.poly.yaml", encoding="utf-8") as fh:
            handler = OverlayHandler(yaml.safe_load(fh))
        with patch(mod + ".pwc.getActiveWindow", return_value=None), \
             patch(mod + ".own_front_app", return_value=None), \
             patch(mod + ".frontmost_app", return_value=("Code", 909)), \
             patch(mod + ".OverlayHandler._active_os", lambda s: os_type):
            data, cmd = handler._decide_active_window(250, 1000)
        return handler, data, cmd

    def test_VS_CODE_gets_its_mac_templates_with_no_window(self):
        from polyhost.device.command_ids import OsType
        handler, data, cmd = self._real_mapping_tick(OsType.MACOS)
        self.assertEqual(cmd, OverlayCommand.OFF_ON)
        self.assertIsNotNone(data, "the reported failure: nothing drawn for 'code'")
        self.assertTrue(
            any("vscode_mac_template" in f for f in handler.current_entry["overlay"]),
            handler.current_entry.get("overlay"))

    def test_VS_CODE_on_LINUX_still_needs_its_title(self):
        # The `linux:` branch declares a title, so with no window it must not fire.
        from polyhost.device.command_ids import OsType
        handler, data, cmd = self._real_mapping_tick(OsType.LINUX)
        self.assertEqual(cmd, OverlayCommand.DISABLE)
        self.assertIsNone(data)
        self.assertIsNone(handler.current_entry)


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TheSkipMustNotSWALLOWAForcedRefreshTest(unittest.TestCase):
    """⚠️ Every reset that forces a re-match must disarm the skip.

    `force_resend()` (after a reconnect) and `invalidate_window_cache()` (SPA
    navigation) ask for a re-match; the skip returned first and left the keyboard
    blank (Greptile P1 and CodeRabbit, #397).
    """

    MOD = "polyhost.handler.active_window"

    def _settled_on_finder(self):
        handler = OverlayHandler({})
        win = MagicMock()
        handler.set_win(win, "", "Finder")
        handler.app_name = "finder"
        handler._macos_front = 4321
        handler._macos_resolved = True
        return handler

    def _ticks_the_query(self, handler):
        """Did the next tick reach `pwc.getActiveWindow()`?"""
        with patch(self.MOD + "._IS_MACOS", True), \
             patch(self.MOD + ".focused_app_pid", return_value=4321), \
             patch(self.MOD + ".own_front_app", return_value=None), \
             patch(self.MOD + ".pwc.getActiveWindow", return_value=None) as query:
            handler._decide_active_window(250, 1000)
        return query.called

    def test_the_skip_is_armed_to_begin_with(self):
        # Premise of the two tests below.
        self.assertFalse(self._ticks_the_query(self._settled_on_finder()))

    def test_force_resend_disarms_it(self):
        handler = self._settled_on_finder()
        handler.force_resend()
        self.assertTrue(self._ticks_the_query(handler),
                        "the OFF_ON force_resend asked for never ran")

    def test_invalidate_window_cache_disarms_it(self):
        handler = self._settled_on_finder()
        handler.invalidate_window_cache()
        self.assertTrue(self._ticks_the_query(handler),
                        "the new URL was never re-matched")


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class AWindowlessAppNeverArmsTheSkipTest(unittest.TestCase):
    """⚠️ A pid does not change when an app gains a window.

    If the windowless branch armed the skip, the new window was never seen
    (Greptile P1, #397).
    """

    MOD = "polyhost.handler.active_window"

    def test_a_window_APPEARING_is_noticed(self):
        handler = OverlayHandler({})
        win = MagicMock()
        win.title = "main.py"
        win.getHandle.return_value = ("Code", "main.py")
        win.getAppName.return_value = "Code"
        with patch(self.MOD + "._IS_MACOS", True), \
             patch(self.MOD + ".focused_app_pid", return_value=909), \
             patch(self.MOD + ".own_front_app", return_value=None), \
             patch(self.MOD + ".frontmost_app", return_value=("Code", 909)), \
             patch(self.MOD + ".app_name_for", return_value="Code"):
            with patch(self.MOD + ".pwc.getActiveWindow", return_value=None):
                handler._decide_active_window(250, 1000)
            self.assertEqual(handler.focused_app()[0], "code")
            # Same app, same pid, and now it has a window.
            with patch(self.MOD + ".pwc.getActiveWindow", return_value=win) as query:
                for _ in range(8):
                    handler._decide_active_window(250, 1000)
        self.assertTrue(query.called, "the window was never looked for again")
        self.assertEqual(handler.title, "main.py")


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class PolyHostsOwnWindowArmsTheSkipTest(unittest.TestCase):
    """A PolyHost window in front must arm the skip: otherwise every tick ran
    `own_front_app()` on the Qt main thread and the Settings dialog stuttered."""

    MOD = "polyhost.handler.active_window"

    def _tick(self, handler, focused, own):
        with patch(self.MOD + "._IS_MACOS", True), \
             patch(self.MOD + ".focused_app_pid", return_value=focused), \
             patch(self.MOD + ".own_front_app", return_value=own) as own_query, \
             patch(self.MOD + ".frontmost_app", return_value=("Finder", 77)), \
             patch(self.MOD + ".pwc.getActiveWindow", return_value=None):
            handler._decide_active_window(250, 1000)
        return own_query.called

    def test_the_own_window_is_queried_once_then_skipped(self):
        handler = OverlayHandler({})
        self.assertTrue(self._tick(handler, 4242, ("polyhost", 4242)))
        self.assertEqual(handler.focused_app()[0], "polyhost")
        for _ in range(5):
            self.assertFalse(self._tick(handler, 4242, ("polyhost", 4242)),
                             "the own window was queried again on an unchanged focus")

    def test_a_pid_that_moved_between_the_two_reads_does_not_arm_the_skip(self):
        # The AX read saw 77; own_front_app() answered for PolyHost's 4242.
        handler = OverlayHandler({})
        self._tick(handler, 77, ("polyhost", 4242))
        self.assertTrue(self._tick(handler, 77, ("polyhost", 4242)))

    def test_another_app_taking_the_focus_is_queried_again(self):
        handler = OverlayHandler({})
        self._tick(handler, 4242, ("polyhost", 4242))
        self._tick(handler, 4242, ("polyhost", 4242))
        self.assertTrue(self._tick(handler, 77, None))


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class AWindowTitleCannotSPLITALogRecordTest(unittest.TestCase):
    """⚠️ A window title is attacker-influenceable: a web page picks it.

    A newline in a title must not forge a log line (Greptile P2, #397); ordinary
    Unicode stays readable and only control characters are escaped.
    """

    def test_a_NEWLINE_in_a_title_does_not_start_a_new_line(self):
        handler = OverlayHandler({})
        handler.win = MagicMock()
        with self.assertLogs(handler.log, level="INFO") as captured:
            handler.log_win("evil", "real title\nINFO    forged line", ("", ""))
        self.assertEqual(len(captured.output), 1)
        self.assertNotIn("\n", captured.output[0])
        self.assertIn("\\n", captured.output[0])

    def test_a_CARRIAGE_RETURN_and_a_TAB_are_escaped_too(self):
        handler = OverlayHandler({})
        handler.win = MagicMock()
        with self.assertLogs(handler.log, level="INFO") as captured:
            handler.log_win("app", "a\rb\tc", 1)
        self.assertIn("a\\rb\\tc", captured.output[0])

    def test_UNICODE_SPACES_survive(self):
        """⚠️ `str.isprintable()` is False for NBSP, en-space and U+3000, which
        appear in ordinary titles and cannot split a record (Revix, #397)."""
        handler = OverlayHandler({})
        handler.win = MagicMock()
        with self.assertLogs(handler.log, level="INFO") as captured:
            handler.log_win("app", "Fichier\u00a0: a\u3000b c\u2002d", 1)
        self.assertIn("Fichier\u00a0: a\u3000b c\u2002d", captured.output[0])

    def test_a_BIDI_OVERRIDE_is_escaped(self):
        # Category Cf can also make a log line read as something it is not.
        handler = OverlayHandler({})
        handler.win = MagicMock()
        with self.assertLogs(handler.log, level="INFO") as captured:
            handler.log_win("app", "safe\u202egnp.exe", 1)
        self.assertNotIn("\u202e", captured.output[0])
        self.assertIn("\\u202e", captured.output[0])

    def test_ORDINARY_unicode_stays_readable(self):
        # `.encode('utf-8')` mangled non-ASCII titles into \xNN escapes.
        handler = OverlayHandler({})
        handler.win = MagicMock()
        with self.assertLogs(handler.log, level="INFO") as captured:
            handler.log_win("app", "Dokument – Übersicht 日本語", 1)
        self.assertIn("Dokument – Übersicht 日本語", captured.output[0])


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class AWindowlessAppMustNotInheritTheLastURLTest(unittest.TestCase):
    """⚠️ `set_win()` must clear `current_url`, which `try_to_match_window` reads.

    Otherwise a windowless app matched the previous tab's `urls-contains` branch
    (Revix, #397). Unlike the other tests, this one starts from a dirty handler.
    """

    MOD = "polyhost.handler.active_window"

    MAPPING = {
        # Shaped like the shipped browser entries.
        "photos": {"overlay": "photos.png",
                   "urls-contains": {"mail.google.com": {"overlay": "gmail.png"}}},
    }

    def test_a_STALE_url_does_not_pick_a_web_app_overlay(self):
        handler = OverlayHandler(dict(self.MAPPING))
        handler.current_url = "https://mail.google.com/u/0"
        with patch(self.MOD + ".pwc.getActiveWindow", return_value=None), \
             patch(self.MOD + ".own_front_app", return_value=None), \
             patch(self.MOD + ".frontmost_app", return_value=("Photos", 11)):
            handler._decide_active_window(250, 1000)
        self.assertIsNone(handler.current_url,
                          "the last window's tab outlived its window")
        self.assertEqual(handler.current_entry["overlay"], "photos.png",
                         "Gmail's overlay was drawn for Photos")


@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class TheShippedMappingResolvesWindowlessAppsTest(unittest.TestCase):
    """The regression guard, against the shipped mapping.

    ⚠️ It is here, not in `matcher_test.py`, because building the annotated
    mapping imports pywinctl, and that file must run headless (Greptile P1, #397).
    """

    @classmethod
    def setUpClass(cls):
        import yaml
        with open("polyhost/res/overlay-mapping.poly.yaml", encoding="utf-8") as fh:
            cls.handler = OverlayHandler(yaml.safe_load(fh))

    def _match(self, app, title=None, title_known=False, os_name="MACOS", url=None):
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        key = mapping_key(app, self.handler.mapping)
        self.assertIsNotNone(key, f"{app} has no mapping key")
        return find_matching_entry(title, self.handler.mapping[key], url,
                                   OsType[os_name], title_known=title_known)

    def test_VS_CODE_resolves_its_mac_templates_with_no_window(self):
        got = self._match("code")
        self.assertIsNotNone(got, "the reported failure: no template for 'code'")
        self.assertTrue(any("vscode_mac_template" in f for f in got["overlay"]),
                        got.get("overlay"))

    def test_MUSIC_apps_get_their_platform_set(self):
        cases = {
            "fl64": "flstudio_template", "fl studio 2025": "flstudio_template",
            "ableton live 12 suite": "ableton_template",
            "ableton live 12 lite": "ableton_template",
            "reaper": "reaper_template",
            "musescore4": "musescore_template",
            "musescore studio": "musescore_template",
        }
        for app, stem in cases.items():
            for os_name, suffix in (("WINDOWS", ""), ("MACOS", "_mac")):
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="song", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn(f"{stem}{suffix}.mods.png", got["overlay"])

    def test_SAFARI_routes_web_apps_over_its_own_set(self):
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        entry = self.handler.mapping[mapping_key("safari", self.handler.mapping)]
        for title, url, site in (
                ("Pull requests", "https://github.com/thpoll83/PolyKybdHost/pulls", "github_template_mac"),
                ("Notion", None, "notion_template_mac"),
                ("Apple", "https://www.apple.com/", None)):
            with self.subTest(url=url, title=title):
                got = find_matching_entry(title, entry, url, OsType.MACOS, title_known=True)
                self.assertIsNotNone(got)
                files = [str(f) for f in got["overlay"]]
                self.assertTrue(any("safari_template_mac.mods.png" in f for f in files), files)
                if site:
                    self.assertTrue(any(f"{site}.mods.png" in f for f in files), files)

    def test_GOOGLE_web_apps_get_their_sets_by_url_and_title(self):
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        entry = self.handler.mapping[mapping_key("chrome", self.handler.mapping)]
        for url, title, stem in (
                ("https://docs.google.com/spreadsheets/d/x/edit", "Budget - Google Sheets", "googlesheets_template"),
                ("https://docs.google.com/presentation/d/x/edit", "Deck - Google Slides", "googleslides_template"),
                ("https://mail.google.com/mail/u/0/#inbox", "Inbox (3) - me@example.org - Gmail", "gmail_template"),
                ("https://calendar.google.com/calendar/r", "Google Calendar - Week of 19 October", "googlecalendar_template"),
                ("https://keep.google.com/u/0/#home", "Google Keep", "googlekeep_template")):
            for os_name, suffix in (("WINDOWS", ""), ("LINUX", ""), ("MACOS", "_mac")):
                for u in (url, None):
                    with self.subTest(stem=stem, os=os_name, url=u):
                        got = find_matching_entry(title, entry, u, OsType[os_name], title_known=True)
                        self.assertIsNotNone(got)
                        self.assertIn(f"{stem}{suffix}.mods.png",
                                      [str(f) for f in got["overlay"]])

    def test_a_page_that_only_names_GOOGLE_KEEP_keeps_the_browser_set(self):
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        entry = self.handler.mapping[mapping_key("chrome", self.handler.mapping)]
        title = "Keyboard shortcuts for Google Keep - Computer - Google Keep Help"
        for os_name, suffix in (("WINDOWS", ""), ("LINUX", ""), ("MACOS", "_mac")):
            with self.subTest(os=os_name):
                got = find_matching_entry(title, entry, None, OsType[os_name], title_known=True)
                self.assertIsNotNone(got)
                files = [str(f) for f in got["overlay"]]
                self.assertIn(f"chrome_template{suffix}.mods.png", files)
                self.assertFalse(any("googlekeep" in f for f in files), files)
            # A URL that only mentions the Keep host (a search for it) is not Keep.
            with self.subTest(os=os_name, url="search"):
                got = find_matching_entry("keep.google.com - Google Search", entry,
                                          "https://www.google.com/search?q=keep.google.com",
                                          OsType[os_name], title_known=True)
                files = [str(f) for f in got["overlay"]]
                self.assertIn(f"chrome_template{suffix}.mods.png", files)
                self.assertFalse(any("googlekeep" in f for f in files), files)

    def test_MEDIA_CREATIVE_and_DEV_apps_get_their_platform_set(self):
        for app, os_name, title, stem in (
                ("vlc", "WINDOWS", "VLC media player", "vlc_template"),
                ("vlc", "LINUX", "VLC media player", "vlc_template"),
                ("vlc", "MACOS", "VLC media player", "vlc_template_mac"),
                ("spotify", "WINDOWS", "Spotify", "spotify_template"),
                ("spotify", "MACOS", "Spotify", "spotify_template_mac"),
                ("lightroom", "WINDOWS", "Catalog - Adobe Photoshop Lightroom Classic - Library", "lightroom_template"),
                ("adobe lightroom classic", "MACOS", "Lightroom Classic", "lightroom_template_mac"),
                ("indesign", "WINDOWS", "Untitled-1 @ 50%", "indesign_template"),
                ("adobe indesign 2026", "MACOS", "Untitled-1 @ 50%", "indesign_template_mac"),
                ("designer", "WINDOWS", "Affinity Designer 2", "affinity_designer_template"),
                ("affinity photo 2", "MACOS", "Affinity Photo 2", "affinity_photo_template_mac"),
                ("publisher", "WINDOWS", "Affinity Publisher 2", "affinity_publisher_template"),
                ("affinity", "WINDOWS", "Affinity", "affinity_template"),
                ("postman", "LINUX", "Postman", "postman_template"),
                ("postman", "MACOS", "Postman", "postman_template_mac"),
                ("dbeaver", "WINDOWS", "DBeaver 26.2.3", "dbeaver_template"),
                ("dbeaver", "LINUX", "DBeaver 26.2.3", "dbeaver_template_linux"),
                ("dbeaver", "MACOS", "DBeaver 26.2.3", "dbeaver_template_mac"),
                ("eclipse", "WINDOWS", "ws - app/src/Main.java - Eclipse IDE", "eclipse_template"),
                ("eclipse", "LINUX", "ws - app/src/Main.java - Eclipse IDE", "eclipse_template_linux"),
                ("eclipse", "MACOS", "ws - app/src/Main.java - Eclipse IDE", "eclipse_template_mac"),
                ("githubdesktop", "WINDOWS", "GitHub Desktop", "githubdesktop_template"),
                ("github desktop", "MACOS", "GitHub Desktop", "githubdesktop_template_mac"),
                ("gitkraken", "WINDOWS", "GitKraken Desktop", "gitkraken_template"),
                ("gitkraken", "LINUX", "GitKraken Desktop", "gitkraken_template"),
                ("gitkraken", "MACOS", "GitKraken Desktop", "gitkraken_template_mac"),
                ("sourcetree", "WINDOWS", "Sourcetree", "sourcetree_template"),
                ("sourcetree", "MACOS", "Sourcetree", "sourcetree_template_mac")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title=title, title_known=True, os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])
        # X11 reports DBeaver's bundled JVM as `java`, which the JetBrains entry
        # also uses; the title routes it.
        got = self._match("java", title="DBeaver 26.2.3 - <postgres> Script",
                          title_known=True, os_name="LINUX")
        self.assertIn("dbeaver_template_linux.mods.png", got["overlay"])
        got = self._match("java", title="proj – main.py", title_known=True, os_name="LINUX")
        self.assertIn("jetbrains_linux_template.mods.png", got["overlay"])
        # The cloud Lightroom app reports `lightroom` too; the title gate keeps
        # Classic's set off it.
        self.assertIsNone(self._match("lightroom", title="Adobe Lightroom",
                                      title_known=True, os_name="WINDOWS"))

    def test_GHIDRA_CODEBROWSER_gets_its_set_under_every_jvm_name(self):
        title = "CodeBrowser: crackme:/crackme.exe"
        for app, os_name, stem in (
                ("javaw", "WINDOWS", "ghidra_template"),
                ("java", "WINDOWS", "ghidra_template"),
                ("java", "LINUX", "ghidra_template"),
                ("java", "LINUX_GNOME", "ghidra_template"),
                ("java", "LINUX_KDE", "ghidra_template"),
                ("java", "MACOS", "ghidra_template_mac"),
                ("ghidra-ghidra", "LINUX_GNOME", "ghidra_template"),
                ("ghidra-ghidra", "LINUX_KDE", "ghidra_template"),
                ("ghidra", "MACOS", "ghidra_template_mac")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title=title, title_known=True, os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])
        # A second CodeBrowser instance carries its number in the title.
        got = self._match("javaw", title="CodeBrowser(2): crackme:/crackme.exe",
                          title_known=True, os_name="WINDOWS")
        self.assertIn("ghidra_template.mods.png", got["overlay"])
        # The project window gets nothing, and the java routes are unchanged.
        for app in ("javaw", "ghidra-ghidra"):
            self.assertIsNone(self._match(app, title="Ghidra: crackme",
                                          title_known=True, os_name="WINDOWS"))
        got = self._match("java", title="proj – main.py", title_known=True, os_name="LINUX")
        self.assertIn("jetbrains_linux_template.mods.png", got["overlay"])
        got = self._match("java", title="proj – main.py", title_known=True, os_name="MACOS")
        self.assertIn("jetbrains_mac_template.mods.png", got["overlay"])
        got = self._match("java", title="DBeaver 26.2.3 - <postgres> Script",
                          title_known=True, os_name="LINUX")
        self.assertIn("dbeaver_template_linux.mods.png", got["overlay"])

    def test_M365_COPILOT_gets_its_own_set_not_the_consumer_one(self):
        got = self._match("m365copilot", title="Microsoft 365 Copilot",
                          title_known=True, os_name="WINDOWS")
        self.assertIsNotNone(got)
        self.assertIn("m365copilot_template.mods.png", got["overlay"])
        self.assertNotIn("copilot_template.mods.png", got["overlay"])

    def test_WEBEX_app_and_meetings_get_their_sets(self):
        for app, os_name, stem in (
                ("ciscocollabhost", "WINDOWS", "webex_template"),
                ("ciscocollabhost", "LINUX", "webex_template"),
                ("webex", "MACOS", "webex_template_mac"),
                ("atmgr", "WINDOWS", "webex_meetings_template"),
                ("cisco webex meetings", "MACOS", "webex_meetings_template_mac")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="Webex", title_known=True, os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_GOOGLE_MEET_gets_its_set_in_a_browser(self):
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        for browser in ("chrome", "firefox"):
            entry = self.handler.mapping[mapping_key(browser, self.handler.mapping)]
            for os_name, suffix in (("WINDOWS", ""), ("LINUX", ""), ("MACOS", "_mac")):
                for title, url in (
                        ("Meet - abc-defg-hij", "https://meet.google.com/abc-defg-hij"),
                        ("Google Meet", None),
                        ("Meet - abc-defg-hij - Google Chrome", None)):
                    with self.subTest(browser=browser, os=os_name, url=url):
                        got = find_matching_entry(title, entry, url, OsType[os_name],
                                                  title_known=True)
                        self.assertIsNotNone(got)
                        self.assertIn(f"meet_template{suffix}.mods.png", got["overlay"])
                with self.subTest(browser=browser, os=os_name, title="Meet up"):
                    got = find_matching_entry("Meet up with Sam - Google Chrome", entry, None,
                                              OsType[os_name], title_known=True)
                    self.assertNotIn(f"meet_template{suffix}.mods.png",
                                     [str(f) for f in (got or {}).get("overlay", [])])

    def test_CANVA_routes_only_the_design_editor(self):
        """The Canva set is for /design/<id>/edit only; other pages keep the
        browser set so the tool letters do not cover their keys."""
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        editor = ("https://www.canva.com/design/DAF1a2b3c4d/edit",
                  "https://www.canva.com/design/DAF1a2b3c4d/edit?utm=1",
                  "https://canva.com/design/DAF1a2b3c4d/edit#page-2")
        other = ("https://www.canva.com/design/DAF1a2b3c4d/view",
                 "https://www.canva.com/design/DAF1a2b3c4d/watch",
                 "https://www.canva.com/design/DAF1a2b3c4d/editor-notes",
                 "https://www.canva.com/",
                 "https://www.canva.com/help/keyboard-shortcuts/")
        for browser in ("chrome", "firefox"):
            entry = self.handler.mapping[mapping_key(browser, self.handler.mapping)]
            for os_name, suffix in (("WINDOWS", ""), ("MACOS", "_mac")):
                for url in editor + other:
                    with self.subTest(browser=browser, os=os_name, url=url):
                        got = find_matching_entry("Design - Canva", entry, url,
                                                  OsType[os_name], title_known=True)
                        files = [str(f) for f in got["overlay"]]
                        self.assertEqual(f"canva_template{suffix}.mods.png" in files,
                                         url in editor, files)

    def test_SOCIAL_sites_route_by_host(self):
        """WhatsApp Web, X and Mastodon route by host; each `url:` gate must name
        the host because the needles also match other URLs."""
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        routed = (
            ("https://web.whatsapp.com/", "whatsapp_web_template", "whatsapp_web_template_mac"),
            ("https://x.com/home", "x_template", "x_template_mac"),
            ("https://x.com/someone/status/1", "x_template", "x_template_mac"),
            ("https://mastodon.social/home", "mastodon_template", "mastodon_template_mac"),
            ("https://hachyderm.io/@someone/1", "mastodon_template", "mastodon_template_mac"),
            ("https://mstdn.jp/explore", "mastodon_template", "mastodon_template_mac"),
            # Query text naming another site's host must not claim the route.
            ("https://x.com/search?q=github.com", "x_template", "x_template_mac"),
            ("https://web.whatsapp.com/?ref=notion.so", "whatsapp_web_template",
             "whatsapp_web_template_mac"),
            ("https://mastodon.social/tags/miro.com", "mastodon_template", "mastodon_template_mac"),
        )
        other = ("https://www.max.com/",
                 "https://www.dropbox.com/home",
                 "https://pro.x.com/",
                 "https://www.whatsapp.com/download",
                 "https://mastodon.example.org/home",
                 "https://www.google.com/search?q=mastodon.social")
        for browser in ("chrome", "firefox"):
            entry = self.handler.mapping[mapping_key(browser, self.handler.mapping)]
            for os_name, index in (("WINDOWS", 1), ("MACOS", 2)):
                for case in routed:
                    with self.subTest(browser=browser, os=os_name, url=case[0]):
                        got = find_matching_entry("x", entry, case[0], OsType[os_name],
                                                  title_known=True)
                        self.assertIn(f"{case[index]}.mods.png",
                                      [str(f) for f in got["overlay"]])
                for url in other:
                    with self.subTest(browser=browser, os=os_name, url=url):
                        got = find_matching_entry("x", entry, url, OsType[os_name],
                                                  title_known=True)
                        files = [str(f) for f in got["overlay"]]
                        self.assertFalse(any(f.startswith(s) for f in files for s in
                                             ("whatsapp_", "x_template", "mastodon_")), files)

    def test_STREAMING_players_route_only_on_player_pages(self):
        """Netflix, Twitch, Prime Video and Disney+ add the player set on player
        pages only."""
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        player = (
            ("https://www.netflix.com/watch/80100172?trackId=1", "netflix"),
            ("https://www.twitch.tv/somestreamer", "twitch"),
            ("https://www.twitch.tv/videos/2283491234", "twitch"),
            ("https://www.twitch.tv/somestreamer/clip/FunnyClipSlug-abc", "twitch"),
            ("https://clips.twitch.tv/FunnyClipSlug-abc", "twitch"),
            ("https://www.primevideo.com/detail/0ABCDEF/ref=atv_hm", "primevideo"),
            ("https://www.primevideo.com/region/eu/detail/0ABCDEF/", "primevideo"),
            ("https://www.primevideo.com/-/fr/detail/0ABCDEF/", "primevideo"),
            ("https://www.primevideo.com/-/pt_BR/region/na/detail/0ABCDEF/", "primevideo"),
            ("https://www.amazon.com/gp/video/detail/B0ABCDEF/", "primevideo"),
            ("https://www.amazon.de/gp/video/detail/B0ABCDEF/", "primevideo"),
            ("https://www.disneyplus.com/play/8f6e2a1c-1234", "disneyplus"),
            ("https://www.disneyplus.com/en-gb/play/8f6e2a1c-1234", "disneyplus"),
            ("https://www.disneyplus.com/video/8f6e2a1c-1234", "disneyplus"),
            # Query text naming another site's host must not claim the route.
            ("https://www.twitch.tv/somestreamer?ref=github.com", "twitch"),
            ("https://www.netflix.com/watch/1?trackId=miro.com", "netflix"),
        )
        other = ("https://www.netflix.com/browse",
                 "https://www.twitch.tv/",
                 "https://www.twitch.tv/directory",
                 "https://www.twitch.tv/directory/category/chess",
                 "https://www.twitch.tv/settings/profile",
                 "https://www.twitch.tv/moderator",
                 "https://www.twitch.tv/somestreamer/videos",
                 "https://www.primevideo.com/storefront/home",
                 "https://www.primevideo.com/-/fr/storefront",
                 "https://www.amazon.com/dp/B0ABCDEF",
                 "https://www.disneyplus.com/home",
                 "https://www.google.com/search?q=netflix.com/watch/1")
        for browser in ("chrome", "firefox"):
            entry = self.handler.mapping[mapping_key(browser, self.handler.mapping)]
            for os_name in ("WINDOWS", "MACOS"):
                for url, site in player:
                    with self.subTest(browser=browser, os=os_name, url=url):
                        got = find_matching_entry("x", entry, url, OsType[os_name],
                                                  title_known=True)
                        files = [str(f) for f in got["overlay"]]
                        self.assertIn("streaming_player_template.mods.png", files)
                        self.assertIn(f"{site}_template.mods.png", files)
                for url in other:
                    with self.subTest(browser=browser, os=os_name, url=url):
                        got = find_matching_entry("x", entry, url, OsType[os_name],
                                                  title_known=True)
                        files = [str(f) for f in got["overlay"]]
                        self.assertNotIn("streaming_player_template.mods.png", files)

    def test_JUPYTER_and_WEB_TOOLS_route_by_gated_url_and_title(self):
        from polyhost.device.command_ids import OsType
        from polyhost.handler.common import find_matching_entry, mapping_key
        cases = (
            ("http://localhost:8888/lab/tree/a.ipynb", "a.ipynb - JupyterLab - Google Chrome", "jupyter_template"),
            ("https://hub.example.org/user/sam/notebooks/a.ipynb", "a - Jupyter Notebook", "jupyter_template"),
            ("https://app.diagrams.net/#G1x", "Untitled Diagram - draw.io", "drawio_template"),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "Song - YouTube", "youtube_template"),
            ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", None, "youtube_template"),
            ("https://www.youtube.com/live/abc123", None, "youtube_template"),
            ("https://excalidraw.com/", "Excalidraw | Hand-drawn look", "excalidraw_template"),
            ("https://www.photopea.com/", "Photopea | Online Photo Editor", "photopea_template"),
            ("https://www.photopea.com/#%7B%22files%22%3A%5B%5D%7D", None, "photopea_template"),
            ("https://trello.com/b/AbC123/roadmap", "Roadmap | Trello", "trello_template"),
            ("https://trello.com/c/XyZ789/12-fix-login", None, "trello_template"),
            ("https://linear.app/acme/issue/ENG-1", None, "linear_template"),
            ("https://www.figma.com/design/abc123/Landing", "Landing – Figma", "figma_web_template"),
            ("https://www.figma.com/proto/abc123/Landing", "Landing – Figma - Google Chrome", "figma_web_template"),
            ("https://www.overleaf.com/project/abc", "Paper - Overleaf, Online LaTeX Editor", "overleaf_template"),
            ("https://www.overleaf.com/project/abc", "Paper - Online LaTeX Editor Overleaf", "overleaf_template"))
        for browser in ("chrome", "firefox"):
            entry = self.handler.mapping[mapping_key(browser, self.handler.mapping)]
            for os_name, suffix in (("WINDOWS", ""), ("MACOS", "_mac")):
                for url, title, stem in cases:
                    for u, t in ((url, title or "x"), (None, title)):
                        if t is None:
                            continue
                        with self.subTest(browser=browser, os=os_name, url=u, title=t):
                            got = find_matching_entry(t, entry, u, OsType[os_name], title_known=True)
                            self.assertIn(f"{stem}{suffix}.mods.png",
                                          [str(f) for f in got["overlay"]])
                # The gates keep a search page or a repository tree off these sets.
                # A page that only mentions Jupyter in its title is not Jupyter.
                with self.subTest(browser=browser, os=os_name, title="docs"):
                    got = find_matching_entry("JupyterLab Documentation - Google Chrome", entry, None,
                                              OsType[os_name], title_known=True)
                    self.assertFalse(any("jupyter_" in str(f) for f in got["overlay"]))
                # Without a URL, only a title ending in "| Trello" selects Trello.
                with self.subTest(browser=browser, os=os_name, title="trello suffix"):
                    got = find_matching_entry("Roadmap | Trello - Google Chrome", entry, None,
                                              OsType[os_name], title_known=True)
                    self.assertIn(f"trello_template{suffix}.mods.png",
                                  [str(f) for f in got["overlay"]])
                with self.subTest(browser=browser, os=os_name, title="trello mention"):
                    got = find_matching_entry("Trello vs Jira - Google Search", entry, None,
                                              OsType[os_name], title_known=True)
                    self.assertFalse(any("trello_" in str(f) for f in got["overlay"]))
                for url in ("https://www.google.com/search?q=draw.io",
                            # YouTube Music loads its own set, not the player's.
                            "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
                            "https://www.youtube.com/",
                            "https://www.youtube.com/results?search_query=keyboard",
                            "https://www.google.com/search?q=youtube.com",
                            "https://trello.com/",
                            "https://www.atlassian.com/software/trello",
                            "https://www.google.com/search?q=linear.app",
                            "https://www.figma.com/board/abc123/Retro",
                            "https://help.figma.com/hc/en-us",
                            "https://github.com/o/r/tree/main",
                            "https://www.photopea.com/learn/workspace",
                            "https://www.google.com/search?q=photopea.com"):
                    with self.subTest(browser=browser, os=os_name, url=url):
                        got = find_matching_entry("x", entry, url, OsType[os_name], title_known=True)
                        files = [str(f) for f in got["overlay"]]
                        self.assertFalse(any(s in f for f in files for s in
                                             ("drawio_", "linear_", "jupyter_", "figma_",
                                              "youtube_template", "photopea_",
                                              "trello_")), files)
                # Photopea's learn pages are titled "Photopea - <topic>".
                with self.subTest(browser=browser, os=os_name, title="photopea learn"):
                    got = find_matching_entry("Photopea - Workspace - Google Chrome", entry, None,
                                              OsType[os_name], title_known=True)
                    self.assertFalse(any("photopea_" in str(f) for f in got["overlay"]))

    def test_PDF_SCIENCE_and_DESKTOP_tools_get_their_platform_set(self):
        for app, os_name, stem in (
                ("acrobat", "WINDOWS", "acrobat_template"),
                ("acrord32", "WINDOWS", "acrobat_template"),
                ("adobe acrobat reader", "MACOS", "acrobat_template_mac"),
                ("sumatrapdf", "WINDOWS", "sumatrapdf_template"),
                ("okular", "LINUX", "okular_template"),
                ("org.kde.okular", "LINUX", "okular_template"),
                ("rstudio", "LINUX", "rstudio_template"),
                ("rstudio", "MACOS", "rstudio_template_mac"),
                ("matlab", "WINDOWS", "matlab_template"),
                ("matlab_r2026b", "MACOS", "matlab_template_mac"),
                ("jupyterlab", "WINDOWS", "jupyter_template"),
                ("drawio", "LINUX", "drawio_template"),
                # draw.io.exe, cut at its first dot as the Windows path does.
                ("draw.io.exe".split(".")[0], "WINDOWS", "drawio_template"),
                ("draw.io", "MACOS", "drawio_template_mac"),
                ("linear", "WINDOWS", "linear_template")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="x", title_known=True, os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_WIRESHARK_gets_its_platform_set(self):
        for app, os_name, stem in (
                ("wireshark", "WINDOWS", "wireshark_template"),
                ("wireshark", "LINUX", "wireshark_template"),
                ("org.wireshark.wireshark", "LINUX", "wireshark_template"),
                ("wireshark", "MACOS", "wireshark_template_mac")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="x", title_known=True, os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_CAD_apps_get_their_platform_set(self):
        for app, os_name, stem in (
                ("fusion360", "WINDOWS", "fusion_template"),
                ("autodesk fusion", "MACOS", "fusion_template_mac"),
                ("autodesk fusion 360", "MACOS", "fusion_template_mac"),
                ("acad", "WINDOWS", "autocad_template"),
                ("autocad", "MACOS", "autocad_template_mac"),
                ("openscad", "WINDOWS", "openscad_template"),
                ("openscad", "LINUX", "openscad_template_linux"),
                ("org.openscad.openscad", "LINUX", "openscad_template_linux"),
                ("openscad", "MACOS", "openscad_template_mac"),
                ("freecad", "WINDOWS", "freecad_template"),
                ("freecad", "LINUX", "freecad_template_linux"),
                ("org.freecad.freecad", "LINUX", "freecad_template_linux"),
                ("freecad", "MACOS", "freecad_template_mac")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="part", title_known=True,
                                  os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_ARDUINO_IDE_gets_its_platform_set(self):
        for app, os_name, stem in (
                # Arduino IDE.exe, cut at its first dot as the Windows path does.
                ("Arduino IDE.exe".split(".")[0].lower(), "WINDOWS", "arduino_ide_template"),
                ("arduino ide", "MACOS", "arduino_ide_template_mac"),
                ("arduino-ide", "LINUX", "arduino_ide_template_linux"),
                ("arduino ide", "LINUX", "arduino_ide_template_linux"),
                ("cc.arduino.ide2", "LINUX", "arduino_ide_template_linux")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="Blink | Arduino IDE 2.3.6",
                                  title_known=True, os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])
                self.assertIn(f"{stem}.combo.mods.png", got["overlay"])

    def test_THUNDERBIRD_compose_window_gets_its_set_by_title(self):
        # One process for both windows: the compose title ("Write: <subject> -
        # Thunderbird", translated) selects the compose set.
        for app, os_name, suffix in (
                ("thunderbird", "WINDOWS", ""),
                ("thunderbird-bin", "LINUX", "_linux"),
                ("thunderbird-esr", "LINUX", "_linux"),
                ("org.mozilla.thunderbird", "LINUX", "_linux"),
                ("thunderbird", "MACOS", "_mac")):
            for title, stem in (
                    ("Inbox - me@example.org - Mozilla Thunderbird", "thunderbird_template"),
                    ("Write: Hello - Thunderbird", "thunderbird_compose_template"),
                    ("Verfassen: Hallo - Thunderbird", "thunderbird_compose_template")):
                with self.subTest(app=app, os=os_name, title=title):
                    got = self._match(app, title=title, title_known=True, os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn(f"{stem}{suffix}.mods.png", got["overlay"])

    def test_ZOOM_main_and_meeting_windows_get_their_sets(self):
        for os_name, suffix in (("WINDOWS", ""), ("LINUX", ""), ("MACOS", "_mac")):
            for app in ("zoom", "zoom.us"):
                for title, stem in (("Zoom Workplace", "zoom_main_template"),
                                    ("Zoom Meeting", "zoom_template"),
                                    ("Zoom Webinar", "zoom_template")):
                    with self.subTest(os=os_name, app=app, title=title):
                        got = self._match(app, title=title, title_known=True,
                                          os_name=os_name)
                        self.assertIsNotNone(got)
                        self.assertIn(f"{stem}{suffix}.mods.png", got["overlay"])
                with self.subTest(os=os_name, app=app, title="Settings"):
                    # Zoom's other windows stay out, as before.
                    self.assertIsNone(self._match(app, title="Settings",
                                                  title_known=True, os_name=os_name))

    def test_TEAMS_desktop_web_and_linux_get_their_sets(self):
        for app in ("ms-teams", "teams", "microsoft teams (work or school)"):
            with self.subTest(app=app):
                got = self._match(app, title="Chat | Microsoft Teams",
                                  title_known=True, os_name="WINDOWS")
                self.assertIn("teams_template.mods.png", got["overlay"])
        got = self._match("teams-for-linux", title="Chat | Microsoft Teams",
                          title_known=True, os_name="LINUX")
        self.assertIn("teams_web_template.mods.png", got["overlay"])
        for browser, os_name, suffix in (("chrome", "WINDOWS", ""),
                                         ("firefox", "LINUX", ""),
                                         ("msedge", "MACOS", "_mac")):
            for url in ("https://teams.microsoft.com/v2/", "https://teams.cloud.microsoft/"):
                with self.subTest(browser=browser, url=url):
                    got = self._match(browser, title="Chat | Microsoft Teams",
                                      title_known=True, os_name=os_name, url=url)
                    self.assertIn(f"teams_web_template{suffix}.mods.png", got["overlay"])
            with self.subTest(browser=browser, url=None):
                got = self._match(browser, title="Chat | Microsoft Teams",
                                  title_known=True, os_name=os_name)
                self.assertIn(f"teams_web_template{suffix}.mods.png", got["overlay"])

    def test_AUDACITY_gets_the_set_of_its_version(self):
        # Windows tells 3.x (Audacity.exe) from 4.x (Audacity4.exe), and Linux
        # by the names measured on the AppImages; macOS cannot, so it gets the
        # keys both versions share, as does the Flatpak (either version).
        for app, os_name, stem in (
                ("audacity", "WINDOWS", "audacity3_template"),
                ("audacity4", "WINDOWS", "audacity4_template"),
                ("audacity", "MACOS", "audacity_template_mac"),
                ("audacity", "LINUX", "audacity_template"),
                ("org.audacityteam.audacity", "LINUX", "audacity_template"),
                ("audacity4portable", "LINUX", "audacity4_template"),
                ("audacity4", "LINUX", "audacity4_template"),
                ("org.audacityteam.audacity4portable", "LINUX", "audacity4_template"),
                ("mscore", "LINUX", "musescore_template_linux"),
                ("mscore4portable", "LINUX", "musescore_template_linux"),
                ("musescore4", "LINUX", "musescore_template_linux"),
                ("org.musescore.musescore4portable", "LINUX",
                 "musescore_template_linux"),
                ("reaper", "LINUX", "reaper_template")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="song", title_known=True,
                                  os_name=os_name)
                self.assertIsNotNone(got)
                self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_MATHEMATICA_and_WOLFRAM_get_their_platform_set(self):
        for os_name, stem in (("WINDOWS", "mathematica_template"),
                              ("LINUX", "mathematica_template_linux"),
                              ("MACOS", "mathematica_template_mac")):
            for app in ("mathematica", "wolframnb", "wolfram"):
                with self.subTest(os=os_name, app=app):
                    got = self._match(app, title="Untitled-1", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_KICAD_does_NOT_resolve_without_its_title(self):
        # ⚠️ The false positive the flag exists to prevent: the `kicad` entry declares
        # a `title:` gate to tell the PCB editor from the schematic editor.
        self.assertIsNone(self._match("kicad"))
        self.assertIsNotNone(self._match("kicad", title="PCB Editor",
                                         title_known=True))

    def test_KICAD_routes_each_window_by_its_title(self):
        windows = (("*board — PCB Editor", "kicad_pcb_template"),
                   ("board [Read Only] — Schematic Editor", "kicad_sch_template"),
                   ("Lib:R_0402 — Footprint Editor", "kicad_fp_template"),
                   ("Device:R — Symbol Editor", "kicad_sym_template"),
                   ("3D Viewer", "kicad_3d_template"),
                   ("3D Viewer — R_0402", "kicad_3d_template"),
                   ("board-F_Cu.gbr — Gerber Viewer", "kicad_gerbview_template"),
                   # KiCad translates the names (window_titles.yaml).
                   ("board — Leiterplatteneditor", "kicad_pcb_template"),
                   ("board — Éditeur de PCB KiCad", "kicad_pcb_template"),
                   ("board — 回路図 エディター", "kicad_sch_template"),
                   ("Device:R — Редактор символов", "kicad_sym_template"),
                   ("3D-Betrachter", "kicad_3d_template"))
        for os_name, suffix in (("MACOS", "_mac"), ("WINDOWS", ""), ("LINUX", "")):
            for app in ("kicad", "pcbnew", "eeschema", "gerbview"):
                for title, stem in windows:
                    with self.subTest(os=os_name, app=app, title=title):
                        got = self._match(app, title=title, title_known=True,
                                          os_name=os_name)
                        self.assertIsNotNone(got)
                        self.assertIn(f"{stem}{suffix}.mods.png", got["overlay"])
                # No set for the project manager or the tools without one.
                for title in ("KiCad 10.0 — board", "Calculator Tools",
                              "R_0402 — Footprint Library Browser"):
                    with self.subTest(os=os_name, app=app, title=title):
                        self.assertIsNone(self._match(
                            app, title=title, title_known=True, os_name=os_name))

    _SLICER_OS = (("WINDOWS", "", "_template"), ("LINUX", "", "_template"),
                  ("MACOS", "_mac", "_template_mac"))

    def test_PRUSASLICER_editor_and_gcode_viewer_get_their_sets(self):
        editor = "cube.3mf - PrusaSlicer-2.9.5 based on Slic3r"
        viewer = "cube.gcode - PrusaSlicer G-code Viewer-2.9.5"
        for os_name, _, suffix in self._SLICER_OS:
            for app in ("prusa-slicer", "prusaslicer", "com.prusa3d.prusaslicer"):
                for title, stem in ((editor, "prusaslicer"),
                                    (viewer, "prusa_gcodeviewer")):
                    with self.subTest(os=os_name, app=app, title=title):
                        got = self._match(app, title=title, title_known=True,
                                          os_name=os_name)
                        self.assertIsNotNone(got)
                        self.assertIn(f"{stem}{suffix}.mods.png", got["overlay"])
            # The viewer started as its own executable (Windows, a Linux symlink).
            with self.subTest(os=os_name, app="prusa-gcodeviewer"):
                got = self._match("prusa-gcodeviewer", title=viewer,
                                  title_known=True, os_name=os_name)
                self.assertIn(f"prusa_gcodeviewer{suffix}.mods.png", got["overlay"])

    def test_BAMBU_STUDIO_gets_its_platform_set(self):
        for os_name, stem in (("WINDOWS", "bambustudio_template"),
                              ("LINUX", "bambustudio_template_linux"),
                              ("MACOS", "bambustudio_template_mac")):
            for app in ("bambu-studio", "bambustudio", "bambu studio",
                        "com.bambulab.bambustudio"):
                with self.subTest(os=os_name, app=app):
                    got = self._match(app, title="Untitled - BambuStudio",
                                      title_known=True, os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn(f"{stem}.mods.png", got["overlay"])

    def test_ORCASLICER_gets_its_platform_set(self):
        for os_name, _, suffix in self._SLICER_OS:
            for app in ("orca-slicer", "orcaslicer", "com.orcaslicer.orcaslicer",
                        "io.github.softfever.orcaslicer"):
                with self.subTest(os=os_name, app=app):
                    got = self._match(app, title="Untitled - OrcaSlicer",
                                      title_known=True, os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn(f"orcaslicer{suffix}.mods.png", got["overlay"])


    def test_AOE2_HD_and_CD_versions_get_the_hd_set(self):
        for app in ("age2_x1", "empires2", "aok hd", "age2_x1.exe", "aok hd.exe"):
            for os_name in ("WINDOWS", "LINUX"):
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Age of Empires II", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn("aoe2_hd_template.mods.png", got["overlay"])

    def test_AOE2_DEFINITIVE_EDITION_gets_the_de_set(self):
        for app in ("aoe2de_s", "steam_app_813780"):
            for os_name in ("WINDOWS", "LINUX"):
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Age of Empires II: Definitive Edition",
                                      title_known=True, os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn("aoe2_de_template.mods.png", got["overlay"])

    def test_STARCRAFT_II_gets_its_set_on_every_os(self):
        """Windows strips `.exe` (sc2_x64), Wine keeps it in the WM_CLASS."""
        names = {"WINDOWS": ("sc2_x64", "sc2"), "LINUX": ("sc2_x64.exe", "sc2.exe"),
                 "MACOS": ("sc2", "starcraft ii")}
        for os_name, apps in names.items():
            for app in apps:
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="StarCraft II", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn("starcraft2_template.mods.png", got["overlay"])
                    self.assertIn("starcraft2_template.combo.mods.png", got["overlay"])

    MC_JAVA = "minecraft_java_template.mods.png"
    MC_BEDROCK = "minecraft_bedrock_template.mods.png"
    MC_JAVA_TITLES = ("Minecraft 1.21.4", "Minecraft* 1.21.4 - Singleplayer",
                      "Minecraft 26.1 - Multiplayer (3rd-party Server)",
                      "Minecraft* Forge 1.21.5")

    def _overlays(self, got):
        overlay = (got or {}).get("overlay") or []
        return overlay if isinstance(overlay, list) else [overlay]

    def test_MINECRAFT_JAVA_gets_its_set_in_every_JVM(self):
        """The game runs in `java` / `javaw`, so only the title tells it apart."""
        for os_name in ("WINDOWS", "LINUX", "MACOS"):
            for title in self.MC_JAVA_TITLES:
                with self.subTest(app="java", os=os_name, title=title):
                    got = self._match("java", title=title, title_known=True, os_name=os_name)
                    self.assertIn(self.MC_JAVA, self._overlays(got))
        for title in self.MC_JAVA_TITLES:
            with self.subTest(app="javaw", title=title):
                got = self._match("javaw", title=title, title_known=True, os_name="WINDOWS")
                self.assertIn(self.MC_JAVA, self._overlays(got))

    def test_MINECRAFT_JAVA_by_window_class_gets_its_set(self):
        """GNOME and KDE Wayland report the GLFW window class, which is the first
        window title; the matcher drops the trailing version."""
        for app in ("minecraft 1.21.4", "minecraft* 1.21.4", "minecraft"):
            for os_name in ("LINUX", "MACOS"):
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Minecraft* 1.21.4 - Singleplayer",
                                      title_known=True, os_name=os_name)
                    self.assertIn(self.MC_JAVA, self._overlays(got))

    def test_MINECRAFT_with_no_title_off_WINDOWS_is_JAVA(self):
        """Bedrock runs only on Windows. An unreadable (empty) title on macOS or
        Linux must not fall back to the Bedrock set."""
        for os_name in ("LINUX", "MACOS"):
            with self.subTest(os=os_name):
                overlays = self._overlays(self._match("minecraft", title="", title_known=True,
                                                      os_name=os_name))
                self.assertEqual(overlays, [self.MC_JAVA, "minecraft_java_template.combo.mods.png"])

    def test_MINECRAFT_BEDROCK_gets_its_set(self):
        got = self._match("minecraft", title="Minecraft", title_known=True, os_name="WINDOWS")
        self.assertIn(self.MC_BEDROCK, self._overlays(got))
        got = self._match("applicationframehost", title="Minecraft", title_known=True,
                          os_name="WINDOWS")
        self.assertIn(self.MC_BEDROCK, self._overlays(got))

    def test_the_MINECRAFT_LAUNCHER_gets_no_game_keys(self):
        """The launcher is titled "Minecraft Launcher"; neither edition's gate
        may take it, or its menus would show movement keys."""
        for app, os_name in (("minecraft", "WINDOWS"), ("minecraft", "LINUX"),
                             ("minecraft", "MACOS"), ("javaw", "WINDOWS"),
                             ("java", "WINDOWS"), ("java", "LINUX"), ("java", "MACOS"),
                             ("applicationframehost", "WINDOWS")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="Minecraft Launcher", title_known=True,
                                  os_name=os_name)
                overlays = self._overlays(got)
                self.assertNotIn(self.MC_JAVA, overlays)
                self.assertNotIn(self.MC_BEDROCK, overlays)

    def test_JAVA_keeps_its_JETBRAINS_and_DBEAVER_routes(self):
        title = "project – Main.java"
        self.assertIn("jetbrains_template.mods.png",
                      self._overlays(self._match("java", title, True, "WINDOWS")))
        self.assertIn("jetbrains_linux_template.mods.png",
                      self._overlays(self._match("java", title, True, "LINUX")))
        self.assertIn("dbeaver_template_linux.mods.png",
                      self._overlays(self._match("java", "DBeaver 24.1.0", True, "LINUX")))
        self.assertIsNone(self._match("javaw", "Some Swing App", True, "WINDOWS"))

    def test_JAVA_and_JAVAW_route_MINECRAFT_and_GHIDRA_by_title(self):
        """Both programs run in a plain JVM; the window title picks the set."""
        ghidra = "ghidra_template.mods.png"
        for app, os_name in (("javaw", "WINDOWS"), ("java", "WINDOWS"), ("java", "LINUX")):
            with self.subTest(app=app, os=os_name):
                self.assertIn(ghidra, self._overlays(self._match(
                    app, "CodeBrowser: proj:/a.out", True, os_name)))
                self.assertIn(self.MC_JAVA, self._overlays(self._match(
                    app, "Minecraft 1.21.4 - Singleplayer", True, os_name)))
        self.assertIn(ghidra, self._overlays(self._match(
            "javaw", "CodeBrowser(2): proj:/a.out", True, "WINDOWS")))
        self.assertIn("ghidra_template_mac.mods.png", self._overlays(self._match(
            "java", "CodeBrowser: proj:/a.out", True, "MACOS")))

    def test_FACTORIO_gets_its_set_and_the_cmd_set_on_macos(self):
        pc = ["factorio_template.mods.png", "factorio_template.combo.mods.png"]
        # The macOS .extra file carries Cmd+Shift+Z (redo).
        mac = ["factorio_template_mac.mods.png", "factorio_template_mac.combo.mods.png",
               "factorio_template_mac.extra.mods.png"]
        for os_name, files in (("WINDOWS", pc), ("LINUX", pc), ("MACOS", mac)):
            for app in ("factorio", "factorio.exe", "steam_app_427520"):
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Factorio 2.0.72", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertEqual([str(f) for f in got["overlay"]], files)

    def test_RIMWORLD_gets_its_set_on_every_os(self):
        apps = {"WINDOWS": ("rimworldwin64", "rimworldwin64.exe"),
                "LINUX": ("rimworldlinux", "rimworld", "rimworldwin64.exe", "steam_app_294100"),
                "MACOS": ("rimworld", "rimworldmac")}
        for os_name, names in apps.items():
            for app in names:
                for title, known in (("RimWorld", True), (None, False)):
                    with self.subTest(app=app, os=os_name, title=title):
                        got = self._match(app, title=title, title_known=known,
                                          os_name=os_name)
                        self.assertIsNotNone(got)
                        self.assertIn("rimworld_template.mods.png", got["overlay"])

    def test_AOE4_gets_its_set_on_windows_and_under_proton(self):
        for app in ("reliccardinal", "steam_app_1466860"):
            for os_name in ("WINDOWS", "LINUX"):
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Age of Empires IV", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertIn("aoe4_template.mods.png", got["overlay"])
                    self.assertIn("aoe4_template.combo.mods.png", got["overlay"])

    CIV4_NAMES = {
        # Windows drops the `.exe`; Wine keeps it in the WM_CLASS; Proton reports
        # the Steam app id.
        "bts": {"WINDOWS": ("civ4beyondsword",),
                "LINUX": ("civ4beyondsword.exe", "steam_app_8800")},
        "classic": {"WINDOWS": ("civilization4", "civ4warlords"),
                    "LINUX": ("civilization4.exe", "civ4warlords.exe",
                              "steam_app_3900", "steam_app_3990")},
    }

    def test_CIV4_BEYOND_THE_SWORD_gets_the_bts_set(self):
        files = ["civ4_bts_template.mods.png", "civ4_bts_template.combo.mods.png"]
        for os_name, apps in self.CIV4_NAMES["bts"].items():
            for app in apps:
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Civ4: Beyond the Sword", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertEqual([str(f) for f in got["overlay"]], files)

    def test_CIV4_and_WARLORDS_get_the_classic_set(self):
        files = ["civ4_classic_template.mods.png", "civ4_classic_template.combo.mods.png"]
        for os_name, apps in self.CIV4_NAMES["classic"].items():
            for app in apps:
                with self.subTest(app=app, os=os_name):
                    got = self._match(app, title="Civilization 4", title_known=True,
                                      os_name=os_name)
                    self.assertIsNotNone(got)
                    self.assertEqual([str(f) for f in got["overlay"]], files)

    # The app names as the handler sees them, from the real executable names.
    # Windows cuts the process name at its FIRST dot (`_decide_active_window`),
    # so freeciv-gtk3.22.exe arrives as freeciv-gtk3. Linux X11 reports
    # `ps -o comm=`, which the kernel cuts to 15 characters. A forwarded Windows
    # window is also tried by its whole lower-cased name.
    @staticmethod
    def _windows_name(exe):
        return exe.split(".")[0].lower()

    FREECIV = {
        "freeciv_template": {
            "WINDOWS": ("freeciv-gtk3.22.exe", "freeciv-gtk4.exe"),
            "LINUX": ("freeciv-gtk3.22", "freeciv-gtk4", "org.freeciv.gtk322",
                      "org.freeciv.gtk4", "freeciv-gtk3.22.exe", "freeciv-gtk4.exe")},
        "freeciv_qt_template": {
            "WINDOWS": ("freeciv-qt.exe",),
            "LINUX": ("freeciv-qt", "org.freeciv.qt", "freeciv-qt.exe")},
        "freeciv_sdl_template": {
            "WINDOWS": ("freeciv-sdl2.exe", "freeciv-sdl3.exe"),
            "LINUX": ("freeciv-sdl2", "freeciv-sdl3", "org.freeciv.sdl2", "org.freeciv.sdl3")},
        "freeciv21_template": {
            "WINDOWS": ("freeciv21-client.exe",),
            "LINUX": ("freeciv21-client", "freeciv21-client"[:15], "net.longturn.freeciv21",
                      "freeciv21-client.exe")},
    }

    def test_FREECIV_clients_get_their_sets(self):
        for stem, by_os in self.FREECIV.items():
            for os_name, names in by_os.items():
                for raw in names:
                    app = self._windows_name(raw) if os_name == "WINDOWS" else raw
                    for title, known in (("Freeciv", True), (None, False)):
                        with self.subTest(app=app, os=os_name, title=title):
                            got = self._match(app, title=title, title_known=known,
                                              os_name=os_name)
                            self.assertEqual([str(f) for f in self._overlays(got)],
                                             [f"{stem}.mods.png", f"{stem}.combo.mods.png"])

    def test_the_FREECIV_launcher_server_and_tools_get_no_game_keys(self):
        """The multiplayer launchers (freeciv-mp-*), the server and the ruleset
        tools have no unit orders; no Freeciv entry may take them."""
        from polyhost.handler.common import mapping_key
        for raw in ("freeciv-mp-gtk3", "freeciv-mp-gtk4", "freeciv-mp-qt", "freeciv-mp-cli",
                    "freeciv-server", "freeciv-ruledit", "freeciv-ruleup", "freeciv21-server",
                    "freeciv21-modpack-qt", "org.freeciv.gtk4.mp", "org.freeciv.server"):
            for app in (raw, self._windows_name(raw + ".exe")):
                with self.subTest(app=app):
                    self.assertIsNone(mapping_key(app, self.handler.mapping))

    def test_CIVILIZATION_II_gets_its_set(self):
        """civ2.exe on Windows (civ2), and under Wine the WM_CLASS keeps `.exe`."""
        for app, os_name in ((self._windows_name("CIV2.EXE"), "WINDOWS"),
                             ("civ2.exe", "LINUX")):
            with self.subTest(app=app, os=os_name):
                got = self._match(app, title="Civilization II", title_known=True,
                                  os_name=os_name)
                self.assertEqual(self._overlays(got), ["civ2_template.mods.png"])

    DOSBOX = ("dosbox", "dosbox.exe", "dosbox-staging", "dosbox-staging.exe",
              "dosbox-x", "dosbox-x.exe")

    def test_CIVILIZATION_I_in_DOSBOX_is_routed_by_the_program_name(self):
        """The titles of the three DOSBox flavours while CIV.EXE runs."""
        titles = ("DOSBox 0.74-3, Cpu speed:     3000 cycles, Frameskip  0, Program:      CIV",
                  "DOSBox 0.74-3, Cpu speed: max 100% cycles, Frameskip  0, Program:      CIV",
                  "CIV.EXE - 3000 cycles/ms",
                  "CIV.EXE - DOSBox Staging 0.82.2 - 3000 cycles/ms",
                  "DOSBox-X 2025.02.01: CIV - 3000 cycles/ms")
        for app in self.DOSBOX:
            for os_name in ("WINDOWS", "LINUX", "MACOS"):
                for title in titles:
                    with self.subTest(app=app, os=os_name, title=title):
                        got = self._match(app, title=title, title_known=True,
                                          os_name=os_name)
                        self.assertEqual(self._overlays(got), ["civ1_template.mods.png"])

    def test_another_DOS_program_in_DOSBOX_gets_no_civilization_keys(self):
        """Only the word CIV or CIV.EXE routes. Another program, a path shown as
        one word, or a name that merely starts with CIV keeps the board blank;
        Dune II keeps its own set."""
        for app in self.DOSBOX:
            for title in ("DOSBox 0.74-3, Cpu speed:     3000 cycles, Frameskip  0, Program:     DOOM",
                          "DOSBox 0.74-3, Cpu speed:     3000 cycles, Frameskip  0, Program: COLONIZE",
                          "DOSBox 0.74-3, Cpu speed:     3000 cycles, Frameskip  0, Program:  CIVEDIT",
                          r"C:\CIV\CIV.EXE - 3000 cycles/ms",
                          "civ.exe - 3000 cycles/ms",
                          "DOSBox Staging", ""):
                with self.subTest(app=app, title=title):
                    self.assertIsNone(self._match(app, title=title, title_known=True,
                                                  os_name="WINDOWS"))
            with self.subTest(app=app, title="DUNE2"):
                got = self._match(app, title="DUNE2.EXE - 3000 cycles/ms", title_known=True,
                                  os_name="WINDOWS")
                self.assertEqual(self._overlays(got), ["dune2_template.mods.png"])

@unittest.skipIf(_IMPORT_ERR is not None, f"active_window needs a display: {_IMPORT_ERR}")
class ExpiredModeReportTest(unittest.TestCase):
    """An editor killed with kill -9 sends no final report. Its report expires
    with no window or title change, so window tracking asks the provider again
    each tick and re-matches when the answer changed."""

    @staticmethod
    def _win(title="vim"):
        win = MagicMock()
        win.title = title
        win.getHandle.return_value = 4242
        return win

    def _handler(self, app, url):
        self.url = url
        self.asked = []

        def provider(name):
            self.asked.append(name)
            return self.url
        handler = OverlayHandler({"someotherapp": {}}, url_provider=provider)
        # The app's logger has debug_detailed(), which the URL branch calls;
        # the plain logging.Logger here does not.
        handler.log = MagicMock()
        self.window = self._win()             # one window: the same on every tick
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=self.window), \
             patch(mod + ".app_name_for", return_value=app):
            handler._decide_active_window(10, 5)
            handler._decide_active_window(10, 5)
        return handler

    def test_an_expired_report_in_a_terminal_re_matches(self):
        handler = self._handler("kitty", "vim://insert")
        self.assertEqual(handler.current_url, "vim://insert")
        handler._recheck_context_url()
        self.assertEqual(handler.title, "vim", "same answer: nothing to re-match")
        self.url = None                       # vim was killed; its report expired
        handler._recheck_context_url()
        self.assertIsNone(handler.title, "the next tick re-matches")

    def test_the_next_tick_drops_the_expired_mode(self):
        """Same window, same title: only the expired report changed."""
        handler = self._handler("kitty", "vim://insert")
        self.url = None
        mod = "polyhost.handler.active_window"
        with patch(mod + ".pwc.getActiveWindow", return_value=self.window), \
             patch(mod + ".app_name_for", return_value="kitty"):
            handler._decide_active_window(10, 5)
        self.assertIsNone(handler.current_url)
        self.assertEqual(handler.title, "vim")

    def test_a_context_reporter_re_matches_too(self):
        handler = self._handler("blender", "blender://OBJECT/VIEW_3D")
        self.url = None
        handler._recheck_context_url()
        self.assertIsNone(handler.title)

    def test_a_browser_is_not_asked_every_tick(self):
        """A browser's lookup can be an AppleScript call on macOS."""
        handler = self._handler("firefox", "https://example.org")
        n = len(self.asked)
        self.url = None
        handler._recheck_context_url()
        self.assertEqual(len(self.asked), n)
        self.assertEqual(handler.title, "vim")


if __name__ == "__main__":
    unittest.main()
