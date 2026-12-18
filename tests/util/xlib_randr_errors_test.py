"""python-xlib's RandR error handling repaired, so an X error cannot freeze the app.

python-xlib 0.33 registers its RandR errors at the raw codes 0-2, so a core
`BadValue` (code 2) is parsed as `BadRRModeError`, and that class is a plain
`Exception` without `sequence_number`: `parse_error_response` raises and the
connection's receive flag stays set. Seen on an XFCE forwarder on 2026-12-17:
the Qt main thread spun in `ReplyRequest.reply()` for 16 hours and the tray
ignored every click.

Most tests run python-xlib's real `parse_error_response` on a fake connection,
so no X server is needed. `LiveXServerTest` sends a real core `BadValue` to the
X server when there is one (CI runs the suite under xvfb on Linux). The tests
skip where python-xlib is not installed (it comes with pywinctl on Linux only);
the import-order guard runs everywhere.
"""

import ast
import importlib
import importlib.util
import logging
import os
import pathlib
import struct
import subprocess
import sys
import textwrap
import unittest
import unittest.mock as mock

from polyhost.util import xlib_randr_errors

HAVE_XLIB = importlib.util.find_spec("Xlib") is not None
ROOT = pathlib.Path(__file__).resolve().parents[2] / "polyhost"
FIRST_ERROR = 147   # RandR's error base on the Xvfb this was measured on


def error_packet(code, sequence=4242, resource=0x1234):
    """A 32-byte X error: type 0, code, sequence, resource id, opcodes."""
    return struct.pack("=BBHLHB21x", 0, code, sequence, resource, 2, 140)


@unittest.skipUnless(HAVE_XLIB, "python-xlib is not installed here")
class RandrErrorTest(unittest.TestCase):
    """Each test starts from a freshly loaded `Xlib.ext.randr`, with its
    `init()` replaced by one that registers errors the way python-xlib 0.33
    does: at the raw codes 0-2."""

    def setUp(self):
        from Xlib import error
        from Xlib.ext import randr
        self.error = error
        saved = dict(vars(randr))
        saved_classes = set(xlib_randr_errors._RANDR_CLASSES)

        def restore():
            for key, value in saved.items():
                setattr(randr, key, value)
            xlib_randr_errors._RANDR_CLASSES.clear()
            xlib_randr_errors._RANDR_CLASSES.update(saved_classes)
        self.addCleanup(restore)

        self.randr = importlib.reload(randr)
        xlib_randr_errors._RANDR_CLASSES.clear()

        def buggy_init(disp, info):
            for raw, name in xlib_randr_errors.RANDR_ERRORS:
                disp.display.error_classes[raw] = getattr(self.randr, name)
        self.randr.init = buggy_init

    def open_display(self):
        """What `Xlib.display.Display()` does with the RandR extension."""
        disp = mock.Mock()
        disp.display.error_classes = self.error.xerror_class.copy()
        self.randr.init(disp, mock.Mock(first_error=FIRST_ERROR))
        return disp.display.error_classes

    def parse(self, table, code):
        """Run python-xlib's real parse_error_response on one error packet."""
        from Xlib.protocol import display as protocol
        conn = mock.Mock()
        conn.data_recv = error_packet(code)
        conn.error_classes = table
        conn.get_waiting_request.return_value = None
        conn.error_handler = None
        protocol.Display.parse_error_response(conn, None)
        (err,), _ = conn.default_error_handler.call_args
        return err

    def test_WITHOUT_the_fix_a_core_BadValue_breaks_the_connection(self):
        """The failure the module exists for, in this python-xlib."""
        if issubclass(self.randr.BadRRModeError, self.error.XError):
            self.skipTest("this python-xlib defines RandR errors as XError")
        table = self.open_display()
        self.assertIs(table[2], self.randr.BadRRModeError, "the wrong code")
        with self.assertRaises(AttributeError):
            self.parse(table, 2)

    def test_a_core_BadValue_is_a_BadValue_again(self):
        xlib_randr_errors.install()
        table = self.open_display()
        err = self.parse(table, 2)
        self.assertIsInstance(err, self.error.BadValue)
        self.assertEqual(err.sequence_number, 4242)

    def test_a_core_BadRequest_is_a_BadRequest_again(self):
        xlib_randr_errors.install()
        self.assertIsInstance(self.parse(self.open_display(), 1),
                              self.error.BadRequest)

    def test_a_REAL_RandR_error_is_parsed_at_its_own_code(self):
        xlib_randr_errors.install()
        err = self.parse(self.open_display(), FIRST_ERROR + 2)
        self.assertEqual(type(err).__name__, "BadRRModeError")
        self.assertIsInstance(err, self.error.XError)
        self.assertEqual((err.sequence_number, err.resource_id), (4242, 0x1234))

    def test_install_twice_wraps_init_once(self):
        xlib_randr_errors.install()
        init, cls = self.randr.init, self.randr.BadRRModeError
        xlib_randr_errors.install()
        self.assertIs(self.randr.init, init)
        self.assertIs(self.randr.BadRRModeError, cls)

    def test_a_connection_opened_BEFORE_install_is_repaired(self):
        """ewmhlib opens its connection at import; one that beat install()
        keeps python-xlib's wrong table."""
        table = self.open_display()
        opened = mock.Mock()
        opened.display.error_classes = table
        opened.query_extension.return_value = mock.Mock(first_error=FIRST_ERROR)
        with mock.patch.object(xlib_randr_errors, "_open_displays",
                               return_value=[opened]):
            self.assertGreater(xlib_randr_errors.install(), 0)
        self.assertIsInstance(self.parse(table, 2), self.error.BadValue)
        self.assertEqual(type(self.parse(table, FIRST_ERROR + 2)).__name__,
                         "BadRRModeError")

    def test_the_core_codes_are_fixed_BEFORE_the_round_trip(self):
        """⚠️ query_extension() parses any error already queued on the
        connection; a queued core BadValue must meet the core class."""
        table = self.open_display()
        seen = {}
        opened = mock.Mock()
        opened.display.error_classes = table

        def query(name):
            seen["at_query"] = table.get(2)
            return mock.Mock(first_error=FIRST_ERROR)
        opened.query_extension.side_effect = query
        with mock.patch.object(xlib_randr_errors, "_open_displays",
                               return_value=[opened]):
            xlib_randr_errors.install()
        self.assertIs(seen["at_query"], self.error.BadValue)

    def test_a_connection_without_RandR_entries_is_left_alone(self):
        table = self.error.xerror_class.copy()
        opened = mock.Mock()
        opened.display.error_classes = table
        with mock.patch.object(xlib_randr_errors, "_open_displays",
                               return_value=[opened]):
            self.assertEqual(xlib_randr_errors.install(), 0)
        opened.query_extension.assert_not_called()


