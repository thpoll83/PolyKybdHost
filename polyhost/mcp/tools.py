"""The MCP server's tools, and the allow-list of control methods they reach.

Plan and security model: docs/mcp-server-plan.md. Every tool calls the running
host through the control socket with the local authkey, the same way polyctl
does, so it can do only what polyctl can do for this user, and less:

* `TOOL_METHODS` is the allow-list. `HostLink.call()` refuses every method that is
  not on it before anything is sent. tests/mcp/tools_test.py freezes it.
* `settings.get` is allowed for the keys in `READABLE_SETTINGS` only.
* The connection names itself with `client.identify`, and the host then refuses
  it while its `mcp_enabled` setting is off, and checks the same allow-list again
  (ControlServer._mcp_refusal). A host that does not know `client.identify` is
  refused (OLD_HOST): it could apply neither check.
* Every result is built field by field from `RESULT_FIELDS`, never by passing a
  host reply through, so a field added to `status.get` later is not returned.
"""
from __future__ import annotations

import json
import pathlib

from polyhost.device.command_ids import (GlyphPlacement, GlyphScript, GlyphSize,  # stdlib Enum, no Qt
                                         IdleStyle, IdleTimeout)
from polyhost.server import protocol as p
from polyhost.services import screen_fx
from polyhost.services.keycode_text import keycode_text, parse_keycode
from polyhost.services.key_names import KeyRefError, load_table

MATRIX_ROWS = 10
MATRIX_COLUMNS = 8
BRIGHTNESS_MAX = 50  # PolyKybd.set_brightness clamps to 0..50

MAPPING_FILE = (pathlib.Path(__file__).resolve().parent.parent
                / "res" / "overlay-mapping.poly.yaml")

DAYLIGHT_SETTING = "brightness_set_daylight_dependent"
READABLE_SETTINGS = frozenset({DAYLIGHT_SETTING})

# Lowercase names for the enum values. A closed list here even for GlyphScript,
# whose wire range is open: the firmware ACKs an unknown script without drawing it.
IDLE_STYLES = {s.name.lower(): s.value for s in IdleStyle}
GLYPH_SCRIPTS = {s.name.lower(): s.value for s in GlyphScript}

NOT_RUNNING = "PolyKybdHost is not running. Start it, then try again."
OLD_HOST = ("The running PolyKybdHost is older than this MCP server and cannot apply "
            "its AI-assistant setting. Update PolyKybdHost, then try again.")


class ToolError(Exception):
    """A tool failed in a way the assistant should read: shown with isError true."""


class HostUnavailable(ToolError):
    def __init__(self):
        super().__init__(NOT_RUNNING)


class MethodNotAllowed(ToolError):
    pass


# ---------------------------------------------------------------------------
# The connection to the host
# ---------------------------------------------------------------------------

# Calls that do more when they run twice: a lost reply cannot tell whether the host
# ran the first one, so these are not sent again after a reconnect.
NOT_REPEATED = frozenset({
    p.M_ASSISTANT_UNDO, p.M_TUTORIAL_ACTION, p.M_TUTORIAL_START, p.M_ASSISTANT_KEYS_SET,
    p.M_ASSISTANT_COMBO_SET, p.M_ASSISTANT_MACRO_SET, p.M_ASSISTANT_MACRO_CLEAR,
    p.M_ASSISTANT_ULANG_DEFINE, p.M_ASSISTANT_ULANG_CLEAR,
})
LOST_REPLY = ("the connection to PolyKybdHost was lost during the call, so it may or may "
              "not have run; check with list_changes or tutorial_status before trying again")


def _disabled_message(message: str) -> str:
    """The host's refusal, with the polyctl command that works here: this server was
    started with it, and a bare polyctl is often not on the PATH (a venv install)."""
    from polyhost.mcp.setup import command_line
    from polyhost.services.agents.hook_install import polyctl_argv
    command = command_line(polyctl_argv() + ["settings", "set", "mcp_enabled", "true"])
    return f"{message} On this computer: {command}"


class McpDisabled(ToolError):
    """The host refused the call because AI assistants are turned off (mcp_enabled)."""


class HostLink:
    """A lazily opened control-socket client that sends allowed methods only.

    `connect` returns an object with `call(method, params)` and `close()`
    (polyctl's RpcClient). A host that is not running, or one that went away,
    raises HostUnavailable; the next call tries to connect again."""

    def __init__(self, connect=None):
        self._connect = connect or _default_connect
        self._client = None

    def call(self, method, params=None):
        params = params or {}
        if method not in ALLOWED_METHODS:
            raise MethodNotAllowed(f"the MCP server does not use {method}")
        if method == p.M_SETTINGS_GET and params.get("key") not in READABLE_SETTINGS:
            raise MethodNotAllowed(f"the MCP server does not read the setting {params.get('key')!r}")
        from polyhost.cli.polyctl import RpcError
        for attempt in (0, 1):
            client = self._open()
            try:
                return client.call(method, params)
            except RpcError as exc:
                if exc.code == p.ERR_MCP_DISABLED:
                    raise McpDisabled(_disabled_message(exc.message)) from None
                raise ToolError(exc.message) from None
            except (EOFError, OSError):
                # The host restarted since the last call: reconnect once.
                self.close()
                if method in NOT_REPEATED:
                    raise ToolError(LOST_REPLY) from None
                if attempt:
                    raise HostUnavailable() from None
        raise HostUnavailable()

    def _open(self):
        if self._client is None:
            from polyhost.cli.polyctl import RpcError
            try:
                client = self._connect()
            except RpcError as exc:
                # A host of another control-protocol version: say so, not "not running".
                raise ToolError(exc.message) from None
            except (EOFError, OSError):
                raise HostUnavailable() from None
            try:
                # Name this connection, so the host applies its mcp_enabled setting.
                client.call(p.M_CLIENT_IDENTIFY, {"client": "mcp"})
            except RpcError as exc:
                client.close()
                if exc.code == p.ERR_METHOD_NOT_FOUND:
                    # Fail closed: a host older than client.identify cannot apply the
                    # mcp_enabled setting or its own allow-list check.
                    raise ToolError(OLD_HOST) from None
                raise ToolError(exc.message) from None
            except (EOFError, OSError):
                client.close()
                raise HostUnavailable() from None
            self._client = client
        return self._client

    def close(self):
        if self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None


def _default_connect():
    from polyhost.cli.polyctl import connect
    return connect()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _layer_arg(args, key="layer", default=0):
    layer = args.get(key, default)
    if not isinstance(layer, int) or isinstance(layer, bool) or layer < 0:
        raise ToolError(f"'{key}' must be a layer number, 0 or more")
    return layer


def _keymap(link, layer):
    """(layer_count, buffer) with `layer` checked against the keyboard's count."""
    count = link.call(p.M_KEYMAP_LAYER_COUNT)
    if layer >= count:
        raise ToolError(f"the keyboard has layers 0 to {count - 1}, not {layer}")
    buffer = link.call(p.M_KEYMAP_BUFFER)
    if len(buffer) < count * MATRIX_ROWS * MATRIX_COLUMNS:
        raise ToolError("the keyboard sent a short keymap; try again")
    return count, buffer


def _code_at(buffer, layer, row, col):
    return buffer[(layer * MATRIX_ROWS + row) * MATRIX_COLUMNS + col]


def _name(code):
    return keycode_text(code, empty="KC_NO")


_SHORT = None


def _short_name(code):
    """The shortest QMK name of a keycode (KC_ESC, not KC_ESCAPE), without the KC_
    prefix, for the drawing. A composite keycode such as MO(1) as keycode_text()
    writes it. Names of underscores or X only (_______, XXXXXXX) are skipped."""
    global _SHORT
    if _SHORT is None:
        from polyhost.services.keycode_text import keycode_tables
        _SHORT = {}
        for name, value in keycode_tables()[0].items():
            if name.strip("_X") and (value not in _SHORT or len(name) < len(_SHORT[value])):
                _SHORT[value] = name
    name = _name(code)
    if not any(c in name for c in "()") and code in _SHORT:
        name = _SHORT[code]
    return name[3:] if name.startswith("KC_") else name


KEY_LOOKUP_HINT = "; list_keys shows every key with its name and keycode"


def _key_error(exc) -> str:
    """A key that could not be found, with where to look the key up."""
    return f"{exc}{KEY_LOOKUP_HINT}"


def _table(link):
    """The key table, or an error on a keyboard that has none (split42)."""
    status = link.call(p.M_STATUS_GET)
    name = str(status.get("name") or "")
    if "split42" in name.lower():
        raise ToolError(f"the key tools support the split72 only, and this keyboard is "
                        f"{name}")
    return load_table("split72")


def _choice(value, choices, what):
    if not isinstance(value, str) or value.lower() not in choices:
        raise ToolError(f"unknown {what} {value!r}; use one of: {', '.join(choices)}")
    return choices[value.lower()]


def _app_names(path=MAPPING_FILE):
    import yaml
    try:
        with open(path, encoding="utf-8") as f:
            mapping = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ToolError(f"cannot read the overlay mapping file: {exc}") from None
    names = set()
    for key in mapping if isinstance(mapping, dict) else ():
        names.update(n.strip() for n in str(key).split(",") if n.strip())
    return sorted(names)


# ---------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------

def get_status(link, args):
    try:
        s = link.call(p.M_STATUS_GET)
    except McpDisabled as exc:
        # The one answer a turned-off host still gives: that it is off, and how the
        # user turns it on. The assistant cannot turn it on (settings.set is not on
        # the allow-list); the user does.
        return {"mcp_enabled": False, "note": str(exc)}
    return {
        "mcp_enabled": True,
        "connected": bool(s.get("connected")),
        "device_present": bool(s.get("device_present")),
        "paused": bool(s.get("paused")),
        "keyboard": s.get("name"),
        "fw_version": s.get("fw_version"),
        "protocol": s.get("protocol"),
        "hw_version": s.get("hw_version"),
        "current_language": s.get("current_lang"),
        "host_version": s.get("host_version"),
        "safe_mode": bool(s.get("safe_mode")),
        "overlays": _overlay_status(s.get("overlays")),
    }


def _overlay_status(o):
    """The overlay part of get_status; None from a host without it."""
    if not isinstance(o, dict):
        return None
    shown = o.get("shown")
    expiry = o.get("next_expiry_in_s")
    return {"shown": None if shown is None else bool(shown),
            "app": None if o.get("app") is None else str(o.get("app")),
            "generic_overlays_enabled": bool(o.get("generic_overlays_enabled")),
            "next_expiry_in_s": expiry if isinstance(expiry, int)
                                and not isinstance(expiry, bool) else None}


def list_languages(link, args):
    return {"languages": [str(code) for code in link.call(p.M_LANG_LIST)]}


def get_keymap(link, args):
    layer = _layer_arg(args)
    table = _table(link)
    count, buffer = _keymap(link, layer)
    return {
        "layer": layer,
        "layer_count": count,
        "keys": {name: _name(_code_at(buffer, layer, *table.by_name[name]))
                 for name in table.names()},
    }


def list_app_overlays(link, args):
    return {"apps": _app_names()}


def set_language(link, args):
    lang = args.get("lang")
    known = [str(c) for c in link.call(p.M_LANG_LIST)]
    if lang not in known:
        raise ToolError(f"unknown language {lang!r}; the keyboard has: {', '.join(known)}")
    link.call(p.M_LANG_SET, {"lang": lang})
    return {"language": lang}


def set_brightness(link, args):
    value = args.get("value")
    if value == "default":
        daylight = bool(link.call(p.M_SETTINGS_GET, {"key": DAYLIGHT_SETTING}))
        link.call(p.M_DAYLIGHT_REFRESH)
        return {"mode": "daylight" if daylight else "keyboard"}
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= BRIGHTNESS_MAX:
        raise ToolError(f"brightness is a number from 0 to {BRIGHTNESS_MAX}, or \"default\"")
    link.call(p.M_BRIGHTNESS_SET, {"value": value})
    return {"brightness": value}


