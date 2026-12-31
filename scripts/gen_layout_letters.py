#!/usr/bin/env python3
"""Write polyhost/res/layout_letters.json: the letters of each built-in language, and the
letters that each keyboard layout of Windows, Linux and macOS types.

    python scripts/gen_layout_letters.py --qmk ../qmk_firmware \
        --cldr <cldr-release-42>/keyboards --windows windows.json --macos <dir>

windows.json is written on Windows by scripts/dump_windows_layouts.py. <dir> has one
<name>.json per layout, written on a Mac by qmk_firmware's lang/scripts/dump_macos_layout.py.
What the dead keys of a Windows layout form is read from the CLDR file that types the same.
Linux is read here through libxkbcommon: every layout and variant of evdev.xml, and those of
evdev.extras.xml that os_layouts.json names (Ugaritic, Gothic).

A language needs the letters of its Normal and Shift legends on that system, in lower case,
and the letters of another script that its Caps Lock legends have (il-CA: Inuktitut). On a
system that has no layout for the language it also needs the letters that the keycaps show
with AltGr (oh-US: é), because the layout of another language can lack them.
A layout types a letter when a key gives it at any level, or a dead key with one of its
letters. Only letters that a language needs are kept.

"own": the languages whose layout in os_layouts.json lacks a letter, but which no other
language with that layout types better. The layout is the language's own, for example
Bulgarian on macOS without the rare ѝ, and the host does not ask about it. A layout that
os_layouts.yaml only offers for a language ("none") is never its own.
"""
import argparse
import json
import os
import pathlib
import sys
import unicodedata
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, os.pardir, "polyhost", "res")
OUT = os.path.join(RES, "layout_letters.json")
SYSTEMS = ("windows", "linux", "macos")
IME = ("ja", "ko", "zh")
XKB_RULES = "/usr/share/X11/xkb/rules/evdev.xml"
DEAD = ("dead", True)
ACCENTS = "\u02c6\u02c7\u037a"          # letters to Unicode, but accents on a keycap
COMBINING = {"acute": "\u0301", "grave": "\u0300", "circumflex": "\u0302", "tilde": "\u0303",
             "diaeresis": "\u0308", "cedilla": "\u0327", "ogonek": "\u0328", "breve": "\u0306",
             "caron": "\u030c", "macron": "\u0304", "abovering": "\u030a", "abovedot": "\u0307",
             "doubleacute": "\u030b", "belowdot": "\u0323", "hook": "\u0309", "horn": "\u031b"}


def letters(texts):
    return {c.lower()[0].replace("\u00b5", "\u03bc") for text in texts
            for c in unicodedata.normalize("NFC", text or "") if c.isalpha() and c not in ACCENTS}


def latin(char):
    return unicodedata.name(char, "").startswith("LATIN ")


def windows_layouts(dump, cldr):
    """What the dead keys of a layout form is in the CLDR file that types the same, and of
    several (German, Sorbian Standard) the one with its name. A dead key is ("dead", True) here: Windows and CLDR can name
    another accent for it."""
    files = []
    for path in sorted(pathlib.Path(cldr, "windows").glob("*.xml")):
        root, cells = ET.parse(path), {}
        transforms = [(t.get("from"), t.get("to")) for t in root.iter("transform")]
        accents = {before[0] for before, _to in transforms}
        for keymap in root.iter("keyMap"):
            level = {"": "base", "shift": "shift", "shift+caps?": "shift", "altR": "altgr",
                     "altR+caps?": "altgr"}.get((keymap.get("modifiers") or "").partition(" ")[0])
            for m in keymap.iter("map") if level else ():
                cells[m.get("iso"), level] = DEAD if m.get("to") in accents else m.get("to")
        name = next((n.get("value") for n in root.iter("name")), None)
        files.append((cells, name, [to for _before, to in transforms]))
    out = {}
    with open(dump, encoding="utf-8") as f:
        layouts = json.load(f)
    for klid, layout in sorted(layouts.items()):
        own = {(iso, level): DEAD if row[level].startswith("DEAD:") else row[level]
               for iso, row in layout["keys"].items() for level in ("base", "shift", "altgr")
               if row.get(level)}
        wrong, _other, formed = min(
            ((sum(cells.get(at) != text for at, text in own.items()), name != layout["name"], formed)
             for cells, name, formed in files), key=lambda file: file[:2])
        if wrong > 15 and DEAD in own.values():
            print(f"{klid}: the letters of its dead keys are not known ({wrong} keys differ)")
        out[klid] = letters([row.get(level, "").removeprefix("DEAD:") for row in layout["keys"].values()
                             for level in ("base", "shift", "altgr", "shift+altgr")]
                            + (formed if wrong <= 15 else []))
    return out


