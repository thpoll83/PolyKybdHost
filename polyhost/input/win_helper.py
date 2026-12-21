import ctypes
import locale
import subprocess
import sys
from polyhost.input.input_helper import InputHelper

# Under pythonw.exe (and any consoleless parent) Windows allocates a fresh
# console window for every child process unless CREATE_NO_WINDOW is passed.
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

#Get-WinUserLanguageList | ForEach-Object {
#    "$($_.LanguageTag): $($_.InputMethodTips -join ', ')"
#}

_WM_INPUTLANGCHANGEREQUEST = 0x0050
_KLF_ACTIVATE = 0x00000001

#: Keyboard layouts that are not their language's default layout. The LCID gives the
#: default one (0415 is Polish (Programmers)); pz-PL is Polish (214), KLID 00010415.
_KLID_OVERRIDE = {"pz-PL": "00010415"}

#: Languages whose Windows culture has more than one PolyKybd layout: code ->
#: (culture, KLID). Win+Space stops at the first layout of the culture, so for these
#: the default path keeps cycling until the foreground window's KLID matches too.
_LAYOUT_VARIANTS = {
    "pl-PL": ("pl-PL", "00000415"),   # Polish (Programmers)
    "pz-PL": ("pl-PL", "00010415"),   # Polish (214)
}

_KEYBOARD_LAYOUTS_KEY = r"SYSTEM\CurrentControlSet\Control\Keyboard Layouts"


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


def read_layout_ids():
    """{Layout Id: KLID} from HKLM\\...\\Keyboard Layouts (Windows only)."""
    import winreg  # noqa: PLC0415 - Windows only
    out = {}
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _KEYBOARD_LAYOUTS_KEY) as root:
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


