#!/usr/bin/env python3
"""Generate a self-contained HTML keycap tuner for PolyKybd language layouts.

    .venv/bin/python gen_keycap_tuner.py --lang ps-AF            # one layout
    .venv/bin/python gen_keycap_tuner.py --lang te-IN --out /tmp/te.html
    .venv/bin/python gen_keycap_tuner.py --all                   # every layout, one file
    .venv/bin/python gen_keycap_tuner.py --all --out /tmp/all.html

The tuner is a single offline HTML file (open it in a browser) that renders the
per-keycap OLED preview *exactly* like the firmware and lets you nudge each glyph
(base / Shift / AltGr) and the whole-layout offsets, then export the changes.

With --all every layout is baked into the same file behind a dropdown. The glyph
bitmaps are stored once in a *shared pool* keyed by codepoint (Latin layouts reuse
the same a/b/c bitmaps), so the file stays a few MB even with every script. Edits
are kept per-layout while you switch; Export emits one `=== code ===` block per
edited layout, which apply_tuner.py writes straight back into lang/lut/.

A combining mark can be drawn on the dotted circle ◌ (a `*_DC_*` named glyph) or
bare (its own codepoint). A cell holding either form gets a ◌ switch, and the
offsets panel switches every such cell of the layout at once.

It reuses oled_preview.py for the layout/glyph/offset data, so the JS render mirror
in keycap_tuner_template.html MUST be kept in sync with oled_preview.render_key /
Renderer.bounds / Renderer.draw (which themselves mirror the firmware — see
KEYCAP_TUNER.md). Verify with the headless diff documented there after any change.
"""
import sys, json, os, re, argparse, unicodedata
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))          # the host package, for lang_regions
import oled_preview as op
# The layout bar groups by the SAME regions the keyboard's language menu uses. Read
# from the host's table rather than re-typed here -- a second copy is a second thing
# to keep in step, and this one already says "keep in sync with REGION_LANGS".
from polyhost.services.lang_regions import (          # noqa: E402
    LANG_REGION, LANG_REGION_ORDER, LANG_REGION_OVERRIDE, LAYOUT_VARIANTS)
from gfx_font import font_dir  # noqa: E402


def region_of(code: str) -> str:
    """`xx-YY` -> its display region. Mirrors host.py's language-submenu lookup:
    the per-language override first (Hawaiian is Polynesian, not Americas), then the
    country code."""
    flat = code.replace("-", "")
    return LANG_REGION_OVERRIDE.get(flat, LANG_REGION.get(code[-2:].upper(), "Other"))

# cursor / positioning control codes, plus 0x10 HINT_SMALL and 0x1C HINT_CUT (the tuner's
# per-cell size: 0x10 = small font, 0x10 0x1C = ½ of the original, 0x17 = original
# although the category has a smaller size)
# and 0x19 HINT_HELD (its "held only" toggle), 0x1A HINT_TOP (its "top" toggle),
# 0x1B HINT_3Q (its "¾" toggle)
CTRL = {0x05, 0x06, 0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x10, 0x17, 0x18, 0x19, 0x1a, 0x1b, 0x1c}


def reverse_named(named: dict) -> dict:
    """codepoint -> a readable named-glyph token (for a friendlier export)."""
    cp2name = {}
    for nm, cps in named.items():
        if len(cps) == 1 and cps[0] not in cp2name:
            cp2name[cps[0]] = nm
    return cp2name


def make_tok_for(cp2name: dict):
    def tok_for(g):
        if not g:
            return ""
        if len(g) == 1 and g[0] in cp2name:
            return cp2name[g[0]]
        return "".join(chr(c) if 0x20 <= c < 0x7f and chr(c) not in '"\\' else f"\\x{c:x}" for c in g)
    return tok_for


