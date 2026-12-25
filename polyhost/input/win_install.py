"""Install a user language, or a built-in one that Windows has no layout for, as a keyboard
layout on Windows.

⚠️ Only the user's own click in a PolyHost window installs a layout. No MCP tool and no
control-socket method calls this module (maintainer's decision, 2026-12-22).

⚠️ Offered only with the setting `dev_win_layout_install` until it is tested on a real
Windows 11 x64 computer: win32k.sys, a part of the kernel, reads the file, and memory
integrity (HVCI) and Smart App Control are not tested.

Windows loads a layout only from System32, so writing the DLL and its registry key needs
administrator rights: one step, which Windows asks the user to allow. That step is a short
PowerShell command with nothing but .NET calls. It reads the files that this process wrote
to a temporary folder ONCE, compares their SHA-256 with the values in the command, and
writes those bytes: another program cannot change them in between. The rest, the user's own
language list, needs no rights.

Each version of a layout has a new file name and a new layout number: Windows keeps the old
contents for a number that it has loaded (measured, polykybd-claude docs/investigations/
cldr-keyboard/proposals/route-b-feasibility.md).
"""
import ctypes
import hashlib
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time

from polyhost.i18n import M_
from polyhost.input import win_layout_list
from polyhost.input.win_keyboards import (KEYBOARD_LAYOUTS_KEY, klid_from_hkl, loaded_hkls, powershell,
                                          read_layout_ids)
from polyhost.services import builtin_layout, user_languages, win_layout
from polyhost.services.win_layout import SPACE, WinLayoutError, us_keys

log = logging.getLogger("PolyHost")

_CANCELLED = M_("Windows did not get the permission of an administrator")
_FAILED = M_("Windows did not add the layout ({error})")
_BITS = M_("the 32-bit version of PolyHost cannot install a layout on this Windows")
_ARM = M_("Windows on ARM cannot use this keyboard layout")

_KEY = KEYBOARD_LAYOUTS_KEY
#: Files of removed layouts that were still loaded; the next elevated step deletes them.
_LEFT = r"SOFTWARE\PolyKybd\OldKeyboardLayouts"
#: Values of our own in the registry key of a layout.
_TAG, _VERSION = "PolyKybd Tag", "PolyKybd Version"
#: The switcher of Windows shows this one. Without it, it shows the text or the language.
_TITLE = "Layout Display Name"
_FILE_NAME = re.compile(r"pk[0-9a-f]{6}\.dll")
_KLID = re.compile(r"a[0-9a-f]{3}0409")
#: Our layouts are a0c00409 with the Layout Id 0c00, a0c10409 with 0c01 and so on.
_FIRST_KLID, _FIRST_ID, _COUNT = 0xA0C0, 0xC00, 0x400
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: The names input_helper.InputHelper and gui/user_layout_dialog.py use, as in xkb_install.
ERROR = WinLayoutError
IN_THREAD = True
#: The user can name a layout: generate(title=) and installed_title().
NAMES = True
layout_name = win_layout.layout_name


def unsupported() -> str:
    """⚠️ A 32-bit Windows is refused too: its kernel reads tables with 32-bit addresses,
    and win_layout writes 64-bit ones. Windows on ARM: a program made for x64, PolyHost
    too, cannot load an ARM64 layout file (error 193, Windows 11 25H2, 2026-12-25)."""
    if ctypes.sizeof(ctypes.c_void_p) == 4:
        return _BITS
    return _ARM if machine() == "arm64" else ""


def desktop():
    return "windows"


def needs_login(_tag) -> bool:
    return False


def machine() -> str:
    """The processor of this Windows, also from an emulated Python."""
    names = " ".join(os.environ.get(n, "") for n in ("PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432"))
    try:
        native = ctypes.c_uint16(0)
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.IsWow64Process2.argtypes = [ctypes.c_void_p] * 3
        if kernel.IsWow64Process2(kernel.GetCurrentProcess(), ctypes.byref(ctypes.c_uint16(0)),
                                  ctypes.byref(native)):
            return {0xAA64: "arm64", 0x8664: "x64"}.get(native.value, "x86")
    except (AttributeError, OSError):
        pass                             # before Windows 10 1709
    return "arm64" if "ARM64" in names else "x64" if "AMD64" in names else "x86"


