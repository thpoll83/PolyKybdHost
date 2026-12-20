"""HID transport for flashing the external-flash "PlyF" font pack.

Mirrors polyhost/device/hid_fw_up.py — the firmware reuses the same staging
machinery (deferred erase, chunk streaming, split bridge) for the font pack, so
the host flow is BEGIN -> N*CHUNK -> COMMIT with the identical poll/resume
protocol.  The one difference from firmware update: COMMIT re-loads the fonts in
place with NO reboot, so there is no APPLY step and no reconnect wait.

The pack is the bulk glyph data (emoji / CJK / Indic / Arabic …) split out of the
firmware image; flashing it is purely additive — an interrupted flash leaves the
keyboard on its resident-only fonts (a safe degraded state, never a brick).
"""

import binascii
import json
import struct
import time
from pathlib import Path

from polyhost.device.split_link import split_link_timeout_message

HID_POLYKYBD        = 0x50   # ord('P')
CMD_FONTPACK_BEGIN  = 0x50   # data[2..5]=pack_size, data[6..9]=pack_crc32, data[10]=bundle_id
CMD_FONTPACK_CHUNK  = 0x51   # data[2..5]=offset, data[6..]=FONTPACK_CHUNK_SIZE bytes
CMD_FONTPACK_COMMIT = 0x52   # verify CRC from flash + reload (no reboot); reply[3..4]=content_version
CMD_FONTPACK_STATUS = 0x53   # reply: [3]=present [4]=abi [5..6]=content_version [7]=font_count

# COMMIT outcomes. The firmware distinguishes a LINK failure from a DATA failure
# (qmk hid_fontpack.h FONTPACK_COMMIT_*), because they need opposite responses:
#   COMMIT_OK       '.'  both halves finalized and reloaded
#   COMMIT_REJECTED 'R'  the master's finalize refused the image (staged CRC / bad PlyF)
#                        -> a real data problem; re-flash is the only fix
#   COMMIT_NO_SLAVE 'L'  the master committed (its copy is live, reply carries the
#                        content_version) but the slave did not ACK -> retry the COMMIT,
#                        which is free; do NOT re-stream the pack
#   COMMIT_UNSPEC   '!'  older firmware, which collapsed all three into one byte
#   COMMIT_NO_REPLY      no reply at all (lost/timed out) — indistinguishable from 'L'
#                        as far as the host can tell, so treated the same way
# ⚠️ Reporting 'R' for what was really 'L' is exactly what cost two rounds of field
# debugging (2026-08-17): a bundle whose data was already live on the keyboard was
# reported as "CRC mismatch", so nobody looked at the split link.
COMMIT_OK        = "ok"
COMMIT_REJECTED  = "rejected"
COMMIT_NO_SLAVE  = "slave-unconfirmed"
COMMIT_UNSPEC    = "unspecified"
COMMIT_NO_REPLY  = "no-reply"
# Not a COMMIT outcome: BEGIN timed out while the USB half kept answering '~',
# so the other half never confirmed its erase (device/split_link.py). Every
# bundle after it would wait out the same 90 s, which is why the font-pack pass
# stops on it.
STATUS_SPLIT_LINK = "split-link"

# A lost/failed COMMIT ACK is retried rather than re-streamed: re-running the
# firmware's finalize is free (it leaves the staged CRC and the write cursor
# untouched, and the slave's handler is idempotent), so a dropped bridge ACK on a
# busy split link — the observed failure — clears on the next attempt for the cost
# of one report instead of re-sending tens of KB.
_COMMIT_ATTEMPTS = 3
_COMMIT_RETRY_PAUSE_S = 0.25

FONTPACK_CHUNK_SIZE = 56            # payload bytes/chunk (+4-byte offset = 60); matches firmware FW_UP_CHUNK_SIZE
FONTPACK_MAX_SIZE   = 0x200000      # 2 MB cap; the whole bundle window. Per-bundle, the
                                    # firmware rejects a pack larger than its fixed slot.

# Pseudo bundle ids selecting the doom targets — the easter egg's WHX game
# data and the executable engine pack, both in the upper resource region
# (firmware FONTPACK_BUNDLE_DOOMWAD/_DOOMPACK, FW_TARGET_DOOMWAD/_DOOMPACK;
# layout in qmk lib/drivers/fw_staging.h, design in keyboards/polykybd/docs/design/doom-pack.md). Same
# BEGIN/CHUNK/COMMIT transport, different fixed slots; COMMIT validates the
# magic instead of reloading fonts.
DOOMWAD_BUNDLE_ID  = 0x7F
DOOMWAD_MAGIC      = b"IWHX"
DOOMWAD_MAX_SIZE   = 0x1C0000       # the 1.75 MB WHX slot (flash 0x600000..0x7BFFFF;
                                    # shrunk from 2 MB when the pack slot was carved)
