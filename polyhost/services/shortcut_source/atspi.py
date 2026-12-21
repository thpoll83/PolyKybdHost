"""AT-SPI2 discovery — the Linux backend.

Extracted from `tools/shortcut_probe.py` (see `model.py` for why).

⚠️ MEASURED CEILING (Ubuntu 24.04, GTK 4.14): only CLASSIC-MENUBAR apps.
Hamburger-popover apps expose no accelerator (gedit's Ctrl+S is absent) and
GTK 4.14 answers "<VoidSymbol>" for every keybinding, so
`services/shortcut_overlays.py` must handle drawing nothing.

⚠️ GTK 4.18 fixed the GTK4 half (commit b2a01696): `GetKeyBinding` returns
'mnemonic;;shortcut', popover items included. 4.18-4.20 send '<Control>s',
4.22 the ARIA 'Control+S' (`parse_accel` accepts both). A shortcut without a
menu item (bare GtkShortcutController) is still not exposed. Not yet measured
on a live GTK >= 4.18 desktop.

⚠️ QT sends a FOURTH shape, 'Ctrl+N', with the mnemonic in the same field
when there is no shortcut (`_pick_qt_binding`). A Qt app joins the bus ONLY
while accessibility is enabled, which Plasma leaves off.
"""

from __future__ import annotations

import re

from polyhost.services.shortcut_source.model import (
    Shortcut, parse_accel, pick_binding)


def _import_gi():
    """PyGObject, reaching into the distro's packages when this venv hides them.

    ⚠️ **PyGObject cannot be installed into the standard venv**: it is a distro
    package (`python3-gi` in `/usr/lib/python3/dist-packages`), and pip builds it
    against headers managed machines lack. A venv without
    `--system-site-packages` silently lost the shortcut feature.

    ⚠️ **Guarded on the ABI TAG**: `_gi` is compiled per Python minor version,
    and a mismatched one fails with a misleading circular-import error. The
    directory is added only when it has a `_gi` for exactly this interpreter
    (venv made from the system python3).

    The path is on `sys.path` only for this import, so the venv's own packages
    are never shadowed.
    """
    try:
        import gi
        return gi
    except ImportError as exc:
        first = exc
    extra = _system_site_dir()
    if extra is None:
        raise first
    import sys
    sys.path.append(extra)
    try:
        import gi
        return gi
    finally:
        try:
            sys.path.remove(extra)
        except ValueError:
            pass


_BUS_OK = None


def _bus_ok(Atspi) -> bool:
    """Did `Atspi.init()` succeed? Asked ONCE per process, and cached.

    ⚠️ **`Atspi.init()` is not idempotent as a probe**: it returns 2 when the bus
    is unreachable, then 1 ("already initialised") on a second call, and the
    next `get_desktop()` aborts the process.
    """
    global _BUS_OK
    if _BUS_OK is None:
        _BUS_OK = Atspi.init() < 2
    return _BUS_OK


def _system_site_dir():
    """The distro package dir whose compiled `gi` matches THIS interpreter, or None."""
    import glob
    import os
    import sysconfig
    suffix = sysconfig.get_config_var("EXT_SUFFIX") or ""
    if not suffix:
        return None
    for root in ("/usr/lib/python3/dist-packages",
                 "/usr/lib64/python3/site-packages"):
        if os.path.exists(os.path.join(root, "gi", "_gi" + suffix)):
            return root
    return None


def _atspi():
    gi = _import_gi()
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    return Atspi


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def walk(node, atspi, budget: list[int], depth: int = 0, path: tuple[str, ...] = ()):
    """Yield (accessible, role_name, path) over the subtree, bounded by `budget`.

    The budget is a shared mutable counter rather than a depth limit: an app's
    accessible tree can be tens of thousands of nodes and every child access is a
    D-Bus round trip, so the cost has to be capped globally, not per branch.
    """
    if budget[0] <= 0 or depth > 24:
        return
    budget[0] -= 1
    role = _safe(node.get_role_name, "") or ""
    name = _safe(node.get_name, "") or ""
    yield node, role, path
    count = _safe(node.get_child_count, 0) or 0
    here = path + (name or f"<{role}>",)
    for i in range(count):
        child = _safe(lambda i=i: node.get_child_at_index(i))
        if child is None:
            continue
        yield from walk(child, atspi, budget, depth + 1, here)


