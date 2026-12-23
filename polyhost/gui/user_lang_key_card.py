"""The selected key in the Custom languages tab: what it shows and types at each level, and
the one editor for what the selected level types."""
import unicodedata

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFrame, QGridLayout,
                             QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QStackedWidget,
                             QToolButton, QVBoxLayout, QWidget)

from polyhost.device.keys import KeyCode
from polyhost.gui.flow_layout import FlowLayout
from polyhost.gui.ui_kit import WrapLabel, card
from polyhost.gui.user_lang_draft import output_kind
from polyhost.i18n import N_, _, _f
from polyhost.services import user_lang_outputs, user_languages

LEVELS = {"normal": N_("Normal"), "shift": N_("Shift"), "caps": N_("Caps Lock"),
          "altgr": N_("AltGr"), "shift_altgr": N_("Shift + AltGr")}
#: What a level types, in the order of the buttons.
KINDS = {"": N_("Computer's layout"), "legend": N_("What it shows"),
         "unicode": N_("Other characters"), "remap": N_("Other key"), "dead": N_("Dead key")}
PICTURE = QSize(72 * 2, 40 * 2)
#: The palettes of gui/theme.py have no colour of their own for what is disabled.
_STYLE = "QLabel:disabled, QToolButton:disabled { color: #808080; }"


def key_label(name):
    """"Left bracket" for KC_LEFT_BRACKET."""
    text = name.removeprefix("KC_").replace("_", " ")
    return text if len(text) < 4 else text.capitalize()


def _mark_text(mark):
    return f"\u25CC{mark}  U+{ord(mark):04X}"


def _visible(text):
    """A mark needs a letter to stand on."""
    return "\u25CC" + text if text and unicodedata.combining(text[0]) else text


class _Field(QLineEdit):
    entered = pyqtSignal()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.entered.emit()


class _Level:
    """One line of the card."""

    def __init__(self, name):
        self.button = QToolButton()
        self.button.setText(name)
        self.button.setCheckable(True)
        self.button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.legend = _Field()
        self.legend.setMaxLength(user_languages.MAX_CODEPOINTS * 2)   # UTF-16 units
        self.legend.setFixedWidth(90)
        self.types = QLabel()
        self.types.setTextFormat(Qt.PlainText)


class KindButtons(QWidget):
    """The choices of KINDS side by side, one of them pressed. In a second line when the
    window is too narrow for the words of the language."""
    picked = pyqtSignal()

    def __init__(self):
        super().__init__()
        row = FlowLayout(self, spacing=0)
        self.group = QButtonGroup(self)
        self.button = {}
        for kind, text in KINDS.items():
            b = QToolButton()
            b.setText(_(text))
            b.setCheckable(True)
            self.group.addButton(b)
            self.button[kind] = b
            row.addWidget(b)
        self.group.buttonClicked.connect(lambda _b: self.picked.emit())
        self.set_value("")

    def value(self):
        return next(kind for kind, b in self.button.items() if b.isChecked())

    def set_value(self, kind):
        self.button[kind].setChecked(True)


