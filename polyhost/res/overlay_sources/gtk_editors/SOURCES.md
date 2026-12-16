# GNOME Text Editor, gedit and Geany overlays: sources

Three overlay sets for three Linux text editors, one per program, with one
shared icon folder. An action that two or three of the programs have is drawn
with the same icon file in each set.

| spec | output | platforms | keys + ESC mark |
|---|---|---|---|
| `gnome_text_editor.yaml` | `gnome_text_editor_template.mods.png`, `.combo` | Linux | 72 + mark |
| `gedit.yaml` | `gedit_template.mods.png`, `.combo`, `.extra` | Linux, Windows | 69 + mark |
| `geany.yaml` | `geany_template.mods.png`, `.combo` | Linux, Windows | 96 + mark |

Regenerate:

```bash
PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/gtk_editors/fetch_icons.py
for s in gnome_text_editor gedit geany; do
  .venv/bin/python scripts/generate_app_overlays.py \
      polyhost/res/overlay_sources/gtk_editors/$s.yaml --preview /tmp/${s}_preview
done
```

A second run of `fetch_icons.py` and the generator changes no bytes (checked
on 2026-12-16 with sha256 over `icons/` and the seven overlay PNGs).

## Where the keys come from

All three are read from the program's own source at its newest release tag.
Each spec header lists the files, and the keys it leaves out with the reason.

