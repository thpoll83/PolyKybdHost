import binascii
import logging
import os
import struct
import time

from polyhost.device.split_link import split_link_timeout_message
from polyhost.i18n import M_

log = logging.getLogger("PolyHost")

HID_POLYKYBD          = 0x50   # ord('P')
CMD_FW_UP_GET_VERSION = 0x43
CMD_FW_UP_BEGIN       = 0x40
CMD_FW_UP_CHUNK       = 0x41
CMD_FW_UP_COMMIT      = 0x42
CMD_FW_UP_APPLY       = 0x44
CMD_FW_UP_SIGNATURE   = 0x45   # FW-2: 64-byte Ed25519 image signature, sent in 2 parts before COMMIT

# FW_UP_COMMIT status bytes. 'S' is distinct from '!' on purpose: the firmware's
# signature check sits behind the CRC result, so both refusals used to arrive as
# '!' and the user was told "CRC mismatch" when the image was simply unsigned.
# '?' means the keyboard has put an ACCEPT/REJECT prompt on its keycaps and is
# waiting for a physical keypress — re-poll COMMIT until it resolves.
COMMIT_ACK              = ord('.')
COMMIT_REFUSED_UNSIGNED = ord('S')
COMMIT_AWAITING_CONFIRM = ord('?')

# How long to keep re-polling COMMIT while the keyboard shows the prompt. The
# firmware's own window is FW_CONFIRM_WINDOW_MS (60 s) after which it answers 'S'
# by itself; the extra margin only covers the poll cadence, so the host never gives
# up on a decision the keyboard is still willing to accept.
CONFIRM_POLL_TIMEOUT_S = 75.0
CONFIRM_POLL_INTERVAL_S = 1.0

FW_SIG_LEN = 64


# Status and result messages. They stay English here (the log, polyctl and the
# daemon -> GUI events carry them); the flash dialog shows the translation
# through i18n.translate_message(). Module constants on purpose, see M_().
MSG_TOO_SMALL = M_(
    "File is too small ({size} bytes) to be a valid RP2040 firmware image "
    "(expected at least 264 bytes for boot2 + ARM vector table).")
MSG_BAD_BOOT2_CRC = M_(
    "Invalid RP2040 boot2 CRC32 (file has {stored}, computed {computed}). "
    "This does not appear to be a valid RP2040 QMK firmware .bin. "
    "Make sure you select the .bin produced by 'qmk compile', "
    "not a .uf2, .hex, or other format.")
MSG_BAD_VECTOR_TABLE = M_(
    "Invalid ARM vector table: initial SP {sp} is outside RP2040 SRAM ({sram}). "
    "This does not appear to be a valid RP2040 firmware binary.")
MSG_NOT_POLYKYBD = M_(
    "This firmware binary does not appear to be built for PolyKybd. "
    "No PolyKybd identifier string was found in the binary. "
    "Make sure you selected a firmware compiled for "
    "'polykybd/split72' using 'qmk compile'.")
MSG_NO_SIG_FILE = M_(
    "No signature file was found next to this image ({sig}).\n\n"
    "The keyboard will ask you to confirm it physically: every keycap goes "
    "dark except a big A (accept) on the left half and R (reject) on the "
    "right. That is expected for a firmware you built yourself.\n\n"
    "If you meant to flash a release, download its '.sig' file into the "
    "same folder as the '.bin' first.")
MSG_SIG_UNREADABLE = M_("Cannot read {sig}: {error}")
MSG_SIG_WRONG_SIZE = M_(
    "{sig} is {size} bytes, but a signature is exactly {expected}. It will be "
    "ignored and the keyboard will ask you to confirm the image physically.")
MSG_EMPTY = M_("Firmware file is empty.")
MSG_TOO_LARGE = M_("Firmware too large: {size} bytes (max {max_kb} KB).")
MSG_BEGIN = M_("Sending FW_UP_BEGIN — {kb} KB, CRC32 {crc}…")
MSG_ERASING_ELAPSED = M_("{step} — {elapsed}s elapsed…")
MSG_ERASING_RECONNECT = M_("Erasing staging area — keyboard will reconnect when done")
MSG_ERASING_BOTH = M_("Erasing staging area (both halves)")
MSG_BEGIN_TIMED_OUT = M_("FW_UP_BEGIN timed out")
MSG_STAGING_AREA = M_("staging area")
MSG_BEGIN_ERASE_TIMEOUT = M_(
    "FW_UP_BEGIN timed out — keyboard did not finish erasing within 90 s.  "
    "Check the USB cable and try again.")
MSG_BEGIN_NO_RECONNECT = M_(
    "FW_UP_BEGIN failed — keyboard did not reconnect within 30 s.  "
    "Check the USB cable and try again.")
