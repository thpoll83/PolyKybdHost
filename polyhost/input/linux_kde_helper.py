import re
import subprocess
from pathlib import Path

from polyhost.input.input_helper import NEEDS_LOGIN, InputHelper
from polyhost.input.xkb_variants import xkb_variant
from polyhost.input import xkb_install
from polyhost.input.xkb_install import config_home, installed, needs_login
from polyhost.services.xkb_layout import layout_name


class LinuxPlasmaHelper(InputHelper):
    INSTALLER = xkb_install

    def __init__(self):
        # ⚠️ This did not call super() at all, so `self.log` was unset and
        # every `except` path below raised AttributeError instead of logging —
        # the same defect fixed for MacOSInputHelper in 9d74546.
        super().__init__("linux")
        self.list = None
        self.variants = []

    def us_layout_active(self):
        ok, name = self.get_current_language()
        # Two entries can be "us", one with a variant (us(intl)).
        return ok and name == "us" and self.list.count("us") == 1 \
            and self._variant_index("us", "") is not None

    def active_layout(self):
        ok, idx = self._current_index()
        if not ok:
            return None
        variant = self.variants[idx] if idx < len(self.variants) else ""
        return f"{self.list[idx]}+{variant}" if variant else self.list[idx]

    def can_turn_on(self):
        return xkb_install.desktop() is not None

    def layout_title(self, layout):
        return xkb_install.layout_title(layout)

    def turn_on_layout(self, layout):
        try:
            xkb_install.turn_on(layout)
        finally:                         # also after an error: the file can be written
            self.list = None

    def get_languages(self):
        return self.get_countries()

    # [Layout]
    # DisplayNames=,,
    # LayoutList=kr,us,at
    # Use=true
    # VariantList=kr104,,
    def get_countries(self):
        if not self.list:
            layouts = variants = None
            try:
                with open(Path(config_home()) / "kxkbrc") as file:
                    for line in file:
                        stripped = line.strip()
                        if stripped.startswith("LayoutList"):
                            layouts = re.split('[=, ]', stripped)[1:]
                        elif stripped.startswith("VariantList"):
                            variants = stripped.partition("=")[2].split(",")
            except FileNotFoundError:
                return None              # KDE writes it with the first change of a layout
            self.list = layouts
            # VariantList is parallel to LayoutList; an empty entry is the default variant.
            self.variants = [v.strip() for v in (variants or [])]
            if self.list:
                self.variants += [""] * (len(self.list) - len(self.variants))
        return self.list

    def _variant_index(self, layout, variant):
        """The index of the installed layout with exactly this variant, or None."""
        for i, name in enumerate(self.list or ()):
            installed = self.variants[i] if i < len(self.variants) else ""
            if name == layout and installed == variant:
                return i
        return None

    def _layout_index(self, layout):
        """The index of this layout, preferring its default variant: with `ru` and
        `ru(tt)` installed, Russian must not select the Tatar entry."""
        idx = self._variant_index(layout, "")
        if idx is None and layout in (self.list or ()):
            idx = self.list.index(layout)
        return idx

    def get_all_languages(self):
        return self.get_countries()

    def _fallback_index(self, lang, country):
        """The layout index by full tag, country, language, then the compatibility map."""
        iso639 = f"{lang}-{country}"
        if iso639 in self.list:
            return self.list.index(iso639)
        country = country.lower()
        for name in (country, lang):
            if name in self.list:
                return self._layout_index(name)
        for alt_lang in self.comp.get_alternatives(lang, country) or ():
            if alt_lang in self.list:
                return self._layout_index(alt_lang)
        return None

    def set_language(self, lang, country):
        self.get_countries()
        if not self.list:
            return False, "No layout list loaded"
        # The exact xkb variant first: tt-RU is ru(tt), not whichever ru comes first.
        pair = xkb_variant(lang, country)
        idx = self._variant_index(*pair) if pair else None
        layout = self.os_layout(lang, country)
        if idx is None and layout and country.lower() not in self.list:
            name, _, variant = layout.partition("+")
            idx = self._variant_index(name, variant)
        if idx is None:
            idx = self._fallback_index(lang, country)
            # A fallback matching the FIRST layout has index 0: test for None.
            if idx is None:
                return False, f"Language {lang} not present on system: {self.list}"
        return self._set_layout(idx, lang)

    def set_user_language(self, tag):
        self.list = None               # an installation changes kxkbrc while we run
        name = layout_name(tag)
        if installed(tag) is None:
            return False, f"No layout is installed for {tag}"
        if needs_login(tag):
            return False, NEEDS_LOGIN
        try:
            live = self._live_layouts()
        except (OSError, subprocess.SubprocessError) as ex:
            return False, f"Cannot read the layouts of KWin: {ex}"
        if name not in live:
            return False, f"The layout for {tag} is not among the active layouts"
        return self._set_layout(live.index(name), name)

    @staticmethod
    def _live_layouts():
        """The layout names KWin has loaded, in the order setLayout() counts them. The
        order in kxkbrc can differ until KWin reads that file again."""
        out = subprocess.run(
            ["dbus-send", "--session", "--print-reply", "--dest=org.kde.keyboard", "/Layouts",
             "org.kde.KeyboardLayouts.getLayoutsList"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=10).stdout
        # Three strings for each layout: its name, the display name, the long name.
        return re.findall(r'^\s*string "(.*)"$', out.decode("utf-8", "replace"), re.M)[::3]

    def _set_layout(self, idx, name):
        try:
            result = subprocess.run(
                ["qdbus", "org.kde.keyboard", "/Layouts", "setLayout", str(idx)],
                stdout=subprocess.PIPE,
                check=True,
            )
            output = str(result.stdout, encoding="utf-8")
            if output != "true\n":
                return False, output
            return True, name
        except subprocess.CalledProcessError as ex:
            msg = str(ex)
            self.log.warning("Exception when running qdbus: %s", msg)
            return False, msg

    def get_current_language(self):
        ok, idx = self._current_index()
        return ok, self.list[idx] if ok else idx

    def _current_index(self):
        """(True, index of the active layout in self.list) or (False, reason)."""
        self.get_countries()
        if not self.list:
            return False, "No layout list loaded"
        try:
            result = subprocess.run(
                ["qdbus", "org.kde.keyboard", "/Layouts", "getLayout"],
                stdout=subprocess.PIPE,
                check=True,
            )
            idx = int(result.stdout.strip())
            if 0 <= idx < len(self.list):
                return True, idx
            return False, f"Layout index {idx} out of range ({len(self.list)} layouts)"
        except subprocess.CalledProcessError as ex:
            return False, str(ex)
        except ValueError as ex:
            return False, f"Unexpected qdbus output: {ex}"
