# yazi, ranger, lf, nnn, vifm and Far Manager overlays: sources

Six overlay sets for six terminal file managers, one per program, with one
shared icon folder:

| spec | output | platforms | keys + ESC mark |
|---|---|---|---|
| `yazi.yaml` | `yazi_template.mods.png` | Windows, macOS, Linux | 75 + mark |
| `ranger.yaml` | `ranger_template.mods.png` | macOS, Linux | 92 + mark |
| `lf.yaml` | `lf_template.mods.png` | Windows, macOS, Linux | 54 + mark |
| `nnn.yaml` | `nnn_template.mods.png` | Windows, macOS, Linux | 83 + mark |
| `vifm.yaml` | `vifm_template.mods.png` | Windows, macOS, Linux | 64 + mark |
| `far.yaml` | `far_template.mods.png`, `.combo` | Windows | 102 + mark |

Regenerate:

```bash
PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/tui_file_managers/fetch_icons.py
for s in yazi ranger lf nnn vifm far; do
  .venv/bin/python scripts/generate_app_overlays.py \
      polyhost/res/overlay_sources/tui_file_managers/$s.yaml --preview /tmp/${s}_preview
done
```

A second run of `fetch_icons.py` and the generator changes no bytes.

## Where the keys come from

All six are read from the program's own source at its newest release tag.

