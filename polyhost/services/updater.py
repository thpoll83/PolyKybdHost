"""GitHub-backed auto-updater for PolyKybdHost.

Polls the GitHub releases API for a newer version, downloads the auto-generated
source tarball, copies the files over the install directory, and triggers an
in-process restart. Designed for source-from-checkout installs on Win/Mac/Linux.
"""
import ast
import gzip
import hashlib
import http.client
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zlib
from collections import namedtuple
from pathlib import Path
from typing import Optional, Union

import platformdirs
import requests
from packaging.version import InvalidVersion, Version

import polyhost
from polyhost._version import __version__
from polyhost.services import build_info
# The one place the 64-byte Ed25519 signature length is defined. hid_fw_up is
# stdlib-only (no hid, no Qt), so importing it here costs nothing and keeps the
# downloader's length check from drifting out of step with the sender's.
from polyhost.device.hid_fw_up import FW_SIG_LEN
from polyhost.i18n import M_

# Progress and failure text the tray shows. English here (log, polyctl, the
# daemon -> GUI events); the dialogs translate it with i18n.translate_message().
# Module constants on purpose, see M_().
MSG_PREFLIGHT_FAILED = M_("Preflight failed: {details}")
MSG_PREFLIGHT_WARNING = M_("Warning — {name}: {detail}")
MSG_INSTALL_DIR_NOT_WRITABLE = M_("Install dir not writable: {error}")
MSG_NO_TEMP_DIR = M_("Could not create a temp directory for the update: {error}")
MSG_STARTING_DOWNLOAD = M_("Starting download...")
MSG_DOWNLOADING_VERSION = M_("Downloading v{version}...")
MSG_APPLYING_UPDATE = M_("Applying update...")
MSG_CONNECTING = M_("Connecting…")
MSG_DOWNLOADING_FW_OF = M_("Downloading firmware… {done} / {total} KB")
MSG_DOWNLOADING_FW = M_("Downloading firmware… {done} KB")
MSG_DOWNLOAD_CANCELLED = M_("Download cancelled.")
MSG_DOWNLOADING_SIG = M_("Downloading signature…")
MSG_SIG_RETRYING = M_("The signature download failed; trying again in {seconds} s "
                      "(attempt {attempt} of {total})…")
MSG_SIG_ATTEMPT = M_("Downloading signature (attempt {attempt} of {total})…")
MSG_SIG_DOWNLOAD_FAILED = M_(
    "The image downloaded, but its signature did not ({error}).\n\n"
    "Flashing without it would make the keyboard treat this release as an "
    "unsigned build and ask you to confirm on the keys, so the update was "
    "stopped instead.")

MSG_DOWNLOAD_CHECKSUM_MISMATCH = M_(
    "The downloaded file {name} does not match the SHA-256 checksum that GitHub "
    "published for it, so it was not used. Nothing was installed or changed. "
    "Please try again later.")
MSG_DOWNLOAD_INCOMPLETE = M_(
    "The download of {name} is incomplete or damaged, so it was not used. "
    "Nothing was installed or changed. Please try again.")

log = logging.getLogger(__name__)

HOST_REPO = "thpoll83/PolyKybdHost"
FW_REPO   = "thpoll83/qmk_firmware"
GITHUB_API    = f"https://api.github.com/repos/{HOST_REPO}/releases/latest"
GITHUB_FW_API = f"https://api.github.com/repos/{FW_REPO}/releases/latest"
USER_AGENT = f"PolyKybdHost/{__version__}"
HTTP_TIMEOUT = 5
# Waits between signature-fetch attempts. The image is already on disk when the
# 64-byte .sig is fetched, so one slow GitHub read (field 2026-11-05: "Read timed
# out. (read timeout=10)", a manual retry then worked) must not throw it away.
# Field 2026-11-09: a read timeout and two 504s within 4 s, a manual retry 1.5 min
# later worked. Six attempts over about 67 s of waiting (maintainer's choice).
SIG_RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0, 30.0)

# Persists ETag values across restarts so conditional requests (If-None-Match)
# return 304 Not Modified without counting against GitHub's rate limit.
_ETAG_CACHE = Path(platformdirs.user_cache_dir("PolyKybdHost")) / "update_etags.json"


def _load_etag_cache() -> dict:
    try:
        data = json.loads(_ETAG_CACHE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("ETag cache root must be an object")
        for key in ("host", "fw"):
            if key in data and not isinstance(data[key], dict):
                data.pop(key)
        return data
    except (OSError, ValueError):
        return {}


def _save_etag_cache(data: dict) -> None:
    try:
        _ETAG_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _ETAG_CACHE.write_text(json.dumps(data), encoding="utf-8")
    except OSError as e:
        log.debug("Could not save update ETag cache: %s", e)


#: Minimum gap between two AUTOMATIC update checks, persisted across restarts.
AUTO_CHECK_INTERVAL_S = 6 * 3600


def get_last_check_time(key: str = "checked_at") -> float:
    """Unix time of the last automatic update check (0.0 if never checked).

    Persisted (in the ETag cache file) so the check throttle survives restarts.
    The in-memory throttle reset on every launch, so frequent restarts each
    fired a check — and ETag/304 responses still count against GitHub's
    unauthenticated 60-requests/hour-per-IP limit, so that exhausted it
    (especially behind a shared office IP). Persisting the timestamp means a
    restart within the throttle window makes no request at all.

    ``key`` is ``"checked_at"`` for any check and ``"fw_checked_at"`` for one
    that also asked about firmware (see `claim_automatic_check`)."""
    try:
        ts = float(_load_etag_cache().get(key, 0.0))
    except (TypeError, ValueError):
        return 0.0
    # Reject Infinity/NaN/negative — a corrupt value could otherwise suppress
    # automatic checks forever (Infinity) or never (negative).
    if not math.isfinite(ts) or ts < 0:
        return 0.0
    return ts


def set_last_check_time(ts: float, key: str = "checked_at") -> None:
    """Persist the unix time of the most recent automatic update check."""
    cache = _load_etag_cache()
    cache[key] = float(ts)
    _save_etag_cache(cache)


def claim_automatic_check(now: float, include_fw: bool,
                          interval: float = AUTO_CHECK_INTERVAL_S) -> bool:
    """Decide whether an AUTOMATIC check may run now, and record it if so.

    ⚠️ **A check that could not ask about firmware must not spend the
    firmware's window.** The checker asks about firmware only when the
    keyboard's version is already known, and the first automatic check of a
    session (15 s after start, or on connect) can run before it is. With one
    shared timestamp that host-only check throttled the on-connect check that
    WOULD have asked, for 6 h and across restarts, so a keyboard sat two
    releases behind with no prompt (field, 2026-09-24: host 1.2.4 on firmware
    0.25.0 while 0.27.1 and 0.28.0 were published).

    So firmware keeps its own stamp. A check with a known firmware version
    runs when EITHER stamp is stale. That costs at most one extra host request
    per window, which is what the throttle budgets for.

    A stamp in the FUTURE (the clock was set back) counts as stale. Treating
    it as recent would suppress every automatic check until the clock caught
    up.
    """
    host_due = not (0 <= now - get_last_check_time() < interval)
    fw_due = include_fw and not (
        0 <= now - get_last_check_time("fw_checked_at") < interval)
    if not (host_due or fw_due):
        return False
    set_last_check_time(now)
    if include_fw:
        set_last_check_time(now, "fw_checked_at")
    return True


DOWNLOAD_CHUNK = 64 * 1024

EXCLUDES = (
    ".venv", "venv", ".git", "__pycache__", "build", "dist",
    ".pytest_cache", ".idea", ".vscode", "*.log",
)

# Paths of the release tree the running app never reads, relative to the
# tarball's top folder. The updater does not extract or copy them, and the
# installers leave them out of the checkout with the same patterns
# (`git sparse-checkout`, scripts/install.sh and install.ps1;
# tests/services/updater_build_only_test.py keeps the three the same).
# overlay_sources/ holds 10,075 of the repo's 12,184 files, the inputs of
# scripts/generate_app_overlays.py. The app reads only the per-app spec YAMLs
# from it (services/game_assets), so `<app>/<file>.yaml` stays.
BUILD_ONLY_DIRS = ("tests/", "polyhost/res/overlay_sources/")
KEPT_IN_BUILD_ONLY = re.compile(r"polyhost/res/overlay_sources/[^/]+/[^/]+\.yaml")
# The same rule as `git sparse-checkout set --no-cone` patterns, in the order
# the installers pass them.
SPARSE_PATTERNS = (
    "/*",
    "!/tests/",
    "!/polyhost/res/overlay_sources/**",
    "/polyhost/res/overlay_sources/*/*.yaml",
)


def is_build_only(rel: str, is_dir: bool = False) -> bool:
    """True for a file or folder of the release tree the app does not need.

    `rel` is a posix path relative to the tree's top folder. The folders that
    lead to a kept file (``overlay_sources`` and each ``overlay_sources/<app>``)
    are not build-only, so the walk reaches the kept files."""
    rel = rel.strip("/")
    for prefix in BUILD_ONLY_DIRS:
        top = prefix.rstrip("/")
        if rel != top and not rel.startswith(prefix):
            continue
        if prefix == "polyhost/res/overlay_sources/":
            depth = rel.count("/") - top.count("/")
            if depth == 0 or (depth == 1 and is_dir):
                return False
            if KEPT_IN_BUILD_ONLY.fullmatch(rel):
                return False
        return True
    return False


# ``name`` (GitHub release title) and ``notes`` (the release-notes markdown, i.e.
# the API ``body``) carry the human-readable "what's in this update" text through
# to the confirmation dialogs. They default to "" so the web-fallback paths (which
# can't cheaply fetch the body) and existing positional constructions still work.
# ``notes_releases`` counts the releases ``notes`` covers: more than 1 when the
# update skips releases and their notes were added (``_with_skipped_notes``).
ReleaseInfo   = namedtuple("ReleaseInfo",   ["tag", "version", "tarball_url", "html_url", "published_at", "name", "notes", "notes_releases"],
                           defaults=("", "", 1))
# ``sig_url`` is the detached Ed25519 signature (``<bin>.sig``) the release
# workflow uploads beside the image. It is LAST + defaulted so existing
# positional constructions keep working, but it is not optional in practice:
# without it FwUpDownloader hands hid_fw_up an image with no signature beside
# it, the enforcing firmware treats a release build as an unsigned one, and the
# menu flow stalls on the physical A/ACCEPT prompt.
# ``skipped_broken`` is the version of a NEWER release that was passed over
# because it has no .bin (see FwUpBlocked); "" when this is the newest release.
FwUpReleaseInfo = namedtuple("FwUpReleaseInfo", ["tag", "version", "bin_url", "uf2_url", "html_url", "published_at", "name", "notes", "sig_url", "notes_releases", "skipped_broken"],
                             defaults=("", "", "", 1, ""))


def dialog_release_name(release) -> str:
    """The release title for the confirm dialog's "What's new" heading.

    Empty when the notes cover more than one release: each section then has
    its own heading, and naming only the newest release over all of them would
    be wrong. ``release.name`` itself always stays the newest release's title,
    because the installer writes it into the release marker.
    """
    if getattr(release, "notes_releases", 1) > 1:
        return ""
    return getattr(release, "name", "") or ""

# A firmware release that IS newer than the keyboard but carries no flashable
# .bin asset — normally because its release build failed and never uploaded one
# (v0.9.82, 2026-07-31). It is deliberately NOT a FwUpReleaseInfo: there is
# nothing to flash, so it must never reach the flash prompt. It exists so the UI
# can say "0.9.82 exists but has no downloadable firmware" instead of the flatly
# wrong "you are running the latest firmware".
FwUpBlocked = namedtuple("FwUpBlocked", ["tag", "version", "html_url", "reason"])

# What a firmware check can hand back. Callers MUST NOT assume a non-None result
# is flashable — dispatch on the type (isinstance), as UpdateChecker.run does:
# only FwUpReleaseInfo carries a bin_url.
FwUpCheckResult = Union[FwUpReleaseInfo, FwUpBlocked]


class UpdateCheckError(RuntimeError):
    """Raised when the GitHub releases API is unreachable or returns an unexpected response.

    Distinct from returning None (which means "API succeeded but no newer version exists").
    """


class NotWritableError(RuntimeError):
    """Raised when the install directory cannot be modified (e.g. system site-packages)."""


class _DownloadCancelled(Exception):
    """Internal: the user aborted a firmware download via its cancel flag."""


def get_install_root() -> Path:
    """Return the directory we'd overwrite (parent of the `polyhost` package)."""
    root = Path(polyhost.__file__).resolve().parent.parent
    if not os.access(root, os.W_OK):
        raise NotWritableError(str(root))
    return root


def _current_version() -> Version:
    return Version(__version__)


# Release tags carry a repo-specific prefix before the version number: the host
# publishes ``vX.Y.Z`` while the firmware publishes ``PolyKybd-fw-vX.Y.Z``.
# Anchor on the first dotted-numeric run so a stray digit in the prefix isn't
# mistaken for the version; return from there to the end of the string so any
# trailing prerelease/build suffix is preserved for Version() to interpret.
_TAG_VERSION_RE = re.compile(r"\d+(?:\.\d+)+")


def _version_from_tag(tag: str) -> str:
    """Extract the version substring from a release tag.

    Handles plain ``1.2.3``, ``v1.2.3`` and prefixed tags such as the firmware
    repo's ``PolyKybd-fw-v0.8.3``, and preserves any prerelease/build suffix
    (``v1.2.3rc1`` -> ``1.2.3rc1``). Returns ``""`` when the tag contains no
    dotted-numeric version, which ``Version()`` then rejects uniformly.
    """
    match = _TAG_VERSION_RE.search(tag)
    return tag[match.start():] if match else ""


def _latest_tag_via_web(repo: str) -> Optional[str]:
    """Latest release tag WITHOUT the rate-limited API.

    ``github.com/<repo>/releases/latest`` answers a 3xx redirect whose Location
    is ``…/releases/tag/<tag>``. That request hits github.com (the web host),
    which is NOT subject to api.github.com's 60-requests/hour anonymous limit —
    so it works as a fallback exactly when the API is rate-limited. Returns the
    tag, or None on any failure."""
    url = f"https://github.com/{repo}/releases/latest"
    try:
        resp = requests.head(url, allow_redirects=False, timeout=HTTP_TIMEOUT,
                             headers={"User-Agent": USER_AGENT})
    except requests.RequestException as e:
        log.debug("Web tag lookup failed for %s: %s", repo, e)
        return None
    location = resp.headers.get("Location", "")
    match = re.search(r"/releases/tag/([^/?#]+)", location)
    if not match:
        log.debug("Web tag lookup: no tag in redirect for %s (Location=%r)", repo, location)
        return None
    # The tag is URL-encoded in the Location header (e.g. %2B for '+').
    from urllib.parse import unquote
    return unquote(match.group(1))


_NOTES_URL = "https://raw.githubusercontent.com/{repo}/release-notes/{tag}.md"


def _release_text_via_web(repo: str, tag: str, cached: Optional[dict] = None) -> dict:
    """Title, notes and date of release ``tag`` WITHOUT the rate-limited API.

    The web fallback learns only the tag from the redirect, so without this the
    confirm dialog had no notes and no date, only its Yes/No question. Returns
    ``{"name", "notes", "published_at"}`` with empty strings for what is unknown:

    - from ``cached`` (the ETag cache entry) when it is for the same tag, which
      also gives the date;
    - otherwise from the release's notes file on the ``release-notes`` branch,
      served by raw.githubusercontent.com, which the API limit does not cover.
      ``scripts/publish_release.py`` publishes that file as the release: its
      first line ``# <title>`` is the name and the rest is the body.
    """
    out = {"name": "", "notes": "", "published_at": ""}
    if cached and cached.get("tag") == tag and cached.get("notes"):
        out.update(name=cached.get("name", "") or "", notes=cached.get("notes", "") or "",
                   published_at=cached.get("published_at", "") or "")
        return out
    try:
        resp = requests.get(_NOTES_URL.format(repo=repo, tag=tag), timeout=HTTP_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})
    except requests.RequestException as e:
        log.debug("Release notes lookup failed for %s %s: %s", repo, tag, e)
        return out
    if resp.status_code != 200:
        log.debug("Release notes lookup for %s %s: HTTP %s", repo, tag, resp.status_code)
        return out
    lines = (resp.text or "").splitlines()
    if lines and lines[0].startswith("# "):
        out["name"] = lines[0][2:].strip()
        lines = lines[1:]
    out["notes"] = "\n".join(lines).strip("\n")
    return out


