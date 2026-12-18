#!/usr/bin/env python3
"""Apply a keycap-tuner export back into the firmware's language tables.

Reads the "Export changes" text the keycap tuner produces (one `=== code ===`
block per layout) and writes the changed key_lut cells and category-offset cells
into qmk_firmware/keyboards/polykybd/lang/lut/key_lut/NNN-<code>.yaml. It edits
through the firmware's own lang/scripts/lut_edit.py, so the files keep the format
that script and lang/lang_table.py expect.

    python apply_tuner.py changes.txt
    pbpaste | python apply_tuner.py -                       # from the clipboard
    python apply_tuner.py changes.txt --qmk /path/to/qmk_firmware
    python apply_tuner.py changes.txt --dry-run             # just print the edits

Export format (exactly what the tuner's Export box emits):

    === ps-AF ===
    KC_Q base: U"\\f\\f" ARABIC_DAD       # set key_lut cell (var base/shift/altgr)
    KC_D altgr: <drop / empty>            # clear that cell
    KC_W caps: DEVANAGARI_0948            # the Caps Lock cell (the tuner's ◌ switch)
    [offset] letter shift H = 44          # set a category-offset cell
    [offset] sym held V = -4              # {sym.heldvoffset}: nudge the AltGr-HELD glyph
    [altgrhalf] letter = 1                # {letter.altgrhalf}: half-size AltGr hint

After applying, regenerate and rebuild:
    cd <qmk>/keyboards/polykybd && bash dev/scripts/run_cog.sh
    (then build / flash as usual)
"""
import sys, os, re, argparse


# --- keycode -> key_lut row name (lang/lut/key_lut/_rows.yaml) ---------------
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
ROW = {f"KC_{c}": f"KC_{c}" for c in LETTERS}
ROW.update({f"KC_{i}": f"KC_{i}" for i in range(10)})
ROW.update({k: k for k in ("KC_MINUS", "KC_EQUAL", "KC_LBRC", "KC_RBRC",
                           "KC_BACKSLASH", "KC_NONUS_HASH", "KC_SEMICOLON",
                           "KC_QUOTE", "KC_GRAVE", "KC_COMMA", "KC_DOT",
                           "KC_SLASH", "KC_NONUS_BACKSLASH")})
SET = {c: (f"{{{c}.voffset}}", f"{{{c}.hoffset}}") for c in ("letter", "num", "sym")}
# {letter|num|sym.heldhoffset|heldvoffset} -- the DELTA from the AltGr hint's
# position used when AltGr is HELD. Its own rows rather than a fourth sub-column,
# because the four are lower/upper/caps/ALT Gr and none of them means "held";
# the value is read from the VAR_ALTGR sub-column of these rows.
HELD = {c: (f"{{{c}.heldvoffset}}", f"{{{c}.heldhoffset}}") for c in ("letter", "num", "sym")}
# {letter|num|sym.altgrhalf}, read from the VAR_ALTGR sub-column. Same category split
# as SET above, so a layout can halve its letters and leave its digits alone.
ALTGR_HALF = {c: f"{{{c}.altgrhalf}}" for c in ("letter", "num", "sym")}
VAR = {"base": 0, "small": 0, "shift": 1, "caps": 2, "altgr": 3}
HIDE = -128


def held_first(cell):
    """Move a \\x19 (HINT_HELD) in the cell's leading U"..." literal to the front.

    The firmware reads the marker only as the FIRST codepoint (render_key.c
    cell_is_held_only). A tuner generated before the marker existed treats it as
    part of the glyph and writes its nudges in front of it, which would silently
    turn a held-only cell back into a resting preview."""
    m = re.match(r'^U"((?:\\[^"]|[^"\\])*)"', cell)
    if not m or "\\x19" not in m.group(1) or m.group(1).startswith("\\x19"):
        return cell
    body = m.group(1).replace("\\x19", "", 1)
    return 'U"\\x19' + body + '"' + cell[m.end():]


