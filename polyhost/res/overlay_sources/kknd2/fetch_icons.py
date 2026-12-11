#!/usr/bin/env python3
"""Fetch + render the KKnD 2: Krossfire icons (reproducible).

KKnD 2 is a real-time strategy game. The group keys reuse the OpenRA set's
control group icons (copied from `../openra/icons/`). Every other key shows a
solid Font Awesome Free (CC BY 4.0) or game-icons.net (CC BY 3.0) icon in a
square frame, like the buttons of the game's sidebar; the bookmark keys show
the digit, with a plus for Ctrl. The ESC mark is KKND over a large 2 in Black
Ops One (SIL OFL 1.1). No art from the game is used. SOURCES.md credits each
icon.

    pip install cairosvg numpy pillow
    PYTHONPATH=. python polyhost/res/overlay_sources/kknd2/fetch_icons.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources.cnc_remastered import fetch_icons as cnc  # noqa: E402
from polyhost.res.overlay_sources.openz import fetch_icons as oz  # noqa: E402

SETS = Path(__file__).resolve().parents[1]

# The control groups as in the OpenRA set: the same picture.
OPENRA = [*(f"group{d}" for d in "1234567890"), *(f"groupnew{d}" for d in "1234567890"),
          *(f"groupjump{d}" for d in "1234567890")]

# Each framed key's icon, drawn solid in the frame.
ICONS = {
    "stop": "fa:hand",
    "scatter": "fa:arrows-up-down-left-right",
    "guard": "fa:shield-halved",
    "hold": "fa:anchor",
    "allchat": "gi:delapouite/megaphone",
    "conyard": "fa:building",
    "sell": "fa:recycle",
    "tabinfantry": "fa:person-military-rifle",
    "tabvehicles": "gi:lorc/battle-tank",
    "tabaircraft": "fa:plane",
    "tabdefense": "gi:delapouite/watchtower",
    "up": "fa:arrow-up",
    "down": "fa:arrow-down",
    "left": "fa:arrow-left",
    "right": "fa:arrow-right",
    "help": "fa:circle-question",
    "slower": "fa:backward",
    "faster": "fa:forward",
    "fight": "gi:lorc/crossed-swords",
    "load": "fa:arrow-right-to-bracket",
    "unload": "fa:arrow-right-from-bracket",
    "unitinfo": "fa:circle-info",
    "nextgroup": "fa:forward-step",
    "prevgroup": "fa:backward-step",
    "lastgroup": "fa:clock-rotate-left",
    "nextgroupjump": "fa:forward-fast",
    "walls": "gi:delapouite/stone-wall",
    "constructibles": "fa:screwdriver-wrench",
    "alliances": "fa:handshake",
    "minimap": "fa:satellite-dish",
    "minimapcorner": "fa:up-down",
    "briefing": "fa:scroll",
    "loadgame": "fa:folder-open",
    "savegame": "fa:floppy-disk",
    "fullscreen": "fa:expand",
    "forceattack": "fa:crosshairs",
    "waypoints": "fa:route",
    "alertmove": "fa:person-rifle",
}

# The Shift and Ctrl keys show a 34 px wide frame (as in the Luanti set).
SIZES = {"waypoints": (34, 40), "alertmove": (34, 40)}
BOOKMARK_CAP = 24                   # cap height of a bookmark's digit, px


def frame(w: int, h: int):
    """The empty frame: two lines 1 px apart round the cell, as the bevel of a
    sidebar button."""
    import numpy as np
    m = np.zeros((h, w), bool)
    m[[0, h - 1], :] = m[:, [0, w - 1]] = True
    m[2, 2:w - 2] = m[h - 3, 2:w - 2] = m[2:h - 2, 2] = m[2:h - 2, w - 3] = True
    return m


def _fit(mask, box: int):
    """`mask` cropped to its ink and scaled to fit a `box` px square."""
    import numpy as np
    from PIL import Image
    ys, xs = np.nonzero(mask)
    mask = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    s = min(box / mask.shape[0], box / mask.shape[1])
    size = (max(1, round(mask.shape[1] * s)), max(1, round(mask.shape[0] * s)))
    return np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).resize(size, Image.LANCZOS)) > 127


def _paste(cell, m, y: int, x: int) -> None:
    cell[y:y + m.shape[0], x:x + m.shape[1]] |= m


def framed(out: Path, icons=None, sizes=None) -> None:
    """Each icon of `icons` (rendered by cnc.render) drawn solid in the frame,
    5 px clear of each side."""
    import numpy as np
    from PIL import Image
    icons = ICONS if icons is None else icons
    sizes = SIZES if sizes is None else sizes
    for stem in icons:
        w, h = sizes.get(stem, (40, 40))
        m = _fit(np.asarray(Image.open(out / f"{stem}.png").convert("RGBA").getchannel("A")) > 127, w - 10)
        cell = frame(w, h)
        _paste(cell, m, (h - m.shape[0]) // 2, (w - m.shape[1]) // 2)
        cnc._save_mask(cell, out / f"{stem}.png")
    print(f"  {len(icons)} icons framed")


def bookmarks(out: Path) -> None:
    """bookmark1..4 (go to): the digit in the frame; bookmarkset1..4 (Ctrl:
    set) the digit to the left and a plus in the top right corner."""
    font = cnc._font(cnc.DIGIT_FONT_URL)
    for d in "1234":
        g = cnc._glyph(d, font, BOOKMARK_CAP)[0]
        cell = frame(40, 40)
        _paste(cell, g, (40 - g.shape[0]) // 2, (40 - g.shape[1]) // 2)
        cnc._save_mask(cell, out / f"bookmark{d}.png")
        cell = frame(40, 40)
        _paste(cell, g, (40 - g.shape[0]) // 2 + 2, (40 - g.shape[1]) // 2 - 4)
        cell[8:11, 26:35] = cell[5:14, 29:32] = True          # the plus, 9 px, 3 px bars
        cnc._save_mask(cell, out / f"bookmarkset{d}.png")
    print("  bookmark1..4, bookmarkset1..4 <- DejaVu Sans Bold digits")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for stem in OPENRA:
        shutil.copy(SETS / "openra" / "icons" / f"{stem}.png", out / f"{stem}.png")
    print(f"  {len(OPENRA)} icons <- ../openra/icons")
    cnc.render(ICONS, out)
    framed(out)
    bookmarks(out)
    oz.program(out, (("KKND", 15), ("2", 19)))
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
