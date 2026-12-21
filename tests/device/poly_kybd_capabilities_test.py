"""The per-feature protocol capability model and the version-dependent
plain-overlay header encoding.

Each feature is gated by FEATURE_MIN_PROTOCOL; the plain-overlay upload
(wire format changed at protocol 11) is encoded for the device's protocol.
"""
import unittest
from unittest.mock import MagicMock

from polyhost.device.poly_kybd import (
    PolyKybd, protocol_supports, FEATURE_MIN_PROTOCOL, MIN_SUPPORTED_PROTOCOL,
    OVERLAY_PACKED_HEADER_MIN_PROTOCOL, GLYPH_SIZE_MIN_PROTOCOL,
    MACRO_MIN_PROTOCOL, UNICODE_MODE_VOLATILE_MIN_PROTOCOL,
    IDLE_TIMEOUT_MIN_PROTOCOL, PRC_OVERLAY_MIN_PROTOCOL, HW_ID_MIN_PROTOCOL,
    TURN_OFF_MIN_PROTOCOL,
)
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.command_ids import HidId, Cmd, GlyphScript, GlyphSize, IdleTimeout, TurnOffTime
from polyhost.device.keys import Modifier, LEGACY_MAX_MODIFIER_VALUE
from polyhost.input.unicode_input import InputMethod
from polyhost.settings import PolySettings


class _Overlay:
    """Minimal stand-in for the object send_overlay_for_keycode consumes."""
    def __init__(self, all_bytes):
        self.all_bytes = all_bytes


class TestProtocolSupports(unittest.TestCase):
    def test_min_supported_is_the_packed_lang_list_floor(self):
        self.assertEqual(MIN_SUPPORTED_PROTOCOL, FEATURE_MIN_PROTOCOL["packed_lang_list"])

    def test_none_protocol_supports_nothing_gated(self):
        for feature in FEATURE_MIN_PROTOCOL:
            self.assertFalse(protocol_supports(None, feature))

    def test_threshold_is_inclusive(self):
        for feature, minp in FEATURE_MIN_PROTOCOL.items():
            self.assertTrue(protocol_supports(minp, feature), feature)
            self.assertFalse(protocol_supports(minp - 1, feature), feature)

    def test_high_protocol_supports_everything(self):
        highest = max(FEATURE_MIN_PROTOCOL.values())
        for feature in FEATURE_MIN_PROTOCOL:
            self.assertTrue(protocol_supports(highest, feature))


class TestCapabilities(unittest.TestCase):
    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def test_supports_matches_table(self):
        keeb = self._keeb(9)  # glyph_script threshold
        self.assertTrue(keeb.supports("glyph_script"))
        self.assertTrue(keeb.supports("os"))          # 7 <= 9
        self.assertFalse(keeb.supports("overlay_packed_header"))  # 11 > 9

    def test_capabilities_is_cached_only_no_io(self):
        keeb = self._keeb(4)
        caps = keeb.capabilities()
        # No device query was triggered (protocol was already known).
        keeb.hid.send_and_read_validate.assert_not_called()
        self.assertEqual(set(caps), set(FEATURE_MIN_PROTOCOL))
        self.assertTrue(caps["idle_style"])      # 4 <= 4
        self.assertFalse(caps["os"])             # 7 > 4

    def test_supports_lazily_queries_when_protocol_unknown(self):
        keeb = self._keeb(None)
        # query_version_info populates protocol_version from a GET_ID reply.
        keeb.query_version_info = MagicMock(
            side_effect=lambda: setattr(keeb, "protocol_version", 11) or (True, "x"))
        self.assertTrue(keeb.supports("overlay_packed_header"))
        keeb.query_version_info.assert_called_once()


