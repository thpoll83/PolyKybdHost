"""The window with the tabs "Key layout" and "Custom languages" (gui/keyboard_editor.py)."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_IMPORT_ERR = None
try:
    from PyQt5.QtWidgets import QApplication, QMessageBox

    from polyhost.device.device_settings import DeviceSettings
    from polyhost.device.keys import KeyCode
    from polyhost.gui import keyboard_editor as ke, user_languages_tab as ult
    from polyhost.gui.layout_dialog.kb_layout_dialog import KbLayoutDialog
except Exception as e:  # pragma: no cover
    _IMPORT_ERR = e

Q, W, E, ESC = 9, 10, 11, 0         # matrix indexes
SIZE = 80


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
        page = self.editor.keys
        self.editor.open(ke.LANGUAGES)
        self.assertEqual(self.editor.pages.currentIndex(), ke.LANGUAGES)
        self.editor.open(ke.KEYS)
        self.assertIs(self.editor.keys, page)
        self.assertEqual(self.editor.pages.currentIndex(), ke.KEYS)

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

    def test_closing_asks_for_unsaved_legends(self):
        self.editor.open(ke.LANGUAGES)
        legend = self.editor.languages.rows["normal"].legend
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
