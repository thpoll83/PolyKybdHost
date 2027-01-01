#!/usr/bin/env python3
"""Render a pixel-exact preview of a single PolyKybd keycap OLED (72x40) for a
chosen language layout - the "rendering analysis" companion to emoji_demo.py.

It reuses gfx_font.load_all_fonts() (the same pixel-exact GFX renderer
emoji_demo uses in --font-mode gfx) and replicates the firmware's per-key draw
in split72/keymaps/default/keymap.c: translate_keycode() picks the base glyph
(with the NULL->en-US fallback), get_setting() supplies the letter/num/sym
h/v offsets, and the unshifted view also lays out the shift-preview (with the
same clear/clamp/stagger rules) and the AltGr-preview. Glyphs, sizes and
positions therefore match what the hardware draws.

Data comes straight from lang/lut/*.yaml + lang/named_glyphs.h, so it always
reflects the current tables (run it right after editing, before flashing).

Usage:
    python tools/oled_preview.py --lang ka-GE                 # contact sheet of all keys
    python tools/oled_preview.py --lang ta-IN --key KC_Q      # one key, big
    python tools/oled_preview.py --lang vi-VN --out /tmp/vn.png --cell-scale 4
    python tools/oled_preview.py --lang hy-AM --shift          # show the shifted view
"""
from __future__ import annotations
import argparse, json, os, re, sys, unicodedata
from PIL import Image, ImageDraw, ImageFont

from gfx_font import (load_all_fonts, load_ui_font, MID_FONT_FILE, MID_FONT_SYMBOL,
                      OLED_W, OLED_H, BUFFER_X, BASELINE)
from gfx_font import font_dir, fw_file

HERE = os.path.dirname(os.path.abspath(__file__))
HOST_REPO = os.path.dirname(HERE)
HOME = os.path.dirname(HOST_REPO)
HIDE = -128
SCREEN_WIDTH = 72
# px rendered outside the 72x40 viewport instead of clipping; oled_to_rgb paints
# them red/yellow. 0 = hardware-exact. --overshoot overrides.
OVERSHOOT = 2

# ---- display-list ops (lib/drivers/disp_array.c gfx_text_run / base/font_lookup.c) ----
# Codepoints below 0x20 are ops; some consume the following codepoints as ARGUMENTS.
# Ops the renderer has no primitive for are skipped, never drawn as '!'.
HINT_SMALL = 0x10      # rest of the run at half scale (kdisp_write_gfx_char_half)
# KDISP_HINT_FACE_BASE (base/font_lookup.h): the glyph a SMALL run draws for a character
# is at this base + the character, when a font has it.
HINT_FACE_BASE = 0xD0000
HINT_HELD = 0x19       # first in a Shift/AltGr cell: no preview at rest, only the held
                       # legend (render_key.c cell_is_held_only); draws nothing itself
HINT_TOP = 0x1A        # first in a cell (or right after \x19): a legend too tall for the
                       # keycap keeps its top (render_key.c cell_keeps_top); draws nothing
HINT_3Q = 0x1B         # rest of the run at 3/4 scale (kdisp_write_gfx_char_3q); SMALL
                       # takes priority, so it acts where the \x10 is dropped (held view)
HINT_CUT = 0x1C        # a SMALL run halves the full-size glyph also where a hint-face
                       # glyph exists; no effect without \x10
ALTGR_HALF_MIN_INK_H = 8   # halve the AltGr hint only when its ink is taller than this
HINT_MID = 0x16        # rest of the run from the standalone 19px UI face
HINT_BASE = 0x17       # back to the caller pool at full size; clears SMALL, 3Q, MID and CUT
CURSOR_OPS = frozenset({0x05, 0x06, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x18})
SUPPORTED_OPS = CURSOR_OPS | {HINT_SMALL, HINT_MID, HINT_BASE,
                              0x0E,   # MOVE  - absolute buffer position
                              0x0F,   # HALF  - one glyph halved, plotted at the cursor
                              0x13,   # BADGE - the lock-indicator box
                              0x14,   # ERASE - plot as a hole
                              0x15,   # ROT   - rotated, halved glyph
                              HINT_HELD, HINT_TOP, HINT_3Q, HINT_CUT}
# op -> how many following codepoints are its arguments.
OP_ARGS = {0x0E: 2,    # MOVE (x, y)  - an ABSOLUTE buffer position
           0x0F: 1,    # HALF    (glyph) - composite at the cursor, no advance
           0x11: 1,    # THIN    (glyph)
           0x12: 2,    # FRAME   (w, h)
           0x13: 3,    # BADGE   (w, h, style)
           0x14: 0,    # ERASE   - a plotter mode, no extent
           0x15: 2,    # ROT     (angle, glyph)
           HINT_HELD: 0,  # a cell marker: no extent, draws nothing
           HINT_TOP: 0}   # likewise


def _3q_floor(v: int) -> int:
    """glyph_3q_floor() in base/font_lookup.h: floor(3v/4) (Python // floors)."""
    return (v * 3) // 4


def _3q_extent(w: int) -> int:
    """glyph_3q_extent(): source pixel s lands on floor(3s/4)."""
    return (w - 1) * 3 // 4 + 1 if w > 0 else 0


def _half_floor(v: int) -> int:
    """Floor division by two — glyph_half_floor() in base/font_lookup.h.

    Offsets are negative, so C truncation would be 1px off. This names the rule.
    """
    return v // 2


def _trunc_div(a: int, b: int) -> int:
    """C integer division — truncate toward ZERO, not Python's floor.

    ⚠️ The \\v and \\t steps run on a cursor that can be NEGATIVE (MID_TWO_LINE).
    With `//`, (-10)//15 is -1 and the step becomes zero.
    """
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _walk_ops(cps):
    """Yield ``(is_op, cp)`` for a display list, consuming each op's ARGUMENTS once.

    One walk shared by measure, draw and the support check: an argument byte can
    itself be an op byte (``HINT_SZ_STOPSQ`` is (15,15)).

    ⚠️ A TRUNCATED op does not skip its missing arguments; the stray bytes are
    read as ordinary codepoints, as in the firmware.
    """
    skip = 0
    for i, cp in enumerate(cps):
        if skip:
            skip -= 1
            continue
        if cp in OP_ARGS:
            n = OP_ARGS[cp]
            args = ()
            if n and len(cps) - i - 1 >= n:
                skip = n
                args = tuple(cps[i + 1:i + 1 + n])
            yield True, cp, args
            continue
        yield cp < 0x20, cp, ()


# ---- composite-op primitives, ported from the firmware --------------------------
# lib/drivers/disp_array.c (kdisp_draw_badge_rect / rr_row_inset /
# kdisp_draw_glyph_rot_half_at) and base/font_lookup.c (kdisp_gfx_rot_half_extent).
# Ported exactly: they draw the lock badges and the context-menu pointer.
KDISP_BADGE_RADIUS = 2
KDISP_BADGE_BORDER = 2      # the released badge's stroke, matching the baked glyphs

# sin(15 deg * i) in 8.8 fixed point, i = 0..23 — the firmware's s_sin15 verbatim.
_SIN15 = (0, 66, 128, 181, 222, 247, 256, 247,
          222, 181, 128, 66, 0, -66, -128, -181,
          -222, -247, -256, -247, -222, -181, -128, -66)


def _rr_row_inset(j, top, bot, r):
    """How far row `j` is inset by a corner radius `r` — the firmware's rr_row_inset.

    ⚠️ Not a Bresenham arc: for r = 2 this insets 2,1,0 like the baked
    ICON_CAPSLOCK_* corners; Bresenham gives 1,0.
    """
    d = (top + r - j) if j < top + r else ((j - (bot - r)) if j > bot - r else 0)
    if d <= 0:
        return 0
    rem = r * r - d * d
    k = 0
    while (k + 1) * (k + 1) <= rem:
        k += 1
    return r - k


