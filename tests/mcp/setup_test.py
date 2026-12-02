"""`polyctl mcp --setup` (polyhost/mcp/setup.py): absolute commands for an AI client."""
import contextlib
import io
import json
import os
import sys
import unittest
import unittest.mock as mock

from polyhost.cli import polyctl
from polyhost.mcp import setup


class SetupTextTest(unittest.TestCase):

    def _entry(self, text):
        line = next(ln for ln in text.splitlines() if ln.strip().startswith("{"))
        return json.loads(line)[setup.SERVER_NAME]

    def test_a_polyctl_on_the_path_is_named_by_its_absolute_path(self):
        with mock.patch("shutil.which", return_value="bin/polyctl"):
            text = setup.setup_text()
        absolute = os.path.abspath("bin/polyctl")
        self.assertEqual(self._entry(text), {"command": absolute, "args": ["mcp"]})
        self.assertIn(f"claude mcp add polykybd -- {setup.command_line([absolute, 'mcp'])}",
                      text)

    def test_without_polyctl_on_the_path_this_python_runs_it(self):
        with mock.patch("shutil.which", return_value=None):
            text = setup.setup_text()
        self.assertEqual(self._entry(text),
                         {"command": sys.executable,
                          "args": ["-m", "polyhost.cli.polyctl", "mcp"]})

    def test_a_windows_path_with_a_space_is_quoted_in_the_claude_command(self):
        exe = r"C:\Users\Thomas P\Repos\PolyKybdHost\.venv\Scripts\polyctl.exe"
        with mock.patch.object(setup, "polyctl_argv", return_value=[exe]):
            text = setup.setup_text(windows=True)
        self.assertIn(f'claude mcp add polykybd -- "{exe}" mcp', text)
        self.assertEqual(self._entry(text)["command"], exe)

    def test_a_windows_path_with_an_ampersand_is_quoted(self):
        exe = r"C:\Users\R&D\.venv\Scripts\polyctl.exe"
        line = setup.command_line([exe, "mcp"], windows=True)
        self.assertEqual(line, f'"{exe}" mcp')
        plain = r"C:\Users\me\.venv\Scripts\polyctl.exe"
        self.assertEqual(setup.command_line([plain, "mcp"], windows=True), f"{plain} mcp")

    def test_a_posix_path_with_an_apostrophe_stays_one_word(self):
        import shlex
        exe = "/home/me/O'Brien/.venv/bin/polyctl"
        with mock.patch.object(setup, "polyctl_argv", return_value=[exe]):
            text = setup.setup_text(windows=False)
        line = next(ln for ln in text.splitlines() if "claude mcp add" in ln)
        self.assertEqual(shlex.split(line), ["claude", "mcp", "add", "polykybd", "--", exe,
                                             "mcp"])


class PolyctlSetupFlagTest(unittest.TestCase):

    def test_setup_prints_and_does_not_start_the_server_or_connect(self):
        out = io.StringIO()
        with mock.patch("polyhost.mcp.server.main") as serve, \
                mock.patch.object(polyctl, "connect", side_effect=AssertionError), \
                contextlib.redirect_stdout(out):
            code = polyctl.main(["mcp", "--setup"])
        self.assertEqual(code, 0)
        serve.assert_not_called()
        self.assertIn("claude mcp add polykybd -- ", out.getvalue())

    def test_without_setup_the_server_runs(self):
        with mock.patch("polyhost.mcp.server.main", return_value=0) as serve:
            self.assertEqual(polyctl.main(["mcp"]), 0)
        serve.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
