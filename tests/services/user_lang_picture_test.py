"""services/user_lang_picture.py: a picture file as the keyboard's 56 x 40 flag."""
import os
import tempfile
import unittest

from PIL import Image, ImageDraw

from polyhost.services import user_lang_picture as pic
from polyhost.services.user_languages import UserLanguageError


def pixels(data):
    image = Image.frombytes("1", (pic.WIDTH, pic.HEIGHT), data)
    return {(x, y) for x in range(pic.WIDTH) for y in range(pic.HEIGHT) if image.getpixel((x, y))}


class PictureTest(unittest.TestCase):
    def test_a_black_and_white_picture_of_the_size_is_taken_pixel_by_pixel(self):
        want = {(0, 0), (55, 0), (0, 39), (55, 39), (9, 3)}
        image = Image.new("RGB", (56, 40))
        for at in want:
            image.putpixel(at, (255, 255, 255))
        data = pic.convert(image)
        self.assertEqual(data[0], 0x80)            # the leftmost pixel is bit 7
        self.assertEqual(data[6], 0x01)
        self.assertEqual(data[3 * 7 + 1], 0x40)
        self.assertEqual(pixels(data), want)

    def test_a_rectangular_picture_gets_the_wave_of_the_keyboards_flags(self):
        lit = pixels(pic.convert(Image.new("RGB", (600, 400), "white")))
        for x, (top, bottom) in enumerate(zip(pic.WAVE_TOP, pic.WAVE_BOTTOM)):
            column = {y for c, y in lit if c == x}
            self.assertLessEqual(set(range(top, bottom + 1)), column, x)
            self.assertLessEqual(len(column), bottom - top + 3, x)       # joined to the next one
        self.assertEqual(max(lit)[0], 52)                  # clear of the language code

    def test_a_dark_flag_has_an_outline(self):
        lit = pixels(pic.convert(Image.new("RGB", (600, 400), "black")))
        self.assertTrue({(0, 20), (52, 20), (15, 0), (15, 36)} <= lit)
        self.assertNotIn((20, 20), lit)

    def test_the_stripes_follow_the_wave(self):
        flag = Image.new("RGB", (300, 200))
        flag.paste("white", (0, 100, 300, 200))
        lit = pixels(pic.convert(flag))
        first = [min(y for c, y in lit if c == x and y > 8) for x in (14, 40)]
        self.assertGreater(first[1], first[0])             # the wave is lower at column 40

    def test_rounded_corners_are_a_flag_too(self):
        flag = Image.new("RGBA", (100, 70), "white")
        flag.paste((0, 0, 0, 0), (0, 0, 6, 6))
        self.assertEqual(max(pixels(pic.convert(flag)))[0], 52)
        self.assertIn((30, 38), pixels(pic.convert(flag)))

    def test_the_transparent_margin_of_an_icon_is_cut(self):
        icon = Image.new("RGBA", (300, 300))
        ImageDraw.Draw(icon).polygon([(150, 100), (200, 200), (100, 200)], fill="white")
        lit = pixels(pic.convert(icon))
        self.assertEqual((min(lit)[0], max(lit)[0]), (7, 46))            # 40 columns, no wave
        self.assertEqual(max(y for _x, y in lit), 39)
        self.assertNotIn((8, 5), lit)

    def test_a_flag_value_holds_the_picture(self):
        data = bytes(range(256)) + bytes(24)
        flag = pic.to_flag(data)
        self.assertTrue(pic.is_picture(flag))
        self.assertEqual(pic.from_flag(flag), data)
        for other in ("deDE", None, pic.UNREAD):
            self.assertFalse(pic.is_picture(other))
        for bad in ("picture:", "picture:AAAA", "picture:?", flag[:-4]):
            with self.assertRaises(UserLanguageError):
                pic.from_flag(bad)

    def test_a_photo_that_is_stored_rotated(self):
        upright = Image.new("L", (300, 200))
        upright.paste(255, (0, 100, 300, 200))
        exif = Image.Exif()
        exif[0x0112] = 6                                    # turn 90 degrees clockwise to view
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "photo.png")
            upright.transpose(Image.Transpose.ROTATE_90).save(path, exif=exif)
            self.assertEqual(pic.convert_file(path), pic.convert(upright))

    def test_a_file_that_is_no_picture(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.png")
            with open(path, "wb") as f:
                f.write(b"no picture")
            with self.assertRaises(UserLanguageError):
                pic.convert_file(path)
        with self.assertRaises(UserLanguageError):
            pic.convert(Image.new("RGBA", (50, 50)))