def set_idle_style(link, args):
    value = _choice(args.get("style"), IDLE_STYLES, "idle style")
    link.call(p.M_IDLE_STYLE_SET, {"value": value})
    return {"idle_style": args["style"].lower()}


def set_glyph_script(link, args):
    value = _choice(args.get("script"), GLYPH_SCRIPTS, "glyph script")
    link.call(p.M_GLYPH_SCRIPT_SET, {"value": value})
    return {"glyph_script": args["script"].lower()}


# ---------------------------------------------------------------------------
# Settings: read them all, and the ones version 1 could not set
# ---------------------------------------------------------------------------

IDLE_TIMEOUTS = {t.seconds: t.value for t in IdleTimeout}
LEGEND_SIZES = {s.name.lower(): s.value for s in GlyphSize}
LEGEND_PLACEMENTS = {pl.name.lower(): pl.value for pl in GlyphPlacement}
TAP_TERM_FIELDS = ("tapping_term", "flow_tap_term", "auto_shift", "auto_shift_ms")


def _name_of(enum_cls, value):
    """The lower-case enum name of a value, the number itself for one this host does
    not know, None when the keyboard did not answer."""
    if value is None:
        return None
    try:
        return enum_cls(value).name.lower()
    except ValueError:
        return value


def _optional(link, method):
    """A getter's value, or None when the keyboard is too old for it or refuses."""
    try:
        return link.call(method)
    except ToolError:
        return None


def _idle_timeout_s(link):
    reply = _optional(link, p.M_IDLE_TIMEOUT_GET)
    if isinstance(reply, (list, tuple)) and len(reply) == 2:
        return reply[1]
    return None


def _tap_terms(link):
    reply = _optional(link, p.M_TAP_TERMS_GET)
    if not isinstance(reply, dict):
        return None
    return {k: reply.get(k) for k in TAP_TERM_FIELDS}


def get_settings(link, args):
    s = link.call(p.M_STATUS_GET)
    bright = s.get("brightness") if isinstance(s.get("brightness"), dict) else {}
    daylight = bool(bright.get("daylight"))
    level = bright.get("level")
    host_os, unicode_mode = s.get("host_os"), s.get("unicode_mode")
    return {
        "language": s.get("current_lang"),
        "brightness": {"mode": "daylight" if daylight else "manual",
                       "level": level if isinstance(level, int) and not isinstance(level, bool)
                       else None},
        "idle_style": _name_of(IdleStyle, _optional(link, p.M_IDLE_STYLE_GET)),
        "idle_timeout_s": _idle_timeout_s(link),
        "glyph_script": _name_of(GlyphScript, _optional(link, p.M_GLYPH_SCRIPT_GET)),
        "legend_size": _name_of(GlyphSize, _optional(link, p.M_GLYPH_SIZE_GET)),
        "legend_placement": _name_of(GlyphPlacement, _optional(link, p.M_GLYPH_PLACEMENT_GET)),
        "tap_terms": _tap_terms(link),
        "host_os": str(host_os).lower() if host_os else None,
        "unicode_mode": str(unicode_mode).lower() if unicode_mode else None,
        "note": ("brightness.level is the last level PolyKybdHost sent (null if none "
                 "yet); host_os and unicode_mode are set by PolyKybdHost on its own."),
    }


def set_idle_timeout(link, args):
    seconds = args.get("seconds")
    if isinstance(seconds, bool) or seconds not in IDLE_TIMEOUTS:
        raise ToolError(f"seconds is one of {', '.join(map(str, IDLE_TIMEOUTS))}")
    previous = _idle_timeout_s(link)
    link.call(p.M_IDLE_TIMEOUT_SET, {"value": IDLE_TIMEOUTS[seconds]})
    return {"idle_timeout_s": seconds, "previous": previous}


def set_legend_size(link, args):
    value = _choice(args.get("size"), LEGEND_SIZES, "legend size")
    previous = _name_of(GlyphSize, _optional(link, p.M_GLYPH_SIZE_GET))
    link.call(p.M_GLYPH_SIZE_SET, {"value": value})
    return {"legend_size": args["size"].lower(), "previous": previous}


def set_legend_placement(link, args):
    value = _choice(args.get("placement"), LEGEND_PLACEMENTS, "legend placement")
    previous = _name_of(GlyphPlacement, _optional(link, p.M_GLYPH_PLACEMENT_GET))
    link.call(p.M_GLYPH_PLACEMENT_SET, {"value": value})
    return {"legend_placement": args["placement"].lower(), "previous": previous}


