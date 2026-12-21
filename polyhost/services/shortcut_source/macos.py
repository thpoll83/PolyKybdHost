"""Accessibility-API discovery — the macOS backend.

⚠️ **UNMEASURED ON REAL HARDWARE.** The pure half (`parse_mac_accel` and its
tables) is selftested offline; the AX calls have not run against a live app.

Every Mac app has a real menu bar whose key equivalents AX exposes as a
STRUCTURED binding (character + modifier mask).

✅ **No new dependency.** `PyWinCtl` requires `pyobjc >=8.1 ; sys_platform ==
"darwin"` (checked via `importlib.metadata.requires("PyWinCtl")`), so a
failing `_api()` means a BROKEN install; the permission is the failure to
expect.

What decides whether it works:

- ⚠️ **TCC.** Until the *host process* has Accessibility permission (System
  Settings → Privacy & Security → Accessibility), every read returns
  `kAXErrorAPIDisabled` and the tree looks empty; `unavailable_reason()`
  names it.
- ⚠️ **The permission belongs to the BINARY**: `python -m polyhost` from a
  terminal needs it for the terminal or the interpreter; a packaged `.app`
  needs its own grant.
- ⚠️ **Menu population may be LAZY**: AppKit builds the tree up front, but an
  Electron or Java app may fill a submenu only when shown. Unverified.

⚠️ NOTHING HERE RAISES (like the other backends): failures cost an empty list.

⚠️ **That makes SIX ways of answering []**, needing different responses, so
`shortcuts_for_app` reports which in a `reason` out-parameter. Without it
four macOS apps logged "the app exposes no accelerators" while Chrome
harvested 65 in the same session.
"""

from __future__ import annotations

from polyhost.services.shortcut_source.model import Shortcut, parse_mac_accel

# A menu tree is deeper but far narrower than an AT-SPI or UIA subtree, so the
# budget is a guard against a pathological app rather than a routine ceiling --
# a large native app's whole menu bar is a few hundred items.
DEFAULT_NODE_BUDGET = 3000

# AX attribute names. Spelled out rather than imported so that a typo fails a
# unit test here instead of quietly reading nothing on a Mac.
AX_MENU_BAR = "AXMenuBar"
AX_CHILDREN = "AXChildren"
AX_TITLE = "AXTitle"
AX_ROLE = "AXRole"
AX_CMD_CHAR = "AXMenuItemCmdChar"
AX_CMD_VIRTUAL_KEY = "AXMenuItemCmdVirtualKey"
AX_CMD_MODIFIERS = "AXMenuItemCmdModifiers"
AX_CMD_GLYPH = "AXMenuItemCmdGlyph"

AX_ERROR_SUCCESS = 0
AX_ERROR_API_DISABLED = -25211

_TRUST_CACHE: bool | None = None


def _api():
    """The pyobjc symbols this backend needs, imported late.

    This module is reachable on every OS, and pyobjc is heavy.
    """
    from ApplicationServices import (  # noqa: F401  (re-exported below)
        AXIsProcessTrusted, AXUIElementCopyAttributeValue,
        AXUIElementCreateApplication)
    from AppKit import NSWorkspace
    return (AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
            AXIsProcessTrusted, NSWorkspace)


def _attr(copy_attr, element, name, default=None):
    """One AX attribute, or `default`.

    ⚠️ pyobjc returns `(error, value)` instead of raising, and an unsupported
    attribute is NORMAL (an item without a key equivalent has no
    `AXMenuItemCmdChar`), so errors are not logged.
    """
    try:
        err, value = copy_attr(element, name, None)
    except Exception:
        return default
    if err != AX_ERROR_SUCCESS or value is None:
        return default
    return value


def _trusted() -> bool:
    """Has this process been granted Accessibility permission?

    Cached per process: macOS kills a process whose grant is revoked.

    ⚠️ `AXIsProcessTrusted()`, NOT the `WithOptions` form that can raise the
    system prompt: the prompt is shown once per subject ever, and a background
    thread must not spend it on a user who never asked.
    """
    global _TRUST_CACHE
    if _TRUST_CACHE is None:
        try:
            _, _, is_trusted, _ = _api()
            _TRUST_CACHE = bool(is_trusted())
        except Exception:
            _TRUST_CACHE = False
    return _TRUST_CACHE


