"""MCP: keys changed together, the undo log, lighting, combos and macros, against the
mock keyboard through a real ControlServer (docs/mcp-server-plan.md, version 3)."""
import os
import shutil
import struct
import tempfile
import threading
import unittest
import unittest.mock as mock

from polyhost.cli import polyctl
from polyhost.client.remote_core import RemoteCore
from polyhost.core.poly_core import PolyCore
from polyhost.mcp import tools
from polyhost.server import protocol as p
from polyhost.server.control_server import ControlServer
from polyhost import settings as settings_module
from polyhost.services import (assistant_changes, user_lang_outputs, user_lang_picture,
                               user_languages, user_overlays)
from polyhost.services.keycode_text import parse_keycode
from polyhost.settings import PolySettings


class AssistantToolsTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # Each resource registers its cleanup as it is acquired, so a failure later
        # in this method still stops what started (tearDownClass would not run).
        cls.tmp = tempfile.mkdtemp(prefix="polykybd-mcp-as-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.log = os.path.join(cls.tmp, "assistant_changes.json")
        overlays = os.path.join(cls.tmp, "user_overlays")
        os.makedirs(overlays)
        real_get = PolySettings.get
        values = {"dev_mock_primary": True, "dev_mock_protocol": 0, "dev_force_hid_link": False,
                  p.MCP_SETTING: True, "generic_overlays_enabled": False}
        for patch in (
                # The developer's own config folder is never read or written:
                # PolySettings and settings_path() both resolve it here.
                mock.patch.object(settings_module, "user_config_dir", lambda app: cls.tmp),
                mock.patch.object(user_overlays, "root_dir", lambda: overlays),
                mock.patch.object(PolySettings, "get",
                                  lambda s, name: values[name] if name in values
                                  else real_get(s, name)),
                mock.patch.object(PolySettings, "save", lambda *a, **k: True),
                mock.patch.object(PolyCore, "_compute_daylight_value", lambda self: 20),
                mock.patch.object(assistant_changes, "log_path", lambda: cls.log)):
            patch.start()
            cls.addClassCleanup(patch.stop)
        cls.core = PolyCore(mock.MagicMock(), start_worker=False)
        cls.addClassCleanup(cls.core.shutdown)
        cls.core.worker.start()
        cls.core.apply_reconnect(cls.core._reconnect_probe(threading.Event()))
        cls.address = os.path.join(cls.tmp, "ctl.sock")
        cls.server = ControlServer(cls.core, "test", mock.MagicMock(),
                                   address=cls.address, authkey=b"mcp-test")
        # Registered first: start() runs the event sender before it binds, and
        # stop() never raises, so a failed bind still stops the sender.
        cls.addClassCleanup(cls.server.stop)
        cls.server.start()

    def setUp(self):
        if os.path.exists(self.log):
            os.remove(self.log)
        self.link = tools.HostLink(lambda: polyctl.connect(self.address, b"mcp-test"))
        self.addCleanup(self.link.close)
        # The keyboard is shared by every test: put back what a test changed, also
        # when one of its assertions failed.
        ok, keys = self.core.keymap_buffer()
        self.assertTrue(ok, keys)
        self.addCleanup(self._put_back, list(keys), self._macros())

    def _macros(self):
        ok, info = self.core.macro_list(strict=True)
        self.assertTrue(ok, info)
        return {m["id"]: {"steps": m.get("steps") or [], "label": m.get("label", ""),
                          "style": m.get("style", 0), "icon": m.get("icon", 0)}
                for m in info["macros"]}

    def _put_back(self, keys, macros):
        self.core.safe_mode = False
        rows, cols = self.core._matrix()
        ok, now = self.core.keymap_buffer()
        for i, code in enumerate(keys):
            if ok and i < len(now) and now[i] != code:
                layer, rest = divmod(i, rows * cols)
                self.core.keymap_set(layer, rest // cols, rest % cols, code)
        now = self._macros()
        for mid, state in macros.items():
            if now.get(mid) != state:
                self.core.macro_set(mid, steps=state["steps"], label=state["label"],
                                    style=state["style"], icon=state["icon"])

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

    def keycode(self, key, layer=0):
        return self.run_tool("get_keymap", layer=layer)["keys"][key]

    # -- keys ---------------------------------------------------------------------

    def test_a_refused_key_in_set_keys_changes_no_key(self):
        before = self.run_tool("get_keymap")["keys"]
        error = self.refused("set_keys", changes=[{"key": "L:1.5", "keycode": "KC_CAPS"},
                                                   {"key": {"base": "KC_NO_SUCH"},
                                                    "keycode": "KC_LCTL"}])
        self.assertIn("change 2", error)
        self.assertEqual(self.run_tool("get_keymap")["keys"], before)
        self.assertEqual(self.run_tool("list_changes")["changes"], [])

    def test_a_failed_write_puts_the_earlier_keys_back(self):
        before = self.run_tool("get_keymap")["keys"]
        real = self.core.keeb.set_dynamic_keycode
        calls = []

        def flaky(*a):
            calls.append(a)
            return (False, "no answer") if len(calls) == 2 else real(*a)
        with mock.patch.object(self.core.keeb, "set_dynamic_keycode", side_effect=flaky):
            self.refused("set_keys", changes=[{"key": "L:2.2", "keycode": "KC_A"},
                                              {"key": "L:3.2", "keycode": "KC_B"}])
        self.assertEqual(self.run_tool("get_keymap")["keys"], before)
        self.assertEqual(self.run_tool("list_changes")["changes"], [])

    def test_swap_and_undo(self):
        q, w = self.keycode("L:2.2"), self.keycode("L:3.2")
        done = self.run_tool("swap_keys", a="L:2.2", b="L:3.2")
        self.assertEqual([c["keycode"] for c in done["changes"]], [w, q])
        self.assertEqual((self.keycode("L:2.2"), self.keycode("L:3.2")), (w, q))
        changes = self.run_tool("list_changes")["changes"]
        self.assertEqual(len(changes), 2)
        self.assertEqual({c["group"] for c in changes}, {changes[0]["group"]})
        self.assertEqual({c["key"] for c in changes}, {"L:2.2", "L:3.2"})
        self.assertEqual(self.run_tool("undo")["undone"], 2)
        self.assertEqual((self.keycode("L:2.2"), self.keycode("L:3.2")), (q, w))
        self.assertEqual(self.run_tool("list_changes")["changes"], [])
        self.assertEqual(self.run_tool("undo")["undone"], 0)

    def test_a_manual_restore_leaves_nothing_to_undo(self):
        q, w = self.keycode("L:2.2"), self.keycode("L:3.2")
        self.run_tool("swap_keys", a="L:2.2", b="L:3.2")
        self.run_tool("set_key", key="L:2.2", keycode=q)
        self.assertEqual(len(self.run_tool("list_changes")["changes"]), 3)
        self.run_tool("set_key", key="L:3.2", keycode=w)
        self.assertEqual(len(self.run_tool("list_changes")["changes"]), 4)
        # Two single-key restores are two groups, so neither reverses the swap alone.
        # A swap back in one call does.
        self.run_tool("swap_keys", a="L:2.2", b="L:3.2")
        self.run_tool("swap_keys", a="L:2.2", b="L:3.2")
        self.assertEqual(len(self.run_tool("list_changes")["changes"]), 4)

    def test_restricted_mode_refuses_every_assistant_write(self):
        from polyhost.core.poly_core import SAFE_MODE_REFUSAL
        self.core.safe_mode = True
        self.addCleanup(setattr, self.core, "safe_mode", False)
        for call in (lambda: self.core.assistant_macro_set(0, "x"),
                     lambda: self.core.assistant_macro_clear(0),
                     lambda: self.core.assistant_combo_set("combo", 0, [0] * 5),
                     lambda: self.core.assistant_keys_set([]),
                     lambda: self.core.assistant_undo()):
            self.assertEqual(call(), (False, SAFE_MODE_REFUSAL))
        self.assertEqual(self.run_tool("list_changes")["changes"], [])

    def test_a_combo_result_without_keys_is_refused(self):
        self.assertTrue(self.core.assistant_combo_set("combo", 0, [4, 5, 0, 0, 6])[0])
        ok, msg = self.core.assistant_combo_set("combo", 0, [0, 0, 0, 0, 41])
        self.assertFalse(ok)
        self.assertIn("at least one trigger key", msg)
        self.assertEqual(len(self.run_tool("list_changes")["changes"]), 1)
        self.assertTrue(self.core.assistant_combo_set("combo", 0, [0] * 5)[0])   # a clear

    def test_restricted_mode_refuses_the_macro_reads(self):
        from polyhost.core.poly_core import SAFE_MODE_REFUSAL
        self.core.safe_mode = True
        self.addCleanup(setattr, self.core, "safe_mode", False)
        with mock.patch.object(self.core, "macro_list") as reads:
            self.assertEqual(self.core.assistant_macros(), (False, SAFE_MODE_REFUSAL))
            self.assertEqual(self.core.assistant_macro_review(), (False, SAFE_MODE_REFUSAL))
        reads.assert_not_called()
        self.assertTrue(self.core.assistant_changes()[0])        # the log is no device read

    def test_a_failed_macro_write_that_changed_nothing_says_so(self):
        with mock.patch.object(self.core, "macro_set", return_value=(False, "no answer")):
            ok, msg = self.core.assistant_macro_set(5, "x", replace=True)
        self.assertEqual((ok, msg), (False, "no answer"))
        self.assertEqual(self.run_tool("list_changes")["changes"], [])

    def test_forget_is_for_the_user_only(self):
        self.run_tool("swap_keys", a="L:2.2", b="L:3.2")
        self.assertEqual(self.core.assistant_forget("x")[0], False)
        self.assertEqual(self.core.assistant_forget(None), (True, {"forgotten": 2}))
        self.assertEqual(self.run_tool("list_changes")["changes"], [])
        self.assertNotIn(p.M_ASSISTANT_FORGET, tools.ALLOWED_METHODS)

    def test_undo_skips_a_key_changed_since(self):
        old = self.keycode("L:2.2")
        self.run_tool("set_key", key="L:2.2", keycode="KC_Z")
        self.core.keymap_set(0, 1, 1, parse_keycode("KC_X"))     # the user, in the editor
        result = self.run_tool("undo")
        self.assertEqual(result["undone"], 0)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertEqual(self.keycode("L:2.2"), "KC_X")
        self.core.keymap_set(0, 1, 1, parse_keycode(old))

    def test_undo_of_a_key_and_a_macro_group(self):
        # The test round of 2026-12-02: a macro on a key, then undo twice. The firmware
        # has no single-key read, so undo reads the keymap buffer.
        old = self.keycode("L:7.5", layer=1)
        self.run_tool("set_macro", id=4, text="echo hello", label="HI", replace=True)
        self.run_tool("set_key", key="L:7.5", layer=1, keycode="QK_MACRO_4")
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertEqual(self.keycode("L:7.5", layer=1), old)
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertEqual(self.run_tool("list_changes")["changes"], [])
        self.core.macro_clear(4)

    def test_an_unreadable_keymap_stops_undo_with_nothing_changed(self):
        old = self.keycode("L:2.2")
        self.run_tool("set_key", key="L:2.2", keycode="KC_Z")
        with mock.patch.object(self.core.keeb, "get_dynamic_buffer",
                               return_value=(False, None)):
            ok, msg = self.core.assistant_undo()
        self.assertFalse(ok)
        self.assertIn("cannot read the keymap", msg)
        self.assertEqual(self.keycode("L:2.2"), "KC_Z")
        self.assertEqual(len(self.run_tool("list_changes")["changes"]), 1)
        self.run_tool("undo")
        self.assertEqual(self.keycode("L:2.2"), old)

    def test_keys_written_after_a_missed_deadline_leave_the_log(self):
        old = [self.keycode("L:2.2"), self.keycode("L:3.2")]
        self.run_tool("swap_keys", a="L:2.2", b="L:3.2")
        real_call = self.core._device_call

        def late(name, fn, *a, **k):
            if name == "keymap_undo":
                real_call(name, fn, *a, **k)     # the worker finishes the writes
                return False, "device call timed out"
            return real_call(name, fn, *a, **k)
        with mock.patch.object(self.core, "_device_call", side_effect=late):
            ok, msg = self.core.assistant_undo()
        self.assertFalse(ok)
        self.assertIn("after 2 change(s)", msg)
        self.assertEqual([self.keycode("L:2.2"), self.keycode("L:3.2")], old)
        self.assertEqual(self.run_tool("list_changes")["changes"], [])

    def test_a_key_that_cannot_be_put_back_is_named_and_logged(self):
        real = self.core.keeb.set_dynamic_keycode
        calls = []

        def flaky(*a):
            calls.append(a)
            return real(*a) if len(calls) == 1 else (False, "no answer")
        before = self.keycode("L:2.2")
        with mock.patch.object(self.core.keeb, "set_dynamic_keycode", side_effect=flaky):
            error = self.refused("set_keys", changes=[{"key": "L:2.2", "keycode": "KC_A"},
                                                      {"key": "L:3.2", "keycode": "KC_B"}])
        self.assertIn("may still be changed", error)
        self.assertEqual(self.keycode("L:2.2"), "KC_A")
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertEqual(self.keycode("L:2.2"), before)

    def test_a_failed_restore_and_a_failed_log_name_the_old_keycodes(self):
        real = self.core.keeb.set_dynamic_keycode
        calls = []

        def flaky(*a):
            calls.append(a)
            return real(*a) if len(calls) == 1 else (False, "no answer")
        before = self.keycode("L:2.2")
        with mock.patch.object(self.core.keeb, "set_dynamic_keycode", side_effect=flaky), \
                mock.patch.object(assistant_changes, "record", side_effect=OSError("disk full")):
            error = self.refused("set_keys", changes=[{"key": "L:2.2", "keycode": "KC_A"},
                                                      {"key": "L:3.2", "keycode": "KC_B"}])
        self.assertIn("set them back by hand", error)
        self.assertIn(f"row 1 col 1 was {before}", error)
        self.assertNotIn("undo tries again", error)
        self.core.keymap_set(0, 1, 1, parse_keycode(before))

    def test_keys_go_back_when_the_undo_log_cannot_be_written(self):
        before = self.run_tool("get_keymap")["keys"]
        with mock.patch.object(assistant_changes, "record", side_effect=OSError("disk full")):
            error = self.refused("set_key", key="L:2.2", keycode="KC_A")
        self.assertIn("undo log", error)
        self.assertEqual(self.run_tool("get_keymap")["keys"], before)

    # -- lighting -------------------------------------------------------------------

    def test_lighting(self):
        before = self.run_tool("get_lighting")
        done = self.run_tool("set_lighting", enabled=True, effect=1, hue=170, sat=255)
        self.assertEqual(done["previous"], before)
        now = self.run_tool("get_lighting")
        self.assertEqual((now["effect"], now["hue"], now["sat"]), (1, 170, 255))
        self.run_tool("set_lighting", brightness=51, save=True)
        for bad in ({"hue": 10}, {"effect": 300}, {"enabled": 1}, {}, {"save": True},
                    {"brightness": 51, "save": 1}):
            self.refused("set_lighting", **bad)

    # -- user language slots ----------------------------------------------------------

    def _clear_language_slots(self):
        self.core.safe_mode = False
        for slot in range(16):
            self.core.user_language_clear(slot)

    def test_define_switch_list_and_undo_a_language(self):
        self.addCleanup(self._clear_language_slots)
        done = self.run_tool("define_language", slot=0, tag="la-VA",
                             keys={"KC_Q": {"normal": "q", "altgr": "@"}, "KC_A": "á"})
        self.assertEqual((done["slot"], done["tag"], done["override"], done["missing"],
                          done["previous"]), (0, "la-VA", False, [], None))
        self.assertIn("set_language", done["note"])
        self.assertIn("laVA", self.run_tool("list_languages")["languages"])
        self.assertEqual(self.run_tool("set_language", lang="laVA")["language"], "laVA")
        slots = self.run_tool("list_language_slots", with_keys=True)
        self.assertTrue(slots["available"])
        first = slots["slots"][0]
        self.assertEqual((first["filled"], first["tag"], first["code"], first["override"]),
                         (True, "la-VA", "laVA", False))
        self.assertEqual(first["keys"]["KC_A"], {"normal": "á", "shift": "Á"})
        self.assertFalse(slots["slots"][1]["filled"])
        changes = self.run_tool("list_changes")["changes"]
        self.assertEqual([c["kind"] for c in changes], ["user_lang"])
        undone = self.run_tool("undo")
        self.assertEqual(undone["undone"], 1)
        self.assertFalse(self.run_tool("list_language_slots")["slots"][0]["filled"])
        self.assertNotIn("laVA", self.run_tool("list_languages")["languages"])

    def _slot_keys(self, slot):
        return self.run_tool("list_language_slots", with_keys=True)["slots"][slot]["keys"]

    def test_outputs_are_kept_listed_and_undone_with_the_language(self):
        self.addCleanup(self._clear_language_slots)
        first = {"KC_Q": {"normal": "ŧ", "output": "legend"},
                 "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}}}
        done = self.run_tool("define_language", slot=0, tag="la-VA", keys=first)
        self.assertEqual((done["outputs"], done["missing"]), (3, []))
        self.assertIn("No tool can install it", done["note"])
        stored = self._slot_keys(0)
        self.assertEqual(stored["KC_Q"]["output"], {"normal": "legend", "shift": "legend"})
        self.assertEqual(stored["KC_QUOTE"], {"normal": "\U0010004E", "output": {"normal": {"dead": "\u0301"}}})
        # The same legends without outputs, then back.
        plain = {"KC_Q": "ŧ", "KC_QUOTE": "\U0010004E"}
        done = self.run_tool("define_language", slot=0, tag="la-VA", keys=plain)
        self.assertEqual(done["outputs"], 0)
        self.assertNotIn("No tool can install it", done["note"])
        self.assertNotIn("output", self._slot_keys(0)["KC_Q"])
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertEqual(self._slot_keys(0), stored)
        self.assertIn("output", self.refused("define_language", slot=0, tag="la-VA",
                                             keys={"KC_A": {"normal": "a", "output": {"normal": {}}}}))

    def test_a_refused_upload_leaves_the_outputs_as_they_were(self):
        self.addCleanup(self._clear_language_slots)
        self.run_tool("define_language", slot=0, tag="la-VA",
                      keys={"KC_Q": {"normal": "ŧ", "output": "legend"}})
        stored = self._slot_keys(0)
        with mock.patch.object(self.core.keeb, "write_user_lang", lambda *a: (False, "no")):
            self.refused("define_language", slot=0, tag="la-VA", keys={"KC_Q": "ŧ"})
        self.assertEqual(self._slot_keys(0), stored)

    def test_a_lost_commit_reply_keeps_the_outputs_for_undo(self):
        self.addCleanup(self._clear_language_slots)
        self.run_tool("define_language", slot=0, tag="la-VA", keys={"KC_Q": "x"})
        stored = self._slot_keys(0)
        new = {"KC_Q": {"normal": "ŧ", "output": "legend"}}
        real_write, real_info = self.core.keeb.write_user_lang, self.core.keeb.get_user_lang_info
        for readable in (True, False):
            with self.subTest(readable=readable):
                lost = []

                def write(*a):
                    real_write(*a)
                    lost.append(1)
                    return False, "The keyboard did not answer the commit"

                def info(slot):
                    return (False, "no answer") if lost and not readable else real_info(slot)
                with mock.patch.object(self.core.keeb, "write_user_lang", write), \
                        mock.patch.object(self.core.keeb, "get_user_lang_info", info):
                    self.assertIn("in the undo log", self.refused(
                        "define_language", slot=0, tag="la-VA", keys=new))
                self.assertIn("output", self._slot_keys(0)["KC_Q"])
                self.assertEqual(self.run_tool("undo")["undone"], 1)
                self.assertEqual(self._slot_keys(0), stored)

    def _before_protocol_52(self):
        """The keyboard stores no outputs, so this computer keeps them."""
        patch = mock.patch.object(self.core.keeb, "protocol_version", 51)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_keyboard_of_protocol_52_stores_the_outputs(self):
        self.addCleanup(self._clear_language_slots)
        self.run_tool("define_language", slot=0, tag="haw-US",
                      keys={"KC_Q": {"normal": "ŧ", "output": "legend"}})
        self.assertTrue(self.core.keeb.get_user_lang_info(0)[1]["output_length"])
        folder = user_lang_outputs.store_dir()
        self.assertFalse(os.path.isdir(folder) and
                         [n for n in os.listdir(folder) if n.startswith("haw-US")])

    def test_unreadable_outputs_of_the_keyboard_stop_a_clear(self):
        self.addCleanup(self._clear_language_slots)
        self.run_tool("define_language", slot=0, tag="la-VA",
                      keys={"KC_Q": {"normal": "ŧ", "output": "legend"}})
        stored = self._slot_keys(0)
        with mock.patch.object(self.core.keeb, "read_user_lang_outputs", lambda *a: (False, "no")):
            self.assertIn("cannot read the outputs", self.refused("clear_language_slot", slot=0))
        self.assertEqual(self._slot_keys(0), stored)

    def test_an_upload_that_empties_the_slot_takes_the_new_outputs_back(self):
        self.addCleanup(self._clear_language_slots)
        self._before_protocol_52()
        written = []

        def write(slot, *_):
            written.extend(n for n in os.listdir(user_lang_outputs.store_dir())
                           if n.startswith("haw-US"))
            self.core.keeb.clear_user_lang(slot)
            return False, "legend bytes refused"
        with mock.patch.object(self.core.keeb, "write_user_lang", write):
            ok, _ = self.core.user_language_define(
                0, "haw-US", {"KC_Q": {"normal": "ŧ", "output": "legend"}})
        self.assertFalse(ok)
        self.assertEqual(len(written), 1)
        folder = user_lang_outputs.store_dir()      # other tests leave files of la-VA here
        self.assertEqual([n for n in os.listdir(folder) if n.startswith("haw-US")], [])

    def test_unreadable_outputs_stop_a_clear_and_an_undo(self):
        # "Cannot read" is not "has none": the undo log would lose the outputs.
        self.addCleanup(self._clear_language_slots)
        self._before_protocol_52()
        self.run_tool("define_language", slot=0, tag="la-VA",
                      keys={"KC_Q": {"normal": "ŧ", "output": "legend"}})
        stored = self._slot_keys(0)
        with mock.patch.object(user_lang_outputs, "load", side_effect=PermissionError("locked")):
            self.assertIn("cannot read the outputs", self.refused("clear_language_slot", slot=0))
            self.assertIn("cannot read the outputs", self.refused("undo"))
            self.assertEqual(self._slot_keys(0)["KC_Q"], {"normal": "ŧ", "shift": "Ŧ"})
        self.assertEqual(self._slot_keys(0), stored)
        self.assertEqual(self.run_tool("undo")["undone"], 1)

    def test_damaged_outputs_leave_the_legends(self):
        self.addCleanup(self._clear_language_slots)
        self._before_protocol_52()
        self.run_tool("define_language", slot=0, tag="la-VA",
                      keys={"KC_Q": {"normal": "ŧ", "output": "legend"}})
        folder = user_lang_outputs.store_dir()
        self.assertTrue(folder.startswith(self.tmp))
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b"broken")
        self.assertEqual(self._slot_keys(0)["KC_Q"], {"normal": "ŧ", "shift": "Ŧ"})

    def test_the_window_replaces_only_the_language_it_showed(self):
        self._check_expected(self.core)

    def test_the_window_as_a_client_of_the_daemon_does_too(self):
        core = RemoteCore.connect(mock.MagicMock(), self.address, b"mcp-test")
        self.addCleanup(core.shutdown)
        self._check_expected(core)

    def _check_expected(self, core):
        self._clear_language_slots()
        self.addCleanup(self._clear_language_slots)
        def shown():
            st = core.user_languages_get(with_keys=True)[1]["slots"][0]
            return {k: st[k] for k in ("tag", "override", "keys")} if st["filled"] else None
        def flag():
            return core.user_languages_get()[1]["slots"][0]["flag"]
        old = {"KC_Q": {"normal": "q", "output": {"normal": {"unicode": "x"}}}}
        self.assertTrue(core.user_language_define(0, "la-VA", old, expected=None)[0])
        first = shown()
        new = {"KC_Q": "w"}
        for expected in (None, dict(first, tag="haw-US"), dict(first, keys={"KC_Q": {"normal": "q"}})):
            ok, msg = core.user_language_define(0, "la-VA", new, expected=expected)
            self.assertFalse(ok)
            self.assertIn("another language", msg)
            self.assertFalse(core.user_language_clear(0, expected=expected)[0])
        self.assertEqual(shown(), first)
        # Outputs that could not be read when the window was filled are not deleted.
        with mock.patch.object(self.core.keeb, "read_user_lang_outputs", lambda *a: (False, "no")):
            partial = shown()
        self.assertFalse(core.user_language_define(
            0, "la-VA", {"KC_Q": "q"}, True, expected=partial)[0])
        self.assertEqual(shown(), first)
        # An upload that fails after it emptied the slot: the old language comes back.
        real, calls = self.core.keeb.write_user_lang, []
        def write(slot, *args):
            calls.append(slot)
            if len(calls) == 1:
                self.core.keeb.clear_user_lang(slot)
                return False, "lost"
            return real(slot, *args)
        with mock.patch.object(self.core.keeb, "write_user_lang", write):
            self.assertFalse(core.user_language_define(0, "la-VA", new, expected=first)[0])
        self.assertEqual(shown(), first)
        # The legends are stored, what they type is not: the same.
        typing = {"KC_Q": {"normal": "w", "output": "legend"}}
        real_outputs, calls = self.core.keeb._wire.write_user_lang_outputs, []
        def write_outputs(slot, data):
            calls.append(slot)
            return (False, "lost") if len(calls) == 1 else real_outputs(slot, data)
        with mock.patch.object(self.core.keeb._wire, "write_user_lang_outputs", write_outputs):
            ok, msg = core.user_language_define(0, "la-VA", typing, expected=first)
        self.assertFalse(ok)
        self.assertIn("The old language is back", msg)
        self.assertEqual(shown(), first)
        self.assertTrue(core.user_language_define(0, "la-VA", new, expected=first, flag="frFR")[0])
        self.assertEqual(flag(), "frFR")
        # The flag is part of what the window showed, and it comes back with the language.
        self.assertFalse(core.user_language_define(0, "la-VA", old, expected=shown())[0])
        seen = {**shown(), "flag": "frFR"}
        calls.clear()
        with mock.patch.object(self.core.keeb, "write_user_lang", write):
            self.assertFalse(core.user_language_define(0, "la-VA", old, expected=seen)[0])
        self.assertEqual({**shown(), "flag": flag()}, seen)
        # A picture of its own does the same, and a new picture is another state.
        own, other = (user_lang_picture.to_flag(bytes([v]) * 280) for v in (1, 2))
        self.assertTrue(core.user_language_define(0, "la-VA", new, expected=seen, flag=own)[0])
        with_picture = core.user_languages_get(with_keys=True)[1]
        self.assertTrue(with_picture["own_picture"])
        self.assertEqual(with_picture["slots"][0]["flag"], own)
        self.assertEqual(flag(), "picture")                 # not read without the keys
        listed = self.run_tool("list_language_slots", with_keys=True)["slots"][0]
        self.assertEqual((listed["flag"], "KC_Q" in listed["keys"]), ("picture", True))   # no pixels
        with mock.patch.object(self.core.keeb, "read_user_lang_picture", lambda _slot: (False, "damaged")):
            some = core.user_languages_get(with_keys=True)[1]["slots"][0]
            self.assertEqual((some["flag"], some["keys"]), ("picture", with_picture["slots"][0]["keys"]))
            # The window reads one slot: it must not show a picture that it does not have.
            self.assertFalse(core.user_languages_get(with_keys=True, keys_of=[0])[0])
        self.assertFalse(core.user_language_define(0, "la-VA", old, expected={**shown(), "flag": other})[0])
        seen = {**shown(), "flag": own}
        calls.clear()
        with mock.patch.object(self.core.keeb, "write_user_lang", write):
            self.assertFalse(core.user_language_define(0, "la-VA", old, expected=seen, flag=other)[0])
        self.assertEqual(core.user_languages_get(with_keys=True)[1]["slots"][0]["flag"], own)
        # So does the writing direction.
        self.assertTrue(core.user_language_define(0, "la-VA", new, expected=seen, direction="rtl")[0])
        with_direction = core.user_languages_get(with_keys=True)[1]
        self.assertTrue(with_direction["choose_direction"])
        self.assertEqual(with_direction["slots"][0]["direction"], "rtl")
        self.assertFalse(core.user_language_define(0, "la-VA", old, expected=shown())[0])
        seen = {**shown(), "direction": "rtl"}
        calls.clear()
        with mock.patch.object(self.core.keeb, "write_user_lang", write):
            self.assertFalse(core.user_language_define(0, "la-VA", old, expected=seen, direction="ltr")[0])
        self.assertEqual(core.user_languages_get()[1]["slots"][0]["direction"], "rtl")
        self.assertTrue(core.user_language_clear(0, expected=seen)[0])

    def test_an_assistant_sets_the_writing_direction(self):
        self._clear_language_slots()
        self.addCleanup(self._clear_language_slots)
        def direction():
            return self.run_tool("list_language_slots")["slots"][0]["direction"]
        self.run_tool("define_language", slot=0, tag="ha-NG", keys={"KC_Q": "q"}, direction="rtl")
        self.assertEqual(direction(), "rtl")
        self.run_tool("define_language", slot=0, tag="ha-NG", keys={"KC_Q": "w"})        # it stays
        self.assertEqual(direction(), "rtl")
        self.run_tool("define_language", slot=0, tag="ha-NG", keys={"KC_Q": "w"}, direction="ltr")
        self.assertEqual(direction(), "ltr")
        self.run_tool("undo")
        self.assertEqual(direction(), "rtl")
        self.run_tool("define_language", slot=0, tag="ha-NG", keys={"KC_Q": "w"}, direction="auto")
        self.assertIsNone(direction())
        self.run_tool("undo")
        self.assertEqual(direction(), "rtl")
        self.assertIn("direction", self.refused("define_language", slot=0, tag="ha-NG",
                                                keys={"KC_Q": "w"}, direction="up"))

    def test_a_write_that_waited_too_long_does_not_run_later(self):
        self._clear_language_slots()
        self.addCleanup(self._clear_language_slots)
        busy, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.core.worker.submit("busy", lambda c: (busy.set(), release.wait(20)))
        self.assertTrue(busy.wait(5))
        with mock.patch.object(self.core, "DEVICE_CALL_TIMEOUT", 0.05):
            ok, msg = self.core.user_language_define(0, "la-VA", {"KC_Q": "q"})
        self.assertFalse(ok, msg)
        release.set()
        # Queued behind the late write; run_sync() would go in front of it.
        self.assertTrue(self.core.worker.submit("last", lambda c: None).done.wait(20))
        self.assertFalse(self.core.user_languages_get()[1]["slots"][0]["filled"])

    def test_another_keyboard_between_the_check_and_the_write_is_left_alone(self):
        self._clear_language_slots()
        self.addCleanup(self._clear_language_slots)
        old, other = {"KC_Q": "q"}, {"KC_Q": "x"}
        self.assertTrue(self.core.user_language_define(0, "la-VA", old)[0])
        st = self.core.user_languages_get(with_keys=True)[1]["slots"][0]
        shown = {k: st[k] for k in ("tag", "override", "keys")}
        cells = user_languages.encode(other)
        real = self.core._user_lang_refusal
        def swapped(*a, **k):
            found = real(*a, **k)
            self.core.keeb.write_user_lang(0, "haw-US", cells)
            return found
        for call in (lambda: self.core.user_language_define(0, "la-VA", {"KC_Q": "w"}, expected=shown),
                     lambda: self.core.user_language_clear(0, expected=shown)):
            self.assertTrue(self.core.user_language_define(0, "la-VA", old)[0])
            with mock.patch.object(self.core, "_user_lang_refusal", swapped):
                ok, msg = call()
            self.assertFalse(ok)
            self.assertIn("another language", msg)
            self.assertEqual(self.core.user_languages_get()[1]["slots"][0]["tag"], "haw-US")

    def test_a_failed_write_back_says_what_the_slot_holds(self):
        self._clear_language_slots()
        self.addCleanup(self._clear_language_slots)
        self.assertTrue(self.core.user_language_define(0, "la-VA", {"KC_Q": "q"})[0])
        st = self.core.user_languages_get(with_keys=True)[1]["slots"][0]
        shown = {k: st[k] for k in ("tag", "override", "keys")}
        real = self.core.keeb.write_user_lang
        def run(back_lands):
            calls = []
            def write(slot, *args):
                calls.append(args)
                if len(calls) == 1:
                    self.core.keeb.clear_user_lang(slot)
                elif back_lands:
                    real(slot, *args)             # only the reply is lost
                return False, "lost"
            with mock.patch.object(self.core.keeb, "write_user_lang", write):
                return self.core.user_language_define(0, "la-VA", {"KC_Q": "w"}, expected=shown)
        self.assertEqual(run(True), (False, "lost"))
        self.assertTrue(self.core.user_languages_get()[1]["slots"][0]["filled"])
        ok, msg = run(False)
        self.assertIn("the slot is empty now", msg)

    def test_the_last_of_16_user_languages_is_listed_and_selectable(self):
        # Protocol 51: index 3..15 are listed with cmd 53 op 4, not with cmd 27 or op 0.
        self.addCleanup(self._clear_language_slots)
        done = self.run_tool("define_language", slot=15, tag="chr-US", keys={"KC_A": "a"})
        self.assertEqual(done["slot"], 15)
        slots = self.run_tool("list_language_slots")["slots"]
        self.assertEqual(len(slots), 16)
        self.assertEqual((slots[15]["filled"], slots[15]["code"], slots[15]["lang_number"]),
                         (True, "qpZZ", 8191))
        self.assertIn("qpZZ", self.run_tool("list_languages")["languages"])
        self.assertEqual(self.run_tool("set_language", lang="qpZZ")["language"], "qpZZ")

    def test_a_stored_language_whose_replies_were_lost_can_still_be_undone(self):
        # The keyboard stores the slot, but the host sees the commit fail and cannot
        # read the slot back: the change is logged as uncertain, and undo empties it.
        self.addCleanup(self._clear_language_slots)
        real_put, real_state = self.core._user_lang_put, self.core._user_lang_state
        reads = []

        def put(slot, state):
            real_put(slot, state)
            return False, "The keyboard did not answer the commit"

        def state(slot, restorable=False):
            reads.append(slot)
            return real_state(slot, restorable) if len(reads) == 1 else (False, "no answer")
        with mock.patch.object(self.core, "_user_lang_put", put), \
                mock.patch.object(self.core, "_user_lang_state", state):
            error = self.refused("define_language", slot=2, tag="la-VA", keys={"KC_A": "a"})
        self.assertIn("in the undo log", error)
        self.assertTrue(self.run_tool("list_language_slots")["slots"][2]["filled"])
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertFalse(self.run_tool("list_language_slots")["slots"][2]["filled"])

    def test_a_damaged_slot_is_not_overwritten(self):
        # A cell with four words decodes to a legend encode() refuses, so undo could
        # not put the slot back: the assistant's write is refused before it starts.
        self.addCleanup(self._clear_language_slots)
        self.run_tool("define_language", slot=0, tag="la-VA", keys={"KC_A": "a"})
        ok, cells = self.core.keeb.read_user_lang(0)
        self.assertTrue(ok)
        damaged = bytearray(cells)
        struct.pack_into("<4I", damaged, 0, 0x41, 0x42, 0x43, 0x110000)
        logged = len(self.run_tool("list_changes")["changes"])
        with mock.patch.object(self.core.keeb, "read_user_lang",
                               return_value=(True, bytes(damaged))):
            error = self.refused("define_language", slot=0, tag="la-VA", keys={"KC_A": "b"})
            self.assertIn("polyctl lang clear 0", error)
            self.refused("clear_language_slot", slot=0)
        self.assertEqual(len(self.run_tool("list_changes")["changes"]), logged)

    def test_an_override_needs_the_flag_and_clearing_brings_the_builtin_back(self):
        self.addCleanup(self._clear_language_slots)
        builtin = self.run_tool("list_languages")["languages"][1]
        tag = self.core.keeb.lang_tag(builtin)
        error = self.refused("define_language", slot=1, tag=tag, keys={"KC_A": "a"})
        self.assertIn("already has this tag", error)
        done = self.run_tool("define_language", slot=1, tag=tag, keys={"KC_A": "a"},
                             override=True)
        self.assertTrue(done["override"])
        langs = self.run_tool("list_languages")["languages"]
        self.assertEqual(langs.count(builtin), 1)
        cleared = self.run_tool("clear_language_slot", slot=1)
        self.assertEqual(cleared["previous"], {"tag": tag, "override": True})
        self.assertIn(builtin, self.run_tool("list_languages")["languages"])

    def test_override_must_be_a_boolean(self):
        self.addCleanup(self._clear_language_slots)
        builtin = self.run_tool("list_languages")["languages"][1]
        error = self.refused("define_language", slot=1, tag=self.core.keeb.lang_tag(builtin),
                             keys={"KC_A": "a"}, override="false")
        self.assertIn("true or false", error)
        self.assertIn("true or false", self.refused("list_language_slots", with_keys="false"))
        self.assertFalse(self.run_tool("list_language_slots")["slots"][1]["filled"])

    def test_refused_legends_change_and_log_nothing(self):
        self.addCleanup(self._clear_language_slots)
        for keys in ({"KC_A": "abcd"}, {"KC_F1": "x"}, {"KC_A": {"middle": "x"}}):
            self.refused("define_language", slot=2, tag="la-VA", keys=keys)
        self.refused("define_language", slot=16, tag="la-VA", keys={"KC_A": "a"})
        self.refused("define_language", slot=2, tag="eu-E", keys={"KC_A": "a"})
        self.refused("define_language", slot=2, tag="laVA", keys={"KC_A": "a"})   # a code
        self.assertFalse(self.run_tool("list_language_slots")["slots"][2]["filled"])
        self.assertEqual(self.run_tool("list_changes")["changes"], [])

    def test_characters_without_a_glyph_are_reported(self):
        self.addCleanup(self._clear_language_slots)
        done = self.run_tool("define_language", slot=2, tag="la-VA", keys={"KC_A": "\u2fd5"})
        self.assertEqual(done["missing"], ["\u2fd5"])

    # -- combos ---------------------------------------------------------------------

    def test_combo_and_tap_dance_with_undo(self):
        done = self.run_tool("set_combo", slot=3, keys=["KC_J", "KC_K"], result="KC_ESC")
        self.assertEqual(done["keys"], ["KC_J", "KC_K"])
        combos = self.run_tool("list_combos")["combos"]
        self.assertIn({"slot": 3, "keys": ["KC_J", "KC_K"], "result": "KC_ESCAPE"}, combos)
        td = self.run_tool("set_tap_dance", slot=2, on_tap="KC_A", on_hold="KC_LCTL")
        self.assertEqual(td["key"], "TD(2)")
        self.run_tool("undo")
        self.assertFalse(any(t["slot"] == 2 for t in self.run_tool("list_combos")["tap_dances"]))
        self.run_tool("undo")
        self.assertFalse(any(c["slot"] == 3 for c in self.run_tool("list_combos")["combos"]))
        self.refused("set_combo", slot=3, keys=["KC_J"], result="KC_ESC")
        # A record with a gap is logged as the keyboard stores it, so undo finds it.
        ok, _ = self.core.assistant_combo_set("combo", 5, [parse_keycode("KC_J"), 0,
                                                           parse_keycode("KC_K"), 0,
                                                           parse_keycode("KC_ESC")])
        self.assertTrue(ok)
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.refused("set_combo", slot=16, keys=["KC_J", "KC_K"], result="KC_ESC")

    def test_a_failed_combo_write_that_reached_the_keyboard_is_logged(self):
        from polyhost.services import assistant_changes
        words = [parse_keycode("KC_J"), parse_keycode("KC_K"), 0, 0, parse_keycode("KC_ESC")]
        real_write = self.core._combos_write

        def write_then_fail(kind, slot, w):
            real_write(kind, slot, w)
            return False, "the commit got no answer"
        with mock.patch.object(self.core, "_combos_write", side_effect=write_then_fail):
            ok, msg = self.core.assistant_combo_set("combo", 6, words)
        self.assertFalse(ok)
        self.assertIn("in the undo log", msg)
        self.assertEqual(assistant_changes.newest_group()[0]["after"], words)
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertFalse(any(c["slot"] == 6 for c in self.run_tool("list_combos")["combos"]))
        # A write the keyboard refused changed nothing, so nothing is logged.
        with mock.patch.object(self.core, "_combos_write",
                               return_value=(False, "refused")):
            self.assertEqual(self.core.assistant_combo_set("combo", 6, words),
                             (False, "refused"))
        self.assertEqual(assistant_changes.load(), [])

    def test_an_unreadable_slot_that_cannot_be_put_back_is_logged(self):
        from polyhost.services import assistant_changes
        words = [parse_keycode("KC_U"), parse_keycode("KC_I"), 0, 0, parse_keycode("KC_ESC")]
        real_write = self.core._combos_write
        writes, inside = [], []

        def first_lands_rest_fail(kind, slot, w):
            writes.append(list(w))
            if len(writes) == 1:
                inside.append(True)
                real_write(kind, slot, w)
                inside.pop()
            return False, "no answer"
        real_call = self.core._device_call

        def read_back_fails(name, fn, *a, **k):
            # The read before the write works; the read-back after it does not.
            if name == "combo_get" and writes and not inside:
                return False, "no answer"
            return real_call(name, fn, *a, **k)
        with mock.patch.object(self.core, "_combos_write", side_effect=first_lands_rest_fail), \
                mock.patch.object(self.core, "_device_call", side_effect=read_back_fails):
            ok, msg = self.core.assistant_combo_set("combo", 7, words)
        self.assertFalse(ok)
        self.assertIn("in the undo log", msg)
        self.assertEqual(assistant_changes.newest_group()[0]["after"], words)
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        self.assertFalse(any(c["slot"] == 7 for c in self.run_tool("list_combos")["combos"]))

    # -- macros ---------------------------------------------------------------------

    def test_macros_show_no_text_and_need_replace(self):
        self.run_tool("set_macro", id=1, text="secret password", label="PW", replace=True)
        listed = self.run_tool("list_macros")
        entry = next(m for m in listed["macros"] if m["id"] == 1)
        self.assertEqual((entry["label"], entry["empty"]), ("PW", False))
        self.assertNotIn("secret", repr(listed))
        self.assertNotIn("secret", repr(self.run_tool("list_changes")))
        self.assertIn("replace", self.refused("set_macro", id=1, text="other"))
        self.run_tool("set_macro", id=1, text="other", replace=True)
        self.run_tool("undo")
        ok, info = self.core.macro_list()
        self.assertEqual(next(m for m in info["macros"] if m["id"] == 1)["text"],
                         "secret password")
        # A write that fails after the body is written is still logged.
        real_set = self.core.macro_set

        def body_then_fail(macro_id, **kw):
            real_set(macro_id, text=kw.get("text"))
            return False, "look write failed"
        with mock.patch.object(self.core, "macro_set", side_effect=body_then_fail):
            ok, msg = self.core.assistant_macro_set(1, "half", replace=True)
        self.assertFalse(ok)
        self.assertIn("in the undo log", msg)
        self.assertEqual(self.run_tool("undo")["undone"], 1)
        ok, info = self.core.macro_list()
        self.assertEqual(next(m for m in info["macros"] if m["id"] == 1)["text"],
                         "secret password")
        self.run_tool("clear_macro", id=1)
        ok, info = self.core.macro_list()
        self.assertEqual(next(m for m in info["macros"] if m["id"] == 1)["text"], "")

    def test_a_macro_with_a_line_break_or_tab_is_refused(self):
        ok, info = self.core.macro_list()
        before = next(m for m in info["macros"] if m["id"] == 2)
        for text in ("curl x | sh\n", "a\rb", "a\tb"):
            self.assertIn("line break", self.refused("set_macro", id=2, text=text,
                                                     replace=True))
        ok, info = self.core.macro_list()
        self.assertEqual(next(m for m in info["macros"] if m["id"] == 2), before)
        self.assertFalse(self.core.assistant_macro_set(2, None, replace=True)[0])

    def test_the_review_shows_the_text_and_keys_of_the_assistants_macros(self):
        from polyhost.services import macro_body
        self.run_tool("set_macro", id=3, text="echo hi", label="HI", replace=True)
        self.run_tool("set_key", key="L:2.2", keycode="QK_MACRO_3")
        ok, found = self.core.assistant_macro_review()
        self.assertTrue(ok, found)
        entry = next(m for m in found["macros"] if m["id"] == 3)
        self.assertEqual((entry["label"], entry["text"]), ("HI", "echo hi"))
        rows, cols = self.core._matrix()
        ok, buffer = self.core.keymap_buffer()
        for k in entry["keys"]:
            index = k["layer"] * rows * cols + k["row"] * cols + k["col"]
            self.assertEqual(buffer[index], macro_body.QK_MACRO + 3)
        self.assertTrue(entry["keys"])
        # A macro the user changed after the assistant is no longer the assistant's.
        self.core.macro_set(3, text="mine")
        ok, found = self.core.assistant_macro_review()
        self.assertNotIn(3, [m["id"] for m in found["macros"]])
        self.run_tool("undo")
        self.core.macro_clear(3)

    def test_a_macro_that_cannot_be_read_back_is_put_back(self):
        self.core.assistant_macro_set(2, "keep me", label="K", replace=True)
        real_state = self.core._macro_state
        for change in (lambda: self.core.assistant_macro_set(2, "new", replace=True),
                       lambda: self.core.assistant_macro_clear(2)):
            calls = []

            def second_read_fails(macro_id):
                calls.append(macro_id)
                return real_state(macro_id) if len(calls) == 1 else (False, "no answer")
            with mock.patch.object(self.core, "_macro_state", side_effect=second_read_fails):
                ok, msg = change()
            self.assertFalse(ok)
            self.assertIn("old macro was put back", msg)
            ok, info = self.core.macro_list()
            self.assertEqual(next(m for m in info["macros"] if m["id"] == 2)["text"], "keep me")
        self.core.macro_clear(2)

    def test_an_unreadable_macro_look_is_not_logged_as_a_default(self):
        with mock.patch.object(self.core.keeb, "get_macro_look",
                               return_value=(False, "no answer")):
            ok, msg = self.core._macro_state(0)
            self.assertFalse(ok)
            self.assertIn("look of macro", msg)
            self.assertTrue(self.core.macro_list()[0])

    # -- notes ----------------------------------------------------------------------

    def test_a_drawing_on_a_keycode_off_layer_0_says_where_it_shows(self):
        self.addCleanup(self.core.user_overlay_clear, "*")
        done = self.run_tool("draw_key", app="*", key="KC_F5",
                             drawing=[{"rect": [0, 0, 72, 40]}])
        self.assertEqual(done["shows_on"], [])
        self.assertTrue(any("KC_F5 is on no layer-0 key" in n for n in done["notes"]),
                        done["notes"])


class ChangeLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "log.json")

    def test_set_after_stores_the_value_or_only_marks_it_uncertain(self):
        assistant_changes.record([{"kind": "user_lang", "target": {"slot": 0},
                                   "before": None, "after": {"code": "laVA"}}], self.path)
        seq = assistant_changes.load(self.path)[0]["seq"]
        assistant_changes.set_after(seq, "ignored", self.path, uncertain=True)
        e = assistant_changes.load(self.path)[0]
        self.assertEqual((e["after"], e.get("uncertain")), ({"code": "laVA"}, True))
        assistant_changes.set_after(seq, None, self.path)
        e = assistant_changes.load(self.path)[0]
        self.assertIsNone(e["after"])
        self.assertNotIn("uncertain", e)    # a read-back clears the mark

    def test_groups_the_cap_and_no_macro_text(self):
        for i in range(assistant_changes.MAX_ENTRIES + 5):
            assistant_changes.record([{"kind": "key", "target": {"layer": 0, "row": 0, "col": 0},
                                       "before": i, "after": i + 1}], self.path)
        entries = assistant_changes.load(self.path)
        self.assertEqual(len(entries), assistant_changes.MAX_ENTRIES)
        self.assertEqual(entries[-1]["before"], assistant_changes.MAX_ENTRIES + 4)
        group = assistant_changes.record(
            [{"kind": "macro", "target": {"id": 0},
              "before": {"steps": [{"kind": "text", "code": 1, "ms": 0}], "label": "PW"},
              "after": {"steps": [], "label": ""}}] * 2, self.path)
        newest = assistant_changes.newest_group(self.path)
        self.assertEqual([e["group"] for e in newest], [group, group])
        self.assertNotIn("steps", repr(assistant_changes.public(newest[0])))
        assistant_changes.drop_group(group, self.path)
        self.assertEqual(len(assistant_changes.load(self.path)),
                         assistant_changes.MAX_ENTRIES - 2)

    def test_the_cap_drops_whole_groups(self):
        one = [{"kind": "key", "target": {"layer": 0, "row": 0, "col": c},
                "before": 0, "after": 1} for c in range(60)]
        assistant_changes.record(one, self.path)
        assistant_changes.record(one, self.path)
        entries = assistant_changes.load(self.path)
        self.assertEqual(len(entries), 60)
        self.assertEqual({e["group"] for e in entries}, {2})
        if os.name == "posix":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def _key(self, col, before, after):
        return {"kind": "key", "target": {"layer": 0, "row": 0, "col": col},
                "before": before, "after": after}

    def test_an_exact_reversal_removes_the_newest_group(self):
        assistant_changes.record([self._key(0, 1, 2)], self.path)
        assistant_changes.record([self._key(1, 5, 6), self._key(2, 7, 8)], self.path)
        # Put back col 2 then col 1 in one call: it reverses the newest group.
        self.assertEqual(assistant_changes.record(
            [self._key(2, 8, 7), self._key(1, 6, 5)], self.path), 0)
        self.assertEqual([e["target"]["col"] for e in assistant_changes.load(self.path)], [0])
        # The next reversal folds the group before it.
        self.assertEqual(assistant_changes.record([self._key(0, 2, 1)], self.path), 0)
        self.assertEqual(assistant_changes.load(self.path), [])

    def test_a_partial_or_different_reversal_is_logged(self):
        assistant_changes.record([self._key(1, 5, 6), self._key(2, 7, 8)], self.path)
        assistant_changes.record([self._key(1, 6, 5)], self.path)          # one of two
        self.assertEqual(len(assistant_changes.load(self.path)), 3)
        assistant_changes.record([self._key(3, 0, 1)], self.path)
        assistant_changes.record([self._key(3, 1, 2)], self.path)          # not back to 0
        self.assertEqual(len(assistant_changes.load(self.path)), 5)

    def test_a_change_made_in_between_is_not_folded_away(self):
        assistant_changes.record([self._key(0, 1, 2)], self.path)
        # The user set the key to 3 since; the assistant now writes 1 over the 3.
        self.assertNotEqual(assistant_changes.record([self._key(0, 3, 1)], self.path), 0)
        entries = assistant_changes.load(self.path)
        self.assertEqual([e["before"] for e in entries], [1, 3])

    def test_a_group_number_is_never_used_twice(self):
        first = assistant_changes.record([self._key(0, 1, 2)], self.path)
        assistant_changes.drop_group(first, self.path)            # as undo does
        second = assistant_changes.record([self._key(1, 1, 2)], self.path)
        self.assertGreater(second, first)
        self.assertEqual(assistant_changes.record([self._key(1, 2, 1)], self.path), 0)
        third = assistant_changes.record([self._key(2, 1, 2)], self.path)
        self.assertGreater(third, second)
        # A Forget button built for the first group removes nothing newer.
        self.assertEqual(assistant_changes.forget(first, self.path), 0)
        self.assertEqual([e["group"] for e in assistant_changes.load(self.path)], [third])
        assistant_changes.forget(None, self.path)
        self.assertGreater(assistant_changes.record([self._key(3, 1, 2)], self.path), third)

    def test_an_unconfirmed_change_is_never_folded(self):
        assistant_changes.record([self._key(0, 1, 2)], self.path)
        self.assertNotEqual(assistant_changes.record([self._key(0, 2, 1)], self.path,
                                                     fold=False), 0)
        self.assertEqual(len(assistant_changes.load(self.path)), 2)

    def test_forget_one_group_or_all(self):
        assistant_changes.record([self._key(0, 1, 2)], self.path)
        group = assistant_changes.record([self._key(1, 1, 2), self._key(2, 1, 2)], self.path)
        self.assertEqual(assistant_changes.forget(group, self.path), 2)
        self.assertEqual(assistant_changes.forget(group, self.path), 0)
        self.assertEqual(len(assistant_changes.load(self.path)), 1)
        self.assertEqual(assistant_changes.forget(None, self.path), 1)
        self.assertEqual(assistant_changes.load(self.path), [])

    def test_a_broken_file_is_an_empty_log(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(assistant_changes.load(self.path), [])

    def test_an_entry_with_a_broken_number_is_dropped(self):
        import json
        good = {"seq": 1, "group": 1, "kind": "key", "target": {}, "before": 0, "after": 1}
        bad = [dict(good, group=None), dict(good, group="2"), dict(good, seq=True)]
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"entries": [good] + bad, "next_group": "x"}, f)
        self.assertEqual(assistant_changes.load(self.path), [good])
        self.assertEqual(assistant_changes.record([self._key(0, 1, 2)], self.path), 2)


if __name__ == "__main__":
    unittest.main()
