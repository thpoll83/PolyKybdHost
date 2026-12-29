"""Control server for the PolyKybd headless core.

Exposes :class:`polyhost.core.poly_core.PolyCore` as JSON-RPC over the
:mod:`polyhost.server.protocol` transport, for the GUI client and the CLI.

Threading:
  - one daemon **accept-loop** thread owns the ``Listener``;
  - each connection gets one daemon **handler** thread dispatching through
    ``REGISTRY``;
  - writes are serialized per connection, so the handler and the event
    fan-out never interleave a frame.

Accept/handler threads, ``hello``, error mapping and the non-deadlocking
``stop()`` are shared with
:class:`polyhost.server.window_report_server.WindowReportServer` via
:class:`polyhost.server.mpc_listener.MpcListenerServer`. Local here: the
**method registry** (the device-control surface the network endpoint must
not have), the write locks and the event fan-out.

Core events go to every connection that sent ``events.subscribe``; the
server subscribes to the core once at ``start()``.
"""
import queue
import threading
import time

from polyhost.handler.common import with_underlays
from polyhost.server import protocol as p
from polyhost.server.mpc_listener import MpcListenerServer, RpcError


MCP_DISABLED_MESSAGE = ("AI assistants are turned off in PolyKybdHost. Turn on "
                        "Settings > Connections > AI assistants > Allow AI assistants "
                        "(MCP), or run `polyctl settings set mcp_enabled true`.")

_RGB_KEYS = ("enabled", "effect", "brightness", "speed", "hue", "sat", "save")


def _rgb_params(params):
    """The RGB matrix keys of an M_RGB_MATRIX_SET request; anything else is refused."""
    extra = set(params) - set(_RGB_KEYS)
    if extra:
        raise RpcError(p.ERR_INVALID_PARAMS, f"unknown rgb keys: {sorted(extra)}")
    # PolyKybd.set_rgb_matrix tests `enabled is False`: a 0 would leave the lights on.
    if params.get("enabled") is not None and not isinstance(params["enabled"], bool):
        raise RpcError(p.ERR_INVALID_PARAMS, "enabled must be true or false")
    if not isinstance(params.get("save", False), bool):
        raise RpcError(p.ERR_INVALID_PARAMS, "save must be true or false")
    return {k: params[k] for k in _RGB_KEYS if k in params}


def _unwrap(result):
    """Normalize a PolyCore ``(ok, payload)`` return to a JSON-RPC result.

    ``ok`` falsy -> raise ``RpcError(ERR_DEVICE, str(payload))``.
    ``ok`` truthy -> the payload becomes the result.
    """
    ok, payload = result
    if not ok:
        raise RpcError(p.ERR_DEVICE, str(payload))
    return payload


def _bool_param(params, key):
    """A required JSON boolean. ``bool()`` would read the string "false" as True."""
    value = params[key]
    if not isinstance(value, bool):
        raise RpcError(p.ERR_INVALID_PARAMS, f"'{key}' must be a boolean")
    return value


def _opt_bool_param(params, key, default=False):
    """An optional JSON boolean (see _bool_param)."""
    if key not in params:
        return default
    return _bool_param(params, key)


def _str_param(params, key, max_len):
    """A required string of at most `max_len` characters."""
    value = params.get(key)
    if not isinstance(value, str) or len(value) > max_len:
        raise RpcError(p.ERR_INVALID_PARAMS,
                       f"'{key}' must be a string of at most {max_len} characters")
    return value


