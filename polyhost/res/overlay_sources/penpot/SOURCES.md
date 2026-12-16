# Penpot overlays: sources

`penpot.yaml` is rendered by `scripts/generate_app_overlays.py`;
`fetch_icons.py` rebuilds `icons/` (run it with `PYTHONPATH=.` from the repo
root).

| Set | For |
|---|---|
| `penpot_template` (3 files), `_mac` (4 files) | a browser tab on the Penpot workspace (design editor), `design.penpot.app/#/workspace...` |

Penpot is a web app (penpot/penpot, MPL-2.0). The workspace (editor), the
dashboard and the view mode have different keys; this set draws the workspace
only. The dashboard (`#/dashboard/...`) and the view mode (`#/view/...`) keep
the browser set. Self-hosted instances run on any host name, so only
design.penpot.app can be gated by URL.

## Shortcut reference

- Source, the authority: <https://github.com/penpot/penpot/blob/d6c1181327e63eddfb2bbad0dac4790fe34cbec2/frontend/src/app/main/data/workspace/shortcuts.cljs>
  and <https://github.com/penpot/penpot/blob/d6c1181327e63eddfb2bbad0dac4790fe34cbec2/frontend/src/app/main/data/workspace/text/shortcuts.cljs>
  (main branch, commit d6c11813, read 2026-12-16). `ds/c-mod` in
  `frontend/src/app/main/data/shortcuts.cljs` writes `command+` on macOS and
  `ctrl+` elsewhere, so those bindings use `CMDCTRL`; `ds/a-mod` is `alt+` on
  every OS.
- Help page: <https://help.penpot.app/user-guide/first-steps/shortcuts/>
  (the old URL `/user-guide/shortcuts/` now returns an empty page), read
  2026-12-16. It agrees with the source except where noted below.

Where the help page and the source disagree, the source is drawn:

| Action | Help page | Source (drawn) |
|---|---|---|
| Flip horizontal | Ctrl+H | Shift+H (Ctrl+H is Find and replace) |
| Flip vertical | Ctrl+V | Shift+V (Ctrl+V is Paste) |
| Reset zoom / fit all / zoom to selected on macOS | ⌘⇧0 / ⌘⇧1 / ⌘⇧2 | Shift+0 / 1 / 2 on every OS |
| View mode inspect | G then H | G then I |

Left out:

- Two-key sequences G then V / I / C / D (view mode, inspect, comments,
  dashboard): one key cannot show them, and G alone does nothing.
- Shift+L: the source binds it to two actions, "Arrow" (`draw-arrow`) and
  "Lock proportions" (`toggle-lock-size`). The help page lists only Lock
  proportions, so that is drawn. Which one Penpot runs was not tested.
- Alt pressed alone (start/stop measurement); the `.` key, which does the same,
  is drawn.
- Esc (cancel) shows the program mark.
- Mouse actions (Ctrl+scroll, Alt+click in the layers panel).
- The path editor keys (P, J, X, C, M, K, Ctrl+J while a path is being edited):
  they reuse letters of the main tools and would hide them.

Browser-reserved chords (Chromium `kReservedCommandIds`: Ctrl+N/T/W/Q,
Ctrl+Shift+N/T/W/Q, Ctrl+Tab, Ctrl+PgUp/PgDn, Ctrl+F4; Firefox Ctrl+Shift+P):
Penpot binds none of them, so nothing is left out for that reason.

## Icons

| File | Source | Licence |
|---|---|---|
| `move`, `rectangle`, `ellipse`, `line`, `pen`, `text`, `comment`, `eyedropper`, `frame`, `scale`, `pencil`, `rulers`, `zoomfit`, `zoomsel`, `tofront`, `toback`, `mask`, `export`, `component`, `detach`, `copyprops`, `pasteprops`, `frameselection`, `placeimage`, `pasteoversel`, `ungroup`, `rename`, `strikethrough`, `duplicate`, `group` | byte copies of `../figma/icons/` (see `../figma/SOURCES.md`: Fluent UI System Icons, Material Symbols, drawn glyphs) | MIT / Apache-2.0 / this repo |
| `shortcuts` (Keyboard), `measure` (Arrow Autofit Width), `selnext` (Arrow Next), `selprev` (Arrow Previous), `selparent` (Arrow Curve Up Left), `flipv` (Flip Vertical), `fliph` (Flip Horizontal), `thumbnail` (Image), `zoom100` (Ratio One To One), `alignleft`, `alignright`, `aligntop`, `alignbottom`, `alignhcenter`, `alignvcenter` (Align Left/Right/Top/Bottom/Center Horizontal/Center Vertical), `clearundo` (History Dismiss), `assets` (Library), `colorpalette` (Color), `textpalette` (Text Font), `theme` (Dark Theme), `copylink` (Link), `gridlayout` (Grid), `hide` (Eye Off), `lock` (Lock Closed), `commentsoff` (Comment Off), `fontinc` (Font Increase), `fontdec` (Font Decrease), `history` (History), `plugins` (Puzzle Piece), `union`, `subtract`, `intersect`, `exclude` (Shape Union/Subtract/Intersect/Exclude), `_pin` (Pin) | Microsoft Fluent UI System Icons, <https://github.com/microsoft/fluentui-system-icons> at the commit pinned in `../icon_fetch.py` | MIT |
| `focus` (center_focus_strong), `lensin` (zoom_in_map), `lensout` (zoom_out_map), `opacity`, `pixelgrid` (grid_4x4), `hideui` (left_panel_close), `startedit` (edit_square), `nudgeup/down/left/right` (arrow_upward/downward/back/forward), `fastup/down/left/right` (keyboard_double_arrow_*), `flexlayout` (view_week), `lockratio` (aspect_ratio), `layers`, `findreplace` (find_replace), `guides` (grid_guides), `dynalign` (auto_fix_normal), `forward` (flip_to_front), `backward` (flip_to_back), `distributeh` (horizontal_distribute), `distributev` (vertical_distribute) | Google Material Symbols, weight 300, through `../icon_fetch.py` | Apache-2.0 |
| `opacity1` ... `opacity0` | `opacity` with the percentage 10 ... 100 (`action_variants.tagged`) | as above |
| `snappixel`, `snapguides`, `snapruler` | `pixelgrid` / `guides` / `rulers` with `_pin` (`action_variants.combined`) | as above |
| `unmask` | `mask` with a diagonal stroke (`dcc_glyphs.slashed`) | as above |
| `penpot` (ESC mark) | Penpot logo from Simple Icons, <https://github.com/simple-icons/simple-icons/blob/develop/icons/penpot.svg> | CC0-1.0 artwork; nominative use (`../brand_marks.py`) |

The ESC mark is Penpot's own logo. Simple Icons publishes the drawing under
CC0-1.0, which this GPL-3.0-or-later repository may ship; the Penpot repository
itself is MPL-2.0, which is also compatible. The mark names the application the
set is for and implies no endorsement.
