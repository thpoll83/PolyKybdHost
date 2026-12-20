"""Wire protocol + transport for the PolyKybd control socket (headless-core H2).

Transport is stdlib ``multiprocessing.connection`` (Unix domain socket on
POSIX, a real Windows named pipe on win32) with HMAC ``authkey``
authentication and length-prefixed framing — zero third-party deps. We
deliberately use **only** ``send_bytes``/``recv_bytes`` carrying UTF-8 JSON
(never the pickling ``send``/``recv``), so the protocol stays language-
agnostic and safe.

Message shape is JSON-RPC 2.0-flavoured:
  request:      {"jsonrpc":"2.0","id":N,"method":str,"params":{...}}
  response:     {"jsonrpc":"2.0","id":N,"result":...}
  error:        {"jsonrpc":"2.0","id":N,"error":{"code":int,"message":str}}
  notification: {"jsonrpc":"2.0","method":str,"params":{...}}   (no id)

Server-push events are notifications sent after the client calls
``events.subscribe`` (their ``method`` is ``"event"`` and params carry the
core event ``name``/``payload`` — names defined in ``polyhost.core.events``).

The first exchange must be ``hello`` carrying the control-protocol version +
host version; a client refuses on major mismatch (mirrors the firmware
protocol gate).
"""
import json
import os
import secrets
import sys

from platformdirs import user_config_dir, user_runtime_dir

APP_NAME = "PolyHost"

# Bump on any breaking change to the framing or method/notification shapes.
# 2: user_lang.define / assistant define_language take "tag" in place of "code".
CONTROL_PROTOCOL_VERSION = 2

# Reserved JSON-RPC-ish error codes (negative, like JSON-RPC).
ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INVALID_PARAMS = -32602
ERR_INTERNAL = -32603
ERR_DEVICE = -32000          # device command returned failure
ERR_UNAVAILABLE = -32001     # worker suspended / device busy
ERR_VERSION_MISMATCH = -32002
ERR_MCP_DISABLED = -32003    # an MCP client while the `mcp_enabled` setting is off

HELLO = "hello"
EVENTS_SUBSCRIBE = "events.subscribe"
EVENT_NOTIFICATION = "event"

