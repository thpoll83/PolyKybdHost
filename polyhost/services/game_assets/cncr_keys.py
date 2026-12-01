"""The player's C&C Remastered Collection key bindings for Tiberian Dawn, from
``Player_TD_settings_<n>.bin``.

The client saves its options for Tiberian Dawn to ``Player_TD_settings_1.bin``.
With Steam Cloud on (Steam's default) the file is in
``<Steam>/userdata/<account>/1213210/remote/``; a user found it there. Without
the cloud it is said to be in ``Documents/CnCRemastered``, which was not seen.

The file is a 36-byte header that starts with ``CH``, then one zlib stream.
Each key binding the player changed is a block of four fields, each an id
byte, a length byte (4) and a little-endian 32-bit value:

- id 0: 0x73F64985, the same in every binding block;
- id 1: the modifiers, bit 2 Ctrl and bit 4 Alt;
- id 2: the Windows virtual-key code;
- id 3: the game command, a number the client registers under its name
  (``COMMAND_CNC_SCATTER`` is 4102). ``cncr_commands.json`` next to this
  module has the names and numbers, read from ClientG.exe by
  ``res/overlay_sources/cnc_remastered/command_table.py``.

Only changed bindings are written (a file with the default keys has no
block), so a command missing from the file keeps its default key
(``BINDINGS_COMPLETE``). The Shift bit is not known: a binding with any
modifier bit other than Ctrl and Alt is left out, and its command keeps its
default key. Format from three of a user's files (the defaults, and Classic
graphics on Alt+', Scatter on ' and Toggle sidebar on Ctrl+', 2026-11-15).
Red Alert writes ``Player_RA_settings_<n>.bin``, probably in the same format;
no file was seen, so this source reads only Tiberian Dawn.

The overlay spec names this source with ``bindings: cncr`` in its
``game_assets:`` block.
"""
from __future__ import annotations

import json
import re
import struct
import sys
import zlib
from pathlib import Path

from polyhost.services.game_assets import key_files
# Windows virtual-key codes of the keys that have a keycap cell, in the
# overlay generator's spelling (the same table as Path of Exile's).
from polyhost.services.game_assets.poe_keys import VK

BINDINGS_COMPLETE = False
MAX_FILE = 1024 * 1024          # the largest file read; a settings file is about 2 KB
MAX_DATA = 4 * 1024 * 1024      # the most data unpacked from it
HEADER = 36                     # bytes before the zlib stream

STEAM_APP = 1213210
PATTERN = "Player_TD_settings_*.bin"
COMMANDS = Path(__file__).with_name("cncr_commands.json")
CACHE_FILES = (COMMANDS,)       # a new table in a release rebuilds the copy (build.bindings_source)

MODIFIERS = {0: (), 2: ("CTRL",), 4: ("ALT",), 6: ("ALT", "CTRL")}

# One binding block: fields 0 to 3 in this order, each `id 04 value`.
_BLOCK = re.compile(rb"\x00\x04\x85\x49\xf6\x73\x01\x04(.{4})\x02\x04(.{4})\x03\x04(.{4})", re.S)


def _steam_roots() -> list[Path]:
    """Steam's own folders: the one in the registry on Windows, then the usual
    places on every platform."""
    from polyhost.services.game_assets.westwood_td.reader import _steam_roots as usual
    roots = []
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                roots.append(Path(winreg.QueryValueEx(key, "SteamPath")[0]))
        except OSError:
            # No Steam registry key or value: the usual folders below are still searched.
            pass
    return roots + usual()


def candidates() -> list[Path]:
    """Every Tiberian Dawn settings file in Steam's cloud folders and in
    Documents/CnCRemastered (one folder below too)."""
    paths = []
    for root in _steam_roots():
        paths += (root / "userdata").glob(f"*/{STEAM_APP}/remote/{PATTERN}")
    for docs in key_files.documents_dirs(STEAM_APP):
        folder = docs / "CnCRemastered"
        paths += folder.glob(PATTERN)
        paths += folder.glob(f"*/{PATTERN}")
    return paths


def find() -> Path | None:
    """The settings file changed last, or None."""
    return key_files.newest(candidates())


def commands() -> dict:
    """{command number: name} from cncr_commands.json."""
    return {number: name for name, number in json.loads(COMMANDS.read_text(encoding="utf-8")).items()}


def unpack(data: bytes) -> bytes:
    """The data of a settings file; ValueError for another file or one that
    unpacks to more than MAX_DATA."""
    if len(data) <= HEADER or not data.startswith(b"CH"):
        raise ValueError("not a C&C Remastered settings file")
    stream = zlib.decompressobj()
    try:
        out = stream.decompress(data[HEADER:], MAX_DATA)
    except zlib.error as e:
        raise ValueError(f"the settings data does not unpack: {e}") from e
    if stream.unconsumed_tail:
        raise ValueError("the settings data unpacks to more than this reader reads")
    if not stream.eof:
        raise ValueError("the settings data ends before its zlib stream does")
    return out


def token(mods: int, vk: int) -> str | None:
    """``(4, 0xDE)`` -> ``"ALT+QUOTE"``; None for a key with no keycap cell."""
    key = VK.get(vk)
    return None if key is None else "+".join(MODIFIERS[mods] + (key,))


def parse(raw: bytes, names: dict) -> dict:
    """{command name: [token, ...]} from unpacked settings data. A command
    whose number `names` does not know, or whose modifiers are not known, is
    left out; a key with no keycap cell gives []."""
    out: dict = {}
    for m in _BLOCK.finditer(raw):
        mods, vk, number = (struct.unpack("<I", g)[0] for g in m.groups())
        name = names.get(number)
        if name is None or mods not in MODIFIERS:
            continue
        keys = out.setdefault(name, [])
        t = token(mods, vk)
        if t is not None and t not in keys:
            keys.append(t)
    return out


def bindings(path, data: bytes | None = None) -> dict | None:
    """The player's changed key bindings from `path`, or None without a file.
    `data` is the file's content when the caller has read it already
    (``build.bindings_source`` hashes and parses one read)."""
    if path is None:
        return None
    path = Path(path)
    if data is None:
        with open(path, "rb") as f:
            data = f.read(MAX_FILE + 1)     # bounded, also if the file grows meanwhile
    if len(data) > MAX_FILE:
        raise ValueError(f"{path.name} is larger than this reader opens")
    return parse(unpack(data), commands())
