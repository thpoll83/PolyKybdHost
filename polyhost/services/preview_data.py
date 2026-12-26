"""The keycap-preview data that ships WITH the host, and how it beats a checkout.

The previews draw through `tools/oled_preview.py`, but their data (legends,
per-language letter table, layer enum, glyph bitmaps) comes from the
firmware sources. Reading a live `qmk_firmware` clone excluded non-developers
and was wrong for a drifted clone. `scripts/export_preview_data.py` writes
the data into `res/preview/`; this loads it (Qt-free, device-free).

⚠️ WHICH SOURCE WINS is a version comparison: the shipped export is
self-consistent, so a checkout wins only when its FW_VERSION is strictly
newer (an old clone draws stale legends and icons).
"""
from __future__ import annotations

import json
import logging
import pathlib

RES = pathlib.Path(__file__).resolve().parent.parent / "res"
PREVIEW_DIR = RES / "preview"
FONTPACK_DIR = RES / "fontpack"


def parse_version(v: str) -> tuple:
    """`"0.16.20"` -> `(0, 16, 20)`; anything unparseable sorts oldest."""
    out = []
    for part in str(v or "").split("."):
        digits = "".join(c for c in part if c.isdigit())
        if not digits:
            break
        out.append(int(digits))
    return tuple(out) if out else (-1,)


def choose_source(shipped_version: str, checkout_version: str) -> str:
    """"shipped" or "checkout" -- see the module docstring.

    A checkout wins only by being strictly NEWER. Equal versions pick the shipped
    copy: it is the one that was tested, and re-parsing the same firmware twice
    cannot produce a better answer.
    """
    if not checkout_version:
        return "shipped"
    if not shipped_version:
        return "checkout"
    return ("checkout" if parse_version(checkout_version) > parse_version(shipped_version)
            else "shipped")


