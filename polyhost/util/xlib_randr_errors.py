"""Repair python-xlib's RandR error handling, which can freeze the app.

python-xlib 0.33 has two bugs in `Xlib/ext/randr.py`, and together they turn an
ordinary X error into a hang:

1. **The RandR errors are registered at the wrong codes.** `init()` calls
   `extension_add_error(BadRRMode, BadRRModeError)` with the raw codes 0, 1
   and 2 instead of `info.first_error + 0..2`. Codes 1 and 2 are the core
   errors `BadRequest` and `BadValue`, so on a RandR 1.5 server (the only
   version that registers them) every core `BadValue` is parsed as
   `BadRRModeError` and every `BadRequest` as `BadRRCrtcError`.
2. **The three RandR errors are plain `Exception`s**
   (`class BadRRModeError(Exception): pass`), not `Xlib.error.XError`, so they
   do not parse the error packet. `parse_error_response` then reads
   `e.sequence_number` and raises `AttributeError` in the middle of
   `send_and_recv`, which clears its "a thread is receiving" flag
   (`recv_active`) only at its end, with no `finally`. The flag stays set,
   and every later request on that X connection loops in
   `ReplyRequest.reply()` without ever reading the socket.

Seen 2026-12-17 on an XFCE forwarder (v1.30.3, NoMachine, X11): one
`'BadRRModeError' object has no attribute 'sequence_number'` warning, then not
one more line for 16 hours. py-spy put the Qt main thread in
`ReplyRequest.reply()` under `pwc.getActiveWindow()`, spinning, so the tray
menu opened (the panel draws it) and no click did anything. Reproduced under
Xvfb with a core `BadValue` (a window of width 0).

`install()` fixes both: the three classes become `XError` subclasses, and the
RandR `init()` is wrapped so that, after it ran, codes 1 and 2 map to the core
classes again and the RandR errors sit at `first_error + 0..2`.

⚠️ **It must run before pywinctl is imported.** `ewmhlib` opens its X
connection at import time, and `Xlib.display.Display()` runs the RandR
`init()` as it opens. So every `import pywinctl` in this package follows an
`install()` call (pinned by `tests/util/xlib_randr_errors_test.py`), and
`install()` also repairs the connections `ewmhlib` already opened, in case
some other import reached pywinctl first.

Never raises, and does nothing where python-xlib is not installed (Windows,
macOS). Safe to call any number of times.
"""

from __future__ import annotations

import sys

#: (raw code python-xlib registers, class name), in RandR's error order.
RANDR_ERRORS = ((0, "BadRROutputError"), (1, "BadRRCrtcError"),
                (2, "BadRRModeError"))
RANDR_ERROR_NAMES = tuple(name for _, name in RANDR_ERRORS)

#: Failures `install()` has seen, so a repeated call does not repeat them.
_WARNED: set = set()
#: Failures not yet written to a log: (text, exception).
_PENDING: list = []
#: Every class that was ever registered for a RandR error: python-xlib's
#: plain ones and ours. Used to recognise wrong entries in a connection.
_RANDR_CLASSES: set = set()


def _as_xerror(randr, error):
    """Replace the module's plain RandR error classes with XError subclasses."""
    for name in RANDR_ERROR_NAMES:
        old = getattr(randr, name, None)
        if old is None:
            continue
        _RANDR_CLASSES.add(old)
        if issubclass(old, error.XError):
            continue
        new = type(name, (error.XError,), {
            "__module__": randr.__name__,
            "__doc__": "RandR error as an XError (polyhost.util.xlib_randr_errors)."})
        setattr(randr, name, new)
        _RANDR_CLASSES.add(new)


def _fix_table(table, first_error, randr, error):
    """Core classes back at codes 1 and 2; RandR errors at their real codes.

    Returns how many entries it changed.
    """
    changed = 0
    for raw, name in RANDR_ERRORS:
        cls = getattr(randr, name, None)
        if cls is None:
            continue
        if table.get(raw) in _RANDR_CLASSES:
            core = error.xerror_class.get(raw)
            if core is None:
                del table[raw]
            else:
                table[raw] = core
            changed += 1
        if first_error and table.get(first_error + raw) is not cls:
            table[first_error + raw] = cls
            changed += 1
    return changed


