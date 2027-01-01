"""res/os_layouts.json, and how each helper turns one of its layouts on and selects it."""
import json
import os
import subprocess
import sys
import unittest
import unittest.mock as mock
from unittest.mock import patch

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    raise unittest.SkipTest("the input helpers import pynput, which needs X on Linux")

from polyhost.input import macos_helper, win_helper, xkb_install  # noqa: E402
from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper  # noqa: E402
from polyhost.input.linux_kde_helper import LinuxPlasmaHelper  # noqa: E402
from polyhost.input.os_layouts import (LETTERS_PATH, PATH, LayoutError, layout_of,  # noqa: E402
                                       missing_letters)
from polyhost.input.xkb_variants import XKB_VARIANTS  # noqa: E402
from polyhost.services.lang_sets import PATH as LANG_SETS  # noqa: E402

US, DE_UNDER_US = 0x04090409, 0x04070409
POLISH_214_UNDER_US = 0xF0070409
IDS = {0x0007: "00010415"}
#: Prints [new code?, language, switched?, message, layout] for each switch.
_OWN_WINDOW = """
import json
from unittest.mock import patch
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLineEdit
from polyhost.input import win_helper
app = QApplication([])
helper = win_helper.WindowsInputHelper()
window = QLineEdit()
window.show()
window.raise_()
window.activateWindow()
active = QTest.qWaitForWindowActive(window, 10000)
out = []
def switch(new, *languages):
    for lang in languages:
        ok, msg = helper.set_language(*lang)
        out.append([new, lang[0], ok, msg, hex(helper.foreground_hkl() or 0)])
DE, US = ("de", "DE"), ("en", "US")
switch(True, DE, US, DE, US)
with patch.object(win_helper, "activate_next_in_own_window", return_value=False):
    switch(False, DE)
print("active", active, [hex(h) for h in helper.installed_hkls()])
print(json.dumps(out))
"""
LIVE = os.environ.get("GITHUB_ACTIONS") == "true"


class TableTest(unittest.TestCase):

    def test_every_built_in_language_is_listed(self):
        with open(LANG_SETS, encoding="utf-8") as f:
            codes = [c for s in json.load(f)["sets"] for c in s["add"]]
        table = json.loads(PATH.read_text(encoding="utf-8"))
        self.assertEqual(sorted(codes), sorted(table))
        for code, entry in table.items():
            self.assertLessEqual(set(entry), {"windows", "macos", "linux"}, code)
            self.assertRegex(entry.get("windows", "00000409"), r"^[0-9a-f]{8}$", code)

    def test_layout_of(self):
        """Dutch: Windows gives US-International. Azerbaijani: not the Cyrillic layout."""
        self.assertEqual(layout_of("nl", "NL", "windows"), "00020409")
        self.assertEqual(layout_of("az", "AZ", "windows"), "0000042c")
        self.assertEqual(layout_of("tt", "RU", "linux"), "ru+tt")
        self.assertEqual(layout_of("de", "DE", "macos"), "German")
        # 00010445 types no letter with AltGr, and the keycaps show the AltGr letters of 00000445.
        self.assertEqual(layout_of("bn", "BD", "windows"), "00000445")
        self.assertIsNone(layout_of("ja", "JP", "windows"))      # an input method
        self.assertIsNone(layout_of("xx", "XX", "windows"))

    def test_the_linux_layout_is_the_variant_the_host_selects(self):
        for tag, pair in XKB_VARIANTS.items():
            self.assertEqual(layout_of(tag[:2], tag[3:], "linux"), "+".join(x for x in pair if x), tag)


