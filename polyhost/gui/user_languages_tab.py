"""The "Custom languages" tab of gui/keyboard_editor.py: define a keycap language by hand.

One user language at a time: the keyboard with its legends (gui/user_lang_board.py), the
selected key (gui/user_lang_key_card.py), and two windows: the settings of the language
(gui/user_lang_settings.py) and its layout on this computer (gui/user_layout_dialog.py). The
language being edited is a Draft (gui/user_lang_draft.py). The keys are drawn with the
keyboard's own rules (KeycapPreview.render_user_key). Every core call goes through
``run_async(fn, done)`` (``host._core_click``), so it works in client mode without blocking
the GUI thread.
"""
import copy
import logging
import sys

from PyQt5.QtCore import QSize, pyqtSignal
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QMessageBox, QPushButton,
                             QVBoxLayout, QWidget)

from polyhost.core import language_typing
from polyhost.gui import file_dialogs, message_box
from polyhost.gui.layout_dialog.keycap_preview import KeycapPreview
from polyhost.gui.state_box import StateBox
from polyhost.gui.ui_kit import CARD_STYLE, CHOICE_STYLE, set_button_icon
from polyhost.gui.user_lang_board import UserLangBoard, tap_keycode
from polyhost.gui.user_lang_draft import Draft, output_kind
from polyhost.gui.user_lang_key_card import KeyCard
from polyhost.gui.user_lang_settings import (DIRECTIONS, LanguageSettings, flag_icon, flag_name,
                                             language_label, tag_is_meant)
from polyhost.gui.user_layout_dialog import UserLayoutDialog, offered, types_something
from polyhost.i18n import N_, _, _f
from polyhost.services import (cldr_keyboard, language_tags, user_lang_outputs, user_languages)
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


def canonical_name(name):
    """The name user_languages.decode() gives this key."""
    return user_languages.key_names()[user_languages.key_index(name)]


