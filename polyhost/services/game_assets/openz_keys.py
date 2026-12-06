"""The player's OpenZ key bindings, from Unity's PlayerPrefs.

OpenZ (github.com/playopenz/OpenZ, GPL-3.0) is a Unity game. Its rebindable
keys are the table ``Defs`` in ``Scripts/View/OzBindings.cs`` (commit a1ef1af,
version 1.5): one key per ``OzAction``. A changed key is saved as the integer
PlayerPrefs entry ``oz_key_<OzAction>``, whose value is the Unity Input System
``Key`` number; a key set back to its default deletes the entry. The game reads
an entry only when it is above 0 and not a reserved key (``Reserved``), else it
uses the default. The four "Ctrl" actions (all robots, all vehicles, all guns,
all units) keep Ctrl: only the key changes.

Unity keeps PlayerPrefs for company "OpenZ", product "OpenZ" in:

- Windows: the registry, ``HKCU\\Software\\OpenZ\\OpenZ``, a DWORD value
  ``oz_key_<OzAction>_h<hash>`` per entry;
- Linux: ``~/.config/unity3d/OpenZ/OpenZ/prefs``, XML lines
  ``<pref name="oz_key_<OzAction>" type="int">32</pref>``;
- macOS: ``~/Library/Preferences/com.OpenZ.OpenZ.plist``, named after the
  bundle id that ``Editor/OpenZMacExperimentalBuild.cs`` sets (``MacBundleId``).

``snapshot()`` reads the entries on this platform into one JSON text, so the
build hashes and parses the same bytes. The table names every action, so the
result is complete (``BINDINGS_COMPLETE``): an action with no entry has its
default key. Not checked on an install. Nothing read here leaves the machine.

The overlay spec names this source with ``bindings: openz`` in its
``game_assets:`` block.
"""
from __future__ import annotations

import json
import os
import plistlib
import re
import sys
import xml.parsers.expat
from pathlib import Path

BINDINGS_COMPLETE = True
MAX_FILE = 1024 * 1024          # the largest prefs file read; OpenZ's is a few KB
MAX_VALUES = 10000              # the most registry values looked at
COMPANY = PRODUCT = "OpenZ"
BUNDLE_ID = "com.OpenZ.OpenZ"     # the macOS build's bundle id: the name of its prefs plist
PREFIX = "oz_key_"

# Unity Input System `Key` numbers (Keyboard.cs, enum Key) of the keys that
# have a keycap cell, in the overlay generator's spelling.
KEYS = {1: "SPACE", 2: "ENTER", 3: "TAB", 4: "GRAVE", 5: "QUOTE", 6: "SEMICOLON", 7: "COMMA",
        8: "DOT", 9: "SLASH", 10: "BACKSLASH", 11: "LBRACKET", 12: "RBRACKET", 13: "MINUS",
        14: "EQUAL", 65: "BSPC", 66: "PGDN", 67: "PGUP", 68: "HOME", 69: "END", 70: "INSERT",
        71: "DELETE", 72: "CAPS", 73: "NUMLOCK", 74: "PRTSC", 75: "SCROLLLOCK", 76: "PAUSE",
        61: "LEFT", 62: "RIGHT", 63: "UP", 64: "DOWN", 60: "ESCAPE"}
KEYS.update({15 + i: chr(0x41 + i) for i in range(26)})            # A = 15 .. Z = 40
KEYS.update({41 + i: str(i + 1) for i in range(9)} | {50: "0"})    # Digit1 = 41 .. Digit9, Digit0 = 50
KEYS.update({94 + i: f"F{i + 1}" for i in range(12)})             # F1 = 94 .. F12 = 105
LAST_KEY = 126                  # MediaForward, the highest Key number; above it the game uses the default

# OzBindings.Reserved: keys the game refuses (a saved one falls back to the default).
RESERVED = {0, 60, *range(51, 60), 61, 62, 63, 64, 74, 13, 14, 80, 81,
            99, 100, 101, 102, 104, 105, *range(41, 51), 111}

# Defs, in OzAction order: (action, default key name, Ctrl held).
DEFS = [
    ("NextRobot", "R", False), ("NextVehicle", "V", False), ("NextGun", "G", False),
    ("AllRobots", "R", True), ("AllVehicles", "V", True), ("AllCannons", "C", True),
    ("AllUnits", "A", True), ("NearestOnly", "Z", False),
    ("ScrollUp", "W", False), ("ScrollDown", "S", False), ("ScrollLeft", "A", False),
    ("ScrollRight", "D", False), ("FactoryList", "B", False), ("PlaceCannon", "C", False),
    ("ExitCrew", "E", False), ("LastMessage", "SPACE", False), ("HideHud", "F10", False),
    ("MinimalUi", "U", False), ("RepairVehicles", "R", False), ("Patrol", "Q", False),
    ("StopUnits", "X", False), ("HoldPosition", "H", False), ("HelpOverlay", "F1", False),
    ("ArrangeHud", "F2", False),
]