def set_tap_terms(link, args):
    params = {}
    for key in ("tapping_term", "flow_tap_term", "auto_shift_ms"):
        if key in args:
            value = args[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ToolError(f"{key} is a number of milliseconds")
            params[key] = value
    if "auto_shift" in args:
        if not isinstance(args["auto_shift"], bool):
            raise ToolError("auto_shift is true or false")
        params["auto_shift"] = args["auto_shift"]
    if not params:
        raise ToolError(f"give at least one of {', '.join(TAP_TERM_FIELDS)}")
    previous = _tap_terms(link)
    after = link.call(p.M_TAP_TERMS_SET, params)
    return {"tap_terms": {k: after.get(k) for k in TAP_TERM_FIELDS}
            if isinstance(after, dict) else None,
            "previous": previous}


# ---------------------------------------------------------------------------
# Legends: what a key shows in a language, and which key shows a character
# ---------------------------------------------------------------------------

FIND_MAX_CHARS = 32
_LANG_TABLE = None


def _lang_table():
    global _LANG_TABLE
    if _LANG_TABLE is None:
        from polyhost.services.lang_legends import SYSTEM, LangTable
        _LANG_TABLE = LangTable(system=SYSTEM)
    if not _LANG_TABLE.ok:
        raise ToolError(f"the language table is not available: {_LANG_TABLE.reason}")
    return _LANG_TABLE


def _language_legends(link, language):
    """(code, source, {keycode: legends}) for `language`, or the current one when it
    is None. A filled user slot with the code takes priority over the table, as on
    the keyboard."""
    from polyhost.services import lang_legends, user_lang_outputs
    status = link.call(p.M_STATUS_GET)
    code = language if language is not None else status.get("current_lang")
    if not isinstance(code, str) or not code:
        raise ToolError("language is a code such as deDE; the keyboard reported none")
    code = lang_legends.compact_code(code)
    table = _lang_table()
    # One request, so a slot's code and its legends come from the same read (the host
    # holds its user-language lock for the whole request).
    slots = _optional(link, p.M_ULANG_GET)
    if isinstance(slots, dict) and any(
            s.get("filled") and lang_legends.compact_code(s.get("code") or "") == code
            for s in slots.get("slots") or []):
        slots = link.call(p.M_ULANG_GET, {"with_keys": True}) or {}
        for slot in slots.get("slots") or []:
            if slot.get("filled") and lang_legends.compact_code(slot.get("code") or "") == code:
                en_us = table.language_legends("enUS")
                return code, f"user language slot {slot['slot']}", \
                    lang_legends.slot_legends(slot.get("keys") or {}, en_us)
    legends = table.language_legends(code)
    if legends is None:
        raise ToolError(f"{code} is not a known language; list_languages shows the "
                        f"keyboard's languages")
    return code, f"the language table of firmware {table.table_fw_version}", {
        kc: {level: text and user_lang_outputs.readable(text) for level, text in legend.items()}
        for kc, legend in legends.items()}


QK_MOD_TAP, QK_LAYER_TAP_MAX = 0x2000, 0x4FFF   # QMK: MT() 0x2000.., LT() 0x4000..0x4FFF


def _tap_keycode(code):
    """The keycode a key types when tapped: the inner basic keycode of a mod-tap or
    layer-tap (MT(MOD_LCTL, KC_A) types a), the keycode itself otherwise."""
    return code & 0xFF if QK_MOD_TAP <= code <= QK_LAYER_TAP_MAX else code


def _keys_by_keycode(link):
    """{tap keycode: [(key name, keycode on the key)]} for the base layer."""
    table = _table(link)
    _count, buffer = _keymap(link, 0)
    out = {}
    for name in table.names():
        code = _code_at(buffer, 0, *table.by_name[name])
        out.setdefault(_tap_keycode(code), []).append((name, code))
    return out


def get_legends(link, args):
    language = args.get("language")
    if language is not None and not isinstance(language, str):
        raise ToolError("language is a code such as deDE")
    code, source, legends = _language_legends(link, language)
    keys = {}
    for tap, entries in _keys_by_keycode(link).items():
        legend = legends.get(tap)
        for name, on_key in entries:
            if legend:
                keys[name] = {"keycode": _name(on_key), **legend}
    return {"language": code, "source": source, "keys": keys,
            "note": ("Legends of the base layer's letter, digit and punctuation keys. "
                     "normal is what the key types, shift with Shift held, altgr with "
                     "AltGr held. A null shift means the key has no Shift legend of its "
                     "own and shows its normal legend with Shift held; a null altgr "
                     "means no AltGr legend.")}


def find_character(link, args):
    from polyhost.services import lang_legends
    text = args.get("text")
    if not isinstance(text, str) or not text:
        raise ToolError("text is the characters to look for")
    if len(text) > FIND_MAX_CHARS:
        raise ToolError(f"text is at most {FIND_MAX_CHARS} characters")
    language = args.get("language")
    if language is not None and not isinstance(language, str):
        raise ToolError("language is a code such as deDE")
    code, source, legends = _language_legends(link, language)
    keys = _keys_by_keycode(link)
    found = []
    for entry in lang_legends.find(text, legends):
        found.append({"char": entry["char"],
                      "keys": [{"key": name, "keycode": _name(on_key), "hold": m["hold"]}
                               for m in entry["matches"]
                               for name, on_key in keys.get(m["keycode"], [])]})
    return {"language": code, "source": source, "characters": found,
            "note": ("hold is the modifier to hold: none, shift or altgr. A character "
                     "with no keys is on no base-layer legend of this language.")}


def list_keys(link, args):
    layer = _layer_arg(args)
    table = _table(link)
    _count, buffer = _keymap(link, layer)
    keys = []
    for name in table.names():
        row, col = table.by_name[name]
        keys.append({
            "key": name,
            "row": row,
            "col": col,
            "thumb": name in table.thumb,
            "has_display": name not in table.no_display,
            "keycode": _name(_code_at(buffer, layer, row, col)),
            "base": _name(_code_at(buffer, 0, row, col)),
        })
    return {"layer": layer, "keys": keys}


def show_layout(link, args):
    layer = _layer_arg(args)
    table = _table(link)
    _count, buffer = _keymap(link, layer)

    def cell(name):
        return _short_name(_code_at(buffer, layer, *table.by_name[name]))

    return {
        "layer": layer,
        "layout": (f"Layer {layer}, keycodes as their shortest QMK names without KC_ "
                   f"(ESC is KC_ESC). Column headers are L:X and R:X, "
                   f"rows are Y, so a key's name is <header>.<Y>.\n" + table.grid(cell)),
    }


UNDO_NOTE = ("The keyboard stores the change at once. undo puts back the last change "
             "made through these tools, also in a later chat.")
SET_KEYS_MAX = MATRIX_ROWS * MATRIX_COLUMNS   # one layer's keys in one call


def _keycode(value, what="keycode"):
    try:
        return parse_keycode(str(value if value is not None else ""))
    except ValueError as exc:
        raise ToolError(f"{what}: {exc}") from None


def _resolve_changes(link, items):
    """[(name, layer, row, col, code)] for a list of {key, keycode, layer?}. Every
    entry is checked before anything is written."""
    if not isinstance(items, list) or not items:
        raise ToolError("changes is a non-empty list of {key, keycode, layer}")
    if len(items) > SET_KEYS_MAX:
        raise ToolError(f"at most {SET_KEYS_MAX} keys in one call")
    table = _table(link)
    _count, buffer = _keymap(link, 0)
    base = {pos: _code_at(buffer, 0, *pos) for pos in table.by_pos}
    out = []
    for i, item in enumerate(items):
        if not isinstance(item, dict) or set(item) - {"key", "keycode", "layer"}:
            raise ToolError(f"change {i + 1}: an object with key, keycode and layer")
        layer = _layer_arg(item)
        code = _keycode(item.get("keycode"), f"change {i + 1}")
        try:
            name = table.resolve(item.get("key"), base, parse_keycode)
        except KeyRefError as exc:
            raise ToolError(f"change {i + 1}: {_key_error(exc)}") from None
        out.append((name, layer, *table.by_name[name], code))
    return out


def _write_keys(link, plan):
    result = link.call(p.M_ASSISTANT_KEYS_SET, {"changes": [
        {"layer": layer, "row": row, "col": col, "keycode": code}
        for _name_, layer, row, col, code in plan]})
    prev = {(c["layer"], c["row"], c["col"]): c["previous"]
            for c in (result or {}).get("changes") or []}
    return [{"key": name, "layer": layer, "keycode": _name(code),
             "previous": _name(prev.get((layer, row, col), 0))}
            for name, layer, row, col, code in plan]


def set_key(link, args):
    plan = _resolve_changes(link, [{k: args[k] for k in ("key", "keycode", "layer")
                                    if k in args}])
    done = _write_keys(link, plan)[0]
    return {**done, "note": UNDO_NOTE}


def set_keys(link, args):
    """Several keys at once: all checked first, written together, undone together."""
    return {"changes": _write_keys(link, _resolve_changes(link, args.get("changes"))),
            "note": UNDO_NOTE}


def swap_keys(link, args):
    layer = _layer_arg(args)
    table = _table(link)
    _count, buffer = _keymap(link, layer)
    _c0, buffer0 = (_count, buffer) if layer == 0 else _keymap(link, 0)
    base = {pos: _code_at(buffer0, 0, *pos) for pos in table.by_pos}
    names = []
    for ref in (args.get("a"), args.get("b")):
        try:
            names.append(table.resolve(ref, base, parse_keycode))
        except KeyRefError as exc:
            raise ToolError(_key_error(exc)) from None
    if names[0] == names[1]:
        raise ToolError("a and b are the same key")
    pos = [table.by_name[n] for n in names]
    codes = [_code_at(buffer, layer, *xy) for xy in pos]
    plan = [(names[0], layer, *pos[0], codes[1]), (names[1], layer, *pos[1], codes[0])]
    return {"changes": _write_keys(link, plan), "note": UNDO_NOTE}


def list_changes(link, args):
    result = link.call(p.M_ASSISTANT_CHANGES) or {}
    table = None   # loaded for the first key entry: combos and macros need no key names
    out = []
    for e in result.get("changes") or []:
        entry = {"group": int(e.get("group", 0)), "time": int(e.get("time", 0)),
                 "kind": str(e.get("kind"))}
        t = e.get("target") or {}
        if entry["kind"] == "key":
            table = table or _table(link)
            entry.update(key=table.name_at(t.get("row", -1), t.get("col", -1)),
                         layer=t.get("layer"), before=_name(e.get("before") or 0),
                         after=_name(e.get("after") or 0))
        elif entry["kind"] == "macro":
            entry.update(macro=t.get("id"), before=e.get("before"), after=e.get("after"))
        elif entry["kind"] == "user_lang":
            def lang(state):
                return None if not state else {"tag": state.get("tag") or state.get("code"),
                                               "override": bool(state.get("override"))}
            entry.update(slot=t.get("slot"), before=lang(e.get("before")), after=lang(e.get("after")))
        else:
            entry.update(slot=t.get("slot"), before=_record(entry["kind"], e.get("before")),
                         after=_record(entry["kind"], e.get("after")))
        out.append(entry)
    return {"changes": out, "kept": int(result.get("max") or 0)}


def undo(link, args):
    result = link.call(p.M_ASSISTANT_UNDO) or {}
    return {"undone": len(result.get("undone") or []),
            "skipped": [{"kind": str(e.get("kind")), "target": e.get("target")}
                        for e in result.get("skipped") or []],
            "note": ("A change that something else changed since is skipped. Call undo "
                     "again for the group before.")}


# -- lighting ------------------------------------------------------------------

RGB_FIELDS = ("enabled", "effect", "brightness", "speed", "hue", "sat")


def get_lighting(link, args):
    state = link.call(p.M_RGB_MATRIX_GET) or {}
    return {k: state.get(k) for k in RGB_FIELDS if k in state}


def set_lighting(link, args):
    values = {}
    if "enabled" in args:
        if not isinstance(args["enabled"], bool):
            raise ToolError("enabled is true or false")
        values["enabled"] = args["enabled"]
    for k in RGB_FIELDS[1:]:
        if k in args:
            v = args[k]
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 255:
                raise ToolError(f"{k} is a whole number from 0 to 255")
            values[k] = v
    if not values:
        raise ToolError("give at least one of " + ", ".join(RGB_FIELDS))
    if ("hue" in values) != ("sat" in values):
        raise ToolError("hue and sat go together")
    save = args.get("save", False)
    if not isinstance(save, bool):
        raise ToolError("save is true or false")
    previous = get_lighting(link, {})
    link.call(p.M_RGB_MATRIX_SET, {**values, "save": True} if save else values)
    return {"set": values, "previous": previous}


# -- combos and tap dances -------------------------------------------------------

TAP_ACTIONS = ("on_tap", "on_hold", "on_double_tap", "on_tap_hold")


def _record(kind, words):
    words = list(words or [0] * 5)
    if kind == "combo":
        return {"keys": [_name(k) for k in words[:4] if k],
                "result": _name(words[4]) if words[4] else None}
    return {**{a: _name(w) if w else None for a, w in zip(TAP_ACTIONS, words)},
            "term_ms": words[4]}


def list_combos(link, args):
    info = link.call(p.M_COMBOS_GET) or {}
    if not info.get("available"):
        return {"available": False, "combos": [], "tap_dances": []}
    return {"available": True, "combo_term_ms": int(info.get("combo_term_ms") or 0),
            "combos": [{"slot": c["slot"], **_record("combo", list(c.get("keys") or [])[:4]
                                                     + [0] * (4 - len(c.get("keys") or []))
                                                     + [c.get("result", 0)])}
                       for c in info.get("combos") or [] if c.get("keys")],
            "tap_dances": [{"slot": t["slot"], **_record("tap_dance", [
                t.get(a, 0) for a in TAP_ACTIONS] + [t.get("term_ms", 0)])}
                for t in info.get("tap_dances") or [] if any(t.get(a) for a in TAP_ACTIONS)]}


def _slot(args, slots=16):
    slot = args.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot < slots:
        raise ToolError(f"slot is a number from 0 to {slots - 1}")
    return slot


def set_combo(link, args):
    slot = _slot(args)
    keys = args.get("keys")
    if not isinstance(keys, list) or not 2 <= len(keys) <= 4:
        raise ToolError("keys is a list of 2 to 4 keycodes pressed together")
    codes = [_keycode(k, "keys") for k in keys]
    result = _keycode(args.get("result"), "result")
    done = link.call(p.M_ASSISTANT_COMBO_SET, {"kind": "combo", "slot": slot,
                                               "words": codes + [0] * (4 - len(codes)) + [result]})
    return {"slot": slot, **_record("combo", codes + [0] * (4 - len(codes)) + [result]),
            "previous": _record("combo", (done or {}).get("previous")), "note": UNDO_NOTE}


def set_tap_dance(link, args):
    slot = _slot(args)
    words = [_keycode(args[a], a) if args.get(a) else 0 for a in TAP_ACTIONS]
    if not any(words):
        raise ToolError("give at least on_tap")
    term = args.get("term_ms", 0)
    if isinstance(term, bool) or not isinstance(term, int):
        raise ToolError("term_ms is a number of milliseconds, 0 for the default")
    done = link.call(p.M_ASSISTANT_COMBO_SET, {"kind": "tap_dance", "slot": slot,
                                               "words": words + [term]})
    return {"slot": slot, "key": f"TD({slot})", **_record("tap_dance", words + [term]),
            "previous": _record("tap_dance", (done or {}).get("previous")),
            "note": "Put the keycode TD(" + str(slot) + ") on a key with set_key. " + UNDO_NOTE}


def clear_combo(link, args):
    kind = args.get("kind", "combo")
    if kind not in ("combo", "tap_dance"):
        raise ToolError("kind is combo or tap_dance")
    slot = _slot(args)
    done = link.call(p.M_ASSISTANT_COMBO_SET, {"kind": kind, "slot": slot, "words": [0] * 5})
    return {"kind": kind, "slot": slot,
            "previous": _record(kind, (done or {}).get("previous")), "note": UNDO_NOTE}


# -- macros ----------------------------------------------------------------------

def list_macros(link, args):
    info = link.call(p.M_ASSISTANT_MACROS) or {}
    return {"macros": [{"id": int(m["id"]), "label": str(m.get("label", "")),
                        "empty": bool(m.get("empty")), "bytes": int(m.get("bytes", 0))}
                       for m in info.get("macros") or []],
            "capacity": info.get("capacity"), "used": info.get("used"),
            "note": "The text of a macro is not shown: it can hold a password."}


def _macro_id(args):
    mid = args.get("id")
    if isinstance(mid, bool) or not isinstance(mid, int) or mid < 0:
        raise ToolError("id is a macro number from list_macros")
    return mid


def set_macro(link, args):
    mid = _macro_id(args)
    text = args.get("text")
    if not isinstance(text, str) or not text:
        raise ToolError("text is what the macro types")
    label = args.get("label")
    if label is not None and not isinstance(label, str):
        raise ToolError("label is the short caption on the key")
    replace = args.get("replace", False)
    if not isinstance(replace, bool):
        raise ToolError("replace is true or false")
    done = link.call(p.M_ASSISTANT_MACRO_SET, {"id": mid, "text": text, "label": label,
                                               "replace": replace})
    return {"id": mid, "label": str((done or {}).get("label", "")),
            "key": f"QK_MACRO_{mid}",
            "note": f"Put the keycode QK_MACRO_{mid} on a key with set_key. " + UNDO_NOTE}


def clear_macro(link, args):
    mid = _macro_id(args)
    link.call(p.M_ASSISTANT_MACRO_CLEAR, {"id": mid})
    return {"id": mid, "cleared": True, "note": UNDO_NOTE}


# ---------------------------------------------------------------------------
# User languages (firmware protocol v41): keycap languages the assistant defines
# ---------------------------------------------------------------------------

# Index 0..15 (UserLang.MAX_COUNT); a keyboard before protocol 51 has 0..2 and the
# host refuses a higher index with the keyboard's range.
LANG_SLOTS = 16
LANG_NOTE = ("Switch the keycaps to it with set_language and its code. The computer's "
             "keyboard layout follows only when a layout for that language is installed. "
             "Legends left out show the en-US ones.")
OUTPUT_NOTE = ("A keyboard with firmware protocol 52 or newer types the outputs itself. "
               "Characters need Unicode input on the computer: WinCompose on Windows, IBus on "
               "Linux, PolyHost's Accessibility permission on macOS. "
               "On Linux with Wayland the user can install the language as a keyboard "
               "layout instead (tray menu > Custom languages). No tool can install it. "
               "With older firmware only that layout types the outputs.")
_LANG_LEVELS = ("normal", "shift", "caps", "altgr", "shift_altgr")
_OUTPUT_SCHEMA = {"oneOf": [
    {"type": "string", "enum": ["legend"]},
    {"type": "object", "additionalProperties": False, "required": ["unicode"],
     "properties": {"unicode": {"type": "string", "minLength": 1, "maxLength": 3}}},
    {"type": "object", "additionalProperties": False, "required": ["remap"],
     "properties": {"remap": {"type": "string"},
                    "mods": {"type": "array", "items": {"type": "string",
                                                        "enum": ["shift", "altgr"]}}}},
    {"type": "object", "additionalProperties": False, "required": ["dead"],
     "properties": {"dead": {"type": "string", "minLength": 1, "maxLength": 1}}}]}


def _without_picture(slot):
    """A slot without the pixels of its own flag: an assistant gets legends, no pictures."""
    from polyhost.services import user_lang_picture
    if isinstance(slot, dict) and user_lang_picture.is_picture(slot.get("flag")):
        return {**slot, "flag": user_lang_picture.UNREAD}
    return slot


def list_language_slots(link, args):
    with_keys = args.get("with_keys", False)
    if not isinstance(with_keys, bool):
        raise ToolError("with_keys is true or false")
    info = link.call(p.M_ULANG_GET, {"with_keys": with_keys}) or {}
    return {"available": bool(info.get("available")),
            "slots": [_without_picture(s) for s in info.get("slots") or []]}


def define_language(link, args):
    slot = _slot(args, LANG_SLOTS)
    tag = args.get("tag")
    if not isinstance(tag, str):
        raise ToolError("tag is a language tag such as la-VA or haw-US (language, then country)")
    keys = args.get("keys")
    if not isinstance(keys, dict) or not keys:
        raise ToolError("keys maps key names to legends, e.g. {\"KC_Q\": \"q\"}")
    override = args.get("override", False)
    if not isinstance(override, bool):
        raise ToolError("override is true or false")
    direction = args.get("direction")
    if direction not in (None, "ltr", "rtl", "auto"):
        raise ToolError("direction is ltr, rtl or auto")
    done = link.call(p.M_ASSISTANT_ULANG_DEFINE, {
        "slot": slot, "tag": tag, "keys": keys, "override": override,
        **({"direction": direction} if direction else {})}) or {}
    return {"slot": slot, "tag": tag, "override": override,
            "missing": list(done.get("missing") or []), "outputs": int(done.get("outputs") or 0),
            "previous": _without_picture(done.get("previous")),
            "note": " ".join([LANG_NOTE, *([OUTPUT_NOTE] if done.get("outputs") else []), UNDO_NOTE])}


def clear_language_slot(link, args):
    slot = _slot(args, LANG_SLOTS)
    done = link.call(p.M_ASSISTANT_ULANG_CLEAR, {"slot": slot}) or {}
    return {"slot": slot, "previous": _without_picture(done.get("previous")), "note": UNDO_NOTE}


def set_overlays(link, args):
    enabled = args.get("enabled")
    if not isinstance(enabled, bool):
        raise ToolError("'enabled' must be true or false")
    link.call(p.M_OVERLAY_ENABLE if enabled else p.M_OVERLAY_DISABLE)
    return {"overlays": enabled}


# ---------------------------------------------------------------------------
# Version 2: the user's overlay sets and keys drawn freely
# ---------------------------------------------------------------------------

_PHYSICAL = ("L:", "R:", "l:", "r:")


def _layer0(link):
    """(key table, {(row, col): layer-0 keycode}): one keymap read."""
    table = _table(link)
    _count, buffer = _keymap(link, 0)
    return table, {pos: _code_at(buffer, 0, *pos) for pos in table.by_pos}


def _overlay_key(link, ref, snapshot=None):
    """(keycode name, physical keys that send it on layer 0) for a key reference.

    A physical reference ("L:3.2", {"base": ...}, {"row", "col"}) is turned into its
    layer-0 keycode; anything else is read as a keycode name ("KC_F5", "F5").
    `snapshot` is a `_layer0()` result to reuse."""
    from polyhost.services import user_overlays
    physical = isinstance(ref, dict) or (isinstance(ref, str) and ref.strip().startswith(_PHYSICAL))
    table, base = snapshot or _layer0(link)
    if physical:
        try:
            name = table.resolve(ref, base, parse_keycode)
        except KeyRefError as exc:
            raise ToolError(_key_error(exc)) from None
        code = base[table.by_name[name]]
    else:
        try:
            code = parse_keycode(str(ref))
        except ValueError as exc:
            raise ToolError(str(exc)) from None
    try:
        kc = user_overlays.check_key(_name(code))
    except user_overlays.UserOverlayError as exc:
        raise _Undrawable(f"{exc}. Images belong to keycodes, and this key sends "
                        f"{_name(code)}. To draw on this physical key anyway, use app "
                        f"\"*\" with follow \"key\" (keyboard firmware protocol "
                        f"{KEY_OVERLAY_PROTOCOL} or newer).") from None
    shows_on = sorted((table.by_pos[pos] for pos, c in base.items() if c == kc.value),
                      key=table.names().index)
    return kc.name, shows_on


def _app_arg(args):
    from polyhost.services import user_overlays
    try:
        return user_overlays.check_app(args.get("app"))
    except user_overlays.UserOverlayError as exc:
        raise ToolError(str(exc)) from None


def _binding(link, b, snapshot=None, app=None):
    """A binding for the host, with its key resolved and its drawing checked here,
    so a bad shape is reported before anything is written. Returns
    (binding, physical keys it shows on, notes)."""
    from polyhost.services import key_drawing
    if not isinstance(b, dict):
        raise ToolError("a binding is an object with key, drawing, mods, legend and follow")
    extra = set(b) - {"key", "drawing", "mods", "legend", "follow"}
    if extra:
        raise ToolError(f"unknown binding fields: {sorted(extra)}")
    follow = b.get("follow", "keycode")
    if follow not in ("keycode", "key"):
        raise ToolError("follow is \"keycode\" or \"key\"")
    if follow == "key":
        if app != "*":
            raise ToolError("follow \"key\" is for app \"*\" (every app); an app's own "
                            "set follows the keycode")
        cb, notes = _physical_binding(link, b, snapshot)
        return cb, [cb["key"]], notes
    key, shows_on = _overlay_key(link, b.get("key"), snapshot)
    try:
        _mask, notes = key_drawing.render(b.get("drawing"))
    except key_drawing.DrawingError as exc:
        raise ToolError(f"{key}: {exc}") from None
    out = {"key": key, "drawing": b["drawing"], "mods": b.get("mods") or [],
           "legend": b.get("legend", True)}
    notes = [f"{key}: {n}" for n in notes]
    if not shows_on:
        notes.append(_not_on_layer0(link, key))
    return out, shows_on, notes


def _not_on_layer0(link, key):
    """The note for an image whose keycode no layer-0 key sends."""
    table = _table(link)
    count, buffer = _keymap(link, 0)
    code = parse_keycode(key)
    where = [f"{table.by_pos[pos]} on layer {layer}" for layer in range(1, count)
             for pos in table.by_pos if _code_at(buffer, layer, *pos) == code]
    if where:
        return (f"{key} is on no layer-0 key, so its image shows only while a layer "
                f"with it is held: {', '.join(where[:6])}. preview_overlay with that "
                f"layer shows it")
    return (f"{key} is on no layer-0 key and on no other layer the keyboard stores; its "
            f"image shows only on a fixed layer that has it (such as Settings), or "
            f"once a key sends it")


def find_icons(link, args):
    from polyhost.services import key_drawing
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query is one or more words, for example \"copy\"")
    return {"icons": key_drawing.find_icons(query)}


