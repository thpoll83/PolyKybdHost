#!/usr/bin/env python3
"""Write polyhost/res/os_layouts.json: the layout of each OS that types a language's legends.

    python scripts/gen_os_layouts.py --qmk ../qmk_firmware [--check]

The firmware decides: qmk_firmware keyboards/polykybd/lang/os_layouts.yaml names the layout
that the keycaps of each language are compared with on Windows, Linux and macOS, and its CI
fails on a legend that differs. This script copies the file to tests/input/data/ and writes
the names as the host uses them ("ru+tt" for "ru(tt)" on Linux). Where no layout of the
system types the letters of a language, the file can name the closest one ("offer").
Japanese, Korean and Chinese need an input method, so they have no entry.

--check writes nothing and fails when one of the two files is out of date.
"""
import argparse
import json
import pathlib
import re
import sys

import yaml

HOST = pathlib.Path(__file__).resolve().parents[1]
OUT = HOST / "polyhost" / "res" / "os_layouts.json"
COPY = HOST / "tests" / "input" / "data" / "os_layouts.yaml"
NAME = {"windows": "klid", "macos": "source", "linux": "xkb"}
INPUT_METHOD = ("ja-", "ko-", "zh-")


def host_table(languages):
    """{"deDE": {"windows": KLID, "linux": "de", "macos": source}} from the firmware's file."""
    out = {}
    for tag, on in languages.items():
        entry = out[tag.replace("-", "")] = {}
        for system, name in NAME.items():
            spec = on.get(system) or {}
            layout = None if tag.startswith(INPUT_METHOD) else spec.get(name) or spec.get("offer")
            if layout:
                entry[system] = re.sub(r"\((.+)\)$", r"+\1", layout) if system == "linux" else layout
    return dict(sorted(out.items()))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--qmk", required=True)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    source = pathlib.Path(a.qmk, "keyboards", "polykybd", "lang", "os_layouts.yaml").read_bytes()
    table = host_table(yaml.safe_load(source)["languages"])
    text = "{\n" + ",\n".join(f'  "{code}": {json.dumps(entry)}' for code, entry in table.items()) + "\n}\n"
    old = [path.name for path, new in ((OUT, text.encode()), (COPY, source)) if path.read_bytes() != new]
    if a.check:
        if old:
            sys.exit(f"Out of date: {', '.join(old)}. Run scripts/gen_os_layouts.py.")
        return
    OUT.write_bytes(text.encode())
    COPY.write_bytes(source)
    print("Changed:", ", ".join(old) or "nothing")


if __name__ == "__main__":
    main()
