"""Characterization tests for the PolyKybd command surface.

Each test drives a real PolyKybd through a REAL HidHelper wired to a
FakeHidDevice (see tests/device/fake_hid.py), pinning the exact HID payloads,
reply parsing, error handling, and lock discipline of every command ahead of
the HID worker-thread / command-queue refactoring.

Invariant asserted throughout: after any PolyKybd call returns, the HID lock
must be free — a held lock here means a leaked lock in production.
"""
import types
import unittest
from unittest import mock
from unittest.mock import MagicMock

import numpy as np

from polyhost.device.device_settings import DeviceSettings
from polyhost.device.hid_helper import DisconnectedHid
from polyhost.device.keys import KeyCode, Modifier
from polyhost.device.overlay_cache import OverlayMRUCache
from polyhost.device.overlay_data import OverlayData
from polyhost.device.poly_kybd import (PolyKybd, PRC_OVERLAY_MIN_PROTOCOL, MAPPING_FLAGS_MIN_PROTOCOL,
                                     SPLIT_VBUS_FLAG_MIN_PROTOCOL, GLYPH_PLACEMENT_MIN_PROTOCOL)
from polyhost.device.command_ids import GlyphPlacement, GlyphScript
from polyhost.util import prc_codec
from polyhost._version import __protocol__
from polyhost.input.unicode_input import InputMethod

from tests.device.fake_hid import FakeHidDevice, make_hid_helper, pad, ack, nack

POLY = 0x50  # HidId.ID_POLYKYBD


class StubPolySettings:
    """Minimal stand-in for PolySettings: just the keys PolyKybd reads."""

    def __init__(self, **overrides):
        self.values = {
            "hid_reconnect_retries": 2,
            "max_hid_message_before_delay": 15,
            "delay_time_after_max_hid_messages": 0.3,
        }
        self.values.update(overrides)

    def get(self, key):
        return self.values[key]


def make_keeb(replies=None, auto_ack=False, settings=None):
    keeb = PolyKybd(DeviceSettings(), settings or StubPolySettings())
    device = FakeHidDevice(replies=replies, auto_ack=auto_ack)
    keeb.hid = make_hid_helper(device)
    # Represent a current-firmware device so protocol-gated paths (e.g. the v11
    # packed plain-overlay header) take their modern branch. Version-parse tests
    # call query_version_info(), which overwrites this from the GET_ID reply.
    keeb.protocol_version = __protocol__
    return keeb, device


def _overlay(pattern: str = "dot") -> OverlayData:
    """OverlayData from a synthetic 40x72 image (same patterns as overlay_mock_test)."""
    img = np.zeros((40, 72), dtype=bool)
    if pattern == "dot":
        img[0, 0] = True
    elif pattern == "rect":
        img[5:20, 10:60] = True
    elif pattern == "noisy":
        rng = np.random.default_rng(seed=42)   # incompressible -> plain wins
        img[:] = rng.integers(0, 2, size=(40, 72), dtype=np.uint8).astype(bool)
    return OverlayData(DeviceSettings(), img)


class LockCheckMixin:
    def assert_lock_free(self, keeb):
        self.assertFalse(keeb.hid.lock.locked(), "HID lock leaked by command")


# ---------------------------------------------------------------------------
# Identity / version
# ---------------------------------------------------------------------------

class TestQueryId(unittest.TestCase, LockCheckMixin):

    def test_ack_returns_id_string(self):
        keeb, device = make_keeb(replies=[ack(0x06, b'PolyKybd Split72 0.8.6 P7 HW1')])
        ok, msg = keeb.query_id()
        self.assertTrue(ok)
        self.assertEqual(msg, 'PolyKybd Split72 0.8.6 P7 HW1')
        self.assertFalse(keeb.pop_fresh_boot())
        self.assert_lock_free(keeb)

    def test_request_payload(self):
        keeb, device = make_keeb(replies=[ack(0x06, b'x')])
        keeb.query_id()
        self.assertEqual(device.payloads()[0][:2], bytes([POLY, 0x06]))

    def test_fresh_boot_marker_sets_flag_once(self):
        keeb, device = make_keeb(replies=[pad(b'P\x06*PolyKybd Split72 0.8.6 P7 HW1')])
        ok, msg = keeb.query_id()
        self.assertTrue(ok)
        self.assertTrue(keeb.pop_fresh_boot())
        self.assertFalse(keeb.pop_fresh_boot())  # cleared after pop

    def test_no_reply_returns_false(self):
        keeb, device = make_keeb()
        ok, msg = keeb.query_id()
        self.assertFalse(ok)
        self.assert_lock_free(keeb)

    def test_exception_returns_false(self):
        keeb, device = make_keeb()
        device.write_exception = RuntimeError("USB gone")
        ok, msg = keeb.query_id()
        self.assertFalse(ok)
        self.assertIn("Exception", msg)
        self.assert_lock_free(keeb)


class TestQueryVersionInfo(unittest.TestCase, LockCheckMixin):

    def test_parses_name_version_protocol_hw(self):
        keeb, device = make_keeb(replies=[ack(0x06, b'PolyKybd Split72 0.8.6 P7 HW1')])
        ok, msg = keeb.query_version_info()
        self.assertTrue(ok)
        self.assertEqual(keeb.get_name(), 'PolyKybd Split72')
        self.assertEqual(keeb.get_sw_version(), '0.8.6')
        self.assertEqual(keeb.get_sw_version_number(), [0, 8, 6])
        self.assertEqual(keeb.get_protocol_version(), 7)
        self.assertEqual(keeb.get_hw_version(), '1')
        self.assert_lock_free(keeb)

    def test_old_format_without_protocol(self):
        keeb, device = make_keeb(replies=[ack(0x06, b'PolyKybd Split72 0.7.0 HW1')])
        ok, msg = keeb.query_version_info()
        self.assertTrue(ok)
        self.assertIsNone(keeb.get_protocol_version())
        self.assertEqual(keeb.get_sw_version(), '0.7.0')

    def test_unparseable_version_string_fails(self):
        keeb, device = make_keeb(replies=[ack(0x06, b'garbage')])
        ok, msg = keeb.query_version_info()
        self.assertFalse(ok)
        self.assertIn("update firmware", msg)


# ---------------------------------------------------------------------------
# Language
# ---------------------------------------------------------------------------

class TestLanguageCommands(unittest.TestCase, LockCheckMixin):

    def test_query_current_lang(self):
        keeb, device = make_keeb(replies=[ack(0x07, b'enUS')])
        ok, lang = keeb.query_current_lang()
        self.assertTrue(ok)
        self.assertEqual(lang, 'enUS')
        self.assertEqual(keeb.get_current_lang(), 'enUS')
        self.assert_lock_free(keeb)

    def test_query_current_lang_no_reply(self):
        keeb, device = make_keeb()
        ok, msg = keeb.query_current_lang()
        self.assertFalse(ok)
        self.assert_lock_free(keeb)

    def test_change_language_success(self):
        keeb, device = make_keeb(replies=[ack(0x09, b'deDE')])
        keeb.all_languages = ['enUS', 'deDE']
        ok, lang = keeb.change_language('deDE')
        self.assertTrue(ok)
        self.assertEqual(lang, 'deDE')
        # payload: ID + CHANGE_LANG + ASCII language code
        self.assertEqual(device.payloads()[0][:6], bytes([POLY, 0x09]) + b'deDE')
        self.assert_lock_free(keeb)

    def test_change_language_not_in_list_sends_nothing(self):
        keeb, device = make_keeb()
        keeb.all_languages = ['enUS']
        ok, msg = keeb.change_language('xxXX')
        self.assertFalse(ok)
        self.assertEqual(len(device.writes), 0)

    def test_change_language_nack(self):
        keeb, device = make_keeb(replies=[nack(0x09)])
        keeb.all_languages = ['deDE']
        ok, msg = keeb.change_language('deDE')
        # The NACK reply 'P\x09!' passes the 2-byte prefix validation in the
        # HID layer; change_language must reject it via the ACK marker byte.
        self.assertFalse(ok)
        self.assertIn('deDE', msg)
        self.assert_lock_free(keeb)


