"""A ``QProgressDialog`` whose size does not follow its label text.

``QProgressDialog.setLabelText()`` calls ``resize()`` on every text change
(Qt's private ``ensureSizeIsAtLeastSizeHint()``), so the dialog only grows; on
GNOME and macOS it grew with every change even with ``setFixedSize``.

:meth:`setLabelText` writes the text straight into the label instead.
``QProgressDialog`` has no layout; its ``resizeEvent`` gives the label all the
space above the bar, so a word-wrapped label fits a longer text.

The override is a Python method and intercepts only Python calls; every caller
in this repo (``UpdateProgressController``, firmware and WinCompose progress in
``host.py``) is one.

:meth:`set_headline` adds a bold first line that stays while the status text
below it changes.
"""
import html

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QLabel, QProgressDialog, QPushButton

from polyhost.gui.ui_kit import set_button_icon


class StableProgressDialog(QProgressDialog):
    """``QProgressDialog`` with a word-wrapped label and a size set once."""

    def __init__(self, label, cancel_text, minimum, maximum, parent=None):
        super().__init__(label, cancel_text, minimum, maximum, parent)
        self._headline = ""
        self._text = label
        self._label = self.findChild(QLabel)
        if self._label is not None:
            self._label.setWordWrap(True)
            # The label gets every pixel between the top margin and the bar
            # (QProgressDialog has no layout), and centred text left an empty
            # band above it in the tray's 400 x 160 dialog. Bottom-left keeps
            # the text next to the bar it describes.
            self._label.setAlignment(Qt.AlignLeft | Qt.AlignBottom)
        self._style_cancel()

    def _style_cancel(self):
        # QProgressDialog makes its own Cancel button, with no icon; give it
        # the same one as every other Cancel (ui_kit).
        btn = self.findChild(QPushButton)
        if btn is not None:
            set_button_icon(btn, "cancel")

    def setCancelButtonText(self, text):  # noqa: N802 — Qt override
        super().setCancelButtonText(text)
        self._style_cancel()

    def set_headline(self, headline):
        """Show ``headline`` in bold above the status text; "" removes it."""
        self._headline = headline or ""
        self.setLabelText(self._text)

    def setLabelText(self, text):  # noqa: N802 — Qt override
        self._text = text
        if self._label is None:
            super().setLabelText(text)
            return
        if not self._headline:
            self._label.setTextFormat(Qt.AutoText)
            self._label.setText(text)
            return
        # Rich text for the bold line, so both parts are escaped: a status
        # message can hold "<" (an error text, a path).
        self._label.setTextFormat(Qt.RichText)
        self._label.setText(f"<b>{html.escape(self._headline)}</b><br>"  # i18n: skip
                            + html.escape(text).replace("\n", "<br>"))
