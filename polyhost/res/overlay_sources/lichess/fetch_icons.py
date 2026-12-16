#!/usr/bin/env python3
"""Fetch and draw the icons of the Lichess (lichess.org) overlays, the
reproducible source step. See SOURCES.md.

* Key icons: Microsoft Fluent UI System Icons (MIT) and Material Symbols
  (Apache-2.0, the `ms:` entries), through `icon_fetch` at its pinned commit.
* ESC mark: a chess knight from game-icons.net (skoll/chess-knight, CC BY 3.0).
  Lichess's own logo (`public/logo/` in lichess-org/lila) is listed in the
  repository's COPYING.md as non-free ("Only use to refer to lichess.org"), so
  it is not shipped here.
* Annotation symbols (study keys 1-8, Shift+1-8, Ctrl+Shift+1-8): the symbol
  set in Noto Sans Math (SIL OFL 1.1, google/fonts at the commit `game_set`
  pins), drawn 1-bit at keycap size so the generator places them 1:1.
* The board editor's chessboard and the glyph panel are drawn from code.

Nothing here is guarded: every file is drawn from code, a pinned font or an
icon set, so a re-run writes the same bytes.

    PYTHONPATH=. python polyhost/res/overlay_sources/lichess/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import game_icons, game_set, icon_fetch  # noqa: E402
from polyhost.res.overlay_sources.cnc_remastered import fetch_icons as cnc  # noqa: E402

ICONS = {
    # --- move list navigation (lila ui/analyse/src/keyboard.ts) ---
    "prevmove": "Caret Left",                       # Left, K
    "nextmove": "Caret Right",                      # Right, J
    "firstmove": "Previous",                        # Up, 0, Home
    "lastmove": "Next",                             # Down, $, End
    "prevbranch": "ms:fast_rewind",                 # Shift+Left, Shift+K
    "nextbranch": "ms:fast_forward",                # Shift+Right, Shift+J
    "prevline": "ms:keyboard_double_arrow_up",      # Shift+Up
    "nextline": "ms:keyboard_double_arrow_down",    # Shift+Down
    # --- analysis options ---
    "flip": "ms:swap_vert",                         # F
    "engine": "ms:memory",                          # L
    "bestmove": "Bot",                              # Space
    "threat": "Warning",                            # X
    "allanalysis": "ms:monitoring",                 # Z
    "bestarrow": "Arrow Up Right",                  # A
    "variationarrows": "ms:call_split",             # V
    "explorer": "ms:menu_book",                     # E
    "explorermove": "ms:play_lesson",               # Shift+Space
    "menu": "Navigation",                           # H
    "help": "Question Circle",                      # ? (Shift+/)
    "comments": "Comment Multiple",                 # Shift+C
    "inline": "ms:wrap_text",                       # Shift+I
    # --- study (ui/analyse/src/study/studyKeyboard.ts) ---
    "comment": "Comment Add",                       # D
    "chat": "Chat",                                 # C (lib/src/chat/discussion.ts)
    "nextchapter": "Document Arrow Right",          # N
    "prevchapter": "Document Arrow Left",           # P
    "undoarrows": "Arrow Undo",                     # Ctrl/Cmd+Z
    "search": "Search",                             # Shift+S
    "editstudy": "Edit",                            # Shift+H
    "editchapter": "Document Edit",                 # Shift+E
    "newchapter": "Document Add",                   # Shift+N
}

MARK = {"lichess": "skoll/chess-knight"}

# The annotation symbols, in the order lila binds them to the digits 1..8
# (studyKeyboard.ts: the NAG ids 1-7 and 22; 10, 13-19; 146, 32, 36, 40, 132,
# 138, 44, 140). "+−" and "−+" use U+2212 MINUS SIGN, as lila's glyph list.
# A tuple is drawn as separate parts with a gap, side by side, or stacked for
# ("v", top, bottom): the single characters ⩲ and ⩱ merge into one blob at
# this size, so they are drawn as "+" over "=" and "=" over "+".
MOVE_GLYPHS = ["!", "?", ("!", "!"), ("?", "?"), ("!", "?"), ("?", "!"), "□", "⨀"]
POSITION_GLYPHS = ["=", "∞", ("v", "+", "="), ("v", "=", "+"), "±", "∓",
                   ("+", "−"), ("−", "+")]
OBSERVATION_GLYPHS = ["N", ("↑", "↑"), "↑", "→", "⇆", "⊕", ("=", "∞"), "∆"]

MATH_FONT = "ofl/notosansmath/NotoSansMath-Regular.ttf"
SS = 8                 # supersampling of the drawn icons
GLYPH_BOX = (36, 30)   # every annotation icon; the specs place it 1:1 (region = this)
GLYPH_PX = 28          # one static font size for all 24 symbols (cell pixels)
GLYPH_STROKE = 4       # supersampled pixels per side, so thin strokes stay lit
GAP = 2                # cell pixels between the parts of a composed symbol
GLYPH_CUT = 110        # BOX-reduced grey from this value is lit
BOARD_SQ = 7           # board editor: 4x4 squares of 7 px inside a 1 px frame


def _save(im: Image.Image, path: Path) -> None:
    """A supersampled L image reduced by SS with BOX, lit from GLYPH_CUT."""
    small = im.resize((im.width // SS, im.height // SS), Image.BOX)
    cnc._save_mask(np.asarray(small) > GLYPH_CUT, path)


def _ink(text: str, font) -> Image.Image:
    """`text` cropped to its ink, supersampled."""
    b = font.getbbox(text, stroke_width=GLYPH_STROKE)
    im = Image.new("L", (b[2] - b[0], b[3] - b[1]), 0)
    ImageDraw.Draw(im).text((-b[0], -b[1]), text, font=font, fill=255,
                            stroke_width=GLYPH_STROKE, stroke_fill=255)
    return im.crop(im.getbbox())


def _compose(sym, font) -> Image.Image:
    """One symbol spec (see MOVE_GLYPHS) as a supersampled ink image."""
    if isinstance(sym, str):
        return _ink(sym, font)
    vertical = sym[0] == "v"
    parts = [_ink(p, font) for p in (sym[1:] if vertical else sym)]
    gap = GAP * SS
    if vertical:
        w = max(p.width for p in parts)
        im = Image.new("L", (w, sum(p.height for p in parts) + gap * (len(parts) - 1)), 0)
        y = 0
        for p in parts:
            im.paste(p, ((w - p.width) // 2, y))
            y += p.height + gap
    else:
        h = max(p.height for p in parts)
        im = Image.new("L", (sum(p.width for p in parts) + gap * (len(parts) - 1), h), 0)
        x = 0
        for p in parts:
            im.paste(p, (x, (h - p.height) // 2))
            x += p.width + gap
    return im


def _centred(ink: Image.Image, box: tuple[int, int], scale: float = 1.0) -> Image.Image:
    """`ink` centred on a supersampled canvas of `box` cell pixels, shrunk by
    `scale` (1.0: as drawn). Raises if it does not fit."""
    if scale != 1.0:
        ink = ink.resize((round(ink.width * scale), round(ink.height * scale)), Image.LANCZOS)
    w, h = box[0] * SS, box[1] * SS
    if ink.width > w or ink.height > h:
        raise ValueError(f"symbol {ink.size} does not fit {box} at {SS}x")
    im = Image.new("L", (w, h), 0)
    im.paste(ink, ((w - ink.width) // 2, (h - ink.height) // 2))
    return im


def _name(sym) -> str:
    return sym if isinstance(sym, str) else " over ".join(sym[1:]) if sym[0] == "v" else "".join(sym)


def glyph_icons(out: Path) -> None:
    """glyph1..8, posglyph1..8 and obsglyph1..8: each symbol at one font size,
    centred in GLYPH_BOX."""
    font = ImageFont.truetype(str(game_set.google_font(MATH_FONT)), GLYPH_PX * SS)
    for prefix, symbols in (("glyph", MOVE_GLYPHS), ("posglyph", POSITION_GLYPHS),
                            ("obsglyph", OBSERVATION_GLYPHS)):
        for i, sym in enumerate(symbols, start=1):
            ink = _compose(sym, font)
            # A stacked pair is twice as tall: shrink it to the box height.
            scale = min(1.0, GLYPH_BOX[1] * SS / ink.height, GLYPH_BOX[0] * SS / ink.width)
            _save(_centred(ink, GLYPH_BOX, scale), out / f"{prefix}{i}.png")
            print(f"  {prefix}{i}.png  <- {_name(sym)} (Noto Sans Math)")


def glyph_panel(out: Path) -> None:
    """G opens the glyph panel: "!?" inside a rounded frame, so it is not the
    bare "!?" of key 5."""
    font = ImageFont.truetype(str(game_set.google_font(MATH_FONT)), 22 * SS)
    w, h = GLYPH_BOX
    im = _centred(_compose(("!", "?"), font), GLYPH_BOX)
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w * SS - 1, h * SS - 1), radius=6 * SS,
                                         outline=255, width=2 * SS)
    _save(im, out / "glyphpanel.png")
    print("  glyphpanel.png  <- !? in a frame (Noto Sans Math)")


def chessboard(out: Path) -> None:
    """B opens the board editor: a 4x4 chessboard, 1-bit, 1 px frame."""
    n = 4 * BOARD_SQ + 2
    m = np.zeros((n, n), bool)
    m[0, :] = m[-1, :] = m[:, 0] = m[:, -1] = True
    for r in range(4):
        for c in range(4):
            if (r + c) % 2:
                y, x = 1 + r * BOARD_SQ, 1 + c * BOARD_SQ
                m[y:y + BOARD_SQ, x:x + BOARD_SQ] = True
    cnc._save_mask(m, out / "boardeditor.png")
    print(f"  boardeditor.png  <- drawn {n}x{n} chessboard")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(ICONS, out)
    game_icons.render(MARK, out)
    glyph_icons(out)
    glyph_panel(out)
    chessboard(out)
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
