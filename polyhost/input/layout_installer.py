"""The module that installs a generated keyboard layout on this system.

xkb_install (Linux), mac_install (macOS) and win_install (Windows) have the same names for the callers: ERROR,
IN_THREAD, generate, layout_name, install, remove, installed, installed_tags, needs_login,
unsupported and desktop.
"""
import sys

#: Windows only with the setting dev_win_layout_install (win_helper sets this).
windows_allowed = lambda: False  # noqa: E731
#: Asked right before a layout is installed or removed, off the GUI thread where the
#: installer allows it. The tray app of a daemon reads the setting from there again
#: (host._layout_install_on): another client can have turned it off since.
still_allowed = lambda: True  # noqa: E731
#: The answer to a change that is not allowed any more.
OFF = "Installing keyboard layouts is turned off in the settings."


def remove_all(tags) -> None:
    """Remove the layouts of these language tags. Windows asks for the permission once."""
    system = installer()
    if sys.platform == "win32":
        return system.remove(*tags)
    for tag in tags:
        system.remove(tag)
    return None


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
