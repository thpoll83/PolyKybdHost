#!/usr/bin/env python3
"""Fetch the darktable shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Keys that do a related but different
action get a variant (arrow, word or digit tag) from `action_variants`.

The ESC mark is darktable's app icon (data/pixmaps/scalable/darktable.svg,
GPL-3.0-or-later), reduced to a 36x36 1-bit mark: the seven coloured aperture
blades and the centre dot lit, the dark gaps between them unlit. See
SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/darktable/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

FLUENT = {
    # --- views and panels (all views) ---
    "tethering":    "ms:photo_camera",
    "lighttable":   "ms:photo_library",
    "darkroom":     "ms:tune",
    "map":          "ms:map",
    "slideshow":    "ms:slideshow",
    "print":        "Print",
    "_panels":      "ms:side_navigation",
    "collapsing":   "ms:unfold_less",
    "_panel":       "ms:dock_to_left",
    "header":       "ms:web_asset",
    "filmstrip":    "ms:view_carousel",
    "tooltips":     "ms:tooltip",
    "focuspeaking": "ms:center_focus_strong",
    "accels":       "ms:keyboard",
    "filmroll":     "ms:folder_open",
    # --- rating, labels, selection, history (lighttable and darkroom) ---
    "_star":        "ms:star",
    "reject":       "ms:block",
    "_colorlabel":  "ms:radio_button_unchecked",
    "copyhistory":  "ms:content_copy",
    "pastehistory": "ms:content_paste",
    "duplicate":    "Document Copy",
    "selectnone":   "ms:deselect",
    "invert":       "ms:flip",
    "export":       "ms:ios_share",
    "tag":          "Tag",
    "collection":   "ms:history",
    "import":       "ms:add_photo_alternate",
    # --- lighttable ---
    "first":        "ms:first_page",
    "last":         "ms:last_page",
    "pageup":       "ms:keyboard_double_arrow_up",
    "pagedown":     "ms:keyboard_double_arrow_down",
    "culling":      "ms:view_column",
    "preview":      "ms:preview",
    "infos":        "Info",
    "selectsingle": "ms:check_box",
    "ungroup":      "ms:ungroup",
    "zoommax":      "ms:zoom_out_map",
    "zoommin":      "ms:zoom_in_map",
    # --- darkroom ---
    "colorassess":  "ms:crop_square",
    "rawover":      "ms:exposure",
    "overexposed":  "ms:warning",
    "softproof":    "ms:print_connect",
    "gamut":        "ms:palette",
    "guides":       "ms:grid_3x3",
    "fullpreview":  "ms:visibility",
    "forcepan":     "ms:pan_tool",
    "_move":        "ms:open_with",
    "_zoom":        "ms:zoom_in",
    "zoomfill":     "ms:fit_screen",
    "zoomfit":      "ms:fullscreen_exit",
    "nextimage":    "Next",
    "previmage":    "Previous",
    "overlaycolor": "ms:format_color_fill",
    "_brush":       "ms:brush",
    "syncselect":   "ms:sync",
    "navthumb":     "ms:picture_in_picture",
    "histogram":    "ms:bar_chart",
    "deletemask":   "ms:layers_clear",
    "exposure":     "ms:exposure_plus_1",
    "crop":         "ms:crop",
    "rotateccw":    "ms:rotate_left",
    "rotatecw":     "ms:rotate_right",
    "_rotation":    "ms:rotate_90_degrees_cw",
}

VARIANTS = {
    "panelleft.png":     ("arrow", "_panel.png", "left"),
    "panelright.png":    ("arrow", "_panel.png", "right"),
    "paneltop.png":      ("arrow", "_panel.png", "up"),
    "panelbottom.png":   ("arrow", "_panel.png", "down"),
    "allpanels.png":     ("tag", "_panels.png", "ALL"),
    "stars0.png":        ("tag", "_star.png", "0"),
    "labelred.png":      ("tag", "_colorlabel.png", "RED"),
    "labelyellow.png":   ("tag", "_colorlabel.png", "YEL"),
    "labelgreen.png":    ("tag", "_colorlabel.png", "GRN"),
    "labelblue.png":     ("tag", "_colorlabel.png", "BLU"),
    "labelpurple.png":   ("tag", "_colorlabel.png", "PUR"),
    "copyselective.png": ("tag", "copyhistory.png", "SEL"),
    "pasteselective.png": ("tag", "pastehistory.png", "SEL"),
    "duplicatevirgin.png": ("tag", "duplicate.png", "NEW"),
    "redotag.png":       ("tag", "tag.png", "RE"),
    "prevcollection.png": ("arrow", "collection.png", "left"),
    "selectfirst.png":   ("tag", "first.png", "SEL"),
    "selectlast.png":    ("tag", "last.png", "SEL"),
    "selectpageup.png":  ("tag", "pageup.png", "SEL"),
    "selectpagedown.png": ("tag", "pagedown.png", "SEL"),
    "cullingfree.png":   ("tag", "culling.png", "ALL"),
    "cullingrestrict.png": ("tag", "culling.png", "RES"),
    "previewfree.png":   ("tag", "preview.png", "ALL"),
    "previewfocus.png":  ("tag", "preview.png", "FOC"),
    "colorassess2.png":  ("tag", "colorassess.png", "2"),
    "panleft.png":       ("arrow", "_move.png", "left"),
    "panright.png":      ("arrow", "_move.png", "right"),
    "panup.png":         ("arrow", "_move.png", "up"),
    "pandown.png":       ("arrow", "_move.png", "down"),
    "hardnessup.png":    ("tag", "_brush.png", "H+"),
    "hardnessdown.png":  ("tag", "_brush.png", "H-"),
    "opacityup.png":     ("tag", "_brush.png", "O+"),
    "opacitydown.png":   ("tag", "_brush.png", "O-"),
    "rotationup.png":    ("tag", "_rotation.png", "+"),
    "rotationdown.png":  ("tag", "_rotation.png", "-"),
    "rotation.png":      ("tag", "_rotation.png", "SET"),
    "zoomcloseup.png":   ("tag", "_zoom.png", "1:1"),
}
for _d in "12345":
    VARIANTS[f"stars{_d}.png"] = ("tag", "_star.png", _d)

# darktable's app icon, pinned to a commit of the darktable repository.
DARKTABLE_SVG_URL = ("https://raw.githubusercontent.com/darktable-org/darktable/"
                     "022da78a5ed243612b86b479eef170100408d9a1/data/pixmaps/scalable/darktable.svg")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1


def _darktable_mark(dest: Path, px: int = MARK_PX) -> None:
    """darktable's icon as a px*px 1-bit mark: the coloured blades (high
    saturation) and the light centre dot lit, the dark gaps unlit."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import cairosvg
    import numpy as np
    from PIL import Image
    req = urllib.request.Request(DARKTABLE_SVG_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        svg = r.read()
    png = cairosvg.svg2png(bytestring=svg, output_width=512, output_height=512)
    a = np.array(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)
    rgb = a[..., :3]
    spread = rgb.max(axis=2) - rgb.min(axis=2)
    lit = ((spread > 60) | (rgb.min(axis=2) > 150)) & (a[..., 3] > 128)
    small = np.asarray(Image.fromarray((lit * 255).astype("uint8"))
                       .resize((px, px), Image.BOX)) > 128
    v = Image.fromarray((small * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- darktable icon, 1-bit mark")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    _darktable_mark(out / "darktable.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
