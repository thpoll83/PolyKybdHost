"""Offline tests for the program-icon service: no network, no device.

A geometry regression is silent: the courtyard clear eats into the ESC glyph
and nothing fails.
"""
import os
import sys
import tempfile
import urllib.error
import unittest
# ⚠️ Plain import: mixing import forms for one module trips CodeQL's
# py/import-and-import-from.
import unittest.mock as mock

from polyhost.services import app_icons as ai
from polyhost.services import icon_binarise
from polyhost.services import os_app_icon

# The ESC glyph (U+238B) inks x 2..27, and `copy_overlay_to_buffer` clears a
# Chebyshev-3 courtyard around the overlay's ink, so a mark starting at x >= 31
# clears from 28. ESC_INK_RIGHT is re-derived from the preview data below;
# COURTYARD is KDISP_CY_DEFAULT.
ESC_INK_RIGHT = 27
COURTYARD = 3

# ⚠️ `<path>`, not `<rect>`: `svg_raster`, the primary rasteriser, parses path
# elements only, so `<rect>` fixtures gave an empty mask there.
def _rect_path(x, y, w, h):
    return f"M{x} {y} H{x + w} V{y + h} H{x} Z"


def _fixture(d):
    return ('<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
            f'<path d="{d}"/></svg>')


SQUARE = _fixture(_rect_path(0, 0, 24, 24))
WIDE = _fixture(_rect_path(0, 10, 24, 4))
TALL = _fixture(_rect_path(10, 0, 4, 24))
PADDED = _fixture(_rect_path(6, 6, 12, 12))
# A ring: the NONZERO fill rule turns the counter-wound inner square into a hole.
FRAME = _fixture(_rect_path(0, 0, 24, 24) +
                 " M4 4 V20 H20 V4 Z")
# ⚠️ Both render and rank positive (`mark_rank`: BARS 0.235, THIN_RING 0.634,
# FRAME 0.496), so the ranking tests compare usable marks; a solid shape is -1.00.
BARS = _fixture(" ".join((_rect_path(0, 2, 24, 4), _rect_path(0, 10, 24, 4),
                          _rect_path(0, 18, 24, 4))))
THIN_RING = _fixture(_rect_path(0, 0, 24, 24) + " M2 2 V22 H22 V2 Z")
# A filled disc with a small hole (`si:safari` in miniature): `score()` reads it
# inverted and rates it 0.479, above BARS' 0.235, yet the keycap shows a blob.
DISC_HOLE = _fixture("M0 12 A12 12 0 0 1 24 12 A12 12 0 0 1 0 12 Z "
                     "M10 7 A2 2 0 0 0 14 7 A2 2 0 0 0 10 7 Z")


