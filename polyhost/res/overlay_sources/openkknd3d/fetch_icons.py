#!/usr/bin/env python3
"""Fetch + render the OpenKKND3D icons (reproducible).

OpenKKND3D is a 3D remake of KKnD on the OpenZ engine, so its set reuses the
OpenRA, OpenZ and KKnD 2 sets' icons for the same actions (run the KKnD 2
script first). The others are a Font Awesome Free (CC BY 4.0) or
game-icons.net (CC BY 3.0) silhouette, shaded and dithered the same way. The
ESC mark is OPEN over KKND3D in Black Ops One (SIL OFL 1.1). OpenKKND3D's own
art is CC BY-NC-SA 4.0 (non-commercial), so none of it is used. SOURCES.md
credits each icon.

    pip install cairosvg numpy pillow
    PYTHONPATH=. python polyhost/res/overlay_sources/openkknd3d/fetch_icons.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources.cnc_remastered import fetch_icons as cnc  # noqa: E402
from polyhost.res.overlay_sources.openz import fetch_icons as oz  # noqa: E402

SETS = Path(__file__).resolve().parents[1]

OPENRA = ["selectall", "beacon", "tabinfantry", "tabvehicles", "tabstructures", "tabdefense",
          "tabupgrade", *(f"group{d}" for d in "1234567890"),
          *(f"groupnew{d}" for d in "1234567890")]
OPENZ = ["up", "down", "left", "right", "help", "slower", "faster"]
KKND2 = ["walls", "fullscreen"]

ICONS = {
    "pause": "fa:pause",
    "rotate": "fa:rotate-right",
    "rotateback": "fa:rotate-left",
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for src, stems in (("openra", OPENRA), ("openz", OPENZ), ("kknd2", KKND2)):
        for stem in stems:
            shutil.copy(SETS / src / "icons" / f"{stem}.png", out / f"{stem}.png")
        print(f"  {len(stems)} icons <- ../{src}/icons")
    cnc.render(ICONS, out)
    oz.dither_icons(out, ICONS)
    oz.program(out, (("OPEN", 11), ("KKND3D", 11)))
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
