# Lichess (lichess.org): sources

Two specs, one per page type:

| spec | sets | loaded for |
|---|---|---|
| `lichess.yaml` | `lichess_template.mods.png` (same keys on every OS) | the analysis board, `/analysis` |
| `lichess_study.yaml` | `lichess_study_template.*` (Windows, Linux), `lichess_study_template_mac.*` (macOS) | a study (`/study/<id>`) and a broadcast round (`/broadcast/.../<round id>`) |

Rebuild with `fetch_icons.py`, then `scripts/generate_app_overlays.py` on each
spec.

## Shortcuts

Lichess is open source: repository `https://github.com/lichess-org/lila`
(AGPL-3.0-or-later), commit `53953fcd5d9881193286eec0be9c98bd02413464`
(2026-12-15). The keys are read from these files at that commit:

- `ui/analyse/src/keyboard.ts`: the analysis board keys, used by `/analysis`,
  a study, a broadcast and a finished game.
- `ui/analyse/src/study/studyKeyboard.ts`: the study keys, bound by
  `ui/analyse/src/study/studyCtrl.ts` for a study and for a broadcast.
- `ui/lib/src/chat/discussion.ts`: C focuses the chat on a page with a chat.
- `modules/web/src/main/ui/help.scala` (`analyse(isStudy)`): the page's own
  keyboard list (the `?` dialog), and the English names of the actions
  (`translation/source/site.xml`, `study.xml`).
- `ui/site/src/mousetrap.ts`: lila's key handler. A key acts only when no text
  field has focus. A single character (`?`, `$`) is matched as the typed
  character, so it is drawn where a US layout types it (Shift+/, Shift+4).
  Every other key is matched by its key name or physical digit key
  (`Digit1` ...), so it is the same on every layout.

### Analysis board (`lichess.yaml`, also in `lichess_study.yaml`)

| key | action | icon |
|---|---|---|
| Left, K | previous move | `prevmove.png` |
| Right, J | next move | `nextmove.png` |
| Up, 0, Home | go to start (Up first selects the previous variation at a fork) | `firstmove.png` |
| Down, $ (Shift+4), End | go to end (Down first selects the next variation at a fork) | `lastmove.png` |
| Shift+Left, Shift+K | previous branch | `prevbranch.png` |
| Shift+Right, Shift+J | next branch | `nextbranch.png` |
| Shift+Up / Shift+Down | previous / next line | `prevline.png`, `nextline.png` |
| F | flip board | `flip.png` |
| L | toggle local computer analysis | `engine.png` |
| Space | play best computer move (with the engine off: turn it on) | `bestmove.png` |
| X | show threat | `threat.png` |
| Z | toggle all computer analysis | `allanalysis.png` |
| A | best move arrow | `bestarrow.png` |
| V | variation arrows | `variationarrows.png` |
| E | opening/endgame explorer | `explorer.png` |
| Shift+Space | play the first explorer move | `explorermove.png` |
| B | board editor | `boardeditor.png` |
| H | menu | `menu.png` |
| ? (Shift+/) | keyboard shortcuts | `help.png` |
| Shift+C | show/hide comments | `comments.png` |
| Shift+I | inline notation | `inline.png` |
| Esc | (program mark) | `lichess.png` |

### Study and broadcast (`lichess_study.yaml` only)

