"""Tests for PolyCore's font-pack auto-flash orchestration
(`_maybe_auto_flash_fontpack` / `_fontpack_autocheck_job`).

The pure decisions live in services/fontpack_bundle + device/hid_fontpack
(tested there); these cover the wiring: gating on the setting, the once-per-process
flash guard, flashing only the stale bundles (per-bundle versions vs the shipped
manifest), and the emitted events. PolyCore pulls in the full device stack, so the
suite skips if those deps are absent."""
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from polyhost.core import events
from polyhost.device import hid_fontpack

try:
    from polyhost.core.poly_core import PolyCore
    _HAVE_CORE = True
except Exception:   # noqa: BLE001 — heavy optional deps (numpy/PIL/pvlib/…)
    _HAVE_CORE = False


def _fake_core(auto=True, in_progress=False, device_versions=None, failed=None,
               pipe_port=None, protocol=60, firmware=(1, 30, 0), device_abi=hid_fontpack.FONTPACK_ABI_VERSION):
    """Minimal stand-in exposing exactly what the two methods touch. ``pipe_port``
    is what pipe_port_for_update() answers: the bundle pass hands it to every
    flash, None meaning HID (no pipe, or dev_force_hid_link on)."""
    settings = {"fontpack_auto_flash": auto, "fontpack_path": ""}
    submitted = []
    emitted = []
    core = types.SimpleNamespace(
        poly_settings=types.SimpleNamespace(get=lambda k: settings[k]),
        worker=types.SimpleNamespace(submit=lambda name, fn: submitted.append((name, fn))),
        keeb=types.SimpleNamespace(hid=object(), fontpack_bundle_versions=device_versions or {},
                                   protocol_version=protocol, anim_state=None,
                                   sw_version_num=list(firmware) if firmware else None),
        _fontpack_check_held=False,
        log=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None),
        emit=lambda name, payload: emitted.append((name, payload)),
        _fontpack_flash_in_progress=in_progress,
        _fontpack_failed=dict(failed or {}),
        pipe_port_for_update=lambda: pipe_port,
        _fontpack_abi_notified=False,
        # None: the keyboard did not answer FONTPACK_STATUS, so nothing is written.
        _device_fontpack_abi=lambda: device_abi,
    )
    core._fontpack_abi_mismatch = PolyCore._fontpack_abi_mismatch
    # The real implementations, bound to the stand-in — these are what the tests
    # below exercise; only _maybe_auto_flash_fontpack's submit is stubbed.
    core._fontpack_flash_bundles_job = lambda cancel, **kw: PolyCore._fontpack_flash_bundles_job(
        core, cancel, **kw)
    core._verify_flashed_bundle = lambda b, st, m: PolyCore._verify_flashed_bundle(core, b, st, m)
    core._emit_fontpack_summary = lambda *a, **kw: PolyCore._emit_fontpack_summary(core, *a, **kw)
    core._autocheck = lambda cancel: PolyCore._fontpack_autocheck_job(core, cancel)
    core._bundle_fits_device = lambda b: PolyCore._bundle_fits_device(core, b)
    core._font_count_fits_device = lambda b: PolyCore._font_count_fits_device(core, b)
    # The bundle list without the emoji search dictionary: these tests patch
    # load_bundle_manifest and count bundles. TestEmojiSearchDictionary below
    # covers the real _bundle_manifest().
    core._bundle_manifest = lambda: __import__(
        "polyhost.services.fontpack_bundle", fromlist=["x"]).load_bundle_manifest()
    core._eden_owns_keycaps = lambda: PolyCore._eden_owns_keycaps(core)
    core._fontpack_autocheck_job = lambda cancel: None
    core._fontpack_stale_notice_job = lambda cancel: None
    core._submitted, core._emitted = submitted, emitted
    return core


# Two shipped bundles: symbol (slot 0, v2) and emoji (slot 5, v3).
_MANIFEST = {"layout_version": 1, "bundles": [
    {"id": "symbol", "index": 0, "content_version": 2, "file": "symbol.plyf", "path": "/x/symbol.plyf"},
    {"id": "emoji",  "index": 5, "content_version": 3, "file": "emoji.plyf",  "path": "/x/emoji.plyf"},
]}


_BIG_ICONS = {"id": "icons", "index": 8, "kind": "icons", "content_version": 5,
              "size": 416008, "file": "icons.plyi", "path": "/x/icons.plyi"}


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestIconSlotGate(unittest.TestCase):
    """A library over 256 KB goes only to firmware with the 512 KB slot (v27)."""

    def _flashed(self, protocol):
        core = _fake_core(device_versions={8: 4}, protocol=protocol)
        manifest = {"layout_version": 3, "bundles": [dict(_BIG_ICONS)]}
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=manifest), \
             patch("polyhost.device.hid_fontpack.flash_fontpack",
                   return_value=(True, "ok", "ok")) as ff:
            PolyCore._fontpack_flash_bundles_job(core, types.SimpleNamespace(is_set=lambda: False))
        return ff.call_count

    def test_a_large_library_waits_for_protocol_27(self):
        self.assertEqual(self._flashed(26), 0)
        self.assertEqual(self._flashed(27), 1)

    def test_a_library_that_fits_256_kb_is_not_gated(self):
        core = _fake_core(protocol=20)
        self.assertTrue(PolyCore._bundle_fits_device(core, dict(_BIG_ICONS, size=0x40000)))
        self.assertTrue(PolyCore._bundle_fits_device(core, {"id": "emoji", "size": 10**6}))
        self.assertFalse(PolyCore._bundle_fits_device(core, _BIG_ICONS))

    def test_an_unread_protocol_holds_a_large_library_without_device_io(self):
        """The status snapshot calls the gate, so it reads the cached protocol
        and never asks the keyboard; unread means too old."""
        core = _fake_core(protocol=None)
        core.keeb.supports = lambda f: self.fail("the gate must not query the device")
        self.assertFalse(PolyCore._bundle_fits_device(core, _BIG_ICONS))


