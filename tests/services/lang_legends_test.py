"""services/lang_legends: the legend a language key shows, and the key for a character."""
import pathlib
import sys
import unittest

from polyhost.services import lang_legends as ll
from polyhost.services import user_languages

REPO = pathlib.Path(__file__).resolve().parents[2]

KC_A, KC_Q, KC_Y, KC_Z, KC_1 = 0x04, 0x14, 0x1C, 0x1D, 0x1E
KC_LBRC, KC_NONUS_BACKSLASH = 0x2F, 0x64


class TableRowTest(unittest.TestCase):

    def test_rows_match_the_preview_tool(self):
        sys.path.insert(0, str(REPO / "tools"))
        try:
            import oled_preview as op
        finally:
            sys.path.remove(str(REPO / "tools"))
        from polyhost.device.keys import KeyCode
        names = {"KC_LBRC": "KC_LEFT_BRACKET", "KC_RBRC": "KC_RIGHT_BRACKET"}
        for kc_name, row in op.ROW.items():
            with self.subTest(kc=kc_name):
                code = KeyCode[names.get(kc_name, kc_name)].value
                self.assertEqual(ll.table_row(code), row)
        self.assertEqual(len(ll.LANGUAGE_KEYCODES), len(op.ROW))
        self.assertIsNone(ll.table_row(0x28))   # Enter has no language legend


class ShippedTableTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.t = ll.LangTable()
        if not cls.t.ok:
            raise unittest.SkipTest(f"no shipped language table: {cls.t.reason}")

    def test_german_swaps_y_and_z_and_has_altgr_at(self):
        de = self.t.language_legends("deDE")
        self.assertEqual(de[KC_Y]["normal"], "z")
        self.assertEqual(de[KC_Z]["normal"], "y")
        self.assertEqual(de[KC_Q], {"normal": "q", "shift": "Q", "altgr": "@"})
        self.assertEqual(de[KC_LBRC]["normal"], "ü")

    def test_both_code_forms_and_an_unknown_code(self):
        self.assertEqual(self.t.index("de-DE"), self.t.index("deDE"))
        self.assertIsNone(self.t.language_legends("xxYY"))

    def test_every_language_and_key_matches_the_preview_tool(self):
        """The same cells, resolved by tools/oled_preview.py's Lang, give the same
        legends: the two readers cannot drift."""
        sys.path.insert(0, str(REPO / "tools"))
        try:
            import oled_preview as op
        finally:
            sys.path.remove(str(REPO / "tools"))
        from polyhost.services.preview_data import PreviewData
        pd = PreviewData()
        pd._grid = {(int(r), int(c)): v for key, v in self.t._grid.items()
                    for r, c in (key.split(","),)}
        pd.langs = list(self.t.langs)
        pd.named = dict(self.t._named)
        L = pd.lang_reader()
        checked = 0
        for li, _lang in enumerate(self.t.langs):
            for kc in ll.LANGUAGE_KEYCODES:
                row = ll.table_row(kc)
                _used, base = L.small(li, row)
                shift = L.var(li, row, op.VAR_SHIFT)
                if shift is None and L.cell(li, row, op.VAR_SMALL) is None:
                    shift = L.var(0, row, op.VAR_SHIFT)
                want = {"normal": ll.visible(base) or None, "shift": ll.visible(shift) or None,
                        "altgr": ll.visible(L.var(li, row, op.VAR_ALTGR)) or None}
                self.assertEqual(self.t.key_legends(li, kc), want, (self.t.langs[li], hex(kc)))
                checked += 1
        self.assertEqual(checked, len(self.t.langs) * len(ll.LANGUAGE_KEYCODES))


class SlotLegendsTest(unittest.TestCase):

    EN = {KC_Q: {"normal": "q", "shift": "Q", "altgr": None},
          KC_A: {"normal": "a", "shift": "A", "altgr": None},
          KC_1: {"normal": "1", "shift": "!", "altgr": None}}

    def test_the_firmware_rules_for_empty_legends(self):
        en = {kc: self.EN.get(kc, {"normal": None, "shift": None, "altgr": None})
              for kc in ll.LANGUAGE_KEYCODES}
        keys = user_languages.decode(user_languages.encode({
            "KC_Q": {"normal": "ħ", "shift": "Ħ", "altgr": "@"},
            "KC_1": {"normal": "1", "shift": ""},
            "KC_A": {"altgr": "æ"},
        }))
        got = ll.slot_legends(keys, en)
        self.assertEqual(got[KC_Q], {"normal": "ħ", "shift": "Ħ", "altgr": "@"})
        self.assertEqual(got[KC_1], {"normal": "1", "shift": None, "altgr": None})
        self.assertEqual(got[KC_A], {"normal": "a", "shift": "A", "altgr": "æ"})


class FindTest(unittest.TestCase):

    def test_hold_and_repeats_and_missing(self):
        legends = {KC_Y: {"normal": "z", "shift": "Z", "altgr": None},
                   KC_Q: {"normal": "q", "shift": "Q", "altgr": "@"}}
        got = ll.find("z@zZ€", legends)
        self.assertEqual([g["char"] for g in got], ["z", "@", "Z", "€"])
        self.assertEqual(got[0]["matches"], [{"keycode": KC_Y, "hold": "none"}])
        self.assertEqual(got[1]["matches"], [{"keycode": KC_Q, "hold": "altgr"}])
        self.assertEqual(got[2]["matches"], [{"keycode": KC_Y, "hold": "shift"}])
        self.assertEqual(got[3]["matches"], [])


class CombiningTest(unittest.TestCase):

    def test_a_letter_with_marks_is_one_character_in_either_form(self):
        legends = {KC_Q: {"normal": "e\u0301", "shift": None, "altgr": "\u00e9\u0300"}}
        got = ll.find("\u00e9 e\u0301\u00e9\u0300", legends)
        self.assertEqual([g["char"] for g in got], ["\u00e9", " ", "\u00e9\u0300"])
        self.assertEqual(got[0]["matches"], [{"keycode": KC_Q, "hold": "none"}])
        self.assertEqual(got[2]["matches"], [{"keycode": KC_Q, "hold": "altgr"}])
        self.assertEqual(ll.characters("a\u0301\u0302b"), ["a\u0301\u0302", "b"])


if __name__ == "__main__":
    unittest.main()
