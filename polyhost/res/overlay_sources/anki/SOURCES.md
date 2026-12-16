# Anki overlay: sources

One spec, `anki.yaml`, for Anki's main window (deck list, deck overview and
reviewer) on Windows and Linux: `anki_template.*`. Rebuild with
`fetch_icons.py`, then `scripts/generate_app_overlays.py` on the spec. No
macOS set: macOS apps are covered by the automatic shortcut collection.

## Shortcuts

- **Source:** `https://github.com/ankitects/anki`, commit
  `d0d3522d3a27abab0b35cc192a90a85033fdc474` (2026-12-15):
  - `qt/aqt/reviewer.py`: `Reviewer._shortcutKeys` (the reviewer keys) and
    `Reviewer._contextMenu` (the same keys, as the More menu lists them).
  - `qt/aqt/profiles.py`: `default_answer_keys`, the answer keys 1 to 4.
  - `qt/aqt/flags.py`: the seven flags, set with Ctrl+1 to Ctrl+7.
  - `qt/aqt/main.py`: `AnkiQt.setupKeys` (D, S, A, B, T, Shift+T, Y and
    Ctrl+: on every screen of the main window), `setupMenus`, and F11 for
    Full Screen.
  - `qt/aqt/overview.py`: `Overview._shortcutKeys` (O, R, E, C, U on the deck
    overview).
  - `qt/aqt/forms/main.ui`: the menu shortcuts (Ctrl+Q, Ctrl+P, Ctrl+Z,
    Ctrl+Shift+Z, F1, Ctrl+Shift+P, Ctrl+E, Ctrl+Shift+I, /, F, Ctrl+Shift+N,
    Ctrl+Shift+A, Ctrl+0).
- **Manual:** `https://docs.ankiweb.net/studying.html` (source
  `ankitects/anki-manual`, `src/studying.md`, commit
  `5e42c2c4bfc6ef3af87a995920137c8d4ca6771e`): Space and Enter show the answer
  and then answer Good; 1 to 4 are Again, Hard, Good, Easy; / is Study Deck.
  It agrees with the source.
- **Process names:** see the mapping notes in the report. Not checked on a
  running install.

### Keys with two meanings

The reviewer and the deck overview are two screens of one window. Three keys
do different things on them; this set draws the reviewer meaning:

| Key | Reviewer (drawn) | Deck overview |
|---|---|---|
| E | Edit note | Empty filtered deck |
| R | Replay audio | Rebuild filtered deck |
| U | Undo | Unbury |

O opens the deck options on both screens. C (custom study) works only on the
deck overview, and the reviewer has no C key, so it is drawn with that note in
its label.

### Not drawn

- The Korean aliases of the reviewer keys (`ㄷ`, `ㅡ`, `ㄱ` and others):
  they need a Korean layout.
- Ctrl+M (minimize): macOS only. On Windows and Linux the delete-note key is
  Ctrl+Delete; Ctrl+Backspace is the macOS key.
- ESC, which holds the ESC program mark (ESC closes dialogs).
- The Browse, Add and Edit windows. They are separate windows of the same
  process with their own keys (for example Browse: Ctrl+F find, Ctrl+N and
  Ctrl+P next and previous card, Ctrl+K mark, Ctrl+J suspend, Ctrl+D change
  deck, Ctrl+E add notes), several of which mean something else in the main
  window. They would need their own set, gated by window title.

## Icons

| File | Source | Licence |
|---|---|---|
| `sync`, `addons` | Microsoft Fluent UI System Icons (`Arrow Sync`, `Puzzle Piece`), from `https://github.com/microsoft/fluentui-system-icons/tree/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets` (the commit `icon_fetch.py` pins), through `icon_fetch` | MIT |
| every other single icon (`showanswer`, `editnote`, `more`, `replayaudio`, `mark`, `_bury`, `_suspend`, `_flag`, `cardinfo`, `decks`, `study` and the rest of `FLUENT` in `fetch_icons.py`) | Material Symbols, from `https://github.com/google/material-design-icons/tree/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7` (the commit `material_symbols.py` pins), through `icon_fetch`; the name of each is in `FLUENT` in `fetch_icons.py` | Apache-2.0 |
| `burycard`, `burynote`, `suspendcard`, `suspendnote`, `flag1` .. `flag7`, `previnfo`, `customstudy` | Drawn by `../action_variants.py` from the icons named in `VARIANTS` (a word, a digit, an arrow, or the options icon as a badge on the study icon) | as the base icons |
| `again`, `hard`, `good`, `easy` | The words on Anki's answer buttons, set in Liberation Sans Bold at one size by `fetch_icons.py`, 36x16 px 1-bit | SIL OFL 1.1 (font); the drawing is part of this repository |
| `anki.png` (ESC mark) | Drawn in `fetch_icons.py`: a star cut out of a filled card, over a second card drawn as an outline, 36x36 px 1-bit | part of this repository (GPL-3.0-or-later) |

Undo, Redo, Help, Fullscreen and Quit name a shared concept, so the generator
draws them with the shared renderer and no icon file is committed for them.

### The program mark

Anki's logo is not copied. The repository's `LICENSE` file says: "Anki's logo
is copyright Anki Software, LLC, and is licensed under the AGPL3 like the rest
of Anki's code." Simple Icons ships an `anki` icon, but its
`data/simple-icons.json` entry gives its licence as `AGPL-3.0-only`, not CC0,
so `brand_marks.ensure` does not apply. AGPL-3.0 is not on the list of
licences this repository takes art under. The logo's alternative licence (for
books, blogs and videos) requires the logo to be used unmodified, and a 1-bit
reduction is a modification. So `fetch_icons.py` draws a mark with the same
motif (a star on stacked cards) from polygons, at keycap size, so the
generator copies it 1:1.
