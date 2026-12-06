"""OpenZ: its key bindings in Unity's PlayerPrefs (game_assets/openz_keys.py),
the shipped overlay remapped to them, the bindings source that reads its
bytes itself (build.bindings_source with ``snapshot()``), and the mapping
entry. Synthetic PlayerPrefs in the formats Unity writes, with the entries
OzBindings.cs saves at OpenZ commit a1ef1af."""
import json
import os
import plistlib
import sys
import tempfile
import types
import unittest
import unittest.mock as mock
from pathlib import Path

import yaml

from polyhost.device.keys import KeyCode, Modifier
from polyhost.handler.common import find_matching_entry, mapping_key
from polyhost.services.game_assets import build, openz_keys
from tests.services.game_assets_ra_test import cells

SPEC = build.RES / "overlay_sources" / "openz" / "openz.yaml"
TEMPLATE = "openz_template.mods.png"
MAPPING = build.RES / "overlay-mapping.poly.yaml"
MODS = (Modifier.NO_MOD, Modifier.CTRL, Modifier.ALT, Modifier.SHIFT)
K = {"K": 25, "J": 24, "C": 17, "P": 30, "F3": 96, "NUMPAD1": 85, "MINUS": 13, "DIGIT1": 41, "F9": 102}


def snap(prefs: dict) -> bytes:
    return json.dumps(prefs, sort_keys=True).encode()


def xml_prefs(prefs: dict) -> str:
    lines = "".join(f'\t<pref name="{k}" type="int">{v}</pref>\n' for k, v in prefs.items())
    return ('<unity_prefs version_major="1" version_minor="1">\n'
            '\t<pref name="oz_difficulty" type="int">2</pref>\n'
            '\t<pref name="oz_name" type="string">b3o=</pref>\n'
            f"{lines}</unity_prefs>\n")


class KeysTest(unittest.TestCase):

    def test_no_entries_are_the_defaults(self):
        got = openz_keys.bindings(None, snap({}))
        self.assertEqual(got["NextRobot"], ["R"])
        self.assertEqual(got["AllRobots"], ["CTRL+R"])
        self.assertEqual(got["LastMessage"], ["SPACE"])
        self.assertEqual(got["HideHud"], ["F10"])
        self.assertEqual(set(got), {a for a, _, _ in openz_keys.DEFS})
        self.assertTrue(openz_keys.BINDINGS_COMPLETE)
        self.assertIsNone(openz_keys.bindings(None, None))

    def test_a_saved_key_and_ctrl_actions(self):
        got = openz_keys.bindings(None, snap({"oz_key_NextRobot": K["K"], "oz_key_AllCannons": K["J"],
                                              "oz_key_HelpOverlay": K["F3"]}))
        self.assertEqual(got["NextRobot"], ["K"])
        self.assertEqual(got["AllCannons"], ["CTRL+J"])
        self.assertEqual(got["HelpOverlay"], ["F3"])

    def test_a_reserved_or_unknown_value_is_the_default(self):
        for value in (0, -3, K["MINUS"], K["DIGIT1"], K["F9"], 60, 127, 5000, "17", True):
            with self.subTest(value=value):
                self.assertEqual(openz_keys.bindings(None, snap({"oz_key_Patrol": value}))["Patrol"], ["Q"])

    def test_num_lock_has_a_cell(self):
        self.assertEqual(openz_keys.bindings(None, snap({"oz_key_Patrol": 73}))["Patrol"], ["NUMLOCK"])

    def test_a_key_with_no_keycap_cell_is_unbound(self):
        self.assertEqual(openz_keys.bindings(None, snap({"oz_key_StopUnits": K["NUMPAD1"]}))["StopUnits"], [])

    def test_an_old_map_keeps_the_gun_key_on_p(self):
        """OzBindings.Load: no PlaceCannon entry and a plain action moved onto C."""
        self.assertEqual(openz_keys.resolve({"oz_key_ExitCrew": K["C"]})["PlaceCannon"], "P")
        self.assertEqual(openz_keys.resolve({"oz_key_ExitCrew": K["C"], "oz_key_PlaceCannon": K["J"]})
                         ["PlaceCannon"], "J")
        self.assertEqual(openz_keys.resolve({"oz_key_AllCannons": K["K"]})["PlaceCannon"], "C")

    def test_bad_data_is_refused(self):
        for data in (b"{", b"[1, 2]", b"x" * (openz_keys.MAX_FILE + 1)):
            with self.subTest(data=data[:8]), self.assertRaises(ValueError):
                openz_keys.bindings(None, data)

    def test_every_action_but_repair_is_in_the_spec_with_its_default(self):
        spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
        drawn = {b["command"]: (str(b["key"]), b.get("mods", [])) for b in spec["bindings"] if "command" in b}
        want = {a: (d, ["CTRL"] if ctrl else []) for a, d, ctrl in openz_keys.DEFS if a != "RepairVehicles"}
        self.assertEqual(drawn, want)
        self.assertEqual(spec["game_assets"]["bindings"], "openz")

    def test_every_key_name_has_a_keycap_cell(self):
        for name in openz_keys.KEYS.values():
            with self.subTest(name=name):
                build.key_token(name)


class SnapshotTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for p in (mock.patch.object(Path, "home", return_value=self.home),
                  mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""})):
            p.start()
            self.addCleanup(p.stop)

    def test_linux_prefs_file(self):
        with mock.patch.object(sys, "platform", "linux"):
            self.assertIsNone(openz_keys.snapshot())
            path = self.home / ".config" / "unity3d" / "OpenZ" / "OpenZ" / "prefs"
            path.parent.mkdir(parents=True)
            path.write_text(xml_prefs({"oz_key_NextGun": K["K"]}), encoding="utf-8")
            self.assertEqual(json.loads(openz_keys.snapshot()), {"oz_key_NextGun": K["K"]})
            with mock.patch.object(openz_keys, "MAX_FILE", 16), self.assertRaises(ValueError):
                openz_keys.snapshot()

    def test_xdg_config_home_comes_first(self):
        conf = self.home / "conf"
        path = conf / "unity3d" / "OpenZ" / "OpenZ" / "prefs"
        path.parent.mkdir(parents=True)
        path.write_text(xml_prefs({"oz_key_Patrol": K["J"]}), encoding="utf-8")
        with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(conf)}):
            self.assertEqual(openz_keys.prefs_files()[0], path)
            self.assertEqual(json.loads(openz_keys.snapshot()), {"oz_key_Patrol": K["J"]})

    def test_macos_plist(self):
        path = self.home / "Library" / "Preferences" / "com.OpenZ.OpenZ.plist"
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({"oz_key_HoldPosition": K["K"], "oz_key_X": "text", "oz_speed": 2.0,
                                         "oz_key_Bool": True}, fmt=plistlib.FMT_BINARY))
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(json.loads(openz_keys.snapshot()), {"oz_key_HoldPosition": K["K"]})
            for bad in (b"not a plist", b'<?xml version="1.0"?><plist><dict><key>oz_key_'):
                path.write_bytes(bad)       # a binary plist cut short, an XML one cut short (ExpatError)
                with self.subTest(bad=bad[:12]), self.assertRaises(ValueError):
                    openz_keys.snapshot()

    def test_windows_registry(self):
        values = [("oz_key_NextRobot_h3164012399", K["K"], 4), ("oz_key_Patrol_h12", b"\x01", 3),
                  ("oz_difficulty_h99", 2, 4), ("oz_key_Stop", K["J"], 4)]
        key = mock.MagicMock()
        key.__enter__.return_value = key
        fake = types.SimpleNamespace(HKEY_CURRENT_USER=1, REG_DWORD=4, OpenKey=mock.Mock(return_value=key))

        def enum(_key, i):
            if i >= len(values):
                raise OSError("no more")
            return values[i]
        fake.EnumValue = enum
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(sys.modules, {"winreg": fake}):
            self.assertEqual(json.loads(openz_keys.snapshot()), {"oz_key_NextRobot": K["K"]})
            fake.OpenKey.assert_called_once_with(1, r"Software\OpenZ\OpenZ")
            # A key with more values than the reader reads is refused, not cut short.
            with mock.patch.object(openz_keys, "MAX_VALUES", 4):
                self.assertEqual(len(json.loads(openz_keys.snapshot())), 1)
            with mock.patch.object(openz_keys, "MAX_VALUES", 3), self.assertRaises(ValueError):
                openz_keys.snapshot()
            fake.OpenKey.side_effect = OSError("no key")
            self.assertIsNone(openz_keys.snapshot())


