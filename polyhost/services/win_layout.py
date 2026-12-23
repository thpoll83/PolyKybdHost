"""The Windows keyboard layout (a DLL) that types a user language.

Like services/xkb_layout.py for Linux and mac_layout.py for macOS. A Windows layout is a DLL
with tables and one function that returns their address, so no compiler is needed: this
module writes the file. The structures are those of kbd.h in the Windows SDK (KBDTABLES and
so on). Our own code; Microsoft's sample was not copied.

⚠️ win32k.sys, a part of the Windows kernel, reads these tables. So every number in them is
checked before it is written, and an output that does not fit is left out (Layout.skipped),
never cut. tests/services/win_layout_test.py reads the file back.

Pure: the caller gives the base layout as a function, input/win_install.py reads it from the
system. The keys are named by their scan codes.
"""
from __future__ import annotations

import hashlib
import struct
import unicodedata
from dataclasses import dataclass, field

from polyhost.services import builtin_layout, layout_levels, user_lang_outputs, user_languages
from polyhost.services.layout_levels import BASE, CAPS, OPTION, SHIFT, SHIFT_OPTION, description
from polyhost.services.xkb_layout import clean_title

SAME_KEY = "same_key_windows"          # KC_NONUS_HASH: Windows sees KC_BACKSLASH
TOO_LONG = "too_long_windows"
NO_CAPS = "no_caps_windows"            # Caps Lock with a legend of its own
#: UTF-16 units on one key. Windows documents no number; four is what its own tool allows
#: and what the test types on real systems.
MAX_UNITS = 4

#: HID keyboard usage -> scan code, for the keys a language covers and space.
CODES = dict(zip(
    [*range(0x04, 0x28), *range(0x2D, 0x39), 0x64, 0x2C],
    (0x1E, 0x30, 0x2E, 0x20, 0x12, 0x21, 0x22, 0x23, 0x17, 0x24, 0x25, 0x26, 0x32, 0x31, 0x18,
     0x19, 0x10, 0x13, 0x1F, 0x14, 0x16, 0x2F, 0x11, 0x2D, 0x15, 0x2C, *range(0x02, 0x0C),
     0x0C, 0x0D, 0x1A, 0x1B, 0x2B, 0x2B, 0x27, 0x28, 0x29, 0x33, 0x34, 0x35, 0x56, 0x39)))
SPACE = 0x39
_FIXED = {0x28: "\r", 0x29: "\x1b", 0x2A: "\b", 0x2B: "\t"}
_SPECIAL = {0x28: 0x1C, 0x29: 0x01, 0x2A: 0x0E, 0x2B: 0x0F}        # the scan codes of _FIXED
_US = dict(zip((CODES[k] for k in [*range(0x04, 0x28), *range(0x2D, 0x32), *range(0x33, 0x39), 0x64]),
               zip("abcdefghijklmnopqrstuvwxyz1234567890-=[]\\;'`,./\\",
                   "ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()_+{}|:\"~<>?|")))
_US[SPACE] = (" ", " ")

# Values of kbd.h
_NONE, _DEAD, _LIGATURE = 0xF000, 0xF001, 0xF002          # WCH_NONE, WCH_DEAD, WCH_LGTR
_CAPLOK, _SGCAPS = 1, 2
_ALTGR = 1                                                # KLLF_ALTGR: right Alt is AltGr
_EXT = 0x100                                              # KBDEXT
_INVALID = 15                                             # SHFT_INVALID

