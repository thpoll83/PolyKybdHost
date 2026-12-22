"""Outputs of a user language: what a key types, next to the legend it shows.

Pure except for the store at the end. A key description (services/user_languages.py)
takes an optional "output", one entry per legend variant:

    {"KC_Q": {"normal": "ŧ", "shift": "Ŧ", "output": "legend"},
     "KC_W": {"normal": "z", "output": {"normal": {"remap": "KC_Z"}}},
     "KC_E": {"normal": "x", "output": {"normal": {"unicode": "ks"}}},
     "KC_QUOTE": {"output": {"normal": {"dead": "\\u0301"}}}}

- "legend" types the characters of the legend. For the whole key it covers every
  variant with a legend.
- {"unicode": text} types up to three characters that differ from the legend.
- {"remap": key, "mods": [...]} sends another key, with "shift" and/or "altgr".
- {"dead": mark} arms a combining mark (U+0300..U+036F) for the next key. Without a
  legend the keycap shows the dead-key glyph of that mark.
- A variant without an entry sends the physical key, as a language without outputs does.

The encoded form is what the keyboard stores (firmware base/user_lang_output.h): magic,
version and length (8 B), 2 bits per cell for the kind (54 B), the remaps, the overrides, a
CRC32.

A keyboard before protocol 52 does not store outputs. For it the host keeps them in a file
per language, named after the tag and the CRC32 of the legends, so outputs never apply to
other legends. A keyboard that can store them gets them from that file at the next connect.
"""

from __future__ import annotations

import contextlib
import os
import struct
import unicodedata
import zlib
from functools import lru_cache

from polyhost.device.command_ids import UserLang
from polyhost.services import user_languages
from polyhost.services.user_languages import MAX_CODEPOINTS, VARIANT_NAMES, UserLanguageError

UNICODE, REMAP, DEAD = 1, 2, 3          # 0: the physical key
MODS = {"shift": 0x02, "altgr": 0x40}   # the HID modifier bits of left Shift and right Alt
MAGIC = b"PKLO"
VERSION = 1
SECTOR_BYTES = 4096
_CELLS = UserLang.KEYS * UserLang.VARIANTS
_KIND_BYTES = _CELLS // 4
_HEADER = struct.Struct("<4sHH")
KEYCODES = range(0x04, 0xA5)           # HID keyboard page, without the modifiers
STORE_DIR = "user_language_outputs"

#: Combining mark -> the firmware's dead-key glyph (lang/lut/named_glyphs.yaml, DK_*).
DEAD_GLYPHS = {mark: chr(0x10004E + i) for i, mark in enumerate(
    "\u0301\u0300\u0308\u0302\u0303\u030A\u030C\u0306\u030B\u0328\u0327\u0307\u0304")}


@lru_cache(maxsize=1)
def _mark_glyphs() -> dict:
    """Private-use glyph of a mark on a dotted circle -> the mark it stands for
    (DEVA_DC_094D is U+E113 and types U+094D)."""
    import json
    from polyhost.services import preview_data
    data = json.loads((preview_data.PREVIEW_DIR / "named_glyphs.json").read_text(encoding="utf-8"))
    return {chr(cps[0]): chr(int(name.rsplit("_", 1)[1], 16))
            for name, cps in data["named"].items() if "_DC_" in name}


def typed_text(legend: str) -> str | None:
    """The characters a cell with this legend types, None when a glyph has none."""
    text = "".join(_mark_glyphs().get(ch, ch) for ch in legend)
    return None if any(unicodedata.category(ch) == "Co" for ch in text) else text


def _keycode(name, where: str) -> int:
    from polyhost.device.keys import KeyCode
    try:
        value = KeyCode[str(name).strip().upper()].value
    except KeyError:
        raise UserLanguageError(f"{where}: unknown key {name!r} in remap") from None
    if value not in KEYCODES:
        raise UserLanguageError(f"{where}: remap cannot send {name}; use a basic key such as KC_Z")
    return value


@lru_cache(maxsize=1)
def _keycode_names() -> dict:
    from polyhost.device.keys import KeyCode
    out = {}
    for kc in KeyCode:
        out.setdefault(kc.value, kc.name)
    return out


def _is_mark(mark) -> bool:
    """One combining mark, as a dead key takes it."""
    return isinstance(mark, str) and len(mark) == 1 and "\u0300" <= mark <= "\u036F"


def _is_typable(text: str) -> bool:
    """1 to MAX_CODEPOINTS characters, no control, private-use or surrogate ones."""
    return 0 < len(text) <= MAX_CODEPOINTS and not any(
        ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 or unicodedata.category(c) in ("Co", "Cs")
        for c in text)