| program | file | release | commit |
|---|---|---|---|
| yazi | [`yazi-config/preset/keymap-default.toml`](https://github.com/sxyazi/yazi/blob/8dd895c695a5950330c2623eb43debf323b60654/yazi-config/preset/keymap-default.toml), section `[mgr]` | v26.9.1 | `8dd895c695a5950330c2623eb43debf323b60654` |
| ranger | [`ranger/config/rc.conf`](https://github.com/ranger/ranger/blob/55fc2839f693aed9486d211694d7317d78161341/ranger/config/rc.conf), the `map` and `copymap` lines | v1.9.4 | `55fc2839f693aed9486d211694d7317d78161341` |
| lf | [`opts.go`](https://github.com/gokcehan/lf/blob/5b6c393d547970a264bd4f0a78fd6513227f8e10/opts.go) (`init()`, the Normal mode `nkeys`), [`os.go`](https://github.com/gokcehan/lf/blob/5b6c393d547970a264bd4f0a78fd6513227f8e10/os.go) and `os_windows.go` (`setDefaults()`: `e`, `i`, `w`, F1), checked against the command list in [`doc.md`](https://github.com/gokcehan/lf/blob/5b6c393d547970a264bd4f0a78fd6513227f8e10/doc.md) | r42 | `5b6c393d547970a264bd4f0a78fd6513227f8e10` |
| nnn | [`src/nnn.h`](https://github.com/jarun/nnn/blob/5f1c78b2c591b12fcbdb5b84d16b7ecd28eb12dc/src/nnn.h) (`bindings[]`), checked against `show_help()` in `src/nnn.c` | v5.3 | `5f1c78b2c591b12fcbdb5b84d16b7ecd28eb12dc` |
| vifm | [`src/modes/normal.c`](https://github.com/vifm/vifm/blob/55c0beae38bc2126fc78f5e79144b0f1711d1f4c/src/modes/normal.c) (`builtin_cmds[]`) and the sample `data/vifmrc` (s, S, w, I, A, F3 to F8), checked against `vifm-app.txt` | v0.14.5 | `55c0beae38bc2126fc78f5e79144b0f1711d1f4c` |
| Far Manager | [`far/FarEng.hlf.m4`](https://github.com/FarGroup/FarManager/blob/c92c16a890ffdb7dc355c3f89f1dd0c7db63453e/far/FarEng.hlf.m4) (PanelCmd, FuncCmd, MiscCmd, TaskList, ScrSwitch), checked against `filepanels.cpp`, `filelist.cpp` and `manager.cpp` | ci/v3.0.6765.5077 | `c92c16a890ffdb7dc355c3f89f1dd0c7db63453e` |

Only the main browsing view is drawn. The other views have their own key maps
and no window title of their own, so the host cannot tell them apart: yazi's
task list, input box and help (`[tasks]`, `[input]`, `[help]`); ranger's pager,
task view and console (`pmap`, `tmap`, `cmap`); lf's Visual mode (`vkeys`, which
differs from Normal mode only in Esc, `V` and `o`) and command line (`cmap`);
vifm's visual mode, command line and menus; Far's editor, viewer, dialogs and
command-line editing keys. Each spec header lists what else it leaves out.

The programs write a key as typed, so an upper-case letter is Shift + that
letter, and a shifted character is drawn on its key's Shift variant on a US
layout (`?` = Shift+/, `:` = Shift+;, `~` = Shift+`, `"` = Shift+', `$` =
Shift+4, `{` = Shift+[).

### Single keys and sequences

All three use sequences of two keys (`gg`, `yy`, `dd`, `cw`, `zh`). A keycap
can show only one key, so:

- A **single key** is drawn with its action.
- The **first key of a sequence** is drawn only when every default sequence
  that starts with it does one kind of thing; its label ends in "...". Where
  the sequences that start with a key do different kinds of things, the key
  is left blank.
- A key that is both a single key and the first key of a sequence does not
  occur in the defaults of these three programs.

| program | key drawn as a group | sequences |
|---|---|---|
| yazi | `g` Go to... | `gg` top, `gh` home, `gc` ~/.config, `gd` ~/Downloads, `gt` trash, `g Space` jump, `gf` follow symlink |
| yazi | `m` Linemode... | `ms` `mp` `mb` `mm` `mo` `mn` |
| yazi | `c` Copy path... | `cc` path, `cC` URL, `cd` directory, `cD` directory URL, `cf` file name, `cn` name without extension |
| yazi | `,` Sort... | `,m` `,M` `,b` `,B` `,e` `,E` `,a` `,A` `,n` `,N` `,s` `,S` `,r` |
| yazi | `t` Tab... | `tt` new tab, `tr` rename tab |
| ranger | `y` Copy... | `yy` copy, `ya` `yr` `yt` copy modes, `yp` `yd` `yn` `y.` copy the path or name, `ygg` `yG` `yj` `yk` copy a range |
| ranger | `p` Paste... | `pp` `po` `pP` `pO` paste, `pl` `pL` paste a symlink, `phl` `pht` paste a hardlink, `pd` paste to |
| ranger | `u` Undo... | `ud` `uy` uncut, `uv` unmark all, `uV` visual reverse, `ut` remove tag, `uq` restore tab, `um` remove bookmark |
| ranger | `o` Sort... | `os` `ob` `on` `om` `oc` `oa` `ot` `oe` and the upper-case reverse forms, `or` reverse, `oz` random |
| ranger | `M` Linemode... | `Mf` `Mi` `Mm` `Mh` `Mp` `Ms` `MH` `Mt` |
| ranger | `.` Filter stack... | `.d` `.f` `.l` `.m` `.n` `.#` `."` `.'` `.\|` `.&` `.!` `.r` `.c` `.*` `.p` `..` |
| lf | `g` Go to... | `gg` top, `gh` home |
| lf | `s` Sort... | `sn` `ss` `st` `sa` `sb` `sc` `se` |
| lf | `z` View option... | `zh` hidden files, `zr` reverse order, `zn` `zs` `zt` `za` info columns |

Left blank because the sequences that start with the key do different things:

- ranger `d`: `dd` cut, `dD` delete, `dT` trash, `du` `dU` disk usage, `dc`
  directory size.
- ranger `g`: go to a directory (`gh`, `ge`, `gu` ...), but also `gt` `gT` next
  and previous tab, `gn` new tab, `gc` close tab.
- ranger `c`: `cw` rename, `cd` change directory, `ct` `cs` `ci` `cc` `cm` `ca`
  search order.
- ranger `z`: settings toggles, but also `zf` filter.

ranger keys that take a following character are drawn with the action:
`` ` `` and `'` go to a bookmark, `m` sets one, `"` (Shift+') tags with a
character. lf's `m`, `'` and `"` work the same way with marks.

### Left out

- Esc: the program mark (yazi: cancel; ranger: back to normal mode; lf: no
  action in Normal mode).
- The plain arrow keys, Home, End, Page Up and Page Down in ranger and lf: they
  do what their legends say. yazi's arrows are left out for the same reason.
- ranger `@` and `#`: the shell console with preset flags (`shell %s`, `shell
  -p`); `!` and `s` are drawn.
- ranger `zh` etc.: see above. Toggle hidden files is drawn on Ctrl+H and
  Backspace, its single-key bindings.
- ranger `<A-j>`/`<A-k>` and the `<a-N>` tab keys are drawn. On macOS they reach
  ranger only when the terminal sends Option as Meta.
- lf has no default key for delete, tabs or toggle hidden as a single key; they
  are not drawn.

## How the host knows the program is running

The three run in a terminal and have no plugin, so the host sees them only in
the terminal's **window title**. Each has a route in the shared
`&editor_titles` list (`overlay-mapping.poly.yaml`) that every terminal entry
uses, as GNU nano does (`../nano/SOURCES.md` has the title formats of each
terminal and shell, and the tmux setting). The route's key selects it; its
`title` regex then requires the program at the command position: at the start
of the title (not followed by ` — `, ` : ` or ` - `, which there mean the word
was a directory name), or after ` - `, ` — `, ` : `, `(`, `] ` or `> ` (also
`> ^`), each optionally with `sudo ` before it. So `vim lf`, `man ranger` and a
prompt in `~/yazi` keep the terminal's own overlay. The title is split into
words on whitespace before the keys are compared, so a key never matches part
of a word: `golf`, `self-test` and `lfs` do not select the lf route.

| program | title it writes | key words |
|---|---|---|
| yazi | `Yazi: <directory name>`, written on every directory change and tab change, cleared on exit (`yazi-actor/src/app/title.rs`, v26.9.1). Earlier releases had a `title_format` option whose default `Yazi: {cwd}` wrote the full path (removed in favour of the `ind-app-title` event, CHANGELOG #3684). Before its first write, the shell's title shows `yazi`. | `Yazi:`, `yazi`, `(yazi)`, `(yazi`, `^yazi` |
| ranger | Nothing by default (`set update_title false` in rc.conf). With `set update_title true` it writes `ranger:<path>` (`ranger/gui/ui.py`, `draw()`), shortened to the last 3 parts by `shorten_title`. The shell's title shows `ranger` otherwise. `update_tmux_title` renames the tmux window only. | `ranger`, `(ranger)`, `(ranger`, `^ranger`; `ranger:<path>` is one word, so it is matched by a `titles-match` regex on the terminal entry, `(?:^\|\s[-—:]\s\|\(\|\]\s)ranger:\S` |
| nnn | Nothing by default. With `-x` it writes the folder path alone, which names no program. | `nnn`, `(nnn)`, `(nnn`, `^nnn` |
| vifm | `<path> - VIFM` with its `title` option on (needs X11 and `WINDOWID`, `src/ui/ui.c`); otherwise nothing. | `vifm`, `(vifm)`, `(vifm`, `^vifm`, and `VIFM` with the regex ` - VIFM$` |
| Far Manager | `{<folder>} - Far <version> <platform>` while the panels show, plus ` Administrator` when elevated (`far/constitle.cpp`, `bake_title()`; `Interface.TitleAddons` default `%Ver %Platform %Admin`). A running command, the editor and the viewer write other titles; the user can replace the format with `/title`. Windows only. | `Far`, with the regex `^\{.*\} - Far \d+\.\d` |
| lf | Nothing (no title escape in the source; doc.md shows an `on-cd` example that writes `$PWD`, which does not name lf). Only the shell's title shows `lf`. | `lf`, `(lf)`, `(lf`, `^lf` |

ranger has no Windows set: its route and its `titles-match` entry have no
overlay of their own and only `macos` and `linux` branches, and each branch
repeats the title regex, because an `os:` branch is tried before the entry's
own `title`. yazi, lf, nnn and vifm use the same set on all three platforms.

As for nano, the terminal's own shortcuts stay on the keycaps, dimmed, under
the file manager's set, and a vim or emacs mode report takes priority over a
title. None of the title formats was checked on an install; the program titles
were read from the source above.

`tests/handler/tui_file_manager_routing_test.py` checks the positive titles,
the negative ones on all three platforms, the missing Windows set for ranger
and the priority of a mode report.

## Icons

| icons | source | licence |
|---|---|---|
| the plain glyphs listed in `FLUENT` in `fetch_icons.py` | [Microsoft Fluent UI System Icons](https://github.com/microsoft/fluentui-system-icons), `main` branch, through `icon_fetch.fluent` | MIT |
| the `ms:` entries of `FLUENT` | [Google Material Symbols](https://github.com/google/material-design-icons), weight 300, through `icon_fetch` | Apache-2.0 |
| the composites in `COMPOSITES` (half page, page, scroll, last file, tabs, jumps, find by letters, preview, shell variants, command history) | drawn with `composite()` of `../emacs/fetch_icons.py`; the shell and history composites draw the Fluent `Window Console` and `History` glyphs (`_shell.png`, `_history.png`) small above the word | MIT (Fluent) and this project |
| `tab1.png` .. `tab9.png` (yazi 1..9, ranger Alt+1..9) | Fluent `Tab` with the digit drawn inside by `number_badge.numbered`, as in the WezTerm set | MIT (Fluent) and this project |
| `search_fwd.png`, `search_back.png`, `find_next.png`, `find_prev.png` | copied byte for byte from `../nano/icons/` (drawn there with the same `composite()`) | this project |
| `yazi.png` | yazi mark, see below | MIT |
| `ranger.png` | ranger mark, see below | no licence stated |
| `lf.png` | drawn in `fetch_icons.py` (`_lf_mark`) | this project |
| `nnn.png` | nnn's `misc/logo/logo.svg` at v5.3, rendered 256x256 (`_svg_logo`) | BSD-2-Clause |
| `vifm.png` | vifm's `data/graphics/vifm.svg` at v0.14.5, rendered 256x256 (`_svg_logo`) | GPL-2.0-or-later |
| `far.png` | the 256 px frame of Far Manager's `far/Far.ico` at ci/v3.0.6765.5077 (`program_marks.own_icon`) | BSD-3-Clause |
| `copyto`, `moveto`, and the Far keys' drive, viewer, archive, sort, panel, tree and history icons | copied byte for byte from `../totalcmd/icons/` (the same actions) | MIT (Fluent) and this project |
| `otherpanel`, `increment`, `decrement`, `redo`, `less`, `commandpalette`, `copy_single`, `move_single`, `delete_single`, `menu_last`, `history_edit`, `macro_record`, `screens` | copied byte for byte from `../tui/icons/` (mc's and the other terminal programs' same actions) | MIT, Apache-2.0 and this project |

Where an action is the same as in the Total Commander set (`../totalcmd/`),
the same Fluent glyph is used: parent folder, back, forward, view, rename,
new file, new folder, delete permanently, close tab, new tab, reload, filter,
sort, shell, find. Labels that name a shared concept (Copy, Cut, Paste, Quit,
Help, Delete, Undo, Reload, Select all, Open, Go to...) are drawn by the shared
renderer instead, byte-identical with every other set that names them.

### ESC marks

yazi, ranger and lf are 32x32, drawn at the keycap size so the generator copies them
1:1 (`program_icon_region: [37, 32]`, anchor right, margin 0, mode alpha).

- **yazi**: the duck of `assets/logo.png` in the yazi repository
  (<https://github.com/sxyazi/yazi/blob/8dd895c695a5950330c2623eb43debf323b60654/assets/logo.png>,
  MIT, the repository's licence), composited over black, contain-fit into
  32x32 with LANCZOS, pixels lighter than luma 190 lit, lit groups smaller than
  3 pixels removed (`_logo_mark`). At luma 128 the orange disc behind the duck
  is lit as well and the mark is one round blob, in both the light-lit and the
  dark-lit form; 190 separates the white and yellow duck from the orange.
- **ranger**: the "r" of `ranger_logo.png` from the ranger website repository
  (<https://github.com/ranger/ranger.github.io/blob/eae5f11bbb247e221468b466da2d2214442dfa06/ranger_logo.png>;
  the site has moved to codeberg.org/ranger/pages, which has the same file).
  Same steps as yazi. At 190 only the light grey "r" is lit; the orange star
  and the small "anger" lettering drop out, which at 32 px were noise. Neither
  website repository states a licence for the logo, and the program repository
  (GPL-3.0) does not contain it. It is used only to name the program on its own
  key, as the other program marks are.
- **lf**: lf has no logo (its `lf.desktop` names the generic
  `utilities-terminal` icon, and the repository has no image file), so the mark
  is drawn: a filled folder with the letters "lf" cut out, pixel by pixel.

- **nnn**: the knight with the "n3" of nnn's own logo (BSD-2-Clause), as an
  SVG rendered at 256x256. The spec lights its dark linework
  (`program_icon_mode: luma`, threshold 140).
- **vifm**: vifm's own logo (GPL-2.0-or-later, so GPL-3.0 applies here), as an
  SVG rendered at 256x256, luma threshold 140.
- **Far Manager**: the 256 px frame of `Far.ico` (BSD-3-Clause), the two blue
  panels. `program_icon_mode: bright` at threshold 120 lights the light panel
  lines; luma lit the whole icon as one block.

The modes and thresholds of these three were chosen from alpha, luma 140, luma
180 and bright 120, each rendered at keycap size.

PolyKybdHost is GPL-3.0-or-later; MIT, BSD, Apache-2.0 and GPL-2.0-or-later are
GPL-3.0-compatible.

## One image per action (2026-11-15)

Two keys of one app share an image only when they do the same thing (maintainer, 2026-11-15). Where two keys do related but different things, the second image is the first one with something added. Glyph-above-word composites are drawn with `composite()` of `../emacs/fetch_icons.py` (Liberation Sans Bold, SIL OFL 1.1), as the other composites in this folder.

| file | drawn from | key |
|---|---|---|
| `copy_menu` | `copy` + "MENU" | ranger `y`, which opens the copy menu (yy, yp, yd, yn ...); F5 is the plain copy |
| `quit_nocd` | `quit` + "NOCD" | yazi Shift+Q, quit without writing the cwd file |
| `first`, `first_file` | arrow to top + "TOP" / "FILE" | nnn G and Ctrl+A (first entry), `'` (first file) |
| `root_folder` | Fluent `Folder` + "ROOT" | nnn `` ` `` |
| `copy_as`, `pick_quit` | `copy` + "AS"; `quit` + "PICK" | nnn W and Ctrl+W, Shift+Q |
| `col_first`, `col_last` | bar left / right + "COL" | vifm 0 and Shift+6, Shift+4 |
| `group_prev`, `group_next`, `kind_prev`, `kind_next` | arrow up / down + "GRP" / "TYPE" | vifm Shift+9, Shift+0, Shift+[, Shift+] |
| `preview_enter` | arrow right + "PRVW" | vifm Shift+Tab |
| `save_setup`, `plugin_settings`, `alt_editor`, `int_editor`, `archive_menu` | `options` + "SAVE"; `plugins` + "SET"; `edit` + "ALT" / "INT"; `archive` + "CMD" | Far Shift+F9, Alt+Shift+F9, Alt+F4, Ctrl+Shift+F4, Shift+F3 |
| `sort_group`, `sort_selected`, `sort_created`, `sort_accessed`, `sort_descr`, `sort_owner`, `sort_menu` | `sort` + "GRP" / "SEL" / "CRT" / "ACC" / "DESC" / "OWNR" / "MENU" | Far Shift+F11, Shift+F12, Ctrl+F8 to Ctrl+F12 |
| `view_brief` .. `view_altfull` | `viewmode` + "BRF", "MED", "FULL", "WIDE", "DET", "DESC", "LDSC", "OWNR", "LNKS", "ALT" | Far Ctrl+1 .. Ctrl+0 |
| `copy_names_sel`, `copy_names_full`, `copy_names_unc` | `copy_path` + "SEL" / "FULL" / "UNC" | Far Ctrl+Shift+Insert, Alt+Shift+Insert, Ctrl+Alt+Insert |
| `apply_command`, `select_restore`, `size_format` | `_shell` + "SEL"; `visual` + "BACK"; "KB" + "SIZE" | Far Ctrl+G, Ctrl+M, Ctrl+Shift+S |
| `screen_next`, `screen_prev`, `panels_shorter`, `panels_taller` | arrow + "SCRN" / "PNL" | Far Ctrl+Tab, Ctrl+Shift+Tab, Ctrl+Up, Ctrl+Down |