class MissingLettersTest(unittest.TestCase):

    def test_every_language_and_every_offered_layout(self):
        table = json.loads(PATH.read_text(encoding="utf-8"))
        letters = json.loads(LETTERS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(set(table) - set(letters["languages"]),
                         {c for c in table if c[:2] in ("ja", "ko", "zh")})
        for system in ("linux", "macos"):
            offered = {v[system] for v in table.values() if system in v}
            self.assertLessEqual(offered, set(letters["layouts"][system]))

    def test_a_related_layout(self):
        self.assertEqual(set(missing_letters("ba", "RU", "macos", "RussianWin")), set("ғҙҡңҫүһәө"))
        self.assertGreater(len(missing_letters("bn", "BD", "windows", "00000439")), 30)
        self.assertEqual(missing_letters("uz", "UZ", "linux", "us"), "ʻ")

    def test_inuktitut_in_two_scripts(self):
        """iu-CA shows the syllables, which Windows types only with Caps Lock. il-CA shows
        Latin letters, and the syllables with Caps Lock: only Naqittaut of Windows does so."""
        self.assertIsNone(layout_of("iu", "CA", "windows"))
        self.assertIn("ᐃ", missing_letters("iu", "CA", "windows", "0001045d"))
        self.assertEqual(missing_letters("iu", "CA", "linux", "ca+ike"), "")
        self.assertEqual(layout_of("il", "CA", "windows"), "0001045d")
        self.assertEqual(missing_letters("il", "CA", "windows", "0001045d"), "")
        for system, layout in (("windows", "0000085d"), ("linux", "ca"), ("macos", "US")):
            with self.subTest(system=system):
                self.assertIn("ᐃ", missing_letters("il", "CA", system, layout))
        self.assertIsNone(layout_of("il", "CA", "linux"))
        self.assertIsNone(layout_of("il", "CA", "macos"))

    def test_ugaritic_has_a_layout_on_linux_only(self):
        self.assertEqual(layout_of("ut", "SY", "linux"), "ancient+uga")
        self.assertEqual(missing_letters("ut", "SY", "linux", "ancient+uga"), "")
        self.assertIn("\U00010380", missing_letters("ut", "SY", "linux", "sy"))
        for lang, country in (("ut", "SY"), ("op", "IR")):
            for system in ("windows", "macos"):
                self.assertIsNone(layout_of(lang, country, system))
        self.assertIsNone(layout_of("op", "IR", "linux"))

    def test_the_layouts_of_runes_gothic_and_ogham(self):
        for lang, country, klid, xkb in (("fk", "SE", "00120c00", None), ("gt", "UA", "000c0c00", "ancient+got"),
                                         ("og", "IE", "00040c00", "ie+ogam")):
            self.assertEqual(layout_of(lang, country, "windows"), klid)
            self.assertEqual(missing_letters(lang, country, "windows", klid), "")
            self.assertEqual(layout_of(lang, country, "linux"), xkb)
            if xkb:
                self.assertEqual(missing_letters(lang, country, "linux", xkb), "")
            self.assertIsNone(layout_of(lang, country, "macos"))

    def test_the_layouts_of_mongolian_javanese_and_adlam(self):
        for lang, country, klid, xkb, mac in (("mn", "CN", "00010850", "cn+mon_trad", None),
                                              ("jw", "ID", "00110c00", "id+javanese", None),
                                              ("ff", "GN", "00140c00", None, "Adlam-QWERTY")):
            for system, layout in (("windows", klid), ("linux", xkb), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout)
                    if layout:
                        self.assertEqual(missing_letters(lang, country, system, layout), "")
        # The country's own layouts have none of the letters.
        self.assertIn("\ua98f", missing_letters("jw", "ID", "linux", "id"))
        self.assertIn("\u1820", missing_letters("mn", "CN", "linux", "cn"))

    def test_the_layouts_of_language_set_10(self):
        for lang, country, klid, xkb, mac in (
                ("uc", "UZ", "00000843", "uz", "Uzbek-Cyrillic"), ("sy", "SY", "0000045a", "sy+syc", "Syriac-Arabic"),
                ("ol", "IN", "000d0c00", "in+sat", "Santali-OlChiki"), ("fa", "AF", "00050429", "af", "AfghanDari"),
                ("oz", "US", "00150c00", None, "Osage-QWERTY"), ("mm", "IN", None, "in+mni", "Manipuri-MeeteiMayek"),
                ("bc", "BA", "0000201a", "rs", "Serbian"), ("ns", "ZA", "0000046c", "za", "US")):
            for system, layout in (("windows", klid), ("linux", xkb), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout)
                    if layout:
                        self.assertEqual(missing_letters(lang, country, system, layout), "")
        # The layout that is offered types part of the alphabet only
        for lang, country, letter in (("yk", "RU", "ҥ"), ("ac", "AZ", "ғ")):
            self.assertIn(letter, missing_letters(lang, country, "macos", layout_of(lang, country, "macos")))
        self.assertIn("ڠ", missing_letters("mj", "MY", "windows", layout_of("mj", "MY", "windows")))

    def test_the_layouts_of_language_set_11(self):
        with open(LETTERS_PATH, encoding="utf-8") as f:
            known = json.load(f)["layouts"]
        for lang, country, klid, xkb, mac in (
                ("lj", "SE", "0002083b", "se+smi", "JulevSami"), ("aj", "SE", "0000083b", "se+smi", "SouthernSami"),
                ("nj", "FI", "0002083b", "fi+smi", "InariSami"), ("tj", "FI", "0002083b", "fi+smi", "SkoltSami"),
                ("sa", "IN", "00000439", "in", "Sanskrit"), ("kq", "IN", "00000439", "in", "Konkani"),
                ("bx", "IN", "00000439", "in", "Bodo"), ("dg", "IN", "00000439", "in", "Dogri"),
                ("mq", "IN", "00000439", "in", "Maithili")):
            for system, layout in (("windows", klid), ("linux", xkb), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout)
                    # A layout that is not in the table would lack nothing as well
                    self.assertIn(layout, known[system])
                    self.assertEqual(missing_letters(lang, country, system, layout), "")

    def test_the_layouts_of_language_set_12(self):
        """One system has the layout. The closest layout of the others lacks letters."""
        with open(LETTERS_PATH, encoding="utf-8") as f:
            known = json.load(f)["layouts"]
        for lang, country, letter, klid, xkb, mac in (
                ("kv", "RU", "", "00000419", "ru+kom", "RussianWin"), ("ma", "RU", "", "00000419", "ru+chm", "RussianWin"),
                ("xl", "RU", "ң", "00000419", "ru+xal", "RussianWin"), ("um", "RU", "ӧ", "00000419", "ru+udm", "RussianWin"),
                ("ih", "RU", "ӏ", "00000419", "ru", "Ingush"), ("ab", "GE", "ҟ", "00000419", "ru+ab", "RussianWin"),
                ("az", "IR", "ۆ", "00000429", "ir+azb", "Persian"), ("ht", "HT", "ò", "00000409", "us", "Haitian-Creole")):
            for system, layout in (("windows", klid), ("linux", xkb), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout)
                    self.assertIn(layout, known[system])
                    missing = missing_letters(lang, country, system, layout)
                    if layout in ("ru+kom", "ru+chm", "ru+xal", "ru+udm", "Ingush", "ru+ab", "ir+azb", "Haitian-Creole"):
                        self.assertEqual(missing, "")
                    else:
                        self.assertIn(letter, missing)

    def test_the_layouts_of_language_set_13(self):
        """Only macOS has a layout. The US layout of the other systems lacks letters."""
        for lang, country, letter, mac in (
                ("cw", "US", "ʋ", "Choctaw"), ("ci", "US", "ʼ", "Chickasaw"), ("mu", "US", "ē", "Mvskoke"),
                ("ap", "US", "ł", "Apache"), ("np", "US", "ł", "NezPerce"), ("ls", "US", "ə", "Lushootseed"),
                ("mc", "CA", "ɨ", "Mikmaw"), ("pq", "CA", "ĩ", "Wolastoqey")):
            for system, layout in (("windows", "00000409"), ("linux", "us"), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout)
                    missing = missing_letters(lang, country, system, layout)
                    if system == "macos":
                        self.assertEqual(missing, "")
                    else:
                        self.assertIn(letter, missing)

    def test_the_layouts_of_language_set_14(self):
        """The systems without a layout get one of a related language, which lacks letters.
        The Ukrainian layouts have all letters of Pannonian Rusyn, on other keys. The macron of
        Samogitian is a mark and not a letter, so the Lithuanian layouts count as complete."""
        for lang, country, letter, windows, linux, mac in (
                ("jh", "IN", "", "00000439", "in", "Santali-Devanagari"),
                ("jk", "IN", "ॲ", "00000439", "in", "*Kashmiri-Devanagari"),
                ("sd", "IN", "ॻ", "00000439", "in", "*Sindhi-Devanagari"),
                ("mb", "IN", "ৱ", "00020445", "in+ben", "*Manipuri-Bengali"),
                ("gz", "MD", "ţ", "0000041f", "*md+gag", "Turkish-QWERTY-PC"),
                ("ry", "RS", "", "00020422", "*rs+rue", "Ukrainian-PC"),
                ("zm", "LT", "", "00010427", "*lt+sgs", "Lithuanian"),
                ("eo", "XW", "ĝ", "00000409", "*epo", "US")):
            for system, layout in (("windows", windows), ("linux", linux), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    own = layout.lstrip("*")
                    self.assertEqual(layout_of(lang, country, system), own)
                    missing = missing_letters(lang, country, system, own)
                    if own != layout or not letter:
                        self.assertEqual(missing, "")
                    else:
                        self.assertIn(letter, missing)

    def test_the_layouts_of_language_set_15(self):
        """The Russian layouts lack letters of Kildin Sámi, and the Myanmar ones letters of Mon."""
        for lang, country, letter, windows, linux, mac in (
                ("pj", "SE", "", "0002083b", "se+smi", "PiteSami"),
                ("uj", "SE", "", "0002083b", "se+smi", "UmeSami"),
                ("dj", "RU", "ӈ", "00000419", "ru", "*KildinSami"),
                ("uz", "AF", "", "00000463", "af+uz", "AfghanUzbek"),
                ("mw", "MM", "ၚ", "00130c00", "*mm+mnw", "Myanmar")):
            for system, layout in (("windows", windows), ("linux", linux), ("macos", mac)):
                with self.subTest(lang=lang, system=system):
                    own = layout.lstrip("*")
                    self.assertEqual(layout_of(lang, country, system), own)
                    missing = missing_letters(lang, country, system, own)
                    if own != layout or not letter:
                        self.assertEqual(missing, "")
                    else:
                        self.assertIn(letter, missing)
        # Only macOS has the Rohingya script, and no layout of another language is close to it
        self.assertEqual([layout_of("rh", "MM", system) for system in ("windows", "linux", "macos")],
                         [None, None, "Hanifi-Rohingya-QWERTY"])

    def test_the_layouts_of_language_set_16(self):
        """Windows and macOS have the Myanmar layout for Shan, without some of its letters. No other
        layout is close to the other scripts."""
        own = {"lz": ("CN", "windows", "00070c00"), "td": ("CN", "windows", "00030c00"),
               "tu": ("CN", "windows", "00020c00"), "sb": ("IN", "windows", "00100c00"),
               "hm": ("US", "macos", "Pahawh-Hmong"), "wn": ("IN", "macos", "Wancho-QWERTY")}
        for lang, (country, has, layout) in own.items():
            for system in ("windows", "linux", "macos"):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout if system == has else None)
        self.assertEqual([layout_of("hn", "MM", system) for system in ("windows", "linux", "macos")],
                         ["00130c00", "mm+shn", "Myanmar"])
        for system, layout in (("windows", "00130c00"), ("macos", "Myanmar")):
            self.assertIn("ၵ", missing_letters("hn", "MM", system, layout))
        self.assertEqual([layout_of("lj", "NO", system) for system in ("windows", "linux", "macos")],
                         ["0001043b", "no+smi", "JulevSami-Norway"])

    def test_the_layouts_of_language_set_17(self):
        """One system has a layout for each. No other layout is close to these scripts."""
        own = {"bu": ("ID", "windows", "000b0c00"), "rj": ("ID", "macos", "Rejang-QWERTY"),
               "fb": ("PH", "linux", "ph+qwerty-bay"), "md": ("IQ", "macos", "Mandaic-Arabic"),
               "oy": ("SO", "windows", "000e0c00"), "mz": ("CN", "linux", "cn+mon_trad_manchu"),
               "xb": ("CN", "linux", "cn+mon_trad_xibe"), "oi": ("CN", "linux", "cn+mon_trad_todo")}
        for lang, (country, has, layout) in own.items():
            for system in ("windows", "linux", "macos"):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), layout if system == has else None)

    def test_the_layouts_of_language_set_18(self):
        """(language, country): the layout of Windows, Linux and macOS, or the close one it offers."""
        us = ("00000409", "us", "US")
        layouts = {("me", "ME"): ("00000c1a", "me+cyrillic", "Serbian"),
                   ("nt", "CA"): ("0002045d", "ca+ike", "Inuktitut-Nattilik"),
                   ("nk", "CA"): ("0002045d", "ca+ike", "InuttitutNunavik"),
                   ("kt", "CA"): (us[0], "ca+kut", us[2]), ("sp", "CA"): (us[0], "ca+shs", us[2]),
                   ("cd", "US"): (us[0], "us+crd", us[2]), ("ax", "US"): (us[0], "us+ats", us[2]),
                   ("oh", "US"): (us[0], us[1], "Chochenyo"), ("wx", "MX"): ("0000080a", "latam", "Wixarika"),
                   ("ld", "IT"): ("00000410", "it+lld", "Italian-Pro"),
                   ("ov", "SE"): ("0000041d", "se+ovd", "Swedish"),
                   ("ct", "RO"): ("0000041f", "ro+crh_dobruja", "Turkish-QWERTY-PC"),
                   ("fx", "TW"): (us[0], "tw+indigenous", us[2]), ("xs", "TW"): (us[0], "tw+saisiyat", us[2]),
                   ("cx", "RU"): ("00020409", "ru+cv_latin", "USInternational-PC"),
                   ("bl", "BY"): ("00000415", "by+latin", "PolishPro"),
                   ("pe", "ID"): (None, "id+pegon-phonetic", "Jawi-QWERTY"),
                   ("gc", "IE"): ("00001809", "ie+CloGaelach", "IrishExtended")}
        for (lang, country), names in layouts.items():
            for system, name in zip(("windows", "linux", "macos"), names):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), name)

    def test_the_layouts_of_language_set_19(self):
        """One system has a layout for each script of the past. Only Church Slavonic has a close one."""
        layouts = {("cu", "RU"): ("00000419", "ru+chu", "Russian"), ("cl", "BG"): (None, "pl+glagolica", None),
                   ("cp", "EG"): (None, "eg+cop", None), ("ot", "TR"): (None, "tr+ot", None),
                   ("ae", "IR"): (None, "ancient+ave", None), ("ok", "MN"): (None, "tr+otk", None),
                   ("rv", "HU"): (None, "hu+oldhunlig", None), ("ec", "IT"): ("000f0c00", None, None),
                   ("gk", "GE"): ("00040437", None, None), ("pg", "CN"): ("000a0c00", None, None),
                   ("mv", "IN"): (None, "in+modi-kagapa", None), ("vq", "AL"): (None, "al+veqilharxhi", None)}
        for (lang, country), names in layouts.items():
            for system, name in zip(("windows", "linux", "macos"), names):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), name)
        self.assertEqual(missing_letters("cu", "RU", "windows", "00000419"), "єѕіїѡѣѥѧѩѫѭѯѱѳѵѷѻѽѿꙋꙍꙗ")

    def test_the_layouts_of_language_set_20(self):
        """Linux has a layout for the seven languages. Windows and macOS have a close one."""
        layouts = {("fr", "TG"): ("0000040c", "tg", "French-PC"), ("tz", "DZ"): ("0000085f", "dz", "Kabyle-AZERTY"),
                   ("gh", "GH"): ("00000409", "gh+ga", "US"), ("vn", "GH"): ("00000409", "gh+avn", "US"),
                   ("rf", "MA"): ("00000409", "ma+rif", "US"), ("mx", "CM"): ("00000409", "cm+mmuock", "US"),
                   ("ag", "CM"): ("00000409", "cm+qwerty", "US")}
        for (lang, country), names in layouts.items():
            for system, name in zip(("windows", "linux", "macos"), names):
                with self.subTest(lang=lang, system=system):
                    self.assertEqual(layout_of(lang, country, system), name)
        self.assertEqual(missing_letters("gh", "GH", "windows", "00000409"), "ŋɔɛ")

    def test_the_altgr_letters_count_without_an_own_layout(self):
        """The related layout types every letter of the Normal and Shift legends, and lacks
        letters that the keycaps show with AltGr."""
        for lang, country, system, letters in (
                ("oh", "US", "windows", "áéíñóúčš"), ("oh", "US", "linux", "é"), ("kt", "CA", "windows", "éʔ"),
                ("cd", "US", "macos", "əʕ"), ("ov", "SE", "windows", "ðłŋ"), ("ov", "SE", "macos", "ðłŋ"),
                ("ld", "IT", "windows", "ëć"), ("bl", "BY", "windows", "čšŭž"), ("cx", "RU", "macos", "ăğ"),
                ("gc", "IE", "windows", "ḃċ"), ("nk", "CA", "linux", "ᐁᑌ"), ("kv", "RU", "windows", "ӧ"),
                ("ma", "RU", "macos", "ҥ")):
            with self.subTest(lang=lang, system=system):
                missing = missing_letters(lang, country, system, layout_of(lang, country, system))
                self.assertLessEqual(set(letters), set(missing))
        # A dead key of the related layout types them, or the layout is the language's own one
        for lang, country, system in (("gc", "IE", "macos"), ("sp", "CA", "macos"), ("oh", "US", "macos"),
                                      ("bl", "BY", "linux"), ("iu", "CA", "linux"), ("de", "DE", "macos")):
            with self.subTest(lang=lang, system=system):
                self.assertEqual(missing_letters(lang, country, system, layout_of(lang, country, system)), "")

    def test_no_letter_is_missing(self):
        for lang, country, system, layout in (
                ("id", "ID", "windows", "00000409"), ("ru", "RU", "macos", "RussianWin"),
                ("ba", "RU", "linux", "ru+bak"), ("tg", "TJ", "windows", "00000428"),
                ("he", "IL", "macos", "Hebrew"),        # Latin capitals on the keycaps
                ("te", "IN", "macos", "Telugu"),        # its own layout, without a rare letter
                ("fr", "CD", "linux", "cd"),            # lacks µ, a symbol
                ("ba", "RU", "macos", "unknown"), ("ja", "JP", "windows", "00000409"),
                ("ba", "RU", "macos", None)):
            with self.subTest(lang=lang, layout=layout):
                self.assertEqual(missing_letters(lang, country, system, layout), "")

    def test_a_dead_key_types_its_letters(self):
        self.assertEqual(missing_letters("fr", "FR", "linux", "us+intl"), "")
        self.assertIn("é", missing_letters("fr", "FR", "linux", "us"))


