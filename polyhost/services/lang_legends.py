"""The legend each language key shows, and the key that shows a character.

Pure (no device I/O, no Qt). It reads the language table the host ships
(`res/preview/lang_lut.json`, exported from the firmware's `lang/lut/` tables by
`scripts/export_preview_data.py`) and follows the firmware's fallback rules
(`translate_keycode`): an empty normal legend shows the en-US one, an empty Shift
legend shows the en-US Shift legend only when the normal legend came from en-US too,
and AltGr has no fallback. User language slots (protocol 41) are read from the
keyboard and passed in as `services/user_languages.decode()` returns them.

The cells hold C string bodies (`U"\\b\\b@"`) and glyph macros (`UMLAUT_U`): this
resolves both like `tools/oled_preview.py` (`Lang.resolve`), and
`tests/services/lang_legends_test.py` compares the two over every language and key.
The leading control codes (below U+0020) only place the glyph, so they are dropped.

The table can be older than the keyboard's firmware: `table_fw_version` says which
firmware it came from.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import unicodedata

PREVIEW_DIR = pathlib.Path(__file__).resolve().parent.parent / "res" / "preview"

#: This computer in the keyboard's tables, which have legends per system.
SYSTEM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")

VAR_NORMAL, VAR_SHIFT, VAR_CAPS, VAR_ALTGR = 0, 1, 2, 3
_OS_CELLS = {"base": VAR_NORMAL, "shift": VAR_SHIFT, "caps": VAR_CAPS, "altgr": VAR_ALTGR}
_OS_KEYS = {"KC_LBRC": "KC_LEFT_BRACKET", "KC_RBRC": "KC_RIGHT_BRACKET"}
EN_US = 0

_KC_A, _KC_Z, _KC_1, _KC_0 = 0x04, 0x1D, 0x1E, 0x27
_KC_MINUS, _KC_SLASH, _KC_NONUS_BACKSLASH = 0x2D, 0x38, 0x64
_KC_SPACE, _KC_BACKSLASH, _KC_NONUS_HASH = 0x2C, 0x31, 0x32

_TOKEN = re.compile(r'[uU]"(?:\\.|[^"\\])*"|\S+')
_SIMPLE_ESCAPES = {'f': 0x0c, 'v': 0x0b, 'b': 0x08, 'n': 0x0a, 'r': 0x0d, 't': 0x09,
                   '0': 0, '\\': 0x5c, '"': 0x22}


def table_row(keycode: int) -> int | None:
    """The language-table row of a basic keycode, or None for a key with no language
    legend. Rows as in `tools/oled_preview.py` ROW. The # key left of Enter is the
    backslash key to the computer, so it has the legends of that key."""
    if keycode == _KC_NONUS_HASH:
        keycode = _KC_BACKSLASH
    if _KC_A <= keycode <= _KC_Z:
        return keycode - _KC_A + 2
    if _KC_1 <= keycode <= _KC_0:
        return keycode - _KC_1 + 28
    if _KC_MINUS <= keycode <= _KC_SLASH:
        return keycode - _KC_MINUS + 43
    if keycode == _KC_NONUS_BACKSLASH:
        return 55
    # Only a few layouts type a sign with the space bar; the others show its icon.
    return 42 if keycode == _KC_SPACE else None


LANGUAGE_KEYCODES = tuple(kc for kc in list(range(_KC_A, _KC_0 + 1))
                          + list(range(_KC_MINUS, _KC_SLASH + 1)) + [_KC_NONUS_BACKSLASH])


def compact_code(code: str) -> str:
    """"de-DE" or "deDE" -> "deDE", the form the keyboard reports."""
    return str(code).replace("-", "").replace("_", "")


def parse_u_string(content: str) -> list[int]:
    """Codepoints from the body of a C U"..." literal (\\xHH.., \\f, \\b and the rest)."""
    cps, i = [], 0
    while i < len(content):
        c = content[i]
        if c == "\\" and i + 1 < len(content):
            nx = content[i + 1]
            if nx == "x":
                j, digits = i + 2, ""
                while j < len(content) and content[j] in "0123456789abcdefABCDEF":
                    digits += content[j]
                    j += 1
                cps.append(int(digits, 16))
                i = j
                continue
            cps.append(_SIMPLE_ESCAPES.get(nx, ord(nx)))
            i += 2
            continue
        cps.append(ord(c))
        i += 1
    return cps


def visible(cps) -> str:
    """The legend text: the codepoints from U+0020 up (the rest only place it)."""
    return "".join(chr(c) for c in cps or () if c >= 0x20)


class LangTable:
    """The shipped language table. `ok` is False when it is absent or unreadable.

    `system` ("windows", "linux" or "macos") gives the legends of the keyboard on that
    system (lang/os_legends.yaml in the firmware), None the table without them."""

    def __init__(self, directory=None, system: str | None = None):
        self.dir = pathlib.Path(directory or PREVIEW_DIR)
        self.system = system
        self._os_view: dict = {}
        self.ok = False
        self.reason = ""
        self.table_fw_version = ""
        self.langs: list[str] = []          # as the table writes them: "de-DE"
        self._grid: dict = {}
        self._named: dict = {}
        #: {tag: {"windows"/"linux"/"macos": {"KC_E": codepoints}}}: the AltGr legend while
        #: Shift is held, where it differs. None: the table is older than that legend.
        self.shift_altgr: dict | None = None
        try:
            lut = json.loads((self.dir / "lang_lut.json").read_text(encoding="utf-8"))
            named = json.loads((self.dir / "named_glyphs.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.reason = f"{type(exc).__name__}: {exc}"
            return
        self.table_fw_version = str(lut.get("fw_version", ""))
        self.langs = [str(x) for x in lut.get("langs", [])]
        self._grid = dict(lut.get("grid") or {})
        self.shift_altgr = lut.get("shift_altgr")
        self._named = {k: list(v) for k, v in (named.get("named") or {}).items()}
        for tag, blocks in (lut.get("os_cells") or {}).items() if self.system else ():
            for name, entry in (blocks.get(self.system) or {}).items():
                row = table_row(_keycode(_OS_KEYS.get(name, name)))
                for level, value in entry.items():
                    self._os_view[self.langs.index(tag), row, _OS_CELLS[level]] = value
        self.ok = bool(self.langs and self._grid)
        if not self.ok:
            self.reason = "the shipped language table is empty"

    def index(self, code: str) -> int | None:
        """The table index of a language code ("deDE" or "de-DE"), or None."""
        want = compact_code(code)
        for i, lang in enumerate(self.langs):
            if compact_code(lang) == want:
                return i
        return None

    def cell(self, lang_idx: int, row: int, var: int):
        """A raw cell, the one of the system first as in the firmware's lang_cell()."""
        if (lang_idx, row, var) in self._os_view:
            return self._os_view[lang_idx, row, var]
        return self._grid.get(f"{row},{2 + lang_idx * 4 + var}")

    def resolve(self, value) -> list[int] | None:
        """A cell's codepoints, as `oled_preview.Lang.resolve` reads them; None if empty."""
        if value is None or value == "":
            return None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return [ord(c) for c in str(int(value))]
        cps = []
        for match in _TOKEN.finditer(str(value).strip()):
            token = match.group(0)
            if token in self._named:
                cps += self._named[token]
                continue
            quoted = re.match(r'^[uU]"((?:\\.|[^"\\])*)"$', token)
            cps += parse_u_string(quoted.group(1) if quoted else token)
        return cps or None

    def key_legends(self, lang_idx: int, keycode: int) -> dict | None:
        """{"normal", "shift", "altgr"} for one key in one language (each a string or
        None), with the firmware's en-US fallbacks; None for a non-language key. A None
        shift means no Shift legend of its own: the keycap then shows the normal legend
        with Shift held, so `find` does not report the key for a Shift character."""
        row = table_row(keycode)
        if row is None:
            return None
        own_normal = self.resolve(self.cell(lang_idx, row, VAR_NORMAL))
        normal = own_normal if own_normal is not None else \
            self.resolve(self.cell(EN_US, row, VAR_NORMAL))
        shift = self.resolve(self.cell(lang_idx, row, VAR_SHIFT))
        if shift is None and own_normal is None:
            shift = self.resolve(self.cell(EN_US, row, VAR_SHIFT))
        altgr = self.resolve(self.cell(lang_idx, row, VAR_ALTGR))
        return {"normal": visible(normal) or None, "shift": visible(shift) or None,
                "altgr": visible(altgr) or None}

    def language_legends(self, code: str) -> dict | None:
        """{keycode: legends} for every language key, or None for an unknown code."""
        idx = self.index(code)
        if idx is None:
            return None
        return {kc: self.key_legends(idx, kc) for kc in LANGUAGE_KEYCODES}


