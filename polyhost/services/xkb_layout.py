"""The XKB layout that types a user language on Linux.

A user language (services/user_languages.py) with outputs (services/user_lang_outputs.py)
becomes one xkb symbols file. The file includes a base layout and replaces only the keys
with an output: a key without one keeps typing the base layout, as the keyboard sends the
same key code. The base is the layout of the built-in language that is replaced, or US.

libxkbcommon, which every Wayland desktop uses for its own keyboard, reads the base layout
here: what a remapped key types, and the levels of a changed key that have no output, come
from there. It also loads the finished file and checks every changed key (verify()), so a
file that the desktop cannot load is never installed.

Pure apart from libxkbcommon reading the layout files. input/xkb_install.py installs the
result.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import functools
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field

from polyhost.services import builtin_layout, user_lang_outputs, user_languages
from polyhost.services.user_lang_outputs import DEAD, MODS, REMAP

PREFIX = "polykybd_"

#: HID keyboard usages 0x04..0x65 -> Linux key codes (drivers/hid/hid-input.c).
_LINUX_CODES = dict(enumerate((
    30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50, 49, 24, 25, 16, 19, 31, 20, 22, 47,
    17, 45, 21, 44, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 28, 1, 14, 15, 57, 12, 13, 26, 27, 43,
    43, 39, 40, 41, 51, 52, 53, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 87, 88, 99, 70,
    119, 110, 102, 104, 111, 107, 109, 106, 105, 108, 103, 69, 98, 55, 74, 78, 96, 79, 80,
    81, 75, 76, 77, 71, 72, 73, 82, 83, 86, 127), start=0x04))

#: Combining mark -> the xkb dead key that puts it on the next letter.
_DEAD_KEYS = {
    0x0300: "grave", 0x0301: "acute", 0x0302: "circumflex", 0x0303: "tilde",
    0x0304: "macron", 0x0306: "breve", 0x0307: "abovedot", 0x0308: "diaeresis",
    0x0309: "hook", 0x030A: "abovering", 0x030B: "doubleacute", 0x030C: "caron",
    0x030F: "doublegrave", 0x0311: "invertedbreve", 0x0313: "abovecomma",
    0x0314: "abovereversedcomma", 0x031B: "horn", 0x0323: "belowdot",
    0x0324: "belowdiaeresis", 0x0325: "belowring", 0x0326: "belowcomma",
    0x0327: "cedilla", 0x0328: "ogonek", 0x032D: "belowcircumflex", 0x032E: "belowbreve",
    0x0330: "belowtilde", 0x0331: "belowmacron", 0x0345: "iota"}

SHIFT, CAPS, ALTGR = 1, 2, 4

# Why a cell cannot be installed (Layout.skipped).
SEVERAL_CHARACTERS = "several_characters"   # one key types one character in xkb
NO_DEAD_KEY = "no_dead_key"                 # xkb has no dead key for this mark
NOTHING_THERE = "nothing_there"             # the remapped key types nothing in the base
SAME_KEY = "same_key"                       # KC_NONUS_HASH: Linux sees KC_BACKSLASH


class XkbError(Exception):
    """The layout cannot be made or loaded; the text says why."""


@dataclass
class Layout:
    name: str                    # the xkb layout name, also the file name
    tag: str
    base: str                    # "us", "de" or "ru(tt)"
    text: str                    # the symbols file
    expected: dict = field(default_factory=dict)   # {(Linux key code, modifiers): keysyms}
    skipped: list = field(default_factory=list)    # [(key name, variant, reason)]
    title: str = ""              # the user's own name for it


def layout_name(tag: str) -> str:
    """The xkb layout of a language tag: "haw-US" -> "polykybd_haw_us", and of a built-in
    language "builtin-bn-BD" -> "polykybd_builtin_bn_bd"."""
    user_languages.check_tag(builtin_layout.language_tag(tag))   # it becomes part of a file name
    return PREFIX + tag.lower().replace("-", "_")


# ---- libxkbcommon -----------------------------------------------------------------------

class _Names(ctypes.Structure):
    _fields_ = [(n, ctypes.c_char_p) for n in ("rules", "model", "layout", "variant", "options")]


_LIB = None


def _lib():
    global _LIB
    if _LIB is None:
        try:
            lib = ctypes.CDLL(ctypes.util.find_library("xkbcommon") or "libxkbcommon.so.0")
            ptr, u32, cint = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
            for name, res, args in (
                    ("xkb_context_new", ptr, [cint]),
                    ("xkb_context_unref", None, [ptr]),
                    ("xkb_context_set_log_level", None, [ptr, cint]),
                    ("xkb_context_include_path_append", cint, [ptr, ctypes.c_char_p]),
                    ("xkb_context_include_path_append_default", cint, [ptr]),
                    ("xkb_keymap_new_from_names", ptr, [ptr, ctypes.POINTER(_Names), cint]),
                    ("xkb_keymap_unref", None, [ptr]),
                    ("xkb_keymap_mod_get_index", u32, [ptr, ctypes.c_char_p]),
                    ("xkb_state_new", ptr, [ptr]),
                    ("xkb_state_unref", None, [ptr]),
                    ("xkb_state_update_mask", cint, [ptr] + [u32] * 6),
                    ("xkb_state_key_get_level", u32, [ptr, u32, u32]),
                    ("xkb_state_key_get_one_sym", u32, [ptr, u32]),
                    ("xkb_state_key_get_syms", cint,
                     [ptr, u32, ctypes.POINTER(ctypes.POINTER(u32))]),
                    ("xkb_keysym_get_name", cint, [u32, ctypes.c_char_p, ctypes.c_size_t]),
                    ("xkb_keysym_from_name", u32, [ctypes.c_char_p, cint]),
                    ("xkb_utf32_to_keysym", u32, [u32])):
                fn = getattr(lib, name)
                fn.restype, fn.argtypes = res, args
        except (OSError, AttributeError) as e:
            raise XkbError(f"libxkbcommon 1.0 or newer is needed to make a layout ({e})") from None
        _LIB = lib
    return _LIB


class Keymap:
    """A compiled layout: which keysyms each key types. `folder` is searched for layout
    files before the user's and the system's."""

    def __init__(self, layout: str, folder: str | None = None):
        lib = _lib()
        name, _, variant = layout.rstrip(")").partition("(")
        self._context = self._map = self._state = None
        self._context = lib.xkb_context_new(1)       # 1: no include paths yet
        if not self._context:
            raise XkbError("libxkbcommon did not start")
        try:
            lib.xkb_context_set_log_level(self._context, 10)      # critical errors only
            if folder:
                lib.xkb_context_include_path_append(self._context, os.fsencode(folder))
            lib.xkb_context_include_path_append_default(self._context)
            names = _Names(b"evdev", b"pc105", name.encode(), variant.encode(), b"")
            self._map = lib.xkb_keymap_new_from_names(self._context, ctypes.byref(names), 0)
            if not self._map:
                raise XkbError(f"the layout {layout} does not load")
            self._state = lib.xkb_state_new(self._map)
            self._bits = {}
            for mod, xkb_name in ((SHIFT, b"Shift"), (CAPS, b"Lock"), (ALTGR, b"Mod5"),
                                  (0, b"Mod2")):
                index = lib.xkb_keymap_mod_get_index(self._map, xkb_name)
                self._bits[mod] = 1 << index if index < 32 else 0
        except BaseException:
            self.close()
            raise

    def close(self):
        lib = _lib()
        for unref, attr in ((lib.xkb_state_unref, "_state"), (lib.xkb_keymap_unref, "_map"),
                            (lib.xkb_context_unref, "_context")):
            if getattr(self, attr):
                unref(getattr(self, attr))
                setattr(self, attr, None)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def syms(self, code: int, mods: int = 0) -> tuple:
        """The keysyms a key (Linux key code) types with SHIFT, CAPS and ALTGR. () for
        nothing, also when AltGr changes nothing on that key. Num Lock is on."""
        lib = _lib()
        mask = self._bits[0]
        for mod in (SHIFT, ALTGR):
            if mods & mod:
                mask |= self._bits[mod]
        lib.xkb_state_update_mask(self._state, mask, 0, self._bits[CAPS] if mods & CAPS else 0,
                                  0, 0, 0)
        if mods & ALTGR and lib.xkb_state_key_get_level(self._state, code + 8, 0) not in (2, 3):
            return ()
        found = ctypes.POINTER(ctypes.c_uint32)()
        n = lib.xkb_state_key_get_syms(self._state, code + 8, ctypes.byref(found))
        if n > 1:
            return tuple(found[i] for i in range(n))
        sym = lib.xkb_state_key_get_one_sym(self._state, code + 8)    # applies Caps Lock
        return (sym,) if sym else ()


def _sym_name(sym: int) -> str:
    buf = ctypes.create_string_buffer(64)
    _lib().xkb_keysym_get_name(sym, buf, len(buf))
    return buf.value.decode()


# ---- The layout -------------------------------------------------------------------------

def base_layout(tag: str, override: bool) -> str:
    """The layout that the keys without an output type: that of the replaced built-in
    language, as the OS language switch finds it, else US."""
    if not override:
        return "us"
    from polyhost.input.xkb_variants import xkb_variant
    from polyhost.lang.lang_compat import LangComp
    lang, country = tag.split("-")[0], tag.split("-")[-1]
    names = [country.lower(), *(LangComp("linux").get_alternatives(lang, country) or ())]
    pair = xkb_variant(lang, country)
    if pair:
        names.insert(0, f"{pair[0]}({pair[1]})")
    for name in names:
        try:
            Keymap(name).close()
            return name
        except XkbError:
            continue
    return "us"


def generate(tag: str, keys: dict, override: bool = False, title: str = "") -> Layout:
    """The Layout of a user language description. `title` is the user's own name for it. UserLanguageError for a bad
    description, XkbError when it has no output or libxkbcommon cannot be used."""
    legends, outputs = user_lang_outputs.split(keys)
    # The legends as stored: with the Shift capital a single letter implies.
    shown = user_lang_outputs.normalize(keys) if legends else {}
    if not outputs:
        raise XkbError("this language types nothing of its own: no key has an output")
    base = base_layout(tag, override)
    layout = Layout(layout_name(tag), tag, base, "", title=clean_title(title))
    names = user_languages.key_names()
    lines, level3 = [], False
    with Keymap(base) as keymap:
        done = {}
        for row, cells in user_lang_outputs.by_key(outputs).items():
            code = _LINUX_CODES[user_lang_outputs._keycode(names[row], names[row])]
            if code in done:
                layout.skipped += [(names[row], user_languages.LEVEL_NAMES[v], SAME_KEY)
                                   for v in cells]
                continue
            done[code] = names[row]
            legend = shown.get(names[row], {})
            typed = {}
            for v, (kind, payload) in cells.items():
                variant = user_languages.LEVEL_NAMES[v]
                typed[v], why = _cell_syms(keymap, kind, payload, legend.get(variant, ""))
                if why:
                    layout.skipped.append((names[row], variant, why))
            levels = _levels(keymap, code, typed, legend)
            level3 = level3 or 3 in typed or 4 in typed
            lines.append(_key_line(code, levels))
            base_syms, shift, altgr, both, caps = levels
            layout.expected.update({
                (code, 0): base_syms, (code, SHIFT): shift, (code, ALTGR): altgr,
                (code, ALTGR | SHIFT): both, (code, CAPS): caps})
    layout.text = "\n".join([
        f"// {tag}: written by PolyKybdHost, replaced at the next installation.",
        *([f"// name: {layout.title}"] if layout.title else []),
        "default partial alphanumeric_keys",
        'xkb_symbols "basic" {',
        f'    include "{base}"',
        f'    name[Group1] = "{description(tag)}";',
        *lines,
        *(['    include "level3(ralt_switch)"'] if level3 else []),
        "};", ""])
    return layout


def tag_of(text: str) -> str:
    """The language tag in the first line of generate()'s text, "" for another file."""
    found = re.match(r"// ([A-Za-z0-9-]+): written by PolyKybdHost", text)
    return found.group(1) if found else ""