def split_cps(cps, tok_for):
    """Split resolved codepoints into leading positioning escapes + the glyph(s)."""
    if not cps:
        return None
    esc, i = [], 0
    while i < len(cps) and cps[i] in CTRL:
        esc.append(cps[i]); i += 1
    el = {"esc": esc, "glyph": cps[i:], "tok": tok_for(cps[i:]), "fb": False, "sup": False}
    # A stacked AltGr legend as the tuner writes it: glyph(s), \x18, controls, glyph(s).
    # The parts go to the template, which checks the controls against the cell's
    # nudges and the stack gap (glyphsOf) before it treats the cell as a stack.
    g = el["glyph"]
    if 0x18 in g:
        k = g.index(0x18)
        j = k + 1
        while j < len(g) and g[j] in CTRL:
            j += 1
        a, post, b = g[:k], g[k + 1:j], g[j:]
        if a and b and not any(c in CTRL for c in a + b):
            el["stk"] = {"a": a, "post": post, "s": b, "ta": tok_for(a), "ts": tok_for(b)}
    return el


# KC_NONUS_HASH shows the legends of KC_BACKSLASH: one tile for both.
SHEET = [[kc for kc in row if kc != "KC_NONUS_HASH"] for row in op.SHEET]
DC_NAME = re.compile(r"_DC_([0-9A-F]{4,5})$")


def dotted_circle_pairs(named: dict, R: "op.Renderer") -> dict:
    """{codepoint: other codepoint} for every combining mark the fonts can draw both
    ways: on the dotted circle (a ``*_DC_<hex>`` named glyph, fontconvert -C) and bare
    (the mark's own codepoint in the script's block font). Both directions are keys,
    so a cell holding either form can be switched to the other in the tuner."""
    pairs = {}
    for name, cps in named.items():
        m = DC_NAME.search(name)
        if not m or len(cps) != 1:
            continue
        dc, bare = cps[0], int(m.group(1), 16)
        f = R._font(bare)
        if f is None or R._font(dc) is None:
            continue
        g = f.glyphs[bare - f.first]
        if g['width'] == 0 or g['height'] == 0:
            continue
        pairs[dc], pairs[bare] = bare, dc
    return pairs


def add_circle_alt(el, pairs: dict, tok_for, dc_cps: set) -> None:
    """Give a one-glyph cell its other form (with or without the dotted circle)."""
    if not el or len(el["glyph"]) != 1 or el["glyph"][0] not in pairs:
        return
    other = pairs[el["glyph"][0]]
    el["alt"] = {"glyph": [other], "tok": tok_for([other])}
    el["circ"] = el["glyph"][0] in dc_cps


def extract_lang(L: "op.Lang", li: int, tok_for, pairs: dict | None = None,
                 dc_cps: set | None = None) -> tuple:
    """Per-key base/Shift/AltGr tokens + category offsets for one language index.

    Returns (keys, offsets, used) where `used` is the set of glyph codepoints the
    caller folds into the shared pool.
    """
    keys, used = {}, set()
    for rowk in SHEET:
        for kc in rowk:
            if kc not in op.ROW:
                continue
            row = op.ROW[kc]; e = {}
            used_lang, base_cps = L.small(li, row)              # base: en-US fallback (like the firmware)
            e["base"] = split_cps(base_cps, tok_for)
            if e["base"] and used_lang != li:
                e["base"]["fb"] = True
            scps = L.var(li, row, op.VAR_SHIFT)                 # shift: fallback only if no own shift+base
            if scps is None and L.cell(li, row, op.VAR_SMALL) is None:
                scps = L.var(0, row, op.VAR_SHIFT)
            e["shift"] = split_cps(scps, tok_for)
            # The firmware drops a PREVIEW that only repeats the base letter in the
            # other case (shift_preview_redundant); the tuner must not show one
            # either. Takes the RAW cells.
            #
            # ⚠️ Flagged, NOT dropped: the cell is also the Shift-held legend. The
            # template hides it at rest only.
            rule = op.shift_preview_rule(L)
            if e["shift"] and rule and rule(*op.shift_preview_cells(L, li, row)):
                e["shift"]["sup"] = True
            e["altgr"] = split_cps(L.var(li, row, op.VAR_ALTGR), tok_for)   # altgr: no fallback
            # caps: not drawn by the tuner. Sent so the ◌ switch can change it together
            # with the base or Shift cell it copies (Caps Lock shows that cell).
            if pairs:
                caps = split_cps(L.var(li, row, op.VAR_CAPS), tok_for)
                add_circle_alt(caps, pairs, tok_for, dc_cps)
                if caps and caps.get("alt"):
                    e["caps"] = caps
            keys[kc] = e
            for el in e.values():
                if el:
                    if pairs:
                        add_circle_alt(el, pairs, tok_for, dc_cps)
                    used.update(c for c in el["glyph"] if c >= 0x20)
                    if el.get("alt"):
                        used.update(el["alt"]["glyph"])

    def off(cat, var):
        vrow, hrow = op.SET[cat]
        return {"H": op.get_setting(L, hrow, li, var), "V": op.get_setting(L, vrow, li, var)}

    def held(cat):
        """{<cat>.heldhoffset|heldvoffset} -- its own PAIR of rows, always VAR_ALTGR."""
        vrow, hrow = op.HELD[cat]
        return {"H": op.get_setting(L, hrow, li, op.VAR_ALTGR),
                "V": op.get_setting(L, vrow, li, op.VAR_ALTGR)}

    offsets = {c: dict({v: off(c, getattr(op, f"VAR_{v.upper()}"))
                        for v in ["small", "shift", "altgr"]}, held=held(c))
               for c in ["letter", "num", "sym"]}
    return keys, offsets, used


