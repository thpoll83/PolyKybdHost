# Device features over HID

Extracted from `CLAUDE.md` 2026-09-14. The prose is unchanged; only heading levels
and relative links were adjusted to suit a standalone file.

## Device features over HID

- **Glyph-script placement (protocol 26+)**: cmd 30's second byte centres the
  script's letters and digits (the original) or puts them in the top-left corner, so
  an overlay icon on the right of the keycap leaves them whole. On the wire it is an
  OP, `0` keep, `1` centre, `2` top-left: the reports are zero-padded, so a plain
  script set (data[3] = 0) keeps the placement, and `set_glyph_placement` sends
  script `0xFF` (keep) with the op. The reply adds the placement in data[4]. A closed
  range (`GlyphPlacement`, NACKed past 2). `PolyKybd.get/set_glyph_placement` behind
  `GLYPH_PLACEMENT_MIN_PROTOCOL=26`, `PolyCore`, `M_GLYPH_PLACEMENT_GET/SET`,
  `RemoteCore`, `polyctl glyph-script [script] --placement centre|top-left`, and the
  the "Script placement" row in Settings → Keyboard, disabled when the keyboard does
  not answer the read (older firmware).
- **Glyph-script override (protocol 9+; expanded set at v10)**: HID cmd 30
  (`GLYPH_SCRIPT`) selects a glyph-script *override* of the keycap language legends —
  `GlyphScript.STANDARD` (0, normal) or one of the fantasy/retro scripts from the
  `fantasy` font-pack bundle. The `GlyphScript` enum (`command_ids.py`) is append-only
  and byte-identical to the firmware `poly_glyph_script`: `TENGWAR=1`, then the v10
  expansion `RUNES=2, AUREBESH=3, SGA=4, CIRTH=5, IBMVGA=6, C64=7, AMIGA=8, APL=9,
  BRAILLE=10`. Wired like idle-style (cmd 28): `PolyKybd.get/set_glyph_script` +
  `GLYPH_SCRIPT_MIN_PROTOCOL=9`, `PolyCore.get/set_glyph_script`, `M_GLYPH_SCRIPT_GET/SET`,
  `RemoteCore`, and `polyctl glyph-script [standard|tengwar|runes|…|braille]` (choices
  derived from the enum). GUI: the **"Keycap Script"** tiles in Settings → Keyboard (built
  via `GLYPH_SCRIPT_LABELS` in `gui/keyboard_settings.py`); the first tile, Standard, is
  the reset. (A settings-dialog reset button duplicated it and was removed 2026-10-16.) Firmware persists the choice; the glyphs need
  the `fantasy` bundle flashed (auto on connect; regrown to `content_version 2` for the
  expansion — reshipped `polyhost/res/fontpack/fantasy.plyf` + `bundles.json`).
  **Open-ended index (v10+):** the firmware accepts ANY glyph-script byte `0..0xFE` and
  renders the normal legend for one it can't draw, so the host may offer more scripts
  than a given keyboard has (they silently degrade) and **adding a new script needs NO
  `__protocol__` bump** — just a new `GlyphScript` value + `GLYPH_SCRIPT_LABELS` entry +
  the shipped font. The `__protocol__` 9→10 bump happened once, to establish that
  open-ended contract (pre-v10 firmware NACKed unknown indices); don't bump it again for
  more scripts. `GLYPH_SCRIPT_MIN_PROTOCOL=9` is a `FEATURE_MIN_PROTOCOL` entry (see the
  range-connect note in [`protocol-gate.md`](protocol-gate.md)), so the Glyph-Script menu is disabled on a pre-v9 keyboard but
  the rest of the app still connects; within a glyph-script-capable device the script set is
  free to grow.
  - **Per-application face** (`services/keycap_face.py`): an overlay-mapping entry may set
    `glyph_script:` and `glyph_script_position:`. `PolyCore._track_keycap_face` submits a
    `keycap_face` job only when the wanted face changes. Before the first override the
    user's own script and placement are written to `keycap_face_restore.json` beside
    `settings.yaml`, and given back on switch-away, at shutdown and on the next connect.
    A choice made in the tray or `polyctl` while an override is on replaces the face to
    restore (`note_user_choice`).
  - **Each menu entry PREVIEWS its script** (2026-09-07): the icon is a two-glyph
    sample and the tooltip a longer one, drawn offline from the shipped
    `fantasy.plyf` by `services/glyph_script_preview.py` (Qt-free) and turned into
    a `QIcon` by `gui/glyph_script_icon.py`. STANDARD previews the normal Latin
    face from `res/preview/resident.plyf`, so the column reads as a comparison.
    Built on the submenu's first `aboutToShow` (30 ms for all 11), never at
    startup; a missing or malformed bundle leaves the menu exactly as it was.
    Four things were decided by rendering the real menu
    (`tools/render_tray_menu.py`, which now calls `_build_glyph_script_previews()`
    for the same reason it calls `_refresh_fontpack_action()` — a `grab()` fires no
    `aboutToShow`):
    - ⚠️ **The icon is TWO glyphs because a menu icon is a ~16 px SQUARE.** `QIcon`
      scales a pixmap to *fit*, so the six-glyph sample arrives about five pixels
      tall and reads as a smudge. The tooltip carries the rest.
    - ⚠️ **A glyph is scaled against the ALPHABET's ink box, not its own.** Braille
      'a' is a single dot; measured against itself it fills the icon as a solid
      white square. `ink_extent()` over `a..z` keeps the dot a dot — and keeps
      every entry of one script at one scale whatever sample it draws.
    - **The script's font is found by BLOCK BASE, not by position in the pack.**
      `0xE800 + (value-1)*0x40`, mirroring the firmware's `glyph_script_blocks[]`
      (`tools/glyph_script_demo.py` assumes pack ORDER instead — weaker). A pack
      that reorders or lacks a block then yields no preview rather than a preview
      of the neighbouring script; the firmware table is pinned in
      `tests/services/glyph_script_preview_test.py`.
    - **The tooltip image rides in the HTML as a base64 `data:` URI** — Qt's rich
      text loads those, so there is no temp file to write or clean up. The test
      draws it through a `QTextDocument` and counts lit pixels, because a tooltip
      whose image Qt cannot load renders as an empty box and says nothing.
      ⚠️ `QMenu.setToolTipsVisible(True)` is required — action tooltips are off by
      default, so without it the whole tooltip half is a silent no-op.

