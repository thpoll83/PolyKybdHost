"""The Shift and AltGr hints are laid out as a pair, not independently.

Both sit right of the base legend; per-language vertical offsets alone let tall
scripts draw the two through each other (every `ar-*` layout on `KC_F`).

⚠️ Not fixable in the per-language tables (`lang/lut/`): the room depends on
the key's three glyph widths. `render_key()` (`keys_com/render_key.c`, mirrored
here) pulls the Shift hint left when the two ink boxes intersect in both axes.

⚠️ A Python model of C checked only against itself proves nothing, so the
cases are properties of the rendered ink: no overlap, nothing off the panel,
Shift never crosses the base's margin.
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
    from polyhost.services import macro_label as ml
    TOOLS_ERR = ""
except Exception as exc:                              # pragma: no cover - env gate
    op = load_all_fonts = ml = None
    TOOLS_ERR = f"preview tools unavailable: {type(exc).__name__}: {exc}"


def _fw():
    """<fw>/keyboards/polykybd, or "" when there is no checkout beside this repo."""
    try:
        pk = checkout_dir()
    except Exception:
        return ""
    return pk if os.path.isdir(pk) else ""


@unittest.skipIf(TOOLS_ERR, TOOLS_ERR)
class HintPairTest(unittest.TestCase):
    # The keys the sweep found, worst first. Every one of these drew the two hints
    # through each other before the pair rule.
    COLLIDED = [("ar-SA", "KC_F"), ("ar-EG", "KC_F"), ("ar-AE", "KC_F"),
                ("bn-BD", "KC_D"), ("bn-BD", "KC_S"), ("bn-BD", "KC_K"),
                ("bn-BD", "KC_I"), ("bn-BD", "KC_C")]

    # ⚠️ The one the PULL ALONE could not fix: base 22 px + Shift 27 px + AltGr 37 px
    # will not fit a 72 px panel at full size, and the pull could only shrink it
    # (29 -> 22 px). Halving the AltGr hint is what closes it. Kept as its own case
    # so a change that reverted the halving would fail here and nowhere else.
    CANNOT_FIT = [("bn-BD", "KC_H")]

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
        """Render off-panel with a wide margin so clipped ink is still counted."""
        if lang not in self.L.langs:
            self.skipTest(f"{lang} not in this checkout's LUT")
        save = op.OVERSHOOT
        op.OVERSHOOT = 60
        try:
            rep = {}
            op.render_key(self.L, self.R, lang, kc, False, False,
                          channels=True, report=rep)
            return rep
        finally:
            op.OVERSHOOT = save

    def test_the_two_hints_no_longer_overlap(self):
        for lang, kc in self.COLLIDED:
            with self.subTest(lang=lang, kc=kc):
                rep = self._report(lang, kc)
                self.assertEqual(rep["overlap_detail"]["shift^altgr"], 0)

    def test_pulling_the_shift_left_does_not_push_it_into_the_base(self):
        """The pull is floored at the base's own 2 px margin, so it can only ever
        spend space the base is not using."""
        for lang, kc in self.COLLIDED + self.CANNOT_FIT:
            with self.subTest(lang=lang, kc=kc):
                rep = self._report(lang, kc)
                self.assertEqual(rep["overlap_detail"]["base^shift"], 0)

    def test_pulling_the_shift_left_does_not_push_it_off_the_panel(self):
        """A hint that cleared the other one by leaving the keycap would be worse
        than the collision -- and this is the direction the floor does NOT bound."""
        for lang, kc in self.COLLIDED + self.CANNOT_FIT:
            with self.subTest(lang=lang, kc=kc):
                rep = self._report(lang, kc)
                self.assertEqual(rep["oob"]["shift"], 0)

    def test_the_key_the_pull_alone_could_not_fix(self):
        """bn-BD KC_H: 29 px of overlap before the pair rule, 22 px after the pull
        alone, 0 once the AltGr hint is halved."""
        rep = self._report(*self.CANNOT_FIT[0])
        self.assertEqual(rep["overlap_detail"]["shift^altgr"], 0)


@unittest.skipIf(TOOLS_ERR, TOOLS_ERR)
class HalfSizeAltGrTest(HintPairTest):
    """The AltGr hint is drawn at half size on the layouts that ask for it.
