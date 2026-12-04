"""OpenD2K, the open-source rebuild of Dune 2000: its folders and settings.ini
(game_assets/opend2k.py), its control scheme as key bindings
(game_assets/opend2k_keys.py), the Dune 2000 art reader finding the data it
plays (westwood_d2k), the overlay drawn from that data, and the mapping entry.
Synthetic files in the layout of OpenD2K v0.0.4's source."""
import os
import sys
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path

import yaml

from polyhost.device.keys import KeyCode, Modifier
from polyhost.handler.common import find_matching_entry, mapping_key
from polyhost.services.game_assets import build, opend2k, opend2k_keys
from polyhost.services.game_assets.westwood_d2k import reader as d2k
from tests.services.game_assets_dune_test import cells, make_d2k_files

SPEC = build.RES / "overlay_sources" / "opend2k" / "opend2k.yaml"
TEMPLATE = "opend2k_template.mods.png"
MAPPING = build.RES / "overlay-mapping.poly.yaml"


def opend2k_data(folder: Path) -> Path:
    """A data folder as OpenD2K reads it: DATA.R16, and the palette in bin/."""
    make_d2k_files(folder, frames=2000)
    (folder / "bin").mkdir()
    (folder / "PALETTE.BIN").rename(folder / "bin" / "Palette.bin")
    return folder


class FoldersTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.pref = self.home / ".local" / "share" / "OpenD2K" / "Dune 2000"
        for p in (mock.patch.object(Path, "home", return_value=self.home),
                  mock.patch.object(sys, "platform", "linux"),
                  mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "", "APPDATA": ""})):
            p.start()
            self.addCleanup(p.stop)

    def test_the_system_settings_folder_per_platform(self):
        self.assertEqual(opend2k.pref_dirs(), [self.pref])
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertEqual(opend2k.pref_dirs(),
                             [self.home / "Library" / "Application Support" / "OpenD2K" / "Dune 2000"])
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.dict(os.environ, {"APPDATA": str(self.home / "AppData")}):
            self.assertEqual(opend2k.pref_dirs(), [self.home / "AppData" / "OpenD2K" / "Dune 2000"])
        game = self.home / "OpenD2K-0.0.4"
        self.assertEqual(opend2k.pref_dirs(game)[:2], [game / "UserData", game / "OpenD2K Data"])

    def test_the_data_folder_in_settings_comes_first(self):
        chosen = opend2k_data(self.home / "Games" / "Dune 2000" / "data")
        unpacked = opend2k_data(self.pref / "GameData" / "Dune 2000 Gruntmods Edition 1.6.7" / "Dune 2000" / "data")
        self.assertEqual(opend2k.data_dirs(), [unpacked])
        self.pref.mkdir(parents=True, exist_ok=True)
        (self.pref / "settings.ini").write_text(f"graphics=enhanced\ndataDir={chosen}\ncontrols=original\n",
                                                encoding="utf-8")
        self.assertEqual(opend2k.data_dirs(), [chosen, unpacked])
        self.assertEqual(d2k.find("")["sprites"].parent, chosen)

    def test_a_portable_data_path_and_the_game_folder(self):
        """``@portable/`` names a folder of a portable build; the game folder
        (the hint) is searched for data, Dune 2000/data and portable/."""
        self.pref.mkdir(parents=True)
        (self.pref / "settings.ini").write_text("dataDir=@portable/Dune 2000/data\n", encoding="utf-8")
        game = self.home / "OpenD2K"
        beside = opend2k_data(game / "DUNE 2000" / "DATA")
        self.assertEqual(opend2k.data_dirs(game), [beside])
        self.assertEqual(d2k.find("", hint=game)["sprites"].parent, beside)

    def test_the_palette_in_bin_any_case(self):
        data = opend2k_data(self.home / "data")
        files = d2k.data_files(data)
        self.assertEqual(files["palette.bin"], data / "bin" / "Palette.bin")
        (data / "bin" / "Palette.bin").unlink()
        self.assertIsNone(d2k.data_files(data))

    def test_the_log_lists_the_opend2k_folders(self):
        opend2k_data(self.pref / "GameData" / "cd" / "Dune 2000" / "data")
        text = build.searched_text(d2k, "")
        self.assertIn(str(Path("~") / ".local" / "share" / "OpenD2K" / "Dune 2000" / "GameData" / "cd"
                          / "Dune 2000" / "data"), text)

    def test_settings_lines(self):
        got = opend2k.parse_settings(b"\xef\xbb\xbf# comment\n[x]\ncontrols = modern\nnoequals\ndataDir=C:\\a=b\n")
        self.assertEqual(got, {"controls": "modern", "dataDir": "C:\\a=b"})
        big = self.home / "settings.ini"
        big.write_bytes(b"a=b\n" * (opend2k.MAX_SETTINGS // 4 + 1))
        with self.assertRaises(ValueError):
            opend2k.read_settings(big)


class SchemeTest(unittest.TestCase):

    def test_modern_moves_make_primary_to_shift_p(self):
        self.assertEqual(opend2k_keys.bindings("settings.ini", b"controls=modern\n"),
                         {"SetPrimary": ["SHIFT+P"]})
        for text in (b"controls=original\n", b"graphics=3d\n", b""):
            with self.subTest(text=text):
                self.assertEqual(opend2k_keys.bindings("settings.ini", text), {})
        self.assertIsNone(opend2k_keys.bindings(None))
        self.assertFalse(opend2k_keys.BINDINGS_COMPLETE)

    def test_a_huge_settings_file_is_refused(self):
        with self.assertRaises(ValueError):
            opend2k_keys.bindings("settings.ini", b"x" * (opend2k_keys.MAX_FILE + 1))

    def test_every_moved_command_is_in_the_spec(self):
        spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
        named = {b["command"] for b in spec["bindings"] if "command" in b}
        self.assertLessEqual(set(opend2k_keys.MODERN), named)
        self.assertEqual(spec["game_assets"]["bindings"], "opend2k")


class BuildTest(unittest.TestCase):
    """The overlay drawn from OpenD2K's data, with and without the Modern scheme."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.data, cls.cache = opend2k_data(root / "Dune 2000" / "data"), root / "cache"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def built(self, scheme: bytes | None):
        settings = {"game_d2k_data_dir": str(self.data), "game_d2k_house": "atreides"}.get
        with tempfile.TemporaryDirectory() as d:
            path = None
            if scheme is not None:
                path = Path(d) / "settings.ini"
                path.write_bytes(scheme)
            with mock.patch.object(opend2k_keys, "find", return_value=path):
                out = build.build(TEMPLATE, SPEC, settings, self.cache)
                return {m: cells(out, m) for m in (Modifier.NO_MOD, Modifier.CTRL, Modifier.SHIFT)}

    def test_only_the_drawn_keys_change(self):
        spec = build.load_spec(SPEC)
        stems = set(spec["game_assets"]["icons"])
        got = self.built(None)
        for mod in got:
            want = {KeyCode[f"KC_{str(b['key']).upper()}"].value for b in build.bindings(spec)
                    if build.modifier(b.get("mods")) == mod and Path(b["icon"]).stem in stems}
            shipped = cells(build.RES / "overlays" / TEMPLATE, mod)
            changed = {kc for kc in set(shipped) | set(got[mod]) if shipped.get(kc) != got[mod].get(kc)}
            self.assertEqual(changed, want, mod.name)

    def test_the_modern_scheme_moves_make_primary(self):
        original, modern = self.built(b"controls=original\n"), self.built(b"controls=modern\n")
        p = KeyCode.KC_P.value
        nm, shift = Modifier.NO_MOD, Modifier.SHIFT
        self.assertEqual(modern[shift][p], original[nm][p])
        self.assertNotIn(p, {kc for kc, v in modern[nm].items() if any(v)})
        self.assertEqual({kc for kc in set(original[nm]) | set(modern[nm])
                          if original[nm].get(kc) != modern[nm].get(kc)}, {p})


class RoutingTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from tests.handler.sandbox_rpg_routing_test import _overlay_handler_class
        cls.mapping = _overlay_handler_class()(yaml.safe_load(MAPPING.read_text(encoding="utf-8"))).mapping

    def test_every_program_name_on_every_platform(self):
        # The handler lowercases the process name and drops ".exe" (active_window.py):
        # OpenD2K.exe and OpenD2K.app give "opend2k", the Linux binary and d2k.exe "d2k".
        for app in ("opend2k", "d2k"):
            for os_name in ("windows", "linux", "macos"):
                with self.subTest(app=app, os=os_name):
                    key = mapping_key(app, self.mapping)
                    m = find_matching_entry("OpenD2K", self.mapping[key], None, os_name)
                    self.assertEqual(m["overlay"], TEMPLATE)
                    self.assertEqual(m["game_assets"], "opend2k/opend2k.yaml")

    def test_the_overlay_file_exists(self):
        self.assertTrue((build.RES / "overlays" / TEMPLATE).is_file())


if __name__ == "__main__":
    unittest.main()