def list_overlay_keys(link, args):
    from polyhost.device.keys import KeyCode
    from polyhost.res.overlay_layout import _has_cell
    table = _table(link)
    _count, buffer = _keymap(link, 0)
    on_base = {}
    for name in table.names():
        on_base.setdefault(_code_at(buffer, 0, *table.by_name[name]), []).append(name)
    # Every keycode with an overlay slot, also those only other layers use (F5 on Fn).
    return {"keys": [{"keycode": kc.name, "on_layer_0": on_base.get(kc.value, [])}
                     for kc in KeyCode if _has_cell(kc)]}


def list_user_overlays(link, args):
    sets = link.call(p.M_USER_OVERLAY_LIST)
    return {"sets": [{"app": str(s.get("app")), "keys": int(s.get("keys", 0))} for s in sets]}


def create_overlay(link, args):
    app = _app_arg(args)
    bindings = args.get("bindings")
    if not isinstance(bindings, list) or not bindings:
        raise ToolError("bindings is a non-empty list")
    expires = _expires_arg(args)
    clean, notes, skipped = [], [], []
    snapshot = _layer0(link)        # one keymap read for the whole set
    for b in bindings:
        try:
            cb, _shows_on, n = _binding(link, b, snapshot, app)
        except _Undrawable as exc:
            # A key whose keycode can have no image: the others are still placed.
            # Its drawing is still checked: a bad drawing refuses the whole call.
            from polyhost.services import key_drawing
            try:
                key_drawing.render(b.get("drawing"))
            except key_drawing.DrawingError as bad:
                raise ToolError(f"{b.get('key')}: {bad}") from None
            skipped.append({"key": b.get("key") if isinstance(b.get("key"), str)
                            else json.dumps(b.get("key")), "reason": str(exc)})
            continue
        clean.append(cb)
        notes += n
    if not clean:
        raise ToolError("no binding could be placed: "
                        + "; ".join(f"{x['key']}: {x['reason']}" for x in skipped))
    params = {"app": app, "bindings": clean, "merge": False}
    if expires is not None:
        params["expires_in_s"] = expires
    result = link.call(p.M_USER_OVERLAY_SET, params)
    out = {"app": app, "placed": _placed(result), "notes": notes, "skipped": skipped}
    if expires is not None:
        out["expires_in_s"] = expires
    return out


class _Undrawable(ToolError):
    """A key whose keycode can have no image (create_overlay skips it)."""


def _expires_arg(args):
    """expires_in_s, or None. The host checks the range too."""
    from polyhost.services.user_overlays import MAX_EXPIRY_S
    value = args.get("expires_in_s")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_EXPIRY_S:
        raise ToolError(f"expires_in_s is a whole number of seconds from 1 to {MAX_EXPIRY_S}")
    return value


KEY_OVERLAY_PROTOCOL = 40   # device/poly_kybd.py KEY_OVERLAY_MIN_PROTOCOL


def _physical_binding(link, args, snapshot=None):
    """A follow-"key" binding: one physical key of the "*" set (firmware v40+)."""
    from polyhost.services import key_drawing
    status = link.call(p.M_STATUS_GET)
    protocol = status.get("protocol") or 0
    if protocol < KEY_OVERLAY_PROTOCOL:
        raise ToolError(f"a drawing on one physical key needs keyboard firmware with "
                        f"protocol {KEY_OVERLAY_PROTOCOL}; this keyboard has {protocol}. "
                        f"Use follow \"keycode\", or update the firmware.")
    if args.get("mods"):
        raise ToolError("a drawing on a physical key shows with every modifier; leave mods out")
    ref = args.get("key")
    if isinstance(ref, str) and not ref.strip().startswith(_PHYSICAL):
        raise ToolError("follow \"key\" needs a physical key, for example \"L:1.1\"")
    table, base = snapshot or _layer0(link)
    try:
        name = table.resolve(ref, base, parse_keycode)
    except KeyRefError as exc:
        raise ToolError(str(exc)) from None
    try:
        _mask, notes = key_drawing.render(args.get("drawing"))
    except key_drawing.DrawingError as exc:
        raise ToolError(f"{name}: {exc}") from None
    return ({"key": name, "follow": "key", "drawing": args["drawing"],
             "legend": args.get("legend", True)}, [f"{name}: {n}" for n in notes])


