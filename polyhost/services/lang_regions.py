from polyhost.i18n import N_

# Country-code → display region for the language submenu grouping.
# Covers all ISO 3166-1 alpha-2 country codes so any future firmware language
# is automatically placed in the right submenu.  Only truly non-country codes
# (regional variants, custom codes, etc.) fall through to "Other".
# Key = 2-letter ISO country code (upper-case, matching lang[2:].upper()).

LANG_REGION = {
    # ── Americas ─────────────────────────────────────────────────────────────
    # North America
    "CA": "Americas", "GL": "Americas", "MX": "Americas", "PM": "Americas",
    "US": "Americas",
    # Caribbean
    "AG": "Americas", "AI": "Americas", "AN": "Americas", "AW": "Americas",
    "BB": "Americas", "BL": "Americas", "BM": "Americas", "BQ": "Americas",
    "BS": "Americas", "CU": "Americas", "CW": "Americas", "DM": "Americas",
    "DO": "Americas", "GD": "Americas", "GP": "Americas", "HT": "Americas",
    "JM": "Americas", "KN": "Americas", "KY": "Americas", "LC": "Americas",
    "MF": "Americas", "MQ": "Americas", "MS": "Americas", "PR": "Americas",
    "SX": "Americas", "TC": "Americas", "TT": "Americas", "VC": "Americas",
    "VG": "Americas", "VI": "Americas",
    # Central America
    "BZ": "Americas", "CR": "Americas", "GT": "Americas", "HN": "Americas",
    "NI": "Americas", "PA": "Americas", "SV": "Americas",
    # South America
    "AR": "Americas", "BO": "Americas", "BR": "Americas", "CL": "Americas",
    "CO": "Americas", "EC": "Americas", "FK": "Americas", "GF": "Americas",
    "GY": "Americas", "PE": "Americas", "PY": "Americas", "SR": "Americas",
    "UM": "Americas", "UY": "Americas", "VE": "Americas",

    # ── Europe ───────────────────────────────────────────────────────────────
    # Western
    "AD": "Europe", "AT": "Europe", "BE": "Europe", "CH": "Europe",
    "DE": "Europe", "FR": "Europe", "GB": "Europe", "GG": "Europe",
    "GI": "Europe", "IE": "Europe", "IM": "Europe", "JE": "Europe",
    "LI": "Europe", "LU": "Europe", "MC": "Europe", "NL": "Europe",
    "PT": "Europe",
    # Northern
    "AX": "Europe", "DK": "Europe", "EE": "Europe", "FI": "Europe",
    "FO": "Europe", "IS": "Europe", "LT": "Europe", "LV": "Europe",
    "NO": "Europe", "SE": "Europe", "SJ": "Europe",
    # Southern
    "AL": "Europe", "BA": "Europe", "CY": "Europe", "ES": "Europe",
    "GR": "Europe", "HR": "Europe", "IT": "Europe", "ME": "Europe",
    "MK": "Europe", "MT": "Europe", "RS": "Europe", "SI": "Europe",
    "SM": "Europe", "VA": "Europe", "XK": "Europe",
    # Eastern
    "BG": "Europe", "BY": "Europe", "CZ": "Europe", "HU": "Europe",
    "MD": "Europe", "PL": "Europe", "RO": "Europe", "RU": "Europe",
    "SK": "Europe", "UA": "Europe",

    # ── Middle East & Caucasus ───────────────────────────────────────────────
    # Caucasus
    "AM": "Middle East & Caucasus", "AZ": "Middle East & Caucasus",
    "GE": "Middle East & Caucasus",
    # Middle East
    "AE": "Middle East & Caucasus", "BH": "Middle East & Caucasus",
    "IL": "Middle East & Caucasus", "IQ": "Middle East & Caucasus",
    "IR": "Middle East & Caucasus", "JO": "Middle East & Caucasus",
    "KW": "Middle East & Caucasus", "LB": "Middle East & Caucasus",
    "OM": "Middle East & Caucasus", "PS": "Middle East & Caucasus",
    "QA": "Middle East & Caucasus", "SA": "Middle East & Caucasus",
    "SY": "Middle East & Caucasus", "TR": "Middle East & Caucasus",
    "YE": "Middle East & Caucasus",

    # ── Africa ───────────────────────────────────────────────────────────────
    # Northern
    "DZ": "Africa", "EG": "Africa", "EH": "Africa", "LY": "Africa",
    "MA": "Africa", "SD": "Africa", "TN": "Africa",
    # Western
    "BF": "Africa", "BJ": "Africa", "CI": "Africa", "CV": "Africa",
    "GH": "Africa", "GM": "Africa", "GN": "Africa", "GW": "Africa",
    "LR": "Africa", "ML": "Africa", "MR": "Africa", "NE": "Africa",
    "NG": "Africa", "SL": "Africa", "SN": "Africa", "ST": "Africa",
    "TG": "Africa",
    # Central
    "AO": "Africa", "CD": "Africa", "CF": "Africa", "CG": "Africa",
    "CM": "Africa", "GA": "Africa", "GQ": "Africa", "TD": "Africa",
    # Eastern
    "BI": "Africa", "DJ": "Africa", "ER": "Africa", "ET": "Africa",
    "IO": "Africa", "KE": "Africa", "KM": "Africa", "MG": "Africa",
    "MU": "Africa", "MW": "Africa", "MZ": "Africa", "RE": "Africa",
    "RW": "Africa", "SC": "Africa", "SH": "Africa", "SO": "Africa",
    "SS": "Africa", "TF": "Africa", "TZ": "Africa", "UG": "Africa",
    "YT": "Africa", "ZM": "Africa", "ZW": "Africa",
    # Southern
    "BW": "Africa", "LS": "Africa", "NA": "Africa", "SZ": "Africa",
    "ZA": "Africa",

    # ── Asia ─────────────────────────────────────────────────────────────────
    # Central
    "AF": "Asia", "KG": "Asia", "KZ": "Asia", "MN": "Asia",
    "TJ": "Asia", "TM": "Asia", "UZ": "Asia",
    # South
    "BD": "Asia", "BT": "Asia", "IN": "Asia", "LK": "Asia",
    "MV": "Asia", "NP": "Asia", "PK": "Asia",
    # East
    "CN": "Asia", "HK": "Asia", "JP": "Asia", "KP": "Asia",
    "KR": "Asia", "MO": "Asia", "TW": "Asia",
    # Southeast
    "BN": "Asia", "ID": "Asia", "KH": "Asia", "LA": "Asia",
    "MM": "Asia", "MY": "Asia", "PH": "Asia", "SG": "Asia",
    "TH": "Asia", "TL": "Asia", "VN": "Asia",

    # ── Oceania ──────────────────────────────────────────────────────────────
    "AS": "Oceania", "AU": "Oceania", "CC": "Oceania", "CK": "Oceania",
    "CX": "Oceania", "FJ": "Oceania", "FM": "Oceania", "GU": "Oceania",
    "HM": "Oceania", "KI": "Oceania", "MH": "Oceania", "MP": "Oceania",
    "NC": "Oceania", "NF": "Oceania", "NR": "Oceania", "NU": "Oceania",
    "NZ": "Oceania", "PF": "Oceania", "PG": "Oceania", "PN": "Oceania",
    "PW": "Oceania", "SB": "Oceania", "TK": "Oceania", "TO": "Oceania",
    "TV": "Oceania", "VU": "Oceania", "WF": "Oceania", "WS": "Oceania",
}

