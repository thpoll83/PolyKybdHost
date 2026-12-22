"""The offer to turn on the system's keyboard layout for the keyboard's language.

It opens when the keyboard switches to a language that no active layout of this computer
types and the system has a layout for it (input/os_layouts.py). The window does not take
the focus: the user can be typing in another program, and a click is required anyway.
"""
import logging
import threading

from PyQt5.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt5.QtWidgets import QMessageBox

from polyhost.gui import message_box
from polyhost.gui.layout_dialog.language_picker import label
from polyhost.i18n import _, _f, translate_message
from polyhost.input.os_layouts import LayoutError

#: Comma-separated language codes ("deDE") the user does not want to be asked about.
SETTING = "os_layout_never_offer"
#: The window that had the focus gets it back in this time; the switch acts on it.
_FOCUS_BACK_MS = 400


def declined(core):
    return [c.strip() for c in (core.settings_get(SETTING) or "").split(",") if c.strip()]


class OsLayoutOffer(QObject):
    """One offer window at a time. `switch(code)` selects the layout of a language.

    The setting is read and written through the core: in client mode the daemon has the
    live copy, and the Settings dialog changes that one."""

    _done = pyqtSignal(str, object)

    def __init__(self, helper, core, switch, parent=None):
        super().__init__(parent)
        self._helper, self._core, self._switch = helper, core, switch
        self._log = logging.getLogger("PolyHost")
        self._not_now = set()
        # Each system keeps one list that is read, extended and written back.
        self._one_at_a_time = threading.Lock()
        self.box = self.failure = None
        self._done.connect(self._finished)

    def offer(self, code):
        """Ask about the language `code` ("deDE"), unless there is nothing to turn on or
        the user answered already."""
        layout = self._helper.os_layout(code[:2], code[2:])
        self.close()                     # the question about the language before this one
        if not layout or code in self._not_now or code in declined(self._core) \
                or not self._helper.can_turn_on():
            return
        title = self._helper.layout_title(layout)
        box = message_box.MessageBox(
            QMessageBox.Question, _("Keyboard layout"),
            _f("The keyboard shows {language}, but no active keyboard layout of this "
               "computer types it.", language=label(f"{code[:2]}-{code[2:]}")),
            QMessageBox.NoButton,
            informative=_f("The system has a layout for it: {layout}. Turn it on? It is added "
                           "to your keyboard layouts, and you can remove it in the settings "
                           "of the system.", layout=title))
        on = box.add_button(_("Turn on"), QMessageBox.AcceptRole, "accept")
        later = box.add_button(_("Not now"), QMessageBox.RejectRole, "cancel")
        never = box.add_button(_("Don't ask again"), QMessageBox.DestructiveRole, "close")
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        box.setAttribute(Qt.WA_ShowWithoutActivating, True)
        box.setAttribute(Qt.WA_DeleteOnClose, True)
        box.on, box.later, box.never = on, later, never
        box.finished.connect(lambda _r: self._answered(box, code, layout))
        self.box = box
        box.show()

    def close(self):
        """Close the open question without an answer."""
        box, self.box = self.box, None
        if box is not None:
            box.close()

    def _answered(self, box, code, layout):
        if self.box is not box:
            return                       # close()
        self.box = None
        if box.clicked_button() is box.on:
            self._turn_on(code, layout)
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

    def _turn_on(self, code, layout):
        def work():
            try:
                with self._one_at_a_time:
                    self._helper.turn_on_layout(layout)
                error = None
            except LayoutError as e:
                error = str(e)
            except Exception as e:  # noqa: BLE001 - the user must see that it failed
                self._log.exception("Turning on layout %s", layout)
                error = f"{type(e).__name__}: {e}"
            self._done.emit(code, error)

        self._log.info("Turning on the layout %s for %s (the user's click)", layout, code)
        if self._helper.TURN_ON_IN_THREAD:
            threading.Thread(target=work, name="turn-on-layout", daemon=True).start()
        else:
            work()

    def _finished(self, code, error):
        if error is None:
            QTimer.singleShot(_FOCUS_BACK_MS, lambda: self._switch(code))
            return
        # The next switch to this language asks again: the user can have made room for it.
        self._warn(_f("The layout could not be turned on: {error}",
                      error=translate_message(error)))

    def _warn(self, text):
        # Not modal: a modal window would run the tray's queued events inside this one.
        self.failure = message_box.MessageBox(QMessageBox.Warning, _("Keyboard layout"), text)
        self.failure.show()