# ---------------------------------------------------------------------------
# Simple state commands — exact payload bytes
# ---------------------------------------------------------------------------

class TestSimpleCommandPayloads(unittest.TestCase, LockCheckMixin):
    """Pin the exact bytes each command puts on the wire."""

    def _payload(self, call, *args, **kwargs):
        keeb, device = make_keeb(auto_ack=True)
        ok, _ = getattr(keeb, call)(*args, **kwargs)
        self.assertTrue(ok)
        self.assert_lock_free(keeb)
        return device.payloads()[0]

    def test_enable_overlays(self):
        self.assertEqual(self._payload('enable_overlays')[:3], bytes([POLY, 11, 0x01]))

    def test_disable_overlays(self):
        self.assertEqual(self._payload('disable_overlays')[:3], bytes([POLY, 12, 0x01]))

    def test_reset_overlays(self):
        self.assertEqual(self._payload('reset_overlays')[:3], bytes([POLY, 11, 0x20]))

    def test_reset_overlay_usage(self):
        self.assertEqual(self._payload('reset_overlay_usage')[:3], bytes([POLY, 11, 0x40]))

    def test_set_idle_timeout(self):
        # cmd 40, then the preset index. This is the one test that catches the host
        # and the firmware disagreeing about the wire; the firmware side is
        # keyboards/polykybd/lib/hid/hid_com.c case 40.
        self.assertEqual(self._payload('set_idle_timeout', 2)[:3], bytes([POLY, 40, 0x02]))

    def test_set_turn_off_uses_the_0x80_range_of_cmd_40(self):
        # v44: 0x80 + preset on cmd 40; firmware base/turn_off.h turn_off_wire_is_set().
        # The auto-ACK fake sends no request echo, which set_turn_off() requires,
        # so the bytes are read without asserting success.
        for preset, arg in ((0, 0x80), (4, 0x84)):
            keeb, device = make_keeb(auto_ack=True)
            keeb.set_turn_off(preset)
            self.assert_lock_free(keeb)
            self.assertEqual(device.payloads()[0][:3], bytes([POLY, 40, arg]))

    def test_get_turn_off_queries_with_0xfe(self):
        keeb, device = make_keeb(auto_ack=True)
        keeb.get_turn_off()
        self.assert_lock_free(keeb)
        self.assertEqual(device.payloads()[0][:3], bytes([POLY, 40, 0xFE]))

    def test_turn_off_now_is_cmd_15_value_2(self):
        self.assertEqual(self._payload('turn_off_now')[:3], bytes([POLY, 15, 0x02]))

    def test_set_idle_keeps_values_0_and_1(self):
        # The legacy values of cmd 15 must not move with the new value 2.
        self.assertEqual(self._payload('set_idle', True)[:3], bytes([POLY, 15, 0x01]))
        self.assertEqual(self._payload('set_idle', False)[:3], bytes([POLY, 15, 0x00]))

    def test_get_hw_ids_sends_cmd_50_with_no_payload(self):
        # Firmware hid_com.c hid_cmd_50 reads no request byte.
        keeb, device = make_keeb(auto_ack=True)
        keeb.get_hw_ids()
        payload = device.payloads()[0]
        self.assertEqual(payload, bytes([POLY, 50]) + bytes(len(payload) - 2))

    def test_get_idle_timeout_queries_with_the_sentinel(self):
        keeb, device = make_keeb(auto_ack=True)
        keeb.get_idle_timeout()
        self.assert_lock_free(keeb)
        self.assertEqual(device.payloads()[0][:3], bytes([POLY, 40, 0xFF]))

    def test_reset_overlay_mapping(self):
        self.assertEqual(self._payload('reset_overlay_mapping')[:3], bytes([POLY, 11, 0x80]))

    def test_reset_overlays_and_usage(self):
        self.assertEqual(self._payload('reset_overlays_and_usage')[:3], bytes([POLY, 11, 0x60]))

    def test_reset_overlay_mapping_and_usage(self):
        self.assertEqual(self._payload('reset_overlay_mapping_and_usage')[:3], bytes([POLY, 11, 0xC0]))

    def test_prepare_for_mru_send_combines_mirror_and_resets(self):
        self.assertEqual(self._payload('prepare_for_mru_send')[:3], bytes([POLY, 11, 0xC4]))

    def test_set_all_overlay_usage(self):
        self.assertEqual(self._payload('set_all_overlay_usage')[:3], bytes([POLY, 11, 0x02]))

    def test_mirror_overlays_on(self):
        self.assertEqual(self._payload('set_mirror_overlays', True)[:3], bytes([POLY, 11, 0x04]))

    def test_mirror_overlays_off(self):
        self.assertEqual(self._payload('set_mirror_overlays', False)[:3], bytes([POLY, 12, 0x04]))

    def test_set_unicode_mode(self):
        self.assertEqual(self._payload('set_unicode_mode', InputMethod.WinCompose)[:4],
                         bytes([POLY, 20, 3, 0]))

    def test_set_unicode_mode_mac_compose_is_value_6(self):
        """base/host_unicode_mode.h in the firmware: 6 is MacCompose (v38)."""
        self.assertEqual(self._payload('set_unicode_mode', InputMethod.MacCompose)[:4],
                         bytes([POLY, 20, 6, 0]))

    def test_set_unicode_mode_volatile_sets_the_flag_byte(self):
        """data[3] (protocol 17+): apply in RAM, do not write EEPROM."""
        self.assertEqual(
            self._payload('set_unicode_mode', InputMethod.Windows, persist=False)[:4],
            bytes([POLY, 20, 2, 1]))

    def test_set_idle_on_off(self):
        self.assertEqual(self._payload('set_idle', True)[:3], bytes([POLY, 15, 1]))
        self.assertEqual(self._payload('set_idle', False)[:3], bytes([POLY, 15, 0]))

    def test_save_mru(self):
        self.assertEqual(self._payload('save_mru')[:2], bytes([POLY, 26]))

    def test_brightness_payload(self):
        self.assertEqual(self._payload('set_brightness', 30)[:3], bytes([POLY, 13, 30]))

    def test_brightness_clipped_to_max_50(self):
        self.assertEqual(self._payload('set_brightness', 100)[2], 50)

    def test_brightness_clipped_to_min_0(self):
        self.assertEqual(self._payload('set_brightness', -5)[2], 0)

    def test_brightness_no_device_returns_failure_not_crash(self):
        # The daylight periodic can fire while disconnected (hid is None);
        # set_brightness must fail gracefully instead of raising AttributeError.
        keeb = PolyKybd(DeviceSettings(), StubPolySettings())
        keeb.hid = None
        ok, reply = keeb.set_brightness(24, 0x1)
        self.assertFalse(ok)
        self.assertEqual(reply, "No Interface")

    def test_brightness_no_interface_returns_str_not_bytearray(self):
        # Second disconnected state: HidHelper present but no open raw interface.
        # Must short-circuit with the same str "No Interface" — not fall through
        # to send_and_read_validate(), which returns a bytearray "No Interface"
        # (inconsistent result type + not JSON-serializable for the event payload).
        keeb = PolyKybd(DeviceSettings(), StubPolySettings())
        keeb.hid = types.SimpleNamespace(interface=None)
        ok, reply = keeb.set_brightness(24, 0x1)
        self.assertFalse(ok)
        self.assertEqual(reply, "No Interface")
        self.assertIsInstance(reply, str)


