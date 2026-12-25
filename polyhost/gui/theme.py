"""The one Fusion theme both QApplications wear — dark or light, per the OS.

``PolyHost`` (tray) and ``PolyForwarder`` must look identical.

An explicit palette, not a stylesheet: Fusion's palette reaches the stock
dialogs (``QMessageBox``, ``QProgressDialog``, file pickers). Light is a second
explicit palette rather than ``standardPalette()``, so both are testable.

⚠️ **The STYLE stays Fusion in both themes; only the palette changes.** Qt 5's
Windows style has no dark mode, and widgets with Fusion-shaped styling
(`cmd_menu`'s proxy style, the inspectors) are checked only under Fusion.

⚠️ Some developer dialogs hardcode dark colours (`mru_inspector_dialog`,
`fontpack_inspector_dialog`, `fontpack_extend_dialog`), mostly OLED previews.
Left alone on purpose; every normal-user surface uses the palette.
"""
import contextlib
import gc

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPalette

from polyhost.services.os_theme import (
    THEME_AUTO, THEME_DARK, THEME_LIGHT, THEMES,
    detect_os_theme, is_explicit, resolve_theme,
)

# The Qt-facing front door: a caller that already imports this module for
# `apply_theme` should not need a second import for the names that go with it.
# Declared rather than merely imported because a bare re-export reads as dead
# code to anything that only looks within this file — CodeQL flagged exactly
# that, and `THEME_DARK` is genuinely used (through the module, from the tests).
__all__ = [
    "THEME_AUTO", "THEME_DARK", "THEME_LIGHT", "THEMES",
    "detect_os_theme", "is_explicit", "resolve_theme",
    "dark_palette", "light_palette", "palette_for",
    "apply_theme", "apply_dark_palette", "is_dark",
    "WINDOW_COLOR", "BASE_COLOR", "TEXT_COLOR", "HIGHLIGHT_TEXT_COLOR",
    "ACCENT_COLOR", "LIGHT_WINDOW_COLOR", "LIGHT_BASE_COLOR",
    "LIGHT_ALTERNATE_COLOR", "LIGHT_TEXT_COLOR",
]

#: Panel/window chrome, and the ground for buttons and alternating rows.
WINDOW_COLOR = QColor(80, 80, 80)
#: Text-entry / list backgrounds and tooltips — a step darker than the chrome.
BASE_COLOR = QColor(35, 35, 35)
#: Body text. Deliberately not pure white: full-contrast body text on this
#: ground reads as glare, so white is reserved for selected text.
TEXT_COLOR = QColor(200, 200, 200)
HIGHLIGHT_TEXT_COLOR = QColor(255, 255, 255)
#: Links and selection — the one accent in the palette.
ACCENT_COLOR = QColor(42, 130, 218)


def dark_palette():
    """Build the shared dark palette (no application needed — handy to test)."""
    palette = QPalette()
    palette.setColor(QPalette.Window, WINDOW_COLOR)
    palette.setColor(QPalette.WindowText, TEXT_COLOR)
    palette.setColor(QPalette.Base, BASE_COLOR)
    palette.setColor(QPalette.AlternateBase, WINDOW_COLOR)
    palette.setColor(QPalette.ToolTipBase, BASE_COLOR)
    palette.setColor(QPalette.ToolTipText, TEXT_COLOR)
    palette.setColor(QPalette.Text, TEXT_COLOR)
    palette.setColor(QPalette.Button, WINDOW_COLOR)
    palette.setColor(QPalette.ButtonText, TEXT_COLOR)
    palette.setColor(QPalette.BrightText, Qt.red)
    palette.setColor(QPalette.Link, ACCENT_COLOR)
    palette.setColor(QPalette.Highlight, ACCENT_COLOR)
    palette.setColor(QPalette.HighlightedText, HIGHLIGHT_TEXT_COLOR)
    return palette


#: The light counterpart, role for role. Body text is a dark grey rather than
#: pure black for the same reason the dark palette's is not pure white.
LIGHT_WINDOW_COLOR = QColor(240, 240, 240)
LIGHT_BASE_COLOR = QColor(255, 255, 255)
LIGHT_ALTERNATE_COLOR = QColor(233, 233, 233)
LIGHT_TEXT_COLOR = QColor(30, 30, 30)


def light_palette():
    """Build the shared light palette (no application needed — handy to test)."""
    palette = QPalette()
    palette.setColor(QPalette.Window, LIGHT_WINDOW_COLOR)
    palette.setColor(QPalette.WindowText, LIGHT_TEXT_COLOR)
    palette.setColor(QPalette.Base, LIGHT_BASE_COLOR)
    palette.setColor(QPalette.AlternateBase, LIGHT_ALTERNATE_COLOR)
    palette.setColor(QPalette.ToolTipBase, LIGHT_BASE_COLOR)
    palette.setColor(QPalette.ToolTipText, LIGHT_TEXT_COLOR)
    palette.setColor(QPalette.Text, LIGHT_TEXT_COLOR)
    palette.setColor(QPalette.Button, LIGHT_WINDOW_COLOR)
    palette.setColor(QPalette.ButtonText, LIGHT_TEXT_COLOR)
    palette.setColor(QPalette.BrightText, Qt.red)
    palette.setColor(QPalette.Link, ACCENT_COLOR)
    palette.setColor(QPalette.Highlight, ACCENT_COLOR)
    palette.setColor(QPalette.HighlightedText, HIGHLIGHT_TEXT_COLOR)
    return palette


def palette_for(theme):
    """The palette for a resolved theme name ('light' / 'dark')."""
    return light_palette() if theme == THEME_LIGHT else dark_palette()


