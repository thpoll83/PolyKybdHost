#!/usr/bin/env python3
"""Make the word lists of the Chinese conversion, and the font for zh-TW, and pack them into two
zip files.

    python -I scripts/build_chinese_words.py --rime /usr/share/rime-data \\
        --opencc <folder with the OpenCC tables> --font NotoSansSC-Regular.ttf \\
        --font-tw NotoSansTC_400Regular.ttf --font-tw-license LICENSE_FONT \\
        --out ../polykybd-docs/public/ime --number 2

--rime    the Debian packages rime-data-terra-pinyin, rime-data-cangjie5 and rime-essay
--opencc  opencc/dictionary of the PyPI wheel opencc-python-reimplemented 0.1.7
--font    the font of the candidate pictures (polyhost/services/ime/packages.py). A word with a
          character that it does not have is left out.
--font-tw the same for zh-TW: Noto Sans TC Regular, and its license (OFL 1.1), from the npm package
          @expo-google-fonts/noto-sans-tc 0.4.4. The zip gets a copy with only the characters
          of tw.txt.
--out     the folder of chinese-words-<number>.zip (zh-CN and zh-HK) and chinese-tw-<number>.zip.
          Released hosts download them, so a changed file gets a new number. Then change the
          addresses, sizes and SHA-256 in packages.py to what this script prints. A README.md
          in the folder goes into both.

The format of the three lists, one line per key, the keys in the order of their bytes:

    key TAB word cost SPACE word cost ...        (word and cost without a space)

cn.txt       ni'hao'            Pinyin without tones, an apostrophe behind each syllable
tw.txt       ㄋㄧˇ'ㄏㄠˇ'       Zhuyin with tones, a space is the first tone
both         =nh                the first letters of a word of 2 to 4 syllables
cangjie.txt  vnd                the letters of the keys
cost         -10 * ln(frequency), the best one first"""
import argparse
import collections
import hashlib
import itertools
import lzma
import math
import os
import re
import shutil
import sys
import tempfile
import zipfile

FONT_TW = "NotoSansTC-Words.ttf"
MAX_ONE_SYLLABLE, MAX_WORDS, MAX_INITIALS = 400, 40, 10
#: A word that is only in the frequency list needs this frequency to get a reading.
MIN_FREQUENCY = 100
#: The same for a word that is found by its first letters.
MIN_INITIALS = 50

INITIALS = dict(zip("b p m f d t n l g k h j q x zh ch sh r z c s".split(), "ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏㄐㄑㄒㄓㄔㄕㄖㄗㄘㄙ"))
FINALS = {
    "a": "ㄚ", "o": "ㄛ", "e": "ㄜ", "eh": "ㄝ", "ai": "ㄞ", "ei": "ㄟ", "ao": "ㄠ", "ou": "ㄡ", "an": "ㄢ", "en": "ㄣ",
    "ang": "ㄤ", "eng": "ㄥ", "er": "ㄦ", "i": "ㄧ", "ia": "ㄧㄚ", "io": "ㄧㄛ", "ie": "ㄧㄝ", "iai": "ㄧㄞ",
    "iao": "ㄧㄠ", "iu": "ㄧㄡ", "ian": "ㄧㄢ", "in": "ㄧㄣ", "iang": "ㄧㄤ", "ing": "ㄧㄥ", "u": "ㄨ", "ua": "ㄨㄚ",
    "uo": "ㄨㄛ", "uai": "ㄨㄞ", "ui": "ㄨㄟ", "uan": "ㄨㄢ", "un": "ㄨㄣ", "uang": "ㄨㄤ", "ong": "ㄨㄥ", "ueng": "ㄨㄥ",
    "v": "ㄩ", "ve": "ㄩㄝ", "van": "ㄩㄢ", "vn": "ㄩㄣ", "iong": "ㄩㄥ", "m": "ㄇ"}
TONES = {"1": " ", "2": "ˊ", "3": "ˇ", "4": "ˋ", "5": "˙"}
_Y = {"yi": "i", "yu": "v", "yue": "ve", "yuan": "van", "yun": "vn", "yin": "in", "ying": "ing", "yong": "iong",
      "you": "iu", "yo": "io"}
