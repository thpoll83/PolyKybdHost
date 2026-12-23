# MCP server for AI assistants: plan

**Status:** version 1 and version 2a built (2026-11-27): `polyhost/mcp/`,
`polyctl mcp`, the key table `res/key_positions.yaml` and `services/key_names.py`;
for 2a `services/key_drawing.py`, `services/user_overlays.py`,
`services/overlay_preview.py` and `gui/user_overlays_dialog.py`. Version 2b (images
per physical key) is built on both sides and waits for firmware protocol 40
(qmk_firmware#493; host: `device/key_images.py`); the entry in [`FUTURE_WORK.md`](FUTURE_WORK.md) says
why it waits. Security record: HOST-9 in `polykybd-ctnd/docs/SECURITY_AUDIT.md`.

## Using it

Start PolyKybdHost (tray or daemon) and turn on *Settings > Connections > AI assistants > Allow AI
assistants (MCP)* (`polyctl settings set mcp_enabled true`). It is off by default.
Then register the server with the AI client. Run this in the shell where `polyctl`
works (with the venv active, if it is in one):

```bash
polyctl mcp --setup
```

It prints the `claude mcp add` command for Claude Code and the JSON entry for other
clients, both with the absolute path of `polyctl` (or of the venv's Python with
`-m polyhost.cli.polyctl`). Use them as printed. A client does not start the command
in your shell, so a bare `polyctl` that is installed only in a venv is not on its
`PATH`: the start fails at once and the client reports "Connection closed".

The server starts and lists its tools while the host is not running; each tool then
answers "PolyKybdHost is not running". While the setting is off, each tool answers
that AI assistants are turned off, and names the setting; `get_status` answers
`{"mcp_enabled": false, "note": ...}` instead of failing, so an assistant can tell
the user how to turn it on. Only the user can: `settings.set` is not on the
allow-list.

### Registering the server with a client

`polyctl mcp install <client>` registers the server; `polyctl mcp uninstall <client>`
removes it. Both show the change and ask first (`--dry-run` shows it only, `-y` does
not ask), need no running host, and never turn on `mcp_enabled`: that stays a
separate step (maintainer, 2026-12-11). Code: `polyhost/mcp/install.py`.

| Client | What install does |
|---|---|
| `claude-code` | runs `claude mcp add --scope user polykybd -- <polyctl> mcp` |
| `opencode` | runs `opencode mcp add polykybd --global -- <polyctl> mcp`; uninstall removes `polykybd` from `mcp.servers` (or `mcp`, older versions) in `$XDG_CONFIG_HOME/opencode/opencode.json`, because opencode has no `mcp remove` |
| `claude-desktop` | `mcpServers.polykybd` in `claude_desktop_config.json` (macOS `~/Library/Application Support/Claude/`, Windows `%APPDATA%\Claude\`, Linux `~/.config/Claude/`) |
| `codex` | `[mcp_servers.polykybd]` in `$CODEX_HOME/config.toml` (default `~/.codex/`) |
| `copilot` (alias `vscode`) | `mcpServers.polykybd` with `"type": "local"` in `$COPILOT_HOME/mcp-config.json` (default `~/.copilot/`); VS Code's Copilot reads the same file |
| `gemini` | `mcpServers.polykybd` in `~/.gemini/settings.json` |
| `qwen` | `mcpServers.polykybd` in `~/.qwen/settings.json` |
| `cursor` | `mcpServers.polykybd` with `"type": "stdio"` in `~/.cursor/mcp.json` |

- **The formats are from each client's documentation**, read on 2026-12-11. A
  client's own command is used where its docs do not show where the entry goes
  (Claude Code) or where the file format just changed (opencode, V2 docs: entries
  under `mcp.servers`). When that command is not on `PATH`, polyctl prints it.
- **Only the `polykybd` entry changes.** Other servers and settings stay; a file that
  is not plain JSON (comments, JSONC) is not touched, and the error says to add the
  entry by hand. Each file written is first copied to `<file>.polykybd.bak`, as the
  agent hook installer does. A JSON file is written back with a 2-space indent.
- **Codex's TOML is edited by line and then checked.** A header counts only outside a
  multi-line string, `[[...]]` ends a table, and `mcp_servers . "polykybd"` is the same
  table. The result must parse (`tomllib`, Python 3.11+) and differ from the file only
  in our server; otherwise nothing is written and the error says to edit by hand.
- **A file that changed while the question was open is not written.** polyctl plans
  again after the answer and stops if the result differs from what it showed.
- **Not confirmed in the docs:** the per-OS paths of the Gemini, Qwen, Copilot and
  Cursor files outside the home folder.

## The `mcp_enabled` setting

- **The MCP server names its connection.** Right after the `hello` it sends
  `client.identify {"client": "mcp"}`. From then on `ControlServer.dispatch()`
  refuses every request on that connection with `ERR_MCP_DISABLED` while
  `mcp_enabled` is off. The setting is read on every request, so a change applies
  at once, also to a server that is already running.
- **The host checks the allow-list a second time.** On an MCP connection it refuses
  a method that `tools.ALLOWED_METHODS` does not list, and `settings.get` for any
  other key than `brightness_set_daylight_dependent`, even when the MCP server
  itself did not check.
- **It gates an honest client only.** A connection that does not identify itself
  (`polyctl`, the tray app) is not gated, and a process that can read the authkey
  can open such a connection. The setting stops an assistant that a user added to a
  client; it is not a security boundary against code that runs as the user.
- **A host older than the method** answers "unknown method", and the MCP server
  refuses to work with it (fails closed): that host could apply neither the setting
  nor its allow-list check. The assistant is told to update PolyKybdHost.

## Goal

Let an AI assistant (Claude, ChatGPT, Gemini, Cursor, Codex and others) read and
change the keyboard's state when the user asks in plain language: "switch the
keyboard to Greek", "put mute on the outer left thumb key", "make keys for my
app". The assistant talks to a small MCP server (Model Context Protocol), and the
server talks to the host through the control socket that `polyctl` already uses.

A competing keyboard (Keysible 69, crowdfunding planned for February 2027)
advertises a built-in MCP server with tools such as `set_key_styled`,
`set_key_actions`, `add_key_dynamic`, `build_flow` and `push_to_device`. This plan
does not copy that tool set. It exposes what PolyKybd already does, through the
paths that already exist.

## This is not the agent keys

The agent keys ([`agent-keys-agent-setup.md`](agent-keys-agent-setup.md),
[`agent-registry-plan.md`](agent-registry-plan.md)) show the STATE of AI coding
agents on the number row. They use hooks, not MCP, because an MCP tool runs only
when the model calls it, so it cannot report "waiting for permission". That
reasoning stays valid, and this plan does not change the agent keys. The "MCP shim"
the registry plan lists for later is a different thing: an identity source for
agents without hooks.

This plan is the other direction: the assistant CONTROLS the keyboard, on the
user's request.

## What exists to build on

- **The control socket** (`polyhost/server/protocol.py`, `control_server.py`):
  local only (Unix socket or Windows named pipe), authkey file with mode 0600,
  JSON-RPC, a `hello` version gate. It runs in the daemon and in the in-process
  tray, so the server works in both modes.
- **`RpcClient`** in `polyhost/cli/polyctl.py`: connects with the local endpoint and
  authkey. The MCP server uses it, so it needs no new listener.
- **The `M_*` methods** that already call gated `PolyCore` methods. Each one already
  returns the "firmware too old" error on an older keyboard, so the server adds no
  protocol checks of its own.
- **`res/keycodes.h`** (mirrored from qmk): keycode names for the keymap tools.
- **The overlay pipeline** (`scripts/generate_app_overlays.py`, binding YAML files
  as in `res/overlay_sources/<app>/bindings.yaml`, the icon library in
  `res/fontpack/icon_ids.yaml`). Version 2 uses it.

## Identifying a key

The split72 has no F-row and no printed legends, and the firmware addresses a key by
matrix row and column, which means nothing to the user or the assistant. So every
tool that takes a key resolves a key reference, and two tools describe the board.

- **Every key has a name from its place on the PCB: `L:X.Y` or `R:X.Y`.** `L` is
  the left half and `R` the right half. `X` counts the columns from the outer edge
  towards the middle, and `Y` the rows from the top, both from 1. Examples: Esc is
  `L:1.1`, Tab below it `L:1.2`, and the AI key `R:1.1`.
- **`X` and `Y` come from the switch positions in the KiCad boards**
  (`PolyKybd/poly_kybd/poly_kybd_split72_left.kicad_pcb` and `_right`, footprints
  `SW_K_<n>`), not from the KLE file, because the PCB is the authority for key
  positions ([`layout-editor.md`](layout-editor.md)). `X` is the column nearest
  to the switch (the outer column, then 1.25U to the next, then 1U, 19.05 mm),
  for the rotated thumb keys too. `Y` counts the keys of that column from the top,
  starting at the row nearest to the column's top key: row 1 for columns 1 to 7,
  row 3 for column 8, whose top key is the expansion-port key. So the outer thumb
  pair is `8.4` and `8.5`, not the rows their centres are nearest to.
- **Checked on the current boards (2026-11-27):** the 36 switches of each half get
  36 different names, and both halves give the same set of names, so `L:X.Y` and
  `R:X.Y` are always the same place on each side. The KLE file has 37 keys per
  half; the extra one is `L:8.3` / `R:8.3`, the key over the expansion port, which
  has no `SW_K` switch footprint and no display. The grid, with each key's matrix
  `row,col` (the two halves drawn as they sit on the desk):

  ```
         Left half (X from the left edge)             Right half (X from the right edge)
    Y\X     1    2    3    4    5    6    7    8   |    8    7    6    5    4    3    2    1
      1   0,0  0,1  0,2  0,3  0,4  0,5  0,6    .   |    .  5,1  5,2  5,3  5,4  5,5  5,6  5,7
      2   1,0  1,1  1,2  1,3  1,4  1,5  1,6    .   |    .  6,1  6,2  6,3  6,4  6,5  6,6  6,7
      3   2,0  2,1  2,2  2,3  2,4  2,5  2,6  3,7   |  8,0  7,1  7,2  7,3  7,4  7,5  7,6  7,7
      4   3,0  3,1  3,2  3,3  3,4  3,5  3,6  4,7   |  9,0  8,1  8,2  8,3  8,4  8,5  8,6  8,7
      5   4,0  4,1  4,2  4,3    .  4,4  4,5  4,6   |  9,1  9,2  9,3    .  9,4  9,5  9,6  9,7
  ```

  The cells with `.` have no key. The thumb keys are `6.5`, `7.4`, `7.5`, `8.4`
  and `8.5` on each half.

  ![Split72 key names and aliases, drawn at the PCB switch positions](images/split72-key-names.svg)
- **Aliases count across the middle.** `X` may go on past 8 into the other half,
  so a key can be named from either side: `L:X.Y` with `X` from 9 to 16 is
  `R:(17 - X).Y`, and `R:X.Y` with `X` from 9 to 16 is `L:(17 - X).Y`. For example
  `L:9.4` is `R:8.4` and `L:10.4` is `R:7.4`. An alias of a place with no key (for
  example `L:12.5`, which would be `R:5.5`) is an error. Tools accept aliases and
  always return the canonical name, the one from the key's own half.
- **The names are a frozen table**, generated once from the boards and shipped
  (`res/key_positions.yaml`, name → matrix `row,col`), not computed at runtime, so a
  later board revision or KLE correction does not rename a key.
  `tests/services/key_names_test.py` compares the table with the KLE file's `row,col`
  labels. When the table was written, every switch's centre was within 4.9 mm of the
  KLE key with the same `row,col` (key pitch 19.05 mm).
- **`list_keys(layer=0)`** returns the 74 keys with, for each key: its name
  (`L:1.1`), the matrix `row` and `col` the control methods use, `thumb`,
  `has_display` (false for the two keys over the expansion ports), and the
  `keycode` on the requested layer and `base` on layer 0, as names.
- **`show_layout(layer)`** returns the grid above with each key's keycode in its
  cell instead of the matrix position, as the shortest QMK name without `KC_`
  (`ESC`, `MO(5)`), like the drawings in the firmware's
  `keymap.c`. An assistant reads positions ("the two keys left of the space bar")
  more reliably from a drawing than from a list.
- **A key reference** in a write tool is one of `"L:1.1"` (or an alias such as
  `"L:9.4"`),
  `{"base": "KC_Q"}` (the key that sends Q on layer 0) or
  `{"row": 2, "col": 3}`. A `base` reference that matches no key, or more than
  one, returns an error that lists the candidates. The server never guesses a key.
- ⚠️ **A keycode is not the legend the user sees.** With a German layout `KC_Y`
  shows Z. The legend for each language is in the firmware's table, which the host
  does not have, so "the key with the Z" resolves only through the assistant
  asking the user, or through a new query (see *Open questions*).
- **Only the split72 has a KLE file.** Until the split42 has one, the key tools
  return an error when `get_status` names a split42.

## Version 1: tools over existing methods

No new HID command, so no protocol version increase. Every tool uses existing
control methods. Three tools also read a file: `list_app_overlays` reads the
shipped overlay mapping file (`res/overlay-mapping.poly.yaml`; there is no user
mapping file yet), and `list_keys` and `show_layout` read the frozen
key table (see *Identifying a key*), which every tool that takes a key also uses
to resolve it.

| Tool | Control method | Kind |
|---|---|---|
| `get_status` | `status.get` | read |
| `list_languages` | `lang.list` | read |
| `get_keymap(layer)` | `keymap.layer_count`, `keymap.buffer` | read, keycodes as names |
| `list_app_overlays` | the overlay mapping file | read, application names only |
| `set_language(lang)` | `lang.set` | write |
| `set_brightness(value \| "default")` | `brightness.set`, `brightness.daylight_refresh` | write |
| `set_idle_style(style)` | `idle.style.set` | write |
| `set_glyph_script(script)` | `glyph.script.set` | write |
| `list_keys(layer)`, `show_layout(layer)` | `keymap.buffer` and the key table | read |
| `set_key(layer, key, keycode)` | `keymap.buffer`, then `keymap.set` | write, stored in EEPROM |
| `set_overlays(enabled)` | `overlay.enable`, `overlay.disable` | write |

- **`set_key` returns the previous keycode**, so the assistant can undo the change.
  `keymap.set` reports only whether the write worked, so the tool reads the key's
  current keycode with `keymap.buffer` right before it writes, and returns that
  value as `previous`. If another client (the layout editor, `polyctl`) changes the
  same key between the read and the write, `previous` is the value the tool read,
  not the one it overwrote; the result says so. The keyboard stores a keymap edit
  in EEPROM at once, so the change survives a restart.
- **The key tools also call `status.get`**, to refuse a split42.
- **`set_brightness("default")` clears a manual brightness** and returns to the
  mode the user configured, as the tray's *Back to automatic* row does
  (`brightness.daylight_refresh`): daylight-dependent brightness when the host
  setting `brightness_set_daylight_dependent` is on, otherwise the keyboard's own
  stored level (`AUTO_OFF`). It cannot switch the daylight mode on: that is a
  setting, and `settings.set` is not exposed. The tool says which mode it
  returned to; to know it, it reads that one setting with `settings.get`, the only
  key the server may read.
- **`get_keymap` returns names** (`KC_A`, `MO(1)`), not numbers, because an
  assistant reads names correctly and numbers it does not.
- **Every write tool has the MCP annotation `destructiveHint` or `idempotentHint`,
  and every read tool `readOnlyHint`**, so the client asks the user before a write
  when it is set to do that.

### Not exposed, on purpose

These methods stay out of the server. The tool list is an allow-list, and a test
fixes it (see *Tests*).

| Methods | Why |
|---|---|
| `fw.flash`, `fw.apply_staged`, `fw.bootloader`, `fw.set_handedness` | can make the keyboard unusable; a firmware update stays a deliberate user action |
| `fontpack.flash`, `fontpack.sync`, `fontpack.wipe`, `doom.install`, `doom.install_pack` | write to flash; `doom.install_pack` sends executable code |
| `update.install`, `host.shutdown` | change or stop the host |
| `keymap.reset` | also erases every macro |
| `commands.execute` | raw command lines, including key injection |
| `settings.set` | some settings open network listeners (`window_report_network_enabled`, `dev_legacy_plaintext_relay`) or change telemetry |
| `overlay.mapping_send`, `overlay.reset_*` | low-level state the matcher owns |
| `window.report`, `agents.*`, `telemetry.*` | other features' inputs |

## Version 2: overlays from a description, and keys drawn freely

**Status:** 2a built (2026-11-27); 2b (per physical key) built on both sides
(2026-11-28), shipping with firmware protocol 40. Two requests:

- "Make keys for my app": an overlay set for one application, from a list of
  shortcuts.
- "Draw this on that key": any picture on one key, with or without the key's
  legend.

Both write the same thing, an overlay set in a user folder, so they share one
pipeline. A drawn key is one binding whose picture the assistant drew.

### What the firmware already does

Nothing in version 2 needs a firmware change or a protocol version increase.

- **An overlay image is 72×40 px, 1 bit**, one per keycode and modifier
  combination (`res/overlay_specification.md`). The firmware draws the legend
  first, cuts a 3 px margin around the image's ink out of it, and draws the image
  on top (`copy_overlay_to_buffer()` in qmk `keys_com/key_render_helpers.c`).
- **"Without glyph" exists since protocol v25.** A key listed in the overlay file's
  `polykybd-no-legend` PNG chunk is drawn with the image only: the firmware clears
  the whole keycap first. The generator writes the chunk for a binding with
  `legend: false` (`scripts/generate_app_overlays.py`), and the send path passes it
  to `send_overlay_mapping(no_legend=...)`. On firmware older than v25 the legend
  stays.
- ⚠️ **An overlay belongs to a KEYCODE, not to a physical key.** An image for
  `KC_ENT` shows on every key that sends Enter on the active layer. Only 90
  keycodes have an overlay slot: the letters, digits, F1 to F12, the navigation and
  editing keys, the punctuation keys and the eight modifiers. A key that sends
  `MO(5)`, `TO(12)` or a PolyKybd keycode (`0x7FA8`) cannot get an image. Images
  per physical key would need a new firmware slot table; that is not in this plan.
- **An overlay shows only while its app is focused**, chosen by the window matcher
  from `overlay-mapping.poly.yaml`. One switch shows at most 600 distinct images
  (`OVERLAY_POOL_CAPACITY`).

### The pieces

1. **A user overlay folder**, `user_overlays/` in the config directory, with one
   subfolder per set: `set.yaml` (app, bindings) and the drawn PNGs
   `user_<app>.mods.png` (and `.combo`, `.extra`, `.gui`), written by
   `services/user_overlays.py` with the no-legend chunk. The `"*"` set is the folder
   `_all`. No separate user mapping file: the sets themselves are the mapping.
2. **The merge.** At load and after every change, `merged_mapping()` lays each set
   over the shipped entry for its app: its files (absolute paths) are appended to
   every `overlay` list of the entry, its URL, title and OS routes included. An app
   with no shipped entry gets a new one. The send keeps the LAST image per key and
   modifier (`send_overlays_mru`, "a later source wins a key"), so the files go out
   in this order: the `"*"` set, the shipped set, the user's set for the app.
   `PolyCore._with_star_set()` puts the `"*"` set in front of all three sends (the
   template send, the generic set and its clear). Where a window has no overlay, the
   core sends the `"*"` set alone instead of a DISABLE, and a changed set is sent at
   once rather than at the next app switch. The generic icons skip the keys the
   `"*"` set draws, because it is a real source and they are synthetic ones. The tools write only
   the entries they created (each carries `source: mcp`) and leave every other
   line of the file as it is. A user who edits the file by hand keeps their edits.
3. **New control methods in the host** (`user_overlay.list`, `.get`, `.set`,
   `.clear`, `.preview`). The host, not the MCP server, checks the request, writes
   the files, runs the generator in-process and reloads the mapping, so
   `mcp_enabled` and the allow-list apply to every write, and a change shows at the
   next window switch, or at once when the app is focused. The MCP server writes no
   file.
4. **The tools** below.

### Tools

| Tool | What it does |
|---|---|
| `find_icons(query)` | Searches the icon library names (`res/fontpack/icon_ids.yaml`, 3556 entries such as `concept:material:content_copy`) and returns up to 20, each with its size in pixels. |
| `list_overlay_keys()` | The 90 keys that can have an image, by key name, and which physical keys send each one on layer 0. |
| `create_overlay(app, bindings, expires_in_s=none)` | Writes or replaces the user set for `app`. `bindings` is a list of `{key, drawing, mods, legend, follow}`; a label or an icon is a `text` or `icon` shape, and `follow` `"key"` is for `"*"` only. A key whose keycode can have no image (a layer key, a macro) is left out and listed in `skipped` with the reason; any other refused binding refuses the whole call. Returns the placed keys. |
| `list_user_overlays()` | The user's sets, by app, with their key counts. |
| `draw_key(app, key, drawing, mods=[], legend=true, follow="keycode", expires_in_s=none)` | Adds or replaces one binding in the user set for `app` (`"*"` for every app, see below) and regenerates it. `follow` applies to `"*"` only. |
| `clear_key(app, key, mods=[])`, `delete_overlay(app)` | Remove one binding, or the whole user set and its mapping entry. Only sets in `user_overlays/` can be removed. |
| `preview_overlay(app, mods=[], layer=0, bindings=none)` | Both halves with every key's image while `layer` is held, at 2× scale, as an MCP image, with the keycode name on keys that have no image. A key drawn with its legend is marked, and the cut the firmware makes into the legend is shown as a 3 px outline. With `bindings`, a dry run: they are drawn as `draw_key` would add them, in a temporary folder; nothing is stored and nothing is sent to the keyboard. |

- **`key`** is a key reference as in version 1 (`"L:3.2"`, `{"base": "KC_Q"}`) or a
  keycode name (`"KC_F5"`). A physical key resolves to its keycode on layer 0. The
  result names every other physical key that sends the same keycode, because the
  image shows there too.
- **`legend`** false draws the picture without the key's legend.
- **`app`** is a name from `list_app_overlays`, or any process name the window
  matcher sees (the lowercased name up to the first dot).
- **`expires_in_s`** (1 to 600, `MAX_EXPIRY_S`, the bound decided for version 5)
  makes the drawings timed. They are merged into the set, also by `create_overlay`.
  Each binding stores `expires_at` and, in `restore`, the lasting binding it
  replaced. The core's tick (`_expire_user_overlays`) puts `restore` back, or removes
  the binding, when the time comes. The time is in the set file, so a drawing also
  ends after a restart. A set file that cannot be written when it expires is tried
  again after 1 s, then after a wait that doubles up to 60 s (`EXPIRY_RETRY_FIRST_S`,
  `EXPIRY_RETRY_MAX_S`); a drawing of another set that ends sooner still ends on time.
  Without a window handler (headless), the tick sends the last
  explicit overlay send again after any change to the user's sets, so an expired "*"
  drawing also leaves the keyboard (`_refresh_headless_overlays`). A send or disable
  that fails is tried again after the same growing wait. A disable ends this:
  nothing is sent again until the next explicit send, and a send already queued for
  the forgotten send is dropped. Each queued job carries the send it was queued for
  and does nothing once a newer send or a disable replaced it. A timed drawing
  over a timed drawing restores the lasting
  one under both; the first timed drawing does not come back. This is the stopgap
  for "show it for a while"; version 5 replaces it.
- **`get_status`** has `overlays`: `shown` (overlays are on on the keyboard, as the
  window handler last sent; null without a display), `app` (the focused app the
  handler matched), `generic_overlays_enabled` and `next_expiry_in_s`.

### The drawing format

The assistant describes the picture; the host draws it on a 72×40 1-bit canvas with
PIL, which is a runtime dependency on every platform. A drawing is a list of
shapes, drawn in order:

```json
[
  {"rect": [0, 0, 72, 40], "fill": false, "width": 2},
  {"line": [6, 34, 66, 6], "width": 3},
  {"ellipse": [24, 8, 24, 24], "fill": true},
  {"polygon": [[36, 4], [60, 36], [12, 36]], "fill": false},
  {"text": "F5", "at": [36, 20], "size": 18, "align": "center", "valign": "middle"},
  {"icon": "concept:material:content_copy", "at": [44, 12]},
  {"bitmap": ["..##..", ".####.", "######"], "at": [0, 0], "scale": 2},
  {"erase": true, "rect": [30, 0, 12, 40]}
]
```

`{"clear": true}` erases the shapes before it. A drawing with no lit pixel is not an
image: the loader skips a black cell and `OverlayData` sends only the lit pixels, so
the key keeps its own image and legend, and the result has a note. An empty key
needs a firmware change (version 5).

- Coordinates are pixels, `[0, 0]` at the top left. `rect` and `ellipse` take
  `[x, y, w, h]`. Every shape is clipped to the canvas; a shape outside it draws
  nothing and the result says so.
- `text` is placed by its anchor: `at` x is the left edge, the centre or the right
  edge (`align`), `at` y is the top, the middle or the bottom of the letters
  (`valign`, default middle). A note says when the text runs past the key edge.
- `text` is drawn with Pillow's built-in scalable font (Aileron, Pillow 10.1 or
  newer, `ImageFont.load_default(size)`), without anti-aliasing. It is the same on
  every platform and needs no file. It has Latin letters only: Greek, Cyrillic or
  CJK text draws as boxes, and the tool refuses it. The keyboard's own Latin faces
  are compiled into the firmware and are not in the shipped font packs, so the host
  cannot draw with them without a qmk_firmware checkout.
- `icon` draws one of the 3556 icons of the shipped icon library
  (`res/fontpack/icons.plyi`, named in `icon_ids.yaml`, read with
  `services/icon_library.parse()`), at its own size. `at` moves its top-left
  corner; without `at` it stays where the library puts it. An icon left in its
  library position is a library frame, so the keyboard draws it from its own flash
  and it costs no upload. Icons are not scaled: a scaled 1-bit icon loses lines.
- `bitmap` is rows of `#` and `.`, for exact pixel art.
- `"erase": true` draws in black, to cut a gap into earlier shapes.
- **Why a shape list, not SVG:** the host's SVG rasteriser
  (`services/svg_raster.py`) draws only flat `<path>` icons, without strokes or
  text, and `cairosvg` does not install on Windows. A shape list renders the same
  on every platform, and every shape is a call the host checks.
- **Limits:** at most 200 shapes, 2000 points in total and 64 characters of text per
  drawing; a `bitmap` is at most 40 rows of 72 columns.
- With `legend` true, the firmware cuts a 3 px margin around the drawing's ink out
  of the legend. A drawing that fills the key leaves no legend; the preview shows
  that cut. The preview cannot show the legend itself: the host has neither the
  firmware's Latin faces nor the legend table of each language (see *Identifying a
  key*).

### Every app, or one app

- **An app's set follows the keycode**, as every overlay does today.
- **The `"*"` set holds drawings for every app.** The host adds it to every overlay
  send: the focused app's images first (shipped and user), then the `"*"` images on
  the keys they leave empty. With no app matched, the `"*"` set is the only one.
- **A `"*"` drawing chooses how it is addressed**, with `follow`:
  - `"keycode"` (version 2a): like an app overlay. It shows on every key that sends
    that keycode, on any layer, and works on today's firmware.
  - `"key"` (version 2b): on one physical key, whatever it sends, on any layer, also
    on a key that sends `MO(5)` or a PolyKybd keycode. It needs the firmware change
    below.

### Version 2b: images per physical key (firmware)

Today the firmware finds a key's image by keycode: `copy_overlay_to_buffer()` turns
the keycode and the held modifiers into one of 810 display positions, and
`display_to_pool[]` (set by cmd 33, bridged to the other half, repaired after a lost
bridge report) turns that into one of the 600 pool images. A physical key has no
entry in that chain.

- **A second, small table:** for each of the 74 physical keys, a pool slot or none,
  and a no-legend flag. A new HID command sets and clears it, version-gated
  (`FEATURE_MIN_PROTOCOL`, a protocol version increase on both sides, the
  `add-gated-hid-command` skill). The master bridges it to the other half like the
  overlay mapping and repairs it the same way after a lost report.
- **Drawing order in `update_displays()`:** the keycode image first, as today. When
  the keycode has none, the physical key's image. So an app's own icon stays on top,
  as for keycode drawings.
- **One image per physical key, in every modifier state** where the keycode has no
  image. Per-modifier images per physical key would need 74 × 16 entries; nobody has
  asked for that.
- **The images use the same pool and upload path.** The host's MRU claim pass must
  reserve their slots, and the send loop must agree with it
  (`tests/device/mru_claim_test.py`): the rule in the host rules file.
- **The host decides by protocol:** on older firmware a `follow: "key"` drawing is
  refused with the firmware version it needs, not drawn by keycode instead.

Version 2a is built first. 2b needs a firmware release, then the host release.

**As built (2026-11-28).**
- The wire range is the one this section proposed as a new command: no command
  and no byte were added. A cmd 33 `from` of 1456 + matrix index (`row * 8 + col`)
  names a physical key; 1440..1455 stay free for the host's 1440/1440 padding.
  Older firmware ignores every `from` from 1440 up. qmk_firmware#493 stores the 80
  entries after the keycode positions, so the slave repair, the no-legend offset
  and the dim flag cover them unchanged.
- Host: a `"*"` binding with `follow: "key"` is written to `user__all.keys.png`
  (cell = matrix index, white on black). `device/key_images.KeyImageConverter`
  reads it, and `send_overlays_mru` maps its images to `KEY_OVERLAY_BASE + index`
  in the same claim pass and send loop as every other image, so the MRU cache
  holds them like any image. Below protocol 40 (`FEATURE_MIN_PROTOCOL["key_overlay"]`)
  the file is not sent, and `draw_key` refuses `follow: "key"` with the protocol
  it needs. The emulated keyboard refuses a physical-key `from` below v40, so the
  protocol sweeps catch an ungated send.
- One image per physical key, in every modifier state, `mods` refused.

### Rules

- This is per-application configuration that the user asked for. It does not change
  the rule of [`generic-icons-plan.md`](generic-icons-plan.md): the automatic
  shortcut harvest still uses no per-application configuration.
- The tools write only inside `user_overlays/`, with file names the host makes from
  the app name (letters, digits, `-` and `_`; anything else is refused). They read
  no file the assistant names and download nothing.
- `mcp_enabled` gates these tools like the others. New control methods go on the
  allow-list, and the frozen test changes with them.

### Decided (2026-11-27, maintainer)

- An app's set follows the keycode. A `"*"` drawing chooses `follow: "keycode"` or
  `follow: "key"`; the second waits for version 2b.
- The `"*"` set is wanted.
- A user set for an app that has a shipped set is laid OVER it: the user's keys
  first, the shipped images on every other key.
- The tray gets a page that lists the user sets, with Remove. Built as a dialog,
  *Maintenance > Made by AI assistants…* in the tray menu (the top level
  stays the simplified set `tests/gui/host_client_test.py` pins), not as a Settings
  page:
  `tests/gui/settings_dialog_test.py` allows no push button in Settings besides OK,
  Cancel and Generate.

## Version 3: the attention ring and tutorials

Built. The keyboard can point at a key and guide the user through steps: the
attention ring (cmd 47, firmware protocol 32) and the host's tutorials
([`tutorials-plan.md`](tutorials-plan.md): ring, spotlight and status text, cmd 49,
protocol 35). An assistant uses both: it rings one key to show it, or writes a
whole tutorial for something the user asked about.

### Tools

| Tool | Control methods | Kind |
|---|---|---|
| `ring_key(key, count=3)`, `ring_key(stop=true)` | `key.attention`, `tutorial.state`, the keymap reads | write |
| `list_tutorials` | `tutorials.list` | read |
| `get_tutorial(id)` | `tutorial.get` (new) | read |
| `save_tutorial(yaml)` | `tutorial.save` (new), `status.get` | write |
| `delete_tutorial(id)` | `tutorial.delete` (new) | write |
| `start_tutorial(id)` | `tutorial.start` | write |
| `tutorial_step(next\|back\|stop)` | `tutorial.action` | write |
| `tutorial_status` | `tutorial.state` | read |

- `ring_key` takes a key in every form `draw_key` takes. `count` is 1 to 255 (one
  byte in cmd 47); 0, "until cancelled", is not offered, so an assistant cannot
  leave a key ringing. A key without a display is refused before anything is sent.
  It is refused while a tutorial runs, because the tutorial owns the ring.
- The assistant writes a script in the format of `tutorials-plan.md`, usually after
  reading a shipped one with `get_tutorial`. `get_tutorial` returns shipped and
  assistant scripts, never the user's own, which may hold notes the tutorial does not
  show. `list_tutorials` returns errors only for the assistant's own files. The host checks it with the same
  `parse_script()` the shipped scripts pass, and the error names the field.

### Where an assistant's tutorials are stored

- In their own folder, `<config dir>/assistant_tutorials/<id>.yaml`, beside the
  user's `tutorials/` folder. The host picks the file name from the checked `id`;
  the assistant never passes a path.
- An assistant script never replaces a shipped or user script. `save_tutorial`
  refuses an id that one of them has, and the loader skips an assistant file whose
  id they have (for example after a host update ships that id) and lists it as an
  error.
- At most 64 KB per script (the largest shipped one is about 2 KB) and 50 scripts
  (`ASSISTANT_MAX_BYTES`, `ASSISTANT_MAX_FILES`). Saving an id again replaces that
  script and does not count as a new one.
- `delete_tutorial` removes only files in this folder.
- The tray dialog *Maintenance > Made by AI assistants…* lists these tutorials
  beside the overlay sets, with Remove, and also the files the loader skipped, with
  the reason. Script texts are shown as plain text, never as rich text. *Help & About > Tutorials* shows them with
  the mark "made by an AI assistant".

### Keys changed together, undo, lighting, combos and macros

Added after a run of user scenarios through the server (2026-12-01) showed that a
swap made of two `set_key` calls can fail half-way and leave no Ctrl key.

| Tool | Control methods | Kind |
|---|---|---|
| `set_key`, `set_keys(changes)`, `swap_keys(a, b)` | `assistant.keys.set` (new), the keymap reads | write |
| `list_changes`, `undo` | `assistant.changes`, `assistant.undo` (new) | read, write |
| `get_lighting`, `set_lighting` | `rgb.get`, `rgb.set` | read, write |
| `list_combos`, `set_combo`, `set_tap_dance`, `clear_combo` | `combos.get`, `assistant.combo.set` (new) | read, write |
| `list_macros`, `set_macro`, `clear_macro` | `assistant.macros`, `assistant.macro.set`, `assistant.macro.clear` (new) | read, write |
| `list_language_slots`, `define_language`, `clear_language_slot` | `user_lang.get`, `assistant.user_lang.define`, `assistant.user_lang.clear` (new, firmware v48) | read, write |

- **Keys, combos and macros are written only through `assistant.*` methods.** The host
  checks every change of a call before the first write, puts the earlier keys back
  when a write fails, and records the call as one group in
  `<config dir>/assistant_changes.json` (`services/assistant_changes.py`). `keymap.set`,
  `combos.set` and the `macro.*` methods are not on the allow-list.
- **`undo` puts back the newest group**, also in a later chat. A key, combo or macro
  that was changed since (by the user or another program) is skipped and named. The
  log keeps the newest 100 changes.
- **A group that exactly reverses the newest group removes it** instead of being
  logged: the same keys, combos or macros, each found at the value that group wrote
  and put back to the value it had before. A value someone changed in between stays
  in the log. Group numbers are never used twice, so a stale Forget button cannot
  remove a newer group. A restore by hand then leaves nothing for `undo` to apply again. A
  partial reversal is logged as a normal group. `clear_macro` writes the look the
  firmware gives an empty slot (its Mayan numeral over "Macro"), so clearing a macro
  an assistant wrote into an empty slot folds too.
- **Only the user forgets log entries**: Forget and Forget all in Tray → Maintenance →
  "Made by AI assistants", and `polyctl assistant changes` / `polyctl assistant forget
  <group>|--all`. `assistant.forget` is not on the allow-list: an assistant cannot
  remove the user's way back from its changes. Forgetting changes nothing on the
  keyboard.
- **User languages (firmware v48)**: keycap languages an assistant defines, 16 from
  firmware v51 and 3 before. `define_language` takes a slot (0..15, or 0..2 before
  v51; the core refuses an index the keyboard does not have), a language tag (`la-VA`, `haw-US`,
  `sr-Latn-RS`) and `keys`: a key name (KC_A..KC_SLASH, KC_NONUS_BACKSLASH) mapped to a
  legend string or to `{normal, shift, caps, altgr, shift_altgr}`, each up to three characters. A
  tag no built-in language has is added to `list_languages` under a code made from it
  (`laVA`). When no code can be made (a 3-letter language no built-in uses, such as
  `chr-US`) or the code is taken, the language keeps its slot's fixed code, `qaZZ` for
  index 0 up to `qpZZ` for index 15. Use the code `list_languages` reports. A built-in's tag needs `override: true` and replaces that language until
  the slot is cleared. `missing` lists characters no resident font or shipped font
  pack draws (`services/user_languages.missing_glyphs`). A key can also have an `output`
  (`services/user_lang_outputs.py`), what it types. A keyboard with firmware v52 stores it
  and types it (`core/language_typing.py`); for an older one the host keeps it. Installing a layout into the operating system stays the user's own action: no
  tool does it (maintainer's decision, 2026-12-22). The log entry (kind
  `user_lang`) keeps the slot's tag, override flag, legends and outputs before and after, so
  `undo` restores or empties the slot. `user_lang.define` and `user_lang.clear` are not
  on the allow-list.
- **An assistant never sees a macro's text**, which can hold a password:
  `assistant.macros` returns the label, the size and whether the slot is empty.
  `set_macro` replaces a macro that is not empty only with `replace: true`. To undo a
  macro change, the log stores the old text in the config folder; no tool returns it.
- **A macro from an assistant has no line break and no tab.** A line break types
  Enter, so text that steers the model (a web page, a README) could put a command
  plus Enter on a key, and one key press in a terminal would run it. Without it the
  macro only types the text, and the user presses Enter after seeing it. The user
  adds line breaks in the macro editor.
- **Tray → Maintenance → "Made by AI assistants" lists each macro an assistant wrote**
  that still holds what it wrote, with the text it types, the keys that play it
  (`QK_MACRO_<n>`), and Remove (empties the macro). The text comes from
  `assistant.macro.review`, which is not on the MCP allow-list.
- **Lighting is not logged**: `set_lighting` returns the previous values, and the
  keyboard's own lighting keys change it as well.
- `draw_key` on a keycode that no layer-0 key sends says which other layer has it.
- A tutorial script can name a key as `L:1.1`, as the tools do, besides `[row, col]`.

### Not built yet

- **A firmware query for a key's legend.** `get_legends` and `find_character` (see
  *Settings and legends* below) read the language table the host ships, which can be
  older than the keyboard's firmware. A firmware query (a cmd 35-style read of one key's
  legend) would always match the keyboard, and needs a protocol increase.
