"""Polish (Programmers) and Polish (214) on the default Windows switch path.

Both layouts are the culture pl-PL, so cycling with Win+Space until the culture
matches can stop on the wrong one. For the codes in _LAYOUT_VARIANTS the helper
also compares the foreground window's KLID. The Win32 calls are faked here; the
real behaviour is checked with scripts/win_layout_probe.py on Windows.
"""
import locale
import os
import sys
import unittest
from unittest.mock import patch

if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
    raise unittest.SkipTest("win_helper import needs pynput/X on Linux (no DISPLAY)")

from polyhost.input import win_helper  # noqa: E402

# Polish (214) is KLID 00010415; its registry "Layout Id" is a small number that
# shows up in the HKL's high word as 0xF00n.
IDS = {0x0003: "00010415"}
PROGRAMMERS = 0x04150415
POLISH_214 = 0xF0030415
US = 0x04090409


class KlidFromHklTest(unittest.TestCase):

    def test_a_default_layout_is_its_langid(self):
        self.assertEqual(win_helper.klid_from_hkl(PROGRAMMERS, IDS), "00000415")
        self.assertEqual(win_helper.klid_from_hkl(US, IDS), "00000409")

    def test_a_variant_layout_is_looked_up_by_its_layout_id(self):
        self.assertEqual(win_helper.klid_from_hkl(POLISH_214, IDS), "00010415")

    def test_a_sign_extended_64_bit_handle_reads_the_same(self):
        """Real output on Windows 11 (2026-12-21): German Extended (E1) came back as
        HKL 0xfffffffff0d00407, sign-extended to 64 bits, Layout Id 0x0d0."""
        ids = {0x0D0: "00020407"}
        self.assertEqual(win_helper.klid_from_hkl(0xFFFFFFFFF0D00407, ids), "00020407")
        # A keyboard of another language: English (UK) with the US keyboard.
        self.assertEqual(win_helper.klid_from_hkl(0x04090809, ids), "00000409")

    def test_an_unknown_layout_id_is_none(self):
        self.assertIsNone(win_helper.klid_from_hkl(0xF0070415, IDS))


