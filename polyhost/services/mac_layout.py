"""The macOS keyboard layout (.keylayout) that types a user language.

Like services/xkb_layout.py for Linux: a language description with outputs becomes one
layout, and a key without an output types the base layout. Pure: the caller gives the base
layout as a function, input/mac_install.py reads it from the system.

A .keylayout holds one table for each set of modifiers. Two of ours are not about the
language: Command types what the layout types where that is an ASCII character, else the base
layout's character, so that shortcuts work in a layout of another script. Control types the
control characters, which a terminal reads.

Two keys of our keyboard are one key on macOS: KC_BACKSLASH and KC_NONUS_HASH.
"""
from __future__ import annotations

import unicodedata
import zlib
from dataclasses import dataclass, field

from polyhost.device.command_ids import UserLang
from polyhost.services import builtin_layout, user_lang_outputs, user_languages
from polyhost.services.user_lang_outputs import DEAD, MODS, REMAP
from polyhost.services.xkb_layout import NOTHING_THERE

SAME_KEY = "same_key_macos"       # KC_NONUS_HASH: macOS sees KC_BACKSLASH
BUNDLE_PREFIX = "org.polykybd.keyboardlayout."

#: HID keyboard usage -> macOS virtual key code, for the keys a language covers and space.
CODES = dict(zip(
    [*range(0x04, 0x28), *range(0x2D, 0x39), 0x64, 0x2C],
    (0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6,
     18, 19, 20, 21, 23, 22, 26, 28, 25, 29,
     27, 24, 33, 30, 42, 42, 41, 39, 50, 43, 47, 44, 10, 49)))
SPACE = 49
#: US English, the base layout where the system's cannot be read (tests on another system).
_US = dict(zip((CODES[k] for k in [*range(0x04, 0x28), *range(0x2D, 0x32), *range(0x33, 0x39)]),
               zip("abcdefghijklmnopqrstuvwxyz1234567890-=[]\\;'`,./",
                   "ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#$%^&*()_+{}|:\"~<>?")))
_US[10] = ("\u00a7", "\u00b1")
_US[SPACE] = (" ", " ")
#: The keys that type the same with every modifier: Return, Tab, arrows, the keypad and so on.
_FIXED = {36: "\r", 48: "\t", 51: "\b", 53: "\x1b", 76: "\x03", 71: "\x1b", 114: "\x05",
          115: "\x01", 116: "\x0b", 117: "\x7f", 119: "\x04", 121: "\x0c", 123: "\x1c",
          124: "\x1d", 125: "\x1f", 126: "\x1e", 65: ".", 67: "*", 69: "+", 75: "/", 78: "-",
          81: "=", **{82 + i: str(i) for i in range(8)}, 91: "8", 92: "9",
          **dict.fromkeys((96, 97, 98, 99, 100, 101, 103, 105, 106, 107, 109, 111, 113, 118,
                           120, 122), "\x10")}
#: What a remap to one of these keys types.
_FIXED_HID = {0x28: 36, 0x29: 53, 0x2A: 51, 0x2B: 48, 0x4A: 115, 0x4B: 116, 0x4C: 117,
              0x4D: 119, 0x4E: 121, 0x4F: 124, 0x50: 123, 0x51: 125, 0x52: 126}

BASE, SHIFT, CAPS, OPTION, SHIFT_OPTION, COMMAND, CONTROL = range(7)
_MODIFIERS = {SHIFT: ("anyShift caps?",), CAPS: ("caps",), OPTION: ("anyOption caps?",),
              SHIFT_OPTION: ("anyShift anyOption caps?",),
              COMMAND: ("command anyShift? caps? anyOption?",),
              CONTROL: ("anyControl command? anyShift? caps? anyOption?",), BASE: ("",)}

#: Accents whose own character Unicode does not derive from the combining mark.
_SPACING = {"\u0300": "`", "\u0302": "^", "\u0303": "~"}


class MacLayoutError(Exception):
    """The layout cannot be made or installed; the text says why."""


@dataclass
class Layout:
    name: str                    # shown in the input menu
    tag: str
    base: str                    # an input source id without "com.apple.keylayout."
    text: str                    # the .keylayout file
    #: {(virtual key code, level): characters, or ("dead", mark)}
    expected: dict = field(default_factory=dict)
    skipped: list = field(default_factory=list)    # [(key name, variant, reason)]