class OutputEditor(QWidget):
    """What one level types."""
    edited = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.kind = KindButtons()
        self.text = QLineEdit()
        self.text.setPlaceholderText(_("Up to three characters"))
        self.text.setFixedWidth(260)
        self.key = QComboBox()
        self.key.setMaxVisibleItems(20)
        names = {}
        for kc in KeyCode:
            if kc.value in user_lang_outputs.KEYCODES:
                names.setdefault(kc.value, kc.name)
        for value in sorted(names):
            self.key.addItem(key_label(names[value]), names[value])
        self.shift, self.altgr = QCheckBox(_("Shift")), QCheckBox(_("AltGr"))
        self.mark = QComboBox()
        for mark in user_lang_outputs.DEAD_GLYPHS:
            self._add_mark(mark)

        remap = QWidget()
        self.detail = QStackedWidget()
        self.detail.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.pages = {"unicode": QWidget(), "remap": remap, "dead": QWidget()}
        for kind, widgets in (("unicode", [self.text]), ("dead", [self.mark]),
                              ("remap", [self.key, self.shift, self.altgr])):
            row = QHBoxLayout(self.pages[kind])
            row.setContentsMargins(0, 0, 0, 0)
            for w in widgets:
                row.addWidget(w)
            row.addStretch(1)
            self.detail.addWidget(self.pages[kind])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.kind)
        layout.addWidget(self.detail)

        self.kind.picked.connect(self._kind_picked)
        for signal in (self.text.textEdited, self.key.activated, self.mark.activated,
                       self.shift.clicked, self.altgr.clicked):
            signal.connect(self._edited)

    def _add_mark(self, mark):
        self.mark.addItem(_mark_text(mark), mark)
        self.mark.setItemData(self.mark.count() - 1, unicodedata.name(mark, ""), Qt.ToolTipRole)

    def load(self, output, can_type_legend):
        kind = output_kind(output)
        self.kind.set_value(kind)
        self.kind.button["legend"].setEnabled(can_type_legend)
        self.detail.setVisible(kind in self.pages)
        if kind in self.pages:
            self.detail.setCurrentWidget(self.pages[kind])
        if kind != "unicode":
            self.text.clear()
        elif self.text.text() != output["unicode"]:       # setText() moves the cursor
            self.text.setText(output["unicode"])
        mods = output.get("mods") or [] if kind == "remap" else []
        if kind == "remap":
            self.key.setCurrentIndex(max(0, self.key.findData(output["remap"])))
        self.shift.setChecked("shift" in mods)
        self.altgr.setChecked("altgr" in mods)
        if kind == "dead":
            if self.mark.findData(output["dead"]) < 0:    # set by an assistant or polyctl
                self._add_mark(output["dead"])
            self.mark.setCurrentIndex(self.mark.findData(output["dead"]))

    def output(self):
        kind = self.kind.value()
        if kind == "unicode":
            return {"unicode": self.text.text()}
        if kind == "remap":
            out = {"remap": self.key.currentData()}
            mods = [m for m, box in (("shift", self.shift), ("altgr", self.altgr))
                    if box.isChecked()]
            return {**out, "mods": mods} if mods else out
        if kind == "dead":
            return {"dead": self.mark.currentData()}
        return kind or None

    def _kind_picked(self):
        self._edited()
        if self.kind.value() == "unicode":
            self.text.setFocus()

    def _edited(self, *_args):
        self.edited.emit(self.output())