# Canonical method names — the server registry and the CLI both reference
# these so the wire names can never drift. Each maps to a PolyCore call;
# the (params -> result) contract is in the comment.
M_STATUS_GET = "status.get"            # {} -> status dict (PolyCore.get_status)
M_LANG_LIST = "lang.list"              # {} -> [code, ...]
M_LANG_SET = "lang.set"                # {"lang": "deDE"} -> (ok, payload)
M_BRIGHTNESS_SET = "brightness.set"    # {"value": 0..50} -> (ok, payload)
# Deliberate re-assert of the host brightness mode (daylight on -> AUTO_ON +
# current value, off -> AUTO_OFF). This is the way BACK from a manual preset:
# the firmware drops auto mode on any manual set and never re-engages on its own.
M_DAYLIGHT_REFRESH = "brightness.daylight_refresh"   # {} -> (ok, payload)
M_IDLE_SET = "idle.set"                # {"idle": bool} -> (ok, payload)
M_IDLE_STYLE_SET = "idle.style.set"    # {"value": 0|1|2} -> (ok, payload)  (0=pulse, 1=jitter, 2=iddqd attract demo)
M_IDLE_STYLE_GET = "idle.style.get"    # {} -> (ok, value)
M_IDLE_TIMEOUT_SET = "idle.timeout.set"  # {"value": 0..5} -> (ok, payload)  (IdleTimeout preset)
M_IDLE_TIMEOUT_GET = "idle.timeout.get"  # {} -> (ok, [preset, seconds])
M_TURN_OFF_SET = "turn_off.set"          # {"value": 0..4} -> (ok, payload)  (TurnOffTime preset, v44)
M_TURN_OFF_GET = "turn_off.get"          # {} -> (ok, [preset, seconds])
M_TURN_OFF_NOW = "turn_off.now"          # {} -> (ok, payload)  (displays off now, v44)
# Tap-hold timing (firmware protocol v29+; Auto Shift v30+). All ranges CLOSED
# (TapTerms): tapping term 100..500 ms, Flow Tap term 0..300 ms (0 = off), Auto
# Shift timeout 100..500 ms, 10 ms steps. An omitted or null value is left unchanged.
M_TAP_TERMS_SET = "tap_terms.set"  # {"tapping_term", "flow_tap_term", "auto_shift": bool, "auto_shift_ms"} (each ms|null) -> (ok, terms)
# Key attention (firmware protocol v32+): the focus ripple on one key.
M_KEY_ATTENTION = "key.attention"  # {"row", "col", "count" (0 = until cancelled), "period_ms"} | {"cancel": true} -> (ok, msg)
M_SCREEN_FX = "screen.fx"  # {"effect": preset | "custom" | "off", "seconds": 1..300, "spec": {...}} -> (ok, msg); protocol v42+
M_COMBOS_GET = "combos.get"   # {} -> (ok, {"available", "combo_term_ms", "combos", "tap_dances"}) (v33+)
M_COMBOS_SET = "combos.set"   # {"combos": [...]?, "tap_dances": [...]?} -> (ok, {"other_half"})
M_ULANG_GET = "user_lang.get"        # {"with_keys"?} -> (ok, {"available", "slots"}) (v41+)
M_ULANG_DEFINE = "user_lang.define"  # {"slot", "code", "keys", "override"?} -> (ok, {"slot", "code", "override", "missing"})
M_ULANG_CLEAR = "user_lang.clear"    # {"slot"} -> (ok, msg)
# The MIDI guide (firmware protocol v34+): ripple Fn, then the MIDI key, until the MIDI
# layer is on. "reset" forgets which programs already had it.
M_MIDI_GUIDE = "key.midi_guide"  # {"reset": bool} -> (ok, msg)
# Tutorials (services/tutorials, docs/tutorials-plan.md). List and state need no device.
M_TUTORIALS_LIST = "tutorials.list"   # {} -> {"tutorials", "errors", "protocol", "user_dir", "running"}
M_TUTORIAL_START = "tutorial.start"   # {"id"} -> (ok, state)
M_TUTORIAL_ACTION = "tutorial.action"  # {"action": "next"|"back"|"stop"} -> (ok, state)
M_TUTORIAL_STATE = "tutorial.state"   # {} -> state | None
# An AI assistant's own scripts (<config>/assistant_tutorials, docs/mcp-server-plan.md).
M_TUTORIAL_GET = "tutorial.get"       # {"id"} -> {"id", "source", "yaml"}
M_TUTORIAL_SAVE = "tutorial.save"     # {"yaml"} -> {"tutorial", "replaced"}
M_TUTORIAL_DELETE = "tutorial.delete"  # {"id"} -> {"removed"} (assistant scripts only)
# Changes an AI assistant makes, each one logged for undo (services/assistant_changes).
# The MCP server writes keys, combos and macros only through these.
M_ASSISTANT_KEYS_SET = "assistant.keys.set"      # {"changes": [{layer,row,col,keycode}]} -> {changes}
M_ASSISTANT_COMBO_SET = "assistant.combo.set"    # {"kind", "slot", "words"} -> {previous}
M_ASSISTANT_ULANG_DEFINE = "assistant.user_lang.define"  # {"slot", "code", "keys", "override"?} -> {slot, code, override, missing, previous}
M_ASSISTANT_ULANG_CLEAR = "assistant.user_lang.clear"    # {"slot"} -> {previous}
M_ASSISTANT_MACROS = "assistant.macros"          # {} -> {capacity, used, macros} (no text)
M_ASSISTANT_MACRO_SET = "assistant.macro.set"    # {"id", "text", "label"?, "replace"?} -> {id, label}
M_ASSISTANT_MACRO_CLEAR = "assistant.macro.clear"  # {"id"} -> {id, label}
M_ASSISTANT_CHANGES = "assistant.changes"        # {} -> {changes, max}
M_ASSISTANT_UNDO = "assistant.undo"              # {} -> {undone, skipped}
# The tray dialog's view, with macro text: never on the MCP allow-list.
M_ASSISTANT_MACRO_REVIEW = "assistant.macro.review"  # {} -> {macros: [{id, label, text, keys}]}
# For the user only (tray dialog, polyctl), never on the MCP allow-list: an assistant
# must not be able to remove the user's way back from its changes.
M_ASSISTANT_FORGET = "assistant.forget"  # {"group"?} -> {forgotten} (no group: every entry)
M_TAP_TERMS_GET = "tap_terms.get"  # {} -> (ok, {"tapping_term", "flow_tap_term", "flow_tap_available", "auto_shift_available", "auto_shift", "auto_shift_ms"})
# AI agents on the number row (services/agents). No device I/O: the registry is
# host state, so these work with the keyboard away and the feature off.
M_AGENTS_LIST = "agents.list"      # {} -> {"agents": [...], "page", "pages", "enabled", "active"}
M_AGENTS_REPORT = "agents.report"  # {"vendor","session_id","state"|null,"event","headline","cwd","pid",...} -> agent|null
M_AGENTS_LABEL = "agents.label"    # {"vendor","session_id","text"} -> "ok"
M_AGENTS_FORGET = "agents.forget"  # {"vendor","session_id"} -> "ok" (a cloud agent: also on the relay)
M_AGENTS_FORGET_INACTIVE = "agents.forget_inactive"  # {} -> how many idle/done/stale agents were removed
M_AGENTS_RAISE = "agents.raise"    # {"vendor","session_id"} -> "raising"
# Claude Code cloud sessions through the relay (services/agents/cloud_relay.py).
# CONNECT and DISCONNECT talk to the relay over the network.
M_AGENTS_CLOUD_STATUS = "agents.cloud.status"          # {} -> {"configured", "connection", "setup"?}
M_AGENTS_CLOUD_CONNECT = "agents.cloud.connect"        # {} -> status (creates a channel if none)
M_AGENTS_CLOUD_DISCONNECT = "agents.cloud.disconnect"  # {} -> what happened on the relay
M_AGENTS_CLOUD_JOIN_CODE = "agents.cloud.join_code"    # {} -> the channel's join code (a secret)
M_AGENTS_CLOUD_JOIN = "agents.cloud.join"              # {code, replace?} -> status
M_AGENTS_CLOUD_LEAVE = "agents.cloud.leave"            # {} -> this computer only; the channel stays
M_GLYPH_SCRIPT_SET = "glyph.script.set"  # {"value": 0|1|...} -> (ok, payload)  (0=standard, 1=tengwar)
M_GLYPH_SCRIPT_GET = "glyph.script.get"  # {} -> (ok, value)
# Keycap legend SIZE (firmware protocol v13+). A closed range, unlike the script
# above: 0=small (the original face), 1=medium, 2=large — the firmware NACKs
# anything else. Affects a key's MAIN legend only, not the shift/AltGr previews.
M_GLYPH_PLACEMENT_SET = "glyph.placement.set"  # {"value": 0|1} -> (ok, payload)  (0=centre, 1=top-left)
M_GLYPH_PLACEMENT_GET = "glyph.placement.get"  # {} -> (ok, value)
M_GLYPH_SIZE_SET = "glyph.size.set"      # {"value": 0|1|2} -> (ok, payload)
M_GLYPH_SIZE_GET = "glyph.size.get"      # {} -> (ok, value)
M_REPLAY_ANIM = "anim.replay"            # {} -> (ok, payload)  replay the startup ("Eden") animation
# Developer: what the mock keyboard shows on its keycaps (PolyCore.mock_keycaps).
M_MOCK_KEYCAPS = "mock.keycaps"          # {"modifier": 0..15} -> (ok, {images, base_layer, ...})
# Firmware crash records (protocol v16+). GET returns the archived record of one half
# as crash_report.CrashRecord.to_dict() (or None); CLEAR erases the keyboard's archive.
M_CRASH_GET = "crash.get"                # {"which": 0|1} -> (ok, record|None)
M_CRASH_CLEAR = "crash.clear"            # {} -> (ok, payload)
# Hardware IDs (cmd 50, protocol v37+): the flash unique IDs of both halves, raw.
M_HW_IDS_GET = "device.hwids"            # {} -> (ok, {"own": hex|None, "other": hex|None})
# VIA values (protocol v39+), on the firmware's legacy raw HID ids. RGB changes are RAM only.
M_RGB_MATRIX_GET = "rgb.get"             # {} -> (ok, {enabled, effect, brightness, speed, hue, sat})
M_RGB_MATRIX_SET = "rgb.set"             # {enabled?, effect?, brightness?, speed?, hue?, sat?} -> (ok, payload)
M_UPTIME_GET = "device.uptime"           # {} -> (ok, ms)
M_INDICATE = "device.indicate"           # {} -> (ok, payload)  blink the RGB matrix
M_SWITCH_MATRIX_GET = "device.matrix"    # {} -> (ok, [row, ...])  only with the keyboard's debug on
M_REBOOT = "device.reboot"               # {} -> "rebooting" (cmd 43, protocol v22+)
# Boot-loop diagnostic: progress and the verdict arrive as boot_loop_* events.
M_BOOT_LOOP_START = "bootloop.start"     # {"rounds": 1..50} -> {"rounds": n}
M_BOOT_LOOP_CANCEL = "bootloop.cancel"   # {} -> "cancelling"
# Re-detect the host unicode input method (WinCompose vs native) and push it to the
# keyboard. Normally sent once per connect; needed when WinCompose is installed or
# quit mid-session. {} -> (ok, {"mode": "WinCompose"|"Windows"|...})
M_UNICODE_MODE_REFRESH = "unicode.mode.refresh"
M_OVERLAY_SEND = "overlay.send"        # {"files": [name, ...], "underlay"?: [name, ...]} -> {"queued": bool}
# "underlay" names the files drawn dimmed under a website's overlay (handler/common.Underlay).
M_OVERLAY_ENABLE = "overlay.enable"    # {} -> (ok, payload)
M_OVERLAY_DISABLE = "overlay.disable"  # {} -> (ok, payload)
M_OVERLAY_RESET = "overlay.reset"      # {} -> (ok, payload)
M_KEYMAP_LAYER_COUNT = "keymap.layer_count"      # {} -> (ok, count)
M_KEYMAP_LAYER_NAMES = "keymap.layer_names"      # {} -> (ok, [str, ...])
M_KEYMAP_DEFAULT_LAYER = "keymap.default_layer"  # {} -> (ok, layer)
M_KEYMAP_BUFFER = "keymap.buffer"      # {} -> (ok, [int, ...])
M_KEYMAP_SET = "keymap.set"            # {"layer","row","col","keycode"} -> (ok, payload)