class TestOverlayHeaderEncoding(unittest.TestCase):
    """The plain-overlay header must match the DEVICE's protocol.

    Protocol 11+: [id, cmd, keycode, (segment<<4)|modifier] + 60 data = 64 bytes.
    Pre-v11:      [id, cmd, keycode, modifier, segment]      + 60 data = 65 bytes.
    """
    KEYCODE = 0x04
    MOD = Modifier.SHIFT

    def _capture(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        keeb.hid.send_multiple.return_value = (True, b"")
        # 360 non-zero bytes so no segment is skipped as empty -> all 6 sent.
        data = bytes(((i % 250) + 1) for i in range(360))
        mapping = {self.KEYCODE: _Overlay(data)}
        sent = keeb.send_overlay_for_keycode(self.KEYCODE, self.MOD, mapping)
        self.assertEqual(sent, keeb.device_settings.OVERLAY_PLAIN_DATA_REPORT_COUNT)
        return [c.args[0] for c in keeb.hid.send_multiple.call_args_list]

    def test_packed_header_at_protocol_11(self):
        reports = self._capture(OVERLAY_PACKED_HEADER_MIN_PROTOCOL)
        for msg_num, rep in enumerate(reports):
            self.assertEqual(rep[0], HidId.ID_POLYKYBD.value)
            self.assertEqual(rep[1], Cmd.SEND_OVERLAY.value)
            self.assertEqual(rep[2], self.KEYCODE)
            # One packed header byte: (segment << 4) | modifier.
            self.assertEqual(rep[3], (msg_num << 4) | self.MOD.value)
            self.assertEqual(len(rep), 64)  # 4-byte header + 60 data

    def test_separate_header_pre_protocol_11(self):
        reports = self._capture(OVERLAY_PACKED_HEADER_MIN_PROTOCOL - 1)
        for msg_num, rep in enumerate(reports):
            self.assertEqual(rep[2], self.KEYCODE)
            # Two separate header bytes: modifier, then segment index.
            self.assertEqual(rep[3], self.MOD.value)
            self.assertEqual(rep[4], msg_num)
            self.assertEqual(len(rep), 65)  # 5-byte header + 60 data (pre-v11 form)

    def test_unknown_protocol_uses_pre_v11_form(self):
        # protocol_version None (pre-protocol firmware) -> the pre-v11 header.
        reports = self._capture(None)
        self.assertEqual(reports[0][3], self.MOD.value)
        self.assertEqual(reports[0][4], 0)



class TestIdleTimeoutGate(unittest.TestCase):
    """The idle-timeout command (cmd 40, v18+).

    ⚠️ A closed range, like glyph size: an unknown timeout is NACKed, because it
    would persist as a different duration (see the IdleTimeout docstring).
    """

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def test_feature_threshold(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["idle_timeout"], IDLE_TIMEOUT_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(IDLE_TIMEOUT_MIN_PROTOCOL - 1, "idle_timeout"))
        self.assertTrue(protocol_supports(IDLE_TIMEOUT_MIN_PROTOCOL, "idle_timeout"))

    def test_old_firmware_refuses_without_touching_the_device(self):
        """The gate must fail BEFORE any I/O. A board below v18 has no cmd 40 at
        all — the delay is its compile-time 2 minutes — so the menu greys out
        instead of the command NACKing at runtime."""
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL - 1)
        ok, msg = keeb.set_idle_timeout(IdleTimeout.SEC_30)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()
        ok, value = keeb.get_idle_timeout()
        self.assertFalse(ok)
        self.assertEqual(value, (0, 0))
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_set_sends_the_enum_value_on_cmd_40(self):
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x28.")
        ok, _ = keeb.set_idle_timeout(IdleTimeout.SEC_45)
        self.assertTrue(ok)
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(report[1], Cmd.IDLE_TIMEOUT.value)
        self.assertEqual(report[2], IdleTimeout.SEC_45.value)

    def test_set_refuses_a_preset_the_enum_does_not_carry(self):
        """The range is CLOSED, so an unknown preset is refused HERE — before any
        I/O. Sending it would be answered with a NACK the prefix check cannot see,
        and the reply would read as success."""
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        for bad in (99, -1, len(IdleTimeout), "2min"):
            with self.subTest(value=bad):
                ok, msg = keeb.set_idle_timeout(bad)
                self.assertFalse(ok)
                self.assertIn("preset", msg)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_set_reports_a_nack_as_failure_not_success(self):
        """`expect()` matches only the two `P<cmd>` bytes, which a NACK carries
        too — so send_and_read_validate's own True says nothing about the verdict.
        The ACK marker at reply[2] is what decides."""
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("!")]))
        ok, _ = keeb.set_idle_timeout(IdleTimeout.SEC_45)
        self.assertFalse(ok)

    def test_get_queries_with_0xff_and_reads_preset_plus_seconds(self):
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."),
                         IdleTimeout.MIN_5.value, 300 & 0xFF, 300 >> 8]))
        ok, value = keeb.get_idle_timeout()
        self.assertTrue(ok)
        self.assertEqual(value, (IdleTimeout.MIN_5.value, 300))
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(report[2], 0xFF)

    def test_seconds_are_little_endian_over_255(self):
        """300 does not fit in a byte, so the two-byte order is load-bearing:
        read big-endian, 5 minutes would come back as 11 seconds."""
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."), 5, 0x2C, 0x01]))
        ok, (preset, seconds) = keeb.get_idle_timeout()
        self.assertTrue(ok)
        self.assertEqual(seconds, 300)

    def test_a_nacked_reply_is_not_read_as_a_timeout(self):
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("!"), 7, 0, 0]))
        ok, value = keeb.get_idle_timeout()
        self.assertFalse(ok)
        self.assertEqual(value, (0, 0))

    def test_a_truncated_reply_is_refused_rather_than_half_read(self):
        """The seconds live at data[4..5]; a reply that stops at data[3] would
        otherwise IndexError or, worse, be read as a zero-second timeout."""
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."), 3]))
        ok, value = keeb.get_idle_timeout()
        self.assertFalse(ok)
        self.assertEqual(value, (0, 0))

    def test_a_device_error_is_swallowed_and_logged_not_raised(self):
        """Callers are UI refreshes that treat (False, ...) as "say nothing", and the
        device can vanish mid-call, so this must not raise, nor may its debug log."""
        keeb = self._keeb(IDLE_TIMEOUT_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.side_effect = OSError("device went away")
        keeb.log = MagicMock()
        ok, value = keeb.get_idle_timeout()
        self.assertFalse(ok)
        self.assertEqual(value, (0, 0))
        keeb.log.debug.assert_called_once()

    def test_command_id_and_enum_match_the_firmware(self):
        self.assertEqual(Cmd.IDLE_TIMEOUT.value, 40)
        # poly_idle_timeout in the firmware's base/idle_timeout.h — append-only.
        self.assertEqual([(t.name, t.value) for t in IdleTimeout],
                         [("SEC_15", 0), ("SEC_30", 1), ("SEC_45", 2),
                          ("MIN_1", 3), ("MIN_2", 4), ("MIN_5", 5)])
        self.assertEqual([t.seconds for t in IdleTimeout], [15, 30, 45, 60, 120, 300])

    def test_the_default_preset_is_the_firmwares_old_constant(self):
        """MIN_2 is FADE_OUT_TIME, which was 120000 ms on every board ever shipped.
        If this stops matching, a firmware update silently changes the idle
        behaviour of every keyboard in the field."""
        self.assertEqual(IdleTimeout.MIN_2.seconds, 120)

    def test_an_unknown_preset_is_labelled_from_the_keyboards_seconds(self):
        """Why cmd 40 replies with a duration at all: a firmware NEWER than this
        host can carry a preset it has no name for, and the menu should read
        '10 min', not 'preset 6'."""
        self.assertEqual(IdleTimeout.label_for(6, 600), "10 min")
        self.assertEqual(IdleTimeout.label_for(6, 90), "90 sec")
        # With no seconds to go on there is nothing to name it with.
        self.assertEqual(IdleTimeout.label_for(6), "preset 6")


class TestTurnOffGate(unittest.TestCase):
    """The display turn-off (cmd 40 with 0x80 + preset / 0xFE) and "turn off now"
    (cmd 15 value 2), both v44. A closed range like the idle timeout. Cmd 15 itself is
    ancient: the gate is on value 2 only, so set_idle() still works below v44."""

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def test_feature_threshold(self):
        self.assertEqual(TURN_OFF_MIN_PROTOCOL, 44)
        self.assertEqual(FEATURE_MIN_PROTOCOL["turn_off"], TURN_OFF_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(TURN_OFF_MIN_PROTOCOL - 1, "turn_off"))
        self.assertTrue(protocol_supports(TURN_OFF_MIN_PROTOCOL, "turn_off"))

    def test_old_firmware_refuses_all_three_without_touching_the_device(self):
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL - 1)
        ok, msg = keeb.set_turn_off(TurnOffTime.MIN_5)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        ok, msg = keeb.turn_off_now()
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        # None, not (0, 0): "no such setting" is not a failed read.
        self.assertEqual(keeb.get_turn_off(), (False, None))
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_set_idle_still_works_below_the_threshold(self):
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL - 1)
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x0f.")
        ok, _ = keeb.set_idle(False)
        self.assertTrue(ok)
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual((report[1], report[2]), (Cmd.IDLE_STATE.value, 0))

    def test_turn_off_now_reports_a_nack_as_a_refusal(self):
        # v44 firmware NACKs it while a prompt is up or a DOOM game runs.
        from polyhost.device.poly_kybd import TURN_OFF_REFUSED
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_STATE.value, ord("!")]))
        self.assertEqual(keeb.turn_off_now(), (False, TURN_OFF_REFUSED))
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_STATE.value, ord(".")]))
        self.assertTrue(keeb.turn_off_now()[0])

    def test_set_refuses_a_preset_the_enum_does_not_carry(self):
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        for bad in (99, -1, len(TurnOffTime), "20min"):
            with self.subTest(value=bad):
                ok, msg = keeb.set_turn_off(bad)
                self.assertFalse(ok)
                self.assertIn("preset", msg)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_set_reports_a_nack_as_failure(self):
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("!")]))
        ok, _ = keeb.set_turn_off(TurnOffTime.MIN_10)
        self.assertFalse(ok)

    def test_get_reads_preset_plus_little_endian_seconds(self):
        # 3600 s needs both bytes: read big-endian, 60 minutes would be 16 s.
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."),
                         TurnOffTime.MIN_60.value, 3600 & 0xFF, 3600 >> 8, 0xFE]))
        self.assertEqual(keeb.get_turn_off(), (True, (TurnOffTime.MIN_60.value, 3600)))

    def test_a_late_idle_timeout_reply_is_not_a_turn_off(self):
        # Same prefix, ACK and shape; only the echoed request byte differs
        # (CodeRabbit on PolyKybdHost#1181).
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        for echo in (0x00, 0xFF):
            with self.subTest(echo=echo):
                keeb.hid.send_and_read_validate.return_value = (
                    True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."), 4, 120, 0, echo]))
                self.assertEqual(keeb.get_turn_off(), (False, (0, 0)))

    def test_a_late_turn_off_reply_is_not_an_idle_timeout(self):
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."), 2, 0xB0, 0x04, 0xFE]))
        self.assertEqual(keeb.get_idle_timeout(), (False, (0, 0)))

    def test_set_rejects_a_reply_for_another_request(self):
        keeb = self._keeb(TURN_OFF_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."), 1, 30, 0, 0x01]))
        ok, msg = keeb.set_turn_off(TurnOffTime.MIN_10)
        self.assertFalse(ok)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.IDLE_TIMEOUT.value, ord("."), 1, 0x58, 0x02, 0x81]))
        self.assertTrue(keeb.set_turn_off(TurnOffTime.MIN_10)[0])

    def test_labels_and_seconds(self):
        self.assertEqual([t.seconds for t in TurnOffTime], [300, 600, 1200, 1800, 3600])
        self.assertEqual(TurnOffTime.MIN_20.label, "20 min")
        # A preset this host does not know is labelled from the keyboard's seconds.
        self.assertEqual(TurnOffTime.label_for(9, 7200), "120 min")
        self.assertEqual(TurnOffTime.label_for(9), "preset 9")


