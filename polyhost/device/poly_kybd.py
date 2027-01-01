import array
import logging
import math
import re
import threading
import time
from typing import Any

from polyhost.device.device_settings import DeviceSettings
from polyhost.device import bulk_pipe, key_images
from polyhost.input.unicode_input import InputMethod
from polyhost.settings import PolySettings
from polyhost.device.bit_packing import (pack_report, pairs_per_report,
                                         plan_mapping_reports)
from polyhost.device.cmd_composer import compose_cmd, compose_request, expect, compose_cmd_str, compose_roi_header, expectReq
from polyhost.device.command_ids import (Cmd, Combos, LangSet, ScreenFx, TextConversion, UserLang, HidId, IdleStyle, IdleTimeout, TurnOffTime, OsType, GlyphPlacement, TapTerms,
                                         GlyphScript, GlyphSize, HostTutorial,
                                         IDLE_STATE_START, IDLE_STATE_STOP, IDLE_STATE_TURN_OFF_NOW,
                                         IDLE_TIMEOUT_WIRE_QUERY, TURN_OFF_WIRE_QUERY, TURN_OFF_WIRE_SET_BASE,
                                         CMD40_REPLY_ECHO_IDX)
from polyhost.device.hid_helper import DisconnectedHid, HidHelper, IoMeter
from polyhost.device.hid_fontpack import (parse_id_version_block, parse_id_state_generation,
                                          parse_id_anim_state)
from polyhost.device.im_converter import ImageConverter
from polyhost.device.keys import (KeyCode, Modifier, LEGACY_MAX_MODIFIER_VALUE,
                                  MODIFIER_ANY, describe_key)
from polyhost.device.synthetic_overlay import PROGRAM_PREFIX, SHORTCUT_PREFIX
from polyhost.device.overlay_cache import OverlayMRUCache
from polyhost.device.prc_packing import PrcReportPacker, prc_record
from polyhost.services import iso_lang_country, lang_sets

# Minimum firmware PROTOCOL_VERSION required for GET_LANG_LIST_PACKED (the compact
# 2-byte index encoding of the language list). The legacy ASCII GET_LANG_LIST (cmd 8)
# has been retired and the firmware NACKs it, so firmware reporting a lower version (or
# none) is unsupported. From protocol 46 the host reads the list with cmd 53.
PACKED_LANG_LIST_MIN_PROTOCOL = 2
# From this protocol the firmware NACKs cmd 27: its one-byte index has no room for another
# language code, so a list with newer languages is in cmd 53 only.
PACKED_LANG_LIST_RETIRED_PROTOCOL = 59

# Minimum firmware PROTOCOL_VERSION for the idle-style get/set command (cmd 28).
IDLE_STYLE_MIN_PROTOCOL = 4

# Minimum firmware PROTOCOL_VERSION for the SET_BRIGHTNESS flags byte (cmd 13:
# volatile / host-auto). Older firmware ignores the flags byte. Mirrors
# poly_core._BRIGHTNESS_FLAGS_PROTOCOL.
BRIGHTNESS_FLAGS_MIN_PROTOCOL = 5

# Minimum firmware PROTOCOL_VERSION for the per-bundle font-pack version block in
# the GET_ID reply (cmd 6) — the host reads it to auto-flash stale bundles.
FONTPACK_MIN_PROTOCOL = 6

# Minimum firmware PROTOCOL_VERSION for the active host-OS get/set command (cmd 29).
OS_MIN_PROTOCOL = 7

# Minimum firmware PROTOCOL_VERSION for the glyph-script get/set command (cmd 30).
GLYPH_SCRIPT_MIN_PROTOCOL = 9

# Minimum firmware PROTOCOL_VERSION for GET_LAYER_NAMES (cmd 35) — the keyboard
# reporting what each host-remappable layer is called. Below this the layout editor
# falls back to the shipped LAYER_TAGS map, which carries enum tags rather than names.
LAYER_NAMES_MIN_PROTOCOL = 14

# Minimum firmware PROTOCOL_VERSION for the packed plain-overlay header (cmd 0x0A:
# modifier and segment share one byte, (segment << 4) | modifier). Pre-v11 firmware
# expects them as two separate header bytes — see send_overlay_for_keycode.
OVERLAY_PACKED_HEADER_MIN_PROTOCOL = 11
# GUI (Cmd) combines with the other modifiers for overlays, so the modifier
# variant is the full 4-bit modifier bitmask (0..15) instead of 0..8. Below this
# the firmware folds every GUI+x chord onto the bare-GUI variant and its flat
# index space stops at 90*9, so the host must not emit a higher variant — and
# SEND_OVERLAY_MAPPING_W (the width-carrying mapping command) does not exist.
GUI_COMBO_MODIFIERS_MIN_PROTOCOL = 12

# Minimum firmware PROTOCOL_VERSION for the startup-animation replay (cmd 31). It
# shipped without a protocol bump while the firmware was at 11, so a v2..v10
# keyboard answers it with the unknown-command NACK -- found by the protocol
# sweep (tests/device/protocol_gate_sweep_test.py), years after it was added.
REPLAY_ANIM_MIN_PROTOCOL = 11

# Minimum firmware PROTOCOL_VERSION for the keycap legend-size command (cmd 34).
GLYPH_SIZE_MIN_PROTOCOL = 13
MACRO_MIN_PROTOCOL = 15
# Minimum firmware PROTOCOL_VERSION for the crash-record command (cmd 39): read the
# archived crash of either half, or clear the archive. The crash *alert* does not
# depend on this — it reads the console line, which any firmware that records
# crashes prints — only the fetch/clear path is gated.
CRASH_RECORD_MIN_PROTOCOL = 16
# Minimum firmware PROTOCOL_VERSION for the VOLATILE flag on the unicode-mode
# command (cmd 20, data[3]): apply the mode in RAM without writing it to EEPROM.
# Used at Windows logon, where an absent wincompose.exe cannot yet be told apart
# from one that has not started — see PolyCore._unicode_mode_is_ambiguous.
UNICODE_MODE_VOLATILE_MIN_PROTOCOL = 17
# Minimum firmware PROTOCOL_VERSION for the idle-TIMEOUT command (cmd 40): how long
# the keyboard waits without a key event before fading into the idle style. Below
# this the delay is the firmware's old compile-time constant (2 minutes) and there
# is nothing to read or set, so the menu greys out rather than NACKing at runtime.
IDLE_TIMEOUT_MIN_PROTOCOL = 18
# Minimum firmware PROTOCOL_VERSION for PRC overlay images (cmd 41).
# Below it the four older encodings are all the firmware understands; the send
# path simply never offers the fifth, so nothing greys out.
PRC_OVERLAY_MIN_PROTOCOL = 19
# Minimum firmware PROTOCOL_VERSION for icon library fills (cmd 42): a pool slot is
# filled from the keyboard's own flash (bundle id 8, icons.plyi) instead of an
# upload. Below it, and whenever the keyboard's icon bundle is not the shipped
# one, every image is uploaded as before, so nothing greys out.
OVERLAY_ICONS_MIN_PROTOCOL = 20
# Minimum firmware PROTOCOL_VERSION for the cmd 33 flag bits: the width byte's
# 0x40 runs the prepare step before the pairs and 0x20 the enable step after, so
# a warm app switch is its mapping reports alone. Older firmware reads a flagged
# byte as a width above 16 and drops the report, so below it the host sends the
# separate cmd 11 reports as before.
MAPPING_FLAGS_MIN_PROTOCOL = 21
MAPPING_FLAG_SHOW = 0x20
MAPPING_FLAG_RESET = 0x40

# Minimum firmware PROTOCOL_VERSION for cmd 43, a plain reboot of both halves that
# persists nothing. The boot-loop diagnostic issues it up to 50 times; cmd 25
# (set handedness) also reboots but rewrites EEPROM and the handedness flash stamp.
REBOOT_MIN_PROTOCOL = 22

# Minimum firmware PROTOCOL_VERSION for cmd 33's DIM flag: the width byte's 0x80
# draws every pair in that report dimmed (the icon through a 25% pattern, the
# legend untouched). The host sets it for a browser's icons under a website's
# overlay (handler/common.Underlay). v21/v22 firmware masks the width with 0x1F, so
# it would ignore the bit and draw those icons at full strength; below the gate the
# host sends every pair plain instead.
MAPPING_DIM_MIN_PROTOCOL = 23
MAPPING_FLAG_DIM = 0x80

# Minimum firmware PROTOCOL_VERSION for no-legend mapping pairs: a pair's `to`
# offset by the pool capacity (600..1199) is drawn WITHOUT the key legend, so the
# keyboard clears the whole cell before it draws the icon. The host sets it for
# keys an overlay file lists in its "polykybd-no-legend" PNG text chunk (a game's
# ESC mark). v24 and older reject such a pair as out of pool and leave the key
# blank, so below the gate the host sends the plain slot and the legend stays.
MAPPING_NO_LEGEND_MIN_PROTOCOL = 25

# Minimum firmware PROTOCOL_VERSION for cmd 25's board-flag byte (data[3]). It sets
# or clears the SPLIT_VBUS flag in the connected half's handedness stamp, which marks
# a Rev.2 board (2023): those pass VBUS over the split cable, so the firmware picks
# the master by USB enumeration instead of GP24. v23 and older ignore the byte and
# set only the side, so below the gate the host refuses to send the flag.
SPLIT_VBUS_FLAG_MIN_PROTOCOL = 24

# Minimum firmware PROTOCOL_VERSION for cmd 30's placement byte (data[3]): centre or
# top-left glyph-script letters and digits. 0 keeps the stored placement, so the
# plain script set below stays unchanged and ungated by this. v25 and older ignore
# the byte and always centre, so below the gate the host refuses to send it.
GLYPH_PLACEMENT_MIN_PROTOCOL = 26
# v27: font-pack layout v3 gives the icon library (slot 8) 512 KB instead of 256 KB.
# No command changes; older firmware refuses a library over 256 KB at BEGIN, so the
# host flashes such a library only at v27 (PolyCore._bundle_fits_device).
ICON_SLOT_512K_MIN_PROTOCOL = 27
# v60: font-pack layout v8 sorts the scripts by region. These bundles have a new start
# or exchanged a script with another bundle, so older firmware must keep the ones it has
# (PolyCore._bundle_fits_device).
REGION_BUNDLES_MIN_PROTOCOL = 60
REGION_BUNDLES = frozenset({"symbol", "mideast", "syllabic", "asia", "flags", "latinbig",
                            "ancient"})
# Minimum firmware PROTOCOL_VERSION for the tap-hold terms (cmd 44): the tapping
# term and the Flow Tap term become settings. Below this they are the firmware's
# compile-time 200 / 150 ms and there is nothing to read or set, so the tray entry
# greys out rather than NACKing at runtime.
TAP_TERMS_MIN_PROTOCOL = 29
# Minimum firmware PROTOCOL_VERSION for Auto Shift (cmd 44 data[7..9]). A v29
# keyboard ignores those bytes and ACKs, so without this gate a set would report
# success and change nothing.
AUTO_SHIFT_MIN_PROTOCOL = 30
# Minimum firmware PROTOCOL_VERSION for the agent keys (cmd 45 AI, cmd 46
# AI_CARD): the number row shows AI agent states and, in AI mode, agent cards.
# docs/agent-registry-plan.md.
AGENT_KEYS_MIN_PROTOCOL = 31
# Minimum firmware PROTOCOL_VERSION for key attention (cmd 47): the focus ripple of
# the first-run tutorial on any key, for a program tutorial or the layout editor.
KEY_ATTENTION_MIN_PROTOCOL = 32
# Minimum firmware PROTOCOL_VERSION for runtime combos and tap dance (cmd 48). Older
# firmware NACKs the command; the DOOM monolith developer build answers INFO with
# "not available".
COMBOS_MIN_PROTOCOL = 33
# Minimum firmware PROTOCOL_VERSION for the user language slots (cmd 51): three keycap
# languages the host defines. v48 stores a 9-byte language tag and gives the slots the
# fixed language numbers 252..254; v41..v47 took a 4-character code, which this host
# does not send. Older firmware NACKs the command; the DOOM monolith answers INFO with
# "not available".
USER_LANG_MIN_PROTOCOL = 48
# Minimum firmware PROTOCOL_VERSION for 16-bit language numbers: cmd 27 starts with a
# 2-byte count (LE) instead of one byte, and cmd 51 info adds the overridden built-in
# and the slot's language number as 16-bit values at [26..27] and [28..29]. The user
# slots are 8189..8191 from v49.
LANG16_MIN_PROTOCOL = 49
# The most languages a cmd 27 list may hold: the firmware's language keycode range
# (KCL_ENUS + n, 0xA000..0xBFFF, LANG_KEYCODE_SPAN in base/lang_num.h). A larger count
# is a faulty reply, refused before any continuation report is read.
MAX_LANG_COUNT = 8192
# Minimum firmware PROTOCOL_VERSION for screen effects (cmd 52): an animation over every
# keycap for a limited time, such as snow. Older firmware NACKs the command.
SCREEN_FX_MIN_PROTOCOL = 42
# cmd 29 OS values 8..11 (Xfce, Cinnamon, COSMIC, MATE). Older firmware NACKs them, so
# set_os() sends plain Linux there.
LINUX_DESKTOPS_MIN_PROTOCOL = 45
LINUX_DESKTOPS_45 = (OsType.LINUX_XFCE, OsType.LINUX_CINNAMON, OsType.LINUX_COSMIC,
                     OsType.LINUX_MATE)
KEY_ATTENTION_PERIOD_MIN_MS = 2300    # one ripple runs 2.2 s
KEY_ATTENTION_PERIOD_MAX_MS = 10000
# Minimum firmware PROTOCOL_VERSION for the key guide (cmd 47 op 2): the ripple walks a
# path of layer keys to a target layer, e.g. Fn and then the MIDI key.
KEY_GUIDE_MIN_PROTOCOL = 34
KEY_GUIDE_MAX_STEPS = 4
# Minimum firmware PROTOCOL_VERSION for the host tutorial (cmd 49): status text, the
# spotlight, the reveal and key/layer conditions (services/tutorials).
HOST_TUTORIAL_MIN_PROTOCOL = 35
# Minimum firmware PROTOCOL_VERSION for the agent-key page bytes (cmd 45 op 1): the page
# shown, the page count and the finished-elsewhere counter. Esc shows "Next 1/2", the
# AI key ripples for agents on another page, and a page change rings nothing. A v35
# firmware ignores the bytes, so they are sent only from v36.
AGENT_PAGES_MIN_PROTOCOL = 36
# Minimum firmware PROTOCOL_VERSION for cmd 50, the flash unique IDs of both halves.
# The telemetry ping sends them hashed, to count keyboards rather than installs.
HW_ID_MIN_PROTOCOL = 37
# Minimum firmware PROTOCOL_VERSION for cmd 20 value 6, MacCompose: the macOS
# unicode mode with F20 held instead of Option, so the host's event tap types the
# character (polyhost/input/mac_compose.py). Older firmware NACKs value 6.
MAC_COMPOSE_MIN_PROTOCOL = 38
# Minimum firmware PROTOCOL_VERSION for the VIA values ported into the firmware's
# legacy raw HID handler: the RGB matrix channel on ids 0x07 / 0x08 (on/off, effect,
# brightness, speed, colour, RAM only without value id 5), uptime (0x02 value 0x01), device indication
# (0x03 value 0x05) and switch matrix state (0x02 value 0x03, only while the
# keyboard's debug mode is on). Older firmware sends no reply to these ids.
VIA_VALUES_MIN_PROTOCOL = 39
# Minimum firmware PROTOCOL_VERSION for an overlay image per PHYSICAL key: a cmd 33
# mapping `from` of KEY_OVERLAY_BASE + matrix index (device/key_images.py). The key
# draws it where its keycode has no image. Older firmware ignores such a `from` as
# padding, so the host leaves the `.keys.png` files out below v40.
KEY_OVERLAY_MIN_PROTOCOL = 40
# Minimum firmware PROTOCOL_VERSION for the display TURN-OFF time (cmd 40 with
# 0x80 + preset / 0xFE) and for "turn off now" (cmd 15 value 2). Below it the
# turn-off is the firmware's old 20 minutes; firmware v18..v43 NACKs both cmd 40
# values, and reads cmd 15 value 2 as "start idle".
TURN_OFF_MIN_PROTOCOL = 44

# Minimum firmware PROTOCOL_VERSION for the language set (cmd 53). The keyboard reports
# its set version and a CRC32 of its built-in codes; a host whose res/lang_sets.json has
# that set uses it and reads one report instead of the cmd 27 list. Firmware v2..v45
# NACKs cmd 53, so the host reads cmd 27 below it.
LANG_SET_MIN_PROTOCOL = 46

# Minimum firmware PROTOCOL_VERSION for language tags (cmd 53 ops 2 and 3): a 9-byte
# tag per language ("haw-US" for the code hwUS). It also moved the language keycodes
# to 0xA000 + language number. Firmware v46 NACKs ops 2 and 3.
LANG_TAGS_MIN_PROTOCOL = 47

# Minimum firmware PROTOCOL_VERSION for regional flags (cmd 54): a 64-bit mask that
# shows a language's regional flag instead of its national flag. Firmware v2..v49
# NACKs cmd 54 and shows national flags.
REGIONAL_FLAGS_MIN_PROTOCOL = 50

# Minimum firmware PROTOCOL_VERSION for 16 user languages (cmd 51 index 0..15, language
# numbers 8176 + index) and cmd 53 op 4, which lists every user language with its code
# and tag. Ops 0 and 3 and cmd 27 still list at most 3 of them. Firmware v48..v50 has
# 3 user languages (8189..8191) and NACKs op 4.
USER_LANG16_MIN_PROTOCOL = 51

# Minimum firmware PROTOCOL_VERSION for what the keys of a user language type (cmd 51
# ops 6..10). Older firmware stores the legends only and NACKs these ops.
USER_LANG_OUTPUTS_MIN_PROTOCOL = 52

# Minimum firmware PROTOCOL_VERSION for the chosen flag of a user language (a flag bit of
# cmd 51 op 1 and [37..38] of op 0). Older firmware refuses the bit and picks the flag of
# the tag's country.
USER_LANG_FLAG_MIN_PROTOCOL = 53
# ... and for a flag picture of its own (cmd 51 op 1 with the number 0xFFFE).
USER_LANG_PICTURE_MIN_PROTOCOL = 54
# The Shift+AltGr level of a user language: version 2 of the output bytes.
USER_LANG_SHIFT_ALTGR_MIN_PROTOCOL = 55
# The writing direction of a user language (two flag bits of cmd 51 op 1 and [43] of op 0).
# Older firmware refuses the bits; the letters decide there.
USER_LANG_DIRECTION_MIN_PROTOCOL = 56
# Storing the key lighting (value id 5 of VIA's RGB matrix channel). Older firmware
# refuses the id: there a change from the host lasts until the keyboard restarts.
RGB_SAVE_MIN_PROTOCOL = 57
# The keyboard makes Korean syllables itself in the typing modes 3 and 4 of cmd 51 op 10.
# Older firmware takes the modes and sends the physical keys of ko-KR.
HANGUL_TYPING_MIN_PROTOCOL = 58
# ... and Japanese kana from romaji. Older firmware sends the physical keys of ja-JP.
KANA_TYPING_MIN_PROTOCOL = 61
# The host converts the kana that wait on the keyboard into kanji (cmd 55). Firmware v61 NACKs
# it and types the kana.
TEXT_CONVERSION_MIN_PROTOCOL = 62
REGIONAL_OP_GET = 0
REGIONAL_OP_SET = 1
REGIONAL_MASK_BITS = 64
# turn_off_now()'s answer when the keyboard refused (a prompt or a game owns the
# displays). Not a failure to retry: the keyboard decided.
TURN_OFF_REFUSED = "The keyboard refused to turn its displays off (a prompt or a game is showing)"
# VIA value ids (qmk quantum/via.h).
VIA_ID_UNHANDLED = 0xFF
VIA_UPTIME = 0x01
VIA_SWITCH_MATRIX_STATE = 0x03
VIA_DEVICE_INDICATION = 0x05
VIA_RGB_MATRIX_CHANNEL = 3
VIA_RGB_MATRIX_BRIGHTNESS = 1
VIA_RGB_MATRIX_EFFECT = 2
VIA_RGB_MATRIX_SPEED = 3
VIA_RGB_MATRIX_COLOR = 4
VIA_RGB_MATRIX_SAVE = 5            # ours, not VIA's (firmware v57+): enum poly_rgb_save
RGB_SAVE_OFF, RGB_SAVE_ON, RGB_SAVE_KEEP = 0, 1, 2
HW_ID_LEN = 8
AGENT_KEY_COUNT = 10
# Card slots: the 10 number keys, then '-' (dictation) and '+' (next waiting agent).
AGENT_CARD_COUNT = 12
AGENT_CARD_SEGMENT = 60
# Cmd 45 op 1 flags byte (firmware base/ai_events.h AI_FLAG_*). A CLOSED set.
AGENT_FLAG_ESC_ATTENTION = 0x01
AGENT_FLAG_MORE_PAGES = 0x02
AGENT_FLAG_ANY_WAITING = 0x04
AGENT_FLAG_EXTRA_CARDS = 0x08
AGENT_FLAGS_VALID = 0x0F
LEGACY_ICON_SLOT_SIZE = 0x40000
# Fonts of all packs together that the firmware can hold (FONTPACK_MAX_FONTS). It refuses the
# bundle that passes the limit, after BEGIN has erased the slot. 384 since firmware 1.29.12.
# That version has the same protocol as 1.29.6, so the gate is the firmware version.
LEGACY_FONT_LIMIT = 255
FONT_LIMIT_384_MIN_FIRMWARE = (1, 29, 12)
# Widest cmd 42 pair the firmware decodes (config.h OVERLAY_MAP_WIDTH_MAX).
ICON_FILL_MAX_WIDTH = 16
BOARD_OP_KEEP = 0
BOARD_OP_CLEAR_SPLIT_VBUS = 1
BOARD_OP_SET_SPLIT_VBUS = 2

# Feature name -> minimum firmware PROTOCOL_VERSION that supports it. This is the
# single source of truth for per-feature gating: the host connects across a range
# of protocols (see polyhost/core/decisions.decide_reconnect_apply) and disables
# only the individual features the firmware is too old for, instead of blocking the
# whole connection on a protocol mismatch.
FEATURE_MIN_PROTOCOL = {
    "packed_lang_list": PACKED_LANG_LIST_MIN_PROTOCOL,
    "idle_style": IDLE_STYLE_MIN_PROTOCOL,
    "brightness_flags": BRIGHTNESS_FLAGS_MIN_PROTOCOL,
    "fontpack": FONTPACK_MIN_PROTOCOL,
    "os": OS_MIN_PROTOCOL,
    "glyph_script": GLYPH_SCRIPT_MIN_PROTOCOL,
    "overlay_packed_header": OVERLAY_PACKED_HEADER_MIN_PROTOCOL,
    "gui_combo_modifiers": GUI_COMBO_MODIFIERS_MIN_PROTOCOL,
    "replay_anim": REPLAY_ANIM_MIN_PROTOCOL,
    "glyph_size": GLYPH_SIZE_MIN_PROTOCOL,
    "layer_names": LAYER_NAMES_MIN_PROTOCOL,
    "macros": MACRO_MIN_PROTOCOL,
    "crash_record": CRASH_RECORD_MIN_PROTOCOL,
    "unicode_mode_volatile": UNICODE_MODE_VOLATILE_MIN_PROTOCOL,
    "idle_timeout": IDLE_TIMEOUT_MIN_PROTOCOL,
    "prc_overlay": PRC_OVERLAY_MIN_PROTOCOL,
    "overlay_icons": OVERLAY_ICONS_MIN_PROTOCOL,
    "mapping_flags": MAPPING_FLAGS_MIN_PROTOCOL,
    "reboot": REBOOT_MIN_PROTOCOL,
    "mapping_dim": MAPPING_DIM_MIN_PROTOCOL,
    "mapping_no_legend": MAPPING_NO_LEGEND_MIN_PROTOCOL,
    "split_vbus_flag": SPLIT_VBUS_FLAG_MIN_PROTOCOL,
    "glyph_placement": GLYPH_PLACEMENT_MIN_PROTOCOL,
    "icon_slot_512k": ICON_SLOT_512K_MIN_PROTOCOL,
    "region_bundles": REGION_BUNDLES_MIN_PROTOCOL,
    "tap_terms": TAP_TERMS_MIN_PROTOCOL,
    "auto_shift": AUTO_SHIFT_MIN_PROTOCOL,
    "agent_keys": AGENT_KEYS_MIN_PROTOCOL,
    "agent_pages": AGENT_PAGES_MIN_PROTOCOL,
    "key_attention": KEY_ATTENTION_MIN_PROTOCOL,
    "combos": COMBOS_MIN_PROTOCOL,
    "user_lang": USER_LANG_MIN_PROTOCOL,
    "lang16": LANG16_MIN_PROTOCOL,
    "screen_fx": SCREEN_FX_MIN_PROTOCOL,
    "linux_desktops_45": LINUX_DESKTOPS_MIN_PROTOCOL,
    "key_guide": KEY_GUIDE_MIN_PROTOCOL,
    "host_tutorial": HOST_TUTORIAL_MIN_PROTOCOL,
    "hw_id": HW_ID_MIN_PROTOCOL,
    "mac_compose": MAC_COMPOSE_MIN_PROTOCOL,
    "via_values": VIA_VALUES_MIN_PROTOCOL,
    "key_overlay": KEY_OVERLAY_MIN_PROTOCOL,
    "turn_off": TURN_OFF_MIN_PROTOCOL,
    "lang_set": LANG_SET_MIN_PROTOCOL,
    "lang_tags": LANG_TAGS_MIN_PROTOCOL,
    "regional_flags": REGIONAL_FLAGS_MIN_PROTOCOL,
    "user_lang16": USER_LANG16_MIN_PROTOCOL,
    "user_lang_outputs": USER_LANG_OUTPUTS_MIN_PROTOCOL,
    "user_lang_flag": USER_LANG_FLAG_MIN_PROTOCOL,
    "user_lang_picture": USER_LANG_PICTURE_MIN_PROTOCOL,
    "user_lang_shift_altgr": USER_LANG_SHIFT_ALTGR_MIN_PROTOCOL,
    "user_lang_direction": USER_LANG_DIRECTION_MIN_PROTOCOL,
    "rgb_save": RGB_SAVE_MIN_PROTOCOL,
    "hangul_typing": HANGUL_TYPING_MIN_PROTOCOL,
    "kana_typing": KANA_TYPING_MIN_PROTOCOL,
    "text_conversion": TEXT_CONVERSION_MIN_PROTOCOL,
}