- **Keycap legend size (protocol 13+)**: HID cmd 34 sets how large a key's MAIN
  legend is drawn — `GlyphSize.SMALL` (the original face), `MEDIUM`, `LARGE`. Wired
  exactly like the glyph script: `PolyKybd.get/set_glyph_size` behind a
  `"glyph_size"` `FEATURE_MIN_PROTOCOL` entry, `PolyCore`, `M_GLYPH_SIZE_GET/SET`,
  the `RemoteCore` mirror, `polyctl glyph-size`, and the **"Keycap Size"** tiles
  in Settings → Keyboard, disabled when the keyboard does not answer the read.
  - ⚠️ **`GlyphSize` is a CLOSED range and that is the ONE way it differs from
    `GlyphScript` — do not "simplify" it to match.** An unknown SCRIPT index is
    accepted by the firmware and degrades to the normal legend, which is what lets
    the host offer faces a keyboard lacks without a protocol bump. An unknown SIZE
    is NACKed, because it would otherwise persist as a setting that silently renders
    small. So never send a value outside the enum, and don't expect a newer keyboard
    to take one. `tests/device/poly_kybd_capabilities_test.py` pins the contrast.
  - The bigger faces ship in the **`latinbig`** bundle (auto-flashed on connect like
    every other). Latin only: a CJK/Arabic/Indic legend, or a keyboard without the
    bundle, keeps drawing small — so selecting a size is always safe and takes effect
    on its own once the bundle lands.
  - **`tools/glyph_size_preview.py`** renders and clip-checks the sizes straight from
    the FIRMWARE's generated headers, mirroring `plan_main_legend()` coordinate for
    coordinate. `--check` is the gate to re-run after any change to the firmware's
    `latinbig` entries; `--out` writes the contact sheet the docs page uses. Same
    caveat as `oled_preview.py`: it is a Python model of the C and can drift.

