from PyQt5.QtCore import QCoreApplication, QEvent, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QWidget,
    QTabWidget,
    QVBoxLayout, QScrollArea, )

from polyhost.gui.flow_layout import FlowLayout
from polyhost.i18n import _
from polyhost.gui.layout_dialog.keycode_browser_button import KeycodeBrowserButton
from polyhost.gui.layout_dialog.keycode_composer import KeycodeComposer
from polyhost.gui.layout_dialog.macro_tab import MacroTab
from polyhost.gui.layout_dialog.combo_tab import ComboTab, TapDanceTab
from polyhost.gui.layout_dialog.qmk_keycode_helper import HEADER_FILE, editor_keycodes, POLYKYBD_KEYCODES, categorize, create_nice_name, \
    category_order, standard_category, last_key_in_standard_category, build_keycode_to_name


class KeycodeBrowser(QWidget):
    keycodeSelected = pyqtSignal(str, str, int, int)  # uint16
    macrosChanged = pyqtSignal()          # relayed from the Macros tab

    def __init__(self, num_layers: int = 9, core=None, macro_keycap=None):
        """`macro_keycap` is the MacroKeycapRenderer of the editor, for the Macros tab."""
        super().__init__()

        self.keycodes = editor_keycodes(HEADER_FILE)
        self.codes_to_name = build_keycode_to_name(self.keycodes)

        self.wanted = None                    # the marked button of show_key()
        self._tiles = {}                      # tab page -> its (button, keycode) pairs
        self._picture = None                  # see set_keycaps()
        self._picture_size = None
        self._stale = set()                   # pages not drawn since the last set_keycaps()
        tabs = QTabWidget()
        tabs.setTabPosition(QTabWidget.North)
        self.tabs = tabs
        self.setMaximumHeight(400)

        CAT_ORDER = category_order()

        categories = {}
        STANDARD = standard_category()
        cat = STANDARD
        LAST_KEY_IN_STD = last_key_in_standard_category()

        for name, keycode in self.keycodes.items():
            if cat != STANDARD:
                cat = categorize(name)
            categories.setdefault(cat, {})[name] = keycode
            if name == LAST_KEY_IN_STD:
                cat = ""

        # PolyKybd's own keys first in their tab: appended last, the AI key sat
        # behind 64 macro, KB and USER tiles.
        for name in POLYKYBD_KEYCODES:
            home = categorize(name)
            tab = categories.get(home, {})
            categories[home] = {n: tab[n] for n in POLYKYBD_KEYCODES if n in tab} | tab

        for category in CAT_ORDER:
            if category not in categories:
                continue

            tabs.addTab(self._build_tab(categories[category]), _(category))

        for category in sorted(categories):
            if category not in CAT_ORDER:
                tabs.addTab(self._build_tab(categories[category]), _(category))

        # Composer tab for building layer-switch / one-shot / tap-hold keycodes.
        self.composer = KeycodeComposer(self.keycodes, num_layers=num_layers)
        self.composer.keycodeSelected.connect(self.keycodeSelected)
        tabs.addTab(self.composer, _("Layers && Mods"))

        # Macros tab. Like the composer this page BUILDS a keycode rather than listing
        # a fixed set, which is why it belongs here rather than in a window of its own:
        # you write the macro and place it without leaving the view.
        #
        # Only when a core is available AND the firmware is new enough. `core` is a
        # PolyCore in-process and a RemoteCore in client mode, and macro_list() goes
        # over RPC in the latter -- client mode is the default under daemon-by-default,
        # so a device-coupled page that only worked in-process would be unreachable.
        self.macro_tab = None
        self.combo_tab = None
        self.tap_dance_tab = None
        if core is not None:
            self.macro_tab = MacroTab(core, macro_keycap)
            self.macro_tab.keycodeSelected.connect(self.keycodeSelected)
            self.macro_tab.macrosChanged.connect(self.macrosChanged)
            tabs.addTab(self.macro_tab, _("Macros"))
            # Combos and tap dance (firmware protocol 33). On older firmware the tab
            # shows the core's refusal instead of an editor.
            self.combo_tab = ComboTab(core)
            tabs.addTab(self.combo_tab, _("Combos"))
            self.tap_dance_tab = TapDanceTab(core)
            self.tap_dance_tab.keycodeSelected.connect(self.keycodeSelected)
            tabs.addTab(self.tap_dance_tab, _("Tap Dance"))
        tabs.currentChanged.connect(self._on_tab_changed)

        layout = QVBoxLayout(self)
        layout.addWidget(tabs)

    def _on_tab_changed(self, index: int):
        # Load on first show rather than in __init__: the macro list is three device
        # round trips, and most sessions never open the tab at all.
        page = self.tabs.widget(index)
        self._draw_tiles(page)
        if page is not None and page in (self.macro_tab, self.combo_tab, self.tap_dance_tab):
            page.reload()

    def set_keycaps(self, picture, size=None):
        """Show a picture of `size` on every key that has one, its name below it.

        `picture(keycode)` gives a QPixmap or None; None instead of a function shows the
        names only. Call it again when the pictures changed. Only the tab in front is drawn
        now, the others when they are shown: the largest has more than 600 keys.
        """
        self._picture = picture
        self._picture_size = size if picture is not None else None
        self._stale = set(self._tiles)
        self._draw_tiles(self.tabs.currentWidget())

    def _draw_tiles(self, page):
        if page not in self._stale:
            return
        self._stale.discard(page)
        for button, keycode in self._tiles[page]:
            button.set_keycap(self._picture(keycode) if self._picture else None,
                              self._picture_size)
        # Place the tiles at their new size now: show_key() scrolls to one of them next.
        QCoreApplication.sendPostedEvents(page.widget(), QEvent.LayoutRequest)

    def set_layer_count(self, num_layers: int):
        """Update the composer's layer range once the device layer count is known."""
        self.composer.set_layer_count(num_layers)

    def show_keycode(self, keycode: int):
        """Reflect a selected key's keycode in the composer.

        For composable keycodes (layer switch / one-shot / mod-tap / layer-tap /
        modified key) the composer is populated and brought to the front so the
        user sees the key's current setup. Plain keys leave the view unchanged, and so does
        every key while a button is marked (show_key): the user is told to click that one.
        """
        if self.composer.load_from_keycode(keycode) and self.wanted is None:
            self.tabs.setCurrentWidget(self.composer)

    def show_key(self, keycode):
        """Bring the button of this keycode into view and mark it; None removes the mark."""
        if self.wanted is not None:
            self.wanted.set_wanted(False)
            self.wanted = None
        for i in range(self.tabs.count() if keycode is not None else 0):
            page = self.tabs.widget(i)
            for button in page.findChildren(KeycodeBrowserButton):
                if self.keycodes.get(button.name) == keycode:
                    self.wanted = button
                    button.set_wanted(True)
                    self.tabs.setCurrentIndex(i)
                    page.ensureWidgetVisible(button)
                    return

    def get_name_to_keycode_mapping(self):
        return self.keycodes
    
    def get_keycode_to_name_mapping(self):
        return self.codes_to_name

    def _build_tab(self, cat_keycodes):
        flow_layout = FlowLayout(margin=12, spacing=12)
        container = QWidget()
        container.setLayout(flow_layout)

        tiles = []
        for name, keycode in cat_keycodes.items():
            caption = create_nice_name(name)
            btn = KeycodeBrowserButton(caption, name)
            btn.clicked.connect(lambda _checked, c=caption, k=name, v=keycode, s=btn.get_font_size(): self.on_keycode_clicked(c, k, v, s))
            flow_layout.addWidget(btn)
            tiles.append((btn, keycode))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(container)
        container.setContentsMargins(12, 12, 12, 12)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._tiles[scroll] = tiles
        return scroll

    def on_keycode_clicked(self, nice_name, name, keycode, font_size_hint):
        self.keycodeSelected.emit(nice_name, name, keycode, font_size_hint)
