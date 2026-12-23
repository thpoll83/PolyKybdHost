"""Read a CLDR Keyboard 3.0 file (LDML, one layout) as a user language.

The files are in https://github.com/unicode-org/cldr/tree/main/keyboards/3.0. The result
has the form that user_languages and user_lang_outputs take: a legend and an output per key
and level.

- Levels: no modifier, Shift, Caps Lock, AltGr, Shift+AltGr. Other levels are counted,
  not kept.
- The legend is the file's `display`, else the output (tr35 part 7, Element: display).
- A dead key is a key whose output starts rules (`transform`) that put one accent on a
  letter. A marker (`\\m{name}`) or a character (`~`) can be such an output.
- The other rules need an input method. They are named, not kept.

`res/cldr_keyboard/` holds the files that every layout imports (CLDR keyboards/import).
"""

from __future__ import annotations

import collections
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from typing import NamedTuple
from xml.parsers import expat

from polyhost.services import user_languages
from polyhost.services.user_lang_outputs import DEAD_GLYPHS, _is_typable, _mark_glyphs
from polyhost.services.user_languages import LEVEL_NAMES, MAX_CODEPOINTS, UserLanguageError
from polyhost.services.win_layout import CODES, SPACE

IMPORT_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "res", "cldr_keyboard")
_IMPLIED = ("keys-Latn-implied.xml", "scanCodes-implied.xml")
#: One `modifiers` entry -> our level.
_LEVELS = {frozenset({"none"}): "normal", frozenset({"shift"}): "shift",
           frozenset({"caps"}): "caps", frozenset({"altR"}): "altgr",
           frozenset({"ctrl", "alt"}): "altgr", frozenset({"alt"}): "altgr",
           frozenset({"altR", "shift"}): "shift_altgr",
           frozenset({"ctrl", "alt", "shift"}): "shift_altgr",
           frozenset({"alt", "shift"}): "shift_altgr"}
#: No keycap font has it: the keyboard's glyphs of marks bring their own circle.
_DOTTED_CIRCLE = "\u25CC"
#: Accent character -> the mark it stands for, and back for a mark without a dead-key glyph.
_ACCENTS = {"`": "\u0300", "^": "\u0302", "~": "\u0303", "-": "\u0335", "/": "\u0338",
            ".": "\u0323", ",": "\u0326"}
_SPACING = {mark: char for char, mark in _ACCENTS.items()}
_MARKER = re.compile(r"\\m\{([^}.]+)\}")
_START = re.compile(r"\\m\{[^}.]+\}|[^\\$(\[{]")        # what a rule starts with
_ONE = re.compile(r"\(?(\$\[(\w+)\]|[^\\$(){}\[\]|*+?.])\)?")


class Layout(NamedTuple):
    keys: dict            # {"KC_Q": {"normal": "ŧ", "output": {"normal": "legend"}}}
    locale: str           # as in the file, often without a country ("mt")
    name: str
    left_out: int         # keys on levels that a user language does not have
    too_long: list        # names of keys with more characters than a cell takes
    no_accent: list       # names of keys whose rules put no single accent on a letter
    rules: list           # rules that the keyboard does not follow, as "ab → c"


def _check(data: bytes) -> None:
    """Refuse entities: a small file could expand to gigabytes, or name another file."""
    def entity(*_args):
        raise UserLanguageError("the file defines XML entities")
    parser = expat.ParserCreate()
    parser.EntityDeclHandler = entity
    parser.Parse(data, True)


def _root(data: bytes):
    _check(data)
    root = ET.fromstring(data)
    for el in root.iter():
        if isinstance(el.tag, str):
            el.tag = el.tag.rpartition("}")[2]
    return root


def _shipped(name: str):
    with open(os.path.join(IMPORT_DIR, name), "rb") as f:
        return _root(f.read())


def _children(el) -> list:
    """The children, with each CLDR import replaced by its contents."""
    out = []
    for child in ([] if el is None else el):
        if child.tag != "import":
            out.append(child)
            continue
        name = (child.get("path") or "").rpartition("/")[2]
        if child.get("base") != "cldr" or name not in os.listdir(IMPORT_DIR) \
                or not name.endswith(".xml"):
            raise UserLanguageError(f"the file imports {child.get('path')!r}, which PolyHost "
                                    "does not have")
        out += list(_shipped(name))
    return out


def _unescape(text: str) -> str:
    """\\u{41 42} -> AB."""
    def chars(m):
        return "".join(chr(int(h, 16)) for h in m[1].split())
    return re.sub(r"\\u\{([0-9A-Fa-f ]+)\}", chars, text)


