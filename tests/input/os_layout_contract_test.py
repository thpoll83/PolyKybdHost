"""The host switches to the OS layout that the keycap legends are checked against.

tests/input/data/os_layouts.yaml is a byte-identical copy of qmk_firmware
keyboards/polykybd/lang/os_layouts.yaml: the reference layout per language and OS. The
firmware's CI compares every legend with that layout. If the host selected another one,
the keycaps would be wrong although the firmware check passes.
"""
import os
import sys
import unittest

import yaml

from polyhost.input.macos_input_source import _ID_HINTS
from polyhost.input.xkb_variants import XKB_VARIANTS

HERE = os.path.dirname(os.path.abspath(__file__))
FORCED = os.path.join(HERE, "..", "..", "polyhost", "res", "forced_country_match_linux.txt")


class OsLayoutContractTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, "data", "os_layouts.yaml"), encoding="utf-8") as f:
            cls.languages = yaml.safe_load(f)["languages"]

    def test_the_linux_variants(self):
        for tag, (layout, variant) in XKB_VARIANTS.items():
            with self.subTest(tag=tag):
                want = f"{layout}({variant})" if variant else layout
                self.assertEqual(self.languages[tag]["linux"]["xkb"], want)

    def test_a_language_without_a_variant_uses_its_country_or_a_listed_layout(self):
        forced = {}
        with open(FORCED, encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.startswith("#"):
                    country, layouts = line.strip().split("=", 1)
                    forced.setdefault(country.strip(), []).extend(x.strip() for x in layouts.split(","))
        for tag, entry in self.languages.items():
            if tag in XKB_VARIANTS or "none" in entry["linux"]:
                continue
            with self.subTest(tag=tag):
                lang, country = tag.lower().split("-")
                self.assertIn(entry["linux"]["xkb"], [country, lang, *forced.get(country, [])])

    @unittest.skipIf(sys.platform.startswith("linux") and not os.environ.get("DISPLAY"),
                     "win_helper needs pynput, which needs a display on Linux")
    def test_the_windows_layouts(self):
        from polyhost.input import win_helper
        pinned = {t: klid for t, (_culture, klid) in win_helper._LAYOUT_VARIANTS.items()}
        for tag, klid in [*pinned.items(), *win_helper._KLID_OVERRIDE.items()]:
            with self.subTest(tag=tag):
                self.assertEqual(self.languages[tag]["windows"]["klid"], klid)

    def test_the_macos_sources_of_languages_with_two_layouts(self):
        for tag in ("pl-PL", "pz-PL", "sr-RS", "rl-RS", "tr-TR", "tf-TR", "bg-BG", "bp-BG",
                    "el-GR", "gp-GR"):
            with self.subTest(tag=tag):
                self.assertEqual(self.languages[tag]["macos"]["source"],
                                 _ID_HINTS[tuple(tag.split("-"))][0])


if __name__ == "__main__":
    unittest.main()
