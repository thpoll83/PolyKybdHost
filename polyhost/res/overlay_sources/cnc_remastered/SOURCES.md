# Command & Conquer Remastered Collection overlay: sources

`scripts/generate_app_overlays.py` renders `cnc_remastered.yaml`; `fetch_icons.py`
rebuilds `icons/` (it calls `wz_units.py` for the control groups).

| Set | Loads for |
|---|---|
| `cnc_remastered_template` (1 file) | The Steam release (app 1213210): `ClientG.exe` on Windows, `steam_app_1213210` under Proton |

The app names were not checked on an install. Steam starts the launcher,
`ClientLauncherG.exe`; it starts `ClientG.exe`, the game window the overlay
matches. `steam_app_1213210` is the window class Proton gives every Steam game,
as for Age of Empires II (`steam_app_813780`).

## Shortcut reference

The keys are the game's own defaults, read from
`DATA\XML\INPUTTRANSLATORCONFIGURATIONS.XML` in `Data\CONFIG.MEG` of the
Steam release (read 2026-11-15). Its `KeyConfigurationTable PLAYER_COMMANDS`
lists the commands the key-binding editor offers; the input contexts give each
one's default key. Every binding names that command (`command:`), for a later
reader of the player's own bindings. Tiberian Dawn and Red Alert share the
keys; Q and Alt+F work in Red Alert only. A screenshot of the in-game editor
(2026-11-15) shows the same keys.

Alt+Enter (full screen) is not in the table: the window handles it, not a game
command. It is kept from defkey.com's list.

## Left out

- Mouse shortcuts (Ctrl+click force attack, Alt+click force move, Ctrl+Alt+click
  guard a target): they have no key.
- Letters whose action depends on the selection or the game: the build keys
  of each sidebar tab (`COMMAND_TD_GDI_BUILD_*`, D, P, M ...).
- Shift held (add or remove 5 units in the build queue) and the arrow keys
  (camera scroll): modifier keys and keys that keep their legends.
- The four empty mod command slots (`GAME_COMMAND_CNC_MOD_COMMAND_1` to 4).

## Placement

The firmware draws the legend first, clears 3 px around the overlay's ink, and
then draws the overlay (`copy_overlay_to_buffer()` in the firmware's
`poly_keymap.c`).

| Keys | Area |
|---|---|
| Letters, Space | 40×40 at the right edge |
| Tab | 36×40 at the right edge |
| F1 to F8, Alt+Enter | 30×40 at the right edge |
| Digits (control groups) | 48×40 drawn 1:1, 5 px from the right edge (`margin: 5`) |
| ESC | the whole 72×40 cell, without the legend |

On a digit key the firmware draws the Shift symbol (`!`, `@`, `#` ...) in the
top middle. `wz_units.py` puts each unit at the top of its area, so the unit
covers most of that symbol; parts of `@`, `&` and `)` stay visible on 2, 7
and 0. The Ctrl plus for "create group" is in the lower-right corner. On the
bookmark keys the plus is in the upper-right corner, clear of the bookmark's
notch.

ESC shows COMMAND / & / CONQUER, set in Black Ops One and laid out like the
game's title: the second M and the Q are 10 px against 8 px, centred on the
other letters, and a 1 px rule runs on each side of the `&`. The game's own
logo is not used. ESC is drawn without its legend (`program_icon_legend:
false`), which needs firmware with protocol v25. Older firmware draws the mark
over the legend with the 3 px clearance.

## Units (control groups)

