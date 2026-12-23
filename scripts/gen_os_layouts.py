#!/usr/bin/env python3
"""Write polyhost/res/os_layouts.json: the layout of each OS that types a language's legends.

    python scripts/gen_os_layouts.py --qmk ../qmk_firmware \
        --windows all.json --windows-defaults windows.txt --macos macos.json

all.json is written by scripts/dump_windows_layouts.py on Windows. macos.json is one object
{layout name: the <name>.json of qmk_firmware's lang/scripts/dump_macos_layout.py}, made on
a Mac with the argument com.apple.keylayout. Linux is read here through libxkbcommon.

A layout's score is the number of base and Shift positions where it types something else
than the keycap shows on that OS, plus the AltGr legends it does not type there, plus two
for each letter on the keycaps that it types on no key. The lowest score is taken, but the
first choice for the language is taken when its score is within SLACK of that: on macOS the
layout the legends were made from (the MAC table of gen_altgr_levels.py), on Windows the
system's default for the language (windows.txt: "RESULT lang <tag> -> ... [tips]" lines from
New-WinUserLanguageList). Equal scores go by PREFER, then by name. The Windows
default alone is not enough: for Dutch it is US-International, for Azerbaijani, Bosnian and
Uzbek a Cyrillic layout. A language is left out for an OS when more than a third of its
letters differ, or when it needs an input method. On Linux it is the layout the host picks for the language
(input/xkb_variants.py, else the country), or else the first usable one of
res/forced_country_match_linux.txt.
"""
import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, os.pardir, "polyhost", "res", "os_layouts.json")
SLACK = 3
#: Input methods: a keyboard layout alone does not type these.
IME = ("ja-JP", "ja-US", "ko-KR", "zh-CN", "zh-TW", "zh-HK")
#: macOS layouts that type by a rule, not by key.
NOT_A_LAYOUT = ("UnicodeHexInput", "Anjal", "Transliteration-")
#: Among equal layouts, the usual one of the language group.
PREFER = {
    "windows": ("00000409", "00000809", "0000040c", "0000040a", "0000080a", "00000407", "00000410",
                "00000419", "0000041a", "00000816", "0000080c", "00000414", "00020449"),
    "macos": ("US", "British-PC", "French", "Spanish-ISO", "LatinAmerican", "German", "Italian",
              "RussianWin", "Croatian-PC", "Portuguese", "Belgian", "Arabic", "Norwegian"),
}


#: Set by hand: no layout types all of these legends, and the lowest score is a layout of an
#: unrelated language (Setswana for Afrikaans, Danish for Dutch on macOS).
CHOICE = {
    "windows": dict.fromkeys(("tl-PH", "en-PH", "af-ZA", "en-ZA", "en-CA", "en-LK", "ee-GH", "ff-GH",
                              "ki-KE", "nv-US"), "00000409") | {"rr-CK": "00000481", "tg-TJ": "00000428"},
    "macos": dict.fromkeys(("tl-PH", "en-PH", "af-ZA", "en-ZA", "en-LK", "ee-GH", "ff-GH", "ki-KE",
                            "nv-US", "tn-BW"), "US")
    | dict.fromkeys(("nl-NL", "fy-NL"), "Dutch") | dict.fromkeys(("tt-RU", "ba-RU"), "RussianWin")
    | {"hu-HU": "Hungarian", "sq-AL": "Albanian", "pz-PL": "Polish", "kl-GL": "Danish"},
}


def clean(value):
    """The character of a key; a dead key counts as its accent."""
    return (value or "").removeprefix("DEAD:") or None


def windows_layouts(path):
    with open(path, encoding="utf-8") as f:
        return {klid: {iso: {lv: clean(v) for lv, v in row.items()}
                       for iso, row in entry["keys"].items()}
                for klid, entry in json.load(f).items()}


def macos_layouts(path):
    with open(path, encoding="utf-8") as f:
        return {name: {row["iso"]: {"base": clean(row["base"]), "shift": clean(row["shift"]),
                                    "altgr": clean(row["option"])} for row in entry["keys"]}
                for name, entry in json.load(f).items() if not name.startswith(NOT_A_LAYOUT)}


