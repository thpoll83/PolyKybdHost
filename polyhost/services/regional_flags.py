"""Regional flags on the language keys (cmd 54, firmware protocol v50).

The firmware's lang/regional_flags.yaml is copied into res/fontpack/lang_flags.json
("regional"). Each regional flag has a bit in a 64-bit mask; a set bit makes the
keyboard draw the regional flag on its languages' keys instead of the national flag.

This module decides the mask from the location sources of
services/location_service.py. Without any known source no regional flag is shown. A
flag with an empty block list is shown wherever the location is known; a flag with a
block list only where no known source names a blocked place.
"""
from __future__ import annotations

import functools
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("PolyHost")

_FLAGS_JSON = Path(__file__).resolve().parent.parent / "res" / "fontpack" / "lang_flags.json"
MASK_BITS = 64


@dataclass(frozen=True)
class RegionalFlag:
    id: str
    bit: int
    glyph: int
    langs: tuple[str, ...]
    block: frozenset[str] = field(default_factory=frozenset)


def load(path: Path = _FLAGS_JSON) -> dict:
    """The "regional" record of lang_flags.json, or an empty record. The shipped file
    is read once."""
    if path == _FLAGS_JSON:
        return _load_shipped()
    return _read(path)


@functools.lru_cache(maxsize=1)
def _load_shipped() -> dict:
    return _read(_FLAGS_JSON)


def _read(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("regional") or {}
    except (OSError, ValueError):
        log.warning("Regional flags: %s is unreadable", path)
        return {}


def flags(record: dict | None = None) -> list[RegionalFlag]:
    record = load() if record is None else record
    return [RegionalFlag(f["id"], int(f["bit"]), int(f["glyph"]), tuple(f["langs"]),
                         frozenset(f.get("block") or ()))
            for f in record.get("flags") or ()
            if 0 <= int(f["bit"]) < MASK_BITS]


def is_blocked(places: set[str], block: frozenset[str]) -> bool:
    """Whether a set of places ("TR", "UA-43") hits a block list. A subdivision is
    also its country: "UA-43" is blocked by "UA"."""
    for p in places:
        if p in block or p.split("-", 1)[0] in block:
            return True
    return False


def compute_mask(all_flags: list[RegionalFlag], sources: list[set[str] | None],
                 enabled: bool = True) -> int:
    """The mask for the location sources (None or an empty set: unknown). Without a
    known source: 0, national flags only."""
    known = [s for s in sources if s]
    if not enabled or not known:
        return 0
    mask = 0
    for f in all_flags:
        if not any(is_blocked(s, f.block) for s in known):
            mask |= 1 << f.bit
    return mask


def regional_flag_for(lang: str, mask: int, all_flags: list[RegionalFlag] | None = None):
    """The regional flag lang ("ca-ES" or "caES") shows under `mask`, or None."""
    code = lang if "-" in lang else f"{lang[:2]}-{lang[2:]}"
    for f in flags() if all_flags is None else all_flags:
        if code in f.langs and (mask >> f.bit) & 1:
            return f
    return None


def tray_flag(lang: str, record: dict | None = None):
    """The country flag the tray shows for a 4-char language code when it is not the
    code's own: the "defaults" of lang_flags.json (fr-NC shows France), else None. A
    regional flag in the tray comes from services/flag_icons, by the confirmed mask."""
    record = load() if record is None else record
    default = (record.get("defaults") or {}).get(f"{lang[:2]}-{lang[2:]}")
    return ("country", default) if default else None
