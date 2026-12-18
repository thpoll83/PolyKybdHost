"""vector_icons: a Material icon at a height without an SVG uses the opsz drawing."""
import tempfile
import unittest
from pathlib import Path

from polyhost.res.overlay_sources import vector_icons as V

FULL = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -960 960 960">'
        '<path d="M0 -960H960V0H0Z"/></svg>')
LEFT = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 -960 960 960">'
        '<path d="M0 -960H480V0H0Z"/></svg>')


class OpszTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        V.svg_path("ms:box", 40, self.dir).write_text(FULL)
        V.MISSING_OPSZ.clear()

    def tearDown(self):
        self.tmp.cleanup()
        V.MISSING_OPSZ.clear()

    def test_without_opsz_file_scales_the_svg_and_records_it(self):
        m = V.render("ms:box", (18, 2, 36, 36), vector_dir=self.dir, target=36)
        self.assertEqual(int(m.sum()), 36 * 36)
        self.assertEqual(V.MISSING_OPSZ, {("ms:box", 36)})

    def test_opsz_file_is_used_at_its_height(self):
        V.opsz_path("ms:box", 36, self.dir).write_text(LEFT)
        m = V.render("ms:box", (18, 2, 36, 36), vector_dir=self.dir, target=36)
        self.assertEqual(int(m.sum()), 18 * 36)
        self.assertEqual(V.MISSING_OPSZ, set())

    def test_native_size_does_not_use_opsz(self):
        V.opsz_path("ms:box", 40, self.dir).write_text(LEFT)
        m = V.render("ms:box", (16, 0, 40, 40), vector_dir=self.dir, target=40)
        self.assertEqual(int(m.sum()), 40 * 40)


if __name__ == "__main__":
    unittest.main()