class TestPrcOverlayGate(unittest.TestCase):
    """PRC overlays (cmd 41) are protocol v19+. There is no menu to grey
    out: below the threshold the send path simply never offers the encoding, which
    tests/device/poly_kybd_cmd_test.py TestSendOverlaysPrc checks on the wire."""

    def test_threshold(self):
        self.assertEqual(PRC_OVERLAY_MIN_PROTOCOL, 19)
        self.assertEqual(FEATURE_MIN_PROTOCOL["prc_overlay"], PRC_OVERLAY_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(PRC_OVERLAY_MIN_PROTOCOL - 1, "prc_overlay"))
        self.assertTrue(protocol_supports(PRC_OVERLAY_MIN_PROTOCOL, "prc_overlay"))

    def test_command_id_and_report_header(self):
        self.assertEqual(Cmd.SEND_PRC_OVERLAY.value, 41)
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.hid = MagicMock()
        keeb.hid.send_multiple.return_value = (True, "")
        self.assertTrue(keeb._send_prc_report(b"\x04\x01\x02"))
        report = keeb.hid.send_multiple.call_args.args[0]
        self.assertEqual(bytes(report[:5]), bytes([HidId.ID_POLYKYBD.value, 41, 0x04, 0x01, 0x02]))

    def test_host_knows_the_protocol(self):
        from polyhost._version import __protocol__
        self.assertGreaterEqual(__protocol__, PRC_OVERLAY_MIN_PROTOCOL)




