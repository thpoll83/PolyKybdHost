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
python gen_keycap_tuner.py --all --changed-since origin/PolyKybd   # mark what changed since that revision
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
A click on a layout closes the list. **Pin**, next to the layout's name, keeps it open.
The button of the list shows the language and the country of the layout, and so does the
tooltip of each layout.

`--changed-since REF` compares the firmware checkout with an earlier git revision of it.
The layouts to look at come first, in a **To check** row and with a green border: they have
a changed base or Shift legend, or a new AltGr hint that is a letter or a vowel sign.
Layouts with the same changes share one button (`ar-AE +14`; its tooltip names them), and a
system behind the name means that Windows has no change. A layout where only signs were
added or hints removed is not in the row. On the keyboard every changed key has a
**green dot**; the tooltip says which legend changed. The **changed keys** button dims the others. A hint that shows the
Shift+AltGr character at rest although AltGr types another gets the dot too. Caps Lock legends are not compared,
because the tuner draws none.

The **Shift** buttons on both sides of the keyboard draw every key with Shift held, so
the hints show the Shift+AltGr characters, also on a key without a hint at rest. They do
so while the mouse is on a button. A click keeps that view, and the next click goes back to the view from before. The Shift picture of
a key sets the same view.

Every layout is **scanned at load** (~1 s for all 160, chunked so the page stays
responsive) and a button carrying a flagged key gets a marker on its right edge, plus
the key list in its tooltip: **red `●`** = ink outside the 72×40 window, **amber `○`**
= two elements overlapping. The line under the list names the flagged layouts,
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

The page has three parts: the bar, the keyboard and the editor.

- **Bar.** The button with the layout's name opens and closes the list of layouts. Then
  the OS switch, the number of keys to check (click it to dim all other keys), the number
  of changes and **Export changes**, which shows the text and copies it. The **⋯** menu has
  Copy positions, Paste positions and Reset layout.
- **Keyboard.** The keys are in keyboard order. **Base = green, Shift = blue, AltGr =
  red**; overlaps mix; faded pixels are **clipped off the 72×40 keycap**. An amber frame
  and label flag a key with out-of-bounds pixels or overlap. An **en-US** badge marks a key
  with no own glyph (Latin fallback). On a narrow screen the keyboard scrolls sideways.
- **Editor.** The tabs choose what you change: **Key X** (the key you clicked), **All
  letters**, **All digits** or **All signs**. All four tabs have the same controls. The
  four pictures show the selected key at rest and with Shift, AltGr and both held;
  click one to show that state on the whole keyboard. On a phone the pictures stay in view
  while you scroll the controls.

**The Key tab**

- Choose the legend (**Base**, **Shift**, **AltGr**), then move it with the arrows (2 px
  per press) or **drag** it in one of the pictures, with the mouse or a finger. It
  **snaps to 2px** (one control char; the firmware has no 1px positioning code). ↺ goes
  back to the loaded legend. The chosen legend stays chosen when you click another key.
- The line under the pictures is the cell as Export writes it, with its **positioning
  control chars** (`\f` up · `\x05` down · `\b` left · `\x06` right).
- A tint in the pictures shows the chosen legend's origin quadrant: everything except the
  **top-right** of its **offset origin** (the anchor the H/V offset sets).
- **Show this legend**: untick it to drop the cell. **Only while held** removes the preview
  from the resting keycap.
