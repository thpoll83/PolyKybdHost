"""MCP version 3: the attention ring and the assistant's tutorials, against the mock
keyboard through a real ControlServer (docs/mcp-server-plan.md, version 3)."""
import os
import shutil
import tempfile
import threading
import unittest
import unittest.mock as mock

from polyhost.cli import polyctl
from polyhost.core.poly_core import PolyCore
from polyhost.mcp import tools
from polyhost.server import protocol as p
from polyhost.server.control_server import ControlServer
from polyhost.services.tutorials import loader
from polyhost.settings import PolySettings

SCRIPT = """id: ai-demo
category: other
title: Find Escape
summary: Where the Escape key is.
steps:
  - point: {keycode: KC_ESC}
    say: ["This is Escape", ""]
    text: Escape is the top left key.
  - say: Done
"""


class TutorialToolsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="polykybd-mcp-tut-")
        cls.user = os.path.join(cls.tmp, "tutorials")
        cls.assistant = os.path.join(cls.tmp, "assistant_tutorials")
        real_get = PolySettings.get
        values = {"dev_mock_primary": True, "dev_mock_protocol": 0, "dev_force_hid_link": False,
                  p.MCP_SETTING: True, "generic_overlays_enabled": False}
        cls._patches = [
            mock.patch.object(PolySettings, "get",
                              lambda s, name: values[name] if name in values else real_get(s, name)),
            mock.patch.object(PolySettings, "save", lambda *a, **k: True),
            mock.patch.object(PolyCore, "_compute_daylight_value", lambda self: 20),
            mock.patch.object(loader, "user_dir", lambda: cls.user),
            mock.patch.object(loader, "assistant_dir", lambda: cls.assistant),
        ]
        for patch in cls._patches:
            patch.start()
        cls.core = PolyCore(mock.MagicMock(), start_worker=False)
        cls.core.worker.start()
        cls.core.apply_reconnect(cls.core._reconnect_probe(threading.Event()))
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

    def setUp(self):
        shutil.rmtree(self.assistant, ignore_errors=True)
        self.link = tools.HostLink(lambda: polyctl.connect(self.address, b"mcp-test"))
        self.addCleanup(self.link.close)
        self.addCleanup(self.core.tutorial_action, "stop")

    def run_tool(self, name, **arguments):
        result, error = tools.call_tool(self.link, name, arguments)
        self.assertIsNone(error, f"{name}: {error}")
        self.assertLessEqual(set(result), tools.RESULT_FIELDS[name], name)
        return result

    def refused(self, name, **arguments):
        result, error = tools.call_tool(self.link, name, arguments)
        self.assertIsNone(result, f"{name} {arguments}")
        self.assertTrue(error)
        return error

    def test_ring_a_key_and_stop_it(self):
        self.assertEqual(self.run_tool("ring_key", key="L:1.1", count=2),
                         {"key": "L:1.1", "count": 2})
        self.assertEqual(self.run_tool("ring_key", key={"base": "KC_ESC"}),
                         {"key": "L:1.1", "count": 3})
        self.assertEqual(self.run_tool("ring_key", stop=True), {"stopped": True})

    def test_ring_refusals(self):
        for count in (0, 256, True, "3"):
            self.assertIn("count", self.refused("ring_key", key="L:1.1", count=count))
        self.assertIn("no display", self.refused("ring_key", key="L:8.3"))
        self.refused("ring_key", key="L:9.9")

    def test_a_preset_a_custom_effect_and_stop(self):
        self.assertEqual(self.run_tool("screen_effect", effect="snow"),
                         {"effect": "snow", "seconds": 60})
        self.assertEqual(self.run_tool("screen_effect", effect="confetti", seconds=300),
                         {"effect": "confetti", "seconds": 300})
        hearts = {"sprites": [[".#.#.", "#####", ".###.", "..#.."]], "count": 10,
                  "vy": -1, "drift": 2, "spawn": "bottom"}
        self.assertEqual(self.run_tool("screen_effect", effect="custom", seconds=20,
                                       spec=hearts),
                         {"effect": "custom", "seconds": 20})
        self.assertEqual(self.run_tool("screen_effect", effect="fireworks", seconds=30),
                         {"effect": "fireworks", "seconds": 30})
        burst = {"sprites": [["#"]], "spawn": "burst", "speed": 3, "gravity": 0.5,
                 "life": 10}
        self.assertEqual(self.run_tool("screen_effect", effect="custom", spec=burst),
                         {"effect": "custom", "seconds": 60})
        storm = {"sprites": [["#"]], "count": 48, "vy": 2, "per_key": True}   # no spawn
        self.assertEqual(self.run_tool("screen_effect", effect="custom", spec=storm),
                         {"effect": "custom", "seconds": 60})
        self.assertNotIn("default", tools._FX_SPEC["properties"]["spawn"])
        big = {"sprites": [["#"], [".#.", "###", ".#."]], "vy": 1, "scale": [1, 2]}
        self.assertEqual(self.run_tool("screen_effect", effect="custom", spec=big),
                         {"effect": "custom", "seconds": 60})
        self.assertIn("scale", self.refused("screen_effect", effect="custom",
                                            spec={**big, "scale": [2]}))
        self.assertEqual(self.run_tool("screen_effect", effect="custom",
                                       spec={**big, "scale": [1, 4], "smooth": True}),
                         {"effect": "custom", "seconds": 60})
        self.assertIn("smooth", self.refused("screen_effect", effect="custom",
                                             spec={**big, "scale": 1, "smooth": True}))
        self.assertEqual(self.run_tool("screen_effect", effect="off"), {"stopped": True})

    def test_screen_effect_refusals(self):
        for seconds in (0, 301, True, "60", 1.5):
            self.assertIn("seconds", self.refused("screen_effect", effect="snow",
                                                  seconds=seconds))
        self.assertIn("effect", self.refused("screen_effect", effect="rainbow"))
        self.assertIn("spec", self.refused("screen_effect", effect="custom"))
        self.assertIn("spec", self.refused("screen_effect", effect="snow",
                                           spec={"sprites": [["#"]]}))
        self.assertIn("spawn", self.refused("screen_effect", effect="custom", spec={
            "sprites": [["#"]], "vy": -1, "spawn": "top"}))
        self.assertIn("sprite", self.refused("screen_effect", effect="custom",
                                             spec={"sprites": [["#x"]], "vy": 1}))
        self.refused("screen_effect")

    def test_list_and_read_the_shipped_tutorials(self):
        listed = self.run_tool("list_tutorials")
        entry = next(t for t in listed["tutorials"] if t["id"] == "brightness")
        self.assertEqual(entry["source"], "shipped")
        self.assertTrue(entry["title"])
        self.assertGreater(listed["keyboard_protocol"], 0)
        self.assertIsNone(listed["running"])
        self.assertNotIn("path", entry)
        got = self.run_tool("get_tutorial", id="brightness")
        self.assertEqual(got["source"], "shipped")
        self.assertIn("id: brightness", got["yaml"])

    def test_save_run_step_and_delete_a_tutorial(self):
        saved = self.run_tool("save_tutorial", yaml=SCRIPT)
        self.assertEqual((saved["id"], saved["steps"], saved["replaced"]), ("ai-demo", 2, False))
        self.assertTrue(self.run_tool("save_tutorial", yaml=SCRIPT)["replaced"])
        listed = self.run_tool("list_tutorials")
        self.assertIn(("ai-demo", "assistant"),
                      [(t["id"], t["source"]) for t in listed["tutorials"]])

        running = self.run_tool("start_tutorial", id="ai-demo")["running"]
        self.assertEqual((running["id"], running["step"], running["steps"]), ("ai-demo", 0, 2))
        self.assertEqual(running["say"], ["This is Escape", ""])
        self.assertIn("tutorial", self.refused("ring_key", key="L:1.1"))
        self.assertEqual(self.run_tool("tutorial_step", action="next")["running"]["step"], 1)
        self.assertEqual(self.run_tool("tutorial_status")["running"]["step"], 1)
        self.run_tool("tutorial_step", action="stop")
        self.assertIsNone(self.run_tool("tutorial_status")["running"])

        self.assertTrue(self.run_tool("delete_tutorial", id="ai-demo")["removed"])
        self.assertFalse(self.run_tool("delete_tutorial", id="ai-demo")["removed"])

    def test_only_the_assistants_errors_are_listed(self):
        os.makedirs(self.user, exist_ok=True)
        os.makedirs(self.assistant, exist_ok=True)
        self.addCleanup(os.remove, os.path.join(self.user, "private.yaml"))
        with open(os.path.join(self.user, "private.yaml"), "w", encoding="utf-8") as f:
            f.write("id: [broken\n")
        with open(os.path.join(self.assistant, "brightness.yaml"), "w", encoding="utf-8") as f:
            f.write(SCRIPT.replace("ai-demo", "brightness"))
        errors = self.run_tool("list_tutorials")["errors"]
        self.assertEqual(len(errors), 1)
        self.assertIn("shipped", errors[0])
        self.assertNotIn(self.tmp, errors[0])

    def test_save_refusals_write_nothing(self):
        self.assertIn("another id",
                      self.refused("save_tutorial", yaml=SCRIPT.replace("ai-demo", "brightness")))
        self.assertIn("steps[1].wait", self.refused(
            "save_tutorial", yaml=SCRIPT + "    wait: nxt\n"))
        self.refused("save_tutorial", yaml="")
        self.refused("tutorial_step", action="skip")
        self.refused("start_tutorial", id="no-such")
        self.refused("delete_tutorial", id="../settings")
        self.assertFalse(os.path.exists(self.assistant))


if __name__ == "__main__":
    unittest.main()
