#!/usr/bin/env python3
"""Show the Windows keyboard layouts PolyKybd Host sees, and try a layout switch.

    python scripts/win_layout_probe.py            # list layouts, foreground layout
    python scripts/win_layout_probe.py pz-PL      # switch to pz-PL in 3 s, report

Focus a text window (Notepad) within the 3 seconds when switching: the switch acts
on the foreground window. Windows only; changes nothing in the settings.
"""
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from polyhost.input import win_helper  # noqa: E402


def main():
    logging.basicConfig(level=logging.DEBUG, format="%(levelname)-7s %(message)s")
    helper = win_helper.WindowsInputHelper()
    ids = win_helper.read_layout_ids()
    print("Installed keyboard layouts (Win+Space order):")
    for h in helper.installed_hkls():
        print(f"  HKL=0x{h:x}  KLID={win_helper.klid_from_hkl(h, ids)}")
    fg = helper.foreground_hkl()
    print(f"Foreground: HKL={hex(fg) if fg else None}  "
          f"KLID={win_helper.klid_from_hkl(fg, ids) if fg else None}")
    if len(sys.argv) > 1:
        lang, _, country = sys.argv[1].partition("-")
        print(f"Switching to {sys.argv[1]} in 3 s: focus a text window now.")
        time.sleep(3)
        print("Result:", helper.set_language(lang, country))
        fg = helper.foreground_hkl()
        print(f"Foreground now: KLID={win_helper.klid_from_hkl(fg, ids) if fg else None}")


if __name__ == "__main__":
    main()
