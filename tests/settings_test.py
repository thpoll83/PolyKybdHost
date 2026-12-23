"""The file-only `read_setting` helper.

main_app reads `developer_mode` before logging and without constructing
PolySettings, and it must never raise: a missing, empty or malformed config is
a normal state.
"""
import os
import tempfile
import unittest
from unittest import mock

from polyhost import settings


class ReadSettingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "settings.yaml")
        patcher = mock.patch.object(settings, "settings_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_reads_a_persisted_value(self):
        self._write("developer_mode: true\ndaemon_mode: false\n")
        self.assertIs(settings.read_setting("developer_mode", False), True)
        self.assertIs(settings.read_setting("daemon_mode", True), False)

    def test_missing_file_returns_the_default(self):
        self.assertEqual(settings.read_setting("developer_mode", False), False)
        self.assertEqual(settings.read_setting("not_a_real_setting", "fallback"),
                         "fallback")

    def test_a_KNOWN_key_falls_back_to_the_SHIPPED_default_not_the_callers(self):
        """The file holds only chosen values, so an absent key is normal; a
        caller's own fallback must not override a changed default."""
        self._write("daemon_mode: true\n")
        with mock.patch.dict(settings.DEFAULT_SETTINGS, {"developer_mode": True}):
            self.assertIs(settings.read_setting("developer_mode", False), True)

    def test_missing_key_returns_the_default(self):
        # An older config predating the key — must not blow up the launch.
        self._write("daemon_mode: true\n")
        self.assertIs(settings.read_setting("developer_mode", False), False)

    def test_malformed_yaml_returns_the_default(self):
        self._write("developer_mode: [unclosed\n")
        self.assertIs(settings.read_setting("developer_mode", False), False)

    def test_non_mapping_yaml_returns_the_default(self):
        # A file that parses but isn't a mapping would break .get().
        self._write("- just\n- a list\n")
        self.assertIs(settings.read_setting("developer_mode", False), False)

    def test_empty_file_returns_the_default(self):
        self._write("")
        self.assertIs(settings.read_setting("developer_mode", False), False)

    def test_does_not_create_the_file(self):
        # PolySettings() would write it; the early lookup must leave the disk alone.
        settings.read_setting("developer_mode", False)
        self.assertFalse(os.path.exists(self.path))


class DeveloperModeDefaultTest(unittest.TestCase):
    def test_developer_mode_is_a_known_key_and_defaults_off(self):
        # polyctl settings set developer_mode true relies on it being in defaults
        # (load() drops any key that isn't).
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("polyhost.settings.user_config_dir", return_value=tmp):
                s = settings.PolySettings()
        self.assertIn("developer_mode", s.defaults)
        self.assertIs(s.get("developer_mode"), False)


class ConcurrentWriterTest(unittest.TestCase):
    """The core daemon and the tray client hold settings at once, so a
    whole-file rewrite from a stale copy reverts the other's work (the
    telemetry install id was wiped and one machine counted as two installs).
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(
            settings, "user_config_dir", return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_stale_writer_does_not_revert_the_other_process(self):
        daemon = settings.PolySettings()          # loads, install id == ""
        gui = settings.PolySettings()
        self.assertEqual(daemon.get("telemetry_install_id"), "")

        # The GUI generates and persists the id.
        gui.collection["telemetry_install_id"] = "d54c3950600b426fa5d7e3fa65f14ca3"
        gui.save()

        # The daemon saves minutes later from its stale copy. It must not
        # reimpose the empty id it loaded before the GUI wrote.
        daemon.save()
        self.assertEqual(
            settings.read_setting("telemetry_install_id"),
            "d54c3950600b426fa5d7e3fa65f14ca3")

    def test_a_mirrored_value_is_not_a_change_of_this_process(self):
        daemon = settings.PolySettings()
        gui = settings.PolySettings()
        daemon.collection["ui_theme"] = "dark"       # set by the GUI over RPC
        daemon.save()
        gui.mirror("ui_theme", "dark")
        self.assertEqual(gui.get("ui_theme"), "dark")

        daemon.collection["ui_theme"] = "light"      # then by another client
        daemon.save()
        gui.collection["browser_report_port"] = 10000
        gui.save()
        self.assertEqual(settings.read_setting("ui_theme"), "light")

        gui.mirror("ui_theme", "dark")
        gui.collection["ui_theme"] = "auto"          # a change after it still counts
        gui.save()
        self.assertEqual(settings.read_setting("ui_theme"), "auto")

    def test_each_process_keeps_its_own_change(self):
        """A merge per key, not per file: both writers' edits survive."""
        daemon = settings.PolySettings()
        gui = settings.PolySettings()

        gui.collection["browser_report_port"] = 10000
        gui.save()
        daemon.collection["hid_reconnect_retries"] = 9
        daemon.save()

        self.assertEqual(settings.read_setting("browser_report_port"), 10000)
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 9)

    def test_saving_picks_up_the_other_process_change(self):
        daemon = settings.PolySettings()
        gui = settings.PolySettings()
        gui.collection["browser_report_port"] = 10000
        gui.save()

        daemon.save()
        self.assertEqual(daemon.get("browser_report_port"), 10000)

    def test_an_explicit_change_still_wins_over_the_file(self):
        a = settings.PolySettings()
        b = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 3
        a.save()
        b.collection["hid_reconnect_retries"] = 7      # b changed it too, later
        b.save()
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 7)

    def test_restore_defaults_overwrites_every_key(self):
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.collection["browser_report_port"] = 10000
        a.save()
        a.restore_defaults()
        self.assertEqual(settings.read_setting("hid_reconnect_retries"),
                         a.defaults["hid_reconnect_retries"])
        self.assertEqual(settings.read_setting("browser_report_port"),
                         a.defaults["browser_report_port"])

    def test_restore_defaults_does_not_alias_the_defaults_table(self):
        """`collection = self.defaults` would make every later write mutate the
        defaults this process compares against, including save()'s merge."""
        a = settings.PolySettings()
        a.restore_defaults()
        a.collection["hid_reconnect_retries"] = 42
        self.assertNotEqual(a.defaults["hid_reconnect_retries"], 42)

    def test_save_is_atomic_leaving_no_temp_file_behind(self):
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 4
        a.save()
        leftovers = [n for n in os.listdir(self._tmp.name) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        # And the file it left is complete, parseable YAML.
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 4)

    def test_an_unreadable_file_does_not_break_a_save(self):
        """A save must never take the host down over a transiently unreadable
        config."""
        a = settings.PolySettings()
        with open(a.path, "w", encoding="utf-8") as f:
            f.write("{{{ not yaml")
        a.collection["hid_reconnect_retries"] = 5
        a.save()
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 5)

    def test_an_unreadable_file_does_not_RESET_the_other_settings(self):
        """`None` and `{}` from _read_file differ: merging against `{}` resets every
        unchanged key to its default after one read error (Greptile, #245)."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.collection["browser_report_port"] = 10000
        a.save()

        b = settings.PolySettings()          # loads both customised values
        with open(b.path, "w", encoding="utf-8") as f:
            f.write("{{{ not yaml")          # now the file cannot be read
        b.collection["irradiance_gamma"] = b.collection.get("brightness_gamma")
        b.collection["brightness_gamma"] = 2.0
        b.save()

        # The key we changed is persisted, and the two we did NOT change must
        # survive as the user's values rather than snapping back to defaults.
        self.assertEqual(settings.read_setting("brightness_gamma"), 2.0)
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 9)
        self.assertEqual(settings.read_setting("browser_report_port"), 10000)
        self.assertNotEqual(a.defaults["hid_reconnect_retries"], 9)   # a real contrast

    def test_startup_on_an_unreadable_file_preserves_it(self):
        """Startup degrades to defaults on a corrupt settings.yaml and saves at
        once, so the file must be preserved first (Greptile, #246)."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        corrupt = "{{{ not yaml\nbrightness_gamma: 7\n"
        with open(a.path, "w", encoding="utf-8") as f:
            f.write(corrupt)

        settings.PolySettings()          # a normal startup on the bad file

        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertEqual(len(kept), 1, f"original not preserved: {os.listdir(self._tmp.name)}")
        with open(os.path.join(self._tmp.name, kept[0]), encoding="utf-8") as f:
            self.assertEqual(f.read(), corrupt)   # byte-for-byte, hand-recoverable
        # And the app still came up, on defaults.
        self.assertEqual(settings.read_setting("hid_reconnect_retries"),
                         a.defaults["hid_reconnect_retries"])

    def test_a_SAVE_over_an_unreadable_file_preserves_it_too(self):
        """⚠️ A save must also preserve an unreadable file: `_read_file()` answers
        `None` both for "nothing there" and "cannot read", and the save wrote over
        the only copy (Greptile, #240)."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        corrupt = "{{{ not yaml\nbrightness_gamma: 7\n"
        with open(a.path, "w", encoding="utf-8") as f:
            f.write(corrupt)

        a.collection["browser_report_port"] = 10001
        a.save()

        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertEqual(len(kept), 1,
                         f"the save destroyed it: {os.listdir(self._tmp.name)}")
        with open(os.path.join(self._tmp.name, kept[0]), encoding="utf-8") as f:
            self.assertEqual(f.read(), corrupt)   # byte-for-byte, recoverable
        # And the save still landed -- losing the write is not the alternative.
        self.assertEqual(settings.read_setting("browser_report_port"), 10001)

    def test_a_RESET_over_an_unreadable_file_preserves_it_too(self):
        """restore_defaults() skips the merge, not the move-aside (Revix, #393)."""
        a = settings.PolySettings()
        corrupt = "{{{ not yaml\nbrightness_gamma: 7\n"
        with open(a.path, "w", encoding="utf-8") as f:
            f.write(corrupt)
        a.restore_defaults()
        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertEqual(len(kept), 1,
                         f"the reset destroyed it: {os.listdir(self._tmp.name)}")
        with open(os.path.join(self._tmp.name, kept[0]), encoding="utf-8") as f:
            self.assertEqual(f.read(), corrupt)

    def test_a_SECOND_corruption_does_not_DESTROY_the_first_copy(self):
        """⚠️ The kept name had one-second resolution and `os.replace` overwrites,
        so two corruptions in one second destroyed the first copy (Greptile, #248).

        The stamp is pinned rather than raced for. Two sequential corruptions; the
        concurrent case was already safe.
        """
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()

        first = "{{{ not yaml -- the FIRST corruption\n"
        second = "{{{ not yaml -- the SECOND corruption, a moment later\n"
        with mock.patch.object(settings.time, "strftime",
                               return_value="20260101-000000"):
            for corrupt in (first, second):
                with open(a.path, "w", encoding="utf-8") as f:
                    f.write(corrupt)
                settings.PolySettings()      # preserves, then saves defaults

        kept = sorted(n for n in os.listdir(self._tmp.name)
                      if ".unreadable-" in n)
        self.assertEqual(len(kept), 2,
                         f"a copy was overwritten: {os.listdir(self._tmp.name)}")
        bodies = set()
        for name in kept:
            with open(os.path.join(self._tmp.name, name), encoding="utf-8") as f:
                bodies.add(f.read())
        # BOTH are recoverable, byte-for-byte -- not just the newer one.
        self.assertEqual(bodies, {first, second})

    def test_an_ABSENT_file_is_not_treated_as_unreadable(self):
        """The ordinary first save leaves no stray `.unreadable-` file.

        ⚠️ Asserted on the call: on a missing path `os.replace` fails, is caught and
        leaves no file, so a clean directory proves nothing."""
        from unittest import mock
        a = settings.PolySettings()
        os.unlink(a.path)
        a.collection["hid_reconnect_retries"] = 7
        with mock.patch.object(a, "_preserve_unreadable") as preserve:
            a.save()
        preserve.assert_not_called()
        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertEqual(kept, [])
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 7)

    def test_VALID_yaml_of_the_wrong_shape_is_unreadable_not_absent(self):
        """A file holding a list or a bare string parses but is useless; it has
        bytes, so it is preserved."""
        from unittest import mock
        a = settings.PolySettings()
        a.save()
        wrong = "- hid_reconnect_retries\n- brightness_gamma\n"
        with open(a.path, "w", encoding="utf-8") as f:
            f.write(wrong)
        a.collection["hid_reconnect_retries"] = 6
        with mock.patch.object(a, "_preserve_unreadable",
                               wraps=a._preserve_unreadable) as preserve:
            a.save()
        preserve.assert_called_once_with()
        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertEqual(len(kept), 1)
        with open(os.path.join(self._tmp.name, kept[0]), encoding="utf-8") as f:
            self.assertEqual(f.read(), wrong)
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 6)

    def test_the_file_is_preserved_ONCE_not_on_every_save(self):
        """A second save finds nothing to preserve, or a corrupt file becomes a
        directory of dated copies."""
        a = settings.PolySettings()
        a.save()
        with open(a.path, "w", encoding="utf-8") as f:
            f.write("{{{ not yaml")
        a.collection["hid_reconnect_retries"] = 3
        a.save()
        a.collection["hid_reconnect_retries"] = 4
        a.save()
        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertEqual(len(kept), 1)
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 4)

    def test_INVALID_UTF8_is_unreadable_rather_than_an_exception(self):
        """⚠️ `UnicodeDecodeError` is a ValueError, not an OSError, and escaped
        `_read_file`, crashing the constructor and `save()`. A truncated multi-byte
        write is the commonest corruption (Greptile P1, #249)."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        corrupt = b"hid_reconnect_retries: 4\n\xff\xfe not utf-8\n"
        with open(a.path, "wb") as f:
            f.write(corrupt)

        self.assertEqual(a._read_file_ex(), (None, a.READ_UNREADABLE))

        b = settings.PolySettings()          # startup must not raise
        b.collection["browser_report_port"] = 10003
        b.save()                             # nor must the save
        self.assertEqual(settings.read_setting("browser_report_port"), 10003)
        kept = [n for n in os.listdir(self._tmp.name) if ".unreadable-" in n]
        self.assertTrue(kept, "the undecodable original was not preserved")
        with open(os.path.join(self._tmp.name, kept[0]), "rb") as f:
            self.assertEqual(f.read(), corrupt)   # byte-for-byte, recoverable

    @staticmethod
    def _preservation_cannot_reserve_a_name():
        """Obstruct only `_preserve_unreadable`'s own `mkstemp` reservation.

        ⚠️ Shared by both callers so a mechanism change cannot fix only one
        (Sourcery, #253). Scoped to that call so `_save_merged`'s temp write still
        works. A read-only dir is no obstruction for root.

        Returns ``(patcher, refused)``. ⚠️ Assert `refused` is truthy: "no backup
        file appeared" is also true when preservation is never called.
        """
        real_mkstemp = tempfile.mkstemp
        refused = []

        def side_effect(*args, **kwargs):
            if "unreadable" in kwargs.get("prefix", ""):
                refused.append(kwargs["prefix"])
                raise OSError(13, "Permission denied")
            return real_mkstemp(*args, **kwargs)

        return (mock.patch.object(settings.tempfile, "mkstemp",
                                  side_effect=side_effect), refused)

    def test_a_save_ABORTS_when_the_original_cannot_be_preserved(self):
        """⚠️ `_preserve_unreadable` swallows its OSError, so the save carried on
        and destroyed the file (Greptile P1, #249).

        The save stands down, loudly, and the value stays pending: an unparseable
        file can only be recovered by hand, while a lost save can be redone."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        corrupt = "{{{ not yaml\nbrightness_gamma: 7\n"
        with open(a.path, "w", encoding="utf-8") as f:
            f.write(corrupt)

        # ⚠️ The kept name is random (`mkstemp`), so the obstruction is the syscall,
        # scoped to the preservation so the save does not abort on its own writer.
        obstruction, refused = self._preservation_cannot_reserve_a_name()
        with obstruction:
            a.collection["browser_report_port"] = 10004
            a.save()
        self.assertTrue(refused, "preservation was never attempted")

        with open(a.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), corrupt, "the save destroyed the original")
        self.assertEqual(a.collection["browser_report_port"], 10004)  # still pending

    def test_the_CONSTRUCTOR_still_comes_up_when_preservation_fails(self):
        """Startup must return a usable PolySettings, so only the save path gates
        on the preserve result."""
        a = settings.PolySettings()
        a.save()
        with open(a.path, "w", encoding="utf-8") as f:
            f.write("{{{ not yaml")
        obstruction, refused = self._preservation_cannot_reserve_a_name()
        with obstruction:
            b = settings.PolySettings()      # must not raise
        self.assertEqual(b.get("hid_reconnect_retries"),
                         b.defaults["hid_reconnect_retries"])
        # ⚠️ Without this the test is vacuous: preservation can succeed and startup
        # survives anyway (Sourcery, #253). Two calls: the constructor and its save;
        # "at least one" passes with the constructor skipping preservation.
        self.assertEqual(len(refused), 2,
                         "expected the CONSTRUCTOR and its save to each attempt "
                         f"preservation; got {len(refused)}")
        self.assertEqual([n for n in os.listdir(self._tmp.name)
                          if ".unreadable-" in n], [],
                         "preservation SUCCEEDED -- this test proves nothing")

    def test_an_unknown_key_never_reaches_the_file(self):
        """`mine` is applied after _normalize, so it must be re-filtered or an
        unknown key is written and never dropped (Greptile, #246)."""
        a = settings.PolySettings()
        a.collection["not_a_real_setting"] = "x"
        a.save()
        self.assertIsNone(settings.read_setting("not_a_real_setting"))

    def test_each_save_uses_its_own_temp_file(self):
        """The lock is best effort, so two threads in one process can both be
        writing — a pid-based temp name would have them share one path."""
        a = settings.PolySettings()
        seen = []
        real = settings.tempfile.mkstemp

        def _watch(**kw):
            fd, path = real(**kw)
            seen.append(path)
            return fd, path

        with mock.patch.object(settings.tempfile, "mkstemp", _watch):
            a.collection["hid_reconnect_retries"] = 3
            a.save()
            a.collection["hid_reconnect_retries"] = 4
            a.save()
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0], seen[1])
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 4)

    def test_a_save_holds_the_settings_lock(self):
        """read -> merge -> replace needs a cross-process lock, or two saves read
        the same base and the second discards the first (Greptile, #245)."""
        from polyhost.util import filelock

        a = settings.PolySettings()
        seen = []
        real = filelock.try_lock

        def _watch(fd):
            got = real(fd)
            seen.append(got)
            return got

        with mock.patch.object(filelock, "try_lock", _watch):
            a.collection["hid_reconnect_retries"] = 6
            a.save()
        self.assertTrue(seen and seen[0], "save() did not take the settings lock")
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 6)

    def test_a_wedged_lock_still_lets_the_save_through(self):
        """Best effort on purpose — losing a save to a stuck lock holder is
        worse than the rare interleaving the lock prevents."""
        from polyhost.util import filelock

        a = settings.PolySettings()
        with mock.patch.object(filelock, "try_lock", return_value=False), \
             mock.patch.object(settings, "SAVE_LOCK_TIMEOUT_S", 0):
            a.collection["hid_reconnect_retries"] = 7
            a.save()
        self.assertEqual(settings.read_setting("hid_reconnect_retries"), 7)



