"""gui/app_events.py: one Python event filter on the application."""
import gc
import os
import sys
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QEvent, QObject
    from PyQt5.QtWidgets import QApplication, QWidget
except ImportError as e:  # pragma: no cover - PyQt5 not installed
    raise unittest.SkipTest(f"needs PyQt5: {e}")

from polyhost.gui import app_events, dialog_util, theme

_APP = QApplication.instance() or QApplication([])


class AppEventsTest(unittest.TestCase):
    def _install(self, handler, kinds):
        app_events.install(_APP, handler, kinds)
        self.addCleanup(app_events.remove, _APP, handler)

    def test_a_handler_gets_its_event_types_only(self):
        seen = []
        self._install(lambda obj, event: seen.append(event.type()), (QEvent.Show,))
        w = QWidget()
        self.addCleanup(w.deleteLater)
        w.show()
        _APP.processEvents()
        w.hide()
        self.assertEqual(set(seen), {QEvent.Show})

    def test_the_last_handler_runs_first_and_none_stops_the_event(self):
        order = []
        self._install(lambda *_: order.append("first"), (QEvent.User,))
        self._install(lambda *_: order.append("second") or True, (QEvent.User,))
        target = mock.Mock()

        class Target(QObject):
            def event(self, event):
                target(event.type())
                return True
        obj = Target()
        _APP.sendEvent(obj, QEvent(QEvent.User))
        self.assertEqual(order, ["second", "first"])
        target.assert_called_once_with(QEvent.User)

    def test_a_removed_handler_is_not_called(self):
        handler = mock.Mock()
        app_events.install(_APP, handler, (QEvent.User,))
        app_events.remove(_APP, handler)
        _APP.sendEvent(QObject(), QEvent(QEvent.User))
        handler.assert_not_called()

    def test_the_macos_front_handler_and_the_button_widths_share_one_filter(self):
        class App:
            """Counts the filters put on the application."""
            def __init__(self):
                self.filters = []

            def installEventFilter(self, flt):
                self.filters.append(flt)
        app = App()
        from polyhost.gui.ui_kit import install_button_width_matching
        with mock.patch.object(dialog_util.sys, "platform", "darwin"), \
                mock.patch.object(dialog_util, "_FrontOnShow") as front, \
                mock.patch.object(app_events, "_AppEvents",
                                  side_effect=lambda: mock.Mock(by_kind={})):
            front.KINDS = (QEvent.Show,)
            dialog_util.install_front_on_show(app)
            install_button_width_matching(app)
        self.assertEqual(len(app.filters), 1)
        self.assertEqual(len(app._poly_app_events.by_kind[QEvent.Show]), 2)

    def test_the_theme_registers_the_button_widths(self):
        theme.apply_theme(_APP, theme.THEME_LIGHT)
        self.assertIn(_APP._polyhost_button_widths.eventFilter,
                      _APP._poly_app_events.by_kind[QEvent.LayoutRequest])

    def test_no_window_is_freed_while_qt_restyles_the_widgets(self):
        # Qt walks its list of widgets and crashes when a receiver of the event makes the
        # collector free the window of the current one.
        on = []
        self._install(lambda obj, event: on.append(gc.isenabled()), (QEvent.StyleChange,))
        w = QWidget()
        self.addCleanup(w.deleteLater)
        w.show()
        self.addCleanup(theme.apply_theme, _APP, theme.THEME_LIGHT)
        for change in (lambda: theme.apply_theme(_APP, theme.THEME_LIGHT),
                       lambda: theme.apply_theme(_APP, theme.THEME_DARK),
                       lambda: theme.apply_dark_palette(_APP)):
            on.clear()
            change()
            self.assertTrue(on)
            self.assertNotIn(True, on)
            self.assertTrue(gc.isenabled())

    def test_the_gui_thread_waits_less_for_the_lock(self):
        self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
        app_events.favour_gui_thread()
        self.assertAlmostEqual(sys.getswitchinterval(), app_events.GUI_SWITCH_INTERVAL_S)


if __name__ == "__main__":
    unittest.main()