# ---- What a system layout types -----------------------------------------------------------

def read_layout(klid) -> dict | None:
    """win_layout.us_keys() of an installed layout, None when Windows cannot load it."""
    user32 = ctypes.WinDLL("user32")
    ptr = ctypes.c_void_p
    user32.LoadKeyboardLayoutW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint]
    user32.LoadKeyboardLayoutW.restype = ptr
    user32.UnloadKeyboardLayout.argtypes = [ptr]
    user32.MapVirtualKeyExW.argtypes = [ctypes.c_uint, ctypes.c_uint, ptr]
    user32.ToUnicodeEx.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_char_p,
                                   ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint, ptr]
    user32.GetKeyboardLayout.argtypes = [ctypes.c_uint]
    user32.GetKeyboardLayout.restype = ptr
    user32.ActivateKeyboardLayout.argtypes = [ptr, ctypes.c_uint]
    active = user32.GetKeyboardLayout(0)
    # Loading can make the layout the active one, so one that is loaded is not loaded again.
    found = next((h for h in loaded_hkls() if klid_from_hkl(h, read_layout_ids()) == klid.lower()), None)
    hkl = found or user32.LoadKeyboardLayoutW(klid, 0x80)     # KLF_NOTELLSHELL
    if not hkl:
        return None
    try:
        return {code: tuple(translate(user32, hkl, code, mods) for mods in ("", "s", "c", "g", "sg"))
                for code in set(win_layout.CODES.values())}
    finally:
        if not found:
            if user32.GetKeyboardLayout(0) != active:
                user32.ActivateKeyboardLayout(active, 0)
            user32.UnloadKeyboardLayout(hkl)


def translate(user32, hkl, code, mods):
    """What a key types with "s" Shift, "c" Caps Lock, "g" AltGr: a string or ("dead", mark)."""
    state = bytearray(256)
    for m, vks in (("s", (0x10, 0xA0)), ("g", (0x11, 0xA2, 0x12, 0xA5))):
        if m in mods:
            for vk in vks:
                state[vk] = 0x80
    state[0x14] = "c" in mods
    out = ctypes.create_unicode_buffer(16)
    vk = user32.MapVirtualKeyExW(code, 3, hkl)                # MAPVK_VSC_TO_VK_EX
    # 4: leave the dead key state of the keyboard alone (Windows 10 1607 and later).
    n = user32.ToUnicodeEx(vk, code, bytes(state), out, 16, 4, hkl)
    if n < 0:
        return _mark(out[0])
    text = out[:n]
    return text if code == SPACE or text.isprintable() else ""


def _mark(char):
    """("dead", combining mark) of the character that Windows gives for a dead key."""
    from polyhost.services.user_lang_outputs import DEAD_GLYPHS
    return next((("dead", m) for m in DEAD_GLYPHS if win_layout.accent(m) == char), "")


def generate(tag, keys, override=False, title=""):
    """The win_layout.Layout of a language, on the base layout of this system."""
    def read(klid):
        return (read_layout(klid) if klid != "00000409" else None) or us_keys()
    return win_layout.generate(tag, keys, override, read, title)


# ---- The registry -------------------------------------------------------------------------

def _entries() -> dict:
    """{KLID: {value name: value}} of every keyboard layout of this Windows."""
    import winreg  # noqa: PLC0415 - Windows only
    out = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _KEY) as root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            klid = winreg.EnumKey(root, i)
            with winreg.OpenKey(root, klid) as key:
                values = {}
                for j in range(winreg.QueryInfoKey(key)[1]):
                    name, value, _kind = winreg.EnumValue(key, j)
                    values[name] = value
            out[klid.lower()] = values
    return out


