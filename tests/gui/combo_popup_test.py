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

    def test_the_selected_row_has_the_accent_colour(self):
        """It was white text on white in the light theme."""
        app = QApplication.instance() or QApplication([])
        before = app.styleSheet(), app.palette()
        self.addCleanup(app.setPalette, before[1])
        self.addCleanup(app.setStyleSheet, before[0])
        for name in (theme.THEME_LIGHT, theme.THEME_DARK):
            with self.subTest(theme=name):
                theme.apply_theme(app, name)
                box = QComboBox()
                self.addCleanup(box.deleteLater)
                box.addItems(["one", "two", "three"])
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
                box.hidePopup()
                self.assertEqual(colour.name(), theme.ACCENT_COLOR.name())


if __name__ == "__main__":
    unittest.main()
