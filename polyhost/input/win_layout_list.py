"""The layouts in the language list of the Windows user: read them, take some out.

Windows keeps the files of its own layouts, so nothing is deleted here and no administrator is
needed. An input method (Japanese, Chinese) is never listed: it is not a layout.

A layout that PolyHost removed can stay loaded until the user signs out. The taskbar then
still offers it, and neither the settings of Windows nor its language list has it
(leftovers()).
"""
import base64
import ctypes
import json
import logging
import re
import subprocess

from polyhost.i18n import M_
from polyhost.input.os_layouts import LayoutError, SystemLayout
from polyhost.input.win_keyboards import loaded_hkls, read_layout_ids

log = logging.getLogger("PolyHost")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_READ_FAILED = M_("Windows did not give its list of keyboard layouts ({error})")
_FAILED = M_("Windows did not remove the layout ({error})")
_LAST = M_("The display language of Windows must keep one keyboard layout")
_STILL_LOADED = M_("Windows still shows removed layouts. Sign out and in again to clear them")
#: The layout numbers that win_install gives (_FIRST_ID and up). A layout that another program
#: installed is never unloaded.
_OUR_IDS = range(0xC00, 0x1000)
_TIP = re.compile(r"[0-9A-Fa-f]{4}:([0-9A-Fa-f]{8})")

#: $home_tag is the language that must keep a layout: the display language, else the first.
_START = """$ErrorActionPreference = 'Stop'
$WarningPreference = 'SilentlyContinue'
$list = Get-WinUserLanguageList
$home_tag = $list[0].LanguageTag
foreach ($l in $list) { if ($l.LanguageTag -eq (Get-UICulture).Name) { $home_tag = $l.LanguageTag } }
"""
_READ = _START + """$out = @($list | ForEach-Object { @{ tag = $_.LanguageTag; name = $_.LocalizedName;
  tips = @($_.InputMethodTips); home = ($_.LanguageTag -eq $home_tag) } })
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -Compress -Depth 4 $out)))"""
#: A language without any layout left goes too: Windows gives it a layout again otherwise.
_DROP = _START + """$drop = @(%s)
foreach ($l in @($list)) {
  $count = $l.InputMethodTips.Count
  foreach ($tip in @($l.InputMethodTips)) {
    if ($drop -contains ($l.LanguageTag + ' ' + $tip)) { [void]$l.InputMethodTips.Remove($tip) } }
  if ($count -and -not $l.InputMethodTips.Count) {
    if ($l.LanguageTag -eq $home_tag) { exit 5 }
    [void]$list.Remove($l) } }
Set-WinUserLanguageList $list -Force
foreach ($l in Get-WinUserLanguageList) { foreach ($tip in $l.InputMethodTips) {
  if ($drop -contains ($l.LanguageTag + ' ' + $tip)) { throw 'the layout is still in the list' } } }"""


def _run(script, failed) -> str:
    from polyhost.input.win_install import _powershell  # noqa: PLC0415 - Windows only
    try:
        done = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-WindowStyle",
                               "Hidden", "-Command", script], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=60,
                              creationflags=_CREATE_NO_WINDOW, check=False)
    except (AttributeError, OSError, subprocess.SubprocessError) as e:
        raise LayoutError(failed.format(error=e)) from None
    text = done.stdout.decode("utf-8", "replace").strip()
    if done.returncode == 5:
        raise LayoutError(_LAST)
    if done.returncode:
        log.warning("The keyboard layout list of Windows: %s", text)
        raise LayoutError(failed.format(error=text.partition("\n")[0].strip()))
    return text


def read(title, is_ours) -> list:
    """The SystemLayouts. `title(klid)` gives the name of a layout, `is_ours(klid)` says that
    PolyHost made it."""
    text = _run(_READ, _READ_FAILED)
    try:
        # The last line: Windows can print a warning about the display language before it.
        languages = json.loads(base64.b64decode(text.splitlines()[-1], validate=True))
    except (IndexError, ValueError) as e:
        raise LayoutError(_READ_FAILED.format(error=e)) from None
    out = []
    for language in languages if isinstance(languages, list) else [languages]:
        tips = language["tips"] or []
        for tip in tips:
            found = _TIP.fullmatch(tip)
            if found and not is_ours(found[1].lower()):
                out.append(SystemLayout(f"{language['tag']} {tip}", language["name"],
                                        title(found[1].lower()),
                                        needed=language["home"] and len(tips) == 1))
    return out


def drop(ids) -> None:
    for i in ids:
        if not re.fullmatch(r"[A-Za-z0-9-]+ [0-9A-Fa-f]{4}:[0-9A-Fa-f]{8}", i):
            raise LayoutError(_FAILED.format(error=i))
    log.info("Removing from the keyboard layouts of Windows (the user's click): %s", ", ".join(ids))
    _run(_DROP % ",".join(f"'{i}'" for i in ids), _FAILED)


# ---- Loaded, but not installed any more ---------------------------------------------------

def _leftover_hkls() -> list:
    """The 32-bit handles of layouts of ours that are loaded without an entry in the registry."""
    try:
        known = read_layout_ids()
    except (ImportError, OSError) as e:
        log.warning("Cannot read the keyboard layouts of Windows: %s", e)
        return []
    handles = {h & 0xFFFFFFFF for h in loaded_hkls()}
    return sorted(h for h in handles if h >> 28 == 0xF and (h >> 16) & 0xFFF in _OUR_IDS
                  and (h >> 16) & 0xFFF not in known)


def _language_name(langid) -> str:
    text = ctypes.create_unicode_buffer(120)
    found = ctypes.WinDLL("kernel32").GetLocaleInfoW(langid, 2, text, 120)  # LOCALE_SLOCALIZEDDISPLAYNAME
    return text.value if found else f"{langid:04x}"


def leftovers() -> list:
    return [SystemLayout(f"loaded {h:08x}", _language_name(h & 0xFFFF), f"{h:08x}", gone=True)
            for h in _leftover_hkls()]


def unload_leftovers(ids=None) -> list:
    """Unload these leftovers (SystemLayout.id), all of them without `ids`. Returns the
    handles that Windows did not let go."""
    wanted = [h for h in _leftover_hkls() if ids is None or f"loaded {h:08x}" in ids]
    if not wanted:
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)       # own signatures
    user32.UnloadKeyboardLayout.argtypes = [ctypes.c_void_p]
    for h in wanted:
        # A handle is sign-extended to the size of a pointer.
        if not user32.UnloadKeyboardLayout(ctypes.c_void_p(h - (1 << 32))):
            log.info("Windows did not unload %08x: %s", h,
                     ctypes.FormatError(ctypes.get_last_error()).strip())
    left = [h for h in _leftover_hkls() if h in wanted]
    log.info("Removed keyboard layouts that were still loaded: %s; still there: %s",
             [f"{h:08x}" for h in wanted], [f"{h:08x}" for h in left])
    return left


def remove(ids) -> None:
    """Take these layouts (SystemLayout.id) away, listed or left over."""
    loaded = [i for i in ids if i.startswith("loaded ")]
    listed = [i for i in ids if i not in loaded]
    if listed:
        drop(listed)
    if loaded and unload_leftovers(loaded):
        raise LayoutError(_STILL_LOADED)
