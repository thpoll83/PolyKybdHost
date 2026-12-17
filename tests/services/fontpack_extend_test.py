"""Tests for the font-pack extend round-trip (polyhost.services.fontpack_extend).

Needs the [fontgen] deps (freetype-py/numpy) + a system TTF + the shipped
bundles; skips cleanly otherwise.  Builds a font from a TTF, splices it into a
shipped bundle, and verifies the result decodes valid with the new font intact
and the originals untouched.
"""
import glob
import os
import unittest

try:
    import numpy  # noqa: F401
    import freetype  # noqa: F401
    from polyhost.services import fontpack_extend as ext
    from polyhost.services import fontpack_reader as fpr
    from polyhost.services.fontgen import RenderOptions
    _ERR = None
except Exception as e:  # pragma: no cover
    _ERR = e

RES = os.path.join(os.path.dirname(__file__), "..", "..", "polyhost", "res", "fontpack")
_SYMBOL = os.path.join(RES, "symbol.plyf")


def _find_font():
    for pat in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/usr/share/fonts/**/*.ttf"):
        hits = glob.glob(pat, recursive=True)
        if hits:
            return hits[0]
    return None


_FONT = _find_font()


@unittest.skipIf(_ERR is not None, f"fontgen deps unavailable: {_ERR}")
@unittest.skipUnless(_FONT and os.path.exists(_SYMBOL), "no font / shipped bundle")
class ExtendRoundTripTest(unittest.TestCase):

    def test_render_packfont_sets_index(self):
        pf = ext.render_packfont(_FONT, codepoint_range=(0x41, 0x44),
                                 opts=RenderOptions(size=16), global_index=99, name="t")
        self.assertEqual(pf.global_index, 99)
        self.assertEqual(len(pf.glyphs), 4)

    def test_render_packfont_requires_one_source(self):
        with self.assertRaises(ValueError):
            ext.render_packfont(_FONT)            # neither
        with self.assertRaises(ValueError):
            ext.render_packfont(_FONT, codepoint_range=(1, 2), sequence="41")  # both

    def test_splice_adds_font_and_bumps_version(self):
        before = fpr.decode_pack_file(_SYMBOL, "symbol")
        gidx = max(f.global_index for f in before.fonts) + 1
        new = ext.render_packfont(_FONT, codepoint_range=(0x2190, 0x2193),
                                  opts=RenderOptions(size=24), global_index=gidx)
        data = ext.splice_into_bundle(_SYMBOL, new)
        after = fpr.decode_pack(data, "symbol")

        self.assertTrue(after.crc_ok)
        self.assertEqual(after.font_count, before.font_count + 1)
        self.assertEqual(after.content_version, before.content_version + 1)
        # new font intact
        spliced = next(f for f in after.fonts if f.global_index == gidx)
        self.assertEqual(spliced.glyphs, new.glyphs)
        clen = new.bitmap_content_len()
        self.assertEqual(spliced.bitmap[:clen], new.bitmap[:clen])
        # originals untouched
        for f0 in before.fonts:
            f1 = next(x for x in after.fonts if x.global_index == f0.global_index)
            self.assertEqual((f1.first, f1.last, f1.glyphs), (f0.first, f0.last, f0.glyphs))
        # ABI 3: the spliced bundle keeps the slot address it was built for.
        self.assertEqual((after.abi_version, after.load_addr), (before.abi_version, before.load_addr))

    def test_splice_keeps_an_abi2_pack_abi2(self):
        # An ABI 2 pack has no load address; re-encoding it as ABI 3 at address 0
        # would give a file no slot accepts.
        before = fpr.decode_pack_file(_SYMBOL, "symbol")
        v2 = fpr.encode_pack(before.fonts, before.content_version, abi_version=2)
        gidx = max(f.global_index for f in before.fonts) + 1
        new = ext.render_packfont(_FONT, codepoint_range=(0x2190, 0x2190),
                                  opts=RenderOptions(size=24), global_index=gidx)
        after = fpr.decode_pack(ext.splice_into_pack_bytes(v2, new), "symbol")
        self.assertEqual((after.abi_version, after.load_addr), (2, 0))

    def test_render_options_from_manifest(self):
        ro = ext.render_options_from_manifest(
            {"size": 18, "grayscale": True, "dither": "fs", "normalize": True,
             "invert": True, "edge": True, "outline": 1, "render_height": 40,
             "yadvance": 48, "max_width": 60, "weight": 500, "xshift": -12, "bits": 32,
             "gamma": 1.5, "contrast": 2.0, "exposure": 0.5, "sharpness": 1.0,
             "saturation": 0.3})
        self.assertEqual((ro.size, ro.render_mode, ro.outline, ro.height, ro.yadvance,
                          ro.max_width, ro.weight, ro.xshift, ro.bits),
                         (18, 1, 1, 40, 48, 60, 500, -12, 32))
        self.assertTrue(ro.normalize and ro.invert and ro.edge_preserve)
        self.assertEqual((ro.gamma_val, ro.contrast, ro.exposure, ro.sharpness,
                          ro.saturation_boost), (1.5, 2.0, 0.5, 1.0, 0.3))

    def test_render_options_preserves_explicit_zero(self):
        ro = ext.render_options_from_manifest({"size": 14, "gamma": 0, "contrast": 0})
        self.assertEqual((ro.gamma_val, ro.contrast), (0.0, 0.0))   # not folded to 1.0

    def test_render_options_defaults(self):
        ro = ext.render_options_from_manifest({"size": 14})
        self.assertEqual(ro.weight, -1)          # absent weight -> unset
        self.assertEqual(ro.bits, 1)             # absent bits -> 1-bit
        # tone knobs default to no-op
        self.assertEqual((ro.gamma_val, ro.contrast, ro.exposure, ro.sharpness,
                          ro.saturation_boost), (1.0, 1.0, 0.0, 0.0, 0.0))

    def test_peek_source_glyph_present_vs_absent(self):
        pf = ext.peek_source_glyph(_FONT, 0x41, {"size": 24})   # 'A' exists
        self.assertIsNotNone(pf)
        self.assertEqual(pf.first, 0x41)
        self.assertGreater(pf.glyphs[0]["width"], 0)
        # U+FDD0 is a permanent noncharacter — no font has a glyph for it
        self.assertIsNone(ext.peek_source_glyph(_FONT, 0xFDD0, {"size": 24}))

    def test_splice_replace_keeps_count(self):
        before = fpr.decode_pack_file(_SYMBOL, "symbol")
        victim = before.fonts[0]
        new = ext.render_packfont(_FONT, codepoint_range=(victim.first, victim.last),
                                  opts=RenderOptions(size=16),
                                  global_index=victim.global_index)
        data = ext.splice_into_bundle(_SYMBOL, new, content_version=42)
        after = fpr.decode_pack(data, "symbol")
        self.assertEqual(after.font_count, before.font_count)   # replaced, not added
        self.assertEqual(after.content_version, 42)
        self.assertTrue(after.crc_ok)


