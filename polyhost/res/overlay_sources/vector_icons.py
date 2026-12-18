"""Pixel-exact keycap icons drawn straight from the Fluent / Material SVGs.

Fluent and Material Symbols draw each icon separately for a few pixel sizes
(Fluent 16-48, Material 20/24/40/48). A design drawn at its own size puts every
stroke on whole pixels. The old path rendered one design to a 96 px PNG and
shrank that PNG into the key region, two resamplings that left strokes between
pixels and broke them at the 1-bit cut.

This module keeps the SVG of every design size in ``vector/`` and draws the
icon in one pass:

* Fluent: the largest design not above the target height, drawn 1:1 and never
  scaled (Fluent 32 in a 36 px region, a 24-only icon stays 24 px);
* Material (20/24/40/48 only): a design within 4 px below the target is drawn
  1:1, otherwise the variable font's design for the target height (``opsz``,
  see ``opsz_path``) is drawn; without that file, the next larger SVG design
  is scaled to the target height (Material 40 at 32 or 36 px).

The target height is the one the region gave the icon before (the generator's
``contain`` fit), so icons keep their size.

Which PNG came from which icon is in ``<app>/icons/vector_sources.yaml``
(``{file stem: spec}``, the spec as icon_fetch takes it). A PNG not listed there
(hand-drawn art, game sprites, an icon edited after the fetch) keeps the old
path. ``icon_fetch.fluent`` writes both files.

``vector/overrides/<key>__<px>.png`` replaces the drawing of one icon at one
height with a hand-corrected 1-bit image (see ``override_path``).
"""
from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
VECTOR_DIR = HERE / "vector"
SIDECAR = "vector_sources.yaml"
MS_PREFIX = "ms:"
FLUENT_SIZES = (16, 20, 24, 28, 32, 48)
MATERIAL_SIZES = (20, 24, 40, 48)
ALPHA_CUT = 127          # the SVG fill is solid; this is its 50 % coverage edge


def _snake(name: str) -> str:
    return name.lower().replace(" ", "_").replace("-", "_")


def file_key(spec: str) -> str:
    """The file name prefix of a spec in VECTOR_DIR."""
    if spec.startswith(MS_PREFIX):
        return f"ms__{spec[len(MS_PREFIX):]}"
    return f"fl__{_snake(spec)}"


def svg_path(spec: str, size: int, vector_dir: Path = VECTOR_DIR) -> Path:
    return vector_dir / f"{file_key(spec)}__{size}.svg"


def opsz_path(spec: str, height: int, vector_dir: Path = VECTOR_DIR) -> Path:
    """A Material icon drawn by the variable font at optical size `height`.

    Material ships SVGs for 20/24/40/48 px only. For any other height the font
    has a design made for that size (the ``opsz`` axis): thinner strokes and
    more open shapes than the 40 px design scaled down. ``icon_fetch.
    material_opsz`` stores the glyph outline as ``ms__<name>__o<height>.svg``
    (maintainer's review, 2026-12-18: most icons looked better this way)."""
    return vector_dir / f"{file_key(spec)}__o{height}.svg"


#: (spec, height) pairs a render wanted from opsz_path but found no file for.
#: ``icon_fetch.material_opsz`` fetches them after a regeneration.
MISSING_OPSZ: set[tuple[str, int]] = set()


def override_path(spec: str, drawn: int, vector_dir: Path = VECTOR_DIR) -> Path:
    """A hand-corrected 1-bit drawing of `spec` at `drawn` px, used instead of
    the SVG when it exists (for an icon whose design leaves a stray or missing
    pixel at that size). A `drawn` x `drawn` PNG; the opaque pixels are lit."""
    return vector_dir / "overrides" / f"{file_key(spec)}__{drawn}.png"


@lru_cache(maxsize=None)
def sizes(spec: str, vector_dir: Path = VECTOR_DIR) -> tuple[int, ...]:
    """The design sizes stored for `spec`, ascending."""
    allowed = MATERIAL_SIZES if spec.startswith(MS_PREFIX) else FLUENT_SIZES
    return tuple(s for s in allowed if svg_path(spec, s, vector_dir).exists())


def choose(available: tuple[int, ...], target: int, spec: str = "") -> tuple[int, int]:
    """(design size, drawn size): a design up to 4 px below the target 1:1,
    else the next larger design drawn at the target (icon_catalog.choose_size
    with one_to_one=False). A drawing that is scaled is then cleaned up by
    `method` (see `drawing`)."""
    from polyhost.services.icon_catalog import choose_size
    return choose_size(available, target, one_to_one=False)


