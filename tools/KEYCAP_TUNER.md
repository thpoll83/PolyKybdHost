# Keycap tuner (`gen_keycap_tuner.py`)

An interactive, **offline HTML** tool for hand-placing the per-keycap OLED glyphs of
a PolyKybd language layout (base / Shift / AltGr) and the whole-layout offsets, then
exporting the result for the firmware's language tables (`lang/lut/`). It renders **pixel-identical to the
firmware**, so what you see is what the panel shows.

## Generate one for any layout — or all of them

```bash
cd PolyKybdHost/tools
python gen_keycap_tuner.py --lang ps-AF          # one layout   -> /tmp/ps-AF_tuner.html
python gen_keycap_tuner.py --lang te-IN --out /tmp/te.html
python gen_keycap_tuner.py --all                 # every layout -> /tmp/all_tuner.html
python gen_keycap_tuner.py --all --out /tmp/all.html
python gen_keycap_tuner.py --all --highlight as-IN,yi-IL   # a "New" row for these, opens on as-IN
```

Open the file in any browser (no install, no network). It already shows the layout's
**current** state from `lang/lut/`.

### From the host's tray menu

With developer mode on, **Developer > Keycap tuner...** opens one dialog:

- **Local copy (works offline)**: the `qmk_firmware` folder field is filled from the
  `dev_tuner_qmk_path` setting, else a `qmk_firmware` folder next to the host's
  folder. **Rebuild** runs `gen_keycap_tuner.py --all` in the background and writes
  the copy to the host's cache folder; run it after a pull. **Open** opens the last
  build in the browser. The line above the field says when it was built. The build
  goes on when the dialog is closed.
- **Remote**: an address field (only https) and **Open**, for a tuner that someone
  else keeps up to date. The link is saved in `dev_tuner_remote_url` when it is opened.

It works for **every** layout in `lang/lut/` — the generator pulls that lang's
cells, the exact glyph bitmaps it uses (any script), the category offsets, and the
en-US fallback glyphs, and embeds them in the page.

`--all` bakes **every** layout into one file behind a **push-button layout bar** at
the top — one row per **region**, in the same order and grouping the keyboard's own
language layer uses (Americas, Europe, Middle East & Caucasus, Africa, Asia, Oceania),
alphabetical within each; click to switch. The grouping is read from the host's
`polyhost/services/lang_regions.py`, not re-typed here. The glyph bitmaps are stored once
in a **shared pool keyed by codepoint** (Latin layouts reuse the same a/b/c bitmaps),
so the page stays a few MB even with every script. Switching keeps each layout's edits
alive, and an edited layout's button turns **amber** (the current one is highlighted).

Every layout is **scanned at load** (~1 s for all 160, chunked so the page stays
responsive) and a button carrying a flagged key gets a marker on its right edge, plus
the key list in its tooltip: **red `●`** = ink outside the 72×40 window, **amber `○`**
= two elements overlapping. The line under the Export box names the flagged layouts,
so you can see where to look without visiting all 160.