OS_VIEWS = ("linux", "macos")
CELLS = op.OS_CELLS
load_os_legends = op.load_os_legends


def os_keys(L: "op.Lang", li: int, code: str, legends: dict, tok_for,
            pairs: dict | None, dc_cps: set | None, windows: dict | None = None) -> dict:
    """{os: {keycode: {base, shift, altgr}}} for the keys an OS block in
    os_legends.yaml changes, drawn the way the firmware draws them on that OS:
    the entry replaces single cells of the layout's column, and a key whose base
    ends up empty takes base and Shift from en-US on that OS (lang_cell,
    translate_keycode). `windows` is the keys of extract_lang(): a preview that
    differs from it is the OS's own too."""
    def with_entry(lang, row, entry):
        raw = {c: L.cell(lang, row, v) for c, v in CELLS.items()}
        raw.update({c: v if v != "" else None for c, v in entry.items() if c in raw})
        return raw

    out = {}
    for os_name in OS_VIEWS:
        block = (legends.get(code) or {}).get(os_name) or {}
        first = (legends.get(L.langs[0]) or {}).get(os_name) or {}
        keys = {}
        for kc in [*block, *(k for k in first if k not in block)]:
            entry, us_entry = block.get(kc, {}), first.get(kc) or {}
            if kc not in op.ROW or not isinstance(entry, dict):
                continue
            row = op.ROW[kc]
            raw = with_entry(li, row, entry)
            base = L.resolve(raw["base"])
            if base is not None and kc not in block:
                continue              # the layout has the key: nothing from en-US
            if base is None:          # base and Shift come from en-US
                us = with_entry(0, row, us_entry)
                # ...but the AltGr legend is the key's own (translate_keycode_only_altgr).
                e = {"base": split_cps(L.resolve(us["base"]), tok_for),
                     "shift": split_cps(L.resolve(us["shift"]), tok_for),
                     "altgr": split_cps(L.resolve(raw["altgr"]), tok_for)}
                if e["base"]:
                    e["base"]["fb"] = True
                e["ov"] = [c for c in CELLS if kc in block or c != "altgr"]   # the whole key is the OS's
            else:
                e = {"base": split_cps(base, tok_for),
                     "shift": split_cps(L.resolve(raw["shift"]), tok_for),
                     "altgr": split_cps(L.resolve(raw["altgr"]), tok_for)}
                e["ov"] = [c for c in entry if c in CELLS]   # the cells the entry sets
            # The preview the firmware drops at rest, as in extract_lang().
            L.set_os(os_name)
            if e["shift"] and op.shift_preview(L, li, row) is None:
                e["shift"]["sup"] = True
            L.set_os(None)
            for k, el in e.items():
                if k != "ov" and el and pairs:
                    add_circle_alt(el, pairs, tok_for, dc_cps)
            # On Windows the preview is hidden, or comes from en-US: not so on this OS.
            if windows and "shift" not in e["ov"] and e["shift"] != (windows.get(kc) or {}).get("shift"):
                e["ov"].append("shift")
            keys[kc] = e
        if keys:
            out[os_name] = keys
    return out


