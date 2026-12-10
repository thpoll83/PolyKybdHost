# KKnD overlay: sources

KKnD (Krush Kill 'n Destroy, Beam Software, 1997) and KKnD Xtreme (the same
game with the patches and more multiplayer maps) are real-time strategy games.
No art from the games is used. `fetch_icons.py` rebuilds `icons/` (run
`../kknd2/fetch_icons.py` first), and `scripts/generate_app_overlays.py` renders `kknd_template.mods.png`:

```
PYTHONPATH=. python polyhost/res/overlay_sources/kknd2/fetch_icons.py
PYTHONPATH=. python polyhost/res/overlay_sources/kknd/fetch_icons.py
python scripts/generate_app_overlays.py polyhost/res/overlay_sources/kknd/kknd.yaml
```

## Program names

| Build | Program | Reported as |
|---|---|---|
| GOG (KKnD Xtreme) | `KKNDgame.exe` (Lutris installer for the GOG build) | `kkndgame` |
| CD (1997) | `KKND.exe`, not checked on an install | `kknd` |

The Steam build (2020) is not checked.

## Shortcut reference

The manual's Command Reference (EA, 1997, archive.org copy). The game is played
with the mouse. The manual prints keys as symbols of its own font; Esc, Ctrl
and Alt are read from the text around them.

| Key | Action |
|---|---|
| 1 … 0 | Select group |
| Ctrl+1 … Ctrl+0 | Save group |
| Alt (hold, click) | Force attack your own or an allied unit or building |
| Esc | Pause, main menu: the program mark |

Tab, Shift+Tab and Enter move through the menu buttons and are not drawn.

## Icons

| File | Source | Author | Licence |
|---|---|---|---|
| `group*.png`, `groupnew*.png` | copied from `../openra/icons/` | see `../openra/SOURCES.md` | |
| `forceattack.png` | copied from `../kknd2/icons/` | see `../kknd2/SOURCES.md` | |
| `program.png` | KKND in Black Ops One, <https://fonts.google.com/specimen/Black+Ops+One> | James Grieshaber | SIL OFL 1.1 |