# Dynamic macros. Whole-buffer by design (see PolyCore.macro_set): the bodies share one
# NUL-delimited buffer, so editing one means rewriting everything after it.
M_MACRO_LIST = "macro.list"            # {} -> (ok, {count,label_len,capacity,used,macros})
M_MACRO_SET = "macro.set"              # {"id","text"?,"steps"?,"label"?} -> (ok, payload)
M_MACRO_CLEAR = "macro.clear"          # {"id"} -> (ok, payload)
M_COMMANDS_EXECUTE = "commands.execute"  # {"lines": [str, ...]} -> {"queued": True}
M_FW_VERSION = "fw.version"            # {} -> {"version","fw_size","fw_crc"} (LIVE device query)
M_FW_FLASH = "fw.flash"                # {"path": str, "apply": bool} -> {"queued": bool} (streams fw_flash_* events)
M_UPDATE_CHECK = "update.check"        # {} -> {"available": bool, "version": str, "url": str}
M_UPDATE_INSTALL = "update.install"    # {} -> {"queued": bool, "version": str} (streams update_* events)
M_PAUSE_SET = "pause.set"              # {"paused": bool} -> {"paused": bool}
M_SET_NEWER_FW_POLICY = "fw.newer_policy.set"  # {"choice": "ignore"|"safe"} -> {"choice": str}
M_MRU_SAVE = "mru.save"                # {} -> {"queued": True}
M_SETTINGS_GET = "settings.get"        # {"key": str} -> value
M_SETTINGS_LIST = "settings.list"      # {} -> {key: value, ...} (all settings)
M_SETTINGS_SET = "settings.set"        # {"key","value"} -> (ok, payload)
# Advanced device commands (the GUI "All PolyKybd Commands" submenu).
M_RESET_DYNAMIC_KEYMAP = "keymap.reset"        # {} -> (ok, payload)
M_OVERLAY_RESET_BUFFERS = "overlay.reset_buffers"   # {} -> (ok, payload)
M_OVERLAY_RESET_MAPPING = "overlay.reset_mapping"   # {} -> (ok, payload)
M_OVERLAY_RESET_USAGE = "overlay.reset_usage"       # {} -> (ok, payload)
M_OVERLAY_SET_ALL_USAGE = "overlay.set_all_usage"   # {} -> (ok, payload)
M_OVERLAY_MAPPING_SEND = "overlay.mapping_send"     # {"mapping": {idx: idx}} -> (ok, payload)
M_ACTIVATE_BOOTLOADER = "fw.bootloader"             # {} -> {"queued": True}
M_SET_HANDEDNESS = "fw.set_handedness"              # {"master_is_left": bool} -> {"queued": True}
# Same, plus the Rev.2 board flag of the connected half (firmware protocol 24). A
# method of its own, not a param of the one above: a daemon that predates it then
# answers "unknown method" instead of setting the side and dropping the flag.
M_SET_HANDEDNESS_BOARD = "fw.set_handedness_board"  # {"master_is_left": bool, "split_vbus": bool}
                                                    #   -> {"queued": True}
