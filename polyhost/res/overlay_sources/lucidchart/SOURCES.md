# Lucidchart overlays: sources

`lucidchart.yaml` is rendered by `scripts/generate_app_overlays.py`;
`fetch_icons.py` rebuilds `icons/` (run it with `PYTHONPATH=.` from the repo
root).

| Set | For |
|---|---|
| `lucidchart_template` (3 files), `_mac` (3 files) | a browser tab on the Lucidchart editor, `lucid.app/lucidchart/<id>/edit` |

Lucidchart runs in a browser. Lucidspark boards (`lucid.app/lucidspark/...`)
have other tool keys and keep the browser set.

## Shortcut reference

Lucid's help article "Make Lucid documents more accessible", section "Use
keyboard and canvas navigation shortcuts",
<https://help.lucid.co/hc/en-us/articles/18956546325140-Make-Lucid-documents-more-accessible>
(updated 2026-11-20, read 2026-12-16 through the Help Center API). The article
links the Lucid Community post "List of available keyboard shortcuts in Lucid",
<https://community.lucid.co/product-questions-3/list-of-available-keyboard-shortcuts-in-lucid-11502>,
which has the same table. Lucid has no separate "Keyboard shortcuts in
Lucidchart" article any more (the help search returns none). The table has a
Mac and a PC column; where the Mac column says Command, the binding uses
`CMDCTRL`.

Differences between the columns, drawn per platform:

| Action | PC | Mac |
|---|---|---|
| Show/hide panels | Ctrl+Shift+F | Option+Shift+F |
| Delete selection | Backspace | Backspace or Delete (both drawn) |
| Move floating panel | Shift+Ctrl+Alt+M | Shift+Ctrl+Option+M (real Ctrl) |

Left out:

- Rows marked "(Lucidspark)": H, N, S, R, O, M as magic shape, L, P, E,
  Ctrl+U underline, Ctrl+Shift+S strikethrough (in Lucidchart Ctrl+Shift+S is
  Save as copy, which is drawn).
- Ctrl+Shift+P (Publish online): Firefox keeps Ctrl+Shift+P (Cmd+Shift+P) for a
  private window, so the page never receives it there.
- X ("Expand"): the article does not say what it expands.
- Sticky-note, mind-map and presentation rows (Enter, Tab, Shift+Enter,
  Shift+Tab, -, arrows): their meaning depends on the selected object. The
  arrows are drawn as "move selected objects", Ctrl+arrows as "align objects
  directionally" (in canvas navigation mode they select the closest object).
- Tab / Shift+Tab / Enter / Shift+Enter of canvas navigation mode: they move
  focus only after Ctrl+Alt+K.
- Shift+Enter (carriage return while typing), mouse actions (Ctrl+click, drag
  with Shift or Alt, Space+drag).
- Esc (select tool, deselect all) shows the program mark. V (also select tool)
  is drawn.

Browser-reserved chords (Chromium `kReservedCommandIds`: Ctrl+N/T/W/Q,
Ctrl+Shift+N/T/W/Q, Ctrl+Tab, Ctrl+PgUp/PgDn, Ctrl+F4; Firefox Ctrl+Shift+P):
only Ctrl+Shift+P is in Lucid's list; it is left out (above).

## Icons

| File | Source | Licence |
|---|---|---|
| `text`, `frame`, `duplicate`, `group`, `ungroup`, `tofront`, `toback` | byte copies of `../figma/icons/` (see `../figma/SOURCES.md`) | MIT |
| `forward`, `backward`, `findreplace`, `nudgeup/down/left/right`, `alignleft/right/top/bottom`, `fontinc`, `fontdec`, `zoom100`, `shortcuts`, `selnext`, `selprev` | byte copies of `../penpot/icons/` (see `../penpot/SOURCES.md`) | MIT / Apache-2.0 |
| `shapes` (Shapes), `cursorchat` (Chat), `nextpage` (Document Arrow Down), `prevpage` (Document Arrow Up), `share` (Share), `ai` (Sparkle), `link` (Link), `savecopy` (Save Copy), `download` (Arrow Download), `embed` (Code), `addcomment` (Comment Add), `copystyle` (Paint Brush Arrow Up), `pastestyle` (Paint Brush Arrow Down), `_find` (Search) | Microsoft Fluent UI System Icons, <https://github.com/microsoft/fluentui-system-icons> at the commit pinned in `../icon_fetch.py` | MIT |
| `select` (arrow_selector_tool), `laser` (stylus_laser_pointer), `edittext` (edit_note), `canvasmenu` (menu_open), `panels` (view_sidebar), `freehand` (lasso_select), `canvasnav` (accessibility_new), `movepanel` (open_with) | Google Material Symbols, weight 300, through `../icon_fetch.py` | Apache-2.0 |
| `findnext`, `findprev` | `_find` with a down / up triangle (`action_variants.arrowed`) | MIT |
| `lucid` (ESC mark) | Lucid logo from Simple Icons, <https://github.com/simple-icons/simple-icons/blob/develop/icons/lucid.svg> | CC0-1.0 artwork; nominative use (`../brand_marks.py`) |

The ESC mark is the Lucid company logo, which Lucid also shows in the
Lucidchart editor. Simple Icons publishes the drawing under CC0-1.0 (source
<https://lucid.co/brand>); Simple Icons has no separate Lucidchart product mark.
The mark names the application's maker and implies no endorsement.
