# KKnD 2: Krossfire overlay: sources

KKnD 2: Krossfire (Beam Software, 1998) is a real-time strategy game. No art
from the game is used. `fetch_icons.py` rebuilds `icons/`, and
`scripts/generate_app_overlays.py` renders `kknd2_template.mods.png`:

```
PYTHONPATH=. python polyhost/res/overlay_sources/kknd2/fetch_icons.py
python scripts/generate_app_overlays.py polyhost/res/overlay_sources/kknd2/kknd2.yaml
```

## Program names

| Build | Program | Reported as |
|---|---|---|
| GOG | `KKND2.exe` (Lutris installer for the GOG build) | `kknd2` |

The Steam build (2020) is not checked.

## Shortcut reference

The manual, Appendix A "Commands & shortcuts (in full)" (GOG and archive.org
copies of the 1998 manual). The game has no key settings.

| Key | Action |
|---|---|
| 1 … 0 | Select group |
| Ctrl+1 … Ctrl+0 | Save group |
| Alt+1 … Alt+0 | Select group and centre the view |
| `,` / `.` | Next group / previous group |
| Alt+`.` | Next group, centre the view |
| Backspace | Last selected group |
| S | Stand ground |
| D | Disperse |
| F | Fight |
| G | Guard (cursor on the target) |
| Space | Cancel order |
| L / U | Transport: pick up here / set down here |
| `/` | Unit information |
| Alt (hold, click) | Force attack |
| Shift (hold, click) | Waypoints |
| Ctrl (hold, click) | Move while attacking |
| I, V, P, W, T, C | Infantry, vehicle, aircraft, walls, towers, constructibles menu |
| A | Alliances |
| M | Multiplayer message |
| R | Recycle |
| Tab | Open or close the minimap |
| `` ` `` (the manual writes `~`) | Minimap top or bottom left |
| Arrow keys | Scroll |
| Home | Centre on the main building |
| F5 … F8 | Go to bookmark 1 … 4 |
| Ctrl+F5 … Ctrl+F8 | Set bookmark 1 … 4 |
| F1, F2, F3, F4 | Help, briefing, load game, save game (in the Esc menu) |
| `-`, `=` | Game speed slower, faster |
| Alt+Enter | Full screen or window |
| Esc | In-game menu: the program mark |

T is also "auto assign tanker" with an idle tanker selected. The key shows the
towers menu. Ctrl+drag select (smart select off) is a mouse action and is not
drawn.

## Icons

| File | Source | Author | Licence |
|---|---|---|---|
| `group*.png`, `groupnew*.png`, `groupjump*.png` | copied from `../openra/icons/` | see `../openra/SOURCES.md` | |
| `fight.png` | game-icons.net `lorc/crossed-swords`, <https://game-icons.net> | Lorc | CC BY 3.0 |
| `walls.png` | game-icons.net `delapouite/stone-wall`, <https://game-icons.net/1x1/delapouite/stone-wall.html> | Delapouite | CC BY 3.0 |
| `tabvehicles.png` | game-icons.net `lorc/battle-tank` | Lorc | CC BY 3.0 |
| `tabdefense.png` | game-icons.net `delapouite/watchtower` | Delapouite | CC BY 3.0 |
| `allchat.png` | game-icons.net `delapouite/megaphone` | Delapouite | CC BY 3.0 |
| `tabinfantry.png`, `tabaircraft.png` | Font Awesome Free 6.5.2 `person-military-rifle`, `plane` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `stop.png`, `scatter.png`, `guard.png`, `hold.png` | Font Awesome Free 6.5.2 `hand`, `arrows-up-down-left-right`, `shield-halved`, `anchor` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `conyard.png`, `sell.png` | Font Awesome Free 6.5.2 `building`, `recycle` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `up.png`, `down.png`, `left.png`, `right.png` | Font Awesome Free 6.5.2 `arrow-up`, `arrow-down`, `arrow-left`, `arrow-right` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `help.png`, `slower.png`, `faster.png` | Font Awesome Free 6.5.2 `circle-question`, `backward`, `forward` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `load.png`, `unload.png` | Font Awesome Free 6.5.2 `arrow-right-to-bracket`, `arrow-right-from-bracket` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `unitinfo.png` | Font Awesome Free 6.5.2 `circle-info` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `nextgroup.png`, `prevgroup.png`, `nextgroupjump.png` | Font Awesome Free 6.5.2 `forward-step`, `backward-step`, `forward-fast` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `lastgroup.png` | Font Awesome Free 6.5.2 `clock-rotate-left` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `constructibles.png` | Font Awesome Free 6.5.2 `screwdriver-wrench` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `alliances.png` | Font Awesome Free 6.5.2 `handshake` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `minimap.png`, `minimapcorner.png` | Font Awesome Free 6.5.2 `satellite-dish`, `up-down` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `briefing.png`, `loadgame.png`, `savegame.png` | Font Awesome Free 6.5.2 `scroll`, `folder-open`, `floppy-disk` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `fullscreen.png` | Font Awesome Free 6.5.2 `expand` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `forceattack.png` | Font Awesome Free 6.5.2 `crosshairs` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `waypoints.png` | Font Awesome Free 6.5.2 `route` (solid), in a 34 px wide frame for the Shift key | Fonticons, Inc. | CC BY 4.0 |
| `alertmove.png` | Font Awesome Free 6.5.2 `person-rifle` (solid), in a 34 px wide frame for the Ctrl key | Fonticons, Inc. | CC BY 4.0 |
| `bookmark1.png` … `bookmark4.png`, `bookmarkset1.png` … `bookmarkset4.png` | the digits 1 to 4 in DejaVu Sans Bold, <https://dejavu-fonts.github.io> | DejaVu fonts | Bitstream Vera licence (free) |
| `program.png` | KKND over 2 in Black Ops One, <https://fonts.google.com/specimen/Black+Ops+One> | James Grieshaber | SIL OFL 1.1 |

Each Font Awesome icon is at `https://fontawesome.com/icons/<name>?s=solid`
(for example <https://fontawesome.com/icons/circle-info?s=solid>), and each
game-icons.net icon at `https://game-icons.net/1x1/<author>/<name>.html`.

Every key except the control groups shows its icon solid (not dithered) in a
square frame of two lines, like the buttons of the game's sidebar
(`fetch_icons.py` `framed`). A bookmark key shows its digit; with Ctrl, the
digit and a plus in the top right corner (`bookmarks`).