def windows_defaults(path):
    """{language tag: KLID}; a language with an input method has a GUID there: left out."""
    with open(path, encoding="utf-8") as f:
        rows = re.findall(r"lang (\S+) -> \S+ \[[0-9A-F]{4}:([0-9A-Fa-f]{8})\]", f.read())
    return {tag: klid.lower() for tag, klid in rows}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--qmk", required=True)
    ap.add_argument("--windows", required=True)
    ap.add_argument("--windows-defaults", required=True)
    ap.add_argument("--macos", required=True)
    ap.add_argument("--report", action="store_true", help="print the differences per language")
    a = ap.parse_args()
    lang = os.path.join(a.qmk, "keyboards", "polykybd", "lang")
    sys.path[:0] = [os.path.join(lang, "scripts"), lang]
    import yaml  # noqa: PLC0415
    import check_legends_os as legends  # noqa: PLC0415 - from the qmk checkout
    import gen_altgr_levels as gal  # noqa: PLC0415
    # {position on the keyboard: row of the language tables}; C12 is the key at Enter.
    iso_row = {("C12" if iso == "BKSL" else iso): row for iso, row in gal.ISO_KC.items()}

    names, tables = legends.names_to_cp(), legends.tables()
    with open(os.path.join(lang, "os_legends.yaml"), encoding="utf-8") as f:
        overrides = yaml.safe_load(f) or {}
    english = tables["en-US"]
    pick, xkb = gal.linux_picker(os.path.join(HERE, os.pardir)), gal.Xkb()

    def drawn(tag, os_name):
        """{iso: {level: legend}}, with the key's own AltGr cell."""
        out = legends.drawn(tag, os_name, tables[tag], english, overrides, names)
        return {iso: out[row] for iso, row in iso_row.items()}

    def norm(value):
        # A combining sign is drawn on a dotted circle.
        return legends.norm((value or "").replace("\u25cc", ""))

    def drawn_sign(shows):
        """Indic vowel signs are private characters of our fonts: nothing to compare."""
        return any("\ue000" <= c <= "\uf8ff" for c in shows or "")

    def differences(mine, keys, levels):
        """[(iso, level, the OS types, the keycap shows)]"""
        out = []
        for iso in iso_row:
            for lv in levels:
                types, shows = norm((keys.get(iso) or {}).get(lv)), norm(mine[iso][lv])
                if drawn_sign(shows):
                    continue
                # Most layouts type more at AltGr than a keycap shows.
                if types != shows and (shows or lv != "altgr"):
                    out.append((iso, lv, types, shows))
        return out

    def letters(keys):
        return {c for row in keys.values() for lv in ("base", "shift", "altgr")
                for c in norm(row.get(lv)) or "" if c.isalpha()}

    def usable(mine, keys):
        compared = [i for i, row in iso_row.items() if len(row) == 4 and not drawn_sign(norm(mine[i]["base"]))]
        off = [d for d in differences(mine, keys, ("base",)) if d[0] in compared]
        return len(off) * 3 <= len(compared)

    found = {"windows": windows_layouts(a.windows), "macos": macos_layouts(a.macos)}
    defaults = windows_defaults(a.windows_defaults)
    sys.path.insert(0, os.path.join(HERE, os.pardir))
    from polyhost.lang.lang_compat import LangComp  # noqa: PLC0415
    folds = LangComp("linux").mapping
    result, left_out = {}, {"windows": [], "macos": [], "linux": []}
    for tag in tables:
        entry = {}
        for os_name, layouts in found.items():
            if tag in IME:
                continue
            mine, prefer = drawn(tag, os_name), PREFER[os_name]
            first = {"macos": gal.MAC, "windows": defaults}[os_name].get(tag)
            rows = sorted((len(differences(mine, keys, ("base", "shift", "altgr")))
                           + 2 * len(letters(mine) - letters(keys)),
                           prefer.index(name) if name in prefer else len(prefer), name)
                          for name, keys in layouts.items() if usable(mine, keys))
            limit = min((row[0] for row in rows), default=0) + SLACK
            rows.sort(key=lambda row: row[2] != first or row[0] > limit)
            if rows:
                entry[os_name] = CHOICE[os_name].get(tag, rows[0][-1])
                if entry[os_name] not in layouts:
                    sys.exit(f"{tag}: {os_name} has no layout {entry[os_name]}")
                if a.report:
                    print(tag, os_name, rows[:3])
            else:
                left_out[os_name].append(tag)
        country = tag[3:].lower()
        for xkb_layout in [pick(tag), *((x, "") for x in [*folds.get(country, ()), "us"])] \
                if tag not in IME else ():
            keys = xkb.layout(*xkb_layout) if xkb_layout else None
            keys = {("C12" if iso == "BKSL" else iso): v for iso, v in (keys or {}).items()}
            if keys and usable(drawn(tag, "linux"), keys):
                entry["linux"] = "+".join(x for x in xkb_layout if x)
                break
        else:
            left_out["linux"] += [tag] * (tag not in IME)
        result[tag[:2] + tag[3:]] = entry
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        rows = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(result.items()))
        f.write("{\n" + rows + "\n}\n")
    for os_name, tags in left_out.items():
        print(f"{os_name}: {sum(os_name in v for v in result.values())} languages; "
              f"no layout for {' '.join(tags) or '-'}")


if __name__ == "__main__":
    main()
