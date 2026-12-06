"""The integrity checks on downloaded files (services/updater.py,
services/wincompose_install.py; docs/update-integrity.md).

`requests.get` is the only thing replaced: `_FakeGitHub` answers the release
API and the file URLs from a table, so the real lookup, hashing and clean-up
code runs.
"""
import gzip
import hashlib
import io
import json
import os
import shutil
import struct
import tarfile
import tempfile
import unittest
import unittest.mock as mock
import zlib
from pathlib import Path

import requests

from polyhost import i18n
from polyhost.services import updater
from polyhost.services import wincompose_install as wc


class _Response:
    """What the code under test reads from a `requests` response."""

    def __init__(self, status=200, body=b"", content_length=None, payload=None):
        self.status_code = status
        self._body = body
        self._payload = payload
        self.headers = {} if content_length is None else {"Content-Length": str(content_length)}
        self.read_error = None      # raised when the body is read

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return json.loads(json.dumps(self._payload))

    @property
    def content(self):
        if self.read_error is not None:
            raise self.read_error
        return self._body

    def iter_content(self, chunk_size):
        for i in range(0, len(self._body), 1000):
            yield self._body[i:i + 1000]


class _FakeGitHub:
    """`requests.get` stand-in: a URL -> response table, and the URLs asked for."""

    def __init__(self):
        self.routes = {}
        self.asked = []

    def release(self, repo, tag, assets, status=200):
        """Register the release API answer. `assets` is {name: digest or None}."""
        payload = {"tag_name": tag, "assets": [
            {"name": n, **({} if d is None else {"digest": d})} for n, d in assets.items()]}
        self.routes[f"https://api.github.com/repos/{repo}/releases/tags/{tag}"] = \
            _Response(status, payload=payload if status == 200 else None)

    def file(self, url, body, content_length="actual"):
        length = len(body) if content_length == "actual" else content_length
        self.routes[url] = _Response(body=body, content_length=length)

    def get(self, url, **kwargs):
        self.asked.append(url)
        if url not in self.routes:
            raise requests.ConnectionError(f"no route to {url}")
        response = self.routes[url]
        # As `requests` does: without stream=True the body is read inside get(),
        # so a body that cannot be read raises here and not at `.content`.
        if response.read_error is not None and not kwargs.get("stream"):
            raise response.read_error
        return response

    def patch(self):
        # updater and wincompose_install both call the one `requests.get`.
        return mock.patch.object(requests, "get", self.get)


def _sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class ReleaseAssetDigestsTest(unittest.TestCase):

    def test_reads_the_sha256_of_each_asset_that_has_one(self):
        gh = _FakeGitHub()
        gh.release("o/r", "v1", {"new.exe": "sha256:" + "AB" * 32, "old.exe": None})
        with gh.patch():
            self.assertEqual(updater.release_asset_digests("o/r", "v1"), {"new.exe": "ab" * 32})

    def test_a_digest_that_is_not_a_sha256_counts_as_none(self):
        gh = _FakeGitHub()
        gh.release("o/r", "v1", {"a": "sha512:" + "ab" * 64, "b": "sha256:abc", "c": "",
                                 "d": "sha256:" + "zz" * 32, "e": 7})
        with gh.patch():
            self.assertEqual(updater.release_asset_digests("o/r", "v1"), {})

    def test_a_failed_lookup_is_an_empty_result_not_an_exception(self):
        gh = _FakeGitHub()
        gh.release("o/r", "limited", {}, status=403)          # the anonymous rate limit
        gh.routes["https://api.github.com/repos/o/r/releases/tags/html"] = _Response(body=b"<html>")
        gh.routes["https://api.github.com/repos/o/r/releases/tags/list"] = _Response(payload=[1, 2])
        gh.routes["https://api.github.com/repos/o/r/releases/tags/noassets"] = _Response(payload={})
        with gh.patch():
            for tag in ("limited", "html", "list", "noassets", "offline"):
                self.assertEqual(updater.release_asset_digests("o/r", tag), {}, tag)

    def test_published_sha256_says_in_the_log_when_there_is_none(self):
        gh = _FakeGitHub()
        gh.release("o/r", "v1", {"old.exe": None})
        with gh.patch(), self.assertLogs(updater.log, level="WARNING") as cm:
            self.assertIsNone(updater.published_sha256("o/r", "v1", "old.exe"))
        self.assertIn("no SHA-256 for old.exe", cm.output[0])


