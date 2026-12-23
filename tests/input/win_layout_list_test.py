"""input/win_layout_list.py. WindowsTest changes the language list of a real Windows, in CI only."""
import base64
import json
import os
import sys
import unittest
import unittest.mock as mock

from polyhost.input import win_layout_list
from polyhost.input.os_layouts import LayoutError, SystemLayout
from polyhost.input.win_helper import WindowsInputHelper

IME = "0411:{03B5835F-F03C-411B-9CE2-AA23E1171E36}{A76C93D9-5523-4E90-AAFA-4DB112F9AC76}"


class ReadTest(unittest.TestCase):

    def read(self, languages):
        text = base64.b64encode(json.dumps(languages).encode()).decode()
        with mock.patch.object(win_layout_list, "_run", return_value=text):
            return win_layout_list.read({"00000407": "German"}.get, lambda klid: klid == "a0c10409")

    def test_ours_and_input_methods_are_left_out(self):
        self.assertEqual(self.read([
            {"tag": "en-US", "name": "English", "home": True, "tips": ["0409:00000407", "0409:A0C10409"]},
            {"tag": "ja", "name": "日本語", "home": False, "tips": [IME]}]),
            [SystemLayout("en-US 0409:00000407", "English", "German", needed=False)])

    def test_the_only_layout_of_the_display_language_is_needed(self):
        home = {"tag": "de-DE", "name": "Deutsch", "home": True, "tips": ["0407:00000407"]}
        self.assertTrue(self.read([home])[0].needed)
        self.assertTrue(self.read(home)[0].needed)          # PowerShell drops the list of one
        self.assertFalse(self.read([{**home, "home": False}])[0].needed)

    def test_a_strange_answer_is_an_error(self):
        with mock.patch.object(win_layout_list, "_run", return_value="Access denied"), \
                self.assertRaises(LayoutError):
            win_layout_list.read(str, bool)

    def test_only_real_ids_reach_the_command(self):
        with mock.patch.object(win_layout_list, "_run") as run:
            with self.assertRaises(LayoutError):
                win_layout_list.drop(["en-US 0409:00000407'); evil"])
            run.assert_not_called()


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("CI"),
                     "changes the keyboard layouts of the computer")
class WindowsTest(unittest.TestCase):

    def test_add_and_remove(self):
        helper = WindowsInputHelper()
        before = helper.system_layouts()
        self.assertTrue(before)
        helper.turn_on_layout("00000407")
        added = [e for e in helper.system_layouts() if e not in before and e.id.endswith("00000407")]
        self.assertEqual([e.title for e in added], ["German"])
        helper.turn_off_layouts([added[0].id])
        self.assertEqual(helper.system_layouts(), before)

    def test_the_display_language_keeps_a_layout(self):
        helper = WindowsInputHelper()
        before = helper.system_layouts()
        needed = [e.id for e in before if e.needed]
        self.assertEqual(len(needed), 1, before)
        with self.assertRaises(LayoutError):
            helper.turn_off_layouts(needed)
        self.assertEqual(helper.system_layouts(), before)


if __name__ == "__main__":
    unittest.main()
