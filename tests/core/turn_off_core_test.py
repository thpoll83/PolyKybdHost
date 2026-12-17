"""PolyCore.get_turn_off(): "no such setting" must survive the control socket.

The socket sends a (False, payload) answer as an error text, so a client could not
tell a firmware without the setting from a failed read (Revix on
PolyKybdHost#1181). The core answers (True, None) for the first.
"""

import logging
import unittest
import unittest.mock as mock

from polyhost.core.poly_core import PolyCore


class GetTurnOffTest(unittest.TestCase):

    def _core(self, device_answer):
        core = PolyCore.__new__(PolyCore)   # no device, no worker
        core.log = logging.getLogger("turn_off_core_test")
        core._device_call = mock.MagicMock(return_value=device_answer)
        core.safe_mode = False
        return core

    def test_safe_mode_refuses_all_three(self):
        from polyhost.core.poly_core import SAFE_MODE_REFUSAL
        core = self._core((True, (2, 1200)))
        core.safe_mode = True
        for call in (core.get_turn_off, core.turn_off_now, lambda: core.set_turn_off(1)):
            self.assertEqual(call(), (False, SAFE_MODE_REFUSAL))
        core._device_call.assert_not_called()

    def test_firmware_without_the_setting_is_a_success_with_no_value(self):
        self.assertEqual(self._core((False, None)).get_turn_off(), (True, None))

    def test_a_failed_read_stays_a_failure(self):
        self.assertEqual(self._core((False, "timeout")).get_turn_off(), (False, "timeout"))
        self.assertEqual(self._core((False, (0, 0))).get_turn_off(), (False, (0, 0)))

    def test_a_value_passes_through(self):
        self.assertEqual(self._core((True, (2, 1200))).get_turn_off(), (True, (2, 1200)))


if __name__ == "__main__":
    unittest.main()