def _ours() -> dict:
    """{KLID: values} of the layouts this module installed. The elevated step deletes what
    is listed here, so every name is checked."""
    out = {}
    try:
        entries = _entries()
    except (ImportError, OSError) as e:
        log.warning("Cannot read the keyboard layouts of Windows: %s", e)
        return {}
    for klid, values in entries.items():
        tag = str(values.get(_TAG, ""))
        try:
            user_languages.check_tag(builtin_layout.language_tag(tag))
        except user_languages.UserLanguageError:
            continue
        if _KLID.fullmatch(klid) and _FILE_NAME.fullmatch(str(values.get("Layout File"))):
            out[klid] = values
    return out


def klids(tag) -> list[str]:
    """The KLIDs of a language's layout. Several when old versions were kept, see install()."""
    return [k for k, v in _ours().items() if layout_name(v[_TAG]) == layout_name(tag)]


def is_ours(klid) -> bool:
    return bool(_KLID.fullmatch(klid or "")) and klid in _ours()


def installed(tag) -> str | None:
    """What Layout.text was at the installation, None without a layout in the user's list."""
    ours = _ours()
    for klid in klids(tag):
        if klid in _user_klids():
            return str(ours[klid].get(_VERSION, ""))
    return None


def installed_title(tag) -> str:
    """The user's own name of the installed layout, "" without one."""
    ours, used = _ours(), _user_klids()
    return next((str(ours[k].get(_TITLE, "")) for k in klids(tag) if k in used), "")


def installed_tags() -> list[str]:
    return sorted({v[_TAG] for v in _ours().values()})


def _user_klids() -> set:
    """The layouts in the language list of this user."""
    ids = {}
    try:
        for klid, values in _entries().items():
            if "Layout Id" in values:
                ids[int(str(values["Layout Id"]), 16)] = klid
    except (ImportError, OSError, ValueError) as e:
        log.warning("Cannot read the keyboard layouts of Windows: %s", e)
    return {klid_from_hkl(h, ids) for h in loaded_hkls()}


def _shared() -> bool:
    """Does this computer have more than one user account?"""
    import winreg  # noqa: PLC0415 - Windows only
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList") as root:
            names = [winreg.EnumKey(root, i) for i in range(winreg.QueryInfoKey(root)[0])]
    except OSError:
        return True
    return sum(n.startswith(("S-1-5-21-", "S-1-12-1-")) for n in names) > 1


def _free_number(text) -> int:
    """The number of a new layout, from its contents: a number that was used for another
    version since the last sign-in would show that one."""
    entries = _entries()
    ids = {str(v.get("Layout Id", "")).lower() for v in entries.values()}
    used = {(h >> 16) & 0xFFF for h in loaded_hkls() if (h >> 28) & 0xF == 0xF}
    start = int(text[-8:], 16)
    for i in range(_COUNT):
        n = (start + i) % _COUNT
        if f"{_FIRST_KLID + n:04x}0409" not in entries and f"{_FIRST_ID + n:04x}" not in ids \
                and _FIRST_ID + n not in used:
            return n
    raise WinLayoutError(_FAILED.format(error="no free layout number"))


# ---- The elevated step --------------------------------------------------------------------

def _quote(text):
    """A PowerShell string that nothing is replaced in."""
    if '"' in text or "\n" in text or "\r" in text:
        raise WinLayoutError(f"not a file name: {text!r}")
    # PowerShell ends the string at a typographic quote too.
    return "'" + re.sub("(['\u2018-\u201b])", r"\1\1", text) + "'"


#: Ends ctfmon.exe of this session, which Windows starts again by itself. It switches the
#: layouts, and it reads their numbers from the registry only once: the second new layout after
#: a sign-in stayed on the list and could not be selected (Windows Server 2025, 2026-12-25).
_RESTART_SWITCHER = ("try{$me=[Diagnostics.Process]::GetCurrentProcess().SessionId;"
                     "foreach($p in [Diagnostics.Process]::GetProcessesByName('ctfmon'))"
                     "{if($p.SessionId -eq $me){$p.Kill()}}}catch{}")


