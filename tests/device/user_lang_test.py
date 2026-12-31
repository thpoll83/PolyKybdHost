"""User languages (cmd 51, protocol v48 form; 16 of them and cmd 53 op 4 from v51): the
gate, the wire bytes and the round trip against the emulated keyboard. Firmware: qmk_firmware keyboards/polykybd/
keys_com/user_lang.c and base/user_lang_store.h."""

import unittest
import unittest.mock as mock

from polyhost.device.command_ids import Cmd, LangSet, UserLang
from polyhost.device.hid_fw_up import FW_UP_MAX_SIZE, fw_up_max_size
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.poly_kybd import (FEATURE_MIN_PROTOCOL, PACKED_LANG_LIST_RETIRED_PROTOCOL,
                                       USER_LANG16_MIN_PROTOCOL,
                                       USER_LANG_MIN_PROTOCOL, PolyKybd, protocol_supports)
from polyhost.services import user_lang_outputs, user_lang_picture
from polyhost.services import user_languages as ul
from polyhost.settings import PolySettings
from polyhost._version import __protocol__


class UserLangGateTest(unittest.TestCase):
    def test_feature_threshold(self):
        self.assertEqual(USER_LANG_MIN_PROTOCOL, 48)   # the 9-byte tag form
        self.assertEqual(FEATURE_MIN_PROTOCOL["user_lang"], USER_LANG_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(USER_LANG_MIN_PROTOCOL - 1, "user_lang"))
        self.assertGreaterEqual(__protocol__, USER_LANG_MIN_PROTOCOL)

    def test_sixteen_user_languages_from_protocol_51(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["user_lang16"], USER_LANG16_MIN_PROTOCOL)
        self.assertEqual(USER_LANG16_MIN_PROTOCOL, 51)
        self.assertGreaterEqual(__protocol__, USER_LANG16_MIN_PROTOCOL)
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        for protocol, count in ((47, 0), (48, 3), (50, 3), (51, 16)):
            keeb.protocol_version = protocol
            self.assertEqual(keeb.user_lang_count, count, protocol)

    def test_language_numbers_by_protocol(self):
        self.assertEqual([UserLang.lang_number(i, 48) for i in range(3)], [252, 253, 254])
        self.assertEqual([UserLang.lang_number(i, 50) for i in range(3)], [8189, 8190, 8191])
        self.assertEqual([UserLang.lang_number(i, 51) for i in (0, 12, 13, 15)],
                         [8176, 8188, 8189, 8191])
        self.assertEqual([UserLang.slot_code(i) for i in (0, 2, 13, 15)],
                         ["qaZZ", "qcZZ", "qnZZ", "qpZZ"])
        self.assertTrue(UserLang.is_slot_code("qpZZ"))
        self.assertFalse(UserLang.is_slot_code("qqZZ"))

    def test_firmware_upload_limit_matches_the_firmware(self):
        # qmk lib/drivers/fw_staging.h FW_UP_MAX_SIZE: 16 user language sectors from v51.
        self.assertEqual([fw_up_max_size(p) for p in (None, 50, 51, 52)],
                         [0x1F0000, 0x1F0000, 0x1E3000, FW_UP_MAX_SIZE])
        self.assertEqual(FW_UP_MAX_SIZE, 0x1D3000)

    def test_core_count_reads_no_device(self):
        from types import SimpleNamespace
        from polyhost.core.poly_core import PolyCore

        class NoIO:
            protocol_version = None

            def supports(self, _f):
                raise AssertionError("the core count must not query the keyboard")
        core = SimpleNamespace(keeb=NoIO())
        count = lambda: PolyCore._user_lang_count(core)          # noqa: E731
        err = lambda s: PolyCore._user_lang_index_error(core, s)  # noqa: E731
        core._user_lang_count = count
        self.assertEqual(count(), 16)       # unknown: the device call checks again
        core.keeb.protocol_version = 50
        self.assertEqual(count(), 3)
        self.assertIsNone(err(2))
        self.assertIn("0 to 2", err(3))
        core.keeb.protocol_version = 47
        self.assertEqual(count(), 0)
        self.assertIsNone(err(1))           # the device refuses with its update message
        core.keeb.protocol_version = 51
        self.assertIsNone(err(15))
        self.assertIn("0 to 15", err(16))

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
        self.keeb._enumerate_lang_list()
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
                          info["lang_number"]), (True, False, "la-VA", "laVA", UserLang.FIRST_LANG_V51))
        self.assertEqual(self.keeb.read_user_lang(0), (True, cells))
        ok, _ = self.keeb.change_language("laVA")              # sent to the keyboard as qaZZ
        self.assertTrue(ok)
        self.assertEqual(self.fw.lang, "qaZZ")
        self.assertEqual(self.keeb.query_current_lang(), (True, "laVA"))
        self.assertEqual(self.keeb.clear_user_lang(0)[0], True)
        self.assertNotIn("laVA", self.keeb.get_lang_list())
        self.assertFalse(self.keeb.get_user_lang_info(0)[1]["filled"])

    def test_numbers_are_fixed(self):
        for slot in range(UserLang.COUNT_V51):
            ok, info = self.keeb.get_user_lang_info(slot)
            self.assertTrue(ok)
            self.assertEqual(info["lang_number"], 8176 + slot)

    def test_protocol_50_has_three_user_languages(self):
        self.fw.protocol = 50
        self.keeb.protocol_version = 50
        for slot in range(UserLang.COUNT_V48):
            ok, info = self.keeb.get_user_lang_info(slot)
            self.assertTrue(ok, info)
            self.assertEqual(info["lang_number"], 8189 + slot)
        self.sent.clear()
        ok, msg = self.keeb.get_user_lang_info(3)
        self.assertFalse(ok)
        self.assertIn("0 to 2", msg)
        self.assertEqual(self.sent, [])
        # The v50 list: op 4 is never sent, and a user language comes from op 0.
        self.assertTrue(self.keeb.write_user_lang(2, "la-VA", ul.encode({"KC_A": "a"}))[0])
        self.assertIn("laVA", self.keeb.get_lang_list())
        self.assertFalse(any(s[1] == Cmd.LANG_SET.value and s[2] == LangSet.OP_USER_LANGS
                             for s in self.sent))

    def test_the_byte_form_is_only_for_the_numbers_of_protocol_49(self):
        # info [24]: 252..254 for 8189..8191 (index 13..15 from v51), else 0xFF.
        def info(slot):
            return self.fw._user_lang(bytes([0, Cmd.USER_LANG.value, UserLang.OP_INFO, slot])
                                      + bytes(60))
        self.assertEqual(info(0)[5], UserLang.COUNT_V51)
        self.assertEqual([info(i)[24] for i in (0, 12, 13, 14, 15)],
                         [0xFF, 0xFF, 252, 253, 254])

    def test_a_user_language_past_index_2_is_listed_with_op_4(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertTrue(self.keeb.write_user_lang(7, "la-VA", cells)[0])
        self.assertTrue(self.keeb.write_user_lang(15, "fr-FR", cells, override=True)[0])
        # cmd 27 and cmd 53 op 0 list only index 0..2, as the firmware does
        self.assertNotIn("qhZZ", self.fw._listed_languages())
        self.assertTrue(any(s[1] == Cmd.LANG_SET.value and s[2] == LangSet.OP_USER_LANGS
                            for s in self.sent))
        langs = self.keeb.get_lang_list()
        self.assertIn("laVA", langs)
        self.assertEqual(langs.count("frFR"), 1)            # an override is no new entry
        self.assertEqual(self.keeb.lang_tag("laVA"), "la-VA")
        ok, info = self.keeb.get_user_lang_info(7)
        self.assertEqual((info["code"], info["lang_number"]), ("laVA", 8183))
        self.assertTrue(self.keeb.change_language("laVA")[0])
        self.assertEqual(self.fw.lang, "qhZZ")                # the fixed code of index 7
        self.assertEqual(self.keeb.query_current_lang(), (True, "laVA"))
        self.assertTrue(self.keeb.clear_user_lang(7)[0])
        self.assertNotIn("laVA", self.keeb.get_lang_list())

    def test_op_4_pages(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertTrue(self.keeb.write_user_lang(4, "chr-US", cells)[0])
        self.assertTrue(self.keeb.write_user_lang(13, "fr-FR", cells, override=True)[0])
        self.sent.clear()
        entries, why = self.keeb._read_user_langs()
        self.assertIsNone(why)
        self.assertEqual(entries, [
            {"index": 4, "code": "qeZZ", "tag": "chr-US", "override": False},
            {"index": 13, "code": "frFR", "tag": "fr-FR", "override": True}])
        pages = [s for s in self.sent if s[1] == Cmd.LANG_SET.value]
        self.assertEqual([s[3] | (s[4] << 8) for s in pages], [0, 4, 8, 12])

    def test_the_tag_of_a_user_language_only(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertTrue(self.keeb.write_user_lang(7, "la-VA", cells)[0])
        self.assertTrue(self.keeb.write_user_lang(15, "fr-FR", cells, override=True)[0])
        tag = self.keeb.user_lang_tag
        self.assertEqual((tag("laVA"), tag("frFR")), ("la-VA", "fr-FR"))
        self.assertEqual((tag("deDE"), tag(None)), (None, None))
        self.assertTrue(self.keeb.clear_user_lang(15)[0])
        self.assertIsNone(tag("frFR"))                       # the built-in again

    def test_a_bad_op_4_page_is_refused(self):
        self.assertTrue(self.keeb.write_user_lang(5, "chr-US", ul.encode({"KC_A": "a"}))[0])
        real = self.keeb.hid.send_and_read_validate

        def bad(change):
            def send(data, *a, **k):
                result, reply = real(data, *a, **k)
                if data[1] == Cmd.LANG_SET.value and data[2] == LangSet.OP_USER_LANGS:
                    reply = bytearray(reply)
                    change(reply)
                return result, reply
            return send

        def wrong_code(r):     # index 5's entry is the second of the page at 4
            if r[3] == 4:
                r[6 + 14 + 1:6 + 14 + 5] = b"qaZZ"

        def wrong_count(r):
            r[4] = 3

        def data_in_an_empty_entry(r):
            if r[3] == 0:
                r[6 + 5] = ord("x")
        for change in (wrong_code, wrong_count, data_in_an_empty_entry):
            self.keeb.hid.send_and_read_validate = bad(change)
            entries, why = self.keeb._read_user_langs()
            self.assertIsNone(entries, change.__name__)
            self.assertTrue(why)
        self.keeb.hid.send_and_read_validate = real

    def _break_ops(self, *ops, times=1):
        """Answer the next `times` requests of each cmd 53 op in `ops` with a NACK."""
        real = self.keeb.hid.send_and_read_validate
        left = {op: times for op in ops}

        def send(data, *a, **k):
            result, reply = real(data, *a, **k)
            op = data[2] if data[1] == Cmd.LANG_SET.value else None
            if op in left and left[op] > 0:
                left[op] -= 1
                reply = bytearray(reply)
                reply[2] = ord("!")
            return result, reply
        self.keeb.hid.send_and_read_validate = send

    def test_op_4_tags_count_when_the_built_in_tags_fail(self):
        self.assertTrue(self.keeb.write_user_lang(7, "la-VA", ul.encode({"KC_A": "a"}))[0])
        self._break_ops(LangSet.OP_TAGS, LangSet.OP_TAG_INFO, times=99)
        ok, _msg = self.keeb._enumerate_lang_list()
        self.assertTrue(ok)
        self.assertIn("laVA", self.keeb.get_lang_list())
        self.assertEqual(self.keeb.lang_tag("laVA"), "la-VA")

    def test_a_failed_op_4_is_read_again_before_cmd_27(self):
        self.assertTrue(self.keeb.write_user_lang(7, "la-VA", ul.encode({"KC_A": "a"}))[0])
        self._break_ops(LangSet.OP_USER_LANGS, times=1)
        ok, _msg = self.keeb._enumerate_lang_list()
        self.assertTrue(ok)
        self.assertIn("laVA", self.keeb.get_lang_list())   # cmd 27 would leave it out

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
        proto = PACKED_LANG_LIST_RETIRED_PROTOCOL - 1      # the last one with cmd 27
        fw = MockFirmware(proto, languages=codes)
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.hid = MockHidHelper(fw, DeviceSettings())
        keeb.protocol_version = proto
        self.assertTrue(keeb._enumerate_lang_packed()[0])
        self.assertEqual(keeb.get_lang_list(), codes)

    def test_protocol_48_reports_the_byte_numbers(self):
        # Firmware v48 has no 16-bit fields: the host reads [19] and [24].
        self.fw.protocol = 48
        self.keeb.protocol_version = 48
        self.assertTrue(self.keeb.write_user_lang(0, "fr-FR", ul.encode({"KC_A": "a"}),
                                                  override=True)[0])
        for slot in range(UserLang.COUNT_V48):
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

    def test_outputs_round_trip(self):
        cells = ul.encode({"KC_A": "ŧ"})
        data = user_lang_outputs.encode({0: (user_lang_outputs.UNICODE, None),
                                         4: (user_lang_outputs.REMAP, (0x1D, 2))}, {})
        self.assertTrue(self.keeb.write_user_lang(3, "la-VA", cells, False, data)[0])
        info = self.keeb.get_user_lang_info(3)[1]
        self.assertEqual((info["output_length"], info["output_crc"]),
                         (len(data), int.from_bytes(data[-4:], "little")))
        self.assertEqual(self.keeb.read_user_lang_outputs(3, len(data)), (True, data))
        begin = next(s for s in self.sent if s[1] == Cmd.USER_LANG.value and s[2] == UserLang.OP_OUT_BEGIN)
        self.assertEqual(begin[3:6], bytes([3, len(data), 0]))
        # New legends drop the outputs of the old ones.
        self.assertTrue(self.keeb.write_user_lang(3, "la-VA", cells)[0])
        self.assertEqual(self.keeb.get_user_lang_info(3)[1]["output_length"], 0)

    def test_shift_altgr_needs_protocol_55(self):
        keys = {"KC_A": {"altgr": "ą", "shift_altgr": "Ą", "output": "legend"}}
        legends, outputs = user_lang_outputs.split(keys)
        cells, data = ul.encode(legends), user_lang_outputs.encode(outputs, legends)
        self.assertTrue(self.keeb.write_user_lang(3, "la-VA", cells, False, data)[0])
        self.assertEqual(self.keeb.read_user_lang_outputs(3, len(data)), (True, data))
        self.keeb.protocol_version = 54
        self.sent.clear()
        for ok, msg in (self.keeb.write_user_lang(3, "la-VA", cells, False, data),
                        self.keeb.write_user_lang_outputs(3, data)):
            self.assertFalse(ok)
            self.assertIn("v55", msg)
        self.assertEqual(self.sent, [])                # the slot keeps what it has

    def test_damaged_outputs_and_an_empty_slot_are_refused(self):
        ok, msg = self.keeb.write_user_lang_outputs(3, bytes(70))
        self.assertFalse(ok)
        self.assertIn("no upload", msg)
        ok, msg = self.keeb.write_user_lang(3, "la-VA", ul.encode({"KC_A": "a"}), False, bytes(70))
        self.assertFalse(ok)
        self.assertIn("damaged", msg)
        self.assertIn("What the keys type was not stored", msg)

    def test_the_typing_mode(self):
        self.assertEqual(self.keeb.set_user_lang_typing(UserLang.TYPE_ALL), (True, ""))
        self.assertEqual(self.fw.user_lang_typing, UserLang.TYPE_ALL)
        self.assertEqual(self.keeb.set_user_lang_typing(UserLang.TYPE_LEGENDS), (True, ""))
        self.assertEqual(self.keeb.set_user_lang_typing(UserLang.TYPE_ALL), (True, ""))
        self.assertFalse(self.keeb.set_user_lang_typing(9)[0])

    def test_outputs_need_protocol_52(self):
        self.keeb.protocol_version = 51
        self.sent.clear()
        for ok, msg in (self.keeb.write_user_lang_outputs(0, b""),
                        self.keeb.read_user_lang_outputs(0, 70), self.keeb.set_user_lang_typing(0)):
            self.assertFalse(ok)
            self.assertIn("too old", msg)
        self.assertEqual(self.sent, [])

    def test_the_chosen_flag(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertTrue(self.keeb.enumerate_lang()[0])
        self.sent.clear()
        number = self.keeb.builtin_codes.index("frFR")
        self.assertTrue(self.keeb.write_user_lang(2, "haw-NZ", cells, flag="frFR")[0])
        self.assertEqual(self.sent[0][1:16], bytes([Cmd.USER_LANG.value, UserLang.OP_BEGIN, 2, 2])
                         + b"haw\0\0\0\0NZ" + number.to_bytes(2, "little"))
        info = self.keeb.get_user_lang_info(2)[1]
        self.assertEqual((info["flag"], info["override"]), ("frFR", False))
        # The next write without one goes back to the keyboard's own choice.
        self.assertTrue(self.keeb.write_user_lang(2, "haw-NZ", cells)[0])
        self.assertIsNone(self.keeb.get_user_lang_info(2)[1]["flag"])
        self.assertIsNone(self.keeb.get_user_lang_info(3)[1]["flag"])         # empty
        self.sent.clear()
        self.assertFalse(self.keeb.write_user_lang(2, "haw-NZ", cells, flag="xxXX")[0])
        self.keeb.protocol_version = 52
        ok, msg = self.keeb.write_user_lang(2, "haw-NZ", cells, flag="frFR")
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        self.assertEqual(self.sent, [])

    def test_the_chosen_writing_direction(self):
        cells = ul.encode({"KC_A": "a"})
        for direction, bit in (("ltr", 0x04), ("rtl", 0x08), (None, 0)):
            self.sent.clear()
            self.assertTrue(self.keeb.write_user_lang(2, "ha-NG", cells, direction=direction)[0])
            self.assertEqual(self.sent[0][1:5], bytes([Cmd.USER_LANG.value, UserLang.OP_BEGIN, 2, bit]))
            self.assertEqual(self.keeb.get_user_lang_info(2)[1]["direction"], direction)
        self.assertIsNone(self.keeb.get_user_lang_info(3)[1]["direction"])     # empty
        self.assertTrue(self.keeb.enumerate_lang()[0])
        self.assertTrue(self.keeb.write_user_lang(2, "ha-NG", cells, flag="frFR", direction="rtl")[0])
        info = self.keeb.get_user_lang_info(2)[1]
        self.assertEqual((info["flag"], info["direction"], info["override"]), ("frFR", "rtl", False))
        # Both bits together are no direction, and the keyboard refuses them.
        for flags, refused in ((0x0C, True), (0x08, False)):
            reply = self.fw._user_lang(bytes([0, Cmd.USER_LANG.value, UserLang.OP_BEGIN, 3, flags])
                                       + b"la\0\0\0\0\0VA" + bytes(50))
            self.assertEqual(reply[3] == UserLang.OK, not refused)
        self.sent.clear()
        self.assertFalse(self.keeb.write_user_lang(2, "ha-NG", cells, direction="up")[0])
        self.keeb.protocol_version = 55
        ok, msg = self.keeb.write_user_lang(2, "ha-NG", cells, direction="rtl")
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        self.assertEqual(self.sent, [])

    def test_a_keyboard_before_protocol_56_tells_no_direction(self):
        self.fw.protocol = self.keeb.protocol_version = 55
        self.assertTrue(self.keeb.write_user_lang(2, "ha-NG", ul.encode({"KC_A": "a"}))[0])
        self.assertIsNone(self.keeb.get_user_lang_info(2)[1]["direction"])

    def test_a_flag_picture_of_its_own(self):
        cells = ul.encode({"KC_A": "a"})
        self.assertTrue(self.keeb.enumerate_lang()[0])
        self.sent.clear()
        data = bytes(range(256)) + bytes(24)
        flag = user_lang_picture.to_flag(data)
        ok, msg = self.keeb.write_user_lang(2, "haw-NZ", cells, flag=flag)
        self.assertTrue(ok, msg)
        self.assertEqual(self.sent[0][4], UserLang.REQ_FLAG)
        self.assertEqual(self.sent[0][14:16], b"\xfe\xff")
        sent = b"".join(bytes(s[7:7 + s[6]]) for s in self.sent
                        if s[1] == Cmd.USER_LANG.value and s[2] == UserLang.OP_DATA)
        self.assertEqual(sent, cells + data + ul.crc(data).to_bytes(4, "little"))
        info = self.keeb.get_user_lang_info(2)[1]
        self.assertEqual((info["flag"], info["picture_crc"]), ("picture", ul.crc(data)))
        self.assertEqual(self.keeb.read_user_lang_picture(2), (True, flag))
        ask = self.keeb._user_lang_cmd
        with mock.patch.object(self.keeb, "_user_lang_cmd", lambda *a: (ask(*a)[0], ask(*a)[1][:42])):
            self.assertFalse(self.keeb.get_user_lang_info(2)[0])      # not "no flag"
        self.assertEqual(self.keeb.read_user_lang(2), (True, cells))
        self.assertTrue(self.keeb.write_user_lang(2, "haw-NZ", cells)[0])
        info = self.keeb.get_user_lang_info(2)[1]
        self.assertEqual((info["flag"], info["picture_crc"]), (None, 0))
        self.assertFalse(self.keeb.read_user_lang_picture(2)[0])
        self.sent.clear()
        self.assertFalse(self.keeb.write_user_lang(2, "haw-NZ", cells, flag="picture:AAAA")[0])
        self.keeb.protocol_version = 53
        for ok, msg in (self.keeb.write_user_lang(2, "haw-NZ", cells, flag=flag),
                        self.keeb.read_user_lang_picture(2)):
            self.assertFalse(ok)
            self.assertIn("too old", msg)
        self.assertEqual(self.sent, [])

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
        self.assertFalse(self.keeb.write_user_lang(16, "la-VA", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(-1, "la-VA", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(0, "laVA", bytes(UserLang.CELLS_BYTES))[0])   # a code
        self.assertFalse(self.keeb.write_user_lang(0, "EU-es", bytes(UserLang.CELLS_BYTES))[0])
        self.assertFalse(self.keeb.write_user_lang(0, "la-VA", b"short")[0])
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
