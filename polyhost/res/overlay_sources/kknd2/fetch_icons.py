#!/usr/bin/env python3
"""Fetch + render the KKnD 2: Krossfire icons (reproducible).

KKnD 2 is a real-time strategy game, so its set is drawn like the OpenRA and
OpenZ sets: a key with the same action reuses that set's icon (copied from
`../openra/icons/` and `../openz/icons/`), and the others are a Font Awesome
Free (CC BY 4.0) or game-icons.net (CC BY 3.0) silhouette, shaded and dithered
the same way. The ESC mark is KKND over a large 2 in Black Ops One (SIL OFL
1.1). No art from the game is used. SOURCES.md credits each icon.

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

# The same action as in the OpenRA set: the same picture.
OPENRA = ["stop", "scatter", "guard", "allchat", "conyard", "sell",
          "tabinfantry", "tabvehicles", "tabaircraft", "tabdefense",
          *(f"group{d}" for d in "1234567890"), *(f"groupnew{d}" for d in "1234567890"),
          *(f"groupjump{d}" for d in "1234567890"),
          *(f"bookmark{d}" for d in "1234"), *(f"bookmarkset{d}" for d in "1234")]
# ... and in the OpenZ set.
OPENZ = ["hold", "up", "down", "left", "right", "help", "slower", "faster"]

ICONS = {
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
    "minimap": "fa:map",
    "minimapcorner": "fa:up-down",
    "briefing": "fa:scroll",
    "loadgame": "fa:folder-open",
    "savegame": "fa:floppy-disk",
    "fullscreen": "fa:expand",
    "forceattack": "fa:crosshairs",
    "waypoints": "fa:route",
    "alertmove": "fa:person-rifle",
}

# The Shift and Ctrl keys show a 34 px wide icon (as in the Luanti set).
SIZES = {"waypoints": (34, 40), "alertmove": (34, 40)}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for src, stems in (("openra", OPENRA), ("openz", OPENZ)):
        for stem in stems:
            shutil.copy(SETS / src / "icons" / f"{stem}.png", out / f"{stem}.png")
        print(f"  {len(stems)} icons <- ../{src}/icons")
    cnc.render(ICONS, out)
    oz.dither_icons(out, ICONS, SIZES)
    oz.program(out, (("KKND", 15), ("2", 19)))
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
