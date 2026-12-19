"""Developer > Keycap tuner dialog: which buttons are enabled, and what it saves.

The build itself is not run here (it needs a qmk_firmware checkout); the command
it starts is pinned in tests/services/keycap_tuner_test.py.
"""
import os
import tempfile
import time
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Only a missing PyQt5 skips. An error in the module under test must fail.
try:
    from PyQt5.QtWidgets import QApplication
    _IMPORT_ERR = None
except ImportError as e:  # pragma: no cover - PyQt5 not installed
    _IMPORT_ERR = e

if _IMPORT_ERR is None:
    from polyhost.gui import keycap_tuner_dialog as ktd


class _Settings(dict):
    def get_all(self):
        return dict(self)

    def set_all(self, values, source=None):
        self.update(values)
        return True


@unittest.skipIf(_IMPORT_ERR is not None, f"PyQt5 unavailable: {_IMPORT_ERR}")
class KeycapTunerDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "cache", "keycap_tuner.html")
        self.qmk = os.path.join(self.tmp.name, "qmk")
        os.makedirs(os.path.join(self.qmk, "keyboards", "polykybd", "lang"))
        for target, value in (("cache_path", lambda: self.cache),
                              ("guess_qmk_checkout", lambda: None)):
            patcher = mock.patch.object(ktd.keycap_tuner, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _dialog(self, **settings):
        dlg = ktd.KeycapTunerDialog(_Settings(settings))
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_no_local_copy_yet(self):
        dlg = self._dialog(dev_tuner_qmk_path=self.qmk)
        self.assertFalse(dlg.open_local_btn.isEnabled())
        self.assertTrue(dlg.rebuild_btn.isEnabled())
        self.assertEqual(dlg.qmk_edit.text(), self.qmk)

    def test_built_copy_can_be_opened(self):
        os.makedirs(os.path.dirname(self.cache))
        with open(self.cache, "w", encoding="utf-8") as f:
            f.write("<html></html>")
        dlg = self._dialog()
        self.assertTrue(dlg.open_local_btn.isEnabled())
        self.assertIn(self.cache, dlg.local_status.toolTip())

    def test_rebuild_needs_a_qmk_checkout(self):
        dlg = self._dialog()
        self.assertFalse(dlg.rebuild_btn.isEnabled())
        dlg.qmk_edit.setText(self.tmp.name)  # no keyboards/polykybd/lang
        self.assertFalse(dlg.rebuild_btn.isEnabled())
        self.assertTrue(dlg.build_status.text())
        dlg.qmk_edit.setText(self.qmk)
        self.assertTrue(dlg.rebuild_btn.isEnabled())
        self.assertEqual(dlg.build_status.text(), "")

    def test_remote_open_follows_the_address(self):
        dlg = self._dialog()
        for text, ok in (("", False), ("http://example.org", False),
                         ("https://[", False), ("https://example.org/t", True)):
            dlg.url_edit.setText(text)
            self.assertEqual(dlg.open_remote_btn.isEnabled(), ok, text)

    def test_remote_link_is_saved_when_opened(self):
        dlg = self._dialog(dev_tuner_remote_url="")
        dlg.url_edit.setText("  https://example.org/t ")
        with mock.patch.object(ktd.QDesktopServices, "openUrl", return_value=True) as open_url:
            dlg.open_remote()
        self.assertEqual(open_url.call_args[0][0].toString(), "https://example.org/t")
        self.assertEqual(dlg._settings["dev_tuner_remote_url"], "https://example.org/t")

    def test_a_generator_that_does_not_start_frees_rebuild(self):
        dlg = self._dialog(dev_tuner_qmk_path=self.qmk)
        missing = os.path.join(self.tmp.name, "no-such-python")
        with mock.patch.object(ktd.keycap_tuner, "generate_command",
                               lambda qmk, out: [missing, "x"]):
            dlg.rebuild()
            deadline = time.monotonic() + 10
            while dlg._proc is not None and time.monotonic() < deadline:
                self.app.processEvents()
        self.assertIsNone(dlg._proc)
        self.assertTrue(dlg.rebuild_btn.isEnabled())
        self.assertTrue(dlg.build_status.text())


if __name__ == "__main__":
    unittest.main()
