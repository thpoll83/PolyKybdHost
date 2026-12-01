"""The player's C&C Remastered key bindings (game_assets/cncr_keys.py), the
command table they are named by (game_assets/cncr_commands.json), and the
C&C Remastered overlay remapped to them. Synthetic settings files in the
format of a user's Player_TD_settings_1.bin: a 36-byte "CH" header and one
zlib stream that holds a block per changed binding."""
import json
import os
import struct
import tempfile
import unittest
import unittest.mock as mock
import zlib
from pathlib import Path

import yaml

from polyhost.device.keys import KeyCode, Modifier
from polyhost.services.game_assets import build
from polyhost.services.game_assets import cncr_keys as keys
from polyhost.services.game_assets.westwood_td import reader as td
from tests.services.game_assets_ra_test import cells

SPEC = build.RES / "overlay_sources" / "cnc_remastered" / "cnc_remastered.yaml"
PRIMARY = "cnc_remastered_template.mods.png"
OVERLAYS = build.RES / "overlays"
SCATTER, LEGACY, SIDEBAR = 4102, 4100, 4113
QUOTE, NUMPAD0 = 0xDE, 0x60


def block(mods: int, vk: int, command: int) -> bytes:
    """One binding block, with the chunk header the game writes before it."""
    fields = b"".join(bytes([i, 4]) + struct.pack("<I", v)
                      for i, v in enumerate((0x73F64985, mods, vk, command)))
    return b"\x00\x00\x18\x00\x00\x00" + fields


def settings_file(*blocks: bytes, magic: bytes = b"CH") -> bytes:
    payload = b"\x00" * 40 + b"".join(blocks) + b"\x01\x02\x03" * 20
    return magic + b"\x02\x01\x01\xff\xff\xff" + bytes(28) + zlib.compress(payload)