#: Scan code -> virtual key, US arrangement.
_SC = [0] * 0x77
for _start, _vks in (
        (0x01, [0x1B] + [ord(_c) for _c in "1234567890"] + [0xBD, 0xBB, 0x08, 0x09]),
        (0x10, [ord(_c) for _c in "QWERTYUIOP"] + [0xDB, 0xDD, 0x0D, 0xA2]),
        (0x1E, [ord(_c) for _c in "ASDFGHJKL"] + [0xBA, 0xDE, 0xC0, 0xA0, 0xDC]),
        (0x2C, [ord(_c) for _c in "ZXCVBNM"] + [0xBC, 0xBE, 0xBF, 0x1A1, 0x26A, 0xA4, 0x20, 0x14]),
        (0x3B, list(range(0x70, 0x7A)) + [0x390, 0x91]),
        (0x47, [0xC24, 0xC26, 0xC21, 0x6D, 0xC25, 0xC0C, 0xC27, 0x6B, 0xC23, 0xC28,
                0xC22, 0xC2D, 0xC2E, 0x2C]),
        (0x56, [0xE2, 0x7A, 0x7B]), (0x64, list(range(0x7C, 0x87))), (0x76, [0x87])):
    _SC[_start:_start + len(_vks)] = _vks
_E0 = {0x1C: 0x0D, 0x1D: 0xA3, 0x35: 0x6F, 0x37: 0x2C, 0x38: 0xA5, 0x46: 0x03, 0x47: 0x24,
       0x48: 0x26, 0x49: 0x21, 0x4B: 0x25, 0x4D: 0x27, 0x4F: 0x23, 0x50: 0x28, 0x51: 0x22,
       0x52: 0x2D, 0x53: 0x2E, 0x5B: 0x5B, 0x5C: 0x5C, 0x5D: 0x5D,
       # Media, volume, browser, sleep and application keys.
       0x10: 0xB1, 0x19: 0xB0, 0x20: 0xAD, 0x21: 0xB7, 0x22: 0xB3, 0x24: 0xB2, 0x2E: 0xAE,
       0x30: 0xAF, 0x32: 0xAC, 0x5F: 0x5F, 0x65: 0xAA, 0x66: 0xAB, 0x67: 0xA8, 0x68: 0xA9,
       0x69: 0xA7, 0x6A: 0xA6, 0x6B: 0xB6, 0x6C: 0xB4, 0x6D: 0xB5}
_E1 = {0x1D: 0x13}
#: Characters with Control, besides the letters, which Windows does itself.
_CONTROL = {0xDB: 0x1B, 0xDD: 0x1D, 0xDC: 0x1C, 0xE2: 0x1C, 0x0D: 0x0A, 0x08: 0x7F, 0x1B: 0x1B}
#: (virtual key, character, with Control) of the keys that Shift does not change: Return,
#: Escape, Backspace, Tab, Break and the keypad.
_SAME = ((0x0D, "\r", 0x0A), (0x1B, "\x1b", 0x1B), (0x08, "\b", 0x7F), (0x09, "\t", _NONE),
         (0x03, "\x03", 0x03), (0x6F, "/", _NONE), (0x6A, "*", _NONE), (0x6D, "-", _NONE),
         (0x6B, "+", _NONE), (0x6E, ".", _NONE))
_NAMES = {0x01: "Esc", 0x0E: "Backspace", 0x0F: "Tab", 0x1C: "Enter", 0x1D: "Ctrl", 0x2A: "Shift",
          0x36: "Right Shift", 0x37: "Num *", 0x38: "Alt", 0x39: "Space", 0x3A: "Caps Lock",
          **{0x3B + i: f"F{i + 1}" for i in range(10)}, 0x45: "Pause", 0x46: "Scroll Lock",
          0x47: "Num 7", 0x48: "Num 8", 0x49: "Num 9", 0x4A: "Num -", 0x4B: "Num 4",
          0x4C: "Num 5", 0x4D: "Num 6", 0x4E: "Num +", 0x4F: "Num 1", 0x50: "Num 2",
          0x51: "Num 3", 0x52: "Num 0", 0x53: "Num Del", 0x57: "F11", 0x58: "F12",
          **{0x64 + i: f"F{i + 13}" for i in range(11)}, 0x76: "F24"}
