"""The AltGr hint while Shift is held (oled_preview.altgr_hint) and the tuner's marks for
changed keys (gen_keycap_tuner.change_marks, to_check)."""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import gen_keycap_tuner as G  # noqa: E402
import oled_preview as op  # noqa: E402

A, E = op.ROW["KC_A"], op.ROW["KC_E"]


class _Lang:
    langs = ["xx-XX"]
    _os_name = "windows"

    def __init__(self, table, held=None, rest=None):
        self.shift_altgr = table
        self.altgr_held = held or {}
        self.rest_hints = rest or {}

    def var(self, li, row, var):
        return [0x101] if row in (A, E) else None


class HintTest(unittest.TestCase):
    L = _Lang({"xx-XX": {"windows": {"KC_A": [0x100], "KC_E": [], "KC_Q": [0x21]}}})

    def test_shift_shows_the_shift_altgr_character(self):
        self.assertEqual(op.altgr_hint(self.L, 0, A, True), [0x100])

    def test_at_rest_it_is_the_cell(self):
        self.assertEqual(op.altgr_hint(self.L, 0, A, False), [0x101])

    def test_nothing_typed_is_no_hint(self):
        self.assertIsNone(op.altgr_hint(self.L, 0, E, True))

    def test_a_key_without_a_hint_shows_it_too(self):
        q = op.ROW["KC_Q"]
        self.assertIsNone(op.altgr_hint(self.L, 0, q, False))
        self.assertEqual(op.altgr_hint(self.L, 0, q, True), [0x21])

    def test_altgr_held_has_it_in_the_corner(self):
        self.assertEqual(op.altgr_corner(self.L, 0, A), [0x100])
        self.assertEqual(op.altgr_corner(self.L, 0, op.ROW["KC_Q"]), [0x21])

    def test_altgr_held_shows_what_it_types_without_a_hint(self):
        q = op.ROW["KC_Q"]
        L = _Lang(self.L.shift_altgr, {"xx-XX": {"windows": {"KC_Q": [0x3C], "KC_A": [0x3D]}}})
        self.assertIsNone(op.altgr_hint(L, 0, q, False))
        self.assertEqual(op.altgr_legend(L, 0, q, False), [0x3C])
        self.assertEqual(op.altgr_legend(L, 0, A, False), [0x101])     # the cell has priority
        self.assertEqual(op.altgr_corner(L, 0, q), [0x21])

    def test_a_striped_hint_only_on_the_keys_of_the_firmware(self):
        q = op.ROW["KC_Q"]
        L = _Lang(self.L.shift_altgr, rest={"xx-XX": {"windows": ["KC_Q"]}})
        self.assertEqual(op.rest_hint(L, 0, q), [0x21])
        self.assertIsNone(op.rest_hint(L, 0, E))
        self.assertIsNone(op.rest_hint(self.L, 0, q))       # a firmware without the list
        L._os_name = "linux"
        self.assertIsNone(op.rest_hint(L, 0, q))

    def test_no_corner_with_the_character_of_the_legend(self):
        L = _Lang(self.L.shift_altgr, {"xx-XX": {"windows": {"KC_Q": [0x21]}}})
        self.assertIsNone(op.altgr_corner(L, 0, op.ROW["KC_Q"]))

    def test_no_corner_without_a_character_of_its_own(self):
        self.assertIsNone(op.altgr_corner(self.L, 0, E))
        self.assertIsNone(op.altgr_corner(_Lang({}), 0, A))

    def test_without_an_entry_the_cell_stays(self):
        self.assertEqual(op.altgr_hint(_Lang({}), 0, A, True), [0x101])


def cell(*glyph, esc=()):
    return {"esc": list(esc), "glyph": list(glyph), "sup": False}


OFF = {c: {v: {"H": 0, "V": 0} for v in ("small", "shift", "altgr")} for c in ("letter", "num", "sym")}


def data():
    return {"order": ["xx-XX"], "glyphs": {"97": {"w": 5}, "98": {"w": 5}}, "langs": {"xx-XX": {
        "keys": {"KC_A": {"base": cell(97), "shift": None, "altgr": cell(98)},
                 "KC_E": {"base": cell(97), "shift": None, "altgr": None}},
        "os": {}, "offsets": copy.deepcopy(OFF), "lv": {},
        "altgrhalf": {"letter": 1, "num": 0, "sym": 0}}}}