_RELEASES_API = "https://api.github.com/repos/{repo}/releases"
_RELEASES_PAGE = 100   # GitHub's maximum page size for the releases list


def _skipped_releases(repo: str, current: Version, latest: Version) -> list:
    """Published releases strictly between ``current`` and ``latest``, newest first.

    Each release's notes cover only what merged since the previous release, so
    a user who jumps from 1.10.2 to 1.11.3 also needs the notes of 1.11.0 and
    1.11.2. Drafts and prereleases are skipped: ``releases/latest`` never
    offers them either. Pages are read until a page holds no release above
    ``current``, or the list ends. Returns ``[{"tag", "name", "notes",
    "published_at"}]``;
    raises ``requests.RequestException`` or ``ValueError`` on failure.
    """
    found = {}             # tag -> (version, release); a tag seen twice counts once
    page = 1
    while True:
        resp = requests.get(_RELEASES_API.format(repo=repo),
                            params={"per_page": _RELEASES_PAGE, "page": page},
                            headers={"User-Agent": USER_AGENT,
                                     "Accept": "application/vnd.github+json"},
                            timeout=HTTP_TIMEOUT)
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        items = resp.json()
        if not isinstance(items, list):
            raise ValueError("releases list is not a list")
        page_has_newer = False
        for rel in items:
            if not isinstance(rel, dict):
                raise ValueError("release entry is not an object")
            if rel.get("draft") or rel.get("prerelease"):
                continue
            tag = rel.get("tag_name", "")
            if not isinstance(tag, str):
                continue
            try:
                ver = Version(_version_from_tag(tag))
            except InvalidVersion:
                continue
            if ver > current:
                page_has_newer = True
                if ver < latest:
                    found[tag] = (ver, {"tag": tag, "name": str(rel.get("name") or ""),
                                        "notes": str(rel.get("body") or ""),
                                        "published_at": str(rel.get("published_at") or "")})
        # The list is ordered by creation date, not by version, so an old
        # version can sit among newer ones. Stop at the first page that holds
        # nothing newer than the installed version.
        if not page_has_newer or len(items) < _RELEASES_PAGE:
            break
        page += 1
    ordered = sorted(found.values(), key=lambda pair: pair[0], reverse=True)
    return [rel for _ver, rel in ordered]


def _newest_flashable_below(repo: str, current: Version, below: Version) -> Optional[dict]:
    """The newest published release strictly between ``current`` and ``below`` that
    has a ``.bin`` asset, or None. Used when the newest release has none (a failed
    release build): the release before it is still worth offering.

    Drafts and prereleases are skipped, as ``releases/latest`` skips them. Reads
    pages of the releases list until a page holds nothing above ``current``.
    Returns ``{"tag", "version", "bin_url", "uf2_url", "sig_url", "html_url",
    "name", "notes", "published_at"}``; raises ``requests.RequestException`` or
    ``ValueError`` when the list cannot be read.
    """
    best = None            # (version, release dict)
    page = 1
    while True:
        resp = requests.get(_RELEASES_API.format(repo=repo),
                            params={"per_page": _RELEASES_PAGE, "page": page},
                            headers={"User-Agent": USER_AGENT,
                                     "Accept": "application/vnd.github+json"},
                            timeout=HTTP_TIMEOUT)
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        items = resp.json()
        if not isinstance(items, list):
            raise ValueError("releases list is not a list")
        page_has_newer = False
        for rel in items:
            if not isinstance(rel, dict):
                raise ValueError("release entry is not an object")
            if rel.get("draft") or rel.get("prerelease"):
                continue
            tag = rel.get("tag_name", "")
            if not isinstance(tag, str):
                continue
            try:
                ver = Version(_version_from_tag(tag))
            except InvalidVersion:
                continue
            if ver <= current:
                continue
            page_has_newer = True
            if ver >= below or (best is not None and ver <= best[0]):
                continue
            assets = [a for a in rel.get("assets") or [] if isinstance(a, dict)]
            urls = [str(a.get("browser_download_url") or "") for a in assets
                    if isinstance(a.get("name"), str)]
            names = [a["name"] for a in assets if isinstance(a.get("name"), str)]
            pairs = list(zip(names, urls))
            bin_url = next((u for n, u in pairs if n.endswith(".bin") and u), "")
            if not bin_url:
                continue
            best = (ver, {
                "tag": tag, "version": str(ver), "bin_url": bin_url,
                "uf2_url": firmware_uf2_for(bin_url, [u for n, u in pairs if n.endswith(".uf2")]),
                "sig_url": next((u for n, u in pairs if n.endswith(".bin.sig")), ""),
                "html_url": str(rel.get("html_url") or ""),
                "name": str(rel.get("name") or ""), "notes": str(rel.get("body") or ""),
                "published_at": str(rel.get("published_at") or ""),
            })
        if not page_has_newer or len(items) < _RELEASES_PAGE:
            break
        page += 1
    return best[1] if best else None


def _offer_before_blocked(blocked, current: Version,
                          skipped_notes: bool) -> FwUpCheckResult:
    """``blocked`` (the newest release, which has no .bin) or, when there is one, the
    newest older release that has a .bin and is still newer than the keyboard, as a
    FwUpReleaseInfo with ``skipped_broken`` set to the blocked version."""
    try:
        below = Version(blocked.version)
        rel = _newest_flashable_below(FW_REPO, current, below)
    except (requests.RequestException, ValueError, InvalidVersion) as e:
        log.info("Firmware update check: could not look for a release before %s: %s",
                 blocked.version, e)
        return blocked
    if rel is None:
        log.info("Firmware update check: no release between %s and %s has a .bin",
                 current, blocked.version)
        return blocked
    log.info("Firmware update check: %s has no .bin; offering %s instead",
             blocked.version, rel["version"])
    notes, notes_releases = rel["notes"], 1
    if skipped_notes:
        notes, notes_releases = _with_skipped_notes(
            FW_REPO, current, Version(rel["version"]), rel["tag"], rel["name"],
            rel["notes"], rel["published_at"])
    return FwUpReleaseInfo(
        tag=rel["tag"], version=rel["version"], bin_url=rel["bin_url"],
        uf2_url=rel["uf2_url"], html_url=rel["html_url"],
        published_at=rel["published_at"], name=rel["name"], notes=notes,
        sig_url=rel["sig_url"], notes_releases=notes_releases,
        skipped_broken=blocked.version)


def format_release_date(published_at: str) -> str:
    """A release's day from its ISO 8601 timestamp (``November 17, 2026``), or ""
    when it is not one. The confirm dialog's lead line and each section of the
    merged notes use it, so both show the same form."""
    if not published_at:
        return ""
    try:
        import datetime
        dt = datetime.datetime.strptime(published_at[:10], "%Y-%m-%d")
        return dt.strftime("%B %d, %Y").replace(" 0", " ")
    except (ValueError, TypeError):
        return ""


