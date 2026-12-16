# Zotero overlay: sources

One spec, `zotero.yaml`, for the Zotero 7 desktop app. It writes
`zotero_template.*` (Windows, and Linux through the mapping's `linux:` branch
with `zotero_template_linux.*`, which adds Ctrl+Q). There is no macOS set: macOS
apps are covered by the automatic shortcut collection. Rebuild with
`fetch_icons.py`, then `scripts/generate_app_overlays.py` on the spec.

## Shortcuts

- **Source code:** `https://github.com/zotero/zotero`, tag `7.0.32`, commit
  `188c54c186fbbaa6889145986d43ba64160a44fa` (AGPL-3.0):
  - `chrome/content/zotero/zoteroPane.xhtml`: the `<key>` elements of
    `mainKeyset` (close, quit, import, import from clipboard, copy citation,
    copy bibliography, advanced search) and `editMenuKeys` (undo, redo, cut,
    copy, paste, delete, select all, switch text direction, find, find again,
    find previous, F3 / Shift+F3).
  - `chrome/content/zotero/platformKeys.js`: redo is Ctrl+Y on Windows and
    Ctrl+Shift+Z on Linux; Ctrl+Q (quit) is disabled on Windows.
  - `chrome/locale/en-US/zotero/standalone.dtd`: the letters of those keys
    (`closeCmd.key` W, `importCmd.key` I, `quitApplicationCmdMac.key` Q).
  - `defaults/preferences/zotero.js` (`extensions.zotero.keys.*`) and
    `ZoteroPane.handleKeyPress` in `chrome/content/zotero/zoteroPane.js`: the
    Ctrl+Shift keys S, N, O, L, K, A, C, Y, R and `` ` ``.
  - `captureKeyDown` in `zoteroPane.js`: Ctrl+W (close tab), Ctrl+Shift+T
    (reopen closed tab), Ctrl+PgUp / PgDn, Ctrl+Tab / Ctrl+Shift+Tab,
    Ctrl+1..8 (tab N), Ctrl+9 (last tab).
  - `standalone.js` `onGoMenuOpen`: Alt+Left / Alt+Right (back / forward).
  - `elements/itemTreeMenuBar.js` `setItemTreeSortKeys`: Alt+1..9, Alt+0 sort
    the item list by column 1..10.
  - `itemTree.jsx`: 1..9 toggle coloured tag N, 0 removes coloured tags, `+`
    expands and `-` collapses all rows. `collectionTree.jsx`: F2 renames a
    collection (not on macOS).
- **Reader** (`zotero/reader`, commit `7f32b0ef732c61aa47ed670e4bc3513c9b6f9709`,
  the submodule commit of tag 7.0.32): `src/common/keyboard-manager.js` (find,
  find next / previous, go to page, print, zoom, back / forward, Alt+1..8
  tools) and `src/pdf/pdf-view.js` (Ctrl+Alt+1..5 annotation from the
  selection, Alt+Shift+arrows resize a highlight).
- **Note editor** (`zotero/note-editor`, commit
  `cd609cafd3049f4d922c891641ffc7a76eb8ccdf`, the submodule commit of tag
  7.0.32): `src/core/keymap.js`.
- **Official page:** `https://www.zotero.org/support/kb/keyboard_shortcuts`
  (read 2026-12-16). Used for the list; each key was checked against the code
  above. Differences, where the code is drawn:
  - The page lists Ctrl+Shift+T as "Toggle Tag Selector". In 7.0.32 it reopens
    the last closed tab (`captureKeyDown`); nothing binds the tag selector.
  - The page lists note headings as Shift+Alt+1..6. The note editor binds
    Ctrl+Shift+1..6, Ctrl+Shift+0 (paragraph), Ctrl+Shift+8 / 9 (lists).
  - The page lists Zotero 8 reader keys (S, H, R, L, U, Read Aloud, Ctrl+;)
    that are not in 7.0.32.
- **Process names:** not checked on a running install. Windows `zotero.exe`
  (`app/build.sh` copies it under that name). Linux: the launcher script
  `zotero` starts `zotero-bin`; the Flatpak id is `org.zotero.Zotero`.

### Library window against the reader

The library, the reader tabs and the note editor are one window and one
process, so one overlay covers them. A reader key is drawn only where the
library window does not use the same key for a different action.

