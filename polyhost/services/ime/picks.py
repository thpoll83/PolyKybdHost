"""What the user picked, so that it comes first the next time: reading -> texts, the last one
first. The file has words the user typed: it goes into no log and no log bundle."""
from __future__ import annotations

import json
import logging
import os
import threading

FORMAT = 1
#: Readings that are kept; the one that was not used for the longest time goes first.
MAX_READINGS = 5000
MAX_TEXTS = 3


class Picks:
    def __init__(self, path: str | None, log=None):
        self._path = path
        self._log = log or logging.getLogger("PolyHost")
        self._lock = threading.Lock()
        self._texts: dict = {}          # the oldest reading first
        self._changed = False
        self._load()

    def _load(self):
        if not self._path:
            return
        try:
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            self._log.warning("Kanji picks: could not read the file: %s", type(e).__name__)
            return
        texts = data.get("picks") if isinstance(data, dict) and data.get("format") == FORMAT else None
        if isinstance(texts, dict):
            self._texts = {r: [t for t in ts if isinstance(t, str)][:MAX_TEXTS]
                           for r, ts in list(texts.items())[-MAX_READINGS:] if isinstance(ts, list)}

    def for_reading(self, reading: str) -> tuple:
        with self._lock:
            return tuple(self._texts.get(reading, ()))

    def add(self, reading: str, text: str) -> None:
        with self._lock:
            texts = self._texts.pop(reading, [])
            self._texts[reading] = [text, *(t for t in texts if t != text)][:MAX_TEXTS]
            while len(self._texts) > MAX_READINGS:
                del self._texts[next(iter(self._texts))]
            self._changed = True

    def save_if_changed(self) -> bool:
        with self._lock:
            if not self._changed or not self._path:
                return False
            tmp = self._path + ".tmp"
            try:
                # Only this user can read it.
                with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w",
                          encoding="utf-8") as f:
                    json.dump({"format": FORMAT, "picks": self._texts}, f, ensure_ascii=False)
                os.replace(tmp, self._path)
            except OSError as e:
                self._log.warning("Kanji picks: could not write the file: %s", type(e).__name__)
                return False
            self._changed = False
            return True
