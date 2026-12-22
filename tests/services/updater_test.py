import contextlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from packaging.version import Version

from polyhost.services import build_info, updater


def _release_json(tag="v0.8.0", tarball_url="https://example.com/tarball/0.8.0"):
    return {
        "tag_name": tag,
        "tarball_url": tarball_url,
        "html_url": "https://example.com/release",
    }


def _make_response(status_code, payload=None, headers=None):
    resp = mock.Mock()
    resp.status_code = status_code
    resp.json.return_value = payload or {}
    # A real dict so the ETag-cache write (json.dumps) doesn't choke on a Mock.
    resp.headers = headers or {}
    resp.raise_for_status.return_value = None
    return resp


class TestCheckLatest(unittest.TestCase):

    def setUp(self):
        # Isolate from the on-disk ETag cache; 304 tests override
        # ``self.mock_load.return_value``.
        load_p = mock.patch.object(updater, "_load_etag_cache", return_value={})
        save_p = mock.patch.object(updater, "_save_etag_cache")
        self.mock_load = load_p.start()
        save_p.start()
        self.addCleanup(load_p.stop)
        self.addCleanup(save_p.stop)

    def test_returns_release_when_newer(self):
        with mock.patch.object(updater, "__version__", "0.7.2"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("v0.8.0"))):
            release = updater.check_latest()
        self.assertIsNotNone(release)
        self.assertEqual(release.version, "0.8.0")
        self.assertEqual(release.tarball_url, "https://example.com/tarball/0.8.0")

    def test_returns_none_when_equal(self):
        with mock.patch.object(updater, "__version__", "0.8.0"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("v0.8.0"))):
            self.assertIsNone(updater.check_latest())

    def test_returns_none_when_older(self):
        with mock.patch.object(updater, "__version__", "0.9.0"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("v0.8.0"))):
            self.assertIsNone(updater.check_latest())

    def test_strips_v_prefix(self):
        with mock.patch.object(updater, "__version__", "0.0.1"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("v1.2.3"))):
            release = updater.check_latest()
        self.assertEqual(release.version, "1.2.3")

    def test_handles_missing_v_prefix(self):
        with mock.patch.object(updater, "__version__", "0.0.1"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("1.2.3"))):
            release = updater.check_latest()
        self.assertEqual(release.version, "1.2.3")

    def test_raises_on_network_error(self):
        # Network/API failures raise UpdateCheckError so callers can tell them
        # apart from "no newer version" (None).
        with mock.patch.object(updater.requests, "get",
                               side_effect=requests.ConnectionError("nope")):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_latest()

    def test_raises_on_rate_limit(self):
        # 403 now tries the github.com web fallback first; only when that's also
        # unreachable does the rate-limit error surface.
        with mock.patch.object(updater.requests, "get",
                               return_value=_make_response(403)), \
             mock.patch.object(updater.requests, "head",
                               side_effect=requests.RequestException("offline")):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_latest()

    def test_raises_on_invalid_version_tag(self):
        with mock.patch.object(updater, "__version__", "0.0.1"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("not-a-version"))):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_latest()

    def test_raises_on_malformed_json(self):
        resp = _make_response(200)
        resp.json.side_effect = ValueError("bad json")
        with mock.patch.object(updater.requests, "get", return_value=resp):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_latest()

    def test_returns_cached_release_on_304(self):
        # 304 Not Modified: re-evaluate the cached release against the current
        # version without a fresh download.
        self.mock_load.return_value = {"host": {
            "etag": '"abc"', "tag": "v1.2.3", "version": "1.2.3",
            "tarball_url": "https://example.com/tarball/1.2.3",
            "html_url": "https://example.com/release", "published_at": "",
        }}
        with mock.patch.object(updater, "__version__", "0.0.1"), \
             mock.patch.object(updater.requests, "get", return_value=_make_response(304)):
            release = updater.check_latest()
        self.assertIsNotNone(release)
        self.assertEqual(release.version, "1.2.3")
        self.assertEqual(release.tarball_url, "https://example.com/tarball/1.2.3")

    def test_returns_none_on_304_when_up_to_date(self):
        self.mock_load.return_value = {"host": {
            "etag": '"abc"', "tag": "v1.2.3", "version": "1.2.3",
            "tarball_url": "https://example.com/t", "html_url": "", "published_at": "",
        }}
        with mock.patch.object(updater, "__version__", "1.2.3"), \
             mock.patch.object(updater.requests, "get", return_value=_make_response(304)):
            self.assertIsNone(updater.check_latest())

    def test_parses_release_name_and_notes(self):
        # The release title (name) and notes (API body) flow through to the
        # confirmation dialog — parse and surface them.
        payload = _release_json("v0.8.0")
        payload["name"] = "PolyKybdHost 0.8.0"
        payload["body"] = "## Fixes\n- fixed a thing"
        with mock.patch.object(updater, "__version__", "0.7.2"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, payload)):
            release = updater.check_latest()
        self.assertEqual(release.name, "PolyKybdHost 0.8.0")
        self.assertEqual(release.notes, "## Fixes\n- fixed a thing")

    def test_missing_name_and_body_default_to_empty(self):
        # Releases without a title/body must not blow up; notes/name become "".
        with mock.patch.object(updater, "__version__", "0.7.2"), \
             mock.patch.object(updater.requests, "get",
                               return_value=_make_response(200, _release_json("v0.8.0"))):
            release = updater.check_latest()
        self.assertEqual(release.name, "")
        self.assertEqual(release.notes, "")

    def test_notes_survive_304_from_cache(self):
        # A 304 must reconstruct name/notes from the cache, not KeyError on the
        # older cache shape that lacks them.
        self.mock_load.return_value = {"host": {
            "etag": '"abc"', "tag": "v1.2.3", "version": "1.2.3",
            "tarball_url": "https://example.com/t", "html_url": "", "published_at": "",
            "name": "PolyKybdHost 1.2.3", "notes": "cached notes",
        }}
        with mock.patch.object(updater, "__version__", "0.0.1"), \
             mock.patch.object(updater.requests, "get", return_value=_make_response(304)):
            release = updater.check_latest()
        self.assertEqual(release.name, "PolyKybdHost 1.2.3")
        self.assertEqual(release.notes, "cached notes")


def _redirect_response(location):
    resp = mock.Mock()
    resp.status_code = 302
    resp.headers = {"Location": location}
    return resp


class TestWebFallback(unittest.TestCase):
    """On a rate-limited API (403), fall back to github.com, which the 60/hour
    limit does not cover."""

    def setUp(self):
        load_p = mock.patch.object(updater, "_load_etag_cache", return_value={})
        save_p = mock.patch.object(updater, "_save_etag_cache")
        self.mock_load = load_p.start()
        save_p.start()
        self.addCleanup(load_p.stop)
        self.addCleanup(save_p.stop)

    def test_latest_tag_via_web_parses_redirect(self):
        with mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/PolyKybdHost/releases/tag/v0.9.0")):
            self.assertEqual(updater._latest_tag_via_web(updater.HOST_REPO), "v0.9.0")

    def test_latest_tag_via_web_decodes_and_handles_no_tag(self):
        with mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/x/y/releases/tag/PolyKybd-fw-v1.2.3%2Bbuild")):
            self.assertEqual(updater._latest_tag_via_web("x/y"), "PolyKybd-fw-v1.2.3+build")
        with mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response("https://github.com/x/y/releases")):
            self.assertIsNone(updater._latest_tag_via_web("x/y"))

    def test_host_403_falls_back_to_web_and_builds_tarball(self):
        with mock.patch.object(updater, "__version__", "0.0.1"), \
             mock.patch.object(updater, "_current_version", return_value=Version("0.0.1")), \
             mock.patch.object(updater.requests, "get", return_value=_make_response(403)), \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/PolyKybdHost/releases/tag/v0.9.0")):
            rel = updater.check_latest()
        self.assertIsNotNone(rel)
        self.assertEqual(rel.version, "0.9.0")
        self.assertEqual(rel.tarball_url,
                         "https://github.com/thpoll83/PolyKybdHost/archive/refs/tags/v0.9.0.tar.gz")

    def test_host_403_web_fallback_reads_notes_from_release_notes_branch(self):
        """The rate-limited path takes the notes from raw.githubusercontent.com,
        which the API limit does not cover."""
        notes_resp = _make_response(200)
        notes_resp.text = "# v0.9.0 Big things\n\n## 0.9.0: New\n- One\n- Two\n"

        def get(url, **kw):
            if url.startswith("https://raw.githubusercontent.com/"):
                self.assertEqual(
                    url, "https://raw.githubusercontent.com/thpoll83/PolyKybdHost/release-notes/v0.9.0.md")
                return notes_resp
            return _make_response(403)

        with mock.patch.object(updater, "_current_version", return_value=Version("0.0.1")), \
             mock.patch.object(updater.requests, "get", side_effect=get), \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/PolyKybdHost/releases/tag/v0.9.0")):
            rel = updater.check_latest()
        self.assertEqual(rel.name, "v0.9.0 Big things")
        self.assertEqual(rel.notes, "## 0.9.0: New\n- One\n- Two")

    def test_host_403_web_fallback_prefers_cached_notes_for_the_same_tag(self):
        self.mock_load.return_value = {"host": {
            "etag": "x", "tag": "v0.9.0", "version": "0.9.0", "tarball_url": "t",
            "name": "Cached title", "notes": "cached notes", "published_at": "2026-11-04T07:23:20Z"}}
        with mock.patch.object(updater, "_current_version", return_value=Version("0.0.1")), \
             mock.patch.object(updater.requests, "get", return_value=_make_response(403)) as get, \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/PolyKybdHost/releases/tag/v0.9.0")):
            rel = updater.check_latest()
        self.assertEqual((rel.name, rel.notes, rel.published_at),
                         ("Cached title", "cached notes", "2026-11-04T07:23:20Z"))
        self.assertEqual(get.call_count, 1)  # only the API call; no notes fetch

    def test_host_403_web_fallback_without_notes_still_offers_the_update(self):
        def get(url, **kw):
            if url.startswith("https://raw.githubusercontent.com/"):
                raise requests.RequestException("offline")
            return _make_response(403)
        with mock.patch.object(updater, "_current_version", return_value=Version("0.0.1")), \
             mock.patch.object(updater.requests, "get", side_effect=get), \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/PolyKybdHost/releases/tag/v0.9.0")):
            rel = updater.check_latest()
        self.assertEqual(rel.version, "0.9.0")
        self.assertEqual(rel.notes, "")

    def test_host_403_web_says_up_to_date_returns_none(self):
        with mock.patch.object(updater, "_current_version", return_value=Version("9.9.9")), \
             mock.patch.object(updater.requests, "get", return_value=_make_response(403)), \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/PolyKybdHost/releases/tag/v0.9.0")):
            self.assertIsNone(updater.check_latest())

    def test_host_403_web_also_unreachable_raises(self):
        with mock.patch.object(updater.requests, "get", return_value=_make_response(403)), \
             mock.patch.object(updater.requests, "head",
                               side_effect=requests.RequestException("offline")):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_latest()

    def test_fw_403_falls_back_to_web_assets(self):
        html = ('<a href="/thpoll83/qmk_firmware/releases/download/PolyKybd-fw-v0.9.0/poly.bin">'
                '<a href="/thpoll83/qmk_firmware/releases/download/PolyKybd-fw-v0.9.0/poly.bin.sig">'
                '<a href="/thpoll83/qmk_firmware/releases/download/PolyKybd-fw-v0.9.0/poly.uf2">')
        asset_resp = _make_response(200)
        asset_resp.text = html
        notes_resp = _make_response(200)
        notes_resp.text = "# PolyKybd v0.9.0 Title\n\n## 0.9.0: Thing\n- Line\n"
        with mock.patch.object(updater.requests, "get",
                               side_effect=[_make_response(403), asset_resp, notes_resp]), \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/qmk_firmware/releases/tag/PolyKybd-fw-v0.9.0")):
            fw = updater.check_fw_latest("0.8.0")
        self.assertIsNotNone(fw)
        # The fallback still brings the release notes for the confirm dialog.
        self.assertEqual(fw.name, "PolyKybd v0.9.0 Title")
        self.assertEqual(fw.notes, "## 0.9.0: Thing\n- Line")
        self.assertEqual(fw.version, "0.9.0")
        self.assertTrue(fw.bin_url.endswith("/poly.bin"))
        self.assertTrue(fw.uf2_url.endswith("/poly.uf2"))
        # The scraper must classify .bin.sig as the signature, not as the image.
        self.assertTrue(fw.sig_url.endswith("/poly.bin.sig"))

    def test_handedness_uf2s_are_not_mistaken_for_the_firmware_image(self):
        """The 512-byte handedness .uf2 files sort before the firmware image, so a
        first-.uf2 scraper would return a stamp file as the firmware."""
        base = "/thpoll83/qmk_firmware/releases/download/PolyKybd-fw-v0.9.0"
        html = "".join(f'<a href="{base}/{n}">' for n in (
            "polykybd-handedness-left_v0.9.0.uf2",
            "polykybd-handedness-right_v0.9.0.uf2",
            "poly.bin", "poly.bin.sig", "poly.uf2"))
        asset_resp = _make_response(200)
        asset_resp.text = html
        with mock.patch.object(updater.requests, "get",
                               side_effect=[_make_response(403), asset_resp, _make_response(404)]), \
             mock.patch.object(updater.requests, "head",
                               return_value=_redirect_response(
                                   "https://github.com/thpoll83/qmk_firmware/releases/tag/PolyKybd-fw-v0.9.0")):
            fw = updater.check_fw_latest("0.8.0")
        self.assertTrue(fw.uf2_url.endswith("/poly.uf2"), fw.uf2_url)
        self.assertTrue(fw.bin_url.endswith("/poly.bin"))