_NAMES_EXT = {0x1C: "Num Enter", 0x1D: "Right Ctrl", 0x35: "Num /", 0x37: "Prnt Scrn",
              0x38: "Right Alt", 0x45: "Num Lock", 0x46: "Break", 0x47: "Home", 0x48: "Up",
              0x49: "Page Up", 0x4B: "Left", 0x4D: "Right", 0x4F: "End", 0x50: "Down",
              0x51: "Page Down", 0x52: "Insert", 0x53: "Delete", 0x5B: "Left Windows",
              0x5C: "Right Windows", 0x5D: "Application"}

_SECTION, _FILE = 0x1000, 0x200
_MACHINES = {"x64": 0x8664, "arm64": 0xAA64, "x86": 0x14C}


class WinLayoutError(Exception):
    """The layout cannot be made or installed; the text says why."""


@dataclass
class Layout:
    name: str                    # shown in the language list
    tag: str
    base: str                    # the KLID of the base layout
    text: str                    # identifies the contents: equal text, equal layout
    #: {(scan code, level): characters, or ("dead", mark)}
    expected: dict = field(default_factory=dict)
    skipped: list = field(default_factory=list)    # [(key name, variant, reason)]
    tables: dict = field(default_factory=dict)     # for dll()
    title: str = ""              # the user's own name for it

    @property
    def file(self):
        """The file name. A new version has a new one: Windows keeps the old file loaded."""
        return f"pk{self.text[:6]}.dll"

    def dll(self, machine: str) -> bytes:
        return write_dll(self.tables, machine, self.file)


def layout_name(tag: str) -> str:
    """The identity of a language's layout, without regard to upper and lower case."""
    user_languages.check_tag(builtin_layout.language_tag(tag))
    return "polykybd-" + tag.lower()


def us_keys(_layout=None) -> dict:
    """{scan code: (base, Shift, Caps, AltGr, Shift+AltGr)} of US English."""
    return {code: (low, up, up if low.isalpha() else low, "", "")
            for code, (low, up) in _US.items()}


def accent(mark: str) -> str:
    """The one character that stands for a dead key in the tables."""
    text = layout_levels.spacing(mark)
    return text if len(text) == 1 else mark


def _units(text):
    raw = text.encode("utf-16-le")
    return struct.unpack(f"<{len(raw) // 2}H", raw)


def generate(tag: str, keys: dict, override: bool = False, read=us_keys,
             title: str = "") -> Layout:
    """The Layout of a user language description. `title` is the user's own name for it. `read(KLID)` gives what a system layout
    types, as us_keys() does. UserLanguageError for a bad description."""
    if not user_lang_outputs.split(keys)[1]:
        raise WinLayoutError("this language types nothing of its own: no key has an output")
    base = "00000409"
    if override:
        from polyhost.input.os_layouts import layout_of
        base = layout_of(tag.split("-")[0], tag.split("-")[-1], "windows") or base
    system = {code: tuple(levels) for code, levels in read(base).items()}
    title = clean_title(title)
    layout = Layout(title or description(tag), tag, base, "", title=title)
    typed, expected, layout.skipped = layout_levels.levels(
        keys, system, CODES | _SPECIAL, _FIXED, SAME_KEY)
    layout.tables = _tables(typed, expected, layout.skipped)
    layout.expected = {(code, level): layout.tables["typed"][code][level]
                       for code, level in expected}
    # A new name is a new version: Windows keeps showing the old one for the same number.
    contents = (tag, sorted(layout.tables.items()), *([title] if title else []))
    layout.text = hashlib.sha256(repr(contents).encode()).hexdigest()
    return layout


