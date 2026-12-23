"""The open list of a combo box under the application style sheet (gui/theme.py)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtWidgets import QApplication, QComboBox
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    from polyhost.gui import theme


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class ComboPopupTest(unittest.TestCase):

    @staticmethod
    def text_left(image, rect, ratio):
        """The first column in `rect` that has text, seen from the row's own background."""
        y0, y1 = int((rect.top() + 4) * ratio), int((rect.bottom() - 4) * ratio)
        ground = image.pixelColor(image.width() - int(8 * ratio), (y0 + y1) // 2)
        return next(x for x in range(int((rect.left() + 3) * ratio), image.width())
                    if any(abs(image.pixelColor(x, y).lightness() - ground.lightness()) > 40
                           for y in range(y0, y1)))

    def test_the_selected_row_has_the_accent_colour(self):
        """It was white text on white in the light theme. The text stays in its place."""
        app = QApplication.instance() or QApplication([])
        before = app.styleSheet(), app.palette()
        self.addCleanup(app.setPalette, before[1])
        self.addCleanup(app.setStyleSheet, before[0])
        for name in (theme.THEME_LIGHT, theme.THEME_DARK):
            with self.subTest(theme=name):
                theme.apply_theme(app, name)
                box = QComboBox()
                self.addCleanup(box.deleteLater)
                box.addItems(["Row", "Row", "Row"])
                box.resize(300, box.sizeHint().height())
                box.show()
                box.showPopup()
                view = box.view()
                view.setCurrentIndex(box.model().index(1, 0))
                app.processEvents()
                popup = view.window()
                image = popup.grab().toImage()
                spot = view.viewport().mapTo(popup, view.visualRect(view.currentIndex()).center())
                spot.setX(popup.width() - 8)               # right of the text
                colour = image.pixelColor(spot * image.devicePixelRatio())
                left = []
                for i in (0, 1):
                    rect = view.visualRect(box.model().index(i, 0))
                    rect.moveTopLeft(view.viewport().mapTo(popup, rect.topLeft()))
                    left.append(self.text_left(image, rect, image.devicePixelRatio()))
                box.hidePopup()
                # Not equal: the edge of a letter is blended with the row's colour, so in some
                # fonts the text starts one pixel later on the accent colour.
                self.assertAlmostEqual(left[1], left[0], delta=image.devicePixelRatio())
                self.assertEqual(colour.name(), theme.ACCENT_COLOR.name())


if __name__ == "__main__":
    unittest.main()
