"""The keyboard layout window of the Custom languages tab (gui/user_layout_dialog.py)."""
import os
import sys
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Only a missing PyQt5 skips: a broken module must fail the run.
try:
    from PyQt5.QtWidgets import QApplication, QMessageBox
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    from polyhost.gui import user_languages_tab as uld, user_layout_dialog as ulc
from polyhost import i18n
from polyhost.input import layout_installer, xkb_install
from polyhost.services.xkb_layout import SEVERAL_CHARACTERS, Layout, XkbError, layout_name

LA = {"KC_Q": {"normal": "ŧ", "shift": "Ŧ", "output": {"normal": "legend"}}}
EO = {"KC_W": {"normal": "ŝ", "shift": "Ŝ", "output": {"normal": "legend"}}}
SHOWN = {"KC_E": {"normal": "x", "shift": "X"}}              # legends without an output


class _Installer:
    """input/xkb_install.py without files or a desktop: {tag: layout text}."""
    ERROR, IN_THREAD, NAMES, layout_name = XkbError, True, True, staticmethod(layout_name)

    def __init__(self):
        self.titles = {}
        self.layouts, self.login, self.refused, self.todo, self.fail = {}, False, "", "", None
        self.known_desktop = True

    def desktop(self):
        return self if self.known_desktop else None

    def unsupported(self):
        return self.refused

    def installed_tags(self):
        return sorted(self.layouts)

    def installed(self, tag):
        return self.layouts.get(tag)

    def installed_title(self, tag):
        return self.titles.get(tag, "")

    def needs_login(self, _tag):
        return self.login

    def install(self, layout):
        if self.fail:
            raise XkbError(self.fail)
        self.layouts[layout.tag], self.titles[layout.tag] = layout.text, layout.title
        return self.todo

    def remove(self, tag):
        if self.fail:
            raise XkbError(self.fail)
        del self.layouts[tag]