class _File:
    def __init__(self, data: bytes):
        root = _root(data)
        if root.tag != "keyboard3":
            raise UserLanguageError("this is not a CLDR Keyboard 3.0 file")
        self.locale = root.get("locale") or ""
        info = root.find("info")
        self.name = (info.get("name") if info is not None else None) or self.locale
        self.strings, self.sets = {}, {}
        # A variable can name earlier ones, so each could double the one before. What the
        # variables of a file add in total may not be longer than the file itself.
        self.room = len(data)
        for el in _children(root.find("variables")):
            if el.tag == "string":
                self.strings[el.get("id")] = self.text(el.get("value"))
            elif el.tag == "set":
                items = []
                for item in (el.get("value") or "").split():
                    ref = re.fullmatch(r"\$\[(\w+)\]", item)
                    if ref:
                        self._grow(len(self.sets.get(ref[1], [])))
                    items += self.sets.get(ref[1], []) if ref else [self.text(item)]
                self.sets[el.get("id")] = items
        self.keys = {}
        for el in [*_shipped(_IMPLIED[0]), *_children(root.find("keys"))]:
            if el.tag == "key":
                self.keys[el.get("id")] = self.text(el.get("output"))
        self.display = {}
        for el in _children(root.find("displays")):
            if el.tag == "display":
                kind = "keyId" if el.get("keyId") is not None else "output"
                self.display[kind, self.text(el.get(kind))] = self.text(el.get("display"))
        forms = {el.get("id"): [[int(c, 16) for c in row.get("codes", "").split()]
                                for row in el.iter("scanCodes")]
                 for el in [*_shipped(_IMPLIED[1]), *_children(root.find("forms"))]
                 if el.tag == "form"}
        self.layers = []                      # [(modifiers, [[(scan code, key id)]])]
        for group in root.findall("layers"):
            rows = forms.get(group.get("formId"))
            if rows is None:                  # "touch"
                continue
            for layer in _children(group):
                got = [(row.get("keys") or "").split() for row in layer.iter("row")]
                self.layers.append((layer.get("modifiers") or "none",
                                    [list(zip(c, k)) for c, k in zip(rows, got)]))
            break
        self.rules = [el for group in root.findall("transforms") if group.get("type") == "simple"
                      for part in _children(group) for el in _children(part)]
        self.other_rules = [self._describe(self.text(el.get("from")), self.text(el.get("to")),
                                           group.get("type") == "backspace")
                            for group in root.findall("transforms")
                            if group.get("type") != "simple" for el in group.iter()
                            if el.tag in ("transform", "reorder")]

    def _grow(self, n: int) -> None:
        self.room -= n
        if self.room < 0:
            raise UserLanguageError("the variables of the file are too long")

    def text(self, value) -> str:
        """`value` with its variables and escapes resolved; \\m{...} stays."""
        value = value or ""
        self._grow(sum(len(self.strings.get(name, ""))
                       for name in re.findall(r"\$\{(\w+)\}", value)))
        value = re.sub(r"\$\{(\w+)\}", lambda m: self.strings.get(m[1], m[0]), value)
        return _unescape(value)

    def legend(self, key: str) -> str:
        output = self.keys[key]
        for name in (("keyId", key), ("output", output)):
            if name in self.display:
                return self.display[name].replace(_DOTTED_CIRCLE, "")
        if _MARKER.search(output):
            return ""
        return output

    @staticmethod
    def _describe(source: str, to: str, backspace=False) -> str:
        """A rule (its texts from text()) for a person to read: what is typed → what it becomes."""
        def plain(text):
            text = re.sub(r"\\m\{([^}]*)\}", r"‹\1›", text)
            text = re.sub(r"\(?\$\[[^\]]*\]\)?|\$\d", "…", text)     # one of a set
            text = re.sub(r"\\(.)", r"\1", text)
            return "".join(_DOTTED_CIRCLE + c if unicodedata.combining(c) and
                           (i == 0 or text[i - 1] == "…") else c for i, c in enumerate(text))
        return f"{plain(source)}{' ⌫' if backspace else ''} → {plain(to)}".strip()

    def accents(self) -> tuple[dict, list]:
        """({start of a rule: combining mark}, rules that are not of that kind)."""
        votes, start_of = collections.defaultdict(collections.Counter), []
        for rule in self.rules:
            start = mark = None
            # Once per rule: text() counts what the variables add.
            source, to = self.text(rule.get("from")), self.text(rule.get("to"))
            m = _START.match(source) if rule.tag == "transform" else None
            if m:
                start = m[0]
                mark = self._mark(source[m.end():], to)
                if mark:
                    votes[start][mark] += 1
            start_of.append((start, mark, (source, to)))
        marks = {start: c.most_common(1)[0][0] for start, c in votes.items()}
        # A marker without any rule (pt-t-k0-abnt2.xml) is the accent it displays.
        starts = {start for start, _mark, _rule in start_of}
        for (kind, output), shown in self.display.items():
            if kind == "output" and _MARKER.fullmatch(output) and output not in starts:
                mark = _ACCENTS.get(shown) or unicodedata.normalize("NFKD", shown)[1:]
                if len(mark) == 1 and "\u0300" <= mark <= "\u036F":
                    marks[output] = mark
        return marks, [self._describe(*rule) for start, mark, rule in start_of
                       if mark is None or marks[start] != mark] + self.other_rules

    def _mark(self, rest: str, to: str):
        """The combining mark the rule puts on every letter it takes, or None."""
        one = _ONE.fullmatch(rest)
        if not one:
            return None
        letters = self.sets.get(one[2]) if one[2] else [one[1]]
        if not letters or to.count("$1") > 1:
            return None
        mapped = re.fullmatch(r"\$\[1:(\w+)\]", to)
        if mapped:
            results = self.sets.get(mapped[1]) or []
        else:
            results = [to.replace("$1", x) for x in letters]
        if len(results) != len(letters):
            return None
        marks = set()
        for letter, result in zip(letters, results):
            letter, result = (unicodedata.normalize("NFD", t) for t in (letter, result))
            added = "".join((collections.Counter(result) - collections.Counter(letter)))
            # Compared in normal form: a cedilla goes before an accent that is there already.
            if not letter[:1].isalpha() or unicodedata.normalize("NFD", letter + added) != result:
                return None
            marks.add(added)
        mark = marks.pop() if len(marks) == 1 else ""
        return mark if len(mark) == 1 and "\u0300" <= mark <= "\u036F" else None


