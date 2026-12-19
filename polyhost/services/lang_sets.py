"""The language sets: which built-in languages a keyboard's LANG_SET_VERSION means.

res/lang_sets.json is a byte-identical copy of qmk_firmware
keyboards/polykybd/lang/lang_sets.json. The sets are append-only: set N is the codes of
sets 1..N concatenated, in the firmware's order. The keyboard reports its set version
and a CRC32 of its code list (cmd 53, protocol v46). When both match a set here, the
host uses this list and does not read it from the keyboard.
"""
import json
import os
import zlib

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "res", "lang_sets.json")

_cache = None


def load(path=PATH):
    """[(version, [code, ...]), ...] as stored, each list holding that set's additions."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    return [(int(s["version"]), [str(c) for c in s["add"]]) for s in data["sets"]]


def _sets():
    global _cache
    if _cache is None:
        _cache = load()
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