def macos_layouts(directory):
    out = {}
    for name in sorted(os.listdir(directory)):
        with open(os.path.join(directory, name), encoding="utf-8") as f:
            entry = json.load(f)
        levels = ("base", "shift", "option", "shift+option")
        typed = [row.get(lv) for row in entry["keys"] for lv in levels]
        formed = [c for dead in entry["dead_keys"] for c in dead["results"].values()]
        out[name.removesuffix(".json")] = letters(
            [t for t in typed if t and not t.startswith("DEAD:")] + formed)
    return out


def linux_layouts(gal, chosen=()):
    """{"ru+tt": letters} of the layouts of evdev.xml and of the names in `chosen`."""
    xkb, out = gal.Xkb(), {}
    pairs = []
    for layout in ET.parse(XKB_RULES).iter("layout"):
        name = layout.findtext("configItem/name")
        pairs += [(name, "")] + [(name, v.findtext("configItem/name")) for v in layout.iter("variant")]
    pairs += sorted({(*name.split("+"), "")[:2] for name in chosen} - set(pairs))
    for name, variant in pairs:
        dead, plain = xkb_levels(gal, xkb, name, variant)
        if plain is None:
            print(f"{name}+{variant}: libxkbcommon cannot read it")
            continue
        formed = [unicodedata.normalize("NFC", c + mark) for c in plain for mark in dead]
        out[f"{name}+{variant}" if variant else name] = plain | letters(
            c for c in formed if len(c) == 1)
    return out


def xkb_levels(gal, xkb, layout, variant):
    """({combining marks of the dead keys}, {letters}) over the four levels."""
    import ctypes  # noqa: PLC0415
    X = xkb.X
    names = xkb.Names(b"evdev", b"pc105", layout.encode(), variant.encode(), b"")
    keymap = X.xkb_keymap_new_from_names(xkb.ctx, ctypes.byref(names), 0)
    if not keymap:
        return None, None
    dead, plain, buf = set(), [], ctypes.create_string_buffer(64)
    bits = [1 << X.xkb_keymap_mod_get_index(keymap, m) for m in (b"Shift", b"Mod5")]
    for mask in (0, bits[0], bits[1], sum(bits)):
        state = X.xkb_state_new(keymap)
        X.xkb_state_update_mask(state, mask, 0, 0, 0, 0, 0)
        for code in gal.EVDEV.values():
            sym = X.xkb_state_key_get_one_sym(state, code)
            X.xkb_keysym_get_name(sym, buf, 64)
            name = buf.value.decode()
            if name.startswith("dead_"):
                dead |= {COMBINING[name[5:]]} if name[5:] in COMBINING else set()
            else:
                plain.append(xkb.text(sym))
                # A combining accent typed after the letter (French, DR Congo).
                dead |= {c for c in plain[-1] or "" if c in COMBINING.values()}
        X.xkb_state_unref(state)
    return dead, letters(plain)