LEVEL_OS = ("windows",) + OS_VIEWS


def load_altgr_levels(lang_dir: str) -> dict:
    """lang/altgr_levels.yaml: {lang: {os: {keycode: {altgr, shift_altgr}}}} -- what
    AltGr and Shift+AltGr type on each key per OS, or {} when the firmware checkout
    has none (written by lang/scripts/gen_altgr_levels.py)."""
    import yaml
    path = os.path.join(lang_dir, "altgr_levels.yaml")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def with_typed(levels: dict, typed: dict) -> dict:
    """altgr_levels.yaml with the characters replaced by those of the reference layouts,
    where a layout has one: that file lists only keys whose two characters differ, so a key
    with an AltGr character alone would have no choice in the tuner."""
    out = {code: dict(oses or {}) for code, oses in levels.items()}
    for code, oses in typed.items():
        for os_name, keys in oses.items():
            old = out.setdefault(code, {}).get(os_name) or {}
            out[code][os_name] = {**{k: v for k, v in old.items() if not k.startswith("KC_")},
                                  **{kc: {"altgr": a, "shift_altgr": s} for kc, (a, s) in keys.items()}}
    return out


def add_boxes(glyphs: dict, langs: dict, yadv: int) -> None:
    """A box for each AltGr or Shift+AltGr character no font has, so the tuner can show it
    ticked. The keyboard has no such glyph: Export lists the character as missing."""
    w, h = 13, 20
    full, edge = [0xFF, 0xFF, 0x0F], [0x01, 0x00, 0x08]
    box = {"w": w, "h": h, "cb": 3, "xadv": w + 2, "xo": 1, "yo": -h, "yadv": yadv, "none": 1,
           "bits": full + edge * (w - 2) + full}
    for x in langs.values():
        for keys in x["lv"].values():
            for e in keys.values():
                for el in (e["a"], e["s"]):
                    for cp in el["glyph"] if el and el["miss"] else ():
                        glyphs.setdefault(str(cp), box)


def level_choices(L: "op.Lang", li: int, code: str, levels: dict, legends: dict,
                  tok_for, R: "op.Renderer", dc_of: dict, comp: dict) -> dict:
    """{os: {keycode: {a, s, init}}}: the AltGr legend choices of one layout.

    a / s are the AltGr and Shift+AltGr characters ({glyph, tok, miss}, or None when
    that level types nothing); a combining mark takes its dotted-circle form when the
    fonts have one, like the cells. miss: a codepoint no font draws. init is which of
    the two the AltGr cell holds now on that OS ([a, s], both for "a then s"), or None
    when it holds something else. The cell on Linux and macOS is the column's with
    that OS's os_legends.yaml entry applied, as the firmware draws it."""
    def el(text):
        if not text:
            return None
        # NFC leaves a composition-excluded letter (Tibetan U+0F52 and the like) as
        # its two parts; the fonts and named glyphs have the precomposed letter.
        cps = [comp.get(unicodedata.normalize("NFD", text))] if unicodedata.normalize(
            "NFD", text) in comp else [ord(ch) for ch in text]
        # A mark alone takes its dotted-circle form; a mark after a letter combines.
        if len(cps) == 1:
            cps = [dc_of.get(cps[0], cps[0])]
        miss = any(not (f := R._font(c)) or not (f.first <= c <= f.last)
                   or f.glyphs[c - f.first]["width"] == 0 for c in cps)
        return {"glyph": cps, "tok": tok_for(cps), "miss": miss}

    bare = {v: k for k, v in dc_of.items()}

    def norm(cps):
        return [bare.get(c, c) for c in cps or [] if c not in CTRL]

    out = {}
    for os_name in LEVEL_OS:
        keys = {}
        for kc, v in ((levels.get(code) or {}).get(os_name) or {}).items():
            if kc not in op.ROW:
                continue
            row = op.ROW[kc]
            # The AltGr legend is the layout's AltGr cell even where the base is empty
            # (translate_keycode_only_altgr), so every key has the choice.
            cell = L.cell(li, row, op.VAR_ALTGR)
            entry = ((legends.get(code) or {}).get(os_name) or {}).get(kc)
            if os_name != "windows" and isinstance(entry, dict) and "altgr" in entry:
                cell = entry["altgr"] or None
            cur = [c for c in norm(L.resolve(cell)) if c not in (0x10, 0x19, 0x1a)]
            a, s = el(v.get("altgr")), el(v.get("shift_altgr"))
            na, ns = norm(a and a["glyph"]), norm(s and s["glyph"])
            init = ([False, False] if not cur else [True, False] if na and cur == na
                    else [False, True] if ns and cur == ns
                    else [True, True] if na and ns and cur == na + ns else None)
            keys[kc] = {"a": a, "s": s, "init": init}
        if keys:
            out[os_name] = keys
    return out


