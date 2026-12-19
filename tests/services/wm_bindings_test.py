"""The key bindings of a tiling window manager drawn as keycap images
(polyhost/services/wm_bindings.py), and how PolyCore sends them."""
import os
import json
import shutil
import tempfile
import threading
import unittest
import unittest.mock as mock

from polyhost.core.poly_core import PolyCore
from polyhost.services import user_overlays, wm_bindings as wm


def setUpModule():
    # A PolyCore.shutdown() in an earlier test module calls stop_hubs(), which
    # closes the hub registry for the rest of the process.
    from polyhost.handler import tiling_wm_reporter
    tiling_wm_reporter._closed = False

SWAY = """
# a comment
set $mod Mod4
set $left h
set $term foot
set $menu dmenu_path | wmenu | xargs swaymsg exec --
bindsym $mod+Return exec $term
bindsym --to-code $mod+Shift+q kill
bindsym $mod+d exec $menu
bindsym $mod+$left focus left
bindsym $mod+Shift+$left move left
bindsym $mod+1 workspace number 1
bindsym $mod+Shift+1 move container to workspace number 1
bindsym $mod+Shift+e exec swaynag -t warning -m 'Exit?' \\
    -B 'Yes' 'swaymsg exit'
bindsym $mod+a focus parent
bindsym Mod5+x exec foot
bindsym XF86AudioMute exec pactl set-sink-mute 0 toggle
mode "resize" {
    bindsym $left resize shrink width 10px
    bindsym Return mode "default"
}
bindsym $mod+r mode "resize"
bar {
    status_command while date; do sleep 1; done
}
bindsym {
    $mod+f fullscreen
    $mod+Shift+space floating toggle
}
"""

HYPRLAND = [
    {"modmask": 64, "submap": "", "key": "Q", "dispatcher": "exec", "arg": "kitty"},
    {"modmask": 64, "submap": "", "key": "C", "dispatcher": "killactive", "arg": ""},
    {"modmask": 65, "submap": "", "key": "1", "dispatcher": "movetoworkspace", "arg": "1"},
    {"modmask": 64 | 16, "submap": "", "key": "left", "dispatcher": "movefocus", "arg": "l"},
    {"modmask": 64, "submap": "resize", "key": "R", "dispatcher": "exec", "arg": "x"},
    {"modmask": 64, "submap": "", "key": "mouse:272", "dispatcher": "movewindow",
     "arg": "", "mouse": True},
    {"modmask": 128, "submap": "", "key": "X", "dispatcher": "exec", "arg": "kitty"},
    {"modmask": 64, "submap": "", "key": "S", "dispatcher": "togglespecialworkspace",
     "arg": "magic"},
]

NIRI = """
// niri config
binds {
    Mod+Shift+Slash { show-hotkey-overlay; }
    Mod+T hotkey-overlay-title="Open a Terminal: alacritty" { spawn "alacritty"; }
    Mod+D { spawn "fuzzel"; }
    Mod+Q repeat=false { close-window; }
    Mod+Left  { focus-column-left; }
    Mod+Ctrl+Left  { move-column-left; }
    Mod+1 { focus-workspace 1; }
    Mod+Shift+1 { move-column-to-workspace 1; }
    /-Mod+F { maximize-column; }
    Mod+Shift+F { fullscreen-window; }
    Print { screenshot; }
    Mod+Shift+E { quit; }
    ISO_Level3_Shift+W { close-window; }
    Mod+R {
        switch-preset-column-width;
    }
}
input { keyboard { xkb { layout "us"; } } }
"""


