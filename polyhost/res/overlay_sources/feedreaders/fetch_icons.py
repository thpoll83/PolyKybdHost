#!/usr/bin/env python3
"""Fetch and render the icons of the RSS reader overlay sets.

One icon folder serves two specs, because the two readers share most of their
actions (next and previous article, open the original, mark as read, read
later, refresh, next and previous feed):

* `feedly.yaml`     Feedly's web app (feedly.com/i/...)
* `inoreader.yaml`  Inoreader's web app (www.inoreader.com)

An action both apps have uses ONE file here, so both sets draw the same cell and
the overlay icon library stores it once. Where an action is also in the social
sets (next / previous item, translate, help, the "go to" prefix), the icon has
the same source as there, so those cells are the same bytes too.

Four kinds of icon are in `icons/`:

* Fetched: Microsoft Fluent UI System Icons (MIT) by folder name, or Google
  Material Symbols (Apache-2.0) for an `ms:` name, both from pinned commits
  (`../icon_fetch.py`). A re-run rewrites them with the same bytes.
* Variants of a fetched icon (`../action_variants.py`): an arrow, a short word
  or a second icon added, for keys whose action is close to another key's.
* `goprefix.png`: copied from `../social/icons/` (`icon_fetch.borrow`), so the
  G key draws the same mark as in the X and Mastodon sets.
* The ESC program marks `feedly.png` and `inoreader.png`: each brand's
  monochrome logo from Simple Icons (artwork CC0-1.0, `../brand_marks.py`).
  A committed file is left as-is.

Run from the repo root with the project venv:

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/feedreaders/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import action_variants, brand_marks, icon_fetch  # noqa: E402

FLUENT = {
    # --- the article list (both apps) ---
    "nextpost": "Arrow Down",                 # J: open the next article
    "prevpost": "Arrow Up",                   # K: open the previous article
    "selnext": "ms:keyboard_arrow_down",      # N: select the next, not opened
    "selprev": "ms:keyboard_arrow_up",        # P: select the previous, not opened
    "inline": "ms:unfold_more",               # O: open or close the article in place
    "original": "Open",                       # V: the original page in a new tab
    "markread": "Checkmark Circle",           # M: mark as read / unread
    "markallread": "ms:done_all",             # Shift+A: mark all as read
    "readlater": "Bookmark",                  # Feedly S, Inoreader F
    "refresh": "Arrow Clockwise",             # R
    "jumpto": "ms:jump_to_element",           # Feedly Ctrl+K, Inoreader .
    "sidebar": "Panel Left",                  # Feedly [, Inoreader D
    "help": "Question Circle",                # ? (and Inoreader H)
    # --- the sidebar (both apps) ---
    "nextfeed": "Arrow Circle Down",          # Shift+J: open the next feed / folder
    "prevfeed": "Arrow Circle Up",            # Shift+K: open the previous feed / folder
    # --- Feedly only ---
    "askai": "Sparkle",                       # /
    "board": "ms:dashboard_customize",        # T: save to a board
    "buffer": "ms:layers",                    # B: save to Buffer (a queue of posts)
    "clip": "ms:note_add",                    # C: clip to Evernote
    "readhide": "ms:visibility_off",          # X: mark as read and hide
    # --- Inoreader only ---
    "selnextfeed": "ms:expand_circle_down",   # Shift+N: highlight the next item
    "selprevfeed": "ms:expand_circle_up",     # Shift+P: highlight the previous item
    "openfeed": "ms:rss_feed",                # Shift+O: open the highlighted item
    "folder": "Folder Open",                  # Shift+X: expand / collapse a folder
    "bgtab": "ms:tab_move",                   # B: open in a background tab
    "fullcontent": "ms:article",              # W: load the full article
    "translate": "Translate",                 # Q
    "tags": "Tag",                            # T: add tags
    "search": "Search",                       # /
    "addfeed": "ms:add_circle",               # A: add a feed
    "prefs": "Settings",                      # Alt+P
    "textlarger": "ms:text_increase",         # = and +
    "textsmaller": "ms:text_decrease",        # -
    "textreset": "ms:format_size",            # 0
    "viewlist": "ms:view_list",               # 1
    "viewexpanded": "ms:view_agenda",         # 2
    "viewcolumn": "ms:view_column",           # 3
    "viewcard": "ms:view_module",             # 4
    "viewmagazine": "ms:newspaper",           # 5
    # bases of the variants below (not bound themselves)
    "_filter": "ms:filter_list",
}

# Keys whose action is close to another key's get a variant of that key's icon,
# so the family reads as one and no two actions share a picture.
VARIANTS = {
    "markbelow": ("arrow", "markallread.png", "down"),   # Inoreader Shift+M
    "markabove": ("arrow", "markallread.png", "up"),     # Inoreader Ctrl+M
    "showunread": ("tag", "_filter.png", "NEW"),         # Inoreader Shift+1
    "showall": ("tag", "_filter.png", "ALL"),            # Inoreader Shift+2
    "showsaved": ("combine", "_filter.png", "readlater.png"),  # Inoreader Shift+3
}


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    n = icon_fetch.fluent(FLUENT, out)
    # Every variant is drawn from the fetched icons above only, so it is
    # redrawn on each run (no guard).
    action_variants.make(out, {f"{k}.png": v for k, v in VARIANTS.items()}, guard=False)
    icon_fetch.borrow({"goprefix.png": "social"}, out)
    for slug in ("feedly", "inoreader"):
        brand_marks.ensure(out / f"{slug}.png", slug)
    print(f"Wrote {n + len(VARIANTS)} icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
