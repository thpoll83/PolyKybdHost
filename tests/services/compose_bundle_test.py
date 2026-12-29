"""The shipped dead-key table (res/fontpack/compose.plyc) and its bundles.json entry."""
import hashlib
import struct
import unittest
from pathlib import Path

from polyhost.device import hid_fontpack
from polyhost.services import fontpack_bundle


def _pairs(data: bytes) -> dict:
    """{(mark, letter): character} of a table: base/compose_table.h in the firmware."""
    magic, fmt, marks, pairs, _ = struct.unpack_from("<4sHHHH", data, 32)
    assert (magic, fmt) == (b"Cmps", 1)
    first = 32 + 12 + 6 * marks
    out = {}
    for i in range(marks):
        mark, start, count = struct.unpack_from("<3H", data, 44 + 6 * i)
        for k in range(start, start + count):
            letter, char = struct.unpack_from("<2H", data, first + 4 * k)
            out[chr(mark), chr(letter)] = chr(char)
    assert len(out) == pairs
    return out


class ComposeBundleTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        manifest = fontpack_bundle.load_bundle_manifest()
        cls.entry = next(b for b in manifest["bundles"] if b["id"] == "compose")
        cls.data = Path(cls.entry["path"]).read_bytes()

    def test_the_entry_describes_the_file(self):
        ok, info = hid_fontpack.parse_fontpack_header(self.data)
        self.assertTrue(ok, info)
        self.assertEqual(info["content_version"], self.entry["content_version"])
        self.assertEqual(len(self.data), self.entry["size"])
        self.assertLessEqual(len(self.data), self.entry["slot_size"])
        self.assertEqual(hashlib.sha256(self.data).hexdigest()[:16], self.entry["sha256"])
        self.assertEqual((self.entry["index"], self.entry["kind"]), (10, "compose"))

    def test_no_two_slots_overlap(self):
        slots = sorted((b["slot_offset"], b["slot_offset"] + b["slot_size"], b["id"])
                       for b in fontpack_bundle.load_bundle_manifest()["bundles"])
        for (_, end, a), (start, _, b) in zip(slots, slots[1:]):
            self.assertLessEqual(end, start, f"{a} and {b}")

    def test_the_common_accents(self):
        pairs = _pairs(self.data)
        for mark, letter, char in (("\u0301", "e", "é"), ("\u0302", "a", "â"), ("\u0308", "u", "ü"),
                                   ("\u0303", "N", "Ñ"), ("\u030c", "s", "š"), ("\u0301", "ü", "ǘ")):
            self.assertEqual(pairs[mark, letter], char)

    def test_the_dead_vowels_of_the_ethiopic_layout_of_linux(self):
        pairs = _pairs(self.data)
        for vowel, letter, char in (("ኣ", "ለ", "ላ"), ("እ", "ለ", "ል"), ("ኳ", "ለ", "ሏ"), ("ኵ", "ከ", "ኵ"), ("ኦ", "ፐ", "ፖ")):
            self.assertEqual(pairs[vowel, letter], char)
        self.assertEqual(sum("\u12a1" <= vowel <= "\u12b5" for vowel, _letter in pairs), 273)

    def test_a_keyboard_without_the_slot_is_left_alone(self):
        for versions, wanted in (({}, False), ({i: 1 for i in range(10)}, False),
                                 ({i: 0 for i in range(11)}, True)):
            self.assertEqual(hid_fontpack.device_has_slot(versions, self.entry), wanted)


if __name__ == "__main__":
    unittest.main()
