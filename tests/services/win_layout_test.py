"""services/win_layout.py: the DLL, read back by a small model of Windows.
tests/input/win_install_test.py loads one on a real Windows."""
import struct
import unittest

from polyhost.services import builtin_layout, user_lang_outputs, win_layout
from polyhost.services.win_layout import BASE, CAPS, OPTION, SHIFT, SHIFT_OPTION, SPACE, generate

Q, W, E, A, Y, Z, ONE, QUOTE, HASH, O = 0x10, 0x11, 0x12, 0x1E, 0x15, 0x2C, 2, 0x28, 0x2B, 0x18
CAPS_SHIFT, CONTROL = 5, 6

# Keys that type another character with Caps Lock on macOS, which a Windows layout cannot hold.
# mc-CA: dead keys (˘ and ;, ˉ and /). Windows reads the row after a key for the accents or for the
# Caps Lock characters. Both characters are on another key too: Shift+, and AltGr+/.
# The others: Shift types several characters (३ and क्र on 3), and Caps Lock types the digit 3.
_SEVERAL = ("KC_3", "KC_4", "KC_5", "KC_6", "KC_7", "KC_8")
WITHOUT_CAPS = {"mc-CA": ("KC_SEMICOLON", "KC_SLASH"), "jk-IN": _SEVERAL, "sd-IN": _SEVERAL, "mb-IN": ("KC_1", *_SEVERAL)}
# Pahawh Hmong and Wancho: Caps Lock types Latin letters, and Windows has room for one UTF-16
# unit beside them. A character of these scripts has two.
LATIN_CAPS = ("hm-US", "wn-IN", "nt-CA")


def without_caps(tag, keys):
    if tag not in LATIN_CAPS:
        return WITHOUT_CAPS.get(tag, ())
    return [name for name, spec in keys.items()
            if name != "KC_NONUS_HASH" and spec.get("caps") not in (None, spec["normal"], spec["shift"])
            and max(user_lang_outputs.typed_text(spec["normal"] + spec["shift"])) > "\uffff"]


class Dll:
    """A layout DLL as win32k.sys reads it. Every address must be inside the section and be
    listed as a relocation."""

    def __init__(self, data, machine):
        self.data = data
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        magic, sections = struct.unpack_from("<4x HH", data, pe)
        assert magic == {"x64": 0x8664, "arm64": 0xAA64, "x86": 0x14C}[machine] and sections == 2
        wide = machine != "x86"
        self.base = struct.unpack_from("<Q", data, pe + 48)[0] if wide else \
            struct.unpack_from("<I", data, pe + 52)[0]
        table = pe + 24 + (240 if wide else 224)
        self.sections = [struct.unpack_from("<8sIIII", data, table + 40 * i) for i in range(2)]
        for _name, size, rva, raw, at in self.sections:
            assert size <= raw and at + raw <= len(data) and rva % 0x1000 == 0 and at % 0x200 == 0
        directories = pe + 24 + (112 if wide else 96)
        (export, _), (rel, rel_size) = (struct.unpack_from("<II", data, directories + 8 * i) for i in (0, 5))
        self.relocations = set()
        end = rel + rel_size
        while rel < end:
            page, size = self.read("<II", rel)
            for (entry,) in struct.iter_unpack("<H", self.bytes(rel + 8, size - 8)):
                if entry:
                    assert entry >> 12 == (10 if wide else 3)
                    self.relocations.add(page + (entry & 0xFFF))
            rel += size
        fields = self.read("<IIHHIIIIIII", export)
        assert fields[5:8] == (1, 1, 1)
        self.name = self.text8(fields[4])
        assert self.text8(self.read("<I", fields[9])[0]) == "KbdLayerDescriptor"
        code = self.read("<I", fields[8])[0]
        self.tables = {"x64": lambda: code + 7 + self.read("<i", code + 3)[0],
                       "x86": lambda: self.read("<I", code + 1)[0] - self.base,
                       "arm64": lambda: self.adr(code)}[machine]()

    def adr(self, code):
        word = self.read("<I", code)[0]
        return code + ((word >> 5 & 0x7FFFF) << 2 | word >> 29 & 3)

    def bytes(self, rva, n):
        for _name, size, start, _raw, at in self.sections:
            if start <= rva and rva + n <= start + size:
                return self.data[at + rva - start:at + rva - start + n]
        raise AssertionError(f"address {rva:#x} is outside the file")

    def read(self, form, rva):
        return struct.unpack(form, self.bytes(rva, struct.calcsize(form)))

    def text8(self, rva):
        out = b""
        while (c := self.bytes(rva + len(out), 1)) != b"\0":
            out += c
        return out.decode()

    def pointer(self, rva):
        value = self.read("<Q", rva)[0]
        if not value:
            return None
        assert rva in self.relocations, f"no relocation at {rva:#x}"
        return value - self.base


