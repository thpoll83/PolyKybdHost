"""services/ime/chinese.py: small lists for the rules, and the shipped lists."""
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


class ShippedListsTest(unittest.TestCase):
    """The first candidate, or one of the first ten."""

    def check(self, engine, first, top=()):
        for typed, text in first:
            self.assertEqual(engine.candidates(typed)[0], (len(typed), text), typed)
        for typed, text in top:
            self.assertIn(text, [t for _n, t in engine.candidates(typed)[:10]], typed)

    def test_pinyin(self):
        engine = chinese.load("zhCN")
        self.check(engine, [("nihao", "你好"), ("womingtianqushanghai", "我明天去上海"), ("xi'an", "西安"),
                            ("nvhai", "女孩"), ("lvse", "绿色"), ("shi", "是")],
                   [("zg", "中国"), ("zhongg", "中国")])
        found = engine.candidates("shi")
        self.assertEqual(len(found), chinese.MAX_CANDIDATES)
        self.assertEqual(len({t for _n, t in found}), len(found))

    def test_zhuyin(self):
        self.check(chinese.load("zhTW"), [("ㄋㄧˇㄏㄠˇ", "你好"), ("ㄒㄧㄝˋㄒㄧㄝ˙", "謝謝"), ("ㄓㄨㄥ ㄨㄣˊ", "中文"),
                                          ("ㄋㄧˇㄏ", "你好")])

    def test_cangjie(self):
        self.check(chinese.load("zhHK"), [(CangjieTest.keys("vnd"), "好"), (CangjieTest.keys("onf"), "你"),
                                          (CangjieTest.keys("onfvnd"), "你好")])


if __name__ == "__main__":
    unittest.main()