class WindowsInputHelper(InputHelper):
    def __init__(self, poly_settings=None):
        super().__init__("windows")
        self.poly_settings = poly_settings
        self.list = None
        # Query the current input language inline (no Start-Job, which would
        # spawn a grandchild powershell.exe whose console CREATE_NO_WINDOW can't
        # suppress). We emit a single explicit "Culture: <name>" line rather than
        # letting PowerShell default-format the InputLanguage object: the live
        # object renders as a TABLE (a "Culture  Handle  LayoutName" header + a
        # data row), and the parser matched the header — returning the literal
        # "Culture   Handle LayoutName" as the current language, so no comparison
        # ever matched and language switching always failed. Emitting the value
        # ourselves is formatting-independent (and locale-independent).
        self.query = (
            "Add-Type -AssemblyName System.Windows.Forms\n"
            "$lang = [System.Windows.Forms.InputLanguage]::CurrentInputLanguage\n"
            "if ($lang -and $lang.Culture) { 'Culture: ' + $lang.Culture.Name }")
    
    def get_languages(self):
        if self.list is None:   # None = not queried yet; [] is a valid cached result
            try:
                # Emit an explicit "LanguageTag: <tag>" line per language rather
                # than letting PowerShell default-format the list — with 2+
                # languages it renders as a TABLE whose header row also starts
                # with "LanguageTag" (and carries no value), the same formatting
                # trap that broke get_current_language. ForEach-Object is
                # formatting- and locale-independent.
                result = subprocess.run(
                    ['powershell', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
                     '-Command',
                     "Get-WinUserLanguageList | ForEach-Object { 'LanguageTag: ' + $_.LanguageTag }"],
                    stdout=subprocess.PIPE, creationflags=_CREATE_NO_WINDOW, check=True)
                self.list = self._parse_language_tags(result.stdout)
            except subprocess.CalledProcessError as ex:
                self.log.warning("Exception when running Get-WinUserLanguageList: %s", ex)
        return self.list

    @staticmethod
    def _parse_language_tags(stdout):
        """Collect the IETF tags from 'LanguageTag: <tag>' lines, ignoring a bare
        table header (no colon). Accepts bytes or str.

        The value after the colon is split on whitespace, so a single line that
        carries several tags is expanded into one entry per tag. Some Windows /
        PowerShell builds don't enumerate the WinUserLanguageList in the pipeline,
        so 'LanguageTag: ' + $_.LanguageTag member-enumerates the whole list and
        joins it with the default $OFS (a space) into one line
        ('LanguageTag: en-AT en-US de-AT'). Without the split that arrives as a
        single bogus tag 'en-AT en-US de-AT', which matches no language (field log
        2026-06-20) and shows as one entry in the debug language menu."""
        tags = []
        for raw in stdout.splitlines():
            try:
                line = raw if isinstance(raw, str) else str(raw, encoding='utf-8')
            except UnicodeDecodeError:
                line = str(raw)
            line = line.strip()
            if line.startswith('LanguageTag') and ':' in line:
                tags.extend(line.split(':', 1)[1].split())
        return tags

    def get_current_language(self):
        """The input language of the FOREGROUND WINDOW.

        ⚠️ **Asking a fresh PowerShell process was the wrong question.**
        `InputLanguage.CurrentInputLanguage` is per-THREAD, so a brand-new
        process reports the system default, not what the window in front is
        typing in. It therefore never followed a Win+Space switch: the field
        log shows the same `ko-KR` on eight consecutive reads across eight
        presses that were demonstrably landing (2026-09-22). `set_language`
        compares against this value to decide when to stop cycling, so a
        stuck read means it can never succeed — it presses N times, never
        sees the target, and reports failure for a switch that worked.

        `GetKeyboardLayout(<foreground thread>)` asks about the right thread.
        PowerShell stays as the fallback for the case that has no answer: no
        foreground window at all, which a headless or freshly-started process
        can genuinely hit."""
        ok, value = self._current_language_win32()
        if ok:
            return True, value
        self.log.debug("Win32 layout read unavailable (%s); using PowerShell", value)
        return self._current_language_powershell()

    def _current_language_win32(self):
        """`(True, "de-AT")` from the foreground window's keyboard layout."""
        try:
            user32 = ctypes.windll.user32
        except AttributeError as ex:      # not Windows
            return False, f"no user32 ({ex})"
        try:
            # Pin the signatures: HKL and HWND are pointer-sized, and the
            # default `int` restype truncates them on 64-bit.
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
            user32.GetKeyboardLayout.argtypes = [ctypes.c_uint32]
            user32.GetKeyboardLayout.restype = ctypes.c_void_p

            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                # ⚠️ Do NOT fall through to GetKeyboardLayout(0) here — thread
                # id 0 means "the calling thread", which is the very thing
                # that made the PowerShell answer useless.
                return False, "no foreground window"
            thread_id = user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), None)
            hkl = user32.GetKeyboardLayout(thread_id)
        except (AttributeError, OSError, ValueError) as ex:
            return False, f"{type(ex).__name__}: {ex}"
        if not hkl:
            return False, "GetKeyboardLayout returned 0"
        # The low word of an HKL is the LANGID, which is the LCID that
        # `locale.windows_locale` is keyed by — the same table
        # `_set_language_native` uses in the opposite direction.
        langid = hkl & 0xFFFF
        culture = locale.windows_locale.get(langid)
        if not culture:
            return False, f"no culture for LANGID 0x{langid:04x}"
        self.log.debug("Foreground layout: HKL=0x%x LANGID=0x%04x -> %s",
                       hkl, langid, culture)
        return True, culture.replace("_", "-")

    def _current_language_powershell(self):
        try:
            result = subprocess.run(
                ['powershell', '-NoProfile', '-NonInteractive', '-Sta', '-WindowStyle', 'Hidden',
                 '-Command', self.query],
                stdout=subprocess.PIPE, creationflags=_CREATE_NO_WINDOW, check=True)
            return self._parse_current_culture(result.stdout)
        except subprocess.CalledProcessError as ex:
            msg = str(ex)
            self.log.warning("Exception when running script block: %s", msg)
            return False, msg

    @staticmethod
    def _parse_current_culture(stdout):
        """Extract the IETF culture (e.g. 'en-US') from the query output.

        Matches a line starting with 'Culture' that carries a value after a
        colon — so the value line ('Culture: en-US') is read while a bare table
        HEADER ('Culture   Handle   LayoutName', no colon) is correctly ignored.
        Accepts bytes or str (subprocess stdout is bytes)."""
        for raw in stdout.splitlines():
            try:
                line = raw if isinstance(raw, str) else str(raw, encoding='utf-8')
            except UnicodeDecodeError:
                line = str(raw)
            line = line.strip()
            if line.startswith('Culture') and ':' in line:
                return True, line.split(':', 1)[1].strip()
        return False, str(stdout)

    def set_language(self, lang, country):
        if self.poly_settings and self.poly_settings.get("dev_win_native_set_language"):
            return self._set_language_native(lang, country)
        # The debug menu can hand over "-PL" as the country: letters only, as the
        # macOS matcher's normalize_tag does, or "pl--PL" misses the table.
        tag = (f"{''.join(c for c in (lang or '') if c.isalpha()).lower()}-"
               f"{''.join(c for c in (country or '') if c.isalpha()).upper()}")
        variant = _LAYOUT_VARIANTS.get(tag)
        if variant is not None:
            return self._set_layout_variant(tag, *variant)
        return super().set_language(lang, country)

    def foreground_hkl(self):
        """The keyboard layout handle of the foreground window, or None."""
        try:
            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
            user32.GetKeyboardLayout.argtypes = [ctypes.c_uint32]
            user32.GetKeyboardLayout.restype = ctypes.c_void_p
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return None
            return user32.GetKeyboardLayout(
                user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), None)) or None
        except (AttributeError, OSError, ValueError):
            return None

    @staticmethod
    def installed_hkls():
        """Every keyboard layout handle in the user's list (GetKeyboardLayoutList)."""
        try:
            user32 = ctypes.windll.user32
            n = user32.GetKeyboardLayoutList(0, None)
            arr = (ctypes.c_void_p * n)()
            n = user32.GetKeyboardLayoutList(n, arr)
            return [h for h in arr[:n] if h]
        except (AttributeError, OSError, ValueError):
            return []

    def _set_layout_variant(self, iso639, culture, klid):
        """Cycle until the foreground window has this culture AND this KLID.

        Polish (Programmers) and Polish (214) are both the culture pl-PL, so the
        culture alone cannot tell them apart. Each layout in the user's list is one
        Win+Space step, so the walk is bounded by the length of that list."""
        try:
            layout_ids = read_layout_ids()
        except (ImportError, OSError) as ex:
            self.log.warning("Cannot read the keyboard layout registry (%s); "
                             "switching %s by culture only", ex, iso639)
            return super().set_language(*culture.split("-"))
        hkls = self.installed_hkls()
        installed = {klid_from_hkl(h, layout_ids) for h in hkls}
        self.log.info("Layout switch %s: want KLID %s; installed %s",
                      iso639, klid, sorted(k for k in installed if k))
        if klid not in installed:
            # The other layout of the culture is still the closest one: switch by
            # culture, as before, and say why the keycaps may not match.
            self.log.warning("%s: keyboard layout %s is not installed; switching to "
                             "the %s culture", iso639, klid, culture)
            return super().set_language(*culture.split("-"))

        def matches(_current):
            hkl = self.foreground_hkl()
            got = klid_from_hkl(hkl, layout_ids) if hkl else None
            self.log.info("Layout switch %s: foreground HKL=%s KLID=%s",
                          iso639, hex(hkl) if hkl else None, got)
            return got == klid
        # _cycle_until checks before each press but not after the last one, so one
        # extra step lets a press that did not land still end on the target.
        return self._cycle_until(iso639, matches, len(hkls) + 1)

    def _set_language_native(self, lang, country):
        """Experimental: switch input language via Win32 LoadKeyboardLayout + PostMessage.

        ⚠️ **Every failure here falls through to `InputHelper.set_language`**,
        which is where the compatible-layout fallback lives. That matters most
        for the first one: a fold language has no LCID *by construction* —
        `locale.windows_locale` lists Windows cultures, and Tahitian, Filipino
        and Quechua are not among them — so returning False there made this
        setting silently switch off folds for the ~60 layouts that need them
        most. The no-foreground-window branch below always worked this way;
        the other two did not."""
        iso639 = f"{lang}-{country}"

        klid = _KLID_OVERRIDE.get(iso639)
        if klid is None:
            # Find LCID from Python's locale table (maps int LCID -> "lang_COUNTRY")
            target = f"{lang}_{country}".lower()
            lcid = next(
                (lcid_val for lcid_val, loc in locale.windows_locale.items()
                 if loc.lower() == target),
                None,
            )
            if lcid is None:
                self.log.debug("Native set_language: no LCID for %s, falling back "
                               "to cycling + the compatibility map", iso639)
                return super().set_language(lang, country)
            klid = f"{lcid:08x}"
        user32 = ctypes.windll.user32
        hkl = user32.LoadKeyboardLayoutW(klid, _KLF_ACTIVATE)
        if not hkl:
            self.log.warning("Native set_language: LoadKeyboardLayout failed for "
                             "KLID %s (%s), falling back to cycling", klid, iso639)
            return super().set_language(lang, country)

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            self.log.warning("Native set_language: no foreground window, falling back to pynput cycling")
            return super().set_language(lang, country)
        user32.PostMessageW(hwnd, _WM_INPUTLANGCHANGEREQUEST, 0, hkl)
        self.log.debug("Native set_language: KLID=%s HKL=%s hwnd=%s", klid, hkl, hwnd)
        return True, iso639

        # Alternative: ActivateKeyboardLayout via AttachThreadInput.
        # More reliable for apps that ignore WM_INPUTLANGCHANGEREQUEST, because it
        # directly switches the layout on the target thread's input queue rather than
        # sending a notification the app can choose not to act on.
        # Caution: AttachThreadInput can deadlock if the target thread is unresponsive;
        # always detach in a finally block.
        #
        # kernel32 = ctypes.windll.kernel32
        # hwnd = user32.GetForegroundWindow()
        # target_thread = user32.GetWindowThreadProcessId(hwnd, None)
        # current_thread = kernel32.GetCurrentThreadId()
        # attached = user32.AttachThreadInput(current_thread, target_thread, True)
        # try:
        #     user32.ActivateKeyboardLayout(hkl, 0)
        # finally:
        #     if attached:
        #         user32.AttachThreadInput(current_thread, target_thread, False)
        # self.log.debug("Native set_language (ActivateKeyboardLayout): KLID=%s HKL=%s", klid, hkl)
        # return True, iso639
