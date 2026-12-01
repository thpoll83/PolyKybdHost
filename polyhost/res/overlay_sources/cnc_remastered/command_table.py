"""Write cncr_commands.json: the game command names and numbers of the C&C
Remastered Collection client, read from its ClientG.exe.

The player's key bindings in Player_TD_settings_<n>.bin name each command by
number (``game_assets/cncr_keys.py``); the overlay spec names it by the game's
name. ClientG.exe (32-bit) registers every command in one function, one block
per command:

    push <address of "COMMAND_CNC_SCATTER">
    ...
    push 0                     ; sometimes followed by one lea
    push 0x1006                ; the command number
    ...
    call <register>

This script finds each push of a ``COMMAND_*`` name and the first
``push 0`` / ``push <number>`` pair after it. Only the names and numbers are
written; nothing else of the game is kept.

    python command_table.py <path to ClientG.exe> [output .json]

Run on the Steam build of 2025-10-25 (ClientG.exe sha256 d405ed389548be51...):
657 commands, no number twice, the 50 ``COMMAND_CNC_*`` commands 4096 to 4145.
Checked against a user's settings file (Scatter 4102, Classic graphics 4100,
Toggle sidebar 4113) and the client's Input_Log (COMMAND_MOUSE_PRIMARY_DOWN
3072, COMMAND_DISMISS_DIALOG 2613).
"""
from __future__ import annotations

import json
import re
import struct
import sys
from pathlib import Path

PUSH = re.compile(rb"(?=\x68(.{4}))", re.S)                       # push imm32, overlapping
NUMBER = re.compile(rb"\x6a\x00(?:\x8d[\x85\x8d].{4})?\x68(.{4})", re.S)
NAME = re.compile(rb"COMMAND_[A-Z0-9_]+")
WINDOW = 48                     # bytes after the name push searched for the number
# Next to the reader, not here: an installed app keeps only the .yaml specs of
# this folder (BUILD_ONLY_DIRS in polyhost/services/updater.py).
DEFAULT_OUT = Path(__file__).resolve().parents[3] / "services" / "game_assets" / "cncr_commands.json"


def sections(data: bytes):
    """[(virtual address, size, file offset)] and the image base of a 32-bit PE."""
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    count = struct.unpack_from("<H", data, pe + 6)[0]
    optional = struct.unpack_from("<H", data, pe + 20)[0]
    if struct.unpack_from("<H", data, pe + 24)[0] != 0x10B:
        raise ValueError("not a 32-bit PE file")
    base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
    first = pe + 24 + optional
    out = []
    for i in range(count):
        _, _, va, size, raw = struct.unpack_from("<8sIIII", data, first + 40 * i)
        out.append((base + va, size, raw))
    return out


def table(data: bytes) -> dict:
    """{name: number} of the commands ClientG.exe registers."""
    secs = sections(data)

    def string_at(address):
        for va, size, raw in secs:
            if va <= address < va + size:
                start = raw + address - va
                end = data.find(b"\0", start, start + 128)
                m = NAME.fullmatch(data[start:end]) if end > start else None
                return m.group().decode() if m else None
        return None

    out: dict = {}
    for m in PUSH.finditer(data):
        name = string_at(struct.unpack("<I", m.group(1))[0])
        if name is None:
            continue
        n = NUMBER.search(data, m.start() + 5, m.start() + 5 + WINDOW)
        if n is None:
            continue
        number = struct.unpack("<I", n.group(1))[0]
        if number < 0x10000:
            if out.setdefault(name, number) != number:
                raise ValueError(f"{name} is registered as {out[name]} and {number}")
    return out


def main(argv) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    found = table(Path(argv[1]).read_bytes())
    numbers = list(found.values())
    if len(numbers) != len(set(numbers)):
        raise SystemExit("two commands have the same number")
    out = Path(argv[2]) if len(argv) > 2 else DEFAULT_OUT
    out.write_text(json.dumps(dict(sorted(found.items())), indent=1) + "\n", encoding="utf-8")
    print(f"{len(found)} commands -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