class TestSendOnlyCommands(unittest.TestCase, LockCheckMixin):
    """Bootloader / handedness reset the device immediately: send, no ACK wait."""

    def test_activate_bootloader_sends_without_reply(self):
        keeb, device = make_keeb()   # no replies queued — must still succeed
        ok, _ = keeb.activate_bootloader()
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:2], bytes([POLY, 23]))
        self.assert_lock_free(keeb)

    def test_set_handedness_master_left(self):
        keeb, device = make_keeb()
        ok, _ = keeb.set_handedness(True)
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:3], bytes([POLY, 25, 0]))

    def test_set_handedness_master_right(self):
        keeb, device = make_keeb()
        ok, _ = keeb.set_handedness(False)
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:3], bytes([POLY, 25, 1]))

    def test_set_handedness_without_flag_sends_keep(self):
        """No flag -> data[3] is the zero pad, which the firmware reads as KEEP."""
        keeb, device = make_keeb()
        keeb.set_handedness(True)
        self.assertEqual(device.payloads()[0][:4], bytes([POLY, 25, 0, 0]))

    def test_set_handedness_split_vbus_on_and_off(self):
        keeb, device = make_keeb()
        self.assertTrue(keeb.set_handedness(True, split_vbus=True)[0])
        self.assertTrue(keeb.set_handedness(False, split_vbus=False)[0])
        self.assertEqual(device.payloads()[0][:4], bytes([POLY, 25, 0, 2]))
        self.assertEqual(device.payloads()[1][:4], bytes([POLY, 25, 1, 1]))

    def test_split_vbus_flag_refused_below_protocol_24(self):
        """v23 firmware ignores data[3]: it would set the side and NOT the flag."""
        keeb, device = make_keeb()
        keeb.protocol_version = SPLIT_VBUS_FLAG_MIN_PROTOCOL - 1
        ok, msg = keeb.set_handedness(True, split_vbus=True)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        self.assertEqual(device.payloads(), [])

    def test_mock_firmware_below_24_sets_the_side_but_not_the_flag(self):
        """The emulator must behave like v23 firmware: it ignores data[3]."""
        from polyhost.device.mock_firmware import MockFirmware
        for protocol, expect in ((SPLIT_VBUS_FLAG_MIN_PROTOCOL - 1, False),
                                 (SPLIT_VBUS_FLAG_MIN_PROTOCOL, True)):
            fw = MockFirmware(protocol)
            fw.split_vbus = False
            fw._dispatch(bytes([POLY, 25, 1, 2]) + bytes(60))
            self.assertEqual(fw.split_vbus, expect, f"v{protocol}")

    def test_plain_handedness_still_works_below_protocol_24(self):
        keeb, device = make_keeb()
        keeb.protocol_version = SPLIT_VBUS_FLAG_MIN_PROTOCOL - 1
        self.assertTrue(keeb.set_handedness(True)[0])
        self.assertEqual(device.payloads()[0][:3], bytes([POLY, 25, 0]))


class TestKeypressCommands(unittest.TestCase, LockCheckMixin):

    def test_press_key_payload(self):
        keeb, device = make_keeb(auto_ack=True)
        ok, _ = keeb.press_key(0x1234)
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:5], bytes([POLY, 14, 0x12, 0x34, 0]))
        self.assert_lock_free(keeb)

    def test_release_key_payload(self):
        keeb, device = make_keeb(auto_ack=True)
        ok, _ = keeb.release_key(0x1234)
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:5], bytes([POLY, 14, 0x12, 0x34, 1]))

    @mock.patch("polyhost.device.poly_kybd.time.sleep")
    def test_press_and_release_holds_for_duration(self, sleep):
        keeb, device = make_keeb(auto_ack=True)
        ok, _ = keeb.press_and_release_key(0x0029, 0.25)
        self.assertTrue(ok)
        sleep.assert_called_once_with(0.25)
        payloads = device.payloads()
        self.assertEqual(payloads[0][:5], bytes([POLY, 14, 0x00, 0x29, 0]))  # press
        self.assertEqual(payloads[1][:5], bytes([POLY, 14, 0x00, 0x29, 1]))  # release
        self.assert_lock_free(keeb)


# ---------------------------------------------------------------------------
# Dynamic keymap (QMK dynamic-keymap requests)
# ---------------------------------------------------------------------------

class TestDynamicKeymap(unittest.TestCase, LockCheckMixin):

    def test_get_default_layer(self):
        keeb, device = make_keeb(replies=[ack(22, bytes([3]))])
        ok, layer = keeb.get_default_layer()
        self.assertTrue(ok)
        self.assertEqual(layer, 3)
        self.assert_lock_free(keeb)

    def test_get_default_layer_nack_returns_zero(self):
        keeb, device = make_keeb(replies=[nack(22)])
        ok, layer = keeb.get_default_layer()
        self.assertFalse(ok)
        self.assertEqual(layer, 0)

    def test_set_dynamic_keycode_payload(self):
        keeb, device = make_keeb(auto_ack=True)   # echo reply validates
        ok, _ = keeb.set_dynamic_keycode(2, 4, 6, 0x1234)
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:6], bytes([5, 2, 4, 6, 0x12, 0x34]))
        self.assert_lock_free(keeb)

    def test_get_dynamic_layer_count_cached_after_first_query(self):
        keeb, device = make_keeb(replies=[pad(bytes([17, 9]))])
        ok, count = keeb.get_dynamic_layer_count()
        self.assertTrue(ok)
        self.assertEqual(count, 9)
        ok, count = keeb.get_dynamic_layer_count()   # second call: no HID traffic
        self.assertEqual(count, 9)
        self.assertEqual(len(device.writes), 1)

    def test_reset_dynamic_keymap(self):
        keeb, device = make_keeb()
        ok, _ = keeb.reset_dynamic_keymap()
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][0], 6)

    def test_get_dynamic_buffer_chunks_and_byte_order(self):
        # 1 layer x 10 rows x 8 cols x 2 bytes = 160 bytes, rounded up to
        # 3 requests x 60 bytes = 180; keycodes are big-endian on the wire.
        keeb, device = make_keeb()
        keeb.num_layers = 1
        data = bytes([i % 256 for i in range(180)])
        for offset in range(0, 180, 60):
            reply = bytes([18, offset >> 8, offset & 0xFF, 60]) + data[offset:offset + 60]
            device.replies.append(pad(reply))
        ok, buffer = keeb.get_dynamic_buffer()
        self.assertTrue(ok)
        self.assertEqual(len(buffer), 90)
        self.assertEqual(buffer[0], 0x0001)          # bytes 0x00,0x01 big-endian
        self.assertEqual(buffer[1], 0x0203)
        # offsets requested in order
        offsets = [(p[1] << 8) | p[2] for p in device.payloads()]
        self.assertEqual(offsets, [0, 60, 120])
        self.assert_lock_free(keeb)

    def test_get_dynamic_buffer_partial_failure_returns_false(self):
        keeb, device = make_keeb()
        keeb.num_layers = 1
        device.replies.append(pad(bytes([18, 0, 0, 60]) + bytes(60)))
        # second/third request get no reply -> failure mid-transfer
        ok, partial = keeb.get_dynamic_buffer()
        self.assertFalse(ok)
        self.assertEqual(len(partial), 30)   # one 60-byte chunk = 30 keycodes
        self.assert_lock_free(keeb)


# ---------------------------------------------------------------------------
# Overlay mapping
# ---------------------------------------------------------------------------

