# mpv overlay: sources

One spec, `mpv.yaml`, with two artwork sets: `mpv_template.*` (Windows and
Linux) and `mpv_template_mac.*` (macOS). Rebuild with `fetch_icons.py`, then
`scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source:** `https://github.com/mpv-player/mpv`, commit
  `e217f7671855461462edad5cfa0c5d572971585b` (0.42.0 development):
  - `etc/input.conf`: the default bindings. They are the same on every OS.
  - `osdep/mac/menu_bar.swift`: the key equivalents of the macOS menu bar
    (Cmd keys), drawn with `only: [macos]`.
- **Process names:** `mpv.exe` on Windows, `mpv` on Linux and macOS. Not
  checked on a running install.

Not drawn:

- The `g` key sequences (`g-p`, `g-s` and others), keypad keys, mouse buttons
  and media keys, which have no overlay cell or are not keys.
- The legacy `!` and `@` chapter keys, which do the same as Page Down and
  Page Up.
- ESC (leave fullscreen), which holds the ESC program mark.

## Icons

| File | Source | Licence |
|---|---|---|
| `playpause`, `back3`, `fwd3`, `back60`, `fwd60`, `back300`, `fwd300`, `chapterprev`, `chapternext`, `previous`, `next`, `framenext`, `faster`, `slower`, `ratenormal`, `abloop`, `aspect`, `deinterlace`, `subtrack`, `subtoggle`, `audiotrack`, `mediainfo`, `playlist`, `subdelayup`, `subdelaydown`, `audiodelayup`, `audiodelaydown`, `snapshot`, `mute`, `volup`, `voldown`, `openfile`, `zoomhalf`, `zoomoriginal`, `zoomdouble` | Copied byte for byte from `../vlc/icons/` (`icon_fetch.borrow`), because the action is the same as in VLC. Their sources are listed in `../vlc/SOURCES.md` | MIT (Fluent) or Apache-2.0 (Material Symbols) |
| `openurl` | Microsoft Fluent UI System Icons (`Globe`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| every other single icon | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| the `+`/`-`, arrow and word variants (`contrastup`, `panleft`, `exactback`, `halfspeed`, `playlistfirst` and the others in `VARIANTS`) | Drawn by `../action_variants.py` from the icon named in `VARIANTS` | as the base icon |
| `mpv.png` (ESC mark) | mpv's logo, `etc/mpv.svg` at the commit above, reduced in `fetch_icons.py` to a 36x36 1-bit mark: the grey outer ring and the light inner disc lit, the purple discs and the play triangle unlit | GPL-2.0-or-later (mpv's `Copyright` file: "mpv as a whole is licensed under GPLv2+"). Compatible with this repository's GPL-3.0-or-later |

Quit, Fullscreen, Reload, Zoom in, Zoom out and the macOS menu keys
(Settings, Hide, Close, Undo, Redo, Cut, Copy, Paste, Select all, Minimize)
name a shared concept, so the generator draws them with the shared renderer
and no icon file is committed for them.
