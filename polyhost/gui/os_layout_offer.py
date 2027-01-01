"""The offer to make this computer type the keyboard's language.

It opens when the keyboard switches to a language that no active layout of this computer
types, or only a related one that lacks letters (Russian for Bashkir). The choices: turn on
the system's layout, when it has one (input/os_layouts.py), else install a layout made of the
keycap legends (services/builtin_layout.py), or let the keyboard type the characters itself
(core/language_typing.py), or keep the related layout. The window takes the keyboard. The
user can be typing in another program when it opens, so _Question drops what they type.

⚠️ Only a mouse click on the install button installs a layout. No key and no MCP tool does it.
"""
import logging
import sys
import threading
import time

from PyQt5 import sip
from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication, QDialogButtonBox, QMessageBox, QPushButton

from polyhost.gui import message_box, ui_kit
from polyhost.core import language_typing
from polyhost.gui.dialog_util import bring_to_front
from polyhost.gui.layout_dialog.language_picker import label
from polyhost.i18n import _, _f, translate_message
from polyhost.input.os_layouts import LayoutError

#: Comma-separated language codes ("deDE") the user does not want to be asked about.
SETTING = "os_layout_never_offer"
#: The window that had the focus gets it back in this time; the switch acts on it.
_FOCUS_BACK_MS = 400
#: How often to look whether the window that blocks the question is closed.
_BLOCKED_MS = 500
#: Keys do nothing for this time after the window opened, or after a letter.
_KEYS_AFTER_MS = 500
_SYSTEM = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")


_now = time.monotonic


def declined(core):
    return [c.strip() for c in (core.settings_get(SETTING) or "").split(",") if c.strip()]


def _take_keyboard(box):
    bring_to_front(box)
    if sys.platform == "win32" and QApplication.platformName() == "windows":
        from polyhost.services.agents.raiser import _win32_force_foreground
        _win32_force_foreground(int(box.winId()), press_alt=False)


def _wait_for_focus_back(foreground, own):
    """Windows has one keyboard layout per window, and a switch acts on the one with the focus.
    That must not be the closed window `own`, nor none (0). `foreground()` reads it."""
    end = time.monotonic() + _FOCUS_BACK_MS / 1000
    while foreground() in (None, 0, own) and time.monotonic() < end:
        time.sleep(0.01)


def _delete_by_qt(box):
    """Qt deletes `box` in the event loop after it closed, Python's garbage collector never.
    Qt sends the closed window one more event when the next window opens. The app's event
    filter (gui/app_events.py) runs Python code for it, and the collector can start there: a
    window that it deletes is freed memory for Qt (crashes in CI on Linux and macOS).

    ⚠️ The owner is `box`, not None: with None the collector still clears the Python half of
    the window, and Qt then calls a slot that is gone."""
    box.setAttribute(Qt.WA_DeleteOnClose, True)
    sip.transferto(box, box)


class _Button(QPushButton):
    def keyPressEvent(self, event):  # noqa: N802 - Qt name
        if not self.window().drops(event):
            super().keyPressEvent(event)


class _Question(message_box.MessageBox):
    """Drops the keys that are meant for the program the user was typing in: all of them for
    _KEYS_AFTER_MS, and a key that was held down when the window opened. A letter, digit or
    sign has no use in this window, so it means that the user is still typing."""

    on = None                            # the install button: no key presses it

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._quiet_since = _now()

    def add_button(self, text, role, kind=None):
        btn = _Button(text)
        self.button_box.addButton(btn, QDialogButtonBox.ButtonRole(int(role)))
        return ui_kit.set_button_icon(btn, kind) if kind else btn

    def _quiet(self):
        return (_now() - self._quiet_since) * 1000 < _KEYS_AFTER_MS

    def drops(self, event):
        text = event.text()
        if text.isprintable() and text.strip():
            self._quiet_since = _now()
            if isinstance(self.focusWidget(), _Button):
                self.focusWidget().setDown(False)    # a held Space would click on its release
            return True
        return event.isAutoRepeat() or self._quiet()

    def keyPressEvent(self, event):  # noqa: N802 - Qt name
        # Qt makes the first accept button the default one when no other is.
        install = event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.on and self.on.isDefault()
        if not install and not self.drops(event):
            super().keyPressEvent(event)

    def focusNextPrevChild(self, forward):  # noqa: N802 - Qt name
        return not self._quiet() and super().focusNextPrevChild(forward)


