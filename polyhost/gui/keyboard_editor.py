"""The window of the tray entries "Configure Keymap" and "Custom languages…".

Two tabs on one keyboard: "Key layout" (layout_dialog/kb_layout_dialog.py) says which key sits
where, for every language, and writes each change at once. "Custom languages"
(user_languages_tab.py) says what a key shows and types in one language, and saves on a click.

A tab is made when it is shown for the first time, because making it reads the keyboard. The
selected key goes along from one tab to the other.
"""
from PyQt5.QtCore import QRect, QSize, Qt
from PyQt5.QtGui import QFont, QPalette
from PyQt5.QtWidgets import (QMainWindow, QScrollArea, QStyle, QStyleOptionFocusRect,
                             QStyleOptionTab, QStylePainter, QTabBar, QTabWidget)

from polyhost.gui.get_icon import get_icon
from polyhost.i18n import _

KEYS, LANGUAGES = 0, 1
#: By tab, for the tray entries too.
ICONS = ("keyboard.svg", "translate.svg")

#: The tabs of the window, not of a page: the key layout has its own row of tabs below.
_STYLE = """
QTabWidget#pages > QTabBar::tab { padding: 9px 26px; margin: 0; border: none;
    border-bottom: 3px solid transparent; }
QTabWidget#pages > QTabBar::tab:selected { border-bottom-color: palette(highlight); }
QTabWidget#pages > QTabBar::tab:hover:!selected { border-bottom-color: palette(mid); }
QTabWidget#pages::pane { border: none; border-top: 1px solid palette(mid); }
"""


class _TabBar(QTabBar):
    """Draws the icon beside the text. Qt draws it at the start of the tab, and that is far
    from the text in a tab as wide as half of the window."""
    GAP, LINE = 8, 3                         # px; LINE is the border-bottom of _STYLE

    def paintEvent(self, _event):
        painter, option = QStylePainter(self), QStyleOptionTab()
        for i in range(self.count()):
            self.initStyleOption(option, i)
            painter.drawControl(QStyle.CE_TabBarTabShape, option)
            size, text = self.iconSize(), self.fontMetrics().horizontalAdvance(option.text)
            tab = option.rect.adjusted(0, 0, 0, -self.LINE)
            both = QRect(0, 0, size.width() + self.GAP + text, size.height())
            both.moveCenter(tab.center())
            at = [QStyle.visualRect(self.layoutDirection(), tab, r) for r in (
                QRect(both.topLeft(), size),
                QRect(both.right() - text + 1, tab.top(), text, tab.height()))]
            option.icon.paint(painter, at[0])
            painter.drawItemText(at[1], Qt.AlignCenter | Qt.TextDontClip, option.palette, True,
                                 option.text, QPalette.WindowText)
            if option.state & QStyle.State_HasFocus:
                focus = QStyleOptionFocusRect()
                focus.initFrom(self)
                focus.rect = both.adjusted(-6, -3, 6, 3)
                painter.drawPrimitive(QStyle.PE_FrameFocusRect, focus)


class _Pages(QTabWidget):

    def __init__(self):
        super().__init__()
        self.setTabBar(_TabBar())            # only a subclass may call it


class KeyboardEditor(QMainWindow):

    def __init__(self, make_keys, make_languages, parent=None):
        """`make_keys()` gives a KbLayoutDialog, `make_languages()` a UserLanguagesTab."""
        super().__init__(parent)
        self.setWindowTitle(_("Configure Keymap"))
        self._make = {KEYS: make_keys, LANGUAGES: make_languages}
        self._page = {}
        self._shown = None
        self._came_with = None               # the key of the languages tab when it was shown
        self.pages = _Pages()
        self.pages.setObjectName("pages")
        self.pages.setDocumentMode(True)
        self.pages.setStyleSheet(_STYLE)
        bar = self.pages.tabBar()
        bar.setDrawBase(False)
        bar.setExpanding(True)               # the two share the width; setDocumentMode() cleared it
        font = bar.font()                    # not in the style sheet: the tabs would be sized
        font.setWeight(QFont.DemiBold)       # for the normal weight, and the text cut off
        bar.setFont(font)
        self.pages.setIconSize(QSize(20, 20))
        # TRANSLATORS: tab where the user chooses which key is at which place of the keyboard.
        for icon, text in zip(ICONS, (_("Key layout"), _("Custom languages"))):
            place = QScrollArea()            # a wide tab does not make the window too wide
            place.setWidgetResizable(True)   # for a small screen, nor the other tab with it
            place.setFrameShape(QScrollArea.NoFrame)
            self.pages.addTab(place, get_icon(icon), text)
        self.setCentralWidget(self.pages)
        self.pages.currentChanged.connect(self._show)

    @property
    def keys(self):
        return self._page.get(KEYS)

    @property
    def languages(self):
        return self._page.get(LANGUAGES)

    def open(self, index):
        """Show the window with this tab, read again: another keyboard can be connected
        since the tab was made."""
        selected = None
        if index == LANGUAGES and self.languages is not None:
            self.languages.refresh()
        elif index == KEYS and self.keys is not None:
            selected = self.keys.selected_index()
            self._shown = None
            self.pages.widget(KEYS).takeWidget()
            self._page.pop(KEYS).deleteLater()
        self.pages.setCurrentIndex(index)
        self._show(index)                    # setCurrentIndex() is silent for the current tab
        if selected is not None:
            self.keys.select_index(selected)
        if not self.isVisible():
            self.showMaximized()             # the board wants the whole screen
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def _show(self, index):
        if index == self._shown:
            return
        self._shown = index
        new = index not in self._page
        if new:
            page = self._page[index] = self._make[index]()
            # A read of the keyboard can answer after the window is closed. Its callback
            # keeps the page, and this keeps the window that owns the page.
            page.editor = self
            if index == KEYS:
                page.legend_wanted.connect(self._edit_legend)
            else:
                page.place_wanted.connect(self._find_place)
            self.pages.widget(index).setWidget(page)
            page.show()
        if index == KEYS:
            self._to_keys()
        else:
            self._to_languages()
            if new:
                self.languages.load()

    def _to_keys(self):
        # A key that was only shown there does not replace the selected one: Esc stays
        # selected after a look at the other tab.
        if self.languages is not None and (self.keys.selected_index() is None
                                           or self.languages.key != self._came_with):
            self.keys.select_index(self.keys.index_of(self.languages.key))

    def _to_languages(self):
        if self.keys is not None and self.keys.key_buffer is not None:
            layer = self.keys.default_layer_keycodes()
            if layer is not None:            # else the tab tries to read it
                self.languages.set_layer(layer)
            self.languages.pick_keycodes(self.keys.selected_keycodes())
        self._came_with = self.languages.key

    def _edit_legend(self):
        self.pages.setCurrentIndex(LANGUAGES)
        self.languages.edit_legend()

    def _find_place(self, name):
        self.pages.setCurrentIndex(KEYS)
        self.keys.find_place_for(name)

    def closeEvent(self, event):
        if self.languages is not None and self.languages.changed():
            self.pages.setCurrentIndex(LANGUAGES)     # what the question is about
            if not self.languages.may_discard():
                event.ignore()
                return
        super().closeEvent(event)
