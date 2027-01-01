"""The PolyKybd firmware's side of the raw-HID channel, in Python.

`MockFirmware` replaces the ``hid.Device`` under a REAL `HidHelper`: it takes
the 65-byte reports and queues the firmware's replies. `MockHidHelper` is that
helper without USB enumeration, so `PolyKybd`, `hid_fontpack` and `hid_fw_up`
run unmodified against it.

Used by:

* `PolyKybdMock`: overlays go through the real `PolyKybd.send_overlays_mru` and
  are decoded here the way `fill_overlay.c` decodes them.
* The protocol sweep (tests/device/protocol_gate_sweep_test.py): every command
  against an OLD keyboard must leave `refused` empty, else a host gate is missing.
* Fault injection (`FaultPlan`) for recovery paths.

Copied from qmk_firmware keyboards/polykybd/: the command set per
PROTOCOL_VERSION (keyboards/polykybd/docs/protocol/protocol-history.md, the git
history of hid_com.c), the unknown-command NACK, the overlay write paths
(fill_overlay.c, base/overlay.c), set_packed_overlay_mapping,
apply_overlay_action_flags and the GET_ID blocks. ⚠️ Firmware quirks are copied
on purpose: a ROI upload writes only its rectangle and a plain upload skips
all-zero segments, so a REUSED pool slot keeps old pixels outside them.

``self.pipe`` is a `MockPipe` (mock_pipe.py), the bulk interface from protocol
23. Its FW_CHUNK frames go through `stage_block`, like the HID chunks.

Not modelled: the split link, timing beyond the deaf window and the pipe rate,
EEPROM, the console.
"""
from __future__ import annotations

import copy
import binascii
import struct
import threading
import time
import zlib
from collections import Counter, deque
from dataclasses import dataclass, field

from polyhost.device.key_images import KEY_OVERLAY_BASE, KEY_OVERLAY_COUNT
from polyhost.device import hid_fontpack as fp
from polyhost.device import hid_fw_up as fw
from polyhost.device.command_ids import Cmd, HidId
from polyhost.device.device_settings import OVERLAY_POOL_CAPACITY, DeviceSettings
from polyhost.device.hid_helper import HidHelper
from polyhost.device.mock_pipe import PIPE_MIN_PROTOCOL, MockPipe
from polyhost.device.overlay_sim import OVERLAY_BYTES, OverlayFirmwareSim

POLY = HidId.ID_POLYKYBD.value
REPORT_SIZE = 64

# fill_overlay.c / config.h geometry
NUM_OVERLAYS = 90
FRAME_W, FRAME_H = 72, 40
FRAME_BITS = FRAME_W * FRAME_H
SEGMENTS = 6
SEGMENT_BYTES = 60
KC_A, KC_Z, KC_NUM_LOCK, KC_NUBS, KC_APP, KC_LCTRL, KC_RGUI = 0x04, 0x1D, 0x53, 0x64, 0x65, 0xE0, 0xE7
MAP_WIDTH_MIN, MAP_WIDTH_MAX = 8, 16

# Overlay flag bits (base/com.h). The ACTION bits run once and are not kept.
DISPLAY_OVERLAYS = 0x01
MAPPING_ALLSET = 0x02
MIRROR_OVERLAYS = 0x04
RESET_BUFFERS = 0x20
USAGE_RESET = 0x40
MAPPING_RESET = 0x80
ACTION_FLAGS = RESET_BUFFERS | USAGE_RESET | MAPPING_RESET | MAPPING_ALLSET

# The first PROTOCOL_VERSION whose firmware answers each command; below it the
# command gets the unknown-command NACK and lands in MockFirmware.refused.
# 0 = older than protocol numbering. Sources:
# keyboards/polykybd/docs/protocol/protocol-history.md, else PROTOCOL_VERSION in
# config.h at the commit that added the hid_com.c case (REPLAY_ANIM: d367ad154a,
# v11; FW_UP_SIGNATURE: 99df4db19e, v11; font-pack transport: 27fc888276, v5,
# gated by the host at 6 with the GET_ID version block it needs).
#
# ⚠️ Every Cmd must appear here or in RETIRED_CMDS (a test enforces it).
CMD_MIN_PROTOCOL: dict[int, int] = {
    Cmd.GET_ID.value: 0,
    Cmd.GET_LANG.value: 0,
    Cmd.CHANGE_LANG.value: 0,
    Cmd.SEND_OVERLAY.value: 0,
    Cmd.OVERLAY_FLAGS_ON.value: 0,
    Cmd.OVERLAY_FLAGS_OFF.value: 0,
    Cmd.SET_BRIGHTNESS.value: 0,
    Cmd.KEYPRESS.value: 0,
    Cmd.IDLE_STATE.value: 0,
    Cmd.START_COMPRESSED_OVERLAY.value: 0,
    Cmd.SEND_COMPRESSED_OVERLAY.value: 0,
    Cmd.START_ROI_OVERLAY.value: 0,
    Cmd.SEND_ROI_OVERLAY.value: 0,
    Cmd.SET_UNICODE_MODE.value: 0,
    Cmd.SEND_OVERLAY_MAPPING.value: 0,
    Cmd.GET_DEFAULT_LAYER.value: 0,
    Cmd.ENTER_BOOTLOADER.value: 0,
    Cmd.DISPLAY_OFF.value: 0,
    Cmd.SET_HANDEDNESS.value: 0,
    Cmd.SAVE_MRU.value: 0,
    Cmd.GET_LANG_LIST_PACKED.value: 2,
    Cmd.IDLE_STYLE.value: 4,
    Cmd.SET_OS.value: 7,
    Cmd.GLYPH_SCRIPT.value: 9,
    Cmd.REPLAY_ANIM.value: 11,
    Cmd.SEND_OVERLAY_MAPPING_W.value: 12,
    Cmd.GLYPH_SIZE.value: 13,
    Cmd.GET_LAYER_NAMES.value: 14,
    Cmd.MACRO_INFO.value: 15,
    Cmd.MACRO_BODY.value: 15,
    Cmd.MACRO_LABEL.value: 15,
    Cmd.CRASH_RECORD.value: 16,
    Cmd.IDLE_TIMEOUT.value: 18,
    Cmd.SEND_PRC_OVERLAY.value: 19,
    Cmd.FILL_POOL_FROM_ICON.value: 20,
    Cmd.REBOOT.value: 22,
    Cmd.TAP_TERMS.value: 29,
    Cmd.AI.value: 31,
    Cmd.AI_CARD.value: 31,
    Cmd.KEY_ATTENTION.value: 32,
    Cmd.COMBOS.value: 33,
    Cmd.HOST_TUTORIAL.value: 35,
    Cmd.HW_ID.value: 37,
    Cmd.USER_LANG.value: 41,
    Cmd.SCREEN_FX.value: 42,
    Cmd.LANG_SET.value: 46,
    Cmd.REGIONAL_FLAGS.value: 50,
    Cmd.TEXT_CONVERSION.value: 62,
    fw.CMD_FW_UP_BEGIN: 0,
    fw.CMD_FW_UP_CHUNK: 0,
    fw.CMD_FW_UP_COMMIT: 0,
    fw.CMD_FW_UP_GET_VERSION: 0,
    fw.CMD_FW_UP_APPLY: 0,
    fw.CMD_FW_UP_SIGNATURE: 11,
    fp.CMD_FONTPACK_BEGIN: 6,
    fp.CMD_FONTPACK_CHUNK: 6,
    fp.CMD_FONTPACK_COMMIT: 6,
    fp.CMD_FONTPACK_STATUS: 6,
}
# cmd -> the protocol from which the firmware NACKs it.
RETIRED_CMDS: dict[int, int] = {Cmd.GET_LANG_LIST.value: 2, Cmd.GET_LANG_LIST_PACKED.value: 59}

# Wire-format gates that are a FLAG on an existing command rather than a new
# command. Old firmware does not NACK these -- it misreads them -- so the
# emulator records them as refusals to keep the sweep honest.
BRIGHTNESS_FLAGS_MIN = 5
GET_ID_VERSION_BLOCK_MIN = 6
GET_ID_GENERATION_BLOCK_MIN = 16
GET_ID_ANIM_BLOCK_MIN = 28
UNICODE_VOLATILE_MIN = 17
# cmd 20 value 6 (MacCompose). Older firmware NACKs it, like any value it does not
# know (hid_com.c's default case; base/host_unicode_mode.h since v38).
MAC_COMPOSE_MIN = 38
MAC_COMPOSE_VALUE = 6
GUI_COMBO_MIN = 12
MAPPING_FLAGS_MIN = 21
# cmd 33's width byte bit 7 draws the report's pairs dimmed (v23). v21/v22 mask
# the width with 0x1F, so they ignore it and draw those positions at full strength.
MAPPING_DIM_MIN = 23
# A mapping `to` offset by the pool capacity is drawn without the legend (v25).
# Older firmware rejects it as out of pool, and the key stays blank.
MAPPING_NO_LEGEND_MIN = 25
# A mapping `from` of KEY_OVERLAY_BASE + matrix index is an image per physical key
# (v40, device/key_images.py). Older firmware ignores it as padding, so the key stays
# without the image; the emulator records that as a refusal.
KEY_OVERLAY_MIN = 40
# cmd 25's board-flag byte (v24). Older firmware ignores it and sets only the side.
SPLIT_VBUS_FLAG_MIN = 24
GLYPH_PLACEMENT_MIN = 26
ICON_BUNDLE_MIN = 20
COMPOSE_BUNDLE_MIN = 52
ANCIENT_BUNDLE_MIN = 60
# 16-bit language numbers (v49): cmd 27 has a 2-byte count, cmd 51 info the 16-bit
# overridden built-in and slot number at [26..27] and [28..29].
LANG16_MIN_PROTOCOL = 49

_IMAGE_CMDS = {Cmd.SEND_OVERLAY.value, Cmd.START_COMPRESSED_OVERLAY.value,
               Cmd.SEND_COMPRESSED_OVERLAY.value, Cmd.START_ROI_OVERLAY.value,
               Cmd.SEND_ROI_OVERLAY.value, Cmd.SEND_PRC_OVERLAY.value}
_MAPPING_CMDS = {Cmd.SEND_OVERLAY_MAPPING.value, Cmd.SEND_OVERLAY_MAPPING_W.value}


def command_known(cmd: int, protocol: int) -> bool:
    """Would firmware at ``protocol`` answer ``cmd`` (rather than NACK it)?"""
    if cmd in RETIRED_CMDS:
        return CMD_MIN_PROTOCOL.get(cmd, 0) <= protocol < RETIRED_CMDS[cmd]
    return cmd in CMD_MIN_PROTOCOL and protocol >= CMD_MIN_PROTOCOL[cmd]


def bundle_slot_count(protocol: int) -> int:
    """Font-pack slots the GET_ID 'V' block lists: eight font bundles, plus the
    icon library (slot 8) from protocol 20, from protocol 52 the dead-key table
    (slot 10; slot 9 is the emoji search dictionary), and from protocol 60 the
    historical scripts (slot 11)."""
    if protocol >= ANCIENT_BUNDLE_MIN:
        return 12
    if protocol >= COMPOSE_BUNDLE_MIN:
        return 11
    return 9 if protocol >= ICON_BUNDLE_MIN else 8


# VIA ids the v39 firmware answers in legacy_command_kb (keyboards/polykybd/lib/hid/
# hid_com.c): get/set keyboard value, custom set/get value.
_VIA_VALUE_IDS = frozenset({0x02, 0x03, 0x07, 0x08})
VIA_VALUES_MIN = 39
RGB_SAVE_MIN = 57               # value id 5 of the RGB channel stores the lights


def _pad(data: bytes) -> bytes:
    return bytes(data[:REPORT_SIZE]) + bytes(max(0, REPORT_SIZE - len(data)))


def _reply(cmd: int, ok: bool = True, body: bytes = b"") -> bytes:
    return _pad(bytes([ord("P"), cmd, ord("." if ok else "!")]) + bytes(body))


def _watchdog_boot_record(fw_version: str) -> bytes:
    """A poly_crash_record_t for a boot stall the late-boot guard recovered:
    kind=watchdog, phase=boot 0x16e1 (the 75% panel paint, core1 running)."""
    from polyhost.services.crash_report import RECORD_MAGIC, RECORD_STRUCT
    fw = str(fw_version).encode()[:8].ljust(8, b"\x00")
    return RECORD_STRUCT.pack(RECORD_MAGIC, 3, 0, 1, 0x11, 0, 0, 0, 0, 0, 0,
                              1, 0x16E1, fw, 0)


