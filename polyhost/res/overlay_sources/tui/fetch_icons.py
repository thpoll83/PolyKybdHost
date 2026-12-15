#!/usr/bin/env python3
"""Fetch + render icons for the terminal program overlays.

One icon folder serves eight sets of programs that run inside a terminal:
k9s, htop, btop, Midnight Commander, micro, Helix, less and
GDB. Style route as for the other app folders: Microsoft Fluent UI System
Icons (MIT), with Material Symbols (Apache-2.0) through `ms:` where Fluent has
no match. Icons the AI CLI, AI desktop app, nano and IDE sets already draw are
copied byte for byte, so each glyph is stored once in the icon library.

Program marks: htop, Helix and micro from Simple Icons (`../brand_marks.py`,
artwork CC0); GDB's is a page with a "GDB" band (`gdb_mark()`); the others
are drawn letter frames (`../rect_mark.py`).

    pip install cairosvg Pillow
    python polyhost/res/overlay_sources/tui/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

import brand_marks, dcc_glyphs, icon_fetch, rect_mark  # noqa: E402
from polyhost.res.overlay_sources.tui import variant_glyphs  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402
from polyhost.res.overlay_sources.emacs import fetch_icons as emacs  # noqa: E402

FLUENT = {
    # --- shared ---
    "copy": "Copy",
    "cut": "Cut",
    "paste": "Clipboard Paste",
    "save": "Save",
    "delete": "Delete",
    "filter": "Filter",
    "sort": "Arrow Sort",
    "menu": "Navigation",
    "openfile": "Folder Open",
    "newfile": "Document Add",
    "newtab": "Tab Add",
    "selectall": "Select All On",
    "swap": "Arrow Swap",
    "merge": "Merge",
    "pause": "ms:pause_circle",
    "tag": "Tag",
    "untag": "Tag Dismiss",
    "user": "Person",
    "path": "Folder Link",
    "image": "Image",
    "sync": "Arrow Sync",
    "reset": "Arrow Counterclockwise",
    "details": "Info",
    "describe": "Info",
    "fileinfo": "Document Text",
    "option": "Options",
    "version": "Number Symbol Square",
    "tree": "Text Bullet List Tree",
    "collapse": "Arrow Minimize",
    "expand_all": "Arrow Expand",
    "jump": "Flash",
    "insert": "Text Edit Style",
    "pipe": "Arrow Export",
    "pipe_to": "Arrow Export Up",
    # --- htop / btop ---
    "kill": "ms:dangerous",
    "terminate": "Stop",
    "signal": "Alert",
    "sort_mem": "ms:memory_alt",
    "sort_cpu": "ms:memory",
    "sort_pid": "Number Symbol",
    "sort_time": "Timer",
    "sort_invert": "Arrow Sort Up",
    "sort_prev": "Arrow Left",
    "sort_next": "Arrow Right",
    "nice_up": "Arrow Circle Up",
    "nice_down": "Arrow Circle Down",
    "affinity": "ms:account_tree",
    "env": "Globe",
    "lsof": "Document Multiple",
    "strace": "Bug",
    "command": "Code",
    "locks": "Lock Closed",
    "hide_threads": "Eye Off",
    "hide_kernel": "Shield",
    "hide_containers": "Box",
    "hide_meters": "Data Bar Horizontal",
    "screen_tab": "Tab",
    "screen_tab_prev": "ms:tab_unselected",
    "box_cpu": "ms:memory",
    "box_mem": "ms:memory_alt",
    "box_net": "ms:lan",
    "box_proc": "ms:list_alt",
    "preset": "Layout Column Two",
    "timer_up": "ms:more_time",
    "timer_down": "Timer Off",
    "percore": "Grid Dots",
    "mem_mode": "ms:data_usage",
    "disks": "Hard Drive",
    "io_mode": "ms:swap_vert",
    "net_prev": "Arrow Previous",
    "net_next": "Arrow Next",
    "autoscale": "Arrow Maximize",
    # --- Midnight Commander ---
    "move": "Folder Arrow Right",
    "hotlist": "Star",
    "dirsize": "Data Pie",
    "selectup": "ms:keyboard_double_arrow_up",
    "selectdown": "ms:keyboard_double_arrow_down",
    "cdchild": "ms:subdirectory_arrow_right",
    "cdparent": "Folder Arrow Up",
    "listing": "Text Bullet List",
    "otherpanel": "Panel Right",
    "panelsync": "ms:sync_alt",
    "codepage": "Translate",
    "selectgroup": "ms:select_check_box",
    "unselectgroup": "ms:check_box_outline_blank",
    "invert": "ms:flip",
    "hidden": "Eye",
    "screens": "Window Multiple",
    "splitequal": "ms:view_column",
    "pathcurrent": "ms:content_paste_go",
    "pathother": "ms:content_paste_search",
    "pathfile": "ms:content_paste",
    # --- micro / Helix ---
    "cutline": "ms:content_cut",
    "duplicate": "ms:control_point_duplicate",
    "overwrite": "ms:keyboard",
    "moveup": "Arrow Up",
    "movedown": "Arrow Down",
    "prevchange": "ms:keyboard_arrow_up",
    "nextchange": "ms:keyboard_arrow_down",
    "multicursor": "Cursor Click",
    "multicursorsel": "ms:select",
    "cursorabove": "ms:arrow_upward",
    "cursorbelow": "ms:arrow_downward",
    "cursorremove": "ms:do_not_disturb_on",
    "cursorsclear": "ms:cancel",
    "cursorskip": "ms:skip_next",
    "arrowleft": "ms:west",
    "arrowright": "ms:east",
    "arrowup": "ms:north",
    "arrowdown": "ms:south",
    "wordnext": "ms:text_select_move_forward_word",
    "wordprev": "ms:text_select_move_back_word",
    "wordend": "ms:text_select_end",
    "findchar": "ms:find_in_page",
    "findchar_back": "ms:manage_search",
    "tillchar": "ms:keyboard_tab",
    "tillchar_back": "ms:keyboard_tab_rtl",
    "repeatmotion": "Arrow Repeat All",
    "insert_start": "ms:format_align_left",
    "insert_end": "ms:format_align_right",
    "append": "ms:post_add",
    "openabove": "ms:vertical_align_top",
    "openbelow": "ms:vertical_align_bottom",
    "delete_noyank": "ms:delete_forever",
    "change": "Edit",
    "change_noyank": "Edit Off",
    "replace": "ms:find_replace",
    "replace_yank": "ms:swap_calls",
    "lowercase": "ms:lowercase",
    "uppercase": "ms:uppercase",
    "switchcase": "Text Change Case",
    "join": "ms:join",
    "format": "Text Align Left",
    "increment": "Add Circle",
    "decrement": "Subtract Circle",
    "register": "Database",
    "selectline": "ms:select_all",
    "linebounds": "ms:expand",
    "shrinkline": "ms:compress",
    "selectregex": "ms:regular_expression",
    "splitsel": "ms:call_split",
    "splitnewline": "ms:wrap_text",
    "flip": "ms:flip",
    "forward": "Arrow Forward",
    "keepprimary": "ms:my_location",
    "removeprimary": "ms:location_disabled",
    "keepsel": "ms:filter_alt",
    "removesel": "ms:filter_alt_off",
    "mergesel": "ms:merge",
    "mergeconsec": "ms:merge_type",
    "trim": "ms:content_cut",
    "align": "ms:align_horizontal_left",
    "rotate_back": "Arrow Rotate Counterclockwise",
    "rotate_fwd": "Arrow Rotate Clockwise",
    "search_selection": "ms:saved_search",
    "children": "Flowchart",
    "siblings": "ms:account_tree",
    "prevsibling": "ms:first_page",
    "nextsibling": "ms:last_page",
    "parentstart": "ms:vertical_align_top",
    "parentend": "ms:vertical_align_bottom",
    "shell_insert": "ms:input",
    "shell_append": "ms:output",
    "shell_keep": "ms:filter_list",
    # --- less ---
    "halfdown": "ms:keyboard_double_arrow_down",
    "halfup": "ms:keyboard_double_arrow_up",
    "follow": "ms:vertical_align_bottom",
    "highlight": "Highlight",
    "clearhighlight": "Eraser",
    "gotomark": "Bookmark",
    "clearmark": "Bookmark Off",
    # --- GDB one-letter commands ---
    "gdb_break": "ms:radio_button_checked",
    "gdb_continue": "ms:play_circle",
    "gdb_frame": "ms:view_day",
    "gdb_run": "ms:play_arrow",
    "gdb_thread": "ms:alt_route",
    "_tui": "Layout Row Two",          # top glyph of gdb_tui.png only
    # --- k9s ---
    "aliases": "ms:label",
    "header": "ms:web_asset",
    "crumbs": "ms:chevron_right",
    "containers": "Cube Multiple",
    "yaml": "ms:data_object",
    "namespace": "Folder",
    "logs": "ms:receipt_long",
    "attachpod": "Plug Connected",
    "transfer": "ms:sync_alt",
    "sanitize": "ms:cleaning_services",
    "node": "Server",
    "owner": "ms:arrow_upward",
    "portforward": "ms:settings_ethernet",
    # --- bases of the variant glyphs only (VARIANTS) ---
    "_pin": "Pin",
    "findfile": "Document Search",
    "showhidden": "Eye Off",
    "narrow": "Full Screen Minimize",     # mc Narrow panel, beside expand.png (Widen)
    # --- mcedit / mcview (mc 4.8.30) ---
    "mail_block": "Mail",
    "newline_plain": "ms:keyboard_return",
    "bm_toggle": "Bookmark",
    "bm_clear": "Bookmark Off",
    "bm_set": "Bookmark Add",
    "ruler": "Ruler",
    "wrap": "Text Wrap",
    "_bm": "Bookmark",
    "_doc": "Document",
    # --- tig / gitui ---
    "_git": "ms:commit",
    "git_diff": "ms:difference",
    "git_date": "Calendar",
    "git_committer": "ms:person_edit",
    "git_linegraphics": "ms:line_style",
    "git_overflow": "ms:more_horiz",
    "git_graph": "ms:account_tree",
    "closeview": "Dismiss",
    "submodules": "Box Multiple",
    # --- lazydocker ---
    "browser": "Globe",
    "restart": "ms:restart_alt",
    "docker_project": "ms:stacks",
    "docker_services": "ms:dns",
    "docker_volumes": "ms:storage",
    "docker_networks": "ms:lan",
    # --- ncdu ---
    "graph": "ms:bar_chart",
    "_folder": "Folder",
    "_clock": "Clock",
}

BRAND = {"htop.png": "htop", "helix.png": "helix", "micro.png": "microeditor"}
LETTERS = {"btop.png": "bt", "mc.png": "MC",
           "k9s.png": "K9", "less.png": "LS",
           "mcedit.png": "ME", "mcview.png": "MV", "tig.png": "TIG",
           "ncdu.png": "NCDU", "lazydocker.png": "LD"}

BORROWED = {
    **{name: "aicli" for name in (
        "checklist.png", "clear.png", "commandpalette.png",
        "deleteline.png", "editor.png", "exit.png", "expand.png", "file_end.png",
        "file_start.png", "find.png", "history.png", "leader.png", "next.png",
        "page_down.png", "page_up.png", "prev.png", "rawoutput.png", "redo.png",
        "reload.png", "scroll_down.png", "scroll_up.png",
        "search.png", "shortcuts.png", "stop.png", "suspend.png",
        "terminal.png", "undo.png", "viewmode.png", "warnings.png")},
    **{name: "aichat" for name in (
        "focusnext.png",
        "link.png", "newfolder.png", "openfolder.png", "settings.png", "splitright.png")},
    # GDB's stepping and breakpoint keys use the IDE sets' debugger icons.
    **{name: "vscode" for name in ("stepover.png", "stepinto.png")},
    **{name: "jetbrains" for name in ("runtocursor.png",)},
    **{name: "visualstudio" for name in ("quickwatch.png",)},
    # mcedit Alt+Enter: the IDE sets' Go to definition (Fluent Target)
    **{name: "zed" for name in ("definition.png",)},
    # mcedit and tig: the same editing actions as in Emacs and nano
    **{name: "emacs" for name in (
        "del_char.png", "kill_word.png", "kill_word_back.png", "kill_line.png",
        "quoted.png", "redisplay.png", "spell.png", "grep.png",
        "line_start.png", "line_end.png")},
    # tig, gitui and lazydocker: the same git and panel actions as in lazygit
    **{name: "lazygit" for name in (
        "branches.png", "commit.png", "copypath.png", "discardfile.png", "fetch.png",
        "files.png", "fullscreen.png", "ignore.png", "itemnext.png", "itemprev.png",
        "mainview.png", "nexttab.png", "prevtab.png", "panelnext.png", "panelprev.png",
        "pull.png", "push.png", "rebase.png", "screenprev.png", "stage.png",
        "stageall.png", "stash.png", "status.png")},
    **{name: "tui_file_managers" for name in ("back.png", "col_first.png")},
    **{name: "gitkraken" for name in ("blame.png",)},
    **{name: "notepad" for name in ("saveas.png",)},
    **{name: "kitty" for name in ("pager.png",)},
    **{name: "nano" for name in (
        "complete.png", "syntax.png", "whitespace.png",
        "bracket.png", "comment.png", "find_next.png", "find_prev.png",
        "goto_line.png", "helplines.png", "indent.png", "linenumbers.png",
        "macro_record.png", "macro_run.png", "mark.png", "recenter.png",
        "row_bottom.png", "row_top.png", "scroll_left.png", "scroll_right.png",
        "search_back.png", "unindent.png")},
}


def stamp_delete_breakpoint(out: Path) -> None:
    """`gdb_delete.png`: the breakpoint glyph (`gdb_break.png`, a ring around a
    filled dot) with an X cut out of the dot."""
    im = Image.open(out / "gdb_break.png").convert("RGBA")
    w, h = im.size
    cx, cy, r, stroke = w / 2, h / 2, w * 0.13, max(2, round(w * 0.075))
    cut = Image.new("L", im.size, 0)
    d = ImageDraw.Draw(cut)
    d.line([(cx - r, cy - r), (cx + r, cy + r)], fill=255, width=stroke)
    d.line([(cx - r, cy + r), (cx + r, cy - r)], fill=255, width=stroke)
    alpha = im.getchannel("A")
    im.putalpha(Image.composite(Image.new("L", im.size, 0), alpha, cut))
    im.save(out / "gdb_delete.png")


def gdb_mark(dest: Path) -> None:
    """GDB's ESC mark: a page with a folded corner and three text lines, and a
    framed band with "GDB" across its lower half. Drawn 1:1 at the program
    mark region (37x32, `program_icon_region` in gdb.yaml)."""
    w, h, px0, px1, fold = 37, 32, 8, 28, 7
    bx0, by0, bx1, by1 = 0, 16, 36, 30
    img = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(img)
    c = px1 - fold
    d.rectangle([px0, 0, c, 1], fill=255)                  # top edge
    d.rectangle([px0, 0, px0 + 1, h - 1], fill=255)        # left edge
    d.rectangle([px1 - 1, fold, px1, h - 1], fill=255)     # right edge
    d.rectangle([px0, h - 2, px1, h - 1], fill=255)        # bottom edge
    for k in range(2):                                     # fold diagonal, 2 px
        d.line([(c + k, 0), (px1, fold - k)], fill=255)
        d.line([(c, k), (px1 - k, fold)], fill=255)
    d.rectangle([c - 1, 0, c, fold], fill=255)             # fold flap
    d.rectangle([c - 1, fold - 1, px1, fold], fill=255)
    d.line([(px0 + 4, 5), (c - 3, 5)], fill=255)           # text lines
    d.line([(px0 + 4, 9), (px1 - 4, 9)], fill=255)
    d.line([(px0 + 4, 13), (px1 - 4, 13)], fill=255)
    d.rectangle([bx0, by0, bx1, by1], fill=0)              # the band
    d.rectangle([bx0, by0, bx1, by1], outline=255, width=2)
    f = ImageFont.truetype(rect_mark._FONTS[0], 11)
    left, top, right, bottom = d.textbbox((0, 0), "GDB", font=f)
    tw, th = right - left, bottom - top
    assert tw <= bx1 - bx0 - 5 and th <= by1 - by0 - 5, (tw, th)
    d.text((bx0 + (bx1 - bx0 + 1 - tw) // 2 - left, by0 + (by1 - by0 + 1 - th) // 2 - top),
           "GDB", fill=255, font=f)
    a = img.point(lambda v: 255 if v > 110 else 0)
    Image.merge("RGBA", (a,) * 3 + (a,)).save(dest)


# "TUI" in whole pixels, 2 px strokes, 9 rows: at 12 px the font drew the U
# with a 1 px left stem and a 2 px right one.
_TUI = [
    "######..##..##..##",
    "######..##..##..##",
    "..##....##..##..##",
    "..##....##..##..##",
    "..##....##..##..##",
    "..##....##..##..##",
    "..##....##..##..##",
    "..##....######..##",
    "..##.....####...##",
]


def tui_key(out: Path) -> None:
    """`gdb_tui.png`: the two-pane window glyph over the word TUI, laid out
    as the composites (`../emacs/fetch_icons.py`, `composite()`)."""
    dest = out / "gdb_tui.png"
    dest.unlink(missing_ok=True)
    emacs.composite(dest, "png:_tui", "", out)
    im = Image.open(dest).convert("RGBA")
    a = im.getchannel("A")
    x0 = (im.width - len(_TUI[0])) // 2
    y0 = im.height - 1 - len(_TUI)
    for y, row in enumerate(_TUI):
        for x, ch in enumerate(row):
            if ch == "#":
                a.putpixel((x0 + x, y0 + y), 255)
    im.putalpha(a)
    im.save(dest)


# Variants: two keys of one app share an image only when they do the same
# thing (maintainer, 2026-11-15). Each entry is drawn by `variant_glyphs` from
# icons already in this folder: (function, base icon, word / badge / arrow
# [, the upper fraction of the base to keep]).
VARIANTS = {
    # btop: the next and previous preset (two Fluent layout glyphs that differed
    # by one short line at 40 px)
    "preset_next.png": ("arrowed", "preset.png", "right"),
    "preset_back.png": ("arrowed", "preset.png", "left"),
    # Helix
    "wordnext_big.png": ("worded", "wordnext.png", "WORD"),
    "wordprev_big.png": ("worded", "wordprev.png", "WORD"),
    "wordend_big.png": ("worded", "wordend.png", "WORD"),
    "goto_menu.png": ("worded", "leader.png", "goto"),
    "viewmode_sticky.png": ("badged", "viewmode.png", "_pin.png"),
    "node_start.png": ("worded", "parentstart.png", "node"),
    "node_end.png": ("worded", "parentend.png", "node"),
    "join_space.png": ("worded", "join.png", "space"),
    "paste_after.png": ("arrowed", "paste.png", "right"),
    "paste_before.png": ("arrowed", "paste.png", "left"),
    "history_earlier.png": ("arrowed", "history.png", "left"),
    "history_later.png": ("arrowed", "history.png", "right"),
    "rotate_back_text.png": ("worded", "rotate_back.png", "text"),
    "rotate_fwd_text.png": ("worded", "rotate_fwd.png", "text"),
    # htop
    "tag_children.png": ("badged", "tag.png", "tree.png"),
    # k9s
    "save_context.png": ("badged", "save.png", "settings.png"),
    "mark_range.png": ("worded", "checklist.png", "range"),
    "copy_namespace.png": ("badged", "copy.png", "namespace.png"),
    "namespace_all.png": ("worded", "namespace.png", "all"),
    "namespace_fav1.png": ("side_word", "namespace.png", "1"),
    "logs_previous.png": ("badged", "logs.png", "history.png"),
    "portforward_list.png": ("badged", "portforward.png", "listing.png"),
    **{f"k9s_sort_{k}.png": ("worded", "sort.png", w) for k, w in (
        ("name", "NAME"), ("age", "AGE"), ("ready", "READY"), ("restarts", "RESTART"),
        ("status", "STATUS"), ("ip", "IP"), ("node", "NODE"), ("cpu", "CPU"),
        ("mem", "MEM"), ("cpu_req", "CPU/R"), ("mem_req", "MEM/R"),
        ("cpu_lim", "CPU/L"), ("mem_lim", "MEM/L"))},
    # less
    "page_down_eof.png": ("worded", "page_down.png", "EOF"),
    "follow_match.png": ("badged", "follow.png", "search.png"),
    "reload_drop.png": ("badged", "reload.png", "clear.png"),
    # the nano icons are a glyph over a word: keep the glyph, change the word
    "find_next_any.png": ("worded", "find_next.png", "ANY", 0.45),
    "find_prev_any.png": ("worded", "find_prev.png", "ANY", 0.45),
    "bracket_close.png": ("arrowed", "bracket.png", "right"),
    "bracket_open.png": ("arrowed", "bracket.png", "left"),
    "mark_top.png": ("worded", "mark.png", "TOP", 0.6),
    "mark_bottom.png": ("worded", "mark.png", "BOTTOM", 0.6),
    "option_show.png": ("badged", "option.png", "details.png"),
    # micro
    "find_literal.png": ("worded", "find.png", "abc"),
    # Midnight Commander
    "copy_single.png": ("worded", "copy.png", "single"),
    "move_single.png": ("worded", "move.png", "single"),
    "delete_single.png": ("worded", "delete.png", "single"),
    "menu_last.png": ("worded", "menu.png", "last"),
    "exit_now.png": ("worded", "exit.png", "now"),
    "history_dir.png": ("badged", "history.png", "namespace.png"),
    "history_edit.png": ("badged", "history.png", "fileinfo.png"),
    # mcedit
    "replace_next.png": ("arrowed", "replace.png", "right"),
    # ncdu
    "k9s_sort_size.png": ("worded", "sort.png", "SIZE"),
    "k9s_sort_count.png": ("worded", "sort.png", "COUNT"),
}


# Glyph-above-word composites (`../emacs/fetch_icons.py`, `composite()`), as
# the file manager sets draw their jump list keys: Helix Tab / Ctrl+O. The
# plain next/previous arrows looked the same as "Next sibling" (`>|`).
COMPOSITES = {
    "jump_fwd": ("right", "JUMP"),
    "jump_back": ("left", "JUMP"),
    # mcedit: block keys (F5 copy, F6 move, F8 delete, Ctrl+F save)
    "copy_block": ("png:copy", "BLK"), "move_block": ("png:move", "BLK"),
    "delete_block": ("png:delete", "BLK"), "save_block": ("png:save", "BLK"),
    "column_select": ("selbox", "COL"),
    "del_char_back": ("killleft", "CHR"),
    "bm_next": ("png:_bm", "NEXT"), "bm_prev": ("png:_bm", "PREV"),
    "file_insert": ("png:_doc", "INS"),
    "file_next": ("png:_doc", "NEXT"), "file_prev": ("png:_doc", "PREV"),
    # mcview
    "bm_goto": ("png:_bm", "GO"),
    "find_fwd": ("png:search", "FWD"), "find_back": ("png:search", "BACK"),
    "hexmode": ("text:0x", "HEX"),
    "nroff": ("text:Aa", "FMT"),
    # tig and gitui
    "git_main": ("png:_git", "MAIN"), "git_log": ("png:_git", "LOG"),
    "git_reflog": ("png:_git", "REF"), "git_head": ("png:_git", "HEAD"),
    "git_cherrypick": ("png:_git", "PICK"),
    "git_id": ("text:#", "ID"),
    "ignore_ws": ("png:whitespace", "OFF"),
    "filter_rev": ("png:filter", "REV"),
    "history_file": ("png:history", "FILE"),
    "push_force": ("png:push", "-f"),
    "undo_commit": ("png:commit", "UNDO"),
    "merge_abort": ("png:merge", "ABRT"),
    "stash_list": ("png:stash", "LIST"),
    # ncdu
    "apparent_size": ("text:A/D", "SIZE"),
    "shared_size": ("text:S/U", "SIZE"),
    "item_count": ("text:#", "CNT"),
    "dirs_first": ("png:_folder", "1ST"),
    "mtime_column": ("png:_clock", "COL"),
}

# gitui: assets/logo.png at the v0.28.1 tag of gitui-org/gitui (MIT). The
# logo is a wide word mark; the mark keeps the gear with the "G" in it. The
# "i" inside the gear's opening is cleared (GITUI_CLEAR, logo pixels).
GITUI_LOGO_URL = ("https://raw.githubusercontent.com/gitui-org/gitui/"
                  "e24fb45df1584ee8d8ebdc4258531b4a91ca975d/assets/logo.png")
GITUI_CROP = (60, 70, 455, 525)
GITUI_CLEAR = (392, 190, 470, 390)


def gitui_mark(dest: Path) -> None:
    """The gear and "G" of gitui's own logo, cut from the word mark. Guarded: the
    spec sets the luma threshold that turns it into the 1-bit mark."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request
    req = urllib.request.Request(GITUI_LOGO_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        logo = Image.open(io.BytesIO(r.read())).convert("RGBA")
    from PIL import ImageDraw
    ImageDraw.Draw(logo).rectangle(GITUI_CLEAR, fill=(0, 0, 0, 0))
    logo.crop(GITUI_CROP).save(dest)
    print(f"  {dest.name}  <- {GITUI_LOGO_URL} (cropped)")


def variants(out: Path, table: dict = VARIANTS, size=(40, 36)) -> int:
    """Draw each VARIANTS entry once; a committed PNG is left as it is."""
    for name, (fn, base, arg, *top) in table.items():
        draw = getattr(variant_glyphs, fn)
        if fn == "badged" and arg.endswith(".png"):
            arg = out / arg
        kw = {"top": top[0]} if top else {}
        dcc_glyphs.guarded(out / name,
                           lambda p, d=draw, b=out / base, a=arg, k=kw: d(b, a, p, size, **k),
                           f"variant_glyphs.{fn}({base}, {arg.name if isinstance(arg, Path) else arg})")
    return len(table)


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(exist_ok=True)
    n = icon_fetch.fluent(FLUENT, out)
    for fname, slug in BRAND.items():
        brand_marks.ensure(out / fname, slug)
    for fname, letters in LETTERS.items():
        rect_mark.ensure(out / fname, letters)
    n += icon_fetch.borrow(BORROWED, out)
    stamp_delete_breakpoint(out)
    gdb_mark(out / "gdb.png")
    gitui_mark(out / "gitui.png")
    # GDB's Ctrl+X leader of the TUI window keys: a two-pane window over "TUI".
    tui_key(out)
    n += variants(out)
    for stem, (glyph, word) in COMPOSITES.items():
        emacs.composite(out / f"{stem}.png", glyph, word, out)
    print(f"Wrote {n} icons (+ {len(BRAND) + len(LETTERS) + 1} program marks) to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
