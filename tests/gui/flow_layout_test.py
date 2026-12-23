"""Rows of widgets that go to a second line (gui/flow_layout.py)."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Only a missing PyQt5 skips: a broken module must fail the run.
try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - no PyQt5
    _IMPORT_ERR = e
if _IMPORT_ERR is None:
    from polyhost.gui.flow_layout import FlowLayout
    from polyhost.gui.user_lang_key_card import KindButtons


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class FlowLayoutTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def places(self, direction):
        parent = QWidget()
        parent.setLayoutDirection(direction)
        flow = FlowLayout(parent, spacing=0)
        for _ in range(3):
            w = QWidget()
            w.setMinimumSize(40, 20)
            flow.addWidget(w)
        parent.resize(100, 60)
        flow.setGeometry(parent.rect())
        return [(item.geometry().x(), item.geometry().y()) for item in flow.itemList]

    def test_the_first_one_is_where_reading_starts(self):
        self.assertEqual(self.places(Qt.LeftToRight), [(0, 0), (40, 0), (0, 20)])
        self.assertEqual(self.places(Qt.RightToLeft), [(60, 0), (20, 0), (60, 20)])

    def test_the_choices_of_a_key_wrap_and_stay_whole(self):
        window = QWidget()
        kinds = KindButtons()
        layout = QVBoxLayout(window)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(kinds)
        layout.addStretch(1)
        self.addCleanup(window.deleteLater)
        window.show()
        one = sum(b.sizeHint().width() for b in kinds.button.values())
        height = kinds.button[""].sizeHint().height()
        for width, lines in ((one + 10, 1), (one - 10, 2), (one + 10, 1)):
            window.resize(width, 200)
            for _ in range(3):
                self.app.processEvents()
            self.assertEqual(kinds.height(), lines * height, width)
            self.assertEqual(len({b.y() for b in kinds.button.values()}), lines)


if __name__ == "__main__":
    unittest.main()
