#!/usr/bin/env python3
"""Write the icons of the drawn flags that ship as files: polyhost/res/flags/
regional-<id>.png for each regional flag without a block list, and custom-<id>.png for
each flag of lang_regions.CUSTOM_FLAG.

    python scripts/build_flag_icons.py           # write the files
    python scripts/build_flag_icons.py --check   # exit 1 if a file is missing or differs

The designs are services/regional_flag_designs.py, a byte-identical copy of the
firmware's fonts/regional_flags.py. A flag with a block list gets no file: the tray
draws it in memory where the location allows it (services/flag_icons.py), and this
script deletes a file of it that is left over.
"""
import argparse
import pathlib
import sys

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from polyhost.services import flag_icons  # noqa: E402
from polyhost.services.regional_flags import load  # noqa: E402

OUT = ROOT / "polyhost" / "res" / "flags"


def image(flag_id):
    return Image.frombytes("RGBA", (flag_icons.SIZE, flag_icons.SIZE),
                           flag_icons.render_rgba(flag_id))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="compare, write nothing")
    args = ap.parse_args()
    files = flag_icons.shipped_files(load())
    bad = []
    for name, flag_id in sorted(files.items()):
        path = OUT / name
        want = image(flag_id)
        if args.check:
            if not path.exists() or Image.open(path).convert("RGBA").tobytes() != want.tobytes():
                bad.append(name)
        else:
            want.save(path, optimize=True)
    stray = [p for p in OUT.glob(f"{flag_icons.REGIONAL_PREFIX}*.png") if p.name not in files]
    for p in stray:
        if args.check:
            bad.append(f"{p.name} (a flag with a block list, or no longer drawn)")
        else:
            p.unlink()
    if args.check:
        if bad:
            sys.exit("out of date, run scripts/build_flag_icons.py: " + ", ".join(bad))
        print(f"{len(files)} flag icons are current")
    else:
        print(f"wrote {len(files)} flag icons, removed {len(stray)}")


if __name__ == "__main__":
    main()
