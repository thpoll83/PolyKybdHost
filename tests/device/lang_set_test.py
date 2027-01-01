"""The language set, cmd 53 (protocol v46+).

The keyboard reports its set version and a CRC32 of its built-in codes. A host whose
res/lang_sets.json has the set uses its own list and reads one report; a set it does
not have is paged with op 1 and checked against the CRC; anything that fails falls back
to the cmd 27 list, which firmware below v46 uses. From v59 the firmware has no cmd 27.
"""
import json
import unittest
import unittest.mock as mock

from polyhost.device.command_ids import Cmd, LangSet, HidId
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper, _reply
from polyhost.device.poly_kybd import (PolyKybd, FEATURE_MIN_PROTOCOL, LANG_SET_MIN_PROTOCOL,
                                       LANG_TAGS_MIN_PROTOCOL, PACKED_LANG_LIST_RETIRED_PROTOCOL,
                                       protocol_supports)
from polyhost.services import iso_lang_country, lang_sets
from tests.device.poly_kybd_mock_test import _ALL_FIRMWARE_LANGS


class _Settings:
    def get(self, key):
        return None


SET1 = lang_sets.codes_of(lang_sets.load(), 1)


def _keyboard(protocol, languages):
    fw = MockFirmware(protocol, languages=list(languages))
    kb = PolyKybd(DeviceSettings(), _Settings())
    kb.hid = MockHidHelper(fw)
    kb.protocol_version = protocol
    return kb, fw


def _cmds(fw):
    """(cmd, op) of every report the host wrote."""
    return [(w[1], w[2]) for w in fw.writes if w and w[0] == HidId.ID_POLYKYBD.value]


class GateTest(unittest.TestCase):
    def test_threshold(self):
        self.assertEqual(LANG_SET_MIN_PROTOCOL, 46)
        self.assertEqual(FEATURE_MIN_PROTOCOL["lang_set"], 46)
        self.assertFalse(protocol_supports(45, "lang_set"))
        self.assertTrue(protocol_supports(46, "lang_set"))


class EnumerateTest(unittest.TestCase):
    def test_known_set_reads_one_report(self):
        kb, fw = _keyboard(46, SET1)
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), SET1)
        sent = [c for c in _cmds(fw) if c[0] != Cmd.GET_LANG.value]
        self.assertEqual(sent, [(Cmd.LANG_SET.value, LangSet.OP_INFO)])

    def test_unknown_set_pages_the_codes(self):
        langs = ["enUS", "deAT", "akGH"] + [f"x{chr(97 + i)}GH" for i in range(20)]
        kb, fw = _keyboard(46, langs)
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), langs)
        pages = [w for w in fw.writes if w[1] == Cmd.LANG_SET.value and w[2] == LangSet.OP_CODES]
        # 23 codes: pages at 0 and 14, first index little-endian in [3..4]
        self.assertEqual([bytes(w[3:5]) for w in pages], [b"\x00\x00", b"\x0e\x00"])
        self.assertNotIn(Cmd.GET_LANG_LIST_PACKED.value, [c[0] for c in _cmds(fw)])

    def test_old_firmware_reads_cmd_27(self):
        kb, fw = _keyboard(45, ["enUS", "deAT"])
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), ["enUS", "deAT"])
        sent = [c[0] for c in _cmds(fw)]
        self.assertIn(Cmd.GET_LANG_LIST_PACKED.value, sent)
        self.assertNotIn(Cmd.LANG_SET.value, sent)

    def test_nack_falls_back_to_cmd_27(self):
        kb, fw = _keyboard(46, ["enUS", "deAT"])
        nack = {Cmd.LANG_SET.value: lambda self, p: _reply(Cmd.LANG_SET.value, False)}
        with mock.patch.dict(MockFirmware._HANDLERS, nack):
            ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), ["enUS", "deAT"])
        self.assertIn(Cmd.GET_LANG_LIST_PACKED.value, [c[0] for c in _cmds(fw)])

    def test_without_cmd_27_a_failed_read_is_repeated_then_reported(self):
        """From protocol 59 the firmware NACKs cmd 27: cmd 53 is read twice, then there is
        no list. One protocol earlier the same keyboard is still listed with cmd 27."""
        nack = {Cmd.LANG_SET.value: lambda self, p: _reply(Cmd.LANG_SET.value, False)}
        for protocol, listed in ((PACKED_LANG_LIST_RETIRED_PROTOCOL - 1, True),
                                 (PACKED_LANG_LIST_RETIRED_PROTOCOL, False)):
            with self.subTest(protocol=protocol), mock.patch.dict(MockFirmware._HANDLERS, nack):
                kb, fw = _keyboard(protocol, ["enUS", "deAT"])
                ok, msg = kb.enumerate_lang()
                self.assertEqual(ok, listed)
                self.assertTrue(msg)
                sent = [c[0] for c in _cmds(fw)]
                self.assertEqual(sent.count(Cmd.LANG_SET.value), 2)
                self.assertEqual(Cmd.GET_LANG_LIST_PACKED.value in sent, listed)

    def test_a_language_outside_the_frozen_table_is_listed(self):
        """A code after set 15 has no index in iso_lang_country.py ("shMM", Shan)."""
        langs = ["enUS", "shMM", "deAT"]
        self.assertNotIn("sh", iso_lang_country.LANG_CODES)
        kb, _fw = _keyboard(PACKED_LANG_LIST_RETIRED_PROTOCOL, langs)
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), langs)
        self.assertTrue(kb.change_language("shMM")[0])

    def test_pages_that_miss_the_crc_fall_back_to_cmd_27(self):
        kb, fw = _keyboard(46, ["enUS", "deAT"])
        real = MockFirmware._HANDLERS[Cmd.LANG_SET.value]

        def wrong_crc(self, p):
            reply = bytearray(real(self, p))
            if p[2] == LangSet.OP_INFO:
                reply[5] ^= 0xFF
            return bytes(reply)
        with mock.patch.dict(MockFirmware._HANDLERS, {Cmd.LANG_SET.value: wrong_crc}):
            ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), ["enUS", "deAT"])
        self.assertIn(Cmd.GET_LANG_LIST_PACKED.value, [c[0] for c in _cmds(fw)])

    def test_user_slot_codes_follow_the_builtins(self):
        kb, fw = _keyboard(46, SET1)
        fw.builtin_languages = list(SET1)
        fw.languages = list(SET1) + ["laVA"]
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), SET1 + ["laVA"])


