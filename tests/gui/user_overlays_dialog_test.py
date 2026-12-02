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
        self.macros = [{"id": 4, "label": "", "text": "git status",
                        "keys": [{"layer": 0, "row": 2, "col": 2},
                                 {"layer": 1, "row": 0, "col": 0}]}]
        self.macro_error = None
        self.changes = [
            {"seq": 1, "group": 1, "time": 1700000000, "kind": "key"},
            {"seq": 2, "group": 1, "time": 1700000000, "kind": "key"},
            {"seq": 4, "group": 1, "time": 1700000000, "kind": "key"},
            {"seq": 3, "group": 2, "time": 1700000100, "kind": "macro"}]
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

    def assistant_macro_review(self):
        if self.macro_error:
            return False, self.macro_error
        return True, {"macros": list(self.macros)}

    def macro_clear(self, mid):
        self.calls.append(("macro_clear", mid))
        self.macros = [m for m in self.macros if m["id"] != mid]
        return True, {"id": mid}

    def assistant_changes(self):
        return True, {"changes": list(self.changes), "max": 100}

    def assistant_forget(self, group=None):
        self.calls.append(("forget", group))
        before = len(self.changes)
        self.changes = [c for c in self.changes if group is not None and c["group"] != group]
        return True, {"forgotten": before - len(self.changes)}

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

    def test_a_tooltip_shows_an_assistants_name_as_text(self):
        from PyQt5.QtGui import QTextDocument
        core = _Core()
        core.tutorials[1]["title"] = {"en": "<b>R&D</b>"}
        dlg = self._dialog(core)
        button = self._remove_button(dlg, "&lt;b&gt;R&amp;D&lt;/b&gt;")
        shown = QTextDocument()
        shown.setHtml(button.toolTip())
        self.assertIn("<b>R&D</b>", shown.toPlainText())

    def test_remove_a_tutorial_and_a_set(self):
        core = _Core()
        dlg = self._dialog(core)
        self._remove_button(dlg, "Find Escape").click()
        self.assertEqual(core.calls, [("delete", "ai-demo")])
        self.assertNotIn("Find Escape", self._labels(dlg))
        self._remove_button(dlg, "Every app").click()
        self.assertEqual(core.calls[-1], ("clear", "*"))

    def test_an_assistant_macro_shows_its_text_and_keys(self):
        from polyhost.services.key_names import load_table
        core = _Core()
        dlg = self._dialog(core)
        detail = next(t for t in self._labels(dlg) if "git status" in t)
        self.assertIn(load_table().name_at(2, 2), detail)
        self.assertIn("layer 1", detail)
        self._remove_button(dlg, "Macro 4").click()
        self.assertEqual(core.calls, [("macro_clear", 4)])
        self.assertFalse(any("git status" in t for t in self._labels(dlg)))

    def test_a_macro_changed_since_the_list_was_read_is_kept(self):
        core = _Core()
        dlg = self._dialog(core)
        core.macros[0]["text"] = "rm -rf ~"
        self._remove_button(dlg, "Macro 4").click()
        self.assertEqual(core.calls, [])
        self.assertIn("changed since", dlg.status.text())

    def test_an_unreadable_keyboard_keeps_the_other_sections(self):
        core = _Core()
        core.macro_error = "no keyboard"
        labels = self._labels(self._dialog(core))
        self.assertIn("Find Escape", labels)
        self.assertTrue(any("no keyboard" in t for t in labels))

    def test_a_failed_removal_keeps_its_error(self):
        core = _Core()
        core.fail_delete = True
        dlg = self._dialog(core)
        button = self._remove_button(dlg, "Find Escape")
        button.click()
        self.assertIn("the file is in use", dlg.status.text())
        self.assertTrue(button.isEnabled())


    def _button(self, dlg, text):
        return [b for b in dlg.scroll.widget().findChildren(QPushButton) if b.text() == text]

    def test_logged_groups_are_listed_newest_first_with_forget(self):
        core = _Core()
        dlg = self._dialog(core)
        labels = self._labels(dlg)
        self.assertIn("Keys: 3", labels)
        self.assertIn("Macros: 1", labels)
        self.assertLess(labels.index("Macros: 1"), labels.index("Keys: 3"))
        forget = self._button(dlg, "Forget")
        self.assertEqual(len(forget), 2)
        forget[0].click()
        self.assertEqual(core.calls, [("forget", 2)])
        self.assertNotIn("Macros: 1", self._labels(dlg))
        self.assertIn("Keys: 3", self._labels(dlg))

    def test_forget_all_empties_the_log(self):
        core = _Core()
        dlg = self._dialog(core)
        self._button(dlg, "Forget all")[0].click()
        self.assertEqual(core.calls, [("forget", None)])
        self.assertIn("There are no logged changes.", self._labels(dlg))
        self.assertEqual(self._button(dlg, "Forget all"), [])

    def test_an_unreadable_log_leaves_the_other_sections(self):
        core = _Core()
        core.assistant_changes = lambda: (False, "broken")
        labels = self._labels(self._dialog(core))
        self.assertIn("Cannot read the logged changes: broken", labels)
        self.assertIn("Find Escape", labels)

if __name__ == "__main__":
    unittest.main()
