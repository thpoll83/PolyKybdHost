"""RemoteCore — the GUI-as-socket-client adapter (headless-core H4a).

Drives a real ControlServer (backed by a tiny fake core) over the actual
wire protocol and checks that RemoteCore: caches status into its properties,
maps method calls to RPC + the (ok, payload) contract, fans server-pushed
events to local observers (keeping the cache fresh), and synthesizes a
disconnect on EOF. No Qt anywhere.
"""
import logging
import os
import sys
import tempfile
import threading
import time
import unittest

import unittest.mock as mock

from polyhost.cli import polyctl
from polyhost.client import remote_core
from polyhost.client.remote_core import RemoteCore
from polyhost.server.control_server import ControlServer


class FakeCore:
    def __init__(self):
        self._obs = []
        self.calls = []
        self.paused = False

    def subscribe(self, cb):
        self._obs.append(cb)

    def emit(self, name, payload):
        for cb in list(self._obs):
            cb(name, payload)

    def get_status(self):
        return {"connected": True, "device_present": True, "paused": False,
                "fw_version": "0.8.0", "current_lang": "enUS"}

    def list_languages(self):
        return ["enUS", "deDE"]

    def mock_keycaps(self, modifier=0):
        self.calls.append(("mock_keycaps", modifier))
        return True, {"modifier": modifier, "images": {"4": "AAA="}, "base_layer": {"0,0": 41}}

    def set_language(self, lang):
        self.calls.append(("set_language", lang))
        return (True, lang)

    def set_brightness(self, value):
        return (True, int(value))

    def send_overlay_data(self, files):
        self.calls.append(("send", list(files)))
        return True

    def flash_firmware(self, path, apply=False):
        self.calls.append(("flash", path, apply))
        return (True, {"queued": True, "apply": bool(apply)})

    def set_paused(self, paused):
        self.paused = bool(paused)

    def get_fw_version(self):
        return "0.8.0"

    def settings_list(self):
        return {"brightness": 25, "unicode_send_composition_mode": True}

    def reset_dynamic_keymap(self):
        return (True, "reset")

    def activate_bootloader(self):
        return (True, {"queued": True})

    def send_overlay_mapping(self, mapping):
        self.calls.append(("send_overlay_mapping", mapping))
        return (True, "mapped")

    def set_idle_timeout(self, value):
        self.calls.append(("set_idle_timeout", value))
        return (True, None)

    def get_idle_timeout(self):
        self.calls.append(("get_idle_timeout",))
        return (True, (5, 300))

    def refresh_daylight_brightness(self):
        self.calls.append(("refresh_daylight_brightness",))
        return (True, "queued")

    def sync_fontpack(self, force=False):
        self.calls.append(("sync_fontpack", bool(force)))
        return (True, {"queued": True, "force": bool(force)})

    def fontpack_bundle_status(self):
        self.calls.append(("fontpack_bundle_status",))
        return (True, {"shipped": True, "bundles": [
            {"id": "symbol", "index": 0, "device_version": 4,
             "shipped_version": 5, "stale": True},
            {"id": "emoji", "index": 5, "device_version": 1,
             "shipped_version": 1, "stale": False}]})


def _addr():
    return os.path.join(tempfile.mkdtemp(prefix="polyrc_"), "ctl.sock")


def _quiet():
    lg = logging.getLogger("test.remotecore")
    lg.addHandler(logging.NullHandler())
    lg.propagate = False
    return lg


