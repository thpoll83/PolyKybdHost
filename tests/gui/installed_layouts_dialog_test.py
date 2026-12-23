"""gui/installed_layouts_dialog.py: what is listed, and what Remove does with the ticks."""
import os
import time
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication  # noqa: E402

from polyhost.gui import installed_layouts_dialog as dialogs  # noqa: E402
from polyhost.input import layout_installer  # noqa: E402
from polyhost.input.os_layouts import LayoutError, SystemLayout  # noqa: E402

_APP = QApplication.instance() or QApplication([])
US = SystemLayout("en-US 0409:00000409", "English (United States)", "US", needed=True)
GERMAN = SystemLayout("de-DE 0407:00000407", "German (Germany)", "German")


class _Installer:
    class ERROR(Exception):
        pass
    IN_THREAD = True
    tags = ["la-VA", "pcm-NG"]
    desktop = staticmethod(lambda: "a desktop")
    layout_name = staticmethod(str.lower)

    def installed_tags(self):
        return list(self.tags)


class InstalledLayoutsTest(unittest.TestCase):

    def setUp(self):
        self.installer, self.calls = _Installer(), []
        self.helper = mock.Mock(TURN_ON_IN_THREAD=True, LISTS_LAYOUTS=True)
        self.helper.system_layouts.return_value = [US, GERMAN]
        self.helper.turn_off_layouts.side_effect = lambda ids: self.calls.append(ids)
        for target, name, value in (
                (dialogs, "installer", lambda: self.installer),
                (layout_installer, "remove_all", self.calls.append),
                (layout_installer, "still_allowed", lambda: True)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.changed = mock.Mock()
        self.dialog = dialogs.InstalledLayoutsDialog(self.helper, on_changed=self.changed)
        self.addCleanup(self.dialog.close)
        self.dialog.show()
        self.dialog.load()
        self.settle()

    def settle(self):
        end = time.time() + 10
        while self.dialog.busy:
            self.assertLess(time.time(), end, "timeout")
            _APP.processEvents()
            time.sleep(0.005)

    def remove(self, *boxes):
        for box in boxes:
            box.setChecked(True)
        self.dialog.remove_button.click()
        self.settle()

    def test_nothing_is_selected_at_first(self):
        self.assertEqual((list(self.dialog.ours), list(self.dialog.system)),
                         (["la-VA", "pcm-NG"], [US.id, GERMAN.id]))
        self.assertFalse(self.dialog.remove_button.isEnabled())
        self.assertFalse(self.dialog.system[US.id].isEnabled())
        self.assertIn("German (Germany)", self.dialog.system[GERMAN.id].text())

    def test_the_selected_ones_are_removed_in_one_step(self):
        self.helper.system_layouts.return_value = [US]
        self.remove(*self.dialog.ours.values(), self.dialog.system[GERMAN.id])
        self.assertEqual(self.calls, [["la-VA", "pcm-NG"], [GERMAN.id]])
        self.assertEqual(list(self.dialog.system), [US.id])
        self.changed.assert_called_once_with()
        self.assertIsNone(self.helper.list)

    def test_a_layout_that_is_only_loaded_can_be_removed(self):
        left = SystemLayout("loaded fc470476", "Latin", "fc470476", gone=True)
        self.helper.system_layouts.return_value = [US, left]
        self.dialog.load()
        self.settle()
        self.assertIn("Latin", self.dialog.system[left.id].text())
        self.remove(self.dialog.system[left.id])
        self.assertEqual(self.calls, [[left.id]])

    def test_a_refusal_stops_the_rest(self):
        with mock.patch.object(layout_installer, "remove_all",
                               side_effect=_Installer.ERROR("no permission")):
            self.remove(self.dialog.ours["la-VA"], self.dialog.system[GERMAN.id])
        self.assertEqual(self.calls, [])
        self.assertIn("no permission", self.dialog.status.text())
        self.assertIn("la-VA", self.dialog.ours)

    def test_the_setting_turned_off_removes_nothing(self):
        with mock.patch.object(layout_installer, "still_allowed", lambda: False):
            self.remove(self.dialog.ours["la-VA"])
        self.assertEqual(self.calls, [])
        self.assertTrue(self.dialog.status.text())

    def test_ours_are_listed_when_the_system_does_not_answer(self):
        self.helper.system_layouts.side_effect = LayoutError("no answer")
        self.dialog.load()
        self.settle()
        self.assertEqual((list(self.dialog.ours), self.dialog.system), (["la-VA", "pcm-NG"], {}))
        self.assertIn("no answer", self.dialog.status.text())

    def test_an_unknown_desktop_needs_the_word_of_the_user(self):
        with mock.patch.object(_Installer, "desktop", staticmethod(lambda: None)), \
                mock.patch.object(dialogs.message_box, "question",
                                  return_value=dialogs.QMessageBox.No) as question:
            self.remove(self.dialog.ours["la-VA"])
        self.assertIn("la-va", question.call_args.args[2])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