class ChosenValuesOnlyTest(unittest.TestCase):
    """The file holds only chosen values, so a changed default reaches
    everyone who never set that key."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(
            settings, "user_config_dir", return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = os.path.join(self._tmp.name, settings.CONFIG_FILENAME)

    def file(self):
        import yaml
        with open(self.path, encoding="utf-8") as f:
            return yaml.safe_load(f)

    def test_a_fresh_file_holds_no_defaults(self):
        settings.PolySettings()
        self.assertEqual(self.file(), {settings.SETTINGS_FORMAT_KEY:
                                       settings.SETTINGS_FORMAT})

    def test_only_the_CHANGED_key_is_written(self):
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        self.assertEqual(self.file(), {settings.SETTINGS_FORMAT_KEY:
                                       settings.SETTINGS_FORMAT,
                                       "hid_reconnect_retries": 9})

    def test_a_CHANGED_DEFAULT_reaches_a_key_nobody_set(self):
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        with mock.patch.dict(settings.DEFAULT_SETTINGS,
                             {"browser_report_port": 12345,
                              "hid_reconnect_retries": 1}):
            b = settings.PolySettings()
            self.assertEqual(b.get("browser_report_port"), 12345)
            self.assertEqual(settings.read_setting("browser_report_port"), 12345)
            self.assertEqual(b.get("hid_reconnect_retries"), 9, "a choice stays")

    def test_set_all_with_UNCHANGED_values_pins_nothing(self):
        """The settings dialog hands back every key; only the changed ones
        are choices."""
        a = settings.PolySettings()
        everything = dict(a.get_all())
        everything["hid_reconnect_retries"] = 9
        a.set_all(everything)
        self.assertEqual(set(self.file()) - {settings.SETTINGS_FORMAT_KEY},
                         {"hid_reconnect_retries"})

    def test_an_OLD_format_file_keeps_only_what_differs_from_the_default(self):
        import yaml
        old = dict(settings.DEFAULT_SETTINGS)
        old["hid_reconnect_retries"] = 9                 # a real choice
        with open(self.path, "w", encoding="utf-8") as f:
            yaml.safe_dump(old, f)
        a = settings.PolySettings()                      # loads and saves
        self.assertEqual(a.get_all(), {**settings.DEFAULT_SETTINGS,
                                       "hid_reconnect_retries": 9})
        self.assertEqual(self.file(), {settings.SETTINGS_FORMAT_KEY:
                                       settings.SETTINGS_FORMAT,
                                       "hid_reconnect_retries": 9})

    def test_an_old_format_file_written_by_ANOTHER_process_is_migrated_too(self):
        import yaml
        a = settings.PolySettings()
        old = dict(settings.DEFAULT_SETTINGS, browser_report_port=10000)
        with open(self.path, "w", encoding="utf-8") as f:
            yaml.safe_dump(old, f)                       # an older host saved
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        self.assertEqual(set(self.file()) - {settings.SETTINGS_FORMAT_KEY},
                         {"browser_report_port", "hid_reconnect_retries"})

    def test_restore_defaults_EMPTIES_the_file(self):
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        a.restore_defaults()
        self.assertEqual(self.file(), {settings.SETTINGS_FORMAT_KEY:
                                       settings.SETTINGS_FORMAT})
        a.collection["browser_report_port"] = 10000      # and saving still works
        a.save()
        self.assertEqual(set(self.file()) - {settings.SETTINGS_FORMAT_KEY},
                         {"browser_report_port"})

    def test_a_value_set_BACK_to_the_default_stays_a_choice(self):
        """Choosing today's default pins it, if the default moves later."""
        a = settings.PolySettings()
        default = a.defaults["hid_reconnect_retries"]
        a.collection["hid_reconnect_retries"] = default + 1
        a.save()
        a.collection["hid_reconnect_retries"] = default
        a.save()
        self.assertEqual(self.file().get("hid_reconnect_retries"), default)


