# Popamp overlay: sources

One spec, `popamp.yaml`, with two artwork sets: `popamp_template.*` (Windows and
Linux) and `popamp_template_mac.*` (macOS). Rebuild with `fetch_icons.py`, then
`scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source:** Popamp's own key table, `https://github.com/popamp/popamp`, commit
  `2d62e572d0730e946e353a9533dbd5e2156a0e8f`:
  - `apps/popamp/src/keys.rs`: `any_window_key` (the keys of every window) and
    `playlist_key` (the playlist window's own keys).
  - `apps/popamp/src/mac_keys.rs`: `translate()` maps a macOS chord to the same
    table. Cmd takes the place of Ctrl, with the exceptions listed in
    `popamp.yaml`.
- **Process names:** `popamp.exe` on Windows, `popamp` on Linux (the binary of
  `apps/popamp/Cargo.toml`), "Popamp" on macOS. The window handler lowercases
  them to `popamp`. Not checked on a running install.

One set serves every Popamp window, because the host matches the process and
the window titles of the equalizer, playlist and library windows are
translated into 14 languages. Keys only the playlist window reads have
"(playlist)" in their label.

Not drawn:

- The equalizer window's own keys (`eq_key`): 1 to 0 and Q to P move the ten
  bands, the backquote and Tab move the preamp, N, A, S, Ctrl+W and
  Ctrl+Alt+S. In that window R, S and A therefore do something other than the
  overlay shows.
- Playlist-window meanings of keys that the other windows use too: Ctrl+A
  (select all; always on top elsewhere), Ctrl+E (edit entry; easy move
  elsewhere), Alt+I (bookmark the selected entry; add bookmark elsewhere), L,
  Shift+L and Ctrl+L (add files, folder, URL; open them elsewhere).
- Playlist navigation (Up, Down, Page Up, Page Down, Home, End) and the numpad
  keys, which have no overlay cell.

## Icons

| File | Source | Licence |
|---|---|---|
| `previous`, `play`, `pause`, `stop`, `next`, `rewind`, `forward`, `startlist`, `endlist`, `repeat`, `openfile`, `openfolder`, `openurl`, `jumpfile`, `jumptime`, `history`, `fileinfo`, `addbookmark`, `removebookmark`, `closewindow`, `mainmenu`, `about`, `saveplaylist`, `preferences` | Microsoft Fluent UI System Icons (`Previous`, `Play`, `Pause`, `Stop`, `Next`, `Rewind`, `Fast Forward`, `Arrow Previous`, `Arrow Next`, `Arrow Repeat All`, `Document`, `Folder Open`, `Globe`, `Search`, `Clock`, `History`, `Tag`, `Bookmark Add`, `Bookmark Off`, `Dismiss`, `Navigation`, `Info`, `Save`, `Settings`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| every other icon | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| `popamp.png` (ESC mark) | Popamp's logo, `assets/logo/popamp.svg` at the commit above, reduced in `fetch_icons.py` to a 36x36 1-bit mark: the red ring and the yellow outline of the bolt lit | MIT OR Apache-2.0 (Popamp's `README.md` and `THIRD_PARTY.md`: "Popamp's own code is licensed under MIT OR Apache-2.0"; the logo is drawn by `assets/logo/make-logo.py` in the repository). Both are compatible with this repository's GPL-3.0-or-later |

Alt+M and Cmd+M (Minimize) name a shared concept, so the generator draws them
with the shared renderer and no icon file is committed for them.