class LanguageTagProtocolTest(unittest.TestCase):
    """Protocol 47: a 9-byte language tag per language (cmd 53 ops 2 and 3)."""

    def test_threshold(self):
        self.assertEqual(LANG_TAGS_MIN_PROTOCOL, 47)
        self.assertFalse(protocol_supports(46, "lang_tags"))
        self.assertTrue(protocol_supports(47, "lang_tags"))

    def test_record_round_trip(self):
        for tag, raw in (("de-DE", b"de\0\0\0\0\0DE"), ("haw-US", b"haw\0\0\0\0US"),
                         ("sr-Latn-RS", b"sr\0LatnRS")):
            self.assertEqual(lang_sets.tag_record(tag), raw)
            self.assertEqual(lang_sets.tag_from_record(raw), tag)
        for bad in (b"de\0\0\0\0\0de", b"d\0e\0\0\0\0DE", b"de\0\0\0\0\0D", b"\xffe\0\0\0\0\0DE"):
            self.assertIsNone(lang_sets.tag_from_record(bad), bad)

    def test_the_shipped_sets_have_a_tag_per_code(self):
        sets, tags = lang_sets.load(), lang_sets.load_tags()
        newest = lang_sets.newest_version(sets)
        codes = lang_sets.codes_of(sets, newest)
        self.assertEqual(len(tags[newest]), len(codes))
        by_code = dict(zip(codes, tags[newest]))
        self.assertEqual(by_code["hwUS"], "haw-US")
        self.assertEqual(by_code["kbDZ"], "kab-DZ")
        self.assertEqual(by_code["deDE"], "de-DE")

    def test_known_set_reads_two_reports(self):
        kb, fw = _keyboard(47, SET1)
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        sent = [c for c in _cmds(fw) if c[0] != Cmd.GET_LANG.value]
        self.assertEqual(sent, [(Cmd.LANG_SET.value, LangSet.OP_INFO),
                                (Cmd.LANG_SET.value, LangSet.OP_TAG_INFO)])
        self.assertEqual(kb.lang_tag("hwUS"), "haw-US")
        self.assertEqual(kb.lang_tag("enUS"), "en-US")

    def test_unknown_set_pages_the_tags(self):
        langs = ["enUS", "hwUS"] + [f"x{chr(97 + i)}GH" for i in range(5)]
        kb, fw = _keyboard(47, langs)
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        pages = [w for w in fw.writes if w[1] == Cmd.LANG_SET.value and w[2] == LangSet.OP_TAGS]
        self.assertEqual([bytes(w[3:5]) for w in pages], [b"\x00\x00", b"\x06\x00"])
        self.assertEqual(kb.lang_tag("hwUS"), "haw-US")
        self.assertEqual(kb.lang_tag("xeGH"), "xe-GH")

    def test_slot_tags_follow(self):
        kb, fw = _keyboard(47, SET1)
        fw.builtin_languages = list(SET1)
        fw.languages = list(SET1) + ["laVA"]
        real = MockFirmware._HANDLERS[Cmd.LANG_SET.value]

        def cornish(self, p):
            # A slot tag that differs from the code-derived fallback "la-VA".
            reply = bytearray(real(self, p))
            if p[2] == LangSet.OP_TAG_INFO:
                at = 12 + 9 * (reply[11] - 1)
                reply[at:at + 9] = lang_sets.tag_record("lat-VA")
            return bytes(reply)
        with mock.patch.dict(MockFirmware._HANDLERS, {Cmd.LANG_SET.value: cornish}):
            ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.lang_tag("laVA"), "lat-VA")

    def test_a_relist_reuses_paged_tags(self):
        langs = ["enUS", "hwUS"] + [f"x{chr(97 + i)}GH" for i in range(5)]
        kb, fw = _keyboard(47, langs)
        kb.enumerate_lang()
        before = len([w for w in fw.writes if w[1] == Cmd.LANG_SET.value and w[2] == LangSet.OP_TAGS])
        kb.enumerate_lang()
        after = len([w for w in fw.writes if w[1] == Cmd.LANG_SET.value and w[2] == LangSet.OP_TAGS])
        self.assertEqual(before, after)
        self.assertEqual(kb.lang_tag("hwUS"), "haw-US")

    def test_tags_are_dropped_when_older_firmware_connects(self):
        kb, fw = _keyboard(47, SET1)
        kb.enumerate_lang()
        self.assertEqual(kb.lang_tag("hwUS"), "haw-US")
        kb.hid = MockHidHelper(MockFirmware(45, languages=list(SET1)))
        kb.protocol_version = 45
        ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.lang_tag("hwUS"), "hw-US")

    def test_protocol_46_reads_no_tags(self):
        kb, fw = _keyboard(46, SET1)
        kb.enumerate_lang()
        self.assertNotIn((Cmd.LANG_SET.value, LangSet.OP_TAG_INFO), _cmds(fw))
        self.assertEqual(kb.lang_tag("hwUS"), "hw-US")

    def test_bad_tags_keep_the_language_list(self):
        kb, fw = _keyboard(47, SET1)
        real = MockFirmware._HANDLERS[Cmd.LANG_SET.value]

        def wrong_crc(self, p):
            reply = bytearray(real(self, p))
            if p[2] == LangSet.OP_TAG_INFO:
                reply[5] ^= 0xFF
            return bytes(reply)
        with mock.patch.dict(MockFirmware._HANDLERS, {Cmd.LANG_SET.value: wrong_crc}):
            ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        self.assertEqual(kb.get_lang_list(), SET1)
        self.assertEqual(kb.lang_tags, {})


