"""scripts/run_tests.py --firmware runs the test files that read ../qmk_firmware."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("run_tests", ROOT / "scripts" / "run_tests.py")
run_tests = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_tests)


class FirmwareTestsTest(unittest.TestCase):
    def names(self, words):
        return run_tests.firmware_modules(str(ROOT / "tests"), "*_test.py", words)

    def test_the_files_that_name_the_firmware_are_found(self):
        names = self.names(run_tests.FIRMWARE_WORDS)
        self.assertIn("tests.tools.oled_preview_hint_pair_test", names)
        self.assertIn("tests.input.os_layout_contract_test", names)
        self.assertNotIn("tests.scripts.run_tests_requirements_test", names)

    def test_the_files_that_draw_keycaps_from_the_firmware_are_found(self):
        names = self.names(run_tests.PREVIEW_WORDS)
        self.assertIn("tests.gui.real_board_test", names)
        self.assertIn("tests.services.macro_look_test", names)

    def test_a_skip_for_a_missing_firmware_file_is_reported(self):
        skipped = [(self, "firmware fonts not found at /x"),
                   (self, "no firmware checkout beside this repo"),
                   (self, "the checkout is not the firmware the export came from"),
                   (self, "pynput needs a display (run under xvfb-run)")]
        found = run_tests.firmware_skips(skipped)
        self.assertEqual([line.split(": ", 1)[1] for line in found],
                         [why for _, why in skipped[:2]])

    def test_no_checkout_stops_the_run(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(run_tests, "REPO_ROOT", Path(tmp) / "PolyKybdHost"), \
                mock.patch("sys.argv", ["run_tests.py", "--firmware"]), \
                contextlib.redirect_stdout(out):
            self.assertEqual(run_tests.main(), 2)
        self.assertIn("No firmware checkout", out.getvalue())


if __name__ == "__main__":
    unittest.main()
