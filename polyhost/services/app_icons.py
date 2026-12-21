"""Fetch the focused PROGRAM's own mark on demand, cache it, render a keycap.

Separate from `icon_catalog` (shortcut concept -> Material Symbols corner
glyph): this turns an application into its brand mark on ESC.

Catalog: Simple Icons (CC0-1.0), one monochrome `<path>` on a 24x24 viewBox.

⚠️ THE VERSION IS PINNED because v16 REMOVED brands: 15.22.0 has 3383
entries including Slack, 16.30.0 has 3459 without Slack. `@latest` would drop marks silently once npm's tag moves.
Re-measure before moving the pin.

⚠️ SIMPLE ICONS HAS NO MICROSOFT AND NO ADOBE marks at all. Material Design
Icons (`mdi`, Apache-2.0) is the second source: it has the `microsoft-*`
family as monochrome single-path 24x24 glyphs. Simple Icons is tried first
(the real brand mark); Adobe stays mostly uncovered.

⚠️ The OS's own icon for the process (`os_app_icon`) is tried before either
catalog; `icon_binarise.MIN_SCORE` makes that safe. See `program_overlay`.

Geometry: the mark sits in the RIGHT-HAND square of the panel; the left
34 px stay the legend's. ESC (U+238B) inks x 2..27 and
`copy_overlay_to_buffer` clears a Chebyshev-3 courtyard around overlay ink,
so ink must start at x >= 31: 40 px is the ceiling.

⚠️ **38 ships, not 40**: at 40 a square mark fills the full panel height
and looked cropped. 38 gives a 1 px
border and more ESC clearance.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import re
import urllib.error
import urllib.request

CDN_VERSION = "15.22.0"

# source -> URL template. Ordered by preference in `candidates()`, not here.
SOURCES = {
    "si": f"https://cdn.jsdelivr.net/npm/simple-icons@{CDN_VERSION}/icons/{{name}}.svg",
    "mdi": "https://api.iconify.design/mdi/{name}.svg",
}
DEFAULT_SOURCE = "si"

# A THIRD source: marks shipped in this repo under `res/icons/program/`.
#
# ⚠️ A CATALOG, not a name->slug map (`docs/generic-icons-plan.md`): the file
# is named after the slug (`terminal.svg` answers `poly:terminal`), so users
# can add their own marks. It exists because Photos, Notes and Terminal are in
# neither online catalog.
LOCAL_SOURCE = "poly"
PROGRAM_ICON_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "res", "icons", "program")

# ⚠️ A shipped mark may be a finished 72x40 MASK (.png) instead of an SVG: a
# dither cannot be a vector (`svg_raster` has no patterns or opacity). Such a
# mask is loaded VERBATIM; re-binarising a halftone ruins it.
LOCAL_SUFFIXES = (".svg", ".png")

# ⚠️ Prefixed mdi guesses reach Office (`word` -> `microsoft-word`). Safe
# because all 50 `microsoft-*` stems and the one `adobe-*` stem are product
# names; `dot-net` and `github` resolve in Simple Icons first. Re-check before
# adding a prefix.
#
# ⚠️ `apple-` is weaker: of 12 `apple-*` entries, 5 are modifier symbols
# (`apple-keyboard-{caps,command,control,option,shift}`), so an executable
# stem `ios` or `keyboard-caps` would collide. Accepted because
# `mdi:apple-finder` is the only Finder mark in either catalog.
MDI_PREFIXES = ("microsoft-", "adobe-", "apple-")

HTTP_TIMEOUT = 15

# ⚠️ Required: the Iconify API answers 403 to `Python-urllib/3.11`, which
# would make the whole mdi catalog unreachable. jsdelivr does not care.
USER_AGENT = "PolyKybdHost"

PANEL_W, PANEL_H = 72, 40

# The right-hand square the mark is fitted into. 40 is the ceiling (the
# courtyard clear would eat ESC); 38 leaves a 1 px border.
PROGRAM_ICON_BOX = 38
PROGRAM_ICON_BOX_MAX = 40

# Rasterise at 3x and scale the INK down: a mark with padding in its viewBox
# still fills the box, and the downscale supersamples.
SUPERSAMPLE = 3

# Alpha level counted as ink. 96 was tried and thickens strokes enough to close
# the counters on a detailed mark (GIMP's face); 128 keeps them open.
INK_THRESHOLD = 128

_SLUG_RE = re.compile(r"[^a-z0-9]")
_VERSION_SUFFIX_RE = re.compile(r"[-_ ]?\d+(\.\d+)*$")
_EXE_SUFFIX_RE = re.compile(r"\.(exe|app|bin)$")

# ⚠️ `os_app_icon` is NOT imported here: this module takes a resolved
# `AppIdentity`, so the dependency runs one way (see `tools/os_icon_probe.py`).
from polyhost.handler.own_process import POLYHOST_APP
from polyhost.services import icon_binarise
from polyhost.util.https import ssl_context

log = logging.getLogger("PolyHost")


def auto_fetch_enabled() -> bool:
    """May this install reach the network for a mark it has not cached?

    ⚠️ Off means cache-only: already fetched icons stay, new apps get none.
    """
    try:
        from polyhost.settings import read_setting
        return bool(read_setting("shortcut_icon_auto_fetch", True))
    except Exception:
        return True


def default_cache_dir() -> str:
    """Per-user cache for fetched marks, beside the shortcut-icon font cache."""
    try:
        import platformdirs
        base = platformdirs.user_cache_dir("PolyKybd", "PolyTasten")
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".cache", "PolyKybd")
    return os.path.join(base, "icons", "apps")


def normalise(app_name: str) -> str:
    """An application name reduced to a Simple Icons slug candidate.

    Simple Icons lowercases the title and drops non-alphanumerics
    ("Inkscape" -> `inkscape`). First:

    * a reverse-DNS id keeps its last component (`org.gimp.GIMP` -> `gimp`);
    * an `.exe`/`.app`/`.bin` suffix goes;
    * a trailing version goes (`gimp-2.8`, `clion64`).
    """
    name = (app_name or "").strip().lower()
    if not name:
        return ""
    if name.count(".") >= 2 and not name.endswith((".exe", ".app", ".bin")):
        name = name.rsplit(".", 1)[-1]          # org.gimp.GIMP -> gimp
    name = _EXE_SUFFIX_RE.sub("", name)
    name = _VERSION_SUFFIX_RE.sub("", name)
    return _SLUG_RE.sub("", name)


def kebab(app_name: str) -> str:
    """An application name in mdi's naming: lowercase words joined by '-'.

    Simple Icons drops separators (`visualstudiocode`), mdi keeps them
    (`visual-studio-code`).
    """
    name = (app_name or "").strip().lower()
    if not name:
        return ""
    if name.count(".") >= 2 and not name.endswith((".exe", ".app", ".bin")):
        name = name.rsplit(".", 1)[-1]
    name = _EXE_SUFFIX_RE.sub("", name)
    name = _VERSION_SUFFIX_RE.sub("", name)
    return re.sub(r"[^a-z0-9]+", "-", name).strip("-")


def candidates(app_name: str, names=(), os_keys=()) -> list:
    """Qualified `source:name` icons to try, in order, for one application.

    `names` are OS-reported DISPLAY names, best first
    (`os_app_icon.display_names`), tried before the executable name:
    `kebab("Microsoft Word")` is `microsoft-word`, which `winword` never reaches.

    Order is a preference: Simple Icons has the real brand mark, mdi an
    interpretation.

    ⚠️ There is NO name->slug map, on purpose; see `docs/generic-icons-plan.md`.

    `os_keys`: the OS running the app, most specific first
    (`handler.common.os_match_keys`). A shipped `<slug>.<os>` file replaces the
    plain `<slug>` on that OS: `photos` is Apple Photos on macOS and Microsoft
    Photos on Windows. The qualified file is its own slug,
    so the image cache never holds two pictures under one name.
    """
    out = []

    def offer(value):
        if value and value not in out:
            out.append(value)

    for display in names:
        slug = normalise(display)
        if slug:
            offer(f"si:{slug}")
        stem = kebab(display)
        # ⚠️ The BARE mdi name is allowed for a display name ONLY when it has a
        # hyphen. Most of mdi's 7400 icons are generic UI symbols, and display names
        # like "Help" (yelp) or "Portal" would hit `mdi:help`. Measured: 13/14 real
        # names resolve, 1/10 generic ones leak.
        if "-" in stem:
            offer(f"mdi:{stem}")

    guess = normalise(app_name)
    if guess:
        offer(f"si:{guess}")
    stem = kebab(app_name)
    if stem:
        # For the EXECUTABLE name the bare mdi form is refused (`code` would get a
        # generic `</>`). Only the brand-only prefixed families are tried.
        for prefix in MDI_PREFIXES:
            offer(f"mdi:{prefix}{stem}")

    # Shipped marks go LAST: ranking decides, and a tie goes to a real brand mark.
    def offer_shipped(slug):
        for key in os_keys or ():
            qualified = f"{slug}.{key}"
            if local_icon_path(qualified):
                offer(f"{LOCAL_SOURCE}:{qualified}")
                return
        offer(f"{LOCAL_SOURCE}:{slug}")

    for display in names:
        slug = normalise(display)
        if slug:
            offer_shipped(slug)
    if guess:
        offer_shipped(guess)
    return out


def qualify(name: str) -> str:
    """`source:name`, defaulting an unqualified value to Simple Icons.
    """
    return name if ":" in name else f"{DEFAULT_SOURCE}:{name}"


def os_slug(source: str, icon: bytes) -> str:
    """The cache key for an OS-supplied mark: a name AND a content digest.

    ⚠️ **THE SLUG IS THE MRU CACHE KEY, so it must identify the ICON** (see
    `synthetic_overlay`). On macOS most system apps ship `AppIcon.icns`, so a
    basename key served Maps' mark to Photos, Notes and Safari with no upload
    and no log line.

    ⚠️ The digest is of the ICON BYTES: apps with the same icon share a pool
    slot, and an icon that changes under a fixed path (theme switch) gets a new
    slug. Matches `app_icon_fetcher._as_identity`. The basename stays in front
    for the log.
    """
    name = os.path.basename(source) or "icon"
    digest = hashlib.sha256(icon or b"").hexdigest()[:12]
    return "os:%s@%s" % (name, digest)


def split_name(qualified: str) -> tuple:
    source, _, name = qualify(qualified).partition(":")
    return source, name


def _is_svg(data: bytes) -> bool:
    """Refuse anything that is not an SVG document.

    A proxy error page with 200 would otherwise be cached under the mark's name
    and fail at render time (same as `icon_catalog._is_ttf`).
    """
    head = data[:512].lstrip()
    return head.startswith(b"<?xml") or head.startswith(b"<svg")


def local_icon_path(name: str) -> str | None:
    """The shipped mark of that name, `.svg` before `.png`, or None.

    Never touches the cache dir (repo content, not downloads).
    """
    if not name or os.sep in name or (os.altsep and os.altsep in name) \
            or name.startswith("."):
        # The slug comes from an app's reported name: untrusted on its way to a path.
        # `normalise` strips it, but it has other callers.
        return None
    for suffix in LOCAL_SUFFIXES:
        path = os.path.join(PROGRAM_ICON_DIR, name + suffix)
        if os.path.exists(path):
            return path
    return None


def icon_path(slug: str, cache_dir: str | None = None) -> str:
    """⚠️ The cache filename carries the SOURCE. The two catalogs share names
    (`mdi:slack` and `si:slack` are different drawings of the same brand), so a
    bare name would let whichever was fetched first answer for both."""
    source, name = split_name(slug)
    if source == LOCAL_SOURCE:
        # Not a cache entry at all. Returned anyway so a caller that only wants
        # "which file answered this slug" (the fetcher's log line) still works.
        return local_icon_path(name) or os.path.join(
            PROGRAM_ICON_DIR, f"{name}{LOCAL_SUFFIXES[0]}")
    return os.path.join(cache_dir or default_cache_dir(), f"{source}-{name}.svg")


def fetch_icon(slug: str, cache_dir: str | None = None,
               allow_network: bool | None = None,
               reasons: dict | None = None) -> str | None:
    """Path to the mark's SVG, downloading it once if needed.

    ⚠️ `reasons` makes a MISS diagnosable: a 404 (not in the catalog), a refused
    download (network, proxy, unwritable cache) and auto-fetch being off need
    different actions.

    Returns None when not cached or not reachable, including an ordinary 404.
    Never raises.
    """
    def why(text):
        if reasons is not None:
            reasons[slug] = text
        return None

    if not slug:
        return None
    source, name = split_name(slug)
    if source == LOCAL_SOURCE:
        # Shipped, so there is nothing to download and `allow_network` does not
        # apply -- a mark of ours must draw on an offline machine.
        return local_icon_path(name) or why("no shipped mark of that name")
    if source not in SOURCES:
        # Checked BEFORE the cache, so a stale file under an unknown source is not
        # served.
        return why("unknown source")
    path = icon_path(slug, cache_dir)
    if os.path.exists(path) and os.path.getsize(path) > 16:
        return path
    if not (auto_fetch_enabled() if allow_network is None else allow_network):
        return why("not cached, and auto-fetch is off")
    url = SOURCES[source].format(name=name)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        # ⚠️ `context=` is required: a python.org macOS build gives urllib no
        # certificate store (CERTIFICATE_VERIFY_FAILED). See `util.https`.
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT,
                                    context=ssl_context()) as response:
            data = response.read()
    except urllib.error.HTTPError as exc:
        log.debug("No catalog mark for '%s' (HTTP %s)", slug, exc.code)
        if exc.code == 404:
            # An ordinary answer, not a fault: this brand is not in the
            # catalog. Nothing to fix, and worth saying so plainly.
            return why("not in the catalog (404)")
        return why("HTTP %s" % exc.code)
    except Exception as exc:
        log.debug("Could not fetch the mark for '%s': %s", slug, exc)
        return why("download failed: %s" % exc)
    if not _is_svg(data):
        # Silent before this: a proxy's error page returning 200 was refused
        # here and reported as if the brand did not exist.
        return why("the download was not an SVG (%d B)" % len(data))
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)       # never leave a half file under the real name
    except OSError as exc:
        return why("could not be cached: %s" % exc)
    return path


def title_of(svg_path: str) -> str | None:
    """The brand name the catalog gives this mark, from the SVG's own <title>.

    Logged beside the slug: a guess landing on the wrong BRAND is the one failure
    a 404 does not catch.
    """
    try:
        with open(svg_path, encoding="utf-8") as fh:
            head = fh.read(2048)
    except OSError:
        return None
    match = re.search(r"<title>(.*?)</title>", head, re.S)
    return match.group(1).strip() if match else None


def _alpha(svg_path: str, size: int):
    """Coverage for one icon at `size` x `size`, as a uint8 array, or None.

    ⚠️ THE PURE-PYTHON RASTERISER IS PRIMARY: `cairosvg` needs `cairocffi`,
    which has no Windows wheel and dlopens `libcairo-2.dll`. `svg_raster` uses
    `freetype-py`, which ships a Windows wheel. Primary everywhere so all
    platforms draw the same (cairo differs by 1-14 px of edge antialiasing over
    29 icons). cairosvg stays as a fallback.
    """
    try:
        import numpy as np
        with open(svg_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except Exception as exc:
        log.debug("Could not read %s: %s", svg_path, exc)
        return None
    primary = "declined this file (an SVG feature it does not handle)"
    missing = None
    try:
        from polyhost.services import svg_raster
        coverage = svg_raster.rasterise(text, size, size)
        if coverage is not None:
            return (coverage * 255).astype("uint8")
        missing = svg_raster.unavailable_reason()
        if missing:
            primary = "cannot run (%s)" % missing
    except Exception as exc:
        primary = "raised %s" % exc
    try:
        import io
        import cairosvg
        from PIL import Image
        png = cairosvg.svg2png(bytestring=text.encode("utf-8"),
                               output_width=size, output_height=size)
        return np.array(Image.open(io.BytesIO(png)).convert("RGBA"))[..., 3]
    except Exception as exc:
        # ⚠️ Name BOTH. Naming only the fallback's error read as "install
        # cairosvg" when the real cause was the primary's missing dependency.
        log.debug("No rasteriser could draw %s: svg_raster %s; cairosvg: %s",
                  svg_path, primary, exc)
        # Only after the fallback failed too: with cairosvg working, a missing
        # svg_raster costs nothing.
        if missing:
            _warn_rasteriser_missing(missing)
        return None


@functools.lru_cache(maxsize=None)
def _warn_rasteriser_missing(reason: str) -> None:
    """ONE warning per process: without svg_raster every SVG mark is lost.

    Most marks are SVG, so only bitmap OS icons remain.
    The cache is the "once" (a `global` flag read as unused to CodeQL), keyed on
    the reason string.
    """
    log.warning("SVG program marks cannot be drawn: the built-in rasteriser "
                "needs fontTools + freetype-py (%s). Every catalog and shipped "
                "SVG mark is skipped until they are installed: "
                "pip install -r requirements.txt", reason)


def render_overlay(svg_path: str, box: int = PROGRAM_ICON_BOX):
    """A 40x72 boolean array with the mark right-aligned, everything else blank.

    OverlayData's shape, so it uses the existing overlay transport; the blank
    left part keeps the ROI and payload small.
    """
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        log.debug("Cannot render a program icon: Pillow/numpy unavailable")
        return None
    alpha = _alpha(svg_path, box * SUPERSAMPLE)
    if alpha is None:
        return None

    rows = (alpha > 0).any(1).nonzero()[0]
    cols = (alpha > 0).any(0).nonzero()[0]
    if not len(rows) or not len(cols):
        return None
    ink = Image.fromarray(alpha[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1])
    scale = min(box / ink.width, box / ink.height)
    ink = ink.resize((max(1, round(ink.width * scale)),
                      max(1, round(ink.height * scale))), Image.LANCZOS)

    mask = np.zeros((PANEL_H, PANEL_W), dtype=bool)
    width, height = ink.width, ink.height
    x = PANEL_W - width                 # flush right: the courtyard needs x >= 31
    y = max(0, (PANEL_H - height) // 2)
    mask[y:y + height, x:x + width] = np.array(ink) > INK_THRESHOLD
    return mask


def load_mask(path: str):
    """A finished 72x40 overlay mask read VERBATIM from a 1-bit PNG, or None.

    ⚠️ No binarisation, fit or scaling: a per-region dither cannot survive a
    re-threshold. Anything not exactly panel-sized is refused, because a resize
    IS a re-threshold.
    """
    try:
        import numpy as np
        from PIL import Image
        with Image.open(path) as image:
            array = np.array(image.convert("L")) > 127
    except Exception as exc:                # noqa: BLE001 - cosmetic lookup
        log.debug("Could not read the mark mask %s: %s", path, exc)
        return None
    if array.shape != (PANEL_H, PANEL_W):
        log.info("Ignoring the mark mask %s: it is %dx%d, not %dx%d",
                 path, array.shape[1], array.shape[0], PANEL_W, PANEL_H)
        return None
    return array if array.any() else None


def render_mark(path: str):
    """The overlay mask for a catalog or shipped mark, whichever form it is in."""
    if path.lower().endswith(".png"):
        return load_mask(path)
    return render_overlay(path)


def mark_rank(mask):
    """The sort key a candidate competes on: `(read_the_right_way_up, score)`.

    ⚠️ POLARITY OUTRANKS SCORE. `icon_binarise.score` rates a mostly-ink mark by
    its holes: `si:safari` (filled disc, hairline needle) scores 0.610 inverted,
    above `mdi:apple-safari`'s 0.532 read normally, so score alone picks the blob.

    ⚠️ A PREFERENCE, not a veto: an inverted candidate still wins when alone
    (dark-plate app icons). See `reads_inverted` for why it does not try to tell
    a dark plate from a filled silhouette.
    """
    return (not _reads_inverted(mask), mark_score(mask))


def contest_key(rank, slug):
    """What candidates are compared on: `mark_rank` with a SHIPPED mark ahead.

    `(read_the_right_way_up, is_a_shipped_poly_mark, score)`. A `poly:` mark
    exists because someone chose it on a real keycap, so it beats the others
    when read the right way up. `score()` rewards thin lines:
    `mdi:google-chrome` (0.61) beats the solid Simple Icons logo (0.24) that
    reads better. An inverted `poly:` mark gets no
    precedence.
    """
    shipped = bool(rank[0]) and str(slug).startswith(LOCAL_SOURCE + ":")
    return (rank[0], shipped, rank[1])


def _reads_inverted(mask) -> bool:
    """`icon_binarise.reads_inverted` over the mark's own ink (see `mark_score`
    for why the crop matters)."""
    try:
        import numpy as np
    except Exception:                       # noqa: BLE001
        return False
    if mask is None or not mask.any():
        return False
    rows, cols = np.flatnonzero(mask.any(1)), np.flatnonzero(mask.any(0))
    return icon_binarise.reads_inverted(
        mask[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1])


def mark_score(mask) -> float:
    """`icon_binarise.score` of a mark, read over ITS OWN ink.

    ⚠️ Crop first: the blank left part of the 72x40 panel deflates every density
    term. `score()` expects a mask fitted to its ink.
    """
    try:
        import numpy as np
    except Exception:                       # noqa: BLE001
        return 0.0
    if mask is None or not mask.any():
        return -1.0
    rows, cols = np.flatnonzero(mask.any(1)), np.flatnonzero(mask.any(0))
    return icon_binarise.score(mask[rows[0]:rows[-1] + 1,
                                    cols[0]:cols[-1] + 1])


def _looks_like_svg(data: bytes) -> bool:
    """True for SVG bytes. Delegates -- `icon_binarise` owns the one definition,
    because the forwarder's `shrink_for_transport` routes on it too and a second
    copy that drifted would send one of the two the wrong way."""
    from polyhost.services import icon_binarise
    return icon_binarise.looks_like_svg(data)


def render_os_overlay(data: bytes, box: int = PROGRAM_ICON_BOX):
    """(mask, conversion, score) for an icon the OPERATING SYSTEM gave us.

    A catalog mark's ALPHA is the drawing, so `render_overlay` uses the
    silhouette. An OS icon is full-colour art whose alpha is only its outline
    (all six LibreOffice marks become the same page blob), so `icon_binarise`
    picks a conversion per icon.
    """
    try:
        import io
        import numpy as np
        from PIL import Image
        from polyhost.services import icon_binarise
    except Exception:
        log.debug("Cannot render an OS icon: Pillow/numpy unavailable")
        return None, None, -1.0
    if _looks_like_svg(data):
        # ⚠️ Vector goes through our rasteriser: Pillow cannot read SVG, and most
        # Linux theme icons are SVG.
        import tempfile
        handle, temporary = tempfile.mkstemp(suffix=".svg")
        try:
            with os.fdopen(handle, "wb") as fh:
                fh.write(data)
            mask = render_overlay(temporary, box)
        finally:
            try:
                os.unlink(temporary)
            except OSError:
                pass        # the temp file is the rasteriser's, not the
                            # caller's; a leaked one costs a few KB in the
                            # system temp dir, and raising here would lose the
                            # mask we came for.
        # ⚠️ SCORED like any other candidate: as a silhouette a themed SVG can be a
        # blob (gvim's filled square, LibreOffice's page).
        silhouette = (None, None, -1.0)
        if mask is not None:
            silhouette = (mask, "svg",
                          icon_binarise.score(mask[:, PANEL_W - box:]))
        # ⚠️ TWO readings compete: a monochrome single-path SVG wins as a silhouette,
        # a full-colour desktop icon loses (see `_svg_colour_candidate`). Same scorer.
        colour = _svg_colour_candidate(data, box)
        best = max((silhouette, colour), key=lambda c: c[2])
        if best[0] is None:
            return None, None, -1.0
        return best
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:
        log.debug("Could not decode an OS icon (%d bytes): %s", len(data or b""), exc)
        return None, None, -1.0
    # An .ico or .icns holds several sizes; take the largest, since the render
    # downscales and a 16px frame upscaled to 38 is mush.
    try:
        sizes = getattr(image, "info", {}).get("sizes")
        if sizes:
            image.size = max(sizes)
            image.load()
    except Exception:
        pass                            # single-frame image; nothing to choose
    ink, conversion, score = icon_binarise.choose(image, box)
    if ink is None:
        return None, None, score
    return _place_ink(ink), conversion, score


def _place_ink(ink):
    """`ink` seated in the 72x40 panel, flush right and vertically centred."""
    import numpy as np
    mask = np.zeros((PANEL_H, PANEL_W), dtype=bool)
    height, width = ink.shape
    x = PANEL_W - width                 # flush right: the courtyard needs x >= 31
    y = max(0, (PANEL_H - height) // 2)
    mask[y:y + height, x:x + width] = ink
    return mask


# PolyHost's own windows get the PolyKybd mark: the lit keys of the 6x6 grid in
# `res/icons/pcolor.svg`, row by row; the unlit keys spell the P. Drawn here
# because the SVG does not survive 1-bit (plate becomes a frame, gradients
# dither). 5 px keys on a 6 px pitch = 35 px. `tests/services/app_icons_test.py`
# checks this table against the SVG.
POLYKYBD_KEYS = (
    "######",
    "#....#",
    "#.##.#",
    "#....#",
    "#.####",
    "######",
)
POLYKYBD_KEY_PX = 5
POLYKYBD_KEY_PITCH = 6
# The slug is the MRU cache key; bump the suffix if the drawing changes.
POLYKYBD_SLUG = "res:polykybd@1"


def polykybd_mark():
    """The PolyKybd mark seated in the 72x40 panel, like any program mark."""
    import numpy as np
    rows = len(POLYKYBD_KEYS)
    cols = len(POLYKYBD_KEYS[0])
    ink = np.zeros((POLYKYBD_KEY_PITCH * (rows - 1) + POLYKYBD_KEY_PX,
                    POLYKYBD_KEY_PITCH * (cols - 1) + POLYKYBD_KEY_PX),
                   dtype=bool)
    for r, row in enumerate(POLYKYBD_KEYS):
        for c, cell in enumerate(row):
            if cell == "#":
                y, x = r * POLYKYBD_KEY_PITCH, c * POLYKYBD_KEY_PITCH
                ink[y:y + POLYKYBD_KEY_PX, x:x + POLYKYBD_KEY_PX] = True
    return _place_ink(ink)


def _svg_colour_candidate(data: bytes, box: int):
    """(mask, conversion, score) for an SVG read as COLOUR ART, or a miss.

    ⚠️ The silhouette is the WRONG reading for an OS icon: a desktop icon is a
    filled plate with art on top. `org.gnome.TextEditor.svg` as a silhouette is
    a 71.8%-lit blob scoring **0.10** (refused by `MIN_SCORE`); in colour via
    `choose` it scores **0.48** and shows a pen.

    ⚠️ cairosvg only: `svg_raster` fills paths into a coverage mask and cannot
    read colour. OS icons are machine-specific anyway, and Windows app icons are
    not SVG. Without cairosvg the silhouette is used, as before.
    """
    try:
        import io as _io

        import cairosvg
        from PIL import Image
    except Exception:
        return None, None, -1.0
    try:
        # Supersampled for the same reason `_alpha` is: the reduction to `box`
        # is where the antialiasing that survives 1-bit comes from.
        png = cairosvg.svg2png(bytestring=data,
                               output_width=box * SUPERSAMPLE,
                               output_height=box * SUPERSAMPLE)
        ink, conversion, score = icon_binarise.choose(
            Image.open(_io.BytesIO(png)), box)
    except Exception as exc:
        log.debug("Could not rasterise an SVG icon in colour: %s", exc)
        return None, None, -1.0
    if ink is None:
        return None, None, score
    return _place_ink(ink), conversion, score


def program_overlay(app_name: str, identity=None, cache_dir: str | None = None,
                    allow_network: bool | None = None, os_keys=()):
    """(mask, source name) for the focused app, or (None, first candidate).

    Two sources, in this order (see `docs/generic-icons-plan.md` B.3):

    1. the app's **own icon, from the OS** (`identity.icon`, via
       `icon_binarise`): exact, no name matching, no network;
    2. the **monochrome catalog** (Simple Icons, then mdi), keyed on the display
       names, then the executable name.

    ⚠️ An OS icon can fail to survive thresholding. **`MIN_SCORE` is what makes
    OS-first safe**: it refuses a bad 1-bit reading. Do not remove that gate.

    ⚠️ Takes the resolved `AppIdentity`, **not a pid**: icon and display names
    come from one `os_app_icon.app_identity()` call, so they describe the same
    app, and on Windows that lookup is too costly to repeat. `identity=None`:
    only the executable name reaches the catalog.

    A name comes back either way for logging. `os_keys`: see `candidates`.
    """
    # ⚠️ A dict is a PROGRAMMING error: the getattr reads below would silently
    # ignore it ("OS names: <none>"). `app_icon_fetcher._as_identity` converts the
    # RPC dict. Narrower than isinstance(AppIdentity) so test doubles pass.
    if isinstance(identity, dict):
        raise TypeError("program_overlay takes an AppIdentity, not a dict -- "
                        "convert a forwarded identity with _as_identity()")
    # ⚠️ Before the OS icon, because for PolyHost that icon is the Python
    # interpreter's (see `own_process`).
    if app_name == POLYHOST_APP:
        log.info("Program mark for %s: the built-in PolyKybd mark", app_name)
        return polykybd_mark(), POLYKYBD_SLUG
    names = getattr(identity, "names", ()) or ()
    icon = getattr(identity, "icon", None)
    best = None
    if icon:
        mask, conversion, score = render_os_overlay(icon)
        source = getattr(identity, "icon_path", "") or ""
        if mask is not None and score >= icon_binarise.MIN_SCORE:
            # ⚠️ A CANDIDATE, not the answer: every macOS system `.icns` clears
            # `MIN_SCORE` (0.08) and still reads as mush, so ending
            # the search here meant the catalog and shipped marks were never reached.
            # `MIN_SCORE` only answers "usable at all".
            #
            # ⚠️ RE-SCORED with `mark_score`: `choose()` scores a mask fitted to its ink,
            # the SVG path a padded slice, and si:safari reads 0.192 padded vs 0.610
            # tight. Ranking needs one convention.
            #
            # Evaluated FIRST with strict `>` below, so the OS icon keeps ties.
            best = (mark_rank(mask), mask, os_slug(source, icon))
            log.info("The OS icon for %s is a CANDIDATE: %s (%d B, %s, gate "
                     "%.3f >= %.3f, rank %.3f)", app_name, source or "<no path>",
                     len(icon), conversion, score, icon_binarise.MIN_SCORE,
                     best[0][1])
        else:
            # ⚠️ INFO, once per application, naming every number: which file, what score,
            # against what. ⚠️ Three decimals: at two a near miss printed "0.30 < 0.30".
            # ⚠️ In the ELSE: a passing icon falls through as a candidate and must not log
            # this.
            log.info("The OS icon for %s does not survive 1-bit: %s (%d B, "
                     "%s, score %.3f < %.3f) -- falling through to the catalog",
                     app_name, source or "<no path>", len(icon),
                     conversion or "nothing rendered", score,
                     icon_binarise.MIN_SCORE)

    # ⚠️ EVERY candidate is resolved and the BEST-RANKED wins (`contest_key`:
    # polarity, shipped `poly:` mark, score); not first-match. Example: GNOME
    # Terminal's `si:gnometerminal` (heavy plate, 0.362) won first-match over the
    # more legible `poly:terminal` (0.415). `app_icon_fetcher` resolves an app once
    # per process and caches misses, so this is cheap.
    #
    # ⚠️ Safari is not fixed: `si:safari` (density 0.727 > `MAX_LIT`) is scored
    # inverted, and its needle is an enclosed hole, so it passes the gate meant to
    # stop filled silhouettes. A border-contact term could separate them but must
    # be validated against the judged 87-icon corpus `score()` is fitted to.
    # ⚠️ Do not "fix" this by reordering SOURCES; that would break GNOME Terminal
    # again.
    tried = candidates(app_name, names, os_keys)
    reasons: dict = {}
    for name in tried:
        path = fetch_icon(name, cache_dir, allow_network, reasons=reasons)
        if not path:
            continue
        mask = render_mark(path)
        if mask is None:
            continue
        value = mark_rank(mask)
        if best is None or contest_key(value, name) > contest_key(best[0], best[2]):
            best = (value, mask, name)
    if best is not None:
        log.info("Program mark for %s: %s (rank %.3f%s, best of %s)",
                 app_name, best[2], best[0][1],
                 "" if best[0][0] else ", read INVERTED",
                 ", ".join((["the OS icon"] if icon else []) + tried))
        return best[1], best[2]
    # The names are the whole story when nothing draws -- they say whether the
    # OS gave us a usable display name or only an executable stem.
    log.info("No program mark for %s: the catalog carries none of %s "
             "(OS names: %s)", app_name,
             ", ".join("%s [%s]" % (n, reasons.get(n, "did not render"))
                       for n in tried) or "<no candidates>",
             ", ".join(names) or "<none>")
    return None, (tried[0] if tried else None)
