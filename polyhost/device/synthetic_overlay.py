"""An overlay source that is not a file — a converter built from rendered masks.

`send_overlays_mru` only calls `extract_overlays(modifier)` -> `{keycode:
OverlayData}`, so an in-memory converter uses the whole transport (MRU cache,
pool, ROI/RLE encoders, mapping commit) with no firmware change. It carries the
generic icon fall-back: the program mark on ESC and shortcut icons.

⚠️ THE NAME IS THE CACHE KEY, so it must identify the CONTENT. The MRU cache keys
on (basename, modifier, keycode); a fixed `@prog` would serve GIMP's mark for
Inkscape with no upload. Hence `@prog:<slug>`.
"""

from __future__ import annotations

SYNTHETIC_PREFIX = "@"
PROGRAM_PREFIX = "@prog:"


def program_name(slug: str) -> str:
    """The pseudo-filename an app's mark is cached and mapped under."""
    return f"{PROGRAM_PREFIX}{slug}"


def is_synthetic(filename: str) -> bool:
    return bool(filename) and filename.startswith(SYNTHETIC_PREFIX)


class SyntheticConverter:
    """Duck-typed stand-in for `ImageConverter`, over already-rendered overlays.

    Only the two methods `send_overlays_mru` calls are implemented.

    `modifier_invariant` declares every variant is the SAME image, so the send
    loop keys it once. False for file-backed converters (`*.mods.png` differs
    per channel).
    """

    def __init__(self, overlays: dict, modifier_invariant: bool = False):
        # {Modifier: {keycode: OverlayData}} — keyed by the Modifier enum member,
        # because that is what the send loop iterates.
        self._overlays = {mod: dict(keys) for mod, keys in overlays.items() if keys}
        self.modifier_invariant = modifier_invariant

    def open(self, filename) -> bool:       # noqa: ARG002 - signature parity
        return True

    def extract_overlays(self, modifier):
        return self._overlays.get(modifier)

    def __len__(self):
        return sum(len(v) for v in self._overlays.values())


def program_converter(device_settings, keycode, mask):
    """The program mark as an overlay source for ONE device, on EVERY variant.

    ⚠️ Built per device: `OverlayData` derives its message counts from that
    device's `DeviceSettings`.

    Returns None when the mask has no ink (`OverlayData` refuses an all-black
    image).

    ⚠️ The mark is offered under every modifier, as template apps do, so it does
    not vanish while a modifier is held. It costs ONE upload: N display indices
    may point at one pool slot, and `modifier_invariant` makes the MRU key
    modifier-free. ⚠️ Do NOT allocate a slot per variant: the pool holds 600 and
    one menubar app takes ~20.

    One read-only `OverlayData` is shared across variants (no re-encoding).
    Variants a keyboard cannot address are dropped by the send loop
    (`LEGACY_MAX_MODIFIER_VALUE` on pre-v12): 9 mappings there, 16 on current.
    """
    from polyhost.device.keys import Modifier
    from polyhost.device.overlay_data import OverlayData
    try:
        data = OverlayData(device_settings, mask)
    except ValueError:
        return None
    return SyntheticConverter({mod: {keycode: data} for mod in Modifier},
                              modifier_invariant=True)


SHORTCUT_PREFIX = "@sc:"


def is_shortcut(filename: str) -> bool:
    return bool(filename) and filename.startswith(SHORTCUT_PREFIX)


def shortcut_converter(device_settings, keys):
    """One icon's overlay source, on every (modifier, keycode) it lands on.

    `keys` is {(modifier_value, keycode): mask} for ONE concept, as
    `shortcut_overlays.render()` produces. One converter per concept: the same
    icon on Ctrl+S in two apps is one pool slot and one upload.

    ⚠️ `Modifier`'s value IS the harvested nibble; an unknown value is dropped.
    Returns None when nothing survives.

    ⚠️ NOT modifier-invariant: Ctrl+S and Ctrl+Shift+S are different statements
    and are keyed separately.
    """
    from polyhost.device.keys import Modifier
    from polyhost.device.overlay_data import OverlayData
    overlays: dict = {}
    for (modifier_value, keycode), mask in (keys or {}).items():
        try:
            modifier = Modifier(modifier_value)
        except ValueError:
            continue
        try:
            data = OverlayData(device_settings, mask)
        except ValueError:
            continue                    # all-black: nothing to draw
        overlays.setdefault(modifier, {})[keycode] = data
    if not overlays:
        return None
    return SyntheticConverter(overlays)
