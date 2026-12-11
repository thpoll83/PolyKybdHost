"""PolyCore.screen_effect: presets and custom specs are checked and encoded before any
device call."""
import types
import unittest

from polyhost.core.poly_core import SAFE_MODE_REFUSAL, PolyCore
from polyhost.services import screen_fx


def _core(safe_mode=False):
    calls = []
    keeb = types.SimpleNamespace(screen_effect=lambda payload: (True, payload))
    core = types.SimpleNamespace(safe_mode=safe_mode, keeb=keeb, calls=calls)
    core._device_call = lambda name, fn: (calls.append(name), fn(None))[1]
    return core


class ScreenEffectCoreTest(unittest.TestCase):
    def test_preset_custom_and_off_reach_the_device(self):
        core = _core()
        self.assertEqual(PolyCore.screen_effect(core, "snow", 300),
                         (True, screen_fx.encode(screen_fx.preset("snow"), 300)))
        spec = {"sprites": [["#"]], "vy": 1, "spawn": "top"}
        self.assertEqual(PolyCore.screen_effect(core, "custom", 10, spec),
                         (True, screen_fx.encode(spec, 10)))
        self.assertEqual(PolyCore.screen_effect(core, "off"), (True, None))
        self.assertEqual(core.calls, ["screen_effect"] * 3)

    def test_refused_before_the_device(self):
        core = _core()
        for args in (("snow", 0), ("snow", 301), ("snow", True), ("rainbow", 60),
                     (None, 60), ("custom", 60), ("custom", 60, {"sprites": []}),
                     ("snow", 60, {"sprites": [["#"]]})):
            ok, _ = PolyCore.screen_effect(core, *args)
            self.assertFalse(ok, args)
        self.assertEqual(core.calls, [])

    def test_safe_mode(self):
        core = _core(safe_mode=True)
        self.assertEqual(PolyCore.screen_effect(core, "snow", 60), (False, SAFE_MODE_REFUSAL))
        self.assertEqual(core.calls, [])


if __name__ == "__main__":
    unittest.main()
