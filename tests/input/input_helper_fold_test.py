"""The shared base class's compatible-layout fallback, and the three maps.

This is the path Windows and GNOME take: neither overrides `set_language`, so
both cycle the OS with keystrokes and both depend on the fallback added here.
KDE and macOS have real selectors and override it entirely — they read the
same `self.comp`, from their own code."""

import unittest
from unittest.mock import call, mock_open, patch

from polyhost.input.input_helper import InputHelper
from polyhost.lang.lang_compat import LangComp


def setUpModule():
    """The real Controller would press the layout shortcut on the computer that runs the
    test. On Linux it also opens a display connection, which fails when the X server
    restarts between two tests."""
    controller = patch("polyhost.input.input_helper.Controller")
    controller.start()
    unittest.addModuleCleanup(controller.stop)


class FakeCycler(InputHelper):
    """An OS whose layout list is fixed and whose Win/Super+Space works.

    `get_current_language` advances one step per call, which is what the real
    helper observes after each keypress — so `presses` counts how much the
    user would actually see the language indicator flicker."""

    def __init__(self, platform, installed, current=None):
        super().__init__(platform)
        self.installed = list(installed)
        self.cur = current or self.installed[0]
        self.reads = 0

    def get_languages(self):
        return self.installed

    def get_current_language(self):
        self.reads += 1
        if self.reads > 1:      # the first read is the state before any press
            i = self.installed.index(self.cur)
            self.cur = self.installed[(i + 1) % len(self.installed)]
        return True, self.cur


class DirectMatchTest(unittest.TestCase):
    """What already worked, and must keep working: folding within a language."""

    def test_the_exact_culture_is_found(self):
        ok, got = FakeCycler("windows", ["en-US", "de-DE"]).set_language("de", "DE")
        self.assertTrue(ok)
        self.assertEqual(got, "de-DE")

    def test_a_region_the_os_lacks_still_lands_on_its_language(self):
        # de-AT on a box with only de-DE. This is the two-character fallback
        # that has always been there, and is most likely what people remember
        # as "the compat file working on Windows" — it is not the file.
        ok, got = FakeCycler("windows", ["en-US", "de-DE"]).set_language("de", "AT")
        self.assertTrue(ok)
        self.assertEqual(got, "de-DE")


class CompatibleLayoutFallbackTest(unittest.TestCase):
    """What did not work: a language no OS ships a keyboard for."""

    def test_tahitian_folds_onto_french(self):
        h = FakeCycler("windows", ["en-US", "fr-FR"])
        ok, got = h.set_language("ty", "PF")
        self.assertTrue(ok, got)
        self.assertEqual(got, "fr-FR")

    def test_quechua_folds_onto_the_latin_american_layout(self):
        h = FakeCycler("windows", ["en-US", "es-MX"])
        ok, got = h.set_language("qu", "PE")
        self.assertTrue(ok, got)
        self.assertEqual(got, "es-MX")

    def test_basque_folds_onto_spanish(self):
        h = FakeCycler("windows", ["en-US", "es-ES"])
        ok, got = h.set_language("eu", "ES")
        self.assertTrue(ok, got)
        self.assertEqual(got, "es-ES")

    def test_kabyle_takes_french_before_the_arabic_algeria_fold(self):
        # kb-DZ has its own entry; without it the dz=ar-SA fold picks Arabic.
        h = FakeCycler("windows", ["en-US", "ar-SA", "fr-FR"])
        ok, got = h.set_language("kb", "DZ")
        self.assertTrue(ok, got)
        self.assertEqual(got, "fr-FR")

    def test_arabic_algeria_still_takes_the_arabic_fold(self):
        h = FakeCycler("windows", ["en-US", "fr-FR", "ar-SA"])
        ok, got = h.set_language("ar", "DZ")
        self.assertTrue(ok, got)
        self.assertEqual(got, "ar-SA")

    def test_chichewa_folds_onto_us(self):
        h = FakeCycler("windows", ["fr-FR", "en-US"])
        ok, got = h.set_language("ny", "MW")
        self.assertTrue(ok, got)
        self.assertEqual(got, "en-US")

    def test_northern_sami_takes_norwegian_before_the_danish_fold(self):
        h = FakeCycler("windows", ["en-US", "da-DK", "nb-NO"])
        ok, got = h.set_language("se", "NO")
        self.assertTrue(ok, got)
        self.assertEqual(got, "nb-NO")

    def test_gnome_gets_the_same_fallback(self):
        # GNOME does not override set_language either, and its helper used to
        # build a LangComp it never read.
        h = FakeCycler("linux", ["en-US", "fr-FR"])
        ok, got = h.set_language("ty", "PF")
        self.assertTrue(ok, got)
        self.assertEqual(got, "fr-FR")

    def test_a_fold_the_os_does_not_have_costs_no_keypresses(self):
        """Each attempt cycles the OS with real Win/Super+Space presses, which
        the user sees as the language indicator flickering. An alternative the
        machine does not have must not buy a round of them —
        `_set_language_direct` refuses before it touches the controller."""
        h = FakeCycler("windows", ["en-US"])
        ok, msg = h.set_language("qu", "PE")        # folds onto es-MX
        self.assertFalse(ok)
        self.assertIn("qu-PE", msg)
        self.assertEqual(h.reads, 0, "pressed keys for a layout that is absent")

    def test_a_helper_with_no_map_keeps_the_old_behaviour(self):
        h = FakeCycler(None, ["en-US"])
        self.assertIsNone(h.comp)
        ok, msg = h.set_language("ty", "PF")
        self.assertFalse(ok)
        self.assertIn("No compatible language", msg)

    def test_the_failure_names_what_was_asked_for_not_the_last_fold_tried(self):
        h = FakeCycler("windows", ["ja-JP"])
        ok, msg = h.set_language("ty", "PF")
        self.assertFalse(ok)
        self.assertIn("ty-PF", msg)