MSG_BEGIN_SLAVE = M_(
    "FW_UP_BEGIN failed — the slave half could not be prepared.\n"
    "Ensure both keyboard halves are connected and powered on.\n"
    "If the slave half has old firmware (without HID firmware update support), it must be\n"
    "flashed manually via UF2 before HID firmware update will work.")
MSG_STAGING_ERASED = M_("Staging erased. Sending {chunks} chunks…")
MSG_CANCELLED = M_("Update cancelled by user.")
MSG_CHUNK = M_("Chunk {n}/{total} ({kb} KB sent)…")
MSG_REWIND = M_(
    "Keyboard halves resynced — rewinding to chunk {n}/{total} "
    "(offset {offset}, resync {resync})…")
MSG_CHUNK_REJECTED = M_("keyboard rejected the chunk")
MSG_CHUNK_NO_REPLY = M_("no reply from the keyboard")
MSG_CHUNK_FAILED = M_(
    "FW_UP_CHUNK failed at offset {offset} after {attempts} attempts — {reason}.\n"
    "Ensure both keyboard halves are connected and running the same firmware, "
    "then try again — the update resumes from scratch and is safe to repeat.")
MSG_CHUNK_RETRY = M_("Chunk {n}/{total} — retry {attempt}/{max_attempts} (waiting {ms} ms)…")
MSG_LINK_SENDING = M_("Sending over the fast link: {kb} KB of {total_kb} KB…")
MSG_LINK_FALLBACK = M_("Fast link stopped ({reason}); continuing over HID from {kb} KB.")
# The {reason} values of MSG_LINK_FALLBACK. bulk_pipe.stream_firmware returns the
# last three as plain strings; registering the same text here is what lets
# translate_message() translate them inside the message.
MSG_LINK_NOT_OPENABLE = M_("port not openable")
MSG_LINK_PROTO_OLD = M_("pipe protocol too old")
MSG_LINK_PORT_ERROR = M_("port error")
MSG_SIG_UNREADABLE_UNSIGNED = M_("Could not read {sig}: {error} — flashing unsigned.")
MSG_SENDING_SIG = M_("Sending image signature…")
MSG_SIG_IGNORED = M_("Ignoring {sig} — expected {expected} bytes, got {size}.")
MSG_VERIFYING = M_("Verifying the staged image (CRC32)…")
MSG_CONFIRM_ON_KEYBOARD = M_(
    "This firmware is not signed. Confirm on the KEYBOARD: press "
    "the highlighted A (accept) or R (reject) key.")
MSG_CONFIRM_TIMEOUT = M_(
    "Timed out waiting for confirmation on the keyboard.\n\n"
    "The keyboard asks for a physical ACCEPT/REJECT because this image "
    "is not validly signed. Start the flash again and press the "
    "highlighted A key on the left half within a minute.")
MSG_SIG_MISMATCH = M_(
    "The keyboard refused this firmware: the signature does not match "
    "the image.\n\n"
    "{sig} is not a valid signature for this .bin. Either the two files come "
    "from different builds, or one of them is damaged — re-download both from "
    "the same release.\n\n"
    "There is deliberately no way to confirm past this on the keyboard: "
    "a signature that fails to verify means the file is not what it "
    "claims to be.")
MSG_UNSIGNED_REFUSED = M_(
    "The keyboard refused this firmware: it is not signed.\n\n"
    "Released firmware ships a matching '.sig' file — download it next to "
    "the .bin and flash again.\n\n"
    "To flash a build you compiled yourself, flash again and press the "
    "highlighted A (accept) key on the keyboard when it asks.")
MSG_COMMIT_CRC = M_("FW_UP_COMMIT failed — CRC mismatch on keyboard. Try again.")
MSG_STAGED_DONE = M_("Done. New firmware staged and verified on the keyboard.")
MSG_STAGED_OK = M_(
    "Firmware staged and verified successfully.\n\n"
    "The new image is stored and CRC-checked on the keyboard, but it is "
    "not active yet — the keyboard is still running its current firmware. "
    "Activating the staged image will be a separate step.")
MSG_SENDING_APPLY = M_("Sending FW_UP_APPLY…")
MSG_APPLY_UNAVAILABLE = M_(
    "Apply is not available.\n\n"
    "The keyboard reported no valid staged image, or this firmware "
    "was built without in-app apply (FW_UP_INAPP_APPLY=no). The "
    "staged image is unchanged.")
MSG_APPLYING = M_("Applying — keyboard is erasing its flash and rebooting…")
MSG_APPLY_NO_RECONNECT = M_(
    "Keyboard did not reconnect within 30 s after apply.\n"
    "If it does not come back on its own, hold BOOTSEL on the "
    "master half and re-flash the .uf2.")
MSG_APPLY_NO_REBOOT = M_(
    "The keyboard acknowledged APPLY but did not reboot within 10 s.\n"
    "The staged image was not applied; the keyboard still runs its "
    "current firmware. Try the apply again.")