class CheckFunctionsTest(unittest.TestCase):

    def test_a_match_is_true_and_no_digest_is_false(self):
        self.assertTrue(updater.check_sha256("AB" * 32, "ab" * 32, "f"))
        self.assertFalse(updater.check_sha256("ab" * 32, None, "f"))

    def test_a_mismatch_raises_and_logs_both_checksums(self):
        with self.assertLogs(updater.log, level="ERROR") as cm:
            with self.assertRaises(updater.DownloadIntegrityError) as raised:
                updater.check_sha256("11" * 32, "22" * 32, "setup.exe")
        self.assertEqual(str(raised.exception),
                         updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name="setup.exe"))
        self.assertIn("11" * 32, cm.output[0])
        self.assertIn("22" * 32, cm.output[0])

    def test_the_length_is_checked_only_when_it_was_announced(self):
        updater.check_complete(10, 10, "f")
        updater.check_complete(10, 0, "f")
        for written in (9, 11):
            with self.assertLogs(updater.log, level="ERROR"):
                with self.assertRaises(updater.DownloadIntegrityError) as raised:
                    updater.check_complete(written, 10, "f")
            self.assertEqual(str(raised.exception),
                             updater.MSG_DOWNLOAD_INCOMPLETE.format(name="f"))

    def test_both_messages_are_translated_by_the_dialogs(self):
        for template in (updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH, updater.MSG_DOWNLOAD_INCOMPLETE):
            self.assertIn(template, i18n._MESSAGE_TEMPLATES)
        self.addCleanup(i18n.install, i18n.current_language())
        i18n.install("de")
        shown = i18n.translate_message(
            updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name="WinCompose-Setup.exe"))
        self.assertIn("WinCompose-Setup.exe", shown)
        self.assertNotIn("does not match", shown)


URL = "https://github.com/thpoll83/wincompose/releases/download/v0.9.16/WinCompose-Setup-0.9.16.exe"
NAME = "WinCompose-Setup-0.9.16.exe"
INSTALLER = b"MZ" + bytes(range(256)) * 20


class WinComposeDownloadTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        # Downloads go into the test's own folder, so "the file is gone" can be
        # checked by listing it.
        real = tempfile.NamedTemporaryFile
        patcher = mock.patch.object(
            wc.tempfile, "NamedTemporaryFile",
            lambda **kw: real(dir=self.dir.name, **kw))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, gh):
        finished = []
        dl = wc.InstallerDownloader(
            wc.InstallerInfo("v0.9.16", URL, NAME),
            on_finished=lambda ok, err, path: finished.append((ok, err, path)))
        with gh.patch():
            dl.run()
        self.assertEqual(len(finished), 1)
        return finished[0]

    def _files(self):
        return os.listdir(self.dir.name)

    def test_a_file_that_matches_the_published_digest_is_handed_over(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: _sha(INSTALLER)})
        gh.file(URL, INSTALLER)
        with self.assertLogs(updater.log, level="INFO") as cm:
            ok, err, path = self._run(gh)
        self.assertTrue(ok, err)
        self.assertEqual(Path(path).read_bytes(), INSTALLER)
        self.assertTrue(any("matches the published SHA-256" in line for line in cm.output))
        self.assertEqual(gh.asked[0],
                         "https://api.github.com/repos/thpoll83/wincompose/releases/tags/v0.9.16")

    def test_an_encoded_body_is_not_compared_with_its_content_length(self):
        # Content-Length counts the encoded bytes; the digest is still compared.
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: _sha(INSTALLER)})
        gh.file(URL, INSTALLER, content_length=100)
        gh.routes[URL].headers["Content-Encoding"] = "gzip"
        ok, err, path = self._run(gh)
        self.assertTrue(ok, err)
        self.assertEqual(Path(path).read_bytes(), INSTALLER)

    def test_a_mismatch_stops_with_the_message_and_deletes_the_file(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: _sha(INSTALLER)})
        gh.file(URL, INSTALLER[:-1] + b"X")                    # same length, one byte differs
        with self.assertLogs(updater.log, level="ERROR") as cm:
            ok, err, path = self._run(gh)
        self.assertFalse(ok)
        self.assertEqual(err, updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name=NAME))
        self.assertEqual(path, "")
        self.assertEqual(self._files(), [], "the refused installer is still on disk")
        self.assertIn("Download check FAILED", cm.output[0])

    def test_a_mismatch_never_reaches_the_launcher(self):
        # What the tray does with the result: it starts the installer only for ok.
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: _sha(b"another file")})
        gh.file(URL, INSTALLER)
        with self.assertLogs(updater.log, level="ERROR"), \
                mock.patch.object(wc, "launch_installer") as launch:
            ok, _err, path = self._run(gh)
            if ok:
                wc.launch_installer(path)
        launch.assert_not_called()

    def test_a_release_without_a_digest_installs_as_before(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: None})
        gh.file(URL, INSTALLER)
        with self.assertLogs(updater.log, level="WARNING") as cm:
            ok, err, path = self._run(gh)
        self.assertTrue(ok, err)
        self.assertEqual(Path(path).read_bytes(), INSTALLER)
        self.assertTrue(any("no SHA-256" in line for line in cm.output))

    def test_a_failed_digest_lookup_installs_as_before(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {}, status=403)
        gh.file(URL, INSTALLER)
        with self.assertLogs(updater.log, level="WARNING"):
            ok, err, path = self._run(gh)
        self.assertTrue(ok, err)
        self.assertEqual(Path(path).read_bytes(), INSTALLER)

    def test_a_truncated_download_is_refused_with_a_digest(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: _sha(INSTALLER)})
        gh.file(URL, INSTALLER[:3000], content_length=len(INSTALLER))
        with self.assertLogs(updater.log, level="ERROR"):
            ok, err, path = self._run(gh)
        self.assertFalse(ok)
        self.assertEqual(err, updater.MSG_DOWNLOAD_INCOMPLETE.format(name=NAME))
        self.assertEqual(self._files(), [])

    def test_a_truncated_download_is_refused_without_a_digest(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: None})
        gh.file(URL, INSTALLER[:3000], content_length=len(INSTALLER))
        with self.assertLogs(updater.log, level="ERROR"):
            ok, err, _path = self._run(gh)
        self.assertFalse(ok)
        self.assertEqual(err, updater.MSG_DOWNLOAD_INCOMPLETE.format(name=NAME))
        self.assertEqual(self._files(), [])

    def test_a_truncated_download_without_a_length_is_caught_by_the_digest(self):
        gh = _FakeGitHub()
        gh.release(wc.WINCOMPOSE_REPO, "v0.9.16", {NAME: _sha(INSTALLER)})
        gh.file(URL, INSTALLER[:3000], content_length=None)
        with self.assertLogs(updater.log, level="ERROR"):
            ok, err, _path = self._run(gh)
        self.assertFalse(ok)
        self.assertEqual(err, updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name=NAME))
        self.assertEqual(self._files(), [])


def _uf2(blocks=4) -> bytes:
    return (struct.pack("<II", updater.UF2_MAGIC_START0, 0x9E5D5157) + bytes(504)) * blocks


