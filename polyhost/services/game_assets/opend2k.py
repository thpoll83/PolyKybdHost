"""Where OpenD2K keeps its settings and the Dune 2000 game data it plays.

OpenD2K (github.com/OpenD2K/opend2k, GPL-3.0-or-later) rebuilds Dune 2000 and
plays the original game data. From its source at tag v0.0.4:

- settings.ini is in SDL's pref folder for ("OpenD2K", "Dune 2000")
  (``src/platform/user_data.hpp`` ``prefPath``): ``%APPDATA%\\OpenD2K\\Dune
  2000`` on Windows, ``~/Library/Application Support/OpenD2K/Dune 2000`` on
  macOS and ``$XDG_DATA_HOME/OpenD2K/Dune 2000`` (``~/.local/share``) on
  Linux. A portable build keeps it in ``UserData`` or ``OpenD2K Data`` next to
  the executable.
- ``dataDir=`` in settings.ini is the game data folder the player chose
  (``settings.cpp``); a path in a portable build starts with ``@portable/``.
- The built-in installer unpacks the Gruntmods Edition or a CD to
  ``<pref>/GameData/<installer name>/Dune 2000/data``
  (``installer_import.hpp``).
- A data folder holds DATA.R16 and ``bin/PALETTE.BIN`` (``game_data.cpp``);
  ``normalizeDataDir`` also accepts its parent as ``data``, ``Dune 2000/data``
  and ``game/Dune 2000/data`` (``data_dir.cpp``).
- ``controls=modern`` or ``controls=original`` is the control scheme.

Not checked on an install. Nothing read here leaves the machine.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ORG, APP = "OpenD2K", "Dune 2000"
SETTINGS = "settings.ini"
MAX_SETTINGS = 256 * 1024        # the largest settings.ini read; a full one is about 6 KB
DATA_SUBDIRS = ("data", "Dune 2000/data", "game/Dune 2000/data", "Dune2000/data")


def pref_dirs(hint=None) -> list[Path]:
    """The folders that may hold settings.ini: the running game's portable
    folders first (`hint` is the folder of its executable), then the system
    one of this platform."""
    out = []
    if hint:
        out += [Path(hint) / "UserData", Path(hint) / "OpenD2K Data"]
    home = Path.home()
    if sys.platform == "win32":
        if os.environ.get("APPDATA"):
            out.append(Path(os.environ["APPDATA"]) / ORG / APP)
    elif sys.platform == "darwin":
        out.append(home / "Library" / "Application Support" / ORG / APP)
    else:
        data = Path(os.environ["XDG_DATA_HOME"]) if os.environ.get("XDG_DATA_HOME") else home / ".local" / "share"
        out.append(data / ORG / APP)
    return out


def settings_file(hint=None) -> Path | None:
    """The settings.ini the game uses, or None."""
    return next((d / SETTINGS for d in pref_dirs(hint) if (d / SETTINGS).is_file()), None)


def read_settings(path) -> dict:
    """{key: value} of a settings.ini; ValueError for a file larger than
    MAX_SETTINGS. The file is ``key=value`` lines."""
    with open(path, "rb") as f:
        data = f.read(MAX_SETTINGS + 1)
    if len(data) > MAX_SETTINGS:
        raise ValueError(f"{Path(path).name} is larger than this reader opens")
    return parse_settings(data)


def parse_settings(data: bytes) -> dict:
    out = {}
    for line in data.decode("utf-8", errors="replace").lstrip("﻿").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.lstrip().startswith(("#", ";", "[")):
            out[key.strip()] = value.strip()
    return out


def _child(d: Path, name: str) -> Path | None:
    """The entry `name` of `d`, matched without regard to case."""
    try:
        return next((d / n for n in os.listdir(d) if n.lower() == name.lower()), None)
    except OSError:
        return None


def _below(d: Path, sub: str) -> Path | None:
    for part in Path(sub).parts:
        d = _child(d, part)
        if d is None:
            return None
    return d


def data_dirs(hint=None) -> list[Path]:
    """Folders that may hold the game data OpenD2K plays, in its own order:
    the folder in settings.ini, next to the running game, then every copy
    its installer unpacked."""
    out = []
    try:
        chosen = settings_file(hint)
        value = read_settings(chosen).get("dataDir", "") if chosen else ""
    except (OSError, ValueError):
        value = ""
    if value and not value.startswith("@portable/"):
        out.append(Path(value).expanduser())
    roots = [Path(hint), Path(hint) / "portable"] if hint else []
    for root in roots:
        out += [p for p in (_below(root, s) for s in DATA_SUBDIRS) if p is not None]
    for pref in pref_dirs(hint):
        game_data = _child(pref, "GameData")
        try:
            installs = sorted(p for p in game_data.iterdir() if p.is_dir()) if game_data else []
        except OSError:
            installs = []
        out += [p for p in (_below(i, "Dune 2000/data") for i in installs) if p is not None]
    seen, unique = set(), []
    for d in out:
        if d not in seen:
            seen.add(d)
            unique.append(d)
    return unique