class ReviewFixTest(unittest.TestCase):
    def test_a_short_page_falls_back_to_cmd_27(self):
        langs = SET1[:23]          # no set has these 23 alone, so the host pages them
        kb, fw = _keyboard(46, langs)
        real = MockFirmware._HANDLERS[Cmd.LANG_SET.value]

        def one_per_page(self, p):
            reply = bytearray(real(self, p))
            if p[2] == LangSet.OP_CODES:
                reply[5] = 1                    # structurally valid, but not a full page
            return bytes(reply)
        with mock.patch.dict(MockFirmware._HANDLERS, {Cmd.LANG_SET.value: one_per_page}):
            ok, _msg = kb.enumerate_lang()
        self.assertTrue(ok)
        pages = [w for w in fw.writes if w[1] == Cmd.LANG_SET.value and w[2] == LangSet.OP_CODES]
        self.assertEqual(len(pages), 1)         # refused at the first short page
        self.assertIn(Cmd.GET_LANG_LIST_PACKED.value, [c[0] for c in _cmds(fw)])

    def test_codes_need_an_iso_country(self):
        raw = b"enUSdeXX"
        self.assertEqual(PolyKybd._codes(raw, 1), ["enUS"])
        self.assertIsNone(PolyKybd._codes(raw, 2))         # XX is no ISO 3166 country
        self.assertIsNone(PolyKybd._codes(b"en/S", 1))
        self.assertIsNone(PolyKybd._codes(b"ENUS", 1))

    def test_relist_after_a_slot_change_uses_the_language_set(self):
        kb, fw = _keyboard(46, SET1)
        kb._relist_after(True, "ok")
        sent = [c for c in _cmds(fw)]
        self.assertIn((Cmd.LANG_SET.value, LangSet.OP_INFO), sent)
        self.assertNotIn(Cmd.GET_LANG_LIST_PACKED.value, [c[0] for c in sent])

    def test_an_overflowing_version_reads_every_set_as_unknown(self):
        import os
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write('{"sets": [{"version": 1e999, "count": 1, "crc32": "0x0", "add": ["enUS"]}]}')
        try:
            with mock.patch.object(lang_sets, "PATH", path), mock.patch.object(lang_sets, "_cache", None):
                self.assertIsNone(lang_sets.known_codes(1, 0, 1))
        finally:
            os.unlink(path)