def _svg(tmpdir, text, name="m.svg"):
    path = os.path.join(tmpdir, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def _needs_render(case):
    """⚠️ Gated on either rasteriser, not on cairosvg alone.

    cairosvg has no Windows wheel, so `svg_raster` is primary; requiring cairosvg
    skipped 24 of 62 tests on most users' platform.
    """
    _needs_pil(case)
    from polyhost.services import svg_raster
    if svg_raster.available():
        return
    try:
        import cairosvg          # noqa: F401
    except Exception:
        case.skipTest("neither svg_raster (fontTools+freetype) nor cairosvg")


def _needs_pil(case):
    """What the PNG path of `render_os_overlay` needs: no SVG rasteriser, so
    `_needs_render` does not skip it."""
    try:
        import numpy             # noqa: F401
        from PIL import Image    # noqa: F401
    except Exception:
        case.skipTest("Pillow/numpy not installed")


def _identity(icon=None, icon_path="", names=()):
    """An `os_app_icon.AppIdentity` with icon and display names from one
    resolution, as a real platform read gives it."""
    return os_app_icon.AppIdentity(icon=icon, icon_path=icon_path, names=names)


def _ring(draw, size):
    draw.ellipse([10, 10, size - 10, size - 10], outline=(20, 20, 20, 255), width=12)


def _disc(draw, size):
    draw.ellipse([0, 0, size, size], fill=(120, 120, 120, 255))


def _png(shape, size=128):
    """A real PNG, not a stub: the score these tests turn on is `icon_binarise`'s
    reading of actual pixels, and a mocked score would pin nothing."""
    import io
    from PIL import Image, ImageDraw
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shape(ImageDraw.Draw(image), size)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


class NormaliseTest(unittest.TestCase):

    def test_a_reverse_dns_id_keeps_its_LAST_component(self):
        # Without this rule these reduce to `orggimpgimp`, so every Linux desktop or
        # flatpak id resolves to no icon.
        self.assertEqual(ai.normalise("org.gimp.GIMP"), "gimp")
        self.assertEqual(ai.normalise("org.inkscape.Inkscape"), "inkscape")

    def test_a_trailing_version_goes(self):
        for name in ("gimp-2.0", "gimp-2.8", "gimp-3.0", "gimp 3"):
            self.assertEqual(ai.normalise(name), "gimp", name)
        self.assertEqual(ai.normalise("clion64"), "clion")

    def test_an_executable_suffix_goes(self):
        self.assertEqual(ai.normalise("soffice.bin"), "soffice")
        self.assertEqual(ai.normalise("Discord.exe"), "discord")

    def test_punctuation_goes_the_way_the_catalog_drops_it(self):
        # Simple Icons lowercases the title and drops non-alphanumerics; the same
        # reduction maps an executable name to a slug.
        self.assertEqual(ai.normalise("Sublime_Text"), "sublimetext")
        self.assertEqual(ai.normalise("Google Chrome"), "googlechrome")

    def test_nothing_in_nothing_out(self):
        self.assertEqual(ai.normalise(""), "")
        self.assertEqual(ai.normalise(None), "")


class CandidatesTest(unittest.TestCase):
    """Which names an app is tried under, in which order."""

    def test_the_DISPLAY_name_is_tried_before_the_executable_name(self):
        # The catalog is indexed by the vendor's product name, not the process name.
        tried = ai.candidates("WINWORD.EXE", ("Microsoft Word",))
        self.assertLess(tried.index("mdi:microsoft-word"),
                        min(i for i, n in enumerate(tried) if "winword" in n))

    def test_a_display_name_reaches_mdi_s_OWN_SPELLING(self):
        # `kebab("Microsoft Word")` is mdi's slug; `winword` can never reach it.
        self.assertIn("mdi:microsoft-word",
                      ai.candidates("WINWORD.EXE", ("Microsoft Word",)))
        self.assertIn("mdi:visual-studio-code",
                      ai.candidates("code", ("Visual Studio Code",)))

    def test_a_bare_mdi_name_needs_a_HYPHEN(self):
        # ⚠️ Safety rule for the display name: most mdi icons are generic UI symbols
        # (`yelp` reports "Help", `mdi:help` exists). Requiring a hyphen keeps
        # `microsoft-word` and refuses those.
        self.assertNotIn("mdi:help", ai.candidates("yelp", ("Help",)))
        self.assertNotIn("mdi:settings", ai.candidates("gnome-control-center",
                                                       ("Settings",)))
        self.assertIn("mdi:microsoft-word",
                      ai.candidates("winword", ("Microsoft Word",)))

    def test_an_OS_QUALIFIED_shipped_mark_REPLACES_the_plain_one_on_that_OS(self):
        # `photos` is a different app on macOS and Windows; Windows gets
        # `photos.windows.svg` and must not be offered the Mac rosette.
        windows = ai.candidates("photos", ("Photos",), ("windows",))
        self.assertIn("poly:photos.windows", windows)
        self.assertNotIn("poly:photos", windows)
        for keys in (("macos",), ("linux_gnome", "linux"), ()):
            tried = ai.candidates("photos", ("Photos",), keys)
            self.assertIn("poly:photos", tried, keys)
            self.assertNotIn("poly:photos.windows", tried, keys)

    def test_an_OS_with_no_qualified_file_keeps_the_plain_slug(self):
        # Most shipped marks have no OS variant; the OS must change nothing.
        self.assertEqual(ai.candidates("chrome", (), ("windows",)),
                         ai.candidates("chrome"))

    def test_paint_reaches_its_SHIPPED_mark(self):
        # No catalog carries Windows Paint, and its own icon does not survive
        # 1 bit, so the shipped `mspaint.svg` is what draws.
        self.assertIn("poly:mspaint", ai.candidates("mspaint", ("Paint",),
                                                    ("windows",)))
        self.assertIsNotNone(ai.local_icon_path("mspaint"))

    def test_simple_icons_is_tried_FIRST(self):
        # It carries the real brand mark where it has one; mdi's is an
        # interpretation. Order is preference, not a set of equals.
        self.assertEqual(ai.candidates("Inkscape")[0], "si:inkscape")
        self.assertEqual(ai.candidates("code", ("Visual Studio Code",))[0],
                         "si:visualstudiocode")

    def test_the_names_are_tried_in_the_ORDER_GIVEN(self):
        # Best first: on Windows `FileDescription` before `ProductName` (the suite).
        tried = ai.candidates("winword", ("Microsoft Word", "Microsoft Office"))
        self.assertLess(tried.index("si:microsoftword"),
                        tried.index("si:microsoftoffice"))

    def test_a_name_is_offered_ONCE(self):
        # Two display names can reduce to one slug, and a repeat costs a
        # round-trip to a 404 that the first one already proved.
        tried = ai.candidates("Inkscape", ("Inkscape", "inkscape"))
        self.assertEqual(len(tried), len(set(tried)))

    def test_the_BARE_mdi_name_is_never_tried_for_an_EXECUTABLE(self):
        # ⚠️ Stricter than the display-name rule: `code` resolves to a generic `</>`
        # glyph, a wrong icon for VS Code.
        self.assertNotIn("mdi:code", ai.candidates("code"))
        self.assertNotIn("mdi:terminal", ai.candidates("terminal"))

    def test_the_PREFIXED_mdi_names_are_tried(self):
        # Fallback when the OS gave no display name; every mdi `microsoft-*` stem is a
        # real product name.
        self.assertIn("mdi:microsoft-word", ai.candidates("word"))
        self.assertIn("mdi:adobe-acrobat", ai.candidates("acrobat"))

    def test_no_names_at_all_still_yields_the_executable_route(self):
        # The honest degradation when the OS says nothing: fewer candidates,
        # not zero.
        self.assertEqual(ai.candidates("Inkscape", ()),
                         ai.candidates("Inkscape"))
        self.assertTrue(ai.candidates("Inkscape", ()))

    def test_kebab_keeps_the_separators_normalise_drops(self):
        # The catalogs name the same brand differently, so one normalised form
        # cannot address both.
        self.assertEqual(ai.normalise("Visual Studio Code"), "visualstudiocode")
        self.assertEqual(ai.kebab("Visual Studio Code"), "visual-studio-code")
        self.assertEqual(ai.kebab("org.gimp.GIMP"), "gimp")
        self.assertEqual(ai.kebab("gimp-2.0"), "gimp")

class FormatValidationTest(unittest.TestCase):

    def test_only_an_svg_document_is_accepted(self):
        self.assertTrue(ai._is_svg(b'<svg viewBox="0 0 24 24"></svg>'))
        self.assertTrue(ai._is_svg(b'<?xml version="1.0"?><svg/>'))
        self.assertTrue(ai._is_svg(b'\n  <svg/>'))

    def test_an_error_page_is_refused_rather_than_cached(self):
        # A proxy or CDN error returning 200 would otherwise be stored under the
        # mark's name and fail at render time, where the cause is invisible.
        self.assertFalse(ai._is_svg(b"<!DOCTYPE html><html>404</html>"))
        self.assertFalse(ai._is_svg(b"Couldn't find the requested file"))
        self.assertFalse(ai._is_svg(b""))


class UserAgentTest(unittest.TestCase):

    def test_a_user_agent_is_SENT(self):
        # ⚠️ Required: the Iconify API answers 403 to `Python-urllib/<v>`.
        seen = {}

        class FakeResponse:
            def read(self): return b'<svg viewBox="0 0 24 24"/>'
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_open(request, timeout=None, context=None):
            # ⚠️ `context` is required: the fetch passes a trust store (platform plus
            # certifi). A fake without it raises a TypeError that `fetch_icon` swallows,
            # and the test passes without testing anything.
            seen["context"] = context
            seen["ua"] = request.get_header("User-agent")
            seen["url"] = request.full_url
            return FakeResponse()

        with mock.patch("urllib.request.urlopen", fake_open), \
                tempfile.TemporaryDirectory() as tmp:
            ai.fetch_icon("mdi:microsoft-word", tmp, allow_network=True)
        self.assertEqual(seen["ua"], ai.USER_AGENT)
        self.assertNotIn("urllib", seen["ua"].lower())
        self.assertIn("microsoft-word", seen["url"])
        self.assertIsNotNone(seen["context"], "no trust store was passed")


class OfflineTest(unittest.TestCase):

    def test_an_uncached_mark_returns_none_rather_than_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(ai.fetch_icon("gimp", tmp, allow_network=False))

    def test_a_cached_mark_needs_no_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _svg(tmp, SQUARE, "si-gimp.svg")
            self.assertEqual(ai.fetch_icon("gimp", tmp, allow_network=False), path)

    def test_the_cache_filename_carries_the_SOURCE(self):
        # The catalogs share names (`mdi:slack`, `si:slack`), so the file name must
        # include the catalog.
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "mdi-slack.svg")
            self.assertIsNone(ai.fetch_icon("si:slack", tmp, allow_network=False))
            self.assertTrue(ai.fetch_icon("mdi:slack", tmp, allow_network=False))

    def test_an_unknown_source_is_refused_rather_than_fetched(self):
        # ⚠️ A temp cache dir: with the real dir a leftover `nosuchcatalog-gimp.svg`
        # made later runs pass for the wrong reason.
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(ai.fetch_icon("nosuchcatalog:gimp", tmp,
                                            allow_network=True))
            _svg(tmp, SQUARE, "nosuchcatalog-gimp.svg")
            self.assertIsNone(ai.fetch_icon("nosuchcatalog:gimp", tmp,
                                            allow_network=False))

    def test_no_slug_needs_no_fetch(self):
        self.assertIsNone(ai.fetch_icon("", allow_network=False))

    def test_the_brand_name_comes_off_the_svgs_own_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _svg(tmp, '<svg><title>GIMP</title><path d="M0 0"/></svg>')
            self.assertEqual(ai.title_of(path), "GIMP")
            self.assertIsNone(ai.title_of(os.path.join(tmp, "nope.svg")))