class ReplaceRetryTest(unittest.TestCase):
    """Windows refuses to replace a file another process has open (daemon,
    virus scanner); `PermissionError: [WinError 5]` killed the tray at startup."""

    def test_windows_retries_until_the_holder_lets_go(self):
        calls = []

        def flaky(src, dst):
            calls.append((src, dst))
            if len(calls) < 3:
                raise PermissionError(13, "Access is denied")

        slept = []
        with mock.patch.object(settings.os, "replace", side_effect=flaky):
            settings._replace("a", "b", platform="win32", sleep=slept.append)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(slept), 2)

    def test_windows_gives_up_after_the_last_attempt(self):
        with mock.patch.object(settings.os, "replace",
                               side_effect=PermissionError(13, "denied")) as rep:
            with self.assertRaises(PermissionError):
                settings._replace("a", "b", platform="win32", sleep=lambda _s: None)
        self.assertEqual(rep.call_count, settings.REPLACE_ATTEMPTS)

    def test_other_platforms_do_not_retry(self):
        """There a PermissionError means the permissions are wrong, which no
        amount of waiting fixes."""
        with mock.patch.object(settings.os, "replace",
                               side_effect=PermissionError(13, "denied")) as rep:
            with self.assertRaises(PermissionError):
                settings._replace("a", "b", platform="linux",
                                  sleep=lambda _s: self.fail("slept"))
        self.assertEqual(rep.call_count, 1)


