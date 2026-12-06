"""Recovery help for "the other keyboard half did not confirm".

Shown when a firmware update or a font-pack flash timed out with the USB half
still answering (``device/split_link.py``). An HID update cannot reach a half
that does not answer, so the only fix the host can offer is the manual one:
check the cable between the halves, and if a half stays dark, copy the firmware
``.uf2`` onto it in BOOTSEL mode. The dialog explains that and downloads the
``.uf2`` on request.

⚠️ Open it with ``show_split_link_help()``, never ``exec_()``. It is reached from
bridge-event handlers (``fw_flash_done``, ``fontpack_flash_done``), and a modal
opened there dispatches the other queued bridge events (CLAUDE.md, threading
model). One shared instance also means a second failure raises the open dialog
instead of stacking another.
"""

import html
import logging

from PyQt5.QtCore import Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from polyhost.gui.dialog_util import bring_to_front
from polyhost.gui.ui_kit import set_button_icon, px
from polyhost.i18n import _, _f, N_, isolate, translate_message
from polyhost.gui.log_bundle_dialog import reveal_in_file_manager
from polyhost.services.updater import FwUf2Downloader, refused_check

# The docs section with the BOOT-button procedure (polykybd-docs
# src/content/docs/setup/flashing.mdx, "Fallback: UF2 bootloader drive").
UF2_GUIDE_URL = "https://www.polykybd.org/setup/flashing/#fallback-uf2-bootloader-drive"

# Plain paragraphs, not <ol>/<ul>: QLabel's height-for-width undercounts nested
# lists, which clipped the steps mid-sentence in the first render.
_TEXT = N_(
    "<p>The half connected by USB answered, but the other half did not. Updates "
    "and font installs need both halves, so this one stopped.</p>"
    "<p><b>1.</b> Unplug the cable between the halves and plug it back in firmly at "
    "both ends. Then try the update again.</p>"
    "<p><b>2.</b> If the other half still shows no lights and blank keycaps, it is "
    "not running firmware. Unplug both halves. Hold the <b>BOOT</b> button on that "
    "half while you connect it to the computer by USB. A drive named "
    "<b>RPI-RP2</b> appears. Drag the .uf2 onto it; the drive disappears when the "
    "copy is done. Then reconnect both halves.</p>"
)

# Text column width. Each wrapped label gets this as a fixed width and its own
# heightForWidth() as its height: a top-level QLayout does not ask for
# height-for-width, so without this the first renders clipped the steps.
_TEXT_WIDTH = 580


def _fit(label: QLabel):
    label.setFixedWidth(px(_TEXT_WIDTH))
    label.setFixedHeight(label.heightForWidth(_TEXT_WIDTH))


class SplitLinkHelpDialog(QDialog):
    # (ok, error, uf2_path, release_page) — emitted from the download thread;
    # Qt queues it onto the GUI thread because this dialog lives there.
    _downloaded = pyqtSignal(bool, str, str, str)

    def __init__(self, detail: str = "", parent=None):
        super().__init__(parent)
        self.log = logging.getLogger("PolyHost")
        self._downloader = None
        self._uf2_path = ""
        self._release_page = ""
        # {release page: the checks its .uf2 failed (updater.CHECK_*)}. A
        # check is taken out when a download of the same release passes it.
        self._refused_pages = {}

        self.setWindowTitle(_("Other keyboard half not answering"))
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        body = QLabel(_(_TEXT))
        body.setWordWrap(True)
        body.setTextFormat(Qt.RichText)
        _fit(body)
        layout.addWidget(body)
        self._body = body
        self.set_detail(detail)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self._status)

        row = QHBoxLayout()
        self._download_btn = set_button_icon(QPushButton(_("Download .uf2")), "save")
        self._download_btn.clicked.connect(self._start_download)
        self._reveal_btn = set_button_icon(QPushButton(_("Show in folder")), "folder")
        self._reveal_btn.setVisible(False)
        self._reveal_btn.clicked.connect(lambda: reveal_in_file_manager(self._uf2_path, self.log))
        guide_btn = set_button_icon(QPushButton(_("Open guide")), "open")
        guide_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(UF2_GUIDE_URL)))
        close_btn = set_button_icon(QPushButton(_("Close")), "close")
        close_btn.clicked.connect(self.close)
        row.addWidget(self._download_btn)
        row.addWidget(self._reveal_btn)
        row.addWidget(guide_btn)
        row.addStretch()
        row.addWidget(close_btn)
        layout.addLayout(row)

        self._downloaded.connect(self._on_downloaded)

    def set_detail(self, detail: str):
        """The failure message that led here, as a tooltip: it is also in the
        log, and shown in full it repeated the steps."""
        self._body.setToolTip(translate_message(detail) or "")

    def _start_download(self):
        if self._downloader is not None and self._downloader.is_alive():
            return
        self._download_btn.setEnabled(False)
        self._set_status(_("Looking up the newest firmware release…"))
        self._downloader = FwUf2Downloader(
            on_finished=lambda *a: self._downloaded.emit(*a))
        self._downloader.start()

    def _set_status(self, text: str, rich: bool = False):
        self._status.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        self._status.setOpenExternalLinks(rich)
        self._status.setText(text)
        _fit(self._status)
        self.adjustSize()

    def _on_downloaded(self, ok: bool, error: str, path: str, page: str):
        self._download_btn.setEnabled(True)
        self._release_page = page
        if ok:
            # Only this release, and only the checks this download made: a
            # release without a readable digest is saved, but that does not
            # show that the checksum now matches.
            failed = self._refused_pages.get(page)
            if failed is not None:
                failed -= getattr(self._downloader, "checks_passed", frozenset())
                if not failed:
                    del self._refused_pages[page]
            self._uf2_path = path
            self._set_status(_f("Saved: {path}", path=path))
            self._reveal_btn.setVisible(True)
            self._download_btn.setText(_("Download again"))
            return
        # "Show in folder" opens the file of an earlier attempt. After a
        # failed attempt it would read as the result of this one.
        self._uf2_path = ""
        self._reveal_btn.setVisible(False)
        check = refused_check(error)
        if check is not None:
            # A wrong checksum or a wrong length. The release page serves the
            # same file, and a download in the browser gets neither check.
            # The message asks to try again; no link is offered.
            self._refused_pages.setdefault(page, set()).add(check)
        if self._link_is_withheld(page):
            # Also a later attempt that fails earlier (no connection): the
            # link would lead to the file that was refused.
            self._release_page = ""
            self._set_status(translate_message(error))
            return
        self._set_status(
            # Not _f(): its RTL isolate marks would land inside the href.
            _("The download failed ({error}). You can get the .uf2 from "
              "<a href=\"{url}\">the release page</a> instead.").format(
                error=isolate(html.escape(translate_message(error))),
                url=html.escape(page, quote=True)),
            rich=True)

    def _link_is_withheld(self, page: str) -> bool:
        """True when ``page`` is, or can lead to, a release whose .uf2 was
        refused. A failed lookup reports the ".../releases/latest" address,
        which redirects to the newest release: withheld after any refusal."""
        if not self._refused_pages:
            return False
        return page in self._refused_pages or page.rstrip("/").endswith("/releases/latest")


_instance = None


def show_split_link_help(detail: str = "") -> SplitLinkHelpDialog:
    """Show the shared help dialog (non-modal), creating it on first use."""
    global _instance
    if _instance is None:
        _instance = SplitLinkHelpDialog(detail)
    else:
        _instance.set_detail(detail)
    _instance.show()
    bring_to_front(_instance)
    return _instance
