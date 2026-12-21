"""services/regional_flags.py: the mask rule, the location sources and the tray choice."""
import json
import pathlib
import tempfile
import unittest
import unittest.mock as mock

from polyhost.services import regional_flags as rf

FLAGS_JSON = pathlib.Path(rf.__file__).resolve().parent.parent / "res" / "fontpack" / "lang_flags.json"
QMK_YAML = (pathlib.Path(__file__).resolve().parents[3] / "qmk_firmware" / "keyboards" / "polykybd"
            / "lang" / "regional_flags.yaml")


def _bit(fid):
    return 1 << next(f.bit for f in rf.flags() if f.id == fid)


class MaskTest(unittest.TestCase):

    def setUp(self):
        self.flags = rf.flags()

    def test_the_shipped_record_has_the_flags(self):
        ids = {f.id for f in self.flags}
        self.assertIn("senyera", ids)
        self.assertIn("kurdistan", ids)
        self.assertEqual(len({f.bit for f in self.flags}), len(self.flags))

    def test_unknown_location_shows_only_flags_without_a_block_list(self):
        mask = rf.compute_mask(self.flags, [None, None, None])
        for f in self.flags:
            self.assertEqual(bool(mask >> f.bit & 1), not f.block, f.id)

    def test_off_shows_national_flags_only(self):
        self.assertEqual(rf.compute_mask(self.flags, [{"DE"}], enabled=False), 0)

    def test_a_blocked_country_in_any_source_hides_the_flag(self):
        for sources in ([{"DE"}, {"TR"}, None], [{"TR"}, None, None], [None, None, {"IR"}],
                        [{"SY"}, {"SY"}, None]):
            mask = rf.compute_mask(self.flags, sources)
            self.assertFalse(mask & _bit("kurdistan"), sources)
        self.assertTrue(rf.compute_mask(self.flags, [{"DE"}, {"DE"}, None]) & _bit("kurdistan"))

    def test_crimea_by_subdivision_hides_the_crimean_tatar_flag(self):
        self.assertFalse(rf.compute_mask(self.flags, [{"UA"}, {"UA", "UA-43"}, None])
                         & _bit("crimean-tatar"))
        self.assertTrue(rf.compute_mask(self.flags, [{"UA"}, {"UA"}, None]) & _bit("crimean-tatar"))
        self.assertFalse(rf.compute_mask(self.flags, [{"RU"}]) & _bit("crimean-tatar"))

    def test_taiwan_is_hidden_in_china_hong_kong_and_macao(self):
        for cc in ("CN", "HK", "MO"):
            self.assertFalse(rf.compute_mask(self.flags, [{cc}]) & _bit("taiwan"), cc)
        self.assertTrue(rf.compute_mask(self.flags, [{"TW"}]) & _bit("taiwan"))

    def test_a_subdivision_is_also_its_country(self):
        self.assertTrue(rf.is_blocked({"TR-34"}, frozenset({"TR"})))
        self.assertFalse(rf.is_blocked({"UA-46"}, frozenset({"UA-43"})))


