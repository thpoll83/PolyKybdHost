"""Client-side ``PolyCore`` stand-in backed by the control socket.

Mirrors the :class:`~polyhost.core.poly_core.PolyCore` API the Qt GUI uses,
as JSON-RPC requests over :mod:`polyhost.server.protocol`, and fans pushed
events to the same ``subscribe`` / ``emit`` seam. Lets ``python -m polyhost
--connect`` run the tray as a pure client of a core in another process.

Qt-free. **Two** sockets: ``_rpc`` for request/response and ``_evt`` for the
event subscription, so the event thread and calls never share a connection.

State (``connected`` / ``device_present`` / …) is cached from ``status.get``
and updated by ``status_changed`` events. Quitting closes the sockets and
leaves the daemon running.
"""
import threading

from polyhost.cli.polyctl import RpcError
from polyhost.server import protocol as p
from polyhost.util.conn_close import close_connection
from polyhost.util.observable import Observable


#: Seconds a call waits for the daemon's reply before raising RpcError. Without a
#: limit a stalled daemon froze the tray (the GUI thread holds the RPC lock). 10 s is
#: twice PolyCore.DEVICE_CALL_TIMEOUT. A timed-out call may still run on the daemon
#: (see RpcClient.call).
RPC_TIMEOUT_S = 10.0
#: Calls that do network work on the daemon with no device: the update check (requests
#: of 5 s each) and cloud relay calls (HTTP_TIMEOUT_S, 15 s: connect, join, disconnect,
#: forgetting a cloud agent). 20 s = relay bound + 5 s. ⚠️ Remove All Inactive deletes one
#: session per cloud agent and can exceed this with a dead relay; the daemon finishes it.
#: Add any new network-bound method here.
RPC_LONG_TIMEOUT_S = 20.0
LONG_RPC_METHODS = frozenset({p.M_UPDATE_CHECK, p.M_UPDATE_INSTALL,
                              p.M_AGENTS_CLOUD_CONNECT, p.M_AGENTS_CLOUD_JOIN,
                              p.M_AGENTS_CLOUD_DISCONNECT, p.M_AGENTS_FORGET,
                              p.M_AGENTS_FORGET_INACTIVE})
#: Storing or emptying a user language is up to five device calls (the slot is compared
#: before it is written) and one write: 5 * PolyCore.DEVICE_CALL_TIMEOUT +
#: PolyCore.USER_LANG_WRITE_TIMEOUT. A client that gave up earlier would report a failure
#: for a language the daemon still stores.
RPC_USER_LANG_TIMEOUT_S = 40.0
USER_LANG_RPC_METHODS = frozenset({p.M_ULANG_DEFINE, p.M_ULANG_CLEAR})


def _close_quietly(*conns):
    """Best-effort close of any non-None connections (partial-connect cleanup)."""
    for c in conns:
        if c is not None:
            close_connection(c)