def _read_values(data: bytes, width: int):
    """The firmware's map_codec_read over a whole buffer: LSB-first values."""
    count = len(data) * 8 // width
    acc = int.from_bytes(bytes(data), "little")
    mask = (1 << width) - 1
    return [(acc >> (i * width)) & mask for i in range(count)]


def _rle_bits(data: bytes):
    """RLE bytes -> bits, as rle_decompress reads them: bit 7 is the colour,
    the low 7 bits the run length (a zero byte is an empty run)."""
    for b in data:
        colour = 1 if b & 0x80 else 0
        for _ in range(b & 0x7F):
            yield colour


def _bytes_bits(data: bytes):
    for b in data:
        for i in range(8):
            yield (b >> (7 - i)) & 1


def _set_pixel(frame: bytearray, bit: int, on: int) -> None:
    if on:
        frame[bit >> 3] |= 0x80 >> (bit & 7)
    else:
        frame[bit >> 3] &= ~(0x80 >> (bit & 7)) & 0xFF


@dataclass
class Refusal:
    """A report the emulated firmware would not have understood."""
    cmd: int
    reason: str


@dataclass
class FaultPlan:
    """What should go wrong, and when. Every counter is consumed as it fires,
    so a plan describes one scenario and then lets the device recover.

    Wire level (MockFirmware):
      drop_replies   {cmd: n}  run the command, swallow the next n replies
      nack           {cmd: n}  answer the next n with '!' instead of running
      erase_polls    BEGIN answers '~' (still erasing) this many times
      chunk_resync   {offset: resume}  NACK that chunk once with a resume offset
      fontpack_commit  statuses for the next COMMITs, in order: '.', 'L'
                     (master live, slave unconfirmed), 'R' (rejected), '!'
                     (older firmware), or None (committed, reply lost)
      fw_confirm_polls COMMIT answers '?' (prompt on the keycaps) this often
                     before the decision; the firmware always asks at least once
      fw_confirm     what the user then presses: "accept" or "reject"
      fw_signature_valid  a signature that was sent verifies (True) or not
      deaf_after_images  (n, seconds): a burst of >= n image reports leaves
                     the keyboard unanswering for that long (the window the
                     reconnect probe's 3-strike debounce exists for)
      disconnected   every write raises, as an unplugged device does
      boot_crash_on_reboot  the Nth cmd 43 reboot (1-based) stalls in boot, the
                     late-boot guard resets it, and it comes back with a FRESH
                     watchdog record on the master (phase=1:0x16e1, the field one)
      boot_hang_on_reboot   the Nth cmd 43 reboot never comes back: every write
                     afterwards raises, as a board wedged outside the guard does

    Bulk pipe (MockPipe, mock_pipe.py):
      pipe_busy      the serial port cannot be opened (another program holds it)
      pipe_drop_chunks   {offset: n}  the FW_CHUNK frame at that offset arrives
                     with a bad CRC: counted, never answered
      pipe_reject_chunks {offset: n}  it is NACKed with the cursor (a failed
                     relay to the slave half)

    API level (PolyKybdMock, by method name):
      fail           {method: n}  return a failure without doing anything
      raises         {method: n}  raise OSError
    """
    drop_replies: dict = field(default_factory=dict)
    nack: dict = field(default_factory=dict)
    erase_polls: int = 0
    chunk_resync: dict = field(default_factory=dict)
    fontpack_commit: list = field(default_factory=list)
    fw_confirm_polls: int = 1
    fw_confirm: str = "accept"
    fw_signature_valid: bool = True
    deaf_after_images: tuple | None = None
    disconnected: bool = False
    boot_crash_on_reboot: int | None = None
    boot_hang_on_reboot: int | None = None
    pipe_busy: bool = False
    pipe_drop_chunks: dict = field(default_factory=dict)
    pipe_reject_chunks: dict = field(default_factory=dict)
    fail: dict = field(default_factory=dict)
    raises: dict = field(default_factory=dict)

    @staticmethod
    def take(table: dict, key) -> bool:
        """Consume one firing of ``key`` from ``table``; True if it fired."""
        n = table.get(key, 0)
        if n <= 0:
            return False
        table[key] = n - 1
        return True


@dataclass
class _Staging:
    """A BEGIN..COMMIT transfer in flight (font pack or firmware image)."""
    size: int
    crc: int
    target: int                     # bundle id, or -1 for the firmware image
    data: bytearray
    cursor: int = 0
    erase_polls: int = 0