class TestFirmwareUf2Pairing(unittest.TestCase):
    """firmware_uf2_for() pairs the image with its .bin; both asset paths
    share it."""

    BIN = "https://x/dl/tag/polykybd_split72_v1.2.3.bin"
    UF2 = "https://x/dl/tag/polykybd_split72_v1.2.3.uf2"
    HAND = ["https://x/dl/tag/polykybd-handedness-left_v1.2.3.uf2",
            "https://x/dl/tag/polykybd-handedness-right_v1.2.3.uf2"]

    def test_picks_the_uf2_sharing_the_bins_stem(self):
        self.assertEqual(updater.firmware_uf2_for(self.BIN, self.HAND + [self.UF2]), self.UF2)

    def test_order_does_not_decide_it(self):
        self.assertEqual(updater.firmware_uf2_for(self.BIN, [self.UF2] + self.HAND), self.UF2)

    def test_no_paired_uf2_returns_empty_rather_than_a_stamp_file(self):
        self.assertEqual(updater.firmware_uf2_for(self.BIN, self.HAND), "")

    def test_no_bin_returns_empty(self):
        self.assertEqual(updater.firmware_uf2_for("", [self.UF2]), "")

    def test_a_none_bin_returns_empty_rather_than_raising(self):
        """A release that shipped no .bin (a failed build) reaches the API path
        with bin_url None — the common case, and not a reason to raise."""
        self.assertEqual(updater.firmware_uf2_for(None, [self.UF2]), "")

    def test_a_bin_url_that_is_not_a_bin_pairs_with_nothing(self):
        """The candidate here is precisely what a stem naively chopped off
        "poly.zip" would pair with, so this fails unless the .bin check runs."""
        self.assertEqual(
            updater.firmware_uf2_for("https://x/dl/tag/poly.zip", ["https://x/dl/tag/poly.uf2"]), "")

    def test_a_release_with_only_the_firmware_pair_still_works(self):
        self.assertEqual(updater.firmware_uf2_for(self.BIN, [self.UF2]), self.UF2)