- **"Which key did I just press?"** cmd 49 (protocol 35) reports a press only for keys,
  keycodes or layers the host armed, at most 4 conditions, during a tutorial session.
  Asking for any key needs a firmware change: a new condition kind "any key" that
  reports the row and column of the first press, only inside a session the user sees
  (the status display says "Press the key"). A key-press stream outside a visible
  session is not planned: it would be a key logger.
- **A notification when an assistant writes a macro or puts `QK_MACRO_<n>` on a key**
  ("An AI assistant set F13 to type a macro"). Planned as a host event of the
  notification area (version 4, [`notification-area-plan.md`](notification-area-plan.md)).

### Decided (2026-12-01, maintainer)

- Both the ring and tutorials are offered.
- Keys, combos and macros changed through the MCP server are logged for undo (100
  changes); lighting is not.
- An exact reversal of the newest group removes it from the log; the user can forget
  groups in the tray dialog and with polyctl, an assistant cannot (2026-12-02).
- An assistant sees macro labels only, and may write any macro; replacing one that is
  not empty needs `replace: true`.
- No line break or tab in a macro from an assistant; the tray dialog shows the text of
  the assistant's macros. The allow-list stays: no 1:1 copy of `polyctl`.
- A separate folder, not an id prefix, keeps shipped and user tutorials safe.
- 64 KB per script and 50 scripts.

