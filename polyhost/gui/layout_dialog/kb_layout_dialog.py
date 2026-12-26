import json
import logging
import traceback

from PyQt5.QtCore import QSize, Qt, pyqtSignal
from PyQt5.QtGui import QGuiApplication, QCursor, QPixmap
from PyQt5.QtWidgets import (
    QBoxLayout, QMenu, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel,
    QToolButton, QButtonGroup, QComboBox,
    QGraphicsScene,
)

from polyhost.gui import message_box
from polyhost.device.device_settings import DeviceSettings
from polyhost.device.keys import KeyCode
from polyhost.gui.button_array import ButtonArray
from polyhost.gui.layout_dialog.qmk_keycode_helper import describe_keycode, parse_layer_names
from polyhost.gui.layout_dialog.keycap_preview import (
    DEFAULT_LANG, KC_NO, KC_TRANSPARENT, KeycapPreview)
from polyhost.gui import oled_look
from polyhost.gui.layout_dialog.language_picker import LanguagePicker
from polyhost.gui.layout_dialog.macro_keycap_render import MacroKeycapRenderer
from polyhost.gui.layout_dialog.macro_tab import QK_MACRO
from polyhost.gui.layout_dialog.board_plate import set_screen_images
from polyhost.gui.layout_dialog.board_scene import (
    KEYCAP_PREVIEW, KEYCAP_REAL, KEYCAP_SYMBOL, KLE_DEFINITION, BoardScene)
from polyhost.gui.layout_dialog import status_screen_render as ssr
from polyhost.gui.layout_dialog.status_screen_render import StatusScreenRenderer
from polyhost.gui.layout_dialog.keycode_browser import KeycodeBrowser
from polyhost.gui.ui_kit import CHOICE_STYLE, px, ui_scale
from polyhost.gui.user_lang_board import tap_keycode
from polyhost.gui.zoomable_graphics_view import ZoomableGraphicsView
from polyhost.i18n import _, _f
from polyhost.input.unicode_input import get_host_os
from polyhost.kle.kle_praser import parse_kle
from polyhost.services import macro_label as ml
from polyhost.services import macro_look as mkl
from polyhost.services.lang_legends import LANGUAGE_KEYCODES

def _lang_code(value):
    """`value` as an `xx-YY` language code, or None when it is not one.

    The keyboard answers `koKR`; the language table says `ko-KR`. A failed probe
    publishes its error text in the same field, so anything else is refused."""
    if not isinstance(value, str):
        return None
    if len(value) == 4 and value.isalpha():
        return f"{value[:2]}-{value[2:]}"
    if len(value) == 5 and value[2] == "-" and (value[:2] + value[3:]).isalpha():
        return value
    return None


class HeaderRow(QWidget):
    """The layer buttons, and the choices for the preview beside them. In a window too
    narrow for both, the choices go to a line of their own, so no layer is hidden."""

    def __init__(self, layers, language, modes):
        super().__init__()
        self.setStyleSheet(CHOICE_STYLE)
        self.layers, self.view_choices = layers, QWidget()
        # ⚠️ No width cap on the label: 50 px cut "Layers:" off.
        self.label = QLabel(_("Layers:"))
        self.label.setMinimumHeight(layers.minimumSizeHint().height())   # beside line one
        first = QHBoxLayout()
        first.addWidget(self.label, 0, Qt.AlignTop)
        # The stretch factor is on the buttons. An addStretch() beside them would take the
        # width, and the buttons would wrap one by one.
        first.addWidget(layers, 1)
        second = QHBoxLayout(self.view_choices)
        second.setContentsMargins(0, 0, 0, 0)
        second.addWidget(language)
        second.addSpacing(px(8))
        second.addStretch(1)
        second.addWidget(modes)
        self._lines = QBoxLayout(QBoxLayout.LeftToRight, self)
        self._lines.setContentsMargins(0, 0, 0, 0)
        self._lines.setSpacing(px(8))
        self._lines.addLayout(first, 1)
        self._lines.addWidget(self.view_choices)

    def one_line_width(self) -> int:
        """The width from which the layer buttons and the choices fit beside each other."""
        gaps = 2 * self._lines.spacing()        # after the label, and after the buttons
        return (self.label.sizeHint().width() + self.layers.one_line_width()
                + self.view_choices.sizeHint().width() + gaps)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        one_line = self.width() >= self.one_line_width()
        self._lines.setDirection(QBoxLayout.LeftToRight if one_line
                                 else QBoxLayout.TopToBottom)
        # A stretch factor acts along the direction. On two lines it would make the header
        # take height from the keyboard picture.
        self._lines.setStretch(0, 1 if one_line else 0)


# The preview's OS list: an `OsType` name and its text (product names, not translated).
PREVIEW_OS = (("WINDOWS", "Windows"), ("MACOS", "macOS"), ("LINUX", "Linux"))


