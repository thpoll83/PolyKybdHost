"""The header of the key layout: the layer buttons, and the language and OS of the preview."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtGui import QFont
    from PyQt5.QtWidgets import QApplication
except ImportError as e:                      # pragma: no cover - PyQt5 not installed
    _IMPORT_ERR = e
else:
    _IMPORT_ERR = None
    from polyhost.gui.layout_dialog import kb_layout_dialog as kb

LAYERS = ["Qwerty", "Stag!", "ColemkDH", "Neo", "Workman", "Fn", "Numpad", "Utility", "MIDI"]


class _Core:
    """Enough of PolyCore for a board with nine layers, as many as the keyboard has."""

    def keymap_layer_names(self):
        return True, list(LAYERS)

    def keymap_layer_count(self):
        return True, len(LAYERS)

    def keymap_buffer(self):
        return True, [0] * (8 * 10 * len(LAYERS))

    def keymap_default_layer(self):
        return True, 0

    def macro_list(self):
        return True, {"macros": [], "count": 0}

    def subscribe(self, _cb):
        return lambda: None


class _Settings:
    MATRIX_COLUMNS = 8
    MATRIX_ROWS = 10


@unittest.skipIf(_IMPORT_ERR is not None, "PyQt5 not installed")
class HeaderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Held for the life of the tests: Qt needs one QApplication that outlives
        # every widget.
        cls.app = QApplication.instance() or QApplication([])
        cls.dlg = kb.KbLayoutDialog(_Core(), _Settings())
        cls.dlg.show()
        cls.buttons = cls.dlg.layers.group.buttons()

    @classmethod
    def tearDownClass(cls):
        cls.dlg.deleteLater()

    def _resize(self, width, height=1000):
        self.dlg.resize(width, height)
        for _i in range(3):
            self.app.processEvents()

    def test_every_button_is_visible_at_every_window_width(self):
        """Asserted on geometry: a button cut off by the bar still reports `isVisible()`.

        The bar was 40 px high at most: at 1500 px its second line was cut off, and at
        1100 px one of nine layers was left.
        """
        self.assertEqual(len(self.buttons), len(LAYERS))
        header = self.dlg.header
        for width in (2600, 1800, 1500, 1100, 900, 1800):
            with self.subTest(width=width):
                self._resize(width)
                self.assertEqual([b.text() for b in self.buttons
                                  if not self.dlg.layers.rect().contains(b.geometry())], [])
                self.assertTrue(header.rect().contains(self.dlg.layers.geometry()))
                self.assertTrue(header.rect().contains(header.view_choices.geometry()))
                for field in (self.dlg.preview_lang, self.dlg.preview_os):
                    self.assertTrue(header.view_choices.rect().contains(field.geometry()))

    def test_the_preview_choices_move_below_the_layers_and_back(self):
        header, layers = self.dlg.header, self.dlg.layers
        choices = header.view_choices
        # The width depends on the font, so it is measured.
        fits = header.one_line_width() + self.dlg.width() - header.width()
        for width, below in ((fits, False), (fits - 1, True), (fits, False)):
            with self.subTest(width=width):
                self._resize(width)
                self.assertEqual(choices.geometry().top() > layers.geometry().bottom(), below)
                if not below:
                    last = max(b.mapTo(self.dlg, b.rect().topRight()).x() for b in self.buttons)
                    self.assertGreater(choices.mapTo(self.dlg, choices.rect().topLeft()).x(), last)
                    self.assertEqual(len({b.geometry().center().y() for b in self.buttons}), 1)

    def test_the_narrowest_language_field_shows_a_whole_name_in_every_font(self):
        """A fixed minimum of 280 px cut the name off with the font of the app theme."""
        header, picker = self.dlg.header, self.dlg.preview_lang
        edit = picker.lineEdit()
        old, old_edit = picker.font(), edit.font()
        self.assertEqual(edit.text(), "English, United States (en-US)")
        try:
            for pixels in (12, 17, 26):
                with self.subTest(pixels=pixels):
                    font = QFont(old)
                    font.setPixelSize(pixels)
                    picker.setFont(font)
                    edit.setFont(font)       # does not follow the box by itself
                    self.app.processEvents()
                    self._resize(header.one_line_width() + self.dlg.width() - header.width())
                    self.assertLessEqual(header.view_choices.geometry().top(),
                                         header.layers.geometry().bottom())
                    self.assertGreater(edit.width(),
                                       edit.fontMetrics().horizontalAdvance(edit.text()))
        finally:
            picker.setFont(old)
            edit.setFont(old_edit)

    def test_a_tall_window_gives_its_height_to_the_keyboard_not_to_the_header(self):
        """On two lines the header took half of the spare height."""
        header = self.dlg.header
        fits = header.one_line_width() + self.dlg.width() - header.width()
        for width in (fits, fits - 1):
            with self.subTest(width=width):
                self._resize(width, 1500)
                self.assertEqual(header.height(),
                                 header.layout().heightForWidth(header.width()))

    def test_the_active_button_is_as_large_as_the_others_and_not_cut_off(self):
        """A bold checked button was wider than the width reserved from the regular font."""
        self._resize(2600)
        for active in (0, 3):
            self.dlg.layers.set_active(active)
            self.app.processEvents()
            self.assertEqual([b.isChecked() for b in self.buttons],
                             [i == active for i in range(len(LAYERS))])
            for b in self.buttons:
                self.assertGreaterEqual(b.width() + 1, b.sizeHint().width(), b.text())
        checked = self.buttons[3].sizeHint()
        self.dlg.layers.set_active(0)
        plain = self.buttons[3].sizeHint()
        self.assertLessEqual(abs(checked.height() - plain.height()), 1)
        self.assertLessEqual(abs(checked.width() - plain.width()), 1)


if __name__ == "__main__":
    unittest.main()
