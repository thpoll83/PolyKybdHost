"""User language slots (HID cmd 51, protocol v41; tags from v48): the legend table the keyboard stores.

Pure (no device I/O). A language is a mapping from key names to legends:

    {"KC_A": "a", "KC_Q": {"normal": "q", "shift": "Q", "altgr": "@"}, ...}

A string gives the normal legend; when it is one letter with an upper-case form and no
"shift" is given, the Shift legend is that upper case. Each legend is up to three
characters (a letter and up to two combining marks) of U+0020 and above. A legend that
is left out or empty falls back to en-US on the keyboard, and an empty Caps legend
means "Caps acts as Shift", as in the built-in languages. What a key types can differ
from its legend: "output", services/user_lang_outputs.py. That module also stores the
"shift_altgr" legend (Shift+AltGr, protocol v55): the table here has the first four.

The keys are the 54 a built-in language covers: KC_A..KC_SLASH (keycodes 0x04..0x38,
index = keycode - 0x04) and KC_NONUS_BACKSLASH (index 53). Firmware
base/user_lang_store.h, keys_com/user_lang.c.
"""

from __future__ import annotations

import struct
import zlib

from polyhost.device.command_ids import UserLang
from polyhost.services import lang_sets

VARIANT_NAMES = ("normal", "shift", "caps", "altgr")   # the firmware's VAR_* order
SHIFT_ALTGR = "shift_altgr"
LEVEL_NAMES = (*VARIANT_NAMES, SHIFT_ALTGR)
MAX_CODEPOINTS = UserLang.CELL_WORDS - 1
_KC_A = 0x04
_KC_SLASH = 0x38
_KC_NONUS_BACKSLASH = 0x64


class UserLanguageError(ValueError):
    pass


def key_index(name: str) -> int:
    """The legend row of a key name such as "KC_Q" (0..53)."""
    from polyhost.device.keys import KeyCode
    try:
        value = KeyCode[str(name).strip().upper()].value
    except KeyError:
        raise UserLanguageError(f"unknown key {name!r}; use a name such as KC_A or KC_SLASH") from None
    if _KC_A <= value <= _KC_SLASH:
        return value - _KC_A
    if value == _KC_NONUS_BACKSLASH:
        return UserLang.KEYS - 1
    raise UserLanguageError(f"{name} has no language legend; the keys are KC_A..KC_SLASH and "
                            "KC_NONUS_BACKSLASH")


def key_names() -> list[str]:
    """The key name of each legend row, in row order."""
    from polyhost.device.keys import KeyCode
    by_value = {}
    for kc in KeyCode:
        by_value.setdefault(kc.value, kc.name)
    names = [by_value[v] for v in range(_KC_A, _KC_SLASH + 1)]
    names.append(by_value[_KC_NONUS_BACKSLASH])
    return names


def check_tag(tag: str) -> bytes:
    """The 9-byte record of a language tag ("la-VA", "haw-US", "sr-Latn-RS"), as cmd 51
    begin sends it (protocol v48)."""
    if not isinstance(tag, str):
        raise UserLanguageError("a language tag is a string such as la-VA or haw-US")
    try:
        return lang_sets.tag_record(tag)
    except ValueError:
        raise UserLanguageError(f"language tag {tag!r} is not of the form xx-YY, xxx-YY or "
                                "xx-Scrp-YY, e.g. la-VA, haw-US, sr-Latn-RS") from None


def check_legend(text, where: str) -> list[int]:
    """The code points of one legend, UserLanguageError when the keyboard cannot hold it."""
    if text is None:
        return []
    if not isinstance(text, str):
        raise UserLanguageError(f"{where}: a legend is a string")
    cps = [ord(c) for c in text]
    if len(cps) > MAX_CODEPOINTS:
        raise UserLanguageError(f"{where}: {text!r} has {len(cps)} characters; at most "
                                f"{MAX_CODEPOINTS} (a letter and up to two combining marks)")
    for cp in cps:
        if cp < 0x20 or cp == 0x7F or 0xD800 <= cp <= 0xDFFF:
            raise UserLanguageError(f"{where}: U+{cp:04X} cannot be a legend character")
    return cps


# bidi_rtl_letter() in the firmware has the same ranges.
_RTL_LETTERS = ((0x590, 0x8FF), (0xFB1D, 0xFDFF), (0xFE70, 0xFEFE),
                (0x10B00, 0x10B7F), (0x10C00, 0x10D3F), (0x1E900, 0x1E95F))


def right_to_left(normal_legends, direction=None) -> bool:
    """The keyboard draws the brackets of the language mirrored. The chosen `direction`
    ("ltr" or "rtl") decides. Without one: more of the legends of KC_A..KC_Z begin with a
    letter of Hebrew, Arabic, Syriac, Thaana, N'Ko, Rohingya, Adlam, Avestan, Old Turkic or Old
    Hungarian than with another one. lang_is_rtl() in the firmware (1.29.0, the choice since protocol 56)."""
    if direction:
        return direction == "rtl"
    score = 0
    for text in normal_legends:
        if text:
            cp = ord(text[0])
            score += 1 if any(lo <= cp <= hi for lo, hi in _RTL_LETTERS) else -1
    return score > 0


