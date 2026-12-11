#!/usr/bin/env python3
"""Fetch + render the OpenKKND3D icons (reproducible).

OpenKKND3D is a 3D remake of KKnD on the OpenZ engine. The group icons are
the OpenRA set's (copied from `../openra/icons/`). Every other icon is a Font
Awesome Free (CC BY 4.0), Material Design Icons (Apache-2.0) or game-icons.net
(CC BY 3.0) silhouette, solid in the square frame of the KKnD 2 set
(`../kknd2/fetch_icons.py` `framed`). The ESC mark is OPEN over KKND3D in Black
Ops One (SIL OFL 1.1). OpenKKND3D's own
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
from polyhost.res.overlay_sources.kknd2 import fetch_icons as k2  # noqa: E402
from polyhost.res.overlay_sources.openz import fetch_icons as oz  # noqa: E402

SETS = Path(__file__).resolve().parents[1]

OPENRA = [*(f"group{d}" for d in "1234567890"), *(f"groupnew{d}" for d in "1234567890")]
# Every icon but the groups is solid in the square frame of the KKnD 2 set
# (`../kknd2/fetch_icons.py` `framed`). Icons that set also has use its spec.
SHARED = ["tabinfantry", "tabvehicles", "tabdefense", "walls", "up", "down", "left", "right",
          "help", "slower", "faster", "fullscreen", "forceattack"]
ICONS = {
    **{stem: k2.ICONS[stem] for stem in SHARED},
    "selectall": "fa:earth-americas",
    "beacon": "fa:location-dot",
    "tabstructures": "mdi:factory",
    "tabupgrade": "gi:delapouite/upgrade",
    "pause": "fa:pause",
    "rotate": "fa:rotate-right",
    "rotateback": "fa:rotate-left",
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for stem in OPENRA:
        shutil.copy(SETS / "openra" / "icons" / f"{stem}.png", out / f"{stem}.png")
    print(f"  {len(OPENRA)} icons <- ../openra/icons")
    cnc.render(ICONS, out)
    k2.framed(out, ICONS, {})
    oz.program(out, (("OPEN", 11), ("KKND3D", 11)))
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
