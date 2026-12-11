"""status.get's brightness: the last level PolyKybdHost sent (the keyboard has no query)."""
import unittest

from polyhost.core.poly_core import PolyCore


class NoteBrightnessTest(unittest.TestCase):

    def test_the_level_is_stored_as_the_device_command_sends_it(self):
        core = object.__new__(PolyCore)
        for level, want in ((20.5, 20), (55, 50), (-3, 0), (12, 12)):
            with self.subTest(level=level):
                core._note_brightness(level, daylight=True)
                self.assertEqual((core._last_brightness, core._last_brightness_daylight),
                                 (want, True))
        core._note_brightness(None, daylight=False)     # AUTO_OFF: the stored level, unknown
        self.assertEqual((core._last_brightness, core._last_brightness_daylight), (None, False))

    def test_a_manual_send_is_recorded_only_when_the_keyboard_accepts_it(self):
        core = object.__new__(PolyCore)
        core._note_brightness(5, daylight=True)
        core.keeb = type("K", (), {"set_brightness": lambda self, v: (False, "NACK")})()
        core._send_manual_brightness(30)
        self.assertEqual(core._last_brightness, 5)
        core.keeb = type("K", (), {"set_brightness": lambda self, v: (True, b"")})()
        core._send_manual_brightness(30)
        self.assertEqual((core._last_brightness, core._last_brightness_daylight), (30, False))


if __name__ == "__main__":
    unittest.main()