The units are 3D models from [Warzone 2100](https://github.com/Warzone2100/warzone2100),
GPL-2.0-or-later (its `COPYING.README`), with textures from
[Warzone2100/data-texpages](https://github.com/Warzone2100/data-texpages)
(same licence). The weapon texture `page-17-droid-weapons.png` is CC BY-SA 3.0
(listed in that repository's `COPYING.NONGPL`) and is not used: the turrets are
drawn in flat grey (`wz_units.NONGPL_TEXTURES`). `wz_units.py` fetches them from pinned commits (`WZ_SHA`,
`TEX_SHA`), assembles body, propulsion and weapon as the game does, renders
them with an orthographic camera and a top-front light, and Floyd-Steinberg
dithers the result with a lit 1 px outline.

| Key | Unit | Camera (yaw, pitch) |
|---|---|---|
| 1 | 12 scavenger soldiers (`exbloke`) | 60°, 20° |
| 2 | scavenger trike (`extrike`) | 120°, 25° |
| 3 | pulse laser, medium tracks | 60°, 10° |
| 4 | machine gun, half-tracks | 60°, 25° |
| 5 | heavy cannon, heavy tracks | 60°, 25° |
| 6 | sensor, wheels | 120°, 25° |
| 7 | rail gun, heavy tracks | 20°, 20° |
| 8 | howitzer, heavy tracks | 240°, 20° |
| 9 | rocket array, medium tracks | 120°, 25° |
| 0 | scavenger helicopter (`scavchop`) with the medium rotor | 70°, 65° |

`groupnew<N>.png` adds a 13 px plus with 3 px of black cleared around it.

## Key icons

`fetch_icons.py` renders each SVG at 256 px, then gives it a raised-plate
shading and the same dither and outline as the units, at its exact key area.
A Font Awesome icon named `<name>` below is
`https://cdn.jsdelivr.net/npm/@fortawesome/fontawesome-free@6.5.2/svgs/solid/<name>.svg`;
a Material Design Icons one is
`https://raw.githubusercontent.com/Templarian/MaterialDesign/2424e748e0cc63ab7b9c095a099b9fe239b737c0/svg/<name>.svg`
(the `SOURCES` table in `fetch_icons.py`).

| File | Icon | Source and licence |
|---|---|---|
| `tabstructures.png` | factory | [Material Design Icons](https://pictogrammers.com/library/mdi/), Apache-2.0 |
| `tabinfantry.png` | [barracks](https://game-icons.net/1x1/delapouite/barracks.html), mirrored | game-icons.net, Delapouite, CC BY 3.0 |
| `tabvehicles.png` | [battle-tank](https://game-icons.net/1x1/lorc/battle-tank.html) | game-icons.net, Lorc, CC BY 3.0 |
| `tabsuper.png` | [mushroom-cloud](https://game-icons.net/1x1/lorc/mushroom-cloud.html) | game-icons.net, Lorc, CC BY 3.0 |
| `stop.png` | hand | Font Awesome Free 6.5.2, CC BY 4.0 |
| `scatter.png` | arrows-up-down-left-right | Font Awesome Free 6.5.2, CC BY 4.0 |
| `guard.png` | shield-halved | Font Awesome Free 6.5.2, CC BY 4.0 |
| `queuedmove.png` | route | Font Awesome Free 6.5.2, CC BY 4.0 |
| `selectscreen.png` | crosshairs | Font Awesome Free 6.5.2, CC BY 4.0 |
| `selectall.png` | earth-americas | Font Awesome Free 6.5.2, CC BY 4.0 |
| `conyard.png` | helmet-safety | Font Awesome Free 6.5.2, CC BY 4.0 |
| `lastevent.png` | satellite-dish | Font Awesome Free 6.5.2, CC BY 4.0 |
| `bookmark*.png` | bookmark | Font Awesome Free 6.5.2, CC BY 4.0 |
| `graphics.png` | gem | Font Awesome Free 6.5.2, CC BY 4.0 |
| `fullscreen.png` | expand | Font Awesome Free 6.5.2, CC BY 4.0 |
| `sidebar.png`, `repair.png`, `sell.png`, `beacon.png` | table-columns, wrench, dollar-sign, location-dot | Font Awesome Free 6.5.2, CC BY 4.0 |
| `sidebarup.png`, `sidebardown.png` | angles-up, angles-down | Font Awesome Free 6.5.2, CC BY 4.0 |
| `quicksave.png`, `quickload.png` | floppy-disk, folder-open | Font Awesome Free 6.5.2, CC BY 4.0 |
| `nextunit.png`, `prevunit.png`, `musicnext.png`, `musicprev.png` | forward-step, backward-step, forward, backward | Font Awesome Free 6.5.2, CC BY 4.0 |
| `toselection.png`, `zoomin.png`, `zoomout.png` | video, magnifying-glass-plus, magnifying-glass-minus | Font Awesome Free 6.5.2, CC BY 4.0 |
| `deploy.png`, `formation.png` | box-open, object-group | Font Awesome Free 6.5.2, CC BY 4.0 |
| `teamchat.png`, `allchat.png` | comments, bullhorn | Font Awesome Free 6.5.2, CC BY 4.0 |
| `chatteam*.png`, `chatall*.png` | comment, message, with the digit 1 to 4 | Font Awesome Free 6.5.2, CC BY 4.0 |
| `groupadd*.png` | the group's unit with a ring mark (`dither.with_mark`) | as the unit |

`bookmark<N>.png` cuts the digit out of the bookmark in DejaVu Sans Bold
(Bitstream Vera licence), 11 px high, with a lit 1 px rim. `bookmarkset<N>.png`
adds the plus.

## Fonts

| Font | Used for | Licence |
|---|---|---|
| [Black Ops One](https://github.com/google/fonts/tree/main/ofl/blackopsone) | the ESC mark | SIL OFL 1.1 |
| DejaVu Sans Bold, the copy bundled with matplotlib v3.9.2 (pinned commit) | the bookmark and chat digits | Bitstream Vera |

## Art from the user's game files

When the classic Tiberian Dawn files are on the machine, the host draws 31 keys
of this overlay from the game's own sprites instead. The shipped file above
stays the fallback and is the only C&C art in the repository. EA's sprites are
never shipped: the host reads them from the user's install, writes the patched
copy to the user's cache directory, and sends it only to the keyboard.

The mapping entry opts in with `game_assets: cnc_remastered/cnc_remastered.yaml`.
The `game_assets:` block at the end of `cnc_remastered.yaml` names the reader
(`westwood_td`) and says what each key shows, per faction where they differ.
Nothing is read until the overlay is first sent.

| Keys | From the game |
|---|---|
| 1 to 0, Ctrl+1 to Ctrl+0, Shift+1 to Shift+0 | map sprites of the chosen faction, with the same plus or ring |
| W, E, R, H, Tab | building sprites |
| S, X, G, A, Q, T | mouse cursors (only when `CCLOCAL.MIX` is present) |

The reader looks for `CONQUER.MIX` and `TEMPERAT.MIX` (any case) in this order:

1. the folder in the `game_cnc_data_dir` setting, when set;
2. `Data/CNCDATA/TIBERIAN_DAWN/` under the folder of the running game's
   executable (under Proton: the game's working folder);
3. the same path under each Steam library and the EA app folder;
4. `Content/cnc/` in OpenRA's support folder (`../openra/SOURCES.md`).

The Remastered path was not checked on an install. The 1995 freeware release
has the same files; point the setting at its folder.

| Setting | Default | Meaning |
|---|---|---|
| `game_assets_enabled` | `true` | `false` always sends the shipped file |
| `game_cnc_data_dir` | empty | a folder with the MIX files; empty searches as above |
| `game_cnc_faction` | `gdi` | `gdi` or `nod`, for this overlay and OpenRA's Tiberian Dawn overlay |

The last two are the reader's own settings (`polyhost/services/game_assets/westwood_td/__init__.py`).
`polyctl settings set game_cnc_faction nod` switches the faction; the copy is
rebuilt on a background thread and the overlay is sent again. Copies are cached
by game file size and time, faction, shipped overlay, spec and `RENDER_VERSION`.

## The player's key bindings

The icons follow the player's own Tiberian Dawn key bindings
(`game_assets/cncr_keys.py`, named with `bindings: cncr` in the spec's
`game_assets:` block). This also works without the classic game files: then
the shipped overlay is remapped (`build.keys_only`).

The client saves the bindings in `Player_TD_settings_<n>.bin`. With Steam
Cloud on (Steam's default) the file is in
`<Steam>\userdata\<account>\1213210\remote\`, where a user found it. Without
the cloud it is said to be in `Documents\CnCRemastered`; that was not seen. The
newest file in either place is read.

The file is a 36-byte header that starts with `CH`, then one zlib stream. Each
binding the player changed is one block of four fields (an id byte, a length
byte, a 32-bit value): 0x73F64985, the modifiers (2 Ctrl, 4 Alt), the Windows
virtual-key code and the command number. A file with the default keys has no
block, so a command missing from the file keeps its default key. The Shift bit
was never seen: a binding with any other modifier bit is left out.

The numbers are the ones ClientG.exe registers for each command name.
`command_table.py` reads them from the exe and writes
`polyhost/services/game_assets/cncr_commands.json` (657
commands; the 50 `COMMAND_CNC_*` commands are 4096 to 4145). Only the names and
numbers are kept. Every `command:` in `cnc_remastered.yaml` is in the table.
Checked on a user's files (2026-11-15): the default file, and one with Classic
graphics on Alt+', Scatter on ' and Toggle sidebar on Ctrl+', which moves those
three icons from Space, X and Ctrl+S.

Red Alert writes `Player_RA_settings_<n>.bin`, probably in the same format. No
file was seen, so the Red Alert overlays keep the default keys. A key moved
between the primary and the `.combo` file (for example to Ctrl+Alt) keeps its
default (`build.remap`).
