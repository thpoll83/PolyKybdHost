"""The keyboard in the Custom languages tab: the PolyKybd board of the keymap editor, with
the default layer of the connected keyboard, where a click picks a key with a language
legend. The other keys are dimmed and take no click. Keys with a language legend that are
not on that layer are buttons below the board.
"""
import json

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QIcon, QPixmap
from PyQt5.QtWidgets import (QButtonGroup, QGraphicsItem, QGraphicsScene, QHBoxLayout, QLabel,
                             QPushButton, QToolButton, QVBoxLayout, QWidget)

from polyhost.device.device_settings import DeviceSettings
from polyhost.device.keys import KeyCode
from polyhost.gui import oled_look
from polyhost.gui.flow_layout import FlowLayout
from polyhost.gui.layout_dialog.board_scene import (
    KEYCAP_PREVIEW, KEYCAP_REAL, KLE_DEFINITION, BoardScene)
from polyhost.gui.layout_dialog.qmk_keycode_helper import (
    HEADER_FILE, build_keycode_to_name, describe_keycode, editor_keycodes)
from polyhost.gui.zoomable_graphics_view import ZoomableGraphicsView
from polyhost.i18n import _, _f
from polyhost.kle.kle_praser import parse_kle

TILE = QSize(72, 40)
DIMMED = 0.35


def tap_keycode(keycode):
    """The key a tap of a mod-tap or layer-tap key types, else the keycode itself."""
    return keycode & 0xFF if 0x2000 <= keycode <= 0x4FFF else keycode