class _TempConfigDirCase(unittest.TestCase):
    """A config dir of its own, plus a way to make the final replace fail."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.object(
            settings, "user_config_dir", return_value=self._tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _replace_refused(self):
        return mock.patch.object(settings, "_replace",
                                 side_effect=PermissionError(13, "Access is denied"))


class SaveFailureTest(_TempConfigDirCase):
    def test_the_CONSTRUCTOR_survives_a_save_that_cannot_land(self):
        """The field crash: PolySettings() raised out of PolyHost.__init__."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        with self._replace_refused() as refused:
            b = settings.PolySettings()          # must not raise
        self.assertTrue(refused.called, "the failing replace was never reached")
        self.assertEqual(b.get("hid_reconnect_retries"), 9)

    def test_a_failed_save_keeps_the_change_for_the_next_one(self):
        a = settings.PolySettings()
        with self._replace_refused() as refused:
            a.collection["browser_report_port"] = 10004
            a.save()                             # must not raise
        self.assertTrue(refused.called)
        with open(a.path, encoding="utf-8") as f:
            self.assertNotIn("10004", f.read(), "the refused save landed anyway")

        a.save()                                 # the holder has let go
        with open(a.path, encoding="utf-8") as f:
            self.assertIn("browser_report_port: 10004", f.read())


    def test_a_change_after_a_FAILED_reset_survives_the_retry(self):
        """The reset stays pending after a failed save; the next save carries
        out the reset AND keeps what was changed since (CodeRabbit, #393)."""
        a = settings.PolySettings()
        a.collection["hid_reconnect_retries"] = 9
        a.save()
        with self._replace_refused() as refused:
            a.restore_defaults()
        self.assertTrue(refused.called)
        a.collection["browser_report_port"] = 10004
        a.save()
        import yaml
        with open(a.path, encoding="utf-8") as f:
            on_disk = yaml.safe_load(f)
        self.assertEqual(on_disk, {settings.SETTINGS_FORMAT_KEY:
                                   settings.SETTINGS_FORMAT,
                                   "browser_report_port": 10004})


