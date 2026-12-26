"""Tests for the polyctl CLI — no Qt anywhere.

The "server" side is a tiny thread driving the real wire protocol over a
``multiprocessing.Pipe()``: it sends a hello notification, then answers each
request from a scripted ``{method: result-or-error}`` dict, and optionally
pushes an event for the watch test. The CLI's ``connect()`` is monkeypatched to
return an ``RpcClient`` wrapping the client end of the pipe, so ``main([...])``
runs against the fake server with the connection injected.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from multiprocessing import Pipe

from polyhost.cli import polyctl
from polyhost.server import protocol


class FakeServer:
    """Drives the wire protocol from a scripted dict on its own thread."""

    def __init__(self, conn, responses, hello_params=None, push_events=None):
        self._conn = conn
        self._responses = responses          # {method: result} or {method: ("error", code, msg)}
        self._hello = hello_params if hello_params is not None else \
            protocol.hello_params("9.9.9")
        self._push_events = push_events or []  # list of (name, payload) to push on subscribe
        self.received = []                     # list of (method, params) the client sent
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def join(self, timeout=5):
        self._thread.join(timeout)

    def _run(self):
        # 1. hello handshake (server speaks first).
        protocol.send_message(self._conn, protocol.make_notification(protocol.HELLO, self._hello))
        try:
            while True:
                msg = protocol.recv_message(self._conn)
                method = msg.get("method")
                req_id = msg.get("id")
                self.received.append((method, msg.get("params")))
                if method == protocol.EVENTS_SUBSCRIBE:
                    protocol.send_message(self._conn, protocol.make_response(req_id, {"subscribed": True}))
                    for name, payload in self._push_events:
                        protocol.send_message(self._conn, protocol.make_event(name, payload))
                    # Stop after pushing events — closing the pipe ends watch().
                    break
                resp = self._responses.get(method, {})
                if isinstance(resp, tuple) and resp and resp[0] == "error":
                    protocol.send_message(self._conn, protocol.make_error(req_id, resp[1], resp[2]))
                else:
                    protocol.send_message(self._conn, protocol.make_response(req_id, resp))
        except EOFError:
            pass
        finally:
            self._conn.close()


def run_main(argv, responses, hello_params=None, push_events=None):
    """Run polyctl.main(argv) against a FakeServer; return (rc, stdout, stderr, server)."""
    client_conn, server_conn = Pipe()
    server = FakeServer(server_conn, responses, hello_params, push_events)
    server.start()

    # The RpcClient verifies the hello on construction (reads the first message).
    rpc = polyctl.RpcClient(client_conn)

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = polyctl._run_with_client(rpc, argv)
    rpc.close()  # let the server thread see EOF and exit its read loop
    server.join()
    return rc, out.getvalue(), err.getvalue(), server


class PolyctlTest(unittest.TestCase):
    def test_status_prints_fields(self):
        status = {"connected": True, "lang": "deDE", "name": "PolyKybd"}
        rc, out, err, _ = run_main(["status"], {protocol.M_STATUS_GET: status})
        self.assertEqual(rc, 0)
        self.assertIn("connected: True", out)
        self.assertIn("lang: deDE", out)
        self.assertIn("name: PolyKybd", out)

    def test_agents_cloud_prints_the_setup(self):
        status = {"configured": True, "agents_enabled": True,
                  "connection": {"state": "connected", "error": ""},
                  "setup": {"variable": "POLYKYBD_CLOUD_RELAY", "config": "pkr1|x",
                            "host": "relay.example", "script": "curl a \\\n  && b || true"}}
        rc, out, _err, server = run_main(["agents", "cloud"],
                                         {protocol.M_AGENTS_CLOUD_STATUS: status})
        self.assertEqual(rc, 0)
        self.assertIn(protocol.M_AGENTS_CLOUD_STATUS, [m for m, _ in server.received])
        self.assertIn("relay connection connected", out)
        self.assertIn("POLYKYBD_CLOUD_RELAY=pkr1|x", out)
        self.assertIn("relay.example", out)
        self.assertIn("    && b || true", out)
        rc, out, _err, server = run_main(["agents", "cloud", "connect"],
                                         {protocol.M_AGENTS_CLOUD_CONNECT: status})
        self.assertEqual(rc, 0)
        self.assertIn(protocol.M_AGENTS_CLOUD_CONNECT, [m for m, _ in server.received])
        rc, out, _err, _server = run_main(["agents", "cloud", "disconnect"],
                                          {protocol.M_AGENTS_CLOUD_DISCONNECT: "deleted"})
        self.assertEqual(rc, 0)
        self.assertIn("relay: deleted", out)
        rc, out, _err, _server = run_main(["agents", "cloud", "disconnect", "--json"],
                                          {protocol.M_AGENTS_CLOUD_DISCONNECT: "deleted"})
        self.assertEqual(json.loads(out), {"disconnected": True, "relay": "deleted"})

    def test_agents_cloud_join_code_join_and_leave(self):
        rc, out, err, _server = run_main(["agents", "cloud", "join-code"],
                                         {protocol.M_AGENTS_CLOUD_JOIN_CODE: "pkj1.CODE"})
        self.assertEqual(rc, 0)
        self.assertEqual(out, "pkj1.CODE\n")           # only the code on stdout: pipeable
        self.assertIn("like a password", err)
        rc, out, _err, server = run_main(["agents", "cloud", "join", "pkj1.CODE", "--replace"],
                                         {protocol.M_AGENTS_CLOUD_JOIN: {"configured": True}})
        self.assertEqual(rc, 0)
        self.assertIn((protocol.M_AGENTS_CLOUD_JOIN, {"code": "pkj1.CODE", "replace": True}),
                      server.received)
        self.assertIn("joined", out)
        # Without the argument the code comes from stdin (not the shell history).
        with mock.patch("sys.stdin", io.StringIO("pkj1.PIPED\n")):
            rc, _out, _err, server = run_main(["agents", "cloud", "join"],
                                              {protocol.M_AGENTS_CLOUD_JOIN: {}})
        self.assertIn((protocol.M_AGENTS_CLOUD_JOIN, {"code": "pkj1.PIPED", "replace": False}),
                      server.received)
        rc, out, _err, _server = run_main(["agents", "cloud", "leave"],
                                          {protocol.M_AGENTS_CLOUD_LEAVE: "left the channel"})
        self.assertEqual(rc, 0)
        self.assertIn("left the channel on this computer; the channel stays", out)

    def test_agents_forget_inactive(self):
        rc, out, _err, server = run_main(["agents", "forget", "--inactive"],
                                         {protocol.M_AGENTS_FORGET_INACTIVE: 3})
        self.assertEqual(rc, 0)
        self.assertIn("removed 3 inactive agent(s)", out)
        rc, _out, err, _server = run_main(["agents", "forget"], {})
        self.assertEqual(rc, 2)
        self.assertIn("--inactive", err)

    def test_lang_set_sends_correct_method_and_params(self):
        rc, out, err, server = run_main(["lang", "set", "deDE"],
                                        {protocol.M_LANG_SET: [True, "ok"]})
        self.assertEqual(rc, 0)
        methods = [m for m, _ in server.received]
        self.assertIn(protocol.M_LANG_SET, methods)
        params = dict(server.received)[protocol.M_LANG_SET]
        self.assertEqual(params, {"lang": "deDE"})
        self.assertIn("language set to deDE", out)

    def test_a_direction_needs_a_host_that_knows_directions(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write('{"KC_Q": "q"}')
        self.addCleanup(os.unlink, f.name)
        old = {"available": True, "slots": [], "flags": []}
        for found, want in ((old, 1), ({**old, "choose_direction": True}, 0)):
            rc, _out, err, server = run_main(
                ["lang", "define", "0", "ha-NG", f.name, "--direction", "rtl"],
                {protocol.M_ULANG_GET: found, protocol.M_ULANG_DEFINE: {"slot": 0}})
            self.assertEqual(rc, want, err)
            sent = [p for m, p in server.received if m == protocol.M_ULANG_DEFINE]
            self.assertEqual([p.get("direction") for p in sent], ["rtl"] if want == 0 else [])
        slot = {"slot": 0, "filled": True, "tag": "ha-NG", "code": "haNG", "other_half": True}
        for direction, text in (("rtl", "written right to left"), (None, "(new language)")):
            _rc, out, _err, _server = run_main(["lang", "slots"], {protocol.M_ULANG_GET: {
                "available": True, "slots": [{**slot, "direction": direction}]}})
            self.assertIn(text, out)

    def test_a_flag_needs_a_host_that_knows_flags(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write('{"KC_Q": "q"}')
        self.addCleanup(os.unlink, f.name)
        for found, want in (({"available": True, "slots": []}, 1),
                            ({"available": True, "slots": [], "flags": []}, 0)):
            rc, _out, err, server = run_main(
                ["lang", "define", "0", "la-VA", f.name, "--flag", "deDE"],
                {protocol.M_ULANG_GET: found, protocol.M_ULANG_DEFINE: {"slot": 0}})
            self.assertEqual(rc, want, err)
            sent = [p for m, p in server.received if m == protocol.M_ULANG_DEFINE]
            self.assertEqual([p.get("flag") for p in sent], ["deDE"] if want == 0 else [])

    def test_newer_policy_sends_choice(self):
        rc, out, err, server = run_main(
            ["newer-policy", "ignore"],
            {protocol.M_SET_NEWER_FW_POLICY: {"choice": "ignore"}})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SET_NEWER_FW_POLICY],
                         {"choice": "ignore"})
        self.assertIn("newer-firmware policy set to ignore", out)

    def test_handedness_left_means_the_connected_half(self):
        """`handedness left` must send master_is_left=True, not the other way.

        The wire field is relative to the half holding the USB cable, so a
        flipped mapping here silently swaps BOTH sides on the keyboard and
        nothing downstream can tell. Pin the direction, not just the call.
        """
        rc, out, err, server = run_main(
            ["handedness", "left"], {protocol.M_SET_HANDEDNESS: {"queued": True}})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SET_HANDEDNESS],
                         {"master_is_left": True})
        # Both halves named, so the operator can catch a wrong cable before rebooting.
        self.assertIn("connected half to LEFT", out)
        self.assertIn("other half becomes RIGHT", out)

    def test_handedness_right_means_the_connected_half(self):
        rc, out, err, server = run_main(
            ["handedness", "right"], {protocol.M_SET_HANDEDNESS: {"queued": True}})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SET_HANDEDNESS],
                         {"master_is_left": False})
        self.assertIn("connected half to RIGHT", out)
        self.assertIn("other half becomes LEFT", out)

    def test_handedness_split_vbus_flag(self):
        for flag, value in (("on", True), ("off", False)):
            rc, out, err, server = run_main(
                ["handedness", "left", "--split-vbus", flag],
                {protocol.M_SET_HANDEDNESS_BOARD: {"queued": True}})
            self.assertEqual(rc, 0)
            received = dict(server.received)
            self.assertNotIn(protocol.M_SET_HANDEDNESS, received,
                             "an older daemon would drop the flag from the plain method")
            self.assertEqual(received[protocol.M_SET_HANDEDNESS_BOARD],
                             {"master_is_left": True, "split_vbus": value})
            self.assertIn(f"split-VBUS flag {flag}", out)

    def test_handedness_rejects_a_missing_or_bogus_side(self):
        """argparse must refuse rather than defaulting to a side.

        There is no safe default: picking one would stamp a side the user never
        asked for, and the stamp survives a reflash.
        """
        for argv in (["handedness"], ["handedness", "middle"]):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit):
                        polyctl.build_parser().parse_args(argv)

    def test_status_shows_safe_mode_and_capabilities(self):
        status = {"connected": True, "safe_mode": True, "newer_fw_pending": True,
                  "capabilities": {"idle_style": False, "glyph_script": False}}
        rc, out, err, _ = run_main(["status"], {protocol.M_STATUS_GET: status})
        self.assertEqual(rc, 0)
        self.assertIn("safe_mode: True", out)
        self.assertIn("unsupported (update firmware): glyph_script, idle_style", out)

    def test_error_response_returns_nonzero_and_prints_message(self):
        rc, out, err, _ = run_main(
            ["lang", "set", "xxYY"],
            {protocol.M_LANG_SET: ("error", protocol.ERR_DEVICE, "device said no")})
        self.assertNotEqual(rc, 0)
        self.assertIn("device said no", err)

    def test_hello_version_mismatch_refused(self):
        client_conn, server_conn = Pipe()
        # Server advertises a different control protocol version.
        bad_hello = {"control_protocol": protocol.CONTROL_PROTOCOL_VERSION + 1,
                     "host_version": "9.9.9"}
        server = FakeServer(server_conn, {}, hello_params=bad_hello)
        server.start()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with self.assertRaises(polyctl.RpcError) as ctx:
                polyctl.RpcClient(client_conn)
        client_conn.close()  # unblock the server's recv_message so join() is prompt
        server.join()
        self.assertIn("protocol mismatch", str(ctx.exception).lower())

    def test_hello_mismatch_via_main_returns_nonzero(self):
        # Drive the full main() path with connect() monkeypatched to a mismatching server.
        client_conn, server_conn = Pipe()
        bad_hello = {"control_protocol": protocol.CONTROL_PROTOCOL_VERSION + 1,
                     "host_version": "9.9.9"}
        server = FakeServer(server_conn, {}, hello_params=bad_hello)
        server.start()

        def fake_connect(address=None, authkey=None):
            return polyctl.RpcClient(client_conn)

        orig = polyctl.connect
        polyctl.connect = fake_connect
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = polyctl.main(["status"])
        finally:
            polyctl.connect = orig
            client_conn.close()  # unblock the server's recv_message so join() is prompt
        server.join()
        self.assertNotEqual(rc, 0)
        self.assertIn("mismatch", err.getvalue().lower())

    def test_keymap_set_parses_hex_keycode(self):
        rc, out, err, server = run_main(
            ["keymap", "set", "1", "2", "3", "0x29"],
            {protocol.M_KEYMAP_SET: [True, None]})
        self.assertEqual(rc, 0)
        params = dict(server.received)[protocol.M_KEYMAP_SET]
        self.assertEqual(params, {"layer": 1, "row": 2, "col": 3, "keycode": 41})

    def test_lang_list_prints_one_code_per_line(self):
        rc, out, err, _ = run_main(["lang", "list"],
                                   {protocol.M_LANG_LIST: ["enUS", "deDE", "frFR"]})
        self.assertEqual(rc, 0)
        self.assertEqual(out.split(), ["enUS", "deDE", "frFR"])

    def test_brightness_sends_int(self):
        rc, out, err, server = run_main(["brightness", "42"],
                                        {protocol.M_BRIGHTNESS_SET: [True, None]})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_BRIGHTNESS_SET], {"value": 42})

    def test_idle_on_sends_bool(self):
        rc, out, err, server = run_main(["idle", "on"],
                                        {protocol.M_IDLE_SET: [True, None]})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_IDLE_SET], {"idle": True})

    def test_idle_timeout_set_maps_the_preset_name_to_its_value(self):
        rc, out, _, server = run_main(["idle-timeout", "45sec"],
                                      {protocol.M_IDLE_TIMEOUT_SET: [True, None]})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_IDLE_TIMEOUT_SET], {"value": 2})

    def test_idle_timeout_get_labels_from_the_keyboards_seconds(self):
        """The printed label comes from the SECONDS the device reported, not from
        this host's table — that is what lets a newer firmware's preset read as a
        duration instead of a bare index."""
        rc, out, _, _ = run_main(["idle-timeout"],
                                 {protocol.M_IDLE_TIMEOUT_GET: [9, 600]})
        self.assertEqual(rc, 0)
        self.assertIn("10 min", out)
        self.assertIn("preset 9", out)

    def test_pause_and_resume(self):
        rc, _, _, server = run_main(["pause"], {protocol.M_PAUSE_SET: {"paused": True}})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_PAUSE_SET], {"paused": True})

        rc, _, _, server = run_main(["resume"], {protocol.M_PAUSE_SET: {"paused": False}})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_PAUSE_SET], {"paused": False})

    def test_settings_set_json_parses_value(self):
        rc, _, _, server = run_main(["settings", "set", "brightness", "30"],
                                    {protocol.M_SETTINGS_SET: [True, None]})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SETTINGS_SET],
                         {"key": "brightness", "value": 30, "source": "polyctl"})

    def test_settings_set_falls_back_to_string(self):
        rc, _, _, server = run_main(["settings", "set", "mode", "hex"],
                                    {protocol.M_SETTINGS_SET: [True, None]})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SETTINGS_SET],
                         {"key": "mode", "value": "hex", "source": "polyctl"})

    def test_fw_version_prints(self):
        rc, out, _, _ = run_main(["fw", "version"], {protocol.M_FW_VERSION: "0.7.3"})
        self.assertEqual(rc, 0)
        self.assertIn("0.7.3", out)

    def test_watch_prints_events(self):
        events = [("status_changed", {"connected": True}), ("lang_changed", {"lang": "deDE"})]
        rc, out, _, _ = run_main(["watch"], {}, push_events=events)
        self.assertEqual(rc, 0)
        self.assertIn("status_changed", out)
        self.assertIn("lang_changed", out)

    def test_overlay_send_passes_files(self):
        rc, out, _, server = run_main(["overlay", "send", "a.png", "b.png"],
                                      {protocol.M_OVERLAY_SEND: {"queued": True}})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_OVERLAY_SEND],
                         {"files": ["a.png", "b.png"]})


class StreamingServer:
    """Hello → answer events.subscribe + one scripted method call → push a
    list of (name, payload) event notifications → close. Models the
    subscribe-then-call-then-stream flow of `fw flash` / `update install`.
    """

    def __init__(self, conn, method, result, events):
        self._conn = conn
        self._method = method
        self._result = result
        self._events = events
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def join(self, timeout=5):
        self._thread.join(timeout)

    def _run(self):
        protocol.send_message(self._conn, protocol.make_notification(
            protocol.HELLO, protocol.hello_params("9.9.9")))
        try:
            while True:
                msg = protocol.recv_message(self._conn)
                rid, method = msg.get("id"), msg.get("method")
                if method == protocol.EVENTS_SUBSCRIBE:
                    protocol.send_message(self._conn, protocol.make_response(rid, {"subscribed": True}))
                elif method == self._method:
                    protocol.send_message(self._conn, protocol.make_response(rid, self._result))
                    for name, payload in self._events:
                        protocol.send_message(self._conn, protocol.make_event(name, payload))
                    break
                else:
                    protocol.send_message(self._conn, protocol.make_response(rid, {}))
        except EOFError:
            pass
        finally:
            self._conn.close()


def run_streaming(argv, method, result, events):
    client_conn, server_conn = Pipe()
    server = StreamingServer(server_conn, method, result, events)
    server.start()
    rpc = polyctl.RpcClient(client_conn)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = polyctl._run_with_client(rpc, argv)
    rpc.close()
    server.join()
    return rc, out.getvalue(), err.getvalue()


class EmojiDictTest(unittest.TestCase):
    STATUS = {"shipped": True, "supported": True, "selected": "en", "file": "", "file_error": "",
              "device": None, "dictionaries": [{"id": "en", "label": "English"},
                                               {"id": "de", "label": "Deutsch — German"}]}

    def test_set_sends_the_id_to_choose(self):
        rc, out, _, server = run_main(["emoji-dict", "set", "de"],
                                      {protocol.M_EMOJIDICT_STATUS: self.STATUS,
                                       protocol.M_EMOJIDICT_CHOOSE: "de"})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_EMOJIDICT_CHOOSE],
                         {"id": "de", "source": "polyctl"})
        self.assertIn("the keyboard gets it", out)

    def test_file_sends_an_absolute_path_and_clear_sends_empty(self):
        rc, out, _, server = run_main(["emoji-dict", "file", "mine.plyd"],
                                      {protocol.M_EMOJIDICT_STATUS: self.STATUS,
                                       protocol.M_EMOJIDICT_CHOOSE: "x"})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_EMOJIDICT_CHOOSE]["path"],
                         os.path.abspath("mine.plyd"))
        rc, out, _, server = run_main(["emoji-dict", "file", "--clear"],
                                      {protocol.M_EMOJIDICT_STATUS: self.STATUS,
                                       protocol.M_EMOJIDICT_CHOOSE: ""})
        self.assertEqual(dict(server.received)[protocol.M_EMOJIDICT_CHOOSE]["path"], "")
        self.assertIn("using en", out)

    def test_no_slot_says_nothing_is_flashed(self):
        st = dict(self.STATUS, supported=False)
        rc, out, _, _ = run_main(["emoji-dict", "set", "de"],
                                 {protocol.M_EMOJIDICT_STATUS: st, protocol.M_EMOJIDICT_CHOOSE: "de"})
        self.assertIn("nothing is flashed now", out)


class FwFlashUpdateTest(unittest.TestCase):
    def test_fw_flash_apply_streams_to_completion(self):
        events = [("fw_flash_progress", {"pct": 50, "msg": "writing"}),
                  ("fw_flash_done", {"ok": True, "msg": "staged"}),
                  ("fw_apply_progress", {"pct": 50, "msg": "applying"}),
                  ("fw_apply_done", {"ok": True, "msg": "applied"})]
        rc, out, err = run_streaming(["fw", "flash", "fw.bin", "--apply"],
                                     protocol.M_FW_FLASH, {"queued": True, "apply": True}, events)
        self.assertEqual(rc, 0)
        self.assertIn("applied", out)

    def test_fw_flash_done_without_apply_returns_zero(self):
        events = [("fw_flash_done", {"ok": True, "msg": "staged"})]
        rc, out, _ = run_streaming(["fw", "flash", "fw.bin"],
                                   protocol.M_FW_FLASH, {"queued": True, "apply": False}, events)
        self.assertEqual(rc, 0)
        self.assertIn("flash complete", out)

    def test_fw_flash_failure_returns_nonzero(self):
        events = [("fw_flash_done", {"ok": False, "msg": "crc mismatch"})]
        rc, _, err = run_streaming(["fw", "flash", "fw.bin"],
                                   protocol.M_FW_FLASH, {"queued": True, "apply": False}, events)
        self.assertNotEqual(rc, 0)
        self.assertIn("crc mismatch", err)

    def test_fontpack_flash_streams_to_completion(self):
        events = [("fontpack_flash_progress", {"pct": 50, "msg": "sending"}),
                  ("fontpack_flash_done", {"ok": True, "msg": "loaded v7"})]
        rc, out, _ = run_streaming(["fontpack", "flash", "fonts.plyf"],
                                   protocol.M_FONTPACK_FLASH, {"queued": True}, events)
        self.assertEqual(rc, 0)
        # Per-bundle op prints "flashing bundle <id>: complete — <msg>".
        self.assertIn("complete", out)
        self.assertIn("loaded v7", out)

    def test_fontpack_progress_label_says_font_pack(self):
        events = [("fontpack_flash_progress",
                   {"pct": 50, "msg": "sending", "kind": "fontpack"}),
                  ("fontpack_flash_done", {"ok": True, "msg": "loaded v7", "kind": "fontpack"})]
        rc, out, _ = run_streaming(["fontpack", "flash", "fonts.plyf"],
                                   protocol.M_FONTPACK_FLASH, {"queued": True}, events)
        self.assertEqual(rc, 0)
        self.assertIn("font pack [ 50%]", out)

    def test_doompack_progress_is_not_labelled_fontpack(self):
        """A .plyx engine pack rides the font-pack transport (and its events), but
        must not be reported as a font pack — the label comes from "kind"."""
        events = [("fontpack_flash_progress",
                   {"pct": 50, "msg": "sending", "kind": "doompack"}),
                  ("fontpack_flash_done", {"ok": True, "msg": "installed", "kind": "doompack"})]
        rc, out, _ = run_streaming(["doom", "install-pack", "doom_pack_v1.plyx"],
                                   protocol.M_DOOM_INSTALL_PACK, {"queued": True}, events)
        self.assertEqual(rc, 0)
        self.assertIn("engine pack [ 50%]", out)
        self.assertNotIn("fontpack", out)

    def test_doomwad_progress_says_game_data(self):
        events = [("fontpack_flash_progress",
                   {"pct": 10, "msg": "sending", "kind": "doomwad"}),
                  ("fontpack_flash_done", {"ok": True, "msg": "installed", "kind": "doomwad"})]
        rc, out, _ = run_streaming(["doom", "install", "doom1.whx"],
                                   protocol.M_DOOM_INSTALL, {"queued": True}, events)
        self.assertEqual(rc, 0)
        self.assertIn("game data [ 10%]", out)

    def test_progress_without_kind_defaults_to_font_pack(self):
        """Older cores emit no "kind" — the label must stay the previous default."""
        events = [("fontpack_flash_progress", {"pct": 5, "msg": "sending"}),
                  ("fontpack_flash_done", {"ok": True, "msg": "loaded"})]
        rc, out, _ = run_streaming(["fontpack", "flash", "fonts.plyf"],
                                   protocol.M_FONTPACK_FLASH, {"queued": True}, events)
        self.assertEqual(rc, 0)
        self.assertIn("font pack [  5%]", out)

    def test_fontpack_flash_failure_returns_nonzero(self):
        events = [("fontpack_flash_done", {"ok": False, "msg": "crc mismatch"})]
        rc, _, err = run_streaming(["fontpack", "flash", "fonts.plyf"],
                                   protocol.M_FONTPACK_FLASH, {"queued": True}, events)
        self.assertNotEqual(rc, 0)
        self.assertIn("crc mismatch", err)

    def test_update_install_streams_to_restart(self):
        events = [("update_progress", {"pct": 40, "msg": "downloading"}),
                  ("update_finished_ok", {"version": "0.9.0"})]
        rc, out, _ = run_streaming(["update", "install"],
                                   protocol.M_UPDATE_INSTALL, {"queued": True, "version": "0.9.0"}, events)
        self.assertEqual(rc, 0)
        self.assertIn("restart", out.lower())

    def test_update_check_reports_availability(self):
        rc, out, _, _ = run_main(["update", "check"],
                                 {protocol.M_UPDATE_CHECK: {"available": True, "version": "0.9.0", "url": "http://x"}})
        self.assertEqual(rc, 0)
        self.assertIn("0.9.0", out)


class VersionFlagTest(unittest.TestCase):
    def test_version_prints_host_version_without_connecting(self):
        from polyhost._version import __protocol__, __version__
        out = io.StringIO()
        with mock.patch.object(polyctl, "connect",
                               side_effect=AssertionError("must not connect")), \
                contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as cm:
            polyctl.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(out.getvalue().strip(),
                         f"polyctl {__version__} (protocol {__protocol__})")


class ImportGuardTest(unittest.TestCase):
    def test_cli_imports_without_pyqt5(self):
        import subprocess
        code = ("import sys; sys.modules['PyQt5'] = None; "
                "import polyhost.cli.polyctl; print('ok')")
        proc = subprocess.run([sys.executable, "-c", code],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0,
                         msg=f"stdout={proc.stdout!r} stderr={proc.stderr!r}")
        self.assertIn("ok", proc.stdout)


class MacroScriptTest(unittest.TestCase):
    """`--script` is how chords and pauses are written from the command line -- the
    plain `--text` form can only ever produce characters."""

    _LIST = {"count": 1, "label_len": 12, "capacity": 2267, "used": 9, "macros": [
        {"id": 0, "label": "sel", "bytes": 9, "text": None, "style": 0, "icon": 0,
         "steps": [{"kind": "down", "code": 0xE0, "ms": 0},
                   {"kind": "tap", "code": 0x04, "ms": 0},
                   {"kind": "up", "code": 0xE0, "ms": 0}]}]}

    def test_a_script_is_sent_as_STEPS_not_as_text(self):
        rc, out, err, server = run_main(
            ["macro", "set", "0", "--script", "{+KC_LCTL}{KC_A}{-KC_LCTL}"],
            {protocol.M_MACRO_SET: [True, "ok"]})
        self.assertEqual(rc, 0, err)
        params = dict(server.received)[protocol.M_MACRO_SET]
        self.assertEqual(params["steps"],
                         [{"kind": "down", "code": 0xE0, "ms": 0},
                          {"kind": "tap", "code": 0x04, "ms": 0},
                          {"kind": "up", "code": 0xE0, "ms": 0}])
        self.assertNotIn("text", params)

    def test_a_bad_script_is_refused_LOCALLY_and_writes_nothing(self):
        """Parsed before the call, so the error names the offending token -- the daemon
        would only be able to refuse a body it could not explain. And a refused macro
        must not have half-written itself first.
        """
        rc, out, err, server = run_main(
            ["macro", "set", "0", "--script", "{KC_WAT}"],
            {protocol.M_MACRO_SET: [True, "ok"]})
        self.assertEqual(rc, 1)
        self.assertIn("KC_WAT", err)
        self.assertNotIn(protocol.M_MACRO_SET, [m for m, _ in server.received])

    def test_text_and_script_together_are_refused(self):
        """Both set the body, so obeying one silently would discard the other."""
        rc, out, err, server = run_main(
            ["macro", "set", "0", "--text", "hi", "--script", "{KC_A}"],
            {protocol.M_MACRO_SET: [True, "ok"]})
        self.assertEqual(rc, 1)
        self.assertIn("pass one", err)
        self.assertNotIn(protocol.M_MACRO_SET, [m for m, _ in server.received])

    def test_get_prints_a_script_you_can_paste_back(self):
        """The numbered rows say what the macro is; only the script says it in a form
        `--script` accepts."""
        rc, out, err, _ = run_main(["macro", "get", "0"],
                                    {protocol.M_MACRO_LIST: self._LIST})
        self.assertEqual(rc, 0, err)
        self.assertIn("script: {+KC_LEFT_CTRL}{KC_A}{-KC_LEFT_CTRL}", out)
        self.assertIn("down", out)      # the rows are still there



class AssistantCommandTest(unittest.TestCase):
    """polyctl assistant changes / forget: the user's side of the undo log."""

    class _Client:
        def __init__(self, replies):
            self.replies, self.calls = replies, []

        def call(self, method, params=None):
            self.calls.append((method, params))
            return self.replies.get(method)

    def _run(self, argv, replies):
        client = self._Client(replies)
        args = polyctl.build_parser().parse_args(argv)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = args.func(client, args)
        return code, out.getvalue(), err.getvalue(), client.calls

    def test_forget_one_group_or_all(self):
        reply = {protocol.M_ASSISTANT_FORGET: {"forgotten": 2}}
        code, out, _, calls = self._run(["assistant", "forget", "3"], reply)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [(protocol.M_ASSISTANT_FORGET, {"group": 3})])
        self.assertIn("forgot 2", out)
        _, _, _, calls = self._run(["assistant", "forget", "--all"], reply)
        self.assertEqual(calls, [(protocol.M_ASSISTANT_FORGET, {"group": None})])

    def test_forget_needs_exactly_one_of_group_and_all(self):
        for argv in (["assistant", "forget"], ["assistant", "forget", "3", "--all"]):
            code, _, err, calls = self._run(argv, {})
            self.assertEqual((code, calls), (2, []))
            self.assertIn("--all", err)

    def test_changes_lists_groups_newest_first(self):
        changes = [{"group": 1, "time": 0, "kind": "key"}, {"group": 1, "time": 0, "kind": "key"},
                   {"group": 2, "time": 0, "kind": "macro"}]
        _, out, _, _ = self._run(["assistant", "changes"],
                                 {protocol.M_ASSISTANT_CHANGES: {"changes": changes}})
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("group 2"), out)
        self.assertIn("2 change(s): key", lines[1])


