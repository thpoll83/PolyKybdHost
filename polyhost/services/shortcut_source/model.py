"""The pure half of shortcut discovery: accelerator strings in, HID keys out.

`tools/shortcut_probe.py` imports this, so the probe measures the code the
app runs. No AT-SPI, comtypes or PyQt imports: unit-testable offline, and
`shortcut_probe --selftest` covers both backends' formats anywhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Pure parsing -- no AT-SPI import needed, so --selftest runs anywhere.
# ---------------------------------------------------------------------------

# GTK accelerator modifier tokens -> QMK modifier bit. The keyboard folds
# right modifiers onto left (fill_overlay.c overlay_mod_variant), so one
# nibble: bit0 Ctrl, bit1 Shift, bit2 Alt, bit3 GUI.
MOD_CTRL, MOD_SHIFT, MOD_ALT, MOD_GUI = 0x01, 0x02, 0x04, 0x08

MOD_TOKENS = {
    "control": MOD_CTRL, "ctrl": MOD_CTRL, "primary": MOD_CTRL, "ctl": MOD_CTRL,
    "shift": MOD_SHIFT, "shft": MOD_SHIFT,
    "alt": MOD_ALT, "mod1": MOD_ALT,
    "super": MOD_GUI, "meta": MOD_GUI, "hyper": MOD_GUI, "mod4": MOD_GUI, "win": MOD_GUI,
    # Deliberately mapped to nothing -- present in accel strings, not a PolyKybd variant.
    "mod2": 0, "mod3": 0, "mod5": 0, "lock": 0, "release": 0,
}

MOD_NAMES = ((MOD_CTRL, "Ctrl"), (MOD_SHIFT, "Shift"), (MOD_ALT, "Alt"), (MOD_GUI, "GUI"))

# X11 keysym name -> USB HID usage id, restricted to what the keycaps can draw.
# The displayable set is copy_overlay_to_buffer()'s: 0x04..0x53, 0x64..0x65,
# 0xE0..0xE7 -- letters, digits, punctuation, F1-F12, nav cluster, keypad.
KEYSYM_TO_HID: dict[str, int] = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    KEYSYM_TO_HID[_c] = 0x04 + _i
for _i, _c in enumerate("1234567890"):
    KEYSYM_TO_HID[_c] = 0x1E + _i
KEYSYM_TO_HID.update({
    "Return": 0x28, "Escape": 0x29, "BackSpace": 0x2A, "Tab": 0x2B, "space": 0x2C,
    "minus": 0x2D, "equal": 0x2E, "bracketleft": 0x2F, "bracketright": 0x30,
    "backslash": 0x31, "semicolon": 0x33, "apostrophe": 0x34, "grave": 0x35,
    "comma": 0x36, "period": 0x37, "slash": 0x38,
    "Print": 0x46, "Scroll_Lock": 0x47, "Pause": 0x48,
    "Insert": 0x49, "Home": 0x4A, "Prior": 0x4B, "Page_Up": 0x4B,
    "Delete": 0x4C, "End": 0x4D, "Next": 0x4E, "Page_Down": 0x4E,
    "Right": 0x4F, "Left": 0x50, "Down": 0x51, "Up": 0x52, "Num_Lock": 0x53,
    "less": 0x64, "Menu": 0x65,
})
for _i in range(1, 13):
    KEYSYM_TO_HID[f"F{_i}"] = 0x3A + _i - 1
# Shifted punctuation names: an accel string may spell the produced character.
KEYSYM_TO_HID.update({
    "plus": 0x2E, "underscore": 0x2D, "braceleft": 0x2F, "braceright": 0x30,
    "bar": 0x31, "colon": 0x33, "quotedbl": 0x34, "asciitilde": 0x35,
    "question": 0x38, "exclam": 0x1E, "at": 0x1F, "numbersign": 0x20,
    "dollar": 0x21, "percent": 0x22, "asciicircum": 0x23, "ampersand": 0x24,
    "asterisk": 0x25, "parenleft": 0x26, "parenright": 0x27,
})


def displayable_hid(usage: int | None) -> bool:
    """True when the keyboard has an overlay slot for this HID usage.

    Mirrors copy_overlay_to_buffer() (poly_keymap.c): 0x04..0x53 -> slots 0..79,
    0x64..0x65 -> 80..81, 0xE0..0xE7 -> 82..89.
    """
    if usage is None:
        return False
    return 0x04 <= usage <= 0x53 or 0x64 <= usage <= 0x65 or 0xE0 <= usage <= 0xE7


def pick_binding(raw: str, role: str = "", name: str = "",
                 parent_role: str = "") -> tuple[str | None, str]:
    """Choose the usable accelerator out of an AT-SPI keybinding string.

    GTK returns up to three ';'-delimited parts:
      1. the binding usable only while the object is posted (a menu mnemonic),
      2. the full sequence that posts the menu AND activates the item,
      3. the direct shortcut, which invokes the action with no menu posted.

    Part 3 wins. When empty the item has only a menu path (mousepad: 35 of 67,
    'm;<Alt>f:m;'); part 2 is then a traversal, ruled out by its ':'.

    Fallback: a single chord without ':' on a `menu` role (a top-level menubar
    item, '<Alt>f;<Alt>f;', one press).

    ROLE IS REQUIRED: GtkPopover buttons carry the same shape ('<Alt>s' on a
    `push button`), but it is a mnemonic. Without the role gate gedit reported
    13 such "shortcuts" while its real accelerators are absent from the tree.

    Qt uses another shape: `_pick_qt_binding` (takes `name` and `parent_role`;
    the GTK path ignores both).

    Returns (accel_text, kind) where kind is "accelerator" or "menu".
    """
    if not raw:
        return None, ""
    if ";" not in raw and "<" not in raw:
        return _pick_qt_binding(raw, role, name, parent_role)
    parts = [p.strip() for p in raw.split(";")]
    if len(parts) >= 3 and parts[2]:
        return parts[2], "accelerator"
    if role == "menu":
        for part in parts[:2]:
            if part and "<" in part and ":" not in part:
                return part, "menu"
    return None, ""


# Qt's mnemonic as GetKeyBinding reports it: Alt plus one letter or digit.
_QT_MNEMONIC = re.compile(r"^alt\+(\w)$", re.IGNORECASE)


def _pick_qt_binding(raw: str, role: str, name: str,
                     parent_role: str) -> tuple[str | None, str]:
    """The Qt half of `pick_binding`: ONE display string, 'Ctrl+N'.

    Qt has no ';' fields: an item reports its shortcut ('Close' -> 'Ctrl+W') or,
    without one, its MNEMONIC ('Open Recent' -> 'Alt+R').

    Three filters, each against a measured false positive:
      * menu-item roles only (combo boxes report 'Down', buttons a mnemonic);
      * no key SEQUENCE ('Ctrl+T, O' is two presses);
      * Alt + a character in the label is the mnemonic: kept as kind "menu" on
        a top-level menubar item (one press, like GTK's '<Alt>f;<Alt>f;'),
        dropped elsewhere.

    ⚠️ This can drop a REAL Alt+letter shortcut whose letter is in its label;
    accepted.
    """
    text = raw.strip()
    if not text or "menu item" not in role:
        return None, ""
    if ", " in text:
        return None, ""
    m = _QT_MNEMONIC.match(text)
    if m and m.group(1).lower() in name.lower():
        if parent_role == "menu bar":
            return text, "menu"
        return None, ""
    return text, "accelerator"


@dataclass
class Accel:
    mods: int
    keysym: str
    hid: int | None

    @property
    def displayable(self) -> bool:
        return displayable_hid(self.hid)

    def pretty(self) -> str:
        names = [n for bit, n in MOD_NAMES if self.mods & bit]
        return "+".join(names + [self.keysym])


# WAI-ARIA key names (the W3C UI Events `key` values) -> X keysym name, for the
# keys the keycaps can draw. GTK 4.22 reports shortcuts over AT-SPI in this
# spelling; mapping it back onto the X names keeps KEYSYM_TO_HID the one table.
ARIA_KEY_TO_KEYSYM = {
    "Enter": "Return", "Escape": "Escape", "Backspace": "BackSpace",
    "Tab": "Tab", "Space": "space",
    "PrintScreen": "Print", "ScrollLock": "Scroll_Lock", "Pause": "Pause",
    "Insert": "Insert", "Home": "Home", "PageUp": "Page_Up",
    "Delete": "Delete", "End": "End", "PageDown": "Page_Down",
    "ArrowRight": "Right", "ArrowLeft": "Left", "ArrowDown": "Down",
    "ArrowUp": "Up", "NumLock": "Num_Lock", "ContextMenu": "Menu",
}

# A printable key arrives in the ARIA form as the character itself ("S", "+",
# "/"). Letters and digits are their own keysym; punctuation needs its name.
ARIA_CHAR_TO_KEYSYM = {
    "-": "minus", "=": "equal", "[": "bracketleft", "]": "bracketright",
    "\\": "backslash", ";": "semicolon", "'": "apostrophe", "`": "grave",
    ",": "comma", ".": "period", "/": "slash", "<": "less",
    "+": "plus", "_": "underscore", "{": "braceleft", "}": "braceright",
    "|": "bar", ":": "colon", '"': "quotedbl", "~": "asciitilde",
    "?": "question", "!": "exclam", "@": "at", "#": "numbersign",
    "$": "dollar", "%": "percent", "^": "asciicircum", "&": "ampersand",
    "*": "asterisk", "(": "parenleft", ")": "parenright",
}


def aria_key_to_keysym(name: str) -> str:
    """The X keysym name for one ARIA key value; unknown names pass through."""
    if name in ARIA_KEY_TO_KEYSYM:
        return ARIA_KEY_TO_KEYSYM[name]
    if len(name) == 1:
        if name.isalnum():
            return name.lower()
        return ARIA_CHAR_TO_KEYSYM.get(name, name)
    return name


def parse_aria_accel(text: str) -> Accel | None:
    """Parse a WAI-ARIA `aria-keyshortcuts` value such as 'Control+Shift+S'.

    GTK >= 4.22 returns this from AT-SPI `GetKeyBinding` (GTK commit 9925f7b3);
    4.18-4.20 sent '<Control>s', older GTK4 '<VoidSymbol>' for everything.

    The first of several space-separated shortcuts is used. 'Control++' is Ctrl
    and '+'.
    """
    words = (text or "").split()
    if not words:
        return None
    first = words[0]
    if first.endswith("++"):
        head, key = first[:-2], "+"
    elif first == "+":
        head, key = "", "+"
    else:
        head, _, key = first.rpartition("+")
    if not key:
        return None
    mods = 0
    for token in filter(None, head.split("+")):
        token = token.lower()
        if token not in MOD_TOKENS:
            return None
        mods |= MOD_TOKENS[token]
    if key.lower() in MOD_TOKENS:
        # 'Control+Shift' names no key, the same as a bare '<Control>'.
        return None
    keysym = aria_key_to_keysym(key)
    return Accel(mods=mods, keysym=keysym, hid=KEYSYM_TO_HID.get(keysym))


def parse_accel(text: str) -> Accel | None:
    """Parse a GTK accelerator string such as '<Control><Shift>s' into (mods, key).

    Also accepts the WAI-ARIA spelling (see `parse_aria_accel`). Returns None
    when no key is left after the modifiers.
    """
    if not text:
        return None
    stripped = text.strip()
    accel = _parse_x_or_aria(stripped)
    if not stripped.startswith("<") and (accel is None or accel.hid is None):
        # Qt names keys the way Windows does ('Ctrl+PgDown', 'Del', and
        # localized 'Strg+S'), so the UIA display-string parser reads it.
        display = parse_win_accel(stripped)
        if display is not None and display.hid is not None:
            return display
    return accel


def _parse_x_or_aria(stripped: str) -> Accel | None:
    if not stripped.startswith("<") and (
            "+" in stripped or stripped in ARIA_KEY_TO_KEYSYM):
        return parse_aria_accel(stripped)
    mods = 0
    rest = stripped
    while rest.startswith("<"):
        close = rest.find(">")
        if close < 0:
            return None
        token = rest[1:close].strip().lower()
        if token not in MOD_TOKENS:
            return None
        mods |= MOD_TOKENS[token]
        rest = rest[close + 1:].strip()
    if not rest:
        return None
    # A single letter arrives upper- or lower-case depending on toolkit; the HID
    # usage is the same key either way, and Shift is already carried in `mods`.
    keysym = rest
    hid = KEYSYM_TO_HID.get(keysym)
    if hid is None and len(keysym) == 1:
        hid = KEYSYM_TO_HID.get(keysym.lower())
    return Accel(mods=mods, keysym=keysym, hid=hid)


@dataclass
class Shortcut:
    label: str
    role: str
    accel: str
    mods: int
    keysym: str
    hid: int | None
    displayable: bool
    kind: str = "accelerator"
    icon: int | None = None
    icon_name: str = ""
    icon_concept: str = ""
    icon_rule: str = ""
    icon_confidence: float = 0.0
    path: list[str] = field(default_factory=list)
    raw: str = ""

# ---------------------------------------------------------------------------
# Windows backend (UI Automation)
# ---------------------------------------------------------------------------
#
# Differences from AT-SPI:
#
#  1. AcceleratorKey is an app-authored, localized DISPLAY STRING
#     ("Strg+Umschalt+S"), so parsing is a heuristic.
#  2. Not limited to menus: toolbar, split button and ribbon controls too.
#  3. Every property read is cross-process, so the subtree is fetched with ONE
#     FindAllBuildCache() and read from the cache.

# Property ids from UIAutomationClient.h. Read via GetCachedPropertyValue rather
# than the generated Cached* accessors, whose availability depends on the typelib
# comtypes happens to generate on the machine.
UIA_PROP_PROCESS_ID = 30002
UIA_PROP_CONTROL_TYPE = 30003
UIA_PROP_NAME = 30005
UIA_PROP_ACCELERATOR = 30006
UIA_PROP_ACCESS_KEY = 30007
UIA_PROP_CLASS_NAME = 30012

TREESCOPE_SUBTREE = 7

UIA_CONTROL_TYPES = {
    50000: "button", 50001: "calendar", 50002: "check box", 50003: "combo box",
    50004: "edit", 50005: "hyperlink", 50006: "image", 50007: "list item",
    50008: "list", 50009: "menu", 50010: "menu bar", 50011: "menu item",
    50012: "progress bar", 50013: "radio button", 50014: "scroll bar",
    50015: "slider", 50016: "spinner", 50017: "status bar", 50018: "tab",
    50019: "tab item", 50020: "text", 50021: "tool bar", 50022: "tool tip",
    50023: "tree", 50024: "tree item", 50025: "custom", 50026: "group",
    50027: "thumb", 50028: "data grid", 50029: "data item", 50030: "document",
    50031: "split button", 50032: "window", 50033: "pane", 50034: "header",
    50035: "header item", 50036: "table", 50037: "title bar", 50038: "separator",
}

# Control types whose AccessKey is a real one-press binding rather than a
# mnemonic that needs its container already open. Same gate as the AT-SPI
# `role == "menu"` rule, and for the same reason -- see pick_binding().
UIA_MENU_TYPES = {50009, 50010, 50011}

# Modifier names as Windows applications spell them, lower-cased. Longest match
# wins, so "alt gr" is tried before "alt".
WIN_MOD_TOKENS = {
    "ctrl": MOD_CTRL, "control": MOD_CTRL, "ctl": MOD_CTRL,
    "strg": MOD_CTRL,            # de
    "ctrl droite": MOD_CTRL,     # fr
    "shift": MOD_SHIFT, "shft": MOD_SHIFT,
    "umschalt": MOD_SHIFT,       # de
    "maj": MOD_SHIFT,            # fr
    "mayus": MOD_SHIFT, "mayús": MOD_SHIFT,   # es
    "maiusc": MOD_SHIFT,         # it
    "skift": MOD_SHIFT,          # da/no/sv
    "alt": MOD_ALT,
    "win": MOD_GUI, "windows": MOD_GUI, "super": MOD_GUI, "meta": MOD_GUI,
    # AltGr IS Ctrl+Alt on Windows, so it decodes to both bits.
    "alt gr": MOD_CTRL | MOD_ALT, "altgr": MOD_CTRL | MOD_ALT,
    "alt graph": MOD_CTRL | MOD_ALT,
}

WIN_SEPARATORS = "+-"

# Windows key display names -> HID usage. Localized spellings are included where
# they are common; an unknown name simply yields no HID id and is reported as
# undisplayable rather than guessed at.
WINKEY_TO_HID: dict[str, int] = {}
for _i, _c in enumerate("abcdefghijklmnopqrstuvwxyz"):
    WINKEY_TO_HID[_c] = 0x04 + _i
for _i, _c in enumerate("1234567890"):
    WINKEY_TO_HID[_c] = 0x1E + _i
for _i in range(1, 13):
    WINKEY_TO_HID[f"f{_i}"] = 0x3A + _i - 1
WINKEY_TO_HID.update({
    "enter": 0x28, "return": 0x28, "eingabe": 0x28, "entrar": 0x28,
    "esc": 0x29, "escape": 0x29, "echap": 0x29,
    "backspace": 0x2A, "bksp": 0x2A, "back": 0x2A, "rücktaste": 0x2A,
    "tab": 0x2B, "tabulator": 0x2B,
    "space": 0x2C, "spacebar": 0x2C, "leertaste": 0x2C, "espace": 0x2C,
    "-": 0x2D, "minus": 0x2D, "_": 0x2D,
    "=": 0x2E, "+": 0x2E, "plus": 0x2E,
    "[": 0x2F, "]": 0x30, "\\": 0x31, ";": 0x33, "'": 0x34, "`": 0x35,
    ",": 0x36, "comma": 0x36, ".": 0x37, "period": 0x37,
    "/": 0x38, "slash": 0x38,
    "prtscn": 0x46, "print screen": 0x46, "printscreen": 0x46, "druck": 0x46,
    "scroll lock": 0x47, "rollen": 0x47,
    "pause": 0x48, "break": 0x48,
    "ins": 0x49, "insert": 0x49, "einfg": 0x49,
    "home": 0x4A, "pos1": 0x4A,
    "pgup": 0x4B, "page up": 0x4B, "pageup": 0x4B, "bild auf": 0x4B,
    "del": 0x4C, "delete": 0x4C, "entf": 0x4C, "suppr": 0x4C,
    "end": 0x4D, "ende": 0x4D, "fin": 0x4D,
    "pgdn": 0x4E, "pgdown": 0x4E, "page down": 0x4E, "pagedown": 0x4E, "bild ab": 0x4E,
    "right": 0x4F, "→": 0x4F, "rechts": 0x4F,
    "left": 0x50, "←": 0x50, "links": 0x50,
    "down": 0x51, "↓": 0x51, "unten": 0x51,
    "up": 0x52, "↑": 0x52, "oben": 0x52,
    "num lock": 0x53, "numlock": 0x53,
    "menu": 0x65, "apps": 0x65,
    # Shifted punctuation, spelled as the produced character. Word's Shrink/Grow
    # Font are Ctrl+Shift+< and Ctrl+Shift+>, which land on the comma/period keys.
    "<": 0x36, ">": 0x37, "?": 0x38, ":": 0x33, '"': 0x34, "~": 0x35,
    "{": 0x2F, "}": 0x30, "|": 0x31, "!": 0x1E, "@": 0x1F, "#": 0x20,
    "$": 0x21, "%": 0x22, "^": 0x23, "&": 0x24, "*": 0x25, "(": 0x26, ")": 0x27,
})

_WIN_MODS_BY_LEN = sorted(WIN_MOD_TOKENS, key=len, reverse=True)


def parse_win_accel(text: str) -> Accel | None:
    """Parse a Windows UIA AcceleratorKey display string such as 'Ctrl+Shift+S'.

    Consumes known modifier tokens from the left; the rest is the key. Splitting
    on '+' would lose the key in 'Ctrl++' (zoom in).

    An unrecognised modifier refuses the whole string: 'Strg+S' as one bare key
    would be worse than nothing.
    """
    if not text:
        return None
    # A comma separates an Office KEYTIP SEQUENCE ("Alt, H, Z N") or ALTERNATE
    # accelerators ("Ctrl+Alt+C, Alt+Ctrl+V"). The first segment gives the first
    # chord, or a bare "Alt" that the guard below refuses (a traversal is not a
    # shortcut). KeyTips were 19 of 32 (Word) and 22 of 30 (Excel).
    rest = text.split(",")[0].strip()
    if not rest:
        return None
    mods = 0
    matched_any = True
    while matched_any and rest:
        matched_any = False
        low = rest.lower()
        for token in _WIN_MODS_BY_LEN:
            if not low.startswith(token):
                continue
            after = rest[len(token):]
            if after[:1] in WIN_SEPARATORS and len(after) > 1:
                mods |= WIN_MOD_TOKENS[token]
                rest = after[1:].strip()
                matched_any = True
                break
    if not rest:
        return None
    key = rest.strip()
    # "Ctrl+Alt" -- the leftover is itself a modifier, so there is no key.
    if key.lower() in WIN_MOD_TOKENS:
        return None
    # "Ctrl+" -- trailing separator, nothing after it. Length guards the case
    # where the key IS the separator, which "Ctrl++" (zoom in) really is.
    if len(key) > 1 and key[-1] in WIN_SEPARATORS:
        return None
    # A leftover that still looks like "Word+Word" carries a modifier this table
    # does not know -- most likely a localization. Refuse it.
    if len(key) > 1 and any(sep in key[:-1] for sep in WIN_SEPARATORS) and " " not in key:
        head = key.split("+")[0].split("-")[0]
        if head and head.lower() not in WINKEY_TO_HID:
            return None
    low = key.lower()
    hid = WINKEY_TO_HID.get(low)
    return Accel(mods=mods, keysym=key, hid=hid)


# Chords the WINDOW MANAGER owns on every window. UIA reports them like app
# shortcuts (the system menu is hosted by the app). Calculator and Photos
# reported `Alt+Space 'System'` as their only shortcut;
# dropping them makes the harvested count true.
#
# ⚠️ Keyed on the CHORD, never the localized label ("Systemmenü").
#
# ⚠️ Safe to drop: Windows intercepts these before the app. The bare "Space"
# of an open system menu is caught by `pick_win_binding`'s mnemonic rule.
WINDOW_MANAGER_CHORDS = frozenset({
    (MOD_ALT, "space"),   # the system menu
    (MOD_ALT, "f4"),      # close window
})


def is_window_manager_chord(mods: int, keysym: str) -> bool:
    """True for a chord the OS owns on every window — see WINDOW_MANAGER_CHORDS."""
    return (mods, (keysym or "").lower()) in WINDOW_MANAGER_CHORDS


def pick_win_binding(accelerator: str, access_key: str,
                     control_type: int) -> tuple[str | None, str]:
    """Choose between an element's AcceleratorKey and its AccessKey.

    AcceleratorKey always wins. AccessKey is a mnemonic, a one-press binding
    only on a menu-ish control (the same role rule as AT-SPI).
    """
    if accelerator and accelerator.strip():
        return accelerator.strip(), "accelerator"
    if access_key and access_key.strip() and control_type in UIA_MENU_TYPES:
        return access_key.strip(), "menu"
    return None, ""


# ---------------------------------------------------------------------------
# macOS backend (Accessibility API)
# ---------------------------------------------------------------------------
#
# AX returns a STRUCTURED binding (character + modifier mask), so nothing is
# parsed or localized. Three traps, each producing a WRONG keycap:
#
#  1. ⚠️ **Command is IMPLIED; bit 3 means its ABSENCE.** In Carbon's
#     `kMenu*Modifier` set `kMenuNoCommandModifier` (0x08) removes Command, so
#     mask 0 is ⌘ alone.
#
#  2. ⚠️ **Menus DISPLAY the letter in upper case**: `AXMenuItemCmdChar` is
#     "S" for ⌘S and ⇧⌘S alike. Shift comes from the MASK only.
#
#  3. ⚠️ **`AXMenuItemCmdVirtualKey` 0 is a real key** (`kVK_ANSI_A`): test with
#     `is None`.
#
# NOT handled: `AXMenuItemCmdGlyph` (Carbon-era). Its `kMenu*Glyph` constants
# are unverified, and a wrong number draws a wrong icon. `parse_mac_accel`
# accepts and ignores it; add it once tested on a Mac.

# Carbon `kMenu*Modifier`, from Menus.h. Note 0x08 is an INVERTED flag; see (1).
MAC_MOD_SHIFT = 0x01
MAC_MOD_OPTION = 0x02
MAC_MOD_CONTROL = 0x04
MAC_MOD_NO_COMMAND = 0x08

# AppKit's function-key constants live in the Unicode private use area, and they
# are what `AXMenuItemCmdChar` carries for an arrow or an F-key -- Cocoa stores
# the key equivalent as a character, so there is no virtual key to read. Only
# the ones a keycap can draw are listed; anything else yields no HID id and is
# reported undisplayable rather than guessed at.
#: The Unicode Private Use Area. A codepoint in here has no agreed meaning, so
#: it is never a legend a keycap could draw and never a `KEYSYM_TO_HID` key --
#: Cocoa uses the top of it for the function keys the tables below do not cover.
PRIVATE_USE_FIRST = 0xE000
PRIVATE_USE_LAST = 0xF8FF

MAC_FUNCTION_KEY_TO_HID: dict[int, tuple[str, int]] = {
    0xF700: ("Up", 0x52), 0xF701: ("Down", 0x51),
    0xF702: ("Left", 0x50), 0xF703: ("Right", 0x4F),
    0xF727: ("Insert", 0x49), 0xF728: ("Delete", 0x4C),
    0xF729: ("Home", 0x4A), 0xF72B: ("End", 0x4D),
    0xF72C: ("PageUp", 0x4B), 0xF72D: ("PageDown", 0x4E),
    0xF72E: ("Print", 0x46), 0xF72F: ("ScrollLock", 0x47),
    0xF730: ("Pause", 0x48),
}
for _i in range(1, 13):                       # NSF1FunctionKey == 0xF704
    MAC_FUNCTION_KEY_TO_HID[0xF704 + _i - 1] = (f"F{_i}", 0x3A + _i - 1)

# The literal control characters Cocoa uses for the keys that have one.
MAC_CONTROL_CHAR_TO_HID: dict[int, tuple[str, int]] = {
    0x08: ("BackSpace", 0x2A),   # ⌫ as some apps spell it
    0x09: ("Tab", 0x2B),
    0x0D: ("Return", 0x28),
    0x1B: ("Escape", 0x29),
    0x7F: ("BackSpace", 0x2A),   # NSDeleteCharacter -- the ⌫ key, not ⌦
}

# Carbon virtual keycodes (`kVK_*`, HIToolbox/Events.h) -> (display name, HID).
#
# ⚠️ POSITIONAL like HID usages: layout-independent. The `AXMenuItemCmdChar`
# path is character-based (right for a letter); neither replaces the other.
MAC_VIRTUAL_KEY_TO_HID: dict[int, tuple[str, int]] = {}
for _vk, _c in ((0x00, "a"), (0x0B, "b"), (0x08, "c"), (0x02, "d"), (0x0E, "e"),
                (0x03, "f"), (0x05, "g"), (0x04, "h"), (0x22, "i"), (0x26, "j"),
                (0x28, "k"), (0x25, "l"), (0x2E, "m"), (0x2D, "n"), (0x1F, "o"),
                (0x23, "p"), (0x0C, "q"), (0x0F, "r"), (0x01, "s"), (0x11, "t"),
                (0x20, "u"), (0x09, "v"), (0x0D, "w"), (0x07, "x"), (0x10, "y"),
                (0x06, "z")):
    MAC_VIRTUAL_KEY_TO_HID[_vk] = (_c, KEYSYM_TO_HID[_c])
for _vk, _c in ((0x1D, "0"), (0x12, "1"), (0x13, "2"), (0x14, "3"), (0x15, "4"),
                (0x17, "5"), (0x16, "6"), (0x1A, "7"), (0x1C, "8"), (0x19, "9")):
    MAC_VIRTUAL_KEY_TO_HID[_vk] = (_c, KEYSYM_TO_HID[_c])
for _vk, _i in ((0x7A, 1), (0x78, 2), (0x63, 3), (0x76, 4), (0x60, 5), (0x61, 6),
                (0x62, 7), (0x64, 8), (0x65, 9), (0x6D, 10), (0x67, 11), (0x6F, 12)):
    MAC_VIRTUAL_KEY_TO_HID[_vk] = (f"F{_i}", 0x3A + _i - 1)
MAC_VIRTUAL_KEY_TO_HID.update({
    0x18: ("equal", 0x2E), 0x1B: ("minus", 0x2D),
    0x1E: ("bracketright", 0x30), 0x21: ("bracketleft", 0x2F),
    0x27: ("apostrophe", 0x34), 0x29: ("semicolon", 0x33),
    0x2A: ("backslash", 0x31), 0x2B: ("comma", 0x36),
    0x2C: ("slash", 0x38), 0x2F: ("period", 0x37), 0x32: ("grave", 0x35),
    0x24: ("Return", 0x28), 0x30: ("Tab", 0x2B), 0x31: ("space", 0x2C),
    0x33: ("BackSpace", 0x2A), 0x35: ("Escape", 0x29),
    0x73: ("Home", 0x4A), 0x74: ("PageUp", 0x4B), 0x75: ("Delete", 0x4C),
    0x77: ("End", 0x4D), 0x79: ("PageDown", 0x4E),
    0x7B: ("Left", 0x50), 0x7C: ("Right", 0x4F),
    0x7D: ("Down", 0x51), 0x7E: ("Up", 0x52),
})


def mac_mods_to_qmk(mask: int) -> int:
    """Carbon `kMenu*Modifier` mask -> the L/R-folded QMK nibble.

    ⚠️ `kMenuNoCommandModifier` (0x08) SET means ⌘ is absent, so mask 0 is ⌘
    alone. See (1) in the section header.
    """
    mods = 0
    if mask & MAC_MOD_SHIFT:
        mods |= MOD_SHIFT
    if mask & MAC_MOD_OPTION:
        mods |= MOD_ALT
    if mask & MAC_MOD_CONTROL:
        mods |= MOD_CTRL
    if not mask & MAC_MOD_NO_COMMAND:
        mods |= MOD_GUI
    return mods


def parse_mac_accel(cmd_char: str = "", virtual_key: int | None = None,
                    modifiers: int | None = None,
                    glyph: int | None = None) -> Accel | None:
    """An AX menu item's key equivalent -> (mods, key), or None when it has none.

    `cmd_char`: `AXMenuItemCmdChar`, `virtual_key`: `AXMenuItemCmdVirtualKey`,
    `modifiers`: `AXMenuItemCmdModifiers`. `glyph` is IGNORED (see the section
    header).

    The character wins (it is what the menu tells the user to press); the
    virtual key is the fallback.
    """
    name = ""
    hid: int | None = None
    char = cmd_char or ""
    if char:
        code = ord(char[0])
        if code in MAC_FUNCTION_KEY_TO_HID:
            name, hid = MAC_FUNCTION_KEY_TO_HID[code]
        elif code in MAC_CONTROL_CHAR_TO_HID:
            name, hid = MAC_CONTROL_CHAR_TO_HID[code]
        elif code == 0x20:
            name, hid = "space", 0x2C
        elif code > 0x20 and not (PRIVATE_USE_FIRST <= code <= PRIVATE_USE_LAST):
            # ⚠️ Case is DISPLAY, never Shift -- see (2). The HID usage is the
            # same key either way, and Shift rides in the mask.
            name = char[0]
            hid = KEYSYM_TO_HID.get(name) or KEYSYM_TO_HID.get(name.lower())
        # ⚠️ An UNMAPPED private-use character must fall through to the virtual key.
        # Cocoa's function-key codes are in the PUA and only 25 are mapped; others
        # used to become the keysym, which set `name` and skipped the fallback below.
    if hid is None and not name and virtual_key is not None:
        entry = MAC_VIRTUAL_KEY_TO_HID.get(int(virtual_key))
        if entry is not None:
            name, hid = entry
        else:
            name = "vk%02X" % int(virtual_key)
    if not name:
        return None
    return Accel(mods=mac_mods_to_qmk(int(modifiers or 0)), keysym=name, hid=hid)
