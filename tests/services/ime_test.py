"""services/ime: the download, the engine around MeCab, what was picked, the pictures."""
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from unittest import mock

import numpy as np

from polyhost.services.ime import japanese, packages, picks, pictures
from polyhost.util import prc_codec


def _archive(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return out.getvalue()


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name


class PackagesTest(Folder):
    def setUp(self):
        super().setUp()
        self.data = _archive({"a/dic/sys.dic": b"dictionary", "a/evil.py": b"no"})
        self.path = os.path.join(self.folder, "ime", "ja-1")
        self.served = self.data
        patch = mock.patch.object(packages.urllib.request, "urlopen",
                                  side_effect=lambda *a, **k: io.BytesIO(self.served))
        self.urlopen = patch.start()
        self.addCleanup(patch.stop)
        self.package = (packages.Package("https://example.org/a.whl", len(self.data),
                                         hashlib.sha256(self.data).hexdigest(),
                                         (("a/dic/sys.dic", 10),)),)

    def test_only_the_listed_files_are_unpacked(self):
        steps = []
        packages.install(self.path, self.package, progress=lambda *s: steps.append(s))
        self.assertEqual(os.listdir(self.path), ["sys.dic"])
        self.assertTrue(packages.installed(self.path, self.package))
        self.assertEqual(steps[-1], (len(self.data), len(self.data)))
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["ja-1"])

    def test_another_file_is_refused(self):
        changed = bytearray(self.data)
        changed[40] ^= 1
        for served in (bytes(changed), self.data[:-1], self.data + b"x"):
            self.served = served
            with self.assertRaises(packages.DownloadError):
                packages.install(self.path, self.package)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), [])

    def test_cancel(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(packages.DownloadCancelled):
            packages.install(self.path, self.package, cancel=cancel)
        self.assertEqual(os.listdir(os.path.dirname(self.path)), [])

    def test_a_missing_or_cut_file_is_not_installed(self):
        packages.install(self.path, self.package)
        with open(os.path.join(self.path, "sys.dic"), "wb") as f:
            f.write(b"dict")
        self.assertFalse(packages.installed(self.path, self.package))
        self.assertFalse(packages.installed(self.path + "x", self.package))

    def test_the_sources_are_pinned(self):
        for found, font in ((packages.JAPANESE, packages.FONT), (packages.CHINESE, packages.CHINESE_FONT),
                            (packages.CHINESE_TW, packages.CHINESE_TW_FONT)):
            for p in found:
                # PyPI never changes a file, and a commit of our own repository cannot change.
                self.assertRegex(p.url, r"^https://(files\.pythonhosted\.org/packages/"
                                        r"|raw\.githubusercontent\.com/thpoll83/polykybd-docs/[0-9a-f]{40}/)")
                self.assertRegex(p.sha256, "^[0-9a-f]{64}$")
            names = [os.path.basename(n) for p in found for n, _size in p.files]
            self.assertEqual(len(names), len(set(names)))
            self.assertIn(font, names)


class _Tagger:
    """What MeCab answers for these kana, the best one first."""
    ANSWERS = {
        "はしでたべる": ["はし:橋 で:で たべる:食べる", "はし:箸 で:で たべる:食べる", "はしで:端で たべる:食べる"],
        "はし": ["はし:橋", "はし:箸", "はし:端", "は:は し:死"],
        "はしで": ["はし:橋 で:で", "はし:箸 で:で", "はし:端 で:で"],
    }

    def __init__(self, args):
        self.args = args

    def parseNBest(self, n, kana):
        return "".join("".join(w.replace(":", "\t") + "\n" for w in s.split()) + "EOS\n"
                       for s in self.ANSWERS.get(kana, [f"{kana}:{kana}"])[:n])


class JapaneseTest(Folder):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(sys.modules, {"MeCab": types.SimpleNamespace(Tagger=_Tagger)})
        patch.start()
        self.addCleanup(patch.stop)
        self.engine = japanese.Japanese(self.folder)

    def test_the_order(self):
        found = self.engine.candidates("はしでたべる")
        self.assertEqual(found[:6], [(6, "橋で食べる"), (6, "箸で食べる"),
                                     (2, "橋"), (2, "箸"), (2, "端"), (2, "は死")])
        self.assertIn((3, "端で"), found)
        self.assertEqual(found[-4:], [(6, "ハシデタベル"), (2, "ハシ"), (2, "はし"), (6, "はしでたべる")])
        self.assertEqual(len(found), len(set(found)))

    def test_what_was_picked_comes_first_in_its_group(self):
        picked = {"はし": ("端",), "はしでたべる": ("箸で食べる",)}
        found = self.engine.candidates("はしでたべる", lambda r: picked.get(r, ()))
        self.assertEqual(found[:4], [(6, "箸で食べる"), (6, "橋で食べる"), (2, "端"), (2, "橋")])

    def test_letters_that_are_no_kana_yet_stay(self):
        self.assertEqual(self.engine.candidates("はしky")[0], (2, "橋"))
        self.assertEqual(self.engine.candidates("k"), [])
        self.assertEqual(self.engine.candidates(""), [])

    def test_a_character_without_a_picture_and_a_text_that_is_too_long(self):
        self.engine._characters = frozenset(map(ord, "はし箸端"))
        self.assertEqual({t for _n, t in self.engine.candidates("はし")}, {"箸", "端", "は", "はし"})
        self.engine._characters = None
        self.assertEqual(self.engine.candidates("あ" * 65), [])

    def test_a_folder_with_a_space_and_a_quote(self):
        folder = os.path.join(self.folder, "Tom's files")
        os.mkdir(folder)
        import shlex
        args = shlex.split(japanese.Japanese(folder)._tagger.args)
        self.assertEqual(args, ["-d", folder, "-r", os.path.join(folder, "polykybd.rc"), "-Oseg"])


class PicksTest(Folder):
    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.folder, "picks.json")

    def test_the_last_one_first_and_kept(self):
        p = picks.Picks(self.path)
        self.assertFalse(p.save_if_changed())
        for text in "橋箸端橋":
            p.add("はし", text)
        self.assertEqual(p.for_reading("はし"), ("橋", "端", "箸"))
        self.assertTrue(p.save_if_changed())
        self.assertFalse(p.save_if_changed())
        self.assertEqual(picks.Picks(self.path).for_reading("はし"), ("橋", "端", "箸"))
        if os.name == "posix":
            self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_the_oldest_reading_goes(self):
        p = picks.Picks(self.path)
        with mock.patch.object(picks, "MAX_READINGS", 2):
            for reading in ("a", "b", "a", "c"):
                p.add(reading, "x")
        self.assertEqual([p.for_reading(r) for r in "abc"], [("x",), (), ("x",)])

    def test_a_broken_file(self):
        for content in ("{", "[]", json.dumps({"format": 1, "picks": {"a": 3, "b": ["x", 4]}})):
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(content)
            with mock.patch("logging.Logger.warning"):
                p = picks.Picks(self.path)
            self.assertEqual(p.for_reading("a"), ())
        self.assertEqual(p.for_reading("b"), ("x",))


