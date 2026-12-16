"""Tests for polyhost.util.process_priority."""
import sys
import types
import unittest
import unittest.mock as mock
from ctypes import wintypes

from polyhost.util import process_priority as pp


class _Fn:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


def _fake_ctypes(set_result):
    kernel32 = types.SimpleNamespace(GetCurrentProcess=_Fn(-1),
                                     SetPriorityClass=_Fn(set_result))
    fake = types.SimpleNamespace(WinDLL=lambda *a, **k: kernel32,
                                 get_last_error=lambda: 5)
    return fake, kernel32


class RaisePriorityTest(unittest.TestCase):
    def test_non_windows_changes_nothing(self):
        with mock.patch.object(pp.sys, "platform", "linux"):
            self.assertFalse(pp.raise_priority())

    def _run(self, set_result):
        fake, kernel32 = _fake_ctypes(set_result)
        fake.wintypes = wintypes  # the code reads `ctypes.wintypes` from the fake
        log = mock.Mock()
        with mock.patch.object(pp.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"ctypes": fake}):
            result = pp.raise_priority(log)
        return result, kernel32, log

    def test_windows_sets_above_normal(self):
        result, kernel32, log = self._run(1)
        self.assertTrue(result)
        self.assertEqual(kernel32.SetPriorityClass.calls,
                         [(-1, pp.ABOVE_NORMAL_PRIORITY_CLASS)])
        log.info.assert_called_once()

    def test_windows_failure_is_logged_not_raised(self):
        result, _, log = self._run(0)
        self.assertFalse(result)
        log.warning.assert_called_once()

    def test_exception_is_swallowed(self):
        fake = types.SimpleNamespace(WinDLL=mock.Mock(side_effect=OSError("no dll")),
                                     wintypes=wintypes)
        log = mock.Mock()
        with mock.patch.object(pp.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"ctypes": fake}):
            self.assertFalse(pp.raise_priority(log))
        fake.WinDLL.assert_called_once()
        self.assertIn("no dll", str(log.warning.call_args))


if __name__ == "__main__":
    unittest.main()
