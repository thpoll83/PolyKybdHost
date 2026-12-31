"""A searchable combo box for a keyboard language.

The keyboard has more than 240 languages. The list is sorted by name, and typing in
the field shows the languages where each typed word starts a word of the name, the
country or the code. Names in the UI language, in English and in the language itself
all match, with or without accents: "kor", "deutsch schw" and "de-ch" work.
"""
import functools
import json
import pathlib
import unicodedata

from PyQt5.QtCore import QEvent, QSortFilterProxyModel, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QComboBox, QCompleter

from polyhost import i18n
from polyhost.services.lang_regions import LAYOUT_VARIANTS

NAMES_FILE = pathlib.Path(__file__).parents[2] / "res" / "language_names.json"

SEARCH_ROLE = Qt.UserRole + 1
MAIN_ROLE = Qt.UserRole + 2
MAX_VISIBLE = 16
FIELD_CHARS = 26
USUAL_LANG = "en-US"     # its name is never cut off, see minimumSizeHint()
FIELD_MARGIN = 8         # px: the margins of the text field in the box, and the cursor


@functools.lru_cache(maxsize=1)
def _names():
    return json.loads(NAMES_FILE.read_text(encoding="utf-8"))


def fold(text):
    """Lower case without accents, so "turkce" finds "Türkçe"."""
    # Letters with a stroke have no decomposition; dotless i must match a typed i. The
    # ʻokina and the modifier apostrophe are letters to Unicode, but few people type them.
    text = text.casefold().translate({ord("ł"): "l", ord("ø"): "o", ord("đ"): "d",
                                      ord("ı"): "i", ord("ʻ"): None, ord("ʼ"): None})
    # Cf: invisible joiners and direction marks, which nobody types in a search.
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")


def words(text):
    # By category, not \w+: vowel signs of Indic scripts are not \w and would split a
    # word. The names use the dashes, commas and brackets of many scripts.
    return "".join(" " if unicodedata.category(c)[0] in "PZC" or c == "&" else c
                   for c in fold(text)).split()


def label(code):
    """"Korean, South Korea (ko-KR)" in the UI language; the code when unnamed."""
    name, country = _localized(code, i18n.current_language())
    if not name:
        return code
    variant = LAYOUT_VARIANTS.get(code)
    if variant:
        name = f"{name} {variant}"
    return f"{i18n.isolate(name)}, {i18n.isolate(country)} ({i18n.isolate(code)})"


def _localized(code, ui_code):
    ui = _names()["ui"]
    lang, _sep, country = code.partition("-")
    found = []
    for table, key in (("languages", lang), ("countries", country)):
        found.append(ui.get(ui_code, {}).get(table, {}).get(key)
                     or ui["en"][table].get(key, ""))
    return found


def search_words(code):
    """``(language, country)``: the words that find ``code``, by what they name."""
    lang, _sep, country = code.partition("-")
    native = _names()["native"]
    language = [lang, LAYOUT_VARIANTS.get(code, ""), native.get(code) or native.get(lang, "")]
    place = [country]
    for ui_code in {"en", i18n.current_language()}:
        name, where = _localized(code, ui_code)
        language.append(name)
        place.append(where)
    return words(" ".join(language)), words(" ".join(place))


