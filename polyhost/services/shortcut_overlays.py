"""Turn an application's harvested shortcuts into keycap overlay masks.

`shortcut_source` finds that Ctrl+S is "Save", `shortcut_icons` maps "Save"
to the concept `save`, `icon_catalog` draws it in a 72x40 frame; this module
joins them and decides WHICH KEY each mask goes on.

No device or network access: `plan()` and `render()` are testable offline.
"""

from __future__ import annotations

from dataclasses import dataclass

from polyhost.services import icon_catalog, shortcut_icons
from polyhost.services.shortcut_source.model import (
    MOD_ALT, MOD_CTRL, MOD_GUI, displayable_hid)

# ⚠️ NO cap on shortcuts per app: a 48-slot cap dropped F1, F2 and Find in
# Files from Kate. Cost is DISTINCT images, not keys:
# `render` draws one mask per concept and identical images share a pool slot.
# ⚠️ The ONE limit is 600 distinct IMAGES per switch
# (`device_settings.OVERLAY_POOL_CAPACITY`), enforced on the send path; past it
# extra keys stay blank (overlay_cache.get_or_allocate).

# Below this a label is better left alone: the keycap already says what the key
# is, and a wrong icon is worse than none (the same reasoning that keeps
# app-slug matching strict). `match()` itself refuses anything under 0.6.

# A derived name is a real hit but a weaker one than a curated concept, so it
# sorts BELOW every lexicon match when two shortcuts contend for one key.
# Deliberately under `match()`'s own 0.6
# floor for the same reason: it is the answer of last resort.
DERIVED_CONFIDENCE = 0.5
MIN_CONFIDENCE = 0.85


# Why a harvested shortcut got no icon. These are the words the log prints, so
# they are phrased as what the READER has to do about it — the three want
# genuinely different fixes and a single "no icon" line cannot say which.
NO_KEYCAP = "the keyboard has no keycap for that key"
NO_MODIFIER = "a bare keypress on a key that types a character"
NO_CONCEPT = "no icon concept matched the label"
NO_CATALOG_ICON = "the concept has no catalog icon, only a font-pack glyph"

# ⚠️ Keys that INSERT A CHARACTER, where a bare-keypress shortcut must not be
# drawn: 0x04..0x38 (letters, digits, Enter, Backspace, Tab, Space,
# punctuation) minus Esc. Keys above type nothing, so bare shortcuts there are
# kept.
# ⚠️ Esc is also where the PROGRAM MARK goes.
_HID_ESC = 0x29
_TYPING_HID = frozenset(range(0x04, 0x39)) - {_HID_ESC}

# The modifiers that make a keypress a SHORTCUT rather than typing. ⚠️ Shift is
# NOT one of them -- Shift+E is a capital E, so its overlay lands on the Shift
# layer of a key that still types.
_REAL_MODS = MOD_CTRL | MOD_ALT | MOD_GUI


def needs_a_modifier(hid, mods) -> bool:
    """Would drawing this shortcut promise an action the key will not perform?

    ⚠️ **A bare-key "shortcut" on a letter is always wrong**: an unmodified
    chord is drawn over the letter the key types. macOS Safari got
    icons on `D`, `E`, `F` from items needing fn/globe, which the Carbon mask
    does not carry. A bare F5, Home or arrow types nothing and is kept.

    Pure and separate from `plan_report`, so it can be tested over every HID
    usage.
    """
    if hid is None or hid not in _TYPING_HID:
        return False
    return not (int(mods or 0) & _REAL_MODS)


# HID usage -> the name a person would type, for the log only. Letters and
# digits are derived; everything else that a shortcut realistically lands on is
# named here, and anything unnamed prints as its usage id rather than guessing.
_KEY_NAMES = {0x28: "Enter", 0x29: "Esc", 0x2A: "Backspace", 0x2B: "Tab",
              0x2C: "Space", 0x2D: "-", 0x2E: "=", 0x2F: "[", 0x30: "]",
              0x31: "\\", 0x33: ";", 0x34: "'", 0x35: "`", 0x36: ",",
              0x37: ".", 0x38: "/", 0x46: "PrtScn", 0x47: "ScrollLock",
              0x48: "Pause", 0x49: "Insert", 0x4A: "Home", 0x4B: "PgUp",
              0x4C: "Delete", 0x4D: "End", 0x4E: "PgDn", 0x4F: "Right",
              0x50: "Left", 0x51: "Down", 0x52: "Up", 0x53: "NumLock",
              0x65: "Menu"}
for _i in range(12):
    _KEY_NAMES[0x3A + _i] = f"F{_i + 1}"
_MOD_NAMES = ((0x01, "Ctrl"), (0x02, "Shift"), (0x04, "Alt"), (0x08, "GUI"))


def key_name(hid) -> str:
    if hid is None:
        return "?"
    if 0x04 <= hid <= 0x1D:
        return chr(ord("A") + hid - 0x04)
    if 0x1E <= hid <= 0x26:
        return chr(ord("1") + hid - 0x1E)
    if hid == 0x27:
        return "0"
    return _KEY_NAMES.get(hid, f"0x{hid:02x}")


