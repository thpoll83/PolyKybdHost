"""services/user_lang_outputs.py: what the keys of a user language type."""
import os
import random
import struct
import tempfile
import unicodedata
import unittest
import unittest.mock as mock
import zlib

from polyhost.device.command_ids import UserLang
from polyhost.services import user_lang_outputs as out
from polyhost.services import user_languages as ul


def cell(key, variant):
    return ul.key_index(key) * UserLang.VARIANTS + ul.VARIANT_NAMES.index(variant)


class DescriptionTest(unittest.TestCase):
    def test_legend_for_the_whole_key_covers_the_implied_shift_legend(self):
        legends, outputs = out.split({"KC_Q": {"normal": "ŧ", "output": "legend"}, "KC_A": "a"})
        self.assertEqual(outputs, {cell("KC_Q", "normal"): (out.UNICODE, None),
                                   cell("KC_Q", "shift"): (out.UNICODE, None)})
        self.assertEqual(legends, {"KC_Q": {"normal": "ŧ", "shift": "Ŧ"}, "KC_A": "a"})

    def test_characters_equal_to_the_legend_need_no_override(self):
        keys = {"KC_Q": {"normal": "ŧ", "output": {"normal": {"unicode": "ŧ"},
                                                   "shift": {"unicode": "x"}}}}
        self.assertEqual(out.normalize(keys)["KC_Q"]["output"],
                         {"normal": "legend", "shift": {"unicode": "x"}})

    def test_a_mark_glyph_types_its_mark(self):
        self.assertEqual(out.typed_text("\uE113"), "\u094D")          # DEVA_DC_094D
        self.assertEqual(out.typed_text("क\uE113"), "\u0915\u094D")
        keys = {"KC_A": {"normal": "\uE113", "output": {"normal": {"unicode": "\u094D"}}}}
        self.assertEqual(out.normalize(keys)["KC_A"]["output"], {"normal": "legend"})
        # The keyboard has no table of these glyphs: the mark is stored.
        legends, outputs = out.split(keys)
        self.assertEqual(outputs, {cell("KC_A", "normal"): (out.UNICODE, "\u094D")})
        keys["KC_A"]["output"] = {"normal": "legend"}
        self.assertEqual(out.split(keys)[1], outputs)

    def test_the_firmware_test_vector(self):
        # qmk_firmware base/tests/user_lang_output_tests.cpp kHost has the same bytes.
        keys = {"KC_A": {"normal": "ŧ", "shift": "Ŧ", "output": "legend"},
                "KC_Y": {"normal": "z", "shift": "Z", "output": {
                    "normal": {"remap": "KC_Z"}, "shift": {"remap": "KC_Z", "mods": ["shift"]}}},
                "KC_E": {"normal": "x", "output": {"normal": {"unicode": "ks"},
                                                   "altgr": {"unicode": "\U0001F600"}}},
                "KC_QUOTE": {"shift": "h", "output": {"normal": {"dead": "\u0301"},
                                                      "shift": {"dead": "\u0309"}}},
                "KC_NONUS_BACKSLASH": {"normal": "<", "altgr": "|", "output": {
                    "altgr": {"remap": "KC_7", "mods": ["altgr"]}}}}
        self.assertEqual(out.encode(out.split(keys)[1]).hex(),
                         "504b4c4f01005d0005000000410000000000000000000000000000000000000000"[:64]
                         + "0a" + "00" * 23 + "0f0000000080601d00611d02d72440"
                         "10026b0000730000130100f601c101090300f70e9c0e")

    def test_every_dead_key_glyph_is_the_one_its_mark_names(self):
        # DK_ACUTE .. DK_MACRON, U+10004E.. in the firmware's lang/lut/named_glyphs.yaml
        names = [unicodedata.name(m).replace("COMBINING ", "") for m in out.DEAD_GLYPHS]
        self.assertEqual(names, ["ACUTE ACCENT", "GRAVE ACCENT", "DIAERESIS", "CIRCUMFLEX ACCENT",
                                 "TILDE", "RING ABOVE", "CARON", "BREVE", "DOUBLE ACUTE ACCENT",
                                 "OGONEK", "CEDILLA", "DOT ABOVE", "MACRON"])
        self.assertEqual([ord(g) for g in out.DEAD_GLYPHS.values()],
                         list(range(0x10004E, 0x10005B)))

    def test_a_dead_key_shows_its_glyph_unless_it_has_a_legend(self):
        legends, outputs = out.split({"KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}}},
                                      "KC_1": {"normal": "~", "output": {"normal": {"dead": "\u0303"}}},
                                      "KC_2": {"normal": "ả", "output": {"normal": {"dead": "\u0309"}}}})
        self.assertEqual(legends["KC_QUOTE"], {"normal": "\U0010004E"})
        self.assertEqual(outputs[cell("KC_QUOTE", "normal")], (out.DEAD, None))
        self.assertEqual(outputs[cell("KC_1", "normal")], (out.DEAD, "\u0303"))
        self.assertEqual(outputs[cell("KC_2", "normal")], (out.DEAD, "\u0309"))

    def test_normalize_is_stable_and_keeps_every_kind(self):
        keys = {"KC_Q": {"normal": "ŧ", "output": "legend"},
                "KC_W": {"normal": "z", "output": {"normal": {"remap": "KC_Z"},
                                                   "altgr": {"remap": "KC_1", "mods": ["altgr", "shift"]}}},
                "KC_E": {"normal": "x", "output": {"normal": {"unicode": "k\u0301s"}}},
                "KC_QUOTE": {"output": {"normal": {"dead": "\u0301"}, "shift": {"dead": "\u0308"}}},
                "KC_X": {"output": {"caps": {"remap": "kc_enter"}}}, "KC_A": "a"}
        once = out.normalize(keys)
        self.assertEqual(out.normalize(once), once)
        self.assertEqual(once["KC_W"]["output"],
                         {"normal": {"remap": "KC_Z"}, "altgr": {"remap": "KC_1", "mods": ["shift", "altgr"]}})
        self.assertEqual(once["KC_E"]["output"], {"normal": {"unicode": "k\u0301s"}})
        self.assertEqual(once["KC_QUOTE"]["output"], {"normal": {"dead": "\u0301"}, "shift": {"dead": "\u0308"}})
        self.assertEqual(set(once["KC_X"]), {"output"})
        self.assertNotIn("output", once["KC_A"])

    def test_refusals(self):
        n = "normal"
        for spec in ("text", 5, {}, {"unicode": ""}, {"unicode": "abcd"}, {"unicode": "\n"},
                     {"unicode": "\uE113"}, {"unicode": 1}, {"unicode": "a", "remap": "KC_A"},
                     {"unicode": "a", "mods": ["shift"]}, {"remap": "KC_NOPE"},
                     {"remap": "KC_LEFT_SHIFT"}, {"remap": "QK_BOOT"}, {"remap": "KC_A", "mods": ["ctrl"]},
                     {"remap": "KC_A", "mods": "shift"}, {"remap": "KC_A", "mods": [["shift"]]},
                     {"dead": "´"}, {"dead": "\u0301\u0301"}, {"dead": 1}):
            with self.assertRaises(ul.UserLanguageError, msg=str(spec)):
                out.split({"KC_A": {n: "a", "output": {n: spec}}})
        for key in ({"output": "legend"}, {n: "a", "output": {"middle": "legend"}}, {n: "a", "output": None},
                    {n: "a", "output": {"altgr": "legend"}}, {n: "\U0010004E", "output": "legend"},
                    {"output": {n: {"dead": "\u0309"}}}, {n: 5, "output": "legend"},
                    {n: "abcd", "output": "legend"}):
            with self.assertRaises(ul.UserLanguageError, msg=str(key)):
                out.split({"KC_A": key})


