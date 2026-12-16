#!/usr/bin/env python3
"""Fetch and draw the icons of the GNOME Text Editor, gedit and Geany overlay sets.

The three text editors share one icon folder, so an action that two or three of
them have (new window, save all, previous / next tab, delete line, move line,
matching bracket, ...) is drawn with the same picture in each set. Sources:

* Microsoft Fluent UI System Icons (MIT), with Material Symbols (Apache-2.0) for
  the `ms:` entries, both through `icon_fetch` at its pinned commits. Where the
  action is the same as in the GNOME Files set (`../nautilus/`), the same glyph
  is used: new window, previous / next tab, move tab, restore tab, side panel,
  main menu, keyboard shortcuts.
* Six icons copied byte for byte from the JetBrains set (`../jetbrains/icons/`):
  delete line, move line up / down, parameter info (Geany's calltip), code
  completion and the build toolbox.
* Variants made with `action_variants` from the icons above (a word tag, an
  arrow) and two mirrored copies, so related actions read as one family but
  stay distinct.
* Numbered tabs (`tab1..tab9`) made with `number_badge`, as in the terminal
  file manager sets.
* The three ESC marks, each the program's own icon (see SOURCES.md):
  - GNOME Text Editor: data/icons/org.gnome.TextEditor.svg (GPL-3.0-or-later).
  - gedit: data/icons/org.gnome.gedit-symbolic.svg (GPL-2.0-or-later).
  - Geany: icons/scalable/geany.svg (GPL-2.0-or-later).

The marks are guarded: a committed file is left as-is, so a hand edit survives a
re-run. To redraw one, delete its PNG first. Everything else is drawn from the
pinned icon sets and committed icons only, so it is redrawn on every run.

    pip install cairosvg
    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/gtk_editors/fetch_icons.py
"""
from __future__ import annotations

import io
import sys
import urllib.request
from pathlib import Path

import cairosvg
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants  # noqa: E402
from polyhost.res.overlay_sources import icon_fetch  # noqa: E402
from polyhost.res.overlay_sources import number_badge  # noqa: E402
from polyhost.res.overlay_sources import program_marks  # noqa: E402

FLUENT = {
    # --- windows, documents, tabs ---
    "newwindow": "Window New",               # nautilus newwindow
    "movetowindow": "Window Arrow Up",       # nautilus openwindow
    "finddoc": "Document Search",
    "saveall": "Save Multiple",
    "closeall": "Dismiss Square Multiple",
    "restoretab": "History",                 # nautilus restoretab
    "prevtab": "Arrow Previous",             # nautilus prevtab
    "nexttab": "Arrow Next",                 # nautilus nexttab
    "movetableft": "Chevron Double Left",    # nautilus movetableft
    "movetabright": "Chevron Double Right",  # nautilus movetabright
    "tab": "Tab",                            # base of tab1..tab9 and lasttab
    "lastused": "Tab Desktop Arrow Clockwise",
    "tabgroup": "Split Vertical",
    "openselected": "ms:file_open",
    "properties": "Info",
    # --- panels and menus ---
    "sidepanel": "Panel Left",               # nautilus sidebar
    "proppanel": "Panel Right",
    "bottompanel": "Panel Bottom",
    "menu": "Navigation",                    # nautilus menu
    "contextmenu": "ms:menu_open",
    "shortcuts": "Keyboard",                 # nautilus shortcuts
    # --- editing ---
    "duplicateline": "Row Triple",           # notepadpp duplicate
    "emoji": "Emoji",
    "upper": "Text Case Uppercase",
    "lower": "Text Case Lowercase",
    "incnum": "ms:exposure_plus_1",
    "decnum": "ms:exposure_neg_1",
    "deselect": "ms:deselect",
    "reflow": "ms:wrap_text",
    "insertdate": "Calendar Date",
    "spellcheck": "Text Proofing Tools",
    "caret": "ms:text_select_end",
    # --- search ---
    "matchbracket": "Braces",
    "clearhighlight": "Eraser",
    "markall": "Highlight",
    "findfiles": "Folder Search",
    "findusage": "ms:manage_search",
    # --- moving the cursor and the view ---
    "navback": "Arrow Left",                 # nautilus back
    "navfwd": "Arrow Right",                 # nautilus forward
    "doctop": "ms:vertical_align_top",
    "docend": "ms:vertical_align_bottom",
    "viewtop": "Arrow Autofit Up",
    "viewend": "Arrow Autofit Down",
    "scrollup": "ms:keyboard_double_arrow_up",
    "scrolldown": "ms:keyboard_double_arrow_down",
    "scrolltoline": "ms:center_focus_strong",
    "wordpartprev": "ms:text_select_move_back_word",
    "wordpartnext": "ms:text_select_move_forward_word",
    "delwordleft": "ms:backspace",
    # --- Geany: focus, build ---
    "focuseditor": "ms:edit_document",
    "focusscribble": "Note",
    "focusvte": "Window Console",
    "compile": "Code",
    "run": "Play",
}

# Bases that only appear inside a variant below (each is also written to icons/).
HELPERS = {
    "copy": "Copy",
    "cut": "Cut",
    "search": "Search",
    "searchsquare": "Search Square",   # the shared renderer's "find next" glyph
    "bookmark": "Bookmark",
    "selectbase": "ms:select",
    "wordbase": "ms:match_word",
    "paragraph": "Text Paragraph",
    "syncbase": "Arrow Sync",
    "function": "ms:function",
}

# Copied byte for byte from the JetBrains set.
BORROWED = {
    "deleteline.png": "jetbrains",
    "moveline_up.png": "jetbrains",
    "moveline_down.png": "jetbrains",
    "paraminfo.png": "jetbrains",
    "build.png": "jetbrains",
    "completion.png": "jetbrains",
}

