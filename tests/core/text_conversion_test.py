"""core/text_conversion.py against the simulated keyboard."""
import logging
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from polyhost.core import text_conversion as tc
from polyhost.device.command_ids import TextConversion as T
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.mock_firmware import MockFirmware, MockHidHelper
from polyhost.device.overlay_cache import OverlayMRUCache
from polyhost.device.poly_kybd import PolyKybd
from polyhost.services.ime import packages
from polyhost.services.ime.picks import Picks
from polyhost.services.ime.pictures import split
from polyhost.settings import PolySettings


class Engine:
    """はし -> 12 candidates for は and はし, any other text -> one."""

    def __init__(self):
        self.asked = []

    def candidates(self, text, picked=lambda reading: ()):
        self.asked.append(text)
        if not text.startswith("は"):
            return [(len(text), f"<{text}>")]
        first = [(len(text), t) for t in picked(text)]
        return first + [(1 + i % min(len(text), 2), f"{text}{i}") for i in range(12)]


class Pictures:
    @staticmethod
    def image(text, size):
        rng = np.random.default_rng(sum(map(ord, text + size)))
        out = np.zeros((40, 72), dtype=np.uint8)
        out[8:24, 40:64] = rng.random((16, 24)) < 0.3
        return out

    def strips(self, text, size):
        return tuple(split(self.image(text, size)))


class Core:
    def __init__(self, protocol=62):
        self.fw = MockFirmware(protocol)
        self.keeb = PolyKybd(DeviceSettings(), PolySettings())
        self.keeb.hid = MockHidHelper(self.fw, DeviceSettings())
        self.keeb.protocol_version = protocol
        self.poly_settings = {tc.SETTING: True}
        self.safe_mode = self.paused = False
        self.connected = True
        self.log = logging.getLogger("test")
        self.events = []
        self.language = "jaJP"
        self._typing = mock.Mock(typed_language=lambda: self.language)

    def emit(self, *event):
        self.events.append(event)