_XML_PREF = re.compile(r'<pref name="(oz_key_[A-Za-z]+)" type="int">(-?\d+)</pref>')
_REG_NAME = re.compile(r"^(oz_key_[A-Za-z]+)_h\d+$")


def prefs_files() -> list[Path]:
    """The PlayerPrefs file of this platform (none on Windows)."""
    home = Path.home()
    if sys.platform == "darwin":
        return [home / "Library" / "Preferences" / f"{BUNDLE_ID}.plist"]
    if sys.platform == "win32":
        return []
    roots = [Path(os.environ["XDG_CONFIG_HOME"])] if os.environ.get("XDG_CONFIG_HOME") else []
    roots.append(home / ".config")
    return list(dict.fromkeys(r / "unity3d" / COMPANY / PRODUCT / "prefs" for r in roots))


def _read(path: Path) -> bytes:
    with open(path, "rb") as f:
        data = f.read(MAX_FILE + 1)     # bounded, also if the file grows meanwhile
    if len(data) > MAX_FILE:
        raise ValueError(f"{path.name} is larger than this reader opens")
    return data


def parse_xml(data: bytes) -> dict:
    """{entry: value} of the ``oz_key_`` integers in a Linux prefs file."""
    return {m.group(1): int(m.group(2)) for m in _XML_PREF.finditer(data.decode("utf-8", errors="replace"))}


def parse_plist(data: bytes) -> dict:
    """{entry: value} of the ``oz_key_`` integers in a macOS prefs plist."""
    try:
        prefs = plistlib.loads(data)
    except (plistlib.InvalidFileException, ValueError, OverflowError, xml.parsers.expat.ExpatError) as e:
        raise ValueError(f"the prefs plist does not parse: {e}") from e
    if not isinstance(prefs, dict):
        raise ValueError("the prefs plist is not a dictionary")
    return {k: v for k, v in prefs.items()
            if isinstance(k, str) and k.startswith(PREFIX) and type(v) is int}


def read_registry() -> dict | None:
    """{entry: value} of the ``oz_key_`` DWORDs under HKCU\\Software\\OpenZ\\OpenZ,
    or None without that key; ValueError for a key with more than MAX_VALUES
    values (an entry past the limit would read as the default key)."""
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\{COMPANY}\{PRODUCT}")
    except OSError:
        return None
    out = {}
    with key:
        for i in range(MAX_VALUES + 1):
            try:
                name, value, kind = winreg.EnumValue(key, i)
            except OSError:
                break       # no more values
            if i == MAX_VALUES:
                raise ValueError("the OpenZ PlayerPrefs hold more values than this reader reads")
            m = _REG_NAME.match(name)
            if m and kind == winreg.REG_DWORD:
                out[m.group(1)] = value
    return out


def snapshot() -> bytes | None:
    """The saved ``oz_key_`` entries of this platform as JSON text, or None
    when the game has saved no PlayerPrefs."""
    if sys.platform == "win32":
        prefs = read_registry()
    else:
        path = next((p for p in prefs_files() if p.is_file()), None)
        if path is None:
            return None
        data = _read(path)
        prefs = parse_plist(data) if sys.platform == "darwin" else parse_xml(data)
    if prefs is None:
        return None
    return json.dumps(prefs, sort_keys=True).encode()


def key_of(value, default: str) -> str | None:
    """The key the game uses for a saved value (``OzBindings.Load``): the
    value when it is a Key number above 0 that is not reserved, else the
    default. None for a key with no keycap cell."""
    if type(value) is int and 0 < value <= LAST_KEY and value not in RESERVED:
        return KEYS.get(value)
    return default


def resolve(prefs: dict) -> dict:
    """{action: key name or None} as the game loads `prefs`: each saved key,
    else the default. A map saved before the gun key became C keeps it on P
    when a plain action was moved onto C (``Load``)."""
    keys = {a: key_of(prefs[PREFIX + a], d) if PREFIX + a in prefs else d for a, d, _ in DEFS}
    if PREFIX + "PlaceCannon" not in prefs and any(
            a != "PlaceCannon" and not ctrl and keys[a] == "C" and d != "C" for a, d, ctrl in DEFS):
        keys["PlaceCannon"] = "P"
    return keys


def bindings(path, data: bytes | None = None) -> dict | None:
    """{action: [token]} for every action, from `data` (``snapshot()``'s
    JSON); None without data. A key with no keycap cell gives []."""
    if data is None:
        return None
    if len(data) > MAX_FILE:
        raise ValueError("the OpenZ key bindings are larger than this reader opens")
    try:
        prefs = json.loads(data)
    except json.JSONDecodeError as e:
        raise ValueError(f"the OpenZ key bindings do not parse: {e}") from e
    if not isinstance(prefs, dict):
        raise ValueError("the OpenZ key bindings are not a dictionary")
    ctrl = {a: c for a, _, c in DEFS}
    return {a: [f"CTRL+{k}" if ctrl[a] else k] if k else [] for a, k in resolve(prefs).items()}
