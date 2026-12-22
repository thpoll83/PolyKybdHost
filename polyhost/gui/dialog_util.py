"""Shared GUI dialog helpers (Qt)."""

import sys

from PyQt5.QtCore import QEvent, QObject, Qt, QTimer
from PyQt5.QtWidgets import QApplication, QWidget

from polyhost.gui import app_events


def position_near_tray(widget, tray_icon, margin: int = 12):
    """Move ``widget`` to the screen corner nearest the system-tray icon.

    Uses the screen holding the tray icon (else primary); with no tray geometry
    it goes bottom-right. Call after the widget is shown, so its frame size is
    final (``QTimer.singleShot(0, ...)`` if needed).
    """
    tray_geom = tray_icon.geometry() if tray_icon else None

    # Find the screen that contains the tray icon, fall back to primary.
    screen = None
    if tray_geom and not tray_geom.isEmpty():
        screen = QApplication.screenAt(tray_geom.center())
    if screen is None:
        screen = QApplication.primaryScreen()
    if screen is None:
        return

    avail = screen.availableGeometry()
    dw    = widget.frameGeometry().width()
    dh    = widget.frameGeometry().height()

    if tray_geom and not tray_geom.isEmpty():
        # Snap to whichever corner of the available area the tray icon is in.
        right  = tray_geom.center().x() >= avail.center().x()
        bottom = tray_geom.center().y() >= avail.center().y()
        x = avail.right()  - dw - margin if right  else avail.left() + margin
        y = avail.bottom() - dh - margin if bottom else avail.top()  + margin
    else:
        x = avail.right()  - dw - margin
        y = avail.bottom() - dh - margin

    widget.move(x, y)


def wants_front(widget) -> bool:
    """Is this a window the user opened, rather than transient chrome?

    Pure so the rule can be tested without a Mac. Popups, tooltips, splash
    screens and drag shadows all arrive as top-level widgets and must NOT
    promote the application — a tooltip that steals focus is worse than the bug
    being fixed.
    """
    if widget is None or not isinstance(widget, QWidget) or not widget.isWindow():
        return False
    # ⚠️ Compare the MASKED type, not a bit test: the types are overlapping
    # values, not flags (Popup 0x9, Tool 0xb, ToolTip 0xd, SplashScreen 0xf),
    # so `flags & Qt.Popup` is true for a Tool and for a real Dialog alike and
    # would suppress the very windows this exists for.
    kind = widget.windowFlags() & Qt.WindowType_Mask
    return kind not in (Qt.Popup, Qt.ToolTip, Qt.SplashScreen,
                        Qt.SubWindow, Qt.Desktop)


def bring_to_front(widget):
    """Put `widget` in front of whatever the user is looking at.

    ⚠️ **On macOS `raise_()` + `activateWindow()` is NOT enough.** A tray app is
    an ACCESSORY application (`LSUIElement`), and macOS does not activate it
    for opening a window, so the window lands behind the current app.
    `activateIgnoringOtherApps_(True)` promotes the process, and
    runs BEFORE the Qt raise.
    """
    if _no_window_system():
        return
    from polyhost.util.macos_ui import activate_app
    activate_app()                      # no-op off macOS
    widget.raise_()
    widget.activateWindow()


def _no_window_system() -> bool:
    """True on Qt's `offscreen` and `minimal` platforms, which the test suite
    uses: there is no window to bring forward.

    ⚠️ The call segfaults on these platforms (#1201, #1151). Users never run
    them."""
    return QApplication.platformName() in ("offscreen", "minimal")


def any_real_window_visible(widgets) -> bool:
    """Is any of `widgets` a user-facing window that is still on screen?"""
    return any(wants_front(w) and w.isVisible() for w in widgets)


class _FrontOnShow(QObject):
    """Brings the app forward when a real window is shown, and gives it a Dock
    icon for as long as one is open.

    ⚠️ The Dock icon is required: an ACCESSORY app is never the frontmost
    application, so the window tracker saw the app behind our window
    and PolyHost's windows got no ESC mark. See `macos_ui.show_dock_icon`.
    """

    KINDS = (QEvent.Show, QEvent.Hide, QEvent.Close)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._regular = False

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Show and wants_front(obj) \
                and not obj.testAttribute(Qt.WA_ShowWithoutActivating):
            if not self._regular:
                from polyhost.util.macos_ui import show_dock_icon
                self._regular = show_dock_icon()
            bring_to_front(obj)
        elif kind in (QEvent.Hide, QEvent.Close) and self._regular \
                and wants_front(obj):
            # Deferred one tick: during Hide the window still reports itself
            # visible, and a dialog that closes as another opens must not
            # flicker the Dock icon.
            QTimer.singleShot(0, self._drop_dock_icon_if_idle)
        return False

    def _drop_dock_icon_if_idle(self):
        if not self._regular:
            return
        if any_real_window_visible(QApplication.topLevelWidgets()):
            return
        from polyhost.util.macos_ui import hide_dock_icon
        # A refused switch leaves the app regular; the next Hide retries it.
        if hide_dock_icon():
            self._regular = False


def install_front_on_show(app):
    """macOS: make every window the tray opens come to the front.

    ⚠️ **A FILTER, not a call at each `show()`**: it also covers `.exec_()`
    modals and windows added later.

    ⚠️ macOS ONLY: Windows and Linux already raise these windows.

    ⚠️ The filter is kept alive on `app`: a `QObject` only Qt references is
    garbage-collected and silently stops filtering.
    """
    if sys.platform != "darwin" or app is None:
        return None
    existing = getattr(app, "_poly_front_filter", None)
    if existing is not None:
        return existing
    flt = _FrontOnShow(app)
    app_events.install(app, flt.eventFilter, _FrontOnShow.KINDS)
    app._poly_front_filter = flt
    return flt