class GeometryTest(unittest.TestCase):
    """The arithmetic that keeps the mark off the ESC glyph."""

    def test_the_BOX_clears_the_esc_glyph_and_its_courtyard(self):
        # Flush right, a box of B starts at 72 - B; 44 clears from 25 against ink at
        # 27, so 40 is the ceiling.
        for box in (ai.PROGRAM_ICON_BOX, ai.PROGRAM_ICON_BOX_MAX):
            left = ai.PANEL_W - box
            self.assertGreater(left - COURTYARD, ESC_INK_RIGHT,
                               f"a box of {box} would eat into the ESC legend")

    def test_the_SHIPPED_box_leaves_a_border_inside_that_ceiling(self):
        """⚠️ Two constraints: the ceiling (40) is the courtyard; the shipped box
        (38) is a look, because at 40 a square mark fills the panel edge to edge.
        Raising the box to the ceiling passes the test above and fails this one.
        """
        self.assertLess(ai.PROGRAM_ICON_BOX, ai.PANEL_H,
                        "a full-height mark leaves no border top or bottom")
        self.assertLessEqual(ai.PROGRAM_ICON_BOX, ai.PROGRAM_ICON_BOX_MAX)
        # ...and not so small that the only keycap with a whole free half of
        # panel is spent on whitespace.
        self.assertGreaterEqual(ai.PROGRAM_ICON_BOX, ai.PANEL_H - 6)

    def test_the_ESC_INK_yardstick_still_matches_the_shipped_legend(self):
        # Re-derive ESC_INK_RIGHT from the layout-editor preview data so a changed
        # glyph fails here.
        try:
            import numpy as np
            from polyhost.services import preview_data as pdata
            import sys
            sys.path.insert(0, os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__)))), "tools"))
            import oled_preview
        except Exception as exc:
            # Raise, not self.skipTest(): CodeQL cannot see skipTest never returns
            # (py/uninitialized-local-variable).
            raise unittest.SkipTest(
                f"preview data / renderer unavailable: {exc}") from exc
        data = pdata.PreviewData()
        if not data.load():
            self.skipTest("no shipped preview data")
        mask = np.zeros((ai.PANEL_H, ai.PANEL_W), dtype=bool)

        def setpix(x, y):
            if 0 <= x < ai.PANEL_W and 0 <= y < ai.PANEL_H:
                mask[y, x] = True

        oled_preview.Renderer(data.fonts).draw(setpix, [0x238B], 28, 23)
        self.assertTrue(mask.any(), "the ESC glyph drew nothing")
        self.assertEqual(int(mask.any(0).nonzero()[0].max()), ESC_INK_RIGHT)


