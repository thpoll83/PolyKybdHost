"""ControlServer: a real multiprocessing.connection client drives the server
over a temp socket. No Qt, no real device — a FakeCore stub stands in for
PolyCore. Threading is given short timeouts and the server is stopped in
tearDown so a hung test cannot wedge the suite.
"""
import multiprocessing.connection as mpc
import os
import tempfile
import threading
import time
import unittest

from polyhost.server import protocol as p
from polyhost.server.control_server import ControlServer, RpcError, _unwrap


class _NullLog:
    def exception(self, *a, **k):
        pass

    def debug(self, *a, **k):
        pass

    def warning(self, *a, **k):
        pass


class FakeCore:
    """Minimal stand-in for PolyCore's command API + observer plumbing."""

    def __init__(self):
        self._observers = []
        self.paused = False
        self.lang_set_result = (True, "deDE")
        self.status = {
            "connected": True,
            "device_present": True,
            "paused": False,
            "name": "PolyKybd",
            "fw_version": "0.7.0",
            "protocol": 3,
            "hw_version": "split72",
            "current_lang": "enUS",
            "host_version": "0.8.31",
        }
        self.calls = []

    # observer plumbing -------------------------------------------------
    def subscribe(self, cb):
        self._observers.append(cb)

    def emit(self, name, payload):
        for cb in list(self._observers):
            cb(name, payload)

    # command API -------------------------------------------------------
    def get_status(self):
        return dict(self.status)

    def list_languages(self):
        return ["enUS", "deDE"]

    def set_language(self, lang):
        self.calls.append(("set_language", lang))
        return self.lang_set_result

    def set_brightness(self, value):
        # Mirror the real device: the payload is the raw HID reply bytearray
        # (the ACK), not a tidy int — it must still serialize over the wire.
        return (True, bytearray(b"P\x0d."))

    def set_idle(self, idle):
        return (True, bool(idle))

    def enable_overlays(self):
        return (True, "on")

    def disable_overlays(self):
        return (True, "off")

    def reset_overlays(self):
        return (True, "reset")

    def send_overlay_data(self, data):
        self.calls.append(("send_overlay_data", data))
        return True

    def keymap_layer_count(self):
        return (True, 9)

    def keymap_default_layer(self):
        return (True, 0)

    def keymap_buffer(self):
        return (True, [1, 2, 3])

    def keymap_set(self, layer, row, col, keycode):
        return (True, [layer, row, col, keycode])

    def get_fw_version(self):
        return "0.7.0"

    def flash_firmware(self, path, apply=False):
        self.calls.append(("flash_firmware", path, apply))
        return (True, {"queued": True, "apply": bool(apply)})

    def flash_fontpack(self, path, bundle_id=0):
        self.calls.append(("flash_fontpack", path, bundle_id))
        return (True, {"queued": True})

    def flash_fontpack_bundle(self, bundle):
        self.calls.append(("flash_fontpack_bundle", bundle))
        return (True, {"queued": True})

    def get_fontpack_status(self):
        self.calls.append(("get_fontpack_status",))
        return (True, {"present": True, "abi": 1, "content_version": 7, "font_count": 3})

    def sync_fontpack(self, force=False):
        self.calls.append(("sync_fontpack", bool(force)))
        return (True, {"queued": True, "force": bool(force)})

    def wipe_fontpack(self):
        self.calls.append(("wipe_fontpack",))
        return (True, {"queued": True})

    def fontpack_bundle_status(self):
        self.calls.append(("fontpack_bundle_status",))
        return (True, {"shipped": True, "bundles": []})

    def set_rgb_matrix(self, values):
        self.calls.append(("set_rgb_matrix", values))
        return True, "ok"

    def reset_dynamic_keymap(self):
        return (True, "keymap reset")

    def reset_overlay_buffers(self):
        return (True, "buffers")

    def reset_overlay_mapping(self):
        return (True, "mapping")

    def reset_overlay_usage(self):
        return (True, "usage")

    def set_all_overlay_usage(self):
        return (True, "all")

    def report_window(self, handle, name, title, os=None, url=None,
                      names=(), icon_key=None, icon=None):
        self.calls.append(("report_window", handle, name, title, os, url))
        self.last_identity = (names, icon_key, icon)
        return (True, {"reported": True})

    def send_overlay_mapping(self, mapping):
        self.calls.append(("send_overlay_mapping", mapping))
        return (True, "mapped")

    def activate_bootloader(self):
        return (True, {"queued": True})

    def midi_guide(self, reset=False):
        self.calls.append(("midi_guide", reset))
        return (True, "ok")

    def set_handedness(self, master_is_left, split_vbus=None):
        self.calls.append(("set_handedness", master_is_left) if split_vbus is None
                          else ("set_handedness", master_is_left, split_vbus))
        return (True, {"queued": True})

    def apply_staged_firmware(self):
        return (True, {"queued": True})

    def check_update(self):
        return (True, {"available": True, "version": "0.9.0", "url": "http://x"})

    def install_update(self):
        return (True, {"queued": True, "version": "0.9.0"})

    def execute_commands(self, lines):
        self.calls.append(("execute_commands", list(lines)))
        return True

    def set_paused(self, paused):
        self.paused = bool(paused)

    def save_mru(self):
        self.calls.append(("save_mru",))

    def settings_get(self, key):
        return {"brightness": 25}.get(key)

    def settings_list(self):
        return {"brightness": 25, "idle": True}

    def settings_set(self, key, value):
        if key == "brightness":
            return (True, key)
        return (False, f"Unknown setting '{key}'")