def pretty_key(mods: int, hid) -> str:
    """`Ctrl+Shift+S` — how the log names one (modifier, keycode)."""
    return "+".join([n for bit, n in _MOD_NAMES if mods & bit] + [key_name(hid)])


def describe(sc) -> str:
    """`Ctrl+S 'Save'` — one harvested shortcut, for a refusal line."""
    label = (getattr(sc, "label", "") or "").strip()
    key = pretty_key(int(getattr(sc, "mods", 0) or 0), getattr(sc, "hid", None))
    return f"{key} {label!r}" if label else key


@dataclass(frozen=True)
class Plan:
    """What `plan_report` decided: the slots, and what it refused and why."""
    slots: list
    refused: dict          # reason -> [describe(sc), ...]

    def summary(self) -> str:
        """`20 drawn, 2 refused (no icon concept matched the label: ...)`."""
        parts = [f"{len(self.slots)} drawn"]
        for why, items in sorted(self.refused.items()):
            parts.append(f"{len(items)} because {why}")
        return ", ".join(parts)


@dataclass(frozen=True)
class Slot:
    """One icon, bound to one (modifier, keycode) of one application."""
    modifier: int           # the L/R-folded QMK nibble — see the note in plan()
    keycode: int
    concept: str
    icon: str               # catalog icon name
    label: str              # the app's own wording, for the log and curation
    confidence: float


def plan(shortcuts, hints: dict | None = None,
         min_confidence: float = MIN_CONFIDENCE,
         known_names=None, app: str | None = None) -> list[Slot]:
    """The slots alone — see `plan_report` for what was refused and why."""
    return plan_report(shortcuts, hints, min_confidence, known_names,
                       app).slots


def plan_report(shortcuts, hints: dict | None = None,
                min_confidence: float = MIN_CONFIDENCE,
                known_names=None,
                app: str | None = None) -> "Plan":
    """Decide which harvested shortcuts get an icon, and on which key.

    Returns the REFUSALS too: they are what the user sees missing and the input
    for curation, and the reasons need different fixes.

    ⚠️ `Shortcut.mods` IS `Modifier`'s value: both are the L/R-folded QMK nibble
    (bit0 Ctrl, bit1 Shift, bit2 Alt, bit3 GUI) from `overlay_mod_variant()`,
    defined separately in `shortcut_source.model` and `device.keys`; a test pins
    the agreement.

    Dropped here, silently:
      * the key has no keycap slot (`displayable_hid`: keypad or media key);
      * no concept clears `min_confidence` (the label goes to curation);
      * the concept has only a font-pack codepoint, no CATALOG name (this path
        renders pixels);
      * something better already claimed that (modifier, keycode).

    NOT dropped: a shortcut with NO modifier on a non-typing key (F5, Delete),
    as hand-made templates do.
    """
    hints = shortcut_icons.load_hints() if hints is None else hints
    best: dict[tuple[int, int], Slot] = {}
    refused: dict[str, list[str]] = {}

    def refuse(why, sc):
        refused.setdefault(why, []).append(describe(sc))

    for sc in shortcuts:
        hid = getattr(sc, "hid", None)
        if not displayable_hid(hid):
            refuse(NO_KEYCAP, sc)
            continue
        mods = int(getattr(sc, "mods", 0) or 0)
        if not 0 <= mods <= 0x0F:
            refuse(NO_KEYCAP, sc)
            continue
        if needs_a_modifier(hid, mods):
            # ⚠️ Before the icon lookup, not after: a bare letter must be
            # refused whether or not its label happens to match a concept, and
            # refusing it here also keeps a bare letter from taking a key
            # slot from a real shortcut on the same key.
            refuse(NO_MODIFIER, sc)
            continue
        # ⚠️ No empty-label guard here, deliberately: `match()` normalizes and
        # refuses "" on its own, so one would be dead code. Mutation-checked --
        # removing a guard that nothing can reach is the one mutation a suite
        # CANNOT catch, and the escape is what said the guard was redundant.
        label = (getattr(sc, "label", "") or "").strip()
        hit = shortcut_icons.match(label, min_confidence=min_confidence,
                                   allow_fuzzy=True, hints=hints)
        concept, icon, confidence = None, None, 0.0
        if hit is not None and hit.confidence >= min_confidence and hit.icon:
            # ⚠️ QUALIFIED (`fluent:copy`), not the bare Material spelling the
            # lexicon stores. Which catalog draws a concept is a property of the
            # concept, so it has to travel with the slot -- the alternative is a
            # second lookup at render time that can disagree with this one.
            concept, confidence = hit.concept, hit.confidence
            icon = shortcut_icons.icon_for(concept) or hit.icon
        elif known_names:
            # ⚠️ The lexicon answers FIRST (precision); this is recall: the first
            # derivable catalog name the fetched table carries. Over 46 real labels this
            # rescued 5 the lexicon missed.
            #
            # `known_names` rejects, as the 404 does for `app_icons.candidates()`. Without
            # a table the fall-back is skipped.
            # ⚠️ `app` stops a derivation naming the focused app ("Hide Terminal"); None
            # only loses that rejection.
            derived = next((n for n in shortcut_icons.derive_names(label, app)
                            if n in known_names), None)
            if derived:
                # `known_names` is the MATERIAL table, so a derivation is a
                # Material name by construction -- Fluent's vocabulary is its
                # own and nothing derives into it (see FLUENT_ICONS).
                concept, confidence = derived, DERIVED_CONFIDENCE
                icon = f"{icon_catalog.MATERIAL}:{derived}"
        if not icon:
            refuse(NO_CONCEPT if (hit is None or not hit.icon
                                  or hit.confidence < min_confidence)
                   else NO_CATALOG_ICON, sc)
            continue
        slot = Slot(modifier=mods, keycode=int(hid), concept=concept,
                    icon=icon, label=label, confidence=confidence)
        # Two shortcuts on one key: keep the more confident, and on a tie the
        # first seen, so the result does not depend on dict ordering upstream.
        current = best.get((mods, slot.keycode))
        if current is None or slot.confidence > current.confidence:
            best[(mods, slot.keycode)] = slot
    out = sorted(best.values(), key=lambda s: (-s.confidence, s.modifier, s.keycode))
    return Plan(out, refused)


