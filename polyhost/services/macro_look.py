"""Which face a macro keycap draws with, and where its icon comes from.

A macro owns its whole keycap (QMK keeps the wrapped key in the low byte and
macro keycodes are 0x7700+, so it cannot ride a modifier). The firmware's
``render_macro_key()`` has three styles; two need a font decision:

* ``ICON``: a glyph above the caption, from the font packs this host ships.
* ``TEXT``: the caption at the largest face that fits, on the firmware's
  ladder: the two ``latinbig`` tiers, the resident face, then ``_Mid_``.

Qt-free: the editor and ``tools/macro_label_preview.py --check`` both use
it, keeping preview and keycap in agreement.
"""

from __future__ import annotations

import glob
import os

from polyhost.services import macro_label as ml

MID_FONT_SYMBOL = "NotoSans_Regular_Mid_19px7b"

# The `latinbig` tiers are emitted into supplementary PUA plane 15 rather than at native
# codepoints, because g_all_fonts is scanned front-to-back and the resident latin face
# is always in front -- a second face at the same codepoints could never be reached.
# These MUST match glyph_size_base[] in the firmware's base/legend_plan.c.
BIG_BASE = {"M": 0xF0000, "L": 0xF3000}


def load_ui_font(font_dir: str, filename: str, symbol: str):
    """One standalone UI face (_Small_ / _Mid_ / _Nano_) out of its committed header.

    Thin re-export of ``tools.gfx_font.load_ui_font``, which ``tools/oled_preview.py``
    also needs for HINT_MID -- one parser, so the two cannot disagree about the face
    they are drawing.
    """
    from tools.gfx_font import load_ui_font as _load

    return _load(font_dir, filename, symbol)


def default_pack_dir() -> str:
    """Where this repo keeps the font-pack bundles it ships to the keyboard."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "res", "fontpack")


def load_pack_fonts(pack_dir: str | None = None, bundles=None) -> list:
    """Every font in the shipped bundles, in ALL_FONTS priority order.

    Priority matters for exactly the reason it does on the keyboard: two fonts can
    cover one codepoint, and the lower global index is the one that draws.
    """
    from polyhost.services import fontpack_reader as fr

    pack_dir = pack_dir or default_pack_dir()
    fonts = []
    for path in sorted(glob.glob(os.path.join(pack_dir, "*.plyf"))):
        stem = os.path.splitext(os.path.basename(path))[0]
        if bundles is not None and stem not in bundles:
            continue
        try:
            pack = fr.decode_pack_file(path, name_hint=stem)
        except Exception:
            continue     # a bundle we cannot read is one the picker simply omits
        for f in pack.fonts:
            f.bundle = stem
            fonts.append(f)
    fonts.sort(key=lambda f: getattr(f, "global_index", 0))
    return fonts


def find_glyph(fonts, cp: int):
    """The (font, glyph) that would draw `cp`, front-to-back. None if nothing does.

    Mirrors kdisp_gfx_glyph_font: the FIRST font covering the codepoint with a drawable
    glyph wins, and a gap record (all-zero) is skipped rather than treated as a hit --
    that is what makes a shadowed-glyph dedupe invisible to a reader.
    """
    for f in fonts:
        if not (f.first <= cp <= f.last):
            continue
        g = f.glyphs[cp - f.first]
        if g["width"] or g["height"]:
            return f, g
    return None


def bbox(text: str, fonts, base: int = 0):
    """Ink box of `text` drawn through `fonts`, with `base` added to each codepoint.

    `fonts` is a LIST tried front-to-back per glyph: `latinbig` has twelve
    sub-fonts per tier, and an accented caption spans two.

    All-or-nothing like ``glyph_size_remap()``: one missing glyph rejects the
    tier, since mixing faces would mix baselines.

    Returns (xmin, xmax, ymin, ymax) relative to the pen origin, or None.
    """
    x = 0
    box = None
    for ch in text:
        hit = find_glyph(fonts, ord(ch) + base)
        if hit is None:
            return None
        g = hit[1]
        if not (g["width"] and g["height"]):
            x += g["xAdvance"]
            continue
        l, r = x + g["xOffset"], x + g["xOffset"] + g["width"] - 1
        t, b = g["yOffset"], g["yOffset"] + g["height"] - 1
        box = (l, r, t, b) if box is None else (min(box[0], l), max(box[1], r),
                                                min(box[2], t), max(box[3], b))
        x += g["xAdvance"]
    return box


def caption_ladder(pack_fonts, resident_fonts=None, mid_font=None, nano_font=None):
    """The faces ``render_macro_key()`` tries for STYLE_TEXT, biggest first.

    Each entry is (fonts, base, name); a tier is a list of sub-fonts. The big
    tiers are in a PACK bundle and absent without one, so the resident face is
    on the list.
    """
    out = []
    for tier in ("L", "M"):
        base = BIG_BASE[tier]
        tier_fonts = [f for f in pack_fonts if f.first >= base and f.last < base + 0x3000]
        if tier_fonts:
            out.append((tier_fonts, base, f"latinbig {tier}"))
    if resident_fonts:
        out.append((list(resident_fonts), 0, "resident"))
    if mid_font is not None:
        out.append(([mid_font], 0, "mid"))
    if nano_font is not None:
        out.append(([nano_font], 0, "nano"))
    return out


def plan_caption(text: str, ladder, panel_w: int = ml.PANEL_W, panel_h: int = ml.PANEL_H):
    """Pick the first tier on the ladder whose ink fits the panel.

    Returns (fonts, base, box, name) or None. None means even the smallest face
    overflows, which the firmware treats as "nothing to draw here" and falls back to a
    captioned style -- an empty keycap being worse than the small one it replaced.
    """
    if not text:
        return None
    for fonts, base, name in ladder:
        box = bbox(text, fonts, base)
        if box is None:
            continue
        if (box[1] - box[0] + 1) <= panel_w and (box[3] - box[2] + 1) <= panel_h:
            return fonts, base, box, name
    return None


def load_render_fonts(font_dir: str | None = None, pack_dir: str | None = None):
    """The best available model of the keyboard's ``g_all_fonts``.

    The first of these that can be read, and its name:

    * "headers": the firmware's committed headers (``load_all_fonts()``), which need a
      qmk_firmware checkout beside this repo;
    * "shipped": the exported resident fonts in ``res/preview`` with the ``.plyf``
      bundles. An installed host uses these;
    * "packs": the ``.plyf`` bundles alone, without the resident fonts. A glyph missing
      from them can still be on the keyboard.

    ⚠️ UNIONED: headers first (their priority decides what they cover), shipped
    bundles appended. The shipped bundles can be AHEAD of the checkout. Appending only adds
    hits; find_glyph returns the first covering font.
    """
    font_dir = font_dir or ml.default_font_dir()
    packs = load_pack_fonts(pack_dir)
    try:
        from tools.gfx_font import load_all_fonts
        fonts = load_all_fonts(font_dir)
        if fonts:
            # Still "headers": the value tells the caller the RESIDENT faces were
            # visible, which is what makes a "no glyph" warning safe to show. The
            # appended bundles only widen what was found, never what was shadowed.
            return fonts + packs, "headers"
    except Exception:
        # Deliberately swallowed: no qmk_firmware checkout beside this repo is the
        # NORMAL case for an installed host, and the shipped fonts cover it.
        pass
    if pack_dir is None:
        try:
            from polyhost.services.preview_data import PreviewData
            shipped = PreviewData()
            if (shipped.dir / "resident.plyf").exists():
                return shipped.load_fonts()[0], "shipped"
        except Exception:
            pass     # the caller is told that it got the packs only
    return packs, "packs"
