"""Render the keycap the KEYBOARD draws, for any keycode, for the layout editor.

The firmware composes every keycap except macros. This module drives two models
of it rather than reimplementing them:

- `tools/oled_preview.py` -- the language LUT (`lang/lut/*.yaml`), mirroring
  `render_key()` in `keys_com/render_key.c`, including shift and AltGr previews.
- `tools/lang_demo.py` -- `keycode_helper.c`'s static-text switch: modifiers,
  arrows, Esc/Tab/Enter, layer keys, custom PolyKybd keycodes.

Their data ships with the host (`scripts/export_preview_data.py` -> `res/preview/`,
loaded by `polyhost.services.preview_data`), so the previews do not depend on a
firmware clone that may be out of date.

⚠️ A firmware checkout is used only when strictly NEWER
(`preview_data.choose_source`). It reads `lang/lut/*.yaml` with PyYAML (an older
checkout has `lang_lut.xlsx` and needs `openpyxl`).

⚠️ This is a PYTHON MODEL of the C and can drift. When a legend looks wrong, check
the firmware source before believing the picture.
"""

from __future__ import annotations

import logging
import os
import pathlib
import re
import sys

from PyQt5.QtGui import QImage

from polyhost.device.keys import KeyCode
from polyhost.i18n import _, _f, N_
from polyhost.services import lang_legends
from polyhost.services import macro_label as ml
from polyhost.services import macro_look as mkl
from polyhost.services import preview_data as pdata
from polyhost.services import status_screen as ss
from polyhost.services import user_lang_outputs
from polyhost.gui.layout_dialog import qmk_keycode_helper as qh
from polyhost.util.fw_checkout import checkout_dir, font_dir, fw_file

# The editor's tile shows the resting legend, so no modifier is held.
DEFAULT_LANG = "en-US"
KC_TRANSPARENT = 0x0001
KC_NO = 0x0000

# Which display-list ops the renderer can follow is answered by
# `oled_preview.Renderer.unsupported_ops`, not by a list here. The rest need a
# primitive the model lacks (rounded rect, rotated glyph, absolute position);
# refusing them is better than drawing a legend missing its frame or badge.


# QMK's keyboard/user keycode anchors (quantum/keycodes.h). The firmware's enums are
# `KC_LANG = QK_KB_0, ...` and `KCL_ENUS = QK_USER_0, ...`, so a member's value is its
# anchor plus its position.
_KEYCODE_ANCHORS = {"QK_KB_0": 0x7E00, "QK_USER_0": 0x7E40}
_ENUM_RE = re.compile(r"enum\s+\w+\s*\{(.*?)\n\};", re.S)


def parse_custom_keycodes(header: str) -> dict:
    """`keycode_helper.h`'s enums -> {value: name}.

    QMK's keycode table does not name PolyKybd's own keycodes (`KC_BASE`,
    `KC_EDEN`, the settings layer), so the preview needs these names.

    ⚠️ Parsed positionally: an explicit `= something` other than a known anchor
    (`= QK_KB_0`, `= QK_USER_0`) would shift every later name, so an unknown
    initialiser abandons the rest of that enum.
    """
    out, text = {}, _strip_c_comments(header)
    for body in _ENUM_RE.findall(text):
        value = None
        for member in body.split(","):
            member = member.strip()
            if not member:
                continue
            if "=" in member:
                name, _, init = (x.strip() for x in member.partition("="))
                resolved = _resolve_init(init, _KEYCODE_ANCHORS, out)
                if resolved is None:
                    break          # unknown initialiser: the rest would be a guess
                value = resolved
            else:
                name = member
                if value is None:
                    break          # enum with no anchor we understand
                value += 1
            if name.isidentifier():
                out[value] = name
    return out


# ⚠️ `parse_function_macros` / `expand_function_macros` are in `oled_preview`,
# beside the glyph loader that also needs them (`ICON_CONTEXT_MENU` calls
# HINT_MOVE/HINT_ROT). Reached through `self._op`; do not copy them here.


def _resolve_init(init: str, anchors: dict, seen: dict):
    """An enum initialiser -> its value, or None if we cannot be sure.

    Handles an anchor (`QK_KB_0`), an integer, and `<earlier member> + <n>`
    (`KC_EMJ_PAGE_PREV = KC_EMJ_CAT_BASE + 12`).
    """
    init = init.strip()
    if init in anchors:
        return anchors[init]
    by_name = {n: v for v, n in seen.items()}
    m = re.fullmatch(r"(\w+)\s*\+\s*(\d+)", init)
    if m and m.group(1) in by_name:
        return by_name[m.group(1)] + int(m.group(2))
    if init in by_name:
        return by_name[init]
    try:
        return int(init, 0)
    except ValueError:
        return None