class RenderTest(unittest.TestCase):

    def setUp(self):
        _needs_render(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def render(self, text):
        return ai.render_overlay(_svg(self.tmp.name, text))

    def test_the_mark_is_FLUSH_RIGHT(self):
        for name, text in (("square", SQUARE), ("wide", WIDE), ("tall", TALL)):
            mask = self.render(text)
            cols = mask.any(0).nonzero()[0]
            self.assertEqual(int(cols.max()), ai.PANEL_W - 1, name)

    def test_the_mark_CLEARS_the_esc_glyph_and_its_courtyard(self):
        for name, text in (("square", SQUARE), ("wide", WIDE), ("tall", TALL)):
            mask = self.render(text)
            first = int(mask.any(0).nonzero()[0].min())
            self.assertGreater(first - COURTYARD, ESC_INK_RIGHT, name)

    def test_the_mark_is_vertically_CENTRED(self):
        mask = self.render(WIDE)
        rows = mask.any(1).nonzero()[0]
        top, bottom = int(rows.min()), int(rows.max())
        self.assertLessEqual(abs(top - (ai.PANEL_H - 1 - bottom)), 1)

    def test_a_square_mark_FILLS_the_box(self):
        mask = self.render(SQUARE)
        rows, cols = mask.any(1).nonzero()[0], mask.any(0).nonzero()[0]
        self.assertEqual(len(rows), ai.PROGRAM_ICON_BOX)
        self.assertEqual(len(cols), ai.PROGRAM_ICON_BOX)

    def test_a_PADDED_mark_is_scaled_up_to_fill_the_box_too(self):
        # Marks do not all fill their 24x24 viewBox; scaling the measured ink gives
        # every mark the same visual size.
        mask = self.render(PADDED)
        self.assertEqual(len(mask.any(0).nonzero()[0]), ai.PROGRAM_ICON_BOX)

    def test_a_wide_mark_keeps_its_ASPECT(self):
        # A wordmark (KiCad, Zoom) reads BECAUSE the panel is landscape; stretching
        # it to a square would be the one change that throws that away.
        mask = self.render(WIDE)
        rows, cols = mask.any(1).nonzero()[0], mask.any(0).nonzero()[0]
        self.assertEqual(len(cols), ai.PROGRAM_ICON_BOX)
        self.assertLess(len(rows), ai.PROGRAM_ICON_BOX // 2)

    def test_nothing_lands_outside_the_panel(self):
        for text in (SQUARE, WIDE, TALL, PADDED):
            mask = self.render(text)
            self.assertEqual(mask.shape, (ai.PANEL_H, ai.PANEL_W))

    def test_the_LEFT_third_stays_blank_for_the_legend(self):
        # The whole point of a corner overlay: the firmware clears only around
        # the ink, so blank frame leaves the legend underneath intact.
        mask = self.render(SQUARE)
        self.assertFalse(mask[:, :ai.PANEL_W - ai.PROGRAM_ICON_BOX].any())

    def test_a_file_that_is_not_a_drawing_is_refused_not_drawn(self):
        self.assertIsNone(ai.render_overlay(
            _svg(self.tmp.name, "<html>nope</html>", "bad.svg")))
        self.assertIsNone(ai.render_overlay("/nonexistent/mark.svg"))

    def test_an_EMPTY_drawing_yields_nothing_rather_than_a_blank_overlay(self):
        # An overlay of no ink still costs a pool slot and a send, and the
        # keycap would look identical to having none.
        self.assertIsNone(ai.render_overlay(
            _svg(self.tmp.name,
                 '<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"/>',
                 "empty.svg")))


class ProgramOverlayTest(unittest.TestCase):
    """The resolution order: OS icon, then catalog, then nothing."""

    def test_the_name_comes_back_even_when_no_catalog_has_the_mark(self):
        # An unresolvable NAME and a resolvable one no catalog carries want
        # different diagnoses, so the caller has to tell them apart.
        with tempfile.TemporaryDirectory() as tmp:
            mask, name = ai.program_overlay("Inkscape", cache_dir=tmp,
                                            allow_network=False)
            self.assertIsNone(mask)
            self.assertEqual(name, "si:inkscape")

    def test_a_cached_mark_renders_with_no_network(self):
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "si-inkscape.svg")
            mask, name = ai.program_overlay("Inkscape", cache_dir=tmp,
                                            allow_network=False)
            self.assertEqual(name, "si:inkscape")
            self.assertIsNotNone(mask)
            self.assertTrue(mask.any())

    def test_the_SECOND_catalog_is_tried_when_the_first_has_nothing(self):
        # The whole reason there are two: Simple Icons carries no Microsoft at
        # all, so Word can only come from mdi.
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "mdi-microsoft-word.svg")
            mask, name = ai.program_overlay("word", cache_dir=tmp,
                                            allow_network=False)
            self.assertEqual(name, "mdi:microsoft-word")
            self.assertIsNotNone(mask)

    def test_the_MOST_LEGIBLE_candidate_wins_not_the_first_source(self):
        """⚠️ The best-scoring mark is chosen, not the first catalog's.

        `si:gnometerminal` (0.362) beat the shipped `poly:terminal` (0.415) under a
        fixed order, and a per-app table is what `docs/generic-icons-plan.md`
        refuses. Driven through a display name, the only route offering a bare mdi
        name.
        """
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, BARS, "si-visualstudiocode.svg")
            _svg(tmp, FRAME, "mdi-visual-studio-code.svg")
            bars = ai.mark_score(ai.render_overlay(_svg(tmp, BARS, "a.svg")))
            ring = ai.mark_score(ai.render_overlay(_svg(tmp, FRAME, "b.svg")))
            # BOTH usable, so this is a ranking and not a rejection.
            self.assertGreater(bars, 0.0, "the losing fixture must still render")
            self.assertGreater(ring, bars, "the fixtures do not differ in score")
            _, name = ai.program_overlay("code", _identity(names=("Visual Studio Code",)),
                                         tmp, allow_network=False)
            self.assertEqual(name, "mdi:visual-studio-code")

    def test_TWO_APPS_WITH_THE_SAME_ICON_FILENAME_get_DIFFERENT_slugs(self):
        """⚠️ The slug is the MRU cache key, and on macOS most system apps ship
        `AppIcon.icns`; keyed on the basename, every app was served Maps' mark.
        """
        _needs_render(self)
        icns = "/System/Applications/%s.app/Contents/Resources/AppIcon.icns"
        with tempfile.TemporaryDirectory() as tmp:
            maps = ai.program_overlay("Maps", _identity(
                icon=_png(_ring), icon_path=icns % "Maps"),
                tmp, allow_network=False)[1]
            # ⚠️ Another scoreable shape: a mark failing the 1-bit gate falls through to
            # the catalog and the test would assert nothing about the slug.
            photos = ai.program_overlay("Freeform", _identity(
                icon=_png(_ring, 96), icon_path=icns % "Freeform"),
                tmp, allow_network=False)[1]
            self.assertTrue(maps.startswith("os:AppIcon.icns@"), maps)
            self.assertTrue(photos.startswith("os:AppIcon.icns@"), photos)
            self.assertNotEqual(maps, photos)

    def test_THE_SAME_ICON_from_two_paths_SHARES_a_slug(self):
        """⚠️ The digest is of the icon bytes: identical icons share a slot, and an
        icon changed under a fixed path gets a new slug."""
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            a = ai.program_overlay("One", _identity(
                icon=_png(_ring), icon_path="/A/One.app/AppIcon.icns"),
                tmp, allow_network=False)[1]
            b = ai.program_overlay("Two", _identity(
                icon=_png(_ring), icon_path="/B/Two.app/AppIcon.icns"),
                tmp, allow_network=False)[1]
            self.assertEqual(a, b)

    def test_the_OS_ICON_IS_ASKED_BEFORE_THE_CATALOG(self):
        # ⚠️ The OS's own icon is exact, so a catalog mark that would resolve must not
        # take priority over it.
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "si-inkscape.svg")
            mask, name = ai.program_overlay(
                "Inkscape", _identity(icon=_png(_ring), icon_path="/t/inkscape.png"),
                tmp, allow_network=False)
            self.assertTrue(name.startswith("os:inkscape.png@"), name)
            self.assertIsNotNone(mask)
            self.assertTrue(mask.any())

    def test_an_OS_icon_that_does_not_survive_1_BIT_falls_through(self):
        # ⚠️ `MIN_SCORE` makes OS-first safe: a flat filled disc scores 0.06 and would
        # draw a blob, so the catalog gets it.
        _needs_render(self)
        blob = _png(_disc)
        _, _, score = ai.render_os_overlay(blob)
        self.assertLess(score, ai.icon_binarise.MIN_SCORE)   # the premise
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "si-inkscape.svg")
            mask, name = ai.program_overlay(
                "Inkscape", _identity(icon=blob, icon_path="/t/inkscape.png"),
                tmp, allow_network=False)
            self.assertEqual(name, "si:inkscape")
            self.assertIsNotNone(mask)

    def test_an_UNDECODABLE_OS_icon_falls_through_rather_than_ending_it(self):
        # A truncated .ico or an HTML error page under a .png name must not cost
        # the app the catalog route it would otherwise have had.
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "si-inkscape.svg")
            _, name = ai.program_overlay(
                "Inkscape", _identity(icon=b"<html>404</html>",
                                      icon_path="/t/inkscape.png"),
                tmp, allow_network=False)
            self.assertEqual(name, "si:inkscape")

    def test_the_identity_s_DISPLAY_NAMES_are_what_the_catalog_is_keyed_on(self):
        # An app whose icon is unreadable still gets the catalog key from the display
        # name; `winword` alone never reaches `microsoft-word`.
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "mdi-microsoft-word.svg")
            _, name = ai.program_overlay(
                "WINWORD.EXE", _identity(names=("Microsoft Word",)),
                tmp, allow_network=False)
            self.assertEqual(name, "mdi:microsoft-word")

    def test_NO_identity_is_a_degradation_not_an_error(self):
        # The honest shape for a caller with no pid -- a forwarded window
        # report, say. Fewer candidates, no crash, no OS lookup attempted.
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, SQUARE, "si-inkscape.svg")
            mask, name = ai.program_overlay("Inkscape", None, tmp,
                                            allow_network=False)
            self.assertEqual(name, "si:inkscape")
            self.assertIsNotNone(mask)


