#!/usr/bin/env python3
"""Fetch the NewAmp shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Where the action is the same as in the
Winamp and Soranix sets, the same glyph is used.

The ESC mark is drawn here, not taken from NewAmp: its README says the NewAmp
name and logo are not covered by its MIT licence. The mark is a ring with the
name on two lines (NEW / AMP) in Bebas Neue (SIL OFL 1.1), after the round
badge of NewAmp's own icon. It is drawn from code and a pinned font, so every
run redraws it. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/newamp/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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
    "volumeboost":  "ms:campaign",
    # --- track ---
    "love":         "Heart",
    "star":         "Star",
    "clearrating":  "Star Off",
    # --- library and queue ---
    "search":       "Search",
    "quickplay":    "ms:bolt",
    "playrow":      "ms:playlist_play",
    "addqueue":     "ms:queue_music",
    "playnext":     "ms:low_priority",
    "openfile":     "Document",
    "addfolder":    "Folder Add",
    # --- windows and skins ---
    "fullscreenvis": "ms:fit_screen",
    "nextskin":     "ms:palette",
    "deckmode":     "ms:close_fullscreen",
    "snapshot":     "Camera",
}

MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1
SS = 8          # supersampling of the drawing
RING = 2.5      # ring width in keycap pixels


def _newamp_mark(dest: Path, px: int = MARK_PX) -> None:
    """A ring with NEW over AMP inside, px*px, 1 bit."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    import game_set
    bebas = game_set.bebas()
    im = Image.new("L", (px * SS, px * SS), 0)
    d = ImageDraw.Draw(im)
    d.ellipse([0, 0, px * SS - 1, px * SS - 1], fill=255)
    d.ellipse([RING * SS, RING * SS, (px - RING) * SS - 1, (px - RING) * SS - 1], fill=0)

    def text(t: str, box: tuple[float, float, float, float]) -> None:
        x0, y0, x1, y1 = box
        for size in range(400, 8, -2):
            font = ImageFont.truetype(str(bebas), size)
            b = font.getbbox(t)
            if b[2] - b[0] <= (x1 - x0) * SS and b[3] - b[1] <= (y1 - y0) * SS:
                break
        w, h = b[2] - b[0], b[3] - b[1]
        d.text(((x0 + x1) * SS / 2 - w / 2 - b[0], (y0 + y1) * SS / 2 - h / 2 - b[1]),
               t, font=font, fill=255)

    text("NEW", (8, 8, 28, 17))
    text("AMP", (8, 19, 28, 28))
    lit = np.asarray(im.resize((px, px), Image.BOX)) > 110
    v = Image.fromarray((lit * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- drawn NEW / AMP badge")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    _newamp_mark(out / "newamp.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
