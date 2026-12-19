"""Keycap images for the key bindings of a tiling window manager. Qt-free.

Sway, i3, Hyprland and niri take their key bindings before any application sees
them. This module reads the bindings of the running window manager, gives each
binding it knows (a terminal, a workspace, "close window", ...) an icon in the style
of the firmware's OS shortcut hints (style D, 34x34 at x 36..69, y 3..36), and draws
them as overlay files with the writer of the user overlay sets
(services/user_overlays.py):

    <config dir>/wm_overlays/wm_<name>.mods.png     (and .combo / .extra / .gui)

PolyCore appends these files LAST to every overlay send, so on the key and
modifier combinations the window manager takes, its image replaces the image of
the focused application. Every other key keeps the application's image.

Where the bindings come from:

* Sway and i3: GET_CONFIG over the IPC socket (the text of the main config file),
  plus the files its `include` lines name, read from disk.
* Hyprland: `j/binds` over the request socket (the parsed binds).
* niri: the KDL file `$XDG_CONFIG_HOME/niri/config.kdl` (niri has no IPC request
  for its binds). Without that file niri runs its built-in defaults, which this
  module does not read.

A keysym is placed on the keycode of the same name on a US layout. On another
layout a letter binding can sit on a different key than the one that triggers it
(Y and Z on German); a `bindcode` binding is not read.
"""
from __future__ import annotations

import functools
import glob
import hashlib
import json
import logging
import os
import pathlib
import re
import shlex
import select
import struct
import threading
import time

log = logging.getLogger(__name__)

# ---- keysyms --------------------------------------------------------------------

_KEYSYMS = {
    "return": "KC_ENTER", "enter": "KC_ENTER", "kp_enter": "KC_ENTER",
    "escape": "KC_ESCAPE", "backspace": "KC_BACKSPACE", "tab": "KC_TAB",
    "space": "KC_SPACE", "minus": "KC_MINUS", "equal": "KC_EQUAL", "plus": "KC_EQUAL",
    "bracketleft": "KC_LEFT_BRACKET", "bracketright": "KC_RIGHT_BRACKET",
    "backslash": "KC_BACKSLASH", "semicolon": "KC_SEMICOLON",
    "apostrophe": "KC_QUOTE", "grave": "KC_GRAVE", "comma": "KC_COMMA",
    "period": "KC_DOT", "slash": "KC_SLASH", "print": "KC_PRINT_SCREEN",
    "insert": "KC_INSERT", "delete": "KC_DELETE", "home": "KC_HOME", "end": "KC_END",
    "prior": "KC_PAGE_UP", "page_up": "KC_PAGE_UP", "next": "KC_PAGE_DOWN",
    "page_down": "KC_PAGE_DOWN", "left": "KC_LEFT", "right": "KC_RIGHT",
    "up": "KC_UP", "down": "KC_DOWN", "pause": "KC_PAUSE", "menu": "KC_APPLICATION",
    "scroll_lock": "KC_SCROLL_LOCK",
}
_KEYSYMS.update({c: "KC_" + c.upper() for c in "abcdefghijklmnopqrstuvwxyz"})
_KEYSYMS.update({c: "KC_" + c for c in "0123456789"})
_KEYSYMS.update({f"f{n}": f"KC_F{n}" for n in range(1, 13)})

# Modifier names of the i3/Sway, Hyprland and niri syntax. None: a modifier
# without a place in the 16 overlay variants (Mod3, Mod5, Level3); its binding is left out.
_MODS = {
    "mod4": "GUI", "super": "GUI", "win": "GUI", "logo": "GUI", "meta": "GUI",
    "mod1": "ALT", "alt": "ALT", "shift": "SHIFT", "control": "CTRL", "ctrl": "CTRL",
    "mod2": "", "lock": "", "mod3": None, "mod5": None, "iso_level3_shift": None,
    "iso_level5_shift": None, "hyper": None,
}

# Hyprland's modmask bits (wlr_keyboard_modifier).
_HYPR_BITS = ((1, "SHIFT"), (4, "CTRL"), (8, "ALT"), (64, "GUI"))
# Caps Lock (2) and Num Lock (16) are left out of the mask; Mod3 and Mod5 have no place.
_HYPR_UNPLACED = 32 | 128