def icon_names(slots) -> list[str]:
    """The QUALIFIED catalog names this plan needs, e.g. `fluent:copy`."""
    return sorted({s.icon for s in slots if s.icon})


def icon_names_by_face(slots) -> dict:
    """{face: [bare name, ...]} — one subset request per catalog.

    ⚠️ Grouped: Material serves a named subset, Fluent one whole font.
    """
    out: dict[str, set] = {}
    for slot in slots:
        if not slot.icon:
            continue
        face, name = icon_catalog.split_face(slot.icon)
        out.setdefault(face, set()).add(name)
    return {face: sorted(names) for face, names in out.items()}


def lexicon_names_by_face(hints: dict | None = None) -> dict:
    """{face: [bare name, ...]} for EVERY icon the tables can ever ask for.

    ⚠️ Makes the Material subset ONE cached file: `subset_path` keys on the name
    set, so per-app sets would cost a new request (300-800 ms) for every new
    app. The whole lexicon is ~12 KB vs ~5 KB for one app's subset.

    Fluent ignores it (one whole font).

    The call site still adds the app's own derived names: this set is a floor,
    not a ceiling.
    """
    out: dict[str, set] = {}

    def add(qualified: str):
        if not qualified:
            return
        face, name = icon_catalog.split_face(qualified)
        if name:
            out.setdefault(face, set()).add(name)

    for concept in shortcut_icons.LEXICON:
        add(shortcut_icons.icon_for(concept))
    table = shortcut_icons.load_hints() if hints is None else hints
    for value in table.values():
        add(shortcut_icons.resolve_hint_icon(value))
    return {face: sorted(names) for face, names in out.items()}


def source_name(concept: str, height: int, placement: str,
                face: str = icon_catalog.DEFAULT_FACE) -> str:
    """The pseudo-filename a concept's mask is cached and mapped under.

    ⚠️ THE NAME IS THE MRU CACHE KEY, and an exact key hit is returned WITHOUT
    comparing bytes (`overlay_cache.get_or_allocate`), so everything that changes
    the pixels must be in it: face, height and corner. Otherwise the device keeps
    the old mask until a reconnect.

    Keyed on the CONCEPT, not the app (unlike `@prog:<slug>`): Save on Ctrl+S
    is the same pixels in Word and Notepad, so they share one slot and upload.
    """
    return f"@sc:{face}:{concept}:{height}{placement}"


def render(slots, font_path: str, codepoints: dict,
           height: int | None = None, placement: str | None = None,
           face: str | None = None) -> dict:
    """{source_name: {(modifier, keycode): mask}} for everything drawable.

    Draws ONE catalog's slots (`font_path`/`codepoints` belong to `face`); the
    caller loops over faces and merges.

    One mask per CONCEPT, reused for every key it lands on (one pool slot).

    A concept the font lacks is dropped: `icon_catalog.render_overlay` returns
    None rather than drawing `.notdef`.
    """
    height = icon_catalog.icon_height() if height is None else height
    placement = icon_catalog.icon_placement() if placement is None else placement
    face = icon_catalog.DEFAULT_FACE if face is None else face
    masks: dict[str, object] = {}
    out: dict[str, dict] = {}
    for slot in slots:
        slot_face, bare = icon_catalog.split_face(slot.icon)
        if slot_face != face:
            continue
        if slot.concept not in masks:
            masks[slot.concept] = icon_catalog.render_overlay(
                bare, font_path, codepoints, height=height,
                placement=placement)
        mask = masks[slot.concept]
        if mask is None:
            continue
        name = source_name(slot.concept, height, placement, face)
        out.setdefault(name, {})[(slot.modifier, slot.keycode)] = mask
    return out