class TestLastCheckTime(unittest.TestCase):
    """The check throttle is persisted so a relaunch does not fire a check and
    exhaust GitHub's 60/hour limit."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._cache = Path(self._tmp.name) / "update_etags.json"
        self._patch = mock.patch.object(updater, "_ETAG_CACHE", self._cache)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_defaults_to_zero_when_never_checked(self):
        self.assertEqual(updater.get_last_check_time(), 0.0)

    def test_round_trips(self):
        updater.set_last_check_time(1_700_000_000.0)
        self.assertEqual(updater.get_last_check_time(), 1_700_000_000.0)

    def test_does_not_clobber_etag_entries(self):
        # Persisting the timestamp must not wipe the host/fw ETag entries that
        # live in the same cache file (and vice-versa).
        updater._save_etag_cache({"host": {"etag": '"x"', "version": "1.0.0"}})
        updater.set_last_check_time(123.0)
        cache = updater._load_etag_cache()
        self.assertEqual(cache.get("checked_at"), 123.0)
        self.assertEqual(cache.get("host", {}).get("version"), "1.0.0")

    def test_corrupt_value_falls_back_to_zero(self):
        updater._save_etag_cache({"checked_at": "not-a-number"})
        self.assertEqual(updater.get_last_check_time(), 0.0)


class TestClaimAutomaticCheck(unittest.TestCase):
    """The automatic-check throttle keeps a separate stamp for firmware.

    A host-only check that ran before the firmware version was known throttled
    the on-connect firmware check, so the keyboard stayed outdated.
    """

    T0 = 1_700_000_000.0
    H = 3600.0

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._cache = Path(self._tmp.name) / "update_etags.json"
        self._patch = mock.patch.object(updater, "_ETAG_CACHE", self._cache)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self._tmp.cleanup()

    def test_the_first_check_ever_runs(self):
        self.assertTrue(updater.claim_automatic_check(self.T0, include_fw=False))

    def test_a_second_host_only_check_inside_the_window_is_throttled(self):
        updater.claim_automatic_check(self.T0, include_fw=False)
        self.assertFalse(updater.claim_automatic_check(self.T0 + self.H, include_fw=False))

    def test_a_host_only_check_does_NOT_throttle_the_firmware_check(self):
        # The field bug: startup check without the version, then on-connect.
        self.assertTrue(updater.claim_automatic_check(self.T0, include_fw=False))
        self.assertTrue(updater.claim_automatic_check(self.T0 + 10, include_fw=True))

    def test_the_firmware_window_survives_a_restart(self):
        # A restart inside the window re-reads the file; nothing is in memory.
        updater.claim_automatic_check(self.T0, include_fw=True)
        self.assertFalse(updater.claim_automatic_check(self.T0 + self.H, include_fw=False))
        self.assertFalse(updater.claim_automatic_check(self.T0 + self.H, include_fw=True))

    def test_both_run_again_once_the_window_has_passed(self):
        updater.claim_automatic_check(self.T0, include_fw=True)
        later = self.T0 + updater.AUTO_CHECK_INTERVAL_S
        self.assertTrue(updater.claim_automatic_check(later, include_fw=True))

    def test_a_throttled_call_does_not_move_the_stamps(self):
        updater.claim_automatic_check(self.T0, include_fw=True)
        updater.claim_automatic_check(self.T0 + self.H, include_fw=True)
        self.assertEqual(updater.get_last_check_time(), self.T0)
        self.assertEqual(updater.get_last_check_time("fw_checked_at"), self.T0)

    def test_the_first_check_of_an_updated_host_runs(self):
        # The old host found the firmware release, held it in memory, was updated and
        # restarted. The new one must ask again at once, and only once.
        with mock.patch.object(updater, "__version__", "1.0.0"):
            updater.claim_automatic_check(self.T0, include_fw=True)
        with mock.patch.object(updater, "__version__", "1.1.0"):
            self.assertTrue(updater.claim_automatic_check(self.T0 + 60, include_fw=False))
            self.assertTrue(updater.claim_automatic_check(self.T0 + 70, include_fw=True))
            self.assertFalse(updater.claim_automatic_check(self.T0 + 80, include_fw=True))

    def test_a_stamp_without_a_version_counts_as_stale(self):
        # Written by a host from before the version was recorded.
        updater._save_etag_cache({"checked_at": self.T0, "fw_checked_at": self.T0})
        self.assertTrue(updater.claim_automatic_check(self.T0 + 60, include_fw=True))

    def test_a_stamp_in_the_future_counts_as_stale(self):
        # The clock was set back: do not suppress checks until it catches up.
        updater.claim_automatic_check(self.T0 + 100 * self.H, include_fw=True)
        self.assertTrue(updater.claim_automatic_check(self.T0, include_fw=True))


class TestCheckerFinished(unittest.TestCase):
    """`on_finished` fires once, last: the host then starts a firmware check
    requested while a host-only check was in flight."""

    def _run(self, fw_version=None, host_side_effect=None):
        events = []
        with mock.patch.object(updater, "check_latest",
                               side_effect=host_side_effect, return_value=None), \
                mock.patch.object(updater, "check_fw_latest", return_value=None):
            checker = updater.UpdateChecker(
                fw_version,
                on_host_no_update=lambda: events.append("host_no_update"),
                on_fw_no_update=lambda b: events.append("fw_no_update"),
                on_error=lambda m: events.append("error"),
                on_finished=lambda: events.append("finished"))
            checker.run()
        return checker, events

    def test_fires_last_after_a_host_only_run(self):
        checker, events = self._run()
        self.assertEqual(events, ["host_no_update", "finished"])
        self.assertFalse(checker.checks_firmware)

    def test_fires_last_after_a_firmware_run(self):
        checker, events = self._run(fw_version="0.25.0")
        self.assertEqual(events, ["host_no_update", "fw_no_update", "finished"])
        self.assertTrue(checker.checks_firmware)

    def test_fires_even_when_a_callback_raises(self):
        events = []

        def boom():
            raise RuntimeError("callback failed")

        with mock.patch.object(updater, "check_latest", return_value=None):
            checker = updater.UpdateChecker(
                on_host_no_update=boom,
                on_finished=lambda: events.append("finished"))
            with self.assertRaises(RuntimeError):
                checker.run()
        self.assertEqual(events, ["finished"])


class TestVersionFromTag(unittest.TestCase):

    def test_plain_version(self):
        self.assertEqual(updater._version_from_tag("1.2.3"), "1.2.3")

    def test_v_prefix(self):
        self.assertEqual(updater._version_from_tag("v1.2.3"), "1.2.3")

    def test_firmware_prefix(self):
        # The firmware repo tags releases as PolyKybd-fw-vX.Y.Z.
        self.assertEqual(updater._version_from_tag("PolyKybd-fw-v0.8.3"), "0.8.3")

    def test_multi_digit_components(self):
        self.assertEqual(updater._version_from_tag("PolyKybd-fw-v0.8.10"), "0.8.10")

    def test_digit_in_prefix_is_skipped(self):
        # A stray digit in the prefix must not be mistaken for the version.
        self.assertEqual(updater._version_from_tag("PolyKybd2-fw-v0.8.3"), "0.8.3")

    def test_no_version_returns_empty(self):
        self.assertEqual(updater._version_from_tag("not-a-version"), "")

    def test_preserves_prerelease_suffix(self):
        # The numeric run is anchored, but a trailing prerelease/build suffix is
        # kept so Version() orders it correctly (rc1 sorts before the final).
        self.assertEqual(updater._version_from_tag("v1.2.3rc1"), "1.2.3rc1")
        self.assertEqual(updater._version_from_tag("PolyKybd-fw-v1.0.0-beta.1"),
                         "1.0.0-beta.1")


def _fw_release_json(tag="PolyKybd-fw-v0.8.3", with_bin=True, with_uf2=True,
                     with_sig=True):
    assets = []
    if with_bin:
        assets.append({"name": "polykybd_split72_default.bin",
                       "browser_download_url": "https://example.com/fw.bin"})
    if with_uf2:
        assets.append({"name": "polykybd_split72_default.uf2",
                       "browser_download_url": "https://example.com/fw.uf2"})
    if with_sig:
        assets.append({"name": "polykybd_split72_default.bin.sig",
                       "browser_download_url": "https://example.com/fw.bin.sig"})
    return {
        "tag_name": tag,
        "assets": assets,
        "html_url": "https://example.com/fw-release",
        "published_at": "2026-06-05T09:12:22Z",
    }


class TestCheckFwLatest(unittest.TestCase):

    def setUp(self):
        # Isolate from the on-disk ETag cache (see TestCheckLatest.setUp).
        load_p = mock.patch.object(updater, "_load_etag_cache", return_value={})
        save_p = mock.patch.object(updater, "_save_etag_cache")
        self.mock_load = load_p.start()
        save_p.start()
        self.addCleanup(load_p.stop)
        self.addCleanup(save_p.stop)

    @staticmethod
    def _resp(status_code, payload=None):
        resp = mock.Mock()
        resp.status_code = status_code
        resp.json.return_value = payload or {}
        resp.headers = {"ETag": '"deadbeef"'}
        return resp

    def test_prefixed_firmware_tag_is_parsed(self):
        # Regression: PolyKybd-fw-v* tags must parse rather than raise.
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(200, _fw_release_json("PolyKybd-fw-v0.8.3"))):
            release = updater.check_fw_latest("0.8.1")
        self.assertIsNotNone(release)
        self.assertEqual(release.version, "0.8.3")
        self.assertEqual(release.tag, "PolyKybd-fw-v0.8.3")
        self.assertEqual(release.bin_url, "https://example.com/fw.bin")
        self.assertEqual(release.uf2_url, "https://example.com/fw.uf2")

    def test_picks_up_the_detached_signature(self):
        # The .bin.sig must be discovered here or the downloader has nothing to
        # fetch, and an enforcing keyboard treats the release as self-built.
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(200, _fw_release_json("PolyKybd-fw-v0.8.3"))):
            release = updater.check_fw_latest("0.8.1")
        self.assertEqual(release.sig_url, "https://example.com/fw.bin.sig")
        # ...and .bin.sig must not be mistaken for the image itself.
        self.assertEqual(release.bin_url, "https://example.com/fw.bin")

    def test_release_without_signature_has_empty_sig_url(self):
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(
                                   200, _fw_release_json("PolyKybd-fw-v0.8.3", with_sig=False))):
            release = updater.check_fw_latest("0.8.1")
        self.assertEqual(release.sig_url, "")

    def test_up_to_date_returns_none(self):
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(200, _fw_release_json("PolyKybd-fw-v0.8.1"))):
            self.assertIsNone(updater.check_fw_latest("0.8.1"))

    def test_parses_firmware_name_and_notes(self):
        payload = _fw_release_json("PolyKybd-fw-v0.8.3")
        payload["name"] = "PolyKybd Firmware 0.8.3"
        payload["body"] = "New idle-jitter style"
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(200, payload)):
            release = updater.check_fw_latest("0.8.1")
        self.assertEqual(release.name, "PolyKybd Firmware 0.8.3")
        self.assertEqual(release.notes, "New idle-jitter style")

    def test_newer_without_bin_returns_blocked(self):
        # A newer release without a .bin cannot be flashed, but must not read as
        # "up to date".
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(
                                   200, _fw_release_json("PolyKybd-fw-v0.9.0", with_bin=False))):
            result = updater.check_fw_latest("0.8.1")
        self.assertIsInstance(result, updater.FwUpBlocked)
        # Not flashable: the flash prompt gates on FwUpReleaseInfo, not truthiness.
        self.assertNotIsInstance(result, updater.FwUpReleaseInfo)
        self.assertEqual(result.version, "0.9.0")
        self.assertEqual(result.tag, "PolyKybd-fw-v0.9.0")
        self.assertEqual(result.reason, "no_bin_asset")

    def test_cached_newer_without_bin_returns_blocked(self):
        # The ETag cache means every REPEAT check hits the 304 path, so the
        # blocked case has to be reported from there too.
        self.mock_load.return_value = {"fw": {
            "etag": '"abc"', "tag": "PolyKybd-fw-v0.9.0", "version": "0.9.0",
            "bin_url": "", "uf2_url": "", "html_url": "https://example/rel",
        }}
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(304, None)):
            result = updater.check_fw_latest("0.8.1")
        self.assertIsInstance(result, updater.FwUpBlocked)
        self.assertEqual(result.version, "0.9.0")

    def _routed_get(self, latest, releases, latest_status=200):
        """requests.get answering ``releases/latest`` with ``latest`` and the
        releases list with ``releases`` (one page)."""
        def get(url, *args, **kwargs):
            if url == updater.GITHUB_FW_API:
                return self._resp(latest_status, latest)
            if url == updater._RELEASES_API.format(repo=updater.FW_REPO):
                return self._resp(200, releases)
            raise AssertionError(f"unexpected URL {url}")
        return get

    @staticmethod
    def _rel(version, with_bin=True, **extra):
        r = _fw_release_json(f"PolyKybd-fw-v{version}", with_bin=with_bin)
        for a in r["assets"]:
            a["browser_download_url"] = a["browser_download_url"].replace(
                "fw.", f"fw-{version}.")
        r.update({"name": f"Firmware {version}", "body": f"notes {version}", **extra})
        return r

    def test_without_bin_offers_the_newest_older_release_that_has_one(self):
        releases = [self._rel("0.9.2", with_bin=False), self._rel("0.9.1"),
                    self._rel("0.9.0"), self._rel("0.8.1")]
        with mock.patch.object(updater.requests, "get",
                               side_effect=self._routed_get(releases[0], releases)):
            result = updater.check_fw_latest("0.8.1", skipped_notes=False)
        self.assertIsInstance(result, updater.FwUpReleaseInfo)
        self.assertEqual((result.version, result.tag, result.skipped_broken),
                         ("0.9.1", "PolyKybd-fw-v0.9.1", "0.9.2"))
        self.assertEqual(result.bin_url, "https://example.com/fw-0.9.1.bin")
        self.assertEqual(result.uf2_url, "https://example.com/fw-0.9.1.uf2")
        self.assertEqual(result.sig_url, "https://example.com/fw-0.9.1.bin.sig")
        self.assertEqual(result.notes, "notes 0.9.1")

    def test_the_notes_cover_the_releases_up_to_the_offered_one(self):
        releases = [self._rel("0.9.2", with_bin=False), self._rel("0.9.1"),
                    self._rel("0.9.0"), self._rel("0.8.1")]
        with mock.patch.object(updater.requests, "get",
                               side_effect=self._routed_get(releases[0], releases)):
            result = updater.check_fw_latest("0.8.1")
        self.assertEqual(result.notes_releases, 2)          # 0.9.1 and 0.9.0, not 0.9.2
        self.assertIn("notes 0.9.1", result.notes)
        self.assertIn("notes 0.9.0", result.notes)
        self.assertNotIn("notes 0.9.2", result.notes)

    def test_no_older_release_newer_than_the_keyboard_stays_blocked(self):
        releases = [self._rel("0.9.2", with_bin=False), self._rel("0.9.1")]
        with mock.patch.object(updater.requests, "get",
                               side_effect=self._routed_get(releases[0], releases)):
            result = updater.check_fw_latest("0.9.1")
        self.assertIsInstance(result, updater.FwUpBlocked)
        self.assertEqual(result.version, "0.9.2")

    def test_older_releases_without_bin_drafts_and_prereleases_are_passed_over(self):
        releases = [self._rel("0.9.3", with_bin=False), self._rel("0.9.2", with_bin=False),
                    self._rel("0.9.1", draft=True), self._rel("0.9.0", prerelease=True),
                    self._rel("0.8.5"), self._rel("0.8.1")]
        with mock.patch.object(updater.requests, "get",
                               side_effect=self._routed_get(releases[0], releases)):
            result = updater.check_fw_latest("0.8.1", skipped_notes=False)
        self.assertEqual((result.version, result.skipped_broken), ("0.8.5", "0.9.3"))

    def test_an_unreadable_releases_list_stays_blocked(self):
        def get(url, *args, **kwargs):
            if url == updater.GITHUB_FW_API:
                return self._resp(200, self._rel("0.9.2", with_bin=False))
            raise updater.requests.ConnectionError("offline")
        with mock.patch.object(updater.requests, "get", side_effect=get):
            result = updater.check_fw_latest("0.8.1")
        self.assertIsInstance(result, updater.FwUpBlocked)

    def test_cached_newer_without_bin_also_offers_the_older_release(self):
        self.mock_load.return_value = {"fw": {
            "etag": '"abc"', "tag": "PolyKybd-fw-v0.9.2", "version": "0.9.2",
            "bin_url": "", "uf2_url": "", "sig_url": "", "html_url": "https://example/rel",
        }}
        releases = [self._rel("0.9.2", with_bin=False), self._rel("0.9.1")]
        with mock.patch.object(updater.requests, "get",
                               side_effect=self._routed_get(None, releases, latest_status=304)):
            result = updater.check_fw_latest("0.8.1", skipped_notes=False)
        self.assertIsInstance(result, updater.FwUpReleaseInfo)
        self.assertEqual((result.version, result.skipped_broken), ("0.9.1", "0.9.2"))

    def test_offer_older_false_stays_blocked(self):
        releases = [self._rel("0.9.2", with_bin=False), self._rel("0.9.1")]
        with mock.patch.object(updater.requests, "get",
                               side_effect=self._routed_get(releases[0], releases)):
            result = updater.check_fw_latest("0", skipped_notes=False, offer_older=False)
        self.assertIsInstance(result, updater.FwUpBlocked)
        self.assertEqual(result.version, "0.9.2")

    def test_the_web_fallback_offers_no_older_release(self):
        # release_asset_urls() answers [] when its request fails, so "no .bin" is
        # not proven there: the web path must stay blocked.
        with mock.patch.object(updater, "_latest_tag_via_web", return_value="PolyKybd-fw-v0.9.2"), \
             mock.patch.object(updater, "_release_assets_via_web", return_value={}), \
             mock.patch.object(updater, "_newest_flashable_below") as older:
            result = updater._check_fw_latest_via_web(updater.Version("0.8.1"))
        self.assertIsInstance(result, updater.FwUpBlocked)
        older.assert_not_called()

    def test_a_normal_release_has_no_skipped_version(self):
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(200, _fw_release_json("PolyKybd-fw-v0.8.3"))):
            release = updater.check_fw_latest("0.8.1", skipped_notes=False)
        self.assertEqual(release.skipped_broken, "")

    def test_returns_cached_release_on_304(self):
        self.mock_load.return_value = {"fw": {
            "etag": '"abc"', "tag": "PolyKybd-fw-v0.9.0", "version": "0.9.0",
            "bin_url": "https://example.com/fw.bin",
            "uf2_url": "https://example.com/fw.uf2",
            "sig_url": "https://example.com/fw.bin.sig",
            "html_url": "https://example.com/fw-release", "published_at": "",
        }}
        with mock.patch.object(updater.requests, "get", return_value=self._resp(304)):
            release = updater.check_fw_latest("0.8.1")
        self.assertIsNotNone(release)
        self.assertEqual(release.version, "0.9.0")
        self.assertEqual(release.bin_url, "https://example.com/fw.bin")
        self.assertEqual(release.sig_url, "https://example.com/fw.bin.sig")

    def test_pre_signature_cache_entry_is_not_revalidated(self):
        # A cache written before sig_url existed must not be revalidated, or the 304
        # keeps returning the release without its signature and the keyboard keeps
        # asking for physical confirmation.
        self.mock_load.return_value = {"fw": {
            "etag": '"abc"', "tag": "PolyKybd-fw-v0.9.0", "version": "0.9.0",
            "bin_url": "https://example.com/fw.bin", "uf2_url": "",
            "html_url": "https://example.com/fw-release", "published_at": "",
        }}
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(200, _fw_release_json(
                                   "PolyKybd-fw-v0.9.0"))) as mock_get:
            release = updater.check_fw_latest("0.8.1")
        # The first request is releases/latest; later ones read the release list.
        sent = mock_get.call_args_list[0].kwargs["headers"]
        self.assertNotIn("If-None-Match", sent,
                         "a pre-sig_url cache entry must be refetched, not revalidated")
        self.assertEqual(release.sig_url, "https://example.com/fw.bin.sig")

    def test_current_cache_entry_is_still_revalidated(self):
        # ...while a schema-current entry keeps using the ETag, which is what
        # holds the anonymous 60-requests/hour limit at bay.
        self.mock_load.return_value = {"fw": {
            "etag": '"abc"', "tag": "PolyKybd-fw-v0.9.0", "version": "0.9.0",
            "bin_url": "https://example.com/fw.bin", "uf2_url": "", "sig_url": "",
            "html_url": "https://example.com/fw-release", "published_at": "",
        }}
        with mock.patch.object(updater.requests, "get",
                               return_value=self._resp(304)) as mock_get:
            updater.check_fw_latest("0.8.1")
        self.assertEqual(
            mock_get.call_args_list[0].kwargs["headers"]["If-None-Match"], '"abc"')

    def test_pre_signature_cache_entry_survives_304(self):
        # A pre-sig_url cache has no such key; a KeyError in the 304 branch would
        # leave the user on the stale entry.
        self.mock_load.return_value = {"fw": {
            "etag": '"abc"', "tag": "PolyKybd-fw-v0.9.0", "version": "0.9.0",
            "bin_url": "https://example.com/fw.bin", "uf2_url": "",
            "html_url": "https://example.com/fw-release", "published_at": "",
        }}
        with mock.patch.object(updater.requests, "get", return_value=self._resp(304)):
            release = updater.check_fw_latest("0.8.1")
        self.assertIsNotNone(release)
        self.assertEqual(release.sig_url, "")

    def test_raises_on_rate_limit(self):
        # 403 falls back to the github.com web path; raises only if that's down too.
        with mock.patch.object(updater.requests, "get", return_value=self._resp(403)), \
             mock.patch.object(updater.requests, "head",
                               side_effect=requests.RequestException("offline")):
            with self.assertRaises(updater.UpdateCheckError):
                updater.check_fw_latest("0.8.1")


def _build_tarball(path: Path, top_dir: str, files: dict):
    """Build a gzipped tarball at `path` containing `files` under `top_dir`."""
    with tarfile.open(path, "w:gz") as tar:
        for relname, content in files.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(name=f"{top_dir}/{relname}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


class TestSafeExtract(unittest.TestCase):

    def test_rejects_path_traversal(self):
        """Both branches of `_safe_extract` refuse it, and neither writes
        outside `dest`.

        ⚠️ The exception type differs by branch (`RuntimeError` below 3.12,
        `tarfile.FilterError` with `extractall(filter="data")`), so the expected
        type is derived from the same condition `_safe_extract` tests, never a
        constant (Greptile P1, #403). `FilterError` is named only where it exists.
        `dest` is two levels down so `../../evil.txt` stays inside the temp dir.
        """
        live = (tarfile.FilterError if sys.version_info >= (3, 12)
                else RuntimeError)
        for pinned, expected in ((None, live), ((3, 11, 0), RuntimeError)):
            with self.subTest(version_info=pinned or "real"):
                with tempfile.TemporaryDirectory() as td:
                    tar_path = Path(td) / "evil.tar.gz"
                    with tarfile.open(tar_path, "w:gz") as tar:
                        data = b"pwn"
                        info = tarfile.TarInfo(name="../../evil.txt")
                        info.size = len(data)
                        tar.addfile(info, io.BytesIO(data))

                    dest = Path(td) / "a" / "b" / "out"
                    dest.mkdir(parents=True)
                    escaped = Path(td) / "a" / "evil.txt"
                    ctx = (mock.patch("polyhost.services.updater.sys") if pinned
                           else contextlib.nullcontext())
                    with ctx as fake_sys:
                        if pinned:
                            fake_sys.version_info = pinned
                        with tarfile.open(tar_path, "r:gz") as tar:
                            with self.assertRaises(expected):
                                updater._safe_extract(tar, dest)
                    self.assertFalse(escaped.exists(),
                                     "the member was written outside dest")

    def test_rejects_symlink_member(self):
        with tempfile.TemporaryDirectory() as td:
            tar_path = Path(td) / "link.tar.gz"
            with tarfile.open(tar_path, "w:gz") as tar:
                info = tarfile.TarInfo(name="link")
                info.type = tarfile.SYMTYPE
                info.linkname = "/etc/passwd"
                tar.addfile(info)

            dest = Path(td) / "out"
            dest.mkdir()
            with mock.patch("polyhost.services.updater.sys") as fake_sys:
                fake_sys.version_info = (3, 11, 0)
                with tarfile.open(tar_path, "r:gz") as tar:
                    with self.assertRaises(RuntimeError):
                        updater._safe_extract(tar, dest)

    def test_extracts_normal_tarball(self):
        with tempfile.TemporaryDirectory() as td:
            tar_path = Path(td) / "ok.tar.gz"
            _build_tarball(tar_path, "thpoll83-PolyKybdHost-abc",
                           {"polyhost/_version.py": "x = 1\n"})
            dest = Path(td) / "out"
            dest.mkdir()
            with tarfile.open(tar_path, "r:gz") as tar:
                updater._safe_extract(tar, dest)
            extracted = dest / "thpoll83-PolyKybdHost-abc" / "polyhost" / "_version.py"
            self.assertTrue(extracted.exists())


class TestDownloadAndExtract(unittest.TestCase):

    def test_returns_top_level_dir(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            archive = tmp / "release.tar.gz"
            _build_tarball(archive, "thpoll83-PolyKybdHost-deadbee",
                           {"polyhost/_version.py": "__version__ = '0.9.0'\n",
                            "README.rst": "hi\n"})

            chunks = []
            with open(archive, "rb") as fh:
                while True:
                    blob = fh.read(1024)
                    if not blob:
                        break
                    chunks.append(blob)

            ctx = mock.MagicMock()
            ctx.__enter__.return_value.iter_content.return_value = chunks
            ctx.__enter__.return_value.headers = {"Content-Length": str(archive.stat().st_size)}
            ctx.__enter__.return_value.raise_for_status.return_value = None

            workdir = tmp / "work"
            workdir.mkdir()
            with mock.patch.object(updater.requests, "get", return_value=ctx):
                top = updater.download_and_extract("https://example.com/x.tar.gz", workdir)

            self.assertTrue(top.is_dir())
            self.assertEqual(top.name, "thpoll83-PolyKybdHost-deadbee")
            self.assertTrue((top / "polyhost" / "_version.py").exists())


class _FakePopen:
    """Minimal stand-in for subprocess.Popen as used by updater._run_pip."""

    def __init__(self, returncode=0, lines=()):
        self.stdout = iter(lines)
        self.returncode = returncode

    def wait(self):
        return self.returncode


def _popen_side_effect(*results):
    """Yield a _FakePopen per Popen call; ``results`` holds one
    ``(returncode, lines)`` per successive call."""
    it = iter(results)

    def _factory(cmd, **kwargs):
        returncode, lines = next(it)
        return _FakePopen(returncode, list(lines))

    return _factory


class TestApplyUpdate(unittest.TestCase):

    def test_copies_and_excludes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            src = tmp / "src"
            (src / "polyhost").mkdir(parents=True)
            (src / "polyhost" / "_version.py").write_text("new\n")
            (src / "polyhost" / "newfile.py").write_text("hello\n")
            (src / ".git").mkdir()
            (src / ".git" / "config").write_text("[core]\n")
            (src / "__pycache__").mkdir()
            (src / "__pycache__" / "x.pyc").write_bytes(b"\x00")

            install = tmp / "install"
            install.mkdir()
            (install / "polyhost").mkdir()
            (install / "polyhost" / "_version.py").write_text("old\n")
            (install / "polyhost" / "stale.py").write_text("stale\n")

            with mock.patch.object(updater.subprocess, "Popen",
                                   side_effect=_popen_side_effect((0, []))) as mock_popen:
                locked = updater.apply_update(src, install)

            self.assertEqual((install / "polyhost" / "_version.py").read_text(), "new\n")
            self.assertTrue((install / "polyhost" / "newfile.py").exists())
            self.assertTrue((install / "polyhost" / "stale.py").exists(),
                            "copytree should not remove unrelated files")
            self.assertFalse((install / ".git").exists(),
                             ".git must be excluded")
            self.assertFalse((install / "__pycache__").exists(),
                             "__pycache__ must be excluded")
            self.assertEqual(locked, [], "no locked files expected on non-Windows")
            mock_popen.assert_called_once()
            cmd = mock_popen.call_args.args[0]
            self.assertEqual(cmd[:4], [sys.executable, "-m", "pip", "install"])
            self.assertIn("-e", cmd)

    def test_installs_requirements_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "requirements.txt").write_text("requests\npackaging\n")
            install = Path(td) / "install"
            install.mkdir()

            with mock.patch.object(updater.subprocess, "Popen",
                                   side_effect=_popen_side_effect((0, []), (0, []))) as mock_popen:
                updater.apply_update(src, install)

            self.assertEqual(mock_popen.call_count, 2)
            cmds = [c.args[0] for c in mock_popen.call_args_list]
            self.assertIn("-e", cmds[0])
            self.assertIn("-r", cmds[1])
            self.assertEqual(cmds[1][-1], str(install / "requirements.txt"))

    def test_pip_failure_raises(self):
        # _run_pip now raises on a non-zero exit, and apply_update lets it
        # propagate. The captured pip output is surfaced in the message.
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "marker").write_text("x")
            install = Path(td) / "install"
            install.mkdir()
            with mock.patch.object(updater.subprocess, "Popen",
                                   side_effect=_popen_side_effect((1, ["boom"]))):
                with self.assertRaises(RuntimeError) as ctx:
                    updater.apply_update(src, install)
            self.assertIn("boom", str(ctx.exception))
            # Files are copied before the (failing) pip step runs.
            self.assertTrue((install / "marker").exists())

    def test_pip_failure_keeps_the_error_line_and_drops_notices(self):
        # The field case (2026-10-05): the ERROR line sat behind progress
        # output and was followed by two [notice] lines.
        captured = ["Building wheel"] * 50 + [
            "Installing collected packages: uharfbuzz, PolyHost",
            "ERROR: Could not install packages due to an OSError: [Errno 13] "
            + "Permission denied: '/v/site-packages/uharfbuzz'",
            "[notice] A new release of pip is available: 26.1.2 -> 26.2.1",
            "[notice] To update, run: pip install --upgrade pip"]
        with mock.patch.object(updater.sys, "platform", "linux"):
            msg = updater._pip_failure_message("install -e .", "returned 1", captured)
        self.assertIn("pip install -e . returned 1:\n", msg)
        self.assertIn("\nERROR: Could not install packages", msg)
        self.assertNotIn("[notice]", msg)
        self.assertEqual(msg.count("Building wheel"), updater._PIP_TAIL_LINES - 2)

    def test_pip_failure_says_the_files_are_in_and_how_to_finish(self):
        # The files are copied before pip runs, so the next start runs the new
        # version; the message must say so and list the steps in order.
        lines = ["ERROR: Could not install packages due to an OSError: "
                 "[Errno 13] Permission denied: '/v/site-packages/uharfbuzz'"]
        fix = [["/v/bin/python", "-m", "pip", "install", "-e", "/home/u/My Host"],
               ["/v/bin/python", "-m", "pip", "install", "-r", "/home/u/My Host/requirements.txt"]]
        with mock.patch.object(updater.sys, "platform", "linux"), \
                mock.patch.object(updater.sys, "prefix", "/v"), \
                mock.patch.object(updater.sys, "base_prefix", "/usr"):
            msg = updater._pip_failure_message("install -e .", "returned 1", lines, fix)
        self.assertTrue(msg.startswith("The new version's files are installed"))
        steps = msg.split("To fix it:\n", 1)[1].split("\n\npip ", 1)[0]
        self.assertIn('1. This user cannot write', steps)
        self.assertIn('sudo chown -R "$USER": /v', steps)
        self.assertIn("2. Quit PolyKybd Host, then run:\n"
                      "  /v/bin/python -m pip install -e '/home/u/My Host'\n"
                      "  /v/bin/python -m pip install -r '/home/u/My Host/requirements.txt'",
                      steps)
        self.assertIn("3. Start PolyKybd Host again.", steps)

    def test_fix_commands_read_back_from_the_message(self):
        lines = ["ERROR: [Errno 13] Permission denied: '/v/x'"]
        fix = [["/v/bin/python", "-m", "pip", "install", "-e", "/r"],
               ["/v/bin/python", "-m", "pip", "install", "-r", "/r/requirements.txt"]]
        with mock.patch.object(updater.sys, "platform", "linux"), \
                mock.patch.object(updater.sys, "prefix", "/v"), \
                mock.patch.object(updater.sys, "base_prefix", "/usr"):
            msg = updater._pip_failure_message("install -e .", "returned 1",
                                               lines + ["  indented pip output"], fix)
        self.assertEqual(updater.fix_commands_from_message(msg),
                         'sudo chown -R "$USER": /v\n'
                         "/v/bin/python -m pip install -e /r\n"
                         "/v/bin/python -m pip install -r /r/requirements.txt")

    def test_other_failures_have_no_fix_commands(self):
        self.assertEqual(updater.fix_commands_from_message("Install dir not writable: x"), "")

    def test_no_chown_for_a_python_that_is_not_a_virtualenv(self):
        # sys.prefix of a system Python is /usr: a recursive chown there
        # would hand OS-managed files to one user.
        lines = ["ERROR: [Errno 13] Permission denied: '/usr/lib/python3/x'"]
        fix = [["/usr/bin/python3", "-m", "pip", "install", "-e", "/r"]]
        with mock.patch.object(updater.sys, "platform", "linux"), \
                mock.patch.object(updater.sys, "prefix", "/usr"), \
                mock.patch.object(updater.sys, "base_prefix", "/usr"):
            msg = updater._pip_failure_message("install -e .", "returned 1", lines, fix)
        self.assertNotIn("chown", msg)
        self.assertIn("not a virtual environment", msg)
        self.assertEqual(updater.fix_commands_from_message(msg),
                         "/usr/bin/python3 -m pip install -e /r")

    def test_windows_commands_are_for_powershell(self):
        argv = [r"C:\Users\O'Brien\My App\.venv\Scripts\python.exe",
                "-m", "pip", "install", "-e", r"C:\Users\O'Brien\My App"]
        with mock.patch.object(updater.sys, "platform", "win32"):
            line = updater._shell_join(argv)
            msg = updater._pip_failure_message("install -e .", "returned 1",
                                               ["ERROR: boom"], [argv])
        self.assertEqual(
            line,
            r"& 'C:\Users\O''Brien\My App\.venv\Scripts\python.exe' -m pip install -e "
            r"'C:\Users\O''Brien\My App'")
        self.assertIn("Quit PolyKybd Host, then run in PowerShell:", msg)

    def test_in_use_files_get_copy_steps_before_pip(self):
        # Windows: files in use are skipped and left for the relay, which a
        # pip failure never reaches (Greptile on #316).
        locked = [(r"C:\Temp\upd\x.pyd", r"C:\App\x.pyd")]
        fix = [[r"C:\App\.venv\Scripts\python.exe", "-m", "pip", "install", "-e", r"C:\App"]]
        with mock.patch.object(updater.sys, "platform", "win32"):
            msg = updater._pip_failure_message("install -e .", "returned 1",
                                               ["ERROR: boom"], fix, locked)
        self.assertTrue(msg.startswith("Most of the new version's files are installed, "
                                       "but 1 file(s) were in use"))
        self.assertIn("1. Quit PolyKybd Host, then copy the 1 file(s) that were in use "
                      "in PowerShell:", msg)
        self.assertIn("2. Then run in PowerShell:", msg)
        self.assertEqual(
            updater.fix_commands_from_message(msg).splitlines(),
            [r"& Copy-Item -Force -LiteralPath C:\Temp\upd\x.pyd -Destination C:\App\x.pyd",
             r"& C:\App\.venv\Scripts\python.exe -m pip install -e C:\App"])

    def test_in_use_files_end_with_deleting_the_kept_download(self):
        # The relay that deletes the download does not run after a pip failure
        # (Greptile on #316). Prose, not a command: pasted as a block, a delete would
        # also run after a failed Copy-Item.
        locked = [(r"C:\Temp\upd\x.pyd", r"C:\App\x.pyd")]
        with mock.patch.object(updater.sys, "platform", "win32"):
            msg = updater._pip_failure_message("x", "returned 1", ["ERROR: boom"],
                                               [], locked, r"C:\Temp\polyhost-update-1")
        self.assertIn("3. Once PolyKybd Host runs the new version, delete the downloaded "
                      r"update folder C:\Temp\polyhost-update-1.", msg)
        cmds = updater.fix_commands_from_message(msg)
        self.assertNotIn("Remove-Item", cmds)
        self.assertNotIn("polyhost-update-1", cmds)
        # Without files in use the download is already gone: no such step.
        with mock.patch.object(updater.sys, "platform", "win32"):
            msg = updater._pip_failure_message("x", "returned 1", ["ERROR: boom"],
                                               [], [], r"C:\Temp\polyhost-update-1")
        self.assertNotIn("polyhost-update-1", msg)

    def test_apply_update_reports_in_use_files_and_keeps_sources(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "x.pyd").write_bytes(b"new")
            install = Path(td) / "install"
            install.mkdir()

            locked_err = OSError(13, "in use")
            locked_err.winerror = 32
            with mock.patch.object(updater.sys, "platform", "win32"), \
                    mock.patch.object(updater.shutil, "copy2", side_effect=locked_err), \
                    mock.patch.object(updater.subprocess, "Popen",
                                      side_effect=_popen_side_effect((1, ["ERROR: boom"]))):
                with self.assertRaises(updater.PipInstallError) as ctx:
                    updater.apply_update(src, install)
            self.assertTrue(ctx.exception.keeps_sources)
            self.assertIn("1 file(s) were in use", str(ctx.exception))
            self.assertIn(str(src / "x.pyd"), str(ctx.exception))

    def test_chown_only_when_the_denied_path_is_inside_the_venv(self):
        def msg_for(denied):
            lines = [f"ERROR: [Errno 13] Permission denied: '{denied}'"]
            with mock.patch.object(updater.sys, "platform", "linux"), \
                    mock.patch.object(updater.sys, "prefix", "/home/u/app/.venv"), \
                    mock.patch.object(updater.sys, "base_prefix", "/usr"):
                return updater._pip_failure_message("x", "returned 1", lines)
        inside = msg_for("/home/u/app/.venv/lib/python3.12/site-packages/uharfbuzz")
        self.assertIn('sudo chown -R "$USER": /home/u/app/.venv', inside)
        # pip's cache is outside the environment: chowning the venv would not
        # fix it (Greptile on #316).
        outside = msg_for("/home/u/.cache/pip/wheels")
        self.assertNotIn("chown", outside)
        self.assertIn("cannot write to /home/u/.cache/pip/wheels, which is outside", outside)
        # A sibling directory that merely shares the prefix string is outside.
        self.assertNotIn("chown", msg_for("/home/u/app/.venv-old/x"))

    def test_a_denied_path_cannot_add_a_command(self):
        # An escaped newline + two spaces in pip's path would decode into an
        # indented line that Copy Fix Commands copies (Greptile on #316).
        err = PermissionError(13, "Permission denied", "/tmp/a\n  rm -rf ~")
        lines = [f"ERROR: Could not install packages due to an OSError: {err}"]
        fix = [["/v/bin/python", "-m", "pip", "install", "-e", "/r"]]
        with mock.patch.object(updater.sys, "platform", "linux"), \
                mock.patch.object(updater.sys, "prefix", "/v"), \
                mock.patch.object(updater.sys, "base_prefix", "/usr"):
            msg = updater._pip_failure_message("x", "returned 1", lines, fix)
        self.assertEqual(updater.fix_commands_from_message(msg),
                         "/v/bin/python -m pip install -e /r")
        self.assertIn("Check the ownership of the path in pip's error below.", msg)

    def test_a_denied_path_with_an_apostrophe_is_read_whole(self):
        # str(OSError) gives repr(filename): DOUBLE quotes when the path has an
        # apostrophe, which a '...'-only pattern cut to "/home/o" (Greptile).
        err = PermissionError(13, "Permission denied",
                              "/home/o'brien/app/.venv/lib/site-packages/uharfbuzz")
        lines = [f"ERROR: Could not install packages due to an OSError: {err}"]
        with mock.patch.object(updater.sys, "platform", "linux"), \
                mock.patch.object(updater.sys, "prefix", "/home/o'brien/app/.venv"), \
                mock.patch.object(updater.sys, "base_prefix", "/usr"):
            msg = updater._pip_failure_message("x", "returned 1", lines)
        self.assertIn("sudo chown -R \"$USER\": '/home/o'\"'\"'brien/app/.venv'", msg)

    def test_pip_failure_hint_only_for_permission_errors_on_posix(self):
        fix = [["py", "-m", "pip", "install", "-e", "x"]]
        lines = ["ERROR: No matching distribution found for foo"]
        with mock.patch.object(updater.sys, "platform", "linux"):
            msg = updater._pip_failure_message("x", "returned 1", lines, fix)
        self.assertNotIn("chown", msg)
        self.assertIn("1. Quit PolyKybd Host", msg)
        lines = ["ERROR: [Errno 13] Permission denied: 'C:\\\\v\\\\x.pyd'"]
        with mock.patch.object(updater.sys, "platform", "win32"):
            self.assertNotIn("chown",
                             updater._pip_failure_message("x", "returned 1", lines, fix))

    def test_apply_update_hands_the_fix_commands_to_the_message(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "requirements.txt").write_text("requests\n", encoding="utf-8")
            install = Path(td) / "install"
            install.mkdir()
            with mock.patch.object(updater.subprocess, "Popen",
                                   side_effect=_popen_side_effect((1, ["ERROR: boom"]))):
                with self.assertRaises(RuntimeError) as ctx:
                    updater.apply_update(src, install)
            msg = str(ctx.exception)
            self.assertIn(updater._shell_join(
                [sys.executable, "-m", "pip", "install", "-e", str(install)]), msg)
            self.assertIn(updater._shell_join(
                [sys.executable, "-m", "pip", "install", "-r",
                 str(install / "requirements.txt")]), msg)

    def test_pip_that_cannot_start_still_says_how_to_finish(self):
        fix = [["py", "-m", "pip", "install", "-e", "x"]]
        with mock.patch.object(updater.subprocess, "Popen", side_effect=OSError("no pip")):
            with self.assertRaises(RuntimeError) as ctx:
                updater._run_pip(["install"], "install -e .", None, fix)
        self.assertIn("pip install -e . failed to run: no pip", str(ctx.exception))
        self.assertIn("Quit PolyKybd Host, then run:", str(ctx.exception))

    def test_requirements_failure_raises(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src"
            src.mkdir()
            (src / "requirements.txt").write_text("requests\n")
            install = Path(td) / "install"
            install.mkdir()
            # First call (install -e .) succeeds; second (-r requirements) fails.
            with mock.patch.object(updater.subprocess, "Popen",
                                   side_effect=_popen_side_effect((0, []), (1, ["resolve error"]))):
                with self.assertRaises(RuntimeError) as ctx:
                    updater.apply_update(src, install)
            self.assertIn("resolve error", str(ctx.exception))


class _Recorder:
    """Records callback invocations as ``(name, args)`` tuples, in order."""

    def __init__(self):
        self.calls = []

    def make(self, name):
        return lambda *args: self.calls.append((name, args))

    @property
    def names(self):
        return [name for name, _ in self.calls]

    def args_for(self, name):
        return [args for n, args in self.calls if n == name]


class TestRestartApp(unittest.TestCase):
    """restart_app() re-execs the app and must always bring it back.

    A failed os.execv (e.g. ETXTBSY after pip) falls back to a subprocess
    relaunch plus exit.
    """

    def test_execv_used_on_posix(self):
        with mock.patch.object(updater.sys, "platform", "linux"), \
             mock.patch.object(updater.os, "execv") as execv, \
             mock.patch.object(updater.subprocess, "Popen") as popen:
            updater.restart_app()
        execv.assert_called_once()
        popen.assert_not_called()

    def test_execv_failure_falls_back_to_subprocess(self):
        with mock.patch.object(updater.sys, "platform", "linux"), \
             mock.patch.object(updater.os, "execv",
                               side_effect=OSError(26, "Text file busy")), \
             mock.patch.object(updater.subprocess, "Popen") as popen, \
             mock.patch.object(updater.sys, "exit",
                               side_effect=SystemExit) as sys_exit:
            with self.assertRaises(SystemExit):
                updater.restart_app()
        popen.assert_called_once()
        # Detached: the fallback child must not die with this process's group.
        self.assertTrue(popen.call_args.kwargs.get("start_new_session"))
        sys_exit.assert_called_once_with(0)

    def test_windows_uses_subprocess(self):
        with mock.patch.object(updater.sys, "platform", "win32"), \
             mock.patch.object(updater.os, "execv") as execv, \
             mock.patch.object(updater.subprocess, "Popen") as popen, \
             mock.patch.object(updater.sys, "exit",
                               side_effect=SystemExit) as sys_exit:
            with self.assertRaises(SystemExit):
                updater.restart_app()
        execv.assert_not_called()
        popen.assert_called_once()
        sys_exit.assert_called_once_with(0)

    def test_new_process_skips_execv_on_posix(self):
        """A tray relaunch must get a new pid: with execv's same pid, GNOME shows
        no tray icon for the re-registered StatusNotifierItem name."""
        with mock.patch.object(updater.sys, "platform", "linux"), \
             mock.patch.object(updater.os, "execv") as execv, \
             mock.patch.object(updater.subprocess, "Popen") as popen, \
             mock.patch.object(updater.sys, "exit",
                               side_effect=SystemExit) as sys_exit:
            with self.assertRaises(SystemExit):
                updater.restart_app(new_process=True)
        execv.assert_not_called()
        popen.assert_called_once()
        sys_exit.assert_called_once_with(0)

    def test_new_process_spawn_failure_falls_back_to_execv(self):
        """A failed fork must not leave the app dead: re-exec in place instead."""
        with mock.patch.object(updater.sys, "platform", "linux"), \
             mock.patch.object(updater.os, "execv") as execv, \
             mock.patch.object(updater.subprocess, "Popen",
                               side_effect=OSError(11, "Resource temporarily unavailable")), \
             mock.patch.object(updater.sys, "exit") as sys_exit:
            updater.restart_app(new_process=True)
        execv.assert_called_once()
        sys_exit.assert_not_called()

    def test_windows_relaunch_is_detached(self):
        """The restarted app must not stay in the exiting parent's console.

        Without DETACHED_PROCESS, closing the console kills it, or a detached parent
        gets a new console window allocated.
        """
        with mock.patch.object(updater.sys, "platform", "win32"), \
             mock.patch.object(updater.subprocess, "Popen") as popen, \
             mock.patch.object(updater.sys, "exit", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                updater.restart_app()
        flags = popen.call_args.kwargs["creationflags"]
        self.assertTrue(flags & updater.WIN_DETACHED_PROCESS)
        self.assertTrue(flags & updater.WIN_CREATE_NEW_PROCESS_GROUP)

    def test_posix_relaunch_passes_no_creationflags(self):
        """subprocess rejects a non-zero creationflags outside Windows.

        The platform is patched so the test does not depend on the host OS.
        """
        with mock.patch.object(updater.sys, "platform", "linux"):
            self.assertEqual(updater.detached_creationflags(), 0)
            self.assertNotIn("creationflags", updater.detached_popen_kwargs())

    def test_posix_relaunch_leaves_the_process_group(self):
        """The relaunch must leave this process group: launchd kills a LaunchAgent
        job's whole group when it ends. setsid moves it out."""
        for plat in ("darwin", "linux"):
            with self.subTest(plat=plat), mock.patch.object(updater.sys, "platform", plat):
                self.assertTrue(updater.detached_popen_kwargs().get("start_new_session"))

    def test_windows_relaunch_does_not_pass_start_new_session(self):
        """Windows detaches with creationflags; start_new_session is POSIX only."""
        with mock.patch.object(updater.sys, "platform", "win32"):
            self.assertNotIn("start_new_session", updater.detached_popen_kwargs())

    def test_posix_relaunch_survives_its_process_group_being_killed(self):
        """Real processes: spawn through spawn_detached, kill the spawner's
        process group the way launchd does, and the relaunched child lives."""
        if sys.platform == "win32":
            self.skipTest("process groups are POSIX")
        import os
        import signal
        import subprocess
        import time
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = os.path.join(tmp, "child.pid")
            go = os.path.join(tmp, "go")
            alive = os.path.join(tmp, "alive")
            # The child writes `alive` only after the group was killed and `go` exists;
            # kill(pid, 0) succeeds on an unreaped killed child.
            child = (
                "import os,time\n"
                "open(%r,'w').write(str(os.getpid()))\n"
                "t=time.monotonic()+20\n"
                "while not os.path.exists(%r) and time.monotonic()<t: time.sleep(0.05)\n"
                "open(%r,'w').write('1')\n"
            ) % (pidfile, go, alive)
            spawner = (
                "import sys; sys.path.insert(0, %r)\n"
                "from polyhost.services import updater\n"
                "updater.spawn_detached([sys.executable, '-c', %r])\n"
                "import time; time.sleep(30)\n"
            ) % (os.getcwd(), child)
            # The spawner leads its own group, like a launchd job does.
            parent = subprocess.Popen([sys.executable, "-c", spawner], start_new_session=True)
            child_pid = None
            try:
                deadline = time.monotonic() + 20
                while not os.path.exists(pidfile) and time.monotonic() < deadline:
                    time.sleep(0.05)
                time.sleep(0.2)
                with open(pidfile, encoding="utf-8") as fh:
                    child_pid = int(fh.read())
                os.killpg(parent.pid, signal.SIGKILL)
                parent.wait(timeout=5)
                open(go, "w", encoding="utf-8").close()
                deadline = time.monotonic() + 5
                while not os.path.exists(alive) and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(os.path.exists(alive),
                                "the relaunched child died with its parent's process group")
            finally:
                # Also runs when the child never wrote its pid file: the spawner
                # would otherwise sleep on for 30 s after the failure.
                if parent.poll() is None:
                    try:
                        os.killpg(parent.pid, signal.SIGKILL)
                    except OSError:
                        pass  # the group is already gone
                    parent.wait(timeout=5)
                if child_pid is not None:
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except OSError:
                        pass  # already gone: the child exits by itself after writing `alive`


class TestPreflight(unittest.TestCase):
    """What must hold before an update is applied: writable install and temp
    dirs, and a working restart (the tree is rewritten by then)."""

    def _finding(self, findings, name):
        return next(f for f in findings if f.name == name)

    def test_not_writable_install_dir_is_blocking(self):
        with mock.patch.object(updater, "get_install_root",
                               side_effect=updater.NotWritableError("/install")):
            findings = updater.preflight()
        f = self._finding(findings, "install dir")
        self.assertFalse(f.ok)
        self.assertTrue(f.blocking)
        self.assertEqual([b.name for b in updater.preflight_blockers(findings)],
                         ["install dir"])

    def test_missing_autostart_is_a_warning_not_a_blocker(self):
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch("polyhost.services.add_to_startup.get_autostart_status",
                        return_value="none"):
            findings = updater.preflight()
        f = self._finding(findings, "autostart entry")
        self.assertFalse(f.ok)
        self.assertFalse(f.blocking)
        self.assertEqual(updater.preflight_blockers(findings), [])

    def test_console_owning_interpreter_is_flagged_on_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "python.exe"      # no pythonw.exe beside it
            exe.write_text("")
            with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
                 mock.patch.object(updater.sys, "platform", "win32"), \
                 mock.patch.object(updater.sys, "executable", str(exe)):
                findings = updater.preflight()
        f = self._finding(findings, "relaunch interpreter")
        self.assertFalse(f.ok)
        self.assertFalse(f.blocking)
        self.assertIn("console", f.detail)

    def test_autostart_read_failure_does_not_raise(self):
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch("polyhost.services.add_to_startup.get_autostart_status",
                        side_effect=OSError("schtasks missing")):
            findings = updater.preflight()
        f = self._finding(findings, "autostart entry")
        self.assertFalse(f.ok)
        self.assertFalse(f.blocking)


class TestInstallerPreflight(unittest.TestCase):
    """The installer runs preflight before the first byte is downloaded."""

    def _make(self, rec):
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        return updater.UpdateInstaller(
            rel,
            on_progress=rec.make("progress"), on_finished_ok=rec.make("finished_ok"),
            on_relay_needed=rec.make("relay_needed"), on_failed=rec.make("failed"))

    def test_blocker_aborts_before_downloading_anything(self):
        rec = _Recorder()
        blocked = [updater.Preflight("install dir", False, True, "not writable: /install")]
        with mock.patch.object(updater, "preflight", return_value=blocked), \
             mock.patch.object(updater, "download_and_extract") as dl, \
             mock.patch.object(updater, "apply_update") as apply_:
            self._make(rec).run()
        dl.assert_not_called()      # nothing downloaded…
        apply_.assert_not_called()  # …and nothing overwritten
        self.assertEqual(rec.names, ["failed"])
        self.assertIn("/install", rec.args_for("failed")[0][0])

    def test_temp_dir_creation_failure_reports_instead_of_dying(self):
        """mkdtemp() runs outside the download's try block; an unguarded raise
        ends the thread silently and leaves the progress dialog up forever."""
        rec = _Recorder()
        with mock.patch.object(updater, "preflight", return_value=[]), \
             mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater.tempfile, "mkdtemp",
                               side_effect=OSError("No space left on device")), \
             mock.patch.object(updater, "download_and_extract") as dl:
            self._make(rec).run()
        dl.assert_not_called()
        self.assertEqual(rec.names, ["failed"])
        self.assertIn("No space left on device", rec.args_for("failed")[0][0])

    def test_temp_dir_probe_creates_and_removes_a_directory(self):
        """The temp-dir check must create a dir: on Windows os.access() ignores
        ACLs and passes where mkdtemp() fails."""
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater.tempfile, "mkdtemp",
                               side_effect=OSError("denied")) as mkdtemp:
            findings = updater.preflight()
        mkdtemp.assert_called_once()
        tmp = next(f for f in findings if f.name == "temp dir")
        self.assertFalse(tmp.ok)
        self.assertTrue(tmp.blocking)

    def test_a_successful_apply_writes_the_release_marker(self):
        # A cloned install keeps its old .git; the marker names the release.
        rec = _Recorder()
        with tempfile.TemporaryDirectory() as root:
            with mock.patch.object(updater, "preflight", return_value=[]), \
                 mock.patch.object(updater, "get_install_root", return_value=Path(root)), \
                 mock.patch.object(updater, "download_and_extract", return_value=Path("/x")), \
                 mock.patch.object(updater, "apply_update", return_value=[]):
                self._make(rec).run()
            marker = json.loads((Path(root) / build_info.MARKER_NAME)
                                .read_text(encoding="utf-8"))
        self.assertEqual(rec.names[-1], "finished_ok")
        self.assertEqual((marker["tag"], marker["version"]), ("v1.0.0", "1.0.0"))

    def test_warning_is_surfaced_but_does_not_stop_the_update(self):
        rec = _Recorder()
        warned = [updater.Preflight("autostart entry", False, False, "none")]
        with mock.patch.object(updater, "preflight", return_value=warned), \
             mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract", return_value=Path("/extracted")), \
             mock.patch.object(updater, "apply_update", return_value=[]), \
             mock.patch.object(updater.shutil, "rmtree"), \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            self._make(rec).run()
        self.assertIn("finished_ok", rec.names)
        self.assertTrue(any("autostart entry" in a[1] for a in rec.args_for("progress")))


