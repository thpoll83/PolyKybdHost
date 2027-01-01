"""services/builtin_layout.py: a built-in language as a layout to install."""
import json
import unittest
import unittest.mock

from polyhost.input import os_layouts
from polyhost.services import builtin_layout, user_lang_outputs, xkb_layout
from polyhost.services.xkb_layout import ALTGR, CAPS, SHIFT, Keymap, XkbError

try:
    Keymap("us").close()
    _HAS_XKB = True
except XkbError:
    _HAS_XKB = False

#: Keys with a legend of several characters: ꓹꓼ and ꓸꓼ of Lisu, a pair of quotation marks, the letter
#: iyya of Buginese, the joined letters ah, sha, shc and sht of Avestan
SEVERAL = {"buID": ("KC_A",), "lzCN": ("KC_W", "KC_S"), "tdCN": ("KC_QUOTE",), "tuCN": ("KC_QUOTE",),
           "aeIR": ("KC_H", "KC_K", "KC_C", "KC_L")}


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
                outputs = user_lang_outputs.split(keys)[1]
                user_lang_outputs.normalize(keys)
                # The runes, Ogham, Baybayin and Old Italic have fewer signs than a keyboard has keys: 90, 77, 64
                # and 75 cells
                self.assertGreater(len(outputs), {"fk-SE": 85, "og-IE": 70, "fb-PH": 60, "ec-IT": 70}.get(tag, 90))
        self.assertIsNone(builtin_layout.keys("xx", "XX"))

    def test_more_signs_where_the_system_has_no_layout(self):
        # The keys that the Windows layout of the runes leaves empty. Ogham has them empty on
        # every system: the keycap shows the US character in stripes and the key types nothing.
        self.addCleanup(builtin_layout._table.cache_clear)
        for system, rune, ogham in (("windows", None, None), ("linux", "\u16c6", None), ("macos", "\u16c6", None)):
            with unittest.mock.patch.object(builtin_layout, "_SYSTEM", system):
                builtin_layout._table.cache_clear()
                self.assertEqual(_cells("fk", "SE").get(("KC_1", "normal")), rune, system)
                self.assertEqual(_cells("og", "IE").get(("KC_1", "normal")), ogham, system)

    def test_what_the_keys_type(self):
        cells = _cells("ne", "NP")
        # A vowel sign is drawn on a dotted circle and typed without it.
        self.assertEqual((cells["KC_A", "normal"], cells["KC_B", "normal"]), ("\u093e", "\u092c"))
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
                ("\u064e\u0628", True, "\u064e"), ("NBSP", False, "\u00a0"), ("\u237d", False, "\u00a0"),
                ("RLM", False, "\u200f"),
                ("\U0010000A", False, " "), ("  ", False, None), ("Osiyo..", False, None),
                # A word that one key types (Cherokee), and joined letters with a glyph of their own.
                ("\u13e3\u13b3\u13a9", False, "\u13e3\u13b3\u13a9"), ("\uE401", False, "\uE401")):
            with self.subTest(legend=legend, altgr=altgr):
                self.assertEqual(builtin_layout._typed(legend, altgr)[0], want)

    def test_a_legend_with_a_combining_mark_is_typed_whole(self):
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
        # The table says KC_LBRC, the host KC_LEFT_BRACKET.
        table.shift_altgr = {"it-IT": {builtin_layout._SYSTEM: {"KC_LBRC": [0x7b]}}}
        self.assertEqual(_cells("it", "IT")["KC_LEFT_BRACKET", "shift_altgr"], "{")
        self.assertEqual(user_lang_outputs.typed_text("\uE401"), "\u0915\u094d\u0937")
        table.shift_altgr = None                               # data of an older firmware
        self.assertFalse([k for k in _cells("pl", "PL") if k[1] == "shift_altgr"])

    def test_the_afghani_sign_is_the_character_of_unicode(self):
        """xkb types the private character U+E60B; the keycap and PolyHost use U+060B."""
        self.addCleanup(builtin_layout._table.cache_clear)
        for system in ("windows", "linux", "macos"):
            with self.subTest(system=system), \
                    unittest.mock.patch.object(builtin_layout, "_SYSTEM", system):
                builtin_layout._table.cache_clear()
                self.assertEqual(_cells("ps", "AF")["KC_4", "shift"], "\u060b")

    def test_inuktitut_in_two_scripts(self):
        self.addCleanup(builtin_layout._table.cache_clear)
        for system in ("windows", "linux", "macos"):
            with self.subTest(system=system), \
                    unittest.mock.patch.object(builtin_layout, "_SYSTEM", system):
                builtin_layout._table.cache_clear()
                syllables, latin = _cells("iu", "CA"), _cells("il", "CA")
                self.assertEqual((syllables["KC_A", "normal"], syllables["KC_A", "shift"]), ("ᖑ", "ᒍ"))
                self.assertEqual([latin["KC_A", v] for v in ("normal", "shift", "caps", "altgr",
                                                             "shift_altgr")],
                                 ["a", "A", "ᖑ", "ᖒ", "ᒎ"])

    def test_the_space_bar_types_its_sign(self):
        def space(system, lang, country):
            with unittest.mock.patch.object(builtin_layout, "_SYSTEM", system):
                builtin_layout._table.cache_clear()
                cells = _cells(lang, country)
            return cells.get(("KC_SPACE", "normal")), cells.get(("KC_SPACE", "shift"))
        self.addCleanup(builtin_layout._table.cache_clear)
        self.assertEqual(space("windows", "km", "KH"), ("\u17d2", " "))
        self.assertEqual(space("linux", "km", "KH"), ("\u200b", " "))
        self.assertEqual(space("macos", "km", "KH"), (" ", "\u200b"))
        self.assertEqual(space("linux", "fa", "IR"), (" ", "\u200c"))
        self.assertEqual(space("windows", "de", "DE"), (None, None))

    def test_the_key_left_of_enter_types_what_the_backslash_key_types(self):
        for tag in ("de-DE", "ne-NP", "en-GB"):
            keys = builtin_layout.keys(*tag.split("-"))
            self.assertEqual(keys["KC_NONUS_HASH"], keys["KC_BACKSLASH"], tag)


