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
import sys
import unicodedata

from polyhost.services import lang_legends, user_lang_outputs, user_languages

PREFIX = "builtin-"
#: The system of this computer in the keyboard's tables: a layout is installed here.
_SYSTEM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")

#: Legends that are drawn with other characters than the key types.
_NAMES = {"ZWSP": "\u200b", "ZWNJ": "\u200c", "ZWJ": "\u200d", "--": "\u2014", ",,": "\u201e",
          "\u00b4\u00b4": "\u201c", ". . .": "\u2026"}


def tag(lang, country) -> str:
    return f"{PREFIX}{lang}-{country}"


def language_tag(of) -> str:
    """The language tag of a layout: "bn-BD" of "builtin-bn-BD", another one unchanged."""
    return of.removeprefix(PREFIX)


@functools.lru_cache(maxsize=1)
def _table():
    return lang_legends.LangTable()


def _combining(char) -> bool:
    """A mark that belongs to the character before it, as ltype_combining() in the firmware."""
    return unicodedata.category(char).startswith("M")


def _typed(legend, altgr, shift=False):
    """The description's (legend, output) of a legend; (None, None) when it types nothing."""
    text = legend.lstrip(" ") or legend[:1]
    if text in _NAMES:
        return _NAMES[text], "legend"
    marks = {glyph: mark for mark, glyph in user_lang_outputs.DEAD_GLYPHS.items()}
    if text[:1] in marks:
        return text[0], {"dead": marks[text[0]]}
    if len(text) > 1 and not _combining(text[1]):
        if not altgr:
            return None, None
        text = text[-1 if shift else 0]  # two legends: AltGr, and Shift with AltGr
    if len(text) > user_languages.MAX_CODEPOINTS or user_lang_outputs.typed_text(text) is None:
        return None, None
    return text, "legend"


def keys(lang, country) -> dict | None:
    """The description of the language, None for a language the host does not know."""
    table = _table()
    index = table.index(f"{lang}-{country}")
    if index is None:
        return None
    out = {}
    for keycode in lang_legends.LANGUAGE_KEYCODES:
        row = lang_legends.table_row(keycode)
        # An empty normal legend: the whole key is the one of en-US.
        source = index if table.resolve(table.cell(index, row, lang_legends.VAR_NORMAL)) \
            else lang_legends.EN_US
        spec, outputs = {}, {}
        for v, variant in enumerate(user_languages.VARIANT_NAMES):
            at = index if variant == "altgr" else source
            legend = lang_legends.visible(table.resolve(table.cell(at, row, v)))
            if legend:
                text, output = _typed(legend, variant == "altgr")
                if text:
                    spec[variant], outputs[variant] = text, output
        if "normal" in spec and "shift" not in spec:
            # The keycap keeps its legend with Shift held.
            spec["shift"], outputs["shift"] = spec["normal"], outputs["normal"]
        if table.shift_altgr is not None:
            # As translate_keycode_altgr_hint(): the AltGr legend where the table has no other.
            with_shift = table.shift_altgr.get(f"{lang}-{country}", {}).get(_SYSTEM, {})
            legend = lang_legends.visible(with_shift.get(
                lang_legends._kc_name(keycode),
                table.resolve(table.cell(index, row, lang_legends.VAR_ALTGR))))
            text, output = _typed(legend, True, True) if legend else (None, None)
            if text:
                both = user_languages.SHIFT_ALTGR
                spec[both], outputs[both] = text, output
        if spec:
            out[lang_legends._kc_name(keycode)] = {**spec, "output": outputs}
    return out