# action_variants.make(): output -> (kind, base, arg). Drawn from committed
# icons only, so they are redrawn on every run (guard=False).
VARIANTS = {
    "copyall.png": ("tag", "copy.png", "ALL"),
    "focussearch.png": ("tag", "search.png", "BAR"),
    "copyline.png": ("tag", "copy.png", "LN"),
    "cutline.png": ("tag", "cut.png", "LN"),
    "selword.png": ("tag", "selectbase.png", "WD"),
    "selline.png": ("tag", "selectbase.png", "LN"),
    "selpara.png": ("tag", "selectbase.png", "¶"),
    "dellinestart.png": ("tag", "delwordleft.png", "LN"),
    "delparastart.png": ("tag", "delwordleft.png", "¶"),
    "movewordleft.png": ("arrow", "wordbase.png", "left"),
    "movewordright.png": ("arrow", "wordbase.png", "right"),
    "paraprev.png": ("arrow", "paragraph.png", "up"),
    "paranext.png": ("arrow", "paragraph.png", "down"),
    "pageup.png": ("tag", "scrollup.png", "PG"),
    "pagedown.png": ("tag", "scrolldown.png", "PG"),
    "prevmarker.png": ("arrow", "bookmark.png", "up"),
    "nextmarker.png": ("arrow", "bookmark.png", "down"),
    "tabgroupprev.png": ("arrow", "tabgroup.png", "left"),
    "tabgroupnext.png": ("arrow", "tabgroup.png", "right"),
    "lasttab.png": ("tag", "tab.png", "END"),
    "reloadsymbols.png": ("tag", "syncbase.png", "SYM"),
    "makeall.png": ("tag", "build.png", "ALL"),
    "maketarget.png": ("tag", "build.png", "TGT"),
    "makeobject.png": ("tag", "compile.png", "OBJ"),
    "finddocusage.png": ("tag", "findusage.png", "DOC"),
    "gotodef.png": ("tag", "function.png", "DEF"),
    "gotodecl.png": ("tag", "function.png", "DCL"),
}
# Mirrored left to right at the same size and place as the source, so a pair
# (find next / find previous, delete left / right) has one size on the keycap.
# action_variants.mirrored() refits the ink to the whole canvas, which drew the
# mirror larger than its partner.
MIRRORED = {
    "findprev.png": "searchsquare.png",
    "delwordright.png": "delwordleft.png",
}
# Second pass: variants of variants.
VARIANTS2 = {
    "dellineend.png": ("tag", "delwordright.png", "LN"),
    "delparaend.png": ("tag", "delwordright.png", "¶"),
}

# --------------------------------------------------------------- ESC marks

GTE_COMMIT = "0eda8f023bc3a60256c1c1f064beced1805a3847"     # tag 51.0
GEDIT_COMMIT = "76b8d9ad35c1daf402d2aae04d1b16e7455fc091"   # tag 51.1
GEANY_COMMIT = "cb5ff3cf0b63971010e60ea2feedd1a0181c1ace"   # tag 2.1.0

GTE_ICON_URL = ("https://raw.githubusercontent.com/GNOME/gnome-text-editor/"
                f"{GTE_COMMIT}/data/icons/org.gnome.TextEditor.svg")
GEDIT_ICON_URL = ("https://gitlab.gnome.org/World/gedit/gedit/-/raw/"
                  f"{GEDIT_COMMIT}/data/icons/org.gnome.gedit-symbolic.svg")
GEANY_ICON_URL = ("https://raw.githubusercontent.com/geany/geany/"
                  f"{GEANY_COMMIT}/icons/scalable/geany.svg")

LOGO_PX = 256


def _svg_logo(dest: Path, url: str) -> None:
    """The colour app icon rendered at LOGO_PX, RGBA, cropped to its ink. The
    spec converts it (`program_icon_mode: bright`, a threshold)."""
    req = urllib.request.Request(url, headers={"User-Agent": "polykybd"})
    with urllib.request.urlopen(req, timeout=60) as r:
        svg = r.read()
    png = cairosvg.svg2png(bytestring=svg, output_width=LOGO_PX, output_height=LOGO_PX)
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    im.crop(im.split()[3].getbbox()).save(dest)


def _mirror(out: Path, table: dict[str, str]) -> None:
    for name, base in table.items():
        Image.open(out / base).transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(out / name)
        print(f"  {name}  <- {base} mirrored in place")


def _guarded(path: Path, draw, what: str) -> None:
    if path.exists():
        print(f"  {path.name}  <- committed asset (left as-is)")
    else:
        draw(path)
        print(f"  {path.name}  <- {what}")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    icon_fetch.fluent(HELPERS, out)
    icon_fetch.borrow(BORROWED, out)
    action_variants.make(out, VARIANTS, guard=False)
    _mirror(out, MIRRORED)
    action_variants.make(out, VARIANTS2, guard=False)
    number_badge.numbered(out / "tab.png", "123456789", out, "tab",
                          centre=(0.50, 0.53))  # as the terminal file manager sets
    _guarded(out / "gnome_text_editor.png", lambda p: _svg_logo(p, GTE_ICON_URL),
             "org.gnome.TextEditor.svg (GNOME Text Editor 51.0)")
    program_marks.pictogram_mark(out / "gedit.png", GEDIT_ICON_URL, box=(36, 36),
                                 credit="org.gnome.gedit-symbolic.svg (gedit 51.1)")
    _guarded(out / "geany.png", lambda p: _svg_logo(p, GEANY_ICON_URL),
             "geany.svg (Geany 2.1.0)")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
