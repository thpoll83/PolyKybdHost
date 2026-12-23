"""The coloured box that says the state of what a window edits (Custom languages)."""
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QColor, QPainter, QPalette
from PyQt5.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QVBoxLayout

from polyhost.gui import section_colors
from polyhost.gui.get_icon import get_icon
from polyhost.gui.theme import is_dark
from polyhost.gui.ui_kit import WrapLabel, px


class StateBox(QFrame):
    """The state of what a window edits: an icon and a bold line on a tint of the colour
    that stands for it, and a normal line below. The colours are those of section_colors.py,
    which has a set for each theme."""
    #: kind -> (colour, icon)
    KINDS = {"ok": ("green", lambda: get_icon("check.svg")),
             "info": ("blue", lambda: get_icon("info.svg")),
             "busy": ("blue", lambda: get_icon("sync.svg")),
             "warning": ("orange", lambda: get_icon("warning.svg")),
             "error": ("red", lambda: get_icon("error.svg"))}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind = ""
        self.setObjectName("stateBox")
        row = QHBoxLayout(self)
        row.setContentsMargins(px(12), px(6), px(12), px(6))
        row.setSpacing(px(10))
        self.icon = QLabel()
        self.icon.setFixedSize(px(28), px(28))
        self.icon.setScaledContents(True)
        row.addWidget(self.icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.title, self.detail = WrapLabel(), WrapLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.1)
        font.setBold(True)
        self.title.setFont(font)
        for label in (self.title, self.detail):
            label.setTextFormat(Qt.PlainText)
            col.addWidget(label)
        row.addLayout(col, 1)
        # Room for both lines, so that nothing moves while a short text is shown.
        self.setMinimumHeight(self.title.sizeHint().height() + self.detail.sizeHint().height()
                              + 2 * px(6) + 2)

    def set_state(self, kind, title, detail=""):
        for label, text in ((self.title, title), (self.detail, detail)):
            label.setText(text)
            label.fit()
        self.detail.setVisible(bool(detail))
        if kind != self.kind:
            self.kind = kind
            self._paint()

    def _paint(self):
        name, icon = self.KINDS[self.kind]
        palette = QApplication.palette()
        color = section_colors.named_color(name, is_dark(palette))
        # On the base colour: the window colour of the dark theme is too light for the text.
        back = section_colors.mix(color, palette.color(QPalette.Base).name())
        start = "right" if self.layoutDirection() == Qt.RightToLeft else "left"
        style = (f"QFrame#stateBox {{ background: {back}; "
                 f"border: 1px solid {color}; border-{start}: {px(5)}px solid {color}; "
                 f"border-radius: {px(6)}px; }}")
        if style == self.styleSheet():      # setting it sends the events of changeEvent()
            return
        self.setStyleSheet(style)
        # Each icon file has a colour of its own. This one is the box's, mixed with the text's:
        # alone it has a contrast of only 2.5:1 to the background in the light theme.
        ink = section_colors.mix(color, palette.color(QPalette.WindowText).name(), 170)
        pixmap = icon().pixmap(px(56), px(56))
        painter = QPainter(pixmap)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), QColor(ink))
        painter.end()
        self.icon.setPixmap(pixmap)

    def changeEvent(self, event):  # noqa: N802 - Qt name
        super().changeEvent(event)
        if event.type() in (QEvent.PaletteChange, QEvent.LayoutDirectionChange) and self.kind:
            self._paint()

    def text(self):
        """What the box says, for a test and a log."""
        return "\n".join(filter(None, (self.title.text(), self.detail.text())))