def _read(base: str, name: str) -> str:
    """Read a firmware source file. Closes it -- the bare `open(...).read()` this
    replaced leaked a handle per load."""
    with open(fw_file(base, name), encoding="utf-8") as fh:
        return fh.read()


def _strip_c_comments(s: str) -> str:
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    return re.sub(r"//[^\n]*", "", s)


def _tools_dir() -> str:
    """<repo>/tools -- four levels up from polyhost/gui/layout_dialog/<this file>.

    ⚠️ layout_dialog -> gui -> polyhost -> repo. Three levels gives
    `polyhost/tools`, and the import fails like a machine with no checkout.
    """
    here = os.path.abspath(__file__)
    for _level in range(4):
        here = os.path.dirname(here)
    return os.path.join(here, "tools")


def _checkout_dir() -> str:
    """<fw>/keyboards/polykybd beside this repo, or "" when there is none.

    From `util/fw_checkout.checkout_dir()`, which `macro_label.default_font_dir()` uses
    too. A test without a checkout must patch `checkout_dir` in this module as well.
    """
    try:
        pk = checkout_dir()
    except Exception:
        return ""
    return pk if os.path.isdir(pk) else ""


_FW_VERSION_RE = re.compile(r'#define\s+FW_VERSION\s+"([^"]+)"')


def _checkout_version(pk: str) -> str:
    """The checkout's FW_VERSION, for the source comparison. "" if unreadable --
    which sorts oldest, so an unparseable tree never beats the shipped export."""
    try:
        with open(os.path.join(pk, "config.h"), encoding="utf-8",
                  errors="ignore") as fh:
            m = _FW_VERSION_RE.search(fh.read())
        return m.group(1) if m else ""
    except OSError:
        return ""


def _status_faces_from(pool, mid, small, tiny):
    """The faces `services.status_screen` draws the status panel with.

    IconsFont and the World face are found by COVERAGE (plane-16 PUA, U+1F310),
    as the firmware tool does, so a renamed header does not lose the layer icon.
    A face that will not load is left None and the renderer draws what it can.
    """
    def covering(cp):
        return next((f for f in (pool or []) if f.first <= cp <= f.last), None)

    return {"icons": covering(ss.ICON_LAYER), "globe": covering(0x1F310),
            "mid": mid, "small": small, "tiny": tiny}


def _ui_face(fonts_dir: str, filename: str, symbol: str):
    """One standalone UI face out of a checkout, or None -- never raising.

    A missing header must cost only that status-panel row.
    """
    try:
        return mkl.load_ui_font(fonts_dir, filename, symbol)
    except Exception:
        return None


def _mid_pool(pd):
    """The standalone HINT_MID face as a one-font pool, or None.

    ⚠️ None is supported: `Renderer` then reports `\x16` through
    `unsupported_ops`, so those legends are refused, not drawn overlapping.
    """
    face = pd.ui_fonts.get(mkl.MID_FONT_SYMBOL) if pd.ui_fonts else None
    return [face] if face else None


# A dead-key glyph the loaded fonts do not have yet -> the spacing form of its mark.
_DEAD_STAND_IN = dict(zip(user_lang_outputs.DEAD_GLYPHS.values(), "´`¨^~°ˇ˘˝˛¸˙¯"))


class _UserKeyLang:
    """What `render_key()` reads from a `Lang`, for one key of a user language: its own
    legends, the en-US ones a user language falls back to, and the offsets of the
    built-in it overrides or of en-US (get_setting() in the firmware's lang_lut.c)."""

    _LEVELS = ("normal", "shift", "caps", "altgr")

    def __init__(self, base, op, row, replaces, legends, rtl=False):
        self.rtl = rtl                  # its brackets are drawn mirrored
        self._base, self._row, self._op = base, row, op
        self._offsets = base.langs.index(replaces) if replaces in base.langs else 0
        self._cells = [[ord(c) for c in legends[v]] if legends.get(v) else None
                       for v in self._LEVELS]
        self.langs = [*base.langs, "user language"]
        self._own = len(base.langs)
        self.shift_altgr = {}           # Shift keeps the user language's AltGr legend
        self.altgr_held, self.rest_hints = {}, {}       # only a built-in language has these
        self._os_name = base._os_name
        # The firmware hides a Shift legend that is only the capital (user_lang_store.h).
        self._shift_rule = _CapitalRule(op.shift_preview_rule(base), op.case_pair)

    def cell(self, lang, row, var):
        if lang != self._own:
            return self._base.cell(lang, row, var)
        if row == self._row:
            return self._cells[var]
        if var == self._op.VAR_ALTGR:
            # A built-in without AltGr legends has 0,0, on top of the normal legend:
            # the firmware takes de-DE's position for a user language.
            for rows in self._op.SET.values():
                if row in rows and all(self._base.cell(self._offsets, r, var) in (None, 0, "0")
                                       for r in rows):
                    return self._base.cell(self._base.langs.index("de-DE"), row, var)
        value = self._base.cell(self._offsets, row, var)
        letter = self._op.SET["letter"]
        if (var == self._op.VAR_SHIFT and row in letter
                and str(value or "").strip().upper() == "HIDE"):
            # A user language's letter can have any Shift legend, so it is placed like
            # a number key's where the built-in hides it.
            row = self._op.SET["num"][letter.index(row)]
            value = self._base.cell(self._offsets, row, var)
        return value

    def os_replaces(self, lang, row, *variants):
        """No OS block of os_legends.yaml has the user language itself."""
        return self._base.os_replaces(lang, row, *variants)

    def resolve(self, cell):
        return cell if isinstance(cell, list) else self._base.resolve(cell)

    def small(self, lang, row):
        own = self.resolve(self.cell(lang, row, 0))
        return (lang, own) if own is not None else (0, self.resolve(self.cell(0, row, 0)))

    def var(self, lang, row, var):
        return self.resolve(self.cell(lang, row, var))


