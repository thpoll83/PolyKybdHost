"""polyhost/services/keycap_tuner.py: where the Developer > Keycap tuner menu
finds the generator, the qmk checkout and the remote link."""
import os
import sys
import tempfile
import unittest

from polyhost.services import keycap_tuner as kt


class KeycapTunerTest(unittest.TestCase):

    def test_the_checkout_has_the_generator(self):
        self.assertTrue(kt.generator_script().endswith(os.path.join("tools", "gen_keycap_tuner.py")))

    def test_a_qmk_checkout_is_recognised_by_its_language_folder(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(kt.is_qmk_checkout(d))
            os.makedirs(os.path.join(d, "keyboards", "polykybd", "lang"))
            self.assertTrue(kt.is_qmk_checkout(d))
        self.assertFalse(kt.is_qmk_checkout(""))
        self.assertFalse(kt.is_qmk_checkout(None))

    def test_the_command_builds_every_layout_into_the_given_file(self):
        argv = kt.generate_command("/q", "/out/t.html")
        self.assertEqual(argv[0], sys.executable)
        self.assertEqual(argv[2:], ["--all", "--qmk", "/q", "--out", "/out/t.html"])

    def test_the_cache_file_is_the_tuner_html(self):
        self.assertEqual(os.path.basename(kt.cache_path()), kt.TUNER_FILE)

    def test_only_an_https_link_is_a_remote_tuner(self):
        self.assertTrue(kt.is_remote_url("https://claude.ai/artifact/x"))
        self.assertTrue(kt.is_remote_url("  HTTPS://example.org/t "))
        for bad in ("", None, "http://x", "file:///t.html", "javascript:alert(1)",
                    "https://", "https:///path", "  https://  ",
                    "https://[", "https://[::1/x"):
            self.assertFalse(kt.is_remote_url(bad), bad)


if __name__ == "__main__":
    unittest.main()
