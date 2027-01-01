"""cmd 55 (protocol v62): the bytes, the gate and the round trip with the simulated keyboard."""
import unittest
from unittest.mock import MagicMock

import numpy as np

from polyhost.device.command_ids import TextConversion as T
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.poly_kybd import PolyKybd, protocol_supports
from polyhost.settings import PolySettings
from polyhost.util import prc_codec


def keyboard(protocol=62):
    keeb = PolyKybd(DeviceSettings(), PolySettings())
    keeb.protocol_version = protocol
    return keeb


class WireTest(unittest.TestCase):
    def setUp(self):
        self.keeb = keyboard()
        self.keeb.hid = MagicMock()
        self.keeb.hid.send_and_read_validate.return_value = (True, b"P\x37." + bytes(61))

    def sent(self):
        return [bytes(c[0][0]) for c in self.keeb.hid.send_and_read_validate.call_args_list]

    def test_gate(self):
        self.assertFalse(protocol_supports(61, "text_conversion"))
        self.assertTrue(protocol_supports(62, "text_conversion"))
        self.keeb.protocol_version = 61
        for ok, message in (self.keeb.read_text_conversion(1), self.keeb.answer_conversion(1, 1, "a"),
                            self.keeb.show_candidates(1, 0, 1, [1], [2]),
                            self.keeb.send_conversion_pictures([(1, True, 0, 0, 1, 1, b"\x00")])):
            self.assertFalse(ok)
            self.assertIn("too old", message)
        self.assertEqual(self.sent(), [])

    def test_read(self):
        self.keeb.hid.send_and_read_validate.return_value = (
            True, b"P\x37." + bytes([0x23, 7, 2, 9, 4, 6, 2, 0]) + "はし".encode("utf-16-le") + bytes(49))
        self.assertEqual(self.keeb.read_text_conversion(T.PINYIN), (True, {
            "kana": True, "intl": True, "script": T.PINYIN, "serial": 7, "request": 2, "id": 9, "arg": 4, "shown": 6,
            "text": "はし"}))
        self.keeb.read_text_conversion(0)
        self.assertEqual(self.sent(), [b"P\x37\x00\x00\x02", b"P\x37\x00\x00\x00"])

    def test_pictures(self):
        self.keeb.send_conversion_pictures([(0x123, True, 4, 36, 2, 9, b"\xaa\xbb"),
                                            (0x123, False, 6, 40, 1, 8, b"\xcc")])
        self.assertEqual(self.sent(), [b"P\x37\x01" b"\x23\x81\x04\x24\x02\x09\x02\xaa\xbb"
                                       b"\x23\x01\x06\x28\x01\x08\x01\xcc"])
        self.assertFalse(self.keeb.send_conversion_pictures([(1, True, 0, 0, 1, 1, bytes(55))])[0])
        self.assertFalse(self.keeb.send_conversion_pictures([])[0])
        self.assertEqual(len(self.sent()), 1)

    def test_show(self):
        self.keeb.show_candidates(5, 1, 3, [2, None], [0x102, 4])
        self.assertEqual(self.sent(), [
            b"P\x37\x02\x05\x02\x13" + b"\x02\x00\xff\xff" + b"\xff\xff" * 8
            + b"\x02\x01\x04\x00" + b"\xff\xff" * 8])
        self.assertFalse(self.keeb.show_candidates(5, 0, 1, [1] * 11, [1] * 11)[0])

    def test_answer(self):
        self.keeb.answer_conversion(9, 2, "橋")
        self.keeb.answer_conversion(9, 0, "")
        self.assertEqual(self.sent(), [b"P\x37\x03\x09\x02\x01\x00\x01\x4b\x6a",
                                       b"P\x37\x03\x09\x00\x00\x00\x00"])


class RoundTripTest(unittest.TestCase):
    def setUp(self):
        self.fw = MockFirmware(62)
        self.keeb = keyboard()
        self.keeb.hid = MockHidHelper(self.fw, DeviceSettings())

    def test_a_long_text_takes_more_reads(self):
        text = "".join(chr(0x3042 + i) for i in range(64))
        self.fw.ime_type(text)
        self.assertEqual(self.keeb.read_text_conversion(T.KANA)[1]["text"], text)

    def test_a_long_answer_takes_more_reports(self):
        self.fw.ime_type("あいう")
        self.keeb.read_text_conversion(T.KANA)
        self.assertTrue(self.fw.ime_ask(T.ASK_PICK, 0))
        answer = "橋" * 63
        self.assertTrue(self.keeb.answer_conversion(self.fw.ime_request[1], 2, answer)[0])
        self.assertEqual((self.fw.ime_typed, self.fw.ime_waiting), (answer, "う"))
        self.assertFalse(self.keeb.answer_conversion(self.fw.ime_request[1], 1, "a")[0])

    def test_pictures_reach_the_pool(self):
        image = np.zeros((40, 72), dtype=np.uint8)
        image[10:20, 40:60] = 1
        self.fw.sim.store_image(5, b"\xff" * 360)
        payload = prc_codec.encode(image[10:20, 40:60])
        self.assertTrue(self.keeb.send_conversion_pictures([(5, True, 10, 40, 10, 20, payload)])[0])
        got = np.unpackbits(np.frombuffer(bytes(self.fw.sim.frame(5)), dtype=np.uint8))
        np.testing.assert_array_equal(got.reshape(40, 72), image)


if __name__ == "__main__":
    unittest.main()
