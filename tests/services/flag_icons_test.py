"""The drawn flag icons: which ship as files, which are drawn in memory, and when."""
import os
import unittest

from PIL import Image

from polyhost.services import flag_icons as fi
from polyhost.services import regional_flags as rf

FLAGS_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "polyhost", "res", "flags")
ALL = (1 << 64) - 1


class ShippedFilesTest(unittest.TestCase):
    def test_no_flag_with_a_block_list_ships_as_a_file(self):
        blocked = {f["id"] for f in rf.load()["flags"] if f.get("block")}
        self.assertTrue(blocked)
        for name in os.listdir(FLAGS_DIR):
            for fid in blocked:
                self.assertNotIn(fid, name, f"{name}: {fid} has a block list")

    def test_shipped_files_match_the_designs(self):
        # scripts/build_flag_icons.py --check
        files = fi.shipped_files(rf.load())
        self.assertLessEqual({f"custom-{fid}.png" for fid in ("yi", "ugaritic", "old-persian", "futhark", "gothic", "ogham")},
                             set(files))
        for name, fid in files.items():
            with Image.open(os.path.join(FLAGS_DIR, name)) as im:
                self.assertEqual(im.convert("RGBA").tobytes(), fi.render_rgba(fid), name)

    def test_no_stray_regional_file(self):
        files = fi.shipped_files(rf.load())
        for name in os.listdir(FLAGS_DIR):
            if name.startswith(fi.REGIONAL_PREFIX):
                self.assertIn(name, files)


class IconSourceTest(unittest.TestCase):
    def setUp(self):
        self.regional = rf.load()

    def test_no_bit_shows_the_usual_flag(self):
        self.assertIsNone(fi.regional_icon_source("caES", 0, self.regional))
        self.assertIsNone(fi.regional_icon_source("kuTR", 0, self.regional))

    def test_a_flag_without_a_block_list_is_a_file(self):
        self.assertEqual(fi.regional_icon_source("caES", ALL, self.regional),
                         ("file", "regional-senyera.png"))

    def test_a_flag_with_a_block_list_is_drawn_in_memory(self):
        self.assertEqual(fi.regional_icon_source("kuTR", ALL, self.regional), ("draw", "kurdistan"))
        self.assertEqual(fi.regional_icon_source("zgMA", ALL, self.regional), ("draw", "amazigh"))

    def test_a_reused_country_glyph_shows_that_country(self):
        self.assertEqual(fi.regional_icon_source("frNC", ALL, self.regional), ("country", "NC"))
        self.assertEqual(fi.regional_icon_source("zhTW", ALL, self.regional), ("country", "TW"))

    def test_only_the_flags_bit_counts(self):
        senyera = next(f["bit"] for f in self.regional["flags"] if f["id"] == "senyera")
        self.assertIsNone(fi.regional_icon_source("caES", ALL ^ (1 << senyera), self.regional))
        self.assertIsNone(fi.regional_icon_source("deDE", ALL, self.regional))

    def test_every_regional_flag_has_a_way_to_be_shown(self):
        for f in self.regional["flags"]:
            lang = f["langs"][0].replace("-", "")
            self.assertIsNotNone(fi.regional_icon_source(lang, 1 << f["bit"], self.regional), f["id"])


if __name__ == "__main__":
    unittest.main()