class UserLangBoard(BoardScene, QWidget):
    """`names` are the keys with a language legend (KC_Q), in the order of the buttons."""
    picked = pyqtSignal(str)
    place_wanted = pyqtSignal(str)            # put this key on the keyboard
    mode_changed = pyqtSignal()

    def __init__(self, names, preview, parent=None):
        super().__init__(parent)
        self.settings, self.preview = DeviceSettings(), preview
        self.names = {KeyCode[name].value: name for name in names}
        self.key, self.layer = "", None       # the keycodes of the default layer
        self.images = {}                      # {name: (QImage or None, text)}
        self.keys, self.selected_key, self._board_items = {}, None, []
        self._keycodes = build_keycode_to_name(editor_keycodes(HEADER_FILE))
        self._keycap_mode = KEYCAP_REAL if oled_look.available() else KEYCAP_PREVIEW
        self.key_matrix = parse_kle(json.loads(KLE_DEFINITION.read_text(encoding="utf-8")))[2]

        self.scene = QGraphicsScene(self)
        self.scene.selectionChanged.connect(self._show_selection)
        self.view = ZoomableGraphicsView(zoom_callback=self.zoom, fit_scene=True)
        self.view.setScene(self.scene)
        self.view.setMinimumHeight(240)
        self.missing = QLabel(_("Not on the default layer:"))
        self.place = QPushButton(_("Put it on the keyboard…"))
        self.place.setToolTip(_("Opens the key layout, where you choose the key that gets it"))
        self.place_row = QWidget()                    # as high as a key, the button in its middle
        self.place_row.setFixedHeight(TILE.height() + 10)
        QHBoxLayout(self.place_row).setContentsMargins(8, 0, 0, 0)
        self.place_row.layout().addWidget(self.place)
        self.place.clicked.connect(lambda: self.place_wanted.emit(self.key))
        self.extra = QWidget()
        self.extra.setLayoutDirection(Qt.LeftToRight)
        self.extra_row = FlowLayout(self.extra, spacing=4)
        self.tiles = QButtonGroup(self)
        self.tile = {}                        # {name: QToolButton} below the board
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.addWidget(self.missing)
        row.addWidget(self.extra, 1)
        layout.addLayout(row)
        self.mode_buttons = self._build_modes()
        self.set_layer(None)

    def _build_modes(self):
        """Preview / Real, as in the keymap editor. The window puts them in its top row."""
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.modes = {}
        group = QButtonGroup(row)
        for mode, text in ((KEYCAP_PREVIEW, _("Preview")), (KEYCAP_REAL, _("Real"))):
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setChecked(mode == self._keycap_mode)
            b.clicked.connect(lambda _on=False, m=mode: self.set_mode(m))
            group.addButton(b)
            self.modes[mode] = b
            lay.addWidget(b)
        if not oled_look.available():
            self.modes[KEYCAP_REAL].setEnabled(False)
            self.modes[KEYCAP_REAL].setToolTip(
                _f("Unavailable: {reason}", reason=oled_look.reason()))
        return row

    # -- what the board shows --------------------------------------------------------

    def set_mode(self, mode):
        if mode != self._keycap_mode:
            self._keycap_mode = mode
            self._rebuild()
            self.mode_changed.emit()

    def set_layer(self, layer):
        """`layer`: the keycodes of the default layer by matrix index, None when they are
        not known. Then every key is a button."""
        self.layer = layer
        self._rebuild()

    def _name_at(self, index):
        return self.names.get(tap_keycode(self.layer[index])) \
            if self.layer and index < len(self.layer) else None

    def _rebuild(self):
        self.keys = {}
        self.render_keys()
        on_board = set()
        for index, item in self.keys.items():
            name = self._name_at(index)
            if name and self._has_display(index):
                on_board.add(name)
                item.setToolTip(name.removeprefix("KC_"))
                continue
            item.setFlag(QGraphicsItem.ItemIsSelectable, False)
            item.setEnabled(False)
            item.setOpacity(DIMMED)
            self._show_other(item, index)
        self.view.setVisible(bool(self.layer))
        self._build_extra([n for n in self.names.values() if n not in on_board])
        for name in self.images:
            self._draw(name)
        self._show_selection()
        self.view.refit()

    def _show_other(self, item, index):
        keycode = self.layer[index] if self.layer and index < len(self.layer) else 0
        if not self._has_display(index) or keycode in (0, 1):
            item.set_display("")
            return
        item.set_display(*describe_keycode(keycode, self._keycodes))
        item.set_keycap(self._pixmap(self.preview.render(keycode, self._keycodes.get(keycode))))

    def _build_extra(self, names):
        for tile in self.tile.values():
            self.tiles.removeButton(tile)
            self.extra_row.removeWidget(tile)
            tile.hide()
            tile.deleteLater()
        self.tile = {}
        for name in names:
            tile = QToolButton()
            tile.setCheckable(True)
            tile.setIconSize(TILE)
            tile.setFixedSize(TILE + QSize(10, 10))
            tile.setToolTip(name.removeprefix("KC_"))
            tile.clicked.connect(lambda _on=False, n=name: self.picked.emit(n))
            self.tiles.addButton(tile)
            self.extra_row.addWidget(tile)
            self.tile[name] = tile
        self.extra_row.removeWidget(self.place_row)
        self.extra_row.addWidget(self.place_row)      # behind the last key
        self.extra.setVisible(bool(names))
        self.missing.setVisible(bool(names) and bool(self.layer))

    def show_key(self, name, image, text):
        """Draw a key: its 72x40 keycap, or `text` when there is none."""
        self.images[name] = (image, text)
        self._draw(name)

    def picture(self, name):
        """The keycap of `name` as the board draws it, None when there is none."""
        return self._pixmap(self.images.get(name, (None, ""))[0])

    def items_of(self, name):
        return [item for index, item in self.keys.items()
                if self._name_at(index) == name and item.isEnabled()]

    def _draw(self, name):
        image, text = self.images[name]
        for item in self.items_of(name):
            item.set_display(text)
            item.set_keycap(self._pixmap(image))
        tile = self.tile.get(name)
        if tile:
            tile.setIcon(QIcon(QPixmap.fromImage(image)) if image is not None else QIcon())
            tile.setText(text)
            tile.setToolButtonStyle(Qt.ToolButtonIconOnly if image is not None
                                    else Qt.ToolButtonTextOnly)

    # -- the selected key ------------------------------------------------------------

    def mouseClickEvent(self, item):
        self.picked.emit(self._name_at(item.matrix_index))

    def select(self, name):
        self.key = name
        self._show_selection()

    def _show_selection(self):
        """Mark the selected key wherever it is. Also after a click beside the keys, which
        clears the selection of the scene."""
        self.scene.blockSignals(True)
        for index, item in self.keys.items():
            if item.isEnabled():
                item.setSelected(self._name_at(index) == self.key)
        self.scene.blockSignals(False)
        self.tiles.setExclusive(False)
        for name, tile in self.tile.items():
            tile.setChecked(name == self.key)
        self.tiles.setExclusive(True)
        self.place_row.setVisible(bool(self.layer) and self.key in self.tile)