def level_glyphs(table: dict, code: str) -> dict:
    """{os: {keycode: glyph codepoints}} of a layout, from op.shift_altgr_table() (what the
    AltGr hint shows while Shift is held, [] for no hint) or op.altgr_held_table() (what
    AltGr types on a key without a hint). The cell's size codes are left out, the template
    has them already."""
    return {os_name: {kc: [c for c in cps if c >= 0x20] for kc, cps in keys.items()}
            for os_name, keys in (table.get(code) or {}).items()}


def held_only(table: dict, code: str) -> dict:
    """{os: [keycode]}: the entries of op.shift_altgr_table() that show only while Shift and
    AltGr are held (\\x19 HINT_HELD first), so they are no hint."""
    found = {os_name: [kc for kc, cps in keys.items() if cps[:1] == [op.HINT_HELD]]
             for os_name, keys in (table.get(code) or {}).items()}
    return {os_name: keys for os_name, keys in found.items() if keys}


ELEMENTS = {"base": "Base", "shift": "Shift", "altgr": "AltGr"}


def category(kc: str) -> str:
    return ("letter" if re.fullmatch("KC_[A-Z]", kc) else
            "num" if re.fullmatch("KC_[0-9]", kc) else "sym")


def _look(data: dict, code: str, os_name: str, kc: str) -> dict:
    """{element: all that decides how it is drawn at rest} of one key on one OS."""
    lang, out = data["langs"][code], {}
    cat = category(kc)
    for el in ELEMENTS:
        cell = lang["keys"].get(kc, {}).get(el)
        own = (lang["os"].get(os_name) or {}).get(kc)
        if own and el in own["ov"]:
            cell = own.get(el)
        if not cell:
            out[el] = None
            continue
        size = lang["altgrhalf"][cat] if el == "altgr" else 0
        small = [data["glyphs"].get(str(op.HINT_FACE_BASE + c)) for c in cell["glyph"]
                 ] if size == 1 or op.HINT_SMALL in cell["esc"] else None
        out[el] = (cell["esc"], cell["glyph"], cell.get("sup"), size, small,
                   [data["glyphs"].get(str(c)) for c in cell["glyph"]],
                   lang["offsets"][cat]["small" if el == "base" else el])
    return out


def change_marks(new: dict, old: dict) -> dict:
    """{layout: {os: {keycode: reason}}}: the keys to look at, for the tuner's marks. A key
    is drawn differently at rest than in `old` (build_data() of an earlier firmware tree),
    or its AltGr hint shows the Shift+AltGr character at rest where AltGr types another. "new"
    for a layout `old` does not have. Caps Lock legends are left out: the tuner draws none."""
    marks = {}
    for code in new["order"]:
        if code not in old["langs"]:
            marks[code] = "new"
            continue
        for os_name in LEVEL_OS:
            for kc in new["langs"][code]["keys"]:
                a, b = _look(new, code, os_name, kc), _look(old, code, os_name, kc)
                why = [n for el, n in ELEMENTS.items() if a[el] != b[el]]
                text = [f"{', '.join(why)} changed"] if why else []
                level = (new["langs"][code]["lv"].get(os_name) or {}).get(kc)
                if level and level["a"] and level["init"] == [False, True]:
                    text.append("the hint shows the Shift+AltGr character at rest")
                if text:
                    marks.setdefault(code, {}).setdefault(os_name, {})[kc] = "; ".join(text)
    return marks