def title_of(text: str) -> str:
    """The user's own name in generate()'s text, "" without one."""
    found = re.search(r"^// name: (.+)$", text, re.M)
    return found.group(1) if found else ""


def clean_title(text: str) -> str:
    """A name as one line of printable text. Without a double quote, which cannot be passed
    to the installation on Windows, and without an @ at the start: Windows reads such a name
    as "@file,-number", a text in that file."""
    text = "".join(c if c.isprintable() else " " for c in text).replace('"', "'")
    return " ".join(text.split()).lstrip("@ ")


def description(tag: str) -> str:
    """The name the desktop's keyboard settings show."""
    return f"PolyKybd {builtin_layout.language_tag(tag)}" + \
        (" (built-in)" if tag.startswith(builtin_layout.PREFIX) else "")


@functools.lru_cache(maxsize=1)
def _split_letters():
    """{letter + mark: one character}, for the letters that NFC splits (U+09DC, a letter
    with a nukta)."""
    letters = {unicodedata.normalize("NFC", c): c for c in map(chr, range(0x900, 0xFB50))}
    return {pair: c for pair, c in letters.items() if len(pair) == 2}


def _cell_syms(keymap, kind, payload, legend):
    """(keysyms, None) of one output, or ((), why it cannot be installed)."""
    lib = _lib()
    if kind == REMAP:
        keycode, bits = payload
        mods = (SHIFT if bits & MODS["shift"] else 0) | (ALTGR if bits & MODS["altgr"] else 0)
        code = _LINUX_CODES.get(keycode)
        syms = keymap.syms(code, mods) if code else ()
        return syms, None if syms else NOTHING_THERE
    if kind == DEAD:
        mark = payload or {g: m for m, g in user_lang_outputs.DEAD_GLYPHS.items()}.get(legend)
        name = _DEAD_KEYS.get(ord(mark)) if mark else None
        sym = lib.xkb_keysym_from_name(f"dead_{name}".encode(), 0) if name else 0
        return ((sym,), None) if sym else ((), NO_DEAD_KEY)
    text = payload or user_lang_outputs.typed_text(legend) or ""
    if len(text) != 1:
        # "e" + acute is one character, é, in its composed form. (U+095F has two there.)
        text = unicodedata.normalize("NFC", text)
        text = _split_letters().get(text, text)
    if len(text) != 1:
        return (), SEVERAL_CHARACTERS
    # The named keysym where one exists: the compose tables know those.
    return (lib.xkb_utf32_to_keysym(ord(text)),), None


