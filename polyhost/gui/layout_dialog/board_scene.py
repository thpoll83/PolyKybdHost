"""The PolyKybd board as a scene of clickable keys, for the windows that show it: the
keymap editor (kb_layout_dialog.py) and the user languages (gui/user_lang_board.py).
"""
import logging
import math
import pathlib

from PyQt5.QtCore import QRectF, Qt
from PyQt5.QtGui import QBrush, QPixmap, QTransform

from polyhost.gui import oled_look
from polyhost.gui import theme as gui_theme
from polyhost.gui.layout_dialog import real_board
from polyhost.gui.layout_dialog.board_plate import add_board
from polyhost.gui.layout_dialog.renderable_key import RenderableKey, key_transform

# How a key is drawn. SYMBOL is the keycode text, PREVIEW the flat 72x40 keycap the
# keyboard composes, REAL that keycap through the panel simulation the font-pack
# inspector uses -- emissive pixels, bloom, the staggered grid and the diffusion of
# the clear cover. Three modes rather than a checkbox because REAL answers a question
# PREVIEW cannot: whether a legend still READS once the cover has softened it.
KEYCAP_SYMBOL = "symbol"
KEYCAP_PREVIEW = "preview"
KEYCAP_REAL = "real"

# Output pixels per logical OLED pixel for REAL. The grid, the bloom radius and the
# per-pixel jitter are all sized from it, so at 1 there is nothing to see; the tile
# then scales the larger image down, and zooming the view in reveals more of the panel
# rather than a bigger flat bitmap.
KEYCAP_REAL_SCALE = 3

KEY_SCALE = 80.0
# the case around the KLE key tiles, in scene units
FIT_PAD = 0.5 * KEY_SCALE
KLE_DEFINITION = pathlib.Path(__file__).parent.parent.parent.resolve() / "res" / "polykybd-split72.json"