class ActiveLayoutTest(unittest.TestCase):

    def test_kde_names_the_variant(self):
        helper = LinuxPlasmaHelper()
        helper.list, helper.variants = ["us", "ru", "ru"], ["", "bak"]
        for index, name in ((b"0", "us"), (b"1", "ru+bak"), (b"2", "ru"), (b"3", None)):
            with patch("polyhost.input.linux_kde_helper.subprocess.run",
                       return_value=mock.Mock(stdout=index + b"\n")):
                self.assertEqual(helper.active_layout(), name)
                self.assertEqual(helper.get_current_language()[0], name is not None)

    def test_gnome(self):
        helper = LinuxGnomeInputHelper()
        run = "polyhost.input.linux_gnome_helper.subprocess.run"
        out = b"[('xkb', 'in'), ('xkb', 'us')]\n"
        with patch(run, return_value=mock.Mock(stdout=out)):
            self.assertEqual(helper.active_layout(), "in")
            self.assertIsNone(helper.related_layout("hi", "IN"))
            self.assertEqual(helper.related_layout("bn", "BD")[0], "in")
        with patch(run, return_value=mock.Mock(stdout=b"@a(ss) []\n")):
            self.assertIsNone(helper.related_layout("bn", "BD"))
        with patch(run, side_effect=subprocess.CalledProcessError(1, "gsettings")):
            self.assertIsNone(helper.related_layout("bn", "BD"))

    def test_windows(self):
        helper = win_helper.WindowsInputHelper()
        with patch.object(win_helper, "read_layout_ids", return_value=IDS), \
                patch.object(helper, "foreground_hkl", return_value=POLISH_214_UNDER_US) as hkl:
            self.assertEqual(helper.active_layout(), "00010415")
            hkl.return_value = 0x04190419
            self.assertEqual(helper.related_layout("os", "RU"), ("00000419", "ӕ"))
            hkl.return_value = None
            self.assertIsNone(helper.related_layout("os", "RU"))

    def test_macos(self):
        helper = macos_helper.MacOSInputHelper()
        with patch.object(macos_helper.tis, "current_input_source") as current:
            current.return_value = {"id": "com.apple.keylayout.RussianWin"}, ""
            self.assertEqual(helper.related_layout("tt", "RU")[0], "RussianWin")
            self.assertIsNone(helper.related_layout("ru", "RU"))
            for source in (({"id": "com.apple.inputmethod.Kotoeri"}, ""), ({}, "no bridge")):
                current.return_value = source
                self.assertIsNone(helper.related_layout("tt", "RU"))

    def test_gnome_selects_a_variant_that_was_added_now(self):
        """It is not in the MRU list until the first switch to it. Plain Russian is."""
        helper = LinuxGnomeInputHelper()
        lists = {"mru-sources": b"[('xkb', 'us'), ('xkb', 'ru')]\n",
                 "sources": b"[('xkb', 'us'), ('xkb', 'ru'), ('xkb', 'ru+bak')]\n"}
        with patch("polyhost.input.linux_gnome_helper.subprocess.run",
                   side_effect=lambda cmd, **_k: mock.Mock(stdout=lists[cmd[-1]])), \
                patch.object(helper, "_select_source", return_value=(True, "")) as select:
            helper.set_language("ba", "RU")
            select.assert_called_once_with("ru+bak", ["us", "ru", "ru+bak"])
            lists["sources"] = lists["mru-sources"]
            helper.set_language("ba", "RU")
            select.assert_called_with("ru", ["us", "ru"])

    def test_macos_selects_the_exact_layout_before_a_related_one(self):
        helper = macos_helper.MacOSInputHelper()
        sources = [{"id": f"com.apple.keylayout.{name}", "name": name, "languages": [lang],
                    "selectable": True} for name, lang in (("RussianWin", "ru"),
                                                           ("Tajik-Cyrillic", "xx"))]
        for enabled in (sources, sources[:1]):
            with patch.object(macos_helper.tis, "list_input_sources", return_value=(enabled, None)), \
                    patch.object(macos_helper.tis, "select_input_source",
                                 return_value=(True, None)) as select:
                self.assertTrue(helper.set_language("tg", "TJ")[0])
                select.assert_called_once_with(enabled[-1]["id"])

    def test_windows_selects_the_exact_layout_before_a_related_one(self):
        helper = win_helper.WindowsInputHelper()
        tajik, russian = 0x04280409, 0x04190419
        for cycled, hkls, last in ((True, [russian, tajik], "00000428"),
                                   (False, [russian, tajik], "ru"), (True, [russian], "ru")):
            chosen = []
            with patch.object(win_helper, "read_layout_ids", return_value={}), \
                    patch.object(helper, "installed_hkls", return_value=hkls), \
                    patch.object(helper, "_cycle_to_klid", side_effect=lambda _t, klid, *_a:
                                 (chosen.append(klid) or cycled, "")), \
                    patch.object(helper, "_set_language_direct", side_effect=lambda lang, _c:
                                 (lang == "ru" and not chosen.append(lang), "")):
                self.assertTrue(helper.set_language("tg", "TJ")[0])
                self.assertEqual(chosen[-1], last)

    def test_what_is_offered_instead(self):
        """Bashkir on macOS: Russian – PC is the closest layout, but lacks letters."""
        helper = macos_helper.MacOSInputHelper()
        self.assertEqual(helper.os_layout("ba", "RU"), "RussianWin")
        self.assertIsNone(helper.full_layout("ba", "RU"))
        self.assertEqual(helper.full_layout("tg", "TJ"), "Tajik-Cyrillic")
        with patch.object(helper, "INSTALLER") as installer:
            installer.unsupported.return_value = ""
            self.assertTrue(helper.can_install("ba", "RU"))
            self.assertFalse(helper.can_install("tg", "TJ"))


