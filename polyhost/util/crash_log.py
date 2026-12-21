"""Crash capture for the failure modes that otherwise leave NO trace.

Under ``pythonw.exe`` (autostart, see ``services/add_to_startup.py``)
``sys.stderr`` goes nowhere, so both ways to die leave nothing on disk:

* **an unhandled Python exception in a Qt slot**: PyQt5 calls
  ``sys.excepthook`` then ``qFatal()``, which aborts;
* **a hard fault** (SIGSEGV/SIGABRT): no Python code runs again.

:func:`install`: ``faulthandler`` writes native tracebacks into
``crash_log.txt`` (all threads except on Windows; see
:func:`dump_all_threads`), and the ``excepthook``s route Python tracebacks to
the caller's logger *and* the file. Best effort: never blocks startup.

Session markers: ``install`` appends ``session start`` and
:func:`note_clean_exit` (via ``atexit``) ``clean exit``. A start without an
exit means the interpreter never unwound: crash, ``abort()`` or kill.

Qt-free; the Qt companion (``qInstallMessageHandler``) is
:mod:`polyhost.gui.qt_crash`.

⚠️ The GUI and the co-located daemon share one ``crash_log.txt``, so every
line carries the pid. Keep it.
"""
import atexit
import logging
import os
import re
import sys
import threading
import time

CRASH_LOG = "crash_log.txt"

# ⚠️ The ONE log source the bundle carries WHOLE (``sliced=False`` in
# services/log_bundle.LOG_SOURCES: faulthandler dumps have no timestamps), and
# bundles go to public issues. A crash LOOP appends ~6 KB per iteration, so
# install() caps the file.
MAX_BYTES = 1024 * 1024
KEEP_BYTES = 256 * 1024

# The marker format is defined HERE and readers import it
# (services/log_bundle.crash_summary): a second copy would silently count zero
# markers and report "0 session(s)".
_MARKER_TIME = "%Y-%m-%d %H:%M:%S"
MARKER_RE = re.compile(
    r"^=== (?P<what>.+?) \| pid (?P<pid>\d+) \| "
    r"(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ===$")


def format_marker(what, pid, when=None):
    """One marker line, without its trailing newline.

    ``what`` is folded onto one line: exception messages can contain newlines,
    and the anchored MARKER_RE would then miss the marker and undercount.
    """
    what = " ".join(str(what).splitlines()) or "<empty>"
    return "=== %s | pid %d | %s ===" % (
        what, pid, time.strftime(_MARKER_TIME, when or time.localtime()))


# The first line of a faulthandler dump: "Fatal Python error" (POSIX signal),
# "Windows fatal exception" (SEH; may lack a "Current thread" line), or
# "Current thread" (bare dump). Readers import this.
DUMP_START_PREFIXES = ("Fatal Python error", "Windows fatal exception",
                       "Current thread 0x")

# What the dump watch stamps after a dump it found. ⚠️ Must NOT contain the
# word "exception": services/log_bundle.crash_summary counts every marker
# containing it as an unhandled Python exception.
DUMP_DATED = "fault dump(s) above were written before this time"

# How often the watch looks. A dump is dated to within this many seconds.
DUMP_WATCH_SECONDS = 60.0


def parse_marker(line):
    """``(what, pid, timestamp_text)`` for a marker line, else None."""
    m = MARKER_RE.match(line)
    if not m:
        return None
    return m.group("what"), int(m.group("pid")), m.group("ts")

