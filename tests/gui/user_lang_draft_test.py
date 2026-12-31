"""The custom language being edited (gui/user_lang_draft.py). No Qt."""
import unittest

from polyhost.gui.user_lang_draft import Draft
from polyhost.services import user_languages


class DraftTest(unittest.TestCase):

    def test_the_shift_legend_follows_the_normal_one_until_it_is_changed(self):
        draft = Draft()
        draft.set_legend("KC_Q", "normal", "a")
        draft.set_legend("KC_Q", "normal", "é")
        self.assertEqual(draft.legend("KC_Q", "shift"), "É")
        draft.set_legend("KC_Q", "shift", "!")
        draft.set_legend("KC_Q", "normal", "b")
        self.assertEqual(draft.legend("KC_Q", "shift"), "!")
        draft.set_legend("KC_Q", "shift", "")
        stored = user_languages.decode(user_languages.encode(
            {k: {v: t for v, t in spec.items() if v != "output"}
             for k, spec in draft.description().items()}))
        self.assertEqual(stored, {"KC_Q": {"normal": "b", "shift": ""}})

    def test_a_new_legend_types_itself(self):
        draft = Draft(keys={"KC_W": {"normal": "w", "shift": "W"}})
        draft.set_legend("KC_Q", "normal", "ā")
        self.assertEqual(draft.keys["KC_Q"]["output"], {"normal": "legend", "shift": "legend"})
        draft.set_legend("KC_Q", "normal", "")                 # its capital goes with it
        self.assertEqual(list(draft.description()), ["KC_W"])
        draft.set_legend("KC_W", "normal", "ŵ")                # not new: the choice stays
        self.assertIsNone(draft.output("KC_W", "normal"))
        self.assertEqual(draft.legend("KC_W", "shift"), "Ŵ")
        draft.set_output("KC_E", "altgr", {"unicode": "ks"})
        draft.set_legend("KC_E", "altgr", "x")
        self.assertEqual(draft.output("KC_E", "altgr"), {"unicode": "ks"})
        draft.set_legend("KC_R", "caps", "\U0010004E")         # a symbol types nothing
        self.assertIsNone(draft.output("KC_R", "caps"))
        draft.set_legend("KC_R", "caps", "r")
        draft.set_output("KC_R", "caps", "legend")
        draft.set_legend("KC_R", "caps", "\U0010004E")
        self.assertIsNone(draft.output("KC_R", "caps"))
        self.assertEqual(draft.without_output(), [("KC_W", "normal"), ("KC_W", "shift")])

    def test_shift_altgr_is_a_level_like_the_others(self):
        draft = Draft()
        draft.set_legend("KC_E", "shift_altgr", "Ę")
        self.assertEqual(draft.description(), {"KC_E": {
            "shift": "", "shift_altgr": "Ę", "output": {"shift_altgr": "legend"}}})
        self.assertTrue(Draft(keys=draft.description()).same_as(draft))
        draft.set_output("KC_E", "shift_altgr", None)
        self.assertEqual(draft.without_output(), [("KC_E", "shift_altgr")])

    def test_the_writing_direction(self):
        latin = {"KC_Q": {"normal": "q"}}
        arabic = {"KC_Q": {"normal": "ض"}}
        for letter in "\U00010D00\U0001E922":       # Rohingya and Adlam
            self.assertTrue(Draft(keys={"KC_Q": {"normal": letter}}).right_to_left())
        for keys, direction, mirrored in ((latin, None, False), (latin, "rtl", True), (latin, "ltr", False),
                                          (arabic, None, True), (arabic, "ltr", False)):
            self.assertEqual(Draft(keys=keys, direction=direction).right_to_left(), mirrored)
        self.assertFalse(Draft(keys=latin).same_as(Draft(keys=latin, direction="ltr")))

    def test_what_caps_lock_follows(self):
        draft = Draft(keys={"KC_Q": {"normal": "q", "shift": "Q"}})
        for caps, same in (("", "shift"), ("q", "normal"), ("Q", "shift"), ("é", "")):
            draft.keys["KC_Q"]["caps"] = caps
            self.assertEqual(draft.caps_as("KC_Q"), same, caps)
        draft.keys["KC_Q"]["caps"] = ""
        draft.set_output("KC_Q", "caps", {"unicode": "x"})
        self.assertEqual(draft.caps_as("KC_Q"), "")


if __name__ == "__main__":
    unittest.main()
