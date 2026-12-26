"""The custom language being edited in the Custom languages tab. No Qt in here.

A key in it is {"normal", "shift", "caps", "altgr", "shift_altgr", "output"}, each only when
set, as user_lang_outputs.split() takes it.
"""
import copy
import string

from polyhost.services import user_lang_outputs, user_languages
from polyhost.services.user_languages import LEVEL_NAMES, UserLanguageError


def output_kind(output):
    """"" for the computer's layout, else "legend", "unicode", "remap" or "dead"."""
    if not output:
        return ""
    return output if isinstance(output, str) else next(
        k for k in ("unicode", "remap", "dead") if k in output)


class Draft:

    def __init__(self, tag="", override=False, keys=None, flag=None, direction=None):
        self.tag, self.override, self.keys, self.flag = tag, override, {}, flag
        self.direction = direction           # "ltr" or "rtl", None: the letters decide
        for name, spec in (keys or {}).items():
            spec = copy.deepcopy(spec)
            for level, out in (spec.get("output") or {}).items():
                # The dead-key glyph follows from the mark; the field stays empty.
                if (output_kind(out) == "dead"
                        and spec.get(level) == user_lang_outputs.DEAD_GLYPHS.get(out["dead"])):
                    spec.pop(level)
            self.keys[name] = spec

    def same_as(self, other):
        return (self.tag, self.override, self.flag, self.direction, self.description()) == \
            (other.tag, other.override, other.flag, other.direction, other.description())

    def right_to_left(self):
        """The keyboard draws the brackets mirrored."""
        return user_languages.right_to_left(
            (self.legend(f"KC_{c}", "normal") for c in string.ascii_uppercase), self.direction)

    def changed_keys(self, other):
        """The keys that differ from `other`, in its order and then this one's."""
        mine, theirs = self.description(), other.description()
        return [k for k in {**theirs, **mine} if mine.get(k) != theirs.get(k)]

    def legend(self, key, level):
        return self.keys.get(key, {}).get(level) or ""

    def output(self, key, level):
        return (self.keys.get(key, {}).get("output") or {}).get(level)

    def set_legend(self, key, level, text):
        """Set one legend. The Shift legend follows a one-letter normal legend while it
        is empty or still the capital of the old one."""
        old = self.legend(key, "normal")
        self._set_text(key, level, text)
        if level == "normal" and self.legend(key, "shift") in ("", _capital(old)):
            self._set_text(key, "shift", _capital(text))

    def _set_text(self, key, level, text):
        """A new legend types itself, unless the user chose what the level types."""
        new = not self.legend(key, level)
        self.keys.setdefault(key, {})[level] = text
        types_itself = bool(text) and user_lang_outputs.typed_text(text) is not None
        if new and types_itself and not self.output(key, level):
            self.set_output(key, level, "legend")
        elif self.output(key, level) == "legend" and not types_itself:
            self.set_output(key, level, None)

    def set_output(self, key, level, output):
        outputs = self.keys.setdefault(key, {}).setdefault("output", {})
        if output:
            outputs[level] = output
        else:
            outputs.pop(level, None)

    def without_output(self):
        """[(key, level)] of the legends that could type themselves and do not."""
        return [(key, level) for key, spec in self.keys.items() for level in LEVEL_NAMES
                if spec.get(level) and not self.output(key, level)
                and user_lang_outputs.typed_text(spec[level]) is not None]

    def caps_as(self, key):
        """The level that Caps Lock follows on this key, "" when it has an output or a
        legend of its own. The rule of the firmware (base/user_lang_output.h, uout_cell)."""
        caps = self.legend(key, "caps")
        if self.output(key, "caps"):
            return ""
        if not caps:
            return "shift"
        return next((v for v in ("normal", "shift") if self.legend(key, v) == caps), "")

    def description(self):
        """The keys as user_language_define() takes them. An empty Shift legend stays
        in it, so that the capital is not filled in for a legend the user removed."""
        out = {}
        for key, spec in self.keys.items():
            shown = {v: spec[v] for v in LEVEL_NAMES if spec.get(v)}
            if spec.get("output"):
                shown["output"] = dict(spec["output"])
            if shown:
                shown.setdefault("shift", "")
                out[key] = shown
        return out

    def key_error(self, key):
        """Why this key cannot be stored, "" when it can."""
        spec = self.description().get(key)
        try:
            if spec:
                user_lang_outputs.normalize({key: spec})
        except UserLanguageError as e:
            return str(e)
        return ""

    def error(self):
        """Why the keys and the tag cannot be stored, "" when they can."""
        try:
            user_languages.check_tag(self.tag)
            user_lang_outputs.normalize(self.description())
        except UserLanguageError as e:
            return str(e)
        return ""


def _capital(text):
    return text.upper() if len(text) == 1 and len(text.upper()) == 1 and text.upper() != text \
        else ""
