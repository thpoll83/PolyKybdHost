#!/usr/bin/env python3
"""Fetch the Windows Sound Recorder shortcut icons (reproducible source step).

All glyphs are Microsoft Fluent UI System Icons (MIT) — the house style across
every PolyKybd app overlay, and license-clean against the GPL-3.0-or-later host.

⚠️ NO program mark is baked here; the mapping entry names one with `icon:`
(mdi:microphone), because Sound Recorder is a Win11 packaged app and its process
is the host, not the app. See `ICON_APP` in handler/common.py.

    pip install cairosvg
    python polyhost/res/overlay_sources/soundrecorder/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import icon_fetch  # noqa: E402

# filename -> Fluent folder name. Every one probed against
# raw.githubusercontent.com before being listed ("Skip Back 30" does not exist).
FLUENT = {
    "newrec":    "Record",
    "marker":    "Bookmark",
    "delrec":    "Delete",
    "playpause": "Play",
    "goback":    "Arrow Hook Up Left",
    "rename":    "Rename",
    # ⚠️ Three seek distances, three DISTINCT PAIRS ordered by size:
    #   Left/Right        = one step -> ONE triangle
    #   Shift+Left/Right  = further  -> TWO triangles
    #   Home/End          = the ends -> a triangle against a bar
    #
    # ⚠️ NOT "Skip Back 10": the documented jump is not ten seconds.
    # ⚠️ "Triangle", NOT "Arrow Left": scaled to 40x36, a Fluent arrow's 2 px
    # shaft stays thin and reads as a hairline.
    "seekback":  "Triangle Left",
    "seekfwd":   "Triangle Right",
    "tostart":   "Previous",
    "toend":     "Next",
}


# How much of its own width the second triangle is pulled back over the first.
# ⚠️ SMALL on purpose: the triangles are outlines, and at 0.55 they tangle. At
# 0.15 they just touch (rendered at 40x36).
_PAIR_OVERLAP = 0.15


def _double(out: Path, single: str, name: str) -> None:
    """`name`.png = TWO copies of `single`.png, overlapped.

    ⚠️ Composited, not fetched: Fluent's "Rewind" corners flare past its bar
    and show as stray pixels at 40x36. Not filled: the family is outline art.

    Deterministic -- a re-run reproduces it byte for byte.
    """
    tri = Image.open(out / f"{single}.png").convert("RGBA")
    w, h = tri.size
    step = int(round(w * (1.0 - _PAIR_OVERLAP)))
    canvas = Image.new("RGBA", (w + step, h), (0, 0, 0, 0))
    # Back copy first, then the front one over it, so the front triangle's
    # outline stays unbroken where the two cross.
    if single.endswith("back"):          # pointing LEFT: front copy is the left one
        canvas.alpha_composite(tri, (step, 0))
        canvas.alpha_composite(tri, (0, 0))
    else:                                # pointing RIGHT: front copy is the right one
        canvas.alpha_composite(tri, (0, 0))
        canvas.alpha_composite(tri, (step, 0))
    canvas.save(out / f"{name}.png")
    print(f"  {name}.png  <- {single}.png x2 (overlap {_PAIR_OVERLAP:.0%})")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    count = icon_fetch.fluent(FLUENT, out)
    _double(out, "seekback", "jumpback")
    _double(out, "seekfwd", "jumpfwd")
    print(f"Wrote {count + 2} icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
