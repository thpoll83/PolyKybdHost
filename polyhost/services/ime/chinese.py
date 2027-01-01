"""Pinyin, Zhuyin and Cangjie to Chinese candidates.

A candidate is (letters used, text), as for Japanese. The words and how often they are used come
from the lists in res/ime. The order: the best two sentences for the whole text, then the words at
its start, the longest first. What the user picked for the same letters comes first in its group.

A syllable at the end of the text can be unfinished: `nih` finds 你好. Letters that make no
syllables are read as the first letters of a word: `nh` finds 你好."""
from __future__ import annotations

import heapq
import lzma
import os
import re
from array import array

from polyhost.services.ime.japanese import MAX_TEXT, units

#: 15 pages of 10: the page number has 4 bits in the report.
MAX_CANDIDATES = 150
_SENTENCES, _KEPT, _WORDS = 2, 8, 60
_MAX_SYLLABLES = 7
#: Added to the cost of each word of a sentence, and of a word whose end is not typed yet.
_PER_WORD, _UNFINISHED = -5, 15
#: How many keys one unfinished syllable looks at.
_MAX_KEYS = 40000
_WORD = re.compile(r"([^\d ]+)(\d+)")
CANGJIE_LETTERS = "日月金木水火土竹戈十大中一弓人心手口尸廿山女田難卜重"
_FOLDER = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "res", "ime")


class WordList:
    """The sorted lines `key TAB word cost word cost ...` in one block of memory."""

    def __init__(self, data: bytes):
        self._data = data if data.endswith(b"\n") or not data else data + b"\n"
        self._starts = array("I", [0])
        at = self._data.find(b"\n")
        while at >= 0:
            self._starts.append(at + 1)
            at = self._data.find(b"\n", at + 1)

    def __len__(self):
        return len(self._starts) - 1

    def key(self, i: int) -> bytes:
        start = self._starts[i]
        return self._data[start:self._data.index(b"\t", start)]

    def words(self, i: int) -> list:
        """[(cost, word)], the best one first."""
        line = self._data[self._starts[i]:self._starts[i + 1] - 1]
        return [(int(cost), word) for word, cost in _WORD.findall(line[line.index(b"\t") + 1:].decode())]

    def find(self, key: bytes) -> int:
        """The first line whose key is not before this one."""
        low, high = 0, len(self)
        while low < high:
            middle = (low + high) // 2
            if self.key(middle) < key:
                low = middle + 1
            else:
                high = middle
        return low

    def get(self, key: bytes) -> list:
        i = self.find(key)
        return self.words(i) if i < len(self) and self.key(i) == key else []


def read(name: str) -> WordList:
    with lzma.open(os.path.join(_FOLDER, name + ".txt.xz")) as f:
        return WordList(f.read())


def _collect(groups, limit=MAX_CANDIDATES) -> list:
    """The first candidates with different texts."""
    found: dict = {}
    for used, text in groups:
        if text not in found and units(text) <= MAX_TEXT:
            found[text] = used
            if len(found) == limit:
                break
    return [(used, text) for text, used in found.items()]