DOOMPACK_BUNDLE_ID = 0x7E
DOOMPACK_MAGIC     = b"PlyX"
# ⚠️ 248 KB, not 256: the last 8 KB of flash (0x7FE000..0x7FFFFF) is the keyboard's
# wear-levelling EEPROM — keymap, brightness, language, idle style, the Intl map.
# The slot was declared as the full 256 KB on both sides until 2026-08; the firmware
# only erases the sectors an image needs, so nothing had overlapped in practice, but
# a pack over 248 KB would have wiped the user's settings on flash. Mirrors
# FW_DOOMPACK_SLOT_SIZE / FW_EEPROM_RESERVE_SIZE in qmk lib/drivers/fw_staging.h — keep the
# two in step, and prefer failing here (before streaming ~200 KB over HID) to
# failing at the firmware's COMMIT.
DOOMPACK_MAX_SIZE  = 0x3E000        # the 248 KB engine-pack slot (flash 0x7C0000..0x7FDFFF)

# Pack format (base/fontpack.h). The host only needs to parse/validate the header.
FONTPACK_MAGIC        = b"PlyF"
ICONPACK_MAGIC        = b"PlyI"         # the overlay icon library (bundle 8): same layout
FONTPACK_ABI_VERSION  = 4            # must match FONTPACK_ABI_VERSION in the firmware (v3 = records at absolute addresses, v4 = 12-byte glyph records)
EMOJI_DICT_ABI_VERSION = 3           # EMOJI_DICT_ABI_VERSION: the dictionary has no glyph records, so ABI 4 left it at 3
DATA_FLAG = 0x0001                   # PlyF flags bit: a data bundle (the emoji dictionary), no fonts
_HEADER_FMT           = "<4sHHIIIIII"  # magic, abi, flags, content_version, font_count, font_table_off, total_size, crc32, load_addr
_HEADER_SIZE          = struct.calcsize(_HEADER_FMT)   # 32

assert _HEADER_SIZE == 32, "fontpack header must be 32 bytes"


# Where a bundle slot is in the RP2040 address space. ABI 3 packs are built for
# their slot (base/fontpack.h, FIXED LOAD ADDRESS). FW_RESOURCE_OFFSET mirrors
# qmk lib/drivers/fw_staging.h.
FLASH_XIP_BASE      = 0x10000000
FW_RESOURCE_OFFSET  = 0x400000


def slot_load_addr(slot_offset: int) -> int:
    """The address a PlyF bundle in the slot at `slot_offset` must be built for."""
    return FLASH_XIP_BASE + FW_RESOURCE_OFFSET + slot_offset


def check_slot_address(info: dict, slot_offset: int) -> str:
    """'' when the parsed header suits the slot at `slot_offset`, else the reason.
    Only a PlyF with fonts carries addresses; PlyI, the emoji dictionary and the
    empty wipe pack fit any slot."""
    if info.get("magic") != "PlyF" or not info.get("font_count") or info.get("flags"):
        return ""
    want = slot_load_addr(slot_offset)
    got = info.get("load_addr", 0)
    if got != want:
        return (f"This font pack is built for flash address 0x{got:08X}, but the slot "
                f"it is sent to starts at 0x{want:08X}. The keyboard would reject it. "
                "Rebuild the pack for this slot.")
    return ""


def shipped_slot_offset(bundle_id: int, bundles_json: Path | None = None) -> int | None:
    """The slot offset of bundle `bundle_id` in the shipped res/fontpack/bundles.json,
    or None when the file or the entry is missing. Read here, not through
    services.fontpack_bundle, which imports this module."""
    path = bundles_json or Path(__file__).resolve().parent.parent / "res" / "fontpack" / "bundles.json"
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    for b in doc.get("bundles", []):
        if b.get("index") == bundle_id and isinstance(b.get("slot_offset"), int):
            return b["slot_offset"]
    return None


def build_empty_pack() -> bytes:
    """A minimal valid 32-byte 'empty' PlyF pack (font_count 0). Flashing it to a
    slot wipes that bundle — the firmware treats font_count==0 as a valid empty pack
    → that slot contributes no fonts. Built from the shared header constants so the
    wipe format can't drift from the main pack implementation."""
    body_crc = binascii.crc32(b"") & 0xFFFFFFFF          # CRC32 of an empty body
    # _HEADER_FMT: magic, abi, flags, content_version, font_count, font_table_off, total_size, crc32, load_addr
    return struct.pack(_HEADER_FMT, FONTPACK_MAGIC, FONTPACK_ABI_VERSION, 0, 0, 0,
                       _HEADER_SIZE, _HEADER_SIZE, body_crc, 0)


