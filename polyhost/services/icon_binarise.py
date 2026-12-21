"""Turn ANY raster or vector icon into the 1-bit ink a 72x40 keycap can draw.

⚠️ THE CONVERSION IS CHOSEN PER ICON: no single rule works. Over the six
LibreOffice marks plus the Debian logo at 38x38:

  * ALPHA SILHOUETTE: all six LibreOffice icons become the same 94.5%-lit
    blob, but it is right for a two-tone logo on transparency;
  * LUMA (dark linework lit, over white): 1.9% lit (Draw, blank) to 56.6%;
  * ADAPTIVE Otsu inside the silhouette: recovers content icons, destroys the
    Debian spiral.

So all are rendered and scored; 6 of 7 come out legible and distinguishable.

⚠️ A smooth full-colour gradient (LibreOffice Draw) has no good 1-bit
reading; `choose()` returns its best attempt with the score, and `MIN_SCORE`
is the floor a caller can decline at.
"""

from __future__ import annotations

import logging

log = logging.getLogger('PolyHost')

# Reject a candidate outside this lit range before scoring: above is a filled
# blob, below has lost the icon (LibreOffice silhouettes 94.5%, Draw luma 1.9%).
# 0.70: no winning render of 116 real icons exceeds
# 0.623 lit, and it refuses a flat filled disc (0.763), the "does not survive
# 1-bit" fixture in `app_icons_test`.
MAX_LIT = 0.70
MIN_LIT = 0.04

# The lit fraction a legible keycap icon tends to have. Scoring peaks here and
# falls off either side, so a candidate that is merely *inside* the bounds above
# still loses to one with a healthier balance of ink to ground.
IDEAL_LIT = 0.35

# The lit-balance falls to zero this far either side of `IDEAL_LIT` (a SOFT
# preference). The 0.50-0.70 band is flat on the 22-icon judged set; below 0.50
# readable sparse marks are refused (GNOME Dictionary's `a` inks 5.5%).
LIT_WIDTH = 0.55

# Ink filling this much of its bounding box is a RECTANGLE, not a mark (see
# `survives` in `score()`). Over 1064 renders of 116 icons it rejects 10, all
# `alpha` silhouettes at or past `MAX_LIT`; the highest it admits is 0.836.
MAX_FILL = 0.95

# Below this, `choose()` found nothing worth drawing: a wrong mark is worse
# than none.
#
# ⚠️ Taken where the data separates, re-derived after each `score()` change
# over 116 real icons plus the synthetic fixtures:
#
#     fixtures   checkerboard 0.000   fragments 0.037   blob REJECTED outright
#     real icons lowest 0.097, then 0.116, 0.175, 0.187 ... median 0.428
#
# 0.08 sits in the empty 0.037-0.097 band. Blobs are refused by `MAX_FILL`
# (a shape test), not by this floor.
MIN_SCORE = 0.08

# The long edge an icon is shrunk to before crossing the network: 4x the
# receiver's `app_icons.PROGRAM_ICON_BOX` (38). ⚠️ Not derived from it (import
# cycle); `tests/services/icon_transport_test.py` asserts the relation.
TRANSPORT_MAX_PX = 160



def _to_rgba(image):
    """`image` as an RGBA numpy array, or None."""
    try:
        import numpy as np
        return np.array(image.convert("RGBA"))
    except Exception as exc:
        log.debug("Could not read an icon as RGBA: %s", exc)
        return None


def alpha_coverage(image):
    """The icon's silhouette. Right for a monochrome glyph on transparency."""
    rgba = _to_rgba(image)
    return None if rgba is None else rgba[..., 3]


def luma_ink(image):
    """Dark linework lit, composited over white — the classic 1-bit reading."""
    try:
        import numpy as np
        from PIL import Image
        ground = Image.new("RGBA", image.size, (255, 255, 255, 255))
        flat = Image.alpha_composite(ground, image.convert("RGBA")).convert("L")
        return 255 - np.array(flat)
    except Exception as exc:
        log.debug("Could not take an icon's luma: %s", exc)
        return None


