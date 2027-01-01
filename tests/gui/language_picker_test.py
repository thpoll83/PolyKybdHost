"""The searchable language picker of the layout editor."""
import json
import os
import unicodedata
import unittest
import unittest.mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
except ImportError as e:                      # pragma: no cover - PyQt5 not installed
    _IMPORT_ERR = e
else:
    _IMPORT_ERR = None
    from polyhost import i18n
    from polyhost.gui.layout_dialog import language_picker as lp
    from polyhost.gui.layout_dialog.keycap_preview import KeycapPreview


@unittest.skipIf(_IMPORT_ERR is not None, "PyQt5 not installed")
class LanguagePickerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Held for the life of the tests: Qt needs one QApplication that outlives
        # every widget.
        cls.app = QApplication.instance() or QApplication([])
        cls.codes = KeycapPreview().languages

    def _picker(self):
        picker = lp.LanguagePicker(self.codes)
        self.addCleanup(picker.deleteLater)
        picker.set_language("en-US")
        picker.show()
        self.changes = []
        picker.languageChanged.connect(self.changes.append)
        return picker

    def _matches(self, picker, text):
        edit = picker.lineEdit()
        edit.selectAll()
        QTest.keyClicks(edit, text)
        model = picker.completer().model()
        found = [model.index(r, 0).data(Qt.UserRole) for r in range(model.rowCount())]
        self.assertEqual(picker.completer().completionModel().rowCount(), len(found))
        return found

    def test_every_language_has_a_name_in_every_ui_language(self):
        names = json.loads(lp.NAMES_FILE.read_text(encoding="utf-8"))
        self.assertEqual(set(names["ui"]), {x.code for x in i18n.LANGUAGES})
        for code in self.codes:
            self.assertIn(code[:2], names["native"], code)
            self.assertIn(code[:2], names["ui"]["en"]["languages"], code)
            self.assertIn(code[3:], names["ui"]["en"]["countries"], code)

    def test_the_labels_are_unique_and_sorted(self):
        picker = self._picker()
        labels = [picker.itemText(i) for i in range(picker.count())]
        self.assertEqual(sorted(picker.languages()), sorted(self.codes))
        self.assertEqual(len(set(x.rsplit(" (", 1)[0] for x in labels)), len(labels))
        self.assertEqual([lp.fold(x) for x in labels], sorted(lp.fold(x) for x in labels))
        self.assertIn("Korean, South Korea (ko-KR)", labels)

    def test_typing_filters_by_word_starts(self):
        picker = self._picker()
        self.assertEqual(self._matches(picker, "korea"), ["ko-KR"])
        self.assertEqual(self._matches(picker, "ko-kr"), ["ko-KR"])
        self.assertEqual(self._matches(picker, "swiss"), [])
        self.assertEqual(self._matches(picker, "switz ger"), ["de-CH"])   # any order
        self.assertEqual(self._matches(picker, "turkce"), ["tf-TR", "tr-TR"])  # own name
        self.assertEqual(self._matches(picker, "adlam"), ["ff-GN"])       # the script
        self.assertEqual(self._matches(picker, "aksara"), ["jw-ID"])
        self.assertEqual(self._matches(picker, "cyrillic"), ["ac-AZ", "bc-BA", "me-ME", "uc-UZ"])
        self.assertEqual(self._matches(picker, "jawi"), ["mj-MY"])
        self.assertEqual(self._matches(picker, "maithili"), ["mq-IN"])
        self.assertEqual(self._matches(picker, "skolt"), ["tj-FI"])
        self.assertEqual(self._matches(picker, "udmurt"), ["um-RU"])
        self.assertEqual(self._matches(picker, "creek"), ["mu-US"])
        self.assertEqual(self._matches(picker, "maliseet"), ["pq-CA"])
        self.assertEqual(self._matches(picker, "santali devanagari"), ["jh-IN"])
        self.assertEqual(self._matches(picker, "esperanto"), ["eo-XW"])
        self.assertEqual(self._matches(picker, "rusyn"), ["ry-RS"])
        self.assertEqual(self._matches(picker, "kildin"), ["dj-RU"])
        self.assertEqual(self._matches(picker, "uzbek arabic"), ["uz-AF"])
        self.assertEqual(self._matches(picker, "hanifi"), ["rh-MM"])
        self.assertEqual(self._matches(picker, "pahawh"), ["hm-US"])
        self.assertEqual(self._matches(picker, "wancho"), ["wn-IN"])
        self.assertEqual(self._matches(picker, "lisu"), ["lz-CN"])
        self.assertEqual(self._matches(picker, "baybayin"), ["fb-PH"])
        self.assertEqual(self._matches(picker, "osmanya"), ["oy-SO"])
        self.assertEqual(self._matches(picker, "manchu"), ["mz-CN"])
        self.assertEqual(self._matches(picker, "nattilik"), ["nt-CA"])
        self.assertEqual(self._matches(picker, "pegon"), ["pe-ID"])
        self.assertEqual(self._matches(picker, "elfdalian"), ["ov-SE"])
        self.assertEqual(self._matches(picker, "glagolitic"), ["cl-BG"])
        self.assertEqual(self._matches(picker, "vithkuqi"), ["vq-AL"])
        self.assertEqual(self._matches(picker, "phags-pa"), ["pg-CN"])
        self.assertEqual(self._matches(picker, "church slavonic"), ["cl-BG", "cu-RU"])
        self.assertEqual(self._matches(picker, "avatime"), ["vn-GH"])
        self.assertEqual(self._matches(picker, "bamileke"), ["mx-CM"])
        self.assertEqual(self._matches(picker, "languages of cameroon"), ["ag-CM"])
        self.assertEqual(self._matches(picker, "azerb arabic"), ["az-IR"])
        self.assertEqual(self._matches(picker, "qwertz"), ["pz-PL"])
        self.assertNotIn("sv-SE", self._matches(picker, "de"))            # Swe-de-n

    def test_a_layout_in_another_script_has_the_name_in_that_script(self):
        self.assertIn(lp.fold("تۆرکجه"), lp.search_words("az-IR")[0])
        self.assertIn(lp.fold("azərbaycan"), lp.search_words("az-AZ")[0])

    def test_the_second_layouts_are_found_by_their_name(self):
        picker = self._picker()
        for typed, code in (("turkish f", "tf-TR"), ("srpski", "rl-RS"),
                            ("greek poly", "gp-GR"), ("bulgarian phon", "bp-BG"),
                            ("inuktitut lat", "il-CA")):
            self.assertEqual(self._matches(picker, typed), [code], typed)

    def test_the_language_ranks_before_the_country_and_the_main_layout_first(self):
        picker = self._picker()
        found = self._matches(picker, "span")
        self.assertEqual(found[:2], ["es-ES", "es-AR"])
        self.assertNotIn("es-ES", self._matches(picker, "basque"))
        for typed, code in (("ger", "de-DE"), ("de", "de-DE"), ("english", "en-US"),
                            ("fr", "fr-FR"), ("portu", "pt-PT"), ("austria", "de-AT")):
            self.assertEqual(self._matches(picker, typed)[0], code, typed)

    def test_words_split_at_any_punctuation(self):
        names = json.loads(lp.NAMES_FILE.read_text(encoding="utf-8"))
        texts = [n for ui in names["ui"].values() for t in ui.values() for n in t.values()]
        for text in texts + list(names["native"].values()):
            for word in lp.words(text):
                self.assertFalse([c for c in word if unicodedata.category(c)[0] in "PZC"],
                                 (text, word))
        self.assertEqual(lp.words("Kongo – Kinshasa"), ["kongo", "kinshasa"])
        self.assertEqual(lp.words("中文（香港）"), ["中文", "香港"])
        # Typed with or without the invisible joiner, a Persian name is one word.
        self.assertEqual(lp.words("می\u200cشود"), lp.words("میشود"))

    def test_the_second_part_of_a_dashed_name_is_found(self):
        with unittest.mock.patch.object(i18n, "current_language", return_value="cs"):
            found = self._matches(self._picker(), "kinsh")
        self.assertIn("fr-CD", found)

    def test_a_language_is_found_by_its_own_name(self):
        picker = self._picker()
        for typed, code in (("kaszeb", "cb-PL"), ("crnogorski", "cg-ME"),
                            ("gagana samoa", "sm-WS"), ("nahuatl", "nh-MX"),
                            ("olelo", "hw-US")):
            self.assertEqual(self._matches(picker, typed), [code], typed)

    def test_enter_chooses_the_first_match(self):
        picker = self._picker()
        self._matches(picker, "korea")
        self.assertEqual(self.changes, [])                 # typing alone changes nothing
        QTest.keyClick(picker.lineEdit(), Qt.Key_Return)
        self.assertEqual(self.changes, ["ko-KR"])
        self.assertEqual(picker.language(), "ko-KR")
        self.assertEqual(picker.lineEdit().text(), "Korean, South Korea (ko-KR)")

    def test_enter_on_a_highlighted_result_chooses_only_that_one(self):
        # Qt writes the highlighted name to the field only while the field has the
        # focus, so without it Enter saw the typed text and chose the first match too.
        for focused in (True, False):
            with self.subTest(focused=focused):
                picker = self._picker()
                if focused:
                    picker.activateWindow()
                    picker.lineEdit().setFocus()
                else:
                    picker.lineEdit().clearFocus()
                self.app.processEvents()
                found = self._matches(picker, "german")
                popup = picker.completer().popup()
                popup.setCurrentIndex(popup.model().index(found.index("de-AT"), 0))
                QTest.keyClick(popup, Qt.Key_Return)
                self.assertEqual(self.changes, ["de-AT"])
                self.assertIn("(de-AT)", picker.lineEdit().text())

    def test_the_arrow_keys_move_through_the_results(self):
        picker = self._picker()
        found = self._matches(picker, "german")
        popup = picker.completer().popup()
        for _press in range(2):
            QTest.keyClick(popup, Qt.Key_Down)
        QTest.keyClick(popup, Qt.Key_Return)
        self.assertEqual(self.changes, [found[1]])

    def test_a_click_in_the_result_list_chooses_it(self):
        picker = self._picker()
        found = self._matches(picker, "german")
        popup = picker.completer().popup()
        index = popup.model().index(found.index("de-AT"), 0)
        QTest.mouseClick(popup.viewport(), Qt.LeftButton,
                         pos=popup.visualRect(index).center())
        self.assertEqual(self.changes, ["de-AT"])
        self.assertIn("(de-AT)", picker.lineEdit().text())

    def test_text_without_a_match_keeps_the_language(self):
        picker = self._picker()
        for text in ("zzzz", " "):
            self._matches(picker, text)
            QTest.keyClick(picker.lineEdit(), Qt.Key_Return)
            self.assertEqual(self.changes, [])
            self.assertIn("(en-US)", picker.lineEdit().text())

    def test_names_follow_the_ui_language_and_english_still_matches(self):
        with unittest.mock.patch.object(i18n, "current_language", return_value="de"):
            picker = self._picker()
            self.assertEqual(lp.label("ko-KR"), "Koreanisch, Südkorea (ko-KR)")
            self.assertEqual(self._matches(picker, "sudkorea"), ["ko-KR"])
            self.assertEqual(self._matches(picker, "south korea"), ["ko-KR"])

    def test_an_unnamed_code_is_shown_as_the_code(self):
        self.assertEqual(lp.label("xx-YY"), "xx-YY")


if __name__ == "__main__":
    unittest.main()
