"""The host's location: one place for every feature that needs it.

Daylight brightness (services/sunlight_helper.py) and regional flags
(services/regional_flags.py) both ask this module. The online lookup is here and
nowhere else, so its provider changes in one place; one setting,
``brightness_allow_online_location_lookup`` ("Online location lookup"), allows it.

Sources:

- the operating system's region (Windows: the user's geo setting, macOS: AppleLocale,
  Linux: the locale environment);
- the time zone, mapped to a country through the system's zone.tab;
  Europe/Simferopol also counts as Crimea (UA-43);
- with the setting on, an IP lookup over HTTPS from our own Cloudflare Worker
  (geo-lookup/, ``poly-geo``): the country and region, and the coordinates and time
  zone for the daylight brightness. A success is kept for a day; after a failure the
  lookup runs again at most once an hour.

A source that fails is unknown, never a guess. The time zone of the online lookup is
logged at INFO; the coordinates and the places only at DEBUG.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time

log = logging.getLogger("PolyHost")

IP_LOOKUP_URL = "https://poly-geo.polykybd.workers.dev/v1/geo"
# A success is reused this long; after a failure the lookup waits this long.
ONLINE_REFRESH_S = 24 * 3600
ONLINE_RETRY_S = 3600


def _user_agent() -> str:
    """Cloudflare answers Python's default User-Agent on workers.dev with 403."""
    from polyhost._version import __version__
    return f"polykybd-host/{__version__}"
_ZONE_SUBDIVISION = {"Europe/Simferopol": "UA-43"}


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


def online_record(response) -> dict | None:
    """A poly-geo answer ({lat, lon, timezone, countryCode, regionCode}, any of them
    null) as {lat, lon, timezone, country, region}, or None for anything else (a list,
    a field of the wrong type, no coordinates and no country). The ip-api.com shape
    (``status``, ``region``) still reads."""
    if not isinstance(response, dict) or response.get("status", "success") != "success":
        return None
    try:
        lat, lon = float(response["lat"]), float(response["lon"])
    except (KeyError, TypeError, ValueError):
        lat = lon = None          # the country still counts for the regional flags
    code, zone = response.get("countryCode"), response.get("timezone")
    region = response.get("regionCode", response.get("region"))
    country = _country(code) if isinstance(code, str) else None
    if lat is None and country is None:
        return None
    return {"lat": lat, "lon": lon, "timezone": zone if isinstance(zone, str) else None,
            "country": country,
            "region": region.strip().upper() or None if isinstance(region, str) else None}


def _place(rec: dict) -> tuple:
    return rec.get("country"), rec.get("region")


class LocationService:
    """The location sources. The OS region and the time zone are read on every call.
    The online lookup runs only while allowed: a success is reused for a day
    (ONLINE_REFRESH_S), and after a failure it runs again at most once an hour
    (ONLINE_RETRY_S). A failed refresh keeps the last known record."""

    def __init__(self, allow_online: bool = False, on_resolved=None, clock=time.monotonic):
        """``on_resolved``: called without arguments when the online lookup first
        succeeds, and again when a refresh changes the country or region (a feature
        that decided without that place can decide again).
        ``clock``: seconds, monotonic; tests pass their own."""
        self._allow = bool(allow_online)
        self._online = None
        self._online_at = None
        self._failed_at = None
        self._clock = clock
        self._lock = threading.Lock()
        self.on_resolved = on_resolved

    def allow_online(self, allow: bool) -> None:
        self._allow = bool(allow)

    @property
    def online_allowed(self) -> bool:
        return self._allow

    def online(self) -> dict | None:
        """The online record ({lat, lon, timezone, country, region}), or None when the
        lookup is off or failed."""
        if not self._allow:
            return None
        resolved = False
        with self._lock:
            now = self._clock()
            due = self._online is None or now - self._online_at >= ONLINE_REFRESH_S
            waiting = self._failed_at is not None and now - self._failed_at < ONLINE_RETRY_S
            if due and not waiting:
                fresh = self._lookup()
                if fresh is not None:
                    resolved = (self._online is None
                                or _place(self._online) != _place(fresh))
                    self._online, self._online_at, self._failed_at = fresh, now, None
                else:
                    self._failed_at = now
            rec = self._online
        if resolved and self.on_resolved is not None:
            try:
                self.on_resolved()
            except Exception as e:  # noqa: BLE001 - a listener must not break the lookup
                log.warning("Location listener failed (%s)", type(e).__name__)
        return rec

    def places(self) -> list[set[str] | None]:
        """Every source as a set of places ("TR", "UA-43"), None where unknown."""
        rec = self.online()
        ip = None
        if rec and rec.get("country"):
            c = rec["country"]
            region = rec.get("region")
            ip = {c, f"{c}-{region}"} if region and region.isalnum() else {c}
        return [os_region(), time_zone_places(), ip]

    @staticmethod
    def _lookup() -> dict | None:
        try:
            import requests
            data = requests.get(IP_LOOKUP_URL, timeout=5,
                                headers={"User-Agent": _user_agent()}).json()
            rec = online_record(data)
        except Exception as e:  # noqa: BLE001 - offline or a bad reply: unknown
            log.warning("Online location lookup failed (%s), maybe no internet connection.",
                        type(e).__name__)
            return None
        if rec is None:
            log.warning("Online location lookup gave no location")
            return None
        log.info("Location resolved (time zone %s)", rec.get("timezone") or "?")
        if rec["lat"] is not None:
            log.debug("Location lat %f lon %f", rec["lat"], rec["lon"])
        return rec
