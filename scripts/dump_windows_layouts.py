"""Write every Windows keyboard layout to all.json: {KLID: {name, hkl, keys}}, where keys
is what each key types at base, Shift, AltGr, Shift+AltGr and Caps ("DEAD:^" for a dead key).
A03 is the space bar: Khmer types a sign with it.

Run on Windows: python scripts/dump_windows_layouts.py. It installs nothing: it loads one
layout at a time and unloads it again, and leaves the layouts that were loaded before. The
file is the --windows input of scripts/gen_layout_letters.py and of the firmware's
lang/scripts/snapshot_os_layouts.py.
"""
import ctypes
import json
import winreg

u = ctypes.WinDLL("user32", use_last_error=True)
P = ctypes.c_void_p
u.LoadKeyboardLayoutW.restype = P; u.LoadKeyboardLayoutW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
u.UnloadKeyboardLayout.argtypes = [P]
u.GetKeyboardLayoutList.argtypes = [ctypes.c_int, P]
u.MapVirtualKeyExW.argtypes = [ctypes.c_uint, ctypes.c_uint, P]
u.ToUnicodeEx.argtypes = [ctypes.c_uint, ctypes.c_uint, P, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint, P]
ISO = {0x29: "E00", 0x0c: "E11", 0x0d: "E12", 0x1a: "D11", 0x1b: "D12", 0x2b: "C12", 0x27: "C10",
       0x28: "C11", 0x33: "B08", 0x34: "B09", 0x35: "B10", 0x56: "B00", 0x39: "A03"}
ISO |= {0x02 + i: f"E{i + 1:02}" for i in range(10)} | {0x10 + i: f"D{i + 1:02}" for i in range(10)}
ISO |= {0x1e + i: f"C{i + 1:02}" for i in range(9)} | {0x2c + i: f"B{i + 1:02}" for i in range(7)}
LV = {"base": (), "shift": (0x10,), "altgr": (0x11, 0x12), "shift+altgr": (0x10, 0x11, 0x12), "caps": ("caps",)}

def loaded():
    """The layouts in the language list of this session."""
    n = u.GetKeyboardLayoutList(0, None)
    a = (P * n)()
    return set(a[:u.GetKeyboardLayoutList(n, a)])

def dump(hkl):
    keys = {}
    for sc, iso in ISO.items():
        vk = u.MapVirtualKeyExW(sc, 3, hkl)
        row = {}
        for lv, mods in LV.items():
            st = (ctypes.c_ubyte * 256)()
            for m in mods:
                if m == "caps": st[0x14] = 1
                else: st[m] = 0x80
            buf = ctypes.create_unicode_buffer(16)
            n = u.ToUnicodeEx(vk, sc, st, buf, 16, 4, hkl)   # 4: keep the dead-key state
            if n: row[lv] = ("DEAD:" + buf.value[:1]) if n < 0 else buf[:n]
        keys[iso] = row
    return keys

out = {}
before = loaded()
root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Keyboard Layouts")
for i in range(winreg.QueryInfoKey(root)[0]):
    klid = winreg.EnumKey(root, i)
    try:
        with winreg.OpenKey(root, klid) as k:
            name = winreg.QueryValueEx(k, "Layout Text")[0]
    except FileNotFoundError:
        print("no name", klid); continue
    hkl = u.LoadKeyboardLayoutW(klid, 0x80)     # 0x80: tell no other program
    if not hkl: print("not loaded", klid, name); continue
    try:
        out[klid.lower()] = {"name": name, "hkl": f"{hkl & 0xffffffff:08x}", "keys": dump(hkl)}
    finally:
        if hkl not in before: u.UnloadKeyboardLayout(hkl)
for hkl in loaded() - before:                   # one that Windows did not let go at first
    u.UnloadKeyboardLayout(hkl)
with open("all.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False)
print(len(out), "layouts written to all.json")      # no character of a layout: the console may lack it
print(len(before), "layouts loaded before,", len(loaded()), "after")
