"""The keyboard layouts of Windows as numbers: handles (HKL) and registry names (KLID)."""
import ctypes
from ctypes import wintypes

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


def apply_layout_requests():
    """Let the windows of this thread take a layout switch that waits for them.

    Windows posts WM_INPUTLANGCHANGEREQUEST to the window with the focus. A switch runs on
    the GUI thread, so a window of PolyHost itself cannot take it before the switch gives
    up. Only that message and WM_INPUTLANGCHANGE are handled here: nothing else of the
    program runs in the middle of the switch."""
    try:
        user32 = ctypes.WinDLL("user32")     # own signatures: windll is shared
    except (AttributeError, OSError):        # not Windows
        return
    msg = wintypes.MSG()
    user32.PeekMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                    ctypes.c_uint, ctypes.c_uint]
    user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t
    while user32.PeekMessageW(ctypes.byref(msg), None, 0x0050, 0x0051, 1):
        user32.DispatchMessageW(ctypes.byref(msg))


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
