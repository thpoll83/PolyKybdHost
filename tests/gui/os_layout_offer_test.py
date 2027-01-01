"""gui/os_layout_offer.py: when it asks, and what each button does."""
import gc
import os
import time
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, Qt  # noqa: E402
from PyQt5.QtGui import QKeyEvent  # noqa: E402
from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtWidgets import QApplication, QDialog  # noqa: E402

from polyhost.gui import os_layout_offer  # noqa: E402
from polyhost.input.input_helper import NEEDS_LOGIN  # noqa: E402
from polyhost.input.os_layouts import LayoutError  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class OfferTest(unittest.TestCase):

    def setUp(self):
        self.helper = mock.Mock(TURN_ON_IN_THREAD=True)
        self.helper.full_layout.side_effect = lambda lang, _country: {"de": "de", "ru": "ru"}.get(lang)
        self.helper.can_install.return_value = False
        self.helper.layout_active.return_value = False
        self.helper.layout_title.side_effect = lambda layout: {"de": "German"}.get(layout, layout)
        self.saved = {os_layout_offer.SETTING: ""}
        self.core = mock.Mock()
        self.core.settings_get.side_effect = self.saved.get
        self.core.settings_set.side_effect = \
            lambda key, value, source: (self.saved.update({key: value}) or True, key)
        self.switch = mock.Mock()
        self.offer = os_layout_offer.OsLayoutOffer(self.helper, self.core, self.switch)
        self.addCleanup(self.offer.close)
        self.now = 0.0
        for name, value in (("_FOCUS_BACK_MS", 0), ("_now", lambda: self.now)):
            patch = mock.patch.object(os_layout_offer, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def _wait(condition):
        end = time.time() + 10
        while not condition():
            if time.time() > end:
                raise AssertionError("timeout")
            _APP.processEvents()
            time.sleep(0.005)

    def test_turn_on_then_switch(self):
        self.offer.offer("deDE")
        box = self.offer.box
        self.assertIn("German", box.text.text())
        self.assertIn("German", box.informative.text())
        self.assertFalse(box.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertFalse(box.isModal())
        self.assertGreaterEqual(box.width(), box.button_box.sizeHint().width())
        self.helper.turn_on_layout.assert_not_called()
        box.on.click()
        self._wait(lambda: self.switch.called)
        self.helper.turn_on_layout.assert_called_once_with("de")
        self.switch.assert_called_once_with("deDE")
        self.assertIsNone(self.offer.box)

    def test_a_letter_takes_back_a_space_that_is_held(self):
        self.offer.offer("deDE", from_keyboard=True)
        self.now += 1
        button = self.offer.box.keyboard
        QTest.keyPress(button, Qt.Key_Space)
        self.assertTrue(button.isDown())
        QTest.keyClick(button, Qt.Key_B)
        QTest.keyRelease(button, Qt.Key_Space)
        self.assertIsNotNone(self.offer.box)
        self._press(Qt.Key_Space)
        self.assertIsNone(self.offer.box)

    def test_only_qt_deletes_a_closed_window(self):
        deleted = []
        self.offer.offer("deDE")
        self.offer.box.destroyed.connect(lambda: deleted.append("question"))
        self.offer._warn("full")
        self.offer.failure.destroyed.connect(lambda: deleted.append("failure"))
        self.offer.close()
        self.offer.failure.close()
        self.offer.failure = None
        gc.collect()
        self.assertEqual(deleted, [])     # Qt can still have an event for them
        _APP.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertEqual(sorted(deleted), ["failure", "question"])

    def test_type_from_the_keyboard(self):
        self.saved["type_as_unicode"] = "haw-US"
        self.offer.offer("deDE", from_keyboard=True)
        self.assertIsNotNone(self.offer.box.on)
        self.assertIn("German", self.offer.box.informative.text())
        self.offer.box.keyboard.click()
        self._wait(lambda: self.switch.called)
        self.assertEqual(self.saved["type_as_unicode"], "de-DE,haw-US")
        self.helper.turn_on_layout.assert_not_called()
        self.switch.assert_called_once_with("deDE")

    def _press(self, *keys, after_ms=os_layout_offer._KEYS_AFTER_MS):
        """Press keys in the open question, as the window system would deliver them. The time
        goes on by `after_ms` before the first one."""
        self.now += after_ms / 1000
        for key in keys:
            box = self.offer.box
            if box is None:
                return
            QTest.keyClick(box.focusWidget() or box, key)

    def test_enter_uses_unicode_input_and_esc_is_not_now(self):
        self.helper.can_install.return_value = True
        for enter in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.saved["type_as_unicode"] = ""
            self.offer.offer("deDE", from_keyboard=True)
            self._press(enter)
            self.assertIsNone(self.offer.box)
            self.assertEqual(self.saved["type_as_unicode"], "de-DE")
        self.saved["type_as_unicode"] = ""
        self.offer.offer("ruRU", from_keyboard=True)
        self._press(Qt.Key_Escape)
        self.assertIsNone(self.offer.box)
        self.offer.offer("ruRU", from_keyboard=True)
        self.assertIsNone(self.offer.box)                 # not again in this run
        self.assertEqual(self.saved, {os_layout_offer.SETTING: "", "type_as_unicode": ""})

    def test_no_key_installs_a_layout(self):
        self.helper.can_install.return_value = True
        moves = (Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)
        for enter in (Qt.Key_Return, Qt.Key_Space):
            for from_keyboard in (True, False):
                for related in (None, ("RussianWin", "ғ")):
                    for code in ("deDE", "neNP"):         # the system's layout, PolyHost's own
                        for move in moves:
                            for times in range(4):
                                self.offer._not_now.clear()
                                self.saved[os_layout_offer.SETTING] = ""
                                self.offer.offer(code, from_keyboard=from_keyboard, related=related)
                                box = self.offer.box
                                self._press(*[move] * times)
                                self.assertIsNot(box.focusWidget(), box.on)
                                self.assertFalse(box.on.isDefault())
                                self._press(enter)
        self._wait(lambda: self.switch.called)
        self.helper.turn_on_layout.assert_not_called()
        self.helper.install_layout.assert_not_called()

    def test_enter_does_nothing_when_no_choice_is_harmless(self):
        self.offer.offer("deDE", related=("RussianWin", "ä"))
        self._press(Qt.Key_Escape, after_ms=499)
        self._press(Qt.Key_Return)
        self.assertIsNotNone(self.offer.box)
        self._press(Qt.Key_Tab, Qt.Key_Return)
        self.assertIsNone(self.offer.box)                 # "Keep", with the focus on it
        self.assertEqual(self.saved[os_layout_offer.SETTING], "deDE")

    def test_the_keys_of_someone_who_is_typing_choose_nothing(self):
        self.offer.offer("deDE", from_keyboard=True)
        box = self.offer.box
        self._press(Qt.Key_Return, Qt.Key_Space, Qt.Key_Escape, Qt.Key_Tab, after_ms=499)
        self.assertIs(self.offer.box, box)
        self.assertIs(box.focusWidget(), box.keyboard)
        self._press(Qt.Key_A, Qt.Key_Space, Qt.Key_Return, after_ms=1000)
        self._press(Qt.Key_Return, after_ms=499)
        self.assertIs(self.offer.box, box)                # still typing
        self.now += 1
        _APP.sendEvent(box.keyboard,                      # held down since before
                       QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier, "\r", True))
        self.assertIs(self.offer.box, box)
        self._press(Qt.Key_Return)
        self.assertIsNone(self.offer.box)

    def test_no_python_code_runs_during_a_focus_event(self):
        """It could delete the window that Qt sends the event to."""
        self.offer.offer("deDE", from_keyboard=True)
        for cls in (type(self.offer.box), type(self.offer.box.keyboard)):
            for name in ("event", "eventFilter", "changeEvent", "focusInEvent", "focusOutEvent"):
                self.assertNotIn(name, vars(cls))

    def test_a_switch_waits_until_the_program_has_the_focus_again(self):
        """The closed window (7), no window, then the program of the user (9)."""
        def sleep(seconds):
            self.now += seconds

        clock = mock.Mock(monotonic=lambda: self.now, sleep=sleep)
        foreground = mock.Mock(side_effect=[7, 0, None, 9, 9])
        with mock.patch.object(os_layout_offer, "_FOCUS_BACK_MS", 400), \
             mock.patch.object(os_layout_offer, "time", clock):
            os_layout_offer._wait_for_focus_back(foreground, 7)
            self.assertEqual(foreground.call_count, 4)
            start = self.now
            foreground = mock.Mock(return_value=7)        # it never comes back
            os_layout_offer._wait_for_focus_back(foreground, 7)
        self.assertGreater(foreground.call_count, 1)
        self.assertAlmostEqual(self.now - start, 0.4, delta=0.011)

    def test_the_window_takes_the_keyboard(self):
        with mock.patch.object(os_layout_offer, "bring_to_front") as front:
            self.offer.offer("deDE")
        front.assert_called_once_with(self.offer.box)

    def test_japanese_from_the_keyboard_names_the_kanji_setting(self):
        for code, says in (("jaJP", True), ("koKR", False)):
            self.offer.offer(code, from_keyboard=True)
            self.assertEqual("Turn on kanji" in self.offer.box.informative.text(), says, code)
        self.offer.offer("jaJP", from_keyboard=True)
        self.offer.box.keyboard.click()
        self._wait(lambda: self.switch.called)
        self.assertEqual(self.saved["type_as_unicode"], "ja-JP")

    def test_chinese_from_the_keyboard_names_the_download(self):
        for code, says in (("zhCN", True), ("zhHK", True), ("zhTW", True), ("jaJP", False)):
            self.offer.offer(code, from_keyboard=True)
            self.assertEqual("up to 9 MB" in self.offer.box.informative.text(), says, code)

    def test_without_a_layout_only_the_keyboard_is_offered(self):
        self.offer.offer("tyPF", from_keyboard=True)
        self.assertIsNone(self.offer.box.on)
        self.offer.box.later.click()
        self.assertIsNone(self.offer.box)
        self.helper.can_turn_on.return_value = False
        self.offer.offer("deDE", from_keyboard=True)
        self.assertIsNone(self.offer.box.on)
        self.offer.box.keyboard.click()
        self._wait(lambda: self.switch.called)
        self.switch.assert_called_once_with("deDE")

    def test_install_where_the_system_has_no_layout(self):
        self.helper.can_install.return_value = True
        self.helper.install_layout.return_value = ""
        self.offer.offer("deDE")
        self.assertEqual(self.offer.box.on.text(),                         # the system's one comes first
                         f"Install {os_layout_offer._SYSTEM} layout")
        self.offer.offer("neNP")
        self.assertEqual(self.offer.box.on.text(), "Install PolyKybd layout")
        self.helper.install_layout.assert_not_called()             # only the click installs
        self.offer.box.on.click()
        self._wait(lambda: self.switch.called)
        self.helper.install_layout.assert_called_once_with("ne", "NP")
        self.helper.turn_on_layout.assert_not_called()
        self.switch.assert_called_once_with("neNP")

    def test_a_related_layout_that_lacks_letters(self):
        self.helper.layout_title.side_effect = {"RussianWin": "Russian – PC", "de": "German"}.get
        self.helper.can_install.side_effect = lambda lang, _country: lang == "ba"
        self.offer.offer("baRU", from_keyboard=True, related=("RussianWin", "ғҙ"))
        box = self.offer.box
        self.assertIn("Russian – PC", box.text.text())
        self.assertIn("ғ ҙ", box.informative.text())
        self.assertEqual([b.text() for b in (box.on, box.keyboard, box.never)],
                         ["Install PolyKybd layout", "Use Unicode input", "Keep Russian – PC"])
        self.assertIsNone(box.later)
        box.reject()                                      # closed without an answer
        self.assertEqual(self.saved[os_layout_offer.SETTING], "")
        self.offer.offer("baRU", from_keyboard=True, related=("RussianWin", "ғҙ"))
        self.assertIsNone(self.offer.box)                 # not again in this run
        self.offer.offer("deDE", related=("RussianWin", "ä"))
        self.offer.box.never.click()
        self.assertEqual(self.saved[os_layout_offer.SETTING], "deDE")
        self.switch.assert_not_called()

    def test_no_question_when_the_related_layout_is_the_only_choice(self):
        self.offer.offer("baRU", related=("RussianWin", "ғҙ"))
        self.assertIsNone(self.offer.box)

    def test_a_step_that_is_left_is_shown_once(self):
        self.helper.can_install.return_value = True
        self.helper.install_layout.return_value = NEEDS_LOGIN
        self.offer.offer("neNP")
        self.offer.box.on.click()
        self._wait(lambda: self.offer.failure)
        self.assertIn("log out and in once", self.offer.failure.text.text())
        self.offer.failure.close()
        self.switch.assert_not_called()
        self.offer.offer("neNP")
        self.assertIsNone(self.offer.box)

    def test_not_now_is_for_this_run_and_never_is_kept(self):
        self.offer.offer("deDE")
        self.offer.box.later.click()
        self.offer.offer("deDE")
        self.assertIsNone(self.offer.box)
        self.core.settings_set.assert_not_called()
        self.offer.offer("ruRU")
        self.offer.box.never.click()
        self.core.settings_set.assert_called_once()
        self.assertEqual(self.saved[os_layout_offer.SETTING], "ruRU")
        again = os_layout_offer.OsLayoutOffer(self.helper, self.core, self.switch)
        self.addCleanup(again.close)
        again.offer("ruRU")
        self.assertIsNone(again.box)
        again.offer("deDE")
        self.assertIsNotNone(again.box)
        self.helper.turn_on_layout.assert_not_called()

    def test_another_language_replaces_the_question(self):
        """That is no answer: the first language is asked about again."""
        self.offer.offer("deDE")
        self.offer.offer("ruRU")
        self.assertIn("ru", self.offer.box.informative.text())
        self.offer.offer("deDE")
        self.assertIsNotNone(self.offer.box)
        self.offer.offer("jaJP")         # no layout: an input method
        self.assertIsNone(self.offer.box)

    def test_no_question_about_a_layout_that_is_there(self):
        """Only the switch failed: installing would add the layout a second time."""
        self.helper.layout_active.return_value = True
        self.offer.offer("deDE", from_keyboard=True)
        self.assertIsNone(self.offer.box)

    def test_the_question_waits_for_a_window_that_blocks_it(self):
        self.offer._retry.setInterval(1)
        settings = QDialog()
        settings.open()
        self.addCleanup(settings.close)
        self.offer.offer("deDE")
        time.sleep(0.01)
        _APP.processEvents()
        self.assertIsNone(self.offer.box)
        settings.close()
        self._wait(lambda: self.offer.box)
        self.assertIn("German", self.offer.box.text.text())
        settings.open()
        self.offer.offer("ruRU")
        self.offer.close()               # the keyboard switched to another language
        settings.close()
        time.sleep(0.01)
        _APP.processEvents()
        self.assertIsNone(self.offer.box)

    def test_no_question_on_a_desktop_that_cannot(self):
        self.helper.can_turn_on.return_value = False
        self.offer.offer("deDE")
        self.assertIsNone(self.offer.box)

    def test_a_failure_is_shown_and_nothing_is_selected(self):
        for error, text in ((LayoutError("Access is denied."), "Access is denied."),
                            (RuntimeError("x"), "RuntimeError: x")):
            with self.subTest(text):
                self.offer.failure = None
                self.helper.turn_on_layout.side_effect = error
                self.offer.offer("deDE")
                self.offer.box.on.click()
                self._wait(lambda: self.offer.failure)
                self.assertIn(text, self.offer.failure.text.text())
                self.offer.failure.close()
        self.switch.assert_not_called()

    def test_never_keeps_what_the_settings_window_changed(self):
        self.saved[os_layout_offer.SETTING] = "frFR"
        self.offer.offer("deDE")
        self.saved[os_layout_offer.SETTING] = "itIT"    # changed while the question is open
        self.offer.box.never.click()
        self.assertEqual(self.saved[os_layout_offer.SETTING], "itIT,deDE")

    def test_a_choice_that_is_not_saved_is_reported(self):
        self.core.settings_set.side_effect = lambda *_a, **_k: (False, "disk full")
        self.offer.offer("deDE")
        self.offer.box.never.click()
        self.assertIn("could not be saved", self.offer.failure.text.text())
        self.offer.failure.close()
        self.offer.offer("deDE")
        self.assertIsNone(self.offer.box)

    def test_two_layouts_are_not_turned_on_at_the_same_time(self):
        running, most = [], []

        def turn_on(layout):
            running.append(layout)
            most.append(len(running))
            time.sleep(0.2)
            running.remove(layout)

        self.helper.turn_on_layout.side_effect = turn_on
        for code in ("deDE", "ruRU"):
            self.offer.offer(code)
            self.offer.box.on.click()
        self._wait(lambda: self.switch.call_count == 2)
        self.assertEqual(most, [1, 1])


class HostTest(unittest.TestCase):

    def test_the_overlay_is_sent_again_after_the_switch(self):
        from polyhost.host import PolyHost
        app = mock.Mock(current_lang="deDE", _os_user_tag=None, connected=True, paused=False)
        app._resend_overlay_data = lambda: PolyHost._resend_overlay_data(app)
        app.overlay_handler.get_overlay_data.return_value = data = object()
        app._switch_os_language.return_value = (False, "no")
        PolyHost._os_layout_turned_on(app, "deDE")
        app.send_overlay_data.assert_not_called()
        app._switch_os_language.return_value = (True, "")
        PolyHost._os_layout_turned_on(app, "deDE")
        app.send_overlay_data.assert_called_once_with(data)
        app.overlay_handler = None       # client mode: the daemon sends it
        PolyHost._os_layout_turned_on(app, "deDE")
        app.send_overlay_data.assert_called_once_with(data)

    def _switch_app(self, protocol=52, setting="de-DE", us=True, installed=("fr",)):
        from polyhost.host import PolyHost
        app = mock.Mock()
        app.keeb.protocol_version = protocol
        app.core.settings_get.return_value = setting
        app.core.layout_types_language.return_value = (True, {"supported": True})
        app.helper.set_language.side_effect = lambda lang, _c: (lang in installed, lang)
        app.helper.set_user_language.return_value = (False, "none")
        app.helper.set_generated_language.return_value = (False, "none")
        app.helper.us_layout_active.return_value = us
        app._keyboard_protocol = lambda: PolyHost._keyboard_protocol(app)
        app._keyboard_can_type = lambda: PolyHost._keyboard_can_type(app)
        app._keyboard_types_by_choice = \
            lambda code, tag: PolyHost._keyboard_types_by_choice(app, code, tag)
        return app, lambda code, tag=None: PolyHost._switch_os_language(app, code, tag)

    def test_a_removed_layout_and_a_language_the_keyboard_types(self):
        from polyhost.host import PolyHost
        app, _switch = self._switch_app()
        app._switch_os_language.return_value = (True, "")
        for code, tag, again in (("deDE", None, True), ("frFR", None, False), ("qaZZ", "la-VA", True)):
            app.current_lang, app._os_user_tag = code, tag
            app._switch_os_language.reset_mock()
            PolyHost._user_layout_changed(app)
            self.assertEqual(app._switch_os_language.called, again, code)
        app.keeb.protocol_version = 51           # firmware that cannot type a language
        app.current_lang, app._os_user_tag = "deDE", None
        app._switch_os_language.reset_mock()
        PolyHost._user_layout_changed(app)
        app._switch_os_language.assert_not_called()

    def test_a_language_the_keyboard_types_takes_us_english(self):
        app, switch = self._switch_app(installed=("en", "de", "fr"))
        self.assertTrue(switch("deDE")[0])
        app.helper.set_language.assert_called_once_with("en", "US")
        app.core.layout_types_language.assert_called_once_with("deDE", False, True)
        self.assertEqual(app._os_typing, {"supported": True})
        self.assertTrue(switch("frFR")[0])                        # not chosen
        app.core.layout_types_language.assert_called_with("frFR", True, False)

    def test_korean_from_the_keyboard_needs_protocol_58(self):
        for protocol, layout in ((57, ("ko", "KR")), (58, ("en", "US"))):
            app, switch = self._switch_app(protocol=protocol, setting="ko-KR", installed=("en", "ko"))
            self.assertTrue(switch("koKR")[0])
            app.helper.set_language.assert_called_once_with(*layout)

    def test_what_the_keyboard_makes_is_offered_from_the_version_that_can(self):
        from polyhost.host import PolyHost
        for client in (False, True):             # client mode reads the daemon's status
            for code, protocol, can in (("koKR", 57, False), ("koKR", 58, True), ("jaJP", 60, False),
                                        ("jaJP", 61, True), ("jaUS", 61, True), ("zhTW", 61, False),
                                        ("zhTW", 62, True)):
                app, _switch = self._switch_app(protocol=protocol)
                app._os_typing = {"supported": True, "unicode_ready": True}
                app._related_layout = None
                if client:
                    app.keeb = None
                    app.core.status_snapshot.return_value = {"protocol": protocol}
                PolyHost._offer_os_layout(app, code, None)
                app.os_layout_offer.offer.assert_called_once_with(
                    code, from_keyboard=can, related=None)

    def test_a_user_language_the_keyboard_types_takes_us_english(self):
        app, switch = self._switch_app(installed=("en", "de"))
        self.assertTrue(switch("deDE", "de-DE")[0])               # chosen in the setting
        app.helper.set_user_language.assert_not_called()
        app.helper.set_language.assert_called_once_with("en", "US")
        switch("deDE", "de-AT")                                   # not chosen, none installed
        app.helper.set_language.assert_called_with("de", "DE")

    def test_without_us_english_the_keyboard_types_everything(self):
        app, switch = self._switch_app(us=False)
        self.assertTrue(switch("deDE")[0])
        app.core.layout_types_language.assert_called_once_with("deDE", False, False)

    def test_an_older_keyboard_keeps_the_layout_of_the_language(self):
        app, switch = self._switch_app(protocol=51, installed=("en", "de"))
        switch("deDE")
        app.helper.set_language.assert_called_once_with("de", "DE")

    def test_a_built_in_language_without_a_layout_is_a_failure(self):
        """That opens the offer; the layout stays as it is."""
        app, switch = self._switch_app(setting="")
        self.assertFalse(switch("deDE")[0])
        app.helper.set_language.assert_called_once_with("de", "DE")

    def test_a_related_layout_is_noted_for_a_built_in_language_only(self):
        app, switch = self._switch_app(setting="", installed=("de", "en"))
        app.helper.related_layout.return_value = related = ("de", "ñ")
        switch("deDE")
        self.assertEqual(app._related_layout, related)
        for code, tag, chosen in (("frFR", None, ""), ("deDE", "de-AT", ""), ("deDE", None, "de-DE")):
            app.core.settings_get.return_value = chosen
            switch(code, tag)
            self.assertIsNone(app._related_layout, (code, tag, chosen))
        app.core.settings_get.return_value = ""
        app.helper.set_generated_language.return_value = (True, "x")
        switch("deDE")
        self.assertIsNone(app._related_layout)

    def test_the_question_after_a_switch_to_a_related_layout(self):
        from polyhost.host import PolyHost
        for related, asked in ((None, False), (("RussianWin", "ғ"), True)):
            app = mock.Mock(current_lang="deDE", _os_user_tag=None, _related_layout=related,
                            _os_typing={"supported": True, "unicode_ready": True})
            PolyHost._offer_os_layout(app, "baRU", None)
            app.os_layout_offer.offer.assert_called_once_with(
                "baRU", from_keyboard=True, related=related)

    def test_a_changed_typing_setting_renews_the_question(self):
        """The open or waiting question names the layout before the change."""
        from polyhost.host import PolyHost
        related = ("RussianWin", "ғ")
        for ok, layout, asked in ((True, None, 0), (True, related, 1), (False, None, 1)):
            app = mock.Mock(current_lang="baRU", _os_user_tag=None, connected=True,
                            paused=False, _related_layout=layout)
            app._switch_os_language.return_value = (ok, "")
            PolyHost._select_layout_again(app)
            app._close_os_layout_offer.assert_called_once_with()
            self.assertEqual(app._offer_os_layout.call_count, asked)

    def test_when_a_switch_opens_the_question(self):
        """In this process (the keyboard's probe) and in client mode (the daemon's status)."""
        from polyhost import host
        related = ("RussianWin", "ғ")
        for success, layout, asked in ((True, None, 0), (True, related, 1), (False, None, 1)):
            for client in (False, True):
                with self.subTest(success=success, layout=layout, client=client), \
                        mock.patch.object(host, "get_icon"):
                    app = mock.Mock(current_lang="deDE", _os_user_tag=None, paused=False,
                                    connected=True, _related_layout=layout)
                    app._switch_os_language.return_value = (success, "")
                    app.keeb.user_lang_tag.return_value = None
                    app.core.apply_reconnect.return_value = {
                        "connected_now": True, "lang": "baRU", "decision": None,
                        "do_overlay_reset": False}
                    if client:
                        host.PolyHost._render_remote_status(
                            app, {"connected": True, "lang": "baRU", "text": "x"})
                    else:
                        host.PolyHost._apply_reconnect_result(app, {})
                    self.assertEqual(app._offer_os_layout.call_count, asked)

    def test_an_installed_layout_takes_priority_over_a_related_one(self):
        app, switch = self._switch_app(setting="", installed=("bn",))
        app.helper.set_generated_language.return_value = (True, "x")
        self.assertEqual(switch("bnBD"), (True, "x"))
        app.helper.set_language.assert_not_called()
        app.core.layout_types_language.assert_called_once_with("bnBD", True, False)

    def test_no_switch_while_paused_or_disconnected(self):
        from polyhost.host import PolyHost
        for state in ({"paused": True, "connected": True}, {"paused": False, "connected": False}):
            with self.subTest(state):
                app = mock.Mock(current_lang="deDE", _os_user_tag=None, **state)
                PolyHost._os_layout_turned_on(app, "deDE")
                app._switch_os_language.assert_not_called()
                self.assertIsNone(app.current_lang)      # the reconnect switches


if __name__ == "__main__":
    unittest.main()
