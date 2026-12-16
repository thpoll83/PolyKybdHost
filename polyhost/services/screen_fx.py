"""Screen effects (cmd 52, firmware protocol 42): the particle engine's request.

The keyboard knows no effect by name. A spec says what to draw and how it moves; this
module checks it against the firmware's limits and encodes it into the cmd 52 payload.
The presets (snow, rain, ...) are specs. Wire format: qmk_firmware
`keyboards/polykybd/base/screen_fx_plan.h`.

A spec is a dict. Speeds are in pixels per frame (0.25 steps); the keyboard's board is
1673 x 563 px for both halves (gaps between keys included), a keycap display is 72 x 40 px.

    sprites   1..4 sprites; a sprite is up to 8 strings of up to 8 characters,
              '#' for a lit pixel and '.' for a dark one. Centred on the particle.
    count     1..48 particles per keyboard half (default 18)
    vx, vy    -8..8 px per frame (default 0); positive vy is down
    jitter    0..4 px per frame added at random to each particle's speed (default 0)
    drift     0..4 px of sideways wobble (default 0); period 4..64 frames (default 16)
    spawn     top, bottom, left, right, anywhere or burst (default top); an edge needs a
              speed that moves onto the board (top: vy > 0 or gravity, bottom: vy < 0, ...)
    speed     burst only, and required there: 0.25..8 px per frame. Every particle starts
              at one random point and flies in a random direction; vx is not used, vy is a
              constant drift. A burst needs life; a new one starts when all sparks are over.
    gravity   0..1 px per frame added to the falling speed every frame (default 0); a
              bottom spawn with gravity must rise 48 px (gravity 0.25 needs vy <= -5)
    life      0..255 frames until a particle reappears; 0 = when it leaves (default 0)
    halo      a black ring around each lit pixel, so it shows over a legend (default true)
    scale     1, 2 or 4: every sprite at normal, double (16x16 px) or 4x (32x32 px) size,
              or a list with one value per sprite to mix small and large ones; the
              scaled sprites of one effect all have the same size, so a list holds 1
              and either 2 or 4 (default 1)
    smooth    scale with EPX instead of plain pixel doubling: diagonal edges get half
              steps (default false; needs a scaled sprite)
    per_key   every particle shows on every key, each key at its own offset, and wraps
              around inside the key: `count` particles give `count` sprites per key, for a
              snowstorm (default false). Needs spawn anywhere, which is the default
              with it.
    frame_ms  100..1000 ms between frames (default 200)
"""
from __future__ import annotations

import copy

OP_STOP = 0
OP_START = 1

MAX_SECS = 300
MAX_SPRITES = 4
MAX_COUNT = 48
MIN_FRAME_MS, MAX_FRAME_MS = 100, 1000
MAX_SPEED_PX = 8          # the firmware counts quarter pixels: 32
MAX_JITTER_PX = 4         # 16 quarter pixels
MAX_DRIFT = 4
MIN_PERIOD, MAX_PERIOD = 4, 64
MAX_LIFE = 255
MAX_GRAVITY_PX = 1        # 4 quarter pixels per frame, per frame
MIN_RISE_PX = 48          # a bottom spawn with gravity must rise this far (firmware rule)
SPAWNS = ("top", "bottom", "left", "right", "anywhere", "burst")
PAYLOAD_LEN = 48          # bytes [2..49] of the report

ON, OFF = "#", "."
SPEC_KEYS = {"sprites", "count", "vx", "vy", "jitter", "drift", "period", "spawn", "life",
             "halo", "frame_ms", "speed", "gravity", "per_key", "scale", "smooth"}
FLAG_HALO, FLAG_PER_KEY = 0x01, 0x02
FLAG_QUAD, FLAG_EPX = 0x04, 0x08   # scaled sprites at 4x; EPX instead of doubling
FLAG_DOUBLE_0 = 0x10      # bit 4 + n: sprite n is scaled