def trim_if_oversized(filename=CRASH_LOG, max_bytes=MAX_BYTES,
                      keep_bytes=KEEP_BYTES):
    """Bound the crash log, keeping the NEWEST whole records. Best effort.

    ⚠️ **Not** a RotatingFileHandler:

    * ``faulthandler`` keeps the file DESCRIPTOR; after a rename it dumps into
      ``crash_log.txt.1`` and later into a deleted inode.
    * ``faulthandler`` bypasses ``logging``, so a handler never sees the dumps.
    * The GUI and the daemon each hold an append fd; rotating would orphan the
      other's.

    Called from :func:`install` **before** the file is opened, when no fd
    exists and no dump can be in flight.

    ⚠️ Rewritten IN PLACE, not temp file + ``os.replace``, which would swap the
    inode under the other process's fd. Safe because all writers append
    (O_APPEND).

    Returns True if the file was trimmed.
    """
    try:
        size = os.path.getsize(filename)
    except OSError:
        return False  # no file yet, or unreadable — nothing to bound
    if size <= max_bytes:
        return False
    try:
        with open(filename, "rb") as fh:
            fh.seek(size - keep_bytes)
            tail = fh.read()
        # Resume at a record boundary (every record starts with a marker line) so
        # half a traceback is never kept; cutting after a newline also keeps valid
        # UTF-8.
        cut = tail.find(b"\n=== ")
        if cut >= 0:
            tail = tail[cut + 1:]
        else:
            nl = tail.find(b"\n")
            tail = tail[nl + 1:] if nl >= 0 else b""
        note = format_marker("crash log trimmed (was %d bytes)" % size,
                             os.getpid()) + "\n"
        with open(filename, "wb") as fh:
            fh.write(note.encode("utf-8"))
            fh.write(tail)
        return True
    except Exception:  # noqa: BLE001 — reporting must never raise
        return False


# Must stay referenced for the life of the process: faulthandler keeps only
# the fd, and garbage collection would close it.
_crash_file = None
_installed = False
_clean_exit_noted = False


_crash_path = None


class _DumpWatchState:
    """The dump watch's mutable state, held on one object.

    Attributes, not module globals: CodeQL's per-function
    py/unused-global-variable check reports those as dead stores.
    """

    def __init__(self):
        self.offset = 0          # bytes of the file already examined
        self.pending = None      # file size when an undated dump was seen
        self.stop = None         # threading.Event that ends the loop
        self.thread = None


_watch = _DumpWatchState()


def _stamp(what, lead=""):
    """Append one pid-stamped marker line to the crash file (best effort).

    Returns True if the line was written. ``lead`` goes in front of it, for a
    marker that must start on a fresh line after an unterminated one.
    """
    if _crash_file is None:
        return False
    try:
        _crash_file.write(lead + format_marker(what, os.getpid()) + "\n")
        _crash_file.flush()
        return True
    except Exception:  # noqa: BLE001 — reporting must never raise
        return False


def _file_size():
    try:
        return os.path.getsize(_crash_path)
    except (OSError, TypeError):
        return None


def check_for_undated_dump():
    """Stamp a timed marker after any faulthandler dump that has none. Best effort.

    Dumps carry no timestamp, and a non-fatal one (a handled Windows SEH
    exception like RPC_E_DISCONNECTED) can repeat for hours. If a dump starts
    after the newest marker, append one ``DUMP_DATED`` marker.

    ⚠️ No ping-pong between GUI and daemon (both run this): a marker is never a
    dump start, so the first process stamps and the second sees the stamp. The
    survivor also dates a FATAL dump of the other process.

    ⚠️ Stamped only once the file has not grown for one watch interval:
    faulthandler writes in many small writes, and a marker mid-dump would split
    it (``pending`` records the size first). The data need not end in a newline
    (a fatal dump can stop mid-line); the marker then starts with its own
    newline.

    Returns True if a marker was written.
    """
    if _crash_file is None:
        return False
    try:
        size = _file_size()
        if size is None:
            return False
        if size < _watch.offset:
            # Truncated (trim_if_oversized or "clear logs"): rescan from the top, or a dump
            # written after the cut is skipped. Dated dumps keep their markers.
            _watch.offset = 0
            _watch.pending = None
        if size == _watch.offset:
            return False
        with open(_crash_path, "rb") as fh:
            fh.seek(_watch.offset)
            new = fh.read(size - _watch.offset)
        undated = False
        for line in new.decode("utf-8", "replace").splitlines():
            if line.startswith(DUMP_START_PREFIXES):
                undated = True
            elif MARKER_RE.match(line):
                undated = False
        if not undated:
            _watch.offset = size
            _watch.pending = None
            return False
        if _watch.pending != size:
            # Found, or still growing: wait one interval for it to settle.
            # The offset stays put, so the next look reads the whole dump.
            _watch.pending = size
            return False
        lead = "" if new.endswith(b"\n") else "\n"
        if not _stamp(DUMP_DATED, lead):
            return False      # keep offset and pending: retry next time
        _watch.offset = _file_size() or size
        _watch.pending = None
        return True
    except Exception:  # noqa: BLE001 — reporting must never raise
        return False