def variants(spec, key: str) -> dict:
    """The legends of one key by variant, with the Shift legend a single letter implies."""
    if isinstance(spec, str):
        spec = {"normal": spec}
    if not isinstance(spec, dict):
        raise UserLanguageError(f"{key}: give a string or an object with "
                                f"{', '.join(LEVEL_NAMES)}")
    unknown = set(spec) - set(LEVEL_NAMES)
    if unknown:
        raise UserLanguageError(f"{key}: unknown legend {sorted(unknown)[0]!r}; use "
                                f"{', '.join(LEVEL_NAMES)}")
    out = dict(spec)
    normal = out.get("normal")
    if ("shift" not in out and isinstance(normal, str) and len(normal) == 1
            and normal.upper() != normal and len(normal.upper()) == 1):
        out["shift"] = normal.upper()
    return out


def encode(keys: dict) -> bytes:
    """The UserLang.CELLS_BYTES legend bytes of a language description, without its
    Shift+AltGr legends (user_lang_outputs.encode() has them)."""
    if not isinstance(keys, dict) or not keys:
        raise UserLanguageError("keys maps key names to legends, e.g. {\"KC_Q\": \"q\"}")
    cells = [[0] * UserLang.CELL_WORDS for _ in range(UserLang.KEYS * UserLang.VARIANTS)]
    seen = {}
    for name, spec in keys.items():
        row = key_index(name)
        if row in seen:
            raise UserLanguageError(f"{name} and {seen[row]} are the same key")
        seen[row] = name
        for v, variant in enumerate(VARIANT_NAMES):
            cps = check_legend(variants(spec, name).get(variant), f"{name} {variant}")
            cells[row * UserLang.VARIANTS + v][:len(cps)] = cps
        check_legend(variants(spec, name).get(SHIFT_ALTGR), f"{name} {SHIFT_ALTGR}")
    return b"".join(struct.pack("<4I", *cell) for cell in cells)


def _char(word: int) -> str:
    """A legend code point read from the keyboard. A value that is no character (above
    U+10FFFF, or a surrogate) comes from damaged flash and reads as U+FFFD."""
    if word > 0x10FFFF or 0xD800 <= word <= 0xDFFF:
        return "\ufffd"
    return chr(word)


def decode(data: bytes) -> dict:
    """The language description of legend bytes; keys without a legend are left out."""
    if len(data) != UserLang.CELLS_BYTES:
        raise UserLanguageError(f"expected {UserLang.CELLS_BYTES} legend bytes, got {len(data)}")
    names = key_names()
    out = {}
    for row, name in enumerate(names):
        legends = {}
        for v, variant in enumerate(VARIANT_NAMES):
            off = (row * UserLang.VARIANTS + v) * UserLang.CELL_BYTES
            words = struct.unpack_from("<4I", data, off)
            text = "".join(_char(w) for w in words if w)
            if text:
                legends[variant] = text
        # An empty Shift legend stays explicit when encode() would otherwise fill in
        # the capital of a one-letter base legend.
        if "shift" not in legends and variants({k: v for k, v in legends.items()}, name).get("shift"):
            legends["shift"] = ""
        if legends:
            out[name] = legends
    return out


def crc(data: bytes) -> int:
    """The CRC32 the keyboard checks at commit (crc32_1byte, the same as zlib's)."""
    return zlib.crc32(data) & 0xFFFFFFFF


def characters(keys: dict) -> list[str]:
    """Every distinct character the description uses, in first-use order."""
    out = []
    for spec in keys.values():
        for text in variants(spec, "").values():
            for ch in text or "":
                if ch not in out:
                    out.append(ch)
    return out


_COVERAGE = None


def _coverage_fonts():
    """The resident fonts and the shipped font-pack bundles, the fonts a keyboard on
    the matching firmware draws legends from. Loaded once."""
    global _COVERAGE
    if _COVERAGE is None:
        from polyhost.services import fontpack_reader, preview_data
        fonts = []
        paths = [preview_data.PREVIEW_DIR / "resident.plyf"]
        paths += sorted(preview_data.FONTPACK_DIR.glob("*.plyf"))
        for path in paths:
            try:
                fonts += fontpack_reader.decode_pack_file(path).fonts
            except (OSError, ValueError):
                continue
        _COVERAGE = fonts
    return _COVERAGE


def missing_glyphs(chars) -> list[str]:
    """The characters no resident font and no shipped font pack has a glyph for. The
    keyboard draws "!" or nothing for them. A space and combining marks count as drawn."""
    import unicodedata
    out = []
    for ch in chars:
        cp = ord(ch)
        if cp == 0x20 or unicodedata.combining(ch):
            continue
        drawn = False
        for f in _coverage_fonts():
            if f.covers(cp):
                g = f.glyphs[cp - f.first]
                if g["width"] and g["height"]:
                    drawn = True
                    break
        if not drawn:
            out.append(ch)
    return out