class TestSpawnDetached(unittest.TestCase):
    """Detaching the console is not enough inside a job object.

    A debug session can tear down its job and children; break away, and still
    spawn when the job forbids it.
    """

    def test_tries_job_breakaway_first_on_windows(self):
        with mock.patch.object(updater.sys, "platform", "win32"), \
             mock.patch.object(updater.subprocess, "Popen") as popen:
            updater.spawn_detached(["python.exe", "-m", "polyhost"])
        popen.assert_called_once()
        self.assertTrue(popen.call_args.kwargs["creationflags"]
                        & updater.WIN_CREATE_BREAKAWAY_FROM_JOB)

    def test_falls_back_when_the_job_forbids_breakaway(self):
        # CreateProcess fails with ERROR_ACCESS_DENIED when the job has no
        # JOB_OBJECT_LIMIT_BREAKAWAY_OK — spawn without the flag instead.
        with mock.patch.object(updater.sys, "platform", "win32"), \
             mock.patch.object(updater.subprocess, "Popen",
                               side_effect=[OSError(5, "Access is denied"), "proc"]) as popen:
            self.assertEqual(updater.spawn_detached(["python.exe"]), "proc")
        self.assertEqual(popen.call_count, 2)
        retry_flags = popen.call_args_list[1].kwargs["creationflags"]
        self.assertFalse(retry_flags & updater.WIN_CREATE_BREAKAWAY_FROM_JOB)
        self.assertTrue(retry_flags & updater.WIN_DETACHED_PROCESS)

    def test_posix_spawns_once_without_creationflags(self):
        with mock.patch.object(updater.sys, "platform", "linux"), \
             mock.patch.object(updater.subprocess, "Popen") as popen:
            updater.spawn_detached(["python3", "-m", "polyhost"])
        popen.assert_called_once()
        self.assertNotIn("creationflags", popen.call_args.kwargs)