M_FW_APPLY_STAGED = "fw.apply_staged"               # {} -> {"queued": True} (streams fw_apply_* events)
M_FONTPACK_FLASH = "fontpack.flash"    # {"path": str, "bundle_id": int=0} or {"bundle": id|index}
                                       #   -> {"queued": bool} (streams fontpack_flash_* events)
M_FONTPACK_STATUS = "fontpack.status"  # {} -> {"present", "abi", "content_version", "font_count"}
M_FONTPACK_SYNC = "fontpack.sync"      # {"force": bool=False} -> {"queued","force"}; flashes the
                                       # stale + previously-failed bundles, or ALL when force
M_FONTPACK_WIPE = "fontpack.wipe"      # {} -> {"queued": bool}; empties all bundle slots
M_FONTPACK_BUNDLES = "fontpack.bundles"  # {} -> {"shipped": bool, "bundles": [{id,index,device_version,
                                         #        shipped_version,stale}]} (per-bundle device vs shipped)
M_EMOJIDICT_STATUS = "emojidict.status"  # {} -> {"shipped","supported","selected","device",
                                         #   "dictionaries": [{id,label,name,native,revision,size}]}
M_EMOJIDICT_CHOOSE = "emojidict.choose"  # {"id": str} | {"path": str} -> chosen id or path;
                                         #   "path": "" stops using a dictionary file
