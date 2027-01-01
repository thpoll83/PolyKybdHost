"""services/user_lang_flags: each flag once, named by a built-in language."""
import json
import unittest
from pathlib import Path

from polyhost.services import user_lang_flags

SETS = Path(user_lang_flags.__file__).parent.parent / "res" / "lang_sets.json"


class UserLangFlagsTest(unittest.TestCase):
    def setUp(self):
        found = json.loads(SETS.read_text(encoding="utf-8"))
        self.codes = [code for s in found["sets"] for code in s["add"]]

    def test_each_country_once(self):
        found = user_lang_flags.choices([*self.codes, None])
        countries = {f["country"]: f["lang"] for f in found if "country" in f}
        drawn = [{"lang": lang, "name": name} for lang, name in (
            ("aeIR", "Avestan"), ("cuRU", "Church Slavonic"), ("cpEG", "Coptic"), ("eoXW", "Esperanto"),
            ("fkSE", "Futhark"), ("clBG", "Glagolitic"), ("gtUA", "Gothic"), ("gkGE", "Khutsuri"),
            ("mvIN", "Modi"), ("ogIE", "Ogham"), ("rvHU", "Old Hungarian"), ("ecIT", "Old Italic"),
            ("opIR", "Old Persian"), ("okMN", "Old Turkic"), ("otTR", "Ottoman"), ("pgCN", "Phags-pa"),
            ("utSY", "Ugaritic"), ("vqAL", "Vithkuqi"), ("yiIL", "Yiddish"))]
        self.assertEqual(found[len(countries):], drawn)
        self.assertEqual(countries["DE"], "deDE")
        self.assertIn(countries["FR"], self.codes)

    def test_a_regional_language_does_not_stand_for_its_country(self):
        for codes in (["caES", "esES"], ["esES", "caES"]):
            self.assertEqual(user_lang_flags.choices(codes), [{"lang": "esES", "country": "ES"}])

    def test_regional_flags_the_keyboard_may_show(self):
        found = user_lang_flags.choices(["caES", "esES"], 1)      # bit 0: Senyera
        self.assertEqual(found, [{"lang": "esES", "country": "ES"},
                                 {"lang": "caES", "name": "Senyera"}])


if __name__ == "__main__":
    unittest.main()
