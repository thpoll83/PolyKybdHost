"""Discover the keyboard shortcuts the focused application exposes.

One model, three platforms, three backends:

    Linux    AT-SPI2 over D-Bus, `org.a11y.atspi.Action.GetKeyBinding`
    Windows  UI Automation, AcceleratorKey (30006) / AccessKey (30007)
    macOS    Accessibility API, AXMenuItemCmdChar & friends

⚠️ **Only Linux has been measured** on real apps (mousepad 26/26, gedit 0,
gnome-text-editor 0: the classic-menubar ceiling). Windows and macOS have
selftested parsers and unexecuted platform calls.

macOS needs a hand-granted permission, and a denied grant looks like an app
with no shortcuts unless named (`macos.unavailable_reason()`).

⚠️ NOTHING HERE RAISES: failures cost an empty list.
"""

from __future__ import annotations

import sys

from polyhost.services.shortcut_source.model import (  # noqa: F401  (re-export)
    Accel, MOD_ALT, MOD_CTRL, MOD_GUI, MOD_SHIFT, Shortcut,
    WINDOW_MANAGER_CHORDS, displayable_hid, is_window_manager_chord,
    parse_accel, parse_win_accel, pick_binding, pick_win_binding)

__all__ = ["Accel", "MOD_ALT", "MOD_CTRL", "MOD_GUI", "MOD_SHIFT", "Shortcut",
           "WINDOW_MANAGER_CHORDS", "displayable_hid", "is_window_manager_chord",
           "parse_accel", "parse_win_accel", "pick_binding", "pick_win_binding",
           "backend_name", "pick", "harvest", "release_thread",
           "unavailable_reason"]


def backend_name() -> str:
    """Which backend THIS PLATFORM would use, whether or not it is usable."""
    if sys.platform.startswith("win"):
        return "uia"
    if sys.platform.startswith("darwin"):
        return "macos"
    return "atspi"


def _backend_module(name: str):
    """Import the named backend.

    ⚠️ One import site for `pick()` and `unavailable_reason()`, so the reason
    always describes the backend actually in use.
    """
    if name == "uia":
        from polyhost.services.shortcut_source import uia as backend
    elif name == "macos":
        from polyhost.services.shortcut_source import macos as backend
    else:
        from polyhost.services.shortcut_source import atspi as backend
    return backend


def pick():
    """The backend module, or None when this platform has none that works.

    The availability probe is deliberately part of the pick: on Linux the import
    succeeds on a machine with no accessibility bus at all, and an unusable
    backend that answers [] is indistinguishable from an app with no shortcuts --
    which is exactly the distinction the caller's log line needs to draw.
    """
    name = backend_name()
    if not name:
        return None
    try:
        backend = _backend_module(name)
    except Exception:
        return None
    return backend if backend.available() else None


def release_thread() -> None:
    """Let the backend free what THIS thread holds, before the thread exits.

    Only the Windows backend has anything to free (its COM apartment and the
    IUIAutomation object built in it -- see `uia.release_thread`). A backend
    that was never imported is not imported here: nothing on this thread can
    be holding its objects. Never raises.
    """
    module = sys.modules.get(f"{__name__}.{backend_name()}")
    release = getattr(module, "release_thread", None)
    if release is None:
        return
    try:
        release()
    except Exception:
        # The module docstring's rule: nothing here raises. This runs in the
        # harvest thread's `finally`, where an escape would reach
        # threading.excepthook and read as a crash.
        pass


def _out_of_process(name: str) -> bool:
    """Does this backend's harvest run in the helper process?

    UIA and AT-SPI. For UIA, `harvest()` and `unavailable_reason()` never import
    the in-process `uia` module, so `release_thread()` frees nothing in the host
    (see `shortcut_source.out_of_process`).

    ⚠️ AT-SPI moved there after a forwarder segfaulted in
    `Atspi.Accessible.get_name()` on the harvest thread.
    libatspi is not thread-safe, and its D-Bus connection is on the default GLib
    context that Qt runs on the main thread. The host still imports `atspi` for
    `host_side_reason()` and the accessibility flag, which do not call libatspi.
    """
    return name in ("uia", "atspi")


