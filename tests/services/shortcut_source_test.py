"""Picking a shortcut backend, and what happens on a platform that has none.

The backends cannot run here, so this pins the surrounding contract: which
platform gets which backend, that an unusable one is refused, and that
nothing raises. ⚠️ `harvest()` runs on a background thread, and an escape
reaches this app's `threading.excepthook`, which writes crash_log.txt.
"""

import builtins
import sys
import unittest
from unittest.mock import Mock, patch

from polyhost.services import shortcut_source as ss


class BackendChoiceTest(unittest.TestCase):

    def test_each_platform_gets_its_own_backend(self):
        for platform, expected in (("linux", "atspi"), ("win32", "uia"),
                                   ("freebsd13", "atspi")):
            with patch.object(ss.sys, "platform", platform):
                self.assertEqual(ss.backend_name(), expected)

    def test_macOS_now_HAS_a_backend(self):
        """macOS has a backend (AX).

        `pick()` is not asserted: it depends on pyobjc and the permission on this
        machine. `_backend_module` is the wiring; the macOS test file pins it for
        all three platforms."""
        with patch.object(ss.sys, "platform", "darwin"):
            self.assertEqual(ss.backend_name(), "macos")

    def test_an_UNAVAILABLE_backend_is_refused_rather_than_returned(self):
        """⚠️ The import succeeds on a machine with no accessibility bus at all,
        so the availability probe is part of the pick — otherwise "the bridge is
        not running" and "this app exposes nothing" would be indistinguishable,
        which is exactly the distinction the log line has to draw."""
        fake = type("B", (), {"available": staticmethod(lambda: False)})()
        with patch.dict("sys.modules",
                        {"polyhost.services.shortcut_source.atspi": fake}), \
             patch.object(ss.sys, "platform", "linux"):
            self.assertIsNone(ss.pick())

    def test_an_import_that_raises_is_no_backend_not_a_crash(self):
        with patch.object(ss.sys, "platform", "linux"), \
             patch("builtins.__import__", side_effect=ImportError("no gi")):
            self.assertIsNone(ss.pick())


class UnavailableReasonTest(unittest.TestCase):
    """Three causes that need OPPOSITE fixes, told apart rather than flattened."""

    def test_macOS_names_ITS_OWN_cause_rather_than_the_platform(self):
        """The reason must name a cause the user can act on (missing pyobjc,
        ungranted permission), so the word "platform" must be absent."""
        with patch.object(ss.sys, "platform", "darwin"):
            reason = ss.unavailable_reason()
        self.assertIsNotNone(reason)
        self.assertNotIn("this platform has no accessibility backend", reason)

    def test_a_VENV_whose_VERSION_differs_is_told_to_be_REBUILT(self):
        # ⚠️ Reaching this means `_import_gi`'s rescue failed: the distro's `_gi` is
        # built for another Python minor version, so include-system-site-packages
        # would not help.
        from polyhost.services.shortcut_source import atspi
        with patch.object(atspi, "_import_gi", side_effect=ImportError("No module named 'gi'")), \
             patch("glob.glob", return_value=["/usr/lib/python3/dist-packages/gi/_gi.cpython-312-x.so"]), \
             patch.object(sys, "prefix", "/home/u/.venv"), \
             patch.object(sys, "base_prefix", "/usr"):
            reason = atspi.unavailable_reason()
        self.assertIn("virtualenv", reason)
        self.assertIn("recreate it", reason)
        self.assertNotIn("include-system-site-packages", reason)

    def test_the_message_NAMES_BOTH_VERSIONS(self):
        # "a different Python" is not actionable; "built for 3.12, this is 3.11"
        # is. The version is already in the filename -- read it rather than
        # leaving the reader to find it.
        from polyhost.services.shortcut_source import atspi
        with patch.object(atspi, "_import_gi", side_effect=ImportError("boom")), \
             patch("glob.glob", return_value=["/usr/lib/python3/dist-packages/gi/_gi.cpython-312-x.so"]), \
             patch("sysconfig.get_config_var", return_value=".cpython-311-x.so"), \
             patch.object(sys, "prefix", "/usr"), \
             patch.object(sys, "base_prefix", "/usr"):
            reason = atspi.unavailable_reason()
        self.assertIn("3.12", reason)
        self.assertIn("3.11", reason)
        self.assertNotIn("not installed", reason)

    def test_PyGObject_genuinely_absent_IS_called_missing(self):
        from polyhost.services.shortcut_source import atspi
        with patch.object(atspi, "_import_gi", side_effect=ImportError("boom")), \
             patch("glob.glob", return_value=[]):
            self.assertIn("not installed", atspi.unavailable_reason())

    def test_a_WORKING_backend_gives_no_reason_at_all(self):
        # ⚠️ Patch the attribute on the package, not `sys.modules`: the function does
        # `from polyhost.services.shortcut_source import atspi`, which resolves to the
        # attribute once imported. macOS is the one backend still asked in process
        # (AT-SPI moved to the helper; see RoutingTest).
        backend = Mock(unavailable_reason=lambda: None)
        with patch.object(ss, "backend_name", return_value="macos"), \
             patch.object(ss, "macos", backend, create=True):
            self.assertIsNone(ss.unavailable_reason())

    def test_a_backend_WITHOUT_the_reason_api_still_answers(self):
        # Reporting such a backend as working would be worse than a vague
        # sentence. (The uia and atspi backends were the example until they
        # moved into the helper process, whose gate is RoutingTest's, in
        # shortcut_source_out_of_process_test.)
        backend = Mock(spec=["available"])
        backend.available.return_value = False
        with patch.object(ss, "backend_name", return_value="macos"), \
             patch.object(ss, "macos", backend, create=True):
            self.assertIn("unusable", ss.unavailable_reason())


