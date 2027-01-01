#!/usr/bin/env python3
"""Write polyhost/res/language_names.json: the name of every keyboard language and
its country in each UI language, and each language's own name for itself. And
polyhost/res/language_tags.json: the English name of every language, script and country,
and which languages are in use in which country (services/language_tags.py).

    python scripts/build_language_names.py           # write the files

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
from babel.core import get_global

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from polyhost import i18n  # noqa: E402
from polyhost.services.lang_sets import TAG_RE  # noqa: E402

OUT = ROOT / "polyhost" / "res" / "language_names.json"
TAGS_OUT = ROOT / "polyhost" / "res" / "language_tags.json"

# Where CLDR has no English name, or another one than the language list on
# www.polykybd.org.
ENGLISH_LANGUAGES = {"cnr": "Montenegrin", "nah": "Nahuatl", "bn": "Bengali",
                     "tl": "Filipino", "kl": "Greenlandic", "ff": "Fulah",
                     "rar": "Cook Islands Māori", "os": "Ossetian",
                     "gem": "Runes (Futhark)", "sga": "Old Irish (Ogham)",
                     "nez": "Nez Perce", "lut": "Lushootseed", "mus": "Muscogee (Creek)",
                     "pqm": "Wolastoqey (Maliseet-Passamaquoddy)",
                     "rsk": "Pannonian Rusyn", "sje": "Pite Sami", "sju": "Ume Sami",
                     "sjd": "Kildin Sami", "mnw": "Mon", "rhg": "Rohingya",
                     "lis": "Lisu", "tdd": "Tai Nüa", "khb": "Tai Lü", "srb": "Sora",
                     "rej": "Rejang", "mid": "Mandaic", "sjo": "Xibe", "mnc": "Manchu", "bug": "Buginese",
                     "kut": "Kutenai", "shs": "Secwepemctsín (Shuswap)", "crd": "Coeur d'Alene",
                     "ats": "Atsina (Gros Ventre)", "cst": "Chochenyo", "hch": "Wixárika (Huichol)",
                     "lld": "Ladin", "ovd": "Elfdalian", "fox": "Indigenous languages of Taiwan",
                     "xsy": "Saisiyat", "otk": "Old Turkic", "cu": "Church Slavonic",
                     "ett": "Old Italic (Etruscan)", "gaa": "Ga", "avn": "Avatime", "rif": "Tarifit",
                     # No ISO 639-3 code: bai is the group of the Bamileke languages, mul is many languages
                     "bai": "Mmuock (Bamileke)", "mul": "Languages of Cameroon"}
ENGLISH_COUNTRIES = {"TR": "Turkey", "HK": "Hong Kong", "PS": "Palestine",
                     "CD": "DR Congo", "MM": "Myanmar", "BA": "Bosnia and Herzegovina",
                     "XW": "World"}
# Each language's own name where CLDR has none. Used for the search only.
NATIVE = {"ae": "Avestan", "apw": "Ndee biyátiʼ", "ats": "ʔɔʔɔɔɔniiih", "avn": "Sideme",
          "ay": "aymar aru", "bai": "Mmuock", "bi": "Bislama", "bug": "ᨅᨔ ᨕᨘᨁᨗ", "ch": "CHamoru",
          "chm": "марий йылме", "cic": "Chikashshanompaʼ", "cop": "ϯⲙⲉⲧⲣⲉⲙⲛ̀ⲭⲏⲙⲓ",
          "cnr": "crnogorski", "cr": "nēhiyawēwin ᓀᐦᐃᔭᐍᐏᐣ", "crh": "qırımtatar tili",
          "crd": "snchitsuʼumshtsn", "csb": "kaszëbsczi", "cst": "Chochenyo", "ett": "Etruscan",
          "fj": "vosa Vakaviti", "gag": "gagauz dili",
          "fox": "原住民族語言", "gem": "Runic ᚠᚢᚦᚨᚱᚲ",
          "got": "gutisk 𐌲𐌿𐍄𐌹𐍃𐌺", "hch": "Wixárika", "hmn": "Hmoob 𖬌𖬣𖬵",
          "inh": "гӀалгӀай мотт", "khb": "ᦅᧄᦺᦑᦟᦹᧉ", "kut": "Ktunaxa", "kv": "коми кыв", "lis": "ꓡꓲ-ꓢꓴ",
          "lld": "ladin", "lut": "dxʷləšucid", "lzh": "文言",
          "mh": "kajin M̧ajeļ", "mid": "ࡓࡀࡈࡍࡀ", "mnc": "ᠮᠠᠨᠵᡠ ᡤᡳᠰᡠᠨ", "mnw": "ဘာသာမန်", "mul": "langues camerounaises", "mus": "Mvskoke", "nah": "nāhuatl",
          "nez": "nimipuutímt", "nnp": "𞋒𞋀𞋉𞋃𞋕", "ota": "لسان عثمانى", "otk": "𐱅𐰇𐰼𐰜",
          "ovd": "övdalsk", "peo": "Pārsa 𐎱𐎠𐎼𐎿", "pqm": "Wolastoqey latuwewakon",
          "rar": "Māori Kūki ʻĀirani", "rej": "baso Hejang", "rif": "Tarifit", "rhg": "Ruáingga 𐴌𐴗𐴥𐴝𐴙𐴚𐴒𐴙𐴝", "rsk": "руски язик", "sga": "ogam ᚑᚌᚐᚋ", "sgs": "žemaitiu kalba",
          "shs": "Secwepemctsín",
          "sjd": "кӣллт са̄мь кӣлл", "sje": "bidumsámegiella", "sjo": "ᠰᡞᠪᡝ ᡤᡞᠰᡠᠨ", "sju": "ubmejesámiengiälla",
          "sm": "gagana Sāmoa", "srb": "𑃐𑃚𑃝", "tdd": "ᥖᥭᥰ ᥘᥫᥴ",
          "tl": "Filipino", "ty": "reo Tahiti", "udm": "удмурт кыл", "uga": "ugrt 𐎜𐎂𐎗𐎚",
          "xal": "хальмг келн", "xsy": "SaiSiyat"}
# A language that is in another script in one country: keyboard code -> its own name there
NATIVE_IN = {"az-IR": "تۆرکجه", "sd-IN": "सिन्धी", "uz-AF": "اوزبیک", "fb-PH": "ᜉᜒᜎᜒᜉᜒᜈᜓ",
             "oy-SO": "𐒖𐒍 𐒈𐒝𐒑𐒛𐒐𐒘", "oi-CN": "ᡆᡕᡅᠷᠠᡑ", "nt-CA": "ᓇᑦᓯᓕᖕᒥᐅᑐᑦ", "nk-CA": "ᓄᓇᕕᒻᒥᐅᑎᑐᑦ",
             "me-ME": "црногорски", "ct-RO": "tatarşa", "cx-RU": "çăvaş çĕlhi", "bl-BY": "biełaruskaja",
             "pe-ID": "بهاسا ايندونيسيا", "cl-BG": "ⱄⰾⱁⰲⱑⱀⱐⱄⰽⱏ ⱗⰸⱏⰺⰽⱏ",
             "rv-HU": "𐲘𐳀𐳎𐳀𐳢", "gk-GE": "ⴕⴀⴐⴇⴓⴊⴈ", "mv-IN": "𑘦𑘨𑘰𑘙𑘲"}
# ISO 639-3 tag of a second layout -> the code CLDR names the language by.
CLDR_LANGUAGE = {"pol": "pl"}
# Keyboard code -> the CLDR locale whose own name for itself it uses.
OWN_NAME_LOCALE = {"rl": "sr_Latn", "uc": "uz_Cyrl", "ac": "az_Cyrl", "bc": "bs_Cyrl",
                   "mm": "mni_Mtei", "mj": "ms_Arab", "jh": "sat_Deva", "jk": "ks_Deva", "mb": "mni_Beng"}
# The private country code of a language without a country -> its CLDR territory (eo-001)
TERRITORY = {"XW": "001"}


def tags():
    """{"pz-PL": "pol-PL", ...}: the language tag of each keyboard code."""
    sets = json.loads((ROOT / "polyhost/res/lang_sets.json").read_text(encoding="utf-8"))
    return {f"{code[:2]}-{code[2:]}": tag for s in sets["sets"]
            for code, tag in zip(s["add"], s["tags"])}


def build():
    # (language, country): the middle part of a tag names a script or a layout
    pairs = {code: (tag.split("-")[0], tag.split("-")[-1]) for code, tag in tags().items()}
    languages = {code[:2]: CLDR_LANGUAGE.get(lang, lang) for code, (lang, _c) in pairs.items()}
    countries = sorted({country for _l, country in pairs.values()})
    ui = {}
    for entry in i18n.LANGUAGES:
        locale = Locale.parse(entry.code)
        ui[entry.code] = {
            "languages": {k: locale.languages[v] for k, v in sorted(languages.items())
                          if v in locale.languages},
            "countries": {c: locale.territories[TERRITORY.get(c, c)] for c in countries
                          if TERRITORY.get(c, c) in locale.territories}}
    ui["en"]["languages"].update({k: ENGLISH_LANGUAGES[v] for k, v in languages.items()
                                  if v in ENGLISH_LANGUAGES})
    ui["en"]["countries"].update(ENGLISH_COUNTRIES)
    native = {}
    for key, lang in sorted(languages.items()):
        try:
            # Locale(), not Locale.parse(): parse() reads "tl" as "fil", which names tl
            # "Tagalog" in place of the NATIVE name
            own = OWN_NAME_LOCALE.get(key)
            name = (Locale.parse(own) if own else Locale(lang)).languages.get(lang)
        except UnknownLocaleError:
            name = None
        name = name or NATIVE.get(lang)
        if not name:
            sys.exit(f"{key} ({lang}): CLDR has no own name for it. Add it to NATIVE.")
        native[key] = name
    return {"native": native | NATIVE_IN, "ui": ui}


#: Codes in CLDR's list of countries that are no country, or a test.
NO_COUNTRY = {"EU", "EZ", "QO", "UN", "XA", "XB", "ZZ"}


def build_tags():
    """"pairs": the tags in use, "la-VA". "native": a language's own name, for the search."""
    en = Locale("en")
    countries = {c: n for c, n in en.territories.items()
                 if len(c) == 2 and c.isalpha() and c not in NO_COUNTRY}
    languages = {c: n for c, n in en.languages.items() if c.isalpha() and len(c) <= 3
                 and c not in ("mul", "und", "zxx")} | ENGLISH_LANGUAGES
    languages |= {code: languages[of] for code, of in CLDR_LANGUAGE.items()}
    pairs = {f"{lang.replace('_', '-')}-{country}"
             for country, used in get_global("territory_languages").items()
             if country in countries for lang in used} | set(tags().values())
    pairs = sorted(t for t in pairs if TAG_RE.fullmatch(t) and t.split("-")[0] in languages)
    native = {}
    for lang in sorted({t.split("-")[0] for t in pairs}):
        try:
            name = Locale(lang).languages.get(lang)
        except UnknownLocaleError:
            name = None
        name = name or NATIVE.get(lang)
        if name and name != languages[lang]:
            native[lang] = name
    return {"languages": languages, "countries": {**countries, **ENGLISH_COUNTRIES},
            "scripts": dict(en.scripts), "pairs": pairs, "native": native}


def main():
    for out, found in ((OUT, build()), (TAGS_OUT, build_tags())):
        data = json.dumps(found, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
        out.write_text(data, encoding="utf-8", newline="\n")
        print(f"wrote {out.relative_to(ROOT)}, {len(data.encode())} bytes")


if __name__ == "__main__":
    main()
