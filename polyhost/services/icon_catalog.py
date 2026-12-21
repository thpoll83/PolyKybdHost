"""Fetch UI icons from an online catalog on demand, cache them, render keycaps.

`shortcut_icons` maps a label ("Save") to a concept (`save`); this turns a
concept into pixels for ANY catalog icon, without shipping a font. A `.plyf`
glyph must be chosen, built and reshipped in advance; this needs no firmware
change, since the result is an ordinary overlay.

⚠️ THE ICON OCCUPIES ONE CORNER AND THE REST OF THE FRAME IS BLANK: the
firmware's `copy_overlay_to_buffer` clears a courtyard around the overlay ink
only, so the legend stays beside the icon. A full-frame icon would erase it.

Catalog: Google Material Symbols (Apache-2.0), as used for the tray icons.

⚠️ Requested as a SERVER-SIDE SUBSET: the full variable font is 10.6 MB,
`icon_names=` returns 4.8 KB for twelve icons, rendering identically.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import urllib.parse
import urllib.request

from polyhost.util.https import ssl_context

CSS_ENDPOINT = "https://fonts.googleapis.com/css2"
FAMILY = "Material Symbols Outlined"

#: The `wght` axis Material Symbols is fetched at. At 400 Material inks 1.30x
#: Fluent at 36 px 1-bit, at 300 0.85x; both faces share a keycap row.
#:
#: WARNING: THE ENDPOINT QUANTISES: only 200 / 300 / 400 are served (250 returns
#: the 200 font). `res/overlay_sources/material_symbols.py` renders locally at
#: 250, which this path cannot; 200 is "too thin to survive the 1-bit/40 px
#: downscale", so 300.
MATERIAL_WEIGHT = 300

#: `opsz,wght,FILL,GRAD` in that order -- the CSS2 API wants registered (lower
#: case) axes first, then custom ones, each alphabetically, and rejects any
#: other ordering.
MATERIAL_AXES = "opsz,wght,FILL,GRAD@{opsz},{wght},0,0"
#: The optical size is the drawing height (clamped to the axis), so a 36 px icon
#: gets the design for that size. The endpoint serves fixed instances (36 and 40
#: return the same font).
MATERIAL_OPSZ_MIN, MATERIAL_OPSZ_MAX = 20, 48


def material_opsz(height: int) -> int:
    return max(MATERIAL_OPSZ_MIN, min(MATERIAL_OPSZ_MAX, int(height)))
CODEPOINTS_URL = (
    "https://raw.githubusercontent.com/google/material-design-icons/master/"
    "variablefont/MaterialSymbolsOutlined%5BFILL%2CGRAD%2Copsz%2Cwght%5D.codepoints"
)

# --- faces -----------------------------------------------------------------
#
# Two catalogs, qualified `face:name` like `app_icons`'s `si:`/`mdi:`, so a
# lexicon entry carries its face.
#
# ⚠️ NOT INTERCHANGEABLE BY NAME: Fluent's names are its own (`undo` is
# `arrow_undo`, `close` is `dismiss`, `quit` is `sign_out`), and substring
# search finds false friends (`fireplace` for "replace"). Each concept names
# its Fluent icon explicitly.
#
# ⚠️ FLUENT HAS NO SERVER-SIDE SUBSET: one 2.8 MB TTF from GitHub, fetched once
# and cached. Hence `fetch_subset` branches per face.
MATERIAL, FLUENT = "material", "fluent"
FACES = (FLUENT, MATERIAL)
DEFAULT_FACE = MATERIAL

# ⚠️ PINNED TO A COMMIT, not `main`. The hand-made template overlays are
# generated from this font and committed as PNGs; an upstream redraw fetched by
# the app would make generic and template icons differ, and the exact byte
# dedupe would split every shared pool slot. It also keeps the generator
# reproducible from `bindings.yaml`.
#
# A commit, not a tag, because a tag can move. To bump: change the pin, re-run
# `generate_app_overlays.py` for every template and check what moved (like
# `app_icons.CDN_VERSION`).
FLUENT_REF = "9cf8af0f95a555918a60b8147a2f33a6a1248442"
FLUENT_RAW = ("https://raw.githubusercontent.com/microsoft/fluentui-system-icons/"
              f"{FLUENT_REF}/fonts/FluentSystemIcons-Regular")
FLUENT_CODEPOINTS_URL = f"{FLUENT_RAW}.json"
FLUENT_FONT_URL = f"{FLUENT_RAW}.ttf"
# The table keys every size and weight it ships; 24/regular is the one drawn
# here, and is also the set the hand-made template overlays are sourced from.
FLUENT_PREFIX, FLUENT_SUFFIX = "ic_fluent_", "_24_regular"


def split_face(name: str) -> tuple[str, str]:
    """`fluent:copy` -> ("fluent", "copy"); a bare name takes DEFAULT_FACE.

    Mirrors `app_icons.qualify`, so an unqualified entry keeps working and a
    qualified one pins its catalog.
    """
    text = str(name or "")
    face, sep, rest = text.partition(":")
    if sep and face in FACES:
        return face, rest
    return DEFAULT_FACE, text

# ⚠️ The User-Agent decides the FORMAT Google serves: a modern browser UA gets
# woff2, which Pillow cannot open; an old one gets TTF. `_is_ttf` refuses
# anything else.
TTF_USER_AGENT = "Mozilla/5.0"

HTTP_TIMEOUT = 15

# Where the icon sits in the 72x40 keycap. LOWER_RIGHT by default, the corner
# every hand-made template uses (`anchor: bottom-right` in all
# `overlay_sources/*/bindings.yaml`), so generic and templated apps match.
#
# The right-hand corners also hold the firmware's Shift preview (upper right)
# and AltGr hint (lower right), but the base legend inks columns 0..24
# (`LEGEND_RIGHT` in the tests), so a left-hand icon covers it on every key,
# while the AltGr hint exists only on some keys. The courtyard (below) keeps
# any overlap legible.
PLACEMENTS = ("lower_left", "lower_right", "upper_left", "upper_right", "right")
DEFAULT_PLACEMENT = "lower_right"

# ⚠️ AN OVERLAP IS NOT A COLLISION: `copy_overlay_to_buffer` calls
# `kdisp_clear_rowmajor_courtyard(..., KDISP_CY_DEFAULT)`, a Chebyshev-3
# dilation of the overlay mask, so the icon always lands on cleared black.
#
# The cost of a bigger icon is legend PIXELS EATEN, including the 3 px halo.
# Over 47 lexicon icons x 17 letters, lower-left, courtyard modelled:
#
#   height   legend kept (median)   worst   icon ink
#     16            100 %            68 %      55 px
#     24             66 %            36 %     120 px
#     28             57 %            23 %     168 px
#     32             42 %             0 %     220 px
#     36             33 %             0 %     293 px
#     40             35 %             0 %     339 px
#
# Losing legend is accepted: the overlay shows only while a modifier is HELD.
# The legend inks x 0..24, y 1..25 (y 0..27 with a descender), measured with
# tools/oled_preview.py. The right-hand placements never touch it (they grow
# leftward from x=70); upper_left lands on the legend's cap height.
# 36, not 40: at 40 the box IS the panel height, so `place()` clamps and the
# top margin is lost. At 36 real ink is 26-30 px tall with margins intact.
# 38 and 40 stay reachable through `shortcut_icon_height`.
DEFAULT_ICON_HEIGHT = 36
MIN_ICON_HEIGHT, MAX_ICON_HEIGHT = 8, 40

PANEL_W, PANEL_H = 72, 40
ICON_MARGIN = 1

_TTF_MAGIC = (b"\x00\x01\x00\x00", b"true", b"ttcf")


def icon_height() -> int:
    """The configured keycap icon height, clamped to what the panel can hold."""
    try:
        from polyhost.settings import read_setting
        value = int(read_setting("shortcut_icon_height", DEFAULT_ICON_HEIGHT))
    except Exception:
        value = DEFAULT_ICON_HEIGHT
    return max(MIN_ICON_HEIGHT, min(MAX_ICON_HEIGHT, value))


def icon_placement() -> str:
    """The configured corner, falling back to the default for an unknown value."""
    try:
        from polyhost.settings import read_setting
        value = str(read_setting("shortcut_icon_placement", DEFAULT_PLACEMENT))
    except Exception:
        value = DEFAULT_PLACEMENT
    return value if value in PLACEMENTS else DEFAULT_PLACEMENT


def place(width: int, height: int, placement: str,
          margin: int = ICON_MARGIN) -> tuple[int, int]:
    """Top-left corner for an icon of this size, in panel coordinates.

    Pure, so the geometry is testable without a font or a network.

    ⚠️ CLAMPED: an icon inking the full MAX_ICON_HEIGHT of 40 gives
    `PANEL_H - 40 - 1` = -1, and PIL silently clips the top row. Losing the
    margin on one side is better than losing a row of artwork.
    """
    right = PANEL_W - width - margin
    bottom = PANEL_H - height - margin
    corners = {
        "lower_left": (margin, bottom),
        "lower_right": (right, bottom),
        "upper_left": (margin, margin),
        "upper_right": (right, margin),
        "right": (right, (PANEL_H - height) // 2),
    }
    # ⚠️ Fall-back DERIVED from DEFAULT_PLACEMENT, never a second copy, so it
    # always agrees with `icon_placement()`.
    x, y = corners.get(placement, corners[DEFAULT_PLACEMENT])
    return max(0, min(x, PANEL_W - width)), max(0, min(y, PANEL_H - height))


def default_cache_dir() -> str:
    """Per-user cache for the fetched icon font, beside the Noto source cache."""
    try:
        import platformdirs
        base = platformdirs.user_cache_dir("PolyKybd", "PolyTasten")
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".cache", "PolyKybd")
    return os.path.join(base, "icons")


def _is_ttf(data: bytes) -> bool:
    """Refuse anything that is not a TrueType file.

    A proxy error page or a woff2 would otherwise be cached under the font's name
    and fail at render time (as font_downloader's sfnt check).
    """
    return len(data) > 4 and data[:4] in _TTF_MAGIC


def _get(url: str, user_agent: str | None = None) -> bytes:
    """Fetch `url`. ⚠️ Through `util.https`, never a bare `urlopen`.

    A python.org macOS build gives `urllib` no certificate store
    (`CERTIFICATE_VERIFY_FAILED`). See that module.
    """
    request = urllib.request.Request(url)
    if user_agent:
        request.add_header("User-Agent", user_agent)
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT,
                                context=ssl_context()) as response:
        return response.read()


def codepoints_path(cache_dir: str | None = None,
                    face: str = DEFAULT_FACE) -> str:
    stem = "codepoints.txt" if face == MATERIAL else f"codepoints-{face}.json"
    return os.path.join(cache_dir or default_cache_dir(), stem)


def _cached_text(path: str, url: str, allow_network: bool) -> str:
    """The cached body for `url`, fetching and storing it once. "" on failure."""
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            pass
    if not allow_network:
        return ""
    try:
        text = _get(url).decode("utf-8", "replace")
    except Exception:
        return ""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass                    # an uncacheable answer is still a usable one
    return text


#: {stem: {design size: codepoint}} for the regular Fluent glyphs, filled by
#: `_fluent_codepoints`. Fluent draws each icon separately at 16..48 px, and a
#: glyph is pixel-exact only at its own size; `render_overlay` picks the size.
FLUENT_SIZED: dict[str, dict[int, int]] = {}
FLUENT_FONT_FILE = "fluent-regular.ttf"
NATIVE_SLACK = 4


def choose_size(available, target: int, one_to_one: bool = True) -> tuple[int, int]:
    """(design size, drawn size) for an icon `target` px high.

    `one_to_one` (Fluent): the largest design not above the target, drawn at its
    own size so strokes stay on whole pixels; a scaled design gets uneven
    frames. Only when every design is larger
    is the smallest drawn at the target.

    Otherwise (Material: SVGs in 20/24/40/48): a design up to NATIVE_SLACK px
    below the target is drawn 1:1, else the smallest larger design at the
    target, else the largest one.

    Shared with `overlay_sources/vector_icons.py`, so both draw the same size.
    """
    available = sorted(set(available))
    if not available:
        raise ValueError("no design sizes")
    if one_to_one:
        fits = [s for s in available if s <= target]
        if fits:
            return max(fits), max(fits)
        return min(available), target
    native = [s for s in available if target - NATIVE_SLACK <= s <= target]
    if native:
        return max(native), max(native)
    larger = [s for s in available if s > target]
    if larger:
        return min(larger), target
    return max(available), target


def _fluent_codepoints(text: str) -> dict[str, int]:
    """Fluent's table -> {stem: codepoint} for the 24px regular set.

    ⚠️ Keyed on the STEM (`copy`), not `ic_fluent_copy_24_regular`, so size and
    weight stay one decision here.
    """
    import json
    try:
        raw = json.loads(text)
    except Exception:
        return {}
    out: dict[str, int] = {}
    sized: dict[str, dict[int, int]] = {}
    for key, value in (raw or {}).items():
        m = _FLUENT_KEY.match(key)
        if not m:
            continue
        try:
            cp = int(value)
        except (TypeError, ValueError):
            continue
        stem, size = m.group(1), int(m.group(2))
        sized.setdefault(stem, {})[size] = cp
        if key.endswith(FLUENT_SUFFIX):
            out[stem] = cp
    FLUENT_SIZED.update(sized)
    return out


_FLUENT_KEY = re.compile(r"^ic_fluent_(.+)_(\d+)_regular$")


def load_codepoints(cache_dir: str | None = None,
                    allow_network: bool = True,
                    face: str = DEFAULT_FACE) -> dict[str, int]:
    """name -> codepoint for every icon in the catalog, cached on disk.

    Rendering uses codepoints, not ligatures: ligatures need Raqm in Pillow.
    """
    url = CODEPOINTS_URL if face == MATERIAL else FLUENT_CODEPOINTS_URL
    text = _cached_text(codepoints_path(cache_dir, face), url, allow_network)
    if face == FLUENT:
        return _fluent_codepoints(text)
    out: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                out[parts[0]] = int(parts[1], 16)
            except ValueError:
                continue
    return out


def subset_path(names, cache_dir: str | None = None,
                face: str = DEFAULT_FACE, opsz: int | None = None) -> str:
    """Cache file for one SET of icon names.

    Keyed on the sorted set: a grown lexicon fetches a new subset and keeps the
    old one.

    ⚠️ Fluent ignores `names` (no subset endpoint): one stable whole-font path,
    so a growing lexicon does not re-download 2.8 MB.
    """
    if face == FLUENT:
        return os.path.join(cache_dir or default_cache_dir(), FLUENT_FONT_FILE)
    key = hashlib.sha256(",".join(sorted(set(names))).encode()).hexdigest()[:16]
    # WARNING: WEIGHT and optical size are IN THE FILENAME: the cache is keyed on
    # what the file contains, so without them a changed MATERIAL_WEIGHT would never
    # reach machines with a cached set. In the name, not the hash, so it is
    # readable.
    opsz = material_opsz(icon_height() if opsz is None else opsz)
    return os.path.join(cache_dir or default_cache_dir(),
                        f"symbols-w{MATERIAL_WEIGHT}-o{opsz}-{key}.ttf")


def _store_font(path: str, data: bytes) -> str | None:
    """Write a fetched font, refusing anything that is not a TTF.

    ⚠️ **The temp name is unique per CALL, not `path + ".part"`**: the overlay
    generator and the running host can fetch the Fluent font at the same time,
    and a shared name lets one move the other's incomplete TTF into the cache.
    """
    if not _is_ttf(data):
        return None
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory,
                               prefix=os.path.basename(path) + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)      # never leave a half file under the real name
    except OSError:
        # The cache is a convenience, so a failed write is not fatal -- but it
        # must not leave a stray `.part` behind for the next run to trip over.
        try:
            os.unlink(tmp)
        except OSError:
            # Nothing to clean up; the original failure is reported by the None below.
            pass
        return None
    return path


def _cached_ttf(path: str) -> str | None:
    """`path` if it holds a real TTF, else None.

    ⚠️ **Checks the MAGIC, not just the size**: a corrupted cache file would stay
    broken forever. Refusing it here makes the caller download again, which also
    heals files older builds left.
    """
    try:
        with open(path, "rb") as fh:
            return path if _is_ttf(fh.read(8)) else None
    except OSError:
        return None


def fetch_subset(names, cache_dir: str | None = None,
                 allow_network: bool = True,
                 face: str = DEFAULT_FACE,
                 reasons: dict | None = None,
                 opsz: int | None = None) -> str | None:
    """Path to a TTF that can draw `names`, downloading it once if needed.

    Returns None when neither cached nor reachable; the caller then draws the
    label text. Never raises.

    ⚠️ `reasons` makes that None diagnosable: a refused download, an unwritable
    cache, a proxy page with 200 and a CSS reply without a font url need
    different fixes. Same as `app_icons.fetch_icon`.
    """
    def why(text):
        if reasons is not None:
            reasons[face] = text
        return None

    names = sorted(set(n for n in names if n))
    if not names:
        return None
    opsz = material_opsz(icon_height() if opsz is None else opsz)
    path = subset_path(names, cache_dir, face, opsz)
    cached = _cached_ttf(path)
    if cached:
        return cached
    if not allow_network:
        return why("not cached, and the network was not allowed")
    if face == FLUENT:
        try:
            data = _get(FLUENT_FONT_URL, TTF_USER_AGENT)
        except Exception as exc:          # noqa: BLE001 - cosmetic lookup
            return why("download failed: %s" % exc)
        return (_store_font(path, data)
                or why("the download was not a usable TTF (%d B) or could not "
                       "be cached" % len(data)))
    try:
        family = f"{FAMILY}:{MATERIAL_AXES.format(opsz=opsz, wght=MATERIAL_WEIGHT)}"
        query = urllib.parse.urlencode({"family": family.replace(" ", "+"),
                                        "icon_names": ",".join(names)},
                                       safe="+,@")
        css = _get(f"{CSS_ENDPOINT}?{query}", TTF_USER_AGENT).decode("utf-8", "replace")
    except Exception as exc:              # noqa: BLE001 - cosmetic lookup
        return why("the stylesheet request failed: %s" % exc)
    start = css.find("url(")
    if start < 0:
        # A 200 that is not the CSS we asked for -- a captive portal or a proxy
        # notice. Silent before this, and indistinguishable from an outage.
        return why("the stylesheet carried no font url (%d B)" % len(css))
    url = css[start + 4:css.find(")", start)].strip("'\" ")
    try:
        data = _get(url, TTF_USER_AGENT)
    except Exception as exc:              # noqa: BLE001 - cosmetic lookup
        return why("the font download failed: %s" % exc)
    return (_store_font(path, data)
            or why("the download was not a usable TTF (%d B) or could not be "
                   "cached" % len(data)))


_COVERAGE: dict[str, frozenset] = {}


def font_covers(font_path: str, codepoint: int) -> bool:
    """Is this codepoint really in the font, or would it draw `.notdef`?

    ⚠️ A MISSING GLYPH IS NOT BLANK: `.notdef` is a crossed box that inks the
    corner and wipes the legend, and has a non-zero bbox, so the bbox test cannot
    catch it. Reachable: `icon_names=` silently drops a renamed or mistyped name.

    The cmap is read with FreeType (Pillow's engine). fontTools was replaced
    because it parses glyph names and logged a bare `WARNING 2 extra
    bytes in post.stringData array` for the pinned Fluent font; both give the
    same set. Cached per file.
    """
    try:
        have = _COVERAGE.get(font_path)
        if have is None:
            import freetype
            # A stream, not the path: FreeType's narrow `fopen` cannot open a Windows path
            # with a non-ASCII user name, and a failed read answers "covered", disabling
            # the `.notdef` guard.
            with open(font_path, "rb") as fh:
                face = freetype.Face(fh)
            # `get_chars()` ends with a (0, 0) pair that only marks the end;
            # without the filter every font would "cover" U+0000.
            have = frozenset(c for c, g in face.get_chars() if g)
            _COVERAGE[font_path] = have
    except Exception:
        return True     # unreadable: let the render try and fail on its own
    return codepoint in have


def render_overlay(name: str, font_path: str, codepoints: dict[str, int],
                   height: int | None = None, margin: int = ICON_MARGIN,
                   placement: str | None = None):
    """A 40x72 boolean array with the icon in ONE CORNER, everything else blank.

    OverlayData's shape; the blank frame keeps the ROI and payload far under the
    360-byte full frame.
    """
    from PIL import Image, ImageDraw, ImageFont
    import numpy as np

    cp = codepoints.get(name)
    if cp is None:
        return None
    if not font_covers(font_path, cp):
        return None
    height = icon_height() if height is None else height
    placement = icon_placement() if placement is None else placement
    # Fluent: draw the glyph designed for this size (choose_size), not the
    # 24 px one scaled up, so the strokes stay on whole pixels.
    sized = FLUENT_SIZED.get(name) if os.path.basename(font_path) == FLUENT_FONT_FILE else None
    if sized and codepoints.get(name) == sized.get(24):
        design, drawn = choose_size(sized, height)
        if font_covers(font_path, sized[design]):
            cp, height = sized[design], drawn
    try:
        font = ImageFont.truetype(font_path, height)
    except Exception:
        return None
    glyph = chr(cp)
    image = Image.new("L", (PANEL_W, PANEL_H), 0)
    draw = ImageDraw.Draw(image)
    box = draw.textbbox((0, 0), glyph, font=font)
    width, tall = box[2] - box[0], box[3] - box[1]
    if width <= 0 or tall <= 0:
        return None                     # nothing to draw
    x, y = place(width, tall, placement, margin)
    draw.text((x - box[0], y - box[1]), glyph, font=font, fill=255)
    return np.array(image) > 96