class ControlServer(MpcListenerServer):
    """Serve a :class:`PolyCore` over the local control socket."""

    def __init__(self, core, host_version, log, *,
                 on_shutdown=None, address=None, authkey=None):
        super().__init__(
            address=address or p.endpoint_address(),
            authkey=authkey if authkey is not None else p.load_or_create_authkey(),
            host_version=host_version,
            log=log,
            thread_prefix="control")
        self.core = core
        self._on_shutdown = on_shutdown

        # Per-connection write locks and the subset subscribed to events. The
        # live-connection set itself is the base's; these ride alongside it via
        # the on_connection_added / _dropped hooks.
        self._conn_locks = {}
        self._subscribed = set()
        # Connections that sent client.identify {"client": "mcp"}: gated by the
        # mcp_enabled setting and the MCP allow-list on every later request.
        self._mcp_conns = set()

        # Core events are handed off to this queue and sent by a dedicated
        # thread; the emitting core/worker thread must never do socket I/O (a
        # full socket buffer would stall the reconnect probe / device work —
        # see the threading-model notes in CLAUDE.md).
        self._event_q = queue.Queue()
        self._sender_thread = None

        # Set by host.shutdown; the teardown callback fires only after the
        # reply has been written (see after_dispatch), so the client sees the ack.
        self._pending_shutdown = False

        self.registry = self._build_registry()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def secure_listener(self):
        """Tighten the endpoint's permissions right after bind (0600 UDS)."""
        p.secure_endpoint(self.address)

    def start(self):
        """Bind the listener, tighten its permissions, and start accepting."""
        # Start the event sender before subscribing so no event is dropped.
        self._sender_thread = threading.Thread(
            target=self._event_sender_loop, name="control-events", daemon=True)
        self._sender_thread.start()
        # Subscribe to the core exactly once; fan-out filters by subscription.
        self.core.subscribe(self._on_core_event)
        super().start()

    def stop(self):
        """Stop accepting and close everything. Best-effort, never raises."""
        # Wake the sender thread so it can exit its blocking queue.get().
        self._event_q.put(None)
        super().stop()
        self._conn_locks.clear()
        self._subscribed.clear()

    # ------------------------------------------------------------------
    # Per-connection state + serialized writes
    # ------------------------------------------------------------------

    def on_connection_added(self, conn):
        with self._lock:
            self._conn_locks[conn] = threading.Lock()

    def on_connection_dropped(self, conn):
        with self._lock:
            self._conn_locks.pop(conn, None)
            self._subscribed.discard(conn)
            self._mcp_conns.discard(conn)

    def send(self, conn, obj):
        """Serialize writes per connection so the handler thread and the event
        fan-out can never interleave halves of two frames on one socket.

        The lock table is also the liveness registry: a lock exists from
        ``on_connection_added`` until ``on_connection_dropped`` (under the mutex
        that drops the subscription). No lock means the connection is gone, so the
        write is skipped; the fan-out sends outside the mutex and could otherwise
        write to a closing connection unsynchronised.
        """
        lock = self._conn_locks.get(conn)
        if lock is None:
            return
        with lock:
            p.send_message(conn, obj)

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def dispatch(self, conn, req_id, method, params):
        handler = self.registry.get(method)
        if handler is None:
            return p.make_error(
                req_id, p.ERR_METHOD_NOT_FOUND, f"unknown method '{method}'")
        if not isinstance(params, dict):
            # A frame's params can be any JSON value. A list or a number reached
            # params.get() and was answered as an internal error with a traceback.
            return p.make_error(req_id, p.ERR_INVALID_PARAMS, "params must be an object")
        with self._lock:
            is_mcp = conn in self._mcp_conns
        if is_mcp and method != p.M_CLIENT_IDENTIFY:
            refused = self._mcp_refusal(method, params)
            if refused is not None:
                return p.make_error(req_id, *refused)
        started = time.monotonic()
        try:
            return p.make_response(req_id, handler(conn, params))
        finally:
            # How long each request took: the field figure that RPC_TIMEOUT_S
            # (client/remote_core.py) is checked against. This server only: the
            # window report server's requests are frequent and not what that limit bounds.
            self.log.debug("RPC %s took %.0f ms", method, (time.monotonic() - started) * 1000)

    # ------------------------------------------------------------------
    # MCP clients (polyhost/mcp, docs/mcp-server-plan.md)
    # ------------------------------------------------------------------

    def _mcp_allowed(self):
        """The mcp_enabled setting, read on every request so a change applies at once."""
        try:
            return self.core.settings_get(p.MCP_SETTING) is True
        except Exception:  # noqa: BLE001 -- an unreadable setting refuses
            return False

    def _mcp_refusal(self, method, params):
        """(code, message) when an MCP connection may not call `method`, else None.

        The MCP server checks the same allow-list before it sends; this second
        check keeps a changed or older MCP server inside it too."""
        if not self._mcp_allowed():
            return p.ERR_MCP_DISABLED, MCP_DISABLED_MESSAGE
        from polyhost.mcp.tools import ALLOWED_METHODS, READABLE_SETTINGS
        if method not in ALLOWED_METHODS or (
                method == p.M_SETTINGS_GET and params.get("key") not in READABLE_SETTINGS):
            return p.ERR_METHOD_NOT_FOUND, f"'{method}' is not available to AI assistants"
        return None

    def _identify(self, conn, params):
        client = params.get("client")
        if client != "mcp":
            raise RpcError(p.ERR_INVALID_PARAMS, "'client' must be \"mcp\"")
        with self._lock:
            self._mcp_conns.add(conn)
        return {"client": client, "allowed": self._mcp_allowed()}

    def after_dispatch(self, conn, method):
        # host.shutdown defers teardown to here so the reply is on the wire
        # before quit_app() closes the connection (the client would otherwise
        # see EOF instead of {"shutting_down": True}).
        if self._pending_shutdown:
            self._pending_shutdown = False
            if self._on_shutdown is not None:
                self._on_shutdown()

    # ------------------------------------------------------------------
    # Core event fan-out
    # ------------------------------------------------------------------

    def _on_core_event(self, name, payload):
        """Called on core/worker threads — hand off without blocking.

        Only enqueues; the dedicated sender thread does the socket I/O so a
        slow/stopped subscriber can never stall the emitting thread."""
        self._event_q.put((name, payload))

    def _event_sender_loop(self):
        """Drain queued core events and push them to subscribers (own thread)."""
        while True:
            item = self._event_q.get()
            if item is None:        # sentinel from stop()
                break
            name, payload = item
            with self._lock:
                targets = list(self._subscribed)
            if not targets:
                continue
            event = p.make_event(name, payload)
            dead = []
            for conn in targets:
                try:
                    self.send(conn, event)   # per-connection write lock
                except Exception:   # noqa: BLE001 — subscriber went away
                    dead.append(conn)
            for conn in dead:
                self._drop(conn)

    # ------------------------------------------------------------------
    # Method registry
    # ------------------------------------------------------------------

    def _build_registry(self):
        c = self.core
        return {
            p.M_CLIENT_IDENTIFY: self._identify,
            p.M_USER_OVERLAY_LIST: lambda conn, params: _unwrap(c.user_overlay_list()),
            p.M_USER_OVERLAY_GET: lambda conn, params: _unwrap(c.user_overlay_get(params["app"])),
            p.M_USER_OVERLAY_SET: lambda conn, params: _unwrap(c.user_overlay_set(
                params["app"], params["bindings"], merge=_opt_bool_param(params, "merge"),
                expires_in_s=params.get("expires_in_s"))),
            p.M_USER_OVERLAY_CLEAR: lambda conn, params: _unwrap(c.user_overlay_clear(
                params["app"], params.get("key"), params.get("mods"))),
            p.M_USER_OVERLAY_PREVIEW: lambda conn, params: _unwrap(c.user_overlay_preview(
                params["app"], params.get("mods"), params.get("layer", 0),
                bindings=params.get("bindings"))),
            p.M_STATUS_GET: lambda conn, params: c.get_status(),
            p.M_LANG_LIST: lambda conn, params: c.list_languages(),
            p.M_LAYOUT_TYPES: lambda conn, params: _unwrap(c.layout_types_language(
                str(params["lang"]), bool(params["typed"]), bool(params.get("us")))),
            p.M_LANG_SET: lambda conn, params: _unwrap(c.set_language(params["lang"])),
            p.M_BRIGHTNESS_SET: lambda conn, params: _unwrap(c.set_brightness(params["value"])),
            p.M_IDLE_SET: lambda conn, params: _unwrap(c.set_idle(params["idle"])),
            p.M_IDLE_STYLE_SET: lambda conn, params: _unwrap(c.set_idle_style(params["value"])),
            p.M_IDLE_STYLE_GET: lambda conn, params: _unwrap(c.get_idle_style()),
            p.M_IDLE_TIMEOUT_SET: lambda conn, params: _unwrap(c.set_idle_timeout(params["value"])),
            p.M_IDLE_TIMEOUT_GET: lambda conn, params: _unwrap(c.get_idle_timeout()),
            p.M_TURN_OFF_SET: lambda conn, params: _unwrap(c.set_turn_off(params["value"])),
            p.M_TURN_OFF_GET: lambda conn, params: _unwrap(c.get_turn_off()),
            p.M_TURN_OFF_NOW: lambda conn, params: _unwrap(c.turn_off_now()),
            p.M_REGIONAL_GET: lambda conn, params: _unwrap(c.get_regional_mask()),
            p.M_REGIONAL_SET: lambda conn, params: _unwrap(c.set_regional_mask(params["mask"])),
            p.M_REGIONAL_APPLY: lambda conn, params: _unwrap(c.refresh_regional_flags()),
            p.M_TAP_TERMS_SET: lambda conn, params: _unwrap(c.set_tap_terms(
                params.get("tapping_term"), params.get("flow_tap_term"),
                params.get("auto_shift"), params.get("auto_shift_ms"))),
            p.M_TAP_TERMS_GET: lambda conn, params: _unwrap(c.get_tap_terms()),
            p.M_COMBOS_GET: lambda conn, params: _unwrap(c.combos_get()),
            p.M_ULANG_GET: lambda conn, params: _unwrap(c.user_languages_get(
                _opt_bool_param(params, "with_keys"),
                **{k: params[k] for k in ("keys_of",) if k in params})),
            p.M_ULANG_DEFINE: lambda conn, params: _unwrap(c.user_language_define(
                params.get("slot"), params.get("tag"), params.get("keys"),
                _opt_bool_param(params, "override"),
                **{k: params[k] for k in ("expected", "flag", "direction") if k in params})),
            p.M_ULANG_CLEAR: lambda conn, params: _unwrap(c.user_language_clear(
                params.get("slot"), **{k: params[k] for k in ("expected",) if k in params})),
            p.M_COMBOS_SET: lambda conn, params: _unwrap(c.combos_set(
                params.get("combos"), params.get("tap_dances"))),
            p.M_KEY_ATTENTION: lambda conn, params: _unwrap(
                c.key_attention_cancel() if params.get("cancel") else c.key_attention(
                    params["row"], params["col"], params.get("count", 3),
                    params.get("period_ms", 4000))),
            p.M_SCREEN_FX: lambda conn, params: _unwrap(
                c.screen_effect(params.get("effect"), params.get("seconds", 60), params.get("spec"))),
            p.M_MIDI_GUIDE: lambda conn, params: _unwrap(
                c.midi_guide(_bool_param(params, "reset") if "reset" in params else False)),
            p.M_TUTORIALS_LIST: lambda conn, params: c.tutorials_list(),
            p.M_TUTORIAL_START: lambda conn, params: _unwrap(c.tutorial_start(params["id"])),
            p.M_TUTORIAL_ACTION: lambda conn, params: _unwrap(
                c.tutorial_action(params["action"])),
            p.M_TUTORIAL_STATE: lambda conn, params: c.tutorial_state(),
            p.M_TUTORIAL_GET: lambda conn, params: _unwrap(c.tutorial_get(params["id"])),
            p.M_TUTORIAL_SAVE: lambda conn, params: _unwrap(c.tutorial_save(params["yaml"])),
            p.M_TUTORIAL_DELETE: lambda conn, params: _unwrap(c.tutorial_delete(params["id"])),
            p.M_ASSISTANT_KEYS_SET: lambda conn, params: _unwrap(
                c.assistant_keys_set(params["changes"])),
            p.M_ASSISTANT_COMBO_SET: lambda conn, params: _unwrap(c.assistant_combo_set(
                params["kind"], params["slot"], params["words"])),
            p.M_ASSISTANT_ULANG_DEFINE: lambda conn, params: _unwrap(c.assistant_user_language_define(
                params.get("slot"), params.get("tag"), params.get("keys"),
                _opt_bool_param(params, "override"),
                **{k: params[k] for k in ("direction",) if k in params})),
            p.M_ASSISTANT_ULANG_CLEAR: lambda conn, params: _unwrap(
                c.assistant_user_language_clear(params.get("slot"))),
            p.M_ASSISTANT_MACROS: lambda conn, params: _unwrap(c.assistant_macros()),
            p.M_ASSISTANT_MACRO_SET: lambda conn, params: _unwrap(c.assistant_macro_set(
                params["id"], params["text"], params.get("label"),
                _opt_bool_param(params, "replace"))),
            p.M_ASSISTANT_MACRO_CLEAR: lambda conn, params: _unwrap(
                c.assistant_macro_clear(params["id"])),
            p.M_ASSISTANT_CHANGES: lambda conn, params: _unwrap(c.assistant_changes()),
            p.M_ASSISTANT_UNDO: lambda conn, params: _unwrap(c.assistant_undo()),
            p.M_ASSISTANT_MACRO_REVIEW: lambda conn, params: _unwrap(
                c.assistant_macro_review()),
            p.M_ASSISTANT_FORGET: lambda conn, params: _unwrap(
                c.assistant_forget(params.get("group"))),
            p.M_AGENTS_LIST: lambda conn, params: c.agents_list(),
            p.M_AGENTS_REPORT: lambda conn, params: _unwrap(c.agents_report(params)),
            p.M_AGENTS_LABEL: lambda conn, params: _unwrap(c.agents_label(
                params["vendor"], params["session_id"], params.get("text", ""))),
            p.M_AGENTS_FORGET: lambda conn, params: _unwrap(c.agents_forget(
                params["vendor"], params["session_id"])),
            p.M_AGENTS_FORGET_INACTIVE: lambda conn, params: _unwrap(c.agents_forget_inactive()),
            p.M_AGENTS_RAISE: lambda conn, params: _unwrap(c.agents_raise(
                params["vendor"], params["session_id"])),
            p.M_AGENTS_CLOUD_STATUS: lambda conn, params: c.agents_cloud_status(),
            p.M_AGENTS_CLOUD_CONNECT: lambda conn, params: _unwrap(c.agents_cloud_connect()),
            p.M_AGENTS_CLOUD_DISCONNECT: lambda conn, params: _unwrap(
                c.agents_cloud_disconnect()),
            p.M_AGENTS_CLOUD_JOIN_CODE: lambda conn, params: _unwrap(c.agents_cloud_join_code()),
            p.M_AGENTS_CLOUD_JOIN: lambda conn, params: _unwrap(c.agents_cloud_join(
                _str_param(params, "code", 1024), _opt_bool_param(params, "replace"))),
            p.M_AGENTS_CLOUD_LEAVE: lambda conn, params: _unwrap(c.agents_cloud_leave()),
            p.M_GLYPH_SCRIPT_SET: lambda conn, params: _unwrap(c.set_glyph_script(params["value"])),
            p.M_GLYPH_SCRIPT_GET: lambda conn, params: _unwrap(c.get_glyph_script()),
            p.M_GLYPH_PLACEMENT_SET: lambda conn, params: _unwrap(c.set_glyph_placement(params["value"])),
            p.M_GLYPH_PLACEMENT_GET: lambda conn, params: _unwrap(c.get_glyph_placement()),
            p.M_GLYPH_SIZE_SET: lambda conn, params: _unwrap(c.set_glyph_size(params["value"])),
            p.M_GLYPH_SIZE_GET: lambda conn, params: _unwrap(c.get_glyph_size()),
            p.M_REPLAY_ANIM: lambda conn, params: _unwrap(c.replay_startup_anim()),
            p.M_MOCK_KEYCAPS: lambda conn, params: _unwrap(c.mock_keycaps(params.get("modifier", 0))),
            p.M_CRASH_GET: lambda conn, params: _unwrap(c.get_crash_record(params.get("which", 0))),
            p.M_CRASH_CLEAR: lambda conn, params: _unwrap(c.clear_crash_record()),
            p.M_HW_IDS_GET: lambda conn, params: _unwrap(c.get_hw_ids()),
            p.M_RGB_MATRIX_GET: lambda conn, params: _unwrap(c.get_rgb_matrix()),
            p.M_RGB_MATRIX_SET: lambda conn, params: _unwrap(c.set_rgb_matrix(_rgb_params(params))),
            p.M_UPTIME_GET: lambda conn, params: _unwrap(c.get_uptime_ms()),
            p.M_INDICATE: lambda conn, params: _unwrap(c.indicate_device()),
            p.M_SWITCH_MATRIX_GET: lambda conn, params: _unwrap(c.get_switch_matrix()),
            p.M_REBOOT: lambda conn, params: _unwrap(c.reboot_keyboard()),
            p.M_BOOT_LOOP_START: lambda conn, params: _unwrap(
                c.start_boot_loop(params.get("rounds", c.BOOT_LOOP_DEFAULT_ROUNDS))),
            p.M_BOOT_LOOP_CANCEL: lambda conn, params: _unwrap(c.cancel_boot_loop()),
            p.M_UNICODE_MODE_REFRESH: lambda conn, params: _unwrap(c.refresh_unicode_mode()),
            p.M_DAYLIGHT_REFRESH: lambda conn, params: _unwrap(c.refresh_daylight_brightness()),
            p.M_OVERLAY_SEND: lambda conn, params: {"queued": c.send_overlay_data(
                with_underlays(params["files"], params.get("underlay", ())))},
            p.M_OVERLAY_ENABLE: lambda conn, params: _unwrap(c.enable_overlays()),
            p.M_OVERLAY_DISABLE: lambda conn, params: _unwrap(c.disable_overlays()),
            p.M_OVERLAY_RESET: lambda conn, params: _unwrap(c.reset_overlays()),
            p.M_KEYMAP_LAYER_COUNT: lambda conn, params: _unwrap(c.keymap_layer_count()),
            p.M_KEYMAP_LAYER_NAMES: lambda conn, params: _unwrap(c.keymap_layer_names()),
            p.M_KEYMAP_DEFAULT_LAYER: lambda conn, params: _unwrap(c.keymap_default_layer()),
            p.M_KEYMAP_BUFFER: lambda conn, params: _unwrap(c.keymap_buffer()),
            p.M_KEYMAP_SET: lambda conn, params: _unwrap(c.keymap_set(
                params["layer"], params["row"], params["col"], params["keycode"])),
            p.M_MACRO_LIST: lambda conn, params: _unwrap(c.macro_list()),
            p.M_MACRO_SET: lambda conn, params: _unwrap(c.macro_set(
                params["id"], text=params.get("text"), steps=params.get("steps"),
                label=params.get("label"), style=params.get("style"),
                icon=params.get("icon"))),
            p.M_MACRO_CLEAR: lambda conn, params: _unwrap(c.macro_clear(params["id"])),
            p.M_COMMANDS_EXECUTE: self._cmd_commands_execute,
            p.M_FW_VERSION: lambda conn, params: _unwrap(c.get_fw_version()),
            p.M_FW_FLASH: lambda conn, params: _unwrap(c.flash_firmware(
                params["path"], params.get("apply", False))),
            p.M_UPDATE_CHECK: lambda conn, params: _unwrap(c.check_update()),
            p.M_UPDATE_INSTALL: lambda conn, params: _unwrap(c.install_update()),
            p.M_RESET_DYNAMIC_KEYMAP: lambda conn, params: _unwrap(c.reset_dynamic_keymap()),
            p.M_OVERLAY_RESET_BUFFERS: lambda conn, params: _unwrap(c.reset_overlay_buffers()),
            p.M_OVERLAY_RESET_MAPPING: lambda conn, params: _unwrap(c.reset_overlay_mapping()),
            p.M_OVERLAY_RESET_USAGE: lambda conn, params: _unwrap(c.reset_overlay_usage()),
            p.M_OVERLAY_SET_ALL_USAGE: lambda conn, params: _unwrap(c.set_all_overlay_usage()),
            p.M_OVERLAY_MAPPING_SEND: lambda conn, params: _unwrap(c.send_overlay_mapping(params["mapping"])),
            p.M_ACTIVATE_BOOTLOADER: lambda conn, params: _unwrap(c.activate_bootloader()),
            p.M_SET_HANDEDNESS: lambda conn, params: _unwrap(c.set_handedness(params["master_is_left"])),
            p.M_SET_HANDEDNESS_BOARD: lambda conn, params: _unwrap(c.set_handedness(
                params["master_is_left"], _bool_param(params, "split_vbus"))),
            p.M_FW_APPLY_STAGED: lambda conn, params: _unwrap(c.apply_staged_firmware()),
            p.M_FONTPACK_FLASH: lambda conn, params: _unwrap(
                c.flash_fontpack_bundle(params["bundle"]) if "bundle" in params
                else c.flash_fontpack(params["path"], params.get("bundle_id", 0))),
            p.M_FONTPACK_STATUS: lambda conn, params: _unwrap(c.get_fontpack_status()),
            p.M_FONTPACK_SYNC: lambda conn, params: _unwrap(
                c.sync_fontpack(force=bool(params.get("force", False)))),
            p.M_FONTPACK_WIPE: lambda conn, params: _unwrap(c.wipe_fontpack()),
            p.M_FONTPACK_BUNDLES: lambda conn, params: _unwrap(c.fontpack_bundle_status()),
            p.M_EMOJIDICT_STATUS: lambda conn, params: _unwrap(c.emoji_search_status()),
            p.M_EMOJIDICT_CHOOSE: lambda conn, params: _unwrap(c.emoji_search_choose(
                dict_id=params.get("id"), path=params.get("path"),
                source=str(params.get("source", "control")))),
            p.M_DOOM_INSTALL: lambda conn, params: _unwrap(c.install_doomwad(params["path"])),
            p.M_DOOM_INSTALL_PACK: lambda conn, params: _unwrap(c.install_doompack(params["path"])),
            p.M_PAUSE_SET: self._cmd_pause_set,
            p.M_SET_NEWER_FW_POLICY: lambda conn, params: _unwrap(
                c.set_newer_firmware_policy(params["choice"])),
            p.M_MRU_SAVE: self._cmd_mru_save,
            p.M_SETTINGS_GET: lambda conn, params: c.settings_get(params["key"]),
            p.M_SETTINGS_LIST: lambda conn, params: c.settings_list(),
            p.M_SETTINGS_SET: lambda conn, params: _unwrap(c.settings_set(
                params["key"], params["value"],
                source=str(params.get("source") or "control socket"))),
            p.M_TELEMETRY_STATUS: lambda conn, params: c.telemetry_status(),
            p.M_TELEMETRY_PREVIEW: lambda conn, params: c.telemetry_preview(),
            p.M_TELEMETRY_SET: lambda conn, params: _unwrap(
                c.telemetry_set_enabled(params["enabled"])),
            p.M_TELEMETRY_SEND: lambda conn, params: _unwrap(c.telemetry_send_now()),
            p.M_WINDOW_REPORT: lambda conn, params: _unwrap(c.report_window(
                params["handle"], params["name"], params.get("title", ""),
                os=params.get("os"), url=params.get("url"),
                names=tuple(params.get("names") or ()),
                icon_key=params.get("icon_key"))),
            p.M_HOST_SHUTDOWN: self._cmd_host_shutdown,
            p.EVENTS_SUBSCRIBE: self._cmd_events_subscribe,
        }

    def _cmd_commands_execute(self, conn, params):
        self.core.execute_commands(params["lines"])
        return {"queued": True}

    def _cmd_pause_set(self, conn, params):
        self.core.set_paused(bool(params["paused"]))
        return {"paused": self.core.paused}

    def _cmd_mru_save(self, conn, params):
        self.core.save_mru()
        return {"queued": True}

    def _cmd_host_shutdown(self, conn, params):
        # Defer the actual teardown until _dispatch has written this reply.
        self._pending_shutdown = True
        return {"shutting_down": True}

    def _cmd_events_subscribe(self, conn, params):
        with self._lock:
            self._subscribed.add(conn)
        return {"subscribed": True}
