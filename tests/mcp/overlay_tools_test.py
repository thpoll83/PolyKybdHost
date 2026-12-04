"""MCP version 2: overlay sets and drawn keys, against the mock keyboard through a
real ControlServer (docs/mcp-server-plan.md, version 2), and the core's handling of
the user's "*" set."""
import base64
import os
import pathlib
import shutil
import tempfile
import threading
import unittest
import unittest.mock as mock

from polyhost.cli import polyctl
from polyhost.core.poly_core import PolyCore
from polyhost.handler.common import OverlayCommand
from polyhost.mcp import tools
from polyhost.mcp.server import McpServer
from polyhost.server import protocol as p
from polyhost.server.control_server import ControlServer
from polyhost.services import user_overlays
from polyhost.settings import PolySettings

BOX = [{"rect": [0, 0, 72, 40]}]


class OverlayToolsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="polykybd-uo-")
        real_get = PolySettings.get
        values = {"dev_mock_primary": True, "dev_mock_protocol": 0, "dev_force_hid_link": False,
                  p.MCP_SETTING: True, "generic_overlays_enabled": False}
        cls._patches = [
            mock.patch.object(PolySettings, "get",
                              lambda s, name: values[name] if name in values else real_get(s, name)),
            mock.patch.object(PolySettings, "save", lambda *a, **k: True),
            mock.patch.object(PolyCore, "_compute_daylight_value", lambda self: 20),
            mock.patch.object(user_overlays, "root_dir", lambda: cls.root),
        ]
        for patch in cls._patches:
            patch.start()
        cls.core = PolyCore(mock.MagicMock(), start_worker=False)
        cls.core.worker.start()
        cls.core.apply_reconnect(cls.core._reconnect_probe(threading.Event()))
        cls.tmp = tempfile.mkdtemp(prefix="polykybd-mcp-")
        cls.address = os.path.join(cls.tmp, "ctl.sock")
        cls.server = ControlServer(cls.core, "test", mock.MagicMock(),
                                   address=cls.address, authkey=b"mcp-test")
        cls.server.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.core.shutdown()
        for patch in cls._patches:
            patch.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        for s in user_overlays.list_sets(self.root):
            user_overlays.remove_set(s["app"], self.root)
        self.link = tools.HostLink(lambda: polyctl.connect(self.address, b"mcp-test"))
        self.addCleanup(self.link.close)

    def run_tool(self, name, **arguments):
        result, error = tools.call_tool(self.link, name, arguments)
        self.assertIsNone(error, f"{name}: {error}")
        self.assertLessEqual(set(result), tools.RESULT_FIELDS[name], name)
        return result

    def test_draw_a_physical_key_for_one_app(self):
        done = self.run_tool("draw_key", app="Blender", key="L:1.1", drawing=BOX, legend=False)
        self.assertEqual(done["key"], "KC_ESCAPE")
        self.assertEqual(done["shows_on"], ["L:1.1"])
        self.assertFalse(done["legend"])
        self.assertEqual(self.run_tool("list_user_overlays")["sets"],
                         [{"app": "blender", "keys": 1}])
        # The core laid it over the shipped Blender entry, last in the list.
        key = [k for k in self.core.mapping if "blender" in k.split(",")][0]
        self.assertTrue(str(self.core.mapping[key]["overlay"][-1]).endswith("user_blender.mods.png"))
        self.assertIsNotNone(self.core._pending_mapping)

    def test_a_keycode_on_two_keys_names_both(self):
        done = self.run_tool("draw_key", app="*", key={"base": "KC_ESC"}, drawing=BOX)
        self.assertEqual(done["shows_on"], ["L:1.1"])
        done = self.run_tool("draw_key", app="*", key="L:6.5", drawing=BOX)
        self.assertEqual(done["shows_on"], ["L:6.5", "R:6.5"])     # both space bars
        self.assertEqual(len(user_overlays.star_files(self.root)), 1)

    def test_draw_key_adds_and_create_overlay_replaces(self):
        self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX)
        self.run_tool("draw_key", app="x", key="KC_W", drawing=BOX, mods=["CTRL"])
        self.assertEqual(self.run_tool("list_user_overlays")["sets"], [{"app": "x", "keys": 2}])
        made = self.run_tool("create_overlay", app="x",
                             bindings=[{"key": "KC_E", "drawing": BOX}])
        self.assertEqual(made["placed"], [{"key": "KC_E", "mods": [], "legend": True}])
        self.assertEqual(self.run_tool("list_user_overlays")["sets"], [{"app": "x", "keys": 1}])

    def test_draw_key_reports_the_modifiers_it_wrote(self):
        self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX)
        done = self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX, mods=["CTRL"])
        self.assertEqual(done["mods"], ["CTRL"])

    def test_concurrent_merges_lose_no_binding(self):
        keys = ["KC_Q", "KC_W", "KC_E", "KC_R", "KC_T", "KC_Y"]
        threads = [threading.Thread(target=self.core.user_overlay_set,
                                    args=("x", [{"key": k, "drawing": BOX}]),
                                    kwargs={"merge": True}) for k in keys]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(len(user_overlays.load_set("x", self.root)["bindings"]), len(keys))

    def test_the_mapping_is_rebuilt_while_the_write_still_holds_the_lock(self):
        # Two edits then publish their mappings in the order they wrote their sets.
        held = []
        rebuild = self.core._apply_user_overlays
        def record():
            held.append(self.core._user_overlay_lock.locked())
            rebuild()
        self.core._apply_user_overlays = record
        self.core.user_overlay_set("x", [{"key": "KC_Q", "drawing": BOX}], merge=True)
        self.core.user_overlay_clear("x", "KC_Q")
        self.core.user_overlay_clear("x", "KC_Q")      # removes nothing: no rebuild
        self.assertEqual(held, [True, True])

    def test_clear_key_and_delete_overlay(self):
        self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX)
        self.run_tool("draw_key", app="x", key="KC_W", drawing=BOX)
        self.assertTrue(self.run_tool("clear_key", app="x", key="KC_Q")["removed"])
        self.assertFalse(self.run_tool("clear_key", app="x", key="KC_Q")["removed"])
        self.assertTrue(self.run_tool("delete_overlay", app="x")["removed"])
        self.assertEqual(self.run_tool("list_user_overlays")["sets"], [])

    def test_preview_is_a_png_image_item(self):
        self.run_tool("draw_key", app="blender", key="L:1.1", drawing=BOX)
        server = McpServer(self.link)
        reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "preview_overlay",
                                          "arguments": {"app": "blender"}}})
        content = reply["result"]["content"]
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["mimeType"], "image/png")
        self.assertTrue(base64.b64decode(content[0]["data"]).startswith(b"\x89PNG"))
        self.assertNotIn("image", content[1]["text"])

    def test_preview_draws_the_keycodes_of_the_layer_asked_for(self):
        from polyhost.services import overlay_preview
        seen = []
        real = overlay_preview.render_board

        def capture(files, buffer, mod):
            seen.append(list(buffer))
            return real(files, buffer, mod)

        # Layer 1: one transparent key and one key of its own.
        for col, code in ((0, 1), (1, 4)):
            self.assertTrue(self.core.keymap_set(1, 0, col, code)[0])
            self.addCleanup(self.core.keymap_set, 1, 0, col, 0)
        ok, full = self.core.keymap_buffer()
        self.assertTrue(ok)
        rows, cols = self.core._matrix()
        with mock.patch.object(overlay_preview, "render_board", capture):
            self.assertEqual(self.run_tool("preview_overlay", app="x")["layer"], 0)
            self.assertEqual(self.run_tool("preview_overlay", app="x", layer=1)["layer"], 1)
        cells = rows * cols
        self.assertEqual(seen[0], list(full[:cells]))
        # Layer 1 as the keyboard shows it: a transparent key shows the layer-0 key.
        want = [full[i] if full[cells + i] == 1 else full[cells + i] for i in range(cells)]
        self.assertEqual(seen[1], want)
        self.assertEqual(seen[1][0], full[0])        # transparent: the layer-0 key
        self.assertEqual(seen[1][1], 4)              # its own key stays
        count = self.core.keymap_layer_count()[1]
        with mock.patch.object(self.core, "keymap_default_layer",
                               return_value=(False, "no reply")):
            result, error = tools.call_tool(self.link, "preview_overlay",
                                            {"app": "x", "layer": 1})
        self.assertIsNone(result)
        self.assertIn("no reply", error)
        for layer in (count, -1):
            result, error = tools.call_tool(self.link, "preview_overlay",
                                            {"app": "x", "layer": layer})
            self.assertIsNone(result)
            self.assertIn("layer", error)

    def test_list_overlay_keys_and_find_icons(self):
        keys = {k["keycode"]: k["on_layer_0"] for k in self.run_tool("list_overlay_keys")["keys"]}
        self.assertEqual(keys["KC_ESCAPE"], ["L:1.1"])
        self.assertEqual(keys["KC_F5"], [])      # only on another layer: still drawable
        self.assertEqual(len(keys), 90)
        self.assertNotIn("MO(5)", keys)
        self.assertTrue(self.run_tool("find_icons", query="copy")["icons"])

    def test_follow_key_draws_on_one_physical_key_even_a_layer_key(self):
        # L:1.3 sends MO(5): no keycode image can reach it, a physical-key one can.
        done = self.run_tool("draw_key", app="*", key="L:1.3", follow="key", drawing=BOX,
                             legend=False)
        self.assertEqual((done["key"], done["shows_on"]), ("L:1.3", ["L:1.3"]))
        bindings = user_overlays.load_set("*", self.root)["bindings"]
        self.assertEqual(bindings[0]["follow"], "key")
        self.assertTrue(any(f.endswith(".keys.png") for f in user_overlays.star_files(self.root)))
        result, error = tools.call_tool(self.link, "preview_overlay", {"app": "*"})
        self.assertIsNone(error)
        self.assertTrue(result["image"])
        self.assertTrue(self.run_tool("clear_key", app="*", key="L:1.3", follow="key")["removed"])
        self.assertEqual(user_overlays.list_sets(self.root), [])

    def test_clear_key_takes_every_reference_form_draw_key_takes(self):
        self.run_tool("draw_key", app="*", key="L:1.1", follow="key", drawing=BOX)
        table = tools._table(self.link)
        row, col = next(pos for pos, name in table.by_pos.items() if name == "L:1.1")
        done = self.run_tool("clear_key", app="*", key={"row": row, "col": col}, follow="key")
        self.assertEqual((done["key"], done["removed"]), ("L:1.1", True))

    def test_clear_key_refuses_an_unknown_follow_and_removes_nothing(self):
        self.run_tool("draw_key", app="*", key="KC_Q", drawing=BOX)
        for follow in ("keys", "", None):
            result, error = tools.call_tool(self.link, "clear_key",
                                            {"app": "*", "key": "KC_Q", "follow": follow})
            self.assertIsNone(result, follow)
            self.assertIn("follow", error)
        self.assertEqual(len(user_overlays.load_set("*", self.root)["bindings"]), 1)

    def test_a_physical_clear_takes_the_same_limits_as_the_physical_draw(self):
        self.run_tool("draw_key", app="*", key="L:1.1", follow="key", drawing=BOX)
        for arguments in ({"app": "*", "key": "L:1.1", "follow": "key", "mods": ["CTRL"]},
                          {"app": "blender", "key": "L:1.1", "follow": "key"}):
            result, error = tools.call_tool(self.link, "clear_key", arguments)
            self.assertIsNone(result, arguments)
            self.assertTrue(error, arguments)
        self.assertEqual(len(user_overlays.load_set("*", self.root)["bindings"]), 1)

    def test_follow_key_refusals(self):
        for arguments in ({"app": "blender", "key": "L:1.1", "follow": "key", "drawing": BOX},
                          {"app": "*", "key": "KC_Q", "follow": "key", "drawing": BOX},
                          {"app": "*", "key": "L:1.1", "follow": "key", "drawing": BOX,
                           "mods": ["CTRL"]},
                          {"app": "*", "key": "L:5.5", "follow": "key", "drawing": BOX}):
            result, error = tools.call_tool(self.link, "draw_key", arguments)
            self.assertIsNone(result, arguments)
            self.assertTrue(error, arguments)

    def test_refusals_are_tool_errors_and_write_nothing(self):
        for name, arguments in (
                ("draw_key", {"app": "x", "key": "L:1.3", "drawing": BOX}),    # MO(5)
                ("draw_key", {"app": "x", "key": "KC_Q", "drawing": BOX, "follow": "key"}),
                ("draw_key", {"app": "x", "key": "KC_Q", "drawing": BOX, "follow": "other"}),
                ("draw_key", {"app": "x", "key": "KC_Q", "drawing": [{"text": "Ω"}]}),
                ("draw_key", {"app": "../x", "key": "KC_Q", "drawing": BOX}),
                ("create_overlay", {"app": "x", "bindings": []}),
                ("create_overlay", {"app": "x", "bindings": [{"key": "KC_Q", "drawing": BOX,
                                                             "file": "/etc/passwd"}]})):
            result, error = tools.call_tool(self.link, name, arguments)
            self.assertIsNone(result, name)
            self.assertTrue(error, name)
        self.assertEqual(user_overlays.list_sets(self.root), [])


    # -- valign and clear, create_overlay skipping, the preview dry run, the overlay
    # -- state in get_status and timed drawings

    def test_valign_and_clear_shapes_pass_the_tool(self):
        done = self.run_tool("draw_key", app="x", key="KC_Q", legend=False, drawing=[
            {"rect": [0, 0, 72, 40], "fill": True}, {"clear": True},
            {"text": "Q", "at": [36, 2], "align": "center", "valign": "top"}])
        self.assertEqual(done["notes"], [])
        done = self.run_tool("draw_key", app="x", key="KC_W",
                             drawing=[{"text": "WIDE TEXT", "at": [0, 0], "size": 20}])
        self.assertTrue(any("runs past the key edge" in n for n in done["notes"]))

    def test_create_overlay_skips_a_key_without_an_image_and_places_the_rest(self):
        done = self.run_tool("create_overlay", app="x", bindings=[
            {"key": "KC_Q", "drawing": BOX}, {"key": "L:1.3", "drawing": BOX}])   # MO(5)
        self.assertEqual([b["key"] for b in done["placed"]], ["KC_Q"])
        self.assertEqual(len(done["skipped"]), 1)
        self.assertEqual(done["skipped"][0]["key"], "L:1.3")
        self.assertIn("follow", done["skipped"][0]["reason"])
        result, error = tools.call_tool(self.link, "create_overlay", {
            "app": "y", "bindings": [{"key": "L:1.3", "drawing": BOX}]})
        self.assertIsNone(result)
        self.assertIn("no binding could be placed", error)
        # A bad drawing is still an error for the whole call, also on a skipped key.
        for bad in ({"key": "KC_Q", "drawing": [{"text": "Ω"}]},
                    {"key": "L:1.3", "drawing": [{"text": "Ω"}]}):
            result, error = tools.call_tool(self.link, "create_overlay", {
                "app": "y", "bindings": [{"key": "KC_W", "drawing": BOX}, bad]})
            self.assertIsNone(result, bad)
            self.assertTrue(error, bad)
        self.assertEqual([s["app"] for s in user_overlays.list_sets(self.root)], ["x"])

    def test_the_undrawable_key_error_names_follow_key(self):
        result, error = tools.call_tool(self.link, "draw_key",
                                        {"app": "x", "key": "L:1.3", "drawing": BOX})
        self.assertIsNone(result)
        self.assertIn("follow \"key\"", error)

    def test_create_overlay_takes_follow_key_in_the_star_set_only(self):
        done = self.run_tool("create_overlay", app="*", bindings=[
            {"key": "L:1.3", "follow": "key", "drawing": BOX}, {"key": "KC_Q", "drawing": BOX}])
        self.assertEqual(sorted(b["key"] for b in done["placed"]), ["KC_Q", "L:1.3"])
        result, error = tools.call_tool(self.link, "create_overlay", {
            "app": "x", "bindings": [{"key": "L:1.3", "follow": "key", "drawing": BOX}]})
        self.assertIsNone(result)
        self.assertIn("follow", error)

    def test_a_preview_with_bindings_stores_and_sends_nothing(self):
        from polyhost.services import overlay_preview
        self.run_tool("draw_key", app="x", key="KC_W", drawing=BOX)
        seen = []
        real = overlay_preview.render_board

        def capture(files, buffer, mod):
            seen.append([(os.path.basename(f), pathlib.Path(f).read_bytes()) for f in files])
            return real(files, buffer, mod)

        before = user_overlays.load_set("x", self.root)
        sends = mock.patch.object(self.core, "send_overlay_files",
                                  side_effect=AssertionError("sent"))
        with mock.patch.object(overlay_preview, "render_board", capture), sends:
            plain = self.run_tool("preview_overlay", app="x")
            trial = self.run_tool("preview_overlay", app="x", bindings=[
                {"key": "KC_Q", "drawing": BOX, "legend": False}])
        self.assertTrue(trial["image"])
        self.assertNotEqual(plain["image"], trial["image"])
        self.assertEqual(user_overlays.load_set("x", self.root), before)
        user = [f for f in seen[1] if f[0].startswith("user_")]
        self.assertTrue(user)              # the trial files replace the stored ones
        self.assertNotEqual([f for f in seen[0] if f[0].startswith("user_")], user)
        result, error = tools.call_tool(self.link, "preview_overlay",
                                        {"app": "x", "bindings": [{"key": "KC_Q"}]})
        self.assertIsNone(result)
        self.assertTrue(error)

    def test_get_status_reports_the_overlay_state(self):
        status = self.run_tool("get_status")
        self.assertEqual(set(status["overlays"]),
                         {"shown", "app", "generic_overlays_enabled", "next_expiry_in_s"})
        self.assertIsNone(status["overlays"]["next_expiry_in_s"])
        self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX, expires_in_s=60)
        left = self.run_tool("get_status")["overlays"]["next_expiry_in_s"]
        self.assertTrue(55 <= left <= 60, left)

    def test_a_timed_drawing_ends_on_the_tick_and_the_old_one_comes_back(self):
        import time as time_module
        lasting = [{"rect": [0, 0, 4, 4], "fill": True}]
        self.run_tool("draw_key", app="x", key="KC_Q", drawing=lasting)
        done = self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX, expires_in_s=5)
        self.assertEqual(done["expires_in_s"], 5)
        self.assertEqual(user_overlays.load_set("x", self.root)["bindings"][0]["drawing"], BOX)
        self.core._expire_user_overlays()           # not due: nothing changes
        self.assertEqual(user_overlays.load_set("x", self.root)["bindings"][0]["drawing"], BOX)
        later = time_module.time() + 6
        with mock.patch("polyhost.core.poly_core.time.time", return_value=later):
            self.core._expire_user_overlays()
        self.assertEqual(user_overlays.load_set("x", self.root)["bindings"],
                         [{"key": "KC_Q", "mods": [], "drawing": lasting, "legend": True}])
        self.assertIsNone(self.core._overlay_expiry_at)
        # create_overlay with a time adds to the set instead of replacing it.
        done = self.run_tool("create_overlay", app="x", expires_in_s=30,
                             bindings=[{"key": "KC_W", "drawing": BOX}])
        self.assertEqual(sorted(b["key"] for b in done["placed"]), ["KC_Q", "KC_W"])

    def test_a_failed_expiry_is_tried_again_after_a_growing_wait(self):
        import time as time_module
        from polyhost.core import poly_core
        self.run_tool("draw_key", app="x", key="KC_Q", drawing=BOX, expires_in_s=5)
        now = [time_module.time() + 6]
        real_save = user_overlays.save_set

        def save_set(app, *a, **k):         # only the set of "x" cannot be written
            if app == "x":
                raise PermissionError("in use")
            return real_save(app, *a, **k)

        with mock.patch("polyhost.core.poly_core.time.time", side_effect=lambda: now[0]):
            with mock.patch.object(user_overlays, "save_set", save_set), \
                    mock.patch.object(self.core, "log") as log:
                waits = []
                for _ in range(9):
                    self.core._expire_user_overlays()
                    waits.append(round(self.core._overlay_expiry_at - now[0]))
                    self.core._expire_user_overlays()   # not due yet: no write
                    now[0] = self.core._overlay_expiry_at
                self.assertEqual(waits, [1, 2, 4, 8, 16, 32, 60, 60, 60])
                self.assertEqual(waits[-1], poly_core.EXPIRY_RETRY_MAX_S)
                # Another set's drawing that ends during the wait still ends on time.
                self.run_tool("draw_key", app="y", key="KC_W", drawing=BOX, expires_in_s=5)
                due = user_overlays.load_set("y", self.root)["bindings"][0]["expires_at"]
                self.assertEqual(due, now[0] + 5)
                self.core._overlay_expiry_at = now[0]
                self.core._expire_user_overlays()       # x fails again: wait 60 s
                self.assertEqual(self.core._overlay_expiry_at, due)
                now[0] = due
                self.core._expire_user_overlays()       # y ends; x still fails
                self.assertIsNone(user_overlays.load_set("y", self.root))
                self.assertTrue(user_overlays.load_set("x", self.root))
            self.assertEqual(log.warning.call_count, 1)  # the same failure: logged once
            self.assertIn("not ended yet", log.warning.call_args[0][0])
            self.core._overlay_expiry_at = now[0]
            self.core._expire_user_overlays()           # the write works now
        self.assertIsNone(user_overlays.load_set("x", self.root))
        self.assertIsNone(self.core._overlay_expiry_at)
        self.assertEqual(self.core._overlay_expiry_retries, 0)

    def test_the_tick_thread_runs_without_a_window_handler(self):
        core = PolyCore.__new__(PolyCore)
        core.overlay_handler = None
        core.log = mock.MagicMock()
        core._tick_lock = threading.Lock()
        core._tick_stop = threading.Event()
        core._tick_thread = None
        ran = threading.Event()
        with mock.patch.object(PolyCore, "_expire_user_overlays", lambda self: ran.set()):
            core.start_window_tracking(interval_s=0.01)
            try:
                self.assertTrue(ran.wait(5))
            finally:
                core._tick_stop.set()
                core._tick_thread.join(5)

    class _Worker:
        """Records queued jobs like HidWorker: a job with the same coalesce key
        replaces the queued one; run() runs them in order."""

        def __init__(self):
            self.queue = []

        def submit(self, name, fn, coalesce_key=None, on_done=None, front=False):
            if coalesce_key is not None:
                self.queue = [q for q in self.queue if q[0] != coalesce_key]
            self.queue.insert(0 if front else len(self.queue), (coalesce_key, fn))

        def run(self):
            while self.queue:
                self.queue.pop(0)[1](threading.Event())

    def _headless_core(self, star=False):
        """A headless core over one fake device that records what it showed."""
        core = PolyCore.__new__(PolyCore)
        core.overlay_handler = None
        core.connected = True
        core.safe_mode = False
        core._pending_mapping_lock = threading.Lock()
        core._pending_mapping = None
        core._headless_sent = None
        core.worker = self._Worker()
        core.log = mock.MagicMock()
        core.keeb = mock.MagicMock()
        core.emit = mock.MagicMock()
        core.star = ["star.png"] if star else []
        core._with_star_set = lambda files, star=None: core.star + [
            f for f in files if f not in core.star]
        device = mock.MagicMock()
        device.shown = None

        def send(files, cache, cancel):
            if device.refuse:
                return False
            device.shown = list(files)
            return True

        def disable():
            if device.refuse:
                return False, "nack"
            device.shown = "off"
            return True, None

        device.refuse = False
        device.send_overlays_mru.side_effect = send
        device.disable_overlays.side_effect = disable
        core.device_mgr = mock.MagicMock(all_entries=[mock.MagicMock(device=device)])

        def device_call(name, fn):        # run_sync: at the FRONT of the queue
            out = []
            core.worker.submit(name, lambda c: out.append(fn(c)), front=True)
            core.worker.queue.pop(0)[1](threading.Event())
            ok, payload = out[0]
            return bool(ok), payload

        core._device_call = device_call
        return core, device

    def _change_sets(self, core):
        core._pending_mapping = {"x": []}
        core._refresh_headless_overlays()

    def test_headless_a_set_change_sends_the_last_explicit_send_again(self):
        core, device = self._headless_core(star=True)
        self.assertTrue(core.send_overlay_files(["a.png"]))
        core.worker.run()
        self.assertEqual(device.shown, ["star.png", "a.png"])
        core.star = ["star2.png"]                     # the "*" set changed
        self._change_sets(core)
        core.worker.run()
        self.assertEqual(device.shown, ["star2.png", "a.png"])
        self.assertIsNone(core._pending_mapping)
        core._refresh_headless_overlays()             # no new change: nothing queued
        self.assertEqual(core.worker.queue, [])

    def test_headless_nothing_left_to_send_takes_the_overlays_down(self):
        core, device = self._headless_core(star=True)
        core.send_overlay_files([])
        core.worker.run()
        core.star = []                                # the "*" drawing expired
        self._change_sets(core)
        core.worker.run()
        self.assertEqual(device.shown, "off")
        self.assertEqual(core._headless_sent, [])     # kept for a later "*" drawing
        core.star = ["new.png"]
        self._change_sets(core)
        core.worker.run()
        self.assertEqual(device.shown, ["new.png"])

    def test_headless_without_an_explicit_send_nothing_is_sent(self):
        core, device = self._headless_core(star=True)
        self._change_sets(core)
        self.assertEqual(core.worker.queue, [])
        for connected, safe in ((False, False), (True, True)):
            core, device = self._headless_core(star=True)
            core.send_overlay_files(["a.png"])
            core.worker.run()
            core.connected, core.safe_mode = connected, safe
            self._change_sets(core)
            self.assertEqual(core.worker.queue, [])
            self.assertIsNotNone(core._pending_mapping)   # kept until connected

    def test_headless_a_failed_send_or_disable_is_tried_again_after_a_growing_wait(self):
        core, device = self._headless_core()
        now = [1000.0]
        with mock.patch("polyhost.core.poly_core.time.time", side_effect=lambda: now[0]):
            device.refuse = True
            core.send_overlay_files(["a.png"])
            core.worker.run()
            self.assertEqual(core._headless_retry_at, 1001.0)
            core._refresh_headless_overlays()          # not due yet
            self.assertEqual(core.worker.queue, [])
            now[0] = 1001.0
            core._refresh_headless_overlays()
            core.worker.run()                           # refused again: 2 s
            self.assertEqual(core._headless_retry_at, 1003.0)
            device.refuse = False
            now[0] = 1003.0
            core._refresh_headless_overlays()
            core.worker.run()
            self.assertEqual(device.shown, ["a.png"])
            self.assertEqual(core._headless_send_failures, 0)
            # An explicit DISABLE is forgotten at once and tried again until confirmed.
            device.refuse = True
            core.submit_overlay_cmd(OverlayCommand.DISABLE)
            self.assertIsNone(core._headless_sent)
            core.worker.run()
            self.assertEqual(core._headless_retry_at, now[0] + 1)
            self._change_sets(core)                     # not due: a set change sends nothing
            self.assertEqual(core.worker.queue, [])
            device.refuse = False
            now[0] += 1
            core._refresh_headless_overlays()
            core.worker.run()
            self.assertEqual(device.shown, "off")

    def test_headless_a_confirmed_disable_or_reset_forgets_the_send(self):
        for method, call in (("disable_overlays", "disable_overlays"),
                             ("reset_overlays", "reset_overlays_and_usage")):
            for ok in (False, True):
                core, device = self._headless_core()
                core.send_overlay_files(["a.png"])
                core.worker.run()
                getattr(core.keeb, call).return_value = (ok, None)
                self.assertEqual(getattr(core, method)(), (ok, None))
                self.assertEqual(core._headless_sent is None, ok, (method, ok))
            # A send recorded while the device call ran is newer: it is kept.
            core, device = self._headless_core()
            core.send_overlay_files(["a.png"])
            core.worker.run()

            def newer_send(*_a):
                core.send_overlay_files(["b.png"])
                return True, None

            getattr(core.keeb, call).side_effect = newer_send
            getattr(core, method)()
            self.assertEqual(core._headless_sent, ["b.png"], method)
            core.worker.run()
            self.assertEqual(device.shown, ["b.png"], method)

    def test_headless_a_queued_refresh_does_not_undo_a_disable(self):
        core, device = self._headless_core(star=True)
        core.send_overlay_files(["a.png"])
        core.worker.run()
        self._change_sets(core)                       # a refresh is queued ...
        core.keeb.disable_overlays.return_value = (True, None)
        core.disable_overlays()                       # ... and the disable runs first
        core.worker.run()
        device.send_overlays_mru.assert_called_once()  # only the first explicit send
        self.assertIsNone(core._headless_sent)

    def test_headless_a_stale_refresh_does_not_replace_a_newer_send(self):
        core, device = self._headless_core()
        core.send_overlay_files(["a.png"])
        core.worker.run()
        self._change_sets(core)                       # refresh of a.png queued
        core.send_overlay_files(["b.png"])            # newer send replaces it
        core.worker.run()
        self.assertEqual(device.shown, ["b.png"])
        self.assertEqual(device.send_overlays_mru.call_count, 2)

    def test_headless_a_failed_job_for_an_old_send_schedules_no_retry(self):
        core, device = self._headless_core()
        core.send_overlay_files(["a.png"])
        core.worker.run()
        old = core._headless_sent
        core.send_overlay_files(["b.png"])            # newer send recorded
        device.refuse = True
        core._overlay_cmd_job(OverlayCommand.DISABLE, threading.Event(), old, "refresh")
        self.assertIsNone(core._headless_retry_at)     # b's own job reports for b
        self.assertEqual(core._headless_sent, ["b.png"])

    def test_headless_a_due_disable_retry_does_not_replace_a_newer_send(self):
        core, device = self._headless_core()
        now = [1000.0]
        with mock.patch("polyhost.core.poly_core.time.time", side_effect=lambda: now[0]):
            device.refuse = True
            core.submit_overlay_cmd(OverlayCommand.DISABLE)
            core.worker.run()                           # DISABLE retry due at 1001
            device.refuse = False
            now[0] = 1001.0
            real_lock = core._pending_mapping_lock

            class SendFirst:
                """A send from another thread lands just before the tick locks."""

                def __enter__(self):
                    core._pending_mapping_lock = real_lock
                    core.send_overlay_files(["b.png"])
                    return real_lock.__enter__()

                def __exit__(self, *exc):
                    return real_lock.__exit__(*exc)

            core._pending_mapping_lock = SendFirst()
            core._refresh_headless_overlays()
            core.worker.run()
        self.assertEqual(device.shown, ["b.png"])
        device.disable_overlays.assert_called_once()   # only the first, refused one

    def test_headless_a_confirmed_enable_ends_a_disable_retry(self):
        core, device = self._headless_core()
        with mock.patch("polyhost.core.poly_core.time.time", return_value=1000.0):
            device.refuse = True
            core.submit_overlay_cmd(OverlayCommand.DISABLE)
            core.worker.run()
        self.assertEqual(core._headless_retry_at, 1001.0)
        core.keeb.enable_overlays.return_value = (True, None)
        core.enable_overlays()
        self.assertIsNone(core._headless_retry_at)
        device.refuse = False
        core.submit_overlay_cmd(OverlayCommand.DISABLE)  # refused again ...
        device.refuse = True
        core.worker.run()
        device.enable_overlays.return_value = (True, None)
        core.worker.submit("overlay", lambda c: core._overlay_cmd_job(
            OverlayCommand.ENABLE, c), coalesce_key="overlay")
        core.worker.run()                             # ... and a queued ENABLE ends it
        self.assertIsNone(core._headless_retry_at)

    def test_headless_a_queued_disable_does_not_run_after_a_confirmed_enable(self):
        core, device = self._headless_core()
        core.send_overlay_files(["a.png"])
        core.worker.run()
        core.submit_overlay_cmd(OverlayCommand.DISABLE)   # queued, not run yet
        core.keeb.enable_overlays.return_value = (True, None)
        core.enable_overlays()                            # runs first (front of queue)
        core.worker.run()
        device.disable_overlays.assert_not_called()

    def test_headless_sends_with_a_handler_are_not_recorded(self):
        core, device = self._headless_core()
        core.overlay_handler = mock.MagicMock()
        core.send_overlay_files(["b.png"])
        self.assertIsNone(core._headless_sent)

    def test_expires_in_s_refusals(self):
        for value in (0, 601, True, "5", 2.5):
            result, error = tools.call_tool(self.link, "draw_key", {
                "app": "x", "key": "KC_Q", "drawing": BOX, "expires_in_s": value})
            self.assertIsNone(result, value)
            self.assertIn("expires_in_s", error)
        for value in (0, 601, True, "5"):
            ok, msg = self.core.user_overlay_set("x", [{"key": "KC_Q", "drawing": BOX}],
                                                 expires_in_s=value)
            self.assertFalse(ok, value)
        self.assertEqual(user_overlays.list_sets(self.root), [])
        # A caller cannot bring its own end time or restore past the bound.
        for extra in ({"expires_at": 1e12}, {"restore": {"key": "KC_Q", "drawing": BOX}}):
            ok, msg = self.core.user_overlay_set(
                "x", [{"key": "KC_Q", "drawing": BOX, **extra}], merge=True)
            self.assertFalse(ok, extra)
            self.assertIn("expires_in_s", msg)
        self.assertEqual(user_overlays.list_sets(self.root), [])

    def test_the_schema_bound_matches_the_store(self):
        schema = tools.TOOLS["draw_key"][2]["properties"]["expires_in_s"]
        self.assertEqual(schema["maximum"], user_overlays.MAX_EXPIRY_S)