class CountLogTest(unittest.TestCase):
    def test_a_count_above_the_firmware_maximum_is_logged_and_read(self):
        self.assertEqual(LangSet.MAX_BUILTINS, 252)
        kb, fw = _keyboard(46, SET1)
        real = MockFirmware._HANDLERS[Cmd.LANG_SET.value]

        def big_count(self, p):
            reply = bytearray(real(self, p))
            if p[2] == LangSet.OP_INFO:
                reply[9:11] = (300).to_bytes(2, "little")
            return bytes(reply)
        with mock.patch.dict(MockFirmware._HANDLERS, {Cmd.LANG_SET.value: big_count}), \
                self.assertLogs(kb.log, level="WARNING") as logs:
            kb.enumerate_lang()
        self.assertTrue(any("300 built-in languages" in m for m in logs.output))
        pages = [w for w in fw.writes if w[1] == Cmd.LANG_SET.value and w[2] == LangSet.OP_CODES]
        self.assertGreater(len(pages), 0)       # not refused: the host still reads the pages

    def test_the_real_count_logs_nothing(self):
        kb, _fw = _keyboard(46, SET1)
        with self.assertNoLogs(kb.log, level="WARNING"):
            kb.enumerate_lang()


class WireTest(unittest.TestCase):
    def test_request_bytes(self):
        kb, fw = _keyboard(46, ["enUS", "deAT"])
        kb.enumerate_lang()
        info = next(w for w in fw.writes if w[1] == Cmd.LANG_SET.value)
        self.assertEqual(bytes(info[:3]), bytes([HidId.ID_POLYKYBD.value, 53, 0]))

    def test_info_reply_layout(self):
        fw = MockFirmware(46, languages=list(SET1))
        reply = MockFirmware._HANDLERS[Cmd.LANG_SET.value](fw, bytes([HidId.ID_POLYKYBD.value, 53, 0, 0, 0]))
        self.assertEqual(bytes(reply[:3]), b"P5.")
        self.assertEqual(int.from_bytes(reply[3:5], "little"), 1)
        self.assertEqual(int.from_bytes(reply[5:9], "little"), lang_sets.crc32(SET1))
        self.assertEqual(int.from_bytes(reply[9:11], "little"), len(SET1))
        self.assertEqual(reply[11], 0)


class BoundaryTest(unittest.TestCase):
    def test_op1_at_the_count_is_refused(self):
        fw = MockFirmware(46, languages=["enUS", "deAT"])
        handler = MockFirmware._HANDLERS[Cmd.LANG_SET.value]
        ok = handler(fw, bytes([HidId.ID_POLYKYBD.value, 53, 1, 1, 0]))
        past = handler(fw, bytes([HidId.ID_POLYKYBD.value, 53, 1, 2, 0]))
        self.assertEqual(ok[2], ord("."))
        self.assertEqual(past[2], ord("!"))