def draw_key(link, args):
    app = _app_arg(args)
    follow = args.get("follow", "keycode")
    if follow not in ("keycode", "key"):
        raise ToolError("follow is \"keycode\" or \"key\"")
    if follow == "key":
        if app != "*":
            raise ToolError("follow \"key\" is for app \"*\" (every app); an app's own "
                            "set follows the keycode")
    expires = _expires_arg(args)
    params = {"app": app, "merge": True}
    if expires is not None:
        params["expires_in_s"] = expires
    timed = {"expires_in_s": expires} if expires is not None else {}
    if follow == "key":
        if app != "*":
            raise ToolError("follow \"key\" is for app \"*\" (every app); an app's own "
                            "set follows the keycode")
        cb, notes = _physical_binding(link, args)
        link.call(p.M_USER_OVERLAY_SET, {**params, "bindings": [cb]})
        return {"app": app, "key": cb["key"], "mods": [], "legend": cb["legend"],
                "shows_on": [cb["key"]], "notes": notes, **timed}
    binding = {k: args[k] for k in ("key", "drawing", "mods", "legend") if k in args}
    cb, shows_on, notes = _binding(link, binding)
    result = link.call(p.M_USER_OVERLAY_SET, {**params, "bindings": [cb]})
    from polyhost.services.user_overlays import mod_names, modifier
    want = mod_names(modifier(cb["mods"]))
    placed = [x for x in _placed(result) if x["key"] == cb["key"] and x["mods"] == want]
    return {"app": app, "key": cb["key"], "mods": placed[0]["mods"] if placed else cb["mods"],
            "legend": cb["legend"], "shows_on": shows_on, "notes": notes, **timed}


def clear_key(link, args):
    app = _app_arg(args)
    follow = args.get("follow", "keycode")
    if follow not in ("keycode", "key"):
        raise ToolError("follow is \"keycode\" or \"key\"")
    if follow == "key":
        if app != "*":
            raise ToolError("follow \"key\" is for app \"*\" (every app); an app's own "
                            "set follows the keycode")
        if args.get("mods"):
            raise ToolError("a drawing on a physical key shows with every modifier; leave mods out")
        table = _table(link)
        ref = args.get("key")
        if isinstance(ref, str) and not ref.strip().startswith(_PHYSICAL):
            raise ToolError("follow \"key\" needs a physical key, for example \"L:1.1\"")
        _count, buffer = _keymap(link, 0)
        base = {pos: _code_at(buffer, 0, *pos) for pos in table.by_pos}
        try:
            key = table.resolve(ref, base, parse_keycode)
        except KeyRefError as exc:
            raise ToolError(str(exc)) from None
        result = link.call(p.M_USER_OVERLAY_CLEAR, {"app": app, "key": key})
        return {"app": app, "key": key, "removed": bool(result.get("removed"))}
    key, _shows_on = _overlay_key(link, args.get("key"))
    result = link.call(p.M_USER_OVERLAY_CLEAR,
                       {"app": app, "key": key, "mods": args.get("mods") or []})
    return {"app": app, "key": key, "removed": bool(result.get("removed"))}


def delete_overlay(link, args):
    app = _app_arg(args)
    result = link.call(p.M_USER_OVERLAY_CLEAR, {"app": app})
    return {"app": app, "removed": bool(result.get("removed"))}


def preview_overlay(link, args):
    app = _app_arg(args)
    mods = args.get("mods") or []
    layer = _layer_arg(args)
    params = {"app": app, "mods": mods, "layer": layer}
    notes = []
    bindings = args.get("bindings")
    if bindings is not None:
        if not isinstance(bindings, list) or not bindings:
            raise ToolError("bindings is a non-empty list")
        snapshot = _layer0(link)
        params["bindings"] = []
        for b in bindings:
            cb, _shows_on, n = _binding(link, b, snapshot, app)
            params["bindings"].append(cb)
            notes += n
    result = link.call(p.M_USER_OVERLAY_PREVIEW, params)
    return {"app": app, "mods": mods, "layer": layer, "notes": notes,
            "image": str(result.get("png_base64", ""))}


# -- the attention ring and tutorials (docs/mcp-server-plan.md, version 3) -----

RING_COUNT_MAX = 255     # the count is one byte in cmd 47; 0 (ring until cancelled)
                         # is not offered, so an assistant cannot leave a key ringing


def _physical_key(link, ref):
    """(name, row, col) of a key reference in any form draw_key takes."""
    table = _table(link)
    _count, buffer = _keymap(link, 0)
    base = {pos: _code_at(buffer, 0, *pos) for pos in table.by_pos}
    try:
        name = table.resolve(ref, base, parse_keycode)
    except KeyRefError as exc:
        raise ToolError(_key_error(exc)) from None
    if name in table.no_display:
        raise ToolError(f"{name} has no display, so it cannot ring; pick a key with one")
    row, col = table.by_name[name]
    return name, row, col


def ring_key(link, args):
    if link.call(p.M_TUTORIAL_STATE):
        raise ToolError("a tutorial is running and owns the ring; use tutorial_step "
                        "or stop it first")
    if args.get("stop"):
        link.call(p.M_KEY_ATTENTION, {"cancel": True})
        return {"stopped": True}
    count = args.get("count", 3)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= RING_COUNT_MAX:
        raise ToolError(f"count is a whole number from 1 to {RING_COUNT_MAX}")
    name, row, col = _physical_key(link, args.get("key"))
    link.call(p.M_KEY_ATTENTION, {"row": row, "col": col, "count": count})
    return {"key": name, "count": count}


SCREEN_FX_EFFECTS = (*screen_fx.preset_names(), "custom", "off")


def screen_effect(link, args):
    effect = args.get("effect")
    if effect not in SCREEN_FX_EFFECTS:
        raise ToolError("effect is one of: " + ", ".join(SCREEN_FX_EFFECTS))
    if effect == "off":
        link.call(p.M_SCREEN_FX, {"effect": "off"})
        return {"stopped": True}
    seconds = args.get("seconds", 60)
    spec = args.get("spec")
    if (spec is not None) != (effect == "custom"):
        raise ToolError("spec goes with effect custom, and custom needs a spec")
    try:   # the same check the host makes, so the error names the field before any call
        screen_fx.encode(spec if spec is not None else screen_fx.preset(effect), seconds)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    params = {"effect": effect, "seconds": seconds}
    if spec is not None:
        params["spec"] = spec
    link.call(p.M_SCREEN_FX, params)
    return {"effect": effect, "seconds": seconds}


_SPRITE = {"type": "array", "minItems": 1, "maxItems": 8,
           "items": {"type": "string", "minLength": 1, "maxLength": 8, "pattern": "^[#.]+$"}}
_FX_SPEC = {
    "type": "object", "additionalProperties": False, "required": ["sprites"],
    "description": "A custom particle effect. Speeds are pixels per frame in steps of "
                   "0.25; a keycap display is 72 x 40 px.",
    "properties": {
        "sprites": {"type": "array", "minItems": 1, "maxItems": screen_fx.MAX_SPRITES,
                    "items": _SPRITE,
                    "description": "1 to 4 small images, each up to 8 rows of up to 8 "
                                   "characters: '#' lit, '.' dark. Each particle picks one."},
        "count": {"type": "integer", "minimum": 1, "maximum": screen_fx.MAX_COUNT,
                  "default": 18, "description": "particles per keyboard half"},
        "vx": {"type": "number", "minimum": -screen_fx.MAX_SPEED_PX,
               "maximum": screen_fx.MAX_SPEED_PX, "default": 0},
        "vy": {"type": "number", "minimum": -screen_fx.MAX_SPEED_PX,
               "maximum": screen_fx.MAX_SPEED_PX, "default": 0,
               "description": "positive is down"},
        "jitter": {"type": "number", "minimum": 0, "maximum": screen_fx.MAX_JITTER_PX,
                   "default": 0, "description": "random extra speed per particle"},
        "drift": {"type": "integer", "minimum": 0, "maximum": screen_fx.MAX_DRIFT,
                  "default": 0, "description": "px of sideways wobble"},
        "period": {"type": "integer", "minimum": screen_fx.MIN_PERIOD,
                   "maximum": screen_fx.MAX_PERIOD, "default": 16,
                   "description": "frames per wobble"},
        "spawn": {"type": "string", "enum": list(screen_fx.SPAWNS),
                  "description": "where particles enter (default top, anywhere with "
                                 "per_key); an edge needs a speed onto the "
                                 "board (top: vy > 0 or gravity, bottom: vy < 0, left: "
                                 "vx > 0, right: vx < 0). burst: all particles fly out "
                                 "from one random point in random directions at `speed`, "
                                 "and a new burst starts when their `life` is over "
                                 "(fireworks)."},
        "speed": {"type": "number", "minimum": 0.25, "maximum": screen_fx.MAX_SPEED_PX,
                  "description": "burst only, and required there: px per frame"},
        "gravity": {"type": "number", "minimum": 0, "maximum": screen_fx.MAX_GRAVITY_PX,
                    "default": 0, "description": "px per frame added to the falling "
                                                 "speed every frame, for arcs"},
        "life": {"type": "integer", "minimum": 0, "maximum": screen_fx.MAX_LIFE,
                 "default": 0, "description": "frames until a particle reappears "
                                              "elsewhere; 0 = when it leaves the board"},
        "halo": {"type": "boolean", "default": True,
                 "description": "a black outline so particles show over the legends"},
        "scale": {"oneOf": [{"type": "integer", "enum": [1, 2, 4]},
                            {"type": "array", "minItems": 1,
                             "maxItems": screen_fx.MAX_SPRITES,
                             "items": {"type": "integer", "enum": [1, 2, 4]}}],
                  "default": 1,
                  "description": "2 draws a sprite at 16 x 16 px, 4 at 32 x 32 px: one "
                                 "value for all sprites, or a list with one value per "
                                 "sprite to mix small and large ones (a list holds 1 and "
                                 "either 2 or 4)"},
        "smooth": {"type": "boolean", "default": False,
                   "description": "scale with EPX instead of plain pixel doubling, so "
                                  "diagonal edges get half steps; needs a scaled sprite"},
        "per_key": {"type": "boolean", "default": False,
                    "description": "every particle on every key, at a different place on "
                                   "each, wrapping inside the key: count particles give "
                                   "count sprites per key (a snowstorm). Needs spawn "
                                   "anywhere, the default with it."},
        "frame_ms": {"type": "integer", "minimum": screen_fx.MIN_FRAME_MS,
                     "maximum": screen_fx.MAX_FRAME_MS, "default": 200},
    },
}


def _text(value):
    """English (or the first) text of a {language: text} dict."""
    if isinstance(value, dict):
        return str(value.get("en") or next(iter(value.values()), ""))
    return str(value or "")


def _tutorial_entry(t):
    return {"id": str(t.get("id")), "source": str(t.get("source", "shipped")),
            "category": str(t.get("category")), "title": _text(t.get("title")),
            "summary": _text(t.get("summary")), "steps": int(t.get("steps", 0)),
            "min_protocol": int(t.get("min_protocol", 0))}


def _run_state(state):
    if not state:
        return None
    return {"id": str(state.get("id")), "step": int(state.get("step", 0)),
            "steps": int(state.get("steps", 0)), "say": list(state.get("say") or []),
            "text": _text(state.get("text")), "waits_for": dict(state.get("wait") or {}),
            "finished": bool(state.get("finished"))}


def _tutorial_id(args):
    tid = args.get("id")
    if not isinstance(tid, str) or not tid:
        raise ToolError("id is a tutorial id from list_tutorials")
    return tid


def list_tutorials(link, args):
    info = link.call(p.M_TUTORIALS_LIST) or {}
    return {"tutorials": [_tutorial_entry(t) for t in info.get("tutorials") or []],
            "keyboard_protocol": int(info.get("protocol") or 0),
            # Only the assistant's own files: a user script's error names its path.
            "errors": [str(e.get("error")) for e in info.get("errors") or []
                       if e.get("source") == "assistant"],
            "running": _run_state(info.get("running"))}


