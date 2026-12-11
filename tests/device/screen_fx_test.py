"""cmd 52 SCREEN FX, protocol v42: the wire bytes, the gate, the closed time range,
and a round trip through the emulated firmware."""
import unittest

from polyhost.device.command_ids import Cmd, ScreenFx
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.poly_kybd import SCREEN_FX_MIN_PROTOCOL, PolyKybd


class _Settings:
    def get(self, name):
        return {"max_hid_message_before_delay": 1 << 30,
                "delay_time_after_max_hid_messages": 0,
                "hid_reconnect_retries": 1}.get(name)


def _keyboard(protocol=SCREEN_FX_MIN_PROTOCOL):
    ds = DeviceSettings()
    fw = MockFirmware(protocol=protocol, settings=ds)
    kb = PolyKybd(ds, _Settings())
    kb.hid = MockHidHelper(fw)
    kb.protocol_version = protocol
    return kb, fw


class _Recorder:
    def __init__(self, reply=b"P\x34."):
        self.sent = []
        self.reply = reply

    def send_and_read_validate(self, msg, timeout, validate):
        self.sent.append(bytes(msg))
        return True, self.reply


class ScreenFxTest(unittest.TestCase):
    def test_gate(self):
        kb, fw = _keyboard(SCREEN_FX_MIN_PROTOCOL - 1)
        for ok, msg in (kb.screen_effect(ScreenFx.SNOW, 60), kb.screen_effect(ScreenFx.OFF)):
            self.assertFalse(ok)
            self.assertIn("too old", msg)
        self.assertEqual(fw.refused, [])

    def test_round_trip_and_stop(self):
        kb, fw = _keyboard()
        self.assertEqual(kb.screen_effect(ScreenFx.SNOW, 300), (True, "ok"))
        self.assertEqual(fw.screen_fx, (ScreenFx.SNOW, 300))
        self.assertEqual(kb.screen_effect(ScreenFx.OFF), (True, "ok"))
        self.assertIsNone(fw.screen_fx)

    def test_time_range_is_closed(self):
        kb, fw = _keyboard()
        for seconds in (0, 301, True, 1.5):
            ok, msg = kb.screen_effect(ScreenFx.SNOW, seconds)
            self.assertFalse(ok, seconds)
        self.assertFalse(kb.screen_effect(7, 60)[0])
        self.assertIsNone(fw.screen_fx)

    def test_split42_refusal_is_named(self):
        kb, _ = _keyboard()
        kb.hid = _Recorder(b"P\x34!")
        ok, msg = kb.screen_effect(ScreenFx.SNOW, 60)
        self.assertFalse(ok)
        self.assertIn("split42", msg)

    def test_wire_bytes(self):
        kb, _ = _keyboard()
        rec = _Recorder()
        kb.hid = rec
        kb.screen_effect(ScreenFx.SNOW, 300)
        kb.screen_effect(ScreenFx.OFF, 99)
        start, stop = rec.sent
        self.assertEqual(Cmd.SCREEN_FX.value, 52)
        # report id, cmd, effect, seconds low byte, seconds high byte
        self.assertEqual(start[1:5], bytes([52, 1, 0x2C, 0x01]))
        self.assertEqual(stop[1:5], bytes([52, 0, 0, 0]))


if __name__ == "__main__":
    unittest.main()
