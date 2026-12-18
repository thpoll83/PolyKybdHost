"""gen_keycap_tuner: the dotted-circle switch data, and apply_tuner's caps line."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
from apply_tuner import parse_export  # noqa: E402
import gen_keycap_tuner as G  # noqa: E402


class _Font:
    def __init__(self, first, glyphs):
        self.first, self.glyphs = first, glyphs


class _Renderer:
    """Draws U+E100 (the circle form) and U+0941; U+0300 has no glyph."""
    def _font(self, cp):
        g = {"width": 5, "height": 5, "xAdvance": 0}
        return _Font(cp, [g]) if cp in (0xE100, 0x0941) else None


class CirclePairsTest(unittest.TestCase):
    named = {"DEVA_DC_0941": [0xE100], "VIET_DC_0300": [0xE1A0], "DEVANAGARI_0941": [0x0941]}

    def test_pairs_go_both_ways_and_skip_undrawable_marks(self):
        pairs = G.dotted_circle_pairs(self.named, _Renderer())
        self.assertEqual(pairs, {0xE100: 0x0941, 0x0941: 0xE100})

    def test_cell_gets_the_other_form(self):
        pairs = {0xE100: 0x0941, 0x0941: 0xE100}
        tok = G.make_tok_for(G.reverse_named(self.named))
        el = G.split_cps([0x05, 0xE100], tok)
        G.add_circle_alt(el, pairs, tok, {0xE100})
        self.assertTrue(el["circ"])
        self.assertEqual(el["alt"], {"glyph": [0x0941], "tok": "DEVANAGARI_0941"})
        self.assertEqual(el["esc"], [0x05])

    def test_multi_glyph_cell_has_no_switch(self):
        tok = G.make_tok_for({})
        el = G.split_cps([0x0915, 0x0941], tok)
        G.add_circle_alt(el, {0x0941: 0xE100}, tok, {0xE100})
        self.assertNotIn("alt", el)


class CapsLineTest(unittest.TestCase):
    def test_caps_line_writes_sub_column_2(self):
        edits = parse_export("=== hi-IN ===\nKC_W caps: DEVANAGARI_0948\n")
        (row, col, cell), = edits["hi-IN"]
        self.assertEqual((row, col, cell), ("KC_W", 2, "DEVANAGARI_0948"))


if __name__ == "__main__":
    unittest.main()