def _levels(keymap, code, typed, legend):
    """The keysyms at base, Shift, AltGr, Shift+AltGr and Caps Lock."""
    base = typed.get(0, keymap.syms(code))
    shift = typed.get(1, keymap.syms(code, SHIFT))
    if 2 in typed:
        caps = typed[2]
    elif 0 not in typed and 1 not in typed:
        caps = keymap.syms(code, CAPS)
    elif not legend.get("caps"):
        caps = shift                     # an empty Caps legend: Caps Lock acts as Shift
    elif legend["caps"] == legend.get("normal"):
        caps = base
    elif legend["caps"] == legend.get("shift"):
        caps = shift
    else:
        caps = keymap.syms(code, CAPS)
    return (base, shift, typed.get(3, keymap.syms(code, ALTGR)),
            typed.get(4, keymap.syms(code, ALTGR | SHIFT)), caps)


#: Linux key code -> the xkb key name, for the keys a user language covers.
_KEY_NAMES = {
    **{2 + i: f"AE{i + 1:02}" for i in range(12)},
    **{16 + i: f"AD{i + 1:02}" for i in range(12)},
    **{30 + i: f"AC{i + 1:02}" for i in range(11)},
    **{44 + i: f"AB{i + 1:02}" for i in range(10)},
    1: "ESC", 14: "BKSP", 15: "TAB", 28: "RTRN", 41: "TLDE", 43: "BKSL", 57: "SPCE", 86: "LSGT"}