_REGION = [{"id": i, "index": n, "content_version": 12, "size": 70000,
            "file": f"{i}.plyf", "path": f"/x/{i}.plyf"}
           for i, n in (("symbol", 0), ("mideast", 1), ("syllabic", 2), ("asia", 3), ("flags", 4),
                        ("latinbig", 7), ("ancient", 11))]


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestRegionBundleGate(unittest.TestCase):
    """The bundles that font-pack layout v8 moved or re-sorted go only to protocol 60."""

    def _flashed(self, protocol, versions, force_all=False):
        core = _fake_core(device_versions=versions, protocol=protocol)
        emoji = {"id": "emoji", "index": 5, "content_version": 12, "size": 225404,
                 "file": "emoji.plyf", "path": "/x/emoji.plyf"}
        manifest = {"layout_version": 8, "bundles": [emoji] + [dict(b) for b in _REGION]}
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=manifest), \
             patch("polyhost.device.hid_fontpack.flash_fontpack",
                   return_value=(True, "ok", "ok")) as ff:
            PolyCore._fontpack_flash_bundles_job(
                core, types.SimpleNamespace(is_set=lambda: False), force_all=force_all)
        return sorted(c.kwargs["bundle_id"] for c in ff.call_args_list)

    def test_older_firmware_keeps_its_bundles(self):
        old = {i: 11 for i in range(11)}
        for force in (False, True):
            with self.subTest(force_all=force):
                self.assertEqual(self._flashed(59, old, force), [5])

    def test_protocol_60_gets_all_of_them(self):
        """After the update the moved bundles read as absent (0)."""
        versions = {**{i: 11 for i in range(12)}, 2: 0, 3: 0, 4: 0, 11: 0}
        self.assertEqual(self._flashed(60, versions), [0, 1, 2, 3, 4, 5, 7, 11])

    def test_a_refused_flash_names_the_protocol(self):
        core = _fake_core(protocol=59)
        core._bundle_manifest = lambda: {"layout_version": 8, "bundles": [dict(b) for b in _REGION]}
        core._find_bundle = PolyCore._find_bundle
        for name, word in (("asia", "protocol 60"), ("ancient", "no place")):
            core.keeb.fontpack_bundle_versions = {i: 11 for i in range(11)}
            ok, msg = PolyCore.flash_fontpack_bundle(core, name)
            self.assertFalse(ok)
            self.assertIn(word, msg)

    def test_the_shipped_list_and_the_gate_name_the_same_bundles(self):
        """A bundle renamed or added must not slip past the gate."""
        from polyhost.device.poly_kybd import REGION_BUNDLES
        from polyhost.services.fontpack_bundle import load_bundle_manifest
        ids = {b["id"] for b in load_bundle_manifest()["bundles"]}
        self.assertLessEqual(REGION_BUNDLES, ids)
        self.assertEqual({b["id"] for b in _REGION}, set(REGION_BUNDLES))


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestFontLimitGate(unittest.TestCase):
    """Firmware before 1.29.12 holds 255 fonts from all packs together."""

    def _flashed(self, firmware, total, force_all=False):
        core = _fake_core(device_versions={0: 1, 5: 2, 8: 4}, firmware=firmware)
        bundles = [dict(b, fonts_total=total) for b in _MANIFEST["bundles"]]
        manifest = {"layout_version": 7, "bundles": bundles + [dict(_BIG_ICONS)]}
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=manifest), \
             patch("polyhost.device.hid_fontpack.flash_fontpack",
                   return_value=(True, "ok", "ok")) as ff:
            PolyCore._fontpack_flash_bundles_job(
                core, types.SimpleNamespace(is_set=lambda: False), force_all=force_all)
        return [c.kwargs["bundle_id"] for c in ff.call_args_list]

    def test_more_than_255_fonts_wait_for_firmware_1_29_12(self):
        self.assertEqual(self._flashed((1, 29, 12), 276), [0, 5, 8])
        self.assertEqual(self._flashed((1, 30, 0), 276), [0, 5, 8])
        # The icon library has no fonts, so it does not wait.
        self.assertEqual(self._flashed((1, 29, 6), 276), [8])
        self.assertEqual(self._flashed((1, 29, 6), 276, force_all=True), [8])
        self.assertEqual(self._flashed(None, 276), [8])

    def test_255_fonts_go_to_every_firmware(self):
        self.assertEqual(self._flashed((1, 29, 6), 255), [0, 5, 8])

    def test_a_refused_flash_names_the_firmware(self):
        core = _fake_core(firmware=(1, 29, 6))
        core._bundle_manifest = lambda: {"bundles": [dict(_MANIFEST["bundles"][0], fonts_total=276)]}
        core._find_bundle = PolyCore._find_bundle
        ok, msg = PolyCore.flash_fontpack_bundle(core, "symbol")
        self.assertFalse(ok)
        self.assertIn("1.29.12", msg)
        self.assertIn("276", msg)

    def test_the_shipped_manifest_has_the_font_total(self):
        from polyhost.services.fontpack_bundle import load_bundle_manifest
        from polyhost.services.fontpack_reader import decode_pack_file
        fonts = [b for b in load_bundle_manifest()["bundles"] if b.get("kind", "fonts") == "fonts"]
        total = sum(len(decode_pack_file(b["path"]).fonts) for b in fonts)
        self.assertGreater(total, 0)
        self.assertEqual({b["fonts_total"] for b in fonts}, {total})


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestMaybeAutoFlash(unittest.TestCase):

    def test_disabled_setting_queues_only_the_stale_notice(self):
        core = _fake_core(auto=False)
        PolyCore._maybe_auto_flash_fontpack(core)
        self.assertEqual([n for n, _fn in core._submitted], ["fontpack_stale_notice"])

    def test_eden_holds_the_check_and_the_probe_releases_it(self):
        """Field 2026-11-09: the flash ran during the boot intro; the master drew
        its legends over Eden and the slave stayed in it."""
        core = _fake_core(auto=True)
        core._fontpack_check_held = False
        core._eden_owns_keycaps = lambda: PolyCore._eden_owns_keycaps(core)
        core._maybe_auto_flash_fontpack = lambda: PolyCore._maybe_auto_flash_fontpack(core)
        for state in (hid_fontpack.ANIM_INTRO, hid_fontpack.ANIM_IDLE):
            with self.subTest(state=state):
                core._submitted.clear()
                core.keeb.anim_state = state
                PolyCore._maybe_auto_flash_fontpack(core)
                self.assertEqual(core._submitted, [], "nothing queued while Eden plays")
                self.assertTrue(core._fontpack_check_held)
                PolyCore._release_held_fontpack_check(core, True)
                self.assertEqual(core._submitted, [], "still Eden: still held")
                core.keeb.anim_state = hid_fontpack.ANIM_NONE
                PolyCore._release_held_fontpack_check(core, True)
                self.assertEqual([n for n, _fn in core._submitted], ["fontpack_autocheck"])
                self.assertFalse(core._fontpack_check_held)

    def test_a_disconnect_drops_the_held_check(self):
        core = _fake_core(auto=True)
        core._fontpack_check_held = False
        core._eden_owns_keycaps = lambda: PolyCore._eden_owns_keycaps(core)
        core.keeb.anim_state = hid_fontpack.ANIM_INTRO
        PolyCore._maybe_auto_flash_fontpack(core)
        PolyCore._release_held_fontpack_check(core, False)
        self.assertFalse(core._fontpack_check_held)
        self.assertEqual(core._submitted, [])

    def test_auto_flash_turned_off_during_the_hold_notices_once(self):
        """The release clears the hold before it dispatches: the notice branch
        does not touch it, and each later probe would queue the notice again."""
        core = _fake_core(auto=True)
        core._maybe_auto_flash_fontpack = lambda: PolyCore._maybe_auto_flash_fontpack(core)
        core.keeb.anim_state = hid_fontpack.ANIM_INTRO
        PolyCore._maybe_auto_flash_fontpack(core)
        core.poly_settings = types.SimpleNamespace(get=lambda k: False)   # Auto Flash off
        core.keeb.anim_state = hid_fontpack.ANIM_NONE
        for _ in range(3):
            PolyCore._release_held_fontpack_check(core, True)
        self.assertEqual([n for n, _fn in core._submitted], ["fontpack_stale_notice"])

    def test_firmware_without_the_block_flashes_at_once(self):
        core = _fake_core(auto=True)
        core._fontpack_check_held = False
        core._eden_owns_keycaps = lambda: PolyCore._eden_owns_keycaps(core)
        core.keeb.anim_state = None
        PolyCore._maybe_auto_flash_fontpack(core)
        self.assertEqual([n for n, _fn in core._submitted], ["fontpack_autocheck"])

    def test_enabled_submits_worker_job(self):
        core = _fake_core(auto=True)
        PolyCore._maybe_auto_flash_fontpack(core)
        self.assertEqual(len(core._submitted), 1)
        self.assertEqual(core._submitted[0][0], "fontpack_autocheck")


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestStaleNoticeWithAutoFlashOff(unittest.TestCase):
    """Auto Flash off: flash nothing, but say which bundles are behind."""

    def _run(self, device_versions):
        core = _fake_core(auto=False, device_versions=device_versions)
        core.fontpack_bundle_status = lambda: PolyCore.fontpack_bundle_status(core)
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest",
                   return_value=_MANIFEST), \
             patch("polyhost.device.hid_fontpack.flash_fontpack") as ff:
            PolyCore._fontpack_stale_notice_job(core, None)
        self.assertFalse(ff.called, "the notice must never flash")
        return core

    def test_stale_bundles_are_named_in_one_event(self):
        core = self._run({0: 1, 5: 3})
        self.assertEqual(core._emitted, [(events.FONTPACK_STALE, {"bundles": ["symbol"]})])

    def test_up_to_date_emits_nothing(self):
        core = self._run({0: 2, 5: 3})
        self.assertEqual(core._emitted, [])

    def test_status_reports_the_setting(self):
        core = _fake_core(auto=False, device_versions={0: 2, 5: 3})
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest",
                   return_value=_MANIFEST):
            ok, info = PolyCore.fontpack_bundle_status(core)
        self.assertTrue(ok)
        self.assertIs(info["auto_flash"], False)


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestAutocheckJob(unittest.TestCase):

    def _run(self, core, manifest, flash_result=(True, "ok", "ok"), side_effect=None, **kw):
        cancel = types.SimpleNamespace(is_set=lambda: False)
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=manifest), \
             patch("polyhost.device.hid_fontpack.flash_fontpack",
                   return_value=flash_result, side_effect=side_effect) as ff:
            if kw:
                PolyCore._fontpack_flash_bundles_job(core, cancel, **kw)
            else:
                PolyCore._fontpack_autocheck_job(core, cancel)
        return ff

    def test_no_manifest_is_inert(self):
        core = _fake_core()
        ff = self._run(core, None)
        ff.assert_not_called()
        self.assertEqual(core._emitted, [])

    def test_up_to_date_does_not_flash(self):
        # Device already at/above every shipped version → nothing to do.
        core = _fake_core(device_versions={0: 2, 5: 3})
        ff = self._run(core, _MANIFEST)
        ff.assert_not_called()
        self.assertFalse(core._fontpack_flash_in_progress)

    def test_only_stale_bundles_flashed(self):
        # symbol up to date (v2), emoji behind (v1 < v3) and missing handled as 0.
        core = _fake_core(device_versions={0: 2, 5: 1})
        ff = self._run(core, _MANIFEST)
        ff.assert_called_once()
        # flashed emoji to slot 5
        _, kwargs = ff.call_args
        self.assertEqual(kwargs["bundle_id"], 5)
        # Guard is cleared once the run completes, so the next reconnect re-checks.
        self.assertFalse(core._fontpack_flash_in_progress)
        done = [e for e in core._emitted if e[0] == "fontpack_flash_done"]
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0][1]["ok"] and done[0][1]["auto"])

    def test_every_bundle_flash_takes_the_update_port(self):
        # The pass asks pipe_port_for_update() per bundle: the probed port when
        # there is one, None (HID) when the developer setting forces HID.
        core = _fake_core(device_versions={}, pipe_port="/dev/ttyACM0")
        ff = self._run(core, _MANIFEST)
        self.assertEqual([c.kwargs["pipe_port"] for c in ff.call_args_list],
                         ["/dev/ttyACM0", "/dev/ttyACM0"])
        core = _fake_core(device_versions={}, pipe_port=None)
        ff = self._run(core, _MANIFEST)
        self.assertEqual([c.kwargs["pipe_port"] for c in ff.call_args_list], [None, None])

    def test_missing_versions_flash_all(self):
        # Empty version map (pre-pack device or absent bundles) → flash both.
        core = _fake_core(device_versions={})
        ff = self._run(core, _MANIFEST)
        self.assertEqual(ff.call_count, 2)
        self.assertEqual([c.kwargs["bundle_id"] for c in ff.call_args_list], [0, 5])

    def test_one_failure_does_not_abort_the_remaining_bundles(self):
        # ⚠️ This inverts the old contract, which returned after the first failure.
        # In the field that cost SIX good bundles a flash because the first one
        # (symbol) failed (2026-08-17) — one bundle's failure says nothing about the
        # next one's, so the pass continues and reports everything at the end.
        core = _fake_core(device_versions={})
        ff = self._run(core, _MANIFEST,
                       side_effect=[(False, "rejected", "rejected"), (True, "ok", "ok")])
        self.assertEqual(ff.call_count, 2)
        done = [e for e in core._emitted if e[0] == "fontpack_flash_done"]
        self.assertEqual(len(done), 1)
        self.assertFalse(done[0][1]["ok"])          # a failure still fails the run
        self.assertIn("symbol", done[0][1]["msg"])  # ...and is named
        self.assertIn("emoji", done[0][1]["msg"])   # ...alongside what did land

    def test_a_hard_failure_is_remembered_for_the_next_pass(self):
        # A 'rejected' bundle is never verified against the device (the keyboard said
        # it refused the data), so it lands in the retry set.
        core = _fake_core(device_versions={})
        self._run(core, _MANIFEST, flash_result=(False, "rejected", "rejected"))
        self.assertEqual(set(core._fontpack_failed), {0, 5})

    def test_a_remembered_failure_is_reflashed_even_when_the_version_reads_current(self):
        # THE FIELD BUG: the device reports the shipped version (the data landed and
        # only the COMMIT ACK was lost), so decide_stale_bundles says "nothing to do"
        # — but the previous attempt was reported as failed, so it must be retried.
        core = _fake_core(device_versions={0: 2, 5: 3}, failed={0: "COMMIT failed"})
        ff = self._run(core, _MANIFEST)
        ff.assert_called_once()
        self.assertEqual(ff.call_args.kwargs["bundle_id"], 0)
        self.assertEqual(core._fontpack_failed, {})   # cleared once it succeeds

    def test_a_remembered_failure_is_NOT_retried_on_a_keyboard_without_its_slot(self):
        """CodeRabbit on #291: a keyboard flashed back to protocol 19 no longer
        lists slot 8, and the retry list skipped the slot check the stale list
        applies, so icons.plyi was re-sent (and refused) on every connect."""
        manifest = {"layout_version": 2, "bundles": _MANIFEST["bundles"] + [
            {"id": "icons", "index": 8, "content_version": 1, "kind": "icons",
             "file": "icons.plyi", "path": "/x/icons.plyi"}]}
        core = _fake_core(device_versions={0: 2, 5: 3}, failed={8: "rejected"})
        ff = self._run(core, manifest)
        ff.assert_not_called()

    def test_lost_ack_is_verified_against_the_device_and_not_a_failure(self):
        # 'slave-unconfirmed' + the device now reporting the shipped version = the
        # data is stored; report it as done-with-a-caveat instead of a failure, and
        # do NOT queue a pointless re-flash of tens of KB.
        core = _fake_core(device_versions={0: 0, 5: 3})   # only symbol is behind

        def _query_id():
            # What the keyboard reports after the "failed" flash: the bundle is there.
            core.keeb.fontpack_bundle_versions = {0: 2, 5: 3}
            return True, "PolyKybd"
        core.keeb.query_id = _query_id
        ff = self._run(core, _MANIFEST,
                       flash_result=(False, "COMMIT incomplete", "slave-unconfirmed"))
        ff.assert_called_once()
        done = [e for e in core._emitted if e[0] == "fontpack_flash_done"][0][1]
        self.assertTrue(done["ok"])
        self.assertIn("Unconfirmed", done["msg"])
        self.assertIn("other half", done["msg"])
        # ...but it stays QUEUED for the next pass: the version block only proves the
        # MASTER stored it, and the firmware cannot distinguish a lost slave ACK from
        # an explicit slave refusal (both are SYNC_CRC32_ERR over the bridge), so
        # trusting it could leave the halves rendering different glyph sets.
        self.assertEqual(set(core._fontpack_failed), {0})

    def test_verification_that_still_reads_behind_stays_a_failure(self):
        core = _fake_core(device_versions={0: 0, 5: 3})
        core.keeb.query_id = lambda: (True, "PolyKybd")   # version block unchanged
        self._run(core, _MANIFEST,
                  flash_result=(False, "COMMIT incomplete", "slave-unconfirmed"))
        done = [e for e in core._emitted if e[0] == "fontpack_flash_done"][0][1]
        self.assertFalse(done["ok"])
        self.assertEqual(set(core._fontpack_failed), {0})

    def test_force_all_flashes_every_bundle_regardless_of_version(self):
        core = _fake_core(device_versions={0: 2, 5: 3})    # everything up to date
        ff = self._run(core, _MANIFEST, force_all=True)
        self.assertEqual([c.kwargs["bundle_id"] for c in ff.call_args_list], [0, 5])

    def test_in_progress_blocks_concurrent_flash(self):
        # A flash is already running (e.g. the connection flapped) → don't double-flash.
        core = _fake_core(in_progress=True, device_versions={})
        ff = self._run(core, _MANIFEST)
        ff.assert_not_called()


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestManualBundleOps(unittest.TestCase):
    """The manual (polyctl) bundle ops: status, force-flash one, sync-all."""

    def test_bundle_status_marks_stale(self):
        core = _fake_core(device_versions={0: 2, 5: 1})
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST):
            ok, payload = PolyCore.fontpack_bundle_status(core)
        self.assertTrue(ok and payload["shipped"])
        by_id = {b["id"]: b for b in payload["bundles"]}
        self.assertFalse(by_id["symbol"]["stale"])      # device v2 == shipped v2
        self.assertTrue(by_id["emoji"]["stale"])        # device v1 < shipped v3
        self.assertFalse(by_id["symbol"]["retry"])
        self.assertEqual(payload["failed"], [])

    def test_bundle_status_reports_a_bundle_needing_a_retry(self):
        # Up to date by version, but the last flash failed — the UI needs to see this
        # or it renders "up to date" over a bundle that never took.
        core = _fake_core(device_versions={0: 2, 5: 3}, failed={0: "COMMIT failed"})
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST):
            ok, payload = PolyCore.fontpack_bundle_status(core)
        by_id = {b["id"]: b for b in payload["bundles"]}
        self.assertFalse(by_id["symbol"]["stale"])
        self.assertTrue(by_id["symbol"]["retry"])
        self.assertEqual(by_id["symbol"]["last_error"], "COMMIT failed")
        self.assertEqual(payload["failed"], ["symbol"])

    def test_bundle_status_no_manifest(self):
        core = _fake_core()
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=None):
            ok, payload = PolyCore.fontpack_bundle_status(core)
        self.assertTrue(ok)
        self.assertFalse(payload["shipped"])

    def test_flash_bundle_resolves_id_to_slot(self):
        core = _fake_core()
        core._fw_actions_allowed = lambda: True
        core._find_bundle = PolyCore._find_bundle
        captured = {}
        core.flash_fontpack = lambda path, bundle_id=0: captured.update(path=path, bundle_id=bundle_id) or (True, {"queued": True})
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST):
            ok, _ = PolyCore.flash_fontpack_bundle(core, "emoji")
        self.assertTrue(ok)
        self.assertEqual(captured["bundle_id"], 5)
        self.assertEqual(captured["path"], "/x/emoji.plyf")

    def test_a_bundle_the_firmware_has_no_slot_for_is_refused(self):
        table = {"id": "compose", "index": 10, "kind": "compose", "content_version": 1,
                 "size": 3342, "path": "/x/compose.plyc"}
        for versions, there in (({0: 1, 9: 1}, False), ({}, False), ({0: 1, 10: 0}, True)):
            with self.subTest(versions):
                core = _fake_core(device_versions=versions)
                core._bundle_manifest = lambda: {"bundles": [table]}
                core._find_bundle = PolyCore._find_bundle
                core.flash_fontpack = MagicMock(return_value=(True, {}))
                ok, msg = PolyCore.flash_fontpack_bundle(core, "compose")
                self.assertEqual((ok, core.flash_fontpack.called), (there, there))
                if not there:
                    self.assertIn("Update the firmware", msg)

    def test_flash_bundle_unknown(self):
        core = _fake_core()
        core._fw_actions_allowed = lambda: True
        core._find_bundle = PolyCore._find_bundle
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST):
            ok, msg = PolyCore.flash_fontpack_bundle(core, "nope")
        self.assertFalse(ok)
        self.assertIn("Unknown bundle", msg)

    def test_sync_submits_job(self):
        core = _fake_core()
        core._fw_actions_allowed = lambda: True
        ok, payload = PolyCore.sync_fontpack(core)
        self.assertTrue(ok and payload["queued"])
        self.assertEqual(core._submitted[0][0], "fontpack_sync")



