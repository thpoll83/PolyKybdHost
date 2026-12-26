"""The key list of the layout editor: keycap pictures with the names, or the names only."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtWidgets import QApplication
except ImportError as e:                      # pragma: no cover - PyQt5 not installed
    _IMPORT_ERR = e
else:
    _IMPORT_ERR = None
    from polyhost.gui.layout_dialog import kb_layout_dialog as kb
    from polyhost.gui.layout_dialog import keycode_browser_button as kbb
    from polyhost.gui.layout_dialog.text_fit import fits_at
    from tests.gui.kb_layout_screens_test import _Core, _Settings


class _MacroCore(_Core if _IMPORT_ERR is None else object):
    label = "Mail"

    def macro_list(self):
        return True, {"count": 1, "macros": [
            {"id": 0, "label": self.label, "style": 0, "icon": 0, "text": "x", "steps": []}]}


@unittest.skipIf(_IMPORT_ERR is not None, "PyQt5 not installed")
class KeyListKeycapsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Held on the class: Qt needs one QApplication that outlives every widget. One
        # dialog for all tests, because it takes 3 s to build.
        cls.app = QApplication.instance() or QApplication([])
        cls.core = _MacroCore()
        cls.dlg = kb.KbLayoutDialog(cls.core, _Settings())
        cls.browser = cls.dlg.keycode_browser
        cls.buttons = {b.name: b for tiles in cls.browser._tiles.values() for b, _kc in tiles}

    @classmethod
    def tearDownClass(cls):
        cls.dlg.deleteLater()

    def setUp(self):
        self.assertTrue(self.dlg._previews_usable())
        self.dlg.set_list_keycaps(True)
        self.dlg.set_preview_language("en-US")
        self.browser.tabs.setCurrentIndex(0)
        self.dlg._redraw_key_list()          # the other tabs are not drawn again yet

    def _image(self, name):
        return self.buttons[name]._keycap.toImage()

    def _page_of(self, name):
        return next(page for page, tiles in self.browser._tiles.items()
                    if any(b.name == name for b, _kc in tiles))

    def test_it_shows_keycaps_and_keeps_the_name_of_a_key_without_one(self):
        self.assertTrue(self.dlg.list_buttons[True].isChecked())
        self.assertTrue(self.buttons["KC_A"].has_keycap())
        self.assertFalse(self.buttons["KC_NO"].has_keycap())
        self.assertNotEqual(self._image("KC_A"), self._image("KC_B"))
        self.assertEqual(self.buttons["KC_A"].size(), self.buttons["KC_NO"].size())

    def test_each_strip_is_beside_the_part_it_changes(self):
        self.dlg.show()
        self.app.processEvents()
        try:
            for strip, part in ((self.dlg.keycap_modes, self.dlg.view),
                                (self.dlg.list_modes, self.browser)):
                a, b = strip.geometry(), part.geometry()
                self.assertEqual((a.top(), a.bottom()), (b.top(), b.bottom()))
                self.assertGreater(a.left(), b.right())
                for button in strip.buttons.values():
                    self.assertTrue(strip.rect().contains(button.geometry()), button.text())
                    self.assertGreater(button.height(), button.width())
        finally:
            self.dlg.hide()

    def test_names_only_brings_the_square_tiles_back(self):
        self.dlg.list_buttons[False].click()
        self.assertFalse(self.buttons["KC_A"].has_keycap())
        self.assertEqual(self.buttons["KC_A"].width(), kbb.BUTTON_SIDE)
        self.assertEqual(self.buttons["KC_A"].height(), kbb.BUTTON_SIDE)
        self.dlg.list_buttons[True].click()
        self.assertTrue(self.buttons["KC_A"].has_keycap())

    def test_the_language_changes_the_pictures(self):
        english = self._image("KC_Z")
        self.dlg.set_preview_language("de-DE")
        self.assertNotEqual(self._image("KC_Z"), english)

    def test_a_tab_is_drawn_when_it_is_shown(self):
        page = self._page_of("KC_LEFT_SHIFT")
        self.assertIn(page, self.browser._stale)
        self.browser.tabs.setCurrentWidget(page)
        self.assertNotIn(page, self.browser._stale)
        self.assertTrue(self.buttons["KC_LEFT_SHIFT"].has_keycap())

    def test_a_macro_shows_its_label_and_follows_an_edit(self):
        self.browser.tabs.setCurrentWidget(self._page_of("QK_MACRO_0"))
        before = self._image("QK_MACRO_0")
        self.core.label = "Home"
        self.dlg.refresh_macro_keycaps()
        self.assertNotEqual(self._image("QK_MACRO_0"), before)

    def test_real_mode_does_not_change_the_pictures(self):
        flat = {}
        for mode in (kb.KEYCAP_PREVIEW, kb.KEYCAP_REAL):
            self.dlg.set_keycap_mode(mode)
            self.dlg._redraw_key_list()
            flat[mode] = self._image("KC_A")
        self.assertEqual(flat[kb.KEYCAP_PREVIEW], flat[kb.KEYCAP_REAL])

    def test_a_marked_tile_and_a_new_theme_keep_the_size(self):
        """The theme gives buttons a minimum height, which Qt writes over the tile's own
        when the style changes. The marked tile was 27 px high."""
        from polyhost.gui import theme
        old = self.app.styleSheet(), self.app.style().objectName(), self.app.palette()
        marked, other = self.buttons["KC_Q"], self.buttons["KC_A"]
        size = other.sizeHint()
        self.assertGreater(size.height(), kbb.BUTTON_SIDE)
        try:
            theme.apply_theme(self.app, theme.THEME_LIGHT)
            self.dlg.show()
            self.browser.show_key(self.browser.keycodes["KC_Q"])
            self.app.processEvents()
            for b in (marked, other):
                self.assertEqual((b.sizeHint(), b.size()), (size, size), b.name)
        finally:
            self.browser.show_key(None)
            self.dlg.hide()
            self.app.setStyleSheet(old[0])
            self.app.setStyle(old[1])
            self.app.setPalette(old[2])

    def test_a_marked_key_on_a_tab_not_drawn_before_is_in_view(self):
        self.dlg.show()
        self.app.processEvents()
        page = self._page_of("KC_F13")
        button, _kc = self.browser._tiles[page][300]
        self.assertIn(page, self.browser._stale)
        self.browser.show_key(self.browser.keycodes[button.name])
        self.app.processEvents()
        view, wanted = page.viewport(), self.browser.wanted
        at = wanted.mapTo(view, wanted.rect().topLeft())
        self.browser.show_key(None)
        self.dlg.hide()
        self.assertTrue(view.rect().contains(at), at)

    def test_every_name_fits_below_its_picture(self):
        bad, seen = [], 0
        for page in self.browser._tiles:
            self.browser.tabs.setCurrentWidget(page)
        for name, b in self.buttons.items():
            if not b.has_keycap():
                continue
            seen += 1
            r = b.label_rect()
            self.assertGreater(r.top(), kbb.PICTURE_GAP + b._keycap.height())
            self.assertTrue(b.rect().contains(r))
            if not fits_at(b.font(), b.caption(), b.get_font_size(), r.width(), r.height()):
                bad.append(name)
        self.assertGreater(seen, 500)
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