#: Rules that the note after an import names; a file can have hundreds.
_RULES_SHOWN = 10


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
        self.slot, self.settings = 0, None    # settings: the open LanguageSettings
        self.always = False                   # does the saved one always use Unicode input
        self._always_next = None              # the same for a new tag, until that is saved
        self._meant = ""                      # the last tag the user confirmed
        self.key = canonical_name("KC_Q")
        self.setStyleSheet(CARD_STYLE + CHOICE_STYLE)
        main = QVBoxLayout(self)

        self.language_box = QComboBox()
        self.language_box.setIconSize(QSize(24, 18))
        self.language_box.setMinimumWidth(300)
        self.language_box.activated.connect(self._pick_language)
        self.settings_button = set_button_icon(QPushButton(_("Language settings…")), "edit")
        self.settings_button.clicked.connect(lambda: self.open_settings())
        self._icons, self.flags, self.own_picture = UnicodeCache(), [], False
        self.choose_direction = False         # the keyboard takes one (protocol 56)
        self.board = UserLangBoard([canonical_name(k) for row in BOARD for k in row], self.preview)
        self.board.picked.connect(self._key_clicked)
        self.board.place_wanted.connect(self.place_wanted)
        self.board.mode_changed.connect(self._show_picture)
        top = QHBoxLayout()
        top.addWidget(self.language_box)
        top.addWidget(self.settings_button)
        top.addStretch(1)
        top.addWidget(self.board.mode_buttons)
        main.addLayout(top)
        main.addWidget(self.board, 1)
        self.card = KeyCard()
        self.card.legend_edited.connect(self._legend_edited)
        self.card.output_edited.connect(self._output_edited)
        main.addWidget(self.card)

        self._on_layout_changed = on_layout_changed
        self.typing, self._busy_text = {}, ""
        self._message, self._message_kind = "", ""   # the result of the last action
        self.status = StateBox()
        self.type_button = QPushButton(_("Type what the keys show"))
        self.type_button.setToolTip(_("Every legend without an output of its own types itself"))
        self.type_button.clicked.connect(self._type_legends)
        self.save_button = set_button_icon(QPushButton(_("Save to the keyboard")), "save")
        self.save_button.clicked.connect(lambda: self._save())
        self.layouts = UserLayoutDialog(run_async, self._set_busy, on_layout_changed, self) \
            if offered() else None
        self.layout_button = set_button_icon(QPushButton(), "install")
        self.layout_button.clicked.connect(self._open_layouts)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        for b in (self.type_button, self.layout_button, self.save_button):
            bottom.addWidget(b)
        main.addLayout(bottom)
        if self.layouts:
            self.layouts.state_read.connect(self._enable)
        self._show_draft()
        self._enable()

    # -- reading and writing the keyboard ------------------------------------------

    def load(self, message="", then=lambda: None, kind=""):
        """Read the user languages off the GUI thread; called after show(). Only the
        selected one with its keys: that takes about 3 s for each. `then` runs after a read
        that worked."""
        slot = self.slot
        self._set_busy(_("Reading the custom languages…"))
        if self.board.layer is None:
            self.run_async(self._read_layer, lambda ok, layer: self.board.set_layer(layer)
                           if ok else log.info("User languages: no keymap: %s", layer))
        self.run_async(lambda: self.core.user_languages_get(with_keys=True, keys_of=[slot]),
                       lambda ok, found: self._loaded(ok, found, message, then, kind))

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
        self._to_legend = not self.card.isEnabled()
        if not self._to_legend:
            self.card.edit_legend("normal")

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
        return {k: st[k] for k in ("tag", "override", "keys", "flag", "direction")
                if k not in ("flag", "direction") or st.get(k)}

    def _loaded(self, ok, found, message, then, kind):
        log.info("User languages read: ok=%s, filled: %s", ok,
                 [st.get("tag") for st in found.get("slots") or [] if st.get("filled")]
                 if ok and isinstance(found, dict) else found)
        if not ok or not isinstance(found, dict):
            self.slots, kind = [], "error"
            message = _f("Cannot read the custom languages: {error}", error=found)
        elif not found.get("available"):
            self.slots, kind = [], "warning"
            message = _("This keyboard's firmware has no custom languages. "
                        "They need firmware protocol 48 or newer.")
        else:
            self.slots = found.get("slots") or []
            self.typing = found.get("typing") or {}
            self.flags = found.get("flags") or []
            self.own_picture = bool(found.get("own_picture"))
            self.choose_direction = bool(found.get("choose_direction"))
        self._message, self._message_kind = message, kind
        self._set_busy(None)
        # The selected one, else the first one on the keyboard, else a new one.
        filled = [i for i, st in enumerate(self.slots) if st.get("filled")]
        slot = self.slot if self.slot in filled else (filled or [0])[0]
        if filled and "keys" not in self.slots[slot]:
            self.slot = slot
            self.load(message, then, kind)
            return
        self._open_slot(slot)
        if self.slots:
            if self._to_legend:
                self.edit_legend()
            then()

    def _open_slot(self, slot):
        self.slot = slot
        st = self.slots[slot] if self.slots else {}
        self.saved = Draft(st.get("tag") or "", bool(st.get("override")), st.get("keys"),
                           st.get("flag"), st.get("direction")) \
            if st.get("filled") else Draft()
        self.draft = copy.deepcopy(self.saved)
        self.always = bool(self.saved.tag) and self.saved.tag in self._always_tags()
        self._always_next = None
        self._list_languages()
        self._show_draft()
        if self.layouts:
            self.layouts.set_language(
                self.saved.tag, st.get("keys") or {}, self.saved.override,
                [s["tag"] for s in self.slots if s.get("filled") and s.get("tag")])
        self._enable()

    def _list_languages(self):
        """The languages on the keyboard and, while a slot is empty, an entry for a new one."""
        self.language_box.clear()
        filled = [i for i, st in enumerate(self.slots) if st.get("filled")]
        for i in filled:
            st = self.slots[i]
            tag, flag = (self.draft.tag, self.draft.flag) if i == self.slot \
                else (st.get("tag"), st.get("flag"))
            self.language_box.addItem(flag_icon(self._icons, tag or "", flag, self.flags),
                                      language_label(tag) if tag else str(st.get("code")), i)
        if len(filled) < len(self.slots):
            new = self.slot if self.slot not in filled else next(
                i for i in range(len(self.slots)) if i not in filled)
            tag = self.draft.tag if new == self.slot else ""
            self.language_box.addItem(flag_icon(self._icons, tag, self.draft.flag, self.flags)
                                      if tag else QIcon(),
                                      language_label(tag) if tag else _("New custom language…"),
                                      new)
        self.language_box.setCurrentIndex(self.language_box.findData(self.slot))

    def _save(self, then=lambda: None):
        log.info("Saving user language %d (%s), keys: %s", self.slot + 1, self.draft.tag,
                 self.draft.changed_keys(self.saved))
        if not self.draft.description():
            self._save_failed(_("Give at least one key a legend first."))
            return
        if not self.draft.tag:
            self.open_settings(lambda: self._save(then))
            return
        error = self.draft.error()
        if error:
            wrong = next((k for k in self.board.names.values() if self.draft.key_error(k)), None)
            if wrong:
                self._pick_key(wrong)
            self._save_failed(error)
            return
        slot, tag, override = self.slot, self.draft.tag, self.draft.override
        # The language settings ask about a tag that is typed there, but a file has one too.
        if tag not in (self.saved.tag, self._meant):
            if not tag_is_meant(self, tag):
                self.open_settings(lambda: self._save(then))
                return
            self._meant = tag
        choices = {k: v for k, v in (("flag", self.draft.flag),
                                     ("direction", self.draft.direction)) if v}
        keys, shown = self.draft.description(), self._shown()
        self._set_busy(_("Writing to the keyboard…"))
        self.run_async(lambda: self.core.user_language_define(
            slot, tag, keys, override, expected=shown, **choices),
                       lambda ok, result: self._written(ok, result, lambda: self._read_back(
                           slot, tag, then)))

    def _read_back(self, slot, tag, then):
        """Go on with `then` when the keyboard still has the language that was written:
        another program can change it, and another keyboard can be connected."""
        if (self.slot, self.saved.tag) == (slot, tag):
            then()
        else:
            self._say(_f("The keyboard no longer has {language}.", language=language_label(tag)),
                      "warning")

    def _own_tag(self):
        """The tag for a made-up language in this slot."""
        for tag in (self.draft.tag, self.saved.tag):
            if language_tags.is_own(tag):
                return tag
        return language_tags.own_tag(s.get("tag") or "" for s in self.slots)

    def _save_failed(self, error):
        """A window of its own: the status line alone was missed, and the language was not
        on the keyboard."""
        text = _f("Could not save the custom language: {error}", error=error)
        log.warning("User language %d (%s) not saved: %s", self.slot + 1, self.draft.tag, error)
        self._say(text, "error")
        message_box.warning(self, _("Custom languages"), text)

    def _written(self, ok, result, then):
        log.info("User language write: ok=%s, %s", ok, result)
        self._set_busy(None)
        self._on_changed()
        if not ok:
            self._save_failed(result)
            return
        error = "" if self._always_next is None else \
            self._store_always(self.draft.tag, self._always_next)
        missing = (result or {}).get("missing") if isinstance(result, dict) else None
        if missing and not error:
            self.load(_f("The keyboard has no glyph for: {characters}",
                         characters=" ".join(missing)), then, "warning")
        else:
            self.load(error, then, "error" if error else "")

    def _clear(self):
        if message_box.question(
                self, _("Custom languages"),
                _f("Empty this custom language? The keyboard then no longer has {language}.",
                   language=language_label(self.saved.tag)),
                default=QMessageBox.No) != QMessageBox.Yes:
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
            self._say(_f("Could not empty the custom language: {error}", error=result), "error")

    def _always_tags(self):
        return language_typing.tags(self.core.settings_get(language_typing.SETTING))

    def _store_always(self, tag, on):
        """Store the choice "Always use Unicode input" for `tag`; the error, "" for none."""
        found = self._always_tags() - {tag} | ({tag} if on else set())
        ok, msg = self.core.settings_set(language_typing.SETTING, ",".join(sorted(found)),
                                         source="user languages window")
        self._on_layout_changed()
        return "" if ok else str(msg)

    # -- editing -------------------------------------------------------------------

    def _pick_language(self, index):
        slot, before = self.language_box.itemData(index), self.slot
        if slot == before:
            if not self.slots[slot].get("filled"):
                self.open_settings()
            return
        if not self.may_discard():
            self.language_box.setCurrentIndex(self.language_box.findData(before))
            return
        self._message = ""
        st = self.slots[slot]
        if not st.get("filled"):
            self._open_slot(slot)
            # A new one starts with the question which language it is.
            self.open_settings(cancelled=lambda: self._open_slot(before))
        elif "keys" in st:
            self._open_slot(slot)
        else:
            self.slot = slot
            self.draft = copy.deepcopy(self.saved)     # discarded
            self.load()

    def open_settings(self, then=lambda: None, cancelled=lambda: None):
        """Which language this is, its flag, and how it is used."""
        always = self.always if self._always_next is None else self._always_next
        dialog = LanguageSettings(
            self.draft, self._own_tag(), self._icons, self.flags, self.own_picture,
            always=always if self.saved.tag and self.typing.get("supported") else None,
            stored=bool(self.slots[self.slot].get("filled")),
            meant=(self.saved.tag, self._meant), parent=self,
            choose_direction=self.choose_direction)

        def done(result):
            dialog.deleteLater()
            self.settings = None
            if result == QDialog.Rejected:
                cancelled()
            elif result == LanguageSettings.EMPTY:
                self._clear()
            else:
                if result == QDialog.Accepted:       # it asked about an unusual tag
                    self._meant = dialog.tag_value()
                self._settings_edited(dialog)
                self._import() if result == LanguageSettings.IMPORT else then()
        dialog.finished.connect(done)
        self.settings = dialog
        dialog.open()

    def _settings_edited(self, dialog):
        self.draft.tag, self.draft.flag = dialog.tag_value(), dialog.flag_value
        self.draft.direction = dialog.direction.currentData()
        self.draft.override = dialog.override.isChecked()
        self._list_languages()
        self._show_draft()                # the legends stand where those of a replaced one do
        self._say()
        always, self._always_next = dialog.always_value(), None
        if always is None:
            return
        if self.draft.tag != self.saved.tag:     # stored with the new tag, by _written()
            self._always_next = always
        elif always != self.always:
            error = self._store_always(self.saved.tag, always)
            self.always = self.always if error else always
            self._say(error, "error" if error else "")

    def _open_layouts(self):
        """The layout is made from the language on the keyboard."""
        if not self.changed():
            self.layouts.open()
        elif message_box.question(
                self, _("Custom languages"),
                _("The layout gets what is saved on the keyboard. Save your changes first?"),
                default=QMessageBox.Yes) == QMessageBox.Yes:
            self._save(self.layouts.open)

    def _pick_key(self, key):
        self.key = key
        self._show_key()

    def _key_clicked(self, key):
        self._pick_key(key)
        self.card.edit_legend()

    def _legend_edited(self, level, text):
        self.draft.set_legend(self.key, level, text)
        self._show_key()
        self._say()

    def _output_edited(self, level, output):
        self.draft.set_output(self.key, level, output)
        self._show_key()
        self._say()

    def _type_legends(self):
        """Languages from before a new legend typed itself."""
        for key, level in self.draft.without_output():
            self.draft.set_output(key, level, "legend")
        self._show_key()
        self._say()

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
            self._say(_f("Could not import the file: {error}", error=e), "error")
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
        same = tag == self.draft.tag      # its own choices stay
        self.draft = Draft(tag, override, found.keys, self.draft.flag if same else None,
                           self.draft.direction if same else None)
        self._list_languages()
        self._show_draft()
        self._say(_f("Imported: {name}.", name=found.name))
        notes = self._import_notes(found)
        if notes:                         # too many lines for the status text
            message_box.information(self, _("Import a CLDR keyboard"), "\n\n".join(notes))

    def _import_notes(self, found):
        """What the user has to add, and what the file has that the keyboard cannot do."""
        notes = []
        if not self.draft.tag:
            notes.append(_("The file does not say which country the language is for. Choose it in "
                           "the language settings."))
        if found.left_out:
            notes.append(_f("Keys left out because a custom language has no such level "
                            "(Shift+Caps Lock, for example): {n}", n=found.left_out))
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
        self._draw_board()
        self._show_key()

    def _show_key(self):
        self.board.select(self.key)
        self.card.load(self.draft, self.key)
        if self._rtl != self.draft.right_to_left():
            self._draw_board()               # its brackets are drawn the other way round
        self._draw(self.key)
        self._show_picture()

    def _show_picture(self):
        self.card.show_picture(self.board.picture(self.key))

    def _draw_board(self):
        self._rtl = self.draft.right_to_left()
        for name in self.board.names.values():
            self._draw(name)

    def _draw(self, name):
        legends = {}
        for level in VARIANT_NAMES:
            text, out = self.draft.legend(name, level), self.draft.output(name, level)
            if not text and output_kind(out) == "dead":
                text = user_lang_outputs.DEAD_GLYPHS.get(out["dead"], "")
            legends[level] = text
        image = self.preview.render_user_key(
            name, legends, self.draft.tag if self.draft.override else "", self._rtl)
        self.board.show_key(name, image, legends["normal"] or name.removeprefix("KC_"))

    def changed(self):
        return bool(self.slots) and not self.draft.same_as(self.saved)

    def _set_busy(self, text):
        self.busy, self._busy_text = text is not None, text or ""
        self._enable()

    def _say(self, message="", kind=""):
        """Show the result of the last action until the next edit: above the state when it
        is a `kind` "warning" or "error", else as a part of it."""
        self._message, self._message_kind = message, kind
        self._enable()

    def _enable(self):
        ready = bool(self.slots) and not self.busy
        for w in (self.language_box, self.settings_button, self.board, self.card,
                  self.type_button):
            w.setEnabled(ready)
        self.save_button.setEnabled(ready and self.changed())
        self.type_button.setVisible(ready and not types_something(self.saved.keys)
                                    and bool(self.draft.without_output()))
        self.layout_button.setVisible(self.layouts is not None)
        if self.layouts:              # usable without a keyboard: a layout can be removed
            self.layout_button.setEnabled(not self.busy)
            self.layouts.update_enabled(not self.busy, self.changed())
            state = self.layouts.state
            self.layout_button.setText(
                _("Install on this computer…") if state is None or not state.installed
                else _("Layout on this computer…") if state.current else _("Update the layout…"))
        self._show_state()

    def _show_state(self):
        if self.busy:
            self.status.set_state("busy", self._busy_text)
            return
        kind, title, detail = self._state()
        if self._message_kind:
            # The end of a sentence, where the title of the state has none.
            detail = " ".join(filter(None, (title and title + ".", detail)))
            kind, title = self._message_kind, self._message
        else:
            detail = " ".join(filter(None, (self._message, detail)))
        self.status.set_state(kind, title, detail)

    def _state(self):
        """(kind, title, detail) for the StateBox: is the language saved, and how the
        computer gets what it types."""
        if not self.slots:
            return "info", "", ""
        if self.changed():
            return "warning", _("Not saved yet"), \
                _("The keyboard uses your changes after you save them.")
        if not self.saved.tag:
            return "info", _("New custom language"), \
                _("Click a key, then type what it shows. A key without a normal legend shows "
                  "the US English one.")
        kind, text, unicode_input = "ok", [], False
        state = self.layouts.state if self.layouts else None
        if not types_something(self.saved.keys):
            text.append(_("The keyboard layout of the computer decides what the keys type."))
        elif self.typing.get("supported") and self.always:
            unicode_input = True
            text.append(_("The language always uses Unicode input."))
        elif state and state.installed:
            if state.current:
                text.append(_("The language uses the layout installed on this computer."))
            elif not state.error:
                kind = "warning"
                text.append(_("The language has changed since the installation. "
                              "Update the layout."))
            if state.login:
                kind = "warning"
                text.append(_("Log out and in once to use the layout."))
        elif not self.typing.get("supported"):
            kind = "warning"
            text.append(_("What a key types is stored on this computer. A keyboard with "
                          "firmware protocol 52 or newer types it; with this one the keys type "
                          "it once the language is installed as a keyboard layout (Linux)."))
        else:
            unicode_input = True
            text.append(_("The language uses Unicode input, because this computer has no layout "
                          "for it."))
        if unicode_input and not self.typing.get("unicode_ready"):
            kind = "warning"
            text.append(_(NO_UNICODE.get(sys.platform, NO_UNICODE["linux"])))
        return kind, _("Saved on the keyboard"), " ".join(text)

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
            what.append(_f("Flag: {flag}", flag=flag_name(self.draft.flag, self.flags)))
        if self.draft.direction != self.saved.direction:
            what.append(_f("Writing direction: {direction}",
                           direction=_(DIRECTIONS[self.draft.direction])))
        keys = [k.removeprefix("KC_") for k in self.draft.changed_keys(self.saved)]
        if keys:
            what.append(_f("Keys: {keys}", keys=", ".join(keys)))
        return message_box.question(
            self, title,
            "\n".join([_("These changes are not on the keyboard yet:"), *what, "", question]),
            default=QMessageBox.No) == QMessageBox.Yes