def _with_skipped_notes(repo: str, current: Version, latest: Version,
                        tag: str, name: str, notes: str, published_at: str = "") -> tuple:
    """``(notes, count)`` for the confirm dialog, covering every skipped release.

    When releases lie between ``current`` and ``latest``, the notes become one
    section per release, newest first, each headed by its release title and its
    date (``published_at`` for the newest), with a horizontal rule between two
    sections, and ``count`` is the number of sections (see :func:`dialog_release_name`).
    With no release in between, or when the list cannot be read, the newest
    release's own notes are returned unchanged with ``count`` 1.
    """
    try:
        skipped = _skipped_releases(repo, current, latest)
    except (requests.RequestException, ValueError) as e:
        log.info("Could not read the releases between %s and %s of %s: %s",
                 current, latest, repo, e)
        return notes, 1
    if not skipped:
        return notes, 1
    sections = []
    newest = {"tag": tag, "name": name, "notes": notes, "published_at": published_at}
    for rel in [newest] + skipped:
        parts = [f"# {rel['name'].strip() or rel['tag']}"]
        day = format_release_date(rel.get("published_at", ""))
        if day:
            parts.append(f"*{day}*")
        body = rel["notes"].strip()
        if body:
            parts.append(body)
        sections.append("\n\n".join(parts))
    log.info("Update notes cover %d release(s) from %s to %s",
             len(sections), current, latest)
    return "\n\n---\n\n".join(sections), len(sections)


def parse_asset_urls(html: str) -> list:
    """Every release-asset download URL in an expanded_assets HTML fragment.

    Pure (no I/O) so it is unit-testable; :func:`release_asset_urls` fetches."""
    return ["https://github.com" + href
            for href in re.findall(r'href="(/[^"]+/releases/download/[^"]+)"', html)]


def release_asset_urls(repo: str, tag: str) -> list:
    """Release-asset download URLs WITHOUT the API.

    Parses the ``releases/expanded_assets/<tag>`` HTML fragment that the GitHub
    web UI lazy-loads — also github.com, so not subject to api.github.com's
    anonymous rate limit. Returns [] on any failure."""
    url = f"https://github.com/{repo}/releases/expanded_assets/{tag}"
    try:
        resp = requests.get(url, timeout=HTTP_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})
        resp.raise_for_status()
    except requests.RequestException as e:
        log.debug("Web asset lookup failed for %s %s: %s", repo, tag, e)
        return []
    return parse_asset_urls(resp.text)


def firmware_uf2_for(bin_url: str, uf2_urls) -> str:
    """The firmware .uf2 that PAIRS with ``bin_url``, or "" when there is none.

    ⚠️ NOT "the first .uf2 in the release". Firmware releases ship other UF2s —
    ``polykybd-handedness-{left,right}_vX.Y.Z.uf2``, 512 bytes each, which write
    only the handedness stamp sector — and a suffix match would happily return one
    of those as the firmware image. The release build emits the firmware pair from
    one stem (``<name>.bin`` / ``<name>.uf2``), so pairing on that stem picks the
    right one and keeps picking it however many other UF2s a release gains."""
    # Not just "is it empty": a bin_url that does not end in .bin would yield a
    # nonsense stem and could pair with anything. The API path can hand us None
    # when a release shipped no .bin at all, which is the common failed-build case.
    if not bin_url or not bin_url.endswith(".bin"):
        return ""
    stem = bin_url[:-len(".bin")]
    return next((u for u in uf2_urls if u == stem + ".uf2"), "")


def _release_assets_via_web(repo: str, tag: str) -> dict:
    """Firmware asset URLs for a release WITHOUT the API — a dict with
    'bin'/'uf2'/'sig' keys for whichever assets are present (empty on failure).

    ⚠️ Test ``.bin.sig`` BEFORE ``.bin``: a signature is only ever recognised by
    its full suffix, and reversing the order would still work today only because
    ``"x.bin.sig".endswith(".bin")`` is False — an accident, not a guarantee."""
    assets = {}
    uf2s = []
    for full in release_asset_urls(repo, tag):
        if full.endswith(".bin.sig"):
            assets.setdefault("sig", full)
        elif full.endswith(".bin"):
            assets.setdefault("bin", full)
        elif full.endswith(".uf2"):
            uf2s.append(full)
    uf2 = firmware_uf2_for(assets.get("bin", ""), uf2s)
    if uf2:
        assets["uf2"] = uf2
    return assets


def _check_latest_via_web(cached: Optional[dict] = None) -> Optional[ReleaseInfo]:
    """Host-update check using only github.com (no rate-limited API).

    Returns ReleaseInfo when a newer release exists, None when up to date, and
    raises UpdateCheckError when even the web lookup fails (so the caller still
    surfaces the rate-limit message). The tarball is the github.com archive URL,
    which download_and_extract handles like the API's (single top-level dir)."""
    tag = _latest_tag_via_web(HOST_REPO)
    if not tag:
        raise UpdateCheckError("GitHub rate limit reached — try again later")
    try:
        latest = Version(_version_from_tag(tag))
    except InvalidVersion:
        raise UpdateCheckError(f"Release tag {tag!r} is not a valid version") from None
    if latest <= _current_version():
        log.debug("Update check (web): current %s is up-to-date (latest %s)", __version__, latest)
        return None
    log.info("Update check (web fallback): new version available: %s -> %s", __version__, latest)
    text = _release_text_via_web(HOST_REPO, tag, cached)
    return ReleaseInfo(
        tag=tag, version=str(latest),
        tarball_url=f"https://github.com/{HOST_REPO}/archive/refs/tags/{tag}.tar.gz",
        html_url=f"https://github.com/{HOST_REPO}/releases/tag/{tag}",
        published_at=text["published_at"], name=text["name"], notes=text["notes"])


def _check_fw_latest_via_web(current: Version,
                             cached: Optional[dict] = None) -> Optional[FwUpCheckResult]:
    """Firmware-update check using only github.com (no rate-limited API).

    Gets the tag via the redirect, then the .bin/.uf2 URLs from the
    expanded_assets HTML. Returns None (up to date / no .bin); raises
    UpdateCheckError when the web lookup itself fails."""
    tag = _latest_tag_via_web(FW_REPO)
    if not tag:
        raise UpdateCheckError("GitHub rate limit reached — try again later")
    try:
        latest = Version(_version_from_tag(tag))
    except InvalidVersion:
        raise UpdateCheckError(f"Release tag {tag!r} is not a valid version") from None
    if latest <= current:
        log.debug("Firmware update check (web): up-to-date (latest %s)", latest)
        return None
    assets = _release_assets_via_web(FW_REPO, tag)
    bin_url = assets.get("bin")
    if not bin_url:
        # No older release is offered here: release_asset_urls() answers [] when
        # its own request fails, so "no .bin" is not proven on this path.
        log.warning("Firmware update check (web): release %s is newer but has no .bin asset link", tag)
        return FwUpBlocked(tag=tag, version=str(latest),
                           html_url=f"https://github.com/{FW_REPO}/releases/tag/{tag}",
                           reason="no_bin_asset")
    log.info("Firmware update check (web fallback): new version available: %s -> %s",
             current, latest)
    text = _release_text_via_web(FW_REPO, tag, cached)
    return FwUpReleaseInfo(
        tag=tag, version=str(latest), bin_url=bin_url, uf2_url=assets.get("uf2", ""),
        html_url=f"https://github.com/{FW_REPO}/releases/tag/{tag}",
        published_at=text["published_at"], name=text["name"], notes=text["notes"],
        sig_url=assets.get("sig", ""))


def check_latest() -> Optional[ReleaseInfo]:
    """Return ReleaseInfo if GitHub's latest release is strictly newer; else None.

    Uses ETag caching: conditional requests that receive 304 Not Modified do not
    count against GitHub's anonymous rate limit (60 req/hour per IP).

    Raises UpdateCheckError on network/API failure so callers can distinguish
    "check failed" from "no update available".
    """
    cache = _load_etag_cache()
    host = cache.get("host", {})

    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if etag := host.get("etag"):
        headers["If-None-Match"] = etag

    try:
        resp = requests.get(GITHUB_API, headers=headers, timeout=HTTP_TIMEOUT)
    except requests.RequestException as e:
        raise UpdateCheckError(f"Network error: {e}") from e

    if resp.status_code == 304:
        # Release unchanged since last check — re-evaluate against current version.
        try:
            cached_ver = host.get("version")
            if cached_ver and Version(cached_ver) > _current_version():
                log.info("Update check (cached): new version available: %s -> %s",
                         __version__, cached_ver)
                notes, notes_releases = _with_skipped_notes(
                    HOST_REPO, _current_version(), Version(cached_ver), host["tag"],
                    host.get("name", ""), host.get("notes", ""),
                    host.get("published_at", ""))
                return ReleaseInfo(
                    tag=host["tag"],
                    version=cached_ver,
                    tarball_url=host["tarball_url"],
                    html_url=host.get("html_url", ""),
                    published_at=host.get("published_at", ""),
                    name=host.get("name", ""),
                    notes=notes,
                    notes_releases=notes_releases,
                )
        except (KeyError, InvalidVersion) as e:
            log.warning("Corrupt ETag cache for host update — discarding: %s", e)
            cache.pop("host", None)
            _save_etag_cache(cache)
            return None
        log.debug("Update check (cached): current %s is up-to-date", __version__)
        return None

    if resp.status_code == 403:
        # API rate-limited — fall back to the github.com web redirect, which is
        # not subject to the API limit, so a (manual) check still works.
        log.info("Host update API rate-limited; trying the web fallback.")
        return _check_latest_via_web(host)
    if resp.status_code != 200:
        raise UpdateCheckError(f"GitHub API returned HTTP {resp.status_code}")

    try:
        data = resp.json()
        tag = data["tag_name"]
        tarball_url = data["tarball_url"]
        html_url = data.get("html_url", "")
        published_at = data.get("published_at", "")
        rel_name = data.get("name", "") or ""
        notes = data.get("body", "") or ""
    except (ValueError, KeyError) as e:
        raise UpdateCheckError(f"Malformed GitHub response: {e}") from e

    version_str = _version_from_tag(tag)
    try:
        latest = Version(version_str)
    except InvalidVersion:
        raise UpdateCheckError(f"Release tag {tag!r} is not a valid version") from None

    # Persist the ETag and release info for future conditional requests.
    cache["host"] = {
        "etag": resp.headers.get("ETag", ""),
        "tag": tag,
        "version": str(latest),
        "tarball_url": tarball_url,
        "html_url": html_url,
        "published_at": published_at,
        "name": rel_name,
        "notes": notes,
    }
    _save_etag_cache(cache)

    if latest <= _current_version():
        log.debug("Update check: current %s is up-to-date (latest %s)", __version__, latest)
        return None

    log.info("Update check: new version available: %s -> %s", __version__, latest)
    notes, notes_releases = _with_skipped_notes(HOST_REPO, _current_version(), latest,
                                                tag, rel_name, notes, published_at)
    return ReleaseInfo(tag=tag, version=str(latest), tarball_url=tarball_url,
                       html_url=html_url, published_at=published_at,
                       name=rel_name, notes=notes, notes_releases=notes_releases)