- Each legend also has a **size**: **Original**, **½** or **Small font**. Use one of the
  two smaller sizes for a legend that does not fit, before you drop it.
  - **½** halves the original glyph.
  - **Small font** draws the glyph of the small font (the `_*Hint_` fonts, 17 px, Tibetan,
    Devanagari, Bengali and Myanmar 20 px) as it is. It is offered only where that font has a character of the legend.
  - In the cell, `\x10` (HINT_SMALL) comes first, e.g. `U"\x10" ORIYA_0B14`: it draws the
    small font where there is a glyph and halves the original elsewhere. **½** on a
    legend the small font has writes `\x10\x1C` (HINT_CUT), which needs a firmware that
    knows `\x1C`. Of the Latin letters only those of the Sámi layouts have a small glyph. On a
    layout with other Latin hints use **½**, or the letters get two stroke widths.
  - It works on base, Shift and AltGr. On a Shift or AltGr cell it shrinks only the
    preview: while the modifier is held, the firmware skips the `\x10`, the `\x1C` and
    the 2px nudges right after them, so the held legend has the original size at the
    normal legend position (`skip_preview_prefix()` in `keys_com/render_key.c`; the
    **Shift held** and **AltGr held** views show this).
  - The size of an AltGr cell takes priority over the size of its category. Where the
    category has a smaller size, there are four choices: **As all letters** (digits,
    signs) follows the category, and **Original** keeps the original size on this key
    only. The cell then starts with `\x17` (HINT_BASE), e.g. `U"\x17" BENGALI_09BD`.
  - A changed size is marked with an amber `*`. A cell the layout has dropped can be shown
    again: tick **Show this legend**, and the export writes the cell back.

**The All letters, All digits and All signs tabs**

- They change every key of the category in this layout, which gets a frame in the
  category's colour (**letter** = purple, **num** = orange, **sym** = apple-green). The
  pictures show one key of the category; click another key to see that one.
- **Position** moves the legend 1 px per press, or type the numbers: they are the layout's
  H/V offsets. ↺ goes back to the loaded position.
- **Show the Shift preview** / **Show the AltGr hint**: untick it to hide that legend on
  the whole category (both axes → `HIDE_KEY` = **-128**, the firmware "do not show"
  sentinel, exported as the cell string `HIDE`). A hidden axis shows blank. Stepping or
  typing into the negative also hides; the first step out of it starts at 0. The **base**
  is never hidden, so it has no such box.
- **Size**, on the AltGr and the Shift legend, for Windows, Linux and macOS at once. **¾**
  puts `\x1B` (HINT_3Q) in the cell of every key; an AltGr hint with a size of its own keeps
  it. For Shift, **½** and **Small font** go into the cells too, and a Shift legend without a
  preview (a capital) stays as it is. At ¾ the legend is also smaller while Shift is held. One
  key can get another size afterwards in its own tab. **Back to the loaded sizes** undoes it.
- **Original**, **½** and **Small font** of the AltGr legend are the
  `{letter|num|sym.altgrhalf}` settings 0, 2 and 1. Where the category has no small-font glyph, 1 and 2
  draw the same, and choosing **½** keeps the loaded value or writes 1. It is per **layout** *and* per **category**, the
  same split the H/V offsets use. With **Small font**, a character the small font does not
  have is halved. A glyph whose ink is `ALTGR_HALF_MIN_INK_H` (8) px tall or less keeps its
  original size, because halving a 2×3 px Hebrew nikud makes it a dot. So on the Indic
  layouts most letter hints do not change: they are bare combining marks. It exports as
  `[altgrhalf] <cat> = 0|1|2`. ⚠️ A firmware without `\x1C` draws 2 as 1.

An amber `*` marks everything that differs from the loaded layout.

**What the pictures and options mean**