@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestEmojiSearchDictionary(unittest.TestCase):
    """The selected emoji search dictionary rides the bundle passes as slot 9."""

    def _core(self, selected="de", device_versions=None, user_file=""):
        core = _fake_core(device_versions=device_versions)
        settings = {"fontpack_auto_flash": True, "fontpack_path": "", "emoji_search_dict": selected,
                    "emoji_search_dict_file": user_file}
        core.poly_settings = types.SimpleNamespace(get=lambda k: settings.get(k))
        core._bundle_manifest = lambda: PolyCore._bundle_manifest(core)
        return core

    def test_selected_dictionary_is_slot_9(self):
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST):
            m = PolyCore._bundle_manifest(self._core("de"))
        d = [b for b in m["bundles"] if b["index"] == 9]
        self.assertEqual(len(d), 1)
        self.assertEqual((d[0]["kind"], d[0]["dict_id"]), ("emojidict", "de"))
        self.assertEqual(d[0]["content_version"], (1 << 8) | 1)      # de is dictionary 1
        self.assertEqual(len(m["bundles"]), len(_MANIFEST["bundles"]) + 1)

    def test_switching_to_a_lower_number_is_stale(self):
        # The keyboard holds de (number 1); English is number 0, so ">" would miss it.
        core = self._core("en", device_versions={0: 2, 5: 3, 9: (1 << 8) | 1})
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
             patch("polyhost.device.hid_fontpack.flash_fontpack",
                   return_value=(True, "ok", "ok")) as ff:
            PolyCore._fontpack_flash_bundles_job(core, None, auto=True)
        self.assertEqual([c.kwargs["bundle_id"] for c in ff.call_args_list], [9])

    def test_no_slot_9_flashes_no_dictionary(self):
        core = self._core("de", device_versions={0: 2, 5: 3})      # firmware before layout v4
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
             patch("polyhost.device.hid_fontpack.flash_fontpack") as ff:
            PolyCore._fontpack_flash_bundles_job(core, None, auto=True)
        self.assertFalse(ff.called)

    def test_status_names_the_dictionary_on_the_keyboard(self):
        core = self._core("ru", device_versions={9: (1 << 8) | 1})
        ok, st = PolyCore.emoji_search_status(core)
        self.assertTrue(ok and st["shipped"] and st["supported"])
        self.assertEqual(st["selected"], "ru")
        self.assertEqual(st["device"], {"id": "de", "revision": 1, "user": False})
        self.assertEqual((st["file"], st["file_error"]), ("", ""))
        self.assertEqual(st["dictionaries"][0]["id"], "en")

    def _user_file(self, tmp):
        """The shipped German dictionary, unpacked, as a user's own file."""
        from polyhost.services import emojidict
        m = emojidict.load_manifest()
        path = os.path.join(tmp, "mine.plyd")
        with open(emojidict.unpacked_path(m, emojidict.find(m, "de"), Path(tmp)), "rb") as f, \
                open(path, "wb") as out:
            out.write(f.read())
        return path

    def test_user_file_is_slot_9(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._user_file(tmp)
            with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST):
                m = PolyCore._bundle_manifest(self._core("en", user_file=path))
        d = [b for b in m["bundles"] if b["index"] == 9]
        self.assertEqual([(b["dict_id"], b["path"]) for b in d], [("file", path)])

    def test_unusable_user_file_flashes_nothing_to_slot_9(self):
        # Replacing the slot with a shipped dictionary would discard the user's own.
        with tempfile.TemporaryDirectory() as tmp:
            core = self._core("en", device_versions={0: 2, 5: 3, 9: (1 << 8) | 0xFF},
                              user_file=os.path.join(tmp, "missing.plyd"))
            with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
                 patch("polyhost.device.hid_fontpack.flash_fontpack") as ff:
                PolyCore._fontpack_flash_bundles_job(core, None, auto=True)
                ok, st = PolyCore.emoji_search_status(core)
        self.assertFalse(ff.called)
        self.assertIn("cannot read", st["file_error"])
        self.assertTrue(st["device"]["user"])

    def _choose_core(self, user_file=""):
        store = {"emoji_search_dict": "en", "emoji_search_dict_file": user_file}
        calls = []
        core = types.SimpleNamespace(
            poly_settings=types.SimpleNamespace(get_all=lambda: dict(store),
                                                set_all=lambda a, source="": store.update(a) or True),
            note_settings_changed=lambda keys: calls.append(("changed", tuple(keys))),
            _has_emojidict_slot=lambda: True,
            _fontpack_failed={},
            sync_fontpack=lambda force=False: calls.append(("sync", force)) or (True, {"queued": True}))
        return core, store, calls

    def test_choose_a_file_then_the_same_file_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.realpath(self._user_file(tmp))
            core, store, calls = self._choose_core()
            self.assertEqual(PolyCore.emoji_search_choose(core, path=path), (True, path))
            self.assertEqual(store["emoji_search_dict_file"], path)
            self.assertEqual(calls[-1][0], "changed")
            # Same file again: no settings change, so the pass is started here.
            self.assertEqual(PolyCore.emoji_search_choose(core, path=path), (True, path))
            self.assertEqual(calls[-1], ("sync", False))
            self.assertIn(9, core._fontpack_failed)

    def test_a_chosen_file_is_written_at_an_equal_version(self):
        # The keyboard reports the same version as the file (an earlier user
        # build): the retry entry makes the pass write it anyway.
        with tempfile.TemporaryDirectory() as tmp:
            path = self._user_file(tmp)
            ver = __import__("struct").unpack_from("<I", open(path, "rb").read(), 8)[0]
            core = self._core("en", device_versions={0: 2, 5: 3, 9: ver}, user_file=path)
            core._fontpack_failed[9] = "dictionary file chosen"
            with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
                 patch("polyhost.device.hid_fontpack.flash_fontpack",
                       return_value=(True, "ok", "ok")) as ff:
                PolyCore._fontpack_flash_bundles_job(core, None, auto=True)
        self.assertEqual([c.kwargs["bundle_id"] for c in ff.call_args_list], [9])
        self.assertNotIn(9, core._fontpack_failed)

    def test_any_writer_of_the_file_setting_queues_the_write(self):
        # The settings dialog and `polyctl settings set` reach the device only
        # through note_settings_changed(); a file set there must also be written
        # at an equal version.
        values = {"emoji_search_dict_file": "/x/mine.plyd"}
        calls = []
        core = types.SimpleNamespace(
            _BRIGHTNESS_SETTING_KEYS=PolyCore._BRIGHTNESS_SETTING_KEYS,
            _GENERIC_ICON_SETTING_KEYS=PolyCore._GENERIC_ICON_SETTING_KEYS,
            _fw_actions_allowed=lambda: True,
            sync_fontpack=lambda force=False: calls.append(force),
            keeb=types.SimpleNamespace(fontpack_bundle_versions={9: 0}),
            _fontpack_failed={},
            poly_settings=types.SimpleNamespace(get=lambda k: values.get(k)))
        core._has_emojidict_slot = lambda: PolyCore._has_emojidict_slot(core)
        PolyCore.note_settings_changed(core, ["emoji_search_dict_file"])
        self.assertIn(9, core._fontpack_failed)
        self.assertEqual(calls, [False])

    def test_a_file_chosen_while_disconnected_is_written_at_reconnect(self):
        # Chosen with no keyboard: nothing is flashed now, but the retry entry is
        # kept, so the connect-time pass writes the file at an equal version.
        with tempfile.TemporaryDirectory() as tmp:
            path = self._user_file(tmp)
            ver = __import__("struct").unpack_from("<I", open(path, "rb").read(), 8)[0]
            core = self._core("en", device_versions={0: 2, 5: 3, 9: ver}, user_file=path)
            core._BRIGHTNESS_SETTING_KEYS = PolyCore._BRIGHTNESS_SETTING_KEYS
            core._GENERIC_ICON_SETTING_KEYS = PolyCore._GENERIC_ICON_SETTING_KEYS
            core._fw_actions_allowed = lambda: False          # disconnected or paused
            core._has_emojidict_slot = lambda: PolyCore._has_emojidict_slot(core)
            synced = []
            core.sync_fontpack = lambda force=False: synced.append(force)
            PolyCore.note_settings_changed(core, ["emoji_search_dict_file"])
            self.assertEqual(synced, [])
            self.assertIn(9, core._fontpack_failed)
            # Reconnect: the auto pass runs with the keyboard at an equal version.
            with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
                 patch("polyhost.device.hid_fontpack.flash_fontpack",
                       return_value=(True, "ok", "ok")) as ff:
                PolyCore._fontpack_flash_bundles_job(core, None, auto=True)
        self.assertEqual([c.kwargs["bundle_id"] for c in ff.call_args_list], [9])
        self.assertNotIn(9, core._fontpack_failed)

    def test_a_failed_write_of_a_user_file_keeps_the_retry(self):
        # The keyboard still reports the old build's version, which equals the new
        # build's: a failed COMMIT must not read as the new file having landed.
        with tempfile.TemporaryDirectory() as tmp:
            path = self._user_file(tmp)
            ver = __import__("struct").unpack_from("<I", open(path, "rb").read(), 8)[0]
            core = self._core("en", device_versions={0: 2, 5: 3, 9: ver}, user_file=path)
            core.keeb.query_id = lambda: (True, None)
            core._fontpack_failed[9] = "dictionary file chosen, not written yet"
            with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
                 patch("polyhost.device.hid_fontpack.flash_fontpack",
                       return_value=(False, "commit lost", hid_fontpack.COMMIT_UNSPEC)):
                PolyCore._fontpack_flash_bundles_job(core, None, auto=True)
        self.assertIn(9, core._fontpack_failed)

    def test_post_flash_check_needs_the_exact_dictionary(self):
        # A failed COMMIT while slot 9 still holds German (v257) must not read as
        # English (v1) having landed; a font bundle may read newer.
        core = self._core("en", device_versions={9: (1 << 8) | 1, 0: 3})
        core.keeb.query_id = lambda: (True, None)
        en = {"id": "emojidict", "index": 9, "kind": "emojidict", "content_version": 1}
        font = {"id": "symbols", "index": 0, "content_version": 2}
        self.assertFalse(PolyCore._verify_flashed_bundle(core, en, hid_fontpack.COMMIT_NO_SLAVE, "")[0])
        self.assertTrue(PolyCore._verify_flashed_bundle(core, font, hid_fontpack.COMMIT_NO_SLAVE, "")[0])

    def test_choose_refuses_a_file_that_is_not_a_dictionary(self):
        from polyhost.device import hid_fontpack
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.plyd")
            with open(path, "wb") as f:
                f.write(hid_fontpack.build_empty_pack())
            core, store, calls = self._choose_core()
            ok, msg = PolyCore.emoji_search_choose(core, path=path)
        self.assertFalse(ok)
        self.assertIn("not an emoji search dictionary", msg)
        self.assertEqual((store["emoji_search_dict_file"], calls), ("", []))

    def test_choosing_a_shipped_id_stops_using_the_file(self):
        core, store, calls = self._choose_core(user_file="/x/mine.plyd")
        self.assertEqual(PolyCore.emoji_search_choose(core, dict_id="ru"), (True, "ru"))
        self.assertEqual((store["emoji_search_dict"], store["emoji_search_dict_file"]), ("ru", ""))
        self.assertFalse(PolyCore.emoji_search_choose(core, dict_id="xx")[0])

    def test_choosing_a_dictionary_flashes_it(self):
        calls = []
        core = types.SimpleNamespace(
            _BRIGHTNESS_SETTING_KEYS=PolyCore._BRIGHTNESS_SETTING_KEYS,
            _GENERIC_ICON_SETTING_KEYS=PolyCore._GENERIC_ICON_SETTING_KEYS,
            _fw_actions_allowed=lambda: True,
            sync_fontpack=lambda force=False: calls.append(force),
            keeb=types.SimpleNamespace(fontpack_bundle_versions={0: 2}),
            _fontpack_failed={},
            poly_settings=types.SimpleNamespace(get=lambda k: None))
        core._has_emojidict_slot = lambda: PolyCore._has_emojidict_slot(core)
        PolyCore.note_settings_changed(core, ["emoji_search_dict"])
        self.assertEqual(calls, [], "no slot 9: the pass would flash only other bundles")
        core.keeb.fontpack_bundle_versions = {0: 2, 9: 0}
        PolyCore.note_settings_changed(core, ["emoji_search_dict"])
        self.assertEqual(calls, [False])
        PolyCore.note_settings_changed(core, ["emoji_search_dict_file"])
        self.assertEqual(calls, [False, False])
        self.assertNotIn(9, core._fontpack_failed, "clearing the file queues no forced write")
        PolyCore.note_settings_changed(core, ["fontpack_auto_flash"])
        self.assertEqual(calls, [False, False], "other settings must not flash it")


