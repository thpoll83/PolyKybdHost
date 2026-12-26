#!/usr/bin/env python3
"""Generate PolyKybd overlay PNGs for an application from a binding file.

The PolyKybd overlay PNG format is a 10x9 grid of 72x40 px keycap overlays
(720x360 total). Each colour channel of an RGBA PNG carries one *modifier
variation* of the key in that cell (see polyhost/res/overlay_specification.md):

    primary  "*.mods.png"        R=Ctrl           G=Alt          B=Shift        A=(no mod)
    combo    "*.combo.mods.png"  R=Ctrl+Shift     G=Ctrl+Alt     B=Alt+Shift    A=GUI
    extra    "*.extra.mods.png"  R=Ctrl+Alt+Shift G=GUI+Shift    B=GUI+Alt      A=GUI+Ctrl
    gui      "*.gui.mods.png"    R=GUI+Ctrl+Shift G=GUI+Alt+Shift B=GUI+Ctrl+Alt A=GUI+Ctrl+Alt+Shift

This script takes a small per-application *binding file* (YAML) that lists each
shortcut as (key, modifiers, icon) and does the tedious, fully-mechanical part:

    1. resolve  (key, mods)            -> (grid cell, file, colour channel)
    2. render   a custom icon PNG      -> 1-bit 72x40 stamp  (scale + threshold)
       (falling back to a text label when the icon art is missing)
    3. pack     the stamp into the correct channel of the correct cell
    4. split    bindings across the primary / combo PNGs automatically
    5. emit     a ready-to-paste overlay-mapping.poly.yaml stanza
    6. preview  a scaled contact sheet per modifier so you can eyeball legibility

A binding's `mods:` list may also use **CMDCTRL**, the OS-relative command
modifier: Ctrl on Windows/Linux, Cmd (GUI) on macOS. A spec that uses it emits a
SECOND artwork set (`<output>_mac.*`) with those bindings resolved to Cmd, plus
an `os: macos:` branch in the mapping stanza that selects it. A plain `CTRL`
binding stays literal Ctrl on every platform — macOS has real Ctrl chords of its
own, so the two spellings must remain distinguishable in one file.

Sourcing the shortcut list and the per-action icon art is the human part; the
binding file is where that lives. Everything downstream is automated here.

Usage:
    python scripts/generate_app_overlays.py polyhost/res/overlay_sources/notepadpp/bindings.yaml
    python scripts/generate_app_overlays.py <bindings.yaml> --out-dir /tmp/ov --preview /tmp/ov
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import yaml
from PIL import Image, ImageDraw, ImageFont

try:                                    # libyaml's loader, 8 times as fast
    from yaml import CSafeLoader as SafeLoader
except ImportError:
    from yaml import SafeLoader

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from polyhost.device.keys import Modifier  # noqa: E402

# The grid, the channel of each modifier variant and the placement box are in
# the package, because polyhost/services/game_assets patches cells at runtime too.
# The key names too: build.patch() resolves a binding's key at runtime.
from polyhost.res.overlay_layout import (  # noqa: E402
    CH, COMBO_CH, EXTRA_CH, GUI_CH, IMG_H, IMG_W, PRIMARY_CH, SLOT_H, SLOT_W,
    cell_for, region_box, resolve_key)
from polyhost.res.overlay_sources import cell_aliases, vector_icons  # noqa: E402

MOD_BIT = {"CTRL": 1, "CONTROL": 1, "CTL": 1,
           "SHIFT": 2, "SFT": 2,
           "ALT": 4, "OPT": 4, "OPTION": 4,
           "GUI": 8, "WIN": 8, "CMD": 8, "META": 8, "SUPER": 8}

# The OS-relative "command" modifier: Ctrl on Windows/Linux, Cmd (GUI) on macOS.
# GTK spells it `<Primary>`, Electron `CmdOrCtrl`, Sublime Text `primary`.
#
# ⚠️ Not called `primary`: here "primary" means the first-tier PNG (PRIMARY_CH).
#
# ⚠️ Not a blanket Ctrl->Cmd swap: a plain `CTRL` stays Ctrl everywhere, because
# macOS has real Ctrl chords of its own (Ctrl+A / Ctrl+E line nav).
CMDCTRL_ALIASES = {"CMDCTRL", "CMD_OR_CTRL", "CMDORCTRL"}

# The three platforms a spec can describe. WINDOWS is the DEFAULT artwork set;
# Linux shares it unless a binding says otherwise.
PLAT_WINDOWS, PLAT_MACOS, PLAT_LINUX = "windows", "macos", "linux"
# GNOME and KDE are MEMBERS of the Linux family: `os:` keys the matcher tries
# before `linux` on those desktops. For apps with a keymap per desktop (JetBrains).
PLAT_LINUX_GNOME, PLAT_LINUX_KDE = "linux_gnome", "linux_kde"
PLATFORMS = (PLAT_WINDOWS, PLAT_MACOS, PLAT_LINUX, PLAT_LINUX_GNOME, PLAT_LINUX_KDE)
# member -> family. A scope list naming the family covers its members too.
PLATFORM_FAMILY = {PLAT_LINUX_GNOME: PLAT_LINUX, PLAT_LINUX_KDE: PLAT_LINUX}

# Resolved value of CMDCTRL per platform. Linux and Windows differ only where a
# binding is explicitly scoped (`binding_applies`).
CMDCTRL_BIT = {PLAT_WINDOWS: MOD_BIT["CTRL"],
               PLAT_LINUX: MOD_BIT["CTRL"],
               PLAT_LINUX_GNOME: MOD_BIT["CTRL"],
               PLAT_LINUX_KDE: MOD_BIT["CTRL"],
               PLAT_MACOS: MOD_BIT["GUI"]}

# Suffix for the generated macOS artwork set (`<output>_mac.mods.png`, ...).
MACOS_OUTPUT_SUFFIX = "_mac"
# ...and for the Linux one, emitted only when a binding actually distinguishes it.
LINUX_OUTPUT_SUFFIX = "_linux"
# ...and per desktop, each emitted only when a binding distinguishes that desktop
# from Linux. Member -> (stem suffix, spec key overriding the stem).
LINUX_MEMBERS = {PLAT_LINUX_GNOME: ("_gnome", "output_gnome"),
                 PLAT_LINUX_KDE: ("_kde", "output_kde")}

# Per-binding platform scoping keys. `only:` restricts a binding to the listed
# platforms, `except:` removes it from them. To re-chord on one platform, write
# the icon twice with disjoint `only:` lists.
ONLY_KEY, EXCEPT_KEY = "only", "except"


def uses_cmdctrl(mods: list[str]) -> bool:
    """True if this binding's modifier list carries the OS-relative CMDCTRL token."""
    return any(str(m).strip().upper() in CMDCTRL_ALIASES for m in mods or [])


