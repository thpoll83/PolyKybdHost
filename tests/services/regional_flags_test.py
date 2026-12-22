"""services/regional_flags.py: the mask rule, the location sources and the tray choice."""
import json
import pathlib
import tempfile
import unittest
import unittest.mock as mock

from polyhost.services import location_service as ls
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

    def test_unknown_location_shows_no_regional_flag(self):
        self.assertEqual(rf.compute_mask(self.flags, [None, None, None]), 0)
        self.assertEqual(rf.compute_mask(self.flags, [set(), None]), 0)

    def test_a_known_location_shows_every_unblocked_flag(self):
        mask = rf.compute_mask(self.flags, [{"DE"}, None, None])
        for f in self.flags:
            self.assertTrue(mask >> f.bit & 1, f.id)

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
    """services/location_service.py: the sources both features share."""

    def test_locale_tags(self):
        self.assertEqual(ls._region_of_locale("de_AT.UTF-8"), "AT")
        self.assertEqual(ls._region_of_locale("en-GB"), "GB")
        self.assertIsNone(ls._region_of_locale("C"))
        self.assertIsNone(ls._region_of_locale("C.UTF-8"))
        self.assertIsNone(ls._region_of_locale(""))

    def test_linux_region_from_the_environment(self):
        with mock.patch.object(ls.sys, "platform", "linux"), \
                mock.patch.dict(ls.os.environ, {"LC_ALL": "", "LC_MESSAGES": "", "LANG": "tr_TR.UTF-8"}):
            self.assertEqual(ls.os_region(), {"TR"})
        with mock.patch.object(ls.sys, "platform", "linux"), \
                mock.patch.dict(ls.os.environ, {"LC_ALL": "C", "LC_MESSAGES": "", "LANG": ""}):
            self.assertIsNone(ls.os_region())

    def test_time_zone_to_country_and_crimea(self):
        with tempfile.NamedTemporaryFile("w", suffix=".tab", delete=False) as f:
            f.write("# comment\nUA\t+4457+03406\tEurope/Simferopol\tCrimea\n"
                    "TR\t+4101+02858\tEurope/Istanbul\n")
        self.assertEqual(ls.time_zone_places("Europe/Simferopol", f.name), {"UA", "UA-43"})
        self.assertEqual(ls.time_zone_places("Europe/Istanbul", f.name), {"TR"})
        self.assertIsNone(ls.time_zone_places("Mars/Base", f.name))
        pathlib.Path(f.name).unlink()

    def test_online_records(self):
        self.assertEqual(ls.online_record({"lat": 1, "lon": 2, "countryCode": "ua",
                                           "regionCode": "43", "timezone": "Europe/Kyiv"}),
                         {"lat": 1.0, "lon": 2.0, "timezone": "Europe/Kyiv", "country": "UA", "region": "43"})
        # the ip-api.com shape still reads
        self.assertEqual(ls.online_record({"status": "success", "lat": 1, "lon": 2, "countryCode": "ua",
                                           "region": "43", "timezone": "Europe/Kyiv"}),
                         {"lat": 1.0, "lon": 2.0, "timezone": "Europe/Kyiv", "country": "UA", "region": "43"})
        self.assertIsNone(ls.online_record({"status": "fail"}))
        self.assertIsNone(ls.online_record(None))

    def test_a_country_without_coordinates_still_counts(self):
        rec = ls.online_record({"status": "success", "countryCode": "TR"})
        self.assertEqual((rec["country"], rec["lat"]), ("TR", None))
        from polyhost.services.sunlight_helper import Sunlight
        loc = ls.LocationService(True)
        with mock.patch.object(ls.LocationService, "_lookup", return_value=rec):
            sun = Sunlight(loc, False)
            sun.init_location()
            self.assertFalse(sun.location_known)
            self.assertEqual(loc.places()[2], {"TR"})

    def test_malformed_replies_are_unknown(self):
        for bad in ([1], "x", {"status": "success", "lat": 1, "lon": 2, "countryCode": 7},
                    {"status": "success", "lat": "a", "lon": 2}):
            rec = ls.online_record(bad)
            self.assertTrue(rec is None or rec["country"] is None, bad)
        fake = mock.Mock()
        fake.json.return_value = [1]
        with mock.patch("requests.get", return_value=fake):
            self.assertIsNone(ls.LocationService._lookup())

    def test_the_first_success_notifies_once(self):
        calls, now = [], [0.0]
        loc = ls.LocationService(True, on_resolved=lambda: calls.append(1), clock=lambda: now[0])
        rec = {"lat": 0.0, "lon": 0.0, "country": "TR", "region": None}
        with mock.patch.object(ls.LocationService, "_lookup", side_effect=[None, rec, rec]):
            loc.online()
            self.assertEqual(calls, [])
            now[0] = ls.ONLINE_RETRY_S
            loc.online()
            loc.online()
            now[0] += ls.ONLINE_REFRESH_S       # the daily refresh is not a first success
            loc.online()
        self.assertEqual(calls, [1])

    def test_places_from_the_online_record(self):
        loc = ls.LocationService(True)
        with mock.patch.object(ls, "os_region", return_value=None), \
                mock.patch.object(ls, "time_zone_places", return_value=None), \
                mock.patch.object(ls.LocationService, "_lookup",
                                  return_value={"lat": 0.0, "lon": 0.0, "timezone": None,
                                                "country": "UA", "region": "43"}):
            self.assertEqual(loc.places(), [None, None, {"UA", "UA-43"}])

    def test_local_sources_are_read_on_every_call(self):
        loc = ls.LocationService(False)
        with mock.patch.object(ls, "os_region", side_effect=[{"DE"}, {"TR"}]), \
                mock.patch.object(ls, "time_zone_places", return_value=None):
            self.assertEqual(loc.places()[0], {"DE"})
            self.assertEqual(loc.places()[0], {"TR"})

    def test_the_lookup_runs_once_only_when_allowed_and_again_after_a_failure(self):
        loc = ls.LocationService(False)
        with mock.patch.object(ls.LocationService, "_lookup") as lookup:
            self.assertIsNone(loc.online())
            lookup.assert_not_called()
            loc.allow_online(True)
            lookup.return_value = None
            self.assertIsNone(loc.online())
            loc._failed_at = None             # the hourly wait is tested in location_service_test
            lookup.return_value = {"lat": 1.0, "lon": 2.0, "country": "FR", "region": None}
            self.assertEqual(loc.online()["country"], "FR")
            loc.online()
            self.assertEqual(lookup.call_count, 2)
            loc.allow_online(False)
            self.assertIsNone(loc.online())