DRAWING = VECTOR_DIR / "drawing.yaml"
METHODS = ("small", "plain", "round", "thin")


@lru_cache(maxsize=None)
def drawing(path: Path = DRAWING) -> dict[str, str]:
    """{spec: method} -- the maintainer's pick per icon (review of 2026-12-17):

    * ``small``: drawn at each app's own size; the one-size rule
      (generate_app_overlays.unified_icon_heights) leaves it out.
    * ``plain``: a scaled drawing is cut at 50 % coverage as it comes.
    * ``round``: a scaled drawing gets its strokes thinned or thickened to a
      whole number of pixels, so frames are evenly thick (`_scaled_drawing`).
    * ``thin``: the same, but only ever thinned.

    An icon not listed uses `default_method`."""
    import yaml
    if not Path(path).exists():
        return {}
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    bad = {k: v for k, v in data.items() if v not in METHODS}
    if bad:
        raise ValueError(f"{Path(path).name}: unknown method(s) {bad}; use one of {METHODS}")
    return {str(k): str(v) for k, v in data.items()}


def default_method(spec: str) -> str:
    """`round` for Fluent (its 1.5-unit strokes scale to uneven widths),
    `plain` for Material (drawn from its 40 px design, which reads well)."""
    return "plain" if spec.startswith(MS_PREFIX) else "round"


def method(spec: str) -> str:
    return drawing().get(spec) or default_method(spec)


def own_size() -> frozenset[str]:
    """Icons drawn at each app's own size (method ``small``)."""
    return frozenset(s for s, m in drawing().items() if m == "small")


SUPERSAMPLE = 16


def _disk_morph(m: np.ndarray, radius: int, erode: bool) -> np.ndarray:
    """Erode or dilate `m` by a disk of `radius` px (NumPy only)."""
    if radius <= 0:
        return m
    h, w = m.shape
    pad = np.pad(m, radius, constant_values=False)
    acc = np.ones_like(m) if erode else np.zeros_like(m)
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            if dx * dx + dy * dy > radius * radius:
                continue
            sh = pad[radius + dy:radius + dy + h, radius + dx:radius + dx + w]
            acc = (acc & sh) if erode else (acc | sh)
    return acc


def _components(m: np.ndarray) -> list[tuple[int, int, int, int, np.ndarray]]:
    """Connected parts of a bool mask (8-connected), as (y0, x0, y1, x1, crop).

    Run-length labelling with union-find: one pass over the rows, so it is
    fast on the large supersampled masks without SciPy."""
    parent: list[int] = []

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    runs = []                     # (row, x0, x1, label)
    prev: list[tuple[int, int, int]] = []
    for y in range(m.shape[0]):
        row = m[y]
        d = np.diff(np.concatenate(([0], row.view(np.int8), [0])))
        starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
        cur = []
        for x0, x1 in zip(starts.tolist(), ends.tolist()):
            label = len(parent)
            parent.append(label)
            for px0, px1, pl in prev:
                if px0 <= x1 and x0 <= px1:          # touch, diagonals included
                    ra, rb = find(label), find(pl)
                    if ra != rb:
                        parent[max(ra, rb)] = min(ra, rb)
            cur.append((x0, x1, label))
            runs.append((y, x0, x1, label))
        prev = cur
    roots: dict[int, list] = {}
    for y, x0, x1, label in runs:
        r = find(label)
        b = roots.setdefault(r, [y, x0, y, x1, []])
        b[0], b[1] = min(b[0], y), min(b[1], x0)
        b[2], b[3] = max(b[2], y), max(b[3], x1)
        b[4].append((y, x0, x1))
    out = []
    for y0, x0, y1, x1, rows in roots.values():
        crop = np.zeros((y1 - y0 + 1, x1 - x0), dtype=bool)
        for y, a, b in rows:
            crop[y - y0, a - x0:b - x0] = True
        out.append((y0, x0, y1 + 1, x1, crop))
    return out


