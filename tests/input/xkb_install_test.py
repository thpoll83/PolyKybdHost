"""User languages as Linux keyboard layouts: services/xkb_layout.py and
input/xkb_install.py. Typing in a real GNOME Shell and KWin is tested by hand
(polykybd-claude docs/investigations/cldr-keyboard/proto/route_b_linux)."""
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock
import xml.etree.ElementTree as ET

from polyhost.input import layout_installer, xkb_install
from polyhost.input.input_helper import NEEDS_LOGIN
from polyhost.input.os_layouts import LayoutError
from polyhost.services import xkb_layout
from polyhost.services.xkb_layout import ALTGR, CAPS, SHIFT, Keymap, XkbError

try:
    Keymap("us").close()
    _HAS_XKB = True
except XkbError:
    _HAS_XKB = False

Q, W, E, Y, S, ONE, QUOTE = 16, 17, 18, 21, 31, 2, 40

_USER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xkbConfigRegistry SYSTEM "xkb.dtd">
<xkbConfigRegistry version="1.1">
  <!-- mine -->
  <layoutList>
    <layout>
      <configItem><name>bepo</name><description>Bépo</description></configItem>
      <variantList><variant><configItem><name>polykybd_la_va</name></configItem></variant></variantList>
    </layout>
  </layoutList>