class _WordFilter(QSortFilterProxyModel):
    """Rows where every typed word starts one of the row's search words.

    A match on the language comes before a match on the country only, so "span" lists
    Spanish before the Basque of Spain. Of each language the main layout comes first
    (German of Germany), the rest stays in the list's order."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._typed = []

    def set_query(self, text):
        self._typed = words(text)
        self.invalidate()
        self.sort(0 if self._typed else -1)

    @staticmethod
    def _starts(have, typed):
        return any(h.startswith(typed) for h in have)

    def filterAcceptsRow(self, row, parent):  # noqa: N802 — Qt override
        language, country = self.sourceModel().index(row, 0, parent).data(SEARCH_ROLE)
        return all(self._starts(language + country, t) for t in self._typed)

    def _rank(self, index):
        language, _country = index.data(SEARCH_ROLE)
        return (not any(self._starts(language, t) for t in self._typed),
                not index.data(MAIN_ROLE), index.row())

    def lessThan(self, left, right):  # noqa: N802 — Qt override
        return self._rank(left) < self._rank(right)


class LanguagePicker(QComboBox):
    """`languageChanged(code)` fires when another language is chosen."""

    languageChanged = pyqtSignal(str)

    def __init__(self, codes, parent=None):
        super().__init__(parent)
        rows = sorted(((label(c), c) for c in codes), key=lambda r: (fold(r[0]), r[1]))
        # The firmware added the main layout of a language before its other countries.
        main = {}
        for code in codes:
            main.setdefault(code[:2], code)
        for row, (text, code) in enumerate(rows):
            self.addItem(text, code)
            self.setItemData(row, search_words(code), SEARCH_ROLE)
            self.setItemData(row, main[code[:2]] == code, MAIN_ROLE)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setMaxVisibleItems(MAX_VISIBLE)
        # The longest names would push the layer buttons out of the editor's header, so
        # the field has a fixed width and only the lists are as wide as the names.
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(FIELD_CHARS)
        self._filter = _WordFilter(self)
        self._filter.setSourceModel(self.model())
        # The proxy does the filtering, so the completer shows all of its rows.
        completer = QCompleter(self._filter, self)
        completer.setCompletionMode(QCompleter.UnfilteredPopupCompletion)
        completer.setMaxVisibleItems(MAX_VISIBLE)
        self.setCompleter(completer)
        width = (self.view().sizeHintForColumn(0) + self.view().verticalScrollBar().sizeHint().width()
                 + 2 * self.view().frameWidth())
        self.view().setMinimumWidth(width)
        completer.popup().setMinimumWidth(width)
        # noinspection PyUnresolvedReferences
        completer.activated.connect(self._show_current)
        edit = self.lineEdit()
        edit.textEdited.connect(self._filter.set_query)
        edit.returnPressed.connect(self._pick_typed)
        edit.editingFinished.connect(self._show_current)
        edit.installEventFilter(self)
        # noinspection PyUnresolvedReferences
        self.currentIndexChanged.connect(self._on_index_changed)

    def minimumSizeHint(self):  # noqa: N802 — Qt override
        """Room for the whole name of the usual language, in the font of the field."""
        size, metrics = super().sizeHint(), self.fontMetrics()
        # sizeHint() is the frame and the arrow around FIELD_CHARS times an "X".
        around = size.width() - FIELD_CHARS * metrics.horizontalAdvance("X")
        # The text field can have another font than the box around it.
        name = self.lineEdit().fontMetrics().horizontalAdvance(label(USUAL_LANG))
        size.setWidth(around + name + FIELD_MARGIN)
        return size

    def language(self):
        return self.currentData()

    def languages(self):
        return [self.itemData(i) for i in range(self.count())]

    def set_language(self, code):
        index = self.findData(code)
        if index >= 0:
            self.setCurrentIndex(index)

    def _on_index_changed(self, index):
        self._show_current()
        if index >= 0:
            self.languageChanged.emit(self.itemData(index))

    def _pick_typed(self):
        """Enter chooses the first match of what was typed.

        The completer sends Enter here before it chooses a highlighted result itself."""
        popup = self.completer().popup()
        if popup.isVisible() and popup.currentIndex().isValid():
            return
        text = self.lineEdit().text()
        if text == self.itemText(self.currentIndex()):
            return
        self._filter.set_query(text)
        if words(text) and self._filter.rowCount():
            self.set_language(self._filter.index(0, 0).data(Qt.UserRole))
        self._show_current()

    def _show_current(self, *_args):
        """The field names the chosen language again, whatever was typed."""
        if self.currentIndex() >= 0:
            self.lineEdit().setText(self.itemText(self.currentIndex()))
            self.lineEdit().setCursorPosition(0)

    def eventFilter(self, obj, event):  # noqa: N802 — Qt override
        # A click selects the whole name, so typing replaces it. After the event:
        # the press itself would clear the selection again.
        if obj is self.lineEdit() and event.type() == QEvent.FocusIn:
            QTimer.singleShot(0, obj.selectAll)
        return super().eventFilter(obj, event)