M_DOOM_INSTALL = "doom.install"        # {"path": str} -> {"queued": bool}; installs the easter egg's
                                       #   WHX game data (streams fontpack_flash_* events)
M_DOOM_INSTALL_PACK = "doom.install_pack"  # {"path": str} -> {"queued": bool}; installs the easter
                                       #   egg's executable engine pack (.plyx, same event stream)
M_HOST_SHUTDOWN = "host.shutdown"      # {} -> {"shutting_down": True}
# Inject an external active-window report into remote window tracking (H4c).
# {"handle": str|int, "name": str, "title": str} -> (ok, payload). Same data the
# cross-machine TCP relay carries, but over the control socket (a local client /
# polyctl). The matcher/transport unification is a follow-up; this just feeds the
# existing remote path.
M_WINDOW_REPORT = "window.report"

# Anonymous usage census (polyhost/services/telemetry.py). Status/preview are
# reads; enabling is just the settings key, exposed separately so `polyctl
# telemetry` reads as one feature rather than three settings pokes.
# The MCP server for AI assistants (polyhost/mcp, docs/mcp-server-plan.md) names
# its connection with this first. From then on the control server answers that
# connection only while the `mcp_enabled` setting is on (ERR_MCP_DISABLED), and
# only the methods polyhost.mcp.tools.ALLOWED_METHODS lists. It is a gate for an
# honest client: a process that can read the authkey can skip it.
# The user's overlay sets (services/user_overlays, docs/mcp-server-plan.md v2). No
# device I/O except the preview, which reads layer 0 of the keymap.
M_USER_OVERLAY_LIST = "user_overlay.list"        # {} -> [{app, keys}]
M_USER_OVERLAY_GET = "user_overlay.get"          # {"app"} -> [binding] | None
M_USER_OVERLAY_SET = "user_overlay.set"          # {"app", "bindings", "merge"?} -> {placed, files}
M_USER_OVERLAY_CLEAR = "user_overlay.clear"      # {"app", "key"?, "mods"?} -> {removed}
M_USER_OVERLAY_PREVIEW = "user_overlay.preview"  # {"app", "mods"?, "layer"?} -> {png_base64}
M_CLIENT_IDENTIFY = "client.identify"  # {"client": "mcp"} -> {"client": "mcp", "allowed": bool}
MCP_SETTING = "mcp_enabled"

