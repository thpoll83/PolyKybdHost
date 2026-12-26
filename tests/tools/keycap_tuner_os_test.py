"""gen_keycap_tuner.os_keys: a layout's keys as one OS draws them (os_legends.yaml)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import gen_keycap_tuner as G  # noqa: E402
import oled_preview as op  # noqa: E402


class _Lang:
    """Column 0 is en-US, column 1 the layout; cells are plain text."""
    langs = ["en-US", "xx-XX"]

    def __init__(self, cols, replaced=()):
        self.cols, self.replaced = cols, replaced

    def set_os(self, os_name):
        pass

    def os_replaces(self, li, row, *variants):
        return any((row, v) in self.replaced for v in variants)

    def var(self, li, row, var):
        return self.resolve(self.cell(li, row, var))

    def cell(self, li, row, var):
        return self.cols[li].get((row, var))

    def resolve(self, v):
        return [ord(c) for c in v] if v else None


M = op.ROW["KC_M"]
Q = op.ROW["KC_Q"]
L = _Lang([{(M, op.VAR_SMALL): "m", (M, op.VAR_SHIFT): "M",
            (Q, op.VAR_SMALL): "q", (Q, op.VAR_SHIFT): "Q"},
           {(M, op.VAR_SMALL): "m", (M, op.VAR_SHIFT): "M", (M, op.VAR_ALTGR): "d",
            (Q, op.VAR_SMALL): "a", (Q, op.VAR_SHIFT): "b"}])
TOK = G.make_tok_for({})


class OsKeysTest(unittest.TestCase):

    def test_an_override_replaces_single_cells(self):
        keys = G.os_keys(L, 1, "xx-XX", {"xx-XX": {"linux": {"KC_Q": {"altgr": "z"}}}},
                         TOK, None, None)
        q = keys["linux"]["KC_Q"]
        self.assertEqual((q["base"]["tok"], q["shift"]["tok"], q["altgr"]["tok"]), ("a", "b", "z"))
        self.assertEqual(q["ov"], ["altgr"])   # the tuner shares the other cells with Windows

    def test_an_empty_base_draws_the_whole_key_from_en_us(self):
        keys = G.os_keys(L, 1, "xx-XX",
                         {"xx-XX": {"linux": {"KC_M": {"base": "", "altgr": "y"}}}}, TOK, None, None)
        m = keys["linux"]["KC_M"]
        self.assertTrue(m["base"]["fb"])
        self.assertEqual(m["base"]["tok"], "m")
        self.assertEqual(m["altgr"]["tok"], "y")   # the key's own AltGr cell is still drawn
        self.assertEqual(m["ov"], list(G.CELLS))   # the whole key is the OS's

    def test_a_key_without_a_legend_takes_what_en_us_has_on_that_os(self):
        # The ISO key: en-US shows < and > on Linux.
        lang = _Lang([L.cols[0], {}])
        legends = {"en-US": {"linux": {"KC_Q": {"base": "<", "shift": ">", "altgr": "z"}}}}
        for own in ({}, {"xx-XX": {"linux": {"KC_Q": {"base": ""}}}}):
            q = G.os_keys(lang, 1, "xx-XX", {**legends, **own}, TOK, None, None)["linux"]["KC_Q"]
            self.assertEqual((q["base"]["tok"], q["shift"]["tok"], q["altgr"]), ("<", ">", None))
        self.assertEqual(G.os_keys(L, 1, "xx-XX", legends, TOK, None, None), {})   # has a legend

    def test_a_preview_that_only_windows_hides_is_the_oss_own(self):
        windows = {"KC_Q": {"shift": dict(G.split_cps([98], TOK), sup=True)}}
        keys = G.os_keys(L, 1, "xx-XX", {"xx-XX": {"linux": {"KC_Q": {"base": "z"}}}},
                         TOK, None, None, windows)
        self.assertEqual(keys["linux"]["KC_Q"]["ov"], ["base", "shift"])

    def test_a_preview_that_repeats_the_base_letter_is_hidden_at_rest(self):
        # Spanish Q on Linux: only the AltGr cell is the OS's, q and Q come from en-US.
        lang = _Lang([L.cols[0], {}], replaced=[(Q, op.VAR_SMALL)])
        keys = G.os_keys(lang, 1, "xx-XX", {"xx-XX": {"linux": {"KC_Q": {"altgr": "@"}}}},
                         TOK, None, None)
        self.assertTrue(keys["linux"]["KC_Q"]["shift"]["sup"])
        lang = _Lang(L.cols, replaced=[(Q, op.VAR_SMALL)])
        keys = G.os_keys(lang, 1, "xx-XX", {"xx-XX": {"linux": {"KC_Q": {"altgr": "@"}}}},
                         TOK, None, None)
        self.assertFalse(keys["linux"]["KC_Q"]["shift"]["sup"])     # a and b

    def test_an_os_without_entries_is_left_out(self):
        self.assertEqual(G.os_keys(L, 1, "xx-XX", {}, TOK, None, None), {})


if __name__ == "__main__":
    unittest.main()
