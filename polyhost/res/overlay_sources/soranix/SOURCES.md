# Soranix overlay: sources

One spec, `soranix.yaml`, with one artwork set: `soranix_template.*`, used on
Windows, Linux and macOS. Rebuild with `fetch_icons.py`, then
`scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source:** Soranix's own key handler, `setupKeys()` in `app.js`, and its
  in-app shortcut list `ABOUT_KEYS` in the same file. Repository
  `https://github.com/mixooo/Soranix`, commit
  `79c46677eec7ffc5db23fe8218323fcf41e51e35` (version 1.0.345). The README's
  "Keyboard shortcuts" table agrees and lists fewer keys.
- **Platforms:** the handler takes Ctrl as `e.ctrlKey && !e.metaKey`, so the
  macOS build also uses the Control key. One set serves all three systems.
- **Process names:** `Soranix.exe` on Windows (`build.js` renames
  `electron.exe`), `soranix` on Linux (`executableName` in
  `electron-builder.yml`), "Soranix" on macOS (`productName`). The window
  handler lowercases them to `soranix`. Not checked on a running install.

| Key | Action in `app.js` | Drawn as |
|---|---|---|
| Space | `T.pause()` / `T.play()` | Play / pause |
| Z, X, C, V, B | `T.prev`, `T.play`, `T.pause`, `T.stop`, `T.next` | Previous, Play, Pause, Stop, Next |
| S, R | `T.shuffle`, `T.repeat` | Shuffle, Repeat |
| L | `T.eject` (opens the library) | Open library |
| Left / Right | seek 5000 ms | Seek back / forward 5 seconds |
| Up / Down | `setVol(±5)` | Volume up / down |
| Enter, Delete, Backspace | playlist window focused: `playFromPl`, `plRemove` | Play selected song, Remove selected songs |
| Ctrl+Left / Ctrl+Right | `T.prev` / `T.next` | Previous / Next |
| Ctrl+Up / Ctrl+Down | `setVol(±5)` | Volume up / down |
| Ctrl+Shift+Down | `toggleMute` | Mute |
| Ctrl+S, Ctrl+R | `T.shuffle`, `T.repeat` | Shuffle, Repeat |
| Ctrl+K, Ctrl+L | `focusSearch('spotify')` | Search music service |
| Ctrl+F | `focusSearch('list')` | Search in list |
| Ctrl+N | `createPlaylist` | New playlist |
| Ctrl+P | `openSettingsMenu` | Settings |
| Ctrl+M | `toggleMini` | Mini mode |
| Ctrl+T | `setTimeMode` | Elapsed / remaining time |
| Ctrl+D | `toggleDouble` | Double size |
| Ctrl+V | paste handler (`linkSetup`), listed in `ABOUT_KEYS` | Play copied link |
| Ctrl+A | playlist window focused: select all | Select all |
| Alt+Left / Alt+Right | `libBack` / `libForward` | Library back / forward |
| Alt+G | `toggleEqWin` | Equalizer |

Not drawn:

- The global hotkeys Ctrl+Alt+Space (or Ctrl+Alt+P / Ctrl+Alt+Home) and
  Ctrl+Alt+arrows, registered in `main.js` (`HOTKEYS`). They are off by default
  (`LS.get('globalKeys', false)`), and they act in every application.
- F in the MilkDrop window (marks a preset as a favourite): only while that
  window is in front.
- Esc closes a menu or pop-up; the Esc key carries the program mark.

## Icons

| File | Source | Licence |
|---|---|---|
| `previous`, `play`, `pause`, `stop`, `next`, `rewind`, `forward`, `repeat`, `search`, `pastelink`, `back`, `forwardnav` | Microsoft Fluent UI System Icons (`Previous`, `Play`, `Pause`, `Stop`, `Next`, `Rewind`, `Fast Forward`, `Arrow Repeat All`, `Search`, `Link`, `Arrow Left`, `Arrow Right`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| `playpause`, `volumeup`, `volumedown`, `mute`, `shuffle`, `library`, `newplaylist`, `remove`, `playselected`, `findinlist`, `equalizer`, `timemode`, `doublesize`, `minimode` | Material Symbols (`play_pause`, `volume_up`, `volume_down`, `volume_off`, `shuffle`, `library_music`, `playlist_add`, `playlist_remove`, `playlist_play`, `manage_search`, `tune`, `timer`, `open_in_full`, `close_fullscreen`), from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch` | Apache-2.0 |
| `soranix.png` (ESC mark) | The Soranix logo, `icons/icon-512.png` of the Soranix repository at the commit above, reduced to a 32x32 1-bit trace in `fetch_icons.py`: pixels at luma 140 or darker lit, which draws the black outlines of the bolt and the diamond | MIT (Soranix `LICENSE`, "Copyright (c) 2026 mixooo and Soranix contributors"), compatible with this repository's GPL-3.0-or-later |

Ctrl+P (Settings) and Ctrl+A (Select all) name a shared concept, so the
generator draws them with the shared renderer and no icon file is committed for
them.
