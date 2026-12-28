"""Tests for polyhost.device.hid_fontpack.

All tests use a lightweight mock HID object; no real hardware is required.
Mirrors hid_fw_up_test.py — the font-pack flash reuses the firmware-update
BEGIN/CHUNK/COMMIT protocol, so the flow tests are structurally identical
(poll, NACK-retry, resume-rewind, cancel, progress); the differences are the
command bytes (0x50–0x53), the "PlyF" pack fixture, and that COMMIT is terminal
(no apply / reboot).
"""
import binascii
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from polyhost.device import hid_fontpack
from polyhost.device.hid_fontpack import (
    parse_fontpack_header,
    validate_fontpack,
    get_fontpack_status,
    flash_fontpack,
    parse_id_version_block,
    parse_id_state_generation,
    parse_id_anim_state,
    ANIM_NONE,
    ANIM_INTRO,
    ANIM_IDLE,
    decide_stale_bundles,
    classify_commit_reply,
    commit_error_text,
    COMMIT_OK,
    COMMIT_REJECTED,
    COMMIT_NO_SLAVE,
    COMMIT_UNSPEC,
    COMMIT_NO_REPLY,
    _COMMIT_ATTEMPTS,
    HID_POLYKYBD,
    CMD_FONTPACK_BEGIN,
    CMD_FONTPACK_CHUNK,
    CMD_FONTPACK_COMMIT,
    CMD_FONTPACK_STATUS,
    FONTPACK_CHUNK_SIZE,
    FONTPACK_MAX_SIZE,
    FONTPACK_ABI_VERSION,
    _HEADER_SIZE,
    check_slot_address,
    shipped_slot_offset,
    slot_load_addr,
)

ACK  = ord('.')
NACK = ord('!')
POLL = ord('~')


# ---------------------------------------------------------------------------
# Pack fixture helpers
# ---------------------------------------------------------------------------

def _bundle0_load_addr() -> int:
    """The address a pack for bundle 0 is built for. flash_fontpack checks it
    against the shipped bundles.json, so the sample packs use the same slot."""
    return slot_load_addr(shipped_slot_offset(0))


def _make_pack(body: bytes = b'\xAB' * 248, content_version: int = 7,
               font_count: int = 3, abi: int = FONTPACK_ABI_VERSION,
               load_addr: int | None = None) -> bytes:
    """Build a structurally-valid 'PlyF' pack for bundle 0's slot. Default body
    248 B -> 280 B total = exactly 5 chunks of 56 B (no padding on the last chunk)."""
    total = _HEADER_SIZE + len(body)
    crc = binascii.crc32(body) & 0xFFFFFFFF
    if load_addr is None:
        load_addr = _bundle0_load_addr()
    hdr = struct.pack("<4sHHIIIIII", b"PlyF", abi, 0, content_version,
                      font_count, _HEADER_SIZE, total, crc, load_addr)
    return hdr + body


def _chunks(pack: bytes) -> int:
    return (len(pack) + FONTPACK_CHUNK_SIZE - 1) // FONTPACK_CHUNK_SIZE


def _write_bin(data: bytes) -> str:
    fd, path = tempfile.mkstemp(suffix='.plyf')
    os.write(fd, data)
    os.close(fd)
    return path


# ---------------------------------------------------------------------------
# HID mock helpers
# ---------------------------------------------------------------------------

def _ack_reply(cmd: int, extra: bytes = b'') -> bytearray:
    buf = bytearray(64)
    buf[0] = HID_POLYKYBD
    buf[1] = cmd
    buf[2] = ACK
    buf[3:3 + len(extra)] = extra
    return buf


def _commit_status_reply(cmd: int, status: bytes, extra: bytes = b'') -> bytearray:
    """A reply carrying an arbitrary status byte (the split COMMIT statuses 'R'/'L')."""
    buf = bytearray(64)
    buf[0] = HID_POLYKYBD
    buf[1] = cmd
    buf[2] = status[0]
    buf[3:3 + len(extra)] = extra
    return buf


def _nack_reply(cmd: int) -> bytearray:
    buf = bytearray(64)
    buf[0] = HID_POLYKYBD
    buf[1] = cmd
    buf[2] = NACK
    return buf


def _poll_reply(cmd: int) -> bytearray:
    buf = bytearray(64)
    buf[0] = HID_POLYKYBD
    buf[1] = cmd
    buf[2] = POLL
    return buf


def _status_reply(present: int, abi: int, content_version: int, font_count: int) -> bytearray:
    buf = _ack_reply(CMD_FONTPACK_STATUS)
    buf[3] = present
    buf[4] = abi
    struct.pack_into('<H', buf, 5, content_version)
    struct.pack_into('<H', buf, 7, font_count)
    return buf


def _make_hid(side_effects, reconnect=False):
    hid = MagicMock()
    hid.send_and_read.side_effect = side_effects
    hid.wait_for_reconnect.return_value = reconnect
    return hid


