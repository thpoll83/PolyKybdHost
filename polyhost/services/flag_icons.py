"""Flag icons of the drawn flags: the regional flags, Yiddish and the cuneiform languages.

The designs are the firmware's: services/regional_flag_designs.py is a byte-identical
copy of qmk_firmware keyboards/polykybd/fonts/regional_flags.py, whose ICONS maps each
drawn flag to a function from a 51x34 grid to a colour letter.

- A flag without a block list ships as res/flags/regional-<id>.png, and the flag of a
  language in lang_regions.CUSTOM_FLAG as custom-<id>.png, both written by
  scripts/build_flag_icons.py from these designs.
- A flag with a block list ships as no file. The tray draws it in memory, and only
  while its bit is in the mask the host sent for this location.
- A regional flag that reuses a country's glyph (Kanak, Taiwan) shows that country's
  flag icon.

No Qt here: render_rgba() returns raw pixels, which the tray turns into a QImage and
the build script into a PNG.
"""
from __future__ import annotations

SIZE, FLAG_W, FLAG_H, RADIUS = 72, 64, 43, 6
RGB = {"B": (0, 85, 164), "W": (255, 255, 255), "R": (239, 65, 53), "K": (20, 20, 20),
       "Y": (255, 206, 0), "G": (0, 146, 70), "L": (117, 170, 219), "O": (255, 153, 51),
       "D": (200, 16, 46)}
REGIONAL_PREFIX = "regional-"
CUSTOM_PREFIX = "custom-"


def designs():
    from polyhost.services import regional_flag_designs
    return regional_flag_designs


def _inside_rounded(x, y):
    """Whether (x, y) of the FLAG_W x FLAG_H flag lies inside its rounded corners."""
    r = RADIUS
    cx = r if x < r else (FLAG_W - 1 - r if x > FLAG_W - 1 - r else x)
    cy = r if y < r else (FLAG_H - 1 - r if y > FLAG_H - 1 - r else y)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def render_rgba(flag_id: str) -> bytes:
    """The SIZE x SIZE icon of a drawn flag as RGBA bytes: transparent, the flag
    FLAG_W x FLAG_H in the middle with rounded corners, like the bundled emoji icons."""
    d = designs()
    design = d.ICONS[flag_id]
    out = bytearray(SIZE * SIZE * 4)
    x0, y0 = (SIZE - FLAG_W) // 2, (SIZE - FLAG_H) // 2
    for y in range(FLAG_H):
        for x in range(FLAG_W):
            if not _inside_rounded(x, y):
                continue
            r, g, b = RGB[design(x * d.FW // FLAG_W, y * d.FH // FLAG_H)]
            o = ((y0 + y) * SIZE + x0 + x) * 4
            out[o:o + 4] = bytes((r, g, b, 255))
    return bytes(out)


def _sequence() -> str:
    """The `sequence` of the shipped lang_flags.json: one regional-indicator pair per
    flag glyph."""
    import json
    from polyhost.services import regional_flags
    try:
        with open(regional_flags._FLAGS_JSON, encoding="utf-8") as f:
            return json.load(f).get("sequence") or ""
    except (OSError, ValueError):
        return ""


def _country_of_glyph(glyph: int, sequence: str | None = None):
    """The country of an emoji flag glyph: its regional-indicator pair in `sequence`."""
    seq = [s.strip() for s in (_sequence() if sequence is None else sequence).split(",")]
    if not 0 <= glyph < len(seq):
        return None
    cps = seq[glyph].split()
    if len(cps) != 2:
        return None
    return "".join(chr(int(c, 16) - 0x1F1E6 + ord("A")) for c in cps)


def shipped_files(regional: dict) -> dict:
    """{file name: flag id} of every drawn flag icon that ships as a file: the regional
    flags without a block list, and those of lang_regions.CUSTOM_FLAG. `regional` is the "regional" record of
    lang_flags.json (services/regional_flags.load)."""
    from polyhost.services.lang_regions import CUSTOM_FLAG
    drawn = set(designs().ICONS)
    files = {f"{CUSTOM_PREFIX}{fid}.png": fid for fid in CUSTOM_FLAG.values()}
    for f in regional.get("flags", []):
        if f["id"] in drawn and not f.get("block"):
            files[f"{REGIONAL_PREFIX}{f['id']}.png"] = f["id"]
    return files


def regional_icon_source(lang: str, mask: int, regional: dict, sequence: str | None = None):
    """How to show the regional flag of a 4-char language code ("caES") whose bit is in
    `mask`, or None to show its usual flag:
    ("file", name) a shipped PNG, ("draw", flag id) drawn in memory, ("country", "NC")."""
    code = f"{lang[:2]}-{lang[2:]}"
    drawn = set(designs().ICONS)
    for f in regional.get("flags", []):
        if code not in f["langs"] or not (int(mask) >> f["bit"]) & 1:
            continue
        if f["id"] in drawn:
            if f.get("block"):
                return "draw", f["id"]
            return "file", f"{REGIONAL_PREFIX}{f['id']}.png"
        country = _country_of_glyph(f["glyph"], sequence)
        return ("country", country) if country else None
    return None
