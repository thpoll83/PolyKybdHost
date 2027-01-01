"""services/ime/chinese.py: small lists for the rules."""
import lzma
import os
import tempfile
import unittest

from polyhost.services.ime import chinese
from polyhost.services.ime.chinese import CANGJIE_LETTERS, Cangjie, Syllables, WordList

PINYIN = """\
=nh\t你好50 女孩60
an'\t安60
hao'\t好40 号50
lve'\t略70
ma'\t吗40
ni'\t你30 尼80
ni'hao'\t你好45 拟好90
ni'hao'ma'\t你好吗70
xi'\t西50
xi'an'\t西安55
xian'\t先45"""


def words(text):
    rows = [line.split("\t") for line in text.split("\n")]
    return WordList("\n".join("\t".join(r) for r in sorted(rows, key=lambda r: r[0].encode())).encode())


class WordListTest(unittest.TestCase):
    def test_every_key_is_found_and_no_other(self):
        found = words(PINYIN)
        self.assertEqual(len(found), 11)
        for line in PINYIN.split("\n"):
            key = line.split("\t")[0].encode()
            self.assertTrue(found.get(key), key)
            self.assertEqual(found.get(key + b"x"), [])
        self.assertEqual(found.get(b"ni'"), [(30, "你"), (80, "尼")])
        self.assertEqual((found.get(b"a"), found.get(b"zz")), ([], []))
        self.assertEqual((len(WordList(b"")), WordList(b"").get(b"a")), (0, []))


class SyllablesTest(unittest.TestCase):
    def setUp(self):
        self.engine = Syllables(words(PINYIN))

    def test_the_whole_text_then_its_beginnings(self):
        self.assertEqual(self.engine.candidates("nihao"),
                         [(5, "你好"), (5, "你号"), (5, "拟好"), (2, "你"), (2, "尼")])

    def test_an_unfinished_syllable(self):
        self.assertEqual(self.engine.candidates("nih")[0], (3, "你好"))
        self.assertEqual(self.engine.candidates("nihaom")[0], (6, "你好吗"))
        self.assertEqual(self.engine.candidates("n"), [(1, "你"), (1, "尼")])

    def test_first_letters(self):
        self.assertEqual(self.engine.candidates("nh"), [(2, "你好"), (2, "女孩")])

    def test_an_apostrophe_separates(self):
        self.assertEqual(self.engine.candidates("xian")[0][1], "先")
        found = self.engine.candidates("xi'an")
        self.assertEqual(found[0], (5, "西安"))
        self.assertNotIn("先", [t for _n, t in found])
        self.assertIn((3, "西"), found)

    def test_letters_that_make_nothing_stay(self):
        self.assertEqual(self.engine.candidates("nihaozz")[0], (5, "你好"))
        self.assertEqual(self.engine.candidates("zz"), [])
        self.assertEqual(self.engine.candidates(""), [])
        self.assertEqual(self.engine.candidates("'"), [])

    def test_the_other_spelling(self):
        self.assertEqual(self.engine.candidates("lue"), [(3, "略")])

    def test_picks_come_first_in_their_group(self):
        picked = {"nihao": ("拟好",), "ni": ("尼",), "xi": ("喜",)}
        found = self.engine.candidates("nihao", lambda r: picked.get(r, ()))
        self.assertEqual((found[0], found[3], found[4]), ((5, "拟好"), (2, "尼"), (2, "你")))
        self.assertIn((3, "喜"), self.engine.candidates("xi'an", lambda r: picked.get(r, ())))


class CangjieTest(unittest.TestCase):
    def setUp(self):
        self.engine = Cangjie(words("a\t日30\nab\t明40 冐90\nabac\t暝80\nb\t月35\nvnd\t好20"))

    @staticmethod
    def keys(code):
        return "".join(CANGJIE_LETTERS[ord(c) - ord("a")] for c in code)

    def test_the_code_then_longer_ones_then_its_start(self):
        self.assertEqual(self.engine.candidates(self.keys("ab")),
                         [(2, "明"), (2, "冐"), (2, "暝"), (1, "日")])
        self.assertEqual(self.engine.candidates(self.keys("vn")), [(2, "好")])

    def test_two_codes_in_a_row(self):
        self.assertEqual(self.engine.candidates(self.keys("vndab"))[0], (5, "好明"))
        self.assertEqual(self.engine.candidates(self.keys("abzz"))[0], (2, "明"))
        self.assertEqual(self.engine.candidates(self.keys("z")), [])

    def test_a_pick_comes_first(self):
        found = self.engine.candidates(self.keys("ab"), lambda r: ("冐",) if r == "日月" else ())
        self.assertEqual(found[:2], [(2, "冐"), (2, "明")])


class LoadTest(unittest.TestCase):
    """The lists are in the folder of the download."""

    def test_each_language_reads_its_list(self):
        lists = {"cn": "ni'\t你30", "tw": "ㄋㄧˇ'\t妳30", "cangjie": "onf\t你30"}
        with tempfile.TemporaryDirectory() as folder:
            for name, text in lists.items():
                with lzma.open(os.path.join(folder, name + ".txt.xz"), "wb") as f:
                    f.write(text.encode())
            for language, typed, found in (("zhCN", "ni", "你"), ("zhTW", "ㄋㄧˇ", "妳"),
                                           ("zhHK", CangjieTest.keys("onf"), "你")):
                self.assertEqual(chinese.load(language, folder).candidates(typed), [(len(typed), found)])

    def test_one_syllable_has_at_most_150_candidates(self):
        engine = Syllables(words("shi'\t" + " ".join(f"{chr(0x4e00 + i)}{i}" for i in range(400))))
        found = engine.candidates("shi")
        self.assertEqual(len(found), chinese.MAX_CANDIDATES)
        self.assertEqual(found[:2], [(3, "一"), (3, "丁")])


if __name__ == "__main__":
    unittest.main()
