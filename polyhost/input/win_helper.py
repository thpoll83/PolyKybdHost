import ctypes
import locale
import subprocess
import sys
from polyhost.i18n import M_
from polyhost.input import layout_installer, win_install, win_layout_list
from polyhost.input.input_helper import InputHelper
from polyhost.input.os_layouts import LayoutError
from polyhost.input.win_keyboards import (KEYBOARD_LAYOUTS_KEY, activate_next_in_own_window,
                                          foreign_klid, klid_from_hkl, loaded_hkls,
                                          read_layout_ids)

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
#: The next four are the second layouts of Serbian, Turkish, Bulgarian and Greek. The
#: si-LK keycaps show Sinhala - Wij 9; the default Sinhala layout is 0000045b. il-CA is
#: Inuktitut in Latin letters; Windows has no layout that types the syllables of iu-CA
#: without Caps Lock.
_KLID_OVERRIDE = {
    "pz-PL": "00010415",
    "rl-RS": "0000081a",   # Serbian (Latin)
    "tf-TR": "0001041f",   # Turkish F
    "bp-BG": "00040402",   # Bulgarian (Phonetic Traditional)
    "gp-GR": "00060408",   # Greek Polytonic
    "si-LK": "0001045b",   # Sinhala - Wij 9
    "il-CA": "0001045d",   # Inuktitut - Naqittaut
}

#: Languages whose Windows culture has more than one layout: code -> (culture, KLID).
#: Win+Space stops at the first layout of the culture, so for these the default path
#: keeps cycling until the foreground window's KLID matches too.
_LAYOUT_VARIANTS = {
    "pl-PL": ("pl-PL", "00000415"),   # Polish (Programmers)
    "pz-PL": ("pl-PL", "00010415"),   # Polish (214)
    "sr-RS": ("sr-RS", "00000c1a"),   # Serbian (Cyrillic)
    "rl-RS": ("sr-RS", "0000081a"),   # Serbian (Latin)
    "tr-TR": ("tr-TR", "0000041f"),   # Turkish Q
    "tf-TR": ("tr-TR", "0001041f"),   # Turkish F
    "bg-BG": ("bg-BG", "00030402"),   # Bulgarian
    "bp-BG": ("bg-BG", "00040402"),   # Bulgarian (Phonetic Traditional)
    "el-GR": ("el-GR", "00000408"),   # Greek
    "gp-GR": ("el-GR", "00060408"),   # Greek Polytonic
    "si-LK": ("si-LK", "0001045b"),   # Sinhala - Wij 9
    "il-CA": ("iu-CA", "0001045d"),   # Inuktitut - Naqittaut
}



_FAILED = M_("Windows did not add the layout ({error})")

#: Adds a layout to the user's first language. ⚠️ Never add a LANGUAGE instead: Windows
#: then downloads its language files. A layout needs no download, no administrator and no
#: sign-out (measured on Windows 11 and Server 2025). A layout that any language of the
#: list has already is not added again: the list would show it twice.
_TURN_ON = """$ErrorActionPreference = 'Stop'
$list = Get-WinUserLanguageList
if ($list.InputMethodTips -match ':%s$') { exit 0 }
$tips = ($list | Where-Object { $_.InputMethodTips.Count } | Select-Object -First 1).InputMethodTips
$tip = $tips[0].Split(':')[0] + ':%s'
if (-not $tips.Contains($tip)) { $tips.Add($tip); Set-WinUserLanguageList $list -Force }
$now = (Get-WinUserLanguageList).InputMethodTips
if ($now -notcontains $tip) { throw 'the layout is not in the list afterwards' }"""


