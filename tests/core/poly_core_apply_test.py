"""PolyCore.apply_reconnect — the operational half of the reconnect apply.

Drives a bare PolyCore (no device construction) through the snapshot
shapes the worker probe produces, pinning: state/present updates, the
post-connect work (unicode push, cache reset, window resend, overlay
reset handshake), fresh-boot cache invalidation, the paused guard, and
the status_changed emission. UI rendering stays in the GUI and is out
of scope here.
"""
import logging
import time
import unittest
from unittest.mock import MagicMock

from polyhost._version import __protocol__
from polyhost.core.poly_core import PolyCore
from polyhost.device.poly_kybd import UNICODE_MODE_VOLATILE_MIN_PROTOCOL
from tests.core.spec_keyboard import spec_keyboard


def make_core(*, paused=False, connected=False, unicode_mode=False):
    core = PolyCore.__new__(PolyCore)
    core.log = logging.getLogger("test.polycore")
    core.ignore_version = False
    core.apply_reconnect_in_core = False
    core.paused = paused
    core.connected = connected
    core.device_present = connected
    core.last_applied_connected = connected
    core.safe_mode = False
    core._newer_fw_policy = None
    core._newer_fw_policy_proto = None
    core.kb_sw_version = None
    core.needs_overlay_reset = False
    core._probe_fail_streak = 0
    core._last_pushed_unicode_mode = None
    core._queued_unicode_mode = None
    core._last_push_was_volatile = False
    core._queued_push_is_volatile = False
    core._started_at = 0.0
    core._last_overlay_activity = 0.0
    core._observers = []
    import threading
    core._observers_lock = threading.Lock()
    core._crash_checks = []
    core._crash_checks_lock = threading.Lock()
    core._init_boot_loop_state()
    core.poly_settings = MagicMock()
    core.poly_settings.get.side_effect = lambda k: {
        "unicode_send_composition_mode": unicode_mode}.get(k, False)
    core.worker = MagicMock()
    # The two platform parts of the unicode-mode push, which __init__ sets up:
    # the WinCompose watcher (Windows) and the compose event tap (macOS). A
    # core built with __new__ has neither, so apply_reconnect raised
    # AttributeError on those two systems. The tap reports "not started", which
    # keeps the mode the host read.
    core._start_wincompose_settle = MagicMock()
    core._mac_compose = MagicMock()
    core._mac_compose.start.return_value = False
    core.device_mgr = MagicMock()
    core.overlay_handler = MagicMock()
    core.keeb = spec_keyboard()
    # A real protocol number: _apply_unicode_mode reads the CACHED one to decide
    # whether the firmware can apply a mode without storing it.
    core.keeb.protocol_version = __protocol__
    # Real dict so _reported_capabilities can mask it to all-False in safe mode.
    core.keeb.capabilities.return_value = {
        "idle_style": True, "glyph_script": True, "os": True}
    # apply_reconnect re-asserts the host brightness mode on connect via
    # refresh_daylight_brightness(), which reads core.sunlight (set in the real
    # __init__ this bare core skips).
    core.sunlight = MagicMock()
    # apply_reconnect counts connects/flaps for the usage census.
    core.telemetry = MagicMock()
    return core


def connect_snapshot(**over):
    snap = {
        "connected_now": True,
        "device_present": True,
        "lang": "enUS",
        "state_changed": True,
        "fresh_boot": False,
        "version_ok": True,
        "version_msg": "ok",
        "kb_version": "9.9.9",
        "kb_proto": __protocol__,
        "kb_sw_version": [9, 9, 9],
        "name": "Split72",
        "hw_version": "1",
        "lang_list": ["enUS"],
        "current_lang": "enUS",
    }
    snap.update(over)
    return snap


class TestReportWindow(unittest.TestCase):
    def test_delegates_to_remote_handler(self):
        core = make_core()
        ok, payload = core.report_window("7", "Code.exe", "x - VS Code")
        self.assertTrue(ok)
        self.assertEqual(payload, {"reported": True})
        core.overlay_handler.remote_handler.report_window.assert_called_once_with(
            "7", "Code.exe", "x - VS Code", os=None, url=None, names=(),
            icon_key=None, icon=None, shortcuts=None)

    def test_forwards_os_to_remote_handler(self):
        core = make_core()
        core.report_window("7", "Code.exe", "x - VS Code", os=2)
        core.overlay_handler.remote_handler.report_window.assert_called_once_with(
            "7", "Code.exe", "x - VS Code", os=2, url=None, names=(),
            icon_key=None, icon=None, shortcuts=None)

    def test_no_window_tracking_returns_error(self):
        core = make_core()
        core.overlay_handler = None
        ok, msg = core.report_window("7", "Code.exe", "x")
        self.assertFalse(ok)
        self.assertIsInstance(msg, str)