def _cell(spec, legend: str, where: str):
    """(kind, payload, legend) of one variant. The payload is the override text or None
    (UNICODE, DEAD), or (keycode, modifier bits) (REMAP)."""
    if spec == "legend":
        if not legend:
            raise UserLanguageError(f"{where}: output \"legend\" needs a legend")
        if typed_text(legend) is None:
            raise UserLanguageError(f"{where}: the legend is a symbol that types no character; "
                                    "give {\"unicode\": ...} or {\"dead\": ...}")
        # The keyboard types the code points of the legend. A mark glyph is a private-use
        # one, so its mark is stored (merge() gives "legend" again).
        return UNICODE, None if typed_text(legend) == legend else typed_text(legend), legend
    if not isinstance(spec, dict) or len(set(spec) & {"unicode", "remap", "dead"}) != 1 \
            or set(spec) - {"unicode", "remap", "dead", "mods"} or ("mods" in spec and "remap" not in spec):
        raise UserLanguageError(f"{where}: an output is \"legend\", {{\"unicode\": text}}, "
                                "{\"remap\": key, \"mods\": [...]} or {\"dead\": mark}")
    if "remap" in spec:
        mods = spec.get("mods", [])
        if not isinstance(mods, list) or any(not isinstance(m, str) or m not in MODS for m in mods):
            raise UserLanguageError(f"{where}: mods is a list of {', '.join(MODS)}")
        bits = 0
        for m in mods:
            bits |= MODS[m]
        return REMAP, (_keycode(spec["remap"], where), bits), legend
    if "dead" in spec:
        mark = spec["dead"]
        if not _is_mark(mark):
            raise UserLanguageError(f"{where}: dead takes one combining mark, U+0300 to U+036F")
        glyph = DEAD_GLYPHS.get(mark)
        legend = legend or glyph
        if not legend:
            raise UserLanguageError(f"{where}: the keyboard has no dead-key glyph for "
                                    f"U+{ord(mark):04X}; give a legend")
        return DEAD, None if legend == glyph else mark, legend
    text = spec["unicode"]
    if not isinstance(text, str) or not text:
        raise UserLanguageError(f"{where}: unicode takes the characters to type")
    if not _is_typable(text):
        raise UserLanguageError(f"{where}: unicode types at most {MAX_CODEPOINTS} characters, "
                                "no control or private-use ones")
    return UNICODE, None if legend == text else text, legend


def split(keys: dict) -> tuple[dict, dict]:
    """(legends, outputs) of a description: the legends without "output", as
    user_languages.encode() takes them, and {cell: (kind, payload)}, the cell being
    key row * 4 + variant."""
    if not isinstance(keys, dict):
        return keys, {}
    legends, outputs = {}, {}
    for name, spec in keys.items():
        if not isinstance(spec, dict) or "output" not in spec:
            legends[name] = spec
            continue
        row = user_languages.key_index(name)
        given = {k: v for k, v in spec.items() if k != "output"}
        shown = user_languages.variants(given, name)
        for variant in VARIANT_NAMES:
            user_languages.check_legend(shown.get(variant), f"{name} {variant}")
        out = spec["output"]
        if out == "legend":
            out = {v: "legend" for v in VARIANT_NAMES if shown.get(v)}
            if not out:
                raise UserLanguageError(f"{name}: output \"legend\" needs a legend")
        if not isinstance(out, dict) or set(out) - set(VARIANT_NAMES):
            raise UserLanguageError(f"{name}: output is \"legend\" or an object with "
                                    f"{', '.join(VARIANT_NAMES)}")
        for v, variant in enumerate(VARIANT_NAMES):
            if variant in out:
                kind, payload, legend = _cell(out[variant], shown.get(variant) or "",
                                              f"{name} {variant}")
                outputs[row * UserLang.VARIANTS + v] = (kind, payload)
                if legend:
                    shown[variant] = legend
        legends[name] = shown
    return legends, outputs


