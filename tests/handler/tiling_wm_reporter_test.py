"""handler/tiling_wm_reporter: the focused window on Sway, Hyprland and niri.

A fake socket stands in for each compositor and speaks its protocol, so the request
bytes and the reply parsing are both checked. It is patched in at ``_connect``, so the
tests need no Unix socket and run on every platform the host CI uses.
"""
import json
import os
import struct
import unittest
import unittest.mock as mock

from polyhost.handler import tiling_wm_reporter as twr


class _FakeSock:
    """Records what is sent; answers ``reply(sent)`` in small chunks, then EOF."""

    def __init__(self, reply, chunk=7):
        self._reply = reply
        self._chunk = chunk
        self.sent = b""
        self._out = None

    def sendall(self, data):
        self.sent += data

    def recv(self, n):
        if self._out is None:
            self._out = self._reply(self.sent) or b""
        part, self._out = self._out[:min(n, self._chunk)], self._out[min(n, self._chunk):]
        return part

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _serve(reply):
    """Patch ``_connect`` with one fake socket; returns (patcher, sock, paths)."""
    sock = _FakeSock(reply)
    paths = []

    def connect(path):
        paths.append(path)
        return sock
    return mock.patch.object(twr, "_connect", connect), sock, paths


def _i3_reply(obj, msg_type=4):
    body = json.dumps(obj).encode()
    return b"i3-ipc" + struct.pack("<II", len(body), msg_type) + body


SWAY_TREE = {
    "id": 1, "type": "root", "focused": False,
    "nodes": [{
        "id": 2, "type": "output", "focused": False,
        "nodes": [{
            "id": 3, "type": "workspace", "focused": False,
            "nodes": [
                {"id": 10, "type": "con", "focused": False, "name": "other", "pid": 111,
                 "app_id": "foot", "nodes": []},
                {"id": 11, "type": "con", "focused": False, "nodes": [],
                 "floating_nodes": []},
            ],
            "floating_nodes": [
                {"id": 12, "type": "floating_con", "focused": True, "name": "main.c - Code",
                 "pid": 4242, "app_id": None,
                 "window_properties": {"class": "Code"}, "nodes": []},
            ],
        }],
    }],
}


class DetectTest(unittest.TestCase):
    def test_each_compositor_by_its_socket_variable(self):
        self.assertEqual(twr.detect({"SWAYSOCK": "/x"}), "sway")
        self.assertEqual(twr.detect({"HYPRLAND_INSTANCE_SIGNATURE": "abc"}), "hyprland")
        self.assertEqual(twr.detect({"NIRI_SOCKET": "/x"}), "niri")
        self.assertEqual(twr.detect({"I3SOCK": "/x"}), "i3")

    def test_i3_by_its_desktop_name(self):
        self.assertEqual(twr.detect({"XDG_CURRENT_DESKTOP": "i3"}), "i3")
        self.assertEqual(twr.detect({"XDG_CURRENT_DESKTOP": "X-Generic:i3"}), "i3")

    def test_other_desktops_are_not_tiling(self):
        for desktop in ("GNOME", "KDE", "XFCE", "ubuntu:GNOME", ""):
            self.assertIsNone(twr.detect({"XDG_CURRENT_DESKTOP": desktop}), desktop)
        self.assertIsNone(twr.detect({}))

    def test_only_the_wayland_compositors_have_a_backend(self):
        self.assertTrue(twr.has_backend({"SWAYSOCK": "/x"}))
        self.assertTrue(twr.has_backend({"NIRI_SOCKET": "/x"}))
        self.assertTrue(twr.has_backend({"HYPRLAND_INSTANCE_SIGNATURE": "s"}))
        self.assertFalse(twr.has_backend({"I3SOCK": "/x"}))  # X11: pywinctl reads it
        self.assertFalse(twr.has_backend({}))