class ParserTest(unittest.TestCase):

    def test_sway_config(self):
        found = {(m, k): wm.i3_action(c) for m, k, c in wm.parse_i3_config(SWAY)}
        self.assertEqual(found[(("GUI",), "Return")], "terminal")
        self.assertEqual(found[(("GUI", "SHIFT"), "q")], "close")
        self.assertEqual(found[(("GUI",), "d")], "launcher")
        self.assertEqual(found[(("GUI",), "h")], "focus_l")
        self.assertEqual(found[(("GUI", "SHIFT"), "h")], "move_l")
        self.assertEqual(found[(("GUI",), "1")], "workspace")
        self.assertEqual(found[(("GUI", "SHIFT"), "1")], "to_workspace")
        self.assertEqual(found[(("GUI", "SHIFT"), "e")], "exit")    # continued line
        self.assertIsNone(found[(("GUI",), "a")])                    # no icon
        self.assertEqual(found[(("GUI",), "r")], "resize")
        self.assertEqual(found[(("GUI",), "f")], "fullscreen")       # bindsym { } block
        self.assertEqual(found[(("GUI", "SHIFT"), "space")], "floating")
        self.assertIsNone(found[((), "XF86AudioMute")])      # another program: no icon
        # Mod5 has no overlay variant; the resize mode and the bar are not the default mode.
        self.assertNotIn(((), "x"), found)
        self.assertNotIn(((), "h"), found)
        self.assertNotIn(((), "Return"), found)

    def test_sway_include_lines_are_read(self):
        main = "set $mod Mod4\ninclude ~/binds.d/*\nbindsym $mod+b splith\n"
        seen = []

        def read(pattern):
            seen.append(pattern)
            return ["bindsym $mod+v splitv\n"]
        found = wm.parse_i3_config(main, read)
        self.assertEqual(seen, ["~/binds.d/*"])
        self.assertEqual([wm.i3_action(c) for _m, _k, c in found], ["split_v", "split_h"])

    def test_a_nested_include_resolves_from_the_including_file(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "conf.d"))
        with open(os.path.join(root, "conf.d", "bindings.conf"), "w", encoding="utf-8") as f:
            f.write("include keys.conf\n")
        with open(os.path.join(root, "conf.d", "keys.conf"), "w", encoding="utf-8") as f:
            f.write("bindsym Mod4+v splitv\n")
        with open(os.path.join(root, "keys.conf"), "w", encoding="utf-8") as f:
            f.write("bindsym Mod4+v kill\n")          # the wrong file: beside the main config
        main = "include conf.d/bindings.conf\n"
        found = wm.parse_i3_config(main, wm._sway_include_reader(os.path.join(root, "config")))
        self.assertEqual([wm.i3_action(c) for _m, _k, c in found], ["split_v"])

    def test_a_self_including_glob_reads_each_file_once(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for n in range(5):      # every file includes the whole glob again
            with open(os.path.join(root, "%d.conf" % n), "w", encoding="utf-8") as f:
                f.write("include *.conf\nbindsym Mod4+%d workspace number %d\n" % (n, n))
        opened = []
        real_open = open

        def counting_open(path, *a, **kw):
            opened.append(path)
            return real_open(path, *a, **kw)
        with mock.patch("builtins.open", counting_open):
            found = wm.parse_i3_config("include *.conf\n",
                                       wm._sway_include_reader(os.path.join(root, "config")))
        self.assertEqual(len(opened), 5)                    # not 5 + 25 + 125 + 625
        self.assertEqual(sorted(k for _m, k, _c in found), ["0", "1", "2", "3", "4"])

    def test_the_include_files_are_capped_in_total(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        for n in range(wm.MAX_INCLUDE_FILES + 10):
            with open(os.path.join(root, "%03d.conf" % n), "w", encoding="utf-8") as f:
                f.write("\n")
        read = wm._sway_include_reader(os.path.join(root, "config"))
        self.assertEqual(len(read("*.conf")), wm.MAX_INCLUDE_FILES)
        self.assertEqual(read("*.conf"), [])                # the total is used up

    def test_an_include_that_is_not_a_regular_file_is_skipped(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        pipe = os.path.join(root, "pipe.conf")
        for name in ("pipe.conf", "keys.conf"):
            with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                f.write("bindsym Mod4+b splith\n")
        real_isfile, real_open = os.path.isfile, open
        opened = []

        def guarded_open(path, *a, **kw):
            opened.append(path)
            return real_open(path, *a, **kw)
        # The pipe stands for a FIFO: not a regular file, and open() would block on it.
        with mock.patch("os.path.isfile", lambda p: p != pipe and real_isfile(p)), \
                mock.patch("builtins.open", guarded_open):
            texts = [t for t, _r in wm._sway_include_reader(os.path.join(root, "config"))("*.conf")]
        self.assertEqual(texts, ["bindsym Mod4+b splith\n"])
        self.assertNotIn(pipe, opened)

    def test_the_include_reader_resolves_relative_paths(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "conf.d"))
        with open(os.path.join(root, "conf.d", "a.conf"), "w", encoding="utf-8") as f:
            f.write("bindsym Mod4+b splith\n")
        read = wm._sway_include_reader(os.path.join(root, "config"))
        self.assertEqual([t for t, _reader in read("conf.d/*")], ["bindsym Mod4+b splith\n"])
        self.assertEqual(read("missing/*"), [])

    def test_hyprland_binds(self):
        found = [(m, k, wm.hyprland_action(d, a))
                 for m, k, d, a in wm.parse_hyprland_binds(HYPRLAND)]
        self.assertEqual(found, [
            (("GUI",), "Q", "terminal"),
            (("GUI",), "C", "close"),
            (("GUI", "SHIFT"), "1", "to_workspace"),
            (("GUI",), "left", "focus_l"),          # Num Lock bit ignored
            (("GUI",), "S", "scratchpad"),
        ])
        self.assertEqual(wm.parse_hyprland_binds({"error": "x"}), [])

    def test_niri_config(self):
        found = {(m, k): wm.niri_action(a, arg) for m, k, a, arg in wm.parse_niri_config(NIRI)}
        self.assertEqual(found[(("GUI",), "T")], "terminal")
        self.assertEqual(found[(("GUI",), "D")], "launcher")
        self.assertEqual(found[(("GUI",), "Q")], "close")
        self.assertEqual(found[(("GUI",), "Left")], "focus_l")
        self.assertEqual(found[(("CTRL", "GUI"), "Left")], "move_l")
        self.assertEqual(found[(("GUI",), "1")], "workspace")
        self.assertEqual(found[(("GUI", "SHIFT"), "1")], "to_workspace")
        self.assertEqual(found[(("GUI", "SHIFT"), "F")], "fullscreen")
        self.assertEqual(found[((), "Print")], "snip")             # niri asks for a region
        self.assertEqual(found[(("GUI", "SHIFT"), "E")], "exit")
        self.assertIsNone(found[(("GUI", "SHIFT"), "Slash")])
        self.assertNotIn((("GUI",), "F"), found)        # slashdash comment
        self.assertNotIn((("GUI",), "R"), found)        # multi-line node: not read
        self.assertEqual(len(found), 11)

    def test_niri_spawn_keeps_its_argument_boundaries(self):
        self.assertEqual(wm.niri_action("spawn", '"foot" "--app-id=myterm"'), "terminal")
        self.assertEqual(wm.niri_action("spawn-sh", '"grim -g \\"$(slurp)\\" - | wl-copy"'), "snip")
        self.assertEqual(wm.niri_action("spawn-sh", '"alacritty -e htop"'), "terminal")
        self.assertIsNone(wm.niri_action("spawn-sh", '"unterminated'))
        found = wm.parse_niri_config('binds {\n    Mod+T { spawn "foot" "--app-id=t"; }\n}\n')
        self.assertEqual(found, [(("GUI",), "T", "spawn", '"foot" "--app-id=t"')])

    def test_block_comments_are_cut_in_one_pass(self):
        cut = wm._cut_block_comments
        self.assertEqual(cut("a /* x */ b /* y\n z */ c"), "a  b  c")
        self.assertEqual(cut("a /* never closed"), "a /* never closed")   # as the regex did
        self.assertEqual(cut("/**/x/* a */"), "x")
        # Many unterminated openings: the old regex was quadratic here. Each
        # opening after the first one is kept as text, so the size is unchanged.
        hostile = "/* " * 200000
        self.assertEqual(cut(hostile), hostile)

    def test_programs(self):
        cases = {"foot": "terminal", "env TERM=xterm kitty -1": "terminal",
                 "rofi -show drun": "launcher", "grim -g \"$(slurp)\" - | wl-copy": "snip",
                 "grim ~/shot.png": "screenshot", "hyprshot -m window": "screenshot_window",
                 "swaylock -f": "lock", "loginctl lock-session": "lock",
                 "i3-msg exit": "exit", "firefox": None, "'unterminated": None}
        for cmdline, action in cases.items():
            self.assertEqual(wm._program_action(cmdline), action, cmdline)

    def test_key_names(self):
        self.assertEqual(wm.key_name("Return"), "KC_ENTER")
        self.assertEqual(wm.key_name("q"), "KC_Q")
        self.assertEqual(wm.key_name("Q"), "KC_Q")
        self.assertEqual(wm.key_name("F12"), "KC_F12")
        self.assertEqual(wm.key_name("Prior"), "KC_PAGE_UP")
        self.assertIsNone(wm.key_name("XF86AudioMute"))
        for name in set(wm._KEYSYMS.values()):
            user_overlays.check_key(name)       # every target has an overlay slot

    def test_no_icon_stands_for_two_actions(self):
        icons = list(wm.ICONS.values())
        self.assertEqual(len(icons), len(set(icons)))

    def test_actions_that_differ_get_different_icons(self):
        i3 = wm.i3_action
        self.assertEqual(i3("workspace number 3"), "workspace")
        self.assertEqual(i3("workspace next"), "workspace_next")
        self.assertEqual(i3("workspace prev_on_output"), "workspace_prev")
        self.assertIsNone(i3("workspace back_and_forth"))
        self.assertEqual(i3("move container to workspace number 3"), "to_workspace")
        self.assertIsNone(i3("move container to workspace next"))
        self.assertIsNone(i3("move workspace to output left"))   # to another monitor
        self.assertIsNone(i3("move workspace output right"))
        self.assertEqual(i3("move to workspace 3"), "to_workspace")
        self.assertEqual(i3("layout tabbed"), "layout_tabbed")
        self.assertEqual(i3("layout stacking"), "layout_stacked")
        self.assertEqual(i3("layout toggle split"), "layout_toggle")
        self.assertIsNone(i3("layout toggle all"))
        self.assertEqual(i3("scratchpad show"), "scratchpad")
        self.assertEqual(i3("move scratchpad"), "to_scratchpad")
        self.assertEqual(i3("reload"), "reload")
        self.assertIsNone(i3("restart"))
        hy = wm.hyprland_action
        self.assertEqual(hy("workspace", "2"), "workspace")
        self.assertEqual(hy("workspace", "e+1"), "workspace_next")
        self.assertEqual(hy("workspace", "-1"), "workspace_prev")
        self.assertIsNone(hy("workspace", "previous"))
        self.assertEqual(hy("movetoworkspace", "special:magic"), "to_scratchpad")
        self.assertEqual(hy("movetoworkspace", "4"), "to_workspace")
        self.assertEqual(hy("fullscreen", "1"), "maximize")
        self.assertEqual(hy("fullscreen", "0"), "fullscreen")
        self.assertIsNone(hy("togglesplit", ""))
        self.assertIsNone(hy("swapwindow", "l"))
        ni = wm.niri_action
        self.assertEqual(ni("focus-workspace-down", ""), "workspace_next")
        self.assertEqual(ni("focus-workspace-up", ""), "workspace_prev")
        self.assertEqual(ni("screenshot-window", ""), "screenshot_window")
        self.assertIsNone(ni("switch-preset-column-width", ""))

    def test_directions(self):
        for d, way in (("left", "l"), ("right", "r"), ("up", "u"), ("down", "d")):
            self.assertEqual(wm.i3_action("focus " + d), "focus_" + way)
            self.assertEqual(wm.i3_action("move " + d + " 20px"), "move_" + way)
            self.assertEqual(wm.hyprland_action("movefocus", way), "focus_" + way)
            self.assertEqual(wm.hyprland_action("movewindow", way), "move_" + way)
        self.assertEqual(wm.niri_action("focus-window-up", ""), "focus_u")
        self.assertEqual(wm.niri_action("move-column-right", ""), "move_r")
        self.assertIsNone(wm.i3_action("focus parent"))
        self.assertIsNone(wm.hyprland_action("movewindow", "mon:1"))
        self.assertIsNone(wm.niri_action("focus-monitor-left", ""))
        self.assertIsNone(wm.niri_action("consume-or-expel-window-left", ""))

    def test_every_icon_is_a_style_D_hint(self):
        path = os.path.join(os.path.dirname(wm.__file__), "..", "res", "wm_hint_icons.json")
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(sorted(data["icons"]), sorted(set(wm.ICONS.values())))
        from polyhost.services import key_drawing
        for action, name in wm.ICONS.items():
            rows = data["icons"][name]
            self.assertEqual((len(rows), {len(r) for r in rows}), (34, {34}), name)
            mask, _notes = key_drawing.render([wm.icon_drawing(name)])
            # On the hint's place: columns 36..69, rows 3..36; the left half stays free.
            self.assertFalse(mask[:, :36].any(), name)
            self.assertEqual(int(mask.sum()), sum(r.count("#") for r in rows), name)


class ReadBindingsTest(unittest.TestCase):

    def test_no_window_manager(self):
        self.assertEqual(wm.read_bindings({}), (None, []))

    def test_sway_over_ipc(self):
        replies = {9: {"config": SWAY}, 7: {"loaded_config_file_name": "/x/config"}}
        with mock.patch("polyhost.handler.tiling_wm_reporter._i3_request",
                        side_effect=lambda path, t: replies[t]) as req:
            name, found = wm.read_bindings({"SWAYSOCK": "/run/sway.sock"})
        self.assertEqual(name, "sway")
        self.assertEqual(req.call_args_list[0].args, ("/run/sway.sock", 9))
        self.assertIn((("GUI",), "KC_ENTER", "terminal"), found)
        # Without an icon, without a keycode or without a modifier: left out.
        self.assertFalse([b for b in found if b[2] is None or not b[0]])
        self.assertEqual(len(found), 11)

    def test_i3_finds_its_socket(self):
        env = {"XDG_CURRENT_DESKTOP": "i3"}
        done = mock.MagicMock(returncode=0, stdout="/run/user/1/i3/ipc-socket.1\n")
        with mock.patch("subprocess.run", return_value=done) as run:
            self.assertEqual(wm._i3_socket(env), "/run/user/1/i3/ipc-socket.1")
        self.assertEqual(run.call_args.args[0], ["i3", "--get-socketpath"])
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("i3")):
            self.assertIsNone(wm._i3_socket(env))
        self.assertEqual(wm._i3_socket({"I3SOCK": "/s", "XDG_CURRENT_DESKTOP": "i3"}), "/s")

    def test_a_later_binding_without_an_icon_replaces_the_earlier_one(self):
        config = "bindsym Mod4+Return exec foot\nbindsym Mod4+Return exec firefox\n"
        replies = {9: {"config": config}, 7: {}}
        with mock.patch("polyhost.handler.tiling_wm_reporter._i3_request",
                        side_effect=lambda path, t: replies[t]):
            self.assertEqual(wm.read_bindings({"SWAYSOCK": "/s"}), ("sway", []))
            replies[9]["config"] = "bindsym Mod4+Return exec firefox\nbindsym Mod4+Return exec foot\n"
            self.assertEqual(wm.read_bindings({"SWAYSOCK": "/s"}),
                             ("sway", [(("GUI",), "KC_ENTER", "terminal")]))

    def test_niri_without_a_config_file(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        env = {"NIRI_SOCKET": "/run/niri.sock", "XDG_CONFIG_HOME": root}
        self.assertEqual(wm.read_bindings(env), ("niri", []))
        os.makedirs(os.path.join(root, "niri"))
        with open(os.path.join(root, "niri", "config.kdl"), "w", encoding="utf-8") as f:
            f.write(NIRI)
        name, found = wm.read_bindings(env)
        self.assertIn((("GUI",), "KC_T", "terminal"), found)

    def test_niri_config_that_cannot_be_read_raises(self):
        env = {"NIRI_SOCKET": "/run/niri.sock", "XDG_CONFIG_HOME": "/cfg"}
        with mock.patch("builtins.open", side_effect=PermissionError("denied")), \
                self.assertRaises(PermissionError):
            wm.read_bindings(env)


class WmOverlaysTest(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.bindings = [(("GUI",), "KC_ENTER", "terminal"), (("GUI", "SHIFT"), "KC_Q", "close")]
        patch = mock.patch.object(wm, "read_bindings", lambda env: ("sway", self.bindings))
        patch.start()
        self.addCleanup(patch.stop)

    def test_files_are_drawn_once_and_follow_changes(self):
        from polyhost.device.keys import KeyCode, Modifier
        from polyhost.services import overlay_preview
        source = wm.WmOverlays(env={}, root=self.root)
        self.assertTrue(source.refresh())
        self.assertEqual(source.count, 2)
        self.assertTrue(source.files)
        self.assertTrue(all(os.path.basename(f).startswith("wm_sway.") for f in source.files))
        images = overlay_preview.key_images(source.files, Modifier(8))
        mask, legend = images[KeyCode.KC_ENTER.value]
        self.assertTrue(legend)
        from polyhost.services import key_drawing
        want, _notes = key_drawing.render([wm.icon_drawing("terminal")])
        self.assertTrue((mask == want).all())
        self.assertFalse(source.refresh())          # unchanged: nothing drawn
        self.bindings = []
        self.assertTrue(source.refresh())
        self.assertEqual(source.files, [])
        self.assertEqual(os.listdir(self.root), [])

    def test_a_later_binding_of_the_same_key_wins(self):
        drawn = wm.overlay_bindings([(("GUI",), "KC_A", "focus_l"), (("GUI",), "KC_A", "close")])
        self.assertEqual(drawn, [{"key": "KC_A", "mods": ["GUI"],
                                  "drawing": [wm.icon_drawing("close")], "legend": True}])

    def test_a_failed_write_is_tried_again(self):
        source = wm.WmOverlays(env={}, root=self.root)
        with mock.patch.object(wm.WmOverlays, "_write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                source.refresh()
        self.assertEqual((source.files, source.count), ([], 0))
        self.assertTrue(source.refresh())             # same bindings: written now
        self.assertTrue(source.files)

    def test_a_failed_write_forgets_the_signature(self):
        source = wm.WmOverlays(env={}, root=self.root)
        self.assertTrue(source.refresh())             # configuration A written
        first = list(self.bindings)
        self.bindings = [(("GUI",), "KC_A", "close")]
        with mock.patch.object(wm.WmOverlays, "_write", side_effect=OSError("half written")):
            with self.assertRaises(OSError):
                source.refresh()                      # configuration B fails part way
        self.bindings = first                         # back to A: written again
        self.assertTrue(source.refresh())

    def test_a_failed_read_keeps_the_files(self):
        source = wm.WmOverlays(env={}, root=self.root)
        source.refresh()
        files = list(source.files)
        with mock.patch.object(wm, "read_bindings", side_effect=OSError("gone")), \
                self.assertLogs(wm.log, "WARNING"):
            self.assertFalse(source.refresh())
        self.assertEqual(source.files, files)


class CoreTest(unittest.TestCase):

    def _core(self):
        core = PolyCore.__new__(PolyCore)
        core.log = mock.MagicMock()
        core._pending_mapping_lock = threading.Lock()
        core.mapping = {"app": {}}
        return core

    def test_the_window_manager_files_go_last(self):
        core = self._core()
        core._wm_files = ["wm.mods.png"]
        with mock.patch.object(user_overlays, "star_files", return_value=["star.mods.png"]):
            self.assertEqual(core._with_star_set(["a.mods.png", "wm.mods.png"]),
                             ["star.mods.png", "a.mods.png", "wm.mods.png"])
            self.assertEqual(core._with_star_set([]), ["star.mods.png", "wm.mods.png"])
            self.assertEqual(core._with_star_set(["a.mods.png"], star=["t.mods.png"]),
                             ["t.mods.png", "a.mods.png", "wm.mods.png"])

    def test_changed_bindings_resend_the_overlays(self):
        core = self._core()
        source = mock.MagicMock()
        source.due.return_value = True
        source.refresh.return_value = True
        source.files = ["wm.mods.png"]
        core._wm_overlays = source
        core._refresh_wm_overlays()
        self.assertEqual(core._wm_files, ["wm.mods.png"])
        self.assertIs(core._pending_mapping, core.mapping)
        core._pending_mapping = None
        source.due.return_value = False
        core._refresh_wm_overlays()              # no change signal: not read
        self.assertEqual(source.refresh.call_count, 1)
        source.due.return_value, source.refresh.return_value = True, False
        core._refresh_wm_overlays()              # read, same images: nothing sent
        self.assertEqual(source.refresh.call_count, 2)
        self.assertIsNone(core._pending_mapping)

    def test_a_failed_refresh_drops_files_that_are_gone(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        kept, gone = os.path.join(root, "wm.combo.mods.png"), os.path.join(root, "wm.mods.png")
        open(kept, "wb").close()
        core = self._core()
        core._wm_files = [kept, gone]
        source = core._wm_overlays = mock.MagicMock()
        source.due.return_value = True
        source.refresh.side_effect = OSError("half written")
        core._refresh_wm_overlays()
        self.assertEqual(core._wm_files, [kept])
        self.assertIs(core._pending_mapping, core.mapping)      # resent without it
        core._pending_mapping = None
        core._refresh_wm_overlays()                             # nothing more gone
        self.assertIsNone(core._pending_mapping)

    def test_no_tiling_window_manager_stops_the_poll(self):
        core = self._core()
        with mock.patch("polyhost.handler.tiling_wm_reporter.detect", return_value=None):
            core._refresh_wm_overlays()
        self.assertTrue(core._wm_absent)
        self.assertIsNone(getattr(core, "_wm_overlays", None))
        with mock.patch("polyhost.handler.tiling_wm_reporter.detect") as detect:
            core._refresh_wm_overlays()
        detect.assert_not_called()


class _FakeHub:
    def __init__(self, connected=True):
        self.connected = connected
        self.reload = threading.Event()
        self.reload.set()                       # set on (re)connect, as EventHub does


class ChangeWatcherTest(unittest.TestCase):

    def _watcher(self, env, hub):
        with mock.patch("polyhost.handler.tiling_wm_reporter.hub_for", return_value=hub):
            return wm.ChangeWatcher(env)

    def test_the_first_read_is_due_and_then_only_after_a_reload(self):
        hub = _FakeHub()
        w = self._watcher({"SWAYSOCK": "/s"}, hub)
        self.assertTrue(w.due(0.0))
        self.assertFalse(w.due(1.0))
        hub.reload.set()                        # what the event thread does on a reload
        self.assertTrue(w.due(2.0))
        self.assertFalse(w.due(3.0))

    def test_a_failure_is_retried_while_the_connection_is_up(self):
        hub = _FakeHub()
        w = self._watcher({"SWAYSOCK": "/s"}, hub)
        self.assertTrue(w.due(0.0))             # the read that failed
        hub.reload.clear()
        w.retry_later(0.0)
        self.assertFalse(w.due(0.5))
        self.assertTrue(w.due(1.0))             # 1 s later
        w.retry_later(1.0)
        self.assertFalse(w.due(2.5))
        self.assertTrue(w.due(3.0))             # then 2 s
        for n in range(10):
            w.retry_later(0.0)
        self.assertLessEqual(w._retry_at, wm.FALLBACK_POLL_S)    # capped
        w._failures = 2000                      # past 2.0 ** 1024, a float overflow
        w.retry_later(0.0)
        self.assertEqual(w._retry_at, wm.FALLBACK_POLL_S)
        w.succeeded()
        self.assertFalse(w.due(1000.0))         # no retry left

    def test_refresh_schedules_a_retry_on_failure(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        source = wm.WmOverlays(env={}, root=root)
        source.watcher = mock.MagicMock()
        with mock.patch.object(wm, "read_bindings", side_effect=OSError("gone")), \
                self.assertLogs(wm.log, "WARNING"):
            self.assertFalse(source.refresh())
        source.watcher.retry_later.assert_called_once()
        with mock.patch.object(wm, "read_bindings", return_value=("sway", [])):
            source.refresh()
        source.watcher.succeeded.assert_called_once()

    def test_a_drawing_failure_schedules_a_retry_and_raises(self):
        source = wm.WmOverlays(env={}, root=tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, source.root, True)
        source.watcher = mock.MagicMock()
        with mock.patch.object(wm, "read_bindings", return_value=("sway", [])), \
                mock.patch.object(wm, "overlay_bindings", side_effect=OSError("icons")), \
                self.assertRaises(OSError):
            source.refresh()
        source.watcher.retry_later.assert_called_once()
        source.watcher.succeeded.assert_not_called()

    def test_without_an_event_connection_it_polls_every_minute(self):
        hub = _FakeHub(connected=False)
        w = self._watcher({"SWAYSOCK": "/s"}, hub)
        self.assertTrue(w.due(1000.0))
        self.assertFalse(w.due(1000.0 + wm.FALLBACK_POLL_S - 1))
        self.assertTrue(w.due(1000.0 + wm.FALLBACK_POLL_S))
        self.assertTrue(w.due(10.0))            # the clock went back: read
        hub.connected = True
        hub.reload.clear()
        self.assertFalse(w.due(5000.0))
        self.assertTrue(w.listening)

    def test_i3_finds_its_socket_on_the_event_thread_not_on_the_tick(self):
        env = {"XDG_CURRENT_DESKTOP": "i3"}
        with mock.patch.object(wm, "_i3_socket", return_value="/run/i3/ipc") as lookup, \
                mock.patch("polyhost.handler.tiling_wm_reporter.hub_for",
                           return_value=_FakeHub()) as hub_for:
            wm.ChangeWatcher(env)
            lookup.assert_not_called()          # no subprocess while constructing
            self.assertEqual(hub_for.call_args.kwargs["i3_resolve"](), "/run/i3/ipc")

    def test_i3_bindings_wait_for_the_socket_path(self):
        env = {"XDG_CURRENT_DESKTOP": "i3"}
        hub = _FakeHub()
        hub.path = None                         # the event thread has not found it yet
        with mock.patch.object(wm, "_i3_socket") as lookup, \
                mock.patch("polyhost.handler.tiling_wm_reporter.hub_for", return_value=hub):
            # Not "no bindings": the drawn files stay and the read is retried.
            with self.assertRaises(ConnectionError):
                wm.read_bindings(env)
            lookup.assert_not_called()
            hub.path = "/run/i3/ipc"
            replies = {9: {"config": "bindsym Mod4+Return exec foot\n"}, 7: {}}
            with mock.patch("polyhost.handler.tiling_wm_reporter._i3_request",
                            side_effect=lambda path, t: replies[t]) as req:
                self.assertEqual(wm.read_bindings(env),
                                 ("i3", [(("GUI",), "KC_ENTER", "terminal")]))
            self.assertEqual(req.call_args_list[0].args[0], "/run/i3/ipc")

    def test_a_reload_counts_also_while_disconnected(self):
        hub = _FakeHub(connected=False)
        w = self._watcher({"SWAYSOCK": "/s"}, hub)
        self.assertTrue(w.due(0.0))             # first read (also takes the connect flag)
        self.assertFalse(w.due(1.0))
        hub.reload.set()                        # came just before the drop
        self.assertTrue(w.due(2.0))             # not left for the 60 s poll

    def test_niri_follows_its_config_file_time(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "niri"))
        path = os.path.join(root, "niri", "config.kdl")
        with open(path, "w", encoding="utf-8") as f:
            f.write("binds {}\n")
        with mock.patch("polyhost.handler.tiling_wm_reporter.hub_for") as hub_for:
            w = wm.ChangeWatcher({"NIRI_SOCKET": "/n", "XDG_CONFIG_HOME": root})
        hub_for.assert_not_called()             # the focus reader owns niri's stream
        self.assertTrue(w.due(0.0))
        self.assertFalse(w.due(5.0))            # unchanged
        os.utime(path, ns=(1, 10 ** 9))
        self.assertFalse(w.due(5.5))            # checked at most once a second
        self.assertTrue(w.due(6.0))


if __name__ == "__main__":
    unittest.main()
