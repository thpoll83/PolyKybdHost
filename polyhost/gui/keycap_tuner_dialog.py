"""Developer > Keycap tuner: one dialog for both sources of the tuner.

* Local copy: built by tools/gen_keycap_tuner.py from a qmk_firmware checkout
  into the host's cache folder, then opened offline. "Rebuild" runs the
  generator in the background; "Open" opens the last build.
* Remote: an https link typed in the address field, saved in the settings.

The paths and the command are in the Qt-free polyhost/services/keycap_tuner.py.
The tray keeps one instance of this dialog, so a build goes on when it is closed.
"""
import logging
import os

from PyQt5.QtCore import QDateTime, QProcess, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                             QLabel, QLineEdit, QPushButton, QVBoxLayout)

from polyhost.gui.ui_kit import (CARD_STYLE, StatusLabel, WrapLabel, card, muted, px,
                                 set_button_icon, style_button_box)
from polyhost.i18n import _, _f
from polyhost.services import keycap_tuner

QMK_KEY = "dev_tuner_qmk_path"
REMOTE_KEY = "dev_tuner_remote_url"


def _bold(text):
    label = QLabel(text)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class KeycapTunerDialog(QDialog):
    """``settings`` is the tray's PolySettings: the qmk path and the remote link
    are read from it and written back when they are used."""

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.log = logging.getLogger("PolyHost")
        self._settings = settings
        self._proc = None
        self.setWindowTitle(_("Keycap tuner"))
        self.setMinimumWidth(px(620))
        self.setStyleSheet(CARD_STYLE)
        layout = QVBoxLayout(self)

        layout.addWidget(WrapLabel(_(
            "Shows the keycap legends of every layout as the firmware draws them, "
            "in your web browser.")))

        # Local copy
        local, lay = card(self)
        lay.addWidget(_bold(_("Local copy (works offline)")))
        self.local_status = muted(WrapLabel(""))
        lay.addWidget(self.local_status)
        row = QHBoxLayout()
        row.addWidget(QLabel(_("qmk_firmware folder:")))
        self.qmk_edit = QLineEdit(self)
        # The value each field last took from or gave to the settings, so a
        # reopened dialog picks up a change made in Settings (reload_from_settings).
        self._loaded = {QMK_KEY: self._initial_qmk(), REMOTE_KEY: self._setting(REMOTE_KEY)}
        self.qmk_edit.setText(self._loaded[QMK_KEY])
        self.qmk_edit.setCursorPosition(0)
        self.qmk_edit.setMinimumWidth(px(300))
        self.qmk_edit.textChanged.connect(self._update)
        row.addWidget(self.qmk_edit, 1)
        browse = set_button_icon(QPushButton(_("Browse…"), self), "folder")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        lay.addLayout(row)
        self.build_status = StatusLabel("", self)
        lay.addWidget(self.build_status)
        row = QHBoxLayout()
        row.addStretch(1)
        self.rebuild_btn = set_button_icon(QPushButton(_("Rebuild"), self), "reload")
        self.rebuild_btn.clicked.connect(self.rebuild)
        row.addWidget(self.rebuild_btn)
        self.open_local_btn = set_button_icon(QPushButton(_("Open"), self), "open")
        self.open_local_btn.clicked.connect(self.open_local)
        row.addWidget(self.open_local_btn)
        lay.addLayout(row)
        layout.addWidget(local)

        # Remote
        remote, lay = card(self)
        lay.addWidget(_bold(_("Remote")))
        row = QHBoxLayout()
        self.url_edit = QLineEdit(self)
        self.url_edit.setPlaceholderText("https://…")  # i18n: skip (a URL format, not prose)
        self.url_edit.setText(self._loaded[REMOTE_KEY])
        self.url_edit.textChanged.connect(self._update)
        self.url_edit.returnPressed.connect(self.open_remote)
        row.addWidget(self.url_edit, 1)
        self.open_remote_btn = set_button_icon(QPushButton(_("Open"), self), "open")
        self.open_remote_btn.clicked.connect(self.open_remote)
        row.addWidget(self.open_remote_btn)
        lay.addLayout(row)
        layout.addWidget(remote)

        close = style_button_box(QDialogButtonBox(QDialogButtonBox.Close, self))
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        # No default button: Return in the address field opens the link and must
        # not also press Browse (Qt's automatic default) or Close.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
            button.setDefault(False)
        self._update()

    # -- state -----------------------------------------------------------
    def _setting(self, key):
        value = self._settings.get(key) if self._settings is not None else ""
        return value if isinstance(value, str) else ""

    def _initial_qmk(self):
        qmk = self._setting(QMK_KEY)
        if keycap_tuner.is_qmk_checkout(qmk):
            return qmk
        return keycap_tuner.guess_qmk_checkout() or qmk

    def reload_from_settings(self):
        """Before the tray shows the kept dialog again: take a value changed in
        Settings, unless the field holds an edit of its own."""
        for key, edit in ((QMK_KEY, self.qmk_edit), (REMOTE_KEY, self.url_edit)):
            value = self._setting(key)
            if key == QMK_KEY and not value:
                continue  # an empty setting means "guess"; keep the field
            if edit.text() == self._loaded[key] and value != self._loaded[key]:
                self._loaded[key] = value
                edit.setText(value)

    def _qmk(self):
        return self.qmk_edit.text().strip()

    def _update(self):
        path = keycap_tuner.cache_path()
        if os.path.isfile(path):
            when = QDateTime.fromSecsSinceEpoch(int(os.path.getmtime(path)))
            self.local_status.setText(_f("Built {when}.", when=when.toString("yyyy-MM-dd HH:mm")))
            self.local_status.setToolTip(path)
        else:
            self.local_status.setText(_("Not built yet. Rebuild writes it."))
            self.local_status.setToolTip("")
        building = self._proc is not None
        self.rebuild_btn.setEnabled(not building and keycap_tuner.generator_script() is not None
                                    and keycap_tuner.is_qmk_checkout(self._qmk()))
        self.open_local_btn.setEnabled(os.path.isfile(path))
        self.open_remote_btn.setEnabled(keycap_tuner.is_remote_url(self.url_edit.text()))
        if not building:
            if keycap_tuner.generator_script() is None:
                self._set_status(_("This installation has no tools/gen_keycap_tuner.py."), False)
            elif self._qmk() and not keycap_tuner.is_qmk_checkout(self._qmk()):
                self._set_status(_("This folder has no keyboards/polykybd/lang folder."), False)
            elif self.build_status.property("transient") is not True:
                self.build_status.setText("")

    def _set_status(self, text, transient=True):
        self.build_status.setProperty("transient", transient)
        self.build_status.setText(text)

    def _save(self, key, value):
        if self._settings is None or self._settings.get(key) == value:
            return
        current = self._settings.get_all()
        current[key] = value
        self._loaded[key] = value
        if not self._settings.set_all(current, source="Keycap tuner"):
            self.log.warning("Keycap tuner: could not save %s", key)

    # -- actions ---------------------------------------------------------
    def _browse(self):
        start = self._qmk() or os.path.expanduser("~")
        path = QFileDialog.getExistingDirectory(self, _("Choose the qmk_firmware checkout"), start)
        if path:
            self.qmk_edit.setText(path)

    def _open_url(self, url):
        if not QDesktopServices.openUrl(url):
            self._set_status(_f("Could not open {path}.", path=url.toString()))

    def open_local(self):
        path = keycap_tuner.cache_path()
        if os.path.isfile(path):
            self._open_url(QUrl.fromLocalFile(path))

    def open_remote(self):
        url = self.url_edit.text().strip()
        if not keycap_tuner.is_remote_url(url):
            return
        self._save(REMOTE_KEY, url)
        self._open_url(QUrl(url))

    def rebuild(self):
        """Run the generator in the background. It reads every layout and font,
        so it takes a while; the dialog may be closed meanwhile."""
        qmk = self._qmk()
        if self._proc is not None or keycap_tuner.generator_script() is None \
                or not keycap_tuner.is_qmk_checkout(qmk):
            return
        self._save(QMK_KEY, qmk)
        out = keycap_tuner.cache_path()
        os.makedirs(os.path.dirname(out), exist_ok=True)
        argv = keycap_tuner.generate_command(qmk, out)
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.finished.connect(lambda code, _status: self._built(proc, code, out))
        # A program that does not start emits errorOccurred, never finished.
        proc.errorOccurred.connect(lambda err: self._start_failed(proc, err))
        self._proc = proc
        self._set_status(_("Building…"))
        self._update()
        self.log.info("Keycap tuner: %s", " ".join(argv))
        proc.start(argv[0], argv[1:])

    def _start_failed(self, proc, err):
        if err != QProcess.FailedToStart or self._proc is not proc:
            return
        self._proc = None
        self.log.warning("Keycap tuner: the generator did not start: %s", proc.errorString())
        self._set_status(_f("Building the tuner failed:\n{output}", output=proc.errorString()))
        self._update()

    def _built(self, proc, code, out):
        output = bytes(proc.readAll()).decode("utf-8", "replace")
        self._proc = None
        if code == 0 and os.path.isfile(out):
            self.log.info("Keycap tuner written to %s", out)
            self._set_status(_("Done."))
        else:
            self.log.warning("Keycap tuner build failed (%s): %s", code, output[-2000:])
            self._set_status(_f("Building the tuner failed:\n{output}", output=output[-800:]))
        self._update()