⚠️ **The two markers mean very different things, which is why they are coloured
apart.** Out-of-bounds is no longer TUNABLE: `legend_plan_clamp()` slides every
element back onto the panel, so an offset cannot push ink off it any more. What red
means is a glyph genuinely bigger than the panel — measured over every layout, exactly
one (`he-IL KC_BACKSLASH`'s 43 px standalone nikud in a 40 px window) — which no
offset can fix. **Amber is the live signal**: overlap is still entirely a function of
the offsets, which is what this tool exists to move. So red = look, but it is probably
not yours; amber = look, this one is.
**Reset layout** reverts every edit of the current layout; **Export** emits one
`=== code ===` block per edited layout — feed the whole box straight to `apply_tuner.py`
(below). **Copy positions** / **Paste positions** carry a layout's *settings* to
another one — the 18 H/V offsets plus the three AltGr hint sizes, i.e. exactly the
`[offset]` / `[altgrhalf]` lines Export emits — which is what makes the ~22 `ar-*`
clones and the `es-*` / `en-*` folds cheap to tune. The Paste button names its source
so a stale clipboard is visible; **Reset layout** undoes a paste.

⚠️ **Per-key nudges are deliberately NOT copied.** A nudge is tuned against the GLYPH
in that cell, and two layouts sharing an offset scheme routinely disagree about which
key carries which glyph — pasting them would move ink for reasons the target layout's
own data cannot explain. `--lang X` is just `--all` restricted to one layout (the bar then has a single
button); both share the same render mirror and page code.

## Using it

- The list of layouts folds. Click a layout and the list closes; the button with the
  layout's name in the title opens it again. Beside the title are the layouts with changes.
- **base = green, Shift = blue, AltGr = red**; overlaps mix; faded pixels are
  **clipped off the 72×40 keycap**; a faint crosshair marks each element's **offset
  origin** (the anchor the H/V offset sets).
- Keys are grouped into three rows: **symbols**, then **numbers** (1-9, 0), then
  **letters A-Z** — matching the offset categories.
- A red border / label flags a key with out-of-bounds or overlap; the top line tallies
  them. An **en-US** badge marks a key with no own glyph (Latin fallback).
- The line **under each preview** is that key's positioning **control-char sequence**
  (`\f` up · `\x05` down · `\b` left · `\x06` right), coloured per element — i.e. the
  escapes that get written into the cell. `·` means no offset.
- On the selected key you can **drag** the active glyph in the preview to position it;
  it **snaps to 2px** (one control char — the firmware has no 1px positioning code).
  The d-pad does the same in fixed 2px steps.
- The controls are in a panel on the right. At its top: the view buttons (resting,
  Shift held, AltGr held) and the OS switch. Below them: the selected key's editor,
  then the whole-layout offsets.
- Click a key → the key editor in the panel: nudge **base/Shift/AltGr** with the ↑↓←→ d-pad (2px per
  press) or tick **drop**. The active element (base/Shift/AltGr, in its own colour)
  gets a tint overlay showing its origin quadrant — everything except the **top-right**
  of the origin. Click an element's control block to activate it and preview its tint
  **without nudging**; selecting a key activates **base** by default.
- Each element also has a **size**: **original**, **½** or **small**. Use one of the two
  smaller sizes for a legend that does not fit, before you drop it.
  - **½** halves the original glyph.
  - **small** draws the glyph of the small font (the `_*Hint_` fonts, 17 px, Tibetan
    20 px) as it is. It is offered only where that font has a character of the legend.
  - In the cell, `\x10` (HINT_SMALL) comes first, e.g. `U"\x10" ORIYA_0B14`: it draws the
    small font where there is a glyph and halves the original elsewhere. **½** on a
    legend the small font has writes `\x10\x1C` (HINT_CUT), which needs a firmware that
    knows `\x1C`.
  - It works on base, Shift and AltGr. On a Shift or AltGr cell it shrinks only the
    preview: while the modifier is held, the firmware skips the `\x10`, the `\x1C` and
    the 2px nudges right after them, so the held legend has the original size at the
    normal legend position (`skip_preview_prefix()` in `keys_com/render_key.c`; the
    **Shift held** and **AltGr held** views show this).
  - The size of an AltGr cell takes priority over the **AltGr hint size** of its category.
    With **original** the category decides.
  - A changed size is marked with an amber `*`. A cell the layout has dropped can be shown
    again: untick **drop**, and the export writes the cell back.
- Below the key editor: the **whole-layout offsets** grouped by category (**letter** = purple,
  **num** = orange, **sym** = apple-green; each labelled with examples, e.g. `num: 1, 2,
  3, …`). Each category × small/shift/altgr is a **d-pad** (▲▼ = V up/down, ◀▶ = H
  left/right) over H/V number inputs, mirroring the per-key d-pad. **Click a category
  label** to frame all of that category's keys in its colour (click again to clear).
  The centre **H** button hides that variation (both axes → `HIDE_KEY` = **-128**, the
  firmware "do not show" sentinel, exported as the cell string `HIDE`); a hidden axis
  shows blank. Stepping (or typing) into the negative also hides; the first step out of
  a hidden/negative state wakes both axes to 0. Note `HIDE_KEY` is honoured per *view*:
  it hides the shift-preview (`VAR_SHIFT`), the altgr-preview (`VAR_ALTGR`) and the
  AltGr-held view (`VAR_SMALL`); the unshifted **base** is never hidden (it always
  draws), so hiding **small** only affects the AltGr-held view — in the tuner's
  unshifted preview it just pushes the base off-keycap (flagged out-of-bounds).
- Above the offsets: **AltGr hint size** for letter, num and sym, the
  `{letter|num|sym.altgrhalf}` settings: **original** (0), **½** (2) or **small** (1).
  Pick one and every key of that category redraws its AltGr hint. It is per **layout**
  *and* per **category**, the same split the H/V offsets use. With **small**, a character
  the small font does not have is halved. A glyph whose ink is `ALTGR_HALF_MIN_INK_H` (7)
  px tall or less keeps its original size, because halving a 2×3 px Hebrew nikud makes it
  a dot. So on the Indic layouts most letter hints do not change: they are bare combining
  marks. A changed size is marked with an amber `*` and exports as
  `[altgrhalf] <cat> = 0|1|2`. ⚠️ A firmware without `\x1C` draws 2 as 1.
- **view: resting · Shift held · AltGr held** — the three states a keycap can be in.
  These are separate branches of the firmware's `render_key()`, not a re-tint of the
  resting one, so they are **rendered** rather than annotated:
  - **resting** — the legend plus its two hints. This is the view the offsets are
    tuned against, and the only one that feeds the layout bar's warning badges (a
    held view has different offsets, so folding its clip count in would quietly
    change what "N clipped keys" means).
  - **Shift held** — `translate_keycode(shift=true)`: the **Shift cell becomes the
    legend**, and where the layout has none it falls back to the base. The legend is
    coloured by provenance — **blue** from the Shift cell, **green** fallen back —
    so "does this key have a real uppercase?" reads at a glance. There is no preview
    (`if(!shift && !caps_lock)`), and the AltGr hint stays. ⚠️ Note the shifted
    glyph is drawn at the **`VAR_SMALL`** offsets, not the `VAR_SHIFT` ones the
    preview uses.
  - **AltGr held** — the AltGr cell **is** the legend, full size. Three things
    is drawn at **exactly the offsets the resting view puts the hint at** — this
    key's own category, `VAR_ALTGR` — so holding AltGr enlarges the glyph *in place*
    rather than moving it. It differs from the hint only in being full size (never
    the ½-AltGr), alone on the keycap, and clamped as a legend rather than laid out
    around the base. A key with no AltGr cell, or a `HIDE` on either axis, falls
    through to the resting legend — so this view always shows what the key would
    actually type. A bare nukta (U+093C / U+09BC) is composed onto the base
    consonant, as the firmware does.
    **So the AltGr H/V sliders move the hint and the held glyph together**, which is
    the point: tune the hint and you have tuned both. When the two want different
    places — the hint shares the keycap with the base legend and the Shift preview
    while the held view has the panel to itself — the **`held`** column in the
    offsets panel is a per-layout, per-category **delta from the hint's position**,
    default 0. It exports as `[offset] <cat> held <H|V> = <n>` and writes
    `{<cat>.heldhoffset|heldvoffset}`. ⚠️ Its **H** button is a no-op by design:
    `HIDE` is meaningless for a delta and reads as 0 in both the firmware and here,
    since hiding the held view is what the AltGr offsets already do.
    ⚠️ Both of those properties are new in qmk_firmware#268 and they had to land in
    that order. Before it, this branch was drawn at a **raw origin** (no clamp) using
    the **num/sym `VAR_SMALL`** offsets with `V = min(VAR_SMALL, VAR_ALTGR)` — a
    defensive mixture that kept the glyph near the base legend where it could not
    fall off, at the cost of positioning it with offsets belonging to a different
    category and a different variation than the glyph being drawn. That cost
    **191 keys / 1528 px** of ink across 69 layouts, invisible in the resting view
    because that view puts the same glyph somewhere else entirely. With the clamp in
    place the honest offsets became safe to use: measured over the 1719 AltGr cells,
    **1148 (67%)** now land exactly on the hint's position and the rest are pulled
    back a median **5 px**, worst the `ar-*` `KC_F` letters at 34–38 px where a wide
    script glyph cannot fit at `x=+55`.