class TestRelaunchExecutable(unittest.TestCase):
    """The relaunch interpreter: on Windows python.exe is swapped for
    pythonw.exe so the GUI and daemon never own a console."""

    def test_windows_prefers_pythonw(self):
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp)
            (scripts / "python.exe").write_text("")
            (scripts / "pythonw.exe").write_text("")
            with mock.patch.object(updater.sys, "platform", "win32"):
                chosen = updater.relaunch_executable(str(scripts / "python.exe"))
        self.assertEqual(Path(chosen).name, "pythonw.exe")

    def test_windows_falls_back_when_pythonw_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "python.exe"
            exe.write_text("")
            with mock.patch.object(updater.sys, "platform", "win32"):
                chosen = updater.relaunch_executable(str(exe))
        self.assertEqual(Path(chosen).name, "python.exe")

    def test_posix_keeps_the_current_interpreter(self):
        with mock.patch.object(updater.sys, "platform", "linux"):
            self.assertEqual(updater.relaunch_executable("/usr/bin/python3"),
                             "/usr/bin/python3")


class TestRelayScript(unittest.TestCase):
    """The Windows locked-file relay script is generated source — it must parse,
    and its relaunch must be detached like every other one in the chain."""

    def _write(self, platform):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch.object(updater.sys, "platform", platform):
            return updater._write_relay_script([("a.dll", "b.dll")], tmp).read_text()

    def test_script_is_valid_python(self):
        compile(self._write("win32"), "relay.py", "exec")

    def test_relaunch_is_detached(self):
        source = self._write("win32")
        flags = updater.WIN_DETACHED_PROCESS | updater.WIN_CREATE_NEW_PROCESS_GROUP
        self.assertIn(f"'creationflags': {flags}", source)
        self.assertIn("-m", source)
        self.assertIn("polyhost", source)