# Per-language overrides for languages whose geographic/cultural home differs
# from their ISO country code's continent. Key = the keyboard's 4-char language
# code (e.g. "hwUS"); checked before the country-based LANG_REGION lookup.
# Keep in sync with REGION_LANGS in qmk_firmware .../polykybd/keys_com/lang_layer.c.
LANG_REGION_OVERRIDE = {
    "hwUS": "Oceania",   # Hawaiian: US country code, but Polynesian
    "eoXW": "Europe",    # Esperanto (eo-001, the world): first published in Warsaw
}

# The second layout of a language and country, named so the two rows differ. And the script
# of a language that another country writes in another one, by its own name: people search it.
LAYOUT_VARIANTS = {"pz-PL": "QWERTZ", "rl-RS": "Latin", "tf-TR": "F",
                   "bp-BG": "Phonetic", "gp-GR": "Polytonic", "il-CA": "Latin",
                   "jw-ID": "Aksara Jawa", "mn-CN": "Bichig", "ff-GN": "Adlam",
                   "uc-UZ": "Cyrillic", "ac-AZ": "Cyrillic", "bc-BA": "Cyrillic",
                   "mm-IN": "Meetei Mayek", "mj-MY": "Jawi", "az-IR": "Arabic",
                   "jh-IN": "Devanagari", "jk-IN": "Devanagari", "sd-IN": "Devanagari",
                   "mb-IN": "Bangla", "uz-AF": "Arabic", "rh-MM": "Hanifi",
                   "hm-US": "Pahawh", "fb-PH": "Baybayin", "oy-SO": "Osmanya",
                   "oi-CN": "Todo", "nt-CA": "Nattilik",
                   "nk-CA": "Nunavik", "me-ME": "Cyrillic", "cx-RU": "Latin",
                   "bl-BY": "Latin", "pe-ID": "Pegon", "gc-IE": "Gaelic type",
                   "cl-BG": "Glagolitic", "rv-HU": "Old Hungarian", "gk-GE": "Khutsuri",
                   "pg-CN": "Phags-pa", "mv-IN": "Modi", "vq-AL": "Vithkuqi"}