def check_fw_latest(current_version: str,
                    skipped_notes: bool = True,
                    offer_older: bool = True) -> Optional[FwUpCheckResult]:
    """Return FwUpReleaseInfo if the latest firmware release is strictly newer; else None.

    Uses ETag caching — 304 Not Modified responses don't count against the rate limit.
    Raises UpdateCheckError on network/API failure.
    Returns None when up to date, and **FwUpBlocked** when a strictly newer release
    exists but ships no flashable .bin (a failed release build). Callers must check
    ``isinstance(result, FwUpReleaseInfo)`` before treating it as flashable —
    FwUpBlocked is truthy but must never reach the flash prompt.
    ``skipped_notes`` adds the notes of every release between ``current_version``
    and the latest one (one more API request per page of 100 releases); pass
    False when nobody reads the notes.
    ``offer_older``: when the latest release has no .bin, return the newest older
    release that has one (``skipped_broken`` set) instead of FwUpBlocked. The
    manual .uf2 download passes False: its dialog promises the latest release.
    """
    try:
        current = Version(current_version.lstrip("vV"))
    except InvalidVersion:
        log.warning("Firmware update check: current version %r not parseable", current_version)
        return None

    cache = _load_etag_cache()
    fw = cache.get("fw", {})

    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    # ⚠️ Only revalidate a cache entry this version of the code could have
    # written. An entry from before sig_url existed has no signature URL, and a
    # 304 answers from the cache — so on an ALREADY-PUBLISHED release (whose
    # ETag never changes) the host would keep downloading the .bin alone and the
    # keyboard would keep asking for the physical A/ACCEPT confirmation, even
    # after the user updated to a host that knows how to fetch the .sig. The
    # entry would only heal when the next firmware release changed the ETag.
    # Presence of the KEY is the schema marker — its value is legitimately ""
    # for a release that genuinely ships no signature.
    if (etag := fw.get("etag")) and "sig_url" in fw:
        headers["If-None-Match"] = etag

    try:
        resp = requests.get(GITHUB_FW_API, headers=headers, timeout=HTTP_TIMEOUT)
    except requests.RequestException as e:
        raise UpdateCheckError(f"Network error: {e}") from e

    if resp.status_code == 304:
        try:
            cached_ver = fw.get("version")
            if cached_ver and Version(cached_ver) > current:
                # The cache stores bin_url="" for an asset-less release, and the
                # ETag means every REPEAT check lands here — so the blocked case
                # has to be reported from this branch too, not just the 200 one.
                if not fw.get("bin_url"):
                    log.warning("Firmware update check (cached): release %s is newer "
                                "but has no .bin asset", fw.get("tag", cached_ver))
                    blocked = FwUpBlocked(tag=fw.get("tag", ""), version=cached_ver,
                                          html_url=fw.get("html_url", ""),
                                          reason="no_bin_asset")
                    return (_offer_before_blocked(blocked, current, skipped_notes)
                            if offer_older else blocked)
                log.info("Firmware update check (cached): new version available: %s -> %s",
                         current_version, cached_ver)
                notes, notes_releases = fw.get("notes", ""), 1
                if skipped_notes:
                    notes, notes_releases = _with_skipped_notes(
                        FW_REPO, current, Version(cached_ver), fw["tag"],
                        fw.get("name", ""), notes, fw.get("published_at", ""))
                return FwUpReleaseInfo(
                    tag=fw["tag"],
                    version=cached_ver,
                    bin_url=fw["bin_url"],
                    uf2_url=fw.get("uf2_url", ""),
                    html_url=fw.get("html_url", ""),
                    published_at=fw.get("published_at", ""),
                    name=fw.get("name", ""),
                    notes=notes,
                    notes_releases=notes_releases,
                    # .get, not [] — a cache written before signatures were
                    # plumbed through has no sig_url, and the ETag means every
                    # repeat check lands in THIS branch, so a KeyError here
                    # would strand the user on the stale entry indefinitely.
                    sig_url=fw.get("sig_url", ""),
                )
        except (KeyError, InvalidVersion) as e:
            log.warning("Corrupt ETag cache for firmware update — discarding: %s", e)
            cache.pop("fw", None)
            _save_etag_cache(cache)
            return None
        log.debug("Firmware update check (cached): current %s is up-to-date", current_version)
        return None

    if resp.status_code == 403:
        log.info("Firmware update API rate-limited; trying the web fallback.")
        return _check_fw_latest_via_web(current, fw)
    if resp.status_code != 200:
        raise UpdateCheckError(f"GitHub API returned HTTP {resp.status_code}")

    try:
        data = resp.json()
        tag = data["tag_name"]
        html_url = data.get("html_url", "")
        assets = data.get("assets", [])
        published_at = data.get("published_at", "")
        rel_name = data.get("name", "") or ""
        notes = data.get("body", "") or ""
    except (ValueError, KeyError) as e:
        raise UpdateCheckError(f"Malformed GitHub response: {e}") from e

    version_str = _version_from_tag(tag)
    try:
        latest = Version(version_str)
    except InvalidVersion:
        raise UpdateCheckError(f"Release tag {tag!r} is not a valid version") from None

    bin_url = next((a["browser_download_url"] for a in assets if a["name"].endswith(".bin")), None)
    # Paired with the .bin, not "the first .uf2" — see firmware_uf2_for().
    uf2_url = firmware_uf2_for(
        bin_url or "", [a["browser_download_url"] for a in assets if a["name"].endswith(".uf2")]) or None
    sig_url = next((a["browser_download_url"] for a in assets if a["name"].endswith(".bin.sig")), None)

    # Cache ETag and asset URLs regardless of whether an update is available,
    # so future checks can use conditional requests.
    cache["fw"] = {
        "etag": resp.headers.get("ETag", ""),
        "tag": tag,
        "version": str(latest),
        "bin_url": bin_url or "",
        "uf2_url": uf2_url or "",
        "sig_url": sig_url or "",
        "html_url": html_url,
        "published_at": published_at,
        "name": rel_name,
        "notes": notes,
    }
    _save_etag_cache(cache)

    if latest <= current:
        log.debug("Firmware update check: current %s is up-to-date (latest %s)", current_version, latest)
        return None

    if not bin_url:
        log.warning("Firmware update check: release %s is newer but has no .bin asset", tag)
        blocked = FwUpBlocked(tag=tag, version=str(latest), html_url=html_url,
                              reason="no_bin_asset")
        return _offer_before_blocked(blocked, current, skipped_notes) if offer_older else blocked

    log.info("Firmware update check: new version available: %s -> %s", current_version, latest)
    notes_releases = 1
    if skipped_notes:
        notes, notes_releases = _with_skipped_notes(FW_REPO, current, latest, tag,
                                                    rel_name, notes, published_at)
    return FwUpReleaseInfo(tag=tag, version=str(latest), bin_url=bin_url,
                           uf2_url=uf2_url or "", html_url=html_url, published_at=published_at,
                           name=rel_name, notes=notes, sig_url=sig_url or "",
                           notes_releases=notes_releases)


# ---------------------------------------------------------------------------
# Integrity of a downloaded file (docs/update-integrity.md)
# ---------------------------------------------------------------------------

_RELEASE_BY_TAG_API = "https://api.github.com/repos/{repo}/releases/tags/{tag}"
_SHA256_DIGEST_RE = re.compile(r"sha256:([0-9a-f]{64})", re.IGNORECASE)
_HASH_CHUNK = 1024 * 1024
_CHECKSUM_MISMATCH_RE = re.compile(
    re.escape(MSG_DOWNLOAD_CHECKSUM_MISMATCH).replace(re.escape("{name}"), ".+"), re.DOTALL)
_INCOMPLETE_RE = re.compile(
    re.escape(MSG_DOWNLOAD_INCOMPLETE).replace(re.escape("{name}"), ".+"), re.DOTALL)


class DownloadIntegrityError(RuntimeError):
    """A downloaded file is incomplete, damaged, or not the file the release
    names. The text is an ``M_()`` message, ready for the dialog."""


def release_asset_digests(repo: str, tag: str) -> dict:
    """``{asset name: sha256 hex}`` of the assets of release ``tag``, from the
    ``digest`` field of GitHub's release API.

    GitHub fills the field for assets uploaded since June 2025; an older asset
    has none and is not in the result. Never raises: when the lookup fails (no
    network, the anonymous rate limit, an unexpected answer) the result is
    empty, and the caller then uses the file without this check, as it did
    before the check existed."""
    url = _RELEASE_BY_TAG_API.format(repo=repo, tag=tag)
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT,
                                          "Accept": "application/vnd.github+json"},
                            timeout=HTTP_TIMEOUT)
        if resp.status_code != 200:
            raise ValueError(f"HTTP {resp.status_code}")
        assets = resp.json().get("assets")
        if not isinstance(assets, list):
            raise ValueError("the release has no asset list")
    except (requests.RequestException, ValueError, AttributeError) as e:
        log.info("Download check: no asset digests for %s %s (%s).", repo, tag, e)
        return {}
    digests = {}
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        m = _SHA256_DIGEST_RE.fullmatch(str(asset.get("digest") or ""))
        if m and isinstance(asset.get("name"), str):
            digests[asset["name"]] = m.group(1).lower()
    return digests


def published_sha256(repo: str, tag: str, name: str) -> Optional[str]:
    """The SHA-256 GitHub published for asset ``name`` of release ``tag``, or
    None when there is none (see :func:`release_asset_digests`). Logs which."""
    digest = release_asset_digests(repo, tag).get(name) if tag and name else None
    if digest is None:
        log.warning("Download check: GitHub publishes no SHA-256 for %s (%s %s); "
                    "the file is used without a checksum comparison.", name, repo, tag)
    return digest


def check_sha256(actual: str, expected: Optional[str], name: str) -> bool:
    """Compare the SHA-256 of downloaded bytes with the published one.

    Returns True when they match and False when ``expected`` is None (nothing
    to compare with). Raises :class:`DownloadIntegrityError` on a mismatch."""
    if expected is None:
        return False
    if actual.lower() != expected.lower():
        log.error("Download check FAILED for %s: SHA-256 is %s, GitHub published %s. "
                  "The file is not used.", name, actual.lower(), expected.lower())
        raise DownloadIntegrityError(MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name=name))
    log.info("Download check: %s matches the published SHA-256 %s.", name, expected.lower())
    return True


def is_checksum_mismatch(message) -> bool:
    """True when ``message`` is the text of a failed SHA-256 comparison. A
    dialog uses it to not offer another way to get the same file."""
    return isinstance(message, str) and _CHECKSUM_MISMATCH_RE.fullmatch(message) is not None


CHECK_SHA256 = "sha256"
CHECK_LENGTH = "length"
# What `requests` raises while reading a body that ends before its announced
# length or its last chunk (it wraps http.client.IncompleteRead), or that does
# not decode. A refused connection or a timeout is not in this list.
_BODY_CUT_SHORT = (requests.exceptions.ChunkedEncodingError,
                   requests.exceptions.ContentDecodingError,
                   http.client.IncompleteRead)


def refused_check(message) -> Optional[str]:
    """Which check refused the download that ended with ``message``:
    CHECK_SHA256, CHECK_LENGTH, or None for any other failure."""
    if is_checksum_mismatch(message):
        return CHECK_SHA256
    if isinstance(message, str) and _INCOMPLETE_RE.fullmatch(message) is not None:
        return CHECK_LENGTH
    return None


def is_integrity_refusal(message) -> bool:
    """True when ``message`` is the text of a download this module refused: a
    failed SHA-256 comparison or a wrong length. A file fetched another way
    (a browser) gets none of these checks, so a dialog offers no other way."""
    return refused_check(message) is not None


def announced_length(headers) -> int:
    """The Content-Length to compare the received bytes with, or 0 for
    "nothing to compare". With a Content-Encoding the header counts the
    encoded bytes and ``requests`` hands out the decoded ones, so the two
    numbers differ for a complete file: that response gives 0."""
    if headers.get("Content-Encoding"):
        return 0
    return int(headers.get("Content-Length") or 0)


def check_complete(written: int, total: int, name: str) -> None:
    """Raise :class:`DownloadIntegrityError` when the server announced
    ``total`` bytes (Content-Length) and ``written`` is another number. A
    ``total`` of 0 means the length was not announced: nothing to check."""
    if total and written != total:
        log.error("Download check FAILED for %s: received %d of %d bytes. "
                  "The file is not used.", name, written, total)
        raise DownloadIntegrityError(MSG_DOWNLOAD_INCOMPLETE.format(name=name))