@unittest.skipIf(_ERR is not None, f"fontgen deps unavailable: {_ERR}")
@unittest.skipUnless(_FONT, "no system font")
class ReferenceRenderTest(unittest.TestCase):
    """preview_sheet's source-font reference column (fontpack_render)."""

    def setUp(self):
        from polyhost.services import fontpack_render as rd
        from polyhost.services.fontgen import RenderOptions
        self.rd = rd
        self.RO = RenderOptions

    def test_reference_glyph_image_present_vs_absent(self):
        img = self.rd.reference_glyph_image(_FONT, 0x41, self.RO(size=24))   # 'A'
        self.assertIsNotNone(img)
        self.assertGreater(img.width, 0)
        self.assertGreater(img.getextrema()[1], 0)        # has lit pixels
        # permanent noncharacter — no font has a glyph
        self.assertIsNone(self.rd.reference_glyph_image(_FONT, 0xFDD0, self.RO(size=24)))

    def test_reference_glyph_image_fits_height(self):
        img = self.rd.reference_glyph_image(_FONT, 0x41, self.RO(size=24), fit_h=80)
        self.assertEqual(img.height, 80)

    def test_preview_sheet_widens_with_reference(self):
        import polyhost.services.fontpack_reader as fpr
        from polyhost.services import fontgen
        new = fontgen.render_range(_FONT, 0x41, 0x43, self.RO(size=24))
        pack = fpr.Pack(1, 0, 1, 0, 0, True, [new])
        bare = self.rd.preview_sheet(pack, source_path=None, scale=3)
        withref = self.rd.preview_sheet(pack, source_path=_FONT,
                                        opts=self.RO(size=24), scale=3)
        self.assertGreater(withref.width, bare.width)     # reference column widens cells

    def test_reference_sequence_image(self):
        # the reference for a sequence-mode glyph is HarfBuzz-shaped (a flag's pack
        # codepoint isn't in the source font) — here "AB" from the system font
        img = self.rd.reference_sequence_image(_FONT, "41 42", self.RO(size=24))
        self.assertIsNotNone(img)
        self.assertGreater(img.width, 0)
        self.assertGreater(img.getextrema()[1], 0)       # has lit pixels
        self.assertIsNone(self.rd.reference_sequence_image(_FONT, "", self.RO(size=24)))

    def test_preview_sheet_sequence_reference(self):
        import polyhost.services.fontpack_reader as fpr
        from polyhost.services import fontgen
        new = fontgen.render_sequence(_FONT, "41", self.RO(size=24))   # 1 group → 1 glyph
        pack = fpr.Pack(1, 0, 1, 0, 0, True, [new])
        bare = self.rd.preview_sheet(pack, source_path=None, scale=3)
        withref = self.rd.preview_sheet(pack, source_path=_FONT, opts=self.RO(size=24),
                                        scale=3, sequence="41")
        self.assertGreater(withref.width, bare.width)     # sequence reference shown

    def test_color_font_renders_in_mono_mode(self):
        # a CBDT colour font (NotoColorEmoji) must render in mono (-g off) too, via
        # the fontTools path — not raise FreeType 'unimplemented feature'
        from polyhost.services import font_downloader as fdl
        from polyhost.services import fontpack_extend as ext
        ce = next((f for f in fdl.load_catalog() if "ColorEmoji" in f.filename), None)
        if ce is None or not fdl.is_downloaded(ce):
            self.skipTest("NotoColorEmoji not cached")
        src = fdl.local_path(ce)
        for rm in (0, 1):                                # mono and colour both work
            pf = ext.render_packfont(src, codepoint_range=(0x1F600, 0x1F600),
                                     opts=self.RO(size=20, render_mode=rm, bits=32),
                                     global_index=9)
            self.assertGreater(pf.glyphs[0]["width"], 0)


