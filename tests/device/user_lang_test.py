"""User language slots (cmd 51, protocol v41+): the gate, the wire bytes and the round
trip against the emulated keyboard. Firmware: qmk_firmware keyboards/polykybd/
keys_com/user_lang.c and base/user_lang_store.h."""

import unittest
import unittest.mock as mock

from polyhost.device.command_ids import Cmd, UserLang
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.poly_kybd import (FEATURE_MIN_PROTOCOL, USER_LANG_MIN_PROTOCOL, PolyKybd,
                                       protocol_supports)
from polyhost.services import user_languages as ul
from polyhost.settings import PolySettings
from polyhost._version import __protocol__


class UserLangGateTest(unittest.TestCase):
    def test_feature_threshold(self):
        self.assertEqual(USER_LANG_MIN_PROTOCOL, 41)
        self.assertEqual(FEATURE_MIN_PROTOCOL["user_lang"], USER_LANG_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(USER_LANG_MIN_PROTOCOL - 1, "user_lang"))
        self.assertGreaterEqual(__protocol__, USER_LANG_MIN_PROTOCOL)

    def test_old_firmware_refuses_without_touching_the_device(self):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = USER_LANG_MIN_PROTOCOL - 1
        keeb.hid = mock.MagicMock()
        for call in (lambda: keeb.get_user_lang_info(0), lambda: keeb.clear_user_lang(0),
                     lambda: keeb.read_user_lang(0),
                     lambda: keeb.write_user_lang(0, "kwGB", bytes(UserLang.CELLS_BYTES))):
            ok, msg = call()
            self.assertFalse(ok)
            self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()