PRESETS = {
    "snow": {
        "sprites": [["#"], [".#.", "###", ".#."], ["#.#", ".#.", "#.#"]],
        "count": 18, "vy": 2, "jitter": 1, "drift": 1, "period": 16, "spawn": "top",
    },
    "rain": {
        "sprites": [["#", "#", "#", "#"], ["#", "#", "#"]],
        "count": 24, "vx": -1, "vy": 6, "jitter": 1, "spawn": "top", "frame_ms": 100,
    },
    "stars": {
        "sprites": [[".#.", "###", ".#."], ["#"], ["#.#", "...", "#.#"]],
        "count": 14, "spawn": "anywhere", "life": 6, "frame_ms": 250,
    },
    "bubbles": {
        "sprites": [[".##.", "#..#", "#..#", ".##."], [".#.", "#.#", ".#."]],
        "count": 12, "vy": -1.5, "jitter": 0.5, "drift": 2, "period": 20, "spawn": "bottom",
    },
    "fireworks": {
        "sprites": [["#"], [".#.", "###", ".#."], ["#.#", ".#.", "#.#"]],
        "count": 20, "spawn": "burst", "speed": 2.5, "jitter": 1, "gravity": 0.25,
        "life": 14, "frame_ms": 100,
    },
    "blizzard": {
        "sprites": [["#"], ["#"], ["##"], [".#.", "###", ".#."]],
        "count": 40, "vx": -1, "vy": 2.5, "jitter": 1, "drift": 1, "period": 12,
        "per_key": True, "halo": False, "frame_ms": 120,
    },
    "confetti": {
        "sprites": [["##", "##"], ["#.", ".#"], ["###"], ["#", "#"]],
        "count": 22, "vy": 1.5, "jitter": 1, "drift": 2, "period": 12, "spawn": "top",
    },
}


def preset_names():
    return sorted(PRESETS)


def preset(name):
    """A copy of the preset `name`, or ValueError."""
    if name not in PRESETS:
        raise ValueError(f"unknown effect {name!r}; known: {', '.join(preset_names())}")
    return copy.deepcopy(PRESETS[name])


def _int(spec, key, default, lo, hi):
    v = spec.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{key} is a whole number from {lo} to {hi}, not {v!r}")
    return v


def _quarter(spec, key, default, limit, signed):
    """A speed in px per frame, to quarter pixels."""
    v = spec.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{key} is a number of pixels per frame, not {v!r}")
    lo = -limit if signed else 0
    # The range first: it also refuses inf and nan, which int() cannot convert.
    if not lo <= v <= limit or (v * 4) != int(v * 4):
        raise ValueError(f"{key} is {lo}..{limit} px per frame in steps of 0.25, not {v!r}")
    return int(v * 4)


def sprite_rows(sprite):
    """Rows of up to 8 strings of up to 8 '#'/'.' to 8 bytes, centred in the 8x8 cell."""
    if (not isinstance(sprite, (list, tuple)) or not 1 <= len(sprite) <= 8
            or not all(isinstance(r, str) and 1 <= len(r) <= 8 for r in sprite)):
        raise ValueError("a sprite is 1 to 8 strings of 1 to 8 characters")
    if any(c not in (ON, OFF) for r in sprite for c in r):
        raise ValueError(f"a sprite uses only {ON!r} (lit) and {OFF!r} (dark)")
    if not any(ON in r for r in sprite):
        raise ValueError("a sprite needs at least one lit pixel")
    width = max(len(r) for r in sprite)
    top, left = (8 - len(sprite)) // 2, (8 - width) // 2
    rows = [0] * 8
    for y, r in enumerate(sprite):
        for x, c in enumerate(r):
            if c == ON:
                rows[top + y] |= 0x80 >> (left + x)
    return bytes(rows)


def _scale_bits(scale, smooth, n_sprites):
    """`scale` (1, 2, 4, or a list of them per sprite) and `smooth` to flag bits 2..7."""
    if isinstance(scale, (list, tuple)):
        if len(scale) != n_sprites:
            raise ValueError(f"scale lists one value per sprite: {n_sprites}, not {len(scale)}")
        scales = list(scale)
    else:
        scales = [scale] * n_sprites
    if any(isinstance(v, bool) or not isinstance(v, int) or v not in (1, 2, 4) for v in scales):
        raise ValueError(f"scale is 1, 2 or 4, or a list of them per sprite, not {scale!r}")
    if 2 in scales and 4 in scales:
        raise ValueError("the scaled sprites of one effect have one size: 2 or 4, not both")
    if not isinstance(smooth, bool):
        raise ValueError(f"smooth is true or false, not {smooth!r}")
    bits = sum(FLAG_DOUBLE_0 << i for i, v in enumerate(scales) if v > 1)
    if smooth and not bits:
        raise ValueError("smooth needs a scaled sprite (scale 2 or 4)")
    return bits | (FLAG_QUAD if 4 in scales else 0) | (FLAG_EPX if smooth else 0)


