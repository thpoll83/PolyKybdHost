#!/usr/bin/env python3
"""Build the tray icons of the regional flags, polyhost/res/flags/regional-<id>.png.

    python scripts/build_regional_flag_icons.py [--qmk ../qmk_firmware]

The designs are the firmware's (keyboards/polykybd/fonts/regional_flags.py): each is a
function from a 51x34 grid to a colour letter. Here every letter becomes a flat colour
and the flag is drawn the way the bundled emoji icons are: 72x72, transparent, the
flag 64x43 in the middle with rounded corners. A flag that reuses a glyph (kanak,
amazigh, taiwan) uses that country's or drawn flag's icon instead and gets no file.
"""
import argparse
import json
import pathlib
import sys

from PIL import Image, ImageDraw

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "polyhost" / "res" / "flags"
FLAGS_JSON = ROOT / "polyhost" / "res" / "fontpack" / "lang_flags.json"
SIZE, FLAG_W, FLAG_H, RADIUS = 72, 64, 43, 6
RGB = {"B": (0, 85, 164), "W": (255, 255, 255), "R": (239, 65, 53), "K": (20, 20, 20),
       "Y": (255, 206, 0), "G": (0, 146, 70), "L": (117, 170, 219), "O": (255, 153, 51),
       "D": (200, 16, 46)}


def render(design, fw, fh):
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    flag = Image.new("RGBA", (FLAG_W, FLAG_H))
    px = flag.load()
    for y in range(FLAG_H):
        for x in range(FLAG_W):
            px[x, y] = RGB[design(x * fw // FLAG_W, y * fh // FLAG_H)] + (255,)
    mask = Image.new("L", (FLAG_W, FLAG_H), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, FLAG_W - 1, FLAG_H - 1), RADIUS, fill=255)
    img.paste(flag, ((SIZE - FLAG_W) // 2, (SIZE - FLAG_H) // 2), mask)
    return img


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--qmk", default=str(ROOT.parent / "qmk_firmware"))
    args = ap.parse_args()
    sys.path.insert(0, str(pathlib.Path(args.qmk) / "keyboards" / "polykybd" / "fonts"))
    import regional_flags as rf
    regional = json.loads(FLAGS_JSON.read_text(encoding="utf-8"))["regional"]
    written = 0
    for f in regional["flags"]:
        if f["id"] not in rf.D:
            continue
        render(rf.D[f["id"]], rf.FW, rf.FH).save(OUT / f"regional-{f['id']}.png", optimize=True)
        written += 1
    print(f"wrote {written} icons to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