class SvgOsIconIsReadAsColourArtTest(unittest.TestCase):
    """An OS SVG icon must not be reduced to its silhouette.

    `_alpha` suits a one-path catalog mark but discards the art on a modern
    plate icon (GNOME Text Editor drew nothing). ⚠️ The real icon's scores are
    not asserted; the mechanism is: on a plate icon the colour reading beats
    the silhouette.
    """

    # A plate drawn as a path: `svg_raster` skips `<rect>`.
    PLATE = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
        '<path d="M32 8h64a24 24 0 0 1 24 24v64a24 24 0 0 1-24 24H32'
        'A24 24 0 0 1 8 96V32A24 24 0 0 1 32 8z" fill="#f6f5f4"/>'
        '<path d="M92 28l14 14-46 46-18 4 4-18z" fill="#241f31"/>'
        '</svg>'
    ).encode()

    MONO = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        '<path d="M12 2L2 22h20L12 2zm0 6l6 12H6l6-12z"/></svg>'
    ).encode()

    def _cairo(self):
        try:
            import cairosvg  # noqa: F401
        except Exception:
            self.skipTest("cairosvg not installed; the silhouette path is used")

    def _silhouette(self, svg):
        handle, path = tempfile.mkstemp(suffix=".svg")
        try:
            with os.fdopen(handle, "wb") as fh:
                fh.write(svg)
            return ai.render_overlay(path, ai.PROGRAM_ICON_BOX)
        finally:
            os.unlink(path)

    def test_the_silhouette_reading_of_a_plate_icon_is_a_BLOB(self):
        # Pins the premise. If this stops being true the change below is
        # solving a problem that no longer exists.
        mask = self._silhouette(self.PLATE)
        window = mask[:, ai.PANEL_W - ai.PROGRAM_ICON_BOX:]
        self.assertGreater(window.sum() / window.size, 0.6,
                           "the plate should swallow the drawing")
        self.assertLess(ai.icon_binarise.score(window),
                        ai.icon_binarise.MIN_SCORE,
                        "and MIN_SCORE should refuse it")

    def test_the_colour_reading_BEATS_the_silhouette_on_a_plate_icon(self):
        self._cairo()
        window = self._silhouette(self.PLATE)[:, ai.PANEL_W - ai.PROGRAM_ICON_BOX:]
        _, _, colour = ai._svg_colour_candidate(self.PLATE, ai.PROGRAM_ICON_BOX)
        self.assertGreater(colour, ai.icon_binarise.score(window))

    def test_render_os_overlay_returns_the_colour_candidate_for_a_plate(self):
        self._cairo()
        _, conversion, _ = ai.render_os_overlay(self.PLATE)
        self.assertNotEqual(conversion, "svg",
                            "the silhouette must not win on a plate icon")

    def test_a_monochrome_svg_reads_THE_SAME_either_way(self):
        # For a single-path mark the colour reading cannot change what is drawn.
        # ⚠️ Not zero differing pixels: `choose()` prefers a dither, which differs on
        # 20 anti-aliased edge pixels of 1444.
        self._cairo()
        silhouette = self._silhouette(self.MONO)
        colour, _, _ = ai._svg_colour_candidate(self.MONO, ai.PROGRAM_ICON_BOX)
        self.assertIsNotNone(colour)
        differing = int((silhouette != colour).sum())
        self.assertLess(differing, 0.02 * silhouette.size,
                        "a flat mark must not come back textured")

    def test_the_conversion_WITHOUT_diffusion_still_matches_exactly(self):
        # Pins "a flat mark has no midtones to diffuse".
        self._cairo()
        import io
        from PIL import Image
        import cairosvg
        raster = Image.open(io.BytesIO(cairosvg.svg2png(
            bytestring=self.MONO, output_width=160, output_height=160)))
        raster.load()
        alpha = dict(ai.icon_binarise.CONVERSIONS)["alpha"](raster, ai.PROGRAM_ICON_BOX)
        plain = dict(ai.icon_binarise.CONVERSIONS)["dither"](raster, ai.PROGRAM_ICON_BOX)
        self.assertEqual(int((alpha != plain).sum()), 0)

    def test_without_cairosvg_the_silhouette_is_still_used(self):
        # No cairosvg wheel on Windows and `svg_raster` gives coverage only, so the
        # fallback is the silhouette, not a blank keycap.
        with mock.patch.dict(sys.modules, {"cairosvg": None}):
            mask, conversion, _ = ai.render_os_overlay(self.MONO)
        self.assertIsNotNone(mask)
        self.assertEqual(conversion, "svg")

    def test_the_colour_candidate_never_raises_on_junk(self):
        self.assertIsNone(
            ai._svg_colour_candidate(b"<svg not really", 38)[0])


class WhyTheCatalogMissedTest(unittest.TestCase):
    """⚠️ A miss must say which kind of miss it was.

    A 404, a refused download and auto-fetch switched off each need a different
    action, and at the default level all three logged the same line.
    """

    def _reason(self, slug, **kw):
        reasons = {}
        with tempfile.TemporaryDirectory() as tmp:
            ai.fetch_icon(slug, tmp, reasons=reasons, **kw)
        return reasons.get(slug)

    def test_auto_fetch_being_OFF_is_named(self):
        self.assertIn("auto-fetch is off",
                      self._reason("si:gimp", allow_network=False))

    def test_an_unknown_SOURCE_is_named(self):
        self.assertEqual(self._reason("nosuchcatalog:gimp", allow_network=True),
                         "unknown source")

    def test_a_404_is_named_as_an_ORDINARY_answer(self):
        """Not a fault: the brand is not in the catalog and never will be."""
        err = urllib.error.HTTPError("u", 404, "Not Found", None, None)
        with mock.patch.object(ai.urllib.request, "urlopen", side_effect=err):
            self.assertEqual(self._reason("si:nope"), "not in the catalog (404)")

    def test_another_HTTP_status_is_NOT_called_a_missing_brand(self):
        err = urllib.error.HTTPError("u", 503, "Unavailable", None, None)
        with mock.patch.object(ai.urllib.request, "urlopen", side_effect=err):
            self.assertEqual(self._reason("si:nope"), "HTTP 503")

    def test_a_REFUSED_download_is_named(self):
        with mock.patch.object(ai.urllib.request, "urlopen",
                               side_effect=OSError("proxy refused")):
            self.assertIn("download failed", self._reason("si:nope"))

    def test_a_200_THAT_IS_NOT_AN_SVG_is_named(self):
        """Silent before this: a proxy error page returning 200 was refused by
        `_is_svg` and reported as if the brand did not exist."""
        body = b"<!DOCTYPE html><html>nope</html>"
        response = mock.MagicMock()
        response.read.return_value = body
        response.__enter__ = lambda self_: response
        response.__exit__ = lambda *a: False
        with mock.patch.object(ai.urllib.request, "urlopen", return_value=response):
            self.assertIn("not an SVG", self._reason("si:nope"))

    def test_the_MISS_LINE_carries_the_reason(self):
        """The reason is useless if `program_overlay` drops it."""
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertLogs(ai.log, level="INFO") as captured:
                mask, _ = ai.program_overlay("gimp", None, tmp,
                                             allow_network=False)
        self.assertIsNone(mask)
        line = "\n".join(captured.output)
        self.assertIn("No program mark for gimp", line)
        self.assertIn("auto-fetch is off", line)