def key_name(keysym: str):
    """The keycode name of an XKB keysym name, or None."""
    return _KEYSYMS.get(str(keysym).strip().lower())


def _mods(names):
    """("GUI", "SHIFT", ...) sorted, or None when a modifier has no overlay place."""
    out = set()
    for n in names:
        m = _MODS.get(n.strip().lower())
        if m is None:
            return None
        if m:
            out.add(m)
    return tuple(sorted(out))


# ---- actions and icons ------------------------------------------------------------

TERMINALS = ("foot", "alacritty", "kitty", "wezterm", "ghostty", "gnome-terminal",
             "kgx", "konsole", "xterm", "urxvt", "rxvt", "st", "terminator",
             "xfce4-terminal", "tilix", "sakura", "termite", "i3-sensible-terminal",
             "x-terminal-emulator", "lxterminal", "qterminal", "ptyxis")
LAUNCHERS = ("dmenu", "dmenu_run", "dmenu_path", "wmenu", "rofi", "wofi", "fuzzel",
             "bemenu", "bemenu-run", "tofi", "anyrun", "walker", "j4-dmenu-desktop",
             "nwg-drawer", "ulauncher", "kickoff", "sirula", "yofi")
SCREENSHOTS = ("grim", "slurp", "scrot", "maim", "flameshot", "hyprshot", "grimshot",
               "spectacle", "shotman", "satty", "swappy")
LOCKERS = ("swaylock", "i3lock", "hyprlock", "gtklock", "waylock", "slock", "xsecurelock")

# action -> style D hint icon (the firmware's dev/tools/hint_icons_stage.py: the font
# icons it reuses and its host-only HOST_ICONS). scripts/gen_wm_hint_icons.py copies
# their bitmaps to res/wm_hint_icons.json.
ICONS = {          # one icon per action: no icon stands for two actions
    "terminal": "terminal",
    "launcher": "launcher",
    "screenshot": "screenshot",          # the whole screen
    "snip": "snip",                      # a region
    "screenshot_window": "screenshot_window",
    "lock": "lock",
    "exit": "log_out",                   # end the session
    "close": "close",
    "workspace": "workspace",            # go to workspace N
    "workspace_next": "desktop_next",
    "workspace_prev": "desktop_prev",
    "to_workspace": "to_workspace",
    "fullscreen": "fullscreen",
    "maximize": "maximize",
    "floating": "floating",
    "split_h": "split_h",
    "split_v": "split_v",
    "layout_tabbed": "layout_tabbed",
    "layout_stacked": "layout_stacked",
    "layout_toggle": "layout_toggle",
    "scratchpad": "scratchpad",          # show or hide the scratchpad window
    "to_scratchpad": "to_scratchpad",
    "resize": "resize",
    "reload": "reload",                  # reload the window manager's config
    "overview": "overview",
}
ICONS.update({f"{verb}_{d}": f"{verb}_{d}" for verb in ("focus", "move") for d in "lrud"})

_DIRS = {"left": "l", "right": "r", "up": "u", "down": "d", "l": "l", "r": "r", "u": "u",
         "d": "d", "t": "u", "b": "d"}


def _screenshot_kind(text):
    """A region, a window or the whole screen, from a screenshot command line."""
    low = text.lower()
    if re.search(r"\bslurp\b|\barea\b|\bregion\b|\bselect\b|\s-s\b|\s-g\b|\bgui\b", low):
        return "snip"
    if re.search(r"\bwindow\b|\bactive\b|\s-u\b|\s-i\b", low):
        return "screenshot_window"
    return "screenshot"


def _program_action(cmdline: str):
    """The action of a command line a binding starts, or None for another program."""
    text = cmdline.strip()
    if re.search(r"\b(swaymsg|i3-msg|hyprctl|niri msg)\b.*\bexit\b", text) or \
            re.search(r"\bswaynag\b|\bi3-nagbar\b|\bwlogout\b", text):
        return "exit"
    try:
        words = shlex.split(text)
    except ValueError:
        words = text.split()
    for w in words:
        base = os.path.basename(w)
        if base in ("env", "exec", "--no-startup-id", "uwsm", "app", "--") or \
                base.startswith("-") or "=" in base:
            continue
        if base in TERMINALS:
            return "terminal"
        if base in LAUNCHERS:
            return "launcher"
        if base in SCREENSHOTS:
            return _screenshot_kind(text)
        if base in LOCKERS:
            return "lock"
        break
    # A pipeline names the launcher after the first word (dmenu_path | wmenu).
    names = {os.path.basename(w) for w in re.split(r"[\s|;&]+", text) if w}
    if names & set(LAUNCHERS):
        return "launcher"
    if names & set(SCREENSHOTS):
        return _screenshot_kind(text)
    if names & set(LOCKERS) or "loginctl lock-session" in text:
        return "lock"
    return None         # any other program: the key keeps its own image