class SaveReportsFailureTest(_TempConfigDirCase):
    """save() never raises, so it must report a failed write: other components
    read privacy switches from the file (CodeRabbit, #278)."""

    def test_save_and_set_all_report_whether_they_wrote(self):
        a = settings.PolySettings()
        self.assertTrue(a.save())
        with self._replace_refused():
            self.assertFalse(a.set_all(dict(a.collection, browser_report_port=10005)))
        self.assertTrue(a.save())

    def test_a_config_dir_that_cannot_be_created_does_not_raise(self):
        """filelock.exclusive created the directory OUTSIDE its try, so this one
        failure still escaped save()."""
        a = settings.PolySettings()
        with mock.patch.object(settings.filelock.os, "makedirs",
                               side_effect=PermissionError(13, "denied")) as mk, \
                self._replace_refused():
            self.assertFalse(a.save())               # must not raise
        self.assertTrue(mk.called, "the directory was never created")


class ChangeLogTest(_TempConfigDirCase):
    """Every saved change is logged with its old value, new value and writer, so
    a setting nobody remembers changing can be traced (2026-11-08)."""

    def _lines(self, cm):
        return [r.getMessage() for r in cm.records if r.getMessage().startswith("Settings: ")]

    def test_a_changed_key_is_logged_with_old_new_and_source(self):
        a = settings.PolySettings()
        with self.assertLogs("PolyHost", level="INFO") as cm:
            a.set_all(dict(a.collection, fontpack_auto_flash=False), source="Settings dialog")
        self.assertEqual(self._lines(cm), [
            "Settings: fontpack_auto_flash changed from True to False (by Settings dialog)."])

    def test_an_unchanged_save_logs_no_change(self):
        a = settings.PolySettings()
        with self.assertLogs("PolyHost", level="INFO") as cm:
            a.log.info("marker")
            a.set_all(dict(a.collection), source="Settings dialog")
        self.assertEqual(self._lines(cm), [])

    def test_a_change_is_logged_once_not_on_every_later_save(self):
        a = settings.PolySettings()
        a.set_all(dict(a.collection, hid_reconnect_retries=9), source="polyctl")
        with self.assertLogs("PolyHost", level="INFO") as cm:
            a.log.info("marker")
            a.save()
        self.assertEqual(self._lines(cm), [])

    def test_a_save_that_does_not_land_logs_nothing_and_the_retry_logs_once(self):
        a = settings.PolySettings()
        with self._replace_refused(), self.assertLogs("PolyHost", level="INFO") as cm:
            a.log.info("marker")
            self.assertFalse(a.set_all(dict(a.collection, hid_reconnect_retries=9),
                                       source="polyctl"))
        self.assertEqual(self._lines(cm), [])
        with self.assertLogs("PolyHost", level="INFO") as cm:
            self.assertTrue(a.save())
        self.assertEqual(len(self._lines(cm)), 1)

    def test_control_characters_in_the_source_cannot_add_log_lines(self):
        a = settings.PolySettings()
        with self.assertLogs("PolyHost", level="INFO") as cm:
            a.set_all(dict(a.collection, hid_reconnect_retries=9),
                      source="polyctl\n[2026-01-01] INFO forged")
        [line] = self._lines(cm)
        self.assertNotIn("\n", line)
        self.assertIn("polyctl\\n[2026-01-01] INFO forged", line)

    def test_tokens_and_the_install_id_are_not_logged(self):
        a = settings.PolySettings()
        with self.assertLogs("PolyHost", level="INFO") as cm:
            a.set_all(dict(a.collection, browser_report_token="s3cret",
                           telemetry_install_id="abc-123"), source="polyctl")
        text = "\n".join(self._lines(cm))
        self.assertNotIn("s3cret", text)
        self.assertNotIn("abc-123", text)
        self.assertIn("browser_report_token changed from '<redacted>' to '<redacted>'", text)