class MarksTest(unittest.TestCase):
    def marks(self, change):
        new = data()
        change(new, new["langs"]["xx-XX"])
        return G.change_marks(new, data())

    def test_nothing_changed(self):
        self.assertEqual(self.marks(lambda d, x: None), {})

    def test_a_changed_cell_on_every_system(self):
        m = self.marks(lambda d, x: x["keys"]["KC_E"].update(altgr=cell(98)))
        self.assertEqual(m["xx-XX"], {o: {"KC_E": "AltGr changed"} for o in G.LEVEL_OS})

    def test_an_os_cell_marks_only_that_system(self):
        m = self.marks(lambda d, x: x["os"].update(
            linux={"KC_A": {"base": cell(98), "ov": ["base"]}}))
        self.assertEqual(m["xx-XX"], {"linux": {"KC_A": "Base changed"}})

    def test_a_moved_hint_marks_only_keys_that_have_one(self):
        m = self.marks(lambda d, x: x["offsets"]["letter"]["altgr"].update(H=50))
        self.assertEqual(m["xx-XX"]["windows"], {"KC_A": "AltGr changed"})

    def test_a_new_small_glyph(self):
        m = self.marks(lambda d, x: d["glyphs"].update({str(op.HINT_FACE_BASE + 98): {"w": 3}}))
        self.assertEqual(m["xx-XX"]["windows"], {"KC_A": "AltGr changed"})

    def test_a_hint_with_the_shift_altgr_character(self):
        def level(altgr):
            return {"KC_A": {"a": altgr, "s": cell(98), "init": [False, True]}}
        # Tibetan on Windows: AltGr alone types nothing, so there is nothing to decide.
        m = self.marks(lambda d, x: x["lv"].update(linux=level(cell(97)), windows=level(None)))
        self.assertEqual(list(m["xx-XX"]), ["linux"])

    def test_a_new_layout(self):
        new, old = data(), data()
        old["langs"] = {}
        self.assertEqual(G.change_marks(new, old), {"xx-XX": "new"})


class ToCheckTest(unittest.TestCase):
    """The layouts of the tuner's "To check" row."""

    def check(self, **hints):
        """hints: the new AltGr character per layout."""
        new, old = data(), data()
        for d in (new, old):
            lang = d["langs"].pop("xx-XX")
            d["langs"], d["order"] = {c: copy.deepcopy(lang) for c in hints}, list(hints)
        for code, char in hints.items():
            new["langs"][code]["keys"]["KC_E"]["altgr"] = cell(ord(char)) if char else None
        return G.to_check(new, G.change_marks(new, old))

    def test_layouts_with_the_same_changes_are_one_entry(self):
        self.assertEqual(self.check(a="é", b="è", c="é"), [["a", "c"], ["b"]])

    def test_a_new_sign_or_a_removed_hint_is_no_entry(self):
        self.assertEqual(self.check(a="™", b=None), [])

    def test_different_base_legends_are_two_entries(self):
        new, old = data(), data()
        for d in (new, old):
            lang = d["langs"].pop("xx-XX")
            d["langs"], d["order"] = {c: copy.deepcopy(lang) for c in "abc"}, list("abc")
        for code, char in zip("abc", "xyx"):
            new["langs"][code]["keys"]["KC_A"]["base"] = cell(ord(char))
        self.assertEqual(G.to_check(new, G.change_marks(new, old)), [["a", "c"], ["b"]])

    def test_a_vowel_sign_on_the_dotted_circle_is_an_entry(self):
        new = data()
        new["langs"]["xx-XX"]["keys"]["KC_E"]["altgr"] = {
            **cell(0xE10E), "circ": True, "alt": {"glyph": [0x948], "tok": ""}}
        self.assertEqual(G.to_check(new, G.change_marks(new, data())), [["xx-XX"]])

    def test_a_changed_shift_legend_is_one(self):
        new = data()
        new["langs"]["xx-XX"]["keys"]["KC_A"]["base"] = cell(33)
        self.assertEqual(G.to_check(new, G.change_marks(new, data())), [["xx-XX"]])

    def test_a_hint_with_the_shift_altgr_character_alone_is_no_entry(self):
        new = data()
        new["langs"]["xx-XX"]["lv"]["linux"] = {
            "KC_A": {"a": cell(97), "s": cell(98), "init": [False, True]}}
        marks = G.change_marks(new, data())
        self.assertEqual(list(marks), ["xx-XX"])
        self.assertEqual(G.to_check(new, marks), [])