def _flash_hid(pack: bytes):
    """Mock HID that ACKs the exact BEGIN + N*CHUNK + COMMIT sequence."""
    n = _chunks(pack)
    return _make_hid(
        [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
        [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * n +
        [(True, _ack_reply(CMD_FONTPACK_COMMIT))]
    )


# ---------------------------------------------------------------------------
# parse_fontpack_header / validate_fontpack
# ---------------------------------------------------------------------------

class TestValidateFontpack(unittest.TestCase):

    def test_valid_pack_parses_all_fields(self):
        ok, info = parse_fontpack_header(_make_pack(content_version=42, font_count=9))
        self.assertTrue(ok)
        self.assertEqual(info['content_version'], 42)
        self.assertEqual(info['font_count'], 9)
        self.assertEqual(info['abi_version'], FONTPACK_ABI_VERSION)

    def test_valid_pack_validates(self):
        ok, msg = validate_fontpack(_make_pack())
        self.assertTrue(ok)
        self.assertEqual(msg, '')

    def test_empty_rejected(self):
        ok, msg = validate_fontpack(b'')
        self.assertFalse(ok)
        self.assertIn('empty', msg.lower())

    def test_too_large_rejected(self):
        ok, msg = validate_fontpack(b'\x00' * (FONTPACK_MAX_SIZE + 1))
        self.assertFalse(ok)
        self.assertIn('large', msg.lower())

    def test_bad_magic_rejected(self):
        pack = bytearray(_make_pack())
        pack[0:4] = b'XXXX'
        ok, msg = validate_fontpack(bytes(pack))
        self.assertFalse(ok)
        self.assertIn('magic', msg.lower())

    def test_abi_mismatch_rejected(self):
        ok, msg = validate_fontpack(_make_pack(abi=FONTPACK_ABI_VERSION + 1))
        self.assertFalse(ok)
        self.assertIn('abi', msg.lower())

    def test_size_mismatch_rejected(self):
        ok, msg = validate_fontpack(_make_pack() + b'\xff')
        self.assertFalse(ok)
        self.assertIn('total_size', msg.lower())

    def test_corrupt_body_crc_rejected(self):
        pack = bytearray(_make_pack())
        pack[-1] ^= 0xFF
        ok, msg = validate_fontpack(bytes(pack))
        self.assertFalse(ok)
        self.assertIn('crc', msg.lower())

    def test_truncated_header_rejected(self):
        ok, msg = validate_fontpack(_make_pack()[:10])
        self.assertFalse(ok)


# ---------------------------------------------------------------------------
# get_fontpack_status
# ---------------------------------------------------------------------------

class TestGetFontpackStatus(unittest.TestCase):

    def test_present_pack_parsed(self):
        hid = _make_hid([(True, _status_reply(1, 1, 42, 9))])
        ok, info = get_fontpack_status(hid)
        self.assertTrue(ok)
        self.assertEqual(info, {"present": True, "abi": 1, "content_version": 42, "font_count": 9})

    def test_absent_pack_present_false(self):
        hid = _make_hid([(True, _status_reply(0, 1, 0, 0))])
        ok, info = get_fontpack_status(hid)
        self.assertTrue(ok)
        self.assertFalse(info['present'])

    def test_request_packet_format(self):
        hid = _make_hid([(True, _status_reply(1, 1, 1, 1))])
        get_fontpack_status(hid)
        pkt = hid.send_and_read.call_args[0][0]
        self.assertEqual(pkt[0], HID_POLYKYBD)
        self.assertEqual(pkt[1], CMD_FONTPACK_STATUS)

    def test_font_count_above_a_byte(self):
        hid = _make_hid([(True, _status_reply(present=1, abi=4, content_version=1, font_count=300))])
        ok, info = get_fontpack_status(hid)
        self.assertTrue(ok)
        self.assertEqual(info["font_count"], 300)

    def test_hid_failure_returns_false(self):
        hid = _make_hid([(False, bytearray(64))])
        ok, info = get_fontpack_status(hid)
        self.assertFalse(ok)
        self.assertEqual(info, {})

    def test_nack_returns_false(self):
        hid = _make_hid([(True, _nack_reply(CMD_FONTPACK_STATUS))])
        ok, _ = get_fontpack_status(hid)
        self.assertFalse(ok)

    def test_short_reply_returns_false(self):
        hid = _make_hid([(True, bytearray(5))])
        ok, _ = get_fontpack_status(hid)
        self.assertFalse(ok)


# ---------------------------------------------------------------------------
# flash_fontpack -- validation
# ---------------------------------------------------------------------------

class TestFlashFontpackValidation(unittest.TestCase):

    def test_empty_file_rejected_before_hid(self):
        path = _write_bin(b'')
        hid = MagicMock()
        try:
            ok, msg, _st = flash_fontpack(hid, path)
            self.assertFalse(ok)
            hid.send_and_read.assert_not_called()
        finally:
            os.unlink(path)

    def test_garbage_rejected_before_hid(self):
        path = _write_bin(b'\xAB' * 300)
        hid = MagicMock()
        try:
            ok, msg, _st = flash_fontpack(hid, path)
            self.assertFalse(ok)
            self.assertIn('magic', msg.lower())
            hid.send_and_read.assert_not_called()
        finally:
            os.unlink(path)

    def test_valid_pack_proceeds_to_hid(self):
        path = _write_bin(_make_pack())
        try:
            hid = _make_hid([(False, bytearray(64))], reconnect=False)
            ok, msg, _st = flash_fontpack(hid, path)
            self.assertFalse(ok)        # BEGIN dropout, no reconnect
            self.assertIn('BEGIN', msg)
            hid.send_and_read.assert_called()
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# flash_fontpack -- BEGIN
# ---------------------------------------------------------------------------

class TestFlashFontpackBegin(unittest.TestCase):

    def test_begin_packet_byte_layout(self):
        pack = _make_pack()
        path = _write_bin(pack)
        try:
            expected_crc = binascii.crc32(pack) & 0xFFFFFFFF
            hid = _flash_hid(pack)
            flash_fontpack(hid, path)
            begin = hid.send_and_read.call_args_list[0][0][0]
            self.assertEqual(begin[0], HID_POLYKYBD)
            self.assertEqual(begin[1], CMD_FONTPACK_BEGIN)
            size_field = struct.unpack_from('<I', bytes(begin), 2)[0]
            crc_field  = struct.unpack_from('<I', bytes(begin), 6)[0]
            self.assertEqual(size_field, len(pack))
            self.assertEqual(crc_field, expected_crc)   # whole-pack transport CRC
        finally:
            os.unlink(path)

    def test_begin_poll_repolls_until_ready(self):
        pack = _make_pack()
        path = _write_bin(pack)
        n = _chunks(pack)
        try:
            hid = _make_hid(
                [(True, _poll_reply(CMD_FONTPACK_BEGIN))] * 2 +
                [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
                [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * n +
                [(True, _ack_reply(CMD_FONTPACK_COMMIT))]
            )
            with patch('polyhost.device.hid_fontpack.time.sleep'):
                ok, msg, _st = flash_fontpack(hid, path)
            self.assertTrue(ok, msg)
            for i in range(3):
                self.assertEqual(hid.send_and_read.call_args_list[i][0][0][1], CMD_FONTPACK_BEGIN)
        finally:
            os.unlink(path)

    def test_begin_usb_dropout_triggers_reconnect(self):
        pack = _make_pack()
        path = _write_bin(pack)
        n = _chunks(pack)
        try:
            hid = _make_hid(
                [(False, bytearray(64))] +
                [(True, _status_reply(1, FONTPACK_ABI_VERSION, 1, 1))] +   # asked again
                [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
                [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * n +
                [(True, _ack_reply(CMD_FONTPACK_COMMIT))],
                reconnect=True,
            )
            ok, msg, _st = flash_fontpack(hid, path)
            self.assertTrue(ok, msg)
            hid.wait_for_reconnect.assert_called_once_with(timeout_s=30)
        finally:
            os.unlink(path)

    def test_a_reconnect_to_a_keyboard_on_another_abi_sends_no_second_begin(self):
        # The reconnect opens the first PolyKybd on the bus. When that one reports
        # another pack ABI (or nothing), BEGIN, which erases the slot, is not sent.
        path = _write_bin(_make_pack())
        try:
            for status in ((True, _status_reply(1, FONTPACK_ABI_VERSION - 1, 1, 1)),
                           (False, bytearray(64))):
                with self.subTest(status=status[0]):
                    hid = _make_hid([(False, bytearray(64)), status], reconnect=True)
                    ok, msg, st = flash_fontpack(hid, path)
                    self.assertFalse(ok)
                    self.assertEqual(st, "begin")
                    self.assertIn("after the reconnect", msg)
                    self.assertEqual(hid.send_and_read.call_count, 2)   # BEGIN once, STATUS once
        finally:
            os.unlink(path)

    def test_begin_nack_returns_false(self):
        path = _write_bin(_make_pack())
        try:
            hid = _make_hid([(True, _nack_reply(CMD_FONTPACK_BEGIN))])
            ok, msg, _st = flash_fontpack(hid, path)
            self.assertFalse(ok)
            self.assertIn('BEGIN', msg)
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# flash_fontpack -- CHUNK
# ---------------------------------------------------------------------------

class TestFlashFontpackChunks(unittest.TestCase):

    def test_correct_chunk_count_and_offsets(self):
        pack = _make_pack()          # 280 B = 5 chunks
        path = _write_bin(pack)
        try:
            hid = _flash_hid(pack)
            ok, _, _st = flash_fontpack(hid, path)
            self.assertTrue(ok)
            self.assertEqual(hid.send_and_read.call_count, 7)   # 1 BEGIN + 5 + 1 COMMIT
            for i in range(5):
                pkt = hid.send_and_read.call_args_list[1 + i][0][0]
                self.assertEqual(pkt[1], CMD_FONTPACK_CHUNK)
                self.assertEqual(struct.unpack_from('<I', bytes(pkt), 2)[0], i * FONTPACK_CHUNK_SIZE)
        finally:
            os.unlink(path)

    def test_partial_last_chunk_padded_with_ff(self):
        pack = _make_pack(body=b'\xAB' * 249)   # 281 B -> 6 chunks; last has 1 real byte
        path = _write_bin(pack)
        try:
            hid = _flash_hid(pack)
            flash_fontpack(hid, path)
            last = hid.send_and_read.call_args_list[6][0][0]
            self.assertEqual(bytes(last[6:7]), pack[280:281])
            self.assertEqual(bytes(last[7:6 + FONTPACK_CHUNK_SIZE]), b'\xff' * 55)
        finally:
            os.unlink(path)

    def test_chunk_nack_with_resume_rewinds(self):
        pack = _make_pack()          # 5 chunks
        path = _write_bin(pack)
        n = _chunks(pack)
        sent = []

        def nack_resume(resume):
            buf = _nack_reply(CMD_FONTPACK_CHUNK)
            struct.pack_into('<I', buf, 3, resume)
            return buf

        replies = iter(
            [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
            [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * 3 +
            [(True, nack_resume(1 * FONTPACK_CHUNK_SIZE))] +
            [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * (n - 1) +
            [(True, _ack_reply(CMD_FONTPACK_COMMIT))]
        )

        def side_effect(pkt, timeout):
            if pkt[1] == CMD_FONTPACK_CHUNK:
                sent.append(struct.unpack_from('<I', pkt, 2)[0])
            return next(replies)

        try:
            with patch('polyhost.device.hid_fontpack.time.sleep'):
                hid = MagicMock()
                hid.send_and_read.side_effect = side_effect
                ok, _, _st = flash_fontpack(hid, path)
            self.assertTrue(ok)
            self.assertEqual(sent, [0, 56, 112, 168, 56, 112, 168, 224])
        finally:
            os.unlink(path)

    def test_chunk_fails_after_attempts_with_cleanup(self):
        path = _write_bin(_make_pack())
        try:
            with patch('polyhost.device.hid_fontpack.time.sleep'):
                hid = _make_hid(
                    [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
                    [(True, _nack_reply(CMD_FONTPACK_CHUNK))] * 8 +
                    [(True, _nack_reply(CMD_FONTPACK_COMMIT))]   # cleanup commit
                )
                ok, msg, _st = flash_fontpack(hid, path)
            self.assertFalse(ok)
            self.assertIn('CHUNK', msg)
            self.assertEqual(hid.send_and_read.call_count, 10)  # 1 + 8 + cleanup
            self.assertEqual(hid.send_and_read.call_args_list[-1][0][0][1], CMD_FONTPACK_COMMIT)
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# flash_fontpack -- COMMIT (terminal; no apply)
# ---------------------------------------------------------------------------

class TestClassifyCommitReply(unittest.TestCase):
    """The COMMIT status classifier — the seam that stopped a dropped split-link ACK
    being reported as a CRC mismatch (field 2026-08-17)."""

    def test_known_statuses(self):
        for byte, expect in ((b'.', COMMIT_OK), (b'R', COMMIT_REJECTED),
                             (b'L', COMMIT_NO_SLAVE), (b'!', COMMIT_UNSPEC)):
            with self.subTest(byte=byte):
                reply = _commit_status_reply(CMD_FONTPACK_COMMIT, byte)
                self.assertEqual(classify_commit_reply(True, reply), expect)

    def test_an_unknown_status_is_never_success(self):
        # A future firmware status must degrade to "unspecified", not to OK.
        reply = _commit_status_reply(CMD_FONTPACK_COMMIT, b'Z')
        self.assertEqual(classify_commit_reply(True, reply), COMMIT_UNSPEC)

    def test_missing_and_short_replies(self):
        self.assertEqual(classify_commit_reply(False, None), COMMIT_NO_REPLY)
        self.assertEqual(classify_commit_reply(True, None), COMMIT_NO_REPLY)
        self.assertEqual(classify_commit_reply(True, bytearray(2)), COMMIT_NO_REPLY)

    def test_each_failure_gets_its_own_wording(self):
        texts = {st: commit_error_text(st, "font pack")
                 for st in (COMMIT_REJECTED, COMMIT_NO_SLAVE, COMMIT_UNSPEC, COMMIT_NO_REPLY)}
        self.assertEqual(len(set(texts.values())), 4)     # no two share a message
        # Only the genuine data failure may mention the CRC — blaming it for a link
        # drop is the exact mistake this split exists to prevent.
        self.assertIn("CRC", texts[COMMIT_REJECTED])
        self.assertNotIn("CRC", texts[COMMIT_NO_SLAVE])
        self.assertIn("font pack", texts[COMMIT_NO_SLAVE])


class TestFlashFontpackCommit(unittest.TestCase):

    def test_commit_packet_format(self):
        pack = _make_pack()
        path = _write_bin(pack)
        try:
            hid = _flash_hid(pack)
            flash_fontpack(hid, path)
            commit = hid.send_and_read.call_args_list[-1][0][0]
            self.assertEqual(commit[0], HID_POLYKYBD)
            self.assertEqual(commit[1], CMD_FONTPACK_COMMIT)
        finally:
            os.unlink(path)

    def test_commit_reads_content_version_from_reply(self):
        pack = _make_pack(content_version=99)
        path = _write_bin(pack)
        n = _chunks(pack)
        try:
            commit_reply = _ack_reply(CMD_FONTPACK_COMMIT, struct.pack('<H', 99))
            hid = _make_hid(
                [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
                [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * n +
                [(True, commit_reply)]
            )
            ok, msg, _st = flash_fontpack(hid, path)
            self.assertTrue(ok)
            self.assertIn('v99', msg)
        finally:
            os.unlink(path)

    def _commit_flash(self, commit_replies, pack=None):
        """Flash a pack whose COMMIT answers with `commit_replies` in order."""
        pack = pack if pack is not None else _make_pack()
        path = _write_bin(pack)
        n = _chunks(pack)
        try:
            hid = _make_hid(
                [(True, _ack_reply(CMD_FONTPACK_BEGIN))] +
                [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * n +
                list(commit_replies)
            )
            return (*flash_fontpack(hid, path), hid)
        finally:
            os.unlink(path)

    @staticmethod
    def _commit_count(hid):
        return sum(1 for c in hid.send_and_read.call_args_list
                   if c[0][0][1] == CMD_FONTPACK_COMMIT)

    def test_commit_nack_returns_false(self):
        # Legacy '!' — one byte for every failure. Retried (the host cannot tell a
        # link drop from a data problem), then reported as unspecified.
        ok, msg, st, hid = self._commit_flash(
            [(True, _nack_reply(CMD_FONTPACK_COMMIT))] * _COMMIT_ATTEMPTS)
        self.assertFalse(ok)
        self.assertIn('COMMIT', msg)
        self.assertEqual(st, COMMIT_UNSPEC)

    def test_commit_rejected_is_not_retried(self):
        # 'R' = the keyboard refused the staged image. Asking again cannot change
        # that, so it must fail on the FIRST reply rather than burn two more.
        ok, msg, st, hid = self._commit_flash(
            [(True, _commit_status_reply(CMD_FONTPACK_COMMIT, b'R'))])
        self.assertFalse(ok)
        self.assertEqual(st, COMMIT_REJECTED)
        self.assertEqual(self._commit_count(hid), 1)
        self.assertIn('rejected', msg.lower())

    def test_commit_slave_unconfirmed_is_retried_then_reported(self):
        # 'L' = the master committed, the slave never ACKed. Re-sending COMMIT is
        # free and usually clears it, so the host retries before giving up — and the
        # message must NOT blame the CRC (the bug this status exists to fix).
        ok, msg, st, hid = self._commit_flash(
            [(True, _commit_status_reply(CMD_FONTPACK_COMMIT, b'L'))] * _COMMIT_ATTEMPTS)
        self.assertFalse(ok)
        self.assertEqual(st, COMMIT_NO_SLAVE)
        self.assertEqual(self._commit_count(hid), _COMMIT_ATTEMPTS)
        self.assertNotIn('CRC', msg)
        self.assertIn('other half', msg)

    def test_commit_retry_recovers_a_dropped_ack(self):
        # The field failure: the data was fine and only the confirmation was lost.
        # One retry turns it into a plain success — no re-stream of the pack.
        pack = _make_pack(content_version=7)
        ok, msg, st, hid = self._commit_flash(
            [(True, _commit_status_reply(CMD_FONTPACK_COMMIT, b'L')),
             (True, _ack_reply(CMD_FONTPACK_COMMIT, struct.pack('<H', 7)))],
            pack=pack)
        self.assertTrue(ok)
        self.assertEqual(st, COMMIT_OK)
        self.assertEqual(self._commit_count(hid), 2)
        # The pack itself was sent exactly once.
        self.assertEqual(sum(1 for c in hid.send_and_read.call_args_list
                             if c[0][0][1] == CMD_FONTPACK_BEGIN), 1)

    def test_commit_no_reply_is_retried(self):
        ok, msg, st, hid = self._commit_flash([(False, None)] * _COMMIT_ATTEMPTS)
        self.assertFalse(ok)
        self.assertEqual(st, COMMIT_NO_REPLY)
        self.assertEqual(self._commit_count(hid), _COMMIT_ATTEMPTS)

    def test_no_apply_step_after_commit(self):
        # COMMIT is terminal for a font pack — there must be no extra send and no
        # reconnect wait (unlike firmware apply).
        pack = _make_pack()
        path = _write_bin(pack)
        try:
            hid = _flash_hid(pack)
            ok, _, _st = flash_fontpack(hid, path)
            self.assertTrue(ok)
            hid.wait_for_reconnect.assert_not_called()
            self.assertEqual(hid.send_and_read.call_count, 1 + _chunks(pack) + 1)
        finally:
            os.unlink(path)


# ---------------------------------------------------------------------------
# flash_fontpack -- cancellation + progress
# ---------------------------------------------------------------------------

class TestFlashFontpackCancellationProgress(unittest.TestCase):

    def test_cancel_mid_stream_sends_cleanup_commit(self):
        pack = _make_pack(body=b'\x42' * (FONTPACK_CHUNK_SIZE * 10))
        path = _write_bin(pack)
        try:
            cancel_flag = [False]
            calls = [0]

            def side_effect(pkt, timeout):
                calls[0] += 1
                if calls[0] == 1:
                    return True, _ack_reply(CMD_FONTPACK_BEGIN)
                if calls[0] == 4:
                    cancel_flag[0] = True
                return True, _ack_reply(CMD_FONTPACK_CHUNK)

            hid = MagicMock()
            hid.send_and_read.side_effect = side_effect
            ok, msg, _st = flash_fontpack(hid, path, cancel_flag=cancel_flag)
            self.assertFalse(ok)
            self.assertIn('cancel', msg.lower())
            self.assertEqual(calls[0], 5)   # BEGIN + 3 chunks + cleanup COMMIT
        finally:
            os.unlink(path)

    def test_progress_starts_0_ends_100(self):
        pack = _make_pack()
        path = _write_bin(pack)
        try:
            hid = _flash_hid(pack)
            pcts = []
            flash_fontpack(hid, path, progress_cb=lambda pct, m: pcts.append(pct))
            self.assertEqual(pcts[0], 0)
            self.assertEqual(pcts[-1], 100)
        finally:
            os.unlink(path)

    def test_progress_never_decreases(self):
        pack = _make_pack(body=b'\xCC' * (FONTPACK_CHUNK_SIZE * 200))
        path = _write_bin(pack)
        try:
            hid = _flash_hid(pack)
            pcts = []
            flash_fontpack(hid, path, progress_cb=lambda pct, m: pcts.append(pct))
            for a, b in zip(pcts, pcts[1:]):
                self.assertLessEqual(a, b)
        finally:
            os.unlink(path)


class TestIdVersionBlock(unittest.TestCase):
    """parse_id_version_block: the per-bundle versions appended to GET_ID (cmd 6)."""

    @staticmethod
    def _reply(name=b"P\x06.Split72 0.8.50 P6 HW2 ", versions=None, pad_to=64):
        raw = bytearray(name) + b"\x00"
        if versions is not None:
            raw += b"V" + bytes([len(versions)])
            for v in versions:
                raw += struct.pack("<H", v)
        raw += b"\x00" * max(0, pad_to - len(raw))
        return bytes(raw)

    def test_parses_versions_in_order(self):
        got = parse_id_version_block(self._reply(versions=[1, 0, 3, 65535, 2, 7]))
        self.assertEqual(got, {0: 1, 1: 0, 2: 3, 3: 65535, 4: 2, 5: 7})

    def test_absent_block_is_empty(self):           # pre-v6 firmware: no 'V' block
        self.assertEqual(parse_id_version_block(self._reply(versions=None)), {})

    def test_fresh_boot_marker_does_not_disturb_block(self):
        r = bytearray(self._reply(versions=[5, 6]))
        r[2] = ord("*")                              # fresh-boot marker on byte 2
        self.assertEqual(parse_id_version_block(bytes(r)), {0: 5, 1: 6})

    def test_truncated_block_is_empty(self):         # count says 4 but bytes run out
        raw = b"P\x06.Split72 0.8.50 P6 HW2 \x00V\x04\x01\x00"
        self.assertEqual(parse_id_version_block(raw), {})


class TestIdAnimStateBlock(unittest.TestCase):
    """parse_id_anim_state: the ['A'][u8] block (v28), after 'V' and 'G'."""

    @staticmethod
    def _reply(anim=None):
        raw = bytearray(b"P\x06.Split72 1.10.3 P28 HW0x0320 ") + b"\x00"
        raw += b"V" + bytes([9]) + b"".join(struct.pack("<H", v) for v in range(9))
        raw += b"G" + struct.pack("<H", 7)
        if anim is not None:
            raw += bytes([ord("A"), anim])
        raw += b"\x00" * max(0, 64 - len(raw))
        return bytes(raw)

    def test_each_state_is_read_after_the_g_block(self):
        for state in (ANIM_NONE, ANIM_INTRO, ANIM_IDLE):
            with self.subTest(state=state):
                self.assertEqual(parse_id_anim_state(self._reply(state)), state)

    def test_absent_block_is_none(self):
        self.assertIsNone(parse_id_anim_state(self._reply()))

    def test_the_older_blocks_still_parse_with_it(self):
        r = self._reply(ANIM_INTRO)
        self.assertEqual(parse_id_state_generation(r), 7)
        self.assertEqual(parse_id_version_block(r), {i: i for i in range(9)})


class TestIdStateGenerationBlock(unittest.TestCase):
    """parse_id_state_generation: the ['G'][u16] block appended to GET_ID (cmd 6)."""

    @staticmethod
    def _reply(name=b"P\x06.Split72 0.19.1 P16 HW0x0320 ", versions=None, gen=None,
               gen_first=False, pad_to=64):
        """Build a GET_ID reply. `gen_first` deliberately builds the WRONG order, so a
        test can pin that the firmware must not emit it that way."""
        raw = bytearray(name) + b"\x00"
        g = b"" if gen is None else b"G" + struct.pack("<H", gen)
        v = b""
        if versions is not None:
            v = b"V" + bytes([len(versions)]) + b"".join(struct.pack("<H", x) for x in versions)
        raw += (g + v) if gen_first else (v + g)
        raw += b"\x00" * max(0, pad_to - len(raw))
        return bytes(raw)

    def test_parses_the_generation_after_the_version_block(self):
        r = self._reply(versions=[1, 2, 3, 4, 5, 6, 7, 8], gen=1234)
        self.assertEqual(parse_id_state_generation(r), 1234)

    def test_absent_block_is_none_not_zero(self):
        # Older firmware has no block at all. None must stay distinguishable from a
        # real generation of 0, or a caller reads "no support" as "nothing changed".
        self.assertIsNone(parse_id_state_generation(self._reply(versions=[1, 2])))
        self.assertEqual(parse_id_state_generation(self._reply(versions=[1, 2], gen=0)), 0)

    def test_found_even_when_the_version_block_is_absent(self):
        # The firmware drops the 'V' block rather than truncating if it does not fit.
        self.assertEqual(parse_id_state_generation(self._reply(gen=7)), 7)

    def test_the_version_block_still_parses_with_a_generation_appended(self):
        r = self._reply(versions=[1, 0, 3], gen=99)
        self.assertEqual(parse_id_version_block(r), {0: 1, 1: 0, 2: 3})

    def test_the_generation_block_must_not_be_PREPENDED(self):
        """⚠️ The regression this ordering exists to prevent.

        A host older than the 'G' block finds the font-pack versions POSITIONALLY --
        'V' at exactly nul+1 -- so a firmware that emitted G first would make every
        deployed host read "no bundles on the device" and re-flash all eight on every
        connect. Asserting the BYTE LAYOUT pins that for readers this suite cannot
        import.
        """
        good = self._reply(versions=[1, 2], gen=5)
        nul = good.index(b"\x00", 3)
        self.assertEqual(good[nul + 1], ord("V"))

        bad = self._reply(versions=[1, 2], gen=5, gen_first=True)
        nul = bad.index(b"\x00", 3)
        self.assertEqual(bad[nul + 1], ord("G"))
        # This host walks the blocks and so survives either order...
        self.assertEqual(parse_id_state_generation(bad), 5)
        # ...which is exactly why the layout, not the parser, is what has to be pinned.

    def test_a_truncated_generation_block_is_none(self):
        raw = b"P\x06.Split72 0.19.1 P16 HW0x0320 \x00G\x01"   # one byte short
        self.assertIsNone(parse_id_state_generation(raw))

    def test_an_unknown_block_stops_the_walk(self):
        # Unknown tags carry no length, so nothing behind one is reachable. This is
        # why the blocks are append-only.
        raw = bytearray(b"P\x06.Split72 0.19.1 P16 HW0x0320 \x00")
        raw += b"Z\x01\x02" + b"G" + struct.pack("<H", 42)
        raw += b"\x00" * (64 - len(raw))
        self.assertIsNone(parse_id_state_generation(bytes(raw)))

    def test_the_fresh_boot_marker_does_not_disturb_the_block(self):
        r = bytearray(self._reply(versions=[5, 6], gen=11))
        r[2] = ord("*")
        self.assertEqual(parse_id_state_generation(bytes(r)), 11)


class TestDecideStaleBundles(unittest.TestCase):
    _SHIPPED = [
        {"id": "symbol", "index": 0, "content_version": 2},
        {"id": "emoji",  "index": 5, "content_version": 3},
    ]

    def test_flashes_only_behind(self):
        stale = decide_stale_bundles({0: 2, 5: 1}, self._SHIPPED)
        self.assertEqual([b["id"] for b in stale], ["emoji"])

    def test_missing_index_is_zero(self):            # absent on device == version 0
        stale = decide_stale_bundles({}, self._SHIPPED)
        self.assertEqual([b["index"] for b in stale], [0, 5])

    def test_up_to_date_is_empty(self):
        self.assertEqual(decide_stale_bundles({0: 9, 5: 9}, self._SHIPPED), [])


class TestValidateDoomwad(unittest.TestCase):
    """WHX game-data validation for the doom easter egg install (DOOMWAD target)."""

    def test_valid_whx_accepted(self):
        from polyhost.device.hid_fontpack import validate_doomwad
        ok, msg = validate_doomwad(b"IWHX" + b"\x00" * 100)
        self.assertTrue(ok, msg)

    def test_bad_magic_rejected(self):
        from polyhost.device.hid_fontpack import validate_doomwad
        ok, msg = validate_doomwad(b"IWAD" + b"\x00" * 100)   # a plain WAD is not a WHX
        self.assertFalse(ok)
        self.assertIn("magic", msg)

    def test_too_small_rejected(self):
        from polyhost.device.hid_fontpack import validate_doomwad
        ok, _ = validate_doomwad(b"IWH")
        self.assertFalse(ok)

    def test_too_large_rejected(self):
        from polyhost.device.hid_fontpack import validate_doomwad, DOOMWAD_MAX_SIZE
        ok, msg = validate_doomwad(b"IWHX" + b"\x00" * DOOMWAD_MAX_SIZE)
        self.assertFalse(ok)
        self.assertIn("large", msg)

    def test_doomwad_bundle_id_matches_firmware(self):
        # FONTPACK_BUNDLE_DOOMWAD in qmk lib/drivers/fw_staging.h — keep in lockstep.
        from polyhost.device.hid_fontpack import DOOMWAD_BUNDLE_ID
        self.assertEqual(DOOMWAD_BUNDLE_ID, 0x7F)

    def test_flash_helpers_accept_bytes(self):
        # install_* passes the already-read (and validated) bytes straight
        # through, so the file is read once — invalid bytes must be rejected
        # before any HID traffic (hid=None would explode otherwise).
        from polyhost.device.hid_fontpack import flash_doomwad, flash_doompack
        ok, msg, _st = flash_doomwad(None, b"IWAD" + b"\x00" * 100)
        self.assertFalse(ok)
        self.assertIn("magic", msg)
        ok, msg, _st = flash_doompack(None, b"NOPE" + b"\x00" * 100)
        self.assertFalse(ok)
        self.assertIn("magic", msg)


class TestValidateDoompack(unittest.TestCase):
    """PlyX engine-pack validation for the doom easter egg install (DOOMPACK target)."""

    def test_valid_plyx_accepted(self):
        from polyhost.device.hid_fontpack import validate_doompack
        ok, msg = validate_doompack(b"PlyX" + b"\x00" * 100)
        self.assertTrue(ok, msg)

    def test_bad_magic_rejected(self):
        from polyhost.device.hid_fontpack import validate_doompack
        ok, msg = validate_doompack(b"PlyF" + b"\x00" * 100)   # a font pack is not an engine pack
        self.assertFalse(ok)
        self.assertIn("magic", msg)

    def test_too_small_rejected(self):
        from polyhost.device.hid_fontpack import validate_doompack
        ok, _ = validate_doompack(b"PlyX" + b"\x00" * 10)   # below the 64-byte header
        self.assertFalse(ok)

    def test_too_large_rejected(self):
        from polyhost.device.hid_fontpack import validate_doompack, DOOMPACK_MAX_SIZE
        ok, msg = validate_doompack(b"PlyX" + b"\x00" * DOOMPACK_MAX_SIZE)
        self.assertFalse(ok)
        self.assertIn("large", msg)

    def test_doompack_bundle_id_matches_firmware(self):
        # FONTPACK_BUNDLE_DOOMPACK in qmk lib/drivers/fw_staging.h — keep in lockstep.
        from polyhost.device.hid_fontpack import DOOMPACK_BUNDLE_ID
        self.assertEqual(DOOMPACK_BUNDLE_ID, 0x7E)


# ---------------------------------------------------------------------------
# _stream_slot over the bulk pipe (pipe_port given)
# ---------------------------------------------------------------------------

class TestFlashFontpackOverThePipe(unittest.TestCase):
    """The CHUNK phase of a resource flash over the bulk pipe: no HID chunk is
    sent, and the HID loop continues from the keyboard's cursor when the pipe
    stops or predates FW_CHUNK. Same contract as the firmware update's."""

    def setUp(self):
        from tests.device.bulk_pipe_test import FakeSerial
        from polyhost.device import bulk_pipe
        self.bulk_pipe = bulk_pipe
        self.FakeSerial = FakeSerial
        # 236 * 2 + 100 bytes: three pipe frames, the last one partial.
        self.pack = _make_pack(body=b'\x5a' * (236 * 2 + 100 - 32))
        self.path = _write_bin(self.pack)

    def tearDown(self):
        os.unlink(self.path)

    def test_chunks_go_over_the_pipe_and_not_over_hid(self):
        fake = self.FakeSerial(image_size=len(self.pack))
        hid = _make_hid([(True, _ack_reply(CMD_FONTPACK_BEGIN)), (True, _ack_reply(CMD_FONTPACK_COMMIT))])
        with patch.object(self.bulk_pipe, "open_port", lambda port: fake):
            ok, msg, _st = flash_fontpack(hid, self.path, pipe_port="/dev/ttyACM9")
        self.assertTrue(ok, msg)
        self.assertEqual(bytes(fake.staged), self.pack)
        self.assertTrue(fake.closed)
        cmds = [c.args[0][1] for c in hid.send_and_read.call_args_list]
        self.assertEqual(cmds, [CMD_FONTPACK_BEGIN, CMD_FONTPACK_COMMIT])

    def test_no_pipe_port_sends_every_chunk_over_hid(self):
        # The HID path is the fallback and what dev_force_hid_link selects (the
        # core then passes None): nothing opens a serial port.
        hid = _flash_hid(self.pack)
        with patch.object(self.bulk_pipe, "open_port") as open_port:
            ok, msg, _st = flash_fontpack(hid, self.path, pipe_port=None)
        self.assertTrue(ok, msg)
        open_port.assert_not_called()
        cmds = [c.args[0][1] for c in hid.send_and_read.call_args_list]
        self.assertEqual(cmds.count(CMD_FONTPACK_CHUNK), _chunks(self.pack))

    def test_old_pipe_protocol_falls_back_to_hid_for_the_whole_pack(self):
        fake = self.FakeSerial(image_size=len(self.pack), proto=1)
        hid = _flash_hid(self.pack)
        with patch.object(self.bulk_pipe, "open_port", lambda port: fake):
            ok, msg, _st = flash_fontpack(hid, self.path, pipe_port="/dev/ttyACM9")
        self.assertTrue(ok, msg)
        self.assertEqual(fake.fw_frames, 0)
        cmds = [c.args[0][1] for c in hid.send_and_read.call_args_list]
        self.assertEqual(cmds.count(CMD_FONTPACK_CHUNK), _chunks(self.pack))

    def test_unopenable_port_falls_back_to_hid(self):
        def boom(port):
            raise OSError("busy")
        hid = _flash_hid(self.pack)
        with patch.object(self.bulk_pipe, "open_port", boom):
            ok, msg, _st = flash_fontpack(hid, self.path, pipe_port="/dev/ttyACM9")
        self.assertTrue(ok, msg)

    def test_pipe_that_stops_mid_stream_hands_the_rest_to_hid_from_the_cursor(self):
        # The keyboard answers the first frame and then goes quiet on the pipe:
        # HID continues from offset 236, so the chunk offsets are NOT multiples
        # of 56 (the firmware only requires the cursor).
        clock = [0.0]

        def fake_clock():
            clock[0] += 0.5
            return clock[0]

        fake = self.FakeSerial(image_size=len(self.pack), drop_fw_frames=set(range(2, 100)))
        rest = len(self.pack) - 236
        n_hid = (rest + FONTPACK_CHUNK_SIZE - 1) // FONTPACK_CHUNK_SIZE
        hid = _make_hid([(True, _ack_reply(CMD_FONTPACK_BEGIN))]
                        + [(True, _ack_reply(CMD_FONTPACK_CHUNK))] * n_hid
                        + [(True, _ack_reply(CMD_FONTPACK_COMMIT))])
        with patch.object(self.bulk_pipe, "open_port", lambda port: fake), \
             patch("polyhost.device.bulk_pipe.time.monotonic", fake_clock):
            ok, msg, _st = flash_fontpack(hid, self.path, pipe_port="/dev/ttyACM9")
        self.assertTrue(ok, msg)
        chunk_calls = [c.args[0] for c in hid.send_and_read.call_args_list
                       if c.args[0][1] == CMD_FONTPACK_CHUNK]
        offsets = [struct.unpack_from("<I", bytes(p), 2)[0] for p in chunk_calls]
        self.assertEqual(offsets, [236 + k * FONTPACK_CHUNK_SIZE for k in range(n_hid)])
        tail = rest - (n_hid - 1) * FONTPACK_CHUNK_SIZE
        self.assertEqual(bytes(chunk_calls[-1][6:6 + tail]),
                         self.pack[236 + (n_hid - 1) * FONTPACK_CHUNK_SIZE:])

    def test_hid_rewind_to_an_offset_off_the_chunk_grid_is_honoured(self):
        # After a pipe stop the HID loop runs on offsets, so a NACK that names a
        # cursor between chunk boundaries rewinds to exactly that byte. The fake
        # answers by command, so COMMIT gets its own reply and nothing is left
        # over: the chunk offsets and the single COMMIT are asserted exactly.
        pack = self.pack
        sent, cmds = [], []
        nacked = [False]

        def nack_resume(resume):
            buf = _nack_reply(CMD_FONTPACK_CHUNK)
            struct.pack_into('<I', buf, 3, resume)
            return buf

        def side_effect(pkt, timeout):
            cmds.append(pkt[1])
            if pkt[1] == CMD_FONTPACK_CHUNK:
                sent.append(struct.unpack_from('<I', pkt, 2)[0])
                if len(sent) == 4 and not nacked[0]:
                    nacked[0] = True
                    return True, nack_resume(100)
            return True, _ack_reply(pkt[1])

        with patch('polyhost.device.hid_fontpack.time.sleep'):
            hid = MagicMock()
            hid.send_and_read.side_effect = side_effect
            ok, msg, _st = flash_fontpack(hid, self.path, pipe_port=None)
        self.assertTrue(ok, msg)
        after = [100 + 56 * k for k in range((len(pack) - 100 + 55) // 56)]
        self.assertEqual(sent, [0, 56, 112, 168] + after)
        self.assertEqual(cmds[0], CMD_FONTPACK_BEGIN)
        self.assertEqual(cmds[-1], CMD_FONTPACK_COMMIT)
        self.assertEqual(cmds.count(CMD_FONTPACK_COMMIT), 1)

    def test_cancel_during_the_pipe_stream_cleans_up(self):
        # The cancel lands once BEGIN was answered, so the stream is what sees it
        # (a cancel before BEGIN returns before any port is opened).
        fake = self.FakeSerial(image_size=len(self.pack))
        cancel = [False]
        replies = iter([(True, _ack_reply(CMD_FONTPACK_BEGIN)), (True, _ack_reply(CMD_FONTPACK_COMMIT))])

        def side_effect(pkt, timeout):
            if pkt[1] == CMD_FONTPACK_BEGIN:
                cancel[0] = True
            return next(replies)

        hid = MagicMock()
        hid.send_and_read.side_effect = side_effect
        with patch.object(self.bulk_pipe, "open_port", lambda port: fake):
            ok, msg, status = flash_fontpack(hid, self.path, pipe_port="/dev/ttyACM9", cancel_flag=cancel)
        self.assertFalse(ok)
        self.assertEqual(status, "cancelled")
        self.assertTrue(fake.closed)
        # The abort COMMIT went out so both halves leave fw_up mode.
        self.assertEqual(hid.send_and_read.call_args_list[-1][0][0][1], CMD_FONTPACK_COMMIT)

    def test_game_data_and_engine_pack_take_the_port_too(self):
        from polyhost.device.hid_fontpack import flash_doomwad, flash_doompack, DOOMWAD_MAGIC, DOOMPACK_MAGIC
        for flasher, image in ((flash_doomwad, DOOMWAD_MAGIC + b"\x11" * 60),
                               (flash_doompack, DOOMPACK_MAGIC + b"\x00" * 60)):
            with patch("polyhost.device.hid_fontpack._stream_slot",
                       return_value=(True, "", _ack_reply(CMD_FONTPACK_COMMIT), "ok")) as stream:
                ok, _msg, _st = flasher(MagicMock(), image, pipe_port="/dev/ttyACM9")
            self.assertTrue(ok)
            self.assertEqual(stream.call_args.kwargs["pipe_port"], "/dev/ttyACM9")


class TestSlotAddress(unittest.TestCase):
    """ABI 3: a PlyF with fonts is built for one slot; the host refuses to send it
    to another, where the keyboard would reject it after the whole stream."""

    def test_pack_for_another_slot_is_refused_before_begin(self):
        hid = MagicMock()
        with tempfile.NamedTemporaryFile(suffix=".plyf", delete=False) as f:
            f.write(_make_pack(load_addr=slot_load_addr(0x2000)))
        try:
            ok, msg, status = flash_fontpack(hid, f.name, bundle_id=0)
        finally:
            os.unlink(f.name)
        self.assertFalse(ok)
        self.assertEqual(status, "validate")
        self.assertIn("0x10402000", msg)
        hid.send_and_read.assert_not_called()

    def test_check_slot_address(self):
        ok_info = {"magic": "PlyF", "font_count": 3, "flags": 0, "load_addr": slot_load_addr(4096)}
        self.assertEqual(check_slot_address(ok_info, 4096), "")
        self.assertIn("Rebuild", check_slot_address(ok_info, 8192))
        # No addresses to check: an empty wipe pack, a data bundle, an icon library.
        for info in ({**ok_info, "font_count": 0}, {**ok_info, "flags": 1},
                     {**ok_info, "magic": "PlyI"}):
            self.assertEqual(check_slot_address(info, 8192), "")

    def test_shipped_slot_offset(self):
        self.assertEqual(shipped_slot_offset(0), 4096)   # symbol, the first slot after the directory
        self.assertIsNone(shipped_slot_offset(250))
        with tempfile.TemporaryDirectory() as d:
            missing = os.path.join(d, "bundles.json")
            self.assertIsNone(shipped_slot_offset(0, Path(missing)))



class EmojiDictAbiTest(unittest.TestCase):
    """Pack ABI 4 changed only glyph records; the emoji dictionary (a PlyF data
    bundle, no fonts) keeps EMOJI_DICT_ABI_VERSION 3."""

    def _hdr(self, abi, flags):
        crc = binascii.crc32(b"") & 0xFFFFFFFF
        return struct.pack("<4sHHIIIIII", b"PlyF", abi, flags, 1, 0, 32, 32, crc, 0)

    def test_a_dictionary_at_abi_3_is_accepted(self):
        ok, info = hid_fontpack.parse_fontpack_header(self._hdr(3, hid_fontpack.DATA_FLAG))
        self.assertTrue(ok, info)

    def test_a_font_pack_at_abi_3_is_refused(self):
        ok, info = hid_fontpack.parse_fontpack_header(self._hdr(3, 0))
        self.assertFalse(ok)
        self.assertIn("ABI v3", info["error"])

    def test_a_dictionary_at_abi_4_is_refused(self):
        ok, _ = hid_fontpack.parse_fontpack_header(self._hdr(4, hid_fontpack.DATA_FLAG))
        self.assertFalse(ok)

if __name__ == '__main__':
    unittest.main()
