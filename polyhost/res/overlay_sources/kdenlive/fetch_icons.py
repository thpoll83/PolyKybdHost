#!/usr/bin/env python3
"""Fetch the Kdenlive shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Keys that do a related but different
action get a variant (arrow, word or digit tag) from `action_variants`.

The ESC mark is Kdenlive's app icon (data/icons/sc-apps-kdenlive.svg,
LGPL-3.0-or-later), reduced to a 36x36 1-bit mark. Its nine bars are about one
pixel high at that size and merge under an area reduction, so each bar is
drawn on its own row with one unlit row between bars. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/kdenlive/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

FLUENT = {
    # --- monitor ---
    "playpause":    "ms:play_pause",
    "pause":        "Pause",
    "rewind":       "Rewind",
    "forward":      "Fast Forward",
    "frameback":    "ms:keyboard_arrow_left",
    "framefwd":     "ms:keyboard_arrow_right",
    "projectstart": "ms:first_page",
    "projectend":   "ms:last_page",
    "clipstart":    "ms:skip_previous",
    "clipend":      "ms:skip_next",
    "monitorfull":  "ms:fit_screen",
    "multitrack":   "ms:grid_view",
    "zonein":       "ms:line_start",
    "zoneout":      "ms:line_end",
    "_loop":        "ms:repeat",
    "switchmonitor": "ms:switch_video",
    "timecode":     "ms:timer",
    "playhead":     "ms:mouse",
    # --- timeline editing ---
    "record":       "Record",
    "mixclips":     "ms:merge",
    "selecttool":   "ms:arrow_selector_tool",
    "razortool":    "ms:content_cut",
    "spacertool":   "ms:space_bar",
    "render":       "ms:movie",
    "previewrender": "ms:preview",
    "insertbin":    "ms:create_new_folder",
    "_marker":      "ms:bookmark",
    "grab":         "ms:pan_tool",
    "overwrite":    "ms:vertical_align_bottom",
    "insert":       "ms:playlist_add",
    "extractzone":  "ms:compress",
    "lift":         "ms:upload",
    "zonetoselection": "ms:fit_width",
    "selectclip":   "ms:add_box",
    "deselectclip": "ms:indeterminate_check_box",
    "addselection": "ms:library_add",
    "_transition":  "ms:transition_fade",
    "extractclip":  "ms:playlist_remove",
    "duplicate":    "Document Copy",
    "cutclip":      "ms:vertical_split",
    "resizestart":  "ms:keyboard_tab_rtl",
    "resizeend":    "ms:keyboard_tab",
    "group":        "ms:join",
    "targetstream": "ms:alt_route",
    "timelinemarker": "ms:bookmark_add",
    "addsubtitle":  "ms:subtitles",
    "trackdisabled": "ms:visibility_off",
    "tracklock":    "ms:lock",
    "tracktarget":  "ms:my_location",
    "trackactive":  "ms:radio_button_checked",
    "collapse":     "ms:unfold_more",
    "_videotrack":  "ms:videocam",
    "_audiotrack":  "ms:music_note",
    # --- application ---
    "deselect":     "ms:deselect",
    "menubar":      "ms:menu",
    "hamburger":    "ms:menu_open",
    "keybindings":  "ms:keyboard",
    "contexthelp":  "ms:contact_support",
    "findaction":   "ms:manage_search",
    "_sequence":    "ms:tab",
    "parentfolder": "ms:drive_folder_upload",
}

VARIANTS = {
    "secondback.png":    ("tag", "frameback.png", "1s"),
    "secondfwd.png":     ("tag", "framefwd.png", "1s"),
    "zonestart.png":     ("tag", "zonein.png", "GO"),
    "zoneend.png":       ("tag", "zoneout.png", "GO"),
    "playzone.png":      ("tag", "playpause.png", "ZONE"),
    "loopzone.png":      ("tag", "_loop.png", "ZONE"),
    "snapprev.png":      ("tag", "frameback.png", "SNAP"),
    "snapnext.png":      ("tag", "framefwd.png", "SNAP"),
    "markerprev.png":    ("arrow", "_marker.png", "left"),
    "markernext.png":    ("arrow", "_marker.png", "right"),
    "deselecttransition.png": ("tag", "_transition.png", "-"),
    "cutallclips.png":   ("tag", "cutclip.png", "ALL"),
    "ungroup.png":       ("tag", "group.png", "UN"),
    "alldisabled.png":   ("tag", "trackdisabled.png", "ALL"),
    "alllocked.png":     ("tag", "tracklock.png", "ALL"),
    "alltargets.png":    ("tag", "trackactive.png", "ALL"),
    "activateall.png":   ("tag", "trackactive.png", "ON"),
    "sequencenext.png":  ("arrow", "_sequence.png", "right"),
    "sequenceprev.png":  ("arrow", "_sequence.png", "left"),
}
for _d in "123456789":
    VARIANTS[f"videotrack{_d}.png"] = ("tag", "_videotrack.png", _d)
    VARIANTS[f"audiotrack{_d}.png"] = ("tag", "_audiotrack.png", _d)
    VARIANTS[f"target{_d}.png"] = ("tag", "tracktarget.png", _d)

# Kdenlive's app icon, pinned to a commit of the Kdenlive repository.
KDENLIVE_SVG_URL = ("https://invent.kde.org/multimedia/kdenlive/-/raw/"
                    "e04053a389110f5254848237d56d9ff6fbb8d433/data/icons/sc-apps-kdenlive.svg")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1
BAR_TOP = 10    # row of the first bar; bar i is on row BAR_TOP + 2 * i


def _kdenlive_mark(dest: Path, px: int = MARK_PX) -> None:
    """Kdenlive's icon as a px*px 1-bit mark: the play triangle and the red
    playhead reduced by area, the nine light-blue bars drawn one row each."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import cairosvg
    import numpy as np
    from PIL import Image
    req = urllib.request.Request(KDENLIVE_SVG_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        svg = r.read()
    png = cairosvg.svg2png(bytestring=svg, output_width=512, output_height=512)
    a = np.array(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)
    r, b, al = a[..., 0], a[..., 2], a[..., 3]
    bars = (b > 200) & (r < 200) & (al > 128)
    rest = (al > 128) & ~bars
    lit = (np.asarray(Image.fromarray((rest * 255).astype("uint8"))
                      .resize((px, px), Image.BOX)) > 128).copy()
    rows = np.where(bars.any(axis=1))[0]
    groups, cur = [], [rows[0]]
    for y in rows[1:]:
        if y == cur[-1] + 1:
            cur.append(y)
        else:
            groups.append(cur)
            cur = [y]
    groups.append(cur)
    s = px / 512
    for i, g in enumerate(groups):
        xs = np.where(bars[g[len(g) // 2]])[0]
        lit[BAR_TOP + 2 * i, int(round(xs[0] * s)):int(xs[-1] * s) + 1] = True
    v = Image.fromarray((lit * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- Kdenlive icon, 1-bit mark")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    _kdenlive_mark(out / "kdenlive.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
