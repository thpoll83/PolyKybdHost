"""What each key of a user language types at each level, for the macOS and Windows layouts.

A key without an output types the base layout, which the caller reads from the system. Keys
are named by the codes of that system: a macOS virtual key code or a scan code.
"""
from __future__ import annotations

import unicodedata

from polyhost.device.command_ids import UserLang
from polyhost.services import builtin_layout, user_lang_outputs, user_languages
from polyhost.services.user_lang_outputs import DEAD, MODS, REMAP
from polyhost.services.xkb_layout import NOTHING_THERE

#: The levels of one key: a string, ("dead", mark) or "" for nothing.
BASE, SHIFT, CAPS, OPTION, SHIFT_OPTION = range(5)

#: Accents whose own character Unicode does not derive from the combining mark.
_SPACING = {"\u0300": "`", "\u0302": "^", "\u0303": "~"}


def spacing(mark: str) -> str:
    """The accent of a combining mark as a character of its own."""
    if mark in _SPACING:
        return _SPACING[mark]
    want = f"<compat> 0020 {ord(mark):04X}"
    for cp in (*range(0xA8, 0xB9), *range(0x2D8, 0x2DE)):
        if unicodedata.decomposition(chr(cp)) == want:
            return chr(cp)
    return "\u00a0" + mark


def description(tag: str) -> str:
    """The name of a layout in the lists of the system."""
    return f"PolyKybd {builtin_layout.language_tag(tag)}" + \
        (" (built-in)" if tag.startswith(builtin_layout.PREFIX) else "")


def levels(keys: dict, system: dict, codes: dict, fixed: dict, same_key: str):
    """(typed, expected, skipped) of a user language description.

    `system`: {code: the five levels of the base layout}. `codes`: HID usage -> code.
    `fixed`: {HID usage: text} of Return, Escape and so on, for a remap to one and for the
    other levels of one that has an output. `typed` is `system` with
    the changed keys, `expected` {(code, level): what a changed key types}, `skipped`
    [(key name, variant, reason)], with `same_key` for a second key that has one code with
    the first. UserLanguageError for a bad description."""
    legends, outputs = user_lang_outputs.split(keys)
    shown = user_languages.decode(user_languages.encode(legends)) if legends else {}
    typed, expected, skipped = {code: list(v) for code, v in system.items()}, {}, []
    names, done = user_languages.key_names(), set()
    for row in sorted({cell // UserLang.VARIANTS for cell in outputs}):
        code = codes[user_lang_outputs._keycode(names[row], names[row])]
        cells = {v: outputs[row * UserLang.VARIANTS + v] for v in range(UserLang.VARIANTS)
                 if row * UserLang.VARIANTS + v in outputs}
        if code in done:
            skipped += [(names[row], user_languages.VARIANT_NAMES[v], same_key) for v in cells]
            continue
        done.add(code)
        legend, mine = shown.get(names[row], {}), {}
        for v, (kind, payload) in cells.items():
            variant = user_languages.VARIANT_NAMES[v]
            text = _cell_text(system, codes, fixed, kind, payload, legend.get(variant, ""))
            if text:
                mine[v] = text
            else:
                skipped.append((names[row], variant, NOTHING_THERE))
        hid = user_lang_outputs._keycode(names[row], names[row])
        old = system.get(code, (fixed[hid],) * 3 + ("", "") if hid in fixed else ("",) * 5)
        low, up = mine.get(0, old[BASE]), mine.get(1, old[SHIFT])
        typed[code] = [low, up, _caps(mine, legend, low, up, old[CAPS]),
                       mine.get(3, old[OPTION]), old[SHIFT_OPTION]]
        expected.update({(code, level): typed[code][level] for level in range(5)})
    return typed, expected, skipped


def _cell_text(system, codes, fixed, kind, payload, legend):
    """What one output types: a string, ("dead", mark), or "" for nothing."""
    if kind == REMAP:
        keycode, bits = payload
        if keycode in fixed:
            return fixed[keycode]
        level = (OPTION if bits & MODS["altgr"] else BASE) + (1 if bits & MODS["shift"] else 0)
        return system.get(codes.get(keycode), ("",) * 5)[level]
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
