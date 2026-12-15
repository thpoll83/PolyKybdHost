# Terminal program overlays: sources

Fourteen overlay sets for programs that run inside a terminal. One icon folder
(`icons/`, written by `fetch_icons.py`) serves all of them. lazygit and Yazi
have their own sets in `../lazygit/` and `../tui_file_managers/`.

| spec | program | version the keys were read from | files |
|---|---|---|---|
| `htop.yaml` | htop | 3.3.0, `Action.c` | `htop_template.mods.png` |
| `btop.yaml` | btop | 1.3.0, `src/btop_input.cpp` | `btop_template.mods.png` |
| `mc.yaml` | Midnight Commander | 4.8.30, `mc.default.keymap` | `mc_template.mods.png`, `.combo` |
| `micro.yaml` | micro | 2.0.13, `internal/action/defaults_other.go` | `micro_template.mods.png`, `.combo` |
| `helix.yaml` | Helix | 24.07, `helix-term/src/keymap/default.rs` | `helix_template.mods.png`, `.combo` |
| `less.yaml` | less (and man) | 590, `less -?` | `less_template.mods.png`, `.combo` |
| `k9s.yaml` | k9s | v0.32.5, `internal/view/*.go` | `k9s_template.mods.png` |
| `gdb.yaml` | GDB | 15.1, `gdb.texinfo` and `help <letter>` | `gdb_template.mods.png` |
| `gdb_running.yaml` | GDB, program running | 15.1, `gdb.texinfo` node "Interrupting" | `gdb_running_template.mods.png` |
| `mcedit.yaml` | mc's editor, run as `mcedit` | 4.8.30 (commit `a18c8f28507cd14d7c344ab67a4f59b4e2827d4b`), `misc/mc.default.keymap` `[editor]` | `mcedit_template.mods.png`, `.combo` |
| `mcview.yaml` | mc's viewer, run as `mcview` | 4.8.30, `misc/mc.default.keymap` `[viewer]` | `mcview_template.mods.png`, `.combo` |
| `tig.yaml` | tig | 2.6.1 (commit `04126d7d`), `tigrc` generic and main view | `tig_template.mods.png` |
| `gitui.yaml` | gitui | v0.28.1 (commit `e24fb45df1584ee8d8ebdc4258531b4a91ca975d`), `src/keys/key_list.rs` | `gitui_template.mods.png` |
| `lazydocker.yaml` | lazydocker | v0.25.2 (commit `7e7aadc2`), `pkg/gui/keybindings.go` | `lazydocker_template.mods.png` |
| `ncdu.yaml` | ncdu | v2.9.2 (commit `1b3d0a670e730b338de6b716e2a60cf86351e44b`), `src/browser.zig`; 1.19 checked | `ncdu_template.mods.png` |

Each spec's header names the exact files and functions, and what was left out.
Each set covers the program's main view only: htop's and btop's process
list, Midnight Commander's panels,
Helix's Normal mode, k9s's resource list, GDB's prompt, mcview's text mode,
tig's main view and the views every tig view shares, gitui's global keys and
Status tab, lazydocker's global and side-panel keys and its Containers panel,
ncdu's browser. The other views and tabs have their own keys and no title of
their own, so the host cannot tell them apart.

mcedit and mcview have their own sets only when they run as their own
commands. Inside mc, F3 and F4 open them in the same window and mc's title
stays, so the mc set stays.

Regenerate:

```bash
python polyhost/res/overlay_sources/tui/fetch_icons.py
python scripts/generate_app_overlays.py polyhost/res/overlay_sources/tui/<spec>.yaml \
    --preview /tmp/<spec>_preview
```

## How the host knows a program is running

None of these programs has a plugin. The host sees them in the terminal's
**window title**, as for nano and Aider (`../nano/SOURCES.md` has the shell
and terminal title formats, `../aicli/SOURCES.md` the tmux settings).

Each route in `&editor_titles` (`overlay-mapping.poly.yaml`) selects on the
command word (also `(cmd)` and `(cmd` for iTerm2, `^cmd` for Nushell) and then
requires the command at the command position, optionally after `sudo`:

