"""The language sets: which built-in languages a keyboard's LANG_SET_VERSION means.

res/lang_sets.json is a byte-identical copy of qmk_firmware
keyboards/polykybd/lang/lang_sets.json. The sets are append-only: set N is the codes of
sets 1..N concatenated, in the firmware's order. The keyboard reports its set version
and a CRC32 of its code list (cmd 53, protocol v46). When both match a set here, the
host uses this list and does not read it from the keyboard.
"""
import json
import re
import logging
import os
import zlib

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "res", "lang_sets.json")

_cache = None
_tag_cache = None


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


# A language tag (protocol v47, cmd 53 ops 2 and 3): language (ISO 639, 2 or 3 letters),
# an optional script (ISO 15924), the country (ISO 3166 alpha-2). On the wire it is 9
# bytes: language 3, script 4, country 2, each NUL-padded. "haw-US", "sr-Latn-RS".
TAG_BYTES = 9
TAG_RE = re.compile(r"([a-z]{2,3})(?:-([A-Z][a-z]{3}))?-([A-Z]{2})")   # used with fullmatch()


def tag_record(tag):
    """The 9-byte wire record of a tag; ValueError when it is not one."""
    m = TAG_RE.fullmatch(tag)
    if not m:
        raise ValueError(f"{tag!r} is not a language tag")
    lang, script, country = m.group(1), m.group(2) or "", m.group(3)
    return (lang.ljust(3, "\0") + script.ljust(4, "\0") + country).encode("ascii")


def tag_from_record(raw):
    """A 9-byte wire record -> its tag, or None when the bytes are not a tag."""
    raw = bytes(raw)
    if len(raw) != TAG_BYTES:
        return None
    try:
        lang = raw[0:3].rstrip(b"\0").decode("ascii")
        script = raw[3:7].rstrip(b"\0").decode("ascii")
        country = raw[7:9].decode("ascii")
    except UnicodeDecodeError:
        return None
    tag = f"{lang}-{script}-{country}" if script else f"{lang}-{country}"
    if not TAG_RE.fullmatch(tag) or tag_record(tag) != raw:
        return None
    return tag


def tag_crc32(tags):
    """CRC-32 (zlib) over the tags as 9-byte records, back to back, as the firmware
    computes LANG_SET_TAG_CRC32."""
    return zlib.crc32(b"".join(tag_record(t) for t in tags)) & 0xFFFFFFFF


def load_tags(path=None):
    """{version: [tag, ...]} of the sets that list tags, checked against their
    tag_crc32 pins; a set without tags is left out."""
    with open(path or PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    out, all_tags = {}, []
    for s in data["sets"]:
        tags = [str(t) for t in s.get("tags") or []]
        if not tags:
            break
        if len(tags) != len(s["add"]):
            raise ValueError(f"set {s['version']}: {len(s['add'])} codes, {len(tags)} tags")
        all_tags += tags
        if int(str(s.get("tag_crc32")), 16) != tag_crc32(all_tags):
            raise ValueError(f"set {s['version']} does not match its pinned tag_crc32")
        out[int(s["version"])] = list(all_tags)
    return out


def _tags():
    global _tag_cache
    if _tag_cache is None:
        try:
            _tag_cache = load_tags()
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as e:
            logging.getLogger("PolyHost").warning("Could not read the tags of %s: %s", PATH, e)
            _tag_cache = {}
    return _tag_cache


def known_tags(version, crc, count, tags=None):
    """The built-in tags of set `version` when this host has them and their count and
    tag CRC match the keyboard's; None otherwise (read them from the keyboard)."""
    got = (_tags() if tags is None else tags).get(version)
    if got is None or len(got) != count or tag_crc32(got) != crc:
        return None
    return got


def newest_version(sets=None):
    sets = _sets() if sets is None else sets
    return sets[-1][0] if sets else 0