def get_tutorial(link, args):
    result = link.call(p.M_TUTORIAL_GET, {"id": _tutorial_id(args)})
    return {"id": str(result.get("id")), "source": str(result.get("source")),
            "yaml": str(result.get("yaml", ""))}


def save_tutorial(link, args):
    text = args.get("yaml")
    if not isinstance(text, str) or not text.strip():
        raise ToolError("yaml is the whole tutorial script as YAML text")
    result = link.call(p.M_TUTORIAL_SAVE, {"yaml": text})
    entry = _tutorial_entry(result.get("tutorial") or {})
    out = {"id": entry["id"], "steps": entry["steps"], "min_protocol": entry["min_protocol"],
           "replaced": bool(result.get("replaced")), "notes": []}
    protocol = int((link.call(p.M_STATUS_GET) or {}).get("protocol") or 0)
    if protocol and protocol < entry["min_protocol"]:
        out["notes"].append(f"the keyboard has firmware protocol {protocol}; this "
                            f"tutorial needs {entry['min_protocol']} and will not start")
    return out


def delete_tutorial(link, args):
    result = link.call(p.M_TUTORIAL_DELETE, {"id": _tutorial_id(args)})
    return {"id": args["id"], "removed": bool(result.get("removed"))}


def start_tutorial(link, args):
    state = link.call(p.M_TUTORIAL_START, {"id": _tutorial_id(args)})
    return {"running": _run_state(state)}


def tutorial_step(link, args):
    action = args.get("action")
    if action not in ("next", "back", "stop"):
        raise ToolError("action is \"next\", \"back\" or \"stop\"")
    state = link.call(p.M_TUTORIAL_ACTION, {"action": action})
    return {"running": _run_state(state)}


def tutorial_status(link, args):
    return {"running": _run_state(link.call(p.M_TUTORIAL_STATE))}


def _placed(result):
    return [{"key": str(x.get("key")), "mods": list(x.get("mods") or []),
             "legend": bool(x.get("legend", True))} for x in (result or {}).get("placed", [])]


# ---------------------------------------------------------------------------
# Definitions, the allow-list and the result fields
# ---------------------------------------------------------------------------

_READ = {"readOnlyHint": True, "openWorldHint": False}
_SET = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
        "openWorldHint": False}
_LAYER = {"type": "integer", "minimum": 0, "default": 0,
          "description": "Keymap layer. 0 is the base layer."}
_KEY_REF = {
    "description": ("The key: a name like \"L:1.1\" (see list_keys or show_layout), "
                    "{\"base\": \"KC_Q\"} for the one key that sends Q on layer 0, or "
                    "{\"row\": 2, \"col\": 3}."),
    "oneOf": [
        {"type": "string"},
        {"type": "object", "properties": {"base": {"type": "string"}},
         "required": ["base"], "additionalProperties": False},
        {"type": "object", "properties": {"row": {"type": "integer"}, "col": {"type": "integer"}},
         "required": ["row", "col"], "additionalProperties": False},
    ],
}


_WRITE = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True,
          "openWorldHint": False}
# A second call with the same arguments does more: swap back, undo the next group,
# go one more step, restart a tutorial the user has moved on in.
_WRITE_ONCE = {**_WRITE, "idempotentHint": False}
_SET_ONCE = {**_SET, "idempotentHint": False}
_APP = {"type": "string",
        "description": "The app's process name in lowercase (see list_app_overlays), "
                       "or \"*\" for every app."}
DRAWING_HELP = (
    "A drawing is a list of shapes on the 72x40 px key, drawn in order, [0,0] top "
    "left: {\"rect\": [x,y,w,h], \"fill\": bool, \"width\": n}, {\"ellipse\": [x,y,w,h], "
    "...}, {\"line\": [x0,y0,x1,y1], \"width\": n}, {\"polygon\": [[x,y],...]}, "
    "{\"text\": \"F5\", \"at\": [x,y], \"size\": 6-40, \"align\": "
    "\"left|center|right\", \"valign\": \"top|middle|bottom\"} (Latin letters only; "
    "`at` is the left/centre/right edge and the top/middle/bottom of the letters, "
    "default left and middle; a note says when text runs past the key edge), "
    "{\"icon\": name from find_icons, "
    "\"at\": [x,y]}, {\"bitmap\": [\"#..#\", ...], \"at\": [x,y], \"scale\": 1-4}, "
    "{\"clear\": true} (erases the shapes before it; a drawing with no lit pixel "
    "shows nothing, the key keeps its own image); "
    "add \"erase\": true to draw black. With legend true the key's legend stays and "
    "the firmware cuts 3 px around the drawing; keep the drawing to one side then. "
    "Call preview_overlay to see the result.")
_BINDING = {
    "type": "object",
    "properties": {
        "key": {"description": "A physical key (\"L:3.2\", {\"base\": \"KC_Q\"}) or a "
                               "keycode name (\"KC_F5\")."},
        "drawing": {"type": "array", "items": {"type": "object"}},
        "mods": {"type": "array", "items": {"type": "string",
                                            "enum": ["CTRL", "SHIFT", "ALT", "GUI"]},
                 "description": "Show the drawing while these modifiers are held."},
        "legend": {"type": "boolean", "default": True,
                   "description": "false: the drawing replaces the key's legend."},
        "follow": {"type": "string", "enum": ["keycode", "key"], "default": "keycode",
                   "description": "keycode: on every key that sends this keycode. key: "
                                  "on this physical key only, app \"*\" only, keyboard "
                                  "firmware protocol 40 or newer."},
    },
    "required": ["key", "drawing"],
}
_EXPIRES = {"type": "integer", "minimum": 1, "maximum": 600,
            "description": "Take the drawing away after this many seconds and put back "
                           "what was on the key before (a lasting drawing; an earlier "
                           "timed one does not come back). Also ends after a restart."}


def _schema(properties=None, required=()):
    return {"type": "object", "properties": properties or {}, "required": list(required),
            "additionalProperties": False}


TUTORIAL_HELP = (
    "A tutorial is a YAML script; get_tutorial shows a shipped one to copy from. "
    "Fields: id (lower-case letters, digits and '-'), category (layers, languages, "
    "light, emoji, editor or other), title, summary, min_protocol, steps. A step has "
    "say (1 or 2 short ASCII lines for the status display, together at most 128 px "
    "wide), text (the longer panel text), point ({keycode: KC_X}, {key: L:1.1} (a "
    "name from list_keys) or {layer_key: Layer}) or guide_to_layer "
    "(a layer name), spotlight (a list of points, or {layer: Name}, that stay lit; [] "
    "for only the ringed key), reveal ({from: <point>}) and wait (next, {seconds: N}, "
    "{layer: Name}, {press: KC_X}, {key: <point>} or {leave: Name}). The host checks "
    "every field and says what is wrong.")
_ID_ARG = {"type": "string", "description": "A tutorial id from list_tutorials."}