- **Resting · Shift · AltGr · Shift+AltGr** — the states a keycap can be in, by the
  modifier held.
  These are separate branches of the firmware's `render_key()`, not a re-tint of the
  resting one, so they are **rendered** rather than annotated:
  - **resting** — the legend plus its two hints. This is the view the offsets are
    tuned against, and the only one that feeds the layout bar's warning badges (a
    held view has different offsets, so folding its clip count in would quietly
    change what "N clipped keys" means). A **striped** hint (every other line dark) is a
    character that needs Shift+AltGr, on a key without an AltGr hint: `}` on 0 of Russian
    on macOS. The firmware chooses these keys (`lang/shift_altgr.py --rest`), so there is no
    box for them. A key whose AltGr hint you hide shows one when it is in that list.
  - **Shift held** — `translate_keycode(shift=true)`: the **Shift cell becomes the
    legend**, and where the layout has none it falls back to the base. The legend is
    coloured by provenance — **blue** from the Shift cell, **green** fallen back —
    so "does this key have a real uppercase?" reads at a glance. There is no preview
    (`if(!shift && !caps_lock)`). The AltGr hint shows the Shift+AltGr character, and
    nothing where Shift+AltGr types nothing (`lang/shift_altgr.py`). ⚠️ Note the shifted
    glyph is drawn at the **`VAR_SMALL`** offsets, not the `VAR_SHIFT` ones the
    preview uses.
  - **AltGr held** — the AltGr cell **is** the legend, full size. Three things
    is drawn at **exactly the offsets the resting view puts the hint at** — this
    key's own category, `VAR_ALTGR` — so holding AltGr enlarges the glyph *in place*
    rather than moving it. It differs from the hint only in being full size (never
    the ½-AltGr), alone on the keycap, and clamped as a legend rather than laid out
    around the base. A key with no AltGr cell shows the character AltGr types in the
    place of the base legend. A key on which AltGr types nothing, or a `HIDE` on
    either axis, keeps the resting legend. A bare nukta (U+093C / U+09BC) is composed onto the base
    consonant, as the firmware does.
    **Shift+AltGr held** draws the Shift+AltGr character the same way.
    **So the AltGr position of an All tab moves the hint and the held glyph together**, which is
    the point: tune the hint and you have tuned both. When the two want different
    places — the hint shares the keycap with the base legend and the Shift preview
    while the held view has the panel to itself — the **Held** legend of an All tab
    is a per-layout, per-category **delta from the hint's position**,
    default 0. It exports as `[offset] <cat> held <H|V> = <n>` and writes
    `{<cat>.heldhoffset|heldvoffset}`. It has no hide box: `HIDE` is meaningless for a delta and reads as 0 in both the firmware and here,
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
    The Shift+AltGr character is in the lower right, in blue: in the place and at the size
    of the AltGr hint, the same as while Shift is held.
- ⚠️ A key whose Shift preview the firmware **suppresses** as a case pair carries a
  blue **no preview** badge while the keyboard shows Shift held, and a note in the
  editor. The cell is still live — it is the uppercase — it is just not
  previewed. That distinction is the whole point of the two views: emptying such a
  cell in the spreadsheet to hide a redundant preview also destroys the uppercase,
  which is exactly what shipped once and was reported from hardware.
- **◌ dotted circle.** A combining mark can be drawn on the dotted circle (a
  `*_DC_*` named glyph from a `fontconvert -C` font) or bare (the mark's own
  codepoint in the script's block font). A cell that holds either form, and whose
  other form the fonts can draw, has a **Dotted circle ◌** box in the Key tab. The
  All tabs show how many marks of the layout have it, with **All ◌** and **No ◌** to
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
  `[os ...]` line. Its **Follow Windows** box in the OS view shows this. A change in
  the OS view unticks it, and that cell keeps its own position; ticking it again
  copies the Windows position.
- **AltGr / Shift+AltGr.** Many layouts type a second character with Shift+AltGr
  (Option+Shift on macOS), and a key has one AltGr legend. For each key with a
  Shift+AltGr character on the OS shown, the Key tab has two checkboxes under AltGr: tick
  the AltGr character, the Shift+AltGr character, or both, which draws them side
  by side. The choice is per OS. Windows writes the layout's AltGr cell (a normal
  Export line). Linux and macOS write an `altgr` entry in `os_legends.yaml`
  (Export line `[os linux] KC_M altgr: ...`), which is what the firmware draws on
  that OS. A character no font has can be ticked too: the tuner draws a box, and Export
  lists the character in a `#` line. The keyboard would draw `!`, so the glyph has to be
  added to the fonts before the change is merged (`check_glyph_coverage.py` fails).
  The characters come from the layout's reference on Windows and Linux
  (`lang/shift_altgr.py --typed`), else from `lang/altgr_levels.yaml` in the firmware
  (`lang/scripts/gen_altgr_levels.py`: CLDR for Windows, xkb for Linux, the macOS
  layout dumps for macOS). A key whose Shift+AltGr character is not on the keycap
  has a red **⇧AltGr** badge with that character. In the
  layout bar, a layout with such keys on the OS
  shown is underlined in red; the more keys, the stronger the red. A solid line
  means some key types a character only with Shift+AltGr (AltGr alone types
  nothing there).