class RpcCallTimeoutTest(unittest.TestCase):
    """RpcClient.call(timeout=...): gives up when no reply comes, and stays usable."""

    def setUp(self):
        client_conn, self.server = Pipe()
        protocol.send_message(self.server, protocol.make_notification(
            protocol.HELLO, protocol.hello_params("9.9.9")))
        self.client = polyctl.RpcClient(client_conn)

    def tearDown(self):
        self.client.close()
        self.server.close()

    def _call_bounded(self, *args, limit=5.0, client=None, **kw):
        """Run client.call on a thread. A regression that waits for ever then fails here
        after `limit` s instead of hanging the suite. Returns (outcome, finished)."""
        box = []

        def run():
            try:
                box.append((client or self.client).call(*args, **kw))
            except Exception as exc:  # noqa: BLE001 - the test inspects it
                box.append(exc)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(limit)
        return (box[0] if box else None), not thread.is_alive()

    def test_a_reply_in_time_is_returned(self):
        protocol.send_message(self.server, protocol.make_response(1, {"ok": True}))
        self.assertEqual(self.client.call(protocol.M_STATUS_GET, timeout=2), {"ok": True})

    def test_no_reply_raises_unavailable_after_the_timeout(self):
        started = time.monotonic()
        outcome, finished = self._call_bounded(protocol.M_STATUS_GET, timeout=0.2)
        waited = time.monotonic() - started
        self.assertTrue(finished, "call did not give up")
        self.assertIsInstance(outcome, polyctl.RpcError)
        self.assertEqual(outcome.code, protocol.ERR_UNAVAILABLE)
        self.assertIn("did not answer", outcome.message)
        self.assertGreaterEqual(waited, 0.15)
        self.assertLess(waited, 2.0)

    def test_the_late_reply_is_skipped_by_the_next_call(self):
        with self.assertRaises(polyctl.RpcError):
            self.client.call("a", timeout=0.1)         # request id 1, never answered in time
        protocol.send_message(self.server, protocol.make_response(1, "late"))
        protocol.send_message(self.server, protocol.make_response(2, "second"))
        self.assertEqual(self.client.call("b", timeout=2), "second")

    def test_events_do_not_extend_the_deadline(self):
        stop = threading.Event()

        def chatter():
            while not stop.is_set():
                try:
                    protocol.send_message(self.server, protocol.make_event("tick", {}))
                except OSError:
                    return
                time.sleep(0.03)
        thread = threading.Thread(target=chatter, daemon=True)
        thread.start()
        try:
            started = time.monotonic()
            outcome, finished = self._call_bounded(protocol.M_STATUS_GET, timeout=0.3,
                                                   limit=3.0)
            self.assertTrue(finished, "events kept the call waiting past its deadline")
            self.assertIsInstance(outcome, polyctl.RpcError)
            self.assertLess(time.monotonic() - started, 1.5)
        finally:
            stop.set()
            thread.join(2)

    def test_a_queue_that_never_empties_does_not_extend_the_deadline(self):
        """poll() is true while any message is waiting, so a connection that always has
        one ready (events, none of them the reply) must still hit the deadline."""
        hello = json.dumps(protocol.make_notification(
            protocol.HELLO, protocol.hello_params("9.9.9"))).encode()
        event = json.dumps(protocol.make_event("tick", {})).encode()

        class Busy:
            def __init__(self):
                self.sent = 0

            def send_bytes(self, data):
                self.sent += 1

            def poll(self, timeout=None):
                return True             # always something to read

            def recv_bytes(self):
                if self.sent == 0:
                    return hello
                time.sleep(0.02)
                return event
        client = polyctl.RpcClient(Busy())
        started = time.monotonic()
        outcome, finished = self._call_bounded("m", timeout=0.15, limit=3.0, client=client)
        self.assertTrue(finished, "queued events kept the call waiting past its deadline")
        self.assertIsInstance(outcome, polyctl.RpcError)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_without_a_timeout_the_connection_needs_no_poll(self):
        """The CLI waits for ever and its test fakes have no poll()."""
        class Conn:
            def __init__(self):
                self.out = []

            def send_bytes(self, data):
                self.out.append(data)

            def recv_bytes(self):
                if len(self.out) == 0:
                    return protocol_hello
                return json.dumps(protocol.make_response(1, "x")).encode()
        protocol_hello = json.dumps(protocol.make_notification(
            protocol.HELLO, protocol.hello_params("9.9.9"))).encode()
        client = polyctl.RpcClient(Conn())
        self.assertEqual(client.call("m"), "x")


if __name__ == "__main__":
    unittest.main()
