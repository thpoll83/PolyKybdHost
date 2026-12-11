# NewAmp overlay: sources

One spec, `newamp.yaml`, with two artwork sets: `newamp_template.*` (Windows and
Linux) and `newamp_template_mac.*` (macOS). Rebuild with `fetch_icons.py`, then
`scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source:** NewAmp's own code, `https://github.com/evilander/newamp`, commit
  `e4c7d47f36c4cedcc659e98d93b81cb2926eb6a3` (version 2.10.1):
  - `shared/keyboard-shortcuts.ts` (`resolvePlayerShortcut`): Space, the
    arrow keys, Z X C V B, L, 0 to 5, F, Shift+S, Ctrl+Left/Right, and Cmd+Up/Down
    on macOS.
  - `src/components/QuickPlayLauncher.tsx`: Ctrl+K and Ctrl+J (Cmd on macOS)
    open Quick Play; the deck-mode chord (Ctrl+M, Cmd+Shift+M on macOS).
  - `src/components/views/LibraryView.tsx`: Enter, Q and Shift+Q on a library
    row.
  - `electron/app-menu.ts`: the macOS menu, Cmd+, (Settings), Cmd+O (Open) and
    Cmd+Shift+O (Add Folder to Library).
- **Cross-check:** the "Keyboard shortcuts" section of `docs/features.md` in the
  same commit lists the same keys, plus `/` (focus the library search), Ctrl+F
  and Ctrl+Shift+S (deck snapshot), which are drawn too.
- **Process names:** `NewAmp.exe` on Windows (`productName`), `newamp` on Linux
  (`executableName` in `package.json`), "NewAmp" on macOS. The window handler
  lowercases them to `newamp`. Not checked on a running install.

Not drawn: the fullscreen visualizer's own keys (Q, A, P, R, H, `[`, `]`,
Shift+L, Shift+R, Shift+V, ?). They act only while the visualizer fills the
screen, and Q, R and the arrow keys mean something else in the main window.
Ctrl+Up and Ctrl+Down are not bound on Windows and Linux.

## Icons

| File | Source | Licence |
|---|---|---|
| `previous`, `play`, `pause`, `stop`, `next`, `rewind`, `forward`, `love`, `star`, `clearrating`, `search`, `openfile`, `addfolder`, `snapshot` | Microsoft Fluent UI System Icons (`Previous`, `Play`, `Pause`, `Stop`, `Next`, `Rewind`, `Fast Forward`, `Heart`, `Star`, `Star Off`, `Search`, `Document`, `Folder Add`, `Camera`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| `playpause`, `volumeup`, `volumedown`, `volumeboost`, `quickplay`, `playrow`, `addqueue`, `playnext`, `fullscreenvis`, `nextskin`, `deckmode` | Material Symbols (`play_pause`, `volume_up`, `volume_down`, `campaign`, `bolt`, `playlist_play`, `queue_music`, `low_priority`, `fit_screen`, `palette`, `close_fullscreen`), from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch` | Apache-2.0 |
| `newamp.png` (ESC mark) | Drawn in `fetch_icons.py`: a ring with NEW over AMP, set in Bebas Neue from google/fonts at the commit `game_set.py` pins | Bebas Neue: SIL OFL 1.1 |

NewAmp's own icon is not used. Its README says: "The NewAmp name and logo are
not covered by that license". The drawn mark copies no NewAmp artwork; it
names the app, after the round badge of NewAmp's icon.

Cmd+, (Settings) names a shared concept, so the generator draws it with the
shared renderer and no icon file is committed for it.
