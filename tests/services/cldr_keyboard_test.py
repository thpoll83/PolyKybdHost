"""Read CLDR Keyboard 3.0 files (services/cldr_keyboard.py)."""
import unittest

from polyhost.services import cldr_keyboard, user_lang_outputs, user_languages
from polyhost.services.user_languages import UserLanguageError


def _file(keys="", layers="", more="", form="iso", locale="mt"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE keyboard3 SYSTEM "../dtd/ldmlKeyboard3.dtd">
<keyboard3 xmlns="https://schemas.unicode.org/cldr/45/keyboard3" locale="{locale}" conformsTo="45">
  <info name="Test"/>
  <keys><import base="cldr" path="45/keys-Zyyy-punctuation.xml"/>{keys}</keys>
  {more}
  <layers formId="{form}">{layers}</layers>
</keyboard3>""".encode()


ROW1 = '<row keys="1 2 3 4 5 6 7 8 9 0 hyphen equal"/>'


class CldrKeyboardTest(unittest.TestCase):

    def _read(self, *args, **kwargs):
        found = cldr_keyboard.read(_file(*args, **kwargs))
        legends, outputs = user_lang_outputs.split(found.keys)      # the format takes it
        user_languages.encode(legends)
        user_lang_outputs.encode(outputs, legends)
        return found

    def test_levels_keys_and_escapes(self):
        found = self._read(
            r'<key id="c-dot" output="\u{10B}"/><key id="two" output="&#x9A8;&#x9BE;"/>',
            f'<layer modifiers="none"><row keys="c-dot 1 two"/><row keys="q"/></layer>'
            f'<layer modifiers="shift"><row keys="gap bang"/><row keys="Q"/></layer>'
            f'<layer modifiers="ctrl alt, altR"><row keys="gap at"/></layer>'
            f'<layer modifiers="altR shift"><row keys="gap bang"/></layer>'
            f'<layer modifiers="caps shift"><row keys="gap at bang"/></layer>')
        self.assertEqual((found.locale, found.name, found.left_out), ("mt", "Test", 2))
        self.assertEqual(found.keys["KC_GRAVE"],
                         {"normal": "ċ", "shift": "", "output": {"normal": "legend"}})
        self.assertEqual(found.keys["KC_1"],
                         {"normal": "1", "shift": "!", "altgr": "@", "shift_altgr": "!",
                          "output": dict.fromkeys(user_languages.LEVEL_NAMES[:2] + (
                              "altgr", "shift_altgr"), "legend")})
        self.assertEqual(found.keys["KC_2"]["normal"], "\u09A8\u09BE")
        self.assertEqual(found.keys["KC_Q"]["shift"], "Q")

    def test_every_way_to_write_shift_altgr(self):
        for modifiers in ("altR shift", "shift altR", "ctrl alt shift", "alt shift"):
            with self.subTest(modifiers):
                found = self._read("", f'<layer modifiers="{modifiers}"><row keys="at"/></layer>')
                self.assertEqual(found.keys["KC_GRAVE"], {
                    "shift": "", "shift_altgr": "@", "output": {"shift_altgr": "legend"}})

    def test_the_key_beside_enter_has_two_names(self):
        found = self._read("", '<layer modifiers="none"><row keys="1"/><row keys="q"/>'
                               '<row keys="a s d f g h j k l colon apos hash"/></layer>')
        self.assertEqual(found.keys["KC_BACKSLASH"]["normal"], "#")
        self.assertEqual(found.keys["KC_NONUS_HASH"]["normal"], "#")

    def test_dead_keys_come_from_the_rules(self):
        found = self._read(
            r'<key id="d-acute" output="\m{acute}"/><key id="d-dot" output="\m{dot}"/>'
            r'<key id="tilde2" output="~"/><key id="d-other" output="\m{other}"/>'
            r'<key id="d-none" output="\m{none}"/>',
            '<layer modifiers="none">'
            '<row keys="d-acute d-dot tilde2 d-other d-none"/></layer>',
            r"""<displays><display output="\m{none}" display="¨"/></displays>
            <variables><string id="ti" value="~"/><set id="v" value="a e A"/>
              <set id="acute" value="á é Á"/></variables>
            <transforms type="simple"><transformGroup>
              <transform from="\m{acute}($[v])" to="$[1:acute]"/>
              <transform from="\m{dot}i" to="ı"/>
              <transform from="\m{dot}($[v])" to="$1\u{0307}"/>
              <transform from="${ti}n" to="ñ"/>
              <transform from="\m{other}(a)" to="α"/>
            </transformGroup></transforms>""")
        keys = found.keys
        self.assertEqual(keys["KC_GRAVE"]["output"], {"normal": {"dead": "\u0301"}})
        self.assertEqual(keys["KC_1"]["output"], {"normal": {"dead": "\u0307"}})
        self.assertEqual(keys["KC_2"], {"normal": "~", "shift": "",
                                        "output": {"normal": {"dead": "\u0303"}}})
        self.assertNotIn("output", keys["KC_3"])
        self.assertEqual(found.no_accent, ["3"])
        # No rule at all (pt-t-k0-abnt2.xml): the accent the keycap shows.
        self.assertEqual(keys["KC_4"]["output"], {"normal": {"dead": "\u0308"}})
        self.assertEqual(found.rules, ["‹dot›i → ı", "‹other›(a) → α"])

    def test_a_mark_shows_the_glyph_with_a_circle(self):
        found = self._read(r'<key id="e" output="\u{0947}"/><key id="f" output="\u{093E}"/>',
                           '<layer modifiers="none"><row keys="e f"/></layer>',
                           r'<displays><display output="\u{093E}" display="◌\u{093E}"/></displays>')
        for key, mark in (("KC_GRAVE", "\u0947"), ("KC_1", "\u093E")):
            spec = found.keys[key]
            self.assertEqual(user_lang_outputs.typed_text(spec["normal"]), mark)
            self.assertEqual(spec["output"], {"normal": "legend"})

    def test_a_display_that_differs_from_the_output(self):
        found = self._read(r'<key id="nb" output="\u{202F}"/><key id="lot" output="abcd"/>',
                           '<layer modifiers="none"><row keys="nb lot"/></layer>',
                           r'<displays><display keyId="nb" display="nb"/></displays>')
        self.assertEqual(found.keys["KC_GRAVE"], {
            "normal": "nb", "shift": "", "output": {"normal": {"unicode": "\u202F"}}})
        self.assertEqual(found.too_long, ["1"])
        self.assertNotIn("output", found.keys["KC_1"])

    def test_the_layer_for_all_other_modifiers(self):
        found = self._read("", '<layer modifiers="other"><row keys="gap bang"/></layer>'
                               '<layer modifiers="none"><row keys="gap 1"/></layer>'
                               '<layer modifiers="altR"><row keys="gap at"/></layer>')
        spec = {k: v for k, v in found.keys["KC_1"].items() if k != "output"}
        self.assertEqual(spec, {"normal": "1", "shift": "!", "caps": "!", "altgr": "@",
                                "shift_altgr": "!"})
        self.assertEqual(found.left_out, 0)

    def test_an_accent_that_goes_before_the_one_of_the_letter(self):
        found = self._read(r'<key id="ced" output="\m{cedilla}"/>',
                           '<layer modifiers="none"><row keys="ced"/></layer>',
                           r"""<transforms type="simple"><transformGroup>
                             <transform from="\m{cedilla}á" to="á\u{0327}"/>
                           </transformGroup></transforms>""")
        self.assertEqual(found.keys["KC_GRAVE"]["output"], {"normal": {"dead": "\u0327"}})
        self.assertEqual(found.rules, [])

    def test_rules_that_the_keyboard_cannot_do_are_named(self):
        found = self._read("", '<layer modifiers="none"><row keys="1"/></layer>',
                           r"""<transforms type="backspace"><transformGroup>
                             <transform from="ab"/><transform from="cd" to="c"/>
                           </transformGroup></transforms>
                           <transforms type="simple"><transformGroup>
                             <transform from="\'\'" to="\u{323}"/>
                             <transform from="x($[v])\|" to="$1\u{301}"/>
                           </transformGroup></transforms>""")
        self.assertEqual(found.rules, ["'' → ◌\u0323", "x…| → …◌\u0301", "ab ⌫ →", "cd ⌫ → c"])

    def test_a_rule_counts_its_variables_once(self):
        layer = '<layer modifiers="none"><row keys="1"/></layer>'
        found = cldr_keyboard.read(_file("", layer, f"""
            <variables><string id="v" value="{'a' * 1500}"/></variables>
            <transforms type="simple"><transformGroup><transform from="${{v}}b" to="c"/>
            </transformGroup></transforms>"""))
        self.assertEqual(found.rules, ["a" * 1500 + "b → c"])

    def test_variables_that_double(self):
        layer = '<layer modifiers="none"><row keys="1"/></layer>'
        for first, again in (('<string id="v0" value="aaaaaaaa"/>',
                              '<string id="v{n}" value="${{v{m}}}${{v{m}}}"/>'),
                             ('<set id="v0" value="a a a a a a a a"/>',
                              '<set id="v{n}" value="$[v{m}] $[v{m}]"/>')):
            chain = first + "".join(again.format(n=n, m=n - 1) for n in range(1, 16))
            with self.subTest(first), self.assertRaisesRegex(UserLanguageError, "too long"):
                cldr_keyboard.read(_file("", layer, f"<variables>{chain}</variables>"))

    def test_files_that_are_refused(self):
        good = '<layer modifiers="none"><row keys="1"/></layer>'
        bad = {
            "touch screen": _file("", good, form="touch"),
            "not a CLDR": b"<keyboard locale='de'/>",
            "cannot be read": b"<keyboard3",
            "entities": b"<!DOCTYPE keyboard3 [<!ENTITY a 'aa'>]><keyboard3>&a;</keyboard3>",
            "imports": _file('<import base="cldr" path="45/../../../setup.py"/>', good),
            "imports ": _file('<import path="/etc/passwd"/>', good),
            "no keys": _file("", '<layer modifiers="none"><row keys="gap"/></layer>'),
            "cannot be read ": _file("", good, r"""<transforms type="simple"><transformGroup>
                <transform from="\u{110000}a" to="b"/></transformGroup></transforms>"""),
            "cannot be a legend": _file(r'<key id="tab" output="a"/>',
                                        '<layer modifiers="none"><row keys="tab"/></layer>',
                                        r'<displays><display keyId="tab" display="\u{9}"/></displays>'),
        }
        for text, data in bad.items():
            with self.subTest(text), self.assertRaisesRegex(UserLanguageError, text.strip()):
                cldr_keyboard.read(data)


if __name__ == "__main__":
    unittest.main()
