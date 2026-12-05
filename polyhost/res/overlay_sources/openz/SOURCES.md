# OpenZ overlay: sources

OpenZ (<https://github.com/playopenz/OpenZ>) is an open-source real-time
strategy game made in Unity. Its code is GPL-3.0; its art is CC BY-NC-SA 4.0
(`docs/LICENSE-ASSETS.md`), so this set uses none of it. `fetch_icons.py`
rebuilds `icons/`, and `scripts/generate_app_overlays.py openz.yaml` renders
`openz_template.mods.png`.

## Program names

From the source at commit a1ef1af (2026-11-18, version 1.5). Not checked on an
install.

| Platform | Program | Reported as |
|---|---|---|
| Windows | `OpenZ.exe` (`Scripts/Editor/OpenZReleaseBuild.cs`) | `openz` |
| Linux | `OpenZ.x86_64` (README, experimental) | `openz.x86_64` |
| macOS | `OpenZ.app` (`Scripts/Editor/OpenZMacExperimentalBuild.cs`) | `openz` |

`OpenZ Launcher.exe` only installs updates and gets no overlay.

## Shortcut reference

- `Scripts/View/OzBindings.cs`, `Defs`: the keys a player can change in
  Controls. Each of these bindings names its `OzAction` as `command:`.
- `Scripts/View/PlayerInput.cs`: control groups (digit selects, a second press
  moves the view there; Ctrl+digit saves).
- `Scripts/UI/OzSpeedKeys.cs`: `-` and `=` (and keypad `-` `+`) change the game
  speed.
- The arrow keys always scroll; Esc opens the pause menu (`Reserved` in
  OzBindings.cs).

| Key | Action | Command |
|---|---|---|
| 1 … 0 | Select group | fixed |
| Ctrl+1 … Ctrl+0 | Save group | fixed |
| R | Next robot squad | `NextRobot` |
| V | Next vehicle | `NextVehicle` |
| G | Next gun | `NextGun` |
| Ctrl+R | All robots | `AllRobots` |
| Ctrl+V | All vehicles | `AllVehicles` |
| Ctrl+C | All guns | `AllCannons` |
| Ctrl+A | All robots and vehicles | `AllUnits` |
| Z (hold, right click) | Only the nearest unit obeys | `NearestOnly` |
| Q | Patrol | `Patrol` |
| X | Stop | `StopUnits` |
| H | Hold position | `HoldPosition` |
| W A S D | Scroll | `ScrollUp`, `ScrollLeft`, `ScrollDown`, `ScrollRight` |
| Arrow keys | Scroll | fixed |
| B | Factory list | `FactoryList` |
| C | Place a stored gun | `PlaceCannon` |
| E | Exit the crew (gun, APC) | `ExitCrew` |
| Space | Go to the last message | `LastMessage` |
| F10 | Hide the HUD | `HideHud` |
| U | Hide the lower panels | `MinimalUi` |
| F1 | Controls help | `HelpOverlay` |
| F2 | Arrange the interface | `ArrangeHud` |
| `-`, `=` | Game speed slower, faster | fixed |
| Esc | Pause menu | the program mark |

Left out: `RepairVehicles` (R, the same key as Next robot squad; it sends
damaged vehicles to repair only while one is selected), and the capture-kit
keys F6 to F9, F11 and F12, which only work with `-showcase`.

## The player's keys

`polyhost/services/game_assets/openz_keys.py` reads the `oz_key_<OzAction>`
entries OpenZ saves in Unity's PlayerPrefs (the Windows registry under
`HKCU\Software\OpenZ\OpenZ`, `~/.config/unity3d/OpenZ/OpenZ/prefs` on Linux,
`~/Library/Preferences/unity.OpenZ.OpenZ.plist` on macOS) and moves each icon
to the player's key (`bindings: openz`). If `RepairVehicles` is moved away
from R, no icon is drawn for it.

## Icons

| File | Source | Author | Licence |
|---|---|---|---|
| `group0.png` … `group9.png`, `groupnew0.png` … `groupnew9.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Warzone 2100 units (`../cnc_remastered/SOURCES.md`, *Units*), <https://github.com/Warzone2100/warzone2100> | Warzone 2100 Project | GPL-2.0-or-later |
| `stop.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `hand` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `selectall.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `earth-americas` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `lastevent.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: Font Awesome Free 6.5.2 `satellite-dish` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `tabinfantry.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: game-icons.net `delapouite/barracks`, mirrored, <https://game-icons.net> | Delapouite | CC BY 3.0 |
| `tabvehicles.png` | `../openra/icons/` ← `../cnc_remastered/icons/`: game-icons.net `lorc/battle-tank`, <https://game-icons.net> | Lorc | CC BY 3.0 |
| `tabdefense.png` | `../openra/icons/`: game-icons.net `delapouite/watchtower`, <https://game-icons.net> | Delapouite | CC BY 3.0 |
| `nextvehicle.png` | game-icons.net `lorc/tank`, <https://game-icons.net> | Lorc | CC BY 3.0 |
| `nextgun.png` | game-icons.net `lorc/cannon`, <https://game-icons.net> | Lorc | CC BY 3.0 |
| `nextrobot.png` | Font Awesome Free 6.5.2 `robot` (solid), <https://fontawesome.com/license/free> | Fonticons, Inc. | CC BY 4.0 |
| `nearest.png` | Font Awesome Free 6.5.2 `location-arrow` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `up.png`, `down.png`, `left.png`, `right.png` | Font Awesome Free 6.5.2 `arrow-up`, `arrow-down`, `arrow-left`, `arrow-right` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `factories.png` | Font Awesome Free 6.5.2 `industry` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `placegun.png` | Font Awesome Free 6.5.2 `map-pin` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `exitcrew.png` | Font Awesome Free 6.5.2 `person-walking-arrow-right` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `hidehud.png` | Font Awesome Free 6.5.2 `eye-slash` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `minimalui.png` | Font Awesome Free 6.5.2 `square-caret-down` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `patrol.png` | Font Awesome Free 6.5.2 `route` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `hold.png` | Font Awesome Free 6.5.2 `anchor` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `help.png` | Font Awesome Free 6.5.2 `circle-question` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `arrange.png` | Font Awesome Free 6.5.2 `object-group` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `slower.png`, `faster.png` | Font Awesome Free 6.5.2 `backward`, `forward` (solid) | Fonticons, Inc. | CC BY 4.0 |
| `program.png` | OPEN over Z in Black Ops One, <https://fonts.google.com/specimen/Black+Ops+One> | James Grieshaber | SIL OFL 1.1 |

The Font Awesome and game-icons.net icons drawn for this set are shaded and
dithered like the C&C set (`fetch_icons.py` `dither_icons`).