class MockFirmware:
    """The keyboard, one report at a time. Drop-in for ``hid.Device``."""

    def __init__(self, protocol: int, *, settings: DeviceSettings | None = None,
                 sim: OverlayFirmwareSim | None = None, faults: FaultPlan | None = None,
                 name: str = "PolyKybdMock", version: str = "1.0.0", hw: str = "0",
                 languages: list[str] | None = None, lang: str = "enUS",
                 bundle_versions: dict[int, int] | None = None,
                 letter_map: dict[int, int] | None = None,
                 mru_letter_translate: bool = False,
                 pipe: bool | None = None,
                 clock=time.monotonic):
        self.protocol = protocol
        self.settings = settings or DeviceSettings()
        self.sim = sim or OverlayFirmwareSim()
        self.faults = faults or FaultPlan()
        self.name, self.version, self.hw = name, version, hw
        self.languages = list(languages or ["enUS", "deAT", "koKR", "frFR", "itIT", "esES"])
        self.lang = lang
        # translate_a_to_z(): the firmware re-addresses A..Z by the active
        # language on letter-addressed uploads only; under MIRROR_OVERLAYS the
        # address is a pool slot (qmk_firmware#327). Identity for enUS.
        # mru_letter_translate=True reproduces the firmware before that fix.
        self.letter_map = dict(letter_map or {})
        self.mru_letter_translate = mru_letter_translate
        self.clock = clock
        self.lock = threading.Lock()

        self.fresh_boot = True
        self.reboot_count = 0     # cmd 43 reboots taken (the boot-loop diagnostic)
        self.crash_record = None  # the master's archived 48-byte record (cmd 39)
        self.crash_fresh = False
        # cmd 50 (v37): the flash unique IDs of the half the host talks to and of the
        # other half. None = no usable ID (flag bit clear). Tests set them.
        self.hw_uid_own: bytes | None = bytes.fromhex("e66038b7c32f5a2c")
        # v39 VIA values (hid_com.c legacy_command_kb). RAM state of the RGB matrix,
        # the firmware's debug_enable (gates the switch matrix read) and the rows.
        # rgb_stored: the EEPROM settings a reboot restores (the VIA setters are RAM only).
        self.rgb_stored = {"enabled": True, "mode": 1, "val": 20, "speed": 128, "hue": 0, "sat": 255}
        self.rgb = dict(self.rgb_stored)
        self.rgb_busy = False            # the flash cue, a tutorial or Doom has the matrix
        self.rgb_max_brightness = 100     # RGB_MATRIX_MAXIMUM_BRIGHTNESS (both variants)
        self.rgb_effect_max = 40          # RGB_MATRIX_EFFECT_MAX
        self.debug_enable = False
        self.matrix_rows = [0] * 10
        self._boot_time = clock()
        self.hw_uid_other: bytes | None = bytes.fromhex("e66038b7c3284d26")
        self.state_generation = 0
        self._reset_agent_keys()
        # What owns the keycaps, as the GET_ID 'A' block reports it (v28): 0 none,
        # 1 the Eden intro, 2 the Eden screensaver. Tests set it.
        self.anim_state = 0
        self.overlay_flags = 0
        self.bootloader_requested = False
        self.handedness_left: bool | None = None
        self.settings_bytes: dict[int, int] = {}   # cmd -> stored value byte
        self.glyph_placement = 0                   # cmd 30 v26: 0 centre, 1 top-left
        self.layer_names = ["Qwerty", "Stag!", "ColemkDH", "Neo", "Workman", "Fn", "Numpad", "Utility"]

        # Font-pack slots: {bundle id: content_version}; data only once flashed.
        self.bundle_versions: dict[int, int] = dict(bundle_versions or {})
        self.bundle_data: dict[int, bytes] = {}
        self._staging: _Staging | None = None
        self._fw_staging: _Staging | None = None
        self._active: _Staging | None = None    # the target the last BEGIN selected
        self._fw_signature: dict[int, bytes] = {}
        self._fw_prompt_polls = 0
        self.fw_staged_valid = False
        self.running_image = b""
        self._apply_pending = False

        # Fragment context (fill_overlay.c), for the multi-report encodings.
        self._ctx: dict = {}

        # Inspection
        self.replies: deque[bytes] = deque()
        self.writes: list[bytes] = []
        self.refused: list[Refusal] = []
        self.reports = Counter()          # cmd -> reports received
        self.prc_records: list[bytes] = []
        self.image_reports = 0
        self.mapping_reports = 0
        # Display positions drawn dimmed (display_dim_bits); cleared with the usage bits.
        self.dim_positions: set[int] = set()
        # Display positions drawn without the legend (display_to_pool bit 15);
        # cleared by a mapping reset, like the table they are stored in.
        self.no_legend_positions: set[int] = set()
        self.fill_reports = 0
        self.control_reports = 0
        self._burst_images = 0
        self._deaf_until = 0.0

        # The bulk pipe (poly_pipe.c), a second USB interface. None = present from
        # the protocol it shipped with (v23); True/False force it.
        if pipe is None:
            pipe = protocol >= PIPE_MIN_PROTOCOL
        self.pipe: MockPipe | None = MockPipe(self) if pipe else None

    # -- hid.Device interface ----------------------------------------------

    def write(self, report) -> int:
        if self.faults.disconnected:
            raise OSError("device disconnected (injected fault)")
        report = bytes(report)
        payload = report[1:] if len(report) > REPORT_SIZE else report
        with self.lock:
            self.writes.append(payload)
            reply = self._dispatch(payload)
            if reply is not None:
                cmd = payload[1] if payload and payload[0] == POLY else -1
                if self.deaf() or FaultPlan.take(self.faults.drop_replies, cmd):
                    reply = None
            if isinstance(reply, list):
                self.replies.extend(reply)          # a multi-report answer
            elif reply is not None:
                self.replies.append(reply)
        return len(report)

    def read(self, size, timeout=0) -> bytes:
        with self.lock:
            return self.replies.popleft() if self.replies else b""

    def close(self):
        pass

    # -- device lifecycle ---------------------------------------------------

    def deaf(self) -> bool:
        return self.clock() < self._deaf_until

    def _reset_agent_keys(self) -> None:
        """Agent keys (cmd 45/46, v31) and key attention (cmd 47, v32): RAM only, as
        on the keyboard, so a reboot clears them."""
        self.ai_mode = False
        self.ai_states = [0] * 10
        self.ai_slots = [0xFFFF] * 12
        self.ai_flags = 0
        self.ai_page = (0, 0, 0)   # v36: page shown, page count, finished-elsewhere counter
        self.ai_events = []        # [(seq, key)], the newest 8
        self.ai_seq = 0
        self.ai_cards = {}         # pool slot -> bytearray(360)
        self.screen_fx = None      # cmd 52: (effect, seconds)
        self.key_attention = None  # cmd 47: (row, col, count, period ms)
        self.key_guide = None      # cmd 47 op 2: (steps, target, count, period ms)
        # cmd 49, the host tutorial: what the halves show and what the master watches.
        self.tutorial_text = ("", "")
        self.tutorial_spotlight = None   # None = off, else the set of (row, col) left lit
        self.tutorial_reveal = None      # (row, col) of the last reveal
        self.tutorial_conds = []         # [(kind, a, b)]
        self.tutorial_matched = 0

    def tutorial_press(self, row: int, col: int, keycode: int) -> None:
        """Test hook: a key press the master's process_record would see."""
        for i, (kind, a, b) in enumerate(self.tutorial_conds):
            if (kind == 1 and (a, b) == (row, col)) or (kind == 3 and a | b << 8 == keycode):
                self.tutorial_matched |= 1 << i

    def tutorial_layers(self, layers_on: int) -> None:
        """Test hook: the layer state (layer_state | default_layer_state)."""
        for i, (kind, a, _b) in enumerate(self.tutorial_conds):
            if kind == 2 and layers_on & (1 << a):
                self.tutorial_matched |= 1 << i

    def reboot(self) -> None:
        """A reset: RAM state goes, flash (bundles, staged image) stays."""
        self.fresh_boot = True
        self._reset_agent_keys()
        self.overlay_flags = 0
        self.sim.reset_all()
        # The no-legend bits are stored in the mapping table, which reset_all clears.
        self.no_legend_positions.clear()
        self._ctx = {}
        self._staging = None
        self._active = None
        if self._apply_pending:
            self.running_image = bytes(self._fw_staging.data[:self._fw_staging.size])
            self.fw_staged_valid = False
            self._apply_pending = False
        self._deaf_until = 0.0
        # v41 user languages: an upload in progress is RAM state; the slots are flash.
        self.user_upload = None
        # v39 VIA values: RAM-only RGB changes go, uptime starts again from 0.
        self.rgb = dict(self.rgb_stored)
        self._boot_time = self.clock()
        # Runtime combos: RAM goes, the flash sector stays (firmware poly_combos_init).
        if hasattr(self, "combo_records"):
            from polyhost.device.command_ids import Combos
            self.combo_records = (copy.deepcopy(self.combos_flash) if self.combos_flash else
                                  {Combos.KIND_COMBO: [[0] * 5 for _ in range(Combos.COMBO_SLOTS)],
                                   Combos.KIND_TAP_DANCE: [[0] * 5 for _ in range(Combos.TAP_DANCE_SLOTS)]})

    def reported_bundle_versions(self) -> dict[int, int]:
        """What the GET_ID 'V' block carries ({} below protocol 6)."""
        if self.protocol < GET_ID_VERSION_BLOCK_MIN:
            return {}
        return {i: self.bundle_versions.get(i, 0) for i in range(bundle_slot_count(self.protocol))}

    def pop_fresh_boot(self) -> bool:
        was, self.fresh_boot = self.fresh_boot, False
        return was

    # -- dispatch -----------------------------------------------------------

    def _refuse(self, cmd: int, reason: str) -> None:
        self.refused.append(Refusal(cmd, reason))

    def _dispatch(self, p: bytes) -> bytes | None:
        if not p:
            return None
        if p[0] != POLY:
            if p[0] in _VIA_VALUE_IDS:
                return self._via_value(p)
            return _pad(p)          # dynamic keymap (VIA ids): the firmware echoes
        cmd = p[1]
        self.reports[cmd] += 1
        if cmd in _IMAGE_CMDS:
            self.image_reports += 1
            self._burst_images += 1
        elif cmd not in _MAPPING_CMDS and cmd != Cmd.FILL_POOL_FROM_ICON.value:
            self._end_burst()
        if not command_known(cmd, self.protocol):
            reason = (f"retired at protocol {RETIRED_CMDS[cmd]}" if cmd in RETIRED_CMDS
                      else f"needs protocol {CMD_MIN_PROTOCOL[cmd]}" if cmd in CMD_MIN_PROTOCOL
                      else "unknown command")
            self._refuse(cmd, f"cmd {cmd} ({reason}) sent to a protocol-{self.protocol} keyboard")
            return _pad(bytes(p[:2]) + b"!" + bytes(p[3:]))
        if FaultPlan.take(self.faults.nack, cmd):
            return _reply(cmd, False)
        handler = self._HANDLERS.get(cmd)
        if handler is None:
            return _reply(cmd)       # accepted, nothing modelled beyond the ACK
        return handler(self, p)

    def _via_value(self, p: bytes) -> bytes | None:
        """VIA's ids 0x02 / 0x03 / 0x07 / 0x08 (v39). Older firmware sends no reply."""
        if self.protocol < VIA_VALUES_MIN:
            self._refuse(p[0], f"legacy id {p[0]:#04x} (needs protocol {VIA_VALUES_MIN}) "
                               f"sent to a protocol-{self.protocol} keyboard")
            return None
        r = bytearray(_pad(p))
        ok = False
        if r[0] == 0x02 and r[1] == 0x01:             # uptime, big-endian ms
            ms = int((self.clock() - self._boot_time) * 1000) & 0xFFFFFFFF
            r[2:6] = ms.to_bytes(4, "big")
            ok = True
        elif r[0] == 0x02 and r[1] == 0x03 and self.debug_enable:   # switch matrix
            off = r[2]
            for i, row in enumerate(self.matrix_rows[off:off + 28]):
                r[3 + i] = row & 0xFF
            ok = True
        elif r[0] == 0x03 and r[1] == 0x05:           # device indication
            self.rgb["enabled"] = not self.rgb["enabled"]
            ok = True
        elif r[0] in (0x07, 0x08) and r[1] == 3:
            ok = self._via_rgb(r[0] == 0x07, r)
        if not ok:
            r[0] = 0xFF                               # id_unhandled
        return bytes(r)

    def _via_rgb(self, set_: bool, r: bytearray) -> bool:
        g, v = self.rgb, r[3:]
        vid = r[2]
        if vid == 1:
            if set_:
                g["val"] = (v[0] * (self.rgb_max_brightness + 1)) >> 8
            else:
                m = self.rgb_max_brightness   # rounded up (hid_com.c)
                r[3] = (min(g["val"], m) * 255 + m - 1) // m
        elif vid == 2:
            if set_:
                if v[0] == 0:
                    g["enabled"] = False
                else:
                    g["enabled"] = True
                    g["mode"] = min(max(v[0], 1), self.rgb_effect_max - 1)
            else:
                r[3] = g["mode"] if g["enabled"] else 0
        elif vid == 3:
            if set_:
                g["speed"] = v[0]
            else:
                r[3] = g["speed"]
        elif vid == 4:
            if set_:
                g["hue"], g["sat"] = v[0], v[1]
            else:
                r[3], r[4] = g["hue"], g["sat"]
        elif vid == 5 and set_ and self.protocol >= RGB_SAVE_MIN:
            if v[0] > 2 or self.rgb_busy:
                return False
            self.rgb_stored = dict(g, enabled=g["enabled"] if v[0] == 2 else v[0] == 1)
        else:
            return False
        return True

    def _end_burst(self) -> None:
        plan = self.faults.deaf_after_images
        if plan and self._burst_images >= plan[0]:
            self._deaf_until = self.clock() + plan[1]
        self._burst_images = 0

    # -- identity / language ------------------------------------------------

    def _get_id(self, p):
        text = f"{self.name} {self.version} P{self.protocol} HW{self.hw} ".encode()
        head = bytes([ord("P"), Cmd.GET_ID.value, ord("*" if self.fresh_boot else ".")])
        self.fresh_boot = False
        body = head + text + b"\x00"
        if self.protocol >= GET_ID_VERSION_BLOCK_MIN:
            versions = self.reported_bundle_versions()
            block = bytes([ord("V"), len(versions)])
            for i in range(len(versions)):
                block += struct.pack("<H", versions[i])
            if len(body) + len(block) <= REPORT_SIZE:
                body += block
        if self.protocol >= GET_ID_GENERATION_BLOCK_MIN and len(body) + 3 <= REPORT_SIZE:
            body += b"G" + struct.pack("<H", self.state_generation & 0xFFFF)
        if self.protocol >= GET_ID_ANIM_BLOCK_MIN and len(body) + 2 <= REPORT_SIZE:
            body += bytes([ord("A"), self.anim_state & 0xFF])
        return _pad(body)

    def _get_lang(self, p):
        return _reply(Cmd.GET_LANG.value, body=self.lang.encode())

    def _change_lang(self, p):
        lang = bytes(p[2:6]).decode(errors="replace")
        if lang not in self.languages:
            return _reply(Cmd.CHANGE_LANG.value, False)
        self.lang = lang
        return _reply(Cmd.CHANGE_LANG.value, body=lang.encode())

    def _listed_languages(self):
        """The languages cmd 27 and cmd 53 ops 0 and 3 list: the built-ins, then the user
        languages with a new language among index 0..2 (hid_com.c user_lang_list_codes
        with ULANG_USER_LANGS_V49). From v51 the others are in cmd 53 op 4 only."""
        from polyhost.device.command_ids import UserLang
        slots = getattr(self, "user_slots", None)
        if slots is None:
            return list(self.languages)
        return list(self.builtin_languages) + [
            s["code"] for s in slots[:UserLang.COUNT_V48] if s and not s["override"]]

    def _user_lang_count(self) -> int:
        from polyhost.device.command_ids import UserLang
        return UserLang.COUNT_V51 if self.protocol >= 51 else UserLang.COUNT_V48

    def _lang_list_packed(self, p):
        from polyhost.services import iso_lang_country
        listed = self._listed_languages()
        if self.protocol >= LANG16_MIN_PROTOCOL:   # a 2-byte count (LE) from v49
            # encode_packed writes a 1-byte count, so encode the pairs one by one.
            data = len(listed).to_bytes(2, "little") + b"".join(
                iso_lang_country.encode_packed([code])[1:] for code in listed)
        else:
            data = iso_lang_country.encode_packed(listed)   # count byte included
        return self._multi_report(Cmd.GET_LANG_LIST_PACKED.value, data)

    def _builtin_tags(self):
        """The real tag of every built-in code res/lang_sets.json lists, as the firmware
        has them; "xx-YY" from the code for one it does not list."""
        from polyhost.services import lang_sets
        builtin = list(getattr(self, "builtin_languages", self.languages))
        known = lang_sets.load_tags()
        all_codes = lang_sets.codes_of(lang_sets.load(), max(known)) if known else []
        real = dict(zip(all_codes, known[max(known)])) if known else {}
        return [real.get(c, f"{c[:2]}-{c[2:]}") for c in builtin]

    def _regional_flags(self, p):
        """cmd 54 (protocol v50+), firmware lib/hid/hid_com.c hid_cmd_54: op 0 reads,
        op 1 sets the 64-bit mask in [3..10]; every ACK carries the mask in use."""
        op = p[2]
        if op == 1:
            self.regional_mask = int.from_bytes(bytes(p[3:11]), "little")
        elif op != 0:
            return _reply(Cmd.REGIONAL_FLAGS.value, False)
        return _reply(Cmd.REGIONAL_FLAGS.value,
                      body=getattr(self, "regional_mask", 0).to_bytes(8, "little"))

    # The kana that wait (None: the keyboard makes none now). A test types with ime_type()
    # and presses keys with ime_ask(); what the computer got is in ime_typed.
    ime_waiting = None
    ime_script = 1                   # TextConversion.KANA ...: what the letters are
    ime_intl = False
    ime_serial = 0
    ime_request = (0, 0, 0)          # kind, id, argument
    ime_list = None                  # (serial, count, page, pages, small slots, large slots)
    ime_converts = False

    def ime_type(self, waiting):
        self.ime_waiting = waiting
        self.ime_serial = (self.ime_serial + 1) & 0xFF
        if not waiting:
            self.ime_list = None

    def ime_ask(self, kind, arg=0):
        if not self.ime_converts:
            return False
        self.ime_request = (kind, (self.ime_request[1] + 1) & 0xFF, arg)
        self.ime_parts = b""
        return True

    def _text_conversion(self, p):
        """cmd 55 (protocol v62+), firmware keys_com/ime_candidates.c."""
        from polyhost.device.command_ids import TextConversion as T
        from polyhost.util import prc_codec
        import numpy as np
        cmd, op = Cmd.TEXT_CONVERSION.value, p[2]
        text = (self.ime_waiting or "").encode("utf-16-le")
        kind, ident, arg = self.ime_request
        if op == T.READ:
            self.ime_converts = self.ime_waiting is not None and bool(p[4] & self.ime_script)
            flags = (self.ime_script << 4 | (T.MAKES_KANA if self.ime_waiting is not None else 0)
                     | (T.INTL_HELD if self.ime_intl else 0))
            return _reply(cmd, body=bytes([
                flags, self.ime_serial, kind, ident, arg, self.ime_list[0] if self.ime_list else 0,
                len(text) // 2, p[3]]) + text[2 * p[3]:2 * (p[3] + T.READ_CHARS)])
        if op == T.PICTURES:
            at, done = 3, False
            while at + 7 <= REPORT_SIZE and p[at + 6]:
                slot, (top, left, h, w, n) = p[at] | p[at + 1] << 8, p[at + 2:at + 7]
                payload = bytes(p[at + 7:at + 7 + n])
                at += 7 + n
                index = slot & ~T.FIRST_STRIP
                if at > REPORT_SIZE or index >= OVERLAY_POOL_CAPACITY or not h or not w or top + h > FRAME_H or left + w > FRAME_W:
                    return _reply(cmd, False)
                old = np.frombuffer(bytes(self.sim.frame(index)), dtype=np.uint8)
                image = np.unpackbits(old).reshape(FRAME_H, FRAME_W)
                image[slice(None) if slot & T.FIRST_STRIP else slice(top, top + h)] = 0
                image[top:top + h, left:left + w] = prc_codec.decode(payload, h, w)
                self._put(index, bytearray(np.packbits(image).tobytes()), False)
                done = True
            return _reply(cmd, done)
        if op == T.SHOW:
            slots = [p[i] | p[i + 1] << 8 for i in range(6, 46, 2)]
            if p[4] > T.KEYS or any(s >= OVERLAY_POOL_CAPACITY and s != T.NO_SLOT for s in slots) or (p[4] and not text):
                return _reply(cmd, False)
            if kind in (T.ASK_PAGE_NEXT, T.ASK_PAGE_PREV):
                self.ime_request = (T.ASK_NOTHING, ident, arg)
            self.ime_list = (p[3], p[4], p[5] >> 4, p[5] & 0x0F, slots[:p[4]], slots[10:10 + p[4]])
            return _reply(cmd)
        if op == T.ANSWER:
            _id, used, total, at, n = p[3:8]
            if kind == T.ASK_NOTHING or _id != ident:
                return _reply(cmd, False)
            if total:
                if kind not in (T.ASK_SPACE, T.ASK_PICK):
                    return _reply(cmd, False)
                if not at:
                    self.ime_parts = b""
                if total > 64 or not n or 2 * at != len(self.ime_parts) or at + n > total:
                    return _reply(cmd, False)
                self.ime_parts += bytes(p[8:8 + 2 * n])
                if len(self.ime_parts) < 2 * total:
                    return _reply(cmd)
                typed, rest = self.ime_parts.decode("utf-16-le"), self.ime_waiting[used:]
            else:
                typed, rest = "", self.ime_waiting
            self.ime_request = (T.ASK_NOTHING, ident, arg)
            # Space ended the text: the rest goes out as kana. Chinese letters wait again.
            if kind == T.ASK_SPACE and (self.ime_script == T.KANA or not total):
                typed, rest = typed + rest, ""
            self.ime_typed = getattr(self, "ime_typed", "") + typed
            self.ime_type(rest)
            return _reply(cmd)
        return _reply(cmd, False)

    def _lang_set(self, p):
        """cmd 53 (protocol v46+), firmware lib/hid/hid_com.c hid_cmd_53. The set version
        is the res/lang_sets.json set whose codes are the built-in list, else 0xFFFF (a
        set no host has), so the host pages the codes as it would for a newer firmware."""
        from polyhost.device.command_ids import LangSet
        from polyhost.services import lang_sets
        builtin = list(getattr(self, "builtin_languages", self.languages))
        slots = self._listed_languages()[len(builtin):]
        op = p[2]
        if op in (LangSet.OP_TAG_INFO, LangSet.OP_TAGS) and self.protocol < 47:
            return _reply(Cmd.LANG_SET.value, False)
        if op == LangSet.OP_USER_LANGS:
            return self._lang_set_user_langs(p)
        tags = self._builtin_tags()
        if op == LangSet.OP_TAG_INFO:
            sets = lang_sets.load()
            version = next((v for v, _a in sets if lang_sets.codes_of(sets, v) == builtin), 0xFFFF)
            # As hid_com.c (v48): the slots op 0 lists, with each slot's own tag.
            slot_tag = {s["code"]: s["tag"] for s in getattr(self, "user_slots", []) if s}
            body = (version.to_bytes(2, "little") + lang_sets.tag_crc32(tags).to_bytes(4, "little")
                    + len(builtin).to_bytes(2, "little") + bytes([len(slots)])
                    + b"".join(lang_sets.tag_record(slot_tag.get(c, f"{c[:2]}-{c[2:]}"))
                               for c in slots))
            return _reply(Cmd.LANG_SET.value, body=body)
        if op == LangSet.OP_INFO:
            sets = lang_sets.load()
            version = next((v for v, _a in sets if lang_sets.codes_of(sets, v) == builtin), 0xFFFF)
            body = (version.to_bytes(2, "little") + lang_sets.crc32(builtin).to_bytes(4, "little")
                    + len(builtin).to_bytes(2, "little") + bytes([len(slots)])
                    + "".join(slots).encode())
            return _reply(Cmd.LANG_SET.value, body=body)
        first = p[3] | (p[4] << 8)
        if op == LangSet.OP_TAGS and first < len(builtin):
            page = tags[first:first + LangSet.TAGS_PER_REPORT]
            body = (first.to_bytes(2, "little") + bytes([len(page)])
                    + b"".join(lang_sets.tag_record(t) for t in page))
            return _reply(Cmd.LANG_SET.value, body=body)
        if op != LangSet.OP_CODES or first >= len(builtin):
            return _reply(Cmd.LANG_SET.value, False)
        page = builtin[first:first + LangSet.CODES_PER_REPORT]
        body = first.to_bytes(2, "little") + bytes([len(page)]) + "".join(page).encode()
        return _reply(Cmd.LANG_SET.value, body=body)

    def _lang_set_user_langs(self, p):
        """cmd 53 op 4 (protocol v51): 4 user languages per report, each [0] flags
        (bit 0 filled, bit 1 override), [1..4] code, [5..13] tag; empty ones all zero."""
        from polyhost.device.command_ids import LangSet
        from polyhost.services import lang_sets
        count = self._user_lang_count()
        first = p[3] | (p[4] << 8)
        if self.protocol < 51 or first >= count:
            return _reply(Cmd.LANG_SET.value, False)
        slots = getattr(self, "user_slots", None) or [None] * count
        n = min(LangSet.USER_LANGS_PER_REPORT, count - first)
        body = bytearray([first, count, n])
        for st in slots[first:first + n]:
            if not st:
                body += bytes(LangSet.USER_LANG_ENTRY_BYTES)
                continue
            body += bytes([LangSet.USER_LANG_FILLED
                           | (LangSet.USER_LANG_OVERRIDE if st["override"] else 0)])
            body += st["code"].encode() + lang_sets.tag_record(st["tag"])
        return _reply(Cmd.LANG_SET.value, body=bytes(body))

    @staticmethod
    def _multi_report(cmd: int, data: bytes) -> list[bytes]:
        """A payload longer than one report: every report carries the "P<cmd>."
        header and the reader concatenates the bodies."""
        chunk = REPORT_SIZE - 3
        return [_reply(cmd, body=data[i:i + chunk])
                for i in range(0, max(len(data), 1), chunk)]

    # -- settings-style commands ------------------------------------------

    def _brightness(self, p):
        if p[3] and self.protocol < BRIGHTNESS_FLAGS_MIN:
            self._refuse(p[1], f"brightness flags 0x{p[3]:x} need protocol {BRIGHTNESS_FLAGS_MIN}")
        self.settings_bytes[p[1]] = p[2]
        return _reply(p[1])

    def _unicode_mode(self, p):
        if p[3] and self.protocol < UNICODE_VOLATILE_MIN:
            # Older firmware ignores data[3] and PERSISTS the mode.
            self._refuse(p[1], f"volatile unicode mode needs protocol {UNICODE_VOLATILE_MIN}")
        if p[2] == MAC_COMPOSE_VALUE and self.protocol < MAC_COMPOSE_MIN:
            self._refuse(p[1], f"MacCompose needs protocol {MAC_COMPOSE_MIN}")
            return _reply(p[1], ok=False)
        if p[2] > 4 and p[2] != MAC_COMPOSE_VALUE:
            return _reply(p[1], ok=False)   # a closed set: 5 and 7+ are NACKed
        self.settings_bytes[p[1]] = p[2]
        return _reply(p[1])

    def _get_or_set(self, p):
        """The 0xFF-queries-else-sets shape of cmds 28/29/30/34/40."""
        cmd = p[1]
        if cmd == Cmd.SET_OS.value and p[2] < 0xFE and p[2] >= (12 if self.protocol >= 45 else 8):
            # cmd 29: the firmware takes an OS value below POLY_OS_COUNT only (8 before
            # protocol 45, which added Xfce, Cinnamon, COSMIC and MATE as 8..11).
            self._refuse(cmd, f"OS value {p[2]} needs protocol 45")
            return _reply(cmd, False)
        if p[2] != 0xFF:
            self.settings_bytes[cmd] = p[2]
            self.state_generation += 1
        value = self.settings_bytes.get(cmd, 0)
        if cmd == Cmd.IDLE_TIMEOUT.value:
            from polyhost.device.command_ids import IdleTimeout
            try:
                seconds = IdleTimeout(value).seconds
            except ValueError:
                seconds = 0
            return _reply(cmd, body=bytes([value]) + struct.pack("<H", seconds))
        return _reply(cmd, body=bytes([value]))

    def _idle_timeout(self, p):
        """cmd 40: 0..5 sets the idle timeout and 0xFF reads it (v18). v44 adds the
        display turn-off: 0x80 + preset sets it and 0xFE reads it. Firmware from v18
        to v43 NACKs those values, as it NACKs every value outside 0..5 and 0xFF."""
        from polyhost.device.command_ids import (TurnOffTime, TURN_OFF_WIRE_QUERY,
                                                 TURN_OFF_WIRE_SET_BASE)
        cmd, arg = p[1], p[2]
        is_turn_off = (arg == TURN_OFF_WIRE_QUERY
                       or TURN_OFF_WIRE_SET_BASE <= arg < TURN_OFF_WIRE_SET_BASE + 0x40)
        if not is_turn_off:
            reply = self._get_or_set(p)
            if self.protocol >= 44:   # v44 echoes the request byte in data[6]
                reply = reply[:6] + bytes([arg]) + reply[7:]
            return reply
        if self.protocol < 44:
            self._refuse(cmd, "the display turn-off needs protocol 44")
            return _reply(cmd, ok=False)
        if arg != TURN_OFF_WIRE_QUERY:
            value = arg - TURN_OFF_WIRE_SET_BASE
            if value >= len(TurnOffTime):
                return _reply(cmd, ok=False)   # a closed set
            self.turn_off = value
            self.state_generation += 1
        value = getattr(self, "turn_off", TurnOffTime.MIN_20.value)
        # data[6] echoes the request byte (v44), as every v44 cmd 40 reply does.
        return _reply(cmd, body=bytes([value]) + struct.pack("<H", TurnOffTime(value).seconds)
                      + bytes([arg]))

    def _idle_state(self, p):
        """cmd 15: 0 stops idle, any other value starts it. v44 gives 2 the meaning
        "turn the displays off now". Older firmware starts idle on 2 and does not
        NACK it, so the refusal is recorded for the protocol sweep only."""
        from polyhost.device.command_ids import IDLE_STATE_TURN_OFF_NOW
        if p[2] == IDLE_STATE_TURN_OFF_NOW:
            if self.protocol < 44:
                self._refuse(p[1], "turn off now needs protocol 44 (older firmware starts idle)")
            else:
                self.displays_off = True
        elif p[2] == 0:
            self.displays_off = False
        return _reply(p[1])

    def _tap_terms(self, p):
        """cmd 44: op p[2] (0 query, 1 set), terms in p[3..6], 0xFFFF keeps one.
        v30: Auto Shift op p[7] (0 keep, 1 off, 2 on), timeout p[8..9] (0 or
        0xFFFF keeps it); a v29 keyboard ignores those bytes, as the firmware does.
        Validates every field before applying any, as the firmware does."""
        from polyhost.device.command_ids import TapTerms
        tap = getattr(self, "tapping_term", TapTerms.DEFAULT_TAPPING_MS)
        flow = getattr(self, "flow_tap_term", TapTerms.DEFAULT_FLOW_TAP_MS)
        has_auto_shift = self.protocol >= 30
        op = p[2]
        new_tap = p[3] | (p[4] << 8)
        new_flow = p[5] | (p[6] << 8)
        as_op = p[7] if has_auto_shift else TapTerms.AUTO_SHIFT_OP_KEEP
        as_ms = (p[8] | (p[9] << 8)) if has_auto_shift else TapTerms.AUTO_SHIFT_MS_KEEP
        if as_ms == TapTerms.KEEP:
            as_ms = TapTerms.AUTO_SHIFT_MS_KEEP
        ok = op == 0
        if op == 1:
            ok = ((new_tap == TapTerms.KEEP or TapTerms.tapping_valid(new_tap))
                  and (new_flow == TapTerms.KEEP or TapTerms.flow_tap_valid(new_flow))
                  and as_op <= TapTerms.AUTO_SHIFT_OP_ON
                  and (as_ms == TapTerms.AUTO_SHIFT_MS_KEEP or TapTerms.auto_shift_valid(as_ms)))
            if ok:
                if new_tap != TapTerms.KEEP:
                    tap = self.tapping_term = new_tap
                if new_flow != TapTerms.KEEP:
                    flow = self.flow_tap_term = new_flow
                if as_ms != TapTerms.AUTO_SHIFT_MS_KEEP:
                    self.auto_shift_ms = as_ms
                if as_op != TapTerms.AUTO_SHIFT_OP_KEEP:
                    self.auto_shift = as_op == TapTerms.AUTO_SHIFT_OP_ON
        flags = TapTerms.FLAG_FLOW_TAP
        as_ms_now = 0
        if has_auto_shift:
            flags |= TapTerms.FLAG_AUTO_SHIFT
            if getattr(self, "auto_shift", False):
                flags |= TapTerms.FLAG_AUTO_SHIFT_ON
            as_ms_now = getattr(self, "auto_shift_ms", TapTerms.DEFAULT_AUTO_SHIFT_MS)
        body = struct.pack("<HHBH", tap, flow, flags, as_ms_now)
        return _reply(p[1], ok, body=body)

    def ai_press(self, key: int) -> int:
        """Test hook: a press in AI mode (key 0..9, 10 pager, 11 '-', 12 '+'), as the
        firmware records it. Returns the event's seq."""
        self.ai_seq = self.ai_seq % 255 + 1
        self.ai_events = (self.ai_events + [(self.ai_seq, key)])[-8:]
        self.state_generation += 1
        return self.ai_seq

    def _ai(self, p):
        """cmd 45: op p[2]. 0 query, 1 set keys (CLOSED ranges), 2 read events."""
        op = p[2]
        if op == 0:
            return _reply(p[1], body=bytes([int(self.ai_mode), self.ai_seq, 10, 1]))
        if op == 1:
            states = list(p[3:13])
            flags = p[13]
            slots = [p[14 + 2 * i] | (p[15 + 2 * i] << 8) for i in range(12)]
            capacity = self.settings.OVERLAY_MAPPING_CAPACITY
            if (any(s > 5 for s in states) or flags & ~0x0F
                    or any(s != 0xFFFF and s >= capacity for s in slots)):
                return _reply(p[1], False)
            # v36 page bytes, after the 35 above; a v35 keyboard ignores them, as the
            # firmware does. A page not below its count is refused with the report.
            page = (p[38], p[39], p[40]) if self.protocol >= 36 else (0, 0, 0)
            if not (page[0] == 0 if page[1] == 0 else page[0] < page[1]):
                return _reply(p[1], False)
            self.ai_states, self.ai_flags, self.ai_slots = states, flags, slots
            self.ai_page = page
            return _reply(p[1])
        if op == 2:
            seen = p[3]
            seqs = [s for s, _ in self.ai_events]
            newer = (self.ai_events[seqs.index(seen) + 1:] if seen in seqs
                     else list(self.ai_events))
            body = bytes([self.ai_seq, len(newer)])
            for seq, key in newer:
                body += bytes([seq, key])
            return _reply(p[1], body=body)
        return _reply(p[1], False)

    def _ai_card(self, p):
        """cmd 46: p[2..3] slot (bits 0..9) and segment (bits 12..14), 60 bytes."""
        word = p[2] | (p[3] << 8)
        slot, segment = word & 0x3FF, (word >> 12) & 0x7
        if slot >= self.settings.OVERLAY_MAPPING_CAPACITY or segment > 5:
            return _reply(p[1], False)
        card = self.ai_cards.setdefault(slot, bytearray(360))
        card[segment * 60:(segment + 1) * 60] = bytes(p[4:64]).ljust(60, b"\x00")
        return _reply(p[1])

    def _screen_fx(self, p):
        """cmd 52: [2] op (0 stops, 1 starts), then the request (firmware
        base/screen_fx_plan.c checks the same fields). The emulated keyboard is a split72,
        so a valid start is accepted."""
        if p[2] == 0:
            self.screen_fx = None
            return _reply(p[1])
        if p[2] != 1 or len(p) < 50:
            return _reply(p[1], False)
        count, n, jitter, drift, period, spawn, life, flags, gravity = (
            p[3], p[4], p[7], p[8], p[9], p[10], p[11], p[12], p[13])
        vx, vy = (p[5] ^ 0x80) - 0x80, (p[6] ^ 0x80) - 0x80
        secs, frame_ms = p[14] | (p[15] << 8), p[16] | (p[17] << 8)
        moves_on = {0: vy > 0 or (vy == 0 and gravity > 0),
                    1: vy < 0 and (gravity == 0 or vy * vy >= 384 * gravity), 2: vx > 0, 3: vx < 0,
                    4: True, 5: vx > 0 and life > 0}
        per_key = bool(flags & 0x02)   # flags bit 1: needs spawn 4 (anywhere)
        ok = (1 <= count <= 48 and 1 <= n <= 4 and abs(vx) <= 32 and abs(vy) <= 32
              and jitter <= 16 and drift <= 4 and (drift == 0 or 4 <= period <= 64)
              and moves_on.get(spawn, False) and (not flags & 0x0C or flags >> 4)
              and flags >> 4 < (1 << n) and (not per_key or spawn == 4)
              and gravity <= 4
              and 1 <= secs <= 300 and 100 <= frame_ms <= 1000)
        if not ok:
            return _reply(p[1], False)
        self.screen_fx = {"count": count, "sprites": n, "vx": vx, "vy": vy, "spawn": spawn,
                          "life": life, "gravity": gravity, "per_key": per_key, "double": flags >> 4, "quad": bool(flags & 0x04), "epx": bool(flags & 0x08), "secs": secs,
                          "frame_ms": frame_ms,
                          "bitmaps": bytes(p[18:18 + n * 8])}
        return _reply(p[1])

    def _key_attention(self, p):
        """cmd 47: op 0 START (row, col, count, period / 100 ms, CLOSED 23..100),
        op 1 CANCEL. The emulated keyboard has a display on every key."""
        if p[2] == 1:
            self.key_attention = None
            self.key_guide = None
            return _reply(p[1])
        if p[2] == 2:
            return self._key_guide(p)
        if p[2] != 0 or p[3] >= 12 or p[4] >= 8 or not 23 <= p[6] <= 100:
            return _reply(p[1], False)
        self.key_attention = (p[3], p[4], p[5], p[6] * 100)
        self.key_guide = None
        return _reply(p[1])

    def _key_guide(self, p):
        """cmd 47 op 2 GUIDE (v34): count, period / 100 ms, target layer, n steps
        1..4, then {row, col, layer} per step. Same refusals as base/attn_guide.c."""
        if self.protocol < 34:
            return _reply(p[1], False)
        count, period, target, n = p[3], p[4], p[5], p[6]
        steps = [tuple(p[7 + 3 * i:10 + 3 * i]) for i in range(n)] if 1 <= n <= 4 else []
        layers = [s[2] for s in steps]
        if not steps or not 23 <= period <= 100 or target >= 13 or \
                any(r >= 12 or c >= 8 or lay >= 13 for r, c, lay in steps) or \
                target in layers or len(set(layers)) != len(layers):
            return _reply(p[1], False)
        self.key_guide = (steps, target, count, period * 100)
        self.key_attention = None
        return _reply(p[1])

    def _host_tutorial(self, p):
        """cmd 49 (v35): the same refusals as base/host_tutorial_plan.c."""
        rows, cols = self.settings.MATRIX_ROWS, self.settings.MATRIX_COLUMNS
        op = p[2]
        if op == 0:     # INFO
            return _reply(p[1], body=bytes([0x7F, 4, 10, 59]))
        if op == 1:     # TEXT
            pos, lines = 3, []
            for _ in range(2):
                if pos >= 64:
                    return _reply(p[1], False)
                n = p[pos]
                pos += 1
                if pos + n > 64 or any(not 0x20 <= ch <= 0x7E for ch in p[pos:pos + n]):
                    return _reply(p[1], False)
                lines.append(bytes(p[pos:pos + n]).decode("ascii"))
                pos += n
            self.tutorial_text = tuple(lines)
            return _reply(p[1])
        if op == 2:     # SPOTLIGHT
            flags, mask = p[3], p[4:14]
            bits = [b for b in range(80) if mask[b // 8] & (1 << (b % 8))]
            if flags & ~1 or any(b >= rows * cols for b in bits):
                return _reply(p[1], False)
            self.tutorial_spotlight = {divmod(b, cols) for b in bits} if flags & 1 else None
            return _reply(p[1])
        if op == 3:     # REVEAL
            if p[3] >= rows or p[4] >= cols:
                return _reply(p[1], False)
            self.tutorial_reveal = (p[3], p[4])
            return _reply(p[1])
        if op == 4:     # ARM
            n = p[3]
            conds = [tuple(p[4 + 3 * i:7 + 3 * i]) for i in range(n)] if n <= 4 else None
            if conds is None or any(
                    (k == 1 and (a >= rows or b >= cols)) or (k == 2 and (a >= 13 or b))
                    or k not in (1, 2, 3) for k, a, b in conds):
                return _reply(p[1], False)
            self.tutorial_conds, self.tutorial_matched = conds, 0
            return _reply(p[1])
        if op == 5:     # POLL
            flags = (1 if any(self.tutorial_text) else 0) | \
                    (2 if self.tutorial_spotlight is not None else 0) | \
                    (4 if self.tutorial_conds else 0)
            return _reply(p[1], body=bytes([flags, len(self.tutorial_conds),
                                            self.tutorial_matched, 0]))
        if op == 6:     # END
            self.tutorial_text, self.tutorial_spotlight = ("", ""), None
            self.tutorial_conds, self.tutorial_matched = [], 0
            return _reply(p[1])
        return _reply(p[1], False)

    def _combos(self, p):
        """cmd 48: runtime combos / tap dance, firmware poly_combos.c. Set changes the
        RAM records; commit copies them to `combos_flash` (the flash sector). Both
        kinds are validated as the firmware does, and a bad record changes nothing."""
        from polyhost.device.command_ids import Combos
        if not hasattr(self, "combo_records"):
            self.combo_records = {Combos.KIND_COMBO: [[0] * 5 for _ in range(Combos.COMBO_SLOTS)],
                                  Combos.KIND_TAP_DANCE: [[0] * 5 for _ in range(Combos.TAP_DANCE_SLOTS)]}
            self.combos_flash = None
        op = p[2]
        if op == Combos.OP_INFO:
            return _reply(p[1], body=bytes([Combos.COMBO_SLOTS, Combos.TAP_DANCE_SLOTS,
                                            Combos.REC_BYTES, Combos.FLAG_AVAILABLE, 50, 0]))
        if op == Combos.OP_COMMIT:
            self.combos_flash = copy.deepcopy(self.combo_records)
            return _reply(p[1], body=bytes([Combos.FLAG_COMMIT_OTHER_HALF]))
        kind, index = p[3], p[4]
        table = self.combo_records.get(kind)
        ok = table is not None and index < len(table)
        if ok and op == Combos.OP_SET:
            words = [p[5 + 2 * i] | (p[6 + 2 * i] << 8) for i in range(5)]
            valid = (Combos.combo_valid(words[:4], words[4]) if kind == Combos.KIND_COMBO
                     else Combos.tap_dance_valid(*words))
            if valid:
                table[index] = words
            ok = valid
        elif op != Combos.OP_GET:
            ok = False
        words = table[index] if table is not None and index < len(table) else [0] * 5
        body = bytes([kind, index]) + struct.pack("<5H", *words)
        return _reply(p[1], ok, body=body)

    def _user_lang_out(self, p, op, slot, st, answer):
        """cmd 51 ops 6..10 (v52): what the keys of a filled slot type, checked as
        base/user_lang_output.h does, and the typing mode."""
        from polyhost.device.command_ids import UserLang
        from polyhost.services import user_lang_outputs
        from polyhost.services.user_languages import UserLanguageError
        if op == UserLang.OP_TYPING:
            if p[4] != UserLang.TYPING_ASK:
                if p[4] > UserLang.TYPE_LEGENDS:
                    return answer(3)
                self.user_lang_typing = p[4]
            return answer(UserLang.OK, bytes([self.user_lang_typing]))
        if op == UserLang.OP_OUT_BEGIN:
            length = p[4] | (p[5] << 8)
            if not st:
                return answer(2)
            if length and not 66 <= length <= UserLang.OUT_MAX_BYTES:
                return answer(11)
            st["outputs"] = b""
            self.out_upload = {"slot": slot, "length": length, "data": bytearray()} if length else None
            return answer(UserLang.OK)
        if op == UserLang.OP_OUT_READ:
            off, n = p[4] | (p[5] << 8), p[6]
            if not st or not 1 <= n <= 56 or off + n > len(st["outputs"]):
                return answer(3)
            return answer(UserLang.OK, bytes([off & 0xFF, off >> 8, n]) + st["outputs"][off:off + n])
        up = self.out_upload if self.out_upload and self.out_upload["slot"] == slot else None
        if op == UserLang.OP_OUT_DATA:
            if not up:
                return answer(2)
            off, n = p[4] | (p[5] << 8), p[6]
            if n and off == up.get("last") and off + n == len(up["data"]):
                return answer(UserLang.OK)
            if off != len(up["data"]) or not 1 <= n <= 56 or off + n > up["length"]:
                return answer(3)
            up["data"] += bytes(p[7:7 + n])
            up["last"] = off
            return answer(UserLang.OK)
        if not up:                                       # OP_OUT_COMMIT
            return answer(UserLang.OK if st and st["outputs"][-4:] == bytes(p[4:8]) else 2)
        self.out_upload = None
        data = bytes(up["data"])
        if len(data) != up["length"]:
            return answer(3)
        if data[-4:] != bytes(p[4:8]):
            return answer(4)
        try:
            user_lang_outputs.decode(data)
        except UserLanguageError:
            return answer(11)
        if user_lang_outputs.has_shift_altgr(data) and self.protocol < 55:
            return answer(11)
        st["outputs"] = data
        return answer(UserLang.OK)

    def _user_lang(self, p):
        """cmd 51: user language slots, firmware keys_com/user_lang.c. Begin empties the
        slot, data appends in order, commit checks the CRC, every legend and the code
        rules as the firmware does; a refused commit leaves the slot empty. A slot with
        a new code is added to `languages`, which cmd 27 sends."""
        from polyhost.device.command_ids import UserLang
        from polyhost.services import lang_sets
        if not hasattr(self, "user_slots"):
            self.user_slots = [None] * self._user_lang_count()
            self.builtin_languages = list(self.languages)
            self.user_upload = None
            self.out_upload = None
            self.user_lang_typing = UserLang.TYPE_KEYS
        op, slot = p[2], p[3]

        def answer(status, body=b""):
            return _reply(p[1], status == UserLang.OK, body=bytes([status, slot]) + bytes(body))

        def relist():
            new = [s["code"] for s in self.user_slots if s and not s["override"]]
            self.languages = self.builtin_languages + new

        def builtin_with_tag(record):
            tags = self._builtin_tags()
            return next((i for i, t in enumerate(tags) if lang_sets.tag_record(t) == record), None)

        if slot >= len(self.user_slots):
            return answer(1)
        st = self.user_slots[slot]
        if op == UserLang.OP_INFO:
            flags = UserLang.INFO_AVAILABLE
            body = bytearray([len(self.user_slots), UserLang.KEYS, UserLang.VARIANTS, UserLang.CELL_WORDS, 0])
            if st:
                flags |= UserLang.INFO_FILLED | UserLang.INFO_OTHER_HALF
                flags |= UserLang.INFO_OVERRIDE if st["override"] else 0
                body += lang_sets.tag_record(st["tag"])
                # [19] is the byte form: a built-in at 252 or above has none (0xFF).
                legacy = st["base"] if st["override"] and st["base"] < UserLang.FIRST_LANG \
                    else UserLang.NO_BASE
                body += bytes([legacy]) + st["crc"].to_bytes(4, "little")
            else:
                body += bytes(UserLang.TAG_BYTES) + bytes([UserLang.NO_BASE]) + bytes(4)
            body[4] = flags
            number = UserLang.lang_number(slot, self.protocol)
            # [24] the byte form: 252..254 for the numbers 8189..8191 (v49+), else 0xFF
            if self.protocol < LANG16_MIN_PROTOCOL:
                byte_form = number
            elif number >= UserLang.FIRST_LANG16:
                byte_form = UserLang.FIRST_LANG + number - UserLang.FIRST_LANG16
            else:
                byte_form = UserLang.NO_BASE
            body += bytes([byte_form, UserLang.MAX_CHUNK])
            if self.protocol >= LANG16_MIN_PROTOCOL:   # v49: 16-bit base and number
                base = st["base"] if st and st["override"] else UserLang.NO_BASE16
                body += base.to_bytes(2, "little") + number.to_bytes(2, "little")
            if self.protocol >= 52:
                out = st.get("outputs", b"") if st else b""
                body += len(out).to_bytes(2, "little") + (out[-4:] or bytes(4))
                body += bytes([self.user_lang_typing])
            if self.protocol >= 53:
                flag = (st or {}).get("flag")
                body += (UserLang.NO_FLAG if flag is None else flag).to_bytes(2, "little")
            if self.protocol >= 54:
                picture = (st or {}).get("picture", b"")
                body += (zlib.crc32(picture) if picture else 0).to_bytes(4, "little")
            if self.protocol >= 56:
                body.append(UserLang.DIRECTIONS.index((st or {}).get("direction")))
            return answer(UserLang.OK, body)
        if op == UserLang.OP_BEGIN:
            record = bytes(p[5:5 + UserLang.TAG_BYTES])
            tag = lang_sets.tag_from_record(record)
            flags, flag = p[4], None
            if self.protocol >= 53 and flags & UserLang.REQ_FLAG:
                flags &= ~UserLang.REQ_FLAG
                flag = p[14] | (p[15] << 8)
                own = self.protocol >= 54 and flag == UserLang.PICTURE_FLAG
                if flag >= len(self.builtin_languages) and not own:
                    return answer(12)
            direction = None
            if self.protocol >= 56:                      # both bits together are refused
                direction = next((d for d, bit in UserLang.REQ_DIRECTION.items()
                                  if flags & sum(UserLang.REQ_DIRECTION.values()) == bit), None)
                flags &= ~UserLang.REQ_DIRECTION.get(direction, 0)
            if flags & ~UserLang.FLAG_OVERRIDE or tag is None:
                return answer(6)
            override = bool(p[4] & UserLang.FLAG_OVERRIDE)
            builtin = builtin_with_tag(record)
            if override != (builtin is not None):  # the tag rules, before anything is erased
                return answer(7 if override else 8)
            if any(s and s["tag"] == tag for i, s in enumerate(self.user_slots) if i != slot):
                return answer(8)
            self.user_slots[slot] = None
            relist()
            code = self.builtin_languages[builtin] if override else UserLang.slot_code(slot)
            self.user_upload = {"slot": slot, "override": override, "tag": tag, "code": code,
                                "base": builtin if override else UserLang.NO_BASE, "flag": flag,
                                "direction": direction,
                                "room": UserLang.CELLS_BYTES + (
                                    UserLang.PIC_BYTES + 4 if flag == UserLang.PICTURE_FLAG else 0),
                                "data": bytearray()}
            return answer(UserLang.OK)
        up = self.user_upload
        if op == UserLang.OP_DATA:
            if not up or up["slot"] != slot:
                return answer(2)
            off, n = p[4] | (p[5] << 8), p[6]
            if n and off == up.get("last") and off + n == len(up["data"]):
                return answer(UserLang.OK)               # the same chunk again: already taken
            if off != len(up["data"]) or not (1 <= n <= 56) or off + n > up["room"]:
                return answer(3)
            up["data"] += bytes(p[7:7 + n])
            up["last"] = off
            return answer(UserLang.OK)
        if op == UserLang.OP_COMMIT:
            if (not up or up["slot"] != slot) and st and st["crc"] == int.from_bytes(bytes(p[4:8]), "little"):
                return answer(UserLang.OK)               # a repeated commit
            if not up or up["slot"] != slot:
                return answer(2)
            self.user_upload = None
            data = bytes(up["data"])
            if len(data) != up["room"]:
                return answer(3)
            data, picture = data[:UserLang.CELLS_BYTES], data[UserLang.CELLS_BYTES:]
            if picture and zlib.crc32(picture[:-4]) != int.from_bytes(picture[-4:], "little"):
                return answer(4)
            crc = int.from_bytes(bytes(p[4:8]), "little")
            if crc != (zlib.crc32(data) & 0xFFFFFFFF):
                return answer(4)
            words = struct.unpack(f"<{len(data) // 4}I", data)
            for c in range(0, len(words), UserLang.CELL_WORDS):
                cell = words[c:c + UserLang.CELL_WORDS]
                if cell[-1] or any(w and (w < 0x20 or w == 0x7F or 0xD800 <= w <= 0xDFFF or w > 0x10FFFF)
                                   for w in cell):
                    return answer(5)
                if any(cell[i] == 0 and cell[i + 1] for i in range(UserLang.CELL_WORDS - 1)):
                    return answer(5)
            self.user_slots[slot] = {"tag": up["tag"], "code": up["code"], "override": up["override"],
                                     "base": up["base"], "flag": up["flag"], "direction": up["direction"],
                                     "picture": picture[:-4], "cells": data, "crc": crc, "outputs": b""}
            relist()
            return answer(UserLang.OK)
        if op == UserLang.OP_CLEAR:
            self.user_slots[slot] = None
            relist()
            if self.user_upload and self.user_upload["slot"] == slot:
                self.user_upload = None
            return answer(UserLang.OK)
        if op == UserLang.OP_READ:
            off, n = p[4] | (p[5] << 8), p[6]
            if not st or not (1 <= n <= 56) or off + n > len(st["cells"] + st["picture"]):
                return answer(3)
            return answer(UserLang.OK, bytes([off & 0xFF, off >> 8, n])
                          + (st["cells"] + st["picture"])[off:off + n])
        if self.protocol >= 52 and UserLang.OP_OUT_BEGIN <= op <= UserLang.OP_TYPING:
            return self._user_lang_out(p, op, slot, st, answer)
        return _reply(p[1], False)

    def _default_layer(self, p):
        return _reply(p[1], body=b"\x00")

    def _bootloader(self, p):
        self.bootloader_requested = True
        return _reply(p[1])

    def _reboot(self, p):
        # The firmware ACKs first and then resets; the reply is built before the
        # reset here for the same reason.
        reply = _reply(p[1])
        self.reboot_count += 1
        self.reboot()
        # A deliberate reboot is never archived (shutdown_user() disarms the
        # watchdog), so a record from an earlier crash is no longer fresh...
        self.crash_fresh = False
        # ...unless THIS boot stalled and the late-boot guard reset it.
        if self.faults.boot_crash_on_reboot == self.reboot_count:
            self.crash_record = _watchdog_boot_record(self.version)
            self.crash_fresh = True
        if self.faults.boot_hang_on_reboot == self.reboot_count:
            self.faults.disconnected = True
        return reply

    def _crash_record(self, p):
        which = p[2]
        if which == 2:
            self.crash_record, self.crash_fresh = None, False
            return _reply(p[1], body=bytes(49))
        if which > 2:
            return _reply(p[1], False)
        present = which == 0 and self.crash_record is not None
        flags = (1 if present else 0) | (2 if present and self.crash_fresh else 0)
        return _reply(p[1], body=bytes([flags]) + (self.crash_record if present else bytes(48)))

    def _hw_id(self, p):
        own, other = self.hw_uid_own, self.hw_uid_other
        flags = (1 if own else 0) | (2 if other else 0)
        return _reply(p[1], body=bytes([flags]) + (own or bytes(8)) + (other or bytes(8)))

    def _glyph_script(self, p):
        """cmd 30: the script byte as _get_or_set, plus the v26 placement op in p[3]
        (0 keep, 1 centre, 2 top-left; script 0xFF with an op sets the placement
        only). v25 and older ignore the op and reply with the script alone."""
        cmd, op = p[1], p[3]
        if self.protocol < GLYPH_PLACEMENT_MIN:
            if op:
                self._refuse(cmd, f"placement op {op} needs protocol {GLYPH_PLACEMENT_MIN}")
            return self._get_or_set(p)
        if op > 2:
            return _reply(cmd, ok=False)
        if p[2] != 0xFF:
            self.settings_bytes[cmd] = p[2]
            self.state_generation += 1
        if op and op - 1 != self.glyph_placement:
            self.glyph_placement = op - 1
            self.state_generation += 1
        return _reply(cmd, body=bytes([self.settings_bytes.get(cmd, 0), self.glyph_placement]))

    def _handedness(self, p):
        if p[3] and self.protocol < SPLIT_VBUS_FLAG_MIN:
            self._refuse(p[1], f"board flag op {p[3]} needs protocol {SPLIT_VBUS_FLAG_MIN}")
        if p[3] > 2:
            return _reply(p[1], ok=False)
        self.handedness_left = bool(p[2])
        if p[3] and self.protocol >= SPLIT_VBUS_FLAG_MIN:   # older firmware ignores the byte
            self.split_vbus = p[3] == 2
        return _reply(p[1])

    def _layer_names(self, p):
        names = b"".join(n.encode()[:8] + b"\x00" for n in self.layer_names)
        payload = bytes([2 + len(names), len(self.layer_names)]) + names
        return self._multi_report(p[1], payload)

    # -- overlays: flags and mapping --------------------------------------

    def _flags_apply(self, flags: int) -> None:
        self.overlay_flags |= flags
        if flags & RESET_BUFFERS:
            self.sim._store.clear()
        if flags & USAGE_RESET:
            self.sim.reset_usage()
            self.dim_positions.clear()
        if flags & MAPPING_RESET:
            self.sim.reset_mapping()
            self.no_legend_positions.clear()
        if flags & MAPPING_ALLSET:
            self.sim.set_all_usage()
            self.dim_positions.clear()
        self.overlay_flags &= ~ACTION_FLAGS
        self.control_reports += 1

    def _flags_on(self, p):
        self._flags_apply(p[2])
        self._end_burst()
        return _reply(p[1])

    def _flags_off(self, p):
        self.overlay_flags &= ~p[2]
        self.control_reports += 1
        return _reply(p[1])

    @property
    def overlays_enabled(self) -> bool:
        return bool(self.overlay_flags & DISPLAY_OVERLAYS)

    @property
    def mirror(self) -> bool:
        return bool(self.overlay_flags & MIRROR_OVERLAYS)

    def _map_index_count(self) -> int:
        return NUM_OVERLAYS * (16 if self.protocol >= GUI_COMBO_MIN else 9)

    def _apply_pairs(self, data: bytes, width: int, dim: bool = False) -> None:
        """set_packed_overlay_mapping: values pair up in order; a pair with an
        out-of-range `from` is padding (silent), an out-of-pool `to` is refused."""
        values = _read_values(data, width)
        capacity = self.settings.OVERLAY_MAPPING_CAPACITY
        for i in range(0, len(values) - 1, 2):
            frm, to = values[i], values[i + 1]
            no_legend = (self.protocol >= MAPPING_NO_LEGEND_MIN
                         and capacity <= to < 2 * capacity)
            if no_legend:
                to -= capacity
            if KEY_OVERLAY_BASE <= frm < KEY_OVERLAY_BASE + KEY_OVERLAY_COUNT:
                if self.protocol < KEY_OVERLAY_MIN:
                    self._refuse(Cmd.SEND_OVERLAY_MAPPING_W.value,
                                 f"mapping {frm} -> {to}: a physical-key image needs v40")
                    continue
                if to >= capacity:
                    self._refuse(Cmd.SEND_OVERLAY_MAPPING_W.value,
                                 f"mapping {frm} -> {to}: to out of pool")
                    continue
                if no_legend:
                    self.no_legend_positions.add(frm)
                else:
                    self.no_legend_positions.discard(frm)
                self.sim.set_mapping(frm, to)
                if dim:
                    self.dim_positions.add(frm)
                else:
                    self.dim_positions.discard(frm)
                continue
            if frm < self._map_index_count() and to >= capacity:
                self._refuse(Cmd.SEND_OVERLAY_MAPPING_W.value,
                             f"mapping {frm} -> {to}: to out of pool")
            if frm < self._map_index_count() and to < capacity:
                if no_legend:
                    self.no_legend_positions.add(frm)
                else:
                    self.no_legend_positions.discard(frm)
                self.sim.set_mapping(frm, to)
                # Every pair sets the bit either way (set_display_dim).
                if dim:
                    self.dim_positions.add(frm)
                else:
                    self.dim_positions.discard(frm)

    def _mapping_fixed(self, p):
        self.mapping_reports += 1
        self._apply_pairs(p[2:REPORT_SIZE], 10)
        return None

    def _mapping_sized(self, p):
        self.mapping_reports += 1
        flags = p[2]
        if self.protocol >= MAPPING_FLAGS_MIN:
            width = flags & 0x1F
        else:
            width = flags      # the flag bits are not known: they read as width
        if width < MAP_WIDTH_MIN or width > MAP_WIDTH_MAX:
            self._refuse(p[1], f"mapping width byte 0x{flags:02x} rejected "
                               f"(flags need protocol {MAPPING_FLAGS_MIN})")
            return None
        if self.protocol >= MAPPING_FLAGS_MIN and flags & 0x40:
            self._flags_apply(MIRROR_OVERLAYS | USAGE_RESET | MAPPING_RESET)
            self.control_reports -= 1          # rode on the mapping report
        dim = self.protocol >= MAPPING_DIM_MIN and bool(flags & 0x80)
        self._apply_pairs(p[3:REPORT_SIZE], width, dim)
        if self.protocol >= MAPPING_FLAGS_MIN and flags & 0x20:
            self.overlay_flags |= DISPLAY_OVERLAYS
            self._end_burst()
        return None

    # -- overlays: images -----------------------------------------------

    def _upload_slot(self, keycode: int, modifier: int) -> int | None:
        """The pool slot an upload addressed to (keycode, modifier) lands in:
        upload_keycode (translate_a_to_z outside MRU mode), then the slot index,
        the variant, and the CURRENT mapping table (get_display_pool_slot) --
        all as fill_overlay.c does."""
        if keycode < KC_A or keycode > KC_RGUI:
            return None
        if KC_A <= keycode <= KC_Z and (not self.mirror or self.mru_letter_translate):
            keycode = self.letter_map.get(keycode, keycode)
        if keycode > KC_APP:
            idx = keycode - KC_LCTRL + 82
        elif keycode > KC_NUM_LOCK:
            idx = keycode - KC_NUBS + 80
        else:
            idx = keycode - KC_A
        if not 0 <= idx < NUM_OVERLAYS:
            return None
        variant = (modifier | (modifier >> 4)) & 0x0F
        return self.sim.get_pool_slot_for(idx + NUM_OVERLAYS * variant)

    def _put(self, slot: int, frame: bytearray, finished: bool) -> None:
        # The bytes land as they arrive; the usage bit only when the image is
        # complete, and never while MIRROR is on
        # (mark_display_has_overlay_post_upload).
        self.sim.store_image(slot, frame, mark_used=finished and not self.mirror)

    def _plain(self, p):
        if self.protocol >= 11:
            keycode, packed = p[2], p[3]
            segment, modifier = packed >> 4, packed & 0x0F
            data = p[4:4 + SEGMENT_BYTES]
        else:
            keycode, modifier, segment = p[2], p[3], p[4]
            data = p[5:5 + SEGMENT_BYTES] + b"\x00"   # the pre-v11 1-byte over-read
        slot = self._upload_slot(keycode, modifier)
        if slot is None or segment >= SEGMENTS:
            return None
        frame = self.sim.frame(slot)
        frame[segment * SEGMENT_BYTES:(segment + 1) * SEGMENT_BYTES] = data[:SEGMENT_BYTES]
        self._put(slot, frame, segment == SEGMENTS - 1)
        return None

    def _rle(self, p):
        first = p[1] == Cmd.START_COMPRESSED_OVERLAY.value
        if first:
            self._ctx = {"kind": "rle", "keycode": p[2], "modifier": p[3], "bit": 0}
            data = p[4:REPORT_SIZE]
        else:
            data = p[2:REPORT_SIZE]
        ctx = self._ctx
        if ctx.get("kind") != "rle":
            return None
        slot = self._upload_slot(ctx["keycode"], ctx["modifier"])
        if slot is None:
            return None
        frame = self.sim.frame(slot)
        bit = ctx["bit"]
        for on in _rle_bits(data):
            if bit >= FRAME_BITS:
                break
            _set_pixel(frame, bit, on)
            bit += 1
        ctx["bit"] = bit
        self._put(slot, frame, bit >= FRAME_BITS - 1)
        return None

    def _roi(self, p):
        first = p[1] == Cmd.START_ROI_OVERLAY.value
        if first:
            b = p[2:7]
            y = (b[2] & 0x03) | ((b[1] >> 2) & 0x3C)
            yy, x, xx = b[2] >> 2, b[3], b[4] & 0x7F
            xx, yy = min(xx, FRAME_W), min(yy, FRAME_H)
            x, y = min(x, FRAME_W - 1, xx), min(y, FRAME_H - 1, yy)
            self._ctx = {"kind": "roi", "keycode": b[0], "modifier": b[1] & 0x0F,
                         "x": x, "y": y, "xx": xx, "yy": yy, "rle": bool(b[4] & 0x80),
                         "n": 0}
            data = p[7:REPORT_SIZE]
        else:
            data = p[2:REPORT_SIZE]
        ctx = self._ctx
        if ctx.get("kind") != "roi":
            return None
        slot = self._upload_slot(ctx["keycode"], ctx["modifier"])
        if slot is None:
            return None
        w, h = ctx["xx"] - ctx["x"], ctx["yy"] - ctx["y"]
        total = w * h
        frame = self.sim.frame(slot)
        n = ctx["n"]
        bits = _rle_bits(data) if ctx["rle"] else _bytes_bits(data)
        for on in bits:
            if n >= total:
                break
            row, col = divmod(n, w)
            _set_pixel(frame, (ctx["y"] + row) * FRAME_W + ctx["x"] + col, on)
            n += 1
        ctx["n"] = n
        self._put(slot, frame, n >= total)
        return None

    def _prc(self, p):
        from polyhost.util import prc_codec
        import numpy as np
        records = bytes(p[2:REPORT_SIZE])
        self.prc_records.append(records)
        for kc, mod, top, left, h, w, payload in prc_codec.parse_records(records):
            slot = self._upload_slot(kc, mod)
            if slot is None:
                continue
            image = np.zeros((FRAME_H, FRAME_W), dtype=bool)     # prc_decode_roi memsets
            image[top:top + h, left:left + w] = prc_codec.decode(payload, h, w)
            self._put(slot, bytearray(np.packbits(image).tobytes()), True)
        return None

    def icon_frames(self) -> list[bytes]:
        """The icon library the keyboard holds in slot 8: what was flashed, or
        the shipped one while the slot reports the shipped version."""
        from polyhost.services import icon_library
        data = self.bundle_data.get(icon_library.BUNDLE_ID)
        if data is None and self.bundle_versions.get(icon_library.BUNDLE_ID):
            from polyhost.services.fontpack_bundle import res_dir
            try:
                data = (res_dir() / "icons.plyi").read_bytes()
            except OSError:
                return []
            try:
                version, _ = icon_library.parse(data)
            except ValueError:
                return []
            if version != self.bundle_versions[icon_library.BUNDLE_ID]:
                return []
        if data is None:
            return []
        try:
            return icon_library.parse(data)[1]
        except ValueError:
            return []

    def _fill(self, p):
        self.fill_reports += 1
        width = p[2]
        if width < MAP_WIDTH_MIN or width > MAP_WIDTH_MAX:
            return _reply(p[1], False, b"\x00")
        frames = self.icon_frames()
        values = _read_values(p[3:REPORT_SIZE], width)
        capacity = self.settings.OVERLAY_MAPPING_CAPACITY
        for i in range(0, len(values) - 1, 2):
            slot, icon = values[i], values[i + 1]
            if slot >= capacity or icon >= len(frames):
                return _reply(p[1], False, bytes([i // 2]))
            self._put(slot, bytearray(frames[icon]), True)
        return _reply(p[1])

    # -- bulk transports: font pack and firmware image --------------------

    def _begin(self, p, target: int, size: int, crc: int, slot_size: int | None):
        if slot_size is not None and size > slot_size:
            return _reply(p[1], False)
        st = self._staging if target >= 0 else self._fw_staging
        if st is None or st.size != size or st.crc != crc or st.target != target:
            st = _Staging(size, crc, target, bytearray(b"\xff" * size),
                          erase_polls=self.faults.erase_polls)
            self.faults.erase_polls = 0
            if target >= 0:
                self._staging = st
            else:
                self._fw_staging = st
                self._fw_signature = {}
                self.fw_staged_valid = False
        # The keyboard has one staging writer (fw_staging.c); BEGIN selects its
        # target, and every later chunk, HID or pipe, goes there.
        self._active = st
        if st.erase_polls > 0:
            st.erase_polls -= 1
            return _pad(bytes([ord("P"), p[1], ord("~")]))     # still erasing
        return _reply(p[1])

    def stage_block(self, offset: int, data: bytes) -> tuple[bool, int]:
        """Write one chunk into the transfer the last BEGIN selected, by the rules
        of ``fw_staging_write_chunk()``: at the cursor it is written; ending at or
        before it, a duplicate (ACKed, not rewritten); straddling it, the part
        past the cursor is written; ahead of the cursor or past the end, refused.
        Returns ``(ok, cursor)``. HID chunks (56 bytes) and pipe FW_CHUNK frames
        (up to 236) both come here."""
        st = self._active
        if st is None:
            return False, 0
        if offset in self.faults.chunk_resync:
            st.cursor = self.faults.chunk_resync.pop(offset)
            return False, st.cursor
        if offset < st.cursor:
            skip = st.cursor - offset
            if skip >= len(data):
                return True, st.cursor
            offset, data = st.cursor, data[skip:]
        if offset != st.cursor or offset >= st.size:
            return False, st.cursor
        end = min(offset + len(data), st.size)
        st.data[offset:end] = data[:end - offset]
        st.cursor = end
        return True, st.cursor

    def _chunk(self, p, chunk_size: int):
        offset = struct.unpack_from("<I", p, 2)[0]
        ok, cursor = self.stage_block(offset, bytes(p[6:6 + chunk_size]))
        return _reply(p[1]) if ok else _reply(p[1], False, struct.pack("<I", cursor))

    def _fontpack_begin(self, p):
        size, crc, bundle = struct.unpack_from("<IIB", p, 2)
        from polyhost.services.fontpack_bundle import load_bundle_manifest
        manifest = load_bundle_manifest() or {}
        slots = {b["index"]: b.get("slot_size") for b in manifest.get("bundles", [])}
        if bundle not in (fp.DOOMPACK_BUNDLE_ID, fp.DOOMWAD_BUNDLE_ID) and \
                bundle >= bundle_slot_count(self.protocol):
            return _reply(p[1], False)
        return self._begin(p, bundle, size, crc, slots.get(bundle))

    def _fontpack_chunk(self, p):
        return self._chunk(p, fp.FONTPACK_CHUNK_SIZE)

    def _fontpack_commit(self, p):
        # Re-running COMMIT is free on the firmware: finalize leaves the staged
        # CRC and the write cursor alone, which is why the host retries a lost or
        # 'L' ack instead of re-streaming. So the staging survives a COMMIT.
        st = self._staging
        scripted = self.faults.fontpack_commit.pop(0) if self.faults.fontpack_commit else "."
        if st is None:
            return _pad(bytes([ord("P"), p[1], ord("R")]))
        data = bytes(st.data[:st.size])
        good = binascii.crc32(data) & 0xFFFFFFFF == st.crc
        version = 0
        if good and st.target < bundle_slot_count(self.protocol):
            ok, info = fp.parse_fontpack_header(data)
            good = ok
            version = info.get("content_version", 0) if ok else 0
        if scripted == "R" or not good:
            return _pad(bytes([ord("P"), p[1], ord("R")]))
        # The master's copy is live for '.', 'L' and a lost reply alike.
        if st.target < bundle_slot_count(self.protocol):
            self.bundle_versions[st.target] = version
        self.bundle_data[st.target] = data
        self.state_generation += 1
        if scripted is None:
            return None
        status = {".": ".", "L": "L", "!": "!"}.get(scripted, ".")
        return _pad(bytes([ord("P"), p[1], ord(status)]) + struct.pack("<H", version))

    def _fontpack_status(self, p):
        version = self.bundle_versions.get(0, 0)
        data = self.bundle_data.get(0)
        count = 0
        if data:
            ok, info = fp.parse_fontpack_header(data)
            count = info.get("font_count", 0) if ok else 0
        abi = getattr(self, "fontpack_abi", fp.FONTPACK_ABI_VERSION)   # a test sets an older one
        return _reply(p[1], body=bytes([1 if version else 0, abi])
                      + struct.pack("<HH", version, count))

    def _fw_get_version(self, p):
        image = self.running_image
        ver = self.version.encode()[:fw.FW_UP_VERSION_LEN]
        return _reply(p[1], body=ver + bytes(fw.FW_UP_VERSION_LEN - len(ver))
                      + struct.pack("<II", len(image), binascii.crc32(image) & 0xFFFFFFFF))

    def _fw_begin(self, p):
        size, crc = struct.unpack_from("<II", p, 2)
        return self._begin(p, -1, size, crc, fw.fw_up_max_size(self.protocol))

    def _fw_chunk(self, p):
        return self._chunk(p, fw.FW_UP_CHUNK_SIZE)

    def _fw_signature_part(self, p):
        self._fw_signature[p[2]] = bytes(p[3:3 + fw.FW_SIG_LEN // 2])
        return _reply(p[1])

    def _fw_commit(self, p):
        st = self._fw_staging
        if p[2] == ord("x"):                    # cancel a pending prompt
            self._fw_prompt_polls = 0
            return _reply(p[1], False)
        if st is None or binascii.crc32(bytes(st.data[:st.size])) & 0xFFFFFFFF != st.crc:
            return _reply(p[1], False)
        signed = len(self._fw_signature) == 2
        if signed:
            if not self.faults.fw_signature_valid:
                return _pad(bytes([ord("P"), p[1], fw.COMMIT_REFUSED_UNSIGNED]))
        else:
            # FW-2: an unsigned image puts the ACCEPT/REJECT prompt on the keycaps
            # and answers '?' until a key decides it.
            if self._fw_prompt_polls < self.faults.fw_confirm_polls:
                self._fw_prompt_polls += 1
                return _pad(bytes([ord("P"), p[1], fw.COMMIT_AWAITING_CONFIRM]))
            self._fw_prompt_polls = 0
            if self.faults.fw_confirm != "accept":
                return _pad(bytes([ord("P"), p[1], fw.COMMIT_REFUSED_UNSIGNED]))
        self.fw_staged_valid = True
        return _reply(p[1])

    def _fw_apply(self, p):
        if not self.fw_staged_valid:
            return _reply(p[1], False)
        self._apply_pending = True
        return _reply(p[1])

    _HANDLERS = {
        Cmd.GET_ID.value: _get_id,
        Cmd.GET_LANG.value: _get_lang,
        Cmd.CHANGE_LANG.value: _change_lang,
        Cmd.GET_LANG_LIST_PACKED.value: _lang_list_packed,
        Cmd.LANG_SET.value: _lang_set,
        Cmd.REGIONAL_FLAGS.value: _regional_flags,
        Cmd.TEXT_CONVERSION.value: _text_conversion,
        Cmd.SET_BRIGHTNESS.value: _brightness,
        Cmd.SET_UNICODE_MODE.value: _unicode_mode,
        Cmd.IDLE_STYLE.value: _get_or_set,
        Cmd.SET_OS.value: _get_or_set,
        Cmd.GLYPH_SCRIPT.value: _glyph_script,
        Cmd.GLYPH_SIZE.value: _get_or_set,
        Cmd.IDLE_TIMEOUT.value: _idle_timeout,
        Cmd.IDLE_STATE.value: _idle_state,
        Cmd.TAP_TERMS.value: _tap_terms,
        Cmd.AI.value: _ai,
        Cmd.AI_CARD.value: _ai_card,
        Cmd.KEY_ATTENTION.value: _key_attention,
        Cmd.COMBOS.value: _combos,
        Cmd.USER_LANG.value: _user_lang,
        Cmd.SCREEN_FX.value: _screen_fx,
        Cmd.HOST_TUTORIAL.value: _host_tutorial,
        Cmd.GET_DEFAULT_LAYER.value: _default_layer,
        Cmd.ENTER_BOOTLOADER.value: _bootloader,
        Cmd.REBOOT.value: _reboot,
        Cmd.CRASH_RECORD.value: _crash_record,
        Cmd.HW_ID.value: _hw_id,
        Cmd.SET_HANDEDNESS.value: _handedness,
        Cmd.GET_LAYER_NAMES.value: _layer_names,
        Cmd.OVERLAY_FLAGS_ON.value: _flags_on,
        Cmd.OVERLAY_FLAGS_OFF.value: _flags_off,
        Cmd.SEND_OVERLAY_MAPPING.value: _mapping_fixed,
        Cmd.SEND_OVERLAY_MAPPING_W.value: _mapping_sized,
        Cmd.SEND_OVERLAY.value: _plain,
        Cmd.START_COMPRESSED_OVERLAY.value: _rle,
        Cmd.SEND_COMPRESSED_OVERLAY.value: _rle,
        Cmd.START_ROI_OVERLAY.value: _roi,
        Cmd.SEND_ROI_OVERLAY.value: _roi,
        Cmd.SEND_PRC_OVERLAY.value: _prc,
        Cmd.FILL_POOL_FROM_ICON.value: _fill,
        fp.CMD_FONTPACK_BEGIN: _fontpack_begin,
        fp.CMD_FONTPACK_CHUNK: _fontpack_chunk,
        fp.CMD_FONTPACK_COMMIT: _fontpack_commit,
        fp.CMD_FONTPACK_STATUS: _fontpack_status,
        fw.CMD_FW_UP_GET_VERSION: _fw_get_version,
        fw.CMD_FW_UP_BEGIN: _fw_begin,
        fw.CMD_FW_UP_CHUNK: _fw_chunk,
        fw.CMD_FW_UP_SIGNATURE: _fw_signature_part,
        fw.CMD_FW_UP_COMMIT: _fw_commit,
        fw.CMD_FW_UP_APPLY: _fw_apply,
    }


class MockHidHelper(HidHelper):
    """A real HidHelper over a MockFirmware, with USB enumeration taken out.

    Only the two enumeration methods are replaced: a reconnect re-attaches the
    same emulated keyboard (rebooting it when an APPLY is pending)."""

    def _enumerate(self, vid):
        # One raw-HID interface and no console.
        s = self.settings
        return [{"product_id": next(iter(s.KNOWN_PIDS)), "usage_page": s.HID_RAW_USAGE_PAGE,
                 "usage": s.HID_RAW_USAGE, "path": b"mock"}]

    def _open(self, info):
        return self.firmware

    def __init__(self, firmware: MockFirmware, settings: DeviceSettings | None = None):
        self.firmware = firmware
        super().__init__(settings or firmware.settings)

    def reattach(self) -> None:
        self.interface = self.firmware

    def wait_for_reconnect(self, timeout_s: int = 60) -> bool:
        if self.firmware.faults.disconnected:
            return False
        if self.firmware._apply_pending:
            self.firmware.reboot()
        self.interface = self.firmware
        return True

    def wait_for_reboot(self, timeout_s: int = 30, gone_timeout_s: int = 10, **_kw) -> str:
        """The two-phase wait of HidHelper: an APPLY that is pending reboots
        the emulated keyboard and counts as gone-and-back; nothing pending
        means the device never left the bus."""
        if self.firmware.faults.disconnected:
            return HidHelper.REBOOT_NO_RETURN
        if not self.firmware._apply_pending:
            return HidHelper.REBOOT_NEVER_LEFT
        self.firmware.reboot()
        self.interface = self.firmware
        return HidHelper.REBOOT_RECONNECTED

    def reopen_console(self) -> bool:
        return False

    def get_console_output(self):
        return bytearray()


__all__ = ["CMD_MIN_PROTOCOL", "RETIRED_CMDS", "FaultPlan", "MockFirmware",
           "MockHidHelper", "Refusal", "bundle_slot_count", "command_known",
           "OVERLAY_BYTES"]