@unittest.skipUnless(HAVE_XLIB and os.environ.get("DISPLAY"),
                     "needs python-xlib and an X server (run under xvfb-run)")
class LiveXServerTest(unittest.TestCase):
    """A real core BadValue against a real X server, in a child process, so a
    regression hangs the child and not the test run."""

    SCRIPT = textwrap.dedent("""
        import threading
        from polyhost.util import xlib_randr_errors
        xlib_randr_errors.install()
        import Xlib.display
        d = Xlib.display.Display()
        root = d.screen().root
        root.create_window(0, 0, 0, 0, 0, 0)    # width 0: a core BadValue
        d.flush()
        done = []
        def query():
            for _ in range(2):
                root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"), 0)
            done.append(True)
        t = threading.Thread(target=query, daemon=True)
        t.start()
        t.join(10)
        print("RETURNED" if done else "HUNG")
    """)

    def test_the_connection_keeps_working_after_a_core_BadValue(self):
        out = subprocess.run(
            [sys.executable, "-c", self.SCRIPT], capture_output=True, text=True,
            timeout=60, cwd=ROOT.parent)
        self.assertIn("RETURNED", out.stdout, out.stdout + out.stderr)
        self.assertNotIn("has no attribute 'sequence_number'", out.stderr)
        self.assertIn("Xlib.error.BadValue", out.stderr, "named as what it is")


