"""A candidate as the picture of a key: small beside the digit while the user types, large with
Intl held. Drawn in whole pixels at the size it is shown (docs/display-artwork.md of
polykybd-claude), 1 bit, one square cell per character."""
from __future__ import annotations

import math
import os
from functools import lru_cache

import numpy as np

from polyhost.services.ime import packages
from polyhost.util import prc_codec

W, H = 72, 40
SMALL, LARGE = "small", "large"
MAX_SMALL, MAX_LARGE = 4, 8
#: The baseline of a character, from the top of its cell.
_ASCENT = 0.88
_SMALL_LEFT = 36                    # the digit is left of it
#: The bytes of one strip: a report of 64 without its header (3) and the strip's own (7).
STRIP_HDR = 7
MAX_PAYLOAD = 54
# characters -> (pixels of a cell, cells per line)
_SMALL_CELLS = {1: (24, 1)}
_LARGE_CELLS = {1: (36, 1), 2: (34, 2), 3: (24, 3), 4: (20, 2), 5: (20, 3), 6: (20, 3)}


def shown(text: str, size: str) -> str:
    """What of the text the picture shows."""
    limit = MAX_SMALL if size == SMALL else MAX_LARGE
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Pictures:
    def __init__(self, path: str, font: str = packages.FONT):
        self._path = os.path.join(path, font)
        self._fonts: dict = {}
        self.strips = lru_cache(maxsize=512)(self._strips)

    def _cell(self, char: str, px: int):
        from PIL import Image, ImageDraw, ImageFont
        font = self._fonts.get(px)
        if font is None:
            font = self._fonts[px] = ImageFont.truetype(self._path, px)
        image = Image.new("1", (3 * px, 3 * px))
        draw = ImageDraw.Draw(image)
        draw.fontmode = "1"
        # On the baseline: Noto Sans has 20 % more room above the characters than IPAexGothic.
        draw.text((px, px + math.ceil(_ASCENT * px)), char, font=font, fill=1, anchor="ls")
        return np.array(image, dtype=bool)

    def mask(self, text: str, size: str):
        """The picture, bool [40][72]. `text`: shown()."""
        if size == SMALL:
            px, columns = _SMALL_CELLS.get(len(text), (16, 2))
            left = _SMALL_LEFT
        else:
            px, columns = _LARGE_CELLS.get(len(text), (18, 4))
            left = 0
        lines = [text[i:i + columns] for i in range(0, len(text), columns)]
        x0 = left + (W - left - max(map(len, lines)) * px) // 2
        y0 = (H - len(lines) * px) // 2
        out = np.zeros((H, W), dtype=bool)
        for row, line in enumerate(lines):
            for column, char in enumerate(line):
                ys, xs = np.nonzero(self._cell(char, px))
                ys, xs = ys + y0 + (row - 1) * px, xs + x0 + (column - 1) * px
                inside = (ys >= 0) & (ys < H) & (xs >= left) & (xs < W)
                out[ys[inside], xs[inside]] = True
        return out

    def _strips(self, text: str, size: str) -> tuple:
        return tuple(split(self.mask(text, size)))


def split(mask) -> list:
    """The picture as strips (top, left, height, width, payload) that each fit in a report."""
    out = []

    def add(top, bottom):
        rows = np.nonzero(mask[top:bottom].any(axis=1))[0]
        if not len(rows):
            return
        top, bottom = top + int(rows[0]), top + int(rows[-1]) + 1
        columns = np.nonzero(mask[top:bottom].any(axis=0))[0]
        left, right = int(columns[0]), int(columns[-1]) + 1
        payload = prc_codec.encode(mask[top:bottom, left:right].astype(np.uint8))
        if len(payload) <= MAX_PAYLOAD:
            out.append((top, left, bottom - top, right - left, bytes(payload)))
        else:
            middle = (top + bottom) // 2
            add(top, middle)
            add(middle, bottom)

    add(0, len(mask))
    return out
