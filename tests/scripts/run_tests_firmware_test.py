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

    def run_files(self, files):
        """run_in_processes() over test files with these texts: (exit code, output)."""
        out = io.StringIO()
        with tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="tmp_jobs_") as tmp, \
                contextlib.redirect_stdout(out):
            for name, text in files.items():
                (Path(tmp) / f"{name}.py").write_text(
                    "import os, unittest\nclass T(unittest.TestCase):\n" + text, encoding="utf-8")
            modules = [f"tests.{Path(tmp).name}.{name}" for name in files]
            code = run_tests.run_in_processes(modules, 2, 60, Path(tmp) / "current.txt")
            self.assertEqual(list(Path(tmp).glob("current*")), [])
        return code, out.getvalue()

    def test_files_side_by_side(self):
        code, out = self.run_files({"a": "    def test_a(self): pass\n",
                                    "b": "    def test_b(self): pass\n    def test_c(self): pass\n"})
        self.assertEqual(code, 0, out)
        self.assertIn("2 files, 3 tests, 2 at the same time", out)

    def test_every_kind_of_failure_is_reported(self):
        code, out = self.run_files({
            "good": "    def test_a(self): pass\n",
            "fails": "    def test_a(self): self.fail('no')\n",
            "broken": "    this is not Python\n",
            "dies": "    def test_gone(self): os._exit(3)\n",
            "skips": "    def test_a(self): self.skipTest('no firmware checkout')\n"})
        self.assertEqual(code, 1)
        failed = [line.rsplit(".", 1)[1] for line in out.split("\nFAILED:\n")[1].splitlines()]
        self.assertEqual(failed, ["broken", "dies", "fails", "skips"])
        self.assertRegex(out, r"It stopped in: \S*dies\.T\.test_gone")

    def test_the_files_that_draw_keycaps_start_first(self):
        names = self.names(run_tests.FIRMWARE_WORDS + run_tests.PREVIEW_WORDS)
        ordered = run_tests.longest_first(names)
        self.assertEqual(sorted(ordered), names)
        preview = self.names(run_tests.PREVIEW_WORDS)
        self.assertEqual(sorted(ordered[:len(preview)]), preview)


if __name__ == "__main__":
    unittest.main()