class HelperWiringTest(unittest.TestCase):
    """Which map each real helper loads.

    ⚠️ **Not checkable from the DATA**: the macOS and Windows maps currently
    hold identical values, so a helper wired to the wrong one behaves exactly
    the same today and diverges the first time the files differ. `LangComp`
    records its platform so this can be asserted at all."""

    def test_each_helper_loads_its_own_platforms_map(self):
        from polyhost.input.win_helper import WindowsInputHelper
        from polyhost.input.macos_helper import MacOSInputHelper
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
        for helper, platform in ((WindowsInputHelper(), "windows"),
                                 (MacOSInputHelper(), "macos"),
                                 (LinuxPlasmaHelper(), "linux"),
                                 (LinuxGnomeInputHelper(), "linux")):
            with self.subTest(helper=type(helper).__name__):
                self.assertIsNotNone(helper.comp, "no compatibility map loaded")
                self.assertEqual(helper.comp.platform, platform)

    def test_every_helper_has_a_logger(self):
        """`LinuxPlasmaHelper` did not call `super().__init__()` at all, so
        `self.log` was missing and each of its `except` paths raised
        AttributeError instead of logging — the same defect fixed for
        `MacOSInputHelper` in 9d74546."""
        from polyhost.input.win_helper import WindowsInputHelper
        from polyhost.input.macos_helper import MacOSInputHelper
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
        for helper in (WindowsInputHelper(), MacOSInputHelper(),
                       LinuxPlasmaHelper(), LinuxGnomeInputHelper()):
            with self.subTest(helper=type(helper).__name__):
                self.assertTrue(hasattr(helper, "log"))


