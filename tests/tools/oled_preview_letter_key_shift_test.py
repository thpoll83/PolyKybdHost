"""A letter key whose Shift legend is not its capital keeps its Shift preview.

Most layouts set `{letter.hoffset}` / `{letter.voffset}` to HIDE for VAR_SHIFT:
on A-Z keys the preview only repeated the capital. But a few A-Z keys carry
something else under Shift -- AZERTY M is `,` and `?`, Greek Q is `;` and `:`,
seven Georgian keys type another letter -- and those were hidden with the
capitals. `render_key()` (keys_com/render_key.c, mirrored here) now places such a
preview at the symbol keys' position; the capitals stay dropped by the case-pair
rule (`shift_preview_redundant`).
"""
import os
import sys
import unittest
from polyhost.util.fw_checkout import checkout_dir, font_dir

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "tools"))
try:
    import oled_preview as op
    from gfx_font import load_all_fonts
    TOOLS_ERR = ""
except Exception as exc:                              # pragma: no cover - env gate
    op = load_all_fonts = None
    TOOLS_ERR = f"preview tools unavailable: {type(exc).__name__}: {exc}"


def _fw():
    try:
        pk = checkout_dir()
    except Exception:
        return ""
    return pk if os.path.isdir(pk) else ""


@unittest.skipIf(TOOLS_ERR, TOOLS_ERR)
class LetterKeyShiftPreviewTest(unittest.TestCase):
    SHOWN = [("fr-FR", "KC_M"), ("fr-BE", "KC_M"), ("el-GR", "KC_Q"),
             ("bg-BG", "KC_Q"), ("ka-GE", "KC_W")]
    # The capital of the base letter: still no preview.
    HIDDEN = [("fr-FR", "KC_A"), ("de-DE", "KC_Q"), ("ka-GE", "KC_A")]

    @classmethod
    def setUpClass(cls):
        pk = _fw()
        if not pk:
            raise unittest.SkipTest("no firmware checkout beside this repo")
        lang_dir = os.path.join(pk, "lang")
        if not op.lang_data_present(lang_dir):
            raise unittest.SkipTest("no language tables in this checkout")
        cls.R = op.Renderer(load_all_fonts(font_dir(pk)))
        cls.L = op.Lang(lang_dir, op.load_named_glyphs(
            os.path.join(pk, "lang", "named_glyphs.h")))

    def _report(self, lang, kc):
        if lang not in self.L.langs:
            self.skipTest(f"{lang} not in this checkout's LUT")
        rep = {}
        op.render_key(self.L, self.R, lang, kc, False, False, channels=True, report=rep)
        return rep

    def test_a_shift_legend_that_is_not_the_capital_is_previewed(self):
        for lang, kc in self.SHOWN:
            with self.subTest(lang=lang, kc=kc):
                rep = self._report(lang, kc)
                self.assertIn("shift", rep["box"])
                self.assertEqual(rep["oob"]["shift"], 0)
                self.assertEqual(rep["overlap"], 0)

    def test_the_capital_is_still_not_previewed(self):
        for lang, kc in self.HIDDEN:
            with self.subTest(lang=lang, kc=kc):
                self.assertNotIn("shift", self._report(lang, kc)["box"])
