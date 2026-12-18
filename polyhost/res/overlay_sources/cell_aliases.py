"""Look-alike icons combined: a drawing that is replaced by another one.

The maintainer's review of 2026-12-18 combined icons that look almost the same
and that no app uses side by side. ``aliases/aliases.yaml`` maps the packed
pixels of a drawn key cell (its ``key``, the first 16 hex digits of the
SHA-256 of the 360-byte frame) to the drawing that replaces it,
``aliases/<key>.png`` (72x40, the opaque pixels are lit). The generator swaps
a cell whose pixels are listed, whatever drew it (an SVG, a PNG), so the two
are one library icon.

Rules:
* Two drawings whose names carry different numbers are never combined
  (``tab3`` and ``tab4`` differ in one digit and look alike).
* An entry keyed by pixels goes stale when the renderer changes that drawing;
  ``build_icon_library.py --near-duplicates`` lists entries no template hits.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

import numpy as np

ALIAS_DIR = Path(__file__).resolve().parent / "aliases"
TABLE = ALIAS_DIR / "aliases.yaml"
HITS: set[str] = set()


def key(mask: np.ndarray) -> str:
    return hashlib.sha256(np.packbits(mask.astype(bool)).tobytes()).hexdigest()[:16]


@lru_cache(maxsize=None)
def _entries(path: Path = TABLE) -> dict[str, dict]:
    import yaml
    if not Path(path).exists():
        return {}
    return {str(k): dict(v) for k, v in (yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}).items()}


def table(path: Path = TABLE) -> dict[str, str]:
    """{source key: target key}."""
    return {k: str(v["becomes"]) for k, v in _entries(path).items()}


@lru_cache(maxsize=None)
def _target(name: str) -> np.ndarray:
    from PIL import Image
    alpha = np.asarray(Image.open(ALIAS_DIR / f"{name}.png").convert("RGBA").getchannel("A"))
    return alpha > 127


def apply(mask: np.ndarray, app: str = "") -> np.ndarray:
    """`mask`, or the drawing that replaces it.

    An entry's ``except`` lists apps (spec paths, e.g. ``protools``) that keep
    the drawing: an app that draws both icons for two different actions."""
    e = _entries()
    if not e:
        return mask
    k = key(mask)
    if k not in e:
        return mask
    HITS.add(k)
    if app and any(app == x or app.startswith(x + "/") for x in e[k].get("except", [])):
        return mask
    return _target(str(e[k]["becomes"])).copy()
