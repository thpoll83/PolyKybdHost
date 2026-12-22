#!/usr/bin/env python3
"""Write polyhost/res/language_names.json: the name of every keyboard language and
its country in each UI language, and each language's own name for itself.

    python scripts/build_language_names.py           # write the file

The layout editor's preview-language picker shows and searches these names. Run it
after a language is added to res/lang_sets.json or a UI language to polyhost/i18n.py;
tests/gui/language_picker_test.py fails until then. The names come from CLDR through
Babel (tools/requirements.txt), which the app does not need at run time. A name CLDR
does not have in a UI language is left out, and the app shows the English one.
"""
import json
import pathlib
import sys

from babel import Locale, UnknownLocaleError

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from polyhost import i18n  # noqa: E402

OUT = ROOT / "polyhost" / "res" / "language_names.json"

# Where CLDR has no English name, or another one than the language list on
# www.polykybd.org.
ENGLISH_LANGUAGES = {"cnr": "Montenegrin", "nah": "Nahuatl", "bn": "Bengali",
                     "tl": "Filipino", "kl": "Greenlandic", "ff": "Fulah",
                     "rar": "Cook Islands Māori", "os": "Ossetian"}
ENGLISH_COUNTRIES = {"TR": "Turkey", "HK": "Hong Kong", "PS": "Palestine",
                     "CD": "DR Congo", "MM": "Myanmar", "BA": "Bosnia and Herzegovina"}
# Each language's own name where CLDR has none. Used for the search only.
NATIVE = {"ay": "aymar aru", "bi": "Bislama", "ch": "CHamoru", "cnr": "crnogorski",
          "cr": "nēhiyawēwin ᓀᐦᐃᔭᐍᐏᐣ", "crh": "qırımtatar tili", "csb": "kaszëbsczi",
          "fj": "vosa Vakaviti", "mh": "kajin M̧ajeļ", "nah": "nāhuatl",
          "rar": "Māori Kūki ʻĀirani", "sm": "gagana Sāmoa", "tl": "Filipino",
          "ty": "reo Tahiti"}
# ISO 639-3 tag of a second layout -> the code CLDR names the language by.
CLDR_LANGUAGE = {"pol": "pl"}


def tags():
    """{"pz-PL": "pol-PL", ...}: the language tag of each keyboard code."""
    sets = json.loads((ROOT / "polyhost/res/lang_sets.json").read_text(encoding="utf-8"))
    return {f"{code[:2]}-{code[2:]}": tag for s in sets["sets"]
            for code, tag in zip(s["add"], s["tags"])}


def build():
    pairs = {code: tuple(tag.split("-")) for code, tag in tags().items()}
    languages = {code[:2]: CLDR_LANGUAGE.get(lang, lang) for code, (lang, _c) in pairs.items()}
    countries = sorted({country for _l, country in pairs.values()})
    ui = {}
    for entry in i18n.LANGUAGES:
        locale = Locale.parse(entry.code)
        ui[entry.code] = {
            "languages": {k: locale.languages[v] for k, v in sorted(languages.items())
                          if v in locale.languages},
            "countries": {c: locale.territories[c] for c in countries
                          if c in locale.territories}}
    ui["en"]["languages"].update({k: ENGLISH_LANGUAGES[v] for k, v in languages.items()
                                  if v in ENGLISH_LANGUAGES})
    ui["en"]["countries"].update(ENGLISH_COUNTRIES)
    native = {}
    for key, lang in sorted(languages.items()):
        try:
            name = Locale(lang).languages.get(lang)
        except UnknownLocaleError:
            name = None
        name = name or NATIVE.get(lang)
        if not name:
            sys.exit(f"{key} ({lang}): CLDR has no own name for it. Add it to NATIVE.")
        native[key] = name
    return {"native": native, "ui": ui}


def main():
    data = json.dumps(build(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    OUT.write_text(data, encoding="utf-8", newline="\n")
    print(f"wrote {OUT.relative_to(ROOT)}, {len(data.encode())} bytes")


if __name__ == "__main__":
    main()