MSG_APPLY_DONE = M_("Done. Keyboard reconnected on the applied firmware.")
MSG_APPLIED_OK = M_(
    "Firmware applied — the keyboard rebooted and reconnected.\n\n"
    "Both halves now run the new firmware.")

FW_UP_CHUNK_SIZE  = 56
FW_UP_VERSION_LEN = 16
FW_UP_MAX_SIZE    = 0x1F0000      # ~2 MB hard limit: the staging region minus the 4 KB
                                  # header, the 32 KB self-apply progress log, the 4 KB
                                  # crash-record archive sector (FW_CRASH_LOG_OFFSET), the
                                  # 4 KB handedness stamp (FW_HAND_STAMP_OFFSET) and the
                                  # 8 KB combo store (FW_COMBO_STORE_OFFSET, v33) and the
                                  # 12 KB user language slots (FW_USER_LANG_OFFSET, v41)
                                  # that sit at the top of it. Must match FW_UP_MAX_SIZE in qmk
                                  # .../base/fw_staging.h, where a _Static_assert pins the
                                  # image below the log -- an image that reached the log
                                  # would have its source erased mid-apply, after the CRC
                                  # had already verified it.

# RP2040 memory map constants used for firmware validation
_RP2040_BOOT2_SIZE  = 256
_RP2040_SRAM_BASE   = 0x20000000
_RP2040_SRAM_END    = 0x20042000   # 264 KB SRAM

# Strings embedded in every PolyKybd Split72 QMK binary.
# USB descriptor strings are stored as UTF-16LE.  Two separate entries keep
# the product-name check and the manufacturer check explicit and independently
# evolvable.
_POLYKYBD_SIGNATURES = (
    "PolyKybd".encode('utf-16-le'),   # USB product string  (keyboard_name = "PolyKybd Split72")
    "Poly".encode('utf-16-le'),       # USB manufacturer prefix (manufacturer = "PolyTasten")
    # b'polykybd',           # QMK_KEYBOARD path prefix (ASCII, variant-agnostic) -- commented out: path may change
)


def _crc32_rp2040(data: (bytes, bytearray), seed: int = 0xFFFFFFFF) -> int:
    """CRC32 as implemented in the RP2040 boot ROM.

    Non-reflected MSB-first variant with polynomial 0x04C11DB7 and no final
    XOR.  This is NOT the same as Python's binascii.crc32 (CRC-32/ISO-HDLC),
    which uses a reflected algorithm.  The RP2040 ROM uses this function to
    verify the 256-byte boot2 stage on every cold boot.
    """
    for b in data:
        seed ^= b << 24
        for _ in range(8):
            seed = ((seed << 1) ^ 0x04C11DB7) if (seed & 0x80000000) else (seed << 1)
            seed &= 0xFFFFFFFF
    return seed


def validate_rp2040_firmware(fw_bytes: (bytes, bytearray)) -> tuple[bool, str]:
    """Check that fw_bytes looks like a valid RP2040 QMK .bin image.

    Two checks are performed:
      1. Boot2 CRC32 — the RP2040 ROM verifies bytes [0..251] against the
         CRC32 stored at bytes [252..255] on every cold boot.  Any valid
         .bin produced by 'qmk compile' will pass; .uf2, .hex, and random
         files will not.
      2. Initial stack pointer in the ARM Cortex-M0+ vector table at
         offset 256 must point into RP2040 SRAM.

    The function only needs the first 264 bytes, so callers may pass a
    partial read for an early-exit check before prompting the user.

    Returns (True, '') on success or (False, human-readable error) on
    failure.
    """
    fw = bytes(fw_bytes)

    if len(fw) < _RP2040_BOOT2_SIZE + 8:
        return False, MSG_TOO_SMALL.format(size=len(fw))

    # Boot2 CRC32: bytes [0..251] vs stored little-endian uint32 at [252..255].
    # The RP2040 ROM uses a non-reflected MSB-first CRC32 (_crc32_rp2040),
    # which differs from Python's binascii.crc32 (reflected CRC-32/ISO-HDLC).
    computed_crc = _crc32_rp2040(fw[:252])
    stored_crc   = struct.unpack_from('<I', fw, 252)[0]
    if computed_crc != stored_crc:
        return False, MSG_BAD_BOOT2_CRC.format(stored=f"0x{stored_crc:08X}",
                                               computed=f"0x{computed_crc:08X}")

    # ARM Cortex-M0+ initial SP must point into RP2040 SRAM.
    initial_sp = struct.unpack_from('<I', fw, _RP2040_BOOT2_SIZE)[0]
    if not (_RP2040_SRAM_BASE <= initial_sp <= _RP2040_SRAM_END):
        return False, MSG_BAD_VECTOR_TABLE.format(
            sp=f"0x{initial_sp:08X}",
            sram=f"0x{_RP2040_SRAM_BASE:08X}–0x{_RP2040_SRAM_END:08X}")

    return True, ""