def parse_fontpack_header(pack_bytes) -> tuple[bool, dict]:
    """Parse + validate the 32-byte 'PlyF' header. Returns (ok, info|{'error': str})."""
    data = bytes(pack_bytes)
    if len(data) < _HEADER_SIZE:
        return False, {"error": f"too small ({len(data)} bytes) to be a font pack"}
    (magic, abi, flags, content_version, font_count,
     font_table_off, total_size, crc32, load_addr) = struct.unpack_from(_HEADER_FMT, data, 0)
    if magic not in (FONTPACK_MAGIC, ICONPACK_MAGIC):
        return False, {"error": f"bad magic {magic!r} (expected {FONTPACK_MAGIC!r} or "
                                f"{ICONPACK_MAGIC!r}); not a PolyKybd font or icon pack"}
    want = (EMOJI_DICT_ABI_VERSION if magic == FONTPACK_MAGIC and flags & DATA_FLAG
            else FONTPACK_ABI_VERSION)
    if abi != want:
        return False, {"error": f"pack ABI v{abi} != host/firmware ABI v{want}; rebuild the pack"}
    if total_size != len(data):
        return False, {"error": f"header total_size {total_size} != file size {len(data)} (truncated or padded)"}
    body_crc = binascii.crc32(data[_HEADER_SIZE:]) & 0xFFFFFFFF
    if body_crc != crc32:
        return False, {"error": f"internal CRC32 mismatch (header 0x{crc32:08X}, computed 0x{body_crc:08X}); corrupt pack"}
    return True, {
        "magic": magic.decode("ascii"),
        "abi_version": abi,
        "flags": flags,
        "content_version": content_version,
        "font_count": font_count,
        "total_size": total_size,
        "crc32": crc32,
        "load_addr": load_addr,
    }


def validate_fontpack(pack_bytes) -> tuple[bool, str]:
    """(ok, '') if pack_bytes is a well-formed pack within the size cap, else (False, reason)."""
    size = len(pack_bytes)
    if size == 0:
        return False, "Font pack file is empty."
    if size > FONTPACK_MAX_SIZE:
        return False, f"Font pack too large: {size} bytes (max {FONTPACK_MAX_SIZE // 1024} KB)."
    ok, info = parse_fontpack_header(pack_bytes)
    if not ok:
        return False, f"Not a valid PolyKybd font pack: {info['error']}"
    return True, ""


def get_fontpack_status(hid) -> tuple[bool, dict]:
    """Query what pack the keyboard currently has loaded (cmd 0x53).

    Returns (True, {'present': bool, 'abi': int, 'content_version': int, 'font_count': int})
    on success.  'present' is False when the keyboard is running resident-only fonts.
    """
    pkt = bytearray([HID_POLYKYBD, CMD_FONTPACK_STATUS])
    ok, reply = hid.send_and_read(pkt, timeout=3000)
    if not ok or len(reply) < 8:
        return False, {}
    if reply[0] != HID_POLYKYBD or reply[1] != CMD_FONTPACK_STATUS or reply[2] != ord('.'):
        return False, {}
    content_version = struct.unpack_from('<H', bytes(reply), 5)[0]
    return True, {
        "present": bool(reply[3]),
        "abi": int(reply[4]),
        "content_version": int(content_version),
        "font_count": int(reply[7]),
    }


def _abort_cleanup(hid) -> None:
    """Best-effort cleanup after a failed/cancelled transfer.

    A started flash leaves BOTH halves in fw_up mode (housekeeping suppressed,
    core1 halted → no overlay decompression).  COMMIT's fw_staging_finalize()
    clears fw_up_active and restarts core1 on each half unconditionally, so a
    COMMIT doubles as the abort signal; the '!' reply (CRC/no-pack) is ignored.
    The partially-written pack just fails its CRC and the keyboard falls back to
    resident-only fonts — never bricked.
    """
    try:
        pkt = bytearray([HID_POLYKYBD, CMD_FONTPACK_COMMIT])
        hid.send_and_read(pkt, timeout=5000)
    except Exception:   # noqa: BLE001 — cleanup must never mask the original error
        pass