class PicturesTest(unittest.TestCase):
    def test_what_is_shown(self):
        self.assertEqual(pictures.shown("食べる", pictures.SMALL), "食べる")
        self.assertEqual(pictures.shown("橋で食べる", pictures.SMALL), "橋で食…")
        self.assertEqual(pictures.shown("橋で食べる", pictures.LARGE), "橋で食べる")
        self.assertEqual(pictures.shown("一二三四五六七八九", pictures.LARGE), "一二三四五六七…")

    def _pictures(self):
        p = pictures.Pictures("/nowhere")

        def cell(_char, px):           # a full square: the whole cell of the character
            out = np.zeros((3 * px, 3 * px), dtype=bool)
            out[px:2 * px, px:2 * px] = True
            return out
        p._cell = cell
        return p

    def test_every_length_fits_and_the_digit_stays_free(self):
        p = self._pictures()
        for n in range(1, 9):
            for size, limit in ((pictures.SMALL, 4), (pictures.LARGE, 8)):
                if n > limit:
                    continue
                mask = p.mask("x" * n, size)
                cells = pictures._SMALL_CELLS if size == pictures.SMALL else pictures._LARGE_CELLS
                px = cells.get(n, (16 if size == pictures.SMALL else 18, 0))[0]
                self.assertEqual(int(mask.sum()), n * px * px, (size, n))      # nothing cut off
                if size == pictures.SMALL:
                    self.assertFalse(mask[:, :36].any())

    def test_the_strips_are_the_picture_and_fit(self):
        rng = np.random.default_rng(1)
        for density in (0.02, 0.5, 1.0):
            mask = rng.random((40, 72)) < density
            back = np.zeros((40, 72), dtype=bool)
            for top, left, height, width, payload in pictures.split(mask):
                self.assertLessEqual(len(payload), pictures.MAX_PAYLOAD)
                back[top:top + height, left:left + width] = prc_codec.decode(payload, height, width)
            np.testing.assert_array_equal(back, mask)
        self.assertEqual(pictures.split(np.zeros((40, 72), dtype=bool)), [])


if __name__ == "__main__":
    unittest.main()
