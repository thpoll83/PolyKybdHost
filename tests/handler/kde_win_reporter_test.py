"""kde_win_reporter.read_reply: the journal lines a KWin script run leaves,
turned into the active window. A read with no reply line is a failed read and
keeps the last window; only the script's explicit "none" means no window.

getActiveWindow: the four commands of one query are argument lists with a
timeout, and a command that times out or does not start is a failed read."""
import subprocess
import unittest
import unittest.mock as mock
from pathlib import Path

from polyhost.handler import gnome_wayland_reporter

from polyhost.handler import kde_win_reporter as kwr


class ReadReplyTest(unittest.TestCase):

    def setUp(self):
        kwr._last = None

    def tearDown(self):
        kwr._last = None

    def test_a_reply_is_the_window(self):
        w = kwr.read_reply(["js: polykybd-window:OpenRA;OpenRA - Tiberian Dawn;1450189"])
        self.assertEqual((w.getAppName(), w.title, w.getHandle()), ("OpenRA", "OpenRA - Tiberian Dawn", 1450189))

    def test_an_empty_read_keeps_the_last_window(self):
        first = kwr.read_reply(["js: polykybd-window:OpenRA;OpenRA - Tiberian Dawn;1450189"])
        for lines in ([""], [], ["js: something else KWin printed"]):
            with self.subTest(lines=lines):
                self.assertIs(kwr.read_reply(lines), first)

    def test_the_explicit_none_is_no_window(self):
        kwr.read_reply(["js: polykybd-window:OpenRA;OpenRA;1"])
        self.assertIsNone(kwr.read_reply(["js: polykybd-window:none"]))
        self.assertIsNone(kwr.read_reply([""]))               # and stays none on a failed read

    def test_a_kwin_line_before_the_reply_is_skipped(self):
        w = kwr.read_reply(["failed to read client connection (pid 1438781)",
                            "js: polykybd-window:google-chrome;Claude Code - Google Chrome;3265"])
        self.assertEqual(w.getAppName(), "google-chrome")

    def test_the_latest_reply_wins(self):
        w = kwr.read_reply(["js: polykybd-window:a;A;1", "js: polykybd-window:b;B;2"])
        self.assertEqual(w.getHandle(), 2)

    def test_a_semicolon_in_the_caption_is_kept(self):
        w = kwr.read_reply(["js: polykybd-window:kate;notes; draft.txt — Kate;42"])
        self.assertEqual((w.getAppName(), w.title, w.getHandle()), ("kate", "notes; draft.txt — Kate", 42))

    def test_a_malformed_reply_keeps_the_last_window(self):
        first = kwr.read_reply(["js: polykybd-window:a;A;1"])
        with self.assertLogs("PolyHost", "WARNING"):
            self.assertIs(kwr.read_reply(["js: polykybd-window:no separators"]), first)

    def test_the_script_always_prints_a_reply(self):
        js = (Path(kwr.__file__).parent / "active_win.js").read_text(encoding="utf-8")
        self.assertIn('print("polykybd-window:" + info.replace(/[\\r\\n]/g, " "))', js)   # one line per reply
        self.assertIn('var info = "none"', js)


def _done(stdout=b""):
    return subprocess.CompletedProcess([], 0, stdout=stdout, stderr=b"")


LOADED = _done(b"method return time=1.0 sender=:1.5\n   int32 7\n")
JOURNAL = _done(b"js: polykybd-window:kate;notes - Kate;42\n")


class GetActiveWindowTest(unittest.TestCase):

    def setUp(self):
        kwr._last = None
        kwr._timeout_logged = False

    def tearDown(self):
        kwr._last = None
        kwr._timeout_logged = False

    def _query(self, *results):
        """getActiveWindow with subprocess.run answering `results` in order."""
        with mock.patch.object(kwr.subprocess, "run", side_effect=list(results)) as run:
            window = kwr.getActiveWindow()
        return window, run

    def test_every_command_is_an_argument_list_with_the_timeout(self):
        window, run = self._query(LOADED, _done(), _done(), JOURNAL)
        self.assertEqual((window.getAppName(), window.getHandle()), ("kate", 42))
        self.assertEqual(run.call_count, 4)
        for call in run.call_args_list:
            self.assertIsInstance(call.args[0], list)
            self.assertTrue(all(isinstance(a, str) for a in call.args[0]))
            self.assertNotIn("shell", call.kwargs)
            self.assertEqual(call.kwargs["timeout"], gnome_wayland_reporter._TIMEOUT)
        load, run_script, stop, journal = (c.args[0] for c in run.call_args_list)
        dbus = ["dbus-send", "--print-reply", "--dest=org.kde.KWin"]
        script = str(Path(kwr.__file__).parent.resolve() / "active_win.js")
        self.assertEqual(load, dbus + ["/Scripting", "org.kde.kwin.Scripting.loadScript",
                                       "string:" + script])
        self.assertEqual(run_script, dbus + ["/Scripting/Script7", "org.kde.kwin.Script.run"])
        self.assertEqual(stop, dbus + ["/Scripting/Script7", "org.kde.kwin.Script.stop"])
        self.assertEqual(journal[:5], ["journalctl", "_COMM=kwin_wayland", "-o", "cat", "--since"])
        self.assertEqual(len(journal), 6)

    def test_a_space_in_the_install_path_stays_in_one_argument(self):
        with mock.patch.object(kwr, "__file__", "/opt/Poly Kybd/polyhost/handler/kde_win_reporter.py"):
            _, run = self._query(LOADED, _done(), _done(), JOURNAL)
        self.assertEqual(run.call_args_list[0].args[0][-1],
                         "string:" + str(Path("/opt/Poly Kybd/polyhost/handler").resolve() / "active_win.js"))

    def test_a_timeout_of_any_command_keeps_the_last_window(self):
        expired = subprocess.TimeoutExpired("cmd", gnome_wayland_reporter._TIMEOUT)
        first = kwr.read_reply(["js: polykybd-window:OpenRA;OpenRA;1"])
        for name, results in (("load", [expired]),
                              ("run", [LOADED, expired, _done()]),
                              ("stop", [LOADED, _done(), expired]),
                              ("journal", [LOADED, _done(), _done(), expired])):
            with self.subTest(command=name):
                window, run = self._query(*results)
                self.assertIs(window, first)
                self.assertEqual(run.call_count, len(results))

    def test_a_timeout_before_any_window_is_no_window(self):
        window, _ = self._query(subprocess.TimeoutExpired("cmd", gnome_wayland_reporter._TIMEOUT))
        self.assertIsNone(window)

    def test_the_script_is_stopped_after_a_run_that_timed_out(self):
        expired = subprocess.TimeoutExpired("cmd", gnome_wayland_reporter._TIMEOUT)
        _, run = self._query(LOADED, expired, _done())
        self.assertEqual(run.call_args_list[-1].args[0][-1], "org.kde.kwin.Script.stop")

    def test_a_timeout_is_logged_once_at_debug_level(self):
        expired = subprocess.TimeoutExpired("cmd", gnome_wayland_reporter._TIMEOUT)
        with self.assertLogs("PolyHost", "DEBUG") as logs:
            self._query(expired)
            self._query(expired)
        timeouts = [r for r in logs.records if "timed out" in r.getMessage()]
        self.assertEqual(len(timeouts), 1)
        self.assertEqual(timeouts[0].levelname, "DEBUG")

    def test_a_command_that_does_not_start_keeps_the_last_window(self):
        first = kwr.read_reply(["js: polykybd-window:OpenRA;OpenRA;1"])
        window, run = self._query(FileNotFoundError("dbus-send"))
        self.assertIs(window, first)
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
