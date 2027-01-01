"""services/mac_layout.py: the .keylayout file, read back by a small model of macOS.
tests/input/mac_install_test.py loads one on a real Mac."""
import html
import re
import unittest

from polyhost.services import builtin_layout, mac_layout
from polyhost.services.mac_layout import (BASE, CAPS, COMMAND, CONTROL, OPTION, SHIFT, SHIFT_OPTION,
                                          generate)

A, E, Q, W, Y, Z, U, ONE, QUOTE, HASH = 0, 14, 12, 13, 16, 6, 32, 18, 39, 42


class Keylayout:
    """What a .keylayout types: press((code, level), ...)."""

    def __init__(self, text):
        def value(s):
            # XML 1.1 allows control characters as references; html.unescape() does not.
            return re.sub("&#x([0-9A-F]+);", lambda m: chr(int(m[1], 16)), s)
        self.text = text
        self.maps = [{int(k): (kind, value(v)) for k, kind, v in
                      re.findall(r'<key code="(\d+)" (output|action)="([^"]*)"/>', body)}
                     for body in re.findall(r"<keyMap index=.*?</keyMap>", text, re.S)]
        self.actions = {name: {state: (kind, value(v)) for state, kind, v in
                               re.findall(r'<when state="(\w+)" (output|next)="([^"]*)"/>', body)}
                        for name, body in re.findall(r'<action id="(\w+)">(.*?)</action>', text, re.S)}
        ends = text.partition("<terminators>")[2]
        self.ends = {s: value(v) for s, v in re.findall(r'<when state="(\w+)" output="([^"]*)"/>', ends)}

    def press(self, *keys):
        out, state = "", "none"
        for code, level in keys:
            kind, what = self.maps[level][code]
            whens = self.actions[what] if kind == "action" else {"none": ("output", what)}
            if state not in whens:
                out, state = out + self.ends.get(state, ""), "none"
            kind, what = whens[state]
            out, state = (out + what, "none") if kind == "output" else (out, what)
        return out