Drawn from the reader: Ctrl+Alt+1..5 (highlight, underline, note, text and
image annotation from the selection), Ctrl+Alt+G (go to page), Ctrl+P (print),
Ctrl+= / Ctrl+- / Ctrl+0 (zoom), Alt+Left / Alt+Right (back / forward) and
Alt+Shift+Left / Right / Up (resize the selected highlight). Ctrl+F, Ctrl+G,
Ctrl+Shift+G, Ctrl+A, Ctrl+Z, Ctrl+Shift+Z and Del do the same thing in both.

Not drawn:

- Alt+1..8 (reader annotation tools): Alt+1..0 sorts the item list.
- Bare 1..8 (reader annotation colour): 1..9 toggle a coloured tag.
- Home, End, PgUp, PgDn, Space and the arrows: they move in the item list.
- Alt+Up / Alt+Down: previous / next page in the reader, but join the block
  above / below in the note editor.
- Ctrl+[ / Ctrl+]: back / forward in the reader on Linux, but outdent in the
  note editor.
- Alt+Shift+Down: the 7.0.32 code tests `Cmd-Shift-ArrowDown` on Windows and
  Linux (`pdf-view.js`), so the key does nothing there.
- Shift+Enter, Ctrl+Enter (line break in a note, save a field) and Tab: not
  shortcuts for one action.
- ESC (deselect in the reader, close a popup), which holds the program mark.

## Icons

| File | Source | Licence |
|---|---|---|
| `findnext`, `findprev`, `heading1`..`heading6`, `expandall`, `collapseall` | Copied from `../jupyter/icons/`; sources in `../jupyter/SOURCES.md` | as listed there |
| `highlighter`, `underline`, `popupnote`, `typewriter`, `areaselect`, `gotopage` | Copied from `../okular/icons/`; sources in `../okular/SOURCES.md` | as listed there |
| `rename`, `trash`, `link`, `_tabbase`, `_dismiss`, `reopentab`, `back`, `forward`, `zoomreset` | Microsoft Fluent UI System Icons (`Rename`, `Delete`, `Link`, `Tab Desktop`, `Dismiss`, `Tab Desktop Arrow Clockwise`, `Arrow Left`, `Arrow Right`, `Ratio One To One`), from `https://github.com/microsoft/fluentui-system-icons` at the commit `icon_fetch.py` pins | MIT |
| every other single icon | Material Symbols, from `https://github.com/google/material-design-icons` at the commit `material_symbols.py` pins, through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| `tab1`..`tab8`, `lasttab`, `nexttab`, `prevtab`, `closetab`, `tag1`..`tag9`, `sortcol1`..`sortcol10`, `trashnow`, `copycite`, `copybib`, `pasteplain`, `insertcite`, `annunderline`, `resizeleft`, `resizeright`, `resizeup` | Drawn by `../action_variants.py` from the base icon named in `VARIANTS` (a number, word or arrow added) | as the base icon |
| `zotero.png` (ESC mark) | Simple Icons `zotero` (`https://github.com/simple-icons/simple-icons/blob/develop/icons/zotero.svg`), rendered by `../brand_marks.py` | Artwork CC0-1.0 |

Undo, Redo, Cut, Copy, Paste, Select all, Find, Print, Quit, Zoom in, Zoom out,
Bold, Italic, Underline and Paragraph name a shared concept, so the generator
draws them with the shared renderer and no icon file is committed for them.

### ESC mark

Zotero's code is AGPL-3.0, and `COPYING` says "The Zotero name is a registered
trademark of the Corporation for Digital Scholarship". The logo files in the
repository (`chrome/skin/default/zotero/zotero-z-*.svg`) are not used: the
licence list this repository accepts does not include AGPL-3.0. The mark is the
Simple Icons `zotero` glyph instead, the red "Z" of Zotero's brand page
(`https://www.zotero.org/support/brand`, which Simple Icons names as its
source). Simple Icons publishes the artwork under CC0-1.0, which gives no
trademark rights. The basis for showing it is nominative use: the keycap
identifies the Zotero window the overlay is for, with no product of its own and
no endorsement implied. Zotero's trademark terms
(`https://www.zotero.org/support/terms/trademark`) forbid use "in connection with
any product or service that is not affiliated with the Corporation, in any
manner that is likely to cause confusion among Zotero users"; the brand page
says "Feel free to use Zotero artwork to promote Zotero".
