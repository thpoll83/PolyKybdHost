#!/usr/bin/env python3
"""Fetch the Popamp shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Popamp copies Winamp's keys, so where
the action is the same as in the Winamp set, the same glyph is used.

The ESC mark is Popamp's own logo (assets/logo/popamp.svg, MIT OR Apache-2.0),
reduced to a 36x36 1-bit mark: the red ring and the yellow outline of the bolt
lit. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/popamp/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import icon_fetch  # noqa: E402

FLUENT = {
    # --- transport (as in the Winamp set) ---
    "previous":     "Previous",
    "play":         "Play",
    "pause":        "Pause",
    "stop":         "Stop",
    "next":         "Next",
    "rewind":       "Rewind",
    "forward":      "Fast Forward",
    "startlist":    "Arrow Previous",
    "endlist":      "Arrow Next",
    "stopafter":    "ms:stop_circle",
    "fadeout":      "ms:music_off",
    "volumeup":     "ms:volume_up",
    "volumedown":   "ms:volume_down",
    "repeat":       "Arrow Repeat All",
    "shuffle":      "ms:shuffle",
    "manualadv":    "ms:touch_app",
    # --- open, jump, bookmarks ---
    "openfile":     "Document",
    "openfolder":   "Folder Open",
    "openurl":      "Globe",
    "jumpfile":     "Search",
    "jumptime":     "Clock",
    "history":      "History",
    "fileinfo":     "Tag",
    "albumart":     "ms:image",
    "addbookmark":  "Bookmark Add",
    "removebookmark": "Bookmark Off",
    # --- windows ---
    "mainwindow":   "ms:web_asset",
    "playlisted":   "ms:queue_music",
    "equalizer":    "ms:tune",
    "library":      "ms:library_music",
    "skins":        "ms:palette",
    "windowshade":  "ms:unfold_less",
    "doublesize":   "ms:open_in_full",
    "easymove":     "ms:open_with",
    "ontop":        "ms:push_pin",
    "cyclefocus":   "ms:select_window",
    "arrangeleft":  "ms:north_west",
    "arrangeright": "ms:north_east",
    "closewindow":  "Dismiss",
    "preferences":  "Settings",
    "mainmenu":     "Navigation",
    "timemode":     "ms:timer",
    "visselect":    "ms:graphic_eq",
    "vistoggle":    "ms:bar_chart",
    "about":        "Info",
    # --- playlist window ---
    "playselected": "ms:playlist_play",
    "moveup":       "ms:move_up",
    "movedown":     "ms:move_down",
    "remove":       "ms:playlist_remove",
    "crop":         "ms:crop",
    "removemissing": "ms:link_off",
    "clearlist":    "ms:clear_all",
    "invert":       "ms:flip",
    "openplaylist": "ms:file_open",
    "saveplaylist": "Save",
    "reverse":      "ms:swap_vert",
    "randomize":    "ms:casino",
    "sorttitle":    "ms:sort_by_alpha",
    "sortfile":     "ms:sort",
    "sortpath":     "ms:account_tree",
    "explorefolder": "ms:folder_open",
}

# Popamp's logo, pinned to a commit of the Popamp repository.
POPAMP_SVG_URL = ("https://raw.githubusercontent.com/popamp/popamp/"
                  "2d62e572d0730e946e353a9533dbd5e2156a0e8f/assets/logo/popamp.svg")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1


def _popamp_mark(dest: Path, px: int = MARK_PX) -> None:
    """Popamp's logo as a px*px 1-bit mark: the red ring and the yellow bolt
    (its outline and halo) lit, the metal knob and the bolt's dark fill unlit."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import cairosvg
    import numpy as np
    from PIL import Image
    req = urllib.request.Request(POPAMP_SVG_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        svg = r.read()
    png = cairosvg.svg2png(bytestring=svg, output_width=512, output_height=512)
    a = np.array(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)
    r, g, b, al = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    ring = (r > 200) & (g < 120) & (al > 128)
    bolt = (r > 200) & (g > 180) & (b < 200) & (al > 128)

    def reduce(m: "np.ndarray") -> "np.ndarray":
        return np.asarray(Image.fromarray((m * 255).astype("uint8"))
                          .resize((px, px), Image.BOX)) > 110

    lit = reduce(ring) | reduce(bolt)
    v = Image.fromarray((lit * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- Popamp logo, 1-bit mark")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    _popamp_mark(out / "popamp.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
