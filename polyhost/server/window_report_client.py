"""Network client for the window-report endpoint.

stdlib-only and Qt-free: the forwarder pushes the active window to a remote
daemon's :class:`WindowReportServer` over an authenticated, version-gated
connection. The connect has a socket timeout (the forwarder polls on the Qt
main thread) and the reply wait uses ``conn.poll``.
"""
import base64
import socket

from multiprocessing.connection import Connection, answer_challenge, deliver_challenge

from polyhost.server import protocol as p


class WindowReportError(Exception):
    """A failed handshake, RPC error, or timeout talking to the endpoint."""


class WindowReportClient:
    def __init__(self, conn, timeout=3.0):
        self._conn = conn
        self._timeout = timeout
        self._next_id = 1
        self._verify_hello()

    def _verify_hello(self):
        if not self._conn.poll(self._timeout):
            raise WindowReportError("timed out waiting for server hello")
        msg = p.recv_message(self._conn)
        if msg.get("method") != p.HELLO:
            raise WindowReportError("server did not send a hello handshake")
        ok, why = p.check_hello(msg.get("params") or {})
        if not ok:
            raise WindowReportError(why)

    def report(self, handle, name, title, os=None, url=None,
               names=None, icon_key=None, icon=None, shortcuts=None, machine=None):
        """Send one window report; raise WindowReportError on failure/timeout.

        ``machine`` names this computer, so the reply can raise one of its agents
        (services/agents/remote.py). ``os`` is an OsType int. Both omitted when None.

        ``names`` / ``icon_key`` / ``icon``: the forwarder's LOCAL answer to "what
        app is this?" (OS display names, a stable icon identity, and the icon bytes
        only when the receiver asked). ⚠️ Only resolvable here: the `.desktop` entry,
        PE resources and pid are on this machine.

        ``shortcuts``: ``[mods, hid, label]`` triples from this machine's
        accessibility tree (see `services.shortcut_relay`).

        Returns the result dict; ``want_icon`` / ``want_shortcuts`` say whether to
        attach ``icon`` / ``shortcuts`` next time."""
        req_id = self._next_id
        self._next_id += 1
        # A window without a title is None in pywinctl; str() would send the
        # text "None", which the matcher then tests a `title:` regex against.
        params = {"handle": str(handle), "name": str(name),
                  "title": "" if title is None else str(title)}
        if os is not None:
            params["os"] = int(os)
        # Optional in both directions: an older daemon ignores unknown params,
        # and a newer one reads None when an older forwarder omits it.
        if url is not None:
            params["url"] = str(url)
        # Same optional-in-both-directions contract as `url` above. ⚠️ `icon` is
        # base64 TEXT, not raw bytes: this frame is JSON, and it is sent only on
        # the report after the receiver answered `want_icon`, so the per-focus
        # path stays text-only and small.
        if names:
            params["names"] = [str(n) for n in names]
        if icon_key is not None:
            params["icon_key"] = str(icon_key)
        if icon:
            params["icon"] = base64.b64encode(icon).decode("ascii")
        # ⚠️ `is not None`, not truthiness: an EMPTY list is a real answer ("this
        # app exposes no accelerators") and the one that stops the receiver
        # asking on every report. Dropping it would re-ask forever.
        if shortcuts is not None:
            params["shortcuts"] = [[int(m), int(k), str(t)]
                                   for m, k, t in shortcuts]
        if machine:
            params["machine"] = str(machine)
        return self.call(p.M_WINDOW_REPORT, params, req_id=req_id)

    def call(self, method, params, req_id=None):
        """One request on this connection; the result, or WindowReportError.
        The endpoint serves only window.report and agents.report."""
        if req_id is None:
            req_id = self._next_id
            self._next_id += 1
        p.send_message(self._conn, p.make_request(req_id, method, params))
        while True:
            if not self._conn.poll(self._timeout):
                raise WindowReportError("timed out waiting for window.report reply")
            msg = p.recv_message(self._conn)
            if msg.get("id") != req_id:
                continue  # stray frame — skip
            if "error" in msg:
                err = msg["error"] or {}
                raise WindowReportError(err.get("message", "unknown error"))
            return msg.get("result")

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass


class WindowReportSession:
    """A reconnecting window-report connection whose target may move.

    The forwarder re-resolves its target for every report (``--host-file`` may be
    rewritten mid-session), and a connection to the previous host keeps
    accepting reports, so the connected host is remembered and a change
    reconnects on the next report.

    A failed report closes the connection, so the next one reconnects.
    """

    def __init__(self, port=None, authkey=None, timeout=3.0, connect_fn=None):
        self._port = port
        self._authkey = authkey
        self._timeout = timeout
        self._connect = connect_fn if connect_fn is not None else connect
        self._client = None
        self._host = None
        self.connections = 0   # incremented on every new connection

    @property
    def host(self):
        """The host the open connection points at, or None when not connected."""
        return self._host

    def report(self, host, handle, name, title, os=None, url=None,
               names=None, icon_key=None, icon=None, shortcuts=None, machine=None):
        """Send one report to ``host``, (re)connecting as needed.

        Raises whatever the connect or the report raised, having closed the
        connection first — the caller logs it and the next call reconnects.
        """
        if self._client is not None and host != self._host:
            self.close()
        try:
            if self._client is None:
                self._client = self._connect(
                    host, self._port, self._authkey, self._timeout)
                self._host = host
                self.connections += 1
            return self._client.report(handle, name, title, os=os, url=url,
                                       names=names, icon_key=icon_key, icon=icon,
                                       shortcuts=shortcuts,
                                       **({"machine": machine} if machine else {}))
        except Exception:
            self.close()
            raise

    def close(self):
        """Drop any open connection. Idempotent; never raises."""
        client, self._client, self._host = self._client, None, None
        if client is not None:
            client.close()


def connect(host, port=None, authkey=None, timeout=3.0):
    """Open an authenticated window-report connection to ``host``.

    Mirrors ``multiprocessing.connection.Client`` for AF_INET (connect →
    HMAC challenge/response) but with a bounded connect timeout, so the
    forwarder never blocks indefinitely on an unreachable host."""
    if port is None:
        port = p.WINDOW_REPORT_PORT
    if authkey is None:
        authkey = p.load_or_create_authkey(p.window_report_authkey_path())

    s = socket.create_connection((host, port), timeout=timeout)
    try:
        s.setblocking(True)
        conn = Connection(s.detach())
    except Exception:
        s.close()
        raise
    try:
        # Client side of the multiprocessing auth handshake (answer, then
        # deliver) — same order Client() uses internally.
        answer_challenge(conn, authkey)
        deliver_challenge(conn, authkey)
    except Exception:
        conn.close()
        raise
    return WindowReportClient(conn, timeout=timeout)
