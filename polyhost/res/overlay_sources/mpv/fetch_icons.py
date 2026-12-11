#!/usr/bin/env python3
"""Fetch the mpv shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`. Where an mpv key does the same thing
as a VLC key, the VLC drawing is copied (`icon_fetch.borrow`), so both players
show one picture for one action. Paired adjust keys (contrast, brightness,
gamma, saturation, subtitle position, pan and scan) get a "+" or "-" tag from
`action_variants`.

The ESC mark is mpv's own logo (etc/mpv.svg, GPL-2.0-or-later), reduced to a
36x36 1-bit mark: the outer ring and the light inner disc lit, the play
triangle cut out. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/mpv/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

# Same action as in the VLC set: the same drawing.
FROM_VLC = {name: "vlc" for name in (
    "playpause.png", "back3.png", "fwd3.png", "back60.png", "fwd60.png",
    "chapterprev.png", "chapternext.png", "previous.png", "next.png",
    "framenext.png", "faster.png", "slower.png", "ratenormal.png",
    "abloop.png", "aspect.png", "deinterlace.png", "subtrack.png",
    "subtoggle.png", "audiotrack.png", "mediainfo.png", "playlist.png",
    "subdelayup.png", "subdelaydown.png", "audiodelayup.png",
    "audiodelaydown.png", "snapshot.png", "mute.png", "volup.png",
    "voldown.png", "openfile.png", "back300.png", "fwd300.png",
    "zoomhalf.png", "zoomoriginal.png", "zoomdouble.png",
)}

FLUENT = {
    "seekstart":    "ms:replay",
    "frameback":    "ms:undo",
    "progress":     "ms:timer",
    "console":      "ms:terminal",
    "_contrast":    "ms:contrast",
    "_brightness":  "ms:brightness_6",
    "_gamma":       "ms:exposure",
    "_saturation":  "ms:invert_colors",
    "deband":       "ms:gradient",
    "_subpos":      "ms:vertical_align_center",
    "assoverride":  "ms:format_shapes",
    "_panscan":     "ms:crop_free",
    "oscvisible":   "ms:toggle_on",
    "tracklist":    "ms:list",
    "revertseek":   "ms:history",
    "watchlater":   "ms:bookmark_added",
    "osdlevel":     "ms:layers",
    "bindings":     "ms:keyboard",
    "_subscale":    "ms:format_size",
    "cycledvideo":  "ms:videocam",
    "ontop":        "ms:push_pin",
    "edition":      "ms:movie",
    "loopfile":     "ms:repeat_one",
    "contextmenu":  "ms:menu",
    "subseekprev":  "ms:skip_previous",
    "subseeknext":  "ms:skip_next",
    "pasteurl":     "ms:content_paste_go",
    "hwdec":        "ms:memory",
    "markrevert":   "ms:bookmark",
    "_pan":         "ms:pan_tool",
    "zoomreset":    "ms:center_focus_strong",
    "secondarysub": "ms:closed_caption",
    "screenshotloop": "ms:burst_mode",
    "screenshotclean": "ms:photo_camera_back",
    "screenshotwin": "ms:screenshot_monitor",
    "openurl":      "Globe",
    "hideothers":   "ms:visibility_off",
    "selectmenu":   "ms:list_alt",
}

VARIANTS = {
    "contrastdown.png":   ("tag", "_contrast.png", "-"),
    "contrastup.png":     ("tag", "_contrast.png", "+"),
    "brightnessdown.png": ("tag", "_brightness.png", "-"),
    "brightnessup.png":   ("tag", "_brightness.png", "+"),
    "gammadown.png":      ("tag", "_gamma.png", "-"),
    "gammaup.png":        ("tag", "_gamma.png", "+"),
    "saturationdown.png": ("tag", "_saturation.png", "-"),
    "saturationup.png":   ("tag", "_saturation.png", "+"),
    "subup.png":          ("arrow", "_subpos.png", "up"),
    "subdown.png":        ("arrow", "_subpos.png", "down"),
    "panscandown.png":    ("tag", "_panscan.png", "-"),
    "panscanup.png":      ("tag", "_panscan.png", "+"),
    "subscaleup.png":     ("tag", "_subscale.png", "+"),
    "subscaledown.png":   ("tag", "_subscale.png", "-"),
    "subtrackprev.png":   ("arrow", "subtrack.png", "left"),
    "panleft.png":        ("arrow", "_pan.png", "left"),
    "panright.png":       ("arrow", "_pan.png", "right"),
    "panup.png":          ("arrow", "_pan.png", "up"),
    "pandown.png":        ("arrow", "_pan.png", "down"),
    "exactback.png":      ("tag", "back3.png", "1s"),
    "exactfwd.png":       ("tag", "fwd3.png", "1s"),
    "exactback5.png":     ("tag", "back60.png", "5s"),
    "exactfwd5.png":      ("tag", "fwd60.png", "5s"),
    "substepprev.png":    ("tag", "subseekprev.png", "STEP"),
    "substepnext.png":    ("tag", "subseeknext.png", "STEP"),
    "halfspeed.png":      ("tag", "slower.png", "1/2"),
    "doublespeed.png":    ("tag", "faster.png", "x2"),
    "assvideo.png":       ("tag", "subtrack.png", "VID"),
    "playlistfirst.png":  ("tag", "previous.png", "FIRST"),
    "playlistlast.png":   ("tag", "next.png", "LAST"),
    "statstoggle.png":    ("tag", "mediainfo.png", "ON"),
}

# mpv's logo, pinned to a commit of the mpv repository.
MPV_SVG_URL = ("https://raw.githubusercontent.com/mpv-player/mpv/"
               "e217f7671855461462edad5cfa0c5d572971585b/etc/mpv.svg")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1


def _mpv_mark(dest: Path, px: int = MARK_PX) -> None:
    """mpv's logo as a px*px 1-bit mark: every light pixel (the grey outer
    ring and the light inner disc) lit, the purple discs and the play
    triangle unlit."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import cairosvg
    import numpy as np
    from PIL import Image
    req = urllib.request.Request(MPV_SVG_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        svg = r.read()
    png = cairosvg.svg2png(bytestring=svg, output_width=512, output_height=512)
    a = np.array(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)
    luma = (a[..., 0] * 299 + a[..., 1] * 587 + a[..., 2] * 114) // 1000
    light = (luma > 70) & (a[..., 3] > 128)
    small = np.asarray(Image.fromarray((light * 255).astype("uint8"))
                       .resize((px, px), Image.BOX)) > 80
    v = Image.fromarray((small * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- mpv logo, 1-bit mark")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.borrow(FROM_VLC, out)
    icon_fetch.fluent(FLUENT, out)
    action_variants.make(out, VARIANTS, guard=False)
    _mpv_mark(out / "mpv.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
