#!/usr/bin/env python3
"""Export everything the keycap previews read out of a firmware checkout.

The previews render through this repo's own `tools/oled_preview.py`, but every
piece of DATA they draw -- the legend for each keycode, what `ICON_BRIGHT_0`
resolves to, the per-language letter table, the layer enum, the glyph bitmaps --
lives in the firmware sources. That made the feature useless on any install
without a `qmk_firmware` clone beside it, and quietly WRONG on an install whose
clone was out of step with the keyboard (2026-09-01: a blank Fn key, blank
emoji/Intl keys and retired moon icons, all one stale clone).

This writes that data into `polyhost/res/preview/` so the shipped host can draw
keycaps on its own. Run it when cutting a release, from a checkout that matches
the firmware being released:

    python scripts/export_preview_data.py                 # sibling qmk_firmware
    python scripts/export_preview_data.py --firmware DIR
    python scripts/export_preview_data.py --check         # CI: is it current?

⚠️ This is a generator, and this repo has been bitten by one before: the layer
names came from `generate_layer_names.py`, whose default input path died through
two renames, so nothing regenerated it and nothing failed. Three things are
different here, and they are the whole reason it is allowed to exist:
  * the input is resolved the SAME way the running app resolves it
    (`macro_label.default_font_dir()`), so it cannot point somewhere the app
    does not look;
  * `--check` re-derives and diffs, so CI or a test can fail on drift;
  * every file carries the firmware version it came from, and the keyboard
    reports its own version over HID -- so a stale export is something the host
    can SAY, rather than something the user has to notice.
"""
import argparse
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tools"))

from polyhost.gui.layout_dialog import qmk_keycode_helper as qh      # noqa: E402
from polyhost.gui.layout_dialog import keycap_preview as kp          # noqa: E402
from polyhost.util.fw_checkout import checkout_dir, font_dir, fw_file  # noqa: E402

OUT_DIR = pathlib.Path(__file__).resolve().parent.parent / "polyhost" / "res" / "preview"


def firmware_dir(explicit: str | None) -> pathlib.Path:
    """<fw>/keyboards/polykybd -- resolved the way the app resolves it."""
    if explicit:
        return pathlib.Path(explicit)
    return pathlib.Path(checkout_dir())


def fw_version(pk: pathlib.Path) -> str:
    """FW_VERSION from config.h, so a shipped export names its own vintage."""
    m = re.search(r'#define\s+FW_VERSION\s+"([^"]+)"',
                  (pk / "config.h").read_text(encoding="utf-8", errors="ignore"))
    return m.group(1) if m else "unknown"


def letters(pk: pathlib.Path):
    """(reader, named glyphs, the part of lang_lut.json that says what the keys type)."""
    import oled_preview as op

    named = op.load_named_glyphs(str(pk / "lang" / "named_glyphs.h"))
    named.update(op.load_named_glyphs(fw_file(pk, "keys_com/keycode_helper.h")))
    # ⚠️ The WHOLE grid, raw, plus the named-glyph table: `render_key` also reads
    # SETTING cells, so the host instantiates the REAL `Lang`.
    L = op.Lang(str(pk / "lang"), named)
    grid = {f"{r},{c}": ("" if v is None else str(v)) for (r, c), v in L.grid.items()
            if v is not None and str(v) != ""}
    return L, named, {"langs": list(L.langs), "grid": grid,
                      # lang/os_legends.yaml: the cells one OS replaces.
                      "os_cells": L.os_legends,
                      # lang/shift_altgr.py: the AltGr hint while Shift is held.
                      "shift_altgr": op.shift_altgr_table(L)}


