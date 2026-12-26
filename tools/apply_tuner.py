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
    [altgrhalf] letter = 1                # {letter.altgrhalf}: AltGr hint, 1 small font, 2 half
    [os linux] KC_M altgr: TIBETAN_0F85   # the AltGr legend on Linux (os_legends.yaml)
    [os macos] KC_T altgr: <drop / empty> # no AltGr legend on macOS
    [os linux] KC_A shift: U"\\f" NAME     # a cell moved in the tuner's Linux view
    [accept] KC_J shift = 5               # 5 clipped px accepted (0 removes it)

The `[os ...]` lines come from the Linux and macOS views of the tuner: the AltGr /
Shift+AltGr choice, and any cell moved or changed there. They set that cell (base,
shift, caps or altgr) of the key in lang/os_legends.yaml, which is the legend the
firmware draws on that OS; an empty value there clears the cell.

The `[accept]` lines come from the tuner's "accept clip" box. They are written to
lang/bounds_accept.yaml, which the tuner and `oled_preview.py --check-bounds` read:
an element is not flagged again for clipping up to the accepted number of pixels.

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
                           "KC_BACKSLASH", "KC_SEMICOLON",
                           "KC_QUOTE", "KC_GRAVE", "KC_COMMA", "KC_DOT",
                           "KC_SLASH", "KC_NONUS_BACKSLASH")})
ROW["KC_NONUS_HASH"] = "KC_BACKSLASH"      # the same key to the computer: legend_row()
SET = {c: (f"{{{c}.voffset}}", f"{{{c}.hoffset}}") for c in ("letter", "num", "sym")}
# {letter|num|sym.heldhoffset|heldvoffset} -- the DELTA from the AltGr hint's
# position used when AltGr is HELD, read from the VAR_ALTGR sub-column.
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
        if not line or line.startswith("#"):   # "#": Export's note about missing glyphs
            continue
        m = re.match(r'^===\s*(\S+)\s*===$', line)
        if m:
            lang = m.group(1); edits.setdefault(lang, []); continue
        mh = re.match(r'^\[altgrhalf\]\s+(letter|num|sym)\s*=\s*([012])$', line)
        if mh:
            if lang is None: sys.exit("altgrhalf line before any === code === header")
            # 1 small font, 2 half -> the value; 0 -> CLEAR the cell rather than write a literal 0, so an
            # opted-out layout looks the same as one that never opted in (cog emits 0
            # for an empty cell either way, and a blank column reads as "not set").
            cat, v = mh.group(1), int(mh.group(2))
            edits[lang].append((ALTGR_HALF[cat], VAR["altgr"], v or None))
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
        if OS_LINE.match(line) or ACCEPT_LINE.match(line):
            if lang is None: sys.exit("os/accept line before any === code === header")
            continue                      # parse_os_export / parse_accept_export read these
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


ACCEPT_LINE = re.compile(r'^\[accept\]\s+(KC_\w+)\s+(base|shift|altgr)\s*=\s*(\d+)$')
ACCEPT_HEADER = """\
# Clipping the maintainer accepted in the keycap tuner ("accept clip"): language >
# keycode > base | shift | altgr > the clipped pixels accepted. The tuner and
# PolyKybdHost/tools/oled_preview.py --check-bounds do not flag an element whose
# clipping is no more than this; clipping that grew is flagged again. The firmware
# does not read this file. Written by PolyKybdHost/tools/apply_tuner.py.
"""


def parse_accept_export(text):
    """text -> [(lang, keycode, element, px)] for the `[accept]` lines; px 0 removes."""
    out, lang = [], None
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r'^===\s*(\S+)\s*===$', line)
        if m:
            lang = m.group(1); continue
        m = ACCEPT_LINE.match(line)
        if m:
            if m.group(1) not in ROW: sys.exit(f"unknown keycode {m.group(1)}")
            out.append((lang, m.group(1), m.group(2), int(m.group(3))))
    return out


def apply_accept(data, edits):
    """bounds_accept dict with the edits applied; empty keys and layouts go away."""
    for lang, kc, el, px in edits:
        keys = data.setdefault(lang, {})
        cells = keys.setdefault(kc, {})
        if px:
            cells[el] = px
        else:
            cells.pop(el, None)
        if not cells:
            keys.pop(kc, None)
        if not keys:
            data.pop(lang, None)
    return data


def dump_accept(data):
    lines = [ACCEPT_HEADER.rstrip("\n")]
    for lang in sorted(data):
        lines += ["", f"{lang}:"]
        for kc, cells in data[lang].items():
            lines.append(f"  {kc}: {{" + ", ".join(f"{el}: {px}" for el, px in cells.items()) + "}")
    return "\n".join(lines) + "\n"


OS_LINE = re.compile(r'^\[os\s+(linux|macos)\]\s+(KC_\w+)\s+(base|shift|caps|altgr):\s*(.*)$')


def parse_os_export(text):
    """text -> [(lang, os, keycode, cell, value)] for the `[os ...]` lines. cell is
    base, shift, caps or altgr; value is the cell text, or "" to clear the cell on
    that OS."""
    out, lang = [], None
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r'^===\s*(\S+)\s*===$', line)
        if m:
            lang = m.group(1); continue
        m = OS_LINE.match(line)
        if m:
            kc, field, val = m.group(2), m.group(3), m.group(4).strip()
            if kc not in ROW: sys.exit(f"unknown keycode {kc}")
            val = "" if val.startswith("<drop") or val == "<empty>" else held_first(val)
            out.append((lang, m.group(1), kc, field, val))
    return out


