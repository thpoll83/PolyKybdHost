#!/usr/bin/env python3
"""Fetch + render the OpenZ icons (reproducible).

OpenZ is a real-time strategy game, so its set is drawn like the OpenRA and
C&C sets: the keys with the same action reuse the OpenRA set's icons (copied
from `../openra/icons/`), and the others are a Font Awesome Free (CC BY 4.0)
or game-icons.net (CC BY 3.0) silhouette, shaded and dithered the same way.
The ESC mark is OPEN over Z in Black Ops One (SIL OFL 1.1). OpenZ's own art is
CC BY-NC-SA 4.0 (non-commercial), so none of it is used. SOURCES.md credits
each icon.

    pip install cairosvg numpy pillow
    PYTHONPATH=. python polyhost/res/overlay_sources/openz/fetch_icons.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources.aoe2 import program_mark  # noqa: E402
from polyhost.res.overlay_sources.cnc_remastered import fetch_icons as cnc  # noqa: E402
from polyhost.res.overlay_sources.cnc_remastered import wz_units  # noqa: E402
from polyhost.res.overlay_sources.openra import fetch_icons as ora  # noqa: E402

OPENRA_ICONS = Path(__file__).resolve().parents[1] / "openra" / "icons"

# The same action as in the OpenRA set: the same picture.
SHARED = ["stop", "selectall", "lastevent", "tabinfantry", "tabvehicles", "tabdefense",
          *(f"group{d}" for d in "1234567890"), *(f"groupnew{d}" for d in "1234567890")]

ICONS = {
    "nextrobot": "fa:robot",
    "nextvehicle": "gi:lorc/tank",
    "nextgun": "gi:lorc/cannon",
    "nearest": "fa:location-arrow",
    "up": "fa:arrow-up",
    "down": "fa:arrow-down",
    "left": "fa:arrow-left",
    "right": "fa:arrow-right",
    "factories": "fa:industry",
    "placegun": "fa:map-pin",
    "exitcrew": "fa:person-walking-arrow-right",
    "hidehud": "fa:eye-slash",
    "minimalui": "fa:square-caret-down",
    "patrol": "fa:route",
    "hold": "fa:anchor",
    "help": "fa:circle-question",
    "arrange": "fa:object-group",
    "slower": "fa:backward",
    "faster": "fa:forward",
}


def dither_icons(out: Path, icons=None, sizes=None) -> None:
    """The new icons drawn like the OpenRA and C&C sets: relief, dither, lit
    outline, 40x40 (openra/fetch_icons.py dither_icons). `icons` defaults to
    this set's ICONS; the KKnD sets pass their own, and `sizes` ({stem: (w, h)})
    for an icon on a narrower key."""
    import numpy as np
    from PIL import Image
    icons = ICONS if icons is None else icons
    for stem in icons:
        alpha = Image.open(out / f"{stem}.png").convert("RGBA").getchannel("A")
        alpha = alpha.crop(alpha.getbbox())
        scale = 320 / max(alpha.size)
        alpha = alpha.resize((round(alpha.width * scale), round(alpha.height * scale)), Image.LANCZOS)
        mask = np.asarray(alpha) > 127
        w, h = (sizes or {}).get(stem, (40, 40))
        m = wz_units.keycap(cnc.relief(mask, seed=len(stem)), mask, size=(w, h), mirror=False)
        canvas = np.zeros((h, w), bool)
        canvas[h - m.shape[0]:, w - m.shape[1]:] = m
        cnc._save_mask(canvas, out / f"{stem}.png")
    print(f"  {len(icons)} key icons dithered")


def program(out: Path, lines=(("OPEN", 11), ("Z", 22))) -> None:
    """program.png: OPEN over a large Z, centred over the whole 72x40 cell.
    `lines` is (text, cap height) per line; the KKnD sets pass their own."""
    import numpy as np
    w, h = program_mark.W, program_mark.H
    names = " / ".join(text for text, _ in lines)
    lines = [ora._text(text, cap) for text, cap in lines]
    canvas = np.zeros((h, w), bool)
    y = (h - sum(m.shape[0] for m in lines) - 3 * (len(lines) - 1)) // 2
    for m in lines:
        x = (w - m.shape[1]) // 2
        canvas[y:y + m.shape[0], x:x + m.shape[1]] = m
        y += m.shape[0] + 3
    cnc._save_mask(canvas, out / "program.png")
    print(f"  program.png  <- {names} (Black Ops One)")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    for stem in SHARED:
        shutil.copy(OPENRA_ICONS / f"{stem}.png", out / f"{stem}.png")
    print(f"  {len(SHARED)} icons <- ../openra/icons")
    cnc.render(ICONS, out)
    dither_icons(out)
    program(out)
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