def _cmd40_reply_echo(reply) -> int:
    """The request byte a cmd 40 reply echoes (firmware v44+), 0 when absent."""
    return reply[CMD40_REPLY_ECHO_IDX] if len(reply) > CMD40_REPLY_ECHO_IDX else 0


def _cmd40_reply_is_for(reply, arg: int) -> bool:
    """True when a cmd 40 reply answers the turn-off request ``arg``. Every v44
    keyboard echoes it; a reply without the echo is an idle-timeout reply that
    arrived late, which has the same prefix and the same shape."""
    return _cmd40_reply_echo(reply) == arg


# The lowest firmware protocol the host can talk to at all: below this it cannot
# even enumerate the language list (no ASCII fallback), so connecting is pointless.
# The connect gate refuses anything lower and tells the user to update the firmware.
MIN_SUPPORTED_PROTOCOL = PACKED_LANG_LIST_MIN_PROTOCOL


def _decode_lang_pairs(pairs, count: int, on_skip=None) -> list:
    """Decode ``count`` (ISO 639, ISO 3166) index pairs of cmd 27. The frozen
    iso_lang_country.decode_packed takes a 1-byte count, so the pairs go to it in
    groups of 255; on_skip gets the position in the whole list."""
    out = []
    for first in range(0, count, 255):
        n = min(255, count - first)
        group = bytes([n]) + bytes(pairs[2 * first:2 * (first + n)])
        skip = None if on_skip is None else \
            (lambda pos, li, ci, first=first: on_skip(first + pos, li, ci))
        out += iso_lang_country.decode_packed(group, on_skip=skip)
    return out


def protocol_supports(protocol: int | None, feature: str) -> bool:
    """Pure feature gate: does a device advertising ``protocol`` support ``feature``?

    ``protocol`` may be ``None`` (very old firmware without a P token) — treated as
    0, i.e. supports nothing gated here. Shared by :class:`PolyKybd` and the GUI
    client so the feature/min-protocol table lives in exactly one place.
    """
    return (protocol or 0) >= FEATURE_MIN_PROTOCOL[feature]


def decode_hw_ids(reply: bytes) -> dict:
    """Decode a cmd 50 reply into {"own": hex|None, "other": hex|None}."""
    flags = reply[3]
    own = reply[4:4 + HW_ID_LEN]
    other = reply[4 + HW_ID_LEN:4 + 2 * HW_ID_LEN]
    return {
        "own": own.hex() if flags & 0x01 else None,
        "other": other.hex() if flags & 0x02 else None,
    }


LAYER_NAME_MAX = 8   # firmware POLY_LAYER_NAME_MAX: longest name, excluding the NUL
LAYER_NAMES_HEADER = 2  # the total byte and the count byte


def decode_layer_names(payload: bytes) -> list[str] | None:
    """Decode a GET_LAYER_NAMES payload.

        [0]    total   whole payload length, this byte included
        [1]    count   number of layers named
        [2..]  count NUL-terminated ASCII names

    Returns None while the payload is still INCOMPLETE, so a multi-report read
    knows to keep going.

    ⚠️ The TOTAL (from the first report) ends the read by arithmetic, so the
    zero fill is never scanned. Without it an UNNAMED layer (a bare terminator)
    could not be told from the fill and would truncate the list.
    """
    if len(payload) < LAYER_NAMES_HEADER:
        return None
    total = payload[0]
    # A plausible total is the one thing the decoder has to trust, so bound it:
    # below the header it cannot describe a reply at all.
    if total < LAYER_NAMES_HEADER + 1:
        return None
    if len(payload) < total:
        return None
    count = payload[1]
    body = bytes(payload[LAYER_NAMES_HEADER:total])
    names = body.split(b"\x00")[:count]
    if len(names) < count:
        return None
    return [n.decode("ascii", "replace") for n in names]


# Console self-heal (see get_console_output): reopen the console interface after
# this many consecutive failed reads (~5 s at the 250 ms poll), throttled to at
# most one reopen attempt per interval.
CONSOLE_FAIL_REOPEN_THRESHOLD = 20
CONSOLE_REOPEN_MIN_INTERVAL_S = 5.0
# The firmware sends a console line in report-sized pieces, and the 250 ms poll
# can fall between two of them. get_console_output() keeps an unfinished line
# back until its newline arrives, so the log file shows one line with one
# timestamp. A piece with no newline is released after this many seconds, so a
# line the firmware never finishes still reaches the log. Every split seen in a
# field console log closed on the next poll, 250-260 ms later.
CONSOLE_PARTIAL_LINE_HOLD_S = 1.0



# commit_combos() failure texts. PolyCore compares them: after a refusal the flash
# holds the old records, after no answer the outcome is unknown.
COMBO_COMMIT_NO_ANSWER = "The keyboard did not answer the combo commit"
COMBO_COMMIT_REFUSED = ("The keyboard refused the commit: a firmware update is running, its "
                        "flash write failed, or this build has no combo support")


def _overlay_position(converter, modifier, keycode):
    """The send loop's key for one image: (modifier value, keycode), or for a
    physical-key image (device/key_images.py, v40) (KEY_POSITION, matrix index)."""
    if getattr(converter, "physical_keys", False) is True:
        return (key_images.KEY_POSITION, keycode)
    return (modifier.value, keycode)


def _display_position(cache, converter, modifier, keycode):
    """The cmd 33 `from` of one image: the flat keycode position, or for a
    physical-key image KEY_OVERLAY_BASE + matrix index."""
    if getattr(converter, "physical_keys", False) is True:
        return key_images.mapping_from(keycode)
    return cache.display_flat_idx(keycode, modifier)


