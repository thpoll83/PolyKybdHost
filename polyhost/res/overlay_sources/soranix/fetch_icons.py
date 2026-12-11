#!/usr/bin/env python3
"""Fetch the Soranix shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Where the action is the same as in the
Winamp set (transport, volume, shuffle, repeat), the same glyph is used. The ESC
mark is the Soranix logo (MIT, icons/icon-512.png of the Soranix repository):
the green bolt drawn filled, the black diamond behind it as an outline with a
1 px gap around the bolt. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/soranix/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import icon_fetch  # noqa: E402

FLUENT = {
    # --- transport ---
    "playpause":    "ms:play_pause",
    "previous":     "Previous",
    "play":         "Play",
    "pause":        "Pause",
    "stop":         "Stop",
    "next":         "Next",
    "rewind":       "Rewind",
    "forward":      "Fast Forward",
    "volumeup":     "ms:volume_up",
    "volumedown":   "ms:volume_down",
    "mute":         "ms:volume_off",
    "repeat":       "Arrow Repeat All",
    "shuffle":      "ms:shuffle",
    # --- library, playlist, search ---
    "library":      "ms:library_music",
    "newplaylist":  "ms:playlist_add",
    "remove":       "ms:playlist_remove",
    "playselected": "ms:playlist_play",
    "search":       "Search",
    "findinlist":   "ms:manage_search",
    "pastelink":    "Link",
    "back":         "Arrow Left",
    "forwardnav":   "Arrow Right",
    # --- windows and options ---
    "equalizer":    "ms:tune",
    "timemode":     "ms:timer",
    "doublesize":   "ms:open_in_full",
    "minimode":     "ms:close_fullscreen",
}

# The Soranix logo, pinned to a commit of the Soranix repository (MIT).
SORANIX_ICON_URL = ("https://raw.githubusercontent.com/mixooo/Soranix/"
                    "79c46677eec7ffc5db23fe8218323fcf41e51e35/icons/icon-512.png")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1
BOLT_OUTLINE = 25   # MaxFilter size, in 512 px source pixels: the bolt's black outline
GAP = 1         # keycap pixels kept unlit between the bolt and the diamond


def _soranix_mark(dest: Path, px: int = MARK_PX) -> None:
    """The Soranix logo as a px*px 1-bit mark: the green bolt lit as a filled
    shape, the dark diamond lit as an outline, unlit within GAP px of the bolt
    so the bolt reads as lying on top of the diamond."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import numpy as np
    from PIL import Image, ImageFilter
    req = urllib.request.Request(SORANIX_ICON_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        icon = Image.open(io.BytesIO(r.read())).convert("RGBA")
    a = np.array(icon).astype(int)
    r, g, b, al = a[..., 0], a[..., 1], a[..., 2], a[..., 3]
    green = (g > r + 60) & (g > b + 30) & (al > 128)
    dark = ((r + g + b) / 3 < 100) & (al > 128)
    box = Image.fromarray(((green | dark) * 255).astype("uint8")).getbbox()

    def mask(m: "np.ndarray") -> Image.Image:
        return Image.fromarray((m * 255).astype("uint8")).crop(box)

    green_img, dark_img = mask(green), mask(dark)
    bolt_img = green_img.filter(ImageFilter.MaxFilter(BOLT_OUTLINE))
    lit_green = np.array(green_img.resize((px, px), Image.BOX)) > 110
    bolt = np.array(bolt_img.resize((px, px), Image.BOX)) > 110
    lit_dark = np.array(dark_img.resize((px, px), Image.BOX)) > 90
    halo = np.array(Image.fromarray((bolt * 255).astype("uint8"))
                    .filter(ImageFilter.MaxFilter(2 * GAP + 1))) > 0
    lit = lit_green | (lit_dark & ~halo)
    v = Image.fromarray((lit * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- Soranix logo, 1-bit mark")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    _soranix_mark(out / "soranix.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