⚠️ WHICH layouts is DATA -- `{letter.altgrhalf}` in the firmware's language tables (`lang/lut/`) -- and the
measurement is why: AltGr ink height does not separate Arabic from Latin
(median 20 vs 21 px), so it is a per-layout judgement; these cases pin all four
arms of the gate. The mark guard threshold is measured: an empty bin at 8 px
over the 318 distinct AltGr cells.
    cells.
    """

    # in scope, a letter, and above the mark guard -> halves.
    # ar-SA and the other ar-* layouts follow Windows Arabic (101) since firmware
    # 1.23.1 and have no AltGr letter on the Windows layer; ps-AF and sd-PK do.
    HALVES = [("ps-AF", "KC_H"), ("ps-AF", "KC_K"), ("sd-PK", "KC_H"),
              ("bn-BD", "KC_D"), ("bn-BD", "KC_H")]
    # Each of the three ways OUT of the gate, one fixture apiece.
    NOT_IN_SCOPE  = [("de-DE", "KC_Q"), ("de-DE", "KC_E"), ("fr-FR", "KC_E")]
    # ⚠️ DERIVED, not hardcoded. This used to be `ar-SA`, which opted in for
    # letters only -- until a tuning pass turned its SYMBOL row on too and the
    # fixture started asserting the opposite of the shipped data. The layout has
    # to be chosen from the spreadsheet at run time, or the test pins a snapshot.
    NOT_A_LETTER_KEYS = ["KC_1", "KC_SEMICOLON"]
    UNDER_THE_GAP = [("hi-IN", "KC_H"), ("hi-IN", "KC_K"), ("mr-IN", "KC_H")]

    def _drawn_height(self, lang, kc):
        """Ink height of the AltGr hint as render_key actually drew it.

        ⚠️ Height, not the box: `bbox()` and `draw()` differ by 1 px on a few
        glyph widths (the euro sign).
        """
        box = self._report(lang, kc)["box"]
        self.assertIn("altgr", box, f"{lang} {kc} draws no AltGr hint")
        return box["altgr"][3] - box["altgr"][2] + 1

    def _full_height(self, lang, kc):
        """The glyph's full-size ink height, measured straight off the renderer.

        ⚠️ Not `render_key` with halving disabled: that moves
        `ALTGR_HALF_MIN_INK_H`, so a mutation of the constant would move the
        reference too (mutation-checked).
        """
        li = self.L.langs.index(lang)
        alt = self.L.var(li, op.ROW[kc], op.VAR_ALTGR)
        self.assertIsNotNone(alt, f"{lang} {kc} has no AltGr cell")
        _xmn, _xmx, ymn, ymx = self.R.bbox(alt)
        return ymx - ymn + 1

    def _assert_halved(self, lang, kc):
        full, drawn = self._full_height(lang, kc), self._drawn_height(lang, kc)
        # ⚠️ NOT exactly ceil(n/2): the 2x2-OR downsample halves each glyph's own
        # offsets and extents, so where the ink lands in the merged pairs depends on
        # parity and can add a row (ar-AE KC_F: 21 px -> 11, not 10). Bound it within
        # 1 of the ideal rather than overfitting to the pixel arithmetic.
        self.assertGreaterEqual(full, 9, "fixture is below the mark guard")
        self.assertLessEqual(drawn, (full + 1) // 2 + 1)
        self.assertGreaterEqual(drawn, full // 2)

    def _assert_full_size(self, lang, kc):
        self.assertEqual(self._drawn_height(lang, kc), self._full_height(lang, kc))

    def test_an_opted_in_letter_key_halves_its_AltGr_hint(self):
        for lang, kc in self.HALVES:
            with self.subTest(lang=lang, kc=kc):
                self._assert_halved(lang, kc)

    def test_a_layout_that_did_not_opt_in_is_untouched(self):
        """A Latin AltGr glyph is the same HEIGHT as an Arabic one, so only the
        spreadsheet cell distinguishes these from the cases above."""
        for lang, kc in self.NOT_IN_SCOPE:
            with self.subTest(lang=lang, kc=kc):
                self._assert_full_size(lang, kc)

    def test_a_NON_letter_key_is_untouched_even_on_an_opted_in_layout(self):
        """The opt-in is per category (`{letter|num|sym.altgrhalf}`): a layout with
        letters opted in keeps full-size digit and symbol hints. The layout is
        looked up, not named."""
        for cat, kc in zip(("num", "sym"), self.NOT_A_LETTER_KEYS):
            lang = self._opted_in_for_letters_only(cat)
            if lang is None:                       # every letter layout opted in too
                continue                           # -- nothing left to assert
            with self.subTest(lang=lang, cat=cat, kc=kc):
                self._assert_full_size(lang, kc)

    def _opted_in_for_letters_only(self, cat):
        """A layout whose LETTER row is on, this category's row off, and whose key
        actually draws an AltGr hint tall enough for the mark guard to leave alone --
        otherwise `_assert_full_size` would pass for the wrong reason."""
        kc = dict(zip(("num", "sym"), self.NOT_A_LETTER_KEYS))[cat]
        for i, lang in enumerate(self.L.langs):
            if not self._flag(self.L, "letter", i) or self._flag(self.L, cat, i):
                continue
            alt = self.L.var(i, op.ROW[kc], op.VAR_ALTGR)
            if alt is None:
                continue
            _xmn, _xmx, ymn, ymx = self.R.bbox(alt)
            if ymx - ymn + 1 > op.ALTGR_HALF_MIN_INK_H:
                return lang
        return None

    def test_a_tiny_AltGr_MARK_is_left_alone(self):
        """⚠️ Not a nicety: a 4 px combining mark halves to 2 px, which is a dot. This
        is the guard that carries the Indic layouts -- their letter AltGr hints are
        mostly bare marks, at a median 4 px."""
        for lang, kc in self.UNDER_THE_GAP:
            with self.subTest(lang=lang, kc=kc):
                self._assert_full_size(lang, kc)

    def test_the_threshold_sits_in_the_histogram_gap(self):
        """The claim the mark guard rests on: no AltGr cell inks exactly 8 px tall, so
        moving the constant by one cannot reclassify anything. If this fails, a new
        language has landed in the gap and the constant needs re-deriving -- from the
        histogram, not by taste."""
        heights = set()
        for lang in self.L.langs:
            for kc in op.ROW:
                box = self._report(lang, kc).get("box", {})
                if "altgr" not in box:
                    continue
                heights.add(self._full_height(lang, kc))
        self.assertNotIn(op.ALTGR_HALF_MIN_INK_H + 1, heights)

    @staticmethod
    def _flag(L, cat, i):
        return op.get_setting(L, op.ALTGR_HALF[cat], i, op.VAR_ALTGR)

    def test_the_opted_in_set_is_the_scripts_it_claims(self):
        """The spreadsheet column, read back: every layout that opted in is an
        Arabic-script, Indic or Tibetan one. A stray 1 on a Latin layout is exactly the kind
        of thing a 160-column row invites, and nothing else would catch it."""
        want = {"ar", "fa", "ur", "ku", "ps", "sd", "ug", "ks",   # Arabic script
                "hi", "mr", "ne", "bn", "te", "ta", "gu", "pa", "as",
                "kn", "ml", "or", "si",   # Indic, and Sinhala
                "dv", "nq",               # Thaana, N'Ko: settings from fa-IR
                "bo"}                     # Tibetan: the AltGr+Shift hints (qmk#527)
        on = {lang for i, lang in enumerate(self.L.langs)
              if self._flag(self.L, "letter", i)}
        self.assertTrue(on, "nothing opted in -- the row is missing or empty")
        self.assertEqual({l for l in on if l[:2] not in want}, set())

    def test_all_three_rows_EXIST_even_the_one_nothing_uses(self):
        """⚠️ A row nothing has opted into still has to be in the spreadsheet -- the
        tuner can only offer a setting the sheet carries, so a row that silently went
        missing would make its checkbox a no-op. `{num.altgrhalf}` is exactly that
        case today, which is why this asserts EXISTENCE and not emptiness: an earlier
        version pinned "no layout has opted in yet", and the first tuning pass to set
        the symbol row turned that into a test asserting the opposite of the shipped
        data.
        """
        for cat in ("letter", "num", "sym"):
            with self.subTest(cat=cat):
                self.assertIn(cat, op.ALTGR_HALF)
                key = self.L.grid.get((op.ALTGR_HALF[cat], 1))
                self.assertEqual(key, "{%s.altgrhalf}" % cat, "settings row missing")

    def test_a_symbol_row_only_opts_in_where_the_letters_did(self):
        """The symbol row may be opted in only on a layout whose letters are too;
        a stray flag on a Latin layout shows here."""
        letters = {lang for i, lang in enumerate(self.L.langs)
                   if self._flag(self.L, "letter", i)}
        for cat in ("num", "sym"):
            on = {lang for i, lang in enumerate(self.L.langs)
                  if self._flag(self.L, cat, i)}
            with self.subTest(cat=cat):
                self.assertEqual(on - letters, set())


if __name__ == "__main__":
    unittest.main()
