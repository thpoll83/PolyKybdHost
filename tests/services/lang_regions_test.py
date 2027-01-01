import json
import os
import unittest

from polyhost.services.lang_regions import CUSTOM_FLAG, custom_flag, home_country, layout_note, region_of
from polyhost.services.regional_flags import _FLAGS_JSON, load


class HomeCountryTest(unittest.TestCase):
    def test_ja_us_belongs_to_japan(self):
        self.assertEqual(home_country("jaUS"), "JP")

    def test_an_ordinary_language_keeps_its_country(self):
        self.assertEqual(home_country("jaJP"), "JP")
        self.assertEqual(home_country("enUS"), "US")
        self.assertEqual(home_country("deAT"), "AT")


class LayoutNoteTest(unittest.TestCase):
    def test_ja_us_keeps_its_layout_code_in_the_label(self):
        self.assertEqual(layout_note("jaUS"), "US")

    def test_an_ordinary_language_has_no_note(self):
        self.assertEqual(layout_note("jaJP"), "")
        self.assertEqual(layout_note("enUS"), "")


class RegionTest(unittest.TestCase):
    def test_ja_us_is_listed_under_asia_beside_ja_jp(self):
        self.assertEqual(region_of("jaUS"), "Asia")
        self.assertEqual(region_of("jaJP"), "Asia")
        self.assertEqual(region_of("enUS"), "Americas")

    def test_the_hawaiian_override_still_wins(self):
        self.assertEqual(region_of("hwUS"), "Oceania")

    def test_ja_us_sorts_next_to_ja_jp(self):
        langs = ["enUS", "jaUS", "deDE", "jaJP", "koKR"]
        ordered = sorted(langs, key=home_country)
        self.assertEqual(abs(ordered.index("jaUS") - ordered.index("jaJP")), 1)



class CustomFlagTest(unittest.TestCase):
    def test_yiddish_draws_its_own_flag_not_israels(self):
        self.assertEqual(custom_flag("yiIL"), "yi")
        self.assertIsNone(custom_flag("heIL"))

    def test_ancient_languages_show_no_flag_of_a_state(self):
        self.assertEqual(custom_flag("utSY"), "ugaritic")
        self.assertEqual(custom_flag("opIR"), "old-persian")
        self.assertEqual([custom_flag(c) for c in ("fkSE", "gtUA", "ogIE")], ["futhark", "gothic", "ogham"])
        self.assertIsNone(custom_flag("arSY"))
        self.assertIsNone(custom_flag("faIR"))
        self.assertIsNone(custom_flag("svSE"))
        self.assertEqual([custom_flag(c) for c in ("cuRU", "cpEG", "vqAL")], ["church-slavonic", "coptic", "vithkuqi"])
        self.assertIsNone(custom_flag("arEG"))

    def test_every_flag_that_the_keyboard_draws_is_known_here(self):
        """A flag of the firmware is a regional flag or belongs to a language of CUSTOM_FLAG.
        Without the entry the tray shows the flag of the country."""
        with open(_FLAGS_JSON, encoding="utf-8") as f:
            drawn = set(json.load(f)["custom"]["ids"])
        self.assertIn("gothic", drawn)
        self.assertEqual(drawn - {f["id"] for f in load()["flags"]}, set(CUSTOM_FLAG.values()))

    def test_tamazight_has_no_drawn_icon(self):
        # The Amazigh flag is a regional flag; the host shows only national flags.
        self.assertIsNone(custom_flag("zgMA"))
        flags = os.path.join(os.path.dirname(__file__), "..", "..", "polyhost", "res", "flags")
        self.assertFalse(os.path.exists(os.path.join(flags, "custom-amazigh.png")))

    def test_yiddish_still_sorts_under_israel(self):
        self.assertEqual(home_country("yiIL"), "IL")

    def test_every_drawn_flag_has_a_bundled_icon(self):
        flags = os.path.join(os.path.dirname(__file__), "..", "..", "polyhost", "res", "flags")
        for fid in CUSTOM_FLAG.values():
            self.assertTrue(os.path.isfile(os.path.join(flags, f"custom-{fid}.png")), fid)


if __name__ == "__main__":
    unittest.main()
