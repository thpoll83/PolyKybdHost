"""A key on which the layout has no character shows the US character in stripes.

The rule is `key_is_unused()` in keys_com/render_key.c of the firmware. The tests use the
shipped tables and fonts.
"""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import oled_preview as op  # noqa: E402
from polyhost.services.preview_data import PreviewData  # noqa: E402


class UnusedKeyTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        data = PreviewData()
        if not data.load():
            raise unittest.SkipTest(f"no shipped preview data: {data.reason}")
        cls.L, cls.R = data.lang_reader(), op.Renderer(data.fonts)

    def unused(self, tag, os_name, key, caps=False):
        self.L.set_os(os_name)
        return op.key_is_unused(self.L, self.L.langs.index(tag), op.ROW[key], caps)

    def ink(self, tag, os_name, key, **state):
        self.L.set_os(os_name)
        state = {"shift": False, "caps": False} | state
        return np.asarray(op.render_key(self.L, self.R, tag, key, **state).convert("L")) > 0

    def test_ogham_has_no_character_on_semicolon(self):
        self.assertTrue(self.unused("og-IE", None, "KC_SEMICOLON"))
        self.assertFalse(self.unused("og-IE", None, "KC_A"))

    def test_the_vowels_of_amharic_on_linux_are_dead_keys_and_not_unused(self):
        self.assertFalse(self.unused("am-ET", "linux", "KC_A"))
        self.assertTrue(self.unused("am-ET", "linux", "KC_GRAVE"))

    def test_a_key_that_types_only_with_caps_lock(self):
        self.assertTrue(self.unused("hi-IN", "macos", "KC_Z"))
        self.assertFalse(self.unused("hi-IN", "macos", "KC_Z", caps=True))

    def test_no_key_of_the_us_layout_is_unused(self):
        for os_name in (None, "linux", "macos"):
            self.assertEqual([k for k in op.ROW if self.unused("en-US", os_name, k)], [], os_name)

    def test_every_other_line_of_the_us_character_is_dark(self):
        stripes = self.ink("og-IE", None, "KC_EQUAL")
        rows = np.flatnonzero(stripes.any(axis=1))
        self.assertTrue(rows.size)
        self.assertEqual(set((rows - rows[0]) % 2), {0})
        us = self.ink("en-US", None, "KC_EQUAL")
        self.assertTrue((us | ~stripes).all(), "a pixel that the US character does not have")

    def test_it_is_the_same_with_shift_and_altgr(self):
        rest = self.ink("og-IE", None, "KC_SEMICOLON")
        for state in ({"shift": True}, {"altgr": True}, {"shift": True, "altgr": True}):
            np.testing.assert_array_equal(self.ink("og-IE", None, "KC_SEMICOLON", **state), rest)


if __name__ == "__main__":
    unittest.main()