def _tables(typed, expected, skipped):
    """What the DLL holds, as numbers. Removes from `typed` what does not fit."""
    names = {}
    for name in user_languages.key_names():
        names.setdefault((CODES | _SPECIAL)[user_lang_outputs._keycode(name, name)], name)
    variants = {BASE: "normal", SHIFT: "shift", CAPS: "caps", OPTION: "altgr"}

    def leave_out(code, level, reason):
        typed[code][level] = ""
        if (code, level) in expected and level in variants:
            skipped.append((names[code], variants[level], reason))

    vks, rows, ligatures, marks = _virtual_keys(typed), [], [], set()
    for code, levels in sorted(typed.items()):
        for level in (BASE, SHIFT, OPTION, SHIFT_OPTION):
            value = levels[level]
            if isinstance(value, str) and (len(_units(value)) > MAX_UNITS or any(
                    0xF000 <= u <= 0xF002 for u in _units(value))):
                if level == BASE and levels[CAPS] == value:
                    levels[CAPS] = ""
                leave_out(code, level, TOO_LONG)
        low, up, caps = levels[BASE], levels[SHIFT], levels[CAPS]
        attributes, second = 0, None
        if caps == up and up != low:
            attributes = _CAPLOK
        elif caps != low:
            if all(isinstance(v, str) and len(_units(v)) <= 1 for v in (low, up, caps)):
                # Caps Lock with Shift types the Shift character, as the keyboard does.
                attributes, second = _SGCAPS, [_one(caps), _one(up)]
            else:
                if (code, CAPS) in expected:
                    skipped.append((names[code], "caps", NO_CAPS))
                levels[CAPS] = low
        cells, dead = [], []
        for column, level in enumerate((BASE, SHIFT, OPTION, SHIFT_OPTION)):
            value = levels[level]
            dead.append(_NONE)
            if isinstance(value, tuple):
                cells.append(_DEAD)
                dead[-1] = ord(accent(value[1]))
                marks.add(value[1])
            elif len(_units(value)) > 1:
                cells.append(_LIGATURE)
                ligatures.append((vks[code], column, _units(value)))
            else:
                cells.append(_one(value))
        control = _CONTROL.get(vks[code], _NONE)
        rows.append((vks[code], attributes, *cells, control))
        if second:
            rows.append((vks[code], 0, *second, _NONE, _NONE, _NONE))
        if _DEAD in cells:
            rows.append((0xFF, 0, *dead, _NONE))
    done = {row[0] for row in rows}
    # After the main keys: VkKeyScan takes the first row with a character.
    rows += [(vk, 0, ord(char), ord(char), _NONE, _NONE, control)
             for vk, char, control in _SAME if vk not in done]
    letters = {v for levels in typed.values() for v in levels
               if isinstance(v, str) and len(v) == 1 and v.isalpha()}
    joined = [(ord(accent(m)), 0x20, ord(accent(m))) for m in sorted(marks)]
    for m in sorted(marks):
        for letter in sorted(letters):
            new = unicodedata.normalize("NFC", letter + m)
            if len(new) == 1 and ord(new) <= 0xFFFF and ord(letter) <= 0xFFFF:
                joined.append((ord(accent(m)), ord(letter), ord(new)))
    return {"typed": {c: tuple(v) for c, v in typed.items()}, "rows": rows,
            "ligatures": sorted(ligatures), "joined": joined,
            "scan": [vk & ~0xFF | vks.get(code, vk & 0xFF) for code, vk in enumerate(_SC)],
            "altgr": any(v[OPTION] or v[SHIFT_OPTION] for v in typed.values())}


def _one(text):
    return _units(text)[0] if text else _NONE


def _virtual_keys(typed):
    """{scan code: virtual key}. A key that types a Latin letter gets the virtual key of that
    letter, as in Windows' own layouts: a shortcut follows the keycap. Each virtual key is
    used once."""
    vks = {code: _SC[code] & 0xFF for code in typed}
    done = set()
    for code in sorted(typed):
        low = typed[code][BASE]
        if code in _SPECIAL.values() or not (isinstance(low, str) and len(low) == 1 and low.isascii() and low.isalpha()):
            continue
        want = ord(low.upper())
        if want in done:
            continue
        other = next(c for c in vks if vks[c] == want)
        vks[other], vks[code] = vks[code], want
        done.add(want)
    return vks


# ---- The file ---------------------------------------------------------------------------

class _Section:
    """The contents of the .data section and the places that hold an address."""

    def __init__(self, base):
        self.data, self.relocations, self.base = bytearray(), [], base

    def add(self, data, align=8):
        self.data += bytes(-len(self.data) % align)
        at = len(self.data)
        self.data += data
        return at

    def pointer(self, at, target):
        struct.pack_into("<Q", self.data, at, self.base + _SECTION + target)
        self.relocations.append(_SECTION + at)


