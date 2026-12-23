"""apply_tuner.held_first: the held-only marker (\\x19) must be the first codepoint."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
from apply_tuner import held_first, parse_export  # noqa: E402


class HeldFirstTest(unittest.TestCase):
    def test_marker_after_nudges_moves_to_front(self):
        self.assertEqual(held_first(r'U"\x05\x05\x19" TIBT_DC_0F90'),
                         r'U"\x19\x05\x05" TIBT_DC_0F90')

    def test_marker_after_half_moves_before_it(self):
        self.assertEqual(held_first(r'U"\x10\x19" U"a"'), r'U"\x19\x10" U"a"')

    def test_cells_without_a_misplaced_marker_are_unchanged(self):
        for cell in (r'U"\x19\x05" TIBT_DC_0F90', "TIBT_DC_0F90", r'U"\f\f" U"x"'):
            self.assertEqual(held_first(cell), cell)

    def test_parse_export_normalises_the_cell(self):
        edits = parse_export('=== dz-BT ===\nKC_Q shift: U"\\x06\\x19" TIBT_DC_0F90\n')
        (_row, _col, cell), = edits["dz-BT"]
        self.assertEqual(cell, r'U"\x19\x06" TIBT_DC_0F90')

    def test_altgrhalf_takes_the_three_sizes(self):
        edits = parse_export('=== bn-BD ===\n[altgrhalf] letter = 2\n[altgrhalf] num = 1\n[altgrhalf] sym = 0\n')
        self.assertEqual([e[2] for e in edits["bn-BD"]], [2, 1, None])

    def test_the_note_about_missing_glyphs_is_skipped(self):
        edits = parse_export('=== ar-AE ===\nKC_A altgr: U"x"\n# no font has these glyphs yet: U+0610 x\n')
        self.assertEqual(len(edits["ar-AE"]), 1)


if __name__ == "__main__":
    unittest.main()