class NativeWindowsPathTest(unittest.TestCase):
    """`WindowsInputHelper` OVERRIDES `set_language` when
    `dev_win_native_set_language` is on, so the inherited fallback is not
    reached unless the native path hands back to it.

    ⚠️ The first case below is not an edge case: a fold language has no LCID
    *by construction*. `locale.windows_locale` lists Windows cultures, and
    Tahitian, Filipino and Quechua are not among them — so a hard return there
    switched folds off for exactly the ~60 layouts that need them."""

    def _helper(self, installed, native):
        from polyhost.input.win_helper import WindowsInputHelper

        class Fake(WindowsInputHelper):
            def __init__(self):
                super().__init__({"dev_win_native_set_language": native})
                self.installed = list(installed)
                self.cur = self.installed[0]
                self.reads = 0

            def get_languages(self):
                return self.installed

            def get_current_language(self):
                self.reads += 1
                if self.reads > 1:
                    i = self.installed.index(self.cur)
                    self.cur = self.installed[(i + 1) % len(self.installed)]
                return True, self.cur

        return Fake()

    def test_a_language_with_no_lcid_still_reaches_the_fallback(self):
        h = self._helper(["en-US", "fr-FR"], native=True)
        ok, got = h.set_language("ty", "PF")        # no Windows culture "ty_pf"
        self.assertTrue(ok, got)
        self.assertEqual(got, "fr-FR")

    def test_a_failed_LoadKeyboardLayout_still_reaches_the_fallback(self):
        import ctypes
        from unittest.mock import MagicMock, patch
        user32 = MagicMock()
        user32.LoadKeyboardLayoutW.return_value = 0      # the documented failure
        windll = MagicMock(user32=user32)
        h = self._helper(["en-US", "de-DE"], native=True)
        # de-DE HAS an LCID, so this gets past the first branch and into the
        # Win32 call — the branch that used to return False outright.
        with patch.object(ctypes, "windll", windll, create=True):
            ok, got = h.set_language("de", "DE")
        self.assertTrue(ok, got)
        self.assertEqual(got, "de-DE")
        user32.LoadKeyboardLayoutW.assert_called_once()

    def test_the_setting_off_takes_the_inherited_path(self):
        h = self._helper(["en-US", "fr-FR"], native=False)
        ok, got = h.set_language("ty", "PF")
        self.assertTrue(ok, got)
        self.assertEqual(got, "fr-FR")


class StuckReadTest(unittest.TestCase):
    """The field bug: the switch lands, the OBSERVATION does not follow.

    Windows read the current language out of a fresh PowerShell process, where
    `InputLanguage.CurrentInputLanguage` reports the per-thread default rather
    than the foreground window's layout. It returned the same `ko-KR` on eight
    consecutive reads while eight Win+Space presses were demonstrably landing,
    so `set_language` could never see its target and reported failure for a
    switch that had worked."""

    class Frozen(InputHelper):
        """An OS whose layout never appears to change, however many presses."""
        def __init__(self, platform, installed, frozen_at):
            super().__init__(platform)
            self.installed = list(installed)
            self.frozen_at = frozen_at
            self.presses = 0
        def get_languages(self):
            return self.installed
        def get_current_language(self):
            return True, self.frozen_at

    def test_a_language_that_never_moves_is_named_as_such(self):
        h = self.Frozen("windows", ["en-US", "de-DE", "ko-KR", "fr-FR"], "ko-KR")
        ok, msg = h.set_language("fr", "FR")
        self.assertFalse(ok)
        # Not just "could not switch" — which of the two faults it was.
        self.assertIn("stayed on ko-KR", msg)
        self.assertIn("read is stale", msg)

    def test_a_cycling_failure_names_what_it_saw(self):
        """The other shape: the OS DOES move, it just never reaches the
        target. That is a different fault and must not claim a stuck read."""
        class Cycling(InputHelper):
            def __init__(self):
                super().__init__("windows")
                self.seq = ["ko-KR", "en-US", "de-DE", "ko-KR", "en-US"]
                self.i = 0
            def get_languages(self):
                return ["en-US", "de-DE", "ko-KR"]
            def get_current_language(self):
                v = self.seq[min(self.i, len(self.seq) - 1)]
                self.i += 1
                return True, v
        ok, msg = Cycling().set_language("ja", "JP")
        self.assertFalse(ok)
        self.assertNotIn("stayed on", msg)

    def test_the_os_is_given_time_to_apply_the_switch(self):
        """⚠️ The Windows read used to be a PowerShell spawn, whose few
        hundred ms of latency doubled as settle time. A direct Win32 read
        returns instantly and can beat the switch it is observing."""
        from polyhost.input import input_helper
        self.assertGreater(input_helper._SWITCH_SETTLE_S, 0)
        waits = []
        h = self.Frozen("windows", ["en-US", "de-DE"], "en-US")
        with patch.object(input_helper.time, "sleep", waits.append):
            h.set_language("de", "DE")
        self.assertTrue(waits, "pressed Win+Space and re-read with no settle time")
        self.assertTrue(all(w == input_helper._SWITCH_SETTLE_S for w in waits))


