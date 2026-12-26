"""The layout made for a built-in language types what the system's own layout types.

The firmware tables have what the reference layout of each language types on Windows, Linux
and macOS (qmk_firmware `lang/os_layouts.yaml`, `lang/os_typed.yaml`). A computer without that
layout gets the one of `services/builtin_layout.py`, so the two must agree.
"""
import pathlib
import unicodedata
import unittest
import unittest.mock

import yaml

from polyhost.services import builtin_layout, user_lang_outputs

LANG = pathlib.Path(__file__).resolve().parents[3] / "qmk_firmware" / "keyboards" / "polykybd" / "lang"
LAYOUT = {"windows": "klid", "linux": "xkb", "macos": "source"}
ROWS = {"KC_LEFT_BRACKET": "KC_LBRC", "KC_RIGHT_BRACKET": "KC_RBRC"}
INPUT_METHOD = ("ja", "ko", "zh")
#: No font of the keyboard has the character: the keycap shows, and so types, one like it.
LOOKS_THE_SAME = {"\u02bc": "\u2019", "\u2024": ".", "\u02da": "\u00b0", "\u02c6": "^", "\u02cd": "_",
                  "\u2010": "-", "\ufdfc": "\u0631\u064a\u0627\u0644"}
#: Dead keys of Greek Polytonic: the keycap shows the accent, Windows names another character.
DEAD = {("gp-GR", "KC_MINUS")}


def _own_altgr(tag, row, level, typed):
    """An AltGr legend that is not the system's: Latin letters for Cherokee, syllables for Cree, and the digit
    that the keyboard types where the layout has none (it moves the character to Shift)."""
    return "altgr" in level and (tag in ("ck-US", "cr-CA") or row[3:].isdigit() and (
        typed == row[3:] or level == "shift_altgr"))


def _load(name):
    return yaml.load((LANG / name).read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


def _same(text):
    """One form for texts that are the same letters: composed, without ligatures."""
    return unicodedata.normalize("NFKC", "".join(LOOKS_THE_SAME.get(c, c) for c in text))


@unittest.skipUnless((LANG / "os_typed.yaml").is_file(), "needs the qmk_firmware checkout")
class SameAsTheSystemTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        config = (LANG.parent / "config.h").read_text(encoding="utf-8")
        if f'"{builtin_layout._table().table_fw_version}"' not in config:
            raise unittest.SkipTest("the preview data is exported from another firmware version")
        cls.layouts, cls.typed = _load("os_layouts.yaml")["languages"], _load("os_typed.yaml")

    def _compare(self, system):
        checked, wrong = 0, []
        self.addCleanup(builtin_layout._table.cache_clear)
        with unittest.mock.patch.object(builtin_layout, "_SYSTEM", system):
            builtin_layout._table.cache_clear()
            for tag, on in self.layouts.items():
                layout = self.typed[system].get((on.get(system) or {}).get(LAYOUT[system]))
                if layout is None or tag.startswith(INPUT_METHOD):
                    continue
                for name, spec in builtin_layout.keys(*tag.split("-")).items():
                    row = ROWS.get(name, name)
                    # macOS swaps these two for an ISO keyboard. KC_NONUS_HASH has no row.
                    if row not in layout["keys"] or (tag, row) in DEAD or system == "macos" and row in ("KC_GRAVE", "KC_NONUS_BACKSLASH"):
                        continue
                    for want, level in zip(layout["keys"][row], ("normal", "shift", "altgr", "shift_altgr")):
                        output = spec["output"].get(level)
                        # A dead key is not installed as one for every accent; and a keycap
                        # keeps its letter with Shift where the layout types nothing.
                        if output != "legend" or not want or unicodedata.category(want[0]) in ("Sk", "Mn") \
                                or unicodedata.category(want[0]) == "Co":
                            continue
                        got = user_lang_outputs.typed_text(spec[level])
                        if _own_altgr(tag, row, level, got):
                            continue
                        checked += 1
                        if _same(got) != _same(" " if want == "\u2423" else want):
                            wrong.append((tag, row, level, got, want))
        self.assertEqual(wrong, [])
        self.assertGreater(checked, 18000)

    def test_windows(self):
        self._compare("windows")

    def test_linux(self):
        self._compare("linux")

    def test_macos(self):
        self._compare("macos")


if __name__ == "__main__":
    unittest.main()