</xkbConfigRegistry>
"""


@unittest.skipUnless(_HAS_XKB, "needs libxkbcommon and the xkeyboard-config layouts")
class XkbLayoutTest(unittest.TestCase):

    def _typed(self, keys, tag="la-VA", override=False):
        """(what each asked key types as keysym names, the layout), read back from the
        loaded file."""
        layout = xkb_layout.generate(tag, keys, override)
        xkb_layout.verify(layout)
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "symbols"))
            with open(os.path.join(d, "symbols", layout.name), "w", encoding="utf-8") as f:
                f.write(layout.text)
            keymap = Keymap(layout.name, d)
            self.addCleanup(keymap.close)

        def names(code, mods=0):
            return [xkb_layout._sym_name(s) for s in keymap.syms(code, mods)]
        return names, layout

    def test_legends_type_and_other_keys_stay_us(self):
        names, layout = self._typed({"KC_Q": {"normal": "ŧ", "altgr": "@", "output": "legend"},
                                     "KC_E": "x"})
        self.assertEqual([names(Q), names(Q, SHIFT), names(Q, ALTGR)],
                         [["tslash"], ["Tslash"], ["at"]])
        self.assertEqual(names(E), ["e"])            # a legend without an output
        self.assertEqual((names(W), names(W, CAPS)), (["w"], ["W"]))
        self.assertEqual((layout.name, layout.base, layout.skipped), ("polykybd_la_va", "us", []))
        self.assertEqual(xkb_layout.tag_of(layout.text), "la-VA")

    def test_shift_altgr(self):
        names, layout = self._typed({
            "KC_Q": {"shift_altgr": "Ŧ", "output": "legend"},
            "KC_W": {"output": {"shift_altgr": {"unicode": "क्"}}}})
        self.assertEqual((names(Q), names(Q, ALTGR), names(Q, ALTGR | SHIFT)),
                         (["q"], [], ["Tslash"]))
        self.assertEqual(layout.skipped, [("KC_W", "shift_altgr", xkb_layout.SEVERAL_CHARACTERS)])

    def test_caps_lock_follows_the_legend(self):
        out = {"output": "legend"}
        names, _ = self._typed({"KC_Q": {"normal": "ŧ", **out},
                                "KC_W": {"normal": "ə", "shift": "Ə", "caps": "ə", **out},
                                "KC_1": {"output": {"altgr": {"unicode": "¡"}}}})
        self.assertEqual((names(Q, CAPS), names(Q, CAPS | SHIFT)), (["Tslash"], ["tslash"]))
        self.assertEqual((names(W, CAPS), names(W, CAPS | SHIFT)), (["schwa"], ["SCHWA"]))
        # Only AltGr changed: Caps Lock types what the base layout types.
        self.assertEqual((names(ONE, CAPS), names(ONE, ALTGR)), (["1"], ["exclamdown"]))

    def test_dead_keys_remaps_and_composed_letters(self):
        names, _ = self._typed({
            "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}},
            "KC_Y": {"normal": "z", "output": {"normal": {"remap": "KC_Z"},
                                                 "shift": {"remap": "KC_1", "mods": ["shift"]}}},
            "KC_E": {"normal": "é", "output": {"normal": {"unicode": "e\u0301"}}}})
        self.assertEqual(names(QUOTE), ["dead_acute"])
        self.assertEqual((names(Y), names(Y, SHIFT)), (["z"], ["exclam"]))
        self.assertEqual(names(E), ["eacute"])

    def test_what_xkb_cannot_type_is_named_and_types_nothing(self):
        names, layout = self._typed({
            "KC_S": {"normal": "क्", "output": "legend"},
            "KC_Q": {"normal": "x", "output": {"normal": {"dead": "\u035C"}}},
            "KC_E": {"normal": "x", "output": {"normal": {"remap": "KC_A", "mods": ["altgr"]}}},
            "KC_BACKSLASH": {"normal": "ŧ", "output": "legend"},
            "KC_NONUS_HASH": {"normal": "ŋ", "output": "legend"}})
        self.assertEqual((names(S), names(S, SHIFT)), ([], ["S"]))
        self.assertEqual(sorted(layout.skipped), sorted([
            ("KC_S", "normal", xkb_layout.SEVERAL_CHARACTERS),
            ("KC_Q", "normal", xkb_layout.NO_DEAD_KEY),
            ("KC_E", "normal", xkb_layout.NOTHING_THERE),
            ("KC_NONUS_HASH", "normal", xkb_layout.SAME_KEY),
            ("KC_NONUS_HASH", "shift", xkb_layout.SAME_KEY)]))

    def test_an_override_keeps_the_layout_of_its_language(self):
        keys = {"KC_Q": {"normal": "ŧ", "output": "legend"}}
        names, layout = self._typed(keys, "de-DE", True)
        self.assertEqual((layout.base, names(Y), names(E, ALTGR)), ("de", ["z"], ["EuroSign"]))
        self.assertEqual(xkb_layout.generate("tt-RU", keys, True).base, "ru(tt)")
        self.assertEqual(xkb_layout.generate("de-DE", keys, False).base, "us")

    def test_verify_finds_a_wrong_file(self):
        layout = xkb_layout.generate("la-VA", {"KC_Q": {"normal": "ŧ", "output": "legend"}})
        layout.text = layout.text.replace("tslash", "eng", 1)
        with self.assertRaisesRegex(XkbError, "types"):
            xkb_layout.verify(layout)
        layout.text = layout.text.replace("};", "")
        with self.assertRaisesRegex(XkbError, "does not load"):
            xkb_layout.verify(layout)

    def test_the_users_own_name_is_in_the_file(self):
        keys = {"KC_Q": {"normal": "ŧ", "output": "legend"}}
        plain = xkb_layout.generate("la-VA", keys)
        named = xkb_layout.generate("la-VA", keys, title="My\nLatin */ \\")
        xkb_layout.verify(named)
        self.assertEqual((xkb_layout.title_of(plain.text), xkb_layout.title_of(named.text)),
                         ("", "My Latin */ \\"))
        self.assertEqual((named.name, xkb_layout.tag_of(named.text)), (plain.name, "la-VA"))

    def test_a_language_without_outputs_has_no_layout(self):
        with self.assertRaisesRegex(XkbError, "no key has an output"):
            xkb_layout.generate("la-VA", {"KC_Q": "q"})


class RulesFileTest(unittest.TestCase):

    def test_only_our_entry_is_added_and_removed(self):
        text = xkb_install.rules_with(_USER_XML, "polykybd_la_va", "la-VA")
        self.assertEqual(xkb_install._layout_names(text), ["bepo", "polykybd_la_va"])
        again = xkb_install.rules_with(text, "polykybd_la_va", "la-VA")
        self.assertEqual(again, text)             # one entry, with its first time
        two = xkb_install.rules_with(text, "polykybd_haw_us", "haw-US")
        self.assertIn("<iso639Id>haw</iso639Id>", two)
        self.assertEqual(xkb_install.rules_without(two, "polykybd_haw_us"), text)
        self.assertEqual(xkb_install.rules_without(text, "polykybd_la_va"), _USER_XML)

    def test_the_users_own_name(self):
        text = xkb_install.rules_with(_USER_XML, "polykybd_la_va", "la-VA", "A <b> & c")
        self.assertIn("<description>A &lt;b&gt; &amp; c</description>", text)
        self.assertIn("PolyKybd la-VA", xkb_install.rules_with(text, "polykybd_la_va", "la-VA"))

    def test_files_without_a_layout_list(self):
        for body in ("<layoutList/>", "", "<optionList/>"):
            text = f'<xkbConfigRegistry version="1.1">{body}</xkbConfigRegistry>'
            out = xkb_install.rules_with(text, "polykybd_la_va", "la-VA")
            self.assertEqual(xkb_install._layout_names(out), ["polykybd_la_va"])
            self.assertIsNotNone(ET.fromstring(out))

    def test_a_damaged_file_is_left_alone(self):
        for text in ("<xkbConfigRegistry>", "<other/>"):
            with self.assertRaises(XkbError):
                xkb_install.rules_with(text, "polykybd_la_va", "la-VA")


class _Desktop(unittest.TestCase):
    """A temporary ~/.config and a recorded command line."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.calls, self.answers = tmp.name, [], {}
        self.start = 0.0
        env = {"XDG_CONFIG_HOME": tmp.name, "XDG_SESSION_TYPE": "wayland",
               "XDG_CURRENT_DESKTOP": self.DESKTOP}
        for patch in (mock.patch.dict(os.environ, env),
                      mock.patch.object(xkb_install, "_run", self._run),
                      mock.patch.object(xkb_install, "_session_start", lambda _p: self.start),
                      mock.patch.object(xkb_install.time, "sleep")):
            patch.start()
            self.addCleanup(patch.stop)

    def _run(self, *args):
        self.calls.append(args)
        return self.answers.get(args[:2], "")

    def _file(self, *parts):
        path = os.path.join(self.home, *parts)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as f:
            return f.read()

    def _layout(self):
        layout = xkb_layout.Layout("polykybd_la_va", "la-VA", "us", "// x\n")
        for name in ("verify", "Keymap"):
            patch = mock.patch.object(xkb_layout, name)
            patch.start()
            self.addCleanup(patch.stop)
        return layout


