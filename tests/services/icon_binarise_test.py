"""The 1-bit reading of a colour icon: the conversion set, the gate, and the
one known, unfixed weakness in the scorer.
"""
import unittest

import numpy as np

from polyhost.services import icon_binarise as ib


def _blob(size=38):
    m = np.zeros((size, size), dtype=bool)
    m[4:-4, 4:-4] = True
    return m


def _checkerboard(size=38):
    y, x = np.indices((size, size))
    return ((x + y) % 2).astype(bool)


def _line_art(size=38):
    m = np.zeros((size, size), dtype=bool)
    m[8, 6:-6] = True
    m[16, 6:-6] = True
    m[24, 6:-6] = True
    m[8:25, 6] = True
    return m


def _triangle(size=38):
    """A clean solid play triangle — GNOME Totem's best 1-bit reading."""
    m = np.zeros((size, size), dtype=bool)
    for y in range(4, size - 4):
        m[y, 6:6 + int(26 * (1 - abs(y - size // 2) / 15.0))] = True
    return m


def _scribble(size=38):
    """A high-detail threshold artefact — what Totem's `luma` reading actually is."""
    m = np.zeros((size, size), dtype=bool)
    for y in range(4, size - 4):
        x = 4 + int(y * 0.8)
        m[y, x:x + 2] = True
    m[6:14, 6:12] = True
    rng = np.random.default_rng(7)
    m[rng.integers(0, size, 70), rng.integers(0, size, 70)] = True
    return m


def _fragments(size=38):
    """Thin ink at the top and bottom with an empty middle — Mousepad's shape."""
    m = np.zeros((size, size), dtype=bool)
    m[2:5, 4:-4] = True
    m[-3, 4:-4] = True
    return m


class ConversionSetTest(unittest.TestCase):

    def test_the_SIX_conversions_are_three_thresholds_then_three_dithers(self):
        # ⚠️ Guards against re-adding Floyd-Steinberg over black: measured worse on
        # real icons (it replaced clean `adaptive` line art with halftone). See
        # docs/generic-icons-plan.md § E5 and docs/images/binarise.png.
        self.assertEqual([name for name, _ in ib.CONVERSIONS],
                         ["alpha", "luma", "adaptive",
                          "dither-lo", "dither", "dither-hi"])
        self.assertEqual(ib.CONVERSIONS,
                         ib.THRESHOLD_CONVERSIONS + ib.DITHER_CONVERSIONS)

    def test_the_three_dither_GAMMAS_span_both_directions(self):
        # ⚠️ The set is not spaced by taste. The right gamma is per icon and
        # points OPPOSITE ways — Totem/Text Editor/Weather want 1.4-2.0, the
        # Calculator wants 0.5 — so a single tuned default cannot serve both and
        # the low/mid/high spread is the whole reason there are three.
        gammas = [g for _, g, _ in ib.DITHER_TUNINGS]
        self.assertLess(min(gammas), 1.0)
        self.assertGreater(max(gammas), 1.0)
        self.assertIn(1.0, gammas)          # the tuning that shipped before

    def test_the_MID_tuning_is_the_one_that_shipped_alone(self):
        # Keeps the name `dither` meaning what it meant, so an old log line or a
        # stored choice still reads correctly.
        self.assertEqual(dict((n, (g, c)) for n, g, c in ib.DITHER_TUNINGS)["dither"],
                         (1.0, ib.DITHER_ADJUST["contrast"]))


def _source(shape, size=152):
    """A real RGBA source image, so `fidelity` has something to compare against."""
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shape(ImageDraw.Draw(image), size)
    return image


class FidelityTest(unittest.TestCase):
    """The measure that looks at the SOURCE — the one `score()` never had."""

    def _plate(self, draw, size):
        draw.rounded_rectangle([4, 4, size - 4, size - 4], 24, fill=(60, 60, 60, 255))
        draw.polygon([(size * 0.38, size * 0.28), (size * 0.38, size * 0.72),
                      (size * 0.72, size * 0.5)], fill=(250, 250, 250, 255))

    def test_a_faithful_render_outscores_an_unfaithful_one(self):
        # The whole point: `score()` grades the mask alone, `fidelity` grades it
        # against the picture it came from.
        image = _source(self._plate)
        masks = {name: convert(image, 38) for name, convert in ib.CONVERSIONS}
        best = max(masks, key=lambda n: ib.fidelity(masks[n], image))
        self.assertGreater(ib.fidelity(masks[best], image), 0.8)

    def test_an_INVERTED_render_is_EQUALLY_faithful(self):
        # ⚠️ Absolute value, and it is load-bearing rather than defensive: a
        # dark-plate icon reads correctly either way round and both keep the
        # proportions. Signed correlation refuses seven of the 87 Yaru arts for
        # nothing but the sign — Terminal, Dictionary, Backups among them.
        image = _source(self._plate)
        mask = dict(ib.CONVERSIONS)["adaptive"](image, 38)
        self.assertAlmostEqual(ib.fidelity(mask, image),
                               ib.fidelity(~mask, image), places=6)

    def test_a_BLANK_render_scores_NOTHING_not_almost_everything(self):
        # ⚠️ `1 - mean|render - source|` is degenerate: icon sources are mostly light,
        # so an empty render scores ~0.9.
        image = _source(self._plate)
        blank = np.zeros((38, 38), dtype=bool)
        self.assertEqual(ib.fidelity(blank, image), -1.0)
        self.assertEqual(ib.fidelity(np.ones((38, 38), dtype=bool), image), -1.0)

    def test_the_BLOCK_SIZE_is_the_scale_a_keycap_is_READ_at(self):
        # At 2px it grades the dither's texture rather than the picture (a dither
        # then wins only 56 of 87 Yaru arts against 65 at 4px); at 6 it stops
        # separating the gammas.
        self.assertEqual(ib.FIDELITY_BLOCK, 4)

    def test_the_SOURCE_is_cropped_to_its_INK_before_comparing(self):
        # ⚠️ A render is cropped to its ink and scaled, so the reference must be
        # cropped the same way; only a small shape in a large canvas shows it
        # (cropped 0.87, uncropped 0.10).
        image = _source(lambda d, s: d.ellipse(
            [s * 0.06, s * 0.06, s * 0.34, s * 0.34], fill=(20, 20, 20, 255)))
        grid = np.mgrid[0:38, 0:38]
        disc = np.sqrt((grid[0] - 18.5) ** 2 + (grid[1] - 18.5) ** 2) <= 17
        self.assertGreater(ib.fidelity(disc, image), 0.8)

    def test_a_SATURATED_COLOUR_is_ink_and_not_blank_paper(self):
        # ⚠️ The reference was `1 - luma`, which nearly ignores saturated yellow, so
        # GNOME Calculator's yellow half was dropped and the render still scored 0.983.
        image = _source(lambda d, s: (
            d.rectangle([0, 0, s // 2, s], fill=(70, 70, 70, 255)),
            d.rectangle([s // 2, 0, s, s], fill=(255, 222, 0, 255))))
        reference = ib._source_ink(image, (38, 38))
        grey, yellow = reference[:, :19].mean(), reference[:, 19:].mean()
        self.assertGreater(yellow, 0.4 * grey,
                           "a bright colour is ink, not paper")

    def test_a_render_that_DROPS_A_PANEL_is_not_perfectly_faithful(self):
        # ⚠️ Correlation is scale-invariant, so a render that blanks a region still
        # correlates ~1. `coverage` asks how many source-filled blocks got any ink.
        image = _source(lambda d, s: (
            d.rectangle([4, 4, s // 2 - 2, s - 4], fill=(40, 40, 40, 255)),
            d.rectangle([s // 2 + 2, 4, s - 4, s - 4], fill=(255, 210, 0, 255))))
        both = np.zeros((38, 38), dtype=bool)
        both[4:34, 4:17] = True
        both[4:34:2, 21:34:2] = True          # the second panel, as a texture
        dropped = both.copy()
        dropped[:, 19:] = False               # the same render minus that panel
        self.assertGreater(ib.fidelity(both, image), ib.fidelity(dropped, image))

    def test_COVERAGE_reads_the_polarity_that_CORRELATED(self):
        # ⚠️ Otherwise it refuses every dark-plate icon outright: there the ink
        # is deliberately where the source is LIGHT, so coverage measured on the
        # mask reads ~0 for a render that is entirely faithful. The absolute
        # correlation already accepts both readings; coverage has to follow it.
        image = _source(self._plate)
        mask = dict(ib.CONVERSIONS)["adaptive"](image, 38)
        self.assertGreater(ib.fidelity(mask, image), 0.0)
        self.assertAlmostEqual(ib.fidelity(mask, image),
                               ib.fidelity(~mask, image), places=6)

    def test_it_is_ROBUST_to_the_mask_being_a_different_shape(self):
        # A render is fitted to the box preserving aspect, so it is often not
        # square; the reference is cropped and resized to whatever it is.
        image = _source(self._plate)
        tall = np.zeros((38, 22), dtype=bool)
        tall[6:32, 4:18] = True
        self.assertGreater(ib.fidelity(tall, image), -1.0)


class PolarityTest(unittest.TestCase):
    """A dark plate with a glyph knocked out is a PICTURE, not a filled cell."""

    def _plate(self, size=38):
        """A terminal plate: lit everywhere but a `>_` knocked out of the middle."""
        m = np.ones((size, size), dtype=bool)
        m[0, 0] = m[0, -1] = m[-1, 0] = m[-1, -1] = False    # rounded corners
        for i in range(9):                                   # the `>`
            m[9 + i, 6 + 2 * i:10 + 2 * i] = False
            m[26 - i, 6 + 2 * i:10 + 2 * i] = False
        m[26:30, 24:34] = False                              # the `_`
        return m

    def _silhouette(self, size=38):
        """The thing `MAX_LIT` exists to refuse: a filled shape with no hole."""
        grid = np.mgrid[0:size, 0:size]
        centre = (size - 1) / 2.0
        return np.sqrt((grid[0] - centre) ** 2 + (grid[1] - centre) ** 2) <= size * 0.47

    def test_a_knocked_out_GLYPH_is_read_rather_than_refused(self):
        # ⚠️ `MAX_LIT` refused every majority-lit render, so plate icons (bash, the
        # root terminal) shipped a bare `>` fragment instead of the plate.
        plate = self._plate()
        self.assertGreater(plate.mean(), ib.MAX_LIT, "the fixture must be majority-lit")
        self.assertGreater(ib.score(plate), ib.MIN_SCORE)

    def test_a_FILLED_silhouette_is_still_refused(self):
        # ⚠️ The gate, and it is not defensive. Without it the flip readmits the
        # exact thing `MAX_LIT` was there for: a flat disc's inverse is the page
        # around it, which has structure of its own and scores 0.43 — past
        # `MIN_SCORE`, i.e. a confident offer to draw a blob on the ESC keycap.
        disc = self._silhouette()
        self.assertGreater(disc.mean(), ib.MAX_LIT)
        self.assertEqual(ib.score(disc), -1.0)

    def test_what_separates_them_is_an_ENCLOSED_HOLE_and_nothing_else(self):
        # Lit fraction and box fill cannot separate a silhouette from a plate;
        # enclosed unlit pixels can (silhouettes 0.000, plates 0.098 to 0.555 at 38x38).
        self.assertEqual(ib._enclosed_share(self._silhouette()), 0.0)
        self.assertGreater(ib._enclosed_share(self._plate()), ib.ENCLOSED_MIN)
        self.assertLess(ib.ENCLOSED_MIN, 0.098, "below the smallest real case")
        self.assertGreater(ib.ENCLOSED_MIN, 0.0, "above a single stray pixel")

    def test_a_hole_that_TOUCHES_THE_EDGE_is_the_page_not_a_hole(self):
        # The flood runs inward from the border, so a bite out of the side is
        # reachable and does not count — which is what a silhouette's background
        # is, seen from inside.
        bitten = np.ones((38, 38), dtype=bool)
        bitten[10:28, :8] = False
        self.assertEqual(ib._enclosed_share(bitten), 0.0)

    def test_the_flipped_render_is_scored_UNCHANGED_otherwise(self):
        # The flip is a reading of the same mask, not a second scoring path: the
        # plate scores exactly what its own inverse scores.
        plate = self._plate()
        self.assertAlmostEqual(ib.score(plate), ib.score(~plate), places=9)


class ChooseTest(unittest.TestCase):
    """`score()` gates, `fidelity()` ranks — and the gate comes first."""

    class _Stub:
        pass

    def _with(self, conversions, image=None):
        real = ib.CONVERSIONS
        try:
            ib.CONVERSIONS = conversions
            return ib.choose(image if image is not None else self._Stub(), 38)
        finally:
            ib.CONVERSIONS = real

    def test_the_MOST_FAITHFUL_usable_render_wins_not_the_HIGHEST_SCORING(self):
        # ⚠️ Pins the order so the old `DITHER_PREFERENCE` constant is not rebuilt:
        # `score()` ranks crispness and a human ranks recognisability. For a solid
        # disc, the crisp ring scores higher but the halftoned disc is right.
        image = _source(lambda d, s: d.ellipse(
            [s * 0.18, s * 0.18, s * 0.82, s * 0.82], fill=(45, 45, 45, 255)))
        radius = np.sqrt((np.mgrid[0:38, 0:38][0] - 18.5) ** 2
                         + (np.mgrid[0:38, 0:38][1] - 18.5) ** 2)
        ring = (radius > 12) & (radius < 14.5)
        halftone = (radius <= 14.5) & ((np.mgrid[0:38, 0:38][0]
                                        + np.mgrid[0:38, 0:38][1]) % 2 == 0)
        self.assertGreater(ib.score(ring), ib.score(halftone))          # argmax takes the ring
        self.assertGreater(ib.fidelity(halftone, image), ib.fidelity(ring, image))
        self.assertGreater(min(ib.score(ring), ib.score(halftone)), ib.MIN_SCORE)
        _, name, _ = self._with((("ring", lambda i, b: ring),
                                 ("disc", lambda i, b: halftone)), image)
        self.assertEqual(name, "disc")

    def test_a_render_BELOW_THE_GATE_never_wins_however_faithful(self):
        # ⚠️ The sub-gate render must be the more faithful one, or the test passes
        # with the gate deleted (caught by mutation). Two thin bands with an empty
        # middle correlate well and are still grain on a keycap.
        image = _source(lambda d, s: (
            d.rectangle([s * 0.10, s * 0.05, s * 0.90, s * 0.13], fill=(30, 30, 30, 255)),
            d.rectangle([s * 0.10, s * 0.92, s * 0.90, s * 0.95], fill=(30, 30, 30, 255))))
        self.assertLess(ib.score(_fragments()), ib.MIN_SCORE)
        self.assertGreaterEqual(ib.score(_line_art()), ib.MIN_SCORE)
        self.assertGreater(ib.fidelity(_fragments(), image),
                           ib.fidelity(_line_art(), image))
        _, name, _ = self._with((("usable", lambda i, b: _line_art()),
                                 ("faithful_junk", lambda i, b: _fragments())), image)
        self.assertEqual(name, "usable")

    def test_when_NOTHING_clears_the_gate_the_best_of_a_bad_lot_is_returned(self):
        # A caller drawing a mark it has no alternative for may take whatever
        # comes back — `app_icons` is the one that compares against MIN_SCORE.
        image = _source(lambda d, s: d.ellipse([4, 4, s - 4, s - 4],
                                               fill=(30, 30, 30, 255)))
        _, name, value = self._with((("a", lambda i, b: _fragments()),
                                     ("b", lambda i, b: _checkerboard())), image)
        self.assertIn(name, ("a", "b"))
        self.assertLess(value, ib.MIN_SCORE)

    def test_a_render_that_does_not_RENDER_is_dropped_before_ranking(self):
        # -1.0 means "nothing came back", and it must not reach `fidelity`.
        image = _source(lambda d, s: d.ellipse([4, 4, s - 4, s - 4],
                                               fill=(30, 30, 30, 255)))
        _, name, _ = self._with((("dead", lambda i, b: _blob()),
                                 ("live", lambda i, b: _line_art())), image)
        self.assertEqual(name, "live")

    def test_nothing_at_all_is_still_the_documented_triple(self):
        image = _source(lambda d, s: d.ellipse([4, 4, s - 4, s - 4],
                                               fill=(30, 30, 30, 255)))
        self.assertEqual(self._with((("dead", lambda i, b: _blob()),), image),
                         (None, None, -1.0))

class RefutedRepairsTest(unittest.TestCase):
    """Repairs implemented, measured against real icons, and dropped.

    ⚠️ Pinned because each is the obvious next idea and costs a full corpus run.
    """

    def test_a_DETAIL_CEILING_would_destroy_the_corpus_BEST_render(self):
        # A detail score peaking at a moderate value is refuted: 33 of 235 Yaru
        # winners sit above 0.95.
        waveform = np.zeros((38, 38), dtype=bool)
        for x in range(2, 36):
            waveform[19 + int(8 * np.sin(x / 3.0)), x] = True
        padded = np.pad(waveform, 1)
        surrounded = (padded[:-2, 1:-1] & padded[2:, 1:-1]
                      & padded[1:-1, :-2] & padded[1:-1, 2:])
        detail = float((waveform & ~surrounded).sum()) / waveform.sum()
        self.assertGreater(detail, 0.95)          # a legitimate high-detail mark

    def test_a_STROKE_NEIGHBOURHOOD_term_does_not_separate_them_either(self):
        # Neighbour share does not separate a real dither (0.85-0.99) from line art;
        # only a perfect checkerboard reads 0.
        def stroke(mask):
            p = np.pad(mask, 1)
            neigh = p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
            return float((mask & neigh).sum()) / float(mask.sum())

        rng = np.random.default_rng(0)
        realistic = rng.random((38, 38)) < 0.25
        self.assertGreater(stroke(realistic), 0.6)
        self.assertGreater(stroke(_line_art()), 0.9)

    def test_BBOX_FILL_is_a_REJECTION_and_not_a_scoring_term(self):
        # Multiplying by (1 - fill) lowered agreement with hand judgement (13 of 22
        # against 16): a compact solid mark can fill three quarters of its box.
        self.assertEqual(ib.score(_blob()), -1.0)
        puzzle = np.zeros((38, 38), dtype=bool)
        puzzle[8:30, 8:30] = True
        puzzle[2:10, 16:24] = True
        rows = np.flatnonzero(puzzle.any(1))
        cols = np.flatnonzero(puzzle.any(0))
        fill = puzzle.sum() / float((rows[-1] - rows[0] + 1) * (cols[-1] - cols[0] + 1))
        self.assertGreater(fill, 0.70)
        self.assertLess(fill, ib.MAX_FILL)
        self.assertGreater(ib.score(puzzle), ib.MIN_SCORE)


class GateTest(unittest.TestCase):

    def test_MIN_SCORE_is_what_makes_OS_FIRST_safe(self):
        # `app_icons.program_overlay` reads the OS icon before the catalog and
        # falls through on a reading below this floor. Without the gate a blob
        # would be drawn on ESC instead.
        self.assertGreater(ib.MIN_SCORE, 0.0)
        self.assertLess(ib.score(_blob()), ib.MIN_SCORE)



class MinScoreFloorTest(unittest.TestCase):
    """What MIN_SCORE must stay above, whatever it is set to: the bounds that
    make a move of the constant safe."""

    def test_it_still_refuses_the_two_measured_failures(self):
        # On the current scale, over 116 deduplicated real icons plus these
        # fixtures: checkerboard 0.000, fragments 0.037, and the lowest real
        # render 0.097. ⚠️ The blob is no longer one of these -- it is refused
        # OUTRIGHT by MAX_FILL, which is why this list lost an entry.
        self.assertLess(ib.score(_fragments()), ib.MIN_SCORE)
        self.assertLess(ib.score(_checkerboard()), ib.MIN_SCORE)

    def test_the_margin_above_them_is_a_SEPARATION_not_a_hair(self):
        # The fragments fixture is the nearest thing below the floor. 2x clear is
        # what stops the next "just a bit lower" landing on top of it.
        self.assertGreaterEqual(ib.MIN_SCORE, 2.0 * ib.score(_fragments()))

    def test_it_stays_below_every_REAL_icon_measured(self):
        # The lowest of the 116 was 0.097 (GNOME System Monitor's trace). A floor
        # above that starts refusing readable marks, which is the failure the
        # 0.25 value had: it refused GNOME Dictionary, Extensions, Games and
        # Empathy while each had a clean `adaptive` render available.
        self.assertLess(ib.MIN_SCORE, 0.097)

    def test_line_art_still_passes(self):
        # ⚠️ It passes with far less room than it used to -- 0.104 against 0.319
        # before the rewrite -- because `survives` cannot tell a 1px stroke from
        # a halftone at 2x2. That cost is documented beside the term; what must
        # not happen is the fixture dropping BELOW the floor.
        self.assertGreaterEqual(ib.score(_line_art()), ib.MIN_SCORE)

if __name__ == "__main__":
    unittest.main()