class TestUpdateChecker(unittest.TestCase):
    """The threaded checker maps check_latest/check_fw_latest results to callbacks.

    ``run()`` is driven synchronously, so the assertions are race-free.
    """

    def _run(self, rec, current_fw_version=None):
        checker = updater.UpdateChecker(
            current_fw_version=current_fw_version,
            on_update_available=rec.make("update_available"),
            on_fw_up_available=rec.make("fw_up_available"),
            on_host_no_update=rec.make("host_no_update"),
            on_fw_no_update=rec.make("fw_no_update"),
            on_error=rec.make("error"),
        )
        self.assertTrue(checker.daemon)
        checker.run()

    def test_host_update_available(self):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "check_latest", return_value=rel):
            self._run(rec)
        self.assertEqual(rec.names, ["update_available"])
        self.assertEqual(rec.args_for("update_available"), [(rel,)])

    def test_host_no_update(self):
        rec = _Recorder()
        with mock.patch.object(updater, "check_latest", return_value=None):
            self._run(rec)
        self.assertEqual(rec.names, ["host_no_update"])

    def test_host_error_then_no_update(self):
        # On failure the error callback fires first, then host_no_update — the
        # ordering callers rely on to distinguish "error" from "no newer version".
        rec = _Recorder()
        with mock.patch.object(updater, "check_latest",
                               side_effect=updater.UpdateCheckError("boom")):
            self._run(rec)
        self.assertEqual(rec.names, ["error", "host_no_update"])
        self.assertEqual(rec.args_for("error"), [("boom",)])

    def test_firmware_checked_only_when_version_given(self):
        rec = _Recorder()
        with mock.patch.object(updater, "check_latest", return_value=None), \
             mock.patch.object(updater, "check_fw_latest") as mock_fw:
            self._run(rec)  # no current_fw_version
        mock_fw.assert_not_called()
        self.assertEqual(rec.names, ["host_no_update"])

    def test_firmware_update_available(self):
        rec = _Recorder()
        fw = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                     "bin", "uf2", "html", "")
        with mock.patch.object(updater, "check_latest", return_value=None), \
             mock.patch.object(updater, "check_fw_latest", return_value=fw):
            self._run(rec, current_fw_version="0.8.0")
        self.assertEqual(rec.names, ["host_no_update", "fw_up_available"])
        self.assertEqual(rec.args_for("fw_up_available"), [(fw,)])

    def test_firmware_no_update(self):
        rec = _Recorder()
        with mock.patch.object(updater, "check_latest", return_value=None), \
             mock.patch.object(updater, "check_fw_latest", return_value=None):
            self._run(rec, current_fw_version="0.8.0")
        self.assertEqual(rec.names, ["host_no_update", "fw_no_update"])
        # Genuinely up to date -> no explanatory payload.
        self.assertEqual(rec.args_for("fw_no_update"), [(None,)])

    def test_firmware_blocked_release_rides_no_update_with_payload(self):
        # FwUpBlocked is TRUTHY, so a truthiness dispatch would route it to
        # fw_up_available and offer a flash with no .bin to download.
        rec = _Recorder()
        blocked = updater.FwUpBlocked("PolyKybd-fw-v0.9.82", "0.9.82", "https://example/rel",
                                      "no_bin_asset")
        with mock.patch.object(updater, "check_latest", return_value=None), \
             mock.patch.object(updater, "check_fw_latest", return_value=blocked):
            self._run(rec, current_fw_version="0.9.75")
        self.assertEqual(rec.names, ["host_no_update", "fw_no_update"])
        self.assertEqual(rec.args_for("fw_no_update"), [(blocked,)])

    def test_a_failed_firmware_check_does_not_report_no_update(self):
        # The host drops the release it holds on fw_no_update.
        for error in (updater.UpdateCheckError("offline"), ValueError("crash")):
            rec = _Recorder()
            with mock.patch.object(updater, "check_latest", return_value=None), \
                 mock.patch.object(updater, "check_fw_latest", side_effect=error):
                self._run(rec, current_fw_version="0.8.0")
            self.assertEqual(rec.names, ["host_no_update", "error"])

    def test_none_callbacks_are_skipped(self):
        # A checker with no callbacks wired up must not raise.
        with mock.patch.object(updater, "check_latest", return_value=None):
            updater.UpdateChecker().run()