class ParseTest(unittest.TestCase):

    def parsed(self, *blocks):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Player_TD_settings_1.bin"
            p.write_bytes(settings_file(*blocks))
            return keys.bindings(p)

    def test_the_default_keys_have_no_block(self):
        self.assertEqual(self.parsed(), {})

    def test_the_users_three_rebinds(self):
        got = self.parsed(block(4, QUOTE, LEGACY), block(0, QUOTE, SCATTER), block(2, QUOTE, SIDEBAR))
        self.assertEqual(got, {"COMMAND_CNC_LEGACY_RENDERING_TOGGLE": ["ALT+QUOTE"],
                               "COMMAND_CNC_SCATTER": ["QUOTE"],
                               "COMMAND_CNC_SIDEBAR_TOGGLE": ["CTRL+QUOTE"]})

    def test_ctrl_and_alt_together(self):
        self.assertEqual(self.parsed(block(6, 0x47, SCATTER)), {"COMMAND_CNC_SCATTER": ["ALT+CTRL+G"]})

    def test_a_modifier_not_known_keeps_the_default(self):
        """The Shift bit was never seen; a guess could move an icon to a wrong key."""
        self.assertEqual(self.parsed(block(1, 0x47, SCATTER), block(8, 0x47, SIDEBAR)), {})

    def test_a_command_number_not_known_is_left_out(self):
        self.assertEqual(self.parsed(block(0, 0x47, 0xFFFF)), {})

    def test_a_key_with_no_keycap_cell_unbinds(self):
        self.assertEqual(self.parsed(block(0, NUMPAD0, SCATTER)), {"COMMAND_CNC_SCATTER": []})

    def test_two_keys_for_one_command(self):
        got = self.parsed(block(0, 0x47, SCATTER), block(2, 0x47, SCATTER), block(0, 0x47, SCATTER))
        self.assertEqual(got, {"COMMAND_CNC_SCATTER": ["G", "CTRL+G"]})

    def test_another_file_is_refused(self):
        for data in (settings_file(magic=b"XX"), b"CH", b"CH" + bytes(34) + b"not zlib at all"):
            with self.subTest(data=data[:8]):
                with self.assertRaises(ValueError):
                    keys.unpack(data)

    def test_a_cut_off_file_is_refused(self):
        """A truncated stream could still hold a whole block; its other
        blocks would be missing, so the file is refused as a whole."""
        whole = settings_file(block(0, QUOTE, SCATTER), block(2, QUOTE, SIDEBAR))
        with self.assertRaises(ValueError):
            keys.unpack(whole[:-6])
        self.assertTrue(keys.unpack(whole))

    def test_data_that_unpacks_too_large_is_refused(self):
        data = b"CH" + bytes(34) + zlib.compress(bytes(keys.MAX_DATA + 1))
        with self.assertRaises(ValueError):
            keys.unpack(data)

    def test_a_huge_file_is_refused_with_a_bounded_read(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Player_TD_settings_1.bin"
            with open(p, "wb") as f:
                f.truncate(keys.MAX_FILE + 1)
            with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("read")):
                with self.assertRaises(ValueError):
                    keys.bindings(p)

    def test_a_file_that_grows_after_a_size_check_is_read_with_a_bound(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Player_TD_settings_1.bin"
            p.write_bytes(bytes(100))
            with mock.patch.object(keys, "MAX_FILE", 10), \
                 mock.patch("os.path.getsize", return_value=5), \
                 mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
                with self.assertRaises(ValueError):
                    keys.bindings(p)

    def test_no_file(self):
        self.assertIsNone(keys.bindings(None))


class SnapshotTest(unittest.TestCase):
    """build._snapshot, which reads the settings file once for the hash and
    the parse (CodeRabbit on PolyKybdHost#1087)."""

    def test_a_file_that_grows_after_the_size_check_is_read_with_a_bound(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Player_TD_settings_1.bin"
            p.write_bytes(bytes(100))
            with mock.patch.object(build, "MAX_KEY_FILE", 10), \
                 mock.patch.object(build.os.path, "getsize", return_value=5), \
                 mock.patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
                with self.assertRaises(ValueError):
                    build._snapshot(p)

    def test_a_file_within_the_limit_is_read_whole(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Player_TD_settings_1.bin"
            data = settings_file(block(0, QUOTE, SCATTER))
            p.write_bytes(data)
            self.assertEqual(build._snapshot(p), data)


class CacheKeyTest(unittest.TestCase):
    """A new command table in a release must rebuild the copy (Sourcery on
    PolyKybdHost#1087)."""

    def test_the_command_table_keys_the_copy(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "Player_TD_settings_1.bin"
            p.write_bytes(settings_file(block(0, QUOTE, SCATTER)))
            spec = build.load_spec(SPEC)
            with mock.patch.object(keys, "find", return_value=p):
                player, complete, files, digests = build.bindings_source(spec, None, {})
        self.assertEqual(player, {"COMMAND_CNC_SCATTER": ["QUOTE"]})
        self.assertFalse(complete)
        self.assertEqual(files, [p, keys.COMMANDS])
        self.assertEqual(len(digests), 1)


class CommandTableTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.table = json.loads(keys.COMMANDS.read_text(encoding="utf-8"))

    def test_known_numbers(self):
        """From the user's settings file and the client's Input_Log."""
        for name, number in (("COMMAND_CNC_SCATTER", 4102), ("COMMAND_CNC_LEGACY_RENDERING_TOGGLE", 4100),
                             ("COMMAND_CNC_SIDEBAR_TOGGLE", 4113), ("COMMAND_MOUSE_PRIMARY_DOWN", 3072),
                             ("COMMAND_DISMISS_DIALOG", 2613)):
            with self.subTest(name=name):
                self.assertEqual(self.table[name], number)

    def test_no_number_twice_and_no_gap_in_the_cnc_commands(self):
        self.assertEqual(len(set(self.table.values())), len(self.table))
        cnc = sorted(v for k, v in self.table.items() if k.startswith("COMMAND_CNC_"))
        self.assertEqual(cnc, list(range(4096, 4146)))

    def test_every_command_of_the_overlay_has_a_number(self):
        spec = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
        named = {b["command"] for b in spec["bindings"] if "command" in b}
        self.assertEqual(sorted(named - set(self.table)), [])
        self.assertEqual(spec["game_assets"]["bindings"], "cncr")

    def test_an_installed_app_keeps_the_table(self):
        """The installer and the updater leave out the overlay_sources files
        other than the .yaml specs; the reader would then keep the defaults."""
        from polyhost.services import updater
        rel = keys.COMMANDS.relative_to(build.RES.parents[1]).as_posix()
        self.assertFalse(updater.is_build_only(rel), rel)


class FindTest(unittest.TestCase):

    def test_the_newest_file_in_the_steam_cloud_and_documents(self):
        with tempfile.TemporaryDirectory() as d:
            root, docs = Path(d) / "Steam", Path(d) / "Documents"
            cloud = root / "userdata" / "123" / str(keys.STEAM_APP) / "remote" / "Player_TD_settings_1.bin"
            local = docs / "CnCRemastered" / "Player_TD_settings_1.bin"
            other = root / "userdata" / "123" / "999" / "remote" / "Player_TD_settings_1.bin"
            ra = cloud.with_name("Player_RA_settings_1.bin")
            for p, when in ((cloud, 1_000_000_000), (local, 2_000_000_000), (other, 2_100_000_000),
                            (ra, 2_200_000_000)):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(settings_file())
                os.utime(p, (when, when))
            with mock.patch.object(keys, "_steam_roots", return_value=[root]), \
                 mock.patch.object(keys.key_files, "documents_dirs", return_value=[docs]):
                self.assertEqual(keys.find(), local)
                os.utime(cloud, (2_050_000_000, 2_050_000_000))
                self.assertEqual(keys.find(), cloud)

    def test_nothing_found(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(keys, "_steam_roots", return_value=[Path(d)]), \
                 mock.patch.object(keys.key_files, "documents_dirs", return_value=[Path(d)]):
                self.assertIsNone(keys.find())


class RemapTest(unittest.TestCase):
    """The shipped overlay remapped without the classic game files
    (build.keys_only), as for a Remastered player."""

    MODS = (Modifier.NO_MOD, Modifier.CTRL, Modifier.ALT, Modifier.SHIFT)

    @classmethod
    def setUpClass(cls):
        cls.shipped = {m: cells(OVERLAYS / PRIMARY, m) for m in cls.MODS}

    def built(self, data: bytes | None):
        with tempfile.TemporaryDirectory() as d:
            path = None
            if data is not None:
                path = Path(d) / "Player_TD_settings_1.bin"
                path.write_bytes(data)
            settings = {"game_cnc_data_dir": str(Path(d) / "none"), "game_cnc_faction": "gdi"}.get
            with mock.patch.object(keys, "find", return_value=path), \
                 mock.patch.object(td, "install_candidates", return_value=[]), \
                 mock.patch.object(td, "find", return_value=None):
                out = build.build(PRIMARY, SPEC, settings, Path(d) / "c")
                return None if out is None else {m: cells(out, m) for m in self.MODS}

    def changed(self, got):
        return {(m.name, KeyCode(k).name) for m in self.MODS
                for k in set(self.shipped[m]) | set(got[m]) if self.shipped[m].get(k) != got[m].get(k)}

    def test_the_default_keys_make_no_copy(self):
        self.assertIsNone(self.built(settings_file()))
        self.assertIsNone(self.built(None))

    def test_the_users_rebinds_move_three_icons(self):
        got = self.built(settings_file(block(4, QUOTE, LEGACY), block(0, QUOTE, SCATTER),
                                       block(2, QUOTE, SIDEBAR)))
        nm, ctrl, alt = Modifier.NO_MOD, Modifier.CTRL, Modifier.ALT
        self.assertEqual(self.changed(got), {("NO_MOD", "KC_SPACE"), ("NO_MOD", "KC_X"), ("NO_MOD", "KC_QUOTE"),
                                             ("CTRL", "KC_S"), ("CTRL", "KC_QUOTE"), ("ALT", "KC_QUOTE")})
        q = KeyCode.KC_QUOTE.value
        self.assertEqual(got[nm][q], self.shipped[nm][KeyCode.KC_X.value])
        self.assertEqual(got[alt][q], self.shipped[nm][KeyCode.KC_SPACE.value])
        self.assertEqual(got[ctrl][q], self.shipped[ctrl][KeyCode.KC_S.value])
        self.assertEqual(got[nm][KeyCode.KC_ESCAPE.value], self.shipped[nm][KeyCode.KC_ESCAPE.value])

    def test_an_unreadable_file_leaves_the_defaults(self):
        self.assertIsNone(self.built(b"CH" + bytes(40)))


if __name__ == "__main__":
    unittest.main()