class SourcesTest(unittest.TestCase):

    def test_locale_tags(self):
        self.assertEqual(rf._region_of_locale("de_AT.UTF-8"), "AT")
        self.assertEqual(rf._region_of_locale("en-GB"), "GB")
        self.assertIsNone(rf._region_of_locale("C"))
        self.assertIsNone(rf._region_of_locale("C.UTF-8"))
        self.assertIsNone(rf._region_of_locale(""))

    def test_linux_region_from_the_environment(self):
        with mock.patch.object(rf.sys, "platform", "linux"), \
                mock.patch.dict(rf.os.environ, {"LC_ALL": "", "LC_MESSAGES": "", "LANG": "tr_TR.UTF-8"}):
            self.assertEqual(rf.os_region(), {"TR"})
        with mock.patch.object(rf.sys, "platform", "linux"), \
                mock.patch.dict(rf.os.environ, {"LC_ALL": "C", "LC_MESSAGES": "", "LANG": ""}):
            self.assertIsNone(rf.os_region())

    def test_time_zone_to_country_and_crimea(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tab", delete=False) as f:
            f.write("# comment\nUA\t+4457+03406\tEurope/Simferopol\tCrimea\n"
                    "TR\t+4101+02858\tEurope/Istanbul\n")
        self.assertEqual(rf.time_zone_places("Europe/Simferopol", f.name), {"UA", "UA-43"})
        self.assertEqual(rf.time_zone_places("Europe/Istanbul", f.name), {"TR"})
        self.assertIsNone(rf.time_zone_places("Mars/Base", f.name))
        pathlib.Path(f.name).unlink()

    def test_ip_answers(self):
        self.assertEqual(rf.ip_places({"status": "success", "countryCode": "UA", "region": "43"}),
                         {"UA", "UA-43"})
        self.assertEqual(rf.ip_places({"status": "success", "countryCode": "de", "region": ""}), {"DE"})
        self.assertIsNone(rf.ip_places({"status": "fail"}))
        self.assertIsNone(rf.ip_places(None))

    def test_local_sources_are_read_on_every_call(self):
        loc = rf.RegionalLocation()
        with mock.patch.object(rf, "os_region", side_effect=[{"DE"}, {"TR"}]), \
                mock.patch.object(rf, "time_zone_places", return_value=None):
            self.assertEqual(loc.sources(False)[0], {"DE"})
            self.assertEqual(loc.sources(False)[0], {"TR"})

    def test_no_ip_lookup_without_consent(self):
        loc = rf.RegionalLocation()
        with mock.patch.object(rf, "os_region", return_value=None), \
                mock.patch.object(rf, "time_zone_places", return_value=None), \
                mock.patch.object(rf.RegionalLocation, "_lookup") as lookup:
            self.assertEqual(loc.sources(False), [None, None, None])
            lookup.assert_not_called()
            lookup.return_value = {"FR"}
            self.assertEqual(loc.sources(True), [None, None, {"FR"}])
            loc.sources(True)
            lookup.assert_called_once()


class TrayTest(unittest.TestCase):

    def test_unblocked_regional_flag_and_defaults(self):
        self.assertEqual(rf.tray_flag("caES"), ("icon", "regional-senyera"))
        self.assertEqual(rf.tray_flag("frNC"), ("country", "NC"))
        self.assertIsNone(rf.tray_flag("caES", enabled=False))
        self.assertEqual(rf.tray_flag("frNC", enabled=False), ("country", "FR"))
        # A flag with a block list never shows in the tray, which knows no location.
        self.assertEqual(rf.tray_flag("zgMA"), ("country", "MA"))
        self.assertIsNone(rf.tray_flag("kuTR"))
        self.assertIsNone(rf.tray_flag("deDE"))

    def test_every_drawn_regional_flag_has_an_icon(self):
        res = FLAGS_JSON.parent.parent / "flags"
        for f in rf.flags():
            pick = rf.tray_flag(f.langs[0].replace("-", ""))
            if f.block or pick is None or pick[0] != "icon":
                continue
            self.assertTrue((res / f"{pick[1]}.png").is_file(), pick[1])


class CoreApplyTest(unittest.TestCase):
    """PolyCore._apply_regional_flags: nothing is sent after a cancel or in safe mode."""

    def _core(self, safe=False):
        import threading
        import types
        from polyhost.core.poly_core import PolyCore
        keeb = mock.Mock()
        keeb.set_regional_mask.return_value = (True, 0)
        core = types.SimpleNamespace(keeb=keeb, safe_mode=safe, log=mock.Mock(),
                                     regional_mask_wanted=lambda: 0x3)
        return core, keeb, threading.Event(), PolyCore._apply_regional_flags

    def test_sends_the_mask(self):
        core, keeb, cancel, apply = self._core()
        self.assertTrue(apply(core, cancel)[0])
        keeb.set_regional_mask.assert_called_once_with(0x3)

    def test_a_cancel_or_safe_mode_sends_nothing(self):
        core, keeb, cancel, apply = self._core()
        cancel.set()
        self.assertFalse(apply(core, cancel)[0])
        core, keeb, cancel, apply = self._core(safe=True)
        self.assertFalse(apply(core, cancel)[0])
        keeb.set_regional_mask.assert_not_called()


@unittest.skipUnless(QMK_YAML.is_file(), "needs the ../qmk_firmware checkout")
class MirrorTest(unittest.TestCase):

    def test_the_record_matches_the_firmware_yaml(self):
        import yaml
        src = yaml.safe_load(QMK_YAML.read_text(encoding="utf-8"))
        rec = json.loads(FLAGS_JSON.read_text(encoding="utf-8"))["regional"]
        self.assertEqual([(f["id"], f["bit"], list(f["langs"]), list(f.get("block") or []))
                          for f in src["flags"]],
                         [(f["id"], f["bit"], f["langs"], f["block"]) for f in rec["flags"]])


if __name__ == "__main__":
    unittest.main()
