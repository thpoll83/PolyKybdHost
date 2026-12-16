#!/usr/bin/env python3
"""Fetch and draw the Anki shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch` at the commits that module pins. Keys
that do a related but different action (bury card / bury note, card info /
previous card info, the seven flags) get a word, a digit or an arrow from
`action_variants`. The four answer buttons (Again, Hard, Good, Easy) are
drawn as the words Anki prints on them, in Liberation Sans Bold.

The ESC mark is drawn here, not copied: Anki's logo is under AGPL-3.0 (the
repository's LICENSE file, and Simple Icons lists the `anki` icon as
AGPL-3.0-only), so no logo file is taken. The mark uses the same motif (a
star on two stacked cards). See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/anki/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

BOLD = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"

FLUENT = {
    "showanswer":   "ms:visibility",
    "editnote":     "ms:edit_note",
    "more":         "ms:more_horiz",
    "replayaudio":  "ms:replay",
    "mark":         "ms:star",
    "_bury":        "ms:snooze",
    "_suspend":     "ms:pause_circle",
    "replayvoice":  "ms:record_voice_over",
    "recordvoice":  "ms:mic",
    "options":      "ms:tune",
    "cardinfo":     "ms:info",
    "pauseaudio":   "ms:pause",
    "seekback":     "ms:replay_5",
    "seekfwd":      "ms:forward_5",
    "autoadvance":  "ms:autoplay",
    "decks":        "ms:stacks",
    "study":        "ms:school",
    "addcard":      "ms:note_add",
    "browse":       "ms:manage_search",
    "stats":        "ms:bar_chart",
    "sync":         "Arrow Sync",
    "studydeck":    "ms:menu_book",
    "filtered":     "ms:filter_alt",
    "exportcol":    "ms:upload_file",
    "importcol":    "ms:download",
    "profile":      "ms:switch_account",
    "notetypes":    "ms:category",
    "addons":       "Puzzle Piece",
    "zoomreset":    "ms:center_focus_strong",
    "_flag":        "ms:flag",
    "forget":       "ms:fiber_new",
    "copynote":     "ms:file_copy",
    "deletenote":   "ms:delete",
    "setdue":       "ms:event",
    "debug":        "ms:terminal",
    "prefs":        "ms:settings",
}

VARIANTS = {
    "burycard.png":     ("tag", "_bury.png", "CARD"),
    "burynote.png":     ("tag", "_bury.png", "NOTE"),
    "suspendcard.png":  ("tag", "_suspend.png", "CARD"),
    "suspendnote.png":  ("tag", "_suspend.png", "NOTE"),
    "previnfo.png":     ("arrow", "cardinfo.png", "left"),
    "customstudy.png":  ("combine", "study.png", "options.png"),
    **{f"flag{n}.png": ("tag", "_flag.png", str(n)) for n in range(1, 8)},
}

# The answer buttons: one word each, the same letter height for all four.
EASE_WORDS = {"again": "AGAIN", "hard": "HARD", "good": "GOOD", "easy": "EASY"}
EASE_W, EASE_H = 36, 16     # drawn at keycap size; the spec places it 1:1
EASE_SS = 8


def _ease_words(out: Path) -> None:
    """Each word in Liberation Sans Bold, centred in EASE_W x EASE_H, at the
    one font size where the widest word ("AGAIN") fits."""
    w, h, ss = EASE_W * EASE_SS, EASE_H * EASE_SS, EASE_SS
    for px in range(400, 8, -2):
        font = ImageFont.truetype(BOLD, px)
        boxes = {k: font.getbbox(t) for k, t in EASE_WORDS.items()}
        if all(b[2] - b[0] <= w - 2 * ss and b[3] - b[1] <= h - 2 * ss
               for b in boxes.values()):
            break
    for stem, text in EASE_WORDS.items():
        b = boxes[stem]
        im = Image.new("L", (w, h), 0)
        ImageDraw.Draw(im).text(((w - (b[2] - b[0])) // 2 - b[0],
                                 (h - (b[3] - b[1])) // 2 - b[1]),
                                text, font=font, fill=255)
        lit = np.asarray(im.resize((EASE_W, EASE_H), Image.BOX)) > 110
        v = Image.fromarray((lit * 255).astype("uint8"))
        Image.merge("RGBA", (v, v, v, v)).save(out / f"{stem}.png")
        print(f"  {stem}.png  <- {text} (Liberation Sans Bold)")


MARK_W, MARK_H = 36, 36     # drawn at keycap size; the spec places it 1:1
MARK_SS = 8


def _star(cx: float, cy: float, r_out: float, r_in: float) -> list[tuple[float, float]]:
    pts = []
    for i in range(10):
        r = r_out if i % 2 == 0 else r_in
        a = np.pi / 2 + i * np.pi / 5
        pts.append((cx + r * np.cos(a), cy - r * np.sin(a)))
    return pts


def _rot(pts, cx, cy, deg):
    a = np.radians(deg)
    c, s = np.cos(a), np.sin(a)
    return [(cx + (x - cx) * c - (y - cy) * s, cy + (x - cx) * s + (y - cy) * c)
            for x, y in pts]


def _anki_mark(dest: Path) -> None:
    """Two stacked index cards, the back one as an outline tilted to the
    left, the front one filled and tilted to the right, with a five-pointed
    star cut out of the front card. White on transparent."""
    S = MARK_SS
    im = Image.new("L", (MARK_W * S, MARK_H * S), 0)
    d = ImageDraw.Draw(im)

    def P(pts):
        return [(x * S, y * S) for x, y in pts]

    def card(cx, cy, w, h):
        return [(cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2),
                (cx + w / 2, cy + h / 2), (cx - w / 2, cy + h / 2)]

    # back card: an outline 2.5 px wide, tilted 12 degrees to the left
    back = _rot(card(14.5, 16.5, 20, 27), 14.5, 16.5, -12)
    d.polygon(P(back), fill=255)
    inner = _rot(card(14.5, 16.5, 15, 22), 14.5, 16.5, -12)
    d.polygon(P(inner), fill=0)
    # front card: filled, tilted 10 degrees to the right, with a dark gap
    # of 1.5 px round it so it stays apart from the back card
    fc = (21.5, 19.5)
    gap = _rot(card(*fc, 24, 31), *fc, 10)
    d.polygon(P(gap), fill=0)
    front = _rot(card(*fc, 21, 28), *fc, 10)
    d.polygon(P(front), fill=255)
    d.polygon(P(_rot(_star(fc[0], fc[1] + 0.5, 8.5, 3.6), *fc, 10)), fill=0)

    lit = np.asarray(im.resize((MARK_W, MARK_H), Image.BOX)) > 110
    v = Image.fromarray((lit * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- drawn mark (star on two cards)")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    _ease_words(out)
    _anki_mark(out / "anki.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
