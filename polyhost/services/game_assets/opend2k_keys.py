"""OpenD2K's control scheme, from its settings.ini, as key bindings.

OpenD2K 0.0.4 has fixed keys in two schemes (src/platform/keybindings.cpp),
chosen in Options -> Controls and saved as ``controls=modern`` or
``controls=original`` in settings.ini (``game_assets/opend2k.py`` says where).
The overlay draws the "Original" keys. In "Modern" the only key the overlay
draws that moves is "make primary building": P -> Shift+P (P then opens the
in-game menu, which the overlay does not draw). The 3D camera keys that
"Modern" adds (Q, E and Home in the 3D view) are not drawn either.

The game does not save key bindings yet; its README plans rebinding for 0.0.5.
Only the commands named here change, so ``BINDINGS_COMPLETE`` is False.

The overlay spec names this source with ``bindings: opend2k`` in its
``game_assets:`` block.
"""
from __future__ import annotations

from pathlib import Path

from polyhost.services.game_assets import opend2k

BINDINGS_COMPLETE = False
MAX_FILE = opend2k.MAX_SETTINGS

MODERN = {"SetPrimary": ["SHIFT+P"]}


def find() -> Path | None:
    """The settings.ini of the system folder, or None. The portable folders
    need the running game's folder, which a bindings source is not given."""
    return opend2k.settings_file()


def bindings(path, data: bytes | None = None) -> dict | None:
    """The keys the chosen scheme moves, or None without a file. `data` is
    the file's content when the caller has read it already."""
    if path is None:
        return None
    if data is None:
        with open(path, "rb") as f:
            data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError(f"{Path(path).name} is larger than this reader opens")
    scheme = opend2k.parse_settings(data).get("controls", "original").lower()
    return dict(MODERN) if scheme == "modern" else {}
