# OpenKKND3D overlay: sources

OpenKKND3D (<https://github.com/playopenz/OpenKKND3D>) is a free 3D remake of
KKnD on the OpenZ engine (Unity). It needs KKnD Xtreme or KKnD 2 installed. Its
art is CC BY-NC-SA 4.0 (`docs/LICENSE-ASSETS.md`), so this set uses none of
it. `fetch_icons.py` rebuilds `icons/`, and `scripts/generate_app_overlays.py` renders `openkknd3d_template.mods.png`:

```
PYTHONPATH=. python polyhost/res/overlay_sources/openkknd3d/fetch_icons.py
python scripts/generate_app_overlays.py polyhost/res/overlay_sources/openkknd3d/openkknd3d.yaml
```

## Program names

From the README at version 1.0.41 (9 Dec 2026). Not checked on an install.

| Platform | Program | Reported as |
|---|---|---|
| Windows | `OpenKKND3D.exe` | `openkknd3d` |
| Linux | `OpenKKND3D.x86_64` | `openkknd3d.x86_64` |

`OpenKKND3D Launcher.exe` only installs updates and gets no overlay.

## Shortcut reference

`docs/CONTROLS.md` and `docs/CHANGELOG.md` (1.0.41: "F1 to F8 open the menus of
the right panel ... the help screen moved to F12. The keys can be changed in
the controls list."). The repository has no source code, so the overlay shows
the default keys and does not follow a player's changes.

| Key | Action |
|---|---|
| 1 … 0 | Select group |
| Ctrl+1 … Ctrl+0 | Save group |
| Ctrl+A | Whole army (no tankers) |
| W A S D, arrow keys | Scroll |
| F1 … F6 | Right panel menus: infantry, vehicles or beasts, buildings, towers, walls, research |
| F12 | Help screen |
| Space | Tactical pause |
| M | Ping a spot for your team mate |
| R, Shift+R | Turn the building while placing, turn it back. R with vehicles or beasts selected sends them to the Repair Bay (CHANGELOG, Repair Bay entry) |
| Ctrl, held | Force fire: Ctrl + click fires at a unit, a bridge, any map object or the ground |
| `-`, `=` | Game speed slower, faster |
| Alt+Enter | Full screen or window |
| Esc | Pause menu: the program mark |

F1 to F6 follow the order of the category icons in CONTROLS.md ("infantry,
vehicles or beasts, buildings, towers, walls, research"). The panel has six
categories, so F7 and F8 are not drawn. Not checked in the game.

## Icons

| File | Source | Author | Licence |
|---|---|---|---|
| `group*.png`, `groupnew*.png` | copied from `../openra/icons/` | see `../openra/SOURCES.md` |  |
| `selectall.png` | Font Awesome Free 6.5.2 `earth-americas` | Fonticons, Inc. | CC BY 4.0 |
| `beacon.png` | Font Awesome Free 6.5.2 `location-dot` | Fonticons, Inc. | CC BY 4.0 |
| `tabinfantry.png` | Font Awesome Free 6.5.2 `person-military-rifle` | Fonticons, Inc. | CC BY 4.0 |
| `tabvehicles.png` | game-icons.net `lorc/battle-tank` | Lorc | CC BY 3.0 |
| `tabstructures.png` | Material Design Icons `factory`, <https://pictogrammers.com/library/mdi/> | Pictogrammers | Apache-2.0 |
| `tabdefense.png` | game-icons.net `delapouite/watchtower` | Delapouite | CC BY 3.0 |
| `walls.png` | game-icons.net `delapouite/stone-wall` | Delapouite | CC BY 3.0 |
| `tabupgrade.png` | game-icons.net `delapouite/upgrade` | Delapouite | CC BY 3.0 |
| `up.png`, `down.png`, `left.png`, `right.png` | Font Awesome Free 6.5.2 `arrow-up`, `arrow-down`, `arrow-left`, `arrow-right` | Fonticons, Inc. | CC BY 4.0 |
| `help.png` | Font Awesome Free 6.5.2 `circle-question` | Fonticons, Inc. | CC BY 4.0 |
| `slower.png`, `faster.png` | Font Awesome Free 6.5.2 `backward`, `forward` | Fonticons, Inc. | CC BY 4.0 |
| `pause.png` | Font Awesome Free 6.5.2 `pause`, <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `rotate.png`, `rotateback.png` | Font Awesome Free 6.5.2 `rotate-right`, `rotate-left` | Fonticons, Inc. | CC BY 4.0 |
| `fullscreen.png` | Font Awesome Free 6.5.2 `expand` | Fonticons, Inc. | CC BY 4.0 |
| `forceattack.png` | Font Awesome Free 6.5.2 `crosshairs` | Fonticons, Inc. | CC BY 4.0 |
| `program.png` | OPEN over KKND3D in Black Ops One, <https://fonts.google.com/specimen/Black+Ops+One> | James Grieshaber | SIL OFL 1.1 |

Each Font Awesome icon is at `https://fontawesome.com/icons/<name>?s=solid`
(for example <https://fontawesome.com/icons/pause?s=solid>), and each
game-icons.net icon at `https://game-icons.net/1x1/<author>/<name>.html`.

Every icon but the group icons and the ESC mark is drawn solid in the square
frame of the KKnD 2 set (`../kknd2/fetch_icons.py` `framed`). The icons that
set also has use its spec (`SHARED` in `fetch_icons.py`).