class LayoutVariantSwitchTest(unittest.TestCase):
    """Win+Space is faked as a step through `order`."""

    def _run(self, code, order, start=0, languages=None):
        helper = win_helper.WindowsInputHelper()
        helper.list = languages
        state = {"i": start, "presses": 0}

        def press(*_a, **_k):
            state["presses"] += 1
            state["i"] = (state["i"] + 1) % len(order)

        class Controller:
            def press(self, key):
                if key == "space":
                    press()

            def release(self, key):
                pass

        with patch.object(win_helper, "read_layout_ids", return_value=IDS), \
             patch.object(helper, "installed_hkls", return_value=list(order)), \
             patch.object(helper, "foreground_hkl", side_effect=lambda: order[state["i"]]), \
             patch.object(helper, "get_current_language", side_effect=lambda: (True, (
                 locale.windows_locale[order[state["i"]] & 0xFFFF].replace("_", "-")
                 if languages else "pl-PL"))), \
             patch("polyhost.input.input_helper.Controller", Controller), \
             patch("polyhost.input.input_helper.Key") as key, \
             patch("polyhost.input.input_helper.time.sleep"):
            key.cmd, key.space = "cmd", "space"
            ok, _ = helper.set_language(*code.split("-"))
        return ok, order[state["i"]], state["presses"]

    def test_pz_PL_does_not_stop_on_programmers(self):
        ok, now, presses = self._run("pz-PL", [PROGRAMMERS, POLISH_214, US])
        self.assertTrue(ok)
        self.assertEqual(now, POLISH_214)
        self.assertEqual(presses, 1)

    def test_pl_PL_does_not_stop_on_214(self):
        ok, now, _ = self._run("pl-PL", [POLISH_214, US, PROGRAMMERS])
        self.assertTrue(ok)
        self.assertEqual(now, PROGRAMMERS)

    def test_the_second_layouts_of_set_5(self):
        """Serbian (Latin) keeps the layout id 0x081a without a registry entry; Turkish F
        is a variant like Polish (214). Each stops on its own layout."""
        serbian, latin = 0x0C1A281A, 0x081A241A
        q, f = 0x041F041F, 0xF014041F
        ids = {0x0014: "0001041f"}
        for code, want, order in (("rl-RS", latin, [serbian, latin, US]),
                                  ("sr-RS", serbian, [latin, serbian, US]),
                                  ("tf-TR", f, [q, f, US]), ("tr-TR", q, [f, q, US])):
            with patch.dict(IDS, ids):
                ok, now, _ = self._run(code, order)
            self.assertTrue(ok, code)
            self.assertEqual(now, want, code)

    def test_si_LK_stops_on_wij_9(self):
        """The si-LK keycaps show Sinhala - Wij 9, not the default Sinhala layout."""
        sinhala, wij_9 = 0x045B045B, 0xF045045B
        with patch.dict(IDS, {0x0045: "0001045b"}):
            ok, now, _ = self._run("si-LK", [US, sinhala, wij_9])
            self.assertTrue(ok)
            self.assertEqual(now, wij_9)

    def test_inuktitut_in_latin_letters_is_naqittaut(self):
        """Also when Naqittaut was turned on under the user's first language."""
        latin, naqittaut, under_english = 0x085D085D, 0xF0A7045D, 0xF0A70409
        with patch.dict(IDS, {0x00A7: "0001045d"}):
            for want in (naqittaut, under_english):
                ok, now, _ = self._run("il-CA", [US, latin, want], languages=["en-US", "iu-Cans-CA"])
                self.assertTrue(ok)
                self.assertEqual(now, want)

    def test_the_layout_of_the_keycaps_among_several_of_one_language(self):
        """Dutch (0413) is installed too, but the keycaps show United States-International."""
        dutch, international = 0x04130413, 0xF0010413
        with patch.dict(IDS, {0x0001: "00020409"}):
            for order in ([dutch, international, US], [US, 0xFFFFFFFFF0010413, dutch]):
                ok, now, _ = self._run("nl-NL", order)
                self.assertTrue(ok)
                self.assertEqual(now & 0xFFFFFFFF, international)
            helper = win_helper.WindowsInputHelper()
            for order in ([dutch, US], [international, US]):       # one Dutch layout: by culture
                with patch.object(win_helper, "read_layout_ids", return_value=IDS), \
                     patch.object(helper, "installed_hkls", return_value=order):
                    self.assertIsNone(helper._set_reference_layout("nl-NL"))

    def test_the_layout_of_the_keycaps_under_another_language(self):
        """Windows installs Danish for Faroese, which has no ð. The user turned Faeroese on:
        it is added to their first language, and the culture fo-FO still has only Danish."""
        danish, faeroese = 0x04060438, 0x04380409
        ok, now, _ = self._run("fo-FO", [US, faeroese, danish], languages=["en-US", "fo-FO"])
        self.assertTrue(ok)
        self.assertEqual(now, faeroese)
        ok, now, _ = self._run("fo-FO", [US, danish], languages=["en-US", "fo-FO"])   # not turned on
        self.assertTrue(ok)
        self.assertEqual(now, danish)

    def test_every_variant_culture_is_a_plain_language_and_country(self):
        """The fallback calls set_language(*culture.split("-"))."""
        for code, (culture, klid) in win_helper._LAYOUT_VARIANTS.items():
            self.assertEqual(culture.count("-"), 1, code)
            self.assertEqual(len(klid), 8, code)

    def test_a_debug_menu_country_with_a_dash_still_finds_the_variant(self):
        helper = win_helper.WindowsInputHelper()
        with patch.object(helper, "_set_layout_variant", return_value=(True, "x")) as v:
            helper.set_language("pz", "-PL")
        v.assert_called_once_with("pz-PL", "pl-PL", "00010415")

    def test_a_press_that_did_not_land_still_reaches_the_target(self):
        """Only the two Polish layouts, start on Programmers: the first Win+Space
        does nothing, the second reaches Polish (214)."""
        helper = win_helper.WindowsInputHelper()
        order = [PROGRAMMERS, POLISH_214]
        state = {"i": 0, "presses": 0}

        class Controller:
            def press(self, key):
                if key == "space":
                    state["presses"] += 1
                    if state["presses"] > 1:
                        state["i"] = (state["i"] + 1) % len(order)

            def release(self, key):
                pass

        with patch.object(win_helper, "read_layout_ids", return_value=IDS), \
             patch.object(helper, "installed_hkls", return_value=list(order)), \
             patch.object(helper, "foreground_hkl", side_effect=lambda: order[state["i"]]), \
             patch.object(helper, "get_current_language", return_value=(True, "pl-PL")), \
             patch("polyhost.input.input_helper.Controller", Controller), \
             patch("polyhost.input.input_helper.Key") as key, \
             patch("polyhost.input.input_helper.time.sleep"):
            key.cmd, key.space = "cmd", "space"
            ok, _ = helper.set_language("pz", "PL")
        self.assertTrue(ok)
        self.assertEqual(order[state["i"]], POLISH_214)

    def test_already_on_the_layout_presses_nothing(self):
        ok, now, presses = self._run("pz-PL", [US, POLISH_214], start=1)
        self.assertTrue(ok)
        self.assertEqual(presses, 0)

    def test_a_missing_variant_falls_back_to_the_culture(self):
        helper = win_helper.WindowsInputHelper()
        with patch.object(win_helper, "read_layout_ids", return_value=IDS), \
             patch.object(helper, "installed_hkls", return_value=[PROGRAMMERS, US]), \
             patch.object(win_helper.InputHelper, "set_language",
                          return_value=(True, "pl-PL")) as by_culture:
            self.assertEqual(helper.set_language("pz", "PL"), (True, "pl-PL"))
        by_culture.assert_called_once_with("pl", "PL")


if __name__ == "__main__":
    unittest.main()