# The GET_ID (cmd 6) reply carries TAG-LED blocks after the NUL-terminated id string:
#
#   ['V'][count][u16 little-endian content_version x count]   font-pack bundle versions
#   ['G'][u16 little-endian generation]                       "something changed on the
#                                                              board" -- see the firmware
#                                                              CLAUDE.md note
#   ['A'][u8 animation state] (v28)                           what owns the keycaps:
#                                                              ANIM_NONE / INTRO / IDLE
#
# ⚠️ The blocks are APPEND-ONLY and a reader STOPS at the first tag it does not know:
# an unknown block carries no length, so it cannot be stepped over. Firmware must append
# a new block AFTER the existing ones. Inserting one would hide every block behind it
# from every deployed host -- and prepending one before 'V' is worse still, because a
# host older than the change reads "no bundles on the device" and re-flashes all of them
# on every connect.
def _find_id_block(reply, tag: int):
    """Offset of `tag`'s payload within a GET_ID reply, or None when it is absent,
    truncated, or sits behind a block this host does not know how to step over."""
    raw = bytes(reply)
    nul = raw.find(b"\x00", 3)            # id string starts at offset 3 ("P\x06.")
    if nul < 0:
        return None
    p = nul + 1
    while p < len(raw):
        t = raw[p]
        if t == ord("V"):
            if p + 2 > len(raw):
                return None
            size = 2 + raw[p + 1] * 2
        elif t == ord("G"):
            size = 3
        elif t == ord("A"):
            size = 2
        else:
            return None                   # unknown tag, or the report's zero fill
        if p + size > len(raw):
            return None                   # the block runs past the report
        if t == tag:
            return p + 1
        p += size
    return None


def parse_id_version_block(reply) -> dict:
    """Parse the per-bundle font-pack version block from a GET_ID (cmd 6) reply.

    Firmware (protocol >= 6) appends, AFTER the NUL-terminated id string,
    ['V'][count][u16 little-endian content_version x count] in bundle-id order.
    Returns {bundle_index: content_version} ({} if the block is absent/malformed,
    e.g. pre-v6 firmware whose reply has no block)."""
    p = _find_id_block(reply, ord("V"))
    if p is None:
        return {}
    raw = bytes(reply)
    count = raw[p]
    p += 1
    return {i: int.from_bytes(raw[p + i * 2:p + i * 2 + 2], "little") for i in range(count)}


def parse_id_state_generation(reply):
    """The board's state generation from a GET_ID reply, or None when it has no block.

    The firmware bumps this whenever the BOARD changes something the host may be
    caching -- a setting changed with a keycode, a macro recorded, a key reassigned.
    The reconnect probe already fetches GET_ID every second, so a host that watches
    this value learns about such a change within ~1 s without a second command and
    without the firmware pushing anything.

    None means "this firmware has no block", NOT "nothing has changed": a caller must
    fall back to whatever refresh it did before (reload on view-open) rather than
    concluding the board is idle. A real generation legitimately starts at 0.
    """
    p = _find_id_block(reply, ord("G"))
    if p is None:
        return None
    raw = bytes(reply)
    return int.from_bytes(raw[p:p + 2], "little")


# The 'A' block's values (firmware config.h POLY_ANIM_*).
ANIM_NONE = 0     # the normal keycaps
ANIM_INTRO = 1    # the one-shot Eden show: the boot intro or KC_EDEN
ANIM_IDLE = 2     # the Eden screensaver


def parse_id_anim_state(reply):
    """What owns the keycaps per a GET_ID reply (ANIM_*), or None with no 'A' block.

    None is firmware before protocol 28, which cannot say; callers then behave as
    they did before the block existed."""
    p = _find_id_block(reply, ord("A"))
    if p is None:
        return None
    return bytes(reply)[p]


def device_has_slot(device_versions: dict, bundle: dict) -> bool:
    """Does the keyboard have a flash slot for ``bundle``?

    The version block lists EVERY slot the firmware has, absent bundles as 0, so
    an index it does not list is a slot that firmware lacks: icons.plyi (slot 8)
    on anything before protocol 20. Flashing there would be refused on every
    connect. An empty block (pre-v6 firmware) keeps the old behaviour for the
    font bundles; the icon bundle is never assumed."""
    if bundle["index"] in device_versions:
        return True
    return not device_versions and bundle.get("kind", "fonts") not in ("icons", "emojidict")


def bundle_is_stale(bundle: dict, device_version: int) -> bool:
    """Should ``bundle`` be (re)flashed over ``device_version``? A font or icon
    bundle when the keyboard is behind. The emoji search dictionary on any
    MISMATCH: its version names WHICH dictionary is flashed ((number << 8) |
    revision, services/emojidict.py), and switching to one with a lower number
    must flash too."""
    if bundle.get("kind") == "emojidict":
        return bundle["content_version"] != device_version
    return bundle["content_version"] > device_version


def decide_stale_bundles(device_versions: dict, shipped: list) -> list:
    """Pick which shipped bundles to (re)flash: those the device is behind on.

    device_versions: {bundle_index: content_version} from parse_id_version_block
                     (a missing index == version 0, i.e. absent on the device).
    shipped:         list of {index, content_version, ...} (res/fontpack/bundles.json).
    Returns the subset of `shipped` that bundle_is_stale() picks, in order."""
    out = []
    for b in shipped:
        if not device_has_slot(device_versions, b):
            continue
        if bundle_is_stale(b, device_versions.get(b["index"], 0)):
            out.append(b)
    return out


