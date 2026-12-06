"""gui/menu_tiles.py: tile captions, and gui/keycap_tiles.py: the tile pictures."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication  # noqa: E402

from polyhost.gui import keycap_tiles, menu_tiles  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class PanelTest(unittest.TestCase):

    def test_every_panel_has_ink_except_off(self):
        panels = (keycap_tiles.size_panels([0, 1, 2])
                  + [keycap_tiles.brightness_panel(v) for v in (2, 25, 50)]
                  + [keycap_tiles.idle_panel(s) for s in range(4)]
                  + [keycap_tiles.script_panel(0)])
        for panel in panels:
            self.assertEqual(panel.size, (keycap_tiles.PANEL_W, keycap_tiles.PANEL_H))
            self.assertGreater(panel.getextrema()[1], 0)

    def test_sizes_grow(self):
        heights = [p.getbbox()[3] - p.getbbox()[1] for p in keycap_tiles.size_panels([0, 1, 2])]
        self.assertLess(heights[0], heights[1])
        self.assertLess(heights[1], heights[2])

    def test_the_automatic_brightness_tile_has_ink(self):
        panel = keycap_tiles.auto_brightness_panel()
        self.assertEqual(panel.size, (keycap_tiles.PANEL_W, keycap_tiles.PANEL_H))
        self.assertGreater(panel.getextrema()[1], 0)

    def test_brightness_rises_with_the_level(self):
        tops = [keycap_tiles.brightness_panel(v).getextrema()[1] for v in (2, 25, 50)]
        self.assertEqual(tops, sorted(tops))
        self.assertLess(tops[0], tops[2])


class _FixedMetrics:
    """The two QFontMetrics calls wrap_caption makes, with advances that do not
    depend on the installed fonts: 12 px for a wide (CJK) character, 6 px for
    any other."""

    def horizontalAdvance(self, text):
        return sum(12 if menu_tiles._is_wide(c) else 6 for c in text)

    def elidedText(self, text, _mode, width):
        if self.horizontalAdvance(text) <= width:
            return text
        while text and self.horizontalAdvance(text + "\u2026") > width:
            text = text[:-1]
        return text + "\u2026"


class _AlwaysElides(_FixedMetrics):
    """elidedText() shortens every line, as QFontMetrics does for a line of
    exactly the given width with some fonts."""

    def elidedText(self, text, _mode, width):
        return text[:-1] + "\u2026"


class ReviewFixes786Test(unittest.TestCase):
    """Caption wrapping (CodeRabbit and Revix findings on #786)."""

    def _fm(self):
        from PyQt5.QtGui import QFontMetrics, QFont
        return QFontMetrics(QFont())

    def test_a_caption_without_spaces_wraps(self):
        fm = self._fm()
        text = "\u30ad\u30fc\u30dc\u30fc\u30c9\u306e\u30af\u30e9\u30c3\u30b7\u30e5\u8a18\u9332"
        width = fm.horizontalAdvance(text) * 6 // 10
        out = menu_tiles.wrap_caption(text, fm, width)
        self.assertEqual(out.replace("\n", ""), text)       # whole, on two lines
        self.assertEqual(len(out.split("\n")), 2)

    def test_the_space_before_a_cjk_word_is_kept(self):
        # Revix on #786: "Firmware 固件" was drawn as "Firmware固件".
        # Fixed advances, not the machine's font: without a CJK font every
        # character of the second word is a narrow placeholder box, the word
        # then fits on a line whole and is never split (GitHub runners,
        # 2026-12-05). The split is what this test is about.
        fm = _FixedMetrics()
        text = "Firmware \u56fa\u4ef6\u66f4\u65b0\u68c0\u67e5\u5de5\u5177"
        # Room for the Latin word and three CJK characters on the first line.
        out = menu_tiles.wrap_caption(text, fm, fm.horizontalAdvance("Firmware \u56fa\u4ef6\u66f4"))
        self.assertTrue(out.startswith("Firmware \u56fa\u4ef6"), out)

    def test_latin_words_still_break_only_at_spaces(self):
        fm = self._fm()
        out = menu_tiles.wrap_caption("Report a Problem", fm, fm.horizontalAdvance("Report a"))
        self.assertEqual(out, "Report a\nProblem")

    def test_a_line_that_fits_is_not_shortened_with_any_installed_font(self):
        # The case above with every font family of the machine, because the
        # default font decides whether elidedText() and horizontalAdvance()
        # agree on a line of exactly the given width.
        from PyQt5.QtGui import QFont, QFontDatabase, QFontMetrics
        for family in QFontDatabase().families():
            for size in (9, 10, 12):
                fm = QFontMetrics(QFont(family, size))
                out = menu_tiles.wrap_caption("Report a Problem", fm,
                                              fm.horizontalAdvance("Report a"))
                self.assertEqual(out.split("\n")[0], "Report a", (family, size))

    def test_a_line_that_fits_never_reaches_elidedText(self):
        fm = _AlwaysElides()
        out = menu_tiles.wrap_caption("Report a Problem", fm, fm.horizontalAdvance("Report a"))
        self.assertEqual(out, "Report a\nProblem")

    def test_a_word_wider_than_the_tile_is_still_shortened(self):
        fm = _FixedMetrics()
        out = menu_tiles.wrap_caption("Incomprehensibilities", fm, 60)
        self.assertTrue(out.endswith("\u2026"), out)
        self.assertLessEqual(fm.horizontalAdvance(out), 60)



if __name__ == "__main__":
    unittest.main()
