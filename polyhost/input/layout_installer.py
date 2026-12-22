"""The module that installs a generated keyboard layout on this system.

xkb_install (Linux), mac_install (macOS) and win_install (Windows) have the same names for the callers: ERROR,
IN_THREAD, generate, layout_name, install, remove, installed, installed_tags, needs_login,
unsupported and desktop.
"""
import sys

#: Windows only with the setting dev_win_layout_install (win_helper sets this).
windows_allowed = lambda: False  # noqa: E731


def installer():
    """The module of this system, None without one."""
    if sys.platform.startswith("linux"):
        from polyhost.input import xkb_install
        return xkb_install
    if sys.platform == "darwin":
        from polyhost.input import mac_install
        return mac_install
    if sys.platform == "win32" and windows_allowed():
        from polyhost.input import win_install
        return win_install
    return None