class Windows:
    """press((scan code, level), ...) -> the text."""

    def __init__(self, dll):
        self.dll, t = dll, dll.tables
        flags, longest, size = dll.read("<IBB", t + 80)
        self.altgr, version = flags & 0xFFFF, flags >> 16
        assert version == 1 and dll.read("<B", t + 56) == (0x77,)
        self.vk = [v & 0xFF for v in dll.read("<119H", dll.pointer(t + 48))]
        self.extended, at = {}, dll.pointer(t + 64)
        while (r := dll.read("<BxH", at))[0]:
            self.extended[r[0]] = r[1] & 0xFF
            at += 4
        self.keys, at = {}, dll.pointer(t + 8)
        while (table := dll.pointer(at)) is not None:
            columns, row = dll.read("<BB", at + 8)
            assert row == 2 + 2 * columns
            while (r := dll.read(f"<BB{columns}H", table))[0]:
                if r[0] == 0xFF:
                    last[1] = r[2:]
                elif r[0] in self.keys and self.keys[r[0]] is last:
                    last[2] = r[2:]
                elif r[0] not in self.keys:
                    last = self.keys[r[0]] = [r, None, None]
                table += row
            at += 16
        self.ligatures, at = {}, dll.pointer(t + 88)
        while at and (r := dll.read(f"<BxH{longest}H", at))[0]:
            self.ligatures[r[:2]] = struct.pack(f"<{longest}H", *r[2:]).decode("utf-16-le").rstrip("\uf000")
            at += size
        self.joined, at = {}, dll.pointer(t + 16)
        while (r := dll.read("<HHHH", at))[0]:
            self.joined[r[1], r[0]] = chr(r[2])
            at += 8
        modifiers = dll.pointer(t)
        count, *self.columns = dll.read("<H8B", modifiers + 8)
        assert count == 7

    def one(self, scan, level):
        vk = self.vk[scan]
        (_, attributes, *cells), dead, second = self.keys[vk]
        shift, control, alt = level in (SHIFT, SHIFT_OPTION, CAPS_SHIFT), \
            level in (OPTION, SHIFT_OPTION, CONTROL), level in (OPTION, SHIFT_OPTION)
        caps = level in (CAPS, CAPS_SHIFT)
        if caps and attributes & 1:
            shift = not shift
        if caps and attributes & 2:
            cells, dead = second, None
        column = self.columns[shift | control << 1 | alt << 2]
        cell = cells[column]
        if cell == 0xF001:
            return "dead", chr(dead[column])
        if cell == 0xF002:
            return self.ligatures[vk, column]
        return "" if cell == 0xF000 else chr(cell)

    def press(self, *keys):
        out, waiting = "", ""
        for key in keys:
            value = self.one(*key)
            if isinstance(value, tuple):
                if waiting:
                    out, waiting = out + waiting + value[1], ""
                else:
                    waiting = value[1]
            elif waiting:
                out += self.joined.get((ord(waiting), ord(value)), waiting + value) \
                    if len(value) == 1 else waiting + value
                waiting = ""
            else:
                out += value
        return out