# Languages whose "YY" names the OS KEYBOARD LAYOUT rather than a place. Their
# home country decides where they sort, which region they are listed under and
# which flag they show, so ja-US sits beside ja-JP under Asia with Japan's flag.
# Mirrored by FLAG_ALIAS in qmk_firmware .../polykybd/fonts/gen-lang-fonts.sh;
# lang/scripts/_gen_region_tables.py imports this map directly.
LANG_HOME_COUNTRY = {
    "jaUS": "JP",        # Japanese on a US (101-key) layout
}


# Languages whose flag is no country's flag. The firmware draws it in
# fonts/custom_flags.py (mirrored by CUSTOM_FLAG in qmk_firmware
# .../polykybd/fonts/gen-lang-fonts.sh), and the host shows
# res/flags/custom-<id>.png, made from the same drawing. The Amazigh flag of
# zg-MA is a regional flag (lang_flags.json): the host shows only national flags,
# so zg-MA shows Morocco and the host ships no Amazigh icon.
CUSTOM_FLAG = {
    "yiIL": "yi",        # Yiddish: two bars and a menorah
    "utSY": "ugaritic",      # a cuneiform sign on black; no state of today is theirs
    "opIR": "old-persian",
    "fkSE": "futhark",       # ᚠ, 𐌲 and the word ogam, for the same reason
    "gtUA": "gothic",
    "ogIE": "ogham",
    "eoXW": "esperanto",     # the green star; the language has no country
    # The scripts of the past of language set 19: a white letter on black
    "cuRU": "church-slavonic", "clBG": "glagolitic", "cpEG": "coptic", "otTR": "ottoman",
    "aeIR": "avestan", "okMN": "old-turkic", "rvHU": "old-hungarian", "ecIT": "old-italic",
    "gkGE": "khutsuri", "pgCN": "phags-pa", "mvIN": "modi", "vqAL": "vithkuqi",
}


def custom_flag(lang: str):
    """The drawn-flag id of a 4-char language code ("yiIL"), or None."""
    return CUSTOM_FLAG.get(lang)


def home_country(lang: str) -> str:
    """The country a 4-char language code ("jaJP") belongs to, upper case."""
    return LANG_HOME_COUNTRY.get(lang, lang[2:].upper())


def layout_note(lang: str) -> str:
    """The layout code a label shows after the flag, so ja-US and ja-JP stay
    tellable apart while both show Japan's flag. Empty for an ordinary language."""
    country = lang[2:].upper()
    return country if home_country(lang) != country else ""


def region_of(lang: str) -> str:
    """The tray submenu a 4-char language code is listed under."""
    return LANG_REGION_OVERRIDE.get(lang, LANG_REGION.get(home_country(lang), N_("Other")))

# The region names are submenu titles in the tray, translated where shown
# (`_(region)`); N_ only marks them for extraction, the values stay English
# because LANG_REGION maps to them.
LANG_REGION_ORDER = [
    N_("Americas"),
    N_("Europe"),
    N_("Middle East & Caucasus"),
    N_("Africa"),
    N_("Asia"),
    N_("Oceania"),
]
