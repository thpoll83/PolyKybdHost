#!/usr/bin/env python3
"""Fetch the Zotero 7 shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Where a Zotero key does the same thing
as a key of another set (find next / previous and headings as in JupyterLab, PDF annotation tools as in Okular), that drawing is copied
(`icon_fetch.borrow`), so both apps show one picture for one action. Numbered
keys (coloured tag 1 to 9, sort by column 1 to 10) and the other related keys
get a tag or an arrow from `action_variants`.

The ESC mark is Zotero's "Z" from Simple Icons (`brand_marks`, artwork CC0-1.0,
nominative use of the trademark). See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/zotero/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import (  # noqa: E402
    action_variants, brand_marks, icon_fetch)

# Same action as in another set: the same drawing.
BORROW = {
    # JupyterLab: find next / previous, headings, expand / collapse all.
    "findnext.png": "jupyter",
    "findprev.png": "jupyter",
    **{f"heading{n}.png": "jupyter" for n in range(1, 7)},
    "expandall.png": "jupyter",
    "collapseall.png": "jupyter",
    # Okular: the PDF annotation tools and go to page.
    "highlighter.png": "okular",
    "underline.png": "okular",
    "popupnote.png": "okular",
    "typewriter.png": "okular",
    "areaselect.png": "okular",
    "gotopage.png": "okular",
}

FLUENT = {
    "_tag":         "ms:sell",
    "tagclear":     "ms:label_off",
    "rename":       "Rename",
    "trash":        "Delete",
    "_sort":        "ms:sort",
    "_copy":        "ms:content_copy",
    "_paste":       "ms:content_paste",
    "_quote":       "ms:format_quote",
    "blockquote":   "ms:format_quote",
    "advsearch":    "ms:manage_search",
    "import":       "ms:file_open",
    "importclip":   "ms:content_paste_go",
    "quicksearch":  "ms:search",
    "librarypane":  "ms:left_panel_open",
    "newitem":      "ms:library_add",
    "newnote":      "ms:post_add",
    "markallread":  "ms:done_all",
    "toggleread":   "ms:mark_email_read",
    "savetozotero": "ms:download",
    "sync":         "ms:sync",
    "textdir":      "ms:format_textdirection_r_to_l",
    "code":         "ms:code",
    "codeblock":    "ms:code_blocks",
    "bulletlist":   "ms:format_list_bulleted",
    "numberlist":   "ms:format_list_numbered",
    "hrule":        "ms:horizontal_rule",
    "toolbar":      "ms:toolbar",
    "link":         "Link",
    "_tabbase":     "Tab Desktop",
    "_dismiss":     "Dismiss",
    "reopentab":    "Tab Desktop Arrow Clockwise",
    "back":         "Arrow Left",
    "forward":      "Arrow Right",
    "zoomreset":    "Ratio One To One",
}

VARIANTS = {
    **{f"tag{n}.png": ("tag", "_tag.png", str(n)) for n in range(1, 10)},
    **{f"sortcol{n}.png": ("tag", "_sort.png", str(n)) for n in range(1, 11)},
    **{f"tab{n}.png": ("tag", "_tabbase.png", str(n)) for n in range(1, 9)},
    "lasttab.png":    ("tag", "_tabbase.png", "LAST"),
    "nexttab.png":    ("arrow", "_tabbase.png", "right"),
    "prevtab.png":    ("arrow", "_tabbase.png", "left"),
    "closetab.png":   ("combine", "_tabbase.png", "_dismiss.png"),
    "trashnow.png":   ("tag", "trash.png", "!"),
    "copycite.png":   ("tag", "_copy.png", "CITE"),
    "copybib.png":    ("tag", "_copy.png", "BIB"),
    "pasteplain.png": ("tag", "_paste.png", "TXT"),
    "insertcite.png": ("tag", "_quote.png", "+"),
    # Ctrl+U (underline text in a note) draws the plain underline glyph.
    "annunderline.png": ("tag", "underline.png", "SEL"),
    "resizeleft.png":  ("arrow", "highlighter.png", "left"),
    "resizeright.png": ("arrow", "highlighter.png", "right"),
    "resizeup.png":    ("arrow", "highlighter.png", "up"),
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.borrow(BORROW, out)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    brand_marks.ensure(out / "zotero.png", "zotero")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