def shortcuts_for(app, atspi, budget: list[int]) -> list[Shortcut]:
    found: list[Shortcut] = []
    seen: set[tuple[int, str]] = set()
    for node, role, path in walk(app, atspi, budget):
        action = _safe(node.get_action_iface)
        if action is None:
            continue
        n = _safe(action.get_n_actions, 0) or 0
        for i in range(n):
            raw = _safe(lambda i=i: action.get_key_binding(i), "") or ""
            label = (_safe(node.get_name, "") or "").strip()
            parent_role = ""
            if raw and ";" not in raw and "<" not in raw:
                # Qt's one-string form: the mnemonic rule needs to know
                # whether this item sits directly on the menu bar. One extra
                # D-Bus call, paid only on that form.
                parent = _safe(node.get_parent)
                parent_role = (_safe(parent.get_role_name, "") or "") if parent else ""
            accel_text, kind = pick_binding(raw, role, label, parent_role)
            if not accel_text:
                continue
            accel = parse_accel(accel_text)
            if accel is None:
                continue
            key = (accel.mods, accel.keysym)
            if key in seen:
                continue
            seen.add(key)
            found.append(Shortcut(
                label=label, role=role, accel=accel.pretty(), mods=accel.mods,
                keysym=accel.keysym, hid=accel.hid, displayable=accel.displayable,
                kind=kind, path=list(path), raw=raw,
            ))
    return found


def list_apps(atspi) -> list[tuple[int, str]]:
    desktop = atspi.get_desktop(0)
    out = []
    for i in range(desktop.get_child_count()):
        child = _safe(lambda i=i: desktop.get_child_at_index(i))
        if child is None:
            continue
        out.append((i, _safe(child.get_name, "") or "<unnamed>"))
    return out


DEFAULT_NODE_BUDGET = 4000

A11Y_BUS = "org.a11y.Bus"
A11Y_PATH = "/org/a11y/bus"
A11Y_STATUS = "org.a11y.Status"

_A11Y_ASKED = False


def accessibility_setting_enabled() -> bool:
    """`shortcut_enable_accessibility`, default on; True if settings are unreadable."""
    try:
        from polyhost.settings import read_setting
        return bool(read_setting("shortcut_enable_accessibility", True))
    except Exception:
        return True


def ensure_accessibility_enabled(get_flag, set_flag) -> str:
    """Switch the session's accessibility flag on if it is off. ONCE per process.

    ⚠️ **A Qt app joins the AT-SPI bus only while `org.a11y.Status.IsEnabled` is
    true**, and Plasma leaves it false: Kate drew no shortcut icons and no ESC
    mark. GTK registers regardless. `ScreenReaderEnabled` stays
    untouched, so no screen reader starts.

    Lasts until logout; not reset on exit, as other clients may rely on it.

    `get_flag()` / `set_flag(bool)` are the D-Bus calls, injected for tests.
    Returns what happened, for the log. Never raises.
    """
    global _A11Y_ASKED
    if _A11Y_ASKED:
        return "already asked"
    _A11Y_ASKED = True
    try:
        if get_flag():
            return "already on"
        set_flag(True)
        return "turned on"
    except Exception as exc:
        return "failed: %s: %s" % (type(exc).__name__, exc)


def _a11y_bus_calls():
    """(get_flag, set_flag) over the session bus, via Gio."""
    gi = _import_gi()
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def get_flag() -> bool:
        reply = bus.call_sync(
            A11Y_BUS, A11Y_PATH, "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", (A11Y_STATUS, "IsEnabled")),
            GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 2000, None)
        return bool(reply.unpack()[0])

    def set_flag(value: bool) -> None:
        bus.call_sync(
            A11Y_BUS, A11Y_PATH, "org.freedesktop.DBus.Properties", "Set",
            GLib.Variant("(ssv)", (A11Y_STATUS, "IsEnabled",
                                   GLib.Variant("b", value))),
            None, Gio.DBusCallFlags.NONE, 2000, None)

    return get_flag, set_flag


def ensure_accessibility_once() -> None:
    global _A11Y_ASKED
    if _A11Y_ASKED or not accessibility_setting_enabled():
        return
    import logging
    log = logging.getLogger("PolyHost")
    try:
        get_flag, set_flag = _a11y_bus_calls()
    except Exception as exc:
        _A11Y_ASKED = True
        log.debug("Accessibility flag: no session bus (%s)", exc)
        return
    outcome = ensure_accessibility_enabled(get_flag, set_flag)
    if outcome == "turned on":
        log.info("Turned on the session's accessibility flag (org.a11y.Status."
                 "IsEnabled) so Qt/KDE apps expose their shortcuts. An app "
                 "started before this may need a restart. Opt out with the "
                 "'shortcut_enable_accessibility' setting.")
    else:
        log.debug("Accessibility flag: %s", outcome)


def available() -> bool:
    """Is the accessibility bridge reachable at all?

    A plain import check: `Atspi` imports fine without a session bus and only
    fails when asked for the desktop, so the desktop is what is asked for.
    """
    return unavailable_reason() is None


