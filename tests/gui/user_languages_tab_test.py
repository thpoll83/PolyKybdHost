"""The Custom languages tab (gui/user_languages_tab.py)."""
import gc
import os
import tempfile
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Only a missing PyQt5 skips: a broken module must fail the run.
try:
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QFocusEvent, QImage
    from PyQt5.QtWidgets import QApplication, QMessageBox
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    from polyhost.gui import user_lang_settings as uls, user_languages_tab as uld
from polyhost.services import user_lang_outputs, user_lang_picture, user_languages


#: The default layer: Q is on it twice, W as a layer-tap key, the other language keys not.
LAYER = [0] * 80
LAYER[9], LAYER[10], LAYER[11], LAYER[12] = 0x14, 0x14, 0x411A, 0x29     # Q, Q, LT(1, W), Esc


class _Core:
    """Keeps slots the way PolyCore reports them."""

    def __init__(self, available=True):
        self.available, self.slots = available, {}
        self.calls, self.refuse, self.reads = [], None, []
        self.flags, self.own_picture, self.choose_direction = [], False, False
        self.settings, self.typing = {}, {"supported": True, "unicode_ready": True}

    def settings_get(self, key):
        return self.settings.get(key)

    def settings_set(self, key, value, source="core"):
        self.settings[key] = value
        return True, key

    def keymap_buffer(self):
        return True, [0] * 80 + LAYER

    def keymap_default_layer(self):
        return True, 1

    def user_languages_get(self, with_keys=False, keys_of=None):
        self.reads.append(keys_of)
        slots = [{"slot": i, "filled": True, "code": "laVA", **self.slots[i]}
                 if i in self.slots else {"slot": i, "filled": False} for i in range(16)]
        for st in slots:
            if not with_keys or keys_of is not None and st["slot"] not in keys_of:
                st.pop("keys", None)
        return True, {"available": self.available, "typing": self.typing, "flags": self.flags,
                      "own_picture": self.own_picture, "choose_direction": self.choose_direction,
                      "slots": slots if self.available else []}

    def user_language_define(self, slot, tag, keys, override=False, expected=None, flag=None,
                             direction=None):
        self.expected = expected
        self.calls.append(("define", slot, tag, override))
        if self.refuse:
            return False, self.refuse
        self.slots[slot] = {"tag": tag, "override": override,
                            "keys": user_lang_outputs.normalize(keys), "flag": flag,
                            "direction": direction}
        return True, {"slot": slot, "missing": []}

    def user_language_clear(self, slot, expected=None):
        self.expected = expected
        self.calls.append(("clear", slot))
        self.slots.pop(slot, None)
        return True, {"slot": slot}


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class UserLanguagesTabTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        patch = mock.patch.object(uld.message_box, "question", return_value=QMessageBox.Yes)
        self.question = patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(uld.message_box, "warning")
        self.warning = patch.start()
        self.addCleanup(patch.stop)
        # The layout window is tested in user_layout_dialog_test.py; no real folder is read.
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        env = mock.patch.dict(os.environ, XDG_CONFIG_HOME=config.name)
        env.start()
        self.addCleanup(env.stop)

    def open(self, core):
        self.changes = 0
        def changed():
            self.changes += 1
        dialog = uld.UserLanguagesTab(core, lambda fn, done: done(*fn()), on_changed=changed)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        dialog.load()
        return dialog

    @staticmethod
    def choose(box, data):
        box.setCurrentIndex(box.findData(data))
        box.activated.emit(box.currentIndex())

    def settings(self, dialog, tag=None, result=None):
        """Open the settings of the language, give it this tag and leave them."""
        dialog.settings_button.click()
        if tag is not None:
            self.type_in(dialog.settings.tag, tag)
        dialog.settings.accept() if result is None else dialog.settings.done(result)

    def pick(self, dialog, slot):
        index = dialog.language_box.findData(slot)
        dialog.language_box.setCurrentIndex(index)
        dialog.language_box.activated.emit(index)

    @staticmethod
    def languages(dialog):
        return [dialog.language_box.itemText(i) for i in range(dialog.language_box.count())]

    @staticmethod
    def type_in(edit, text):
        edit.setText(text)          # QTest.keyClicks() aborts on a character like ŧ
        edit.textEdited.emit(text)

    def test_every_language_key_is_on_the_board_once(self):
        names = [uld.canonical_name(k) for row in uld.BOARD for k in row]
        from polyhost.services import lang_legends
        self.assertEqual(len(names), len(lang_legends.LANGUAGE_KEYCODES))
        self.assertEqual(len(set(names)), len(names))

    def test_the_flag_box(self):
        core = _Core()
        core.slots[0] = {"tag": "la-VA", "override": False, "keys": {"KC_Q": {"normal": "q"}}}
        dialog = self.open(core)
        dialog.settings_button.click()
        self.assertFalse(dialog.settings.flag.isVisible())             # older firmware
        dialog.settings.reject()
        core.flags = [{"lang": "frFR", "country": "FR"}, {"lang": "deDE", "country": "DE"},
                      {"lang": "caES", "name": "Senyera"}]
        dialog.load()
        automatic = dialog.language_box.itemIcon(0).pixmap(24, 18).toImage()
        dialog.settings_button.click()
        flag = dialog.settings.flag
        self.assertTrue(flag.isVisible())
        self.assertEqual([flag.itemText(i) for i in range(flag.count())],
                         ["Automatic", "France (FR)", "Germany (DE)", "Senyera"])
        self.assertFalse(any(flag.itemIcon(i).isNull() for i in (1, 2, 3)))
        self.assertIsNone(flag.currentData())
        self.choose(flag, "deDE")
        dialog.settings.reject()
        self.assertFalse(dialog.changed())
        dialog.settings_button.click()
        self.choose(dialog.settings.flag, "deDE")
        dialog.settings.accept()
        self.assertTrue(dialog.changed())
        self.assertNotEqual(dialog.language_box.itemIcon(0).pixmap(24, 18).toImage(), automatic)
        self.question.return_value = QMessageBox.No
        self.assertFalse(dialog.may_discard())
        self.assertIn("Flag: Germany (DE)", self.question.call_args[0][2])
        dialog.save_button.click()
        self.assertEqual(core.slots[0]["flag"], "deDE")
        self.assertNotIn("flag", core.expected)
        dialog.settings_button.click()
        self.assertEqual(dialog.settings.flag.currentData(), "deDE")
        self.choose(dialog.settings.flag, None)
        dialog.settings.accept()
        dialog.save_button.click()
        self.assertEqual(core.expected["flag"], "deDE")
        self.assertIsNone(core.slots[0]["flag"])
        core.slots[0]["flag"] = "deAT"                        # polyctl takes any language
        dialog.load()
        dialog.settings_button.click()
        self.assertEqual(dialog.settings.flag.currentText(), "deAT")

    def test_the_writing_direction(self):
        core = _Core()
        core.slots[0] = {"tag": "ha-NG", "override": False, "keys": {
            "KC_Q": {"normal": "q"}, "KC_LEFT_BRACKET": {"normal": "["}}}
        dialog = self.open(core)
        dialog.settings_button.click()
        self.assertFalse(dialog.settings.direction.isVisible())        # older firmware
        dialog.settings.reject()
        core.choose_direction = True
        dialog.load()
        def bracket():
            return dialog.board.picture("KC_LEFT_BRACKET").toImage()
        plain = bracket()
        dialog.settings_button.click()
        box = dialog.settings.direction
        self.assertTrue(box.isVisible())
        self.assertEqual([box.itemText(i) for i in range(box.count())],
                         ["Automatic", "Left to right", "Right to left"])
        self.assertIsNone(box.currentData())
        self.choose(box, "rtl")
        dialog.settings.accept()
        self.assertTrue(dialog.changed())
        self.assertNotEqual(bracket(), plain)                          # drawn mirrored at once
        self.question.return_value = QMessageBox.No
        self.assertFalse(dialog.may_discard())
        self.assertIn("Writing direction: Right to left", self.question.call_args[0][2])
        dialog.save_button.click()
        self.assertEqual(core.slots[0]["direction"], "rtl")
        self.assertNotIn("direction", core.expected)
        self.assertFalse(dialog.changed())
        dialog.settings_button.click()
        self.assertEqual(dialog.settings.direction.currentData(), "rtl")
        self.choose(dialog.settings.direction, None)
        dialog.settings.accept()
        dialog.save_button.click()
        self.assertEqual(core.expected["direction"], "rtl")
        self.assertIsNone(core.slots[0]["direction"])
        self.assertEqual(bracket(), plain)

    def test_a_picture_as_the_flag(self):
        core = _Core()
        core.slots[0] = {"tag": "la-VA", "override": False, "keys": {"KC_Q": {"normal": "q"}}}
        core.flags = [{"lang": "deDE", "country": "DE"}]
        dialog = self.open(core)
        dialog.settings_button.click()
        self.assertEqual(dialog.settings.flag.findData(uls.CHOOSE_PICTURE), -1)      # protocol 53
        dialog.settings.reject()
        core.own_picture = True
        dialog.load()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "flag.png")
        image = QImage(56, 40, QImage.Format_RGB32)
        image.fill(0xFFFFFFFF)
        image.save(path)
        picture = user_lang_picture.to_flag(b"\xff" * 280)
        dialog.settings_button.click()
        flag = dialog.settings.flag
        with mock.patch.object(uls.file_dialogs, "get_open_file_name", return_value=("", "")) as ask, \
                mock.patch.object(uls.message_box.MessageBox, "exec_",
                                  return_value=QMessageBox.No) as confirm:
            self.choose(flag, uls.CHOOSE_PICTURE)                    # cancelled
            self.assertEqual((flag.currentText(), dialog.settings.flag_value), ("Automatic", None))
            ask.return_value = (path, "")
            self.choose(flag, uls.CHOOSE_PICTURE)                    # seen, not wanted
            self.assertIsNone(dialog.settings.flag_value)
            confirm.return_value = QMessageBox.Yes
            self.choose(flag, uls.CHOOSE_PICTURE)
        self.assertEqual((flag.currentText(), dialog.settings.flag_value), ("Own picture", picture))
        dialog.settings.accept()
        self.assertFalse(dialog.language_box.itemIcon(0).isNull())
        dialog.save_button.click()
        self.assertEqual(core.slots[0]["flag"], picture)
        self.assertFalse(dialog.changed())
        dialog.settings_button.click()
        self.assertEqual(dialog.settings.flag.currentData(), picture)

    def test_define_a_language(self):
        core = _Core()
        dialog = self.open(core)
        self.assertEqual(self.languages(dialog), ["New custom language…"])
        self.assertIn("Click a key", dialog.status.text())
        self.assertFalse(dialog.save_button.isEnabled())
        self.settings(dialog, "la-VA")
        self.assertEqual(self.languages(dialog), ["Latin, Vatican City (la-VA)"])
        card = dialog.card
        self.type_in(card.rows["normal"].legend, "ŧ")
        self.assertEqual(card.rows["shift"].legend.text(), "Ŧ")
        card.select("altgr")
        self.assertEqual(card.heading.text(), "AltGr + Q types")
        card.output.kind.button["remap"].click()
        self.choose(card.output.key, "KC_1")
        card.output.shift.click()
        self.assertEqual([row.types.text() for row in card.rows.values()],
                         ["ŧ", "Ŧ", "same as Shift", "Shift + 1", "computer's layout"])
        card.select("shift_altgr")
        self.assertEqual(card.heading.text(), "Shift + AltGr + Q types")
        self.type_in(card.rows["shift_altgr"].legend, "§")
        self.assertEqual((dialog.status.kind, dialog.status.title.text()),
                         ("warning", "Not saved yet"))
        self.assertTrue(dialog.save_button.isEnabled())
        dialog.save_button.click()
        self.assertEqual(core.calls, [("define", 0, "la-VA", False)])
        self.assertEqual(core.slots[0]["keys"], {"KC_Q": {
            "normal": "ŧ", "shift": "Ŧ", "shift_altgr": "§", "output": {
                "normal": "legend", "shift": "legend", "shift_altgr": "legend",
                "altgr": {"remap": "KC_1", "mods": ["shift"]}}}})
        self.assertEqual((dialog.status.kind, dialog.status.title.text()),
                         ("ok", "Saved on the keyboard"))
        self.assertEqual(self.languages(dialog),
                         ["Latin, Vatican City (la-VA)", "New custom language…"])
        self.assertFalse(dialog.changed())
        self.assertFalse(dialog.save_button.isEnabled())

    def test_a_second_language(self):
        core = _Core()
        core.user_language_define(1, "la-VA", {"KC_Q": "q"})
        dialog = self.open(core)
        self.assertEqual((dialog.slot, dialog.saved.tag), (1, "la-VA"))   # not the empty first
        self.pick(dialog, 0)
        self.assertEqual(dialog.settings.tag.text(), "")       # asks which language it is
        dialog.settings.reject()
        self.assertEqual((dialog.slot, dialog.language_box.currentData()), (1, 1))
        self.pick(dialog, 0)
        self.type_in(dialog.settings.tag, "haw-US")
        dialog.settings.accept()
        self.assertEqual(dialog.language_box.currentText(), "Hawaiian, United States (haw-US)")
        self.type_in(dialog.card.rows["normal"].legend, "w")
        self.pick(dialog, 0)                                   # the same entry again
        dialog.settings.reject()
        self.assertEqual(dialog.draft.legend("KC_Q", "normal"), "w")
        self.question.assert_not_called()
        dialog.save_button.click()
        self.assertEqual([core.slots[i]["tag"] for i in (0, 1)], ["haw-US", "la-VA"])
        for i in range(2, 16):
            core.user_language_define(i, "eo-XX", {"KC_Q": "q"})
        dialog.load()
        self.assertEqual(len(self.languages(dialog)), 16)      # no room for a new one

    def test_a_stored_language_opens_unchanged(self):
        core = _Core()
        core.user_language_define(2, "haw-US", {
            "KC_Q": {"normal": "q", "shift": ""},
            "KC_ENTER": {"normal": "x"},
            "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}},
            "KC_1": {"normal": "ả", "output": {"normal": {"dead": "\u0309"}, "caps": {"unicode": "ks"}}}})
        dialog = self.open(core)
        self.assertEqual(dialog.draft.tag, "haw-US")
        self.assertFalse(dialog.changed())
        self.assertEqual(user_lang_outputs.normalize(dialog.draft.description()),
                         core.slots[2]["keys"])
        for key in dialog.board.names.values():       # looking at a key changes nothing
            dialog._pick_key(key)
        self.assertFalse(dialog.changed())
        dialog._pick_key(uld.canonical_name("KC_QUOTE"))
        card = dialog.card
        self.assertEqual((card.rows["normal"].legend.text(), card.output.kind.value(),
                          card.output.mark.currentData()), ("", "dead", "\u0301"))
        dialog._pick_key("KC_1")
        self.assertEqual(card.output.mark.currentData(), "\u0309")
        card.select("caps")
        self.assertEqual(card.output.text.text(), "ks")

    def test_a_key_that_cannot_be_stored_is_not_written(self):
        core = _Core()
        dialog = self.open(core)
        self.settings(dialog, "la-VA")
        dialog.save_button.click()
        self.assertIn("at least one key", self.warning.call_args.args[2])
        self.assertFalse(dialog.card.output.kind.button["legend"].isEnabled())   # shows nothing
        dialog.card.output.kind.button["unicode"].click()
        self.assertIn("Type the characters", dialog.card.sentence.text())
        dialog._pick_key("KC_A")
        dialog.save_button.click()
        self.assertIn("KC_Q normal: unicode takes", self.warning.call_args.args[2])
        self.assertIn("unicode takes", dialog.status.title.text())
        self.assertEqual(dialog.status.kind, "error")
        self.assertEqual((dialog.key, core.calls), ("KC_Q", []))
        self.type_in(dialog.card.output.text, "ks")
        self.assertEqual(dialog.card.rows["normal"].types.text(), "ks")
        dialog.save_button.click()
        self.assertEqual(len(core.calls), 1)

    def test_a_refused_write_keeps_the_edits(self):
        core = _Core()
        core.refuse = "safe mode"
        dialog = self.open(core)
        self.settings(dialog, "la-VA")
        self.type_in(dialog.card.rows["normal"].legend, "a")
        dialog.save_button.click()
        self.assertIn("safe mode", dialog.status.title.text())
        self.assertEqual((dialog.status.kind, dialog.status.detail.text()),
                         ("error", "Not saved yet. The keyboard uses your changes after you save "
                                   "them."))
        self.assertTrue(dialog.changed())
        self.assertTrue(dialog.save_button.isEnabled())

    def test_a_write_names_the_language_the_window_showed(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        shown = {k: core.slots[0][k] for k in ("tag", "override", "keys")}
        dialog = self.open(core)
        self.type_in(dialog.card.rows["normal"].legend, "ŧ")
        dialog.save_button.click()
        self.assertEqual(core.expected, shown)
        self.pick(dialog, 1)
        dialog.settings.reject()
        dialog._open_slot(1)
        self.settings(dialog, "haw-US")
        self.type_in(dialog.card.rows["normal"].legend, "a")
        dialog.save_button.click()
        self.assertEqual((core.calls[-1][1], core.expected), (1, None))

    def test_opening_the_window_again_reads_the_keyboard_but_keeps_edits(self):
        core = _Core(available=False)
        dialog = self.open(core)
        core.available = True
        dialog.refresh()
        self.assertTrue(dialog.card.isEnabled())
        self.settings(dialog, "la-VA")
        dialog.refresh()
        self.assertEqual(dialog.draft.tag, "la-VA")

    def test_changing_only_the_output_keeps_an_empty_shift_legend(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": {"normal": "q", "shift": ""}})
        dialog = self.open(core)
        dialog.card.output.kind.button["legend"].click()
        self.assertEqual(dialog.draft.output("KC_Q", "normal"), "legend")
        self.assertEqual(dialog.draft.legend("KC_Q", "shift"), "")

    def test_only_the_selected_language_is_read_with_its_keys(self):
        """One takes about 3 s: with three, the window ran into the 10 s of an RPC."""
        core = _Core()
        for i, tag in enumerate(("la-VA", "haw-US", "sa-IN")):
            core.user_language_define(i, tag, {"KC_Q": f"{i}"})
        dialog = self.open(core)
        self.assertEqual(core.reads, [[0]])
        self.pick(dialog, 1)
        self.assertEqual(core.reads, [[0], [1]])
        self.assertEqual((dialog.draft.tag, dialog.draft.legend("KC_Q", "normal")),
                         ("haw-US", "1"))
        self.pick(dialog, 3)                                 # a new one: nothing to read
        self.assertEqual(len(core.reads), 2)

    def test_what_a_level_types_is_one_click(self):
        dialog = self.open(_Core())
        card = dialog.card
        self.type_in(card.rows["shift"].legend, "x")
        card.select("shift")
        for kind, button in card.output.kind.button.items():
            button.click()
            self.assertEqual([k for k, b in card.output.kind.button.items() if b.isChecked()],
                             [kind])
            page = card.output.pages.get(kind)
            self.assertEqual(card.output.detail.isVisible(), page is not None)
            if page:
                self.assertIs(card.output.detail.currentWidget(), page)
            self.assertEqual(uld.output_kind(dialog.draft.output("KC_Q", "shift")), kind)

    def test_the_cursor_and_the_level_go_together(self):
        dialog = self.open(_Core())
        dialog.activateWindow()
        card = dialog.card
        dialog.board.tile["KC_1"].click()
        self.assertIs(dialog.focusWidget(), card.rows["normal"].legend)
        card.rows["altgr"].button.click()
        self.assertIs(dialog.focusWidget(), card.rows["altgr"].legend)
        self.assertEqual(card.level, "altgr")
        self.app.sendEvent(card.rows["shift"].legend, QFocusEvent(QEvent.FocusIn))
        self.assertEqual((card.level, card.heading.text()), ("shift", "Shift + 1 types"))
        dialog.board.tile["KC_COMMA"].click()                  # the next key, the same level
        self.assertEqual((card.level, card.title.text()), ("shift", "Key Comma"))



    def test_a_language_is_picked_by_name(self):
        dialog = self.open(_Core())
        dialog.settings_button.click()
        settings = dialog.settings
        ok = settings.box.button(settings.box.Ok)
        self.assertNotEqual(settings.tag.placeholderText(), "la-VA")   # looked like the tag
        self.assertIn("Type a language", settings.meaning.text())
        self.assertFalse(ok.isEnabled())
        self.type_in(settings.tag, "latin")
        self.assertFalse(ok.isEnabled())
        completer = settings.tag.completer()
        index = completer.completionModel().index(0, 0)
        self.assertEqual((index.data(), completer.pathFromIndex(index)),
                         ("Latin, Vatican City: la-VA", "la-VA"))
        settings.tag.setText("la-VA")                   # as QLineEdit does for a chosen entry
        completer.activated[str].emit("la-VA")
        self.assertEqual(settings.meaning.text(), "la-VA is Latin, Vatican City.")
        ok.click()
        self.question.assert_not_called()
        self.assertEqual(dialog.draft.tag, "la-VA")

    def test_a_language_of_your_own(self):
        core = _Core()
        core.slots[1] = {"tag": "qaa-ZZ", "override": False, "keys": {"KC_Q": {"normal": "q"}}}
        dialog = self.open(core)
        self.pick(dialog, 0)
        settings = dialog.settings
        self.type_in(settings.tag, "test")
        completer = settings.tag.completer()
        rows = completer.completionModel()
        self.assertEqual([rows.index(i, 0).data() for i in range(rows.rowCount())],
                         ["A language of your own: qab-ZZ"])
        self.type_in(settings.tag, "qab-Z")            # typing on keeps offering one
        self.assertIn("qab-ZZ", rows.index(rows.rowCount() - 1, 0).data())
        settings.tag.setText("qab-ZZ")
        completer.activated[str].emit("qab-ZZ")
        self.assertIn("a language of your own", settings.meaning.text())
        settings.accept()
        self.question.assert_not_called()
        self.assertEqual(self.languages(dialog), ["A language of your own: qaa-ZZ",
                                                  "A language of your own: qab-ZZ"])
        self.assertTrue(dialog.language_box.itemIcon(0).isNull())      # ZZ is no country

    def test_a_tag_that_nobody_expects_is_asked_about(self):
        """"te-ST" for a test made a Telugu language (hardware test)."""
        dialog = self.open(_Core())
        dialog.settings_button.click()
        settings = dialog.settings
        self.type_in(settings.tag, "te-ST")
        self.assertIn("te-ST is Telugu, São Tomé & Príncipe.", settings.meaning.text())
        self.assertIn("not common there", settings.meaning.text())
        self.question.return_value = QMessageBox.No
        settings.accept()
        self.assertIn("Telugu", self.question.call_args.args[2])
        self.assertTrue(settings.isVisible())
        self.assertEqual(dialog.draft.tag, "")
        self.question.return_value = QMessageBox.Yes
        settings.accept()
        self.assertEqual(dialog.draft.tag, "te-ST")
        dialog.settings_button.click()
        settings = dialog.settings
        self.type_in(settings.tag, "xx-ST")
        self.assertIn("no language with the code xx", settings.meaning.text())
        self.type_in(settings.tag, "la-XX")
        self.assertIn("no country with the code XX", settings.meaning.text())

    def test_a_confirmed_tag_is_not_asked_about_again(self):
        core = _Core()
        dialog = self.open(core)
        self.type_in(dialog.card.rows["normal"].legend, "q")
        self.settings(dialog, "te-ST")
        self.question.assert_called_once()
        dialog.save_button.click()
        self.settings(dialog)
        self.question.assert_called_once()
        self.assertEqual(core.calls, [("define", 0, "te-ST", False)])

    def test_the_tag_of_a_file_is_asked_about(self):
        core = _Core()
        dialog = self.open(core)
        path = os.path.join(os.environ["XDG_CONFIG_HOME"], "te.xml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("""<keyboard3 locale="te-ST"><info name="Test"/><layers formId="iso">
                       <layer modifiers="none"><row keys="1"/></layer></layers></keyboard3>""")
        self._import(dialog, path)
        self.question.return_value = QMessageBox.No
        dialog.save_button.click()
        self.assertIn("Telugu", self.question.call_args.args[2])
        self.assertEqual(core.calls, [])
        self.question.return_value = QMessageBox.Yes
        dialog.settings.accept()                               # goes on with the save
        self.assertEqual(core.calls, [("define", 0, "te-ST", False)])

    def test_a_missing_tag_is_asked_for(self):
        core = _Core()
        dialog = self.open(core)
        self.type_in(dialog.card.rows["normal"].legend, "q")
        dialog.save_button.click()
        dialog.settings.reject()
        self.assertEqual(core.calls, [])
        dialog.save_button.click()
        self.type_in(dialog.settings.tag, "la-VA")
        dialog.settings.accept()                               # goes on with the save
        self.assertEqual(core.calls, [("define", 0, "la-VA", False)])



    def test_a_save_that_the_keyboard_refuses_is_a_message(self):
        core = _Core()
        core.refuse = "The keyboard did not answer"
        dialog = self.open(core)
        self.settings(dialog, "la-VA")
        self.type_in(dialog.card.rows["normal"].legend, "q")
        dialog.save_button.click()
        self.assertIn(core.refuse, self.warning.call_args.args[2])

    def test_the_large_picture_follows_the_override(self):
        core = _Core()
        core.slots[0] = {"tag": "ru-RU", "override": False,
                         "keys": {"KC_Q": {"normal": "q", "altgr": "x"}}}
        dialog = self.open(core)
        before = dialog.card.picture.pixmap().toImage()
        dialog.settings_button.click()
        dialog.settings.override.click()
        dialog.settings.accept()
        self.assertTrue(dialog.draft.override)
        self.assertNotEqual(dialog.board.picture("KC_Q").toImage(), before)
        self.assertEqual(dialog.card.picture.pixmap().toImage(),
                         dialog.board.picture("KC_Q").toImage())
        with mock.patch.object(dialog.board, "picture", return_value=None):
            dialog._show_picture()
        self.assertFalse(dialog.card.picture.isVisible())

    def test_the_question_names_what_is_not_saved(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q", "KC_A": "a"})
        dialog = self.open(core)
        self.type_in(dialog.card.rows["normal"].legend, "w")
        dialog.may_discard()
        text = self.question.call_args.args[2]
        self.assertIn("Keys: Q\n", text)
        self.assertNotIn("la-VA", text)

    def test_unsaved_edits_are_not_lost_without_a_question(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        dialog = self.open(core)
        self.type_in(dialog.card.rows["normal"].legend, "a")
        self.question.return_value = QMessageBox.No
        self.pick(dialog, 1)
        self.assertEqual((dialog.slot, dialog.language_box.currentData()), (0, 0))
        self.assertIsNone(dialog.settings)
        self.assertFalse(dialog.may_discard())
        self.assertEqual(self.question.call_count, 2)
        self.question.return_value = QMessageBox.Yes
        self.assertTrue(dialog.may_discard())
        self.assertEqual(self.question.call_count, 3)

    def test_empty_a_language(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        dialog = self.open(core)
        self.settings(dialog, result=uls.LanguageSettings.EMPTY)
        self.assertIn("Latin, Vatican City (la-VA)", self.question.call_args.args[2])
        self.assertEqual(core.calls[-1], ("clear", 0))
        self.assertEqual(core.expected["tag"], "la-VA")
        self.assertEqual(self.changes, 1)
        self.assertEqual(dialog.status.kind, "info")
        self.assertTrue(dialog.status.detail.text().startswith("Emptied. Click a key"))
        self.assertEqual(self.languages(dialog), ["New custom language…"])
        dialog.settings_button.click()
        self.assertFalse(dialog.settings.empty_button.isEnabled())

    def test_always_type_from_the_keyboard(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": {"normal": "q", "output": "legend"}})
        dialog = self.open(core)
        for on in (True, False):
            dialog.settings_button.click()
            dialog.settings.always.click()
            self.assertEqual(self.always(core), not on)
            dialog.settings.accept()
            self.assertEqual(self.always(core), on)
            self.assertEqual("always uses Unicode input" in dialog.status.text(), on)
        with mock.patch.object(core, "settings_set", return_value=(False, "read only")):
            dialog.settings_button.click()
            dialog.settings.always.click()
            dialog.settings.accept()
        self.assertEqual((dialog.status.kind, dialog.status.title.text()), ("error", "read only"))
        self.assertTrue(dialog.status.detail.text().startswith("Saved on the keyboard. The "))
        with mock.patch.object(core, "settings_get") as read:  # an RPC in client mode
            dialog._pick_key("KC_A")
            self.type_in(dialog.card.rows["normal"].legend, "a")
            self.type_in(dialog.card.rows["normal"].legend, "")
        read.assert_not_called()
        self.pick(dialog, 1)                                   # not on the keyboard yet
        self.assertFalse(dialog.settings.always.isVisible())

    def test_the_choice_belongs_to_the_tag_it_was_made_with(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": {"normal": "q", "output": "legend"}})
        dialog = self.open(core)
        dialog.settings_button.click()
        self.type_in(dialog.settings.tag, "de-DE")
        dialog.settings.always.click()
        dialog.settings.accept()
        self.assertEqual(core.settings, {})                    # not before the save
        dialog.settings_button.click()
        self.assertTrue(dialog.settings.always.isChecked())
        dialog.settings.accept()
        dialog.save_button.click()
        self.assertEqual(core.settings, {uld.language_typing.SETTING: "de-DE"})
        self.assertIn("always uses Unicode input", dialog.status.text())
        # A new tag keeps the choice, too.
        self.settings(dialog, "fr-FR")
        with mock.patch.object(core, "settings_set", return_value=(False, "read only")):
            dialog.save_button.click()
        self.assertEqual((dialog.status.kind, dialog.status.title.text()), ("error", "read only"))

    def test_the_unicode_input_of_the_computer_is_not_ready(self):
        core = _Core()
        core.typing = {"supported": True, "unicode_ready": False}
        core.user_language_define(0, "la-VA", {"KC_Q": {"normal": "q", "output": "legend"}})
        core.user_language_define(1, "de-DE", {"KC_Q": "q"})
        for always in ("", "la-VA"):
            core.settings[uld.language_typing.SETTING] = always
            dialog = self.open(core)
            self.assertEqual("always uses" in dialog.status.text(), bool(always))
            self.assertIn(uld.NO_UNICODE.get(uld.sys.platform, uld.NO_UNICODE["linux"]),
                          dialog.status.text())
            self.assertEqual(dialog.status.kind, "warning")
        self.pick(dialog, 1)                                   # types nothing
        self.assertEqual(dialog.status.kind, "ok")

    def test_a_choice_that_was_not_offered_stays(self):
        """The setting is one for all keyboards; this keyboard cannot type a language."""
        core = _Core()
        core.typing = {"supported": False}
        core.settings[uld.language_typing.SETTING] = "la-VA"
        core.user_language_define(0, "la-VA", {"KC_Q": {"normal": "q", "output": "legend"}})
        dialog = self.open(core)
        dialog.settings_button.click()
        self.assertFalse(dialog.settings.always.isVisible())
        dialog.settings.accept()
        self.assertTrue(self.always(core))

    @staticmethod
    def always(core):
        return "la-VA" in (core.settings.get(uld.language_typing.SETTING) or "")

    def test_type_what_the_keys_show(self):
        """A language from before a new legend typed itself."""
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q", "KC_E": {"normal": "\U0010004E"}})
        dialog = self.open(core)
        self.assertIn("decides what the keys type", dialog.status.text())
        self.assertTrue(dialog.type_button.isVisible())
        dialog.type_button.click()
        keys = dialog.draft.description()
        self.assertEqual(keys["KC_Q"]["output"], {"normal": "legend", "shift": "legend"})
        self.assertNotIn("output", keys["KC_E"])
        self.assertFalse(dialog.type_button.isVisible())
        dialog.save_button.click()
        self.assertFalse(dialog.type_button.isVisible())
        dialog.card.output.kind.button[""].click()             # a choice: not asked about
        self.assertFalse(dialog.type_button.isVisible())

    def _import(self, dialog, path, tag=None):
        with mock.patch.object(uld.file_dialogs, "get_open_file_name", return_value=(path, "")):
            self.settings(dialog, tag, uls.LanguageSettings.IMPORT)

    def test_import_a_cldr_keyboard(self):
        core = _Core()
        dialog = self.open(core)
        path = os.path.join(os.environ["XDG_CONFIG_HOME"], "mt.xml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("""<keyboard3 locale="mt"><info name="Malti"/><layers formId="iso">
                       <layer modifiers="none"><row keys="1"/><row keys="w"/></layer>
                       <layer modifiers="altR shift"><row keys="2"/></layer>
                       <layer modifiers="caps shift"><row keys="3"/></layer></layers></keyboard3>""")
        with mock.patch.object(uld.message_box, "information") as told:
            self._import(dialog, path)
        self.assertEqual(core.calls, [])                       # only the draft
        self.assertEqual(dialog.draft.legend("KC_Q", "normal"), "w")
        self.assertEqual(dialog.draft.output("KC_Q", "normal"), "legend")
        self.assertIn("Malti", dialog.status.text())
        self.assertIn("which country", told.call_args.args[2])  # "mt" names no country
        self.assertEqual(dialog.draft.legend("KC_GRAVE", "shift_altgr"), "2")
        self.assertIn("(Shift+Caps Lock, for example): 1", told.call_args.args[2])
        self.settings(dialog, "mt-MT")
        dialog.save_button.click()
        self.assertEqual(core.calls, [("define", 0, "mt-MT", False)])

        shown = dialog.draft.description()
        self._import(dialog, "")                               # cancelled
        with open(path, "w", encoding="utf-8") as f:
            f.write("<html/>")
        self._import(dialog, path)
        self.assertIn("CLDR", dialog.status.text())
        self.assertEqual(dialog.draft.description(), shown)

    def test_an_import_does_not_keep_the_tag_of_another_language(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        dialog = self.open(core)
        path = os.path.join(os.environ["XDG_CONFIG_HOME"], "other.xml")
        for locale, tag in (("la", "la-VA"), ("mt", "")):
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"""<keyboard3 locale="{locale}"><info name="&lt;b&gt;x"/>
                    <layers formId="iso"><layer modifiers="none"><row keys="1"/></layer>
                    </layers></keyboard3>""")
            with mock.patch.object(uld.message_box, "information") as told:
                self._import(dialog, path)
            self.assertEqual(dialog.draft.tag, tag)
            self.assertEqual(told.called, not tag)
        self.assertIn("<b>x", dialog.status.text())
        for label in (dialog.status.title, dialog.status.detail):
            self.assertEqual(label.textFormat(), Qt.PlainText)

    def test_an_import_asks_only_when_it_replaces_changed_keys(self):
        """A tag typed before the import brought up "Discard ...?" (hardware test)."""
        dialog = self.open(_Core())
        path = os.path.join(os.environ["XDG_CONFIG_HOME"], "asks.xml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("""<keyboard3 locale="pcm"><info name="Pijin"/><layers formId="iso">
                       <layer modifiers="none"><row keys="1"/></layer></layers>
                       <transforms type="simple"><transformGroup>""" + "".join(
                           f'<transform from="a{i}" to="x{i}"/>' for i in range(12)) +
                    "</transformGroup></transforms></keyboard3>")
        with mock.patch.object(uld.message_box, "information") as told:
            self._import(dialog, path, "pcm-NG")
        self.assertIn("\na0 → x0\n", told.call_args.args[2])
        self.assertTrue(told.call_args.args[2].endswith("a9 → x9\n… (+2)"))
        self.question.assert_not_called()
        self.assertEqual((dialog.draft.tag, dialog.draft.legend("KC_GRAVE", "normal")),
                         ("pcm-NG", "1"))
        self.type_in(dialog.card.rows["normal"].legend, "x")
        before = dialog.draft.description()
        self.question.return_value = QMessageBox.No
        with mock.patch.object(uld.message_box, "information"):
            self._import(dialog, path)
        self.assertIn("The file replaces", self.question.call_args.args[2])
        self.assertEqual(dialog.draft.description(), before)
        self.question.return_value = QMessageBox.Yes

    def test_no_keyboard_and_old_firmware(self):
        core = _Core(available=False)
        dialog = self.open(core)
        self.assertIn("protocol 48", dialog.status.text())
        core.user_languages_get = lambda **_: (False, "not connected")
        dialog.load()
        self.assertIn("not connected", dialog.status.text())
        for w in (dialog.card, dialog.save_button, dialog.settings_button, dialog.language_box):
            self.assertFalse(w.isEnabled())

    def test_the_board_is_not_mirrored_in_a_right_to_left_language(self):
        self.addCleanup(QApplication.setLayoutDirection, QApplication.layoutDirection())
        # Qt walks a list of all windows here. A window of an earlier test that Python
        # collects during that walk crashes it, so delete those first.
        gc.collect()
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        QApplication.setLayoutDirection(Qt.RightToLeft)
        dialog = self.open(_Core())
        self.app.processEvents()
        tile = dialog.board.tile
        self.assertLess(tile["KC_1"].x(), tile["KC_2"].x())
        self.assertEqual(dialog.board.view.layoutDirection(), Qt.LeftToRight)

    def test_the_board_shows_the_default_layer_of_the_keyboard(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_W": {"normal": "ŵ"}})
        dialog = self.open(core)
        board = dialog.board
        for mode in board.modes:
            board.set_mode(mode)
            self.assertEqual(sorted(i.matrix_index for i in board.items_of("KC_Q")), [9, 10])
            self.assertTrue(all(i.isSelected() for i in board.items_of("KC_Q")))
            w, = board.items_of("KC_W")                        # a layer-tap key
            self.assertEqual(w.nice_name, "ŵ")
            w.pressed.emit(w)
            self.assertEqual((dialog.key, dialog.card.rows["normal"].legend.text()), ("KC_W", "ŵ"))
            board.scene.clearSelection()                       # a click beside the keys
            self.assertTrue(w.isSelected())
            self.assertFalse(board.keys[12].isEnabled())       # Esc has no language legend
            dialog._pick_key("KC_Q")
        self.assertEqual(len(board.tile), len(board.names) - 2)
        board.tile["KC_1"].click()
        self.assertEqual(dialog.key, "KC_1")
        self.assertFalse(any(i.isSelected() for i in board.items_of("KC_Q")))

    def test_without_a_keymap_every_key_is_a_button(self):
        core = _Core()
        core.keymap_buffer = lambda: (False, "timeout")
        dialog = self.open(core)
        self.assertEqual(list(dialog.board.tile), list(dialog.board.names.values()))
        self.assertTrue(dialog.board.view.isHidden())
        self.assertTrue(dialog.board.missing.isHidden())

    def test_an_unknown_default_layer_is_not_guessed(self):
        for answer in ((False, "timeout"), (True, 7)):         # 7 is past the keymap
            core = _Core()
            core.keymap_default_layer = lambda: answer
            dialog = self.open(core)
            self.assertIsNone(dialog.board.layer)
            self.assertEqual(list(dialog.board.tile), list(dialog.board.names.values()))

    def test_a_refresh_without_a_keymap_leaves_no_dead_board(self):
        core = _Core()
        dialog = self.open(core)
        core.keymap_buffer = lambda: (False, "timeout")
        dialog.refresh()
        self.assertTrue(dialog.board.view.isHidden())
        dialog.board.tile["KC_W"].click()
        self.assertEqual(dialog.key, "KC_W")

    def test_the_keycap_shows_the_legends(self):
        preview = uld.KeycapPreview()
        def ink(name, **legends):
            image = preview.render_user_key(name, legends)
            self.assertIsNotNone(image)
            return {(x, y) for x in range(72) for y in range(40)
                    if image.pixel(x, y) & 0xFFFFFF == 0xCFE7F5}
        self.assertTrue(ink("KC_Q"))                       # the en-US legend
        self.assertNotEqual(ink("KC_Q"), ink("KC_Q", normal="ŧ"))
        plain = ink("KC_2", normal="2")
        self.assertGreater(len(ink("KC_2", normal="2", shift='"')), len(plain))
        self.assertGreater(len(ink("KC_2", normal="2", altgr="@")), len(plain))
        # The capital alone gives no Shift preview, as on the keyboard.
        self.assertEqual(ink("KC_Q", normal="ŧ", shift="Ŧ"), ink("KC_Q", normal="ŧ"))
        # Only one letter each counts as a pair: the keyboard shows SS on the ß key.
        self.assertNotEqual(ink("KC_MINUS", normal="ß", shift="SS"), ink("KC_MINUS", normal="ß"))
        # A letter's own Shift legend is shown, as on a number key.
        self.assertGreater(len(ink("KC_Q", normal="q", shift="!")), len(ink("KC_Q", normal="q")))
        self.assertTrue(ink("KC_LEFT_BRACKET"))
        german = preview.render_user_key("KC_Q", {"normal": "q", "altgr": "@"}, "de-DE")
        # A new language has no AltGr position of its own: it uses the German one.
        hint = ink("KC_2", normal="2", altgr="²") - plain
        self.assertGreater(min(x for x, _y in hint), max(x for x, _y in plain))
        # An override with the built-in's own legends is drawn as the built-in.
        preview.set_language("de-DE")
        self.assertEqual(german, preview.render(0x14, "KC_Q"))
        self.assertTrue(ink("KC_QUOTE", normal="\U0010004E"))
        self.assertIsNone(preview.render_user_key("KC_ENTER", {}))
        # A right-to-left language shows the bracket as it stands in its text.
        self.assertEqual(preview.render_user_key("KC_9", {"normal": "("}, rtl=True),
                         preview.render_user_key("KC_9", {"normal": ")"}))

    def test_the_brackets_follow_the_letters(self):
        dialog = self.open(_Core())
        dialog.draft.set_legend("KC_9", "normal", "(")
        dialog._show_draft()
        before = dialog.board.picture("KC_9").toImage()
        dialog._key_clicked("KC_Q")
        dialog._legend_edited("normal", "\u05e9")
        self.assertTrue(dialog._rtl)
        self.assertNotEqual(dialog.board.picture("KC_9").toImage(), before)


if __name__ == "__main__":
    unittest.main()