def _watch_loop(stop, interval):
    while not stop.wait(interval):
        check_for_undated_dump()


def _start_dump_watch(interval=DUMP_WATCH_SECONDS):
    _watch.offset = _file_size() or 0
    _watch.pending = None
    _watch.stop = threading.Event()
    _watch.thread = threading.Thread(
        target=_watch_loop, args=(_watch.stop, interval),
        name="poly-crash-watch", daemon=True)
    _watch.thread.start()


def stop_dump_watch():
    """Stop the dump watch. Safe to call when it never started."""
    if _watch.stop is not None:
        _watch.stop.set()
    if _watch.thread is not None:
        _watch.thread.join(timeout=2)
    _watch.stop = None
    _watch.thread = None


def _flush_logging():
    """Force every log handler out to disk.

    ``sys.excepthook`` runs just before PyQt5's ``qFatal()`` abort, so buffered
    records would be lost.
    """
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:  # noqa: BLE001
            pass


def dump_all_threads(platform=None):
    """Whether faulthandler should walk EVERY thread's stack in a dump.

    ⚠️ **Not on Windows: there the walk killed the daemon.** Windows
    faulthandler also dumps FIRST-CHANCE exceptions a DLL then handles (COM
    ``0x80010108`` RPC_E_DISCONNECTED on a native thread), and ``all_threads``
    reads other threads' frames while they run, which CPython documents as
    unsafe: a handled COM error led to an access violation inside the dump
    itself.

    With ``all_threads=False`` only the faulting thread is dumped (no
    cross-thread read); its full stack is still recorded.
    """
    if platform is None:
        platform = sys.platform
    return platform != "win32"


def install(log=None, filename=CRASH_LOG):
    """Install faulthandler + the exception hooks. Idempotent.

    Returns True if this call installed them, False if already in place or on
    failure. ``log`` receives tracebacks (the startup logger, so construction
    crashes are captured).
    """
    global _crash_file, _crash_path, _installed
    if _installed:
        return False
    log = log or logging.getLogger("PolyHost")

    # Before the open, never after: from here on the fd is faulthandler's and
    # must not be disturbed. See trim_if_oversized's note.
    trim_if_oversized(filename)

    try:
        # line buffering: a dump must reach disk before the process dies.
        _crash_file = open(filename, "a", buffering=1, encoding="utf-8")
        _crash_path = os.path.abspath(filename)
    except OSError as e:
        # A read-only cwd shouldn't stop the app from launching (same stance as
        # the startup log). Carry on with the hooks; they still reach the logger.
        log.warning("Crash log unavailable (%s: %s); hooks still installed.",
                    type(e).__name__, e)
        _crash_file = None

    if _crash_file is not None:
        try:
            import faulthandler
            # `file=` is REQUIRED here, not a nicety: the default is sys.stderr,
            # which is None under pythonw, and faulthandler.enable() then raises.
            faulthandler.enable(file=_crash_file,
                                all_threads=dump_all_threads())
        except Exception as e:  # noqa: BLE001
            log.warning("faulthandler not enabled (%s: %s).", type(e).__name__, e)

    _install_excepthooks(log)
    # Mark every graceful exit via atexit, not at each `sys.exit` site (main_app
    # has many, some routine). atexit runs on any interpreter shutdown including
    # sys.exit, and NOT on abort(), SIGSEGV, a kill or os.execv, which must stay
    # unmarked.
    atexit.register(_atexit_marker)
    _stamp("session start")
    if _crash_file is not None:
        # After the session marker, so everything already in the file counts
        # as seen: a dump left by a previous run is dated by that marker.
        try:
            _start_dump_watch()
        except Exception as e:  # noqa: BLE001
            log.warning("Crash dump watch not started (%s: %s).",
                        type(e).__name__, e)
    _installed = True
    return True