class SystemSiteRescueTest(unittest.TestCase):
    """A venv is the standard way to run this app, and PyGObject cannot go in one."""

    def setUp(self):
        from polyhost.services.shortcut_source import atspi
        self.atspi = atspi

    def test_the_dir_is_taken_only_when_its_gi_MATCHES_this_interpreter(self):
        # ⚠️ The whole safety argument. `gi` is a COMPILED extension built for
        # one Python minor version; importing 3.12's `_gi.cpython-312-*.so` into
        # 3.11 fails with a circular-import error naming neither cause.
        with patch("sysconfig.get_config_var", return_value=".cpython-312-x86_64-linux-gnu.so"), \
             patch("os.path.exists", lambda p: p.endswith(
                 "/gi/_gi.cpython-312-x86_64-linux-gnu.so")):
            self.assertEqual(self.atspi._system_site_dir(),
                             "/usr/lib/python3/dist-packages")

    def test_a_MISMATCHED_gi_is_refused_rather_than_imported(self):
        with patch("sysconfig.get_config_var", return_value=".cpython-311-x86_64-linux-gnu.so"), \
             patch("os.path.exists", lambda p: p.endswith(
                 "/gi/_gi.cpython-312-x86_64-linux-gnu.so")):
            self.assertIsNone(self.atspi._system_site_dir())

    def test_the_rescue_leaves_sys_path_CLEAN(self):
        # The distro's dist-packages must leave the path, or it shadows the venv.
        # ⚠️ The directory must not already be on `sys.path`: this container has
        # /usr/lib/python3/dist-packages, and the test passed with the removal deleted.
        marker = "/nonexistent/rescue-marker-dist-packages"
        self.assertNotIn(marker, sys.path, "the fixture must be able to fail")
        before = list(sys.path)
        fake = Mock()
        real_import = builtins.__import__

        def only_gi_needs_the_path(name, *a, **k):
            if name == "gi" and marker not in sys.path:
                raise ImportError("No module named 'gi'")
            if name == "gi":
                return fake
            return real_import(name, *a, **k)

        with patch.object(self.atspi, "_system_site_dir", return_value=marker), \
             patch.object(builtins, "__import__", only_gi_needs_the_path):
            self.assertIs(self.atspi._import_gi(), fake)
        self.assertNotIn(marker, sys.path)
        self.assertEqual(sys.path, before)

    def test_with_NO_matching_dir_the_original_ImportError_survives(self):
        # The caller turns it into the reason, so swallowing it would lose the
        # message entirely.
        real_import = builtins.__import__

        def no_gi(name, *a, **k):
            if name == "gi":
                raise ImportError("No module named 'gi'")
            return real_import(name, *a, **k)

        with patch.object(self.atspi, "_system_site_dir", return_value=None), \
             patch.object(builtins, "__import__", no_gi):
            with self.assertRaises(ImportError):
                self.atspi._import_gi()