def available() -> bool:
    return unavailable_reason() is None


def unavailable_reason() -> str | None:
    """WHY the AX API is unusable here, or None when it works.

    Two causes with different fixes: missing pyobjc (pip install) and a missing
    TCC grant (System Settings, then restart this app).

    ⚠️ **Expect the permission**: pyobjc ships with PyWinCtl here, so a missing
    one means a broken install, and the sentence names the packages.
    """
    try:
        _api()
    except Exception as exc:
        return ("pyobjc is not installed (pip install pyobjc-framework-Cocoa "
                "pyobjc-framework-ApplicationServices): %s" % exc)
    if not _trusted():
        return ("this process has no Accessibility permission — grant it in "
                "System Settings > Privacy & Security > Accessibility and "
                "restart PolyKybdHost (the grant is per BINARY, so a terminal "
                "and a packaged app are separate entries)")
    return None


def _frontmost_pid(workspace) -> int | None:
    app = workspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    return int(app.processIdentifier())


def _frontmost_name(workspace) -> str:
    """The frontmost application's localized name, or "" when unreadable.

    ⚠️ **STALE ON A WORKER THREAD; do not use it to pick the app to harvest.**
    It returned the same app for every harvest, so only one app could produce
    shortcuts. Probably because
    `frontmostApplication` is updated on the main thread's run loop
    (unverified).

    Use `_running_name` (per pid) instead; this is kept for the probe, which
    runs on the main thread without a pid.
    """
    try:
        app = workspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return ""
        return str(app.localizedName() or "")
    except Exception:
        return ""


def _running_name(pid: int) -> str:
    """The localized name of the process `pid`, or "" when unreadable.

    A direct per-process lookup, so no notification can be missed. See
    `_frontmost_name`.
    """
    try:
        from AppKit import NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        if app is None:
            return ""
        return str(app.localizedName() or "")
    except Exception:
        return ""


def names_agree(requested: str, frontmost: str) -> bool:
    """Is `frontmost` plausibly the app the caller asked about?

    ⚠️ **FAILS OPEN**: the window handler's and AppKit's names can differ for the
    same app ("Code" vs "Visual Studio Code"), and a strict check would refuse
    correct harvests. A substring match either way is enough; unreadable or
    empty is accepted. It catches a switch from Mail to Xcode while the harvest
    was queued (Greptile, #248).
    """
    a = (requested or "").strip().lower()
    b = (frontmost or "").strip().lower()
    if not a or not b:
        return True
    return a in b or b in a


def _menu_shortcuts(copy_attr, menu, path, found, seen, budget):
    """Walk one AXMenu, depth first, appending every real key equivalent."""
    for item in _attr(copy_attr, menu, AX_CHILDREN, []) or []:
        if budget[0] <= 0:
            return
        budget[0] -= 1
        title = str(_attr(copy_attr, item, AX_TITLE, "") or "").strip()
        char = _attr(copy_attr, item, AX_CMD_CHAR, "")
        vkey = _attr(copy_attr, item, AX_CMD_VIRTUAL_KEY)
        mods = _attr(copy_attr, item, AX_CMD_MODIFIERS)
        accel = parse_mac_accel(str(char or ""),
                                None if vkey is None else int(vkey),
                                None if mods is None else int(mods),
                                _attr(copy_attr, item, AX_CMD_GLYPH))
        # ⚠️ `is_window_manager_chord` is NOT used: its set is Windows' (Alt+Space,
        # Alt+F4), and ⌥Space is a legitimate macOS app chord. macOS system chords are
        # in the Apple menu, which `shortcuts_for_app` skips; ⌘Tab and ⌘Space are in no
        # menu.
        if accel is not None and title:
            key = (accel.mods, accel.keysym.lower())
            if key not in seen:
                seen.add(key)
                found.append(Shortcut(
                    label=title, role="menu item", accel=accel.pretty(),
                    mods=accel.mods, keysym=accel.keysym, hid=accel.hid,
                    displayable=accel.displayable, kind="accelerator",
                    path=list(path), raw=str(char or "")))
        for submenu in _attr(copy_attr, item, AX_CHILDREN, []) or []:
            _menu_shortcuts(copy_attr, submenu, path + [title],
                            found, seen, budget)


