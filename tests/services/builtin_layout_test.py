"""services/builtin_layout.py: a built-in language as a layout to install."""
import json
import unittest

from polyhost.input import os_layouts
from polyhost.services import builtin_layout, user_lang_outputs, xkb_layout
from polyhost.services.xkb_layout import ALTGR, CAPS, SHIFT, Keymap, XkbError

try:
    Keymap("us").close()
    _HAS_XKB = True
except XkbError:
    _HAS_XKB = False


def _cells(lang, country):
    """{(key, variant): what it types} of a language."""
    out = {}
    for key, spec in builtin_layout.keys(lang, country).items():
        for variant, output in spec["output"].items():
            out[key, variant] = user_lang_outputs.typed_text(spec[variant]) \
                if output == "legend" else output
    return out


class KeysTest(unittest.TestCase):

    def test_every_language_gives_a_valid_description(self):
        for tag in builtin_layout._table().langs:
            with self.subTest(tag):
                keys = builtin_layout.keys(*tag.split("-"))
                legends, outputs = user_lang_outputs.split(keys)
                user_lang_outputs.encode(outputs, legends)
                self.assertGreater(len(outputs), 90)
        self.assertIsNone(builtin_layout.keys("xx", "XX"))

    def test_what_the_keys_type(self):
        cells = _cells("ne", "NP")
        # A vowel sign is drawn on a dotted circle and typed without it.
        self.assertEqual((cells["KC_A", "normal"], cells["KC_B", "normal"]), ("\u094b", "\u0935"))
        cells = _cells("de", "DE")
        self.assertEqual((cells["KC_Q", "normal"], cells["KC_Q", "shift"], cells["KC_Q", "altgr"]),
                         ("q", "Q", "@"))
        self.assertEqual(cells["KC_EQUAL", "normal"], {"dead": "\u0301"})
        self.assertEqual(cells["KC_Y", "normal"], "z")
        # No legend of its own: the key of en-US, with its Shift legend.
        self.assertEqual((cells["KC_A", "normal"], cells["KC_A", "shift"]), ("a", "A"))

    def test_legends_that_are_drawn_with_other_characters(self):
        for legend, altgr, want in (
                ("ZWNJ", False, "\u200c"), ("--", True, "\u2014"), (" x", False, "x"),
                ("ab", True, "a"), ("ab", False, None), ("\u0f71\u0f72", True, "\u0f71\u0f72"),
                ("\u064e\u0651", True, "\u064e\u0651"), ("\u05d5\u05bc", True, "\u05d5\u05bc"),
                ("\u064e\u0628", True, "\u064e")):
            with self.subTest(legend=legend, altgr=altgr):
                self.assertEqual(builtin_layout._typed(legend, altgr)[0], want)

    def test_a_legend_with_a_combining_mark_is_typed_whole(self):
        # A vowel mark with a shadda, and a letter with a nukta.
        self.assertEqual(_cells("ar", "MA")["KC_Q", "altgr"], "\u064e\u0651")
        table = builtin_layout._table()
        self.addCleanup(setattr, table, "shift_altgr", table.shift_altgr)
        table.shift_altgr = {"hi-IN": {builtin_layout._SYSTEM: {"KC_K": [0x916, 0x93c]}}}
        self.assertEqual(_cells("hi", "IN")["KC_K", "shift_altgr"], "\u0916\u093c")

    def test_shift_altgr_is_what_the_keycap_shows_with_shift(self):
        table = builtin_layout._table()
        self.addCleanup(setattr, table, "shift_altgr", table.shift_altgr)
        table.shift_altgr = {"pl-PL": {builtin_layout._SYSTEM: {"KC_E": [0x08, 0x118], "KC_U": []}}}
        cells = _cells("pl", "PL")
        self.assertEqual((cells["KC_E", "altgr"], cells["KC_E", "shift_altgr"]), ("ę", "Ę"))
        self.assertNotIn(("KC_U", "shift_altgr"), cells)       # no legend with Shift
        # A key that is not in the table keeps its AltGr legend with Shift.
        self.assertEqual(_cells("de", "DE")["KC_Q", "shift_altgr"], "@")
        self.assertEqual(builtin_layout._typed("ab", True, True)[0], "b")
        table.shift_altgr = None                               # data of an older firmware
        self.assertFalse([k for k in _cells("pl", "PL") if k[1] == "shift_altgr"])


@unittest.skipUnless(_HAS_XKB, "needs libxkbcommon and the xkeyboard-config layouts")
class LinuxTest(unittest.TestCase):

    def test_every_language_without_a_linux_layout_loads(self):
        table = json.loads(os_layouts.PATH.read_text(encoding="utf-8"))
        codes = [c for c, v in table.items() if "linux" not in v and c[:2] not in ("ja", "ko", "zh")]
        self.assertIn("neNP", codes)
        for code in codes:
            with self.subTest(code):
                tag = builtin_layout.tag(code[:2], code[2:])
                layout = xkb_layout.generate(tag, builtin_layout.keys(code[:2], code[2:]))
                xkb_layout.verify(layout)
                # The two keys that are one on Linux; every other legend is typed.
                self.assertEqual({(key, why) for key, _level, why in layout.skipped},
                                 {("KC_NONUS_HASH", xkb_layout.SAME_KEY)})
                self.assertEqual(xkb_layout.tag_of(layout.text), tag)

    def test_a_composed_letter_that_unicode_splits(self):
        """U+095F is one key press, and its normal form has two characters."""
        layout = xkb_layout.generate("builtin-ne-NP", builtin_layout.keys("ne", "NP"))
        slash, a = 53, 30
        self.assertEqual(xkb_layout._sym_name(layout.expected[slash, SHIFT][0]), "U095F")
        self.assertEqual(len(layout.expected[a, CAPS]), 1)
        # A legend of two characters, a letter and a nukta.
        layout = xkb_layout.generate("builtin-bn-BD", builtin_layout.keys("bn", "BD"))
        bracket = 26
        self.assertEqual(xkb_layout._sym_name(layout.expected[bracket, ALTGR][0]), "U09DC")


if __name__ == "__main__":
    unittest.main()