class WindowsForeignLayoutTest(unittest.TestCase):

    def test_a_layout_added_to_another_language(self):
        foreign = win_helper.foreign_klid
        self.assertEqual(foreign(DE_UNDER_US, [US, DE_UNDER_US], IDS), "00000407")
        self.assertEqual(foreign(POLISH_214_UNDER_US, [US, POLISH_214_UNDER_US], IDS), "00010415")
        self.assertIsNone(foreign(US, [US, DE_UNDER_US], IDS))

    def test_a_language_that_has_only_another_languages_layout(self):
        """Swahili types on US, and Austrian German on German."""
        for only in (0x04090441, 0x04070C07):
            self.assertIsNone(win_helper.foreign_klid(only, [only, US], IDS))

    def test_an_input_method_belongs_to_its_language(self):
        ime = 0xE0010411
        self.assertIsNone(win_helper.foreign_klid(ime, [ime, 0x04110411], IDS))

    def _switch(self, lang, country, order, start):
        helper, state = win_helper.WindowsInputHelper(), {"i": start}
        helper.list = ["en-US"]

        class Controller:
            def press(self, key):
                if key == "space":
                    state["i"] = (state["i"] + 1) % len(order)

            def release(self, key):
                pass

        def current():
            klid = win_helper.foreign_klid(order[state["i"]], order, IDS)
            return True, {"00000407": "de-DE", "00010415": "pl-PL", None: "en-US"}[klid]

        with patch.object(win_helper, "read_layout_ids", return_value=IDS), \
                patch.object(helper, "installed_hkls", return_value=order), \
                patch.object(helper, "foreground_hkl", side_effect=lambda: order[state["i"]]), \
                patch.object(helper, "get_current_language", side_effect=current), \
                patch("polyhost.input.input_helper.Controller", Controller), \
                patch("polyhost.input.input_helper.Key") as key, \
                patch("polyhost.input.input_helper.time.sleep"):
            key.cmd, key.space = "cmd", "space"
            ok, _ = helper.set_language(lang, country)
        return ok, order[state["i"]]

    def test_the_switch_there_and_back(self):
        order = [US, DE_UNDER_US, POLISH_214_UNDER_US]
        self.assertEqual(self._switch("de", "DE", order, 0), (True, DE_UNDER_US))
        self.assertEqual(self._switch("pz", "PL", order, 0), (True, POLISH_214_UNDER_US))
        # Both report the language English: two steps, for one language in the list.
        self.assertEqual(self._switch("en", "US", order, 1), (True, US))
        self.assertFalse(self._switch("ru", "RU", order, 0)[0])

    def test_a_failure_names_the_reason(self):
        done = mock.Mock(returncode=1, stdout=b"Access is denied.\r\nAt line:5\r\n")
        with patch.object(win_helper.subprocess, "run", return_value=done), \
                self.assertRaisesRegex(LayoutError, r"\(Access is denied\.\)"):
            win_helper.WindowsInputHelper().turn_on_layout("00000407")