class NamesTest(unittest.TestCase):
    def test_every_layout_has_a_language_and_a_country(self):
        name = G.layout_names()
        self.assertEqual(name("es-MX"), "Spanish, Mexico")
        self.assertEqual(name("pz-PL"), "Polish QWERTZ, Poland")


class ChoicesTest(unittest.TestCase):
    def test_reference_characters_replace_those_of_the_file(self):
        old = {"xx-XX": {"windows": {"KC_A": {"altgr": "x", "shift_altgr": "X"}, "note": "n"},
                         "macos": {"KC_Q": {"altgr": "q", "shift_altgr": "Q"}}}}
        before = copy.deepcopy(old)
        new = G.with_typed(old, {"xx-XX": {"windows": {"KC_E": ("e", "")}}, "yy-YY": {"linux": {}}})
        self.assertEqual(new["xx-XX"]["windows"], {"note": "n", "KC_E": {"altgr": "e", "shift_altgr": ""}})
        self.assertEqual(new["xx-XX"]["macos"], old["xx-XX"]["macos"])
        self.assertEqual(new["yy-YY"], {"linux": {}})
        self.assertEqual(old, before)

    def test_a_missing_character_gets_a_box(self):
        el = lambda cp, miss: {"glyph": [cp], "miss": miss}
        langs = {"x": {"lv": {"linux": {"KC_A": {"a": el(0x41, []), "s": el(0x2BC, [0x2BC])},
                                        "KC_B": {"a": None, "s": None}}}}}
        glyphs = {"65": {"w": 1}}
        G.add_boxes(glyphs, langs, 40)
        self.assertEqual(glyphs["65"], {"w": 1})
        box = glyphs["700"]
        self.assertEqual(box["none"], 1)
        self.assertEqual(len(box["bits"]), box["w"] * box["cb"])
        self.assertNotIn("66", glyphs)


class OutputIsKeptTest(unittest.TestCase):
    """One run of the firmware's lang/shift_altgr.py takes about 7 seconds."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.keyboard = Path(folder.name)
        for name in ("lang/lut", "fonts", "dev/tools"):
            (self.keyboard / name).mkdir(parents=True)
        self.runs = self.keyboard / "runs.txt"
        self.script = self.keyboard / "lang" / "shift_altgr.py"
        self.script.write_text(
            "import sys, json\n"
            f"open({str(self.runs)!r}, 'a').write('x')\n"
            "print(json.dumps({'options': sys.argv[1:]}))\n", encoding="utf-8")

    def run_it(self, *options):
        table = op._run_shift_altgr(str(self.script), *options)
        self.assertEqual(table, {"options": list(options)})
        return table, len(self.runs.read_text())

    def test_the_same_files_need_one_run(self):
        table, runs = self.run_it("--rest")
        self.assertEqual(runs, 1)
        table["changed"] = 1                     # by a caller: the next one does not see it
        self.assertEqual(self.run_it("--rest")[1], 1)
        self.assertEqual(self.run_it("--held")[1], 2)
        self.assertEqual(self.run_it("--rest")[1], 2)

    def test_a_changed_file_needs_a_new_run(self):
        runs = self.run_it()[1]
        for name in ("lang/lut/de.yaml", "fonts/a.h", "dev/tools/b.py"):
            for text in ("new", "longer text"):
                with self.subTest(name, text=text):
                    (self.keyboard / name).write_text(text, encoding="utf-8")
                    runs += 1
                    self.assertEqual(self.run_it()[1], runs)
                    self.assertEqual(self.run_it()[1], runs)


if __name__ == "__main__":
    unittest.main()
