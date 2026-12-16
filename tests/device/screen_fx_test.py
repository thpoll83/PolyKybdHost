"""cmd 52 SCREEN FX, protocol v42: the wire bytes, the gate, and a round trip through the
emulated firmware, which checks the request as the keyboard does."""
import unittest

from polyhost.device.command_ids import Cmd
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.poly_kybd import SCREEN_FX_MIN_PROTOCOL, PolyKybd
from polyhost.services import screen_fx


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


SNOW = screen_fx.encode(screen_fx.preset("snow"), 60)


class ScreenFxTest(unittest.TestCase):
    def test_gate(self):
        kb, fw = _keyboard(SCREEN_FX_MIN_PROTOCOL - 1)
        for ok, msg in (kb.screen_effect(SNOW), kb.screen_effect(None)):
            self.assertFalse(ok)
            self.assertIn("too old", msg)
        self.assertEqual(fw.refused, [])

    def test_round_trip_and_stop(self):
        kb, fw = _keyboard()
        payload = screen_fx.encode(screen_fx.preset("rain"), 300)
        self.assertEqual(kb.screen_effect(payload), (True, "ok"))
        self.assertEqual((fw.screen_fx["count"], fw.screen_fx["secs"], fw.screen_fx["vy"],
                          fw.screen_fx["frame_ms"]), (24, 300, 24, 100))
        self.assertEqual(kb.screen_effect(None), (True, "ok"))
        self.assertIsNone(fw.screen_fx)

    def test_every_preset_is_accepted_by_the_keyboard(self):
        kb, fw = _keyboard()
        for name in screen_fx.preset_names():
            self.assertEqual(kb.screen_effect(screen_fx.encode(screen_fx.preset(name), 60)),
                             (True, "ok"), name)

    def test_fireworks_reach_the_keyboard(self):
        kb, fw = _keyboard()
        payload = screen_fx.encode(screen_fx.preset("fireworks"), 60)
        self.assertEqual(kb.screen_effect(payload), (True, "ok"))
        self.assertEqual((fw.screen_fx["spawn"], fw.screen_fx["gravity"], fw.screen_fx["vx"],
                          fw.screen_fx["life"]), (5, 1, 10, 14))

    def test_a_request_the_host_did_not_encode_is_refused_on_the_host(self):
        kb, fw = _keyboard()
        for payload in (b"", SNOW[:-1], bytes([0]) + SNOW[1:], "snow", 1):
            self.assertFalse(kb.screen_effect(payload)[0], payload)
        self.assertIsNone(fw.screen_fx)

    def test_the_keyboard_refuses_an_out_of_range_field(self):
        kb, fw = _keyboard()
        bad = bytearray(SNOW)
        bad[1] = 49   # count
        ok, msg = kb.screen_effect(bytes(bad))
        self.assertFalse(ok)
        self.assertIn("refused", msg)
        self.assertIsNone(fw.screen_fx)

    def test_the_keyboard_refuses_per_key_with_an_edge_spawn(self):
        kb, fw = _keyboard()
        bad = bytearray(SNOW)   # spawn top
        bad[10] |= 0x02         # per key
        self.assertFalse(kb.screen_effect(bytes(bad))[0])
        bad[8] = 4              # spawn anywhere
        self.assertTrue(kb.screen_effect(bytes(bad))[0])
        self.assertTrue(fw.screen_fx["per_key"])
        bad[10] |= 0x04         # an unknown flag
        self.assertFalse(kb.screen_effect(bytes(bad))[0])

    def test_the_keyboard_takes_double_size_only_for_sprites_it_has(self):
        kb, fw = _keyboard()
        n = SNOW[2]                       # sprites in SNOW
        req = bytearray(SNOW)
        req[10] |= 0x10 << (n - 1)        # the last sprite doubled
        self.assertTrue(kb.screen_effect(bytes(req))[0])
        self.assertEqual(fw.screen_fx["double"], 1 << (n - 1))
        req[10] |= 0x10 << n              # one past the last sprite
        self.assertFalse(kb.screen_effect(bytes(req))[0])
        for f in (0x04, 0x08):            # 4x and EPX need a scaled sprite
            req = bytearray(SNOW)
            req[10] |= f
            self.assertFalse(kb.screen_effect(bytes(req))[0], f)
            req[10] |= 0x10
            self.assertTrue(kb.screen_effect(bytes(req))[0], f)
        self.assertEqual((fw.screen_fx["quad"], fw.screen_fx["epx"]), (False, True))

    def test_wire_bytes(self):
        kb, _ = _keyboard()
        rec = _Recorder()
        kb.hid = rec
        kb.screen_effect(SNOW)
        kb.screen_effect(None)
        start, stop = rec.sent
        self.assertEqual(Cmd.SCREEN_FX.value, 52)
        # report id, cmd, then the request: op 1, count 18, 3 sprites, vx 0, vy 2 px (8)
        self.assertEqual(start[1:7], bytes([52, 1, 18, 3, 0, 8]))
        self.assertEqual(start[2:], SNOW)
        self.assertEqual(stop[1:3], bytes([52, 0]))


if __name__ == "__main__":
    unittest.main()