class TestSendOverlayMapping(unittest.TestCase, LockCheckMixin):

    @staticmethod
    def _decode_sized(payloads):
        """Reconstruct the mapping the keyboard would apply from cmd-33 reports.

        Padding repeats the last pair, so duplicates collapse onto the same key
        and the union across reports is exactly the mapping that was sent — which
        is what makes this a round-trip assertion rather than a shape check.
        """
        from polyhost.device.bit_packing import unpack_bytes_to_dict, pairs_per_report
        decoded = {}
        for p in payloads:
            width = p[2]
            data = p[3:]
            decoded.update(unpack_bytes_to_dict(data, pairs_per_report(len(data), width), width))
        return decoded

    def test_single_chunk_uses_sized_command_and_fills_the_report(self):
        keeb, device = make_keeb(auto_ack=True)
        mapping = {1: 100, 2: 200}
        ok, _ = keeb.send_overlay_mapping(mapping)
        self.assertTrue(ok)
        self.assertEqual(len(device.writes), 1)
        payload = device.payloads()[0]
        # v12+ uses SEND_OVERLAY_MAPPING_W (33) with the width in data[2]. Both
        # values here fit 8 bits, so that is the width picked.
        self.assertEqual(payload[:3], bytes([POLY, 33, 8]))
        self.assertEqual(len(payload), 64)
        # Decode the packed bytes back: metadata alone would not catch a pair
        # that got dropped, truncated or mis-packed.
        self.assertEqual(self._decode_sized(device.payloads()), mapping)
        self.assert_lock_free(keeb)

    def test_width_is_the_narrowest_the_pairs_fit_in(self):
        for hi, expected in ((200, 8), (400, 9), (900, 10), (1400, 11)):
            with self.subTest(hi=hi):
                keeb, device = make_keeb(auto_ack=True)
                ok, _ = keeb.send_overlay_mapping({hi: 1})
                self.assertTrue(ok)
                self.assertEqual(device.payloads()[0][:3], bytes([POLY, 33, expected]))

    def test_more_pairs_than_one_report_split_into_two_messages(self):
        keeb, device = make_keeb(auto_ack=True)
        # 8-bit carries 30 pairs/report, so 31 low-index pairs need two.
        mapping = {i: i + 100 for i in range(31)}
        ok, _ = keeb.send_overlay_mapping(mapping)
        self.assertTrue(ok)
        self.assertEqual(len(device.writes), 2)
        self.assertTrue(all(p[:3] == bytes([POLY, 33, 8]) for p in device.payloads()))
        # Nothing may be lost at the split boundary.
        self.assertEqual(self._decode_sized(device.payloads()), mapping)
        self.assert_lock_free(keeb)

    def test_pairs_are_grouped_by_required_width(self):
        keeb, device = make_keeb(auto_ack=True)
        # One pair needs 11 bits; the rest fit in 8. They must not all be
        # forced up to 11 — that is the whole point of partitioning by width.
        mapping = {i: i for i in range(40)}
        mapping[1400] = 5
        ok, _ = keeb.send_overlay_mapping(mapping)
        self.assertTrue(ok)
        widths = [p[2] for p in device.payloads()]
        self.assertIn(11, widths)
        self.assertIn(8, widths)
        # Every pair survives the partitioning, at whichever width it rode.
        self.assertEqual(self._decode_sized(device.payloads()), mapping)

    def test_legacy_firmware_gets_cmd_21_without_gui_combo_pairs(self):
        keeb, device = make_keeb(auto_ack=True)
        keeb.protocol_version = 11
        # 810 is the first GUI-combo position (variant 9, slot 0) — a pre-v12
        # keyboard has no room for it, so it must be dropped, not sent.
        ok, _ = keeb.send_overlay_mapping({1: 100, 810: 200})
        self.assertTrue(ok)
        payload = device.payloads()[0]
        self.assertEqual(payload[:2], bytes([POLY, 21]))
        from polyhost.device.bit_packing import unpack_bytes_to_dict
        decoded = unpack_bytes_to_dict(payload[2:], 24, 10)
        self.assertIn(1, decoded)
        self.assertNotIn(810, decoded)
        self.assert_lock_free(keeb)

    def test_write_failure_aborts_and_frees_lock(self):
        keeb, device = make_keeb()
        device.write_exception = RuntimeError("USB gone")
        ok, msg = keeb.send_overlay_mapping({1: 100})
        self.assertFalse(ok)
        self.assert_lock_free(keeb)

    def test_mapping_send_performs_no_reads(self):
        # Protocol v3: cmd 21 is fire-and-forget (firmware sends no per-chunk
        # ACK), so the host must not read or drain after sending. A queued
        # sentinel reply surviving the call proves no read happened.
        sentinel = ack(0x06, b'sentinel')
        keeb, device = make_keeb(replies=[sentinel])
        ok, msg = keeb.send_overlay_mapping({1: 100, 2: 200})
        self.assertTrue(ok)
        self.assertEqual(len(device.replies), 1)
        self.assertEqual(device.replies[0], sentinel)
        self.assert_lock_free(keeb)


# ---------------------------------------------------------------------------
# Overlay transmission paths
# ---------------------------------------------------------------------------

