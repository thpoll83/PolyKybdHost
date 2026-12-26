"""The layout dialog's OS list: what it opens on, and that a change redraws the keys."""
import os
import sys
import unittest
import unittest.mock
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

_IMPORT_ERR = None
try:
    from PyQt5.QtWidgets import QApplication
    import polyhost.gui.layout_dialog.kb_layout_dialog as kb
    from polyhost.device.command_ids import OsType
    from polyhost.gui.layout_dialog.keycap_preview import KeycapPreview
    from tests.gui.kb_layout_screens_test import _Core, _Settings
except ImportError as e:
    _IMPORT_ERR = e

KC_LGUI, KC_GRAVE = 0xE3, 0x35


@unittest.skipIf(_IMPORT_ERR is not None, "PyQt5 not installed")
class PreviewOsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Held on the class: Qt needs one QApplication that outlives every widget.
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self, status=None, local=None):
        core = _Core()
        core.get_status = lambda: dict(status or {})
        with unittest.mock.patch.object(kb, "get_host_os", lambda: local or OsType.WINDOWS):
            return kb.KbLayoutDialog(core, _Settings())

    def test_it_opens_on_the_os_the_host_sent_the_keyboard(self):
        dlg = self._dialog({"host_os": "LINUX_KDE"}, OsType.MACOS)
        self.assertEqual(dlg.preview_os.currentData(), "LINUX")
        self.assertEqual(dlg._preview._os, "LINUX")

    def test_without_one_it_opens_on_this_computers_os(self):
        for status in ({}, {"host_os": None}, {"host_os": "UNKNOWN"}):
            dlg = self._dialog(status, OsType.MACOS)
            self.assertEqual(dlg.preview_os.currentData(), "MACOS", status)

    def test_an_unknown_os_selects_nothing(self):
        dlg = self._dialog({}, OsType.UNKNOWN)
        self.assertEqual(dlg.preview_os.currentIndex(), -1)
        self.assertIsNone(dlg._preview._os)

    def test_the_list_has_the_three_systems_with_their_own_legends(self):
        self.assertEqual([d for d, _text in kb.PREVIEW_OS], ["WINDOWS", "MACOS", "LINUX"])

    def test_every_linux_desktop_opens_on_linux(self):
        for o in OsType:
            if o.name.startswith("LINUX"):
                with unittest.mock.patch.object(kb, "get_host_os", lambda o=o: o):
                    # The method alone: a dialog takes 3 s to build.
                    dlg = SimpleNamespace(_cached_status=dict)
                    self.assertEqual(kb.KbLayoutDialog._keyboard_os(dlg), "LINUX", o)

    def test_a_change_drops_the_drawn_keys(self):
        dlg = self._dialog({"host_os": "WINDOWS"})
        dlg._key_cache["x"] = 1
        with unittest.mock.patch.object(dlg, "set_keycodes_for_layer") as redraw:
            dlg.key_buffer = b"\0"
            dlg.preview_os.setCurrentIndex(dlg.preview_os.findData("MACOS"))
        redraw.assert_called_once()
        self.assertEqual(dlg._key_cache, {})
        self.assertEqual(dlg._preview._os, "MACOS")

    def test_symbol_mode_and_a_list_of_names_disable_it(self):
        dlg = self._dialog()
        dlg.set_keycap_mode(kb.KEYCAP_SYMBOL)
        self.assertTrue(dlg.preview_os.isEnabled())     # the key list draws keycaps
        dlg.set_list_keycaps(False)
        self.assertFalse(dlg.preview_os.isEnabled())
        dlg.set_keycap_mode(kb.KEYCAP_PREVIEW)
        self.assertTrue(dlg.preview_os.isEnabled())


@unittest.skipIf(_IMPORT_ERR is not None, "PyQt5 not installed")
class ShippedOsLegendsTest(unittest.TestCase):
    """The shipped data, drawn: the keys that differ do, and the others do not."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.p = KeycapPreview(source="shipped")

    def _draw(self, os_name, keycode, name, lang="en-US"):
        self.assertTrue(self.p.set_language(lang))
        self.p.set_os(os_name)
        img = self.p.render(keycode, name)
        return img.bits().asstring(img.byteCount())

    def test_the_gui_key_has_its_own_picture_on_every_os(self):
        drawn = {n: self._draw(n, KC_LGUI, "KC_LGUI") for n, _t in kb.PREVIEW_OS}
        self.assertEqual(len(set(drawn.values())), len(drawn))

    def test_a_language_with_linux_legends_changes_on_linux_only(self):
        """se-SE KC_GRAVE: | and section sign on Linux."""
        args = (KC_GRAVE, "KC_GRAVE", "se-SE")
        self.assertNotEqual(self._draw("LINUX", *args), self._draw("WINDOWS", *args))
        self.assertEqual(self._draw("WINDOWS", *args), self._draw(None, *args))

    def test_a_language_without_os_legends_stays_the_same(self):
        self.assertEqual(self._draw("LINUX", KC_GRAVE, "KC_GRAVE"),
                         self._draw("MACOS", KC_GRAVE, "KC_GRAVE"))


if __name__ == "__main__":
    unittest.main()
