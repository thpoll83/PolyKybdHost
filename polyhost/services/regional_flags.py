"""Regional flags on the language keys (cmd 54, firmware protocol v50).

The firmware's lang/regional_flags.yaml is copied into res/fontpack/lang_flags.json
("regional"). Each regional flag has a bit in a 64-bit mask; a set bit makes the
keyboard draw the regional flag on its languages' keys instead of the national flag.

This module decides the mask. A flag with an empty block list is shown everywhere. A
flag with a block list is shown only when at least one location source is known and
no known source names a blocked place. The sources are:

- the operating system's region (Windows: the user's geo setting, macOS: AppleLocale,
  Linux: the locale environment);
- the time zone, mapped to a country through the system's zone.tab;
  Europe/Simferopol also counts as Crimea (UA-43);
- with the user's consent only, an IP lookup (ip-api.com), the same request the
  daylight brightness makes.

A source that fails is unknown, never "allowed".
"""
from __future__ import annotations

import functools
import json
import logging
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("PolyHost")

_FLAGS_JSON = Path(__file__).resolve().parent.parent / "res" / "fontpack" / "lang_flags.json"
MASK_BITS = 64
IP_LOOKUP_URL = "http://ip-api.com/json/?fields=status,countryCode,region"
# Time zones that name a disputed place more exactly than their country.
_ZONE_SUBDIVISION = {"Europe/Simferopol": "UA-43"}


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
    """The mask for the known location sources (None or an empty set: unknown)."""
    if not enabled:
        return 0
    known = [s for s in sources if s]
    mask = 0
    for f in all_flags:
        if not f.block:
            mask |= 1 << f.bit
        elif known and not any(is_blocked(s, f.block) for s in known):
            mask |= 1 << f.bit
    return mask


def regional_flag_for(lang: str, mask: int, all_flags: list[RegionalFlag] | None = None):
    """The regional flag lang ("ca-ES" or "caES") shows under `mask`, or None."""
    code = lang if "-" in lang else f"{lang[:2]}-{lang[2:]}"
    for f in flags() if all_flags is None else all_flags:
        if code in f.langs and (mask >> f.bit) & 1:
            return f
    return None


def tray_flag(lang: str, enabled: bool = True, record: dict | None = None):
    """What the tray shows for a 4-char language code, without a location: the
    regional flag when the setting is on and the flag has no block list, else the
    language's default flag. Returns ("icon", "<file stem in res/flags>"),
    ("country", "CC"), or None for the usual home-country flag."""
    record = load() if record is None else record
    code = f"{lang[:2]}-{lang[2:]}"
    if enabled:
        for f in record.get("flags") or ():
            if code in f["langs"] and not f.get("block"):
                fid, glyph_src = f["id"], _glyph_source(f["id"])
                if glyph_src is None:
                    return "icon", f"regional-{fid}"
                return glyph_src
    default = (record.get("defaults") or {}).get(code)
    return ("country", default) if default else None


# Regional flags that reuse a glyph (lang/regional_flags.yaml "glyph:") and the icon
# the tray shows for them.
_GLYPH_ICONS = {"kanak": ("country", "NC"), "taiwan": ("country", "TW"),
                "amazigh": ("icon", "custom-amazigh")}


def _glyph_source(fid: str):
    return _GLYPH_ICONS.get(fid)


# ---- location sources --------------------------------------------------------------

def _country(code: str | None) -> str | None:
    code = (code or "").strip().upper()
    return code if len(code) == 2 and code.isalpha() else None


def _region_of_locale(tag: str | None) -> str | None:
    """'de_AT.UTF-8' or 'en-AT' -> 'AT'."""
    if not tag:
        return None
    tag = tag.split(".", 1)[0].split("@", 1)[0].replace("-", "_")
    parts = tag.split("_")
    return _country(parts[-1]) if len(parts) >= 2 else None


def os_region() -> set[str] | None:
    """The operating system's region setting as {country}, or None."""
    try:
        if sys.platform == "win32":
            import ctypes
            buf = ctypes.create_unicode_buffer(16)
            if ctypes.windll.kernel32.GetUserDefaultGeoName(buf, 16):
                c = _country(buf.value)
                return {c} if c else None
            return None
        if sys.platform == "darwin":
            out = subprocess.run(["defaults", "read", "-g", "AppleLocale"],
                                 capture_output=True, text=True, timeout=3)
            c = _region_of_locale(out.stdout.strip())
            return {c} if c else None
        for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
            c = _region_of_locale(os.environ.get(var))
            if c:
                return {c}
    except Exception as e:      # a missing API or tool means "unknown"
        log.debug("Regional flags: no OS region (%s)", e)
    return None


def _zone_name() -> str | None:
    tz = os.environ.get("TZ", "").lstrip(":")
    if "/" in tz and not tz.startswith("/"):
        return tz
    try:
        target = os.path.realpath("/etc/localtime")
    except OSError:
        return None
    marker = "zoneinfo/"
    return target.split(marker, 1)[1] if marker in target else None


def _zone_countries(path: str = "/usr/share/zoneinfo/zone.tab") -> dict[str, str]:
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#"):
                    continue
                cols = line.rstrip("\n").split("\t")
                if len(cols) >= 3:
                    out[cols[2]] = cols[0]
    except OSError:
        # No zone.tab (Windows, a minimal system): the time zone gives no country.
        return {}
    return out


def time_zone_places(zone: str | None = None, zone_tab: str = "/usr/share/zoneinfo/zone.tab"
                     ) -> set[str] | None:
    """The country (and a disputed subdivision) of the local time zone, or None.
    Windows time zone names are not IANA names, so Windows has none here."""
    zone = zone or _zone_name()
    if not zone:
        return None
    places = set()
    country = _country(_zone_countries(zone_tab).get(zone))
    if country:
        places.add(country)
    if zone in _ZONE_SUBDIVISION:
        places.add(_ZONE_SUBDIVISION[zone])
    return places or None


def ip_places(response: dict | None) -> set[str] | None:
    """An ip-api.com response as {country, country-region}, or None."""
    if not response or response.get("status") != "success":
        return None
    c = _country(response.get("countryCode"))
    if not c:
        return None
    region = str(response.get("region") or "").strip().upper()
    return {c, f"{c}-{region}"} if region.isalnum() else {c}


class RegionalLocation:
    """The location sources, read once per run (the IP lookup only with consent)."""

    def __init__(self):
        self._os = None
        self._zone = None
        self._ip = None
        self._read = False
        self._ip_done = False

    def sources(self, allow_ip_lookup: bool) -> list[set[str] | None]:
        if not self._read:
            self._os, self._zone, self._read = os_region(), time_zone_places(), True
        if allow_ip_lookup and not self._ip_done:
            self._ip, self._ip_done = self._lookup(), True
        return [self._os, self._zone, self._ip if allow_ip_lookup else None]

    @staticmethod
    def _lookup() -> set[str] | None:
        try:
            import requests
            resp = requests.get(IP_LOOKUP_URL, timeout=5)
            places = ip_places(resp.json())
            log.info("Regional flags: IP lookup %s", "answered" if places else "gave no country")
            return places
        except Exception as e:
            log.warning("Regional flags: IP lookup failed (%s)", type(e).__name__)
            return None