class KbLayoutDialog(BoardScene, QMainWindow):
    legend_wanted = pyqtSignal()              # "Edit legend…" for the selected key

    def __init__(self, core, settings: DeviceSettings, parent=None):
        super().__init__(parent)
        self.log = logging.getLogger('PolyHost')
        self.settings = settings
        self.setWindowTitle(_("PolyKybd Split72 Layout"))
        self.key_matrix = {}
        self.mapping = {}
        self.row_count = 0
        self.col_count = 0

        # Keymap I/O goes through the core's keymap_* methods, which return a
        # uniform (ok, payload) in BOTH modes: PolyCore runs them on the HID
        # worker (run_sync), RemoteCore over the control socket (RPC). So the
        # dialog works identically for an in-process or a --connect GUI.
        self.core = core

        self.selected_key = None
        self.keys = {}
        self.current_layer = 0
        self.default_layer = None                 # not known until the keyboard says it
        self.key_buffer = None
        # A macro key draws its real keycap rather than reading `MACRO(3)`, so the
        # editor needs the same fonts and the macro list the Macros tab uses. Loaded
        # once and cached per macro id -- see `_keycap_for`. A missing font pack costs
        # only the picture: `usable` goes False and every key falls back to its text.
        self._macros: list = []
        self._keycap_cache: dict = {}     # macro id -> pixmap
        self._key_cache: dict = {}        # keycode -> pixmap or None
        self._keycap_render = None
        # Everything that is NOT a macro: the firmware composes those legends, so
        # this drives the firmware-side renderers rather than reimplementing them.
        self._preview = KeycapPreview()
        # The status panels on the board plate. Built from the SAME source the
        # keycaps came from, so one board cannot show two firmwares.
        self._status_render = None
        self._board_items: list = []
        # SYMBOL / PREVIEW / REAL, driving the header's button group. A plain field
        # rather than reading a widget back, so `_keycap_for` does not depend on one
        # init_ui has not built yet. Set to the default once the fonts below have
        # loaded (`_default_keycap_mode`); SYMBOL until then.
        self._keycap_mode = KEYCAP_SYMBOL
        try:
            faces = ml.load_caption_faces(ml.default_font_dir())
            nano = faces[-1]
            mid = mkl.load_ui_font(ml.default_font_dir(), "util_font.h",
                                   mkl.MID_FONT_SYMBOL)
            fonts, _src = mkl.load_render_fonts()
            ladder = mkl.caption_ladder(mkl.load_pack_fonts(), mid_font=mid,
                                        nano_font=nano)
            self._keycap_render = MacroKeycapRenderer(fonts, nano, mid, ladder, faces)
        except Exception:
            self.log.debug("macro keycap fonts unavailable; keys show their keycode")
        self._keycap_mode = self._default_keycap_mode()
        # Whether the key list below the board shows keycaps, or only the names.
        self._list_keycaps = self._previews_usable()

        self.init_ui()

    def _previews_usable(self):
        return (self._keycap_render is not None and self._keycap_render.usable
                or self._preview.usable)

    def _default_keycap_mode(self):
        """REAL when it can draw, else the best mode that can: the editor opens on
        the board as it looks (the maintainer's call), and falls back
        to Preview without the panel simulation and to Symbol without the fonts,
        the same rules that enable the header's buttons."""
        if not self._previews_usable():
            return KEYCAP_SYMBOL
        return KEYCAP_REAL if oled_look.available() else KEYCAP_PREVIEW

    def get_selected_key(self):
        return self.selected_key

    def _layer_names(self) -> dict[int, str]:
        """Layer labels, preferring what the keyboard says over the shipped map.

        Firmware v14+ answers cmd 35 with its own names — `Qwerty`, `Fn`, `Numpad` —
        which cannot drift from the board and read better than an enum tag. The
        shipped `LAYER_TAGS` is the fallback for older boards, and gives `FL`/`NL`.
        """
        try:
            ok, names = self.core.keymap_layer_names()
        except Exception:
            ok, names = False, []
        if ok and names:
            return {idx: name for idx, name in enumerate(names) if name}
        return parse_layer_names()

    def init_ui(self):
        central = QWidget()
        main_layout = QVBoxLayout()
        
        # Left: keyboard view
        self.scene = QGraphicsScene()
        self.view = ZoomableGraphicsView(zoom_callback=self.zoom, fit_scene=True)
        self.view.setScene(self.scene)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._show_key_menu)
        self.hint = QLabel("")
        self.hint.hide()

        self.keycode_browser = KeycodeBrowser(core=self.core)
        self.keycode_browser.keycodeSelected.connect(self.keycodeSelected)
        self.keycode_browser.macrosChanged.connect(self.refresh_macro_keycaps)

        success, num_layers = self.core.keymap_layer_count()
        self.num_layers = num_layers if success else 0
        layer_names = self._layer_names()

        if not success:
            message_box.warning(
                None, _("Not Connected"),
                _("PolyKybd is not reachable. Please connect the keyboard and try again."))
            my_options = [_("Could not read layers from device")]
        else:
            self.keycode_browser.set_layer_count(self.num_layers)
            self._preview.set_stored_layer_count(self.num_layers)
            my_options = []
            for idx in range(self.num_layers):
                hint = layer_names.get(idx)
                my_options.append(f"{idx} {hint}" if hint else str(idx))

        self.layers = ButtonArray(my_options)
        self.layers.connect(self.layerChanged)
        self.header = HeaderRow(self.layers, self._build_preview_language(),
                                self._build_keycap_modes())
        main_layout.addWidget(self.header)
        main_layout.addWidget(self.view)
        main_layout.addWidget(self._build_list_header())
        main_layout.addWidget(self.keycode_browser)
        central.setLayout(main_layout)
        self.setCentralWidget(central)

        self.set_preferred_size(1800, 1000)

        self.load_from_file(str(KLE_DEFINITION))

        success, buf = self.core.keymap_buffer()
        self.key_buffer = buf if success else None
        if success:
            self.log.info("Received dynamic key buffer: %d", len(self.key_buffer))
            ok, default_layer = self.core.keymap_default_layer()
            if ok and self.num_layers and 0 <= default_layer < self.num_layers:
                self.current_layer = self.default_layer = default_layer
                self.layers.set_active(default_layer)
            # BEFORE the first paint: `_keycap_for` reads this list, so drawing the
            # layer first leaves every macro key showing MACRO(3) until something
            # else happens to refresh it.
            self._load_macros()
            self.set_keycodes_for_layer(self.current_layer)
        else:
            self.log.warning("Failed to receive dynamic key buffer")
            # key_buffer is None: any layer switch or keycode assignment would
            # index it and crash, so lock the interactive widgets down.
            self.layers.setEnabled(False)
            self.keycode_browser.setEnabled(False)
        self._redraw_key_list()              # after the macros, which it draws too

    # -- the key list -------------------------------------------------------

    def _build_list_header(self):
        """The line above the key list: the hint of find_place_for(), and whether the list
        shows names or keycaps."""
        row = QWidget()
        row.setStyleSheet(CHOICE_STYLE)
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.hint)
        lay.addStretch(1)
        # TRANSLATORS: label of the buttons "Names" and "Preview". The key list is the list
        # of all keys that can be put on the keyboard.
        lay.addWidget(QLabel(_("Key list:"), row))
        lay.addSpacing(px(8))
        usable = self._previews_usable()
        self.list_group = QButtonGroup(row)
        self.list_buttons = {}
        for keycaps, text, tip in (
            # TRANSLATORS: the key list shows the name of each key.
            (False, _("Names"), _("Each key in the list shows its name.")),
            (True, _("Preview"),
             _("Each key in the list shows its keycap as the keyboard draws it, with the "
               "name below. A key without a preview shows only its name.") if usable else
             _("Unavailable: the keycap fonts and layout tables could not be loaded, so "
               "keys show their keycode.")),
        ):
            b = QToolButton(row)
            b.setText(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setEnabled(usable or not keycaps)
            b.setChecked(keycaps == self._list_keycaps)
            self.list_group.addButton(b)
            self.list_buttons[keycaps] = b
            lay.addWidget(b)
        self.list_group.buttonClicked.connect(
            lambda b: self.set_list_keycaps(b is self.list_buttons[True]))
        return row

    def set_list_keycaps(self, on):
        """Show keycaps in the key list, or only the names."""
        if on == self._list_keycaps:
            return
        self._list_keycaps = on
        self.list_buttons[on].setChecked(True)
        self._sync_preview_lang_enabled()
        self._redraw_key_list()

    def _redraw_key_list(self):
        # A whole number of screen pixels for each display pixel keeps the picture sharp.
        size = QSize(ml.PANEL_W, ml.PANEL_H) * int(ui_scale())
        self.keycode_browser.set_keycaps(
            (lambda keycode: self._list_keycap(keycode, size)) if self._list_keycaps else None,
            size)

    def _list_keycap(self, keycode, size):
        """The picture for the key list. Never the panel simulation of Real mode: it needs
        three screen pixels for each display pixel, and the tiles have one."""
        idx = self._macro_index(keycode)
        img = self._preview_image(keycode) if idx is None else self._macro_image(idx)
        return None if img is None else QPixmap.fromImage(img.scaled(size))

    # -- macro keycaps ------------------------------------------------------

    def _build_keycap_modes(self):
        """The header's Symbol / Preview / Real group.

        SYMBOL is the keycode text. PREVIEW draws the keycap the KEYBOARD draws
        (macros through the host's composer, the rest through `keycap_preview`).
        REAL puts that keycap through the panel simulation, to judge readability
        through the clear cover.

        ⚠️ Coverage is not total: a keycode neither table names keeps its text.
        The data ships in `res/preview/`; a newer firmware checkout overrides it.
        When neither loads, PREVIEW and REAL are DISABLED and say why; SYMBOL
        always stays enabled as the fallback.
        """
        usable = self._previews_usable()
        # ⚠️ Say WHY when a half is missing. A partly-loaded preview renders macros and
        # modifiers while every letter falls back to text, which reads as "broken" with
        # nothing anywhere to explain it -- the shape that shipped once already, when a
        # missing openpyxl silently disabled everything but the macros. `source_info()`
        # below then names WHICH data drew them, which is the other half of the same
        # question: a legend can be perfectly rendered and still be the wrong vintage.
        tip = _("Draw each key as the keycap the keyboard shows. A key whose legend is "
                "not modelled here keeps its keycode text.") if usable else _(
              "Unavailable: the keycap fonts and layout tables could not be loaded, so "
              "keys show their keycode.")
        why = self._preview.reason
        if why:
            # `reason` is English (it is logged too); the fixed ones are marked msgids,
            # and an exception text simply has no translation and passes through.
            tip += "\n\n" + _f("Partly unavailable — {reason}", reason=_(why))
        # Name the checkout the legends came from. Without it, a preview drawing
        # legends the keyboard has moved past looks the same as one that is wrong.
        src = self._preview.source_info()
        if src:
            tip += "\n\n" + _f("Legends read from:\n{source}", source=src)
        # One exclusive group of push buttons rather than three checkboxes: the modes
        # are alternatives, and a segmented control says so where three ticks would
        # invite the reader to look for a combination that does not exist.
        # ⚠️ Parented to the ROW, not to the dialog: a test builds this through
        # __new__ to check the no-fonts state, and a QObject parented to a QWidget
        # whose super().__init__ never ran raises rather than being disabled.
        row = QWidget()
        self.keycap_group = QButtonGroup(row)
        self.keycap_group.setExclusive(True)
        self.keycap_buttons = {}
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        real_ok = usable and oled_look.available()
        for mode, text, hint in (
            # TRANSLATORS: keycap display mode -- show the raw keycode text.
            (KEYCAP_SYMBOL, _("Symbol"), _("Every key shows its keycode.")),
            # TRANSLATORS: keycap display mode -- the rendered keycap image.
            (KEYCAP_PREVIEW, _("Preview"), tip),
            # TRANSLATORS: keycap display mode -- the keycap through the panel simulation.
            (KEYCAP_REAL, _("Real"), tip + "\n\n" + _("Through the panel simulation: emissive "
                                                       "pixels, bloom and the diffusion of the clear "
                                                       "keycap cover — how the key actually reads.")),
        ):
            b = QToolButton(row)
            b.setText(text)
            b.setCheckable(True)
            b.setToolTip(hint if mode == KEYCAP_SYMBOL or usable else tip)
            # ⚠️ Symbol stays available even with no fonts: it is the FALLBACK, so
            # disabling it would leave the group with nothing selectable at all.
            b.setEnabled(True if mode == KEYCAP_SYMBOL
                         else (real_ok if mode == KEYCAP_REAL else usable))
            b.setChecked(mode == self._keycap_mode)
            self.keycap_group.addButton(b)
            self.keycap_buttons[mode] = b
            lay.addWidget(b)
        if not oled_look.available():
            self.keycap_buttons[KEYCAP_REAL].setToolTip(
                _f("Unavailable: {reason}", reason=oled_look.reason()))
        self.keycap_group.buttonClicked.connect(self._on_keycap_button)
        self.keycap_modes = row
        return row

    # -- preview language ---------------------------------------------------

    def _cached_status(self) -> dict:
        """The core's status without device or daemon I/O; {} when unknown."""
        get = (getattr(self.core, "status_snapshot", None)
               or getattr(self.core, "get_status", None))
        if get is None:
            return {}
        try:
            return get() or {}
        except Exception as e:
            self.log.debug("keyboard status unknown (%s: %s)", type(e).__name__, e)
            return {}

    def _keyboard_lang(self):
        """The keyboard's current language in the preview's `xx-YY` spelling, or None.

        From cached state only (GUI thread): `RemoteCore.status_snapshot()` in
        client mode (its `get_status()` is a blocking RPC, Greptile #320), else
        `get_status()`, which PolyCore answers from cache. Missing or raising
        means "unknown".

        ⚠️ The KEYBOARD spells it without the dash (`koKR`), the table with
        (`ko-KR`); compared raw, a Korean board opened on en-US (Greptile, #320).

        ⚠️ In client mode `current_lang` is only the `status.get` seed; later
        `status_changed` events update `lang`, so `lang` is read first. A failed
        probe puts error text there, so each candidate must look like a code
        (Greptile, #320)."""
        status = self._cached_status()
        for key in ("lang", "current_lang"):
            code = _lang_code(status.get(key))
            if code:
                return code
        return None

    def _build_preview_language(self):
        """The language the PREVIEW draws its legends in.

        Preview only, the keyboard is not changed. Opens on the keyboard's own
        language when known, so language-dependent legends (Korean jamo, KC_IME)
        can be seen. Beside it the OS, because the keyboard draws other legends on
        Windows, macOS and Linux.
        """
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel(_("Preview language:"), row))
        langs = list(self._preview.languages)
        self.preview_lang = LanguagePicker(langs, row)
        self.preview_lang.setMinimumWidth(px(160))       # gives way in a narrow window
        current = self._keyboard_lang()
        pick = (current if current in langs
                else DEFAULT_LANG if DEFAULT_LANG in langs
                else (langs[0] if langs else None))
        if pick is not None:
            self.preview_lang.set_language(pick)
            self._preview.set_language(pick)
        self.preview_lang.setToolTip(
            _("The layout the previews draw their legends in. Only the preview "
              "changes, not the keyboard.")
            + "\n" + _("Type a language, a country or a code to search the list.") if langs else
            _("Unavailable: the language table could not be loaded."))
        self.preview_lang.languageChanged.connect(self.set_preview_language)
        lay.addWidget(self.preview_lang)
        # TRANSLATORS: label of a drop-down with Windows, macOS and Linux (operating system).
        lay.addWidget(QLabel(_("OS:"), row))
        self.preview_os = QComboBox(row)
        for name, text in PREVIEW_OS:
            self.preview_os.addItem(text, name)
        # -1 (no OS selected) draws what the keyboard shows before it knows the OS.
        self.preview_os.setCurrentIndex(self.preview_os.findData(self._keyboard_os()))
        self.preview_os.setToolTip(
            _("The operating system the previews draw their legends for. Only the "
              "preview changes, not the keyboard."))
        self._preview.set_os(self.preview_os.currentData())
        self.preview_os.currentIndexChanged.connect(
            lambda _i: self.set_preview_os(self.preview_os.currentData()))
        lay.addWidget(self.preview_os)
        self._sync_preview_lang_enabled()
        return row

    def _keyboard_os(self):
        """The `PREVIEW_OS` name of the OS the keyboard draws for: the one the host sent
        it last (a forwarded computer's while its window is active), else this
        computer's. Every Linux desktop is Linux: the letters do not differ between
        them. Cached state only, as `_keyboard_lang`."""
        name = self._cached_status().get("host_os")
        if not name or name == "UNKNOWN":
            name = get_host_os().name
        return "LINUX" if name.startswith("LINUX") else name

    def _sync_preview_lang_enabled(self):
        # Keycode text and key names are the same in every language and on every OS.
        if hasattr(self, "preview_lang"):
            drawn = self._keycap_mode != KEYCAP_SYMBOL or self._list_keycaps
            self.preview_lang.setEnabled(self.preview_lang.count() > 0 and drawn)
            self.preview_os.setEnabled(drawn and self._preview.usable)

    def set_preview_language(self, lang):
        """Redraw the keys in `lang`. The keycode->pixmap cache is per language, so
        it is dropped; the macro keycaps are language-independent and kept."""
        if self._preview.set_language(lang):
            self._redraw_previews()

    def set_preview_os(self, os_name):
        """Redraw the keys as the keyboard draws them on `os_name`."""
        self._preview.set_os(os_name)
        self._redraw_previews()

    def _redraw_previews(self):
        self._key_cache.clear()
        if self.key_buffer is not None:
            self.set_keycodes_for_layer(self.current_layer)
        self._redraw_key_list()

    def _on_keycap_button(self, button):
        for mode, b in self.keycap_buttons.items():
            if b is button:
                self.set_keycap_mode(mode)
                return

    def set_keycap_mode(self, mode):
        """Switch how every key is drawn, and repaint.

        ⚠️ Both caches hold PIXMAPS, so they have to be dropped here -- a mode change
        is exactly the thing they cannot represent, and keeping them would leave the
        board showing the previous mode until something else happened to invalidate it.
        """
        if mode == self._keycap_mode:
            return
        was_photo = self._real_board() is not None
        self._keycap_mode = mode
        self._keycap_cache.clear()
        self._key_cache.clear()
        # Real mode lays the keys out on the rendered photo, the others on the KLE
        # grid: a change between the two rebuilds the scene before it is repainted.
        if (self._real_board() is not None) != was_photo:
            self.render_keys()
        self._sync_preview_lang_enabled()
        btn = self.keycap_buttons.get(mode) if hasattr(self, "keycap_buttons") else None
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        if self.key_buffer is not None:
            self.set_keycodes_for_layer(self.current_layer)
        else:
            # ⚠️ The panels carry the LAYER, not the keymap, so they follow a mode
            # change even when the keycodes could not be read -- the branch above is
            # the only reason they did not, and a board whose keys are locked down
            # still says which layer is selected.
            self._refresh_screens(self.current_layer)
        # every mode lays the board out differently (and Real on another scene
        # rect), so the view is put back on the middle of the board, at the
        # same zoom relative to the window
        self.view.refit()

    def _tile_main(self, keycode, main):
        """The tile caption for a macro key, when no keycap is drawn over it.

        `MACRO(12)` overflows a tile (the label is centred, not clipped, so
        `MACRO(0)` showed as `0`). `M0` is what the keyboard draws as its
        fallback (`_index_mark`).

        Bounded by QMK's macro range, not the reported list: an id past the end
        is still a macro keycode.
        """
        if 0x7700 <= keycode <= 0x777F:
            return f"M{keycode - 0x7700}"
        return main

    def _macro_index(self, keycode):
        """The macro id a keycode names, or None.

        Bounded by the number the KEYBOARD reports rather than QMK's 0x7700..0x777F
        range: the firmware ships 16, and an out-of-range id has no macro to draw.
        """
        idx = keycode - QK_MACRO
        return idx if 0 <= idx < len(self._macros) else None

    def _keycap_for(self, keycode):
        """The rendered keycap for a macro keycode, or None for everything else.

        Cached per macro id: `set_keycodes_for_layer` runs over every key on every
        layer switch, and re-composing a 72x40 keycap glyph-by-glyph per key per switch
        is real work for a picture that only changes when the macro does.
        """
        if self._keycap_mode == KEYCAP_SYMBOL:
            return None
        idx = self._macro_index(keycode)
        if idx is None:
            # Not a macro: the firmware composes this legend.
            return self._preview_for(keycode)
        hit = self._keycap_cache.get(idx)
        if hit is None:
            hit = self._keycap_cache[idx] = self._pixmap(self._macro_image(idx))
        return hit

    def _macro_image(self, idx):
        if self._keycap_render is None or not self._keycap_render.usable:
            return None
        m = self._macros[idx]
        return self._keycap_render.render(m.get("label", ""), m.get("style", 0),
                                          icon=m.get("icon", 0), index=m.get("id", idx))

    def _preview_image(self, keycode):
        name = self.keycode_browser.get_keycode_to_name_mapping().get(keycode)
        return self._preview.render(keycode, name)

    def _resolve(self, idx, layer):
        """The keycode at this slot, WITHOUT following a transparent fall-through.

        ⚠️ In an editor, showing the layer below put a keycap on a key that is
        not bound on this layer. A transparent slot previews
        nothing and keeps its own label.
        """
        max_idx = self.settings.MATRIX_COLUMNS * self.settings.MATRIX_ROWS
        return self.key_buffer[idx + layer * max_idx]

    def _preview_for(self, keycode):
        """The keycap for an ordinary (non-macro) keycode, or None.

        Misses are cached too: `None` is a real cached value, so the sentinel is
        the absence of the KEY.
        """
        if keycode in self._key_cache:
            return self._key_cache[keycode]
        pm = self._pixmap(self._preview_image(keycode))
        self._key_cache[keycode] = pm
        return pm

    def _load_macros(self):
        """Pull the macro list the keycaps are drawn from. Never fatal -- a keyboard
        too old for macros, or a failed read, just means no key draws one."""
        try:
            ok, info = self.core.macro_list()
        except Exception:
            ok, info = False, {}
        self._macros = info.get("macros", []) if ok else []
        self._keycap_cache.clear()

    def refresh_macro_keycaps(self):
        """Re-read the macros and repaint every key showing one.

        Called when the Macros tab saves: the editor holds its own copy for rendering,
        so without this a caption edit shows on the tab's preview and on the keyboard
        while the key tile keeps the picture it drew when the dialog opened.
        """
        self._load_macros()
        if self.key_buffer is not None:
            self.set_keycodes_for_layer(self.current_layer)
        self._redraw_key_list()

    def set_keycodes_for_layer(self, layer):
        """Draw `layer` on every key, and on the two status panels.

        ⚠️ ADOPTS the layer as `current_layer`: keycode assignment and mode
        repaints read it. Setting it only in `layerChanged` let the next mode
        switch revert the board to the last button's layer.
        """
        self.current_layer = layer
        mapping = self.keycode_browser.get_keycode_to_name_mapping()
        num_keys = len(self.keys)
        max_idx = self.settings.MATRIX_COLUMNS*self.settings.MATRIX_ROWS
        offset = layer*max_idx
        photo = self._real_board() is not None
        idx = 0
        for _key in range(num_keys):
            # skip matrix positions without junctions (no physical key)
            while idx not in self.keys and idx < max_idx:
                idx += 1
            keycode = self.key_buffer[idx + offset]
            self._show_key(self.keys[idx], idx, keycode, self._resolve(idx, layer),
                           mapping, photo)
            idx += 1
        # The status panels name the layer, so they follow it -- and this is the one
        # path both a layer change and a mode change go through.
        self._refresh_screens(layer)

    def layerChanged(self, button):
        self.current_layer = self.layers.group.id(button)
        self.set_keycodes_for_layer(self.current_layer)
        
    # call this from your MainWindow (e.g., at end of init_ui)
    def set_preferred_size(self, pref_w, pref_h):
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        geom = screen.availableGeometry()

        # if preferred fits, use it; otherwise clamp to available size
        if geom.width() >= pref_w and geom.height() >= pref_h:
            w, h = pref_w, pref_h
        else:
            w = min(pref_w, geom.width())
            h = min(pref_h, geom.height())

        self.resize(w, h)

        # center on that screen's available area
        x = geom.x() + (geom.width() - w) // 2
        y = geom.y() + (geom.height() - h) // 2
        self.move(x, y)
    
    def load_from_file(self, filename):
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self.row_count, self.col_count, self.key_matrix = parse_kle(data)
            self.render_keys()
        except Exception as e:
            message_box.critical(self, _("Error"), _f("Failed to load:\n{error}\n{details}",
                                                     error=e, details=traceback.format_exc()))
            
    def mouseClickEvent(self, item):
        self.selected_key = item
        # Reflect the clicked key's current keycode in the composer so its
        # layer/modifier/tap setup is shown and ready to tweak.
        idx = item.matrix_index
        if idx is not None and self.key_buffer:
            max_idx = self.settings.MATRIX_COLUMNS * self.settings.MATRIX_ROWS
            self.keycode_browser.show_keycode(self.key_buffer[idx + self.current_layer * max_idx])

    # -- the selected key, for the other tab of gui/keyboard_editor.py ----------------

    def _layer_keycodes(self, layer):
        size = self.settings.MATRIX_COLUMNS * self.settings.MATRIX_ROWS
        return list(self.key_buffer[layer * size:(layer + 1) * size])

    def default_layer_keycodes(self):
        """None when the keyboard did not say which layer it is."""
        return None if self.default_layer is None else self._layer_keycodes(self.default_layer)

    def _layers_to_search(self):
        """The layer shown, then the default one."""
        return [n for n in (self.current_layer, self.default_layer) if n is not None]

    def selected_index(self):
        return getattr(self.selected_key, "matrix_index", None)

    def selected_keycodes(self):
        """What the selected key is on the layer shown, then on the default layer."""
        index = self.selected_index()
        if index is None or self.key_buffer is None:
            return []
        return [self._layer_keycodes(layer)[index] for layer in self._layers_to_search()]

    def key_menu(self):
        """The menu of the selected key."""
        menu = QMenu(self)
        action = menu.addAction(_("Edit legend…"))
        action.setEnabled(any(tap_keycode(k) in LANGUAGE_KEYCODES
                              for k in self.selected_keycodes()))
        action.triggered.connect(self.legend_wanted)
        return menu

    def _show_key_menu(self, pos):
        item = self.view.itemAt(pos)
        while item is not None and item not in self.keys.values():
            item = item.parentItem()         # the text on a key is an item of its own
        if item is not None and self.key_buffer is not None:
            self.select_index(item.matrix_index)
            menu = self.key_menu()
            menu.exec_(self.view.viewport().mapToGlobal(pos))
            menu.deleteLater()              # else it stays a child of the window

    def find_place_for(self, name):
        """Show the default layer and the button of the key `name` (KC_Q), for the user to
        put it on the keyboard."""
        if self.key_buffer is None:
            return
        if self.default_layer is not None:
            self.layers.set_active(self.default_layer)
            self.set_keycodes_for_layer(self.default_layer)
        self.scene.clearSelection()          # no key loses its place to a single click
        self.selected_key = None
        self.keycode_browser.show_key(KeyCode[name].value)
        self.hint.setText(_("Click the place on the keyboard first, then the marked key below."))
        self.hint.show()

    def _place_found(self):
        self.hint.hide()
        self.keycode_browser.show_key(None)

    def index_of(self, name):
        """Where the key `name` (KC_Q) is: on the layer shown, else on the default layer."""
        if self.key_buffer is None:
            return None
        for layer in self._layers_to_search():
            for index, keycode in enumerate(self._layer_keycodes(layer)):
                if index in self.keys and tap_keycode(keycode) == KeyCode[name].value:
                    return index
        return None

    def select_index(self, index):
        """Select a key as a click on it does."""
        item = self.keys.get(index)
        if item is not None:
            self.scene.clearSelection()
            item.setSelected(True)
            self.mouseClickEvent(item)

    def _show_key(self, item, idx, keycode, preview_keycode, mapping, photo):
        """Draw one key: its tile text and its keycap picture.

        The one path for both the layer redraw and a single-key edit.
        `preview_keycode` is the slot's own keycode (see `_resolve`) or the
        keycode just assigned.
        """
        main, badge, color = describe_keycode(keycode, mapping)
        main = self._tile_main(keycode, main)
        if photo and keycode in (KC_NO, KC_TRANSPARENT):
            # nothing assigned: the keyboard shows nothing there, and neither does
            # the photo -- no "NO", "TRNS" or "______" over the picture
            main, badge = "", ""
        item.set_display(main, badge, color)
        # After set_display, which restores the text a keycap hides. The PREVIEW
        # resolves transparency; the TEXT deliberately does not, so the tile still
        # says the slot is transparent rather than claiming it holds that key.
        # On the photo every key has a picture to show: the displays their panel,
        # the two expansion-port keys their legend over the lid. None for a key
        # with no picture clears one it showed before (a key that WAS a macro).
        shown = photo or idx is None or self._has_display(idx)
        item.set_keycap(self._keycap_for(preview_keycode) if shown else None)

    def keycodeSelected(self, nice_name, name, keycode, font_size_hint):
        if self.selected_key is None:
            return
        if self.key_buffer is None:
            self.log.warning("Cannot write keycode: key buffer not initialized")
            return
        idx = self.selected_key.matrix_index
        layer = self.current_layer
        if idx is not None:
            # Single-key write via the core (a quick HID write in-process, or an RPC
            # round-trip in client mode). Before the buffer and the drawing: the other tab
            # and the user take those for what the keyboard has.
            row, col = divmod(idx, self.settings.MATRIX_COLUMNS)
            ok, _unused = self.core.keymap_set(layer, row, col, keycode)
            if not ok:
                self.log.warning("Failed to write keycode 0x%04x to device (layer=%d row=%d "
                                 "col=%d)", keycode, layer, row, col)
                message_box.warning(
                    self, _("Not Connected"),
                    _("PolyKybd is not reachable. Please connect the keyboard and try again."))
                return
            size = self.settings.MATRIX_COLUMNS * self.settings.MATRIX_ROWS
            self.key_buffer[idx + layer * size] = keycode
            self._place_found()
        # the same drawing rules as a whole-layer redraw, so an edit looks right at
        # once rather than after the next layer or mode switch
        self._show_key(self.selected_key, idx, keycode, keycode,
                       self.keycode_browser.get_keycode_to_name_mapping(),
                       self._real_board() is not None)

            
    def _refresh_screens(self, layer):
        """Paint the layer being edited onto the two status panels.

        Follows the Symbol / Preview / Real control: Symbol clears to the plain
        rectangle, Preview draws the panel, Real simulates it ⚠️ with the
        **`oled`** preset, not `keycap` (no keycap over a status display).

        The edited layer goes in the LAYOUT-name slot (on hardware: the base
        layout). Fails soft like the plate: the rectangles stay plain.
        """
        if not self._board_items:
            return
        try:
            if self._keycap_mode == KEYCAP_SYMBOL:
                set_screen_images(self._board_items, {})
                return
            if self._status_render is None:
                self._status_render = StatusScreenRenderer(self._preview.status_faces())
            if not self._status_render.usable:
                set_screen_images(self._board_items, {})
                return
            name = self._layer_name(layer)
            shots = {}
            for side in ("left", "right"):
                img = self._status_render.render(side, layer, name)
                if self._keycap_mode == KEYCAP_REAL:
                    img = oled_look.render(img, "oled", ssr.REAL_SCALE) or img
                shots[side] = img
            set_screen_images(self._board_items, shots)
        except Exception:
            self.log.debug("status screens not drawn", exc_info=True)

    def _pixmaps_possible(self) -> bool:
        """Whether the status panels can be drawn at all (the UI faces loaded).

        Exists so a test can SKIP rather than assert a blank board on an install
        without the preview export -- the editor itself just leaves them flat.
        """
        if self._status_render is None:
            self._status_render = StatusScreenRenderer(self._preview.status_faces())
        return self._status_render.usable

    def _layer_name(self, layer):
        """What the panel calls this layer -- the same string the layer tab shows.

        Cached: `_layer_names` asks the KEYBOARD (cmd 35), and a layer change must
        not cost an HID round trip to relabel a decoration.
        """
        names = getattr(self, "_layer_name_cache", None)
        if names is None:
            try:
                names = self._layer_names()
            except Exception:
                names = {}
            self._layer_name_cache = names
        return names.get(layer, "")

