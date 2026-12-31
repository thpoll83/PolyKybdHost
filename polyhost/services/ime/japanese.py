"""Kana to candidates.

A candidate is (kana used, text). It covers the whole text or only its first words, so that a
long sentence with a wrong word can be typed word by word. The order, for a page of ten:
two for the whole text, eight for the first word, then the longer beginnings, and at the end
the same in katakana and hiragana. What the user picked for a reading comes first in its
group."""
from __future__ import annotations

import os
import shlex

from polyhost.services.ime import packages

MAX_CANDIDATES = 30
#: What the keyboard types for one candidate, in UTF-16 units (IME_TEXT_MAX of the firmware).
MAX_TEXT = 64
_SENTENCES = 8
_PER_READING = 12
_WHOLE = 2
_FIRST_WORD, _SECOND, _OTHERS = 8, 3, 2
_RC = "polykybd.rc"


def units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def katakana(text: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in text)


def finished(text: str) -> str:
    """Without the letters at the end that are no kana yet."""
    return text.rstrip("abcdefghijklmnopqrstuvwxyz")


class Japanese:
    """Not for two threads at once. Raises ImportError without the MeCab package and
    RuntimeError or OSError when the dictionary cannot be read."""

    def __init__(self, path: str, characters=None):
        """`characters`: the ones a picture can show; a candidate with another one is left
        out."""
        import MeCab
        rc = os.path.join(path, _RC)
        with open(rc, "w", encoding="utf-8") as f:
            f.write("node-format-seg = %m\\t%H\\n\nunk-format-seg = %m\\t%m\\n\neos-format-seg = EOS\\n\n")
        self._tagger = MeCab.Tagger(f"-d {shlex.quote(path)} -r {shlex.quote(rc)} -Oseg")
        self._characters = characters
        # The first lookup reads the dictionary from the disk: up to 0.4 s.
        self.candidates("きょうはてんきがいい")

    def _sentences(self, kana: str, n: int) -> list:
        """The `n` best ones, each a list of (reading, text)."""
        out = []
        for sentence in (self._tagger.parseNBest(n, kana) or "").split("EOS\n"):
            words = [tuple(line.split("\t", 1)) for line in sentence.splitlines() if "\t" in line]
            if words:
                out.append(words)
        return out

    def _texts(self, kana: str, n: int) -> list:
        return list(dict.fromkeys("".join(t for _r, t in s) for s in self._sentences(kana, n)))

    def _can_type(self, text: str) -> bool:
        return (bool(text.strip()) and units(text) <= MAX_TEXT
                and (self._characters is None or all(ord(c) in self._characters for c in text)))

    def candidates(self, text: str, picked=lambda reading: ()) -> list:
        kana = finished(text)
        if not kana:
            return []
        whole, sentences = len(kana), self._sentences(kana, _SENTENCES)
        # Where the good sentences end their first words.
        ends = [len(sentences[0][0][0])] if sentences else [whole]
        for sentence in sentences:
            end = 0
            for reading, _text in sentence[:3]:
                end += len(reading)
                if end not in ends:
                    ends.append(end)
        groups = [[(end, t) for t in (*picked(kana[:end]), *self._texts(kana[:end], _PER_READING))]
                  for end in ends]
        found = [(whole, t) for t in (*picked(kana), *self._texts(kana, 6)[:_WHOLE])]
        for i, group in enumerate(groups):
            found += group[:_FIRST_WORD if i == 0 else _SECOND if i == 1 else _OTHERS]
        for group in groups:
            found += group
        first = ends[0]
        found += [(whole, katakana(kana)), (first, katakana(kana[:first])), (first, kana[:first]), (whole, kana)]
        found = [c for c in dict.fromkeys(found) if self._can_type(c[1])]
        return found[:MAX_CANDIDATES]


def load(path: str) -> Japanese:
    from fontTools.ttLib import TTFont
    with TTFont(os.path.join(path, packages.FONT), lazy=True) as font:
        characters = frozenset(font.getBestCmap())
    return Japanese(path, characters)
