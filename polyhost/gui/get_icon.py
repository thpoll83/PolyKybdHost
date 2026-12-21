import pathlib

from PyQt5.QtGui import QIcon

# Every .svg in res/icons is a Google Material Symbol (Apache 2.0, weight 400,
# viewBox "0 -960 960 960") with a single `fill` on the <svg> element. The fill
# groups the menu by meaning, so keep new icons on this palette:
#
#   #5985E1  blue    object / configuration      (keyboard, language, settings)
#   #78A75A  green   enabled / ok                (toggle_on, sync, check)
#   #999999  grey    off / cleared               (toggle_off, deselect, close)
#   #DA954B  amber   caution, staged; dim light  (usb, bug_report, build)
#   #D16D6A  red     destructive, reboots        (power, delete)
#   #8B7DBE  purple  overlay domain              (overlays, layers_clear)
#   #B59D24  gold    brightness                  (no icon uses it now)
#
# One glyph means one thing: check an icon is not already used in the tray menu.
#
# ⚠️ A tint must read on the dark (#505050) and light (#F0F0F0) chrome. Every
# colour above is 2.2:1 to 3.2:1 on both; `IconContrastTest` holds a 2.0 floor.
_ICON_DIR = pathlib.Path(__file__).parent.parent.resolve() / "res" / "icons"

# Icons are immutable on disk, so cache the QIcon per name. Without this,
# get_icon re-read the file on every call (48 call sites) — and the tray icon
# is rebuilt on every overlay send / app switch (set_thinking/set_idle) plus
# every menu rebuild, so that disk churn ran on the Qt main thread and showed
# up as lag when opening the tray menu. QIcon is implicitly shared, so handing
# out the same instance is safe.
_cache = {}   # name -> QIcon


# The brand mark (p{color,gray,think,warn}) ships a ladder of purpose-rendered
# sizes beside the canonical file -- pcolor.png plus pcolor_16.png, _24, _32 ...
# A tray at 16 px otherwise gets a 256 px master smoothly downscaled, which
# blurs a mark made of hard-edged squares. Everything under res/icons named
# p*.png/.ico/.icns/.svg is written by tools/gen_brand_icons.py; edit that.
_LADDER = (16, 24, 32, 48, 64, 128, 256)


def icon_files(name, icon_dir=_ICON_DIR):
    """The file(s) QIcon should be built from, most specific first.

    Split out from get_icon() so the filename arithmetic is testable without Qt:
    a wrong stem yields an EMPTY QIcon rather than an error, which is the silent
    failure tests/gui/icon_assets_test.py exists to prevent.
    """
    path = pathlib.Path(icon_dir) / name
    if path.suffix == ".png":
        sized = [
            path.with_name(f"{path.stem}_{size}.png")
            for size in _LADDER
        ]
        sized = [p for p in sized if p.exists()]
        if sized:
            return sized
    return [path]


def get_icon(name):
    icon = _cache.get(name)
    if icon is None:
        icon = QIcon()
        for path in icon_files(name):
            icon.addFile(str(path))
        _cache[name] = icon
    return icon


def icon_path(name, icon_dir=_ICON_DIR):
    """The file path of a shipped icon, with forward slashes, for a style sheet's
    ``url()`` (Qt reads a backslash there as an escape on Windows)."""
    return (icon_dir / name).as_posix()
