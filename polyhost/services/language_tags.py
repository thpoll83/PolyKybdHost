"""What a language tag means, and the tags in use, for the tag field of the Custom languages
window. "te-ST" is a correct tag, for Telugu in São Tomé & Príncipe: nobody who types it for
"test" expects that.

The names are English ones from CLDR (scripts/build_language_names.py).
"""
import functools
import json
import pathlib
import re
import unicodedata
from typing import NamedTuple

from polyhost.services.lang_sets import TAG_RE

#: The codes that ISO 639 keeps for private use, qaa to qtz: no real language ever gets one.
_OWN = re.compile(r"q[a-t][a-z]-(?:[A-Z][a-z]{3}-)?[A-Z]{2}")

FILE = pathlib.Path(__file__).parents[1] / "res" / "language_tags.json"


class Meaning(NamedTuple):
    language: str       # the names, "" for a code that has none
    country: str
    in_use: bool        # the language is in use in the country


@functools.lru_cache(maxsize=1)
def _data():
    return json.loads(FILE.read_text(encoding="utf-8"))


def meaning(tag) -> Meaning | None:
    """None when it is not a tag."""
    found = TAG_RE.fullmatch(tag)
    if not found:
        return None
    code, script, country = found.groups()
    data = _data()
    language = data["languages"].get(code, "")
    if language and script:
        language += f" ({data['scripts'].get(script, script)})"
    in_use = any(t.split("-")[0] == code and t.endswith("-" + country) for t in data["pairs"])
    return Meaning(language, data["countries"].get(country, ""), in_use)


def is_own(tag) -> bool:
    """A language that the user made up."""
    return bool(_OWN.fullmatch(tag))


def own_tag(used) -> str:
    """A tag for a language that the user made up, none of `used`. ISO 3166 keeps ZZ for
    private use too. Windows accepts these (measured with qab-Latn-ZZ)."""
    codes = {t.split("-")[0] for t in used}
    return next(f"qa{c}-ZZ" for c in "abcdefghijklmnopqrstuvwxyz" if f"qa{c}" not in codes)


def _plain(text):
    """Lower case, without accents. The Turkic dotless i counts as an i: its capital is the
    same I."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c)).replace("ı", "i")


@functools.lru_cache(maxsize=1)
def _entries():
    """[(tag, label, tag to search, words to search)], by name."""
    out = []
    for tag in _data()["pairs"]:
        found = meaning(tag)
        own = _data()["native"].get(tag.split("-")[0], "")
        words = _plain(f"{found.language} {found.country} {own}")
        out.append((tag, f"{found.language}, {found.country}: {tag}", tag.casefold(), words))
    return sorted(out, key=lambda e: _plain(e[1]))


def search(text) -> list:
    """[(tag, label)] of the tags in use that fit: the ones that start with the text, then
    the languages that do, then those with every word of it at the start of a word."""
    text = _plain(text.strip())
    if not text:
        return []
    wanted = text.replace(",", " ").split()
    found = []
    for tag, label, low, words in _entries():
        if low.startswith(text):
            rank = 0
        elif words.startswith(text):
            rank = 1
        elif all(f" {w}" in f" {words}" for w in wanted):
            rank = 2
        else:
            continue
        found.append((rank, tag, label))
    return [(tag, label) for _rank, tag, label in sorted(found, key=lambda f: f[0])]