class MacLayoutTest(unittest.TestCase):

    def _keys(self, keys, **more):
        layout = generate("la-VA", keys, **more)
        return Keylayout(layout.text), layout

    def test_legends_type_and_other_keys_stay_us(self):
        keys, layout = self._keys({"KC_Q": {"normal": "ŧ", "altgr": "@", "output": "legend"},
                                   "KC_E": "x"})
        self.assertEqual([keys.press((Q, lv)) for lv in range(5)], ["ŧ", "Ŧ", "Ŧ", "@", ""])
        self.assertEqual([keys.press((E, BASE)), keys.press((W, CAPS)), keys.press((ONE, SHIFT))],
                         ["e", "W", "!"])
        self.assertEqual((layout.name, layout.base, layout.skipped), ("PolyKybd la-VA", "US", []))
        self.assertEqual((keys.press((mac_layout.SPACE, BASE)), keys.press((36, SHIFT)),
                          keys.press((83, BASE))), (" ", "\r", "1"))

    def test_shift_altgr(self):
        keys, layout = self._keys({
            "KC_E": {"altgr": "ę", "shift_altgr": "Ę", "output": "legend"},
            "KC_1": {"output": {"shift_altgr": {"dead": "\u0301"}}}})
        self.assertEqual([keys.press((E, lv)) for lv in range(5)], ["e", "E", "E", "ę", "Ę"])
        self.assertEqual(keys.press((ONE, SHIFT_OPTION), (E, BASE)), "é")
        self.assertEqual(layout.skipped, [])

    def test_every_table_has_every_key(self):
        keys, _ = self._keys({"KC_Q": {"normal": "ŧ", "output": "legend"}})
        self.assertEqual(len(keys.maps), 7)
        for table in keys.maps:
            self.assertEqual(set(table), set(mac_layout.CODES.values()) | set(mac_layout._FIXED))
        self.assertEqual(sorted(re.findall(r'mapIndex="(\d)"', keys.text)), list("0123456"))

    def test_shortcuts_and_control_characters(self):
        keys, _ = self._keys({"KC_Q": {"normal": "ŧ", "output": "legend"},
                              "KC_Y": {"normal": "z", "output": "legend"}})
        # Command: Q where the layout has another script, z where the keycap shows z.
        self.assertEqual((keys.press((Q, COMMAND)), keys.press((Y, COMMAND))), ("q", "z"))
        self.assertEqual((keys.press((Q, CONTROL)), keys.press((Y, CONTROL)), keys.press((33, CONTROL))),
                         ("\x11", "\x1a", "\x1b"))

    def test_dead_keys(self):
        keys, layout = self._keys({"KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}},
                                   "KC_1": {"output": {"normal": {"dead": "\u0302"}}},
                                   "KC_W": {"normal": "ш", "output": "legend"}})
        acute, hat = (QUOTE, BASE), (ONE, BASE)
        for pressed, want in ((((E, BASE),), "é"), (((E, SHIFT),), "É"), (((E, CAPS),), "É"),
                              (((mac_layout.SPACE, BASE),), "´"), ((acute,), "´´"),
                              (((Q, BASE),), "´q"), (((W, BASE),), "´ш"), ((hat, (E, BASE)), "´ê")):
            with self.subTest(want):
                self.assertEqual(keys.press(acute, *pressed), want)
        self.assertEqual(keys.press(hat, (mac_layout.SPACE, BASE)), "^")
        self.assertEqual(keys.press((E, BASE)), "e")
        self.assertEqual(layout.expected[QUOTE, BASE], ("dead", "\u0301"))

    def test_remaps_follow_the_base_layout(self):
        def read(name):
            self.assertEqual(name, "German")
            return mac_layout.us_keys() | {Y: ("z", "Z", "Z", "¡", "‡")}
        layout = generate("de-DE", {"KC_Z": {"output": {
            "normal": {"remap": "KC_Y"}, "shift": {"remap": "KC_Y", "mods": ["shift", "altgr"]},
            "altgr": {"remap": "KC_ENTER"}}}}, override=True, read=read)
        keys = Keylayout(layout.text)
        self.assertEqual([keys.press((Z, lv)) for lv in (BASE, SHIFT, OPTION)], ["z", "‡", "\r"])
        self.assertEqual(keys.press((Y, SHIFT_OPTION)), "‡")
        self.assertEqual(layout.base, "German")

    def test_an_output_on_enter(self):
        keys, layout = self._keys({"KC_ENTER": {"output": {"altgr": {"unicode": "x"}}}})
        self.assertEqual([keys.press((36, lv)) for lv in (BASE, SHIFT, CAPS, OPTION, COMMAND, CONTROL)],
                         ["\r", "\r", "\r", "x", "\r", "\r"])
        self.assertEqual(layout.text.count('<key code="36" '), 7)          # once in each table

    def test_one_key_for_two_of_ours(self):
        _, layout = self._keys({"KC_BACKSLASH": {"normal": "x", "output": "legend"},
                                "KC_NONUS_HASH": {"normal": "y", "output": "legend"}})
        self.assertEqual({s[0] for s in layout.skipped}, {"KC_NONUS_HASH"})
        self.assertEqual(layout.expected[HASH, BASE], "x")

    def test_long_output(self):
        keys, _ = self._keys({"KC_A": {"output": {"normal": {"unicode": "😀😀😀"}}}})
        self.assertEqual(keys.press((A, BASE)), "😀😀😀")
        self.assertIn('maxout="6"', keys.text)

    def test_every_built_in_language_types_its_legends(self):
        for tag in builtin_layout._table().langs:
            with self.subTest(tag):
                layout = generate("builtin-" + tag, builtin_layout.keys(*tag.split("-")))
                # Baybayin and Old Italic have no legend on the two keys that macOS sees as one.
                self.assertEqual({s[2] for s in layout.skipped},
                                 set() if tag in ("fb-PH", "ec-IT") else {mac_layout.SAME_KEY})
                keys = Keylayout(layout.text)
                for (code, level), want in layout.expected.items():
                    if isinstance(want, tuple):
                        self.assertEqual(keys.press((code, level), (mac_layout.SPACE, BASE)),
                                         mac_layout.spacing(want[1]))
                    else:
                        self.assertEqual(keys.press((code, level)), want)

    def test_the_text_is_xml(self):
        from xml.etree import ElementTree
        text = generate("la-VA", {"KC_Q": {"normal": "<", "shift": "&", "output": "legend"},
                                  "KC_1": {"output": {"normal": {"dead": "\u0301"}}}}).text
        # The parser knows XML 1.0 only, which has no control characters.
        text = re.sub(r"&#x00[01][0-9A-F];", "", text).replace('version="1.1"', 'version="1.0"')
        root = ElementTree.fromstring(text.encode())
        self.assertEqual(root.attrib["group"], "126")
        self.assertTrue(-32768 <= int(root.attrib["id"]) < 0)
        self.assertEqual(html.unescape(root.attrib["name"]), "PolyKybd la-VA")


if __name__ == "__main__":
    unittest.main()