class RemapTest(unittest.TestCase):
    """The shipped overlay with the icons moved to the player's keys."""

    def built(self, data):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(openz_keys, "snapshot", return_value=data):
            out = build.build(TEMPLATE, SPEC, {}.get, Path(d) / "c")
            return None if out is None else {m: cells(out, m) for m in MODS}

    def changed(self, a, b):
        return {(m, KeyCode(k).name) for m in a for k in set(a[m]) | set(b[m]) if a[m].get(k) != b[m].get(k)}

    def setUp(self):
        self.shipped = {m: cells(build.RES / "overlays" / TEMPLATE, m) for m in MODS}

    def test_the_defaults_move_nothing(self):
        self.assertEqual(self.changed(self.shipped, self.built(snap({}))), set())

    def test_without_prefs_there_is_no_copy(self):
        self.assertIsNone(self.built(None))

    def test_a_rebind_moves_one_icon(self):
        got = self.built(snap({"oz_key_NextRobot": K["K"], "oz_key_AllVehicles": K["J"]}))
        nm, ctrl = Modifier.NO_MOD, Modifier.CTRL
        self.assertEqual(self.changed(self.shipped, got), {(nm, "KC_R"), (nm, "KC_K"), (ctrl, "KC_V"), (ctrl, "KC_J")})
        self.assertEqual(got[nm][KeyCode.KC_K.value], self.shipped[nm][KeyCode.KC_R.value])
        self.assertEqual(got[ctrl][KeyCode.KC_J.value], self.shipped[ctrl][KeyCode.KC_V.value])
        self.assertEqual(got[nm][KeyCode.KC_ESCAPE.value], self.shipped[nm][KeyCode.KC_ESCAPE.value])

    def test_a_key_with_no_cell_clears_the_icon(self):
        got = self.built(snap({"oz_key_StopUnits": K["NUMPAD1"]}))
        self.assertEqual(self.changed(self.shipped, got), {(Modifier.NO_MOD, "KC_X")})

    def test_changed_prefs_are_a_new_copy(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(openz_keys, "snapshot", return_value=snap({"oz_key_Patrol": K["K"]})):
                first = build.build(TEMPLATE, SPEC, {}.get, Path(d) / "c")
            with mock.patch.object(openz_keys, "snapshot", return_value=snap({"oz_key_Patrol": K["J"]})):
                second = build.build(TEMPLATE, SPEC, {}.get, Path(d) / "c")
            self.assertNotEqual(first, second)

    def test_unreadable_prefs_leave_the_defaults(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(openz_keys, "snapshot", side_effect=ValueError("too large")), \
             self.assertLogs("PolyHost", "WARNING"):
            self.assertIsNone(build.build(TEMPLATE, SPEC, {}.get, Path(d) / "c"))

    def test_the_source_reports_no_file_and_the_hash(self):
        spec = build.load_spec(SPEC)
        data = snap({"oz_key_Patrol": K["K"]})
        with mock.patch.object(openz_keys, "snapshot", return_value=data):
            player, complete, files, digests = build.bindings_source(spec, None, {})
        self.assertEqual(player["Patrol"], ["K"])
        self.assertTrue(complete)
        self.assertEqual(files, [])
        self.assertEqual(len(digests), 1)
        with mock.patch.object(openz_keys, "snapshot", return_value=None):
            self.assertEqual(build.bindings_source(spec, None, {}), (None, True, [], []))


class RoutingTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from tests.handler.sandbox_rpg_routing_test import _overlay_handler_class
        cls.mapping = _overlay_handler_class()(yaml.safe_load(MAPPING.read_text(encoding="utf-8"))).mapping

    def test_every_program_name(self):
        # The handler lowercases the process name and drops ".exe" (active_window.py):
        # OpenZ.exe and OpenZ.app give "openz", the Linux build "openz.x86_64".
        for app in ("openz", "openz.x86_64"):
            for os_name in ("windows", "linux", "macos"):
                with self.subTest(app=app, os=os_name):
                    m = find_matching_entry("OpenZ", self.mapping[mapping_key(app, self.mapping)], None, os_name)
                    self.assertEqual(m["overlay"], TEMPLATE)
                    self.assertEqual(m["game_assets"], "openz/openz.yaml")

    def test_the_overlay_file_exists(self):
        self.assertTrue((build.RES / "overlays" / TEMPLATE).is_file())


if __name__ == "__main__":
    unittest.main()
