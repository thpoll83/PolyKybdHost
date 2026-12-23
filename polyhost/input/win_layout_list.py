"""The layouts in the language list of the Windows user: read them, take some out.

Windows keeps the files of its own layouts, so nothing is deleted here and no administrator is
needed. An input method (Japanese, Chinese) is never listed: it is not a layout.
"""
import base64
import json
import logging
import re
import subprocess

from polyhost.i18n import M_
from polyhost.input.os_layouts import LayoutError, SystemLayout

log = logging.getLogger("PolyHost")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_READ_FAILED = M_("Windows did not give its list of keyboard layouts ({error})")
_FAILED = M_("Windows did not remove the layout ({error})")
_LAST = M_("The display language of Windows must keep one keyboard layout")
_TIP = re.compile(r"[0-9A-Fa-f]{4}:([0-9A-Fa-f]{8})")

#: $home_tag is the language that must keep a layout: the display language, else the first.
_START = """$ErrorActionPreference = 'Stop'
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
        languages = json.loads(base64.b64decode(text, validate=True))
    except ValueError as e:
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