class _CapitalRule:
    def __init__(self, builtin, case_pair):
        self._builtin, self._case_pair = builtin, case_pair

    def __call__(self, base, shift):
        if isinstance(base, list) and isinstance(shift, list):
            return len(base) == len(shift) == 1 and self._case_pair(base[0], shift[0])
        return self._builtin(base, shift)


def resolve_legends(op, resolver, exprs: dict, macros: dict) -> dict:
    """{token: codepoints} of the C legend expressions `resolver` has glyphs for.

    The export and the checkout loader both use this, so they draw the same keycaps."""
    out = {}
    for token, expr in exprs.items():
        expanded = op.expand_function_macros(expr, macros)
        try:
            cps = resolver.resolve(expanded)
            # ⚠️ A macro with no glyphs resolves to its own NAME as text -- the
            # keycap then draws the word `ICON_MEDIA_STOP`. Leave the legend out
            # (see `Lang.unresolved_tokens`).
            if cps and resolver.unresolved_tokens(expanded):
                cps = None
        except Exception:
            cps = None
        if cps:
            out[token] = list(cps)
    return out


class KeycapPreview:
    """Keycode -> the 72x40 keycap, or None when this keycode has no preview.

    Loaded on FIRST USE: loading costs about a second.
    """

    # How many layers the source's tags store, and how many the connected keyboard
    # stores (set_stored_layer_count). None leaves the tags as they are.
    _stored_layers: int | None = None
    _device_stored: int | None = None
    # The OS the legends are drawn for (lang_demo.OS_BLOCKS); None is "no OS detected".
    _os: str | None = None
    # OS name -> the tokens that OS draws differently -> codepoints.
    _os_legends: dict = {}

    def __init__(self, lang: str = DEFAULT_LANG, source: str | None = None):
        """`source` forces "shipped" or "checkout" instead of the version compare.

        Only for the doctor and the tests, to compare the two sources.
        """
        self.log = logging.getLogger("Preview")
        self._lang = lang
        self._forced = source
        self._loaded = False
        self._ok = False
        self._static_ok = False
        self._lang_ok = False
        self._reason = ""
        self._op = self._ld = self._L = self._R = self._resolver = None
        self._legends: dict = {}   # renderable token -> resolved codepoints
        # The three standalone UI faces the STATUS OLED draws with, from whichever
        # source won below. Kept here rather than loaded again by the caller so the
        # keys and the screens on one board can never come from two firmwares.
        self._status_faces: dict = {}
        self._known: set = set()   # every name the two halves can draw
        self._alt_names: dict = {}  # keycode -> every name the header gives it
        self._source = ""          # "shipped" or "checkout"
        self._fw_version = ""      # the firmware the loaded data came from
        self._checkout_unused = False  # a checkout exists but did not win the compare
        self._fw_dir = ""          # the firmware checkout, when that is the source
        self._ranges = None        # layer-switch ranges, read from the header
        self._custom: dict = {}           # keycode -> PolyKybd's own name
        # KC_IME's per-language stand-in: {"families": {lang: family},
        # "legends": {family: codepoints}} (lang_demo.parse_ime_key). Empty when the
        # firmware predates the key; it then resolves like any other name.
        self._ime: dict = {}
        # layer index -> enum tag, e.g. 5 -> "FL". Seeded from the shipped map so a
        # preview built before either source loads still decodes layer keys.
        self._layer_tags: dict = dict(qh.LAYER_TAGS)
        self._tag_drift = ""       # set when the checkout disagrees with LAYER_TAGS
        # How many layers the source's tags store, and how many the connected
        # keyboard stores (set_stored_layer_count). They differ on a keyboard
        # older than the data: see qh.fold_layer_tags.
        self._stored_layers: int | None = qh.STORED_LAYER_COUNT

    # -- loading ------------------------------------------------------------

    def _load(self):
        """Pick a data source, load it, and fall back to the other one if it fails.

        ⚠️ The pick is a version comparison (`preview_data.choose_source`): a
        checkout is used only when strictly newer than the shipped export. A
        source that loses is still better than no previews, so each falls back
        to the other.
        """
        if self._loaded:
            return self._ok
        self._loaded = True
        try:
            tools = _tools_dir()
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import oled_preview as op
            import lang_demo as ld
            self._op, self._ld = op, ld
        except Exception as e:
            self._reason = f"{type(e).__name__}: {e}"
            self.log.warning("key previews unavailable: %s", self._reason)
            return False

        shipped = pdata.PreviewData()
        shipped_ok = shipped.load()
        pk = _checkout_dir()
        checkout_version = _checkout_version(pk) if pk else ""
        shipped_version = shipped.fw_version if shipped_ok else ""
        first = self._forced or pdata.choose_source(shipped_version, checkout_version)
        self._checkout_unused = (not self._forced and bool(checkout_version)
                                 and first == "shipped")
        order = ((first,) if self._forced
                 else (first, "checkout" if first == "shipped" else "shipped"))
        for cand in order:
            try:
                if cand == "shipped":
                    if not shipped_ok:
                        continue
                    self._load_shipped(shipped)
                else:
                    if not pk:
                        continue
                    # ⚠️ A checkout that WON is newer than this host, so a
                    # `LAYER_TAGS` mismatch is expected. Warn only for a checkout
                    # used because no export exists.
                    newer = (checkout_version and shipped_version
                             and pdata.parse_version(checkout_version)
                             > pdata.parse_version(shipped_version))
                    self._load_checkout(pk, authoritative=bool(newer))
            except Exception as e:
                self._reason = f"{type(e).__name__}: {e}"
                self.log.warning("key previews: the %s data would not load (%s)",
                                 cand, self._reason)
                continue
            self._source = cand
            self._fw_version = shipped_version if cand == "shipped" else checkout_version
            self._static_ok = True
            self._apply_os()
            break
        else:
            # Kept ENGLISH here because it is also logged; marked so the tooltip can
            # translate it (`kb_layout_dialog` passes `reason` through `_()`).
            self._reason = self._reason or N_("no preview data (shipped or checkout)")
            self.log.warning("key previews unavailable: %s", self._reason)
            return False

        # Every name the keycode header gives each value, from the SAME source the
        # browser names tiles from -- so the two cannot drift apart.
        self._alt_names = {}
        for nm, val in qh.editor_keycodes(qh.HEADER_FILE).items():
            self._alt_names.setdefault(val, []).append(nm)
        # The derived aliases fold only ONTO a name we can draw, so this needs the
        # legend tokens AND the LUT's own key set.
        self._known = set(self._legends) | set(self._op.ROW)
        self._ok = self._static_ok or self._lang_ok
        return self._ok

    def status_faces(self) -> dict:
        """The status panel's faces, from the source the keycaps came from."""
        self._load()
        return dict(self._status_faces)

    def _load_shipped(self, pd):
        """Draw from `res/preview/` -- no firmware checkout, no openpyxl."""
        op = self._op
        self._R = op.Renderer(pd.fonts, mid_fonts=_mid_pool(pd))
        ui = pd.ui_fonts or {}
        self._status_faces = _status_faces_from(
            pd.fonts, ui.get(mkl.MID_FONT_SYMBOL), ui.get(ml.SMALL_FONT_SYMBOL),
            ui.get(ml.NANO_FONT_SYMBOL))
        self._resolver = object.__new__(op.Lang)
        self._resolver.named = dict(pd.named)
        self._legends = self._drawable(pd.legends)
        self._os_legends = {name: self._drawable(keys)
                            for name, keys in pd.os_legends.items()}
        self._custom = dict(pd.custom)
        self._set_ime(pd.ime.get("families", {}), pd.ime.get("legends", {}))
        if pd.layer_tags:
            self._layer_tags = dict(pd.layer_tags)
            self._stored_layers = pd.stored_layers
        else:
            self._layer_tags = dict(qh.LAYER_TAGS)
            self._stored_layers = qh.STORED_LAYER_COUNT
        # The MIDI keys: their legends were computed at export time (see
        # tools/midi_legend_dump.py) and are already in pd.legends.
        self._ld.set_qmk_aliases(pd.aliases)
        self._L = pd.lang_reader() or self._resolver
        self._lang_ok = self._L is not self._resolver
        if not self._lang_ok:
            self._reason = N_("the shipped language table is missing")

    def _load_checkout(self, pk: str, authoritative: bool = False):
        """Draw from a firmware checkout -- the developer path.

        Resolves the same things as the export, in the same order, so both give
        the same keycaps for the same firmware.
        """
        op, ld = self._op, self._ld
        fonts_dir = font_dir(pk)
        named = op.load_named_glyphs(os.path.join(pk, "lang", "named_glyphs.h"))
        # keycode_helper.h carries the names the static-text switch returns; without
        # it those legends resolve to nothing and the key silently renders blank.
        named.update(op.load_named_glyphs(fw_file(pk, "keys_com/keycode_helper.h")))
        # load_renderer, not Renderer(load_all_fonts(...)): it also binds the
        # standalone 19px HINT_MID face, without which the settings legends draw
        # both of their lines at full size, on top of each other.
        self._R = op.load_renderer(fonts_dir)
        self._status_faces = _status_faces_from(
            self._R.fonts, _ui_face(fonts_dir, "util_font.h", mkl.MID_FONT_SYMBOL),
            _ui_face(fonts_dir, "NotoSans_Medium_Base_8pt.h", ml.SMALL_FONT_SYMBOL),
            _ui_face(fonts_dir, "nano_font.h", ml.NANO_FONT_SYMBOL))
        # Resolve-only view: same class, so the codepoint tokenising stays the ONE
        # implementation that mirrors the firmware's make_key -- but built without
        # the language tables, which are the part a firmware checkout supplies.
        self._resolver = object.__new__(op.Lang)
        self._resolver.named = named
        # TWO legend seams, in the firmware's precedence: `to_static_text()`
        # (poly_keymap.c) consults keycode_to_static_text() FIRST, so
        # keycode_helper.c takes priority. Without the second, KC_L0..KC_L4, the
        # unicode-mode keys, KC_IDDQD and the legend-size key go blank.
        exprs = {
            **ld.parse_to_static_text_map(fw_file(pk, "keys_com/poly_keymap.c")),
            **ld.parse_static_text_map(fw_file(pk, "keys_com/keycode_helper.c")),
        }
        macros = op.parse_function_macros(
            *(_read(pk, f) for f in ("lang/named_glyphs.h", "keys_com/keycode_helper.h",
                                     "keys_com/keycode_helper.c", "keys_com/poly_keymap.c")))
        resolved = resolve_legends(op, self._resolver, exprs, macros)
        os_text = {name: resolve_legends(op, self._resolver, os_exprs, macros)
                   for name, os_exprs in ld.parse_os_text_maps(
                       fw_file(pk, "keys_com/keycode_helper.c")).items()}
        # The MIDI keys (firmware 1.13.0+): `midi_legend()` builds them at runtime,
        # so neither switch above has them. The tree's own C is compiled and run
        # (tools/midi_legend_dump.py, the same call the export makes).
        try:
            import midi_legend_dump as mld
            resolved.update(mld.midi_legends(pk, log=self.log.debug) or {})
        except Exception as e:
            self.log.debug("MIDI legends unavailable (%s: %s)", type(e).__name__, e)
        self._legends = self._drawable(resolved)
        self._os_legends = {name: self._drawable(keys) for name, keys in os_text.items()}
        self._custom = parse_custom_keycodes(_read(pk, "keys_com/keycode_helper.h"))
        # QMK's short aliases, derived from its own headers (see
        # lang_demo.load_qmk_aliases). Without this a keymap spelling KC_MUTE /
        # DE_Z / RGB_M_SW misses a legend the map holds under the long name.
        ld.load_qmk_aliases(os.path.dirname(os.path.dirname(pk)), pk)
        self._fw_dir = pk
        # ⚠️ The tags come from THIS checkout's keys_com/layers.h, not the shipped
        # LAYER_TAGS: they must match the spelling the same tree's
        # keycode_helper.c uses (an old tree has `MO(_FL0)`, not `MO(_FL)`).
        #
        # The constant is the fallback for an unparsable enum and the reference:
        # a mismatch means this checkout is not the firmware this host was
        # released against, so a warning goes into the tooltip via
        # `source_info()`.
        try:
            derived = qh.parse_layers_h(pathlib.Path(fw_file(pk, "keys_com/layers.h")))
        except Exception as e:
            derived = {}
            self.log.debug("keys_com/layers.h unreadable (%s: %s)", type(e).__name__, e)
        if derived:
            self._layer_tags = derived
            try:
                self._stored_layers = qh.parse_stored_layer_count(
                    pathlib.Path(pk) / "config.h")
            except OSError:
                self._stored_layers = None
            drift = sorted(i for i in set(derived) | set(qh.LAYER_TAGS)
                           if derived.get(i) != qh.LAYER_TAGS.get(i))
            if drift and authoritative:
                self.log.debug("checkout layer enum is ahead of this host at "
                               "index %d -- expected on a newer tree", drift[0])
            elif drift:
                self._tag_drift = (
                    f"this checkout's layer enum differs from the one this host "
                    f"expects at index {drift[0]}+ "
                    f"({derived.get(drift[0])!r} vs {qh.LAYER_TAGS.get(drift[0])!r}) "
                    f"-- it is out of step with the keyboard, so previews can be "
                    f"wrong or missing. Update the firmware checkout.")
                self.log.warning("key previews: %s", self._tag_drift)
        try:
            self._L = op.Lang(os.path.join(pk, "lang"), named)
            self._lang_ok = True
        except Exception as e:
            self._L = self._resolver
            self._reason = (f"letters and digits need the language table "
                            f"({type(e).__name__}: {e})")
            self.log.warning("key previews: %s -- modifiers and arrows still render",
                             self._reason)
        # Its own try: a KC_IME parse failure costs that one key its legend (it
        # falls back to keycode text), never the language table it does not need.
        if self._lang_ok:
            try:
                ime = ld.parse_ime_key(fw_file(pk, "keys_com/poly_keymap.c"), self._L.langs)
                if ime is not None:
                    self._set_ime(ime["families"],
                                  {fam: list(self._resolver.resolve(icon))
                                   for fam, icon in ime["icons"].items()
                                   if not self._resolver.unresolved_tokens(icon)})
            except Exception as e:
                self.log.warning("key previews: KC_IME draws as keycode text (%s: %s)",
                                 type(e).__name__, e)

    def _drawable(self, legends: dict) -> dict:
        """Drop the legends this renderer cannot follow, ONCE, at load time.

        Both sources go through here, so they agree on what is previewable.
        """
        out = {}
        for token, cps in legends.items():
            try:
                unsupported = self._R.unsupported_ops(cps)
            except Exception as e:
                # ⚠️ FAIL CLOSED: refuse the legend and warn (CodeQL, #207). The
                # keycap falls back to keycode text.
                self.log.warning("key previews: cannot check %s (%s: %s) -- refused",
                                 token, type(e).__name__, e)
                continue
            if unsupported:
                continue
            out[token] = list(cps)
        return out

    @property
    def usable(self) -> bool:
        return self._load()

    @property
    def reason(self) -> str:
        """Why a half is missing, for the tooltip. Empty when everything loaded."""
        self._load()
        return self._reason

    @property
    def source(self) -> str:
        """"shipped" or "checkout" -- which data the keycaps are drawn from."""
        self._load()
        return self._source

    def source_info(self) -> str:
        """Where the legends came from, and how old they are.

        Best-effort: a checkout with no git, or none at all, still returns the path.
        """
        if not self._load():
            return ""
        if self._source == "shipped":
            v = self._fw_version or _("unknown")
            out = _f("shipped with this host\nfirmware {version}", version=v)
            # A checkout that did not win is NOT an error -- it just lost the
            # comparison, EQUAL included -- but saying so is what stops the next
            # round being "why is my clone being ignored?".
            return out + "\n" + _("(a firmware checkout is present but is not newer)") \
                if self._checkout_unused else out
        pk = self._fw_dir or ""
        if not pk:
            return ""
        import subprocess
        head = ""
        try:
            head = subprocess.run(
                ["git", "-C", pk, "log", "-1", "--format=%h %cs %s"],
                capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError) as e:
            # Git missing or not a checkout still leaves the path to show; log
            # it so a missing commit line is explainable (CodeQL, #207).
            self.log.debug("no git description for %s (%s: %s)",
                           pk, type(e).__name__, e)
        out = f"{pk}\n{head}" if head else pk
        # The drift line is the ACTIONABLE half: the path and commit only help
        # someone who already knows which commit to expect.
        return f"{out}\n\n\u26a0 {self._tag_drift}" if self._tag_drift else out

    @property
    def languages(self) -> list:
        return list(self._L.langs) if self._load() and self._lang_ok else []

    def set_language(self, lang: str) -> bool:
        """Point the LUT at another layout. False when the keyboard names one this
        firmware's spreadsheet does not have, so the caller can keep the old one
        rather than render every letter blank."""
        if not self._load() or not self._lang_ok or lang not in self._L.langs:
            return False
        self._lang = lang
        return True

    def set_os(self, os_name: str | None):
        """Draw the legends the keyboard shows on "WINDOWS", "MACOS" or "LINUX". None
        draws the ones it shows with no OS detected."""
        self._os = os_name
        if self._load():
            self._apply_os()

    def _apply_os(self):
        if self._lang_ok:
            self._L.set_os(self._ld.OS_BLOCKS.get(self._os))

    # The spelling `keycode_helper.c` uses for each of QMK's layer-switch ranges.
    # ⚠️ Only the NAMES are here; the bounds come from the QMK header, so all six
    # kinds (including `DF` and `TT`) are covered.
    _LAYER_KINDS = (("QK_TO", "TO"), ("QK_MOMENTARY", "MO"), ("QK_DEF_LAYER", "DF"),
                    ("QK_TOGGLE_LAYER", "TG"), ("QK_ONE_SHOT_LAYER", "OSL"),
                    ("QK_LAYER_TAP_TOGGLE", "TT"))

    @property
    def _layer_ranges(self):
        """`(lo, hi, kind)` per layer-switch range, read from the keycode header."""
        if self._ranges is None:
            # ⚠️ `qk_keycode_RANGES`, not `qk_keycode_defines`: the wrong enum
            # returns an EMPTY list without raising, and no layer key previews.
            kc = qh.parse_qmk_keycode_header(qh.HEADER_FILE, "qk_keycode_ranges")
            self._ranges = tuple(
                (kc[sym], kc[sym + "_MAX"], kind)
                for sym, kind in self._LAYER_KINDS
                if sym in kc and sym + "_MAX" in kc)
            if not self._ranges:
                # An empty list is silent: no layer key would ever preview again.
                self.log.warning("no layer-switch ranges in %s -- layer keys "
                                 "will show their keycode", qh.HEADER_FILE)
        return self._ranges

    def set_stored_layer_count(self, count: int | None):
        """How many layers the connected keyboard stores (its dynamic layer count).

        Firmware 1.13.0 moved every layer after the stored ones up by one (the
        MIDI layer), so a 1.11.x board's `TO(8)` previews as `_SL`, not `_ML`.
        """
        self._device_stored = count or None

    def _tags(self) -> dict:
        return qh.fold_layer_tags(self._layer_tags, self._stored_layers, self._device_stored)

    def _layer_token(self, keycode: int):
        """`MO(_FL)` for a layer keycode, or None. Needs the tag map."""
        for lo, hi, kind in self._layer_ranges:
            if lo <= keycode <= hi:
                tag = self._tags().get(keycode - lo)
                return f"{kind}(_{tag})" if tag else None
        return None

    # -- rendering ----------------------------------------------------------

    def render(self, keycode: int, name: str | None) -> QImage | None:
        """The keycap for `keycode`, whose keymap token is `name`, or None.

        `name` is the browser's DISPLAY pick for this keycode. It is a starting
        point, not the answer -- see `_resolve_name`.
        """
        if not self._load():
            return None
        # KC_IME first: it draws per LANGUAGE (another key's legend, or an icon),
        # so no name lookup can answer for it.
        if self._is_ime(keycode, name):
            kc = self._ime_stand_in()
            if isinstance(kc, list):
                return self._to_qimage(self._ld.render_static_cps(self._R, kc))
        else:
            kc = self._resolve_name(keycode, name)
        if kc is None:
            return None
        try:
            if kc in self._op.ROW:
                if not self._lang_ok:
                    return None          # a letter needs the LUT; a modifier does not
                img = self._op.render_key(self._L, self._R, self._lang, kc,
                                          shift=False, caps=False)
            else:
                cps = self._os_legends.get(self._os, {}).get(kc, self._legends.get(kc))
                if cps is None:
                    return None
                img = self._ld.render_static_cps(self._R, cps)
        except Exception as e:
            self.log.debug("no preview for %s (%s: %s)", kc, type(e).__name__, e)
            return None
        return self._to_qimage(img)

    def render_user_key(self, name: str, legends: dict, replaces: str = "", rtl: bool = False) -> QImage | None:
        """The keycap of a user language's key at rest. `name` is a key name (KC_Q),
        `legends` {"normal", "shift", "caps", "altgr"} as plain text, empty for none,
        `replaces` the tag of the built-in language it overrides, `rtl` whether it is
        written from right to left (user_languages.right_to_left()).
        None when there is no preview data or the key shows no language legend."""
        if not self._load() or not self._lang_ok:
            return None
        row = lang_legends.table_row(KeyCode[name].value)
        kc = next((k for k, r in self._op.ROW.items() if r == row), None)
        if kc is None:
            return None
        try:
            lang = _UserKeyLang(self._L, self._op, row, replaces, {
                k: "".join(c if self._R._font(ord(c)) else _DEAD_STAND_IN.get(c, c) for c in v)
                for k, v in legends.items() if v}, rtl)
            return self._to_qimage(self._op.render_key(lang, self._R, lang.langs[-1], kc,
                                                       shift=False, caps=False))
        except Exception as e:
            self.log.debug("no preview for %s (%s: %s)", kc, type(e).__name__, e)
            return None

    def _set_ime(self, families: dict, legends: dict):
        """Store KC_IME's data, its icons through the SAME `_drawable` gate as every
        other legend, so an icon this renderer cannot follow falls back to keycode
        text rather than drawing half a picture."""
        self._ime = ({"families": dict(families), "legends": self._drawable(legends)}
                     if families else {})

    def _is_ime(self, keycode: int, name: str | None) -> bool:
        return bool(self._ime) and "KC_IME" in (name, self._custom.get(keycode))

    def _ime_stand_in(self):
        """What KC_IME draws on the current language, the firmware's rule:
        Korean/Japanese draw their own icon (codepoints, returned as a list), the
        RALT family draws as Right Alt, and every other language as Non-US Backslash
        with that layout's legend. The editor shows the key at rest, so Japanese
        draws its unshifted 英数/かな."""
        # The rule itself is lang_demo.ime_pick(), shared with the board render.
        kind, name = self._ld.ime_pick(self._ime.get("families", {}), self._lang)
        if kind == "key":
            return name
        legend = self._ime.get("legends", {}).get(name)
        # An icon family whose icon was refused draws nothing (keycode text), never
        # another key's legend.
        return list(legend) if legend else None

    def _resolve_name(self, keycode: int, name: str | None):
        """The name to draw `keycode` by -- the first CANDIDATE we can draw, or None.

        ⚠️ The browser's display pick labels a tile and often names nothing these
        tables key on:

          * PolyKybd custom keycodes show as `QK_KB_0`.., the legends use
            `KC_LANG`, `KC_DMIN`, ...;
          * `DISPLAY_NAME_OVERRIDE` invents synthetic names (`KC_SCRL_BRMD`);
          * layer keycodes are decoded, not named;
          * KC_HYPR and KC_MEH are `#define`s, not enum members.

        Every candidate names the SAME keycode. Order: the tile label, the
        firmware's name, the header's other aliases, the decoded layer token.

        A language key of firmware before protocol 47 (0x7E40.., after KC_IME) is
        drawn as its language; the table holds the protocol-47 values (0xA000 + n).
        """
        moved = self._old_language_keycode(keycode)
        if moved is not None:
            keycode, name = moved, None
        for cand in (name,
                     self._custom.get(keycode),
                     *self._alt_names.get(keycode, ()),
                     self._layer_token(keycode),
                     qh.mod_stack_token(keycode)):
            if not cand:
                continue
            kc = self._ld.normalize_kc(cand, self._known)
            if kc in self._known:
                return kc
        return None

    def _old_language_keycode(self, keycode: int):
        """The protocol-47 language keycode for a protocol-46 one, or None."""
        n = None
        if 0x7E40 <= keycode < 0x7E40 + 160:
            n = keycode - 0x7E40
        elif 0x7FA9 <= keycode <= 0x7FFF:
            n = 160 + keycode - 0x7FA9
        if n is None:
            return None
        own = self._custom.get(keycode)
        if own and not own.startswith("KC_FREE_USER"):
            return None              # a later firmware gave the value a keycode of its own
        new = 0xA000 + n
        return new if new in self._custom else None

    @staticmethod
    def _to_qimage(img) -> QImage | None:
        """PIL 'L' -> QImage, cropping oled_preview's overshoot border.

        oled_preview draws OVERSHOOT px beyond the panel; the editor shows the
        hardware view.
        """
        try:
            from tools.gfx_font import OLED_W, OLED_H
        except Exception:
            OLED_W, OLED_H = ml.PANEL_W, ml.PANEL_H
        # Centred crop rather than a fixed 2 px: OVERSHOOT is oled_preview's constant,
        # not ours, so the border is derived from the size difference and a future
        # change to it needs no edit here.
        if img.size != (OLED_W, OLED_H):
            bw = (img.size[0] - OLED_W) // 2
            bh = (img.size[1] - OLED_H) // 2
            if bw >= 0 and bh >= 0:
                img = img.crop((bw, bh, bw + OLED_W, bh + OLED_H))
        if img.mode != "L":
            img = img.convert("L")
        w, h = img.size
        out = QImage(w, h, QImage.Format_RGB32)
        out.fill(0xFF08_0A0E & 0xFFFFFFFF)
        lit = 0xFFCF_E7F5 & 0xFFFFFFFF
        px = img.load()
        for y in range(h):
            for x in range(w):
                if px[x, y]:
                    out.setPixel(x, y, lit)
        return out
