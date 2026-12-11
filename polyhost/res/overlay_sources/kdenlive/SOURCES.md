# Kdenlive overlay: sources

One spec, `kdenlive.yaml`, with two artwork sets: `kdenlive_template.*`
(Windows and Linux) and `kdenlive_template_mac.*` (macOS). Rebuild with
`fetch_icons.py`, then `scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source:** `https://invent.kde.org/multimedia/kdenlive`, commit
  `e04053a389110f5254848237d56d9ff6fbb8d433` (27.03 development):
  - `src/mainwindow_actions.cpp` and `src/monitor/monitormanager.cpp`: the
    `addAction(..., QKeySequence, ...)` calls that set each default key.
  - The KDE standard actions Kdenlive creates (New, Open, Save, Undo, Copy,
    Zoom In and the others): keys from KStandardShortcut in KDE Frameworks
    `kconfig/src/gui/kstandardshortcut.cpp`.
  - Kdenlive ships no other shortcut scheme. Users download schemes from
    store.kde.org; those are not drawn.
- **macOS:** Kdenlive keeps Qt's default mapping, so Ctrl is Cmd. Full Screen
  Mode is Ctrl+Cmd+F there (KStandardShortcut).
- **Process names:** `kdenlive.exe` on Windows, `kdenlive` on Linux and macOS
  (the `qt_add_executable(kdenlive ...)` target in `src/CMakeLists.txt`). Not
  checked on a running install.

Not drawn:

- Numpad keys (the marker keys `*` and 0 to 9).
- Shift+"+" (Select Transition) and Alt+Shift+"+" (Add Transition to
  Selection): "+" already needs Shift on a US layout. Shift+"<"
  (Collapse/Expand All) for the same reason.
- Keys that work only inside one panel: F2 (rename), Ctrl+F (search field),
  F3 and Shift+F3 (find next and previous), and the timeline's own arrow
  keys while an item is grabbed.
- The title clip editor dialog's keys (a separate window).
- Ctrl+Tab and Ctrl+Shift+Tab on macOS, where Qt maps the next/previous
  sequence keys differently.
- ESC (gives focus back to the timeline), which holds the ESC program mark.

## Icons

| File | Source | Licence |
|---|---|---|
| `pause`, `rewind`, `forward`, `record`, `duplicate` | Microsoft Fluent UI System Icons (`Pause`, `Rewind`, `Fast Forward`, `Record`, `Document Copy`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| every other single icon | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| the arrow, word and digit variants (`secondback`, `zonestart`, `markerprev`, `videotrack1` to `9`, `audiotrack1` to `9`, `target1` to `9` and the others in `VARIANTS`) | Drawn by `../action_variants.py` from the icon named in `VARIANTS` | as the base icon |
| `kdenlive.png` (ESC mark) | Kdenlive's app icon, `data/icons/sc-apps-kdenlive.svg` at the commit above, reduced in `fetch_icons.py` to a 36x36 1-bit mark: the play triangle and the playhead reduced by area, each of the nine bars drawn on its own row with one unlit row between bars | LGPL-3.0-or-later (Kdenlive's `REUSE.toml` for `data/icons/**.svg`). Compatible with this repository's GPL-3.0-or-later |

Delete, Help, New, Open, Save, Save as, Quit, Undo, Redo, Cut, Copy, Paste,
Select all, Zoom in, Zoom out, Fullscreen and Settings name a shared concept,
so the generator draws them with the shared renderer and no icon file is
committed for them.