def needed(legends, tables, use):
    """{language code: {system: letters}} from the keycaps. The Latin letters on the keys of
    another script do not count: Hebrew shows capitals there, and "ZWNJ" is a name. Nor does
    the vowel on a dead key of the Ethiopic layouts: the key types it only with a letter.
    `use`: altgr_use.Use(), the AltGr characters that a writer of the language uses."""
    names, overrides = legends.names_to_cp(), legends.load("os_legends.yaml")
    dead_levels = legends.load("dead_levels.yaml")
    out = {}
    for tag, cells in tables.items():
        if tag[:2] in IME:
            continue
        for system in SYSTEMS:
            keys = legends.drawn(tag, system, cells, tables["en-US"], overrides, names)
            rows = [row for row in keys if row != "KC_ESCAPE"]
            dead = dead_levels.get(tag, {})
            dead = dead.get(system, {} if set(dead) & set(SYSTEMS) else dead)

            def shown(level):
                # norm() makes the letter ʼ (U+02BC) an apostrophe, which every layout types
                return letters(text if (text := keys[row][level]) == "\u02bc" else legends.norm(text)
                               for row in rows
                               if level not in dead.get(row, ()))
            base = shown("base")
            found = base | shown("shift")
            if "none" in (use.contract[tag].get(system) or {}):
                hints = (use.wanted(tag, system) or {}).values()
                found |= letters({c for pair in hints for c in pair} & use.used(tag, system))
            if 2 * sum(map(latin, base)) < len(base):
                found = {c for c in found if not latin(c)}
            else:
                caps = letters(legends.norm(keys[row]["caps"]) for row in rows)
                found |= {c for c in caps if not latin(c)}
            if "\u03b1" not in found:             # not Greek: the micro sign is a symbol
                found.discard("\u03bc")
            out.setdefault(tag[:2] + tag[3:], {})[system] = found
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--qmk", required=True)
    ap.add_argument("--cldr", required=True)
    ap.add_argument("--windows", required=True)
    ap.add_argument("--macos", required=True)
    a = ap.parse_args()
    lang = os.path.join(a.qmk, "keyboards", "polykybd", "lang")
    sys.path[:0] = [os.path.join(lang, "scripts"), lang]
    import altgr_use  # noqa: PLC0415 - from the qmk checkout
    import check_legends_os as legends  # noqa: PLC0415
    import gen_altgr_levels as gal  # noqa: PLC0415

    use = altgr_use.Use()
    languages = needed(legends, legends.tables(), use)
    without = {(tag[:2] + tag[3:], system) for tag, on in use.contract.items()
               for system in SYSTEMS if "none" in (on.get(system) or {})}
    with open(os.path.join(RES, "os_layouts.json"), encoding="utf-8") as f:
        chosen = json.load(f)
    linux = {on["linux"] for on in chosen.values() if "linux" in on}
    layouts = {"windows": windows_layouts(a.windows, a.cldr),
               "linux": linux_layouts(gal, linux), "macos": macos_layouts(a.macos)}
    own = {}
    for system in SYSTEMS:
        lacks = {}                       # {layout: {language: number of letters}}
        for code, need in languages.items():
            layout = chosen[code].get(system)
            if layout in layouts[system] and (code, system) not in without:
                lacks.setdefault(layout, {})[code] = len(need[system] - layouts[system][layout])
        own[system] = sorted(code for counts in lacks.values() for code, n in counts.items()
                             if n and n == min(counts.values()))
    used = set().union(*(need[system] for need in languages.values() for system in SYSTEMS))

    def text(chars):
        return "".join(sorted(chars & used))

    def per_system(need):
        texts = {system: text(need[system]) for system in SYSTEMS}
        return texts["windows"] if len(set(texts.values())) == 1 else texts
    data = {"languages": {code: per_system(need) for code, need in sorted(languages.items())},
            "layouts": {s: {k: text(v) for k, v in sorted(layouts[s].items())} for s in SYSTEMS},
            "own": own}
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=0) + "\n")
    print({s: len(v) for s, v in layouts.items()}, {s: " ".join(v) for s, v in own.items()})


if __name__ == "__main__":
    main()
