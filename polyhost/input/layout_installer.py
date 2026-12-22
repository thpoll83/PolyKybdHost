"""The module that installs a generated keyboard layout on this system.

xkb_install (Linux) and mac_install (macOS) have the same names for the callers: ERROR,
IN_THREAD, generate, layout_name, install, remove, installed, installed_tags, needs_login,
unsupported and desktop.
"""
import sys


def installer():
    """The module of this system, None without one."""
    if sys.platform.startswith("linux"):
        from polyhost.input import xkb_install
        return xkb_install
    if sys.platform == "darwin":
        from polyhost.input import mac_install
        return mac_install
    return None