def _script(files, new, old, old_files) -> str:
    """The PowerShell command. `files`: [(source, SHA-256, folder, name)]. `new`: (KLID,
    {value: text}) or None. `old`: KLIDs to delete, `old_files`: their files.

    Exit codes: 2 a file, 3 the new layout, 4 the old one. PowerShell itself exits with 1
    when it cannot read the command."""
    lines = ["$ErrorActionPreference='Stop'", "$step=2", "try{",
             "$sha=[Security.Cryptography.SHA256]::Create()",
             "$lm=[Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')",
             "$sys=[Environment]::GetFolderPath('System')",
             "$x86=[Environment]::GetFolderPath('SystemX86')"]
    for source, digest, folder, name in files:
        to = f"$to=[IO.Path]::Combine(${folder},{_quote(name)})"
        lines += [f"$b=[IO.File]::ReadAllBytes({_quote(source)})",
                  f"if([BitConverter]::ToString($sha.ComputeHash($b)).Replace('-','') -ne "
                  f"{_quote(digest.upper())}){{throw 'changed'}}", to,
                  "if(-not [IO.File]::Exists($to)){[IO.File]::WriteAllBytes($to,$b)}"
                  "elseif([Convert]::ToBase64String([IO.File]::ReadAllBytes($to)) -cne "
                  "[Convert]::ToBase64String($b)){throw 'exists'}"]
    lines.append("$step=3")
    if new:
        klid, values = new
        # Another installation can have taken the number since _free_number().
        lines.append(f"if($lm.OpenSubKey({_quote(_KEY + chr(92) + klid)})){{throw 'taken'}}")
        lines.append(f"$k=$lm.CreateSubKey({_quote(_KEY + chr(92) + klid)})")
        lines += [f"$k.SetValue({_quote(n)},{_quote(v)})" for n, v in values.items()]
        lines.append("$k.Close()")
    lines += ["$step=4", f"$left=$lm.CreateSubKey({_quote(_LEFT)})"]
    lines += [f"$lm.DeleteSubKeyTree({_quote(_KEY + chr(92) + k)},$false)" for k in old]
    lines += [f"$left.SetValue({_quote(n)},'')" for n in old_files]
    lines += [f"$left.DeleteValue({_quote(name)},$false)" for *_, name in files]
    lines += ["foreach($n in $left.GetValueNames()){if($n -cnotmatch '^pk[0-9a-f]{6}\\.dll$'){continue}",
              "try{foreach($d in $sys,$x86){[IO.File]::Delete([IO.Path]::Combine($d,$n))}",
              "$left.DeleteValue($n)}catch{}}", *([_RESTART_SWITCHER] if new else []),
              "exit 0", "}catch{exit $step}"]
    # No ";" next to a brace: PowerShell cannot read "};elseif". A name can hold "{;".
    return "\0".join(lines).replace("{\0", "{").replace("\0}", "}").replace("\0", ";")


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("fMask", ctypes.c_ulong), ("hwnd", ctypes.c_void_p),
                ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p),
                ("lpParameters", ctypes.c_wchar_p), ("lpDirectory", ctypes.c_wchar_p),
                ("nShow", ctypes.c_int), ("hInstApp", ctypes.c_void_p),
                ("lpIDList", ctypes.c_void_p), ("lpClass", ctypes.c_wchar_p),
                ("hkeyClass", ctypes.c_void_p), ("dwHotKey", ctypes.c_uint32),
                ("hIcon", ctypes.c_void_p), ("hProcess", ctypes.c_void_p)]


def _elevated(script) -> int:
    """Run a PowerShell command as administrator: Windows asks the user. Its exit code."""
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ole = ctypes.WinDLL("ole32")
    info = _ShellExecuteInfo(
        fMask=0x40 | 0x100,              # SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC
        lpVerb="runas", lpFile=powershell(), nShow=0,
        lpParameters=f'-NoProfile -NonInteractive -WindowStyle Hidden -Command "{script}"')
    info.cbSize = ctypes.sizeof(info)
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    started = ole.CoInitializeEx(None, 2 | 4)
    try:
        if not shell.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            raise WinLayoutError(_CANCELLED if error == 1223 else
                                 _FAILED.format(error=ctypes.FormatError(error).strip()))
        try:
            if kernel.WaitForSingleObject(info.hProcess, 120_000):
                raise WinLayoutError(_FAILED.format(error="timeout"))
            code = ctypes.c_uint32(1)
            kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
            return code.value
        finally:
            kernel.CloseHandle(info.hProcess)
    finally:
        if started in (0, 1):
            ole.CoUninitialize()