class WindowsInputHelper(InputHelper):
    def __init__(self, poly_settings=None):
        super().__init__("windows")
        self.poly_settings = poly_settings
        self.list = None
        self._layout_ids = None
        layout_installer.windows_allowed = self._may_install
        # Query the input language inline (Start-Job would spawn a grandchild
        # powershell.exe whose console CREATE_NO_WINDOW cannot hide). Print an
        # explicit "Culture: <name>" line: the default format is a TABLE whose header
        # the parser matched, so language switching always failed.
        self.query = (
            "Add-Type -AssemblyName System.Windows.Forms\n"
            "$lang = [System.Windows.Forms.InputLanguage]::CurrentInputLanguage\n"
            "if ($lang -and $lang.Culture) { 'Culture: ' + $lang.Culture.Name }")
    
    def get_languages(self):
        if self.list is None:   # None = not queried yet; [] is a valid cached result
            try:
                # Explicit "LanguageTag: <tag>" per language: with 2+ languages the default
                # format is a TABLE whose header also starts with "LanguageTag".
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

        The value is split on whitespace: some PowerShell builds print the whole
        list on one line ('LanguageTag: en-AT en-US de-AT'), which would otherwise be
        one bogus tag."""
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

        ⚠️ `InputLanguage.CurrentInputLanguage` is per-THREAD, so a fresh PowerShell
        process reports the system default and never follows Win+Space.
        `set_language` compares against this to stop cycling, so a
        stuck read made every switch report failure.

        `GetKeyboardLayout(<foreground thread>)` asks the right thread. PowerShell
        is the fallback when there is no foreground window."""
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
        klid = klid_from_hkl(hkl, self._ids())
        if klid and self.INSTALLER is not None and win_install.is_ours(klid):
            return True, klid            # one of ours is not the US English it is listed as
        klid = foreign_klid(hkl, self.installed_hkls(), self._ids())
        if klid:
            langid = int(klid, 16) & 0xFFFF
        culture = locale.windows_locale.get(langid)
        if not culture and klid:
            return True, klid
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
        return self._set_reference_layout(tag) or super().set_language(*tag.split("-"))

    def _set_reference_layout(self, tag):
        """When the user has several layouts under this language, switch to the one that
        types what the keycaps show (os_layout()). When the language has only layouts that
        lack letters (Danish for Faroese) and that one is active under another language,
        where turn_on_layout() adds it, switch to it there. None in every other case."""
        klid, ids, hkls = self.os_layout(*tag.split("-")), self._ids(), self.installed_hkls()
        own = {h & 0xFFFFFFFF: klid_from_hkl(h, ids) for h in hkls
               if locale.windows_locale.get(h & 0xFFFF) == tag.replace("-", "_")}
        if not klid or not own:
            return None
        if klid not in own.values():
            if (klid in {klid_from_hkl(h, ids) for h in hkls}
                    and all(self.missing_letters(*tag.split("-"), k) for k in own.values())):
                return self._cycle_to_klid(tag, klid, ids, hkls)
            return None
        if len(own) < 2:
            return None

        def matches(_current):
            return own.get((self.foreground_hkl() or 0) & 0xFFFFFFFF) == klid
        return self._cycle_until(tag, matches, len(self.installed_hkls()) + 1)

    def _select_os_layout(self, lang, country):
        """A layout turned on under another language: no culture names it."""
        klid, hkls = self.os_layout(lang, country), self.installed_hkls()
        if klid and klid in {klid_from_hkl(h, self._ids()) for h in hkls}:
            return self._cycle_to_klid(f"{lang}-{country}", klid, self._ids(), hkls)
        return None

    def _next_layout(self, controller):
        if not activate_next_in_own_window(self.installed_hkls()):
            super()._next_layout(controller)

    def _cycle_until(self, iso639, matches, num_langs):
        # One Win+Space step for each layout, and a language can have several.
        return super()._cycle_until(iso639, matches, max(num_langs, len(self.installed_hkls())))

    def _ids(self):
        """read_layout_ids(), read once: the registry list changes only when a layout is
        installed. {} when it cannot be read."""
        if self._layout_ids is None:
            try:
                self._layout_ids = read_layout_ids()
            except (ImportError, OSError) as ex:
                self.log.warning("Cannot read the keyboard layout registry (%s)", ex)
                return {}
        return self._layout_ids

    def active_layout(self):
        hkl = self.foreground_hkl()
        return klid_from_hkl(hkl, self._ids()) if hkl else None

    def us_layout_active(self):
        return self.active_layout() == "00000409"

    def _may_install(self):
        """⚠️ Off by default until the layouts are tested on a real Windows 11 computer."""
        return bool(self.poly_settings and self.poly_settings.get("dev_win_layout_install"))

    @property
    def INSTALLER(self):  # noqa: N802 - the name of the class attribute in InputHelper
        return win_install if self._may_install() else None

    def set_user_language(self, tag):
        """Switch to the layout installed for a language tag."""
        if self.INSTALLER is None:
            return super().set_user_language(tag)
        self._layout_ids = None              # an installation changes the numbers
        hkls = self.installed_hkls()
        here = {klid_from_hkl(h, self._ids()) for h in hkls}
        klid = next((k for k in win_install.klids(tag) if k in here), None)
        if klid is None:
            return False, f"no installed keyboard layout for {tag}"
        return self._cycle_to_klid(tag, klid, self._ids(), hkls)

    def can_turn_on(self):
        return True

    def layout_active(self, layout):
        return layout in {klid_from_hkl(h, self._ids()) for h in self.installed_hkls()}

    def layout_title(self, layout):
        try:
            import winreg  # noqa: PLC0415 - Windows only
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                rf"{KEYBOARD_LAYOUTS_KEY}\{layout}") as key:
                return winreg.QueryValueEx(key, "Layout Text")[0]
        except (ImportError, OSError):
            return layout

    LISTS_LAYOUTS = True

    def system_layouts(self):
        return (win_layout_list.read(self.layout_title, win_install.is_ours)
                + win_layout_list.leftovers())

    def turn_off_layouts(self, ids):
        win_layout_list.remove(ids)
        self.list = None

    def turn_on_layout(self, layout):
        try:
            done = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                 "-Command", _TURN_ON % (layout, layout)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60,
                creationflags=_CREATE_NO_WINDOW, check=False)
        except (OSError, subprocess.SubprocessError) as ex:
            raise LayoutError(_FAILED.format(error=ex)) from None
        if done.returncode:
            text = done.stdout.decode("utf-8", "replace").strip()
            self.log.warning("Turning on layout %s failed: %s", layout, text)
            raise LayoutError(_FAILED.format(error=text.partition("\n")[0].strip()))
        self.list = None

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
        return loaded_hkls()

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

        return self._cycle_to_klid(iso639, klid, layout_ids, hkls)

    def _cycle_to_klid(self, iso639, klid, layout_ids, hkls):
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

        ⚠️ **Every failure falls through to `InputHelper.set_language`**, which has
        the compatible-layout fallback. A fold language (Tahitian, Filipino,
        Quechua) has no LCID in `locale.windows_locale`, so returning False there
        disabled folds for ~60 layouts."""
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

        # Not used: ActivateKeyboardLayout after AttachThreadInput switches the target
        # thread's layout directly, for apps that ignore WM_INPUTLANGCHANGEREQUEST.
        # AttachThreadInput can deadlock on an unresponsive thread; always detach in
        # a finally block.