class TestGuiComboModifierGate(unittest.TestCase):
    """GUI combines with other modifiers only from protocol 12; below that the
    firmware folds GUI+x onto bare GUI and its index space stops at 90*9."""

    def test_feature_threshold(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["gui_combo_modifiers"], 12)
        self.assertFalse(protocol_supports(11, "gui_combo_modifiers"))
        self.assertTrue(protocol_supports(12, "gui_combo_modifiers"))

    def test_modifier_value_is_the_folded_bitmask(self):
        """The variant IS the modifier bitmask — bit0 Ctrl, 1 Shift, 2 Alt, 3 GUI."""
        self.assertEqual(Modifier.GUI_KEY.value, 0b1000)
        self.assertEqual(Modifier.GUI_SHIFT.value, 0b1010)
        self.assertEqual(Modifier.GUI_CTRL_ALT_SHIFT.value, 0b1111)
        self.assertEqual([m.value for m in Modifier], list(range(16)))

    def test_legacy_ceiling_is_the_bare_gui_variant(self):
        self.assertEqual(LEGACY_MAX_MODIFIER_VALUE, Modifier.GUI_KEY.value)


class TestUnicodeModeVolatile(unittest.TestCase):
    """The VOLATILE flag on cmd 20 (protocol v17+): apply the mode in RAM only.

    Gated because older firmware ignores data[3] and would store the mode in
    EEPROM.
    """

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        keeb.hid.send_and_read_validate.return_value = (True, "ok")
        return keeb

    def test_feature_threshold(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["unicode_mode_volatile"],
                         UNICODE_MODE_VOLATILE_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(UNICODE_MODE_VOLATILE_MIN_PROTOCOL - 1,
                                           "unicode_mode_volatile"))
        self.assertTrue(protocol_supports(UNICODE_MODE_VOLATILE_MIN_PROTOCOL,
                                          "unicode_mode_volatile"))

    def test_a_volatile_set_is_REFUSED_on_older_firmware(self):
        keeb = self._keeb(UNICODE_MODE_VOLATILE_MIN_PROTOCOL - 1)
        ok, msg = keeb.set_unicode_mode(InputMethod.Windows, persist=False)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_a_PERSISTING_set_still_works_on_older_firmware(self):
        """The gate is on the flag, not on the command — cmd 20 itself is ancient."""
        keeb = self._keeb(UNICODE_MODE_VOLATILE_MIN_PROTOCOL - 1)
        ok, _ = keeb.set_unicode_mode(InputMethod.Windows)
        self.assertTrue(ok)
        payload = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(payload[3], 0)

    def test_the_flag_byte_is_sent_when_supported(self):
        keeb = self._keeb(UNICODE_MODE_VOLATILE_MIN_PROTOCOL)
        ok, _ = keeb.set_unicode_mode(InputMethod.Windows, persist=False)
        self.assertTrue(ok)
        payload = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(payload[3], 1)


