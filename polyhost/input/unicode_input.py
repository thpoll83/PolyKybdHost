import logging
import sys
import subprocess
from enum import Enum

log = logging.getLogger(__name__)

WINCOMPOSE_PROCESS = "wincompose.exe"

# Under pythonw.exe (and any consoleless parent — the autostart .vbs chain) Windows
# allocates a fresh console window for every child process unless CREATE_NO_WINDOW is
# passed. TASKLIST runs on every connect, so without this a console flashes each time
# (the same trap win_helper.py already guards against).
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class InputMethod(Enum):
    Linux = 0
    Mac = 1
    Windows = 2
    WinCompose = 3
    BSD = 4
    Unknown = 5
    # macOS: the keyboard holds F20 while it types the hex code, and the host's
    # event tap (polyhost/input/mac_compose.py) types the character. Firmware
    # protocol 38+. Chosen by PolyCore when the tap runs; get_input_method()
    # still reports Mac on macOS.
    MacCompose = 6

def process_exists(process_name):
    """True when a process of that image name is running (Windows, via TASKLIST).

    Never raises: TASKLIST can fail (locked-down policy, PATH oddities, a
    non-Windows host) and this sits on the connect path, where an exception
    would abort the whole post-connect flow over a cosmetic detection."""
    call = 'TASKLIST', '/FI', 'imagename eq %s' % process_name
    try:
        output = str(subprocess.check_output(call, creationflags=_CREATE_NO_WINDOW))
    except (OSError, subprocess.SubprocessError) as ex:
        log.warning("Could not query running processes for %s: %s", process_name, ex)
        return False
    return process_name in output


def wincompose_running():
    """True when WinCompose is running (always False off Windows).

    Drives both the unicode input mode below and the tray's "Install
    WinCompose…" entry, which is offered exactly when this is False."""
    return sys.platform == "win32" and process_exists(WINCOMPOSE_PROCESS)


def ibus_running():
    """True when an IBus daemon of this user runs: it turns Ctrl+Shift+U and the hex code
    into the character in every program."""
    import os
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return False
    for pid in pids:
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as f:
                if f.read().strip() == "ibus-daemon" and os.stat(f"/proc/{pid}").st_uid == os.getuid():
                    return True
        except OSError:
            continue                     # it ended meanwhile
    return False


def unicode_input_ready(method):
    """Does this computer turn the keyboard's Unicode input in the mode `method` into
    characters? Plain Windows needs a registry value and plain macOS an input source that
    a language switch deselects, so both count as no."""
    if method in (InputMethod.WinCompose, InputMethod.MacCompose):
        return True
    return method in (InputMethod.Linux, InputMethod.BSD) and ibus_running()


def get_input_method():
    os = sys.platform
    if os == "linux":
        return InputMethod.Linux
    elif os == "darwin":
        return InputMethod.Mac
    elif os == "win32":
        return InputMethod.WinCompose if wincompose_running() else InputMethod.Windows
    elif os.startswith('freebsd'):
        return InputMethod.BSD
    return InputMethod.Unknown


def get_host_os():
    """The OS identity to push to the keyboard (cmd 29), independent of the unicode
    input mode. BSD maps to Linux for shortcut purposes (the firmware has no BSD OS;
    its Ctrl-based chords match). Android/iOS never originate here — the host app
    doesn't run on them — so they only ever come from firmware detection or a manual
    pin on the keyboard."""
    from polyhost.device.command_ids import OsType
    os = sys.platform
    if os == "win32":
        return OsType.WINDOWS
    elif os == "darwin":
        return OsType.MACOS
    elif os.startswith("linux") or os.startswith("freebsd"):
        # BSD with a KDE/GNOME desktop shares those Super-key shortcuts; falls back
        # to plain LINUX otherwise (the firmware has no separate BSD OS).
        return _linux_de_os()
    return OsType.UNKNOWN


def _linux_de_os():
    """Refine a Linux host into a desktop-environment-specific OsType so the
    keyboard can show the desktop's own shortcut hints: GNOME, KDE, and (firmware
    protocol 45) Xfce, Cinnamon, COSMIC and MATE. Everything else stays plain LINUX.
    Reads $XDG_CURRENT_DESKTOP (colon-separated, e.g. "ubuntu:GNOME", "X-Cinnamon")."""
    from polyhost.device.command_ids import OsType
    import os as _os
    desktop = (_os.environ.get("XDG_CURRENT_DESKTOP")
               or _os.environ.get("XDG_SESSION_DESKTOP")
               or _os.environ.get("DESKTOP_SESSION") or "").lower()
    if "kde" in desktop or "plasma" in desktop:
        return OsType.LINUX_KDE
    # Whole entries, not substrings: "mate" is part of other words.
    entries = {e.strip() for e in desktop.split(":")}
    if "xfce" in entries:
        return OsType.LINUX_XFCE
    if "x-cinnamon" in entries or "cinnamon" in entries:
        return OsType.LINUX_CINNAMON
    if "cosmic" in entries:
        return OsType.LINUX_COSMIC
    if "mate" in entries:
        return OsType.LINUX_MATE
    if "gnome" in desktop:
        return OsType.LINUX_GNOME
    return OsType.LINUX