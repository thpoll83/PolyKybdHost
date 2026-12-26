"""The "Language settings" window of the Custom languages tab: which language this is, its
flag, and how it is used. The tab applies the values when the window is confirmed."""
import functools

from PyQt5.QtCore import QLocale, Qt
from PyQt5.QtGui import (QColor, QIcon, QImage, QPainter, QPixmap, QStandardItem,
                         QStandardItemModel)
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox,
                             QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                             QVBoxLayout)

from polyhost.gui import file_dialogs, message_box
from polyhost.gui.layout_dialog import language_picker
from polyhost.gui.ui_kit import WrapLabel, set_button_icon, style_button_box
from polyhost.i18n import N_, _, _f, isolate
from polyhost.services import language_tags, user_lang_picture, user_languages
from polyhost.services.user_languages import UserLanguageError

#: The last entry of the flag box: it asks for a file.
CHOOSE_PICTURE = "choose"

#: The writing directions of a custom language, by the value the keyboard stores.
DIRECTIONS = {None: N_("Automatic"), "ltr": N_("Left to right"), "rtl": N_("Right to left")}
#: The mask of regional_flags with every flag on.
ALL_REGIONAL = 2 ** 64 - 1


def language_label(tag):
    """"Latin, Vatican City (la-VA)", in the language of the program where that is known."""
    if language_tags.is_own(tag):
        return _f("A language of your own: {tag}", tag=tag)
    text = language_picker.label(tag)
    found = language_tags.meaning(tag)
    if text == tag and found and found.language and found.country:
        text = f"{isolate(found.language)}, {isolate(found.country)} ({isolate(tag)})"
    return text


def meaning_text(tag):
    """What the tag in the field stands for, in words."""
    found = language_tags.meaning(tag)
    if found is None:
        return _("Type a language, e.g. Latin, and pick an entry of the list.")
    if language_tags.is_own(tag):
        return _f("{tag} is a language of your own. No real language has this tag.", tag=tag)
    if not found.language:
        return _f("{tag}: no language with the code {code} is known.",
                  tag=tag, code=tag.split("-")[0])
    if not found.country:
        return _f("{tag}: no country with the code {code} is known.",
                  tag=tag, code=tag.split("-")[-1])
    text = _f("{tag} is {language}, {country}.", tag=tag, language=found.language,
              country=found.country)
    return text if found.in_use else \
        text + " " + _("This language is not common there. Is it the one you mean?")


def tag_is_meant(parent, tag):
    """False when the tag stands for a language and a country that do not belong together,
    and the user says that it is a mistake."""
    found = language_tags.meaning(tag)
    if found and (found.in_use or language_tags.is_own(tag)):
        return True
    return message_box.question(
        parent, _("Custom languages"),
        meaning_text(tag) + "\n\n" + _("The computer and the keyboard use this tag. Is it right?"),
        default=QMessageBox.No) == QMessageBox.Yes


def is_tag(tag):
    try:
        user_languages.check_tag(tag)
    except UserLanguageError:
        return False
    return True