@unittest.skipUnless(HAVE_XLIB, "python-xlib is not installed here")
class FailureTest(unittest.TestCase):

    def setUp(self):
        for store in (xlib_randr_errors._WARNED, xlib_randr_errors._PENDING):
            store.clear()
            self.addCleanup(store.clear)

    def test_a_failure_BEFORE_logging_is_set_up_is_kept_for_later(self):
        """⚠️ The forwarder calls install() at import, before its log file
        exists; the failure is written once report_failures() is called."""
        with mock.patch.object(xlib_randr_errors, "_as_xerror",
                               side_effect=RuntimeError("early")), \
                mock.patch("logging.Logger.hasHandlers", return_value=False):
            self.assertEqual(xlib_randr_errors.install(), 0)
        self.assertEqual(len(xlib_randr_errors._PENDING), 1)
        log = logging.getLogger("test.xlibfix")
        with self.assertLogs(log, "WARNING") as logs:
            xlib_randr_errors.report_failures(log)
            xlib_randr_errors.report_failures(log)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("RuntimeError: early", logs.output[0])

    def test_a_failed_patch_is_LOGGED_once_and_never_raises(self):
        """Without the log a failed patch is invisible until the next freeze."""
        with mock.patch.object(xlib_randr_errors, "_as_xerror",
                               side_effect=RuntimeError("boom")), \
                self.assertLogs("PolyHost", "WARNING") as logs:
            self.assertEqual(xlib_randr_errors.install(), 0)
            self.assertEqual(xlib_randr_errors.install(), 0)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("RuntimeError: boom", logs.output[0])


class NoXlibTest(unittest.TestCase):

    def test_without_python_xlib_install_does_nothing(self):
        with mock.patch.dict("sys.modules", {"Xlib": None, "Xlib.ext": None,
                                             "Xlib.ext.randr": None}):
            self.assertEqual(xlib_randr_errors.install(), 0)


#: Modules whose import opens an X connection through python-xlib.
X_OPENERS = ("pywinctl", "ewmhlib")


def _opens_x(stmt) -> bool:
    """Does this statement import a module that opens an X connection?

    Covers `import pywinctl`, `from pywinctl import ...` (and submodules)
    and `importlib.import_module("pywinctl")` (Revix on #1192)."""
    def hit(name):
        return bool(name) and name.split(".")[0] in X_OPENERS
    if isinstance(stmt, ast.Import):
        return any(hit(a.name) for a in stmt.names)
    if isinstance(stmt, ast.ImportFrom):
        return hit(stmt.module)
    for node in ast.walk(stmt):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "import_module" and node.args
                and isinstance(node.args[0], ast.Constant)
                and hit(str(node.args[0].value))):
            return True
    return False


def _pywinctl_imports():
    """(file, line, preceded by install()) for each import that opens X."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        if path.name == "xlib_randr_errors.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        blocks = [getattr(node, field) for node in ast.walk(tree)
                  for field in ("body", "orelse", "finalbody")
                  if isinstance(getattr(node, field, None), list)]
        for block in blocks:
            installed = False
            for stmt in block:
                call = getattr(stmt, "value", None)
                if (isinstance(stmt, ast.Expr) and isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Attribute)
                        and call.func.attr == "install"
                        and getattr(call.func.value, "id", "") == "xlib_randr_errors"):
                    installed = True
                # Only the statement itself: a compound statement's own
                # blocks are visited as blocks of their own.
                if not isinstance(stmt, (ast.If, ast.Try, ast.For, ast.While,
                                         ast.With, ast.FunctionDef,
                                         ast.AsyncFunctionDef, ast.ClassDef)) \
                        and _opens_x(stmt):
                    found.append((path.relative_to(ROOT.parent), stmt.lineno,
                                  installed))
    return found


class ImportOrderTest(unittest.TestCase):
    """⚠️ The fix works only if it runs before pywinctl opens its X
    connection, so every `import pywinctl` in the app must follow an
    `xlib_randr_errors.install()` call in the same block."""

    def test_every_pywinctl_import_is_preceded_by_install(self):
        missing = [f"{p}:{n}" for p, n, ok in _pywinctl_imports() if not ok]
        self.assertEqual(missing, [])

    def test_the_guard_sees_every_IMPORT_FORM(self):
        for code in ("import pywinctl", "import pywinctl as pwc",
                     "from pywinctl import getActiveWindow",
                     "from ewmhlib._ewmhlib import defaultDisplay",
                     "x = importlib.import_module('pywinctl')"):
            self.assertTrue(_opens_x(ast.parse(code).body[0]), code)
        for code in ("import pywinctlx", "from polyhost.util import xlib_randr_errors"):
            self.assertFalse(_opens_x(ast.parse(code).body[0]), code)

    def test_the_guard_FINDS_the_import_sites(self):
        """A guard that sees no import would pass for ever: there are seven."""
        self.assertGreaterEqual(len(_pywinctl_imports()), 7)


if __name__ == "__main__":
    unittest.main()
