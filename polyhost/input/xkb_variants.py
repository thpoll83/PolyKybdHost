"""The xkb layout variant that types each PolyKybd language on Linux.

Windows and macOS select a layout by language, so Tatar, Bashkir and Russian are three
input sources there. xkb selects by country layout plus variant: Tatar is `ru(tt)`,
Bashkir is `ru(bak)`, Russian is plain `ru`. Matching on the country alone picks
whichever `ru` entry comes first. This table names the variant for each language whose
country layout is shared with another language or is a different script.

A language that is not listed here, or whose variant is not installed, falls back to
the country and compatibility matching in the helpers. Every variant below exists in
xkeyboard-config (`/usr/share/X11/xkb/symbols/<layout>`).

as-IN uses the Bengali InScript variant: xkb has no Assamese InScript layout (only the
phonetic `asm-kagapa`), and the firmware draws the two letters that differ (ৰ ৱ) only
on Windows. bn-BD uses the same variant: the default `bd` layout types another character than
the keycap on 32 keys. ks-IN uses the Windows Urdu variant: no xkb layout has the Kashmiri letters.
si-LK needs no entry: the default `lk` layout is the phonetic one its Linux legends follow.
km-KH, lo-LA, my-MM, dz-BT, dv-MV and nq-GN need none either: the default layout of
their country (kh, la, mm, bt, mv, gn) is the one for the language. So do tn-BW, bm-ML
and kb-DZ: the default `bw`, `ml` and `dz` layouts are Tswana, Bambara and Kabyle.

cg-ME needs none: the default `me` layout is the Latin one with ś and ź. Lower
Sorbian (ds-DE) uses `de(dsb_qwertz)`, the German QWERTZ base its legends follow,
not `de(dsb)` on a QWERTY base. pz-PL is Polish on the 214 QWERTZ layout, `pl(qwertz)`;
pl-PL is the default `pl` (Polish Programmers). rl-RS, tf-TR, bp-BG and gp-GR are the
second layouts of Serbian, Turkish, Bulgarian and Greek.

ar-DZ needs `dz(ar)`: the default `dz` layout is Kabyle in Latin letters. ar-TN uses
`ara(azerty)`, the layout that `dz(ar)` and the default `ma` (ar-MA) include: Arabic
letters with the French number row, as Windows Arabic (102) AZERTY. fr-CM needs
`cm(french)`, because the default `cm` is English. uz-UZ is Latin, the default `uz` is
Cyrillic. Samoan and Tongan have no xkb layout; `us(haw)` types their macrons and ʻ.

An empty variant names the default layout of ANOTHER country, for a language whose own
country's layout is a different script or arrangement: `et` is Ethiopic (om-ET is
Latin), `tz` is Swahili in Arabic script, `lk` Sinhala, `pk` Urdu, `my` Jawi, and `cd`
a layout of its own with accents on the number row. `ca` is Canadian French, so en-CA and cr-CA
(whose keycaps show the English layout) use `us`. Without the entry the country's
layout would be selected whenever it is installed.

ut-SY is Ugaritic, `ancient(uga)`, and gt-UA is Gothic, `ancient(got)`. og-IE is Ogham,
`ie(ogam)`. Their countries have layouts of their own: `sy` in Arabic, `ua` and `ie`.
mn-CN is the Mongolian script, `cn(mon_trad)`, and jw-ID the Javanese script, `id(javanese)`;
jv-ID is Javanese in Latin letters. ff-GN needs none: xkb has no Adlam layout.

sy-SY is Syriac, `sy(syc)`; ol-IN is Santali in Ol Chiki, `in(sat)`, mm-IN Manipuri in Meetei
Mayek, `in(mni)`, yk-RU Sakha, `ru(sah)`, and ac-AZ Azerbaijani in Cyrillic, `az(cyrillic)`.
bc-BA, Bosnian in Cyrillic, uses the Serbian `rs`: the `ba` layouts are all Latin. uc-UZ needs
`uz`, whose default is Cyrillic, mj-MY the default `my`, fa-AF the default `af` and ns-ZA the
default `za`. oz-US has no xkb layout.

lj-SE and aj-SE, Lule and Southern Sámi, use the one Sámi layout of Sweden, `se(smi)`; nj-FI and
tj-FI, Inari and Skolt Sámi, the one of Finland, `fi(smi)`. sa-IN, kq-IN, bx-IN, dg-IN and mq-IN
(Sanskrit, Konkani, Bodo, Dogri, Maithili) use the default `in`, which is Devanagari.

kv-RU, ma-RU, xl-RU and um-RU are Komi `ru(kom)`, Mari `ru(chm)`, Kalmyk `ru(xal)` and Udmurt
`ru(udm)`. ab-GE is Abkhaz, whose layout is in the Russian file: `ru(ab)`. az-IR is Azerbaijani in
Arabic script, `ir(azb)`. ih-RU (Ingush) and ht-HT (Haitian Creole) have no xkb layout.

cw-US, ci-US, mu-US, ap-US, np-US and ls-US (Choctaw, Chickasaw, Mvskoke, Western Apache, Nez
Perce, Lushootseed) have no xkb layout, and the default `us` is the closest one. mc-CA (Mi'kmaw)
and pq-CA (Wolastoqey) have none either; they use `us`, as cr-CA does.

gz-MD, ry-RS and zm-LT are Gagauz `md(gag)`, Pannonian Rusyn `rs(rue)` and Samogitian `lt(sgs)`.
eo-XW is Esperanto, `epo`. jh-IN, jk-IN and sd-IN (Santali, Kashmiri and Sindhi in Devanagari) use
the default `in`; mb-IN, Manipuri in Bengali script, uses the Bengali layout as bn-IN does. None of
the last three has a layout with all of its letters.

pj-SE and uj-SE, Pite and Ume Sámi, use `se(smi)` as Lule Sámi does. uz-AF is Uzbek in Arabic
script, `af(uz)`, and mw-MM is Mon, `mm(mnw)`. dj-RU (Kildin Sámi) and rh-MM (Rohingya) have no xkb
layout; the default `ru` is the closest one for Kildin Sámi.

hn-MM is Shan, `mm(shn)`, and lj-NO, Lule Sámi in Norway, uses `no(smi)` as Northern Sámi does. No
xkb layout has the script of lz-CN (Lisu), td-CN (Tai Nüa), tu-CN (Tai Lü), sb-IN (Sora), hm-US
(Hmong in Pahawh script) or wn-IN (Wancho).

fb-PH is Filipino in Baybayin, `ph(qwerty-bay)`. mz-CN (Manchu), xb-CN (Xibe) and oi-CN (Oirat in the
Todo script) are the layouts beside `cn(mon_trad)`. No xkb layout has the script of bu-ID (Buginese),
rj-ID (Rejang), md-IQ (Mandaic) or oy-SO (Somali in Osmanya).

kt-CA, sp-CA, cd-US and ax-US are Kutenai `ca(kut)`, Secwepemctsín `ca(shs)`, Coeur d'Alene `us(crd)`
and Atsina `us(ats)`. ld-IT is Ladin on the Italian keyboard, `it(lld)`; `it(lldde)` is the German one.
ov-SE is Elfdalian, `se(ovd)`, and ct-RO the Crimean Tatar of Dobruja, `ro(crh_dobruja)`. fx-TW are the
indigenous languages of Taiwan, `tw(indigenous)`, and xs-TW one of them, Saisiyat. me-ME, cx-RU, bl-BY,
pe-ID and gc-IE are the second script of Montenegrin, Chuvash, Belarusian, Indonesian and Irish. No xkb
layout has the letters of nt-CA and nk-CA (Inuktitut of Nattilik and Nunavik), oh-US (Chochenyo) or
wx-MX (Wixárika).

cu-RU (Church Slavonic), cl-BG (the same language in Glagolitic letters), cp-EG (Coptic), ot-TR (Ottoman
Turkish), ae-IR (Avestan), ok-MN (Old Turkic), rv-HU (Old Hungarian letters), mv-IN (Marathi in Modi
script) and vq-AL (Albanian in Vithkuqi letters) are scripts of the past. `tr(otkf)` and `tr(otf)` have
the order of the Turkish F keyboard, `hu(oldhun_sk_sh)` and `hu(oldhun_sk_sz)` the order of the Slovak
one. No xkb layout has the letters of ec-IT (Old Italic), gk-GE (the old Georgian letters) or pg-CN
(Phags-pa).

gh-GH is Ga, vn-GH Avatime, rf-MA Tarifit and mx-CM Mmuock, a Bamileke language. ag-CM is the
layout for all languages of Cameroon in Latin letters, `cm(qwerty)`; `cm(azerty)` and `cm(dvorak)`
have the same letters in another order. fr-TG (`tg`) and tz-DZ (`dz`) are found by their country.

ha-NG is left out on purpose: xkb `ng(hausa)` has no ɓ or ƙ, so it cannot type Hausa.
"""