class PolyKybdMarkTest(unittest.TestCase):
    """PolyHost's own windows draw the PolyKybd mark, never Python's."""

    def test_the_mark_wins_over_the_interpreters_OS_icon(self):
        _needs_render(self)
        python_icon = _png(_disc)
        mask, name = ai.program_overlay(
            "polyhost", _identity(python_icon, "/usr/bin/python3", ("Python",)),
            allow_network=False)
        self.assertEqual(name, ai.POLYKYBD_SLUG)
        self.assertTrue((mask == ai.polykybd_mark()).all())

    def test_the_mark_clears_the_ESC_courtyard_and_fits_the_box(self):
        import numpy as np
        mask = ai.polykybd_mark()
        self.assertEqual(mask.shape, (40, 72))
        cols = np.nonzero(mask.any(axis=0))[0]
        rows = np.nonzero(mask.any(axis=1))[0]
        self.assertGreaterEqual(cols[0], ESC_INK_RIGHT + COURTYARD + 1)
        self.assertLessEqual(cols[-1] - cols[0] + 1, ai.PROGRAM_ICON_BOX)
        self.assertLessEqual(rows[-1] - rows[0] + 1, ai.PROGRAM_ICON_BOX)

    def test_the_key_table_matches_the_tray_icon(self):
        """`POLYKYBD_KEYS` is a hand copy of the lit keys in pcolor.svg; this is
        what stops the two drifting apart."""
        import re
        svg = os.path.join(os.path.dirname(ai.__file__), os.pardir,
                           "res", "icons", "pcolor.svg")
        with open(svg, encoding="utf-8") as fh:
            text = fh.read()
        lit = re.findall(r'<rect x="([\d.]+)" y="([\d.]+)"[^>]*'
                         r'fill="url\(#keys\)"', text)
        self.assertTrue(lit)
        xs = sorted({float(x) for x, _ in lit})
        ys = sorted({float(y) for _, y in lit})
        grid = [["." for _ in xs] for _ in ys]
        for x, y in lit:
            grid[ys.index(float(y))][xs.index(float(x))] = "#"
        self.assertEqual(tuple("".join(row) for row in grid), ai.POLYKYBD_KEYS)




class ShippedMarkTest(unittest.TestCase):
    """`poly:` -- the marks that ship in this repo rather than in a catalog."""

    def test_a_shipped_mark_resolves_with_no_network_and_no_cache(self):
        # The point of shipping them: an offline machine, and an empty cache
        # dir, still draw. `allow_network=False` is the whole assertion.
        with tempfile.TemporaryDirectory() as tmp:
            path = ai.fetch_icon("poly:terminal", tmp, allow_network=False)
            self.assertIsNotNone(path, "the shipped terminal mark did not resolve")
            self.assertTrue(path.endswith("terminal.svg"), path)
            self.assertNotIn(tmp, path, "a shipped mark must not come from the cache")

    def test_every_shipped_mark_resolves_and_draws(self):
        """⚠️ The filename IS the slug, so a rename silently unhooks a mark --
        nothing else in the tree names these files."""
        _needs_render(self)
        for slug in ("terminal", "notes", "photos", "finder"):
            with self.subTest(slug=slug):
                path = ai.fetch_icon("poly:" + slug, allow_network=False)
                self.assertIsNotNone(path, slug)
                mask = ai.render_mark(path)
                self.assertIsNotNone(mask, slug)
                self.assertTrue(mask.any(), slug)

    def test_a_finished_mask_is_read_VERBATIM_not_re_binarised(self):
        """⚠️ `photos.png` is a mask, not an SVG: it has a dither that
        re-thresholding destroys. Asserted as pixel equality with the file."""
        _needs_render(self)
        import numpy as np
        from PIL import Image
        path = ai.fetch_icon("poly:photos", allow_network=False)
        with Image.open(path) as image:
            expected = np.array(image.convert("L")) > 127
        self.assertTrue((ai.load_mask(path) == expected).all())

    def test_a_mask_that_is_not_panel_sized_is_REFUSED_not_resized(self):
        # A resize IS a re-threshold, so the only safe answer is to decline.
        _needs_render(self)
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "wrong.png")
            Image.new("1", (ai.PANEL_W, ai.PANEL_H - 1), 1).save(path)
            self.assertIsNone(ai.load_mask(path))

    def test_a_slug_cannot_escape_the_shipped_directory(self):
        # The slug arrives from an application's own reported name.
        for hostile in ("../secrets", "..", ".hidden", "a/b", ""):
            with self.subTest(name=hostile):
                self.assertIsNone(ai.local_icon_path(hostile))


class AppleFamilyTest(unittest.TestCase):
    """The `apple-` mdi prefix, and why a one-word display name needs it."""

    def test_a_one_word_apple_app_reaches_the_mdi_apple_family(self):
        # `si:finder` is a 404 and the hyphen rule refuses a bare `mdi:finder`,
        # so before this prefix NOTHING in either catalog could answer Finder.
        self.assertIn("mdi:apple-finder", ai.candidates("Finder", ("Finder",)))

    def test_the_shipped_marks_are_offered_LAST(self):
        # Only a tie-break under score ranking, but the tie should go to a real
        # brand mark rather than a generic one of ours.
        offered = ai.candidates("Finder", ("Finder",))
        self.assertEqual(offered[-1], "poly:finder")
        self.assertTrue(all(not n.startswith("poly:") for n in offered[:-1]), offered)


def _plate(draw, size):
    """A rounded plate with two holes: clears `MIN_SCORE` but reads as mush
    (gate 0.117 vs floor 0.08)."""
    draw.rounded_rectangle([2, 2, size - 2, size - 2], radius=size // 6,
                           fill=(40, 40, 40, 255))
    draw.ellipse([size * 0.25, size * 0.3, size * 0.4, size * 0.45],
                 fill=(255, 255, 255, 255))
    draw.ellipse([size * 0.6, size * 0.3, size * 0.75, size * 0.45],
                 fill=(255, 255, 255, 255))


class OsIconCompetesRatherThanWinsTest(unittest.TestCase):
    """⚠️ On macOS every system `.icns` cleared `MIN_SCORE`, so the catalog and
    shipped marks were never reached. `MIN_SCORE` gates drawing when nothing
    else exists; it must not decide a contest against something better.
    """

    def test_an_OS_icon_that_clears_the_floor_still_LOSES_to_a_better_mark(self):
        _needs_render(self)
        plate = _png(_plate)
        gate = ai.render_os_overlay(plate)[2]
        self.assertGreaterEqual(gate, icon_binarise.MIN_SCORE,
                                "fixture must CLEAR the floor, or it proves nothing")
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, THIN_RING, "si-inkscape.svg")
            mask, name = ai.program_overlay(
                "Inkscape", _identity(icon=plate, icon_path="/x/AppIcon.icns"),
                tmp, allow_network=False)
            self.assertEqual(name, "si:inkscape", "the OS icon won anyway")
            self.assertIsNotNone(mask)

    def test_a_BETTER_OS_icon_keeps_the_win(self):
        # The other half: the OS icon is exact by construction, so it must not
        # be thrown away just for being the OS icon.
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, BARS, "si-inkscape.svg")
            _, name = ai.program_overlay(
                "Inkscape", _identity(icon=_png(_ring),
                                      icon_path="/x/AppIcon.icns"),
                tmp, allow_network=False)
            self.assertTrue(name.startswith("os:"), name)

    def test_the_OS_icon_keeps_a_TIE(self):
        """Evaluated first and replaced only on a strict `>`, so identical
        legibility goes to the application's own art."""
        _needs_render(self)
        import numpy as np
        ring = _png(_ring)
        with tempfile.TemporaryDirectory() as tmp:
            os_mask = ai.render_os_overlay(ring)[0]
            # the same picture offered by the catalog as well
            from PIL import Image
            path = os.path.join(tmp, "si-inkscape.png")
            Image.fromarray((os_mask * 255).astype("uint8"), "L").convert(
                "1").save(path)
            # Catalog names only: a shipped `poly:` mark outranks both on
            # purpose (ShippedMarkOutranksCatalogTest), which is not this tie.
            with mock.patch.object(ai, "fetch_icon", side_effect=lambda name, *a, **k:
                                   None if name.startswith("poly:") else path):
                _, name = ai.program_overlay(
                    "Inkscape", _identity(icon=ring,
                                          icon_path="/x/AppIcon.icns"),
                    tmp, allow_network=False)
        self.assertTrue(name.startswith("os:"), name)