def _platform_list(b: dict, key: str) -> list[str] | None:
    """Read and validate a binding's `only:` / `except:` platform list."""
    if key not in b:
        return None
    raw = b[key]
    vals = [raw] if isinstance(raw, str) else list(raw or [])
    out = [str(v).strip().lower() for v in vals]
    for v in out:
        if v not in PLATFORMS:
            raise ValueError(
                f"unknown platform {v!r} in {key!r}; expected one of {', '.join(PLATFORMS)}")
    if not out:
        raise ValueError(f"{key!r} is empty; omit the key instead of listing no platforms")
    return out


def _names_for(platform: str) -> set[str]:
    """The scope names that cover `platform`: itself plus its family, if any."""
    names = {platform}
    if platform in PLATFORM_FAMILY:
        names.add(PLATFORM_FAMILY[platform])
    return names


def binding_applies(b: dict, platform: str) -> bool:
    """True if this binding should be drawn in `platform`'s artwork set.

    A binding with neither `only:` nor `except:` applies everywhere.

    A family name covers its members. Both keys combine only to carve a member
    out of its family (`only: [linux], except: [linux_kde]`); else refused."""
    only = _platform_list(b, ONLY_KEY)
    excl = _platform_list(b, EXCEPT_KEY)
    if only is not None and excl is not None:
        for e in excl:
            if e in only or PLATFORM_FAMILY.get(e) not in only:
                raise ValueError(
                    f"binding sets both {ONLY_KEY!r} and {EXCEPT_KEY!r}; that is "
                    f"only allowed to remove a family member from a listed family "
                    f"(only: [linux], except: [linux_kde]) — {e!r} is not one")
    names = _names_for(platform)
    if only is not None and not names & set(only):
        return False
    if excl is not None and names & set(excl):
        return False
    return True


def spec_needs_linux_set(spec: dict) -> bool:
    """True if any binding makes Linux differ from the default (Windows) set.

    CMDCTRL alone never does: it resolves to Ctrl on both."""
    for b in spec.get("bindings", []):
        if binding_applies(b, PLAT_WINDOWS) != binding_applies(b, PLAT_LINUX):
            return True
    return False


def spec_needs_member_set(spec: dict, member: str) -> bool:
    """True if any binding makes a Linux desktop (`linux_gnome`, `linux_kde`)
    differ from the Linux set.

    The matcher falls back from the desktop to `linux`, so a desktop needs
    artwork only where a binding names it."""
    for b in spec.get("bindings", []):
        if binding_applies(b, PLAT_LINUX) != binding_applies(b, member):
            return True
    return False


def resolve_modifier(mods: list[str], macos: bool | None = None,
                     platform: str | None = None) -> Modifier:
    """Resolve a binding's modifier list to a `Modifier` variant.

    `platform` selects which platform CMDCTRL resolves for; other tokens are
    platform-independent. `macos=True` is the older spelling for macOS.

    ⚠️ Passing BOTH is refused: they can disagree."""
    if macos is not None and platform is not None:
        raise ValueError(
            "pass either macos= or platform=, not both — they can disagree and "
            "the winner would not be visible at the call site")
    if platform is None:
        platform = PLAT_MACOS if macos else PLAT_WINDOWS
    if platform not in CMDCTRL_BIT:
        raise ValueError(f"unknown platform {platform!r}; expected one of {', '.join(PLATFORMS)}")
    keys = [str(m).strip().upper() for m in mods or []]
    # CMDCTRL plus the modifier it resolves to collapses to one bit on that
    # platform. Reject on BOTH platforms, independent of generation order.
    if any(k in CMDCTRL_ALIASES for k in keys) and any(
            MOD_BIT.get(k) in CMDCTRL_BIT.values() for k in keys):
        raise ValueError(
            f"modifier combination {mods} mixes CMDCTRL with CTRL or GUI; CMDCTRL "
            f"already resolves to one of them (Ctrl off macOS, Cmd on it)")
    bits = 0
    for m, key in zip(mods or [], keys):
        if key in CMDCTRL_ALIASES:
            bits |= CMDCTRL_BIT[platform]
            continue
        if key not in MOD_BIT:
            raise ValueError(f"unknown modifier {m!r}")
        bits |= MOD_BIT[key]
    try:
        return Modifier(bits)
    except ValueError as e:
        raise ValueError(
            f"modifier combination {mods} (bits={bits}) is not representable") from e


# --------------------------------------------------------------------------- #
# rendering a single 72x40 mask
# --------------------------------------------------------------------------- #
# Default placement region inside each 72x40 cell: bottom-right, because the
# firmware draws the key letter top-left.
DEFAULT_REGION_W, DEFAULT_REGION_H = 36, 30
DEFAULT_ANCHOR = "bottom-right"
DEFAULT_MARGIN = 2

# How `mode: auto` renders a TRANSPARENT icon; it depends on the file alone, so a
# PNG draws the same pixels in every app:
#  * dark art (opaque pixels average below DARK_ART_LUMA): luma at
#    HOUSE_LUMA_THRESHOLD. An alpha cut breaks antialiased strokes at 32-36 px.
#  * light art: alpha above ALPHA_CUT.
# An opaque icon uses luma at the spec's threshold. Program marks keep
# PROGRAM_ALPHA_CUT so the reviewed ESC marks do not move.
HOUSE_LUMA_THRESHOLD = 150
DARK_ART_LUMA = 128
ALPHA_CUT = 105
PROGRAM_ALPHA_CUT = 127


# Per-binding placement keys. Any of these opts the binding out of the shared
# renderer, which owns the geometry.
GEOMETRY_KEYS = ("region", "anchor", "margin", "fit", "threshold", "mode")


# Per-process memo: the icon-library build repeats the same lookups tens of
# thousands of times.
_LABEL_MATCH: dict = {}
_CODEPOINTS: dict = {}


def _match_label(label: str):
    from polyhost.services import shortcut_icons
    if label not in _LABEL_MATCH:
        _LABEL_MATCH[label] = shortcut_icons.match(label, allow_fuzzy=False)
    return _LABEL_MATCH[label]


def _codepoints(cache_dir, face):
    """`icon_catalog.load_codepoints`, memoized once it returns a table. An
    empty answer (no cache, no network yet) is not kept."""
    from polyhost.services import icon_catalog
    key = (cache_dir, face)
    if key not in _CODEPOINTS:
        table = icon_catalog.load_codepoints(cache_dir, face=face)
        if not table:
            return table
        _CODEPOINTS[key] = table
    return _CODEPOINTS[key]


