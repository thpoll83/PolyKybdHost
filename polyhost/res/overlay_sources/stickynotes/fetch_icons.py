#!/usr/bin/env python3
"""Fetch the Sticky Notes shortcut icons (reproducible source step).

All glyphs are Microsoft Fluent UI System Icons (MIT) — the house style across
every PolyKybd app overlay, and license-clean against the GPL-3.0-or-later host.

⚠️ Where an action also exists on the `notepad` / `notepadpp` overlays, the SAME
Fluent glyph is used on purpose, so the three text editors read alike: bold,
italic, underline, strikethrough, undo, redo, copy, cut, paste, select-all and
find are all shared.

⚠️ NO program mark is baked here. Sticky Notes runs inside `ONENOTE.EXE`, so the
mark cannot come from the app name either -- it is named by the mapping entry's
`icon:` key (see `ICON_APP` in handler/common.py), which is what stops a Sticky
Notes window drawing the OneNote logo.

    pip install cairosvg
    python polyhost/res/overlay_sources/stickynotes/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import icon_fetch  # noqa: E402
import action_variants  # noqa: E402

# filename -> Fluent folder name. Every one probed against
# raw.githubusercontent.com before being listed: there is no "Note Multiple",
# no "Sticky Note", no "Arrow Export Ltr".
FLUENT = {
    # --- the note itself -------------------------------------------------
    "newnote":    "Note Add",
    "closenote":  "Document Dismiss",
    "delnote":    "Delete",
    "noteslist":  "Apps List",
    # Cycling FORWARD uses "Arrow Repeat All"; BACKWARD is the same glyph
    # mirrored (VARIANTS below), so the two directions look different.
    "cyclefwd":   "Arrow Repeat All",
    # --- editing (shared with the notepad/notepadpp overlays) -------------
    "selectall":  "Select All On",
    "copy":       "Copy",
    "cut":        "Cut",
    "paste":      "Clipboard Paste",
    "undo":       "Arrow Undo",
    "redo":       "Arrow Redo",
    "find":       "Search",
    # --- caret motion ----------------------------------------------------
    # ⚠️ Double CHEVRONS, not Fluent arrows (filled or not): scaled to 40x36 the
    # arrow's 2 px shaft reads as a hairline. All four move further than one
    # character.
    "wordleft":   "Chevron Double Left",
    "wordright":  "Chevron Double Right",
    "notetop":    "Chevron Double Up",
    "notebottom": "Chevron Double Down",
    "delwordback": "Backspace",
    # --- formatting (shared) ---------------------------------------------
    "bold":       "Text Bold",
    "italic":     "Text Italic",
    "underline":  "Text Underline",
    "strike":     "Text Strikethrough",
    "bullets":    "Text Bullet List",
}


def _forward_delete(out: Path) -> None:
    """⌦ — the Backspace glyph mirrored, for "delete the NEXT word".

    ⚠️ Not a trash can: that is `Ctrl+D` (delete the note).

    Fluent ships only ⌫, so ⌦ is it flipped. Deterministic.
    """
    src = out / "delwordback.png"
    img = Image.open(src).convert("RGBA").transpose(Image.FLIP_LEFT_RIGHT)
    img.save(out / "delword.png")
    print("  delword.png  <- delwordback.png mirrored (forward delete)")


# Different actions that start from one icon: each gets its own picture
# (one icon per action, maintainer 2026-11-15). See action_variants.py.
VARIANTS = {
    "cycleback.png": ("mirror", "cyclefwd.png"),
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    count = icon_fetch.fluent(FLUENT, out)
    _forward_delete(out)
    print(f"Wrote {count + 1} icons to {out}")
    action_variants.make(out, VARIANTS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