UF2_URL = "https://github.com/thpoll83/qmk_firmware/releases/download/PolyKybd-fw-v1.14.0/polykybd_split72_v1.14.0.uf2"
UF2_NAME = "polykybd_split72_v1.14.0.uf2"
FW_TAG = "PolyKybd-fw-v1.14.0"


class FirmwareUf2DownloadTest(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _run(self, gh):
        release = updater.FwUpReleaseInfo(
            tag=FW_TAG, version="1.14.0", bin_url=UF2_URL[:-4] + ".bin", uf2_url=UF2_URL,
            html_url="https://example.com/release", published_at="")
        result = []
        with mock.patch.object(updater, "check_fw_latest", return_value=release), gh.patch():
            self.dl = updater.FwUf2Downloader(self.dir, on_finished=lambda *a: result.append(a))
            self.dl.run()
        return result[0]

    def test_the_downloader_says_which_checks_it_made(self):
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(_uf2())})
        gh.file(UF2_URL, _uf2())
        self.assertTrue(self._run(gh)[0])
        self.assertEqual(self.dl.checks_passed, {updater.CHECK_LENGTH, updater.CHECK_SHA256})
        self.assertEqual(self.dl.asset, (FW_TAG, UF2_NAME))
        # No digest and no announced length (chunked): the body was read to
        # its end, which is what a body cut short failed.
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: None})
        gh.file(UF2_URL, _uf2(), content_length=None)
        self.assertTrue(self._run(gh)[0])
        self.assertEqual(self.dl.checks_passed, {updater.CHECK_LENGTH})
        gh = _FakeGitHub()                       # refused: nothing counts as passed
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(b"other")})
        gh.file(UF2_URL, _uf2())
        with self.assertLogs(updater.log, level="ERROR"):
            self.assertFalse(self._run(gh)[0])
        self.assertEqual(self.dl.checks_passed, frozenset())

    def test_a_body_the_http_client_rejects_is_a_length_refusal(self):
        import http.client
        for error in (requests.exceptions.ChunkedEncodingError("IncompleteRead(10 bytes read)"),
                      requests.exceptions.ContentDecodingError("bad gzip"),
                      http.client.IncompleteRead(b"x")):
            gh = _FakeGitHub()
            gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(_uf2())})
            gh.file(UF2_URL, _uf2())
            gh.routes[UF2_URL].read_error = error
            with self.assertLogs(updater.log, level="ERROR"):
                ok, err, _path, _page = self._run(gh)
            self.assertFalse(ok)
            self.assertEqual(err, updater.MSG_DOWNLOAD_INCOMPLETE.format(name=UF2_NAME))
            self.assertEqual(updater.refused_check(err), updater.CHECK_LENGTH)
            self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_connection_failure_is_not_a_length_refusal(self):
        for error in (requests.ConnectionError("refused"), requests.Timeout("timed out")):
            gh = _FakeGitHub()
            gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(_uf2())})
            gh.file(UF2_URL, _uf2())
            gh.routes[UF2_URL].read_error = error
            ok, err, _path, _page = self._run(gh)
            self.assertFalse(ok)
            self.assertIsNone(updater.refused_check(err), err)

    def test_a_matching_uf2_is_saved(self):
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(_uf2())})
        gh.file(UF2_URL, _uf2())
        ok, err, path, _page = self._run(gh)
        self.assertTrue(ok, err)
        self.assertEqual(Path(path).read_bytes(), _uf2())

    def test_a_mismatch_saves_nothing(self):
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(_uf2())})
        gh.file(UF2_URL, _uf2(blocks=5))                       # a valid UF2, not the published one
        with self.assertLogs(updater.log, level="ERROR"):
            ok, err, path, page = self._run(gh)
        self.assertFalse(ok)
        self.assertEqual(err, updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name=UF2_NAME))
        self.assertEqual(path, "")
        self.assertEqual(page, "https://example.com/release")
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_truncated_uf2_without_a_digest_saves_nothing(self):
        # Two whole blocks of four: the container check accepts it (CodeRabbit, #1109).
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: None})
        gh.file(UF2_URL, _uf2()[:1024], content_length=len(_uf2()))
        with self.assertLogs(updater.log, level="ERROR"):
            ok, err, path, _page = self._run(gh)
        self.assertFalse(ok)
        self.assertEqual(err, updater.MSG_DOWNLOAD_INCOMPLETE.format(name=UF2_NAME))
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_an_encoded_body_is_not_compared_with_its_content_length(self):
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: _sha(_uf2())})
        gh.file(UF2_URL, _uf2(), content_length=100)
        gh.routes[UF2_URL].headers["Content-Encoding"] = "gzip"
        ok, err, _path, _page = self._run(gh)
        self.assertTrue(ok, err)

    def test_only_the_mismatch_text_counts_as_a_mismatch(self):
        self.assertTrue(updater.is_checksum_mismatch(
            updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name=UF2_NAME)))
        for other in (updater.MSG_DOWNLOAD_INCOMPLETE.format(name=UF2_NAME),
                      "HTTP 504", "", None):
            self.assertFalse(updater.is_checksum_mismatch(other), other)

    def test_a_mismatch_and_a_wrong_length_are_integrity_refusals(self):
        for refused in (updater.MSG_DOWNLOAD_CHECKSUM_MISMATCH.format(name=UF2_NAME),
                        updater.MSG_DOWNLOAD_INCOMPLETE.format(name=UF2_NAME)):
            self.assertTrue(updater.is_integrity_refusal(refused), refused)
        for other in ("HTTP 504", "", None):
            self.assertFalse(updater.is_integrity_refusal(other), other)

    def test_announced_length(self):
        self.assertEqual(updater.announced_length({"Content-Length": "12"}), 12)
        self.assertEqual(updater.announced_length({}), 0)
        self.assertEqual(updater.announced_length(
            {"Content-Length": "12", "Content-Encoding": "gzip"}), 0)

    def test_a_release_without_a_digest_is_saved_as_before(self):
        gh = _FakeGitHub()
        gh.release(updater.FW_REPO, FW_TAG, {UF2_NAME: None})
        gh.file(UF2_URL, _uf2())
        ok, err, path, _page = self._run(gh)
        self.assertTrue(ok, err)
        self.assertEqual(Path(path).read_bytes(), _uf2())