class SetsFileTest(unittest.TestCase):
    def test_sets_count_up_and_codes_are_unique(self):
        sets = lang_sets.load()
        self.assertEqual([v for v, _a in sets], list(range(1, len(sets) + 1)))
        codes = lang_sets.codes_of(sets, lang_sets.newest_version(sets))
        self.assertEqual(len(codes), len(set(codes)))
        self.assertTrue(all(len(c) == 4 and c.isascii() for c in codes))

    def test_set_1_is_the_203_languages_of_firmware_1_21_4(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        self.assertEqual(SET1, firmware[:len(SET1)])
        self.assertEqual(len(SET1), 203)

    def test_set_2_adds_the_20_languages_of_the_tier_4_batch(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set2 = lang_sets.codes_of(lang_sets.load(), 2)
        self.assertEqual(set2, firmware[:223])
        self.assertEqual(len(set2), 223)
        self.assertEqual(set2[:len(SET1)], SET1)

    def test_set_3_adds_the_17_languages_of_the_european_batch(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set3 = lang_sets.codes_of(lang_sets.load(), 3)
        self.assertEqual(set3, firmware[:240])
        self.assertEqual(len(set3), 240)
        self.assertEqual(set3[:223], lang_sets.codes_of(lang_sets.load(), 2))

    def test_set_4_adds_polish_214(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set4 = lang_sets.codes_of(lang_sets.load(), 4)
        self.assertEqual(set4, firmware[:241])
        self.assertEqual(set4[240:], ["pzPL"])
        self.assertEqual(lang_sets.load_tags()[4][240:], ["pol-PL"])

    def test_set_5_adds_four_second_layouts(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set5 = lang_sets.codes_of(lang_sets.load(), 5)
        self.assertEqual(set5, firmware[:245])
        self.assertEqual(set5[241:], ["rlRS", "tfTR", "bpBG", "gpGR"])
        self.assertEqual(lang_sets.load_tags()[5][241:],
                         ["sr-Latn-RS", "tr-Fkey-TR", "bg-Phon-BG", "el-Poly-GR"])

    def test_set_6_adds_inuktitut_in_latin_letters(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set6 = lang_sets.codes_of(lang_sets.load(), 6)
        self.assertEqual(set6, firmware[:246])
        self.assertEqual(set6[245:], ["ilCA"])
        self.assertEqual(lang_sets.load_tags()[6][245:], ["iu-Latn-CA"])

    def test_set_7_adds_the_two_cuneiform_alphabets(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set7 = lang_sets.codes_of(lang_sets.load(), 7)
        self.assertEqual(set7, firmware[:248])
        self.assertEqual(set7[246:], ["utSY", "opIR"])
        self.assertEqual(lang_sets.load_tags()[7][246:], ["uga-SY", "peo-IR"])

    def test_set_8_adds_runes_gothic_and_ogham(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set8 = lang_sets.codes_of(lang_sets.load(), 8)
        self.assertEqual(set8, firmware[:251])
        self.assertEqual(set8[248:], ["fkSE", "gtUA", "ogIE"])
        self.assertEqual(lang_sets.load_tags()[8][248:], ["gem-SE", "got-UA", "sga-IE"])

    def test_set_9_adds_mongolian_javanese_and_adlam(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set9 = lang_sets.codes_of(lang_sets.load(), 9)
        self.assertEqual(set9, firmware[:254])
        self.assertEqual(set9[251:], ["mnCN", "jwID", "ffGN"])
        self.assertEqual(lang_sets.load_tags()[9][251:], ["mn-Mong-CN", "jv-Java-ID", "ff-Adlm-GN"])

    def test_set_10_adds_11_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set10 = lang_sets.codes_of(lang_sets.load(), 10)
        self.assertEqual(set10, firmware[:265])
        self.assertEqual(set10[254:], ["ucUZ", "sySY", "olIN", "faAF", "ykRU", "acAZ",
                                       "ozUS", "mmIN", "mjMY", "bcBA", "nsZA"])
        self.assertEqual(lang_sets.load_tags()[10][254:],
                         ["uz-Cyrl-UZ", "syr-SY", "sat-IN", "fa-AF", "sah-RU", "az-Cyrl-AZ",
                          "osa-US", "mni-Mtei-IN", "ms-Arab-MY", "bs-Cyrl-BA", "nso-ZA"])

    def test_set_11_adds_4_sami_and_5_indian_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set11 = lang_sets.codes_of(lang_sets.load(), 11)
        self.assertEqual(set11, firmware[:274])
        self.assertEqual(set11[265:], ["ljSE", "ajSE", "njFI", "tjFI", "saIN", "kqIN", "bxIN",
                                       "dgIN", "mqIN"])
        self.assertEqual(lang_sets.load_tags()[11][265:],
                         ["smj-SE", "sma-SE", "smn-FI", "sms-FI", "sa-IN", "kok-IN", "brx-IN",
                          "doi-IN", "mai-IN"])

    def test_set_12_adds_8_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set12 = lang_sets.codes_of(lang_sets.load(), 12)
        self.assertEqual(set12, firmware[:282])
        self.assertEqual(set12[274:], ["kvRU", "maRU", "xlRU", "umRU", "ihRU", "abGE", "azIR", "htHT"])
        self.assertEqual(lang_sets.load_tags()[12][274:],
                         ["kv-RU", "chm-RU", "xal-RU", "udm-RU", "inh-RU", "ab-GE", "az-Arab-IR", "ht-HT"])

    def test_set_13_adds_8_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set13 = lang_sets.codes_of(lang_sets.load(), 13)
        self.assertEqual(set13, firmware[:290])
        self.assertEqual(set13[282:], ["cwUS", "ciUS", "muUS", "apUS", "npUS", "lsUS", "mcCA", "pqCA"])
        self.assertEqual(lang_sets.load_tags()[13][282:],
                         ["cho-US", "cic-US", "mus-US", "apw-US", "nez-US", "lut-US", "mic-CA", "pqm-CA"])

    def test_set_14_adds_8_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set14 = lang_sets.codes_of(lang_sets.load(), 14)
        self.assertEqual(set14, firmware[:298])
        self.assertEqual(set14[290:], ["jhIN", "jkIN", "sdIN", "mbIN", "gzMD", "ryRS", "zmLT", "eoXW"])
        self.assertEqual(lang_sets.load_tags()[14][290:],
                         ["sat-Deva-IN", "ks-Deva-IN", "sd-Deva-IN", "mni-Beng-IN", "gag-MD", "rsk-RS", "sgs-LT", "eo-XW"])

    def test_set_15_adds_6_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set15 = lang_sets.codes_of(lang_sets.load(), 15)
        self.assertEqual(set15, firmware[:304])
        self.assertEqual(set15[298:], ["pjSE", "ujSE", "djRU", "uzAF", "mwMM", "rhMM"])
        self.assertEqual(lang_sets.load_tags()[15][298:],
                         ["sje-SE", "sju-SE", "sjd-RU", "uz-Arab-AF", "mnw-MM", "rhg-MM"])

    def test_set_16_adds_8_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set16 = lang_sets.codes_of(lang_sets.load(), 16)
        self.assertEqual(set16, firmware[:312])
        self.assertEqual(set16[304:], ["hnMM", "lzCN", "tdCN", "tuCN", "sbIN", "hmUS", "wnIN", "ljNO"])
        self.assertEqual(lang_sets.load_tags()[16][304:],
                         ["shn-MM", "lis-CN", "tdd-CN", "khb-CN", "srb-IN", "hmn-Hmng-US", "nnp-IN", "smj-NO"])

    def test_set_17_adds_8_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set17 = lang_sets.codes_of(lang_sets.load(), 17)
        self.assertEqual(set17, firmware[:320])
        self.assertEqual(set17[312:], ["buID", "rjID", "fbPH", "mdIQ", "oySO", "mzCN", "xbCN", "oiCN"])
        self.assertEqual(lang_sets.load_tags()[17][312:],
                         ["bug-ID", "rej-ID", "fil-Tglg-PH", "mid-IQ", "so-Osma-SO", "mnc-CN", "sjo-CN", "xal-Mong-CN"])

    def test_set_18_adds_18_languages(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set18 = lang_sets.codes_of(lang_sets.load(), 18)
        self.assertEqual(set18, firmware[:338])
        self.assertEqual(set18[320:],
                         ["meME", "ntCA", "nkCA", "ktCA", "spCA", "cdUS", "axUS", "ohUS", "wxMX",
                          "ldIT", "ovSE", "ctRO", "fxTW", "xsTW", "cxRU", "blBY", "peID", "gcIE"])
        self.assertEqual(lang_sets.load_tags()[18][320:],
                         ["cnr-Cyrl-ME", "iu-Natt-CA", "iu-Nvik-CA", "kut-CA", "shs-CA", "crd-US",
                          "ats-US", "cst-US", "hch-MX", "lld-IT", "ovd-SE", "crh-RO",
                          "fox-TW", "xsy-TW", "cv-Latn-RU", "be-Latn-BY", "id-Arab-ID", "ga-Latg-IE"])

    def test_set_19_adds_12_scripts_of_the_past(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set19 = lang_sets.codes_of(lang_sets.load(), 19)
        self.assertEqual(set19, firmware[:350])
        self.assertEqual(set19[338:],
                         ["cuRU", "clBG", "cpEG", "otTR", "aeIR", "okMN", "rvHU", "ecIT", "gkGE", "pgCN",
                          "mvIN", "vqAL"])
        self.assertEqual(lang_sets.load_tags()[19][338:],
                         ["cu-RU", "cu-Glag-BG", "cop-EG", "ota-TR", "ae-IR", "otk-MN", "hu-Hung-HU",
                          "ett-IT", "ka-Geok-GE", "lzh-Phag-CN", "mr-Modi-IN", "sq-Vith-AL"])

    def test_set_20_adds_7_layouts_of_africa(self):
        firmware = [_ALL_FIRMWARE_LANGS[i:i + 4] for i in range(0, len(_ALL_FIRMWARE_LANGS), 4)]
        set20 = lang_sets.codes_of(lang_sets.load(), 20)
        self.assertEqual(set20, firmware)
        self.assertEqual(set20[350:], ["frTG", "tzDZ", "ghGH", "vnGH", "rfMA", "mxCM", "agCM"])
        self.assertEqual(lang_sets.load_tags()[20][350:],
                         ["fr-TG", "tzm-Latn-DZ", "gaa-GH", "avn-GH", "rif-MA", "bai-CM", "mul-CM"])

    def test_known_codes_needs_version_count_and_crc(self):
        sets = [(1, ["enUS", "deDE"]), (2, ["akGH"])]
        crc = lang_sets.crc32(["enUS", "deDE", "akGH"])
        self.assertEqual(lang_sets.known_codes(2, crc, 3, sets), ["enUS", "deDE", "akGH"])
        self.assertIsNone(lang_sets.known_codes(3, crc, 3, sets))
        self.assertIsNone(lang_sets.known_codes(2, crc ^ 1, 3, sets))
        self.assertIsNone(lang_sets.known_codes(2, crc, 2, sets))

    def test_missing_file_reads_every_set_as_unknown(self):
        with mock.patch.object(lang_sets, "PATH", "/nonexistent/lang_sets.json"), \
                mock.patch.object(lang_sets, "_cache", None):
            self.assertIsNone(lang_sets.known_codes(1, lang_sets.crc32(SET1), len(SET1)))

    def test_a_non_ascii_code_makes_the_file_unknown(self):
        import os
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"sets": [{"version": 1, "add": ["enUS", "dééX"]}]}, fh)
        try:
            with mock.patch.object(lang_sets, "PATH", path), mock.patch.object(lang_sets, "_cache", None):
                self.assertIsNone(lang_sets.known_codes(1, 0, 2))
        finally:
            os.unlink(path)

    def test_an_edited_published_set_makes_the_file_unknown(self):
        import os
        import tempfile
        with open(lang_sets.PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        data["sets"][0]["add"].append("akGH")      # pins left as published
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        try:
            with mock.patch.object(lang_sets, "PATH", path), mock.patch.object(lang_sets, "_cache", None):
                codes = SET1 + ["akGH"]
                self.assertIsNone(lang_sets.known_codes(1, lang_sets.crc32(codes), len(codes)))
        finally:
            os.unlink(path)

    def test_file_is_plain_json(self):
        with open(lang_sets.PATH, encoding="utf-8") as fh:
            self.assertIn("sets", json.load(fh))


if __name__ == "__main__":
    unittest.main()
