from enum import Enum

from polyhost.i18n import N_


class HidId(Enum):
    ID_GET_PROTOCOL_VERSION = 1
    ID_GET_KEYBOARD_VALUE = 2
    ID_SET_KEYBOARD_VALUE = 3
    ID_DYNAMIC_KEYMAP_GET_KEYCODE = 4
    ID_DYNAMIC_KEYMAP_SET_KEYCODE = 5
    ID_DYNAMIC_KEYMAP_RESET = 6
    ID_CUSTOM_SET_VALUE = 7
    ID_CUSTOM_GET_VALUE = 8
    ID_CUSTOM_SAVE = 9
    ID_EEPROM_RESET = 10
    ID_BOOTLOADER_JUMP = 11
    ID_DYNAMIC_KEYMAP_MACRO_GET_COUNT = 12
    ID_DYNAMIC_KEYMAP_MACRO_GET_BUFFER_SIZE = 13
    ID_DYNAMIC_KEYMAP_MACRO_GET_BUFFER = 14
    ID_DYNAMIC_KEYMAP_MACRO_SET_BUFFER = 15
    ID_DYNAMIC_KEYMAP_MACRO_RESET = 16
    ID_DYNAMIC_KEYMAP_GET_LAYER_COUNT = 17
    ID_DYNAMIC_KEYMAP_GET_BUFFER = 18
    ID_DYNAMIC_KEYMAP_SET_BUFFER = 19
    ID_DYNAMIC_KEYMAP_GET_ENCODER = 20
    ID_DYNAMIC_KEYMAP_SET_ENCODER = 21
    ID_POLYKYBD = 80


