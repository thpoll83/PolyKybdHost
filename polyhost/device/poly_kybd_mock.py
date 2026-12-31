import functools
import inspect
import logging
import time
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np  # for the get_display_image return annotation only

from polyhost.device import bulk_pipe
from polyhost.device.command_ids import IdleTimeout, TurnOffTime
from polyhost.device.device_settings import DeviceSettings
from polyhost.util.dict_util import split_by_n_chars
from polyhost.device.im_converter import ImageConverter
from polyhost.device.keys import Modifier
from polyhost.device.mock_firmware import FaultPlan, MockFirmware, MockHidHelper
from polyhost.device.mock_pipe import MockPipe
from polyhost.device.overlay_cache import OverlayMRUCache
from polyhost.device.overlay_sim import OverlayFirmwareSim
from polyhost.input.unicode_input import InputMethod


class _MockLog(logging.LoggerAdapter):
    """The PolyHost logger with "(mock) " in front, so the mock's half of a
    send is never mistaken for the keyboard's in a log bundle."""

    def process(self, msg, kwargs):
        return f"(mock) {msg}", kwargs

    def debug_detailed(self, msg, *args, **kwargs):
        from polyhost.util.log_util import DEBUG_DETAILED
        self.log(DEBUG_DETAILED, msg, *args, **kwargs)


class _NoPauseSettings:
    """PolySettings for the mock's wire: no rate-limit pauses. The pause keeps a
    real keyboard responsive to typing during a burst; the emulator has nothing
    to protect, and as a secondary device it would double every cold switch."""

    def __init__(self, inner):
        self._inner = inner

    def get(self, name):
        if name == "max_hid_message_before_delay":
            return 1 << 30
        if name == "delay_time_after_max_hid_messages":
            return 0
        return self._inner.get(name) if self._inner is not None else None


def _shipped_bundle_versions() -> dict[int, int]:
    """{bundle index: content_version} of the font pack this host ships, so a
    mock keyboard reads as up to date and the autocheck flashes nothing."""
    try:
        from polyhost.services.fontpack_bundle import load_bundle_manifest
        manifest = load_bundle_manifest() or {}
    except Exception:   # noqa: BLE001 -- a missing manifest just means "empty"
        return {}
    return {b["index"]: b["content_version"] for b in manifest.get("bundles", [])}