def classify_commit_reply(ok, reply) -> str:
    """Map a raw COMMIT reply to one of the COMMIT_* outcomes (pure).

    `ok`/`reply` are exactly what `hid.send_and_read` returned. Anything the
    firmware doesn't recognise, or a reply too short to hold a status byte, is
    COMMIT_UNSPEC — never silently treated as success."""
    if not ok or reply is None or len(reply) < 3:
        return COMMIT_NO_REPLY
    status = reply[2]
    if status == ord('.'):
        return COMMIT_OK
    if status == ord('R'):
        return COMMIT_REJECTED
    if status == ord('L'):
        return COMMIT_NO_SLAVE
    return COMMIT_UNSPEC


def commit_error_text(status: str, what: str) -> str:
    """The user-facing message for a non-OK COMMIT outcome (pure).

    Each one names what actually happened and what to do about it — the point of
    splitting the firmware's status byte in the first place."""
    if status == COMMIT_REJECTED:
        return (f"COMMIT failed — the keyboard rejected the staged {what} "
                "(CRC mismatch or an unreadable image). Try flashing it again.")
    if status == COMMIT_NO_SLAVE:
        return (f"COMMIT incomplete — the {what} is live on the USB half, but the other "
                f"half did not confirm within the split link's retries, so its copy is "
                f"unverified. It usually picks the data up at the next reboot; re-flash "
                f"if anything still renders wrong.")
    if status == COMMIT_NO_REPLY:
        return (f"COMMIT failed — no reply from the keyboard. The {what} may or may not "
                "have been stored; check the keyboard and try again.")
    return (f"COMMIT failed — the keyboard reported an unspecified failure for the {what} "
            "(older firmware does not distinguish a CRC mismatch from a split-link drop). "
            "Try again.")