def build(pk: pathlib.Path) -> dict:
    """Every artifact, as {filename: python object}. Pure -- no writes."""
    import lang_demo as ld
    import midi_legend_dump as mld
    import oled_preview as op

    fonts_dir = font_dir(pk)
    L, named, lang_lut = letters(pk)       # the per-language letter table (the LUT)

    # The two legend switches, in the firmware's own precedence order.
    legends_src = {
        **ld.parse_to_static_text_map(fw_file(pk, "keys_com/poly_keymap.c")),
        **ld.parse_static_text_map(fw_file(pk, "keys_com/keycode_helper.c")),
    }
    macros = op.parse_function_macros(*(
        kp._read(str(pk), f) for f in ("lang/named_glyphs.h", "keys_com/keycode_helper.h",
                                       "keys_com/keycode_helper.c", "keys_com/poly_keymap.c")))

    # Resolve to CODEPOINTS here rather than shipping C. The host then needs no
    # macro table, no `#define` expansion and no C parsing to draw a keycap --
    # `Renderer.draw()` takes exactly this list.
    resolver = object.__new__(op.Lang)
    resolver.named = named
    legends = kp.resolve_legends(op, resolver, legends_src, macros)
    unresolved = [token for token in legends_src if token not in legends]
    # The keys a detected OS draws differently (the GUI icon, macOS's Cmd/Option).
    os_text = {name: kp.resolve_legends(op, resolver, exprs, macros) for name, exprs in
               ld.parse_os_text_maps(fw_file(pk, "keys_com/keycode_helper.c")).items()}

    # The MIDI keys (firmware 1.13.0+): `midi_legend()` builds each legend at
    # runtime, so no static-text switch has it. The firmware's own C is compiled
    # and run for the resting legends (tools/midi_legend_dump.py). None on a tree
    # without the MIDI layer or a machine without a C compiler.
    midi = mld.midi_legends(pk, log=lambda m: print(f"  note: {m}"))
    if midi:
        legends.update(midi)

    # The RESIDENT fonts -- compiled into the firmware image, so they are in no
    # `.plyf` bundle and are the only glyphs the host does not already ship. Same
    # container as the bundles, so the shipped decoder reads them unchanged.
    resident = _resident_pack(pk, fonts_dir, op)
    ui, ui_names = _ui_pack(fonts_dir)

    # PolyKybd's OWN keycode names (`KC_DMIN`, `KC_LANG`): QMK's `res/keycodes.h`
    # has no name for `QK_KB_0`+n.
    custom = kp.parse_custom_keycodes(kp._read(str(pk), "keys_com/keycode_helper.h"))

    # QMK's alias tables (`lang_demo.load_qmk_aliases`), for the keymap_extras the
    # firmware includes (`DE_Z -> KC_Y`).
    aliases = dict(ld.load_qmk_aliases(str(pk.parent.parent), str(pk)))

    # KC_IME draws per LANGUAGE, so it has no entry in `legends`: the family each
    # language gets, and the icons the Korean / Japanese families draw, resolved to
    # codepoints like every other legend. None on a tree that predates the key.
    ime = ld.parse_ime_key(fw_file(pk, "keys_com/poly_keymap.c"), L.langs)
    if ime is not None:
        ime = {"families": ime["families"],
               # Same refusal as every legend above: a name with no glyphs would
               # resolve to its own text, so it is left out and the key falls
               # back to its keycode text instead of drawing `ICON_HAN_YEONG`.
               "legends": {fam: list(resolver.resolve(name))
                           for fam, name in ime["icons"].items()
                           if not resolver.unresolved_tokens(name)}}

    version = fw_version(pk)
    return {
        "resident.plyf": resident,
        "ui_fonts.plyf": ui,
        # `ui_fonts` names what ui_fonts.plyf holds, in its order: a .plyf carries
        # no font names, and these two are reached BY NAME rather than by codepoint,
        # so without this the loader would rest on an undocumented ordering.
        "legends.json": {"fw_version": version, "legends": legends,
                         "os_legends": os_text,
                         "ui_fonts": ui_names,
                         "custom": {str(k): v for k, v in custom.items()},
                         "aliases": aliases,
                         "ime": ime,
                         "unresolved": sorted(unresolved)},
        # `stored` is how many layers the keyboard keeps in EEPROM: the layers after
        # them are compiled in. The host renumbers those for a keyboard that
        # stores fewer (KeycapPreview.set_stored_layer_count).
        "layers.json": {"fw_version": version,
                        "stored": qh.parse_stored_layer_count(pk / "config.h"),
                        "tags": {str(k): v for k, v in
                                 qh.parse_layers_h(pathlib.Path(fw_file(pk, "keys_com/layers.h"))).items()}},
        # ⚠️ The Shift-preview suppression is BAKED here: the rule is in the
        # firmware tree (`lang/shift_preview.py`), which the host cannot import.
        "lang_lut.json": {"fw_version": version, **lang_lut,
                          "rest_hints": op.rest_hint_table(L),
                          "shift_suppressed": [list(p) for p in
                                               op.shift_suppressed_pairs(L)]},
        "named_glyphs.json": {"fw_version": version,
                              "named": {k: list(v) for k, v in named.items()}},
        "board.json": {"fw_version": version, **_board(pk, custom, aliases)},
    }


BOARD_LAYOUT = "LAYOUT_left_right_stacked"


