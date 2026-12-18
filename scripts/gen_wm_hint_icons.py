#!/usr/bin/env python3
"""Copy the style D hint icons the tiling window manager layer draws from the firmware.

`polyhost/services/wm_bindings.py` shows the key bindings of Sway, i3, Hyprland and
niri in the style of the firmware's OS shortcut hints. The drawings are in the
firmware's `dev/tools/hint_icons_stage.py`: the font icons it reuses (`ICONS`) and the
window-manager icons that are not in the font (`HOST_ICONS`). This runs that tool and
writes the 34x34 bitmaps to `polyhost/res/wm_hint_icons.json`, so the host needs no
firmware checkout at run time.

Re-run it after a change to those drawings:

    python scripts/gen_wm_hint_icons.py [--firmware <qmk>/keyboards/polykybd] [--check]

`--check` reports a stale file instead of writing.
"""
import argparse
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))   # polyhost, when run outside the repo root
OUT = HERE.parent / "polyhost" / "res" / "wm_hint_icons.json"


def firmware_dir(explicit=None):
    if explicit:
        return pathlib.Path(explicit)
    return HERE.parent.parent / "qmk_firmware" / "keyboards" / "polykybd"


def load_stage(pk: pathlib.Path):
    path = pk / "dev" / "tools" / "hint_icons_stage.py"
    spec = importlib.util.spec_from_file_location("hint_icons_stage", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build(stage):
    from polyhost.services import wm_bindings
    icons = {}
    for name in sorted(set(wm_bindings.ICONS.values())):
        im = stage.render(name)
        px = im.load()
        icons[name] = ["".join("#" if px[x, y] else "." for x in range(stage.S))
                       for y in range(stage.S)]
    return {"source": "qmk_firmware keyboards/polykybd/dev/tools/hint_icons_stage.py",
            "generator": "scripts/gen_wm_hint_icons.py",
            "size": stage.S, "icons": icons}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--firmware", help="path to keyboards/polykybd in a checkout")
    ap.add_argument("--check", action="store_true", help="exit 1 if the file is stale")
    args = ap.parse_args()
    pk = firmware_dir(args.firmware)
    if not (pk / "dev" / "tools" / "hint_icons_stage.py").is_file():
        print("no firmware checkout at %s" % pk)
        return 2
    data = build(load_stage(pk))
    text = json.dumps(data, indent=1, sort_keys=True) + "\n"
    if args.check:
        old = OUT.read_text(encoding="utf-8") if OUT.is_file() else ""
        if old != text:
            print("STALE %s -- re-run scripts/gen_wm_hint_icons.py" % OUT)
            return 1
        print("%s up to date (%d icons)" % (OUT, len(data["icons"])))
        return 0
    OUT.write_text(text, encoding="utf-8")
    print("wrote %s (%d icons)" % (OUT, len(data["icons"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