def _shown(text: str) -> str:
    """The legend of `text`. A mark alone gets the keyboard's glyph with a dotted circle."""
    glyphs = {mark: glyph for glyph, mark in _mark_glyphs().items()}
    return glyphs.get(text) or DEAD_GLYPHS.get(text) or text


def _level(modifiers: str):
    """The level of one `modifiers` entry, "other", or None."""
    return "other" if modifiers.strip() == "other" else _LEVELS.get(frozenset(modifiers.split()))


def _names() -> dict:
    """{scan code: names of the keys that the user-language format has for it}."""
    from polyhost.device.keys import KeyCode
    known, out = user_languages.key_names(), collections.defaultdict(list)
    for name in known:
        code = CODES.get(KeyCode[name].value)
        if code is not None and code != SPACE:
            out[code].append(name)
    return out


def read(data: bytes) -> Layout:
    """The layout in a CLDR Keyboard 3.0 file. UserLanguageError when it has none."""
    try:
        file = _File(data)
        marks, rules = file.accents()
    except (ET.ParseError, expat.ExpatError, ValueError, OverflowError) as e:
        if isinstance(e, UserLanguageError):
            raise
        raise UserLanguageError(f"the file cannot be read: {e}") from None
    if not file.layers:
        raise UserLanguageError("the file has no layout for a keyboard with keys, only for a "
                                "touch screen")
    names, keys = _names(), {}
    left_out, too_long, no_accent = 0, [], []
    layers = [([_level(m) for m in modifiers.split(",")], rows) for modifiers, rows in file.layers]
    explicit = {level for entries, _rows in layers for level in entries}
    for entries, rows in layers:
        # "other" is the layer of every level that no layer names.
        levels = [v for v in LEVEL_NAMES
                  if v in entries or ("other" in entries and v not in explicit)]
        cells = [(code, key) for row in rows for code, key in row
                 if code in names and file.keys.get(key)]
        if not levels:
            left_out += len(cells)
            continue
        for code, key in cells:
            output, label = file.keys[key], names[code][0]
            legend = _shown(file.legend(key))
            if output in marks:
                out = {"dead": marks[output]}
                if not legend and marks[output] not in DEAD_GLYPHS:
                    legend = _SPACING.get(marks[output], marks[output])
            elif "\\m{" in output:
                no_accent.append(label)
                out = None
            elif not _is_typable(output):
                too_long.append(label)
                out = None
            else:
                shown = _shown(output)
                out = "legend" if legend == shown and (shown == output or shown in _mark_glyphs()) \
                    else {"unicode": output}
            if len(legend) > MAX_CODEPOINTS:
                too_long.append(label)
                legend = legend[:MAX_CODEPOINTS]
            user_languages.check_legend(legend, label)
            for name in names[code]:
                for level in levels:
                    spec = keys.setdefault(name, {})
                    spec[level] = legend
                    if out:
                        spec.setdefault("output", {})[level] = out
    for spec in keys.values():
        spec.setdefault("shift", "")          # else the capital is filled in
    if not keys:
        raise UserLanguageError("the file has no keys that this keyboard has")
    return Layout(keys, file.locale, file.name, left_out, _unique(too_long),
                  _unique(no_accent), rules)


def _unique(names) -> list:
    return [n.removeprefix("KC_") for n in dict.fromkeys(names)]