class BusProbeTest(unittest.TestCase):
    """`Atspi.get_desktop()` ABORTS the process when the bus is down."""

    def setUp(self):
        from polyhost.services.shortcut_source import atspi
        self.atspi = atspi
        self.atspi._BUS_OK = None

    def tearDown(self):
        self.atspi._BUS_OK = None

    def test_a_failed_init_is_asked_ONCE_and_remembered(self):
        # ⚠️ `Atspi.init()` returns 2 when the bus is unreachable, and 1 ("already
        # initialised") on a second call, so a re-probe reports success.
        fake = Mock()
        fake.init.side_effect = [2, 1, 1, 1]
        self.assertFalse(self.atspi._bus_ok(fake))
        for _ in range(3):
            self.assertFalse(self.atspi._bus_ok(fake))
        self.assertEqual(fake.init.call_count, 1)

    def test_get_desktop_is_NEVER_reached_when_the_bus_is_down(self):
        # ⚠️ The crash guard: `Atspi.get_desktop()` aborts (SIGTRAP, exit 133) when
        # the bus is unreachable, which kills the tray app from the fetcher thread.
        fake = Mock()
        fake.init.return_value = 2
        fake.get_desktop.side_effect = AssertionError(
            "get_desktop() would have ABORTED the process here")
        with patch.object(self.atspi, "_import_gi", return_value=Mock()), \
             patch.object(self.atspi, "_atspi", return_value=fake):
            reason = self.atspi.unavailable_reason()
        self.assertIn("accessibility bus is not running", reason)
        fake.get_desktop.assert_not_called()

    def test_a_working_bus_reads_as_ok(self):
        fake = Mock()
        fake.init.return_value = 0
        self.assertTrue(self.atspi._bus_ok(fake))

    def test_ALREADY_INITIALISED_is_success_not_failure(self):
        fake = Mock()
        fake.init.return_value = 1
        self.assertTrue(self.atspi._bus_ok(fake))