def slot_legends(slot_keys: dict, en_us: dict) -> dict:
    """{keycode: legends} for a user language slot.

    `slot_keys` is `user_languages.decode()`'s {key name: {"normal", "shift", "caps",
    "altgr"}}; `en_us` is `LangTable.language_legends("enUS")`. The rules are the
    firmware's (docs/features/user-languages.md): an empty normal legend shows the
    en-US one and en-US fills an empty Shift legend of that key; a key with a normal
    legend and an empty Shift legend shows the normal legend with Shift held; an empty
    AltGr legend shows none."""
    from polyhost.services import user_languages
    names = user_languages.key_names()
    out = {}
    for kc in LANGUAGE_KEYCODES:
        name = names[user_languages.key_index(_kc_name(kc))]
        own = slot_keys.get(name) or {}
        base = en_us.get(kc) or {}
        normal = own.get("normal") or None
        shift = own.get("shift") or None
        if normal is None:
            normal = base.get("normal")
            if shift is None:
                shift = base.get("shift")
        out[kc] = {"normal": normal, "shift": shift, "altgr": own.get("altgr") or None}
    return out


def _keycode(name: str) -> int:
    from polyhost.device.keys import KeyCode
    return KeyCode[name].value


def table_key(keycode: int) -> str:
    """The name of a keycode in the firmware's tables: KC_LBRC, and KC_BACKSLASH for both
    keys that are the backslash key to the computer."""
    name = _kc_name(_KC_BACKSLASH if keycode == _KC_NONUS_HASH else keycode)
    return {host: table for table, host in _OS_KEYS.items()}.get(name, name)