class PreviewData:
    """Legends, layer tags, the language table and the fonts, from `res/preview/`.

    `ok` is False when the export is absent or unreadable; `reason` says which.
    """

    def __init__(self, directory=None):
        self.log = logging.getLogger("PreviewData")
        self.dir = pathlib.Path(directory or PREVIEW_DIR)
        self.ok = False
        self.reason = ""
        self.fw_version = ""
        self.legends: dict[str, list[int]] = {}
        # The keys an OS draws differently, {OsType name: {token: codepoints}}, and
        # lang/os_legends.yaml's cells. Both empty on an older export.
        self.os_legends: dict = {}
        self.os_cells: dict = {}
        self.custom: dict[int, str] = {}    # keycode -> PolyKybd's own name
        self.aliases: dict[str, str] = {}   # QMK's derived one-step alias table
        # KC_IME's per-language stand-in (export_preview_data.py): {"families":
        # {lang: family}, "legends": {family: codepoints}}. Empty on an older export.
        self.ime: dict = {}
        self.layer_tags: dict[int, str] = {}
        # How many of those layers the firmware stores in EEPROM; None on an
        # export from before the field (qmk_keycode_helper.fold_layer_tags).
        self.stored_layers: int | None = None
        self.langs: list[str] = []
        self._grid: dict = {}      # (row, col) -> raw cell, as Lang holds it
        self.shift_suppressed: list = []   # (base, shift) cell pairs the board hides
        self.shift_altgr: dict = {}        # {lang: {os: {keycode: codepoints}}}, the hint with Shift
        self.rest_hints: dict = {}         # {lang: {os: [keycode]}}, the striped hints at rest
        self.named: dict = {}      # glyph macro -> codepoints
        self.fonts: list = []
        self.ui_fonts: dict = {}   # symbol name -> the standalone face

    def load(self) -> bool:
        try:
            legends = self._json("legends.json")
            layers = self._json("layers.json")
            lut = self._json("lang_lut.json")
            names = self._json("named_glyphs.json")
        except Exception as e:
            self.reason = f"{type(e).__name__}: {e}"
            self.log.debug("no shipped preview data in %s (%s)", self.dir, self.reason)
            return False

        self.fw_version = legends.get("fw_version", "")
        self.legends = {k: list(v) for k, v in legends.get("legends", {}).items()}
        self.os_legends = dict(legends.get("os_legends") or {})
        self.os_cells = dict(lut.get("os_cells") or {})
        self.custom = {int(k): str(v) for k, v in (legends.get("custom") or {}).items()}
        self.aliases = {str(k): str(v) for k, v in (legends.get("aliases") or {}).items()}
        self.ime = dict(legends.get("ime") or {})
        self.layer_tags = {int(k): str(v) for k, v in layers.get("tags", {}).items()}
        stored = layers.get("stored")
        self.stored_layers = int(stored) if stored else None
        self.langs = list(lut.get("langs", []))
        self._grid = {(int(r), int(c)): v
                      for key, v in (lut.get("grid") or {}).items()
                      for r, c in (key.split(","),)}
        self.named = {k: list(v) for k, v in (names.get("named") or {}).items()}
        # The Shift previews the keyboard suppresses, decided at export time by the
        # firmware's own rule (see export_preview_data.py). An older export has no
        # such key -- then `lang_reader` leaves the attribute off and the preview
        # keeps every Shift preview, which is the fail-safe direction.
        self.shift_suppressed = [tuple(p) for p in (lut.get("shift_suppressed") or [])]
        # The AltGr hint while Shift is held; an older export has none.
        self.shift_altgr = dict(lut.get("shift_altgr") or {})
        self.rest_hints = dict(lut.get("rest_hints") or {})
        try:
            self.fonts = self._fonts()
            self.ui_fonts = self._ui_fonts(legends.get("ui_fonts") or [])
        except Exception as e:
            self.reason = f"fonts: {type(e).__name__}: {e}"
            self.log.debug("shipped preview fonts unreadable (%s)", self.reason)
            return False
        self.ok = bool(self.legends and self.fonts)
        if not self.ok:
            self.reason = "the shipped preview data is empty"
        return self.ok

    def lang_reader(self):
        """The REAL `oled_preview.Lang`, backed by the shipped grid. None if absent.

        ⚠️ Built, not reimplemented: `render_key()` reads letter cells and SETTING
        cells (integers or `HIDE`, driving shift/AltGr offsets) from this grid. A
        shim missing the second drew 628 of 686 sample keycaps wrong.
        """
        if not (self.langs and self._grid):
            return None
        import oled_preview as op          # the caller has already put tools/ on sys.path
        L = object.__new__(op.Lang)
        L.grid = dict(self._grid)
        L.langs = list(self.langs)
        L.named = dict(self.named)
        L.os_legends = self.os_cells
        L.shift_altgr = self.shift_altgr
        L.rest_hints = self.rest_hints
        if self.shift_suppressed:
            L.shift_suppressed = list(self.shift_suppressed)
        return L

    # -- internals ----------------------------------------------------------

    def load_fonts(self) -> tuple[list, dict]:
        """(the fonts of `_fonts`, the faces of `_ui_fonts`), without the language tables."""
        return self._fonts(), self._ui_fonts(self._json("legends.json").get("ui_fonts") or [])

    def _json(self, name: str):
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def _ui_fonts(self, names) -> dict:
        """The standalone UI faces, by symbol name.

        ⚠️ Reached by NAME, not by codepoint -- no codepoint can route to them,
        which is exactly why the firmware draws each through a single-font array.
        The `.plyf` carries no names, so the export lists them alongside.
        """
        from polyhost.services import fontpack_reader as fr

        path = self.dir / "ui_fonts.plyf"
        if not (names and path.exists()):
            return {}
        fonts = fr.decode_pack_file(str(path), "ui").fonts
        return {n: f for n, f in zip(names, fonts)}

    def _fonts(self) -> list:
        """Resident + every shipped bundle, in ALL_FONTS priority order.

        ⚠️ The order IS the lookup (first font with the codepoint wins; resident
        faces shadow pack copies). Rebuilt from each record's global index, not file
        order (`sorted(glob())` is alphabetical).
        """
        from polyhost.services import fontpack_reader as fr

        out = []
        resident = self.dir / "resident.plyf"
        if resident.exists():
            out += [(f.global_index, f) for f in
                    fr.decode_pack_file(str(resident), "resident").fonts]
        for plyf in sorted(FONTPACK_DIR.glob("*.plyf")):
            out += [(f.global_index, f) for f in
                    fr.decode_pack_file(str(plyf), plyf.stem).fonts]
        out.sort(key=lambda pair: pair[0])
        return [f for _, f in out]
