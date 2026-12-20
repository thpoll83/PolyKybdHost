"""The .uf2 recovery hand-off from a failed firmware update (gui/split_link_dialog.py)."""
import os
import unittest
import unittest.mock as mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QEvent
    from PyQt5.QtWidgets import QApplication
    from polyhost.device.split_link import split_link_timeout_message
    from polyhost.gui import split_link_dialog
    from polyhost.gui.hid_fw_up_dialog import HidFwUpDialog
    _APP = QApplication.instance() or QApplication([])
    _IMPORT_ERR = None
except Exception as e:  # pragma: no cover - no Qt platform available
    _IMPORT_ERR = e


def setUpModule():
    """Pin the QApplication for the module: `_APP` looks unused but must outlive
    every widget, or the next widget construction segfaults."""
    if _IMPORT_ERR is None:
        assert _APP is not None


@unittest.skipIf(_IMPORT_ERR is not None, f"Qt unavailable: {_IMPORT_ERR}")
class SplitLinkHandOffTest(unittest.TestCase):

    def setUp(self):
        split_link_dialog._instance = None
        # These tests read the dialog's widgets. They put no window on screen:
        # showing the real top-level window crashed the suite in CI with a
        # segmentation fault inside show() (split_link_dialog.show_split_link_help,
        # Linux and macOS runs from 2026-12-18 on), which never happened locally.
        shown = mock.patch.object(split_link_dialog.SplitLinkHelpDialog, "show")
        self.show = shown.start()
        self.addCleanup(shown.stop)
        front = mock.patch.object(split_link_dialog, "bring_to_front")
        self.front = front.start()
        self.addCleanup(front.stop)
        self.addCleanup(self._delete_instance)

    @staticmethod
    def _delete_instance():
        """Delete the dialog now, not when the garbage collector gets to it, so no
        test leaves a half-deleted window for the next one."""
        d, split_link_dialog._instance = split_link_dialog._instance, None
        if d is not None:
            d.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def _dlg(self):
        dlg = HidFwUpDialog(None, "fw.bin", external=True, apply_after=True)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_a_split_link_failure_hands_over_to_the_help(self):
        msg = split_link_timeout_message("FW_UP_BEGIN timed out", "staging area")
        dlg = self._dlg()
        with mock.patch("PyQt5.QtCore.QTimer.singleShot") as later:
            dlg.feed_finished(False, msg)
        self.assertTrue(dlg._done)
        self.assertEqual(dlg.result(), dlg.Rejected)
        # Deferred, not opened inline: this runs from a bridge event.
        (delay, fn), _ = later.call_args
        self.assertEqual(delay, 0)
        help_dlg = fn()
        self.addCleanup(help_dlg.close)
        self.assertIs(help_dlg, split_link_dialog._instance)
        self.assertEqual(help_dlg._body.toolTip(), msg)

    def test_any_other_failure_keeps_the_close_button(self):
        dlg = self._dlg()
        with mock.patch("PyQt5.QtCore.QTimer.singleShot"):
            dlg.feed_finished(False, "FW_UP_BEGIN timed out — keyboard did not finish erasing")
        self.assertEqual(dlg._cancel_btn.text(), "Close")
        self.assertIsNone(split_link_dialog._instance)

    def test_a_second_failure_reuses_the_open_help(self):
        a = split_link_dialog.show_split_link_help("first")
        self.addCleanup(a.close)
        b = split_link_dialog.show_split_link_help("second")
        self.assertIs(a, b)
        self.assertEqual(self.show.call_count, 2)     # shown again, not created again
        self.assertEqual(self.front.call_count, 2)
        self.assertEqual(b._body.toolTip(), "second")

    def test_download_result_lands_in_the_dialog(self):
        d = split_link_dialog.show_split_link_help("x")
        self.addCleanup(d.close)
        d._on_downloaded(True, "", "/tmp/p.uf2", "https://example.com/r")
        self.assertIn("/tmp/p.uf2", d._status.text())
        self.assertFalse(d._reveal_btn.isHidden())
        d._on_downloaded(False, "boom", "", "https://example.com/r")
        self.assertIn("https://example.com/r", d._status.text())
        # The file of the earlier attempt is not offered as this one's result.
        self.assertTrue(d._reveal_btn.isHidden())
        self.assertEqual(d._uf2_path, "")

    V1 = ("fw-v1", "x.uf2")
    V2 = ("fw-v2", "x.uf2")
    PAGE = "https://example.com/releases/tag/v1"
    LATEST = "https://github.com/thpoll83/qmk_firmware/releases/latest"

    def _dialog(self):
        d = split_link_dialog.show_split_link_help("x")
        self.addCleanup(d.close)
        return d

    def _finish(self, d, error="", asset=V1, page=PAGE, passed=()):
        """One download result. `asset` None: the release was never found."""
        import types
        d._downloader = types.SimpleNamespace(
            asset=asset, checks_passed=frozenset(passed), is_alive=lambda: False)
        d._on_downloaded(not error, error, "" if error else "/tmp/p.uf2", page)
        return "href" in d._status.text()

    def _mismatch(self):
        from polyhost.services import updater
        return updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name="x.uf2")

    def _incomplete(self):
        from polyhost.services import updater
        return updater.MSG_DOWNLOAD_INCOMPLETE.format(name="x.uf2")

    def test_a_refused_length_does_not_offer_the_release_page(self):
        d = self._dialog()
        self._finish(d)
        self.assertFalse(self._finish(d, self._incomplete()))
        self.assertIn("x.uf2", d._status.text())
        self.assertTrue(d._reveal_btn.isHidden())

    def test_a_checksum_mismatch_does_not_offer_the_release_page(self):
        # The browser download of the same file is not compared with anything.
        d = self._dialog()
        self.assertFalse(self._finish(d, self._mismatch()))
        self.assertNotIn(self.PAGE, d._status.text())
        self.assertIn("x.uf2", d._status.text())

    def test_a_refusal_keeps_the_link_away_on_later_failures(self):
        d = self._dialog()
        self._finish(d, self._incomplete())
        # The same release, failing before the checks: still no link.
        self.assertFalse(self._finish(d, "HTTP 504"))
        self.assertIn("HTTP 504", d._status.text())
        self.assertEqual(d._release_page, "")
        # A failed lookup: no release known, the general address can lead to it.
        self.assertFalse(self._finish(d, "no connection", asset=None, page=self.LATEST))
        # Another release was not refused.
        self.assertTrue(self._finish(d, "HTTP 504", asset=self.V2, page="https://e.com/v2"))

    def test_the_release_is_the_key_not_the_page_address(self):
        # Refused while only the general address was known, then the same
        # release comes back with its own page: still no link.
        d = self._dialog()
        self._finish(d, self._mismatch(), page=self.LATEST)
        self.assertFalse(self._finish(d, "HTTP 504", page=self.PAGE))
        # And the other way round.
        self.assertFalse(self._finish(d, "HTTP 504", page=self.LATEST))

    def test_only_the_check_that_refused_takes_the_refusal_back(self):
        from polyhost.services import updater
        d = self._dialog()
        self._finish(d, self._mismatch())
        # Saved, but the digest could not be read: the checksum was not compared.
        self._finish(d, passed=[updater.CHECK_LENGTH])
        self.assertFalse(self._finish(d, "HTTP 504"))
        # Another release passed both checks: says nothing about this one.
        self._finish(d, asset=self.V2, passed=[updater.CHECK_LENGTH, updater.CHECK_SHA256])
        self.assertFalse(self._finish(d, "HTTP 504"))
        # The same release passes the checksum comparison.
        self._finish(d, passed=[updater.CHECK_LENGTH, updater.CHECK_SHA256])
        self.assertTrue(self._finish(d, "HTTP 504"))

    def test_both_refusals_need_both_checks(self):
        from polyhost.services import updater
        d = self._dialog()
        self._finish(d, self._mismatch())
        self._finish(d, self._incomplete())
        self._finish(d, passed=[updater.CHECK_SHA256])
        self.assertEqual(d._refused, {self.V1: {updater.CHECK_LENGTH}})
        self._finish(d, passed=[updater.CHECK_LENGTH])
        self.assertEqual(d._refused, {})

    def test_a_release_without_a_digest_keeps_its_link(self):
        # Nothing was refused: the manual route stays as before.
        d = self._dialog()
        self._finish(d)
        self.assertTrue(self._finish(d, "HTTP 504"))
        self.assertIn(self.PAGE, d._status.text())