def _up(n, to):
    return (n + to - 1) // to * to


def _names(s, names, extended=False):
    """VSC_LPWSTR rows: scan code, address of the name."""
    at = s.add(bytes(16 * (len(names) + 1)))
    for i, (code, name) in enumerate(sorted(names.items())):
        struct.pack_into("<B", s.data, at + 16 * i, code)
        s.pointer(at + 16 * i + 8, s.add(name.encode("utf-16-le") + bytes(2), 2))
    return at


def write_dll(tables: dict, machine: str, name: str) -> bytes:
    """The DLL of _tables() for "x64", "arm64" or "x86". The x86 file goes to SysWOW64; its
    tables have 64-bit addresses too, because the 64-bit kernel reads them."""
    x86 = machine == "x86"
    base = 0x10000000 if x86 else 0x180000000
    s = _Section(base)
    code, kbd = s.add(bytes(16), 16), s.add(bytes(104))

    # VK_TO_WCHARS5 and 1. The keypad digits come last: VkKeyScan then finds the row.
    chars = s.add(b"".join(struct.pack("<BB5H", *row) for row in tables["rows"]) + bytes(12))
    digits = s.add(b"".join(struct.pack("<BBH", 0x60 + i, 0, 0x30 + i) for i in range(10)) + bytes(4))
    to_wchar = s.add(bytes(16 * 3))
    for i, (at, columns, size) in enumerate(((chars, 5, 12), (digits, 1, 4))):
        s.pointer(to_wchar + 16 * i, at)
        struct.pack_into("<BB", s.data, to_wchar + 16 * i + 8, columns, size)

    # Shift 1, Control 2, Alt 4 -> column; AltGr is Control and Alt.
    bits = s.add(bytes([0x10, 1, 0x11, 2, 0x12, 4, 0, 0]))
    modifiers = s.add(bytes(8) + struct.pack(
        "<H8B", 7, 0, 1, 4, _INVALID, _INVALID, _INVALID, 2, 3))
    s.pointer(modifiers, bits)
    dead = s.add(b"".join(struct.pack("<HHHH", letter, mark, new, 0)
                          for mark, letter, new in tables["joined"]) + bytes(8))
    names, extended = _names(s, _NAMES), _names(s, _NAMES_EXT)
    dead_names = s.add(bytes(8))
    scan = s.add(struct.pack(f"<{len(_SC)}H", *tables["scan"]))
    e0 = s.add(b"".join(struct.pack("<BxH", k, v | _EXT) for k, v in _E0.items()) + bytes(4))
    e1 = s.add(b"".join(struct.pack("<BxH", k, v) for k, v in _E1.items()) + bytes(4))
    parts = [(kbd, modifiers), (kbd + 8, to_wchar), (kbd + 16, dead), (kbd + 24, names),
             (kbd + 32, extended), (kbd + 40, dead_names), (kbd + 48, scan), (kbd + 64, e0),
             (kbd + 72, e1)]
    longest = size = 0
    if tables["ligatures"]:
        longest = max(len(units) for *_, units in tables["ligatures"])
        size = 4 + 2 * longest
        parts.append((kbd + 88, s.add(b"".join(
            struct.pack(f"<BxH{longest}H", vk, column, *units, *[_NONE] * (longest - len(units)))
            for vk, column, units in tables["ligatures"]) + bytes(size))))
    for at, target in parts:
        s.pointer(at, target)
    struct.pack_into("<B", s.data, kbd + 56, len(_SC))
    struct.pack_into("<IBB", s.data, kbd + 80, (_ALTGR if tables["altgr"] else 0) | 1 << 16,
                     longest, size)
    struct.pack_into("<II", s.data, kbd + 96, 4, 0)          # keyboard type 4

    if x86:                     # mov eax, tables; xor edx, edx; ret
        s.data[code:code + 8] = b"\xb8" + struct.pack("<I", base + _SECTION + kbd) + b"\x31\xd2\xc3"
        s.relocations.append(_SECTION + code + 1)
    elif machine == "x64":      # lea rax, [rip + n]; ret
        s.data[code:code + 8] = b"\x48\x8d\x05" + struct.pack("<i", kbd - code - 7) + b"\xc3"
    else:                       # adr x0, tables; ret
        n = kbd - code
        s.data[code:code + 8] = struct.pack("<II", 0x10000000 | (n & 3) << 29 | (n >> 2) << 5,
                                            0xD65F03C0)
    return _image(s, code, machine, name)