def concept_to_share(binding: dict) -> str:
    """The concept this binding draws from the SHARED renderer, or "".

    Pure and network-free, so the generator and `tests/res/overlay_sharing_test`
    share one rule.

    `concept: <name>` on the binding shares that concept whatever the label says.

    A binding declines to share with:

    * `shared: false` -- the app's art carries a distinction the concept cannot
      (Explorer's Delete vs Delete (perm)).
    * an explicit GEOMETRY key -- the shared renderer owns the placement.
    * a label that only FOLDS to a concept. `match()` folds hard (36 labels onto
      `new`), which gave 97 same-app collisions. The label must BE the concept
      or its spelling fold.
    """
    from polyhost.services import shortcut_icons

    # `concept: <name>` names the concept for a label that is not the concept
    # but has the same picture. Contradictions raise.
    explicit = binding.get("concept")
    if explicit:
        explicit = str(explicit)
        if not binding.get("shared", True):
            raise ValueError(f"binding {binding.get('label')!r}: `concept` and "
                             f"`shared: false` contradict each other")
        geometry = [k for k in GEOMETRY_KEYS if k in binding]
        if geometry:
            raise ValueError(f"binding {binding.get('label')!r}: `concept` draws with "
                             f"the shared renderer, which cannot honour {geometry}")
        if not shortcut_icons.icon_for(explicit):
            raise ValueError(f"binding {binding.get('label')!r}: unknown concept "
                             f"{explicit!r} (polyhost/services/shortcut_icons.LEXICON)")
        return explicit

    label = str(binding.get("label") or "")
    if not label or not binding.get("shared", True):
        return ""
    if any(key in binding for key in GEOMETRY_KEYS):
        return ""
    # Both guards are no-ops on today's data (untested on purpose). They guard a
    # change of the fuzzy default and a codepoint-only concept.
    hit = _match_label(label)
    if hit is None or not hit.icon:
        return ""
    text = shortcut_icons.normalize(label)
    if text != hit.concept and shortcut_icons.fold_spelling(text) != hit.concept:
        return ""
    return hit.concept


_GLYPH_CONCEPT: dict[str, str] | None = None


def _concept_for_icon(binding: dict, icon_dir: Path) -> str:
    """The concept whose shared glyph IS this binding's icon, or "".

    A PNG fetched from the same Fluent / Material icon as a lexicon concept is
    drawn by the shared renderer, so it is the same bytes and library slot.
    Declined as in `concept_to_share`."""
    global _GLYPH_CONCEPT
    icon = binding.get("icon")
    if not icon or not binding.get("shared", True) or binding.get("invert"):
        return ""
    if any(key in binding for key in GEOMETRY_KEYS):
        return ""
    vspec = vector_icons.load_sidecar(icon_dir).get(Path(icon).stem)
    if not vspec:
        return ""
    if _GLYPH_CONCEPT is None:
        from polyhost.services import shortcut_icons
        _GLYPH_CONCEPT = {}
        for name in sorted(shortcut_icons.LEXICON):
            glyph = shortcut_icons.icon_for(name)
            if glyph:
                _GLYPH_CONCEPT.setdefault(glyph, name)
    if vspec.startswith(vector_icons.MS_PREFIX):
        glyph = "material:" + vspec[len(vector_icons.MS_PREFIX):]
    else:
        glyph = "fluent:" + vector_icons._snake(vspec)
    return _GLYPH_CONCEPT.get(glyph, "")


def shared_concept_mask(concept: str, cache_dir: str | None = None):
    """The mask the RUNNING APP would draw for this label, or None.

    ⚠️ Sharing works by using ONE RENDERER (`icon_catalog.render_overlay`): two
    rasterisers differ on 81 of 2880 pixels. `overlay_cache._bytes_to_slot` then
    shares the pool slot.

    ⚠️ Uses the DEFAULTS, never `icon_height()`/`icon_placement()` (user
    settings), so output is reproducible. Sharing holds only at default settings.

    Raises when the font is unreachable, so old artwork is never emitted silently.
    """
    from polyhost.services import icon_catalog, shortcut_icons

    qualified = shortcut_icons.icon_for(concept)
    if not qualified:
        return None, ""
    face, bare = icon_catalog.split_face(qualified)
    table = _codepoints(cache_dir, face)
    font = icon_catalog.fetch_subset([bare], cache_dir, face=face,
                                     opsz=icon_catalog.DEFAULT_ICON_HEIGHT)
    if not font or not table:
        raise RuntimeError(
            f"the {face} icon catalog is unreachable, so {concept!r} cannot be "
            f"drawn the way the app draws it. Refusing rather than silently "
            f"emitting the old artwork -- re-run with a network, or set "
            f"`shared: false` on that binding to keep its own icon.")
    mask = icon_catalog.render_overlay(
        bare, font, table,
        height=icon_catalog.DEFAULT_ICON_HEIGHT,
        placement=icon_catalog.DEFAULT_PLACEMENT)
    return mask, qualified


def _resample_for(src: Image.Image, nw: int, nh: int):
    """The filter that shrinks `src` to `nw` x `nh` with the fewest broken lines.

    Anti-aliased source (vector render): BOX, because LANCZOS ringing becomes
    steps after the 1-bit cut. Hard-alpha pixel art keeps LANCZOS, the filter its
    thresholds were tuned with. Enlarging always uses LANCZOS.
    """
    if nw > src.width or nh > src.height or src.mode != "RGBA":
        return Image.LANCZOS
    alpha = np.asarray(src.getchannel("A"))
    anti_aliased = bool(((alpha > 0) & (alpha < 255)).any())
    return Image.BOX if anti_aliased else Image.LANCZOS


def _fit_stamp(src: Image.Image, fit: str, region: tuple[int, int, int, int],
               anchor: str | None = None) -> Image.Image:
    """Scale `src` into `region` and paste onto a full 72x40 canvas (same mode).

    With `anchor` the scaled icon sits in that corner of the region rather than
    its centre, so one drawing lands on the same pixels in regions of different
    sizes (see vector_icons.render)."""
    x0, y0, bw, bh = region
    if fit == "stretch":
        nw, nh = bw, bh
    else:  # contain: preserve aspect inside the region
        sw, sh = src.size
        scale = min(bw / sw, bh / sh)
        nw, nh = max(1, round(sw * scale)), max(1, round(sh * scale))
    scaled = src.resize((nw, nh), _resample_for(src, nw, nh))
    canvas = Image.new(src.mode, (SLOT_W, SLOT_H), 0 if src.mode == "L" else (0, 0, 0, 0))
    a = (anchor or "").lower()
    px = x0 + bw - nw if "right" in a else x0 if "left" in a else x0 + (bw - nw) // 2
    py = y0 + bh - nh if "bottom" in a else y0 if "top" in a else y0 + (bh - nh) // 2
    canvas.paste(scaled, (px, py))
    return canvas


