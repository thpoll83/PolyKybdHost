"""Dedicated network listener for active-window reports.

Replaces the **unauthenticated** plaintext TCP relay (port 50162,
``polyhost/handler/remote_window.py``) with a control-protocol listener that
is **authenticated** (HMAC authkey) and **version-gated** (``hello``), whose
registry holds exactly ``window.report``, plus ``agents.report`` when the
host injects ``on_agents_report`` (only with ``agents_enabled`` and
``agents_remote_enabled``; security audit HOST-6). Everything else is refused.

Security boundary: this server holds **no PolyCore reference**, only an
injected ``on_report(handle, name, title)`` callback, so it cannot reach any
device control. ``agents.report`` adds only a bounded write to the agent
registry (``services/agents/remote.sanitize_report``). Device control stays
on the local-only endpoint of :class:`polyhost.server.control_server.ControlServer`.

Listener plumbing is shared via
:class:`polyhost.server.mpc_listener.MpcListenerServer`; only
:meth:`dispatch` is local.

Transport: stdlib ``multiprocessing.connection`` over ``AF_INET``. Its HMAC
challenge is not strong crypto, but suits a LAN window-title feed. **Opt-in**
(off by default: it opens a network port).
"""
import base64
import binascii

from polyhost.server import protocol as p
from polyhost.server.mpc_listener import MpcListenerServer
from polyhost.services import shortcut_relay

# ⚠️ DERIVED from what a shrunk icon can be. The sender bounds
# the RASTER at icon_binarise.TRANSPORT_MAX_PX, so the ceiling is an
# incompressible 160x160 RGBA PNG: ~102.7 KB, ~136916 base64 chars. 192 KB
# leaves ~40% headroom while staying bounded on the one network method.
MAX_ICON_B64 = 192 * 1024
# The OS offers one display name on Linux and at most a handful on Windows.
MAX_NAMES = 8


class WindowReportServer(MpcListenerServer):
    """Serve ``window.report`` (plus ``agents.report`` when ``on_agents_report``
    is given) over an authenticated AF_INET socket."""

    def __init__(self, on_report, host_version, log, *,
                 bind_host="0.0.0.0", port=None, authkey=None, on_agents_report=None):
        """``on_agents_report(params)``: optional second sink, for agents on the
        forwarder's machine (services/agents/remote.py). Like ``on_report`` it is an
        injected callback, never a PolyCore: the endpoint still reaches nothing
        that controls the keyboard. Without it the method is not served."""
        self._on_report = on_report
        self._on_agents_report = on_agents_report
        port = port if port is not None else p.WINDOW_REPORT_PORT
        super().__init__(
            address=(bind_host, port),
            family="AF_INET",
            authkey=(authkey if authkey is not None
                     else p.load_or_create_authkey(p.window_report_authkey_path())),
            host_version=host_version,
            log=log,
            thread_prefix="winreport")
        self.port = port

    def wake_address(self):
        """Dial loopback rather than the bound host: this server binds a
        wildcard (``0.0.0.0``) by design, and a wildcard is bindable but not
        connectable — ``stop()`` would never wake ``accept()``."""
        host = self.address[0]
        if host in ("", "0.0.0.0"):
            return ("127.0.0.1", self.port)
        return self.address

    def _served_methods(self):
        return [p.M_WINDOW_REPORT] + ([p.M_AGENTS_REPORT]
                                      if self._on_agents_report is not None else [])

    def start(self):
        super().start()
        self.log.info(
            "Window-report network listener on %s:%d (auth-gated, only %s)",
            self.address[0], self.port,
            ", ".join(f"'{m}'" for m in self._served_methods()))

    def dispatch(self, conn, req_id, method, params):
        if method == p.M_AGENTS_REPORT and self._on_agents_report is not None:
            # Bounded by the sink (remote.sanitize_report) before anything is stored.
            ok, payload = self._on_agents_report(params if isinstance(params, dict) else {})
            if not ok:
                return p.make_error(req_id, p.ERR_INVALID_PARAMS, str(payload))
            return p.make_response(req_id, {"ok": True})
        if method != p.M_WINDOW_REPORT:
            # The entire security model rests on nothing else being reachable.
            return p.make_error(
                req_id, p.ERR_METHOD_NOT_FOUND,
                "only " + ", ".join(f"'{m}'" for m in self._served_methods())
                + " served on the network endpoint")
        if not isinstance(params, dict):
            # A frame's params can be any JSON value. Without this check a list
            # or a number reached params.get() and was answered as an internal
            # error, with a traceback in the log, for a malformed frame.
            return p.make_error(req_id, p.ERR_INVALID_PARAMS, "params must be an object")
        try:
            icon = self._decode_icon(params.get("icon"))
        except ValueError as err:
            return p.make_error(req_id, p.ERR_INVALID_PARAMS, str(err))
        names = params.get("names") or ()
        if not isinstance(names, (list, tuple)):
            return p.make_error(req_id, p.ERR_INVALID_PARAMS, "names must be a list")
        # ⚠️ NOT refused on a shape error, unlike `names`: shortcuts travel in the
        # MAIN report frame, and a malformed list must cost only decoration, never the
        # window report. `decode` is total (drops junk, clamps count and label length,
        # answers () for unreadable input) and bounded, as the only nested parse on
        # this endpoint.
        shortcuts = shortcut_relay.decode(params.get("shortcuts")) \
            if "shortcuts" in params else None
        # `machine` only when the forwarder names one (agent keys, services/agents/
        # remote.py): an older forwarder sends none, and the sink's signature
        # without it stays valid.
        extra = {"machine": str(params["machine"])[:64]} if params.get("machine") else {}
        ret = self._on_report(params["handle"], params["name"],
                              params.get("title", ""), os=params.get("os"),
                              url=params.get("url"),
                              names=tuple(str(n) for n in names[:MAX_NAMES]),
                              icon_key=params.get("icon_key"), icon=icon,
                              shortcuts=shortcuts, **extra)
        # report_window returns the (ok, payload) contract; surface failure.
        if isinstance(ret, tuple) and len(ret) == 2:
            if not ret[0]:
                return p.make_error(req_id, p.ERR_DEVICE, str(ret[1]))
            # ⚠️ Unwrap, or `want_icon` cannot reach the forwarder: the real
            # sink is PolyCore.report_window, which answers a TUPLE, so a
            # dict-only merge here silently discarded every field the payload
            # carried while still replying ok. The feature then looks dead
            # rather than broken.
            ret = ret[1]
        result = {"ok": True}
        # The sink may ask for something back -- today only `want_icon`. Merging
        # rather than replacing keeps `ok` unconditional, so an older forwarder
        # reading only that field is unaffected.
        if isinstance(ret, dict):
            result.update(ret)
        return p.make_response(req_id, result)

    @staticmethod
    def _decode_icon(value):
        """The forwarder's icon bytes, or None. Raises ValueError on junk.

        ⚠️ Bounded (MAX_ICON_B64): this is the network endpoint's only
        attacker-shaped input, and an unbounded blob would be a memory lever against
        the process that owns the HID device.
        """
        if not value:
            return None
        if not isinstance(value, str):
            raise ValueError("icon must be base64 text")
        if len(value) > MAX_ICON_B64:
            raise ValueError("icon too large (%d > %d base64 chars)"
                             % (len(value), MAX_ICON_B64))
        try:
            return base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error) as err:
            raise ValueError("icon is not valid base64: %s" % err) from err
