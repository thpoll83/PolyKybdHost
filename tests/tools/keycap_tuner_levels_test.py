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

    def test_a_key_with_an_empty_base_still_has_the_choice(self):
        # the firmware draws the key's own AltGr cell even when the base is empty
        lin = choices({"xx-XX": {"linux": {"KC_T": {"base": "", "altgr": "ŧ"}}}})["linux"]
        self.assertEqual(lin["KC_T"]["init"], [True, False])

    def test_the_note_key_is_not_a_keycode(self):
        levels = {"xx-XX": {"linux": {"note": "Shift+AltGr on 1 key(s).",
                                      "KC_T": {"altgr": "ŧ", "shift_altgr": "Ŧ"}}}}
        lin = G.level_choices(L, 1, "xx-XX", levels, {}, TOK, _Renderer(), {}, {})["linux"]
        self.assertEqual(list(lin), ["KC_T"])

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
                         [("aa-AA", "linux", "KC_M", "altgr", "A B"),
                          ("aa-AA", "macos", "KC_T", "altgr", "")])
        self.assertEqual(A.parse_export(text)["aa-AA"], [("KC_Q", 3, "q")])

    def test_a_moved_cell_of_any_kind_is_an_os_line(self):
        text = '=== aa-AA ===\n[os linux] KC_A shift: U"\\f" NAME_A\n'
        self.assertEqual(A.parse_os_export(text),
                         [("aa-AA", "linux", "KC_A", "shift", 'U"\\f" NAME_A')])
        out = A.set_os_cell(LEGENDS, "aa-AA", "linux", "KC_M", "shift", 'U"\\f" M')
        self.assertEqual(yaml.safe_load(out)["aa-AA"]["linux"]["KC_M"],
                         {"base": "m", "shift": 'U"\\f" M', "caps": "m", "altgr": "x"})


class StackSplitTest(unittest.TestCase):

    def test_a_stacked_cell_is_split_into_its_parts(self):
        el = G.split_cps([0x0c, ord("a"), 0x18, 0x0c, 0x0c, 0x0c, ord("A")], TOK)
        self.assertEqual(el["esc"], [0x0c])
        self.assertEqual(el["stk"], {"a": [ord("a")], "post": [0x0c, 0x0c, 0x0c],
                                     "s": [ord("A")], "ta": "a", "ts": "A"})

    def test_a_cell_without_a_cancel_has_no_stack(self):
        self.assertNotIn("stk", G.split_cps([ord("a"), ord("b")], TOK))


class AcceptTest(unittest.TestCase):

    def test_accept_lines_are_parsed_and_skipped_by_the_cell_parser(self):
        text = "=== aa-AA ===\n[accept] KC_J shift = 5\n[accept] KC_K altgr = 0\nKC_Q altgr: q\n"
        self.assertEqual(A.parse_accept_export(text),
                         [("aa-AA", "KC_J", "shift", 5), ("aa-AA", "KC_K", "altgr", 0)])
        self.assertEqual(A.parse_export(text)["aa-AA"], [("KC_Q", 3, "q")])

    def test_zero_removes_and_empty_entries_go(self):
        data = {"aa-AA": {"KC_K": {"altgr": 3}}}
        data = A.apply_accept(data, [("aa-AA", "KC_J", "shift", 5), ("aa-AA", "KC_K", "altgr", 0)])
        self.assertEqual(data, {"aa-AA": {"KC_J": {"shift": 5}}})
        self.assertEqual(yaml.safe_load(A.dump_accept(data)), data)
        self.assertEqual(A.apply_accept(data, [("aa-AA", "KC_J", "shift", 0)]), {})


class HeldOnlyTest(unittest.TestCase):
    def test_an_entry_with_the_held_mark_is_no_hint(self):
        table = {"iu-CA": {"windows": {"KC_Q": [0x19, 0x148C], "KC_V": [0x7B], "KC_G": []}, "linux": {"KC_V": [0x7B]}}}
        self.assertEqual(G.held_only(table, "iu-CA"), {"windows": ["KC_Q"]})
        self.assertEqual(G.held_only(table, "en-US"), {})


if __name__ == "__main__":
    unittest.main()
