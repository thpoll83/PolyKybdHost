#!/usr/bin/env python3
"""Fetch + render the KKnD (Krush Kill 'n Destroy) and KKnD Xtreme icons
(reproducible).

The game has few keys: the control groups and Alt for a forced attack. The
group icons are the OpenRA set's (copied from `../openra/icons/`); the Alt icon
is a Font Awesome Free (CC BY 4.0) icon, solid in a square frame like the KKnD 2
set's (`../kknd2/fetch_icons.py` `framed`). The ESC mark is KKND in Black Ops One (SIL OFL 1.1). No art from the
game is used. SOURCES.md credits each icon.

    PYTHONPATH=. python polyhost/res/overlay_sources/kknd/fetch_icons.py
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
ICONS = {"forceattack": "fa:crosshairs"}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for stem in OPENRA:
        shutil.copy(SETS / "openra" / "icons" / f"{stem}.png", out / f"{stem}.png")
    print(f"  {len(OPENRA)} icons <- ../openra/icons")
    cnc.render(ICONS, out)
    k2.framed(out, ICONS, {})
    oz.program(out, (("KKND", 17),))
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