def i3_action(command: str):
    """The action of an i3/Sway command, or None for one without an icon."""
    cmd = command.split(";")[0].split(",")[0].strip()
    low = cmd.lower()
    if low.startswith("exec"):
        rest = re.sub(r"^exec(_always)?\s+(--no-startup-id\s+)?", "", cmd)
        return _program_action(rest)
    if low == "kill" or low.startswith("kill "):
        return "close"
    m = re.match(r"focus (left|right|up|down)\b", low)
    if m:
        return "focus_" + _DIRS[m.group(1)]
    m = re.match(r"move (?:container |window )?(?:to )?workspace\s+(?:number\s+)?(\S+)", low)
    if m:
        # `move workspace to output <dir>` moves the workspace to another monitor:
        # its word after "workspace" is "to", not a workspace name.
        return None if m.group(1) in ("next", "prev", "next_on_output", "prev_on_output",
                                      "back_and_forth", "current", "to",
                                      "output") else "to_workspace"
    if low.startswith("move scratchpad"):
        return "to_scratchpad"
    if low.startswith("scratchpad"):
        return "scratchpad"
    m = re.match(r"move (left|right|up|down)\b", low)
    if m:
        return "move_" + _DIRS[m.group(1)]
    m = re.match(r"workspace\s+(?:number\s+)?(\S+)", low)
    if m:
        return {"next": "workspace_next", "next_on_output": "workspace_next",
                "prev": "workspace_prev", "prev_on_output": "workspace_prev",
                "back_and_forth": None}.get(m.group(1), "workspace")
    if low.startswith("fullscreen"):
        return "fullscreen"
    if low.startswith("floating"):
        return "floating"
    if low in ("splith", "split h", "split horizontal"):
        return "split_h"
    if low in ("splitv", "split v", "split vertical"):
        return "split_v"
    m = re.match(r"layout\s+(.+)", low)
    if m:
        return {"tabbed": "layout_tabbed", "stacking": "layout_stacked",
                "toggle split": "layout_toggle"}.get(m.group(1).strip())
    if re.match(r'mode "?resize', low):
        return "resize"
    if low == "reload":
        return "reload"
    if low == "exit":
        return "exit"
    return None


def _hypr_workspace(arg):
    """"next", "prev", "number" or None for a Hyprland workspace argument."""
    a = arg.strip().lower()
    if re.fullmatch(r"[emr]?\+1", a):
        return "next"
    if re.fullmatch(r"[emr]?-1", a):
        return "prev"
    if re.fullmatch(r"\d+|name:.+", a):
        return "number"
    return None


def hyprland_action(dispatcher: str, arg: str):
    d, arg = dispatcher.strip().lower(), (arg or "").strip()
    if d == "exec":
        return _program_action(arg)
    if d in ("movefocus", "movewindow"):
        way = _DIRS.get(arg.lower())
        if way is None:
            return None             # a monitor or a window address, not a direction
        return ("focus_" if d == "movefocus" else "move_") + way
    if d == "workspace":
        return {"next": "workspace_next", "prev": "workspace_prev",
                "number": "workspace"}.get(_hypr_workspace(arg))
    if d in ("movetoworkspace", "movetoworkspacesilent"):
        if arg.startswith("special"):
            return "to_scratchpad"
        return "to_workspace" if _hypr_workspace(arg.split(",")[0]) == "number" else None
    if d == "submap" and "resize" in arg.lower():
        return "resize"
    if d == "fullscreen":
        return "maximize" if arg == "1" else "fullscreen"
    simple = {"killactive": "close", "forcekillactive": "close",
              "togglefloating": "floating", "togglegroup": "layout_tabbed",
              "exit": "exit", "resizeactive": "resize",
              "togglespecialworkspace": "scratchpad"}
    return simple.get(d)