class TestOverlaySendPaths(unittest.TestCase, LockCheckMixin):

    def test_send_smallest_overlay_dispatches_by_message_count(self):
        keeb, _ = make_keeb()
        keeb.send_overlay_roi_for_keycode = MagicMock(return_value=1)
        keeb.send_overlay_for_keycode_compressed = MagicMock(return_value=1)
        keeb.send_overlay_for_keycode = MagicMock(return_value=1)

        class Counts:
            pass

        ov = Counts()
        ov.all_msgs, ov.compressed_msgs, ov.roi_msgs, ov.compressed_roi_msgs = 6, 3, 1, 2
        keeb.send_smallest_overlay(0x29, Modifier.NO_MOD, {0x29: ov})
        keeb.send_overlay_roi_for_keycode.assert_called_once_with(
            0x29, Modifier.NO_MOD, {0x29: ov}, False)

        ov.all_msgs, ov.compressed_msgs, ov.roi_msgs, ov.compressed_roi_msgs = 6, 1, 3, 2
        keeb.send_smallest_overlay(0x29, Modifier.NO_MOD, {0x29: ov})
        keeb.send_overlay_for_keycode_compressed.assert_called_once()

        ov.all_msgs, ov.compressed_msgs, ov.roi_msgs, ov.compressed_roi_msgs = 6, 3, 4, 1
        keeb.send_smallest_overlay(0x29, Modifier.NO_MOD, {0x29: ov})
        keeb.send_overlay_roi_for_keycode.assert_called_with(
            0x29, Modifier.NO_MOD, {0x29: ov}, True)

        ov.all_msgs, ov.compressed_msgs, ov.roi_msgs, ov.compressed_roi_msgs = 1, 3, 4, 2
        keeb.send_smallest_overlay(0x29, Modifier.NO_MOD, {0x29: ov})
        keeb.send_overlay_for_keycode.assert_called_once()

    def test_plain_overlay_skips_empty_reports_but_sends_last(self):
        # single top-left pixel: report 0 has data, 1-4 are empty (skipped),
        # the final report is always sent as the end marker.
        keeb, device = make_keeb()
        overlay = _overlay("dot")
        count = keeb.send_overlay_for_keycode(0x29, Modifier.NO_MOD, {0x29: overlay})
        self.assertEqual(count, 2)
        payloads = device.payloads()
        # Protocol 11: header is [POLY, 10, keycode, (segment<<4)|modifier].
        # NO_MOD -> low nibble 0; segment in the high nibble.
        self.assertEqual(payloads[0][:4], bytes([POLY, 10, 0x29, 0x00]))   # msg_num 0
        self.assertEqual(payloads[1][:4], bytes([POLY, 10, 0x29, 0x50]))   # last msg_num 5
        self.assert_lock_free(keeb)

    def test_plain_overlay_without_skip_sends_all_reports(self):
        keeb, device = make_keeb()
        overlay = _overlay("dot")
        count = keeb.send_overlay_for_keycode(0x29, Modifier.NO_MOD, {0x29: overlay},
                                              skip_empty=False)
        settings = DeviceSettings()
        self.assertEqual(count, settings.OVERLAY_PLAIN_DATA_REPORT_COUNT)
        self.assertEqual(len(device.writes), settings.OVERLAY_PLAIN_DATA_REPORT_COUNT)

    def test_compressed_overlay_header_and_continuation(self):
        keeb, device = make_keeb()
        overlay = _overlay("rect")
        count = keeb.send_overlay_for_keycode_compressed(0x29, Modifier.SHIFT, {0x29: overlay})
        self.assertEqual(count, overlay.compressed_msgs)
        payloads = device.payloads()
        self.assertEqual(payloads[0][:4], bytes([POLY, 16, 0x29, Modifier.SHIFT.value]))
        for cont in payloads[1:]:
            self.assertEqual(cont[:2], bytes([POLY, 17]))
        self.assert_lock_free(keeb)

    def test_roi_overlay_header_and_continuation(self):
        keeb, device = make_keeb()
        overlay = _overlay("rect")
        count = keeb.send_overlay_roi_for_keycode(0x29, Modifier.NO_MOD, {0x29: overlay},
                                                  compressed=False)
        self.assertEqual(count, overlay.roi_msgs)
        payloads = device.payloads()
        self.assertEqual(payloads[0][:3], bytes([POLY, 18, 0x29]))
        for cont in payloads[1:]:
            self.assertEqual(cont[:2], bytes([POLY, 19]))
        self.assert_lock_free(keeb)

    def test_roi_overlay_without_roi_falls_back_to_compressed(self):
        keeb, _ = make_keeb()
        keeb.send_overlay_for_keycode_compressed = MagicMock(return_value=4)

        class NoRoi:
            roi = None

        count = keeb.send_overlay_roi_for_keycode(0x29, Modifier.NO_MOD, {0x29: NoRoi()},
                                                  compressed=True)
        self.assertEqual(count, 4)
        keeb.send_overlay_for_keycode_compressed.assert_called_once()

    def test_overlay_write_failure_frees_lock(self):
        keeb, device = make_keeb()
        device.write_exception = RuntimeError("USB gone")
        overlay = _overlay("rect")
        keeb.send_overlay_for_keycode_compressed(0x29, Modifier.NO_MOD, {0x29: overlay})
        self.assert_lock_free(keeb)

    def test_overlay_write_failure_returns_negative(self):
        # A failed send must be distinguishable from a successful one — the
        # ROI sender used to return num_msgs (the success value) on failure,
        # so send_overlays/send_overlays_mru could not detect it.
        keeb, device = make_keeb()
        device.write_exception = RuntimeError("USB gone")
        overlay = _overlay("rect")
        self.assertEqual(
            keeb.send_overlay_for_keycode(0x29, Modifier.NO_MOD, {0x29: overlay}), -1)
        self.assertEqual(
            keeb.send_overlay_for_keycode_compressed(0x29, Modifier.NO_MOD, {0x29: overlay}), -1)
        self.assertEqual(
            keeb.send_overlay_roi_for_keycode(0x29, Modifier.NO_MOD, {0x29: overlay},
                                              compressed=False), -1)
        self.assert_lock_free(keeb)


class TestSendOverlays(unittest.TestCase, LockCheckMixin):
    """send_overlays end-to-end with a patched ImageConverter."""

    def _converter(self, overlay_map):
        converter = MagicMock()
        converter.open.return_value = True
        converter.extract_overlays.side_effect = (
            lambda mod: dict(overlay_map) if mod == Modifier.NO_MOD else None)
        return converter

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_overlays_enabled_once_after_all_images(self, MockConverter):
        # The old direct path sent ESC first and enabled overlays immediately, so
        # the app marker appeared before the rest of the batch. That relied on the
        # firmware's identity mapping making an uploaded image instantly
        # addressable. With mapping mandatory, an image is only addressable once
        # send_overlay_mapping() lands, so the MRU path uploads everything, sends
        # the mapping, then enables exactly once.
        # Not restored deliberately: ESC-first was a latency workaround from when
        # overlay transfer was slow. MRU (only changed images move) plus the
        # dirty-window/ROI send work made the whole batch fast enough that the
        # early-feedback trick is no longer worth a partial-mapping round trip.
        esc, key_a = KeyCode.KC_ESCAPE.value, KeyCode.KC_A.value
        MockConverter.return_value = self._converter(
            {key_a: _overlay("rect"), esc: _overlay("dot")})
        keeb, device = make_keeb(auto_ack=True)
        # The separate cmd 11 enable is the pre-v21 sequence; v21's flagged
        # mapping is pinned by mapping_flags_test.
        keeb.protocol_version = MAPPING_FLAGS_MIN_PROTOCOL - 1
        self.assertTrue(keeb.send_overlays(["fake.png"]))

        payloads = device.payloads()
        enable_idx = next(i for i, p in enumerate(payloads)
                          if p[:3] == bytes([POLY, 11, 0x01]))
        # MRU uploads in MIRROR mode, so the upload's "keycode" byte carries the
        # POOL SLOT, not the keycode — images can no longer be located by keycode.
        # Both images are small, so a v19 keyboard gets them as two records in
        # ONE PRC-coded report (cmd 41).
        img_idx = [i for i, p in enumerate(payloads) if p[1] in (10, 16, 18, 41)]
        map_idx = [i for i, p in enumerate(payloads) if p[1] in (21, 33)]
        self.assertTrue(map_idx, "a mapping report must be sent")
        self.assertEqual(len(img_idx), 1, "both images in one PRC report")
        self.assertEqual(len(list(prc_codec.parse_records(payloads[img_idx[0]][2:]))), 2)
        # Images, then the mapping that makes them addressable, then one enable.
        # A v12 send can emit SEVERAL mapping reports (one per width group), so
        # gate on the LAST one — checking only the first would pass even if a
        # later mapping landed after the enable.
        self.assertLess(max(img_idx), min(map_idx))
        self.assertLess(max(map_idx), enable_idx)
        self.assertEqual(sum(1 for p in payloads if p[:3] == bytes([POLY, 11, 0x01])), 1)
        self.assert_lock_free(keeb)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_enable_sent_even_without_esc_overlay(self, MockConverter):
        MockConverter.return_value = self._converter({KeyCode.KC_A.value: _overlay("dot")})
        keeb, device = make_keeb(auto_ack=True)
        keeb.protocol_version = MAPPING_FLAGS_MIN_PROTOCOL - 1   # see above
        self.assertTrue(keeb.send_overlays(["fake.png"]))
        enables = [p for p in device.payloads() if p[:3] == bytes([POLY, 11, 0x01])]
        self.assertEqual(len(enables), 1)

    @mock.patch("polyhost.device.poly_kybd.time.sleep")
    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_rate_limit_sleep_after_max_messages(self, MockConverter, sleep):
        MockConverter.return_value = self._converter({KeyCode.KC_A.value: _overlay("rect")})
        settings = StubPolySettings(max_hid_message_before_delay=0,
                                    delay_time_after_max_hid_messages=0.123)
        keeb, device = make_keeb(auto_ack=True, settings=settings)
        # The pause follows a report sent inside the loop. A PRC-coded image
        # is only queued there, so pin the older encodings for this test.
        keeb.protocol_version = PRC_OVERLAY_MIN_PROTOCOL - 1
        self.assertTrue(keeb.send_overlays(["fake.png"]))
        sleep.assert_called_with(0.123)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_unreadable_file_returns_false(self, MockConverter):
        converter = MockConverter.return_value
        converter.open.return_value = False
        keeb, device = make_keeb()
        self.assertFalse(keeb.send_overlays(["missing.png"]))
        self.assertEqual(len(device.writes), 0)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_send_failure_aborts_and_returns_false(self, MockConverter):
        MockConverter.return_value = self._converter({KeyCode.KC_A.value: _overlay("dot")})
        keeb, device = make_keeb()
        device.write_exception = RuntimeError("USB gone")
        self.assertFalse(keeb.send_overlays(["fake.png"]))
        # aborted before enable_overlays
        self.assertNotIn(bytes([POLY, 11, 0x01]), device.payloads())
        self.assert_lock_free(keeb)