def _otsu(gray, mask):
    """The luminance that best splits `gray[mask]` in two.

    Written out to avoid OpenCV for one histogram.
    """
    import numpy as np
    values = gray[mask]
    if values.size == 0:
        return 128
    hist, _ = np.histogram(values, bins=256, range=(0, 256))
    total = values.size
    sum_total = float((np.arange(256) * hist).sum())
    weight_bg = 0
    sum_bg = 0.0
    best = (-1.0, 128)
    for level in range(256):
        weight_bg += int(hist[level])
        if weight_bg == 0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0:
            break
        sum_bg += level * float(hist[level])
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_total - sum_bg) / weight_fg
        variance = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if variance > best[0]:
            best = (variance, level)
    return best[1]


def adaptive_ink(image):
    """Split the icon's own pixels into ink and ground, and keep the minority.

    ⚠️ The MINORITY side is the ink, not the darker one: icons are as often
    light-on-colour as dark-on-light.
    """
    try:
        import numpy as np
        rgba = _to_rgba(image)
        if rgba is None:
            return None
        inside = rgba[..., 3] > 128
        if not inside.any():
            return None
        gray = np.array(image.convert("RGBA").convert("L")).astype("uint8")
        level = _otsu(gray, inside)
        dark = inside & (gray <= level)
        light = inside & (gray > level)
        ink = dark if dark.sum() <= light.sum() else light
        return (ink * 255).astype("uint8")
    except Exception as exc:
        log.debug("Could not take an icon's adaptive ink: %s", exc)
        return None


# Pre-dither adjustments. ⚠️ Required: bare Floyd-Steinberg on an app icon is
# noise at this size (fontconvert pairs the same stage with its dither).
DITHER_ADJUST = dict(normalize=True, sharpness=2.5, contrast=2.5)

# ⚠️ GAMMA DECIDES WHETHER A DITHER READS, and the right value differs per icon
# in opposite directions (Yaru, 38x38: Totem, Text Editor want 1.4-2.0,
# Calculator 0.5), so these are three scored candidates. The set maximised the
# mean best-dither score over 88 arts among all 3-tuples of a 12-point grid
# (0.317 vs 0.225 for one tuning).
DITHER_TUNINGS = (
    ("dither-lo", 0.5, 2.5),
    ("dither", 1.0, 2.5),
    ("dither-hi", 2.0, 3.5),
)

# Block size for `fidelity()`: about the feature size read on a 38 px keycap.
# 2 grades dither texture, 6 cannot separate gammas; 4 had the fewest weak
# matches over 87 Yaru arts.
FIDELITY_BLOCK = 4

# Coverage thresholds in `fidelity()`: a source block is INKED at half the
# darkest block; a render block is DRAWN with one lit pixel. Loose on purpose:
# coverage asks whether a region was drawn at all.
COVERAGE_INK = 0.5
COVERAGE_MIN = 0.05

# A majority-lit render is read INVERTED only when this share of its unlit
# pixels is enclosed by ink (glyph in a plate, not the page around a
# silhouette). Measured at 38x38: 13 silhouettes enclose 0.000, 20 real plate
# renders 0.098-0.555; 0.02 is ~5x from both.
ENCLOSED_MIN = 0.02

