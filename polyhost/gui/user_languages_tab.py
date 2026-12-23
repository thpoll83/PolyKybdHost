"""The "Custom languages" tab of gui/keyboard_editor.py: define a keycap language by hand.

One user language at a time: its tag, the legends of the 49 keys that show a language
legend, and what each legend types (services/user_lang_outputs.py). The keys are drawn
with the keyboard's own rules (KeycapPreview.render_user_key) on its board
(gui/user_lang_board.py). Every core call goes
through ``run_async(fn, done)`` (``host._core_click``), so it works in client mode
without blocking the GUI thread.

`Draft` holds the language being edited and has no Qt in it. A key in it is
{"normal", "shift", "caps", "altgr", "output"}, each only when set, as
user_lang_outputs.split() takes it.
"""
import copy
import functools
import logging
import sys
import unicodedata

from PyQt5.QtCore import QLocale, QSize, Qt, pyqtSignal
from PyQt5.QtGui import (QColor, QIcon, QImage, QPainter, QPixmap, QStandardItem,
                         QStandardItemModel)
from PyQt5.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QCompleter, QDialog,
                             QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                             QSizePolicy, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from polyhost.core import language_typing
from polyhost.device.keys import KeyCode
from polyhost.gui import file_dialogs, message_box
from polyhost.gui.layout_dialog.keycap_preview import KeycapPreview
from polyhost.gui.ui_kit import CARD_STYLE, WrapLabel, card, muted, set_button_icon
from polyhost.gui.user_lang_board import UserLangBoard, tap_keycode
from polyhost.gui.user_layout_card import LEVELS, UserLayoutCard, offered
from polyhost.i18n import N_, _, _f
from polyhost.services import (cldr_keyboard, language_tags, user_lang_outputs, user_lang_picture,
                               user_languages)
from polyhost.services.unicode_cache import UnicodeCache
from polyhost.services.user_languages import VARIANT_NAMES, UserLanguageError

log = logging.getLogger("PolyHost")

#: The keys with a language legend, as they stand on an ISO board.
BOARD = (
    ("KC_GRAVE", *(f"KC_{d}" for d in "1234567890"), "KC_MINUS", "KC_EQUAL"),
    (*(f"KC_{c}" for c in "QWERTYUIOP"), "KC_LEFT_BRACKET", "KC_RIGHT_BRACKET", "KC_BACKSLASH"),
    (*(f"KC_{c}" for c in "ASDFGHJKL"), "KC_SEMICOLON", "KC_QUOTE", "KC_NONUS_HASH"),
    ("KC_NONUS_BACKSLASH", *(f"KC_{c}" for c in "ZXCVBNM"), "KC_COMMA", "KC_DOT", "KC_SLASH"),
)
#: Why this computer takes no characters from the keyboard, by sys.platform.
NO_UNICODE = {
    "linux": N_("This computer takes no Unicode input now because IBus is not running, so the "
                "keyboard sends only the other keys you chose, not the characters."),
    "win32": N_("This computer takes no Unicode input now because WinCompose is not running, so "
                "the keyboard sends only the other keys you chose, not the characters."),
    "darwin": N_("This computer takes no Unicode input now because PolyHost has no Accessibility "
                 "permission, so the keyboard sends only the other keys you chose, not the "
                 "characters."),
}
#: What a legend types, in the order of the buttons.
KINDS = {"": N_("Computer's layout"), "legend": N_("Legend"), "unicode": N_("Characters"),
         "remap": N_("Other key"), "dead": N_("Dead key")}
PICTURE = QSize(72 * 2, 40 * 2)


#: The last entry of the flag box: it asks for a file.
CHOOSE_PICTURE = "choose"


def _picture_pixmap(flag, scale=1):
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


#: The mask of regional_flags with every flag on.
ALL_REGIONAL = 2 ** 64 - 1


def canonical_name(name):
    """The name user_languages.decode() gives this key."""
    return user_languages.key_names()[user_languages.key_index(name)]


def _output_kind(output):
    if not output:
        return ""
    return output if isinstance(output, str) else next(
        k for k in ("unicode", "remap", "dead") if k in output)


#: Rules that the note after an import names; a file can have hundreds.
_RULES_SHOWN = 10


