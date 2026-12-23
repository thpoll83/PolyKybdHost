import ast
import subprocess
import time

from pynput.keyboard import Key, Controller

from polyhost.input.input_helper import NEEDS_LOGIN, InputHelper, _SWITCH_SETTLE_S
from polyhost.input.xkb_variants import gnome_source_id
from polyhost.input import xkb_install
from polyhost.input.xkb_install import needs_login
from polyhost.services.xkb_layout import layout_name


class LinuxGnomeInputHelper(InputHelper):
    INSTALLER = xkb_install

    def __init__(self):
        super().__init__("linux")
        self.list = None

    def _read_sources(self):
        """The input-source ids in most-recently-used order ("us", "ru+tt"), or None."""
        try:
            result = subprocess.run(['gsettings', 'get', 'org.gnome.desktop.input-sources', 'mru-sources'], stdout=subprocess.PIPE, check=True)
            for e in result.stdout.splitlines():
                e = str(e, encoding='utf-8')
                if e.startswith('[('):
                    simplify = e.translate(str.maketrans('', '', "[('\" )]"))
                    return simplify.split(",")[1::2]
        except subprocess.CalledProcessError as ex:
            self.log.warning("Exception when running gsettings get: %s", ex)
        return None

    def _sources_in_popup_order(self, mru=None):
        """The MRU list, then the sources that are not in it. GNOME Shell writes the MRU
        setting only on a switch, so a source added since is missing there, and the
        switcher popup lists it last."""
        mru = self._read_sources() or [] if mru is None else mru
        try:
            out = subprocess.run(["gsettings", "get", "org.gnome.desktop.input-sources", "sources"],
                                 stdout=subprocess.PIPE, check=True).stdout.decode("utf-8").strip()
            sources = [name for _, name in ast.literal_eval(out.removeprefix("@a(ss) "))]
        except (OSError, subprocess.SubprocessError, ValueError, SyntaxError, TypeError) as ex:
            self.log.warning("Cannot read the GNOME input sources: %s", ex)
            return mru
        return [s for s in mru if s in sources] + [s for s in sources if s not in mru]

    def set_user_language(self, tag):
        name = layout_name(tag)
        sources = self._sources_in_popup_order()
        if name not in sources:
            return False, f"No layout is installed for {tag}"
        if needs_login(tag):
            return False, NEEDS_LOGIN
        return self._select_source(name, sources)

    def us_layout_active(self):
        return self.get_current_language() == (True, "us")

    def active_layout(self):
        ok, name = self.get_current_language()
        return name if ok else None

    def can_turn_on(self):
        return xkb_install.desktop() is not None

    def layout_title(self, layout):
        return xkb_install.layout_title(layout)

    def turn_on_layout(self, layout):
        self.list = None
        xkb_install.turn_on(layout)

    def get_languages(self):
        if not self.list:
            self.list = self._read_sources()
        return self.list

    def set_language(self, lang, country):
        # A language with an xkb variant takes the exact variant first (tt-RU is
        # ru+tt), then the plain country layout (ru). The base class matches the
        # language code, so it finds neither for tt-RU. Other languages keep the
        # base class matching.
        variant = gnome_source_id(lang, country)
        if variant:
            # All sources: a variant added since the last switch is not in the MRU list yet,
            # and the plain layout, which is in it, lacks letters.
            sources = self._sources_in_popup_order()
            for target in (variant, country.lower()):
                if target in sources:
                    return self._select_source(target, sources)
        # GNOME names a source by its xkb layout, so the country's own layout comes
        # first, as in the KDE helper: Khmer is "kh", N'Ko is "gn", Georgian is "ge".
        # The language code can name another layout: xkb "dz" is Berber (Algeria),
        # not Dzongkha, and "my" is Malay, not Burmese.
        sources = self._read_sources() or []
        if country.lower() in sources:
            return self._select_source(country.lower(), sources)
        # A source added since the last switch is not in the MRU list yet.
        layout, sources = self.os_layout(lang, country), self._sources_in_popup_order(sources)
        if layout in sources:
            return self._select_source(layout, sources)
        return super().set_language(lang, country)

    def _select_source(self, target, sources):
        """Select `target` from `sources` (MRU order) in one switcher popup.

        GNOME Shell moves the selected source to the front of the MRU list. So
        Super+Space pressed and released n times only toggles between the first
        two sources. With Super held, each Space moves the popup one entry down
        the list, and releasing Super selects that entry."""
        steps = sources.index(target)
        if steps:
            controller = Controller()
            controller.press(Key.cmd)
            try:
                for _ in range(steps):
                    controller.press(Key.space)
                    controller.release(Key.space)
                    time.sleep(_SWITCH_SETTLE_S)
            finally:
                controller.release(Key.cmd)
            time.sleep(_SWITCH_SETTLE_S)
        success, current = self.get_current_language()
        if success and current == target:
            return True, current
        return False, f"Selected {target} with {steps} Space presses, but the current source is {current}"

    def get_all_languages(self):
        try:
            result = subprocess.run(['localectl', 'list-x11-keymap-layouts'], stdout=subprocess.PIPE, check=True)
            return iter(str(result.stdout, encoding='utf-8').splitlines())
        except subprocess.CalledProcessError as ex:
            self.log.warning("Exception when running localectl: %s", ex)
        return None
    
    def get_current_language(self):
        # Read again: the MRU order changes with every switch, and the cached list
        # would report the same "current" source after each keypress.
        langs = self._read_sources()
        if not langs:
            return False, "No input sources from gsettings"
        return True, langs[0]