class GnomeInstallTest(_Desktop):
    DESKTOP = "ubuntu:GNOME"

    def _sources(self, text):
        self.answers["gsettings", "get"] = text

    def _set(self):
        return [c[-1] for c in self.calls if c[:2] == ("gsettings", "set")]

    def test_install_and_remove(self):
        self._sources("[('xkb', 'us'), ('ibus', 'anthy')]\n")
        self.assertEqual(xkb_install.install(self._layout()), "")
        self.assertEqual(self._file("xkb", "symbols", "polykybd_la_va"), "// x\n")
        self.assertEqual(xkb_install.installed("la-VA"), "// x\n")
        self.assertEqual(self._set(), ["[('xkb', 'us'), ('ibus', 'anthy'), ('xkb', 'polykybd_la_va')]"])
        self._sources("[('xkb', 'us'), ('xkb', 'polykybd_la_va')]\n")
        xkb_install.remove("la-VA")
        self.assertEqual(self._set()[-1], "[('xkb', 'us')]")
        self.assertIsNone(self._file("xkb", "symbols", "polykybd_la_va"))
        self.assertIsNone(self._file("xkb", "rules", "evdev.xml"))

    def test_installed_tags(self):
        self.assertEqual(xkb_install.installed_tags(), [])
        folder = os.path.join(self.home, "xkb", "symbols")
        os.makedirs(folder)
        for name, text in (("polykybd_la_va", "// la-VA: written by PolyKybdHost, x\n"),
                           ("polykybd_haw_us", "// haw-US: written by PolyKybdHost, x\n"),
                           ("polykybd_copy", "// la-VA: written by PolyKybdHost, x\n"),
                           ("polykybd_mine", "// my own\n"), ("bepo", "")):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write(text)
        self.assertEqual(xkb_install.installed_tags(), ["haw-US", "la-VA"])

    def test_an_update_leaves_and_enters_the_list(self):
        """The shell keeps the old file while the layout stays in its list."""
        lists = iter(["[('xkb', 'polykybd_la_va'), ('xkb', 'us')]", "[('xkb', 'us')]"])

        def run(*args):
            self.calls.append(args)
            return next(lists) if args[:2] == ("gsettings", "get") else ""
        with mock.patch.object(xkb_install, "_run", run):
            xkb_install.install(self._layout())
        self.assertEqual(self._set(), ["[('xkb', 'us')]", "[('xkb', 'polykybd_la_va'), ('xkb', 'us')]"])

    def test_an_update_keeps_a_change_made_during_the_wait(self):
        lists = iter(["[('xkb', 'us'), ('xkb', 'polykybd_la_va')]",
                      "[('xkb', 'us'), ('xkb', 'fr')]"])

        def run(*args):
            self.calls.append(args)
            return next(lists) if args[:2] == ("gsettings", "get") else ""
        with mock.patch.object(xkb_install, "_run", run):
            xkb_install.install(self._layout())
        self.assertEqual(self._set()[-1],
                         "[('xkb', 'us'), ('xkb', 'polykybd_la_va'), ('xkb', 'fr')]")

    def test_an_update_of_the_only_source(self):
        lists = iter(["[('xkb', 'polykybd_la_va')]", "[('xkb', 'us')]"])

        def run(*args):
            self.calls.append(args)
            return next(lists) if args[:2] == ("gsettings", "get") else ""
        with mock.patch.object(xkb_install, "_run", run):
            xkb_install.install(self._layout())
        self.assertEqual(self._set(), ["[('xkb', 'us')]", "[('xkb', 'polykybd_la_va')]"])

    def test_a_failed_removal_keeps_the_files(self):
        self._sources("[('xkb', 'us')]")
        xkb_install.install(self._layout())
        with mock.patch.object(xkb_install, "_run", side_effect=FileNotFoundError("gsettings")), \
                self.assertRaisesRegex(XkbError, "remove the layout polykybd_la_va"):
            xkb_install.remove("la-VA")
        self.assertIsNotNone(self._file("xkb", "symbols", "polykybd_la_va"))
        self.assertIn("polykybd_la_va", self._file("xkb", "rules", "evdev.xml"))

    def test_an_empty_list_keeps_the_system_layout(self):
        self._sources("@a(ss) []")
        self.answers["localectl", "status"] = (
            "System Locale: LANG=C\n    X11 Layout: de,ru\n   X11 Variant: nodeadkeys,\n")
        xkb_install.install(self._layout())
        self.assertEqual(self._set(),
                         ["[('xkb', 'de+nodeadkeys'), ('xkb', 'ru'), ('xkb', 'polykybd_la_va')]"])

    def test_a_new_layout_needs_a_login_and_an_update_does_not(self):
        self._sources("[('xkb', 'us')]")
        with mock.patch.object(xkb_install.time, "time", return_value=1000):
            xkb_install.install(self._layout())
        self.start = 900
        self.assertTrue(xkb_install.needs_login("la-VA"))
        self.start = 1100
        self.assertFalse(xkb_install.needs_login("la-VA"))
        with mock.patch.object(xkb_install.time, "time", return_value=2000):
            xkb_install.install(self._layout())
        self.assertFalse(xkb_install.needs_login("la-VA"))
        self.start = None
        self.assertTrue(xkb_install.needs_login("la-VA"))

    def test_a_failed_list_change_says_what_to_do(self):
        with mock.patch.object(xkb_install, "_run", side_effect=FileNotFoundError("gsettings")):
            todo = xkb_install.install(self._layout())
        self.assertIn("polykybd_la_va", todo)
        self.assertIsNotNone(self._file("xkb", "symbols", "polykybd_la_va"))

    def test_nothing_is_left_when_the_installed_file_does_not_load(self):
        layout = self._layout()
        xkb_layout.Keymap.side_effect = XkbError("no")
        with self.assertRaises(XkbError):
            xkb_install.install(layout)
        self.assertIsNone(self._file("xkb", "symbols", "polykybd_la_va"))
        self.assertIsNone(self._file("xkb", "rules", "evdev.xml"))
        self.assertEqual(self.calls, [])

    @unittest.skipUnless(_HAS_XKB, "needs libxkbcommon and the xkeyboard-config layouts")
    def test_a_built_in_language_has_its_own_layout(self):
        from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
        helper = LinuxGnomeInputHelper()
        self.assertFalse(helper.can_install("ne", "NP"))         # the system has one, as for
        real = helper.os_layout                                  # every built-in language
        helper.os_layout = lambda lang, country: None if lang == "ne" else real(lang, country)
        self.assertTrue(helper.can_install("ne", "NP"))
        self.assertFalse(helper.can_install("de", "DE"))         # the system has one
        self.assertFalse(helper.can_install("ja", "JP"))         # needs an input method
        self.assertFalse(helper.layout_installed("ne", "NP"))
        self.assertFalse(helper.set_generated_language("ne", "NP")[0])
        self._sources("[('xkb', 'us')]")
        with mock.patch.object(layout_installer, "still_allowed", lambda: False), \
                self.assertRaisesRegex(LayoutError, "turned off"):
            helper.install_layout("ne", "NP")
        self.assertEqual(helper.install_layout("ne", "NP"), NEEDS_LOGIN)
        self.assertTrue(helper.layout_installed("ne", "NP"))
        self.assertEqual(xkb_install.installed_tags(), ["builtin-ne-NP"])
        self.assertIsNone(xkb_install.installed("ne-NP"))        # a user language of that tag
        with mock.patch.object(helper, "set_user_language", return_value=(True, "x")) as switch:
            self.assertEqual(helper.set_generated_language("ne", "NP"), (True, "x"))
        switch.assert_called_once_with("builtin-ne-NP")
        self.assertIn("PolyKybd ne-NP (built-in)", self._file("xkb", "rules", "evdev.xml"))
        xkb_install.remove("builtin-ne-NP")
        self.assertEqual(xkb_install.installed_tags(), [])
        with mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}):
            self.assertFalse(helper.can_install("ne", "NP"))
            with self.assertRaises(LayoutError):
                helper.install_layout("ne", "NP")

    def test_x11_is_refused(self):
        with mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}), \
                self.assertRaisesRegex(XkbError, "Wayland"):
            xkb_install.install(self._layout())
        self.assertEqual(os.listdir(self.home), [])

    def test_a_system_layout_is_added_once(self):
        self._sources("[('xkb', 'us')]")
        xkb_install.turn_on("ru+tt")
        self._sources("[('xkb', 'us'), ('xkb', 'ru+tt')]")
        xkb_install.turn_on("ru+tt")
        self.assertEqual(self._set(), ["[('xkb', 'us'), ('xkb', 'ru+tt')]"])
        self.assertEqual(os.listdir(self.home), [])          # nothing is installed
        with mock.patch.object(xkb_install, "_run", side_effect=FileNotFoundError("gsettings")), \
                self.assertRaisesRegex(LayoutError, "gsettings"):
            xkb_install.turn_on("de")

    def test_the_switch_finds_a_layout_that_was_just_turned_on(self):
        """GNOME writes the MRU list only on a switch, so the new source is not in it."""
        from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
        helper = LinuxGnomeInputHelper()
        out = mock.Mock(stdout=b"[('xkb', 'us'), ('xkb', 'ru+tt')]\n")
        with mock.patch.object(helper, "_read_sources", return_value=["us"]), \
                mock.patch("polyhost.input.linux_gnome_helper.subprocess.run", return_value=out), \
                mock.patch.object(helper, "_select_source", return_value=(True, "x")) as select:
            self.assertEqual(helper.set_language("tt", "RU"), (True, "x"))
        select.assert_called_once_with("ru+tt", ["us", "ru+tt"])

    def test_the_switch_counts_a_source_that_was_never_used(self):
        from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
        helper = LinuxGnomeInputHelper()
        out = mock.Mock(stdout=b"[('xkb', 'us'), ('xkb', 'de'), ('xkb', 'polykybd_la_va')]\n")
        with mock.patch.object(helper, "_read_sources", return_value=["de", "fr", "us"]), \
                mock.patch("polyhost.input.linux_gnome_helper.subprocess.run", return_value=out), \
                mock.patch.object(helper, "_select_source", return_value=(True, "x")) as select, \
                mock.patch("polyhost.input.linux_gnome_helper.needs_login", return_value=False) as need:
            self.assertEqual(helper.set_user_language("la-VA"), (True, "x"))
            select.assert_called_once_with("polykybd_la_va", ["de", "us", "polykybd_la_va"])
            self.assertFalse(helper.set_user_language("haw-US")[0])
            need.return_value = True
            self.assertEqual(helper.set_user_language("la-VA"), (False, NEEDS_LOGIN))
            select.assert_called_once()