def _kc_name(keycode: int) -> str:
    from polyhost.device.keys import KeyCode
    for kc in KeyCode:
        if kc.value == keycode:
            return kc.name
    raise KeyError(keycode)


def characters(text: str) -> list[str]:
    """`text` split into characters, a letter together with the combining marks after
    it ("e" + U+0301 is one), as a user-language legend holds them."""
    out = []
    for ch in text:
        if out and unicodedata.combining(ch):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def find(text: str, legends: dict) -> list[dict]:
    """For each character of `text` (in order, repeats once): the keycodes and the
    modifier that show it, as [{"char", "matches": [{"keycode", "hold"}]}]. `hold` is
    "none", "shift" or "altgr". A character no legend shows has no matches. A letter
    with combining marks is one character, compared in NFC form, so "é" typed as one
    code point or as "e" + U+0301 matches either form of the legend."""
    out, seen = [], set()
    for ch in characters(text):
        want = unicodedata.normalize("NFC", ch)
        if want in seen:
            continue
        seen.add(want)
        matches = []
        for kc, legend in legends.items():
            for hold, variant in (("none", "normal"), ("shift", "shift"), ("altgr", "altgr")):
                shown = legend.get(variant) if legend else None
                if shown and unicodedata.normalize("NFC", shown) == want:
                    matches.append({"keycode": kc, "hold": hold})
        out.append({"char": ch, "matches": matches})
    return out