def _same_repeats(m: np.ndarray, ss: int) -> np.ndarray:
    """Redraw repeated parts of a drawing so every copy is identical.

    Parts of the same shape (same size within 1/4 px, overlapping by 90 %) are
    copies -- the dots of a grid, the bullets of a list, the keys of a
    keyboard. Each copy is replaced by the first one, moved so that the copies
    are a whole number of pixels apart; after the 1-bit cut they are the same
    pixels (maintainer's review, 2026-12-18)."""
    parts = [p for p in _components(m) if p[4].sum() >= ss * ss // 4]
    if len(parts) < 2:
        return m
    out = m.copy()
    used = [False] * len(parts)
    tol = max(1, ss // 4)
    for i, (y0, x0, y1, x1, crop) in enumerate(parts):
        if used[i]:
            continue
        group = [i]
        for j in range(i + 1, len(parts)):
            if used[j]:
                continue
            c2 = parts[j][4]
            if abs(c2.shape[0] - crop.shape[0]) > tol or abs(c2.shape[1] - crop.shape[1]) > tol:
                continue
            hh, ww = min(c2.shape[0], crop.shape[0]), min(c2.shape[1], crop.shape[1])
            a, b = crop[:hh, :ww], c2[:hh, :ww]
            if (a & b).sum() >= 0.9 * max(1, (a | b).sum()):
                group.append(j)
        if len(group) < 2:
            continue
        for j in group:
            used[j] = True
        ref = parts[i][4]
        for j in group[1:]:
            ty0, tx0 = parts[j][0], parts[j][1]
            ny0 = y0 + round((ty0 - y0) / ss) * ss
            nx0 = x0 + round((tx0 - x0) / ss) * ss
            out[ty0:parts[j][2], tx0:parts[j][3]] &= ~parts[j][4]
            hh = min(ref.shape[0], out.shape[0] - ny0)
            ww = min(ref.shape[1], out.shape[1] - nx0)
            if ny0 >= 0 and nx0 >= 0 and hh > 0 and ww > 0:
                out[ny0:ny0 + hh, nx0:nx0 + ww] |= ref[:hh, :ww]
    return out


def _coverage(m: np.ndarray, w: int, h: int, dy: int, dx: int) -> np.ndarray:
    """Per-pixel coverage of the hi-res mask `m` moved by (dy, dx) hi-res px."""
    ss = SUPERSAMPLE
    pad = np.pad(m, ((ss, ss), (ss, ss)))
    sh = pad[ss - dy:ss - dy + h * ss, ss - dx:ss - dx + w * ss]
    return sh.reshape(h, ss, w, ss).mean(axis=(1, 3))


@lru_cache(maxsize=4096)
def _scaled_drawing(svg: bytes, w: int, h: int, how: str) -> bytes:
    """A drawing scaled to w x h, cut to 1 bit with care. Returns it packed.

    1. ``round`` / ``thin``: rendered SUPERSAMPLE times larger, the typical
       stroke width is measured as 2 x area / perimeter and the drawing is
       eroded (or, for ``round``, dilated) by a disk until that width is a
       whole number of pixels. A stroke exactly n px wide covers n pixels at
       50 % wherever it lies, so frames get one thickness; a 24 px Fluent design
       drawn at 36 px has 2.25 px strokes, which came out 2 or 3 px.
    2. Every method: the drawing is moved by a fraction of a pixel (steps of
       1/8 px) to where the fewest pixels are half covered -- what font hinting
       does. Lines of equal width then land on equal numbers of pixels, and a
       symmetric arrow head, + or x stays symmetric (maintainer's review,
       2026-12-18: most remaining faults were such asymmetries).
    3. A pixel is lit when at least half of it is covered."""
    import cairosvg
    from PIL import Image
    ss = SUPERSAMPLE
    png = cairosvg.svg2png(bytestring=svg, output_width=w * ss, output_height=h * ss)
    m = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA").getchannel("A")) > ALPHA_CUT
    if how in ("round", "thin"):
        edges = sum(int((m & ~np.roll(m, s, a)).sum()) for a in (0, 1) for s in (1, -1))
        width = 2 * int(m.sum()) / max(1, edges) / ss
        if how == "thin":
            whole = int(width) if width - int(width) < 0.75 else int(width) + 1
            whole = min(max(1, whole), width)       # never thicken
        else:
            whole = max(1, round(width))
        radius = int(round(abs(width - whole) / 2 * ss))
        m = _disk_morph(m, radius, erode=width > whole)
    m = _same_repeats(m, ss)
    best = None
    for dy in range(0, ss, 2):
        for dx in range(0, ss, 2):
            c = _coverage(m, w, h, dy, dx)
            score = float(np.minimum(c, 1 - c).sum())
            if best is None or score < best[0]:
                best = (score, c)
    return np.packbits(best[1] >= 0.5).tobytes()


@lru_cache(maxsize=None)
def load_sidecar(icon_dir: Path) -> dict[str, str]:
    """{file stem: spec} for the PNGs in `icon_dir` that have a vector source."""
    import yaml
    p = Path(icon_dir) / SIDECAR
    if not p.exists():
        return {}
    return {str(k): str(v) for k, v in (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).items()}


def render(spec: str, region: tuple[int, int, int, int], fit: str = "contain",
           slot_w: int = 72, slot_h: int = 40,
           vector_dir: Path = VECTOR_DIR, target: int | None = None,
           anchor: str | None = None, how: str | None = None) -> np.ndarray | None:
    """A bool (slot_h, slot_w) mask with the icon centred in `region`, or None
    when no design of `spec` is stored.

    `target` overrides the height the region gives (the generator passes the
    largest height any app draws this icon at, so one icon has one size). A
    drawing larger than the region stays centred on it and is moved, never cut,
    to stay inside the cell.

    `anchor` (the region's, e.g. "bottom-right") puts the drawing in that corner
    of the region instead of its centre. Regions of different sizes share the
    corner, so one icon lands on the same pixels in every app and the cells are
    one library entry."""
    import cairosvg
    from PIL import Image

    available = sizes(spec, vector_dir)
    if not available:
        return None
    x0, y0, bw, bh = region
    if fit == "stretch":
        design, _ = choose(available, max(bw, bh), spec)
        w, h = bw, bh
    else:
        design, drawn = choose(available, target or min(bw, bh), spec)
        w = h = min(drawn, slot_w, slot_h)
    override = override_path(spec, w, vector_dir)
    if fit != "stretch" and override.exists():
        # A hand-corrected drawing for this icon at this size (1-bit, w x w).
        alpha = np.asarray(Image.open(override).convert("RGBA").getchannel("A"))
        if alpha.shape != (h, w):
            raise ValueError(f"{override.name} is {alpha.shape[1]}x{alpha.shape[0]}, not {w}x{h}")
    else:
        svg = svg_path(spec, design, vector_dir).read_bytes()
        if spec.startswith(MS_PREFIX) and fit != "stretch" and design != w:
            opsz = opsz_path(spec, w, vector_dir)
            if opsz.exists():
                svg = opsz.read_bytes()
            else:
                MISSING_OPSZ.add((spec, w))
        how = how or method(spec)
        if design != w and how in ("plain", "round", "thin"):
            packed = _scaled_drawing(svg, w, h, how)
            alpha = np.unpackbits(np.frombuffer(packed, np.uint8))[:w * h].reshape(h, w) * 255
        else:
            png = cairosvg.svg2png(bytestring=svg, output_width=w, output_height=h)
            alpha = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA").getchannel("A"))
    icon = alpha > ALPHA_CUT
    mask = np.zeros((slot_h, slot_w), dtype=bool)
    a = (anchor or "").lower()
    ox = x0 + bw - w if "right" in a else x0 if "left" in a else x0 + (bw - w) // 2
    oy = y0 + bh - h if "bottom" in a else y0 if "top" in a else y0 + (bh - h) // 2
    ox = min(max(0, ox), slot_w - w)
    oy = min(max(0, oy), slot_h - h)
    mask[oy:oy + h, ox:ox + w] = icon
    return mask


def store(spec: str, svgs: dict[int, bytes], vector_dir: Path = VECTOR_DIR) -> None:
    """Write the design SVGs of `spec` ({size: svg bytes}) into `vector_dir`."""
    vector_dir.mkdir(parents=True, exist_ok=True)
    for size, data in svgs.items():
        svg_path(spec, size, vector_dir).write_bytes(data)
    sizes.cache_clear()


def record(icon_dir: Path, stem: str, spec: str) -> None:
    """Add `stem: spec` to `icon_dir`'s sidecar, keeping it sorted."""
    import yaml
    p = Path(icon_dir) / SIDECAR
    data = {}
    if p.exists():
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    data[stem] = spec
    p.write_text("# Icon PNG -> the Fluent / Material icon it was drawn from.\n"
                 "# Written by icon_fetch.fluent; read by vector_icons.render.\n"
                 + yaml.safe_dump(dict(sorted(data.items())), allow_unicode=True,
                                  sort_keys=False), encoding="utf-8")
    load_sidecar.cache_clear()
