"""Which systems the unit suite runs on for a pull request (scripts/ci_systems.py)."""
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from fnmatch import fnmatchcase

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SCRIPT = os.path.join(_ROOT, "scripts", "ci_systems.py")
_spec = importlib.util.spec_from_file_location("ci_systems", _SCRIPT)
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)

GNOME = "polyhost/input/linux_gnome_helper.py"
MAC = "polyhost/input/macos_helper.py"
WIN = "polyhost/input/win_helper.py"


class CiSystemsTest(unittest.TestCase):

    def test_a_change_for_one_system_runs_there_and_on_linux(self):
        for changed, expected in (([GNOME, "tests/input/xkb_install_test.py"], [ci.LINUX]),
                                  ([MAC], [ci.LINUX, ci.MACOS]),
                                  ([WIN], [ci.LINUX, ci.WINDOWS]),
                                  ([WIN, MAC], ci.ALL),
                                  ([GNOME, WIN], [ci.LINUX, ci.WINDOWS])):
            with self.subTest(changed):
                self.assertEqual(ci.systems(changed), expected)

    def test_a_shared_or_unknown_file_runs_everywhere(self):
        for path in ("polyhost/host.py", "polyhost/input/input_helper.py",
                     "polyhost/handler/window_rules.py", "requirements-test.txt",
                     ".github/workflows/host-tests.yml", "scripts/ci_systems.py",
                     "vscode-extension/README.md", "a_new_file.py"):
            with self.subTest(path):
                self.assertEqual(ci.systems([GNOME, path]), ci.ALL)

    def test_docs_do_not_count_and_no_file_runs_everywhere(self):
        self.assertEqual(ci.systems([GNOME, "docs/testing.md", ".claude/x.py"]), [ci.LINUX])
        self.assertEqual(ci.systems(["docs/testing.md"]), ci.ALL)
        self.assertEqual(ci.systems([]), ci.ALL)

    def test_every_pattern_names_a_file(self):
        """A renamed file must not leave a stale entry. Each file has one system."""
        files = [os.path.relpath(os.path.join(folder, name), _ROOT).replace(os.sep, "/")
                 for top in ("polyhost", "tests", "scripts")
                 for folder, _, names in os.walk(os.path.join(_ROOT, top)) for name in names]
        owners = {}
        for system, patterns in ci.SYSTEM_FILES.items():
            for pattern in patterns:
                hits = [f for f in files if fnmatchcase(f, pattern)]
                self.assertTrue(hits, pattern)
                for f in hits:
                    self.assertEqual(owners.setdefault(f, system), system, f)

    def test_the_command_reads_names_and_prints_json(self):
        out = subprocess.run([sys.executable, _SCRIPT], input=f"{WIN}\ndocs/testing.md\n",
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), [ci.LINUX, ci.WINDOWS])


if __name__ == "__main__":
    unittest.main()