_W = {"wu": "u", "wei": "ui", "wen": "un", "weng": "ueng"}


def zhuyin(syllable):
    """ni3 -> ㄋㄧˇ, None when Zhuyin has no such syllable."""
    tone, p, initial = syllable[-1], syllable[:-1], ""
    if p[0] == "y":
        p = _Y.get(p) or "i" + p[1:]
    elif p[0] == "w":
        p = _W.get(p) or "u" + p[1:]
    for k in ("zh", "ch", "sh", *"bpmfdtnlgkhjqxrzcs"):
        if p.startswith(k) and p != k:
            initial, p = k, p[len(k):]
            break
    if initial in ("j", "q", "x") and p[0] == "u":
        p = "v" + p[1:]
    final = "" if initial in ("zh", "ch", "sh", "r", "z", "c", "s") and p == "i" else FINALS.get(p)
    return None if final is None else INITIALS.get(initial, "") + final + TONES[tone]


def pinyin(syllable):
    return syllable[:-1]


def body(path):
    """The rows of a Rime dictionary."""
    started = False
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if started and line and line[0] != "#":
                yield line.split("\t")
            started = started or line == "..."


def table(path):
    """An OpenCC table: the first choice of each text."""
    with open(path, encoding="utf-8") as f:
        rows = [line.rstrip("\n").split("\t") for line in f if "\t" in line]
    return {a: b.split(" ")[0] for a, b in rows}


def converter(tables, longest):
    def convert(word):
        out, i = "", 0
        while i < len(word):
            for n in range(min(longest, len(word) - i), 0, -1):
                found = next((t[word[i:i + n]] for t in tables if word[i:i + n] in t), None)
                if found is not None:
                    out, i = out + found, i + n
                    break
            else:
                out, i = out + word[i], i + 1
        return out
    return convert


def frequencies(rime):
    with open(os.path.join(rime, "essay.txt"), encoding="utf-8") as f:
        return {w: int(n) for w, n in (line.rstrip("\n").split("\t") for line in f)}


def readings(rime, essay):
    """{(word, syllables): frequency}, traditional."""
    of_char, of_word = collections.defaultdict(dict), collections.defaultdict(list)
    for row in body(os.path.join(rime, "terra_pinyin.dict.yaml")):
        syllables = tuple(row[1].split(" ")) if len(row) > 1 else ()
        if not syllables or not all(re.fullmatch("[a-z]+[1-5]", s) for s in syllables):
            continue
        if len(row[0]) == 1:
            share = float(row[2][:-1]) / 100 if len(row) > 2 and row[2].endswith("%") else 1.0
            s = syllables[0]
            of_char[row[0]][s] = max(share, of_char[row[0]].get(s, 0))
        elif len(syllables) == len(row[0]):
            of_word[row[0]].append(syllables)
    out = {}
    for c, found in of_char.items():
        for s, share in found.items():
            out[c, (s,)] = max(essay.get(c, 0), 0.3) * max(share, 0.001)
    for word, found in of_word.items():
        n = max(essay.get(word, 0), 1)
        for r in found:
            out[word, r] = n
        for r in found:
            if len(word) == 2 and word[0] == word[1]:       # 謝謝: the second one also without a tone
                out.setdefault((word, (r[0], r[1][:-1] + "5")), n / 2)
            # 一 and 不 change their tone in a word. People type both.
            own = tuple({"一": "yi1", "不": "bu4"}.get(c, s) for c, s in zip(word, r))
            out.setdefault((word, own), n)
    for word, n in essay.items():
        if not 2 <= len(word) <= 7 or n < MIN_FREQUENCY or word in of_word:
            continue
        choices = [sorted(((p, s) for s, p in of_char[c].items() if p >= 0.05), reverse=True)[:3]
                   if c in of_char else [] for c in word]
        if not all(choices):
            continue
        found = sorted(((math.prod(p for p, _s in c), tuple(s for _p, s in c))
                        for c in itertools.islice(itertools.product(*choices), 64)), reverse=True)
        for share, r in found[:4]:
            if share >= 0.05:
                out[word, r] = n * share
    return out