def unavailable_reason() -> str | None:
    """WHY the bridge is unusable, or None when it works.

    ⚠️ Three causes with different fixes: this interpreter cannot see the system
    PyGObject (venv without `--system-site-packages`; fix the interpreter or
    `pyvenv.cfg`), the distro package is missing, or the bus service is not
    running. A single "no backend" sentence sent users to reinstall a package
    they had. No subprocess, no extra bus call.
    """
    try:
        _import_gi()
    except ImportError:
        return _no_pygobject_reason()
    try:
        # Through `_atspi()` rather than repeating its three lines here: the two
        # must agree about what "usable" means, and a second copy of the import
        # is a second thing to keep in step.
        Atspi = _atspi()
    except Exception as exc:
        return ("the Atspi typelib is missing (install gir1.2-atspi-2.0): %s"
                % exc)
    # ⚠️ **`Atspi.get_desktop()` does not RAISE when the bus is down: it
    # `g_error()`s and aborts (SIGTRAP, exit 133)** (`dbind-ERROR **: AT-SPI:
    # Couldn't connect to accessibility bus`), which would kill the
    # app. `Atspi.init()` RETURNS 0 ok, 1 already initialised, 2 error: check it
    # first.
    # ⚠️ Reachable only since `_import_gi`'s venv rescue.
    if not _bus_ok(Atspi):
        return "the accessibility bus is not running (org.a11y.Bus)"
    try:
        Atspi.get_desktop(0).get_child_count()
    except Exception as exc:
        return "the accessibility bus is not answering: %s" % exc
    return None


def host_side_reason() -> str | None:
    """`unavailable_reason()` without touching the accessibility bus.

    The host asks this one; the harvest runs in the helper process
    (`shortcut_source._out_of_process`). Checks PyGObject and the Atspi typelib
    without `Atspi.init()`; a down bus is reported by the helper, which runs
    `unavailable_reason()` before each read.
    """
    try:
        _import_gi()
    except ImportError:
        return _no_pygobject_reason()
    try:
        _atspi()
    except Exception as exc:
        return ("the Atspi typelib is missing (install gir1.2-atspi-2.0): %s"
                % exc)
    return None


def _no_pygobject_reason() -> str:
    """`gi` is not importable AND `_import_gi`'s rescue could not fix it.

    So PyGObject is either missing, or built for another Python minor version
    (which `include-system-site-packages` would not fix).
    """
    import glob
    import sys
    import sysconfig
    # ⚠️ "not installed" is the wrong word whenever the distro package is on
    # disk for a DIFFERENT interpreter, which is the whole point of this
    # function -- saying it would reproduce the misleading message one level
    # down. So look before saying it.
    found = (glob.glob("/usr/lib/python3*/dist-packages/gi/_gi.*.so")
             + glob.glob("/usr/lib64/python3*/site-packages/gi/_gi.*.so"))
    if not found:
        return "PyGObject is not installed (install python3-gi)"
    theirs = re.search(r"cpython-(\d+)", found[0])
    ours = sysconfig.get_config_var("EXT_SUFFIX") or ""
    mine = re.search(r"cpython-(\d+)", ours)
    versions = ""
    if theirs and mine:
        versions = " (it is built for %s, this is %s)" % (
            _dotted(theirs.group(1)), _dotted(mine.group(1)))
    if sys.prefix != sys.base_prefix:
        return ("this virtualenv is a different Python version than the system "
                "PyGObject%s -- recreate it with the system python3" % versions)
    return ("PyGObject is installed for a different Python than %s%s -- run the "
            "interpreter it was built for" % (sys.executable, versions))


def _dotted(tag: str) -> str:
    """`312` -> `3.12`, so the message names a version a human recognises."""
    return "%s.%s" % (tag[0], tag[1:]) if len(tag) > 1 else tag

def shortcuts_for_app(name: str, budget: int = DEFAULT_NODE_BUDGET,
                      reason: dict | None = None,
                      pid: int | None = None) -> list[Shortcut]:
    """Every shortcut the named application exposes, or [] for anything at all.

    Matched on a substring of the desktop child's name (like the probe's
    `--app`): the accessible name ("gedit") and the WM class
    ("org.gnome.gedit") agree only loosely.

    ⚠️ Returns [] on ANY failure. Runs in the harvest helper process
    (`shortcut_source.worker`), so a native libatspi fault ends the helper, not
    the host.

    `reason["elements"]` gets the node count for the log. `pid` is unused (one
    signature for all backends).
    """
    if not name:
        return []
    needle = name.lower()
    ensure_accessibility_once()
    counter = [budget]
    if reason is not None:
        reason["elements"] = 0
    try:
        atspi = _atspi()
        desktop = atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            child = _safe(lambda i=i: desktop.get_child_at_index(i))
            if child is None:
                continue
            child_name = (_safe(child.get_name, "") or "").lower()
            if not child_name or needle not in child_name and child_name not in needle:
                continue
            try:
                return shortcuts_for(child, atspi, counter)
            finally:
                if reason is not None:
                    # Nodes walked, for the helper's log line.
                    reason["elements"] = budget - counter[0]
    except Exception:
        return []
    return []