class TextConversionTest(unittest.TestCase):
    def setUp(self):
        self.core, self.now = Core(), 0.0
        self.fw = self.core.fw
        self.cache = OverlayMRUCache(600)
        self.picks = Picks(None)
        self.conversion = tc.TextConversion(self.core, lambda: self.cache, self.picks,
                                            path="/nowhere", clock=lambda: self.now)
        self.conversion._engine, self.conversion._pictures = Engine(), Pictures()
        self.conversion.periodic = mock.Mock()

    def run_ticks(self, most=60):
        for n in range(most):
            self.conversion.tick()
            if self.conversion.periodic.interval_s:
                return n + 1
        self.fail("it never came to rest")

    def on_key(self, key, large=False):
        slot = self.fw.ime_list[5 if large else 4][key]
        if slot == T.NO_SLOT:
            return None
        bits = np.unpackbits(np.frombuffer(bytes(self.fw.sim.frame(slot)), dtype=np.uint8))
        return bits.reshape(40, 72)

    def check_keys(self, texts):
        self.assertEqual(self.fw.ime_list[1], len(texts))
        for i, text in enumerate(texts):
            np.testing.assert_array_equal(self.on_key(i), Pictures.image(text, "small"), text)
            np.testing.assert_array_equal(self.on_key(i, True), Pictures.image(text, "large"), text)

    def test_the_keys_show_the_candidates(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        self.assertEqual(self.fw.ime_list[:4], (self.fw.ime_serial, 10, 0, 2))
        self.check_keys([f"はし{i}" for i in range(10)])
        # Nothing changed: only the read.
        with mock.patch.object(self.core.keeb, "show_candidates") as show:
            self.run_ticks()
        show.assert_not_called()

    def test_space_types_the_first_one(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        self.fw.ime_ask(T.ASK_SPACE)
        self.conversion.tick()
        self.assertEqual((self.fw.ime_typed, self.fw.ime_waiting), ("はし0し", ""))
        self.assertEqual(self.picks.for_reading("は"), ())      # Space is no choice

    def test_space_before_the_first_list(self):
        self.fw.ime_type("")
        self.conversion.tick()
        self.fw.ime_type("か")
        self.fw.ime_ask(T.ASK_SPACE)
        self.conversion.tick()
        self.assertEqual(self.fw.ime_typed, "<か>")

    def test_a_pick_leaves_the_rest_and_is_learned(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        self.fw.ime_ask(T.ASK_PICK, 2)
        self.run_ticks()
        self.assertEqual((self.fw.ime_typed, self.fw.ime_waiting), ("はし2", "し"))
        self.assertEqual(self.picks.for_reading("は"), ("はし2",))
        self.check_keys(["<し>"])

    def test_pages(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        self.fw.ime_ask(T.ASK_PAGE_NEXT)
        self.run_ticks()
        self.assertEqual(self.fw.ime_list[1:4], (2, 1, 2))
        self.check_keys(["はし10", "はし11"])
        self.fw.ime_ask(T.ASK_PICK, 1)
        self.run_ticks()
        self.assertEqual(self.fw.ime_typed, "はし11")
        self.fw.ime_type("はし")
        self.run_ticks()
        self.fw.ime_ask(T.ASK_PAGE_PREV)          # from the first page to the last one
        self.run_ticks()
        self.assertEqual(self.fw.ime_list[2], 1)

    def test_one_page_for_one_press(self):
        """The request stays until the list is sent, which takes more than one read."""
        self.conversion._engine.candidates = lambda text, picked=None: [(1, f"{text}{i}") for i in range(30)]
        self.fw.ime_type("はし")
        self.run_ticks()
        for page in (1, 2, 0):
            self.fw.ime_ask(T.ASK_PAGE_NEXT)
            self.assertGreater(self.run_ticks(), 1 if page else 0)
            self.assertEqual(self.fw.ime_list[2:4], (page, 3))
            self.check_keys([f"はし{page * 10 + i}" for i in range(10)])

    def test_a_pick_from_an_older_list_types_nothing(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        old = self.fw.ime_list
        self.fw.ime_type("はしが")
        self.fw.ime_ask(T.ASK_PICK, 1)
        self.fw.ime_list = (old[0] + 9, *old[1:])
        self.conversion.tick()
        self.assertEqual((getattr(self.fw, "ime_typed", ""), self.fw.ime_waiting), ("", "はしが"))

    def test_the_pool_gets_no_more_than_the_limit(self):
        for i in range(40):
            self.fw.ime_type("は" + chr(0x3042 + i))
            self.run_ticks()
        self.check_keys([f"は{chr(0x3042 + 39)}{i}" for i in range(10)])
        self.assertLessEqual(len(self.conversion._there), tc.MAX_PICTURES)
        self.assertLessEqual(len(self.cache._cache), tc.MAX_PICTURES + 10)

    def test_a_picture_an_app_evicted_is_sent_again(self):
        self.cache = OverlayMRUCache(40)
        self.fw.ime_type("はし")
        self.run_ticks()
        with self.cache.batch():
            for k in range(40):
                slot, _hit = self.cache.get_or_allocate(("app.png", 0, k))[:2]
                self.fw.sim.store_image(slot, b"\xff" * 360)
        self.fw.ime_type("はし")
        self.run_ticks()
        # Every slot is the newest app's: the keys have no pictures, and it does not loop.
        self.assertIsNone(self.on_key(0))
        with self.cache.batch():
            self.cache.get_or_allocate(("other.png", 0, 0))
        self.run_ticks()
        self.check_keys([f"はし{i}" for i in range(10)])

    def test_a_refused_picture_does_not_loop(self):
        self.fw.ime_type("はし")
        with mock.patch.object(self.core.keeb, "send_conversion_pictures",
                               return_value=(False, "no")) as send:
            self.conversion.tick()
        self.assertEqual(send.call_count, 1)
        self.assertGreater(self.conversion.periodic.interval_s, 0)
        self.run_ticks()
        self.check_keys([f"はし{i}" for i in range(10)])

    def chinese(self, code, script):
        self.core.language, self.fw.ime_script = code, script
        self.core.poly_settings[tc.SETTING] = False          # only for kanji
        self.conversion._kind = tc.KINDS[code]
        self.fw.ime_type("")
        self.conversion.tick()                               # it converts from now on

    def test_chinese_needs_no_setting(self):
        self.chinese("zhTW", T.ZHUYIN)
        self.fw.ime_type("は")
        self.run_ticks()
        self.assertTrue(self.fw.ime_converts)
        self.check_keys([f"は{i}" for i in range(10)])
        self.fw.ime_ask(T.ASK_SPACE)
        self.conversion.tick()
        self.assertEqual((self.fw.ime_typed, self.fw.ime_waiting), ("は0", ""))

    def test_what_space_does_not_cover_waits_again_in_chinese(self):
        self.chinese("zhCN", T.PINYIN)
        self.fw.ime_type("はx")
        self.fw.ime_ask(T.ASK_SPACE)
        self.conversion.tick()
        self.assertEqual((self.fw.ime_typed, self.fw.ime_waiting), ("はx0", "x"))

    def test_a_digit_before_the_list(self):
        for code, script, typed in (("zhCN", T.PINYIN, "は2"), ("zhHK", T.CANGJIE, "は2"), ("zhTW", T.ZHUYIN, "")):
            self.setUp()
            self.chinese(code, script)
            self.fw.ime_type("は")
            self.fw.ime_ask(T.ASK_PICK, 2)
            self.conversion.tick()
            self.assertEqual(getattr(self.fw, "ime_typed", ""), typed, code)

    def test_letters_typed_after_the_list_go_with_the_word(self):
        found = {"nih": [(3, "你好"), (3, "你会")], "nihao": [(5, "你好"), (2, "你")]}
        for arg, typed, rest in ((0, "你好", ""), (1, "你会", "ao")):
            self.setUp()
            self.chinese("zhCN", T.PINYIN)
            self.conversion._engine.candidates = lambda text, picked=None: found[text]
            self.fw.ime_type("nih")
            self.conversion.tick()
            self.run_ticks()
            self.fw.ime_type("nihao")
            self.fw.ime_ask(T.ASK_PICK, arg)
            self.conversion.tick()
            self.assertEqual((self.fw.ime_typed, self.fw.ime_waiting), (typed, rest))

    def test_an_apostrophe_at_the_end_is_not_learned(self):
        self.chinese("zhCN", T.PINYIN)
        self.conversion._engine.candidates = lambda text, picked=None: [(3, "西")]
        self.fw.ime_type("xi'an")
        self.fw.ime_ask(T.ASK_PICK, 0)
        self.conversion.tick()
        self.assertEqual(self.picks.for_reading("xi"), ("西",))

    def test_another_kind_loads_its_own_files(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        self.chinese("zhCN", T.PINYIN)
        self.conversion._kind = tc.KINDS["jaJP"]
        with mock.patch.object(tc.TextConversion, "_load") as load:
            self.conversion.tick()
        self.assertEqual(load.call_args.args[0], tc.KINDS["zhCN"])
        self.assertFalse(self.fw.ime_converts)
        self.assertIsNone(self.conversion._engine)

    def test_another_language_ends_it_at_once(self):
        self.fw.ime_type("はし")
        self.run_ticks()
        self.assertTrue(self.fw.ime_converts)
        self.core.language = None
        self.conversion.tick()
        self.assertFalse(self.fw.ime_converts)
        self.assertEqual(self.conversion.periodic.interval_s, tc.OFF_S)
        with mock.patch.object(self.core.keeb, "read_text_conversion") as read:
            self.conversion.tick()
        read.assert_not_called()

    def test_older_firmware_and_the_setting_off_send_nothing(self):
        for change in (lambda: setattr(self.core.keeb, "protocol_version", 61),
                       lambda: self.core.poly_settings.update({tc.SETTING: False})):
            self.setUp()
            change()
            with mock.patch.object(self.core.keeb, "read_text_conversion") as read:
                self.conversion.tick()
            read.assert_not_called()

    def test_the_text_is_in_no_log_line(self):
        with self.assertLogs(level=logging.DEBUG) as logs:
            logging.getLogger("test").debug("start")
            self.fw.ime_type("はし")
            self.run_ticks()
            self.fw.ime_ask(T.ASK_PICK, 0)
            self.run_ticks()
        self.assertFalse([line for line in logs.output if "は" in line or "し" in line])


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.core, self.now = Core(), 0.0
        self.conversion = tc.TextConversion(self.core, lambda: None, Picks(None),
                                            path=tempfile.gettempdir() + "/no-such-dictionary",
                                            clock=lambda: self.now)

    def wait(self):
        end = time.monotonic() + 10
        while self.conversion._thread is not None and time.monotonic() < end:
            time.sleep(0.005)
        self.assertIsNone(self.conversion._thread)

    def test_a_failed_download_is_reported_once_and_tried_again_later(self):
        with mock.patch.dict("sys.modules", {"MeCab": mock.Mock()}), \
                mock.patch.object(packages, "install", side_effect=OSError("no net")) as install:
            self.conversion.tick()
            self.wait()
            self.conversion.tick()
            self.wait()
            self.assertEqual((install.call_count, len(self.core.events)), (1, 1))
            self.assertEqual(self.conversion.status()["state"], tc.FAILED)
            self.conversion.settings_changed()
            self.wait()
            self.assertEqual(install.call_count, 2)

    def test_a_failed_kanji_download_does_not_hold_up_chinese(self):
        with mock.patch.dict("sys.modules", {"MeCab": mock.Mock()}), \
                mock.patch.object(packages, "install", side_effect=OSError("no net")) as install:
            self.conversion.tick()
            self.wait()
            self.core.language = "zhCN"
            self.conversion.tick()
            self.wait()
        self.assertEqual([c.args[1] for c in install.call_args_list], [packages.JAPANESE, packages.CHINESE])

    def test_another_setting_does_not_unload_chinese(self):
        self.core.language = "zhCN"
        self.conversion._kind, self.conversion._engine = tc.KINDS["zhCN"], mock.Mock()
        with mock.patch.object(tc.TextConversion, "_load") as load:
            self.conversion.settings_changed()
        load.assert_not_called()
        self.assertIsNotNone(self.conversion._engine)

    def test_without_the_mecab_package_nothing_is_downloaded(self):
        with mock.patch.dict("sys.modules", {"MeCab": None}), \
                mock.patch.object(packages, "install") as install:
            self.conversion.settings_changed()
            self.wait()
        install.assert_not_called()
        self.assertEqual(self.conversion.state, tc.FAILED)

    def test_turning_it_off_cancels_the_download(self):
        def install(_path, _packages, progress, cancel):
            progress(50, 100)
            cancel.wait(10)
            raise packages.DownloadCancelled()
        with mock.patch.dict("sys.modules", {"MeCab": mock.Mock()}), \
                mock.patch.object(packages, "install", side_effect=install):
            self.conversion.settings_changed()
            self.core.poly_settings[tc.SETTING] = False
            self.conversion.settings_changed()
            self.wait()
        self.assertEqual((self.conversion.state, self.core.events), (tc.OFF, []))


if __name__ == "__main__":
    unittest.main()
