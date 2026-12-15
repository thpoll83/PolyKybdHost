#!/usr/bin/env python3
"""Fetch + render the Wikipedia (MediaWiki access key) icons, the reproducible
source step.

Key glyphs are Microsoft Fluent UI System Icons (MIT) through `icon_fetch`, which
pins the Fluent commit. The ESC mark is a plain serif "W" in a 2 px frame drawn by
`rect_mark` (DejaVu Serif Bold), not Wikipedia's logo: the puzzle globe and the
Wikipedia "W" are Wikimedia Foundation trademarks (see SOURCES.md). The mark is
guarded by `rect_mark.ensure`: delete `icons/wikipedia.png` to redraw it.

    pip install cairosvg Pillow
    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/wikipedia/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import icon_fetch, rect_mark  # noqa: E402

ICONS = {
    # navigation (every page)
    "search": "Search",                    # F  accesskey-search
    "mainpage": "Home",                    # Z  accesskey-n-mainpage
    "random": "Arrow Shuffle",             # X  accesskey-n-randompage
    "recentchanges": "Pulse",              # R  accesskey-n-recentchanges
    "specialpages": "Apps",                # Q  accesskey-n-specialpages
    # page tabs
    "article": "Document Text",            # C  accesskey-ca-nstab-*
    "talk": "Chat Multiple",               # T  accesskey-ca-talk
    "editsource": "Code",                  # E  accesskey-ca-edit / ca-editsource
    "edit": "Edit",                        # V  accesskey-ca-ve-edit, accesskey-diff
    "history": "History",                  # H  accesskey-ca-history
    "watch": "Star",                       # W  accesskey-ca-watch / ca-unwatch
    "move": "Rename",                      # M  accesskey-ca-move
    # tools menu
    "whatlinkshere": "Link",               # J  accesskey-t-whatlinkshere
    "relatedchanges": "Pulse Square",      # K  accesskey-t-recentchangeslinked
    "upload": "Arrow Upload",              # U  accesskey-t-upload
    "wikidata": "Database",                # G  accesskey-t-wikibase
    # personal tools
    "userpage": "Person",                  # .  accesskey-pt-userpage
    "mytalk": "Person Chat",               # N  accesskey-pt-mytalk
    "contribs": "Person Edit",             # Y  accesskey-pt-mycontris
    "watchlist": "Star Line Horizontal 3", # L  accesskey-pt-watchlist
    "login": "Person Key",                 # O  accesskey-pt-login
    # the edit form
    "save": "Save",                        # S  accesskey-save / publish
    "preview": "Eye",                      # P  accesskey-preview (t-print on articles)
    "minoredit": "Checkbox Checked",       # I  accesskey-minoredit
    "summary": "Comment Edit",             # B  accesskey-summary
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    n = icon_fetch.fluent(ICONS, out)
    rect_mark.ensure(out / "wikipedia.png", "W", serif=True)
    print(f"Wrote {n} icons (+ program mark) to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