def encode(spec, seconds):
    """The cmd 52 start payload (PAYLOAD_LEN bytes, from report byte [2]), or ValueError."""
    if not isinstance(spec, dict):
        raise ValueError("the effect spec is an object")
    unknown = set(spec) - SPEC_KEYS
    if unknown:
        raise ValueError(f"unknown spec fields: {', '.join(sorted(unknown))}")
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= MAX_SECS:
        raise ValueError(f"seconds is a whole number from 1 to {MAX_SECS}, not {seconds!r}")
    sprites = spec.get("sprites")
    if not isinstance(sprites, (list, tuple)) or not 1 <= len(sprites) <= MAX_SPRITES:
        raise ValueError(f"sprites is a list of 1 to {MAX_SPRITES} sprites")
    sprite_bytes = b"".join(sprite_rows(s) for s in sprites)
    count = _int(spec, "count", 18, 1, MAX_COUNT)
    per_key = spec.get("per_key", False)
    if not isinstance(per_key, bool):
        raise ValueError(f"per_key is true or false, not {per_key!r}")
    spawn = spec.get("spawn", "anywhere" if per_key else "top")
    if per_key and spawn != "anywhere":
        raise ValueError("per_key needs spawn anywhere: particles wrap inside each key")
    if spawn not in SPAWNS:
        raise ValueError(f"spawn is one of {', '.join(SPAWNS)}, not {spawn!r}")
    if spawn == "burst":
        if "vx" in spec:
            raise ValueError("a burst takes speed, not vx")
        if "speed" not in spec:
            raise ValueError("a burst needs a speed")
        vx = _quarter(spec, "speed", 0, MAX_SPEED_PX, False)
        if vx == 0:
            raise ValueError("speed is above 0")
    else:
        if "speed" in spec:
            raise ValueError("speed goes with spawn burst only; use vx and vy")
        vx = _quarter(spec, "vx", 0, MAX_SPEED_PX, True)
    vy = _quarter(spec, "vy", 0, MAX_SPEED_PX, True)
    gravity = _quarter(spec, "gravity", 0, MAX_GRAVITY_PX, False)
    jitter = _quarter(spec, "jitter", 0, MAX_JITTER_PX, False)
    drift = _int(spec, "drift", 0, 0, MAX_DRIFT)
    period = _int(spec, "period", 16, MIN_PERIOD, MAX_PERIOD)
    life = _int(spec, "life", 0, 0, MAX_LIFE)
    frame_ms = _int(spec, "frame_ms", 200, MIN_FRAME_MS, MAX_FRAME_MS)
    needs = {"top": vy > 0 or (vy == 0 and gravity > 0), "bottom": vy < 0, "left": vx > 0,
             "right": vx < 0}
    if not needs.get(spawn, True):
        raise ValueError(f"spawn {spawn} needs a speed that moves onto the board "
                         "(top: vy > 0 or gravity, bottom: vy < 0, left: vx > 0, "
                         "right: vx < 0)")
    if spawn == "bottom" and gravity and vy * vy < 2 * gravity * 4 * MIN_RISE_PX:
        raise ValueError(f"with gravity, a bottom spawn needs an upward speed that rises "
                         f"{MIN_RISE_PX} px: vy^2 >= {2 * 4 * MIN_RISE_PX} x gravity, in "
                         f"quarter pixels (gravity 0.25 needs vy <= -5)")
    if spawn == "burst" and life == 0:
        raise ValueError("a burst needs a life of 1 to 255 frames")
    halo = spec.get("halo", True)
    if not isinstance(halo, bool):
        raise ValueError(f"halo is true or false, not {halo!r}")
    double = _scale_bits(spec.get("scale", 1), spec.get("smooth", False), len(sprites))
    payload = bytes([
        OP_START, count, len(sprites), vx & 0xFF, vy & 0xFF, jitter, drift, period,
        SPAWNS.index(spawn), life, (FLAG_HALO if halo else 0) | (FLAG_PER_KEY if per_key else 0) | double,
        gravity,
        seconds & 0xFF, seconds >> 8, frame_ms & 0xFF, frame_ms >> 8,
    ]) + sprite_bytes.ljust(MAX_SPRITES * 8, b"\0")
    assert len(payload) == PAYLOAD_LEN
    return payload