class TestSendOverlaysMruFailure(unittest.TestCase, LockCheckMixin):
    """send_overlays_mru must abort (and skip the mapping commit) when the
    prepare command or a pool upload fails — recording a mapping for an image
    that never reached the keyboard becomes a permanent stale MRU hit."""

    def _converter(self, overlay_map):
        converter = MagicMock()
        converter.open.return_value = True
        converter.extract_overlays.side_effect = (
            lambda mod: dict(overlay_map) if mod == Modifier.NO_MOD else None)
        return converter

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_prepare_failure_returns_false_without_uploads(self, MockConverter):
        MockConverter.return_value = self._converter({KeyCode.KC_A.value: _overlay("dot")})
        keeb, device = make_keeb()   # no replies: prepare's read times out
        cache = OverlayMRUCache(20)
        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache))
        self.assertEqual(len(device.payloads()), 1)   # only the prepare command
        self.assert_lock_free(keeb)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_upload_failure_skips_mapping_commit(self, MockConverter):
        MockConverter.return_value = self._converter({KeyCode.KC_A.value: _overlay("dot")})
        # Let the prepare command succeed, then fail every later write.
        keeb, device = make_keeb(replies=[ack(11)])
        cache = OverlayMRUCache(20)
        original_write = device.write
        state = {"writes": 0}

        def write_fails_after_prepare(report):
            state["writes"] += 1
            if state["writes"] > 1:    # write 1 = prepare command
                raise RuntimeError("USB gone")
            return original_write(report)
        device.write = write_fails_after_prepare

        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache))
        self.assertNotIn(21, [p[1] for p in device.payloads()])   # no mapping cmd
        self.assertNotIn(bytes([POLY, 11, 0x01]), device.payloads())  # no enable
        self.assert_lock_free(keeb)


class TestSendOverlaysPrc(unittest.TestCase, LockCheckMixin):
    """PRC-coded images (cmd 41, protocol v19+) on the MRU send path."""

    def _converter(self, overlay_map):
        converter = MagicMock()
        converter.open.return_value = True
        # A bare MagicMock attribute is truthy, which would key every image once
        # for all modifiers and make the cache lookups below miss.
        converter.modifier_invariant = False
        converter.extract_overlays.side_effect = (
            lambda mod: dict(overlay_map) if mod == Modifier.NO_MOD else None)
        return converter

    def _images(self, payloads):
        return [p for p in payloads if p[1] in (10, 16, 17, 18, 19, 41)]

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_records_decode_to_the_source_images_at_their_pool_addresses(self, MockConverter):
        a, esc = KeyCode.KC_A.value, KeyCode.KC_ESCAPE.value
        overlays = {a: _overlay("rect"), esc: _overlay("dot")}
        MockConverter.return_value = self._converter(overlays)
        keeb, device = make_keeb(auto_ack=True)
        cache = OverlayMRUCache(20)
        self.assertTrue(keeb.send_overlays_mru(["fake.png"], cache))

        reports = [p for p in device.payloads() if p[1] == 41]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0][0], POLY)
        records = list(prc_codec.parse_records(reports[0][2:]))
        self.assertEqual(len(records), 2)
        for (kc, mod, top, left, h, w, payload), key in zip(records, (a, esc)):
            slot = cache.get_or_allocate(("fake.png", Modifier.NO_MOD.value, key))[0]
            self.assertEqual((kc, Modifier(mod)), cache.pool_slot_to_firmware_address(slot))
            frame = np.zeros((40, 72), dtype=bool)
            frame[top:top + h, left:left + w] = prc_codec.decode(payload, h, w)
            self.assertEqual(np.packbits(frame).tobytes(), overlays[key].all_bytes)
        self.assert_lock_free(keeb)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_an_older_keyboard_never_sees_cmd_41(self, MockConverter):
        MockConverter.return_value = self._converter(
            {KeyCode.KC_A.value: _overlay("rect"), KeyCode.KC_ESCAPE.value: _overlay("dot")})
        keeb, device = make_keeb(auto_ack=True)
        keeb.protocol_version = PRC_OVERLAY_MIN_PROTOCOL - 1
        self.assertTrue(keeb.send_overlays_mru(["fake.png"], OverlayMRUCache(20)))
        images = self._images(device.payloads())
        self.assertEqual(len(images), 2)
        self.assertNotIn(41, [p[1] for p in images])

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_an_image_too_big_for_a_record_takes_the_old_path(self, MockConverter):
        noisy = _overlay("noisy")
        self.assertIsNone(__import__("polyhost.device.prc_packing", fromlist=["x"]).prc_record(
            noisy, 4, 0, keeb_payload()))
        MockConverter.return_value = self._converter(
            {KeyCode.KC_A.value: noisy, KeyCode.KC_ESCAPE.value: _overlay("dot")})
        keeb, device = make_keeb(auto_ack=True)
        self.assertTrue(keeb.send_overlays_mru(["fake.png"], OverlayMRUCache(20)))
        cmds = [p[1] for p in self._images(device.payloads())]
        self.assertEqual(cmds.count(41), 1)
        self.assertTrue(set(cmds) - {41}, "the noisy image went out the old way")

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_every_report_is_full_before_the_next_starts(self, MockConverter):
        # Six distinct small images: records are packed until the next one would
        # not fit, so no report could have taken the following record.
        overlays = {}
        for i, key in enumerate(range(KeyCode.KC_A.value, KeyCode.KC_A.value + 6)):
            img = np.zeros((40, 72), dtype=bool)
            img[2 + i:12 + i, 5 + 3 * i:20 + 4 * i] = True
            img[20, 1 + i] = True
            overlays[key] = OverlayData(DeviceSettings(), img)
        MockConverter.return_value = self._converter(overlays)
        keeb, device = make_keeb(auto_ack=True)
        self.assertTrue(keeb.send_overlays_mru(["fake.png"], OverlayMRUCache(20)))
        reports = [p[2:] for p in device.payloads() if p[1] == 41]
        sizes = [[prc_codec.RECORD_HDR + len(r[-1]) for r in prc_codec.parse_records(rep)]
                 for rep in reports]
        self.assertEqual(sum(len(x) for x in sizes), 6)
        self.assertLess(len(reports), 6)
        for this, following in zip(sizes, sizes[1:]):
            self.assertGreater(sum(this) + following[0], keeb_payload())

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_a_failed_context_report_aborts_and_forgets_its_slots(self, MockConverter):
        a, esc = KeyCode.KC_A.value, KeyCode.KC_ESCAPE.value
        MockConverter.return_value = self._converter({a: _overlay("rect"), esc: _overlay("dot")})
        keeb, device = make_keeb(replies=[ack(11)])
        original_write = device.write
        state = {"writes": 0}

        def write_fails_after_prepare(report):
            state["writes"] += 1
            if state["writes"] > 1:
                raise RuntimeError("USB gone")
            return original_write(report)
        device.write = write_fails_after_prepare
        cache = OverlayMRUCache(20)
        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache))
        self.assertNotIn(21, [p[1] for p in device.payloads()])
        # Neither image reached the keyboard, so neither may be a cache hit next time.
        for key in (a, esc):
            self.assertFalse(cache.get_or_allocate(("fake.png", Modifier.NO_MOD.value, key))[1])
        self.assert_lock_free(keeb)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_a_cancel_with_records_queued_forgets_their_slots(self, MockConverter):
        import threading
        a = KeyCode.KC_A.value
        MockConverter.return_value = self._converter({a: _overlay("dot")})
        keeb, device = make_keeb(auto_ack=True)
        cancel = threading.Event()
        cache = OverlayMRUCache(20)
        # The per-key cancel check runs BEFORE allocation, so a cancel raised by
        # the allocation itself leaves the record queued and is seen at the flush.
        orig_alloc = cache.get_or_allocate

        def alloc_then_cancel(*args, **kwargs):
            result = orig_alloc(*args, **kwargs)
            cancel.set()
            return result
        cache.get_or_allocate = alloc_then_cancel
        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache, cancel))
        cache.get_or_allocate = orig_alloc
        self.assertNotIn(41, [p[1] for p in device.payloads()])
        self.assertFalse(orig_alloc(("fake.png", Modifier.NO_MOD.value, a))[1])

    def _fail_writes(self, device, cmds):
        """Make every write whose command byte is in ``cmds`` raise."""
        original_write = device.write

        def write(report):
            if report[2] in cmds:     # report[0] is the HID report id
                raise RuntimeError("USB gone")
            return original_write(report)
        device.write = write

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_a_failed_LAST_context_report_skips_the_mapping_commit(self, MockConverter):
        a, esc = KeyCode.KC_A.value, KeyCode.KC_ESCAPE.value
        MockConverter.return_value = self._converter({a: _overlay("rect"), esc: _overlay("dot")})
        keeb, device = make_keeb(auto_ack=True)
        self._fail_writes(device, {41})     # the mapping itself would go through
        cache = OverlayMRUCache(20)
        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache))
        self.assertNotIn(21, [p[1] for p in device.payloads()])
        self.assertNotIn(33, [p[1] for p in device.payloads()])
        self.assert_lock_free(keeb)

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_an_old_path_failure_forgets_the_records_still_queued(self, MockConverter):
        a, b = KeyCode.KC_A.value, KeyCode.KC_B.value
        # A small image is queued first, then a big one fails on the old path.
        MockConverter.return_value = self._converter({a: _overlay("dot"), b: _overlay("noisy")})
        keeb, device = make_keeb(auto_ack=True)
        self._fail_writes(device, {10, 16, 17, 18, 19})
        cache = OverlayMRUCache(20)
        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache))
        self.assertNotIn(41, [p[1] for p in device.payloads()])
        self.assertFalse(cache.get_or_allocate(("fake.png", Modifier.NO_MOD.value, a))[1])

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_a_cancel_in_the_rate_limit_pause_forgets_the_records_still_queued(self, MockConverter):
        a, b = KeyCode.KC_A.value, KeyCode.KC_B.value
        MockConverter.return_value = self._converter({a: _overlay("dot"), b: _overlay("noisy")})
        settings = StubPolySettings(max_hid_message_before_delay=0,
                                    delay_time_after_max_hid_messages=0.01)
        keeb, device = make_keeb(auto_ack=True, settings=settings)
        cancel = MagicMock()
        cancel.is_set.return_value = False
        cancel.wait.return_value = True     # the pause is where the cancel lands
        cache = OverlayMRUCache(20)
        self.assertFalse(keeb.send_overlays_mru(["fake.png"], cache, cancel))
        cancel.wait.assert_called()
        self.assertNotIn(41, [p[1] for p in device.payloads()])
        self.assertFalse(cache.get_or_allocate(("fake.png", Modifier.NO_MOD.value, a))[1])

    @mock.patch("polyhost.device.poly_kybd.ImageConverter")
    def test_a_reused_slot_gets_the_queued_image_BEFORE_the_new_one(self, MockConverter):
        # A one-slot pool: the big image evicts the queued small one's slot. The
        # queued record must reach the keyboard first, or it overwrites the newer
        # image the mapping now points at.
        a, b = KeyCode.KC_A.value, KeyCode.KC_B.value
        MockConverter.return_value = self._converter({a: _overlay("dot"), b: _overlay("noisy")})
        keeb, device = make_keeb(auto_ack=True)
        self.assertTrue(keeb.send_overlays_mru(["fake.png"], OverlayMRUCache(1)))
        cmds = [p[1] for p in self._images(device.payloads())]
        self.assertEqual(cmds[0], 41)
        self.assertNotIn(41, cmds[1:])