def dither_ink(image, box: int, gamma: float = 1.0, contrast: float = 2.5):
    """Error-diffused ink, dithered AT the target size. Keeps midtone AREAS.

    Thresholds lose a modern icon's body (coloured document, gradient sphere).
    Over 14 icons this wins on firefox, vlc, telegram, draw, writer, inkscape and
    loses to `adaptive` on vscode, mousepad, ubuntu, math: a fourth candidate.

    ⚠️ Dither at the final size (`box`): a downscale averages the diffusion back
    to grey and the re-threshold makes mush.

    ⚠️ Composited over WHITE, so ink is DARKNESS.

    ⚠️ **Offering BOTH grounds as candidates was MEASURED WORSE; do not
    re-propose it.** FS-over-black won on 6 of 12 icons and replaced clean
    `adaptive` line art with halftone, because `detail` rewards dither. See
    `docs/images/binarise.png` and `docs/generic-icons-plan.md` § E5.
    """
    try:
        import numpy as np
        from PIL import Image
        from polyhost.services import fontgen_dither as fd
    except Exception as exc:
        log.debug("Could not dither an icon: %s", exc)
        return None
    gray = luma_ink(image)
    if gray is None:
        return None
    rows = (gray > 0).any(1).nonzero()[0]
    cols = (gray > 0).any(0).nonzero()[0]
    if not len(rows) or not len(cols):
        return None
    ink = Image.fromarray(gray[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1])
    scale = min(box / ink.width, box / ink.height)
    ink = ink.resize((max(1, round(ink.width * scale)),
                      max(1, round(ink.height * scale))), Image.LANCZOS)
    small = np.asarray(ink).astype(np.float32) / 255.0
    adjust = dict(DITHER_ADJUST, gamma_val=gamma, contrast=contrast)
    fd.apply_adjustments(small, fd.DitherOpts(**adjust))
    h, w = small.shape
    # ⚠️ `_Bits` is reached for because it is the only bit buffer `dither()`
    # accepts and the module exposes no public constructor; the dither itself
    # goes through the public entry point.
    bits = fd._Bits(h * w)
    fd.dither(small, fd.DITHER_FLOYD_STEINBERG, bits)
    return np.array([bits.get(i) for i in range(h * w)],
                    dtype=bool).reshape(h, w)


def _thresholded(convert):
    """Adapt a coverage function to the (image, box) -> mask contract."""
    return lambda image, box: fit(convert(image), box)


# Each entry is (name, (image, box) -> bool mask). `dither` is last so that a
# tie goes to a thresholded reading, which has no texture to misread.
def _tuned_dither(gamma: float, contrast: float):
    def convert(image, box: int):
        return dither_ink(image, box, gamma=gamma, contrast=contrast)
    return convert


# The THRESHOLD reads -- each picks a cut and throws the midtones away.
THRESHOLD_CONVERSIONS = (
    ("alpha", _thresholded(alpha_coverage)),
    ("luma", _thresholded(luma_ink)),
    ("adaptive", _thresholded(adaptive_ink)),
)

# The DITHER reads -- each keeps the midtone AREAS, at a different gamma.
DITHER_CONVERSIONS = tuple(
    (name, _tuned_dither(gamma, contrast)) for name, gamma, contrast in DITHER_TUNINGS)

DITHER_NAMES = frozenset(name for name, _, _ in DITHER_TUNINGS)

CONVERSIONS = THRESHOLD_CONVERSIONS + DITHER_CONVERSIONS


def fit(coverage, box: int):
    """`coverage` cropped to its ink and scaled to fit `box`, as a bool array."""
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return None
    if coverage is None:
        return None
    rows = (coverage > 0).any(1).nonzero()[0]
    cols = (coverage > 0).any(0).nonzero()[0]
    if not len(rows) or not len(cols):
        return None
    ink = Image.fromarray(coverage[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1])
    scale = min(box / ink.width, box / ink.height)
    ink = ink.resize((max(1, round(ink.width * scale)),
                      max(1, round(ink.height * scale))), Image.LANCZOS)
    return np.array(ink) > 128


def reads_inverted(mask) -> bool:
    """True when `score()` will rate this mask's INVERSE rather than the mask.

    A majority-lit render is usually a picture with polarity flipped (a white
    `>_` in a black terminal plate). Named so `app_icons.mark_rank` can ask the
    same question.

    ⚠️ Not an error or a quality measure: on a white-on-black keycap the
    inverse is a big solid blob, so the caller prefers candidates without it.

    ⚠️ It CANNOT tell a dark plate from a filled silhouette: a dark plate with a
    knocked-out glyph (lit 0.723, enclosed 0.200) and a filled disc with a hole
    (0.737/0.158) are the same picture; si-safari is 0.727/0.188. A border-contact
    test was measured and REFUTED (0.800 vs 0.842). Do not re-propose it.
    """
    import numpy as np                                      # noqa: F401
    if mask is None or not mask.size or not mask.any():
        return False
    return bool(float(mask.mean()) > MAX_LIT
                and _enclosed_share(mask) >= ENCLOSED_MIN)