class SectorTest(unittest.TestCase):
    def test_layout(self):
        data = out.encode({0: (out.UNICODE, None), 5: (out.REMAP, (0x1D, 0x42)), 215: (out.DEAD, "\u0309")})
        self.assertEqual(struct.unpack_from("<4sHH", data), (b"PKLO", 1, len(data)))
        kinds = data[8:62]
        self.assertEqual((kinds[0], kinds[1], kinds[53]), (1, 2 << 2, 3 << 6))
        self.assertEqual(sum(kinds[2:53]), 0)
        self.assertEqual(data[62:-4], bytes([5, 0x1D, 0x42, 215, 1, 0x09, 0x03, 0]))
        self.assertEqual(struct.unpack("<I", data[-4:])[0], zlib.crc32(data[:-4]))

    def test_no_outputs_take_no_bytes(self):
        self.assertEqual((out.encode({}), out.decode(b"")), (b"", {}))

    def test_the_largest_language_fits_the_sector(self):
        full = {c: (out.UNICODE, "\U0001F600" * 3) for c in range(216)}
        self.assertEqual(len(out.encode(full)), 2442)
        self.assertEqual(out.decode(out.encode(full)), full)

    def test_damaged_data_is_refused(self):
        rng = random.Random(1)
        good = out.encode({3: (out.REMAP, (4, 0)), 9: (out.UNICODE, "ab"), 10: (out.DEAD, None)})
        for i in range(len(good)):
            bad = bytearray(good)
            bad[i] ^= rng.randrange(1, 256)
            with self.assertRaises(ul.UserLanguageError):
                out.decode(bytes(bad))
        # A valid checksum over nonsense must not raise anything else.
        for _ in range(3000):
            body = bytearray(good[:-4])
            for _ in range(rng.randrange(1, 4)):
                body[rng.randrange(8, len(body))] = rng.randrange(256)
            body = body[:rng.randrange(8, len(body) + 1)]
            struct.pack_into("<H", body, 6, len(body) + 4)
            try:
                out.decode(bytes(body) + struct.pack("<I", zlib.crc32(body)))
            except ul.UserLanguageError:
                continue


    def test_an_override_the_description_refuses_is_damage(self):
        def sector(kind, text):
            return out.encode({cell("KC_A", "normal"): (kind, text)})
        for kind, text in ((out.DEAD, "\u0301\u0300"), (out.DEAD, "a"), (out.UNICODE, "\n"),
                           (out.UNICODE, "\ue000"), (out.UNICODE, "\ud800")):
            with self.subTest(kind=kind, text=text), self.assertRaises(ul.UserLanguageError):
                out.decode(sector(kind, text))
        self.assertEqual(out.decode(sector(out.DEAD, "\u0301")),
                         {cell("KC_A", "normal"): (out.DEAD, "\u0301")})

    def test_mods_is_a_list_when_given(self):
        for mods in (None, False, 0, ""):
            with self.subTest(mods=mods), self.assertRaises(ul.UserLanguageError):
                out.split({"KC_A": {"output": {"normal": {"remap": "KC_Z", "mods": mods}}}})
        for extra in ({}, {"mods": []}):
            out.split({"KC_A": {"output": {"normal": {"remap": "KC_Z", **extra}}}})


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "outputs")
        patch = mock.patch.object(out, "store_dir", lambda: self.dir)
        patch.start()
        self.addCleanup(patch.stop)

    def test_outputs_belong_to_one_tag_and_one_set_of_legends(self):
        a, b = ul.encode({"KC_A": "a"}), ul.encode({"KC_A": "b"})
        out.save("la-VA", a, b"123")
        self.assertEqual([out.load("la-VA", a), out.load("la-VA", b), out.load("haw-US", a)],
                         [b"123", b"", b""])
        out.save("la-VA", a, b"")
        out.save("la-VA", a, b"")
        self.assertEqual(out.load("la-VA", a), b"")
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_tag_cannot_leave_the_folder(self):
        with self.assertRaises(ul.UserLanguageError):
            out.save("../x", ul.encode({"KC_A": "a"}), b"1")


if __name__ == "__main__":
    unittest.main()
