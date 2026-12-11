"""PolyCore.screen_effect: the name and time checks run before any device call."""
import types
import unittest

from polyhost.core.poly_core import SAFE_MODE_REFUSAL, PolyCore


def _core(safe_mode=False):
    calls = []
    keeb = types.SimpleNamespace(screen_effect=lambda code, secs: (True, (code, secs)))
    core = types.SimpleNamespace(safe_mode=safe_mode, keeb=keeb, calls=calls)
    core._device_call = lambda name, fn: (calls.append(name), fn(None))[1]
    return core


class ScreenEffectCoreTest(unittest.TestCase):
    def test_snow_and_off_reach_the_device(self):
        core = _core()
        self.assertEqual(PolyCore.screen_effect(core, "snow", 300), (True, (1, 300)))
        self.assertEqual(PolyCore.screen_effect(core, "off", 99), (True, (0, 0)))
        self.assertEqual(core.calls, ["screen_effect", "screen_effect"])

    def test_refused_before_the_device(self):
        core = _core()
        for effect, seconds in (("snow", 0), ("snow", 301), ("snow", True), ("snow", 1.5),
                                ("snow", "60"), ("snow", None), ("rain", 60), (None, 60)):
            ok, _ = PolyCore.screen_effect(core, effect, seconds)
            self.assertFalse(ok, (effect, seconds))
        self.assertEqual(core.calls, [])

    def test_safe_mode(self):
        core = _core(safe_mode=True)
        self.assertEqual(PolyCore.screen_effect(core, "snow", 60), (False, SAFE_MODE_REFUSAL))
        self.assertEqual(core.calls, [])


if __name__ == "__main__":
    unittest.main()