def keeb_payload() -> int:
    return DeviceSettings().MAX_PAYLOAD_BYTES_PER_REPORT


# ---------------------------------------------------------------------------
# Connect / reconnect
# ---------------------------------------------------------------------------

class TestConnect(unittest.TestCase):

    @mock.patch("polyhost.device.poly_kybd.HidHelper")
    def test_first_connect_opens_interfaces(self, MockHid):
        keeb = PolyKybd(DeviceSettings(), StubPolySettings())
        self.assertTrue(keeb.connect())
        MockHid.assert_called_once()
        # The bulk pipe is probed by the core after the connect, not here.
        self.assertIsNone(keeb.get_transport())

    @mock.patch("polyhost.device.poly_kybd.HidHelper")
    def test_first_connect_failure_leaves_clean_state(self, MockHid):
        MockHid.side_effect = RuntimeError("no permission")
        keeb = PolyKybd(DeviceSettings(), StubPolySettings())
        keeb.transport, keeb.pipe_info = "pipe", {"port": "COM7"}   # stale from before
        self.assertFalse(keeb.connect())
        self.assertIsInstance(keeb.hid, DisconnectedHid)
        self.assertFalse(keeb.hid.interface_acquired())
        self.assertIsNone(keeb.get_transport())
        self.assertIsNone(keeb.get_pipe_info())

    @mock.patch("polyhost.device.poly_kybd.HidHelper")
    def test_a_job_after_a_failed_open_fails_instead_of_raising(self, MockHid):
        # The field case (2026-10-01): the device vanished while the firmware
        # rebooted after a flash, re-enumeration found nothing, and an overlay
        # job already queued called set_idle on a None handle.
        MockHid.side_effect = RuntimeError("open_device: The system cannot find the file specified.")
        keeb = PolyKybd(DeviceSettings(), StubPolySettings())
        self.assertFalse(keeb.connect())
        ok, reply = keeb.set_idle(False)
        self.assertFalse(ok)
        self.assertEqual(bytes(reply), b"No Interface")
        ok, _ = keeb.hid.send_multiple(bytearray(4))
        self.assertFalse(ok)
        self.assertEqual(keeb.get_console_output(), "")

    @mock.patch("polyhost.device.poly_kybd.HidHelper")
    def test_after_a_failed_open_the_next_connect_opens_afresh(self, MockHid):
        # No GET_ID retry loop against a handle that has no device behind it.
        MockHid.side_effect = RuntimeError("gone")
        keeb = PolyKybd(DeviceSettings(), StubPolySettings())
        self.assertFalse(keeb.connect())
        MockHid.side_effect = None
        keeb.query_id = MagicMock(return_value=(False, "No Interface"))
        self.assertTrue(keeb.connect())
        keeb.query_id.assert_not_called()
        self.assertEqual(MockHid.call_count, 2)

    def test_reconnect_succeeds_when_device_answers(self):
        keeb, device = make_keeb(auto_ack=True)
        self.assertTrue(keeb.connect())
        self.assertEqual(len(device.writes), 1)   # single GET_ID, no re-enumeration

    def test_reconnect_reenumerates_after_exhausted_retries(self):
        keeb, device = make_keeb()    # no replies: every query_id times out
        keeb._open_interfaces = MagicMock(return_value=False)
        self.assertFalse(keeb.connect())
        # hid_reconnect_retries=2 in StubPolySettings
        self.assertEqual(len(device.writes), 2)
        keeb._open_interfaces.assert_called_once()

    def test_reconnect_retries_clamped_to_at_least_one(self):
        # A misconfigured hid_reconnect_retries=0 must still probe the live
        # handle once (single GET_ID) before re-enumerating, never skip straight
        # to a blind re-open on every probe cycle.
        keeb, device = make_keeb(
            auto_ack=True, settings=StubPolySettings(hid_reconnect_retries=0))
        keeb._open_interfaces = MagicMock(return_value=False)
        self.assertTrue(keeb.connect())          # GET_ID answered → connected
        self.assertEqual(len(device.writes), 1)  # exactly one probe, not zero
        keeb._open_interfaces.assert_not_called()  # no re-enumeration needed

    def test_reconnect_retries_clamped_when_negative(self):
        # A mis-edited negative value must clamp the same way as 0 — one probe,
        # never a per-cycle blind re-enumeration.
        keeb, device = make_keeb(
            auto_ack=True, settings=StubPolySettings(hid_reconnect_retries=-1))
        keeb._open_interfaces = MagicMock(return_value=False)
        self.assertTrue(keeb.connect())
        self.assertEqual(len(device.writes), 1)
        keeb._open_interfaces.assert_not_called()