class _Base(unittest.TestCase):
    def setUp(self):
        twr._warned.clear()
        name = mock.patch.object(twr, "_process_name", lambda pid: "proc%d" % pid if pid else "")
        name.start()
        self.addCleanup(name.stop)

    def read(self, env, reply):
        patch, sock, paths = _serve(reply)
        with patch, self.assertNoLogs(twr._log, "WARNING"):
            win = twr.getActiveWindow(env)
        return win, sock, paths

    def read_failing(self, env, reply):
        patch, sock, paths = _serve(reply)
        with patch, self.assertLogs(twr._log, "WARNING"):
            win = twr.getActiveWindow(env)
        return win, sock


class SwayTest(_Base):
    def test_the_focused_floating_window(self):
        win, sock, paths = self.read({"SWAYSOCK": "/run/sway.sock"}, lambda sent: _i3_reply(SWAY_TREE))
        self.assertEqual(paths, ["/run/sway.sock"])
        self.assertEqual(sock.sent, b"i3-ipc" + struct.pack("<II", 0, 4))
        self.assertEqual(win.title, "main.c - Code")
        self.assertEqual(win.getPID(), 4242)
        self.assertEqual(win.getHandle(), ("sway", 12))
        self.assertEqual(win.getAppName(), "proc4242")  # the process name, not the class

    def test_app_id_when_the_process_name_is_unreadable(self):
        tree = {"id": 1, "type": "con", "focused": True, "name": "t", "pid": 9,
                "app_id": "foot", "nodes": []}
        with mock.patch.object(twr, "_process_name", lambda pid: ""):
            win, _, _ = self.read({"SWAYSOCK": "/s"}, lambda sent: _i3_reply(tree))
            self.assertEqual(win.getAppName(), "foot")

    def test_a_window_without_a_pid_reports_its_app_id(self):
        tree = {"id": 3, "type": "con", "focused": True, "name": "t", "pid": 0,
                "app_id": "foot", "nodes": []}
        win, _, _ = self.read({"SWAYSOCK": "/s"}, lambda sent: _i3_reply(tree))
        self.assertIsNone(win.getPID())
        self.assertEqual(win.getAppName(), "foot")

    def test_a_container_with_neither_pid_nor_app_is_no_window(self):
        tree = {"id": 3, "type": "con", "focused": True, "name": "", "nodes": []}
        win, _, _ = self.read({"SWAYSOCK": "/s"}, lambda sent: _i3_reply(tree))
        self.assertIsNone(win)

    def test_a_focused_empty_workspace_is_no_window(self):
        tree = {"id": 1, "type": "workspace", "focused": True, "nodes": []}
        win, _, _ = self.read({"SWAYSOCK": "/s"}, lambda sent: _i3_reply(tree))
        self.assertIsNone(win)

    def test_a_wrong_reply_type_is_no_window(self):
        win, _ = self.read_failing({"SWAYSOCK": "/s"}, lambda sent: _i3_reply(SWAY_TREE, msg_type=1))
        self.assertIsNone(win)

    def test_an_oversized_length_is_refused(self):
        bad = b"i3-ipc" + struct.pack("<II", twr._MAX_REPLY + 1, 4)
        win, _ = self.read_failing({"SWAYSOCK": "/s"}, lambda sent: bad)
        self.assertIsNone(win)

    def test_a_reply_cut_short_is_no_window(self):
        win, _ = self.read_failing({"SWAYSOCK": "/s"}, lambda sent: _i3_reply(SWAY_TREE)[:40])
        self.assertIsNone(win)

    def test_a_missing_socket_warns_once(self):
        def refuse(path):
            raise FileNotFoundError(path)
        with mock.patch.object(twr, "_connect", refuse), self.assertLogs(twr._log, "WARNING") as logs:
            self.assertIsNone(twr.getActiveWindow({"SWAYSOCK": "/absent"}))
            self.assertIsNone(twr.getActiveWindow({"SWAYSOCK": "/absent"}))
        self.assertEqual(len(logs.records), 1)


