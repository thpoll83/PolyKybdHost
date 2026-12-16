#!/usr/bin/env python3
"""Fetch + render the Sublime Merge shortcut icons (reproducible source step).

Glyphs are Microsoft Fluent UI System Icons (MIT), with Material Symbols
(Apache-2.0) where Fluent has none (`ms:` entries). Git actions that GitHub
Desktop or GitKraken already draw (commit, push, pull, stash, new branch, tabs,
...) are copied byte for byte from those sets, and the command palette from
the Sublime Text set, so the same action has the same picture in every app.

The ESC mark is a DRAWN SUBSTITUTE, not Sublime HQ's logo: the Sublime Merge
logo is proprietary and Simple Icons has no `sublimemerge` slug (checked
2026-12-16). See SOURCES.md.

    pip install cairosvg
    PYTHONPATH=. python polyhost/res/overlay_sources/sublime_merge/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

from polyhost.res.overlay_sources import icon_fetch  # noqa: E402
import action_variants  # noqa: E402

FLUENT = {
    # sidebar tabs and panes (Ctrl+1..4)
    "locations": "ms:account_tree",
    "commits": "Timeline",
    "files": "Document Multiple",
    # navigation in the commit graph
    "gotohead": "ms:my_location",
    "focushead": "ms:center_focus_strong",
    "_merge": "ms:call_merge",
    "msghistory": "Chat History",
    "imagediff": "Image Split",
    "prevfiletab": "Document Arrow Left",
    "nextfiletab": "Document Arrow Right",
    # back / forward / refresh (the house picks of the other sets)
    "back": "Arrow Left",
    "forward": "Arrow Right",
    "refresh": "Arrow Clockwise",
    # merge tool
    "useleft": "Arrow Circle Left",
    "useright": "Arrow Circle Right",
    # windows and view
    "newwindow": "Window New",
    "closewindow": "ms:tab_close",
    "wrap": "Text Wrap",
    "fullcontext": "Arrow Autofit Height",
    # staging
    "stagetoggle": "ms:swap_vert",
    "popstash": "ms:unarchive",
    "discardfile": "Document Dismiss",
}

# Same action as in another set: copy that set's drawing byte for byte.
BORROW = {
    "commit.png": "githubdesktop",
    "push.png": "githubdesktop",
    "pull.png": "githubdesktop",
    "stashall.png": "githubdesktop",
    "changes.png": "githubdesktop",
    "branches.png": "githubdesktop",
    "newbranch.png": "githubdesktop",
    "newrepo.png": "githubdesktop",
    "repolist.png": "githubdesktop",
    "fullscreen.png": "githubdesktop",
    "newtab.png": "gitkraken",
    "closetab.png": "gitkraken",
    "nexttab.png": "gitkraken",
    "prevtab.png": "gitkraken",
    "reopentab.png": "gitkraken",
    "openrepo.png": "gitkraken",
    "searchcommits.png": "gitkraken",
    "filter.png": "gitkraken",
    "detailpanel.png": "gitkraken",
    "terminalpanel.png": "gitkraken",
    "stageall.png": "gitkraken",
    "unstageall.png": "gitkraken",
    "commandpalette.png": "sublime",
}

# Different actions that start from one icon: each gets its own picture
# (one picture per action, maintainer 2026-11-15). See ../action_variants.py.
VARIANTS = {
    "gotobranch.png": ("tag", "branches.png", "GO"),
    "filterfiles.png": ("combine", "filter.png", "files.png"),
    "gotoparent.png": ("arrow", "commit.png", "down"),
    "gotochild.png": ("arrow", "commit.png", "up"),
    "gotoparent2.png": ("arrow", "_merge.png", "down"),
    "pushopt.png": ("tag", "push.png", "OPT"),
    "pullopt.png": ("tag", "pull.png", "OPT"),
}

# The ESC mark, drawn at the size the keycap shows it (the spec places it 1:1
# with `program_icon_region` = this size).
MARK_W, MARK_H = 34, 32
SS = 8


def draw_mark(path: Path) -> None:
    """A filled rounded tile with a merge graph cut out of it: two branch
    nodes at the top joining into one node at the bottom. Drawn from code, so
    not guarded; a re-run redraws the same pixels."""
    w, h = MARK_W * SS, MARK_H * SS
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=7 * SS, fill=255)
    stroke = int(2.5 * SS)
    r = int(3.6 * SS)
    left = (10 * SS, 8 * SS)
    right = (24 * SS, 8 * SS)
    mid = (17 * SS, 16 * SS)
    bottom = (17 * SS, 24 * SS)
    d.line((left, mid), fill=0, width=stroke)
    d.line((right, mid), fill=0, width=stroke)
    d.line((mid, bottom), fill=0, width=stroke)
    for cx, cy in (left, right, bottom):
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0)
    small = m.resize((MARK_W, MARK_H), Image.BOX).point(lambda v: 255 if v >= 128 else 0)
    white = Image.new("L", small.size, 255)
    Image.merge("RGBA", (white, white, white, small)).save(path)
    print(f"  {path.name}  <- drawn merge-graph tile ({MARK_W}x{MARK_H})")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    icon_fetch.borrow(BORROW, out)
    action_variants.make(out, VARIANTS, guard=False)
    draw_mark(out / "sublime_merge.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
