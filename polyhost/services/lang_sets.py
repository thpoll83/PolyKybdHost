"""The language sets: which built-in languages a keyboard's LANG_SET_VERSION means.

res/lang_sets.json is a byte-identical copy of qmk_firmware
keyboards/polykybd/lang/lang_sets.json. The sets are append-only: set N is the codes of
sets 1..N concatenated, in the firmware's order. The keyboard reports its set version
and a CRC32 of its code list (cmd 53, protocol v46). When both match a set here, the
host uses this list and does not read it from the keyboard.
"""
import json
import logging
import os
import zlib

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "res", "lang_sets.json")

_cache = None


def load(path=None):
    """[(version, [code, ...]), ...] as stored, each list holding that set's additions."""
    with open(path or PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    sets = [(int(s["version"]), [str(c) for c in s["add"]]) for s in data["sets"]]
    for v, add in sets:
        for code in add:
            if len(code) != 4 or not code.isascii() or not code.isalpha():
                raise ValueError(f"set {v}: {code!r} is not a 4-letter ASCII code")
    # Each set pins the count and CRC32 of its codes (sets 1..N), written when it was
    # added; a set that no longer matches them was edited after publishing.
    for s in data["sets"]:
        codes = codes_of(sets, int(s["version"]))
        if s.get("count") != len(codes) or int(str(s.get("crc32")), 16) != crc32(codes):
            raise ValueError(f"set {s['version']} does not match its pinned count and crc32")
    return sets


def _sets():
    """The sets of res/lang_sets.json; none when the file is missing or broken, so
    every set reads as unknown and the host reads the list from the keyboard."""
    global _cache
    if _cache is None:
        try:
            _cache = load()
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as e:
            logging.getLogger("PolyHost").warning("Could not read %s: %s", PATH, e)
            _cache = []
    return _cache


def codes_of(sets, version):
    """Every code of set `version`, or None when this host does not have that set."""
    if not any(v == version for v, _add in sets):
        return None
    out = []
    for v, add in sets:
        if v > version:
            break
        out.extend(add)
    return out


def crc32(codes):
    """CRC-32 (zlib) over the codes as ASCII, back to back, as the firmware computes it."""
    return zlib.crc32("".join(codes).encode("ascii")) & 0xFFFFFFFF


def known_codes(version, crc, count, sets=None):
    """The built-in codes of set `version` when this host has the set and its count and
    CRC match the keyboard's; None otherwise (read the list from the keyboard)."""
    codes = codes_of(_sets() if sets is None else sets, version)
    if codes is None or len(codes) != count or crc32(codes) != crc:
        return None
    return codes


def newest_version(sets=None):
    sets = _sets() if sets is None else sets
    return sets[-1][0] if sets else 0
