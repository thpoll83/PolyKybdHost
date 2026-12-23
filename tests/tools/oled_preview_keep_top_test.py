"""HINT_TOP (\\x1A): a legend too tall for the keycap keeps its top instead of its
bottom. Mirrors legend_plan_clamp_keep_top() and cell_keeps_top() in the firmware."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import oled_preview as op  # noqa: E402


class KeepTopTest(unittest.TestCase):

    def test_an_over_size_box_keeps_its_bottom_by_default(self):
        _x, y = op.clamp_legend(op.BUFFER_X + 10, 30, 0, 9, -42, 0)
        self.assertEqual(y, op.OLED_H - 1)          # bottom row visible, top cut

    def test_keep_top_keeps_the_top_of_an_over_size_box(self):
        _x, y = op.clamp_legend(op.BUFFER_X + 10, 30, 0, 9, -42, 0, keep_top=True)
        self.assertEqual(y - 42, 0)                 # top row visible, bottom cut

    def test_a_box_that_fits_is_placed_the_same_way(self):
        for y0 in (-5, 10, 60):
            self.assertEqual(op.clamp_legend(op.BUFFER_X + 90, y0, 0, 9, -20, 2),
                             op.clamp_legend(op.BUFFER_X + 90, y0, 0, 9, -20, 2, keep_top=True))

    def test_the_marker_is_read_alone_or_after_the_held_marker(self):
        self.assertTrue(op.keeps_top([op.HINT_TOP, ord("a")]))
        self.assertTrue(op.keeps_top([op.HINT_HELD, op.HINT_TOP, ord("a")]))
        self.assertFalse(op.keeps_top([ord("a"), op.HINT_TOP]))
        self.assertFalse(op.keeps_top(None))

    def test_the_held_view_drops_the_marker(self):
        self.assertEqual(op.skip_preview_prefix([op.HINT_HELD, op.HINT_TOP, op.HINT_SMALL, 0x0c, ord("a")]),
                         [ord("a")])

    def test_the_held_view_drops_the_cut_marker_of_a_half_size_preview(self):
        self.assertEqual(op.skip_preview_prefix([op.HINT_SMALL, op.HINT_CUT, 0x0c, ord("a")]), [ord("a")])


if __name__ == "__main__":
    unittest.main()