class HarvestTest(unittest.TestCase):
    """The in-process path, which only macOS takes now: UIA and AT-SPI run in
    the helper process (shortcut_source_out_of_process_test). Without the
    patch these tests would start a real helper on Linux and Windows."""

    def setUp(self):
        backend = patch.object(ss, "backend_name", return_value="macos")
        backend.start()
        self.addCleanup(backend.stop)

    def test_no_backend_harvests_nothing(self):
        with patch.object(ss, "pick", return_value=None):
            self.assertEqual(ss.harvest("mousepad"), [])

    def test_a_backend_that_RAISES_harvests_nothing(self):
        boom = type("B", (), {"shortcuts_for_app": staticmethod(
            lambda app, reason=None, pid=None: (_ for _ in ()).throw(OSError("bus gone")))})()
        with patch.object(ss, "pick", return_value=boom):
            self.assertEqual(ss.harvest("mousepad"), [])

    def test_a_backend_that_RAISES_past_its_guard_SAYS_so_and_asks_to_retry(self):
        """⚠️ Not "the app exposes no accelerators". Every backend promises not
        to raise, so reaching this handler is itself the finding — and it says
        nothing about the app, so the empty answer must not be cached."""
        boom = type("B", (), {"shortcuts_for_app": staticmethod(
            lambda app, reason=None, pid=None: (_ for _ in ()).throw(OSError("bus gone")))})()
        reason = {}
        with patch.object(ss, "pick", return_value=boom):
            self.assertEqual(ss.harvest("mousepad", reason=reason), [])
        self.assertIn("past its own guard", reason["why"])
        self.assertIn("bus gone", reason["why"])
        self.assertTrue(reason["retry"])

    def test_a_working_backend_is_passed_the_app_name(self):
        seen = []
        ok = type("B", (), {"shortcuts_for_app": staticmethod(
            lambda app, reason=None, pid=None: seen.append(app) or ["shortcut"])})()
        with patch.object(ss, "pick", return_value=ok):
            self.assertEqual(ss.harvest("mousepad"), ["shortcut"])
        self.assertEqual(seen, ["mousepad"])

    def test_the_reason_dict_reaches_the_backend(self):
        """⚠️ The whole point, and a `lambda app:` fake hides it — the real
        backends now take `reason`, so a fake that does not is a TypeError
        swallowed by the guard above and every harvest silently returns []."""
        seen = []
        ok = type("B", (), {"shortcuts_for_app": staticmethod(
            lambda app, reason=None, pid=None: seen.append(reason) or [])})()
        mine = {}
        with patch.object(ss, "pick", return_value=ok):
            ss.harvest("mousepad", reason=mine)
        self.assertIs(seen[0], mine)

    def test_the_PID_reaches_the_backend(self):
        """⚠️ On macOS this is the difference between harvesting the app the
        caller named and harvesting whatever NSWorkspace last called frontmost —
        a value frozen on the fetcher's worker thread, measured in the field as
        every app but one refusing with a focus race that had not happened."""
        seen = {}
        ok = type("B", (), {"shortcuts_for_app": staticmethod(
            lambda app, reason=None, pid=None: seen.update(pid=pid) or [])})()
        with patch.object(ss, "pick", return_value=ok):
            ss.harvest("mousepad", pid=4242)
        self.assertEqual(seen["pid"], 4242)

    def test_NO_pid_is_passed_as_None(self):
        """The probe and the forwarded paths have none; the backend then falls
        back to frontmost, which is correct off the worker thread."""
        seen = {}
        ok = type("B", (), {"shortcuts_for_app": staticmethod(
            lambda app, reason=None, pid=None: seen.update(pid=pid) or [])})()
        with patch.object(ss, "pick", return_value=ok):
            ss.harvest("mousepad")
        self.assertIsNone(seen["pid"])

    def test_ALL_THREE_backends_accept_the_reason_parameter(self):
        """One signature, so `harvest()` needs no branch — and a backend that
        lost the parameter would be a TypeError the guard turns into a silent
        empty harvest on that platform only, which nothing else here would
        catch."""
        import inspect
        from polyhost.services.shortcut_source import atspi, macos, uia
        for mod in (atspi, macos, uia):
            params = inspect.signature(mod.shortcuts_for_app).parameters
            self.assertIn("reason", params, mod.__name__)
            self.assertIn("pid", params, mod.__name__)

    def test_this_container_really_has_none(self):
        """Not a tautology: it is the state every other test here assumes, and
        it is what makes the Phase-2 path unexercisable offline. If this ever
        starts failing, the harvest CAN be tested end to end and should be."""
        self.assertIsNone(ss.pick())