class MacTest(unittest.TestCase):

    def test_enable_then_select_a_layout_of_another_language(self):
        """Filipino types on "U.S. International"-like sources that report English."""
        helper = macos_helper.MacOSInputHelper()
        name = "com.apple.keylayout." + layout_of("sm", "WS", "macos")
        source = {"id": name, "name": "Samoan", "languages": ["xx"], "selectable": True}
        with patch.object(macos_helper.tis, "enable_input_source", return_value=(True, None)) as on, \
                patch.object(macos_helper.tis, "list_input_sources", return_value=([source], None)), \
                patch.object(macos_helper.tis, "select_input_source",
                             return_value=(True, None)) as select, \
                patch.object(helper.comp, "get_alternatives", return_value=None):
            helper.turn_on_layout("Samoan")
            self.assertTrue(helper.set_language("sm", "WS")[0])
            self.assertFalse(helper.set_language("de", "DE")[0])
        on.assert_called_once_with(name)
        select.assert_called_once_with(name)

    def test_a_refusal_is_reported(self):
        with patch.object(macos_helper.tis, "enable_input_source", return_value=(False, "no")), \
                self.assertRaisesRegex(LayoutError, "no"):
            macos_helper.MacOSInputHelper().turn_on_layout("German")


@unittest.skipUnless(LIVE and sys.platform == "win32", "changes the layouts of the computer")
class WindowsLiveTest(unittest.TestCase):
    """On the CI runner, which is deleted afterwards."""

    def test_turn_on(self):
        helper = win_helper.WindowsInputHelper()
        before = helper.installed_hkls()
        helper.turn_on_layout("00000407")
        self.addCleanup(self._remove)
        self.assertEqual(helper.layout_title("00000407"), "German")
        klids = {win_helper.klid_from_hkl(h, helper._ids()) for h in helper.installed_hkls()}
        self.assertIn("00000407", klids, [hex(h) for h in before])
        self.assertTrue(helper.layout_active("00000407"))
        self.assertFalse(helper.layout_active("0000040c"))
        count = len(helper.installed_hkls())
        helper.turn_on_layout("00000407")
        self.assertEqual(len(helper.installed_hkls()), count)
        added = next(h for h in helper.installed_hkls()
                     if win_helper.klid_from_hkl(h, helper._ids()) == "00000407")
        self.assertEqual(win_helper.foreign_klid(added, helper.installed_hkls(), helper._ids()),
                         "00000407")
        with self.assertRaises(LayoutError):
            helper.turn_on_layout("0000ffff")

    def test_a_window_of_this_program_takes_the_switch(self):
        """The Settings window has the focus while its thread waits for the switch."""
        win_helper.WindowsInputHelper().turn_on_layout("00000407")
        self.addCleanup(self._remove)
        # A process of its own: other tests select the offscreen platform of Qt.
        done = subprocess.run([sys.executable, "-c", _OWN_WINDOW], capture_output=True, text=True,
                              timeout=120, env={**os.environ, "QT_QPA_PLATFORM": "windows"}, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        results = json.loads(done.stdout.splitlines()[-1])
        # Without the step for an own window the last switch fails: that is the reason for it.
        self.assertEqual([r[2] for r in results], [True] * 4 + [False], results)

    @staticmethod
    def _remove():
        win_helper.subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$l = Get-WinUserLanguageList; foreach ($x in $l) { "
             "@($x.InputMethodTips | Where-Object { $_ -match ':(00000407|0000ffff)$' }) | "
             "ForEach-Object { [void]$x.InputMethodTips.Remove($_) } }; "
             "Set-WinUserLanguageList $l -Force"], check=True)