class Syllables:
    """Pinyin or Zhuyin. Not for two threads at once."""
    #: Two ways to type a syllable: nüe is nve or nue.
    ALSO = {"nue": "nve", "lue": "lve"}

    def __init__(self, words: WordList):
        self._list = words
        self._syllables = {}
        i = words.find(b"=")
        while i < len(words) and words.key(i).startswith(b"="):
            i += 1
        # Keys with one syllable: a jump over the longer ones that start with it.
        n = len(words)
        while i < n:
            key = words.key(i)
            syllable = key[:key.index(b"'") + 1]
            if key == syllable:
                self._syllables[syllable[:-1].decode()] = syllable[:-1].decode()
            i = words.find(syllable + b"\xff")
        self._syllables.update({a: b for a, b in self.ALSO.items() if b in self._syllables})
        self._longest = max(map(len, self._syllables), default=0)
        self._starts = {s[:n] for s in self._syllables for n in range(1, len(s) + 1)}
        self._nodes: dict = {}
        self._ends: dict = {}

    def _node(self, key: str) -> tuple:
        """(is there a longer key, the words of this key)."""
        found = self._nodes.get(key)
        if found is None:
            if len(self._nodes) > 20000:
                self._nodes.clear()
            raw = key.encode()
            i = self._list.find(raw)
            there = i < len(self._list) and self._list.key(i).startswith(raw)
            exact = there and self._list.key(i) == raw
            words = self._list.words(i) if exact else []
            if exact:
                i += 1
            more = i < len(self._list) and self._list.key(i).startswith(raw)
            found = self._nodes[key] = (more, words)
        return found

    def _unfinished(self, key: str, tail: str) -> list:
        """The words whose last syllable starts with `tail`."""
        raw = (key + tail).encode()
        found = self._ends.get(raw)
        if found is None:
            syllables, best = key.count("'") + 1, {}
            i = self._list.find(raw)
            for j in range(i, min(i + _MAX_KEYS, len(self._list))):
                k = self._list.key(j)
                if not k.startswith(raw):
                    break
                if k.count(b"'") == syllables:
                    for cost, word in self._list.words(j)[:10]:
                        if cost < best.get(word, 1 << 30):
                            best[word] = cost
            if len(self._ends) > 2000:
                self._ends.clear()
            found = self._ends[raw] = heapq.nsmallest(40, ((c + _UNFINISHED, w) for w, c in best.items()))
        return found

    def _from(self, text: str, start: int) -> dict:
        """The words that start there: end -> {word: cost}."""
        out: dict = {}

        def add(end, words):
            best = out.setdefault(end, {})
            for cost, word in words:
                if cost < best.get(word, 1 << 30):
                    best[word] = cost

        todo = [(start, "", 0)]
        while todo:
            at, key, n = todo.pop()
            for length in range(1, self._longest + 1):
                syllable = self._syllables.get(text[at:at + length]) if at + length <= len(text) else None
                if syllable is None:
                    continue
                end = at + length
                if text[end:end + 1] == "'":
                    end += 1
                longer, words = self._node(f"{key}{syllable}'")
                if words:
                    add(end, words)
                if longer and end < len(text) and n + 1 < _MAX_SYLLABLES:
                    todo.append((end, f"{key}{syllable}'", n + 1))
            if text[at:] in self._starts:
                add(len(text), self._unfinished(key, text[at:]))
        return out

    def candidates(self, text: str, picked=lambda reading: ()) -> list:
        if not text:
            return []
        best = [[] for _ in range(len(text) + 1)]      # the sentences up to there: (cost, text)
        best[0] = [(0, "")]
        first: dict = {}
        for start in range(len(text)):
            if not best[start]:
                continue
            found = self._from(text, start)
            first = first or found
            for end, words in found.items():
                cheapest = heapq.nsmallest(_KEPT, ((c, w) for w, c in words.items()))
                texts = {t: c for c, t in best[end]}
                for cost, word in cheapest:
                    for before, sentence in best[start]:
                        new, t = before + cost + _PER_WORD, sentence + word
                        if new < texts.get(t, 1 << 30):
                            texts[t] = new
                best[end] = heapq.nsmallest(_KEPT, ((c, t) for t, c in texts.items()))
        whole = max(end for end, found in enumerate(best) if found)
        groups = [(len(text), t) for t in picked(text.rstrip("'"))]
        if whole < len(text):
            groups += [(len(text), w) for _c, w in self._list.get(f"={text}".encode())]
        if whole:
            groups += [(whole, t) for _c, t in best[whole][:_SENTENCES]]
        for end in sorted(first, reverse=True):
            if end < len(text):
                groups += [(end, t) for t in picked(text[:end].rstrip("'"))]
            groups += [(end, w) for _c, w in sorted((c, w) for w, c in first[end].items())]
        return _collect(groups)


class Cangjie:
    """The characters with exactly this code come first, then the ones whose code starts with
    it. Codes typed without a Space between them are cut where the fewest characters come out."""
    _LETTER = {c: chr(ord("a") + i) for i, c in enumerate(CANGJIE_LETTERS)}
    _LONGEST = 5

    def __init__(self, words: WordList):
        self._list = words

    def candidates(self, text: str, picked=lambda reading: ()) -> list:
        code = "".join(self._LETTER.get(c, "?") for c in text)
        exact = {n: self._list.get(code[:n].encode()) for n in range(1, min(len(code), self._LONGEST) + 1)}
        groups = [(len(text), t) for t in picked(text)] + [(len(text), w) for _c, w in exact.get(len(text), ())]
        longer, raw = [], code.encode()
        i = self._list.find(raw)
        while i < len(self._list) and self._list.key(i).startswith(raw):
            if self._list.key(i) != raw:
                longer += self._list.words(i)
            i += 1
        groups += [(len(text), w) for _c, w in heapq.nsmallest(MAX_CANDIDATES, longer)] or self._cut(code)
        for n in sorted(exact, reverse=True):
            if n < len(text):
                groups += [(n, t) for t in picked(text[:n])] + [(n, w) for _c, w in exact[n]]
        return _collect(groups)

    def _cut(self, code: str) -> list:
        best = {0: (0, 0, "")}          # characters, cost, text
        for end in range(1, len(code) + 1):
            for start in range(max(0, end - self._LONGEST), end):
                words = self._list.get(code[start:end].encode()) if start in best else None
                if words:
                    count, cost, text = best[start]
                    new = (count + 1, cost + words[0][0], text + words[0][1])
                    best[end] = min(best.get(end, new), new)
        end = max(best)
        return [(end, best[end][2])] if end else []


def load(language: str):
    """"zhCN", "zhTW" or "zhHK"."""
    if language == "zhHK":
        return Cangjie(read("cangjie"))
    return Syllables(read("cn" if language == "zhCN" else "tw"))
