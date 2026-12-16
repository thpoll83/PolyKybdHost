#!/usr/bin/env python3
"""Fetch + render the Penpot workspace shortcut icons (reproducible).

Glyphs are Microsoft Fluent UI System Icons (MIT), with Material Symbols
(Apache-2.0) where Fluent has none (`ms:` entries). The design-tool glyphs that
Figma's set already has (tools, arrange, component, properties) are copied from
`../figma/icons/` with `icon_fetch.borrow`, so the two editors show the same
picture for the same tool. The opacity keys 1 to 0 carry their percentage
(`action_variants.tagged`), and the snap toggles are their guide glyph with a
pin (`action_variants.combined`). The ESC mark is the Penpot logo from Simple
Icons (CC0 artwork; nominative use, see `../brand_marks.py`).

    pip install cairosvg
    PYTHONPATH=. python polyhost/res/overlay_sources/penpot/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import (  # noqa: E402
    action_variants, brand_marks, dcc_glyphs, icon_fetch)

# Same drawing as the Figma set (byte-identical copy).
BORROW = {name: "figma" for name in (
    "move.png", "rectangle.png", "ellipse.png", "line.png", "pen.png",
    "text.png", "comment.png", "eyedropper.png", "frame.png", "scale.png",
    "pencil.png", "rulers.png", "zoomfit.png", "zoomsel.png", "tofront.png",
    "toback.png", "mask.png", "export.png", "component.png", "detach.png",
    "copyprops.png", "pasteprops.png", "frameselection.png", "placeimage.png",
    "pasteoversel.png", "ungroup.png", "rename.png", "strikethrough.png",
    "duplicate.png", "group.png",
)}

FLUENT = {
    # single keys
    "focus": "ms:center_focus_strong",
    "lensin": "ms:zoom_in_map",
    "lensout": "ms:zoom_out_map",
    "opacity": "ms:opacity",
    "pixelgrid": "ms:grid_4x4",
    "hideui": "ms:left_panel_close",
    "shortcuts": "Keyboard",
    "measure": "Arrow Autofit Width",
    "startedit": "ms:edit_square",
    "selnext": "Arrow Next",
    "selprev": "Arrow Previous",
    "selparent": "Arrow Curve Up Left",
    "nudgeup": "ms:arrow_upward",
    "nudgedown": "ms:arrow_downward",
    "nudgeleft": "ms:arrow_back",
    "nudgeright": "ms:arrow_forward",
    "fastup": "ms:keyboard_double_arrow_up",
    "fastdown": "ms:keyboard_double_arrow_down",
    "fastleft": "ms:keyboard_double_arrow_left",
    "fastright": "ms:keyboard_double_arrow_right",
    # Shift
    "flexlayout": "ms:view_week",
    "lockratio": "ms:aspect_ratio",
    "flipv": "Flip Vertical",
    "fliph": "Flip Horizontal",
    "thumbnail": "Image",
    "zoom100": "Ratio One To One",
    # Alt
    "alignleft": "Align Left",
    "alignright": "Align Right",
    "aligntop": "Align Top",
    "alignbottom": "Align Bottom",
    "alignhcenter": "Align Center Horizontal",
    "alignvcenter": "Align Center Vertical",
    "clearundo": "History Dismiss",
    "layers": "ms:layers",
    "assets": "Library",
    "colorpalette": "Color",
    "textpalette": "Text Font",
    "theme": "Dark Theme",
    "copylink": "Link",
    # Ctrl (Cmd on macOS)
    "findreplace": "ms:find_replace",
    "guides": "ms:grid_guides",
    "dynalign": "ms:auto_fix_normal",
    "forward": "ms:flip_to_front",
    "backward": "ms:flip_to_back",
    "gridlayout": "Grid",
    "hide": "Eye Off",
    "lock": "Lock Closed",
    "commentsoff": "Comment Off",
    "fontinc": "Font Increase",
    "fontdec": "Font Decrease",
    "history": "History",
    "plugins": "Puzzle Piece",
    "union": "Shape Union",
    "subtract": "Shape Subtract",
    "intersect": "Shape Intersect",
    "exclude": "Shape Exclude",
    "distributeh": "ms:horizontal_distribute",
    "distributev": "ms:vertical_distribute",
    "_pin": "Pin",
}

# Opacity 10 % ... 100 % on the keys 1 ... 0.
OPACITY = {str(d): f"{(d or 10) * 10}" for d in (1, 2, 3, 4, 5, 6, 7, 8, 9, 0)}

VARIANTS = {
    **{f"opacity{k}.png": ("tag", "opacity.png", v) for k, v in OPACITY.items()},
    "snappixel.png": ("combine", "pixelgrid.png", "_pin.png"),
    "snapguides.png": ("combine", "guides.png", "_pin.png"),
    "snapruler.png": ("combine", "rulers.png", "_pin.png"),
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.borrow(BORROW, out)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    dcc_glyphs.slashed(out / "mask.png", out / "unmask.png")
    print("  unmask.png  <- mask.png slashed")
    brand_marks.ensure(out / "penpot.png", "penpot")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
