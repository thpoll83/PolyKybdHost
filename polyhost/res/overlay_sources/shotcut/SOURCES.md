# Shotcut overlay: sources

One spec, `shotcut.yaml`. It writes `shotcut_template.*` (Windows, the
default set) and `shotcut_template_linux.*` (Linux; it differs only in Redo).
There is no macOS set. Rebuild with `fetch_icons.py`, then
`scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source code:** `https://github.com/mltframework/shotcut`, tag `v26.11.15`,
  commit `a95318e778bb1552118c0e7087012b24cae7bddc` (GPL-3.0-or-later):
  - `src/mainwindow.ui`: the `shortcut` property of each menu action (File,
    View layouts, Settings preview scaling, Help).
  - `src/mainwindow.cpp`: undo/redo (`setupAndConnectUndoStack`), the dock
    toggles (Ctrl+0 to 9, Ctrl+Shift+2/3/4/6/9, F10), full screen, F2, F3, F5,
    `/`, Ctrl+` (HDR preview), and `keyPressEvent` for J, K and L.
  - `src/player.cpp`: the player actions (Space, `\`, Page Up/Down with
    modifiers, Home, End, arrows, Alt+arrows, I, O, P, Ctrl+J, Ctrl+T,
    Ctrl+Shift+Q).
  - `src/docks/timelinedock.cpp`, `playlistdock.cpp`, `filtersdock.cpp`,
    `filesdock.cpp`, `keyframesdock.cpp`, `subtitlesdock.cpp`,
    `notesdock.cpp`: the `setShortcut` / `setShortcuts` calls of each panel.
- **Official reference:** `https://shotcut.org/howtos/keyboard-shortcuts/`
  (read 2026-12-16). Where it differs from the source, the source is drawn:
  - Zoom timeline in is `Qt::Key_Plus` (Shift+= on a US layout), not "=".
    Ctrl+"+" (Ctrl+Shift+=) makes tracks taller; Ctrl+= resets the track
    height (the page says Ctrl+= makes them taller).
  - V is the second key of the timeline's Paste action (the page calls it
    Insert), so it shares the Paste picture with Ctrl+V. C likewise shares
    Copy with Ctrl+C.
  - L is Fast forward (`keyPressEvent`); the page also lists it as Play.
  - Redo is Ctrl+Y on Windows and Ctrl+Shift+Z on Linux (`#ifdef Q_OS_WIN`);
    the page lists both for both.
  - "Copy Timeline to Source" (Ctrl+Alt+C) is on the page but has no
    shortcut in the source at this tag, so it is not drawn.
  - Keys in the source and not on the page are drawn: F10 and Ctrl+Shift+4
    (Files), Ctrl+Shift+2 (Elements), Ctrl+Shift+9 (Subtitles), Ctrl+=,
    Ctrl+Alt+B (Blend track), Ctrl+Shift+H (Freeze frame), Ctrl+Shift+Q
    (Toggle filter overlay), Shift+Z (playlist Remove), Shift+F1 (What's this).
- **Process names:** Windows `shotcut.exe` (`add_executable(shotcut ...)` in
  `src/CMakeLists.txt`; `OUTPUT_NAME "Shotcut"` is set only for macOS). Linux
  `shotcut`; desktop file `org.shotcut.Shotcut.desktop` with
  `StartupWMClass=Shotcut`; `setDesktopFileName("org.shotcut.Shotcut")` in
  `src/main.cpp` (Wayland app id and Flatpak id); snap name `shotcut`
  (`packaging/linux/snapcraft.yaml.in`). Not checked on a running install.

Not drawn:

- ESC, which holds the program mark; so Shift+Esc (Focus player) is not
  drawn either.
- Enter (Add selected filter) and Up/Down in the filter chooser: they work only
  while that list has focus. Up/Down are drawn with their timeline meaning
  (current track above/below).
- The Rich Text Editor keys: they work only inside a text filter's editor, and
  all but Ctrl+Shift+V are standard keys that are drawn already.
- The HDR preview window's own F and Esc (a separate window).
- F12 (writes focus information to the log only).
- K+J and K+L (frame step while K is held): chords of two letters.
- Mouse and wheel actions.
- Shift+H on Windows/Linux: it is the macOS key of Show/Hide track.

## Icons

| File | Source | Licence |
|---|---|---|
| `pause`, `rewind`, `forward` | Microsoft Fluent UI System Icons (`Pause`, `Rewind`, `Fast Forward`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| every other single icon except `snap` | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| `snap` | A horseshoe magnet drawn in `fetch_icons.py` (`_magnet`); neither Fluent nor Material Symbols has a magnet | this repository's licence |
| the arrow, word, digit and badge variants (`fwd1s`, `back10s`, `markerprev`, `plitem1` to `9`, `layoutlogging`, `scale360`, `plsearch` and the others in `VARIANTS`) | Drawn by `../action_variants.py` from the icons named in `VARIANTS` | as the base icons |
| `shotcut.png` (ESC mark) | Shotcut's app icon, `icons/shotcut-logo-64.svg` at the commit above, reduced in `fetch_icons.py` to a 36x36 1-bit mark: the blue clip and the red playhead reduced by area, with one unlit pixel around the playhead so the stem stays apart from the clip | GPL-3.0-or-later. The repository's `COPYING` is GPL-3.0 and the source headers say "version 3 of the License, or (at your option) any later version"; the icon file has no licence of its own, so the project's licence applies. Compatible with this repository's GPL-3.0-or-later. "Shotcut" is a trademark of Meltytech, LLC; the mark only names the app whose overlay is loaded |

Copy, Paste, Cut, Replace, New, Open, Save, Save as, Close, Quit, Undo, Redo, Select
all, Zoom in, Zoom out, Help, Reload and Fullscreen name a shared concept, so
the generator draws them with the shared renderer and no icon file is
committed for them.
