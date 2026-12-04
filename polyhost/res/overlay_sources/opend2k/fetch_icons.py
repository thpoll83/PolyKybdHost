#!/usr/bin/env python3
"""Fetch + render the OpenD2K icons (reproducible).

OpenD2K rebuilds Dune 2000, so its overlay looks like OpenRA's Dune 2000 set:
the keys with the same action reuse that set's icons (copied from
`../openra/icons/`), and the others are drawn the same way: a Font Awesome Free
(CC BY 4.0) or game-icons.net (CC BY 3.0) silhouette, shaded and dithered like
the C&C set. The ESC mark is the OpenRA set's Dune 2000 mark. SOURCES.md
credits each.

    pip install cairosvg numpy pillow
    PYTHONPATH=. python polyhost/res/overlay_sources/opend2k/fetch_icons.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources.cnc_remastered import fetch_icons as cnc  # noqa: E402
from polyhost.res.overlay_sources.cnc_remastered import wz_units  # noqa: E402

OPENRA_ICONS = Path(__file__).resolve().parents[1] / "openra" / "icons"

# The same action as in OpenRA's Dune 2000 set: the same picture.
SHARED = ["stop", "deploy", "attackmove", "scatter", "guard", "repair", "sell", "conyard",
          "selectall", "toselection", "teamchat", "program_d2k",
          *(f"group{d}" for d in "1234567890"), *(f"groupnew{d}" for d in "1234567890")]

# The ESC mark: an owner may retouch it for this set, so a re-run keeps it.
GUARDED = {"program_d2k"}

ICONS = {
    "retreat": "fa:person-running",
    "primary": "fa:star",
    "nextunit": "fa:forward-step",
    "pause": "fa:pause",
    "classicview": "fa:clock-rotate-left",
    "fullscreen": "fa:expand",
    "turnleft": "fa:rotate-left",
    "turnright": "fa:rotate-right",
    "tiltup": "fa:angles-up",
    "tiltdown": "fa:angles-down",
    "resetcamera": "fa:compass",
}


def dither_icons(out: Path) -> None:
    """The new icons drawn like the OpenRA and C&C sets: relief, dither, lit
    outline, 40x40 (openra/fetch_icons.py dither_icons)."""
    import numpy as np
    from PIL import Image
    for stem in ICONS:
        alpha = Image.open(out / f"{stem}.png").convert("RGBA").getchannel("A")
        alpha = alpha.crop(alpha.getbbox())
        scale = 320 / max(alpha.size)
        alpha = alpha.resize((round(alpha.width * scale), round(alpha.height * scale)), Image.LANCZOS)
        mask = np.asarray(alpha) > 127
        m = wz_units.keycap(cnc.relief(mask, seed=len(stem)), mask, size=(40, 40), mirror=False)
        canvas = np.zeros((40, 40), bool)
        canvas[40 - m.shape[0]:, 40 - m.shape[1]:] = m
        cnc._save_mask(canvas, out / f"{stem}.png")
    print(f"  {len(ICONS)} key icons dithered")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for stem in SHARED:
        if stem in GUARDED and (out / f"{stem}.png").exists():
            print(f"  {stem}.png  <- committed asset (left as-is)")
            continue
        shutil.copy(OPENRA_ICONS / f"{stem}.png", out / f"{stem}.png")
    print(f"  {len(SHARED)} icons <- ../openra/icons")
    cnc.render(ICONS, out)
    dither_icons(out)
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
