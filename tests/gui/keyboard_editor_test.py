"""The window with the tabs "Key layout" and "Custom languages" (gui/keyboard_editor.py)."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_IMPORT_ERR = None
try:
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QApplication, QMenu, QMessageBox

    from polyhost.device.device_settings import DeviceSettings
    from polyhost.device.keys import KeyCode
    from polyhost.gui import keyboard_editor as ke, user_languages_tab as ult
    from polyhost.gui.layout_dialog import kb_layout_dialog as kbl
    from polyhost.gui.layout_dialog.kb_layout_dialog import KbLayoutDialog
except Exception as e:  # pragma: no cover
    _IMPORT_ERR = e

Q, W, E, ESC = 9, 10, 11, 0         # matrix indexes
SIZE = 80
MO_1 = 0x5221


class _Core:
    """Two layers: the default one is 1. On layer 0 the key Q is an E."""

    def __init__(self):
        layer = [0] * SIZE
        for index, name in ((Q, "KC_Q"), (W, "KC_W"), (E, "KC_E"), (ESC, "KC_ESCAPE")):
            layer[index] = KeyCode[name].value
        other = [0] * SIZE
        other[Q] = KeyCode.KC_E.value
        self.keymap = other + layer
        self.reads = []

    def keymap_layer_names(self):
        return True, ["Fn", "Base"]

    def keymap_layer_count(self):
        return True, 2

    def keymap_buffer(self):
        self.reads.append("keymap")
        return True, list(self.keymap)

    def keymap_default_layer(self):
        return True, 1

    def keymap_set(self, layer, row, col, keycode):
        return True, ""

    def macro_list(self):
        return True, {"macros": [], "count": 0}

    def subscribe(self, _cb):
        return lambda: None

    def settings_get(self, _key):
        return None

    def user_languages_get(self, with_keys=False, keys_of=None):
        self.reads.append("languages")
        slot = {"slot": 0, "filled": True, "code": "laVA", "tag": "la-VA", "override": False,
                "keys": {"KC_Q": {"normal": "q"}}}
        return True, {"available": True, "typing": {}, "flags": [], "own_picture": False,
                      "slots": [slot, {"slot": 1, "filled": False}]}


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class KeyboardEditorTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patch = mock.patch.object(ult.message_box, "question", return_value=QMessageBox.No)
        self.question = patch.start()
        self.addCleanup(patch.stop)
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        env = mock.patch.dict(os.environ, XDG_CONFIG_HOME=config.name)
        env.start()
        self.addCleanup(env.stop)
        self.core = _Core()
        self.editor = ke.KeyboardEditor(
            lambda: KbLayoutDialog(self.core, DeviceSettings()),
            lambda: ult.UserLanguagesTab(self.core, lambda fn, done: done(*fn())))
        self.addCleanup(self.editor.deleteLater)

    def show(self, tab):
        self.editor.pages.setCurrentIndex(tab)

    def click(self, index):
        self.editor.keys.select_index(index)

    def test_a_tab_is_made_when_it_is_shown(self):
        self.editor.open(ke.LANGUAGES)
        self.assertIsNone(self.editor.keys)
        self.assertEqual(self.editor.languages.draft.tag, "la-VA")
        self.show(ke.KEYS)
        self.assertFalse(self.editor.keys.isWindow())
        self.assertTrue(self.editor.keys.isVisible())
        self.assertFalse(self.editor.languages.isVisible())

    def test_the_tray_shows_the_other_tab_of_an_open_window(self):
        self.editor.open(ke.KEYS)
        self.editor.open(ke.LANGUAGES)
        self.assertEqual(self.editor.pages.currentIndex(), ke.LANGUAGES)
        self.editor.open(ke.KEYS)
        self.assertEqual(self.editor.pages.currentIndex(), ke.KEYS)

    def test_the_tray_reads_the_key_layout_again(self):
        """The window stays open while another keyboard is connected."""
        with mock.patch.object(self.core, "keymap_buffer", return_value=(False, None)):
            self.editor.open(ke.KEYS)
        self.assertFalse(self.editor.keys.keycode_browser.isEnabled())
        self.editor.open(ke.KEYS)
        self.assertTrue(self.editor.keys.keycode_browser.isEnabled())
        self.click(W)
        self.core.keymap[SIZE + W] = KeyCode.KC_A.value
        self.editor.open(ke.KEYS)
        self.assertEqual(self.editor.keys.default_layer_keycodes(), self.core.keymap[SIZE:])
        self.assertEqual(self.editor.keys.selected_index(), W)
        self.assertTrue(self.editor.keys.isVisible())
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual(len(self.editor.findChildren(KbLayoutDialog)), 1)

    def test_a_key_that_was_not_written_is_not_shown(self):
        self.editor.open(ke.KEYS)
        self.click(ESC)
        keys = self.editor.keys
        with mock.patch.object(self.core, "keymap_set", return_value=(False, "no answer")), \
                mock.patch.object(kbl.message_box, "warning") as told, \
                mock.patch.object(keys, "_show_key") as shown:
            keys.keycodeSelected("A", "KC_A", KeyCode.KC_A.value, None)
        told.assert_called_once()
        shown.assert_not_called()
        self.assertEqual(keys.default_layer_keycodes(), self.core.keymap[SIZE:])

    def test_an_unknown_default_layer_is_not_layer_0(self):
        with mock.patch.object(self.core, "keymap_default_layer", return_value=(False, None)):
            self.editor.open(ke.KEYS)
            self.click(Q)
            self.show(ke.LANGUAGES)
            self.assertIsNone(self.editor.languages.board.layer)
            self.assertEqual(self.editor.languages.key, "KC_E")       # Q on the layer shown
            self.editor.languages.place_wanted.emit("KC_X")
            self.assertEqual(self.editor.keys.keycode_browser.wanted.name, "KC_X")

    def test_the_tabs_share_the_width(self):
        self.editor.open(ke.KEYS)
        self.app.processEvents()
        bar = self.editor.pages.tabBar()
        widths = [bar.tabRect(i).width() for i in range(bar.count())]
        self.assertLessEqual(abs(sum(widths) - self.editor.pages.width()), 2)
        self.assertLessEqual(abs(widths[0] - widths[1]), 2)

    def test_the_icon_is_beside_the_text(self):
        self.editor.open(ke.KEYS)
        self.editor.resize(1500, 900)
        QApplication.processEvents()
        bar = self.editor.pages.tabBar()
        image = bar.grab().toImage()
        for page in (ke.KEYS, ke.LANGUAGES):
            tab = bar.tabRect(page)
            both = bar.iconSize().width() + bar.GAP + \
                bar.fontMetrics().horizontalAdvance(bar.tabText(page))
            self.assertGreater(tab.width(), both + 40)      # room to be apart
            row = range(tab.top(), tab.bottom() - 5)
            drawn = [x for x in range(tab.left(), tab.right())
                     if len({image.pixel(x, y) for y in row}) > 1]
            self.assertLessEqual(drawn[-1] - drawn[0], both + 2)
            self.assertAlmostEqual((drawn[0] + drawn[-1]) / 2, tab.center().x(), delta=4)

    def test_the_window_fits_a_small_screen(self):
        self.editor.open(ke.LANGUAGES)
        self.show(ke.KEYS)
        self.assertLess(self.editor.minimumSizeHint().width(), 1280)
        self.assertLess(self.editor.minimumSizeHint().height(), 680)

    def test_the_selected_key_goes_along(self):
        self.editor.open(ke.KEYS)
        self.click(W)
        self.show(ke.LANGUAGES)
        self.assertEqual(self.editor.languages.key, "KC_W")
        self.editor.languages.board.picked.emit("KC_E")
        self.show(ke.KEYS)
        self.assertEqual(self.editor.keys.selected_index(), E)
        self.assertTrue(self.editor.keys.selected_key.isSelected())

    def test_the_first_key_of_the_languages_tab_goes_along_too(self):
        self.editor.open(ke.LANGUAGES)
        self.show(ke.KEYS)
        self.assertEqual(self.editor.keys.selected_index(), Q)

    def test_a_key_without_a_legend_stays_selected(self):
        self.editor.open(ke.KEYS)
        self.click(ESC)
        self.show(ke.LANGUAGES)
        self.assertEqual(self.editor.languages.key, "KC_Q")
        self.show(ke.KEYS)
        self.assertEqual(self.editor.keys.selected_index(), ESC)

    def test_the_layer_shown_says_which_key_it_is(self):
        self.editor.open(ke.KEYS)
        self.editor.keys.set_keycodes_for_layer(0)
        self.click(Q)
        self.show(ke.LANGUAGES)
        self.assertEqual(self.editor.languages.key, "KC_E")

    def test_a_changed_key_layout_is_shown_at_once(self):
        self.editor.open(ke.KEYS)
        self.show(ke.LANGUAGES)
        self.show(ke.KEYS)
        self.click(ESC)
        self.editor.keys.keycodeSelected("A", "KC_A", KeyCode.KC_A.value, None)
        self.show(ke.LANGUAGES)
        self.assertEqual(self.editor.languages.key, "KC_A")
        self.assertEqual(len(self.editor.languages.board.items_of("KC_A")), 1)
        self.assertEqual(self.core.reads, ["keymap", "languages"])

    def test_edit_legend(self):
        self.editor.open(ke.KEYS)
        self.click(ESC)
        self.assertFalse(self.editor.keys.key_menu().actions()[0].isEnabled())
        self.click(W)
        action = self.editor.keys.key_menu().actions()[0]
        self.assertEqual(action.text(), "Edit legend…")
        self.assertTrue(action.isEnabled())
        self.editor.activateWindow()
        action.trigger()
        self.assertEqual(self.editor.pages.currentIndex(), ke.LANGUAGES)
        self.assertEqual(self.editor.languages.key, "KC_W")
        self.assertIs(self.editor.focusWidget(), self.editor.languages.card.rows["normal"].legend)

    def test_the_menu_of_a_key_does_not_stay(self):
        self.editor.open(ke.KEYS)
        keys = self.editor.keys
        item = next(iter(keys.keys.values()))
        at = keys.view.mapFromScene(item.sceneBoundingRect().center())
        with mock.patch.object(QMenu, "exec_") as shown:
            keys._show_key_menu(at)
        shown.assert_called_once()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual([m for m in keys.findChildren(QMenu) if m.actions()], [])

    def test_edit_legend_waits_for_the_keyboard(self):
        waiting = []
        self.editor._make[ke.LANGUAGES] = lambda: ult.UserLanguagesTab(
            self.core, lambda fn, done: waiting.append((fn, done)))
        self.editor.open(ke.KEYS)
        self.click(W)
        self.editor.keys.legend_wanted.emit()
        legend = self.editor.languages.card.rows["normal"].legend
        self.assertFalse(legend.isEnabled())
        for fn, done in waiting:
            done(*fn())
        self.assertEqual(self.editor.languages.key, "KC_W")
        self.assertIs(self.editor.focusWidget(), legend)

    def test_a_key_that_is_not_on_the_keyboard_gets_a_place(self):
        self.editor.open(ke.KEYS)
        self.editor.keys.set_keycodes_for_layer(0)
        self.click(ESC)
        self.show(ke.LANGUAGES)
        board = self.editor.languages.board
        self.assertFalse(board.place.isVisible())             # Q is on the default layer
        board.tile["KC_X"].click()
        self.assertEqual(self.editor.languages.key, "KC_X")   # its legend can be edited
        self.assertTrue(board.place.isVisible())
        board.place.click()
        keys = self.editor.keys
        self.assertEqual(self.editor.pages.currentIndex(), ke.KEYS)
        self.assertEqual(keys.current_layer, 1)
        self.assertIsNone(keys.selected_index())
        self.assertTrue(keys.hint.isVisible())
        wanted = keys.keycode_browser.wanted
        self.assertEqual(wanted.name, "KC_X")
        self.assertTrue(wanted.isVisible())
        wanted.click()                                        # no place chosen: nothing changes
        self.assertEqual(keys.default_layer_keycodes(), self.core.keymap[SIZE:])
        keys.key_buffer[SIZE + ESC] = MO_1                    # "Layers & Mods" is not opened
        self.click(ESC)
        self.assertTrue(wanted.isVisible())
        wanted.click()
        self.assertEqual(keys.default_layer_keycodes()[ESC], KeyCode.KC_X.value)
        keys.key_buffer[SIZE + W] = MO_1
        self.click(W)
        self.assertIs(keys.keycode_browser.tabs.currentWidget(), keys.keycode_browser.composer)
        self.assertFalse(keys.hint.isVisible())
        self.assertIsNone(keys.keycode_browser.wanted)
        self.show(ke.LANGUAGES)
        self.assertNotIn("KC_X", board.tile)

    def test_closing_asks_for_unsaved_legends(self):
        self.editor.open(ke.LANGUAGES)
        legend = self.editor.languages.card.rows["normal"].legend
        legend.setText("w")
        legend.textEdited.emit("w")
        self.show(ke.KEYS)
        self.editor.close()
        self.assertTrue(self.editor.isVisible())
        self.assertEqual(self.editor.pages.currentIndex(), ke.LANGUAGES)
        self.assertIn("Keys: Q", self.question.call_args.args[2])
        self.question.return_value = QMessageBox.Yes
        self.editor.close()
        self.assertFalse(self.editor.isVisible())

    def test_closing_without_changes_does_not_ask(self):
        self.editor.open(ke.KEYS)
        self.show(ke.LANGUAGES)
        self.editor.close()
        self.assertFalse(self.editor.isVisible())
        self.question.assert_not_called()


if __name__ == "__main__":
    unittest.main()
