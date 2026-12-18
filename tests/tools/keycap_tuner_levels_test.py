"""The keycap tuner's AltGr / Shift+AltGr choice: gen_keycap_tuner.level_choices and
apply_tuner's [os ...] lines (lang/altgr_levels.yaml, lang/os_legends.yaml)."""
import os
import sys
import unittest

import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import apply_tuner as A  # noqa: E402
import gen_keycap_tuner as G  # noqa: E402
import oled_preview as op  # noqa: E402


class _Lang:
    """Column 0 is en-US, column 1 the layout; cells are plain text."""
    def __init__(self, cols):
        self.cols = cols

    def cell(self, li, row, var):
        return self.cols[li].get((row, var))

    def resolve(self, v):
        return [ord(c) for c in v] if v else None


class _Font:
    first, last = 0x20, 0xFFFF

    def __init__(self, missing):
        self.missing = missing
        self.glyphs = self

    def __getitem__(self, i):
        return {"width": 0 if i + self.first in self.missing else 5}


class _Renderer:
    def __init__(self, missing=()):
        self.font = _Font(set(missing))

    def _font(self, cp):
        return self.font


T, Q, M = op.ROW["KC_T"], op.ROW["KC_Q"], op.ROW["KC_M"]
L = _Lang([{}, {(T, op.VAR_SMALL): "t", (Q, op.VAR_SMALL): "q", (M, op.VAR_SMALL): "m",
                (T, op.VAR_ALTGR): "ŧ", (Q, op.VAR_ALTGR): "@", (M, op.VAR_ALTGR): "x"}])
LEVELS = {"xx-XX": {"windows": {"KC_T": {"altgr": "ŧ", "shift_altgr": "Ŧ"},
                                "KC_Q": {"altgr": "", "shift_altgr": "Ω"},
                                "KC_M": {"altgr": "µ", "shift_altgr": "º"}},
                    "linux": {"KC_T": {"altgr": "ŧ", "shift_altgr": "Ŧ"}}}}
TOK = G.make_tok_for({})


def choices(legends=None, missing=()):
    return G.level_choices(L, 1, "xx-XX", LEVELS, legends or {}, TOK, _Renderer(missing), {}, {})


class LevelChoicesTest(unittest.TestCase):

    def test_init_says_which_level_the_cell_holds(self):
        w = choices()["windows"]
        self.assertEqual(w["KC_T"]["init"], [True, False])
        self.assertIsNone(w["KC_Q"]["a"])          # AltGr alone types nothing
        self.assertIsNone(w["KC_Q"]["init"])       # the cell holds @, neither level
        self.assertIsNone(w["KC_M"]["init"])

    def test_the_os_legends_entry_is_the_cell_on_linux(self):
        lin = choices({"xx-XX": {"linux": {"KC_T": {"altgr": "ŧŦ"}}}})["linux"]
        self.assertEqual(lin["KC_T"]["init"], [True, True])
        lin = choices({"xx-XX": {"linux": {"KC_T": {"altgr": ""}}}})["linux"]
        self.assertEqual(lin["KC_T"]["init"], [False, False])

    def test_a_key_drawn_from_en_us_has_no_choice(self):
        # an empty base draws the whole key from en-US: its AltGr cell is never drawn
        lin = choices({"xx-XX": {"linux": {"KC_T": {"base": "", "altgr": "ŧ"}}}})
        self.assertNotIn("linux", lin)
        self.assertIn("KC_T", lin and choices()["linux"])

    def test_a_glyph_no_font_draws_is_flagged(self):
        w = choices(missing={ord("Ω")})["windows"]
        self.assertTrue(w["KC_Q"]["s"]["miss"])
        self.assertFalse(w["KC_T"]["s"]["miss"])


LEGENDS = """\
# header
aa-AA:
  linux:
    # a comment
    KC_M: {base: "m", shift: "", caps: "m", altgr: "x"}  # why
    KC_Q: {altgr: ""}

bb-BB:
  macos:
    KC_A: {altgr: "a"}
"""


class SetOsAltgrTest(unittest.TestCase):

    def test_an_existing_entry_keeps_its_other_cells_and_comments(self):
        out = A.set_os_altgr(LEGENDS, "aa-AA", "linux", "KC_M", "NAME_A NAME_B")
        self.assertIn('altgr: "NAME_A NAME_B"}  # why', out)
        self.assertIn("    # a comment", out)
        self.assertEqual(yaml.safe_load(out)["aa-AA"]["linux"]["KC_M"],
                         {"base": "m", "shift": "", "caps": "m", "altgr": "NAME_A NAME_B"})

    def test_missing_key_os_and_layout_are_added(self):
        out = A.set_os_altgr(LEGENDS, "aa-AA", "linux", "KC_T", "")
        out = A.set_os_altgr(out, "aa-AA", "macos", "KC_T", 'U"\\xf9a"')
        out = A.set_os_altgr(out, "cc-CC", "linux", "KC_T", "t")
        d = yaml.safe_load(out)
        self.assertEqual(d["aa-AA"]["linux"]["KC_T"], {"altgr": ""})
        self.assertEqual(d["aa-AA"]["macos"]["KC_T"], {"altgr": 'U"\\xf9a"'})
        self.assertEqual(d["cc-CC"]["linux"]["KC_T"], {"altgr": "t"})
        self.assertEqual(d["bb-BB"], {"macos": {"KC_A": {"altgr": "a"}}})

    def test_export_lines(self):
        text = "=== aa-AA ===\nKC_Q altgr: q\n[os linux] KC_M altgr: A B\n[os macos] KC_T altgr: <drop / empty>\n"
        self.assertEqual(A.parse_os_export(text),
                         [("aa-AA", "linux", "KC_M", "A B"), ("aa-AA", "macos", "KC_T", "")])
        self.assertEqual(A.parse_export(text)["aa-AA"], [("KC_Q", 3, "q")])


if __name__ == "__main__":
    unittest.main()
