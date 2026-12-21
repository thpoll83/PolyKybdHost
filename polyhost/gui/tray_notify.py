"""Whether a tray balloon actually REACHES the user — and the menu/tooltip
marker that carries a pending update when it does not.

⚠️ **`QSystemTrayIcon.showMessage` is a silent no-op on macOS as shipped.**
Qt's ``NSUserNotificationCenter`` path drops it for a process without its own
bundle identifier, and ``messageClicked`` never fires. PolyHost runs as
``python -m polyhost`` (the ``.app`` is a shim that ``exec``s the wrapper,
`services/add_to_startup.py`), so ``NSBundle.mainBundle`` is the Python
framework.

So the test is the rule ``NSBundle`` applies (is the executable inside
``<name>.app/Contents/MacOS/``?), not ``sys.platform == "darwin"``: a real
bundle would bring balloons back with no change here.

Fallback: the update flow opens its confirmation dialog directly, and the
top-level ``Updates`` tray row shows the version.
"""
import sys
from pathlib import PurePath

from polyhost.i18n import _, _f


def balloons_are_delivered(platform_name=None, executable=None):
    """True when ``QSystemTrayIcon.showMessage`` reaches the user here.

    Answers for the PROCESS, not for the OS: the same macOS shows balloons for
    a bundled app and drops them for this one.
    """
    if (platform_name or sys.platform) != "darwin":
        return True
    return _inside_app_bundle(executable if executable is not None else sys.executable)


def _inside_app_bundle(executable):
    """True when `executable` sits at ``<name>.app/Contents/MacOS/<exe>``.

    Deliberately NOT resolved through symlinks: what decides the process's
    bundle is the path it was launched as, which is what ``sys.executable``
    holds.
    """
    try:
        parts = PurePath(executable).parts
    except TypeError:
        return False
    return (len(parts) >= 4
            and parts[-2] == "MacOS"
            and parts[-3] == "Contents"
            and parts[-4].endswith(".app"))


def _pending_sentence(prefix, host_version, fw_version):
    """`prefix` followed by the pending versions, as ONE translatable sentence
    per combination (a translator cannot reorder a list joined in code)."""
    if host_version and fw_version:
        return _f("{prefix} — host v{host_version}, firmware v{fw_version} available",
                  prefix=prefix, host_version=host_version, fw_version=fw_version)
    if host_version:
        return _f("{prefix} — host v{host_version} available",
                  prefix=prefix, host_version=host_version)
    if fw_version:
        return _f("{prefix} — firmware v{fw_version} available",
                  prefix=prefix, fw_version=fw_version)
    return ""


def updates_menu_title(host_version=None, fw_version=None, base=None):
    """Text for the top-level ``Updates`` tray row.

    Where a balloon is dropped this row is the ONLY thing announcing a new
    version, so it names the version rather than hinting that something is
    inside.
    """
    if base is None:
        base = _("Updates")
    return _pending_sentence(base, host_version, fw_version) or base


def updates_tooltip(host_version=None, fw_version=None):
    """Tray-icon tooltip for pending updates; ``""`` when there are none."""
    return _pending_sentence("PolyKybd", host_version, fw_version)
