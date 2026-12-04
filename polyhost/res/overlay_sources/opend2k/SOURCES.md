# OpenD2K overlay: sources

OpenD2K (<https://github.com/OpenD2K/opend2k>, GPL-3.0-or-later) is an
open-source rebuild of Westwood's Dune 2000 (1998) that plays the original
game data. `fetch_icons.py` rebuilds `icons/`, and
`scripts/generate_app_overlays.py opend2k.yaml` renders `opend2k_template.mods.png`.

## Program names

From the source at tag v0.0.4 (2026-11-29). Not checked on an install.

| Platform | Program | Reported as |
|---|---|---|
| Windows | `OpenD2K.exe` (`cmake/Desktop.cmake`), `d2k.exe` with a console | `opend2k`, `d2k` |
| Linux | `d2k` (`tools/release/package_linux.sh`) | `d2k` |
| macOS | `OpenD2K.app` (`CMakeLists.txt`, release builds) | `opend2k` |

Release builds title the window "OpenD2K" (`D2K_APP_NAME=OpenD2K`, used by
`SDL_CreateWindow` in `src/platform/app.cpp`); builds from source without that
option are titled and named "Dune 2000" and do not load this overlay.

## Shortcut reference

The keys are fixed in 0.0.4; the project's README plans rebinding for 0.0.5.

- `src/platform/keybindings.cpp`, `kBindings[]`: the orders, selection and 3D
  camera keys, with two schemes (Options → Controls, `controls=` in
  settings.ini). The overlay draws the "Original" scheme. Each of these
  bindings names its `KeyAction` as `command:`.
- `src/platform/session.cpp`: control groups (digit selects, a second press
  centres the view; Ctrl+digit assigns), Space or Pause (tactical pause), Tab
  (classic view, held), Enter (chat in a network game).
- `src/platform/app.cpp`: Alt+Enter (full screen).

| Key | Action | Notes |
|---|---|---|
| 1 … 0 | Select group | |
| Ctrl+1 … Ctrl+0 | Assign group | |
| S | Stop | |
| D | Deploy (MCV, Devastator, thumper, saboteur) | |
| A | Attack move | off in the Original preset |
| X | Scatter | |
| G | Guard | |
| R | Retreat | |
| T | Repair mode | |
| Y | Sell mode | |
| P | Make the selected building primary | Modern: Shift+P (P opens the in-game menu) |
| H | Centre on the base | |
| N | Select the next unit | |
| E | Select all units on screen | Modern: 2D view only |
| Home | Centre on the selection | Modern: 2D view only |
| `,` `.` | Turn the camera left, right | 3D view only |
| Page Up, Page Down | Tilt the camera up, down | 3D view only |
| End | Reset the camera | 3D view only |
| Space | Tactical pause | on in the Enhanced and 3D presets (`settings.cpp`) |
| Tab (hold) | Classic 1998 view | Enhanced and 3D graphics |
| Enter | Chat | network games |
| Alt+Enter | Full screen | macOS: Ctrl+Cmd+F |
| Esc | In-game menu | the program mark |

Left out: Ctrl+Shift+C (cheats, only when cheats are on), F9 (hot-seat
player switch), the "Modern" 3D keys Q, E and Home (`opend2k_keys.py`).

## Control scheme

`polyhost/services/game_assets/opend2k_keys.py` reads `controls=` from
OpenD2K's settings.ini (`opend2k.py` says where) and, for `modern`, moves
"make primary building" from P to Shift+P (`bindings: opend2k`).

## Art from the user's game files

The `game_assets:` block draws the control groups and the base key from the
user's own DATA.R16 with the `westwood_d2k` reader, as OpenRA's Dune 2000 set
does (`../openra/d2k_game_assets.yaml` has the same frame numbers). The reader
searches the data folder named by `dataDir=` in settings.ini, the running
game's folder, and every copy OpenD2K's installer unpacked under
`<settings folder>/GameData/<installer>/Dune 2000/data`. The palette is read
from `bin/PALETTE.BIN` of the data folder there.

## Icons

| File | Source | Author | Licence |
|---|---|---|---|
| `stop.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `hand` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `scatter.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `arrows-up-down-left-right` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `guard.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `shield-halved` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `selectall.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `earth-americas` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `conyard.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `helmet-safety` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `deploy.png` | `../openra/icons/`: Font Awesome Free 6.5.2 `circle-down` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `repair.png` | `../openra/icons/`: Font Awesome Free 6.5.2 `wrench` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `sell.png` | `../openra/icons/`: Font Awesome Free 6.5.2 `dollar-sign` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `toselection.png` | `../openra/icons/`: Font Awesome Free 6.5.2 `crosshairs` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `attackmove.png` | `../openra/icons/`: game-icons.net `lorc/crossed-swords`, <https://game-icons.net> | lorc | CC BY 3.0 |
| `teamchat.png` | `../openra/icons/`: game-icons.net `lorc/conversation`, <https://game-icons.net> | lorc | CC BY 3.0 |
| `group0.png` … `group9.png`, `groupnew0.png` … `groupnew9.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Warzone 2100 units (`../cnc_remastered/SOURCES.md`, *Units*), <https://github.com/Warzone2100/warzone2100> | Warzone 2100 Project | GPL-2.0-or-later |
| `program_d2k.png` | `../openra/icons/`: OpenRA `packaging/artwork/d2k_256x256.png` (commit cd20761), <https://github.com/OpenRA/OpenRA>, + text in Black Ops One, <https://fonts.google.com/specimen/Black+Ops+One> | OpenRA developers; James Grieshaber | GPL-3.0; SIL OFL 1.1 |
| `retreat.png` | Font Awesome Free 6.5.2 `person-running` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `primary.png` | Font Awesome Free 6.5.2 `star` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `nextunit.png` | Font Awesome Free 6.5.2 `forward-step` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `pause.png` | Font Awesome Free 6.5.2 `pause` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `classicview.png` | Font Awesome Free 6.5.2 `clock-rotate-left` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `fullscreen.png` | Font Awesome Free 6.5.2 `expand` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `turnleft.png`, `turnright.png` | Font Awesome Free 6.5.2 `rotate-left`, `rotate-right` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `tiltup.png`, `tiltdown.png` | Font Awesome Free 6.5.2 `angles-up`, `angles-down` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `resetcamera.png` | Font Awesome Free 6.5.2 `compass` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |

The Font Awesome icons are shaded and dithered like the C&C set
(`fetch_icons.py` `dither_icons`).