def to_check(new: dict, marks: dict) -> list:
    """[[layout, more layouts with the same changes]]: the layouts to look at, for the tuner's
    "To check" row. These have a changed base or Shift legend, or a new AltGr hint that is a
    letter or a vowel sign. A new sign (– ™) or a removed hint alone has a green dot on its
    key and no button: it follows a rule and looks the same on every layout."""
    # A sign on the dotted circle is a private codepoint: judge it by the sign itself.
    bare = {el["glyph"][0]: el["alt"]["glyph"][0]
            for lang in new["langs"].values()
            for keys in (lang["keys"], *lang["os"].values()) for cells in keys.values()
            for el in (cells.get(e) for e in ELEMENTS) if el and el.get("circ") and el.get("alt")}
    groups = {}
    for code, per_os in marks.items():
        if per_os == "new":
            groups[code] = [code]
            continue
        seen, look = [], False
        for os_name, keys in per_os.items():
            for kc, why in sorted(keys.items()):
                drawn = {el: tuple(c for c in (cell[1] if cell else ()) if c >= 0x20)
                         for el, cell in _look(new, code, os_name, kc).items()}
                names = why.split(" changed")[0].split(", ") if "changed" in why else []
                seen.append((os_name, kc, why, drawn["altgr"],
                             tuple(drawn[el] for el, n in ELEMENTS.items() if n in names)))
                text = "".join(chr(bare.get(c, c)) for c in drawn["altgr"])
                if "changed" in why:   # not a mark that only points at the hint's level
                    look |= (not why.startswith("AltGr changed")
                             or any(unicodedata.category(c)[0] in "LM" for c in text))
        if look:
            groups.setdefault(tuple(seen), []).append(code)
    return sorted((sorted(codes) for codes in groups.values()), key=lambda c: c[0])


def layout_names():
    """A function from "es-MX" to "Spanish, Mexico", the English name the host shows."""
    path = os.path.join(HERE, "..", "polyhost", "res", "language_names.json")
    with open(path, encoding="utf-8") as f:
        en = json.load(f)["ui"]["en"]

    def name(code):
        lang, country = code.split("-")
        parts = [" ".join(x for x in (en["languages"].get(lang), LAYOUT_VARIANTS.get(code)) if x),
                 en["countries"].get(country)]
        return ", ".join(x for x in parts if x)
    return name


