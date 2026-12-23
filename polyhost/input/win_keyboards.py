"""The keyboard layouts of Windows as numbers: handles (HKL) and registry names (KLID)."""
import ctypes
import os

KEYBOARD_LAYOUTS_KEY = r"SYSTEM\CurrentControlSet\Control\Keyboard Layouts"


def klid_from_hkl(hkl, layout_ids):
    """The KLID ("00010415") of a keyboard layout handle.

    The high word of an HKL is the layout's device id. For a language's default
    layout it is the LANGID itself (0x0415 -> "00000415"). For a variant layout it
    is 0xFnnn, where nnn is the "Layout Id" value under the KLID's registry key;
    `layout_ids` maps that id (an int) to the KLID. Returns None when the id is not
    listed."""
    device = (int(hkl) >> 16) & 0xFFFF
    if device & 0xF000 == 0xF000:
        return layout_ids.get(device & 0x0FFF)
    return f"{device:08x}"


def foreign_klid(hkl, hkls, layout_ids):
    """The KLID of `hkl` when it is a layout of another language than the one it was added
    to, None otherwise.

    turn_on_layout() adds German to English, and Windows then reports English while German
    is active. A language can also have only a layout of another one (Swahili types on US):
    that is not foreign, so the language must have a layout of its own in `hkls` too."""
    def primary(langid):
        return langid & 0x3FF

    def own(h):
        if (h >> 28) & 0xF == 0xE:
            return True                  # an input method
        klid = klid_from_hkl(h, layout_ids)
        return klid is None or primary(int(klid, 16) & 0xFFFF) == primary(h & 0xFFFF)

    if own(hkl) or not any(own(h) for h in hkls if h & 0xFFFF == hkl & 0xFFFF):
        return None
    return klid_from_hkl(hkl, layout_ids)


def read_layout_ids():
    """{Layout Id: KLID} from HKLM\\...\\Keyboard Layouts (Windows only)."""
    import winreg  # noqa: PLC0415 - Windows only
    out = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, KEYBOARD_LAYOUTS_KEY) as root:
        i = 0
        while True:
            try:
                klid = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, klid) as key:
                    value, _ = winreg.QueryValueEx(key, "Layout Id")
                out[int(str(value), 16)] = klid.lower()
            except (OSError, ValueError):
                continue
    return out


def activate_next_in_own_window(hkls):
    """One step through `hkls` when a window of the calling thread has the focus. False when
    another program has it.

    That window cannot take Win+Space: it would have to handle the key press while its thread
    waits for the switch. The next program gets the layout too (measured on Windows Server
    2025, tests/input/os_layouts_test.py)."""
    try:
        user32 = ctypes.WinDLL("user32")     # own signatures: windll is shared
        thread = ctypes.WinDLL("kernel32").GetCurrentThreadId()
    except (AttributeError, OSError):        # not Windows
        return False
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetKeyboardLayout.argtypes = [ctypes.c_uint]
    user32.GetKeyboardLayout.restype = ctypes.c_void_p
    user32.ActivateKeyboardLayout.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    user32.ActivateKeyboardLayout.restype = ctypes.c_void_p
    window = user32.GetForegroundWindow()
    if not window or not hkls or user32.GetWindowThreadProcessId(window, None) != thread:
        return False
    now = user32.GetKeyboardLayout(thread)
    after = hkls[(hkls.index(now) + 1) % len(hkls)] if now in hkls else hkls[0]
    return bool(user32.ActivateKeyboardLayout(after, 0))


def loaded_hkls():
    """Every keyboard layout handle in the user's list (GetKeyboardLayoutList)."""
    try:
        user32 = ctypes.windll.user32
        n = user32.GetKeyboardLayoutList(0, None)
        arr = (ctypes.c_void_p * n)()
        n = user32.GetKeyboardLayoutList(n, arr)
        return [h for h in arr[:n] if h]
    except (AttributeError, OSError, ValueError):
        return []


def powershell():
    """The path from Windows, not from the environment, which a user process can change."""
    out = ctypes.create_unicode_buffer(260)
    ctypes.WinDLL("kernel32").GetSystemDirectoryW(out, 260)
    return os.path.join(out.value, "WindowsPowerShell", "v1.0", "powershell.exe")