```
^(?:(?:sudo\s+)?(?:cmd)(?:$|\s(?![—:-]\s)))|(?:\s[-—:]\s|\(|\]\s|>\s\^?)(?:(?:sudo\s+)?(?:cmd)(?:$|\s|\)))
```

Command names per route:

- Helix: `hx` and `helix` (Arch and Fedora install it as `helix`).
- less: `less` and `man`. man shows its page through less by default. With
  another pager in `MANPAGER`, `PAGER` or `-P`, the less keycaps are wrong.
- GDB: `gdb`, `gdb-multiarch`, `gdbtui`, `arm-none-eabi-gdb`,
  `aarch64-linux-gnu-gdb`, `riscv64-unknown-elf-gdb`.
- mcedit, mcview, tig, gitui, lazydocker, ncdu: the command name.

### Titles the programs write themselves

Read by running each program in a pty and recording every OSC 0 / OSC 2
escape it wrote (TERM=xterm-256color).

| program | title written |
|---|---|
| Midnight Commander 4.8.30 | `mc [user@host]:<dir>` |
| Vim 9.1 with `set title` | `<file> (<dir>) - VIM`, `<file> + (<dir>) - VIM` when modified |
| Neovim 0.9 with `set title` | `<file> - NVIM` |
| gitui 0.28.1 | `gitui (<repository path>)`, at start |
| htop, btop, micro, Helix, less, man, k9s, GDB (plain and `-tui`) | none |
| mcedit and mcview 4.8.30, tig 2.5.8, ncdu 1.19 | none (recorded) |
| tig 2.6.1, lazydocker 0.25.2, ncdu 2.9.2 | none (no OSC 0 / OSC 2 in their source) |

A program that writes none leaves the shell's title in place, so the shell has
to put the command there (`polyhost/res/shell/`, or the shell's own default on
cmd.exe, Konsole, iTerm2, Nushell and xonsh).

The Vim and Neovim titles load the Normal-mode Vim set. With the plugin
(`vim-plugin/`) installed, its mode report takes priority over the title.
Without it, the earliest key word in the title selects the route, so a file
named after one of these programs (`htop notes (~/src) - VIM`) loads that
program's set.

### GDB letter keys

The letter keys of the GDB set are the one-letter abbreviations of its prompt
commands: b break, c continue, d delete, f frame, i info, j jump, k kill,
l list, n next, p print, q quit, r run, s step, t thread, u until, x examine.
They are typed at the `(gdb)` prompt, followed by Enter.

GDB itself writes no title. With the PolyKybd GDB script
([`gdb-plugin/`](../../../../gdb-plugin/README.md), installed from the tray's
"Set up the terminal and editors…" dialog) the title is `gdb ⏸ <program>` at
the prompt, which loads this set, and `gdb ▶ <program>` while the program
runs, which loads `gdb_running.yaml`: Ctrl+C (interrupt) and the GDB mark
only, because every other key goes to the program. The `gdb` route rejects
`gdb ▶`, and a `▶` route requires `gdb ▶` at the command position. Without
the script the plain command-name routes load this set in both states.

The debugger keys use the IDE sets' icons: n is VS Code's step over and s its
step into (whole 72×40 cells, drawn 1:1 as in the IDE sets), u is JetBrains'
run to cursor and p is Visual Studio's QuickWatch. d (delete breakpoints) is
the b icon with an X cut out of its dot (`stamp_delete_breakpoint()` in
`fetch_icons.py`). No IDE set has a thread icon, so t is Material Symbols'
`alt_route`. f (frame) is Material Symbols' `view_day`: one frame between its
neighbours in the stack. Ctrl+L (refresh) is the shared `reload` arrow. Ctrl+X, the leader of the TUI window keys, is a two-pane
window (Fluent `Layout Row Two`) over the word TUI (`tui_key()`).

## Icons

- Microsoft Fluent UI System Icons, MIT licence.
- Material Symbols (`ms:` names in `fetch_icons.py`), Apache-2.0 licence.
- Icons the AI CLI, AI desktop app, nano, VS Code, JetBrains and Visual
  Studio sets already draw are copied byte for byte from their folders, so the icon library stores each one once.