# name -> (handler, description, input schema, annotations)
TOOLS = {
    "get_status": (get_status,
                   "Whether the PolyKybd keyboard is connected, its firmware version, "
                   "its current language, and whether overlays are shown now (with the "
                   "focused app and when the next timed drawing ends). While the user "
                   "has AI assistants turned off in PolyKybdHost, it returns "
                   "mcp_enabled false and how the user turns them on; only the user can.",
                   _schema(), _READ),
    "list_languages": (list_languages,
                       "The language codes the keyboard can show on its keycaps.",
                       _schema(), _READ),
    "get_keymap": (get_keymap,
                   "The keycode of every key on one layer, by key name.",
                   _schema({"layer": _LAYER}), _READ),
    "list_app_overlays": (list_app_overlays,
                          "The applications PolyKybdHost has keycap overlays for.",
                          _schema(), _READ),
    "list_keys": (list_keys,
                  "Every key with its name (L:X.Y or R:X.Y: half, column from the outer "
                  "edge, row from the top), matrix position, whether it is a thumb key or "
                  "has a display, its keycode on the layer and on layer 0.",
                  _schema({"layer": _LAYER}), _READ),
    "show_layout": (show_layout,
                    "A drawing of both halves with each key's keycode in its place. Use it "
                    "to find keys by position, for example the keys left of the space bar.",
                    _schema({"layer": _LAYER}), _READ),
    "set_language": (set_language,
                     "Switch the keycap language. Use a code from list_languages.",
                     _schema({"lang": {"type": "string"}}, ["lang"]), _SET),
    "set_brightness": (set_brightness,
                       "Set the keycap display brightness from 0 to 50, or \"default\" to "
                       "return to the brightness mode the user configured.",
                       _schema({"value": {"oneOf": [
                           {"type": "integer", "minimum": 0, "maximum": BRIGHTNESS_MAX},
                           {"type": "string", "enum": ["default"]}]}}, ["value"]), _SET),
    "set_idle_style": (set_idle_style,
                       "Set what the keycaps show while the keyboard is idle.",
                       _schema({"style": {"type": "string", "enum": list(IDLE_STYLES)}},
                               ["style"]), _SET),
    "set_glyph_script": (set_glyph_script,
                         "Draw the letter and digit legends in another script, or "
                         "\"standard\" for the normal legends.",
                         _schema({"script": {"type": "string", "enum": list(GLYPH_SCRIPTS)}},
                                 ["script"]), _SET),
    "get_settings": (get_settings,
                     "Read the keyboard's settings: language, brightness mode and level, "
                     "idle style and timeout, glyph script, legend size and placement, tap "
                     "terms and Auto Shift, and the host OS and Unicode mode. Read them "
                     "before a change you may need to put back.",
                     _schema(), _READ),
    "set_idle_timeout": (set_idle_timeout,
                         "Set how long the keyboard waits before it goes idle. Returns "
                         "the previous value.",
                         _schema({"seconds": {"type": "integer",
                                              "enum": list(IDLE_TIMEOUTS)}}, ["seconds"]),
                         _SET),
    "set_legend_size": (set_legend_size,
                        "Set the size of each key's main legend. Larger sizes cover Latin "
                        "letters only; other legends stay small. Returns the previous "
                        "value.",
                        _schema({"size": {"type": "string", "enum": list(LEGEND_SIZES)}},
                                ["size"]), _SET),
    "set_legend_placement": (set_legend_placement,
                             "Set where a glyph-script letter sits on the keycap: centre, "
                             "or top_left to leave room for an overlay icon. Returns the "
                             "previous value.",
                             _schema({"placement": {"type": "string",
                                                    "enum": list(LEGEND_PLACEMENTS)}},
                                     ["placement"]), _SET),
    "set_tap_terms": (set_tap_terms,
                      "Set the tapping term and the Flow Tap term (ms, for mod-tap and "
                      "layer-tap keys), and turn Auto Shift on or off with its timeout "
                      "(ms). Give only what to change. These change how typing behaves: "
                      "say the previous values to the user, they are returned.",
                      _schema({"tapping_term": {"type": "integer", "minimum": 0},
                               "flow_tap_term": {"type": "integer", "minimum": 0},
                               "auto_shift": {"type": "boolean"},
                               "auto_shift_ms": {"type": "integer", "minimum": 0}}), _SET),
    "get_legends": (get_legends,
                    "What each base-layer letter, digit and punctuation key shows in a "
                    "language (default: the current one), with Shift and with AltGr. A "
                    "keycode is not a legend: in deDE the key sending KC_Y shows z.",
                    _schema({"language": {"type": "string",
                                          "description": "A code such as deDE."}}), _READ),
    "find_character": (find_character,
                       "Which key, and which modifier (none, shift, altgr), types each "
                       "character of text in a language (default: the current one). Use "
                       "it before naming a key to the user or changing one for a "
                       "character.",
                       _schema({"text": {"type": "string", "maxLength": FIND_MAX_CHARS},
                                "language": {"type": "string",
                                             "description": "A code such as deDE."}},
                               ["text"]), _READ),
    "set_key": (set_key,
                "Change the keycode of one key on one layer. The keyboard stores it at "
                "once. Returns the previous keycode; undo puts it back. For several "
                "keys use set_keys or swap_keys, so a refused key changes nothing.",
                _schema({"layer": _LAYER, "key": _KEY_REF,
                         "keycode": {"type": "string",
                                     "description": "A QMK keycode name such as KC_MUTE, "
                                                    "MO(1) or LCTL(KC_C)."}},
                        ["key", "keycode"]),
                {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True,
                 "openWorldHint": False}),
    "set_keys": (set_keys,
                 "Change several keys at once. Every change is checked before the first "
                 "is written, and a failed write puts the others back. undo reverts the "
                 "whole call.",
                 _schema({"changes": {"type": "array", "minItems": 1,
                                      "maxItems": SET_KEYS_MAX, "items": {
                                          "type": "object",
                                          "properties": {"key": _KEY_REF,
                                                         "keycode": {"type": "string"},
                                                         "layer": _LAYER},
                                          "required": ["key", "keycode"],
                                          "additionalProperties": False}}},
                         ["changes"]), _WRITE),
    "swap_keys": (swap_keys,
                  "Swap the keycodes of two keys on one layer, as one change.",
                  _schema({"a": _KEY_REF, "b": _KEY_REF, "layer": _LAYER}, ["a", "b"]),
                  _WRITE_ONCE),
    "list_changes": (list_changes,
                     "The keys, combos, tap dances and macros changed through these tools, "
                     "oldest first, kept by the host across chats. Changes with the same "
                     "group were one call.", _schema(), _READ),
    "undo": (undo,
             "Put back the newest group in list_changes. A change that was changed again "
             "since (by the user or another program) is skipped and named.",
             _schema(), _WRITE_ONCE),
    "get_lighting": (get_lighting,
                     "The key lighting (RGB matrix): on or off, effect number, brightness, "
                     "speed, hue and saturation, each 0 to 255.", _schema(), _READ),
    "set_lighting": (set_lighting,
                     "Change the key lighting. hue and sat (0-255) go together: hue 0 is "
                     "red, 85 green, 170 blue. effect 1 is one plain colour. effect 0 "
                     "is off, so setting another effect turns the lighting on. The change "
                     "lasts until the keyboard restarts; save true stores it (keyboard "
                     "protocol 57), for a change the user wants to keep. Returns the "
                     "previous values to set back.",
                     _schema({"enabled": {"type": "boolean"}, "save": {"type": "boolean"},
                              **{k: {"type": "integer", "minimum": 0, "maximum": 255}
                                 for k in RGB_FIELDS[1:]}}), _SET),
    "list_combos": (list_combos,
                    "The combos (keys pressed together send another key) and tap dances "
                    "(one key, other actions when held or tapped twice) in their slots.",
                    _schema(), _READ),
    "set_combo": (set_combo,
                  "Set a combo: pressing 2 to 4 keycodes together sends result.",
                  _schema({"slot": {"type": "integer", "minimum": 0, "maximum": 15},
                           "keys": {"type": "array", "minItems": 2, "maxItems": 4,
                                    "items": {"type": "string"}},
                           "result": {"type": "string"}}, ["slot", "keys", "result"]),
                  _WRITE),
    "set_tap_dance": (set_tap_dance,
                      "Set a tap dance: what key TD(slot) does when tapped, held, tapped "
                      "twice, or tapped then held. Put TD(slot) on a key with set_key.",
                      _schema({"slot": {"type": "integer", "minimum": 0, "maximum": 15},
                               **{a: {"type": "string"} for a in TAP_ACTIONS},
                               "term_ms": {"type": "integer", "minimum": 0}},
                              ["slot", "on_tap"]), _WRITE),
    "clear_combo": (clear_combo,
                    "Empty one combo or tap dance slot.",
                    _schema({"slot": {"type": "integer", "minimum": 0, "maximum": 15},
                             "kind": {"type": "string", "enum": ["combo", "tap_dance"],
                                      "default": "combo"}}, ["slot"]), _WRITE),
    "list_language_slots": (list_language_slots,
                            "The user languages (16, or 3 on firmware before protocol 51): "
                            "which are filled, their code, "
                            "whether they replace a built-in language, and with with_keys "
                            "their legends and outputs.",
                            _schema({"with_keys": {"type": "boolean", "default": False}}), _READ),
    "define_language": (define_language,
                        "Store a keycap language in a user language, slot 0 to 15 "
                        "(0 to 2 on firmware before protocol 51). tag is a "
                        "language tag: language (2 or 3 letters), an optional script, "
                        "country, such as la-VA, haw-US or sr-Latn-RS. It must be a new "
                        "language, or a built-in language's tag with override: true, which "
                        "then replaces that language until the slot is cleared. keys maps key "
                        "names (KC_A..KC_Z, KC_1..KC_0, KC_MINUS, KC_EQUAL, "
                        "KC_LEFT_BRACKET, KC_RIGHT_BRACKET, KC_BACKSLASH, KC_NONUS_HASH, "
                        "KC_SEMICOLON, KC_QUOTE, KC_GRAVE, KC_COMMA, KC_DOT, KC_SLASH, "
                        "KC_NONUS_BACKSLASH) to a legend string, or to {normal, shift, "
                        "caps, altgr, shift_altgr} (shift_altgr needs firmware protocol 55). "
                        "A legend is up to 3 characters (a letter and up to "
                        "two combining marks). One lower-case letter also sets its "
                        "upper case as the Shift legend. missing lists characters the "
                        "keyboard has no glyph for. output says what a key types when that "
                        "is not what the computer's layout gives: \"legend\" (the "
                        "characters shown), or per level \"legend\", {unicode: "
                        "text}, {remap: key name, mods} or {dead: combining mark, "
                        "U+0300 to U+036F}. The note of the result says who types them. "
                        "The brackets of a language written from right to left are drawn "
                        "mirrored, as the text shows them: give the characters that the keys "
                        "type. The letters of A to Z decide which way it is written; direction "
                        "(ltr or rtl, needs firmware protocol 56) sets it for a layout where "
                        "they do not tell, such as one with Latin letters without Shift. "
                        "Without direction the language keeps the choice it has; auto lets "
                        "the letters decide again.",
                        _schema({"slot": {"type": "integer", "minimum": 0, "maximum": LANG_SLOTS - 1},
                                 "tag": {"type": "string",
                                         "pattern": "^[a-z]{2,3}(-[A-Z][a-z]{3})?-[A-Z]{2}$"},
                                 "keys": {"type": "object", "additionalProperties": {"oneOf": [{"type": "string", "maxLength": 3},
                                   {"type": "object", "additionalProperties": False,
                                    "properties": {
                                        **{v: {"type": "string", "maxLength": 3} for v in _LANG_LEVELS},
                                        "output": {"oneOf": [
                                            {"type": "string", "enum": ["legend"]},
                                            {"type": "object", "additionalProperties": False,
                                             "properties": {v: _OUTPUT_SCHEMA for v in _LANG_LEVELS}}]}}}]}},
                                 "override": {"type": "boolean", "default": False},
                                 "direction": {"type": "string", "enum": ["ltr", "rtl", "auto"]}},
                                ["slot", "tag", "keys"]), _WRITE),
    "clear_language_slot": (clear_language_slot,
                            "Empty a user language. One that replaced a built-in "
                            "language brings that language back.",
                            _schema({"slot": {"type": "integer", "minimum": 0, "maximum": LANG_SLOTS - 1}},
                                    ["slot"]), _WRITE),
    "list_macros": (list_macros,
                    "The macro slots with their labels and whether they are empty. The "
                    "text a macro types is never shown.", _schema(), _READ),
    "set_macro": (set_macro,
                  "Make a macro type text. Put QK_MACRO_<id> on a key with set_key. A "
                  "macro that is not empty is replaced only with replace: true. No line "
                  "breaks or tabs: the user presses Enter themselves. Do not store a "
                  "password: the keyboard keeps macros unencrypted.",
                  _schema({"id": {"type": "integer", "minimum": 0},
                           "text": {"type": "string"},
                           "label": {"type": "string",
                                     "description": "A short caption for the key."},
                           "replace": {"type": "boolean", "default": False}},
                          ["id", "text"]), _WRITE),
    "clear_macro": (clear_macro,
                    "Empty one macro. Its keycap gets the look of an empty slot back: "
                    "the slot number over \"Macro\".", _schema({"id": {"type": "integer", "minimum": 0}},
                                                ["id"]), _WRITE),
    "set_overlays": (set_overlays,
                     "Turn the per-application keycap overlays on or off.",
                     _schema({"enabled": {"type": "boolean"}}, ["enabled"]), _SET),
    "find_icons": (find_icons,
                   "Search the keyboard's icon library by words (\"copy\", \"play\"). "
                   "Returns icon names for an {\"icon\": name} shape, with their size.",
                   _schema({"query": {"type": "string"}}, ["query"]), _READ),
    "list_overlay_keys": (list_overlay_keys,
                          "The keycodes that can have an image, with the physical keys that "
                          "send each on layer 0. An image belongs to a keycode: it shows on "
                          "every key that sends it.", _schema(), _READ),
    "list_user_overlays": (list_user_overlays,
                           "The overlay sets the user or an assistant made, by app.",
                           _schema(), _READ),
    "create_overlay": (create_overlay,
                       "Make the user's overlay set for an app, replacing the set made "
                       "before. It is laid over the app's shipped icons: the user's keys "
                       "win, the shipped icons stay on the others. A key whose keycode "
                       "can have no image is skipped and listed in `skipped`. With "
                       "expires_in_s the bindings are added to the set for that time "
                       "instead of replacing it. " + DRAWING_HELP,
                       _schema({"app": _APP, "bindings": {"type": "array", "items": _BINDING},
                                "expires_in_s": _EXPIRES},
                               ["app", "bindings"]), _WRITE),
    "draw_key": (draw_key,
                 "Draw a picture on one key, for one app or for every app (app \"*\"), "
                 "with or without the key's legend. Replaces an earlier drawing on that "
                 "key and modifiers. " + DRAWING_HELP,
                 _schema({"app": _APP, **_BINDING["properties"], "expires_in_s": _EXPIRES},
                         ["app", "key", "drawing"]), _WRITE),
    "clear_key": (clear_key,
                  "Remove the drawing on one key (and modifiers) from an app's user set. "
                  "With follow \"key\", the drawing on that physical key.",
                  _schema({"app": _APP, "key": _BINDING["properties"]["key"],
                           "mods": _BINDING["properties"]["mods"],
                           "follow": {"type": "string", "enum": ["keycode", "key"],
                                      "default": "keycode"}}, ["app", "key"]), _WRITE),
    "delete_overlay": (delete_overlay,
                       "Remove an app's whole user overlay set. Shipped sets stay.",
                       _schema({"app": _APP}, ["app"]), _WRITE),
    "preview_overlay": (preview_overlay,
                        "A picture of both halves with the image each key shows for an app "
                        "while a layer is held (default 0). Use the layer draw_key names "
                        "for a keycode that is not on layer 0. Keys show their keycode "
                        "name in grey where the legend stays; the real legend depends on "
                        "the language. With bindings, a dry run: they are drawn as if "
                        "draw_key had added them, but nothing is stored or sent to the "
                        "keyboard.",
                        _schema({"app": _APP, "mods": _BINDING["properties"]["mods"],
                                 "layer": _LAYER,
                                 "bindings": {"type": "array", "items": _BINDING}},
                                ["app"]), _READ),
    "ring_key": (ring_key,
                 "Ring one key: an animation on its display that draws the user's eye, "
                 "count times, one every 4 s. stop: true ends a ring. Refused while a "
                 "tutorial runs.",
                 _schema({"key": _KEY_REF,
                          "count": {"type": "integer", "minimum": 1,
                                    "maximum": RING_COUNT_MAX, "default": 3},
                          "stop": {"type": "boolean", "default": False}}),
                 _SET),
    "screen_effect": (screen_effect,
                      "Draw moving particles over every keycap display for up to 300 s; "
                      "the keys keep working while it runs. effect: a preset (snow, rain, "
                      "stars, bubbles, confetti, fireworks, blizzard), or custom with a spec of your own small "
                      "sprites and motion, or off to end it early. Split72 only; a "
                      "split42 refuses. Paused while a tutorial, the idle style or a "
                      "ring_key ripple draws.",
                      _schema({"effect": {"type": "string", "enum": list(SCREEN_FX_EFFECTS)},
                               "seconds": {"type": "integer", "minimum": 1,
                                           "maximum": screen_fx.MAX_SECS, "default": 60},
                               "spec": _FX_SPEC},
                              required=["effect"]),
                      _SET),
    "list_tutorials": (list_tutorials,
                       "The keyboard tutorials (shipped, the user's own, and those an "
                       "assistant saved), the keyboard's firmware protocol, errors in "
                       "assistant scripts, and the running tutorial.", _schema(), _READ),
    "get_tutorial": (get_tutorial,
                     "One tutorial's YAML script. Read a shipped one before writing a "
                     "new one.", _schema({"id": _ID_ARG}, ["id"]), _READ),
    "save_tutorial": (save_tutorial,
                      "Check and save a tutorial script that you wrote. It cannot use "
                      "the id of a shipped or user tutorial; saving an id you saved "
                      "before replaces it. " + TUTORIAL_HELP,
                      _schema({"yaml": {"type": "string"}}, ["yaml"]), _WRITE),
    "delete_tutorial": (delete_tutorial,
                        "Remove a tutorial an assistant saved. Shipped and user "
                        "tutorials stay.", _schema({"id": _ID_ARG}, ["id"]), _WRITE),
    "start_tutorial": (start_tutorial,
                       "Start a tutorial on the keyboard. It rings keys, darkens the "
                       "others and shows text on the status display; the user follows "
                       "it with the keys and the host's panel.",
                       _schema({"id": _ID_ARG}, ["id"]), _SET_ONCE),
    "tutorial_step": (tutorial_step,
                      "Go to the next or the previous step of the running tutorial, "
                      "or stop it.",
                      _schema({"action": {"type": "string",
                                          "enum": ["next", "back", "stop"]}}, ["action"]),
                      _SET_ONCE),
    "tutorial_status": (tutorial_status,
                        "The running tutorial's step and what it waits for, or null.",
                        _schema(), _READ),
}