def _tarball(files) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name=f"thpoll83-PolyKybdHost-deadbee/{name}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return raw.getvalue()


TARBALL_URL = "https://api.github.com/repos/thpoll83/PolyKybdHost/tarball/v9.9.9"
# Incompressible content, so a changed byte in the middle is inside file data.
TARBALL = _tarball({"polyhost/_version.py": b"__version__ = '9.9.9'\n",
                    "polyhost/data.bin": hashlib.sha256(b"seed").digest() * 400})


class HostUpdateArchiveTest(unittest.TestCase):
    """The host update is GitHub's generated source archive, which has no
    published digest: the check finds a cut-short or damaged file."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _download(self, body, content_length=None):
        gh = _FakeGitHub()
        gh.file(TARBALL_URL, body, content_length=content_length)
        with gh.patch():
            return updater.download_and_extract(TARBALL_URL, self.tmp)

    def _refused(self, body, content_length=None):
        with self.assertLogs(updater.log, level="ERROR") as cm:
            with self.assertRaises(updater.DownloadIntegrityError) as raised:
                self._download(body, content_length)
        self.assertEqual(str(raised.exception),
                         updater.MSG_DOWNLOAD_INCOMPLETE.format(name="the update archive"))
        self.assertIn("Download check FAILED", cm.output[0])
        self.assertFalse((self.tmp / "extracted").exists(), "something was extracted")

    def test_a_whole_archive_extracts_with_and_without_a_length(self):
        top = self._download(TARBALL)
        self.assertEqual((top / "polyhost/_version.py").read_bytes(), b"__version__ = '9.9.9'\n")
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        top = self._download(TARBALL, content_length=len(TARBALL))
        self.assertTrue((top / "polyhost/data.bin").is_file())

    def test_fewer_bytes_than_announced_are_refused(self):
        self._refused(TARBALL[:len(TARBALL) // 2], content_length=len(TARBALL))

    def test_an_encoded_archive_is_not_compared_with_its_content_length(self):
        gh = _FakeGitHub()
        gh.file(TARBALL_URL, TARBALL, content_length=100)
        gh.routes[TARBALL_URL].headers["Content-Encoding"] = "gzip"
        with gh.patch():
            top = updater.download_and_extract(TARBALL_URL, self.tmp)
        self.assertTrue((top / "polyhost/data.bin").is_file())

    def test_an_encoded_archive_cut_short_is_still_refused(self):
        # The gzip check does not depend on the announced length.
        gh = _FakeGitHub()
        gh.file(TARBALL_URL, TARBALL[:len(TARBALL) // 2], content_length=100)
        gh.routes[TARBALL_URL].headers["Content-Encoding"] = "gzip"
        with gh.patch(), self.assertLogs(updater.log, level="ERROR"):
            with self.assertRaises(updater.DownloadIntegrityError):
                updater.download_and_extract(TARBALL_URL, self.tmp)

    def test_an_archive_cut_short_without_a_length_is_refused(self):
        self._refused(TARBALL[:len(TARBALL) // 2])

    def test_an_archive_without_its_gzip_trailer_is_refused(self):
        # tarfile alone extracts this one: it stops at the end-of-archive blocks.
        cut = TARBALL[:-8]
        with tarfile.open(fileobj=io.BytesIO(cut), mode="r:gz") as tar:
            self.assertEqual(len(tar.getmembers()), 2)
        self._refused(cut)

    def test_a_changed_byte_is_refused(self):
        damaged = bytearray(TARBALL)
        damaged[len(damaged) // 2] ^= 0x01
        with self.assertRaises((OSError, EOFError, zlib.error)):
            gzip.decompress(bytes(damaged))                    # premise: the damage is real
        self._refused(bytes(damaged))

    def test_a_page_that_is_not_an_archive_is_refused(self):
        self._refused(b"<html>rate limited</html>")

    def test_a_refused_archive_fails_the_update_before_anything_is_copied(self):
        failed, finished = [], []
        release = updater.ReleaseInfo("v9.9.9", "9.9.9", TARBALL_URL, "html", "")
        gh = _FakeGitHub()
        gh.file(TARBALL_URL, TARBALL[:-8], content_length=None)
        install = self.tmp / "install"
        install.mkdir()
        (install / "keep.txt").write_text("current install")
        work = self.tmp / "work"
        work.mkdir()
        with gh.patch(), \
                mock.patch.object(updater, "preflight", return_value=[]), \
                mock.patch.object(updater, "get_install_root", return_value=install), \
                mock.patch.object(updater.tempfile, "mkdtemp", return_value=str(work)), \
                mock.patch.object(updater, "apply_update") as apply, \
                mock.patch.object(updater.build_info, "write_release_marker") as marker, \
                self.assertLogs(updater.log, level="ERROR"):
            inst = updater.UpdateInstaller(
                release, on_failed=failed.append, on_finished_ok=lambda: finished.append(1))
            inst.run()
        apply.assert_not_called()
        marker.assert_not_called()
        self.assertEqual(finished, [])
        self.assertEqual(failed, [updater.MSG_DOWNLOAD_INCOMPLETE.format(name="the update archive")])
        self.assertEqual(sorted(p.name for p in install.iterdir()), ["keep.txt"])
        self.assertFalse(work.exists(), "the refused download was left behind")


if __name__ == "__main__":
    unittest.main()