def verify_gzip(path, name: str) -> None:
    """Read the whole gzip file, which checks the CRC-32 and the length in its
    trailer. Raises :class:`DownloadIntegrityError` when the file is cut short
    or damaged.

    ``tarfile`` alone does not do this: it stops at the end-of-archive blocks
    and never reads the gzip trailer, so a damaged file could extract."""
    try:
        with gzip.open(path, "rb") as fh:
            while fh.read(_HASH_CHUNK):
                pass
    except (OSError, EOFError, zlib.error) as e:
        log.error("Download check FAILED for %s: not a complete gzip file (%s: %s). "
                  "The file is not used.", name, type(e).__name__, e)
        raise DownloadIntegrityError(MSG_DOWNLOAD_INCOMPLETE.format(name=name)) from e


def _tree_rel(member_name: str) -> str:
    """A tar member's path below the tarball's single top folder ("" for it)."""
    parts = member_name.strip("/").split("/", 1)
    return parts[1] if len(parts) > 1 else ""


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    """Extract `tar` into `dest`, refusing any path-traversal or link members.

    Members :func:`is_build_only` names are not extracted: about 10,000 small
    files, which on Windows cost more time to create and scan than to download.

    On Python >=3.12, delegates to the stdlib `filter="data"` extractor which
    enforces these constraints itself. On older Pythons, symlink and hardlink
    members are rejected outright (otherwise a tarball could plant a link
    under `dest` and have a later entry write through it to escape `dest`).
    """
    members = [m for m in tar.getmembers()
               if not is_build_only(_tree_rel(m.name), m.isdir())]
    if sys.version_info >= (3, 12):
        tar.extractall(path=dest, members=members, filter="data")
        return
    dest_resolved = dest.resolve()
    for member in members:
        if member.issym() or member.islnk():
            raise RuntimeError(f"Refusing link tar member: {member.name}")
        target = (dest / member.name).resolve()
        if dest_resolved != target and dest_resolved not in target.parents:
            raise RuntimeError(f"Refusing unsafe tar member: {member.name}")
    tar.extractall(path=dest, members=members)


def download_and_extract(tarball_url: str, tmpdir: Path,
                         progress_cb=None) -> Path:
    """Download the tarball and extract it. Return the single top-level dir.

    The tarball is GitHub's generated source archive of the tag. GitHub
    publishes no digest for it (only uploaded release assets have one), so the
    check here finds a cut-short or damaged file and nothing more: the announced
    length, when there is one, and the gzip CRC-32. A failure raises
    :class:`DownloadIntegrityError` before anything is extracted."""
    archive = tmpdir / "src.tar.gz"
    with requests.get(tarball_url,
                      headers={"User-Agent": USER_AGENT},
                      stream=True, timeout=HTTP_TIMEOUT * 6) as r:
        r.raise_for_status()
        total = announced_length(r.headers)
        written = 0
        _indeterminate_sent = False
        with open(archive, "wb") as fh:
            for chunk in r.iter_content(DOWNLOAD_CHUNK):
                if not chunk:
                    continue
                fh.write(chunk)
                written += len(chunk)
                if progress_cb:
                    if total:
                        progress_cb(int(written * 100 / total))
                    elif not _indeterminate_sent:
                        progress_cb(-1)  # signal: no Content-Length → indeterminate
                        _indeterminate_sent = True

    check_complete(written, total, "the update archive")
    verify_gzip(archive, "the update archive")

    extract_dir = tmpdir / "extracted"
    extract_dir.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        _safe_extract(tar, extract_dir)

    children = [p for p in extract_dir.iterdir() if p.is_dir()]
    if len(children) != 1:
        raise RuntimeError(f"Unexpected tarball layout: {[c.name for c in children]}")
    return children[0]


_PIP_TAIL_LINES = 30
_FIX_HEADER = "To fix it:"


# Characters PowerShell reads literally in a bare argument. Anything else
# (space, quote, $, `, &, parentheses, ...) gets the argument single-quoted.
_PS_BARE = re.compile(r"[A-Za-z0-9_\-.:\\/=+]+")


def _powershell_quote(arg: str) -> str:
    if _PS_BARE.fullmatch(arg):
        return arg
    return "'" + arg.replace("'", "''") + "'"


def _shell_join(argv: list) -> str:
    """One command line the user can paste into this platform's shell.

    This only FORMATS text for the update-failed dialog; nothing executes
    it. On Windows the target is PowerShell, the default terminal there:
    a quoted program path is just a string to PowerShell, so the line
    starts with the call operator ``&``, and quoting follows PowerShell's
    single-quote rule rather than ``subprocess.list2cmdline``'s, which
    leaves an apostrophe (``C:\\Users\\O'Brien``) unquoted.
    """
    if sys.platform == "win32":
        return "& " + " ".join(_powershell_quote(a) for a in argv)
    import shlex
    return shlex.join(argv)


def _in_virtualenv() -> bool:
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def pip_fix_commands(install_root: Path) -> list:
    """The pip commands that finish an update by hand, in the order
    :func:`apply_update` runs them."""
    cmds = [[sys.executable, "-m", "pip", "install", "-e", str(install_root)]]
    requirements = install_root / "requirements.txt"
    if requirements.is_file():
        cmds.append([sys.executable, "-m", "pip", "install", "-r", str(requirements)])
    return cmds


# pip prints str(OSError), which gives the filename as repr(): single quotes,
# or DOUBLE quotes when the path itself has an apostrophe (/home/o'brien).
_DENIED_PATH = re.compile(
    r"""Permission denied: ('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""")


def _denied_path(lines: list) -> Optional[str]:
    """The path from pip's ``Permission denied: '<path>'``, or None.

    None also for a path with a control character: decoding turns an
    escaped newline into a real one, and the path is quoted into the fix
    steps, whose indented lines Copy Fix Commands puts on the clipboard.
    """
    for ln in lines:
        m = _DENIED_PATH.search(ln)
        if m:
            try:
                path = ast.literal_eval(m.group(1))
            except (ValueError, SyntaxError):
                return None
            if not isinstance(path, str) or any(ord(c) < 0x20 or c == "\x7f" for c in path):
                return None
            return path
    return None


def _is_inside(path: str, root: str) -> bool:
    path, root = os.path.normpath(path), os.path.normpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _permission_step(lines: list) -> Optional[str]:
    """The ownership step for a POSIX permission error, or None.

    The chown is offered only for a path pip names INSIDE a virtualenv: a
    venv belongs to one user, while a system Python's prefix is /usr or
    /usr/local, and a path outside the environment (pip's cache, say) is
    not fixed by changing the environment's owner.
    """
    if sys.platform == "win32" or not any(
            "[Errno 13]" in ln or "Permission denied" in ln for ln in lines):
        return None
    denied = _denied_path(lines)
    if denied is None:
        return ("This user cannot write to a path pip needs. Check the "
                "ownership of the path in pip's error below.")
    if not _is_inside(denied, sys.prefix):
        return (f"This user cannot write to {denied}, which is outside the "
                "Python environment. Check who owns it (ls -ld) and give it "
                "back to your user if an earlier 'sudo' created it.")
    if not _in_virtualenv():
        return ("This user cannot write to the Python installation "
                f"({sys.prefix}), which is not a virtual environment. Do not "
                "change its ownership. Run PolyKybd Host from a virtual "
                "environment you own, or fix only the path named in pip's "
                "error below.")
    return ("This user cannot write to a file in the Python environment. An "
            "earlier 'sudo pip' often leaves files owned by root. Give them "
            "back to your user:\n"
            f'  sudo chown -R "$USER": {_shell_join([sys.prefix])}')


def _pip_failure_message(label: str, outcome: str, captured: list,
                         fix_cmds: list = (), locked: list = (),
                         download_dir: Optional[str] = None) -> str:
    """What a failed pip step tells the user: what state the install is in,
    how to finish it, then pip's own output.

    The new files are copied BEFORE pip runs, so the next start already runs
    the new version without the packages it added (field report 2026-10-05:
    1.15.0 started without uharfbuzz/freetype-py/fonttools). Saying "could not
    apply the update" reads as "still on the old version", which is wrong.

    ``locked`` are the Windows ``(src, dst)`` pairs that were in use and so
    not replaced. A successful install hands them to the relay; a failed one
    never reaches it, so the steps copy them by hand from the kept download.
    ``download_dir`` is that kept download; the last step says to delete it
    once the new version runs, since the relay that would have is never
    started.

    pip's ``ERROR:`` line comes last, after pages of progress, so the output
    keeps the tail. ``[notice]`` lines (a newer pip exists) are dropped: they
    sit below the error and pushed it out of the old 500-character slice.
    """
    lines = [ln for ln in captured if not ln.startswith("[notice]")]
    where = " in PowerShell" if sys.platform == "win32" else ""
    steps = []
    permission = _permission_step(lines)
    if permission:
        steps.append(permission)
    quit_first = "Quit PolyKybd Host, then "
    if locked:
        steps.append(
            f"{quit_first}copy the {len(locked)} file(s) that were in use"
            f"{where}:\n" + "\n".join(
                "  " + _shell_join(["Copy-Item", "-Force", "-LiteralPath", src,
                                    "-Destination", dst])
                for src, dst in locked))
        quit_first = ""
    if fix_cmds:
        lead = f"{quit_first}run{where}:" if quit_first else f"Then run{where}:"
        steps.append(lead + "\n" + "\n".join("  " + _shell_join(c) for c in fix_cmds))
    steps.append("Start PolyKybd Host again.")
    if locked and download_dir:
        # Prose, not an indented command: Copy Fix Commands pastes the
        # commands as one block, and a delete there would run even after a
        # failed Copy-Item and take the files needed to retry it.
        steps.append("Once PolyKybd Host runs the new version, delete the "
                     f"downloaded update folder {download_dir}.")

    if locked:
        msg = (f"Most of the new version's files are installed, but {len(locked)} "
               "file(s) were in use and could not be replaced, and pip could not "
               "install the Python packages the new version needs. PolyKybd Host "
               "may not start correctly until the steps below are done.")
    else:
        msg = ("The new version's files are installed, but pip could not install "
               "the Python packages it needs. PolyKybd Host runs the new version "
               "from its next start, and features that need the missing packages "
               "stay off until they are installed.")
    msg += f"\n\n{_FIX_HEADER}\n"
    msg += "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1))
    msg += f"\n\npip {label} {outcome}"
    if lines:
        msg += ":\n" + "\n".join(lines[-_PIP_TAIL_LINES:])
    return msg


class PipInstallError(RuntimeError):
    """A pip step of :func:`apply_update` failed after the files were copied.

    ``keeps_sources`` is True when the message tells the user to copy files
    out of the download, so the installer must not delete it."""

    def __init__(self, message: str, keeps_sources: bool = False):
        super().__init__(message)
        self.keeps_sources = keeps_sources


def fix_commands_from_message(message: str) -> str:
    """The shell commands from a :func:`_pip_failure_message`, one per line.

    The steps tell the user to quit the app, and the dialog goes with it, so
    the dialog offers these on their own to paste into a terminal. They are
    the two-space-indented lines of the steps block. The message crosses the
    control socket as a plain string, so this reads it back from the text;
    anything else (a download failure, say) yields "".
    """
    head = f"{_FIX_HEADER}\n"
    if head not in message:
        return ""
    steps = message.split(head, 1)[1].split("\n\n", 1)[0]
    return "\n".join(ln.strip() for ln in steps.splitlines()
                     if ln.startswith("  ") and ln.strip())


def _run_pip(args: list, label: str, line_cb=None, fix_cmds: list = (),
             locked: list = (), download_dir: Optional[str] = None) -> None:
    """Run `pip <args>` in the active interpreter; raise on failure.

    Streams stdout+stderr line by line.  Each non-empty line is passed to
    ``line_cb(line)`` when provided, so callers can surface it as UI feedback.
    ``fix_cmds`` and ``locked`` feed the steps the failure message lists.
    """
    def fail(outcome, captured):
        return PipInstallError(
            _pip_failure_message(label, outcome, captured, fix_cmds, locked,
                                 download_dir),
            keeps_sources=bool(locked))

    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "pip", *args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
    except (subprocess.SubprocessError, OSError) as e:
        raise fail(f"failed to run: {e}", []) from e
    captured = []
    try:
        for raw in proc.stdout:
            line = raw.rstrip()
            if line:
                captured.append(line)
                if line_cb:
                    line_cb(line)
        proc.wait()
    except (subprocess.SubprocessError, OSError) as e:
        raise fail(f"failed to run: {e}", captured) from e
    if proc.returncode != 0:
        err = fail(f"returned {proc.returncode}", captured)
        log.warning(str(err))
        raise err