# The control methods each tool may reach. Frozen by tests/mcp/tools_test.py.
TOOL_METHODS = {
    "get_status": {p.M_STATUS_GET},
    "list_languages": {p.M_LANG_LIST},
    "get_keymap": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER},
    "list_app_overlays": set(),
    "list_keys": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER},
    "show_layout": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER},
    "set_language": {p.M_LANG_LIST, p.M_LANG_SET},
    "set_brightness": {p.M_BRIGHTNESS_SET, p.M_SETTINGS_GET, p.M_DAYLIGHT_REFRESH},
    "set_idle_style": {p.M_IDLE_STYLE_SET},
    "set_glyph_script": {p.M_GLYPH_SCRIPT_SET},
    "get_settings": {p.M_STATUS_GET, p.M_IDLE_STYLE_GET, p.M_IDLE_TIMEOUT_GET,
                     p.M_GLYPH_SCRIPT_GET, p.M_GLYPH_SIZE_GET, p.M_GLYPH_PLACEMENT_GET,
                     p.M_TAP_TERMS_GET},
    "set_idle_timeout": {p.M_IDLE_TIMEOUT_GET, p.M_IDLE_TIMEOUT_SET},
    "set_legend_size": {p.M_GLYPH_SIZE_GET, p.M_GLYPH_SIZE_SET},
    "set_legend_placement": {p.M_GLYPH_PLACEMENT_GET, p.M_GLYPH_PLACEMENT_SET},
    "set_tap_terms": {p.M_TAP_TERMS_GET, p.M_TAP_TERMS_SET},
    "get_legends": {p.M_STATUS_GET, p.M_ULANG_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER},
    "find_character": {p.M_STATUS_GET, p.M_ULANG_GET, p.M_KEYMAP_LAYER_COUNT,
                       p.M_KEYMAP_BUFFER},
    "set_key": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                p.M_ASSISTANT_KEYS_SET},
    "set_keys": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                 p.M_ASSISTANT_KEYS_SET},
    "swap_keys": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                  p.M_ASSISTANT_KEYS_SET},
    "list_changes": {p.M_STATUS_GET, p.M_ASSISTANT_CHANGES},
    "undo": {p.M_ASSISTANT_UNDO},
    "get_lighting": {p.M_RGB_MATRIX_GET},
    "set_lighting": {p.M_RGB_MATRIX_GET, p.M_RGB_MATRIX_SET},
    "list_combos": {p.M_COMBOS_GET},
    "set_combo": {p.M_ASSISTANT_COMBO_SET},
    "set_tap_dance": {p.M_ASSISTANT_COMBO_SET},
    "clear_combo": {p.M_ASSISTANT_COMBO_SET},
    "list_language_slots": {p.M_ULANG_GET},
    "define_language": {p.M_ASSISTANT_ULANG_DEFINE},
    "clear_language_slot": {p.M_ASSISTANT_ULANG_CLEAR},
    "list_macros": {p.M_ASSISTANT_MACROS},
    "set_macro": {p.M_ASSISTANT_MACRO_SET},
    "clear_macro": {p.M_ASSISTANT_MACRO_CLEAR},
    "set_overlays": {p.M_OVERLAY_ENABLE, p.M_OVERLAY_DISABLE},
    "find_icons": set(),
    "list_overlay_keys": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER},
    "list_user_overlays": {p.M_USER_OVERLAY_LIST},
    "create_overlay": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                       p.M_USER_OVERLAY_SET},
    "draw_key": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                 p.M_USER_OVERLAY_SET},
    "clear_key": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                  p.M_USER_OVERLAY_CLEAR},
    "delete_overlay": {p.M_USER_OVERLAY_CLEAR},
    "preview_overlay": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                        p.M_USER_OVERLAY_PREVIEW},
    "ring_key": {p.M_STATUS_GET, p.M_KEYMAP_LAYER_COUNT, p.M_KEYMAP_BUFFER,
                 p.M_TUTORIAL_STATE, p.M_KEY_ATTENTION},
    "screen_effect": {p.M_SCREEN_FX},
    "list_tutorials": {p.M_TUTORIALS_LIST},
    "get_tutorial": {p.M_TUTORIAL_GET},
    "save_tutorial": {p.M_TUTORIAL_SAVE, p.M_STATUS_GET},
    "delete_tutorial": {p.M_TUTORIAL_DELETE},
    "start_tutorial": {p.M_TUTORIAL_START},
    "tutorial_step": {p.M_TUTORIAL_ACTION},
    "tutorial_status": {p.M_TUTORIAL_STATE},
}
ALLOWED_METHODS = frozenset().union(*TOOL_METHODS.values())

# The fields each tool's result may have. Checked by tests/mcp/tools_test.py.
RESULT_FIELDS = {
    "get_status": {"mcp_enabled", "note", "connected", "device_present", "paused",
                   "keyboard", "fw_version", "protocol", "hw_version", "current_language",
                   "host_version", "safe_mode", "overlays"},
    "list_languages": {"languages"},
    "get_keymap": {"layer", "layer_count", "keys"},
    "list_app_overlays": {"apps"},
    "list_keys": {"layer", "keys"},
    "show_layout": {"layer", "layout"},
    "set_language": {"language"},
    "set_brightness": {"brightness", "mode"},
    "set_idle_style": {"idle_style"},
    "set_glyph_script": {"glyph_script"},
    "get_settings": {"language", "brightness", "idle_style", "idle_timeout_s", "glyph_script",
                     "legend_size", "legend_placement", "tap_terms", "host_os",
                     "unicode_mode", "note"},
    "set_idle_timeout": {"idle_timeout_s", "previous"},
    "set_legend_size": {"legend_size", "previous"},
    "set_legend_placement": {"legend_placement", "previous"},
    "set_tap_terms": {"tap_terms", "previous"},
    "get_legends": {"language", "source", "keys", "note"},
    "find_character": {"language", "source", "characters", "note"},
    "set_key": {"key", "layer", "keycode", "previous", "note"},
    "set_keys": {"changes", "note"},
    "swap_keys": {"changes", "note"},
    "list_changes": {"changes", "kept"},
    "undo": {"undone", "skipped", "note"},
    "get_lighting": set(RGB_FIELDS),
    "set_lighting": {"set", "previous"},
    "list_combos": {"available", "combo_term_ms", "combos", "tap_dances"},
    "set_combo": {"slot", "keys", "result", "previous", "note"},
    "set_tap_dance": {"slot", "key", *TAP_ACTIONS, "term_ms", "previous", "note"},
    "clear_combo": {"kind", "slot", "previous", "note"},
    "list_language_slots": {"available", "slots"},
    "define_language": {"slot", "tag", "override", "missing", "outputs", "previous", "note"},
    "clear_language_slot": {"slot", "previous", "note"},
    "list_macros": {"macros", "capacity", "used", "note"},
    "set_macro": {"id", "label", "key", "note"},
    "clear_macro": {"id", "cleared", "note"},
    "set_overlays": {"overlays"},
    "find_icons": {"icons"},
    "list_overlay_keys": {"keys"},
    "list_user_overlays": {"sets"},
    "create_overlay": {"app", "placed", "notes", "skipped", "expires_in_s"},
    "draw_key": {"app", "key", "mods", "legend", "shows_on", "notes", "expires_in_s"},
    "clear_key": {"app", "key", "removed"},
    "delete_overlay": {"app", "removed"},
    "preview_overlay": {"app", "mods", "layer", "notes", "image"},
    "ring_key": {"key", "count", "stopped"},
    "screen_effect": {"effect", "seconds", "stopped"},
    "list_tutorials": {"tutorials", "keyboard_protocol", "errors", "running"},
    "get_tutorial": {"id", "source", "yaml"},
    "save_tutorial": {"id", "steps", "min_protocol", "replaced", "notes"},
    "delete_tutorial": {"id", "removed"},
    "start_tutorial": {"running"},
    "tutorial_step": {"running"},
    "tutorial_status": {"running"},
}
LIST_KEYS_FIELDS = {"key", "row", "col", "thumb", "has_display", "keycode", "base"}


def tool_list():
    """The `tools/list` result entries."""
    return [{"name": name, "description": desc, "inputSchema": schema, "annotations": ann}
            for name, (_fn, desc, schema, ann) in TOOLS.items()]


def call_tool(link, name, arguments):
    """Run one tool. Returns (result dict, None) or (None, error text)."""
    handler = TOOLS[name][0]
    if not isinstance(arguments, dict):
        return None, "arguments must be an object"
    try:
        return handler(link, arguments), None
    except ToolError as exc:
        return None, str(exc)


def result_content(result):
    """The MCP content items of a result: an "image" field as a PNG image item, the
    layout drawing as plain text, everything else as JSON text."""
    if set(result) == {"layer", "layout"}:
        return [{"type": "text", "text": result["layout"]}]
    items = []
    if "image" in result:
        result = dict(result)
        items.append({"type": "image", "data": result.pop("image"), "mimeType": "image/png"})
    items.append({"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=1)})
    return items