class TestUpdateInstaller(unittest.TestCase):

    def _make(self, release, rec):
        inst = updater.UpdateInstaller(
            release,
            on_progress=rec.make("progress"),
            on_finished_ok=rec.make("finished_ok"),
            on_relay_needed=rec.make("relay_needed"),
            on_failed=rec.make("failed"),
        )
        # NON-daemon by design: apply_update() rewrites the install tree + runs
        # pip; the process must not exit and kill it mid-install.
        self.assertFalse(inst.daemon)
        return inst

    def test_finished_ok_when_no_locked_files(self):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract", return_value=Path("/extracted")), \
             mock.patch.object(updater, "apply_update", return_value=[]), \
             mock.patch.object(updater.shutil, "rmtree"), \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            self._make(rel, rec).run()
        self.assertIn("finished_ok", rec.names)
        self.assertNotIn("relay_needed", rec.names)
        self.assertNotIn("failed", rec.names)

    def _installed(self, latest, with_newer=True):
        """Run an install of 1.0.0 while GitHub answers ``latest``. Returns the
        downloaded URL, the on_newer releases, and the check mock."""
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url-1.0.0", "html", "")
        newer = []
        with mock.patch.object(updater, "check_latest", side_effect=[latest]) as check, \
             mock.patch.object(updater, "preflight", return_value=[]), \
             mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract",
                               return_value=Path("/extracted")) as dl, \
             mock.patch.object(updater, "apply_update", return_value=[]), \
             mock.patch.object(updater.build_info, "write_release_marker") as marker, \
             mock.patch.object(updater.shutil, "rmtree"), \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            updater.UpdateInstaller(
                rel, on_newer=newer.append if with_newer else None).run()
        url = dl.call_args.args[0]
        self.assertEqual(f"url-{marker.call_args.args[2]}", url)   # marker matches
        return url, newer, check

    def test_a_release_published_while_the_dialog_was_open_is_installed(self):
        latest = updater.ReleaseInfo("v1.1.0", "1.1.0", "url-1.1.0", "html", "")
        url, newer, _check = self._installed(latest)
        self.assertEqual(url, "url-1.1.0")
        self.assertEqual(newer, [latest])

    def test_the_accepted_release_is_installed_when_nothing_changed(self):
        same = updater.ReleaseInfo("v1.0.0", "1.0.0", "url-1.0.0", "html", "")
        for answer in (same, None, updater.UpdateCheckError("offline")):
            url, newer, _check = self._installed(answer)
            self.assertEqual((url, newer), ("url-1.0.0", []))

    def test_without_on_newer_the_release_is_not_resolved_again(self):
        _url, _newer, check = self._installed(None, with_newer=False)
        check.assert_not_called()

    def test_relay_needed_when_locked_files(self):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract", return_value=Path("/extracted")), \
             mock.patch.object(updater, "apply_update", return_value=[("a", "b")]), \
             mock.patch.object(updater, "_write_relay_script", return_value=Path("/tmp/x/relay.py")), \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            self._make(rel, rec).run()
        self.assertIn("relay_needed", rec.names)
        self.assertNotIn("finished_ok", rec.names)
        self.assertEqual(rec.args_for("relay_needed"), [("/tmp/x/relay.py",)])

    def test_failed_when_install_dir_not_writable(self):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "get_install_root",
                               side_effect=updater.NotWritableError("/install")):
            self._make(rel, rec).run()
        self.assertEqual(rec.names, ["failed"])
        self.assertIn("/install", rec.args_for("failed")[0][0])

    def test_failed_on_download_error(self):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract",
                               side_effect=RuntimeError("net down")), \
             mock.patch.object(updater.shutil, "rmtree"), \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            self._make(rel, rec).run()
        self.assertIn("failed", rec.names)
        self.assertEqual(rec.args_for("failed"), [("net down",)])

    def _fail_with(self, error):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract", return_value=Path("/extracted")), \
             mock.patch.object(updater, "apply_update", side_effect=error), \
             mock.patch.object(updater.shutil, "rmtree") as rmtree, \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            self._make(rel, rec).run()
        self.assertEqual(rec.names[-1], "failed")
        self.assertNotIn("relay_needed", rec.names)
        return rmtree

    def test_a_pip_failure_with_copy_steps_keeps_the_download(self):
        # The Copy-Item steps read the in-use files out of this directory.
        rmtree = self._fail_with(updater.PipInstallError("m", keeps_sources=True))
        self.assertNotIn(mock.call(Path("/tmp/x"), ignore_errors=True), rmtree.call_args_list)

    def test_run_names_its_temp_dir_for_the_cleanup_step(self):
        rec = _Recorder()
        rel = updater.ReleaseInfo("v1.0.0", "1.0.0", "url", "html", "")
        with mock.patch.object(updater, "get_install_root", return_value=Path("/install")), \
             mock.patch.object(updater, "download_and_extract", return_value=Path("/extracted")), \
             mock.patch.object(updater, "apply_update", return_value=[]) as apply, \
             mock.patch.object(updater.shutil, "rmtree"), \
             mock.patch.object(updater.tempfile, "mkdtemp", return_value="/tmp/x"):
            self._make(rel, rec).run()
        self.assertEqual(apply.call_args.kwargs["download_dir"], Path("/tmp/x"))

    def test_a_pip_failure_without_copy_steps_cleans_up(self):
        rmtree = self._fail_with(updater.PipInstallError("m"))
        # (The preflight probe also gets an rmtree; this is the install's.)
        self.assertIn(mock.call(Path("/tmp/x"), ignore_errors=True), rmtree.call_args_list)


class _NamedFile:
    """A real file handle with a writable ``name`` (the downloader reads tmp.name)."""

    def __init__(self, fh, name):
        self._fh = fh
        self.name = name

    def write(self, data):
        return self._fh.write(data)


class TestFwUpDownloaderAsksAgain(unittest.TestCase):
    """The firmware dialog can stay open for hours: check again before the download."""

    OLD = updater.FwUpReleaseInfo("fw-1.1.0", "1.1.0", "https://x/old.bin", "", "", "")
    NEW = updater.FwUpReleaseInfo("fw-1.2.0", "1.2.0", "https://x/new.bin", "", "", "")

    def _run(self, latest, cancel=False):
        events, flag = [], [False]

        def check(version):
            self.assertEqual(version, "1.0.0")
            flag[0] = cancel
            if isinstance(latest, Exception):
                raise latest
            return latest
        with mock.patch.object(updater, "check_fw_latest", side_effect=check), \
             mock.patch.object(updater.requests, "get",
                               side_effect=OSError("stop here")) as get, \
             self.assertLogs(updater.log, "INFO"):
            updater.FwUpDownloader(
                self.OLD, cancel_flag=flag, current_fw_version="1.0.0",
                on_finished=lambda ok, _err, _path: events.append(("finished", ok)),
                on_newer=lambda rel: events.append(("newer", rel))).run()
        return events, [c.args[0] for c in get.call_args_list]

    def test_a_newer_release_is_reported_and_nothing_is_downloaded(self):
        self.assertEqual(self._run(self.NEW), ([("newer", self.NEW)], []))

    def test_the_accepted_release_is_downloaded_otherwise(self):
        for latest in (self.OLD, None, updater.UpdateCheckError("offline"),
                       updater.FwUpBlocked("fw-1.2.0", "1.2.0", "", "")):
            with self.subTest(latest=latest):
                self.assertEqual(self._run(latest),
                                 ([("finished", False)], [self.OLD.bin_url]))

    def test_cancel_during_the_check(self):
        self.assertEqual(self._run(self.NEW, cancel=True), ([("finished", False)], []))


class TestFwUpDownloader(unittest.TestCase):

    @staticmethod
    def _stream_response(chunks, total):
        ctx = mock.MagicMock()
        resp = ctx.__enter__.return_value
        resp.iter_content.return_value = chunks
        resp.headers = {"Content-Length": str(total)} if total else {}
        resp.raise_for_status.return_value = None
        return ctx

    def test_finished_ok_writes_bin(self):
        rec = _Recorder()
        rel = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                      "https://example.com/fw.bin", "", "html", "")
        dl = updater.FwUpDownloader(
            rel,
            on_progress=rec.make("progress"),
            on_finished=rec.make("finished"),
        )
        self.assertTrue(dl.daemon)
        with tempfile.TemporaryDirectory() as td:
            ctx = self._stream_response([b"abc", b"def"], total=6)
            bin_path = Path(td) / "fw.bin"
            raw = open(bin_path, "wb")
            fh = _NamedFile(raw, str(bin_path))
            with mock.patch.object(updater.requests, "get", return_value=ctx), \
                 mock.patch.object(updater.tempfile, "NamedTemporaryFile") as mock_ntf:
                mock_ntf.return_value.__enter__.return_value = fh
                try:
                    dl.run()
                finally:
                    raw.close()
            written = bin_path.read_bytes()
        self.assertEqual(rec.args_for("finished"), [(True, "", str(bin_path))])
        self.assertEqual(written, b"abcdef")
        # progress reported at least once (Connecting + per-chunk).
        self.assertGreaterEqual(len(rec.args_for("progress")), 1)

    def test_finished_failure_unlinks_partial(self):
        rec = _Recorder()
        rel = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                      "https://example.com/fw.bin", "", "html", "")
        dl = updater.FwUpDownloader(
            rel,
            on_progress=rec.make("progress"),
            on_finished=rec.make("finished"),
        )
        with tempfile.TemporaryDirectory() as td:
            bin_path = Path(td) / "fw.bin"
            raw = open(bin_path, "wb")
            fh = _NamedFile(raw, str(bin_path))
            with mock.patch.object(updater.requests, "get",
                                   side_effect=requests.ConnectionError("nope")), \
                 mock.patch.object(updater.tempfile, "NamedTemporaryFile") as mock_ntf:
                mock_ntf.return_value.__enter__.return_value = fh
                try:
                    dl.run()
                finally:
                    raw.close()
            ok, err, path = rec.args_for("finished")[0]
            self.assertFalse(ok)
            self.assertEqual(path, "")
            self.assertIn("nope", err)
            self.assertFalse(bin_path.exists(), "partial download must be unlinked")

    def test_cancel_aborts_and_unlinks(self):
        # Cancel before the first chunk: aborts, removes the temp file, finishes
        # not-ok without an error.
        rec = _Recorder()
        rel = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                      "https://example.com/fw.bin", "", "html", "")
        cancel = [True]
        dl = updater.FwUpDownloader(
            rel,
            on_progress=rec.make("progress"),
            on_finished=rec.make("finished"),
            cancel_flag=cancel,
        )
        with tempfile.TemporaryDirectory() as td:
            ctx = self._stream_response([b"abc", b"def"], total=6)
            bin_path = Path(td) / "fw.bin"
            raw = open(bin_path, "wb")
            fh = _NamedFile(raw, str(bin_path))
            with mock.patch.object(updater.requests, "get", return_value=ctx), \
                 mock.patch.object(updater.tempfile, "NamedTemporaryFile") as mock_ntf:
                mock_ntf.return_value.__enter__.return_value = fh
                try:
                    dl.run()
                finally:
                    raw.close()
            ok, err, path = rec.args_for("finished")[0]
            self.assertFalse(ok)
            self.assertEqual(path, "")
            self.assertIn("cancel", err.lower())
            self.assertFalse(bin_path.exists(), "cancelled download must be unlinked")

    # -- detached signature -------------------------------------------------
    # hid_fw_up finds the signature only at <bin>.sig, so download both files or
    # neither; without it enforcing firmware asks for physical confirmation.

    def _run_with_sig(self, td, sig_response, sig_url="https://example.com/fw.bin.sig"):
        """Drive a full download whose image succeeds; return (recorder, bin_path).

        ``sig_response`` is a mock response context or an exception to raise."""
        rec = _Recorder()
        rel = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                      "https://example.com/fw.bin", "", "html", "",
                                      "", "", sig_url)
        dl = updater.FwUpDownloader(rel, on_progress=rec.make("progress"),
                                    on_finished=rec.make("finished"))
        bin_ctx = self._stream_response([b"abc", b"def"], total=6)
        bin_path = Path(td) / "fw.bin"
        raw = open(bin_path, "wb")
        fh = _NamedFile(raw, str(bin_path))

        # requests.get is called twice: image (streamed) then signature.
        calls = []

        def fake_get(url, **kw):
            calls.append(url)
            if url.endswith(".sig"):
                resp = (sig_response.pop(0) if isinstance(sig_response, list)
                        else sig_response)
                if isinstance(resp, Exception):
                    raise resp
                return resp
            return bin_ctx

        with mock.patch.object(updater.requests, "get", side_effect=fake_get), \
             mock.patch.object(updater, "SIG_RETRY_DELAYS",
                               (0.0,) * len(updater.SIG_RETRY_DELAYS)), \
             mock.patch.object(updater.tempfile, "NamedTemporaryFile") as mock_ntf:
            mock_ntf.return_value.__enter__.return_value = fh
            try:
                dl.run()
            finally:
                raw.close()
        return rec, bin_path, calls

    @staticmethod
    def _sig_response(content):
        ctx = mock.MagicMock()
        resp = ctx.__enter__.return_value
        resp.content = content
        resp.raise_for_status.return_value = None
        return ctx

    def test_signature_downloaded_beside_the_bin(self):
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, calls = self._run_with_sig(
                td, self._sig_response(b"\x5a" * 64))
            sig_path = Path(str(bin_path) + ".sig")
            self.assertTrue(sig_path.exists(),
                            "signature must land at <bin>.sig, where hid_fw_up looks")
            self.assertEqual(sig_path.read_bytes(), b"\x5a" * 64)
        self.assertEqual(rec.args_for("finished"), [(True, "", str(bin_path))])
        self.assertEqual(len(calls), 2)

    def test_signature_failure_fails_the_whole_download(self):
        # Silently flashing the unsigned image instead would hand the user a
        # keyboard waiting for a keypress they were never told about.
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, _ = self._run_with_sig(
                td, requests.ConnectionError("nope"))
            ok, err, path = rec.args_for("finished")[0]
            self.assertFalse(ok)
            self.assertEqual(path, "")
            self.assertIn("nope", err)
            self.assertFalse(bin_path.exists(), "the .bin must go with the failed .sig")

    def test_signature_timeout_is_retried(self):
        # Field 2026-11-05: one read timeout on the .sig threw away a good
        # image; the user's manual retry then worked. Retry it here instead.
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, calls = self._run_with_sig(
                td, [requests.ReadTimeout("Read timed out."),
                     self._sig_response(b"\x5a" * 64)])
            self.assertEqual(rec.args_for("finished"), [(True, "", str(bin_path))])
            self.assertEqual(Path(str(bin_path) + ".sig").read_bytes(), b"\x5a" * 64)
        self.assertEqual(sum(u.endswith(".sig") for u in calls), 2)

    def test_the_field_outage_of_2026_11_09_is_ridden_out(self):
        """A read timeout, then two 504s within 4 s: the old (1 s, 3 s) delays
        gave up, and a manual retry 1.5 min later worked."""
        def gateway_timeout():
            return requests.HTTPError("504 Server Error: Gateway Time-out",
                                      response=mock.MagicMock(status_code=504))
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, calls = self._run_with_sig(
                td, [requests.ReadTimeout("Read timed out."), gateway_timeout(),
                     gateway_timeout(), self._sig_response(b"\x5a" * 64)])
            self.assertEqual(rec.args_for("finished"), [(True, "", str(bin_path))])
        self.assertEqual(sum(u.endswith(".sig") for u in calls), 4)
        msgs = [str(msg) for _pct, msg in rec.args_for("progress")]
        total = len(updater.SIG_RETRY_DELAYS) + 1
        retries = [m for m in msgs if "trying again" in m]
        self.assertEqual(len(retries), 3, "the dialog says each retry")
        self.assertIn(f"(attempt 2 of {total})", retries[0])
        # After each wait the countdown is replaced before the next request.
        attempts = [m for m in msgs if m.startswith("Downloading signature (attempt")]
        self.assertEqual(attempts, [f"Downloading signature (attempt {n} of {total})…"
                                    for n in (2, 3, 4)])
        self.assertNotIn("GitHub", " ".join(retries), "a timeout may be the local network")

    def test_the_retries_wait_about_a_minute(self):
        self.assertGreaterEqual(sum(updater.SIG_RETRY_DELAYS), 60)

    def test_signature_gives_up_after_the_last_retry(self):
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, calls = self._run_with_sig(
                td, requests.ReadTimeout("Read timed out."))
            ok, err, _path = rec.args_for("finished")[0]
            self.assertFalse(ok)
            self.assertIn("Read timed out", err)
            self.assertFalse(bin_path.exists())
        self.assertEqual(sum(u.endswith(".sig") for u in calls),
                         len(updater.SIG_RETRY_DELAYS) + 1)

    def test_signature_404_is_not_retried(self):
        resp = mock.MagicMock(status_code=404)
        with tempfile.TemporaryDirectory() as td:
            rec, _bin, calls = self._run_with_sig(
                td, requests.HTTPError("404 Not Found", response=resp))
            self.assertFalse(rec.args_for("finished")[0][0])
        self.assertEqual(sum(u.endswith(".sig") for u in calls), 1)

    def test_cancel_during_signature_retry_wait(self):
        rec = _Recorder()
        rel = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                      "https://example.com/fw.bin", "", "html", "",
                                      "", "", "https://example.com/fw.bin.sig")
        cancel = [False]
        dl = updater.FwUpDownloader(rel, on_finished=rec.make("finished"),
                                    cancel_flag=cancel)

        def failing_fetch(_url, _path):
            cancel[0] = True          # the user presses Cancel during the wait
            raise requests.ReadTimeout("slow")

        with mock.patch.object(dl, "_fetch_signature", side_effect=failing_fetch) as fetch, \
             mock.patch.object(updater, "SIG_RETRY_DELAYS", (5.0, 5.0)):
            with self.assertRaises(updater._DownloadCancelled):
                dl._fetch_signature_with_retry("u", "p")
        self.assertEqual(fetch.call_count, 1)

    def test_cancel_during_the_attempt_message_starts_no_request(self):
        cancel = [False]
        rel = updater.FwUpReleaseInfo("PolyKybd-fw-v0.9.0", "0.9.0",
                                      "https://example.com/fw.bin", "", "html", "",
                                      "", "", "https://example.com/fw.bin.sig")

        def on_progress(_pct, msg):
            if str(msg).startswith("Downloading signature (attempt"):
                cancel[0] = True          # Cancel pressed as the next attempt is announced
        dl = updater.FwUpDownloader(rel, on_progress=on_progress, cancel_flag=cancel)
        with mock.patch.object(dl, "_fetch_signature",
                               side_effect=requests.ReadTimeout("slow")) as fetch, \
             mock.patch.object(updater, "SIG_RETRY_DELAYS", (0.0, 0.0)):
            with self.assertRaises(updater._DownloadCancelled):
                dl._fetch_signature_with_retry("u", "p")
        self.assertEqual(fetch.call_count, 1)

    def test_wrong_length_signature_rejected(self):
        # A 404 page or truncated read must not be written out as a "signature".
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, _ = self._run_with_sig(
                td, self._sig_response(b"<!DOCTYPE html>"))
            ok, err, _path = rec.args_for("finished")[0]
            self.assertFalse(ok)
            self.assertIn("15 bytes", err)
            self.assertFalse(Path(str(bin_path) + ".sig").exists())
            self.assertFalse(bin_path.exists())

    def test_release_without_sig_url_still_flashes(self):
        # An unsigned build (CI without the signing secret) is still flashable —
        # the keyboard just asks for the on-key confirmation.
        with tempfile.TemporaryDirectory() as td:
            rec, bin_path, calls = self._run_with_sig(
                td, self._sig_response(b""), sig_url="")
            self.assertEqual(rec.args_for("finished"), [(True, "", str(bin_path))])
            self.assertEqual(calls, ["https://example.com/fw.bin"],
                             "no sig_url means no second request")
            self.assertFalse(Path(str(bin_path) + ".sig").exists())