# Win32 process-creation flags. Taken from `subprocess` where it defines them
# (Windows) and spelled out otherwise, so the values stay correct — and testable —
# on the platforms where the attributes simply don't exist.
WIN_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
WIN_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
WIN_CREATE_BREAKAWAY_FROM_JOB = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)


def detached_creationflags() -> int:
    """Windows creationflags for spawning a process that must OUTLIVE us.

    Every relaunch in the update chain (relay script, restarted GUI, restarted
    daemon) is spawned by a process that is about to exit, so the child must not
    stay bound to the parent's console or process group:

    - **DETACHED_PROCESS** — the child gets *no* console. Without it Windows
      either hands the child the dying parent's console (closing that window then
      sends CTRL_CLOSE and kills the freshly restarted app — the documented
      "console opens, closing it drops the connection" failure the autostart
      ``.bat`` wrapper avoids by using ``pythonw``) or, when the parent has no
      console of its own (the detached daemon), allocates a **brand new console
      window** for it. That is how a post-update daemon ended up owning a stray
      console window it then died with.
    - **CREATE_NEW_PROCESS_GROUP** — a Ctrl+C/Ctrl+Break in the old console
      cannot reach the new process.

    0 on non-Windows (``subprocess`` rejects a non-zero value there).
    Same pair :func:`polyhost.server.daemon_launch.spawn_headless_daemon` and the
    GUI's own relay spawn use.
    """
    if sys.platform != "win32":
        return 0
    return WIN_DETACHED_PROCESS | WIN_CREATE_NEW_PROCESS_GROUP


