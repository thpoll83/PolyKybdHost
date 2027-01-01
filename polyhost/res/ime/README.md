# Word lists for Chinese

`polyhost/services/ime/chinese.py` reads them. `scripts/build_chinese_words.py` makes them and
describes the format.

| file | keys | from |
|---|---|---|
| `cn.txt.xz` | Pinyin to simplified characters | terra-pinyin, essay, OpenCC |
| `tw.txt.xz` | Zhuyin to traditional characters | terra-pinyin, essay, OpenCC |
| `cangjie.txt.xz` | Cangjie 5 codes to characters | cangjie5, essay |

- Rime data (terra-pinyin 0.0~git20230206, cangjie5 0.0~git20231211, essay 0.0~git20230204 from
  Debian): LGPL-3.0, by GONG Chen and Kunki Chiu, with data of Chewing (LGPL), OpenCC and the
  Android Pinyin IME (both Apache-2.0). https://github.com/rime
- OpenCC tables (opencc-python-reimplemented 0.1.7): Apache-2.0. https://github.com/BYVoid/OpenCC