M_TELEMETRY_STATUS = "telemetry.status"    # {} -> {"enabled","endpoint","install_id",...}
M_TELEMETRY_PREVIEW = "telemetry.preview"  # {} -> the exact payload that would be sent
M_TELEMETRY_SET = "telemetry.set"          # {"enabled": bool} -> (ok, payload)
M_TELEMETRY_SEND = "telemetry.send"        # {} -> (ok, msg); ignores the daily throttle

# ---------------------------------------------------------------------------
# Endpoint location + authkey (filesystem-permission gated, local only)
# ---------------------------------------------------------------------------

# Network window-report endpoint (H4d). A *separate* AF_INET listener that
# serves ONLY `window.report` (see polyhost/server/window_report_server.py),
# distinct from the local device-control socket above. Its own port + its own
# authkey keep it isolated from the full control registry. The legacy plaintext
# relay (polyhost/handler/remote_window.py) still uses TCP_PORT 50162; this uses
# a different port so the two can coexist during the transition.
WINDOW_REPORT_PORT = 50163

def _config_dir() -> str:
    d = user_config_dir(APP_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def endpoint_address() -> str:
    """Listener/Client address. UDS path on POSIX (mode 0600 after bind),
    a per-user named pipe on Windows."""
    if sys.platform == "win32":
        return r"\\.\pipe\polykybd-" + os.environ.get("USERNAME", "user")
    # Prefer the runtime dir (tmpfs, auto-cleaned); fall back to config dir.
    try:
        base = user_runtime_dir(APP_NAME)
        os.makedirs(base, exist_ok=True)
    except Exception:
        base = _config_dir()
    return os.path.join(base, "polykybd.sock")


def instance_lock_path(address=None) -> str:
    """Path of the file lock that makes the control endpoint a real instance lock.

    ``probe_existing`` -> ``clear_stale_endpoint`` -> ``Listener()`` is a
    check-then-act, and two daemons starting in the same millisecond both read
    STALE, both unlink and one loses the bind (field, 2026-09-19: an
    ``OSError: [Errno 48] Address already in use`` traceback in crash_log.txt).
    The lock makes that sequence atomic; see
    :func:`polyhost.server.instance.claim_instance`.

    Lives beside the endpoint so two different endpoints never share one lock —
    except on Windows, where a named pipe has no filesystem path at all and the
    lock goes in the config dir, namespaced by the pipe name."""
    address = address or endpoint_address()
    if sys.platform == "win32":
        return os.path.join(_config_dir(), address.rsplit("\\", 1)[-1] + ".instance.lock")
    return address + ".instance.lock"


def gui_lock_path() -> str:
    """Path of the file lock that keeps a plain GUI launch to ONE tray icon.

    Separate from the endpoint's own lock on purpose: under daemon-by-default
    the tray and the core daemon are different processes, and the tray holds
    this one while the daemon holds the endpoint. Sharing one file would have
    the tray's claim block the daemon it just spawned.

    In the config dir rather than beside the socket: it is per user, and unlike
    the endpoint lock it guards no address."""
    return os.path.join(_config_dir(), "polykybd.gui.lock")


def forwarder_lock_path() -> str:
    """Path of the file lock that keeps the forwarder to ONE process per user.

    A file of its own, not :func:`gui_lock_path`: forwarding to your own
    keyboard machine runs a forwarder beside the tray app, and the two must
    not turn each other away."""
    return os.path.join(_config_dir(), "polykybd.forwarder.lock")


def authkey_path() -> str:
    return os.path.join(_config_dir(), "polykybd.authkey")


def agents_store_path() -> str:
    """The agent registry of the last run (services/agents/store.py)."""
    return os.path.join(_config_dir(), "agents.json")


def agent_hook_log_path() -> str:
    """One line for each agent hook run (services/agents/hook_log.py)."""
    return os.path.join(_config_dir(), "agent_hooks.log")


def cloud_relay_path() -> str:
    """The cloud-session channel's secrets (services/agents/cloud_relay.py)."""
    return os.path.join(_config_dir(), "cloud_relay.json")


def window_report_authkey_path() -> str:
    """Authkey for the network window-report endpoint (H4d).

    Deliberately a *separate* key from the local control socket's: the network
    listener serves only `window.report`, so leaking/sharing this key (which the
    forwarder on another machine needs) never grants the device-control surface.
    """
    return os.path.join(_config_dir(), "polykybd-winreport.authkey")


def load_or_create_authkey(path=None) -> bytes:
    """Return the shared HMAC secret, creating a 0600 file on first use.

    With no argument this is the local control socket's key (``authkey_path``);
    pass ``window_report_authkey_path()`` for the separate network
    window-report key. On POSIX the 0600 file is defense-in-depth (the socket is
    already perm-gated); on Windows it is the primary gate for the named pipe."""
    if path is None:
        path = authkey_path()
    # Create atomically with O_EXCL so two near-simultaneous first launches
    # can't each generate a different key and have the later writer overwrite
    # the key the earlier server already bound with (which would then fail
    # every probe_existing/polyctl auth until restart). The loser of the race
    # gets FileExistsError and rereads the winner's key.
    for _ in range(5):
        try:
            with open(path, "rb") as f:
                key = f.read().strip()
            if key:
                return key
        except OSError:
            pass
        new_key = secrets.token_hex(32).encode("ascii")
        try:
            # 0600 best effort on Windows, which ignores the mode bits.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            # Another launch created it first; loop to reread its key. A
            # zero-byte file (crash mid-write under the old code) is corrupt —
            # drop it and retry rather than spin forever.
            try:
                if not os.path.getsize(path):
                    os.unlink(path)
            except OSError:
                pass
            continue
        try:
            os.write(fd, new_key)
        finally:
            os.close(fd)
        return new_key
    # Last resort after repeated races: use whatever is on disk.
    with open(path, "rb") as f:
        return f.read().strip()


def secure_endpoint(address: str) -> None:
    """Tighten the UDS file mode to 0600 after the Listener binds it.
    No-op on Windows (named pipe ACLs are separate)."""
    if sys.platform != "win32":
        try:
            os.chmod(address, 0o600)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Framing — UTF-8 JSON over send_bytes/recv_bytes (never pickle send/recv)
# ---------------------------------------------------------------------------

def _json_default(obj):
    """Last-resort encoder for values JSON can't represent natively.

    Device-call results ride the ``(ok, payload)`` contract as opaque
    payloads, and the payload is frequently the **raw HID reply** — a
    ``bytes``/``bytearray`` like the ACK ``b"P\\x0d."``. The client only logs
    it, but ``json.dumps`` can't encode bytes, so without this the whole frame
    failed to serialize and the server dropped the connection mid-reply (the
    client saw a bare EOF after the device had already applied the change —
    e.g. brightness.set turned the displays bright yet reported a lost
    connection). Decode such payloads to a string so the reply goes out
    cleanly. Genuinely unexpected types still raise, surfacing real bugs."""
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).decode("latin-1")
    raise TypeError(
        f"Object of type {type(obj).__name__} is not JSON serializable")


