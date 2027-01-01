"""The flags a user language can show (cmd 51 begin with a flag, protocol 53).

The keyboard stores the number of a built-in language and shows that language's flag, so a
choice is named by a built-in language code ("deDE"). Several languages share a country's
flag: choices() gives each flag once."""

from polyhost.services import regional_flags
from polyhost.services.lang_regions import custom_flag, home_country


def choices(builtin_codes, mask: int = 0) -> list[dict]:
    """[{"lang": "deDE", "country": "DE"}] for the national flags of the built-in languages,
    by country code, then [{"lang": "caES", "name": "Senyera"}] for the flags that are no
    country's. `mask`: the regional flags the keyboard may show here (cmd 54)."""
    all_flags = regional_flags.flags()
    regional = {f"{code[:2]}{code[3:]}" for f in all_flags for code in f.langs}
    countries, others = {}, {}
    for lang in builtin_codes:
        if not lang:
            continue
        shown = regional_flags.regional_flag_for(lang, mask, all_flags)
        drawn = shown.id if shown else custom_flag(lang)
        if drawn:
            others.setdefault(drawn, lang)
            continue
        pick = regional_flags.tray_flag(lang)
        country = pick[1] if pick else home_country(lang)
        # A language with a regional flag can show that one at another place: it stands for
        # its country only when no other language does.
        if country not in countries or (countries[country] in regional and lang not in regional):
            countries[country] = lang
    return ([{"lang": countries[c], "country": c} for c in sorted(countries)]
            + [{"lang": others[i], "name": NAMES.get(i) or i.replace("-", " ").title()}
               for i in sorted(others)])


#: Names of drawn flags whose id is not a name.
NAMES = {"yi": "Yiddish", "graubunden": "Graubünden", "gwenn-ha-du": "Gwenn-ha-du",
         "phags-pa": "Phags-pa"}