class OsIconLogLineTest(unittest.TestCase):
    """Exactly one verdict line per OS icon, and it matches the gate (the
    "does not survive 1-bit" line used to print for passing icons too)."""

    # ⚠️ `_needs_pil`, not `_needs_render`: the icon is a PNG, the cache dir is
    # empty and the network is off, so no SVG is drawn on either path.
    def _lines(self, icon):
        with tempfile.TemporaryDirectory() as tmp, \
                self.assertLogs("PolyHost", "INFO") as cm:
            ai.program_overlay("Inkscape",
                               _identity(icon=icon, icon_path="/t/inkscape.png"),
                               tmp, allow_network=False)
        return [r.getMessage() for r in cm.records
                if r.getMessage().startswith("The OS icon for")]

    def test_a_passing_icon_is_only_a_CANDIDATE(self):
        _needs_pil(self)
        lines = self._lines(_png(_ring))
        self.assertEqual(1, len(lines), lines)
        self.assertIn("is a CANDIDATE", lines[0])

    def test_a_failing_icon_only_does_not_survive(self):
        _needs_pil(self)
        lines = self._lines(_png(_disc))
        self.assertEqual(1, len(lines), lines)
        self.assertIn("does not survive 1-bit", lines[0])


class JetBrainsOutlineMarksTest(unittest.TestCase):
    """The shipped JetBrains IDE marks: the Simple Icons plate, hollowed out.

    `mark_rank` reads the plate inside-out. The outline must read the right way
    up, beat the plate, and be picked by EXE name.
    """

    IDES = ("clion", "datagrip", "goland", "intellijidea", "phpstorm",
            "pycharm", "rider", "rubymine", "webstorm")

    def test_each_mark_reads_the_right_way_up_and_beats_its_plate(self):
        _needs_render(self)
        for ide in self.IDES:
            with self.subTest(ide):
                mark = ai.render_mark(os.path.join(ai.PROGRAM_ICON_DIR, ide + ".png"))
                plate = ai.render_mark(os.path.join(ai.PROGRAM_ICON_DIR, "src",
                                                    "si-%s.svg" % ide))
                self.assertIsNotNone(mark)
                self.assertTrue(ai.mark_rank(mark)[0], "read inside-out")
                self.assertFalse(ai.mark_rank(plate)[0], "premise: the plate is inside-out")
                self.assertGreater(ai.mark_rank(mark), ai.mark_rank(plate))
                self.assertFalse(mark[:, :34].any(), "ink would reach the ESC legend")

    def test_no_stray_pixels_inside_the_frame(self):
        """Letters must clear the frame by 1 px, and no set pixel may have exactly
        one set 4-neighbour (spurs seen on hardware)."""
        _needs_render(self)
        import numpy as np
        for ide in self.IDES:
            with self.subTest(ide):
                mark = ai.render_mark(os.path.join(ai.PROGRAM_ICON_DIR, ide + ".png"))
                rows, cols = np.flatnonzero(mark.any(1)), np.flatnonzero(mark.any(0))
                y0, y1, x0, x1 = rows[0] + 2, rows[-1] - 2, cols[0] + 2, cols[-1] - 2
                inner = mark[y0:y1 + 1, x0:x1 + 1]
                ring = np.concatenate((inner[0], inner[-1], inner[:, 0], inner[:, -1]))
                self.assertFalse(ring.any(), "a letter touches the frame's gutter")
                pad = np.pad(inner, 1)
                n = (pad[:-2, 1:-1].astype(int) + pad[2:, 1:-1]
                     + pad[1:-1, :-2] + pad[1:-1, 2:])
                self.assertEqual([], np.argwhere(inner & (n == 1)).tolist())

    def test_the_resolver_picks_them_by_exe_and_display_name(self):
        _needs_render(self)
        cases = (("clion64", "CLion", "poly:clion"),
                 ("pycharm64", "PyCharm", "poly:pycharm"),
                 ("idea64", "IntelliJ IDEA", "poly:intellijidea"))
        with tempfile.TemporaryDirectory() as tmp:
            for exe, name, want in cases:
                with self.subTest(exe):
                    mask, got = ai.program_overlay(exe, _identity(names=(name,)),
                                                   tmp, allow_network=False)
                    self.assertEqual(want, got)
                    self.assertIsNotNone(mask)


    def test_the_resolver_picks_them_by_exe_name_ALONE(self):
        """A forwarded IDE with no desktop entry arrives with only its executable
        name; `idea` must still resolve."""
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            for exe, want in (("clion", "poly:clion"), ("idea", "poly:idea"),
                              ("idea64", "poly:idea")):
                with self.subTest(exe):
                    mask, got = ai.program_overlay(exe, _identity(names=()),
                                                   tmp, allow_network=False)
                    self.assertEqual(want, got)
                    self.assertIsNotNone(mask)

    def test_the_exe_slug_is_the_SAME_mark(self):
        with open(os.path.join(ai.PROGRAM_ICON_DIR, "idea.png"), "rb") as a, \
                open(os.path.join(ai.PROGRAM_ICON_DIR, "intellijidea.png"), "rb") as b:
            self.assertEqual(a.read(), b.read())

def _solid_png(size):
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (size, size), (0, 0, 0, 255)).save(buf, "PNG")
    return buf.getvalue()


try:
    _PNG_40 = _solid_png(40)
except Exception:          # PIL absent: the test that needs it errors loudly
    _PNG_40 = b""