class TestMacCompose(unittest.TestCase):
    """Cmd 20 value 6, MacCompose (protocol v38+): F20 instead of Option.

    Older firmware NACKs value 6, so the host refuses it below v38 instead of
    sending a report that fails at runtime. The other values are not gated."""

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        keeb.hid.send_and_read_validate.return_value = (True, "ok")
        return keeb

    def test_feature_threshold(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["mac_compose"], 38)
        self.assertFalse(protocol_supports(37, "mac_compose"))
        self.assertTrue(protocol_supports(38, "mac_compose"))

    def test_mac_compose_is_REFUSED_on_older_firmware(self):
        keeb = self._keeb(37)
        ok, msg = keeb.set_unicode_mode(InputMethod.MacCompose)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_plain_mac_still_works_on_older_firmware(self):
        keeb = self._keeb(37)
        ok, _ = keeb.set_unicode_mode(InputMethod.Mac)
        self.assertTrue(ok)
        self.assertEqual(keeb.hid.send_and_read_validate.call_args.args[0][2], 1)

    def test_mac_compose_sends_value_6(self):
        keeb = self._keeb(38)
        ok, _ = keeb.set_unicode_mode(InputMethod.MacCompose)
        self.assertTrue(ok)
        self.assertEqual(keeb.hid.send_and_read_validate.call_args.args[0][2], 6)


class TestGlyphSize(unittest.TestCase):
    """Keycap legend size (cmd 34, protocol v13+).

    The size range is closed (the firmware NACKs an unknown tier); the script
    range is open (an unknown index falls back to the normal legend).
    """

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def test_feature_threshold(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["glyph_size"], GLYPH_SIZE_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(GLYPH_SIZE_MIN_PROTOCOL - 1, "glyph_size"))
        self.assertTrue(protocol_supports(GLYPH_SIZE_MIN_PROTOCOL, "glyph_size"))

    def test_old_firmware_refuses_without_touching_the_device(self):
        """The gate must fail BEFORE any I/O — an ungated command would connect
        and then NACK at runtime, which is the failure the range-connect model
        exists to prevent."""
        keeb = self._keeb(GLYPH_SIZE_MIN_PROTOCOL - 1)
        ok, msg = keeb.set_glyph_size(GlyphSize.LARGE)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()
        ok, value = keeb.get_glyph_size()
        self.assertFalse(ok)
        self.assertEqual(value, 0)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_set_sends_the_enum_value_on_cmd_34(self):
        keeb = self._keeb(GLYPH_SIZE_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x22.")
        ok, _ = keeb.set_glyph_size(GlyphSize.MEDIUM)
        self.assertTrue(ok)
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(report[1], Cmd.GLYPH_SIZE.value)
        self.assertEqual(report[2], GlyphSize.MEDIUM.value)

    def test_a_nack_on_set_is_a_failure(self):
        # expect() matches the NACK's "P<cmd>" prefix too; the verdict is reply[2].
        keeb = self._keeb(GLYPH_SIZE_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x22!")
        ok, msg = keeb.set_glyph_size(GlyphSize.MEDIUM)
        self.assertFalse(ok)
        self.assertIn("refused", msg)

    def test_get_queries_with_the_0xff_sentinel_and_reads_data3(self):
        keeb = self._keeb(GLYPH_SIZE_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.GLYPH_SIZE.value, ord("."), GlyphSize.LARGE.value]))
        ok, value = keeb.get_glyph_size()
        self.assertTrue(ok)
        self.assertEqual(value, GlyphSize.LARGE.value)
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(report[2], 0xFF)

    def test_a_nacked_reply_is_not_read_as_a_size(self):
        """The firmware answers 'P\x22!' for a value it does not know. Reading
        data[3] regardless would hand back whatever byte followed the NACK."""
        keeb = self._keeb(GLYPH_SIZE_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.GLYPH_SIZE.value, ord("!"), 7]))
        ok, value = keeb.get_glyph_size()
        self.assertFalse(ok)
        self.assertEqual(value, 0)

    def test_command_id_and_enum_match_the_firmware(self):
        self.assertEqual(Cmd.GLYPH_SIZE.value, 34)
        # poly_glyph_size in the firmware's state.h — append-only, never reordered.
        self.assertEqual([(s.name, s.value) for s in GlyphSize],
                         [("SMALL", 0), ("MEDIUM", 1), ("LARGE", 2)])

    def test_size_is_a_closed_range_unlike_the_script(self):
        """Documented contrast, pinned so a future 'make it open like the script'
        change has to confront it: GlyphScript is open-ended by design, GlyphSize
        is not, and SMALL/STANDARD are both 0 so neither ever needs a migration."""
        self.assertEqual(GlyphSize.SMALL.value, 0)
        self.assertEqual(GlyphScript.STANDARD.value, 0)
        self.assertEqual(max(s.value for s in GlyphSize), 2)


