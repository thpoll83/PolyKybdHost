"""How the keyboard types the language it shows (HID cmd 51 op 10, protocol v52).

Three ways, chosen per computer and language:

- the computer has a keyboard layout for the language: the keyboard sends its physical
  keys (TYPE_KEYS). Following a remap here would apply it twice.
- otherwise the keyboard types what the user language stores: other keys and Unicode
  characters (TYPE_ALL), or the other keys only when this computer takes no Unicode input
  (TYPE_REMAP).
- the user's own choice (setting "type_as_unicode"): the keyboard types, also when a
  layout is installed. The tray then does not select that layout.

The mode is in the keyboard's RAM. It is sent again after every connect and restart of the
keyboard. Only the program that switches the computer's layout (host.py) knows whether one
types the language; it reports that with layout_types(). Without a report the keyboard types.
"""
import threading
import time

from polyhost.device.command_ids import UserLang
from polyhost.device.poly_kybd import protocol_supports

SETTING = "type_as_unicode"
_READY_TTL_S = 15
_RETRY_S = 30


def tags(value) -> set:
    """The language tags of the setting's value."""
    return {t.strip() for t in value.split(",") if t.strip()} if isinstance(value, str) else set()


class LanguageTyping:
    def __init__(self, core, clock=time.monotonic):
        self._core, self._clock = core, clock
        self._lock = threading.Lock()
        self._lang = None              # the language the keyboard shows
        self._layout = None            # (language, does a layout of this computer type it)
        self._sent = None              # the mode queued or taken by the keyboard
        self._retry_at = 0.0
        self._ready = (None, 0.0)      # (unicode_input_ready(), when it was read)

    def forget_device(self):
        """The keyboard restarted, or it is another one."""
        with self._lock:
            self._sent, self._retry_at = None, 0.0

    def keyboard_shows(self, lang):
        """The probe read the keyboard's language; called on every cycle."""
        self._lang = lang
        self.apply()

    def layout_types(self, lang, typed: bool):
        """The computer's layout was switched for `lang`: does an installed one type it?"""
        self._layout = (lang, bool(typed))
        self.apply()

    def unicode_ready(self) -> bool:
        """Does this computer take Unicode input from the keyboard now?"""
        from polyhost.input.unicode_input import unicode_input_ready
        core = self._core
        if not core.poly_settings.get("unicode_send_composition_mode"):
            return False
        ready, at = self._ready
        method = core._queued_unicode_mode or core._last_pushed_unicode_mode
        if ready is None or ready[0] is not method or self._clock() - at > _READY_TTL_S:
            ready = (method, unicode_input_ready(method))
            self._ready = (ready, self._clock())
        return ready[1]

    def mode_for(self, lang) -> int:
        forced = (self._core.keeb.lang_tag(lang) or lang) in tags(self._core.poly_settings.get(SETTING))
        if not forced and self._layout == (lang, True):
            return UserLang.TYPE_KEYS
        return UserLang.TYPE_ALL if forced or self.unicode_ready() else UserLang.TYPE_REMAP

    def apply(self):
        """Send the mode when it differs from the one the keyboard has."""
        core = self._core
        lang = self._lang
        if (not lang or core.safe_mode or core.paused or not core.connected
                or not protocol_supports(core.keeb.protocol_version, "user_lang_outputs")):
            return
        mode = self.mode_for(lang)
        with self._lock:
            if mode == self._sent or self._clock() < self._retry_at:
                return
            self._sent = mode
        core.log.info("Typing mode %d for %s.", mode, lang)
        core.worker.submit("user_lang_typing", lambda c, m=mode: core.keeb.set_user_lang_typing(m),
                           on_done=lambda _name, result, m=mode: self._done(m, result))

    def _done(self, mode, result):
        if isinstance(result, tuple) and result[0]:
            return
        with self._lock:
            if self._sent == mode:
                self._sent, self._retry_at = None, self._clock() + _RETRY_S
        self._core.log.warning("The keyboard did not take the typing mode %d: %r", mode, result)

    def move_stored_outputs(self):
        """Queue: what this computer kept for a keyboard that could not store it goes to
        the keyboard (services/user_lang_outputs.py)."""
        import os
        from polyhost.services import user_lang_outputs
        core = self._core
        if core.safe_mode or not protocol_supports(core.keeb.protocol_version, "user_lang_outputs"):
            return
        try:
            if not os.listdir(user_lang_outputs.store_dir()):
                return
        except OSError:
            return
        core.worker.submit("user_lang_move_outputs", self._move_job)

    def _move_job(self, cancel):
        from polyhost.services import user_lang_outputs, user_languages
        core, moved = self._core, 0
        for slot in range(core.keeb.user_lang_count):
            if cancel.is_set():
                break
            ok, info = core.keeb.get_user_lang_info(slot)
            if not ok or not info["filled"] or info["output_length"]:
                continue
            if not user_lang_outputs.kept_for(info["tag"], info["crc"]):
                continue
            ok, cells = core.keeb.read_user_lang(slot)
            if not ok:
                continue
            try:
                data = user_lang_outputs.load(info["tag"], cells)
                keys = user_lang_outputs.merge(user_languages.decode(cells),
                                               user_lang_outputs.decode(data))
                data = user_lang_outputs.encode(user_lang_outputs.split(keys)[1])
                ok, msg = core.keeb.write_user_lang_outputs(slot, data)
                if ok:
                    user_lang_outputs.save(info["tag"], cells, b"")
                    moved += 1
                else:
                    core.log.warning("Outputs of %s: %s", info["tag"], msg)
            except (OSError, user_languages.UserLanguageError) as e:
                core.log.warning("Outputs of %s: %s", info["tag"], e)
        if moved:
            core.log.info("Stored what %d user language(s) type on the keyboard.", moved)
        return True, moved