# ---------------------------------------------------------------------------
# Command file execution & console
# ---------------------------------------------------------------------------

class TestExecuteCommands(unittest.TestCase):

    def _instrumented_keeb(self):
        keeb, device = make_keeb()
        for name in ("press_key", "release_key", "send_overlays", "reset_overlays",
                     "reset_overlay_usage", "reset_overlay_mapping"):
            setattr(keeb, name, MagicMock(return_value=(True, "")))
        return keeb

    @mock.patch("polyhost.device.poly_kybd.time.sleep")
    def test_dispatch(self, sleep):
        keeb = self._instrumented_keeb()
        keeb.execute_commands([
            "wait 0.5",
            "press 0x29",
            "release 0x29",
            "overlay send foo.png",
            "overlay reset",
            "overlay reset-usage",
            "overlay reset-mapping",
        ])
        sleep.assert_called_once_with(0.5)
        keeb.press_key.assert_called_once_with(0x29)
        keeb.release_key.assert_called_once_with(0x29)
        keeb.send_overlays.assert_called_once_with(["foo.png"])
        keeb.reset_overlays.assert_called_once()
        keeb.reset_overlay_usage.assert_called_once()
        keeb.reset_overlay_mapping.assert_called_once()

    def test_unknown_and_malformed_commands_do_not_raise(self):
        keeb = self._instrumented_keeb()
        keeb.execute_commands(["bogus", "press notanumber", "overlay frobnicate x"])
        keeb.press_key.assert_not_called()


class TestConsoleOutput(unittest.TestCase):

    def test_accumulates_and_flushes(self):
        keeb, _ = make_keeb()
        console = FakeHidDevice(replies=[pad(b'boot ok\n'), b''])
        keeb.hid = make_hid_helper(FakeHidDevice(), console=console)
        out = keeb.get_console_output()
        self.assertEqual(out, 'boot ok\n')

    def test_no_flush_buffers_for_later(self):
        keeb, _ = make_keeb()
        console = FakeHidDevice(replies=[pad(b'part1'), b''])
        keeb.hid = make_hid_helper(FakeHidDevice(), console=console)
        self.assertIsNone(keeb.get_console_output(flush_and_return=False))
        console.replies.extend([pad(b'part2\n'), b''])
        self.assertEqual(keeb.get_console_output(), 'part1part2\n')



class TestGlyphPlacement(unittest.TestCase):
    """cmd 30's v26 placement byte: data[3] is an OP (0 keep, 1 centre, 2 top-left)."""

    def test_set_sends_script_0xff_and_the_op(self):
        keeb, device = make_keeb(replies=[ack(30, bytes([0, 1]))])
        ok, _ = keeb.set_glyph_placement(GlyphPlacement.TOP_LEFT)
        self.assertTrue(ok)
        self.assertEqual(device.payloads()[0][:4], bytes([POLY, 30, 0xFF, 2]))

    def test_centre_is_op_one_not_zero(self):
        """0 is KEEP on the wire, so centre must be sent as 1."""
        keeb, device = make_keeb(replies=[ack(30, bytes([0, 0]))])
        keeb.set_glyph_placement(GlyphPlacement.CENTRE)
        self.assertEqual(device.payloads()[0][:4], bytes([POLY, 30, 0xFF, 1]))

    def test_plain_script_set_sends_keep(self):
        """A script set leaves data[3] as the zero pad: the placement is kept."""
        keeb, device = make_keeb(replies=[ack(30, bytes([6]))])
        keeb.set_glyph_script(GlyphScript.IBMVGA)
        self.assertEqual(device.payloads()[0][:4], bytes([POLY, 30, 6, 0]))

    def test_get_reads_data4(self):
        keeb, device = make_keeb(replies=[ack(30, bytes([7, 1]))])
        self.assertEqual(keeb.get_glyph_placement(), (True, 1))
        self.assertEqual(device.payloads()[0][:4], bytes([POLY, 30, 0xFF, 0]))

    def test_a_nack_is_not_success(self):
        keeb, _ = make_keeb(replies=[nack(30)])
        ok, msg = keeb.set_glyph_placement(GlyphPlacement.TOP_LEFT)
        self.assertFalse(ok)
        self.assertIn("refused", msg)

    def test_refused_below_protocol_26_without_io(self):
        """v25 firmware ignores data[3] and always centres."""
        keeb, device = make_keeb()
        keeb.protocol_version = GLYPH_PLACEMENT_MIN_PROTOCOL - 1
        ok, msg = keeb.set_glyph_placement(GlyphPlacement.TOP_LEFT)
        self.assertFalse(ok)
        self.assertIn("too old", msg)
        self.assertEqual(keeb.get_glyph_placement(), (False, 0))
        self.assertEqual(device.payloads(), [])

    def test_plain_script_still_works_below_protocol_26(self):
        keeb, device = make_keeb(replies=[ack(30, bytes([6]))])
        keeb.protocol_version = GLYPH_PLACEMENT_MIN_PROTOCOL - 1
        self.assertTrue(keeb.set_glyph_script(GlyphScript.IBMVGA)[0])
        self.assertEqual(device.payloads()[0][:3], bytes([POLY, 30, 6]))

    def test_mock_firmware_matches_the_firmware(self):
        from polyhost.device.mock_firmware import MockFirmware
        old = MockFirmware(GLYPH_PLACEMENT_MIN_PROTOCOL - 1)
        old._dispatch(bytes([POLY, 30, 0xFF, 2]) + bytes(60))
        self.assertEqual(old.glyph_placement, 0)          # v25 ignores the op
        fw = MockFirmware(GLYPH_PLACEMENT_MIN_PROTOCOL)
        fw._dispatch(bytes([POLY, 30, 0xFF, 2]) + bytes(60))
        self.assertEqual(fw.glyph_placement, 1)
        fw._dispatch(bytes([POLY, 30, 6, 0]) + bytes(60))  # a script set keeps it
        self.assertEqual(fw.glyph_placement, 1)
        reply = fw._dispatch(bytes([POLY, 30, 0xFF, 3]) + bytes(60))
        self.assertEqual(reply[2:3], b"!")                 # a closed range
        self.assertEqual(fw.glyph_placement, 1)


if __name__ == '__main__':
    unittest.main()