def checkout_of(qmk: str, ref: str, folder: str) -> str:
    """The PolyKybd files of git revision `ref` of the firmware checkout, in `folder`."""
    import io
    import subprocess
    import tarfile
    # Audit: a fixed program and no shell. `ref` comes from the command line of a developer
    # tool, and --verify --end-of-options keeps it from being read as an option.
    # nosemgrep
    sha = subprocess.run(["git", "-C", qmk, "rev-parse", "--verify", "--end-of-options",
                          ref + "^{commit}"], capture_output=True, check=True, text=True).stdout.strip()
    # nosemgrep
    tar = subprocess.run(["git", "-C", qmk, "archive", sha, "keyboards/polykybd"],
                         capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(folder, filter="data")
    return folder


def glyph_pool(R: "op.Renderer", used: set) -> dict:
    """Shared codepoint -> GFX glyph metrics + bitmap for every glyph any layout uses."""
    glyphs = {}
    # The hint-face glyph of a character too, for the half-size runs.
    for cp in sorted(used | {op.HINT_FACE_BASE + c for c in used if 0x20 < c <= 0x1FFFF}):
        f = R._font(cp)
        if not f or not (f.first <= cp <= f.last):
            continue
        g = f.glyphs[cp - f.first]; w, h = g['width'], g['height']
        # ⚠️ COLUMN-NATIVE (OLED page format): one byte = 8 VERTICAL pixels, so a
        # glyph is `w * cb` bytes, not row-major ceil(w*h/8). Keep paired with the
        # reader in keycap_tuner_template.html `draw`.
        cb = (h + 7) >> 3 if h > 0 else 0
        nb = w * cb if w > 0 and h > 0 else 0
        glyphs[str(cp)] = {"w": w, "h": h, "cb": cb, "xadv": g['xAdvance'], "xo": g['xOffset'],
                           "yo": g['yOffset'], "yadv": f.yAdvance,
                           "bits": list(f.bitmap[g['bitmapOffset']:g['bitmapOffset'] + nb])}
    return glyphs


def build_data(qmk: str, codes=None) -> dict:
    """codes=None -> every layout in the language tables; else the given list (in order)."""
    pk = os.path.join(qmk, 'keyboards', 'polykybd')
    named = op.load_named_glyphs(os.path.join(pk, 'lang', 'named_glyphs.h'))
    L = op.Lang(os.path.join(pk, 'lang'), named)
    # Fail loudly if a settings row moved -- every offset the tuner shows is read from a
    # hardcoded row number, so an insert above one of them would silently mis-tune a
    # whole category rather than error.
    op.verify_setting_rows(L)
    R = op.Renderer(op.load_all_fonts(font_dir(pk)))
    tok_for = make_tok_for(reverse_named(named))
    pairs = dotted_circle_pairs(named, R)
    dc_cps = {cps[0] for n, cps in named.items() if DC_NAME.search(n) and len(cps) == 1}

    order = list(L.langs) if codes is None else list(codes)
    for c in order:
        if c not in L.langs:
            sys.exit(f"unknown lang {c}; have {len(L.langs)} langs ({', '.join(L.langs[:6])} ...)")

    legends = load_os_legends(os.path.join(pk, 'lang'))
    levels = with_typed(load_altgr_levels(os.path.join(pk, 'lang')),
                        op.typed_levels(os.path.join(pk, 'lang')))
    accept = op.load_bounds_accept(os.path.join(pk, 'lang'))
    dc_of = {pairs_bare: dc for dc, pairs_bare in pairs.items() if dc in dc_cps}
    comp = {unicodedata.normalize("NFD", chr(cps[0])): cps[0] for cps in named.values()
            if len(cps) == 1 and len(unicodedata.normalize("NFD", chr(cps[0]))) > 1}
    langs, used, name_of = {}, set(), layout_names()
    # what a key shows that types nothing in a layout: the en-US legend
    us = {}
    for os_name in ("windows", "linux", "macos"):
        L.set_os(None if os_name == "windows" else os_name)
        us[os_name] = {kc: list(L.small(0, row)[1]) for kc, row in op.ROW.items() if L.small(0, row)[1]}
        used.update(x for cps in us[os_name].values() for x in cps if x >= 0x20)
    L.set_os(None)
    for c in order:
        li = L.langs.index(c)
        keys, offsets, u = extract_lang(L, li, tok_for, pairs, dc_cps)
        per_os = os_keys(L, li, c, legends, tok_for, pairs, dc_cps, keys)
        lv = level_choices(L, li, c, levels, legends, tok_for, R, dc_of, comp)
        for k in lv.values():
            for e in k.values():
                for el in (e["a"], e["s"]):
                    if el and not el["miss"]:
                        u.update(x for x in el["glyph"] if x >= 0x20)
        sa, ha = level_glyphs(op.shift_altgr_table(L), c), level_glyphs(op.altgr_held_table(L), c)
        u.update(x for t in (sa, ha) for k in t.values() for cps in k.values() for x in cps)
        for k in per_os.values():
            for e in k.values():
                for n, el in e.items():
                    if n != "ov" and el:
                        u.update(x for x in el["glyph"] if x >= 0x20)
                        if el.get("alt"):
                            u.update(el["alt"]["glyph"])
        # {letter|num|sym.altgrhalf} -- per-layout, per-CATEGORY size of the
        # AltGr hint (0 original, 1 small font, 2 half), round-tripped like an offset. `region` groups the
        # layout bar like the keyboard's language menu (from the host's table).
        langs[c] = {"keys": keys, "offsets": offsets, "region": region_of(c), "name": name_of(c), "os": per_os,
                    "lv": lv, "sa": sa, "ha": ha, "sh": held_only(op.shift_altgr_table(L), c),
                    # the keys without a hint that show the Shift+AltGr character at rest
                    "rest": op.rest_hint_table(L).get(c) or {},
                    # clipping accepted in an earlier session (lang/bounds_accept.yaml):
                    # {keycode: {base|shift|altgr: px}}
                    "accept": accept.get(c) or {},
                    # one line per OS: are the Shift+AltGr characters needed for the
                    # language (gen_altgr_levels.py, from its CLDR alphabet)
                    "lvnote": {o: v.get("note") for o, v in (levels.get(c) or {}).items()
                               if isinstance(v, dict) and v.get("note")},
                    "altgrhalf": {cat: op.get_setting(L, row, li, op.VAR_ALTGR)
                                  for cat, row in op.ALTGR_HALF.items()},
                    "rtl": op.right_to_left(L, li)}
        used |= {op.MIRROR.get(x, x) for x in u} if langs[c]["rtl"] else u

    pool = glyph_pool(R, used)
    add_boxes(pool, langs, R.fonts[0].yAdvance)
    return {"order": order, "langs": langs, "glyphs": pool, "rows": SHEET, "us": us,
            "base_yadv": R.fonts[0].yAdvance, "HIDE": op.HIDE, "mirror": op.MIRROR,
            "regions": LANG_REGION_ORDER + ["Other"],
            "consts": {"BASELINE": op.BASELINE, "BUFFER_X": op.BUFFER_X, "OLED_W": op.OLED_W,
                       "OLED_H": op.OLED_H, "SCREEN_WIDTH": op.SCREEN_WIDTH,
                       "ALTGR_HALF_MIN_INK_H": op.ALTGR_HALF_MIN_INK_H,
                       "HINT_FACE_BASE": op.HINT_FACE_BASE}}


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--lang', help='single layout, e.g. ps-AF, te-IN, hi-IN')
    g.add_argument('--all', action='store_true', help='bake every layout into one file (dropdown)')
    ap.add_argument('--qmk', default=os.path.join(os.path.dirname(os.path.dirname(HERE)), 'qmk_firmware'))
    ap.add_argument('--out', default=None)
    ap.add_argument('--highlight', default='',
                    help='comma-separated layouts to mark as new, e.g. as-IN,yi-IL: '
                         'they get their own row at the top of the layout bar')
    ap.add_argument('--changed-since', metavar='REF', default='',
                    help='mark the layouts and keys drawn differently than in this git revision '
                         'of the firmware checkout, e.g. origin/PolyKybd')
    a = ap.parse_args()

    codes = None if a.all else [a.lang]
    data = build_data(a.qmk, codes)
    data["highlight"] = [c for c in a.highlight.split(',') if c]
    if a.changed_since:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            old = build_data(checkout_of(a.qmk, a.changed_since, tmp))
        data["marks"] = change_marks(data, old)
        data["check"] = to_check(data, data["marks"])
    for c in data["highlight"]:
        if c not in data["langs"]:
            sys.exit(f"--highlight: {c} is not in this file")
    if data["highlight"]:
        data["order"].remove(data["highlight"][0])
        data["order"].insert(0, data["highlight"][0])   # open on the first new layout
    tmpl = open(os.path.join(HERE, 'keycap_tuner_template.html'), encoding='utf-8').read()
    # escape "</" so a glyph/token containing "</script>" can't close the <script> block
    data_json = json.dumps(data).replace('</', '<\\/')
    html = tmpl.replace('__DATA__', data_json)
    out = a.out or os.path.join('/tmp', ('all' if a.all else a.lang) + '_tuner.html')
    open(out, 'w', encoding='utf-8').write(html)
    nkeys = sum(len(v["keys"]) for v in data["langs"].values())
    print(f"wrote {out}  ({len(data['order'])} layout(s), {nkeys} keys, {len(data['glyphs'])} shared glyphs)")


if __name__ == '__main__':
    main()