| program | release | commit | files |
|---|---|---|---|
| GNOME Text Editor | 51.0 | `0eda8f023bc3a60256c1c1f064beced1805a3847` | [`src/editor-application.c`](https://github.com/GNOME/gnome-text-editor/blob/0eda8f023bc3a60256c1c1f064beced1805a3847/src/editor-application.c) (`gtk_application_set_accels_for_action`), [`src/editor-window.c`](https://github.com/GNOME/gnome-text-editor/blob/0eda8f023bc3a60256c1c1f064beced1805a3847/src/editor-window.c), `src/editor-page.c`, `src/editor-source-view.c`, `src/editor-search-entry.c` (`gtk_widget_class_add_binding_action`), `src/editor-window.ui` (`GtkShortcut`), checked against the shortcuts dialog [`src/shortcuts-dialog.ui`](https://github.com/GNOME/gnome-text-editor/blob/0eda8f023bc3a60256c1c1f064beced1805a3847/src/shortcuts-dialog.ui) |
| gedit | 51.1 | `76b8d9ad35c1daf402d2aae04d1b16e7455fc091` | [`gedit/gedit-app.c`](https://gitlab.gnome.org/World/gedit/gedit/-/blob/76b8d9ad35c1daf402d2aae04d1b16e7455fc091/gedit/gedit-app.c) (`add_accelerator`), `gedit/gedit-view.c`, `gedit/gedit-notebook.c`, `plugins/spell/gedit-spell-app-activatable.c`, `plugins/textsize/gedit-text-size-app-activatable.c`, the default plugin list in `data/meson.build` (`ACTIVE_PLUGINS`), checked against the shortcuts window [`gedit/resources/gtk/help-overlay.ui`](https://gitlab.gnome.org/World/gedit/gedit/-/blob/76b8d9ad35c1daf402d2aae04d1b16e7455fc091/gedit/resources/gtk/help-overlay.ui) and `gedit/resources/gtk/menus-common.ui` |
| Geany | 2.1.0 | `cb5ff3cf0b63971010e60ea2feedd1a0181c1ace` | [`src/keybindings.c`](https://github.com/geany/geany/blob/cb5ff3cf0b63971010e60ea2feedd1a0181c1ace/src/keybindings.c) (`init_default_kb()`, `check_fixed_kb()`, `check_menu_key()`, `keybindings_check_event()`), and the manual [`doc/geany.txt`](https://github.com/geany/geany/blob/cb5ff3cf0b63971010e60ea2feedd1a0181c1ace/doc/geany.txt), *Scintilla keyboard commands* |
| GtkSourceView | 5.22.1 | `cbd2148414f986419d568c817ccd9efd9b34cb2a` | [`gtksourceview/gtksourceview.c`](https://gitlab.gnome.org/GNOME/gtksourceview/-/blob/cbd2148414f986419d568c817ccd9efd9b34cb2a/gtksourceview/gtksourceview.c) (`gtk_source_view_class_init`): Alt+arrows, Alt+Shift+arrows, Ctrl+%, Ctrl+Shift+A / X, used by GNOME Text Editor; gedit lists the same keys in its shortcuts window |

The official help pages agree where they name a key, with one exception:
- GNOME Text Editor help ([help.gnome.org](https://help.gnome.org/users/gnome-text-editor/stable/),
  `help/C/*.page` in the repository) names Ctrl+O, Ctrl+K, Ctrl+F and Ctrl+H as
  the source does. Its page *Create a new document* says Ctrl+N; the 51.0 source
  binds Ctrl+N to *New window* and Ctrl+T to *New document*, and the shortcuts
  dialog says the same. The overlay follows the source.
- gedit help ([help.gnome.org/users/gedit](https://help.gnome.org/users/gedit/stable/),
  `help/C/*.page`): Ctrl+Alt+Page Up / Page Down, Alt+1..9, Ctrl+Plus / Minus /
  0, Ctrl+Shift+Z and the plugin keys, as in the source.
- Geany manual ([geany.org/manual](https://www.geany.org/manual/current/index.html#keybindings)):
  the *Keybindings* tables are generated from the same defaults.

Keyboard conventions:
- A shifted character is drawn where a US layout types it: `?` = Shift+/,
  `%` = Shift+5, `~` = Shift+`, `+` = Shift+=.
- gedit binds Ctrl+Plus only; GTK 3 matches it when Ctrl+Shift+= is pressed, so
  it is drawn on Ctrl+Shift+=. GNOME Text Editor binds Ctrl+= as well, so it is
  drawn on Ctrl+=. Geany compares modifiers exactly, so its Ctrl+Plus does not
  fire on a US layout and is not drawn (geany.yaml header).
- gedit Ctrl+F1 and Ctrl+? open the shortcuts window: GTK 3's `GtkApplication`
  sets both accelerators when an application ships `gtk/help-overlay.ui`.

## Icons

Every icon is in `icons/`, rebuilt by `fetch_icons.py`.

**Fetched** through `icon_fetch` at its pinned commits:
[Microsoft Fluent UI System Icons](https://github.com/microsoft/fluentui-system-icons)
(MIT) and [Google Material Symbols](https://github.com/google/material-design-icons)
(Apache-2.0, compatible with this repository's GPL-3.0-or-later). The script's
`FLUENT` and `HELPERS` tables name each glyph; `ms:` is Material Symbols.

| file | action(s) | source |
|---|---|---|
| `newwindow.png` | New window | Fluent `Window New` (as nautilus) |
| `movetowindow.png` | Move document to new window | Fluent `Window Arrow Up` |
| `finddoc.png` | Find document by name | Fluent `Document Search` |
| `saveall.png` | Save all | Fluent `Save Multiple` |
| `closeall.png` | Close all | Fluent `Dismiss Square Multiple` |
| `restoretab.png` | Restore closed tab / document | Fluent `History` (as nautilus) |
| `prevtab.png`, `nexttab.png` | Previous / next tab or document | Fluent `Arrow Previous` / `Arrow Next` (as nautilus) |
| `movetableft.png`, `movetabright.png` | Move tab / document left / right | Fluent `Chevron Double Left` / `Right` (as nautilus) |
| `tab.png` | base of `tab1..tab9`, `lasttab` | Fluent `Tab` |
| `lastused.png` | Last used document (Geany) | Fluent `Tab Desktop Arrow Clockwise` |
| `tabgroup.png` | New tab group (gedit) | Fluent `Split Vertical` |
| `openselected.png` | Open selected file (Geany) | Material `file_open` |
| `properties.png` | File properties (Geany) | Fluent `Info` |
| `sidepanel.png`, `proppanel.png`, `bottompanel.png` | Side panel, document properties panel, bottom panel | Fluent `Panel Left` / `Panel Right` / `Panel Bottom` |
| `menu.png` | Main menu (F10) | Fluent `Navigation` (as nautilus) |
| `contextmenu.png` | Context menu (Shift+F10) | Material `menu_open` |
| `shortcuts.png` | Keyboard shortcuts | Fluent `Keyboard` (as nautilus) |
| `duplicateline.png` | Duplicate line | Fluent `Row Triple` (as notepadpp) |
| `emoji.png` | Insert emoji | Fluent `Emoji` |
| `upper.png`, `lower.png` | Uppercase / lowercase (gedit) | Fluent `Text Case Uppercase` / `Lowercase` |
| `incnum.png`, `decnum.png` | Increment / decrement number | Material `exposure_plus_1` / `exposure_neg_1` |
| `deselect.png` | Unselect all (gedit) | Material `deselect` |
| `reflow.png` | Reflow lines (Geany) | Material `wrap_text` |
| `insertdate.png` | Insert date (Geany) | Fluent `Calendar Date` |
| `spellcheck.png` | Check spelling (gedit) | Fluent `Text Proofing Tools` |
| `caret.png` | Caret browsing (F7) | Material `text_select_end` |
| `matchbracket.png` | Matching bracket / brace | Fluent `Braces` |
| `clearhighlight.png` | Clear highlight (gedit) | Fluent `Eraser` |
| `markall.png` | Mark all (Geany) | Fluent `Highlight` |
| `findfiles.png` | Find in files (Geany) | Fluent `Folder Search` |
| `findusage.png` | Find usage (Geany) | Material `manage_search` |
| `navback.png`, `navfwd.png` | Navigate back / forward (Geany) | Fluent `Arrow Left` / `Arrow Right` (as nautilus) |
| `doctop.png`, `docend.png` | Document start / end (Ctrl+Home / End) | Material `vertical_align_top` / `vertical_align_bottom` |
| `viewtop.png`, `viewend.png` | Scroll the view to the start / end | Fluent `Arrow Autofit Up` / `Down` |
| `scrollup.png`, `scrolldown.png` | Scroll the view one line | Material `keyboard_double_arrow_up` / `down` |
| `scrolltoline.png` | Scroll to current line (Geany) | Material `center_focus_strong` |
| `wordpartprev.png`, `wordpartnext.png` | Previous / next word part (Geany) | Material `text_select_move_back_word` / `forward_word` |
| `delwordleft.png` | Delete to word start | Material `backspace` |
| `focuseditor.png`, `focusscribble.png`, `focusvte.png` | Switch to editor / scribble / terminal (Geany) | Material `edit_document`, Fluent `Note`, Fluent `Window Console` |
| `compile.png`, `run.png` | Compile, Run (Geany) | Fluent `Code`, Fluent `Play` |
| `copy.png`, `cut.png`, `search.png`, `searchsquare.png`, `bookmark.png`, `selectbase.png`, `wordbase.png`, `paragraph.png`, `syncbase.png`, `function.png` | bases for the variants below only | Fluent `Copy`, `Cut`, `Search`, `Search Square`, `Bookmark`, `Text Paragraph`, `Arrow Sync`; Material `select`, `match_word`, `function` |

**Copied** byte for byte from the JetBrains set (`../jetbrains/icons/`, see
`../jetbrains/SOURCES.md`), so the same action draws the same cell:

| file | action(s) | source |
|---|---|---|
| `deleteline.png` | Delete line | Fluent `Delete Lines` (MIT) |
| `moveline_up.png`, `moveline_down.png` | Move line up / down | Fluent `Text Align Left` (MIT) + drawn arrow |
| `paraminfo.png` | Show calltip (Geany) | Fluent `Braces Variable` (MIT) |
| `completion.png` | Complete word (Geany) | Fluent `Sparkle` (MIT) |
| `build.png` | Build (Geany F9) | Fluent `Toolbox` (MIT) |

**Variants** drawn by `fetch_icons.py` from the icons above (same licences as
their base):

| file | action | recipe |
|---|---|---|
| `copyall.png` | Copy all (GNOME Text Editor) | `copy.png` + tag "ALL" |
| `copyline.png`, `cutline.png` | Copy / cut line (Geany) | `copy.png` / `cut.png` + tag "LN" |
| `selword.png`, `selline.png`, `selpara.png` | Select word / line / paragraph | `selectbase.png` + tag "WD" / "LN" / "¶" |
| `findprev.png` | Find previous | `searchsquare.png` (the shared *find next* glyph) mirrored in place |
| `focussearch.png` | Switch to search bar (Geany F7) | `search.png` + tag "BAR" |
| `delwordright.png` | Delete to word end | `delwordleft.png` mirrored in place |
| `dellinestart.png`, `dellineend.png` | Delete to line start / end (Geany) | backspace / mirrored + tag "LN" |
| `delparastart.png`, `delparaend.png` | Delete to paragraph start / end (GNOME Text Editor) | backspace / mirrored + tag "¶" |
| `movewordleft.png`, `movewordright.png` | Move word left / right | `wordbase.png` + arrow |
| `paraprev.png`, `paranext.png` | Previous / next paragraph | `paragraph.png` + arrow |
| `pageup.png`, `pagedown.png` | Scroll the view one page | `scrollup.png` / `scrolldown.png` + tag "PG" |
| `prevmarker.png`, `nextmarker.png` | Previous / next marker (Geany) | `bookmark.png` + arrow |
| `tabgroupprev.png`, `tabgroupnext.png` | Previous / next tab group (gedit) | `tabgroup.png` + arrow |
| `tab1.png` .. `tab9.png` | Tab / document 1..9 (Alt+1..9) | `tab.png` + digit, `number_badge` |
| `lasttab.png` | Last document (Geany Alt+0) | `tab.png` + tag "END" |
| `reloadsymbols.png` | Reload symbol list (Geany) | `syncbase.png` + tag "SYM" |
| `makeall.png`, `maketarget.png`, `makeobject.png` | Make all / custom target / object (Geany) | `build.png` + "ALL" / "TGT", `compile.png` + "OBJ" |
| `finddocusage.png` | Find document usage (Geany) | `findusage.png` + tag "DOC" |
| `gotodef.png`, `gotodecl.png` | Go to symbol definition / declaration (Geany) | `function.png` + tag "DEF" / "DCL" |

**Shared concepts.** A binding whose label names a concept of the host's
shortcut lexicon (Copy, Save, Find next, Zoom in, ...), or that sets
`concept:` (Preferences = `settings`, Go to line = `go to`, Toggle comment =
`comment`, Increase / Decrease indent = `indent` / `outdent`, Invert / Toggle
case = `change case`, Toggle marker = `bookmark`), is drawn by the shared
renderer, not from `icons/`.

## ESC marks

Each mark is the program's own icon. A logo file in the project's repository
with no licence of its own is under the project's licence; each project allows
GPL-3.0-or-later (this repository's licence).

| file | program | source | licence | conversion |
|---|---|---|---|---|
| `gnome_text_editor.png` | GNOME Text Editor | [`data/icons/org.gnome.TextEditor.svg`](https://github.com/GNOME/gnome-text-editor/blob/0eda8f023bc3a60256c1c1f064beced1805a3847/data/icons/org.gnome.TextEditor.svg) at 51.0, rendered at 256 px | GPL-3.0-or-later (source headers "either version 3 of the License, or (at your option) any later version"; metainfo `project_license` GPL-3.0-or-later) | `bright`, threshold 170: the white page lit, the pencil dark |
| `gedit.png` | gedit | [`data/icons/org.gnome.gedit-symbolic.svg`](https://gitlab.gnome.org/World/gedit/gedit/-/blob/76b8d9ad35c1daf402d2aae04d1b16e7455fc091/data/icons/org.gnome.gedit-symbolic.svg) at 51.1, `program_marks.pictogram_mark` at 36x36 | GPL-2.0-or-later (source headers "version 2 of the License, or (at your option) any later version"; metainfo `GPL-2.0+`) | `alpha`, placed 1:1 |
| `geany.png` | Geany | [`icons/scalable/geany.svg`](https://github.com/geany/geany/blob/cb5ff3cf0b63971010e60ea2feedd1a0181c1ace/icons/scalable/geany.svg) at 2.1.0, rendered at 256 px | GPL-2.0-or-later (README: "either version 2 of the License, or (at your option) any later version"; the icon is by Sebastian Kraft, THANKS) | `bright`, threshold 170: the lamp's outline and face |

GNOME Text Editor's own symbolic icon was not used: at keycap size it is the
same outlined page with a pencil as gedit's symbolic icon, so the two marks
could not be told apart. Its colour icon reduced to 1 bit is a filled page,
which differs from gedit's outline.

The marks are guarded in `fetch_icons.py`: a committed file is left as it is.
Delete one to fetch it again.

## Process names (for the mapping entry)

| program | Linux | Windows |
|---|---|---|
| GNOME Text Editor | executable and X11 WM_CLASS `gnome-text-editor` (`src/meson.build`, desktop file `Exec=gnome-text-editor`); application id and Flatpak id `org.gnome.TextEditor`, which Wayland reports as the app id | none (no Windows build) |
| gedit | executable and WM_CLASS `gedit` (`gedit/meson.build`, `Exec=gedit`); application id and Flatpak id `org.gnome.gedit` (`gedit/gedit.c`) | `gedit.exe` (`gedit/gedit-app-win32.c`; MSYS2 builds) |
| Geany | executable and WM_CLASS `geany` (`meson.build`, `Exec=geany`); Flatpak id `org.geany.Geany` (Flathub). Geany is not a `GtkApplication`, so Wayland should report the program name `geany` | `geany.exe` (`geany.nsi.in`, `geany.exe.manifest`) |

None of these names was measured on an install with the host's window reader.