def parse_export(text):
    """text -> { lang_code: [ (row name, sub-column, value), ... ] }.

    value is the cell text, an int (offset), or None to clear a cell. The
    sub-column is 0 base, 1 shift, 2 caps, 3 altgr.
    """
    edits = {}
    lang = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r'^===\s*(\S+)\s*===$', line)
        if m:
            lang = m.group(1); edits.setdefault(lang, []); continue
        mh = re.match(r'^\[altgrhalf\]\s+(letter|num|sym)\s*=\s*([01])$', line)
        if mh:
            if lang is None: sys.exit("altgrhalf line before any === code === header")
            # 1 -> the flag; 0 -> CLEAR the cell rather than write a literal 0, so an
            # opted-out layout looks the same as one that never opted in (cog emits 0
            # for an empty cell either way, and a blank column reads as "not set").
            cat, v = mh.group(1), int(mh.group(2))
            edits[lang].append((ALTGR_HALF[cat], VAR["altgr"], 1 if v else None))
            continue
        mo = re.match(r'^\[offset\]\s+(letter|num|sym)\s+(small|shift|altgr|held)\s+([HV])\s*=\s*(-?\d+)$', line)
        if mo:
            if lang is None: sys.exit("offset line before any === code === header")
            cat, var, ax, val = mo.group(1), mo.group(2), mo.group(3), int(mo.group(4))
            # `held` is the odd one out: its own PAIR OF ROWS, always the VAR_ALTGR
            # sub-column -- the other three select a sub-column of one shared row.
            vrow, hrow = (HELD if var == "held" else SET)[cat]
            row = hrow if ax == "H" else vrow
            col = VAR["altgr"] if var == "held" else VAR[var]
            edits[lang].append((row, col, "HIDE" if val == HIDE else val))
            continue
        mk = re.match(r'^(KC_\w+)\s+(base|shift|caps|altgr):\s*(.*)$', line)
        if mk:
            if lang is None: sys.exit("key line before any === code === header")
            kc, el, val = mk.group(1), mk.group(2), mk.group(3).strip()
            if kc not in ROW: sys.exit(f"unknown keycode {kc}")
            cell = None if val.startswith("<drop") or val in ("", "<empty>") else val
            if cell is not None:
                cell = held_first(cell)
            edits[lang].append((ROW[kc], VAR[el], cell))
            continue
        sys.exit(f"unparseable export line: {raw!r}")
    return edits


def _load_lut_edit(qmk):
    """The firmware checkout's lang/scripts/lut_edit.py, as a module."""
    path = os.path.join(qmk, 'keyboards', 'polykybd', 'lang', 'scripts', 'lut_edit.py')
    if not os.path.exists(path):
        sys.exit(f"{path} not found: use --qmk, or update the firmware checkout "
                 f"(the language tables moved from lang_lut.xlsx to lang/lut/)")
    import importlib.util
    spec = importlib.util.spec_from_file_location('lut_edit', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('export', help="the tuner's exported text, or - for stdin")
    _here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument('--qmk', default=os.path.join(os.path.dirname(os.path.dirname(_here)), 'qmk_firmware'))
    ap.add_argument('--dry-run', action='store_true', help='print the resolved edits, write nothing')
    a = ap.parse_args()

    text = sys.stdin.read() if a.export == '-' else open(a.export, encoding='utf-8').read()
    edits = parse_export(text)
    if not edits or not any(edits.values()):
        print("no edits in export — nothing to do"); return

    le = _load_lut_edit(a.qmk)
    names, layouts = le._key_lut()
    codes = [(cells.get('header') or [None])[0] for _p, cells in layouts]
    known = set(n for n in names if n is not None)

    total = 0
    for lang, items in edits.items():
        if not items:
            continue
        if lang not in codes:
            sys.exit(f"layout {lang!r} is not in lang/lut/ (have {len(codes)} layouts)")
        cells = layouts[codes.index(lang)][1]
        for row, var, val in items:
            if row not in known:
                sys.exit(f"row {row!r} is not in lang/lut/key_lut/_rows.yaml")
            quad = list(cells.get(row) or [None] * 4)
            quad[var] = val
            if any(v is not None for v in quad):
                cells[row] = quad
            else:
                cells.pop(row, None)
            total += 1
            shown = "<clear>" if val is None else str(val)
            print(f"  {lang:8s} {row}[{var}]  {shown}")
    print(f"{total} cell edit(s) across {sum(1 for v in edits.values() if v)} layout(s)")

    if a.dry_run:
        print("(dry run — nothing written)"); return

    le._save_key_lut(names, layouts)
    print(f"wrote {le.LUT}/key_lut/")
    print("next:  cd %s/keyboards/polykybd && bash dev/scripts/run_cog.sh" % a.qmk)


if __name__ == '__main__':
    main()