class SunlightSharesTheServiceTest(unittest.TestCase):

    def test_sunlight_takes_its_coordinates_from_the_service(self):
        from polyhost.services.sunlight_helper import Sunlight
        loc = ls.LocationService(True)
        with mock.patch.object(ls.LocationService, "_lookup",
                               return_value={"lat": 48.2, "lon": 16.4, "country": "AT", "region": "9"}) as lookup:
            sun = Sunlight(loc, False)
            sun.init_location()
            self.assertEqual((sun.latitude, sun.longitude), (48.2, 16.4))
            loc.places()                      # the flags ask the same service
            self.assertEqual(lookup.call_count, 1)


class TrayTest(unittest.TestCase):

    def test_the_tray_shows_defaults_never_regional_flags(self):
        self.assertEqual(rf.tray_flag("frNC"), ("country", "FR"))
        self.assertEqual(rf.tray_flag("zgMA"), ("country", "MA"))
        self.assertIsNone(rf.tray_flag("caES"))
        self.assertIsNone(rf.tray_flag("deDE"))


class CoreApplyTest(unittest.TestCase):
    """PolyCore._apply_regional_flags: nothing is sent after a cancel or in safe mode."""

    def _core(self, safe=False):
        import threading
        import types
        from polyhost.core.poly_core import PolyCore
        keeb = mock.Mock()
        keeb.set_regional_mask.return_value = (True, 0x3)
        core = types.SimpleNamespace(keeb=keeb, safe_mode=safe, log=mock.Mock(),
                                     regional_mask_wanted=lambda: 0x3, emit=mock.Mock(),
                                     regional_mask_sent=0)
        core._send_regional_mask = lambda m: PolyCore._send_regional_mask(core, m)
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

    def test_the_confirmed_mask_is_kept_and_announced_once(self):
        # The tray shows a regional flag only while its bit is in this mask.
        core, keeb, cancel, apply = self._core()
        apply(core, cancel)
        self.assertEqual(core.regional_mask_sent, 0x3)
        core.emit.assert_called_once_with("regional_mask", {"mask": 0x3})
        apply(core, cancel)
        core.emit.assert_called_once()

    def test_a_mask_set_by_hand_is_kept_too(self):
        # polyctl regional-flags set MASK: the tray follows the keyboard.
        import types
        from polyhost.core.poly_core import PolyCore
        keeb = mock.Mock()
        keeb.set_regional_mask.return_value = (True, 0x5)
        core = types.SimpleNamespace(keeb=keeb, safe_mode=False, emit=mock.Mock(),
                                     regional_mask_sent=0)
        core._send_regional_mask = lambda m: PolyCore._send_regional_mask(core, m)
        core._device_call = lambda name, fn: fn(None)
        self.assertEqual(PolyCore.set_regional_mask(core, "0x5"), (True, 0x5))
        self.assertEqual(core.regional_mask_sent, 0x5)
        core.emit.assert_called_once_with("regional_mask", {"mask": 0x5})

    def test_a_keyboard_without_regional_flags_clears_the_kept_mask(self):
        # Another or older keyboard: the tray must not keep the last keyboard's mask.
        import types
        from polyhost.core.poly_core import PolyCore
        core = types.SimpleNamespace(keeb=types.SimpleNamespace(protocol_version=48),
                                     safe_mode=False, emit=mock.Mock(), regional_mask_sent=0x3)
        self.assertEqual(PolyCore.refresh_regional_flags(core), (True, "not supported"))
        self.assertEqual(core.regional_mask_sent, 0)
        core.emit.assert_called_once_with("regional_mask", {"mask": 0})

    def test_safe_mode_clears_the_kept_mask(self):
        import types
        from polyhost.core.poly_core import PolyCore
        core = types.SimpleNamespace(keeb=types.SimpleNamespace(protocol_version=50),
                                     safe_mode=True, emit=mock.Mock(), regional_mask_sent=0x3)
        self.assertFalse(PolyCore.refresh_regional_flags(core)[0])
        self.assertEqual(core.regional_mask_sent, 0)
        core.emit.assert_called_once_with("regional_mask", {"mask": 0})

    def test_a_refused_mask_is_not_kept(self):
        core, keeb, cancel, apply = self._core()
        keeb.set_regional_mask.return_value = (False, "refused")
        apply(core, cancel)
        self.assertEqual(core.regional_mask_sent, 0)
        core.emit.assert_not_called()


@unittest.skipUnless(QMK_YAML.is_file(), "needs the ../qmk_firmware checkout")
class MirrorTest(unittest.TestCase):

    def test_the_record_matches_the_firmware_yaml(self):
        import yaml
        src = yaml.safe_load(QMK_YAML.read_text(encoding="utf-8"))
        rec = json.loads(FLAGS_JSON.read_text(encoding="utf-8"))["regional"]
        self.assertEqual([(f["id"], f["bit"], list(f["langs"]), list(f.get("block") or []))
                          for f in src["flags"]],
                         [(f["id"], f["bit"], f["langs"], f["block"]) for f in rec["flags"]])

    def test_the_flag_designs_are_the_firmwares(self):
        # services/regional_flag_designs.py is a byte-identical copy.
        fw = QMK_YAML.parents[1] / "fonts" / "regional_flags.py"
        host = pathlib.Path(__file__).resolve().parents[2] / "polyhost" / "services" / "regional_flag_designs.py"
        self.assertEqual(fw.read_bytes(), host.read_bytes())


if __name__ == "__main__":
    unittest.main()
