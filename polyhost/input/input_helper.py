"""Shared input-helper base: the OS language switch every platform inherits.

⚠️ **Cycling is a KEYSTROKE**: `set_language` presses the OS's "next input
language" shortcut and re-reads until it matches; Windows and GNOME offer no
unprivileged direct selection. `Key.cmd` is Super/Win (pynput). macOS and KDE
override `set_language` with a real selector (`TISSelectInputSource`,
`qdbus … setLayout`).
"""

import logging
import time

from pynput.keyboard import Key, Controller

from polyhost.i18n import M_
from polyhost.input import layout_installer
from polyhost.input.os_layouts import LayoutError, layout_of, missing_letters
from polyhost.lang.lang_compat import LangComp
from polyhost.services import builtin_layout
from polyhost.services.user_languages import UserLanguageError

#: How long to let the OS apply a switch before re-reading the current language.
#: ⚠️ Required: the Win32 foreground-layout read returns instantly and can beat the
#: switch it observes. GNOME's gsettings read benefits the same way.
_SWITCH_SETTLE_S = 0.15

NEEDS_LOGIN = M_("the layout is installed; log out and in once to use it")

def get_country_from_iso639(iso639string : str):
    return iso639string[:2]

def country_equal_iso639(iso639string1 : str, iso639string2 : str):
    return iso639string1[:2] == iso639string2[:2]