class FilelockDirectoryTest(unittest.TestCase):
    def test_an_uncreatable_directory_yields_false_instead_of_raising(self):
        from polyhost.util import filelock
        with mock.patch.object(filelock.os, "makedirs",
                               side_effect=PermissionError(13, "denied")):
            with filelock.exclusive("/nonexistent-dir/x.lock") as locked:
                self.assertFalse(locked)


class SettingsSetReportsFailureTest(unittest.TestCase):
    """polyctl and the client-mode dialog get the save result through
    PolyCore.settings_set's (ok, msg)."""

    def _core(self, saved):
        from polyhost.core.poly_core import PolyCore
        stub = mock.Mock()
        stub.poly_settings.get_all.return_value = {"shortcut_icons_enabled": True}
        stub.poly_settings.set_all.return_value = saved
        return PolyCore, stub

    def test_a_failed_save_is_reported_but_still_applied(self):
        core, stub = self._core(saved=False)
        ok, msg = core.settings_set(stub, "shortcut_icons_enabled", False)
        self.assertFalse(ok)
        self.assertIn("could not be saved", msg)
        stub.note_settings_changed.assert_called_once_with(["shortcut_icons_enabled"])

    def test_a_saved_change_is_ok(self):
        core, stub = self._core(saved=True)
        self.assertEqual(core.settings_set(stub, "shortcut_icons_enabled", False),
                         (True, "shortcut_icons_enabled"))


if __name__ == "__main__":
    unittest.main()