class PolyKybdMock:
    """
    Software stub for PolyKybd — complete interface without physical hardware.

    Mirrors every public method of PolyKybd and maintains simulated device state.
    Every public method appends an entry to ``self.calls`` as a
    (method_name, args, kwargs) tuple so tests can assert on what was invoked
    and in what order.

    Three layers, and which one a method uses is deliberate:

    * Settings, macros, language and keymap keep their own state here; their
      semantics are what the tests pin.
    * Overlays and the device commands (bootloader, handedness, crash record,
      MRU save) go through a REAL ``PolyKybd`` over ``self.firmware``, a
      ``MockFirmware``. The keycaps therefore hold what the wire carried -- the
      encoding choice, PRC, icon fills and the v21 mapping flags are the real
      code, decoded the way the firmware decodes them.
    * ``self.hid`` is a ``MockHidHelper`` over the same firmware, so the
      font-pack and firmware-update modules, which talk to ``keeb.hid``
      directly, work against the mock too.

    ``protocol`` makes it any firmware generation: ``supports()`` and
    ``capabilities()`` answer for it, gated accessors refuse the way the real
    ones do, and the wire carries that protocol's encodings. ``faults`` is a
    ``FaultPlan``; see mock_firmware.py.
    """

    def __init__(self, device_settings: DeviceSettings, poly_settings=None, *,
                 version: str = "1.0.0",
                 lang: str = "enUS",
                 langs: str = "enUSdeATkoKRfrFRitITesES",
                 num_layers: int = 4,
                 protocol: int | None = None,
                 faults: FaultPlan | None = None,
                 fontpack: str = "current",
                 keymap: str = "empty"):
        if isinstance(poly_settings, str):
            # `version` is keyword-only. A version string passed positionally
            # lands here and the mock silently reports the default "1.0.0".
            raise TypeError("poly_settings must be a settings object; "
                            "pass the version as version=...")
        self.device_settings = device_settings
        self.poly_settings = poly_settings
        self.log = logging.getLogger('PolyHost')
        self.all_languages = list()
        self.version = version
        self.sw_version_num = [int(x) for x in version.split(".")]
        self.lang = lang
        self.langs = langs
        self.last_mapping: dict = {}
        self.last_mapping_flags = (False, False)
        self._sim = OverlayFirmwareSim()
        from polyhost._version import __protocol__
        self.protocol_version: int = __protocol__ if protocol is None else int(protocol)
        self.faults = faults or FaultPlan()

        # Version / identity
        self._name = "PolyKybdMock"
        self._sw_version = version
        self._sw_version_num = [int(x) for x in version.split(".")]
        self._hw_version = version

        # Language state
        self._current_lang = lang
        self._lang_str = langs
        self._all_languages = split_by_n_chars(langs, 4)

        # The keyboard behind the wire. "current" = every shipped bundle already
        # flashed (a quiet autocheck); "empty" = nothing flashed yet.
        self.firmware = MockFirmware(
            self.protocol_version, settings=device_settings, sim=self._sim,
            faults=self.faults, name=self._name, version=version,
            languages=list(self._all_languages), lang=lang,
            bundle_versions=_shipped_bundle_versions() if fontpack == "current" else {})
        self.hid = MockHidHelper(self.firmware, device_settings)
        from polyhost.device.poly_kybd import PolyKybd
        self.hw_ids = None
        self._wire = PolyKybd(device_settings, _NoPauseSettings(poly_settings))
        self._wire.hid = self.hid
        self._wire.protocol_version = self.protocol_version
        self._wire.log = _MockLog(self.log, {})

        # Device state
        self._brightness: int = 0
        self._idle: bool = False
        self._unicode_mode: InputMethod | None = None
        self._overlay_masking: bool = False
        self._sent_overlays: list[str] = []

        # Dynamic keymap: _keymap[layer][row][col] = keycode (int)
        self._num_layers: int = num_layers
        # "board" starts layer 0 as the firmware's default keymap (exported to
        # res/preview/board.json), so the layout editor and the board view show a
        # real keyboard; "empty" is all KC_NO, which is what the tests pin.
        self._default_keys = {}
        if keymap == "board":
            from polyhost.services.board_layout import base_keycodes
            self._default_keys = base_keycodes()
        self._keymap: list[list[list[int]]] = self._fresh_keymap()

        # Call log for test assertions
        self.calls: list[tuple[str, tuple, dict]] = []

    def _log_call(self, name: str, *args, **kwargs) -> None:
        self.calls.append((name, args, kwargs))

    def _forward(self, name: str, *args) -> None:
        """Send the same command over the wire too, so the emulated keyboard
        sees everything a caller sends -- that is what lets a protocol sweep of
        the CORE catch a command its caller should have gated. The mock's own
        state stays the answer; the wire's reply is not consulted."""
        try:
            getattr(self._wire, name)(*args)
        except Exception as e:   # noqa: BLE001 -- the mock must not fail on its mirror
            self.log.debug("(mock) forwarding %s failed: %s", name, e)

    # -------------------------------------------------------------------------
    # Connection
    # -------------------------------------------------------------------------

    def connect(self) -> bool:
        self._log_call("connect")
        if self.firmware.faults.disconnected or self.firmware.deaf():
            return False
        self.hid.reattach()          # a failed transfer may have closed it
        return True

    def pop_fresh_boot(self) -> bool:
        self._log_call("pop_fresh_boot")
        return self.firmware.pop_fresh_boot()

    # -------------------------------------------------------------------------
    # Identity
    # -------------------------------------------------------------------------

    def query_id(self) -> tuple[bool, str]:
        self._log_call("query_id")
        if self.firmware.deaf():
            return False, "EMPTY REPLY"
        return True, f"{self._name} {self._sw_version} P{self.protocol_version} HW0"

    def query_version_info(self) -> tuple[bool, str]:
        self._log_call("query_version_info")
        return True, self._sw_version

    # -------------------------------------------------------------------------
    # Protocol
    # -------------------------------------------------------------------------

    def get_protocol_version(self) -> int:
        return self.protocol_version

    def supports(self, feature: str) -> bool:
        from polyhost.device.poly_kybd import protocol_supports
        return protocol_supports(self.protocol_version, feature)

    def capabilities(self) -> dict:
        from polyhost.device.poly_kybd import FEATURE_MIN_PROTOCOL, protocol_supports
        return {f: protocol_supports(self.protocol_version, f) for f in FEATURE_MIN_PROTOCOL}

    def _too_old(self, feature: str) -> str | None:
        """The refusal text when this protocol lacks ``feature``, else None."""
        if self.supports(feature):
            return None
        from polyhost.device.poly_kybd import FEATURE_MIN_PROTOCOL
        return (f"Firmware protocol {self.protocol_version} is too old for {feature} "
                f"(need v{FEATURE_MIN_PROTOCOL[feature]}+).")

    @property
    def fontpack_bundle_versions(self) -> dict:
        return self.firmware.reported_bundle_versions()

    @property
    def state_generation(self):
        if self.protocol_version < 16:
            return None
        return self.firmware.state_generation

    @property
    def anim_state(self):
        if self.protocol_version < 28:
            return None
        return self.firmware.anim_state

    # -- the counters the tests read, from what the firmware received ------

    @property
    def hid_image_sends(self) -> int:
        return self.firmware.image_reports + self.firmware.fill_reports

    @property
    def hid_mapping_sends(self) -> int:
        return self.firmware.mapping_reports

    @property
    def prc_reports(self) -> list[bytes]:
        return self.firmware.prc_records

    @property
    def _overlays_enabled(self) -> bool:
        return self.firmware.overlays_enabled

    def get_name(self) -> str:
        self._log_call("get_name")
        return self._name

    def get_sw_version(self):
        return self.version

    def get_sw_version_number(self) -> list[int]:
        """Software version as 3 ints: major, minor, patch."""
        self._log_call("get_sw_version_number")
        return self._sw_version_num

    def get_hw_version(self) -> str:
        self._log_call("get_hw_version")
        return self._hw_version

    # -------------------------------------------------------------------------
    # Overlay flags / reset
    # -------------------------------------------------------------------------

    def reset_overlay_mapping(self) -> tuple[bool, Any]:
        self._log_call("reset_overlay_mapping")
        self._sent_overlays = []
        return self._wire.reset_overlay_mapping()

    def set_all_overlay_usage(self):
        self._log_call("set_all_overlay_usage")
        return self._wire.set_all_overlay_usage()

    def set_mirror_overlays(self, enable):
        self._log_call("set_mirror_overlays", enable)
        return self._wire.set_mirror_overlays(enable)

    def reset_overlays_and_usage(self) -> tuple[bool, Any]:
        self._log_call("reset_overlays_and_usage")
        self._sent_overlays = []
        return self._wire.reset_overlays_and_usage()

    def reset_overlay_mapping_and_usage(self):
        self._log_call("reset_overlay_mapping_and_usage")
        return self._wire.reset_overlay_mapping_and_usage()

    def prepare_for_mru_send(self):
        self._log_call("prepare_for_mru_send")
        return self._wire.prepare_for_mru_send()

    def reset_overlay_usage(self):
        self._log_call("reset_overlay_usage")
        return self._wire.reset_overlay_usage()

    def reset_overlays(self) -> tuple[bool, Any]:
        self._log_call("reset_overlays")
        self._sent_overlays = []
        return self._wire.reset_overlays()

    def enable_overlays(self) -> tuple[bool, Any]:
        self._log_call("enable_overlays")
        return self._wire.enable_overlays()

    def disable_overlays(self) -> tuple[bool, Any]:
        self._log_call("disable_overlays")
        return self._wire.disable_overlays()

    def set_overlay_masking(self, set_all: bool) -> tuple[bool, str]:
        self._log_call("set_overlay_masking", set_all)
        self._overlay_masking = set_all
        return True, f"{set_all}"

    # -------------------------------------------------------------------------
    # Device settings
    # -------------------------------------------------------------------------

    def set_brightness(self, brightness: int, flags: int = 0) -> tuple[bool, str]:
        self._log_call("set_brightness", brightness, flags)
        max_brightness = getattr(self.device_settings, "MAX_BRIGHTNESS", 50)
        self._brightness = max(0, min(brightness, max_brightness))
        self._forward("set_brightness", brightness, flags)
        return True, ""

    def set_idle(self, idle: bool) -> tuple[bool, str]:
        self._log_call("set_idle", idle)
        self._idle = idle
        if not idle:
            self._displays_off = False
        self._forward("set_idle", idle)
        return True, ""

    def turn_off_now(self) -> tuple[bool, str]:
        self._log_call("turn_off_now")
        if (refusal := self._too_old("turn_off")):
            return False, refusal
        self._displays_off = True
        self._forward("turn_off_now")
        return True, ""

    def set_idle_style(self, style) -> tuple[bool, str]:
        value = getattr(style, "value", style)
        self._log_call("set_idle_style", value)
        if (refusal := self._too_old("idle_style")):
            return False, refusal
        self._forward("set_idle_style", style)
        self._idle_style = int(value)
        return True, ""

    def get_idle_style(self) -> tuple[bool, int]:
        self._log_call("get_idle_style")
        if self._too_old("idle_style"):
            return False, 0
        return True, getattr(self, "_idle_style", 0)

    def set_idle_timeout(self, value) -> tuple[bool, str]:
        # Refuses what the firmware refuses: the preset range is CLOSED, so a mock
        # that banked any integer would let a caller "succeed" against a value the
        # real board NACKs.
        v = getattr(value, "value", value)
        self._log_call("set_idle_timeout", v)
        if (refusal := self._too_old("idle_timeout")):
            return False, refusal
        try:
            v = IdleTimeout(int(v)).value
        except (ValueError, TypeError):
            return False, f"{value!r} is not an idle-timeout preset"
        self._forward("set_idle_timeout", v)
        self._idle_timeout = v
        return True, ""

    def get_idle_timeout(self) -> tuple[bool, tuple[int, int]]:
        self._log_call("get_idle_timeout")
        if self._too_old("idle_timeout"):
            return False, (0, 0)
        value = getattr(self, "_idle_timeout", IdleTimeout.MIN_1.value)
        try:
            seconds = IdleTimeout(value).seconds
        except ValueError:
            seconds = 0
        return True, (value, seconds)

    def set_turn_off(self, value) -> tuple[bool, str]:
        # A closed range, as set_idle_timeout: refuse what the firmware NACKs.
        v = getattr(value, "value", value)
        self._log_call("set_turn_off", v)
        if (refusal := self._too_old("turn_off")):
            return False, refusal
        try:
            v = TurnOffTime(int(v)).value
        except (ValueError, TypeError):
            return False, f"{value!r} is not a turn-off preset"
        self._forward("set_turn_off", v)
        self._turn_off = v
        return True, ""

    def get_turn_off(self) -> tuple[bool, tuple[int, int]]:
        self._log_call("get_turn_off")
        if self._too_old("turn_off"):
            return False, None
        value = getattr(self, "_turn_off", TurnOffTime.MIN_20.value)
        return True, (value, TurnOffTime(value).seconds)

    # ---- cmd 48: runtime combos / tap dance --------------------------------------
    # Answered by the emulated firmware itself (mock_firmware._combos), as
    # set_handedness is: a NACK or a fault the FaultPlan injects reaches the caller,
    # and the records survive a reboot only when they were committed.

    def get_combo_info(self) -> tuple[bool, dict | str]:
        self._log_call("get_combo_info")
        return self._wire.get_combo_info()

    def get_combo_record(self, kind, index) -> tuple[bool, list | str]:
        self._log_call("get_combo_record", kind, index)
        return self._wire.get_combo_record(kind, index)

    def set_combo_record(self, kind, index, words) -> tuple[bool, list | str]:
        self._log_call("set_combo_record", kind, index, words)
        return self._wire.set_combo_record(kind, index, words)

    def commit_combos(self) -> tuple[bool, dict | str]:
        self._log_call("commit_combos")
        return self._wire.commit_combos()

    # User language slots (cmd 51): the real wire path against the emulated keyboard.
    # A stored or cleared slot changes the language list the way cmd 27 does.

    def _relist_languages(self):
        # The wire read the list again after the write: a slot's fixed code ("qaZZ")
        # is already its alias there (PolyKybd._apply_slot_aliases).
        self._all_languages = list(self._wire.all_languages or self.firmware.languages)
        self._lang_str = "".join(self._all_languages)

    def lang_tag(self, code: str) -> str:
        return self._wire.lang_tag(code)

    def user_lang_tag(self, code: str | None) -> str | None:
        return self._wire.user_lang_tag(code)

    @property
    def user_lang_count(self) -> int:
        return self._wire.user_lang_count

    @property
    def builtin_codes(self) -> list:
        if not self._wire.builtin_codes:      # enumerate_lang() here does not ask the wire
            self._wire.enumerate_lang()
        return self._wire.builtin_codes

    def get_user_lang_info(self, slot) -> tuple[bool, dict | str]:
        self._log_call("get_user_lang_info", slot)
        return self._wire.get_user_lang_info(slot)

    def write_user_lang(self, slot, tag, cells, override=False, outputs=b"",
                        flag=None, direction=None) -> tuple[bool, str]:
        self._log_call("write_user_lang", slot, tag, override)
        ok, msg = self._wire.write_user_lang(slot, tag, cells, override, outputs, flag, direction)
        self._relist_languages()
        return ok, msg

    def clear_user_lang(self, slot) -> tuple[bool, str]:
        self._log_call("clear_user_lang", slot)
        ok, msg = self._wire.clear_user_lang(slot)
        self._relist_languages()
        return ok, msg

    def read_user_lang(self, slot) -> tuple[bool, bytes | str]:
        self._log_call("read_user_lang", slot)
        return self._wire.read_user_lang(slot)

    def read_user_lang_picture(self, slot) -> tuple[bool, str]:
        self._log_call("read_user_lang_picture", slot)
        return self._wire.read_user_lang_picture(slot)

    def write_user_lang_outputs(self, slot, outputs) -> tuple[bool, str]:
        self._log_call("write_user_lang_outputs", slot, len(outputs))
        return self._wire.write_user_lang_outputs(slot, outputs)

    def read_user_lang_outputs(self, slot, length) -> tuple[bool, bytes | str]:
        self._log_call("read_user_lang_outputs", slot, length)
        return self._wire.read_user_lang_outputs(slot, length)

    def set_user_lang_typing(self, mode) -> tuple[bool, str]:
        self._log_call("set_user_lang_typing", mode)
        return self._wire.set_user_lang_typing(mode)

    def get_tap_terms(self) -> tuple[bool, dict | str]:
        self._log_call("get_tap_terms")
        if (refusal := self._too_old("tap_terms")):
            return False, refusal
        return True, self._tap_terms_now()

    def set_tap_terms(self, tapping_term=None, flow_tap_term=None,
                      auto_shift=None, auto_shift_ms=None) -> tuple[bool, dict | str]:
        # Refuses what the firmware refuses: every range is CLOSED.
        from polyhost.device.command_ids import TapTerms
        self._log_call("set_tap_terms", tapping_term, flow_tap_term, auto_shift, auto_shift_ms)
        if tapping_term is None and flow_tap_term is None and auto_shift is None \
                and auto_shift_ms is None:
            return False, "Nothing to set"
        if tapping_term is not None and not TapTerms.tapping_valid(tapping_term):
            return False, f"{tapping_term!r} ms is not a valid tapping term"
        if flow_tap_term is not None and not TapTerms.flow_tap_valid(flow_tap_term):
            return False, f"{flow_tap_term!r} ms is not a valid Flow Tap term"
        if auto_shift_ms is not None and not TapTerms.auto_shift_valid(auto_shift_ms):
            return False, f"{auto_shift_ms!r} ms is not a valid Auto Shift timeout"
        if (refusal := self._too_old("tap_terms")):
            return False, refusal
        if (auto_shift is not None or auto_shift_ms is not None) \
                and (refusal := self._too_old("auto_shift")):
            return False, refusal
        self._forward("set_tap_terms", tapping_term, flow_tap_term, auto_shift, auto_shift_ms)
        if tapping_term is not None:
            self._tapping_term = tapping_term
        if flow_tap_term is not None:
            self._flow_tap_term = flow_tap_term
        if auto_shift is not None:
            self._auto_shift = bool(auto_shift)
        if auto_shift_ms is not None:
            self._auto_shift_ms = auto_shift_ms
        return True, self._tap_terms_now()

    # Agent keys (cmd 45/46, v31+): answered by the emulated firmware over the
    # wire, so the mock keyboard's state is the firmware model's state.
    def _ai_call(self, name, *args):
        self._log_call(name, *args)
        if (refusal := self._too_old("agent_keys")):
            return False, refusal
        self._wire.protocol_version = self.protocol_version
        return getattr(self._wire, name)(*args)

    def ai_query(self):
        return self._ai_call("ai_query")

    def _attention_call(self, name, *args):
        self._log_call(name, *args)
        if (refusal := self._too_old("key_attention")):
            return False, refusal
        self._wire.protocol_version = self.protocol_version
        return getattr(self._wire, name)(*args)

    def key_attention(self, row, col, count=3, period_ms=4000):
        return self._attention_call("key_attention", row, col, count, period_ms)

    def key_attention_cancel(self):
        return self._attention_call("key_attention_cancel")

    def screen_effect(self, payload=None):
        self._log_call("screen_effect", payload)
        if (refusal := self._too_old("screen_fx")):
            return False, refusal
        self._wire.protocol_version = self.protocol_version
        return self._wire.screen_effect(payload)

    def key_guide(self, steps, target_layer, count=12, period_ms=2500):
        self._log_call("key_guide", steps, target_layer, count, period_ms)
        if (refusal := self._too_old("key_guide")):
            return False, refusal
        self._wire.protocol_version = self.protocol_version
        return self._wire.key_guide(steps, target_layer, count, period_ms)

    # ---- host tutorial (cmd 49, v35): through the wire mock, like key attention ----
    def _tutorial_call(self, name, *args):
        self._log_call(name, *args)
        if (refusal := self._too_old("host_tutorial")):
            return False, refusal
        self._wire.protocol_version = self.protocol_version
        return getattr(self._wire, name)(*args)

    def tutorial_info(self):
        return self._tutorial_call("tutorial_info")

    def tutorial_text(self, line0="", line1=""):
        return self._tutorial_call("tutorial_text", line0, line1)

    def tutorial_spotlight(self, keys=None):
        return self._tutorial_call("tutorial_spotlight", keys)

    def tutorial_reveal(self, row, col):
        return self._tutorial_call("tutorial_reveal", row, col)

    def tutorial_arm(self, conds):
        return self._tutorial_call("tutorial_arm", conds)

    def tutorial_poll(self):
        return self._tutorial_call("tutorial_poll")

    def tutorial_end(self):
        return self._tutorial_call("tutorial_end")

    def ai_set_keys(self, states, flags, slots, page=None):
        return self._ai_call("ai_set_keys", states, flags, slots, page)

    def ai_read_events(self, last_seq):
        return self._ai_call("ai_read_events", last_seq)

    def ai_upload_card(self, slot, data):
        return self._ai_call("ai_upload_card", slot, data)

    def _tap_terms_now(self) -> dict:
        from polyhost.device.command_ids import TapTerms
        available = self.supports("auto_shift")
        return {
            "tapping_term": getattr(self, "_tapping_term", TapTerms.DEFAULT_TAPPING_MS),
            "flow_tap_term": getattr(self, "_flow_tap_term", TapTerms.DEFAULT_FLOW_TAP_MS),
            "flow_tap_available": True,
            "auto_shift_available": available,
            "auto_shift": available and getattr(self, "_auto_shift", False),
            "auto_shift_ms": getattr(self, "_auto_shift_ms", TapTerms.DEFAULT_AUTO_SHIFT_MS),
        }

    def set_glyph_script(self, script) -> tuple[bool, str]:
        value = getattr(script, "value", script)
        self._log_call("set_glyph_script", value)
        if (refusal := self._too_old("glyph_script")):
            return False, refusal
        self._forward("set_glyph_script", int(value))
        self._glyph_script = int(value)
        return True, ""

    def get_glyph_script(self) -> tuple[bool, int]:
        self._log_call("get_glyph_script")
        if self._too_old("glyph_script"):
            return False, 0
        return True, getattr(self, "_glyph_script", 0)

    def set_glyph_placement(self, placement) -> tuple[bool, str]:
        value = placement.value if hasattr(placement, "value") else int(placement)
        self._log_call("set_glyph_placement", value)
        if (refusal := self._too_old("glyph_placement")):
            return False, refusal
        if value not in (0, 1):
            return False, f"The keyboard refused glyph-script placement {value}."
        self._forward("set_glyph_placement", int(value))
        self._glyph_placement = int(value)
        return True, "ok"

    def get_glyph_placement(self) -> tuple[bool, int]:
        self._log_call("get_glyph_placement")
        if self._too_old("glyph_placement"):
            return False, 0
        return True, getattr(self, "_glyph_placement", 0)

    def set_glyph_size(self, size) -> tuple[bool, str]:
        value = size.value if hasattr(size, "value") else int(size)
        self._log_call("set_glyph_size", value)
        if (refusal := self._too_old("glyph_size")):
            return False, refusal
        self._forward("set_glyph_size", int(value))
        self._glyph_size = int(value)
        return True, "ok"

    def get_glyph_size(self) -> tuple[bool, int]:
        self._log_call("get_glyph_size")
        if self._too_old("glyph_size"):
            return False, 0
        return True, getattr(self, "_glyph_size", 0)

    def set_regional_mask(self, mask: int) -> tuple[bool, Any]:
        """Answered by the emulated keyboard, so bounds checks and NACKs match the device."""
        self._log_call("set_regional_mask", int(mask))
        return self._wire.set_regional_mask(int(mask))

    def get_regional_mask(self) -> tuple[bool, Any]:
        self._log_call("get_regional_mask")
        return self._wire.get_regional_mask()

    # Not in the call log: read_text_conversion() runs up to 50 times a second.
    def read_text_conversion(self, converts: bool = True) -> tuple[bool, Any]:
        return self._wire.read_text_conversion(converts)

    def send_conversion_pictures(self, strips) -> tuple[bool, Any]:
        return self._wire.send_conversion_pictures(strips)

    def show_candidates(self, serial, page, pages, small, large) -> tuple[bool, Any]:
        return self._wire.show_candidates(serial, page, pages, small, large)

    def answer_conversion(self, ident, used, text) -> tuple[bool, Any]:
        return self._wire.answer_conversion(ident, used, text)

    # --- dynamic macros ---------------------------------------------------
    # Backed by a real byte buffer, not a dict of strings: the whole point of the
    # host-side encoding is the NUL-delimited packing, and a mock that stored macros
    # as separate strings would let a packing bug through untouched.
    MACRO_COUNT = 16
    MACRO_LABEL_LEN = 12
    MACRO_CAPACITY = 2267

    MACRO_STYLES = 4

    def _macro_buf(self) -> bytearray:
        if not hasattr(self, "_macros"):
            self._macros = bytearray(self.MACRO_CAPACITY)
            self._macro_looks = [{"label": "", "style": 0, "icon": 0}
                                 for _ in range(self.MACRO_COUNT)]
        return self._macros

    def get_macro_info(self) -> tuple[bool, dict]:
        self._log_call("get_macro_info")
        if (refusal := self._too_old("macros")):
            return False, refusal
        buf = self._macro_buf()
        used = 0
        for i, b in enumerate(buf):
            if b:
                used = i + 2
        return True, {
            "count": self.MACRO_COUNT,
            "label_len": self.MACRO_LABEL_LEN,
            "capacity": self.MACRO_CAPACITY,
            "used": min(used, self.MACRO_CAPACITY),
            "styles": self.MACRO_STYLES,
        }

    def read_macro_buffer(self, capacity: int) -> tuple[bool, bytes]:
        self._log_call("read_macro_buffer", capacity)
        if (refusal := self._too_old("macros")):
            return False, refusal
        return True, bytes(self._macro_buf()[:capacity])

    def write_macro_buffer(self, data: bytes) -> tuple[bool, int]:
        self._log_call("write_macro_buffer", len(data))
        if (refusal := self._too_old("macros")):
            return False, refusal
        buf = self._macro_buf()
        buf[:len(data)] = data
        return True, len(data)

    def get_macro_look(self, macro_id: int) -> tuple[bool, dict]:
        self._log_call("get_macro_look", macro_id)
        if (refusal := self._too_old("macros")):
            return False, refusal
        self._macro_buf()
        if not 0 <= macro_id < self.MACRO_COUNT:
            return False, "out of range"
        return True, dict(self._macro_looks[macro_id])

    def set_macro_look(self, macro_id: int, text: str,
                       style: int = 0, icon: int = 0) -> tuple[bool, dict]:
        self._log_call("set_macro_look", macro_id, text, style, icon)
        if (refusal := self._too_old("macros")):
            return False, refusal
        self._macro_buf()
        if not 0 <= macro_id < self.MACRO_COUNT:
            return False, "out of range"
        # Mirror the firmware: ASCII only, cut to the stride, and an unknown style
        # stored as INDEX rather than refused.
        clean = "".join(c for c in text if 0x20 <= ord(c) <= 0x7E)[:self.MACRO_LABEL_LEN]
        look = {"label": clean,
                "style": style if 0 <= style < self.MACRO_STYLES else 0,
                "icon": icon & 0xFFFFFFFF}
        self._macro_looks[macro_id] = look
        return True, dict(look)

    def replay_startup_anim(self) -> tuple[bool, Any]:
        self._log_call("replay_startup_anim")
        return self._wire.replay_startup_anim()

    def set_unicode_mode(self, mode: InputMethod,
                         persist: bool = True) -> tuple[bool, str]:
        self._log_call("set_unicode_mode", mode, persist)
        if not persist and (refusal := self._too_old("unicode_mode_volatile")):
            return False, refusal
        if mode is InputMethod.MacCompose and (refusal := self._too_old("mac_compose")):
            return False, refusal
        self._forward("set_unicode_mode", mode, persist)
        self._unicode_mode = mode
        self.log.info("Setting unicode mode to %d", mode.value)
        return True, ""

    def set_os(self, os, pin: bool = False) -> tuple[bool, str]:
        self._log_call("set_os", os, pin)
        if (refusal := self._too_old("os")):
            return False, refusal
        self._forward("set_os", os, pin)
        value = getattr(os, "value", os)
        from polyhost.device.poly_kybd import LINUX_DESKTOPS_45
        from polyhost.device.command_ids import OsType
        if value in {d.value for d in LINUX_DESKTOPS_45} and not self.supports("linux_desktops_45"):
            value = OsType.LINUX.value   # as PolyKybd.set_os(): older firmware NACKs 8..11
        self._os = value
        self._os_pin = pin
        return True, ""

    def get_os(self) -> tuple[bool, int]:
        self._log_call("get_os")
        if self._too_old("os"):
            return False, 0
        return True, getattr(self, "_os", 0)

    # -------------------------------------------------------------------------
    # Key press / release
    # -------------------------------------------------------------------------

    def press_and_release_key(self, keycode: int, duration: int,
                              cancel=None) -> tuple[bool, str]:
        self._log_call("press_and_release_key", keycode, duration)
        return True, ""

    def press_key(self, keycode: int) -> tuple[bool, str]:
        self._log_call("press_key", keycode)
        return True, ""

    def release_key(self, keycode: int) -> tuple[bool, str]:
        self._log_call("release_key", keycode)
        return True, ""

    # -------------------------------------------------------------------------
    # Language
    # -------------------------------------------------------------------------

    def query_current_lang(self) -> tuple[bool, str]:
        self._log_call("query_current_lang")
        if self.firmware.faults.disconnected or self.firmware.deaf():
            return False, "Could not read reply from PolyKybd"
        return True, self._current_lang

    def enumerate_lang(self) -> tuple[bool, str]:
        self._log_call("enumerate_lang")
        if (refusal := self._too_old("packed_lang_list")):
            return False, refusal
        return True, self._lang_str

    def get_lang_list(self) -> list[str]:
        self._log_call("get_lang_list")
        return self._all_languages

    def get_current_lang(self) -> str:
        self._log_call("get_current_lang")
        return self._current_lang

    def change_language(self, lang: str) -> tuple[bool, str]:
        self._log_call("change_language", lang)
        if lang not in self._all_languages:
            return False, f"Language '{lang}' not present on PolyKybd"
        self._current_lang = lang
        return True, lang

    def send_overlay_mapping(self, from_to: dict, reset: bool = False,
                             show: bool = False, dim=frozenset(),
                             no_legend=frozenset()) -> tuple[bool, str]:
        self._log_call("send_overlay_mapping", from_to, reset, show)
        self.last_mapping = from_to
        self.last_mapping_flags = (reset, show)
        self.last_mapping_dim = set(dim)
        self.last_mapping_no_legend = set(no_legend)
        return self._wire.send_overlay_mapping(from_to, reset, show, dim, no_legend)

    def send_overlay(self, filename, on_off=True):
        self.log.info("Send Overlay '%s'...", filename)
        converter = ImageConverter(self.device_settings)
        if not converter:
            return False, f"Invalid file '{filename}'."

        if not converter.open(filename):
            return False, f"Unable to read '{filename}'."

        counter = 0
        all_keys = ""
        for modifier in Modifier:
            overlaymap = converter.extract_overlays(modifier)
            #it is okay if there is no overlay for a modifier
            if overlaymap:
                self.log.debug_detailed("Sending overlays for modifier %s.", modifier)
                if on_off and counter == 0:
                    self.log.debug("Disable overlays...")
                    self.disable_overlays()
                for keycode, overlay_data in overlaymap.items():
                    self.send_smallest_overlay(keycode, modifier, overlaymap)
                all_keys_for_mod = ", ".join(f"{key:#02x}" for key in overlaymap.keys())
                self.log.debug_detailed("Overlays for keycodes %s have been sent.", all_keys_for_mod)
                all_keys += f"(Mod: {modifier}/{modifier.value} {all_keys_for_mod})"
                counter += 1

        if on_off and counter > 0:
            self.log.debug("Enable overlays...")
            self.enable_overlays()

        return True, f"{counter} overlays sent {all_keys}."

    def send_overlays(self, filenames: list, cancel=None) -> bool:
        """Parity with PolyKybd.send_overlays — a no-reuse send is an MRU send
        with a throwaway cache. There is no separate direct path any more."""
        self._log_call("send_overlays", filenames)
        ok = self.send_overlays_mru(
            filenames, OverlayMRUCache(self.device_settings.OVERLAY_MAPPING_CAPACITY), cancel)
        if ok:
            self._sent_overlays.extend(filenames)
        return ok

    def send_overlays_mru(self, filenames: list, cache, cancel=None,
                          synthetic: dict | None = None) -> bool:
        """The real PolyKybd.send_overlays_mru, over the emulated keyboard: the
        same cache decisions, encodings, cancellation and rollback, so the mock
        cannot fall behind the device's signature or behaviour again."""
        self._log_call("send_overlays_mru", filenames)
        self._wire.fontpack_bundle_versions = self.firmware.reported_bundle_versions()
        return self._wire.send_overlays_mru(filenames, cache, cancel, synthetic=synthetic)

    def send_smallest_overlay(self, keycode: int, modifier: Modifier, mapping: dict,
                              clean_slot: bool = True) -> int:
        return self._wire.send_smallest_overlay(keycode, modifier, mapping, clean_slot=clean_slot)

    # -------------------------------------------------------------------------
    # Device commands -- the real PolyKybd over the emulated keyboard
    # -------------------------------------------------------------------------

    def reboot(self) -> tuple[bool, Any]:
        self._log_call("reboot")
        return self._wire.reboot()

    def activate_bootloader(self) -> tuple[bool, Any]:
        self._log_call("activate_bootloader")
        return self._wire.activate_bootloader()

    def set_handedness(self, master_is_left: bool,
                       split_vbus: bool | None = None) -> tuple[bool, Any]:
        self._log_call("set_handedness", master_is_left, split_vbus)
        return self._wire.set_handedness(master_is_left, split_vbus)

    def save_mru(self) -> tuple[bool, Any]:
        self._log_call("save_mru")
        return self._wire.save_mru()

    def get_crash_record(self, which: int = 0) -> tuple[bool, Any]:
        self._log_call("get_crash_record", which)
        return self._wire.get_crash_record(which)

    def clear_crash_record(self) -> tuple[bool, Any]:
        self._log_call("clear_crash_record")
        return self._wire.clear_crash_record()

    def get_rgb_matrix(self) -> tuple[bool, Any]:
        self._log_call("get_rgb_matrix")
        return self._wire.get_rgb_matrix()

    def set_rgb_matrix(self, *, enabled: bool | None = None, effect: int | None = None,
                       brightness: int | None = None, speed: int | None = None,
                       hue: int | None = None, sat: int | None = None,
                       save: bool = False) -> tuple[bool, str]:
        self._log_call("set_rgb_matrix", enabled=enabled, effect=effect, brightness=brightness,
                       speed=speed, hue=hue, sat=sat, save=save)
        return self._wire.set_rgb_matrix(enabled=enabled, effect=effect, brightness=brightness,
                                         speed=speed, hue=hue, sat=sat, save=save)

    def get_uptime_ms(self) -> tuple[bool, Any]:
        self._log_call("get_uptime_ms")
        return self._wire.get_uptime_ms()

    def indicate_device(self, index: int = 0) -> tuple[bool, str]:
        self._log_call("indicate_device", index)
        return self._wire.indicate_device(index)

    def get_switch_matrix(self) -> tuple[bool, Any]:
        self._log_call("get_switch_matrix")
        return self._wire.get_switch_matrix()

    def get_hw_ids(self) -> tuple[bool, Any]:
        self._log_call("get_hw_ids")
        ok, ids = self._wire.get_hw_ids()
        if ok:
            self.hw_ids = ids
        return ok, ids

    # ── inspection helpers ──────────────────────────────────────────────────

    def get_display_bitmap(self, keycode: int, modifier: Modifier) -> bytes | None:
        """Return the 360-byte bitmap shown at (keycode, modifier), or None if blank."""
        return self._sim.get_display_bitmap(keycode, modifier)

    def get_display_image(self, keycode: int, modifier: Modifier) -> "np.ndarray | None":
        """Return the 72x40 bool numpy array shown at (keycode, modifier), or None."""
        return self._sim.get_display_image(keycode, modifier)

    def save_overlay_as_png(self, keycode: int, modifier: Modifier, path: str) -> bool:
        """Save the overlay at (keycode, modifier) as a PNG file for visual inspection."""
        return self._sim.save_as_png(keycode, modifier, path)

    def read_serial(self):
        self._log_call("read_serial")
        return None

    # Bulk pipe: the real probe (bulk_pipe.probe: PING, then the SINK/STAT rate
    # measurement) against the emulated keyboard's pipe (mock_pipe.py). The port
    # it reports opens through bulk_pipe.open_port, so the firmware update and
    # every resource flash stream their chunks over it, as with a keyboard.
    # The pipe is present from protocol 23, as on the firmware; setting
    # `pipe_available` adds or removes it.
    pipe_info = None
    transport = None

    @property
    def pipe_available(self) -> bool:
        return self.firmware.pipe is not None

    @pipe_available.setter
    def pipe_available(self, on: bool) -> None:
        if on and self.firmware.pipe is None:
            self.firmware.pipe = MockPipe(self.firmware)
        elif not on:
            self.firmware.pipe = None

    def probe_bulk_pipe(self) -> str:
        self._log_call("probe_bulk_pipe")
        pipe = self.firmware.pipe
        info = bulk_pipe.probe(pipe.port_name) if pipe is not None else None
        self.pipe_info = info
        self.transport = bulk_pipe.TRANSPORT_PIPE if info else bulk_pipe.TRANSPORT_HID
        return self.transport

    def use_hid_only(self) -> str:
        self._log_call("use_hid_only")
        self.pipe_info = None
        self.transport = "hid"
        return self.transport

    def get_transport(self):
        return self.transport

    def get_pipe_info(self):
        return self.pipe_info

    def get_link_rate_mbps(self):
        return (self.pipe_info or {}).get("rate_mbps")

    def forget_bulk_pipe(self):
        self.pipe_info = None
        self.transport = None

    def get_console_output(self, flush_and_return=True):
        return "" if flush_and_return else None

    def flush_console(self):
        return ""

    def execute_commands(self, command_list, cancel=None):
        for cmd_str in command_list:
            if cancel is not None and cancel.is_set():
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

    # -------------------------------------------------------------------------
    # Dynamic keymap
    # -------------------------------------------------------------------------

    def get_default_layer(self) -> tuple[bool, int]:
        self._log_call("get_default_layer")
        return True, 0

    def get_dynamic_layer_count(self) -> tuple[bool, int]:
        self._log_call("get_dynamic_layer_count")
        return True, self._num_layers

    def get_layer_names(self) -> tuple[bool, list[str]]:
        self._log_call("get_layer_names")
        if self._too_old("layer_names"):
            return False, []
        names = ["Qwerty", "Stag!", "ColemkDH", "Neo", "Workman", "Fn", "Numpad", "Utility"]
        return True, names[:self._num_layers]

    def set_dynamic_keycode(self, layer: int, row: int, col: int, keycode: int) -> tuple[bool, Any]:
        self._log_call("set_dynamic_keycode", layer, row, col, keycode)
        self.log.info("set_dynamic_keycode layer=%d row=%d col=%d keycode=0x%04x",
                      layer, row, col, keycode)
        if (layer >= self._num_layers
                or row >= self.device_settings.MATRIX_ROWS
                or col >= self.device_settings.MATRIX_COLUMNS):
            return False, f"Coordinates ({layer},{row},{col}) out of range"
        self._keymap[layer][row][col] = keycode
        return True, ""

    def reset_dynamic_keymap(self) -> tuple[bool, Any]:
        self._log_call("reset_dynamic_keymap")
        self._keymap = self._fresh_keymap()
        return True, ""

    def _fresh_keymap(self) -> list[list[list[int]]]:
        """What a keymap reset leaves: the default layer 0, empty above it --
        the firmware restores its compiled keymap, not zeros."""
        rows = self.device_settings.MATRIX_ROWS
        cols = self.device_settings.MATRIX_COLUMNS
        keymap = [[[0] * cols for _ in range(rows)] for _ in range(self._num_layers)]
        for (row, col), keycode in self._default_keys.items():
            if row < rows and col < cols and self._num_layers:
                keymap[0][row][col] = keycode
        return keymap

    def base_layer(self) -> dict[str, int]:
        """{"row,col": keycode} of layer 0 as it stands now -- edits through the
        layout editor included -- for the board view."""
        if not self._keymap:
            return {}
        return {f"{r},{c}": kc for r, row in enumerate(self._keymap[0])
                for c, kc in enumerate(row) if kc}

    def get_dynamic_buffer(self) -> tuple[bool, list[int] | None]:
        self._log_call("get_dynamic_buffer")
        flat: list[int] = []
        for layer in range(self._num_layers):
            for row in range(self.device_settings.MATRIX_ROWS):
                for col in range(self.device_settings.MATRIX_COLUMNS):
                    flat.append(self._keymap[layer][row][col])
        return True, flat


# Inspection helpers stay outside the fault plan: they read the simulated
# keyboard rather than talk to it.
_NOT_FAULTABLE = {"get_display_bitmap", "get_display_image", "save_overlay_as_png",
                  "supports", "capabilities", "get_protocol_version"}


def _faultable(fn):
    """Let a FaultPlan fail or raise in ``fn`` by name, the way a device call
    fails: a bool method returns False, a tuple method (False, message)."""
    returns_bool = inspect.signature(fn).return_annotation is bool
    name = fn.__name__

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        if FaultPlan.take(self.faults.raises, name):
            raise OSError(f"{name}: injected fault")
        if FaultPlan.take(self.faults.fail, name):
            self._log_call(name, *args, **kwargs)
            return False if returns_bool else (False, f"{name}: injected fault")
        return fn(self, *args, **kwargs)
    return wrapper


for _name, _fn in list(vars(PolyKybdMock).items()):
    if (inspect.isfunction(_fn) and not _name.startswith("_")
            and _name not in _NOT_FAULTABLE):
        setattr(PolyKybdMock, _name, _faultable(_fn))
del _name, _fn