def render_icon(path: Path, fit: str, threshold: int, invert: bool | None,
                region: tuple[int, int, int, int], mode: str = "auto",
                alpha_cut: int = ALPHA_CUT, anchor: str | None = None) -> np.ndarray:
    """Load an icon and reduce it to a bool (40,72) lit-pixel mask, placed inside
    `region` (defaults bottom-right, see DEFAULT_ANCHOR).

    `mode`:
      * "alpha" - pixels with alpha above `alpha_cut` lit (ALPHA_CUT; `threshold`
        is not used). Good for a glyph on transparent (alpha = shape).
      * "luma"  - light the *dark* pixels (composite over white, threshold). Good
        for duotone/filled icons on a light/transparent background.
      * "bright" - light the *bright* pixels (composite over black, threshold).
        Good for white-on-black / OLED-native art; padding stays unlit.
      * "auto" (default) - for a transparent icon, luma at HOUSE_LUMA_THRESHOLD
        when the art is dark and alpha above ALPHA_CUT when it is light (see
        HOUSE_LUMA_THRESHOLD); for an opaque icon, luma at `threshold`.
    `invert` flips the result.
    """
    img = Image.open(path).convert("RGBA")
    alpha = np.asarray(img.split()[3])
    has_transparency = alpha.min() < 250
    if mode == "auto":
        if not has_transparency:
            mode = "luma"
        else:
            ink = np.asarray(img.convert("RGB"), dtype=float)[alpha > 127]
            dark = ink.size and float((ink @ [0.2989, 0.5870, 0.1140]).mean()) < DARK_ART_LUMA
            mode, threshold = ("luma", HOUSE_LUMA_THRESHOLD) if dark else ("alpha", threshold)

    fitted = _fit_stamp(img, fit, region, anchor)
    if mode == "alpha":
        mask = np.asarray(fitted.split()[3], dtype=np.uint8) > alpha_cut
    else:
        arr = np.asarray(fitted, dtype=float)
        a = arr[:, :, 3:4] / 255.0
        if mode == "bright":            # composite over black, light bright pixels
            gray = (arr[:, :, :3] * a) @ [0.2989, 0.5870, 0.1140]
            mask = gray >= threshold
        else:                           # luma: composite over white, light dark pixels
            comp = arr[:, :, :3] * a + 255.0 * (1.0 - a)
            gray = comp @ [0.2989, 0.5870, 0.1140]
            mask = gray < threshold
    return ~mask if invert else mask


_LABEL_FONTS: dict[int, ImageFont.ImageFont] = {}


def _label_font(size: int = 13) -> ImageFont.ImageFont:
    if size not in _LABEL_FONTS:
        font = None
        for cand in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf",
                     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
            try:
                font = ImageFont.truetype(cand, size)
                break
            except OSError:
                continue
        _LABEL_FONTS[size] = font or ImageFont.load_default()
    return _LABEL_FONTS[size]


