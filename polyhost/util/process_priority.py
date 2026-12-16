"""Run the host above normal CPU priority on Windows.

When another program keeps every core busy (VS Code starting and updating its
extensions, a build), a NORMAL-priority process gets few time slices. The
window tick then runs late, the overlays stop following the active app, and the
tray menu does not open until the load drops.

``ABOVE_NORMAL_PRIORITY_CLASS`` puts every thread of this process one step
above the NORMAL threads of other programs, so the scheduler runs the host
first. It needs no administrator rights. ``HIGH_PRIORITY_CLASS`` is not used:
a busy loop in it slows the whole desktop, and the host only needs to win
against NORMAL work.

The priority class does not change I/O or memory priority. A host whose pages
the system moved to disk still waits for the disk.

A child process starts at NORMAL priority (Windows passes a parent's class on
only for IDLE and BELOW_NORMAL), so the out-of-process accessibility walker
stays at NORMAL. The daemon this GUI spawns runs ``main_app`` and calls
:func:`raise_priority` itself.

Other platforms: a lower nice value needs root on Linux and macOS, so nothing
is changed there.

Qt-free: ``main_app`` calls it before the headless/GUI split.
"""
import sys

ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000


def raise_priority(log=None):
    """Set this process to ABOVE_NORMAL priority on Windows.

    Returns True when the call changed the priority class, False otherwise
    (another platform, or the call failed). Never raises: a failure must not
    stop the app from starting.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes.wintypes  # binds `ctypes` too
        wintypes = ctypes.wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        ok = kernel32.SetPriorityClass(kernel32.GetCurrentProcess(),
                                       ABOVE_NORMAL_PRIORITY_CLASS)
        if not ok:
            if log:
                log.warning("SetPriorityClass(ABOVE_NORMAL) failed: error %d",
                            ctypes.get_last_error())
            return False
    except Exception as exc:  # pylint: disable=broad-except
        if log:
            log.warning("Could not raise the process priority: %s", exc)
        return False
    if log:
        log.info("Process priority set to ABOVE_NORMAL.")
    return True