class ThreeMapsTest(unittest.TestCase):
    """The maps are counterparts, not copies — only their KEY SETS line up."""

    def test_every_linux_key_exists_on_the_other_platforms(self):
        """A fold added for Linux and not mirrored goes QUIET: that language
        simply reports no compatible layout on Windows and macOS, on a machine
        that has exactly the right one installed. Nothing else notices."""
        linux = set(LangComp("linux").mapping)
        self.assertTrue(linux, "the Linux map parsed to nothing")
        for platform in ("macos", "windows"):
            with self.subTest(platform=platform):
                missing = sorted(linux - set(LangComp(platform).mapping))
                self.assertEqual(missing, [],
                                 f"{platform} has no fold for: {missing}")

    def test_the_tag_maps_carry_no_xkb_layout_codes(self):
        """`ara` and `latam` are xkb layout names, not languages. Pasted into
        a tag-vocabulary file they would match nothing and be skipped — the
        fold would go quiet rather than fail."""
        for platform in ("macos", "windows"):
            for country, tags in LangComp(platform).mapping.items():
                for tag in tags:
                    with self.subTest(platform=platform, country=country, tag=tag):
                        self.assertNotIn(tag, {"ara", "latam"})
                        self.assertRegex(tag, r"^[a-z]{2}(-[a-z]{2})?$")

    def test_the_linux_map_is_still_xkb_and_not_tags(self):
        """The reverse guard: a tag pasted into the Linux file would be handed
        to `qdbus setLayout` as a layout name and match nothing there."""
        for country, codes in LangComp("linux").mapping.items():
            for code in codes:
                with self.subTest(country=country, code=code):
                    self.assertNotIn("-", code, f"{country}={code} looks like a tag")


class PlasmaFallbackIndexTest(unittest.TestCase):
    """`LinuxPlasmaHelper.set_language` reported a compatible layout at index 0
    as missing (`if not idx`), so `so=us` failed when `us` was the first
    layout in kxkbrc."""

    def _set(self, layouts, lang, country):
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        helper = LinuxPlasmaHelper()
        helper.list = list(layouts)
        with patch("polyhost.input.linux_kde_helper.subprocess.run") as run:
            run.return_value.stdout = b"true\n"
            ok, _ = helper.set_language(lang, country)
        return ok, run

    def test_a_fallback_at_index_zero_is_selected(self):
        ok, run = self._set(["us", "de"], "so", "SO")
        self.assertTrue(ok)
        self.assertEqual(run.call_args.args[0][-1], "0")

    def test_a_fallback_at_index_one_is_still_selected(self):
        ok, run = self._set(["de", "us"], "so", "SO")
        self.assertTrue(ok)
        self.assertEqual(run.call_args.args[0][-1], "1")

    def test_no_compatible_layout_is_still_reported(self):
        ok, run = self._set(["de", "fr"], "so", "SO")
        self.assertFalse(ok)
        run.assert_not_called()


