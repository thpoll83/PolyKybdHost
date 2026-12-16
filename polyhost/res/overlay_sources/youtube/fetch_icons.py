#!/usr/bin/env python3
"""Fetch + render the YouTube and YouTube Music shortcut icons (reproducible).

Glyphs are Microsoft Fluent UI System Icons (MIT), with Material Symbols
(Apache-2.0) where Fluent has none (`ms:` entries). The digit keys seek to 0 %
to 90 % of the video; `seek_icons()` draws each as a seek bar filled to that
point, 1-bit at keycap size. The ESC mark is the YouTube logo from Simple Icons
(CC0 artwork; nominative use, see `../brand_marks.py`).

YouTube Music (`youtube_music.yaml`) reuses the player icons for the actions
both sets share and adds the `ytm_*` icons in `MUSIC`. `seek1_icons()` draws
"back 1 s" and "forward 1 s" from Material's `replay` arrow and the "1" of
Material's `replay_10`, so they match `back10.png` / `fwd10.png`. The ESC mark
is the YouTube Music logo from Simple Icons.

    pip install cairosvg
    python polyhost/res/overlay_sources/youtube/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import brand_marks, icon_fetch  # noqa: E402

FLUENT = {
    "playpause": "ms:play_pause",
    "back10": "ms:replay_10",
    "fwd10": "ms:forward_10",
    "back5": "ms:replay_5",
    "fwd5": "ms:forward_5",
    "mute": "Speaker Mute",
    "volup": "ms:volume_up",
    "voldown": "ms:volume_down",
    "prevframe": "ms:chevron_left",
    "nextframe": "ms:chevron_right",
    "slower": "ms:slow_motion_video",
    "faster": "ms:speed",
    "start": "ms:first_page",
    "end": "ms:last_page",
    "prevchapter": "ms:keyboard_double_arrow_left",
    "nextchapter": "ms:keyboard_double_arrow_right",
    "search": "Search",
    "fullscreen": "Full Screen Maximize",
    "captions": "Closed Caption",
    "nextvideo": "ms:skip_next",
    "prevvideo": "ms:skip_previous",
    "miniplayer": "ms:picture_in_picture_alt",
    "shortcuts": "Keyboard",
}

# YouTube Music only (youtube_music.yaml).
MUSIC = {
    "ytm_shuffle": "ms:shuffle",
    "ytm_repeat": "ms:repeat",
    "ytm_like": "ms:thumb_up",
    "ytm_dislike": "ms:thumb_down",
    "ytm_queue": "ms:queue_music",
    "ytm_goprefix": "ms:more_horiz",
}

# Sources of seek1_icons(), rendered to a temporary folder, never committed.
SEEK1_SOURCES = {"replay": "ms:replay", "replay_10": "ms:replay_10"}

SEEK_SIZE = (40, 40)


def seek_icons(out: Path) -> None:
    """Draw seek_<digit>.png: a seek bar filled to digit x 10 %.

    Every image is 40x40 and the generator scales the whole image, so all ten
    are placed at the same position. The end caps at x 0 and x 39 mark the
    ends of the video.
    """
    w, h = SEEK_SIZE
    x0, x1, cy = 5, w - 6, h - 12
    for digit in range(10):
        dest = out / f"seek_{digit}.png"
        if dest.exists():
            print(f"  {dest.name}  <- committed asset (left as-is)")
            continue
        mask = Image.new("L", SEEK_SIZE, 0)
        d = ImageDraw.Draw(mask)
        d.rectangle([0, cy - 6, 1, cy + 6], fill=255)
        d.rectangle([w - 2, cy - 6, w - 1, cy + 6], fill=255)
        d.rectangle([x0, cy - 4, x1, cy + 4], outline=255, width=1)
        fill = x0 + round((x1 - x0) * digit / 10)
        if fill > x0:
            d.rectangle([x0, cy - 4, fill, cy + 4], fill=255)
        img = Image.new("RGBA", SEEK_SIZE, (255, 255, 255, 0))
        img.putalpha(mask)
        img.save(dest)
        print(f"  {dest.name}  <- drawn seek bar at {digit * 10} %")


def seek1_icons(out: Path) -> None:
    """Draw ytm_back1.png and ytm_fwd1.png: Material's circular arrow with a "1".

    `replay_10` is `replay` plus the text "10" (`forward_10` is the same,
    mirrored). The "1" is the part of that text left of its first empty column;
    it is centred on the box the "10" takes, so the arrow and the digit come
    from Material's own drawing.
    """
    import tempfile

    import numpy as np

    with tempfile.TemporaryDirectory() as tmp:
        icon_fetch.fluent(SEEK1_SOURCES, Path(tmp))
        arrow = Image.open(Path(tmp) / "replay.png").convert("RGBA")
        ten = Image.open(Path(tmp) / "replay_10.png").convert("RGBA")
    a = np.array(arrow.split()[3]).astype(np.int16)
    text = np.clip(np.array(ten.split()[3]).astype(np.int16) - a, 0, 255)
    # The arrow's anti-aliased edge differs by a few levels between the two
    # renders; only the text differs by more than half.
    ys, xs = np.nonzero(text > 128)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    box = text[y0:y1, x0:x1]
    used = (box > 128).any(axis=0)
    gap = int(np.argmin(used))           # first empty column: end of the "1"
    one = box[:, :gap]
    # +1 px: at the keycap's scale the centred "1" falls between two keycap
    # pixels and its stem is 1 px wide; one source pixel to the right gives the
    # 2 px stem of the "10" (a sweep of -4..4 px, 2026-12-15).
    ox = x0 + ((x1 - x0) - one.shape[1]) // 2 + 1
    for name, mirror in (("ytm_back1", False), ("ytm_fwd1", True)):
        alpha = a.copy()
        if mirror:
            alpha = alpha[:, ::-1].copy()
        region = alpha[y0:y1, ox:ox + one.shape[1]]
        np.maximum(region, one, out=region)
        img = Image.new("RGBA", arrow.size, (0, 0, 0, 0))
        img.putalpha(Image.fromarray(alpha.clip(0, 255).astype(np.uint8)))
        img.save(out / f"{name}.png")
        print(f"  {name}.png  <- material-symbols/replay{' (mirrored)' if mirror else ''} + the 1 of replay_10")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    seek_icons(out)
    brand_marks.ensure(out / "youtube.png", "youtube")
    # YouTube Music
    icon_fetch.fluent(MUSIC, out)
    goprefix = Image.open(out / "ytm_goprefix.png")
    goprefix.crop(goprefix.getbbox()).save(out / "ytm_goprefix.png")
    seek1_icons(out)
    brand_marks.ensure(out / "youtube_music.png", "youtubemusic")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