def _image(s, code, machine, name):
    """The PE file: headers, .data with the export directory at its end, .reloc."""
    x86 = machine == "x86"
    export = s.add(bytes(40))
    functions = s.add(struct.pack("<I", _SECTION + code))
    symbols = s.add(bytes(4))
    ordinals = s.add(struct.pack("<H", 0))
    file_name = s.add(name.encode("ascii") + b"\0")
    symbol = s.add(b"KbdLayerDescriptor\0")
    struct.pack_into("<I", s.data, symbols, _SECTION + symbol)
    struct.pack_into("<IIHHIIIIIII", s.data, export, 0, 0, 0, 0, _SECTION + file_name, 1, 1, 1,
                     _SECTION + functions, _SECTION + symbols, _SECTION + ordinals)
    export_size, data = len(s.data) - export, bytes(s.data)
    relocations = b""
    for page in sorted({r & ~0xFFF for r in s.relocations}):
        entries = [(0x3000 if x86 else 0xA000) | r & 0xFFF for r in sorted(s.relocations) if r & ~0xFFF == page]
        entries += [0] * (len(entries) % 2)
        relocations += struct.pack("<II", page, 8 + 2 * len(entries))
        relocations += struct.pack(f"<{len(entries)}H", *entries)

    second = _SECTION + _up(len(data), _SECTION)
    data_size, relocation_size = _up(len(data), _FILE), _up(len(relocations), _FILE)
    head = b"MZ" + bytes(58) + struct.pack("<I", 0x40) + b"PE\0\0" + struct.pack(
        "<HHIIIHH", _MACHINES[machine], 2, 0, 0, 0, 224 if x86 else 240, 0x2102 if x86 else 0x2022)
    head += struct.pack("<HBBIIIII", 0x10B if x86 else 0x20B, 14, 0, 0,
                        data_size + relocation_size, 0, 0, _SECTION)
    head += struct.pack("<II", _SECTION, s.base) if x86 else struct.pack("<Q", s.base)
    head += struct.pack("<IIHHHHHHIIIIHH", _SECTION, _FILE, 10, 0, 10, 0, 10, 0, 0,
                        second + _SECTION, _FILE * 2, 0, 1, 0x140 if x86 else 0x160)
    head += struct.pack("<4III" if x86 else "<4QII", 0x40000, 0x1000, 0x100000, 0x1000, 0, 16)
    directories = [(0, 0)] * 16
    directories[0], directories[5] = (_SECTION + export, export_size), (second, len(relocations))
    head += b"".join(struct.pack("<II", *d) for d in directories)
    head += struct.pack("<8sIIIIIIHHI", b".data", len(data), _SECTION, data_size, _FILE * 2,
                        0, 0, 0, 0, 0x60000040)
    head += struct.pack("<8sIIIIIIHHI", b".reloc", len(relocations), second, relocation_size,
                        _FILE * 2 + data_size, 0, 0, 0, 0, 0x42000040)
    image = bytearray(head.ljust(_FILE * 2, b"\0") + data.ljust(data_size, b"\0")
                      + relocations.ljust(relocation_size, b"\0"))
    total = 0
    for (word,) in struct.iter_unpack("<H", image):
        total += word
        total = (total & 0xFFFF) + (total >> 16)
    struct.pack_into("<I", image, 0x40 + 24 + 64, total + len(image))
    return bytes(image)
