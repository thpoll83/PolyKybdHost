"""User language slots (cmd 51, protocol v48 form): the gate, the wire bytes and the round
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
        self.assertEqual(USER_LANG_MIN_PROTOCOL, 48)   # the 9-byte tag form
        self.assertEqual(FEATURE_MIN_PROTOCOL["user_lang"], USER_LANG_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(USER_LANG_MIN_PROTOCOL - 1, "user_lang"))
        self.assertGreaterEqual(__protocol__, USER_LANG_MIN_PROTOCOL)

    def test_old_firmware_refuses_without_touching_the_device(self):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = USER_LANG_MIN_PROTOCOL - 1
        keeb.hid = mock.MagicMock()
        for call in (lambda: keeb.get_user_lang_info(0), lambda: keeb.clear_user_lang(0),
                     lambda: keeb.read_user_lang(0),
                     lambda: keeb.write_user_lang(0, "la-VA", bytes(UserLang.CELLS_BYTES))):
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
        ok, msg = self.keeb.write_user_lang(2, "haw-NZ", cells)
        self.assertTrue(ok, msg)
        # begin: report id, cmd, op, slot, flags, the 9-byte tag
        self.assertEqual(self.sent[0][1:14], bytes([Cmd.USER_LANG.value, UserLang.OP_BEGIN, 2, 0])
                         + b"haw\0\0\0\0NZ")
        ours = [s for s in self.sent if len(s) > 3 and s[1] == Cmd.USER_LANG.value]
        chunks = [s for s in ours if s[2] == UserLang.OP_DATA]
        self.assertEqual(len(chunks), -(-UserLang.CELLS_BYTES // UserLang.MAX_CHUNK))   # 62
        self.assertEqual(chunks[1][4:7], bytes([56, 0, 56]))                             # offset LE, length
        commit = next(s for s in ours if s[2] == UserLang.OP_COMMIT)
        self.assertEqual(commit[4:8], ul.crc(cells).to_bytes(4, "little"))

    def test_round_trip_new_language(self):
        cells = ul.encode({"KC_Q": {"normal": "q", "altgr": "@"}})
        ok, msg = self.keeb.write_user_lang(0, "la-VA", cells)
        self.assertTrue(ok, msg)
        # The keyboard lists the slot as "qaZZ"; the host names it after its tag.
        self.assertIn("qaZZ", self.fw.languages)
        self.assertIn("laVA", self.keeb.get_lang_list())
        self.assertNotIn("qaZZ", self.keeb.get_lang_list())
        self.assertEqual(self.keeb.lang_tag("laVA"), "la-VA")
        ok, info = self.keeb.get_user_lang_info(0)
        self.assertTrue(ok)
        self.assertEqual((info["filled"], info["override"], info["tag"], info["code"],
                          info["lang_number"]), (True, False, "la-VA", "laVA", UserLang.FIRST_LANG16))
        self.assertEqual(self.keeb.read_user_lang(0), (True, cells))
        ok, _ = self.keeb.change_language("laVA")              # sent to the keyboard as qaZZ
        self.assertTrue(ok)
        self.assertEqual(self.fw.lang, "qaZZ")
        self.assertEqual(self.keeb.query_current_lang(), (True, "laVA"))
        self.assertEqual(self.keeb.clear_user_lang(0)[0], True)
        self.assertNotIn("laVA", self.keeb.get_lang_list())
        self.assertFalse(self.keeb.get_user_lang_info(0)[1]["filled"])

    def test_numbers_are_fixed(self):
        for slot in range(UserLang.SLOTS):
            ok, info = self.keeb.get_user_lang_info(slot)
            self.assertTrue(ok)
            self.assertEqual(info["lang_number"], 8189 + slot)

    def test_a_wide_override_base_reads_back(self):
        # v49: a built-in at 255 or 300 is a real base, and [19] has no byte form for 300.
        self.fw._user_lang(bytes([0, Cmd.USER_LANG.value, UserLang.OP_INFO, 0]) + bytes(60))
        for base, legacy in ((255, UserLang.NO_BASE), (300, UserLang.NO_BASE), (2, 2)):
            self.fw.user_slots[0] = {"tag": "fr-FR", "code": "frFR", "override": True,
                                     "base": base, "cells": b"", "crc": 0}
            reply = self.fw._user_lang(bytes([0, Cmd.USER_LANG.value, UserLang.OP_INFO, 0])
                                       + bytes(60))
            self.assertEqual(reply[19], legacy)
            ok, info = self.keeb.get_user_lang_info(0)
            self.assertTrue(ok, info)
            self.assertEqual(info["base_lang"], base)

    def test_the_mock_sends_more_than_255_languages(self):
        codes = ["enUS", "deDE", "frFR"] * 100
        fw = MockFirmware(__protocol__, languages=codes)
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.hid = MockHidHelper(fw, DeviceSettings())
        keeb.protocol_version = __protocol__
        self.assertTrue(keeb._enumerate_lang_packed()[0])
        self.assertEqual(keeb.get_lang_list(), codes)

    def test_protocol_48_reports_the_byte_numbers(self):
        # Firmware v48 has no 16-bit fields: the host reads [19] and [24].
        self.fw.protocol = 48
        self.keeb.protocol_version = 48
        self.assertTrue(self.keeb.write_user_lang(0, "fr-FR", ul.encode({"KC_A": "a"}),
                                                  override=True)[0])
        for slot in range(UserLang.SLOTS):
            ok, info = self.keeb.get_user_lang_info(slot)
            self.assertTrue(ok)
            self.assertEqual(info["lang_number"], 252 + slot)
        self.assertEqual(self.keeb.get_user_lang_info(0)[1]["base_lang"], 2)
        self.assertIsNone(self.keeb.get_user_lang_info(1)[1]["base_lang"])

    def test_a_three_letter_language_takes_a_built_ins_two_letter_code(self):
        # Hawaiian is "hwUS" (tag "haw-US") in the built-in list; a slot "haw-NZ" is
        # listed as "hwNZ".
        self.fw.languages = ["enUS", "hwUS"]   # no slot written yet: the built-in list
        self.keeb._enumerate_lang_list()
        self.assertTrue(self.keeb.write_user_lang(1, "haw-NZ", ul.encode({"KC_A": "a"}))[0])
        self.assertIn("hwNZ", self.keeb.get_lang_list())
        self.assertEqual(self.keeb.lang_tag("hwNZ"), "haw-NZ")

    def test_a_tag_with_no_alias_keeps_the_fixed_code(self):
        self.assertTrue(self.keeb.write_user_lang(1, "chr-US", ul.encode({"KC_A": "a"}))[0])
        self.assertIn("qbZZ", self.keeb.get_lang_list())
        self.assertEqual(self.keeb.lang_tag("qbZZ"), "chr-US")

    def test_an_alias_stays_with_its_slot(self):
        # sr-Latn-RS and sr-Cyrl-RS both make "srRS": the slot that had it keeps it,
        # also when the other slot comes first, so a tray entry never changes slot.
        cells = ul.encode({"KC_A": "a"})
        self.assertTrue(self.keeb.write_user_lang(1, "sr-Latn-RS", cells)[0])
        self.assertEqual(self.keeb.lang_tag("srRS"), "sr-Latn-RS")
        self.assertTrue(self.keeb.write_user_lang(0, "sr-Cyrl-RS", cells)[0])
        self.assertEqual(self.keeb.lang_tag("srRS"), "sr-Latn-RS")
        self.assertEqual(self.keeb.lang_tag("qaZZ"), "sr-Cyrl-RS")

    def test_a_relist_without_the_alias_leaves_a_listed_current_language(self):
        self.keeb._to_device = {"laVA": "qaZZ"}
        self.keeb._from_device = {"qaZZ": "laVA"}
        self.keeb.current_lang = "laVA"
        self.keeb.all_languages = ["enUS", "qaZZ"]
        self.keeb.lang_tags = {"enUS": "en-US"}    # the slot's tag could not be read
        self.keeb._apply_slot_aliases()
        self.assertEqual(self.keeb.current_lang, "qaZZ")
        self.assertIn(self.keeb.current_lang, self.keeb.all_languages)

    def test_an_override_names_its_built_in_when_cmd_27_skipped_one(self):
        # cmd 27 dropped language number 1 (unknown to this host): number 2 is still frFR
        self.keeb.all_languages = ["enUS", "frFR", "deDE"]
        self.keeb.lang_tags = {}
        self.keeb._lang_skipped = [1]
        self.keeb._apply_slot_aliases()
        self.assertEqual(self.keeb._slot_code(0, 2), "frFR")
        self.assertEqual(self.keeb._slot_code(0, 3), "deDE")
        self.assertEqual(self.keeb._slot_code(0, 1), "qaZZ")   # the unknown one

    def test_override_rules(self):
        cells = ul.encode({"KC_A": "a"})
        ok, msg = self.keeb.write_user_lang(0, "fr-FR", cells)
        self.assertFalse(ok)
        self.assertIn("already has this tag", msg)
        ok, msg = self.keeb.write_user_lang(0, "la-VA", cells, override=True)
        self.assertFalse(ok)
        self.assertIn("no built-in language", msg)
        ok, msg = self.keeb.write_user_lang(0, "fr-FR", cells, override=True)
        self.assertTrue(ok, msg)
        self.assertEqual(self.keeb.get_lang_list().count("frFR"), 1)    # no second entry
        ok, info = self.keeb.get_user_lang_info(0)
        self.assertEqual((info["code"], info["base_lang"]), ("frFR", 2))
        ok, msg = self.keeb.write_user_lang(1, "fr-FR", cells, override=True)
        self.assertFalse(ok)                                           # two slots, one tag

    def test_the_keyboard_checks_crc_and_legends(self):
        cells = bytearray(ul.encode({"KC_A": "a"}))
        cells[0:4] = (0x08).to_bytes(4, "little")                       # a placement code
        ok, msg = self.keeb.write_user_lang(0, "la-VA", bytes(cells))
        self.assertFalse(ok)
        self.assertIn("legend", msg)
        self.assertFalse(self.keeb.get_user_lang_info(0)[1]["filled"])  # a refused commit leaves it empty

    def test_a_repeated_chunk_or_commit_is_answered_ok(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertEqual(self.keeb._user_lang_cmd(UserLang.OP_BEGIN, 0, 0,
                                                  *ul.check_tag("la-VA"))[0], UserLang.OK)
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
        ok, msg = self.keeb.write_user_lang(0, "la-VA", ul.encode({"KC_A": "a"}))
        self.assertFalse(ok)
        self.assertIn("did not answer the start of the upload", msg)
        self.keeb.hid.drain_replies.assert_called()     # the next request discards the queue

    def test_a_late_read_reply_is_not_taken_for_the_next_chunk(self):
        cells = ul.encode({"KC_A": "a", "KC_Z": "z"})
        self.assertTrue(self.keeb.write_user_lang(0, "la-VA", cells)[0])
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
        self.assertFalse(self.keeb.write_user_lang(3, "la-VA", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(0, "laVA", bytes(UserLang.CELLS_BYTES))[0])   # a code
        self.assertFalse(self.keeb.write_user_lang(0, "EU-es", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(0, "la-VA", b"short")[0])
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
