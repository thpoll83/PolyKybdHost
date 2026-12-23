"""The "Remove keyboard layouts" window: the layouts PolyHost installed on this computer and, on
Windows, the active layouts of the system. The user ticks some and removes them in one step.

⚠️ This window and the User languages window are the only places that remove a layout. No MCP
tool and no control-socket method does it (input/layout_installer.py).
"""
import logging
import threading

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                             QScrollArea, QVBoxLayout, QWidget)

from polyhost.gui import message_box
from polyhost.gui.layout_dialog.language_picker import label
from polyhost.gui.ui_kit import CARD_STYLE, WrapLabel, card, muted, set_button_icon
from polyhost.i18n import _, _f, translate_message
from polyhost.input import layout_installer
from polyhost.input.layout_installer import installer
from polyhost.input.os_layouts import LayoutError
from polyhost.services.user_languages import UserLanguageError

log = logging.getLogger("PolyHost")


def offered(helper):
    """Is there anything this window can remove on this system?"""
    return installer() is not None or helper.LISTS_LAYOUTS


class InstalledLayoutsDialog(QDialog):
    _done = pyqtSignal(object)

    def __init__(self, helper, parent=None, on_changed=lambda: None):
        super().__init__(parent)
        self.helper, self._on_changed = helper, on_changed
        self.ours, self.system = {}, {}            # {tag: QCheckBox}, {SystemLayout.id: QCheckBox}
        self.busy = False
        self._done.connect(lambda fn: fn())
        self.setWindowTitle(_("Remove keyboard layouts"))
        self.setStyleSheet(CARD_STYLE)
        main = QVBoxLayout(self)
        intro = WrapLabel(_("Select the keyboard layouts to remove from this computer."))
        main.addWidget(intro)
        self.list = QScrollArea()
        self.list.setWidgetResizable(True)
        self.list.setFrameShape(QScrollArea.NoFrame)
        main.addWidget(self.list, 1)
        self.status = WrapLabel("")
        self.status.setTextFormat(Qt.PlainText)
        main.addWidget(self.status)
        row = QHBoxLayout()
        self.remove_button = set_button_icon(QPushButton(_("Remove")), "delete")
        self.remove_button.clicked.connect(self.remove)
        close = set_button_icon(QPushButton(_("Close")), "close")
        close.clicked.connect(self.close)
        row.addStretch(1)
        row.addWidget(self.remove_button)
        row.addWidget(close)
        for b in (self.remove_button, close):
            b.setAutoDefault(False)
        main.addLayout(row)
        self._show([], [])
        self.resize(560, 480)

    # -- the calls to the system ---------------------------------------------------

    def _run(self, fn, done):
        """`fn` off the GUI thread where the system allows that, then done(result, error)."""
        def work():
            try:
                result, error = fn(), None
            except (LayoutError, UserLanguageError, OSError) as e:
                result, error = None, str(e)
            except Exception as e:  # noqa: BLE001 - the user must see that it failed
                system = installer()
                if system is None or not isinstance(e, system.ERROR):
                    log.exception("The keyboard layouts of this computer")
                result, error = None, str(e) or type(e).__name__
            self._done.emit(lambda: done(result, error))
        self.busy = True
        self._enable()
        in_thread = self.helper.TURN_ON_IN_THREAD and (installer() is None or installer().IN_THREAD)
        if in_thread:
            threading.Thread(target=work, name="keyboard-layouts", daemon=True).start()
        else:
            work()

    def load(self, message=""):
        def read():
            system = installer()
            ours = system.installed_tags() if system else []
            try:
                return ours, self.helper.system_layouts(), None
            except LayoutError as e:
                return ours, [], str(e)          # ours can still be removed

        def done(result, error):
            self.busy = False
            ours, system, failed = result or ([], [], None)
            self._show(ours, system)
            self.status.setText("\n".join(filter(None, (
                message, translate_message(error or failed or "")))))
        self.status.setText(message or _("Reading the keyboard layouts…"))
        self._run(read, done)

    # -- the list ------------------------------------------------------------------

    def _show(self, ours, system):
        self.ours, self.system = {}, {}
        body = QWidget()
        column = QVBoxLayout(body)
        column.setContentsMargins(0, 0, 0, 0)
        if ours or not self.helper.LISTS_LAYOUTS:
            frame, layout = card()
            layout.addWidget(self._title(_("Installed by PolyHost")))
            for tag in ours:
                self.ours[tag] = self._row(layout, label(tag))
            if not ours:
                layout.addWidget(muted(QLabel(_("None"))))
            column.addWidget(frame)
        gone = [e for e in system if e.gone]
        if gone:
            frame, layout = card()
            layout.addWidget(self._title(_("Removed, but still in the taskbar")))
            for entry in gone:
                self.system[entry.id] = self._row(layout, f"{entry.language} ({entry.title})")
            column.addWidget(frame)
        if len(system) > len(gone):
            frame, layout = card()
            layout.addWidget(self._title(_("Active layouts of the system")))
            for entry in system:
                if entry.gone:
                    continue
                box = self._row(layout, f"{entry.language}: {entry.title}")
                self.system[entry.id] = box
                if entry.needed:
                    box.setEnabled(False)
                    box.setToolTip(_("The display language of Windows must keep one keyboard layout"))
            hint = WrapLabel(_("You can add these again in the settings of the system."))
            layout.addWidget(muted(hint))
            column.addWidget(frame)
        column.addStretch(1)
        self.list.setWidget(body)
        self._enable()

    @staticmethod
    def _title(text):
        title = QLabel(text)
        title.setStyleSheet("font-weight: 600;")
        return title

    def _row(self, layout, text):
        box = QCheckBox(text.replace("&", "&&"))
        box.toggled.connect(self._enable)
        layout.addWidget(box)
        return box

    def _enable(self):
        self.list.setEnabled(not self.busy)
        self.remove_button.setEnabled(not self.busy and any(
            b.isChecked() for b in (*self.ours.values(), *self.system.values())))

    # -- removing ------------------------------------------------------------------

    def remove(self):
        ours = [tag for tag, b in self.ours.items() if b.isChecked()]
        system = [i for i, b in self.system.items() if b.isChecked()]
        if ours and (installer() is None or installer().desktop() is None
                     and not self._taken_out(ours)):
            return

        def change():
            if ours:                             # first: Windows can refuse these
                if not layout_installer.still_allowed():
                    raise LayoutError(layout_installer.OFF)
                layout_installer.remove_all(ours)
            if system:
                self.helper.turn_off_layouts(system)

        def done(_result, error):
            self.busy = False
            self.helper.list = None              # the next switch reads the layouts again
            self.load(_f("Could not remove the keyboard layout: {error}",
                         error=translate_message(error)) if error else _("Removed."))
            self._on_changed()
        self.status.setText(_("Removing the keyboard layout…"))
        self._run(change, done)

    def _taken_out(self, tags):
        """The user's word that a desktop we cannot change no longer uses the layouts."""
        return message_box.question(
            self, _("Remove the layout"),
            _f("Have you taken the layout {name} out of the keyboard settings of your desktop? "
               "A layout that is removed while it is still in use there can stop the desktop "
               "from loading any layout.",
               name=", ".join(installer().layout_name(t) for t in tags)),
            default=QMessageBox.No) == QMessageBox.Yes
