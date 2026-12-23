"""The Custom languages tab (gui/user_languages_tab.py)."""
import os
import tempfile
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Only a missing PyQt5 skips: a broken module must fail the run.
try:
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QApplication, QMessageBox
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    from polyhost.gui import user_languages_tab as uld
from polyhost.services import user_lang_outputs, user_lang_picture, user_languages


#: The default layer: Q is on it twice, W as a layer-tap key, the other language keys not.
LAYER = [0] * 80
LAYER[9], LAYER[10], LAYER[11], LAYER[12] = 0x14, 0x14, 0x411A, 0x29     # Q, Q, LT(1, W), Esc


class _Core:
    """Keeps slots the way PolyCore reports them."""

    def __init__(self, available=True):
        self.available, self.slots = available, {}
        self.calls, self.refuse, self.reads = [], None, []
        self.flags, self.own_picture = [], False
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
                      "own_picture": self.own_picture,
                      "slots": slots if self.available else []}

    def user_language_define(self, slot, tag, keys, override=False, expected=None, flag=None):
        self.expected = expected
        self.calls.append(("define", slot, tag, override))
        if self.refuse:
            return False, self.refuse
        self.slots[slot] = {"tag": tag, "override": override,
                            "keys": user_lang_outputs.normalize(keys), "flag": flag}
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
        # The layout card is tested in user_layout_card_test.py; no real folder is read.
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
        self.assertFalse(dialog.flag.isVisible())             # older firmware
        core.flags = [{"lang": "frFR", "country": "FR"}, {"lang": "deDE", "country": "DE"},
                      {"lang": "caES", "name": "Senyera"}]
        dialog.load()
        self.assertTrue(dialog.flag.isVisible())
        self.assertEqual([dialog.flag.itemText(i) for i in range(dialog.flag.count())],
                         ["Automatic", "France (FR)", "Germany (DE)", "Senyera"])
        self.assertFalse(any(dialog.flag.itemIcon(i).isNull() for i in (1, 2, 3)))
        self.assertIsNone(dialog.flag.currentData())
        self.assertFalse(dialog.changed())
        self.choose(dialog.flag, "deDE")
        self.assertTrue(dialog.changed())
        self.question.return_value = QMessageBox.No
        self.assertFalse(dialog.may_discard())
        self.assertIn("Flag: Germany (DE)", self.question.call_args[0][2])
        dialog.save_button.click()
        self.assertEqual(core.slots[0]["flag"], "deDE")
        self.assertNotIn("flag", core.expected)
        self.assertEqual(dialog.flag.currentData(), "deDE")
        self.choose(dialog.flag, None)
        dialog.save_button.click()
        self.assertEqual(core.expected["flag"], "deDE")
        self.assertIsNone(core.slots[0]["flag"])
        core.slots[0]["flag"] = "deAT"                        # polyctl takes any language
        dialog.load()
        self.assertEqual(dialog.flag.currentText(), "deAT")

    def test_a_picture_as_the_flag(self):
        core = _Core()
        core.slots[0] = {"tag": "la-VA", "override": False, "keys": {"KC_Q": {"normal": "q"}}}
        core.slots[1] = {"tag": "haw-US", "override": False, "keys": {"KC_Q": {"normal": "w"}}}
        core.flags = [{"lang": "deDE", "country": "DE"}]
        dialog = self.open(core)
        self.assertEqual(dialog.flag.findData(uld.CHOOSE_PICTURE), -1)      # protocol 53
        core.own_picture = True
        dialog.load()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "flag.png")
        image = QImage(56, 40, QImage.Format_RGB32)
        image.fill(0xFFFFFFFF)
        image.save(path)
        flag = user_lang_picture.to_flag(b"\xff" * 280)
        with mock.patch.object(uld.file_dialogs, "get_open_file_name", return_value=("", "")) as ask, \
                mock.patch.object(uld.message_box.MessageBox, "exec_",
                                  return_value=QMessageBox.No) as confirm:
            self.choose(dialog.flag, uld.CHOOSE_PICTURE)                    # cancelled
            self.assertEqual((dialog.flag.currentText(), dialog.changed()), ("Automatic", False))
            ask.return_value = (path, "")
            self.choose(dialog.flag, uld.CHOOSE_PICTURE)                    # seen, not wanted
            self.assertFalse(dialog.changed())
            confirm.return_value = QMessageBox.Yes
            self.choose(dialog.flag, uld.CHOOSE_PICTURE)
        self.assertEqual((dialog.flag.currentText(), dialog.draft.flag), ("Own picture", flag))
        dialog.save_button.click()
        self.assertEqual(core.slots[0]["flag"], flag)
        self.assertEqual(dialog.flag.currentData(), flag)
        self.assertFalse(dialog.changed())
        dialog.slot_box.setCurrentIndex(1)                                  # another language
        dialog.slot_box.activated.emit(1)
        self.assertEqual(dialog.flag.findText("Own picture"), -1)

    def test_define_a_language_from_an_empty_slot(self):
        core = _Core()
        dialog = self.open(core)
        self.assertFalse(dialog.save_button.isEnabled())
        self.type_in(dialog.tag, "la-VA")
        row = dialog.rows["normal"]
        self.type_in(row.legend, "ŧ")
        self.assertEqual(dialog.rows["shift"].legend.text(), "Ŧ")
        row.kind.button["legend"].click()
        dialog.rows["altgr"].kind.button["remap"].click()
        self.choose(dialog.rows["altgr"].key, "KC_1")
        dialog.rows["altgr"].shift.click()
        self.assertTrue(dialog.save_button.isEnabled())
        dialog.save_button.click()
        self.assertEqual(core.calls, [("define", 0, "la-VA", False)])
        self.assertEqual(core.slots[0]["keys"], {"KC_Q": {
            "normal": "ŧ", "shift": "Ŧ",
            "output": {"normal": "legend", "altgr": {"remap": "KC_1", "mods": ["shift"]}}}})
        self.assertEqual(dialog.status.text(), "Saved.")
        self.assertEqual(dialog.slot_box.itemText(0), "1: la-VA")
        self.assertFalse(dialog.changed())
        self.assertFalse(dialog.save_button.isEnabled())

    def test_a_stored_language_opens_unchanged(self):
        core = _Core()
        core.user_language_define(2, "haw-US", {
            "KC_Q": {"normal": "q", "shift": ""},
            "KC_ENTER": {"normal": "x"},
            "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}},
            "KC_1": {"normal": "ả", "output": {"normal": {"dead": "\u0309"}, "caps": {"unicode": "ks"}}}})
        dialog = self.open(core)
        self.assertEqual(dialog.tag.text(), "")
        dialog.slot_box.setCurrentIndex(2)
        dialog._pick_slot(2)
        self.assertEqual(dialog.tag.text(), "haw-US")
        self.assertFalse(dialog.changed())
        self.assertEqual(user_lang_outputs.normalize(dialog.draft.description()),
                         core.slots[2]["keys"])
        for key in dialog.board.names.values():       # looking at a key changes nothing
            dialog._pick_key(key)
        self.assertFalse(dialog.changed())
        dialog._pick_key(uld.canonical_name("KC_QUOTE"))
        row = dialog.rows["normal"]
        self.assertEqual((row.legend.text(), row.kind.value(), row.mark.currentData()),
                         ("", "dead", "\u0301"))
        dialog._pick_key("KC_1")
        self.assertEqual(row.mark.currentData(), "\u0309")
        self.assertEqual(dialog.rows["caps"].text.text(), "ks")

    def test_a_key_that_cannot_be_stored_says_why_and_is_not_written(self):
        core = _Core()
        dialog = self.open(core)
        self.type_in(dialog.tag, "la-VA")
        dialog.rows["normal"].kind.button["legend"].click()
        self.assertIn("needs a legend", dialog.status.text())
        dialog.save_button.click()
        self.assertIn("needs a legend", dialog.status.text())
        dialog.rows["normal"].kind.button[""].click()
        dialog.save_button.click()
        self.assertIn("at least one key", dialog.status.text())
        self.type_in(dialog.rows["normal"].legend, "a")
        self.type_in(dialog.tag, "nonsense")
        dialog.save_button.click()
        self.assertIn("nonsense", dialog.status.text())
        self.assertEqual(core.calls, [])

    def test_a_refused_write_keeps_the_edits(self):
        core = _Core()
        core.refuse = "safe mode"
        dialog = self.open(core)
        self.type_in(dialog.tag, "la-VA")
        self.type_in(dialog.rows["normal"].legend, "a")
        dialog.save_button.click()
        self.assertIn("safe mode", dialog.status.text())
        self.assertTrue(dialog.changed())
        self.assertTrue(dialog.save_button.isEnabled())

    def test_a_write_names_the_language_the_window_showed(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        shown = {k: v for k, v in core.slots[0].items() if k != "flag"}
        dialog = self.open(core)
        self.type_in(dialog.rows["normal"].legend, "ŧ")
        dialog.save_button.click()
        self.assertEqual(core.expected, shown)
        dialog._open_slot(1)
        self.type_in(dialog.tag, "haw-US")
        self.type_in(dialog.rows["normal"].legend, "a")
        dialog.save_button.click()
        self.assertEqual((core.calls[-1][1], core.expected), (1, None))

    def test_opening_the_window_again_reads_the_keyboard_but_keeps_edits(self):
        core = _Core(available=False)
        dialog = self.open(core)
        core.available = True
        dialog.refresh()
        self.assertTrue(dialog.body.isEnabled())
        self.type_in(dialog.tag, "la-VA")
        dialog.refresh()
        self.assertEqual(dialog.tag.text(), "la-VA")

    def test_changing_only_the_output_keeps_an_empty_shift_legend(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": {"normal": "q", "shift": ""}})
        dialog = self.open(core)
        dialog.rows["normal"].kind.button["legend"].click()
        self.assertEqual(dialog.draft.legend("KC_Q", "shift"), "")

    def test_only_the_selected_language_is_read_with_its_keys(self):
        """One takes about 3 s: with three, the window ran into the 10 s of an RPC."""
        core = _Core()
        for i, tag in enumerate(("la-VA", "haw-US", "sa-IN")):
            core.user_language_define(i, tag, {"KC_Q": f"{i}"})
        dialog = self.open(core)
        self.assertEqual(core.reads, [[0]])
        dialog._pick_slot(1)
        self.assertEqual(core.reads, [[0], [1]])
        self.assertEqual((dialog.tag.text(), dialog.draft.legend("KC_Q", "normal")),
                         ("haw-US", "1"))
        dialog._pick_slot(5)                                 # empty: nothing to read
        self.assertEqual(len(core.reads), 2)

    def test_what_a_level_types_is_one_click(self):
        dialog = self.open(_Core())
        row = dialog.rows["shift"]
        for kind, button in row.kind.button.items():
            button.click()
            self.assertEqual([k for k, b in row.kind.button.items() if b.isChecked()], [kind])
            self.assertIs(row.detail.currentWidget(), row.pages[kind])
            self.assertEqual(uld._output_kind(dialog.draft.output("KC_Q", "shift")), kind)

    def test_the_large_picture_gives_way_in_a_narrow_window(self):
        dialog = self.open(_Core())
        for width, shown in ((2000, True), (dialog.minimumSizeHint().width(), False)):
            dialog.resize(width, 900)
            self.app.processEvents()
            self.assertEqual(dialog.picture.isVisible(), shown, width)
            dialog._pick_key("KC_W" if dialog.key == "KC_Q" else "KC_Q")
            self.assertEqual(dialog.picture.isVisible(), shown, width)
            with mock.patch.object(dialog.board, "picture", return_value=None):
                dialog._show_picture()
            dialog.resize(width + 20, 900)
            self.app.processEvents()
            self.assertFalse(dialog.picture.isVisible(), width)
            dialog._show_picture()

    def test_a_language_is_picked_by_name(self):
        core = _Core()
        dialog = self.open(core)
        self.assertIn("Type a language", dialog.meaning.text())
        self.type_in(dialog.tag, "latin")
        completer = dialog.tag.completer()
        index = completer.completionModel().index(0, 0)
        self.assertEqual((index.data(), completer.pathFromIndex(index)),
                         ("Latin, Vatican City: la-VA", "la-VA"))
        dialog.tag.setText("la-VA")                   # as QLineEdit does for a chosen entry
        completer.activated[str].emit("la-VA")
        self.assertEqual((dialog.draft.tag, dialog.meaning.text()),
                         ("la-VA", "la-VA is Latin, Vatican City."))
        with mock.patch.object(uld.message_box, "question") as asked:
            dialog.save_button.click()
        asked.assert_not_called()

    def test_a_language_of_your_own(self):
        core = _Core()
        core.slots[1] = {"tag": "qaa-ZZ", "override": False, "keys": {"KC_Q": {"normal": "q"}}}
        dialog = self.open(core)
        self.type_in(dialog.tag, "test")
        completer = dialog.tag.completer()
        rows = completer.completionModel()
        self.assertEqual([rows.index(i, 0).data() for i in range(rows.rowCount())],
                         ["A language of your own: qab-ZZ"])
        dialog.tag.setText("qab-ZZ")
        completer.activated[str].emit("qab-ZZ")
        self.assertIn("a language of your own", dialog.meaning.text())
        self.type_in(dialog.rows["normal"].legend, "w")
        with mock.patch.object(uld.message_box, "question") as asked:
            dialog.save_button.click()
        asked.assert_not_called()
        self.assertEqual(core.calls, [("define", 0, "qab-ZZ", False)])
        self.type_in(dialog.tag, "qab-Z")              # typing on keeps offering one
        self.assertIn("qab-ZZ", rows.index(rows.rowCount() - 1, 0).data())

    def test_a_tag_that_nobody_expects_is_asked_about(self):
        """"te-ST" for a test made a Telugu language (hardware test)."""
        core = _Core()
        dialog = self.open(core)
        self.type_in(dialog.tag, "te-ST")
        self.type_in(dialog.rows["normal"].legend, "q")
        self.assertIn("te-ST is Telugu, São Tomé & Príncipe.", dialog.meaning.text())
        self.assertIn("not common there", dialog.meaning.text())
        with mock.patch.object(uld.message_box, "question", return_value=QMessageBox.No) as asked:
            dialog.save_button.click()
            self.assertIn("Telugu", asked.call_args.args[2])
            self.assertEqual(core.calls, [])
            asked.return_value = QMessageBox.Yes
            dialog.save_button.click()
            self.assertEqual(core.calls, [("define", 0, "te-ST", False)])
            asked.reset_mock()                        # a stored tag is not asked about again
            self.type_in(dialog.rows["normal"].legend, "w")
            dialog.save_button.click()
            asked.assert_not_called()
        self.type_in(dialog.tag, "xx-ST")
        self.assertIn("no language with the code xx", dialog.meaning.text())
        self.type_in(dialog.tag, "la-XX")
        self.assertIn("no country with the code XX", dialog.meaning.text())

    def test_a_missing_tag_is_asked_for(self):
        """The grey example in the empty field looked like the tag (hardware test)."""
        dialog = self.open(_Core())
        self.assertNotEqual(dialog.tag.placeholderText(), "la-VA")
        self.type_in(dialog.rows["normal"].legend, "q")
        dialog.save_button.click()
        self.assertIn("Give the language tag", self.warning.call_args.args[2])

    def test_a_save_that_the_window_refuses_is_a_message_and_shows_the_key(self):
        """The status line alone was missed on the hardware test."""
        core = _Core()
        dialog = self.open(core)
        self.type_in(dialog.tag, "la-VA")
        self.type_in(dialog.rows["normal"].legend, "q")
        dialog.rows["normal"].kind.button["unicode"].click()        # and no characters
        dialog._pick_key("KC_A")
        dialog.save_button.click()
        self.assertEqual(core.calls, [])
        self.assertIn("KC_Q", self.warning.call_args.args[2])
        self.assertEqual(dialog.key, "KC_Q")

    def test_a_save_that_the_keyboard_refuses_is_a_message(self):
        core = _Core()
        core.refuse = "The keyboard did not answer"
        dialog = self.open(core)
        self.type_in(dialog.tag, "la-VA")
        self.type_in(dialog.rows["normal"].legend, "q")
        dialog.save_button.click()
        self.assertIn(core.refuse, self.warning.call_args.args[2])

    def test_the_large_picture_follows_the_override(self):
        core = _Core()
        core.slots[0] = {"tag": "ru-RU", "override": False,
                         "keys": {"KC_Q": {"normal": "q", "altgr": "x"}}}
        dialog = self.open(core)
        dialog.resize(1600, 1000)
        before = dialog.picture.pixmap().toImage()
        dialog.override.click()
        self.assertNotEqual(dialog.board.picture("KC_Q").toImage(), before)
        self.assertEqual(dialog.picture.pixmap().toImage(), dialog.board.picture("KC_Q").toImage())

    def test_the_question_names_what_is_not_saved(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q", "KC_A": "a"})
        dialog = self.open(core)
        self.type_in(dialog.rows["normal"].legend, "w")
        dialog.may_discard()
        text = self.question.call_args.args[2]
        self.assertIn("Keys: Q\n", text)
        self.assertNotIn("la-VA", text)

    def test_unsaved_edits_are_not_lost_without_a_question(self):
        dialog = self.open(_Core())
        self.type_in(dialog.rows["normal"].legend, "a")
        self.question.return_value = QMessageBox.No
        dialog.slot_box.setCurrentIndex(1)
        dialog._pick_slot(1)
        self.assertEqual((dialog.slot, dialog.slot_box.currentIndex()), (0, 0))
        self.assertFalse(dialog.may_discard())
        self.assertEqual(self.question.call_count, 2)
        self.question.return_value = QMessageBox.Yes
        self.assertTrue(dialog.may_discard())
        self.assertEqual(self.question.call_count, 3)

    def test_empty_a_slot(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        dialog = self.open(core)
        dialog.clear_button.click()
        self.assertEqual(core.calls[-1], ("clear", 0))
        self.assertEqual(core.expected["tag"], "la-VA")
        self.assertEqual(self.changes, 1)
        self.assertEqual((dialog.tag.text(), dialog.status.text()), ("", "Emptied."))
        self.assertFalse(dialog.clear_button.isEnabled())

    def test_type_what_the_keys_show(self):
        core = _Core()
        core.user_language_define(0, "la-VA", {
            "KC_Q": "q", "KC_W": {"normal": "w", "output": {"normal": {"remap": "KC_Z"}}},
            "KC_E": {"normal": "\U0010004E"}})
        dialog = self.open(core)
        dialog.type_button.click()
        keys = dialog.draft.description()
        self.assertEqual(keys["KC_Q"]["output"], {"normal": "legend", "shift": "legend"})
        self.assertEqual(keys["KC_W"]["output"], {"normal": {"remap": "KC_Z"}, "shift": "legend"})
        self.assertNotIn("output", keys["KC_E"])

    @staticmethod
    def _import(dialog, path):
        with mock.patch.object(uld.file_dialogs, "get_open_file_name", return_value=(path, "")):
            dialog.import_button.click()

    def test_import_a_cldr_keyboard(self):
        core = _Core()
        dialog = self.open(core)
        path = os.path.join(os.environ["XDG_CONFIG_HOME"], "mt.xml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("""<keyboard3 locale="mt"><info name="Malti"/><layers formId="iso">
                       <layer modifiers="none"><row keys="1"/><row keys="w"/></layer>
                       <layer modifiers="altR shift"><row keys="2"/></layer></layers></keyboard3>""")
        with mock.patch.object(uld.message_box, "information") as told:
            self._import(dialog, path)
        self.assertEqual(core.calls, [])                       # only the draft
        self.assertEqual(dialog.draft.legend("KC_Q", "normal"), "w")
        self.assertEqual(dialog.draft.output("KC_Q", "normal"), "legend")
        self.assertIn("Malti", dialog.status.text())
        self.assertIn("language tag", told.call_args.args[2])  # "mt" names no country
        self.assertIn("Shift+AltGr", told.call_args.args[2])
        self.type_in(dialog.tag, "mt-MT")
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
            self.assertEqual(dialog.tag.text(), tag)
            self.assertEqual(told.called, not tag)
        self.assertIn("<b>x", dialog.status.text())
        self.assertEqual(dialog.status.textFormat(), uld.Qt.PlainText)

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
        self.type_in(dialog.tag, "pcm-NG")
        with mock.patch.object(uld.message_box, "information") as told:
            self._import(dialog, path)
        self.assertIn("\na0 → x0\n", told.call_args.args[2])
        self.assertTrue(told.call_args.args[2].endswith("a9 → x9\n… (+2)"))
        self.question.assert_not_called()
        self.assertEqual((dialog.tag.text(), dialog.draft.legend("KC_GRAVE", "normal")),
                         ("pcm-NG", "1"))
        self.type_in(dialog.rows["normal"].legend, "x")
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
        for w in (dialog.body, dialog.save_button, dialog.clear_button, dialog.type_button):
            self.assertFalse(w.isEnabled())

    def test_the_board_is_not_mirrored_in_a_right_to_left_language(self):
        self.addCleanup(QApplication.setLayoutDirection, QApplication.layoutDirection())
        QApplication.setLayoutDirection(uld.Qt.RightToLeft)
        dialog = self.open(_Core())
        self.app.processEvents()
        tile = dialog.board.tile
        self.assertLess(tile["KC_1"].x(), tile["KC_2"].x())
        self.assertEqual(dialog.board.view.layoutDirection(), uld.Qt.LeftToRight)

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
            self.assertEqual((dialog.key, dialog.rows["normal"].legend.text()), ("KC_W", "ŵ"))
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


class DraftTest(unittest.TestCase):

    @unittest.skipIf(_IMPORT_ERR, f"PyQt5 unavailable: {_IMPORT_ERR}")
    def test_the_shift_legend_follows_the_normal_one_until_it_is_changed(self):
        draft = uld.Draft()
        draft.set_legend("KC_Q", "normal", "a")
        draft.set_legend("KC_Q", "normal", "é")
        self.assertEqual(draft.legend("KC_Q", "shift"), "É")
        draft.set_legend("KC_Q", "shift", "!")
        draft.set_legend("KC_Q", "normal", "b")
        self.assertEqual(draft.legend("KC_Q", "shift"), "!")
        draft.set_legend("KC_Q", "shift", "")
        stored = user_languages.decode(user_languages.encode(draft.description()))
        self.assertEqual(stored, {"KC_Q": {"normal": "b", "shift": ""}})


if __name__ == "__main__":
    unittest.main()
