#!/usr/bin/env python3
"""Fetch + render the Lucidchart editor shortcut icons (reproducible).

Glyphs are Microsoft Fluent UI System Icons (MIT), with Material Symbols
(Apache-2.0) where Fluent has none (`ms:` entries). Text, frame, duplicate,
group, ungroup and the stacking-order glyphs are byte copies of the Figma and
Penpot sets (`icon_fetch.borrow`), so the design tools show one picture for one
action. F3 / Shift+F3 are the find glyph with a direction triangle
(`action_variants.arrowed`). The ESC mark is the Lucid logo from Simple Icons
(CC0 artwork; nominative use, see `../brand_marks.py`).

    pip install cairosvg
    PYTHONPATH=. python polyhost/res/overlay_sources/lucidchart/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, brand_marks, icon_fetch  # noqa: E402

BORROW = {
    **{f: "figma" for f in ("text.png", "frame.png", "duplicate.png", "group.png",
                            "ungroup.png", "tofront.png", "toback.png")},
    **{f: "penpot" for f in ("forward.png", "backward.png", "findreplace.png",
                             "nudgeup.png", "nudgedown.png", "nudgeleft.png",
                             "nudgeright.png", "alignleft.png", "alignright.png",
                             "aligntop.png", "alignbottom.png", "fontinc.png",
                             "fontdec.png", "zoom100.png", "shortcuts.png",
                             "selnext.png", "selprev.png")},
}

FLUENT = {
    "select": "ms:arrow_selector_tool",
    "laser": "ms:stylus_laser_pointer",
    "shapes": "Shapes",
    "cursorchat": "Chat",
    "nextpage": "Document Arrow Down",
    "prevpage": "Document Arrow Up",
    "edittext": "ms:edit_note",
    "share": "Share",
    "ai": "Sparkle",
    "link": "Link",
    "canvasmenu": "ms:menu_open",
    "savecopy": "Save Copy",
    "download": "Arrow Download",
    "embed": "Code",
    "panels": "ms:view_sidebar",
    "addcomment": "Comment Add",
    "copystyle": "Paint Brush Arrow Up",
    "pastestyle": "Paint Brush Arrow Down",
    "freehand": "ms:lasso_select",
    "canvasnav": "ms:accessibility_new",
    "movepanel": "ms:open_with",
    "_find": "Search",
}

VARIANTS = {
    "findnext.png": ("arrow", "_find.png", "down"),
    "findprev.png": ("arrow", "_find.png", "up"),
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.borrow(BORROW, out)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    brand_marks.ensure(out / "lucid.png", "lucid")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