_NIRI_WAY = re.compile(r"^(focus|move)-(column|window)-(left|right|up|down)$")


def niri_action(action: str, arg: str):
    a = action.strip().lower()
    if a == "spawn":            # each argument a KDL string: shlex keeps their boundaries
        return _program_action(arg)
    if a == "spawn-sh":         # one KDL string holding a shell command line
        try:
            words = shlex.split(arg)
        except ValueError:
            return None
        return _program_action(words[0]) if words else None
    if a in ("focus-workspace-down", "focus-workspace-up"):
        return "workspace_next" if a.endswith("down") else "workspace_prev"
    if a == "focus-workspace":
        return "workspace"
    if a in ("move-column-to-workspace", "move-window-to-workspace"):
        return "to_workspace"
    m = _NIRI_WAY.match(a)
    if m:
        return m.group(1) + "_" + _DIRS[m.group(3)]
    table = {"close-window": "close", "fullscreen-window": "fullscreen",
             "maximize-column": "maximize", "toggle-window-floating": "floating",
             "toggle-column-tabbed-display": "layout_tabbed",
             "set-column-width": "resize", "set-window-height": "resize",
             "toggle-overview": "overview", "quit": "exit",
             "screenshot": "snip",                  # niri's interactive screenshot: a region
             "screenshot-screen": "screenshot", "screenshot-window": "screenshot_window"}
    return table.get(a)


# ---- config readers ---------------------------------------------------------------

def _logical_lines(text):
    """Config lines with comments cut and `\\` continuations joined."""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        line = (buf + line).strip()
        buf = ""
        if not line or line.startswith("#"):
            continue
        out.append(line)
    if buf.strip():
        out.append(buf.strip())
    return out


def _substitute(line, variables):
    for name in sorted(variables, key=len, reverse=True):
        line = line.replace(name, variables[name])
    return line


def parse_i3_config(text, read_include=None, variables=None, _depth=0):
    """[(mods, keysym, command)] of the `bindsym` lines in the default mode.

    `read_include(pattern)` returns the files an `include` line names, each as
    its text or as (text, reader for that file's own includes)
    names (Sway); None ignores those lines."""
    variables = {} if variables is None else variables
    found = []
    depth = 0           # inside `mode { }`, `bar { }` or another block: not default mode
    block = None        # "bindsym" inside a `bindsym { ... }` block (Sway)
    for line in _logical_lines(text):
        line = _substitute(line, variables) if not line.startswith("set ") else line
        if block is not None:
            if line == "}":
                block = None
                continue
            line = block + " " + line
        if depth:
            depth += line.count("{") - line.count("}")
            continue
        words = line.split(None, 2)
        head = words[0]
        if head == "set" and len(words) == 3 and words[1].startswith("$"):
            variables[words[1]] = _substitute(words[2], variables).strip()
            continue
        if head == "include" and read_include is not None and len(words) > 1 and _depth < 4:
            for sub in read_include(_substitute(line.split(None, 1)[1], variables)):
                # (text, reader): the included file's own includes resolve from its folder.
                text_, reader = sub if isinstance(sub, tuple) else (sub, read_include)
                found += parse_i3_config(text_, reader, variables, _depth + 1)
            continue
        if head == "bindsym":
            rest = line.split(None, 1)[1] if len(words) > 1 else ""
            if rest.strip() == "{":
                block = "bindsym"
                continue
            parts = rest.split()
            while parts and parts[0].startswith("--"):
                parts.pop(0)
            if len(parts) < 2:
                continue
            combo, command = parts[0], " ".join(parts[1:])
            names = combo.split("+")
            mods = _mods(names[:-1])
            if mods is not None:
                found.append((mods, names[-1], command))
            continue
        if line.endswith("{"):
            depth = 1
    return found


def parse_hyprland_binds(binds):
    """[(mods, keysym, dispatcher, arg)] of Hyprland's `j/binds` reply (global submap)."""
    found = []
    for b in binds if isinstance(binds, list) else []:
        if not isinstance(b, dict) or b.get("mouse") or b.get("submap"):
            continue
        key = b.get("key") or ""
        mask = b.get("modmask") or 0
        if not key or not isinstance(mask, int) or mask & _HYPR_UNPLACED:
            continue
        mods = tuple(sorted(name for bit, name in _HYPR_BITS if mask & bit))
        found.append((mods, key, str(b.get("dispatcher") or ""), str(b.get("arg") or "")))
    return found


