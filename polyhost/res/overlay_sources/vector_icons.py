"""Pixel-exact keycap icons drawn straight from the Fluent / Material SVGs.

Fluent and Material Symbols draw each icon separately for a few pixel sizes
(Fluent 16-48, Material 20/24/40/48). A design drawn at its own size puts every
stroke on whole pixels. The old path rendered one design to a 96 px PNG and
shrank that PNG into the key region, two resamplings that left strokes between
pixels and broke them at the 1-bit cut.

This module keeps the SVG of every design size in ``vector/`` and draws the
icon in one pass:

* a design within ``NATIVE_SLACK`` px below the target height is drawn 1:1
  (Fluent 32 in a 32 or 36 px region, Fluent 28 in the 30 px default);
* otherwise the smallest larger design is drawn straight at the target height
  (Material 40 in a 32 px region, Fluent 48 in a 40 px region);
* otherwise the largest design is drawn at the target height.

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


def choose(available: tuple[int, ...], target: int) -> tuple[int, int]:
    """(design size, drawn size); the rule is icon_catalog.choose_size."""
    from polyhost.services.icon_catalog import choose_size
    return choose_size(available, target)


OWN_SIZE = VECTOR_DIR / "own_size.yaml"


@lru_cache(maxsize=None)
def own_size(path: Path = OWN_SIZE) -> frozenset[str]:
    """Icons the maintainer keeps at each app's own size: the one-size rule
    (generate_app_overlays.unified_icon_heights) leaves them out, because
    their bigger drawing reads worse (a list of specs, as in vector_sources)."""
    import yaml
    if not Path(path).exists():
        return frozenset()
    return frozenset(str(s) for s in (yaml.safe_load(Path(path).read_text(encoding="utf-8")) or []))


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
           anchor: str | None = None) -> np.ndarray | None:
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
        design, _ = choose(available, max(bw, bh))
        w, h = bw, bh
    else:
        design, drawn = choose(available, target or min(bw, bh))
        w = h = min(drawn, slot_w, slot_h)
    override = override_path(spec, w, vector_dir)
    if fit != "stretch" and override.exists():
        # A hand-corrected drawing for this icon at this size (1-bit, w x w).
        alpha = np.asarray(Image.open(override).convert("RGBA").getchannel("A"))
        if alpha.shape != (h, w):
            raise ValueError(f"{override.name} is {alpha.shape[1]}x{alpha.shape[0]}, not {w}x{h}")
    else:
        svg = svg_path(spec, design, vector_dir).read_bytes()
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
