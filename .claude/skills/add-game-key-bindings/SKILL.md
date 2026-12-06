---
name: add-game-key-bindings
description: >-
  Make a game overlay's icons follow the player's OWN key bindings (or the installed language's hotkeys) by reading the game's binding file and moving each icon with `build.remap`. Use when asked "can we read the key assignment from a file", "the icons should follow my rebinds", "the German/French install uses other keys", "do the same for <game>" after UT2004/Warcraft III/OpenRA, or when an overlay's default keys are wrong for a localized install. Covers finding the binding file and the default-key source, naming every binding's `command:`, checking the defaults against the game's own files, the reader hook (`bindings(files)` or a spec-level `bindings: <name>` source), `BINDINGS_COMPLETE`, `undrawn:`, the cache key, tests and a run on the user's real files. NOT for drawing icons from the game's art (evaluate-game-asset-reader) and NOT for building a new overlay set (generate-app-overlays).
---

# Make a game overlay follow the player's key bindings

A game overlay ships with the game's default keys. When the player rebinds a key,
or plays a localized install whose hotkeys differ, the icon sits on the wrong key.
`polyhost/services/game_assets/build.py` can move each icon to the player's key at
build time (`remap`). This skill wires one game into that.

Done on 2026-11-14/15 (PolyKybdHost#869, #874, #898, and the free-to-play batch):

| Game | Binding source | Hook | Complete? |
|---|---|---|---|
| UT2004 | `System/User.ini` `[Engine.Input]` (`Key=Command`) | reader `bindings(files)` (`unreal2/bindings.py`) | yes: the file lists every key |
| Warcraft III | the installed language's `EscMenuMainPanel.fdf`, `GlobalStrings.fdf`, `CommandStrings.txt` in the MPQs, then `CustomKeys.txt` | reader `bindings(files)` (`warcraft3/reader.py`, no art) | no |
| OpenRA (3 mods) | `Keys:` in `settings.yaml` in the support folder | spec `bindings: openra` → `openra_keys.py` | no: only changed keys are written |
| C&C Generals | `Data\<Language>\CommandMap.ini` and `Generals.csf` (in `<Language>ZH.big`, or a loose file that replaces it), then `Data\INI\CommandMap.ini` | key-only reader `generals` (`generals/reader.py`) | no |
| StarCraft II | the `.SC2Hotkeys` profile `Variables.txt` names | spec `bindings: sc2` → `sc2_keys.py`, also without the art files (`build.keys_only`) | no: only changes are written |
| Team Fortress 2 | `tf/cfg/config.cfg` (`bind "<key>" "<command>"`) | `reader: keys` + `bindings: tf2` → `tf2_keys.py` | yes: `unbindall`, then every bind |
| Apex Legends | `Saved Games/Respawn/Apex/local/settings.cfg` (`bind_US_standard`) | `reader: keys` + `bindings: apex` → `apex_keys.py` | no: not known |
| Path of Exile 1 and 2 | `[ACTION_KEYS]` (PoE 2: or `[WASD_ACTION_KEYS]`) of the config INI, VK codes | `reader: keys` + `bindings: poe` / `poe2` | no: the actions change per league |
| C&C Remastered (Tiberian Dawn) | binary `Player_TD_settings_<n>.bin` in the Steam cloud folder: zlib, a block per changed binding with a command NUMBER; the names come from ClientG.exe (`cnc_remastered/command_table.py` → `game_assets/cncr_commands.json`) | spec `bindings: cncr` → `cncr_keys.py` | no: only changes are written |
| OpenD2K (Dune 2000 rebuild) | `controls=` of its settings.ini: the "Modern" scheme moves P to Shift+P; no rebinding before 0.0.5 | art reader `westwood_d2k` + `bindings: opend2k` → `opend2k_keys.py` | no |
| OpenZ (Unity) | Unity PlayerPrefs `oz_key_<OzAction>` = Input System `Key` number: Windows registry `HKCU\Software\OpenZ\OpenZ` (value `<name>_h<hash>`), Linux `~/.config/unity3d/OpenZ/OpenZ/prefs` (XML), macOS `~/Library/Preferences/<bundle id>.plist` | `reader: keys` + `bindings: openz` → `openz_keys.py` with `snapshot()` (no file on Windows) | yes: the source has the whole action table, a missing entry is the default |

## 1. Find the two sources

1. **The default keys** the shipped overlay draws: the game's own data files
   (`generate-app-overlays` → *Research the shortcuts*). Defaults often differ per
   language; note which language the shipped set uses.
2. **The player's keys**: a user config (User.ini, settings.yaml, CustomKeys.txt,
   a hotkey profile) and/or the installed language's data files. Read the game's
   source or a file the user sends to learn the exact format and where it lives on
   Windows, macOS, Linux, Wine and Flatpak. Get a real file before writing the
   parser (`evaluate-game-asset-reader` → *Get real files*).

Decide **complete or not**: does a command MISSING from the player's data mean
"unbound" (UT2004's User.ini lists every key) or "unknown, keep the default"
(OpenRA writes only changes; Warcraft III's files cover only some keys)? Getting
this wrong either blanks every icon the parser did not find or leaves unbound
keys drawn.

## 2. Name every binding's command

In the overlay spec, give each binding `command:` with the game's own name, exactly
as the binding file writes it (`SwitchWeapon 4`, `CmdMove`, `QuitButton`,
`AttackMove`, `ControlGroupCreate01`). Comparison ignores case and runs of
spaces. A generator script that writes mod copies (`openra/gen_mods.py`) must carry
the names too.

Then **check every default key against the game's files** with a throwaway script:
for each binding, the game's default for its command must equal the spec's
`key` + `mods`. The OpenRA check compared 93 keys per mod; the UT2004 one compared
the spec with the real `DefUser.ini`. Fix the spec, not the check.

When the game binds a command to more keys than the overlay labels (UT2004's arrow
keys and `,`/`.` next to WASD), list them under `undrawn: [UP, COMMA]`: they count
as default keys, so the stock file moves nothing, and no icon is drawn on them.

## 3. The reader hook

- **The game already has a reader** whose `find()` locates the same install:
  add `bindings(files) -> {command: [token, ...]} | None` to its `reader.py`,
  and put the binding file in `files` (an OPTIONAL entry of `data_files`) so
  `fingerprint(files)` keys the cache on it.
- **The bindings live apart from the files the art reader finds** (OpenRA's
  support folder): write `game_assets/<name>_keys.py` with `find() -> Path|None`,
  `bindings(path, data=None)` (parse `data` when given: the build hashes and parses one read) and `BINDINGS_COMPLETE`, and add `bindings: <name>` to the
  spec's `game_assets:` block. `build.bindings_source` adds that path to the cache
  key.
- **The bindings are not one file** (Unity PlayerPrefs are in the Windows
  registry): give the `<name>_keys.py` a `snapshot() -> bytes | None` instead of
  `find()`. It reads the entries itself, bounded, into one text (OpenZ: JSON);
  `bindings(None, data)` parses it, and only the content hash keys the cache.
- **No art at all** (Warcraft III): a reader whose `draw()` raises and whose spec
  has `icons: {}` is fine; `build.build` still patches the shipped overlay.
- **No art and no install to find**: `reader: keys` (`game_assets/keys/`) finds
  nothing, so `build.build` always takes `build.keys_only` with the spec's
  `bindings:` source. It adds no setting and no translation. `key_files.py` has
  the Steam library, Windows user folder and Source bind helpers.

Tokens are the generator's key names with modifiers: `"S"`, `"ALT+Q"`,
`"CTRL+SHIFT+1"` (`build.key_token`). Map the game's key names to those in a
table and drop keys with no keycap cell (keypad, mouse, Meta); a command bound
only to such keys gives `[]`. Set `BINDINGS_COMPLETE = False` at module level
when a missing command means "unknown".

A new reader needs its folder setting (`readers.py` registry, `__init__.py` with
`Setting`), the extractor list in `scripts/i18n_strings.py`, and the 19
translations (`translate-ui-catalogs`).

## 4. Tests and checks

- Parser tests on synthetic files in the real format: sections outside the one
  that holds keys are ignored, an empty value is unbound, unknown keys are
  dropped, a byte order mark is handled, an oversized file is refused.
- A `build.build` test on a synthetic install: the stock bindings change no cell;
  a rebind moves the icon and blanks the old key; ESC keeps the program mark; a
  command missing from the data keeps or clears its key as `BINDINGS_COMPLETE`
  says; a changed binding file yields a new cache file; an unreadable one logs a
  warning and leaves the defaults.
- `mutation-test-suite`: 7 to 8 mutations per reader were each caught this time.
- Run `reader_compare.py` (`evaluate-game-asset-reader`) on the user's real files
  twice: the stock config (only the art keys may change) and a copy with two or
  three keys rebound.

## Pitfalls

- ⚠️ **A key moved between overlay files keeps its default.** The primary file
  holds plain, Ctrl, Alt and Shift; the `.combo` file the two-modifier keys.
  `remap` runs per file, so it leaves a command alone when its old and new keys
  are in different files. Say so in `SOURCES.md`.
- ⚠️ **A reader's own `bindings(files)` needs its `find()` to succeed.** No
  files, no build, no remap. A spec-level source (`bindings: sc2`) does not:
  `build.keys_only` remaps the shipped overlay when the art reader finds
  nothing. A key-only reader's `find()` should require only the binding files.
- ⚠️ **Check the shipped spec while you name the commands.** The Generals check
  found X labelled "select all"; the game binds X to Scatter and Q to select
  all. Fix the spec and regenerate the overlay, then check that the stock
  files move nothing.
- ⚠️ **Keep a command whose only keys have no keycap cell, as `[]`.** A parser
  that skips the whole line when the key has no cell (a mouse button, the
  keypad, a gamepad button) leaves the command out. With `BINDINGS_COMPLETE =
  False` that means "unknown", so the icon stays on a key the player no longer
  uses: an Apex tactical moved to MOUSE4 kept its Q icon (CodeRabbit on #916).
  Record the command, and append a key only when it has a token
  (`key_files.parse_source_binds`).
- ⚠️ **Parse a quoted field with one `[^"]*` run, never an alternation whose
  branches overlap.** `"((?:\\\\|[^"])*)"` lets a backslash match both
  branches, so a line of backslashes with no closing quote backtracks
  exponentially: 21 s for 20 escaped backslashes. CodeQL flagged it as
  `py/redos` (high) and failed the check on #916 (HOST-7 in
  `polykybd-ctnd/docs/SECURITY_AUDIT.md`). Unescape after the match, and keep a
  test with a hostile line that hangs on the old pattern.
- **Never draw on ESC**: `remap` drops it as a target; keep it that way.
- **Point `find()` at the developer's machine in tests only through a mock**: a
  developer's own settings file would otherwise move icons in unrelated tests
  (`game_assets_ra_test` patches `openra_keys.find`).
  ⚠️ **Adding `bindings:` to a spec that already has art tests breaks those
  tests on a developer machine.** Patch the new source's `find` to None in
  `setUpModule` of the art test module (`game_assets_test` for `cncr_keys`).
  With a real rebound C&C settings file, 5 of its tests failed (CodeRabbit on
  #1087).
- ⚠️ **The installer and updater drop every file under
  `polyhost/res/overlay_sources/` except the spec `.yaml` files**
  (`BUILD_ONLY_DIRS` in `polyhost/services/updater.py`). A data file the reader
  needs at run time (a command table) goes next to the reader module, with a
  test that `updater.is_build_only()` keeps it. `cncr_commands.json` was first
  written beside the spec; every installed app would have lost it and quietly
  kept the default keys.
- ⚠️ **A new `<name>_keys.py` must be listed in `.github/workflows/host-fuzz.yml`**
  when a fuzz test imports it. `python scripts/fuzz_paths.py --check` fails the
  fuzz job otherwise ("NOT IN paths: cncr_keys.py" on #1087).
- ⚠️ **A binary settings file needs three checks** (all review findings on #1087,
  each with a test now):
  - require `zlib`'s `stream.eof`, so a file cut off during a save gives no
    bindings instead of some of them;
  - read at most `MAX + 1` bytes (`open(...).read(MAX + 1)`), never
    `read_bytes()` after a size check: the game can make the file larger in
    between;
  - name a lookup table the parse reads in `CACHE_FILES`
    (`build.bindings_source` adds it to the cache key), so a release with a new
    table rebuilds the cached overlay.