class MacroCapabilityTest(unittest.TestCase):
    """Macros: cmds 36/37/38 behind one ``supports("macros")`` gate (v15+), so the
    editor never shows data it cannot fetch."""

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def test_feature_threshold(self):
        self.assertEqual(FEATURE_MIN_PROTOCOL["macros"], MACRO_MIN_PROTOCOL)
        self.assertFalse(protocol_supports(MACRO_MIN_PROTOCOL - 1, "macros"))
        self.assertTrue(protocol_supports(MACRO_MIN_PROTOCOL, "macros"))

    def test_every_macro_command_refuses_without_touching_the_device(self):
        """The gate must fail BEFORE any I/O, on all three commands. Gating only the
        writer would let the editor load a list from a keyboard that cannot save it."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL - 1)
        for call in (lambda: keeb.get_macro_info(),
                     lambda: keeb.read_macro_buffer(64),
                     lambda: keeb.write_macro_buffer(b"\0"),
                     lambda: keeb.get_macro_look(0),
                     lambda: keeb.set_macro_look(0, "x")):
            with self.subTest(call=call):
                ok, msg = call()
                self.assertFalse(ok)
                self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_info_decodes_the_header(self):
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        # count, label stride, capacity LE, used LE, style count
        keeb.hid.send_and_read_validate.return_value = (True, bytes(
            [ord("P"), Cmd.MACRO_INFO.value, ord("."), 16, 12, 0xDB, 0x08, 0x2A, 0x01, 3]))
        ok, info = keeb.get_macro_info()
        self.assertTrue(ok)
        self.assertEqual(info, {"count": 16, "label_len": 12,
                                "capacity": 2267, "used": 298, "styles": 3})

    def test_a_firmware_without_the_style_byte_reports_one_style(self):
        """The byte was appended after the macro commands shipped, so a reply that
        stops at `used` is a real firmware -- and it draws exactly the index style.
        Reporting 0 would make a host menu offer nothing at all."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, bytes(
            [ord("P"), Cmd.MACRO_INFO.value, ord("."), 16, 12, 0xDB, 0x08, 0x2A, 0x01]))
        ok, info = keeb.get_macro_info()
        self.assertTrue(ok)
        self.assertEqual(info["styles"], 1)

    def test_a_short_reply_is_not_read_as_a_header(self):
        """Reading past a truncated reply would hand back a capacity of whatever
        followed it -- and the editor sizes its storage bar from that number."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.MACRO_INFO.value, ord("."), 16]))
        ok, _ = keeb.get_macro_info()
        self.assertFalse(ok)

    def test_a_nacked_reply_is_not_read_as_a_header(self):
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, bytes(
            [ord("P"), Cmd.MACRO_INFO.value, ord("!"), 9, 9, 9, 9, 9, 9]))
        ok, _ = keeb.get_macro_info()
        self.assertFalse(ok)

    def _look_reply(self, label=b"caf ", style=0, icon=0):
        return (True, bytes([ord("P"), Cmd.MACRO_LABEL.value, ord("."), len(label), style])
                + icon.to_bytes(4, "little") + label)

    def test_label_set_drops_what_the_face_cannot_draw(self):
        """The _Nano_ face is 0x20..0x7E. Sending a character it cannot draw would
        make the keycap show less than the user typed, which reads as a bug."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = self._look_reply()
        ok, _ = keeb.set_macro_look(0, "caf\u00e9 \u2764")
        self.assertTrue(ok)
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(bytes(report[keeb.MACRO_LOOK_HEADER:]), b"caf ")
        self.assertEqual(report[3], 4)   # the length must match what was sent

    def test_the_look_travels_as_one_write(self):
        """Caption, style and icon share a single exchange, so a keycap can never be
        left composing a caption with a style from a different moment."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = self._look_reply(
            b"mail", style=1, icon=0x1F4E7)
        ok, look = keeb.set_macro_look(0, "mail", 1, 0x1F4E7)
        self.assertTrue(ok)
        self.assertEqual(look, {"label": "mail", "style": 1, "icon": 0x1F4E7})
        report = keeb.hid.send_and_read_validate.call_args.args[0]
        self.assertEqual(report[4], 1)
        self.assertEqual(int.from_bytes(bytes(report[5:9]), "little"), 0x1F4E7)

    def test_an_icon_past_the_bmp_survives_the_round_trip(self):
        """The interesting glyphs are emoji at 0x1F300+, so a 16-bit field would have
        silently truncated exactly the codepoints this feature exists for."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = self._look_reply(
            b"x", style=1, icon=0x1F680)
        ok, look = keeb.set_macro_look(0, "x", 1, 0x1F680)
        self.assertTrue(ok)
        self.assertEqual(look["icon"], 0x1F680)

    def test_body_read_walks_the_buffer_in_windows(self):
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        chunk = keeb.MACRO_BODY_CHUNK

        def reply(cmd, *_a, **_k):
            want = cmd[5]
            return True, bytes([ord("P"), Cmd.MACRO_BODY.value, ord("."), want, 0, 0]) + bytes(want)

        keeb.hid.send_and_read_validate.side_effect = reply
        ok, data = keeb.read_macro_buffer(chunk + 5)
        self.assertTrue(ok)
        self.assertEqual(len(data), chunk + 5)
        # Two reports: a full window then the remainder, with the offset advancing.
        offsets = [c.args[0][3] | (c.args[0][4] << 8)
                   for c in keeb.hid.send_and_read_validate.call_args_list]
        self.assertEqual(offsets, [0, chunk])

    def test_a_read_that_returns_nothing_stops_rather_than_spinning(self):
        """A zero-length window would leave the offset where it was, so a naive loop
        would re-request it forever."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.MACRO_BODY.value, ord("."), 0, 0, 0]))
        ok, msg = keeb.read_macro_buffer(128)
        self.assertFalse(ok)
        self.assertIn("nothing", msg)

    def test_a_write_raises_an_in_progress_marker_first(self):
        """An interrupted upload must leave the buffer unplayable.

        join_buffer() zero-fills, so the firmware's trailing-NUL guard never fires;
        the host writes a non-zero marker at the end first, and the final window
        clears it.
        """
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (
            True, bytes([ord("P"), Cmd.MACRO_BODY.value, ord(".")]))
        data = bytes(range(1, 200)) + b"\0"
        ok, _ = keeb.write_macro_buffer(data)
        self.assertTrue(ok)

        sent = [c.args[0] for c in keeb.hid.send_and_read_validate.call_args_list]
        last = len(data) - 1

        first = sent[0]
        self.assertEqual(first[3] | (first[4] << 8), last, "marker not at the end")
        self.assertEqual(first[5], 1)
        self.assertNotEqual(first[6], 0, "the marker must be non-zero to arm the guard")

        # ...and the streaming that follows starts at 0 and ends by writing the real
        # trailing NUL over the marker.
        self.assertEqual(sent[1][3] | (sent[1][4] << 8), 0)
        final = sent[-1]
        off, n = final[3] | (final[4] << 8), final[5]
        self.assertEqual(off + n, len(data), "the last window must reach the end")
        self.assertEqual(final[6:6 + n][-1], 0, "the last byte written must be NUL")

    def test_a_refused_marker_aborts_before_any_data_is_written(self):
        """Failing closed matters more than failing late: if the guard cannot be armed
        we must not go on to overwrite macros that are currently intact."""
        keeb = self._keeb(MACRO_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x25!")
        ok, msg = keeb.write_macro_buffer(bytes(100))
        self.assertFalse(ok)
        self.assertIn("mark", msg)
        self.assertEqual(keeb.hid.send_and_read_validate.call_count, 1)

    def test_command_ids_match_the_firmware(self):
        # Pinned because a command-id collision reads a plausible reply from another
        # feature instead of failing (cmd 35 went to GET_LAYER_NAMES).
        self.assertEqual(Cmd.GET_LAYER_NAMES.value, 35)
        self.assertEqual(Cmd.MACRO_INFO.value, 36)
        self.assertEqual(Cmd.MACRO_BODY.value, 37)
        self.assertEqual(Cmd.MACRO_LABEL.value, 38)



class TestHwIds(unittest.TestCase):
    """Cmd 50 (v37): the flash unique IDs of both halves."""

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def _reply(self, flags, own=bytes(range(1, 9)), other=bytes(range(9, 17)), ack="."):
        return bytes([ord("P"), Cmd.HW_ID.value, ord(ack), flags]) + own + other + bytes(44)

    def test_feature_threshold_and_command_id(self):
        self.assertEqual(HW_ID_MIN_PROTOCOL, 37)
        self.assertEqual(FEATURE_MIN_PROTOCOL["hw_id"], HW_ID_MIN_PROTOCOL)
        self.assertEqual(Cmd.HW_ID.value, 50)

    def test_old_firmware_refuses_without_touching_the_device(self):
        keeb = self._keeb(HW_ID_MIN_PROTOCOL - 1)
        ok, msg = keeb.get_hw_ids()
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        keeb.hid.send_and_read_validate.assert_not_called()
        self.assertIsNone(keeb.hw_ids)

    def test_both_halves_decode_and_are_cached(self):
        keeb = self._keeb(HW_ID_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, self._reply(0x03))
        ok, ids = keeb.get_hw_ids()
        self.assertTrue(ok)
        self.assertEqual(ids, {"own": "0102030405060708", "other": "090a0b0c0d0e0f10"})
        self.assertEqual(keeb.hw_ids, ids)

    def test_a_clear_flag_bit_is_none_not_zeros(self):
        keeb = self._keeb(HW_ID_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, self._reply(0x01, other=bytes(8)))
        ok, ids = keeb.get_hw_ids()
        self.assertTrue(ok)
        self.assertEqual(ids, {"own": "0102030405060708", "other": None})

    def test_a_nack_is_a_failure(self):
        keeb = self._keeb(HW_ID_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, self._reply(0x03, ack="!"))
        ok, _ = keeb.get_hw_ids()
        self.assertFalse(ok)
        self.assertIsNone(keeb.hw_ids)

    def test_a_truncated_reply_is_refused(self):
        keeb = self._keeb(HW_ID_MIN_PROTOCOL)
        keeb.hid.send_and_read_validate.return_value = (True, self._reply(0x03)[:12])
        ok, _ = keeb.get_hw_ids()
        self.assertFalse(ok)



class TestRegionalFlagsGate(unittest.TestCase):
    """cmd 54 (protocol v50): the regional flag mask."""

    def _keeb(self, protocol):
        keeb = PolyKybd(DeviceSettings(), PolySettings())
        keeb.protocol_version = protocol
        keeb.hid = MagicMock()
        return keeb

    def test_feature_threshold(self):
        from polyhost.device.poly_kybd import REGIONAL_FLAGS_MIN_PROTOCOL
        self.assertEqual(REGIONAL_FLAGS_MIN_PROTOCOL, 50)
        self.assertFalse(protocol_supports(49, "regional_flags"))
        self.assertTrue(protocol_supports(50, "regional_flags"))

    def test_old_firmware_refuses_without_touching_the_device(self):
        keeb = self._keeb(49)
        ok, msg = keeb.set_regional_mask(1)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        ok, msg = keeb.get_regional_mask()
        self.assertFalse(ok)
        keeb.hid.send_and_read_validate.assert_not_called()

    def test_set_sends_the_mask_little_endian_and_reads_it_back(self):
        keeb = self._keeb(50)
        mask = 0x0102030405060708
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x36." + mask.to_bytes(8, "little"))
        ok, got = keeb.set_regional_mask(mask)
        self.assertTrue(ok)
        self.assertEqual(got, mask)
        sent = keeb.hid.send_and_read_validate.call_args[0][0]
        self.assertEqual(bytes(sent[:11]), bytes([HidId.ID_POLYKYBD.value, 54, 1,
                                                  8, 7, 6, 5, 4, 3, 2, 1]))

    def test_get_sends_op_0(self):
        keeb = self._keeb(50)
        keeb.hid.send_and_read_validate.return_value = (True, b"P\x36." + bytes(8))
        self.assertEqual(keeb.get_regional_mask(), (True, 0))
        sent = keeb.hid.send_and_read_validate.call_args[0][0]
        self.assertEqual(bytes(sent[:3]), bytes([HidId.ID_POLYKYBD.value, 54, 0]))

    def test_a_nack_or_a_short_reply_is_a_failure(self):
        keeb = self._keeb(50)
        for reply in (b"P\x36!" + bytes(8), b"P\x36."):
            keeb.hid.send_and_read_validate.return_value = (True, reply)
            ok, _ = keeb.set_regional_mask(3)
            self.assertFalse(ok)

    def test_a_mask_wider_than_64_bits_is_refused(self):
        keeb = self._keeb(50)
        ok, _ = keeb.set_regional_mask(1 << 64)
        self.assertFalse(ok)
        keeb.hid.send_and_read_validate.assert_not_called()


if __name__ == "__main__":
    unittest.main()