class TestApplyReconnect(unittest.TestCase):

    def test_an_ambiguous_unicode_mode_is_pushed_VOLATILE_on_connect(self):
        """At logon a plain-Windows reading may just mean WinCompose has not
        started yet. It is still applied — that IS how the keyboard should type
        while WinCompose is absent — but RAM-only, so a reading the host cannot
        yet trust is never written to EEPROM."""
        core = make_core(unicode_mode=True)
        core._start_wincompose_settle = MagicMock()
        core._unicode_mode_is_ambiguous = MagicMock(return_value=True)

        core.apply_reconnect(connect_snapshot())

        jobs = [c for c in core.worker.submit.call_args_list
                if c.args[0] == "set_unicode_mode"]
        self.assertEqual(len(jobs), 1)
        jobs[0].args[1](None)     # run the job as the worker would
        self.assertEqual(core.keeb.set_unicode_mode.call_args.kwargs["persist"],
                         False)
        # …and the watcher that will make it stick must be armed.
        core._start_wincompose_settle.assert_called_once()

    def test_an_ambiguous_mode_is_HELD_on_firmware_without_the_volatile_flag(self):
        """Protocol 16 cannot apply without storing, so the only alternatives are
        a wrong stored value and a delay — the delay is recoverable."""
        core = make_core(unicode_mode=True)
        core.keeb.protocol_version = UNICODE_MODE_VOLATILE_MIN_PROTOCOL - 1
        core._start_wincompose_settle = MagicMock()
        core._unicode_mode_is_ambiguous = MagicMock(return_value=True)

        core.apply_reconnect(connect_snapshot())

        names = [c.args[0] for c in core.worker.submit.call_args_list]
        self.assertNotIn("set_unicode_mode", names)
        core._start_wincompose_settle.assert_called_once()

    def test_paused_returns_none(self):
        core = make_core(paused=True)
        self.assertIsNone(core.apply_reconnect(connect_snapshot()))

    def test_a_fresh_connect_FORGETS_the_generic_overlays(self):
        # ⚠️ The MRU cache is reset and the keyboard's pool is cleared, so the
        # mark and every shortcut icon are gone -- but the dedupe still claimed
        # they were there, so the tick never re-sent them and the keycaps stayed
        # blank until the user switched application. Latent since the mark
        # shipped; the shortcut half made it worse, because it is ~20 keycaps
        # rather than one.
        core = make_core()
        core._generic_on_device = ("si:gimp", ())
        core.apply_reconnect(connect_snapshot())
        core.device_mgr.reset_all_caches.assert_called_once()
        self.assertIsNone(core._generic_on_device)

    def test_fresh_compatible_connect_runs_post_connect(self):
        core = make_core(unicode_mode=True)
        events = []
        core.subscribe(lambda n, p: events.append((n, p)))

        applied = core.apply_reconnect(connect_snapshot())

        self.assertTrue(core.connected)
        self.assertTrue(core.device_present)
        self.assertTrue(core.last_applied_connected)
        self.assertEqual(core.kb_sw_version, [9, 9, 9])
        core.device_mgr.reset_all_caches.assert_called_once()
        core.overlay_handler.force_resend.assert_called_once()
        # unicode mode pushed as a worker job
        names = [c.args[0] for c in core.worker.submit.call_args_list]
        self.assertIn("set_unicode_mode", names)
        # overlay reset handshake: flag set by post-connect, consumed same apply
        self.assertFalse(core.needs_overlay_reset)
        self.assertTrue(applied["do_overlay_reset"])
        self.assertTrue(applied["decision"]["do_post_connect"])
        self.assertEqual(events[-1][0], "status_changed")
        self.assertTrue(events[-1][1]["connected"])
        # GUI mode (apply_reconnect_in_core=False): the core leaves the keyboard
        # pool clear to the GUI (host.py consumes do_overlay_reset).
        core.keeb.reset_overlays_and_usage.assert_not_called()

    def test_headless_connect_clears_keyboard_overlay_pool(self):
        # Headless owns the apply (no GUI consumes do_overlay_reset), so the
        # core must clear the keyboard's stale pool itself — otherwise the empty
        # MRU cache and a populated keyboard pool desync (stale icons bleed
        # through). Mirrors the GUI's core.reset_overlays() on connect.
        core = make_core()
        core.apply_reconnect_in_core = True
        applied = core.apply_reconnect(connect_snapshot())
        self.assertTrue(applied["do_overlay_reset"])
        core.keeb.reset_overlays_and_usage.assert_called_once()

    def test_below_floor_protocol_keeps_presence_for_flashing(self):
        # Firmware BELOW the supported floor is still refused (host can't even
        # enumerate languages), but presence is kept so it can be flashed.
        core = make_core()
        applied = core.apply_reconnect(connect_snapshot(kb_proto=1))
        self.assertFalse(core.connected)
        self.assertTrue(core.device_present)      # GET_ID answered → flashable
        self.assertFalse(applied["decision"]["do_post_connect"])
        self.assertFalse(applied["do_overlay_reset"])
        core.overlay_handler.force_resend.assert_not_called()

    def test_older_within_range_connects_and_runs_post_connect(self):
        # An OLDER (but at/above the floor) protocol connects and runs the
        # post-connect work; individual features self-gate by protocol.
        core = make_core()
        applied = core.apply_reconnect(connect_snapshot(kb_proto=__protocol__ - 1))
        self.assertTrue(core.connected)
        self.assertTrue(applied["decision"]["do_post_connect"])
        self.assertFalse(core.safe_mode)
        core.overlay_handler.force_resend.assert_called_once()

    def test_newer_undecided_enters_safe_mode_and_flags_pending(self):
        # NEWER firmware, no policy chosen: connected but restricted safe mode,
        # no post-connect, and the status flags newer_fw_pending for the dialog.
        core = make_core()
        events = []
        core.subscribe(lambda n, p: events.append((n, p)))
        applied = core.apply_reconnect(connect_snapshot(kb_proto=__protocol__ + 1))
        self.assertTrue(core.connected)
        self.assertTrue(core.safe_mode)
        self.assertFalse(applied["decision"]["do_post_connect"])
        core.overlay_handler.force_resend.assert_not_called()
        st = events[-1][1]
        self.assertTrue(st["safe_mode"])
        self.assertTrue(st["newer_fw_pending"])
        # Capabilities are reported all-False in safe mode.
        self.assertTrue(all(v is False for v in st["capabilities"].values()))

    def test_newer_ignore_policy_connects_fully(self):
        core = make_core()
        core.keeb.get_protocol_version.return_value = __protocol__ + 1
        ok, _ = core.set_newer_firmware_policy("ignore")
        self.assertTrue(ok)
        self.assertFalse(core.last_applied_connected)  # forced re-apply
        applied = core.apply_reconnect(connect_snapshot(kb_proto=__protocol__ + 1))
        self.assertTrue(core.connected)
        self.assertFalse(core.safe_mode)
        self.assertTrue(applied["decision"]["do_post_connect"])
        core.overlay_handler.force_resend.assert_called_once()

    def test_policy_reset_when_protocol_changes(self):
        # A remembered choice for one protocol is forgotten if the device reports a
        # different protocol (e.g. after a firmware flash) -> prompt again.
        core = make_core()
        core.keeb.get_protocol_version.return_value = __protocol__ + 1
        core.set_newer_firmware_policy("ignore")
        # Device now reports a different (still newer) protocol.
        applied = core.apply_reconnect(connect_snapshot(kb_proto=__protocol__ + 2))
        self.assertIsNone(core._newer_fw_policy)
        self.assertTrue(core.safe_mode)
        self.assertTrue(applied["decision"]["newer_fw_pending"])

    def test_disconnect_clears_state_without_version_queries(self):
        core = make_core(connected=True)
        snap = connect_snapshot(
            connected_now=False, device_present=False, lang="",
            version_ok=False, version_msg="Could not read reply from PolyKybd",
            kb_version=None, kb_proto=None, kb_sw_version=None,
            name=None, hw_version=None, lang_list=None, current_lang=None)
        applied = core.apply_reconnect(snap)
        self.assertFalse(core.connected)
        self.assertFalse(core.device_present)
        self.assertFalse(core.last_applied_connected)
        self.assertFalse(applied["decision"]["connected"])
        self.assertEqual(applied["decision"]["text"], "Could not read reply from PolyKybd")
        core.device_mgr.reset_all_caches.assert_not_called()

    def test_fresh_boot_resets_caches_without_state_change(self):
        core = make_core(connected=True)
        snap = connect_snapshot(state_changed=False, fresh_boot=True)
        applied = core.apply_reconnect(snap)
        self.assertTrue(applied["fresh_boot"])
        core.device_mgr.reset_all_caches.assert_called_once()
        # The decision NOW runs on a fresh boot too. It used to be skipped, which
        # is the bug below: a reboot the host never saw as a disconnect left every
        # protocol-derived conclusion describing the previous firmware.
        self.assertIsNotNone(applied["decision"])

    def test_status_changed_carries_the_firmware_version_after_a_flash(self):
        """A firmware apply reboots the keyboard with no observed disconnect. The
        event is the only way the new version reaches a client: without it the
        client's update check offered the just-installed release again."""
        core = make_core(connected=True)
        core.keeb.get_name.return_value = "Split72"
        core.keeb.get_sw_version.return_value = "1.2.4"
        core.keeb.get_hw_version.return_value = "1"
        events = []
        core.subscribe(lambda n, p: events.append((n, p)))

        core.apply_reconnect(connect_snapshot(state_changed=False, fresh_boot=True,
                                              kb_version="1.2.4",
                                              kb_sw_version=[1, 2, 4]))

        name, payload = events[-1]
        self.assertEqual(name, "status_changed")
        self.assertEqual(payload["fw_version"], "1.2.4")
        self.assertEqual(payload["name"], "Split72")
        self.assertEqual(payload["hw_version"], "1")
        self.assertEqual(core.kb_sw_version, [1, 2, 4])

    def test_a_late_fresh_boot_clears_the_keyboard_pool_headless(self):
        """The marker can arrive AFTER a connect that already filled the pool
        (2026-10-08: a firmware apply, a reconnect that uploaded ~110 images,
        then the marker 4 s later). Resetting only the host cache made those
        slots read as clean, and the next ROI upload left the old image around
        the new one. A fresh boot must clear the keyboard as well."""
        core = make_core(connected=True)
        core.apply_reconnect_in_core = True
        applied = core.apply_reconnect(
            connect_snapshot(state_changed=False, fresh_boot=True))
        core.device_mgr.reset_all_caches.assert_called_once()
        core.keeb.reset_overlays_and_usage.assert_called_once()
        self.assertTrue(applied["do_overlay_reset"])
        self.assertFalse(core.needs_overlay_reset)

    def test_a_late_fresh_boot_asks_the_gui_to_clear_the_pool(self):
        core = make_core(connected=True)
        applied = core.apply_reconnect(
            connect_snapshot(state_changed=False, fresh_boot=True))
        self.assertTrue(applied["do_overlay_reset"])
        core.keeb.reset_overlays_and_usage.assert_not_called()

    def test_a_keyboard_boot_arms_the_crash_record_read(self):
        core = make_core(connected=True)
        core.apply_reconnect(connect_snapshot(state_changed=False, fresh_boot=True))
        self.assertEqual(sorted({w for _, w in core._crash_checks}), [0, 1])

    def test_a_connect_without_a_keyboard_boot_does_not_read_crash_records(self):
        # A record stays fresh for the whole keyboard boot, so a host restart or a
        # resume would re-alert an old crash. Only the boot marker arms the read.
        core = make_core()
        core.apply_reconnect(connect_snapshot(state_changed=True, fresh_boot=False))
        self.assertEqual(core._crash_checks, [])

    def test_old_firmware_does_not_arm_the_crash_record_read(self):
        core = make_core(connected=True)
        core.keeb.supports.side_effect = lambda f: f != "crash_record"
        core.apply_reconnect(connect_snapshot(state_changed=False, fresh_boot=True))
        self.assertEqual(core._crash_checks, [])

    def test_a_flash_that_changes_protocol_is_noticed_without_a_disconnect(self):
        """The reported bug: flash new firmware from the host app and the app keeps
        treating the keyboard as the OLD protocol until it is restarted.

        A firmware apply reboots the keyboard INSIDE the flash's own suspend/long-job
        window, so the reconnect probe never observes a disconnect -- connected
        before, connected after, `state_changed` False. Everything derived from the
        protocol (capabilities, the newer-firmware decision, the editor's feature
        gates) was therefore computed from the firmware that had just been replaced.

        `fresh_boot` is the signal that distinguishes this from steady state, and the
        firmware sets it on every boot precisely because a reboot can be too fast for
        the host to see.
        """
        core = make_core(connected=True)
        core.keeb.get_protocol_version.return_value = __protocol__ + 1
        applied = core.apply_reconnect(connect_snapshot(
            state_changed=False, fresh_boot=True, kb_proto=__protocol__ + 1))
        self.assertIsNotNone(applied["decision"], "the decision tree never re-ran")
        self.assertTrue(applied["decision"]["newer_fw_pending"],
                        "the newer-firmware prompt never fired for the new protocol")
        self.assertTrue(core.safe_mode)

    def test_a_remembered_policy_is_dropped_when_a_flash_changes_the_protocol(self):
        """The forget-the-remembered-choice block carries the comment "e.g. after a
        firmware flash" -- and used to sit behind a guard a firmware flash could not
        satisfy, so it could never fire for the case it names."""
        core = make_core(connected=True)
        core.keeb.get_protocol_version.return_value = __protocol__ + 1
        core.set_newer_firmware_policy("ignore")
        self.assertEqual(core._newer_fw_policy, "ignore")
        core.apply_reconnect(connect_snapshot(
            state_changed=False, fresh_boot=True, kb_proto=__protocol__ + 2))
        self.assertIsNone(core._newer_fw_policy, "stale choice reused for new firmware")

    def test_steady_state_still_short_circuits(self):
        """No fresh boot, no state change -> the decision must NOT re-run. This is
        what keeps the ~1 s probe free in steady state."""
        core = make_core(connected=True)
        applied = core.apply_reconnect(
            connect_snapshot(state_changed=False, fresh_boot=False))
        self.assertIsNone(applied["decision"])
        core.device_mgr.reset_all_caches.assert_not_called()

    def test_headless_handler_none_does_not_crash_post_connect(self):
        core = make_core()
        core.overlay_handler = None
        applied = core.apply_reconnect(connect_snapshot())
        self.assertTrue(core.connected)
        self.assertTrue(applied["do_overlay_reset"])

    def test_reconnect_periodic_auto_applies_in_core_when_flagged(self):
        # Headless: the periodic applies its own snapshot (no GUI to do it).
        core = make_core(connected=True)
        core.apply_reconnect_in_core = True
        disconnect = connect_snapshot(
            connected_now=False, device_present=False, lang="",
            version_ok=False, version_msg="gone",
            kb_version=None, kb_proto=None, kb_sw_version=None,
            name=None, hw_version=None, lang_list=None, current_lang=None)
        core._reconnect_probe = lambda cancel: disconnect
        events = []
        core.subscribe(lambda n, p: events.append(n))
        core._reconnect_periodic(cancel=None)
        # Applied in-core: state settled AND a reconnect event still emitted.
        self.assertFalse(core.connected)
        self.assertFalse(core.device_present)
        self.assertIn("status_changed", events)
        self.assertIn("reconnect", events)

    def test_reconnect_periodic_does_not_apply_when_flag_off(self):
        # GUI default: the periodic only emits; the client applies.
        core = make_core(connected=True)
        self.assertFalse(core.apply_reconnect_in_core)
        core._reconnect_probe = lambda cancel: connect_snapshot(
            connected_now=False, device_present=False, lang="",
            version_ok=False, version_msg="gone", kb_version=None, kb_proto=None,
            kb_sw_version=None, name=None, hw_version=None,
            lang_list=None, current_lang=None)
        events = []
        core.subscribe(lambda n, p: events.append(n))
        core._reconnect_periodic(cancel=None)
        self.assertEqual(events, ["reconnect"])     # no in-core status_changed
        self.assertTrue(core.connected)             # unchanged — GUI applies