class Cmd(Enum):
    GET_ID = 6
    GET_LANG = 7
    GET_LANG_LIST = 8  # RETIRED (protocol v2): firmware NACKs it — use GET_LANG_LIST_PACKED (27)
    CHANGE_LANG = 9
    SEND_OVERLAY = 10
    OVERLAY_FLAGS_ON = 11
    OVERLAY_FLAGS_OFF = 12
    SET_BRIGHTNESS = 13
    KEYPRESS = 14
    IDLE_STATE = 15
    START_COMPRESSED_OVERLAY = 16
    SEND_COMPRESSED_OVERLAY = 17
    START_ROI_OVERLAY = 18
    SEND_ROI_OVERLAY = 19
    SET_UNICODE_MODE = 20
    SEND_OVERLAY_MAPPING = 21
    GET_DEFAULT_LAYER = 22
    ENTER_BOOTLOADER = 23
    DISPLAY_OFF = 24
    SET_HANDEDNESS = 25
    SAVE_MRU = 26
    GET_LANG_LIST_PACKED = 27
    IDLE_STYLE = 28  # get/set idle (anti-burn-in) display style (protocol v4+)
    SET_OS = 29  # get/set the active host-OS identity (protocol v7+)
    GLYPH_SCRIPT = 30  # get/set glyph-script override (standard / fantasy, protocol v9+)
    REPLAY_ANIM = 31  # replay the one-time startup ("Eden") animation on demand
    # Overlay mapping with a host-chosen value width (protocol v12+). Same
    # packed from/to stream as SEND_OVERLAY_MAPPING, but data[2] carries the
    # bit width, so each group of pairs travels at the narrowest width it
    # fits in (8 bits = 30 pairs/report, 9 = 27, 10 = 24, 11 = 22).
    SEND_OVERLAY_MAPPING_W = 33
    GLYPH_SIZE = 34  # get/set the keycap legend size (protocol v13+)
    # Read-only: count byte + that many NUL-terminated ASCII layer names of at
    # most 8 chars. The count matches ID_DYNAMIC_KEYMAP_GET_LAYER_COUNT.
    GET_LAYER_NAMES = 35  # (protocol v14+)
    # --- dynamic macros (protocol v15+) -------------------------------------
    # Split three ways because they answer different questions at different rates:
    # INFO is a cheap header the editor needs before it can lay anything out, BODY is
    # streamed in report-sized windows (the buffer is ~2 KB and a report holds 64), and
    # LABEL is the one field the keycap renders, so it round-trips on its own.
    MACRO_INFO = 36   # count, label stride, capacity, bytes in use
    MACRO_BODY = 37   # windowed read/write of the shared body buffer
    MACRO_LABEL = 38  # get/set one macro's whole keycap look (caption+style+icon)
    # Crash record (protocol v16+): data[2] 0 = this half's archived record,
    # 1 = the slave's last pulled record, 2 = clear the archive. Reply body is
    # [flags][48-byte poly_crash_record_t] — see services/crash_report.py.
    CRASH_RECORD = 39
    # Idle TIMEOUT (protocol v18+): how long the keyboard sits without a key event
    # before it starts fading into the idle style. data[2] = 0xFF queries, otherwise
    # it is an IdleTimeout preset. The reply carries the preset AND its duration in
    # seconds (see IdleTimeout.label_for), so a host older than a firmware that adds
    # a preset can still name what it reads back.
    IDLE_TIMEOUT = 40
    # PRC overlay images (protocol v19+): whole images packed as records,
    # each range-coded against a fixed table (polyhost/util/prc_codec.py). No reply.
    SEND_PRC_OVERLAY = 41
    # Icon library fills (protocol v20+): (pool slot, icon id) pairs in cmd 33's
    # packing, drawn by each half from its own flash (services/icon_library.py).
    # Replied: '.' all applied, '!' + index of the first pair to upload instead.
    FILL_POOL_FROM_ICON = 42
    # Reboot both halves, nothing persisted (protocol v22+). ACKed before the
    # reset; used by the boot-loop diagnostic (PolyCore.start_boot_loop).
    REBOOT = 43
    # Tap-hold timing (protocol v29+): data[2] op (0 query, 1 set), data[3..4]
    # tapping term ms, data[5..6] Flow Tap term ms, little-endian, 0xFFFF = keep.
    # The reply carries both terms and a flags byte (bit 0: Flow Tap compiled in).
    # Ranges: TapTerms below.
    TAP_TERMS = 44
    # Agent keys (protocol v31+): data[2] op. 0 QUERY (ai_mode, newest event seq,
    # number keys found, ESC found); 1 SET_KEYS (10 states, one AGENT_FLAG_* byte,
    # 12 pool slots u16 LE: the 10 number keys, then '-' and '+'; 0xFFFF = none);
    # 2 READ_EVENTS (data[3] last seq seen; reply: newest seq, count, then (seq, key)
    # pairs oldest first; key 10 = pager, 11 = '-', 12 = '+').
    # States: services/agents/model.AgentState, a CLOSED range.
    AI = 45
    # Agent card upload (protocol v31+): data[2..3] u16 LE, bits 0..9 pool slot,
    # bits 12..14 segment 0..5; data[4..63] 60 bytes of the 360-byte image. Written
    # straight into the pool slot, not through the display->pool mapping.
    AI_CARD = 46
    # Key attention (protocol v32+): the focus ripple on one key. data[2] op: 0 START
    # (data[3] row, data[4] col, data[5] count, 0 = until cancelled, data[6] period
    # in 100 ms units, CLOSED 23..100), 1 CANCEL. firmware features/anim/key_attention.h.
    KEY_ATTENTION = 47
    # Runtime combos and tap dance (protocol v33+): data[2] op. 0 INFO (reply [3]
    # combo slots, [4] tap-dance slots, [5] record bytes, [6] bit 0 available, [7..8]
    # combo term ms); 1 GET / 2 SET ([3] kind, [4] index, [5..14] five u16 LE); 3 COMMIT
    # (writes the flash sector, copies to the other half; reply [3] bit 0 = it did).
    # Records and limits: Combos below. Firmware poly_combos.c / base/combo_store.h.
    COMBOS = 48
    # Host tutorial (protocol v35+): data[2] op, see HostTutorial below. Two status
    # lines, a spotlight that darkens every key outside a mask, the reveal wave,
    # conditions the master watches (key, layer, keycode), polled by the host, and a
    # 10 s watchdog. Firmware base/host_tutorial_plan.h.
    HOST_TUTORIAL = 49
    # Hardware IDs (protocol v37+): no request payload. Reply [3] flags (bit 0: [4..11]
    # valid, bit 1: [12..19] valid), [4..11] the flash unique ID of the half the host
    # talks to, [12..19] the other half's. Always ACKs. Firmware lib/drivers/hw_uid.h.
    HW_ID = 50
    # User language slots (protocol v41+): data[2] op, data[3] slot. See UserLang below.
    # Reply [3] status (UserLang.OK or an error), [4] slot, then the op's fields.
    # Firmware keys_com/user_lang.c, format base/user_lang_store.h.
    USER_LANG = 51
    # Screen effects over the keycaps (protocol v42+): a particle engine. data[2] op
    # (ScreenFx), then for a start the request from services/screen_fx.encode(). Firmware
    # base/screen_fx_plan.h.
    SCREEN_FX = 52
    # Language set (protocol v46+): data[2] op (LangSet). Op 0 replies [3..4] set version,
    # [5..8] CRC32 of the built-in codes, [9..10] built-in count, [11] slot code count,
    # then 4 bytes per slot code. Op 1 takes [3..4] a first index and replies [3..4] that
    # index, [5] n, then n codes. Little-endian. Firmware lib/hid/hid_com.c hid_cmd_53.
    LANG_SET = 53