class Draft:
    """The user language being edited."""

    def __init__(self, tag="", override=False, keys=None, flag=None):
        self.tag, self.override, self.keys, self.flag = tag, override, {}, flag
        for name, spec in (keys or {}).items():
            spec = copy.deepcopy(spec)
            for level, out in (spec.get("output") or {}).items():
                # The dead-key glyph follows from the mark; the field stays empty.
                if (_output_kind(out) == "dead"
                        and spec.get(level) == user_lang_outputs.DEAD_GLYPHS.get(out["dead"])):
                    spec.pop(level)
            self.keys[name] = spec

    def same_as(self, other):
        return (self.tag, self.override, self.flag, self.description()) == \
            (other.tag, other.override, other.flag, other.description())

    def changed_keys(self, other):
        """The keys that differ from `other`, in its order and then this one's."""
        mine, theirs = self.description(), other.description()
        return [k for k in {**theirs, **mine} if mine.get(k) != theirs.get(k)]

    def legend(self, key, level):
        return self.keys.get(key, {}).get(level) or ""

    def output(self, key, level):
        return (self.keys.get(key, {}).get("output") or {}).get(level)

    def set_legend(self, key, level, text):
        """Set one legend. The Shift legend follows a one-letter normal legend while it
        is empty or still the capital of the old one."""
        if text == self.legend(key, level):
            return                    # only the output changed: an empty Shift stays empty
        old = self.legend(key, "normal")
        spec = self.keys.setdefault(key, {})
        spec[level] = text
        if level == "normal" and self.legend(key, "shift") in ("", _capital(old)):
            spec["shift"] = _capital(text)

    def set_output(self, key, level, output):
        outputs = self.keys.setdefault(key, {}).setdefault("output", {})
        if output:
            outputs[level] = output
        else:
            outputs.pop(level, None)

    def type_legends(self):
        """Every legend without an output types itself; the number of legends set."""
        n = 0
        for key, spec in self.keys.items():
            for level in VARIANT_NAMES:
                text = spec.get(level)
                if text and not self.output(key, level) \
                        and user_lang_outputs.typed_text(text) is not None:
                    self.set_output(key, level, "legend")
                    n += 1
        return n

    def description(self):
        """The keys as user_language_define() takes them. An empty Shift legend stays
        in it, so that the capital is not filled in for a legend the user removed."""
        out = {}
        for key, spec in self.keys.items():
            shown = {v: spec[v] for v in VARIANT_NAMES if spec.get(v)}
            if spec.get("output"):
                shown["output"] = dict(spec["output"])
            if shown:
                shown.setdefault("shift", "")
                out[key] = shown
        return out

    def key_error(self, key):
        """Why this key cannot be stored, "" when it can."""
        spec = self.description().get(key)
        try:
            if spec:
                user_lang_outputs.normalize({key: spec})
        except UserLanguageError as e:
            return str(e)
        return ""

    def error(self):
        """Why this language cannot be stored, "" when it can."""
        try:
            user_languages.check_tag(self.tag)
            user_lang_outputs.normalize(self.description())
        except UserLanguageError as e:
            return str(e)
        return ""


def _capital(text):
    return text.upper() if len(text) == 1 and len(text.upper()) == 1 and text.upper() != text \
        else ""


def _mark_text(mark):
    return f"\u25CC{mark}  U+{ord(mark):04X}"


@functools.lru_cache(maxsize=1)
def _country_names():
    """{"DE": "Germany"}: the countries Qt has a locale of."""
    out = {}
    for found in QLocale.matchingLocales(QLocale.AnyLanguage, QLocale.AnyScript,
                                         QLocale.AnyCountry):
        out.setdefault(found.name().split("_")[-1], QLocale.countryToString(found.country()))
    return out


def _shrinkable(box, letters):
    """Let a choice box be narrower than its longest text; the open list stays as wide."""
    box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    box.setMinimumContentsLength(letters)
    box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    box.view().setMinimumWidth(box.view().sizeHintForColumn(0) + 40)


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
        own = self._own_tag()
        for tag, label in (*language_tags.search(text),
                           (own, _f("A language of your own: {tag}", tag=own))):
            item = QStandardItem(label)
            item.setData(tag, Qt.UserRole)
            self.model().appendRow(item)

    def pathFromIndex(self, index):
        return index.data(Qt.UserRole)


class WhenItFits(QWidget):
    """Shows `child`, which has a fixed size, only when there is room for all of it. The
    window can then be narrower than with it."""

    def __init__(self, child):
        super().__init__()
        self.child, self.wanted = child, True
        child.setParent(self)
        self.setFixedHeight(child.height())
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def sizeHint(self):
        return self.child.size()

    def minimumSizeHint(self):
        return QSize(0, self.child.height())

    def set_wanted(self, wanted):
        """False hides the child however much room there is."""
        self.wanted = wanted
        self._update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update()

    def _update(self):
        self.child.setVisible(self.wanted and self.width() >= self.child.width())


