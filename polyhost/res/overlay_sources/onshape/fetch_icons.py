#!/usr/bin/env python3
"""Fetch + render the Onshape Part Studio shortcut icons (reproducible).

Glyphs are Microsoft Fluent UI System Icons (MIT), with Material Symbols
(Apache-2.0) where Fluent has none (`ms:` entries). The CAD glyphs that other
sets of this repository already draw (sketch constraints, standard views,
extrude, revolve, fillet, ...) are byte copies from those sets
(`icon_fetch.borrow`), so one tool shows one picture across the CAD apps. The
view-rotation keys carry their angle (`action_variants.tagged`), the pan keys
their direction (`action_variants.arrowed`) and the show/hide keys an eye
(`action_variants.combined`).

The ESC mark is drawn here: Onshape's logo belongs to PTC and is not published
under a free licence (and is not in Simple Icons), so a rounded-square outline
with the monogram "On" stands in for it, in the style of the Figma mark.

    pip install cairosvg
    PYTHONPATH=. python polyhost/res/overlay_sources/onshape/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

RENDER_PX = 96
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# Byte copies from sibling sets (file -> folder).
BORROW = {
    **{f: "freecad" for f in (
        "front.png", "rear.png", "left.png", "right.png", "top.png", "bottom.png",
        "isometric.png", "coincident.png", "equal.png", "horizontal.png",
        "vertical.png", "parallel.png", "perpendicular.png", "tangent.png",
        "symmetric.png", "dimension.png", "pointonobj.png", "boxzoom.png",
        "storeview.png", "rename.png")},
    **{f: "fusion" for f in (
        "extrude.png", "fillet.png", "offset.png", "trim.png", "construction.png",
        "project.png", "circle.png", "rectangle.png", "line.png", "visibility.png",
        )},
    **{f: "inventor" for f in ("revolve.png", "sketch2d.png", "workplane.png", "slice.png")},
    "arc.png": "sketchup",
    "zoomfit.png": "figma",
}

FLUENT = {
    "commit": "Checkmark",
    "commitrepeat": "ms:done_all",
    "deselect": "ms:deselect",
    "curveanalysis": "ms:ssid_chart",
    "dihedral": "ms:architecture",
    "mateconn": "ms:deployed_code",
    "shortcuts": "Keyboard",
    "measure": "ms:square_foot",
    "recenttab": "ms:tab_recent",
    "tabmanager": "Tabs",
    "searchtools": "ms:manage_search",
    "selectother": "Cursor Click",
    "feedback": "Bug",
    "highquality": "ms:high_quality",
    "extend": "ms:keyboard_tab",
    "linearc": "ms:sync_alt",
    "pierce": "Pin",
    "fix": "ms:lock",
    "concentric": "Target",
    "toolbar": "Toolbox",
    "normalto": "ms:flip",
    "_up": "ms:arrow_upward",
    "_down": "ms:arrow_downward",
    "_left": "ms:arrow_back",
    "_right": "ms:arrow_forward",
    "_pan": "ms:pan_tool",
}

DIRS = ("up", "down", "left", "right")
VARIANTS = {
    # arrows rotate the view by 15 degrees, Shift by 90, Ctrl by 5
    **{f"rot15{d}.png": ("tag", f"_{d}.png", "15") for d in DIRS},
    **{f"rot90{d}.png": ("tag", f"_{d}.png", "90") for d in DIRS},
    **{f"rot5{d}.png": ("tag", f"_{d}.png", "5") for d in DIRS},
    # Ctrl+Shift+arrows pan the view
    **{f"pan{d}.png": ("arrow", "_pan.png", d) for d in DIRS},
    # show / hide toggles
    "showplanes.png": ("combine", "workplane.png", "visibility.png"),
    "showsketches.png": ("combine", "sketch2d.png", "visibility.png"),
    "showconstr.png": ("combine", "construction.png", "visibility.png"),
    "showmateconn.png": ("combine", "mateconn.png", "visibility.png"),
    # constraints drawn from another constraint glyph with a letter
    "curvature.png": ("tag", "arc.png", "G2"),
    "normal.png": ("tag", "perpendicular.png", "N"),
}


def _save(mask: Image.Image, path: Path) -> None:
    a = mask.resize((RENDER_PX, RENDER_PX), Image.LANCZOS)
    rgba = np.zeros((RENDER_PX, RENDER_PX, 4), np.uint8)
    rgba[..., :3] = 255
    rgba[..., 3] = np.asarray(a)
    Image.fromarray(rgba, "RGBA").save(path)


def draw_center_rect(path: Path) -> None:
    """Center point rectangle (R): a rectangle outline with a cross at its
    centre. White on transparent."""
    u = RENDER_PX * 4
    m = Image.new("L", (u, u), 0)
    d = ImageDraw.Draw(m)
    w = int(u * 0.06)
    d.rectangle([0.10 * u, 0.22 * u, 0.90 * u, 0.78 * u], outline=255, width=w)
    c, t = 0.5 * u, 0.12 * u
    d.line([(c - t, c), (c + t, c)], fill=255, width=w)
    d.line([(c, c - t), (c, c + t)], fill=255, width=w)
    _save(m, path)


def draw_mark(path: Path) -> None:
    """Substitute program mark (NOT Onshape's logo): a rounded-square outline
    with the monogram "On", white on transparent."""
    u = RENDER_PX * 4
    m = Image.new("L", (u, u), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0.06 * u, 0.06 * u, 0.94 * u, 0.94 * u],
                        radius=0.18 * u, outline=255, width=int(u * 0.07))
    font = ImageFont.truetype(BOLD, int(u * 0.44))
    d.text((0.5 * u, 0.5 * u), "On", font=font, fill=255, anchor="mm")
    _save(m, path)


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.borrow(BORROW, out)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    draw_center_rect(out / "centerrect.png")
    print("  centerrect.png  <- drawn")
    draw_mark(out / "onshape.png")
    print("  onshape.png  <- drawn substitute mark")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