def _wait(pred, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@unittest.skipIf(sys.platform == "win32", "UDS-based control socket test")
class TestRemoteCore(unittest.TestCase):

    def setUp(self):
        self.core = FakeCore()
        self.addr, self.key = _addr(), b"k"
        self.srv = ControlServer(self.core, "9.9.9", _quiet(),
                                 address=self.addr, authkey=self.key)
        self.srv.start()
        self.rc = RemoteCore(polyctl.connect(self.addr, self.key),
                             polyctl.connect(self.addr, self.key), _quiet(),
                             address=self.addr, authkey=self.key)

    def tearDown(self):
        try:
            self.rc.shutdown()
        finally:
            self.srv.stop()

    def test_status_cached_into_properties(self):
        self.assertTrue(self.rc.connected)
        self.assertTrue(self.rc.device_present)
        self.assertFalse(self.rc.paused)
        self.assertEqual(self.rc.kb_sw_version, "0.8.0")

    def test_set_language_dispatches_and_unwraps(self):
        ok, payload = self.rc.set_language("deDE")
        self.assertTrue(ok)
        self.assertEqual(payload, "deDE")
        self.assertIn(("set_language", "deDE"), self.core.calls)

    def test_overlay_send_returns_queued_bool(self):
        self.assertTrue(self.rc.send_overlay_data(["a.png"]))
        self.assertIn(("send", ["a.png"]), self.core.calls)

    def test_overlay_send_keeps_the_underlay_mark_across_the_socket(self):
        # A browser's file under a website's (handler/common.Underlay) is drawn
        # dimmed; JSON carries only plain strings, so the mark travels beside them.
        from polyhost.handler.common import Underlay
        self.assertTrue(self.rc.send_overlay_data([Underlay("browser.png"), "site.png"]))
        sent = [c for c in self.core.calls if c[0] == "send"][-1][1]
        self.assertEqual(sent, ["browser.png", "site.png"])
        self.assertEqual([getattr(f, "underlay", False) for f in sent], [True, False])

    def test_overlay_send_takes_one_name_as_one_file(self):
        self.assertTrue(self.rc.send_overlay_data("sublime_mac.mods.png"))
        self.assertIn(("send", ["sublime_mac.mods.png"]), self.core.calls)

    def test_flash_firmware_dispatch(self):
        ok, payload = self.rc.flash_firmware("fw.bin", apply=True)
        self.assertTrue(ok)
        self.assertEqual(payload, {"queued": True, "apply": True})
        self.assertIn(("flash", "fw.bin", True), self.core.calls)

    def test_settings_list_round_trips(self):
        settings = self.rc.settings_list()
        self.assertEqual(settings.get("brightness"), 25)
        self.assertTrue(settings.get("unicode_send_composition_mode"))

    def test_command_methods_round_trip(self):
        ok, msg = self.rc.reset_dynamic_keymap()
        self.assertTrue(ok)
        self.assertEqual(msg, "reset")
        ok, payload = self.rc.activate_bootloader()
        self.assertTrue(ok)
        self.assertEqual(payload, {"queued": True})
        ok, _ = self.rc.send_overlay_mapping({4: 5})
        self.assertTrue(ok)
        # Keys cross JSON as strings; the daemon-side core coerces them back.
        self.assertIn(("send_overlay_mapping", {"4": 5}), self.core.calls)

    def test_idle_timeout_is_mirrored_over_rpc(self):
        """Daemon-by-default makes the tray an RPC client, so a core method with no
        RemoteCore mirror is missing for every normal user and present only for the
        developer running in-process. The tuple also has to survive JSON, which has
        no tuples — it arrives as a list, and callers index it."""
        ok, _ = self.rc.set_idle_timeout(2)
        self.assertTrue(ok)
        self.assertIn(("set_idle_timeout", 2), self.core.calls)
        ok, value = self.rc.get_idle_timeout()
        self.assertTrue(ok)
        self.assertEqual(list(value), [5, 300])

    def test_the_mock_board_view_works_as_a_client(self):
        """The board view replaced an in-process-only bitmap dump; under
        daemon-by-default it must reach the daemon's mock over RPC."""
        ok, payload = self.rc.mock_keycaps(2)
        self.assertTrue(ok)
        self.assertIn(("mock_keycaps", 2), self.core.calls)
        self.assertEqual(payload["images"], {"4": "AAA="})
        self.assertEqual(payload["base_layer"], {"0,0": 41})

    def test_back_to_automatic_brightness_reaches_the_daemon(self):
        """The tray's way out of a manual preset. It MUST run in the daemon: the
        daemon owns the device and the daylight setting it decides from."""
        ok, payload = self.rc.refresh_daylight_brightness()
        self.assertTrue(ok)
        self.assertEqual(payload, "queued")
        self.assertIn(("refresh_daylight_brightness",), self.core.calls)

    def test_fontpack_bundle_status_mirrored(self):
        """Feeds the self-labelling "Keyboard fonts" row in the Updates menu —
        without this mirror the client GUI could not tell stale from current."""
        ok, info = self.rc.fontpack_bundle_status()
        self.assertTrue(ok)
        self.assertTrue(info["shipped"])
        self.assertEqual([b["id"] for b in info["bundles"] if b["stale"]], ["symbol"])
        self.assertIn(("fontpack_bundle_status",), self.core.calls)

    def test_sync_fontpack_mirrors_the_force_flag(self):
        """The tray's force re-flash is only reachable in client mode through this
        mirror — dropping the flag would silently downgrade it to a version-gated
        sync, i.e. a no-op on exactly the bundle that needs re-sending."""
        ok, payload = self.rc.sync_fontpack()
        self.assertTrue(ok)
        self.assertIn(("sync_fontpack", False), self.core.calls)
        ok, payload = self.rc.sync_fontpack(force=True)
        self.assertTrue(ok)
        self.assertTrue(payload["force"])
        self.assertIn(("sync_fontpack", True), self.core.calls)

    def test_request_host_shutdown_acks(self):
        # The "Quit & stop daemon" menu entry drives this: the control server
        # replies before tearing down, so the client gets a clean ack.
        result = self.rc.request_host_shutdown()
        self.assertEqual(result, {"shutting_down": True})

    def test_event_fanout_and_cache_refresh(self):
        seen = []
        self.rc.subscribe(lambda n, p: seen.append((n, p)))
        self.core.emit("status_changed", {"connected": False, "device_present": False})
        self.assertTrue(_wait(lambda: any(n == "status_changed" for n, _ in seen)))
        self.assertFalse(self.rc.connected)        # cache updated from the event

    def test_a_flashed_firmware_version_reaches_the_client(self):
        """The update check reads kb_sw_version. Seeded once from status.get, it
        kept the pre-flash version, and the tray offered the update it had just
        installed again on every check."""
        self.assertEqual(self.rc.kb_sw_version, "0.8.0")
        self.core.emit("status_changed", {"connected": True, "device_present": True,
                                          "fw_version": "0.9.0"})
        self.assertTrue(_wait(lambda: self.rc.kb_sw_version == "0.9.0"))

    def test_dropped_rpc_connection_degrades_and_reconnects(self):
        # Simulate a transient transport drop: close the underlying request
        # connection out from under the call. The GUI must NOT see a raw
        # EOFError/OSError — _device maps it to (False, msg) — and the pipe
        # must be rebuilt so the next call succeeds against the live daemon.
        self.rc._rpc._conn.close()
        ok, msg = self.rc.set_language("deDE")
        self.assertFalse(ok)                       # degraded, not crashed
        self.assertIsInstance(msg, str)
        # The next call works again (pipe was transparently re-established).
        ok2, payload2 = self.rc.set_language("enUS")
        self.assertTrue(ok2)
        self.assertEqual(payload2, "enUS")


class _StallingCore(FakeCore):
    """A core whose set_language does not answer until the test lets it."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()

    def set_language(self, lang):
        self.release.wait(5.0)
        return super().set_language(lang)


class TestRpcTimeout(unittest.TestCase):
    """A daemon that stalls must not hold the GUI thread (and the RPC lock) for ever."""

    def setUp(self):
        self.core = _StallingCore()
        self.addr, self.key = _addr(), b"k"
        self.srv = ControlServer(self.core, "9.9.9", _quiet(),
                                 address=self.addr, authkey=self.key)
        self.srv.start()
        self.rc = RemoteCore(polyctl.connect(self.addr, self.key),
                             polyctl.connect(self.addr, self.key), _quiet(),
                             address=self.addr, authkey=self.key)

    def tearDown(self):
        self.core.release.set()
        try:
            self.rc.shutdown()
        finally:
            self.srv.stop()

    def test_a_stalled_call_gives_up_and_the_next_call_works(self):
        rpc_before = self.rc._rpc
        with mock.patch.object(remote_core, "RPC_TIMEOUT_S", 0.3):
            started = time.monotonic()
            ok, msg = self.rc.set_language("deDE")
            waited = time.monotonic() - started
        self.assertFalse(ok)
        self.assertIn("did not answer", msg)
        self.assertGreaterEqual(waited, 0.25)
        self.assertLess(waited, 2.0)
        # A timeout is not a dropped pipe: no reconnect, so the late reply is skipped
        # by the next call on the same connection instead.
        self.assertIs(self.rc._rpc, rpc_before)
        self.core.release.set()
        ok2, payload2 = self.rc.set_language("enUS")
        self.assertTrue(ok2)
        self.assertEqual(payload2, "enUS")

    def test_the_lock_is_free_after_a_timeout(self):
        with mock.patch.object(remote_core, "RPC_TIMEOUT_S", 0.3):
            self.rc.set_language("deDE")
        self.assertTrue(self.rc._rpc_lock.acquire(timeout=0.1))
        self.rc._rpc_lock.release()


class TestRpcTimeoutChoice(unittest.TestCase):
    """Which timeout each method gets, and how it relates to the daemon's own bounds."""

    def _timeouts(self, method):
        seen = []

        class Rpc:
            def call(self, m, params=None, timeout=None):
                seen.append(timeout)
                return {}
        rc = RemoteCore.__new__(RemoteCore)
        rc._rpc = Rpc()
        rc._rpc_lock = threading.RLock()
        rc._rpc_call(method)
        return seen[0]

    def test_a_plain_call_gets_the_default(self):
        from polyhost.server import protocol as p
        self.assertEqual(self._timeouts(p.M_LANG_SET), remote_core.RPC_TIMEOUT_S)

    def test_the_network_calls_get_the_long_timeout(self):
        from polyhost.server import protocol as p
        for method in (p.M_UPDATE_CHECK, p.M_UPDATE_INSTALL,
                       p.M_AGENTS_CLOUD_CONNECT, p.M_AGENTS_CLOUD_JOIN,
                       p.M_AGENTS_CLOUD_DISCONNECT, p.M_AGENTS_FORGET,
                       p.M_AGENTS_FORGET_INACTIVE):
            self.assertIn(method, remote_core.LONG_RPC_METHODS)
            self.assertEqual(self._timeouts(method), remote_core.RPC_LONG_TIMEOUT_S)
        self.assertEqual(len(remote_core.LONG_RPC_METHODS), 7)

    def test_a_user_language_write_fits_its_timeout(self):
        from polyhost.core.poly_core import PolyCore
        from polyhost.server import protocol as p
        for method in (p.M_ULANG_DEFINE, p.M_ULANG_CLEAR):
            self.assertEqual(self._timeouts(method), remote_core.RPC_USER_LANG_TIMEOUT_S)
        # Before the write: the info report twice, the legends and the outputs. After a
        # failed write: the info report again.
        self.assertGreaterEqual(remote_core.RPC_USER_LANG_TIMEOUT_S,
                                5 * PolyCore.DEVICE_CALL_TIMEOUT + PolyCore.USER_LANG_WRITE_TIMEOUT)

    def test_the_values_stay_above_what_the_daemon_takes(self):
        from polyhost.core.poly_core import PolyCore
        from polyhost.services.agents import cloud_relay
        # A device call has answered, or reported its own timeout, within
        # DEVICE_CALL_TIMEOUT; the client must not give up before that.
        self.assertGreaterEqual(remote_core.RPC_TIMEOUT_S, 2 * PolyCore.DEVICE_CALL_TIMEOUT)
        self.assertGreaterEqual(remote_core.RPC_LONG_TIMEOUT_S,
                                cloud_relay.HTTP_TIMEOUT_S + 5)


class _FakeRpc:
    def __init__(self, status):
        self._status = status

    def call(self, method, params=None, timeout=None):
        from polyhost.server import protocol as p
        return dict(self._status) if method == p.M_STATUS_GET else {}

    def close(self):
        pass


class _FakeEvt:
    """Event connection whose stream ends (EOF) only once the test releases it
    — lets us observe the synthesized disconnect deterministically, without the
    same-process socket-close-doesn't-wake-a-blocked-read quirk."""

    def __init__(self):
        self.released = threading.Event()

    def subscribe_events(self):
        pass

    def events(self):
        self.released.wait(3.0)   # block, then end the stream (EOF)
        return
        yield                     # noqa — makes this a generator

    def close(self):
        pass


@unittest.skipIf(sys.platform == "win32", "UDS-based control socket test")
class TestRemoteCoreDeferredConnect(unittest.TestCase):
    """connect_deferred must return immediately (tray appears now) and connect on
    a background thread once the daemon binds its socket — daemon-by-default
    spawns the daemon, which takes a moment to come up."""

    def test_connects_in_background_once_endpoint_is_live(self):
        addr, key = _addr(), b"k"
        # No server yet: the deferred core comes back disconnected, retrying.
        rc = RemoteCore.connect_deferred(_quiet(), address=addr, authkey=key)
        try:
            self.assertFalse(rc.connected)
            seen = []
            rc.subscribe(lambda n, p: seen.append((n, p)))
            # Bring the daemon up after the GUI is already constructed.
            srv = ControlServer(FakeCore(), "9.9.9", _quiet(), address=addr, authkey=key)
            srv.start()
            try:
                self.assertTrue(_wait(lambda: rc.connected, timeout=5.0))
                # The first render is pushed as a status_changed once attached.
                self.assertTrue(_wait(lambda: any(
                    n == "status_changed" and (p or {}).get("connected")
                    for n, p in seen), timeout=5.0))
            finally:
                srv.stop()
        finally:
            rc.shutdown()

    def test_shutdown_while_still_connecting_is_clean(self):
        # Never bring a server up; shutting down must stop the retry loop without
        # raising (sockets are still None at this point).
        rc = RemoteCore.connect_deferred(_quiet(), address=_addr(), authkey=b"k")
        self.assertFalse(rc.connected)
        rc.shutdown()  # must not raise


class TestRemoteCorePumpEOF(unittest.TestCase):
    """The pump must synthesize a disconnect when the event stream ends (the
    daemon vanished), so the GUI greys out instead of hanging."""

    def test_synthesizes_disconnect_on_stream_end(self):
        evt = _FakeEvt()
        rc = RemoteCore(_FakeRpc({"connected": True, "device_present": True}),
                        evt, _quiet())
        seen = []
        rc.subscribe(lambda n, p: seen.append((n, p)))
        self.assertTrue(rc.connected)
        evt.released.set()        # event stream ends -> synthesize disconnect
        self.assertTrue(_wait(lambda: any(
            n == "status_changed" and (p or {}).get("connected") is False
            for n, p in seen)))
        self.assertFalse(rc.connected)



class _OneEventEvt(_FakeEvt):
    """Delivers one regional_mask event, then waits for release like _FakeEvt."""

    def events(self):
        yield "regional_mask", {"mask": 0x5}
        self.released.wait(3.0)


class TestRemoteCoreRegionalMask(unittest.TestCase):
    def test_a_regional_mask_event_is_kept_in_the_status(self):
        # The tray may subscribe after the event; it reads the status then.
        evt = _OneEventEvt()
        rc = RemoteCore(_FakeRpc({"connected": True, "regional_mask": 0}), evt, _quiet())
        self.assertTrue(_wait(lambda: rc.status_snapshot().get("regional_mask") == 0x5))
        evt.released.set()


if __name__ == "__main__":
    unittest.main()
