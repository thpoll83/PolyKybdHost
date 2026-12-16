#!/usr/bin/env python3
"""Fetch the calibre shortcut icons (main library window).

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Related keys (next and previous
match, the three restarts, the merge variants, the Virtual library keys) get
a variant of one base icon from `action_variants`, so each key has its own
picture and the family still reads as one.

The ESC mark is calibre's own logo (icons/calibre.png at the pinned tag,
GPL-3), reduced to a 36x36 1-bit mark: the four books lit, each book cut
apart from its neighbour by one unlit pixel. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/calibre/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

FLUENT = {
    # no modifier
    "addbooks":     "Book Add",
    "convert":      "Arrow Swap",
    "senddevice":   "ms:send_to_mobile",
    "remove":       "Delete",
    "editmeta":     "ms:edit_note",
    "fetchnews":    "News",
    "getbooks":     "Cart",
    "bookdetails":  "Book Information",
    "edittoc":      "ms:toc",
    "_merge":       "ms:merge",
    "_find":        "Search",
    "openfolder":   "Folder Open",
    "polish":       "ms:auto_fix_high",
    "quickview":    "ms:preview",
    "savedisk":     "Save",
    "editbook":     "Document Edit",
    "unpack":       "ms:unarchive",
    "view":         "Book Open",
    "autoscroll":   "ms:keyboard_double_arrow_down",
    "annotations":  "Highlight",
    "editfield":    "Rename",
    "_sort":        "Text Sort Ascending",
    "_refresh":     "Arrow Clockwise",
    "reversesort":  "ms:swap_vert",
    "addformats":   "Document Add",
    "_history":     "History",
    "download":     "Cloud Arrow Down",
    "restart":      "ms:restart_alt",
    "_bug":         "Bug",
    "_plugin":      "Puzzle Piece",
    "_chevron":     "Chevron Down",
    "mark":         "Pin",
    "preferences":  "Settings",
    "_vl":          "Filter",
    "allactions":   "Apps",
    "advsearch":    "ms:manage_search",
    "notes":        "Note",
    "ai":           "Bot",
    "sameauthor":   "Person",
    "sametags":     "Tag",
    "samepub":      "Building",
    "sameseries":   "ms:collections_bookmark",
    "jobs":         "ms:pending_actions",
    "coverbrowser": "ms:view_carousel",
    "detailspanel": "Panel Right",
    "tagbrowser":   "ms:account_tree",
    "covergrid":    "Grid",
    "bookshelf":    "ms:shelves",
    "layout":       "ms:dashboard",
    "_clipboard":   "Clipboard Paste",
    "_library":     "Library",
    "fts":          "Document Search",
}

VARIANTS = {
    "matchnext.png":     ("arrow", "_find.png", "down"),
    "matchprev.png":     ("arrow", "_find.png", "up"),
    "resort.png":        ("combine", "_sort.png", "_refresh.png"),
    "viewlast.png":      ("combine", "view.png", "_history.png"),
    "viewformat.png":    ("tag", "view.png", "FMT"),
    "focusqv.png":       ("arrow", "quickview.png", "right"),
    "focuslist.png":     ("arrow", "quickview.png", "left"),
    "searchqv.png":      ("combine", "quickview.png", "_find.png"),
    "restartdebug.png":  ("combine", "restart.png", "_bug.png"),
    "restartnoplug.png": ("combine", "restart.png", "_noplugins.png"),
    "showmarked.png":    ("combine", "mark.png", "_find.png"),
    "vlquick.png":       ("combine", "_vl.png", "_chevron.png"),
    "vlfromsearch.png":  ("combine", "_vl.png", "_find.png"),
    "vlnext.png":        ("arrow", "_vl.png", "right"),
    "vlprev.png":        ("arrow", "_vl.png", "left"),
    "vllast.png":        ("combine", "_vl.png", "_history.png"),
    "prevlibrary.png":   ("combine", "_library.png", "_history.png"),
    "addempty.png":      ("tag", "addbooks.png", "0"),
    "addclipboard.png":  ("combine", "addformats.png", "_clipboard.png"),
    "mergekeep.png":     ("tag", "_merge.png", "KEEP"),
    "mergeformats.png":  ("tag", "_merge.png", "FMT"),
    "aireadnext.png":    ("tag", "ai.png", "NEXT"),
    "searchbar.png":     ("tag", "_find.png", "BAR"),
    "restrictcat.png":   ("combine", "tagbrowser.png", "_vl.png"),
}
# Plain copies of a base icon: the base is kept with a leading "_" so the
# variants above have one name to start from, and the key that shows the base
# alone gets its own file name.
COPIES = {"search.png": "_find.png", "merge.png": "_merge.png",
          "sortmenu.png": "_sort.png"}

# calibre's logo, pinned to the v9.20.0 tag of the calibre repository.
CALIBRE_COMMIT = "13a5d61a199474a091eca8abeb04ad02dea01384"
CALIBRE_PNG_URL = ("https://raw.githubusercontent.com/kovidgoyal/calibre/"
                   + CALIBRE_COMMIT + "/icons/calibre.png")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1
MARK_CUT = 140  # BOX-reduced coverage above this is lit


def _components(mask):
    """The 4-connected parts of `mask`, each as a boolean array."""
    import numpy as np
    left = mask.copy()
    parts = []
    h, w = mask.shape
    while left.any():
        seed = tuple(np.argwhere(left)[0])
        part = np.zeros_like(mask)
        part[seed] = True
        stack = [seed]
        while stack:
            y, x = stack.pop()
            for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= ny < h and 0 <= nx < w and left[ny, nx] and not part[ny, nx]:
                    part[ny, nx] = True
                    stack.append((ny, nx))
        parts.append(part)
        left &= ~part
    return parts


def _calibre_mark(dest: Path, px: int = MARK_PX) -> None:
    """calibre's logo as a px*px 1-bit mark: the four books on the shelf.

    In the 512 px logo the books stand 2 to 3 px apart, so a plain reduction
    joins the first two. Each book is reduced on its own, and a book's pixels
    that touch an earlier (more left) book are cleared, which keeps a 1 px gap.
    """
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import numpy as np
    from PIL import Image, ImageFilter
    req = urllib.request.Request(CALIBRE_PNG_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    a = np.array(Image.open(io.BytesIO(data)).convert("RGBA"))[..., 3] > 128
    parts = sorted(_components(a), key=lambda p: -int(p.sum()))[:4]
    parts.sort(key=lambda p: float(np.argwhere(p)[:, 1].mean()))
    out = np.zeros((px, px), bool)
    for part in parts:
        small = np.asarray(Image.fromarray((part * 255).astype("uint8"))
                           .resize((px, px), Image.BOX)) > MARK_CUT
        grown = np.asarray(Image.fromarray((out * 255).astype("uint8"))
                           .filter(ImageFilter.MaxFilter(3))) > 127
        out |= small & ~grown
    v = Image.fromarray((out * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- calibre logo, 1-bit mark")


def _struck(src: Path, dest: Path) -> None:
    """`src` with a bold diagonal stroke across it ("without plugins"): the
    stroke is drawn in the icon's own ink, with a clear band on each side so
    it stays apart from the icon's lines at keycap size."""
    from PIL import Image, ImageDraw
    im = Image.open(src).convert("RGBA")
    w, h = im.size
    alpha = im.getchannel("A")
    d = ImageDraw.Draw(alpha)
    line = [(w * 0.12, h * 0.12), (w * 0.88, h * 0.88)]
    d.line(line, fill=0, width=int(w * 0.26))
    d.line(line, fill=255, width=int(w * 0.10))
    ink = Image.new("RGBA", im.size, (36, 36, 36, 255))
    ink.putalpha(alpha)
    ink.save(dest)
    print(f"  {dest.name}  <- {src.name} struck through")


def main() -> int:
    import shutil
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    for name, base in COPIES.items():
        shutil.copyfile(out / base, out / name)
        print(f"  {name}  <- copy of {base}")
    _struck(out / "_plugin.png", out / "_noplugins.png")
    action_variants.make(out, VARIANTS, guard=False)
    _calibre_mark(out / "calibre.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