class HyprlandTest(_Base):
    ENV = {"HYPRLAND_INSTANCE_SIGNATURE": "sig", "XDG_RUNTIME_DIR": "/run/user/1000"}

    def test_the_active_window(self):
        reply = {"address": "0x55d1", "class": "kitty", "title": "vim", "pid": 77}
        with mock.patch("os.path.exists", lambda p: p.startswith("/run/user/1000/hypr/")):
            win, sock, paths = self.read(self.ENV, lambda sent: json.dumps(reply).encode())
        self.assertEqual(paths, [os.path.join("/run/user/1000", "hypr", "sig", ".socket.sock")])
        self.assertEqual(sock.sent, b"j/activewindow")
        self.assertEqual(win.title, "vim")
        self.assertEqual(win.getHandle(), ("hyprland", "0x55d1"))
        self.assertEqual(win.getAppName(), "proc77")

    def test_a_window_without_a_pid_reports_its_class(self):
        reply = {"address": "0x55d2", "class": "steam_app_1", "title": "game", "pid": -1}
        win, _, _ = self.read(self.ENV, lambda sent: json.dumps(reply).encode())
        self.assertIsNone(win.getPID())
        self.assertEqual(win.getAppName(), "steam_app_1")

    def test_no_focus_is_an_empty_object(self):
        win, _, _ = self.read(self.ENV, lambda sent: b"{}")
        self.assertIsNone(win)

    def test_the_old_tmp_location_is_used_when_the_runtime_one_is_missing(self):
        with mock.patch("os.path.exists", lambda p: p.startswith(os.path.join("/tmp", "hypr"))):
            path = twr._hyprland_socket(self.ENV)
        self.assertEqual(path, os.path.join("/tmp", "hypr", "sig", ".socket.sock"))


class NiriTest(_Base):
    def test_the_focused_window(self):
        reply = {"Ok": {"FocusedWindow": {"id": 7, "title": "Files", "app_id": "nautilus",
                                          "pid": 88}}}
        win, sock, _ = self.read({"NIRI_SOCKET": "/n"}, lambda sent: json.dumps(reply).encode() + b"\n")
        self.assertEqual(sock.sent, b'"FocusedWindow"\n')
        self.assertEqual(win.title, "Files")
        self.assertEqual(win.getHandle(), ("niri", 7))

    def test_null_is_no_window(self):
        win, _, _ = self.read({"NIRI_SOCKET": "/n"}, lambda sent: b'{"Ok":{"FocusedWindow":null}}\n')
        self.assertIsNone(win)

    def test_an_error_reply_is_no_window(self):
        win, _ = self.read_failing({"NIRI_SOCKET": "/n"}, lambda sent: b'{"Err":"unknown request"}\n')
        self.assertIsNone(win)


class ProcessNameTest(unittest.TestCase):
    def test_reads_comm_and_strips_the_newline(self):
        with mock.patch("builtins.open", mock.mock_open(read_data="code\n")) as m:
            self.assertEqual(twr._process_name(42), "code")
        self.assertEqual(m.call_args[0][0], "/proc/42/comm")

    def test_no_pid_or_an_unreadable_file_is_empty(self):
        self.assertEqual(twr._process_name(None), "")
        with mock.patch("builtins.open", side_effect=PermissionError):
            self.assertEqual(twr._process_name(42), "")


class TilingWinTest(unittest.TestCase):
    def test_equality_follows_the_handle(self):
        a = twr.TilingWin(("sway", 1), "a", "x", 5)
        self.assertEqual(a, twr.TilingWin(("sway", 1), "b", "y", 6))
        self.assertNotEqual(a, twr.TilingWin(("sway", 2), "a", "x", 5))
        self.assertNotEqual(a, None)

    def test_a_non_positive_pid_is_none(self):
        self.assertIsNone(twr.TilingWin(1, "", "", 0).getPID())
        self.assertIsNone(twr.TilingWin(1, "", "", -1).getPID())
        self.assertIsNone(twr.TilingWin(1, "", "", "12").getPID())


if __name__ == "__main__":
    unittest.main()