class IdleTimeout(Enum):
    """How long before the keyboard goes idle — mirrors the firmware's
    poly_idle_timeout (HID cmd 40, protocol v18+).

    This replaces what was a compile-time constant in the firmware (FADE_OUT_TIME,
    2 minutes on every board), so MIN_2 is both the default and what an untouched
    keyboard has always done.

    A CLOSED set, like GlyphSize and unlike GlyphScript: the firmware NACKs a value
    it does not know. An unknown glyph SCRIPT harmlessly falls through to the normal
    legend, which is what lets this host offer faces a keyboard lacks; an unknown
    TIMEOUT would be stored and persisted and then silently resolved to some other
    duration. So do not send a value that is not in this enum.

    Values are append-only and shared on the wire — never reorder.
    """

    SEC_15 = 0
    SEC_30 = 1
    SEC_45 = 2
    MIN_1 = 3
    MIN_2 = 4   # the firmware default, and what FADE_OUT_TIME always was
    MIN_5 = 5

    @property
    def seconds(self) -> int:
        """The preset's duration. Kept here so the CLI, the tray and the tests all
        say the same thing; the firmware reports its own seconds in the cmd 40 reply
        and that is what labels a preset this host has never heard of."""
        return {0: 15, 1: 30, 2: 45, 3: 60, 4: 120, 5: 300}[self.value]

    @property
    def label(self) -> str:
        return self.label_for(self.value, self.seconds)

    @staticmethod
    def label_for(value: int, seconds: int | None = None, tr=None) -> str:
        """Human label for a preset INDEX, using the seconds the keyboard reported
        when this host does not know the index. That is the whole reason cmd 40
        replies with a duration: a firmware newer than the host can add a preset,
        and the menu should read "10 min" rather than "preset 6".

        ``tr`` translates the template (the tray passes ``polyhost.i18n._``).
        Without it the label is English, which ``polyctl`` relies on: it derives
        its preset names ("15sec") from these labels."""
        tr = tr or (lambda text: text)
        if seconds is None:
            try:
                seconds = IdleTimeout(value).seconds
            except ValueError:
                return tr(N_("preset {value}")).format(value=value)
        if seconds % 60 == 0 and seconds >= 60:
            return tr(N_("{minutes} min")).format(minutes=seconds // 60)
        return tr(N_("{seconds} sec")).format(seconds=seconds)


class TurnOffTime(Enum):
    """When the keyboard turns its displays off after the last key press. Mirrors
    the firmware's poly_turn_off (base/turn_off.h, HID cmd 40, protocol v44+).

    It replaces the firmware's compile-time TURN_OFF_TIME (20 minutes on every
    board), so MIN_20 is the default. A CLOSED set for the reason IdleTimeout gives.
    Cmd 40 carries it in its own range of the argument byte: ``WIRE_SET_BASE + value``
    sets it and ``WIRE_QUERY`` reads it; the reply is the preset and its seconds.

    Values are append-only and shared on the wire. Never reorder.
    """

    MIN_5 = 0
    MIN_10 = 1
    MIN_20 = 2   # the firmware default, and what TURN_OFF_TIME always was
    MIN_30 = 3
    MIN_60 = 4

    @property
    def seconds(self) -> int:
        return {0: 300, 1: 600, 2: 1200, 3: 1800, 4: 3600}[self.value]

    @property
    def label(self) -> str:
        return self.label_for(self.value, self.seconds)

    @staticmethod
    def label_for(value: int, seconds: int | None = None, tr=None) -> str:
        """Human label for a preset INDEX, from the seconds the keyboard reported
        when this host does not know the index (same rule as IdleTimeout)."""
        if seconds is None:
            try:
                seconds = TurnOffTime(value).seconds
            except ValueError:
                tr = tr or (lambda text: text)
                return tr(N_("preset {value}")).format(value=value)
        return IdleTimeout.label_for(value, seconds, tr)


# Cmd 40's argument byte: 0..5 sets the idle timeout and 0xFF reads it (v18);
# 0x80 + TurnOffTime sets the turn-off and 0xFE reads it (v44).
IDLE_TIMEOUT_WIRE_QUERY = 0xFF
TURN_OFF_WIRE_SET_BASE = 0x80
TURN_OFF_WIRE_QUERY = 0xFE
# Since v44 every cmd 40 reply echoes the request byte at this index; older firmware
# leaves 0 there. It tells a late idle-timeout reply from a turn-off reply.
CMD40_REPLY_ECHO_IDX = 6

# Cmd 15's byte: 0 stops idle, 1 starts it. v44 adds 2, turn the displays off now.
# Firmware before v44 reads 2 as "start idle", so it is gated on v44.
IDLE_STATE_STOP = 0
IDLE_STATE_START = 1
IDLE_STATE_TURN_OFF_NOW = 2


class TapTerms:
    """The ranges of the tap-hold terms (HID cmd 44, protocol v29+) and of Auto
    Shift (v30+). Mirrors the firmware's base/tap_terms.h.

    All ranges are CLOSED, like IdleTimeout: the firmware NACKs a value outside
    them, so the host refuses it before sending."""

    STEP_MS = 10
    TAPPING_MIN_MS = 100
    TAPPING_MAX_MS = 500
    FLOW_TAP_MIN_MS = 0     # 0 turns Flow Tap off
    FLOW_TAP_MAX_MS = 300
    DEFAULT_TAPPING_MS = 200
    DEFAULT_FLOW_TAP_MS = 150
    KEEP = 0xFFFF           # wire value: leave this term unchanged
    FLAG_FLOW_TAP = 0x01    # reply flag: this firmware build has Flow Tap

    # Auto Shift (protocol v30). QMK's own default is 175 ms, off the 10 ms grid,
    # so the firmware's default is 180 ms. Off by default.
    AUTO_SHIFT_MIN_MS = 100
    AUTO_SHIFT_MAX_MS = 500
    DEFAULT_AUTO_SHIFT_MS = 180
    AUTO_SHIFT_OP_KEEP = 0  # wire values of data[7]; 0 keeps, so a v29 host's
    AUTO_SHIFT_OP_OFF = 1   # zero-padded report leaves Auto Shift alone
    AUTO_SHIFT_OP_ON = 2
    AUTO_SHIFT_MS_KEEP = 0  # wire value of data[8..9]: keep the timeout
    FLAG_AUTO_SHIFT = 0x02     # reply flag: this firmware build has Auto Shift
    FLAG_AUTO_SHIFT_ON = 0x04  # reply flag: Auto Shift is on

    @classmethod
    def tapping_valid(cls, ms) -> bool:
        return cls._valid(ms, cls.TAPPING_MIN_MS, cls.TAPPING_MAX_MS)

    @classmethod
    def flow_tap_valid(cls, ms) -> bool:
        return cls._valid(ms, cls.FLOW_TAP_MIN_MS, cls.FLOW_TAP_MAX_MS)

    @classmethod
    def auto_shift_valid(cls, ms) -> bool:
        return cls._valid(ms, cls.AUTO_SHIFT_MIN_MS, cls.AUTO_SHIFT_MAX_MS)

    @classmethod
    def _valid(cls, ms, lo, hi) -> bool:
        return (isinstance(ms, int) and not isinstance(ms, bool)
                and lo <= ms <= hi and ms % cls.STEP_MS == 0)


class Combos:
    """Runtime combos and tap dance (HID cmd 48, protocol v33+). Mirrors firmware
    base/combo_store.h; both record kinds are CLOSED, so the host refuses what the
    firmware would NACK.

    A record is five u16: a combo is up to four trigger keycodes packed from the front
    plus the result; a tap dance is on_tap, on_hold, on_double_tap, on_tap_hold and its
    term (0 = the global tapping term). All zero is an empty slot. Slot n of the tap
    dances is the keycode TD(n) = 0x5700 + n, shown on the keycap as "dance n+1"."""

    COMBO_SLOTS = 16
    TAP_DANCE_SLOTS = 16
    REC_BYTES = 10
    MAX_KEYS = 4
    KIND_COMBO = 0
    KIND_TAP_DANCE = 1
    OP_INFO, OP_GET, OP_SET, OP_COMMIT = 0, 1, 2, 3
    FLAG_AVAILABLE = 0x01
    FLAG_COMMIT_OTHER_HALF = 0x01
    TD_KEYCODE_BASE = 0x5700
    TERM_MIN_MS, TERM_MAX_MS, TERM_STEP_MS = 100, 500, 10

    @staticmethod
    def _is_u16(v) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 0xFFFF

    @classmethod
    def combo_valid(cls, keys, result) -> bool:
        """An empty record, or 2..4 trigger keycodes (no gaps) and a result."""
        keys = list(keys)
        if len(keys) > cls.MAX_KEYS or not all(cls._is_u16(k) for k in keys) or not cls._is_u16(result):
            return False
        keys += [0] * (cls.MAX_KEYS - len(keys))
        if not any(keys) and result == 0:
            return True
        n = 0
        while n < cls.MAX_KEYS and keys[n] != 0:
            n += 1
        # The same key twice is refused, as by the firmware: QMK maps both presses to
        # one trigger index, so the combo could never fire.
        return n >= 2 and not any(keys[n:]) and result != 0 and len(set(keys[:n])) == n

    @staticmethod
    def td_keycode_supported(kc) -> bool:
        """Basic and modified keycodes, TO(n), MO(n) and TG(n): what the firmware's
        generic tap-dance handler can press and release."""
        if not Combos._is_u16(kc):
            return False
        return (kc <= 0x1FFF or 0x5200 <= kc <= 0x521F or 0x5220 <= kc <= 0x523F
                or 0x5260 <= kc <= 0x527F)

    @classmethod
    def td_term_valid(cls, ms) -> bool:
        return cls._is_u16(ms) and (ms == 0 or (cls.TERM_MIN_MS <= ms <= cls.TERM_MAX_MS
                                                and ms % cls.TERM_STEP_MS == 0))

    @classmethod
    def tap_dance_valid(cls, on_tap, on_hold, on_double_tap, on_tap_hold, term_ms) -> bool:
        return (all(cls.td_keycode_supported(k) for k in (on_tap, on_hold, on_double_tap, on_tap_hold))
                and cls.td_term_valid(term_ms))


class MacroStyle(Enum):
    """How a macro keycap composes itself. Byte-identical to `poly_macro_style`.

    A macro owns its whole cell -- it cannot ride a modifier, because QMK carries the
    wrapped key in the low byte and a macro keycode is 0x7700+ -- so the cell is free to
    be more than a legend.

    Append-only, and a value the keyboard does not know is stored as INDEX rather than
    refused (the open-ended glyph-script rule, not the closed glyph-size one): INDEX is
    the one style that needs neither a font pack nor a chosen icon, so it always draws
    something. `PolyKybd.get_macro_info()["styles"]` reports how many the firmware can
    actually render.
    """

    INDEX = 0      # "M3" above the caption -- the default
    ICON = 1       # a chosen glyph above the caption
    TEXT = 2       # the caption alone, at the largest face that fits
    ICON_ONLY = 3  # the icon alone, filling the whole key

class OsType(Enum):
    """Active host-OS identity — mirrors the firmware's enum poly_os.

    A first-class state, independent of the unicode input mode (cmd 20). The host
    pushes it over cmd 29 (host-auto) and it drives the keyboard's modifier-legend
    swap, OS icon, and semantic action keys. Values are append-only and shared on
    the wire with the firmware — never reorder.
    """
    UNKNOWN = 0
    WINDOWS = 1
    MACOS = 2
    LINUX = 3
    ANDROID = 4
    IOS = 5
    # Host-detected Linux desktop environments (from XDG_CURRENT_DESKTOP). They
    # refine the keyboard's Super-key shortcut hints (GNOME and KDE bind the
    # launcher/window-switcher differently); otherwise they behave as LINUX. Sent
    # over cmd 29 to firmware protocol >= 8. Anything else stays plain LINUX.
    LINUX_GNOME = 6
    LINUX_KDE = 7
    # Protocol 45: four more desktops, each with its own shortcut hints on the
    # keyboard. PolyKybd.set_os() sends plain LINUX for them to older firmware.
    LINUX_XFCE = 8
    LINUX_CINNAMON = 9
    LINUX_COSMIC = 10
    LINUX_MATE = 11


class IdleStyle(Enum):
    """Idle (anti-burn-in) display style — mirrors the firmware's poly_idle_style.

    PULSE is the legacy contrast-only breathing; JITTER additionally relocates the
    key legend by a small random offset each pulse cycle so the lit pixels migrate.
    IDDQD runs the doom easter egg's attract demo as a screensaver instead of the
    pulse (dismissed by the first key press); firmware without the doom build (or
    older than the feature) falls back to / NACKs it — surfaced as a plain error.
    (Named for the cheat code, matching the tray/CLI label; the firmware calls the
    same value IDLE_STYLE_IDDQD internally — the wire value 2 is what's shared.)
    EDEN loops the "Eden" boot animation as a screensaver (split72 only), dismissed
    by the first key press; on split42 the animation is a no-op and it behaves like
    PULSE.
    """
    PULSE = 0
    JITTER = 1
    IDDQD = 2
    EDEN = 3


class GlyphScript(Enum):
    """Glyph-script override — mirrors the firmware's poly_glyph_script.

    STANDARD renders the normal language legends; any other value overrides the
    language-layer letter/digit legends with an alternative script (leaving overlays
    and OS-hints untouched). Values are append-only and shared on the wire with the
    firmware — never reorder. Every non-STANDARD script ships in the "fantasy"
    font-pack bundle (auto-flashed on connect).
    """
    STANDARD = 0
    TENGWAR = 1
    # 2026-07 expansion (firmware protocol v10). Order matches poly_glyph_script.
    RUNES = 2
    AUREBESH = 3
    SGA = 4
    CIRTH = 5
    IBMVGA = 6
    C64 = 7
    AMIGA = 8
    APL = 9
    BRAILLE = 10
    C64KEYS = 11  # C64 printed keycap lettering (the C64 above is the screen ROM font)


class GlyphPlacement(Enum):
    """Where glyph-script letters and digits sit on the keycap — mirrors the
    firmware's poly_glyph_place (cmd 30's placement byte, protocol v26+).

    CENTRE is what every keyboard drew before v26 and stays the default. TOP_LEFT
    puts the glyph's ink at x 1, y 1, so an overlay icon on the right of the keycap
    leaves it whole. A CLOSED set like GlyphSize: the firmware NACKs an unknown
    value. On the wire the host sends ``value + 1`` (0 means "keep"), see
    PolyKybd.set_glyph_placement. Values are append-only — never reorder.
    """
    CENTRE = 0
    TOP_LEFT = 1


class GlyphSize(Enum):
    """Keycap legend size — mirrors the firmware's poly_glyph_size.

    Selects how large a key's MAIN legend is drawn — the single glyph the key
    produces. The shift / AltGr previews and every other kind of chrome are
    deliberately unaffected: a keycap has room for one big thing. Values are
    append-only and shared on the wire with the firmware — never reorder.

    ⚠️ Unlike GlyphScript, this range is CLOSED: the firmware NACKs a value it does
    not know, because a size names a rendering tier rather than a catalogue entry,
    and an unknown one would persist as a setting that silently renders as SMALL.
    So do NOT send a value that is not in this enum, and do not expect a newer
    keyboard to accept one that is.

    The bigger faces are latin only and ship in the `latinbig` font-pack bundle
    (auto-flashed on connect). Without it — or for a legend outside the latin
    repertoire, e.g. a CJK or Arabic keycap — the keyboard falls back to SMALL for
    that key, so selecting a size is always safe.
    """
    SMALL = 0    # the original 27 px face, and the default
    MEDIUM = 1   # 33 px em
    LARGE = 2    # 39 px em


class HostTutorial:
    """Cmd 49's wire constants (firmware base/host_tutorial_plan.h)."""
    OP_INFO = 0
    OP_TEXT = 1
    OP_SPOTLIGHT = 2
    OP_REVEAL = 3
    OP_ARM = 4
    OP_POLL = 5
    OP_END = 6
    # TEXT: a length byte per line and both lines after the op byte, in one report.
    TEXT_BYTES = 59
    SPOT_FLAG_ON = 0x01
    MASK_BYTES = 10
    MAX_CONDS = 4
    COND_KEY = 1        # (row, col) pressed
    COND_LAYER = 2      # layer on
    COND_KEYCODE = 3    # a key with this keycode pressed
    POLL_TEXT = 0x01
    POLL_SPOT = 0x02
    POLL_ARMED = 0x04
    WATCHDOG_S = 10


class UserLang:
    """User language slots (HID cmd 51, protocol v48 form), firmware base/user_lang_store.h.

    Three slots, the fixed language numbers 8189..8191 on the keyboard (protocol v49;
    252..254 before, which info still reports as the byte form). A slot holds the 54
    keys of a built-in language (KC_A..KC_SLASH, then KC_NONUS_BACKSLASH) with four
    legends each (normal, Shift, Caps, AltGr), every legend up to three codepoints of
    U+0020 and up. A slot has a 9-byte language tag (lang_sets.tag_record): a new
    language, or the tag of the built-in it overrides (FLAG_OVERRIDE). On cmd 7, 9 and 27
    a slot with a new language has the fixed code of its slot (slot_code())."""

    SLOTS = 3
    FIRST_LANG = 252                 # byte form, info [24]; the language number before v49
    FIRST_LANG16 = 8189              # the language number from v49, info [28..29]
    TAG_BYTES = 9
    KEYS = 54
    VARIANTS = 4                     # normal, shift, caps, altgr: the firmware's order
    CELL_WORDS = 4                   # three codepoints and the 0 terminator
    CELL_BYTES = CELL_WORDS * 4
    CELLS_BYTES = KEYS * VARIANTS * CELL_BYTES   # 3456
    MAX_CHUNK = 56
    OP_INFO, OP_BEGIN, OP_DATA, OP_COMMIT, OP_CLEAR, OP_READ = 0, 1, 2, 3, 4, 5
    FLAG_OVERRIDE = 0x01
    INFO_AVAILABLE, INFO_FILLED, INFO_OVERRIDE, INFO_OTHER_HALF = 0x01, 0x02, 0x04, 0x08
    NO_BASE = 0xFF
    NO_BASE16 = 0xFFFF
    OK = 0
    ERRORS = {
        1: "no such slot",
        2: "no upload was started for this slot",
        3: "a chunk arrived out of order or past the end",
        4: "the legends do not match their checksum",
        5: "a legend is not up to three characters of U+0020 and above",
        6: "the language tag is not of the form xx-YY, xxx-YY or xx-Scrp-YY",
        7: "override was asked, but no built-in language has this tag",
        8: "a built-in language or another slot already has this tag",
        9: "the keyboard's flash did not read back",
        10: "a firmware update or another flash write is running",
    }

    @staticmethod
    def slot_code(slot: int) -> str:
        """The fixed code of a slot with a new language: "qaZZ", "qbZZ", "qcZZ"."""
        return f"q{chr(ord('a') + slot)}ZZ"

    @classmethod
    def is_slot_code(cls, code: str) -> bool:
        return code in {cls.slot_code(s) for s in range(cls.SLOTS)}


class ScreenFx:
    """cmd 52 ops. A start carries services/screen_fx.encode()'s PAYLOAD_LEN bytes."""
    OP_STOP = 0
    OP_START = 1
    PAYLOAD_LEN = 48


class LangSet:
    """cmd 53 (protocol v46+): the language set. See Cmd.LANG_SET."""
    OP_INFO = 0
    OP_CODES = 1
    # Protocol v47: 9-byte language tags (services/lang_sets.tag_record).
    OP_TAGS = 2           # request [3..4] first; reply [3..4] first, [5] n, n tags
    OP_TAG_INFO = 3       # as OP_INFO, with the tag CRC32 and 9-byte slot tags
    CODES_PER_REPORT = 14
    TAGS_PER_REPORT = 6
    # The most built-in languages a firmware can have: language numbers are one byte,
    # 0xFF means none, and the user slots take the numbers after the built-ins
    # (firmware keys_com/user_lang.h: NUM_LANG + ULANG_SLOTS <= 255). A larger count
    # is logged, not refused.
    MAX_BUILTINS = 255 - UserLang.SLOTS