class KeyCard(QWidget):
    legend_edited = pyqtSignal(str, str)              # level, text
    output_edited = pyqtSignal(str, object)           # level, output

    def __init__(self):
        super().__init__()
        self.level, self._draft, self._key = "normal", None, ""
        self.setStyleSheet(_STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame, layout = card()
        outer.addWidget(frame)
        row = QHBoxLayout()
        layout.addLayout(row)
        layout.addStretch(1)

        self.title = self._heading()
        self.picture = QLabel()              # the key, large
        self.picture.setFixedSize(PICTURE)
        self.picture.setScaledContents(True)
        left = QVBoxLayout()
        left.addWidget(self.title)
        left.addWidget(self.picture)
        left.addStretch(1)
        row.addLayout(left)
        row.addSpacing(16)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        # TRANSLATORS: column heads: what the key shows, what the key types.
        for col, text in ((1, _("Shows")), (2, _("Types"))):
            grid.addWidget(QLabel(text), 0, col)
        self.rows, group = {}, QButtonGroup(self)
        for r, (level, name) in enumerate(LEVELS.items(), 1):
            line = self.rows[level] = _Level(_(name))
            group.addButton(line.button)
            for col, w in enumerate((line.button, line.legend, line.types)):
                grid.addWidget(w, r, col)
            line.button.clicked.connect(lambda _on=False, v=level: self.edit_legend(v))
            line.legend.entered.connect(lambda v=level: self.select(v))
            line.legend.textEdited.connect(lambda text, v=level: self.legend_edited.emit(v, text))
        self.rows["normal"].legend.setToolTip(
            _("A key without a normal legend shows the US English one."))
        grid.setColumnMinimumWidth(2, 130)
        row.addLayout(grid)
        row.addSpacing(16)

        line = QFrame()
        line.setFrameShape(QFrame.VLine)
        line.setFrameShadow(QFrame.Sunken)
        row.addWidget(line)
        row.addSpacing(16)

        self.heading = self._heading()
        self.output = OutputEditor()
        self.output.edited.connect(lambda out: self.output_edited.emit(self.level, out))
        self.sentence = WrapLabel("")
        self.sentence.setTextFormat(Qt.PlainText)
        right = QVBoxLayout()
        right.addWidget(self.heading)
        right.addWidget(self.output)
        right.addWidget(self.sentence)
        right.addStretch(1)
        row.addLayout(right, 1)

    @staticmethod
    def _heading():
        label = QLabel()
        label.setStyleSheet("font-weight: 600;")
        return label

    def load(self, draft, key):
        """Show this key of the draft, at the level that is selected."""
        self._draft, self._key = draft, key
        self.title.setText(_f("Key {key}", key=key_label(key)))
        for level, row in self.rows.items():
            legend, output = draft.legend(key, level), draft.output(key, level)
            if row.legend.text() != legend:               # setText() moves the cursor
                row.legend.setText(legend)
            row.legend.setPlaceholderText(
                _visible(output["dead"]) if output_kind(output) == "dead" else "")
            row.types.setText(self._types(level) if output else self._types_as(level))
            row.types.setEnabled(bool(output))            # grey: not chosen here
        self.select(self.level)

    def select(self, level):
        self.level = level
        self.rows[level].button.setChecked(True)
        if self._draft is None:
            return
        legend, output = self._draft.legend(self._key, level), self._draft.output(self._key, level)
        name = key_label(self._key)
        self.heading.setText(_f(
            # TRANSLATORS: above the choices of what a key types; {keys} is "A" or "AltGr + A".
            "{keys} types", keys=name if level == "normal" else f"{_(LEVELS[level])} + {name}"))
        self.output.load(output, bool(user_lang_outputs.typed_text(legend)))
        self.sentence.setText(self._sentence(level, output_kind(output)))

    def edit_legend(self, level=None):
        """Put the cursor in what this level shows, the selected one by default."""
        self.select(level or self.level)
        self.rows[self.level].legend.setFocus()
        self.rows[self.level].legend.selectAll()

    def show_picture(self, pixmap):
        self.picture.setVisible(pixmap is not None)
        if pixmap is not None:
            self.picture.setPixmap(pixmap)

    def _types(self, level):
        """What this level types by the choice of the user."""
        output = self._draft.output(self._key, level)
        kind = output_kind(output)
        if kind == "legend":
            return _visible(user_lang_outputs.typed_text(self._draft.legend(self._key, level))
                            or "")
        if kind == "unicode":
            return _visible(output["unicode"])
        if kind == "remap":
            return " + ".join([_(LEVELS[m]) for m in output.get("mods") or []]
                              + [key_label(output["remap"])])
        if kind == "dead":
            return _f("accent {accent}", accent=_visible(output["dead"]))
        return ""

    def _types_as(self, level):
        same = self._same_as(level)
        return _f("same as {level}", level=_(LEVELS[same])) if same else _("computer's layout")

    def _same_as(self, level):
        """The other level that decides what Caps Lock types, "" for none."""
        same = self._draft.caps_as(self._key) if level == "caps" else ""
        return same if same and self._draft.output(self._key, same) else ""

    def _sentence(self, level, kind):
        if kind == "legend":
            return _f("The key types what it shows: {characters}", characters=self._types(level))
        if kind == "unicode" and not self._types(level):
            return _("Type the characters into the field.")
        error = self._draft.key_error(self._key)
        if error:
            return error
        if kind == "unicode":
            return _("The key types these characters.")
        if kind == "remap":
            return _("The key does what the chosen key does in the computer's layout.")
        if kind == "dead":
            return _("The key puts this accent on the next letter.")
        same = self._same_as(level)
        if same:
            return _f("With Caps Lock the key types the same as {level}. Choose here to change "
                      "that.", level=_(LEVELS[same]))
        return _("The keyboard layout of the computer decides what the key types.")