class RasteriserMissingTest(unittest.TestCase):
    """Without svg_raster's dependencies every SVG mark is lost; the log must
    name them, not `cairosvg`, the last fallback tried."""

    def setUp(self):
        ai._warn_rasteriser_missing.cache_clear()
        self.addCleanup(ai._warn_rasteriser_missing.cache_clear)

    def _draw_without_rasterisers(self):
        from polyhost.services import svg_raster
        with mock.patch.object(svg_raster, "rasterise", return_value=None), \
                mock.patch.object(svg_raster, "unavailable_reason",
                                  return_value="ImportError: No module named 'freetype'"), \
                mock.patch.dict(sys.modules, {"cairosvg": None}):
            return ai._alpha(ai.local_icon_path("googlechrome"), 40)

    def test_the_log_names_the_PRIMARY_cause_once(self):
        with self.assertLogs(ai.log, level="DEBUG") as logs:
            self.assertIsNone(self._draw_without_rasterisers())
            self.assertIsNone(self._draw_without_rasterisers())
        warnings = [r for r in logs.records if r.levelname == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("freetype", warnings[0].getMessage())
        debug = [r.getMessage() for r in logs.records if r.levelname == "DEBUG"]
        self.assertTrue(debug and all("svg_raster cannot run" in m for m in debug))

    def test_a_WORKING_fallback_does_not_warn(self):
        """With cairosvg drawing the mark, a missing svg_raster costs nothing,
        and "every SVG mark is skipped" would be false (review, #337)."""
        from polyhost.services import svg_raster
        fake = mock.Mock()
        fake.svg2png.side_effect = lambda **kw: _PNG_40
        with mock.patch.object(svg_raster, "rasterise", return_value=None), \
                mock.patch.object(svg_raster, "unavailable_reason",
                                  return_value="ImportError: No module named 'freetype'"), \
                mock.patch.dict(sys.modules, {"cairosvg": fake}), \
                self.assertNoLogs(ai.log, level="WARNING"):
            self.assertIsNotNone(ai._alpha(ai.local_icon_path("googlechrome"), 40))

    def test_an_unsupported_FILE_does_not_warn(self):
        from polyhost.services import svg_raster
        with mock.patch.object(svg_raster, "rasterise", return_value=None), \
                mock.patch.object(svg_raster, "unavailable_reason", return_value=None), \
                mock.patch.dict(sys.modules, {"cairosvg": None}), \
                self.assertLogs(ai.log, level="DEBUG") as logs:
            ai._alpha(ai.local_icon_path("googlechrome"), 40)
        self.assertFalse([r for r in logs.records if r.levelname == "WARNING"])


class ShippedMarkOutranksCatalogTest(unittest.TestCase):
    """A shipped `poly:` mark beats a higher-scoring catalog mark: `score()`
    rewards thin line art, so the solid Chrome logo lost to `mdi:google-chrome`.
    """

    def test_a_shipped_mark_beats_a_higher_scoring_catalog_mark(self):
        self.assertGreater(ai.contest_key((True, 0.24), "poly:chrome"),
                           ai.contest_key((True, 0.61), "mdi:google-chrome"))

    def test_it_beats_the_OS_icon_too(self):
        self.assertGreater(ai.contest_key((True, 0.24), "poly:chrome"),
                           ai.contest_key((True, 0.61), "os:chrome.exe@abc"))

    def test_an_INVERTED_shipped_mark_gets_no_precedence(self):
        """Polarity still outranks everything, as `mark_rank` documents."""
        self.assertLess(ai.contest_key((False, 0.9), "poly:chrome"),
                        ai.contest_key((True, 0.1), "mdi:google-chrome"))

    def test_between_two_catalog_marks_the_score_still_decides(self):
        self.assertGreater(ai.contest_key((True, 0.6), "mdi:a"),
                           ai.contest_key((True, 0.5), "si:a"))

    def test_EVERY_name_chrome_reports_reaches_the_shipped_mark(self):
        """Windows reports `chrome`; Linux and macOS report `google-chrome`, which
        normalises to `googlechrome`. Both must find the shipped mark."""
        for app, names in [("chrome", ()), ("google-chrome", ()),
                           ("Google Chrome", ()),
                           ("google-chrome", ("Google Chrome",))]:
            with self.subTest(app=app, names=names):
                shipped = [c for c in ai.candidates(app, names)
                           if c.startswith(ai.LOCAL_SOURCE + ":")
                           and ai.local_icon_path(c.split(":", 1)[1])]
                self.assertTrue(shipped, ai.candidates(app, names))

    def test_both_chrome_slugs_are_the_SAME_mark(self):
        with open(os.path.join(ai.PROGRAM_ICON_DIR, "chrome.svg"), "rb") as a, \
                open(os.path.join(ai.PROGRAM_ICON_DIR, "googlechrome.svg"), "rb") as b:
            self.assertEqual(a.read(), b.read())

    def test_the_shipped_chrome_mark_reads_the_right_way_up(self):
        _needs_render(self)
        mark = ai.render_mark(os.path.join(ai.PROGRAM_ICON_DIR, "chrome.svg"))
        self.assertIsNotNone(mark)
        self.assertTrue(ai.mark_rank(mark)[0])
        self.assertFalse(mark[:, :34].any(), "ink would reach the ESC legend")

    def test_only_the_chrome_executable_asks_for_it(self):
        """No table: Edge and Brave derive other slugs and keep their marks."""
        self.assertIn("poly:chrome", ai.candidates("chrome", ("Google Chrome",)))
        self.assertNotIn("poly:chrome", ai.candidates("msedge", ("Microsoft Edge",)))


class PolarityOutranksScoreTest(unittest.TestCase):
    """⚠️ Ranking on score alone prefers `si:safari` (0.610, read inside-out)
    over `mdi:apple-safari` (0.532). An inverted reading rates the holes, which
    on the keycap is a blob.
    """

    def test_a_NORMAL_reading_beats_an_inverted_one_that_scores_HIGHER(self):
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            blob = ai.render_overlay(_svg(tmp, DISC_HOLE, "blob.svg"))
            bars = ai.render_overlay(_svg(tmp, BARS, "bars.svg"))
            # The premise, asserted rather than assumed: without it this test
            # would pass for the ordinary reason and pin nothing.
            self.assertFalse(ai.mark_rank(blob)[0], "fixture must read inverted")
            self.assertTrue(ai.mark_rank(bars)[0], "fixture must read normally")
            self.assertGreater(ai.mark_score(blob), ai.mark_score(bars),
                               "the inverted fixture must SCORE HIGHER")

            _svg(tmp, DISC_HOLE, "si-inkscape.svg")
            _svg(tmp, BARS, "mdi-inkscape-studio.svg")
            with mock.patch.object(ai, "candidates",
                                   return_value=["si:inkscape",
                                                 "mdi:inkscape-studio"]):
                _, name = ai.program_overlay("Inkscape", cache_dir=tmp,
                                             allow_network=False)
            self.assertEqual(name, "mdi:inkscape-studio")

    def test_an_inverted_reading_still_wins_when_it_is_the_ONLY_one(self):
        """A PREFERENCE, not a veto -- a genuine dark-plate app icon with no
        alternative must still draw."""
        _needs_render(self)
        with tempfile.TemporaryDirectory() as tmp:
            _svg(tmp, DISC_HOLE, "si-inkscape.svg")
            mask, name = ai.program_overlay("Inkscape", cache_dir=tmp,
                                            allow_network=False)
            self.assertEqual(name, "si:inkscape")
            self.assertIsNotNone(mask)


if __name__ == "__main__":
    unittest.main()