- ⚠️ A key whose Shift preview the firmware **suppresses** as a case pair carries a
  blue **`sup`** badge in the Shift-held view, and a `no preview` label in its
  editor block. The cell is still live — it is the uppercase — it is just not
  previewed. That distinction is the whole point of the two views: emptying such a
  cell in the spreadsheet to hide a redundant preview also destroys the uppercase,
  which is exactly what shipped once and was reported from hardware.
- **◌ dotted circle.** A combining mark can be drawn on the dotted circle (a
  `*_DC_*` named glyph from a `fontconvert -C` font) or bare (the mark's own
  codepoint in the script's block font). A cell that holds either form, and whose
  other form the fonts can draw, has a **◌** checkbox in its editor block. The
  offsets panel shows `◌ on/total` for the layout, with **all ◌** and **no ◌** to
  switch every such cell at once. The Caps Lock cell is not drawn in the tuner,
  but where it holds the same mark as the base or Shift cell it changes with that
  cell, and Export writes a `caps` line for it. vi-VN has no switch: the fonts hold
  no bare tone marks (U+0300…).
- **OS: Windows / Linux / macOS.** Windows shows the layout's own column. Linux
  and macOS apply that OS's entries from `lang/os_legends.yaml` the way the
  firmware does: an entry replaces single cells, and a key whose base ends up
  empty is drawn from en-US, all of it. Keys an OS changes have a dashed frame.
  A key without an OS entry is the same key in every view, so a change in the
  Windows view shows everywhere. A change in the Linux or macOS view (a nudge, a
  drag, ½, held, top, drop, ◌) is for that OS only: the tuner copies the cell, the
  editor marks it with the OS name, and Export writes it as an `os_legends.yaml`
  entry (`[os linux] KC_A shift: U"\f" NAME`). The layout offsets are shared.
  An OS cell that draws the same glyph as the Windows cell follows it: a nudge, a
  drag, ½, held or top in the Windows view moves it too, and Export writes its
  `[os ...]` line. Its **follow Windows** box in the OS view shows this. A change in
  the OS view unticks it, and that cell keeps its own position; ticking it again
  copies the Windows position.
- **AltGr / Shift+AltGr.** Many layouts type a second character with Shift+AltGr
  (Option+Shift on macOS), and a key has one AltGr legend. For each key with a
  Shift+AltGr character on the OS shown, the key editor has two checkboxes: tick
  the AltGr character, the Shift+AltGr character, or both, which draws them side
  by side. The choice is per OS. Windows writes the layout's AltGr cell (a normal
  Export line). Linux and macOS write an `altgr` entry in `os_legends.yaml`
  (Export line `[os linux] KC_M altgr: ...`), which is what the firmware draws on
  that OS. A character no font has is shown as "no glyph" and cannot be ticked.
  The characters come from `lang/altgr_levels.yaml` in the firmware
  (`lang/scripts/gen_altgr_levels.py`: CLDR for Windows, xkb for Linux, the macOS
  layout dumps for macOS). A key whose Shift+AltGr character is not on the keycap
  has a red **⇧AltGr** badge with that character in its bottom-left corner. In the
  layout bar, a layout with such keys on the OS
  shown is underlined in red; the more keys, the stronger the red. A solid line
  means some key types a character only with Shift+AltGr (AltGr alone types
  nothing there).