#: PolyKybd language tag -> (xkb layout, xkb variant).
XKB_VARIANTS = {
    "tt-RU": ("ru", "tt"),
    "ba-RU": ("ru", "bak"),
    "ig-NG": ("ng", "igbo"),
    "yo-NG": ("ng", "yoruba"),
    "ak-GH": ("gh", "akan"),
    "ee-GH": ("gh", "ewe"),
    "ff-GH": ("gh", "fula"),
    "ki-KE": ("ke", "kik"),
    "bn-IN": ("in", "ben"),
    "ta-IN": ("in", "tam"),
    "te-IN": ("in", "tel"),
    "mr-IN": ("in", "marathi"),
    "gu-IN": ("in", "guj"),
    "pa-IN": ("in", "guru"),
    "kn-IN": ("in", "kan"),
    "ml-IN": ("in", "mal"),
    "or-IN": ("in", "ori"),
    "as-IN": ("in", "ben"),
    "bn-BD": ("in", "ben"),
    "ks-IN": ("in", "urd-winkeys"),
    "ur-PK": ("pk", "urd-nla"),
    "en-IN": ("in", "eng"),
    "bo-CN": ("cn", "tib"),
    "zg-MA": ("ma", "tifinagh"),
    "ps-AF": ("af", "ps"),
    "ku-IQ": ("iq", "ku_ara"),
    "ku-TR": ("tr", "ku"),
    "sd-PK": ("pk", "snd"),
    "ug-CN": ("cn", "ug"),
    "iu-CA": ("ca", "ike"),
    "se-NO": ("no", "smi"),
    "se-SE": ("se", "smi"),
    "se-FI": ("fi", "smi"),
    "gd-GB": ("gb", "gla"),
    "mi-NZ": ("nz", "mao"),
    "rr-CK": ("nz", "mao"),
    "oc-FR": ("fr", "oci"),
    "ds-DE": ("de", "dsb_qwertz"),
    "cb-PL": ("pl", "csb"),
    "sz-PL": ("pl", "szl"),
    "at-ES": ("es", "ast"),
    "fu-IT": ("it", "fur"),
    "sx-IT": ("it", "scn"),
    "ct-UA": ("ua", "crh"),
    "cv-RU": ("ru", "cv"),
    "os-RU": ("ru", "os_winkeys"),
    "fr-CH": ("ch", "fr"),
    "lb-LU": ("ch", "fr"),
    "pz-PL": ("pl", "qwertz"),
    "rl-RS": ("rs", "latin"),
    "tf-TR": ("tr", "f"),
    "bp-BG": ("bg", "phonetic"),
    "gp-GR": ("gr", "polytonic"),
    "hw-US": ("us", "haw"),
    "sm-WS": ("us", "haw"),
    "to-TO": ("us", "haw"),
    "ck-US": ("us", "chr"),
    "ar-DZ": ("dz", "ar"),
    "ar-TN": ("ara", "azerty"),
    "fr-CM": ("cm", "french"),
    "uz-UZ": ("uz", "latin"),
    "fr-CD": ("fr", ""),
    "ln-CD": ("fr", ""),
    "om-ET": ("us", ""),
    "sw-TZ": ("us", ""),
    "en-CA": ("us", ""),
    "cr-CA": ("us", ""),
    "mc-CA": ("us", ""),
    "pq-CA": ("us", ""),
    "en-LK": ("us", ""),
    "en-PK": ("us", ""),
    "ms-MY": ("us", ""),
    "ut-SY": ("ancient", "uga"),
    "gt-UA": ("ancient", "got"),
    "og-IE": ("ie", "ogam"),
    "mn-CN": ("cn", "mon_trad"),
    "jw-ID": ("id", "javanese"),
    "sy-SY": ("sy", "syc"),
    "ol-IN": ("in", "sat"),
    "mm-IN": ("in", "mni"),
    "yk-RU": ("ru", "sah"),
    "ac-AZ": ("az", "cyrillic"),
    "bc-BA": ("rs", ""),
    "lj-SE": ("se", "smi"),
    "aj-SE": ("se", "smi"),
    "nj-FI": ("fi", "smi"),
    "tj-FI": ("fi", "smi"),
    "kv-RU": ("ru", "kom"),
    "ma-RU": ("ru", "chm"),
    "xl-RU": ("ru", "xal"),
    "um-RU": ("ru", "udm"),
    "ab-GE": ("ru", "ab"),
    "az-IR": ("ir", "azb"),
    "mb-IN": ("in", "ben"),
    "gz-MD": ("md", "gag"),
    "ry-RS": ("rs", "rue"),
    "zm-LT": ("lt", "sgs"),
    "eo-XW": ("epo", ""),
    "pj-SE": ("se", "smi"),
    "uj-SE": ("se", "smi"),
    "uz-AF": ("af", "uz"),
    "mw-MM": ("mm", "mnw"),
    "hn-MM": ("mm", "shn"),
    "lj-NO": ("no", "smi"),
    "fb-PH": ("ph", "qwerty-bay"),
    "mz-CN": ("cn", "mon_trad_manchu"),
    "xb-CN": ("cn", "mon_trad_xibe"),
    "oi-CN": ("cn", "mon_trad_todo"),
    "kt-CA": ("ca", "kut"),
    "sp-CA": ("ca", "shs"),
    "cd-US": ("us", "crd"),
    "ax-US": ("us", "ats"),
    "ld-IT": ("it", "lld"),
    "ov-SE": ("se", "ovd"),
    "me-ME": ("me", "cyrillic"),
    "ct-RO": ("ro", "crh_dobruja"),
    "fx-TW": ("tw", "indigenous"),
    "xs-TW": ("tw", "saisiyat"),
    "cx-RU": ("ru", "cv_latin"),
    "bl-BY": ("by", "latin"),
    "pe-ID": ("id", "pegon-phonetic"),
    "gc-IE": ("ie", "CloGaelach"),
    "cu-RU": ("ru", "chu"),
    "cl-BG": ("pl", "glagolica"),
    "cp-EG": ("eg", "cop"),
    "ot-TR": ("tr", "ot"),
    "ae-IR": ("ancient", "ave"),
    "ok-MN": ("tr", "otk"),
    "rv-HU": ("hu", "oldhunlig"),
    "mv-IN": ("in", "modi-kagapa"),
    "vq-AL": ("al", "veqilharxhi"),
    "gh-GH": ("gh", "ga"),
    "vn-GH": ("gh", "avn"),
    "rf-MA": ("ma", "rif"),
    "mx-CM": ("cm", "mmuock"),
    "ag-CM": ("cm", "qwerty"),
}


def xkb_variant(lang: str, country: str):
    """The (layout, variant) pair for a PolyKybd language, or None."""
    return XKB_VARIANTS.get(f"{lang.lower()}-{country.upper()}")


def gnome_source_id(lang: str, country: str):
    """The GNOME input-source id ("ru+tt", or "us" without a variant) for a PolyKybd
    language, or None."""
    pair = xkb_variant(lang, country)
    if not pair:
        return None
    return f"{pair[0]}+{pair[1]}" if pair[1] else pair[0]
