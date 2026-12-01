"""Tray > Maintenance > Made by AI assistants (gui/user_overlays_dialog.py): the
overlay sets and the assistant's tutorials, each with Remove."""
import os
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication, QLabel, QPushButton
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    # Outside the guard: a broken module must fail the run, not skip its tests.
    from polyhost.gui import user_overlays_dialog as uod


class _Core:
    def __init__(self):
        self.sets = [{"app": "*", "keys": 2}]
        self.tutorials = [
            {"id": "brightness", "title": {"en": "Brightness"}, "steps": 5, "source": "shipped"},
            {"id": "ai-demo", "title": {"en": "Find Escape"}, "steps": 2, "source": "assistant"}]
        self.errors = [
            {"path": "/cfg/assistant_tutorials/brightness.yaml", "source": "assistant",
             "error": "id 'brightness' belongs to a shipped tutorial"},
            {"path": "/cfg/tutorials/mine.yaml", "source": "user", "error": "not valid YAML"}]
        self.calls = []
        self.fail_delete = False

    def user_overlay_list(self):
        return True, list(self.sets)

    def tutorials_list(self):
        return {"tutorials": list(self.tutorials), "errors": list(self.errors)}

    def user_overlay_clear(self, app):
        self.calls.append(("clear", app))
        self.sets = []
        return True, {"removed": True}

    def tutorial_delete(self, tid):
        self.calls.append(("delete", tid))
        if self.fail_delete:
            return False, "the file is in use"
        self.tutorials = [t for t in self.tutorials if t["id"] != tid]
        return True, {"removed": True}


@unittest.skipIf(_IMPORT_ERR is not None, f"Qt unavailable: {_IMPORT_ERR}")
class UserOverlaysDialogTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _dialog(self, core):
        dlg = uod.UserOverlaysDialog(core, lambda fn, done: done(*fn()))
        self.addCleanup(dlg.deleteLater)
        dlg.load()
        return dlg

    def _labels(self, dlg):
        return [w.text() for w in dlg.scroll.widget().findChildren(QLabel)]

    def _remove_button(self, dlg, tooltip_part):
        return next(b for b in dlg.scroll.widget().findChildren(QPushButton)
                    if tooltip_part in b.toolTip())

    def test_only_the_assistants_tutorials_are_listed(self):
        labels = self._labels(self._dialog(_Core()))
        self.assertIn("Find Escape", labels)
        self.assertNotIn("Brightness", labels)
        self.assertIn("Every app", labels)

    def test_a_skipped_assistant_file_is_listed_with_its_reason(self):
        core = _Core()
        dlg = self._dialog(core)
        labels = self._labels(dlg)
        self.assertIn("brightness", labels)
        self.assertTrue(any("belongs to a shipped tutorial" in t for t in labels))
        self.assertNotIn("mine", labels)
        self._remove_button(dlg, "brightness").click()
        self.assertEqual(core.calls, [("delete", "brightness")])

    def test_the_title_follows_the_ui_language(self):
        core = _Core()
        core.tutorials[1]["title"] = {"en": "Find Escape", "de": "Escape finden"}
        with mock.patch.object(uod, "current_language", return_value="de"):
            self.assertIn("Escape finden", self._labels(self._dialog(core)))

    def test_a_title_is_shown_as_plain_text(self):
        core = _Core()
        core.tutorials[1]["title"] = {"en": "<b>bold</b>"}
        title = next(w for w in self._dialog(core).scroll.widget().findChildren(QLabel)
                     if w.text() == "<b>bold</b>")
        self.assertEqual(title.textFormat(), Qt.PlainText)

    def test_remove_a_tutorial_and_a_set(self):
        core = _Core()
        dlg = self._dialog(core)
        self._remove_button(dlg, "Find Escape").click()
        self.assertEqual(core.calls, [("delete", "ai-demo")])
        self.assertNotIn("Find Escape", self._labels(dlg))
        self._remove_button(dlg, "Every app").click()
        self.assertEqual(core.calls[-1], ("clear", "*"))

    def test_a_failed_removal_keeps_its_error(self):
        core = _Core()
        core.fail_delete = True
        dlg = self._dialog(core)
        button = self._remove_button(dlg, "Find Escape")
        button.click()
        self.assertIn("the file is in use", dlg.status.text())
        self.assertTrue(button.isEnabled())


if __name__ == "__main__":
    unittest.main()