class RemoteCore(Observable):
    """RPC-backed proxy for the GUI's ``self.core`` (see docs/headless-h4-plan.md)."""

    def __init__(self, rpc_client, event_client, log, address=None, authkey=None):
        Observable.__init__(self, log)
        self._rpc = rpc_client
        self._evt = event_client
        # Endpoint kept so a dropped request connection can be re-established
        # (the daemon may still be running — only this pipe died) and so the
        # background connector (deferred mode) can dial the daemon itself.
        self._address = address
        self._authkey = authkey
        self._rpc_lock = threading.Lock()      # GUI dialogs may call off-main-thread
        self._status = {}
        self._status_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

        if rpc_client is not None and event_client is not None:
            # Already-connected transport: seed state and start the event pump.
            self._attach()
        else:
            # Deferred (daemon-by-default): connect on a background thread so the
            # tray can appear immediately while a freshly-spawned daemon is still
            # importing its device stack and binding the control socket.
            self._thread = threading.Thread(
                target=self._connect_loop, name="remote-core-connect", daemon=True)
            self._thread.start()

    @classmethod
    def connect(cls, log, address=None, authkey=None):
        """Open the two control-socket connections and return a RemoteCore.

        Raises the same errors as :func:`polyhost.cli.polyctl.connect`
        (``RpcError`` on a version mismatch, ``OSError``/``EOFError`` when no
        host is serving the socket) so the caller can report cleanly."""
        from polyhost.cli import polyctl
        rpc = polyctl.connect(address, authkey)
        evt = polyctl.connect(address, authkey)
        return cls(rpc, evt, log, address=address, authkey=authkey)

    @classmethod
    def connect_deferred(cls, log, address=None, authkey=None):
        """Return a RemoteCore **immediately**, connecting on a background thread.

        The just-spawned daemon needs a moment to bind; the tray appears at once in
        a "Waiting for PolyKybd…" state and fills in when the daemon answers. Never
        raises: a booting daemon means a retry, a version mismatch shows as
        disconnected."""
        return cls(None, None, log, address=address, authkey=authkey)

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    def _attach(self):
        """Seed the status cache from a live connection and start the event pump.
        Called either synchronously (``connect``) or from the background
        connector once it dials through (``connect_deferred``)."""
        try:
            self._status = self._rpc.call(p.M_STATUS_GET) or {}
        except (RpcError, OSError, EOFError) as e:
            self.log.warning("RemoteCore: initial status.get failed: %s", e)
            self._status = {}
        self._evt.subscribe_events()
        self._thread = threading.Thread(
            target=self._pump, name="remote-core-events", daemon=True)
        self._thread.start()
        # Render whatever we just learned. In deferred mode the GUI has already
        # subscribed by now (the daemon was still booting on the first dial), so
        # this avoids waiting up to a full probe cycle for the first render; in
        # synchronous mode there are no observers yet and it's a harmless no-op.
        with self._status_lock:
            snapshot = dict(self._status)
        self.emit("status_changed", {**snapshot, "state_changed": True})

    def _connect_loop(self):
        """Background dialer for deferred mode: retry until the daemon answers,
        then attach. A version mismatch is terminal (retrying can't fix it)."""
        from polyhost.cli import polyctl
        delay, attempts = 0.1, 0
        while not self._stop.is_set():
            attempts += 1
            rpc = evt = None
            try:
                rpc = polyctl.connect(self._address, self._authkey)
                evt = polyctl.connect(self._address, self._authkey)
                self._rpc, self._evt = rpc, evt
                self._attach()   # may raise if the daemon drops mid-handshake
            except RpcError as e:
                # Version/protocol gate — the daemon is up but incompatible.
                # Retrying can't fix it, so report and stop.
                self._rpc = self._evt = None
                _close_quietly(rpc, evt)
                self.log.error("RemoteCore: the core rejected the connection: %s", e)
                self.emit("status_changed", {
                    "connected": False, "device_present": False, "state_changed": True,
                    "text": "Core running but incompatible (version mismatch).",
                    "icon": "sync_disabled.svg", "lang": None})
                return
            except (OSError, EOFError):
                # Daemon not up yet, or one of the two connects / the attach
                # handshake failed transiently — drop any half-open client and
                # retry rather than leaking it or proceeding in a partial state.
                self._rpc = self._evt = None
                _close_quietly(rpc, evt)
                if attempts == 1 or attempts % 20 == 0:
                    self.log.info("RemoteCore: waiting for the core daemon to come up…")
                if self._stop.wait(delay):
                    return
                delay = min(delay * 1.5, 2.0)
                continue
            self.log.info("RemoteCore: connected to the core daemon "
                          "(after %d attempt(s)).", attempts)
            return

    # ------------------------------------------------------------------
    # Observer plumbing (mirrors PolyCore)
    # ------------------------------------------------------------------

    # subscribe() / emit() come from Observable (polyhost/util/observable.py) —
    # the same seam PolyCore exposes, so PolyHost consumes either transparently.

    def _pump(self):
        """Drain server-pushed events on the dedicated connection, keep the
        status cache fresh, and re-emit to local observers. On EOF (daemon
        gone) synthesize a disconnect so the GUI greys out instead of hanging."""
        for name, payload in self._evt.events():
            if self._stop.is_set():
                return
            if name == "status_changed" and isinstance(payload, dict):
                with self._status_lock:
                    self._status.update(payload)
            elif name == "regional_mask" and isinstance(payload, dict):
                # Kept like a status field: the tray may subscribe after the event.
                with self._status_lock:
                    self._status["regional_mask"] = int(payload.get("mask") or 0)
            self.emit(name, payload)
        if not self._stop.is_set():
            with self._status_lock:
                self._status["connected"] = False
                self._status["device_present"] = False
            self.emit("status_changed", {
                "connected": False, "device_present": False, "state_changed": True,
                "text": "Lost connection to the PolyKybdHost core.",
                "icon": "sync_disabled.svg", "lang": None})

    # ------------------------------------------------------------------
    # Cached state (read from status events; writes update the local cache
    # only — the daemon is the source of truth and pushes status_changed)
    # ------------------------------------------------------------------

    def _get(self, key, default=None):
        with self._status_lock:
            return self._status.get(key, default)

    def status_snapshot(self):
        """The cached status (seeded from status.get, kept fresh by
        status_changed). Carries the device fields (name/fw_version/protocol/
        hw_version), so the client can render a descriptive status without an
        RPC per event. Every status_changed carries them too, so a firmware
        update reaches this cache without a client restart."""
        with self._status_lock:
            return dict(self._status)

    @property
    def connected(self):
        return bool(self._get("connected", False))

    @connected.setter
    def connected(self, value):
        with self._status_lock:
            self._status["connected"] = bool(value)

    @property
    def device_present(self):
        return bool(self._get("device_present", False))

    @device_present.setter
    def device_present(self, value):
        with self._status_lock:
            self._status["device_present"] = bool(value)

    @property
    def paused(self):
        return bool(self._get("paused", False))

    @property
    def safe_mode(self):
        """Newer-firmware restricted mode, cached from the daemon's status."""
        return bool(self._get("safe_mode", False))

    @property
    def last_applied_connected(self):
        return bool(self._get("connected", False))

    @last_applied_connected.setter
    def last_applied_connected(self, value):
        pass  # the daemon owns reconnect application

    @property
    def kb_sw_version(self):
        return self._get("fw_version")

    @property
    def mapping(self):
        # Window matching runs in the daemon; the client doesn't need the map.
        return {}

    # ------------------------------------------------------------------
    # RPC-backed command surface
    # ------------------------------------------------------------------

    def _reconnect_rpc(self):
        """Re-establish the request/response connection after a transport drop.

        Only the request pipe is rebuilt here — the event pump owns ``_evt`` and
        synthesizes its own disconnect on EOF. Returns True if a fresh
        connection was opened. Best-effort: a failure here just leaves the next
        call to fail the same way (the daemon may genuinely be gone)."""
        from polyhost.cli import polyctl
        try:
            self._rpc.close()
        except Exception:
            pass
        try:
            self._rpc = polyctl.connect(self._address, self._authkey)
            return True
        except (RpcError, OSError, EOFError) as e:
            self.log.warning("RemoteCore: RPC reconnect failed: %s", e)
            return False

    def _rpc_call(self, method, params=None):
        timeout = (RPC_USER_LANG_TIMEOUT_S if method in USER_LANG_RPC_METHODS
                   else RPC_LONG_TIMEOUT_S if method in LONG_RPC_METHODS else RPC_TIMEOUT_S)
        with self._rpc_lock:
            if self._rpc is None:
                # Deferred mode: the background connector hasn't dialed through
                # yet. Surface the normal degraded error so callers go through
                # their RpcError handling instead of hitting an AttributeError.
                raise RpcError(p.ERR_UNAVAILABLE, "the core daemon is still starting")
            try:
                return self._rpc.call(method, params, timeout=timeout)
            except (EOFError, OSError) as e:
                # The request pipe dropped (e.g. a Windows named-pipe break). The daemon may
                # have run the call, so do NOT retry (brightness, language, flash are not
                # idempotent). Rebuild the pipe and raise RpcError instead of a raw EOFError.
                self.log.warning("RemoteCore: RPC call %r lost connection: %s", method, e)
                self._reconnect_rpc()
                raise RpcError(p.ERR_UNAVAILABLE,
                               f"lost connection to the core ({e})")

    def _device(self, method, params=None):
        """RPC for a ``(ok, payload)``-contract device call: map RpcError back
        to the (False, msg) the GUI expects from the in-process PolyCore."""
        try:
            return True, self._rpc_call(method, params)
        except RpcError as e:
            return False, e.message

    # -- status / languages -------------------------------------------------
    def get_status(self):
        try:
            st = self._rpc_call(p.M_STATUS_GET) or {}
        except RpcError:
            return dict(self._status)
        with self._status_lock:
            self._status.update(st)
        return st

    def list_languages(self):
        try:
            return self._rpc_call(p.M_LANG_LIST) or []
        except RpcError:
            return []

    def set_language(self, lang):
        return self._device(p.M_LANG_SET, {"lang": lang})

    def layout_types_language(self, lang, typed, us=False):
        return self._device(p.M_LAYOUT_TYPES, {"lang": lang, "typed": bool(typed), "us": bool(us)})

    # -- brightness / idle --------------------------------------------------
    def set_brightness(self, value):
        return self._device(p.M_BRIGHTNESS_SET, {"value": value})

    def set_idle(self, idle):
        return self._device(p.M_IDLE_SET, {"idle": idle})

    def set_newer_firmware_policy(self, choice):
        return self._device(p.M_SET_NEWER_FW_POLICY, {"choice": choice})

    def set_idle_style(self, value):
        return self._device(p.M_IDLE_STYLE_SET, {"value": value})

    def get_idle_style(self):
        return self._device(p.M_IDLE_STYLE_GET)

    def set_idle_timeout(self, value):
        return self._device(p.M_IDLE_TIMEOUT_SET, {"value": value})

    def get_idle_timeout(self):
        """(ok, [preset, seconds]) — a LIST over the wire, since JSON has no tuple.
        Callers index it, so both shapes work; don't compare it to a tuple."""
        return self._device(p.M_IDLE_TIMEOUT_GET)

    def set_turn_off(self, value):
        return self._device(p.M_TURN_OFF_SET, {"value": value})

    def get_turn_off(self):
        """(ok, [preset, seconds]), a list over the wire like get_idle_timeout()."""
        return self._device(p.M_TURN_OFF_GET)

    def turn_off_now(self):
        return self._device(p.M_TURN_OFF_NOW)

    def get_regional_mask(self):
        return self._device(p.M_REGIONAL_GET)

    def set_regional_mask(self, mask):
        return self._device(p.M_REGIONAL_SET, {"mask": int(mask)})

    def refresh_regional_flags(self):
        return self._device(p.M_REGIONAL_APPLY)

    def set_tap_terms(self, tapping_term=None, flow_tap_term=None,
                      auto_shift=None, auto_shift_ms=None):
        return self._device(p.M_TAP_TERMS_SET, {"tapping_term": tapping_term,
                                                "flow_tap_term": flow_tap_term,
                                                "auto_shift": auto_shift,
                                                "auto_shift_ms": auto_shift_ms})

    def combos_get(self):
        return self._device(p.M_COMBOS_GET)

    def user_languages_get(self, with_keys=False, keys_of=None):
        params = {"with_keys": bool(with_keys)}
        if keys_of is not None:
            params["keys_of"] = list(keys_of)
        return self._device(p.M_ULANG_GET, params)

    # `expected` is sent only when the caller passes it: None says "the slot was empty".
    _OMITTED = object()

    def user_language_define(self, slot, tag, keys, override=False, expected=_OMITTED,
                             flag=None, direction=None):
        params = {"slot": slot, "tag": tag, "keys": keys, "override": bool(override)}
        if expected is not self._OMITTED:
            params["expected"] = expected
        if flag is not None:
            params["flag"] = flag
        if direction is not None:
            params["direction"] = direction
        return self._device(p.M_ULANG_DEFINE, params)

    def user_language_clear(self, slot, expected=_OMITTED):
        params = {"slot": slot}
        if expected is not self._OMITTED:
            params["expected"] = expected
        return self._device(p.M_ULANG_CLEAR, params)

    def combos_set(self, combos=None, tap_dances=None):
        return self._device(p.M_COMBOS_SET, {"combos": combos, "tap_dances": tap_dances})

    def get_tap_terms(self):
        return self._device(p.M_TAP_TERMS_GET)

    def key_attention(self, row, col, count=3, period_ms=4000):
        return self._device(p.M_KEY_ATTENTION, {"row": row, "col": col, "count": count,
                                                "period_ms": period_ms})

    def key_attention_cancel(self):
        return self._device(p.M_KEY_ATTENTION, {"cancel": True})

    def screen_effect(self, effect, seconds=60, spec=None):
        params = {"effect": effect, "seconds": seconds}
        if spec is not None:
            params["spec"] = spec
        return self._device(p.M_SCREEN_FX, params)

    def midi_guide(self, reset=False):
        return self._device(p.M_MIDI_GUIDE, {"reset": bool(reset)})

    def tutorials_list(self):
        return self._rpc_call(p.M_TUTORIALS_LIST) or {}

    def tutorial_state(self):
        return self._rpc_call(p.M_TUTORIAL_STATE)

    def tutorial_start(self, tutorial_id):
        return self._device(p.M_TUTORIAL_START, {"id": tutorial_id})

    def tutorial_action(self, action):
        return self._device(p.M_TUTORIAL_ACTION, {"action": action})

    def tutorial_get(self, tutorial_id):
        return self._device(p.M_TUTORIAL_GET, {"id": tutorial_id})

    def tutorial_save(self, text):
        return self._device(p.M_TUTORIAL_SAVE, {"yaml": text})

    def tutorial_delete(self, tutorial_id):
        return self._device(p.M_TUTORIAL_DELETE, {"id": tutorial_id})

    def agents_list(self):
        return self._rpc_call(p.M_AGENTS_LIST) or {}

    def agents_report(self, params):
        return self._device(p.M_AGENTS_REPORT, dict(params))

    def agents_label(self, vendor, session_id, text):
        return self._device(p.M_AGENTS_LABEL, {"vendor": vendor, "session_id": session_id,
                                               "text": text})

    def agents_raise(self, vendor, session_id):
        return self._device(p.M_AGENTS_RAISE, {"vendor": vendor, "session_id": session_id})

    def agents_forget(self, vendor, session_id):
        return self._device(p.M_AGENTS_FORGET, {"vendor": vendor, "session_id": session_id})

    def agents_forget_inactive(self):
        return self._device(p.M_AGENTS_FORGET_INACTIVE)

    def agents_cloud_status(self):
        return self._rpc_call(p.M_AGENTS_CLOUD_STATUS) or {}

    def agents_cloud_connect(self):
        return self._device(p.M_AGENTS_CLOUD_CONNECT)

    def agents_cloud_disconnect(self):
        return self._device(p.M_AGENTS_CLOUD_DISCONNECT)

    def agents_cloud_join_code(self):
        return self._device(p.M_AGENTS_CLOUD_JOIN_CODE)

    def agents_cloud_join(self, code, replace=False):
        return self._device(p.M_AGENTS_CLOUD_JOIN, {"code": code, "replace": bool(replace)})

    def agents_cloud_leave(self):
        return self._device(p.M_AGENTS_CLOUD_LEAVE)

    def refresh_unicode_mode(self):
        """Ask the daemon to re-detect + re-push the unicode input mode.

        Runs in the DAEMON, deliberately: it owns the device, and in daemon mode
        it sits on the same machine as the keyboard, so its WinCompose detection
        is the one that matters."""
        return self._device(p.M_UNICODE_MODE_REFRESH)

    def refresh_daylight_brightness(self):
        """Re-assert the daemon's automatic brightness (the way back from a
        manual preset — the firmware drops auto mode on any manual set)."""
        return self._device(p.M_DAYLIGHT_REFRESH)

    def set_glyph_script(self, value):
        return self._device(p.M_GLYPH_SCRIPT_SET, {"value": value})

    def get_glyph_script(self):
        return self._device(p.M_GLYPH_SCRIPT_GET)

    def set_glyph_placement(self, value):
        return self._device(p.M_GLYPH_PLACEMENT_SET, {"value": value})

    def get_glyph_placement(self):
        return self._device(p.M_GLYPH_PLACEMENT_GET)

    def set_glyph_size(self, value):
        return self._device(p.M_GLYPH_SIZE_SET, {"value": value})

    def get_glyph_size(self):
        return self._device(p.M_GLYPH_SIZE_GET)

    def replay_startup_anim(self):
        return self._device(p.M_REPLAY_ANIM)

    def mock_keycaps(self, modifier=0):
        return self._device(p.M_MOCK_KEYCAPS, {"modifier": int(modifier)})

    def get_crash_record(self, which=0):
        return self._device(p.M_CRASH_GET, {"which": which})

    def clear_crash_record(self):
        return self._device(p.M_CRASH_CLEAR)

    def get_hw_ids(self):
        return self._device(p.M_HW_IDS_GET)

    def get_rgb_matrix(self):
        return self._device(p.M_RGB_MATRIX_GET)

    def set_rgb_matrix(self, values):
        return self._device(p.M_RGB_MATRIX_SET, dict(values))

    def get_uptime_ms(self):
        return self._device(p.M_UPTIME_GET)

    def indicate_device(self):
        return self._device(p.M_INDICATE)

    def get_switch_matrix(self):
        return self._device(p.M_SWITCH_MATRIX_GET)

    # -- overlays -----------------------------------------------------------
    def send_overlay_data(self, files):
        # The core takes one name or a list; list("sublime") would be its letters.
        files = [files] if isinstance(files, str) else list(files)
        # An Underlay (handler/common) is a str subclass and arrives as a plain
        # name, so the marked names travel beside the list.
        params = {"files": [str(f) for f in files]}
        underlay = [str(f) for f in files if getattr(f, "underlay", False)]
        if underlay:
            params["underlay"] = underlay
        try:
            res = self._rpc_call(p.M_OVERLAY_SEND, params)
            return bool((res or {}).get("queued"))
        except RpcError:
            return False

    def enable_overlays(self):
        return self._device(p.M_OVERLAY_ENABLE)

    def disable_overlays(self):
        return self._device(p.M_OVERLAY_DISABLE)

    def reset_overlays(self):
        return self._device(p.M_OVERLAY_RESET)

    # -- keymap -------------------------------------------------------------
    def keymap_layer_count(self):
        return self._device(p.M_KEYMAP_LAYER_COUNT)

    def keymap_layer_names(self):
        return self._device(p.M_KEYMAP_LAYER_NAMES)

    def keymap_default_layer(self):
        return self._device(p.M_KEYMAP_DEFAULT_LAYER)

    def keymap_buffer(self):
        return self._device(p.M_KEYMAP_BUFFER)

    def keymap_set(self, layer, row, col, keycode):
        return self._device(p.M_KEYMAP_SET, {
            "layer": layer, "row": row, "col": col, "keycode": keycode})

    # Macros go over RPC like everything else the layout editor drives, so the Macros
    # tab works in client mode -- which is the DEFAULT under daemon-by-default, so a
    # device-coupled surface that only worked in-process would be unreachable out of
    # the box.
    def macro_list(self):
        return self._device(p.M_MACRO_LIST)

    def macro_set(self, macro_id, *, text=None, steps=None, label=None,
                  style=None, icon=None):
        # None means "leave it alone" all the way down -- PolyCore reads the current
        # look and carries the omitted fields forward, so a caption edit cannot reset
        # the style. Passing them through unfiltered is what preserves that.
        return self._device(p.M_MACRO_SET, {
            "id": macro_id, "text": text, "steps": steps, "label": label,
            "style": style, "icon": icon,
        })

    def macro_clear(self, macro_id):
        return self._device(p.M_MACRO_CLEAR, {"id": macro_id})

    # The tray's "Made by AI assistants" dialog.
    def assistant_macro_review(self):
        return self._device(p.M_ASSISTANT_MACRO_REVIEW)

    def assistant_changes(self):
        return self._device(p.M_ASSISTANT_CHANGES)

    def assistant_forget(self, group=None):
        return self._device(p.M_ASSISTANT_FORGET, {"group": group})

    # The user's overlay sets: the tray's list page works in client mode too.
    def user_overlay_list(self):
        return self._device(p.M_USER_OVERLAY_LIST)

    def user_overlay_clear(self, app, key=None, mods=None):
        return self._device(p.M_USER_OVERLAY_CLEAR, {"app": app, "key": key, "mods": mods})

    # -- commands / firmware / update --------------------------------------
    def execute_commands(self, lines):
        try:
            self._rpc_call(p.M_COMMANDS_EXECUTE, {"lines": list(lines)})
            return True
        except RpcError:
            return False

    def get_fw_version(self):
        """Mirror of PolyCore.get_fw_version — a LIVE query, so it can fail.

        The fallback is the cached GET_ID string, and it is labelled as such: the
        point of asking is to learn what is running right now, and silently
        substituting a cache for that is what made the pre-flash version look
        authoritative once (field, 2026-08-05)."""
        try:
            return True, self._rpc_call(p.M_FW_VERSION)
        except RpcError as e:
            return False, (f"{e} (last known from the connect handshake: "
                           f"{self.kb_sw_version or 'unknown'})")

    def flash_firmware(self, path, apply=False):
        return self._device(p.M_FW_FLASH, {"path": path, "apply": bool(apply)})

    def check_update(self):
        return self._device(p.M_UPDATE_CHECK)

    def install_update(self):
        return self._device(p.M_UPDATE_INSTALL)

    # -- advanced device commands ("All PolyKybd Commands" submenu) ---------
    def reset_dynamic_keymap(self):
        return self._device(p.M_RESET_DYNAMIC_KEYMAP)

    def reset_overlay_buffers(self):
        return self._device(p.M_OVERLAY_RESET_BUFFERS)

    def reset_overlay_mapping(self):
        return self._device(p.M_OVERLAY_RESET_MAPPING)

    def reset_overlay_usage(self):
        return self._device(p.M_OVERLAY_RESET_USAGE)

    def set_all_overlay_usage(self):
        return self._device(p.M_OVERLAY_SET_ALL_USAGE)

    def send_overlay_mapping(self, mapping):
        return self._device(p.M_OVERLAY_MAPPING_SEND, {"mapping": dict(mapping)})

    def activate_bootloader(self):
        return self._device(p.M_ACTIVATE_BOOTLOADER)

    BOOT_LOOP_DEFAULT_ROUNDS = 50
    BOOT_LOOP_MAX_ROUNDS = 9999   # the daemon enforces it; the GUI only offers it

    def reboot_keyboard(self):
        return self._device(p.M_REBOOT)

    def start_boot_loop(self, rounds=BOOT_LOOP_DEFAULT_ROUNDS):
        return self._device(p.M_BOOT_LOOP_START, {"rounds": int(rounds)})

    def cancel_boot_loop(self):
        return self._device(p.M_BOOT_LOOP_CANCEL)

    def set_handedness(self, master_is_left, split_vbus=None):
        if split_vbus is None:
            return self._device(p.M_SET_HANDEDNESS, {"master_is_left": bool(master_is_left)})
        return self._device(p.M_SET_HANDEDNESS_BOARD, {"master_is_left": bool(master_is_left),
                                                       "split_vbus": bool(split_vbus)})

    def apply_staged_firmware(self):
        return self._device(p.M_FW_APPLY_STAGED)

    def sync_fontpack(self, force=False):
        return self._device(p.M_FONTPACK_SYNC, {"force": bool(force)})

    def wipe_fontpack(self):
        return self._device(p.M_FONTPACK_WIPE)

    def fontpack_bundle_status(self):
        """Per-bundle device-vs-shipped versions. No device I/O on the daemon
        side either (it compares the cached GET_ID block against the shipped
        manifest), so this is cheap enough for a menu's aboutToShow."""
        return self._device(p.M_FONTPACK_BUNDLES)

    def emoji_search_status(self):
        """The emoji search dictionaries (selected, on the keyboard, shipped).
        No device I/O on the daemon side: it reads the cached GET_ID block."""
        return self._device(p.M_EMOJIDICT_STATUS)

    def emoji_search_choose(self, dict_id=None, path=None, source="gui"):
        params = {"source": source}
        if dict_id is not None:
            params["id"] = dict_id
        if path is not None:
            params["path"] = path
        return self._device(p.M_EMOJIDICT_CHOOSE, params)

    # -- lifecycle / settings ----------------------------------------------
    def set_paused(self, paused):
        try:
            res = self._rpc_call(p.M_PAUSE_SET, {"paused": bool(paused)})
            with self._status_lock:
                self._status["paused"] = bool((res or {}).get("paused", paused))
        except RpcError as e:
            self.log.warning("RemoteCore: pause.set failed: %s", e)

    def save_mru(self):
        try:
            self._rpc_call(p.M_MRU_SAVE)
        except RpcError as e:
            self.log.warning("RemoteCore: mru.save failed: %s", e)

    def settings_get(self, key):
        try:
            return self._rpc_call(p.M_SETTINGS_GET, {"key": key})
        except RpcError:
            return None

    def settings_list(self):
        try:
            return self._rpc_call(p.M_SETTINGS_LIST) or {}
        except RpcError:
            return {}

    def settings_set(self, key, value, source="tray (client mode)"):
        return self._device(p.M_SETTINGS_SET, {"key": key, "value": value,
                                               "source": source})

    # -- telemetry (the daemon owns the reporter; the client only asks) -----
    def telemetry_status(self):
        try:
            return self._rpc_call(p.M_TELEMETRY_STATUS) or {}
        except RpcError:
            return {}

    def telemetry_preview(self):
        try:
            return self._rpc_call(p.M_TELEMETRY_PREVIEW) or {}
        except RpcError:
            return {}

    def telemetry_set_enabled(self, enabled):
        return self._device(p.M_TELEMETRY_SET, {"enabled": bool(enabled)})

    def telemetry_send_now(self):
        return self._device(p.M_TELEMETRY_SEND, {})

    # -- no-ops / client-local ---------------------------------------------
    def tick_window_tracking(self, *args, **kwargs):
        # The daemon polls the active window where the display is; the client
        # never ticks. (H4b/H4c wire window reporting for remote displays.)
        return None

    def shutdown(self):
        """Close the client sockets; leave the daemon running (it owns the
        device). Quitting the GUI must NOT shut the core down."""
        self._stop.set()
        # Shut down, not only close: the event thread is blocked reading _evt,
        # and close() alone does not wake it (polyhost/util/conn_close.py).
        for c in (self._evt, self._rpc):
            if c is not None:
                close_connection(c)

    def request_host_shutdown(self):
        """Explicitly ask the daemon to exit (distinct from closing the client)."""
        try:
            return self._rpc_call(p.M_HOST_SHUTDOWN)
        except RpcError as e:
            return {"error": e.message}