def render_label(text: str, region: tuple[int, int, int, int]) -> np.ndarray:
    """Fallback: render up to two short words white-on-black, auto-sized to fill
    `region` (so a single symbol like '%' renders large, not tiny)."""
    x0, y0, bw, bh = region
    img = Image.new("L", (SLOT_W, SLOT_H), 0)
    draw = ImageDraw.Draw(img)
    words = text.split()
    lines = [text] if len(words) <= 1 else [words[0], " ".join(words[1:])]

    # largest font size whose lines fit within the region
    font, line_h = _label_font(11), 13
    for size in range(min(bh, 40), 6, -1):
        f = _label_font(size)
        try:
            widths = [draw.textlength(ln, font=f) for ln in lines]
        except AttributeError:
            widths = [len(ln) * size * 0.6 for ln in lines]
        lh = size + 2
        if max(widths) <= bw and lh * len(lines) <= bh:
            font, line_h = f, lh
            break

    total_h = line_h * len(lines)
    y = y0 + max(0, (bh - total_h) // 2)
    for line in lines:
        try:
            w = draw.textlength(line, font=font)
        except AttributeError:
            w = len(line) * line_h * 0.6
        draw.text((x0 + (bw - w) / 2, y), line, fill=255, font=font)
        y += line_h
    return np.asarray(img, dtype=np.uint8) > 127


# --------------------------------------------------------------------------- #
# build the overlay images
# --------------------------------------------------------------------------- #
def spec_uses_cmdctrl(spec: dict) -> bool:
    """True if any binding in the spec uses the OS-relative CMDCTRL token, i.e. a
    second, macOS-resolved artwork set has to be generated alongside the default."""
    return any(uses_cmdctrl(b.get("mods", [])) for b in spec.get("bindings", []))


def spec_needs_macos_set(spec: dict) -> bool:
    """True if the spec describes a macOS set that differs from the default.

    CMDCTRL, or a binding whose `only:` or `except:` NAMES macos (Zoom).

    ⚠️ It must NAME macos: Sublime's `only: [windows]` must not create a macOS set,
    its Mac artwork is a separate spec."""
    if spec_uses_cmdctrl(spec):
        return True
    return any(PLAT_MACOS in (_platform_list(b, ONLY_KEY) or []) + (_platform_list(b, EXCEPT_KEY) or [])
               for b in spec.get("bindings", []))


def macos_output(spec: dict) -> str:
    """Filename stem for the macOS artwork set.

    ⚠️ It must differ from `output`: the macOS set is written second and would
    silently overwrite the default artwork."""
    name = spec.get("output_macos") or f"{spec['output']}{MACOS_OUTPUT_SUFFIX}"
    if name == spec["output"]:
        raise ValueError(
            f"output_macos must differ from output (both {name!r}) — the macOS "
            f"artwork is written second and would overwrite the default set")
    return name


def linux_output(spec: dict) -> str:
    """Filename stem for the Linux artwork set.

    Must also differ from the macOS stem (see `macos_output`)."""
    name = spec.get("output_linux") or f"{spec['output']}{LINUX_OUTPUT_SUFFIX}"
    clash = {spec["output"]: "output"}
    try:
        clash.setdefault(macos_output(spec), "output_macos")
    except ValueError:
        # macos_output is already invalid; that error is reported on its own path.
        pass
    if name in clash:
        raise ValueError(
            f"output_linux must differ from {clash[name]} (both {name!r}) — the "
            f"Linux artwork would overwrite that set")
    return name


def _member_stem(spec: dict, member: str) -> tuple[str, str]:
    suffix, key = LINUX_MEMBERS[member]
    return spec.get(key) or f"{spec['output']}{suffix}", key


def member_output(spec: dict, member: str) -> str:
    """Filename stem for a Linux desktop's artwork set (`linux_gnome`,
    `linux_kde`). It must differ from every other stem, for the same
    written-second-wins reason as `linux_output`."""
    name, key = _member_stem(spec, member)
    clash = {spec["output"]: "output"}
    for other_key, stem in (("output_macos", macos_output), ("output_linux", linux_output)):
        try:
            clash.setdefault(stem(spec), other_key)
        except ValueError:
            # Already invalid; that error is reported on its own path.
            pass
    for other in LINUX_MEMBERS:
        if other != member:
            other_name, other_key = _member_stem(spec, other)
            clash.setdefault(other_name, other_key)
    if name in clash:
        raise ValueError(
            f"{key} must differ from {clash[name]} (both {name!r}) — the "
            f"{member} artwork would overwrite that set")
    return name


def load_spec(path: Path) -> dict:
    """The data of a spec file."""
    return yaml.load(path.read_text(encoding="utf-8"), Loader=SafeLoader)


_UNIFIED: dict[str, int] | None = None


def unified_icon_heights(sources: Path | None = None) -> dict[str, int]:
    """{vector spec: drawn height} -- the LARGEST height any app draws it at.

    The maintainer's rule (2026-12-17): one icon, one size, so cells share one
    library slot. Read from every committed spec."""
    global _UNIFIED
    if _UNIFIED is not None and sources is None:
        return _UNIFIED
    root = sources or (REPO_ROOT / "polyhost" / "res" / "overlay_sources")
    out: dict[str, int] = {}
    looks: dict[str, tuple[Path, set]] = {}
    for y in sorted(set(root.glob("*/bindings.yaml")) | set(root.glob("*/*.yaml"))):
        try:
            spec = load_spec(y)
        except Exception:
            continue
        if not isinstance(spec, dict) or "bindings" not in spec:
            continue
        icon_dir = y.parent / spec.get("icon_dir", "icons")
        side = vector_icons.load_sidecar(icon_dir)
        size = tuple(spec.get("region", (DEFAULT_REGION_W, DEFAULT_REGION_H)))
        for b in spec.get("bindings", []):
            icon = b.get("icon")
            if not icon or b.get("invert") or b.get("fit", spec.get("fit")) == "stretch":
                continue
            _, _, bw, bh = region_box(b.get("anchor", spec.get("anchor", DEFAULT_ANCHOR)),
                                      tuple(b.get("region", size)),
                                      int(b.get("margin", spec.get("margin", DEFAULT_MARGIN))))
            vspec = side.get(Path(icon).stem)
            if vspec and vspec in vector_icons.own_size():
                continue                  # drawn at each app's own size
            if vspec and vector_icons.sizes(vspec):
                _, drawn = vector_icons.choose(vector_icons.sizes(vspec), min(bw, bh), vspec)
                key = vspec
            else:
                # A PNG: the same file is one icon too, whichever app draws it.
                key = _png_key(icon_dir / icon)
                if key is None:
                    continue
                drawn = min(bw, bh)
                looks.setdefault(key, (icon_dir / icon, set()))[1].add(
                    (str(b.get("mode", spec.get("mode", "auto"))),
                     int(b.get("threshold", spec.get("threshold", 128)))))
            out[key] = max(out.get(key, 0), drawn)
    # One file, one look: where apps draw the same PNG with different
    # mode/threshold settings, all of them use the setting that inks the most
    # (the bigger drawing, the maintainer's rule).
    _UNIFIED_LOOK.clear()
    for key, (path, variants) in looks.items():
        if len(variants) < 2:
            continue
        box = (0, 0, out[key], out[key])
        best = max(sorted(variants), key=lambda v: int(render_icon(
            path, "contain", v[1], None, box, v[0]).sum()))
        _UNIFIED_LOOK[key] = best
    if sources is None:
        _UNIFIED = out
    return out


_UNIFIED_LOOK: dict[str, tuple[str, int]] = {}


_PNG_KEYS: dict[Path, str | None] = {}


def _png_key(path: Path) -> str | None:
    """`png:<sha256>` of an icon file, the key unified_icon_heights uses for a
    PNG, or None when the file is missing."""
    path = Path(path)
    if path not in _PNG_KEYS:
        try:
            import hashlib
            _PNG_KEYS[path] = "png:" + hashlib.sha256(path.read_bytes()).hexdigest()[:20]
        except OSError:
            _PNG_KEYS[path] = None
    return _PNG_KEYS[path]


def generate(spec: dict, base_dir: Path, macos: bool | None = None,
             platform: str | None = None) -> dict:
    """Render one complete artwork set for `platform`.

    The platform decides how CMDCTRL resolves and which bindings are in scope.
    `macos=True` is the older spelling; see `resolve_modifier`."""
    if macos is not None and platform is not None:
        raise ValueError(
            "pass either macos= or platform=, not both — they can disagree and "
            "the winner would not be visible at the call site")
    if platform is None:
        platform = PLAT_MACOS if macos else PLAT_WINDOWS
    icon_dir = base_dir / spec.get("icon_dir", "icons")
    try:                       # the app's folder under overlay_sources, e.g. "protools"
        app_dir = Path(base_dir).resolve().relative_to(
            (REPO_ROOT / "polyhost" / "res" / "overlay_sources").resolve()).as_posix()
    except ValueError:
        app_dir = ""
    fit = spec.get("fit", "contain")
    threshold = int(spec.get("threshold", 128))
    anchor = spec.get("anchor", DEFAULT_ANCHOR)
    margin = int(spec.get("margin", DEFAULT_MARGIN))
    size = tuple(spec.get("region", (DEFAULT_REGION_W, DEFAULT_REGION_H)))
    mode = spec.get("mode", "auto")

    primary = np.zeros((IMG_H, IMG_W, 4), dtype=np.uint8)
    combo = np.zeros((IMG_H, IMG_W, 4), dtype=np.uint8)
    extra = np.zeros((IMG_H, IMG_W, 4), dtype=np.uint8)
    gui = np.zeros((IMG_H, IMG_W, 4), dtype=np.uint8)
    used_primary = used_combo = used_extra = used_gui = False
    warnings: list[str] = []
    placed: list[dict] = []
    # tier -> {(modifier value, keycode)} drawn without the key legend (v25):
    # `legend: false` on a binding, `program_icon_legend: false` for the mark.
    no_legend: dict[str, set[tuple[int, int]]] = {t: set() for t in TIER_CHANNELS}

    for b in spec.get("bindings", []):
        try:
            if not binding_applies(b, platform):
                continue
            kc = resolve_key(b["key"])
            mod = resolve_modifier(b.get("mods", []), platform=platform)
        except (KeyError, ValueError) as e:
            warnings.append(f"skipped {b}: {e}")
            continue

        if mod in PRIMARY_CH:
            arr, ch_name, tier = primary, PRIMARY_CH[mod], "primary"
            used_primary = True
        elif mod in COMBO_CH:
            # GUI is no longer skipped: the host stopped discarding variant 8.
            arr, ch_name, tier = combo, COMBO_CH[mod], "combo"
            used_combo = True
        elif mod in EXTRA_CH:
            arr, ch_name, tier = extra, EXTRA_CH[mod], "extra"
            used_extra = True
        elif mod in GUI_CH:
            arr, ch_name, tier = gui, GUI_CH[mod], "gui"
            used_gui = True
        else:
            warnings.append(f"skipped {b}: modifier {mod.name} has no channel")
            continue

        # render the stamp into the per-binding (or default) region
        region = region_box(b.get("anchor", anchor),
                            tuple(b.get("region", size)), int(b.get("margin", margin)))
        icon = b.get("icon")
        label = b.get("label") or b["key"]
        src = (icon_dir / icon) if icon else None
        # A label the lexicon knows is drawn by the SHARED renderer, so it shares
        # the generic path's pool slot. `shared: false` or an explicit GEOMETRY
        # key opts out (the shared renderer owns the placement).
        shared, qualified = (None, "")
        concept = concept_to_share(b) or _concept_for_icon(b, icon_dir)
        if concept:
            shared, qualified = shared_concept_mask(concept)
            if shared is None and b.get("concept"):
                raise ValueError(f"binding {b.get('label')!r}: concept {concept!r} "
                                 f"has no shared glyph to draw")
        if shared is not None:
            mask, source = shared, f"concept:{qualified}"
        elif src and src.exists():
            mask = None
            vspec = vector_icons.load_sidecar(src.parent).get(src.stem)
            # A PNG fetched from Fluent / Material is drawn from its SVG at the
            # design size (vector_icons). An inverted binding keeps the PNG path.
            if vspec and not b.get("invert"):
                mask = vector_icons.render(vspec, region, b.get("fit", fit), SLOT_W, SLOT_H,
                                           target=unified_icon_heights().get(vspec),
                                           anchor=b.get("anchor", anchor))
            if mask is None:
                b_anchor = b.get("anchor", anchor)
                # No size rule for a PNG: scaling bitmap art up thickens its
                # strokes unevenly. Only its look is unified (_UNIFIED_LOOK).
                png_region = region
                look_mode, look_threshold = b.get("mode", mode), int(b.get("threshold", threshold))
                if not b.get("invert"):
                    unified_icon_heights()
                    look_mode, look_threshold = _UNIFIED_LOOK.get(
                        _png_key(src), (look_mode, look_threshold))
                mask = render_icon(src, b.get("fit", fit), look_threshold, b.get("invert"),
                                   png_region, look_mode, anchor=b_anchor)
            source = icon
        else:
            if icon:
                warnings.append(f"icon {icon!r} for {label!r} not found - using text label")
            mask = render_label(label, region)
            source = f"label:{label}"

        mask = cell_aliases.apply(mask, app_dir)   # look-alikes combined (cell_aliases.py)
        row, col = cell_for(kc)
        y0, x0 = row * SLOT_H, col * SLOT_W
        block = arr[y0:y0 + SLOT_H, x0:x0 + SLOT_W, CH[ch_name]]
        block[mask] = 255
        if b.get("legend", True) is False:
            no_legend[tier].add((mod.value, kc.value))
        placed.append({"key": kc.name, "mod": mod.name, "ch": ch_name,
                       "cell": (row, col), "src": source, "label": label})

    # Program icon: the app's logo, written into ONE key cell across *all* channels
    # of both PNGs (every modifier layer) so it shows on every layer - a marker of
    # which overlay set is loaded. Defaults to ESC, full-cell, luma.
    prog = spec.get("program_icon")
    if prog:
        src = icon_dir / prog
        if not src.exists():
            warnings.append(f"program_icon {prog!r} not found - skipped")
        else:
            try:
                pkc = resolve_key(spec.get("program_icon_key", "ESC"))
                preg = region_box(spec.get("program_icon_anchor", "center"),
                                  tuple(spec.get("program_icon_region", (72, 40))),
                                  int(spec.get("program_icon_margin", 0)))
                pmask = render_icon(src, spec.get("program_icon_fit", fit),
                                    int(spec.get("program_icon_threshold", threshold)),
                                    spec.get("program_icon_invert"),
                                    preg, spec.get("program_icon_mode", mode),
                                    alpha_cut=PROGRAM_ALPHA_CUT)
                row, col = cell_for(pkc)
                y0, x0 = row * SLOT_H, col * SLOT_W
                for arr in (primary, combo, extra, gui):
                    for ax in range(4):              # all channels = all layers
                        block = arr[y0:y0 + SLOT_H, x0:x0 + SLOT_W, ax]
                        block[pmask] = 255
                if spec.get("program_icon_legend", True) is False:
                    for tier, channels in TIER_CHANNELS.items():
                        no_legend[tier].update((m.value, pkc.value) for m in channels)
                # The program mark alone must NOT create a layer; only the
                # primary layer always exists.
                used_primary = True
                placed.append({"key": pkc.name, "mod": "ALL", "ch": "RGBA(x3)",
                               "cell": (row, col), "src": prog, "label": "program icon",
                               "program_mark": True})
            except ValueError as e:
                warnings.append(f"program_icon: {e}")

    return {"primary": primary if used_primary else None,
            "combo": combo if used_combo else None,
            "extra": extra if used_extra else None,
            "gui": gui if used_gui else None,
            "no_legend": no_legend,
            "placed": placed, "warnings": warnings}


# The PNG text chunk the host reads (polyhost/device/im_converter.NO_LEGEND_CHUNK).
NO_LEGEND_CHUNK = "polykybd-no-legend"


def save_png(rgba: np.ndarray, path: Path, no_legend=()) -> None:
    """Save straight (non-premultiplied) RGBA. PNG keeps RGB bytes where A=0,
    which the loader relies on (the channels carry data independent of alpha).

    `no_legend` is {(modifier value, keycode)}: the keys this file draws without
    the key legend, written as "<mod>:<keycode>" pairs into NO_LEGEND_CHUNK."""
    info = None
    if no_legend:
        from PIL.PngImagePlugin import PngInfo
        info = PngInfo()
        info.add_text(NO_LEGEND_CHUNK, " ".join(f"{m}:{k}" for m, k in sorted(no_legend)))
    Image.fromarray(rgba, mode="RGBA").save(path, pnginfo=info)


# --------------------------------------------------------------------------- #
# preview contact sheet
# --------------------------------------------------------------------------- #
_MOD_SHORT = {"NO_MOD": "", "CTRL": "Ctrl", "SHIFT": "Shift", "CTRL_SHIFT": "Ctrl+Shift",
              "ALT": "Alt", "CTRL_ALT": "Ctrl+Alt", "ALT_SHIFT": "Alt+Shift",
              "CTRL_ALT_SHIFT": "Ctrl+Alt+Shift", "GUI_KEY": "Gui",
              "GUI_CTRL": "Gui+Ctrl", "GUI_SHIFT": "Gui+Shift", "GUI_ALT": "Gui+Alt",
              "GUI_CTRL_SHIFT": "Gui+Ctrl+Shift", "GUI_ALT_SHIFT": "Gui+Alt+Shift",
              "GUI_CTRL_ALT": "Gui+Ctrl+Alt", "GUI_CTRL_ALT_SHIFT": "Gui+Ctrl+Alt+Shift",
              "ALL": ""}


def _plane_for(result: dict, mod_name: str):
    """Return (overlay array, channel index) holding the cell for a placed entry's
    modifier — reading back the REAL rendered overlay, so the preview shows exactly
    what ships (icon position, size, 1-bit threshold) including the program icon."""
    if mod_name == "ALL":                         # program icon: any channel works
        return result["primary"], CH["A"]
    mod = Modifier[mod_name]
    if mod in PRIMARY_CH:
        return result["primary"], CH[PRIMARY_CH[mod]]
    if mod in COMBO_CH:
        return result["combo"], CH[COMBO_CH[mod]]
    # Keep exhaustive over PRIMARY/COMBO/EXTRA/GUI_CH: `write_preview` silently
    # skips a (None, None).
    if mod in EXTRA_CH:
        return result["extra"], CH[EXTRA_CH[mod]]
    if mod in GUI_CH:
        return result["gui"], CH[GUI_CH[mod]]
    return None, None


def write_preview(result: dict, out: Path, scale: int = 6, cols: int = 6,
                  name: str = "overlay_preview.png") -> list[Path]:
    """Single review sheet of the ORIGINAL overlay: only the populated keys, each
    drawn in its full 72x40 cell (so real placement is visible), enlarged and
    labelled `Mod+Key: action`. The program icon (ESC, all layers) is included
    once in its real position. Lit pixels are black on white for on-screen
    clarity (the OLED shows white-on-black)."""
    out.mkdir(parents=True, exist_ok=True)
    items = []
    for e in result.get("placed", []):
        arr, ch = _plane_for(result, e["mod"])
        if arr is None:
            continue
        r, c = e["cell"]
        cell = arr[r * SLOT_H:(r + 1) * SLOT_H, c * SLOT_W:(c + 1) * SLOT_W, ch] > 127
        key = e["key"].replace("KC_", "")
        if e["mod"] == "ALL":
            label = f"{key}: {e.get('label', 'program')} ★"   # program-icon marker
        else:
            ms = _MOD_SHORT.get(e["mod"], e["mod"])
            label = (f"{ms}+{key}" if ms else key) + (f": {e['label']}" if e.get("label") else "")
        items.append((cell, label, e["mod"] == "ALL"))
    if not items:
        return []

    cw, chh, lbl, pad = SLOT_W * scale, SLOT_H * scale, 22, 10
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (cw + pad) + pad, rows * (chh + lbl + pad) + pad + 30),
                      (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    d.text((pad, 8), "Overlay preview - populated keys in real placement "
           "(black = lit; ★ = program icon)", fill=(0, 0, 0), font=_label_font())
    for i, (cell, label, prog) in enumerate(items):
        rr, cc = divmod(i, cols)
        x0, y0 = pad + cc * (cw + pad), 30 + pad + rr * (chh + lbl + pad)
        stamp = Image.fromarray((~cell * 255).astype(np.uint8), "L").resize(
            (cw, chh), Image.NEAREST).convert("RGB")
        sheet.paste(stamp, (x0, y0 + lbl))
        d.rectangle([x0, y0 + lbl, x0 + cw - 1, y0 + chh + lbl - 1], outline=(120, 120, 120))
        d.text((x0 + 2, y0 + 3), label, fill=(180, 0, 0) if prog else (0, 110, 0),
               font=_label_font())
    p = out / name
    sheet.save(p)
    return [p]


TIER_CHANNELS = {"primary": PRIMARY_CH, "combo": COMBO_CH, "extra": EXTRA_CH, "gui": GUI_CH}
TIER_SUFFIX = {"primary": ".mods.png", "combo": ".combo.mods.png",
               "extra": ".extra.mods.png", "gui": ".gui.mods.png"}


def only_program_mark(result: dict | None) -> bool:
    """True when a set holds nothing but the ESC program mark: no binding of the
    spec applies on its platform. Identified by the flag the mark's placement
    carries, not by its label, which a binding can also use."""
    return result is not None and all(p.get("program_mark") for p in result["placed"])


def overlay_files(output: str, result: dict) -> list[str]:
    """Names of the PNGs this result actually produced, in tier order."""
    return [f"{output}{sfx}" for tier, sfx in TIER_SUFFIX.items()
            if result.get(tier) is not None]


def _overlay_value(files: list[str]) -> str:
    return files[0] if len(files) == 1 else "[" + ", ".join(files) + "]"


def mapping_stanza(spec: dict, out_dir_label: str) -> str:
    names = spec.get("match") or [spec.get("app", "app")]
    title = spec.get("title")
    skipped = spec.get("_skip_default")
    files = [] if skipped else overlay_files(spec["output"], spec["_result"])
    if skipped and any(spec.get("_result_" + p) for p in (PLAT_MACOS, PLAT_LINUX, *LINUX_MEMBERS)):
        # No default set (GarageBand: macOS only): every set goes in its own
        # `os:` branch, and the entry has no top-level overlay, so it matches
        # nothing on a platform without a set.
        return "\n".join(_branch_lines(spec, [f"{','.join(names)}:"], title))
    if not files:
        # Every binding was skipped: no artwork, so no stanza.
        return "(no overlay files were produced — nothing to add to the mapping)"
    lines = [f"{','.join(names)}:", f"  overlay: {_overlay_value(files)}"]
    if title:
        lines.append(f"  title: {title}")
    return "\n".join(_branch_lines(spec, lines, title))


def _branch_lines(spec: dict, lines: list[str], title) -> list[str]:
    """`lines` plus the game-assets line and the `os:` branches of the
    platform sets."""
    if spec.get("game_assets") and spec.get("_spec_path"):
        # The entry point that lets the host redraw keys from the installed game
        # (polyhost/services/game_assets): the spec, relative to overlay_sources.
        sources = REPO_ROOT / "polyhost" / "res" / "overlay_sources"
        spec_path = Path(spec["_spec_path"]).resolve()
        if spec_path.is_relative_to(sources):
            lines.append(f"  game_assets: {spec_path.relative_to(sources).as_posix()}")
    mac = spec.get("_result_macos")
    lnx = spec.get("_result_linux")
    mac_files = overlay_files(macos_output(spec), mac) if mac else []
    lnx_files = overlay_files(linux_output(spec), lnx) if lnx else []
    member_files = [(m, overlay_files(member_output(spec, m), spec["_result_" + m]))
                    for m in LINUX_MEMBERS if spec.get("_result_" + m)]
    if mac_files or lnx_files or member_files:
        # `os:` is the runtime half of CMDCTRL.
        lines.append("  os:")
        # The matcher tries `linux_gnome` / `linux_kde` before `linux` on those
        # desktops, so the branch order here is cosmetic.
        for branch, branch_files in ((PLAT_MACOS, mac_files), (PLAT_LINUX, lnx_files),
                                     *member_files):
            if not branch_files:
                continue
            lines.append(f"    {branch}:")
            lines.append(f"      overlay: {_overlay_value(branch_files)}")
            if title:
                # ⚠️ A matching `os:` branch REPLACES the outer entry, so the title
                # constraint is repeated inside it.
                lines.append(f"      title: {title}")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("bindings", type=Path, help="binding YAML file for the app")
    ap.add_argument("--out-dir", type=Path,
                    default=REPO_ROOT / "polyhost" / "res" / "overlays",
                    help="where to write the overlay PNGs (default: polyhost/res/overlays/)")
    ap.add_argument("--preview", type=Path, default=None,
                    help="also write scaled contact-sheet previews to this dir")
    ap.add_argument("--dry-run", action="store_true",
                    help="render + report but do not write the overlay PNGs")
    args = ap.parse_args()

    spec = yaml.safe_load(args.bindings.read_text())
    spec["_spec_path"] = str(args.bindings)
    base_dir = args.bindings.resolve().parent
    result = generate(spec, base_dir)
    spec["_result"] = result

    # A macOS set only when CMDCTRL or a macOS-scoped binding needs one.
    mac_result = generate(spec, base_dir, platform=PLAT_MACOS) if spec_needs_macos_set(spec) else None

    # A Linux set only when a binding distinguishes Linux from the default.
    lnx_result = generate(spec, base_dir, platform=PLAT_LINUX) if spec_needs_linux_set(spec) else None

    # Same rule one level down: a desktop gets its own set only when a binding
    # names it; otherwise the matcher's desktop -> Linux fallback already fits.
    member_results = {}
    for m in LINUX_MEMBERS:
        res = generate(spec, base_dir, platform=m) if spec_needs_member_set(spec, m) else None
        if res:
            member_results[m] = res

    mac_output = lnx_output = None
    member_outputs = {}
    # Resolve all stems before writing, so a collision aborts with the tree untouched.
    try:
        if mac_result:
            mac_output = macos_output(spec)
        if lnx_result:
            lnx_output = linux_output(spec)
        for m in member_results:
            member_outputs[m] = member_output(spec, m)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    # The DEFAULT set is dropped when it holds only the ESC mark and a platform set
    # has shortcuts (GarageBand). A mark-only platform set is still written: it
    # keeps the default shortcuts off that platform.
    if only_program_mark(result) and any(
            r is not None and not only_program_mark(r)
            for r in (mac_result, lnx_result, *member_results.values())):
        spec["_skip_default"] = True
    spec["_result_macos"] = mac_result
    spec["_result_linux"] = lnx_result
    for m in LINUX_MEMBERS:
        spec["_result_" + m] = member_results.get(m)

    def report(res: dict, what: str) -> None:
        print(f"Placed {len(res['placed'])} overlays for {spec.get('app', '?')}{what}:")
        for p in res["placed"]:
            print(f"  {p['key']:<18} {p['mod']:<11} ch={p['ch']} cell={p['cell']}  <- {p['src']}")
        for w in res["warnings"]:
            print(f"  ! {w}")

    if spec.get("_skip_default"):
        print(f"Skipped the default set of {spec.get('app', '?')}: only the program mark, "
              "no binding applies there")
        for w in result["warnings"]:
            print(f"  ! {w}")
    else:
        report(result, "")
    if mac_result:
        report(mac_result, " (macOS, CMDCTRL -> Cmd)")
    if lnx_result:
        report(lnx_result, " (Linux)")
    for m, res in member_results.items():
        report(res, f" ({m})")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    if not args.dry_run:
        for res, output in (*([(result, spec["output"])] if not spec.get("_skip_default") else ()),
                            *([(mac_result, mac_output)] if mac_result else ()),
                            *([(lnx_result, lnx_output)] if lnx_result else ()),
                            *((res, member_outputs[m]) for m, res in member_results.items())):
            for tier, suffix in TIER_SUFFIX.items():
                if res[tier] is not None:
                    path = args.out_dir / f"{output}{suffix}"
                    save_png(res[tier], path, res.get("no_legend", {}).get(tier, ()))
                    print(f"Wrote {path}")

    if args.preview:
        for p in (write_preview(result, args.preview) if not spec.get("_skip_default") else ()):
            print(f"Preview {p}")
        if mac_result:
            for p in write_preview(mac_result, args.preview, name="overlay_preview_macos.png"):
                print(f"Preview {p}")
        if lnx_result:
            for p in write_preview(lnx_result, args.preview, name="overlay_preview_linux.png"):
                print(f"Preview {p}")
        for m, res in member_results.items():
            for p in write_preview(res, args.preview, name=f"overlay_preview_{m}.png"):
                print(f"Preview {p}")

    print("\n--- paste into polyhost/res/overlay-mapping.poly.yaml ---")
    print(mapping_stanza(spec, str(args.out_dir)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
