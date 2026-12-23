"""A user language's own flag picture (cmd 51 begin with flag number 0xFFFE, protocol 54).

The keyboard draws 56 x 40 pixels left of the language code: 1 bit per pixel, rows from
the top, bit 7 is the leftmost pixel (firmware base/user_lang_store.h, ULANG_PIC_*).

On this computer a picture is a value of "flag" like a language code is one ("deDE"):
"picture:" and the 280 bytes in base64. So the undo log, the comparison before a write
and the RPC carry it without a field of their own."""

import base64
import binascii

from polyhost.device.command_ids import UserLang
from polyhost.services.user_languages import UserLanguageError

WIDTH, HEIGHT, BYTES = UserLang.PIC_WIDTH, UserLang.PIC_HEIGHT, UserLang.PIC_BYTES
#: Two columns stay free, so the picture does not touch the bar of a selected language.
DRAWN_WIDTH = WIDTH - 2
PREFIX = "picture:"
#: get_user_lang_info()'s "flag" for a slot whose picture was not read.
UNREAD = "picture"


def is_picture(flag) -> bool:
    return isinstance(flag, str) and flag.startswith(PREFIX)


def to_flag(data: bytes) -> str:
    if len(data) != BYTES:
        raise UserLanguageError(f"A flag picture has {BYTES} bytes, not {len(data)}")
    return PREFIX + base64.b64encode(bytes(data)).decode("ascii")


def from_flag(flag: str) -> bytes:
    """The picture bytes of a "flag" value; UserLanguageError when it holds none."""
    try:
        data = base64.b64decode(flag.removeprefix(PREFIX), validate=True)
    except (ValueError, binascii.Error):
        data = b""
    if len(data) != BYTES:
        raise UserLanguageError("The flag picture is damaged")
    return data


#: The wave of the keyboard's own flags: the first and the last row of each column (firmware
#: keys_com/slot_flag_art.h, slot_flag_top and slot_flag_bottom).
WAVE_TOP = (
    3, 3, 2, 2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2,
    2, 2, 2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 2, 2, 2, 2, 2, 1, 1, 0)
WAVE_BOTTOM = (
    39, 38, 38, 37, 37, 37, 37, 37, 36, 36, 36, 36, 36, 36, 36, 36, 36, 36, 36, 36, 36, 37, 37, 37, 37, 37, 37,
    37, 37, 38, 38, 38, 38, 38, 38, 38, 38, 39, 39, 39, 39, 38, 38, 38, 38, 38, 38, 37, 37, 37, 37, 36, 36)
#: A picture that covers this much of its rectangle is a flag; twemoji's rounded corners
#: leave 97 %.
FLAG_COVER = 0.9


def convert(image) -> bytes:
    """A PIL image as the keyboard draws it. A black and white picture of exactly
    56 x 40 pixels is taken as it is. A rectangular one is a flag: it gets the wave and the
    outline of the keyboard's own flags. One with transparent parts keeps its shape and is
    scaled to fit. Both are dithered."""
    from PIL import Image
    rgba = image.convert("RGBA")
    box = rgba.getchannel("A").getbbox()             # without the empty margin of an icon
    if box is None:
        raise UserLanguageError("The picture is empty")
    grey = Image.alpha_composite(Image.new("RGBA", rgba.size, "black"), rgba).convert("L")
    if rgba.size == (WIDTH, HEIGHT) and all(v in (0, 255) for _n, v in grey.getcolors(256)):
        return grey.convert("1", dither=Image.Dither.NONE).tobytes()
    cover = rgba.getchannel("A").crop(box)
    waves = sum(cover.histogram()[128:]) >= FLAG_COVER * cover.width * cover.height
    return (_wave if waves else _fit)(grey.crop(box)).tobytes()


def _dither(grey):
    """Floyd-Steinberg over the full range. Nearly black and nearly white become plain, so
    an even area has no single dots."""
    from PIL import ImageOps
    return ImageOps.autocontrast(grey).point(
        [0 if v < 20 else 255 if v > 235 else v for v in range(256)]).convert("1")


def _fit(grey):
    from PIL import Image
    scale = min(DRAWN_WIDTH / grey.width, HEIGHT / grey.height)
    size = tuple(max(1, round(v * scale)) for v in grey.size)
    out = Image.new("1", (WIDTH, HEIGHT))
    out.paste(_dither(grey.resize(size, Image.Resampling.LANCZOS)),
              ((DRAWN_WIDTH - size[0]) // 2, (HEIGHT - size[1]) // 2))
    return out


def _wave(grey):
    from PIL import Image, ImageDraw
    width = len(WAVE_TOP)
    columns = grey.resize((width, max(HEIGHT, grey.height)), Image.Resampling.LANCZOS)
    waved, inside = Image.new("L", (WIDTH, HEIGHT)), Image.new("1", (WIDTH, HEIGHT))
    for x, (top, bottom) in enumerate(zip(WAVE_TOP, WAVE_BOTTOM)):
        column = columns.crop((x, 0, x + 1, columns.height))
        waved.paste(column.resize((1, bottom - top + 1), Image.Resampling.BOX), (x, top))
        inside.paste(1, (x, top, x + 1, bottom + 1))
    out = Image.new("1", (WIDTH, HEIGHT))
    out.paste(_dither(waved), (0, 0), inside)
    draw = ImageDraw.Draw(out)                       # as render_slot_flag() draws it
    for x in range(width):
        for edge in (WAVE_TOP, WAVE_BOTTOM):
            draw.line((x, edge[max(0, x - 1)], x, edge[x]), fill=1)
    for x in (0, width - 1):
        draw.line((x, WAVE_TOP[x], x, WAVE_BOTTOM[x]), fill=1)
    return out


def convert_file(path) -> bytes:
    from PIL import Image, ImageOps
    try:
        with Image.open(path) as image:
            return convert(ImageOps.exif_transpose(image))      # a photo can be stored rotated
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise UserLanguageError(str(e)) from e
