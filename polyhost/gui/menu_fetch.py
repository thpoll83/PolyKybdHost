"""Menu state fetched, and menu clicks sent, off the GUI thread.

A tray submenu showing device state asks the core when it opens; in client
mode that is an RPC (RemoteCore waits up to RPC_TIMEOUT_S, 10 s), which would
freeze the tray. :class:`MenuFetcher` runs the call on a background thread and
applies the answer on the GUI thread; until then the menu shows its last state.

Rules for a caller:

* ``fetch`` runs off the GUI thread and only does the core call. ``apply`` gets
  the result (or the exception) on the GUI thread and is the only place that
  touches Qt objects.
* One call per key in flight; reopening the menu starts nothing new.
* Daemon threads, so a hung call does not block exit.

A menu CLICK that changes the keyboard uses ``call(fn, apply)``: clicks run one
at a time, in order, on one background thread. ``apply`` runs on the GUI thread.
"""
import logging
import queue
import threading
import time

from PyQt5.QtCore import QCoreApplication, QObject, pyqtSignal


class MenuFetcher(QObject):
    """Runs ``fn()`` on a background thread, then ``apply(result)`` on the GUI thread."""

    #: Seconds the click thread waits for another click before it ends.
    CALL_IDLE_S = 10.0

    # (key, result or exception, apply). Emitted from the fetch thread; the
    # receiver lives on the GUI thread, so Qt queues the call there.
    _done = pyqtSignal(str, object, object)

    def __init__(self, parent=None, log=None):
        super().__init__(parent)
        self.log = log or logging.getLogger("PolyHost")
        self._busy = set()          # keys with a call in flight; GUI thread only
        self._calls = queue.Queue()  # (fn, apply) of clicks, in click order
        self._calls_pending = 0     # GUI thread only
        self._call_thread = None
        self._call_lock = threading.Lock()   # _call_thread start and end
        self._done.connect(self._deliver)

    def fetch(self, key, fn, apply):
        """Start ``fn`` for ``key`` unless one is already running. Returns
        whether a new call was started."""
        if key in self._busy:
            return False
        self._busy.add(key)

        def run():
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 — handed to apply, never lost
                result = exc
            self._done.emit(key, result, apply)

        threading.Thread(target=run, name=f"menu-fetch-{key}", daemon=True).start()
        return True

    def call(self, fn, apply=None):
        """Queue a click's core call. Calls run one at a time in this order, off
        the GUI thread; ``apply(result)`` then runs on the GUI thread."""
        self._calls_pending += 1
        with self._call_lock:
            self._calls.put((fn, apply))
            if self._call_thread is None:
                self._call_thread = threading.Thread(target=self._run_calls,
                                                     name="menu-call", daemon=True)
                self._call_thread.start()

    def _run_calls(self):
        """Run queued clicks in order; end after CALL_IDLE_S with none queued.

        An idle thread ends so it is not kept for the life of the process. The
        next click starts a new thread."""
        while True:
            try:
                fn, apply = self._calls.get(timeout=self.CALL_IDLE_S)
            except queue.Empty:
                with self._call_lock:
                    if self._calls.empty():   # call() checks under the same lock
                        self._call_thread = None
                        return
                continue
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001 — handed to apply, never lost
                result = exc
            self._done.emit("", result, apply)

    def _deliver(self, key, result, apply):
        if key:
            self._busy.discard(key)
        else:
            self._calls_pending -= 1
            if apply is None:
                if isinstance(result, Exception):
                    self.log.warning("Menu action failed: %s", result)
                return
        if isinstance(result, Exception):
            self.log.debug("Menu state %s unavailable: %s", key, result)
        try:
            apply(result)
        except Exception:  # noqa: BLE001 — one bad menu must not break the tray
            self.log.exception("Applying the %s menu state failed", key)

    def busy(self):
        return bool(self._busy) or self._calls_pending > 0

    def wait_idle(self, timeout=5.0):
        """Process Qt events until no call is in flight (for tests). Returns
        whether it finished within ``timeout`` seconds."""
        end = time.monotonic() + timeout
        while self.busy() and time.monotonic() < end:
            QCoreApplication.processEvents()
            time.sleep(0.005)
        QCoreApplication.processEvents()
        return not self.busy()


def ok_value(result):
    """The ``(ok, value)`` pair of a core call's result: ``(False, message)`` for
    an exception, ``(False, None)`` for anything else that is not a pair."""
    if isinstance(result, (tuple, list)) and len(result) == 2:
        return bool(result[0]), result[1]
    if isinstance(result, Exception):
        return False, str(result)
    return False, None