def _layout_args(src: str, layer: str) -> list[str]:
    """The comma-separated arguments of `[<layer>] = LAYOUT_...(...)`, split at
    the top level only, so `MO(_FL)` stays one token."""
    m = re.search(r"\[" + re.escape(layer) + r"\]\s*=\s*" + BOARD_LAYOUT + r"\s*\(", src)
    if not m:
        raise RuntimeError(f"no {layer} = {BOARD_LAYOUT}(...) in keymap.c")
    depth, start, args = 1, m.end(), []
    for i in range(m.end(), len(src)):
        ch = src[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                args.append(src[start:i])
                break
        elif ch == "," and depth == 1:
            args.append(src[start:i])
            start = i + 1
    return [a.strip() for a in args if a.strip()]


def _board(pk: pathlib.Path, custom: dict, aliases: dict) -> dict:
    """split72's base layer laid on the matrix: what each physical key types
    before any layer or modifier.

    Argument i of `LAYOUT_left_right_stacked(...)` in keymap.c is the key at
    keyboard.json's layout[i]["matrix"]. An unresolved token (KC_HYPR) keeps its
    name with keycode null.
    """
    split = pk / "split72"
    layout = json.loads((split / "keyboard.json").read_text(encoding="utf-8"))[
        "layouts"][BOARD_LAYOUT]["layout"]
    src = re.sub(r"/\*.*?\*/|//[^\n]*", "", (split / "keymaps" / "default" / "keymap.c")
                 .read_text(encoding="utf-8", errors="ignore"), flags=re.S)
    tokens = _layout_args(src, "_L0")
    if len(tokens) != len(layout):
        raise RuntimeError(f"_L0 has {len(tokens)} keys, keyboard.json {len(layout)}")

    names = qh.parse_qmk_keycodes(pathlib.Path(__file__).resolve().parent.parent
                                  / "polyhost" / "res" / "keycodes.h")
    by_name = {v: k for k, v in custom.items()}
    tags = {f"_{tag}": idx for idx, tag in qh.parse_layers_h(pathlib.Path(fw_file(pk, "keys_com/layers.h"))).items()}

    def resolve(token: str):
        token = aliases.get(token, token)
        if token in names:
            return names[token]
        if token in by_name:
            return by_name[token]
        m = re.fullmatch(r"(MO|TO|TG|DF|TT|OSL)\((_\w+)\)", token)
        if m and m.group(2) in tags:
            return qh.encode_layer_switch(m.group(1), tags[m.group(2)])
        return None

    # The layers the keyboard does not store (from `stored` up) are compiled in and
    # cannot be read over HID, so the tutorial runner finds their keys here. A
    # token that does not resolve keeps keycode null, as on the base layer.
    stored = qh.parse_stored_layer_count(pk / "config.h") or 0
    fixed = {}
    for idx, tag in sorted(qh.parse_layers_h(pathlib.Path(fw_file(pk, "keys_com/layers.h"))).items()):
        if idx < stored:
            continue
        layer_tokens = _layout_args(src, f"_{tag}")
        if len(layer_tokens) != len(layout):
            raise RuntimeError(f"_{tag} has {len(layer_tokens)} keys, "
                               f"keyboard.json {len(layout)}")
        fixed[str(idx)] = [{"matrix": entry["matrix"], "token": token,
                            "keycode": resolve(token)}
                           for entry, token in zip(layout, layer_tokens)
                           if token not in ("KC_NO", "XXXXXXX")]

    return {"layout": BOARD_LAYOUT,
            # rows, cols: the runner uses the fixed layers only on this matrix.
            "matrix": [max(e["matrix"][0] for e in layout) + 1,
                       max(e["matrix"][1] for e in layout) + 1],
            "keys": [{"matrix": entry["matrix"], "label": entry.get("label", ""),
                      "token": token, "keycode": resolve(token)}
                     for entry, token in zip(layout, tokens)],
            "fixed_layers": fixed}


def _ui_pack(fonts_dir: str) -> bytes:
    """The three standalone UI faces, which are NOT in ALL_FONTS.

    ⚠️ Reached by NAME, not through the font pool: `_Mid_` backs HINT_MID,
    `_Nano_` a macro keycap's label, `_Small_` its caption band and the status
    OLED. A missing one degrades silently.
    """
    from polyhost.services import fontpack_reader as fr
    from polyhost.services import macro_label as ml
    from polyhost.services import macro_look as mkl

    faces, names = [], []
    for i, (loader, args) in enumerate((
            (ml.load_nano_font, (fonts_dir,)),
            (mkl.load_ui_font, (fonts_dir, "util_font.h", mkl.MID_FONT_SYMBOL)),
            (mkl.load_ui_font,
             (fonts_dir, "NotoSans_Medium_Base_8pt.h", ml.SMALL_FONT_SYMBOL)),
    )):
        f = loader(*args)
        names.append(f.name)
        faces.append(fr.PackFont(name=f.name, bitmap=bytes(f.bitmap),
                                 glyphs=list(f.glyphs), first=f.first, last=f.last,
                                 yAdvance=f.yAdvance, global_index=i))
    return fr.encode_pack(faces), names


def _resident_pack(pk: pathlib.Path, fonts_dir: str, op) -> bytes:
    """The RESIDENT_FONTS set, encoded as a PlyF pack."""
    from polyhost.services import fontpack_reader as fr

    used = (pathlib.Path(fonts_dir) / "gfx_used_fonts.h").read_text(
        encoding="utf-8", errors="ignore")
    m = re.search(r"RESIDENT_FONTS\s*\[\s*\]\s*(?:PROGMEM\s*)?=\s*\{(.*?)\}", used, re.S)
    want = set(re.findall(r"&\s*(\w+)", m.group(1))) if m else set()
    want.add("IconsFont")          # prepended by the firmware, not in the array

    # ALL_FONTS order decides which font wins an overlapping codepoint, so the
    # pack keeps the order load_all_fonts returns rather than the set's.
    out = []
    for i, f in enumerate(op.load_all_fonts(fonts_dir)):
        if f.name in want:
            out.append(fr.PackFont(name=f.name, bitmap=bytes(f.bitmap),
                                   glyphs=list(f.glyphs), first=f.first,
                                   last=f.last, yAdvance=f.yAdvance,
                                   global_index=i))
    missing = want - {f.name for f in out}
    if missing:
        raise RuntimeError(f"resident fonts not found in the headers: {sorted(missing)}")
    return fr.encode_pack(out)


def one_line_per_entry(obj: dict) -> str:
    """JSON text with one line per entry of each table in `obj`.

    `lang_lut.json` was one line of 720,000 characters, so a change to one legend put
    the whole file in the diff, and a reviewer with an input limit rejected it.
    """
    def compact(value) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    parts = []
    for name in sorted(obj):
        table = obj[name]
        if table and isinstance(table, dict):
            rows, (first, last) = [f"{compact(k)}:{compact(table[k])}" for k in sorted(table)], "{}"
        elif table and isinstance(table, list):
            rows, (first, last) = [compact(value) for value in table], "[]"
        else:
            parts.append(f"{compact(name)}:{compact(table)}")
            continue
        parts.append(f"{compact(name)}:{first}\n" + ",\n".join(rows) + f"\n{last}")
    return "{\n" + ",\n".join(parts) + "\n}\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--firmware", help="<fw>/keyboards/polykybd (default: beside this repo)")
    ap.add_argument("--check", action="store_true",
                    help="re-derive and report drift; write nothing")
    args = ap.parse_args()

    pk = firmware_dir(args.firmware)
    if not pathlib.Path(fw_file(pk, "keys_com/layers.h")).exists():
        print(f"no firmware checkout at {pk}", file=sys.stderr)
        return 2

    built = build(pk)
    print(f"firmware {fw_version(pk)}  ({pk})")
    stale = []
    for name, obj in built.items():
        path = OUT_DIR / name
        if isinstance(obj, bytes):
            blob, n = obj, obj[:0]
            old = path.read_bytes() if path.exists() else None
            text = None
        else:
            text = (one_line_per_entry(obj) if name == "lang_lut.json" else
                    json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n")
            blob = text.encode("utf-8")
            old = path.read_text(encoding="utf-8") if path.exists() else None
            n = len(obj.get("legends") or obj.get("tags") or obj.get("grid")
                    or obj.get("named") or {})
        same = old == (text if text is not None else blob)
        count = f"{n:>4} entries" if not isinstance(n, bytes) else "  resident"
        if args.check:
            if not same:
                stale.append(name)
            print(f"  {name:<16} {len(blob)/1024:>6.1f} KB  {count}  "
                  f"{'CURRENT' if same else 'STALE'}")
        else:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
            print(f"  {name:<16} {len(blob)/1024:>6.1f} KB  {count}"
                  f"{'  (unchanged)' if same else ''}")
    if built["legends.json"]["unresolved"]:
        print(f"  note: {len(built['legends.json']['unresolved'])} legends did not "
              f"resolve and are omitted (runtime-computed)")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