class LinuxXkbVariantTest(unittest.TestCase):
    """On Linux the layout VARIANT tells languages of one country apart: Tatar is
    ru(tt), Bashkir ru(bak), Russian plain ru. A country-only match picked
    whichever ru entry came first."""

    def _kde(self, kxkbrc, lang, country):
        from polyhost.input.linux_kde_helper import LinuxPlasmaHelper
        helper = LinuxPlasmaHelper()
        with patch("polyhost.input.linux_kde_helper.open",
                   mock_open(read_data=kxkbrc), create=True), \
             patch("polyhost.input.linux_kde_helper.subprocess.run") as run:
            run.return_value.stdout = b"true\n"
            ok, _ = helper.set_language(lang, country)
        return ok, (run.call_args.args[0][-1] if run.called else None)

    _RU = "[Layout]\nLayoutList=us,ru,ru,ru\nVariantList=,tt,,bak\n"

    def test_kde_selects_the_tatar_variant(self):
        self.assertEqual(self._kde(self._RU, "tt", "RU"), (True, "1"))

    def test_kde_selects_the_bashkir_variant(self):
        self.assertEqual(self._kde(self._RU, "ba", "RU"), (True, "3"))

    def test_kde_russian_skips_the_variants(self):
        self.assertEqual(self._kde(self._RU, "ru", "RU"), (True, "2"))

    def test_kde_a_missing_variant_falls_back_to_the_country(self):
        rc = "[Layout]\nLayoutList=us,ng\nVariantList=,\n"
        self.assertEqual(self._kde(rc, "ha", "NG"), (True, "1"))

    def test_kde_hausa_does_not_select_xkb_hausa(self):
        """xkb ng(hausa) has no ɓ or ƙ; Hausa takes the plain Nigerian layout."""
        rc = "[Layout]\nLayoutList=us,ng,ng\nVariantList=,hausa,\n"
        self.assertEqual(self._kde(rc, "ha", "NG"), (True, "2"))

    def test_kde_without_a_variant_list_still_works(self):
        rc = "[Layout]\nLayoutList=us,de\n"
        self.assertEqual(self._kde(rc, "de", "DE"), (True, "1"))

    def _gnome(self, mru_orders, lang, country):
        """`mru_orders` is the MRU list gsettings returns on each read. The list of all
        sources cannot be read, so the MRU list is all the helper has. (Without that patch
        the gsettings of the computer that runs the test answers.)
        Returns (result, the Controller mock)."""
        from polyhost.input.linux_gnome_helper import LinuxGnomeInputHelper
        helper = LinuxGnomeInputHelper()
        reads = iter(mru_orders)
        with patch.object(helper, "_read_sources", side_effect=lambda: next(reads)), \
             patch("polyhost.input.linux_gnome_helper.subprocess.run", side_effect=FileNotFoundError), \
             patch("polyhost.input.linux_gnome_helper.Controller") as controller, \
             patch("polyhost.input.linux_gnome_helper.time.sleep"):
            return helper.set_language(lang, country), controller.return_value

    def test_gnome_selects_the_third_source_in_one_popup(self):
        """Three Super+Space presses with Super released would only toggle
        between ru and us. Super stays down for both Space presses."""
        from pynput.keyboard import Key
        orders = [["ru", "us", "ru+tt"],    # sources before the switch
                  ["ru+tt", "ru", "us"]]    # current after Super is released
        result, controller = self._gnome(orders, "tt", "RU")
        self.assertEqual(result, (True, "ru+tt"))
        self.assertEqual(controller.mock_calls, [
            call.press(Key.cmd),
            call.press(Key.space), call.release(Key.space),
            call.press(Key.space), call.release(Key.space),
            call.release(Key.cmd)])

    def test_gnome_current_source_needs_no_keypress(self):
        result, controller = self._gnome([["ru+tt", "us"], ["ru+tt", "us"]], "tt", "RU")
        self.assertEqual(result, (True, "ru+tt"))
        self.assertEqual(controller.mock_calls, [])

    def test_gnome_tatar_falls_back_to_the_russian_layout(self):
        result, _ = self._gnome([["us", "ru"], ["ru", "us"]], "tt", "RU")
        self.assertEqual(result, (True, "ru"))

    def test_gnome_selects_the_country_layout_when_the_language_code_differs(self):
        """km-KH has no variant and no source named "km": GNOME's Khmer source is
        "kh". The same holds for nq-GN ("gn")."""
        for lang, country, src in (("km", "KH", "kh"), ("nq", "GN", "gn")):
            orders = [["us", src],          # the sources before the switch
                      [src, "us"]]          # current after the switch
            result, _ = self._gnome(orders, lang, country)
            self.assertEqual(result, (True, src))

    def test_gnome_prefers_the_country_layout_over_a_same_named_one(self):
        """xkb "dz" is Berber (Algeria) and "my" is Malay. With both installed,
        dz-BT must select "bt" and my-MM "mm", even when the other is current."""
        for lang, country, wrong, right in (("dz", "BT", "dz", "bt"), ("my", "MM", "my", "mm")):
            orders = [[wrong, "us", right],
                      [right, wrong, "us"]]
            result, _ = self._gnome(orders, lang, country)
            self.assertEqual(result, (True, right))

    def test_gnome_without_the_country_layout_still_fails(self):
        result, controller = self._gnome([["us", "de"], ["us", "de"]], "km", "KH")
        self.assertFalse(result[0])
        self.assertEqual(controller.mock_calls, [])

    def test_gnome_reports_a_switch_that_did_not_happen(self):
        ok, reason = self._gnome([["us", "ru+tt"], ["us", "ru+tt"]], "tt", "RU")[0]
        self.assertFalse(ok)
        self.assertIn("ru+tt", reason)

    def test_every_variant_is_in_the_pinned_xkeyboard_config_list(self):
        """tests/input/data/xkb_evdev_variants.txt is copied from
        xkeyboard-config's evdev.lst, so the check does not need the system files."""
        import os
        from polyhost.input.xkb_variants import XKB_VARIANTS
        path = os.path.join(os.path.dirname(__file__), "data", "xkb_evdev_variants.txt")
        with open(path, encoding="utf-8") as f:
            known = {tuple(line.split()) for line in f
                     if line.strip() and not line.startswith("#")}
        layouts = {layout for layout, _ in known}
        for tag, (layout, variant) in XKB_VARIANTS.items():
            if variant:
                self.assertIn((layout, variant), known, tag)
            else:   # another country's default layout, which has no variant line
                self.assertIn(layout, layouts, tag)

    def test_kde_an_empty_variant_selects_the_default_of_the_other_layout(self):
        """om-ET is Latin: `et` is the Ethiopic layout, and us(haw) is not plain us."""
        rc = "[Layout]\nLayoutList=et,us,us\nVariantList=,haw,\n"
        self.assertEqual(self._kde(rc, "om", "ET"), (True, "2"))

    def test_kde_an_empty_variant_that_is_not_installed_falls_back(self):
        rc = "[Layout]\nLayoutList=de,my\nVariantList=,\n"
        self.assertEqual(self._kde(rc, "ms", "MY"), (True, "1"))

    def test_kde_algerian_arabic_is_not_the_kabyle_default(self):
        rc = "[Layout]\nLayoutList=us,dz,dz\nVariantList=,,ar\n"
        self.assertEqual(self._kde(rc, "ar", "DZ"), (True, "2"))

    def test_kde_bangladesh_uses_the_inscript_layout_of_its_keycaps(self):
        """The default bd layout types ক on J, where the keycap shows র."""
        rc = "[Layout]\nLayoutList=bd,in\nVariantList=,ben\n"
        self.assertEqual(self._kde(rc, "bn", "BD"), (True, "1"))
        rc = "[Layout]\nLayoutList=us,bd\nVariantList=,\n"
        self.assertEqual(self._kde(rc, "bn", "BD"), (True, "1"))

    def test_kde_samoan_and_tongan_use_the_hawaiian_layout(self):
        rc = "[Layout]\nLayoutList=us,us\nVariantList=,haw\n"
        for lang, country in (("sm", "WS"), ("to", "TO"), ("hw", "US")):
            self.assertEqual(self._kde(rc, lang, country), (True, "1"))

    def test_kde_tongan_falls_back_to_us(self):
        rc = "[Layout]\nLayoutList=de,us\nVariantList=,\n"
        self.assertEqual(self._kde(rc, "to", "TO"), (True, "1"))

    def test_gnome_an_empty_variant_is_the_bare_layout_id(self):
        """The GNOME id is "us", not "us+"."""
        from polyhost.input.xkb_variants import gnome_source_id
        self.assertEqual(gnome_source_id("sw", "TZ"), "us")
        result, _ = self._gnome([["tz", "us"], ["us", "tz"]], "sw", "TZ")
        self.assertEqual(result, (True, "us"))

if __name__ == "__main__":
    unittest.main()