def _stream_slot(hid, pack_bytes, bundle_id, what, report, cancelled, pipe_port=None):
    """Shared BEGIN -> N*CHUNK -> COMMIT stream to one resource slot (both halves).

    `what` flavours the progress text ("font pack" / "game data"). Returns
    (ok, error_msg, commit_reply, status) — on success error_msg is "" and commit_reply
    is the raw COMMIT reply (the fontpack caller parses content_version out of it).
    `status` is a COMMIT_* outcome, or the stage that failed earlier
    ("cancelled"/"begin"/"chunk", or STATUS_SPLIT_LINK), so a caller can tell a data failure from a
    link failure without re-parsing the message.

    `pipe_port` is the keyboard's bulk-pipe serial port (``PolyCore.pipe_port_for_update()``)
    or None. With one, the chunks go over the pipe as FW_CHUNK frames (236 bytes each,
    the same frames the firmware update uses: the firmware writes them into whatever
    target BEGIN selected) and the HID chunk loop continues from the keyboard's cursor
    if the pipe stops. BEGIN and COMMIT always go over HID. None, which the core passes
    when the keyboard has no pipe or the developer setting ``dev_force_hid_link`` is
    on, sends every chunk over HID.
    """
    pack_size = len(pack_bytes)
    pack_crc  = binascii.crc32(pack_bytes) & 0xFFFFFFFF   # whole-image transport CRC (firmware fw_staging verifies this)
    total_chunks = (pack_size + FONTPACK_CHUNK_SIZE - 1) // FONTPACK_CHUNK_SIZE

    # -- FONTPACK_BEGIN -- (same poll protocol as firmware update: '.'/'~'/'!'/no-reply)
    hid.drain_replies()
    pkt = bytearray([HID_POLYKYBD, CMD_FONTPACK_BEGIN]) + struct.pack('<IIB', pack_size, pack_crc, bundle_id)
    deadline    = time.monotonic() + 90
    timeout_ms  = 15000   # generous for first send (master erases the slot region)
    begin_ready = False
    polling     = False   # latest reply was '~' — see device/split_link.py
    erase_start = time.monotonic()
    # The slot erase reports no fine-grained progress, so creep the bar 1->2 %
    # and show elapsed seconds instead of sitting frozen at a single 1 %.
    def _erasing(msg):
        elapsed = int(time.monotonic() - erase_start)
        report(1, f"{msg} — {elapsed}s elapsed…")

    while not begin_ready:
        if cancelled():
            _abort_cleanup(hid)
            return False, "Flash cancelled by user.", None, "cancelled"
        if time.monotonic() > deadline:
            _abort_cleanup(hid)
            if polling:
                return False, split_link_timeout_message(
                    "BEGIN timed out", f"{what} region"), None, STATUS_SPLIT_LINK
            return False, (f"BEGIN timed out — keyboard did not finish erasing the {what} "
                           "region within 90 s.  Check the USB cable and try again."), None, "begin"

        ok, reply = hid.send_and_read(pkt, timeout=timeout_ms)
        timeout_ms = 5000

        if not ok or len(reply) < 3:
            polling = False
            _erasing(f"Erasing the {what} region — keyboard will reconnect when done")
            if not hid.wait_for_reconnect(timeout_s=30):
                return False, ("BEGIN failed — keyboard did not reconnect "
                               "within 30 s.  Check the USB cable and try again."), None, "begin"
            hid.drain_replies()
            # The reconnect opens the first PolyKybd on the bus, which need not be the
            # keyboard whose pack ABI the caller checked. BEGIN erases the slot before
            # COMMIT checks the image, so ask again before sending BEGIN once more.
            if what == "font pack":
                st_ok, st = get_fontpack_status(hid)
                if not st_ok or st.get("abi") != FONTPACK_ABI_VERSION:
                    return False, ("BEGIN stopped — after the reconnect the keyboard did not "
                                   f"report font-pack format {FONTPACK_ABI_VERSION}. Reconnect "
                                   "the keyboard and try again."), None, "begin"
        elif reply[2] == ord('.'):
            begin_ready = True
        elif reply[2] == ord('~'):
            polling = True
            _erasing(f"Erasing the {what} region (both halves)")
            time.sleep(0.3)
        else:
            _abort_cleanup(hid)
            hid.close_interface()
            return False, (
                f"BEGIN failed — the keyboard rejected the {what} transfer.\n"
                "Ensure both keyboard halves are connected and powered on (and the "
                "firmware supports this transfer), then try again."
            ), None, "begin"

    report(2, f"Region erased. Sending {total_chunks} chunks…")

    def _pct(offset):
        return 2 + int(96 * min(offset, pack_size) / pack_size)

    # -- the chunks over the bulk pipe, when the keyboard has one --
    offset = 0
    if pipe_port:
        from polyhost.device.hid_fw_up import stream_over_pipe
        ok, offset, reason = stream_over_pipe(pipe_port, pack_bytes, report, cancelled, pct=_pct)
        if cancelled():
            _abort_cleanup(hid)
            hid.close_interface()
            return False, "Flash cancelled by user.", None, "cancelled"
        if not ok:
            report(_pct(offset), f"Fast link stopped ({reason}); continuing over HID from {offset // 1024} KB.")
            hid.drain_replies()

    # -- FONTPACK_CHUNK x N over HID (all of them, or the rest after the pipe stopped) --
    # Identical relay/resume protocol to the firmware update. The loop runs on
    # offsets, not chunk indexes: the firmware only requires the keyboard's cursor,
    # which is what lets HID continue from wherever the pipe stopped.
    _CHUNK_TIMEOUT  = 8000
    _CHUNK_ATTEMPTS = 8
    _MAX_REWINDS    = 100
    attempts = 0
    rewinds  = 0
    while offset < pack_size:
        if cancelled():
            _abort_cleanup(hid)
            hid.close_interface()
            return False, "Flash cancelled by user.", None, "cancelled"

        i         = offset // FONTPACK_CHUNK_SIZE
        raw_chunk = pack_bytes[offset:offset + FONTPACK_CHUNK_SIZE]
        padded    = raw_chunk + b'\xff' * (FONTPACK_CHUNK_SIZE - len(raw_chunk))
        pkt       = bytearray([HID_POLYKYBD, CMD_FONTPACK_CHUNK]) + struct.pack('<I', offset) + padded

        ok, reply = hid.send_and_read(pkt, timeout=_CHUNK_TIMEOUT)
        if ok and len(reply) >= 3 and reply[2] == ord('.'):
            attempts = 0
            offset  += len(raw_chunk)
            if i % 100 == 0 or offset >= pack_size:
                report(_pct(offset), f"Chunk {i + 1}/{total_chunks} ({offset // 1024} KB sent)…")
            continue

        # NACK carries the keyboard's resume offset (lower of the two halves' cursors).
        resume = struct.unpack_from('<I', reply, 3)[0] if ok and len(reply) >= 7 else 0
        if (ok and len(reply) >= 7 and reply[2] == ord('!')
                and 0 < resume < offset and rewinds < _MAX_REWINDS):
            rewinds += 1
            attempts = 0
            offset = resume
            i = offset // FONTPACK_CHUNK_SIZE
            report(_pct(offset),
                   f"Keyboard halves resynced — rewinding to chunk {i + 1}/{total_chunks} "
                   f"(offset {resume}, resync {rewinds})…")
            time.sleep(0.05)
            continue

        attempts += 1
        if attempts >= _CHUNK_ATTEMPTS:
            reason = ("keyboard rejected the chunk" if ok and len(reply) >= 3
                      else "no reply from the keyboard")
            _abort_cleanup(hid)
            hid.close_interface()
            return False, (
                f"CHUNK failed at offset {offset} after {_CHUNK_ATTEMPTS} attempts — {reason}.\n"
                "Ensure both keyboard halves are connected and running the same firmware, "
                "then try again — the flash resumes from scratch and is safe to repeat."
            ), None, "chunk"
        pause = min(0.05 * (2 ** (attempts - 1)), 1.0)
        report(_pct(offset),
               f"Chunk {i + 1}/{total_chunks} — retry {attempts}/{_CHUNK_ATTEMPTS - 1} "
               f"(waiting {int(pause * 1000)} ms)…")
        time.sleep(pause)

    # -- FONTPACK_COMMIT -- verifies the staged CRC and finalizes the slot in place.
    report(98, f"Verifying the {what} (CRC32)…")
    pkt = bytearray([HID_POLYKYBD, CMD_FONTPACK_COMMIT])
    status, reply = COMMIT_NO_REPLY, None
    for attempt in range(1, _COMMIT_ATTEMPTS + 1):
        ok, reply = hid.send_and_read(pkt, timeout=8000)
        status = classify_commit_reply(ok, reply)
        # 'R' will not heal by asking again — the staged bytes are what they are.
        if status in (COMMIT_OK, COMMIT_REJECTED):
            break
        if attempt < _COMMIT_ATTEMPTS:
            report(98, f"Verifying the {what} — the keyboard halves did not both confirm; "
                       f"re-sending COMMIT ({attempt}/{_COMMIT_ATTEMPTS - 1})…")
            time.sleep(_COMMIT_RETRY_PAUSE_S)
    if status == COMMIT_OK:
        return True, "", reply, status
    hid.close_interface()
    return False, commit_error_text(status, what), reply, status