def unavailable_reason() -> str | None:
    """WHY no backend is usable here, or None when one is.

    ⚠️ The causes need different fixes (the commonest: an interpreter that cannot
    see the system PyGObject), so they are not flattened into "no backend".
    """
    name = backend_name()
    if not name:
        # Unreachable on the three platforms this app supports; kept because
        # `backend_name()` answers for whatever `sys.platform` says, and a new
        # platform must degrade to a sentence rather than an AttributeError.
        return "this platform has no accessibility backend"
    if name == "atspi":
        # ⚠️ Not `atspi.unavailable_reason()`: that calls `Atspi.init()` and
        # reads the desktop, which connects libatspi in THIS process -- the
        # thing the helper exists to keep out. The helper checks the bus
        # before each read and names a missing bus in its answer.
        try:
            backend = _backend_module(name)
        except Exception as exc:
            return "the %s backend could not be imported: %s" % (name, exc)
        return backend.host_side_reason()
    if _out_of_process(name):
        # ⚠️ Not `uia.available()`: that builds an IUIAutomation object, and
        # with it a COM apartment, in THIS process -- the thing the helper
        # exists to keep out. The helper names any later failure itself.
        import importlib.util
        if importlib.util.find_spec("comtypes") is None:
            return "the uia backend needs comtypes, which is not installed"
        return None
    try:
        backend = _backend_module(name)
    except Exception as exc:
        return "the %s backend could not be imported: %s" % (name, exc)
    reason = getattr(backend, "unavailable_reason", None)
    if reason is None:
        # A backend that predates the reason API: fall back to the yes/no it
        # does have, rather than reporting it as working.
        return None if backend.available() else "the %s backend is unusable" % name
    return reason()


def harvest(app: str, reason: dict | None = None,
            pid: int | None = None, cancel=None, hwnd: int | None = None) -> list:
    """Shortcuts for the focused app, or [] — the one call the core makes.

    ⚠️ **An empty list has several meanings.** Pass a dict as `reason`: the
    backend sets `reason["why"]` (a sentence) and `reason["retry"]` (this harvest
    did not look; never cache it). `macos` and `uia` fill it; `uia` also reports
    `elements`, `root_pid` and `root_class`.

    ⚠️ `pid` is the process the caller means: on macOS without it the harvest
    reads a frozen "frontmost" value; on Windows `uia` refuses windows of other
    processes. Pass it whenever known.

    `cancel` (callable) abandons an unwanted harvest; only the out-of-process UIA
    harvest honours it (kills the helper) and answers [] with `reason["retry"]`.

    `hwnd` (Windows): the UIA harvest reads that window, not whatever has focus
    when it runs. Ignored elsewhere.
    """
    name = backend_name()
    if name == "atspi":
        _ensure_accessibility_flag()
    if _out_of_process(name):
        from polyhost.services.shortcut_source import out_of_process
        return out_of_process.harvest(app, reason=reason, pid=pid, cancel=cancel,
                                      hwnd=hwnd)
    backend = pick()
    if backend is None:
        return []
    try:
        return backend.shortcuts_for_app(app, reason=reason, pid=pid)
    except Exception as exc:
        if reason is not None:
            # The backend's own guard should have caught this, so reaching here
            # is itself the finding -- say so rather than letting it read as
            # "the app has no shortcuts".
            reason["why"] = ("the %s backend raised past its own guard: %s: %s"
                             % (backend_name(), type(exc).__name__, exc))
            reason["retry"] = True
        return []


def _ensure_accessibility_flag() -> None:
    """Turn the session's accessibility flag on from the HOST, before a read.

    The helper would do the same, but it has no log handler, so the INFO line
    that tells the user the flag was turned on would be lost. This is a Gio
    D-Bus call to `org.a11y.Bus`, not a libatspi call, so it is safe on the
    harvest thread. Never raises.
    """
    try:
        from polyhost.services.shortcut_source import atspi
        atspi.ensure_accessibility_once()
    except Exception:
        # The module docstring's rule: nothing here raises. A failure here
        # costs Qt apps their shortcuts, as before; the read still runs.
        pass