def send_message(conn, obj) -> None:
    conn.send_bytes(json.dumps(obj, default=_json_default).encode("utf-8"))


def recv_message(conn):
    """Read one framed JSON message. Raises EOFError when the peer closes."""
    return json.loads(conn.recv_bytes().decode("utf-8"))


# ---------------------------------------------------------------------------
# JSON-RPC message builders
# ---------------------------------------------------------------------------

def make_request(req_id, method, params=None):
    return {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}}


def make_response(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def make_error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def make_notification(method, params=None):
    return {"jsonrpc": "2.0", "method": method, "params": params or {}}


def make_event(name, payload):
    """A core event pushed to a subscribed client as a notification."""
    return make_notification(EVENT_NOTIFICATION, {"name": name, "payload": payload})


def hello_params(host_version: str) -> dict:
    return {"control_protocol": CONTROL_PROTOCOL_VERSION, "host_version": host_version}


def check_hello(params: dict) -> tuple[bool, str]:
    """Client-side: verify the server's hello. Major version must match."""
    got = (params or {}).get("control_protocol")
    if got != CONTROL_PROTOCOL_VERSION:
        return False, (f"control protocol mismatch: client v{CONTROL_PROTOCOL_VERSION}, "
                       f"server v{got} — restart so versions match")
    return True, ""