class PlasmaInstallTest(_Desktop):
    DESKTOP = "KDE"
    RC = ("[Layout]\nDisplayNames=,\nLayoutList=us,de\nOptions=caps:none\nUse=true\n"
          "VariantList=,nodeadkeys\n\n[Other]\nx=1\n")

    def _rc(self, text):
        with open(os.path.join(self.home, "kxkbrc"), "w", encoding="utf-8") as f:
            f.write(text)

    def _reloads(self):
        return sum(c[0] == "dbus-send" for c in self.calls)

    def test_install_and_remove_keep_the_other_settings(self):
        self._rc(self.RC)
        os.mkdir(os.path.join(self.home, "xkb"))
        self.start = os.stat(os.path.join(self.home, "xkb")).st_mtime + 100
        self.assertEqual(xkb_install.install(self._layout()), "")
        _, values = xkb_install.Plasma()._read()
        self.assertEqual((values["LayoutList"], values["VariantList"], values["Options"]),
                         ("us,de,polykybd_la_va", ",nodeadkeys,", "caps:none"))
        self.assertIn("[Other]\nx=1\n", self._file("kxkbrc"))
        self.assertEqual(self._reloads(), 1)
        self.assertFalse(xkb_install.needs_login("la-VA"))
        xkb_install.remove("la-VA")
        _, values = xkb_install.Plasma()._read()
        self.assertEqual((values["LayoutList"], values["VariantList"]), ("us,de", ",nodeadkeys"))

    def test_a_second_try_of_a_removal_sends_the_signal_again(self):
        """The first one wrote kxkbrc, and KWin did not hear of it."""
        self._rc(self.RC)
        os.mkdir(os.path.join(self.home, "xkb"))
        self.start = os.stat(os.path.join(self.home, "xkb")).st_mtime + 100
        xkb_install.install(self._layout())
        with mock.patch.object(xkb_install, "_run", side_effect=OSError("no bus")), \
                self.assertRaises(XkbError):
            xkb_install.remove("la-VA")
        self.assertIsNotNone(self._file("xkb", "symbols", "polykybd_la_va"))
        self.assertEqual(self._reloads(), 1)
        xkb_install.remove("la-VA")
        self.assertEqual(self._reloads(), 2)
        self.assertIsNone(self._file("xkb", "symbols", "polykybd_la_va"))

    def test_no_reload_before_kwin_can_find_the_folder(self):
        """KWin without the folder in its search path loses every layout on a reload."""
        self._rc(self.RC)
        self.start = 1.0
        self.assertEqual(xkb_install.install(self._layout()), "")
        self.assertEqual(self._reloads(), 0)
        self.assertTrue(xkb_install.needs_login("la-VA"))

    def test_without_kxkbrc_us_stays_first(self):
        xkb_install.install(self._layout())
        self.assertIn("LayoutList=us,polykybd_la_va\n", self._file("kxkbrc"))

    def test_a_fifth_layout_is_not_added(self):
        rc = "[Layout]\nLayoutList=us,de,fr,it\n"
        self._rc(rc)
        self.assertIn("at most 4", xkb_install.install(self._layout()))
        self.assertEqual(self._file("kxkbrc"), rc)

    def test_a_system_layout_is_added_and_loaded(self):
        self._rc(self.RC)
        xkb_install.turn_on("ru+tt")
        _, values = xkb_install.Plasma()._read()
        self.assertEqual((values["LayoutList"], values["VariantList"]), ("us,de,ru", ",nodeadkeys,tt"))
        self.assertEqual(self._reloads(), 1)
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        helper = LinuxPlasmaHelper()
        with mock.patch.object(helper, "_set_layout", return_value=(True, "x")) as select:
            helper.set_language("tt", "RU")
        select.assert_called_once_with(2, "tt")
        self.assertEqual(os.listdir(self.home), ["kxkbrc"])

    def test_kde_reads_the_list_again_after_turn_on(self):
        """A language switch during turn_on can read the old list."""
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        self._rc(self.RC)
        helper, real = LinuxPlasmaHelper(), xkb_install.turn_on
        for error in (None, LayoutError("log out")):
            def turn_on(layout, error=error):
                helper.get_countries()
                real(layout)
                if error:
                    raise error
            with self.subTest(error), mock.patch.object(xkb_install, "turn_on", turn_on):
                try:
                    helper.turn_on_layout("ru+tt" if error is None else "it")
                except LayoutError:
                    pass
                self.assertIn("ru" if error is None else "it", helper.get_countries())

    def test_no_reload_for_a_system_layout_while_the_folder_is_new_to_kwin(self):
        self._rc(self.RC)
        os.mkdir(os.path.join(self.home, "xkb"))
        self.start = 1.0
        with self.assertRaisesRegex(LayoutError, "log out"):
            xkb_install.turn_on("ru+tt")
        self.assertEqual(self._reloads(), 0)
        self.assertIn("LayoutList=us,de,ru\n", self._file("kxkbrc"))
        with mock.patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}):
            xkb_install.turn_on("ru+tt")
        self.assertEqual(self._reloads(), 1)

    def test_without_kxkbrc_the_system_layout_stays_first(self):
        self.answers["localectl", "status"] = "    X11 Layout: de\n   X11 Variant: nodeadkeys\n"
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        self.assertFalse(LinuxPlasmaHelper().set_language("ru", "RU")[0])
        xkb_install.turn_on("ru")
        _, values = xkb_install.Plasma()._read()
        self.assertEqual((values["LayoutList"], values["VariantList"]), ("de,ru", "nodeadkeys,"))

    def test_a_repeated_section(self):
        """The last value counts, so it must not survive the change."""
        for header in ("[Layout]", "[Layout] # again"):
            with self.subTest(header):
                self._rc("[Layout]\nLayoutList=fr\nOptions=caps:none\n[Other]\nx=1\n"
                         f"{header}\nLayoutList=us,de\n[Layout][Sub]\nLayoutList=keep\n")
                xkb_install.install(self._layout())
                _, values = xkb_install.Plasma()._read()
                self.assertEqual((values["LayoutList"], values["Options"]),
                                 ("us,de,polykybd_la_va", "caps:none"))
                text = self._file("kxkbrc")
                self.assertEqual(text.count("LayoutList="), 2)      # ours and [Sub]
                self.assertIn("[Other]\nx=1\n", text)
                self.assertIn("[Layout][Sub]\nLayoutList=keep\n", text)

    def test_the_helper_reads_the_installers_kxkbrc(self):
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        self._rc(self.RC)
        self.assertEqual(LinuxPlasmaHelper().get_countries(), ["us", "de"])

    def test_the_switch_counts_in_kwins_own_list(self):
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        helper = LinuxPlasmaHelper()
        reply = b"""method return time=1.0 sender=:1.0 -> destination=:1.5 serial=9 reply_serial=2
   array [
      struct {
         string "de"
         string ""
         string "German"
      }
      struct {
         string "polykybd_la_va"
         string ""
         string "PolyKybd la-VA"
      }
   ]
"""
        with mock.patch("polyhost.input.linux_kde_helper.needs_login", return_value=False), \
                mock.patch("polyhost.input.linux_kde_helper.installed", side_effect=["x", None]), \
                mock.patch("polyhost.input.linux_kde_helper.subprocess.run") as run:
            run.side_effect = [mock.Mock(stdout=reply), mock.Mock(stdout=b"true\n")]
            self.assertEqual(helper.set_user_language("la-VA"), (True, "polykybd_la_va"))
            self.assertEqual(run.call_args.args[0][-1], "1")
            self.assertFalse(helper.set_user_language("haw-US")[0])


@unittest.skipUnless(sys.platform.startswith("linux"), "reads /proc")
class SessionStartTest(unittest.TestCase):

    def test_the_start_time_of_a_process(self):
        import time
        with tempfile.TemporaryDirectory() as d:
            name = f"pk_{os.getpid()}"             # no other process has this name
            link = os.path.join(d, name)
            os.symlink(os.path.realpath(sys.executable), link)
            before = time.time()
            child = subprocess.Popen([link, "-c", "import time; time.sleep(60)"])
            after = time.time()                    # Popen returns after the exec
            try:
                found = xkb_install._session_start(name)
            finally:
                child.kill()
                child.wait()
        # /proc counts in ticks of 10 ms.
        self.assertGreater(found, before - 0.1)
        self.assertLess(found, after + 0.1)
        self.assertIsNone(xkb_install._session_start("no-such-process"))


if __name__ == "__main__":
    unittest.main()
