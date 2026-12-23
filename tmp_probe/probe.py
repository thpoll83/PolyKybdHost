import ctypes, sys, time, subprocess, collections
from ctypes import wintypes
sys.path.insert(0, ".")
from unittest.mock import patch
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLineEdit
from polyhost.input import win_helper
from pynput.keyboard import Key, Controller
app = QApplication([])
w = QLineEdit(); w.show(); w.raise_(); w.activateWindow()
if len(sys.argv) > 1:                        # the other program
    QTest.qWaitForWindowActive(w, 5000); QTest.qWait(500)
    print("OTHER", hex(win_helper.WindowsInputHelper().foreground_hkl() or 0)); sys.exit()
h = win_helper.WindowsInputHelper(); h.turn_on_layout("00000407")
print("active", QTest.qWaitForWindowActive(w, 10000), [hex(x) for x in h.installed_hkls()])
u = ctypes.WinDLL("user32")
u.PeekMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint]
u.DispatchMessageW.argtypes = u.TranslateMessage.argtypes = [ctypes.c_void_p]
u.ActivateKeyboardLayout.argtypes = [ctypes.c_void_p, ctypes.c_uint]; u.ActivateKeyboardLayout.restype = ctypes.c_void_p
u.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
u.GetForegroundWindow.restype = ctypes.c_void_p
seen = collections.Counter()
def pump(lo, hi):
    m = wintypes.MSG()
    while u.PeekMessageW(ctypes.byref(m), None, lo, hi, 1):
        seen[hex(m.message)] += 1
        u.TranslateMessage(ctypes.byref(m)); u.DispatchMessageW(ctypes.byref(m))
def space():
    c = Controller(); c.press(Key.cmd); c.press(Key.space); c.release(Key.cmd); c.release(Key.space)
def wait(f, t=.6):
    e = time.monotonic() + t
    while time.monotonic() < e:
        f(); time.sleep(.01)
cur = lambda: hex(h.foreground_hkl() or 0)
def other(h_):
    return next(x for x in h.installed_hkls() if hex(x) != h_)
def out():
    r = subprocess.run([sys.executable, __file__, "x"], capture_output=True, text=True)
    w.activateWindow(); QTest.qWaitForWindowActive(w, 3000); QTest.qWait(500)
    return r.stdout.strip()[-40:] + r.stderr[-200:]
V = {
 "none": lambda: (space(), wait(lambda: None)),
 "range": lambda: (space(), wait(lambda: pump(0x50, 0x51))),
 "native": lambda: (space(), wait(lambda: pump(0, 0))),
 "qt": lambda: (space(), wait(app.processEvents)),
 "activate": lambda: u.ActivateKeyboardLayout(other(cur()), 0),
 "activate_process": lambda: u.ActivateKeyboardLayout(other(cur()), 0x100),
 "post": lambda: (u.PostMessageW(u.GetForegroundWindow(), 0x50, 0, other(cur())), wait(lambda: pump(0x50, 0x51))),
}
for name, f in V.items():
    for i in range(2):
        seen.clear(); a = cur(); f(); b = cur(); s = dict(seen)
        QTest.qWait(700); c = cur()
        print(f"{name:17} {a} -> {b} | later {c} | {'OK' if a != b and b == c else 'NO'} | next program: {out()} | back {cur()} | {s}", flush=True)
