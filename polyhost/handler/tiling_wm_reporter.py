"""Focused window on Sway, Hyprland and niri, read over each compositor's IPC socket.

These Wayland compositors are not GNOME, so the GNOME Shell extension cannot answer,
and pywinctl sees only XWayland windows. Each compositor has its own socket:

- Sway: the i3 IPC protocol on ``$SWAYSOCK``, message ``GET_TREE``; the focused node
  has ``"focused": true``.
- Hyprland: ``j/activewindow`` on ``$XDG_RUNTIME_DIR/hypr/<signature>/.socket.sock``
  (``/tmp/hypr/<signature>/`` before Hyprland 0.40).
- niri: the JSON request ``"FocusedWindow"`` on ``$NIRI_SOCKET``.

i3 runs on X11, where pywinctl already reads the focused window, so it is only
detected here (:func:`detect`), for the window-manager shortcuts.

The app name is the process name from ``/proc/<pid>/comm``, the same value pywinctl
reports on X11 (``ps -o comm=``), so a mapping entry matches on every backend. A
window without a readable pid falls back to its ``app_id`` or class.
"""

import json
import logging
import os
import socket
import struct

_log = logging.getLogger(__name__)

# One query per window tick (250 ms). A compositor that does not answer in this time
# leaves the tick with no window instead of stalling the poll.
_TIMEOUT_S = 0.5
# Sway's GET_TREE reply grows with the number of windows: about 2 KB a window, so
# 1 MiB holds about 500. A larger reply is refused; decoding one takes about 60 ms
# on the window tick (maintainer's choice, 2026-12-19).
_MAX_REPLY = 1024 * 1024

_I3_MAGIC = b"i3-ipc"
_I3_GET_TREE = 4

_warned = set()


def _warn_once(key, msg, *args):
    if key not in _warned:
        _warned.add(key)
        _log.warning(msg, *args)


def detect(env=None):
    """The tiling window manager of this session: ``"sway"``, ``"hyprland"``,
    ``"niri"``, ``"i3"``, or None.

    Each compositor sets its IPC variable in the session it starts, so the variable is
    a better signal than ``XDG_CURRENT_DESKTOP``, which a display manager or a user
    can leave unset. i3 sets ``I3SOCK`` only for programs it starts, so its desktop
    name is checked too.
    """
    env = os.environ if env is None else env
    if env.get("SWAYSOCK"):
        return "sway"
    if env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    if env.get("NIRI_SOCKET"):
        return "niri"
    desktops = [d.strip().lower() for d in (env.get("XDG_CURRENT_DESKTOP") or "").split(":")]
    if env.get("I3SOCK") or "i3" in desktops:
        return "i3"
    return None


def has_backend(env=None):
    """True when :func:`getActiveWindow` can read this session's focused window."""
    return detect(env) in ("sway", "hyprland", "niri")


class TilingWin:
    """pywinctl-compatible handle for one focused window."""

    def __init__(self, handle, title, app_id, pid):
        self._handle = handle
        self.title = title or ""
        self._app_id = app_id or ""
        self._pid = pid if isinstance(pid, int) and pid > 0 else None

    def getHandle(self):
        return self._handle

    def getPID(self):
        return self._pid

    def getAppName(self):
        name = _process_name(self._pid)
        return name or self._app_id

    def __eq__(self, other):
        if other is None or not hasattr(other, "getHandle"):
            return False
        return self._handle == other.getHandle()

    def __hash__(self):
        return hash(self._handle)


def _process_name(pid):
    if not pid:
        return ""
    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def _connect(path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(_TIMEOUT_S)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        raise
    return sock


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(65536, n - len(buf)))
        if not chunk:
            raise ConnectionError("socket closed after %d of %d bytes" % (len(buf), n))
        buf += chunk
    return bytes(buf)


def _recv_all(sock, limit=_MAX_REPLY):
    buf = bytearray()
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > limit:
            raise ValueError("reply longer than %d bytes" % limit)


# ---- Sway (i3 IPC) ---------------------------------------------------------------