def flash_fontpack(hid, pack_path: str, progress_cb=None, cancel_flag: list = None,
                   bundle_id: int = 0, pipe_port: str = None) -> tuple[bool, str, str]:
    """Full HID font-pack flash flow: BEGIN -> N*CHUNK -> COMMIT (no reboot).

    Args:
        hid:          HidHelper instance.
        pack_path:    Path to the .plyf font-pack image.
        progress_cb:  Optional callable(percent: int, message: str).
        cancel_flag:  Optional single-element list; set cancel_flag[0] = True to abort.
        bundle_id:    Which bundle slot to flash (index in res/fontpack/bundles.json;
                      firmware resolves it to a fixed flash slot). 0 by default.
        pipe_port:    The keyboard's bulk-pipe serial port or None (see _stream_slot).

    Returns:
        (ok, msg, status) — status is a COMMIT_* outcome (or the failing stage /
        "validate"), so the caller can tell "the keyboard rejected the data" from
        "the split link dropped the confirmation" without parsing the message.
    """
    def report(pct, msg):
        if progress_cb:
            progress_cb(pct, msg)

    def cancelled():
        return cancel_flag is not None and cancel_flag[0]

    with open(pack_path, 'rb') as f:
        pack_bytes = f.read()

    valid, reason = validate_fontpack(pack_bytes)
    if not valid:
        return False, reason, "validate"
    _, info = parse_fontpack_header(pack_bytes)
    slot_offset = shipped_slot_offset(bundle_id)
    if slot_offset is not None:
        reason = check_slot_address(info, slot_offset)
        if reason:
            return False, reason, "validate"

    what = "icon record(s)" if info.get("magic") == "PlyI" else "fonts"
    report(0, f"Sending FONTPACK_BEGIN — {len(pack_bytes) // 1024} KB, "
              f"content v{info['content_version']}, {info['font_count']} {what}…")
    ok, err, reply, status = _stream_slot(hid, pack_bytes, bundle_id, "font pack", report, cancelled,
                                          pipe_port=pipe_port)
    if not ok:
        return False, err, status

    cver = struct.unpack_from('<H', bytes(reply), 3)[0] if len(reply) >= 5 else info['content_version']
    report(100, f"Done. Font pack v{cver} loaded on both halves.")
    return True, (
        f"Font pack flashed and loaded successfully (content v{cver}, {info['font_count']} {what}).\n\n"
        "Both halves reloaded the new glyphs immediately — no reboot needed."
    ), status


