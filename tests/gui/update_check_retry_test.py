"""An automatic firmware check that lands while a host-only check runs.

The 15 s startup check can still be running host-only (the keyboard's version
was not known yet) when the keyboard connects and asks for a check that CAN
look at firmware. That ask must neither stamp the firmware throttle for a
check that never starts nor be dropped: it is remembered and run once the
host-only check finishes (CodeRabbit, #271).

`_start_update_check` is called unbound on a stub, so no QApplication is built;
importing `polyhost.host` still needs an X server (pynput), hence the guard.
"""
import os
import unittest
import unittest.mock as mock


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "polyhost.host imports pynput, which needs an X server")
class FirmwareAskDuringHostOnlyCheckTest(unittest.TestCase):

    def setUp(self):
        from polyhost import host
        self.host = host
        self.PolyHost = host.PolyHost

    def _stub(self, fw_version="0.25.0"):
        stub = mock.MagicMock()
        stub.kb_sw_version = fw_version
        stub._fw_actions_allowed.return_value = fw_version is not None
        stub._update_check_fw_retry = False
        stub._update_manual_retry = False
        stub._update_manual_fw_retry = False
        stub._manual_fw_check_failed = False
        stub._update_checker = None
        return stub

    def _start(self, stub, **kw):
        return self.PolyHost._start_update_check(stub, **kw)

    def test_a_host_only_check_in_flight_REMEMBERS_the_firmware_ask(self):
        stub = self._stub()
        stub._update_checker = mock.MagicMock()
        stub._update_checker.is_alive.return_value = True
        stub._update_checker.checks_firmware = False
        with mock.patch.object(self.host, "claim_automatic_check") as claim:
            self.assertFalse(self._start(stub))
        claim.assert_not_called()          # no stamp for a check that never ran
        self.assertTrue(stub._update_check_fw_retry)

    def test_a_FIRMWARE_check_in_flight_needs_no_retry(self):
        stub = self._stub()
        stub._update_checker = mock.MagicMock()
        stub._update_checker.is_alive.return_value = True
        stub._update_checker.checks_firmware = True
        with mock.patch.object(self.host, "claim_automatic_check"):
            self._start(stub)
        self.assertFalse(stub._update_check_fw_retry)

    def test_an_ask_WITHOUT_a_firmware_version_needs_no_retry(self):
        stub = self._stub(fw_version=None)
        stub._update_checker = mock.MagicMock()
        stub._update_checker.is_alive.return_value = True
        stub._update_checker.checks_firmware = False
        with mock.patch.object(self.host, "claim_automatic_check"):
            self._start(stub)
        self.assertFalse(stub._update_check_fw_retry)

    def test_the_finished_event_runs_the_remembered_check_once(self):
        stub = self._stub()
        stub._update_check_fw_retry = True
        self.PolyHost._on_update_check_finished(stub)
        stub._start_update_check.assert_called_once_with()
        self.assertFalse(stub._update_check_fw_retry)
        self.PolyHost._on_update_check_finished(stub)
        stub._start_update_check.assert_called_once_with()

    def test_the_finished_event_does_nothing_when_nothing_was_asked(self):
        stub = self._stub()
        self.PolyHost._on_update_check_finished(stub)
        stub._start_update_check.assert_not_called()

    def test_with_no_check_in_flight_the_throttle_decides(self):
        stub = self._stub()
        with mock.patch.object(self.host, "claim_automatic_check",
                               return_value=False) as claim:
            self.assertFalse(self._start(stub))
        claim.assert_called_once()
        self.assertTrue(claim.call_args.args[1])      # asked with firmware


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "polyhost.host imports pynput, which needs an X server")
class NewerFirmwareCheckForUpdatesTest(unittest.TestCase):
    """"Check for updates" in the newer-firmware dialog must do what the
    Updates menu row does. It ran a private check instead, which ignored a
    release the startup check had already found and, on Windows, announced a
    found release only by balloon."""

    def setUp(self):
        from polyhost import host
        self.PolyHost = host.PolyHost

    def _stub(self):
        stub = mock.MagicMock()
        stub._newer_fw_prompt_open = False
        stub._newer_fw_prompted_proto = None
        stub._manual_fw_check_failed = False
        stub._update_manual_fw_retry = False
        return stub

    def _choose_update(self, stub):
        with mock.patch("polyhost.gui.newer_firmware_dialog.confirm_newer_firmware",
                        return_value="update"):
            self.PolyHost._maybe_prompt_newer_firmware(stub, True, 22, "split72", "1.9.0")

    def test_update_goes_through_the_menu_path_in_safe_mode(self):
        stub = self._stub()
        self._choose_update(stub)
        stub.core.set_newer_firmware_policy.assert_called_once_with("safe")
        stub._on_update_clicked.assert_called_once_with()
        stub._start_update_check.assert_not_called()

    def test_a_release_already_found_is_checked_again(self):
        stub = self._stub()
        stub._update_installer = None
        stub._pending_release = mock.sentinel.release
        self.PolyHost._on_update_clicked(stub)
        stub._start_update_check.assert_called_once()
        self.assertTrue(stub._await_manual_prompt)
        stub._fallback_prompt.assert_not_called()

    def _in_flight_click(self):
        stub = self._stub()
        stub._update_installer = None
        stub._pending_release = None
        stub._await_manual_prompt = False
        stub._update_manual_retry = False
        stub._update_check_fw_retry = False
        stub._start_update_check.return_value = False
        stub._update_checker.is_alive.return_value = True
        self.PolyHost._on_update_clicked(stub)
        self.assertTrue(stub._update_manual_retry)
        return stub

    def test_a_click_during_a_check_becomes_a_manual_check_when_it_ends(self):
        # The running check found nothing or failed: its callbacks are
        # silent, so the click is re-run as a manual check, which reports.
        stub = self._in_flight_click()
        stub._update_check_fw_retry = True
        stub._on_update_clicked.reset_mock()
        self.PolyHost._on_update_check_finished(stub)
        stub._on_update_clicked.assert_called_once_with()
        self.assertFalse(stub._update_manual_retry)
        self.assertFalse(stub._update_check_fw_retry)   # covered by the manual check

    def test_a_release_found_by_that_check_opens_the_dialog_once(self):
        stub = self._in_flight_click()
        self.PolyHost._on_update_available(stub, mock.Mock(version="1.16.0"))
        stub._fallback_prompt.assert_called_once()
        stub.show_balloon.assert_not_called()
        self.assertFalse(stub._update_manual_retry)
        stub._on_update_clicked.reset_mock()
        self.PolyHost._on_update_check_finished(stub)
        stub._on_update_clicked.assert_not_called()      # no second check

    def test_a_stale_finished_event_leaves_a_new_manual_check_alone(self):
        # The old check's finished event is still queued when the user starts
        # a new manual check; it must not cancel that check's dialog.
        stub = self._stub()
        stub._update_manual_retry = False
        stub._update_check_fw_retry = False
        stub._await_manual_prompt = True
        self.PolyHost._on_update_check_finished(stub)
        self.assertTrue(stub._await_manual_prompt)


