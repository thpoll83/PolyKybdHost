import subprocess

from polyhost.input.input_helper import InputHelper
from polyhost.input.xkb_variants import gnome_source_id


class LinuxGnomeInputHelper(InputHelper):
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

    def get_languages(self):
        if not self.list:
            self.list = self._read_sources()
        return self.list

    def set_language(self, lang, country):
        # The exact xkb variant first: tt-RU is ru+tt, and the country match in the
        # base class would accept any "ru…" source.
        target = gnome_source_id(lang, country)
        sources = self.get_languages() or []
        if target and target in sources:
            return self._cycle_until(target, lambda current: current == target, len(sources))
        return super().set_language(lang, country)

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
