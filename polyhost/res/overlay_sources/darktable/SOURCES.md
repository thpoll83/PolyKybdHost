# darktable overlay: sources

One spec, `darktable.yaml`, with two artwork sets: `darktable_template.*`
(Windows and Linux) and `darktable_template_mac.*` (macOS). Rebuild with
`fetch_icons.py`, then `scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source:** `https://github.com/darktable-org/darktable`, commit
  `022da78a5ed243612b86b479eef170100408d9a1` (5.8.0 development). The
  defaults are the `dt_action_register`, `dt_shortcut_register`,
  `dt_action_button_new` and `dt_iop_button_new` calls with a key, in
  `src/gui/gtk.c`, `src/views/lighttable.c`, `src/views/darkroom.c`,
  `src/libs/` and `src/iop/`. `_find_views()` in `src/gui/accelerators.c`
  decides which views a key works in.
- **One set for every view:** the main window's title is "darktable" in every
  view (`src/gui/gtk.c`), so the host cannot tell lighttable from darkroom.
  Where a key means something different in the two views, the darkroom
  meaning is drawn: Space, Backspace, the arrow keys, Delete, `[` and `]`,
  Ctrl+G, Ctrl+X and Shift+, (lighttable: culling zoom). Lighttable keys that
  darkroom does not use are drawn too.
- **macOS:** `_mods_fix_primary()` in `src/gui/accelerators.c` replaces Ctrl
  with the platform's primary modifier, Cmd on macOS, in every default.
- **Process names:** `darktable.exe` on Windows, `darktable` on Linux and
  macOS (`add_executable(darktable ...)` in `src/CMakeLists.txt`). Not checked
  on a running install.

Not drawn:

- The slideshow, map, tethering and print views' own keys.
- The lighttable's Shift+arrow keys (select while moving).
- Shift+F1 to Shift+F5: they exist only when the collection filter has a
  colour-label rule.
- Ctrl+Shift+Alt+I (reinitialise input devices).
- The key and mouse samples in `data/shortcutsrc`: they load only when the
  user imports them.
- ESC, which holds the ESC program mark.

## Icons

| File | Source | Licence |
|---|---|---|
| `print`, `tag`, `duplicate`, `infos`, `nextimage`, `previmage` | Microsoft Fluent UI System Icons (`Print`, `Tag`, `Document Copy`, `Info`, `Next`, `Previous`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| every other single icon | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| the arrow, word and digit variants (`stars0` to `stars5`, `labelred`, `panelleft`, `hardnessup` and the others in `VARIANTS`) | Drawn by `../action_variants.py` from the icon named in `VARIANTS` | as the base icon |
| `darktable.png` (ESC mark) | darktable's app icon, `data/pixmaps/scalable/darktable.svg` at the commit above, reduced in `fetch_icons.py` to a 36x36 1-bit mark: the seven coloured aperture blades and the centre dot lit, the dark gaps unlit | GPL-3.0-or-later: darktable's `LICENSE` and source headers. The SVG has no licence of its own, and the repository has no separate logo or trademark statement, so the repository licence is taken to cover it. Same licence as this repository |

Fullscreen, Quit, Settings, Select all, Undo, Redo, Zoom in and Zoom out name
a shared concept, so the generator draws them with the shared renderer and no
icon file is committed for them.
