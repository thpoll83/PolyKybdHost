#!/usr/bin/env python3
"""Fetch + render the Snipping Tool shortcut icons (reproducible source step).

Style route: **Microsoft Fluent UI System Icons (MIT)** via `icon_fetch`. The
ESC **program mark** is NOT baked here: the host draws it at runtime
(`polyhost/services/app_icons.py`).

⚠️ `Win+Shift+S` opens the app and is not drawn; this is the set that works
INSIDE the app window. See SOURCES.md.

    pip install cairosvg Pillow
    python polyhost/res/overlay_sources/snippingtool/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import icon_fetch  # noqa: E402

FLUENT = {
    "newsnip":   "Cut",                 # scissors -- the app's own metaphor
    "save":      "Save",
    "copy":      "Copy",
    "print":     "Print",
    "undo":      "Arrow Undo",
    "redo":      "Arrow Redo",
    "selectall": "Select All On",
    "mode":      "Crop Interim",        # the mode picker: rect / freeform / window / full
    "samemode":  "Arrow Sync Circle",   # new snip, same mode as last
    # --- added 2026-09-14 from a field report, see SOURCES.md ---------------
    "delay":     "Timer",               # Alt+D: delay the capture
    "pen":       "Pen",                 # Alt+B: ballpoint pen (after a capture)
    "highlight": "Highlight",           # Alt+H: highlighter (after a capture)
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    n = icon_fetch.fluent(FLUENT, out)
    print(f"Wrote {n} icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
