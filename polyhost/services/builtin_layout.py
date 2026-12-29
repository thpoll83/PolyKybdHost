"""A built-in language as a keyboard layout to install, for a system without one.

keys() turns the keycap legends of a built-in language (services/lang_legends.py) into the
description of a user language in which every key types its legend, so the code that makes a
layout of a user language makes one of a built-in language too. The tag of such a layout is
"builtin-bn-BD": a user language with the tag bn-BD has another layout.

The rules are those of the firmware's typing mode for legends (base/legend_typing.h), so the
installed layout and the keyboard type the same. One difference: a dead key whose legend is a
plain accent (dead_levels.yaml) types the accent here. No language without a system layout
has one.
"""
import functools
import unicodedata

from polyhost.services import lang_legends, user_lang_outputs, user_languages

PREFIX = "builtin-"
#: The system of this computer in the keyboard's tables: a layout is installed here.
_SYSTEM = lang_legends.SYSTEM
_KC_SPACE, _SPACE_ICON = 0x2C, "\U0010000A"
_MAX_TYPED = 4                          # UOUT_PRESS_TEXT: characters of one key press

#: Legends that are drawn with other characters than the key types.
_NAMES = {"ZWSP": "\u200b", "ZWNJ": "\u200c", "ZWJ": "\u200d", "LRM": "\u200e", "RLM": "\u200f",
          "NBSP": "\u00a0", "\u237d": "\u00a0", "--": "\u2014", ",,": "\u201e", "\u00b4\u00b4": "\u201c",
          ". . .": "\u2026"}
_MAX_DRAWN = 6                          # a longer legend is a label


def tag(lang, country) -> str:
    return f"{PREFIX}{lang}-{country}"


def language_tag(of) -> str:
    """The language tag of a layout: "bn-BD" of "builtin-bn-BD", another one unchanged."""
    return of.removeprefix(PREFIX)


@functools.lru_cache(maxsize=1)
def _table():
    return lang_legends.LangTable(system=_SYSTEM)


def _combining(char) -> bool:
    """A mark that belongs to the character before it, as ltype_combining() in the firmware."""
    return unicodedata.category(char).startswith("M")


def _typed(legend, altgr, shift=False):
    """The description's (legend, output) of a legend; (None, None) when it types nothing.
    As ltype_text() in the firmware."""
    text = legend.lstrip(" ")
    if not text or len(text) > _MAX_DRAWN:
        return None, None
    if text == _SPACE_ICON:
        return " ", "legend"
    if text in _NAMES:
        return _NAMES[text], "legend"
    marks = {glyph: mark for mark, glyph in user_lang_outputs.DEAD_GLYPHS.items()}
    if text[:1] in marks:
        return text[0], {"dead": marks[text[0]]}
    if len(text) > 1 and not _combining(text[1]):
        if altgr:
            text = text[-1 if shift else 0]  # two legends: AltGr, and Shift with AltGr
        elif min(text) < "\u00c0":
            return None, None                # a label, not a word that a key types
    typed = user_lang_outputs.typed_text(text)
    if typed is None or len(text) > user_languages.MAX_CODEPOINTS or len(typed) > _MAX_TYPED:
        return None, None
    return text, "legend"


def keys(lang, country) -> dict | None:
    """The description of the language, None for a language the host does not know."""
    table = _table()
    index = table.index(f"{lang}-{country}")
    if index is None:
        return None
    out = {}
    for keycode in (*lang_legends.LANGUAGE_KEYCODES, _KC_SPACE):
        row = lang_legends.table_row(keycode)
        # An empty normal legend: the whole key is the one of en-US.
        source = index if table.resolve(table.cell(index, row, lang_legends.VAR_NORMAL)) \
            else lang_legends.EN_US
        spec, outputs, drawn = {}, {}, set()
        for v, variant in enumerate(user_languages.VARIANT_NAMES):
            at = index if variant == "altgr" else source
            legend = lang_legends.visible(table.resolve(table.cell(at, row, v)))
            if legend:
                drawn.add(variant)
                text, output = _typed(legend, variant == "altgr")
                if text:
                    spec[variant], outputs[variant] = text, output
        if "normal" in spec and "shift" not in drawn:
            # The keycap keeps its legend with Shift held.
            spec["shift"], outputs["shift"] = spec["normal"], outputs["normal"]
        if table.shift_altgr is not None:
            # As translate_keycode_altgr_hint(): the AltGr legend where the table has no other.
            with_shift = table.shift_altgr.get(f"{lang}-{country}", {}).get(_SYSTEM, {})
            legend = lang_legends.visible(with_shift.get(
                lang_legends.table_key(keycode),
                table.resolve(table.cell(index, row, lang_legends.VAR_ALTGR))))
            text, output = _typed(legend, True, True) if legend else (None, None)
            if text:
                both = user_languages.SHIFT_ALTGR
                spec[both], outputs[both] = text, output
        if keycode == _KC_SPACE and not {*spec.values()} - {" "}:
            continue                     # an ordinary space bar
        if spec:
            out[lang_legends._kc_name(keycode)] = {**spec, "output": outputs}
    return out