# One bind per line: `Mod+T repeat=false { spawn "foot"; }`. Split by hand, not with one
# regex: a pattern for the optional properties backtracks exponentially (CodeQL).
_KDL_COMBO = re.compile(r"[A-Za-z0-9_+]+")
_KDL_ACTION = re.compile(r"[a-z-]+")


def _kdl_bind(line):
    """(combo, action, argument) of a one-line bind node, or None."""
    m = _KDL_COMBO.match(line)
    if not m or not line.endswith("}"):
        return None
    open_at = line.find("{", m.end())
    if open_at < 0 or line.find("{", open_at + 1) >= 0:
        return None                 # no body, or a body over several nodes
    body = line[open_at + 1:-1].strip()
    if body.endswith(";"):
        body = body[:-1].rstrip()
    a = _KDL_ACTION.match(body)
    if not a:
        return None
    return m.group(0), a.group(0), body[a.end():].strip()


def _cut_block_comments(text):
    """`text` without its /* ... */ comments, in one pass. A regex (`/\\*.*?\\*/`)
    scanned to the end of the text from every unterminated `/*`: quadratic, and a
    file of them stalled the core tick (CodeRabbit, HOST-10). An unterminated
    comment keeps the rest of the text, as the regex did."""
    out, pos = [], 0
    while True:
        start = text.find("/*", pos)
        if start < 0:
            break
        end = text.find("*/", start + 2)
        if end < 0:
            break
        out.append(text[pos:start])
        pos = end + 2
    out.append(text[pos:])
    return "".join(out)


def _strip_kdl_comments(text):
    text = _cut_block_comments(text)
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("/-"):
            continue        # slashdash: the node on this line is commented out
        cut = re.sub(r'("(?:[^"\\]|\\.)*")|//.*', lambda m: m.group(1) or "", line)
        lines.append(cut.strip())
    return lines


def parse_niri_config(text):
    """[(mods, keysym, action, arg)] of the one-line binds in the `binds { }` node."""
    found, inside, depth = [], False, 0
    for line in _strip_kdl_comments(text):
        if not inside:
            if re.match(r"^binds\s*\{", line):
                inside, depth = True, 1
            continue
        if line == "}" and depth == 1:
            inside = False
            continue
        if depth > 1:
            depth += line.count("{") - line.count("}")
            continue
        bind = _kdl_bind(line)
        if bind is None:
            depth += line.count("{") - line.count("}")
            continue
        combo, action, arg = bind
        names = combo.split("+")
        # "Mod" is Super on a TTY session (Alt when niri runs as a window, not read here).
        mods = _mods(["super" if n.lower() == "mod" else n for n in names[:-1]])
        if mods is not None:
            found.append((mods, names[-1], action, arg))   # quoted, as in the file
    return found


# ---- reading the running window manager --------------------------------------------

#: Files the include lines of one config read may open in total, across every
#: glob and level (each file once). The per-glob cap it replaces had the same value.
MAX_INCLUDE_FILES = 64
#: Config text one read parses in total: the main config and all its includes, or
#: niri's config.kdl. Parsing 1 MiB takes about 65 ms (maintainer's choice, 2026-12-19).
MAX_CONFIG_BYTES = 1024 * 1024


def _sway_include_reader(config_path, _state=None):
    """A reader for the `include` lines of `config_path`. All readers made for one
    config share `_state`: a file is read once, at most MAX_INCLUDE_FILES files are
    read, and all of them together hold at most `_state["left"]` bytes of text."""
    base = os.path.dirname(config_path) if config_path else ""
    state = {"seen": set(), "left": MAX_CONFIG_BYTES} if _state is None else _state

    def read(pattern):
        pattern = os.path.expanduser(os.path.expandvars(pattern.strip().strip('"')))
        if base and not os.path.isabs(pattern):
            pattern = os.path.join(base, pattern)
        texts = []
        for path in sorted(glob.glob(pattern)):
            if len(state["seen"]) >= MAX_INCLUDE_FILES or state["left"] <= 0:
                break
            # Regular files only: a FIFO or device would block the core tick on open/read.
            if not os.path.isfile(path):
                continue
            real = os.path.realpath(path)
            if real in state["seen"]:
                continue
            state["seen"].add(real)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read(state["left"])
            except OSError:
                continue
            state["left"] -= len(text)
            texts.append((text, _sway_include_reader(path, state)))
        return texts
    return read