class UserLangWireTest(unittest.TestCase):
    def setUp(self):
        self.fw = MockFirmware(__protocol__, languages=["enUS", "deDE", "frFR"])
        self.keeb = PolyKybd(DeviceSettings(), PolySettings())
        self.keeb.hid = MockHidHelper(self.fw, DeviceSettings())
        self.keeb.protocol_version = __protocol__
        self.keeb._enumerate_lang_packed()
        self.sent = []
        real = self.keeb.hid.send_and_read_validate

        def record(data, *a, **k):
            self.sent.append(bytes(data))
            return real(data, *a, **k)
        self.keeb.hid.send_and_read_validate = record

    def test_upload_bytes(self):
        cells = ul.encode({"KC_A": "a"})
        ok, msg = self.keeb.write_user_lang(2, "kwGB", cells)
        self.assertTrue(ok, msg)
        lang_idx, country_idx = ul.check_code("kwGB")
        # begin: report id, cmd, op, slot, flags, code, ISO indexes
        self.assertEqual(self.sent[0][1:11], bytes([Cmd.USER_LANG.value, UserLang.OP_BEGIN, 2, 0])
                         + b"kwGB" + bytes([lang_idx, country_idx]))
        ours = [s for s in self.sent if len(s) > 3 and s[1] == Cmd.USER_LANG.value]
        chunks = [s for s in ours if s[2] == UserLang.OP_DATA]
        self.assertEqual(len(chunks), -(-UserLang.CELLS_BYTES // UserLang.MAX_CHUNK))   # 62
        self.assertEqual(chunks[1][4:7], bytes([56, 0, 56]))                             # offset LE, length
        commit = next(s for s in ours if s[2] == UserLang.OP_COMMIT)
        self.assertEqual(commit[4:8], ul.crc(cells).to_bytes(4, "little"))

    def test_round_trip_new_code(self):
        cells = ul.encode({"KC_Q": {"normal": "q", "altgr": "@"}})
        ok, msg = self.keeb.write_user_lang(0, "kwGB", cells)
        self.assertTrue(ok, msg)
        self.assertIn("kwGB", self.keeb.get_lang_list())          # appended to the cmd 27 list
        ok, info = self.keeb.get_user_lang_info(0)
        self.assertTrue(ok)
        self.assertEqual((info["filled"], info["override"], info["code"], info["lang_number"]),
                         (True, False, "kwGB", 161))
        self.assertEqual(self.keeb.read_user_lang(0), (True, cells))
        ok, _ = self.keeb.change_language("kwGB")
        self.assertTrue(ok)
        self.assertEqual(self.keeb.clear_user_lang(0)[0], True)
        self.assertNotIn("kwGB", self.keeb.get_lang_list())
        self.assertFalse(self.keeb.get_user_lang_info(0)[1]["filled"])

    def test_override_rules(self):
        cells = ul.encode({"KC_A": "a"})
        ok, msg = self.keeb.write_user_lang(0, "frFR", cells)
        self.assertFalse(ok)
        self.assertIn("already has this code", msg)
        ok, msg = self.keeb.write_user_lang(0, "kwGB", cells, override=True)
        self.assertFalse(ok)
        self.assertIn("no built-in language", msg)
        ok, msg = self.keeb.write_user_lang(0, "frFR", cells, override=True)
        self.assertTrue(ok, msg)
        self.assertEqual(self.keeb.get_lang_list().count("frFR"), 1)    # no second entry
        ok, msg = self.keeb.write_user_lang(1, "frFR", cells, override=True)
        self.assertFalse(ok)                                           # two slots, one code

    def test_the_keyboard_checks_crc_and_legends(self):
        cells = bytearray(ul.encode({"KC_A": "a"}))
        cells[0:4] = (0x08).to_bytes(4, "little")                       # a placement code
        ok, msg = self.keeb.write_user_lang(0, "kwGB", bytes(cells))
        self.assertFalse(ok)
        self.assertIn("legend", msg)
        self.assertFalse(self.keeb.get_user_lang_info(0)[1]["filled"])  # a refused commit leaves it empty

    def test_a_repeated_chunk_or_commit_is_answered_ok(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertEqual(self.keeb._user_lang_cmd(UserLang.OP_BEGIN, 0, 0, *b"kwGB",
                                                  *ul.check_code("kwGB"))[0], UserLang.OK)
        first = cells[:56]
        for _ in range(2):   # the host lost the reply and sends the chunk again
            self.assertEqual(self.keeb._user_lang_cmd(UserLang.OP_DATA, 0, 0, 0, 56, *first)[0],
                             UserLang.OK)
        for off in range(56, len(cells), 56):
            chunk = cells[off:off + 56]
            self.keeb._user_lang_cmd(UserLang.OP_DATA, 0, off & 0xFF, off >> 8, len(chunk), *chunk)
        crc = ul.crc(cells).to_bytes(4, "little")
        for _ in range(2):
            self.assertEqual(self.keeb._user_lang_cmd(UserLang.OP_COMMIT, 0, *crc)[0], UserLang.OK)
        self.assertEqual(self.keeb.read_user_lang(0), (True, cells))

    def test_a_nack_reading_ok_is_no_answer(self):
        self.keeb.hid.send_and_read_validate = lambda *a, **k: (
            True, bytes([0x50, Cmd.USER_LANG.value, ord("!")]) + bytes(61))
        ok, msg = self.keeb.clear_user_lang(0)
        self.assertFalse(ok)
        self.assertIn("did not answer", msg)
        self.assertFalse(self.keeb.get_user_lang_info(0)[0])

    def test_a_refused_info_request_is_not_an_empty_slot(self):
        self.keeb.hid.send_and_read_validate = lambda *a, **k: (
            True, bytes([0x50, Cmd.USER_LANG.value, ord("!"), 10, 0]) + bytes(59))
        ok, msg = self.keeb.get_user_lang_info(0)
        self.assertFalse(ok)
        self.assertIn(UserLang.ERRORS[10], msg)

    def test_a_late_read_reply_is_not_taken_for_an_info_or_a_begin(self):
        # A READ reply for slot 0 that arrives when INFO or BEGIN waits for its own.
        late = bytes([0x50, Cmd.USER_LANG.value, ord("."), UserLang.OK, 0, 0, 0, 56]) + bytes(56)
        self.keeb.hid.send_and_read_validate = lambda *a, **k: (True, late)
        self.keeb.hid.drain_replies = mock.Mock(return_value=1)
        ok, msg = self.keeb.get_user_lang_info(0)
        self.assertFalse(ok)
        self.assertIn("did not answer", msg)
        ok, msg = self.keeb.write_user_lang(0, "kwGB", ul.encode({"KC_A": "a"}))
        self.assertFalse(ok)
        self.assertIn("did not answer the start of the upload", msg)
        self.keeb.hid.drain_replies.assert_called()     # the next request discards the queue

    def test_a_late_read_reply_is_not_taken_for_the_next_chunk(self):
        cells = ul.encode({"KC_A": "a", "KC_Z": "z"})
        self.assertTrue(self.keeb.write_user_lang(0, "kwGB", cells)[0])
        real = self.keeb.hid.send_and_read_validate
        stale = []

        def late(data, *a, **k):
            result, reply = real(data, *a, **k)
            if data[2] == UserLang.OP_READ and data[4] == UserLang.MAX_CHUNK and not stale:
                stale.append(1)       # the reply to the first chunk arrives here instead
                return real(bytes(data[:4]) + b"\x00\x00" + bytes(data[6:]), *a, **k)
            return result, reply
        self.keeb.hid.send_and_read_validate = late
        self.keeb.hid.drain_replies = mock.Mock(return_value=1)
        self.assertEqual(self.keeb.read_user_lang(0), (True, cells))
        self.assertEqual(stale, [1])
        self.keeb.hid.drain_replies.assert_called_once()   # the reply it skipped is discarded

    def test_argument_checks_stay_on_the_host(self):
        self.sent.clear()
        self.assertFalse(self.keeb.write_user_lang(3, "kwGB", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(0, "EUes", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(0, "kwGB", b"short")[0])
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