def encode(outputs: dict) -> bytes:
    """The output sector bytes of split()'s outputs, b"" without any."""
    if not outputs:
        return b""
    kinds = bytearray(_KIND_BYTES)
    remaps = overrides = b""
    for cell, (kind, payload) in sorted(outputs.items()):
        kinds[cell // 4] |= kind << cell % 4 * 2
        if kind == REMAP:
            remaps += bytes([cell, *payload])
        elif payload is not None:
            overrides += bytes([cell, len(payload)])
            overrides += b"".join(ord(c).to_bytes(3, "little") for c in payload)
    body = bytes(kinds) + remaps + overrides
    size = _HEADER.size + len(body) + 4
    assert size <= SECTOR_BYTES      # every cell at its largest needs 2,442 bytes
    data = _HEADER.pack(MAGIC, VERSION, size) + body
    return data + struct.pack("<I", zlib.crc32(data))


def decode(data: bytes) -> dict:
    """The outputs of encode()'s bytes; UserLanguageError when they are damaged."""
    if not data:
        return {}
    try:
        magic, version, size = _HEADER.unpack_from(data)
        if magic != MAGIC or version != VERSION or size != len(data) \
                or struct.unpack("<I", data[-4:])[0] != zlib.crc32(data[:-4]):
            raise ValueError("header or checksum")
        pos, end = _HEADER.size + _KIND_BYTES, size - 4
        kinds = data[_HEADER.size:pos]
        out = {}
        for cell in range(_CELLS):
            kind = kinds[cell // 4] >> cell % 4 * 2 & 3
            if kind == REMAP:
                at, code, mods = data[pos:pos + 3]
                if at != cell or code not in KEYCODES or mods & ~sum(MODS.values()):
                    raise ValueError(f"remap of cell {cell}")
                out[cell] = (kind, (code, mods))
                pos += 3
            elif kind:
                out[cell] = (kind, None)
        while pos < end:
            cell, n = data[pos], data[pos + 1]
            if out.get(cell, (0,))[0] not in (UNICODE, DEAD) or not 1 <= n <= MAX_CODEPOINTS:
                raise ValueError(f"override of cell {cell}")
            raw = data[pos + 2:pos + 2 + 3 * n]
            text = "".join(chr(int.from_bytes(raw[i:i + 3], "little")) for i in range(0, 3 * n, 3))
            if not (_is_mark(text) if out[cell][0] == DEAD else _is_typable(text)):
                raise ValueError(f"override of cell {cell}")
            out[cell] = (out[cell][0], text)
            pos += 2 + 3 * n
        if pos != end:
            raise ValueError("length")
    except (ValueError, IndexError, OverflowError, struct.error) as e:
        raise UserLanguageError(f"damaged output data ({e})") from None
    return out


def merge(legends: dict, outputs: dict) -> dict:
    """The description of user_languages.decode()'s legends with split()'s outputs."""
    names, out = user_languages.key_names(), {k: dict(v) for k, v in legends.items()}
    marks = {glyph: mark for mark, glyph in DEAD_GLYPHS.items()}
    for cell, (kind, payload) in sorted(outputs.items()):
        row, v = divmod(cell, UserLang.VARIANTS)
        key, variant = out.setdefault(names[row], {}), VARIANT_NAMES[v]
        if kind == REMAP:
            entry = {"remap": _keycode_names()[payload[0]]}
            mods = [m for m, bit in MODS.items() if payload[1] & bit]
            if mods:
                entry["mods"] = mods
        elif kind == DEAD:
            mark = payload or marks.get(key.get(variant))
            if mark is None:
                raise UserLanguageError(f"{names[row]} {variant}: a dead key without its mark")
            entry = {"dead": mark}
        else:
            shown = key.get(variant)
            entry = "legend" if payload is None or (shown and payload == typed_text(shown)) \
                else {"unicode": payload}
        key.setdefault("output", {})[variant] = entry
    return out


def normalize(keys: dict) -> dict:
    """The description as it reads back after storing it."""
    legends, outputs = split(keys)
    return merge(user_languages.decode(user_languages.encode(legends)), outputs)


# ---- The store on this computer -------------------------------------------------------

def store_dir() -> str:
    from polyhost.settings import settings_path
    return os.path.join(os.path.dirname(settings_path()), STORE_DIR)


def _path(tag: str, crc: int) -> str:
    user_languages.check_tag(tag)       # the tag becomes part of a file name
    return os.path.join(store_dir(), f"{tag}-{crc:08x}.bin")


def kept_for(tag: str, crc: int) -> bool:
    """Is there a file for the legends with this CRC32?"""
    return os.path.exists(_path(tag, crc))


def load(tag: str, cells: bytes) -> bytes:
    """The stored output bytes for these legends, b"" without any."""
    try:
        with open(_path(tag, user_languages.crc(cells)), "rb") as f:
            return f.read(SECTOR_BYTES + 1)
    except FileNotFoundError:
        return b""


def save(tag: str, cells: bytes, data: bytes) -> None:
    """Keep `data` for these legends; b"" removes what was kept. Raises OSError."""
    path = _path(tag, user_languages.crc(cells))
    if not data:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)
        return
    from polyhost.settings import _replace
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    _replace(tmp, path)