- **Is Shift+AltGr really used?** Under the OS switch, the first line says how often
  everyday writing in the language needs the Shift+AltGr characters on that OS:
  **daily**, **often**, **sometimes**, **rarely** or **no**, with one sentence that
  names the characters (from the firmware's hand-written `lang/altgr_usage.yaml`).
  The grey line below sorts the characters: letters of the language's CLDR alphabet
  that no other layer or dead key types, capitals of base letters, letters of other
  languages, and symbols (`gen_altgr_levels.py`).
- **Stacked.** With both AltGr and Shift+AltGr ticked, **stacked** draws Shift+AltGr
  above AltGr instead of beside it. The cell is the AltGr glyph, `\x18` (back to
  the legend origin), the cell's nudges again, `\f` steps up, then the
  Shift+AltGr glyph: `LATIN_0105 U"\x18\f\f…" LATIN_0104`. The gap starts at the
  AltGr glyph's height plus 2 px, at the size it is drawn; **−** / **+** change it
  in 2 px steps. Two full-size glyphs rarely fit the 40 px keycap: use it with the
  ½ AltGr hint. A stacked cell loads as a stack again, with its gap, after it is
  applied. While AltGr is held the legend is full size, so the firmware draws the
  two characters side by side there (`unstack_held()` in `render_key.c`); the
  **AltGr held** view shows that.
- **top** (Shift and AltGr cells): a legend taller than the keycap normally keeps
  its bottom and clips at the top. Ticked, it keeps its top and clips at the bottom.
  The box puts `\x1A` (HINT_TOP) first in the cell, after `\x19` when the cell is
  held-only (`legend_plan_clamp_keep_top()` in the firmware). It applies to the
  resting Shift preview, the resting AltGr hint and the AltGr-held legend; a legend
  that fits is placed the same way either way.
- **¾** (every cell): the legend is drawn at 3/4 size wherever it is not half size.
  The box puts `\x1B` (HINT_3Q) right before the glyph, after the cell's nudges, so a
  ½ preview stays half and the AltGr-held legend (which drops the `\x10`) is 3/4. A
  source pixel lands at 3/4 of its position and neighbours merge, so thin strokes
  stay (`kdisp_write_gfx_char_3q()` in the firmware). Use it for a legend taller
  than the 40 px keycap: the held AltGr legends of bo-CN, dz-BT, he-IL and yi-IL.
- **accept clip** (resting Windows view, on a legend that clips; the Linux and macOS views can draw other legends, so they show every clip): the clipped pixels are
  accepted. The key is not flagged for them again, in the tuner or in
  `oled_preview.py --check-bounds`, unless the clipping grows. Export writes
  `[accept] KC_J shift = 5` (0 removes it); `apply_tuner.py` keeps these in the
  firmware's `lang/bounds_accept.yaml`. `--check-bounds --no-accept` lists them
  all again.
- **Export changes** → paste the box back to whoever applies it.

## Export format → how to apply

```text
=== ps-AF ===                          # one block per edited layout (Export adds these)
KC_Q base: U"\f\f" ARABIC_DAD          # a cell value -> lang/lut/ (var base/shift/altgr)
KC_D altgr: <drop / empty>             # clear that cell
[os linux] KC_M altgr: A_NAME B_NAME   # the AltGr legend on Linux -> lang/os_legends.yaml
[os macos] KC_A shift: U"\f" A_NAME    # a cell changed in the macOS view -> lang/os_legends.yaml
[accept] KC_J shift = 5                # accepted clipping -> lang/bounds_accept.yaml
KC_E shift: U"\x10" ARABIC_THEH        # size: \x10 = small font, \x10\x1C = ½ where the small font has it
KC_W base: DEVANAGARI_0948             # ◌ off: the bare mark instead of DEVA_DC_0948
KC_W caps: DEVANAGARI_0948             # the Caps Lock cell that copies it
[offset] letter shift H = 44           # a settings value -> the SET[cat] offset rows
[altgrhalf] letter = 1                 # the {<cat>.altgrhalf} row: 1 small, 2 ½; 0 CLEARS it
```

**Apply it automatically**: `apply_tuner.py` parses exactly this format and writes the
cells into `qmk_firmware/keyboards/polykybd/lang/lut/key_lut/NNN-<code>.yaml`:

```bash
python apply_tuner.py changes.txt              # from a file
pbpaste | python apply_tuner.py -              # from the clipboard (paste the Export box)
python apply_tuner.py changes.txt --dry-run    # just print the resolved cell edits
```

It edits through the firmware's `lang/scripts/lut_edit.py`. A per-key line sets one
sub-column (base 0, shift 1, caps 2, altgr 3) of the key's row (`KC_Q`). An `[offset]` line
sets the `{<cat>.voffset}` / `{<cat>.hoffset}` row (var small 0, shift 1, altgr 3), or
the `{<cat>.heldvoffset}` / `{<cat>.heldhoffset}` row for `held`. `<drop / empty>`
clears the cell. After applying: `bash dev/scripts/run_cog.sh` in
`keyboards/polykybd`, then build and flash. To apply by hand, `lut_edit.py set-cell`
takes the same row name and sub-column.

## The 2px positioning control codes (cells)

Embedded in a cell, they nudge the glyph (the tuner d-pad emits these):

| code | move | code | move |
|------|------|------|------|
| `\f`   (0x0c) | up 2px   | `\x05` | down 2px |
| `\b`   (0x08) | left 2px | `\x06` | right 2px |

`\x10` (HINT_SMALL) draws the rest of the cell in the small font, or halved where there is
no small glyph; `\x10\x1C` (HINT_CUT) always halves. The
nudges after it still move 2px. (`\t`/`\v` are coarse tab stops, `\n`/`\r`/`\x18` reset — see `disp_array.c`.) The
category **offsets** (VAR_* settings) are arbitrary px and move every key in the
category at once.

## Extending / keeping it correct

The page embeds a JS reimplementation of the firmware render path. It **must** stay in
sync with three things, which all already mirror `keymap.c render_key` +
`disp_array.c`:

- **`oled_preview.Renderer.bounds`** — uses `x + xOffset + width - 1` (the rightMOST
  pixel) under a `width > 0` guard. This drives the Shift clearance / right-edge clamp;
  an off-by-one here shifts clamp-driven placement 1px (this was a real bug).
- **`oled_preview.render_key`** — `base_x = 28 + h`, the `+2` Shift clearance, the
  `−6 / +4` diagonal stagger when forced to overlap, the AltGr right-edge clamp, the
  en-US fallbacks, baseline 23 / `BUFFER_X` 28 / `SCREEN_WIDTH` 72.
- **the control codes** in `Renderer.draw` / `bounds`.

If you change any of those, mirror the change in `keycap_tuner_template.html`
(functions `bbox`, `bounds`, `draw`, `renderKey`) and **re-verify** with a headless
diff — the JS must agree with the firmware-faithful `oled_preview.warn_key` for every
key.

⚠️ **The glyph bitmaps are COLUMN-NATIVE** (OLED page format: one byte = 8 *vertical*
pixels, `cb = (h+7)>>3` bytes per column, LSB = top). `glyph_pool()` slices `w * cb`
whole bytes and the JS `draw` indexes `bits[xx*cb + (yy>>3)]`; the two are a pair.
This was row-major MSB-first over a `ceil(w*h/8)` slice until 2026-09-02 — both are
plausible byte counts for the same glyph, so it did not fail, it drew **noise on every
keycap** while the page came up looking fine. The parity diff below is what catches
that class; run it, don't eyeball the render.

⚠️ **Compare more than one layout.** The diff is cheap over all 160 (`--all`, then loop
`loadLang`), and a single-layout run can agree by luck:

```bash
# render the JS render logic in node and diff its per-key out-of-bounds/overlap
# against oled_preview.py --check-bounds for the same lang (they must be identical).
# Slice off the DOM-touching init (node has no document), then load the layout and
# walk the keys. Generate the file with --lang ps-AF so DATA.order[0] is that layout.
node <(python - <<'PY'
import re; h=open("/tmp/ps-AF_tuner.html").read()
js=re.search(r"<script>(.*)</script>",h,re.S).group(1).split("buildLangBar();")[0]
print(js + 'loadLang(DATA.order[0]);'
  + 'for(const r of DATA.rows)for(const k of r){if(!(k in st))continue;const w=keyWarn(renderKey(k));if(w)console.log(k,w);}')
PY
)
python oled_preview.py --lang ps-AF --check-bounds
```

All 160 at once — generate with `--all`, then loop `loadLang` over `DATA.order` and
collect `keyWarn(renderKey(k))` for every key, against the same sweep through
`oled_preview.render_key(..., report=…)`. This is the check that proved the
column-native fix: **421 flagged keys, byte-identical in both**. A single-layout run
can agree by luck; the full sweep cannot.

⚠️ **The expected count MOVES with the render logic — re-run it, don't compare against
a number written here.** After the four-edge panel clamp + the relative-bbox
`saturate` fix (2026-09-02) the same sweep flags **2** keys (`he-IL KC_BACKSLASH A:9`,
a 43 px glyph in a 40 px panel, and `ta-IN KC_T ov:2`), still byte-identical in both.
What the check asserts is JS == Python, not any particular total.


## Notes / limits

- `--lang` is one layout per file; `--all` puts every layout in one file behind the
  layout button bar, sharing a single codepoint-keyed glyph pool to keep the page small.
- Combining marks the layout drops (e.g. Arabic harakat, the nukta hint) follow the
  layout; the tuner shows what `lang/lut/` has.
- A key with no own glyph renders the **en-US** fallback (tagged); nudging it exports a
  real per-lang cell that overrides the fallback — leave it alone to keep the fallback.
- ⚠️ **A key whose Shift form is just its base letter in the other case shows NO Shift
  preview here, because the keyboard draws none.** `ä`/`Ä`, `ç`/`Ç`, `ł`/`Ł` and the
  Cyrillic pairs are suppressed by the firmware's `shift_preview_redundant` bitmap;
  the generator imports the same rule (`qmk_firmware/keyboards/polykybd/lang/
  shift_preview.py`, via `oled_preview.shift_preview_rule`) so the tuner cannot offer
  offsets for a glyph the panel never draws. 236 keys across 75 layouts.
- ⚠️ **Do NOT hide such a preview by emptying the Shift cell instead** — that cell is
  also the legend drawn while Shift is HELD, so clearing it leaves the keycap showing
  the lowercase under Shift (field, 2026-09-02, 164 cells). If a preview you think is
  redundant still shows, it is not a case pair by the rule; fix the rule, not the cell.