| key | action | icon |
|---|---|---|
| C | focus chat | `chat.png` |
| D | comment this position | `comment.png` |
| G | annotate with glyphs (opens the glyph panel) | `glyphpanel.png` |
| N / P | next / previous chapter | `nextchapter.png`, `prevchapter.png` |
| Ctrl+Z (Cmd+Z on macOS, lila's `mod+z`) | undo arrow changes | `undoarrows.png` |
| Shift+S | search | `search.png` |
| Shift+H | edit study | `editstudy.png` |
| Shift+E | edit chapter | `editchapter.png` |
| Shift+N | add a new chapter | `newchapter.png` |
| 1..8 | move glyphs ! ? !! ?? !? ?! □ ⨀ | `glyph1.png` .. `glyph8.png` |
| Shift+1..8 | position glyphs = ∞ ⩲ ⩱ ± ∓ +− −+ | `posglyph1.png` .. `posglyph8.png` |
| Ctrl+Shift+1..8 (Ctrl on macOS too) | observation glyphs N ↑↑ ↑ → ⇆ ⊕ =∞ ∆ | `obsglyph1.png` .. `obsglyph8.png` |

The glyph keys and Shift+E / Shift+N act only for a member who can contribute
to the study. On a study page Shift+4 is the ⩱ glyph: its keydown binding
stops the keypress that would type `$`, so the study set does not draw "go to
end" on Shift+4.

### Left out

- Tapping Shift alone (cycle the selected variation) and tapping Ctrl alone
  (show/hide the current variation): a modifier key alone has no cell.
- C on `/analysis`: that page has no chat.
- M (focus the keyboard move input): only with the "keyboard move" setting,
  which is off by default (`ui/analyse/src/ctrl.ts`, `data.pref.keyboardMove`).
- The typed commands of the keyboard move input (`help.scala`,
  `keyboardMove`): these are words, not keys.
- The live game page (`ui/round/src/keyboard.ts`) and the puzzle page
  (`ui/puzzle/src/keyboard.ts`). A live game and a finished game have the same
  URL (`/<game id>`), and their keys differ: on a live game Z is zen mode,
  Shift+F and Shift+G are jokes (`yeet`, googly eyes), and Space, L, X, A, V,
  E, B do nothing. A finished game renders the analysis board
  (`app/controllers/Round.scala`, `analyseC.replay`) and has the keys of
  `lichess.yaml` plus C (chat). Neither is gated here.

### Browsers

No drawn key is reserved by Firefox
(`https://raw.githubusercontent.com/mozilla/gecko-dev/master/browser/base/content/browser-sets.inc`,
read 2026-12-15: its `reserved="true"` keys are Ctrl/Cmd+N, T, W, Shift+W,
Shift+P and quit). Chrome binds none of them either. So `lichess.yaml` serves
every browser and OS. `lichess_study.yaml` needs a macOS set only for Cmd+Z.

### URL gates

- Analysis board: `^https?://(www\.)?lichess\.org/analysis([/?#]|$)` (lila
  `conf/routes`: `/analysis` and `/analysis/*something`, a FEN or a variant).
- Study and broadcast:
  `^https?://(www\.)?lichess\.org/(study/\w{8}(/\w{8})?|broadcast/(?!\w{8}/players/)[^/?#]+/[^/?#]+/\w{8}(/\w{8})?)/?([?#]|$)`
  (a study, a study chapter, a broadcast round and a round's game; not the
  study and broadcast lists, `/clone`, `.pgn` or the players pages).

The tab title is a weak fallback. Every page is titled `<title> • lichess.org`
(`app/views/base/page.scala`). The analysis board is "Analysis board" only in
English (`trans.site.analysis`, translated into the user's language); a study
or broadcast is titled with its own name.

## Icons

| file | source | licence |
|---|---|---|
| `prevmove.png` | Fluent UI System Icons, "Caret Left" (`https://github.com/microsoft/fluentui-system-icons`, the commit `icon_fetch.py` pins) | MIT |
| `nextmove.png` | Fluent, "Caret Right" | MIT |
| `firstmove.png` | Fluent, "Previous" | MIT |
| `lastmove.png` | Fluent, "Next" | MIT |
| `prevbranch.png` | Material Symbols, `fast_rewind` (`https://github.com/google/material-design-icons`) | Apache-2.0 |
| `nextbranch.png` | Material Symbols, `fast_forward` | Apache-2.0 |
| `prevline.png` | Material Symbols, `keyboard_double_arrow_up` | Apache-2.0 |
| `nextline.png` | Material Symbols, `keyboard_double_arrow_down` | Apache-2.0 |
| `flip.png` | Material Symbols, `swap_vert` | Apache-2.0 |
| `engine.png` | Material Symbols, `memory` (a chip: the engine) | Apache-2.0 |
| `bestmove.png` | Fluent, "Bot" (the computer plays) | MIT |
| `threat.png` | Fluent, "Warning" | MIT |
| `allanalysis.png` | Material Symbols, `monitoring` (the evaluation chart) | Apache-2.0 |
| `bestarrow.png` | Fluent, "Arrow Up Right" | MIT |
| `variationarrows.png` | Material Symbols, `call_split` | Apache-2.0 |
| `explorer.png` | Material Symbols, `menu_book` (the opening book) | Apache-2.0 |
| `explorermove.png` | Material Symbols, `play_lesson` (a book with a play sign) | Apache-2.0 |
| `menu.png` | Fluent, "Navigation" | MIT |
| `help.png` | Fluent, "Question Circle" | MIT |
| `comments.png` | Fluent, "Comment Multiple" | MIT |
| `inline.png` | Material Symbols, `wrap_text` | Apache-2.0 |
| `chat.png` | Fluent, "Chat" | MIT |
| `comment.png` | Fluent, "Comment Add" | MIT |
| `nextchapter.png` | Fluent, "Document Arrow Right" | MIT |
| `prevchapter.png` | Fluent, "Document Arrow Left" | MIT |
| `undoarrows.png` | Fluent, "Arrow Undo" | MIT |
| `search.png` | Fluent, "Search" | MIT |
| `editstudy.png` | Fluent, "Edit" | MIT |
| `editchapter.png` | Fluent, "Document Edit" | MIT |
| `newchapter.png` | Fluent, "Document Add" | MIT |
| `boardeditor.png` | drawn in `fetch_icons.py` (`chessboard`): a 4x4 chessboard, 30x30, 1-bit | this repository (GPL-3.0-or-later) |
| `glyphpanel.png` | drawn in `fetch_icons.py` (`glyph_panel`): "!?" in Noto Sans Math inside a rounded frame | font: SIL OFL 1.1 |
| `glyph1..8.png`, `posglyph1..8.png`, `obsglyph1..8.png` | drawn in `fetch_icons.py` (`glyph_icons`): the annotation symbols in Noto Sans Math, `ofl/notosansmath/NotoSansMath-Regular.ttf` from `https://github.com/google/fonts` at commit `e7db6ca603fd4862010383ff17ffd6cc4ffac1c0` | font: SIL OFL 1.1 |
| `lichess.png` | game-icons.net, `skoll/chess-knight` (`https://game-icons.net/1x1/skoll/chess-knight.html`), by Skoll | CC BY 3.0 |

The annotation icons are drawn 1-bit at 36x30, one font size for all 24
symbols, and the spec places them 1:1 (`region: [36, 30]`, `mode: alpha`).
The single characters ⩲ and ⩱ merge into one blob at that size, so they are
drawn as "+" over "=" and "=" over "+"; "+−", "−+", "=∞" and the doubled
symbols are drawn as separate characters with a 2 px gap.

### ESC mark

Lichess's logo (the knight in `public/logo/`, and `public/favicon.ico`) is
NOT under the repository's AGPL licence. lila's `COPYING.md` lists it under
"Exceptions (non-free)": author sadsnake1, licence "Only use to refer to
lichess.org". That is not a free licence, so the logo cannot be shipped in
this GPL-3.0-or-later repository. The mark is a generic chess knight from
game-icons.net instead (by Skoll, CC BY 3.0), placed by the generator
(contain-fit into 37x32, right-aligned).
