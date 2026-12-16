# Sublime Merge overlay: sources and licences

Spec: `sublime_merge.yaml` (Windows set `sublime_merge_template`, Linux set
`sublime_merge_linux_template`). No macOS set: macOS apps are covered by the
automatic shortcut collection.

## Shortcuts

Sublime Merge is closed source. The default key bindings were read from the
keymap files inside the official Linux download of **build 2136**,
<https://download.sublimetext.com/sublime_merge_build_2136_x64.tar.xz> (linked
from <https://www.sublimemerge.com/download>). The archive has the keymaps of
all three platforms:

| file in `sublime_merge/Packages/` | what it binds |
|---|---|
| `Default - Merge.sublime-package` → `Default (Windows).sublime-keymap`, `Default (Linux).sublime-keymap` | the Git keys (tabs, repositories, search, navigation, staging, push and pull, merge tool) |
| `Default.sublime-package` → the same two file names | the shared text-editing keys (undo, redo, clipboard, zoom, new and close window, full screen, quit on Linux) |
| `Default.sublime-package` → `Main.sublime-menu` | the menu captions used for the labels (Go to Parent, Go to Commit Changes, Pop Stash, ...) |

The `Default - Merge` package loads after `Default`, so where both bind a key
(Ctrl+P, Ctrl+R, Ctrl+F, Ctrl+S, Ctrl+Tab, Ctrl+PgUp/PgDn, Ctrl+`), the Merge
binding is the one in effect and is the one drawn.

The official page <https://www.sublimemerge.com/docs/key_bindings> describes
the keymap format and names the files above as the place to read the
defaults; it has no table of default keys. The labels of Ctrl+1/2/3 (Locations,
Commits, Files) come from the strings "Select Locations Tab", "Select Commits
Tab", "Select Files Tab" in the build 2136 binary, in that order; the menu has
no caption for them. This order was not checked in a running app.

### Windows and Linux differ in two keys

| key | Windows | Linux |
|---|---|---|
| Ctrl+Alt+P | (not bound) | Switch repository (`quick_switch_repository`, also on Ctrl+Shift+O) |
| Ctrl+Q | `toggle_record_macro` (editor macro, not drawn) | Quit (`exit`) |

These two have `only: [linux]`. Every other drawn binding is the same on both.

### Keys with a second meaning in the merge tool

In the merge tool (`merge_mode`) Ctrl+N is Next conflict, Ctrl+Shift+N
Previous conflict, Ctrl+S and Ctrl+Shift+S Save, Ctrl+0 Merged/base toggle and
Ctrl+1/2/3 focus the left, middle and right pane. The overlay draws the meaning
outside the merge tool.

### Not drawn

- **The Ctrl+K two-key chords**: Ctrl+K, Ctrl+A (Stage all, including
  untracked files) and Ctrl+K, Ctrl+B (Toggle side bar). A keycap shows one key
  press.
- **Bare Enter, Backspace, Space, arrows, Home and End.** Their action depends
  on the focused control: stage or unstage a hunk or file, discard a hunk,
  clone, blame, expand a merge, move the onion-skin slider, or plain typing in
  the commit message. Escape carries the program mark.
- **Text-editing keys of the inherited editor package** other than the
  standard ones drawn (Ctrl+D, Ctrl+L, Ctrl+/, Ctrl+], Ctrl+G, F3, ...). They
  act only in the commit-message box and the merge tool's text view.

## Icons

Glyphs not borrowed are rendered by `fetch_icons.py` from Microsoft Fluent UI
System Icons (MIT) at the commit pinned in `../icon_fetch.py`, or from Material
Symbols (Apache-2.0, `ms:`), weight 300.

| File | Source | Licence |
|---|---|---|
| `commits.png` (Fluent `Timeline`), `files.png` (`Document Multiple`), `msghistory.png` (`Chat History`), `imagediff.png` (`Image Split`), `prevfiletab.png` / `nextfiletab.png` (`Document Arrow Left` / `Right`), `discardfile.png` (`Document Dismiss`), `useleft.png` / `useright.png` (`Arrow Circle Left` / `Right`), `newwindow.png` (`Window New`), `wrap.png` (`Text Wrap`), `fullcontext.png` (`Arrow Autofit Height`), `back.png` / `forward.png` (`Arrow Left` / `Right`), `refresh.png` (`Arrow Clockwise`) | [Microsoft Fluent UI System Icons](https://github.com/microsoft/fluentui-system-icons) | MIT |
| `locations.png` (`account_tree`), `gotohead.png` (`my_location`), `focushead.png` (`center_focus_strong`), `closewindow.png` (`tab_close`), `stagetoggle.png` (`swap_vert`), `popstash.png` (`unarchive`), `_merge.png` (`call_merge`, base of `gotoparent2.png`) | [Material Symbols](https://github.com/google/material-design-icons) | Apache-2.0 |
| `commit, push, pull, stashall, changes, branches, newbranch, newrepo, repolist, fullscreen` | copied byte for byte from `../githubdesktop/icons` (same action there) | as recorded in `../githubdesktop/SOURCES.md` (Fluent MIT / Material Apache-2.0) |
| `newtab, closetab, nexttab, prevtab, reopentab, openrepo, searchcommits, filter, detailpanel, terminalpanel, stageall, unstageall` | copied byte for byte from `../gitkraken/icons` | as recorded in `../gitkraken/SOURCES.md` (Fluent MIT / Material Apache-2.0) |
| `commandpalette.png` | copied from `../sublime/icons` (Fluent `Apps List Detail`), so both Sublime apps draw the palette the same | MIT |
| `gotobranch.png` | `branches.png` with the tag "GO" (`../action_variants.py`) | same as the base icon |
| `filterfiles.png` | `filter.png` with `files.png` as a badge | same as the base icons |
| `gotoparent.png` / `gotochild.png` | `commit.png` with a down / up triangle | same as the base icon |
| `gotoparent2.png` | `_merge.png` with a down triangle (second parent of a merge) | Apache-2.0 |
| `pullopt.png` / `pushopt.png` | `pull.png` / `push.png` with the tag "OPT" (Shift+F7 / Shift+F8 open the palette with the options) | same as the base icon |
| `sublime_merge.png` (ESC mark) | drawn by `fetch_icons.draw_mark()` | GPL-3.0-or-later (this repo) |

Keys that run the same command share a picture: Ctrl+W and Ctrl+F4 (Close
tab), Ctrl+P and Ctrl+Shift+P (Command palette), Ctrl+Shift+O and Ctrl+Alt+P
(Switch repository), F7 and Ctrl+Alt+Down (Pull), F8 and Ctrl+Alt+Up (Push
palette), F5 and Ctrl+Shift+H (Refresh). Ctrl+Y (`redo_or_repeat`) and
Ctrl+Shift+Z (`redo`) both draw the shared Redo concept, as in the Sublime Text
set.

## Program mark

The Sublime Merge logo is Sublime HQ's proprietary artwork, with no licence
that allows redistribution in this GPL-3.0-or-later repository. Simple Icons
has no Sublime Merge entry (`sublimemerge.svg` and `sublime-merge.svg` return
404 on `simple-icons/simple-icons@develop`, checked 2026-12-16; its
`sublimetext` mark is the other product and is used by `../sublime`). So the
ESC key shows a **drawn substitute**: a filled rounded tile with a merge graph
cut out of it (two branch nodes joining into one). It is drawn 1-bit at
34 x 32, the size the keycap shows it, and the spec places it 1:1
(`program_icon_region: [34, 32]`). It copies no element of Sublime HQ's art.

## Regenerate

```bash
PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/sublime_merge/fetch_icons.py
.venv/bin/python scripts/generate_app_overlays.py \
    polyhost/res/overlay_sources/sublime_merge/sublime_merge.yaml
```