@unittest.skipUnless(_HAS_XKB, "needs libxkbcommon and the xkeyboard-config layouts")
class LinuxTest(unittest.TestCase):

    def test_the_generated_layouts_load(self):
        """The languages without a layout on some system, and Nepali."""
        table = json.loads(os_layouts.PATH.read_text(encoding="utf-8"))
        codes = ["neNP", *(c for c, v in table.items() if len(v) < 3 and c[:2] not in ("ja", "ko", "zh"))]
        self.assertIn("sdPK", codes)
        for code in codes:
            with self.subTest(code):
                tag = builtin_layout.tag(code[:2], code[2:])
                layout = xkb_layout.generate(tag, builtin_layout.keys(code[:2], code[2:]))
                xkb_layout.verify(layout)
                # The two keys that are one on Linux (Baybayin and Old Italic have nothing on
                # them), and a key that types several characters: one key types one in xkb. Every
                # other legend is typed.
                self.assertEqual({(key, why) for key, _level, why in layout.skipped},
                                 {*([("KC_NONUS_HASH", xkb_layout.SAME_KEY)] if code not in ("fbPH", "ecIT") else []),
                                  *((key, xkb_layout.SEVERAL_CHARACTERS) for key in SEVERAL.get(code, ()))})
                self.assertEqual(xkb_layout.tag_of(layout.text), tag)

    def test_a_composed_letter_that_unicode_splits(self):
        """U+095F is one key press, and its normal form has two characters."""
        layout = xkb_layout.generate("builtin-hi-IN", {
            "KC_SLASH": {"normal": "\u095f", "altgr": "\u09a1\u09bc", "output": "legend"}})
        slash = 53
        self.assertEqual(xkb_layout._sym_name(layout.expected[slash, 0][0]), "U095F")
        self.assertEqual(len(layout.expected[slash, CAPS]), 1)
        # A legend of two characters, a letter and a nukta.
        self.assertEqual(xkb_layout._sym_name(layout.expected[slash, ALTGR][0]), "U09DC")


if __name__ == "__main__":
    unittest.main()