class PolyKybd:
    """
    Communication to PolyKybd
    """

    def __init__(self, settings: DeviceSettings, poly_settings: PolySettings):
        self.log = logging.getLogger('PolyHost')
        self.console_buffer = ""
        self._console_fail_count = 0
        self._console_reopen_at = 0.0
        # When the unfinished line at the end of console_buffer started
        # waiting for its newline (time.monotonic()), or None.
        self._console_partial_since = None
        self.all_languages = list()
        self.lang_tags = {}   # code -> language tag (protocol 47, cmd 53 ops 2 and 3)
        self._override_tags = {}   # code -> tag of a built-in that a user language replaces
        self._paged_tags = None   # ((version, tag crc, count), tags) last paged with op 2
        # User slots (v48) answer with a fixed code ("qaZZ"); the list and current_lang
        # use an alias made from the slot's tag instead (_apply_slot_aliases).
        self._from_device = {}    # fixed slot code -> alias
        self._to_device = {}      # alias -> fixed slot code
        self._builtin_codes = []  # the built-in codes, in language-number order
        self._lang_skipped = []   # positions cmd 27 skipped (unknown to this host)
        self.current_lang = None
        self.hid = None
        self.serial = None
        # The bulk pipe (device/bulk_pipe.py): None until probed, then the
        # PING reply dict when the firmware offers the pipe and the host could
        # open it. `transport` is what the tray shows: "pipe", "hid", or None
        # while disconnected / not yet probed.
        self.pipe_info = None
        self.transport = None
        self.name = None
        self.sw_version = None
        self.sw_version_num = None
        self.hw_version = None
        self.protocol_version = None
        self.device_settings = settings
        self.poly_settings = poly_settings
        self.num_layers = None

        self._fresh_boot = False
        # {bundle_index: content_version} from the last GET_ID (protocol >= 6); empty
        # on older firmware. Drives auto-flashing of stale/missing font-pack bundles.
        self.fontpack_bundle_versions = {}
        # None until a GET_ID lands, and None forever on firmware with no 'G' block.
        self.state_generation = None
        # {"own": hex|None, "other": hex|None} from the last cmd 50 (get_hw_ids), or
        # None before one. Kept after a disconnect: the telemetry ping reports the
        # keyboard this install saw last.
        self.hw_ids = None
        # hid_fontpack.ANIM_* from the GET_ID 'A' block (v28); None on older firmware.
        self.anim_state = None

        # Statistics, cumulative since this object was created. The stat_*
        # counters sum what EACH encoding would have cost in reports for every
        # image uploaded; stat_best is what was actually sent. The per-switch
        # summary is logged by send_overlays_mru ("Overlay switch stats").
        self.stat_plain = 0
        self.stat_comp = 0
        self.stat_roi = 0  # region of interest
        self.stat_croi = 0  # compressed region of interest
        self.stat_best = 0
        # Images uploaded per chosen encoding (cumulative).
        self.stat_chosen = {"plain": 0, "rle": 0, "roi": 0, "rle-roi": 0, "prc": 0, "fill": 0}
        self.stat_switches = 0
        self.stat_reports_total = 0
        # Reports the last send_overlay_mapping call wrote (read by the summary).
        self._last_mapping_msgs = 0

    def _open_interfaces(self) -> bool:
        """(Re-)open the HID and serial interfaces.

        Returns True on success. On failure the HID handle becomes a
        DisconnectedHid (every call answers "No Interface") and serial None, so
        jobs get a failure instead of an AttributeError. ⚠️ HidHelper re-raises
        hid.HIDException when the device enumerates but cannot be opened yet
        (firmware coming back after a flash), so this must never propagate out
        of connect()."""
        self._end_console_partial_line()
        try:
            self.hid = HidHelper(self.device_settings)
            return True
        except Exception as e:
            self.log.warning("Failed to open HID device: %s", e)
            self.hid = DisconnectedHid(self.device_settings)
            self.forget_bulk_pipe()
            return False

    def connect(self):
        """Connect to PolyKybd"""
        if not self.hid or isinstance(self.hid, DisconnectedHid):
            self.log.debug("Connecting to PolyKybd for the first time...")
            return self._open_interfaces()
        else:
            # Always probe the live handle at least once before re-enumerating.
            # A misconfigured hid_reconnect_retries <= 0 would otherwise skip the
            # GET_ID loop entirely and blindly tear down/re-open the HID interface
            # on every reconnect probe (~1 Hz) — log spam plus disruptive handle
            # churn that can clip in-flight overlay transfers.
            retries = max(1, self.poly_settings.get("hid_reconnect_retries"))
            for attempt in range(retries):
                result, msg = self.query_id()
                if result:
                    return True
                # A single failed attempt is routine right after a large overlay
                # send (the keyboard is busy syncing the slave half) — keep it
                # out of the default log and only warn when the failure repeats.
                log = self.log.debug if attempt == 0 else self.log.warning
                log("ID query failed (attempt %d/%d): %s", attempt + 1, retries, ascii(msg) if msg else "EMPTY REPLY")
            # All retries exhausted — HID handle is stale after a reset/reflash;
            # re-enumerate so the new USB path is picked up.
            self.log.warning("Re-enumerating HID after %d failed attempts...", retries)
            if not self._open_interfaces():
                return False
            return self.hid.interface_acquired()

    def read_serial(self):
        # Kept for the console periodic's call shape; the serial side of the
        # keyboard is the bulk pipe now (probe_bulk_pipe), which carries framed
        # data and never free text.
        return None

    def probe_bulk_pipe(self) -> str:
        """Look for the firmware's bulk pipe and PING it (serial I/O, worker
        thread). Returns the transport in use, ``bulk_pipe.TRANSPORT_PIPE`` or
        ``bulk_pipe.TRANSPORT_HID``, and caches it with the PING reply. Absent,
        busy and mute ports all read as HID only; the pipe is optional."""
        info = bulk_pipe.detect(self.device_settings.VID, self.device_settings.KNOWN_PIDS)
        transport = bulk_pipe.TRANSPORT_PIPE if info else bulk_pipe.TRANSPORT_HID
        if transport != self.transport:
            if info:
                self.log.info("Bulk pipe on %s: %.2f MB/s measured, firmware %s, %d-byte packets, queue %d",
                              info.get("port"), info.get("rate_mbps", 0.0), info.get("fw"),
                              info.get("epsize", 0), info.get("out_capacity", 0))
            else:
                self.log.info("No bulk pipe: raw HID only")
        self.pipe_info = info
        self.transport = transport
        return transport

    def use_hid_only(self) -> str:
        """Record the transport as HID only without probing (the
        ``dev_force_hid_link`` setting): the pipe is left alone and the
        firmware update takes the HID path. Returns the transport."""
        if self.transport != bulk_pipe.TRANSPORT_HID or self.pipe_info is not None:
            self.log.info("Fast link disabled by the dev_force_hid_link setting: raw HID only")
        self.pipe_info = None
        self.transport = bulk_pipe.TRANSPORT_HID
        return self.transport

    def get_transport(self):
        """Cached transport from the last probe: "pipe", "hid", or None."""
        return self.transport

    def get_pipe_info(self):
        """Cached PING reply of the bulk pipe (with the measured rate), or None."""
        return self.pipe_info

    def get_link_rate_mbps(self):
        """Measured rate of the bulk pipe in MB/s, or None without one."""
        return (self.pipe_info or {}).get("rate_mbps")

    def forget_bulk_pipe(self):
        """Drop the cached transport (disconnect / re-enumeration)."""
        self.pipe_info = None
        self.transport = None

    def get_console_output(self, flush_and_return=True) -> str | None:
        try:
            if self.hid and not self.hid.console_acquired():
                # The reconnect rebuild can race the device's re-enumeration
                # (post firmware apply) and come up with raw HID working but
                # no console interface listed yet — self-heal instead of
                # staying silent until a replug.
                self._maybe_reopen_console()
            last_line = self.hid.get_console_output()
            while len(last_line) > 0:
                self._append_console_text(last_line.decode().strip('\x00'))
                last_line = self.hid.get_console_output()
            self._console_fail_count = 0
        except Exception as e:
            # Never RETURN the exception text — it would be published as if the
            # KEYBOARD had printed it. hidapi's hid_error() on Windows is
            # famously "Success" for a failed read, so a device that is busy /
            # rebooting (e.g. mid firmware flash) flooded the log with one bare
            # "Success" line per 250 ms console poll.
            self.log.debug("console read failed: %s", e)
            self._console_fail_count += 1
            if self._console_fail_count >= CONSOLE_FAIL_REOPEN_THRESHOLD:
                self._console_fail_count = 0
                self._maybe_reopen_console()

        if flush_and_return:
            return self._take_complete_console_lines()
        return None

    def _append_console_text(self, text):
        """Add console text to the buffer and note when the unfinished line at
        its end started: on the read that brought it, flushing or not."""
        if not text:
            return
        self.console_buffer += text
        if self.console_buffer.endswith("\n"):
            self._console_partial_since = None
        elif "\n" in text or self._console_partial_since is None:
            # What follows the last newline is a new unfinished line.
            self._console_partial_since = time.monotonic()

    def _end_console_partial_line(self):
        """End a held unfinished line with a newline, so it reaches the log on
        its own. Called when the console interface is replaced: the next
        session's text must not be joined to the last session's fragment."""
        if self.console_buffer and not self.console_buffer.endswith("\n"):
            self.console_buffer += "\n"
        self._console_partial_since = None

    def flush_console(self) -> str:
        """Return every buffered console character, an unfinished line too,
        ignoring the hold. For shutdown, when no later poll will send it."""
        rest = self.console_buffer
        self.console_buffer = ""
        self._console_partial_since = None
        return rest

    def _take_complete_console_lines(self) -> str:
        """Return the buffered console text up to and including the last newline.

        The rest, an unfinished line, stays in the buffer for the next poll.
        It is returned anyway once it has waited CONSOLE_PARTIAL_LINE_HOLD_S.
        """
        buf = self.console_buffer
        cut = buf.rfind("\n") + 1
        since = self._console_partial_since
        if cut == len(buf) or since is None \
                or time.monotonic() - since >= CONSOLE_PARTIAL_LINE_HOLD_S:
            self._console_partial_since = None
            self.console_buffer = ""
            return buf
        self.console_buffer = buf[cut:]
        return buf[:cut]

    def _maybe_reopen_console(self):
        """Throttled console-interface reopen (see get_console_output)."""
        now = time.monotonic()
        if now - self._console_reopen_at < CONSOLE_REOPEN_MIN_INTERVAL_S:
            return
        self._console_reopen_at = now
        if self.hid and self.hid.reopen_console():
            self._end_console_partial_line()
            self.log.info("HID console (re)attached")

    def query_id(self) -> tuple[bool, str]:
        try:
            # Generous timeout: the keyboard answers late while it syncs a large
            # overlay transfer to the slave half. This runs on the HID worker
            # thread, so waiting here no longer blocks the UI.
            result, msg = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GET_ID), 250, expect(Cmd.GET_ID))
            # Parse the per-bundle font-pack version block (protocol >= 6) from the
            # RAW reply before decoding — it lives in binary after the string's NUL.
            if result:
                self.fontpack_bundle_versions = parse_id_version_block(msg)
                # "Something changed on the board." The probe fetches GET_ID every
                # second, so watching this is how the host learns about a setting
                # changed with a keycode, a macro recorded, or a key reassigned --
                # with no extra command and nothing pushed from the firmware.
                # None = this firmware has no block; do NOT read that as "unchanged".
                self.state_generation = parse_id_state_generation(msg)
                self.anim_state = parse_id_anim_state(msg)
            msg = msg.decode().strip('\x00')
            if not result:
                return False, msg
            if len(msg) > 2 and msg[2] == '*':
                self._fresh_boot = True
            return True, msg[3:]
        except Exception as e:
            return False, f"Exception: {e}"

    def pop_fresh_boot(self) -> bool:
        """Returns True (and clears the flag) if firmware signalled a fresh boot via GET_ID."""
        result = self._fresh_boot
        self._fresh_boot = False
        return result

    def query_version_info(self) -> tuple[bool, str]:
        result, msg = self.query_id()
        if not result:
            return False, msg
        try:
            match = re.search(
                r"(?P<name>.+)\W(?P<sw>\d+\.\d+\.\d+)\W(P(?P<proto>\d+)\W)?HW(?P<hw>\w*)", msg)
            if match:
                self.name = match.group("name")
                self.sw_version = match.group("sw")
                self.sw_version_num = [int(x)
                                       for x in self.sw_version.split(".")]
                self.protocol_version = int(match.group("proto")) if match.group("proto") else None
                self.hw_version = match.group("hw")
                return True, msg
            else:
                self.log.warning("Could not match version string: %s", msg)
                return False, "Could not match version string. Please update firmware."
        except Exception as e:
            self.log.warning(
                "Exception matching version string '%s':\n%s", msg, e)
            return False, "Could not match version string. Please update firmware."

    def get_name(self) -> str:
        return self.name

    def get_sw_version(self) -> str:
        return self.sw_version

    def get_sw_version_number(self) -> str:
        """Get the software version number in as 3 ints: major, minor, patch"""
        return self.sw_version_num

    def get_hw_version(self) -> str:
        return self.hw_version

    def get_protocol_version(self) -> int | None:
        """Return the protocol version reported by the firmware, or None for old firmware."""
        return self.protocol_version

    def supports(self, feature: str) -> bool:
        """Does the connected firmware's protocol support ``feature``?

        Names come from FEATURE_MIN_PROTOCOL. Lazily populates protocol_version
        (via query_version_info) when it hasn't been read yet, mirroring the
        per-feature _X_supported helpers below.
        """
        if self.protocol_version is None:
            self.query_version_info()
        return protocol_supports(self.protocol_version, feature)

    def capabilities(self) -> dict:
        """Map every known feature -> whether the connected firmware supports it.

        Used to gate the GUI/CLI surfaces (and carried in the status payload so a
        --connect client renders the same gating as the in-process app). Reads the
        CACHED protocol only — no device I/O — so it is safe to call from the
        no-I/O status snapshot (get_status); the probe populates protocol_version
        before this is read on a fresh connect."""
        return {f: protocol_supports(self.protocol_version, f)
                for f in FEATURE_MIN_PROTOCOL}

    def reset_overlay_mapping(self) -> tuple[bool, Any]:
        self.log.info("Reset Overlay Mapping...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x80))

    def set_all_overlay_usage(self) -> tuple[bool, Any]:
        self.log.info("Set All Overlay Usage...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x02))

    def set_mirror_overlays(self, enable: bool) -> tuple[bool, Any]:
        """Toggle the firmware's MIRROR_OVERLAYS state flag (bit 2 = 0x04).

        On: every upload is stored on both halves, as MRU mappings require (a
        position on either half may point at any pool slot). Off: legacy
        storage on the half that owns the upload's keycode.
        """
        cmd = Cmd.OVERLAY_FLAGS_ON if enable else Cmd.OVERLAY_FLAGS_OFF
        self.log.info("Mirror Overlays: %s", enable)
        return self.hid.send_and_read_validate(compose_cmd(cmd, 0x04))

    def reset_overlays_and_usage(self) -> tuple[bool, Any]:
        self.log.info("Reset Overlays AND Usage...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x60))

    def reset_overlay_mapping_and_usage(self) -> tuple[bool, Any]:
        """Reset overlay_map[] to identity AND clear all use_overlay[] bits in
        one HID command (MAPPING_RESET | USAGE_RESET). Bitmaps in overlays[]
        are preserved — required when an MRU send needs to invalidate stale
        from→to redirects from a previous program without losing cached data."""
        self.log.info("Reset Overlay Mapping AND Usage...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x80 | 0x40))

    def prepare_for_mru_send(self) -> tuple[bool, Any]:
        """One HID command that sets MIRROR_OVERLAYS and resets the mapping
        table to identity AND clears all use_overlay[] bits — i.e. the union
        of set_mirror_overlays(True) + reset_overlay_mapping_and_usage().
        Combines two HID round-trips (and two slave force-syncs) into one,
        which is what every send_overlays_mru wants at its start."""
        self.log.info("Prepare for MRU send (mirror + reset mapping/usage)...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x04 | 0x80 | 0x40))

    def reset_overlay_usage(self) -> tuple[bool, Any]:
        self.log.info("Clear Overlay Usage...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x40))

    def reset_overlays(self) -> tuple[bool, Any]:
        self.log.info("Reset Overlays...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x20))

    def enable_overlays(self) -> tuple[bool, Any]:
        self.log.info("Enable Overlays...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_ON, 0x01))

    def disable_overlays(self) -> tuple[bool, Any]:
        self.log.info("Disable Overlays...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.OVERLAY_FLAGS_OFF, 0x01))

    def set_unicode_mode(self, mode: InputMethod,
                         persist: bool = True) -> tuple[bool, Any]:
        """Set the keyboard's unicode input method (cmd 20).

        ``persist=False`` sets it in RAM only (protocol 17+, VOLATILE flag in
        data[3]) for a reading the host is not yet sure of. Zero padding means
        persist, so the wire format is compatible, but it is still gated: older
        FIRMWARE would PERSIST a mode the caller asked not to store."""
        if not persist and not self.supports("unicode_mode_volatile"):
            return False, ("The keyboard firmware is too old for a volatile unicode "
                           "mode (needs protocol "
                           f"{UNICODE_MODE_VOLATILE_MIN_PROTOCOL}).")
        if mode is InputMethod.MacCompose and not self.supports("mac_compose"):
            return False, ("The keyboard firmware is too old for MacCompose "
                           f"(needs protocol {MAC_COMPOSE_MIN_PROTOCOL}).")
        self.log.info("Setting unicode mode to %d (%s)", mode.value,
                      "persist" if persist else "volatile")
        return self.hid.send_and_read_validate(
            compose_cmd(Cmd.SET_UNICODE_MODE, mode.value, 0 if persist else 1))

    def set_brightness(self, brightness: int, flags: int = 0) -> tuple[bool, Any]:
        # flags (protocol >= 5, firmware base/com.h): bit0 VOLATILE (daylight,
        # not persisted), bit1 AUTO_ON, bit2 AUTO_OFF. flags=0 is the legacy
        # persisted set; pre-v5 firmware ignores the extra byte.
        if self.hid is None or self.hid.interface is None:
            # No open device (e.g. the daylight periodic firing while
            # disconnected). Fail like the send path instead of AttributeError.
            # Covers both disconnected states with one consistent str result:
            # self.hid is None (no helper at all) and self.hid.interface is None
            # (helper present but no raw interface — send_and_read_validate would
            # otherwise return a bytearray "No Interface", inconsistent + not
            # JSON-serializable for the core event payload).
            return False, "No Interface"
        self.log.info("Setting Display Brightness to %d (flags 0x%x)...", brightness, flags)
        return self.hid.send_and_read_validate(
            compose_cmd(Cmd.SET_BRIGHTNESS, max(0, min(50, int(brightness))), flags & 0xFF))

    def press_and_release_key(self, keycode: int, duration: int,
                              cancel: threading.Event | None = None) -> tuple[bool, Any]:
        self.log.info("Pressing 0x%2x for %f sec...", keycode, duration)
        result, reply = self.hid.send(compose_cmd(
            Cmd.KEYPRESS, keycode >> 8, keycode & 255, 0))
        if result:
            # A cancel cuts the hold short, but the release MUST still go out —
            # bailing here would leave the key stuck down on the device.
            if cancel is not None:
                cancel.wait(duration)
            else:
                time.sleep(duration)
            return self.hid.send_and_read_validate(compose_cmd(Cmd.KEYPRESS, keycode >> 8, keycode & 255, 1))
        else:
            return result, reply

    def press_key(self, keycode: int) -> tuple[bool, Any]:
        self.log.info("Pressing 0x%2x...", keycode)
        return self.hid.send_and_read_validate(compose_cmd(Cmd.KEYPRESS, keycode >> 8, keycode & 255, 0))

    def release_key(self, keycode: int) -> tuple[bool, Any]:
        self.log.info("Releasing 0x%2x...", keycode)
        return self.hid.send_and_read_validate(compose_cmd(Cmd.KEYPRESS, keycode >> 8, keycode & 255, 1))

    def activate_bootloader(self) -> tuple[bool, Any]:
        self.log.info("Requesting bootloader mode...")
        # The keyboard jumps to its bootloader as soon as it receives this command
        # and resets without sending a reply, so we only send — there is no ACK to
        # wait for (doing so would just time out against the disconnected device).
        return self.hid.send(compose_cmd(Cmd.ENTER_BOOTLOADER))

    def reboot(self) -> tuple[bool, Any]:
        """Reboot both halves (cmd 43, protocol v22+). Nothing is persisted.

        The firmware ACKs before it resets, so a True here means the command was
        taken; the keyboard then drops off USB and comes back with the GET_ID
        fresh-boot marker set."""
        if not self.supports("reboot"):
            return False, (
                f"Firmware protocol too old to reboot on request "
                f"(need v{REBOOT_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Rebooting the keyboard...")
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.REBOOT), 100, expect(Cmd.REBOOT))
        except Exception as e:  # noqa: BLE001 — surfaced as a plain failure
            return False, f"Reboot request failed: {e}"
        if result and len(reply) >= 3 and reply[2:3] == b'.':
            return True, "rebooting"
        # The prefix check alone accepts a NACK (`P\x2b!`); that is a refusal.
        if result:
            return False, "The keyboard refused the reboot request."
        # No reply at all: the ACK is lost, or the reset beat it out. That is not a
        # failure by itself; the caller's wait for the fresh-boot marker decides.
        # Reporting it as one stopped the boot loop on a keyboard that WAS rebooting.
        return True, "sent; no ACK (the reset may have come first)"

    def set_idle(self, idle: bool) -> tuple[bool, Any]:
        self.log.debug("Setting idle state to %s...",
                       "True" if idle else "False")
        return self.hid.send_and_read_validate(
            compose_cmd(Cmd.IDLE_STATE, IDLE_STATE_START if idle else IDLE_STATE_STOP))

    def turn_off_now(self) -> tuple[bool, Any]:
        """Turn the keycap displays off now (cmd 15 value 2, v44+): the end state the
        firmware's turn-off deadline reaches. A key press or ``set_idle(False)``
        wakes the board. Older firmware reads the value as "start idle", so the gate
        refuses it there instead of sending it."""
        if not self.supports("turn_off"):
            return False, (
                f"Firmware protocol too old to turn the displays off "
                f"(need v{TURN_OFF_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Turning the keyboard displays off...")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.IDLE_STATE, IDLE_STATE_TURN_OFF_NOW), 100, expect(Cmd.IDLE_STATE))
        # The firmware NACKs it while an ACCEPT/REJECT prompt is up or a DOOM game
        # runs. `expect()` matches a NACK too, so the verdict byte decides.
        if result and not (len(reply) > 2 and reply[2:3] == b'.'):
            return False, TURN_OFF_REFUSED
        return result, reply

    def _idle_style_supported(self) -> bool:
        return self.supports("idle_style")

    def set_idle_style(self, style: IdleStyle | int) -> tuple[bool, Any]:
        """Select the idle (anti-burn-in) display style (cmd 28, protocol v4+).

        The firmware persists it to EEPROM (flushed at the next suspend/store), so
        it survives reboots without reflashing."""
        value = style.value if isinstance(style, IdleStyle) else int(style)
        if not self._idle_style_supported():
            return False, (
                f"Firmware protocol too old for idle-style control "
                f"(need v{IDLE_STYLE_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting idle style to %d...", value)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.IDLE_STYLE, value), 100, expect(Cmd.IDLE_STYLE))
        # expect() also matches a NACK, so read the verdict byte.
        if result and not (len(reply) > 2 and reply[2:3] == b'.'):
            return False, f"The keyboard refused idle style {value}"
        return result, reply

    def get_idle_style(self) -> tuple[bool, int]:
        """Read the current idle style (returns the raw enum value, 0=pulse, 1=jitter)."""
        if not self._idle_style_supported():
            return False, 0
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.IDLE_STYLE, 0xFF), 100, expect(Cmd.IDLE_STYLE))
            if result and len(reply) > 3 and reply[2:3] == b'.':
                return True, reply[3]
        except Exception:
            pass
        return False, 0

    def _idle_timeout_supported(self) -> bool:
        return self.supports("idle_timeout")

    def set_idle_timeout(self, value: IdleTimeout | int) -> tuple[bool, Any]:
        """Select how long the keyboard waits before going idle (cmd 40, v18+).

        Persisted to EEPROM by the firmware. The range is CLOSED (an unknown
        preset is NACKed), so an out-of-enum value is refused here; see the
        enum's docstring.

        ⚠️ The ACK marker is checked: `expect()` matches only the two `P<cmd>`
        bytes, which a NACK carries too."""
        try:
            v = IdleTimeout(value.value if isinstance(value, IdleTimeout)
                            else int(value)).value
        except (ValueError, TypeError):
            return False, (f"{value!r} is not an idle-timeout preset "
                           f"(0..{len(IdleTimeout) - 1})")
        if not self._idle_timeout_supported():
            return False, (
                f"Firmware protocol too old for the idle timeout "
                f"(need v{IDLE_TIMEOUT_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting idle timeout to preset %d...", v)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.IDLE_TIMEOUT, v), 100, expect(Cmd.IDLE_TIMEOUT))
        if result and not (len(reply) > 2 and reply[2:3] == b'.'):
            return False, "The keyboard refused that idle-timeout preset"
        return result, reply

    def set_turn_off(self, value: TurnOffTime | int) -> tuple[bool, Any]:
        """Select when the keyboard turns its displays off (cmd 40 with
        0x80 + preset, v44+). Persisted like the idle timeout. A CLOSED range: an
        out-of-enum value is refused here, and the ACK byte is checked because
        ``expect()`` also matches a NACK."""
        try:
            v = TurnOffTime(value.value if isinstance(value, TurnOffTime)
                            else int(value)).value
        except (ValueError, TypeError):
            return False, (f"{value!r} is not a turn-off preset "
                           f"(0..{len(TurnOffTime) - 1})")
        if not self.supports("turn_off"):
            return False, (
                f"Firmware protocol too old for the turn-off time "
                f"(need v{TURN_OFF_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting the display turn-off to preset %d...", v)
        arg = TURN_OFF_WIRE_SET_BASE + v
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.IDLE_TIMEOUT, arg), 100, expect(Cmd.IDLE_TIMEOUT))
        if result and not (len(reply) > 2 and reply[2:3] == b'.'):
            return False, "The keyboard refused that turn-off preset"
        if result and not _cmd40_reply_is_for(reply, arg):
            return False, "The keyboard's reply did not answer the turn-off request"
        return result, reply

    @staticmethod
    def _tap_terms_payload(op: int, tapping_ms: int, flow_tap_ms: int,
                           auto_shift_op: int | None = None,
                           auto_shift_ms: int = 0) -> tuple[int, ...]:
        """auto_shift_op None sends the v29 form (5 bytes), which a v30 keyboard
        reads as "keep Auto Shift" because the report is zero-padded."""
        body = (op, tapping_ms & 0xFF, tapping_ms >> 8, flow_tap_ms & 0xFF, flow_tap_ms >> 8)
        if auto_shift_op is None:
            return body
        return body + (auto_shift_op, auto_shift_ms & 0xFF, auto_shift_ms >> 8)

    @staticmethod
    def _parse_tap_terms(reply) -> dict:
        flags = reply[7]
        auto_shift_ms = (reply[8] | (reply[9] << 8)) if len(reply) > 9 else 0
        # A v29 reply has flag bit 1 clear, so Auto Shift reads as unavailable.
        available = bool(flags & TapTerms.FLAG_AUTO_SHIFT)
        return {
            "tapping_term": reply[3] | (reply[4] << 8),
            "flow_tap_term": reply[5] | (reply[6] << 8),
            "flow_tap_available": bool(flags & TapTerms.FLAG_FLOW_TAP),
            "auto_shift_available": available,
            "auto_shift": available and bool(flags & TapTerms.FLAG_AUTO_SHIFT_ON),
            "auto_shift_ms": auto_shift_ms if available else TapTerms.DEFAULT_AUTO_SHIFT_MS,
        }

    # ---- Runtime combos and tap dance (cmd 48, v33+) ------------------------------

    def _combos_too_old(self) -> str | None:
        if self.supports("combos"):
            return None
        return (f"Firmware protocol too old for combos and tap dance "
                f"(need v{COMBOS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")

    def get_combo_info(self) -> tuple[bool, dict | str]:
        """{"available", "combo_slots", "tap_dance_slots", "combo_term_ms"} (cmd 48 op 0).
        available is False on a build without the feature (the DOOM monolith)."""
        if (refusal := self._combos_too_old()):
            return False, refusal
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.COMBOS, Combos.OP_INFO), 100, expect(Cmd.COMBOS))
        if not result or len(reply) < 9:
            return False, "The keyboard did not answer the combo info request"
        available = reply[2:3] == b'.' and bool(reply[6] & Combos.FLAG_AVAILABLE)
        return True, {
            "available": available,
            "combo_slots": reply[3] if available else 0,
            "tap_dance_slots": reply[4] if available else 0,
            "combo_term_ms": reply[7] | (reply[8] << 8),
        }

    @staticmethod
    def _combo_words(reply) -> list[int]:
        return [reply[5 + 2 * i] | (reply[6 + 2 * i] << 8) for i in range(5)]

    def get_combo_record(self, kind: int, index: int) -> tuple[bool, list[int] | str]:
        """The five u16 of one record (cmd 48 op 1): a combo's four keys and result,
        or a tap dance's four actions and term."""
        if (refusal := self._combos_too_old()):
            return False, refusal
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.COMBOS, Combos.OP_GET, kind, index), 100, expect(Cmd.COMBOS))
        if not result or len(reply) < 15:
            return False, "The keyboard did not answer the combo read"
        if reply[2:3] != b'.':
            return False, f"The keyboard has no record {kind}/{index}"
        return True, self._combo_words(reply)

    def set_combo_record(self, kind: int, index: int, words) -> tuple[bool, list[int] | str]:
        """Write one record into the keyboard's RAM (cmd 48 op 2); commit_combos()
        stores it. Validated here first: both kinds are CLOSED ranges."""
        words = list(words)
        if len(words) != 5:
            return False, "A record is five values"
        if kind == Combos.KIND_COMBO:
            if not (0 <= index < Combos.COMBO_SLOTS) or not Combos.combo_valid(words[:4], words[4]):
                return False, f"Not a valid combo for slot {index}: {words}"
        elif kind == Combos.KIND_TAP_DANCE:
            if not (0 <= index < Combos.TAP_DANCE_SLOTS) or not Combos.tap_dance_valid(*words):
                return False, f"Not a valid tap dance for slot {index}: {words}"
        else:
            return False, f"Unknown record kind {kind!r}"
        if (refusal := self._combos_too_old()):
            return False, refusal
        payload = [Combos.OP_SET, kind, index]
        for w in words:
            payload += [w & 0xFF, w >> 8]
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.COMBOS, *payload), 100, expect(Cmd.COMBOS))
        if not result or len(reply) < 15:
            return False, "The keyboard did not answer the combo write"
        if reply[2:3] != b'.':
            return False, "The keyboard refused that record"
        return True, self._combo_words(reply)

    def commit_combos(self) -> tuple[bool, dict | str]:
        """Store the RAM records in the keyboard's flash and copy them to the other
        half (cmd 48 op 3). {"other_half": bool}: True once the other half's flash
        holds the same records (the firmware compares CRCs); False keeps its previous
        set until the keyboard's own periodic check sends them again."""
        if (refusal := self._combos_too_old()):
            return False, refusal
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.COMBOS, Combos.OP_COMMIT), 2000, expect(Cmd.COMBOS))
        if not result or len(reply) < 4:
            return False, COMBO_COMMIT_NO_ANSWER
        if reply[2:3] != b'.':
            return False, COMBO_COMMIT_REFUSED
        return True, {"other_half": bool(reply[3] & Combos.FLAG_COMMIT_OTHER_HALF)}

    # ---- User language slots (cmd 51, v41+) -------------------------------------------

    @property
    def user_lang_count(self) -> int:
        """How many user languages the keyboard has: 16 from protocol 51, 3 on v48..v50,
        0 below (or on the DOOM monolith, whose info says "not available")."""
        if self.supports("user_lang16"):
            return UserLang.COUNT_V51
        return UserLang.COUNT_V48 if self.supports("user_lang") else 0

    def _user_lang_index_error(self, slot) -> str | None:
        count = self.user_lang_count
        if isinstance(slot, int) and not isinstance(slot, bool) and 0 <= slot < count:
            return None
        return f"No user language {slot}; this keyboard has user languages 0 to {count - 1}"

    def _user_lang_too_old(self) -> str | None:
        if self.supports("user_lang"):
            return None
        return (f"Firmware protocol too old for user languages "
                f"(need v{USER_LANG_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")

    def _user_lang_cmd(self, op: int, slot: int, *payload, timeout_ms: int = 100):
        """(status, reply) of one cmd 51 report; status None when there was no answer.
        A NACK whose status byte reads OK (a padded or foreign NACK) is no answer, and
        so is a reply that does not have the shape of this op's reply (a late reply to
        an earlier cmd 51 request). After a missing or foreign reply, the next request
        first discards the replies still queued."""
        if getattr(self, "_user_lang_stale", False) and hasattr(self.hid, "drain_replies"):
            self.hid.drain_replies(timeout_ms=100)
        self._user_lang_stale = False
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.USER_LANG, op, slot, *payload), timeout_ms, expect(Cmd.USER_LANG))
        if not result or len(reply) < 5:
            self._user_lang_stale = True
            return None, reply
        if reply[2] != ord('.') and reply[3] == UserLang.OK:
            self._user_lang_stale = True
            return None, reply
        if reply[3] == UserLang.OK and not self._user_lang_reply_fits(op, slot, reply,
                                                                      self.user_lang_count):
            self._user_lang_stale = True
            return None, reply
        return reply[3], reply

    @staticmethod
    def _user_lang_reply_fits(op: int, slot: int, reply, count: int = UserLang.COUNT_V48) -> bool:
        """True when an OK reply has the shape of `op`'s reply. INFO starts its payload
        with the user language count (`count`) and the key count, which a READ offset (at most
        CELLS_BYTES) never spells; the ops without a payload reply with zeros there,
        where a READ reply has its length and an INFO reply its slot count."""
        if len(reply) < 9 or reply[4] != slot:
            return False
        if op == UserLang.OP_INFO:
            # v49 adds the 16-bit base and number at [26..29]; get_user_lang_info
            # checks that the reply holds them.
            return reply[5] == count and reply[6] == UserLang.KEYS
        if op in (UserLang.OP_READ, UserLang.OP_OUT_READ):
            return True                     # _user_lang_read_bytes checks offset and length
        if op == UserLang.OP_TYPING:
            return reply[5] <= UserLang.TYPE_LEGENDS and reply[6] == 0 and reply[7] == 0
        return reply[5] == 0 and reply[6] == 0 and reply[7] == 0

    def _relist_after(self, ok: bool, msg: str) -> tuple[bool, str]:
        """Read the language list again after a slot changed (or may have: BEGIN
        empties the slot). A failed read keeps the write's result and says so."""
        listed, err = self._enumerate_lang_list()
        if listed:
            return ok, msg
        return ok, f"{msg}. The language list was not read again ({err}); reconnect the keyboard to refresh it"

    @staticmethod
    def _user_lang_error(status, what: str) -> str:
        if status is None:
            return f"The keyboard did not answer the {what}"
        return f"The keyboard refused the {what}: {UserLang.ERRORS.get(status, f'error {status}')}"

    def get_user_lang_info(self, slot: int) -> tuple[bool, dict | str]:
        """One slot (cmd 51 op 0, v48 layout): {"slot", "available", "filled", "override",
        "other_half", "tag", "code", "base_lang", "lang_number", "crc"}. "tag" is the
        slot's language tag ("haw-US"); "code" the code it has in the language list
        (_slot_code()). "tag", "code" and "crc" are None when empty; "other_half" is True
        once the other half holds the same slot. "output_length" and "output_crc" are of
        what the keys type (0 without outputs, or on firmware before v52). "flag" is the
        code of the built-in language whose flag was chosen for the slot (v53), else None;
        "picture" for a picture of its own (v54, read_user_lang_picture()), with its CRC32 in
        "picture_crc", else 0. "direction" is the chosen writing direction, "ltr" or "rtl"
        (v56), None when the letters decide."""
        from polyhost.services import user_lang_picture
        if (refusal := self._user_lang_too_old()):
            return False, refusal
        if (bad := self._user_lang_index_error(slot)):
            return False, bad
        status, reply = self._user_lang_cmd(UserLang.OP_INFO, slot)
        if status is None or len(reply) < 26:
            return False, self._user_lang_error(None, "user language info request")
        if status != UserLang.OK:
            return False, self._user_lang_error(status, "user language info request")
        flags = reply[9]
        filled = bool(flags & UserLang.INFO_FILLED)
        tag = lang_sets.tag_from_record(reply[10:19]) if filled else None
        if filled and tag is None:
            return False, "The keyboard reported a user language slot without a valid language tag"
        if self.supports("lang16"):
            if len(reply) < 30:
                return False, "The keyboard's user language info reply is too short"
            base = int.from_bytes(bytes(reply[26:28]), "little")
            base = base if base != UserLang.NO_BASE16 else None
            lang_number = int.from_bytes(bytes(reply[28:30]), "little")
        else:
            base = reply[19] if reply[19] != UserLang.NO_BASE else None
            lang_number = reply[24]
        out_length = out_crc = 0
        if self.supports("user_lang_outputs"):
            if len(reply) < 37:
                return False, "The keyboard's user language info reply is too short"
            out_length = int.from_bytes(bytes(reply[30:32]), "little")
            out_crc = int.from_bytes(bytes(reply[32:36]), "little")
        flag, picture_crc = None, 0
        if self.supports("user_lang_flag"):
            if len(reply) < 39:
                return False, "The keyboard's user language info reply is too short"
            number = int.from_bytes(bytes(reply[37:39]), "little")
            if filled and number < len(self._builtin_codes):
                flag = self._builtin_codes[number] or None
            elif filled and number == UserLang.PICTURE_FLAG:
                if len(reply) < 43:
                    return False, "The keyboard's user language info reply is too short"
                flag = user_lang_picture.UNREAD
                picture_crc = int.from_bytes(bytes(reply[39:43]), "little")
        direction = None
        if self.supports("user_lang_direction"):
            if len(reply) < 44:
                return False, "The keyboard's user language info reply is too short"
            if filled and reply[43] < len(UserLang.DIRECTIONS):
                direction = UserLang.DIRECTIONS[reply[43]]
        return True, {
            "flag": flag,
            "direction": direction,
            "picture_crc": picture_crc,
            "output_length": out_length,
            "output_crc": out_crc,
            "slot": slot,
            "available": bool(flags & UserLang.INFO_AVAILABLE),
            "filled": filled,
            "override": bool(flags & UserLang.INFO_OVERRIDE),
            "other_half": bool(flags & UserLang.INFO_OTHER_HALF),
            "tag": tag,
            "code": self._slot_code(slot, base) if filled else None,
            "base_lang": base,
            "crc": int.from_bytes(bytes(reply[20:24]), "little") if filled else None,
            "lang_number": lang_number,
        }

    @property
    def builtin_codes(self) -> list:
        """The built-in language codes in language-number order; None where a code is not
        known. No device I/O."""
        return list(self._builtin_codes)

    def _slot_code(self, slot: int, base_lang: int | None) -> str:
        """The code a filled slot has in get_lang_list(): its built-in's for an override,
        else the alias of the slot's fixed code (UserLang.slot_code(), _slot_aliases)."""
        if base_lang is not None and 0 <= base_lang < len(self._builtin_codes) \
                and self._builtin_codes[base_lang]:
            return self._builtin_codes[base_lang]
        fixed = UserLang.slot_code(slot)
        return self._from_device.get(fixed, fixed)

    def write_user_lang(self, slot: int, tag: str, cells: bytes, override: bool = False,
                        outputs: bytes = b"", flag: str | None = None,
                        direction: str | None = None) -> tuple[bool, str]:
        """Store a language in a slot (cmd 51 ops 1, 2, 3): begin with the 9-byte tag,
        the legend bytes in 56-byte chunks, then commit with their CRC. `cells` is
        UserLang.CELLS_BYTES bytes (services/user_languages.encode()). `outputs` (v52,
        services/user_lang_outputs.encode()) are written after them. `flag` (v53) is the code
        of the built-in language ("deDE") whose flag the slot shows, or a picture (v54,
        services/user_lang_picture.py); without it the keyboard picks one. `direction` (v56):
        "ltr" or "rtl"; without it the letters decide. The language list is read again."""
        from polyhost.services import user_lang_picture, user_languages
        if (refusal := self._user_lang_too_old()):
            return False, refusal
        if (bad := self._user_lang_index_error(slot)):
            return False, bad
        if len(cells) != UserLang.CELLS_BYTES:
            return False, f"A slot holds {UserLang.CELLS_BYTES} legend bytes, not {len(cells)}"
        if outputs and (refusal := self._user_lang_outputs_refusal(slot, outputs)):
            return False, refusal           # before BEGIN empties the slot
        try:
            record = user_languages.check_tag(tag)
        except user_languages.UserLanguageError as e:
            return False, str(e)
        code = tag
        flags = UserLang.FLAG_OVERRIDE if override else 0
        chosen = picture = b""
        if user_lang_picture.is_picture(flag):
            if not self.supports("user_lang_picture"):
                return False, (f"Firmware protocol too old for a flag picture "
                               f"(need v{USER_LANG_PICTURE_MIN_PROTOCOL}+). Please update the "
                               f"PolyKybd firmware.")
            try:
                picture = user_lang_picture.from_flag(flag)
            except user_languages.UserLanguageError as e:
                return False, str(e)
            picture += user_languages.crc(picture).to_bytes(4, "little")
            flags |= UserLang.REQ_FLAG
            chosen = UserLang.PICTURE_FLAG.to_bytes(2, "little")
        elif flag is not None:
            if not self.supports("user_lang_flag"):
                return False, (f"Firmware protocol too old for choosing a flag "
                               f"(need v{USER_LANG_FLAG_MIN_PROTOCOL}+). Please update the "
                               f"PolyKybd firmware.")
            if not flag or flag not in self._builtin_codes:
                return False, f"The keyboard has no built-in language {flag!r} to take the flag of"
            flags |= UserLang.REQ_FLAG
            chosen = self._builtin_codes.index(flag).to_bytes(2, "little")
        if direction is not None:
            if direction not in UserLang.REQ_DIRECTION:
                return False, f"The writing direction is ltr or rtl, not {direction!r}"
            if not self.supports("user_lang_direction"):
                return False, (f"Firmware protocol too old for choosing the writing direction "
                               f"(need v{USER_LANG_DIRECTION_MIN_PROTOCOL}+). Please update the "
                               f"PolyKybd firmware.")
            flags |= UserLang.REQ_DIRECTION[direction]
        status, _ = self._user_lang_cmd(UserLang.OP_BEGIN, slot, flags, *record, *chosen,
                                        timeout_ms=1000)
        if status is None:
            # BEGIN may have run: the slot may be empty now.
            return self._relist_after(False, self._user_lang_error(status, "start of the upload"))
        if status != UserLang.OK:
            return False, self._user_lang_error(status, "start of the upload")
        if (bad := self._user_lang_send(UserLang.OP_DATA, slot, cells + picture,
                                       "legend bytes")):
            return self._relist_after(False, bad)
        crc = user_languages.crc(cells)
        status, _ = self._user_lang_cmd(UserLang.OP_COMMIT, slot, *crc.to_bytes(4, "little"),
                                        timeout_ms=1000)
        if status != UserLang.OK:
            return self._relist_after(False, self._user_lang_error(status, "commit"))
        if outputs:                           # BEGIN removed the old ones
            ok, msg = self.write_user_lang_outputs(slot, outputs)
            if not ok:
                return self._relist_after(False, f"What the keys type was not stored: {msg}")
        return self._relist_after(True, f"Stored {code} in user language slot {slot}")

    def _user_lang_send(self, op: int, slot: int, data: bytes, what: str) -> str | None:
        """Send `data` in chunks (op 2 or 7); why it failed, None when it did not."""
        for off in range(0, len(data), UserLang.MAX_CHUNK):
            chunk = data[off:off + UserLang.MAX_CHUNK]
            status, _ = self._user_lang_cmd(op, slot, off & 0xFF, off >> 8, len(chunk), *chunk,
                                            timeout_ms=500)
            if status != UserLang.OK:
                return self._user_lang_error(status, f"{what} at {off}")
        return None

    def _user_lang_outputs_refusal(self, slot, outputs: bytes = b"") -> str | None:
        from polyhost.services import user_lang_outputs
        if not self.supports("user_lang_outputs"):
            return (f"Firmware protocol too old for keys that type their legend "
                    f"(need v{USER_LANG_OUTPUTS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        if user_lang_outputs.has_shift_altgr(outputs) and not self.supports("user_lang_shift_altgr"):
            return (f"Firmware protocol too old for characters on Shift+AltGr "
                    f"(need v{USER_LANG_SHIFT_ALTGR_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        return self._user_lang_index_error(slot)

    def write_user_lang_outputs(self, slot: int, outputs: bytes) -> tuple[bool, str]:
        """Store what the keys of a filled slot type (cmd 51 ops 6, 7, 8, v52); b""
        removes it. `outputs`: services/user_lang_outputs.encode()."""
        if (refusal := self._user_lang_outputs_refusal(slot, outputs)):
            return False, refusal
        if len(outputs) > UserLang.OUT_MAX_BYTES:
            return False, f"A slot holds {UserLang.OUT_MAX_BYTES} output bytes, not {len(outputs)}"
        status, _ = self._user_lang_cmd(UserLang.OP_OUT_BEGIN, slot,
                                        *len(outputs).to_bytes(2, "little"), timeout_ms=1000)
        if status != UserLang.OK:
            return False, self._user_lang_error(status, "start of the output upload")
        if not outputs:
            return True, f"Removed the outputs of user language slot {slot}"
        if (bad := self._user_lang_send(UserLang.OP_OUT_DATA, slot, outputs, "output bytes")):
            return False, bad
        status, _ = self._user_lang_cmd(UserLang.OP_OUT_COMMIT, slot, *outputs[-4:], timeout_ms=1000)
        if status != UserLang.OK:
            return False, self._user_lang_error(status, "commit of the outputs")
        return True, f"Stored the outputs of user language slot {slot}"

    def read_user_lang_outputs(self, slot: int, length: int) -> tuple[bool, bytes | str]:
        """The `length` output bytes of a slot (cmd 51 op 9, v52); `length` is
        get_user_lang_info()'s "output_length"."""
        if (refusal := self._user_lang_outputs_refusal(slot)):
            return False, refusal
        return self._user_lang_read_bytes(UserLang.OP_OUT_READ, slot, length)

    def set_user_lang_typing(self, mode: int) -> tuple[bool, str]:
        """How the keyboard types a language (cmd 51 op 10, UserLang.TYPE_*, v52)."""
        if (refusal := self._user_lang_outputs_refusal(0)):
            return False, refusal
        status, reply = self._user_lang_cmd(UserLang.OP_TYPING, 0, mode)
        if status != UserLang.OK or reply[5] != mode:
            return False, self._user_lang_error(None if status == UserLang.OK else status,
                                                "typing mode")
        return True, ""

    def clear_user_lang(self, slot: int) -> tuple[bool, str]:
        """Empty a slot (cmd 51 op 4). The language list is read again."""
        if (refusal := self._user_lang_too_old()):
            return False, refusal
        if (bad := self._user_lang_index_error(slot)):
            return False, bad
        status, _ = self._user_lang_cmd(UserLang.OP_CLEAR, slot, timeout_ms=1000)
        if status is None:
            return self._relist_after(False, self._user_lang_error(status, "clear"))
        if status != UserLang.OK:
            return False, self._user_lang_error(status, "clear")
        return self._relist_after(True, f"Cleared user language slot {slot}")

    def read_user_lang(self, slot: int) -> tuple[bool, bytes | str]:
        """The legend bytes of a filled slot (cmd 51 op 5)."""
        if (refusal := self._user_lang_too_old()):
            return False, refusal
        if (bad := self._user_lang_index_error(slot)):
            return False, bad
        return self._user_lang_read_bytes(UserLang.OP_READ, slot, UserLang.CELLS_BYTES)

    def read_user_lang_picture(self, slot: int) -> tuple[bool, str]:
        """The own flag picture of a slot whose info has the flag "picture", as the "flag"
        value that write_user_lang() takes (v54)."""
        from polyhost.services import user_lang_picture
        if not self.supports("user_lang_picture"):
            return False, (f"Firmware protocol too old for a flag picture "
                           f"(need v{USER_LANG_PICTURE_MIN_PROTOCOL}+). Please update the "
                           f"PolyKybd firmware.")
        if (bad := self._user_lang_index_error(slot)):
            return False, bad
        ok, data = self._user_lang_read_bytes(UserLang.OP_READ, slot, UserLang.PIC_BYTES,
                                              UserLang.CELLS_BYTES)
        return ok, user_lang_picture.to_flag(data) if ok else data

    def _user_lang_read_bytes(self, op: int, slot: int, length: int,
                              start: int = 0) -> tuple[bool, bytes | str]:
        out = bytearray()
        for off in range(start, start + length, UserLang.MAX_CHUNK):
            n = min(UserLang.MAX_CHUNK, start + length - off)
            # The reply names its slot, offset and length: a late reply to an earlier
            # read is not taken for this one, and the read is asked again (after the
            # queued replies are discarded, see _user_lang_cmd).
            for _ in range(3):
                status, reply = self._user_lang_cmd(op, slot, off & 0xFF, off >> 8, n)
                if (status == UserLang.OK and len(reply) >= 8 + n and reply[4] == slot
                        and reply[5] | (reply[6] << 8) == off and reply[7] == n):
                    break
                if status == UserLang.OK:
                    self._user_lang_stale = True
            else:
                return False, self._user_lang_error(None if status == UserLang.OK else status,
                                                    "read of the slot")
            out += bytes(reply[8:8 + n])
        return True, bytes(out)

    def get_tap_terms(self) -> tuple[bool, dict | str]:
        """Read the tap-hold terms (cmd 44, v29+) as
        {"tapping_term": ms, "flow_tap_term": ms, "flow_tap_available": bool,
         "auto_shift_available": bool, "auto_shift": bool, "auto_shift_ms": ms}.
        flow_tap_available is False on a build without Flow Tap (split42);
        auto_shift_available is False below protocol v30."""
        if not self.supports("tap_terms"):
            return False, (
                f"Firmware protocol too old for tap-hold timing "
                f"(need v{TAP_TERMS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.TAP_TERMS, *self._tap_terms_payload(0, 0, 0)),
                100, expect(Cmd.TAP_TERMS))
            if result and len(reply) > 7 and reply[2:3] == b'.':
                return True, self._parse_tap_terms(reply)
        except Exception as e:
            # Every caller is a UI refresh or polyctl, which report (False, ...) as
            # "could not read"; the device can be mid-flash or unplugged here.
            self.log.debug("Could not read the tap terms (%s: %s)", type(e).__name__, e)
        return False, "Could not read the tap-hold timing from the keyboard"

    def set_tap_terms(self, tapping_term: int | None = None,
                      flow_tap_term: int | None = None,
                      auto_shift: bool | None = None,
                      auto_shift_ms: int | None = None) -> tuple[bool, dict | str]:
        """Set the tapping term and/or the Flow Tap term in ms (cmd 44, v29+), and
        Auto Shift on/off and its timeout in ms (v30+). None leaves a value
        unchanged. All ranges are CLOSED (TapTerms), so a value outside them is
        refused here rather than sent. On success the payload is the keyboard's
        settings after the change, as get_tap_terms() returns them.

        ⚠️ The ACK marker is checked: expect() also matches a NACK."""
        if tapping_term is None and flow_tap_term is None and auto_shift is None \
                and auto_shift_ms is None:
            return False, "Nothing to set"
        if tapping_term is not None and not TapTerms.tapping_valid(tapping_term):
            return False, (f"{tapping_term!r} ms is not a valid tapping term "
                           f"({TapTerms.TAPPING_MIN_MS}..{TapTerms.TAPPING_MAX_MS} ms "
                           f"in {TapTerms.STEP_MS} ms steps)")
        if flow_tap_term is not None and not TapTerms.flow_tap_valid(flow_tap_term):
            return False, (f"{flow_tap_term!r} ms is not a valid Flow Tap term "
                           f"({TapTerms.FLOW_TAP_MIN_MS}..{TapTerms.FLOW_TAP_MAX_MS} ms "
                           f"in {TapTerms.STEP_MS} ms steps)")
        if auto_shift_ms is not None and not TapTerms.auto_shift_valid(auto_shift_ms):
            return False, (f"{auto_shift_ms!r} ms is not a valid Auto Shift timeout "
                           f"({TapTerms.AUTO_SHIFT_MIN_MS}..{TapTerms.AUTO_SHIFT_MAX_MS} ms "
                           f"in {TapTerms.STEP_MS} ms steps)")
        if not self.supports("tap_terms"):
            return False, (
                f"Firmware protocol too old for tap-hold timing "
                f"(need v{TAP_TERMS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        wants_auto_shift = auto_shift is not None or auto_shift_ms is not None
        if wants_auto_shift and not self.supports("auto_shift"):
            return False, (
                f"Firmware protocol too old for Auto Shift "
                f"(need v{AUTO_SHIFT_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        tap = TapTerms.KEEP if tapping_term is None else tapping_term
        flow = TapTerms.KEEP if flow_tap_term is None else flow_tap_term
        as_op = None
        as_ms = TapTerms.AUTO_SHIFT_MS_KEEP if auto_shift_ms is None else auto_shift_ms
        if wants_auto_shift:
            as_op = (TapTerms.AUTO_SHIFT_OP_KEEP if auto_shift is None
                     else TapTerms.AUTO_SHIFT_OP_ON if auto_shift else TapTerms.AUTO_SHIFT_OP_OFF)
        self.log.info("Setting tap terms: tapping %s ms, flow tap %s ms, auto shift %s / %s ms...",
                      tapping_term, flow_tap_term, auto_shift, auto_shift_ms)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.TAP_TERMS, *self._tap_terms_payload(1, tap, flow, as_op, as_ms)),
            100, expect(Cmd.TAP_TERMS))
        if not result:
            return False, "The keyboard did not answer the tap-hold timing command"
        if not (len(reply) > 7 and reply[2:3] == b'.'):
            return False, "The keyboard refused that tap-hold timing"
        return True, self._parse_tap_terms(reply)

    # ---- key attention (cmd 47, v32+) ----------------------------------------

    def key_attention(self, row: int, col: int, count: int = 3,
                      period_ms: int = 4000) -> tuple[bool, str]:
        """Run the focus ripple on the key at matrix (row, col) `count` times (0 =
        until key_attention_cancel()), one every `period_ms` (2300..10000 ms, in
        100 ms steps). The keyboard NACKs a key without a display."""
        if not self.supports("key_attention"):
            return False, (f"Firmware protocol too old for key attention "
                           f"(need v{KEY_ATTENTION_MIN_PROTOCOL}+). Please update the "
                           f"PolyKybd firmware.")
        if not (0 <= row < 256 and 0 <= col < 256 and 0 <= count < 256):
            return False, f"Invalid key attention request: row {row}, col {col}, count {count}"
        if not KEY_ATTENTION_PERIOD_MIN_MS <= period_ms <= KEY_ATTENTION_PERIOD_MAX_MS:
            return False, (f"The period must be {KEY_ATTENTION_PERIOD_MIN_MS}.."
                           f"{KEY_ATTENTION_PERIOD_MAX_MS} ms, not {period_ms}")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.KEY_ATTENTION, 0, row, col, count, round(period_ms / 100)),
            100, expect(Cmd.KEY_ATTENTION))
        if not result:
            return False, "The keyboard did not answer the key attention request"
        if reply[2:3] != b'.':
            return False, f"The keyboard refused key attention on row {row}, col {col}"
        return True, "ok"

    def key_attention_cancel(self) -> tuple[bool, str]:
        """End a key attention request; a ripple already running finishes."""
        if not self.supports("key_attention"):
            return False, (f"Firmware protocol too old for key attention "
                           f"(need v{KEY_ATTENTION_MIN_PROTOCOL}+).")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.KEY_ATTENTION, 1), 100, expect(Cmd.KEY_ATTENTION))
        if not (result and reply[2:3] == b'.'):
            return False, "The keyboard did not cancel the key attention request"
        return True, "ok"

    def screen_effect(self, payload: bytes | None = None) -> tuple[bool, str]:
        """Start a screen effect with `payload` (services/screen_fx.encode(), the report
        from byte [2] on), or stop the running one when it is None. split72 only: split42
        NACKs a start."""
        if not self.supports("screen_fx"):
            return False, (f"Firmware protocol too old for screen effects "
                           f"(need v{SCREEN_FX_MIN_PROTOCOL}+). Please update the "
                           f"PolyKybd firmware.")
        if payload is None:
            msg = compose_cmd(Cmd.SCREEN_FX, ScreenFx.OP_STOP)
        elif (isinstance(payload, (bytes, bytearray)) and len(payload) == ScreenFx.PAYLOAD_LEN
              and payload[0] == ScreenFx.OP_START):
            msg = compose_cmd(Cmd.SCREEN_FX, *payload)
        else:
            return False, "A screen effect start is the encoded request (services/screen_fx)"
        result, reply = self.hid.send_and_read_validate(msg, 300, expect(Cmd.SCREEN_FX))
        if not result:
            return False, "The keyboard did not answer the screen effect request"
        if reply[2:3] != b'.':
            return False, ("The keyboard refused the screen effect (split42 has no "
                           "screen effects, or the other half did not take it)"
                           if payload is not None
                           else "The keyboard refused to stop the screen effect")
        return True, "ok"

    def key_guide(self, steps, target_layer: int, count: int = 12,
                  period_ms: int = 2500) -> tuple[bool, str]:
        """Ripple along a path of layer keys to `target_layer` (cmd 47 op 2, v34+).

        `steps` is a list of up to 4 ``(row, col, layer)``: the key and the layer it
        is on. The keyboard rings the step whose layer is active, so holding Fn moves
        the ring to the next key, and ends when `target_layer` is active, after
        `count` ripples in total (0 = until cancelled) or on key_attention_cancel()."""
        if not self.supports("key_guide"):
            return False, (f"Firmware protocol too old for the key guide "
                           f"(need v{KEY_GUIDE_MIN_PROTOCOL}+). Please update the "
                           f"PolyKybd firmware.")
        steps = [tuple(int(v) for v in s) for s in steps]
        if not 1 <= len(steps) <= KEY_GUIDE_MAX_STEPS or \
                any(len(s) != 3 or not all(0 <= v < 256 for v in s) for s in steps) or \
                not (0 <= target_layer < 256 and 0 <= count < 256):
            return False, f"Invalid key guide: steps {steps}, target {target_layer}"
        if not KEY_ATTENTION_PERIOD_MIN_MS <= period_ms <= KEY_ATTENTION_PERIOD_MAX_MS:
            return False, (f"The period must be {KEY_ATTENTION_PERIOD_MIN_MS}.."
                           f"{KEY_ATTENTION_PERIOD_MAX_MS} ms, not {period_ms}")
        flat = [v for s in steps for v in s]
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.KEY_ATTENTION, 2, count, round(period_ms / 100), target_layer,
                        len(steps), *flat),
            100, expect(Cmd.KEY_ATTENTION))
        if not result:
            return False, "The keyboard did not answer the key guide request"
        if reply[2:3] != b'.':
            return False, f"The keyboard refused the key guide {steps} to layer {target_layer}"
        return True, "ok"

    # ---- host tutorial (cmd 49, v35+) -----------------------------------------

    def _host_tutorial(self, what: str, *payload: int) -> tuple[bool, bytes | str]:
        """Send one cmd 49 report; (True, reply) on ACK, else (False, message)."""
        if not self.supports("host_tutorial"):
            return False, (f"Firmware protocol too old for the host tutorial "
                           f"(need v{HOST_TUTORIAL_MIN_PROTOCOL}+). Please update the "
                           f"PolyKybd firmware.")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.HOST_TUTORIAL, *payload), 100, expect(Cmd.HOST_TUTORIAL))
        if not result:
            return False, f"The keyboard did not answer the tutorial {what} request"
        if reply[2:3] != b'.':
            return False, f"The keyboard refused the tutorial {what} request"
        return True, bytes(reply)

    def tutorial_info(self) -> tuple[bool, dict | str]:
        """What this firmware's cmd 49 offers: ops, conditions, watchdog, text bytes."""
        ok, reply = self._host_tutorial("info", HostTutorial.OP_INFO)
        if not ok:
            return ok, reply
        return True, {"ops": reply[3], "max_conds": reply[4], "watchdog_s": reply[5],
                      "text_bytes": reply[6]}

    def tutorial_text(self, line0: str = "", line1: str = "") -> tuple[bool, str]:
        """The two status-display lines (ASCII 0x20..0x7E); both empty clears them."""
        try:
            a, b = line0.encode("ascii"), line1.encode("ascii")
        except UnicodeEncodeError:
            return False, "The status display shows ASCII only"
        if any(not 0x20 <= ch <= 0x7E for ch in a + b):
            return False, "The status display shows ASCII 0x20..0x7E only"
        if len(a) + len(b) > HostTutorial.TEXT_BYTES:
            return False, (f"The two lines have {len(a) + len(b)} characters; one report "
                           f"holds {HostTutorial.TEXT_BYTES}")
        ok, reply = self._host_tutorial("text", HostTutorial.OP_TEXT, len(a), *a, len(b), *b)
        return ok, "ok" if ok else reply

    def tutorial_spotlight(self, keys=None) -> tuple[bool, str]:
        """Darken every key except `keys` (a list of (row, col)). None turns the
        spotlight off; an empty list darkens every key."""
        ds = self.device_settings
        mask = bytearray(HostTutorial.MASK_BYTES)
        for row, col in keys or ():
            if not (0 <= row < ds.MATRIX_ROWS and 0 <= col < ds.MATRIX_COLUMNS):
                return False, f"No key at row {row}, col {col}"
            bit = row * ds.MATRIX_COLUMNS + col
            mask[bit // 8] |= 1 << (bit % 8)
        flags = 0 if keys is None else HostTutorial.SPOT_FLAG_ON
        ok, reply = self._host_tutorial("spotlight", HostTutorial.OP_SPOTLIGHT, flags, *mask)
        return ok, "ok" if ok else reply

    def tutorial_reveal(self, row: int, col: int) -> tuple[bool, str]:
        """The reveal wave from (row, col): every dark key lights as it passes, and the
        spotlight ends."""
        ok, reply = self._host_tutorial("reveal", HostTutorial.OP_REVEAL, int(row), int(col))
        return ok, "ok" if ok else reply

    def tutorial_arm(self, conds) -> tuple[bool, str]:
        """Conditions the keyboard watches, replacing the last set: a list of up to
        HostTutorial.MAX_CONDS ``(kind, a, b)``. An empty list disarms."""
        conds = [tuple(int(v) for v in c) for c in conds]
        if len(conds) > HostTutorial.MAX_CONDS or any(
                len(c) != 3 or not all(0 <= v < 256 for v in c) for c in conds):
            return False, f"Invalid tutorial conditions: {conds}"
        flat = [v for c in conds for v in c]
        ok, reply = self._host_tutorial("arm", HostTutorial.OP_ARM, len(conds), *flat)
        return ok, "ok" if ok else reply

    def tutorial_poll(self) -> tuple[bool, dict | str]:
        """The conditions matched since the last arm. Also keeps the session alive:
        the keyboard ends it after HostTutorial.WATCHDOG_S without a cmd 49."""
        ok, reply = self._host_tutorial("poll", HostTutorial.OP_POLL)
        if not ok:
            return ok, reply
        return True, {"flags": reply[3], "armed": reply[4], "matched": reply[5],
                      "layer": reply[6]}

    def tutorial_end(self) -> tuple[bool, str]:
        """Clear the text, the spotlight and the conditions on both halves."""
        ok, reply = self._host_tutorial("end", HostTutorial.OP_END)
        return ok, "ok" if ok else reply

    # ---- agent keys (cmd 45 / 46, v31+) ---------------------------------------

    def _agent_keys_refusal(self) -> str | None:
        if self.supports("agent_keys"):
            return None
        return (f"Firmware protocol too old for the agent keys "
                f"(need v{AGENT_KEYS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")

    def ai_query(self) -> tuple[bool, dict | str]:
        """cmd 45 op 0: {"ai_mode", "newest_seq", "number_keys", "esc_found"}."""
        if (refusal := self._agent_keys_refusal()):
            return False, refusal
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.AI, 0), 100, expect(Cmd.AI))
        if not (result and len(reply) > 6 and reply[2:3] == b'.'):
            return False, "The keyboard did not answer the agent-key query"
        return True, {"ai_mode": bool(reply[3]), "newest_seq": reply[4],
                      "number_keys": reply[5], "esc_found": bool(reply[6])}

    @staticmethod
    def _ai_keys_payload(states, flags: int, slots) -> tuple[int, ...]:
        from polyhost.services.agents.model import AgentState
        states = [int(s) for s in states]
        slots = [int(s) for s in slots]
        if len(states) != AGENT_KEY_COUNT or len(slots) != AGENT_CARD_COUNT:
            raise ValueError(f"need {AGENT_KEY_COUNT} states and {AGENT_CARD_COUNT} slots")
        if any(not AgentState.EMPTY <= s <= AgentState.STALE for s in states):
            raise ValueError(f"agent state out of range: {states}")
        flags = int(flags)
        if flags & ~AGENT_FLAGS_VALID:
            raise ValueError(f"agent key flags out of range: {flags:#x}")
        payload = [1, *states, flags]
        for slot in slots:
            payload += [slot & 0xFF, (slot >> 8) & 0xFF]
        return tuple(payload)

    @staticmethod
    def _ai_page_bytes(page) -> tuple[int, int, int]:
        """(page shown, page count, finished-elsewhere counter), each one byte. The
        firmware NACKs a page not below its count, and a page without a count."""
        shown, count, done_seq = (int(v) for v in page)
        if not (0 <= count <= 0xFF and 0 <= done_seq <= 0xFF):
            raise ValueError(f"agent page bytes out of range: {page}")
        if not (shown == 0 if count == 0 else 0 <= shown < count):
            raise ValueError(f"agent page {shown} not below the page count {count}")
        return shown, count, done_seq

    def ai_set_keys(self, states, flags: int, slots, page=None) -> tuple[bool, str]:
        """cmd 45 op 1: the state of each number key, the AGENT_FLAG_* byte and the
        12 card slots (number keys, then '-' and '+'). CLOSED ranges: an unknown state
        or flag is refused here, and the firmware NACKs it too. ⚠️ The ACK marker is
        checked: expect() also matches a NACK.

        `page` is (page shown, page count, finished-elsewhere counter), sent from
        protocol v36 (agent_pages); an older keyboard gets the v35 report."""
        if (refusal := self._agent_keys_refusal()):
            return False, refusal
        try:
            payload = self._ai_keys_payload(states, flags, slots)
            if page is not None:
                tail = self._ai_page_bytes(page)
                if self.supports("agent_pages"):
                    payload += tail
        except ValueError as e:
            return False, str(e)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.AI, *payload), 100, expect(Cmd.AI))
        if not result:
            return False, "The keyboard did not answer the agent-key update"
        if reply[2:3] != b'.':
            return False, "The keyboard refused the agent-key update"
        return True, "ok"

    def ai_read_events(self, last_seq: int) -> tuple[bool, tuple | str]:
        """cmd 45 op 2: (newest seq, [(seq, key), ...] newer than last_seq, oldest
        first). Key 0..9 is a number key, 10 the pager (ESC), 11 '-' (dictation),
        12 '+' (next waiting agent)."""
        if (refusal := self._agent_keys_refusal()):
            return False, refusal
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.AI, 2, int(last_seq) & 0xFF), 100, expect(Cmd.AI))
        if not (result and len(reply) > 4 and reply[2:3] == b'.'):
            return False, "The keyboard did not answer the agent-key event read"
        newest, count = reply[3], min(reply[4], 8)
        events = [(reply[5 + 2 * i], reply[6 + 2 * i]) for i in range(count)
                  if 6 + 2 * i < len(reply)]
        return True, (newest, events)

    def ai_upload_card(self, slot: int, data: bytes) -> tuple[bool, str]:
        """cmd 46: write a 360-byte card image straight into pool slot `slot`,
        six 60-byte segments."""
        if (refusal := self._agent_keys_refusal()):
            return False, refusal
        if not 0 <= slot < self.device_settings.OVERLAY_MAPPING_CAPACITY:
            return False, f"Pool slot {slot} is out of range"
        if len(data) != 6 * AGENT_CARD_SEGMENT:
            return False, f"A card is {6 * AGENT_CARD_SEGMENT} bytes, not {len(data)}"
        for segment in range(6):
            word = (slot & 0x3FF) | (segment << 12)
            chunk = data[segment * AGENT_CARD_SEGMENT:(segment + 1) * AGENT_CARD_SEGMENT]
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.AI_CARD, word & 0xFF, word >> 8, *chunk),
                100, expect(Cmd.AI_CARD))
            if not result:
                return False, "The keyboard did not answer the agent card upload"
            if reply[2:3] != b'.':
                return False, f"The keyboard refused agent card segment {segment}"
        return True, "ok"

    def get_idle_timeout(self) -> tuple[bool, tuple[int, int]]:
        """Read the current idle timeout as (preset index, seconds).

        The seconds come from the KEYBOARD rather than this host's IdleTimeout
        table, so a firmware that adds a preset this host has never heard of still
        renders as a duration instead of a bare index."""
        if not self._idle_timeout_supported():
            return False, (0, 0)
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.IDLE_TIMEOUT, IDLE_TIMEOUT_WIRE_QUERY), 100, expect(Cmd.IDLE_TIMEOUT))
            # Firmware v44+ echoes the request byte; a turn-off reply that arrived
            # late carries 0xFE or 0x80+n there and is not an idle timeout.
            if (result and len(reply) > 5 and reply[2:3] == b'.'
                    and _cmd40_reply_echo(reply) in (0, IDLE_TIMEOUT_WIRE_QUERY)):
                seconds = reply[4] | (reply[5] << 8)
                return True, (reply[3], seconds)
        except Exception as e:
            # A read failure here is not an error worth raising: every caller is a
            # UI refresh (the tray submenu, `polyctl idle-timeout`) that treats
            # (False, ...) as "leave it unchecked / say nothing", and the device can
            # legitimately be mid-flash, suspended or unplugged between the gate
            # above and this round trip. Logged rather than silently swallowed, so a
            # keyboard that answers this command but not others is still traceable.
            self.log.debug("Could not read the idle timeout (%s: %s)", type(e).__name__, e)
        return False, (0, 0)

    def get_turn_off(self) -> tuple[bool, tuple[int, int] | None]:
        """Read the display turn-off as (preset index, seconds), v44+. The seconds
        come from the keyboard, as for the idle timeout, so a preset this host does
        not know still has a label.

        ``(False, None)`` means the firmware has no such setting; ``(False, (0, 0))``
        means the read failed. The Settings dialog shows the two differently."""
        if not self.supports("turn_off"):
            return False, None
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.IDLE_TIMEOUT, TURN_OFF_WIRE_QUERY), 100, expect(Cmd.IDLE_TIMEOUT))
            if (result and len(reply) > 5 and reply[2:3] == b'.'
                    and _cmd40_reply_is_for(reply, TURN_OFF_WIRE_QUERY)):
                return True, (reply[3], reply[4] | (reply[5] << 8))
        except Exception as e:
            # Same as get_idle_timeout(): every caller is a UI refresh.
            self.log.debug("Could not read the turn-off (%s: %s)", type(e).__name__, e)
        return False, (0, 0)

    def _glyph_script_supported(self) -> bool:
        return self.supports("glyph_script")

    def set_glyph_script(self, script: GlyphScript | int) -> tuple[bool, Any]:
        """Select the glyph-script override (cmd 30, protocol v9+).

        STANDARD (0) restores the normal language legends; other values override the
        letter/digit legends with an alternative script (e.g. Tengwar). The firmware
        persists it to EEPROM (flushed at the next suspend/store), so it survives
        reboots; the glyphs come from the "fantasy" font-pack bundle."""
        value = script.value if isinstance(script, GlyphScript) else int(script)
        if not self._glyph_script_supported():
            return False, (
                f"Firmware protocol too old for glyph-script control "
                f"(need v{GLYPH_SCRIPT_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting glyph script to %d...", value)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.GLYPH_SCRIPT, value), 100, expect(Cmd.GLYPH_SCRIPT))
        # expect() also matches a NACK, so read the verdict byte.
        if result and not (len(reply) > 2 and reply[2:3] == b'.'):
            return False, f"The keyboard refused glyph script {value}"
        return result, reply

    def get_glyph_script(self) -> tuple[bool, int]:
        """Read the current glyph script (raw enum value, 0=standard, 1=tengwar)."""
        if not self._glyph_script_supported():
            return False, 0
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GLYPH_SCRIPT, 0xFF), 100, expect(Cmd.GLYPH_SCRIPT))
            if result and len(reply) > 3 and reply[2:3] == b'.':
                return True, reply[3]
        except Exception:
            pass
        return False, 0

    def set_glyph_placement(self, placement: GlyphPlacement | int) -> tuple[bool, Any]:
        """Centre or top-left glyph-script letters and digits (cmd 30's placement
        byte, protocol v26+). Sends script 0xFF, which keeps the script, and the
        placement as an op of ``value + 1`` (0 would mean "keep"). Persisted by the
        firmware at the next suspend/store, like the script.

        ⚠️ A closed range: the firmware NACKs an op past TOP_LEFT, so pass a
        GlyphPlacement, not an arbitrary int."""
        value = placement.value if isinstance(placement, GlyphPlacement) else int(placement)
        if not self.supports("glyph_placement"):
            return False, (
                f"Firmware protocol too old for glyph-script placement "
                f"(need v{GLYPH_PLACEMENT_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting glyph-script placement to %d...", value)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.GLYPH_SCRIPT, 0xFF, value + 1), 100, expect(Cmd.GLYPH_SCRIPT))
        # expect() also matches a NACK, so read the verdict byte.
        if result and isinstance(reply, (bytes, bytearray)) and reply[2:3] != b'.':
            return False, f"The keyboard refused glyph-script placement {value}."
        return result, reply

    def get_glyph_placement(self) -> tuple[bool, int]:
        """Read the glyph-script placement (raw enum value, 0=centre, 1=top-left)."""
        if not self.supports("glyph_placement"):
            return False, 0
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GLYPH_SCRIPT, 0xFF), 100, expect(Cmd.GLYPH_SCRIPT))
            if result and len(reply) > 4 and reply[2:3] == b'.':
                return True, reply[4]
        except Exception:
            pass
        return False, 0

    def _glyph_size_supported(self) -> bool:
        return self.supports("glyph_size")

    def set_glyph_size(self, size: GlyphSize | int) -> tuple[bool, Any]:
        """Select the keycap legend size (cmd 34, protocol v13+).

        SMALL (0) is the face the keyboard has always drawn; MEDIUM and LARGE draw a
        key's MAIN legend bigger, leaving the shift/AltGr previews alone. Persisted
        to EEPROM by the firmware (flushed at the next suspend/store).

        ⚠️ The firmware NACKs a value outside its enum — see GlyphSize — so pass a
        GlyphSize, not an arbitrary int from a newer host."""
        value = size.value if isinstance(size, GlyphSize) else int(size)
        if not self._glyph_size_supported():
            return False, (
                f"Firmware protocol too old for keycap legend-size control "
                f"(need v{GLYPH_SIZE_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting glyph size to %d...", value)
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.GLYPH_SIZE, value), 100, expect(Cmd.GLYPH_SIZE))
        # expect() also matches a NACK, so read the verdict byte.
        if result and not (len(reply) > 2 and reply[2:3] == b'.'):
            return False, f"The keyboard refused keycap legend size {value}"
        return result, reply

    def get_glyph_size(self) -> tuple[bool, int]:
        """Read the current keycap legend size (raw enum value, 0=small)."""
        if not self._glyph_size_supported():
            return False, 0
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GLYPH_SIZE, 0xFF), 100, expect(Cmd.GLYPH_SIZE))
            if result and len(reply) > 3 and reply[2:3] == b'.':
                return True, reply[3]
        except Exception:
            pass
        return False, 0

    # --- regional flags (cmd 54, protocol v50+) ------------------------------
    def _regional_reply_mask(self, reply) -> int | None:
        if len(reply) < 11 or reply[2:3] != b'.':
            return None
        return int.from_bytes(bytes(reply[3:11]), "little")

    def get_regional_mask(self) -> tuple[bool, Any]:
        """Read the regional flag mask (cmd 54): (True, mask) or (False, message)."""
        if not self.supports("regional_flags"):
            return False, (
                f"Firmware protocol too old for regional flags "
                f"(need v{REGIONAL_FLAGS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.REGIONAL_FLAGS, REGIONAL_OP_GET), 100, expect(Cmd.REGIONAL_FLAGS))
        mask = self._regional_reply_mask(reply) if result else None
        if mask is None:
            return False, "The keyboard did not report its regional flags"
        return True, mask

    def set_regional_mask(self, mask: int) -> tuple[bool, Any]:
        """Set the regional flag mask (cmd 54). Bit n shows the regional flag with bit n
        in lang_flags.json. The keyboard stores it in EEPROM. (True, mask in use) or
        (False, message)."""
        if not 0 <= int(mask) < (1 << REGIONAL_MASK_BITS):
            return False, f"Regional flag mask {mask:#x} does not fit {REGIONAL_MASK_BITS} bits"
        if not self.supports("regional_flags"):
            return False, (
                f"Firmware protocol too old for regional flags "
                f"(need v{REGIONAL_FLAGS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Setting regional flag mask to %#x...", int(mask))
        payload = int(mask).to_bytes(8, "little")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.REGIONAL_FLAGS, REGIONAL_OP_SET, *payload), 100,
            expect(Cmd.REGIONAL_FLAGS))
        got = self._regional_reply_mask(reply) if result else None
        if got is None:
            return False, "The keyboard refused the regional flag mask"
        return True, got

    # --- text conversion (cmd 55, protocol v62+) -----------------------------
    # ⚠️ The text is what the user types: never log it, and never put it in a message.
    def _text_conversion(self, op: int, *payload) -> tuple[bool, Any]:
        """(True, reply) or (False, message)."""
        if not self.supports("text_conversion"):
            return False, (
                f"Firmware protocol too old for the text conversion "
                f"(need v{TEXT_CONVERSION_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.TEXT_CONVERSION, op, *payload), 100, expect(Cmd.TEXT_CONVERSION))
        if not result:
            return False, "The keyboard did not answer the text conversion"
        if bytes(reply[2:3]) != b'.':
            return False, "The keyboard refused the text conversion"
        return True, bytes(reply)

    def read_text_conversion(self, converts: int) -> tuple[bool, Any]:
        """The text that waits and what the typist asked for: (True, dict) or (False, message).
        `converts`: what the host converts (TextConversion.KANA, PINYIN ...), 0 for nothing."""
        text, first = "", None
        while True:
            ok, reply = self._text_conversion(TextConversion.READ, len(text), converts)
            if not ok:
                return False, reply
            head, total = reply[3:9], reply[9]
            if first is None:
                first = head
            elif head != first or reply[10] != len(text):
                return False, "The text changed during the read"
            n = min(TextConversion.READ_CHARS, max(0, total - len(text)))
            text += reply[11:11 + 2 * n].decode("utf-16-le", "replace")
            if len(text) >= total or not n:
                flags, serial, request, ident, arg, shown = head
                return True, {"kana": bool(flags & TextConversion.MAKES_KANA),
                              "intl": bool(flags & TextConversion.INTL_HELD), "script": flags >> 4,
                              "serial": serial, "request": request, "id": ident, "arg": arg,
                              "shown": shown, "text": text}

    def send_conversion_pictures(self, strips) -> tuple[bool, Any]:
        """One report of strips (slot, first of its picture, top, left, height, width, payload)
        for both halves."""
        data = b"".join(
            (slot | (TextConversion.FIRST_STRIP if first else 0)).to_bytes(2, "little")
            + bytes([top, left, height, width, len(payload)]) + payload
            for slot, first, top, left, height, width, payload in strips)
        if not data or len(data) > self.device_settings.HID_REPORT_SIZE - 3:
            return False, f"{len(data)} bytes of pictures do not fit one report"
        return self._text_conversion(TextConversion.PICTURES, *data)

    def show_candidates(self, serial: int, page: int, pages: int, small, large) -> tuple[bool, Any]:
        """The candidates on the keys 1 to 0 for the text with this serial: the pool slots of
        their small and large pictures, None for one that is not there yet."""
        if not (len(small) == len(large) <= TextConversion.KEYS and 0 <= page < 16 and 0 <= pages < 16):
            return False, "Not a candidate list"
        slots = b"".join(
            (TextConversion.NO_SLOT if s is None else s).to_bytes(2, "little")
            for row in (small, large)
            for s in (*row, *[None] * (TextConversion.KEYS - len(row))))
        return self._text_conversion(TextConversion.SHOW, serial & 0xFF, len(small), page << 4 | pages, *slots)

    def answer_conversion(self, ident: int, used: int, text: str) -> tuple[bool, Any]:
        """Type `text` for the first `used` characters. "": the host has nothing."""
        data = text.encode("utf-16-le")
        total, step = len(data) // 2, TextConversion.ANSWER_UNITS
        for at in range(0, max(total, 1), step):
            part = data[2 * at:2 * (at + step)]
            ok, reply = self._text_conversion(
                TextConversion.ANSWER, ident, used, total, at, len(part) // 2, *part)
            if not ok:
                return False, reply
        return True, "ok"

    # --- crash record (cmd 39, protocol v16+) --------------------------------
    def get_crash_record(self, which: int = 0) -> tuple[bool, Any]:
        """Read the archived crash record (cmd 39): which 0 = this half, 1 = the slave's.

        Returns (True, dict-or-None): the decoded record (crash_report.CrashRecord
        .to_dict()) or None when the keyboard has none archived. (False, message)
        when the firmware is too old or did not answer."""
        if not self.supports("crash_record"):
            return False, (
                f"Firmware protocol too old for the crash-record command "
                f"(need v{CRASH_RECORD_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.CRASH_RECORD, int(which)), 100, expect(Cmd.CRASH_RECORD))
        except Exception as e:  # noqa: BLE001 — surfaced as a plain failure
            return False, f"Crash record read failed: {e}"
        if not result or len(reply) < 3 or reply[2:3] != b'.':
            return False, "Crash record read was refused by the keyboard."
        from polyhost.services.crash_report import decode_record
        rec = decode_record(bytes(reply[3:]), "slave" if which == 1 else "master")
        return True, (rec.to_dict() if rec else None)

    def get_hw_ids(self) -> tuple[bool, Any]:
        """Read the flash unique IDs of both halves (cmd 50, v37+).

        Returns (True, {"own": hex|None, "other": hex|None}): "own" is the half the
        host talks to, "other" the half behind the split link. A half without a
        usable ID (unplugged, older slave firmware) is None. The result is also kept
        in ``self.hw_ids`` for the telemetry snapshot, which does no device I/O.
        (False, message) when the firmware is too old or did not answer."""
        if not self.supports("hw_id"):
            return False, (
                f"Firmware protocol too old for the hardware ID command "
                f"(need v{HW_ID_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.HW_ID), 200, expect(Cmd.HW_ID))
        except Exception as e:  # noqa: BLE001 — surfaced as a plain failure
            return False, f"Hardware ID read failed: {e}"
        if not result or len(reply) < 4 + 2 * HW_ID_LEN or reply[2:3] != b'.':
            return False, "Hardware ID read was refused by the keyboard."
        ids = decode_hw_ids(bytes(reply))
        self.hw_ids = ids
        return True, ids

    # -- VIA values (legacy raw HID ids, v39+) --------------------------------

    def _via_too_old(self, what: str) -> tuple[bool, str] | None:
        if self.supports("via_values"):
            return None
        return False, (f"Firmware protocol too old for {what} "
                       f"(need v{VIA_VALUES_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")

    def _via_request(self, data: list[int], prefix_len: int,
                     timeout: int = 200) -> tuple[bool, bytearray | None]:
        """Send a VIA-format report; the reply is the same report with the value
        filled in. A refusal comes back with data[0] = 0xFF (id_unhandled), so the
        prefix check rejects it and this returns (False, None)."""
        report = bytearray(data)
        try:
            ok, reply = self.hid.send_and_read_validate(
                report, timeout, report[:prefix_len])
        except Exception as e:  # noqa: BLE001 — surfaced as a plain failure
            self.log.warning("VIA request %s failed: %s", report[:3].hex(), e)
            return False, None
        if not ok or len(reply) < len(report):
            return False, None
        return True, reply

    def get_rgb_matrix(self) -> tuple[bool, Any]:
        """Read the RGB matrix state (VIA channel 3, v39+).

        Returns (True, {"enabled", "effect", "brightness", "speed", "hue", "sat"}).
        "effect" is 0 when the matrix is off; brightness is 0..255 on VIA's scale."""
        if (refusal := self._via_too_old("the RGB matrix commands")):
            return refusal
        out: dict[str, Any] = {}
        for value_id in (VIA_RGB_MATRIX_EFFECT, VIA_RGB_MATRIX_BRIGHTNESS,
                         VIA_RGB_MATRIX_SPEED, VIA_RGB_MATRIX_COLOR):
            ok, reply = self._via_request(
                [HidId.ID_CUSTOM_GET_VALUE.value, VIA_RGB_MATRIX_CHANNEL, value_id, 0, 0], 3)
            if not ok:
                return False, f"RGB matrix read (value {value_id}) was refused by the keyboard."
            if value_id == VIA_RGB_MATRIX_EFFECT:
                out["effect"] = reply[3]
                out["enabled"] = reply[3] != 0
            elif value_id == VIA_RGB_MATRIX_BRIGHTNESS:
                out["brightness"] = reply[3]
            elif value_id == VIA_RGB_MATRIX_SPEED:
                out["speed"] = reply[3]
            else:
                out["hue"], out["sat"] = reply[3], reply[4]
        return True, out

    def set_rgb_matrix(self, *, enabled: bool | None = None, effect: int | None = None,
                       brightness: int | None = None, speed: int | None = None,
                       hue: int | None = None, sat: int | None = None,
                       save: bool = False) -> tuple[bool, str]:
        """Change the RGB matrix (VIA channel 3, v39+). Without ``save`` the change is in
        RAM and a reboot restores the stored settings; ``save=True`` (v57+) then stores
        the lights, also with no other value. ``enabled=False`` switches the matrix off (effect 0).
        ``enabled=True`` without ``effect`` switches it on with the effect it had: a
        get reads 0 while the matrix is off, so this sends one device indication
        (0x03 value 0x05), which toggles the matrix and keeps its effect. ``hue`` and
        ``sat`` go together."""
        if (refusal := self._via_too_old("the RGB matrix commands")):
            return refusal
        # Before any value is sent, so a refusal leaves the lights as they were.
        if save and not self.supports("rgb_save"):
            return False, (f"Firmware protocol too old to store the key lighting (need "
                           f"v{RGB_SAVE_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        for name, v in (("effect", effect), ("brightness", brightness), ("speed", speed),
                        ("hue", hue), ("sat", sat)):
            if v is not None and not 0 <= v <= 255:
                return False, f"{name} must be 0..255, got {v}"
        if (hue is None) != (sat is None):
            return False, "hue and sat must be set together"
        if enabled is False and effect:
            return False, "enabled=False contradicts a non-zero effect"
        if enabled is True and effect == 0:
            return False, "enabled=True contradicts effect 0 (off)"
        save_op = (RGB_SAVE_OFF if enabled is False or effect == 0
                   else RGB_SAVE_ON if enabled or effect else RGB_SAVE_KEEP)
        turn_on = False
        if enabled is True and effect is None:
            ok, reply = self._via_request(
                [HidId.ID_CUSTOM_GET_VALUE.value, VIA_RGB_MATRIX_CHANNEL, VIA_RGB_MATRIX_EFFECT, 0], 3)
            if not ok:
                return False, "RGB matrix read was refused by the keyboard."
            turn_on = reply[3] == 0
        elif enabled is False:
            effect = 0
        if turn_on:
            ok, msg = self.indicate_device(0)
            if not ok:
                return False, msg
        sets = []
        if effect is not None:
            sets.append([VIA_RGB_MATRIX_EFFECT, effect])
        if brightness is not None:
            sets.append([VIA_RGB_MATRIX_BRIGHTNESS, brightness])
        if speed is not None:
            sets.append([VIA_RGB_MATRIX_SPEED, speed])
        if hue is not None:
            sets.append([VIA_RGB_MATRIX_COLOR, hue, sat])
        if not sets and enabled is None and not save:
            return False, "nothing to set"
        for value in sets:
            ok, _ = self._via_request(
                [HidId.ID_CUSTOM_SET_VALUE.value, VIA_RGB_MATRIX_CHANNEL, *value], 3)
            if not ok:
                return False, f"RGB matrix set (value {value[0]}) was refused by the keyboard."
        if save:
            ok, _ = self._via_request([HidId.ID_CUSTOM_SET_VALUE.value, VIA_RGB_MATRIX_CHANNEL,
                                       VIA_RGB_MATRIX_SAVE, save_op], 3)
            if not ok:
                return False, ("The keyboard did not store the key lighting. It refuses that "
                               "during an update, a tutorial or a game. Try again after it.")
        return True, "ok"

    def get_uptime_ms(self) -> tuple[bool, Any]:
        """Milliseconds since boot of the half the host talks to (v39+). The
        firmware's timer_read32() wraps after about 49.7 days."""
        if (refusal := self._via_too_old("the uptime read")):
            return refusal
        ok, reply = self._via_request(
            [HidId.ID_GET_KEYBOARD_VALUE.value, VIA_UPTIME, 0, 0, 0, 0], 2)
        if not ok:
            return False, "Uptime read was refused by the keyboard."
        return True, int.from_bytes(reply[2:6], "big")

    def indicate_device(self, index: int = 0) -> tuple[bool, str]:
        """Toggle the RGB matrix once, RAM only (VIA's device indication, v39+).
        VIA sends it six times, 200 ms apart (index 0..5), so the matrix ends as it
        started. The caller does the timing."""
        if (refusal := self._via_too_old("device indication")):
            return refusal
        if not 0 <= index <= 255:
            return False, f"index must be 0..255, got {index}"
        ok, _ = self._via_request(
            [HidId.ID_SET_KEYBOARD_VALUE.value, VIA_DEVICE_INDICATION, index], 2)
        return (True, "ok") if ok else (False, "Device indication was refused by the keyboard.")

    def get_switch_matrix(self) -> tuple[bool, Any]:
        """Read which keys are down: one int per matrix row, both halves, bit n =
        column n (v39+). The firmware answers only while its debug mode is on
        (DB_TOGG, or a POLYKYBD_DEBUG build), because the read works as a keylogger."""
        if (refusal := self._via_too_old("the switch matrix read")):
            return refusal
        ok, reply = self._via_request(
            [HidId.ID_GET_KEYBOARD_VALUE.value, VIA_SWITCH_MATRIX_STATE, 0], 2)
        if not ok:
            return False, ("Switch matrix read was refused by the keyboard "
                           "(it needs the keyboard's debug mode on).")
        # Matrix columns fit one byte per row on both variants (8 and 6 columns).
        return True, list(reply[3:3 + min(28, self.device_settings.MATRIX_ROWS)])

    def clear_crash_record(self) -> tuple[bool, Any]:
        """Erase the keyboard's crash archive (cmd 39 sub-op 2)."""
        if not self.supports("crash_record"):
            return False, (
                f"Firmware protocol too old for the crash-record command "
                f"(need v{CRASH_RECORD_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Clearing the keyboard's crash archive...")
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.CRASH_RECORD, 2), 500, expect(Cmd.CRASH_RECORD))
        except Exception as e:  # noqa: BLE001 — surfaced as a plain failure
            return False, f"Crash record clear failed: {e}"
        # The prefix check alone accepts a NACK (`P\x27!`); the '.' is the ACK.
        if not result or len(reply) < 3 or reply[2:3] != b'.':
            return False, "Crash record clear was refused by the keyboard."
        return True, "cleared"

    def get_layer_names(self) -> tuple[bool, list[str]]:
        """Ask the keyboard what its host-remappable layers are called (cmd 35, v14+).

        One name per layer, in layer order, at most 8 chars each (the editor's tab
        labels). The count matches get_dynamic_layer_count() (same firmware
        constant).

        Prefer this over the shipped LAYER_TAGS fallback, which describes the
        firmware this host was released against and uses enum tags (`FL`, `NL`)
        instead of names (`Fn`, `Numpad`).
        """
        if not self.supports("layer_names"):
            return False, []
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GET_LAYER_NAMES), 100, expect(Cmd.GET_LAYER_NAMES))
            if not result or len(reply) < 4 or reply[2] != ord('.'):
                return False, []
            data = bytearray(reply[3:])
            names = decode_layer_names(data)
            while names is None:
                # Same guard as the packed language list: a timeout returns
                # (True, b'') and a continuation without a valid "P<cmd>." header is
                # not ours — break either way so a device that stops mid-list cannot
                # spin this worker-thread loop forever.
                result, reply = self.hid.read(100)
                if not result or len(reply) < 4 or reply[2] != ord('.'):
                    break
                data += reply[3:]
                names = decode_layer_names(data)
            if names is None:
                return False, []
            return True, names
        except Exception:
            pass
        return False, []
    # ---------------------------------------------------------------------
    # Dynamic macros (cmds 36/37/38, protocol v15+)

    def _macros_supported(self) -> bool:
        return self.supports("macros")

    def _macro_unsupported(self) -> tuple[bool, str]:
        return False, (
            f"Firmware protocol too old for macros (need v{MACRO_MIN_PROTOCOL}+). "
            f"Please update the PolyKybd firmware.")

    def get_macro_info(self) -> tuple[bool, Any]:
        """Header the editor needs before it can lay anything out (cmd 36).

        Returns {count, label_len, capacity, used, styles}. The bodies share one
        buffer, so `capacity` and `used` drive the shared-storage bar.

        `styles` is how many keycap styles the firmware can DRAW (an unknown style
        degrades to the index). Older firmware reports 0: "just the index".
        """
        if not self._macros_supported():
            return self._macro_unsupported()
        ok, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.MACRO_INFO), 200, expect(Cmd.MACRO_INFO))
        if not ok or len(reply) < 9 or reply[2:3] != b'.':
            return False, "no reply to the macro info request"
        return True, {
            "count": reply[3],
            "label_len": reply[4],
            "capacity": reply[5] | (reply[6] << 8),
            "used": reply[7] | (reply[8] << 8),
            "styles": max(1, reply[9] if len(reply) > 9 else 1),
        }

    # 6 header bytes (report id, cmd, sub, offset lo, offset hi, count) out of 64.
    MACRO_BODY_CHUNK = 58

    def read_macro_buffer(self, capacity: int) -> tuple[bool, Any]:
        """Read the whole shared body buffer, one report-sized window at a time."""
        if not self._macros_supported():
            return self._macro_unsupported()
        out = bytearray()
        while len(out) < capacity:
            want = min(self.MACRO_BODY_CHUNK, capacity - len(out))
            offset = len(out)
            ok, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.MACRO_BODY, 0, offset & 0xFF, (offset >> 8) & 0xFF, want),
                200, expect(Cmd.MACRO_BODY))
            if not ok or len(reply) < 6 or reply[2:3] != b'.':
                return False, f"macro buffer read failed at offset {offset}"
            got = reply[3]
            if got == 0:
                return False, f"macro buffer read returned nothing at offset {offset}"
            out += reply[6:6 + got]
        return True, bytes(out[:capacity])

    # Written into the buffer's last byte for the duration of a write. Any non-zero
    # value works -- the firmware only tests "is the last byte NUL".
    MACRO_WRITE_MARKER = 0xFF

    def _macro_write_window(self, offset: int, payload: bytes) -> bool:
        cmd = compose_cmd(Cmd.MACRO_BODY, 1, offset & 0xFF, (offset >> 8) & 0xFF, len(payload))
        cmd.extend(payload)
        ok, reply = self.hid.send_and_read_validate(cmd, 200, expect(Cmd.MACRO_BODY))
        return bool(ok) and len(reply) >= 3 and reply[2:3] == b'.'

    def write_macro_buffer(self, data: bytes) -> tuple[bool, Any]:
        """Write the whole shared body buffer, marking it in-progress while we do.

        ⚠️ The firmware refuses to play a buffer whose LAST byte is not NUL
        (`poly_macro_buffer_intact`). `join_buffer()` zero-fills to capacity, so
        that byte is 0 throughout and an interrupted upload would leave a playable
        mix of new and old text (possibly a fragment of a password macro).

        So write a non-zero byte at the end FIRST, then stream from offset 0. The
        final window carries the real NUL, so only a completed write clears the
        marker. Fail-closed.
        """
        if not self._macros_supported():
            return self._macro_unsupported()
        if not data:
            return True, 0
        if not self._macro_write_window(len(data) - 1, bytes([self.MACRO_WRITE_MARKER])):
            return False, "could not mark the macro buffer as being written"
        offset = 0
        while offset < len(data):
            chunk = data[offset:offset + self.MACRO_BODY_CHUNK]
            if not self._macro_write_window(offset, chunk):
                return False, f"macro buffer write failed at offset {offset}"
            offset += len(chunk)
        return True, offset

    # cmd 38 payload: [id][len|0xFF][style][icon u32 LE][text...]. The caption starts at
    # byte 9, and the reply mirrors the same layout.
    MACRO_LOOK_HEADER = 9

    @staticmethod
    def _decode_look(reply: bytes) -> dict:
        n = reply[3]
        h = PolyKybd.MACRO_LOOK_HEADER
        return {
            "label": reply[h:h + n].decode("ascii", errors="replace"),
            "style": reply[4],
            "icon": int.from_bytes(reply[5:9], "little"),
        }

    def get_macro_look(self, macro_id: int) -> tuple[bool, Any]:
        """Read one macro's whole keycap look (cmd 38).

        Returns {label, style, icon}. One exchange rather than three, because the keycap
        composes the caption WITH the style and the icon -- reading them separately
        would let a UI render a combination that never existed on the keyboard.
        """
        if not self._macros_supported():
            return self._macro_unsupported()
        ok, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.MACRO_LABEL, macro_id, 0xFF), 200, expect(Cmd.MACRO_LABEL))
        if not ok or len(reply) < self.MACRO_LOOK_HEADER or reply[2:3] != b'.':
            return False, f"no reply for macro {macro_id}'s look"
        return True, self._decode_look(reply)

    def set_macro_look(self, macro_id: int, text: str,
                       style: int = 0, icon: int = 0) -> tuple[bool, Any]:
        """Set one macro's whole keycap look (cmd 38).

        Like the firmware, drop anything outside 0x20..0x7E from the caption (the
        _Nano_ face cannot draw it), so the reply can be compared with the request.

        Style and icon travel WITH the caption, so the look is never half-applied
        (firmware poly_macro_look_t).
        """
        if not self._macros_supported():
            return self._macro_unsupported()
        clean = "".join(c for c in text if 0x20 <= ord(c) <= 0x7E)
        cmd = compose_cmd(Cmd.MACRO_LABEL, macro_id, len(clean))
        cmd.append(int(style) & 0xFF)
        cmd.extend(int(icon).to_bytes(4, "little"))
        cmd.extend(clean.encode("ascii"))
        ok, reply = self.hid.send_and_read_validate(cmd, 200, expect(Cmd.MACRO_LABEL))
        if not ok or len(reply) < self.MACRO_LOOK_HEADER or reply[2:3] != b'.':
            return False, f"the keyboard refused macro {macro_id}'s look"
        return True, self._decode_look(reply)

    def replay_startup_anim(self) -> tuple[bool, Any]:
        """Replay the one-time startup ("Eden") animation on demand (cmd 31).

        The firmware plays it once on first boot; this re-triggers it without a
        power cycle. The master starts it locally and syncs a nonce so the slave
        half replays too."""
        if not self.supports("replay_anim"):
            return False, (
                f"Firmware protocol too old to replay the startup animation "
                f"(need v{REPLAY_ANIM_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        self.log.info("Replaying startup animation...")
        return self.hid.send_and_read_validate(
            compose_cmd(Cmd.REPLAY_ANIM), 100, expect(Cmd.REPLAY_ANIM))

    def _os_supported(self) -> bool:
        return self.supports("os")

    def set_os(self, os: OsType | int, pin: bool = False) -> tuple[bool, Any]:
        """Set the active host-OS identity (cmd 29, protocol v7+).

        pin=False: a host-auto push — the keyboard applies it only while in auto
        mode (its default) and lets firmware detection / a manual pin take over
        otherwise. pin=True: a manual pin that overrides everything and persists.
        Independent of the unicode input mode (set_unicode_mode / cmd 20)."""
        value = os.value if isinstance(os, OsType) else int(os)
        if value in {d.value for d in LINUX_DESKTOPS_45} and not self.supports("linux_desktops_45"):
            # The keyboard knows only GNOME and KDE: plain Linux shows the generic hints.
            value = OsType.LINUX.value
        if not self._os_supported():
            return False, (
                f"Firmware protocol too old for OS control "
                f"(need v{OS_MIN_PROTOCOL}+). Please update the PolyKybd firmware.")
        flags = 0x01 if pin else 0x00
        self.log.info("Setting OS to %d (pin=%s)...", value, pin)
        return self.hid.send_and_read_validate(
            compose_cmd(Cmd.SET_OS, value, flags), 100, expect(Cmd.SET_OS))

    def get_os(self) -> tuple[bool, int]:
        """Read the active OS (cmd 29 query). Returns the raw enum value; the reply
        also carries the auto-mode flag in the following byte."""
        if not self._os_supported():
            return False, 0
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.SET_OS, 0xFF), 100, expect(Cmd.SET_OS))
            if result and len(reply) > 3 and reply[2:3] == b'.':
                return True, reply[3]
        except Exception:
            pass
        return False, 0

    def save_mru(self) -> tuple[bool, Any]:
        """Ask the keyboard to persist its emoji/language MRU recents to EEPROM.

        The firmware only writes when the lists actually changed, so this is
        cheap to send on system suspend/shutdown. The keyboard also saves the
        MRU autonomously on USB suspend; this is the host-driven "do both" path
        for clean shutdowns where USB suspend may not fire."""
        self.log.debug("Requesting MRU save...")
        return self.hid.send_and_read_validate(compose_cmd(Cmd.SAVE_MRU))

    def set_handedness(self, master_is_left: bool,
                       split_vbus: bool | None = None) -> tuple[bool, Any]:
        """Fix which half is the left side and which is the right side.

        Master/slave follows the USB cable (VBUS); handedness is in each half's
        EEPROM (EE_HANDS). HID reaches only the master, so:

          master_is_left=True  -> the connected (master) half = LEFT,  other = RIGHT
          master_is_left=False -> the connected (master) half = RIGHT, other = LEFT

        The master persists its side, pushes the opposite to the slave, and both
        reboot (about 10 s, no replug). The keyboard resets right away and sends
        no reliable reply, so this only sends (like activate_bootloader).

        ``split_vbus`` (protocol 24) sets (True) or clears (False) the Rev.2 board
        flag in the CONNECTED half's stamp only; ``None`` keeps it and sends the
        legacy one-byte payload. Mark each Rev.2 half on its own, plugged in alone.
        """
        side = 0 if master_is_left else 1
        if split_vbus is None:
            self.log.info("Setting handedness: connected half = %s.",
                          "LEFT" if master_is_left else "RIGHT")
            return self.hid.send(compose_cmd(Cmd.SET_HANDEDNESS, side))
        if not self.supports("split_vbus_flag"):
            return False, (f"Firmware too old for the Rev.2 board flag "
                           f"(needs protocol {SPLIT_VBUS_FLAG_MIN_PROTOCOL}).")
        op = BOARD_OP_SET_SPLIT_VBUS if split_vbus else BOARD_OP_CLEAR_SPLIT_VBUS
        self.log.info("Setting handedness: connected half = %s, Rev.2 split-VBUS flag %s.",
                      "LEFT" if master_is_left else "RIGHT", "on" if split_vbus else "off")
        return self.hid.send(compose_cmd(Cmd.SET_HANDEDNESS, side, op))

    def query_current_lang(self) -> tuple[bool, str]:
        """Query current keyboard language"""

        try:
            result, msg = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GET_LANG), 150, expect(Cmd.GET_LANG))
            if result:
                msg = msg.decode().strip('\x00')
                self.current_lang = self._from_device.get(msg[3:], msg[3:])
                return True, self.current_lang
            else:
                return False, "Could not read reply from PolyKybd"
        except Exception as e:
            return False, f"Exception: {e}"

    def enumerate_lang(self) -> tuple[bool, str]:
        self.log.debug("Enumerate Languages...")
        self.lang_tags = {}   # filled again only by a protocol-47 cmd 53 read
        result, msg = self.query_current_lang()
        if not result:
            return False, msg

        # enumerate_lang() can run during the initial menu build, before
        # query_version_info() has populated protocol_version (it is otherwise
        # only refreshed on a connection-state transition). Without this, a
        # protocol-2 board is misreported as "too old" on the first pass.
        if self.protocol_version is None:
            self.query_version_info()

        # Protocol v2 is the first with a list the host can read (cmd 27, and cmd 53
        # from v46). The legacy ASCII GET_LANG_LIST (cmd 8) has been retired — the
        # firmware NACKs it — so firmware older than v2 is unsupported here.
        if (self.protocol_version is None
                or self.protocol_version < PACKED_LANG_LIST_MIN_PROTOCOL):
            return False, (
                "Firmware protocol too old for the packed language list "
                f"(need v{PACKED_LANG_LIST_MIN_PROTOCOL}+). Please update the "
                "PolyKybd firmware.")
        return self._enumerate_lang_list()

    def _enumerate_lang_list(self) -> tuple[bool, str]:
        """The language list: cmd 53 from protocol 46, else cmd 27. When cmd 53 fails,
        firmware v46..v58 is asked with cmd 27; from protocol 59 there is no cmd 27.
        Startup and the relist after a user-slot change both read it here, so the two
        never disagree about which languages the keyboard has."""
        self.lang_tags, self._override_tags = {}, {}
        self._lang_skipped = []
        ok, msg = False, ""
        if protocol_supports(self.protocol_version, "lang_set"):
            ok, msg = self._enumerate_lang_set()
            if not ok and protocol_supports(self.protocol_version, "user_lang16"):
                # cmd 27 lists user languages 0..2 only, and v59 has no cmd 27: read
                # cmd 53 once more first.
                logging.warning("Language set (cmd 53) failed (%s); reading it again", msg)
                ok, msg = self._enumerate_lang_set()
            if not ok and self.protocol_version >= PACKED_LANG_LIST_RETIRED_PROTOCOL:
                logging.warning("Language set (cmd 53) failed twice (%s): no language list", msg)
                return False, msg
            if not ok:
                logging.warning("Language set (cmd 53) failed (%s); reading the cmd 27 list%s", msg,
                                " (it leaves out user languages 3..15)"
                                if protocol_supports(self.protocol_version, "user_lang16") else "")
        if not ok:
            ok, msg = self._enumerate_lang_packed()
        if ok:
            self._apply_slot_aliases()
            msg = "".join(self.all_languages)
        return ok, msg

    def _apply_slot_aliases(self):
        """Give each user slot with a new language (fixed code "qaZZ", v48) a code made
        from its tag, so the language list, the tray menu and the OS layout switch see
        a language code as they do for a built-in: "la-VA" -> "laVA", and a 3-letter
        language takes the 2-letter code a built-in uses for it ("haw-NZ" -> "hwNZ").
        A slot keeps its fixed code when the alias is taken or cannot be made.
        A slot that already had an alias keeps it, so a relist after another slot
        changed never moves an alias (one the tray menu may hold) to another slot."""
        previous = dict(self._from_device)
        # current_lang may be an alias from the previous list: back to the device code
        self.current_lang = self._to_device.get(self.current_lang, self.current_lang)
        self._from_device, self._to_device = {}, {}
        builtins = [c for c in self.all_languages if not UserLang.is_slot_code(c)]
        # language number -> code; None where cmd 27 skipped a language this host
        # does not know, so a slot's base_lang still names the right built-in
        for pos in self._lang_skipped:
            if pos <= len(builtins):
                builtins.insert(pos, None)
        self._builtin_codes = builtins
        taken = set(self.all_languages)
        two_of = {}   # tag language -> the 2-letter code of a built-in with that language
        for code in builtins:
            tag = self.lang_tags.get(code) if code else None
            if tag:
                two_of.setdefault(tag.split("-")[0], code[:2])
        wanted = {}
        for code in self.all_languages:
            tag = self.lang_tags.get(code) if UserLang.is_slot_code(code) else None
            if not tag:
                continue
            lang = tag.split("-")[0]
            two = lang if len(lang) == 2 else two_of.get(lang)
            alias = f"{two}{tag[-2:]}" if two else None
            if alias and alias[2:] in iso_lang_country.COUNTRY_CODES:
                wanted[code] = alias
        # slots that keep their previous alias first, then the others in slot order
        order = sorted(wanted, key=lambda c: previous.get(c) != wanted[c])
        for code in order:
            alias = wanted[code]
            if alias not in taken:
                self._from_device[code], self._to_device[alias] = alias, code
                taken.add(alias)
        if self._from_device:
            self.all_languages = [self._from_device.get(c, c) for c in self.all_languages]
            self.lang_tags = {self._from_device.get(c, c): t for c, t in self.lang_tags.items()}
        if self.current_lang in self._from_device:
            self.current_lang = self._from_device[self.current_lang]

    def _lang_set_cmd(self, op: int, *args: int):
        """One cmd 53 request; the reply when it is an ACK, else None."""
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.LANG_SET, op, *args), 100, expect(Cmd.LANG_SET))
        if not result or len(reply) < 6 or reply[2] != ord('.'):
            return None
        return reply

    @staticmethod
    def _codes(raw: bytes, n: int) -> list[str] | None:
        """n "llCC" codes from raw: two lower-case letters, then an ISO 3166 country
        this host knows (the same countries cmd 27 can name). None when one is not."""
        out = []
        for i in range(n):
            chunk = bytes(raw[i * 4:i * 4 + 4])
            code = chunk.decode("ascii", "replace")
            if (len(chunk) != 4 or not re.fullmatch(r"[a-z]{2}[A-Z]{2}", code)
                    or code[2:] not in iso_lang_country.COUNTRY_CODES):
                return None
            out.append(code)
        return out

    def _enumerate_lang_set(self) -> tuple[bool, str]:
        """The language list from cmd 53 (protocol v46+). Op 0 gives the set version, a
        CRC32 of the built-in codes, their count and the user slots' codes. When
        res/lang_sets.json has that set with that count and CRC, its list is used;
        otherwise the codes are read 14 per report with op 1 and checked against the
        CRC. False makes the caller read the cmd 27 list."""
        reply = self._lang_set_cmd(LangSet.OP_INFO)
        if reply is None or len(reply) < 12:
            return False, "no language set reply"
        version = int.from_bytes(bytes(reply[3:5]), "little")
        crc = int.from_bytes(bytes(reply[5:9]), "little")
        count = int.from_bytes(bytes(reply[9:11]), "little")
        if count > LangSet.MAX_BUILTINS:
            self.log.warning("Language set reports %d built-in languages; a firmware holds at "
                             "most %d. Reading them anyway (a fork, a test build or a broken "
                             "reply).", count, LangSet.MAX_BUILTINS)
        slots = self._codes(reply[12:], reply[11])
        if slots is None:
            return False, "bad user slot codes in the language set reply"
        builtins = lang_sets.known_codes(version, crc, count)
        if builtins is None:
            # A set this host does not have (newer firmware, a fork): read the codes.
            builtins = []
            while len(builtins) < count:
                first = len(builtins)
                page = self._lang_set_cmd(LangSet.OP_CODES, first & 0xFF, first >> 8)
                if page is None or int.from_bytes(bytes(page[3:5]), "little") != first:
                    return False, f"language set page at {first} failed"
                n = page[5]
                # Every page is full except the last, as the firmware sends them, so a
                # list of `count` codes takes ceil(count / 14) reports and no more.
                want = min(LangSet.CODES_PER_REPORT, count - first)
                codes = self._codes(page[6:], n) if n == want else None
                if codes is None:
                    return False, f"bad language set page at {first}"
                builtins += codes
            if len(builtins) != count or lang_sets.crc32(builtins) != crc:
                return False, "language list does not match its CRC"
            self.log.info("Language set %d is not in this host's list; read %d codes "
                          "from the keyboard", version, count)
        user_tags = None
        entries = None
        if self.supports("user_lang16"):
            # Op 0 lists at most 3 user languages; op 4 lists all of them.
            entries, why = self._read_user_langs()
            if entries is None:
                return False, f"user language list (cmd 53 op 4): {why}"
            slots = [e["code"] for e in entries if not e["override"]]
            user_tags = {e["code"]: e["tag"] for e in entries if not e["override"]}
        self.all_languages = builtins + slots
        if not self.all_languages:
            return False, "the language set is empty"
        self.lang_tags, self._override_tags = {}, {}
        if entries:
            self._override_tags = {e["code"]: e["tag"] for e in entries if e["override"]}
        if protocol_supports(self.protocol_version, "lang_tags"):
            tags, why = self._read_lang_tags(version, count)
            if tags is None:
                self.log.warning("Language tags (cmd 53 ops 2, 3) failed: %s", why)
            elif user_tags is not None:
                self.lang_tags = dict(zip(builtins, tags[:count]))
            elif len(tags) == len(self.all_languages):
                self.lang_tags = dict(zip(self.all_languages, tags))
            else:
                self.log.warning("Language tags: %d tags for %d languages",
                                 len(tags), len(self.all_languages))
        if user_tags is not None:
            # Op 4 validated these on its own: they count even when ops 2 and 3 failed.
            self.lang_tags.update(user_tags)
        return True, "".join(self.all_languages)

    def _read_user_langs(self):
        """(entries, None) from cmd 53 op 4 (protocol v51), 4 user languages per report:
        one {"index", "code", "tag", "override"} per filled user language, in index
        order. A new language has the fixed code of its index (UserLang.slot_code()),
        an override its built-in's code. (None, why) when a reply is bad."""
        count = self.user_lang_count
        entries, first = [], 0
        while first < count:
            page = self._lang_set_cmd(LangSet.OP_USER_LANGS, first & 0xFF, first >> 8)
            if page is None or page[3] != first:
                return None, f"page at {first} failed"
            want = min(LangSet.USER_LANGS_PER_REPORT, count - first)
            size = LangSet.USER_LANG_ENTRY_BYTES
            if page[4] != count or page[5] != want or len(page) < 6 + want * size:
                return None, f"bad page at {first}"
            for i in range(want):
                raw = bytes(page[6 + i * size:6 + (i + 1) * size])
                flags = raw[0]
                if not flags & LangSet.USER_LANG_FILLED:
                    if any(raw):
                        return None, f"user language {first + i}: an empty entry with data"
                    continue
                override = bool(flags & LangSet.USER_LANG_OVERRIDE)
                codes = self._codes(raw[1:5], 1)
                tag = lang_sets.tag_from_record(raw[5:14])
                if codes is None or tag is None:
                    return None, f"user language {first + i}: bad code or tag"
                if not override and codes[0] != UserLang.slot_code(first + i):
                    return None, f"user language {first + i}: code {codes[0]} is not its own"
                entries.append({"index": first + i, "code": codes[0], "tag": tag,
                                "override": override})
            first += want
        return entries, None

    def lang_tag(self, code: str) -> str:
        """The language tag of a code ("haw-US" for "hwUS"), from the keyboard from
        protocol 47; below it, or for a code it did not tag, "xx-YY" from the code."""
        return self.lang_tags.get(code) or f"{code[:2]}-{code[2:]}"

    def user_lang_tag(self, code: str | None) -> str | None:
        """The tag of a language code that the keyboard takes from a user language, None
        for a built-in. An override is known from protocol 51 (cmd 53 op 4)."""
        if code in self._override_tags:
            return self._override_tags[code]
        return self.lang_tags.get(code) if UserLang.is_slot_code(self._to_device.get(code, code)) \
            else None

    def _read_lang_tags(self, version: int, count: int):
        """(built-in tags + slot tags, None) from cmd 53 op 3, with op 2 pages when this
        host does not have the set's tags; (None, why) when a reply is bad."""
        reply = self._lang_set_cmd(LangSet.OP_TAG_INFO)
        if reply is None or len(reply) < 12:
            return None, "no tag info reply"
        if (int.from_bytes(bytes(reply[3:5]), "little") != version
                or int.from_bytes(bytes(reply[9:11]), "little") != count):
            return None, "tag info names another language set"
        crc = int.from_bytes(bytes(reply[5:9]), "little")
        n_slots = reply[11]
        slots = [lang_sets.tag_from_record(reply[12 + i * 9:21 + i * 9]) for i in range(n_slots)]
        if len(reply) < 12 + n_slots * 9 or None in slots:
            return None, "bad slot tags"
        builtins = lang_sets.known_tags(version, crc, count)
        if builtins is None and self._paged_tags is not None and self._paged_tags[0] == (version, crc, count):
            builtins = list(self._paged_tags[1])   # read before: a relist costs one report
        if builtins is None:
            builtins = []
            while len(builtins) < count:
                first = len(builtins)
                page = self._lang_set_cmd(LangSet.OP_TAGS, first & 0xFF, first >> 8)
                if page is None or int.from_bytes(bytes(page[3:5]), "little") != first:
                    return None, f"tag page at {first} failed"
                want = min(LangSet.TAGS_PER_REPORT, count - first)
                if page[5] != want or len(page) < 6 + want * 9:
                    return None, f"bad tag page at {first}"
                tags = [lang_sets.tag_from_record(page[6 + i * 9:15 + i * 9]) for i in range(want)]
                if None in tags:
                    return None, f"bad tag page at {first}"
                builtins += tags
            if lang_sets.tag_crc32(builtins) != crc:
                return None, "tags do not match their CRC"
            self._paged_tags = ((version, crc, count), list(builtins))
        return builtins + slots, None

    def _enumerate_lang_packed(self) -> tuple[bool, str]:
        """Read the language list as packed (lang_idx, country_idx) byte pairs.

        Each HID report starts with the "P<cmd>." header; the payload is a count
        byte, then two index bytes per language. The count ends the read
        deterministically (no read timeout). Binary: do not decode or strip.
        """
        # 100 ms timeouts: Windows delivers HID input reports on a ~16 ms timer
        # tick, so 15 ms reads intermittently miss the multi-report list there.
        result, reply = self.hid.send_and_read_validate(
            compose_cmd(Cmd.GET_LANG_LIST_PACKED), 100,
            expect(Cmd.GET_LANG_LIST_PACKED))
        # reply[2] is the ACK ('.') / NACK ('!') marker; anything else => unsupported.
        if not result or len(reply) < 4 or reply[2] != ord('.'):
            return False, "Could not receive packed language list."

        data = bytearray(reply[3:])
        # The count is one byte, and 2 bytes LE from protocol 49 (LANG16_MIN_PROTOCOL).
        count_bytes = 2 if self.supports("lang16") else 1
        if len(data) < count_bytes:
            return False, "Could not receive packed language list."
        count = int.from_bytes(bytes(data[:count_bytes]), "little")
        if count > MAX_LANG_COUNT:
            return False, f"Packed language list reports {count} languages (at most {MAX_LANG_COUNT})."
        total = count_bytes + 2 * count  # count + 2 bytes per language
        while len(data) < total and result:
            result, reply = self.hid.read(100)
            # A timeout returns (True, b'') and a NACK/garbage continuation has
            # no valid "P<cmd>." header — break either way so a device that
            # stops mid-list can't spin this worker-thread loop forever; the
            # truncation check below then reports the failure.
            if not result or len(reply) < 4 or reply[2] != ord('.'):
                break
            data += reply[3:]

        if len(data) < total:
            return False, "Truncated packed language list."
        # Decode tolerantly: an index this (possibly older) host doesn't know about
        # is logged and skipped rather than discarding the whole list.
        skipped: list[tuple[int, int, int]] = []
        self.all_languages = _decode_lang_pairs(
            data[count_bytes:total], count,
            on_skip=lambda pos, li, ci: skipped.append((pos, li, ci)))
        self._lang_skipped = sorted(pos for pos, _li, _ci in skipped)
        for pos, li, ci in skipped:
            logging.warning(
                "Skipping unsupported packed language at position %d "
                "(lang_idx=%d, country_idx=%d) - update PolyHost to recognise it",
                pos, li, ci)
        if not self.all_languages:
            return False, "Could not decode packed language list (no known languages)."
        return True, "".join(self.all_languages)

    def get_lang_list(self) -> list:
        return self.all_languages

    def get_current_lang(self) -> str:
        return self.current_lang

    def change_language(self, lang: str) -> tuple[bool, str]:
        """
        Send command to change the language to the specified index
        :param lang: 4 letter str which must be in the list of languages.
        :return:
            - result (:py:class:`bool`) True on successful language change.
            - lang_code (:py:class:`str`) The 4 letter language code as str in use.
        """
        if lang not in self.all_languages:
            return False, f"Language '{lang}' not present on PolyKybd"

        result, msg = self.hid.send_and_read_validate(
            compose_cmd_str(Cmd.CHANGE_LANG, self._to_device.get(lang, lang)), 100,
            expect(Cmd.CHANGE_LANG))
        msg = msg.decode().strip('\x00')
        # The prefix check only matches "P\x09" — byte 2 carries the ACK ('.')
        # vs NACK ('!') marker, so a NACK must not be reported as success.
        if not result or len(msg) < 3 or msg[2] != '.':
            return False, f"Could not change to {lang} ({msg})"

        self.log.info("Language changed to %s (%s).", lang, msg)
        return True, lang

    def send_overlay_mapping(self, from_to: dict, reset: bool = False,
                             show: bool = False, dim=frozenset(),
                             no_legend=frozenset()) -> tuple[bool, str]:
        """Program the display-position -> pool-slot table on the keyboard.

        Protocol v12+: SEND_OVERLAY_MAPPING_W (cmd 33) with the value width per
        report. Pairs are grouped by the width they NEED, max(bits(from),
        bits(to)): 8 bits = 30 pairs/report, 9 = 27, 10 = 24, 11 = 22. Variants
        0..10 fit in 10 bits; only high GUI combos need 11.

        Older firmware: fixed-10-bit SEND_OVERLAY_MAPPING (cmd 21), GUI-combo
        positions dropped (GUI_COMBO_MODIFIERS_MIN_PROTOCOL).

        ``reset`` / ``show`` (v21+, "mapping_flags"): flag bits in the width byte;
        reset on the first report runs prepare first, show on the last enables.

        ``dim`` (v23+, "mapping_dim"): positions drawn dimmed. The flag covers a
        whole report, so dimmed and plain pairs go in separate reports.

        ``no_legend`` (v25+, "mapping_no_legend"): positions drawn without the
        key legend; their `to` is offset by the pool capacity, in the plain
        reports. Below each gate the set is ignored and pairs go out plain.
        """
        if (reset or show) and not (self.supports("mapping_flags") and from_to):
            return False, "mapping flags need protocol v21 and at least one pair"
        if self.supports("gui_combo_modifiers"):
            if dim and not self.supports("mapping_dim"):
                dim = frozenset()
            if no_legend and not self.supports("mapping_no_legend"):
                no_legend = frozenset()
            return self._send_overlay_mapping_sized(from_to, reset, show, dim, no_legend)
        return self._send_overlay_mapping_legacy(from_to)

    def _send_overlay_mapping_sized(self, from_to: dict, reset: bool = False,
                                    show: bool = False, dim=frozenset(),
                                    no_legend=frozenset()) -> tuple[bool, str]:
        data_bytes = self.device_settings.OVERLAY_MAPPING_W_DATA_BYTES
        # A no-legend pair rides in the plain reports: its `to` is offset by the
        # pool capacity (MAPPING_NO_LEGEND_MIN_PROTOCOL), and the width planner
        # gives it 11 bits only when the offset value needs them.
        offset = self.device_settings.OVERLAY_MAPPING_CAPACITY
        wire = {f: t + offset if f in no_legend else t for f, t in from_to.items()}
        plain = {f: t for f, t in wire.items() if f not in dim}
        dimmed = {f: t for f, t in wire.items() if f in dim}
        reports = ([(w, p, 0) for w, p in plan_mapping_reports(plain, data_bytes)]
                   + [(w, p, MAPPING_FLAG_DIM) for w, p in plan_mapping_reports(dimmed, data_bytes)])
        num_msgs = 0
        for r, (width, pairs, dim_flag) in enumerate(reports):
            flags = (dim_flag
                     | (MAPPING_FLAG_RESET if reset and r == 0 else 0)
                     | (MAPPING_FLAG_SHOW if show and r == len(reports) - 1 else 0))
            cmd = compose_cmd(Cmd.SEND_OVERLAY_MAPPING_W, width | flags)
            msg = cmd + pack_report(pairs, data_bytes, width)
            result, err = self.hid.send_multiple(msg)
            num_msgs += 1
            if not result:
                return False, f"Error sending overlay mapping: {err}"
            self.log.debug("send_overlay_mapping: sent %d pairs at %d bits%s",
                           len(pairs), width, " (dimmed)" if dim_flag else "")

        self.log.info("send_overlay_mapping: Sent %d mapping messages (%d pairs)",
                      num_msgs, len(from_to))
        self._last_mapping_msgs = num_msgs
        return True, "Mapping sent"

    def _send_overlay_mapping_legacy(self, from_to: dict) -> tuple[bool, str]:
        """Fixed-10-bit SEND_OVERLAY_MAPPING (cmd 21) for pre-v12 firmware."""
        data_bytes = self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT
        chunk_size = pairs_per_report(data_bytes, 10)
        # A pre-v12 keyboard's flat index space stops at 90*9, so any position for
        # a GUI-combo variant is unaddressable there. The images for those variants
        # were already skipped by send_overlays_mru; drop their mappings to match.
        legacy_limit = self.device_settings.OVERLAY_MAPPING_SLOTS * (LEGACY_MAX_MODIFIER_VALUE + 1)
        pairs = [(f, t) for f, t in from_to.items() if f < legacy_limit]
        dropped = len(from_to) - len(pairs)
        if dropped:
            self.log.debug("send_overlay_mapping: dropped %d GUI-combo pairs "
                           "(keyboard protocol %s predates them)", dropped, self.protocol_version)

        num_msgs = 0
        for start in range(0, len(pairs), chunk_size):
            chunk = pairs[start:start + chunk_size]
            msg = compose_cmd(Cmd.SEND_OVERLAY_MAPPING) + pack_report(chunk, data_bytes, 10)
            result, err = self.hid.send_multiple(msg)
            num_msgs += 1
            if not result:
                return False, f"Error sending overlay mapping: {err}"
            self.log.debug("send_overlay_mapping: Sent %s", chunk)

        self.log.info("send_overlay_mapping: Sent %d mapping messages (%d pairs, legacy 10-bit)",
                      num_msgs, len(pairs))
        self._last_mapping_msgs = num_msgs
        # SEND_OVERLAY_MAPPING (cmd 21) is silent since protocol v3 — like the
        # other bulk overlay commands there is no per-chunk ACK, so nothing to
        # read or drain here. (The old per-chunk ACK arrived only after the
        # firmware's blocking UART bridge to the slave; escaped ACKs were the
        # main source of stale replies poisoning later commands' reads.)

        return True, "Mapping sent"

    def send_overlays(self, filenames: list, cancel: threading.Event | None = None) -> bool:
        """Send an overlay set with no reuse from previous sends.

        For the manual paths (tray "send shortcuts", ``overlay send``); window
        tracking uses :meth:`send_overlays_mru` with the persistent cache.

        A wrapper over the MRU send with a THROWAWAY cache. It cannot skip the
        mapping: the firmware's identity default covers only the first
        NUM_OVERLAY_SLOTS (600) of the 810 (slot, variant) indices, so high
        modifier variants would fold onto pool slot 0.
        """
        # Validate before delegating so a cancelled or unreadable request touches
        # the device zero times, as this entry point always has. send_overlays_mru
        # issues prepare_for_mru_send() (mirror + mapping/usage reset) up front, so
        # without this a bad filename would clear the keyboard's current mapping and
        # leave the keycaps blank before failing.
        if cancel is not None and cancel.is_set():
            return False
        for filename in filenames:
            if not ImageConverter(self.device_settings).open(filename):
                self.log.warning("Unable to read %s", filename)
                return False
        return self.send_overlays_mru(
            filenames, OverlayMRUCache(self.device_settings.OVERLAY_MAPPING_CAPACITY), cancel)

    def send_smallest_overlay(self, keycode: int, modifier: Modifier, mapping: dict,
                              clean_slot: bool = True) -> int:
        """Returns the number of HID messages sent, or -1 on a send failure.

        ``clean_slot`` False means the destination still holds an older image
        (a reused MRU pool slot, see OverlayMRUCache.slot_is_clean). Only the
        encodings that write the whole frame are used then: RLE, or plain with
        every segment sent. ROI writes only its rectangle and plain skips
        all-zero segments, so either would leave the old image showing around
        the new one."""
        ov = mapping[keycode]
        if not clean_slot:
            plain_msgs = self.device_settings.OVERLAY_PLAIN_DATA_REPORT_COUNT
            self._count_alternatives(ov)
            if ov.compressed_msgs <= plain_msgs:
                self.stat_best += ov.compressed_msgs
                self.stat_chosen["rle"] += 1
                return self.send_overlay_for_keycode_compressed(keycode, modifier, mapping)
            self.stat_best += plain_msgs
            self.stat_chosen["plain"] += 1
            return self.send_overlay_for_keycode(keycode, modifier, mapping, skip_empty=False)
        smallest = min(ov.all_msgs, ov.compressed_msgs,
                       ov.roi_msgs, ov.compressed_roi_msgs)
        self._count_encoding(ov, smallest)

        if smallest == ov.roi_msgs:
            self.log.debug_detailed(
                "send_smallest_overlay: Sending keycode 0x%x (mod 0x%x) as uncompressed ROI", keycode, modifier.value)
            return self.send_overlay_roi_for_keycode(keycode, modifier, mapping, False)
        elif smallest == ov.compressed_msgs:
            self.log.debug_detailed(
                "send_smallest_overlay: Sending keycode 0x%x (mod 0x%x) as compressed overlay", keycode, modifier.value)
            return self.send_overlay_for_keycode_compressed(keycode, modifier, mapping)
        elif smallest == ov.compressed_roi_msgs:
            self.log.debug_detailed(
                "send_smallest_overlay: Sending keycode 0x%x (mod 0x%x) as compressed ROI", keycode, modifier.value)
            return self.send_overlay_roi_for_keycode(keycode, modifier, mapping, True)
        else:
            self.log.debug_detailed(
                "send_smallest_overlay: Sending keycode 0x%x (mod 0x%x) as plain overlay", keycode, modifier.value)
            return self.send_overlay_for_keycode(keycode, modifier, mapping)

    def _count_alternatives(self, ov) -> None:
        """What one image WOULD have cost in each older encoding. Counted for
        every image sent, however it went out (PRC and icon fills included), so
        the "if plain / rle / roi / rle-roi" figures compare like with like."""
        self.stat_plain += ov.all_msgs
        self.stat_comp += ov.compressed_msgs
        self.stat_roi += ov.roi_msgs
        self.stat_croi += ov.compressed_roi_msgs

    def _count_encoding(self, ov, smallest: int) -> None:
        """Add one image to the encoding statistics.

        Mirrors send_smallest_overlay's tie order (ROI, RLE, RLE-ROI, plain) so
        the chosen-encoding counts match what actually went out. An ROI image
        with no ROI falls back to RLE in send_overlay_roi_for_keycode; that
        case is counted as RLE here too."""
        self._count_alternatives(ov)
        self.stat_best += smallest
        # getattr: statistics must never break a send, whatever object the
        # caller hands in.
        has_roi = bool(getattr(ov, "roi", True))
        if smallest == ov.roi_msgs:
            kind = "roi" if has_roi else "rle"
        elif smallest == ov.compressed_msgs:
            kind = "rle"
        elif smallest == ov.compressed_roi_msgs:
            kind = "rle-roi" if has_roi else "rle"
        else:
            kind = "plain"
        self.stat_chosen[kind] += 1

    # (content_version, {packed frame: icon id}) of the shipped icons.plyi, loaded
    # once per process. (None, {}) when no library ships or it fails to parse.
    _icon_library_cache = None

    @classmethod
    def _shipped_icon_library(cls):
        if cls._icon_library_cache is None:
            from polyhost.services import icon_library
            from polyhost.services.fontpack_bundle import res_dir
            try:
                cls._icon_library_cache = icon_library.frame_index(
                    (res_dir() / "icons.plyi").read_bytes())
            except (OSError, ValueError):
                cls._icon_library_cache = (None, {})
        return cls._icon_library_cache

    def _icon_fill_index(self) -> dict | None:
        """{packed frame: icon id} when this keyboard can fill from the library,
        else None.

        ⚠️ Only when the keyboard reports EXACTLY the shipped icon bundle version.
        An id names a glyph only within one bundle, and the version the keyboard
        reports is min(master, slave), so equal means both halves hold these
        glyphs. Any other version (none, older, a different build) uploads
        everything, and the font-pack autocheck flashes the shipped bundle."""
        if not self.supports("overlay_icons"):
            return None
        from polyhost.services import icon_library
        version, index = self._shipped_icon_library()
        if not index:
            return None
        device = (getattr(self, "fontpack_bundle_versions", None) or {}).get(icon_library.BUNDLE_ID, 0)
        return index if device == version else None

    def _send_icon_fills(self, pairs: dict) -> tuple[int, list]:
        """Send {pool slot: icon id} as cmd 42 reports.

        Returns (reports sent, pool slots to upload as bitmaps instead), or
        (-1, []) on a HID failure. A report the keyboard refuses (or never
        answers) names the first pair it did not apply; that pair, the rest of
        its report and every later report go back to the caller as uploads."""
        data_bytes = self.device_settings.OVERLAY_MAPPING_W_DATA_BYTES
        # ⚠️ Icon ids are not bounded by the pool: the shipped library has ids
        # up to 3426 (content v9), which need 12 bits; the key mapping's 11-bit
        # limit would abort the switch. The firmware accepts
        # 8..16 (OVERLAY_MAP_WIDTH_MAX, both halves, since cmd 42 exists).
        reports = plan_mapping_reports(pairs, data_bytes, max_width=ICON_FILL_MAX_WIDTH)
        sent = 0
        for r, (width, report_pairs) in enumerate(reports):
            msg = compose_cmd(Cmd.FILL_POOL_FROM_ICON, width) + pack_report(report_pairs, data_bytes, width)
            result, reply = self.hid.send_and_read_validate(msg, 500, expect(Cmd.FILL_POOL_FROM_ICON))
            sent += 1
            if result and len(reply) > 2 and reply[2:3] == b".":
                continue
            if not result and reply == bytearray("No Interface", "utf-8"):
                return -1, []
            # '!' names the first unapplied pair in reply[3]; a missing or
            # malformed reply is pair 0. Clamped: the keyboard counts padding too.
            first = reply[3] if result and len(reply) > 3 and reply[2:3] == b"!" else 0
            first = min(first, len(report_pairs))
            refused = [slot for slot, _ in report_pairs[first:]]
            for _, later in reports[r + 1:]:
                refused += [slot for slot, _ in later]
            self.log.warning("Icon library fill refused at pair %d of report %d; "
                             "uploading %d image(s) as bitmaps", first, r, len(refused))
            return sent, refused
        return sent, []

    def _send_prc_report(self, records: bytes) -> bool:
        """One cmd 41 report carrying ``records`` (see device/prc_packing.py)."""
        result, msg = self.hid.send_multiple(compose_cmd(Cmd.SEND_PRC_OVERLAY) + records)
        if not result:
            self.log.error("Error sending PRC-coded overlay report (%s)", msg)
        return result

    def send_overlay_roi_for_keycode(self, keycode: int, modifier: Modifier, mapping: dict, compressed: bool) -> int:
        overlay = mapping[keycode]
        if not overlay.roi:
            return self.send_overlay_for_keycode_compressed(keycode, modifier, mapping)

        hdr = compose_roi_header(
            Cmd.START_ROI_OVERLAY, keycode, modifier, overlay, compressed)
        buffer = overlay.compressed_roi_bytes if compressed else overlay.roi_bytes
        num_msgs = overlay.compressed_roi_msgs if compressed else overlay.roi_msgs
        num_bytes = len(buffer)
        start = 0
        end = self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT - \
            self.device_settings.OVERLAY_CMD_BYTES_ROI_ONCE
        for msg_num in range(0, num_msgs):
            cmd = hdr if msg_num == 0 else compose_cmd(Cmd.SEND_ROI_OVERLAY)
            data = cmd + buffer[start:end]
            start = end
            end = min(end + self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT, num_bytes)
            result, msg = self.hid.send_multiple(data)
            if not result:
                self.log.error(
                    "Error sending roi overlay message %d/%d (%s)", msg_num+1, msg_num, msg)
                return -1

        return num_msgs

    def send_overlay_for_keycode(self, keycode: int, modifier: Modifier, mapping: dict, skip_empty: bool = True) -> int:
        overlay = mapping[keycode]
        msg_cnt = 0
        max_msgs = self.device_settings.OVERLAY_PLAIN_DATA_REPORT_COUNT
        for msg_num in range(0, max_msgs):
            # The plain-overlay header is encoded for the DEVICE's protocol (the
            # one core command whose format changed). Protocol 11+: modifier (low
            # nibble, 0..8) and segment (high nibble, 0..5) share one byte, so a
            # 60-byte segment fits the 64-byte report. Pre-v11: two header bytes
            # (the last data byte overran the report, reproduced for old firmware).
            # A NEWER protocol gets our newest form.
            if (self.protocol_version or 0) >= OVERLAY_PACKED_HEADER_MIN_PROTOCOL:
                cmd = compose_cmd(Cmd.SEND_OVERLAY, keycode,
                                  (msg_num << 4) | modifier.value)
            else:
                cmd = compose_cmd(Cmd.SEND_OVERLAY, keycode,
                                  modifier.value, msg_num)
            from_idx = msg_num * self.device_settings.OVERLAY_PLAIN_DATA_BYTES_PER_REPORT
            to_idx = from_idx + self.device_settings.OVERLAY_PLAIN_DATA_BYTES_PER_REPORT
            data = overlay.all_bytes[from_idx:to_idx]
            if skip_empty and msg_num+1 != max_msgs and all(b == 0 for b in data):
                continue
            result, msg = self.hid.send_multiple(cmd + data)
            if not result:
                self.log.error(
                    "Error sending plain overlay message %d/%d (%s)", msg_num + 1, msg_num, msg)
                return -1
            msg_cnt += 1

        return msg_cnt

    def send_overlay_for_keycode_compressed(self, keycode: int, modifier: Modifier, mapping: dict) -> int:
        overlay = mapping[keycode]
        hdr = compose_cmd(Cmd.START_COMPRESSED_OVERLAY,
                          keycode, modifier.value)
        num_bytes = len(overlay.compressed_bytes)
        start = 0
        end = self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT - \
            self.device_settings.OVERLAY_CMD_BYTES_COMPRESSED_ONCE
        for msg_num in range(0, overlay.compressed_msgs):
            cmd = hdr if msg_num == 0 else compose_cmd(
                Cmd.SEND_COMPRESSED_OVERLAY)
            data = cmd + overlay.compressed_bytes[start:end]
            start = end
            end = min(end + self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT, num_bytes)
            result, msg = self.hid.send_multiple(data)
            if not result:
                self.log.error(
                    "Error sending compressed overlay message %d/%d (%s)", msg_num + 1, msg_num, msg)
                return -1

        return overlay.compressed_msgs

    def send_overlays_mru(self, filenames: list, cache: OverlayMRUCache,
                          cancel: threading.Event | None = None,
                          synthetic: dict | None = None) -> bool:
        """
        Send only overlay images not already in the keyboard's MRU pool, then
        update the display-position → pool-slot mapping in one command.
        Does NOT call reset_overlays_and_usage (cached images must be preserved).

        `synthetic` maps a pseudo-filename in `filenames` to an already-built
        converter (device/synthetic_overlay.py). The CALLER builds it on its own
        thread: building may use the network, and this runs on the HID worker.

        Every device call is timed (HidHelper.measure); see _log_switch_stats.
        """
        t_start = time.perf_counter()
        measure = getattr(self.hid, "measure", None)
        meter = measure() if measure is not None else IoMeter()
        try:
            return self._send_overlays_mru(filenames, cache, cancel, synthetic, meter, t_start)
        finally:
            stop = getattr(self.hid, "stop_measuring", None)
            if stop is not None:
                stop()

    def _send_overlays_mru(self, filenames: list, cache: OverlayMRUCache,
                           cancel: threading.Event | None, synthetic: dict | None,
                           meter: IoMeter, t_start: float) -> bool:
        import os
        stats_before = (self.stat_plain, self.stat_comp, self.stat_roi,
                        self.stat_croi, self.stat_best, dict(self.stat_chosen))
        pauses = 0
        pause_s = 0.0
        hid_msg_counter = 0
        hid_msg_counter_old = 0
        # The rate-limit pause (every MAX_MSG_BEFORE_DELAY image reports, sleep
        # DELAY_TIME_AFTER_MAX_MSG) keeps the keyboard responsive to typing
        # while a burst of images arrives. It is most of a cold switch's wall
        # time; see docs/FUTURE_WORK.md before shortening or skipping it.
        MAX_MSG_BEFORE_DELAY = self.poly_settings.get("max_hid_message_before_delay")
        DELAY_TIME_AFTER_MAX_MSG = self.poly_settings.get("delay_time_after_max_hid_messages")

        display_to_pool: dict[int, int] = {}
        # Positions whose LAST source is an underlay (a browser's file under a
        # website's, handler/common.Underlay): the keyboard draws them dimmed.
        # Last-one-wins like the mapping itself, so a site cell on the same key
        # and modifier takes the position back to full strength. ESC is never
        # dimmed: it carries the program mark, which names the app the board is
        # showing and must stay readable whichever source drew it.
        dim_positions: set[int] = set()
        # Positions whose LAST source lists the key in its "polykybd-no-legend" PNG
        # chunk (ImageConverter.no_legend): drawn without the key legend (v25).
        no_legend_positions: set[int] = set()

        # Decode EVERY file before touching the device. prepare_for_mru_send()
        # resets the firmware's mapping + usage bits, so issuing it first meant an
        # unreadable file blanked the keycaps and then returned False, leaving the
        # keyboard with no overlays until the next program switch. Validating up
        # front makes a bad request a no-op on the device.
        synthetic = synthetic or {}
        # Images per physical key (device/key_images.py) need v40: older firmware
        # ignores their mapping, so they are not uploaded there at all.
        if not self.supports("key_overlay"):
            skipped = [f for f in filenames if key_images.is_key_image_file(f)]
            if skipped:
                self.log.info("%s need firmware protocol v%d; not sent.",
                              ", ".join(map(str, skipped)), KEY_OVERLAY_MIN_PROTOCOL)
                filenames = [f for f in filenames if not key_images.is_key_image_file(f)]
        converters = []
        for filename in filenames:
            self.log.info("Send Overlay MRU '%s'...", filename)
            if filename in synthetic:
                converters.append(synthetic[filename])
                continue
            if key_images.is_key_image_file(filename):
                # Images per physical key (v40); dropped above on older firmware.
                converter = key_images.KeyImageConverter(self.device_settings)
            else:
                converter = ImageConverter(self.device_settings)
            if not converter.open(filename):
                self.log.warning("Unable to read %s", filename)
                return False
            converters.append(converter)

        # Cancellation is also checked here, before the first write, so a
        # superseded send costs the device nothing at all.
        if cancel is not None and cancel.is_set():
            self.log.debug_detailed("send_overlays_mru cancelled before prepare")
            return False

        # The prepare step (mirror + mapping/usage reset) must reach the keyboard
        # before the first IMAGE: an upload into a slot the old mapping still
        # shows would appear on the old key. On v21+ it is sent lazily, right
        # before the first image report, and a switch that uploads nothing (a
        # warm one) never sends it at all: the reset rides on its first mapping
        # report instead (MAPPING_FLAG_RESET).
        mapping_flags = self.supports("mapping_flags")
        prepared = False
        control = 0

        def ensure_prepared() -> bool:
            nonlocal prepared, control
            if prepared:
                return True
            ok, msg = self.prepare_for_mru_send()
            control += 1
            if not ok:
                # Without the mirror+reset the firmware may still hold the previous
                # program's mapping/usage bits — sending against that state would
                # redirect display positions to the wrong pool slots.
                self.log.warning("send_overlays_mru: prepare failed: %s", msg)
                return False
            prepared = True
            return True

        if not mapping_flags and not ensure_prepared():
            return False

        # On cancel we bail before send_overlay_mapping / record_transferred_mapping
        # / enable_overlays. Once the prepare step has run, the firmware is reset
        # to identity, so an aborted send leaves overlays disabled — safe, because
        # the superseding send immediately follows. On v21+ a cancel before the
        # first image leaves the previous app's overlays as they were. Slots already
        # allocated via get_or_allocate for images that WERE sent stay in the
        # cache; only the mapping commit is skipped.
        gui_combos = self.supports("gui_combo_modifiers")
        # PRC-coded images (protocol v19+): an image whose record fits one
        # report goes into a shared cmd 41 report instead of its own upload. That
        # is never more reports than the best older encoding (at least one), and
        # two small images share one. Larger images keep the old encodings.
        packer = None
        if self.supports("prc_overlay"):
            packer = PrcReportPacker(lambda records: ensure_prepared() and self._send_prc_report(records),
                                     self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT, cache)
        # Icon library fills (protocol v20+): an image whose exact pixels are an
        # icon in the keyboard's library goes out as a (pool slot, icon id) pair,
        # 27 per report, instead of an upload. Queued here and sent before the
        # mapping; a pair the keyboard refuses falls back to `upload()` below.
        icon_index = self._icon_fill_index()
        fills: dict[int, tuple] = {}        # pool slot -> (icon id, kc, mod, overlay)

        def discard_all():
            """Every path that gives up before the mapping commit: forget the
            slots whose images never reached the keyboard (see prc_packing)."""
            if packer is not None:
                packer.discard()
            for slot in reversed(list(fills)):
                cache.forget_slot(slot)
            fills.clear()

        clean_slots: dict[int, bool] = {}   # pool slot -> never written before this upload

        def upload(pool_slot, pool_kc, pool_mod, overlay_data) -> int:
            """One image the old way: a PRC record, or the smallest older
            encoding. Returns the reports sent, or -1."""
            sent = 0
            if pool_slot in fills:
                sent = flush_fills()      # a queued fill for this slot must land first
                if sent < 0:
                    return -1
            record = None
            if packer is not None:
                record = prc_record(overlay_data, pool_kc, pool_mod.value,
                                    self.device_settings.MAX_PAYLOAD_BYTES_PER_REPORT)
            if record is not None:
                added = packer.add(record, pool_slot)
                if added >= 0:
                    self.stat_chosen["prc"] += 1
                    self._count_alternatives(overlay_data)
                return -1 if added < 0 else sent + added
            if packer is not None and packer.holds(pool_slot):
                flushed = packer.flush()
                if flushed < 0:
                    return -1
                sent += flushed
            if not ensure_prepared():
                return -1
            old = self.send_smallest_overlay(pool_kc, pool_mod, {pool_kc: overlay_data},
                                             clean_slot=clean_slots.get(pool_slot, False))
            return -1 if old < 0 else sent + old

        def flush_fills() -> int:
            """Send the queued fills; upload whatever the keyboard refused.
            Returns the reports sent, or -1."""
            if not fills:
                return 0
            pending = dict(fills)
            fills.clear()
            sent, refused = (self._send_icon_fills({slot: v[0] for slot, v in pending.items()})
                             if ensure_prepared() else (-1, []))
            if sent < 0:
                for slot in reversed(list(pending)):
                    cache.forget_slot(slot)
                return -1
            self.stat_chosen["fill"] += len(pending) - len(refused)
            for slot, (_, _, _, ov) in pending.items():
                if slot not in refused:
                    self._count_alternatives(ov)
            for i, slot in enumerate(refused):
                _, kc, mod, ov = pending[slot]
                more = upload(slot, kc, mod, ov)
                if more < 0:
                    # `pending` is out of `fills` already, so discard_all()
                    # cannot see these: forget this slot and the ones after it,
                    # whose images never reached the keyboard.
                    for s in reversed(refused[i:]):
                        cache.forget_slot(s)
                    return -1
                sent += more
            return sent

        with cache.batch():
            # zip, not `for converter in converters`: a bare loop leaves
            # `filename` at the LAST decoded entry, and the cache key names the
            # file. The lists are parallel (a failed open() returns early).
            # Pairs already claimed. A SYNTHETIC source skips a pair a real
            # template draws, so the template takes priority and no upload is
            # wasted. Real sources keep last-one-wins.
            covered: set[tuple[int, int]] = set()
            # What each source ended up drawing, for the summary below, and what
            # it OFFERED and lost -- a source that draws nothing is otherwise
            # absent from the summary, which reads exactly like one that was
            # never fetched.
            per_source: dict[str, list] = {}
            deferred: dict[str, list] = {}
            pool_full: list = []    # keys left blank: the switch filled the pool
            uploaded = 0

            # Every image of the switch, extracted ONCE: the claim pass below
            # needs them all before the first allocation, and the send loop
            # reuses them rather than rendering twice.
            extracted: list[tuple[str, object, bool, bool, list]] = []
            for filename, converter in zip(filenames, converters):
                maps = []
                for modifier in Modifier:
                    # A pre-v12 keyboard folds any GUI+x onto the bare-GUI
                    # variant and has no flat index space above 90*9, so an
                    # image staged for one of those variants could never be
                    # addressed. Skip them rather than upload into nowhere.
                    if not gui_combos and modifier.value > LEGACY_MAX_MODIFIER_VALUE:
                        continue
                    overlay_map = converter.extract_overlays(modifier)
                    # Checked per extraction, as the send loop did before this
                    # pass existed: a newer switch must not wait for this one to
                    # convert every remaining image. Nothing is allocated yet.
                    if cancel is not None and cancel.is_set():
                        self.log.debug_detailed("send_overlays_mru cancelled during extraction")
                        return False
                    if overlay_map:
                        maps.append((modifier, overlay_map))
                # An image that is the SAME under every modifier is keyed ONCE,
                # so the variants after the first are cache hits that upload
                # nothing -- see synthetic_overlay.program_converter.
                extracted.append((filename, converter, filename in synthetic,
                                  getattr(converter, "modifier_invariant", False), maps))

            # ⚠️ Claim every image the pool already holds BEFORE allocating any
            # new one (overlay_cache.claim), so a new image can only evict a slot
            # this switch does not want. Same rules as the loop below: a
            # synthetic source does not draw a key a template already covers,
            # and a later source wins a key. ⚠️ Only the image a key ENDS UP
            # showing is claimed: claiming one a later source replaces would hold
            # a slot nothing shows, and on a full pool leave a new image's key
            # blank (review, CodeRabbit).
            final: dict[tuple[int, int], tuple] = {}
            for filename, converter, source_is_synthetic, invariant, maps in extracted:
                for modifier, overlay_map in maps:
                    for keycode, overlay_data in overlay_map.items():
                        position = _overlay_position(converter, modifier, keycode)
                        if source_is_synthetic and position in final:
                            continue
                        key_modifier = MODIFIER_ANY if invariant else modifier.value
                        final[position] = ((os.path.basename(filename), key_modifier, keycode),
                                           overlay_data.all_bytes)
            for content_key, image in final.values():
                cache.claim(content_key, image)

            for filename, converter, source_is_synthetic, invariant, maps in extracted:
                for modifier, overlay_map in maps:

                    for keycode, overlay_data in overlay_map.items():
                        if cancel is not None and cancel.is_set():
                            self.log.debug_detailed("send_overlays_mru cancelled")
                            discard_all()
                            return False
                        position = _overlay_position(converter, modifier, keycode)
                        if source_is_synthetic and position in covered:
                            self.log.debug_detailed(
                                "%s: 0x%x/%s is drawn by a template already",
                                filename, keycode, modifier)
                            deferred.setdefault(filename, []).append((keycode, modifier))
                            continue
                        covered.add(position)
                        key_modifier = MODIFIER_ANY if invariant else modifier.value
                        content_key = (os.path.basename(filename), key_modifier, keycode)
                        pool_slot, is_hit = cache.get_or_allocate(content_key, filename, overlay_data.all_bytes)
                        if pool_slot is None:
                            # The pool is full of this switch's own images. The
                            # key stays blank rather than borrowing a slot an
                            # earlier key still shows (overlay_cache.get_or_allocate).
                            # ⚠️ Blank, not the picture an EARLIER source of this
                            # switch put on the same key: a later source overrides
                            # it (last one wins), so keeping it would show e.g. the
                            # browser's icon under a website's shortcut.
                            refused_idx = _display_position(cache, converter, modifier, keycode)
                            display_to_pool.pop(refused_idx, None)
                            dim_positions.discard(refused_idx)
                            no_legend_positions.discard(refused_idx)
                            covered.discard(position)
                            pool_full.append((filename, keycode, modifier))
                            continue

                        if not is_hit:
                            # Read before the upload marks it: a slot reused
                            # within this switch is dirty by then too.
                            clean_slots[pool_slot] = cache.slot_is_clean(pool_slot)
                            cache.mark_written(pool_slot)
                            pool_kc, pool_mod = cache.pool_slot_to_firmware_address(pool_slot)
                            self.log.debug_detailed(
                                "MRU miss: sending 0x%x/%s to pool slot %d (addr 0x%x/%s)",
                                keycode, modifier, pool_slot, pool_kc, pool_mod)
                            icon_id = (icon_index.get(bytes(overlay_data.all_bytes))
                                       if icon_index else None)
                            if icon_id is not None:
                                # A queued PRC record for a REUSED slot must land
                                # before this fill, or the older image wins.
                                sent = 0
                                if packer is not None and packer.holds(pool_slot):
                                    sent = packer.flush()
                                if sent >= 0:
                                    fills[pool_slot] = (icon_id, pool_kc, pool_mod, overlay_data)
                            else:
                                sent = upload(pool_slot, pool_kc, pool_mod, overlay_data)
                            if sent < 0:
                                # Roll back the slot get_or_allocate just
                                # recorded: its image never reached the keyboard,
                                # so leaving the entry would be a permanent stale
                                # MRU hit (the keycap shows whatever really
                                # occupies that slot, and the image is never
                                # re-sent). Then abort before the mapping commit.
                                cache.forget(content_key)
                                discard_all()
                                return False
                            hid_msg_counter += sent
                        else:
                            self.log.debug_detailed(
                                "MRU hit: 0x%x/%s already in pool slot %d", keycode, modifier, pool_slot)

                        display_idx = _display_position(cache, converter, modifier, keycode)
                        display_to_pool[display_idx] = pool_slot
                        if getattr(filename, "underlay", False) and keycode != KeyCode.KC_ESCAPE.value:
                            dim_positions.add(display_idx)
                        else:
                            dim_positions.discard(display_idx)
                        if position in getattr(converter, "no_legend", ()):
                            no_legend_positions.add(display_idx)
                        else:
                            no_legend_positions.discard(display_idx)
                        per_source.setdefault(filename, []).append((keycode, modifier))
                        if not is_hit:
                            uploaded += 1

                        if hid_msg_counter_old < hid_msg_counter - MAX_MSG_BEFORE_DELAY:
                            hid_msg_counter_old = hid_msg_counter
                            pauses += 1
                            t_pause = time.perf_counter()
                            if cancel is not None:
                                if cancel.wait(DELAY_TIME_AFTER_MAX_MSG):
                                    self.log.debug_detailed("send_overlays_mru cancelled during rate-limit pause")
                                    discard_all()
                                    return False
                            else:
                                time.sleep(DELAY_TIME_AFTER_MAX_MSG)
                            pause_s += time.perf_counter() - t_pause

        # The queued icon fills, then the last, partly filled PRC report. Before
        # the cancel re-check below, so a cancel there leaves every allocated
        # slot really uploaded.
        if fills:
            if cancel is not None and cancel.is_set():
                discard_all()
                self.log.debug_detailed("send_overlays_mru cancelled before the icon fills")
                return False
            n_fills = len(fills)
            flushed = flush_fills()
            if flushed < 0:
                discard_all()
                return False
            hid_msg_counter += flushed
            self.log.debug("MRU: %d image(s) filled from the icon library in %d report(s)",
                           n_fills, flushed)
        if packer is not None:
            if cancel is not None and cancel.is_set():
                packer.discard()
                self.log.debug_detailed("send_overlays_mru cancelled before the last PRC report")
                return False
            flushed = packer.flush()
            if flushed < 0:
                return False
            hid_msg_counter += flushed
            if packer.images:
                self.log.debug("MRU: %d image(s) PRC-coded in %d report(s)",
                               packer.images, packer.reports)

        # Counts HID MESSAGES carrying image data (cache misses); a full cache
        # hit is 0 although the mapping and enable still go over HID. ⚠️ Say
        # "message(s)": the summary below counts KEYCAPS, and two lines both
        # reading "N upload(s)" looked contradictory.
        self.log.info("MRU: %d HID message(s) of image data (rest served from "
                      "cache), %d display positions to map",
                      hid_msg_counter, len(display_to_pool))
        if pool_full:
            self.log.warning(
                "MRU: %d key(s) left blank: this switch needs more than %d distinct "
                "images, the keyboard's overlay pool (first: %s 0x%x/%s)",
                len(pool_full), cache.capacity,
                os.path.basename(pool_full[0][0]), pool_full[0][1], pool_full[0][2])

        # Re-check right before the commit: the token can flip after the last
        # pool upload, and committing the mapping then would flash a superseded
        # render (the superseding send repaints everything anyway).
        if cancel is not None and cancel.is_set():
            self.log.debug_detailed("send_overlays_mru cancelled before mapping commit")
            return False

        # v21+: the enable rides on the last mapping report, and the reset on the
        # first one when no image needed it earlier. An empty mapping has no
        # report to carry them, so it takes the separate cmd 11 reports.
        flagged = mapping_flags and bool(display_to_pool)
        if flagged:
            ok, msg = self.send_overlay_mapping(display_to_pool, reset=not prepared, show=True,
                                                dim=dim_positions, no_legend=no_legend_positions)
        elif ensure_prepared():
            ok, msg = self.send_overlay_mapping(display_to_pool, dim=dim_positions,
                                                no_legend=no_legend_positions)
        else:
            return False
        if not ok:
            self.log.warning("send_overlays_mru: mapping failed: %s", msg)
            return False
        cache.record_transferred_mapping(display_to_pool)
        if not flagged:
            self.enable_overlays()
            control += 1
        self._log_overlay_summary(per_source, uploaded, len(display_to_pool), deferred)
        # stat_best counts IMAGE REPORTS sent. send_smallest_overlay adds the
        # older encodings' per image, but the PRC and fill reports only exist in
        # hid_msg_counter, which is every image report of this switch.
        self.stat_best = stats_before[4] + hid_msg_counter
        self._log_switch_stats(stats_before, uploaded, hid_msg_counter,
                               len(display_to_pool), pauses, pause_s,
                               time.perf_counter() - t_start, control,
                               meter=meter, t_start=t_start)
        return True

    def _log_switch_stats(self, before: tuple, uploaded: int, image_msgs: int,
                          positions: int, pauses: int, pause_s: float,
                          wall_s: float, control: int = 2,
                          meter: IoMeter | None = None, t_start: float | None = None) -> None:
        """One INFO line per overlay send, with every report it cost and
        where the time went.

        control = the separate cmd 11 reports (prepare and enable): two before
        protocol v21, none on a warm v21 switch. "if plain" is the cost as
        uncompressed cmd 10 overlays.

        wall = pauses + device + host. "pauses" is the rate-limit sleep
        (docs/FUTURE_WORK.md). "device" is time in HID write/read calls (see
        IoMeter): "write-only" (image and mapping reports; only its median says
        something about the link, on a long switch) and "with reply" (icon
        fills, cmd 42, prepare/enable; mostly keyboard work). "host" is decoding,
        the MRU claim pass, encoding and packing; "before the first report" is
        the host part before any report went out."""
        plain0, comp0, roi0, croi0, best0, chosen0 = before
        chosen = {k: self.stat_chosen[k] - chosen0.get(k, 0) for k in self.stat_chosen}
        mapping = self._last_mapping_msgs
        total = image_msgs + mapping + control
        self.stat_switches += 1
        self.stat_reports_total += total
        meter = meter or IoMeter()
        device_s = meter.total_s
        host_s = max(0.0, wall_s - pause_s - device_s)
        if meter.first_at is not None and t_start is not None:
            prep_s = max(0.0, meter.first_at - t_start)
        else:
            prep_s = host_s
        self.log.info(
            "Overlay switch stats: %d image(s) uploaded [fill %d, prc %d, roi %d, rle-roi %d, rle %d, plain %d], "
            "%d position(s) mapped | reports: image %d + mapping %d + control %d = %d "
            "(if plain: %d, rle: %d, roi: %d, rle-roi: %d) | "
            "wall %.0f ms = %d rate-limit pause(s) %.0f ms + device %.0f ms "
            "(%d call(s), median %.1f ms, max %.1f ms; "
            "write-only %d call(s) %.0f ms, median %.1f ms, max %.1f ms; "
            "with reply %d call(s) %.0f ms, median %.1f ms, max %.1f ms) "
            "+ host %.0f ms (%.0f ms before the first report)",
            uploaded, chosen["fill"], chosen["prc"], chosen["roi"], chosen["rle-roi"], chosen["rle"], chosen["plain"],
            positions, image_msgs, mapping, control, total,
            self.stat_plain - plain0, self.stat_comp - comp0,
            self.stat_roi - roi0, self.stat_croi - croi0,
            wall_s * 1000.0, pauses, pause_s * 1000.0, device_s * 1000.0,
            meter.count, meter.median_s * 1000.0, meter.max_s * 1000.0,
            meter.write.count, meter.write.total_s * 1000.0,
            meter.write.median_s * 1000.0, meter.write.max_s * 1000.0,
            meter.reply.count, meter.reply.total_s * 1000.0,
            meter.reply.median_s * 1000.0, meter.reply.max_s * 1000.0,
            host_s * 1000.0, prep_s * 1000.0)
        self.log.info(
            "Overlay stats since start: %d switch(es), %d report(s); image reports sent %d "
            "(if plain: %d, rle: %d, roi: %d, rle-roi: %d)",
            self.stat_switches, self.stat_reports_total, self.stat_best,
            self.stat_plain, self.stat_comp, self.stat_roi, self.stat_croi)

    # How many keys a source may contribute before the summary stops naming
    # them. A template covers most of the board and listing it would bury the
    # line; a synthetic source is a handful of keys and naming them IS the
    # point -- "which shortcuts did it just add" has no other answer.
    NAME_KEYS_UP_TO = 12

    def _log_overlay_summary(self, per_source: dict, uploaded: int, mapped: int,
                             deferred: dict | None = None):
        """TWO lines saying what a send put on the keyboard, and what it did not.

        ⚠️ Two lines, not one per source, so drawn and deferred read left to
        right.

        ⚠️ `deferred` is printed even when EMPTY (`none`).
        """
        if not per_source and not deferred:
            return
        self.log.info("Overlays: %d keycap(s) from %d source(s), %d uploaded, %d cached",
                      mapped, len(per_source), uploaded, mapped - uploaded)
        # ⚠️ A source that drew NOTHING still appears in the deferred half: the
        # mark stands down on ESC under every shipped template, and its absence
        # read as "never fetched". A source that drew some
        # variants AND lost others (the mark draws 15 ESC variants, loses the
        # bare one) is reported as deferred too.
        deferred = deferred or {}
        self.log.info("  drawn: %s | deferred to the template: %s",
                      self._describe_sources(per_source, deferred),
                      self._describe_sources(deferred, per_source, is_deferred=True))

    def _describe_sources(self, sources: dict, other: dict | None = None,
                          is_deferred: bool = False) -> str:
        """`fluent:save=Ctrl+S, mark si:gimp=ESC on 15 modifier variant(s)`.

        `other` is the opposite half of the summary line: a source whose ONE key
        is split between the halves goes through `_describe_split` instead.
        """
        if not sources:
            return "none"
        other = other or {}
        parts = []
        for f, keys in sources.items():
            key = self._one_key(keys)
            rest = other.get(f)
            if key is not None and rest and self._one_key(rest) == key:
                text = self._describe_split(keys, rest, is_deferred)
            else:
                text = self._describe_keys(keys)
            parts.append("%s=%s" % (self._short_source(f), text))
        return ", ".join(parts)

    @staticmethod
    def _one_key(keys: list):
        """The keycode when every entry is the same key, else None."""
        distinct = {kc for kc, _ in keys}
        return next(iter(distinct)) if len(distinct) == 1 else None

    def _describe_split(self, keys: list, rest: list, is_deferred: bool) -> str:
        """One key whose modifier variants are shared between drawn and deferred.

        ⚠️ Only ONE side names its variants (the smaller; on a tie the one with
        the bare key), the other gives its share of the total. Both reading
        `ESC on 8 modifier variant(s)` looked like the same 8 twice.
        """
        def bare(ks):
            return any(not getattr(m, "value", m) for _, m in ks)

        if len(keys) != len(rest):
            name_this = len(keys) < len(rest)
        elif bare(keys) != bare(rest):
            name_this = bare(keys)
        else:
            name_this = is_deferred
        if name_this and len(keys) <= self.NAME_KEYS_UP_TO:
            return ", ".join(describe_key(kc, mod) for kc, mod in
                             sorted(keys, key=lambda k: getattr(k[1], "value", k[1])))
        return "%s on %d of %d modifier variant(s)" % (
            describe_key(keys[0][0], Modifier.NO_MOD), len(keys),
            len(keys) + len(rest))

    @staticmethod
    def _short_source(filename: str) -> str:
        """The readable half of a source name.

        ⚠️ Drops the GEOMETRY segment of `@sc:<face>:<concept>:<height><placement>`
        (same for every source in a send), keeps the face. The concept may contain
        `:`, so the LAST segment is removed.

        A program mark shows as `mark <slug>` to tell it from a template.
        """
        if filename.startswith(PROGRAM_PREFIX):
            return "mark " + filename[len(PROGRAM_PREFIX):]
        if filename.startswith(SHORTCUT_PREFIX):
            body = filename[len(SHORTCUT_PREFIX):]
            head, sep, _geometry = body.rpartition(":")
            return head if sep else body
        # A real file: the basename without the channel-pack suffix.
        #
        # ⚠️ Split on BOTH separators, not `os.path.basename`: the log is read
        # and tested on other OSes, where a Windows path would not be split.
        name = re.split(r"[\\/]", filename)[-1]
        for suffix in (".combo.mods.png", ".mods.png"):
            if name.endswith(suffix):
                return name[:-len(suffix)]
        return name

    def _describe_keys(self, keys: list) -> str:
        """`ESC, S` / `ESC on 15 modifier variants` / `31 keycap(s)`.

        ⚠️ The middle form is for the program mark (ONE key on up to 16
        variants): "15 keycap(s)" would read as fifteen different keys.
        """
        if not keys:
            return "nothing"
        distinct = {kc for kc, _ in keys}
        if len(distinct) == 1 and len(keys) > 1:
            from polyhost.device.keys import Modifier
            return "%s on %d modifier variant(s)" % (
                describe_key(next(iter(distinct)), Modifier.NO_MOD), len(keys))
        if len(keys) <= self.NAME_KEYS_UP_TO:
            return ", ".join(describe_key(kc, mod) for kc, mod in keys)
        return "%d keycap(s)" % len(keys)

    def execute_commands(self, command_list: list,
                         cancel: threading.Event | None = None) -> None:
        """Execute a list of commands"""
        for cmd_str in command_list:
            # Checked between commands so a superseded run stops promptly; the
            # cancel also interrupts an in-progress "wait" via cancel.wait().
            if cancel is not None and cancel.is_set():
                self.log.debug_detailed("execute_commands cancelled")
                return
            cmd_str = cmd_str.strip()
            end = cmd_str.find(" ")
            cmd = cmd_str[:end] if end != -1 else cmd_str
            try:
                match cmd:
                    case "wait":
                        duration = float(cmd_str[end + 1:])
                        if cancel is not None:
                            cancel.wait(duration)
                        else:
                            time.sleep(duration)
                    case "press":
                        self.press_key(int(cmd_str[end + 1:], 0))
                    case "release":
                        self.release_key(int(cmd_str[end + 1:], 0))
                    case "overlay":
                        params = cmd_str[end + 1:]
                        end = params.find(" ")
                        cmd = params[:end] if end != -1 else params
                        match cmd:
                            case "send":
                                # Forward cancel only when present so the None
                                # path stays call-compatible with existing tests.
                                if cancel is not None:
                                    self.send_overlays([params[end + 1:]], cancel)
                                else:
                                    self.send_overlays([params[end + 1:]])
                            case "reset":
                                self.reset_overlays()
                            case "reset-usage":
                                self.reset_overlay_usage()
                            case "reset-mapping":
                                self.reset_overlay_mapping()
                            case _:
                                self.log.warning(
                                    "Unknown overlay command '%s' from '%s'", cmd, cmd_str)
                    case _:
                        self.log.warning("Unknown command '%s'", cmd_str)
            except Exception as e:
                self.log.error("Couldn't not execute '%s': %s", cmd_str, e)

    def get_default_layer(self) -> tuple[bool, int]:
        try:
            result, reply = self.hid.send_and_read_validate(
                compose_cmd(Cmd.GET_DEFAULT_LAYER), 100, expect(Cmd.GET_DEFAULT_LAYER))
            if result and len(reply) > 3 and reply[2:3] == b'.':
                return True, reply[3]
        except Exception:
            pass
        return False, 0

    def get_dynamic_layer_count(self) -> tuple[bool, int | bytearray]:
        if self.num_layers is not None:
            return True, self.num_layers

        req = HidId.ID_DYNAMIC_KEYMAP_GET_LAYER_COUNT
        result, reply = self.hid.send_and_read_validate(
            compose_request(req), 50, expectReq(req))
        if result:
            self.num_layers = int.from_bytes(reply[1:2])
            return True, self.num_layers
        else:
            return False, reply

    def reset_dynamic_keymap(self) -> tuple[bool, Any]:
        return self.hid.send(compose_request(HidId.ID_DYNAMIC_KEYMAP_RESET))

    def set_dynamic_keycode(self, layer: int, row: int, col: int, keycode: int) -> tuple[bool, Any]:
        req = HidId.ID_DYNAMIC_KEYMAP_SET_KEYCODE
        result, reply = self.hid.send_and_read_validate(
            compose_request(req, layer, row, col, keycode >> 8, keycode & 0xFF),
            50, expectReq(req))
        return result, reply

    def get_dynamic_buffer(self) -> tuple[bool, list[int] | None]:
        if self.num_layers is None:
            success, _ = self.get_dynamic_layer_count()
            if not success:
                return False, None

        size = self.device_settings.HID_REPORT_SIZE - 4  # compose request adds 4 bytes
        req = HidId.ID_DYNAMIC_KEYMAP_GET_BUFFER
        max_bytes = self.device_settings.MATRIX_COLUMNS * self.device_settings.MATRIX_ROWS * \
            self.num_layers * 2  # 2 bytes per keycode
        if max_bytes % size != 0:
            max_bytes = math.ceil(max_bytes/size)*size

        buffer = bytearray()
        for offset in range(0, max_bytes, size):
            success, reply = self.hid.send_and_read_validate(
                compose_request(req, offset >> 8, offset & 0xff, size), 50, expectReq(req))
            if not success:
                arr = array.array('H')
                arr.frombytes(buffer)
                arr.byteswap()
                return False, arr
            buffer.extend(reply[4:4+size])

        arr = array.array('H')
        arr.frombytes(buffer)
        arr.byteswap()
        return True, arr.tolist()
