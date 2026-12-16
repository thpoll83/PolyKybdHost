# calibre overlay: sources

One spec, `calibre.yaml`, for the calibre main window (the library view):
`calibre_template.*`, Windows and Linux. Rebuild with `fetch_icons.py`, then
`scripts/generate_app_overlays.py` on the spec. No macOS set: macOS apps are
covered by the automatic shortcut collection.

## Shortcuts

- **Source:** `https://github.com/kovidgoyal/calibre`, tag `v9.20.0`, commit
  `13a5d61a199474a091eca8abeb04ad02dea01384`:
  - `src/calibre/gui2/actions/*.py`: the fourth item of each `action_spec`
    (add, convert, delete, device, edit_metadata, fetch_news, store,
    show_book_details, toc_edit, open, polish, show_quickview, save_to_disk,
    tweak_epub, unpack_book, view, auto_scroll, browse_annots, browse_notes,
    help, preferences, restart, mark_books, fts, llm_book, next_match), the
    `shortcut=` of their menu actions (add, edit_metadata, sort, mark_books,
    preferences, view, all_actions) and their `register_shortcut(default_keys=...)`
    calls (choose_library, show_quickview, virtual_library, similar_books).
  - `src/calibre/gui2/ui.py` (Ctrl+Q, the four Esc keys),
    `init.py` (Alt+Shift+G, Alt+Shift+H, Alt+Shift+F, Ctrl+Tab, Ctrl+Shift+Tab),
    `central.py` (Alt+Shift+T, D, B, L), `jobs.py` (Alt+Shift+J),
    `layout.py` (Ctrl+Shift+F), `search_box.py` (Ctrl+F through
    `QKeySequence.StandardKey.Find`, `/`, Alt+S),
    `search_restriction_mixin.py` (Ctrl+*), `tag_browser/ui.py`
    (Ctrl+Alt+Shift+F).
- **Manual:** `manual/gui.rst` at the same commit, section "Keyboard
  shortcuts" (published at https://manual.calibre-ebook.com/gui.html#keyboard-shortcuts).
  It lists F2 for editing the current field, which is Qt's edit key in the
  book list. The source has more keys than the manual: F, U, F1, Ctrl+P,
  Ctrl+T, Ctrl+F1, Ctrl+F5, Shift+F5, Ctrl+Shift+M, Ctrl+Shift+A, Alt+S,
  Alt+Shift+A, Alt+Shift+M, Alt+Shift+Q and Ctrl+Alt+Shift+R.
- A letter key's default is wrapped in `_()` in some actions, so a
  translation can change it. The keys drawn are the English defaults.
- `Ctrl+*` is drawn on Ctrl+Shift+8, where a US layout types `*`.

Not drawn:

- Esc (clear the current search), Shift+Esc (focus the book list), Ctrl+Esc
  (clear the Virtual library) and Alt+Esc (clear the additional restriction):
  the ESC key holds the program mark on every layer.
- The keypad `*`, which has no overlay cell.
- Qt's own list keys (arrows, Home, End, Page Up/Down, Ctrl+A, and the
  Ctrl+Home/End and Ctrl+Shift+Up/Down selection keys in
  `library/views.py`).
- Actions whose default is empty (Tag browser find, minimize, Content
  server, copy book URL and others): users set these keys themselves.
- The keys of the e-book viewer (`ebook-viewer`), the book editor
  (`ebook-edit`), the Edit metadata dialog and the "Create your own
  adventure" window. These are separate windows: the viewer and the editor
  run in their own processes (`gui2/jobs.py` `launch_gui_app`), and the
  dialogs have their own keys.

## Process names

- Windows: `calibre.exe`. The viewer and editor started from calibre run as
  `calibre-parallel.exe`; started on their own they are `ebook-viewer.exe`
  and `ebook-edit.exe`.
- Linux: process `calibre` (binary install, distribution package, Flatpak
  `com.calibre_ebook.calibre` and the community snap `calibre`). The X11
  WM_CLASS class is `calibre` for the main window, the viewer and the editor
  (all set `QApplication.setApplicationName('calibre')`). The Wayland app id
  is `calibre-gui` (`gui2/main.py`: `override = 'calibre-gui'`); the viewer
  and editor use `calibre-ebook-viewer` and `calibre-ebook-edit`.
- Main window title: `calibre — || <library name> ||`, with
  ` :: <restriction>` added inside the bars when a Virtual library is set
  (`ui.py` `set_window_title`).

None of this was checked on a running install.

## Icons

| File | Source | Licence |
|---|---|---|
| `addbooks`, `convert`, `remove`, `fetchnews`, `getbooks`, `bookdetails`, `_find` (and its copy `search`), `openfolder`, `savedisk`, `editbook`, `view`, `annotations`, `editfield`, `_sort` (and its copy `sortmenu`), `_refresh`, `addformats`, `_history`, `download`, `_bug`, `_plugin`, `_chevron`, `mark`, `preferences`, `_vl`, `allactions`, `notes`, `ai`, `sameauthor`, `sametags`, `samepub`, `detailspanel`, `covergrid`, `_clipboard`, `_library`, `fts` | Microsoft Fluent UI System Icons, from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch`; the folder name of each is in `FLUENT` in `fetch_icons.py` | MIT |
| `senddevice`, `editmeta`, `edittoc`, `_merge` (and its copy `merge`), `polish`, `quickview`, `unpack`, `autoscroll`, `reversesort`, `restart`, `advsearch`, `sameseries`, `jobs`, `coverbrowser`, `tagbrowser`, `bookshelf`, `layout` | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the `ms:` name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| `_noplugins` | `_plugin` with a diagonal stroke, drawn by `_struck()` in `fetch_icons.py` | MIT (as the base icon) |
| the arrow, word and badge variants (`matchnext`, `matchprev`, `resort`, `viewlast`, `viewformat`, `focusqv`, `focuslist`, `searchqv`, `restartdebug`, `restartnoplug`, `showmarked`, `vlquick`, `vlfromsearch`, `vlnext`, `vlprev`, `vllast`, `prevlibrary`, `addempty`, `addclipboard`, `mergekeep`, `mergeformats`, `aireadnext`, `searchbar`, `restrictcat`) | Drawn by `../action_variants.py` from the icons named in `VARIANTS` | as the base icons |
| `calibre.png` (ESC mark) | calibre's logo, `icons/calibre.png` (512 px) at the commit above, reduced in `fetch_icons.py` to a 36x36 1-bit mark: the four books lit, each book reduced on its own and kept 1 px apart from the book to its left. Guarded: a re-run keeps the committed file | GPL-3 (calibre's `COPYRIGHT`: "Files: * ... License: GPL-3"; no separate entry for `icons/`). This repository is GPL-3.0-or-later, so the combined work is distributed under GPL-3.0, and the brief for this set lists GPL-3 as compatible |

Help (F1) and Quit (Ctrl+Q) name a shared concept, so the generator draws them with the
shared renderer and no icon file is committed for them.
