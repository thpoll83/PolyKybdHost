"""A narrow column of choices beside the thing they change, with the text turned by 90 degrees.

The keymap editor has two: how the board is drawn, and how the key list is drawn. Turned, five
words need 35 px of width and no height, which the picture of the keyboard needs more.
"""
from PyQt5.QtCore import QRect, QSize, Qt
from PyQt5.QtGui import QPalette
from PyQt5.QtWidgets import (QButtonGroup, QStyle, QStyleOptionToolButton, QStylePainter,
                             QToolButton, QVBoxLayout, QWidget)

from polyhost.gui.ui_kit import CHOICE_STYLE


class SideButton(QToolButton):
    """A checkable button whose text reads from top to bottom."""
    PAD = QSize(4, 8)                        # px, beside and at the ends of the text

    def sizeHint(self):
        return super().sizeHint().transposed() + self.PAD

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, _event):
        painter, opt = QStylePainter(self), QStyleOptionToolButton()
        self.initStyleOption(opt)
        text, opt.text = opt.text, ""
        painter.drawComplexControl(QStyle.CC_ToolButton, opt)
        painter.translate(self.width(), 0)
        painter.rotate(90)
        painter.drawItemText(QRect(0, 0, self.height(), self.width()), Qt.AlignCenter,
                             opt.palette, self.isEnabled(), text,
                             QPalette.HighlightedText if self.isChecked()
                             else QPalette.ButtonText)


class SideStrip(QWidget):
    """One exclusive group of SideButtons. `buttons` has them by the value they stand for."""

    def __init__(self, choices):
        """`choices` are (value, text, tooltip, enabled) from top to bottom."""
        super().__init__()
        self.setStyleSheet(CHOICE_STYLE)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        for value, text, tip, enabled in choices:
            button = SideButton(self)
            button.setText(text)
            button.setCheckable(True)
            button.setToolTip(tip)
            button.setEnabled(enabled)
            self.group.addButton(button)
            self.buttons[value] = button
            column.addWidget(button)
        column.addStretch(1)

    def value_of(self, button):
        return next(v for v, b in self.buttons.items() if b is button)