def detached_popen_kwargs() -> dict:
    """``subprocess.Popen`` kwargs for a relaunch that must outlive this process.

    stdio goes to DEVNULL: a DETACHED_PROCESS child has no console, so inheriting
    the parent's (soon-invalid) handles buys nothing. The app logs to its own
    files either way.

    ⚠️ On POSIX the child gets its own session (``setsid``). Without it the
    child stays in this process's process group. A macOS login launch runs
    the app as a launchd job (the LaunchAgent starts ``start_polyhost.sh``,
    which runs python as a child), and launchd kills every process left in
    the job's process group when the job ends. So the relaunch was killed
    within milliseconds of this process exiting, before it wrote one log
    line: "it did not start again after the update" (macOS 13, 1.17.48 ->
    1.19.11, 2026-11-06). The same group kill comes from a closing terminal
    (SIGHUP) or an IDE that ends the run. ``daemon_launch`` does the same for
    the spawned daemon.
    """
    kwargs = {
        "close_fds": False,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    flags = detached_creationflags()
    if flags:
        kwargs["creationflags"] = flags
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    return kwargs


def relaunch_executable(executable: Optional[str] = None) -> str:
    """The interpreter to relaunch the app with.

    On Windows prefer ``pythonw.exe`` next to the running interpreter: neither
    the tray GUI nor the daemon may own a console (see
    :func:`detached_creationflags`), and a restart inherits ``sys.executable`` —
    so a session that happened to start under ``python.exe`` would otherwise hand
    the console down to every future restart. Falls back to the current
    interpreter when there is no ``pythonw.exe`` beside it.
    """
    exe = Path(executable or sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "python.exe":
        windowless = exe.with_name("pythonw.exe")
        if windowless.exists():
            return str(windowless)
    return str(exe)


# On Windows the running process holds native DLLs (e.g. hidapi.dll) open,
# so shutil.copy2 fails with WinError 32 when trying to overwrite them.
# apply_update() collects those files and returns them; UpdateInstaller
# writes this script to the temp dir, launches it detached, then quits.
# The relay waits for the app to exit (releasing DLL handles), copies the
# remaining files, relaunches, and cleans up.
_RELAY_SCRIPT_TEMPLATE = """\
import shutil, subprocess, sys, time


def note(msg):
    # The relay runs detached with stdio on DEVNULL, so stderr goes nowhere —
    # leave the trace on disk next to the app's own startup log instead. This is
    # the last step of an update; a silent failure here reads as "the app never
    # came back" with nothing to go on.
    try:
        with open({log_path!r}, "a", encoding="utf-8") as fh:
            fh.write(f"[polyhost relay] {{msg}}\\n")
    except Exception:
        pass


for src, dst in {pairs!r}:
    for attempt in range(4):
        try:
            shutil.copy2(src, dst)
            break
        except Exception as e:
            if attempt < 3:
                time.sleep(2)
            else:
                note(f"failed to copy {{src}} -> {{dst}}: {{e}}")

note("relaunching " + " ".join({restart_args!r}))
try:
    # Break out of any job object we inherited (a VS Code debug session tears
    # its whole job down); a job that forbids it fails with ERROR_ACCESS_DENIED,
    # so fall back to the plain detached spawn. Mirrors updater.spawn_detached.
    subprocess.Popen({restart_args!r}, **dict({popen_kwargs!r},
                     creationflags={creationflags!r} | {breakaway!r}))
except OSError:
    subprocess.Popen({restart_args!r}, **{popen_kwargs!r})
shutil.rmtree({tmp_dir!r}, ignore_errors=True)
"""


def _write_relay_script(locked: list, tmp_dir: Path) -> Path:
    """Write a detached relay script that copies locked files after app exit.

    The relaunch it performs is the *last* step of a Windows update, so it uses
    the same detached/windowless spawn as :func:`restart_app` — the relay itself
    exits immediately afterwards, and a non-detached child would be left holding
    the relay's console (see :func:`detached_creationflags`).
    """
    restart_args = [relaunch_executable(), "-m", "polyhost", *sys.argv[1:]]
    script = tmp_dir / "_polyhost_relay.py"
    script.write_text(
        _RELAY_SCRIPT_TEMPLATE.format(
            pairs=locked,
            restart_args=restart_args,
            popen_kwargs=detached_popen_kwargs(),
            creationflags=detached_creationflags(),
            breakaway=WIN_CREATE_BREAKAWAY_FROM_JOB if sys.platform == "win32" else 0,
            # Where main_app's _setup_startup_logging writes (cwd-relative), so
            # the relay's lines land beside the launch trace they explain.
            log_path=str(Path("startup_log.txt").resolve()),
            tmp_dir=str(tmp_dir),
        ),
        encoding="utf-8",
    )
    return script


def apply_update(extracted_dir: Path, install_root: Path, line_cb=None,
                 download_dir: Optional[Path] = None) -> list:
    """Copy files from `extracted_dir` over `install_root`, then refresh deps.

    On Windows, native DLLs locked by the running process are skipped and
    returned as a list of ``(src, dst)`` string pairs for deferred copy via
    a relay script.  On other platforms the list is always empty.

    Runs ``pip install -e .`` to pick up ``setup.py`` changes and, if a
    ``requirements.txt`` is present, ``pip install -r requirements.txt``.
    ``line_cb``, when provided, is called with each non-empty pip output line.
    ``download_dir`` is the temp directory holding ``extracted_dir``, named
    in a failed install's cleanup step (default: ``extracted_dir``).
    """
    locked: list = []
    cleanup = str(download_dir or extracted_dir)

    def _copy2(src, dst):
        try:
            shutil.copy2(src, dst)
        except OSError as e:
            if sys.platform == "win32" and getattr(e, "winerror", None) == 32:
                locked.append((str(src), str(dst)))
                log.debug("Deferring locked file: %s", src)
            else:
                raise

    excluded = shutil.ignore_patterns(*EXCLUDES)
    src_root = Path(extracted_dir)

    def _ignore(directory, names):
        # The extraction already left the build-only paths out; this keeps a
        # tree extracted some other way from copying them.
        skip = set(excluded(directory, names))
        rel_dir = Path(directory).relative_to(src_root).as_posix()
        for name in names:
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if is_build_only(rel, os.path.isdir(os.path.join(directory, name))):
                skip.add(name)
        return skip

    shutil.copytree(
        extracted_dir,
        install_root,
        dirs_exist_ok=True,
        ignore=_ignore,
        copy_function=_copy2,
    )
    fix_cmds = pip_fix_commands(install_root)
    _run_pip(["install", "-e", str(install_root)], "install -e .", line_cb,
             fix_cmds, locked, cleanup)
    requirements = install_root / "requirements.txt"
    if requirements.is_file():
        _run_pip(["install", "-r", str(requirements)], "install -r requirements.txt",
                 line_cb, fix_cmds, locked, cleanup)
    return locked


def spawn_detached(argv):
    """Spawn ``argv`` so it survives this process going away. Returns the Popen.

    On top of :func:`detached_popen_kwargs` this *first* tries
    ``CREATE_BREAKAWAY_FROM_JOB``, because detaching the console is not enough
    when the parent lives inside a **job object** — a VS Code debug session, and
    some terminals, launch that way and tear the whole job down when the session
    ends, taking a plain child with it no matter how it was created. Job
    membership is inherited; breaking away is the only way out.

    A job that forbids breakaway fails the spawn with ``ERROR_ACCESS_DENIED``
    (WinError 5), so fall back to the plain detached spawn rather than not
    starting the app at all — the ordinary autostart/tray case is in no job and
    is unaffected either way (the flag is ignored outside a job).
    """
    kwargs = detached_popen_kwargs()
    if sys.platform == "win32":
        try:
            return subprocess.Popen(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
                argv, **{**kwargs,
                         "creationflags": kwargs["creationflags"] | WIN_CREATE_BREAKAWAY_FROM_JOB})
        except OSError as e:
            log.debug("Job breakaway refused (%s); spawning detached without it.", e)
    return subprocess.Popen(argv, **kwargs)  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit


Preflight = namedtuple("Preflight", ["name", "ok", "blocking", "detail"])


def preflight() -> list:
    """Check — BEFORE anything is downloaded or overwritten — that an update can
    apply *and* that the app can come back afterwards.

    The second half is the one that bites: an update that copies perfectly and
    then fails to relaunch looks exactly like "the app never came back", and by
    then the tree is already rewritten. So this also reports the things the
    *restart* depends on (the relaunch interpreter, the autostart entry), not
    only the things the *copy* depends on.

    Returns a list of :class:`Preflight` findings. ``blocking`` marks the ones
    that make the update impossible (nothing has changed yet, so the caller can
    still abort cleanly); the rest are warnings worth showing the user.
    """
    findings = []

    try:
        findings.append(Preflight("install dir", True, True, f"writable: {get_install_root()}"))
    except NotWritableError as e:
        findings.append(Preflight("install dir", False, True, f"not writable: {e}"))
    except Exception as e:  # noqa: BLE001 — report, never raise out of a check
        findings.append(Preflight("install dir", False, True, f"{type(e).__name__}: {e}"))

    # The download + extract land here before a single install file is touched.
    # Probe by actually creating a directory rather than asking os.access(): on
    # Windows that reflects only the read-only attribute, not ACLs — and quota
    # or policy can fail the real mkdtemp() the installer does moments later.
    tmp = tempfile.gettempdir()
    try:
        probe = tempfile.mkdtemp(prefix="polyhost-preflight-")
        shutil.rmtree(probe, ignore_errors=True)
        findings.append(Preflight("temp dir", True, True, tmp))
    except OSError as e:
        findings.append(Preflight("temp dir", False, True, f"not usable: {tmp} ({e})"))

    exe = Path(relaunch_executable())
    if not exe.exists():
        findings.append(Preflight("relaunch interpreter", False, False, f"missing: {exe}"))
    elif sys.platform == "win32" and exe.name.lower() != "pythonw.exe":
        # Not fatal, but the restart then owns a console window — and closing
        # that window kills the app right after it came back.
        findings.append(Preflight("relaunch interpreter", False, False,
                                  f"{exe} (no pythonw.exe beside it — the restarted "
                                  f"app will own a console window)"))
    else:
        findings.append(Preflight("relaunch interpreter", True, False, str(exe)))

    try:
        from polyhost.services.add_to_startup import get_autostart_status
        status = get_autostart_status()
        findings.append(Preflight("autostart entry", status != "none", False, status))
    except Exception as e:  # noqa: BLE001
        findings.append(Preflight("autostart entry", False, False,
                                  f"could not read: {type(e).__name__}: {e}"))

    return findings


def preflight_blockers(findings) -> list:
    """The findings that make an update impossible (as opposed to a warning)."""
    return [f for f in findings if not f.ok and f.blocking]


def restart_app(new_process: bool = False) -> None:
    """Re-exec the app. Uses subprocess+exit on Windows (execv argv issues).

    ``new_process=True`` skips ``os.execv`` and spawns a detached child with a
    NEW pid, then exits. Only if that spawn raises ``OSError`` does it fall back
    to ``os.execv``, which keeps the pid. A tray process needs this: Qt's D-Bus tray icon
    registers ``org.kde.StatusNotifierItem-<pid>-<n>``, so an in-place execv
    re-registers the exact name the old image just released, and GNOME's
    AppIndicator extension then shows no icon at all. The process runs on, so
    the forwarder kept forwarding with no tray (2026-10-13, Ubuntu 24.04 X11;
    a manual launch of the same build, new pid, got its icon). The headless
    daemon keeps execv: it has no tray, and its single-try endpoint claim
    prefers no overlap.

    On POSIX we prefer ``os.execv`` (replaces the process in place), but it can
    fail transiently — e.g. ``ETXTBSY`` right after ``pip install -e .`` rewrote
    the package files, or under resource pressure. Because callers invoke this
    *after* they have already asked the app to quit, a raised ``execv`` would
    otherwise leave the app dead with no relaunch ("not starting up again after
    the update"). So fall back to spawning a detached child + exiting, which
    always brings the app back.

    On Windows the relaunch is **detached and windowless** (see
    :func:`detached_creationflags` / :func:`relaunch_executable`): a child left
    in the exiting parent's console is killed with that console, which is the
    other way the app fails to come back after an update.
    """
    args = [relaunch_executable(), "-m", "polyhost", *sys.argv[1:]]
    log.info("Restarting: %s", args)
    if sys.platform == "win32":
        spawn_detached(args)
        sys.exit(0)
    if new_process:
        try:
            spawn_detached(args)
        except OSError as e:
            # A fork can fail (EAGAIN). execv keeps the pid and so may leave the
            # tray without an icon, but a running app beats none at all.
            log.warning("Detached relaunch failed (%s); re-executing in place.", e)
        else:
            sys.exit(0)
    try:
        os.execv(args[0], args)
    except OSError as e:
        log.warning("os.execv failed (%s); falling back to a subprocess relaunch.", e)
        # `args` is built above from our own resolved interpreter, the literal
        # "-m polyhost" and this process's own argv, and is passed as a list with
        # no shell — there is no shell for anything to be injected into.
        # Detached like every other relaunch: this process exits next, and a
        # child left in its process group dies with a launchd job or a closing
        # terminal (see detached_popen_kwargs).
        spawn_detached(args)
        sys.exit(0)


def _fire(cb, *args):
    """Invoke ``cb(*args)`` if it is not None. Callbacks run on the worker thread.

    A None callback is silently skipped, so call sites only wire up the events
    they care about.
    """
    if cb is not None:
        cb(*args)


class UpdateChecker(threading.Thread):
    """Background thread that polls GitHub for host and firmware updates.

    Callbacks fire on this thread (not the caller's), so consumers that touch
    GUI state must marshal back to their own loop. They mirror the previous Qt
    signals one-to-one:

    - ``on_update_available(ReleaseInfo)`` — newer host release found
    - ``on_fw_up_available(FwUpReleaseInfo)`` — newer firmware release found
    - ``on_host_no_update()`` — host check found no newer release
    - ``on_fw_no_update(blocked)`` — no flashable firmware update. ``blocked`` is
      None when the keyboard is genuinely current, or a ``FwUpBlocked`` when a
      newer release exists but has no .bin to flash.
    - ``on_error(str)`` — host/firmware check failed (network/API)
    - ``on_finished()`` — the run is over, whatever it found. Fires last, once.
    """

    def __init__(self, current_fw_version: str = None, *,
                 on_update_available=None, on_fw_up_available=None,
                 on_host_no_update=None, on_fw_no_update=None, on_error=None,
                 on_finished=None):
        super().__init__(daemon=True)
        self._current_fw_version = current_fw_version
        self._on_update_available = on_update_available
        self._on_fw_up_available = on_fw_up_available
        self._on_host_no_update = on_host_no_update
        self._on_fw_no_update = on_fw_no_update
        self._on_error = on_error
        self._on_finished = on_finished

    @property
    def checks_firmware(self):
        """Whether this run asks about firmware (it had a version to compare)."""
        return bool(self._current_fw_version)

    def run(self):
        try:
            self._check()
        finally:
            _fire(self._on_finished)

    def _check(self):
        host_release = None
        fw_release   = None

        try:
            host_release = check_latest()
        except UpdateCheckError as e:
            log.warning("Host update check failed: %s", e)
            _fire(self._on_error, str(e))
        except Exception as e:  # noqa: BLE001
            log.exception("Host update check crashed")
            _fire(self._on_error, str(e))

        # Always fire host_no_update so the caller can reset its UI.  The error
        # callback fires first when the check failed, letting callers distinguish
        # "API/network error" from "genuinely no newer version".
        if host_release:
            _fire(self._on_update_available, host_release)
        else:
            _fire(self._on_host_no_update)

        if self._current_fw_version:
            try:
                fw_release = check_fw_latest(self._current_fw_version)
            except UpdateCheckError as e:
                log.warning("Firmware update check failed: %s", e)
                _fire(self._on_error, str(e))
            except Exception as e:  # noqa: BLE001
                log.exception("Firmware update check crashed")
                _fire(self._on_error, str(e))

            # Only a real FwUpReleaseInfo is flashable. FwUpBlocked ("newer, but
            # no .bin") is truthy, so dispatch on the type, not on truthiness —
            # it rides the no-update callback as an explanatory payload.
            if isinstance(fw_release, FwUpReleaseInfo):
                _fire(self._on_fw_up_available, fw_release)
            else:
                _fire(self._on_fw_no_update, fw_release)


class UpdateInstaller(threading.Thread):
    """Background thread that downloads, extracts, and applies an update.

    Callbacks fire on this thread; they mirror the previous Qt signals:

    - ``on_progress(int, str)`` — percent (``-1`` = indeterminate) + message
    - ``on_finished_ok()`` — update applied, no locked files
    - ``on_relay_needed(str)`` — path to the Windows locked-file relay script
    - ``on_failed(str)`` — install failed
    """

    def __init__(self, release: ReleaseInfo, *,
                 on_progress=None, on_finished_ok=None,
                 on_relay_needed=None, on_failed=None):
        # NON-daemon: run() rewrites the install tree in place
        # (copytree dirs_exist_ok) and runs pip; a daemon thread killed at
        # interpreter exit mid-apply would leave the package half-updated.
        # As a non-daemon thread the process stays alive until the install
        # finishes (it ends in a restart/relay handoff anyway). The checker
        # and fw-downloader stay daemon — their work is interruptible.
        super().__init__(daemon=False)
        self.release = release
        self._on_progress = on_progress
        self._on_finished_ok = on_finished_ok
        self._on_relay_needed = on_relay_needed
        self._on_failed = on_failed

    def run(self):
        # Preflight FIRST: nothing has been downloaded or overwritten yet, so a
        # blocker here aborts with the install tree untouched. Every entry is
        # logged; warnings also go out as progress lines so they show up in the
        # tray dialog and in `polyctl update install`, not only in the log.
        findings = preflight()
        for f in findings:
            (log.info if f.ok else (log.error if f.blocking else log.warning))(
                "Update preflight — %s: %s", f.name, f.detail)
        blockers = preflight_blockers(findings)
        if blockers:
            _fire(self._on_failed, MSG_PREFLIGHT_FAILED.format(
                details="; ".join(f"{f.name}: {f.detail}" for f in blockers)))
            return
        for f in findings:
            if not f.ok:
                _fire(self._on_progress, -1, MSG_PREFLIGHT_WARNING.format(name=f.name, detail=f.detail))

        try:
            install_root = get_install_root()
        except NotWritableError as e:
            _fire(self._on_failed, MSG_INSTALL_DIR_NOT_WRITABLE.format(error=e))
            return

        # Use mkdtemp (not TemporaryDirectory context manager) so that on Windows
        # we can leave the directory alive for the relay script to consume. It
        # needs its own guard: preflight probes the temp dir but cannot reserve
        # it, and a raise out here would end the installer thread without ever
        # firing on_failed — leaving the tray's progress dialog up forever.
        try:
            tmp_dir = Path(tempfile.mkdtemp(prefix="polyhost-update-"))
        except OSError as e:
            log.exception("Could not create the update temp dir")
            _fire(self._on_failed, MSG_NO_TEMP_DIR.format(error=e))
            return
        try:
            _fire(self._on_progress, 0, MSG_STARTING_DOWNLOAD)
            extracted = download_and_extract(
                self.release.tarball_url, tmp_dir,
                progress_cb=lambda pct: _fire(self._on_progress, pct, MSG_DOWNLOADING_VERSION.format(
                    version=self.release.version)),
            )
            _fire(self._on_progress, -1, MSG_APPLYING_UPDATE)
            locked = apply_update(
                extracted, install_root,
                line_cb=lambda line: _fire(self._on_progress, -1, line),
                download_dir=tmp_dir,
            )
            # The tree now holds the release, but a cloned install's .git still
            # names the commit it was cloned at; the marker is what says so.
            build_info.write_release_marker(
                install_root, self.release.tag, self.release.version,
                self.release.published_at, self.release.name)
        except Exception as e:  # noqa: BLE001
            log.exception("Update install failed")
            # A pip failure with files still in use leaves Copy-Item steps that
            # read from this download, so it has to outlive the dialog.
            if getattr(e, "keeps_sources", False):
                log.info("Keeping %s for the manual copy steps", tmp_dir)
            else:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            _fire(self._on_failed, str(e))
            return

        try:
            if locked:
                relay_path = _write_relay_script(locked, tmp_dir)
                log.info("Relay script written for %d locked file(s): %s", len(locked), relay_path)
                # Do NOT clean up tmp_dir — relay script needs the source files and
                # will delete the directory itself after copying them.
                _fire(self._on_relay_needed, str(relay_path))
            else:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                _fire(self._on_finished_ok)
        except Exception as e:  # noqa: BLE001
            log.exception("Preparing relay install failed")
            shutil.rmtree(tmp_dir, ignore_errors=True)
            _fire(self._on_failed, str(e))


def discard_fw_download(bin_path: str) -> None:
    """Remove a downloaded firmware image AND its detached signature.

    The two are one deliverable — ``hid_fw_up`` finds the signature only by
    sitting beside the image — so every path that discards the .bin (cancel,
    failure, post-flash cleanup) has to take the .sig with it. A leftover
    ``<bin>.sig`` in the temp dir is harmless on its own, but the pairing is
    easy to half-implement, hence one helper rather than three call sites.
    Best-effort: never raises."""
    if not bin_path:
        return
    for path in (bin_path, bin_path + ".sig"):
        try:
            if os.path.exists(path):
                os.unlink(path)
        except OSError as e:  # noqa: BLE001 — best-effort temp cleanup
            log.warning("Could not remove temp firmware file %s: %s", path, e)


class FwUpDownloader(threading.Thread):
    """Download a firmware .bin from a GitHub release asset URL to a temp file.

    Callbacks fire on this thread; they mirror the previous Qt signals:

    - ``on_progress(int, str)`` — percent + message
    - ``on_finished(bool, str, str)`` — (ok, error_or_empty, bin_path_or_empty)

    ⚠️ **The detached signature is part of the download, not an extra.**
    ``hid_fw_up`` looks for the signature at ``<bin>.sig`` *beside the image*,
    so fetching only the .bin makes an officially signed release indistinguishable
    from a self-built one: the enforcing firmware raises the physical A/ACCEPT
    prompt, and the tray flow — which never asks the user to touch the keyboard —
    simply stops (field, 2026-08-05). Hence the sig lands at ``tmp_path + ".sig"``,
    and a release that advertises a ``sig_url`` we then fail to fetch is a **failed
    download**, not a silent downgrade to unsigned.
    """

    def __init__(self, release: FwUpReleaseInfo, *,
                 on_progress=None, on_finished=None, cancel_flag: list = None):
        super().__init__(daemon=True)
        self.release = release
        self._on_progress = on_progress
        self._on_finished = on_finished
        # Optional single-element list; set cancel_flag[0] = True to abort. The
        # download only writes to a temp file — nothing reaches the keyboard —
        # so aborting mid-download is always safe.
        self._cancel_flag = cancel_flag

    def _cancelled(self) -> bool:
        return self._cancel_flag is not None and self._cancel_flag[0]

    def _fetch_signature(self, sig_url: str, sig_path: str):
        """Download the 64-byte detached signature to ``sig_path``.

        Small enough to buy outright — no streaming, no progress percentage."""
        with requests.get(
            sig_url, headers={"User-Agent": USER_AGENT}, timeout=HTTP_TIMEOUT * 2
        ) as r:
            r.raise_for_status()
            data = r.content
        if len(data) != FW_SIG_LEN:
            # A 404 page or a truncated proxy read would otherwise be written out
            # as a "signature" and rejected far later, by the keyboard.
            raise ValueError(
                f"signature is {len(data)} bytes, expected {FW_SIG_LEN}")
        with open(sig_path, "wb") as f:
            f.write(data)

    @staticmethod
    def _is_transient(exc: Exception) -> bool:
        """A timeout, a dropped connection or a 5xx may pass on a second try.

        A 4xx or a wrong-length body will not, so those fail at once."""
        if isinstance(exc, (requests.Timeout, requests.ConnectionError)):
            return True
        if isinstance(exc, requests.HTTPError):
            resp = exc.response
            return resp is not None and resp.status_code >= 500
        return False

    def _fetch_signature_with_retry(self, sig_url: str, sig_path: str):
        """``_fetch_signature`` with up to ``len(SIG_RETRY_DELAYS)`` retries."""
        for attempt in range(len(SIG_RETRY_DELAYS) + 1):
            try:
                self._fetch_signature(sig_url, sig_path)
                return
            except Exception as e:  # noqa: BLE001
                if attempt >= len(SIG_RETRY_DELAYS) or not self._is_transient(e):
                    raise
                delay = SIG_RETRY_DELAYS[attempt]
                log.warning("Firmware signature download attempt %d failed (%s); "
                            "retrying in %.0f s", attempt + 1, e, delay)
                # The wait can reach 30 s: say so, or the dialog looks stuck at 100 %.
                _fire(self._on_progress, 100, MSG_SIG_RETRYING.format(
                    seconds=int(delay), attempt=attempt + 2,
                    total=len(SIG_RETRY_DELAYS) + 1))
            # Sleep in slices so Cancel still answers within ~0.1 s.
            deadline = time.monotonic() + delay
            while time.monotonic() < deadline:
                if self._cancelled():
                    raise _DownloadCancelled()
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
            if self._cancelled():
                raise _DownloadCancelled()
            # The wait is over: replace the countdown before the request starts.
            _fire(self._on_progress, 100, MSG_SIG_ATTEMPT.format(
                attempt=attempt + 2, total=len(SIG_RETRY_DELAYS) + 1))
            # Again after the callback: a Cancel pressed while it ran must not
            # start one more request.
            if self._cancelled():
                raise _DownloadCancelled()

    def run(self):
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="polykybd-fw-", suffix=".bin", delete=False
            ) as tmp:
                tmp_path = tmp.name
                _fire(self._on_progress, 0, MSG_CONNECTING)
                with requests.get(
                    self.release.bin_url,
                    headers={"User-Agent": USER_AGENT},
                    stream=True,
                    timeout=HTTP_TIMEOUT * 6,
                ) as r:
                    r.raise_for_status()
                    total = int(r.headers.get("Content-Length") or 0)
                    written = 0
                    for chunk in r.iter_content(DOWNLOAD_CHUNK):
                        if self._cancelled():
                            raise _DownloadCancelled()
                        if not chunk:
                            continue
                        tmp.write(chunk)
                        written += len(chunk)
                        if total:
                            pct = int(written * 100 / total)
                            _fire(self._on_progress, pct, MSG_DOWNLOADING_FW_OF.format(
                                done=written // 1024, total=total // 1024))
                        else:
                            _fire(self._on_progress, 0, MSG_DOWNLOADING_FW.format(done=written // 1024))
        except _DownloadCancelled:
            # Expected user abort — clean up the partial file quietly (no traceback).
            discard_fw_download(tmp_path)
            log.info("Firmware download cancelled by user.")
            _fire(self._on_finished, False, MSG_DOWNLOAD_CANCELLED, "")
            return
        except Exception as e:  # noqa: BLE001
            log.exception("Firmware download failed")
            discard_fw_download(tmp_path)
            _fire(self._on_finished, False, str(e), "")
            return

        # The detached signature, fetched to <bin>.sig where hid_fw_up expects it.
        if self._cancelled():
            # Cancel pressed as the image finished: honour it here rather than
            # letting the (unabortable, single-GET) signature fetch run first.
            discard_fw_download(tmp_path)
            log.info("Firmware download cancelled by user.")
            _fire(self._on_finished, False, MSG_DOWNLOAD_CANCELLED, "")
            return

        sig_url = getattr(self.release, "sig_url", "")
        if sig_url:
            _fire(self._on_progress, 100, MSG_DOWNLOADING_SIG)
            try:
                self._fetch_signature_with_retry(sig_url, tmp_path + ".sig")
            except _DownloadCancelled:
                discard_fw_download(tmp_path)
                log.info("Firmware download cancelled by user.")
                _fire(self._on_finished, False, MSG_DOWNLOAD_CANCELLED, "")
                return
            except Exception as e:  # noqa: BLE001
                log.exception("Firmware signature download failed")
                discard_fw_download(tmp_path)
                _fire(self._on_finished, False, MSG_SIG_DOWNLOAD_FAILED.format(error=e), "")
                return
        else:
            # No .sig on the release: an unsigned build (CI without the signing
            # secret). Flashing proceeds — the keyboard will ask for the physical
            # A/ACCEPT confirmation — but say so, because the difference is
            # otherwise invisible until the keycaps change.
            log.warning("Firmware release %s advertises no .bin.sig — the keyboard "
                        "will ask for on-key confirmation.", self.release.tag)
        _fire(self._on_finished, True, "", tmp_path)


UF2_MAGIC_START0 = 0x0A324655   # "UF2\n", the first word of every UF2 block


def default_download_dir() -> Path:
    """Where a file meant for the user goes: ``~/Downloads`` when it exists.

    The recovery ``.uf2`` must land somewhere the user can drag it from, so not
    the temp dir the update flow uses."""
    downloads = Path.home() / "Downloads"
    return downloads if downloads.is_dir() else Path.home()


class FwUf2Downloader(threading.Thread):
    """Download the newest firmware release's ``.uf2`` for a manual BOOTSEL flash.

    The recovery path for a half that cannot be updated over HID (see
    ``device/split_link.py``): such a half may be on any firmware, or none, so
    this takes the newest release whatever the keyboard reports.

    Callbacks fire on this thread:

    - ``on_finished(bool, str, str, str)`` — (ok, error_or_empty, uf2_path,
      release_page_url). The page URL is set whenever the release was found, so a
      failed download can still send the user there.
    """

    def __init__(self, dest_dir: Optional[Path] = None, *, on_finished=None):
        super().__init__(daemon=True)
        self._dest_dir = Path(dest_dir) if dest_dir else default_download_dir()
        self._on_finished = on_finished
        # Which checks this download passed: CHECK_LENGTH when the whole body
        # arrived, CHECK_SHA256 when the release has a digest and it matched.
        # Complete before on_finished is called.
        self.checks_passed = frozenset()
        # (release tag, asset name) once the release is known, else None. It
        # names the file for a caller that remembers a refusal; the page URL
        # can be missing or the general ".../releases/latest".
        self.asset = None

    def run(self):
        page = f"https://github.com/{FW_REPO}/releases/latest"
        passed = set()
        try:
            # check_fw_latest() answers "is there something newer than X", so ask
            # against 0: every published release is newer. Its log line will read
            # "0 -> <version>"; this one says why.
            log.info("Firmware recovery: looking up the newest release's .uf2.")
            release = check_fw_latest("0", skipped_notes=False, offer_older=False)
            if release is None:
                raise UpdateCheckError("no firmware release found")
            page = getattr(release, "html_url", "") or page
            url = getattr(release, "uf2_url", "")
            if not url:
                raise UpdateCheckError(
                    f"release {release.version} has no firmware .uf2")
            name = os.path.basename(url.split("?", 1)[0]) or f"polykybd-{release.version}.uf2"
            self.asset = (release.tag, name)
            dest = self._dest_dir / name
            part = dest.with_name(dest.name + ".part")
            # stream=True: without it requests reads the body inside get(), and
            # a body that ends early raises there, outside the handler below.
            with requests.get(url, headers={"User-Agent": USER_AGENT},
                              timeout=HTTP_TIMEOUT * 6, stream=True) as r:
                r.raise_for_status()
                announced = announced_length(r.headers)
                try:
                    data = r.content
                except _BODY_CUT_SHORT as e:
                    # The HTTP client found the body shorter than announced, or
                    # not decodable: the same refusal as a wrong length, not a
                    # connection failure.
                    log.error("Download check FAILED for %s: the body ended early "
                              "(%s). The file is not used.", name, e)
                    raise DownloadIntegrityError(
                        MSG_DOWNLOAD_INCOMPLETE.format(name=name)) from e
            check_complete(len(data), announced, name)
            # The HTTP client read the body to its end without an error, and
            # the byte count matches where one was announced. A response
            # without Content-Length (chunked) passes on the first part alone.
            passed.add(CHECK_LENGTH)
            # A proxy error page saved as .uf2 would be silently ignored by the
            # boot ROM, which is exactly the "half stays dark" state this is
            # meant to fix. Check the container before handing it over.
            if len(data) < 512 or len(data) % 512 or \
                    int.from_bytes(data[:4], "little") != UF2_MAGIC_START0:
                raise ValueError(f"the download is not a UF2 file ({len(data)} bytes)")
            # The boot ROM checks no signature, so this file gets the checksum
            # comparison (the .bin of the HID update is verified by the keyboard).
            if check_sha256(hashlib.sha256(data).hexdigest(),
                            published_sha256(FW_REPO, release.tag, name), name):
                passed.add(CHECK_SHA256)
            self.checks_passed = frozenset(passed)
            self._dest_dir.mkdir(parents=True, exist_ok=True)
            with open(part, "wb") as f:
                f.write(data)
            os.replace(part, dest)
        except Exception as e:  # noqa: BLE001 — reported to the dialog, not raised
            log.warning("Firmware .uf2 download failed: %s", e)
            _fire(self._on_finished, False, str(e), "", page)
            return
        log.info("Firmware recovery: saved %s (%d bytes).", dest, len(data))
        _fire(self._on_finished, True, "", str(dest), page)
