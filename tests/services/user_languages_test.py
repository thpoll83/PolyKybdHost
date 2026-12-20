"""services/user_languages.py: the legend table of a user language slot (cmd 51)."""
import struct
import unittest
import zlib

from polyhost.device.command_ids import UserLang
from polyhost.services import user_languages as ul


class EncodeTest(unittest.TestCase):
    def test_rows_follow_the_firmware_key_order(self):
        names = ul.key_names()
        self.assertEqual(len(names), UserLang.KEYS)
        self.assertEqual(names[0], "KC_A")
        self.assertEqual(names[ul.key_index("KC_SLASH")], "KC_SLASH")
        self.assertEqual(ul.key_index("KC_SLASH"), 0x38 - 0x04)
        self.assertEqual(ul.key_index("kc_nonus_backslash"), UserLang.KEYS - 1)

    def test_cells_are_four_little_endian_words_in_variant_order(self):
        data = ul.encode({"KC_B": {"normal": "b", "shift": "B", "caps": "C", "altgr": "á"}})
        self.assertEqual(len(data), UserLang.CELLS_BYTES)
        row = 1 * UserLang.VARIANTS * UserLang.CELL_BYTES
        cells = struct.unpack_from("<16I", data, row)
        self.assertEqual(cells[0:4], (ord("b"), 0, 0, 0))
        self.assertEqual(cells[4:8], (ord("B"), 0, 0, 0))
        self.assertEqual(cells[8:12], (ord("C"), 0, 0, 0))
        self.assertEqual(cells[12:16], (ord("a"), 0x301, 0, 0))
        self.assertEqual(data[:row], bytes(row))       # KC_A left out: all zero

    def test_one_lower_case_letter_gets_its_upper_case_on_shift(self):
        keys = ul.decode(ul.encode({"KC_A": "á", "KC_1": "1", "KC_X": {"normal": "x", "shift": ""}}))
        self.assertEqual(keys["KC_A"], {"normal": "á", "shift": "Á"})
        self.assertEqual(keys["KC_1"], {"normal": "1"})
        # An explicit empty Shift stays empty, also through decode and encode again.
        self.assertEqual(keys["KC_X"], {"normal": "x", "shift": ""})
        self.assertEqual(ul.decode(ul.encode(keys)), keys)

    def test_an_all_empty_table_is_written_as_one_empty_legend(self):
        data = ul.encode({"KC_A": ""})
        self.assertEqual(data, bytes(len(data)))
        self.assertEqual(ul.decode(data), {})

    def test_a_word_that_is_no_character_reads_as_the_replacement_character(self):
        data = bytearray(ul.encode({"KC_A": "a"}))
        struct.pack_into("<I", data, 0, 0x110000)                # KC_A normal, first word
        struct.pack_into("<I", data, UserLang.CELL_BYTES, 0xD800)  # KC_A shift
        self.assertEqual(ul.decode(bytes(data))["KC_A"],
                         {"normal": "\ufffd", "shift": "\ufffd"})

    def test_round_trip(self):
        keys = {"KC_Q": {"normal": "q", "shift": "Q", "altgr": "@"}, "KC_GRAVE": {"normal": "ñ"}}
        self.assertEqual(ul.decode(ul.encode(keys)),
                         {"KC_Q": {"normal": "q", "shift": "Q", "altgr": "@"},
                          "KC_GRAVE": {"normal": "ñ", "shift": "Ñ"}})

    def test_refusals(self):
        for keys in ({}, {"KC_F1": "x"}, {"KC_NOPE": "x"}, {"KC_A": "abcd"}, {"KC_A": "\t"},
                     {"KC_A": {"middle": "x"}}, {"KC_A": 5}, {"KC_A": "a", "kc_a": "b"}):
            with self.assertRaises(ul.UserLanguageError, msg=str(keys)):
                ul.encode(keys)

    def test_crc_is_the_firmwares(self):
        data = ul.encode({"KC_A": "a"})
        self.assertEqual(ul.crc(data), zlib.crc32(data) & 0xFFFFFFFF)
        self.assertEqual(ul.crc(b"123456789"), 0xCBF43926)   # CRC-32 check value


class TagTest(unittest.TestCase):
    def test_tags(self):
        self.assertEqual(ul.check_tag("kw-GB"), b"kw\0\0\0\0\0GB")
        self.assertEqual(ul.check_tag("haw-US"), b"haw\0\0\0\0US")
        self.assertEqual(ul.check_tag("sr-Latn-RS"), b"sr\0LatnRS")
        for bad in ("kwGB", "EU-es", "e-ES", "eu-E", "kw-latn-GB", "kw-GB\n", 5):
            with self.assertRaises(ul.UserLanguageError, msg=str(bad)):
                ul.check_tag(bad)


class MissingGlyphsTest(unittest.TestCase):
    def test_latin_is_drawn_and_unknown_symbols_are_reported(self):
        self.assertEqual(ul.missing_glyphs("aäß "), [])
        self.assertEqual(ul.missing_glyphs("á⿕"), ["⿕"])   # combining mark counts as drawn


if __name__ == "__main__":
    unittest.main()