def _wrap_init(randr, error):
    """Run python-xlib's RandR `init()`, then correct what it registered."""
    original = randr.init
    if getattr(original, "_polyhost_fixed", False):
        return

    def init(disp, info):
        original(disp, info)
        table = getattr(getattr(disp, "display", None), "error_classes", None)
        if isinstance(table, dict):
            _fix_table(table, getattr(info, "first_error", 0), randr, error)

    init._polyhost_fixed = True
    randr.init = init


def _open_displays():
    """The X connections `ewmhlib` already opened, if it was imported."""
    module = sys.modules.get("ewmhlib._ewmhlib")
    if module is None:
        return []
    found = []
    default = getattr(module, "defaultDisplay", None)
    if default is not None:
        found.append(default)
    try:
        found.extend(d for d in module.getDisplays() if d is not default)
    except Exception:
        # An ewmhlib without getDisplays(): the default connection is the
        # one pywinctl uses, and it is already in the list.
        pass
    return found


def _repair_display(display, randr, error) -> int:
    """Correct one connection that was opened before `install()`."""
    table = getattr(getattr(display, "display", None), "error_classes", None)
    if not isinstance(table, dict):
        return 0
    if not any(table.get(raw) in _RANDR_CLASSES for raw, _ in RANDR_ERRORS):
        return 0
    # ⚠️ Core codes first, BEFORE the round trip below: `query_extension()`
    # waits for a reply and parses any error already queued on this
    # connection. A queued core BadValue would hit the broken class and
    # freeze the connection this function exists to repair (CodeRabbit on
    # #1192).
    changed = _fix_table(table, 0, randr, error)
    first_error = 0
    try:
        info = display.query_extension("RANDR")
        first_error = getattr(info, "first_error", 0) if info else 0
    except Exception:
        # Without the base the core codes are still given back; the RandR
        # errors then parse as plain XErrors, which is harmless.
        first_error = 0
    return changed + _fix_table(table, first_error, randr, error)


def install() -> int:
    """Patch python-xlib; return how many entries of open connections it fixed."""
    try:
        from Xlib import error
        from Xlib.ext import randr
    except Exception:
        return 0
    try:
        # Both steps are idempotent: `_as_xerror` skips a class that is
        # already an XError, and `_wrap_init` does not wrap twice.
        _as_xerror(randr, error)
        _wrap_init(randr, error)
        return sum(_repair_display(d, randr, error) for d in _open_displays())
    except Exception as exc:
        # Failing here must not stop the app from starting. Without the
        # patch the app behaves as it did before this module existed, so
        # say so once: a later freeze must be traceable to this line.
        key = f"{type(exc).__name__}: {exc}"
        if key not in _WARNED:
            _WARNED.add(key)
            _PENDING.append((key, exc))
            import logging
            if logging.getLogger("PolyHost").hasHandlers():
                report_failures()
        return 0


def report_failures(log=None) -> None:
    """Log the failures `install()` kept because no log handler existed yet.

    ⚠️ The forwarder imports pywinctl, and so calls `install()`, at module
    import, before `PolyForwarder.__init__` attaches `forwarder_log.txt`. A
    warning logged then reaches stderr only (CodeRabbit on #1192). The
    forwarder calls this once its handlers are in place. Never raises.
    """
    import logging
    log = log or logging.getLogger("PolyHost")
    while _PENDING:
        key, exc = _PENDING.pop(0)
        try:
            log.warning("python-xlib RandR error fix not applied (%s); an X "
                        "error can still freeze the window tracking", key,
                        exc_info=(type(exc), exc, exc.__traceback__))
        except Exception:
            # Logging must not become the thing that fails here.
            pass