class KindButtons(QWidget):
    """The choices of KINDS side by side, one of them pressed."""
    picked = pyqtSignal()

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.group = QButtonGroup(self)
        self.button = {}
        for kind, text in KINDS.items():
            b = QToolButton()
            b.setText(_(text))
            b.setCheckable(True)
            self.group.addButton(b)
            self.button[kind] = b
            row.addWidget(b)
        self.button[""].setToolTip(_("What the computer's layout gives"))
        self.group.buttonClicked.connect(lambda _b: self.picked.emit())
        self.set_value("")

    def value(self):
        return next(kind for kind, b in self.button.items() if b.isChecked())

    def set_value(self, kind):
        self.button[kind].setChecked(True)


class OutputRow(QWidget):
    """One level of the selected key: its legend and what it types."""

    def __init__(self, level, changed):
        super().__init__()
        self.level, self._changed = level, changed
        self._loading = False
        self.legend = QLineEdit()
        self.legend.setMaxLength(user_languages.MAX_CODEPOINTS * 2)   # UTF-16 units
        self.legend.setFixedWidth(90)
        self.kind = KindButtons()
        self.text = QLineEdit()
        self.text.setPlaceholderText(_("Up to three characters"))
        self.key = QComboBox()
        self.key.setMaxVisibleItems(20)
        names = {}
        for kc in KeyCode:
            if kc.value in user_lang_outputs.KEYCODES:
                names.setdefault(kc.value, kc.name)
        for value in sorted(names):
            self.key.addItem(names[value].removeprefix("KC_"), names[value])
        _shrinkable(self.key, 5)
        self.shift, self.altgr = QCheckBox(_("Shift")), QCheckBox(_("AltGr"))
        self.mark = QComboBox()
        for mark in user_lang_outputs.DEAD_GLYPHS:
            self._add_mark(mark)

        remap = QWidget()
        row = QHBoxLayout(remap)
        row.setContentsMargins(0, 0, 0, 0)
        for w in (self.key, self.shift, self.altgr):
            row.addWidget(w)
        row.addStretch(1)
        self.detail = QStackedWidget()
        self.pages = {"": QWidget(), "unicode": self.text, "remap": remap, "dead": self.mark}
        self.pages["legend"] = self.pages[""]
        for kind in ("", "unicode", "remap", "dead"):
            self.detail.addWidget(self.pages[kind])
        self.detail.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        for signal in (self.legend.textEdited, self.text.textEdited, self.kind.picked,
                       self.key.activated, self.mark.activated, self.shift.clicked,
                       self.altgr.clicked):
            signal.connect(self._edited)

    def _add_mark(self, mark):
        self.mark.addItem(_mark_text(mark), mark)
        self.mark.setItemData(self.mark.count() - 1, unicodedata.name(mark, ""), Qt.ToolTipRole)

    def load(self, legend, output):
        kind = _output_kind(output)
        # Only a changed text is set: setText() moves the cursor to the end.
        if self.legend.text() != legend:
            self.legend.setText(legend)
        self.kind.set_value(kind)
        self.detail.setCurrentWidget(self.pages[kind])
        if kind == "unicode":
            if self.text.text() != output["unicode"]:
                self.text.setText(output["unicode"])
        else:
            self.text.clear()
        mods = output.get("mods") or [] if kind == "remap" else []
        if kind == "remap":
            self.key.setCurrentIndex(max(0, self.key.findData(output["remap"])))
        self.shift.setChecked("shift" in mods)
        self.altgr.setChecked("altgr" in mods)
        if kind == "dead":
            if self.mark.findData(output["dead"]) < 0:    # set by an assistant or polyctl
                self._add_mark(output["dead"])
            self.mark.setCurrentIndex(self.mark.findData(output["dead"]))
        self.legend.setPlaceholderText(
            f"\u25CC{output['dead']}" if kind == "dead" else "")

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

    def _edited(self, *_args):
        self._changed(self.level, self.legend.text(), self.output())