class TestProbeOverlayCooldown(unittest.TestCase):
    """The probe skips the keyboard's post-send deaf window (no ID query)."""

    def test_probe_skipped_during_overlay_cooldown(self):
        core = make_core(connected=True)
        core.last_applied_connected = True
        core._last_overlay_activity = time.monotonic()      # just sent overlays
        self.assertIsNone(core._reconnect_probe(cancel=None))
        core.keeb.connect.assert_not_called()               # no ID query issued

    def test_probe_runs_after_overlay_cooldown(self):
        core = make_core(connected=True)
        core.last_applied_connected = True
        core._last_overlay_activity = time.monotonic() - 5.0  # window lapsed
        core.keeb.hid = None                                  # skip the drain step
        core.keeb.connect.return_value = False
        core._reconnect_probe(cancel=None)
        core.keeb.connect.assert_called_once()                # probe ran, not skipped

    def test_probe_runs_when_disconnected_even_if_recent_activity(self):
        # Defensive: while disconnected the probe must always run so reconnect
        # isn't delayed, regardless of a stale overlay-activity timestamp.
        core = make_core(connected=False)
        core.last_applied_connected = False
        core._last_overlay_activity = time.monotonic()
        core.keeb.hid = None
        core.keeb.connect.return_value = False
        core._reconnect_probe(cancel=None)
        core.keeb.connect.assert_called_once()


if __name__ == '__main__':
    unittest.main()