- Program marks: htop, Helix and micro from Simple Icons (CC0), through
  `../brand_marks.py`. GDB's is a page with a folded corner and a "GDB" band
  across it (`gdb_mark()` in `fetch_icons.py`). The others are drawn letter
  frames (`../rect_mark.py`): bt, MC, YZ, LG, K9, LS, ME (mcedit), MV
  (mcview), TIG, NCDU, LD (lazydocker). Simple Icons' `less` is the CSS
  preprocessor, not the pager, so less uses a letter frame. tig and ncdu have
  no logo. lazydocker's logo is an image attached to a GitHub issue with no
  licence stated, so it uses a letter frame.
- gitui's mark is the gear with the "G" from its own
  [`assets/logo.png`](https://github.com/gitui-org/gitui/blob/e24fb45df1584ee8d8ebdc4258531b4a91ca975d/assets/logo.png)
  (MIT), at the v0.28.1 commit: `gitui_mark()` clears the "i" (logo pixels 392..470,
  190..390) and crops to (60, 70, 455, 525). The maintainer chose this crop
  over the gear with "Git" and the whole word mark (2026-12-15). The
  spec turns it into the 1-bit mark with `program_icon_mode: luma` at
  threshold 180, chosen from alpha, luma 140, luma 180 and bright 120 at
  keycap size.
- Copied from other sets for the same action: the Emacs set's character,
  word and line deletes, quoted insert, redisplay, spell check, grep and line
  start and end (mcedit, mcview, tig); the lazygit set's git and panel icons
  (tig, gitui, lazydocker); `blame` from GitKraken, `saveas` from Notepad,
  `pager` from kitty, `definition` (mcedit Alt+Enter) from Zed, `back` and `col_first` from the file manager sets.

## One image per action (2026-11-15)

Two keys of one app share an image only when they do the same thing (maintainer, 2026-11-15). Where two keys do related but different things, the second image is the first one with something added. The variants are drawn 1-bit at the binding's region size by `../tui/variant_glyphs.py` from the icons named below: `worded` puts a word under the icon, `side_word` a digit beside it, `badged` a second icon or an arrow at the lower right, `arrowed` a heavy arrow under it. Words are set in Liberation Sans Bold (SIL OFL 1.1). The base icons keep their own licence. Glyph-above-word composites are drawn with `composite()` of `../emacs/fetch_icons.py` (Liberation Sans Bold, SIL OFL 1.1), as the other composites in this folder.

| file | drawn from | keys |
|---|---|---|
| `wordnext_big`, `wordprev_big`, `wordend_big` | the word motion icon + "WORD" | Helix Shift+W, Shift+B, Shift+E (WORD = whitespace-separated) |
| `goto_menu` | `leader` + "goto" | Helix G (Space keeps the plain leader icon) |
| `viewmode_sticky` | `viewmode` + Fluent `Pin` badge | Helix Shift+Z |
| `node_start`, `node_end` | `parentstart` / `parentend` + "node" | Helix Alt+B, Alt+E (`O` / Shift+O keep the plain glyphs) |
| `join_space` | `join` + "space" | Helix Alt+Shift+J |
| `paste_after`, `paste_before` | `paste` + arrow right / left | Helix P, Shift+P |
| `history_earlier`, `history_later` | `history` + arrow left / right | Helix Alt+U, Alt+Shift+U |
| `rotate_back_text`, `rotate_fwd_text` | `rotate_back` / `rotate_fwd` + "text" | Helix Alt+Shift+9, Alt+Shift+0 |
| `jump_fwd`, `jump_back` | arrow + "JUMP" (composite) | Helix Tab, Ctrl+O (the plain arrows looked like Next sibling) |
| `narrow` | Fluent `Full Screen Minimize` | Helix Alt+I, mc Alt+Shift+Left (the old `shrink` looked like `recenter` and `shrinkline`) |
| `preset_next`, `preset_back` | `preset` + arrow right / left | btop P, Shift+P |
| `tag_children` | `tag` + `tree` badge | htop C |
| `save_context` | `save` + `settings` badge | k9s Ctrl+P |
| `mark_range` | `checklist` + "range" | k9s Ctrl+Space |
| `copy_namespace` | `copy` + `namespace` badge | k9s N |
| `namespace_all`, `namespace_fav1` | `namespace` + "all" / "1" | k9s 0, 1 |
| `logs_previous` | `logs` + `history` badge | k9s P |
| `portforward_list` | `portforward` + `listing` badge | k9s F |
| `k9s_sort_*` | `sort` + the column name (NAME, AGE, READY, RESTART, STATUS, IP, NODE, CPU, MEM, CPU/R, MEM/R, CPU/L, MEM/L) | k9s sort keys |
| `page_down_eof` | `page_down` + "EOF" | less Alt+Space |
| `follow_match` | `follow` + `search` badge | less Alt+Shift+F |
| `reload_drop` | `reload` + `clear` badge | less Shift+R |
| `find_next_any`, `find_prev_any` | the glyph of `find_next` / `find_prev` + "ANY" | less Alt+N, Alt+Shift+N |
| `bracket_close`, `bracket_open` | `bracket` + arrow right / left | less `[`, `]` |
| `mark_top`, `mark_bottom` | the flag of `mark` + "TOP" / "BOTTOM" | less M, Shift+M |
| `option_show` | `option` + `details` badge | less Shift+- |
| `find_literal` | `find` + "abc" | micro Alt+Shift+F |
| `copy_single`, `move_single`, `delete_single` | `copy` / `move` / `delete` + "single" | mc Shift+F5, Shift+F6, Shift+F8 |
| `menu_last` | `menu` + "last" | mc Shift+F9 |
| `exit_now` | `exit` + "now" | mc Shift+F10 |
| `findfile` | Fluent `Document Search` | mc Alt+Shift+/ |
| `showhidden` | Fluent `Eye Off` | mc Alt+. (F3 View file keeps the eye) |
| `history_dir`, `history_edit` | `history` + `namespace` / `fileinfo` badge | mc Alt+Shift+H, Alt+Shift+E |
| `replace_next` | `replace` + arrow right | mcedit Shift+F4 |
| `copy_block`, `move_block`, `delete_block`, `save_block` | `copy` / `move` / `delete` / `save` + "BLK" (composite) | mcedit F5, F6, F8, Ctrl+F |
| `file_insert`, `file_next`, `file_prev` | Fluent `Document` + "INS" / "NEXT" / "PREV" (composite) | mcedit Shift+F5, Alt+Shift+=, Alt+-; mcview Ctrl+F, Ctrl+B |
| `bm_next`, `bm_prev`, `bm_goto` | Fluent `Bookmark` + "NEXT" / "PREV" / "GO" (composite) | mcedit Alt+J, Alt+I; mcview R |
| `column_select`, `del_char_back` | selection box + "COL"; kill left + "CHR" (composite) | mcedit Shift+F3, Ctrl+H |
| `find_fwd`, `find_back`, `hexmode`, `nroff` | `search` + "FWD" / "BACK"; "0x" + "HEX"; "Aa" + "FMT" (composite) | mcview Ctrl+S, Ctrl+R, F4, F9 |
| `git_main`, `git_log`, `git_reflog`, `git_head`, `git_cherrypick` | Material `commit` + "MAIN" / "LOG" / "REF" / "HEAD" / "PICK" (composite) | tig M, L, Shift+L, Shift+H, Shift+C; gitui 2 |
| `git_id`, `ignore_ws`, `filter_rev`, `history_file` | "#" + "ID"; `whitespace` + "OFF"; `filter` + "REV"; `history` + "FILE" (composite) | tig Shift+X, Shift+W, Shift+6; gitui Shift+H |
| `push_force`, `undo_commit`, `merge_abort`, `stash_list` | `push` + "-f"; `commit` + "UNDO"; `merge` + "ABRT"; `stash` + "LIST" (composite) | gitui Shift+P, Shift+U, Shift+A, 5 |
| `k9s_sort_size`, `k9s_sort_count` | `sort` + "SIZE" / "COUNT" | ncdu S, Shift+C (N uses `k9s_sort_name`) |
| `apparent_size`, `shared_size`, `item_count`, `dirs_first`, `mtime_column` | "A/D" + "SIZE"; "S/U" + "SIZE"; "#" + "CNT"; folder + "1ST"; clock + "COL" (composite) | ncdu A, U, C, T, M |

Kept as one action: GDB Ctrl+D ("Quit GDB", end of input at the prompt) and
q ("q: quit") both quit GDB; the label of q keeps the one-letter command form
of the other letter keys.
