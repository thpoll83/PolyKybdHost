"""input/win_install.py. WindowsTest installs a layout on a real Windows and types with it.
It runs in CI only: it writes to System32, and win32k.sys reads the file."""
import ctypes
import os
import re
import subprocess
import sys
import unittest
import unittest.mock as mock

from polyhost.input import layout_installer, win_install, win_layout_list
from polyhost.input.win_helper import WindowsInputHelper
from polyhost.services import win_layout
from polyhost.services.win_layout import WinLayoutError

LA = {"KC_Q": {"normal": "ŧ", "altgr": "@", "output": "legend"},
      "KC_A": {"output": {"normal": {"unicode": "\u0915\u094d"}, "shift": {"unicode": "😀😀"}}},
      "KC_W": {"normal": "2", "shift": "ě", "caps": "Ě", "output": "legend"},
      "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}}}
FOREIGN = {"00000409": {"Layout File": "KBDUS.DLL", "Layout Text": "US"},
           "a0000409": {"Layout File": "mykbd.dll", "Layout Id": "00c0"},
           # A copy of our tag on a file that is not ours must never be deleted.
           "a0c10409": {"Layout File": "kernel32.dll", "PolyKybd Tag": "la-VA", "Layout Id": "0c01"}}


WAIT = win_install._wait_for_switcher                   # setUp replaces it


class InstallTest(unittest.TestCase):
    """The steps with a Windows made of dictionaries."""

    def setUp(self):
        self.entries, self.user = dict(FOREIGN), {"00000409"}
        self.scripts, self.files, self.code, self.shared = [], [], 0, False
        for name, new in (("_entries", lambda: self.entries), ("_user_klids", lambda: self.user),
                          ("_elevated", self._elevated), ("_change_list", self._change_list),
                          ("machine", lambda: "x64"), ("loaded_hkls", lambda: []),
                          ("_switcher_runs", lambda: True),
                          ("_wait_for_switcher", lambda: self.scripts.append("wait")),
                          ("_shared", lambda: self.shared)):
            patch = mock.patch.object(win_install, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def _elevated(self, script):
        self.scripts.append(script)
        for path in re.findall(r"ReadAllBytes\('([^']+)'\)", script):
            with open(path, "rb") as f:
                self.files.append(f.read())
        if self.code:
            return self.code
        for klid in re.findall(r"DeleteSubKeyTree\('[^']*\\(\w+)',", script):
            del self.entries[klid]
        if (new := re.search(r"CreateSubKey\('[^']*Layouts\\(\w+)'\)", script)):
            self.entries[new[1]] = dict(re.findall(r"\$k\.SetValue\('([^']*)','([^']*)'\)", script))
        return 0

    def _change_list(self, new, old, _tag):
        self.scripts.append("list")
        self.user = self.user - set(old) | ({new} if new else set())

    def test_install_update_and_remove(self):
        layout = win_install.generate("la-VA", LA)
        self.assertEqual(win_install.install(layout), "")
        self.assertEqual(win_install.installed("la-VA"), layout.text)
        self.assertEqual(win_install.installed_tags(), ["la-VA"])
        klid, = win_install.klids("la-VA")
        self.assertEqual(self.files, [layout.dll("x64"), layout.dll("x86")])
        self.assertEqual(self.entries[klid]["Layout Id"][-3:], f"{0xC00 + int(klid[:4], 16) - 0xA0C0:03x}")
        newer = win_install.generate("la-VA", {"KC_W": {"normal": "ə", "output": "legend"}})
        win_install.install(newer)
        self.assertNotEqual((win_install.klids("la-VA"), newer.file), ([klid], layout.file))
        self.assertEqual((win_install.installed("la-VA"), len(win_install.klids("la-VA"))), (newer.text, 1))
        self.assertIn(layout.file, self.scripts[-3])
        for script in [x for x in self.scripts if x not in ("wait", "list")]:    # PowerShell cannot read "};elseif"
            self.assertNotRegex(script, r";(else|elseif|catch)\b|\{;|;\}")
        win_install.remove("la-VA")
        self.assertEqual((self.entries, self.user), (FOREIGN, {"00000409"}))

    def test_the_switcher_reads_the_new_layout_before_the_list_has_it(self):
        """ctfmon.exe reads the layout numbers once: without a restart Windows never selects
        the second new layout after a sign-in."""
        win_install.install(win_install.generate("la-VA", LA))
        script, *rest = self.scripts
        self.assertEqual(rest, ["wait", "list"])
        self.assertLess(script.index("'Layout Id'"), script.index("GetProcessesByName('ctfmon')"))
        self.assertLess(script.index("GetProcessesByName('ctfmon')"), script.index("exit 0"))
        self.scripts.clear()
        win_install.remove("la-VA")
        self.assertNotIn("ctfmon", self.scripts[0])
        self.assertEqual(self.scripts[1:], ["list"])

    def test_the_switcher_is_started_when_windows_does_not(self):
        for runs, started in ((True, 0), (False, 1)):
            with self.subTest(runs=runs), \
                    mock.patch.object(win_install, "_switcher_runs", lambda runs=runs: runs), \
                    mock.patch.object(win_install, "powershell", lambda: "/sys/WindowsPowerShell/v1.0/p.exe"), \
                    mock.patch.object(win_install.time, "sleep"), \
                    mock.patch.object(win_install.subprocess, "Popen") as popen:
                WAIT()
                self.assertEqual(popen.call_count, started)

    def test_windows_on_arm_is_refused(self):
        with mock.patch.object(win_install.ctypes, "sizeof", lambda _t: 8):
            self.assertEqual(win_install.unsupported(), "")
            with mock.patch.object(win_install, "machine", lambda: "arm64"):
                self.assertIn("ARM", win_install.unsupported())

    def test_the_users_own_name(self):
        plain = win_install.generate("la-VA", LA)
        win_install.install(plain)
        klid, = win_install.klids("la-VA")
        self.assertNotIn("Layout Display Name", self.entries[klid])
        self.assertEqual((plain.name, win_install.installed_title("la-VA")), ("PolyKybd la-VA", ""))
        named = win_install.generate("la-VA", LA, title=" Mein {;Latein;} ŧ\n ")
        self.assertEqual(named.tables, plain.tables)
        self.assertNotEqual(named.file, plain.file)      # a new number: Windows keeps the old name
        win_install.install(named)
        self.assertEqual(win_install.installed("la-VA"), named.text)
        self.assertEqual(win_install.installed_title("la-VA"), "Mein {;Latein;} ŧ")
        # Windows reads "@file,-1" as a text in that file; the script has no double quotes.
        self.assertEqual(win_install.generate("la-VA", LA, title='@x.dll,-1 "a"').title,
                         "x.dll,-1 'a'")
        self.assertEqual(win_install.generate("la-VA", LA, title=" @ ").text, plain.text)

    def test_a_layout_of_another_user_needs_no_administrator(self):
        layout = win_install.generate("la-VA", LA)
        win_install.install(layout)
        self.user, self.scripts = {"00000409"}, []
        self.assertIsNone(win_install.installed("la-VA"))
        win_install.install(layout)
        self.assertEqual((self.scripts, win_install.installed("la-VA")), (["list"], layout.text))

    def test_an_update_keeps_the_version_of_another_account(self):
        self.shared = True
        win_install.install(win_install.generate("la-VA", LA))
        old, = win_install.klids("la-VA")
        newer = win_install.generate("la-VA", {"KC_W": {"normal": "ə", "output": "legend"}})
        win_install.install(newer)
        self.assertIn(old, self.entries)
        self.assertNotIn(old, self.user)
        self.assertEqual(win_install.installed("la-VA"), newer.text)
        win_install.remove("la-VA")
        self.assertEqual((self.entries, self.user), (FOREIGN, {"00000409"}))

    def test_a_refused_removal_changes_nothing(self):
        win_install.install(win_install.generate("la-VA", LA))
        user, self.code = set(self.user), 1
        with self.assertRaises(WinLayoutError):
            win_install.remove("la-VA")
        self.assertEqual((self.user, win_install.installed_tags()), (user, ["la-VA"]))

    def test_a_32_bit_program_is_refused(self):
        with mock.patch.object(win_install.ctypes, "sizeof", lambda _t: 4), \
                mock.patch.object(win_install, "machine", lambda: "x86"):
            self.assertIn("32-bit", win_install.unsupported())

    def test_a_refused_step_leaves_the_language_list(self):
        self.code = 1
        with self.assertRaisesRegex(WinLayoutError, "step 1"):
            win_install.install(win_install.generate("la-VA", LA))
        self.assertEqual((self.entries, self.user), (FOREIGN, {"00000409"}))

    def test_only_our_own_entries_are_listed(self):
        self.assertEqual(win_install.installed_tags(), [])
        self.assertFalse(win_install.is_ours("a0c10409"))

    def test_strings_cannot_leave_their_quotes(self):
        self.assertEqual(win_install._quote("C:\\O'Neil\u2019s\\$x"), "'C:\\O''Neil\u2019\u2019s\\$x'")
        for bad in ('a"b', "a\nb"):
            with self.assertRaises(WinLayoutError):
                win_install._quote(bad)

    def test_windows_offers_it_only_with_the_setting(self):
        self.addCleanup(setattr, layout_installer, "windows_allowed", layout_installer.windows_allowed)
        for value in (False, True):
            helper = WindowsInputHelper({"dev_win_layout_install": value})
            with mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.object(win_install, "unsupported", lambda: ""):
                self.assertEqual(layout_installer.installer(), win_install if value else None)
                self.assertEqual(helper.can_install("am", "ET"), value)
                self.assertFalse(helper.can_install("de", "DE"))

    def test_the_helper_switches_to_our_layout(self):
        self.addCleanup(setattr, layout_installer, "windows_allowed", layout_installer.windows_allowed)
        helper = WindowsInputHelper({"dev_win_layout_install": True})
        win_install.install(win_install.generate("la-VA", LA))
        klid, = win_install.klids("la-VA")
        number = int(self.entries[klid]["Layout Id"], 16)
        ours, us = 0xF0000409 | number << 16, 0x04090409
        with mock.patch.object(helper, "installed_hkls", lambda: [us, ours]), \
                mock.patch("polyhost.input.win_helper.read_layout_ids", lambda: {number: klid}), \
                mock.patch.object(helper, "_cycle_to_klid", return_value=(True, "la-VA")) as cycle:
            self.assertEqual(helper.set_user_language("la-VA"), (True, "la-VA"))
            self.assertEqual(cycle.call_args[0][1], klid)
            self.assertFalse(helper.set_user_language("haw-US")[0])


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS"),
                     "writes to System32: only on a runner")
class WindowsTest(unittest.TestCase):

    def test_windows_loads_the_layout_and_types_it(self):
        layout = win_install.generate("la-VA", LA)
        self.addCleanup(win_install.remove, "la-VA")
        self.assertEqual(win_install.install(layout), "")
        self.assertEqual(win_install.installed("la-VA"), layout.text)
        klid, = win_install.klids("la-VA")
        user32 = ctypes.WinDLL("user32")
        win_install.read_layout("00000409")                    # sets the signatures
        user32.LoadKeyboardLayoutW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
        user32.LoadKeyboardLayoutW.restype = ctypes.c_void_p
        user32.ActivateKeyboardLayout.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.UnloadKeyboardLayout.argtypes = [ctypes.c_void_p]
        user32.MapVirtualKeyExW.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
        user32.ToUnicodeEx.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_char_p,
                                       ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p]
        hkl = user32.LoadKeyboardLayoutW(klid, 1)
        self.assertEqual(hkl >> 16 & 0xFFFF, 0xF000 | int(win_install._entries()[klid]["Layout Id"], 16))
        for (code, level), want in layout.expected.items():
            with self.subTest(code=code, level=level):
                self.assertEqual(win_install.translate(user32, hkl, code, ("", "s", "c", "g", "sg")[level]),
                                 want)

        def press(*codes):
            text = ""
            for code in codes:
                out = ctypes.create_unicode_buffer(16)
                n = user32.ToUnicodeEx(user32.MapVirtualKeyExW(code, 3, hkl), code, bytes(256), out,
                                       16, 0, hkl)
                text += out[:max(n, 0)]
            return text
        self.assertEqual([press(0x28, c) for c in (0x12, 0x39, 0x28, 0x10)], ["é", "´", "´´", "´ŧ"])
        self.assertEqual([user32.MapVirtualKeyExW(c, 3, hkl) for c in (0x64, 0xE022)], [0x7C, 0xB3])
        shift, out = bytearray(256), ctypes.create_unicode_buffer(16)
        shift[0x10] = 0x80
        self.assertEqual((user32.ToUnicodeEx(0x0D, 0x1C, bytes(shift), out, 16, 4, hkl), out[0]), (1, "\r"))
        name = ctypes.create_unicode_buffer(40)
        user32.GetKeyNameTextW(0x3B << 16, name, 40)
        self.assertEqual(name.value, "F1")
        user32.ActivateKeyboardLayout(user32.LoadKeyboardLayoutW("00000409", 1), 0)
        user32.UnloadKeyboardLayout(hkl)
        win_install.remove("la-VA")
        self.assertEqual((win_install.klids("la-VA"), win_install.installed("la-VA")), ([], None))

    @staticmethod
    def change_list(command):
        return subprocess.run(
            ["powershell", "-NoProfile", "-Command", "$ErrorActionPreference='Stop';"
             "$WarningPreference='SilentlyContinue'; $list = Get-WinUserLanguageList;" + command],
            capture_output=True, check=True).stdout.decode().strip()

    def test_the_layout_is_in_a_language_of_its_own(self):
        def languages():
            # A loop over the variable: in a pipe the whole list is one object.
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "$WarningPreference='SilentlyContinue'; $list = Get-WinUserLanguageList;"
                 "foreach ($l in $list) { $l.LanguageTag + '=' + ($l.InputMethodTips -join ',') }"],
                capture_output=True, check=True).stdout.decode()
            tags = dict(re.findall(r"^([\w-]+)=(\S*)\s*$", out, re.M))
            self.assertTrue(tags, out)
            return tags
        before = languages()
        for tag, language in (("la-VA", "la-VA"), ("pcm-NG", "pcm-Latn-NG"),
                              ("qaa-ZZ", "qaa-Latn-ZZ"), ("xx-YY", None)):
            with self.subTest(tag=tag):
                self.addCleanup(win_install.remove, tag)
                win_install.install(win_install.generate(tag, LA))
                klid, = win_install.klids(tag)
                now = languages()
                self.assertEqual(set(now) - set(before), {language} - {None})
                tips = now[language or next(iter(before))]
                self.assertEqual(tips.lower().split(",")[-1].split(":")[1], klid)
                win_install.remove(tag)
                self.assertEqual(languages(), before)
                self.assertEqual(win_layout_list.leftovers(), [])

    def test_the_switcher_runs_again_after_an_installation(self):
        self.addCleanup(win_install.remove, "la-VA")
        win_install.install(win_install.generate("la-VA", LA))
        self.assertTrue(win_install._switcher_runs())

    def test_a_language_the_user_added_again_stays(self):
        """The mark of the first installation is still there: nothing removed it."""
        powershell = self.change_list
        remove = ("foreach ($l in @($list)) { if ($l.LanguageTag -eq 'la-VA') "
                  "{ [void]$list.Remove($l) } } Set-WinUserLanguageList $list -Force")
        self.addCleanup(powershell, remove)
        self.addCleanup(win_install.remove, "la-VA")
        win_install.install(win_install.generate("la-VA", LA))
        powershell(remove)
        powershell("$list.Add('la-VA'); Set-WinUserLanguageList $list -Force")
        self.addCleanup(win_install.remove, "haw-US")
        win_install.install(win_install.generate("haw-US", LA))
        win_install.remove("haw-US")
        self.assertEqual(powershell("foreach ($l in $list) "
                                    "{ if ($l.LanguageTag -eq 'la-VA') { 'there' } }"), "there")

    def test_the_first_language_keeps_a_layout(self):
        """Ours was the only one left in it, and Windows gives the language one again."""
        tips = self.change_list("$list[0].InputMethodTips -join ' '").split()
        self.addCleanup(self.change_list, "$list[0].InputMethodTips.Clear();" + "".join(
            f"$list[0].InputMethodTips.Add('{t}');" for t in tips)
            + "Set-WinUserLanguageList $list -Force")
        self.addCleanup(win_install.remove, "xx-YY")
        win_install.install(win_install.generate("xx-YY", LA))
        self.change_list("".join(f"[void]$list[0].InputMethodTips.Remove('{t}');" for t in tips)
                         + "Set-WinUserLanguageList $list -Force")
        klid, = win_install.klids("xx-YY")
        left = self.change_list("$list[0].InputMethodTips -join ' '").split()
        self.assertEqual([t.split(":")[1].lower() for t in left], [klid])
        win_install.remove("xx-YY")
        self.assertTrue(self.change_list("$list[0].InputMethodTips -join ' '"))

    def test_the_users_own_name_is_stored(self):
        self.addCleanup(win_install.remove, "la-VA")
        title = "Mein 'Latein' {;ŧ;} – $x"            # nothing PowerShell replaces or ends at
        win_install.install(win_install.generate("la-VA", LA, title=title))
        klid, = win_install.klids("la-VA")
        self.assertEqual(win_install._entries()[klid]["Layout Display Name"], title)
        self.assertEqual(win_install.installed_title("la-VA"), title)

    def test_the_base_layout_is_read(self):
        us = win_install.read_layout("00000409")
        self.assertEqual({c: v for c, v in us.items() if c != 0x56},
                         {c: v for c, v in win_layout.us_keys().items() if c != 0x56})
        german = win_install.read_layout("00000407")
        self.assertEqual((german[0x15][:3], german[0x10][3], german[0x0D][0]),
                         (("z", "Z", "Z"), "@", ("dead", "\u0301")))

    def test_the_machine_is_known(self):
        self.assertIn(win_install.machine(), ("x64", "arm64"))
        self.assertEqual(win_install.unsupported(), "")


if __name__ == "__main__":
    unittest.main()