def score(mask) -> float:
    """How legible this 1-bit render is. Higher is better; <= 0 is unusable.

    Two HARD rejections and four terms:

    * **lit bounds**: past `MAX_LIT` a filled cell, below `MIN_LIT` gone;
    * **bbox fill**: ink filling `MAX_FILL` of its bounding box is a rectangle;
    * **detail**: share of lit pixels touching an unlit one, at a QUARTER power
      (it breaks ties; at full strength it decided everything);
    * **survives**: variance of 2x2 block means over that of a uniform field of
      the same density; ~1 for real ink, ~0 for a grey-reading halftone;
    * **balance**: zero `LIT_WIDTH` either side of `IDEAL_LIT`;
    * **spread**: share of ROWS and COLUMNS with ink (rejects thin fragments
      with an empty middle, e.g. Mousepad).

    ⚠️ `detail` at full strength is MAXIMISED BY TEXTURE and handed wins to
    `dither`: on the 22 judged Yaru icons it matched human picks 8 times, this
    scorer 16.

    ⚠️ **Refuted repairs; do not re-propose without new evidence:**

    * a **detail ceiling**: Power Statistics' dithered waveform (the top score)
      has detail 0.996;
    * **cohesion** (largest component share): 0.78-1.0 for both halftone and
      line art;
    * **stroke neighbourhood**: real dither reads 0.85-0.99 like line art; only
      a synthetic checkerboard reads 0, so synthetic tests mislead;
    * **bbox fill as a TERM**: agreement fell to 13/22; good as a yes/no only.

    ⚠️ `survives` scores sparse 1 px strokes lower (System Monitor 0.34 -> 0.10).
    Order is still right, but the bottom of the scale is compressed, hence the
    low `MIN_SCORE`.

    ⚠️ A HEURISTIC fitted to judged icons. Extend it with a term that separates
    an icon it gets wrong; do not tune constants until a favourite icon passes.
    """
    if mask is None or not mask.size or not mask.any():
        return -1.0
    import numpy as np
    lit = float(mask.mean())
    if reads_inverted(mask):
        # A majority-lit render is the same picture with polarity flipped; every term
        # reads ink as the minority, so measure the shape side (`fidelity()` uses the
        # absolute correlation likewise). Over 87 Yaru arts this changed 9 winners,
        # all dark-plate icons that had drawn a fragment of their background.
        #
        # ⚠️ GATED ON AN ENCLOSED HOLE: a filled silhouette's inverse is the page
        # around it and scored 0.43 for a FLAT DISC, past `MIN_SCORE`. See
        # `_enclosed_share`.
        mask = ~mask
        lit = float(mask.mean())
    if lit > MAX_LIT or lit < MIN_LIT:
        return -1.0
    ink = int(mask.sum())
    rows = np.flatnonzero(mask.any(1))
    cols = np.flatnonzero(mask.any(0))
    box_area = (rows[-1] - rows[0] + 1) * (cols[-1] - cols[0] + 1)
    if ink >= MAX_FILL * box_area:
        return -1.0
    padded = np.pad(mask, 1)
    surrounded = (padded[:-2, 1:-1] & padded[2:, 1:-1]
                  & padded[1:-1, :-2] & padded[1:-1, 2:])
    detail = float((mask & ~surrounded).sum()) / ink
    height, width = mask.shape[0] // 2 * 2, mask.shape[1] // 2 * 2
    blocks = mask[:height, :width].reshape(height // 2, 2, width // 2, 2)
    survives = float(blocks.mean(axis=(1, 3)).var()) / (lit * (1.0 - lit))
    balance = max(0.0, 1.0 - abs(lit - IDEAL_LIT) / LIT_WIDTH)
    spread = min(float(mask.any(1).mean()), float(mask.any(0).mean()))
    return detail ** 0.25 * survives * balance * spread


def _source_ink(image, shape):
    """The SOURCE as an ink map at `shape` -- darkness = ink, cropped like a render."""
    import numpy as np
    from PIL import Image
    rgba = image.convert("RGBA")
    flat = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    flat.alpha_composite(rgba)
    # ⚠️ DISTANCE FROM THE PAGE, not darkness: luma weights blue x0.07, so
    # Calculator's yellow half read 0.234 (nearly blank) and a render dropping it
    # scored 0.983. RGB Euclidean distance reads it 0.481; only the ranking of
    # block means matters, so it need not be perceptual.
    rgb = np.asarray(flat.convert("RGB")).astype("float32") / 255.0
    ink = np.sqrt(((1.0 - rgb) ** 2).sum(axis=2)) / np.sqrt(3.0)
    ink = ink * (np.asarray(rgba.split()[-1]).astype("float32") / 255.0 > 0.35)
    rows = np.flatnonzero(ink.any(1))
    cols = np.flatnonzero(ink.any(0))
    if not len(rows) or not len(cols):
        return None
    crop = ink[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]
    small = Image.fromarray((crop * 255).astype("uint8")).resize(
        (shape[1], shape[0]), Image.LANCZOS)
    return np.asarray(small).astype("float32") / 255.0


def _enclosed_share(mask) -> float:
    """Share of the UNLIT pixels that are a HOLE in the ink, not the page around it.

    Floods the unlit region from the border; what it cannot reach is enclosed.
    Separates a terminal plate with a knocked-out `>_` (read inverted) from a
    filled silhouette (refused); lit fraction and bbox fill cannot.
    """
    import numpy as np
    unlit = ~mask
    if not unlit.any():
        return 0.0
    reach = np.zeros_like(unlit)
    reach[0, :] |= unlit[0, :]
    reach[-1, :] |= unlit[-1, :]
    reach[:, 0] |= unlit[:, 0]
    reach[:, -1] |= unlit[:, -1]
    while True:
        grown = reach.copy()
        grown[1:, :] |= reach[:-1, :]
        grown[:-1, :] |= reach[1:, :]
        grown[:, 1:] |= reach[:, :-1]
        grown[:, :-1] |= reach[:, 1:]
        grown &= unlit
        if grown.sum() == reach.sum():
            break
        reach = grown
    return float((unlit & ~reach).sum()) / float(unlit.sum())


def _block_mean(field, size):
    height, width = field.shape
    tall, wide = height // size * size, width // size * size
    if tall < size or wide < size:
        return None
    return field[:tall, :wide].reshape(
        tall // size, size, wide // size, size).mean(axis=(1, 3))


def fidelity(mask, image, block: int = FIDELITY_BLOCK) -> float:
    """How well a render keeps the SOURCE's layout: |Pearson r| over coarse blocks.

    ⚠️ **`score()` never looks at the source**, so it can say a render is crisp
    but not that it is the right picture. Over 87 Yaru arts this puts a dither
    first on 65, `score()` on 36.

    ⚠️ **1 - MAE is DEGENERATE; do not go back to it**: sources are mostly
    light, so a BLANK render scored ~0.9. Correlation ignores offset and scale,
    so a constant render scores nothing.

    ⚠️ **ABSOLUTE value**: an inverted render keeps the shape (dark-plate icons);
    signed correlation refused 7 of 87.

    ⚠️ **Correlation cannot see a DROPPED PANEL, so `coverage` multiplies it**:
    of the blocks the source fills, how many got any ink. Calculator's
    `adaptive` (yellow half empty) went 0.983 -> 0.462, the dither 0.648
    ("calc degraded as the right side became invisible", hardware).

    ⚠️ Coverage uses **whichever polarity correlated**, or dark-plate icons read
    ~0.
    """
    import numpy as np
    if mask is None or not mask.size:
        return -1.0
    reference = _source_ink(image, mask.shape)
    if reference is None:
        return -1.0
    rendered = _block_mean(mask.astype("float32"), block)
    original = _block_mean(reference, block)
    if rendered is None or original is None:
        return -1.0
    centred = rendered.ravel() - rendered.mean()
    base = original.ravel() - original.mean()
    spread = float(np.sqrt((centred * centred).sum() * (base * base).sum()))
    if spread <= 1e-9:
        return -1.0
    correlation = float((centred * base).sum() / spread)
    drawn = (1.0 - rendered) if correlation < 0.0 else rendered
    inked = original >= COVERAGE_INK * float(original.max())
    if not inked.any():
        return abs(correlation)
    coverage = float((drawn[inked] > COVERAGE_MIN).mean())
    return abs(correlation) * coverage


def choose(image, box: int):
    """(mask, conversion name, score) for the best 1-bit reading of `image`.

    ⚠️ **TWO MEASURES.** `score()` decides whether a render is USABLE;
    `fidelity()` ranks the usable ones (clearing `MIN_SCORE`) by closeness to the
    source. Best score is the fallback when nothing clears it.

    ⚠️ This replaced a hardcoded `DITHER_PREFERENCE`; do not
    rebuild it. The preference for dither was a symptom of `score()` ranking
    crispness; with fidelity a dither wins 65 of 87 on merit.

    Returns (None, None, -1.0) when nothing renders. Callers wanting confident
    results compare against `MIN_SCORE`.
    """
    candidates = []
    for name, convert in CONVERSIONS:
        mask = convert(image, box)
        value = score(mask)
        if value > -1.0:
            candidates.append((mask, name, value))
    if not candidates:
        return None, None, -1.0
    usable = [c for c in candidates if c[2] >= MIN_SCORE] or candidates
    return max(usable, key=lambda c: fidelity(c[0], image))


def looks_like_svg(data: bytes) -> bool:
    """True for SVG bytes, including a file that opens with an XML prologue.

    ⚠️ ONE definition: `app_icons.render_os_overlay` and `shrink_for_transport`
    both route on it.
    """
    head = (data or b"")[:512].lstrip()
    return head.startswith(b"<?xml") or head.startswith(b"<svg") or b"<svg" in head


def shrink_for_transport(data: bytes, max_px: int = TRANSPORT_MAX_PX) -> bytes:
    """`data`, re-encoded smaller when it is a raster icon bigger than `max_px`.

    The forwarder sends app icons over the network; a 512x512 VS Code icon
    (220 KB) exceeded the window-report endpoint's input cap, so the report was
    refused. Shrink at the sender instead of raising the cap.

    ⚠️ NOT a binarisation: the receiver picks the conversion (`choose`), and the
    two machines may run different releases.

    ⚠️ SVG is returned untouched (small, and the receiver needs the vector).

    ⚠️ An over-size ICO/ICNS is FLATTENED to its largest frame; under the limit
    it passes through.

    Never raises: returns the original bytes on any error.
    """
    if not data or looks_like_svg(data):
        return data
    try:
        import io as _io

        from PIL import Image

        image = Image.open(_io.BytesIO(data))
        # ⚠️ No frame selection: Pillow opens a multi-frame .ico/.icns at its largest
        # frame. Setting `image.size = max(sizes)` broke ICNS (its sizes are 3-tuples)
        # and a 4.1 MB .icns was sent unshrunk and refused.
        image.load()
        if max(image.size) <= max_px:
            return data
        image = image.convert("RGBA")
        image.thumbnail((max_px, max_px), Image.LANCZOS)
        out = _io.BytesIO()
        image.save(out, format="PNG")
        # ⚠️ Returned even when BIGGER in bytes: the invariant is the bounded PIXEL
        # count the receiver decodes; both are far under the byte cap.
        return out.getvalue()
    except Exception:
        log.debug("Could not shrink a %d-byte icon for transport; sending as-is",
                  len(data), exc_info=True)
        return data