- **Macros (protocol 15+)**: HID cmds 36/37/38 behind ONE `"macros"`
  `FEATURE_MIN_PROTOCOL` entry — splitting the gate would let the editor load a list
  from a keyboard that cannot save it. `PolyKybd.get_macro_info` /
  `read_macro_buffer` / `write_macro_buffer` / `get_macro_label` / `set_macro_label`,
  then `PolyCore.macro_list/macro_set/macro_clear`, `M_MACRO_LIST/SET/CLEAR`, the
  `RemoteCore` mirror, `polyctl macro list|get|set|clear`, and a **Macros tab in the
  keycode browser** (`gui/layout_dialog/macro_tab.py`).
  - **A tab, not a window.** The browser is already a `QTabWidget` whose "Layers &&
    Mods" page BUILDS a keycode rather than listing a fixed set, so a macro page is the
    same shape — and it puts authoring and placement in one view. `KeycodeBrowser`
    takes `core=None`; without one the tab is simply absent, and the existing tabs are
    not reordered (pinned by a test, same invariant as the developer-menu one).
  - ⚠️ **`PolyCore.macro_*` is WHOLE-BUFFER on purpose.** The bodies are NUL-delimited
    in one shared buffer, so writing macro 3 means rewriting everything after it;
    read-modify-write is the only shape that cannot corrupt a neighbour. A label-only
    edit skips the body write entirely. The mock device is backed by a real `bytearray`
    rather than a dict of strings for exactly this reason — a per-macro mock could
    never show a neighbour being clobbered.
  - ⚠️ **The label meter is in PIXELS, not characters, and that is not a nicety.**
    `polyhost/services/macro_label.py` mirrors the firmware's
    `kdisp_gfx_text_bbox` for the single-font ASCII case a label always is. Measured
    against the committed `nano_font.h`: `'email'` 25 px, `'work mail'` 48,
    `'password'` 49, `'Hello World!'` 61, `'WWWWWWWW'` **exactly 72** — so the real
    budget is ~12 characters, 8 in the worst case, and a character count is wrong in
    both directions. The three standalone UI faces are not in `load_all_fonts()`, which
    returns the `ALL_FONTS[]` priority list: no codepoint can reach them, so the
    firmware draws a label through a single-font array.
  - **What a macro can type is keystrokes, not characters.** `macro_body.encode_text`
    REFUSES anything outside printable ASCII + tab/newline rather than dropping it: a
    macro that silently types less than you asked for is worse than one that refuses,
    because you find out when it matters. Accented letters and emoji belong on the
    language/emoji layers, and the docs page says so.
  - `tools/macro_label_preview.py --check` renders the keycap the way the firmware's
    `render_macro_key()` composes it and counts pixels outside the 72×40 window (320
    cells, 0 clipped) — the same "verify by rendering" rule as `glyph_size_preview.py`,
    with the same caveat that it is a Python model of the C and can drift.
  - ⚠️ **The macro ICON lookup (`macro_look.load_render_fonts`) UNIONS the firmware
    headers with the shipped `.plyf` bundles — it must not choose between them, and
    that is the OPPOSITE remedy from `preview_data.choose_source` one section below.**
    Both face the same hazard (a checkout beside this repo is a working tree at
    whatever branch it is on), but the pairs differ: there, two renderings of the SAME
    data, so the newer wins; here, the headers carry the resident half and the bundles
    are what the host actually flashes, and either can be ahead. Preferring the
    headers alone previewed the stale set — a slot's Mayan numeral drew as `M3`
    because `symbol.plyf` v9 ships that font while a clone on `PolyKybd` has no such
    header, and the keyboard drew it perfectly well (field, 2026-09-08). The union is
    safe by construction: `find_glyph` stops at the first font covering the codepoint,
    so appending can only ADD hits. **It fixes the icon PICKER for the same reason** —
    it enumerates candidates from the bundles and then looks each one up, so a glyph
    the headers lacked was dropped from the grid and could not be chosen at all.
    Without a checkout the resident half comes from `res/preview/resident.plyf`
    (source `"shipped"`). ⚠️ The `(no glyph)` warning needs the RESIDENT faces, so it
    shows for `"headers"` and `"shipped"`, not for `"packs"`; keep that meaning if the
    value is reworked.
  - **The three caption faces come from the preview data, not from the headers.** The
    keymap editor builds one `MacroKeycapRenderer` with `KeycapPreview.status_faces()`
    and hands it to the Macros tab, so an installed host draws macro keycaps on the
    board, in the key list and in the tab. Tests that need these faces must not skip
    without a firmware checkout.