def _run_elevated(script):
    code = _elevated(script)
    if code:
        raise WinLayoutError(_FAILED.format(error=f"step {code}"))


def _switcher_runs() -> bool:
    try:
        return "ctfmon" in subprocess.run(
            ["tasklist", "/fi", "IMAGENAME eq ctfmon.exe", "/nh"], capture_output=True, text=True,
            errors="replace", timeout=20, creationflags=_CREATE_NO_WINDOW, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return False


def _wait_for_switcher():
    """Until ctfmon.exe runs again after _RESTART_SWITCHER; start it when Windows does not."""
    for _ in range(20):
        time.sleep(.5)
        if _switcher_runs():
            return
    log.warning("Windows did not start ctfmon.exe again: starting it")
    try:
        subprocess.Popen([os.path.join(os.path.dirname(powershell()), "..", "..", "ctfmon.exe")])
    except OSError as e:
        log.warning("Cannot start ctfmon.exe: %s", e)


# ---- Install and remove -------------------------------------------------------------------

#: The user's language list: the layouts `old` out, the layout `new` in. It goes into the
#: language of its own tag, so the taskbar shows that language and not the first one of the
#: list. Windows accepts pcm-Latn-NG, not pcm-NG, and numbers such a language only once it is
#: in the list. A language that Windows refuses: into the first one, as win_helper._TURN_ON
#: does. The key AddedLanguages has each language added here with the layouts Windows gave it:
#: it is removed when this run takes our layout out and no other one is left in it. A language
#: without our layout stays: the user can have removed it and added it again.
_LIST = r"""$ErrorActionPreference = 'Stop'
$old = @(%s)
$new = '%s'
$tag = %s
$key = 'HKCU:\Software\PolyKybd\AddedLanguages'
if (-not (Test-Path $key)) { [void](New-Item $key -Force) }
$list = Get-WinUserLanguageList
foreach ($language in @($list)) {
  $ours = $false
  foreach ($tip in @($language.InputMethodTips)) {
    if ($old -contains $tip.Split(':')[1]) {
      $ours = $true; [void]$language.InputMethodTips.Remove($tip) } }
  $given = (Get-Item $key).GetValue($language.LanguageTag)
  if ($ours -and $given -ne $null -and $list.Count -gt 1 -and
      -not @($language.InputMethodTips | Where-Object { $given.Split(' ') -notcontains $_ }).Count) {
    [void]$list.Remove($language) } }
Set-WinUserLanguageList $list -Force
$list = Get-WinUserLanguageList
foreach ($name in (Get-Item $key).GetValueNames()) {
  if (@($list | ForEach-Object { $_.LanguageTag }) -notcontains $name) { Remove-ItemProperty $key $name } }
if (-not $new) { exit 0 }
$forms = @($tag)
try {
  $null = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
  $script = [Windows.Globalization.Language]::new($tag).Script
  if (-not $script -or $script -eq 'Zyyy') { $script = 'Latn' }       # Zyyy: not known
  $forms += $tag.Split('-')[0] + '-' + $script + '-' + $tag.Split('-')[-1] } catch { }
$done = $false
foreach ($form in $forms) {
  if ($done) { break }
  try {
    $before = @($list | ForEach-Object { $_.LanguageTag })
    $name = (New-WinUserLanguageList $form)[0].LanguageTag
    $own = $list | Where-Object { $_.LanguageTag -eq $name } | Select-Object -First 1
    $added = -not $own
    if ($added) {
      $list.Add($form)
      Set-WinUserLanguageList $list -Force
      $list = Get-WinUserLanguageList
      $own = $list | Where-Object { $before -notcontains $_.LanguageTag } | Select-Object -First 1
      if (-not $own) { continue }
      Set-ItemProperty $key $own.LanguageTag ($own.InputMethodTips -join ' ') }
    $number = $own.InputMethodTips[0].Split(':')[0]
    if ($added) { $own.InputMethodTips.Clear() }
    $own.InputMethodTips.Add($number + ':' + $new)
    Set-WinUserLanguageList $list -Force
    $done = [bool]((Get-WinUserLanguageList).InputMethodTips -match $new) } catch { }
  if (-not $done) {
    $list = Get-WinUserLanguageList
    foreach ($language in @($list)) {
      if ($before -notcontains $language.LanguageTag) { [void]$list.Remove($language) } } } }
if ($done) { exit 0 }
$first = $list | Where-Object { $_.InputMethodTips.Count } | Select-Object -First 1
if (-not $first) { $first = $list[0]; $language = '0409' }
else { $language = $first.InputMethodTips[0].Split(':')[0] }
$first.InputMethodTips.Add($language + ':' + $new)
Set-WinUserLanguageList $list -Force
if (-not ((Get-WinUserLanguageList).InputMethodTips -match $new)) {
  throw 'the layout is not in the list afterwards' }"""


def _change_list(new, old, tag):
    script = _LIST % (",".join(f"'{k}'" for k in old), new, _quote(tag))
    try:
        done = subprocess.run([powershell(), "-NoProfile", "-NonInteractive", "-WindowStyle",
                               "Hidden", "-Command", script], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=60,
                              creationflags=_CREATE_NO_WINDOW, check=False)
    except (OSError, subprocess.SubprocessError) as e:
        raise WinLayoutError(_FAILED.format(error=e)) from None
    if done.returncode:
        text = done.stdout.decode("utf-8", "replace").strip()
        log.warning("The keyboard layout list, %s in, %s out: %s", new or "none", old, text)
        raise WinLayoutError(_FAILED.format(error=text.partition("\n")[0].strip()))
    if old:                              # else the taskbar shows them until the next sign-in
        win_layout_list.unload_leftovers()


def install(layout) -> str:
    """Install a win_layout.Layout; Windows asks the user to allow it. Always returns "":
    nothing is left to do. Raises WinLayoutError.

    With several accounts on the computer an update keeps the old version: the language list
    of another account can have it, and nobody but that account can change the list. remove()
    deletes every version, for all accounts."""
    if (why := unsupported()):
        raise WinLayoutError(why)
    ours = _ours()
    old = klids(layout.tag)
    same = [k for k in old if ours[k].get(_VERSION) == layout.text]
    if same:                             # another user of this computer has it
        if same[0] not in _user_klids():
            _change_list(same[0], [], layout.tag)
        return ""
    n = _free_number(layout.text)
    klid = f"{_FIRST_KLID + n:04x}0409"
    values = {"Layout File": layout.file, "Layout Id": f"{_FIRST_ID + n:04x}",
              "Layout Text": layout.name, _TAG: layout.tag, _VERSION: layout.text}
    if layout.title:
        values[_TITLE] = layout.title
    folder = tempfile.mkdtemp(prefix="polykybd-layout-")
    try:
        files = []
        for target, kind in (("sys", machine()), ("x86", "x86")):
            data, path = layout.dll(kind), os.path.join(folder, target + ".dll")
            with open(path, "wb") as f:
                f.write(data)
            files.append((path, hashlib.sha256(data).hexdigest(), target, layout.file))
        log.info("Installing the keyboard layout %s as %s (the user's click)", layout.tag, klid)
        gone, switcher = [] if _shared() else old, _switcher_runs()
        _run_elevated(_script(files, (klid, values), gone, [ours[k]["Layout File"] for k in gone]))
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if switcher:
        _wait_for_switcher()
    _change_list(klid, old, layout.tag)
    return ""


def remove(*tags) -> None:
    """Remove the layouts of these language tags; Windows asks the user once to allow it. The
    language list is changed after that: a "no" changes nothing."""
    ours, old = _ours(), [k for tag in tags for k in klids(tag)]
    if not old:
        return
    _run_elevated(_script([], None, old, [ours[k]["Layout File"] for k in old]))
    _change_list("", old, "")