def _i3_request(path, msg_type, payload=b""):
    with _connect(path) as sock:
        sock.sendall(_I3_MAGIC + struct.pack("<II", len(payload), msg_type) + payload)
        header = _recv_exact(sock, len(_I3_MAGIC) + 8)
        if header[:len(_I3_MAGIC)] != _I3_MAGIC:
            raise ValueError("not an i3 IPC reply")
        length, reply_type = struct.unpack("<II", header[len(_I3_MAGIC):])
        if reply_type != msg_type:
            raise ValueError("reply type %d for request %d" % (reply_type, msg_type))
        if length > _MAX_REPLY:
            raise ValueError("reply length %d" % length)
        return json.loads(_recv_exact(sock, length))


def _focused_node(tree):
    """The node with ``"focused": true`` in a Sway/i3 tree, or None. Iterative, so a
    deep tree cannot exhaust the stack."""
    stack = [tree]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("focused"):
            return node
        stack.extend(node.get("nodes") or ())
        stack.extend(node.get("floating_nodes") or ())
    return None


def _sway_window(env):
    tree = _i3_request(env["SWAYSOCK"], _I3_GET_TREE)
    node = _focused_node(tree)
    if node is None or node.get("type") not in ("con", "floating_con"):
        return None     # a focused workspace or output: no window on it
    props = node.get("window_properties") or {}
    app = node.get("app_id") or props.get("class") or ""
    if not node.get("pid") and not app:
        return None     # an empty container: neither a process nor an app
    # Without a pid TilingWin falls back to the app id or class.
    return TilingWin(("sway", node.get("id")), node.get("name"), app, node.get("pid"))


# ---- Hyprland ----------------------------------------------------------------------

def _hyprland_socket(env):
    sig = env["HYPRLAND_INSTANCE_SIGNATURE"]
    runtime = env.get("XDG_RUNTIME_DIR")
    candidates = []
    if runtime:
        candidates.append(os.path.join(runtime, "hypr", sig, ".socket.sock"))
    candidates.append(os.path.join("/tmp", "hypr", sig, ".socket.sock"))
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


def _hyprland_window(env):
    with _connect(_hyprland_socket(env)) as sock:
        sock.sendall(b"j/activewindow")
        win = json.loads(_recv_all(sock) or b"{}")
    if not isinstance(win, dict) or not win.get("address"):
        return None  # `{}` when no window has focus
    app = win.get("class") or win.get("initialClass") or ""
    pid = win.get("pid")
    if not app and not (isinstance(pid, int) and pid > 0):
        return None
    # A pid of 0 or -1 becomes None in TilingWin, which then reports the class.
    return TilingWin(("hyprland", win.get("address")), win.get("title"), app, pid)


# ---- niri --------------------------------------------------------------------------

def _niri_window(env):
    with _connect(env["NIRI_SOCKET"]) as sock:
        sock.sendall(b'"FocusedWindow"\n')
        line = bytearray()
        while not line.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            line += chunk
            if len(line) > _MAX_REPLY:
                raise ValueError("reply longer than %d bytes" % _MAX_REPLY)
    reply = json.loads(bytes(line))
    if not isinstance(reply, dict) or "Ok" not in reply:
        raise ValueError("niri error reply")
    win = (reply["Ok"] or {}).get("FocusedWindow")
    if not isinstance(win, dict):
        return None  # null when no window has focus
    return TilingWin(("niri", win.get("id")), win.get("title"), win.get("app_id"), win.get("pid"))


_READERS = {"sway": _sway_window, "hyprland": _hyprland_window, "niri": _niri_window}


def getActiveWindow(env=None):
    """The focused window as a :class:`TilingWin`, or None when nothing is focused or
    the compositor cannot be read. Never raises into the window poll."""
    env = os.environ if env is None else env
    wm = detect(env)
    reader = _READERS.get(wm)
    if reader is None:
        return None
    try:
        return reader(env)
    except (OSError, ValueError, KeyError, TypeError, struct.error) as e:
        # The error text names a socket path or a protocol detail, never a title.
        _warn_once(wm, "%s: cannot read the focused window (%s); retrying every tick", wm, e)
        return None