class ControlServerTest(unittest.TestCase):
    def setUp(self):
        self.core = FakeCore()
        self._tmpdir = tempfile.mkdtemp(prefix="polykybd-cs-")
        self.address = os.path.join(self._tmpdir, "ctl.sock")
        self.authkey = b"testkey"
        self.shutdown_called = threading.Event()
        self.server = ControlServer(
            self.core, "0.8.31", _NullLog(),
            on_shutdown=self.shutdown_called.set,
            address=self.address, authkey=self.authkey)
        self.server.start()
        self._clients = []

    def tearDown(self):
        for c in self._clients:
            try:
                c.close()
            except Exception:
                pass
        try:
            self.server.stop()
        except Exception:
            pass
        try:
            import shutil
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        except Exception:
            pass

    # helpers -----------------------------------------------------------
    def _connect(self, authkey=None):
        # The socket is created by the listener thread; give it a beat.
        deadline = time.time() + 3.0
        last = None
        while time.time() < deadline:
            try:
                conn = mpc.Client(self.address,
                                  authkey=self.authkey if authkey is None else authkey)
                self._clients.append(conn)
                return conn
            except (FileNotFoundError, ConnectionRefusedError) as e:
                last = e
                time.sleep(0.02)
        raise AssertionError(f"could not connect: {last}")

    def _recv(self, conn, timeout=3.0):
        self.assertTrue(conn.poll(timeout), "timed out waiting for a message")
        return p.recv_message(conn)

    def _call(self, conn, req_id, method, params=None):
        p.send_message(conn, p.make_request(req_id, method, params or {}))
        return self._recv(conn)

    def _hello_then(self, conn):
        msg = self._recv(conn)
        self.assertEqual(msg["method"], p.HELLO)
        ok, why = p.check_hello(msg["params"])
        self.assertTrue(ok, why)
        return msg

    # tests -------------------------------------------------------------
    def test_hello_first(self):
        conn = self._connect()
        self._hello_then(conn)

    def test_status_get(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 1, p.M_STATUS_GET)
        self.assertEqual(resp["id"], 1)
        self.assertEqual(resp["result"], self.core.get_status())

    def test_lang_set_success(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 5, p.M_LANG_SET, {"lang": "deDE"})
        self.assertEqual(resp["result"], "deDE")
        self.assertIn(("set_language", "deDE"), self.core.calls)

    def test_lang_set_device_failure_is_err_device(self):
        self.core.lang_set_result = (False, "device busy")
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 6, p.M_LANG_SET, {"lang": "xxYY"})
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], p.ERR_DEVICE)
        self.assertEqual(resp["error"]["message"], "device busy")

    def test_rgb_set_passes_only_the_rgb_keys(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 11, p.M_RGB_MATRIX_SET, {"enabled": False, "brightness": 9})
        self.assertEqual(resp["result"], "ok")
        self.assertIn(("set_rgb_matrix", {"enabled": False, "brightness": 9}), self.core.calls)

    def test_rgb_set_refuses_an_unknown_key(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 12, p.M_RGB_MATRIX_SET, {"colour": 3})
        self.assertEqual(resp["error"]["code"], p.ERR_INVALID_PARAMS)
        self.assertFalse([c for c in self.core.calls if c[0] == "set_rgb_matrix"])

    def test_rgb_set_save_is_a_bool(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 14, p.M_RGB_MATRIX_SET, {"brightness": 9, "save": True})
        self.assertEqual(resp["result"], "ok")
        self.assertIn(("set_rgb_matrix", {"brightness": 9, "save": True}), self.core.calls)
        resp = self._call(conn, 15, p.M_RGB_MATRIX_SET, {"brightness": 9, "save": 1})
        self.assertEqual(resp["error"]["code"], p.ERR_INVALID_PARAMS)

    def test_rgb_set_refuses_a_non_bool_enabled(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 13, p.M_RGB_MATRIX_SET, {"enabled": 0, "brightness": 50})
        self.assertEqual(resp["error"]["code"], p.ERR_INVALID_PARAMS)
        self.assertFalse([c for c in self.core.calls if c[0] == "set_rgb_matrix"])

    def test_unknown_method(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 9, "no.such.method")
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], p.ERR_METHOD_NOT_FOUND)

    def test_invalid_params(self):
        conn = self._connect()
        self._hello_then(conn)
        # lang.set requires "lang"
        resp = self._call(conn, 10, p.M_LANG_SET, {})
        self.assertIn("error", resp)
        self.assertEqual(resp["error"]["code"], p.ERR_INVALID_PARAMS)

    def test_params_that_are_not_an_object(self):
        # A list or a number reached params.get() and came back as an internal
        # error with a traceback in the log. It is invalid params, and the core is
        # not called, also for a method that ignores its params.
        conn = self._connect()
        self._hello_then(conn)
        for req_id, (method, params) in enumerate(
                [(p.M_LANG_SET, ["deDE"]), (p.M_STATUS_GET, 1),
                 (p.M_AGENTS_CLOUD_JOIN, "code"), (p.M_STATUS_GET, []),
                 (p.M_STATUS_GET, None), (p.M_STATUS_GET, False), (p.M_STATUS_GET, 0),
                 (p.M_STATUS_GET, "")],
                start=20):
            with self.subTest(method=method, params=params):
                p.send_message(conn, {"jsonrpc": "2.0", "id": req_id, "method": method,
                                      "params": params})
                resp = self._recv(conn)
                self.assertEqual(resp["id"], req_id)
                self.assertEqual(resp["error"]["code"], p.ERR_INVALID_PARAMS)
                self.assertEqual(resp["error"]["message"], "params must be an object")
        self.assertEqual(self.core.calls, [])

    def test_omitted_params_means_no_params(self):
        conn = self._connect()
        self._hello_then(conn)
        p.send_message(conn, {"jsonrpc": "2.0", "id": 30, "method": p.M_STATUS_GET})
        resp = self._recv(conn)
        self.assertEqual(resp["id"], 30)
        self.assertEqual(resp["result"], self.core.get_status())

    def test_overlay_send_queued(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 11, p.M_OVERLAY_SEND, {"files": ["a", "b"]})
        self.assertEqual(resp["result"], {"queued": True})

    def test_bytes_payload_replies_without_dropping(self):
        # A device call whose payload is the raw HID bytearray must produce a
        # successful reply (string-encoded), not a dropped connection / EOF.
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 40, p.M_BRIGHTNESS_SET, {"value": 50})
        self.assertEqual(resp["id"], 40)
        self.assertEqual(resp["result"], "P\r.")
        # The connection is still usable afterwards.
        resp2 = self._call(conn, 41, p.M_STATUS_GET)
        self.assertEqual(resp2["id"], 41)

    def test_window_report_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 42, p.M_WINDOW_REPORT,
                          {"handle": "7", "name": "Code.exe", "title": "x - VS Code"})
        self.assertEqual(resp["result"], {"reported": True})
        # os/url are optional: absent params must arrive as None, not raise.
        self.assertIn(("report_window", "7", "Code.exe", "x - VS Code", None, None),
                      self.core.calls)

    def test_window_report_forwards_os_and_url(self):
        conn = self._connect()
        self._hello_then(conn)
        self._call(conn, 43, p.M_WINDOW_REPORT,
                   {"handle": "7", "name": "chrome", "title": "Board — Miro",
                    "os": 2, "url": "https://miro.com/app/board/x"})
        self.assertIn(("report_window", "7", "chrome", "Board — Miro", 2,
                       "https://miro.com/app/board/x"), self.core.calls)

    def test_pause_set(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 12, p.M_PAUSE_SET, {"paused": True})
        self.assertEqual(resp["result"], {"paused": True})
        self.assertTrue(self.core.paused)

    def test_host_shutdown(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 13, p.M_HOST_SHUTDOWN)
        self.assertEqual(resp["result"], {"shutting_down": True})
        # Teardown now fires after the reply is written (see _dispatch), so the
        # client sees the ack first; wait briefly for the deferred callback.
        self.assertTrue(self.shutdown_called.wait(2))

    def test_fw_flash_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 30, p.M_FW_FLASH, {"path": "fw.bin", "apply": True})
        self.assertEqual(resp["result"], {"queued": True, "apply": True})
        self.assertIn(("flash_firmware", "fw.bin", True), self.core.calls)

    def test_fontpack_flash_and_status_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        # path form -> flash_fontpack(path, bundle_id default 0)
        resp = self._call(conn, 31, p.M_FONTPACK_FLASH, {"path": "fonts.plyf"})
        self.assertEqual(resp["result"], {"queued": True})
        self.assertIn(("flash_fontpack", "fonts.plyf", 0), self.core.calls)
        # bundle form -> flash_fontpack_bundle(id)
        resp = self._call(conn, 32, p.M_FONTPACK_FLASH, {"bundle": "emoji"})
        self.assertEqual(resp["result"], {"queued": True})
        self.assertIn(("flash_fontpack_bundle", "emoji"), self.core.calls)
        resp = self._call(conn, 33, p.M_FONTPACK_STATUS)
        self.assertEqual(resp["result"],
                         {"present": True, "abi": 1, "content_version": 7, "font_count": 3})
        self.assertIn(("get_fontpack_status",), self.core.calls)

    def test_fontpack_sync_and_bundles_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 34, p.M_FONTPACK_SYNC)
        self.assertEqual(resp["result"], {"queued": True, "force": False})
        self.assertIn(("sync_fontpack", False), self.core.calls)
        # The force flag has to survive the RPC — it is the only route to a bundle
        # the keyboard reports as current but renders wrong.
        resp = self._call(conn, 37, p.M_FONTPACK_SYNC, {"force": True})
        self.assertEqual(resp["result"], {"queued": True, "force": True})
        self.assertIn(("sync_fontpack", True), self.core.calls)
        resp = self._call(conn, 35, p.M_FONTPACK_BUNDLES)
        self.assertEqual(resp["result"], {"shipped": True, "bundles": []})
        self.assertIn(("fontpack_bundle_status",), self.core.calls)
        resp = self._call(conn, 36, p.M_FONTPACK_WIPE)
        self.assertEqual(resp["result"], {"queued": True})
        self.assertIn(("wipe_fontpack",), self.core.calls)

    def test_settings_list_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 33, p.M_SETTINGS_LIST)
        self.assertEqual(resp["result"], {"brightness": 25, "idle": True})

    def test_command_submenu_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        self.assertEqual(self._call(conn, 40, p.M_RESET_DYNAMIC_KEYMAP)["result"], "keymap reset")
        self.assertEqual(self._call(conn, 41, p.M_OVERLAY_RESET_BUFFERS)["result"], "buffers")
        self.assertEqual(self._call(conn, 42, p.M_ACTIVATE_BOOTLOADER)["result"], {"queued": True})
        self.assertEqual(self._call(conn, 43, p.M_FW_APPLY_STAGED)["result"], {"queued": True})
        self._call(conn, 44, p.M_SET_HANDEDNESS, {"master_is_left": True})
        self.assertIn(("set_handedness", True), self.core.calls)
        self._call(conn, 440, p.M_SET_HANDEDNESS_BOARD, {"master_is_left": False, "split_vbus": True})
        self.assertIn(("set_handedness", False, True), self.core.calls)
        bad = self._call(conn, 441, p.M_SET_HANDEDNESS_BOARD,
                         {"master_is_left": False, "split_vbus": "false"})
        self.assertEqual(bad["error"]["code"], p.ERR_INVALID_PARAMS)
        self.assertNotIn(("set_handedness", False, "false"), self.core.calls)
        self.assertEqual(self.core.calls.count(("set_handedness", False, True)), 1,
                         "a non-boolean flag must not reach the core")
        self._call(conn, 442, p.M_MIDI_GUIDE)
        self._call(conn, 443, p.M_MIDI_GUIDE, {"reset": True})
        self.assertEqual([c for c in self.core.calls if c[0] == "midi_guide"],
                         [("midi_guide", False), ("midi_guide", True)])
        bad = self._call(conn, 444, p.M_MIDI_GUIDE, {"reset": "false"})
        self.assertEqual(bad["error"]["code"], p.ERR_INVALID_PARAMS,
                         "the string 'false' must not clear the seen list")
        self._call(conn, 45, p.M_OVERLAY_MAPPING_SEND, {"mapping": {"4": 5}})
        self.assertIn(("send_overlay_mapping", {"4": 5}), self.core.calls)

    def test_update_check_and_install_dispatch(self):
        conn = self._connect()
        self._hello_then(conn)
        chk = self._call(conn, 31, p.M_UPDATE_CHECK)
        self.assertTrue(chk["result"]["available"])
        ins = self._call(conn, 32, p.M_UPDATE_INSTALL)
        self.assertEqual(ins["result"], {"queued": True, "version": "0.9.0"})

    def test_events_subscribe_then_emit(self):
        conn = self._connect()
        self._hello_then(conn)
        resp = self._call(conn, 20, p.EVENTS_SUBSCRIBE)
        self.assertEqual(resp["result"], {"subscribed": True})
        # The subscription is registered under the server lock when the
        # response was built, so it is live by the time we have the reply.
        self.core.emit("status_changed", {"connected": False})
        ev = self._recv(conn)
        self.assertEqual(ev["method"], p.EVENT_NOTIFICATION)
        self.assertEqual(ev["params"]["name"], "status_changed")
        self.assertEqual(ev["params"]["payload"], {"connected": False})

    def test_no_event_without_subscribe(self):
        conn = self._connect()
        self._hello_then(conn)
        # Not subscribed: emit must not reach this connection. Use a second
        # subscribed connection to know the emit fan-out has run.
        sub = self._connect()
        self._hello_then(sub)
        self._call(sub, 1, p.EVENTS_SUBSCRIBE)
        self.core.emit("status_changed", {"x": 1})
        ev = self._recv(sub)
        self.assertEqual(ev["params"]["name"], "status_changed")
        # The unsubscribed connection should have nothing pending.
        self.assertFalse(conn.poll(0.2))

    def test_wrong_authkey_fails(self):
        with self.assertRaises(Exception):
            bad = mpc.Client(self.address, authkey=b"wrongkey")
            # Some platforms only surface the auth failure on first I/O.
            bad.send_bytes(b"x")
            bad.recv_bytes()