- **All hints at once.** On a tab for all letters, digits or signs, two boxes set the
  AltGr or the Shift+AltGr characters of every key: of the whole layout, or of the tab's
  keys only. A key whose hint is another character (the kana, the Latin letters of
  Cherokee, a difference that is not decided) stays as it is unless **Also keys with
  another hint** is ticked. **Back to the loaded hints** undoes it. A layout without any
  AltGr hint gets the position most layouts use (50, 12).
- **Is Shift+AltGr really used?** The first line at the end of the editor says how often
  everyday writing in the language needs the Shift+AltGr characters on that OS:
  **daily**, **often**, **sometimes**, **rarely** or **no**, with one sentence that
  names the characters (from the firmware's hand-written `lang/altgr_usage.yaml`).
  The text after it sorts the characters: letters of the language's CLDR alphabet
  that no other layer or dead key types, capitals of base letters, letters of other
  languages, and symbols (`gen_altgr_levels.py`).
- **Stacked.** With both AltGr and Shift+AltGr ticked, **Stacked** draws Shift+AltGr
  above AltGr instead of beside it. The cell is the AltGr glyph, `\x18` (back to
  the legend origin), the cell's nudges again, `\f` steps up, then the
  Shift+AltGr glyph: `LATIN_0105 U"\x18\f\f…" LATIN_0104`. The gap starts at the
  AltGr glyph's height plus 2 px, at the size it is drawn; **−** / **+** change it
  in 2 px steps. Two full-size glyphs rarely fit the 40 px keycap: use it with the
  ½ AltGr hint. A stacked cell loads as a stack again, with its gap, after it is
  applied. While AltGr is held the legend is full size, so the firmware draws the
  two characters side by side there (`unstack_held()` in `render_key.c`); the
  **AltGr held** view shows that.
- **Keep the top** (Shift and AltGr cells): a legend taller than the keycap normally keeps
  its bottom and clips at the top. Ticked, it keeps its top and clips at the bottom.
  The box puts `\x1A` (HINT_TOP) first in the cell, after `\x19` when the cell is
  held-only (`legend_plan_clamp_keep_top()` in the firmware). It applies to the
  resting Shift preview, the resting AltGr hint and the AltGr-held legend; a legend
  that fits is placed the same way either way.
- **¾ size** (every cell): the legend is drawn at 3/4 size wherever it is not half size.
  The box puts `\x1B` (HINT_3Q) right before the glyph, after the cell's nudges, so a
  ½ preview stays half and the AltGr-held legend (which drops the `\x10`) is 3/4. A
  source pixel lands at 3/4 of its position and neighbours merge, so thin strokes
  stay (`kdisp_write_gfx_char_3q()` in the firmware). Use it for a legend taller
  than the 40 px keycap: the held AltGr legends of bo-CN, dz-BT, he-IL and yi-IL.
- **Accept the cut pixels** (resting Windows view, on a legend that clips; the Linux and macOS views can draw other legends, so they show every clip): the clipped pixels are
  accepted. The key is not flagged for them again, in the tuner or in
  `oled_preview.py --check-bounds`, unless the clipping grows. Export writes
  `[accept] KC_J shift = 5` (0 removes it); `apply_tuner.py` keeps these in the
  firmware's `lang/bounds_accept.yaml`. `--check-bounds --no-accept` lists them
  all again.
- **Export changes** copies the text and shows it → paste it back to whoever applies it.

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