class InputHelper:
    def __init__(self, compat_platform=None):
        """`compat_platform` names the forced-layout compatibility map to load
        (`res/forced_country_match_<platform>.txt`), or None for a subclass that
        resolves layouts entirely on its own.

        ⚠️ **Pass it even when overriding `set_language`**: KDE and macOS read
        `self.comp`. It selects the FILE; platforms use different vocabularies."""
        self.log = logging.getLogger('PolyHost')
        self.comp = LangComp(compat_platform) if compat_platform else None

    def get_languages(self):
        return []
    
    def get_current_language(self):
        return False, "Not implemented in base class InputHelper"
    
    def set_language(self, lang, country):
        """Switch the OS input language, falling back to a compatible layout.

        ⚠️ **The fallback makes ~60 of the 156 layouts work**: no OS installs
        Tahitian, Filipino, Swahili, Quechua or Basque, and the compatibility map
        names the installed layout that types them.

        ⚠️ No installed-check here: `_set_language_direct` returns before any
        keypress when nothing installed shares the language."""
        ok, msg = self._set_language_direct(lang, country)
        if ok or self.comp is None:
            return ok, msg
        selected = self._select_os_layout(lang, country)
        if selected is not None and selected[0]:
            return selected

        for tag in self.comp.get_alternatives(lang, country) or ():
            alt_lang, _, alt_country = (tag or "").partition("-")
            if not alt_lang or (alt_lang == lang and alt_country.upper() == country.upper()):
                continue
            ok, alt_msg = self._set_language_direct(alt_lang, alt_country.upper())
            if ok:
                self.log.debug("Fell back to compatible layout %s for %s-%s",
                               alt_msg, lang, country)
                return True, alt_msg
        return False, msg

    def _select_os_layout(self, lang, country):
        """(success, message) of switching to os_layout() when it is active, else None. Called
        before the compatible layouts, which can lack letters."""
        return None

    #: False where the system's calls must run on the main thread.
    TURN_ON_IN_THREAD = True

    def os_layout(self, lang, country):
        """The system layout for this language (os_layouts.layout_of), None without one."""
        return layout_of(lang, country, self.comp.platform) if self.comp else None

    def can_turn_on(self):
        """True when turn_on_layout() works on this desktop."""
        return False

    def layout_active(self, layout):
        """True when a layout of os_layout() is in the user's list already: turning it on
        would not help. False when that is not known."""
        return False

    def layout_title(self, layout):
        """The name the system's settings show for a layout."""
        return layout

    def turn_on_layout(self, layout):
        """Add a layout of os_layout() to the user's active layouts. Raises LayoutError.
        ⚠️ Only for the user's own click."""
        raise NotImplementedError

    #: Can this system list its own active layouts, and turn them off?
    LISTS_LAYOUTS = False

    def system_layouts(self):
        """The active layouts of the system, without the ones PolyHost made: a list of
        os_layouts.SystemLayout. Raises LayoutError."""
        return []

    def turn_off_layouts(self, ids):
        """Take these layouts (SystemLayout.id) out of the user's active ones. Raises
        LayoutError. ⚠️ Only for the user's own click."""
        raise NotImplementedError

    #: The module that installs a generated layout (xkb_install), None on a system without one.
    INSTALLER = None

    def active_layout(self):
        """The active layout of the system, named as os_layout() names one. None when it is
        not known, or not a layout of the system."""
        return None

    def missing_letters(self, lang, country, layout):
        """The letters of the language that this layout cannot type (os_layouts.py)."""
        return missing_letters(lang, country, self.comp.platform, layout) if self.comp else ""

    def full_layout(self, lang, country):
        """os_layout(), or None when that one lacks letters of the language."""
        layout = self.os_layout(lang, country)
        return None if layout and self.missing_letters(lang, country, layout) else layout

    def related_layout(self, lang, country):
        """(layout, letters) when set_language() selected the layout of another language that
        cannot type these letters of this one, else None."""
        layout = self.active_layout()
        letters = self.missing_letters(lang, country, layout) if layout else ""
        return (layout, letters) if letters else None

    def can_install(self, lang, country):
        """Can PolyHost install a layout for this built-in language, which the system has none
        for that types all its letters? The layout is made of the keycap legends
        (services/builtin_layout.py)."""
        from polyhost.core.language_typing import keys_are_letters
        return (self.INSTALLER is not None and keys_are_letters(f"{lang}{country}")
                and self.full_layout(lang, country) is None and not self.INSTALLER.unsupported()
                and self.INSTALLER.desktop() is not None)

    def layout_installed(self, lang, country):
        """Is the generated layout of this built-in language on this computer?"""
        return (self.INSTALLER is not None and
                self.INSTALLER.installed(builtin_layout.tag(lang, country)) is not None)

    def install_layout(self, lang, country):
        """Install the generated layout of a built-in language. Returns "" or what the user
        has to do before it works. Raises LayoutError. ⚠️ Only for the user's own click."""
        if not layout_installer.still_allowed():
            raise LayoutError(layout_installer.OFF)
        tag = builtin_layout.tag(lang, country)
        try:
            left = self.INSTALLER.install(
                self.INSTALLER.generate(tag, builtin_layout.keys(lang, country)))
        except (self.INSTALLER.ERROR, UserLanguageError, OSError) as e:
            self.log.warning("Installing the layout %s: %s", tag, e)
            raise LayoutError(str(e)) from None
        self.list = None
        return left or (NEEDS_LOGIN if self.INSTALLER.needs_login(tag) else "")

    def set_generated_language(self, lang, country):
        """Switch to the generated layout of a built-in language. It takes priority over a
        related layout of the system, which types other characters than the keycaps show."""
        if not self.layout_installed(lang, country):
            return False, f"No layout is installed for {lang}-{country}"
        return self.set_user_language(builtin_layout.tag(lang, country))

    def set_user_language(self, tag):
        """Switch to the layout installed for a user language ("haw-US"), see
        xkb_install.py. (False, reason) when none is installed or active."""
        return False, "Installed user languages are not supported on this system"

    def us_layout_active(self):
        """Is the US English layout active now? The keyboard then sends ASCII characters as
        US keys (core/language_typing.py). A related layout (en-GB) does not count."""
        return False

    def _set_language_direct(self, lang, country):
        """Cycle the OS to this exact language, with no compatibility fallback."""
        iso639_langs = self.get_languages()
        quick_cmp = False
        iso639 = f"{lang}-{country}"
        if iso639 not in iso639_langs:
            for lang_codes in iso639_langs:
                if lang == get_country_from_iso639(lang_codes):
                    quick_cmp = True
                    break
            if not quick_cmp:
                return False, f"No compatible language for {iso639} in {iso639_langs}"

        def matches(current):
            return iso639 == current or (quick_cmp and country_equal_iso639(iso639, current))
        return self._cycle_until(iso639, matches, len(iso639_langs))

    def _next_layout(self, controller):
        """One step through the layouts: the next-language shortcut."""
        controller.press(Key.cmd)
        controller.press(Key.space)
        controller.release(Key.cmd)
        controller.release(Key.space)

    def _cycle_until(self, iso639, matches, num_langs):
        """Press the next-language shortcut until `matches(current language)` holds,
        at most `num_langs` times. Returns (True, current) or (False, reason)."""
        success, sys_lang_iso639 = self.get_current_language()

        controller = Controller()
        seen = [sys_lang_iso639]
        while success and num_langs>0:
            self.log.debug("Comparing: %s with %s", sys_lang_iso639, iso639)
            if matches(sys_lang_iso639):
                return True, sys_lang_iso639
            self._next_layout(controller)
            time.sleep(_SWITCH_SETTLE_S)
            success, sys_lang_iso639 = self.get_current_language()
            seen.append(sys_lang_iso639)
            num_langs -= 1

        # ⚠️ Say WHICH failure: a current language that never moves across N presses
        # means the keystroke is not landing or the read is stale, never a missing
        # target (ruled out above).
        if len(set(seen)) == 1:
            return False, (f"Could not switch language to {iso639}: the OS stayed "
                           f"on {seen[0]} through {len(seen) - 1} switch attempts "
                           f"(the keystroke is not landing, or the current-language "
                           f"read is stale)")
        return False, (f"Could not switch language to {iso639} "
                       f"(cycled through {' -> '.join(seen)})")