def layout_name(tag: str) -> str:
    """The id of a language's layout, unique without regard to upper and lower case."""
    user_languages.check_tag(builtin_layout.language_tag(tag))   # part of a file name
    return BUNDLE_PREFIX + tag.lower()


def description(tag: str) -> str:
    return f"PolyKybd {builtin_layout.language_tag(tag)}" + \
        (" (built-in)" if tag.startswith(builtin_layout.PREFIX) else "")


def spacing(mark: str) -> str:
    """The accent of a combining mark as a character of its own."""
    if mark in _SPACING:
        return _SPACING[mark]
    want = f"<compat> 0020 {ord(mark):04X}"
    for cp in (*range(0xA8, 0xB9), *range(0x2D8, 0x2DE)):
        if unicodedata.decomposition(chr(cp)) == want:
            return chr(cp)
    return "\u00a0" + mark


def us_keys(_layout=None) -> dict:
    """{virtual key code: (base, Shift, Caps, Option, Shift+Option)} of US English."""
    return {code: (low, up, up if low.isalpha() else low, "", "")
            for code, (low, up) in _US.items()}


def generate(tag: str, keys: dict, override: bool = False, read=us_keys) -> Layout:
    """The Layout of a user language description. `read(layout)` gives what a system layout
    types, as us_keys() does. UserLanguageError for a bad description."""
    legends, outputs = user_lang_outputs.split(keys)
    shown = user_languages.decode(user_languages.encode(legends)) if legends else {}
    if not outputs:
        raise MacLayoutError("this language types nothing of its own: no key has an output")
    base = "US"
    if override:
        from polyhost.input.os_layouts import layout_of
        base = layout_of(tag.split("-")[0], tag.split("-")[-1], "macos") or base
    typed = {code: list(levels) for code, levels in read(base).items()}
    system = {code: tuple(levels) for code, levels in typed.items()}
    layout = Layout(description(tag), tag, base, "")
    names, done = user_languages.key_names(), {}
    for row in sorted({cell // UserLang.VARIANTS for cell in outputs}):
        code = CODES[user_lang_outputs._keycode(names[row], names[row])]
        cells = {v: outputs[row * UserLang.VARIANTS + v] for v in range(UserLang.VARIANTS)
                 if row * UserLang.VARIANTS + v in outputs}
        if code in done:
            layout.skipped += [(names[row], user_languages.VARIANT_NAMES[v], SAME_KEY)
                               for v in cells]
            continue
        done[code] = names[row]
        legend, mine = shown.get(names[row], {}), {}
        for v, (kind, payload) in cells.items():
            variant = user_languages.VARIANT_NAMES[v]
            text = _cell_text(system, kind, payload, legend.get(variant, ""))
            if text:
                mine[v] = text
            else:
                layout.skipped.append((names[row], variant, NOTHING_THERE))
        old = system.get(code, ("",) * 5)
        low, up = mine.get(0, old[BASE]), mine.get(1, old[SHIFT])
        typed[code] = [low, up, _caps(mine, legend, low, up, old[CAPS]),
                       mine.get(3, old[OPTION]), old[SHIFT_OPTION]]
        layout.expected.update({(code, level): typed[code][level] for level in range(5)})
    layout.text = _xml(layout, typed, system)
    return layout


def _cell_text(system, kind, payload, legend):
    """What one output types: a string, ("dead", mark), or "" for nothing."""
    if kind == REMAP:
        keycode, bits = payload
        if keycode in _FIXED_HID:
            return _FIXED[_FIXED_HID[keycode]]
        level = (OPTION if bits & MODS["altgr"] else BASE) + (1 if bits & MODS["shift"] else 0)
        return system.get(CODES.get(keycode), ("",) * 5)[level]
    if kind == DEAD:
        marks = {glyph: mark for mark, glyph in user_lang_outputs.DEAD_GLYPHS.items()}
        return "dead", payload or marks[legend]
    text = payload or user_lang_outputs.typed_text(legend) or ""
    # Composed, as an Apple layout types an accented letter.
    return text if len(text) == 1 else unicodedata.normalize("NFC", text)


def _caps(mine, legend, low, up, old):
    """Caps Lock alone, by the rules of xkb_layout._levels()."""
    if 2 in mine:
        return mine[2]
    if 0 not in mine and 1 not in mine:
        return old
    if not legend.get("caps") or legend["caps"] == legend.get("shift"):
        return up
    return low if legend["caps"] == legend.get("normal") else old


# ---- The file ---------------------------------------------------------------------------

def _esc(text):
    return "".join(c if c.isascii() and c.isalnum() else f"&#x{ord(c):04X};" for c in text)


def _state(mark):
    return f"dead_{ord(mark):04X}"


def _xml(layout, typed, system):
    # A letter that an accent of this layout joins needs an action: its output depends on
    # the dead key before it.
    marks = sorted({v[1] for levels in typed.values() for v in levels if isinstance(v, tuple)})
    actions = {}

    def output(value):
        if isinstance(value, tuple):
            state = _state(value[1])
            # The same accent twice types it twice, as on Windows; the keyboard does so too.
            actions[state] = f'<when state="none" next="{state}"/>' \
                             f'<when state="{state}" output="{_esc(spacing(value[1]) * 2)}"/>'
            return f'action="{state}"'
        joined = "".join(
            f'<when state="{_state(m)}" output="{_esc(new)}"/>' for m in marks
            if value and (new := spacing(m) if value == " "
                          else unicodedata.normalize("NFC", value + m)) and len(new) == len(value))
        if not joined:
            return f'output="{_esc(value)}"'
        name = "key_" + "_".join(f"{ord(c):04X}" for c in value)
        actions[name] = f'<when state="none" output="{_esc(value)}"/>' + joined
        return f'action="{name}"'

    maps = []
    for level in range(7):
        rows = [f'<key code="{code}" output="{_esc(text)}"/>' for code, text in _FIXED.items()]
        for code, levels in sorted(typed.items()):
            if level == COMMAND:
                own = levels[BASE]
                text = own if isinstance(own, str) and own.isascii() and own \
                    else system.get(code, ("",))[BASE]
                rows.append(f'<key code="{code}" output="{_esc(text)}"/>')
            elif level == CONTROL:
                own = levels[BASE]
                text = own if isinstance(own, str) and own.isascii() and own \
                    else system.get(code, ("",))[BASE]
                char = text.upper()
                if len(char) == 1 and "@" <= char <= "_":
                    text = chr(ord(char) & 0x1F)
                rows.append(f'<key code="{code}" output="{_esc(text)}"/>')
            else:
                rows.append(f'<key code="{code}" {output(levels[level])}/>')
        maps.append(f'<keyMap index="{level}">\n' + "\n".join(rows) + "\n</keyMap>")
    selects = "".join(
        f'<keyMapSelect mapIndex="{level}">'
        + "".join(f'<modifier keys="{m}"/>' for m in _MODIFIERS[level]) + "</keyMapSelect>\n"
        for level in range(7))
    block = "".join(f'<action id="{name}">{whens}</action>\n' for name, whens in sorted(actions.items()))
    ends = "".join(f'<when state="{_state(m)}" output="{_esc(spacing(m))}"/>\n' for m in marks)
    longest = max(4, *(len(v.encode("utf-16-le")) // 2
                       for levels in typed.values() for v in levels if isinstance(v, str)))
    number = -2 - zlib.crc32(layout_name(layout.tag).encode()) % 32000
    return (
        '<?xml version="1.1" encoding="UTF-8"?>\n'
        '<!DOCTYPE keyboard SYSTEM "file://localhost/System/Library/DTDs/KeyboardLayout.dtd">\n'
        f"<!-- {layout.tag}: written by PolyKybdHost, replaced at the next installation. -->\n"
        f'<keyboard group="126" id="{number}" name="{layout.name}" maxout="{longest}">\n'
        '<layouts><layout first="0" last="207" modifiers="m" mapSet="k"/></layouts>\n'
        f'<modifierMap id="m" defaultIndex="0">\n{selects}</modifierMap>\n'
        f'<keyMapSet id="k">\n' + "\n".join(maps) + "\n</keyMapSet>\n"
        + (f"<actions>\n{block}</actions>\n" if block else "")
        + (f"<terminators>\n{ends}</terminators>\n" if ends else "")
        + "</keyboard>\n")