class FollowKeyNeedsV40Test(unittest.TestCase):

    def test_older_firmware_is_named_in_the_refusal(self):
        from tests.mcp.tools_test import FakeClient
        client = FakeClient({p.M_STATUS_GET: {"name": "Split72", "protocol": 39}})
        result, error = tools.call_tool(tools.HostLink(connect=lambda: client), "draw_key",
                                        {"app": "*", "key": "L:1.1", "follow": "key",
                                         "drawing": BOX})
        self.assertIsNone(result)
        self.assertIn("protocol 40", error)
        self.assertNotIn(p.M_USER_OVERLAY_SET, [m for m, _ in client.calls])


class StarSetCoreTest(unittest.TestCase):
    """The core puts the "*" set in front of every send, and sends it alone where
    a window with no overlay would otherwise get a DISABLE."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="polykybd-uo-")
        self.addCleanup(shutil.rmtree, self.root, True)
        patch = mock.patch.object(user_overlays, "root_dir", lambda: self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def _core(self):
        core = PolyCore.__new__(PolyCore)
        core.log = mock.MagicMock()
        core._pending_mapping_lock = threading.Lock()   # as __init__ builds it
        return core

    def test_the_star_set_goes_first_and_only_once(self):
        user_overlays.save_set("*", [{"key": "KC_Q", "drawing": BOX}])
        star = user_overlays.star_files()
        core = self._core()
        self.assertEqual(core._with_star_set(["a.mods.png"]), star + ["a.mods.png"])
        self.assertEqual(core._with_star_set(star + ["a.mods.png"]), star + ["a.mods.png"])
        user_overlays.remove_set("*")
        self.assertEqual(core._with_star_set(["a.mods.png"]), ["a.mods.png"])

    def _pending(self, core, template):
        core._shipped_mapping = {"app": {"overlay": ["a.mods.png"]}}
        core._generic_on_device = ("sig",)
        core.connected, core.safe_mode = True, False
        core.send_overlay_files = mock.MagicMock(return_value=bool(user_overlays.star_files()))
        core.submit_overlay_cmd = mock.MagicMock()
        core._note_overlay_state = mock.MagicMock()
        core._apply_user_overlays()
        handler = mock.MagicMock()
        handler.get_overlay_data.return_value = ["a.mods.png"] if template else None
        return handler

    def test_a_changed_star_set_is_sent_at_once_where_no_template_is_up(self):
        user_overlays.save_set("*", [{"key": "KC_Q", "drawing": BOX}])
        core = self._core()
        core._take_pending_mapping(self._pending(core, template=False))
        core.send_overlay_files.assert_called_once_with([])
        core.submit_overlay_cmd.assert_not_called()

    def test_a_removed_star_set_comes_down_where_no_template_is_up(self):
        core = self._core()
        core._take_pending_mapping(self._pending(core, template=False))
        core.submit_overlay_cmd.assert_called_once_with(OverlayCommand.DISABLE)

    def test_a_template_resend_carries_the_star_set_so_nothing_else_is_sent(self):
        user_overlays.save_set("*", [{"key": "KC_Q", "drawing": BOX}])
        core = self._core()
        core._take_pending_mapping(self._pending(core, template=True))
        core.send_overlay_files.assert_not_called()
        core.submit_overlay_cmd.assert_not_called()

    def test_a_new_mapping_keeps_the_handlers_device_state(self):
        from tests.handler.lab_tools_routing_test import _overlay_handler_class
        OverlayHandler = _overlay_handler_class()   # skips without a display
        handler = OverlayHandler.__new__(OverlayHandler)
        handler.overlays_enabled = True
        handler.remote_handler = mock.MagicMock()
        handler.annotate = lambda items, return_copy=True: dict(items)
        handler.force_resend = lambda: setattr(handler, "overlays_enabled", False)
        handler.set_mapping({"a": {"overlay": ["x.mods.png"]}})
        self.assertTrue(handler.overlays_enabled)   # a later DISABLE still goes out

    def test_the_pending_mapping_reaches_the_handler_on_the_tick(self):
        core = self._core()
        handler = self._pending(core, template=True)
        core._take_pending_mapping(handler)
        handler.set_mapping.assert_called_once_with(core.mapping)
        self.assertIsNone(core._generic_on_device)
        core._take_pending_mapping(handler)          # nothing new: no second call
        handler.set_mapping.assert_called_once()

    def _tick(self, core):
        handler = mock.MagicMock()
        handler.handle_active_window.return_value = (None, OverlayCommand.DISABLE)
        handler.focused_app.return_value = ("", "")
        core.overlay_handler = handler
        core.connected, core.safe_mode = True, False
        core._generic_on_device = None
        core._pending_mapping = None
        core.poly_settings = mock.MagicMock()
        core.poly_settings.get.return_value = False
        core.send_overlay_files = mock.MagicMock()
        core.submit_overlay_cmd = mock.MagicMock()
        for name in ("_track_active_os", "_track_keycap_face", "_track_midi_guide",
                     "_note_overlay_state"):
            setattr(core, name, mock.MagicMock())
        core._tick_window_tracking(250, 500)

    def test_no_overlay_with_a_star_set_sends_the_star_set(self):
        user_overlays.save_set("*", [{"key": "KC_Q", "drawing": BOX}])
        core = self._core()
        self._tick(core)
        core.send_overlay_files.assert_called_once_with([])
        core.submit_overlay_cmd.assert_not_called()

    def test_no_overlay_without_a_star_set_still_disables(self):
        core = self._core()
        self._tick(core)
        core.send_overlay_files.assert_not_called()
        core.submit_overlay_cmd.assert_called_once_with(OverlayCommand.DISABLE)


if __name__ == "__main__":
    unittest.main()