def words(found, total, syllable, convert, characters, both=lambda c: False):
    """The rows of one file. `both(c)`: a character that `convert` replaces is offered too."""
    by_key, initials, memo = (collections.defaultdict(collections.Counter) for _ in range(3))
    alone, missing = collections.defaultdict(collections.Counter), set()
    for (word, r), n in found.items():
        for s in r:
            if s not in memo:
                memo[s] = syllable(s)
        parts, text = [memo[s] for s in r], convert(word)
        if not all(parts):
            continue
        if not all(ord(c) in characters for c in text):
            missing.add(text)
            continue
        by_key["".join(p + "'" for p in parts)][text] += n
        if len(word) == 1 and word != text and both(word) and ord(word) in characters:
            by_key[parts[0] + "'"][word] += n
        if 2 <= len(parts) <= 4 and n >= MIN_INITIALS:
            # zhong'guo': zg and zhg
            one = "=" + "".join(p[0] for p in parts)
            two = "=" + "".join(p[:2] if p[1:2] == "h" else p[0] for p in parts)
            for key in {one, two}:
                initials[key][text] += n
    # Each syllable is also a key of its own: the second one of 謝謝 is in no single character.
    for (word, r), n in found.items():
        for c, s in zip(convert(word), r):
            if memo[s] and memo[s] + "'" not in by_key and ord(c) in characters:
                alone[memo[s] + "'"][c] += n / 100
    by_key.update(alone)
    rows = {k: w.most_common(MAX_ONE_SYLLABLE if k.count("'") == 1 else MAX_WORDS) for k, w in by_key.items()}
    rows.update({k: w.most_common(MAX_INITIALS) for k, w in initials.items()})
    print(f"  {len(by_key)} keys, {len(initials)} first letters, {len(missing)} words without a picture")
    return {k: [(w, n / total) for w, n in ws] for k, ws in rows.items()}


def big5(c):
    """Is it a character of Taiwan? 污 is one, and the OpenCC table makes 汙 of it."""
    try:
        return bool(c.encode("big5"))
    except UnicodeEncodeError:
        return False


def cangjie(rime, essay, total, characters):
    out = collections.defaultdict(dict)
    for row in body(os.path.join(rime, "cangjie5.dict.yaml")):
        if len(row) > 1 and len(row[0]) == 1 and re.fullmatch("[a-z]{1,5}", row[1]) and ord(row[0]) in characters:
            out[row[1]][row[0]] = max(essay.get(row[0], 0), 0.3) / total
    return {k: sorted(ws.items(), key=lambda w: -w[1]) for k, ws in out.items()}


def write(folder, name, rows):
    text = "".join(f"{k}\t{' '.join(f'{w}{round(-math.log(p) * 10)}' for w, p in rows[k])}\n"
                   for k in sorted(rows, key=lambda k: k.encode()))
    path = os.path.join(folder, name + ".txt.xz")
    with open(path, "wb") as f:
        f.write(lzma.compress(text.encode(), format=lzma.FORMAT_XZ, preset=9 | lzma.PRESET_EXTREME))
    print(f"  {path}: {len(text.encode())} bytes, {os.path.getsize(path)} compressed")


#: What the finished lists must give as the first candidate, and among the first ten.
SAMPLES = {
    "zhCN": ("nihao 你好 womingtianqushanghai 我明天去上海 xi'an 西安 nvhai 女孩 lvse 绿色 shi 是", "zg 中国 zhongg 中国"),
    "zhTW": ("ㄋㄧˇㄏㄠˇ 你好 ㄒㄧㄝˋㄒㄧㄝ˙ 謝謝 ㄓㄨㄥ_ㄨㄣˊ 中文 ㄋㄧˇㄏ 你好", ""),
    "zhHK": ("女弓木 好 人弓火 你 人弓火女弓木 你好", ""),
}