class OsLayoutOffer(QObject):
    """One offer window at a time. `switch(code)` selects the layout of a language.

    The setting is read and written through the core: in client mode the daemon has the
    live copy, and the Settings dialog changes that one."""

    _done = pyqtSignal(str, object, str)     # language, error or None, the step that is left

    def __init__(self, helper, core, switch, parent=None):
        super().__init__(parent)
        self._helper, self._core, self._switch = helper, core, switch
        self._log = logging.getLogger("PolyHost")
        self._not_now = set()
        self._waiting = None             # the arguments of offer() until no window blocks it
        self._retry = QTimer(self, singleShot=True, interval=_BLOCKED_MS)
        self._retry.timeout.connect(self._ask_again)
        # Each system keeps one list that is read, extended and written back.
        self._one_at_a_time = threading.Lock()
        self.box = self.failure = None
        self._done.connect(self._finished)

    def offer(self, code, from_keyboard=False, related=None):
        """Ask about the language `code` ("deDE"), unless there is nothing to offer or the
        user answered already. `from_keyboard`: the keyboard can type it on this computer.
        `related`: (layout, letters it cannot type) when a layout of another language is
        active for it (InputHelper.related_layout())."""
        layout = self._helper.full_layout(code[:2], code[2:]) if self._helper.can_turn_on() else None
        install = not layout and self._helper.can_install(code[:2], code[2:])
        self.close()                     # the question about the language before this one
        if layout and self._helper.layout_active(layout):
            return                       # only the switch failed: the layout is there
        if not (layout or install or from_keyboard) or code in self._not_now or code in declined(self._core):
            return
        if QApplication.activeModalWidget() is not None:
            # The Settings window blocks every other window: nobody could click this one.
            self._waiting = (code, from_keyboard, related)
            self._retry.start()
            return
        text = []
        if related:
            active = self._helper.layout_title(related[0])
            text.append(_f("{layout} cannot type these letters: {letters}",
                           layout=active, letters=" ".join(related[1])))
        if layout:
            text.append(_f("The system has a layout for it: {layout}. Install it? It is added "
                           "to your keyboard layouts, and you can remove it in the settings "
                           "of the system.", layout=self._helper.layout_title(layout)))
        if install:
            text.append(_("The system has no layout for it. PolyHost can install one that types "
                          "what the keycaps show. You can remove it in the Custom languages "
                          "window."))
        if from_keyboard:
            text.append(_("The keyboard can type the characters itself, as Unicode. That "
                          "installs nothing, but some programs do not accept it. You can "
                          "change it later in Settings > Keyboard. The computer then uses its "
                          "US English layout, if it has one."))
            if code[:2] == "ja":
                text.append(_("The keyboard types Japanese as hiragana. Turn on kanji in "
                              "Settings > Keyboard."))
            if code[:2] == "zh":
                text.append(_("For Chinese, PolyHost turns the letters you type into characters "
                              "and shows them on the keys 1 to 0. It downloads a font and word "
                              "lists for that (up to 9 MB from pypi.org and github.com)."))
        language = label(f"{code[:2]}-{code[2:]}")
        box = _Question(
            QMessageBox.Question, _("Keyboard layout"),
            _f("The keyboard shows {language}, but this computer uses the layout {layout} "
               "for it.", language=language, layout=active) if related else
            _f("The keyboard shows {language}, but no active keyboard layout of this "
               "computer types it.", language=language),
            QMessageBox.NoButton,
            informative="\n\n".join(text))
        on = box.add_button(_f("Install {system} layout", system=_SYSTEM), QMessageBox.AcceptRole,
                            "install") if layout \
            else box.add_button(_("Install PolyKybd layout"), QMessageBox.AcceptRole, "install") if install \
            else None
        keyboard = box.add_button(_("Use Unicode input"), QMessageBox.AcceptRole, "accept") \
            if from_keyboard else None
        # Closing the window without a button is "Not now".
        later = None if related else box.add_button(_("Not now"), QMessageBox.RejectRole, "cancel")
        never = box.add_button(_f("Keep {layout}", layout=active) if related
                               else _("Don't ask again"), QMessageBox.DestructiveRole, "close")
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        _delete_by_qt(box)
        box.on, box.keyboard, box.later, box.never = on, keyboard, later, never
        box.finished.connect(lambda _r: self._answered(box, code, layout))
        self.box = box
        if on is not None:
            on.setAutoDefault(False)
            on.setFocusPolicy(Qt.NoFocus)
        choice = keyboard or later
        box.set_default(choice)
        box.show()
        if choice is None:
            on.setDefault(False)
            box.setFocus()
        _take_keyboard(box)

    def close(self):
        """Close the open question without an answer."""
        self._waiting = None
        self._retry.stop()
        box, self.box = self.box, None
        if box is not None:
            active, own = box.isActiveWindow(), int(box.winId())
            box.close()
            if active and sys.platform == "win32":
                import ctypes
                user32 = ctypes.windll.user32
                user32.GetForegroundWindow.restype = ctypes.c_void_p
                _wait_for_focus_back(user32.GetForegroundWindow, own)

    def _ask_again(self):
        if self._waiting is not None:
            self.offer(*self._waiting)

    def _answered(self, box, code, layout):
        if self.box is not box:
            return                       # close()
        self.box = None
        clicked = box.clicked_button()
        if clicked is not None and clicked is box.on:
            self._turn_on(code, layout)
        elif clicked is not None and clicked is box.keyboard:
            self._type_from_keyboard(code)
        elif box.clicked_button() is box.never:
            ok, msg = self._core.settings_set(SETTING, ",".join([*declined(self._core), code]),
                                              source="keyboard layout offer")
            if not ok:
                self._not_now.add(code)
                self._log.warning("Keyboard layout offer: %s", msg)
                self._warn(_("The settings are applied, but they could not be saved to "
                             "the settings file. Another program may be holding it open. "
                             "Change a setting again later to retry, or see the log."))
        else:
            self._not_now.add(code)

    def _type_from_keyboard(self, code):
        found = language_typing.tags(self._core.settings_get(language_typing.SETTING))
        found.add(f"{code[:2]}-{code[2:]}")
        ok, msg = self._core.settings_set(language_typing.SETTING, ",".join(sorted(found)),
                                          source="keyboard layout offer")
        if not ok:
            self._log.warning("Keyboard layout offer: %s", msg)
            self._warn(_("The settings are applied, but they could not be saved to "
                         "the settings file. Another program may be holding it open. "
                         "Change a setting again later to retry, or see the log."))
        self._finished(code, None)

    def _turn_on(self, code, layout):
        """Turn on `layout`, or install the generated one when it is None."""
        def work():
            left = ""
            try:
                with self._one_at_a_time:
                    if layout:
                        self._helper.turn_on_layout(layout)
                    else:
                        left = self._helper.install_layout(code[:2], code[2:])
                error = None
            except LayoutError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 - the user must see that it failed
                self._log.exception("Turning on layout %s for %s", layout, code)
                error = f"{type(e).__name__}: {e}"
            self._done.emit(code, error, left)

        self._log.info("Turning on the layout %s for %s (the user's click)",
                       layout or "PolyHost makes", code)
        if self._helper.TURN_ON_IN_THREAD:
            threading.Thread(target=work, name="turn-on-layout", daemon=True).start()
        else:
            work()

    def _finished(self, code, error, left=""):
        if left:
            self._not_now.add(code)      # installed: the same question again would not help
            self._tell(QMessageBox.Information,
                       _f("One step is left: {step}", step=translate_message(left)))
            return
        if error is None:
            QTimer.singleShot(_FOCUS_BACK_MS, lambda: self._switch(code))
            return
        # The next switch to this language asks again: the user can have made room for it.
        self._warn(_f("The layout could not be installed: {error}",
                      error=translate_message(error)))

    def _warn(self, text):
        self._tell(QMessageBox.Warning, text)

    def _tell(self, icon, text):
        # Not modal: a modal window would run the tray's queued events inside this one.
        self.failure = message_box.MessageBox(icon, _("Keyboard layout"), text)
        _delete_by_qt(self.failure)
        self.failure.show()