## Settings and legends

Built 2026-12-11. No new control method: the tools use getters and setters the tray
and `polyctl` already had.

| Tool | Reads or sets | Notes |
|---|---|---|
| `get_settings` | language, brightness, idle style and timeout, glyph script, legend size and placement, tap terms and Auto Shift, host OS, Unicode mode | A getter the keyboard refuses (older firmware) reads null. |
| `set_idle_timeout` | the idle timeout, one of the 6 presets in seconds | Returns the previous value. |
| `set_legend_size` | small, medium or large | |
| `set_legend_placement` | centre or top_left (glyph scripts) | |
| `set_tap_terms` | tapping term, Flow Tap term, Auto Shift and its timeout | Sends only what is given. Changes how typing behaves, so the result has the previous values. Not in the undo log, like the other settings. |
| `get_legends` | what each base-layer language key shows: normal, Shift, AltGr | |
| `find_character` | which key and modifier types each character of a text (at most 32) | |

- **Brightness has no firmware query.** `status.get` reports the last level the host
  sent and whether it was a daylight value (`brightness`); the level is null until the
  host sends one, and after the host leaves daylight mode, because the keyboard then
  uses the manual level it stored.
- **The host OS and the Unicode mode are read only.** The host sets both on its own
  (the active window's OS, the detected input method); a value set by an assistant
  would be overwritten at the next push. `status.get` reports the host's last pushes
  (`host_os`, `unicode_mode`).
- **The legends come from the language table the host ships**
  (`res/preview/lang_lut.json`, read by `services/lang_legends.py` with the firmware's
  en-US fallbacks). A filled user language slot whose code is the language takes
  priority, as on the keyboard. `tests/services/lang_legends_test.py` compares the
  reader with `tools/oled_preview.py` over every language and key. The table can be
  older than the keyboard's firmware; the result names its firmware version.
- **Base layer, tap keycodes.** A mod-tap or layer-tap key (`MT(MOD_LCTL, KC_A)`,
  `LT(1, KC_A)`) is matched by the key it types when tapped; the result names the
  keycode on the key. A key with a modifier held (`LSFT(KC_A)`) is not matched.
- **A letter with combining marks is one character.** `find_character` groups them and
  compares in NFC form, so a user-slot legend of "e" + U+0301 is found for "é".

## Screen effects

Built 2026-12-11. Firmware protocol 42 (cmd 52, `docs/features/screen-effects.md` in
qmk_firmware).

| Tool | Control method | Notes |
|---|---|---|
| `screen_effect(effect, seconds=60, spec)` | `screen.fx` | `effect` is a preset (snow, rain, stars, bubbles, confetti, fireworks, blizzard), `custom` with a `spec`, or `off`. `seconds` is 1 to 300. |

- **The keyboard runs a generic particle engine; it knows no effect by name.** A spec
  gives up to 4 sprites of up to 8 x 8 px (strings of `#` and `.`), up to 48 particles
  per half, the speed in px per frame, a random extra speed, a sideways wobble, gravity,
  where particles enter (an edge; anywhere with a life for twinkling; or a burst, where
  all particles fly out from one point in random directions, for fireworks), the frame
  time (100 to 1000 ms), a halo, scaled sprites (`scale`: 2 or 4 for all, or one value per sprite; `smooth`
  for EPX), and a
  per-key mode: every particle on every key at a
  different place, wrapping inside the key, for a snowstorm (`blizzard`). `polyhost/services/screen_fx.py` checks a spec against
  the firmware's limits and encodes it; the presets are specs in the same file.
- **One report starts it.** The host sends the request once, and each half animates on
  its own and stops by itself after `seconds`.
- **The keys keep working.** Each keycap shows its legend with the particles drawn over
  it. The effect pauses while the idle style, a tutorial, the firmware prompt or a
  `ring_key` ripple draws the keycaps. The RGB lighting does not change.
- **Split72 only.** A split42 refuses a start; `off` is always accepted.
- `polyctl fx snow --for 60`, `polyctl fx custom --spec FILE.json`, `polyctl fx off` and
  `polyctl fx list` do the same from a shell.

## Version 4: notifications (concept)

An assistant can say what it learned ("the tests failed") only by calling a tool,
and the agent keys cannot know that from hooks. Version 4 adds `notify`,
`clear_notification`, `list_notifications` and `report_state` (the MCP shim for
agents without hooks), on a notification area that the agent keys, the MCP server,
`polyctl notify` and the host's own events share. The plan, with how the agent
keys, the MCP server and drawn keys work together, is
[`notification-area-plan.md`](notification-area-plan.md).

## Version 5: scene layer, sequences and triggers (concept)

Three requests showed what the tools cannot do today: "after 60 minutes, blank the
keys, write STAND UP on the middle row, blink it 3 times, then restore", "when a
task is done, ring space and write DONE on it; a long press focuses the task's
window", and "at 12:00, scroll LUNCH BREAK across the first row". Each step is a
tool call, so a model turn of a few seconds, and each new image is an upload of
about 73 ms per report plus about 1 s per mapping report. A blink or a scroll cannot
be built from those calls. The MCP server also has no timer.

The answer is primitives that compose, not a banner effect: the next person may
want something else. The keyboard draws, the host runs the steps without the model,
and triggers start them.

### Keyboard (protocol 41, no new command: see "Wire format" below)

- **Scene layer.** A temporary top layer per physical key, drawn over the legend
  and over app overlays. It never changes a keycode. A key in the scene shows one
  of: a character drawn with the keyboard's own fonts (no image upload), a pool
  image, blank, or nothing (what is underneath shows). One report sets many keys.
  "Clear scene" brings every key back, so no caller has to remember the state
  before. The 2b per-key image table (#493) is close to this and may be extended.
- **Key hold event.** The host arms up to 4 keys for "tap" or "held at least n ms".
  The keyboard reports only those keys, and only while the scene shows something
  on them, as the cmd 49 tutorial conditions do. It cannot record typing.
- **Ring:** cmd 47, as today.
- **A tutorial takes priority** over the scene on every key it uses (maintainer,
  2026-12-01).

### Host (no model per step)

- **Sequence.** Steps the host runs by itself: set scene keys, clear the scene,
  ring, stop the ring, wait n ms, repeat n times. A blink is show, wait, hide, wait,
  repeated. A scroll is frames with waits; a frame is one short report of character
  codes. The tutorial runner already steps through scripts with waits and may be
  reused.
- **Trigger.** Starts a sequence: at a time of day, after a delay, when a registry
  agent becomes `done`, or on an armed key event. Triggers are stored as files and
  **survive a host restart** (maintainer, 2026-12-01). A delay is stored as the time
  it ends.
- **Actions** a sequence can take besides drawing: focus the window of a registry
  agent (the agent keys do this already) and dismiss. No action runs a command.
- **The assistant's routines** (a trigger with its sequence) are listed in Tray →
  Maintenance → "Made by AI assistants" with their trigger and Remove, as tutorials
  are, because they run later without the assistant.

### The three requests as compositions

- **Stand up.** Trigger: after 60 minutes. Sequence: blank all keys; STAND UP on the
  middle row; repeat 3 times: hide 400 ms, show 400 ms; clear the scene.
- **Done.** Trigger: agent X becomes `done`. Sequence: ring space and show DONE on
  it; arm space for "held 600 ms"; after 5 s stop the ring. A second trigger, space
  held: focus agent X, stop the ring, clear the scene.
- **Lunch.** Trigger: 12:00. Sequence: frames that move LUNCH BREAK across the
  first row, 150 ms apart, then clear the scene.

### Limits (maintainer, 2026-12-01)

- At most 20 routines per assistant, counted like the 50 assistant tutorials.
- One run of a sequence ends at the latest 10 minutes after it starts.
- The shortest wait between two frames is 50 ms, so the keyboard is not flooded.

### Wire format: no new command (protocol 41)

Both keyboard parts use value ranges that existing commands leave unused (checked
in the firmware of #493, 2026-12-01). An older keyboard ignores or refuses them, so
nothing is misread; the host still sends them only to protocol 41 or newer.

**Scene entries ride in cmd 33.** In a cmd 33 report, `from` 0..1439 is a keycode
position, 1440..1455 names nothing (the host pads with 1440), and 1456..1535 is a
physical key (v40). `map_codec_from_index()` returns no index for every other
value, so the pair is skipped. A `to` of 1200 or more is dropped too, after the
no-legend split.

- `from` 1536 + `row * MATRIX_COLS + col` (1536..1615) is the scene entry of that
  key.
- Its `to`: 0..599 a pool slot; 1200 blank; 1201 clear this key; 4096 + a Unicode
  codepoint for U+0000..U+EFFF, drawn with the keyboard's fonts. 600..1199 and
  1202..4095 stay reserved.
- `from` 1441 with `to` 1201 clears the whole scene.
- A character needs a value width of 16 bits (bits 0..4 of byte 2, 8..16 allowed).
  A report then holds 15 pairs: a whole row of letters in one report.

**Storage.** The scene is its own table of 80 entries, not part of
`display_to_pool[]`. `MAPPING_RESET` (`reset_display_to_pool()`) resets the whole
`display_to_pool[]`, the v40 key range included, on every app switch with the
reset flag. A scene stored there would vanish on the next app switch.

**Pool slots.** The host reuses pool slots for the next app's images. A scene that
shows a pool image needs slots the host keeps out of that reuse. Characters and
blank need no slot.

**Drawing.** `update_displays()` draws the scene last, after the app image, the v40
key image and the built-in hints, where the focus ripple is drawn today. Characters
go through `kdisp_write_gfx_text_cy()`, which takes codepoints and falls back
through every font. A key hidden by the host tutorial spotlight
(`host_tutorial_key_hidden()`) and every key during the first-run tutorial
(`tutorial_active()`) skip the scene: a tutorial takes priority.

**The other half.** The master forwards cmd 33 chunks over the bridge as today. The
repair pass packs at 11 bits (`OVERLAY_MAP_REPAIR_WIDTH`) and walks only
`display_to_pool[]`; a character value needs 16 bits, so the scene needs its own
repair pass.

**The hold event rides in cmd 49 ARM.** A condition is three bytes `{kind, a, b}`;
kinds 1..3 exist (key, layer, keycode), at most 4 conditions. `host_tut_parse_arm()`
refuses an unknown kind, so an older keyboard NACKs the new kinds.

- Kinds 16..31: the key at row `a`, col `b` is held at least `(kind - 15) * 100` ms,
  so 100..1600 ms.
- The master refuses these kinds on a key without a scene entry. The rule that only
  a key showing something reports is enforced in the firmware, not only in the
  host.
- The host learns of a match by POLL (`[5]` matched bits), as the tutorial runner
  does. The firmware sends no unsolicited reports. The session ends after 10 s
  without a cmd 49 report (`HOST_TUT_WATCHDOG_MS`), so the sequence runner polls
  while a key is armed.
- cmd 49 has one owner at a time. A tutorial start replaces the routine's
  conditions: a tutorial takes priority.

**The scene also shows while the app overlays are turned off** (maintainer,
2026-12-01): a reminder must show whatever the overlay setting is. The scene is
drawn outside the `display_overlays` branch of `update_displays()`.

## Not planned: live values on keys

Keysible shows live data on keys (CPU temperature, stock prices, song lyrics). On
PolyKybd that means the host uploads a new image for a key every few seconds. One
72×40 image is about 30 bytes compressed and one HID report, so a few keys at
about 1 update per second would fit. It is left out of this plan because the
overlay send path, the 600-image pool (`OVERLAY_POOL_CAPACITY`) and the MRU claim
pass are built for whole-app switches, not for single keys that change all the
time. It needs its own plan, with a measurement on hardware.

## Process and transport

- **Started by the AI client over stdio**, the usual way for a local MCP server:
  `polyctl mcp`, or `python -m polyhost.mcp`, by its absolute path, which
  `polyctl mcp --setup` prints (see "Using it"). The server opens no port.
- **It needs a running host** (daemon or tray). Without one, every tool returns
  "PolyKybdHost is not running", and the server still starts, so the client shows
  the tools.
- **`polyctl` stays stdlib-only.** The server lives in its own module, and
  `polyctl mcp` imports it only when called.

## Security

- **The trust boundary does not move.** The server uses the local authkey, so it
  can do only what `polyctl` can do for the same user, and less, because of the
  allow-list.
- **The new risk is prompt injection.** Text the assistant read elsewhere (a web
  page, a file, an issue) can make it call a tool the user did not ask for. The
  allow-list keeps the worst case small: a changed language, brightness or key,
  all reversible. No tool reaches the firmware, the flash or a network setting.
- **Results are an allow-list too**, built field by field like the telemetry
  payload (`build_payload()`), never by passing a status dict through. Window
  titles, URLs, agent session titles and file paths are never returned.
  `status.get` has none of them today, and the field list keeps it that way when it
  grows.
- **Recorded in `polykybd-ctnd/docs/SECURITY_AUDIT.md` as HOST-9.**

## Tests

- **A frozen allow-list test**: the set of tools and the control methods they reach,
  compared with a fixed list, so adding a method to the server fails until the test
  is changed on purpose (the same pattern as the frozen `PAYLOAD_KEYS` test in
  `tests/services/telemetry_test.py`).
- **A test per excluded method**: calling it through the server is refused.
- **Tool tests against the mock keyboard** (`dev_mock_primary`) through a real
  `ControlServer`, as `tests/server/control_server_test.py` does. Each tool's
  control methods are recorded and must be a subset of its allow-list entry.
- **A result-field test**: no tool result has a key outside its field list.
- **A key-identification test**: the frozen table has 74 different names, every
  `row,col` of the KLE file exactly once, and the same set of names on both halves;
  every alias resolves to the same key as its canonical name, and an alias of an
  empty place is an error; a `base` reference to a keycode that is on two keys returns an error, not one of
  them.
- **One run with a real MCP client** before merging, per the repo rule to run the
  real entry point once.

## Open questions

Decided on 2026-11-27 by the maintainer: the server is a stdlib implementation
(`polyhost/mcp/server.py`: `initialize`, `ping`, `tools/list`, `tools/call`, protocol
versions 2024-11-05 to 2025-11-25), not the `mcp` SDK, which would add pydantic,
anyio, httpx and starlette to every install. `set_key` is in version 1. A host
setting turns the server off, and it is off by default (`mcp_enabled`, see above).

1. **Which clients to document.** Decided 2026-12-11: every client the agent hooks
   support, plus Claude Desktop and Cursor (*Registering the server with a client*).
2. **The name of a user overlay that equals a shipped one.** The resolver order
   above uses the user's file; a warning in the log may be enough.
3. **The names for the split42.** Its boards give the same scheme; it needs its
   own KLE file and its own frozen table before the key tools support it.
4. **The legend a key shows in the current language.** Answered from the shipped
   language table since 2026-12-11 (*Settings and legends*). Only a firmware query
   would follow a firmware newer than that table.