def _key_line(code, levels):
    def level(syms):
        names = [_sym_name(s) for s in syms]
        return "NoSymbol" if not names else names[0] if len(names) == 1 \
            else "{ " + ", ".join(names) + " }"
    base, shift, altgr, both, caps = levels
    # Caps Lock on: SEMIALPHABETIC swaps base and Shift; PLUS_LOCK has a fifth level
    # for Caps Lock alone, and Shift stays Shift. Neither changes AltGr.
    like_shift = caps == shift
    # "replace": without it, NoSymbol keeps what the base layout types.
    out = [base, shift, altgr, both] + ([] if like_shift else [caps])
    kind = "FOUR_LEVEL_SEMIALPHABETIC" if like_shift else "FOUR_LEVEL_PLUS_LOCK"
    return (f"    replace key <{_KEY_NAMES[code]}> {{ type[Group1] = \"{kind}\", "
            f"symbols[Group1] = [ {', '.join(level(s) for s in out)} ] }};")


def verify(layout: Layout) -> None:
    """Load the layout as the desktop will, from a temporary folder, and compare every
    changed key. XkbError when it does not load or types something else."""
    with tempfile.TemporaryDirectory(prefix="polykybd-xkb-") as folder:
        os.mkdir(os.path.join(folder, "symbols"))
        with open(os.path.join(folder, "symbols", layout.name), "w", encoding="utf-8") as f:
            f.write(layout.text)
        with Keymap(layout.name, folder) as keymap:
            for (code, mods), syms in layout.expected.items():
                found = keymap.syms(code, mods)
                if found != syms:
                    raise XkbError(
                        f"the layout {layout.name} types {[_sym_name(s) for s in found]} on "
                        f"<{_KEY_NAMES[code]}> with modifiers {mods}, not "
                        f"{[_sym_name(s) for s in syms]}")