@unittest.skipUnless(_HAVE_CORE, "PolyCore deps not installed")
class TestFontpackAbiGate(unittest.TestCase):
    """A keyboard on another font-pack ABI refuses every bundle after BEGIN has
    erased its slot, so nothing is flashed to it (field 2026-12-17)."""

    def _run(self, device_abi, auto=True, passes=1):
        core = _fake_core(device_versions={0: 1, 5: 1}, device_abi=device_abi)
        flashed = []
        with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
             patch.object(hid_fontpack, "flash_fontpack",
                          side_effect=lambda hid, path, **kw: flashed.append(kw["bundle_id"]) or (True, "ok", hid_fontpack.COMMIT_OK)):
            for _ in range(passes):
                core._fontpack_flash_bundles_job(None, auto=auto)
        return core, flashed

    def test_other_abi_flashes_nothing_and_says_why(self):
        core, flashed = self._run(hid_fontpack.FONTPACK_ABI_VERSION - 1)
        self.assertEqual(flashed, [])
        done = [p for n, p in core._emitted if n == "fontpack_flash_done"]
        self.assertEqual(len(done), 1)
        self.assertFalse(done[0]["ok"])
        self.assertTrue(done[0]["abi_mismatch"])
        self.assertIn("Update the keyboard firmware", done[0]["msg"])

    def test_newer_keyboard_asks_for_a_newer_host(self):
        core, flashed = self._run(hid_fontpack.FONTPACK_ABI_VERSION + 1)
        self.assertEqual(flashed, [])
        msg = next(p for n, p in core._emitted if n == "fontpack_flash_done")["msg"]
        self.assertIn("Update PolyKybd Host", msg)
        self.assertNotIn("Update the keyboard firmware", msg)

    def test_auto_pass_notifies_once(self):
        core, flashed = self._run(hid_fontpack.FONTPACK_ABI_VERSION - 1, passes=3)
        self.assertEqual(flashed, [])
        self.assertEqual(sum(1 for n, _ in core._emitted if n == "fontpack_flash_done"), 1)

    def test_single_flash_is_checked_too(self):
        # polyctl fontpack flash <id>, the inspector and a file go through
        # _flash_fontpack_checked, not the bundle pass.
        for abi, called in ((hid_fontpack.FONTPACK_ABI_VERSION - 1, False),
                            (hid_fontpack.FONTPACK_ABI_VERSION, True), (None, False)):
            with self.subTest(abi=abi):
                core = _fake_core(device_abi=abi)
                with patch.object(hid_fontpack, "flash_fontpack",
                                  return_value=(True, "ok", hid_fontpack.COMMIT_OK)) as fl:
                    ok, msg, status = PolyCore._flash_fontpack_checked(core, "/x/icons.plyi", 8, None, [False])
                self.assertEqual(fl.called, called)
                if not called:
                    self.assertEqual((ok, status), (False, "validate"))
                    self.assertIn("Update the keyboard firmware" if abi is not None
                                  else "did not report", msg)

    def test_same_abi_flashes_the_stale_bundles(self):
        _core, flashed = self._run(hid_fontpack.FONTPACK_ABI_VERSION)
        self.assertEqual(flashed, [0, 5])

    def test_unknown_abi_flashes_nothing(self):
        # A lost status reply does not mean BEGIN is lost too, and BEGIN erases.
        core, flashed = self._run(None)
        self.assertEqual(flashed, [])
        done = [p for n, p in core._emitted if n == "fontpack_flash_done"]
        self.assertEqual(len(done), 1)
        self.assertFalse(done[0]["ok"])
        self.assertIn("did not report", done[0]["msg"])

    def test_status_is_asked_again_before_giving_up(self):
        replies = iter([(False, {}), (True, {"abi": hid_fontpack.FONTPACK_ABI_VERSION})])
        core = types.SimpleNamespace(keeb=types.SimpleNamespace(hid=object()),
                                     _ABI_STATUS_TRIES=PolyCore._ABI_STATUS_TRIES)
        with patch.object(hid_fontpack, "get_fontpack_status", side_effect=lambda h: next(replies)):
            self.assertEqual(PolyCore._device_fontpack_abi(core), hid_fontpack.FONTPACK_ABI_VERSION)
        calls = []
        with patch.object(hid_fontpack, "get_fontpack_status",
                          side_effect=lambda h: calls.append(1) or (False, {})):
            self.assertIsNone(PolyCore._device_fontpack_abi(core))
        self.assertEqual(len(calls), PolyCore._ABI_STATUS_TRIES)


    def test_wipe_is_checked_too(self):
        # The wipe sentinel carries this host's ABI: a keyboard on another ABI would
        # erase each slot at BEGIN and refuse at COMMIT, so nothing is sent.
        for abi, called in ((hid_fontpack.FONTPACK_ABI_VERSION - 1, False),
                            (hid_fontpack.FONTPACK_ABI_VERSION, True)):
            with self.subTest(abi=abi):
                core = _fake_core(device_abi=abi)
                with patch("polyhost.services.fontpack_bundle.load_bundle_manifest", return_value=_MANIFEST), \
                     patch.object(hid_fontpack, "flash_fontpack",
                                  return_value=(True, "ok", hid_fontpack.COMMIT_OK)) as fl:
                    PolyCore._fontpack_wipe_job(core, None)
                self.assertEqual(fl.called, called)
                if not called:
                    done = [pl for n, pl in core._emitted if n == "fontpack_flash_done"]
                    self.assertEqual(len(done), 1)
                    self.assertTrue(done[0]["abi_mismatch"])
                    self.assertFalse(core._fontpack_flash_in_progress)

if __name__ == "__main__":
    unittest.main()
