"""core/language_typing.py: who types the language the keyboard shows."""
import logging
import os
import tempfile
import threading
import unittest
import unittest.mock as mock

from polyhost.core.language_typing import SETTING, LanguageTyping, can_type, chosen, keys_are_letters
from polyhost.device.command_ids import UserLang
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.poly_kybd import PolyKybd
from polyhost.input import unicode_input
from polyhost.input.unicode_input import InputMethod
from polyhost.services import user_lang_outputs, user_languages
from polyhost.settings import PolySettings

KEYS, REMAP, ALL = UserLang.TYPE_KEYS, UserLang.TYPE_REMAP, UserLang.TYPE_ALL
LEGENDS_US, LEGENDS = UserLang.TYPE_LEGENDS_US, UserLang.TYPE_LEGENDS


class Worker:
    def submit(self, _name, job, on_done=None):
        result = job(threading.Event())
        if on_done:
            on_done(_name, result)


class Core:
    def __init__(self, protocol=52):
        self.fw = MockFirmware(protocol, languages=["enUS", "deDE"])
        self.keeb = PolyKybd(DeviceSettings(), PolySettings())
        self.keeb.hid = MockHidHelper(self.fw, DeviceSettings())
        self.keeb.protocol_version = protocol
        self.keeb._enumerate_lang_packed()
        self.poly_settings = {"unicode_send_composition_mode": True, SETTING: ""}
        self.safe_mode = self.paused = False
        self.connected = True
        self.worker, self.log = Worker(), logging.getLogger("test")
        self._queued_unicode_mode, self._last_pushed_unicode_mode = None, InputMethod.WinCompose


class LanguageTypingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = os.path.join(folder.name, "outputs")
        patch = mock.patch.object(user_lang_outputs, "store_dir", lambda: self.store)
        patch.start()
        self.addCleanup(patch.stop)
        self.core, self.now = Core(), 0.0
        self.core.keeb.write_user_lang(0, "la-VA", user_languages.encode({"KC_A": "ŧ"}))
        self.typing = LanguageTyping(self.core, clock=lambda: self.now)
        self.sent = []
        real = self.core.keeb.set_user_lang_typing
        self.answer = None
        self.core.keeb.set_user_lang_typing = lambda m: (
            self.sent.append(m) or self.answer or real(m))

    def test_the_keyboard_types_until_a_layout_does(self):
        self.typing.keyboard_shows("laVA")
        self.typing.keyboard_shows("laVA")            # every probe: sent once
        self.typing.layout_types("laVA", True)
        self.assertEqual(self.sent, [ALL, KEYS])
        self.typing.keyboard_shows("deDE")            # a built-in language: the computer's
        self.typing.keyboard_shows("laVA")            # the report is about laVA
        self.typing.layout_types("deDE", True)
        self.assertEqual(self.sent, [ALL, KEYS, ALL])
        self.assertEqual(self.core.fw.user_lang_typing, ALL)

    def test_the_users_choice_keeps_the_keyboard_typing(self):
        self.core.poly_settings[SETTING] = "haw-US, la-VA"
        self.typing.keyboard_shows("laVA")
        self.typing.layout_types("laVA", True)
        self.assertEqual(self.sent, [LEGENDS])
        self.typing.layout_types("laVA", False, us=True)
        self.assertEqual(self.sent, [LEGENDS, LEGENDS_US])

    def test_a_built_in_language_the_user_chose(self):
        self.core.poly_settings[SETTING] = "de-DE"
        self.typing.keyboard_shows("deDE")
        self.typing.layout_types("deDE", False, us=True)
        self.assertEqual(self.sent, [LEGENDS, LEGENDS_US])
        self.typing.keyboard_shows("enUS")            # not chosen
        self.assertEqual(self.sent, [LEGENDS, LEGENDS_US, KEYS])
        self.assertEqual(self.core.fw.user_lang_typing, KEYS)

    def test_what_the_choice_applies_to(self):
        for setting, code, tag, want in (
                ("de-DE", "deDE", None, True), ("deDE", "deDE", None, True),
                ("fr-FR", "deDE", None, False), ("", "deDE", None, False), (None, "deDE", None, False),
                ("ja-JP,ko-KR,zh-CN", "jaJP", None, False), ("zh-CN", "zhCN", None, False),
                ("la-VA", "laVA", "la-VA", True),
                # a user language that replaces German is another language
                ("de-DE", "deDE", "nds-DE", False), ("", None, None, False)):
            with self.subTest(setting=setting, code=code, tag=tag):
                self.assertEqual(chosen(setting, code, tag), want)

    def test_korean_needs_a_keyboard_that_makes_the_syllables(self):
        for protocol, want in ((None, False), (57, False), (58, True)):
            with self.subTest(protocol=protocol):
                self.assertEqual(chosen("ko-KR", "koKR", None, protocol), want)
                self.assertFalse(chosen("", "koKR", None, protocol))
                self.assertFalse(chosen("ja-JP", "jaJP", None, protocol))
        self.assertTrue(keys_are_letters("deDE"))
        for code in ("koKR", "jaJP", "zhTW", None):
            self.assertFalse(keys_are_letters(code), code)

    def test_japanese_needs_a_keyboard_that_makes_the_kana(self):
        for protocol, want in ((None, False), (60, False), (61, True)):
            with self.subTest(protocol=protocol):
                for code, tag in (("jaJP", "ja-JP"), ("jaUS", "ja-US")):
                    self.assertEqual(chosen(tag, code, None, protocol), want)
                    self.assertFalse(chosen("ko-KR", code, None, protocol))
                    self.assertEqual(can_type(code, protocol), want)
                self.assertFalse(chosen("ja-JP", None, None, protocol))

    def test_chinese_needs_the_conversion_by_this_program(self):
        for protocol, want in ((None, False), (61, False), (62, True)):
            with self.subTest(protocol=protocol):
                for code, tag in (("zhCN", "zh-CN"), ("zhTW", "zh-TW"), ("zhHK", "zh-HK")):
                    self.assertEqual(chosen(tag, code, None, protocol), want)
                    self.assertEqual(can_type(code, protocol), want)

    def test_the_language_that_is_typed(self):
        self.core.keeb.protocol_version = 62
        self.typing.keyboard_shows("zhTW")
        self.assertIsNone(self.typing.typed_language())
        self.core.poly_settings[SETTING] = "zh-TW"
        self.typing.keyboard_shows("zhTW")
        self.assertEqual(self.typing.typed_language(), "zhTW")

    def test_the_mode_of_a_korean_keyboard(self):
        self.core.poly_settings[SETTING] = "ko-KR"
        self.core.keeb.protocol_version = 57
        self.typing.keyboard_shows("koKR")
        self.core.keeb.protocol_version = 58          # after the firmware update
        self.typing.forget_device()
        self.typing.keyboard_shows("koKR")
        self.typing.layout_types("koKR", False, us=True)
        self.assertEqual(self.sent, [KEYS, LEGENDS, LEGENDS_US])

    def test_without_unicode_input_only_remaps(self):
        self.core._last_pushed_unicode_mode = InputMethod.Windows
        self.typing.keyboard_shows("laVA")
        self.core._last_pushed_unicode_mode = InputMethod.WinCompose     # it was started
        self.typing.keyboard_shows("laVA")
        self.core.poly_settings["unicode_send_composition_mode"] = False
        self.typing.keyboard_shows("laVA")
        self.assertEqual(self.sent, [REMAP, ALL, REMAP])

    def test_it_is_sent_again_after_a_restart_of_the_keyboard(self):
        self.typing.keyboard_shows("laVA")
        self.typing.forget_device()
        self.typing.keyboard_shows("laVA")
        self.assertEqual(self.sent, [ALL, ALL])

    def test_a_failure_is_tried_again_later(self):
        self.answer = (False, "busy")
        with self.assertLogs("test", "WARNING"):
            self.typing.keyboard_shows("laVA")
        self.typing.keyboard_shows("laVA")
        self.assertEqual(self.sent, [ALL])
        self.now, self.answer = 31.0, None
        self.typing.keyboard_shows("laVA")
        self.assertEqual(self.sent, [ALL, ALL])

    def test_nothing_is_sent_to_an_older_or_a_paused_keyboard(self):
        for name, value in (("safe_mode", True), ("paused", True), ("connected", False)):
            with mock.patch.object(self.core, name, value):
                self.typing.keyboard_shows("laVA")
        self.core.keeb.protocol_version = 51
        self.typing.keyboard_shows("laVA")
        self.assertEqual(self.sent, [])

    def test_ibus_is_what_takes_unicode_on_linux(self):
        with mock.patch.object(unicode_input, "ibus_running", return_value=False):
            self.assertFalse(unicode_input.unicode_input_ready(InputMethod.Linux))
        with mock.patch.object(unicode_input, "ibus_running", return_value=True):
            self.assertTrue(unicode_input.unicode_input_ready(InputMethod.Linux))
            self.assertFalse(unicode_input.unicode_input_ready(InputMethod.Windows))
            self.assertFalse(unicode_input.unicode_input_ready(InputMethod.Mac))
            self.assertFalse(unicode_input.unicode_input_ready(None))

    def test_outputs_kept_on_this_computer_move_to_the_keyboard(self):
        cells = user_languages.encode({"KC_A": "ŧ"})
        data = user_lang_outputs.encode({0: (user_lang_outputs.UNICODE, None)}, {})
        user_lang_outputs.save("la-VA", cells, data)
        self.typing.move_stored_outputs()
        self.assertEqual(self.core.keeb.read_user_lang_outputs(0, len(data)), (True, data))
        self.assertEqual(os.listdir(self.store), [])

    def test_the_outputs_of_the_keyboard_are_not_replaced(self):
        cells = user_languages.encode({"KC_A": "ŧ"})
        data = user_lang_outputs.encode({0: (user_lang_outputs.UNICODE, None)}, {})
        other = user_lang_outputs.encode({0: (user_lang_outputs.UNICODE, "x")}, {})
        self.core.keeb.write_user_lang_outputs(0, data)
        user_lang_outputs.save("la-VA", cells, other)
        self.typing.move_stored_outputs()
        self.assertEqual(self.core.keeb.read_user_lang_outputs(0, len(data)), (True, data))


if __name__ == "__main__":
    unittest.main()