def _i3_socket(env):
    from polyhost.handler import tiling_wm_reporter as t
    if t.detect(env) == "sway":
        return env.get("SWAYSOCK")
    if env.get("I3SOCK"):
        return env["I3SOCK"]
    # i3 does not export I3SOCK; it names its socket on the X root window, and
    # `i3 --get-socketpath` reads it from there.
    import subprocess
    try:
        # Audit: a fixed argv ("i3", "--get-socketpath"), no shell, no input from
        # outside; the output is used only as a path to connect to.
        # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
        out = subprocess.run(["i3", "--get-socketpath"], capture_output=True, text=True,
                             timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    path = out.stdout.strip()
    return path if out.returncode == 0 and path else None


def read_bindings(env=None):
    """(wm name, [(mods, keycode name, action)]) of the running window manager, or
    (None, []) when none is found or it cannot be read."""
    from polyhost.handler import tiling_wm_reporter as t
    env = os.environ if env is None else env
    wm = t.detect(env)
    if wm is None:
        return None, []
    raw = []
    if wm in ("sway", "i3"):
        path = _i3_socket(env)
        if not path:
            return wm, []
        config = t._i3_request(path, 9).get("config") or ""
        loaded = ""
        try:
            loaded = t._i3_request(path, 7).get("loaded_config_file_name") or ""
        except (OSError, ValueError):
            loaded = ""     # i3 has no GET_VERSION config name: relative includes stay unread
        config = config[:MAX_CONFIG_BYTES]
        budget = {"seen": set(), "left": MAX_CONFIG_BYTES - len(config)}
        for mods, sym, command in parse_i3_config(config, _sway_include_reader(loaded, budget)):
            raw.append((mods, sym, i3_action(command)))
    elif wm == "hyprland":
        with t._connect(t._hyprland_socket(env)) as sock:
            sock.sendall(b"j/binds")
            binds = json.loads(t._recv_all(sock) or b"[]")
        for mods, sym, disp, arg in parse_hyprland_binds(binds):
            raw.append((mods, sym, hyprland_action(disp, arg)))
    elif wm == "niri":
        path = _niri_config_path(env)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read(MAX_CONFIG_BYTES)
        except FileNotFoundError:
            return wm, []       # no user config: niri runs its built-in one
        # Any other OSError (no permission, a read error) is raised: the caller
        # keeps the drawn files and retries, instead of removing every hint.
        for mods, sym, action, arg in parse_niri_config(text):
            raw.append((mods, sym, niri_action(action, arg)))
    # A later binding of a chord replaces an earlier one (as in the window manager),
    # also when the later one has no icon: resolve first, filter after.
    last = {}
    for mods, sym, action in raw:
        kc = key_name(sym)
        if kc is None or not mods:
            continue
        last.pop((mods, kc), None)          # keep the order of the last definition
        last[(mods, kc)] = action
    return wm, [(mods, kc, action) for (mods, kc), action in last.items() if action is not None]


#: Where a hint icon sits on the 72x40 keycap: the firmware's hint glyph metrics
#: (xOffset 36, top row 3), so the legend keeps the left half.
ICON_AT = (36, 3)


@functools.lru_cache(maxsize=1)
def _icon_rows():
    path = pathlib.Path(__file__).resolve().parent.parent / "res" / "wm_hint_icons.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)["icons"]


def icon_drawing(name):
    """The drawing (services/key_drawing.py) of style D hint icon `name`."""
    return {"bitmap": list(_icon_rows()[name]), "at": list(ICON_AT)}


def overlay_bindings(bindings):
    """User-overlay bindings (services/user_overlays.py) for (mods, key, action);
    a later binding of the same key and modifiers replaces an earlier one."""
    seen = {}
    for mods, kc, action in bindings:
        seen[(kc, mods)] = {"key": kc, "mods": list(mods),
                            "drawing": [icon_drawing(ICONS[action])], "legend": True}
    return list(seen.values())


def root_dir() -> str:
    from polyhost.server.protocol import _config_dir
    return os.path.join(_config_dir(), "wm_overlays")


# ---- change signals --------------------------------------------------------------

#: While no event connection is up (the window manager restarted, an old version),
#: the bindings are read again this often.
FALLBACK_POLL_S = 60.0
#: niri has no reload event here: its config file's change time is checked at most
#: this often (one stat call).
NIRI_STAT_S = 1.0
_I3_SUBSCRIBE = 2
_I3_EVENT_WORKSPACE = 0x80000000


def _niri_config_path(env):
    home = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(home, "niri", "config.kdl")


class ChangeWatcher:
    """Tells when the window manager's bindings may have changed.

    Sway and i3: a second IPC connection subscribed to `workspace` events, whose
    change "reload" follows a config reload. Hyprland: the event socket
    (`.socket2.sock`), line `configreloaded>>`. niri: the config file's change
    time. The listener thread only sets a flag; `due()` on the core tick takes it.
    A first read is always due, and so is a read after each (re)connect, which
    covers a change made while no connection was up."""

    def __init__(self, env, start=True):
        from polyhost.handler import tiling_wm_reporter as t
        self.env = env
        self.wm = t.detect(env)
        self.listening = False
        self._flag = threading.Event()
        self._flag.set()
        self._stop = threading.Event()
        self._next_poll = 0.0
        self._next_stat = 0.0
        self._retry_at = None
        self._failures = 0
        self._mtime = None
        self._thread = None
        if start and self.wm in ("sway", "i3", "hyprland"):
            self._thread = threading.Thread(target=self._run, name="wm-bindings-events",
                                            daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def retry_later(self, now):
        """After a failed read or write: read again after 1 s, doubling up to
        FALLBACK_POLL_S, also while the event connection is up (the change flag
        is already taken). `succeeded()` ends the backoff."""
        # 2 ** 6 = 64 s is past the cap; a larger exponent would overflow a float
        # after 1,024 failures in a row (about 17 hours at the cap).
        self._retry_at = now + min(2.0 ** min(self._failures, 6), FALLBACK_POLL_S)
        self._failures += 1

    def succeeded(self):
        self._retry_at = None
        self._failures = 0

    def due(self, now) -> bool:
        """True when the bindings should be read now (on the core tick, no I/O but
        one stat call for niri, at most once a second)."""
        retry_at = self._retry_at
        if retry_at is not None and (now >= retry_at or retry_at - now > FALLBACK_POLL_S):
            self._retry_at = None
            self._flag.set()
        if self.wm == "niri" and (now >= self._next_stat or self._next_stat - now > NIRI_STAT_S):
            self._next_stat = now + NIRI_STAT_S
            try:
                mtime = os.stat(_niri_config_path(self.env)).st_mtime_ns
            except OSError:
                mtime = None
            if mtime != self._mtime:
                self._mtime = mtime
                self._flag.set()
        elif self.wm is not None and self.wm != "niri" and not self.listening:
            if now >= self._next_poll or self._next_poll - now > FALLBACK_POLL_S:
                self._next_poll = now + FALLBACK_POLL_S
                self._flag.set()
        if self._flag.is_set():
            self._flag.clear()
            return True
        return False

    # -- the listener thread --

    def _run(self):
        wait = 1.0
        while not self._stop.is_set():
            try:
                for _ in self._events():
                    self._flag.set()
                    wait = 1.0
            except Exception as e:  # noqa: BLE001 -- reconnect, never kill the thread
                log.debug("Window manager event connection: %s", e)
            self.listening = False
            if self._stop.wait(wait):
                return
            wait = min(wait * 2, FALLBACK_POLL_S)

    def _events(self):
        """Yields once when connected, then once per config reload."""
        from polyhost.handler import tiling_wm_reporter as t
        if self.wm == "hyprland":
            path = t._hyprland_socket(self.env).replace(".socket.sock", ".socket2.sock")
            with t._connect(path) as sock:
                self.listening = True
                yield
                buf = b""
                while not self._stop.is_set():
                    chunk = self._read(sock)
                    if chunk is None:
                        continue
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    if len(buf) > t._MAX_REPLY:
                        raise ValueError("event line too long")
                    if any(line.startswith(b"configreloaded>>") for line in lines):
                        yield
        else:
            path = _i3_socket(self.env)
            if not path:
                raise ConnectionError("no i3 IPC socket")
            with t._connect(path) as sock:
                payload = b'["workspace"]'
                sock.sendall(t._I3_MAGIC + struct.pack("<II", len(payload), _I3_SUBSCRIBE)
                             + payload)
                kind, body = self._i3_message(sock, t)
                if kind != _I3_SUBSCRIBE or not body.get("success"):
                    raise ConnectionError("subscribe refused")
                self.listening = True
                yield
                while not self._stop.is_set():
                    if self._read(sock, peek=True) is None:
                        continue
                    kind, body = self._i3_message(sock, t)
                    if kind == _I3_EVENT_WORKSPACE and body.get("change") == "reload":
                        yield

    def _read(self, sock, peek=False):
        """Waits up to 1 s for data, so the thread sees a stop. None when none came."""
        ready, _, _ = select.select([sock], [], [], 1.0)
        if not ready:
            return None
        if peek:
            return b""
        chunk = sock.recv(65536)
        if not chunk:
            raise ConnectionError("event socket closed")
        return chunk

    @staticmethod
    def _i3_message(sock, t):
        header = t._recv_exact(sock, len(t._I3_MAGIC) + 8)
        if header[:len(t._I3_MAGIC)] != t._I3_MAGIC:
            raise ValueError("not an i3 IPC message")
        length, kind = struct.unpack("<II", header[len(t._I3_MAGIC):])
        if length > t._MAX_REPLY:
            raise ValueError("message length %d" % length)
        return kind, json.loads(t._recv_exact(sock, length) or b"{}")


class WmOverlays:
    """The drawn files of the window manager's bindings, read again by `refresh()`."""

    def __init__(self, env=None, root=None, watch=False):
        self.env = os.environ if env is None else env
        self.root = root
        self.files: list[str] = []
        self.wm = None
        self.count = 0
        self._signature = None
        self._warned = False
        self.watcher = ChangeWatcher(self.env) if watch else None

    def _retry_later(self):
        if self.watcher is not None:
            self.watcher.retry_later(time.time())

    def due(self, now) -> bool:
        """True when the bindings should be read: after a change signal (see
        ChangeWatcher), and always when there is no watcher."""
        return True if self.watcher is None else self.watcher.due(now)

    def refresh(self) -> bool:
        """Read the bindings; draw the files when they changed. True when `files` changed."""
        try:
            wm, bindings = read_bindings(self.env)
        except Exception as e:  # noqa: BLE001 -- a window manager that does not answer
            if not self._warned:
                log.warning("Key bindings of the window manager not read: %s", e)
                self._warned = True
            self._retry_later()
            return False
        self._warned = False
        try:
            drawn = overlay_bindings(bindings)
            signature = hashlib.sha256(
                json.dumps([wm, drawn], sort_keys=True).encode()).hexdigest()
        except Exception:
            self._retry_later()     # e.g. the icon file could not be read
            raise
        if signature == self._signature:
            if self.watcher is not None:
                self.watcher.succeeded()
            return False
        old = self.files
        try:
            files = self._write(wm, drawn)
        except Exception:
            # The files may be half replaced: forget the signature, so the next poll
            # writes again, also when the config goes back to its earlier state.
            self._signature = None
            self._retry_later()
            raise
        if self.watcher is not None:
            self.watcher.succeeded()
        self._signature = signature
        self.wm, self.count, self.files = wm, len(drawn), files
        if wm is not None:
            log.info("%s: %d key bindings drawn as keycap images", wm, len(drawn))
        return self.files != old or bool(self.files)

    def _write(self, wm, drawn):
        from polyhost.services import user_overlays
        root = self.root or root_dir()
        stem = "wm_" + (wm or "none")
        if not drawn:
            for name in glob.glob(os.path.join(root, "wm_*.png")):
                user_overlays._retry(os.remove, name)
            return []
        os.makedirs(root, exist_ok=True)
        clean = [user_overlays.check_binding(b) for b in drawn]
        staged = user_overlays._write_files(wm, clean, root, stem=stem)
        files = []
        for src, dst in staged:
            if src is None:
                if os.path.exists(dst):
                    user_overlays._retry(os.remove, dst)
                continue
            user_overlays._retry(os.replace, src, dst)
            files.append(dst)
        for name in glob.glob(os.path.join(root, "wm_*.png")):
            if name not in files:       # the files of a window manager no longer running
                user_overlays._retry(os.remove, name)
        return files