def validate_polykybd_firmware(fw_bytes: (bytes, bytearray)) -> tuple[bool, str]:
    """Check that fw_bytes contains at least one PolyKybd-specific signature.

    QMK embeds the USB product name ("PolyKybd Split72") and manufacturer
    ("PolyTasten") as UTF-16LE USB string descriptors.  The signatures table
    carries one entry per logical check so each can be updated independently.

    The full firmware image must be passed; a 264-byte header is not enough.

    Returns (True, '') on success or (False, human-readable error) on failure.
    """
    fw = bytes(fw_bytes)
    for sig in _POLYKYBD_SIGNATURES:
        if sig in fw:
            return True, ""
    return False, MSG_NOT_POLYKYBD


def check_signature_file(bin_path: str) -> tuple[bool, str]:
    """What sits next to ``bin_path`` signature-wise, as (signed, advisory).

    Called at *selection* time so the answer arrives before a 446 KB transfer and
    before the keyboard goes modal, not after. Until this existed the host said
    nothing at all in the common "no .sig beside the .bin" case, so an unsigned
    flash was indistinguishable from a signed one right up to the moment the
    keycaps turned into a dialog.

    ⚠️ This is a CONVENIENCE, never a security control — it only looks at whether
    the file is there and the right length; the host cannot decide what the
    keyboard will accept, and a host is exactly the thing signing does not trust.
    The verdict that counts is the firmware's, at COMMIT.
    """
    sig_path = bin_path + ".sig"
    if not os.path.exists(sig_path):
        return False, MSG_NO_SIG_FILE.format(sig=os.path.basename(sig_path))
    try:
        size = os.path.getsize(sig_path)
    except OSError as e:
        return False, MSG_SIG_UNREADABLE.format(sig=os.path.basename(sig_path), error=e)
    if size != FW_SIG_LEN:
        return False, MSG_SIG_WRONG_SIZE.format(sig=os.path.basename(sig_path), size=size,
                                                expected=FW_SIG_LEN)
    return True, ""


def get_fw_version(hid) -> tuple[bool, dict]:
    """Query firmware version, binary size and CRC32 from the keyboard (cmd 0x43).

    Returns (True, {'version': str, 'fw_size': int, 'fw_crc': int}) on success.
    Computing the CRC over ~500 KB takes ~200 ms; use a generous timeout.
    """
    pkt = bytearray([HID_POLYKYBD, CMD_FW_UP_GET_VERSION])
    ok, reply = hid.send_and_read(pkt, timeout=5000)
    if not ok or len(reply) < 27:
        return False, {}
    if reply[0] != HID_POLYKYBD or reply[1] != CMD_FW_UP_GET_VERSION or reply[2] != ord('.'):
        return False, {}
    version = bytes(reply[3:3 + FW_UP_VERSION_LEN]).rstrip(b'\x00').decode('utf-8', errors='replace')
    fw_size = struct.unpack_from('<I', bytes(reply), 3 + FW_UP_VERSION_LEN)[0]
    fw_crc  = struct.unpack_from('<I', bytes(reply), 3 + FW_UP_VERSION_LEN + 4)[0]
    return True, {'version': version, 'fw_size': fw_size, 'fw_crc': fw_crc}


def _abort_cleanup(hid) -> None:
    """Best-effort cleanup after a failed/cancelled transfer.

    A started update leaves BOTH halves in fw_up mode: housekeeping is
    suppressed and core1 is halted (no overlay decompression), so without
    cleanup the keyboard appears stuck until it is replugged.  FW_UP_COMMIT's
    fw_staging_finalize() clears fw_up_active and restarts core1 on each half
    unconditionally — its CRC verdict only decides the reply — so sending a
    COMMIT doubles as the abort signal.  The expected '!' (CRC mismatch) reply
    is ignored; the partially-staged image is never marked valid (the staging
    header is only stamped on a CRC match).

    The 'x' marker additionally cancels a pending unsigned-image confirmation, so
    an abort takes the ACCEPT/REJECT prompt off the keycaps instead of leaving the
    board modal for the rest of its 60 s window.  Cancelling is safe to drive over
    HID because it can only ever DENY — accepting stays a physical act.
    """
    try:
        pkt = bytearray([HID_POLYKYBD, CMD_FW_UP_COMMIT, ord('x')])
        hid.send_and_read(pkt, timeout=5000)
    except Exception:   # noqa: BLE001 — cleanup must never mask the original error
        pass


