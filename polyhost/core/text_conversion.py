"""Kana into kanji for a keyboard that makes the kana itself (HID cmd 55, protocol v62).

The keyboard keeps the text that waits. This side reads it, sends the pictures of the
candidates into the overlay pool, and answers what the typist asked for: Space (the first
candidate), a key with Intl held (that candidate) or a page arrow. The keyboard then types
the answer. When this side stops reading, the keyboard types the kana as they are.

Everything here runs on the device worker, except loading and downloading the files, which
have a thread of their own. ⚠️ The text is what the user types: it goes into no log line."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

from polyhost.device.command_ids import TextConversion as T
from polyhost.device.poly_kybd import protocol_supports
from polyhost.services.ime import packages
from polyhost.services.ime.pictures import LARGE, MAX_PAYLOAD, SMALL, STRIP_HDR, shown

SETTING = "kanji_conversion"
#: Seconds between two reads: while text waits and shortly after, without text, and when the
#: keyboard types no Japanese. The keyboard waits 1 s for an answer (IME_HOST_TIMEOUT_MS).
TYPING_S, WAITING_S, OFF_S = 0.02, 0.05, 0.5
_TYPING_FOR_S = 2.0
_RETRY_S = 600.0
#: Reports with pictures between two reads, so that Space is answered soon.
_REPORTS_PER_READ = 4
#: Candidate pictures that stay in the overlay pool (of its 600). A page has up to 20.
MAX_PICTURES = 120
_DONE, _MORE, _FAILED = range(3)

OFF, LOADING, DOWNLOADING, READY, FAILED = "off", "loading", "downloading", "ready", "failed"


class _List:
    """The candidates of one text."""

    def __init__(self, serial, text, candidates):
        self.serial, self.text, self.candidates = serial, text, candidates
        self.page = 0
        self.sent = None             # what the keyboard shows of it

    @property
    def pages(self):
        return (len(self.candidates) + T.KEYS - 1) // T.KEYS

    def keys(self):
        return self.candidates[self.page * T.KEYS:(self.page + 1) * T.KEYS]


class TextConversion:
    def __init__(self, core, cache, picks, path=None, clock=time.monotonic):
        """`cache()`: the overlay cache of the keyboard, or None."""
        self._core, self._cache, self._picks, self._clock = core, cache, picks, clock
        self._path = path or packages.folder()
        self._engine = self._pictures = None
        self._lock = threading.Lock()
        self._thread = None
        self._cancel = threading.Event()
        self._stopped = False
        self._retry_at = 0.0
        self.state, self.percent = OFF, 0
        self.periodic = None         # the worker's: its interval changes with the typing
        self._list = None
        self._shown = None           # (serial, text, candidates on the keys) the keyboard has
        self._page_id = None         # the page request that was done
        self._typed_at = -_TYPING_FOR_S
        self._told = False           # the keyboard waits for this side
        # Pictures that are completely in the pool: key -> slot, the last used one last.
        self._there: OrderedDict = OrderedDict()

    # --- the files ----------------------------------------------------------
    def status(self) -> dict:
        return {"state": self.state, "percent": self.percent}

    def stop(self):
        self._stopped = True
        self._cancel.set()
        self._picks.save_if_changed()

    def settings_changed(self):
        """The user turned it on or off: a failed download is tried again at once."""
        self._retry_at = 0.0
        if not self._core.poly_settings.get(SETTING):
            self._cancel.set()
        else:
            self._prepare()

    def _prepare(self) -> bool:
        """Load the files, and download them first when they are not there. True when ready."""
        if self._engine is not None:
            return True
        with self._lock:
            if self._stopped or self._thread is not None or self._clock() < self._retry_at:
                return False
            self._cancel = threading.Event()
            self._thread = threading.Thread(target=self._load, args=(self._cancel,),
                                            name="kanji-files", daemon=True)
            self._thread.start()
        return False

    def _load(self, cancel):
        log = self._core.log
        try:
            import MeCab  # noqa: F401 - without it the 36 MB are of no use
            from polyhost.services.ime import japanese, pictures
            if not packages.installed(self._path):
                self.state, self.percent = DOWNLOADING, 0
                log.info("Kanji: downloading the dictionary and the font")

                def progress(done, total):
                    self.percent = 100 * done // total
                packages.install(self._path, progress=progress, cancel=cancel)
            self.state = LOADING
            engine, drawer = japanese.load(self._path), pictures.Pictures(self._path)
        except packages.DownloadCancelled:
            self.state = OFF
        except Exception as e:  # noqa: BLE001 - the keyboard types kana then
            self.state, self._retry_at = FAILED, self._clock() + _RETRY_S
            log.warning("Kanji: not available: %s: %s", type(e).__name__, str(e).strip()[:300])
            self._core.emit("overlay_warning", "The kanji dictionary could not be loaded. See the log.")
        else:
            self.state, self._engine, self._pictures = READY, engine, drawer
            log.info("Kanji: ready")
        finally:
            with self._lock:
                self._thread = None

    # --- the keyboard -------------------------------------------------------
    def _wanted(self) -> bool:
        core = self._core
        return (bool(core.poly_settings.get(SETTING)) and core.connected and not core.paused
                and not core.safe_mode
                and protocol_supports(core.keeb.protocol_version, "text_conversion")
                and core._typing.types_text("ja"))

    def tick(self, cancel=None):
        """The worker's periodic."""
        wait = OFF_S
        try:
            if self._wanted() and self._prepare():
                wait = self._serve(cancel)
            else:
                self._leave()
        finally:
            if self.periodic is not None:
                self.periodic.interval_s = wait

    def _leave(self):
        """Tell the keyboard once that nobody converts: Space then types kana at once."""
        told, self._told, self._list, self._shown = self._told, False, None, None
        core = self._core
        if told and core.connected and not core.paused and not core.safe_mode:
            core.keeb.read_text_conversion(False)

    def _serve(self, cancel) -> float:
        keeb = self._core.keeb
        ok, now = keeb.read_text_conversion(True)
        if not ok:
            return WAITING_S
        self._told = True
        if now["request"] in (T.ASK_SPACE, T.ASK_PICK):
            self._answer(now)
            self._typed_at = self._clock()
            return 0.0
        if not now["text"]:
            self._list = None
            return TYPING_S if self._clock() - self._typed_at < _TYPING_FOR_S else WAITING_S
        self._typed_at = self._clock()
        current = self._list
        if current is None or (current.serial, current.text) != (now["serial"], now["text"]):
            current = self._list = _List(now["serial"], now["text"],
                                         self._engine.candidates(now["text"], self._picks.for_reading))
        if now["request"] not in (T.ASK_PAGE_NEXT, T.ASK_PAGE_PREV):
            self._page_id = None
        elif now["id"] != self._page_id:
            self._page_id = now["id"]        # the request stays until the list is sent
            step = 1 if now["request"] == T.ASK_PAGE_NEXT else -1
            current.page = (current.page + step) % max(current.pages, 1)
            current.sent = None      # also for one page: the list is the answer
        if cancel is not None and cancel.is_set():
            return TYPING_S
        return 0.0 if self._show(current, now["intl"]) == _MORE else TYPING_S

    def _answer(self, now):
        keeb, used, text = self._core.keeb, 0, ""
        if now["request"] == T.ASK_SPACE:
            found = self._engine.candidates(now["text"], self._picks.for_reading)
            if found:
                used, text = found[0]
        else:
            serial, listed, keys = self._shown or (None, "", [])
            if serial == now["shown"] and now["arg"] < len(keys):
                used, text = keys[now["arg"]]
                if now["text"][:used] != listed[:used]:
                    used, text = 0, ""
        ok, msg = keeb.answer_conversion(now["id"], used, text)
        if not ok:
            self._core.log.debug("Kanji: %s", msg)
        elif text and now["request"] == T.ASK_PICK:
            self._picks.add(now["text"][:used], text)

    def _show(self, current, intl) -> int:
        """Send what is missing, a few reports at a time: _DONE, _MORE or _FAILED."""
        cache = self._cache()
        if cache is None:
            return _DONE
        texts = [text for _used, text in current.keys()]
        rows = {size: [("kanji", size, shown(t, size)) for t in texts] for size in (SMALL, LARGE)}
        needed = [*rows[SMALL], *rows[LARGE]]
        missing = [k for k in dict.fromkeys(needed) if self._slot(cache, k) is None]
        done = self._upload(cache, missing, needed)
        slots = {size: [self._slot(cache, k) for k in rows[size]] for size in rows}
        # The small ones together, then the large ones together, or as they come while the
        # user looks at them.
        if done == _DONE or intl or (current.sent is None and None not in slots[SMALL]):
            wanted = (current.page, slots[SMALL], slots[LARGE])
            if wanted != current.sent:
                ok, _msg = self._core.keeb.show_candidates(
                    current.serial, current.page, current.pages, slots[SMALL], slots[LARGE])
                if ok:
                    current.sent = wanted
                    self._shown = (current.serial, current.text, current.keys())
        return done

    def _slot(self, cache, key):
        """The pool slot with this picture, or None. An app's image can have taken it."""
        slot = self._there.get(key)
        if slot is None:
            return None
        if cache.holds(key) != slot:
            del self._there[key]
            return None
        self._there.move_to_end(key)
        return slot

    def _take_slot(self, cache, key, needed, waiting):
        """A pool slot for a new picture: a free one, or the one of the picture that was not
        used for the longest time. `waiting`: pictures in the report that is not sent yet."""
        cache.forget(key)            # an upload that did not finish
        slot = cache.allocate_aside(key) if len(self._there) + waiting < MAX_PICTURES else None
        while slot is None:
            old = next((k for k in self._there if k not in needed), None)
            if old is None:
                return None
            before = self._there.pop(old)
            slot = cache.rename_aside(old, key) if cache.holds(old) == before else None
        return slot

    def _upload(self, cache, missing, needed) -> int:
        """_DONE: all pictures are there, or the pool has no room for the rest."""
        report, ends, size, sent = [], [], 0, 0

        def flush():
            nonlocal report, ends, size, sent
            ok, msg = self._core.keeb.send_conversion_pictures(report)
            sent += 1
            for key, slot in ends:
                if ok:
                    self._there[key] = slot
            if not ok:
                self._core.log.debug("Kanji: %s", msg)
            report, ends, size = [], [], 0
            return ok

        for key in missing:
            if sent >= _REPORTS_PER_READ:
                break
            strips = self._pictures.strips(key[2], key[1])
            slot = self._take_slot(cache, key, needed, len(ends))
            if slot is None:
                return _DONE if not report or flush() else _FAILED
            cache.mark_written(slot)
            for i, strip in enumerate(strips):
                length = STRIP_HDR + len(strip[4])
                if size + length > STRIP_HDR + MAX_PAYLOAD and not flush():
                    return _FAILED
                report.append((slot, i == 0, *strip))
                size += length
            ends.append((key, slot))
        else:
            return _DONE if not report or flush() else _FAILED
        return _MORE if not report or flush() else _FAILED