class _Core:
    def __init__(self, *slots):
        self.slots = [{"slot": i, "filled": True, "code": "laVA", "tag": tag, "override": False,
                       "keys": keys} for i, (tag, keys) in enumerate(slots)]
        self.slots.append({"slot": len(slots), "filled": False})

    def user_languages_get(self, with_keys=False, keys_of=None):
        return True, {"available": bool(self.slots), "slots": self.slots,
                      "typing": {"supported": True, "unicode_ready": True}}

    def keymap_buffer(self):
        return False, "not needed here"

    def settings_get(self, _key):
        return ""


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class UserLayoutDialogTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.installer, self.skipped, self.waiting = _Installer(), [], None
        self.installer.generate = self.generate
        for target, new, value in ((ulc, "installer", lambda: self.installer),
                                   (uld, "offered", lambda: True)):
            patch = mock.patch.object(target, new, value)
            patch.start()
            self.addCleanup(patch.stop)

    def generate(self, tag, keys, override=False, title=""):
        return Layout(layout_name(tag), tag, "us", repr((sorted(keys.items()), title)),
                      skipped=list(self.skipped), title=title)

    def run_async(self, fn, done):
        if self.waiting is None:
            done(*fn())
        else:
            self.waiting.append(lambda: done(*fn()))

    def open(self, *slots, core=None):
        self.switches = 0

        def switched():
            self.switches += 1
        dialog = uld.UserLanguagesTab(core or _Core(*slots), self.run_async,
                                         on_layout_changed=switched)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        dialog.load()
        if dialog.layouts:
            dialog.layout_button.click()
        return dialog, dialog.layouts

    @staticmethod
    def pick(tab, slot):
        tab.language_box.activated.emit(tab.language_box.findData(slot))

    def test_install_update_and_remove(self):
        dialog, card = self.open(("la-VA", LA))
        self.assertIn("Not installed", card.text.text())
        self.assertFalse(card.remove_button.isVisible())
        self.assertEqual((card.install_button.text(), dialog.layout_button.text()),
                         ("Install", "Install on this computer…"))
        self.assertIn("because this computer has no layout", dialog.status.text())
        self.installer.login = True
        card.install_button.click()
        self.assertEqual(list(self.installer.layouts), ["la-VA"])
        self.assertEqual(card.text.text(), "Installed.\nLog out and in once to use the layout.")
        self.assertEqual((card.install_button.text(), dialog.layout_button.text()),
                         ("Install again", "Layout on this computer…"))
        self.assertEqual(dialog.status.detail.text(), "The language uses the layout installed on "
                         "this computer. Log out and in once to use the layout.")
        self.assertEqual(dialog.status.kind, "warning")

        dialog.core.slots[0]["keys"] = EO
        dialog.load()
        self.assertIn("has changed since the installation", card.text.text())
        self.assertEqual((card.install_button.text(), dialog.layout_button.text()),
                         ("Update the layout", "Update the layout…"))
        self.assertIn("Update the layout.", dialog.status.text())
        card.install_button.click()
        self.assertTrue(card.text.text().startswith("Installed."))

        card.remove_button.click()
        self.assertEqual(self.installer.layouts, {})
        self.assertIn("Not installed", card.text.text())
        self.assertEqual(self.switches, 3)

    def test_the_name_box(self):
        dialog, card = self.open(("la-VA", LA), ("eo-XX", LA))

        def name(text):
            card.name.setText(text)
            card.name.textEdited.emit(text)
        self.assertEqual((card.name.text(), card.name.placeholderText()), ("", "PolyKybd la-VA"))
        card.install_button.click()
        self.assertEqual(self.installer.titles, {"la-VA": ""})
        name("My Latin")
        self.assertIn("The name has changed", card.text.text())
        self.assertEqual(card.install_button.text(), "Update the layout")
        card.install_button.click()
        self.assertEqual(self.installer.titles, {"la-VA": "My Latin"})
        self.assertEqual((card.text.text(), card.install_button.text()), ("Installed.", "Install again"))
        self.pick(dialog, 1)
        self.assertEqual((card.name.text(), card.name.placeholderText()), ("", "PolyKybd eo-XX"))
        self.pick(dialog, 0)
        self.assertEqual(card.name.text(), "My Latin")
        name("")
        card.install_button.click()
        self.assertEqual(self.installer.titles["la-VA"], "")

    def test_the_name_is_read_again_after_a_failed_read(self):
        self.installer.layouts["la-VA"], self.installer.titles["la-VA"] = "x", "My Latin"
        with mock.patch.object(ulc, "read_state", side_effect=OSError("busy")):
            dialog, card = self.open(("la-VA", LA))
            self.assertEqual(card.name.text(), "")
            card.name.setText("Latin 2")
            card.name.textEdited.emit("Latin 2")
        dialog.load()
        self.assertEqual(card.name.text(), "Latin 2")       # typed after the failed read
        with mock.patch.object(ulc, "read_state", side_effect=OSError("busy")):
            dialog, card = self.open(("la-VA", LA))
        dialog.load()
        self.assertEqual(card.name.text(), "My Latin")

    def test_no_name_box_where_a_layout_cannot_be_named(self):
        self.installer.NAMES = False
        self.installer.generate = lambda tag, keys, override: self.generate(tag, keys, override)
        _, card = self.open(("la-VA", LA))
        self.assertFalse(card.names.isVisible())
        card.install_button.click()
        self.assertEqual(card.text.text(), "Installed.")

    def test_only_a_saved_language_with_outputs_can_be_installed(self):
        dialog, card = self.open(("eo-XX", SHOWN), ("la-VA", LA))
        self.assertFalse(card.install_button.isEnabled())
        self.assertIn("No key types anything", card.text.text())
        self.pick(dialog, 1)
        self.assertTrue(card.install_button.isEnabled())
        dialog.draft.set_legend("KC_A", "normal", "ā")
        dialog._say()
        self.assertFalse(card.install_button.isEnabled())
        self.assertIn("Save your changes", card.text.text())

    def test_unsaved_changes_are_saved_first(self):
        dialog, window = self.open(("la-VA", LA))
        window.reject()
        dialog.draft.set_legend("KC_A", "normal", "ā")
        dialog._say()

        def define(slot, tag, keys, override=False, expected=None):
            dialog.core.slots[slot]["keys"] = keys
            return True, {}
        dialog.core.user_language_define = define
        with mock.patch.object(uld.message_box, "question", return_value=QMessageBox.No) as asked:
            dialog.layout_button.click()
            self.assertFalse(window.isVisible())
            asked.return_value = QMessageBox.Yes
            dialog.layout_button.click()
        self.assertTrue(window.isVisible())
        self.assertIn("KC_A", dialog.core.slots[0]["keys"])
        window.install_button.click()
        self.assertIn("KC_A", self.installer.layouts["la-VA"])
        window.reject()
        dialog.draft.set_legend("KC_S", "normal", "ŝ")
        dialog.core.user_languages_get = lambda **_: (False, "unplugged")
        with mock.patch.object(uld.message_box, "question", return_value=QMessageBox.Yes):
            dialog.layout_button.click()
        self.assertIn("unplugged", dialog.status.text())
        self.assertFalse(window.isVisible())

    def test_a_language_that_was_replaced_after_the_save_is_not_offered(self):
        dialog, window = self.open(("la-VA", LA))
        window.reject()
        dialog.draft.set_legend("KC_A", "normal", "ā")
        dialog._say()

        def define(slot, tag, keys, override=False, expected=None):
            dialog.core.slots[slot]["tag"] = "de-DE"          # by another program
            return True, {}
        dialog.core.user_language_define = define
        with mock.patch.object(uld.message_box, "question", return_value=QMessageBox.Yes):
            dialog.layout_button.click()
        self.assertFalse(window.isVisible())
        self.assertEqual(dialog.status.kind, "warning")
        self.assertIn("la-VA", dialog.status.title.text())

    def test_a_failed_change_says_why(self):
        _, card = self.open(("la-VA", LA))
        self.installer.fail = "KDE uses at most 4 layouts"
        card.install_button.click()
        self.assertIn("Could not install the keyboard layout: KDE uses at most 4", card.text.text())
        self.assertIn("Not installed", card.text.text())
        self.assertTrue(card.install_button.isEnabled())
        self.installer.fail, self.installer.todo = None, "add the layout by hand"
        card.install_button.click()
        self.assertIn("One step is left: add the layout by hand", card.text.text())

    def test_a_language_without_a_layout_can_still_be_removed(self):
        self.installer.layouts["la-VA"] = "old"
        with mock.patch.object(self.installer, "generate", side_effect=XkbError("no libxkbcommon")):
            _, card = self.open(("la-VA", LA))
        self.assertIn("There is no layout for this language: no libxkbcommon", card.text.text())
        self.assertFalse(card.install_button.isEnabled())
        self.assertTrue(card.remove_button.isEnabled())

    def test_names_what_linux_cannot_type(self):
        self.skipped = [("KC_Q", "normal", SEVERAL_CHARACTERS), ("KC_W", "altgr", SEVERAL_CHARACTERS)]
        _, card = self.open(("la-VA", LA))
        self.assertIn("not several: Q (Normal), W (AltGr)", card.text.text())
        for reason in ulc.REASONS:
            self.assertIn("Q (Shift)", ulc.skipped_text([("KC_Q", "shift", reason)]))

    def test_layouts_of_other_languages_can_be_removed(self):
        """A slot was emptied or got another tag; also without a keyboard."""
        self.installer.layouts.update({"la-VA": "x", "eo-XX": "y", "haw-US": "z"})
        _, card = self.open(("la-VA", LA), ("eo-XX", EO))
        self.assertEqual([card.other_box.itemText(i) for i in range(card.other_box.count())],
                         ["haw-US"])
        card.other_button.click()
        self.assertEqual(sorted(self.installer.layouts), ["eo-XX", "la-VA"])
        self.assertFalse(card.others.isVisible())

        core = _Core()
        core.slots = []
        _, card = self.open(core=core)
        self.assertEqual(card.other_box.count(), 2)
        self.assertTrue(card.other_button.isEnabled())
        self.assertFalse(card.install_button.isEnabled())

    def test_an_x11_session_is_refused(self):
        self.installer.refused = "x11"
        _, card = self.open(("la-VA", LA))
        self.assertFalse(card.install_button.isEnabled())
        self.assertIn("X11", card.text.text())

    def test_another_refusal_says_why(self):
        self.installer.refused = "the 32-bit version of PolyHost cannot do it"
        _, card = self.open(("la-VA", LA))
        self.assertEqual(card.text.text(), self.installer.refused)

    def test_remove_after_the_setting_was_turned_off(self):
        self.installer.layouts["la-VA"] = "old"
        _, card = self.open(("la-VA", LA))
        with mock.patch.object(ulc, "installer", lambda: None):
            card._remove("la-VA")
        self.assertFalse(card.remove_button.isEnabled())
        self.assertEqual(self.installer.layouts, {"la-VA": "old"})

    def test_the_setting_turned_off_while_the_window_is_open(self):
        _, card = self.open(("la-VA", LA))
        self.assertTrue(card.install_button.isEnabled())
        with mock.patch.object(ulc, "installer", lambda: None):
            card.install_button.click()
            card.update_enabled(True, True)
            card.set_language("la-VA", LA, False, ())
        self.assertFalse(card.install_button.isEnabled())
        self.assertEqual(self.installer.layouts, {})

    def test_another_client_turned_the_setting_off(self):
        _dialog, card = self.open(("la-VA", LA))
        with mock.patch.object(layout_installer, "still_allowed", lambda: False):
            card.install_button.click()
        self.assertEqual(self.installer.layouts, {})
        self.assertIn(layout_installer.OFF, card.text.text())

    def test_the_window_is_locked_during_a_change(self):
        dialog, card = self.open(("la-VA", LA))
        self.waiting = []
        card.install_button.click()
        self.assertEqual((dialog.status.kind, dialog.status.text()),
                         ("busy", "Installing the keyboard layout…"))
        self.assertEqual(card.text.text(), "Installing the keyboard layout…")
        for button in (card.install_button, dialog.save_button, dialog.settings_button):
            self.assertFalse(button.isEnabled())
        while self.waiting:
            self.waiting.pop(0)()
        self.assertTrue(card.text.text().startswith("Installed."))
        self.assertTrue(dialog.settings_button.isEnabled())

    def test_no_second_click_before_the_new_state_is_read(self):
        self.installer.layouts["la-VA"] = "old"
        _, card = self.open(("la-VA", LA))
        self.waiting = []
        card.remove_button.click()
        self.waiting.pop(0)()                                    # removed, not read yet
        self.assertEqual(self.installer.layouts, {})
        self.assertFalse(card.remove_button.isEnabled())
        self.assertFalse(card.install_button.isEnabled())
        self.waiting.pop(0)()
        self.assertFalse(card.remove_button.isVisible())
        self.assertTrue(card.install_button.isEnabled())

    def test_an_unknown_desktop_is_asked_about_before_a_removal(self):
        self.installer.layouts["la-VA"] = "old"
        self.installer.known_desktop = False
        _, card = self.open(("la-VA", LA))
        for answer, left in ((QMessageBox.No, ["la-VA"]), (QMessageBox.Yes, [])):
            with mock.patch.object(ulc.message_box, "question", return_value=answer) as asked:
                card.remove_button.click()
            self.assertIn("polykybd_la_va", asked.call_args.args[2])
            self.assertEqual(list(self.installer.layouts), left)

    def test_the_step_left_is_translated(self):
        i18n.install("de")
        self.addCleanup(i18n.install, "en")
        _, card = self.open(("la-VA", LA))
        self.installer.todo = xkb_install._ADD_BY_HAND.format(name="polykybd_la_va")
        card.install_button.click()
        self.assertIn("Tastatureinstellungen", card.text.text())
        self.installer.fail = xkb_install._KDE_FULL.format(n=4)
        card.install_button.click()
        self.assertIn("höchstens", card.text.text())

    def test_a_late_answer_for_another_slot_is_dropped(self):
        dialog, card = self.open(("la-VA", LA), ("eo-XX", EO))
        self.waiting = []
        self.pick(dialog, 1)
        self.pick(dialog, 0)
        for answer in reversed(self.waiting):
            answer()
        self.assertEqual(card.state.tag, "la-VA")

    def test_other_systems_have_no_layout_part(self):
        with mock.patch.object(uld, "offered", return_value=False):
            _, card = self.open(("la-VA", LA))
        self.assertIsNone(card)
        for platform, there in (("linux", True), ("win32", False), ("darwin", True)):
            with mock.patch.object(sys, "platform", platform):
                self.assertEqual(layout_installer.installer() is not None, there)


if __name__ == "__main__":
    unittest.main()