def shortcuts_for_app(name: str = "",
                      budget: int = DEFAULT_NODE_BUDGET,
                      reason: dict | None = None,
                      pid: int | None = None) -> list[Shortcut]:
    """Every key equivalent an application's menu bar exposes.

    ⚠️ **PASS `pid` WHENEVER THE CALLER HAS ONE.** Without it this reads
    whatever `NSWorkspace` calls frontmost, which is STALE on this worker thread
    (see `_frontmost_name`). `PolyCore` always supplies it; only the probe does
    not.

    ⚠️ `name` VERIFIES, it does not select: with a pid it names the process,
    without one it is checked against the frontmost app (`names_agree`).

    ⚠️ **The Apple menu is skipped**: its items are the system's (Sleep, Log Out,
    Force Quit), like `WINDOW_MANAGER_CHORDS` on Windows.

    Returns [] on any failure.

    ⚠️ **`reason` tells the SIX ways of returning [] apart** (grant a permission,
    nothing to do, ask again soon); see the module docstring. An out-parameter
    because callers code against the empty list; `_say(app, reason["why"])`
    consumes it. `reason["retry"]` true means this harvest did not look, so the
    answer must not be cached.
    """
    def why(text, retry=False):
        if reason is not None:
            reason["why"] = text
            reason["retry"] = retry
        return []

    try:
        create_app, copy_attr, _is_trusted, workspace = _api()
        if not _trusted():
            # Normally unreachable (the fetcher checks `unavailable_reason()` first);
            # reachable if the grant is revoked mid-session. Same sentence as that function.
            return why(unavailable_reason() or "this process has no "
                       "Accessibility permission")
        # ⚠️ With a pid: verify THAT PROCESS is still the app meant (live lookup).
        # Without: compare with the frontmost app, whose name is frozen here.
        if pid is None:
            pid = _frontmost_pid(workspace)
            if pid is None:
                return why("macOS reports no frontmost application -- the "
                           "harvest landed between two apps", retry=True)
            observed = _frontmost_name(workspace)
        else:
            observed = _running_name(pid)
            if not observed:
                return why("the process this app was running as (pid %d) is "
                           "gone" % pid, retry=True)
        # ⚠️ The harvest runs on a WORKER THREAD, so focus can move, and the fetcher
        # caches under the name it ASKED about: without this check app B's shortcuts
        # are filed under app A (Greptile, #248). The UIA backend has the same race;
        # closing it there costs another cross-process call.
        if not names_agree(name, observed):
            return why("the app at that pid is now '%s', not '%s' -- focus "
                       "moved before the harvest ran, so this never looked"
                       % (observed or "?", name), retry=True)
        app = create_app(pid)
        menu_bar = _attr(copy_attr, app, AX_MENU_BAR)
        if menu_bar is None:
            return why("it exposes no AXMenuBar at all -- a non-AppKit app, or "
                       "one whose menu bar is not readable by this process")
        found: list[Shortcut] = []
        seen: set[tuple[int, str]] = set()
        remaining = [int(budget)]
        bar_items = _attr(copy_attr, menu_bar, AX_CHILDREN, []) or []
        for bar_item in list(bar_items)[1:]:        # [1:] drops the Apple menu
            title = str(_attr(copy_attr, bar_item, AX_TITLE, "") or "").strip()
            for menu in _attr(copy_attr, bar_item, AX_CHILDREN, []) or []:
                _menu_shortcuts(copy_attr, menu, [title], found, seen, remaining)
        if not found:
            # ⚠️ The one CORRECT empty answer; the counts separate a bar the walk never
            # entered (0 menus past the Apple menu, e.g. lazy population) from a full bar
            # with no key equivalents.
            return why("its menu bar has %d menu(s) past the Apple menu and "
                       "not one key equivalent in them (%d node(s) walked)"
                       % (len(list(bar_items)[1:]),
                          int(budget) - max(remaining[0], 0)))
        return found
    except Exception as exc:
        return why("the Accessibility API failed: %s: %s"
                   % (type(exc).__name__, exc), retry=True)