def stream_over_pipe(pipe_port, fw_bytes, report, cancelled, serial_open=None, pct=None):
    """The CHUNK phase over the bulk pipe, for the firmware image and for every
    resource that rides the font-pack transport (the firmware writes a FW_CHUNK
    frame into whatever target the preceding BEGIN selected). Returns
    ``(ok, offset, reason)`` like ``bulk_pipe.stream_firmware``; ``offset`` is
    where HID continues from when the pipe could not finish. A port that cannot
    be opened, or whose firmware predates FW_CHUNK (pipe protocol 2), hands the
    whole image to HID. ``pct(offset)`` maps a byte offset to the caller's
    progress scale; the default is the firmware update's (2..100)."""
    from polyhost.device import bulk_pipe
    fw_size = len(fw_bytes)
    if serial_open is None:
        serial_open = bulk_pipe.open_port
    if pct is None:
        def pct(offset):
            return 2 + int(98 * offset / fw_size)
    try:
        ser = serial_open(pipe_port)
    except Exception as exc:  # noqa: BLE001 — busy or gone: HID carries the image
        log.info("Bulk pipe %s not openable for the firmware chunks (%s): using HID", pipe_port, exc)
        return False, 0, MSG_LINK_NOT_OPENABLE
    try:
        reply = bulk_pipe.request(ser, bulk_pipe.CMD_PING)
        proto = bulk_pipe.parse_ping(reply)["proto"] if reply is not None else 0
        if proto < bulk_pipe.PIPE_PROTO_FW_CHUNK:
            log.info("Bulk pipe %s reports protocol %d, firmware chunks need %d: using HID",
                     pipe_port, proto, bulk_pipe.PIPE_PROTO_FW_CHUNK)
            return False, 0, MSG_LINK_PROTO_OLD
        report(2, MSG_LINK_SENDING.format(kb=0, total_kb=fw_size // 1024))
        shown = [0]

        def _progress(offset):
            if offset - shown[0] >= 16 * 1024 or offset >= fw_size:
                shown[0] = offset
                report(pct(offset),
                       MSG_LINK_SENDING.format(kb=offset // 1024, total_kb=fw_size // 1024))

        t0 = time.monotonic()
        ok, offset, reason = bulk_pipe.stream_firmware(ser, fw_bytes, progress=_progress,
                                                       cancelled=cancelled)
        dt = time.monotonic() - t0
        if ok:
            log.info("Firmware chunks over the bulk pipe: %d bytes in %.1f s (%.0f KB/s)",
                     fw_size, dt, fw_size / 1024 / dt if dt > 0 else 0)
        else:
            log.warning("Bulk pipe stopped at %d of %d bytes after %.1f s: %s; HID continues",
                        offset, fw_size, dt, reason)
        return ok, offset, reason
    except Exception as exc:  # noqa: BLE001 — a vanished port mid-stream is a fallback, not a crash
        log.warning("Bulk pipe %s failed mid-stream (%s): HID continues", pipe_port, exc)
        return False, 0, MSG_LINK_PORT_ERROR
    finally:
        try:
            ser.close()
        except Exception:  # noqa: BLE001
            pass


def flash_firmware(hid, bin_path: str, progress_cb=None, cancel_flag: list = None,
                   pipe_port: str = None) -> tuple[bool, str]:
    """Full HID firmware update flow: BEGIN -> N*CHUNK -> COMMIT.

    Args:
        hid:          HidHelper instance.
        bin_path:     Path to the raw .bin firmware image.
        progress_cb:  Optional callable(percent: int, message: str).
        cancel_flag:  Optional single-element list; set cancel_flag[0] = True to abort.
        pipe_port:    The keyboard's bulk-pipe serial port (``PolyKybd.get_pipe_info()
                      ["port"]``) or None. With one, the chunks go over the pipe
                      (236 bytes per frame, no per-report round trip) and fall back
                      to HID from the keyboard's cursor if the pipe stops; BEGIN,
                      SIGNATURE, COMMIT and APPLY always go over HID.

    Returns:
        (True, success_msg) or (False, error_msg).
    """
    def report(pct, msg):
        if progress_cb:
            progress_cb(pct, msg)

    def cancelled():
        return cancel_flag is not None and cancel_flag[0]

    with open(bin_path, 'rb') as f:
        fw_bytes = f.read()

    fw_size = len(fw_bytes)
    fw_crc  = binascii.crc32(fw_bytes) & 0xFFFFFFFF

    if fw_size == 0:
        return False, MSG_EMPTY
    if fw_size > FW_UP_MAX_SIZE:
        return False, MSG_TOO_LARGE.format(size=fw_size, max_kb=FW_UP_MAX_SIZE // 1024)

    valid, reason = validate_rp2040_firmware(fw_bytes)
    if not valid:
        return False, reason

    valid, reason = validate_polykybd_firmware(fw_bytes)
    if not valid:
        return False, reason

    total_chunks = (fw_size + FW_UP_CHUNK_SIZE - 1) // FW_UP_CHUNK_SIZE
    report(0, MSG_BEGIN.format(kb=fw_size // 1024, crc=f"0x{fw_crc:08X}"))

    # -- FW_UP_BEGIN --
    # Drain stale replies before the first send.
    hid.drain_replies()

    # FW_UP_BEGIN protocol (updated firmware):
    #   reply[2] == '.' → both halves erased and ready, proceed to chunks
    #   reply[2] == '~' → still erasing (slave half deferred erase in progress);
    #                     host should re-poll after a short delay so the QMK main
    #                     loop can keep the split transport alive between polls
    #   reply[2] == '!' → hard error (slave disconnected, old firmware, etc.)
    #   no reply        → USB dropout during master's synchronous flash erase;
    #                     wait for reconnect then re-poll
    #
    # Total timeout: 90 s covers worst-case master erase (~6 s) + slave deferred
    # erase (~8 s) with generous margin.  The 15 s first-send timeout covers the
    # master's synchronous erase phase.
    pkt = bytearray([HID_POLYKYBD, CMD_FW_UP_BEGIN]) + struct.pack('<II', fw_size, fw_crc)
    deadline    = time.monotonic() + 90
    timeout_ms  = 15000   # generous for first send (master erases ~6 s)
    begin_ready = False
    # True while the latest BEGIN reply was '~': the USB half is answering and
    # waiting on the other half. Still True at the deadline means the other half
    # never confirmed — see device/split_link.py.
    polling     = False
    erase_start = time.monotonic()
    # The staging erase (2 MB region) took 10–20 s before the block erase (about 2 s since) and the firmware reports no
    # fine-grained progress, so show elapsed seconds (mirrors the font-pack flash)
    # instead of sitting frozen on a single message.
    def _erasing(msg):
        elapsed = int(time.monotonic() - erase_start)
        report(1, MSG_ERASING_ELAPSED.format(step=msg, elapsed=elapsed))

    while not begin_ready:
        if time.monotonic() > deadline:
            _abort_cleanup(hid)
            if polling:
                return False, split_link_timeout_message(MSG_BEGIN_TIMED_OUT,
                                                         MSG_STAGING_AREA)
            return False, MSG_BEGIN_ERASE_TIMEOUT

        ok, reply = hid.send_and_read(pkt, timeout=timeout_ms)
        timeout_ms = 5000   # shorter for subsequent re-polls

        if not ok or len(reply) < 3:
            # USB dropout (or Windows empty-bytes disconnect) — master may be
            # rebooting after its synchronous flash erase.
            polling = False
            _erasing(MSG_ERASING_RECONNECT)
            if not hid.wait_for_reconnect(timeout_s=30):
                return False, MSG_BEGIN_NO_RECONNECT
            hid.drain_replies()
            # Loop continues — re-poll with the same packet.
        elif reply[2] == ord('.'):
            begin_ready = True
        elif reply[2] == ord('~'):
            polling = True
            # Slave half still erasing (deferred sector-by-sector).  Sleep briefly
            # so the QMK main loop runs and keeps the split transport alive.
            _erasing(MSG_ERASING_BOTH)
            time.sleep(0.3)
            # Loop continues — re-poll.
        else:
            # Explicit '!' NACK — slave can't be prepared (disconnected, old fw, etc.)
            _abort_cleanup(hid)
            hid.close_interface()
            return False, MSG_BEGIN_SLAVE

    report(2, MSG_STAGING_ERASED.format(chunks=total_chunks))

    def _pct(offset):
        return 2 + int(98 * min(offset, fw_size) / fw_size)

    # -- the chunks over the bulk pipe, when the keyboard has one --
    offset = 0
    if pipe_port:
        ok, offset, reason = stream_over_pipe(pipe_port, fw_bytes, report, cancelled)
        if cancelled():
            _abort_cleanup(hid)
            hid.close_interface()
            return False, MSG_CANCELLED
        if not ok:
            report(_pct(offset), MSG_LINK_FALLBACK.format(reason=reason, kb=offset // 1024))
            hid.drain_replies()

    # -- FW_UP_CHUNK x N over HID (all of them, or the rest after the pipe stopped) --
    # The firmware relays each chunk to the slave via the split bridge with an
    # identity-bound reply (the slave echoes its write cursor), so a delivered
    # chunk is delivered for sure.  Two recovery paths remain:
    #   * NACK with a resume offset (bytes 3..6 of the reply): the master
    #     reports the lower of the two halves' write cursors — the stream is
    #     REWOUND to that offset and re-sent from there.  Both halves ACK
    #     duplicate chunks idempotently, so overlap is harmless.
    #   * NACK without a usable resume offset (older firmware sends zeros) or
    #     a timeout: re-send the same chunk with a growing pause, which rides
    #     out slave flash-write blackouts; repeated failure aborts.
    # The loop runs on offsets, not chunk indexes: a chunk may start anywhere
    # (the firmware only requires the keyboard's cursor), which is what lets the
    # HID path continue from where the pipe stopped.
    _CHUNK_TIMEOUT  = 8000
    _CHUNK_ATTEMPTS = 8
    _MAX_REWINDS    = 100
    attempts = 0
    rewinds  = 0
    while offset < fw_size:
        if cancelled():
            _abort_cleanup(hid)
            hid.close_interface()
            return False, MSG_CANCELLED

        i         = offset // FW_UP_CHUNK_SIZE
        raw_chunk = fw_bytes[offset:offset + FW_UP_CHUNK_SIZE]
        padded    = raw_chunk + b'\xff' * (FW_UP_CHUNK_SIZE - len(raw_chunk))
        pkt       = bytearray([HID_POLYKYBD, CMD_FW_UP_CHUNK]) + struct.pack('<I', offset) + padded

        ok, reply = hid.send_and_read(pkt, timeout=_CHUNK_TIMEOUT)
        if ok and len(reply) >= 3 and reply[2] == ord('.'):
            attempts = 0
            offset  += len(raw_chunk)
            if i % 100 == 0 or offset >= fw_size:
                report(_pct(offset), MSG_CHUNK.format(n=i + 1, total=total_chunks,
                                                      kb=offset // 1024))
            continue

        # Failure.  A NACK reply carries the keyboard's resume offset (the
        # lower of the two halves' write cursors) in bytes 3..6.
        resume = struct.unpack_from('<I', reply, 3)[0] if ok and len(reply) >= 7 else 0
        if (ok and len(reply) >= 7 and reply[2] == ord('!')
                and 0 < resume < offset and rewinds < _MAX_REWINDS):
            rewinds += 1
            attempts = 0
            offset = resume
            i = offset // FW_UP_CHUNK_SIZE
            report(_pct(offset),
                   MSG_REWIND.format(n=i + 1, total=total_chunks, offset=resume,
                                     resync=rewinds))
            time.sleep(0.05)
            continue

        attempts += 1
        if attempts >= _CHUNK_ATTEMPTS:
            reason = (MSG_CHUNK_REJECTED if ok and len(reply) >= 3
                      else MSG_CHUNK_NO_REPLY)
            _abort_cleanup(hid)
            hid.close_interface()
            return False, MSG_CHUNK_FAILED.format(offset=offset, attempts=_CHUNK_ATTEMPTS,
                                                  reason=reason)

        # NACK without a usable resume offset, or timeout: back off so the slave
        # half can finish its flash write / split-link recovery, then re-send.
        pause = min(0.05 * (2 ** (attempts - 1)), 1.0)
        report(_pct(offset),
               MSG_CHUNK_RETRY.format(n=i + 1, total=total_chunks, attempt=attempts,
                                      max_attempts=_CHUNK_ATTEMPTS - 1,
                                      ms=int(pause * 1000)))
        time.sleep(pause)

    # -- FW_UP_SIGNATURE (FW-2) --
    # If a detached signature sits next to the .bin (<bin>.sig, 64 raw Ed25519
    # bytes), send it before COMMIT so the firmware can verify image authenticity
    # against its embedded public key. Sent in two 32-byte parts (64 bytes don't
    # fit one HID report). Best-effort: firmware without signing support NACKs the
    # unknown command and flashes unsigned, so a NACK here is not fatal.
    sig_path = bin_path + ".sig"
    sig_sent = False
    if os.path.exists(sig_path):
        sig = None
        try:
            with open(sig_path, 'rb') as f:
                sig = f.read()
        except OSError as e:
            # Distinguish a real I/O failure (permissions, FS error) from a
            # missing/short signature so the operator isn't told "got 0 bytes".
            report(97, MSG_SIG_UNREADABLE_UNSIGNED.format(sig=os.path.basename(sig_path),
                                                          error=e))
        if sig is not None:
            half = FW_SIG_LEN // 2   # one 32-byte HID report per half of the 64-byte sig
            if len(sig) == FW_SIG_LEN:
                report(97, MSG_SENDING_SIG)
                for part in (0, 1):
                    pkt = (bytearray([HID_POLYKYBD, CMD_FW_UP_SIGNATURE, part])
                           + sig[part * half:part * half + half])
                    hid.send_and_read(pkt, timeout=2000)  # NACK on older firmware is fine
                sig_sent = True
            else:
                report(97, MSG_SIG_IGNORED.format(sig=os.path.basename(sig_path),
                                              expected=FW_SIG_LEN, size=len(sig)))

    # -- FW_UP_COMMIT --
    # COMMIT verifies the running CRC32 the keyboard accumulated while it staged
    # the image; it does NOT apply/activate the image or reboot.  The new firmware
    # is stored and CRC-checked in the staging region but the keyboard keeps
    # running its current firmware — activation is a separate, future step.
    # (FW-2: the firmware also verifies the Ed25519 signature here — currently
    # FW-2: the firmware also verifies the Ed25519 signature here.
    report(100, MSG_VERIFYING)
    pkt = bytearray([HID_POLYKYBD, CMD_FW_UP_COMMIT])
    ok, reply = hid.send_and_read(pkt, timeout=5000)

    # FW-2: an unsigned or badly signed image is not refused outright — the
    # keyboard turns its keycaps into an ACCEPT/REJECT prompt and waits for a
    # physical keypress. Re-poll COMMIT until it resolves; the staged image and
    # its CRC are untouched between polls, so this is free on the keyboard side.
    if ok and len(reply) >= 3 and reply[2] == COMMIT_AWAITING_CONFIRM:
        report(100, MSG_CONFIRM_ON_KEYBOARD)
        deadline = time.monotonic() + CONFIRM_POLL_TIMEOUT_S
        while time.monotonic() < deadline:
            time.sleep(CONFIRM_POLL_INTERVAL_S)
            ok, reply = hid.send_and_read(pkt, timeout=5000)
            if not ok or len(reply) < 3 or reply[2] != COMMIT_AWAITING_CONFIRM:
                break
        else:
            hid.close_interface()
            return False, MSG_CONFIRM_TIMEOUT

    if ok and len(reply) >= 3 and reply[2] == COMMIT_REFUSED_UNSIGNED:
        hid.close_interface()
        # One status byte, two very different causes — but the host knows which,
        # because it knows whether it sent a signature. The firmware only offers
        # the physical confirmation for an image with NO signature; one whose
        # signature is present and fails to verify is refused outright, and saying
        # "press A to accept" there would be actively wrong advice.
        if sig_sent:
            return False, MSG_SIG_MISMATCH.format(sig=os.path.basename(sig_path))
        return False, MSG_UNSIGNED_REFUSED
    if not ok or len(reply) < 3 or reply[2] != COMMIT_ACK:
        hid.close_interface()
        return False, MSG_COMMIT_CRC

    report(100, MSG_STAGED_DONE)
    return True, MSG_STAGED_OK


def apply_staged_firmware(hid, progress_cb=None) -> tuple[bool, str]:
    """Install a previously-staged firmware image (FW_UP_APPLY, cmd 0x44).

    Dual-half apply: the master verifies it holds a valid staged image, ACKs, then
    relays FW_UP_APPLY to the slave over the split link. Both halves install the
    staged image (copy staging -> offset 0) and reset, re-enumerating on the new
    firmware after a few seconds.

    Returns (True, success_msg) once the device reconnects, or (False, error_msg).
    Only an explicit NACK ('!', meaning "no valid staged image") is a hard failure;
    a missing reply is expected (the device reboots) and is treated as "applying".
    """
    def report(pct, msg):
        if progress_cb:
            progress_cb(pct, msg)

    report(0, MSG_SENDING_APPLY)
    hid.drain_replies()
    # The other keyboards on the bus, BEFORE APPLY goes out: the reboot wait
    # skips them, and a keyboard that rebooted and came back under a new path
    # while the 5 s reply wait ran must not be among them.
    others = hid.other_raw_paths()
    pkt = bytearray([HID_POLYKYBD, CMD_FW_UP_APPLY])
    ok, reply = hid.send_and_read(pkt, timeout=5000)

    # Explicit NACK ('!') is a safe no-op: the keyboard left the staged image
    # untouched and did NOT reboot. It means either there is no valid staged
    # image, or this firmware was built without in-app apply (FW_UP_INAPP_APPLY=no).
    # Report it plainly instead of waiting for a reconnect that will never come.
    if ok and len(reply) >= 3 and reply[2] == ord('!'):
        return False, MSG_APPLY_UNAVAILABLE

    # Either an ACK ('.') or no reply (the device already accepted and is rebooting
    # with USB torn down): in both cases wait for it to LEAVE and come back.
    # wait_for_reconnect() would re-open the old device before its USB tear-down
    # and report success 80 ms after APPLY (field, 2026-10-19); the two-phase
    # wait holds the exclusive flash job until the new firmware enumerates, so
    # nothing else writes to a dying handle meanwhile.
    report(50, MSG_APPLYING)
    outcome = hid.wait_for_reboot(timeout_s=30, others=others)
    if outcome == hid.REBOOT_NEVER_LEFT:
        return False, MSG_APPLY_NO_REBOOT
    if outcome != hid.REBOOT_RECONNECTED:
        return False, MSG_APPLY_NO_RECONNECT
    hid.drain_replies()

    report(100, MSG_APPLY_DONE)
    return True, MSG_APPLIED_OK