class StopDoesNotDeadlockTest(unittest.TestCase):
    """stop() must return even when the accept thread has already exited.

    stop() clears _running *before* poking the endpoint, so the accept loop can
    re-check the flag and exit in between. The old implementation poked it with
    an authed mpc.Client, whose handshake only a thread inside accept() can
    answer — with that thread gone it blocked in answer_challenge -> recv_bytes
    forever, wedging roughly 2 of 3 full-suite runs. A raw connect cannot hang
    on a missing peer, so this pins the shape of the fix, not just the symptom.
    """

    def setUp(self):
        self._tmpdir = tempfile.mkdtemp(prefix="polykybd-cs-stop-")
        self.address = os.path.join(self._tmpdir, "ctl.sock")
        self.server = ControlServer(
            FakeCore(), "0.8.31", _NullLog(),
            address=self.address, authkey=b"testkey")

    def tearDown(self):
        import shutil
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def _wait_for_socket(self):
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if os.path.exists(self.address):
                return
            time.sleep(0.01)
        self.fail("listener socket never appeared")

    def test_stop_returns_when_accept_thread_already_exited(self):
        self.server.start()
        self._wait_for_socket()

        # Drive the accept thread out of its loop WITHOUT calling stop(), so the
        # listener is still open but nobody is in accept() — exactly the state
        # the race leaves behind.
        self.server._running = False
        self.server._wake_accept()
        self.server._accept_thread.join(timeout=3.0)
        self.assertFalse(self.server._accept_thread.is_alive(),
                         "accept thread should have exited")

        done = threading.Event()
        errors = []

        def _stop():
            try:
                self.server.stop()
            except Exception as exc:      # pragma: no cover - diagnostic only
                errors.append(exc)
            finally:
                done.set()

        t = threading.Thread(target=_stop, name="stop-under-test", daemon=True)
        t.start()
        self.assertTrue(done.wait(timeout=10.0),
                        "stop() deadlocked with no thread in accept()")
        self.assertEqual(errors, [])

    def test_stop_is_idempotent(self):
        self.server.start()
        self._wait_for_socket()
        self.server.stop()
        self.server.stop()      # must not raise or block on a closed listener


class UnwrapTest(unittest.TestCase):
    def test_unwrap_ok(self):
        self.assertEqual(_unwrap((True, {"a": 1})), {"a": 1})

    def test_unwrap_failure_raises_err_device(self):
        with self.assertRaises(RpcError) as ctx:
            _unwrap((False, "boom"))
        self.assertEqual(ctx.exception.code, p.ERR_DEVICE)
        self.assertEqual(ctx.exception.message, "boom")


if __name__ == "__main__":
    unittest.main()