class WinLayoutTest(unittest.TestCase):

    def _keys(self, keys, machine="x64", **more):
        layout = generate("la-VA", keys, **more)
        return Windows(Dll(layout.dll(machine), machine)), layout

    def test_legends_type_and_other_keys_stay_us(self):
        for machine in ("x64", "arm64", "x86"):
            with self.subTest(machine):
                keys, layout = self._keys({"KC_Q": {"normal": "ŧ", "altgr": "@", "output": "legend"},
                                           "KC_E": "x"}, machine)
                self.assertEqual([keys.press((Q, lv)) for lv in range(5)], ["ŧ", "Ŧ", "Ŧ", "@", ""])
                self.assertEqual([keys.press((E, BASE)), keys.press((W, CAPS)), keys.press((ONE, SHIFT)),
                                  keys.press((ONE, CAPS)), keys.press((SPACE, BASE))],
                                 ["e", "W", "!", "1", " "])
                self.assertEqual((layout.name, layout.base, layout.skipped),
                                 ("PolyKybd la-VA", "00000409", []))
                self.assertEqual(keys.dll.name, layout.file)
                self.assertRegex(layout.file, r"^pk[0-9a-f]{6}\.dll$")

    def test_shift_altgr(self):
        keys, layout = self._keys({
            "KC_E": {"altgr": "ę", "shift_altgr": "Ę", "output": "legend"},
            "KC_Q": {"output": {"shift_altgr": {"unicode": "abc"}}},
            "KC_1": {"output": {"shift_altgr": {"dead": "\u0301"}}},
            "KC_W": {"output": {"shift_altgr": {"remap": "KC_1", "mods": ["shift"]}}},
            "KC_A": {"output": {"shift_altgr": {"unicode": "😀😀😀"}}}})
        self.assertEqual([keys.press((E, lv)) for lv in range(5)], ["e", "E", "E", "ę", "Ę"])
        self.assertEqual([keys.press((Q, SHIFT_OPTION)), keys.press((W, SHIFT_OPTION)),
                          keys.press((ONE, SHIFT_OPTION), (E, BASE))], ["abc", "!", "é"])
        self.assertEqual(layout.skipped, [("KC_A", "shift_altgr", win_layout.TOO_LONG)])
        # Right Alt is AltGr when a character is on Shift+AltGr only.
        self.assertEqual(self._keys({"KC_Q": {"shift_altgr": "@", "output": "legend"}})[0].altgr, 1)

    def test_right_alt_stays_alt_without_a_character_on_it(self):
        self.assertEqual(self._keys({"KC_Q": {"normal": "ŧ", "output": "legend"}})[0].altgr, 0)
        self.assertEqual(self._keys({"KC_Q": {"altgr": "@", "output": "legend"}})[0].altgr, 1)

    def test_caps_lock_with_its_own_legend(self):
        keys, _ = self._keys({"KC_Q": {"normal": "q", "shift": "Q", "caps": "1", "output": "legend"},
                              "KC_W": {"normal": "2", "shift": "ě", "caps": "Ě", "output": "legend"}})
        self.assertEqual([keys.press((Q, lv)) for lv in (BASE, SHIFT, CAPS, CAPS_SHIFT)],
                         ["q", "Q", "1", "Q"])
        self.assertEqual([keys.press((W, lv)) for lv in (BASE, SHIFT, CAPS)], ["2", "ě", "Ě"])

    def test_dead_keys(self):
        keys, layout = self._keys({"KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}},
                                   "KC_1": {"output": {"normal": {"dead": "\u0302"}}}})
        acute = (QUOTE, BASE)
        for key, want in (((E, BASE), "é"), ((E, SHIFT), "É"), ((SPACE, BASE), "´"), (acute, "´´"),
                          ((Q, BASE), "´q"), ((ONE, BASE), "´^")):
            with self.subTest(want):
                self.assertEqual(keys.press(acute, key), want)
        self.assertEqual(keys.press((ONE, BASE), (O, BASE)), "ô")
        self.assertEqual(layout.expected[QUOTE, BASE], ("dead", "\u0301"))

    def test_several_characters_up_to_a_limit(self):
        keys, layout = self._keys({"KC_A": {"output": {
            "normal": {"unicode": "😀😀"}, "shift": {"unicode": "abc"}, "altgr": {"unicode": "😀😀😀"}}}})
        self.assertEqual([keys.press((A, lv)) for lv in (BASE, SHIFT, OPTION)], ["😀😀", "abc", ""])
        self.assertEqual(layout.skipped, [("KC_A", "altgr", win_layout.TOO_LONG)])

    def test_values_with_a_meaning_in_the_tables_are_left_out(self):
        # A description cannot have them (private use), a base layout could.
        for char in "\uf000\uf001\uf002":
            base = win_layout.us_keys() | {A: (char, "A", char, "", "")}
            keys, _ = self._keys({"KC_Q": {"normal": "ŧ", "output": "legend"}}, read=lambda _k: base)
            self.assertEqual([keys.press((A, lv)) for lv in (BASE, SHIFT, CAPS)], ["", "A", ""])

    def test_shortcuts_follow_the_keycap(self):
        keys, _ = self._keys({"KC_Y": {"normal": "z", "output": "legend"},
                              "KC_Z": {"normal": "y", "output": "legend"},
                              "KC_Q": {"normal": "й", "output": "legend"}})
        self.assertEqual([chr(keys.vk[k]) for k in (Y, Z, Q)], ["Z", "Y", "Q"])
        letters = [keys.vk[k] for k in win_layout._US]
        self.assertEqual(len(letters), len(set(letters)))
        self.assertEqual(keys.press((0x1A, CONTROL)), "\x1b")

    def test_the_other_keys_keep_their_function(self):
        keys, _ = self._keys({"KC_Q": {"normal": "ŧ", "output": "legend"}})
        enter, escape, backspace, tab, plus = 0x1C, 0x01, 0x0E, 0x0F, 0x4E
        for key, char, control in ((enter, "\r", "\n"), (escape, "\x1b", "\x1b"),
                                   (backspace, "\b", "\x7f"), (tab, "\t", ""), (plus, "+", "")):
            with self.subTest(key):
                self.assertEqual([keys.press((key, lv)) for lv in (BASE, SHIFT, CAPS, CONTROL)],
                                 [char, char, char, control])
        self.assertEqual((keys.vk[0x64], keys.vk[0x6E], keys.vk[0x76]), (0x7C, 0x86, 0x87))
        self.assertEqual({k: keys.extended[k] for k in (0x20, 0x22, 0x30, 0x48)},
                         {0x20: 0xAD, 0x22: 0xB3, 0x30: 0xAF, 0x48: 0x26})

    def test_an_output_on_enter_or_tab(self):
        keys, layout = self._keys({"KC_ENTER": {"output": {"normal": {"remap": "KC_A"}}},
                                   "KC_TAB": {"output": {"altgr": {"unicode": "x"}}}})
        self.assertEqual([keys.press((0x1C, lv)) for lv in (BASE, SHIFT, CONTROL)], ["a", "\r", "\n"])
        self.assertEqual([keys.press((0x0F, lv)) for lv in (BASE, SHIFT, OPTION)], ["\t", "\t", "x"])
        self.assertEqual((keys.vk[0x1C], keys.vk[A], layout.skipped), (0x0D, ord("A"), []))

    def test_the_text_names_the_contents(self):
        one, two = ({"KC_Q": {"normal": c, "output": "legend"}} for c in "ŧ@")
        self.assertEqual(generate("la-VA", one).text, generate("la-VA", one).text)
        self.assertNotEqual(generate("la-VA", one).text, generate("la-VA", two).text)
        self.assertNotEqual(generate("la-VA", one).text, generate("haw-US", one).text)

    def test_every_built_in_language_types_its_legends(self):
        for tag in builtin_layout._table().langs:
            with self.subTest(tag):
                keys = builtin_layout.keys(*tag.split("-"))
                layout = generate("builtin-" + tag, keys)
                # Baybayin and Old Italic have no legend on the two keys that are one.
                self.assertEqual(win_layout.SAME_KEY in {s[2] for s in layout.skipped},
                                 tag not in ("fb-PH", "ec-IT"))
                self.assertEqual({s for s in layout.skipped if s[2] != win_layout.SAME_KEY},
                                 {(key, "caps", win_layout.NO_CAPS) for key in without_caps(tag, keys)})
                windows = Windows(Dll(layout.dll("x64"), "x64"))
                for (code, level), want in layout.expected.items():
                    if isinstance(want, tuple):
                        self.assertEqual(windows.press((code, level), (SPACE, BASE)),
                                         win_layout.accent(want[1]))
                    else:
                        self.assertEqual(windows.press((code, level)), want)


if __name__ == "__main__":
    unittest.main()