def yq(v):
    """A value for os_legends.yaml's one-line entries. Cells with " or \\ (a U"..."
    literal) go in single quotes, where YAML reads both as written."""
    v = str(v)
    if '"' in v or "\\" in v:
        return "'" + v.replace("'", "''") + "'"
    return '"' + v + '"'


def set_os_altgr(text, lang, os_name, kc, value):
    return set_os_cell(text, lang, os_name, kc, "altgr", value)


def set_os_cell(text, lang, os_name, kc, field, value):
    """os_legends.yaml text with `lang > os_name > kc > field` set to value. Edits the
    lines in place, so the comments stay. A missing layout, OS block or key line is
    added at the end of its parent block."""
    import yaml
    lines = text.split("\n")

    def block_end(start, indent):
        """index after the last line of the block that starts at `start`."""
        end = start + 1
        for i in range(start + 1, len(lines)):
            ln = lines[i]
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            if len(ln) - len(ln.lstrip()) <= indent:
                break
            end = i + 1
        return end

    entry = lambda fields: "    %s: {%s}" % (kc, ", ".join(f"{k}: {yq(v)}" for k, v in fields.items()))
    li = next((i for i, ln in enumerate(lines) if ln.rstrip() == f"{lang}:"), None)
    if li is None:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += ["", f"{lang}:", f"  {os_name}:", entry({field: value}), ""]
        return "\n".join(lines)
    lend = block_end(li, 0)
    oi = next((i for i in range(li + 1, lend) if lines[i].rstrip() == f"  {os_name}:"), None)
    if oi is None:
        lines[lend:lend] = [f"  {os_name}:", entry({field: value})]
        return "\n".join(lines)
    oend = block_end(oi, 2)
    rx = re.compile(r"^    %s:\s*(\{.*\})\s*(#.*)?$" % re.escape(kc))
    ki = next((i for i in range(oi + 1, oend) if rx.match(lines[i])), None)
    if ki is None:
        lines.insert(oend, entry({field: value}))
        return "\n".join(lines)
    m = rx.match(lines[ki])
    fields = yaml.safe_load(m.group(1)) or {}
    fields[field] = value
    lines[ki] = entry(fields) + (f"  {m.group(2)}" if m.group(2) else "")
    return "\n".join(lines)


def write_replace(path, text):
    """Write `text` to a temporary file beside `path`, then rename it over `path`, so
    an interrupted write leaves the old file and not a half-written one."""
    tmp = path + ".tmp"
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text)
    os.replace(tmp, path)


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

    if a.export == '-':
        text = sys.stdin.read()
    else:
        with open(a.export, encoding='utf-8') as f:
            text = f.read()
    edits = parse_export(text)
    os_edits = parse_os_export(text)
    acc_edits = parse_accept_export(text)
    has_lut = bool(edits) and any(edits.values())
    if not has_lut and not os_edits and not acc_edits:
        print("no edits in export — nothing to do"); return

    # Everything is checked and built in memory first; the files are written only at
    # the end, so an export with one bad line changes nothing.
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
    if has_lut:
        print(f"{total} cell edit(s) across {sum(1 for v in edits.values() if v)} layout(s)")

    legends_path = os.path.join(a.qmk, 'keyboards', 'polykybd', 'lang', 'os_legends.yaml')
    legends = None
    if os_edits:
        with open(legends_path, encoding='utf-8') as f:
            legends = f.read()
        for lang, os_name, kc, field, val in os_edits:
            if lang not in codes:
                sys.exit(f"layout {lang!r} is not in lang/lut/ (have {len(codes)} layouts)")
            legends = set_os_cell(legends, lang, os_name, kc, field, val)
            print(f"  {lang:8s} {os_name} {kc}.{field}  {val or '<clear>'}")

    accept_path = os.path.join(a.qmk, 'keyboards', 'polykybd', 'lang', 'bounds_accept.yaml')
    accept = None
    if acc_edits:
        import yaml
        accept = {}
        if os.path.exists(accept_path):
            with open(accept_path, encoding='utf-8') as f:
                accept = yaml.safe_load(f) or {}
        for lang, kc, el, px in acc_edits:
            if lang not in codes:
                sys.exit(f"layout {lang!r} is not in lang/lut/ (have {len(codes)} layouts)")
            print(f"  {lang:8s} accept {kc}.{el}  {px or '<remove>'}")
        accept = apply_accept(accept, acc_edits)

    if a.dry_run:
        print("(dry run — nothing written)"); return

    if has_lut:
        le._save_key_lut(names, layouts)
        print(f"wrote {le.LUT}/key_lut/")
    if legends is not None:
        write_replace(legends_path, legends)
        print(f"wrote {legends_path}")
    if accept is not None:
        write_replace(accept_path, dump_accept(accept))
        print(f"wrote {accept_path}")
    print("next:  cd %s/keyboards/polykybd && bash dev/scripts/run_cog.sh" % a.qmk)


if __name__ == '__main__':
    main()