@contextlib.contextmanager
def _widgets_kept():
    """Hold Python's garbage collector while Qt changes the look of every widget.

    Qt walks its list of all widgets and sends an event to each one. The collector can
    start inside the Python code that receives such an event (gui/app_events.py). When it
    then frees a closed window that holds the current widget, Qt reads freed memory and
    the app crashes."""
    was_on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_on:
            gc.enable()


def apply_theme(app, setting=THEME_AUTO):
    """Dress ``app`` for `setting` ('auto' / 'light' / 'dark') and say which one
    it settled on, so a caller can tell whether the theme actually changed."""
    # Only ask the OS when the setting does not already decide: detection is a
    # subprocess on macOS and Linux, and the tray re-applies the theme on EVERY
    # menu open (`PolyHost._refresh_theme`, which drops the cache first), so a
    # pinned theme would otherwise pay for an answer that is thrown away.
    detected = None if is_explicit(setting) else detect_os_theme()
    theme = resolve_theme(setting, detected)
    style = control_style(theme)
    with _widgets_kept():
        app.setStyle("Fusion")
        app.setPalette(palette_for(theme))
        # The tray re-applies the theme on every menu open; setting the same
        # sheet again would re-polish every widget for nothing.
        if app.styleSheet() != style:
            app.setStyleSheet(style)
    from polyhost.gui.ui_kit import install_button_width_matching
    install_button_width_matching(app)
    return theme


# Rounded controls. Fusion draws buttons and fields with a 2 px corner and has
# no setting for it, so the corner comes from a style sheet. A sheet that sets
# a border on a widget replaces Fusion's drawing of it entirely, so every state
# (hover, pressed, default, focus, disabled) and the combo and spin box arrows
# are drawn here too. A control inside a table cell stays flat and tight.
# The colours are per theme: the shared palettes leave
# Light/Midlight/Mid/Dark at Qt's light-theme greys, which on the dark theme
# made a hovered button light grey under light text.
CONTROL_RADIUS = 6
_CONTROL_COLOURS = {
    # button, border, hover, pressed, field, disabled text, disabled border
    THEME_LIGHT: ("#fafafa", "#b8b8b8", "#e8e8e8", "#d6d6d6", "#ffffff", "#9a9a9a", "#d4d4d4"),
    THEME_DARK: ("#5e5e5e", "#747474", "#6a6a6a", "#454545", "#232323", "#8c8c8c", "#5c5c5c"),
}
_ARROW_DOWN = "expand_more.svg"
_ARROW_UP = "expand_less.svg"


def control_style(theme=THEME_LIGHT):
    """The application style sheet: rounded buttons, fields, combos and spin boxes."""
    from polyhost.gui.get_icon import icon_path
    from polyhost.gui.ui_kit import px
    r = px(CONTROL_RADIUS)
    down = icon_path(_ARROW_DOWN)
    up = icon_path(_ARROW_UP)
    arrow = px(12)
    button, border, hover, pressed, field, dis_text, dis_border = _CONTROL_COLOURS.get(
        theme, _CONTROL_COLOURS[THEME_LIGHT])
    accent = ACCENT_COLOR.name()
    return f"""
QPushButton {{
    background: {button};
    border: 1px solid {border};
    border-radius: {r}px;
    padding: {px(4)}px {px(12)}px;
    min-height: {px(18)}px;
}}
QPushButton:hover {{ background: {hover}; }}
QPushButton:pressed, QPushButton:checked {{ background: {pressed}; }}
QPushButton:default, QPushButton:focus {{ border-color: {accent}; }}
QPushButton:disabled {{ color: {dis_text}; border-color: {dis_border}; }}

QLineEdit, QComboBox, QAbstractSpinBox {{
    background: {field};
    border: 1px solid {border};
    border-radius: {r}px;
    padding: {px(3)}px {px(6)}px;
    min-height: {px(18)}px;
}}
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus {{ border-color: {accent}; }}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{
    color: {dis_text}; border-color: {dis_border};
}}

QComboBox {{ padding-right: {px(22)}px; }}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: {px(20)}px;
    border: none;
}}
QComboBox::down-arrow {{ image: url("{down}"); width: {arrow}px; height: {arrow}px; }}
/* The open list draws its selected row with these. Without them the row keeps the field's
   background under the white text of a selection. A rule for ::item:selected moves the text. */
QComboBox {{ selection-background-color: {accent}; selection-color: {HIGHLIGHT_TEXT_COLOR.name()}; }}

QAbstractSpinBox {{ padding-right: {px(20)}px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    subcontrol-origin: border;
    width: {px(18)}px;
    border: none;
    background: transparent;
}}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; }}
QAbstractSpinBox::up-arrow {{ image: url("{up}"); width: {arrow}px; height: {arrow}px; }}
QAbstractSpinBox::down-arrow {{ image: url("{down}"); width: {arrow}px; height: {arrow}px; }}

QAbstractItemView QComboBox, QAbstractItemView QAbstractSpinBox, QAbstractItemView QLineEdit {{
    border: none;
    border-radius: 0;
    padding: 0 {px(18)}px 0 {px(4)}px;
    min-height: 0;
}}
"""


def is_dark(palette) -> bool:
    """Whether a palette reads as dark — for the code that has to pick INK to
    draw on it (the glyph-script previews), which cannot ask the theme name
    because a caller may have tweaked a role afterwards."""
    return palette.color(QPalette.Window).lightness() < 128


def apply_dark_palette(app):
    """Switch ``app`` to the Fusion style with the shared dark palette.

    Kept for the dialogs' ``main()`` dev launchers and anything that wants dark
    regardless of the desktop; the apps themselves go through `apply_theme`."""
    palette = dark_palette()
    with _widgets_kept():
        app.setStyle("Fusion")
        app.setPalette(palette)
    return palette
