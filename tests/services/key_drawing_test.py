"""The shape-list renderer for drawn keys (services/key_drawing.py)."""
import unittest

import numpy as np

from polyhost.services import key_drawing as kd


class RenderTest(unittest.TestCase):

    def test_each_shape_draws(self):
        for shape in ({"rect": [2, 2, 10, 10], "fill": True},
                      {"ellipse": [10, 5, 20, 20]},
                      {"line": [0, 0, 71, 39], "width": 2},
                      {"polygon": [[5, 5], [30, 5], [15, 30]], "fill": True},
                      {"text": "F5", "at": [36, 20], "size": 18, "align": "center"},
                      {"icon": "concept:material:content_copy"},
                      {"bitmap": ["#.#", ".#."], "at": [3, 3], "scale": 2}):
            mask, notes = kd.render([shape])
            self.assertEqual(mask.shape, (40, 72))
            self.assertTrue(mask.any(), shape)
            self.assertEqual(notes, [])

    def test_a_filled_rect_is_exact(self):
        mask, _ = kd.render([{"rect": [10, 5, 4, 3], "fill": True}])
        self.assertEqual(kd.ink_box(mask), (10, 5, 4, 3))
        self.assertEqual(int(mask.sum()), 12)

    def test_erase_cuts_into_what_is_below(self):
        mask, _ = kd.render([{"rect": [0, 0, 72, 40], "fill": True},
                             {"rect": [10, 10, 5, 5], "fill": True, "erase": True}])
        self.assertFalse(mask[10:15, 10:15].any())
        self.assertEqual(int(mask.sum()), 72 * 40 - 25)

    def test_a_bitmap_is_pixel_exact_and_scaled(self):
        mask, _ = kd.render([{"bitmap": ["#.", ".#"], "at": [1, 1], "scale": 2}])
        expected = np.zeros((40, 72), dtype=bool)
        expected[1:3, 1:3] = expected[3:5, 3:5] = True
        np.testing.assert_array_equal(mask, expected)

    def test_an_icon_without_at_equals_its_library_frame(self):
        # So the keyboard can draw it from its own flash.
        mask, _ = kd.render([{"icon": "concept:material:content_copy"}])
        np.testing.assert_array_equal(mask, kd.icon_mask("concept:material:content_copy"))

    def test_an_icon_with_at_moves_its_ink(self):
        mask, _ = kd.render([{"icon": "concept:material:content_copy", "at": [0, 0]}])
        box = kd.ink_box(mask)
        self.assertEqual(box[:2], (0, 0))
        self.assertEqual(box[2:], kd.ink_box(kd.icon_mask("concept:material:content_copy"))[2:])

    def test_a_shape_outside_the_key_is_noted(self):
        _mask, notes = kd.render([{"rect": [100, 100, 3, 3]}])
        self.assertEqual(len(notes), 2)                 # the shape, and no lit pixel
        self.assertIn("no lit pixel", notes[1])
        _mask, notes = kd.render([{"rect": [100, 100, 3, 3]}, {"rect": [0, 0, 3, 3]}])
        self.assertEqual(len(notes), 1)

    def test_valign_puts_the_text_on_the_anchor(self):
        for valign, row in (("top", 2), ("bottom", 38)):
            mask, notes = kd.render([{"text": "H", "at": [36, row], "size": 16,
                                      "align": "center", "valign": valign}])
            self.assertEqual(notes, [], valign)
            rows = np.flatnonzero(mask.any(axis=1))
            if valign == "top":
                self.assertGreaterEqual(rows.min(), row)
                self.assertLessEqual(rows.min(), row + 3)
            else:
                self.assertLessEqual(rows.max(), row)
                self.assertGreaterEqual(rows.max(), row - 3)
        middle, _n = kd.render([{"text": "H", "at": [36, 20], "size": 16, "align": "center"}])
        same, _n = kd.render([{"text": "H", "at": [36, 20], "size": 16, "align": "center",
                               "valign": "middle"}])
        self.assertTrue((middle == same).all())       # middle is the default

    def test_text_past_the_key_edge_is_noted(self):
        _mask, notes = kd.render([{"text": "HELLO", "at": [0, 0], "size": 20}])
        self.assertEqual(len(notes), 1)
        self.assertIn("runs past the key edge", notes[0])
        _mask, notes = kd.render([{"text": "HI", "at": [36, 0], "size": 20,
                                   "align": "center", "valign": "top"}])
        self.assertEqual(notes, [])

    def test_clear_blanks_everything_drawn_before_it(self):
        mask, notes = kd.render([{"rect": [0, 0, 72, 40], "fill": True}, {"clear": True}])
        self.assertFalse(mask.any())
        # No lit pixel is no image: the note says the key keeps its own look.
        self.assertEqual(len(notes), 1)
        self.assertIn("no lit pixel", notes[0])
        mask, _n = kd.render([{"clear": True}, {"rect": [0, 0, 2, 2], "fill": True}])
        self.assertEqual(int(mask.sum()), 4)

    def test_refusals(self):
        for shapes in ([], None, "rect", [{"rect": [0, 0, 0, 5]}], [{"rect": [0, 0, 5]}],
                       [{"rect": [0, 0, 5, 5], "line": [0, 0, 1, 1]}], [{"circle": [1, 2, 3]}],
                       [{"rect": [0, 0, 5, 5], "colour": "red"}], [{"rect": [0, 0, 5, 5], "fill": 1}],
                       [{"rect": [True, 0, 5, 5]}], [{"line": [0, 0, 5, 5], "width": 11}],
                       [{"text": "Ωmega"}], [{"text": ""}], [{"text": "x" * 65}],
                       [{"text": "a", "size": 41}], [{"text": "a", "align": "top"}],
                       [{"text": "a", "align": []}], [{"text": "a", "valign": "centre"}],
                       [{"text": "a", "valign": 1}], [{"clear": False}], [{"clear": 1}],
                       [{"clear": True, "erase": True, "at": [0, 0]}],
                       [{"icon": "no:such:icon"}], [{"bitmap": ["#x"]}], [{"bitmap": ["#"] * 41}],
                       [{"bitmap": ["#"], "scale": 5}], [{"polygon": [[0, 0], [1, 1]]}],
                       [{"rect": [0, 0, 1, 1]}] * 201):
            with self.assertRaises(kd.DrawingError, msg=repr(shapes)[:80]):
                kd.render(shapes)

    def test_find_icons(self):
        hits = kd.find_icons("content copy")
        self.assertIn("concept:material:content_copy", [h["name"] for h in hits])
        self.assertTrue(all(len(h["size"]) == 2 for h in hits))
        self.assertEqual(kd.find_icons(""), [])
        self.assertLessEqual(len(kd.find_icons("concept")), 20)




class IconNamesFirstEntryTest(unittest.TestCase):
    """A file name shared by several drawings gives the first (most-used) one."""

    def test_duplicate_name_gives_the_first_entry(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        from polyhost.services import key_drawing as kd
        with tempfile.TemporaryDirectory() as tmp:
            ids = Path(tmp) / "icon_ids.yaml"
            ids.write_text("- id: 3\n  name: pause.png\n- id: 9\n  name: pause.png\n"
                           "- id: 4\n  name: stop.png\n", encoding="utf-8")
            kd.icon_names.cache_clear()
            try:
                with mock.patch.object(kd, "ICON_IDS", ids):
                    self.assertEqual(kd.icon_names(), {"pause.png": 3, "stop.png": 4})
            finally:
                kd.icon_names.cache_clear()


if __name__ == "__main__":
    unittest.main()
