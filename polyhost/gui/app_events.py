"""One application-wide event filter for the whole GUI, and the thread switch
interval that keeps the GUI responsive.

⚠️ Do not call ``app.installEventFilter()`` with a Python filter anywhere else.
Qt passes EVERY event of EVERY widget to such a filter, and each call waits for
Python's lock (the GIL). While another thread runs Python code, one wait takes up
to ``sys.getswitchinterval()``, 5 ms by default. One scroll step of the Settings
dialog has about 25 events, so with the two filters macOS had and one busy thread
a step took about 300 ms. ``install()`` puts all handlers behind one filter, and
``favour_gui_thread()`` makes the wait shorter.
"""
import sys

from PyQt5.QtCore import QObject

# How long a thread running Python code keeps the lock while the GUI thread waits.
# Three threads that all compute get about 13 % less done than with 5 ms.
GUI_SWITCH_INTERVAL_S = 0.0005


class _AppEvents(QObject):
    """Passes an event to the handlers that asked for its type."""

    def __init__(self):
        super().__init__()
        self.by_kind = {}

    def eventFilter(self, obj, event):  # noqa: N802 - Qt name
        for handler in self.by_kind.get(event.type(), ()):
            handler(obj, event)
        return False


def install(app, handler, kinds):
    """Call ``handler(obj, event)`` for every event of ``app`` whose type is in
    ``kinds``. The handler cannot stop the event. The last one added runs first,
    as with Qt's own filters."""
    events = getattr(app, "_poly_app_events", None)
    if events is None:
        events = _AppEvents()
        app._poly_app_events = events      # Qt alone does not keep it alive
        app.installEventFilter(events)
    for kind in kinds:
        events.by_kind[kind] = (handler, *events.by_kind.get(kind, ()))


def remove(app, handler):
    """Undo :func:`install` for ``handler``."""
    events = getattr(app, "_poly_app_events", None)
    if events is not None:
        events.by_kind = {kind: tuple(h for h in handlers if h != handler)
                          for kind, handlers in events.by_kind.items()}


def favour_gui_thread():
    """Shorten the wait of the GUI thread for a thread that runs Python code.
    For the GUI processes only: the headless daemon has no window to draw."""
    sys.setswitchinterval(GUI_SWITCH_INTERVAL_S)