- ⚠️ **`tools/apply_tuner.py`'s export grammar CANNOT express the `caps` column** —
  its key-line regex is `base|shift|altgr`, matching what the keycap tuner emits, and
  the LUT's four sub-columns are lower/upper/**caps**/AltGr. A bulk edit that touches
  caps cells therefore cannot go through the CLI: **import the module and call its
  `set_cell()` / `str_cell()`** so the surgical `sheet2.xml` path (which preserves the
  other sheets' formula caches) is still the same tested code. ⚠️ Those two are only
  the XML edit — `set_cell()` RETURNS the modified sheet and persists nothing, so the
  caller still owns the language-column arithmetic (`base = 2 + langs.index(lang)*4`,
  `+0/1/2/3` for base/shift/caps/AltGr), rewriting the zip entry, and the `cog -r
  lang_lut.c` afterwards. The whole loop, with its verification steps, is the
  firmware repo's `tune-lang-lut-cells` skill; this note is only about which half
  the CLI cannot do. Hit on 2026-09-03,
  where 14 of the 117 cells drawing `§ £ ± µ` were caps. Widening the regex is a
  bigger change than it looks — the tuner never emits `caps`, so the grammar would
  gain an arm nothing exercises.

## Device features over HID (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


The per-feature device commands — **glyph script** (cmd 30, v9+, with the v10
open-ended index and the rendered menu previews), **keycap legend size** (cmd 34, v13+),
and **macros** (cmds 36/37/38, v15+, behind one `"macros"` gate) — are wired identically:
`PolyKybd` accessors behind a `FEATURE_MIN_PROTOCOL` entry, `PolyCore`, an `M_*` control
method, the `RemoteCore` mirror, a `polyctl` subcommand and a gated tray submenu. The
full wiring, the preview rendering and the label-measurement rules are in
[`docs/device-features.md`](device-features.md).

- **The idle TIMEOUT (cmd 40, v18+) is the same wiring one more time**, gated on
  `"idle_timeout"`: six fixed presets (15 s…5 min) replacing what was a compile-time
  2 minutes in the firmware (default 1 minute since firmware 1.30.0). ⚠️ **Its reply
  carries the duration in SECONDS as well as the preset index, and the UI labels from the SECONDS** — that is the only way a
  host older than a firmware which adds a preset renders "10 min" instead of "preset
  6". `IdleTimeout.label_for()` is the one place that decides; don't relabel from the
  local enum. The SET range stays closed (see the GlyphSize/GlyphScript note below —
  this one follows GlyphSize).
- **The display TURN-OFF (cmd 40 again, v44+)** is gated on `"turn_off"`: five presets
  (5, 10, 20 default, 30, 60 min, `TurnOffTime`) in its own range of cmd 40's argument
  byte, `0x80 + preset` to set and `0xFE` to read, which firmware v18..v43 NACKs. The
  reply has the idle-timeout shape and is labelled the same way
  (`TurnOffTime.label_for()`). Settings > Keyboard shows it as "Displays off after";
  `polyctl turn-off [5min|…|60min|now]`; control methods `turn_off.set/get/now`.
- **"Turn off now" (cmd 15 value 2, v44+)**, `PolyKybd.turn_off_now()`, gated on
  `"turn_off"` because older firmware reads 2 as "start idle". On macOS the core sends it
  from the `dark_wake` worker periodic (`services/dark_wake.py`): when the wall clock
  jumped more than 5 s between two 1 s ticks (the system slept) and the main display is
  still asleep, the wake was a DarkWake, whose USB resume lit the keycaps. When the
  display wakes later, the core sends cmd 15 value 0. Field case: 2026-12-16 bundle,
  seven DarkWakes of 2.5 to 15 min with the keycaps lit.
- **The tap-hold terms (cmd 44, v29+) are the same wiring again**, gated on
  `"tap_terms"`, except the tray entry is a dialog (`gui/tap_terms_dialog.py`), not a
  submenu: tapping term 100..500 ms and Flow Tap term 0..300 ms (0 = off) in 10 ms
  steps, both CLOSED ranges (`TapTerms` in `command_ids.py`, mirror of firmware
  `base/tap_terms.h`). One report carries both terms; `None` in
  `set_tap_terms()` is sent as `0xFFFF` (keep). The reply has both terms and a flags
  byte; bit 0 clear means the build has no Flow Tap (split42), and the dialog then
  disables that field. The dialog snaps a typed value onto the 10 ms grid, because
  the firmware NACKs anything off it.
- **Auto Shift (cmd 44 again, v30+) is gated on `"auto_shift"`, separately from
  `"tap_terms"`.** `set_tap_terms(auto_shift=, auto_shift_ms=)` appends `data[7]` (0
  keep, 1 off, 2 on) and `data[8..9]` (timeout, 0 keep; 100..500 ms in 10 ms steps).
  ⚠️ A v29 keyboard ACKs those bytes and ignores them, so the host refuses an Auto
  Shift value below v30 instead of reporting a success that changed nothing. A
  terms-only set sends the 5-byte v29 form, which a v30 keyboard reads as "keep Auto
  Shift". The reply's flag bit 1 says the firmware has Auto Shift, bit 2 that it is
  on, and `data[8..9]` is the timeout; a v29 reply has bit 1 clear, so
  `auto_shift_available` is False. The dialog sends only what changed, and the
  default timeout is 180 ms (QMK's 175 is off the grid). Caps Word needs no host
  side: it is a keycode (`CW_TOGG`) or both Shift keys.
- **Key attention (cmd 47, v32+)** runs the first-run tutorial's focus ripple on one
  key: `PolyKybd.key_attention(row, col, count, period_ms)` and
  `key_attention_cancel()`, control method `key.attention`, `polyctl attention ROW COL
  [--count N] [--period-ms MS]` / `--cancel`. `row`/`col` are the matrix position;
  the keyboard NACKs a key without a display. `count` 0 runs until cancelled; the
  period is a CLOSED 2300..10000 ms range (one ripple runs 2.2 s), refused on the host
  before it is sent. A cancel lets a running ripple finish. split72 draws it; split42
  ACKs and draws nothing. No tray entry: it is for programs (tutorials, the layout
  editor), not a setting.
- **The key guide (cmd 47 op 2, v34+, gate `key_guide`)** runs the same ripple along a
  path of layer keys: `PolyKybd.key_guide(steps, target_layer, count, period_ms)`,
  `steps` up to 4 `(row, col, layer)`. The keyboard rings the step whose layer is the
  active one and ends on `target_layer`. Its one user is the first-time MIDI guide
  (`services/midi_guide.py`, mapping key `midi: true`, `PolyCore._track_midi_guide`),
  which finds the path in the keymap read from the keyboard, so a remapped Fn or MIDI
  key is followed. Each step must go to a higher layer, because the keyboard picks the
  step by the highest active layer. Control method `key.midi_guide`,
  `polyctl attention --midi [--reset]`.
- **Screen effects (cmd 52, v42+, gate `screen_fx`)** run the firmware's particle
  engine over every keycap display: `PolyKybd.screen_effect(payload)` with the 48 bytes
  `services/screen_fx.encode(spec, seconds)` returns, or `None` to stop. The firmware
  knows no effect by name; presets (snow, rain, stars, bubbles, confetti, fireworks, blizzard) are specs in
  `services/screen_fx.py`, which also checks every field against the firmware's limits
  before anything is sent. Control method `screen.fx` (`{"effect": preset | "custom" |
  "off", "seconds": N, "spec": {...}}`), `polyctl fx PRESET --for N`, `polyctl fx custom
  --spec FILE`, `polyctl fx off`, MCP tool `screen_effect`. split72 draws it; split42
  NACKs a start and ACKs a stop. No tray entry.
- **The agent keys (cmd 45 AI, cmd 46 AI_CARD, v31+, prototype)** put AI agent
  sessions on the number row: `PolyKybd.ai_query/ai_set_keys/ai_read_events/
  ai_upload_card` behind the `agent_keys` gate, driven by
  `services/agents/controller.py` from PolyCore's 1 s `agents` periodic. The states
  are a CLOSED range (`AgentState`). The 12 cards (10 number keys,
  then `-` dictation and `+` next waiting agent) borrow pool slots from the MRU cache
  as "aside" entries (`OverlayMRUCache.allocate_aside`) and are written straight into
  them (cmd 46 bypasses the display->pool mapping). Nothing is reserved: a program
  switch evicts a card before any app image, and the next `agents` pass uploads it
  again. A card never evicts the newest switch's images; with no room it is not
  shown. Design and open values:
  [`agent-registry-plan.md`](agent-registry-plan.md).
- **Runtime combos and tap dance (cmd 48, v33+) are gated on `"combos"`.** The device
  layer is per record (`get_combo_info`, `get_combo_record`, `set_combo_record`,
  `commit_combos`); the core is per table (`combos_get` reads all 16 + 16 slots in one
  call, `combos_set` validates every given slot, writes them and commits), and so are
  the control methods and `polyctl combo` / `polyctl tapdance`. Both record kinds are
  CLOSED (`Combos` in `command_ids.py`, mirror of firmware `base/combo_store.h`). A set
  changes the keyboard's RAM only; the commit writes its flash and copies the records
  to the other half, and reports whether the other half stored them (the firmware
  compares the two halves' flash CRCs). Tap dance slot n is
  the keycode `TD(n)` (0x5700 + n), drawn "Tap dance n+1"; polyctl numbers slots from 1
  to match. The DOOM monolith firmware answers INFO with "not available".
  The layout editor has a Combos tab and a Tap Dance tab beside Macros
  (`gui/layout_dialog/combo_tab.py`). Each reloads on show, saves one slot per
  `combos_set` call, and shows the core's refusal on older firmware instead of an
  editor. The Tap Dance tab's "Use on selected key" writes `TD(n)` to the grid. The
  key fields and polyctl read keycodes with one parser,
  `services/keycode_text.py` (names, hex, `MO(n)`/`TO(n)`/`TG(n)`/`TD(n)`, `S(KC_9)`).
- **User language slots (cmd 51, v48+) are gated on `"user_lang"`.** v48 stores a 9-byte
  language tag per slot (`la-VA`, `haw-US`) and gives the slots the fixed language numbers
  252..254; v49 (`"lang16"`) moves them to 8189..8191 and reports the slot's number and
  overridden built-in as 16-bit values at `[26..29]`, which `get_user_lang_info` reads
  from v49 on. The host does not send the v41..v47 code form, so older firmware has no
  slots here.
- **The keyboard types user languages from v52 (`"user_lang_outputs"`).** cmd 51 ops 6..9
  store the output section (`services/user_lang_outputs.py`) next to the legends of a
  slot; op 10 sets the typing mode, which is in the keyboard's RAM: 0 = physical keys,
  1 = remaps, 2 = remaps and Unicode, 3 and 4 = also the legends of a language without
  outputs, 3 for a computer with US English active. `core/language_typing.py` chooses it.
  In modes 2 to 4 a dead key adds its accent to the next letter; the pairs are in font-pack
  slot 10 (`docs/fontpack.md`).
  A language in the setting `type_as_unicode` (Korean from v58,
  `"hangul_typing"`: the keyboard makes the syllables; Japanese from v61, `"kana_typing"`: it makes
  the kana; for kanji and for Chinese, from v62, see the next point) gets 3 or 4,
  and the tray selects US English instead of its layout (`us_layout_active` of each input
  helper confirms that). Any other built-in language gets 0. A user language gets 0 when the
  tray reports that an installed layout types it; else 2 when this computer takes Unicode input (WinCompose,
  the macOS event tap, a running `ibus-daemon`), else 1. An output for a legend with a
  mark glyph is stored as its characters, so the firmware needs no glyph table. Outputs
  kept in `user_language_outputs/` for an older keyboard move to the keyboard on the
  first connect at v52. The largest firmware image is
  `FW_UP_MAX_SIZE` 0x1D3000 bytes from v52.
- **The host turns kana into kanji, and Pinyin, Zhuyin and Cangjie into Chinese, from v62
  (`"text_conversion"`, cmd 55).** The setting `kanji_conversion` (off by default) turns kanji
  on. Chinese needs no second setting: the language in `type_as_unicode` is enough.
  `core/text_conversion.py` runs as a periodic of the device worker while the keyboard shows
  one of these languages and types it itself (mode 3 or 4). `KINDS` has the files of each
  language, and the files of one language are in memory at a time. It reads the text that waits on the keyboard every 20 ms, 50 ms when none
  waits and 0.5 s for other languages, and sends the candidates as pictures into the overlay
  pool (at most 120 slots, as "aside" entries like the agent cards) and as a list of slots for
  the keys 1 to 0. Space, a key with Intl held and the page arrows are requests that the next
  read returns. When no read comes for 1 second, the keyboard types the kana, and sends the
  Chinese keys to the computer as normal key presses.
  ⚠️ The text is what the user types: no log line, error message or status field has it.
  - `services/ime/packages.py` downloads the dictionary of Mozc and the font IPAexGothic
    (36 MB, 103 MB on disk, cache folder `ime/ja-1`), for zh-CN and zh-HK the font Noto
    Sans SC and our word lists (9 MB, 13 MB, `ime/zh-2`), and for zh-TW our word list with a font
    (6 MB, 8 MB, `ime/zh-tw-2`). The SHA-256 of each is in the source. Noto Sans SC draws
    traditional characters in the shapes of mainland China, so zh-TW has its own font: Noto Sans
    TC, cut to the 16,296 characters of its list. zh-HK still uses Noto Sans SC.
  - `services/ime/japanese.py` asks MeCab (`mecab-python3`) for whole sentences and for the
    first words: at most 30 candidates. There is no `mecab-python3` for Windows on ARM and
    Python 3.15; the setting then reports that the dictionary could not be loaded.
  - `services/ime/chinese.py` needs no package. Its word lists are
    `public/ime/chinese-words-2.zip` and `chinese-tw-2.zip` in polykybd-docs, with the sources and
    licenses beside them. `packages.py` downloads them from one commit of that repository.
    `scripts/build_chinese_words.py` makes both files. `chinese.py` gives at most
    150 candidates, because one Pinyin syllable can have more than 100 characters. The digit
    keys pick without Intl for Pinyin and Cangjie. In Zhuyin they type letters.
  - `services/ime/picks.py` keeps what was picked in `kanji_picks.json` in the config folder:
    5000 readings with 3 texts each. The log bundle does not have the file.
  - `services/ime/pictures.py` draws a candidate at its final size, and each strip of it is
    one compressed record of at most 54 bytes.
- **A user language has a Shift+AltGr level from v55 (`"user_lang_shift_altgr"`).** The level
  is `shift_altgr` next to `normal`, `shift`, `caps` and `altgr`. The output section then has
  version 2: 54 more kinds and the 54 Shift+AltGr legends. A language without that level
  still gets version 1. On v52 to v54 the device layer refuses a language with it; before
  v52 the host keeps the section in its file, and an installed layout types the level.
- **A user language can show a chosen flag from v53 (`"user_lang_flag"`).** cmd 51 op 1 with
  flag bit 1 takes the number of a built-in language after the tag, and op 0 reports it at
  `[37..38]` (`0xFFFF`: none). The host names it by that language's code
  (`write_user_lang(flag="deDE")`, `polyctl lang define --flag deDE`).
  `services/user_lang_flags.py` lists each flag once for the window. A write without a flag
  goes back to the flag of the tag's country; an assistant's write keeps the one that is set
  when the language tag stays the same.
- **A user language can show its own picture as the flag from v54 (`"user_lang_picture"`).**
  Flag number `0xFFFE` stands for it, and the 280 bytes (56 x 40, 1 bit per pixel) with their
  CRC32 follow the legends in the upload. On this computer it is a `flag` value too:
  `"picture:"` and the bytes in base64 (`services/user_lang_picture.py`), so undo, the check
  before a write and the RPC need no other field. `convert()` gives a rectangular picture the
  wave and the outline of the keyboard's flags (`WAVE_TOP`/`WAVE_BOTTOM`, from the firmware's
  `keys_com/slot_flag_art.h`). A picture with transparent parts keeps its shape, and a black
  and white one of exactly 56 x 40 is taken pixel by pixel. Window: *Choose a picture…* in the
  flag box; command line: `polyctl lang define --picture FILE`.
- **A user language can have a chosen writing direction from v56 (`"user_lang_direction"`).**
  The keyboard mirrors the brackets of a language that is written from right to left. Without
  a choice the letters of A to Z decide (`user_languages.right_to_left()`), which is wrong for
  a layout with Latin letters without Shift. cmd 51 op 1 takes flag bit 2 for left to right
  and bit 3 for right to left, and op 0 reports the choice at `[43]` (0: none). On this
  computer it is `direction`, `"ltr"` or `"rtl"`. It is part of undo and of the check before a
  write, like the flag. An assistant's write without one keeps it, and `"auto"` removes it.
  Window: *Writing direction* in the language settings; command line: `polyctl lang define
  --direction rtl`.
- **16 user languages from v51 (`"user_lang16"`).** Index 0..15 has the language number
  8176 + index; the three user languages of an older keyboard keep 8189..8191 and are
  index 13..15. `PolyKybd.user_lang_count` is 16 on v51 and 3 on v48..v50, and the
  device, core, MCP and `polyctl` refuse an index outside it. cmd 53 ops 0 and 3 and
  cmd 27 still list at most 3 user languages, so a v51 host reads all of them with
  cmd 53 op 4 (`_read_user_langs`: 4 entries of flags, code and tag per report).
  A new language has the fixed code `qaZZ`..`qpZZ`; only `qaZZ`..`qcZZ` are in the frozen
  `iso_lang_country` table, which op 4 does not need. A built-in language after set 15 is not
  in that table either; only its country must be in `COUNTRY_CODES`.
- **cmd 27 starts with a 2-byte count (LE) from v49 to v58 (`"lang16"`)**, one byte before.
  `_enumerate_lang_packed` reads the width by protocol and decodes the pairs in groups of
  255 with the frozen `iso_lang_country.decode_packed`. A count above 8192
  (`MAX_LANG_COUNT`, the firmware's language keycode range) is refused before any
  continuation report is read. The device layer (`get_user_lang_info`, `write_user_lang`,
  `clear_user_lang`, `read_user_lang`) does a whole upload in one call: begin with the
  tag, 62 chunks of 56 legend bytes, commit with the CRC32. It reads the language list
  again after a write or clear, because a slot with a new language is appended to the
  list. The keyboard lists that slot under its fixed code (`qaZZ` for index 0 up to
  `qpZZ` for index 15, `UserLang.slot_code`); `_apply_slot_aliases` names it after its tag instead
  (`la-VA` → `laVA`, `haw-NZ` → `hwNZ` when a built-in uses `hw` for `haw`), so the tray
  menu and the OS layout switch see a language code. `change_language` sends the fixed
  code back. A slot whose alias is taken or cannot be made keeps its fixed code. `services/user_languages.py` turns key → legend
  descriptions into the 3456 legend bytes and back. `services/user_lang_outputs.py` adds
  what a key types ("output": its legend, other characters, another key, or a dead key).
  A keyboard before v52 has no place for outputs, so the host also keeps them in
  `<config folder>/user_language_outputs/<tag>-<CRC32 of the legends>.bin`, in the format
  the keyboard stores. Two keyboards with the same tag and the same legends share the
  file on one computer. On Linux with Wayland (`input/xkb_install.py`), on macOS
  (`input/mac_install.py`) and, as an experiment, on Windows (`input/win_install.py`) they can be installed as a keyboard layout: only the buttons in the window
  (`gui/user_layout_dialog.py`) call it, never a tool of the MCP server. `user_lang_tag` in the core's status is the
  tag of the active language when it is a user language, and the GUI's
  `_switch_os_language()` selects the layout of that tag first, then the OS layout of the
  code. Tray menu → Custom languages opens the
  second tab of the keymap window (`gui/keyboard_editor.py`; [`layout-editor.md`](layout-editor.md)
  → *The window*). That tab (`gui/user_languages_tab.py`) edits one slot at a time: legends and
  outputs. It shows the board of the keymap editor (`gui/user_lang_board.py`; both build it with
  `gui/layout_dialog/board_scene.py`) with the default layer of the keyboard. Its
  keycaps come from `KeycapPreview.render_user_key()`, which follows the firmware's
  `get_setting()`: the offsets of the built-in a slot overrides, or en-US's, and de-DE's
  AltGr offsets for a key group (letters, numbers, symbols) where those are 0,0.
  "Language settings…" (`gui/user_lang_settings.py`) holds the tag, the flag, the two options,
  the import and "Empty this custom language…".
  The language field lists the languages that fit the typed text (`services/language_tags.py`,
  names and country pairs from CLDR in `res/language_tags.json`, written by
  `scripts/build_language_names.py`) and says what a tag means. It asks before it saves a
  language that is not in use in the country (te-ST), also when an imported file names it. The last entry is a made-up language:
  `qaa-ZZ`, `qab-ZZ`, … ISO 639 keeps qaa to qtz for private use. Windows lists it as
  "Private use (qaa-Latn-ZZ)", without a three-letter abbreviation.
  The user can name the installed layout on Windows (`Layout Display Name` in the registry,
  the grey second line of the input switcher) and on Linux (`<description>` in `evdev.xml`).
  On macOS the name is a part of the id of the input source, so there is no name field.
  "Import a CLDR keyboard…" fills the window from a CLDR Keyboard 3.0 file
  (`services/cldr_keyboard.py`): the five levels, and a dead key for each rule that puts
  one accent on a letter. The window lists what it leaves out (Shift+Caps Lock, other rules).
  `res/cldr_keyboard/` holds the files that every CLDR layout imports.
  The window passes the language it showed as `expected`: the core refuses to replace or
  empty a slot that holds another one (a different keyboard, a change by another client),
  and writes the old language back when a failed upload emptied the slot. Nothing is kept
  for a later connection: when the keyboard is unplugged during the upload, the old
  language is lost.
  The core has `user_languages_get`,
  `user_language_define` and `user_language_clear`, plus the logged `assistant_*`
  versions the MCP server uses; `polyctl lang slots|define|clear`. The tray language
  menu shows a new slot after a change in the window, else at the next connect. Firmware: `keys_com/user_lang.c`,
  `docs/features/user-languages.md`.
- **The language list comes from the language set (cmd 53, v46+), gated on `"lang_set"`.**
  `enumerate_lang` asks for the set version, a CRC32 of the built-in codes, their count and
  the user slots' codes in one report. When `res/lang_sets.json` has that set with that
  count and CRC, the host uses its own list (`services/lang_sets.py`). Otherwise it pages
  the codes, 14 per report, and checks them against the CRC. After a NACK or a
  mismatch the host reads cmd 53 again (from v51), then the cmd 27 list, which firmware
  below v46 uses. From v59 the firmware NACKs cmd 27
  (`PACKED_LANG_LIST_RETIRED_PROTOCOL`), so the connection has no language list when cmd 53
  fails twice. `res/lang_sets.json` is a copy
  of the firmware's `lang/lang_sets.json`; add a new set there and copy it here when a
  firmware release adds languages, and release the host first.
- **Language tags (cmd 53 ops 2 and 3, v47+), gated on `"lang_tags"`.** After the list,
  op 3 gives a CRC32 of the 9-byte tags (language 3, script 4, country 2) and the slot
  tags. When `res/lang_sets.json` has the set's tags with that CRC, the host uses them;
  otherwise op 2 pages them, 6 per report. `PolyKybd.lang_tag(code)` returns the tag
  (`haw-US` for `hwUS`), or `xx-YY` from the code below v47 or when the tags failed. A
  failure here keeps the language list. From v47 the language keycodes are
  `0xA000 + language number`; the layout editor names an unnamed one `LANG(n)`, and
  `UM(n)` below it.
- **Regional flags (cmd 54, v50+), gated on `"regional_flags"`.** A 64-bit mask: bit n
  makes the keyboard draw the regional flag with bit n (`res/fontpack/lang_flags.json`,
  `"regional"`, copied from the firmware's `lang/regional_flags.yaml`) instead of the
  national flag. `services/regional_flags.py` decides the mask on every connect and on
  a change of `regional_flags` or `brightness_allow_online_location_lookup`. Without a
  known location the mask is 0 (national flags only); otherwise a flag is set unless a
  known source names a blocked place. The keyboard stores the mask in EEPROM.
  `polyctl regional-flags [get|set MASK|apply]`. The tray and the language menu show a
  language's regional flag while its bit is in the mask the keyboard last confirmed
  (`PolyCore.regional_mask_sent`, event `regional_mask`, `regional_mask` in the status),
  and otherwise its national or default flag (fr-NC: France).
- **Flag icons (`services/flag_icons.py`)** come from the firmware's designs:
  `services/regional_flag_designs.py` is a byte-identical copy of qmk_firmware
  `keyboards/polykybd/fonts/regional_flags.py` (`ICONS`). A regional flag without a
  block list ships as `res/flags/regional-<id>.png`, and the drawn flag of a language in
  `lang_regions.CUSTOM_FLAG` (Yiddish and the ancient scripts) as `custom-<id>.png`, both
  written by `scripts/build_flag_icons.py` (`--check` compares). A flag with a block
  list ships as no file: the tray draws it in memory while its bit is set. A flag that
  reuses a country glyph (Kanak, Taiwan) shows that country's icon.
- **Location (`services/location_service.py`)** is shared by the daylight brightness
  and the regional flags: the OS region, the time zone (`zone.tab`; `Europe/Simferopol`
  also counts as UA-43) and the online lookup: HTTPS to our own Cloudflare Worker
  `poly-geo` (`geo-lookup/`), kept for a day, retried at most once an hour after a
  failure. The setting `brightness_allow_online_location_lookup` ("Online location
  lookup") allows the online lookup for both; change the provider there only. The time
  zone is logged at INFO, the coordinates and the places only at DEBUG. When the online
  lookup first succeeds, the regional mask is decided again.
- ⚠️ **`expect(Cmd.X)` matches only the two `P<cmd>` bytes, which a NACK carries
  too** — so `send_and_read_validate` returning True says the reply arrived, never
  that the firmware accepted it. On a CLOSED range that is the difference between a
  refusal and a silent success: read the verdict at `reply[2]` (`.` accept, `!`
  refuse) before reporting one. `set_idle_timeout` does, and validates the preset
  through the enum before any I/O; `set_glyph_size`, `set_idle_style` and
  `set_glyph_script` still have the older prefix-only shape.
- ⚠️ **`GlyphSize` is a CLOSED range and `GlyphScript` is OPEN — that asymmetry is
  deliberate, and it is the one way they differ.** An unknown SCRIPT index is accepted
  by the firmware and degrades to the normal legend, which is what lets the host offer
  faces a keyboard lacks **without a protocol bump**. An unknown SIZE is NACKed, because
  it would persist as a setting that silently renders small. Never "make them
  consistent"; `tests/device/poly_kybd_capabilities_test.py` pins the contrast.
- ⚠️ **`PolyCore.macro_*` is WHOLE-BUFFER on purpose** — the bodies are NUL-delimited in
  one shared buffer, so read-modify-write is the only shape that cannot corrupt a
  neighbour.
- ⚠️ **The macro label meter is in PIXELS, not characters** (`services/macro_label.py`
  mirrors the firmware's bbox): the real budget is ~12 characters, 8 in the worst case,
  and a character count is wrong in both directions.
- ⚠️ **`tools/apply_tuner.py`'s export grammar cannot express the `caps` column** — a
  bulk edit touching caps cells must import the module and call `set_cell()`, which
  returns the sheet and persists nothing. The whole loop is the firmware repo's
  `tune-lang-lut-cells` skill.

