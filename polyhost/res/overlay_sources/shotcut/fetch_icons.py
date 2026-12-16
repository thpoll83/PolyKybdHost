#!/usr/bin/env python3
"""Fetch the Shotcut shortcut icons.

Icons are Microsoft Fluent UI System Icons (MIT) and Material Symbols
(Apache-2.0), both through `icon_fetch`, in the style of the Kdenlive set.
Keys that do a related but different action get a variant (arrow, word or
digit tag, or a second icon) from `action_variants`.

The ESC mark is Shotcut's app icon (icons/shotcut-logo-64.svg, GPL-3.0-or-later),
drawn as a 36x36 1-bit mark: the two blue halves of the clip filled, the red
playhead lit, and one unlit column on each side of the playhead stem so the
stem stays apart from the clip at keycap size. See SOURCES.md.

    PYTHONPATH=. .venv/bin/python polyhost/res/overlay_sources/shotcut/fetch_icons.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from polyhost.res.overlay_sources import action_variants, icon_fetch  # noqa: E402

FLUENT = {
    # --- player ---
    "playpause":    "ms:play_pause",
    "pause":        "Pause",
    "rewind":       "Rewind",
    "forward":      "Fast Forward",
    "loop":         "ms:repeat",
    "markin":       "ms:line_start",
    "markout":      "ms:line_end",
    "frameback":    "ms:keyboard_arrow_left",
    "framefwd":     "ms:keyboard_arrow_right",
    "seekstart":    "ms:first_page",
    "seekend":      "ms:last_page",
    "editprev":     "ms:skip_previous",
    "editnext":     "ms:skip_next",
    "switchsource": "ms:switch_video",
    "timecode":     "ms:timer",
    "hdrpreview":   "ms:hdr_on",
    "filteroverlay": "ms:crop_rotate",
    # --- timeline ---
    "append":       "ms:add_to_queue",
    "rippledelete": "ms:compress",
    "lift":         "ms:upload",
    "overwrite":    "ms:vertical_align_bottom",
    "split":        "ms:vertical_split",
    "markeradd":    "ms:bookmark_add",
    "markerdel":    "ms:bookmark_remove",
    "markercolor":  "ms:palette",
    "_marker":      "ms:bookmark",
    "nudgeback":    "ms:keyboard_double_arrow_left",
    "nudgefwd":     "ms:keyboard_double_arrow_right",
    "_track":       "ms:view_agenda",
    "trackmoveup":  "ms:move_up",
    "trackmovedown": "ms:move_down",
    "zoomfit":      "ms:fit_width",
    "_zoomin":      "ms:zoom_in",
    "_zoomout":     "ms:zoom_out",
    "trimin":       "ms:keyboard_tab_rtl",
    "trimout":      "ms:keyboard_tab",
    "_audiotrack":  "ms:music_note",
    "_videotrack":  "ms:videocam",
    "tracklock":    "ms:lock",
    "trackhide":    "ms:visibility_off",
    "trackmute":    "ms:volume_off",
    "trackblend":   "ms:layers",
    "trackshorter": "ms:unfold_less",
    "tracktaller":  "ms:unfold_more",
    "trackheight":  "ms:height",
    "_selectall":   "ms:select_all",
    "deselect":     "ms:deselect",
    "underplayhead": "ms:ads_click",
    "_select":      "ms:select",
    "_ripple":      "ms:waves",
    "group":        "ms:join",
    "centerplayhead": "ms:align_horizontal_center",
    "freeze":       "ms:ac_unit",
    # --- playlist ---
    "pladd":        "ms:playlist_add",
    "plinsert":     "ms:low_priority",
    "plremove":     "ms:playlist_remove",
    "plupdate":     "ms:published_with_changes",
    "plcopy":       "ms:control_point_duplicate",
    "logevent":     "ms:more_time",
    "plopen":       "ms:open_in_new",
    "plgoto":       "ms:start",
    "_playlist":    "ms:playlist_play",
    "_plitem":      "ms:list_alt",
    # --- filters and keyframes ---
    "_filter":      "ms:auto_fix_high",
    "keyframe":     "ms:diamond",
    "keyframesdock": "ms:linear_scale",
    # --- subtitles ---
    "subtitle":     "ms:subtitles",
    "subtitlesdock": "ms:closed_caption",
    # --- files ---
    "parentfolder": "ms:drive_folder_upload",
    "_search":      "ms:search",
    "_folder":      "ms:folder",
    "_history":     "ms:history",
    # --- main window ---
    "openother":    "ms:input",
    "backupsave":   "ms:backup",
    "exportvideo":  "ms:movie",
    "exportframe":  "ms:photo_camera",
    "audiometer":   "ms:equalizer",
    "properties":   "ms:info",
    "historydock":  "ms:manage_history",
    "exportdock":   "ms:ios_share",
    "jobs":         "ms:pending_actions",
    "elements":     "ms:category",
    "notes":        "ms:sticky_note_2",
    "markersdock":  "ms:bookmarks",
    "_layout":      "ms:space_dashboard",
    "_proxy":       "ms:photo_size_select_small",
    "_scaling":     "ms:aspect_ratio",
    "keybindings":  "ms:keyboard",
    "contexthelp":  "ms:contact_support",
    "rename":       "ms:drive_file_rename_outline",
    "textsmaller":  "ms:text_decrease",
    "textlarger":   "ms:text_increase",
}

VARIANTS = {
    # seeking by time
    "back1s.png":       ("tag", "frameback.png", "1s"),
    "fwd1s.png":        ("tag", "framefwd.png", "1s"),
    "back2s.png":       ("tag", "frameback.png", "2s"),
    "fwd2s.png":        ("tag", "framefwd.png", "2s"),
    "back5s.png":       ("tag", "frameback.png", "5s"),
    "fwd5s.png":        ("tag", "framefwd.png", "5s"),
    "back10s.png":      ("tag", "frameback.png", "10s"),
    "fwd10s.png":       ("tag", "framefwd.png", "10s"),
    "jumpback.png":     ("tag", "frameback.png", "JMP"),
    "jumpfwd.png":      ("tag", "framefwd.png", "JMP"),
    "jumptime.png":     ("tag", "timecode.png", "JMP"),
    # timeline
    "splitall.png":     ("tag", "split.png", "ALL"),
    "markerprev.png":   ("arrow", "_marker.png", "left"),
    "markernext.png":   ("arrow", "_marker.png", "right"),
    "markerclip.png":   ("tag", "markeradd.png", "CLIP"),
    "trackabove.png":   ("arrow", "_track.png", "up"),
    "trackbelow.png":   ("arrow", "_track.png", "down"),
    "trackinsert.png":  ("tag", "_track.png", "+"),
    "trackremove.png":  ("tag", "_track.png", "DEL"),
    "addaudiotrack.png": ("tag", "_audiotrack.png", "+"),
    "addvideotrack.png": ("tag", "_videotrack.png", "+"),
    "selectontrack.png": ("tag", "_selectall.png", "TRK"),
    "selectnext.png":   ("arrow", "_select.png", "right"),
    "selectprev.png":   ("arrow", "_select.png", "left"),
    "selectabove.png":  ("arrow", "_select.png", "up"),
    "selectbelow.png":  ("arrow", "_select.png", "down"),
    "ripple.png":       ("tag", "_ripple.png", "R"),
    "rippleall.png":    ("tag", "_ripple.png", "ALL"),
    "ripplemarkers.png": ("tag", "_ripple.png", "MRK"),
    "rippleboth.png":   ("tag", "_ripple.png", "R+A"),
    "rippleevery.png":  ("tag", "_ripple.png", "RAM"),
    "scrollzoom.png":   ("tag", "centerplayhead.png", "ZOOM"),
    # playlist
    "plmoveup.png":     ("tag", "trackmoveup.png", "LIST"),
    "plmovedown.png":   ("tag", "trackmovedown.png", "LIST"),
    "plopenprev.png":   ("arrow", "_playlist.png", "up"),
    "plopennext.png":   ("arrow", "_playlist.png", "down"),
    "plselectall.png":  ("tag", "_selectall.png", "LIST"),
    "plselectnone.png": ("tag", "deselect.png", "LIST"),
    "plsearch.png":     ("combine", "_search.png", "_playlist.png"),
    "filesearch.png":   ("combine", "_search.png", "_folder.png"),
    "recentfind.png":   ("combine", "_search.png", "_history.png"),
    # filters and keyframes
    "filters.png":      ("tag", "_filter.png", "FX"),
    "filteradd.png":    ("tag", "_filter.png", "+"),
    "filterremove.png": ("tag", "_filter.png", "DEL"),
    "filterstart.png":  ("tag", "markin.png", "FX"),
    "filterend.png":    ("tag", "markout.png", "FX"),
    "keyframe1.png":    ("tag", "keyframe.png", "1"),
    "keyframe2.png":    ("tag", "keyframe.png", "2"),
    "keyframeprev.png": ("arrow", "keyframe.png", "left"),
    "keyframenext.png": ("arrow", "keyframe.png", "right"),
    "kfzoomin.png":     ("tag", "_zoomin.png", "KF"),
    "kfzoomout.png":    ("tag", "_zoomout.png", "KF"),
    "kfzoomfit.png":    ("tag", "zoomfit.png", "KF"),
    # subtitles
    "subtitleadd.png":  ("tag", "subtitle.png", "+"),
    "subtitleremove.png": ("tag", "subtitle.png", "DEL"),
    "subtitlestart.png": ("tag", "markin.png", "SUB"),
    "subtitleend.png":  ("tag", "markout.png", "SUB"),
    "subtitlemove.png": ("arrow", "subtitle.png", "right"),
    # main window
    "recent.png":       ("tag", "_history.png", "REC"),
    "files.png":        ("tag", "_folder.png", "FILE"),
    "playlist.png":     ("tag", "_playlist.png", "LIST"),
    "timeline.png":     ("tag", "_track.png", "TL"),
    "useproxy.png":     ("tag", "_proxy.png", "PRX"),
    "scalenone.png":    ("tag", "_scaling.png", "OFF"),
    "scale360.png":     ("tag", "_scaling.png", "360"),
    "scale540.png":     ("tag", "_scaling.png", "540"),
    "scale720.png":     ("tag", "_scaling.png", "720"),
    "layoutlogging.png": ("tag", "_layout.png", "LOG"),
    "layoutediting.png": ("tag", "_layout.png", "EDIT"),
    "layoutfx.png":     ("tag", "_layout.png", "FX"),
    "layoutcolor.png":  ("tag", "_layout.png", "CLR"),
    "layoutaudio.png":  ("tag", "_layout.png", "AUD"),
    "layoutplayer.png": ("tag", "_layout.png", "PLAY"),
}
for _d in "123456789":
    VARIANTS[f"plitem{_d}.png"] = ("tag", "_plitem.png", _d)

# Shotcut's app icon, pinned to the v26.11.15 tag of the Shotcut repository.
SHOTCUT_SVG_URL = ("https://raw.githubusercontent.com/mltframework/shotcut/"
                   "a95318e778bb1552118c0e7087012b24cae7bddc/icons/shotcut-logo-64.svg")
MARK_PX = 36    # drawn at keycap size, so the generator copies it 1:1
RENDER = 576    # 16 source pixels per keycap pixel


def _shotcut_mark(dest: Path, px: int = MARK_PX) -> None:
    """Shotcut's icon as a px*px 1-bit mark: the blue clip and the red playhead
    reduced by area, with one unlit column between the stem and the clip."""
    if dest.exists():
        print(f"  {dest.name}  <- committed asset (left as-is)")
        return
    import io
    import urllib.request

    import cairosvg
    import numpy as np
    from PIL import Image
    req = urllib.request.Request(SHOTCUT_SVG_URL, headers={"User-Agent": "PolyKybdHost"})
    with urllib.request.urlopen(req, timeout=60) as r:
        svg = r.read()
    png = cairosvg.svg2png(bytestring=svg, output_width=RENDER, output_height=RENDER)
    a = np.asarray(Image.open(io.BytesIO(png)).convert("RGBA")).astype(int)
    r, b, al = a[..., 0], a[..., 2], a[..., 3]
    red = (al > 128) & (r > b)
    blue = (al > 128) & (b >= r)

    def _reduce(mask):
        im = Image.fromarray((mask * 255).astype("uint8")).resize((px, px), Image.BOX)
        return np.asarray(im) > 110

    stem = _reduce(red)
    clip = _reduce(blue)
    # One unlit pixel around the playhead, so the stem does not merge into the clip.
    near = np.zeros_like(stem)
    ys, xs = np.nonzero(stem)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            near[np.clip(ys + dy, 0, px - 1), np.clip(xs + dx, 0, px - 1)] = True
    lit = stem | (clip & ~near)
    v = Image.fromarray((lit * 255).astype("uint8"))
    Image.merge("RGBA", (v, v, v, v)).save(dest)
    print(f"  {dest.name}  <- Shotcut icon, 1-bit mark")


def _magnet(dest: Path) -> None:
    """A horseshoe magnet (Shotcut's Snap button), white on transparent at 96 px.
    Neither Fluent nor Material Symbols has one."""
    from PIL import Image, ImageDraw
    ss = 4
    u = 96 * ss
    m = Image.new("L", (u, u), 0)
    d = ImageDraw.Draw(m)
    w = 26 * ss                          # stroke width of the U
    x0, x1 = 12 * ss, u - 12 * ss        # outer left and right edge
    top, bend = 10 * ss, 52 * ss         # top of the legs, centre of the bend
    r = (x1 - x0) // 2
    d.pieslice([x0, bend - r, x1, bend + r], 0, 180, fill=255)
    d.pieslice([x0 + w, bend - r + w, x1 - w, bend + r - w], 0, 180, fill=0)
    d.rectangle([x0, top, x0 + w, bend], fill=255)
    d.rectangle([x1 - w, top, x1, bend], fill=255)
    # the pole ends: a gap across each leg
    gap = 5 * ss
    pole = top + 16 * ss
    d.rectangle([x0, pole, x0 + w, pole + gap], fill=0)
    d.rectangle([x1 - w, pole, x1, pole + gap], fill=0)
    a = m.resize((96, 96), Image.LANCZOS)
    white = Image.new("L", (96, 96), 255)
    Image.merge("RGBA", (white, white, white, a)).save(dest)
    print(f"  {dest.name}  <- drawn magnet")


def main() -> int:
    out = Path(__file__).resolve().parent / "icons"
    out.mkdir(parents=True, exist_ok=True)
    icon_fetch.fluent(FLUENT, out)
    _magnet(out / "snap.png")
    action_variants.make(out, VARIANTS, guard=False)
    _shotcut_mark(out / "shotcut.png")
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
