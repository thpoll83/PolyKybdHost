#!/usr/bin/env python3
"""Fetch the Soranix shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Where the action is the same as in the
Winamp set (transport, volume, shuffle, repeat), the same glyph is used. The ESC
mark is the Soranix logo (MIT, icons/icon-512.png of the Soranix repository):
a 32x32 1-bit trace of its black outlines. See SOURCES.md.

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
MARK_PX = 32    # drawn at keycap size, so the generator copies it 1:1
DARK_LUMA = 140  # pixels at this luma or darker are lit


def _soranix_mark(dest: Path, px: int = MARK_PX) -> None:
    """The Soranix logo as a px*px 1-bit trace: the logo cropped to its drawn
    pixels, scaled to the square, pixels at luma DARK_LUMA or darker lit. That
    lights the black outlines of the bolt and the diamond."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    from PIL import Image, ImageOps
    req = urllib.request.Request(SORANIX_ICON_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        icon = Image.open(io.BytesIO(r.read())).convert("RGBA")
    white = Image.new("RGBA", icon.size, "white")
    white.alpha_composite(icon)
    src = white.convert("L")
    src = src.crop(ImageOps.invert(src).getbbox())
    a = src.resize((px, px), Image.LANCZOS).point(lambda v: 255 if v <= DARK_LUMA else 0)
    Image.merge("RGBA", (a, a, a, a)).save(dest)
    print(f"  {dest.name}  <- Soranix logo, 1-bit trace")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    _soranix_mark(out / "soranix.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