class ProbeParityTest(unittest.TestCase):
    """The probe is a CLI over this package, not a second implementation."""

    def test_the_accelerator_formats_agree_on_one_chord(self):
        """Both backends fold L/R modifiers onto one nibble, so the same chord
        has to arrive identically however it was spelled."""
        gtk = ss.parse_accel("<Control><Shift>s")
        win = ss.parse_win_accel("Ctrl+Shift+S")
        self.assertEqual((gtk.mods, gtk.hid), (win.mods, win.hid))

    def test_a_localized_windows_string_still_parses(self):
        de = ss.parse_win_accel("Strg+Umschalt+S")
        self.assertEqual((de.mods, de.hid), (0x03, 0x16))

    def test_an_unknown_modifier_is_REFUSED_not_read_as_a_key(self):
        """Reporting 'Wibble+S' as the single key "Wibble+S" would be worse than
        reporting nothing."""
        self.assertIsNone(ss.parse_win_accel("Wibble+S"))

    def test_the_system_menu_chord_is_NOT_an_app_shortcut(self):
        """`Alt+Space 'System'` belongs to the window manager on every window and
        must not count as an app's harvested shortcut."""
        accel = ss.parse_win_accel("Alt+Space")
        self.assertTrue(ss.is_window_manager_chord(accel.mods, accel.keysym))

    def test_close_window_is_the_same_case(self):
        accel = ss.parse_win_accel("Alt+F4")
        self.assertTrue(ss.is_window_manager_chord(accel.mods, accel.keysym))

    def test_an_ordinary_chord_on_the_same_KEY_survives(self):
        """The rule is the whole chord, not the key: Ctrl+Space is a real
        binding in plenty of apps and must not be swept up with Alt+Space."""
        for text in ("Ctrl+Space", "Shift+Space", "Ctrl+Alt+Space", "Ctrl+F4"):
            accel = ss.parse_win_accel(text)
            self.assertFalse(ss.is_window_manager_chord(accel.mods, accel.keysym),
                             f"{text} was dropped as a window-manager chord")

    def test_the_rule_keys_on_the_CHORD_and_never_on_the_LABEL(self):
        """"System" is localized -- German reports "Systemmenü" -- so a label
        test would drop these on an English desktop and nowhere else. The
        signature takes no label at all, which is what pins that."""
        import inspect
        params = inspect.signature(ss.is_window_manager_chord).parameters
        self.assertEqual(list(params), ["mods", "keysym"])
        de = ss.parse_win_accel("Alt+Leertaste")   # unknown key token, still Alt
        self.assertTrue(de is None or de.mods == ss.MOD_ALT)


class AccessibilityFlagTest(unittest.TestCase):
    """Plasma leaves `org.a11y.Status.IsEnabled` off, and a Qt app joins the
    AT-SPI bus only while it is on: Kate drew nothing until started with
    QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1 (2026-10-05)."""

    def setUp(self):
        from polyhost.services.shortcut_source import atspi
        self.atspi = atspi
        atspi._A11Y_ASKED = False
        self.addCleanup(setattr, atspi, "_A11Y_ASKED", False)

    def test_an_OFF_flag_is_turned_on(self):
        writes = []
        self.assertEqual(self.atspi.ensure_accessibility_enabled(
            lambda: False, writes.append), "turned on")
        self.assertEqual(writes, [True])

    def test_an_ON_flag_is_left_alone(self):
        writes = []
        self.assertEqual(self.atspi.ensure_accessibility_enabled(
            lambda: True, writes.append), "already on")
        self.assertEqual(writes, [])

    def test_it_asks_ONCE_per_process(self):
        get = Mock(return_value=False)
        self.atspi.ensure_accessibility_enabled(get, lambda v: None)
        self.atspi.ensure_accessibility_enabled(get, lambda v: None)
        self.assertEqual(get.call_count, 1)

    def test_a_bus_error_never_raises(self):
        def boom():
            raise RuntimeError("no org.a11y.Bus")
        self.assertIn("failed", self.atspi.ensure_accessibility_enabled(
            boom, lambda v: None))

    def test_the_harvest_asks_before_walking_the_bus(self):
        with patch.object(self.atspi, "_a11y_bus_calls",
                          return_value=(lambda: False, Mock())) as calls, \
                patch.object(self.atspi, "accessibility_setting_enabled",
                             return_value=True), \
                patch.object(self.atspi, "_atspi", side_effect=ImportError):
            self.atspi.shortcuts_for_app("kate")
        calls.assert_called_once()

    def test_the_setting_OFF_never_touches_the_bus(self):
        with patch.object(self.atspi, "_a11y_bus_calls") as calls, \
                patch.object(self.atspi, "accessibility_setting_enabled",
                             return_value=False), \
                patch.object(self.atspi, "_atspi", side_effect=ImportError):
            self.atspi.shortcuts_for_app("kate")
        calls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
