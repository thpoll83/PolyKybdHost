"""The legends a keyboard draws per OS (`lang/os_legends.yaml` and the OS-aware keys of
keycode_helper.c), mirrored by `oled_preview.Lang` and `lang_demo`."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "tools"))

import lang_demo as ld                            # noqa: E402
import oled_preview as op                         # noqa: E402

Q = op.ROW["KC_Q"]


def _lang(cells, os_legends, suppressed=()):
    """en-US types q/Q; xx-XX has `cells` {variant: raw} on KC_Q."""
    L = object.__new__(op.Lang)
    L.named = {}
    L.langs = ["en-US", "xx-XX"]
    L.grid = {(Q, 2 + op.VAR_SMALL): "q", (Q, 2 + op.VAR_SHIFT): "Q"}
    L.grid.update({(Q, 6 + v): c for v, c in cells.items()})
    L.shift_suppressed = [("q", "Q"), *suppressed]
    L.os_legends = {"xx-XX": {"linux": {"KC_Q": os_legends}}}
    return L


def _text(cps):
    return None if cps is None else "".join(map(chr, cps))


class LangOsTest(unittest.TestCase):
    def test_only_the_selected_os_replaces_a_cell(self):
        L = _lang({0: "a", 1: "1", 3: "x"}, {"altgr": "y"})
        for block, want in ((None, "x"), ("windows", "x"), ("linux", "y"), (None, "x")):
            L.set_os(block)
            self.assertEqual(_text(L.var(1, Q, op.VAR_ALTGR)), want, block)

    def test_an_empty_entry_clears_the_cell(self):
        L = _lang({0: "a", 3: "x"}, {"altgr": ""})
        L.set_os("linux")
        self.assertIsNone(L.var(1, Q, op.VAR_ALTGR))

    def test_a_replaced_capital_drops_the_shift_preview(self):
        """The baked rule never saw this pair, so it is decided from the cells drawn."""
        L = _lang({0: "a", 1: "!"}, {"base": "ị", "shift": "Ị"})
        self.assertEqual(_text(op.shift_preview(L, 1, Q)), "!")
        L.set_os("linux")
        self.assertIsNone(op.shift_preview(L, 1, Q))

    def test_a_replaced_shift_that_is_no_capital_is_previewed(self):
        L = _lang({0: "ä", 1: "Ä"}, {"shift": "?"}, suppressed=[("ä", "Ä")])
        self.assertIsNone(op.shift_preview(L, 1, Q))
        L.set_os("linux")
        self.assertEqual(_text(op.shift_preview(L, 1, Q)), "?")

    def test_a_cleared_base_draws_the_whole_en_US_key(self):
        """Also when the column has a Shift legend of its own."""
        L = _lang({0: "a", 1: "!"}, {"base": ""})
        L.grid[(Q, 2 + op.VAR_SHIFT)] = "%"
        L.set_os("linux")
        self.assertEqual(_text(L.small(1, Q)[1]), "q")
        self.assertEqual(_text(op.shift_preview(L, 1, Q)), "%")


class CellSyntaxTest(unittest.TestCase):
    def test_plain_text_is_drawn_as_written(self):
        L = _lang({}, {})
        L.named = {"NAIRA_SIGN": [0x20A6]}
        for text, want in (("\\", "\\"), ('"', '"'), ("{ [", "{ ["), ("\\f", "\\f"),
                           ("NAIRA_SIGN", "₦"), ('U"a" NAIRA_SIGN', "a₦")):
            self.assertEqual(_text(L.resolve(op.os_cell(text, L.named))), want, text)

    def test_case_pair(self):
        for lo, up in ("aA", "äÄ", "łŁ", "šŠ", "žŽ", "ịỊ", "яЯ", "ђЂ", "σΣ"):
            self.assertTrue(op.case_pair(ord(lo), ord(up)), lo)
        for lo, up in ("a!", "Aa", "÷×", "ıİ", "1!", "ςΣ"):
            self.assertFalse(op.case_pair(ord(lo), ord(up)), lo)


HELPER = r'''
static inline const uint32_t* kc_os_gui_icon(void) {
    switch (kc_active_os()) {
        case POLY_OS_WINDOWS: return ICON_OS_WINDOWS;
        case POLY_OS_MACOS:   return TECHNICAL_COMMAND;
        case POLY_OS_LINUX_KDE: return ICON_OS_KDE;
        default:              return DINGBAT_BLACK_DIA_X;
    }
}
const uint32_t* keycode_to_static_text(uint16_t keycode) {
    switch (keycode) {
        case KC_HOME:   return ARROWS_LEFTSTOP;
        case KC_PAUSE:  return kc_os_is_apple() ? ICON_BRIGHT_UP : ICON_PAUSE_TEXT;
        case KC_LGUI:
        case KC_RGUI:   return (state_flags & MODS_AS_TEXT) != 0 ? (kc_os_is_apple() ? U"Opt" : U"GUI") : (kc_os_is_apple() ? TECHNICAL_OPTION : kc_os_gui_icon());
        case KC_OS_ICON: {
            switch (get_local_state()->active_os & POLY_OS_VALUE_MASK) {
                case POLY_OS_WINDOWS: return autom ? U"Win auto" : U"Win pin";
                default: return U"OS?";
            }
        }
    }
}
'''


class OsTextMapTest(unittest.TestCase):
    def test_each_os_has_the_keys_it_draws_differently(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "keycode_helper.c")
            with open(path, "w", encoding="utf-8") as f:
                f.write(HELPER)
            self.assertEqual(ld.parse_os_text_maps(path), {
                "WINDOWS": {"KC_LGUI": "ICON_OS_WINDOWS", "KC_RGUI": "ICON_OS_WINDOWS",
                            "KC_OS_ICON": 'U"Win auto"'},
                "MACOS": {"KC_PAUSE": "ICON_BRIGHT_UP", "KC_LGUI": "TECHNICAL_OPTION",
                          "KC_RGUI": "TECHNICAL_OPTION"},
                "LINUX_KDE": {"KC_LGUI": "ICON_OS_KDE", "KC_RGUI": "ICON_OS_KDE"}})

    def test_every_linux_desktop_draws_the_linux_block(self):
        for name in ld.OS_NAMES:
            want = {"WINDOWS": "windows", "MACOS": "macos", "ANDROID": None}.get(name, "linux")
            self.assertEqual(ld.os_block(name), want, name)
        self.assertIsNone(ld.os_block(None))


if __name__ == "__main__":
    unittest.main()
