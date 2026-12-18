"""Tests for polyhost/services/dark_wake.py and PolyCore._dark_wake_periodic.

The field case (2026-12-16 bundle): a macOS DarkWake resumed USB, the firmware lit
the keycaps, and they stayed lit (legends, then Eden) for up to 15 minutes while the
display stayed asleep.
"""

import logging
import unittest
import unittest.mock as mock

from polyhost.services import dark_wake
from polyhost.services.dark_wake import OFF, WAKE, DarkWakeGuard


class DarkWakeGuardTest(unittest.TestCase):

    def test_nothing_on_the_first_tick(self):
        # A host started with the display asleep did not see a wake.
        self.assertIsNone(DarkWakeGuard().tick(1000.0, True))

    def test_regular_ticks_with_the_display_asleep_do_nothing(self):
        # The display slept while the system stayed awake: the firmware's own
        # turn-off handles that, the guard only reacts to a wake.
        guard = DarkWakeGuard()
        for t in range(10):
            self.assertIsNone(guard.tick(1000.0 + t, True))

    def test_a_wake_with_the_display_asleep_turns_the_keyboard_off(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        self.assertEqual(guard.tick(1600.0, True), OFF)
        guard.sent(OFF, True)
        self.assertIsNone(guard.tick(1601.0, True))

    def test_the_gap_boundary(self):
        guard = DarkWakeGuard(gap_seconds=5.0)
        guard.tick(1000.0, True)
        self.assertIsNone(guard.tick(1005.0, True))      # exactly the gap: no wake
        self.assertEqual(guard.tick(1010.5, True), OFF)   # 5.5 s: a wake

    def test_a_failed_send_is_asked_for_again(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        self.assertEqual(guard.tick(1600.0, True), OFF)
        guard.sent(OFF, False)                 # the keyboard was not back yet
        self.assertEqual(guard.tick(1601.0, True), OFF)
        guard.sent(OFF, True)
        self.assertIsNone(guard.tick(1602.0, True))

    def test_the_display_waking_wakes_the_keyboard_once(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        guard.tick(1600.0, True)
        guard.sent(OFF, True)
        self.assertEqual(guard.tick(1601.0, False), WAKE)
        guard.sent(WAKE, True)
        self.assertIsNone(guard.tick(1602.0, False))

    def test_a_display_awake_after_the_wake_sends_nothing(self):
        # A real wake (user activity) has the display on: leave the keyboard alone.
        guard = DarkWakeGuard()
        guard.tick(1000.0, False)
        self.assertIsNone(guard.tick(1600.0, False))

    def test_an_off_whose_reply_was_lost_still_wakes_on_display_wake(self):
        # The transport writes before it reads: a timeout does not prove the OFF
        # was not applied, so the display waking sends a WAKE anyway.
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        guard.tick(1600.0, True)
        guard.sent(OFF, False)
        self.assertEqual(guard.tick(1601.0, False), WAKE)
        guard.sent(WAKE, True)
        self.assertIsNone(guard.tick(1602.0, True))

    def test_an_unknown_display_state_keeps_the_wake_pending(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        self.assertIsNone(guard.tick(1600.0, None))
        self.assertEqual(guard.tick(1601.0, True), OFF)

    def test_holds_off_until_the_wake_is_acknowledged(self):
        guard = DarkWakeGuard()
        self.assertFalse(guard.holds_off)
        guard.tick(1000.0, True)
        guard.tick(1600.0, True)
        guard.sent(OFF, True)
        self.assertTrue(guard.holds_off)
        guard.tick(1601.0, False)
        guard.sent(WAKE, False)
        self.assertTrue(guard.holds_off)
        guard.sent(WAKE, True)
        self.assertFalse(guard.holds_off)

    def test_a_refused_off_is_not_asked_again_and_wakes_nothing(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        self.assertEqual(guard.tick(1600.0, True), OFF)
        guard.sent(OFF, False, refused=True)
        self.assertIsNone(guard.tick(1601.0, True))
        self.assertIsNone(guard.tick(1602.0, False))

    def test_a_busy_worker_is_not_a_sleep(self):
        # A 20 s HID job delays the tick, but both clocks advance.
        guard = DarkWakeGuard()
        guard.tick(1000.0, True, mono=50.0)
        self.assertIsNone(guard.tick(1020.0, True, mono=70.0))

    def test_a_sleep_is_wall_time_the_monotonic_clock_did_not_see(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True, mono=50.0)
        self.assertEqual(guard.tick(1600.0, True, mono=51.0), OFF)

    def test_a_refusal_clears_an_earlier_off(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, True)
        guard.tick(1600.0, True)
        guard.sent(OFF, True)
        self.assertTrue(guard.holds_off)
        guard.tick(3000.0, True)      # the next DarkWake; this OFF is refused
        guard.sent(OFF, False, refused=True)
        self.assertFalse(guard.holds_off)
        self.assertIsNone(guard.tick(3001.0, False))

    def test_an_unknown_display_state_does_nothing(self):
        guard = DarkWakeGuard()
        guard.tick(1000.0, None)
        self.assertIsNone(guard.tick(1600.0, None))

    def test_main_display_asleep_is_none_off_macos(self):
        with mock.patch.object(dark_wake.sys, "platform", "linux"):
            self.assertIsNone(dark_wake.main_display_asleep())


class CoreDarkWakePeriodicTest(unittest.TestCase):
    """PolyCore._dark_wake_periodic sends what the guard asks for, only to a
    connected keyboard with firmware v44+."""

    def _core(self, connected=True, supports=True):
        from polyhost.core.poly_core import PolyCore
        core = PolyCore.__new__(PolyCore)   # no device, no worker
        core.log = logging.getLogger("dark_wake_test")
        core._dark_wake = DarkWakeGuard()
        core.connected = connected
        core.safe_mode = False
        core.keeb = mock.MagicMock()
        core.keeb.supports.return_value = supports
        core.keeb.turn_off_now.return_value = (True, b"P\x0f.")
        core.keeb.set_idle.return_value = (True, b"P\x0f.")
        return core

    def test_off_then_wake(self):
        core = self._core()
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core.keeb.turn_off_now.assert_called_once_with()
        core._dark_wake_periodic(now=1601.0, display_asleep=True)
        core.keeb.turn_off_now.assert_called_once_with()
        core._dark_wake_periodic(now=1602.0, display_asleep=False)
        core.keeb.set_idle.assert_called_once_with(False)

    def test_a_refusal_is_not_retried(self):
        from polyhost.device.poly_kybd import TURN_OFF_REFUSED
        core = self._core()
        core.keeb.turn_off_now.return_value = (False, TURN_OFF_REFUSED)
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core._dark_wake_periodic(now=1601.0, display_asleep=True)
        core.keeb.turn_off_now.assert_called_once_with()
        core._dark_wake_periodic(now=1602.0, display_asleep=False)
        core.keeb.set_idle.assert_not_called()

    def test_safe_mode_gets_nothing(self):
        core = self._core()
        core.safe_mode = True
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core.keeb.turn_off_now.assert_not_called()

    def test_an_overlay_send_does_not_wake_a_keyboard_the_guard_holds_off(self):
        core = self._core()
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core._wake_after_overlay()
        core.keeb.set_idle.assert_not_called()
        core._dark_wake_periodic(now=1601.0, display_asleep=False)
        core.keeb.set_idle.assert_called_once_with(False)
        core._wake_after_overlay()
        self.assertEqual(core.keeb.set_idle.call_count, 2)

    def test_a_nacked_wake_is_sent_again(self):
        core = self._core()
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core.keeb.set_idle.return_value = (True, b"P\x0f!")
        core._dark_wake_periodic(now=1601.0, display_asleep=False)
        core._dark_wake_periodic(now=1602.0, display_asleep=False)
        self.assertEqual(core.keeb.set_idle.call_count, 2)

    def test_old_firmware_gets_nothing(self):
        core = self._core(supports=False)
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core.keeb.turn_off_now.assert_not_called()
        core.keeb.set_idle.assert_not_called()

    def test_a_disconnected_keyboard_is_retried_once_it_is_back(self):
        core = self._core(connected=False)
        core._dark_wake_periodic(now=1000.0, display_asleep=True)
        core._dark_wake_periodic(now=1600.0, display_asleep=True)
        core.keeb.turn_off_now.assert_not_called()
        core.connected = True
        core._dark_wake_periodic(now=1601.0, display_asleep=True)
        core.keeb.turn_off_now.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
