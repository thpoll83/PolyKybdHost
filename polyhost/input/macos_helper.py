"""macOS input helper — selects the keyboard INPUT SOURCE.

⚠️ **This used to change the system UI language, which is a different thing.**
`set_language` ran ``sudo languagesetup -langspec xx-YY`` through osascript
*"with administrator privileges"*: a password dialog on every connect, applied
at the next login, and no effect at all on which keyboard layout types. A
language key on the PolyKybd means *"switch the input source"*, so it goes
through Text Input Source Services now — see
:mod:`polyhost.input.macos_input_source` for the bridge and its limits.

⚠️ **Everything here talks ONE namespace: the input source's own language
tag.** `get_current_language` used to answer the HIToolbox *"KeyboardLayout
Name"* (``"German"``), which can never equal the ``de-DE`` the caller compares
it against — so `PolyHost` believed the OS language differed on every single
probe and re-fired the switch (and, with the old implementation, the password
dialog) for the life of the process. Do not reintroduce a display name here."""

from polyhost.input import mac_install, macos_input_source as tis
from polyhost.i18n import M_
from polyhost.input.input_helper import InputHelper
from polyhost.input.os_layouts import LayoutError

_FAILED = M_("macOS did not turn on the input source ({error})")
_PREFIX = "com.apple.keylayout."


class MacOSInputHelper(InputHelper):
    INSTALLER = mac_install

    def __init__(self):
        # "macos" loads res/forced_country_match_macos.txt into self.comp:
        # ~60 of the 156 PolyKybd layouts are folds onto another country's
        # layout and macOS has an input source for none of those languages.
        # See `pick_input_source` for why it is a fallback, not a first try.
        super().__init__("macos")
        self.list = None

    def get_languages(self):
        """The language tags of the ENABLED input sources, deduplicated.

        Not every layout macOS ships: `TISSelectInputSource` can only select a
        source the user has enabled, so offering the rest would list languages
        that cannot be switched to."""
        if self.list is None:   # None = not queried yet; [] is a valid cached result
            sources, error = tis.list_input_sources()
            if error:
                self.log.warning("Could not enumerate macOS input sources: %s", error)
                return []
            tags = []
            for source in sources:
                tag = tis.tag_for_source(source)
                if tag and tag not in tags:
                    tags.append(tag)
            self.list = tags
        return self.list

    # Text Input Source Services belong on the main thread, and answer at once.
    TURN_ON_IN_THREAD = False

    def us_layout_active(self):
        source, error = tis.current_input_source()
        return not error and source.get("id") in (_PREFIX + "US", _PREFIX + "ABC")

    def active_layout(self):
        source, error = tis.current_input_source()
        name = "" if error else source.get("id") or ""
        return name.removeprefix(_PREFIX) if name.startswith(_PREFIX) else None

    def can_turn_on(self):
        return tis.bridge_error() is None

    def set_user_language(self, tag):
        source = mac_install.find_source(tag)
        if source is None:
            return False, f"No layout is installed and enabled for {tag}"
        done, error = tis.select_input_source(source["id"])
        return done, error or tag

    def layout_title(self, layout):
        sources, _error = tis.list_input_sources(every=True)
        return next((s["name"] for s in sources
                     if s["id"] == _PREFIX + layout and s.get("name")), layout)

    def turn_on_layout(self, layout):
        done, error = tis.enable_input_source(_PREFIX + layout)
        if not done:
            self.log.warning("Turning on input source %s failed: %s", layout, error)
            raise LayoutError(_FAILED.format(error=error))
        self.list = None

    def get_current_language(self):
        source, error = tis.current_input_source()
        if error:
            return False, error
        tag = tis.tag_for_source(source)
        if not tag:
            return False, f"Input source {source.get('id')} reports no language"
        return True, tag

    def set_language(self, lang, country):
        """Select the enabled input source that matches the keyboard's language.

        Returns ``(False, reason)`` when no enabled source speaks it — naming
        the sources that were on offer, because the fix is in System Settings
        and not in the app."""
        sources, error = tis.list_input_sources()
        if error:
            self.log.warning("Could not enumerate macOS input sources: %s", error)
            return False, error
        # A layout PolyHost installed is selected by set_user_language() only: one for a user
        # language is not the layout of the built-in language with the same code.
        sources = [s for s in sources if not mac_install.is_ours(s)]

        wanted = tis.normalize_tag(lang, country)
        chosen = tis.pick_input_source(sources, lang, country)
        if chosen is None:
            # A turned-on layout can report another language: Filipino types on "U.S.".
            # Before the compatible layouts, which can lack letters.
            exact = f"{_PREFIX}{self.os_layout(*(wanted.split('-') + [''])[:2])}"
            chosen = next((s for s in sources if s.get("id") == exact), None)
        if chosen is None:
            chosen = tis.pick_input_source(
                sources, lang, country, self.comp.get_alternatives(lang, country))
        if chosen is None:
            available = ", ".join(
                f"{s.get('name') or s.get('id')} ({'/'.join(s.get('languages') or []) or '?'})"
                for s in sources)
            return False, (f"No enabled macOS input source for {wanted}. "
                           f"Enabled: {available or 'none'}")

        selected, error = tis.select_input_source(chosen["id"])
        if not selected:
            self.log.warning("Could not select macOS input source %s: %s",
                             chosen.get("id"), error)
            return False, error
        self.log.debug("Selected macOS input source %s (%s) for %s",
                       chosen.get("id"), chosen.get("name"), wanted)
        return True, tis.tag_for_source(chosen) or wanted
