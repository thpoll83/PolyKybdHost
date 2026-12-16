# Onshape overlays: sources

`onshape.yaml` is rendered by `scripts/generate_app_overlays.py`;
`fetch_icons.py` rebuilds `icons/` (run it with `PYTHONPATH=.` from the repo
root).

| Set | For |
|---|---|
| `onshape_template` (2 files), `_mac` (3 files) | a browser tab on an Onshape document, `cad.onshape.com/documents/...` |

Onshape runs in a browser. The set draws the Part Studio keys (General, Part
Studio, 3D View and Sketch). An Assembly, a Feature Studio or a Drawing tab of
the same document has the same URL form, so these keys also show there; the
URL does not name the tab type.

## Shortcut reference

<https://cad.onshape.com/help/Content/shortcut_keys.htm>, "Keyboard Shortcuts
and Hotkeys", read 2026-12-16 (page "Last Updated: December 11, 2026"). Onshape
writes "ctrl/⌘" for copy, paste, undo, so those use `CMDCTRL`. Redo is written
"ctrl+y / shift+⌘+z": Ctrl+Y on Windows/Linux, Cmd+Shift+Z on macOS. Keys
written as plain "ctrl" (Ctrl+U, Ctrl+M, Ctrl+Space, Ctrl+arrows) stay Ctrl.

Left out:

- Esc (exit the command) shows the program mark.
- A ("flip primary axis" while a mate connector is edited): A is also the
  3 point arc in a sketch, which is drawn.
- Shift+S as "sketch point" in a sketch: outside a sketch Shift+S starts a new
  Sketch, which is drawn. Shift+F is Fillet in both, and is drawn once.
- Y, Shift+Y, Shift+I, Shift+T (hide, show, isolate, transparent instances):
  they act on the Instances list of an Assembly.
- Assembly keys (J, I, M, H, Shift+S), Feature Studio keys (Ctrl+S,
  Ctrl+Shift+S, Ctrl+[ / ], Ctrl+Shift+O, Ctrl+Shift+F) and Drawing keys: other
  tab types, whose letters would hide the Part Studio ones.
- Shift alone, mouse actions (Ctrl+click, Shift+click, Alt+click, Alt+drag) and
  "rollback bar + arrows" (the arrows are drawn as view rotation).
- macOS only: Ctrl+arrows (Mission Control and Spaces take them) and
  Ctrl+Space (input source switch). They stay in the Windows/Linux set.

Browser-reserved chords (Chromium `kReservedCommandIds`: Ctrl+N/T/W/Q,
Ctrl+Shift+N/T/W/Q, Ctrl+Tab, Ctrl+PgUp/PgDn, Ctrl+F4; Firefox Ctrl+Shift+P):
none is in the Part Studio list.

## Icons

| File | Source | Licence |
|---|---|---|
| `front`, `rear`, `left`, `right`, `top`, `bottom`, `isometric`, `coincident`, `equal`, `horizontal`, `vertical`, `parallel`, `perpendicular`, `tangent`, `symmetric`, `dimension`, `pointonobj`, `boxzoom`, `storeview`, `rename` | byte copies of `../freecad/icons/` (see `../freecad/SOURCES.md`) | as recorded there |
| `extrude`, `fillet`, `offset`, `trim`, `construction`, `project`, `circle`, `rectangle`, `line`, `visibility` | byte copies of `../fusion/icons/` (see `../fusion/SOURCES.md`) | as recorded there |
| `revolve`, `sketch2d`, `workplane`, `slice` | byte copies of `../inventor/icons/` (see `../inventor/SOURCES.md`) | as recorded there |
| `arc` | byte copy of `../sketchup/icons/arc.png` (see `../sketchup/SOURCES.md`) | as recorded there |
| `zoomfit` | byte copy of `../figma/icons/zoomfit.png` (Fluent Full Screen Maximize) | MIT |
| `commit` (Checkmark), `shortcuts` (Keyboard), `tabmanager` (Tabs), `selectother` (Cursor Click), `feedback` (Bug), `pierce` (Pin), `concentric` (Target), `toolbar` (Toolbox) | Microsoft Fluent UI System Icons, <https://github.com/microsoft/fluentui-system-icons> at the commit pinned in `../icon_fetch.py` | MIT |
| `commitrepeat` (done_all), `deselect`, `curveanalysis` (ssid_chart), `dihedral` (architecture), `mateconn` (deployed_code), `measure` (square_foot), `recenttab` (tab_recent), `searchtools` (manage_search), `highquality` (high_quality), `extend` (keyboard_tab), `linearc` (sync_alt), `fix` (lock), `normalto` (flip), `_up/_down/_left/_right` (arrow_upward/downward/back/forward), `_pan` (pan_tool) | Google Material Symbols, weight 300, through `../icon_fetch.py` | Apache-2.0 |
| `rot15*`, `rot90*`, `rot5*` | the arrow with the angle (`action_variants.tagged`) | as above |
| `pan*` | `_pan` with a direction triangle (`action_variants.arrowed`) | as above |
| `showplanes`, `showsketches`, `showconstr`, `showmateconn` | the object glyph with `visibility` (`action_variants.combined`) | as above |
| `curvature`, `normal` | `arc` with "G2", `perpendicular` with "N" (`action_variants.tagged`) | as above |
| `centerrect` | drawn in `fetch_icons.py` (rectangle with a centre cross) | this repository |
| `onshape` (ESC mark) | drawn in `fetch_icons.py`: rounded-square outline with "On" in DejaVu Sans Bold | this repository |

The ESC mark is a substitute. Onshape's logo is PTC's trademark artwork with no
free licence, and Simple Icons has no Onshape entry (checked 2026-12-16 in
`data/simple-icons.json`), so the logo is not copied. The monogram in a
rounded-square outline is the style of the Figma set's mark.
