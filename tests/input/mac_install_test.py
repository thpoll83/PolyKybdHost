"""input/mac_install.py. The files are tested on every system; MacTest installs a layout on
a real Mac and reads back what macOS makes of it. It runs in CI only: it writes to the user's
Library folder."""
import ctypes
import os
import plistlib
import sys
import tempfile
import unittest
import unittest.mock as mock

from polyhost.input import mac_install, macos_input_source as tis
from polyhost.input.input_helper import InputHelper
from polyhost.input.macos_helper import MacOSInputHelper
from polyhost.services import mac_layout
from polyhost.services.mac_layout import MacLayoutError

LA = {"KC_Q": {"normal": "ŧ", "altgr": "@", "output": "legend"},
      "KC_A": {"normal": "\u0915\u094d", "output": "legend"},
      "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}}}


class FilesTest(unittest.TestCase):

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.folder = os.path.join(home.name, "Keyboard Layouts")
        self.sources = {}                # id -> enabled
        self.calls = []
        for target, name, new in (
                (mac_install, "folder", lambda: self.folder), (tis, "bridge_error", lambda: None),
                (tis, "register_input_source", self._register),
                (tis, "enable_input_source", self._enable),
                (tis, "disable_input_source", lambda i: (self.calls.append("disable"), (True, None))[1]),
                (tis, "list_input_sources", self._list), (mac_install, "read_layout", lambda _i: None)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.confirm = False             # does macOS enable the layout at once?

    def _register(self, path):
        with open(os.path.join(path, "Contents", "Info.plist"), "rb") as f:
            info = plistlib.load(f)
        self.sources.setdefault(
            f"{info['CFBundleIdentifier']}.keylayout.{info['CFBundleName'].replace(' ', '')}", False)

    def _enable(self, source_id):
        self.calls.append("enable")
        self.sources[source_id] = self.confirm
        return True, None

    def _list(self, every=False):
        return [{"id": i, "name": i, "languages": ["la"], "selectable": True}
                for i, on in self.sources.items() if on or every], None

    def test_install_update_and_remove(self):
        layout = mac_install.generate("la-VA", LA)
        self.assertEqual(mac_install.install(layout), mac_install._CONFIRM)
        self.assertEqual(mac_install.installed("la-VA"), layout.text)
        self.assertEqual(mac_install.installed_tags(), ["la-VA"])
        self.assertIsNone(mac_install.find_source("la-VA"))
        self.confirm = True              # the user clicked OK
        self.assertEqual(mac_install.install(layout), "")
        newer = mac_install.generate("la-VA", LA | {"KC_W": {"normal": "ə", "output": "legend"}})
        self.assertEqual(mac_install.install(newer), "")
        self.assertEqual(mac_install.installed("la-VA"), newer.text)
        self.assertEqual(self.calls, ["enable", "enable"])          # not for the update
        self.assertEqual(os.listdir(self.folder), ["polykybd-la-va.bundle"])
        mac_install.remove("la-VA")
        self.assertEqual((os.listdir(self.folder), self.calls[-1]), ([], "disable"))
        self.assertEqual(mac_install.installed_tags(), [])
        mac_install.remove("la-VA")      # nothing left to remove

    def test_a_failed_update_keeps_the_old_layout(self):
        layout = mac_install.generate("la-VA", LA)
        mac_install.install(layout)
        with mock.patch.object(mac_install, "write_bundle", side_effect=OSError("full")), \
                self.assertRaisesRegex(MacLayoutError, "full"):
            mac_install.install(layout)
        self.assertEqual(mac_install.installed("la-VA"), layout.text)

    def test_the_helper_installs_and_selects(self):
        helper = MacOSInputHelper()
        self.assertTrue(helper.can_install("tt", "RU"))
        self.assertFalse(helper.can_install("de", "DE"))
        self.assertFalse(helper.can_install("am", "ET"))         # Geez - QWERTY
        self.assertFalse(helper.can_install("zh", "TW"))
        self.assertEqual(helper.install_layout("tt", "RU"), mac_install._CONFIRM)
        self.assertFalse(helper.set_generated_language("tt", "RU")[0])      # not confirmed yet
        self.confirm = True
        self.assertEqual(helper.install_layout("tt", "RU"), "")
        with mock.patch.object(tis, "select_input_source", return_value=(True, None)) as select:
            self.assertEqual(helper.set_generated_language("tt", "RU"), (True, "builtin-tt-RU"))
            select.assert_called_once_with(
                "org.polykybd.keyboardlayout.builtin-tt-ru.keylayout.PolyKybdtt-RU(built-in)")
            # Our layouts are not taken for the ones of the system.
            self.assertFalse(helper.set_language("la", "VA")[0])
            select.assert_called_once()
        self.assertFalse(InputHelper().can_install("tt", "RU"))


@unittest.skipUnless(sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS"),
                     "writes to ~/Library: only on a runner")
class MacTest(unittest.TestCase):

    def test_macos_loads_the_layout_and_types_it(self):
        tag = "la-VA"
        layout = mac_install.generate(tag, LA)
        self.addCleanup(mac_install.remove, tag)
        self.assertIn(mac_install.install(layout), ("", mac_install._CONFIRM))
        source = mac_install.find_source(tag, every=True)
        self.assertIsNotNone(source)
        # macOS shortens the tag: Latin is "la" when the region is its usual one.
        self.assertEqual((source["name"], source["languages"][0][:2]), (layout.name, "la"))
        cf, carbon = tis._load()

        def check(src):
            data = cf.CFDataGetBytePtr(ctypes.c_void_p(
                tis._prop(carbon, src, "kTISPropertyUnicodeKeyLayoutData")))

            def press(*keys):
                dead, text = ctypes.c_uint32(0), ""
                for code, mods in keys:
                    n, out = ctypes.c_ulong(0), (ctypes.c_uint16 * 8)()
                    self.assertEqual(carbon.UCKeyTranslate(
                        data, code, 0, mods, carbon.LMGetKbdType(), 0, ctypes.byref(dead), 8,
                        ctypes.byref(n), out), 0)
                    text += bytes(out)[:n.value * 2].decode("utf-16-le")
                return text
            for (code, level), want in layout.expected.items():
                if isinstance(want, str):
                    with self.subTest(code=code, level=level):
                        self.assertEqual(press((code, (0, 2, 4, 8, 10)[level])), want)
            for keys, want in (
                    (((39, 0), (14, 0)), "é"), (((39, 0), (49, 0)), "´"),
                    (((39, 0), (39, 0)), "´´"), (((39, 0), (12, 0)), "´ŧ"),
                    (((8, 0x10),), "\x03"),                          # Control+C
                    (((12, 1),), "q"), (((36, 0),), "\r")):          # Command+Q, Return
                with self.subTest(keys=keys):
                    self.assertEqual(press(*keys), want)
        mac_install.read_layout(source["id"])                        # sets the signatures
        tis.with_source(source["id"], check)

    def test_the_base_layout_is_read(self):
        us, german = (mac_install.read_layout("com.apple.keylayout." + n) for n in ("US", "German"))
        self.assertEqual(us[12][:2], ("q", "Q"))
        self.assertEqual(german[16][:2], ("z", "Z"))
        self.assertEqual(german[37][3], "@")


if __name__ == "__main__":
    unittest.main()
