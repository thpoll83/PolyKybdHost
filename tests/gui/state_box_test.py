"""The coloured box with the state of a window (gui/state_box.py)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Only a missing PyQt5 skips: a broken module must fail the run.
try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QColor, QPalette
    from PyQt5.QtWidgets import QApplication
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    from polyhost.gui import section_colors, theme
    from polyhost.gui.state_box import StateBox

LONG = "a line that is far too long for a narrow box and takes a few of them " * 3


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class StateBoxTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(self.app.setPalette, self.app.palette())

    def box(self, kind="ok", title="Saved", detail="All is well."):
        box = StateBox()
        self.addCleanup(box.deleteLater)
        box.resize(300, 60)
        box.show()
        box.set_state(kind, title, detail)
        self.app.processEvents()
        return box

    def test_the_text_reads_on_every_colour_of_both_themes(self):
        for palette in (theme.light_palette(), theme.dark_palette()):
            self.app.setPalette(palette)
            ink = palette.color(QPalette.WindowText).name()
            for kind in StateBox.KINDS:
                box = self.box(kind)
                image = box.grab().toImage()
                back = image.pixelColor(box.icon.x() - 3, box.height() // 2).name()
                with self.subTest(ink=ink, kind=kind, back=back):
                    self.assertNotEqual(back, palette.color(QPalette.Window).name())
                    self.assertGreaterEqual(section_colors.contrast(ink, back), 4.5)
                    # The icon has the hue of the box and can be seen on it.
                    icon = box.icon.pixmap().toImage()
                    color = next(c for y in range(icon.height()) for x in range(icon.width())
                                 if (c := icon.pixelColor(x, y)).alpha() == 255)
                    hues = color.hue(), QColor(back).hue()
                    self.assertLess(abs((hues[0] - hues[1] + 180) % 360 - 180), 15, hues)
                    self.assertGreaterEqual(section_colors.contrast(color.name(), back), 3)

    def test_it_follows_a_change_of_the_theme(self):
        self.app.setPalette(theme.light_palette())
        box = self.box()
        light = box.styleSheet()
        self.app.setPalette(theme.dark_palette())
        self.app.processEvents()
        self.assertNotEqual(box.styleSheet(), light)

    def test_two_states_of_one_colour_have_their_own_icons(self):
        box = self.box("info")
        info = box.icon.pixmap().toImage()
        box.set_state("busy", "Reading…")
        self.assertNotEqual(box.icon.pixmap().toImage(), info)

    def test_the_height_follows_the_text(self):
        box = self.box()
        short = box.minimumSizeHint().height()
        for text, higher in ((LONG, True), ("All is well.", False)):
            box.set_state("error", "Not saved", text)
            self.app.processEvents()
            self.assertEqual(box.minimumSizeHint().height() > short, higher)

    def test_the_edge_is_where_reading_starts(self):
        box = self.box()
        self.assertIn("border-left", box.styleSheet())
        box.setLayoutDirection(Qt.RightToLeft)
        self.assertIn("border-right", box.styleSheet())


if __name__ == "__main__":
    unittest.main()