@unittest.skipIf(_IMPORT_ERR is not None, f"Qt unavailable: {_IMPORT_ERR}")
class FontPackHookTest(unittest.TestCase):
    """PolyHost._maybe_show_split_link_help: auto-open once per session."""

    def _call(self, host, result):
        from polyhost.host import PolyHost
        with mock.patch("polyhost.host.QTimer.singleShot") as later:
            PolyHost._maybe_show_split_link_help(host, result)
        return later

    def _host(self):
        return mock.Mock(_split_link_help_shown=False)

    def test_opens_once_for_a_dead_link(self):
        host = self._host()
        result = {"ok": False, "msg": "Failed: symbol.", "split_link_down": True}
        self.assertEqual(self._call(host, result).call_count, 1)
        self.assertTrue(host._split_link_help_shown)
        self.assertEqual(self._call(host, result).call_count, 0)

    def test_a_single_flash_is_recognised_by_its_message(self):
        msg = split_link_timeout_message("BEGIN timed out", "font pack region")
        self.assertEqual(self._call(self._host(), {"ok": False, "msg": msg}).call_count, 1)

    def test_other_failures_do_not_open_it(self):
        host = self._host()
        self.assertEqual(self._call(host, {"ok": False, "msg": "Failed: symbol.",
                                           "split_link_down": False}).call_count, 0)
        self.assertFalse(host._split_link_help_shown)


if __name__ == "__main__":
    unittest.main()