def picture_pixmap(flag, scale=1):
    """An own flag picture where the key shows it: a black keycap display, left aligned."""
    data = user_lang_picture.from_flag(flag)
    width, height = user_lang_picture.WIDTH, user_lang_picture.HEIGHT
    image = QImage(data, width, height, width // 8, QImage.Format_Mono)
    image.setColorTable([QColor("black").rgb(), QColor("white").rgb()])
    pixmap = QPixmap(72 * scale, 40 * scale)
    pixmap.fill(QColor("black"))
    painter = QPainter(pixmap)
    painter.drawImage(0, 0, image.scaled(width * scale, height * scale))
    painter.end()
    return pixmap


def flag_icon(icons, tag, flag, flags):
    """The icon of a language: the flag the user chose, else that of the country in `tag`.
    `flags` are the flags of the keyboard."""
    if user_lang_picture.is_picture(flag):
        return QIcon(picture_pixmap(flag))
    if flag:
        regional = any(f["lang"] == flag and not f.get("country") for f in flags)
        return icons.get_icon_for_lang(flag, ALL_REGIONAL if regional else 0)
    found = language_tags.meaning(tag)
    return icons.get_icon_for(tag.split("-")[-1]) if found and found.country else QIcon()


@functools.lru_cache(maxsize=1)
def _country_names():
    """{"DE": "Germany"}: the countries Qt has a locale of."""
    out = {}
    for found in QLocale.matchingLocales(QLocale.AnyLanguage, QLocale.AnyScript,
                                         QLocale.AnyCountry):
        out.setdefault(found.name().split("_")[-1], QLocale.countryToString(found.country()))
    return out


def flag_names(flags):
    """[(name, language)] of the flags of the keyboard, by name."""
    names, out = _country_names(), []
    for f in flags:
        country = f.get("country")
        out.append((f.get("name") or (f"{names[country]} ({country})" if country in names
                                      else str(country)), f["lang"]))
    return sorted(out)


def flag_name(flag, flags):
    """The entry of the flag box for `flag`."""
    if not flag:
        return _("Automatic")
    if user_lang_picture.is_picture(flag):
        return _("Own picture")
    return next((name for name, lang in flag_names(flags) if lang == flag), flag)


class TagCompleter(QCompleter):
    """The languages that fit what the user types in the tag field, by name or by tag. The
    last entry is a language that the user made up."""

    def __init__(self, field, own_tag):
        super().__init__(field)
        self._own_tag = own_tag
        self.setModel(QStandardItemModel(self))
        self.setCompletionMode(QCompleter.UnfilteredPopupCompletion)   # search() filters
        self.setMaxVisibleItems(12)
        self.popup().setMinimumWidth(360)
        field.textEdited.connect(self.search)          # before the field opens the list
        field.setCompleter(self)

    def search(self, text):
        self.model().clear()
        for tag, label in (*language_tags.search(text),
                           (self._own_tag, _f("A language of your own: {tag}", tag=self._own_tag))):
            item = QStandardItem(label)
            item.setData(tag, Qt.UserRole)
            self.model().appendRow(item)

    def pathFromIndex(self, index):
        return index.data(Qt.UserRole)


class LanguageSettings(QDialog):
    #: finished(): the user confirmed the values and wants to import a file, or wants to
    #: empty the language. Else QDialog.Accepted or QDialog.Rejected.
    IMPORT, EMPTY = 2, 3

    def __init__(self, draft, own_tag, icons, flags=(), own_picture=False, always=None,
                 stored=False, meant=(), parent=None, choose_direction=False):
        """`own_tag`: the tag for a made-up language. `flags`: what the keyboard has, empty
        before protocol 53. `choose_direction`: it takes a writing direction (protocol 56).
        `always`: does this language always use Unicode input, None when that cannot be
        chosen. `stored`: it is on the keyboard, so it can be emptied. `meant`: the tags that
        need no question (see tag_is_meant())."""
        super().__init__(parent)
        self.setWindowTitle(_("Language settings"))
        self._icons, self.flag_value, self._meant = icons, draft.flag, meant
        main = QVBoxLayout(self)
        main.setSpacing(10)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setColumnStretch(1, 1)
        self.tag = QLineEdit(draft.tag)
        # Not the tag alone: that looked like a tag that is already there.
        self.tag.setPlaceholderText(_f("e.g. {tag}", tag="Latin"))
        self.tag.setToolTip(_("Type a language or a country and pick an entry. You can also type "
                              "the tag, e.g. la-VA, haw-US or sr-Latn-RS."))
        self.tag.textEdited.connect(self._show_meaning)
        completer = TagCompleter(self.tag, own_tag)
        for signal in (completer.activated, completer.highlighted):    # these set the text
            signal[str].connect(self._show_meaning)
        self.meaning = WrapLabel("")
        grid.addWidget(QLabel(_("Language")), 0, 0)
        grid.addWidget(self.tag, 0, 1)
        grid.addWidget(self.meaning, 1, 1)
        self.flag = QComboBox()
        self.flag.setMaxVisibleItems(20)
        self.flag.setToolTip(_("The flag that the keyboard shows for this language. Automatic is "
                               "the flag of the country in the language tag."))
        if flags:
            self._list_flags(flags, own_picture)
            self.flag.activated.connect(self._flag_picked)
            grid.addWidget(QLabel(_("Flag")), 2, 0)
            grid.addWidget(self.flag, 2, 1)
        self.direction = QComboBox()
        self.direction.setToolTip(_("The keyboard mirrors the brackets of a language that is "
                                    "written from right to left, as the text on the screen shows "
                                    "them. Automatic looks at the letters of the keys A to Z."))
        for value, text in DIRECTIONS.items():
            self.direction.addItem(_(text), value)
        self.direction.setCurrentIndex(list(DIRECTIONS).index(draft.direction))
        if choose_direction:
            grid.addWidget(QLabel(_("Writing direction")), 3, 0)
            grid.addWidget(self.direction, 3, 1)
        main.addLayout(grid)

        self.override = QCheckBox(_("Replace the built-in language with this tag"))
        self.override.setChecked(draft.override)
        main.addWidget(self.override)
        self.always = QCheckBox(_("Always use Unicode input"))
        self.always.setToolTip(
            _("Also when a keyboard layout is installed for it on this computer"))
        self.always.setChecked(bool(always))
        self._always_offered = always is not None
        if self._always_offered:
            main.addWidget(self.always)

        self.import_button = QPushButton(_("Import a CLDR keyboard…"))
        self.import_button.setToolTip(_("Reads a keyboard layout file (.xml) of the Unicode CLDR "
                                        "project into this window. You save it afterwards."))
        self.import_button.clicked.connect(lambda: self.done(self.IMPORT))
        self.empty_button = set_button_icon(QPushButton(_("Empty this custom language…")), "delete")
        self.empty_button.clicked.connect(lambda: self.done(self.EMPTY))
        self.empty_button.setEnabled(stored)
        row = QHBoxLayout()
        for b in (self.import_button, self.empty_button):
            b.setAutoDefault(False)
            row.addWidget(b)
        row.addStretch(1)
        main.addSpacing(6)
        main.addLayout(row)
        self.box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        style_button_box(self.box)
        self.box.accepted.connect(self.accept)
        self.box.rejected.connect(self.reject)
        main.addSpacing(6)
        main.addWidget(self.box)
        self._show_meaning()
        self.resize(540, 0)

    def tag_value(self):
        """The tag, "" while there is none."""
        tag = self.tag.text().strip()
        return tag if is_tag(tag) else ""

    def always_value(self):
        """The choice of "Always use Unicode input", None when it was not offered."""
        return self.always.isChecked() if self._always_offered else None

    def _show_meaning(self, *_args):
        self.meaning.setText(meaning_text(self.tag.text().strip()))
        self.box.button(QDialogButtonBox.Ok).setEnabled(bool(self.tag_value()))

    def accept(self):
        tag = self.tag_value()
        if tag in self._meant or tag_is_meant(self, tag):
            super().accept()
        else:
            self.tag.setFocus()

    # -- the flag --------------------------------------------------------------------

    def _list_flags(self, flags, own_picture):
        self.flag.addItem(_("Automatic"), None)
        if own_picture:
            self.flag.addItem(_("Choose a picture…"), CHOOSE_PICTURE)
        for text, lang in flag_names(flags):
            self.flag.addItem(flag_icon(self._icons, "", lang, flags), text, lang)
        self._show_flag()

    def _show_flag(self):
        flag = self.flag_value
        if flag and self.flag.findData(flag) < 0:        # a picture, or set by polyctl
            self.flag.insertItem(1, flag_icon(self._icons, "", flag, ()), flag_name(flag, ()), flag)
        self.flag.setCurrentIndex(self.flag.findData(flag) if flag else 0)

    def _flag_picked(self, *_args):
        if self.flag.currentData() == CHOOSE_PICTURE:
            self.flag_value = self._ask_picture() or self.flag_value
            self._show_flag()
        else:
            self.flag_value = self.flag.currentData()

    def _ask_picture(self):
        """The "flag" value of a picture file, None when the user took none."""
        path, _filter = file_dialogs.get_open_file_name(
            self, _("Choose a picture for the flag"), "",
            _("Pictures (*.png *.jpg *.jpeg *.bmp *.gif *.webp)"))
        if not path:
            return None
        try:
            flag = user_lang_picture.to_flag(user_lang_picture.convert_file(path))
        except UserLanguageError as e:
            message_box.warning(self, _("Custom languages"),
                                _f("Could not read the picture: {error}", error=e))
            return None
        return flag if self._confirm_picture(flag) else None

    def _confirm_picture(self, flag):
        box = message_box.MessageBox(
            QMessageBox.Question, _("Custom languages"),
            _("The keyboard shows the picture like this, with the language code at its right. "
              "Use it?"), QMessageBox.Yes | QMessageBox.No, self)
        box.set_picture(picture_pixmap(flag, 4))
        return box.exec_() in (QMessageBox.Yes, QDialog.Accepted)