class _Row:
    def setText(self, text):  # noqa: N802 — Qt name
        self.text = text

    def setEnabled(self, enabled):  # noqa: N802 — Qt name
        self.enabled = enabled

    def setVisible(self, visible):  # noqa: N802 — Qt name
        self.visible = visible


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "polyhost.host imports pynput, which needs an X server")
class ClickChecksAgainTest(unittest.TestCase):
    """A click on a release found hours ago offers what is the latest now
    (field report, 2026-12-22). The real methods run against a scripted check."""

    OLD = mock.Mock(version="2.0.0")
    NEW = mock.Mock(version="2.1.0")

    def setUp(self):
        from polyhost import host
        self.host = host
        PolyHost = host.PolyHost
        stub = self.stub = mock.MagicMock()
        for name in ("_start_update_check", "_on_update_clicked", "_on_fw_up_clicked",
                     "_on_balloon_clicked", "_on_update_available", "_on_fw_up_available",
                     "_on_update_check_finished", "_on_manual_no_update",
                     "_on_manual_check_error", "_on_manual_no_fw_update"):
            setattr(stub, name, getattr(PolyHost, name).__get__(stub))
        stub._fw_actions_allowed.return_value = True
        stub.kb_sw_version = "1.0.0"
        for name in ("_update_installer", "_fw_up_downloader", "_update_checker",
                     "_pending_release", "_pending_fw_release"):
            setattr(stub, name, None)
        for name in ("_await_manual_prompt", "_await_manual_fw_prompt",
                     "_update_manual_retry", "_update_manual_fw_retry",
                     "_update_check_fw_retry", "_manual_fw_check_failed"):
            setattr(stub, name, False)
        stub.update_action, stub.firmware_update_action = _Row(), _Row()
        patches = [mock.patch.object(host, "UpdateChecker"),
                   mock.patch.object(host, "_msgbox")]
        self.checker, self.box = [p.start() for p in patches]
        for p in patches:
            self.addCleanup(p.stop)
        self.checker.return_value.is_alive.return_value = False

    def _finish(self, *results):
        """Deliver a check's events in the order UpdateChecker fires them."""
        s = self.stub
        for name, value in results:
            {"host": s._on_update_available, "fw": s._on_fw_up_available,
             "error": lambda v: s._update_check_error(v),
             "no_host": lambda v: s._update_host_no_update(),
             "no_fw": lambda v: s._update_fw_no_update(v)}[name](value)
        s._on_update_check_finished()

    def _prompts(self):
        return [c.args for c in self.stub._fallback_prompt.call_args_list]

    def test_host_click_offers_the_newer_release(self):
        s = self.stub
        s._pending_release = self.OLD
        for click in (s._on_update_clicked, s._on_balloon_clicked):
            s._fallback_prompt.reset_mock()
            click()
            self.assertEqual(self._prompts(), [])
            self._finish(("host", self.NEW), ("no_fw", None))
            self.assertEqual(self._prompts(), [(s._prompt_and_install, self.NEW)])

    def test_host_click_offline_offers_the_known_release(self):
        s = self.stub
        s._pending_release = self.OLD
        s._on_update_clicked()
        self._finish(("error", "offline"), ("no_host", None), ("error", "offline"))
        self.assertEqual(self._prompts(), [(s._prompt_and_install, self.OLD)])
        self.assertIn("2.0.0", s.update_action.text)
        self.box.assert_not_called()

    def test_events_delivered_while_the_offline_dialog_is_open_keep_the_release(self):
        # The modal dialog runs an event loop, which delivers the rest of the check.
        s = self.stub
        s._pending_release = self.OLD
        s._fallback_prompt.side_effect = lambda *_a: s._update_host_no_update()
        s._on_update_clicked()
        s._update_check_error("offline")
        s._on_update_check_finished()
        self.assertIs(s._pending_release, self.OLD)
        self.assertEqual(self._prompts(), [(s._prompt_and_install, self.OLD)])
        self.box.assert_not_called()

    def test_a_failed_firmware_half_does_not_ask_twice(self):
        s = self.stub
        s._pending_release = self.OLD
        s._on_update_clicked()
        self._finish(("host", self.NEW), ("error", "offline"))
        self.assertEqual(self._prompts(), [(s._prompt_and_install, self.NEW)])

    def test_firmware_click_offers_the_newer_release(self):
        s = self.stub
        s._pending_fw_release = self.OLD
        for click in (s._on_fw_up_clicked, s._on_balloon_clicked):
            s._fallback_prompt.reset_mock()
            click()
            # A failed host half must not answer for the firmware half.
            self._finish(("error", "host failed"), ("no_host", None), ("fw", self.NEW))
            self.assertEqual(self._prompts(), [(s._prompt_and_flash, self.NEW)])

    def test_a_failed_host_half_leaves_the_firmware_click_to_the_firmware_half(self):
        s = self.stub
        s._on_fw_up_clicked()
        self._finish(("error", "offline"), ("fw", self.NEW))
        self.assertEqual(self._prompts(), [(s._prompt_and_flash, self.NEW)])
        self.assertFalse(s._await_manual_fw_prompt)

    def test_firmware_click_offline_without_a_known_release_resets_the_row(self):
        s = self.stub
        s._on_fw_up_clicked()
        self._finish(("error", "offline"), ("error", "offline"))
        self.assertEqual(self._prompts(), [])
        self.assertFalse(s._await_manual_fw_prompt)
        s._reset_fw_update_action.assert_called_once_with()

    def test_firmware_click_offline_offers_the_known_release(self):
        s = self.stub
        s._pending_fw_release = self.OLD
        s._on_fw_up_clicked()
        self._finish(("error", "offline"), ("no_host", None), ("error", "offline"))
        self.assertEqual(self._prompts(), [(s._prompt_and_flash, self.OLD)])
        self.assertIn("2.0.0", s.firmware_update_action.text)
        self.assertFalse(s._await_manual_fw_prompt)

    def _download_finds_newer(self, cancelled=False):
        s = self.stub
        for name in ("_run_fw_up_downloader", "_on_fw_download_newer", "_prompt_and_flash",
                     "_on_fw_download_done"):
            setattr(s, name, getattr(self.host.PolyHost, name).__get__(s))
        s._pending_fw_release = self.OLD
        progress = mock.Mock()
        with mock.patch.object(self.host, "FwUpDownloader") as downloader, \
             mock.patch.object(self.host, "_progress_dlg", return_value=progress), \
             mock.patch.object(self.host, "keymap_changes", return_value=[]), \
             mock.patch.object(self.host, "dialog_release_name", return_value=""), \
             mock.patch.object(self.host, "confirm_update", return_value=False) as confirm:
            downloader.return_value.is_alive.return_value = False
            downloader.return_value.release = self.OLD
            s._run_fw_up_downloader(self.OLD)
            self.assertEqual(downloader.call_args.kwargs["current_fw_version"], "1.0.0")
            s._fw_download_cancel[0] = cancelled
            s._on_fw_download_newer(self.NEW)
        progress.close.assert_called_once_with()
        self.assertIsNone(s._fw_up_progress)
        return confirm

    def test_firmware_released_while_the_dialog_was_open_asks_again(self):
        confirm = self._download_finds_newer()
        confirm.assert_called_once()
        message = confirm.call_args.args[1]
        self.assertIn("2.0.0", message)
        self.assertIn("Firmware 2.1.0 is available.", message)
        self.assertIs(self.stub._pending_fw_release, self.NEW)
        self.assertIn("2.1.0", self.stub.firmware_update_action.text)
        self.assertTrue(self.stub.firmware_update_action.enabled)

    def test_cancel_wins_over_newer_firmware(self):
        self._download_finds_newer(cancelled=True).assert_not_called()
        self.assertTrue(self.stub.firmware_update_action.enabled)

    def test_firmware_click_during_a_check_is_answered_by_it(self):
        s = self.stub
        s._pending_fw_release = self.OLD
        s._update_checker = self.checker.return_value
        s._update_checker.is_alive.return_value = True
        s._on_fw_up_clicked()
        self.assertTrue(s._update_manual_fw_retry)
        self._finish(("fw", self.NEW))
        self.assertEqual(self._prompts(), [(s._prompt_and_flash, self.NEW)])

    def test_firmware_click_during_a_check_without_an_answer_checks_again(self):
        s = self.stub
        s._update_checker = self.checker.return_value
        s._update_checker.is_alive.return_value = True
        s._on_fw_up_clicked()
        s._update_checker.is_alive.return_value = False
        self._finish()
        self.checker.return_value.start.assert_called_once_with()
        self.assertTrue(s._await_manual_fw_prompt)


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "polyhost.host imports pynput, which needs an X server")
class ClientCheckOnConnectTest(unittest.TestCase):
    """Client mode checks once the daemon reports the keyboard's version."""

    def test_checks_when_the_version_becomes_known(self):
        from polyhost import host
        stub = mock.MagicMock()
        stub._fw_version_rendered = None
        checks = []
        with mock.patch.object(host, "QTimer") as timer:
            for allowed, version in ((False, None), (True, None), (True, "1.0.0"),
                                     (True, "1.0.0"), (False, "1.0.0"), (True, "1.0.0")):
                stub._fw_actions_allowed.return_value = allowed
                stub.kb_sw_version = version
                timer.singleShot.reset_mock()
                host.PolyHost._check_updates_on_connect(stub)
                checks.append(timer.singleShot.call_count)
        self.assertEqual(checks, [0, 0, 1, 0, 0, 1])


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "polyhost.host imports pynput, which needs an X server")
class ManualFirmwareCheckUnknownVersionTest(unittest.TestCase):
    """"Check for firmware update…" with a keyboard whose version is not known.

    The check used to run host-only: nothing answered the manual ask, so no
    dialog appeared and the menu row stayed on "Checking for firmware update…"
    (field report, 2026-10-14). It now offers the newest release."""

    def setUp(self):
        from polyhost import host
        self.host = host
        self.PolyHost = host.PolyHost

    def _stub(self, fw_version=None, allowed=True):
        stub = mock.MagicMock()
        stub.kb_sw_version = fw_version
        stub._fw_actions_allowed.return_value = allowed
        stub._update_check_fw_retry = False
        stub._update_checker = None
        return stub

    def _checked_version(self, stub, **kw):
        with mock.patch.object(self.host, "UpdateChecker") as checker:
            self.assertTrue(self.PolyHost._start_update_check(stub, force=True, **kw))
        checker.return_value.start.assert_called_once_with()
        return checker.call_args.kwargs["current_fw_version"]

    def test_unknown_version_asks_against_zero_for_the_manual_check(self):
        self.assertEqual(self._checked_version(self._stub(), fw_any=True), "0")

    def test_automatic_check_with_unknown_version_stays_host_only(self):
        self.assertIsNone(self._checked_version(self._stub()))

    def test_without_a_keyboard_nothing_is_offered(self):
        self.assertIsNone(self._checked_version(self._stub(allowed=False), fw_any=True))

    def test_known_version_is_compared_as_is(self):
        self.assertEqual(self._checked_version(self._stub("1.9.0"), fw_any=True), "1.9.0")

    def test_in_process_version_list_becomes_a_string(self):
        # PolyCore.kb_sw_version is get_sw_version_number(): a list of ints.
        self.assertEqual(self._checked_version(self._stub([1, 9, 0])), "1.9.0")

    def test_click_without_a_keyboard_says_so_instead_of_hanging(self):
        stub = self._stub(allowed=False)
        stub._fw_up_downloader = None
        stub._pending_fw_release = None
        with mock.patch.object(self.host, "_msgbox") as box:
            self.PolyHost._on_fw_up_clicked(stub)
        box.assert_called_once_with(
            self.host.QMessageBox.Warning, "Firmware Update",
            "The keyboard must be connected to update the firmware.")
        stub._start_update_check.assert_not_called()

    def test_click_starts_the_check_that_offers_the_newest(self):
        stub = self._stub()
        stub._fw_up_downloader = None
        stub._pending_fw_release = None
        stub._start_update_check.return_value = True
        self.PolyHost._on_fw_up_clicked(stub)
        stub._start_update_check.assert_called_once_with(force=True, fw_any=True)
        self.assertTrue(stub._await_manual_fw_prompt)

    def test_version_string_helper(self):
        f = self.host._fw_version_str
        self.assertEqual(f([1, 9, 0]), "1.9.0")
        self.assertEqual(f((1, 10, 2)), "1.10.2")
        self.assertEqual(f("1.9.0"), "1.9.0")
        self.assertIsNone(f(None))
        self.assertIsNone(f([]))
        self.assertIsNone(f(""))


if __name__ == "__main__":
    unittest.main()