def validate_doomwad(whx_bytes) -> tuple[bool, str]:
    """(ok, '') when whx_bytes looks like WHX game data that fits the slot."""
    data = bytes(whx_bytes)
    if len(data) < 8:
        return False, "Game-data file is too small to be a WHX image."
    if data[:4] != DOOMWAD_MAGIC:
        return False, f"Bad magic {data[:4]!r} (expected {DOOMWAD_MAGIC!r}); not a WHX game-data image."
    if len(data) > DOOMWAD_MAX_SIZE:
        return False, f"Game data too large: {len(data)} bytes (max {DOOMWAD_MAX_SIZE // 1024} KB)."
    return True, ""


def flash_doomwad(hid, whx: str | bytes, progress_cb=None, cancel_flag: list = None,
                  pipe_port: str = None) -> tuple[bool, str, str]:
    """Install the doom easter egg's WHX game data to BOTH halves over HID.

    Rides the font-pack BEGIN/CHUNK/COMMIT transport with the DOOMWAD pseudo
    bundle id — the firmware routes it to the WHX slot at the top of the
    resource region (the engine's TINY_WAD_ADDR) and the split bridge writes
    the slave's copy in the same pass, so no BOOTSEL access is needed on
    either half. The data survives firmware updates (different flash region).

    `whx` is the raw image bytes, or a path for convenience — callers that
    already validated the contents pass bytes, so the file is read once.
    """
    def report(pct, msg):
        if progress_cb:
            progress_cb(pct, msg)

    def cancelled():
        return cancel_flag is not None and cancel_flag[0]

    if isinstance(whx, (bytes, bytearray)):
        whx_bytes = bytes(whx)
    else:
        with open(whx, 'rb') as f:
            whx_bytes = f.read()

    valid, reason = validate_doomwad(whx_bytes)
    if not valid:
        return False, reason, "validate"

    report(0, f"Sending game data — {len(whx_bytes) // 1024} KB…")
    ok, err, _reply, status = _stream_slot(hid, whx_bytes, DOOMWAD_BUNDLE_ID, "game data", report, cancelled,
                                           pipe_port=pipe_port)
    if not ok:
        return False, err, status

    report(100, "Done. Game data installed on both halves.")
    return True, ("Game data installed on both halves (it survives firmware updates).\n\n"
                  "You know the magic word."), status


def validate_doompack(pack_bytes) -> tuple[bool, str]:
    """(ok, '') when pack_bytes looks like a PlyX engine pack that fits the slot.

    Only the magic and slot fit are checked here — the firmware's loader does
    the full ABI/CRC/RAM-pairing validation at game entry (a stale pack is
    refused there and the egg falls back to the fire demo)."""
    data = bytes(pack_bytes)
    if len(data) < 64:
        return False, "Engine-pack file is too small to be a PlyX image."
    if data[:4] != DOOMPACK_MAGIC:
        return False, f"Bad magic {data[:4]!r} (expected {DOOMPACK_MAGIC!r}); not a PlyX engine pack."
    if len(data) > DOOMPACK_MAX_SIZE:
        return False, f"Engine pack too large: {len(data)} bytes (max {DOOMPACK_MAX_SIZE // 1024} KB)."
    return True, ""


def flash_doompack(hid, plyx: str | bytes, progress_cb=None, cancel_flag: list = None,
                   pipe_port: str = None) -> tuple[bool, str, str]:
    """Install the doom easter egg's executable engine pack (.plyx) to BOTH
    halves over HID — the slave's lockstep drone runs the same engine.

    Same transport as :func:`flash_doomwad`, DOOMPACK pseudo bundle. ⚠️ The
    pack is RAM-paired with the exact firmware build it was produced with
    (doom/pack/build_pack.sh); a mismatched pack is harmless — the firmware
    loader refuses it at game entry — but the egg then runs the fire demo
    until a matching pack is flashed.

    `plyx` is the raw pack bytes, or a path for convenience — callers that
    already validated the contents pass bytes, so the file is read once."""
    def report(pct, msg):
        if progress_cb:
            progress_cb(pct, msg)

    def cancelled():
        return cancel_flag is not None and cancel_flag[0]

    if isinstance(plyx, (bytes, bytearray)):
        pack_bytes = bytes(plyx)
    else:
        with open(plyx, 'rb') as f:
            pack_bytes = f.read()

    valid, reason = validate_doompack(pack_bytes)
    if not valid:
        return False, reason, "validate"

    report(0, f"Sending engine pack — {len(pack_bytes) // 1024} KB…")
    ok, err, _reply, status = _stream_slot(hid, pack_bytes, DOOMPACK_BUNDLE_ID, "engine pack", report, cancelled,
                                           pipe_port=pipe_port)
    if not ok:
        return False, err, status

    report(100, "Done. Engine pack installed on both halves.")
    return True, ("Engine pack installed on both halves (it survives firmware updates,\n"
                  "but must match the firmware build it was made for)."), status