class TestDiscardFwDownload(unittest.TestCase):

    def test_removes_bin_and_sig(self):
        with tempfile.TemporaryDirectory() as td:
            b = Path(td) / "fw.bin"
            s = Path(td) / "fw.bin.sig"
            b.write_bytes(b"x")
            s.write_bytes(b"y")
            updater.discard_fw_download(str(b))
            self.assertFalse(b.exists())
            self.assertFalse(s.exists(), "the .sig must not outlive its .bin")

    def test_tolerates_missing_files_and_empty_path(self):
        with tempfile.TemporaryDirectory() as td:
            updater.discard_fw_download(str(Path(td) / "gone.bin"))  # no .sig either
            updater.discard_fw_download("")


class TestSkippedReleaseNotes(unittest.TestCase):
    """A jump over several releases shows the notes of every one of them."""

    def setUp(self):
        load_p = mock.patch.object(updater, "_load_etag_cache", return_value={})
        save_p = mock.patch.object(updater, "_save_etag_cache")
        self.mock_load = load_p.start()
        save_p.start()
        self.addCleanup(load_p.stop)
        self.addCleanup(save_p.stop)

    @staticmethod
    def _rel(version, body, draft=False, prerelease=False):
        return {"tag_name": f"PolyKybd-fw-v{version}", "name": f"PolyKybd v{version}",
                "body": body, "draft": draft, "prerelease": prerelease}

    def _serve(self, latest, pages):
        """requests.get stand-in: releases/latest -> ``latest``, the list -> ``pages``."""
        calls = []

        def get(url, params=None, **_kw):
            calls.append((url, dict(params or {})))
            if url.endswith("/releases/latest"):
                return _make_response(200, latest, {"ETag": '"e"'})
            page = (params or {}).get("page", 1)
            return _make_response(200, pages[page - 1] if page <= len(pages) else [])
        return get, calls

    def _latest_fw(self):
        payload = _fw_release_json("PolyKybd-fw-v1.11.3")
        payload["name"] = "PolyKybd v1.11.3"
        payload["body"] = "tap-hold timing"
        return payload

    def test_notes_of_every_skipped_release_newest_first(self):
        page = [self._rel("1.11.3", "tap-hold timing"),
                self._rel("1.11.2", "search on Shift"),
                self._rel("1.11.1", "rc", prerelease=True),
                self._rel("1.11.0", "emoji search"),
                self._rel("1.10.2", "icon library")]
        get, _calls = self._serve(self._latest_fw(), [page])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.10.2")
        # The name stays the newest release's: the installer writes it into the
        # release marker. Only the dialog heading drops it.
        self.assertEqual(release.name, "PolyKybd v1.11.3")
        self.assertEqual(release.notes_releases, 3)
        self.assertEqual(updater.dialog_release_name(release), "")
        self.assertEqual(release.notes,
                         "# PolyKybd v1.11.3\n\n*June 5, 2026*\n\ntap-hold timing\n\n---\n\n"
                         "# PolyKybd v1.11.2\n\nsearch on Shift\n\n---\n\n"
                         "# PolyKybd v1.11.0\n\nemoji search")

    def test_each_section_names_its_release_date(self):
        latest = self._latest_fw()
        latest["published_at"] = "2026-11-17T15:00:00Z"
        page = [self._rel("1.11.3", "tap-hold timing"),
                dict(self._rel("1.11.2", "search"), published_at="2026-11-02T08:00:00Z"),
                dict(self._rel("1.11.0", ""), published_at="not a date")]
        get, _calls = self._serve(latest, [page])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.10.2")
        # The newest release's date comes from releases/latest; a release with
        # no readable date and no notes keeps only its title.
        self.assertEqual(release.notes,
                         "# PolyKybd v1.11.3\n\n*November 17, 2026*\n\ntap-hold timing\n\n---\n\n"
                         "# PolyKybd v1.11.2\n\n*November 2, 2026*\n\nsearch\n\n---\n\n"
                         "# PolyKybd v1.11.0")

    def test_one_release_ahead_keeps_its_own_name_and_notes(self):
        page = [self._rel("1.11.3", "tap-hold timing"), self._rel("1.11.2", "x")]
        get, _calls = self._serve(self._latest_fw(), [page])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.11.2")
        self.assertEqual(release.name, "PolyKybd v1.11.3")
        self.assertEqual(release.notes, "tap-hold timing")
        self.assertEqual(release.notes_releases, 1)
        self.assertEqual(updater.dialog_release_name(release), "PolyKybd v1.11.3")

    def test_reads_further_pages_until_it_reaches_the_current_version(self):
        full = [self._rel(f"1.{i}.0", f"n{i}") for i in range(200, 100, -1)]
        self.assertEqual(len(full), updater._RELEASES_PAGE)
        page2 = [self._rel("1.100.0", "n100"), self._rel("1.99.0", "n99")]
        latest = _fw_release_json("PolyKybd-fw-v1.201.0")
        get, calls = self._serve(latest, [full, page2])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.99.0")
        self.assertIn("# PolyKybd v1.100.0", release.notes)
        self.assertNotIn("v1.99.0", release.notes)
        self.assertEqual([c[1].get("page") for c in calls if "page" in c[1]], [1, 2])

    def test_a_failed_list_falls_back_to_the_latest_notes(self):
        def get(url, params=None, **_kw):
            if url.endswith("/releases/latest"):
                return _make_response(200, self._latest_fw(), {"ETag": '"e"'})
            return _make_response(403)
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.10.2")
        self.assertEqual(release.notes, "tap-hold timing")
        self.assertEqual(release.bin_url, "https://example.com/fw.bin")

    def test_recovery_lookup_does_not_read_the_list(self):
        get, calls = self._serve(self._latest_fw(), [[]])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            updater.check_fw_latest("0", skipped_notes=False)
        self.assertEqual([c[0] for c in calls], [updater.GITHUB_FW_API])

    def test_cached_firmware_release_also_gets_the_skipped_notes(self):
        self.mock_load.return_value = {"fw": {
            "etag": '"e"', "tag": "PolyKybd-fw-v1.11.3", "version": "1.11.3",
            "bin_url": "https://example.com/fw.bin", "uf2_url": "", "sig_url": "",
            "name": "PolyKybd v1.11.3", "notes": "tap-hold timing"}}
        page = [self._rel("1.11.3", "tap-hold timing"), self._rel("1.11.2", "search"),
                self._rel("1.11.0", "emoji")]

        def get(url, params=None, **_kw):
            if url.endswith("/releases/latest"):
                return _make_response(304)
            return _make_response(200, page)
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.11.0")
        self.assertEqual(release.notes,
                         "# PolyKybd v1.11.3\n\ntap-hold timing\n\n---\n\n"
                         "# PolyKybd v1.11.2\n\nsearch")

    def test_an_old_release_created_late_does_not_stop_the_paging(self):
        # The list is ordered by creation date. A 1.0.5 published after 1.50.0
        # sits on page 1 among newer releases; page 2 must still be read.
        full = [self._rel(f"1.{i}.0", f"n{i}") for i in range(149, 50, -1)]
        full.insert(3, self._rel("1.0.5", "old line"))
        self.assertEqual(len(full), updater._RELEASES_PAGE)
        page2 = [self._rel("1.50.0", "n50"), self._rel("1.49.0", "n49")]
        get, _calls = self._serve(_fw_release_json("PolyKybd-fw-v1.150.0"), [full, page2])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.49.0")
        self.assertIn("# PolyKybd v1.50.0", release.notes)
        self.assertNotIn("old line", release.notes)

    def test_a_malformed_entry_falls_back_instead_of_failing_the_check(self):
        get, _calls = self._serve(self._latest_fw(),
                                  [[self._rel("1.11.2", "x"), "not an object"]])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.10.2")
        self.assertEqual(release.notes, "tap-hold timing")
        self.assertEqual(release.notes_releases, 1)

    def test_a_release_listed_twice_appears_once(self):
        # A release published between two page requests shifts the list, so
        # one release can come back on both pages.
        page1 = [self._rel(f"1.{i}.0", f"n{i}") for i in range(200, 100, -1)]
        page2 = [self._rel("1.101.0", "n101"), self._rel("1.100.0", "n100")]
        get, _calls = self._serve(_fw_release_json("PolyKybd-fw-v1.201.0"), [page1, page2])
        with mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_fw_latest("1.99.0")
        self.assertEqual(release.notes.count("# PolyKybd v1.101.0\n"), 1)
        self.assertEqual(release.notes_releases, 102)

    def test_dialog_name_for_a_release_without_the_count_field(self):
        # A positional construction from older code, or a RemoteCore payload,
        # has no notes_releases and keeps its name.
        release = updater.ReleaseInfo("v1", "1", "t", "h", "", "Title", "notes")
        self.assertEqual(updater.dialog_release_name(release), "Title")
        self.assertEqual(updater.dialog_release_name(object()), "")

    def test_host_update_gets_the_skipped_notes(self):
        latest = {"tag_name": "v1.21.4", "tarball_url": "t", "name": "v1.21.4",
                  "body": "four"}
        page = [{"tag_name": "v1.21.4", "name": "v1.21.4", "body": "four"},
                {"tag_name": "v1.21.3", "name": "", "body": "three"},
                {"tag_name": "v1.21.2", "name": "v1.21.2", "body": "two"}]
        get, calls = self._serve(latest, [page])
        get_latest = get

        def get(url, params=None, **kw):
            if url == updater.GITHUB_API:
                return _make_response(200, latest, {"ETag": '"e"'})
            return get_latest(url, params=params, **kw)
        with mock.patch.object(updater, "__version__", "1.21.2"), \
             mock.patch.object(updater.requests, "get", side_effect=get):
            release = updater.check_latest()
        self.assertEqual(release.notes, "# v1.21.4\n\nfour\n\n---\n\n# v1.21.3\n\nthree")
        self.assertEqual(release.name, "v1.21.4")
        self.assertEqual(release.notes_releases, 2)
        self.assertIn(updater._RELEASES_API.format(repo=updater.HOST_REPO),
                      [c[0] for c in calls])


if __name__ == "__main__":
    unittest.main()
