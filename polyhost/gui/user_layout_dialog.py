"""The "Keyboard layout of this computer" window of the Custom languages tab (Linux, macOS,
Windows): install what a user language types as a keyboard layout, update it, remove it.

⚠️ These buttons are the only place that installs a layout. No MCP tool does it
(input/layout_installer.py). The files are on the computer the window runs on, so this works
the same in client mode; the slow calls still go through ``run_async``.
"""
import sys
from typing import NamedTuple

from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                             QPushButton, QVBoxLayout, QWidget)

from polyhost.gui import message_box
from polyhost.gui.ui_kit import WrapLabel, set_button_icon
from polyhost.gui.user_lang_key_card import LEVELS
from polyhost.i18n import N_, _, _f, translate_message
from polyhost.input import layout_installer
from polyhost.input.layout_installer import installer
from polyhost.services import mac_layout, win_layout, xkb_layout
from polyhost.services.user_languages import UserLanguageError

REASONS = {
    xkb_layout.SEVERAL_CHARACTERS: N_("Linux types one character per key, not several: {keys}"),
    xkb_layout.NO_DEAD_KEY: N_("Linux has no dead key for this accent: {keys}"),
    xkb_layout.NOTHING_THERE: N_("The other key types nothing: {keys}"),
    xkb_layout.SAME_KEY: N_("Linux cannot tell this key from the one next to it: {keys}"),
    mac_layout.SAME_KEY: N_("macOS cannot tell this key from the one next to it: {keys}"),
    win_layout.SAME_KEY: N_("Windows cannot tell this key from the one next to it: {keys}"),
    win_layout.TOO_LONG: N_("Too many characters for one key on Windows: {keys}"),
    win_layout.NO_CAPS: N_("Windows cannot type this with Caps Lock: {keys}"),
}


class State(NamedTuple):
    """The layout of one language tag on this computer."""
    tag: str = ""
    installed: bool = False
    current: bool = False         # the installed layout is what the language types now
    login: bool = False           # installed, but the desktop loads it after a login
    skipped: tuple = ()           # Layout.skipped
    others: tuple = ()            # the tags of the other installed layouts
    title: str = ""               # the user's own name of the installed layout
    error: str = ""               # why there is no layout for this language


def offered():
    """True where a layout can be installed from this window."""
    return installer() is not None


def read_state(tag, keys, override):
    """The State of a language as the keyboard and this computer have it."""
    system = installer()
    others = tuple(t for t in system.installed_tags()
                   if not tag or system.layout_name(t) != system.layout_name(tag))
    if not tag:
        return State(others=others)
    text = system.installed(tag)
    state = State(tag, text is not None, others=others,
                  login=text is not None and system.needs_login(tag),
                  title=system.installed_title(tag) if text is not None and system.NAMES else "")
    if not types_something(keys):
        return state
    try:
        layout = system.generate(tag, keys, override, **_named(state.title))
    except (system.ERROR, UserLanguageError) as e:
        return state._replace(error=str(e))
    return state._replace(current=text == layout.text, skipped=tuple(layout.skipped))


def _named(title):
    """The argument of generate() for the user's own name, none on a system without."""
    return {"title": title} if installer().NAMES else {}


def types_something(keys):
    return any(isinstance(k, dict) and k.get("output") for k in (keys or {}).values())


def skipped_text(skipped):
    """What the layout cannot type, one line for each reason."""
    lines = {}
    for key, level, reason in skipped:
        lines.setdefault(reason, []).append(f"{key.removeprefix('KC_')} ({_(LEVELS[level])})")
    return "\n".join(_f(REASONS[r], keys=", ".join(names)) for r, names in lines.items())


def _call(fn):
    """(True, the result) or (False, the error text), for run_async."""
    try:
        return True, fn()
    except (installer().ERROR, UserLanguageError, OSError) as e:
        return False, str(e)