def draw_badge_rect(plot, x, y, width, height, r, border):
    """A rounded lock badge: `border` 0 fills it solid, else strokes a ring that thick.

    ⚠️ The inner radius is floored at 1 when the outer corner is rounded, not
    `r - border`: ICON_CAPSLOCK_OFF's hole insets 1 on its first row.
    """
    if width < 2 or height < 2:
        return
    r = max(0, min(r, (width - 1) // 2, (height - 1) // 2))
    border = max(0, border)
    x0, y0 = x, y
    x1, y1 = x + width - 1, y + height - 1
    hx0, hy0, hx1, hy1 = x0 + border, y0 + border, x1 - border, y1 - border
    hr = r - border
    if hr < 1:
        hr = 1 if r > 0 else 0
    for j in range(y0, y1 + 1):
        ins = _rr_row_inset(j, y0, y1, r)
        a, b = x0 + ins, x1 - ins
        if border > 0 and hy0 <= j <= hy1 and hx0 <= hx1:
            hins = _rr_row_inset(j, hy0, hy1, hr)
            ha, hb = hx0 + hins, hx1 - hins
            for i in range(a, b + 1):
                if i < ha or i > hb:
                    plot(i, j)
            continue
        for i in range(a, b + 1):
            plot(i, j)


def rot_half_extent(w, h, step):
    """The rotated-and-halved frame for a glyph — kdisp_gfx_rot_half_extent.

    Returns `(ct, st, cx, cy, x0, y0, out_w, out_h)` in 8.8 fixed point. Shared by
    measure and draw so both agree on what is plotted.
    """
    # Screen y runs DOWN: a visual counter-clockwise turn is a negative angle,
    # hence the (24 - step) index.
    idx = (24 - (step % 24)) % 24
    ct = _SIN15[(idx + 6) % 24]
    st = _SIN15[idx]
    cx = ((w - 1) << 8) // 2
    cy = ((h - 1) << 8) // 2
    xs, ys = [], []
    for c in range(4):
        sx = cx if (c & 1) else -cx
        sy = cy if (c & 2) else -cy
        xs.append(_asr8(sx * ct - sy * st))
        ys.append(_asr8(sx * st + sy * ct))
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    # Steps 25..48 are the same turn at one THIRD (KDISP_ROT_THIRD_STEP, firmware
    # base/font_lookup.h); 1..24 halve.
    n = rot_scale(step)
    return (ct, st, cx, cy, x0, y0,
            ((_asr8(x1 - x0) + 1) + n - 1) // n,
            ((_asr8(y1 - y0) + 1) + n - 1) // n)


ROT_THIRD_STEP = 24


def rot_scale(step):
    """The ROT op's downscale: 2 for steps 1..24, 3 for 25..48."""
    return 3 if step > ROT_THIRD_STEP else 2


def _int8(v):
    """A codepoint argument read as the firmware reads it: `(int8_t)text[n]`.

    Anything above 127 is a NEGATIVE position.
    """
    v &= 0xFF
    return v - 256 if v > 127 else v


def _asr8(v):
    """`v >> 8` with C's arithmetic shift on a negative value.

    Python's `>>` already floors; this names the rule.
    """
    return v >> 8


def load_renderer(font_dir: str) -> "Renderer":
    """A Renderer with the ALL_FONTS pool AND the HINT_MID face.

    Prefer this over ``Renderer(load_all_fonts(d))``: without the mid face a \\x16
    legend renders at full size.
    """
    # ⚠️ A missing mid header must not fail the whole renderer; unsupported_ops()
    # then refuses only the \x16 legends.
    try:
        mid = [load_ui_font(font_dir, MID_FONT_FILE, MID_FONT_SYMBOL)]
    except Exception:
        mid = None
    return Renderer(load_all_fonts(font_dir), mid_fonts=mid)

# keycode -> lang_lut row, in translate_keycode order
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ROW = {f"KC_{c}": 2 + i for i, c in enumerate(LETTERS)}
for i in range(1, 10): ROW[f"KC_{i}"] = 27 + i
ROW["KC_0"] = 37
ROW.update({"KC_MINUS": 43, "KC_EQUAL": 44, "KC_LBRC": 45, "KC_RBRC": 46,
            "KC_BACKSLASH": 47, "KC_SEMICOLON": 49,
            "KC_QUOTE": 50, "KC_GRAVE": 51, "KC_COMMA": 52, "KC_DOT": 53,
            "KC_SLASH": 54, "KC_NONUS_BACKSLASH": 55})
ROW["KC_NONUS_HASH"] = ROW["KC_BACKSLASH"]      # the same key to the computer: legend_row()
# contact-sheet layout (rows of keycodes); None = gap
SHEET = [
    ["KC_GRAVE","KC_1","KC_2","KC_3","KC_4","KC_5","KC_6","KC_7","KC_8","KC_9","KC_0","KC_MINUS","KC_EQUAL"],
    ["KC_Q","KC_W","KC_E","KC_R","KC_T","KC_Y","KC_U","KC_I","KC_O","KC_P","KC_LBRC","KC_RBRC","KC_BACKSLASH"],
    ["KC_A","KC_S","KC_D","KC_F","KC_G","KC_H","KC_J","KC_K","KC_L","KC_SEMICOLON","KC_QUOTE","KC_NONUS_HASH"],
    ["KC_NONUS_BACKSLASH","KC_Z","KC_X","KC_C","KC_V","KC_B","KC_N","KC_M","KC_COMMA","KC_DOT","KC_SLASH"],
]
VAR_SMALL, VAR_SHIFT, VAR_CAPS, VAR_ALTGR = 0, 1, 2, 3

# Keycap legend SIZE (HID cmd 34, firmware protocol v13+). Mirrors
# glyph_size_base[] / glyph_size_baseline[] in base/legend_plan.c: bigger faces are
# offset into private-use plane 15 so the resident small face cannot match them.
GLYPH_SIZE_BASE     = {0: 0, 1: 0xF0000, 2: 0xF3000}
GLYPH_SIZE_BASELINE = {0: 21, 1: 25, 2: 28}   # [0] unused: size S keeps the language offset
GLYPH_SIZE_MAX_LEN  = 4                        # glyph_size_remap()'s length guard
GLYPH_SIZE_NAMES    = {0: "small", 1: "medium", 2: "large"}
SET = {"letter": (57, 56), "num": (59, 58), "sym": (61, 60)}   # (voffset_row, hoffset_row)
# {letter|num|sym.altgrhalf}: per-layout, per-category opt-in to the half-size
# AltGr hint, read from the VAR_ALTGR sub-column.
ALTGR_HALF = {"letter": 62, "num": 63, "sym": 64}
# {letter|num|sym.heldhoffset|heldvoffset}: offset DELTA for the AltGr legend while
# AltGr is HELD (default 0). Read from VAR_ALTGR.
HELD = {"letter": (66, 65), "num": (68, 67), "sym": (70, 69)}   # (voffset_row, hoffset_row)

# ⚠️ Every row number above is HARDCODED: a settings row inserted above one
# re-points it silently. verify_setting_rows() checks the labels.
SETTING_ROW_LABELS = {
    56: "{letter.hoffset}",     57: "{letter.voffset}",
    58: "{num.hoffset}",        59: "{num.voffset}",
    60: "{sym.hoffset}",        61: "{sym.voffset}",
    62: "{letter.altgrhalf}",   63: "{num.altgrhalf}",   64: "{sym.altgrhalf}",
    65: "{letter.heldhoffset}", 66: "{letter.heldvoffset}",
    67: "{num.heldhoffset}",    68: "{num.heldvoffset}",
    69: "{sym.heldhoffset}",    70: "{sym.heldvoffset}",
}


def verify_setting_rows(L: "Lang") -> None:
    """Raise if a hardcoded settings row no longer holds the key it is meant to.

    Inserting a settings row shifts every row below it without any error.
    """
    wrong = {r: L.grid.get((r, 1)) for r, want in SETTING_ROW_LABELS.items()
             if L.grid.get((r, 1)) != want}
    if wrong:
        raise RuntimeError(
            "settings rows moved -- these hardcoded row numbers no longer match the "
            "sheet: " + ", ".join(f"row {r} holds {got!r}, expected "
                                  f"{SETTING_ROW_LABELS[r]!r}" for r, got in wrong.items()))


# ---- named glyphs + cell resolution ---------------------------------------
def parse_u_string(content: str) -> list[int]:
    """Codepoints from the body of a C U"..."/u"..." literal (handles \\xHH.., \\f \\v \\b \\n \\r \\t \\x05 \\x18)."""
    cps, i = [], 0
    simple = {'f': 0x0c, 'v': 0x0b, 'b': 0x08, 'n': 0x0a, 'r': 0x0d, 't': 0x09, '0': 0, '\\': 0x5c, '"': 0x22}
    while i < len(content):
        c = content[i]
        if c == '\\' and i + 1 < len(content):
            nx = content[i + 1]
            if nx == 'x':
                j = i + 2; h = ''
                while j < len(content) and content[j] in '0123456789abcdefABCDEF':
                    h += content[j]; j += 1
                cps.append(int(h, 16)); i = j; continue
            cps.append(simple.get(nx, ord(nx))); i += 2; continue
        cps.append(ord(c)); i += 1
    return cps


# ---- C macro reading (shared with keycap_preview, which re-exports these) --------
# Here, not in keycap_preview, so both modules can import them.


def _strip_c_comments(s: str) -> str:
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return re.sub(r"//[^\n]*", "", s)


_FUNC_MACRO_RE = re.compile(r"#define\s+(\w+)\(([^)]*)\)\s*((?:[^\n\\]|\\\n|\\)*)")


def parse_function_macros(*texts: str) -> dict:
    """Function-like `#define NAME(a, b) body` -> {name: (params, body)}.

    Needed for the settings legends (`MID_TWO_LINE`, `MID_WORD_OVER_ICON`,
    `SETTING_LBL`); an unknown macro renders as its own name.
    """
    out = {}
    for text in texts:
        for m in _FUNC_MACRO_RE.finditer(_strip_c_comments(text)):
            params = [x.strip() for x in m.group(2).split(",") if x.strip()]
            # ⚠️ Strip LINE CONTINUATIONS (one backslash) only; a blanket strip also
            # eats the escapes inside the literals.
            body = re.sub(r"\\\s*\n\s*", " ", m.group(3)).strip()
            if params and body:
                out[m.group(1)] = (params, body)
    return out


# Caps the expanded text: a macro repeating its argument doubles it per step.
# Real legends expand to a few hundred characters.
MAX_EXPANDED_LEN = 4096


def expand_function_macros(expr: str, macros: dict, depth: int = 64) -> str:
    """Expand `SETTING_LBL("IDLE:", "Pulse")` down to its literals.

    ⚠️ Bounded so a self-referencing macro cannot hang the editor. The bound counts
    EXPANSIONS, not depth: the firmware 1.0.0 context-menu legend makes ten calls.
    """
    for _ in range(depth):
        m = _find_macro_call(expr, macros)
        if m is None:
            return expr
        name, args, start, end = m
        params, body = macros[name]
        if len(args) != len(params):
            return expr                      # arity mismatch: leave it alone
        # Measure the step BEFORE building it. An over-budget step is not taken;
        # the caller gets unexpanded text and drops the legend.
        grown = len(body)
        for param, arg in zip(params, args):
            grown += len(re.findall(r"\b" + re.escape(param) + r"\b", body)) * (len(arg) + 1)
        if len(expr) - (end - start) + grown > MAX_EXPANDED_LEN:
            return expr
        for param, arg in zip(params, args):
            # ⚠️ A FUNCTION replacement: a string is read as a template, and a C
            # escape such as `\x42` raises `bad escape`.
            paste = "U" + arg
            body = re.sub(r"U\s*##\s*\b" + re.escape(param) + r"\b",
                          lambda _m, r=paste: r, body)
            body = re.sub(r"\b" + re.escape(param) + r"\b",
                          lambda _m, r=arg: r, body)
        expr = expr[:start] + body + expr[end:]
    return expr


def _find_macro_call(expr: str, macros: dict):
    """The first `NAME(...)` in `expr` whose NAME we know, with its split arguments."""
    for m in re.finditer(r"\b(\w+)\s*\(", expr):
        if m.group(1) not in macros:
            continue
        depth, i, args, cur = 0, m.end() - 1, [], ""
        while i < len(expr):
            ch = expr[i]
            if ch == "(":
                depth += 1
                if depth == 1:
                    i += 1
                    continue
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append(cur.strip())
                    return m.group(1), [a for a in args if a], m.start(), i + 1
            elif ch == "," and depth == 1:
                args.append(cur.strip())
                cur = ""
                i += 1
                continue
            cur += ch
            i += 1
    return None


def load_named_glyphs(path: str, *extra: str) -> dict[str, list[int]]:
    """Named-glyph macros, merged over every header given (later files win).

    ⚠️ Legend macros also live in sibling headers (`keycode_helper.h` has the Intl
    ones); those are picked up below. An unseen macro renders as its own name.

    ⚠️ The body is read WHOLE. A truncated body still renders and looks correct
    but incomplete.
    """
    out = {}
    paths = [path, *extra]
    sibling = fw_file(os.path.dirname(os.path.dirname(os.path.abspath(path))),
                      'keys_com/keycode_helper.h')
    if not extra and os.path.exists(sibling):
        paths.append(sibling)
    texts = []
    for p in paths:
        if not os.path.exists(p):
            continue
        with open(p, encoding='utf-8') as fh:
            texts.append(fh.read())
    if not texts:
        return out

    # Function-like macros first: an object macro's body can call one.
    calls = parse_function_macros(*texts)
    bodies = {}
    for text in texts:
        # ⚠️ Join C line continuations before matching.
        joined = re.sub(r'\\\s*\n\s*', ' ', _strip_c_comments(text))
        for m in re.finditer(r'^[ \t]*#define[ \t]+([A-Za-z_]\w*)[ \t]+(\S.*?)[ \t]*$',
                             joined, re.M):
            bodies[m.group(1)] = m.group(2).strip()
    _resolve_macro_bodies(out, bodies, calls)
    return out


_LITERAL_OR_NAME = re.compile(r'[uU]"(?:\\.|[^"\\])*"|[A-Za-z_]\w*')


def _resolve_macro_bodies(out: dict, bodies: dict, calls: dict) -> None:
    """Expand each `#define` body down to codepoints, in `out`.

    Bounded passes, so a self-referencing macro cannot spin. A body still holding
    an unknown name is LEFT OUT, so `unresolved_tokens` reports it and the legend
    is refused rather than drawn partially.
    """
    for _ in range(6):
        progressed = False
        for name, body in bodies.items():
            if name in out:
                continue
            expanded = expand_function_macros(body, calls) if calls else body
            if '(' in expanded and re.search(r'\b[A-Za-z_]\w*\s*\(', expanded):
                continue                 # an unexpanded call: try again next pass
            cps, ok = [], True
            for tok in _LITERAL_OR_NAME.finditer(expanded):
                t = tok.group(0)
                if t[0] in 'uU' and t[1:2] == '"':
                    cps += parse_u_string(t[2:-1])
                elif t in out:
                    cps += list(out[t])
                else:
                    ok = False
                    break
            if ok and cps:
                out[name] = cps
                progressed = True
        if not progressed:
            break


def _open_lang_workbook(lang_dir: str):
    """The firmware's language tables, opened like the old lang_lut.xlsx.

    YAML under lang/lut/ (read by lang/lang_table.py), or lang/lang_lut.xlsx in an
    older checkout (needs openpyxl). Both give the same cell values."""
    if os.path.exists(os.path.join(lang_dir, 'lang_table.py')) and \
            os.path.isdir(os.path.join(lang_dir, 'lut')):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'lang_table', os.path.join(lang_dir, 'lang_table.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.load_workbook(os.path.join(lang_dir, 'lut'))
    xlsx = os.path.join(lang_dir, 'lang_lut.xlsx')
    if os.path.exists(xlsx):
        from openpyxl import load_workbook
        return load_workbook(xlsx, data_only=True, read_only=True)
    raise FileNotFoundError(f"no language tables in {lang_dir} (lut/ or lang_lut.xlsx)")


def lang_data_present(lang_dir: str) -> bool:
    """True if `lang_dir` holds the language tables in either format."""
    return os.path.isdir(os.path.join(lang_dir, 'lut')) or \
        os.path.exists(os.path.join(lang_dir, 'lang_lut.xlsx'))


# The cells of lang/os_legends.yaml.
OS_CELLS = {"base": VAR_SMALL, "shift": VAR_SHIFT, "caps": VAR_CAPS, "altgr": VAR_ALTGR}


def load_os_legends(lang_dir: str) -> dict:
    """lang/os_legends.yaml: {lang: {os: {keycode: {cell: value}}}}, or {} when
    the firmware checkout has none."""
    import yaml
    path = os.path.join(lang_dir, "os_legends.yaml")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:       # the C reader is 5 times faster
        return yaml.load(f, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}


def os_cell(text: str, named: dict) -> str:
    """One os_legends.yaml value as a raw key_lut cell; "" clears the cell.

    Mirrors `_os_cell` in lang_lut.c's cog block: the value is C only when all of it
    is named glyphs and U"..." literals, other text is drawn as written."""
    if text == "":
        return ""
    expr = r'(?:[uU]"(?:[^"\\\n]|\\.)*"|[A-Za-z_]\w*)'
    if re.fullmatch(rf"\s*{expr}(?:\s+{expr})*\s*", text) and all(
            t[:2] in ('u"', 'U"') or t in named for t in re.findall(expr, text)):
        return text
    return 'U"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def os_legend_cells(lang_dir: str, named: dict) -> dict:
    """`load_os_legends`, with every value as a raw cell `Lang.resolve` reads."""
    return {lang: {os_name: {kc: {c: os_cell(v, named) for c, v in cells.items()}
                             for kc, cells in keys.items()}
                   for os_name, keys in blocks.items()}
            for lang, blocks in load_os_legends(lang_dir).items()}


def case_pair(lo: int, up: int) -> bool:
    """True when `up` is the capital of the small letter `lo`: ulang_case_pair() in
    base/user_lang_store.h."""
    if (0x61 <= lo <= 0x7A or (0xE0 <= lo <= 0xFE and lo != 0xF7)
            or (0x3B1 <= lo <= 0x3C9 and lo != 0x3C2) or 0x430 <= lo <= 0x44F):
        return up == lo - 0x20
    if 0x450 <= lo <= 0x45F:
        return up == lo - 0x50
    if 0x100 <= lo <= 0x17F:
        # The small letter is the odd one, but the even one in 0x139-0x148 and from 0x179.
        small = 0 if 0x139 <= lo <= 0x148 or lo >= 0x179 else 1
        return lo & 1 == small and up == lo - 1 and lo not in (0x131, 0x138, 0x149, 0x17F)
    if 0x1E01 <= lo <= 0x1E95 or 0x1EA1 <= lo <= 0x1EFF:
        return bool(lo & 1) and up == lo - 1
    return False


class Lang:
    # The per-OS legends (os_legend_cells) and the cells the selected OS replaces.
    # Class attributes, because the shipped reader is built without __init__.
    os_legends: dict = {}
    _os_view: dict = {}
    _os_name: str = "windows"

    def __init__(self, lang_dir: str, named: dict):
        # keyboards/polykybd/lang, or a file in it (the old lang_lut.xlsx argument).
        if not os.path.isdir(lang_dir):
            lang_dir = os.path.dirname(os.path.abspath(lang_dir))
        self.lang_dir = lang_dir  # shift_preview.py is in this directory
        wb = _open_lang_workbook(lang_dir)
        ws = wb['key_lut']
        self.named = named
        # Materialise the sheet once: a read_only openpyxl sheet re-scans per .cell().
        self.grid = {}
        for r, rowvals in enumerate(ws.iter_rows(values_only=True), start=1):
            for c, v in enumerate(rowvals, start=1):
                if v is not None and v != '':
                    self.grid[(r, c)] = v
        if hasattr(wb, 'close'):
            wb.close()
        self.langs = []
        i = 0
        while self.grid.get((1, 2 + i * 4)):
            self.langs.append(self.grid[(1, 2 + i * 4)])
            i += 1
        self.os_legends = os_legend_cells(lang_dir, named)

    def set_os(self, block: str | None):
        """Draw the legends of one os_legends.yaml block; None is the plain table."""
        self._os_name = block or "windows"
        self._os_view = {
            (self.langs.index(lang), ROW[kc], OS_CELLS[c]): v or None
            for lang, blocks in self.os_legends.items() if lang in self.langs
            for kc, cells in (blocks.get(block) or {}).items() if kc in ROW
            for c, v in cells.items() if c in OS_CELLS}

    def os_replaces(self, lang_idx0, row, *variants) -> bool:
        """True when the selected OS sets one of these cells, empty included."""
        return any((lang_idx0, row, v) in self._os_view for v in variants)

    def basecol(self, lang): return 2 + self.langs.index(lang) * 4

    def cell(self, lang_idx0, row, var):
        """raw cell value at language (0-based index), row, variation column. The
        selected OS's cell comes first, as in the firmware's lang_cell()."""
        if (lang_idx0, row, var) in self._os_view:
            return self._os_view[(lang_idx0, row, var)]
        return self.grid.get((row, 2 + lang_idx0 * 4 + var))

    def resolve(self, val) -> list[int] | None:
        """cell value -> list of codepoints (the U'...' the firmware would build), or None."""
        if val is None or val == '': return None
        if isinstance(val, (int, float)): return [ord(c) for c in str(int(val))]
        s = str(val).strip()
        # Tokenise like make_key: a quoted literal is ONE token even with spaces
        # (u"[ {"); only whitespace outside literals separates tokens.
        cps = []
        for m in re.finditer(r'[uU]"(?:\\.|[^"\\])*"|\S+', s):
            cps += self.resolve_token(m.group(0))
        return cps or None

    def unresolved_tokens(self, val) -> list:
        """The MACRO-looking tokens in `val` that this table has no glyphs for.

        ⚠️ `resolve_token` parses an unknown token as literal text, so a missing
        macro draws its own name. A caller should refuse a legend reported here, as
        for `Renderer.unsupported_ops`. Macro-looking = ALL-CAPS, 2+ characters.
        """
        if val is None or val == '' or isinstance(val, (int, float)):
            return []
        out = []
        for m in re.finditer(r'[uU]"(?:\\.|[^"\\])*"|\S+', str(val).strip()):
            t = m.group(0)
            if t in self.named or not re.fullmatch(r'[A-Z][A-Z0-9_]+', t):
                continue
            out.append(t)
        return out

    def resolve_token(self, t: str) -> list[int]:
        if t in self.named: return list(self.named[t])
        m = re.match(r'^[uU]"((?:\\.|[^"\\])*)"$', t)
        if m: return parse_u_string(m.group(1))
        # A bare cell is the body of an implicit U"...": parse its \x.. / \f escapes.
        return parse_u_string(t)

    # translate_keycode (small) with NULL -> en-US(0) fallback; returns (used_lang, cps|None)
    def small(self, lang_idx, row):
        v = self.cell(lang_idx, row, VAR_SMALL)
        cps = self.resolve(v)
        if cps is None:
            return 0, self.resolve(self.cell(0, row, VAR_SMALL))
        return lang_idx, cps

    def var(self, used_lang, row, var):
        return self.resolve(self.cell(used_lang, row, var))


def get_setting(L: Lang, row: int, lang_idx: int, var: int) -> int:
    v = L.cell(lang_idx, row, var)
    if v is None or v == '': return 0
    if isinstance(v, str) and v.strip().upper() == 'HIDE': return HIDE
    return int(v)


# ---- GFX text blit (parameterised y; mirrors kdisp_write_gfx_text_cy) ------
class Renderer:
    def __init__(self, fonts, mid_fonts=None):
        self.fonts = fonts
        self.base_yadv = fonts[0].yAdvance
        # HINT_MID's face is a SEPARATE pool: its own yAdvance is the baseline
        # reference for its glyphs. None = \x16 unsupported.
        self.mid_fonts = list(mid_fonts) if mid_fonts else None

    @staticmethod
    def _font_in(pool, cp):
        for f in pool:
            if f.first <= cp <= f.last:
                g = f.glyphs[cp - f.first]
                # Skip empty padding glyphs so a later font wins; a real space has
                # advance > 0. Mirrors disp_array.c.
                if g['width'] == 0 and g['height'] == 0 and g['xAdvance'] == 0:
                    continue
                return f
        return None

    def _font(self, cp):
        return self._font_in(self.fonts, cp)

    def _run_glyph(self, pool, cp, small, cut=False):
        """(font, codepoint, halved) for one codepoint of a text run. A SMALL run takes
        the hint-face glyph where a font has one and draws it as it is, else it halves
        the full-size glyph: kdisp_gfx_small_glyph(). `cut` (HINT_CUT) always halves."""
        if small and not cut and 0x20 < cp <= 0x1FFFF:
            f = self._font_in(pool, HINT_FACE_BASE + cp)
            if f is not None:
                return f, HINT_FACE_BASE + cp, False
        return self._font_in(pool, cp), cp, small

    def _pool(self, cp, mid):
        """(pool, baseline-reference yAdvance) for one codepoint of a run.

        The mid face is ASCII-only, so other glyphs come from the caller's pool at
        full size. The baseline reference follows that per-glyph choice.
        """
        if mid and self.mid_fonts and self._font_in(self.mid_fonts, cp) is not None:
            return self.mid_fonts, self.mid_fonts[0].yAdvance
        return self.fonts, self.base_yadv

    def _draw_glyph_half(self, plot, x, y, ch):
        """Halve a glyph (2x2-OR) and plot it with its top-left at (x, y).

        Mirrors kdisp_draw_glyph_half_at: no baseline align, no xOffset, no cursor
        advance.

        ⚠️ 2x2-OR, not decimation: decimation breaks the 1px strokes.
        """
        f = self._font(ch)
        if f is None or not (f.first <= ch <= f.last):
            return
        g = f.glyphs[ch - f.first]
        w, h = g['width'], g['height']
        if w <= 0 or h <= 0:
            return
        cb = (h + 7) >> 3
        bo = g['bitmapOffset']
        for dy in range((h + 1) // 2):
            for dx in range((w + 1) // 2):
                lit = False
                for oy in range(2):
                    for ox in range(2):
                        sx, sy = dx * 2 + ox, dy * 2 + oy
                        if sx >= w or sy >= h:
                            continue
                        if f.bitmap[bo + sx * cb + (sy >> 3)] & (1 << (sy & 7)):
                            lit = True
                            break
                    if lit:
                        break
                if lit:
                    plot(x + dx, y + dy)

    def _draw_glyph_rot_half(self, plot, x, y, ch, step):
        """Rotate a glyph counter-clockwise by step*15 deg, halve it, plot at (x, y).

        Mirrors kdisp_draw_glyph_rot_half_at: no baseline align, no xOffset, no
        cursor advance.

        ⚠️ Rotates at FULL resolution, then halves; halving first breaks edges.
        """
        f = self._font(ch)
        if f is None or not (f.first <= ch <= f.last):
            return
        g = f.glyphs[ch - f.first]
        w, h = g['width'], g['height']
        if w <= 0 or h <= 0:
            return
        cb = (h + 7) >> 3
        bo = g['bitmapOffset']
        ct, st, cx, cy, x0, y0, ow, oh = rot_half_extent(w, h, step)
        n = rot_scale(step)
        for dy in range(oh):
            for dx in range(ow):
                lit = False
                for o in range(n * n):
                    # Full-resolution pixel, centre-relative for the inverse rotation.
                    fx = ((dx * n + (o % n)) << 8) + x0
                    fy = ((dy * n + (o // n)) << 8) + y0
                    sx = _asr8(fx * ct + fy * st) + cx
                    sy = _asr8(-fx * st + fy * ct) + cy
                    ix, iy = _asr8(sx + 128), _asr8(sy + 128)
                    if ix < 0 or ix >= w or iy < 0 or iy >= h:
                        continue
                    if f.bitmap[bo + ix * cb + (iy >> 3)] & (1 << (iy & 7)):
                        lit = True
                        break
                if lit:
                    plot(x + dx, y + dy)


    def unsupported_ops(self, cps) -> set:
        """The ops in `cps` this renderer cannot follow — empty means it can draw it.

        A caller showing the result as the keyboard should refuse such a legend.
        HINT_MID is unsupported when no mid face was loaded.
        """
        bad = {cp for is_op, cp, _a in _walk_ops(cps)
               if is_op and cp not in SUPPORTED_OPS}
        if self.mid_fonts is None and HINT_MID in cps:
            bad.add(HINT_MID)
        return bad

    def bounds(self, cps):
        """(min,max) horizontal extent relative to cursor 0 — kdisp_gfx_text_bounds."""
        xmn, xmx, _ymn, _ymx = self.bbox(cps)
        return xmn, xmx


    def bbox(self, cps):
        """Full ink box relative to the draw origin (x from origin x, y from the
        baseline) — like kdisp_gfx_text_bbox. Mirrors draw()'s cursor rules,
        including the per-font yAdvance shift, so a caller can clamp a draw
        position to keep the glyph on the panel."""
        x = y = 0
        xmn = ymn = 127
        xmx = ymx = -128
        small = mid = tq = cut = False
        for is_op, cp, args in _walk_ops(cps):
            if cp == 0x05: y += 2; continue
            if cp == 0x06: x += 2; continue
            if cp == 0x18: x = y = 0; continue
            # ⚠️ No clamp at 0 in this RELATIVE walk, or a leading `\f` nudge is
            # lost. Mirrors font_lookup.c's `saturate` flag (false here).
            if cp == 0x08: x -= 2; continue
            if cp == 0x0c: y -= 2; continue
            if cp == 0x09: x += (_trunc_div(x, 36) + 1) * 36; continue
            if cp == 0x0a: y += self.base_yadv; x = 0; continue
            if cp == 0x0b: y += (_trunc_div(y, 15) + 1) * 15; continue
            if cp == 0x0d: x = 0; continue
            if cp == HINT_SMALL: small = True; continue
            if cp == HINT_3Q: tq = True; continue
            if cp == HINT_CUT: cut = True; continue
            if cp == HINT_MID: mid = True; continue
            if cp == HINT_BASE: small = mid = tq = cut = False; continue
            # ⚠️ Composite ops are NOT measured, as in the firmware's relative bbox:
            # they need the draw origin. draw() handles them.
            if is_op and cp in OP_ARGS: continue
            pool, base_yadv = self._pool(cp, mid)
            f, ch, half = self._run_glyph(pool, cp, small, cut)
            if f is None:
                # Missing glyph: full size substitutes '!' and advances; SMALL
                # draws nothing and does not advance (font_lookup.c, qmk#252).
                if small or tq: continue
                f = pool[0]; ch = ord('!')
            if not (f.first <= ch <= f.last): continue
            g = f.glyphs[ch - f.first]
            gyadj = f.yAdvance - base_yadv
            w, h = g['width'], g['height']
            if w > 0 and h > 0:
                # SMALL: halved, floored extents, as kdisp_write_gfx_char_half.
                q = tq and not small   # 3Q mirrors kdisp_write_gfx_char_3q the same way
                gx = _half_floor(g['xOffset']) if half else _3q_floor(g['xOffset']) if q else g['xOffset']
                gw = (w + 1) // 2 if half else _3q_extent(w) if q else w
                gh = (h + 1) // 2 if half else _3q_extent(h) if q else h
                gy = (_half_floor(gyadj + g['yOffset']) if half
                      else _3q_floor(gyadj + g['yOffset']) if q else gyadj + g['yOffset'])
                xmn = min(xmn, x + gx)
                xmx = max(xmx, x + gx + gw - 1)
                ymn = min(ymn, y + gy)
                ymx = max(ymx, y + gy + gh - 1)
            x += ((g['xAdvance'] + 1) // 2 if half
                  else (g['xAdvance'] * 3 + 3) // 4 if tq and not small else g['xAdvance'])
        if xmx < xmn: return 0, 0, 0, 0
        return xmn, xmx, ymn, ymx


    def relocate(self, cps, size):
        """glyph_size_remap(): the legend at the requested size, or None to fall
        back to the small face. ALL-OR-NOTHING — a partial hit would mix two faces
        (and so two baselines) in one legend."""
        if size == 0 or not cps:
            return None
        base = GLYPH_SIZE_BASE[size]
        out = []
        for cp in cps:
            if cp < 0x20:
                # Mirrors glyph_size_remap(): drop the zero-argument cursor nudges
                # (tuned for the small face); any other op bails.
                if cp in (0x05, 0x06, 0x08, 0x0B, 0x0C):
                    continue
                return None
            if len(out) + 1 >= GLYPH_SIZE_MAX_LEN + 1:
                return None
            rel = base + cp
            if self._font(rel) is None:
                return None
            out.append(rel)
        return out or None

    def draw(self, setpix, cps, x, y, clearpix=None):
        """Draw a display list. `clearpix` enables HINT_ERASE (\\x14).

        ⚠️ Without a `clearpix` the erase ops plot NOTHING; as ink they would fill
        the lock badge's cut-out.
        """
        xc, yc = x, y
        erase = False

        def plot(bx, by):
            """Buffer coords -> the caller's pixel space. Mirrors kdisp_plot_ink:
            every path goes through it, so erase mode covers all ops."""
            vx, vy = bx - BUFFER_X, by
            if not (-OVERSHOOT <= vx < OLED_W + OVERSHOOT
                    and -OVERSHOOT <= vy < OLED_H + OVERSHOOT):
                return
            if erase:
                if clearpix is not None:
                    clearpix(vx, vy)
            else:
                setpix(vx, vy)
        # HINT_SMALL / HINT_3Q / HINT_MID latch until HINT_BASE; \x18 resets only the
        # cursor. \x10 after \x16 half-scales the 19px face.
        small = mid = tq = cut = False
        for is_op, cp, args in _walk_ops(cps):
            if cp == 0x05: yc += 2; continue
            if cp == 0x06: xc += 2; continue
            if cp == 0x18: xc, yc = x, y; continue
            if cp == 0x08: xc = xc - 2 if xc > 1 else 0; continue
            if cp == 0x0c: yc = yc - 2 if yc > 1 else 0; continue
            if cp == 0x09: xc += (_trunc_div(xc - x, 36) + 1) * 36; continue
            if cp == 0x0a: yc += self.base_yadv; xc = x; continue
            if cp == 0x0b: yc += (_trunc_div(yc - y, 15) + 1) * 15; continue
            if cp == 0x0d: xc = x; continue
            if cp == HINT_SMALL: small = True; continue
            if cp == HINT_3Q: tq = True; continue
            if cp == HINT_CUT: cut = True; continue
            if cp == HINT_MID: mid = True; continue
            if cp == HINT_BASE: small = mid = tq = cut = False; continue
            # ⚠️ MOVE is ABSOLUTE. The firmware's jitter offset is 0 in a preview.
            if cp == 0x0E:
                if args: xc, yc = _int8(args[0]), _int8(args[1])
                continue
            if cp == 0x13:
                if args:
                    # style 2 = solid, 3 = 1px outline, 4 = SQUARE solid; else the
                    # released ring. Radius is fixed to match ICON_CAPSLOCK_*.
                    style = args[2]
                    draw_badge_rect(plot, xc, yc, _int8(args[0]), _int8(args[1]),
                                    0 if style == 4 else KDISP_BADGE_RADIUS,
                                    0 if style in (2, 4) else 1 if style == 3
                                    else KDISP_BADGE_BORDER)
                continue
            if cp == 0x0F:
                if args: self._draw_glyph_half(plot, xc, yc, args[0])
                continue
            if cp == 0x14: erase = True; continue
            if cp == 0x15:
                if args: self._draw_glyph_rot_half(plot, xc, yc, args[1], args[0])
                continue
            # Ops without a primitive here draw NOTHING; unsupported_ops() names them.
            if is_op and cp in OP_ARGS: continue
            pool, base_yadv = self._pool(cp, mid)
            f, ch, half = self._run_glyph(pool, cp, small, cut)
            if f is None:
                # ⚠️ Only the FULL-SIZE writer substitutes '!'. The half and 3/4
                # writers draw nothing and do not advance.
                if small or tq: continue
                f = pool[0]; ch = ord('!')
            if not (f.first <= ch <= f.last): continue
            g = f.glyphs[ch - f.first]
            gyadj = f.yAdvance - base_yadv
            bo = g['bitmapOffset']
            w, h = g['width'], g['height']
            cb = (h + 7) >> 3             # column-native (OLED page) bytes per column
            if half:
                # 2x2-OR downsample, as kdisp_write_gfx_char_half.
                gx0 = xc + _half_floor(g['xOffset'])
                gy0 = yc + _half_floor(gyadj + g['yOffset'])
                for dy in range((h + 1) // 2):
                    for dx in range((w + 1) // 2):
                        lit = False
                        for oy in range(2):
                            for ox in range(2):
                                sx, sy = dx * 2 + ox, dy * 2 + oy
                                if sx >= w or sy >= h: continue
                                if f.bitmap[bo + sx * cb + (sy >> 3)] & (1 << (sy & 7)):
                                    lit = True; break
                            if lit: break
                        if not lit: continue
                        plot(gx0 + dx, gy0 + dy)
                xc += (g['xAdvance'] + 1) // 2
                continue
            if tq and not small:
                # kdisp_write_gfx_char_3q: each lit source pixel at floor(3s/4), OR-ed
                gx0 = xc + _3q_floor(g['xOffset'])
                gy0 = yc + _3q_floor(gyadj + g['yOffset'])
                for sx in range(w):
                    for sy in range(h):
                        if f.bitmap[bo + sx * cb + (sy >> 3)] & (1 << (sy & 7)):
                            plot(gx0 + sx * 3 // 4, gy0 + sy * 3 // 4)
                xc += (g['xAdvance'] * 3 + 3) // 4
                continue
            gy = yc + gyadj
            for xx in range(w):
                col = bo + xx * cb
                for yy in range(h):
                    if f.bitmap[col + (yy >> 3)] & (1 << (yy & 7)):
                        # ⚠️ Through plot(), NOT setpix, so HINT_ERASE reaches text.
                        plot(xc + g['xOffset'] + xx, gy + g['yOffset'] + yy)
            xc += g['xAdvance']


def clamp_legend(x, y, xmn, xmx, ymn, ymx, keep_top=False):
    """legend_plan_clamp() -- slide a draw origin so a measured ink box lands on the
    panel. ONE definition of the edge for all three elements (base / Shift / AltGr).

    ⚠️ Order matters: the WEST edge takes priority for an over-wide glyph, the SOUTH
    edge for an over-tall one.
    """
    if x + xmx > BUFFER_X + SCREEN_WIDTH - 1: x = BUFFER_X + SCREEN_WIDTH - 1 - xmx
    if x + xmn < BUFFER_X:                    x = BUFFER_X - xmn
    if keep_top:   # legend_plan_clamp_keep_top(): the bottom first, so the top wins
        if y + ymx > OLED_H - 1:              y = OLED_H - 1 - ymx
        if y + ymn < 0:                       y = -ymn
        return x, y
    if y + ymn < 0:                           y = -ymn
    if y + ymx > OLED_H - 1:                  y = OLED_H - 1 - ymx
    return x, y


def keeps_top(cps):
    """cell_keeps_top() in render_key.c: the cell starts with \\x1A (HINT_TOP), alone or
    right after \\x19 (HINT_HELD)."""
    if cps and cps[0] == HINT_HELD:
        cps = cps[1:]
    return bool(cps) and cps[0] == HINT_TOP


def shift_preview_rule(L: Lang):
    """`preview_is_redundant` out of the FIRMWARE's own lang/shift_preview.py, bound
    to this workbook's named-glyph table. Call it with the two RAW key_lut cells.

    ⚠️ Imported, not re-implemented, and fed RAW cells: cog builds the firmware's
    `shift_preview_redundant` bitmap from the same file, so preview and panel agree.

    Sources, in order:

    * a `Lang` carrying `shift_suppressed` (baked at export; the shipped preview
      has no firmware checkout);
    * a `Lang` that knows its workbook path -- import the module beside it;
    * else `_NO_SHIFT_RULE`, which keeps every preview.

    ⚠️ "No rule" is a FALSY CALLABLE, not `False`: callers use both `if rule` and
    `rule(base, shift)`.

    ⚠️ Cached ON THE `Lang`, never in a module global: two `Lang` objects can
    disagree.
    """
    cached = getattr(L, "_shift_rule", None)
    if cached is not None:
        return cached
    rule = _NO_SHIFT_RULE
    baked = getattr(L, "shift_suppressed", None)
    if baked is not None:
        rule = _BakedShiftRule(baked)
    elif getattr(L, "lang_dir", None):
        path = os.path.join(L.lang_dir, 'shift_preview.py')
        if os.path.exists(path):
            import importlib.util
            spec = importlib.util.spec_from_file_location('shift_preview', path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            rule = lambda base, shift, _m=mod, _n=L.named: \
                _m.preview_is_redundant(base, shift, _n)
    try:
        L._shift_rule = rule
    except AttributeError:                 # a Lang that refuses attributes
        pass
    return rule


class _NoShiftRule:
    """Callable so a caller can always ask; falsy so it can also ask whether asking
    is worth anything. Answers "not redundant", i.e. keep the preview."""

    def __bool__(self):
        return False

    def __call__(self, base_cell, shift_cell):
        return False


_NO_SHIFT_RULE = _NoShiftRule()


class _BakedShiftRule:
    """The exported decision, answering the same `(base_cell, shift_cell)` call.

    Matches on the CELLS: the verdict depends on nothing else.
    """

    def __init__(self, pairs):
        self.pairs = {(_cell_key(b), _cell_key(s)) for b, s in pairs}

    def __call__(self, base, shift):
        return (_cell_key(base), _cell_key(shift)) in self.pairs


#: base/bidi_mirror.h: a right-to-left language stores the bracket that the key types and
#: draws the mirrored one.
MIRROR = {ord(a): ord(b) for pair in ("()", "[]", "{}", "<>", "«»", "‹›", "⟨⟩", "⸨⸩") for a, b in (pair, pair[::-1])}


def right_to_left(L: Lang, li: int) -> bool:
    """lang_is_rtl(): most letter keys of the language have a letter of such a script.
    A user language's `Lang` says so itself (keycap_preview.py)."""
    if getattr(L, "rtl", None) is not None:
        return L.rtl
    score = 0
    for kc in LETTERS:
        cps = [c for c in L.resolve(L.cell(li, ROW["KC_" + kc], VAR_SMALL)) or () if c >= 0x20]
        if cps:
            score += 1 if unicodedata.bidirectional(chr(cps[0])) in ("R", "AL") else -1
    return score > 0


def as_drawn(cps, rtl: bool):
    """The legend with its brackets mirrored for a right-to-left language."""
    return type(cps)(MIRROR.get(c, c) for c in cps) if cps and rtl else cps


def _cell_key(v):
    """A raw key_lut cell as the one string form both sides agree on.

    openpyxl gives an int for a numeric cell, JSON a string. `None` stays distinct
    from "".
    """
    return None if v is None else str(v).strip()


def shift_suppressed_pairs(L: Lang):
    """Every distinct (base, shift) CELL pair the rule suppresses, for the export.

    Pairs, not (lang, key) indices, so the set stays valid if a layout is inserted.
    """
    rule = shift_preview_rule(L)
    if not rule:
        raise RuntimeError("shift_preview.py not reachable -- cannot bake the rule")
    out = set()
    for li in range(len(L.langs)):
        for kc, row in ROW.items():
            base, shift = shift_preview_cells(L, li, row)
            if rule(base, shift):
                out.add((_cell_key(base), _cell_key(shift)))
    return sorted(out)


def shift_preview_cells(L: Lang, li: int, row: int):
    """The RAW (base, shift) cells the keycap actually DRAWS for this key.

    Mirrors the pair the firmware judges: `translate_keycode()` falls back to the
    en-US base whenever the layout has none, while `translate_keycode_only_shift()`
    falls back to the en-US Shift only when the layout has neither of its own.
    """
    base = L.cell(li, row, VAR_SMALL)
    shift = L.cell(li, row, VAR_SHIFT)
    if base is None and shift is None:
        shift = L.cell(0, row, VAR_SHIFT)
    if base is None:
        base = L.cell(0, row, VAR_SMALL)
    return base, shift


def shift_preview(L: Lang, li: int, row: int):
    """The Shift legend a key previews at rest, or None:
    translate_keycode_only_shift() in lang/lang_lut.c."""
    if L.os_replaces(li, row, VAR_SMALL, VAR_SHIFT):
        # The baked rule judges the table's cells, so an OS's cells are judged as
        # drawn. An empty base draws the whole en-US key, its Shift legend included.
        src = 0 if L.cell(li, row, VAR_SMALL) is None else li
        base, shift = L.var(src, row, VAR_SMALL), L.var(src, row, VAR_SHIFT)
        if (base and shift and len(base) == len(shift) == 1
                and case_pair(base[0], shift[0])):
            return None
        return shift
    # en-US Shift only when the key has neither its own Shift nor base. NOT tied to
    # small()'s used_lang.
    shift = L.var(li, row, VAR_SHIFT)
    if shift is None and L.cell(li, row, VAR_SMALL) is None:
        shift = L.var(0, row, VAR_SHIFT)
    # Drop a preview that only repeats the base letter in the other case (ä/Ä); see
    # shift_preview_rule().
    rule = shift_preview_rule(L)
    if rule and shift is not None and rule(*shift_preview_cells(L, li, row)):
        return None
    return shift


_shift_altgr_output: dict = {}      # {(path, options): (stamp, output)}


def _run_shift_altgr(path: str, *options: str) -> dict:
    """The output of a checkout's lang/shift_altgr.py. One run takes about 7 seconds, so the
    output is kept until a file it reads changes: lang/, fonts/ and the scripts in dev/tools/.

    ⚠️ Run as a program, not imported: it imports other modules of its checkout by plain
    names, which two checkouts in one process would share."""
    import subprocess
    lang = os.path.dirname(os.path.abspath(path))
    keyboard = os.path.dirname(lang)
    files = [os.path.join(folder, f) for top in (lang, os.path.join(keyboard, "fonts"))
             for folder, _dirs, names in os.walk(top) for f in names if not f.endswith(".pyc")]
    tools = os.path.join(keyboard, "dev", "tools")
    if os.path.isdir(tools):
        files += [os.path.join(tools, f) for f in os.listdir(tools) if f.endswith(".py")]
    stamp = {f: (st.st_mtime_ns, st.st_size) for f in files for st in (os.stat(f),)}
    key = (os.path.abspath(path), options)
    kept = _shift_altgr_output.get(key)
    if kept is None or kept[0] != stamp:
        # Audit: a fixed argument list without a shell; the path is a file of the
        # firmware checkout the caller chose.
        # nosemgrep
        out = subprocess.run([sys.executable, path, *options], capture_output=True, check=True)
        kept = _shift_altgr_output[key] = (stamp, out.stdout)
    return json.loads(kept[1])


def shift_altgr_table(L: Lang) -> dict:
    """{lang: {os: {keycode: codepoints}}}: what the AltGr hint shows while Shift is held,
    [] for no hint. The firmware's own lang/shift_altgr.py decides it (cog builds the C
    table from the same file); a shipped `Lang` carries `shift_altgr`, baked at export.
    {} on a checkout without the file: the hint then stays the AltGr cell."""
    table = getattr(L, "shift_altgr", None)
    if table is None:
        path = os.path.join(getattr(L, "lang_dir", None) or "", "shift_altgr.py")
        table = {}
        if os.path.exists(path):
            table = _run_shift_altgr(path)
        L.shift_altgr = table
    return table


def typed_levels(lang_dir: str) -> dict:
    """{lang: {os: {keycode: [altgr, shift+altgr]}}}: every character these levels type, from
    the firmware's lang/shift_altgr.py --typed. {} on a checkout that cannot say."""
    path = os.path.join(lang_dir, "shift_altgr.py")
    if not os.path.exists(path):
        return {}
    return _run_shift_altgr(path, "--typed")


def altgr_hint(L: Lang, li: int, row: int, shift: bool):
    """The AltGr legend for the modifiers held now, or None:
    translate_keycode_altgr_hint() in lang/lang_lut.c."""
    alt = L.var(li, row, VAR_ALTGR)
    if shift:
        kc = next((k for k, r in ROW.items() if r == row), None)
        keys = (shift_altgr_table(L).get(L.langs[li]) or {}).get(L._os_name) or {}
        if kc in keys:
            return list(keys[kc]) or None
    return alt


def _firmware_table(L: Lang, name: str, option: str, function: str) -> dict:
    """The output of the firmware's lang/shift_altgr.py with an option, kept as L.<name>.
    {} on a checkout whose file does not have `function`: it ignores the option."""
    table = getattr(L, name, None)
    if table is None:
        table, folder = {}, getattr(L, "lang_dir", None)     # None: the shipped preview data
        path = os.path.join(folder or "", "shift_altgr.py")
        if folder and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                known = f"def {function}(" in f.read()
            if known:
                table = _run_shift_altgr(path, option)
        setattr(L, name, table)
    return table


def altgr_held_table(L: Lang) -> dict:
    """{lang: {os: {keycode: codepoints}}}: what AltGr types on the keys without an AltGr
    cell."""
    return _firmware_table(L, "altgr_held", "--held", "held_entries")


def rest_hint_table(L: Lang) -> dict:
    """{lang: {os: [keycode]}}: the keys without an AltGr hint whose Shift+AltGr character
    shows at rest, with every other line dark."""
    return _firmware_table(L, "rest_hints", "--rest", "rest_hints")


def rest_hint(L: Lang, li: int, row: int):
    """The Shift+AltGr character a key without an AltGr hint shows at rest, or None:
    translate_keycode_rest_hint() in lang/lang_lut.c."""
    kc = next((k for k, r in ROW.items() if r == row), None)
    rest = (rest_hint_table(L).get(L.langs[li]) or {}).get(L._os_name) or ()
    return altgr_hint(L, li, row, True) if kc in rest else None


def altgr_legend(L: Lang, li: int, row: int, shift: bool):
    """The legend while AltGr is held, or None: translate_keycode_altgr_held() in
    lang/lang_lut.c. The hint, or what AltGr types on a key without one."""
    alt = altgr_hint(L, li, row, shift)
    if alt or shift:
        return alt
    kc = next((k for k, r in ROW.items() if r == row), None)
    return ((altgr_held_table(L).get(L.langs[li]) or {}).get(L._os_name) or {}).get(kc)


def place_altgr_hint(R, alt, half: int, h_off: int, v_off: int, big_ink_max=None):
    """(text to draw, x, y, ink box) of an AltGr hint: place_altgr_hint() in
    keys_com/render_key.c. `big_ink_max` is the right edge of a big legend beside it.

    `half` is `{letter|num|sym.altgrhalf}` in lang/lut/: 1 = the small font where it has the
    character, else cut to half; 2 = always cut to half.
    ⚠️ WHICH layouts is DATA, not a size test: AltGr ink height is about 20 px on Arabic and
    Latin. The size test only guards marks, which halving destroys: on the layouts that
    halve, no Windows hint is 9 or 10 px tall."""
    top = keeps_top(alt)        # before the ½ prefix goes in front
    box = R.bbox(alt)
    if half and box[3] - box[2] + 1 > ALTGR_HALF_MIN_INK_H and alt[0] != HINT_SMALL:
        alt = (HINT_SMALL,) + ((HINT_CUT,) if half == 2 else ()) + tuple(alt)
        box = R.bbox(alt)
    x = 28 + h_off
    # A big legend fills the height, so separate horizontally.
    if big_ink_max is not None and x + box[0] < big_ink_max + 2:
        x = big_ink_max + 2 - box[0]
    x, y = clamp_legend(x, BASELINE + v_off, *box, top)
    return alt, x, y, box


def altgr_corner(L: Lang, li: int, row: int):
    """The Shift+AltGr character while AltGr is held alone, or None when there is none or
    the legend shows it already: altgr_corner() in keys_com/render_key.c."""
    alt, both = altgr_legend(L, li, row, False), altgr_hint(L, li, row, True)
    return None if not both or (alt and list(alt) == list(both)) else both


def unstack_held(cps):
    """unstack_held() in keys_com/render_key.c: a stacked cell without its \\x18 and the
    nudges after it, when it fits the firmware's 24 code points."""
    if 0x18 not in cps or len(cps) >= 24:
        return cps
    out, skip = [], False
    for c in cps:
        if c == 0x18:
            skip = True
        elif not (skip and c in (0x0c, 0x08, 0x05, 0x06)):
            skip = False
            out.append(c)
    return out


def shift_preview_offsets(L: Lang, li: int, is_letter: bool, hrow: int, vrow: int):
    """(h, v) of the Shift preview: shift_preview_offsets() in keys_com/render_key.c. A
    letter key whose layout hides the letter Shift preview still previews a Shift legend
    that is not the capital (AZERTY M, ?), at the symbol keys' preview position."""
    v, h = get_setting(L, vrow, li, VAR_SHIFT), get_setting(L, hrow, li, VAR_SHIFT)
    if is_letter and (v == HIDE or h == HIDE):
        v, h = get_setting(L, SET["sym"][0], li, VAR_SHIFT), get_setting(L, SET["sym"][1], li, VAR_SHIFT)
    return h, v


def place_shift_preview(x, y, box, movable, preview, h_pv, v_pv, keep_top):
    """(main x, main y, preview x, preview y): place_shift_preview() in
    keys_com/render_key.c. `box` is the main legend's ink box, `preview` the preview's."""
    ink_max = x + box[1]
    px, py = 28 + h_pv, BASELINE + v_pv
    if px + preview[0] < ink_max + 2:
        px = ink_max + 2 - preview[0]
    px, py = clamp_legend(px, py, *preview, keep_top)
    if px + preview[0] <= ink_max:
        # Both moves are re-clamped: the panel edge takes priority over the stagger.
        if movable:
            x, y = clamp_legend(x, y - 6, *box)
        px, py = clamp_legend(px, py + 4, *preview, keep_top)
    return x, y, px, py


def skip_preview_prefix(cps):
    """A cell that starts with \\x10 (HINT_SMALL) is a half-size preview: when the
    modifier is held the same cell is the legend, so drop the \\x10, a \\x1C (HINT_CUT) and the
    2px nudges right after it. A leading \\x19 (HINT_HELD) goes first. Mirrors
    skip_preview_prefix() in keys_com/render_key.c."""
    if cps and cps[0] == HINT_HELD:
        cps = cps[1:]
    if cps and cps[0] == HINT_TOP:
        cps = cps[1:]
    if not cps or cps[0] != HINT_SMALL:
        return cps
    i = 2 if len(cps) > 1 and cps[1] == HINT_CUT else 1
    while i < len(cps) and cps[i] in (0x0c, 0x08, 0x05, 0x06):
        i += 1
    return cps[i:]


def is_blank(cps) -> bool:
    """A legend that shows nothing: the key types nothing there. ltype_blank() in
    base/legend_typing.h."""
    return bool(cps) and all(c <= 0x20 for c in cps) and 0x20 in cps


def key_is_unused(L: Lang, li: int, row: int, caps: bool = False) -> bool:
    """The layout has no character on this key: key_is_unused() in keys_com/render_key.c.
    One that needs Caps Lock counts only while Caps Lock is on."""
    if not is_blank(L.small(li, row)[1]):
        return False
    if any((cps := L.var(li, row, v)) is not None and not is_blank(cps) for v in (VAR_SHIFT, VAR_CAPS)[:1 + caps]):
        return False
    return all(not cps or is_blank(cps) for cps in (altgr_hint(L, li, row, s) for s in (False, True)))


def render_key(L: Lang, R: Renderer, lang: str, kc: str, shift: bool, caps: bool,
               channels: bool = False, report: dict | None = None,
               size: int = 0, altgr: bool = False) -> Image.Image:
    """Replicate the per-key draw in keymap.c (process_record_user render path).

    channels=True renders each element into its own colour channel - base->green,
    Shift->blue, AltGr->red - so any overlap between them mixes (base+Shift=cyan,
    base+AltGr=yellow, Shift+AltGr=magenta, all three=white) and is easy to spot.

    altgr=True is the view while AltGr is held: what AltGr types at full size, with the
    Shift+AltGr character in the place of the AltGr hint. `report` is not filled in there.
    """
    li = L.langs.index(lang); row = ROW[kc]
    is_letter = kc[:3] == "KC_" and len(kc) == 4 and kc[3] in LETTERS
    is_num = kc in [f"KC_{d}" for d in "1234567890"]
    cat = "letter" if is_letter else ("num" if is_num else "sym")
    vrow, hrow = SET[cat]

    used_lang, base = L.small(li, row)
    ew, eh = OLED_W + 2 * OVERSHOOT, OLED_H + 2 * OVERSHOOT
    img = Image.new('RGB', (ew, eh), (0, 0, 0)) if channels else Image.new('L', (ew, eh), 0)
    px = img.load()
    if base is None:
        return img
    if key_is_unused(L, li, row, caps):
        # render_unused_key(): the en-US legend with every other line dark, in every state.
        # ⚠️ Not mirrored in a right-to-left language: it is what the US key has.
        text = L.small(0, row)[1]
        box = R.bbox(text)
        big = R.relocate(text, size)
        if big is not None:
            text, box = big, R.bbox(big)
        x, y = clamp_legend(28, BASELINE if big is None else GLYPH_SIZE_BASELINE[size], *box)
        lit = (0, 255, 0) if channels else 255
        def plot_us(vx, vy):
            if (vy - y - box[2]) % 2 == 0:
                px[vx + OVERSHOOT, vy + OVERSHOOT] = lit
        R.draw(plot_us, text, x, y)
        if report is not None:
            report.update(oob=dict.fromkeys(('base', 'shift', 'altgr'), 0), overlap=0,
                          overlap_detail={}, box={})
        return img
    rtl = right_to_left(L, li)

    held = altgr_legend(L, li, row, shift) if altgr else None
    if held is not None:
        # a key without an AltGr cell: the character takes the place of the base legend
        no_cell = L.var(li, row, VAR_ALTGR) is None
        v_off, h_off = (get_setting(L, r, li, VAR_SMALL if no_cell else VAR_ALTGR) for r in (vrow, hrow))
        if v_off != HIDE and h_off != HIDE:
            top = keeps_top(held)
            held = unstack_held(list(skip_preview_prefix(held)))
            marks = [c for c in held if c >= 0x20]
            if marks in ([0x093C], [0x09BC]):       # a bare nukta is drawn on the base
                held = list(base) + marks
            held = as_drawn(held, rtl)
            dv, dh = (0 if no_cell else get_setting(L, r, li, VAR_ALTGR) for r in HELD[cat])
            box = R.bbox(held)
            x, y = clamp_legend(28 + h_off + (0 if dh == HIDE else dh),
                                BASELINE + v_off + (0 if dv == HIDE else dv), *box, top)
            def setter(ci):
                def plot(vx, vy):
                    pos = vx + OVERSHOOT, vy + OVERSHOOT
                    px[pos] = tuple(255 if i == ci else v for i, v in enumerate(px[pos])) if channels else 255
                return plot
            R.draw(setter(0), held, x, y)
            # the corner: in the place and at the size of the AltGr hint, as with Shift held
            corner = None if shift or caps else as_drawn(altgr_corner(L, li, row), rtl)
            v_off, h_off = (get_setting(L, r, li, VAR_ALTGR) for r in (vrow, hrow))
            if corner is not None and HIDE not in (h_off, v_off):
                corner, cx, cy, _ = place_altgr_hint(
                    R, corner, get_setting(L, ALTGR_HALF[cat], li, VAR_ALTGR), h_off, v_off)
                R.draw(setter(2), corner, cx, cy)
            return img

    # base / shift selection mirrors translate_keycode for the requested view
    capc = None
    shift_held = shift                  # Caps Lock flips `shift` below
    if caps:
        capc = L.var(used_lang, row, VAR_CAPS)
        if capc is not None and not shift: base = capc
        elif capc is None: shift = not shift
    up = L.var(used_lang, row, VAR_SHIFT) if shift else None
    if up is not None:
        base = up
    # The legend is a Shift (or caps) cell: drop its preview-only \x10 prefix, as
    # skip_preview_prefix() in keys_com/render_key.c does.
    if up is not None or (caps and capc is not None and not shift):
        base = skip_preview_prefix(base)
    base = as_drawn(base, rtl)

    h_small = get_setting(L, hrow, li, VAR_SMALL); v_small = get_setting(L, vrow, li, VAR_SMALL)
    base_x = 28 + h_small; base_v = v_small

    # --- legend size: plan_main_legend() in poly_keymap.c. Above size 0 the base
    # legend is a relocated glyph at the tier's baseline, clamped against its ink box.
    # `big_plan` is bound in the same branch that decides there is one (CodeQL).
    big_plan = None
    big = R.relocate(base, size)
    if big is not None:
        xmn, xmx, ymn, ymx = R.bbox(big)
        big_x, big_y = clamp_legend(base_x, GLYPH_SIZE_BASELINE[size], xmn, xmx, ymn, ymx)
        big_plan = (big_x, big_y)
        base_ink_max = big_x + xmx
    else:
        # The small face keeps the language's origin AND is clamped onto the panel
        # like the bigger tiers (legend_plan_main's small path).
        _bxmn, _bxmx, _bymn, _bymx = R.bbox(base)
        base_x, base_v = clamp_legend(base_x, BASELINE + base_v, _bxmn, _bxmx, _bymn, _bymx)
        base_v -= BASELINE
        base_ink_max = base_x + _bxmx

    shift_letter = None; preview_x = 0; preview_y = BASELINE; shift_top = False
    # AltGr held on a key where it types nothing: the hint shows the Shift+AltGr character,
    # and there is no Shift preview beside it.
    corner = altgr_corner(L, li, row) if altgr and not shift_held and not caps else None
    if not shift and not caps and corner is None:
        h_pv, v_pv = shift_preview_offsets(L, li, is_letter, hrow, vrow)
        if v_pv != HIDE and h_pv != HIDE:
            shift_letter = shift_preview(L, li, row)
            if shift_letter and shift_letter[0] == HINT_HELD:
                shift_letter = None     # held-only: no preview (cell_is_held_only)
            shift_letter = as_drawn(shift_letter, rtl)
            shift_top = keeps_top(shift_letter)
            if shift_letter is not None:
                pmin, pmax, pymn, pymx = R.bbox(shift_letter)
                if big is None:
                    base_x, y, preview_x, preview_y = place_shift_preview(
                        base_x, BASELINE + base_v, (_bxmn, _bxmx, _bymn, _bymx), True,
                        (pmin, pmax, pymn, pymx), h_pv, v_pv, shift_top)
                    base_v = y - BASELINE
                    base_ink_max = base_x + _bxmx
                else:
                    _, _, preview_x, preview_y = place_shift_preview(
                        big_x, big_y, (xmn, xmx, ymn, ymx), False,
                        (pmin, pmax, pymn, pymx), h_pv, v_pv, shift_top)

    # Resolve the AltGr hint before drawing: the two hints are laid out as a pair. It
    # stays while Shift is held or Caps Lock is on, and shows the Shift+AltGr character
    # with Shift.
    alt = None; alt_x = 0; alt_y = BASELINE; alt_dim = False
    alt_top = False; amin = amax = aymn = aymx = 0
    v_off = get_setting(L, vrow, li, VAR_ALTGR); h_off = get_setting(L, hrow, li, VAR_ALTGR)
    if v_off != HIDE and h_off != HIDE:
        alt = L.var(li, row, VAR_ALTGR)
        if corner is not None:
            alt = corner
        else:
            if shift_held:
                alt = altgr_hint(L, li, row, True)
            if alt and alt[0] == HINT_HELD:
                alt = None          # held-only: no hint
        if not alt and not shift_held:
            # No AltGr hint: the Shift+AltGr character, with every other line dark.
            alt = rest_hint(L, li, row)
            alt_dim = alt is not None
        alt = as_drawn(alt, rtl)
        alt_top = keeps_top(alt)    # before the ½ prefix goes in front
        if alt is not None:
            alt, alt_x, alt_y, (amin, amax, aymn, aymx) = place_altgr_hint(
                R, alt, get_setting(L, ALTGR_HALF[cat], li, VAR_ALTGR), h_off, v_off,
                None if big is None else base_ink_max)

    # --- keep the two hints off EACH OTHER ---------------------------------
    # Vertical offsets alone fail on tall scripts (ar-* KC_F), and the free room
    # depends on this key's glyph widths. Pull the Shift LEFT into the gap between
    # base and AltGr, never past the base's 2 px margin and never right.
    if shift_letter is not None and alt is not None:
        sx0, sx1 = preview_x + pmin, preview_x + pmax
        sy0, sy1 = preview_y + pymn, preview_y + pymx
        ax0, ax1 = alt_x + amin, alt_x + amax
        ay0, ay1 = alt_y + aymn, alt_y + aymx
        if sx0 <= ax1 and ax0 <= sx1 and sy0 <= ay1 and ay0 <= sy1:
            want = ax0 - 2 - pmax
            floor = base_ink_max + 2 - pmin
            if want < floor: want = floor
            if want < preview_x: preview_x = want
            # Re-clamp through the shared helper.
            preview_x, preview_y = clamp_legend(preview_x, preview_y, pmin, pmax, pymn, pymx, shift_top)
            # No room on the left: a hint without a cell of its own, whose position nobody
            # can tune, goes to the right of the preview.
            if alt_dim and alt_x + amin < preview_x + pmax + 2:
                alt_x, alt_y = clamp_legend(preview_x + pmax + 2 - amin, alt_y, amin, amax, aymn, aymx, alt_top)
                if alt_x + amin <= preview_x + pmax:    # none on the right either: below it
                    alt_x, alt_y = clamp_legend(alt_x, preview_y + pymx + 2 - aymn, amin, amax, aymn, aymx, alt_top)

    EXP = OVERSHOOT
    # report: per-element pixel sets so callers can flag out-of-bounds (a pixel the
    # firmware would clip at the keycap edge) and overlap (a pixel two elements share).
    rpx = {'base': set(), 'shift': set(), 'altgr': set()} if report is not None else None
    def make_setter(ci, name):    # ci: 0=R (AltGr), 1=G (base), 2=B (Shift)
        def s(vx, vy):
            if channels:
                X, Y = vx + EXP, vy + EXP; c = list(px[X, Y]); c[ci] = 255; px[X, Y] = tuple(c)
            else:
                px[vx + EXP, vy + EXP] = 255
            if rpx is not None: rpx[name].add((vx, vy))
        return s
    sp_base, sp_shift, sp_alt = make_setter(1, 'base'), make_setter(2, 'shift'), make_setter(0, 'altgr')

    if big_plan is not None:
        R.draw(sp_base, big, *big_plan)
    else:
        R.draw(sp_base, base, base_x, BASELINE + base_v)
    if shift_letter is not None:
        R.draw(sp_shift, shift_letter, preview_x, preview_y)
    if alt is not None:
        # kdisp_set_gfx_scanline(): the top line of the ink is lit, every other one is dark
        top_line = alt_y + aymn
        R.draw((lambda x, y: (y - top_line) % 2 or sp_alt(x, y)) if alt_dim else sp_alt, alt, alt_x, alt_y)
    if report is not None:
        def _oob(s): return sum(1 for (vx, vy) in s if vx < 0 or vx >= OLED_W or vy < 0 or vy >= OLED_H)
        report['oob'] = {k: _oob(v) for k, v in rpx.items()}
        b, sh, al = rpx['base'], rpx['shift'], rpx['altgr']
        report['overlap'] = len((b & sh) | (b & al) | (sh & al))
        report['overlap_detail'] = {'base^shift': len(b & sh), 'base^altgr': len(b & al), 'shift^altgr': len(sh & al)}
        # Per-element ink boxes (x0,x1,y0,y1), keyed by the element that drew.
        report['box'] = {k: (min(x for x, _ in v), max(x for x, _ in v),
                             min(y for _, y in v), max(y for _, y in v))
                         for k, v in rpx.items() if v}
    return img


def load_bounds_accept(lang_dir: str) -> dict:
    """lang/bounds_accept.yaml: {lang: {keycode: {base|shift|altgr: px}}} -- clipping
    the maintainer accepted in the keycap tuner, or {} when the file is not there."""
    path = os.path.join(lang_dir, 'bounds_accept.yaml')
    if not os.path.exists(path):
        return {}
    import yaml
    with open(path, encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def warn_key(L: Lang, R: Renderer, lang: str, kc: str, accept: dict | None = None) -> list[str]:
    """Render a key off-screen with a wide margin and report any element that draws
    out of bounds (clipped at the keycap edge) or overlaps another element.

    `accept` is load_bounds_accept(): an element whose clipping is no more than the
    pixels accepted for it is not reported; clipping that grew is."""
    global OVERSHOOT
    save = OVERSHOOT; OVERSHOOT = 60
    try:
        rep: dict = {}
        render_key(L, R, lang, kc, False, False, channels=True, report=rep)
    finally:
        OVERSHOOT = save
    msgs = []
    ok = ((accept or {}).get(lang) or {}).get(kc) or {}
    for el, n in rep['oob'].items():
        if n and n > (ok.get(el) or 0):
            msgs.append(f"OUT-OF-BOUNDS {el} {n}px clipped")
    if rep['overlap']:
        d = ", ".join(f"{k}={v}" for k, v in rep['overlap_detail'].items() if v)
        msgs.append(f"OVERLAP {rep['overlap']}px ({d})")
    return msgs


def oled_to_rgb(img: Image.Image, scale: int) -> Image.Image:
    # img is the expanded (OLED_W+2*OVERSHOOT) x (OLED_H+2*OVERSHOOT) buffer.
    if img.mode == 'RGB':
        # --channels: base=green, Shift=blue, AltGr=red already baked in (overlaps
        # mix). Just tint the unlit overshoot margin gray so the viewport edge shows.
        ew, eh = img.size
        if OVERSHOOT:
            px = img.load()
            for y in range(eh):
                iny = OVERSHOOT <= y < OLED_H + OVERSHOOT
                for x in range(ew):
                    if not (iny and OVERSHOOT <= x < OLED_W + OVERSHOOT) and px[x, y] == (0, 0, 0):
                        px[x, y] = (40, 40, 40)
        return img.resize((ew * scale, eh * scale), Image.NEAREST)
    # Central OLED_W x OLED_H = the viewport. The OVERSHOOT border (clipped on the
    # device) is dark red, with lit pixels YELLOW.
    if OVERSHOOT == 0:
        big = img.resize((OLED_W * scale, OLED_H * scale), Image.NEAREST)
        return Image.merge('RGB', (big, big, big))
    ew, eh = img.size
    src = img.load()
    rgb = Image.new('RGB', (ew, eh)); dst = rgb.load()
    for y in range(eh):
        iny = OVERSHOOT <= y < OLED_H + OVERSHOOT
        for x in range(ew):
            inside = iny and (OVERSHOOT <= x < OLED_W + OVERSHOOT)
            lit = src[x, y] > 0
            if inside:
                dst[x, y] = (255, 255, 255) if lit else (0, 0, 0)
            else:
                dst[x, y] = (255, 255, 0) if lit else (48, 0, 0)
    return rgb.resize((ew * scale, eh * scale), Image.NEAREST)


def main():
    global OVERSHOOT
    ap = argparse.ArgumentParser()
    ap.add_argument('--lang', required=True, help='e.g. ka-GE, ta-IN, vi-VN')
    ap.add_argument('--key', help='single keycode, e.g. KC_Q (default: contact sheet of all keys)')
    ap.add_argument('--shift', action='store_true', help='render the shifted view')
    ap.add_argument('--caps', action='store_true', help='render with caps lock')
    ap.add_argument('--altgr', action='store_true', help='render the view while AltGr is held')
    ap.add_argument('--qmk', default=os.path.join(HOME, 'qmk_firmware'))
    ap.add_argument('--cell-scale', type=int, default=3)
    ap.add_argument('--overshoot', type=int, default=OVERSHOOT,
                    help='px of out-of-viewport render to keep & flag (red margin, yellow pixels); 0 = hardware-exact')
    ap.add_argument('--channels', action='store_true',
                    help='overlap-detect: base=green, Shift=blue, AltGr=red; overlaps mix (cyan/yellow/magenta/white)')
    ap.add_argument('--out', default=None)
    ap.add_argument('--check-bounds', action='store_true',
                    help='audit out-of-bounds + element overlap (this lang, or ALL langs with --lang ALL); no image')
    ap.add_argument('--no-accept', action='store_true',
                    help='with --check-bounds: also report clipping accepted in lang/bounds_accept.yaml')
    a = ap.parse_args()
    OVERSHOOT = a.overshoot

    pk = os.path.join(a.qmk, 'keyboards', 'polykybd')
    named = load_named_glyphs(os.path.join(pk, 'lang', 'named_glyphs.h'))
    L = Lang(os.path.join(pk, 'lang'), named)
    if a.lang != 'ALL' and a.lang not in L.langs: sys.exit(f"unknown lang {a.lang}; have {L.langs}")
    R = load_renderer(font_dir(pk))
    s = a.cell_scale

    if a.check_bounds:
        langs = L.langs if a.lang == 'ALL' else [a.lang]
        accept = {} if a.no_accept else load_bounds_accept(os.path.join(pk, 'lang'))
        total = 0
        for lang in langs:
            hits = []
            for kc in ROW:
                w = warn_key(L, R, lang, kc, accept)
                if w: hits.append(f"  {kc.replace('KC_',''):6s} {'; '.join(w)}")
            if hits:
                print(f"{lang}:"); print("\n".join(hits)); total += len(hits)
        print(f"\n{total} key(s) with out-of-bounds/overlap across {len(langs)} lang(s)")
        return

    if a.key:
        w = warn_key(L, R, a.lang, a.key.upper())
        for m in w: print(f"  ⚠ {a.lang} {a.key.upper()}: {m}", file=sys.stderr)
        img = oled_to_rgb(render_key(L, R, a.lang, a.key.upper(), a.shift, a.caps, a.channels, altgr=a.altgr), s)
        out = a.out or os.path.join(HERE, 'out', f'oled_{a.lang}_{a.key}.png')
        os.makedirs(os.path.dirname(out), exist_ok=True); img.save(out)
        print("wrote", out); return

    # contact sheet
    try: font = ImageFont.truetype("DejaVuSans.ttf", 10)
    except Exception: font = ImageFont.load_default()
    ew, eh = OLED_W + 2 * OVERSHOOT, OLED_H + 2 * OVERSHOOT
    cw, ch = ew * s, eh * s
    pad, lab = 6, 12
    cols = max(len(r) for r in SHEET); rows = len(SHEET)
    W = cols * (cw + pad) + pad; H = rows * (ch + lab + pad) + pad + 18
    sheet = Image.new('RGB', (W, H), (32, 32, 32)); d = ImageDraw.Draw(sheet)
    title = f"{a.lang}{'  [shift]' if a.shift else ''}{'  [caps]' if a.caps else ''}{'  [AltGr]' if a.altgr else ''}"
    if a.channels: title += "   channels: base=green Shift=blue AltGr=red (overlap=mix)"
    d.text((pad, 4), title, font=font, fill=(255, 255, 0))
    for ri, krow in enumerate(SHEET):
        for ci, kc in enumerate(krow):
            x = pad + ci * (cw + pad); y = 18 + pad + ri * (ch + lab + pad)
            d.text((x, y), kc.replace("KC_", ""), font=font, fill=(180, 180, 180))
            cell = oled_to_rgb(render_key(L, R, a.lang, kc, a.shift, a.caps, a.channels, altgr=a.altgr), s)
            sheet.paste(cell, (x, y + lab))
            # outline the REAL 72x40 viewport
            vx0 = x + OVERSHOOT * s; vy0 = y + lab + OVERSHOOT * s
            d.rectangle([vx0, vy0, vx0 + OLED_W * s - 1, vy0 + OLED_H * s - 1], outline=(70, 70, 70))
    out = a.out or os.path.join(HERE, 'out', f'oled_{a.lang}.png')
    os.makedirs(os.path.dirname(out), exist_ok=True); sheet.save(out)
    print("wrote", out)


if __name__ == '__main__':
    main()