@unittest.skipUnless(LIVE and sys.platform == "darwin", "changes the layouts of the computer")
class MacLiveTest(unittest.TestCase):

    def test_turn_on(self):
        helper = macos_helper.MacOSInputHelper()
        self.assertTrue(helper.can_turn_on())
        helper.turn_on_layout("Hungarian")
        self.assertIn("com.apple.keylayout.Hungarian",
                      [s["id"] for s in macos_helper.tis.list_input_sources()[0]])
        self.assertEqual(helper.layout_title("Hungarian"), "Hungarian")
        ok, message = helper.set_language("hu", "HU")
        self.assertTrue(ok, message)
        self.assertEqual(helper.get_current_language(), (True, "hu"))
        helper.set_language("en", "US")
        with self.assertRaises(LayoutError):
            helper.turn_on_layout("NoSuchLayout")


class LinuxTitleTest(unittest.TestCase):

    @unittest.skipUnless(os.path.exists(xkb_install._SYSTEM_RULES), "no xkb data here")
    def test_names_of_the_system(self):
        self.assertEqual(xkb_install.layout_title("de"), "German")
        self.assertEqual(xkb_install.layout_title("ru+tt"), "Tatar")
        self.assertEqual(xkb_install.layout_title("ru+nothing"), "ru+nothing")


if __name__ == "__main__":
    unittest.main()
