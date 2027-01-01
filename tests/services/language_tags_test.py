"""services/language_tags.py: what a tag means, and the search by name."""
import json
import unittest

from polyhost.services import lang_sets, language_tags


class LanguageTagsTest(unittest.TestCase):

    def test_what_a_tag_means(self):
        for tag, want in (
                ("te-ST", ("Telugu", "São Tomé & Príncipe", False)),
                ("la-VA", ("Latin", "Vatican City", True)),
                ("sr-Latn-RS", ("Serbian (Latin)", "Serbia", True)),
                ("eo-XX", ("Esperanto", "", False)),
                ("xx-YY", ("", "", False)),
                ("test", None)):
            self.assertEqual(language_tags.meaning(tag), want, tag)

    def test_search_by_name_own_name_country_and_tag(self):
        def tags(text):
            return [tag for tag, _label in language_tags.search(text)]
        self.assertEqual(language_tags.search("latin")[0], ("la-VA", "Latin, Vatican City: la-VA"))
        self.assertEqual(tags("latin"), ["la-VA", "ga-Latg-IE"])       # the language before the script
        self.assertEqual(tags("german aus"), ["de-AT"])
        self.assertIn("de-AT", tags("Deutsch"))
        self.assertEqual(tags("la-va"), ["la-VA"])
        self.assertIn("pt-ST", tags("sao tome"))         # typed without the accents
        self.assertEqual(tags("nig")[0], "pcm-NG")       # a language before a country
        self.assertEqual((tags("test"), tags(" ")), ([], []))

    def test_the_own_names_that_cldr_does_not_have(self):
        for name, tag in (("crnogorski", "cnr-ME"), ("gagana samoa", "sm-WS"),
                          ("qırımtatar tili", "crh-UA"), ("QIRIMTATAR TİLİ", "crh-UA")):
            self.assertIn(tag, [t for t, _label in language_tags.search(name)])

    def test_a_language_of_your_own(self):
        self.assertEqual(language_tags.own_tag([]), "qaa-ZZ")
        self.assertEqual(language_tags.own_tag(["qaa-AT", "", "la-VA", "qab-ZZ"]), "qac-ZZ")
        for tag, own in (("qaa-ZZ", True), ("qtz-Latn-XA", True), ("que-PE", False),
                         ("qu-PE", False), ("te-ST", False), ("test", False)):
            self.assertEqual(language_tags.is_own(tag), own, tag)
        for i in range(16):                          # a slot each
            lang_sets.tag_record(language_tags.own_tag([f"qa{c}-ZZ" for c in "abcdefghijklmnop"[:i]]))

    def test_every_entry_is_a_tag_with_names(self):
        data = json.loads(language_tags.FILE.read_text(encoding="utf-8"))
        for tag in data["pairs"]:
            self.assertTrue(lang_sets.TAG_RE.fullmatch(tag), tag)
            found = language_tags.meaning(tag)
            self.assertTrue(found.language and found.country and found.in_use, tag)

    def test_every_built_in_language_is_in_use(self):
        """scripts/build_language_names.py runs after a language is added."""
        tags = lang_sets.load_tags()
        for tag in tags[max(tags)]:
            self.assertTrue(language_tags.meaning(tag).in_use, tag)


if __name__ == "__main__":
    unittest.main()
