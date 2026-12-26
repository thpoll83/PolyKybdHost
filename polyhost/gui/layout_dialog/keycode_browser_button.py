from PyQt5.QtCore import QEvent, QPoint, QRect, QSize, Qt
from PyQt5.QtGui import QFont, QPalette
from PyQt5.QtWidgets import (QPushButton, QSizePolicy, QStyle, QStyleOptionButton,
                             QStylePainter)

from polyhost.gui.layout_dialog.text_fit import fit_pixel_size, fit_words

BUTTON_SIDE = 72
MAX_PX = 16     # the "ideal" size: 12 pt at 96 dpi
MIN_PX = 6      # legibility limit
INSET = 2       # keep the text off the button's bevel
# With keycaps shown, a tile is the picture at whole screen pixels and the name below it.
CAPTION_H = 26      # two lines at the usual size, three at the smallest
CAPTION_MAX_PX = 12
PICTURE_GAP = 5     # around the picture: outside the 3 px border of a wanted tile
# The app theme pads every QPushButton 12 px left and right (gui/theme.py), which
# left a 72 px tile ~46 px for its caption: ACCELERATION did not fit even at the
# 6 px floor. A browser tile is a square label, not a dialog button, so it keeps the
# theme's colours and border and takes a small padding of its own.
TILE_STYLE = ("QPushButton { padding: 2px; } "
              "QPushButton[wanted=\"true\"] { border: 3px solid palette(highlight); }")


class KeycodeBrowserButton(QPushButton):

    def __init__(self, text, keycode, parent=None):
        super().__init__(text, parent)
        self.current_size = MAX_PX
        self.name = keycode
        self._keycap = None          # the picture, None for the name only
        self._caption = text         # the name with the line breaks it is drawn with

        self.setToolTip(f"<b>{keycode}</b>")
        self.setStyleSheet(TILE_STYLE)

        # Set a fixed square size
        self._set_tile_size(QSize(BUTTON_SIDE, BUTTON_SIDE))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.adjust_font_size()

    def set_wanted(self, on):
        """Mark the key that the user is looking for."""
        self.setProperty("wanted", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def set_keycap(self, pixmap, picture_size=None):
        """Show the picture of the key above its name; None shows the name only.

        `picture_size` is the size of the pictures in this list, None when the list shows
        none. A key without a picture gets it too, so that all tiles are equally large.
        """
        self._keycap = pixmap
        if picture_size is None:
            self._set_tile_size(QSize(BUTTON_SIDE, BUTTON_SIDE))
        else:
            self._set_tile_size(picture_size + QSize(2 * PICTURE_GAP,
                                                     2 * PICTURE_GAP + CAPTION_H))
        self.adjust_font_size()
        self.update()

    def has_keycap(self):
        return self._keycap is not None

    def _set_tile_size(self, size):
        # Kept apart from minimumSize(), which the theme's min-height replaces on every
        # change of the style.
        self._tile_size = size
        self.setFixedSize(size)

    def sizeHint(self):
        return self._tile_size

    def minimumSizeHint(self):
        return self._tile_size

    def paintEvent(self, event):
        if self._keycap is None:
            super().paintEvent(event)
            return
        painter, opt = QStylePainter(self), QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        painter.drawControl(QStyle.CE_PushButton, opt)
        if not self.isEnabled():
            painter.setOpacity(0.4)
        painter.drawPixmap(QPoint((self.width() - self._keycap.width()) // 2, PICTURE_GAP),
                           self._keycap)
        painter.setOpacity(1)
        painter.drawItemText(self.label_rect(), Qt.AlignCenter, opt.palette, self.isEnabled(),
                             self.caption(), QPalette.ButtonText)

    def get_font_size(self):
        """The label's pixel size."""
        return self.current_size

    def label_rect(self):
        """Where the label is drawn: the button minus its frame and margin, or the space
        below the picture."""
        if self._keycap is not None:
            top = PICTURE_GAP + self._keycap.height()
            return QRect(PICTURE_GAP, top + INSET, self.width() - 2 * PICTURE_GAP,
                         self.height() - top - INSET - PICTURE_GAP + 1)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        r = self.style().subElementRect(QStyle.SE_PushButtonContents, opt, self)
        return r.adjusted(INSET, INSET, -INSET, -INSET)

    def caption(self):
        """The name as it is drawn: below a picture it has its own line breaks."""
        return self._caption

    def adjust_font_size(self):
        """Largest pixel size at which every line of the caption fits the label rect."""
        if not self.text():
            return
        # A stylesheet (the app theme's padding, TILE_STYLE) applies at polish time,
        # which comes after __init__: unpolished, the label rect is the theme's
        # 42 px instead of 62, and the size picked for it is wrong.
        self.ensurePolished()
        r = self.label_rect()
        font = QFont(self.font())
        if self._keycap is None:
            self._caption = self.text()
            self.current_size = fit_pixel_size(font, self._caption, r.width(), r.height(),
                                               MAX_PX, MIN_PX)
        else:
            self._caption, self.current_size = fit_words(
                font, self.text(), r.width(), r.height(), CAPTION_MAX_PX, MIN_PX)
        font.setPixelSize(self.current_size)
        self.setFont(font)

    def changeEvent(self, event):
        # The tray re-applies the theme on every menu open; refit when the style
        # changes. (setFont raises FontChange, not StyleChange, so this cannot loop.)
        super().changeEvent(event)
        if event.type() == QEvent.StyleChange:
            self.adjust_font_size()

    # Re-run adjustment if text is changed via code
    def setText(self, text):
        super().setText(text)
        self.adjust_font_size()