def _atexit_marker():
    """Stamp a clean exit unless one was already recorded explicitly."""
    if not _clean_exit_noted:
        _stamp("clean exit (interpreter shutdown)")


def _install_excepthooks(log):
    previous = sys.excepthook

    def _hook(exc_type, exc, tb):
        try:
            log.critical("UNHANDLED EXCEPTION — the process is about to die "
                         "(PyQt aborts after this hook returns)",
                         exc_info=(exc_type, exc, tb))
            _flush_logging()
            _stamp("unhandled exception: %s: %s" % (exc_type.__name__, exc))
            if _crash_file is not None:
                import traceback
                traceback.print_exception(exc_type, exc, tb, file=_crash_file)
                _crash_file.flush()
        except Exception:  # noqa: BLE001 — never raise from the last-resort hook
            pass
        try:
            previous(exc_type, exc, tb)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = _hook

    # A thread that dies takes its work with it silently — the worker, the event
    # pump and the updater threads all matter enough to hear about.
    previous_thread_hook = threading.excepthook

    def _thread_hook(args):
        # SystemExit is how a thread asks to stop; the stdlib default ignores it
        # silently, so reporting it would invent noise the app never had.
        if args.exc_type is not SystemExit:
            try:
                log.critical("UNHANDLED EXCEPTION in thread %r",
                             getattr(args.thread, "name", "?"),
                             exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
                _flush_logging()
                _stamp("thread exception (%s): %s"
                       % (getattr(args.thread, "name", "?"), args.exc_value))
            except Exception:  # noqa: BLE001 — never raise from the last-resort hook
                pass
        # Chain, for the same reason sys.excepthook does: we are a reporter, not
        # a replacement, and whatever was installed before (the stdlib default, a
        # test harness, a debugger) keeps its behaviour.
        try:
            previous_thread_hook(args)
        except Exception:  # noqa: BLE001
            pass

    threading.excepthook = _thread_hook


def note_cleared(filename=CRASH_LOG):
    """Record that the crash log was deliberately emptied.

    Otherwise an emptied file looks like a machine that never crashed and
    :func:`crash_summary` reports "0 session(s)".

    Plain append, so it works without :func:`install` (``polyctl``). If this
    process HAS installed, a fresh session marker follows, so its eventual
    ``clean exit`` has a start to pair with.
    """
    try:
        with open(filename, "a", buffering=1, encoding="utf-8") as fh:
            fh.write(format_marker("crash log cleared", os.getpid()) + "\n")
    except OSError:
        return False
    # ⚠️ Only when the cleared file IS the one this process writes: _stamp() writes
    # to _crash_file, not `filename`, and would plant a false session record in
    # another directory's log.
    if _crash_file is not None:
        try:
            same_file = os.path.samefile(_crash_file.name, filename)
        except OSError:
            same_file = False
        if same_file:
            # A failed stamp leaves the live session unpaired, so report it.
            return _stamp("session start (after clear)")
    return True


def note_clean_exit(log=None, what="process", rc=None):
    """Record that this process is exiting on purpose.

    A ``session start`` without a matching ``clean exit`` means the process was
    killed or crashed.
    """
    global _clean_exit_noted
    log = log or logging.getLogger("PolyHost")
    if _clean_exit_noted:
        return
    _clean_exit_noted = True
    if rc is None:
        log.info("%s exited cleanly.", what)
        _stamp("clean exit (%s)" % what)
    else:
        log.info("%s exited cleanly (rc=%s).", what, rc)
        _stamp("clean exit (%s, rc=%s)" % (what, rc))
    _flush_logging()
