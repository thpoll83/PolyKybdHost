"""services/location_service.py: the poly-geo answer, the request, and how often it runs."""
import unittest
import unittest.mock as mock

from polyhost._version import __version__
from polyhost.services import location_service as ls

REC = {"lat": 48.2, "lon": 16.4, "timezone": "Europe/Vienna", "country": "AT", "region": "9"}


class OnlineRecordTest(unittest.TestCase):

    def test_a_full_answer(self):
        self.assertEqual(ls.online_record({"lat": 48.2, "lon": 16.4, "timezone": "Europe/Vienna",
                                           "countryCode": "at", "regionCode": "9"}), REC)

    def test_coordinates_given_as_strings_are_numbers(self):
        rec = ls.online_record({"lat": "48.2", "lon": "16.4", "countryCode": "AT"})
        self.assertEqual((rec["lat"], rec["lon"]), (48.2, 16.4))

    def test_null_fields_are_unknown(self):
        rec = ls.online_record({"lat": None, "lon": None, "timezone": None,
                                "countryCode": "TR", "regionCode": None})
        self.assertEqual(rec, {"lat": None, "lon": None, "timezone": None, "country": "TR", "region": None})
        rec = ls.online_record({"lat": 1, "lon": 2, "timezone": None, "countryCode": None, "regionCode": None})
        self.assertEqual((rec["lat"], rec["country"], rec["region"]), (1.0, None, None))

    def test_all_null_is_no_record(self):
        self.assertIsNone(ls.online_record({"lat": None, "lon": None, "timezone": None,
                                            "countryCode": None, "regionCode": None}))
        self.assertIsNone(ls.online_record({}))


class RequestTest(unittest.TestCase):

    def test_the_lookup_uses_https_and_a_user_agent(self):
        # Cloudflare answers Python's default User-Agent on workers.dev with 403 (error 1010).
        fake = mock.Mock()
        fake.json.return_value = {"lat": 48.2, "lon": 16.4, "timezone": "Europe/Vienna",
                                  "countryCode": "AT", "regionCode": "9"}
        with mock.patch("requests.get", return_value=fake) as get:
            self.assertEqual(ls.LocationService._lookup(), REC)
        url = get.call_args.args[0]
        self.assertTrue(url.startswith("https://"), url)
        self.assertEqual(url, ls.IP_LOOKUP_URL)
        self.assertEqual(get.call_args.kwargs["headers"]["User-Agent"], f"polykybd-host/{__version__}")
        self.assertIn("timeout", get.call_args.kwargs)


class RefreshTest(unittest.TestCase):

    def setUp(self):
        self.now = [1000.0]
        self.calls = []
        self.loc = ls.LocationService(True, on_resolved=lambda: self.calls.append(1),
                                      clock=lambda: self.now[0])

    def test_a_success_is_reused_for_a_day(self):
        with mock.patch.object(ls.LocationService, "_lookup", return_value=REC) as lookup:
            self.assertEqual(self.loc.online(), REC)
            self.now[0] += ls.ONLINE_REFRESH_S - 1
            self.loc.online()
            self.assertEqual(lookup.call_count, 1)
            self.now[0] += 1
            self.loc.online()
            self.assertEqual(lookup.call_count, 2)
        self.assertEqual(self.calls, [1])

    def test_after_a_failure_the_lookup_waits_an_hour(self):
        with mock.patch.object(ls.LocationService, "_lookup", return_value=None) as lookup:
            self.assertIsNone(self.loc.online())
            self.now[0] += ls.ONLINE_RETRY_S - 1
            self.assertIsNone(self.loc.online())
            self.assertEqual(lookup.call_count, 1)
            self.now[0] += 1
            lookup.return_value = REC
            self.assertEqual(self.loc.online(), REC)
            self.assertEqual(lookup.call_count, 2)
        self.assertEqual(self.calls, [1])

    def test_a_failed_refresh_keeps_the_last_record(self):
        with mock.patch.object(ls.LocationService, "_lookup", side_effect=[REC, None, REC]) as lookup:
            self.loc.online()
            self.now[0] += ls.ONLINE_REFRESH_S
            self.assertEqual(self.loc.online(), REC)       # refresh failed, old record kept
            self.now[0] += ls.ONLINE_RETRY_S - 1
            self.loc.online()
            self.assertEqual(lookup.call_count, 2)
            self.now[0] += 1
            self.loc.online()
            self.assertEqual(lookup.call_count, 3)
        self.assertEqual(self.calls, [1])

    def test_a_refresh_with_another_place_calls_the_listener_again(self):
        moved = dict(REC, country="TR", region="34")
        with mock.patch.object(ls.LocationService, "_lookup", side_effect=[REC, moved]):
            self.loc.online()
            self.now[0] += ls.ONLINE_REFRESH_S
            self.assertEqual(self.loc.online(), moved)
        self.assertEqual(self.calls, [1, 1])

    def test_daylight_takes_the_refreshed_coordinates(self):
        from polyhost.services.sunlight_helper import Sunlight
        moved = dict(REC, lat=REC["lat"] + 5.0, lon=REC["lon"] + 5.0)
        with mock.patch.object(ls.LocationService, "_lookup", side_effect=[REC, moved]):
            sun = Sunlight(self.loc, False)
            sun.init_location()
            self.assertEqual((sun.latitude, sun.longitude), (REC["lat"], REC["lon"]))
            self.now[0] += ls.ONLINE_REFRESH_S
            sun.init_location()
            self.assertEqual((sun.latitude, sun.longitude), (moved["lat"], moved["lon"]))

    def test_nothing_runs_while_not_allowed(self):
        loc = ls.LocationService(False, clock=lambda: self.now[0])
        with mock.patch.object(ls.LocationService, "_lookup") as lookup:
            self.assertIsNone(loc.online())
        lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