class UserLanguagesTab(QWidget):
    place_wanted = pyqtSignal(str)            # a key that is not on the default layer

    def __init__(self, core, run_async, parent=None, on_changed=lambda: None,
                 on_layout_changed=lambda: None):
        super().__init__(parent)
        self._on_changed = on_changed         # after a write: the language list may differ
        self.core, self.run_async = core, run_async
        self.preview = KeycapPreview()
        self.slots, self.busy = [], False
        self._to_legend = False               # edit_legend() waits for the keyboard
        self.saved, self.draft = Draft(), Draft()
        self.slot = 0
        self.key = canonical_name("KC_Q")
        self.setStyleSheet(CARD_STYLE)
        main = QVBoxLayout(self)

        self.slot_box = QComboBox()
        self.slot_box.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.slot_box.activated.connect(self._pick_slot)
        self.tag = QLineEdit()
        # Not the tag alone: that looked like a tag that is already there.
        self.tag.setPlaceholderText(_f("e.g. {tag}", tag="Latin"))
        self.tag.setFixedWidth(130)
        self.tag.setToolTip(_("Type a language or a country and pick an entry. You can also type "
                              "the tag, e.g. la-VA, haw-US or sr-Latn-RS."))
        self.tag.textEdited.connect(self._tag_edited)
        completer = TagCompleter(self.tag, self._own_tag)
        for signal in (completer.activated, completer.highlighted):    # these set the text
            signal[str].connect(self._tag_edited)
        self.override = QCheckBox(_("Replace the built-in language with this tag"))
        self.override.clicked.connect(self._tag_edited)
        top = QHBoxLayout()
        top.addWidget(QLabel(_("Custom language")))
        top.addWidget(self.slot_box)
        top.addSpacing(12)
        top.addWidget(QLabel(_("Language")))
        top.addWidget(self.tag)
        self.flag = QComboBox()
        self.flag.setMaxVisibleItems(20)
        self.flag.setToolTip(_("The flag that the keyboard shows for this language. Automatic is "
                               "the flag of the country in the language tag."))
        self.flag.activated.connect(self._flag_picked)
        self.flag_label, self.flags, self.own_picture = QLabel(_("Flag")), None, False
        self._icons = UnicodeCache()
        self._list_flags([])
        top.addSpacing(12)
        top.addWidget(self.flag_label)
        top.addWidget(self.flag)
        top.addStretch(1)
        main.addLayout(top)
        self.meaning = WrapLabel("")
        main.addWidget(self.meaning)
        self.always = QCheckBox(_("Always type this language from the keyboard"))
        self.always.setToolTip(_("Also when a keyboard layout is installed for it on this computer"))
        self.always.clicked.connect(self._set_always)
        options = QHBoxLayout()
        options.addWidget(self.override)
        options.addSpacing(24)
        options.addWidget(self.always)
        options.addStretch(1)
        main.addLayout(options)

        self.board = UserLangBoard([canonical_name(k) for row in BOARD for k in row], self.preview)
        self.board.picked.connect(self._pick_key)
        self.board.place_wanted.connect(self.place_wanted)
        self.board.mode_changed.connect(self._show_picture)
        top.addWidget(self.board.mode_buttons)

        main.addWidget(self.board, 1)
        self.body = self._build_key_card()
        below = QHBoxLayout()
        below.addWidget(self.body, 6)
        main.addLayout(below)

        self.layout_card = UserLayoutCard(run_async, self._layout_busy, on_layout_changed) \
            if offered() else None
        if self.layout_card:
            below.addWidget(self.layout_card, 1)
        self.note = WrapLabel("")
        muted(self.note)
        main.addWidget(self.note)
        self._on_layout_changed = on_layout_changed
        self.typing = {}
        self.status = WrapLabel("")
        self.status.setTextFormat(Qt.PlainText)      # it shows names from imported files
        main.addWidget(self.status)
        main.addLayout(self._build_buttons())
        self._show_draft()
        self._enable()

    # -- building ----------------------------------------------------------------

    def _build_key_card(self):
        frame, layout = card()
        self.key_title = QLabel("")
        self.key_title.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.key_title)
        grid = QGridLayout()
        for col, text in enumerate((_("Level"), _("Legend"), _("Types"))):
            head = QLabel(text)
            muted(head)
            grid.addWidget(head, 0, col)
        self.rows = {}
        for r, (level, text) in enumerate(LEVELS.items(), 1):
            row = OutputRow(level, self._row_edited)
            self.rows[level] = row
            grid.addWidget(QLabel(_(text)), r, 0)
            grid.addWidget(row.legend, r, 1)
            grid.addWidget(row.kind, r, 2)
            grid.addWidget(row.detail, r, 3)
        grid.setColumnStretch(3, 1)
        self.picture = QLabel()              # the selected key, large
        self.picture.setFixedSize(PICTURE)
        self.picture.setScaledContents(True)
        row = QHBoxLayout()
        row.addLayout(grid, 1)
        row.addSpacing(12)
        self.picture_place = WhenItFits(self.picture)
        row.addWidget(self.picture_place)
        layout.addLayout(row)
        layout.addStretch(1)
        return frame

    def _build_buttons(self):
        row = QHBoxLayout()
        self.type_button = QPushButton(_("Type what the keys show"))
        self.type_button.setToolTip(_("Every legend without an output of its own types itself"))
        self.type_button.clicked.connect(self._type_legends)
        self.import_button = QPushButton(_("Import a CLDR keyboard…"))
        self.import_button.setToolTip(_("Reads a keyboard layout file (.xml) of the Unicode CLDR "
                                        "project into this window. You save it afterwards."))
        self.import_button.clicked.connect(self._import)
        self.clear_button = set_button_icon(QPushButton(_("Empty this custom language…")), "delete")
        self.clear_button.clicked.connect(self._clear)
        self.save_button = set_button_icon(QPushButton(_("Save to the keyboard")), "save")
        self.save_button.clicked.connect(self._save)
        row.addWidget(self.type_button)
        row.addWidget(self.import_button)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        row.addWidget(self.save_button)
        return row

    # -- reading and writing the keyboard ------------------------------------------

    def load(self, status=""):
        """Read the user languages off the GUI thread; called after show(). Only the
        selected one with its keys: that takes about 3 s for each."""
        slot = self.slot
        self._set_busy(_("Reading the custom languages…"))
        if self.board.layer is None:
            self.run_async(self._read_layer, lambda ok, layer: self.board.set_layer(layer)
                           if ok else log.info("User languages: no keymap: %s", layer))
        self.run_async(lambda: self.core.user_languages_get(with_keys=True, keys_of=[slot]),
                       lambda ok, found: self._loaded(ok, found, status))

    def refresh(self):
        """Read again when the tray opens the tab a second time: another keyboard can be
        connected by now. Unsaved edits stay."""
        if not self.busy and not self.changed():
            self.board.set_layer(None)       # it can have another keymap too
            self.load()

    def set_layer(self, layer):
        """The default layer as the key layout tab has it now."""
        if layer != self.board.layer:
            self.board.set_layer(layer)

    def pick_keycodes(self, keycodes):
        """Select the first of these keys that has a language legend, if any."""
        for keycode in keycodes:
            name = self.board.names.get(tap_keycode(keycode))
            if name:
                self._pick_key(name)
                return

    def edit_legend(self):
        """Put the cursor in the legend of the selected key, after a read that still runs."""
        self._to_legend = not self.rows["normal"].legend.isEnabled()
        if not self._to_legend:
            self.rows["normal"].legend.setFocus()
            self.rows["normal"].legend.selectAll()

    def _read_layer(self):
        """The keycodes of the keyboard's default layer. Not on the GUI thread."""
        ok, keymap = self.core.keymap_buffer()
        if not ok:
            return ok, keymap
        ok, layer = self.core.keymap_default_layer()
        size = self.board.settings.MATRIX_ROWS * self.board.settings.MATRIX_COLUMNS
        if not ok or (layer + 1) * size > len(keymap):
            return False, f"default layer: {layer}"      # another one would name wrong keys
        return True, list(keymap[layer * size:(layer + 1) * size])

    def _shown(self):
        """The selected slot as last read, for the core to compare before it writes."""
        st = self.slots[self.slot]
        if not st.get("filled"):
            return None
        return {k: st[k] for k in ("tag", "override", "keys", "flag")
                if k != "flag" or st.get("flag")}

    def _loaded(self, ok, found, status):
        log.info("User languages read: ok=%s, filled: %s", ok,
                 [st.get("tag") for st in found.get("slots") or [] if st.get("filled")]
                 if ok and isinstance(found, dict) else found)
        self._set_busy(None)
        if not ok or not isinstance(found, dict):
            self.slots, status = [], _f("Cannot read the custom languages: {error}", error=found)
        elif not found.get("available"):
            self.slots = []
            status = _("This keyboard's firmware has no custom languages. "
                       "They need firmware protocol 48 or newer.")
        else:
            self.slots = found.get("slots") or []
            self.typing = found.get("typing") or {}
            self._list_flags(found.get("flags") or [], bool(found.get("own_picture")))
        self.status.setText(status)
        self.slot_box.clear()
        for i, st in enumerate(self.slots):
            self.slot_box.addItem(
                _f("{n}: {language}", n=i + 1, language=st.get("tag") or st.get("code"))
                if st.get("filled") else _f("{n}: (empty)", n=i + 1))
        slot = self.slot if self.slot < len(self.slots) else 0
        if self.slots and self.slots[slot].get("filled") and "keys" not in self.slots[slot]:
            self.slot = slot                 # another keyboard, with fewer user languages
            self.load(status)
            return
        self._open_slot(slot)
        if self._to_legend and self.slots:
            self.edit_legend()

    def _open_slot(self, slot):
        self.slot = slot
        self.slot_box.setCurrentIndex(slot if self.slots else -1)
        st = self.slots[slot] if self.slots else {}
        self.saved = Draft(st.get("tag") or "", bool(st.get("override")), st.get("keys"),
                           st.get("flag")) \
            if st.get("filled") else Draft()
        self.draft = copy.deepcopy(self.saved)
        self._show_draft()
        self.always.setChecked(bool(self.saved.tag) and self.saved.tag in self._always_tags())
        if self.layout_card:
            self.layout_card.set_language(
                self.saved.tag, st.get("keys") or {}, self.saved.override,
                [s["tag"] for s in self.slots if s.get("filled") and s.get("tag")])
        self._enable()

    def _save(self):
        log.info("Saving user language %d (%s), keys: %s", self.slot + 1, self.draft.tag,
                 self.draft.changed_keys(self.saved))
        error = (_("Give the language tag with a country, e.g. la-VA.") if not self.draft.tag
                 else self.draft.error() if self.draft.description()
                 else _("Give at least one key a legend first."))
        if error:
            wrong = next((k for k in self.board.names.values() if self.draft.key_error(k)), None)
            if wrong:
                self._pick_key(wrong)
            elif not self.draft.tag:
                self.tag.setFocus()
            self._save_failed(error)
            return
        if self.draft.tag != self.saved.tag and not self._tag_is_meant():
            self.tag.setFocus()
            return
        slot, tag, override = self.slot, self.draft.tag, self.draft.override
        flag = {"flag": self.draft.flag} if self.draft.flag else {}
        keys, shown = self.draft.description(), self._shown()
        self._set_busy(_("Writing to the keyboard…"))
        self.run_async(lambda: self.core.user_language_define(
            slot, tag, keys, override, expected=shown, **flag),
                       self._written)

    def _own_tag(self):
        """The tag for a made-up language in this slot."""
        for tag in (self.draft.tag, self.saved.tag):
            if language_tags.is_own(tag):
                return tag
        return language_tags.own_tag(s.get("tag") or "" for s in self.slots)

    def _tag_is_meant(self):
        """False when the tag stands for a language and a country that do not belong
        together, and the user did not mean it."""
        found = language_tags.meaning(self.draft.tag)
        if found and (found.in_use or language_tags.is_own(self.draft.tag)):
            return True
        return message_box.question(
            self, _("Custom languages"),
            self._meaning_text() + "\n\n"
            + _("The computer and the keyboard use this language. Save it?"),
            default=QMessageBox.No) == QMessageBox.Yes

    def _meaning_text(self):
        """What the tag in the field stands for, in words."""
        tag = self.draft.tag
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

    def _save_failed(self, error):
        """A window of its own: the status line alone was missed, and the language was not
        on the keyboard."""
        text = _f("Could not save the custom language: {error}", error=error)
        log.warning("User language %d (%s) not saved: %s", self.slot + 1, self.draft.tag, error)
        self.status.setText(text)
        message_box.warning(self, _("Custom languages"), text)

    def _written(self, ok, result):
        log.info("User language write: ok=%s, %s", ok, result)
        self._set_busy(None)
        self._on_changed()
        if not ok:
            self._save_failed(result)
            return
        text = _("Saved.")
        missing = (result or {}).get("missing") if isinstance(result, dict) else None
        if missing:
            text = _f("Saved. The keyboard has no glyph for: {characters}",
                      characters=" ".join(missing))
        self.load(text)

    def _clear(self):
        if message_box.question(
                self, _("Custom languages"),
                _f("Empty custom language {n}? Its legends are deleted from the keyboard.",
                   n=self.slot + 1), default=QMessageBox.No) != QMessageBox.Yes:
            return
        slot, shown = self.slot, self._shown()
        self._set_busy(_("Writing to the keyboard…"))
        self.run_async(lambda: self.core.user_language_clear(slot, expected=shown),
                       self._cleared)

    def _cleared(self, ok, result):
        self._set_busy(None)
        self._on_changed()
        if ok:
            self.load(_("Emptied."))
        else:
            self.status.setText(_f("Could not empty the custom language: {error}", error=result))

    def _note(self):
        """Who types the outputs of this language, and what is missing for it."""
        text = [_("A key without a normal legend shows the US English one.")]
        if not self.typing.get("supported"):
            text.append(_("What a key types is stored on this computer. A keyboard with "
                          "firmware protocol 52 or newer types it; with this one the keys type "
                          "it once the language is installed as a keyboard layout (Linux)."))
        else:
            text.append(_("The keyboard types what you set here while no keyboard layout is "
                          "installed for the language."))
            if not self.typing.get("unicode_ready"):
                text.append(_(NO_UNICODE.get(sys.platform, NO_UNICODE["linux"])))
        return " ".join(text)

    def _always_tags(self):
        return language_typing.tags(self.core.settings_get(language_typing.SETTING))

    def _set_always(self, on):
        tag = self.saved.tag
        found = self._always_tags() - {tag} | ({tag} if on else set())
        ok, msg = self.core.settings_set(language_typing.SETTING, ",".join(sorted(found)),
                                         source="user languages window")
        if not ok:
            self.status.setText(str(msg))
        self._on_layout_changed()

    # -- editing -------------------------------------------------------------------

    def _pick_slot(self, index):
        if index == self.slot:
            return
        if self.may_discard():
            self.status.setText("")
            st = self.slots[index]
            if st.get("filled") and "keys" not in st:
                self.slot = index
                self.draft = copy.deepcopy(self.saved)     # discarded
                self.load()
            else:
                self._open_slot(index)
        else:
            self.slot_box.setCurrentIndex(self.slot)

    def _pick_key(self, key):
        self.key = key
        self._show_key()
        self.status.setText(self.draft.key_error(key))

    def _tag_edited(self, *_args):
        self.draft.tag = self.tag.text().strip()
        self.draft.override = self.override.isChecked()
        if self.draft.override or self.sender() is self.override:
            self._draw_board()        # the legends stand where that built-in's do
            self._show_picture()
        self._enable()

    def _list_flags(self, flags, own_picture=False):
        """The choices the keyboard has; none hides the box (firmware before protocol 53)."""
        for w in (self.flag, self.flag_label):
            w.setVisible(bool(flags))
        if (flags, own_picture) == (self.flags, self.own_picture):
            return
        self.flags, self.own_picture = flags, own_picture
        self.flag.clear()
        self.flag.addItem(_("Automatic"), None)
        names = _country_names()
        entries = []
        for f in flags:
            country = f.get("country")
            text = f.get("name") or (f"{names[country]} ({country})" if country in names
                                     else str(country))
            # A flag with a name is a regional one: every bit of the mask on.
            entries.append((text, f["lang"], 0 if country else ALL_REGIONAL))
        for text, lang, mask in sorted(entries):
            self.flag.addItem(self._icons.get_icon_for_lang(lang, mask), text, lang)
        if own_picture:
            self.flag.insertItem(1, _("Choose a picture…"), CHOOSE_PICTURE)
        _shrinkable(self.flag, 14)

    def _show_flag(self):
        flag = self.draft.flag
        for i in reversed(range(self.flag.count())):   # the picture of another language
            if user_lang_picture.is_picture(self.flag.itemData(i)) and self.flag.itemData(i) != flag:
                self.flag.removeItem(i)
        if user_lang_picture.is_picture(flag):
            if self.flag.findData(flag) < 0:
                self.flag.insertItem(1, QIcon(_picture_pixmap(flag)), _("Own picture"), flag)
        elif flag and self.flag.findData(flag) < 0:      # set by polyctl
            self.flag.addItem(self._icons.get_icon_for_lang(flag), flag, flag)
        self.flag.setCurrentIndex(self.flag.findData(flag) if flag else 0)

    def _flag_picked(self, *_args):
        if self.flag.currentData() == CHOOSE_PICTURE:
            self.draft.flag = self._ask_picture() or self.draft.flag
            self._show_flag()
        else:
            self.draft.flag = self.flag.currentData()
        self._enable()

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
        box.set_picture(_picture_pixmap(flag, 4))
        return box.exec_() in (QMessageBox.Yes, QDialog.Accepted)

    def _row_edited(self, level, legend, output):
        self.draft.set_legend(self.key, level, legend)
        self.draft.set_output(self.key, level, output)
        self._show_key()
        self.status.setText(self.draft.key_error(self.key))
        self._enable()

    def _type_legends(self):
        n = self.draft.type_legends()
        self._show_key()
        self._enable()
        self.status.setText(_f("Legends that now type themselves: {n}", n=n))

    def _import(self):
        """Replace the draft with a CLDR Keyboard file. Nothing is written yet."""
        path, _filter = file_dialogs.get_open_file_name(
            self, _("Import a CLDR keyboard"), "", _("CLDR keyboard files (*.xml)"))
        if not path:
            return
        try:
            with open(path, "rb") as f:
                found = cldr_keyboard.read(f.read())
        except (OSError, UserLanguageError) as e:
            self.status.setText(_f("Could not import the file: {error}", error=e))
            return
        # Only changed keys are lost: the file replaces them. A tag typed first is no reason
        # to ask, because the import keeps it or asks for another one.
        if self.draft.changed_keys(self.saved) and not self._ask_unsaved(
                _("Import a CLDR keyboard"), _("The file replaces these changes. Import it?")):
            return
        tag, override = self.draft.tag, self.draft.override
        try:
            user_languages.check_tag(found.locale)
            tag, override = found.locale, False
        except UserLanguageError:         # most files name a language without a country
            if tag.split("-")[0].lower() != found.locale.split("-")[0].lower():
                tag, override = "", False    # the tag of another language: ask for one
        self.draft = Draft(tag, override, found.keys,
                           self.draft.flag if tag == self.draft.tag else None)
        self._show_draft()
        self._enable()
        self.status.setText(_f("Imported: {name}. Not saved yet.", name=found.name))
        notes = self._import_notes(found)
        if notes:                         # too many lines for the status text
            message_box.information(self, _("Import a CLDR keyboard"), "\n\n".join(notes))

    def _import_notes(self, found):
        """What the user has to add, and what the file has that the keyboard cannot do."""
        notes = []
        if not self.draft.tag:
            notes.append(_("Give the language tag with a country, e.g. la-VA."))
        if found.left_out:
            notes.append(_f("Keys left out because a custom language has no such level "
                            "(Shift+AltGr, for example): {n}", n=found.left_out))
        for text, names in (
                (N_("Keys without an output, because their rules do more than add an accent: {keys}"),
                 found.no_accent),
                (N_("Keys with more characters than one key can hold: {keys}"), found.too_long)):
            if names:
                notes.append(_f(text, keys=", ".join(names)))
        if found.rules:
            more = len(found.rules) - _RULES_SHOWN
            notes.append("\n".join([
                _("The keyboard cannot do these replacements of the file:"),
                *found.rules[:_RULES_SHOWN], *([f"… (+{more})"] if more > 0 else [])]))
        missing = user_languages.missing_glyphs(user_languages.characters(
            user_lang_outputs.split(found.keys)[0]))
        if missing:
            notes.append(_f("The keyboard has no glyph for: {characters}",
                            characters=" ".join(missing)))
        return notes

    # -- showing ---------------------------------------------------------------------

    def _show_draft(self):
        self.tag.setText(self.draft.tag)
        self.override.setChecked(self.draft.override)
        self._show_flag()
        self._draw_board()
        self._show_key()

    def _show_key(self):
        self.board.select(self.key)
        self.key_title.setText(_f("Key {key}", key=self.key.removeprefix("KC_")))
        for level, row in self.rows.items():
            row.load(self.draft.legend(self.key, level), self.draft.output(self.key, level))
        self._draw(self.key)
        self._show_picture()

    def _show_picture(self):
        pixmap = self.board.picture(self.key)
        self.picture_place.set_wanted(pixmap is not None)
        if pixmap is not None:
            self.picture.setPixmap(pixmap)

    def _draw_board(self):
        for name in self.board.names.values():
            self._draw(name)

    def _draw(self, name):
        legends = {}
        for level in VARIANT_NAMES:
            text, out = self.draft.legend(name, level), self.draft.output(name, level)
            if not text and _output_kind(out) == "dead":
                text = user_lang_outputs.DEAD_GLYPHS.get(out["dead"], "")
            legends[level] = text
        image = self.preview.render_user_key(
            name, legends, self.draft.tag if self.draft.override else "")
        self.board.show_key(name, image, legends["normal"] or name.removeprefix("KC_"))

    def changed(self):
        return bool(self.slots) and not self.draft.same_as(self.saved)

    def _set_busy(self, text):
        self.busy = text is not None
        if text:
            self.status.setText(text)
        self._enable()

    def _layout_busy(self, text):
        self.status.setText("")           # the layout card shows the result itself
        self._set_busy(text)

    def _enable(self):
        ready = bool(self.slots) and not self.busy
        for w in (self.slot_box, self.tag, self.override, self.flag, self.board, self.body, self.type_button,
                  self.import_button):
            w.setEnabled(ready)
        self.meaning.setText(self._meaning_text() if ready else "")
        self.save_button.setEnabled(ready and self.changed())
        self.clear_button.setEnabled(ready and bool(self.slots[self.slot].get("filled")))
        self.note.setText(self._note())
        self.always.setVisible(bool(self.typing.get("supported")))
        self.always.setEnabled(ready and bool(self.saved.tag))
        if self.layout_card:              # usable without a keyboard: a layout can be removed
            self.layout_card.update_enabled(not self.busy, self.changed())

    # -- unsaved changes ---------------------------------------------------------------

    def may_discard(self):
        return not self.changed() or self._ask_unsaved(
            _("Custom languages"), _("Discard the changes that are not saved?"))

    def _ask_unsaved(self, title, question):
        """Name what is not saved and ask the question: True for yes."""
        what = []
        if (self.draft.tag, self.draft.override) != (self.saved.tag, self.saved.override):
            what.append(_f("Language tag: {tag}", tag=self.draft.tag or "-"))
        if self.draft.flag != self.saved.flag:
            what.append(_f("Flag: {flag}", flag=self.flag.currentText()))
        keys = [k.removeprefix("KC_") for k in self.draft.changed_keys(self.saved)]
        if keys:
            what.append(_f("Keys: {keys}", keys=", ".join(keys)))
        return message_box.question(
            self, title,
            "\n".join([_("These changes are not on the keyboard yet:"), *what, "", question]),
            default=QMessageBox.No) == QMessageBox.Yes
