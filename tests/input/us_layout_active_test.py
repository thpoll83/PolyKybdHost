"""us_layout_active(): only the US English layout counts, not a related one."""
import unittest
import unittest.mock as mock

from polyhost.input import linux_gnome_helper, linux_kde_helper, macos_helper, win_helper
from polyhost.input.input_helper import InputHelper


class UsLayoutActiveTest(unittest.TestCase):

    def test_an_unknown_system(self):
        self.assertFalse(InputHelper().us_layout_active())

    def test_gnome(self):
        helper = linux_gnome_helper.LinuxGnomeInputHelper()
        for sources, want in ((["us", "de"], True), (["us+intl", "us"], False), (["gb"], False), ([], False)):
            with self.subTest(sources), mock.patch.object(helper, "_read_sources", return_value=sources):
                self.assertEqual(helper.us_layout_active(), want)

    def test_kde(self):
        helper = linux_kde_helper.LinuxPlasmaHelper()
        for names, variants, current, want in (
                (["de", "us"], ["", ""], "us", True), (["de", "us"], ["", ""], "de", False),
                (["us", "de"], ["intl", ""], "us", False),
                (["us", "us"], ["", "intl"], "us", False)):      # which one is not known
            helper.list, helper.variants = names, variants
            with self.subTest(names=names, variants=variants), \
                    mock.patch.object(helper, "get_current_language", return_value=(True, current)):
                self.assertEqual(helper.us_layout_active(), want)

    def test_macos(self):
        helper = macos_helper.MacOSInputHelper()
        for source, error, want in (
                ({"id": "com.apple.keylayout.US"}, None, True), ({"id": "com.apple.keylayout.ABC"}, None, True),
                ({"id": "com.apple.keylayout.British"}, None, False), (None, "no bridge", False)):
            with self.subTest(source), mock.patch.object(
                    macos_helper.tis, "current_input_source", return_value=(source, error)):
                self.assertEqual(helper.us_layout_active(), want)

    def test_windows(self):
        helper = win_helper.WindowsInputHelper()
        # US added to German counts; US-International (a variant) and UK do not.
        for hkl, want in ((0x04090409, True), (0x04090407, True), (0xF0010409, False),
                          (0x08090809, False), (None, False)):
            with self.subTest(hkl=hkl), mock.patch.object(helper, "foreground_hkl", return_value=hkl), \
                    mock.patch.object(helper, "_ids", return_value={1: "00020409"}):
                self.assertEqual(helper.us_layout_active(), want)


if __name__ == "__main__":
    unittest.main()