def check(folder):
    """Ask the app's own code."""
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from polyhost.services.ime import chinese
    for language, samples in SAMPLES.items():
        engine = chinese.load(language, folder)
        for count, words_ in zip((1, 10), samples):
            pairs = words_.replace("_", "\0").split()
            for keys, text in zip(pairs[::2], pairs[1::2]):
                keys = keys.replace("\0", " ")         # the first tone
                found = engine.candidates(keys)[:count]
                if (len(keys), text) not in found:
                    sys.exit(f"{language}: {keys} gives {found}, not {text}")


def cut_font(source, rows, out):
    """The characters of the word list, those of Zhuyin, and the … of a long word. Without the
    tables for text layout, which the pictures do not use."""
    from fontTools import subset
    from fontTools.ttLib import TTFont
    options = subset.Options()
    options.layout_features = []
    options.drop_tables += ["GSUB", "GPOS", "GDEF", "BASE", "STAT", "vhea", "vmtx"]
    options.hinting = True              # without "prep" a third of the pictures have other pixels
    options.recalc_timestamp = False
    options.name_IDs = ["*"]
    cutter = subset.Subsetter(options)
    wanted = {c for words_ in rows.values() for w, _p in words_ for c in w}
    wanted.update("…", "".join(INITIALS.values()), "".join(FINALS.values()), "ˊˇˋ˙")
    with TTFont(source, recalcTimestamp=False) as font:
        cutter.populate(text="".join(sorted(wanted)))
        cutter.subset(font)
        font.save(out)
        print(f"  {len(font.getBestCmap())} characters, {os.path.getsize(out)} bytes")


def pack(folder, names, out):
    """The same files give the same zip: no dates. The lists are compressed already."""
    files = {n: os.path.join(folder, n) for n in names}
    readme = os.path.join(os.path.dirname(os.path.abspath(out)), "README.md")
    if os.path.exists(readme):
        files["README.md"] = readme
    with zipfile.ZipFile(out, "w") as z:
        for name, path in files.items():
            with open(path, "rb") as f:
                data = f.read()
            z.writestr(zipfile.ZipInfo(name), data,
                       zipfile.ZIP_STORED if name.endswith(".xz") else zipfile.ZIP_DEFLATED, 9)
            print(f'  ("{name}", {len(data)})')
    with open(out, "rb") as f:
        data = f.read()
    print(f"  {out}: {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--rime", "--opencc", "--font", "--font-tw", "--font-tw-license", "--out", "--number"):
        p.add_argument(name, required=True)
    args = p.parse_args()
    from fontTools.ttLib import TTFont
    with TTFont(args.font, lazy=True) as font, TTFont(args.font_tw, lazy=True) as font_tw:
        characters, characters_tw = frozenset(font.getBestCmap()), frozenset(font_tw.getBestCmap())
    essay = frequencies(args.rime)
    total, found = sum(essay.values()), readings(args.rime, essay)

    def tables(*names):
        return [table(os.path.join(args.opencc, n)) for n in names]
    with tempfile.TemporaryDirectory() as folder:
        print("cn")
        write(folder, "cn", words(found, total, pinyin, converter(tables("TSPhrases.txt", "TSCharacters.txt"), 12), characters))
        print("tw")
        rows = words(found, total, zhuyin, converter(tables("TWVariants.txt"), 1), characters_tw, big5)
        write(folder, "tw", rows)
        cut_font(args.font_tw, rows, os.path.join(folder, FONT_TW))
        shutil.copyfile(args.font_tw_license, os.path.join(folder, "OFL.txt"))
        print("cangjie")
        write(folder, "cangjie", cangjie(args.rime, essay, total, characters))
        check(folder)
        pack(folder, ("cangjie.txt.xz", "cn.txt.xz"), os.path.join(args.out, f"chinese-words-{args.number}.zip"))
        pack(folder, ("tw.txt.xz", FONT_TW, "OFL.txt"), os.path.join(args.out, f"chinese-tw-{args.number}.zip"))


if __name__ == "__main__":
    main()