class BoardScene:
    """Mixin for a QWidget. It lays the keys out in `scene`, on the drawn board or, in Real
    mode, on the rendered photo.

    The widget sets `scene`, `view` (ZoomableGraphicsView), `settings` (DeviceSettings),
    `key_matrix` (kle_praser.parse_kle), `keys` ({matrix index: RenderableKey}, filled here),
    `selected_key`, `_board_items` and `_keycap_mode`, and has `mouseClickEvent(item)`.
    """
    log = logging.getLogger("PolyHost")

    # zoom RELATIVE to the window: 1.0 shows the whole board, and the view
    # re-applies it on every resize (ZoomableGraphicsView fit_scene)
    scale_factor = 1.0
    _zoom_step = 1.2        # multiplicative step for each + / - press
    _zoom_min = 0.5
    _zoom_max = 8.0
    current_layer = 0

    def _refresh_screens(self, layer):
        """Paint the two status panels. The keymap editor shows its layer there."""

    # ⚠️ 74 keys, 72 OLEDs. The inner key at matrix (3,7) on the left half and (8,0)
    # on the right have no display and no RGB LED — they sit under the rotary encoder.
    # Previewing them would promise a keycap the hardware cannot show.
    NO_DISPLAY_MATRIX = ((3, 7), (8, 0))

    def _has_display(self, idx):
        cols = self.settings.MATRIX_COLUMNS
        return all(idx != r * cols + c for r, c in self.NO_DISPLAY_MATRIX)

    def _pixmap(self, img):
        """One QImage -> QPixmap step for BOTH halves of the preview.

        Macro keycaps and firmware-composed legends both pass here, so a mode
        always applies to all of the board. A failed simulation falls back to
        the flat keycap, not a blank key.
        """
        if img is None:
            return None
        if self._keycap_mode == KEYCAP_REAL:
            lit = oled_look.render(img, "keycap", KEYCAP_REAL_SCALE)
            if lit is not None:
                return QPixmap.fromImage(lit)
        return QPixmap.fromImage(img)

    def zoom(self, step):
        """
        step: positive int to zoom in, negative to zoom out.
        Uses multiplicative scaling so zoom is smooth.
        """
        if step == 0:
            return
        if step > 0:
            factor = self._zoom_step ** step
        else:
            factor = (1.0 / self._zoom_step) ** (-step)

        new_scale = self.scale_factor * factor
        new_scale = max(self._zoom_min, min(self._zoom_max, new_scale))
        # the view keeps it relative to the window from here on
        self.view.zoom_by(new_scale / self.scale_factor)
        self.scale_factor = new_scale

    def _real_board(self):
        """The rendered photo for Real mode, or None (not shipped, or another mode)."""
        if self._keycap_mode != KEYCAP_REAL:
            return None
        if not hasattr(self, "_photo"):
            self._photo = real_board.load()
        return self._photo

    def render_keys(self):
        """Render keys with rotation applied"""
        selected = getattr(self.selected_key, "matrix_index", None)
        self.selected_key = None        # the scene is rebuilt: the old item is gone
        self.scene.clear()
        self.scene.setBackgroundBrush(QBrush(Qt.NoBrush))   # each mode sets its own
        
        if not self.key_matrix:
            return
        
        minx = min(p['x'] for p in self.key_matrix.values())
        miny = min(p['y'] for p in self.key_matrix.values())

        photo = self._real_board()
        if photo is not None and self._render_on_photo(photo, minx, miny):
            self._set_fit_rect(minx, miny)
            if selected is not None and selected in self.keys:
                self.keys[selected].setSelected(True)
                self.selected_key = self.keys[selected]
            return

        # The board the keys are mounted on, behind them. Decoration only, and
        # it fails soft -- see `board_plate`. Added FIRST so the plate is under
        # every key even before Z-values are considered.
        self._add_board(minx, miny)

        for name, info in self.key_matrix.items():
            index = info["row"] * self.settings.MATRIX_COLUMNS + info["col"]
            item = RenderableKey(name, info, KEY_SCALE, matrix_index=index)
            item.pressed.connect(self.mouseClickEvent)
            self.keys[index] = item
            item.setTransform(key_transform(info, minx, miny, KEY_SCALE))
            self.scene.addItem(item)
        
        self.view.setSceneRect(self.scene.itemsBoundingRect())
        self._set_fit_rect(minx, miny)
        if selected is not None and selected in self.keys:
            self.keys[selected].setSelected(True)
            self.selected_key = self.keys[selected]

    def _set_fit_rect(self, minx, miny):
        """What a relative zoom of 1 shows, and the scene rect: the board at
        ONE size in every mode, so a mode switch keeps the keyboard's size.

        The SIZE is the KLE layout's (all tiles plus a case margin), centred on
        the keys as this mode places them. Each mode's own scene rect differed
        (the photo has a white margin, and its key extent is the display). Keys
        come out the same size (KEY_SCALE per U, the photo by its mm_per_px).
        """
        kle, here = QRectF(), QRectF()
        for name, info in self.key_matrix.items():
            index = info["row"] * self.settings.MATRIX_COLUMNS + info["col"]
            item = self.keys.get(index)
            if item is None:
                continue
            kle = kle.united(key_transform(info, minx, miny, KEY_SCALE).mapRect(item.boundingRect()))
            here = here.united(item.sceneBoundingRect())
        if not kle.isValid():
            self.view.fit_rect = None
            return
        fit = kle.adjusted(-FIT_PAD, -FIT_PAD, FIT_PAD, FIT_PAD)
        fit.moveCenter(here.center())
        self.view.fit_rect = fit
        # the scene rect with it: the photo's white margin beyond the case put
        # scroll bars on a fully visible board and let it pan into nothing
        self.view.setSceneRect(fit)

    def _render_on_photo(self, photo, minx, miny):
        """Real mode on the rendered top view: every key on its photographed OLED.

        See `real_board`. Returns False (and leaves the scene to the normal path)
        when the photo cannot be shown, so Real mode never ends up with no board.
        """
        items = real_board.add_photo(self.scene, photo, KEY_SCALE)
        if not items:
            self.scene.clear()
            return False
        self._board_items = items
        pairs = {"left": [], "right": []}
        loose, placed = [], []
        for name, info in self.key_matrix.items():
            index = info["row"] * self.settings.MATRIX_COLUMNS + info["col"]
            item = RenderableKey(name, info, KEY_SCALE, matrix_index=index)
            item.pressed.connect(self.mouseClickEvent)
            self.keys[index] = item
            kle = key_transform(info, minx, miny, KEY_SCALE)
            side = "left" if info["row"] < self.settings.MATRIX_ROWS // 2 else "right"
            key = (info["row"], info["col"])
            t = None
            if key in photo.quads:
                t = real_board.quad_transform(item.display_rect(), photo.scene_quad(key, KEY_SCALE))
            if t is not None:
                item.setTransform(t)
                item.set_photo_mode(True)
                placed.append((t, item))
                c = QRectF(item.display_rect()).center()
                pairs[side].append((kle.map(c), t.map(c)))
            else:
                loose.append((item, kle, side))
            self.scene.addItem(item)
        # how much a key's display rect shrinks onto its photographed OLED
        panel = sum(math.hypot(t.m11(), t.m12()) for t, _ in placed) / max(1, len(placed))
        # the keys without a display: a label alone, centred on the half's
        # expansion-port lid and turned with it (or, without lid data, their KLE
        # place moved by the half's fit)
        for item, kle, side in loose:
            item.set_label_only(True)
            pose = photo.port_pose(side, KEY_SCALE)
            if pose is None:
                item.setTransform(kle * real_board.fit_affine(pairs[side]))
                continue
            centre, angle = pose
            anchor = item.label_anchor()
            t = QTransform()
            t.translate(centre.x(), centre.y())
            t.rotate(angle)
            # the legend at the size of the photographed displays around it, not
            # of the editor's tile (about twice that)
            t.scale(panel, panel)
            t.translate(-anchor.x(), -anchor.y())
            item.setTransform(t)
        # the photo is rendered on pure white, so a white scene leaves no edge
        # around it at any zoom
        self.scene.setBackgroundBrush(QBrush(Qt.white))
        self.view.setSceneRect(real_board.scene_rect(photo, KEY_SCALE))
        self._refresh_screens(self.current_layer)
        return True

    def _add_board(self, minx, miny):
        """Draw the board outline + status screens under the keys.

        Reads the theme from the live palette rather than the `ui_theme`
        setting: the setting is `auto` on most installs and does not move when
        Windows flips, while the palette is what was actually applied.
        """
        self._board_items = []
        try:
            dark = gui_theme.is_dark(self.palette())
            self._board_items = add_board(self.scene, KEY_SCALE, minx, miny, dark=dark)
            self._refresh_screens(self.current_layer)
        except Exception:
            self.log.debug("board outline not drawn", exc_info=True)