class UserLayoutDialog(QDialog):
    """Lives as long as the tab, which reads `state` for its own text and button."""
    state_read = pyqtSignal()

    def __init__(self, run_async, set_busy, on_changed=lambda: None, parent=None):
        """`set_busy(text or None)` locks the window during a change. `on_changed` runs
        after one: the computer can have to switch to the layout, or away from it."""
        super().__init__(parent)
        # macOS allows the calls on the main thread only. They are fast there.
        self.run_async = run_async if installer() is None or installer().IN_THREAD \
            else lambda fn, done: done(*fn())
        self._set_busy, self._on_changed = set_busy, on_changed
        self.language = ("", {}, False)        # tag, keys, override, as saved
        self.known = ()                        # the tags on the connected keyboard
        self.state, self._message = None, ""
        self._asked = 0
        self.setWindowTitle(_("Keyboard layout of this computer"))
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        self.text = WrapLabel("")
        layout.addWidget(self.text)
        self.names = QWidget()
        row = QHBoxLayout(self.names)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(_("Name in the list of layouts")))
        self.name = QLineEdit()
        self.name.setToolTip(_("The name of the layout in the list of keyboard layouts of this "
                               "computer. Leave it empty to use the name shown in grey."))
        self.name.textEdited.connect(self._name_edited)
        self._name_of = None                     # the tag whose name is in the box
        row.addWidget(self.name, 1)
        layout.addWidget(self.names)

        self.others = QWidget()
        row = QHBoxLayout(self.others)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(_("Other installed layouts:")))
        self.other_box = QComboBox()
        row.addWidget(self.other_box)
        self.other_button = set_button_icon(QPushButton(_("Remove")), "delete")
        self.other_button.clicked.connect(lambda: self._remove(self.other_box.currentText()))
        row.addWidget(self.other_button)
        row.addStretch(1)
        layout.addWidget(self.others)

        self.install_button = set_button_icon(QPushButton(_("Install")), "install")
        self.install_button.clicked.connect(self._install)
        self.remove_button = set_button_icon(QPushButton(_("Remove the layout")), "delete")
        self.remove_button.clicked.connect(lambda: self._remove(self.language[0]))
        close = set_button_icon(QPushButton(_("Close")), "close")
        close.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(self.remove_button)
        row.addStretch(1)
        row.addWidget(self.install_button)
        row.addWidget(close)
        layout.addStretch(1)
        layout.addLayout(row)
        for b in (self.install_button, self.remove_button, self.other_button, close):
            b.setAutoDefault(False)
        self.remove_button.hide()
        self.others.hide()
        self._show(enabled=False, unsaved=False)
        self.resize(560, 0)

    # -- state ---------------------------------------------------------------------

    def set_language(self, tag, keys, override, known):
        """The saved language of the selected slot (tag "" for an empty one)."""
        self.language, self.known = (tag, keys, override), tuple(known)
        self._message = ""
        self._read()

    def _read(self):
        self.state = None
        if installer() is None:
            return self._show(*self._shown)
        self._asked += 1
        asked, language = self._asked, self.language

        def done(ok, state):
            if asked == self._asked:           # else another slot is shown by now
                self.state = state if ok else State(language[0], error=str(state))
                if self.state.tag != self._name_of:    # else it is what the user typed
                    self._name_of = self.state.tag if ok else None
                    self.name.setText(self.state.title)
                    self.name.setPlaceholderText(
                        xkb_layout.description(self.state.tag) if self.state.tag else "")
                self._show(*self._shown)
                self.state_read.emit()
        self._show(*self._shown)
        self.run_async(lambda: _call(lambda: read_state(*language)), done)

    def _name_edited(self):
        self._name_of = self.language[0]         # also after a read that failed
        self._show(*self._shown)

    def update_enabled(self, enabled, unsaved):
        self._show(enabled, unsaved)

    def _show(self, enabled, unsaved):
        self._shown = (enabled, unsaved)
        # Being read, or Windows with the setting turned off since the window was opened:
        # keep the text, allow no click.
        if self.state is None or installer() is None:
            for w in (self.name, self.install_button, self.remove_button, self.other_button):
                w.setEnabled(False)
            return
        state = self.state
        refused = installer().unsupported()
        types = bool(state.tag) and types_something(self.language[1])
        self.install_button.setEnabled(enabled and types and not unsaved and not refused
                                       and not state.error)
        self.names.setVisible(installer().NAMES and types)
        self.name.setEnabled(enabled and types)
        renamed = state.installed and installer().NAMES \
            and xkb_layout.clean_title(self.name.text()) != state.title
        self.install_button.setText(
            _("Install") if not state.installed
            else _("Install again") if state.current and not renamed else _("Update the layout"))
        self.remove_button.setVisible(state.installed)
        self.remove_button.setEnabled(enabled)
        known = {installer().layout_name(t) for t in self.known}
        others = [t for t in state.others if installer().layout_name(t) not in known]
        if [self.other_box.itemText(i) for i in range(self.other_box.count())] != others:
            self.other_box.clear()
            self.other_box.addItems(others)
        self.others.setVisible(bool(others))
        self.other_button.setEnabled(enabled)
        self.text.setText("\n".join(filter(None, (
            self._message, self._describe(state, types, unsaved, refused, renamed)))))

    @staticmethod
    def _describe(state, types, unsaved, refused, renamed=False):
        if refused and "x11" not in refused.lower():
            return translate_message(refused)
        if refused:
            return _("Linux loads such a layout only in a Wayland session. This is an X11 session.")
        if not state.tag:
            return _("Save a custom language first. It can then be installed as a keyboard layout.")
        lines = []
        if state.error:
            lines.append(_f("There is no layout for this language: {error}", error=state.error))
        elif not types:
            lines.append(_("No key types anything of its own yet. Choose what the keys type, "
                           "then save."))
        elif not state.installed:
            lines.append(_("Not installed. After the installation the keys type what you chose, "
                           "in every application."))
            if sys.platform == "win32":
                lines.append(_("Windows asks for the permission to run PowerShell."))
        elif not state.current:
            lines.append(_("The language has changed since the installation. Update the layout."))
        elif renamed:
            lines.append(_("The name has changed since the installation. Update the layout."))
        else:
            lines.append(_("Installed."))
        if state.installed and state.login:
            lines.append(_("Log out and in once to use the layout."))
        if state.skipped:
            lines.append(skipped_text(state.skipped))
        if unsaved and types:
            lines.append(_("Save your changes before you install the layout."))
        return "\n".join(lines)

    # -- changes -------------------------------------------------------------------

    def _install(self):
        language, title = self.language, self.name.text()
        self._change(_("Installing the keyboard layout…"),
                     lambda: installer().install(installer().generate(*language, **_named(title))),
                     N_("Could not install the keyboard layout: {error}"))

    def _remove(self, tag):
        if installer() is None:
            return self._show(*self._shown)

        if tag and (installer().desktop() is not None or self._taken_out(tag)):
            self._change(_("Removing the keyboard layout…"), lambda: installer().remove(tag),
                         N_("Could not remove the keyboard layout: {error}"))

    def _taken_out(self, tag):
        """The user's word that a desktop we cannot change no longer uses the layout."""
        return message_box.question(
            self, _("Remove the layout"),
            _f("Have you taken the layout {name} out of the keyboard settings of your desktop? "
               "A layout that is removed while it is still in use there can stop the desktop "
               "from loading any layout.", name=installer().layout_name(tag)),
            default=QMessageBox.No) == QMessageBox.Yes

    def _change(self, busy, fn, failed):
        if installer() is None:
            return self._show(*self._shown)

        def done(ok, result):
            self.state = None                  # no button of the old state comes back
            self._set_busy(None)
            # A text after a success is a step the user has to do by hand.
            text = translate_message(result)
            self._message = _f("One step is left: {step}", step=text) if ok and result \
                else "" if ok else _f(failed, error=text)
            self._read()
            self._on_changed()
        self._set_busy(busy)
        self.text.setText(busy)
        self.run_async(lambda: _call(fn) if layout_installer.still_allowed()
                       else (False, layout_installer.OFF), done)