class LoadRenderSettingsTest(unittest.TestCase):
    """load_render_settings is pure-stdlib — runs even without the fontgen deps."""

    def test_missing_path_returns_empty(self):
        from polyhost.services import fontpack_extend as e
        self.assertEqual(e.load_render_settings("/no/such/file.json"), {})

    def test_non_dict_settings_returns_empty(self):
        import json
        import tempfile
        from polyhost.services import fontpack_extend as e
        p = os.path.join(tempfile.mkdtemp(), "bad.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"by_global_index": [1, 2, 3]}, f)   # not a dict
        self.assertEqual(e.load_render_settings(p), {})

    def test_shipped_loads(self):
        from polyhost.services import fontpack_extend as e
        m = e.load_render_settings()
        if not m:
            self.skipTest("no shipped render settings")
        self.assertTrue(any("source_file" in v for v in m.values()))

    def test_matra_records_carry_composite_and_seq_first(self):
        # The combining-mark/matra fonts (sequence groups starting with the dotted
        # circle U+25CC) must now advertise composite + seq_first explicitly, so the
        # host editor uses the field instead of inferring it.
        from polyhost.services import fontpack_extend as e
        m = e.load_render_settings()
        matra = [v for v in m.values()
                 if str(v.get("sequence", "")).strip().startswith("25CC")]
        if not matra:
            self.skipTest("no matra records in shipped settings")
        for v in matra:
            self.assertIs(v.get("composite"), True)
            self.assertIsInstance(v.get("seq_first"), int)


if __name__ == "__main__":
    unittest.main()
