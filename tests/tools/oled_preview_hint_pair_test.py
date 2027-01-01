"""The Shift and AltGr hints are laid out as a pair, not independently.

Both sit right of the base legend; per-language vertical offsets alone let tall
scripts draw the two through each other (`ne-NP` on `KC_RBRC`).

⚠️ Not fixable in the per-language tables (`lang/lut/`): the room depends on
the key's three glyph widths. `render_key()` (`keys_com/render_key.c`, mirrored
here) pulls the Shift hint left when the two ink boxes intersect in both axes.

⚠️ A Python model of C checked only against itself proves nothing, so the
cases are properties of the rendered ink: no overlap, nothing off the panel,
Shift never crosses the base's margin.

⚠️ The named keys are cases only while the firmware draws both hints on them. A
change of the AltGr legends can remove a hint, and a check for "no overlap" then
passes without checking anything. So each case first asserts what makes it a case.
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


class _RenderedKeys(unittest.TestCase):
    """The renderer and the language tables of the firmware checkout; no tests."""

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


@unittest.skipIf(TOOLS_ERR, TOOLS_ERR)
class HintPairTest(_RenderedKeys):
    # The two hints overlap on these keys when the Shift hint is not pulled left,
    # by 13 to 42 px (firmware 1.28.1).
    PULLED = [("te-IN", "KC_SEMICOLON"), ("ne-NP", "KC_RBRC"), ("hi-IN", "KC_P"),
              ("ne-NP", "KC_EQUAL"), ("hi-IN", "KC_K"), ("or-IN", "KC_LBRC"),
              ("si-LK", "KC_Q"), ("mr-IN", "KC_BACKSLASH")]

    # ⚠️ The pull alone does not separate these: with a full-size AltGr hint 16 to
    # 30 px still overlap. The half-size hint is what makes the room.
    NEEDS_HALF = [("si-LK", "KC_C"), ("si-LK", "KC_K"), ("bn-BD", "KC_Q")]

    def _both_hints(self, lang, kc):
        rep = self._report(lang, kc)
        for hint in ("shift", "altgr"):
            self.assertIn(hint, rep["box"], f"{lang} {kc} draws no {hint} hint, so "
                          "it is no longer a case: choose another key")
        return rep

    def test_the_two_hints_do_not_overlap(self):
        for lang, kc in self.PULLED + self.NEEDS_HALF:
            with self.subTest(lang=lang, kc=kc):
                rep = self._both_hints(lang, kc)
                self.assertEqual(rep["overlap_detail"]["shift^altgr"], 0)

    def test_no_key_of_any_layout_draws_two_legends_through_each_other(self):
        """Every key of every layout on every system, so a new collision shows without a
        case for it. km-KH [ (Linux) and si-LK [ overlapped until firmware 1.28.6."""
        self.addCleanup(self.L.set_os, None)
        for os_name in (None, "linux", "macos"):
            self.L.set_os(os_name)
            both, overlaps = 0, {}
            for lang in self.L.langs:
                for kc in op.ROW:
                    rep = self._report(lang, kc)
                    both += {"shift", "altgr"} <= set(rep.get("box", {}))
                    found = {k: px for k, px in rep["overlap_detail"].items() if px}
                    if found:
                        overlaps[lang, kc] = found
            with self.subTest(os=os_name or "windows"):
                self.assertGreater(both, 0, "no key draws both hints")
                self.assertEqual(overlaps, {})

    def test_pulling_the_shift_left_does_not_push_it_into_the_base(self):
        """The pull is floored at the base's own 2 px margin, so it can only ever
        spend space the base is not using."""
        for lang, kc in self.PULLED + self.NEEDS_HALF:
            with self.subTest(lang=lang, kc=kc):
                rep = self._both_hints(lang, kc)
                self.assertEqual(rep["overlap_detail"]["base^shift"], 0)

    def test_pulling_the_shift_left_does_not_push_it_off_the_panel(self):
        """A hint that cleared the other one by leaving the keycap would be worse
        than the collision -- and this is the direction the floor does NOT bound."""
        for lang, kc in self.PULLED + self.NEEDS_HALF:
            with self.subTest(lang=lang, kc=kc):
                rep = self._both_hints(lang, kc)
                self.assertEqual(rep["oob"]["shift"], 0)


@unittest.skipIf(TOOLS_ERR, TOOLS_ERR)
class HalfSizeAltGrTest(_RenderedKeys):
    """The AltGr hint is drawn at half size on the layouts that ask for it.

    ⚠️ WHICH layouts is DATA -- `{letter.altgrhalf}` in the firmware's language
    tables (`lang/lut/`) -- because AltGr ink height does not separate Arabic from
    Latin (median 20 vs 21 px). These cases pin all four arms of the gate.
    """

    # in scope, a letter, and above the mark guard -> halves.
    HALVES = [("ps-AF", "KC_H"), ("ps-AF", "KC_K"),
              ("si-LK", "KC_C"), ("or-IN", "KC_R"), ("il-CA", "KC_A")]
    # The small letters of Devanagari and Bengali are 20 px, and the large ones 31 px.
    TWENTY_PX = [("bn-BD", "KC_D"), ("hi-IN", "KC_K"), ("sd-IN", "KC_P")]
    # Each of the three ways OUT of the gate, one fixture apiece.
    NOT_IN_SCOPE  = [("de-DE", "KC_Q"), ("de-DE", "KC_E"), ("fr-FR", "KC_E")]
    # ⚠️ DERIVED, not hardcoded. This used to be `ar-SA`, which opted in for
    # letters only -- until a tuning pass turned its SYMBOL row on too and the
    # fixture started asserting the opposite of the shipped data. The layout has
    # to be chosen from the spreadsheet at run time, or the test pins a snapshot.
    NOT_A_LETTER_KEYS = ["KC_1", "KC_SEMICOLON"]
    # te-IN KC_W is exactly as tall as the limit (8 px).
    MARKS = [("te-IN", "KC_W"), ("te-IN", "KC_S"), ("ps-AF", "KC_O"), ("ps-AF", "KC_I")]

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
                self.assertTrue(self._opted_in(lang, kc), "no longer opted in")
                self._assert_halved(lang, kc)

    def test_a_devanagari_or_bengali_hint_is_two_thirds_of_its_size(self):
        for lang, kc in self.TWENTY_PX:
            with self.subTest(lang=lang, kc=kc):
                self.assertTrue(self._opted_in(lang, kc), "no longer opted in")
                self.assertAlmostEqual(self._drawn_height(lang, kc), self._full_height(lang, kc) * 20 / 31, delta=2)

    def test_a_layout_that_did_not_opt_in_is_untouched(self):
        """A Latin AltGr glyph is the same HEIGHT as an Arabic one, so only the
        spreadsheet cell distinguishes these from the cases above."""
        for lang, kc in self.NOT_IN_SCOPE:
            with self.subTest(lang=lang, kc=kc):
                self.assertFalse(self._opted_in(lang, kc), "opted in now")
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
        """⚠️ Not a nicety: a 4 px combining mark halves to 2 px, which is a dot. The
        layout must have opted in, or the hint is full size without the guard."""
        for lang, kc in self.MARKS:
            with self.subTest(lang=lang, kc=kc):
                self.assertTrue(self._opted_in(lang, kc), "no longer opted in")
                self.assertLessEqual(self._full_height(lang, kc), op.ALTGR_HALF_MIN_INK_H)
                self._assert_full_size(lang, kc)

    def test_no_new_hint_is_one_px_over_the_mark_guard(self):
        """The mark guard rests on a gap between marks and letters: a hint 1 px taller
        than ALTGR_HALF_MIN_INK_H can be a mark that halving destroys. Only the layouts
        that opted in count, because the others never halve a hint. A cell that starts
        with HINT_BASE is never halved either."""
        found = set()
        for li, lang in enumerate(self.L.langs):
            for kc in op.ROW:
                alt = self.L.var(li, op.ROW[kc], op.VAR_ALTGR)
                if not self._opted_in(lang, kc) or not alt or alt[0] == op.HINT_BASE:
                    continue
                if ("altgr" in self._report(lang, kc).get("box", {})
                        and self._full_height(lang, kc) == op.ALTGR_HALF_MIN_INK_H + 1):
                    found.add((lang, kc))
        self.assertEqual(found, set(), "ALTGR_HALF_MIN_INK_H needs a decision")

    def _opted_in(self, lang, kc):
        """True when the layout halves the AltGr hints of this key's category."""
        name = kc[3:]
        cat = ("sym" if len(name) != 1 else "letter" if name.isalpha() else "num")
        return bool(self._flag(self.L, cat, self.L.langs.index(lang)))

    @staticmethod
    def _flag(L, cat, i):
        return op.get_setting(L, op.ALTGR_HALF[cat], i, op.VAR_ALTGR)

    def test_the_opted_in_set_is_the_scripts_it_claims(self):
        """The setting, read back: every layout that opted in has an Arabic, Syriac, Indic,
        Tibetan, Javanese, Canadian syllabic, cuneiform, Myanmar, Tai Lü, Glagolitic, Phags-pa,
        Ottoman or Avestan script, or is a Sami layout.
        Nothing else would catch a stray 1 on a Latin layout."""
        want = {"ar", "fa", "ur", "ku", "ps", "sd", "ug", "ks",   # Arabic script
                "hi", "mr", "ne", "bn", "te", "ta", "gu", "pa", "as",
                "kn", "ml", "or", "si",   # Indic, and Sinhala
                "dv", "nq",               # Thaana, N'Ko: settings from fa-IR
                "bo",                     # Tibetan: the AltGr+Shift hints (qmk#527)
                "iu", "il", "nt", "nk",   # Inuktitut: a syllable as hint on each letter
                "op",                     # Old Persian: the word signs
                "jw",                     # Javanese in its own script
                "sy", "md", "mj", "pe",   # Syriac, Mandaic, and Malay and Indonesian in Arabic script
                "sa", "kq", "bx", "dg", "mq", "jh", "jk",   # seven more languages in Devanagari
                "mb", "mv",               # Manipuri in Bengali script, Marathi in Modi script
                "my", "mw", "hn",         # Burmese, Mon and Shan: the Latin letter beside two letters
                "tu",                     # Tai Lü: three letters on most keys
                "cl", "pg",               # Glagolitic and Phags-pa: a small letter of another key
                "ot", "ae",               # Ottoman Turkish and Avestan: settings from fa-IR and sy-SY
                "se", "lj", "aj", "nj", "tj", "pj", "uj", "dj"}   # Sami (maintainer, 2026-12-30)
        on = {lang for i, lang in enumerate(self.L.langs)
              if self._flag(self.L, "letter", i)}
        self.assertTrue(on, "nothing opted in -- the row is missing or empty")
        self.assertEqual({l for l in on if l[:2] not in want}, {"az-IR", "uz-AF"})   # az-AZ and uz-UZ are Latin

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
