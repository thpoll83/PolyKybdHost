"""gui/os_layout_offer.py: when it asks, and what each button does."""
import os
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

from polyhost.gui import os_layout_offer  # noqa: E402
from polyhost.input.os_layouts import LayoutError  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class OfferTest(unittest.TestCase):

    def setUp(self):
        self.helper = mock.Mock(TURN_ON_IN_THREAD=True)
        self.helper.os_layout.side_effect = lambda lang, _country: {"de": "de", "ru": "ru"}.get(lang)
        self.helper.layout_title.side_effect = lambda layout: {"de": "German"}.get(layout, layout)
        self.settings = mock.Mock(collection={os_layout_offer.SETTING: ""})
        self.settings.get.side_effect = lambda key: self.settings.collection[key]
        self.switch = mock.Mock()
        self.offer = os_layout_offer.OsLayoutOffer(self.helper, self.settings, self.switch)
        self.addCleanup(self.offer.close)
        patch = mock.patch.object(os_layout_offer, "_FOCUS_BACK_MS", 0)
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def _wait(condition):
        end = time.time() + 10
        while not condition():
            if time.time() > end:
                raise AssertionError("timeout")
            _APP.processEvents()
            time.sleep(0.005)

    def test_turn_on_then_switch(self):
        self.offer.offer("deDE")
        box = self.offer.box
        self.assertIn("German", box.text.text())
        self.assertIn("German", box.informative.text())
        self.assertTrue(box.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertFalse(box.isModal())
        self.assertGreaterEqual(box.width(), box.button_box.sizeHint().width())
        self.helper.turn_on_layout.assert_not_called()
        box.on.click()
        self._wait(lambda: self.switch.called)
        self.helper.turn_on_layout.assert_called_once_with("de")
        self.switch.assert_called_once_with("deDE")
        self.assertIsNone(self.offer.box)

    def test_not_now_is_for_this_run_and_never_is_kept(self):
        self.offer.offer("deDE")
        self.offer.box.later.click()
        self.offer.offer("deDE")
        self.assertIsNone(self.offer.box)
        self.settings.save.assert_not_called()
        self.offer.offer("ruRU")
        self.offer.box.never.click()
        self.settings.save.assert_called_once()
        self.assertEqual(self.settings.collection[os_layout_offer.SETTING], "ruRU")
        again = os_layout_offer.OsLayoutOffer(self.helper, self.settings, self.switch)
        self.addCleanup(again.close)
        again.offer("ruRU")
        self.assertIsNone(again.box)
        again.offer("deDE")
        self.assertIsNotNone(again.box)
        self.helper.turn_on_layout.assert_not_called()

    def test_another_language_replaces_the_question(self):
        """That is no answer: the first language is asked about again."""
        self.offer.offer("deDE")
        self.offer.offer("ruRU")
        self.assertIn("ru", self.offer.box.informative.text())
        self.offer.offer("deDE")
        self.assertIsNotNone(self.offer.box)
        self.offer.offer("jaJP")         # no layout: an input method
        self.assertIsNone(self.offer.box)

    def test_no_question_on_a_desktop_that_cannot(self):
        self.helper.can_turn_on.return_value = False
        self.offer.offer("deDE")
        self.assertIsNone(self.offer.box)

    def test_a_failure_is_shown_and_nothing_is_selected(self):
        for error, text in ((LayoutError("Access is denied."), "Access is denied."),
                            (RuntimeError("x"), "RuntimeError: x")):
            with self.subTest(text):
                self.offer._not_now.clear()
                self.offer.failure = None
                self.helper.turn_on_layout.side_effect = error
                self.offer.offer("deDE")
                self.offer.box.on.click()
                self._wait(lambda: self.offer.failure)
                self.assertIn(text, self.offer.failure.text.text())
                self.offer.failure.close()
        self.switch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
