"""editor_plugins: copying the Vim/Neovim plugin, the Emacs package and the GDB script.

Every test works in a temporary home with fake plugin sources, so nothing
touches the real ~/.vim or init file. One test runs the real Vim when it is
installed, to check the generated help tags against :helptags.
"""
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock as mock
from pathlib import Path

from polyhost.services import editor_plugins as ep

# The real probe, kept before TestGdb replaces it, so the probe's own tests can
# call it with a mocked subprocess.
REAL_GDB_PROBE = ep._gdb_probe

ALL = ("vim", "gvim", "nvim", "emacs")


def which_of(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


class Fixture(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.vim_src = self.tmp / "vim-plugin"
        for rel, text in {"plugin/polykybd.vim": "\" plugin v1\n",
                          "lua/polykybd.lua": "-- lua v1\n",
                          "doc/polykybd.txt": "*polykybd.txt*  x\n\n*polykybd* *g:polykybd_port*\n",
                          "README.md": "not copied\n"}.items():
            (self.vim_src / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.vim_src / rel).write_text(text)
        self.emacs_src = self.tmp / "emacs-package"
        self.emacs_src.mkdir()
        (self.emacs_src / "polykybd.el").write_text(";; polykybd v1\n(provide 'polykybd)\n")
        self.gdb_src = self.tmp / "gdb-plugin"
        self.gdb_src.mkdir()
        (self.gdb_src / "polykybd.py").write_text("# polykybd gdb v1\n")

    def kw(self, which=None):
        return dict(home=self.home, env={}, which=which or which_of(*ALL), system="Linux",
                    vim_source=self.vim_src, emacs_source=self.emacs_src, gdb_source=self.gdb_src)

    def status(self, editor, which=None):
        return ep.status([editor], **self.kw(which))[0]

    @property
    def vim_dir(self):
        return self.home / ".vim/pack/polykybd/start/polykybd"

    @property
    def init(self):
        return self.home / ".emacs.d/init.el"


class TestWhere(Fixture):

    def test_vim_and_neovim_folders(self):
        self.assertEqual(ep.vim_dir(ep.VIM, home="/h", env={}, system="Linux"),
                         Path("/h/.vim/pack/polykybd/start/polykybd"))
        self.assertEqual(ep.vim_dir(ep.VIM, home="/h", env={}, system="Windows"),
                         Path("/h/vimfiles/pack/polykybd/start/polykybd"))
        self.assertEqual(ep.vim_dir(ep.NEOVIM, home="/h", env={}, system="Linux"),
                         Path("/h/.local/share/nvim/site/pack/polykybd/start/polykybd"))
        self.assertEqual(ep.vim_dir(ep.NEOVIM, home="/h", env={"XDG_DATA_HOME": "/d"}, system="Linux"),
                         Path("/d/nvim/site/pack/polykybd/start/polykybd"))
        self.assertEqual(ep.vim_dir(ep.NEOVIM, home="/h", env={"LOCALAPPDATA": "/l"}, system="Windows"),
                         Path("/l/nvim-data/site/pack/polykybd/start/polykybd"))

    def test_emacs_reads_the_first_init_file_that_exists(self):
        self.assertEqual(ep.emacs_init_file(self.home, {}, "Linux"), self.init)
        (self.home / ".config/emacs").mkdir(parents=True)
        self.assertEqual(ep.emacs_init_file(self.home, {}, "Linux"),
                         self.home / ".config/emacs/init.el")
        (self.home / ".emacs.d").mkdir()
        self.assertEqual(ep.emacs_init_file(self.home, {}, "Linux"), self.init)
        (self.home / ".emacs").write_text("")
        self.assertEqual(ep.emacs_init_file(self.home, {}, "Linux"), self.home / ".emacs")
        self.assertEqual(ep.emacs_lisp_dir(self.home / ".emacs"), self.home / ".emacs.d/polykybd")


class TestVim(Fixture):

    def test_install_copies_the_plugin_folders_and_a_stamp(self):
        st = self.status(ep.VIM)
        self.assertEqual(st.state, ep.STATE_NOT_INSTALLED)
        [r] = ep.install([ep.VIM], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertEqual((self.vim_dir / "plugin/polykybd.vim").read_text(), "\" plugin v1\n")
        self.assertTrue((self.vim_dir / "lua/polykybd.lua").is_file())
        self.assertFalse((self.vim_dir / "README.md").exists())
        self.assertIn("polykybd\tpolykybd.txt\t/*polykybd*",
                      (self.vim_dir / "doc/tags").read_text())
        self.assertEqual(self.status(ep.VIM).state, ep.STATE_INSTALLED)
        [again] = ep.install([ep.VIM], **self.kw())
        self.assertFalse(again.changed)

    def test_a_changed_source_reads_outdated_and_refresh_copies_it(self):
        ep.install([ep.VIM], **self.kw())
        (self.vim_src / "plugin/polykybd.vim").write_text("\" plugin v2\n")
        self.assertEqual(self.status(ep.VIM).state, ep.STATE_OUTDATED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [ep.VIM])
        self.assertEqual((self.vim_dir / "plugin/polykybd.vim").read_text(), "\" plugin v2\n")
        self.assertEqual(self.status(ep.VIM).state, ep.STATE_INSTALLED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [])

    def test_a_file_dropped_from_the_source_is_deleted_on_refresh(self):
        ep.install([ep.VIM], **self.kw())
        (self.vim_src / "lua/polykybd.lua").unlink()
        ep.refresh_installed(**self.kw())
        self.assertFalse((self.vim_dir / "lua/polykybd.lua").exists())

    def test_a_copy_changed_by_hand_is_left_alone(self):
        ep.install([ep.VIM], **self.kw())
        (self.vim_dir / "plugin/polykybd.vim").write_text("\" my edit\n")
        (self.vim_src / "plugin/polykybd.vim").write_text("\" plugin v2\n")
        self.assertEqual(self.status(ep.VIM).state, ep.STATE_MODIFIED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [])
        [r] = ep.install([ep.VIM], **self.kw())
        self.assertFalse(r.ok)
        [r] = ep.remove([ep.VIM], **self.kw())
        self.assertFalse(r.ok)
        self.assertEqual((self.vim_dir / "plugin/polykybd.vim").read_text(), "\" my edit\n")

    def test_a_hand_copy_in_the_same_folder_is_set_aside(self):
        (self.vim_dir / "plugin").mkdir(parents=True)
        (self.vim_dir / "plugin/polykybd.vim").write_text("\" old hand copy\n")
        st = self.status(ep.VIM)
        self.assertEqual(st.state, ep.STATE_MANUAL)
        self.assertFalse(ep.default_selection(st))
        [r] = ep.install([ep.VIM], **self.kw())
        self.assertTrue(r.ok and r.changed)
        self.assertEqual(r.backup.parent, self.home / ".vim/pack/polykybd")
        self.assertEqual((r.backup / "plugin/polykybd.vim").read_text(), "\" old hand copy\n")
        self.assertEqual(self.status(ep.VIM).state, ep.STATE_INSTALLED)

    def test_a_plugin_manager_copy_reads_manual(self):
        other = self.home / ".vim/plugged/polykybd/plugin"
        other.mkdir(parents=True)
        (other / "polykybd.vim").write_text("")
        st = self.status(ep.VIM)
        self.assertEqual(st.state, ep.STATE_MANUAL)
        self.assertEqual(Path(st.detail), other.parent)

    def test_remove_deletes_the_copy_and_the_empty_package_folders(self):
        ep.install([ep.VIM], **self.kw())
        [r] = ep.remove([ep.VIM], **self.kw())
        self.assertTrue(r.ok and r.changed)
        self.assertFalse((self.home / ".vim/pack/polykybd").exists())
        self.assertTrue((self.home / ".vim/pack").is_dir())

    def test_remove_keeps_a_file_the_user_added(self):
        ep.install([ep.VIM], **self.kw())
        (self.vim_dir / "after.vim").write_text("mine")
        ep.remove([ep.VIM], **self.kw())
        self.assertEqual((self.vim_dir / "after.vim").read_text(), "mine")
        self.assertFalse((self.vim_dir / "plugin").exists())

    def test_an_editor_that_is_not_installed(self):
        st = self.status(ep.NEOVIM, which=which_of("vim"))
        self.assertEqual(st.state, ep.STATE_NOT_PRESENT)
        self.assertEqual(ep.install(None, **self.kw(which_of("vim")))[0].editor, ep.VIM)

    def test_no_plugin_files_in_this_installation(self):
        shutil.rmtree(self.vim_src)
        st = self.status(ep.VIM)
        self.assertEqual(st.state, ep.STATE_NO_SOURCE)
        [r] = ep.install([ep.VIM], statuses=[st], **self.kw())
        self.assertFalse(r.ok)


class TestEmacs(Fixture):

    def test_install_creates_the_init_file_and_the_copy(self):
        [r] = ep.install([ep.EMACS], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertIsNone(r.backup)
        text = self.init.read_text()
        lisp = (self.home / ".emacs.d/polykybd").as_posix()
        self.assertIn(f'(add-to-list \'load-path "{lisp}")', text)
        self.assertIn("(polykybd-mode 1)", text)
        self.assertTrue((self.home / ".emacs.d/polykybd/polykybd.el").is_file())
        self.assertEqual(self.status(ep.EMACS).state, ep.STATE_INSTALLED)

    def test_an_existing_init_file_keeps_its_bytes_and_gets_a_backup(self):
        self.init.parent.mkdir(parents=True)
        original = b";;; init.el -*- lexical-binding: t -*-\r\n(setq x \"\xc3\xa9\")"
        self.init.write_bytes(original)
        [r] = ep.install([ep.EMACS], **self.kw())
        self.assertEqual(r.backup.read_bytes(), original)
        data = self.init.read_bytes()
        self.assertTrue(data.startswith(original + b"\r\n" + ep.BEGIN_MARKER.encode()))
        self.assertIn(b"(polykybd-mode 1))\r\n", data)
        [r] = ep.remove([ep.EMACS], **self.kw())
        self.assertTrue(r.ok and r.changed)
        self.assertEqual(self.init.read_bytes(), original + b"\r\n")
        self.assertFalse((self.home / ".emacs.d/polykybd").exists())

    def test_a_package_loaded_by_hand_reads_manual(self):
        self.init.parent.mkdir(parents=True)
        self.init.write_text("(use-package polykybd :config (polykybd-mode 1))\n")
        self.assertEqual(self.status(ep.EMACS).state, ep.STATE_MANUAL)
        self.init.write_text(";; I might try polykybd later\n")
        self.assertEqual(self.status(ep.EMACS).state, ep.STATE_NOT_INSTALLED)

    def test_a_block_for_another_folder_reads_stale_and_install_replaces_it(self):
        self.init.parent.mkdir(parents=True)
        self.init.write_text(ep.init_block("/old/place"))
        st = self.status(ep.EMACS)
        self.assertEqual(st.state, ep.STATE_STALE)
        self.assertEqual(st.detail, "/old/place")
        ep.install([ep.EMACS], **self.kw())
        self.assertNotIn("/old/place", self.init.read_text())
        self.assertEqual(self.init.read_text().count(ep.BEGIN_MARKER), 1)

    def test_a_deleted_copy_reads_outdated_and_refresh_restores_it(self):
        ep.install([ep.EMACS], **self.kw())
        shutil.rmtree(self.home / ".emacs.d/polykybd")
        self.assertEqual(self.status(ep.EMACS).state, ep.STATE_OUTDATED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [ep.EMACS])
        self.assertTrue((self.home / ".emacs.d/polykybd/polykybd.el").is_file())

    def test_a_start_marker_without_an_end_marker_is_refused(self):
        self.init.parent.mkdir(parents=True)
        self.init.write_text(ep.BEGIN_MARKER + "\n(foo)\n")
        [r] = ep.install([ep.EMACS], **self.kw())
        self.assertFalse(r.ok)
        self.assertEqual(self.init.read_text(), ep.BEGIN_MARKER + "\n(foo)\n")

    def test_a_path_with_a_quote_is_escaped_for_lisp(self):
        block = ep.init_block('/a "b"/polykybd')
        self.assertIn('"/a \\"b\\"/polykybd"', block)
        self.assertEqual(ep._block_dir(block), '/a "b"/polykybd')


class TestGdb(Fixture):
    """The installer's GDB logic. The probe is replaced by GDB 15 with Python, so
    these tests never run the GDB installed on the machine; a test that needs
    another answer patches `_gdb_probe` itself."""

    def setUp(self):
        super().setUp()
        ep._gdb_probe_cache.clear()
        self.addCleanup(ep._gdb_probe_cache.clear)
        probe = mock.patch.object(ep, "_gdb_probe", return_value=(15, True))
        probe.start()
        self.addCleanup(probe.stop)

    def kw(self, which=None):
        return super().kw(which or which_of(*ALL, "gdb"))

    @property
    def gdbinit(self):
        return self.home / ".gdbinit"

    @property
    def gdb_dir(self):
        return self.home / ".config/gdb/polykybd"

    def test_init_file_order(self):
        xdg = self.tmp / "xdg"
        self.assertEqual(ep.gdb_init_file(home=self.home, env={}, system="Linux"), self.gdbinit)
        (self.home / ".config/gdb").mkdir(parents=True)
        (self.home / ".config/gdb/gdbinit").write_text("")
        self.assertEqual(ep.gdb_init_file(home=self.home, env={}, system="Linux"), self.home / ".config/gdb/gdbinit")
        (xdg / "gdb").mkdir(parents=True)
        (xdg / "gdb/gdbinit").write_text("")
        self.assertEqual(ep.gdb_init_file(home=self.home, env={"XDG_CONFIG_HOME": str(xdg)},
                                          system="Linux"),
                         xdg / "gdb/gdbinit")
        self.assertEqual(ep.gdb_plugin_dir(home=self.home, env={"XDG_CONFIG_HOME": str(xdg)},
                                          system="Linux"),
                         xdg / "gdb/polykybd")

    def test_with_xdg_set_gdb_never_reads_the_dot_config_file(self):
        # get_standard_config_dir() returns $XDG_CONFIG_HOME/gdb when the
        # variable is set, so ~/.config/gdb/gdbinit is not read at all.
        xdg = self.tmp / "xdg"
        (self.home / ".config/gdb").mkdir(parents=True)
        (self.home / ".config/gdb/gdbinit").write_text("")
        self.assertEqual(ep.gdb_init_file(home=self.home, env={"XDG_CONFIG_HOME": str(xdg)},
                                          system="Linux"), self.gdbinit)

    def test_on_macos_gdb_reads_library_preferences_and_ignores_xdg(self):
        xdg = self.tmp / "xdg"
        (xdg / "gdb").mkdir(parents=True)
        (xdg / "gdb/gdbinit").write_text("")
        (self.home / ".config/gdb").mkdir(parents=True)
        (self.home / ".config/gdb/gdbinit").write_text("")
        env = {"XDG_CONFIG_HOME": str(xdg)}
        self.assertEqual(ep.gdb_init_file(home=self.home, env=env, system="Darwin"), self.gdbinit)
        lib = self.home / "Library/Preferences/gdb/gdbinit"
        lib.parent.mkdir(parents=True)
        lib.write_text("")
        self.assertEqual(ep.gdb_init_file(home=self.home, env=env, system="Darwin"), lib)
        self.assertEqual(ep.gdb_init_file(home=self.home, env=env, system="Darwin", gdb_major=10),
                         self.gdbinit)

    def test_on_macos_install_writes_the_library_preferences_file(self):
        lib = self.home / "Library/Preferences/gdb/gdbinit"
        lib.parent.mkdir(parents=True)
        lib.write_text("set pagination off\n")
        kw = dict(self.kw(), system="Darwin")
        self.assertEqual(ep.status([ep.GDB], **kw)[0].target, lib)
        [r] = ep.install([ep.GDB], **kw)
        self.assertTrue(r.ok and r.changed, r)
        text = lib.read_text()
        self.assertIn(ep.GDB_BEGIN_MARKER, text)
        self.assertIn("set pagination off", text)
        self.assertFalse(self.gdbinit.exists())
        self.assertEqual(ep.status([ep.GDB], **kw)[0].state, ep.STATE_INSTALLED)

    def test_gdb_is_installed_only_when_named(self):
        with mock.patch.object(ep, "_gdb_probe", return_value=(15, True)):
            st = self.status(ep.GDB)
            self.assertEqual(st.state, ep.STATE_NOT_INSTALLED)
            self.assertFalse(ep.default_selection(st))
            self.assertNotIn(ep.GDB, [r.editor for r in ep.install(None, **self.kw())])
            self.assertFalse(self.gdbinit.exists())
            [r] = ep.install([ep.GDB], **self.kw())
            self.assertTrue(r.ok and r.changed, r)
            self.assertEqual(self.status(ep.GDB).state, ep.STATE_INSTALLED)

    def test_gdb_10_and_earlier_read_only_the_home_gdbinit(self):
        (self.home / ".config/gdb").mkdir(parents=True)
        (self.home / ".config/gdb/gdbinit").write_text("")
        self.assertEqual(ep.gdb_init_file(home=self.home, env={}, system="Linux", gdb_major=10),
                         self.gdbinit)
        self.assertEqual(ep.gdb_init_file(home=self.home, env={}, system="Linux", gdb_major=11),
                         self.home / ".config/gdb/gdbinit")
        with mock.patch.object(ep, "_gdb_probe", return_value=(10, True)):
            [r] = ep.install([ep.GDB], **self.kw())
            self.assertTrue(r.ok and r.changed, r)
            self.assertIn(ep.GDB_BEGIN_MARKER, self.gdbinit.read_text())
            self.assertEqual(self.status(ep.GDB).state, ep.STATE_INSTALLED)
        self.assertEqual((self.home / ".config/gdb/gdbinit").read_text(), "")

    def test_the_probe_reads_version_and_python_and_tolerates_a_missing_program(self):
        ep._gdb_probe_cache.clear()
        self.addCleanup(ep._gdb_probe_cache.clear)
        banners = {
            "GNU gdb (Debian 10.1-1.7) 10.1.90.20210103-git": 10,
            "GNU gdb (GDB; openSUSE Leap 15.4) 11.1": 11,
            "GNU gdb (GDB; SUSE Linux Enterprise 15) 9.2": 9,
            "GNU gdb (Ubuntu 15.1-1ubuntu1~24.04.1) 15.1": 15,
            "GNU gdb 8.3": 8,
            "GNU gdb (GDB) Red Hat Enterprise Linux 8.2-2.el7": 8,
        }
        for i, (banner, major) in enumerate(banners.items()):
            out = f"{ep._GDB_PY_MARK}\n{banner}\nCopyright\n".encode()
            with mock.patch.object(ep.subprocess, "run",
                                   return_value=subprocess.CompletedProcess([], 0, stdout=out)):
                self.assertEqual(REAL_GDB_PROBE(f"/x/gdb{i}"), (major, True), banner)
        no_py = b"GNU gdb (GDB; SUSE Linux Enterprise 15) 9.2\n"
        with mock.patch.object(ep.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, stdout=no_py)):
            self.assertEqual(REAL_GDB_PROBE("/x/nopy"), (9, False))
        with mock.patch.object(ep.subprocess, "run", side_effect=OSError("gone")):
            self.assertEqual(REAL_GDB_PROBE("/nowhere/gdb"), (None, None))
        self.assertEqual(REAL_GDB_PROBE(None), (None, None))

    def test_a_probe_that_got_no_answer_is_asked_again(self):
        ok = subprocess.CompletedProcess([], 0, stdout=f"{ep._GDB_PY_MARK}\nGNU gdb 10.2\n".encode())
        with mock.patch.object(ep.subprocess, "run", side_effect=[OSError("busy"), ok]) as run:
            self.assertEqual(REAL_GDB_PROBE("/x/flaky"), (None, None))
            self.assertEqual(REAL_GDB_PROBE("/x/flaky"), (10, True))
            self.assertEqual(REAL_GDB_PROBE("/x/flaky"), (10, True))     # now cached
        self.assertEqual(run.call_count, 2)

    def test_one_status_call_probes_gdb_once(self):
        with mock.patch.object(ep, "_gdb_probe", return_value=(15, True)) as probe:
            self.status(ep.GDB)
        self.assertEqual(probe.call_count, 1)

    def test_a_block_stays_removable_when_gdb_has_no_python(self):
        ep.install([ep.GDB], **self.kw())
        with mock.patch.object(ep, "_gdb_probe", return_value=(15, False)):
            self.assertEqual(self.status(ep.GDB).state, ep.STATE_INSTALLED)
            [r] = ep.remove([ep.GDB], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertNotIn(ep.GDB_BEGIN_MARKER, self.gdbinit.read_text())

    def test_a_suse_gdb_9_banner_selects_the_home_gdbinit(self):
        (self.home / ".config/gdb").mkdir(parents=True)
        (self.home / ".config/gdb/gdbinit").write_text("")
        with mock.patch.object(ep, "_gdb_probe", return_value=(9, True)):
            self.assertEqual(self.status(ep.GDB).target, self.gdbinit)

    def test_only_gdb_multiarch_is_probed_when_gdb_is_missing(self):
        seen = []
        with mock.patch.object(ep, "_gdb_probe", side_effect=lambda exe: seen.append(exe) or (10, True)):
            self.status(ep.GDB, which=which_of(*ALL, "gdb-multiarch"))
        self.assertIn("/usr/bin/gdb-multiarch", seen)

    def test_a_gdb_without_python_reads_not_present(self):
        with mock.patch.object(ep, "_gdb_probe", return_value=(15, False)):
            st = self.status(ep.GDB)
        self.assertEqual(st.state, ep.STATE_NOT_PRESENT)
        self.assertEqual(st.detail, "GDB without Python")

    def test_a_block_with_crlf_line_ends_reads_installed(self):
        ep.install([ep.GDB], **self.kw())
        self.gdbinit.write_bytes(self.gdbinit.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(self.status(ep.GDB).state, ep.STATE_INSTALLED)

    def test_not_present_without_gdb_and_without_an_init_file(self):
        self.assertEqual(self.status(ep.GDB, which=which_of(*ALL)).state, ep.STATE_NOT_PRESENT)

    def test_install_writes_the_copy_and_the_block_and_remove_undoes_both(self):
        original = b"set history save on\n"
        self.gdbinit.write_bytes(original)
        [r] = ep.install([ep.GDB], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertEqual(r.backup.read_bytes(), original)
        text = self.gdbinit.read_text()
        self.assertTrue(text.startswith("set history save on\n" + ep.GDB_BEGIN_MARKER), text)
        self.assertIn(f'_pk_file = "{(self.gdb_dir / "polykybd.py").as_posix()}"', text)
        self.assertEqual((self.gdb_dir / "polykybd.py").read_text(), "# polykybd gdb v1\n")
        self.assertEqual(self.status(ep.GDB).state, ep.STATE_INSTALLED)
        [r] = ep.remove([ep.GDB], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertEqual(self.gdbinit.read_bytes(), original)
        self.assertFalse(self.gdb_dir.exists())

    def test_a_script_sourced_by_hand_reads_manual(self):
        self.gdbinit.write_text("source ~/tools/polykybd.py\n")
        self.assertEqual(self.status(ep.GDB).state, ep.STATE_MANUAL)
        self.gdbinit.write_text("# polykybd later\n")
        self.assertEqual(self.status(ep.GDB).state, ep.STATE_NOT_INSTALLED)
        self.gdbinit.write_text("set prompt polykybd> \n")
        self.assertEqual(self.status(ep.GDB).state, ep.STATE_NOT_INSTALLED)

    def test_an_emacs_block_is_not_a_gdb_block(self):
        self.gdbinit.write_text(ep.init_block("/x"))
        self.assertNotEqual(self.status(ep.GDB).state, ep.STATE_INSTALLED)

    def test_a_changed_script_reads_outdated_and_refresh_copies_it(self):
        ep.install([ep.GDB], **self.kw())
        (self.gdb_src / "polykybd.py").write_text("# polykybd gdb v2\n")
        self.assertEqual(self.status(ep.GDB).state, ep.STATE_OUTDATED)
        self.assertIn(ep.GDB, ep.refresh_installed(**self.kw()))
        self.assertEqual((self.gdb_dir / "polykybd.py").read_text(), "# polykybd gdb v2\n")

    def test_a_block_for_another_folder_reads_stale(self):
        self.gdbinit.write_text(ep.gdb_init_block("/old/place"))
        st = self.status(ep.GDB)
        self.assertEqual(st.state, ep.STATE_STALE)
        self.assertEqual(Path(st.detail), Path("/old/place"))

    def test_a_path_with_a_quote_is_escaped_for_python(self):
        block = ep.gdb_init_block('/a "b"/polykybd')
        self.assertIn('_pk_file = "/a \\"b\\"/polykybd/polykybd.py"', block)
        self.assertEqual(Path(ep._block_dir(block, ep.GDB)), Path('/a "b"/polykybd'))

    @unittest.skipUnless(shutil.which("gdb"), "gdb is not installed")
    def test_the_real_gdb_reads_the_block_and_runs_the_script(self):
        ep.install([ep.GDB], **self.kw())
        (self.gdb_dir / "polykybd.py").write_text("print('POLYKYBD-LOADED')\n")
        out = subprocess.run(["gdb", "-batch", "-x", str(self.gdbinit)],
                             capture_output=True, text=True, timeout=60,
                             env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        self.assertIn("POLYKYBD-LOADED", out.stdout + out.stderr)


def _gdb_has_python():
    """Whether the installed GDB was built with Python (the script needs it)."""
    gdb = shutil.which("gdb")
    if not gdb:
        return False
    try:
        out = subprocess.run([gdb, "-nx", "-batch", "-ex", "python print('PK-PY')"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "PK-PY" in out.stdout


class TestGdbScript(unittest.TestCase):
    """The shipped gdb-plugin/polykybd.py in a real GDB on a pseudo-terminal."""

    @classmethod
    def setUpClass(cls):
        if not (hasattr(os, "fork") and _gdb_has_python()):
            raise unittest.SkipTest("needs gdb with Python and a pseudo-terminal")
        # Any program that exits at once will do; its base name is the one in
        # the title. (A Python fallback would start an interactive session.)
        # gdb names the file a link points to (Ubuntu 25.10+: true -> gnutrue).
        cls.program = shutil.which("true")
        if not cls.program:
            raise unittest.SkipTest("needs a `true` program on PATH")
        cls.program = os.path.realpath(cls.program)
        cls.name = Path(cls.program).name
        cls.titles = [f"gdb \u23f8 {cls.name}", f"gdb \u25b6 {cls.name}", f"gdb \u23f8 {cls.name}"]

    def test_the_title_follows_the_prompt_and_the_running_program(self):
        import pty
        import re
        import select
        import time
        script = ep.GDB_SOURCE / "polykybd.py"
        pid, fd = pty.fork()
        if pid == 0:
            os.execvp("gdb", ["gdb", "-q", "-nx", "-x", str(script), self.program])
        out = b""

        def read_for(seconds):
            nonlocal out
            end = time.time() + seconds
            while time.time() < end:
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready:
                    try:
                        out += os.read(fd, 4096)
                    except OSError:
                        return

        try:
            for cmd in (b"run\n", b"quit\n"):
                read_for(3)
                os.write(fd, cmd)
            read_for(3)
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)
        titles = [m.decode() for m in re.findall(rb"\x1b\]2;([^\x07]*)\x07", out)]
        self.assertEqual(titles, self.titles, out)
        self.assertIn(b"\x1b[22;2t", out)

    def test_sourcing_the_script_again_at_the_prompt_pushes_the_title_once(self):
        import pty
        import re
        import select
        import time
        script = str(ep.GDB_SOURCE / "polykybd.py")
        major = ep._gdb_major(shutil.which("gdb"))
        pid, fd = pty.fork()
        if pid == 0:
            os.execvp("gdb", ["gdb", "-q", "-nx", "-x", script, self.program])
        out = b""

        def read_until_prompt(seconds=10):
            """Read until a new "(gdb) " prompt arrives; False on timeout or EOF."""
            nonlocal out
            seen = out.count(b"(gdb) ")
            end = time.time() + seconds
            while time.time() < end:
                if select.select([fd], [], [], 0.1)[0]:
                    try:
                        out += os.read(fd, 4096)
                    except OSError:
                        return False
                    if out.count(b"(gdb) ") > seen:
                        return True
            return False

        try:
            for cmd in (f"source {script}\n".encode(), b"run\n"):
                self.assertTrue(read_until_prompt(), out)
                os.write(fd, cmd)
            self.assertTrue(read_until_prompt(), out)
            os.write(fd, b"quit\n")
            read_until_prompt(3)                       # reads to EOF
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)
        titles = [m.decode() for m in re.findall(rb"\x1b\]2;([^\x07]*)\x07", out)]
        self.assertEqual(titles, self.titles, out)
        self.assertEqual(out.count(b"\x1b[22;2t"), 1, out)
        if major is not None and major >= 12:      # gdb_exiting restores the title
            self.assertEqual(out.count(b"\x1b[23;2t"), 1, out)


class TestFreecad(Fixture):

    def setUp(self):
        super().setUp()
        self.fc_src = self.tmp / "freecad-addon" / "PolyKybd"
        self.fc_src.mkdir(parents=True)
        for name in ("InitGui.py", "polykybd_freecad_core.py", "polykybd_freecad_gui.py"):
            (self.fc_src / name).write_text(f"# {name} v1\n")

    def fkw(self, env=None, system="Linux"):
        kw = self.kw()
        kw.update(env=env or {}, system=system, freecad_source=self.fc_src)
        return kw

    def fstatus(self, **kw):
        return ep.status([ep.FREECAD], **self.fkw(**kw))[0]

    def test_where_freecad_loads_user_mods(self):
        h = self.home
        self.assertIsNone(ep.freecad_mod_dir(h, {}, "Linux"))       # never started
        (h / ".local/share/FreeCAD").mkdir(parents=True)
        self.assertEqual(ep.freecad_mod_dir(h, {}, "Linux"), h / ".local/share/FreeCAD/Mod/PolyKybd")
        # 1.1 uses the newest versioned folder when there is one
        (h / ".local/share/FreeCAD/v1-1").mkdir()
        (h / ".local/share/FreeCAD/v1-10").mkdir()
        (h / ".local/share/FreeCAD/v1-2").mkdir()
        self.assertEqual(ep.freecad_mod_dir(h, {}, "Linux"),
                         h / ".local/share/FreeCAD/v1-10/Mod/PolyKybd")
        (h / "x/FreeCAD").mkdir(parents=True)
        self.assertEqual(ep.freecad_mod_dir(h, {"XDG_DATA_HOME": str(h / "x")}, "Linux"),
                         h / "x/FreeCAD/Mod/PolyKybd")
        (h / "custom").mkdir()
        self.assertEqual(ep.freecad_mod_dir(h, {"FREECAD_USER_DATA": str(h / "custom")}, "Linux"),
                         h / "custom/Mod/PolyKybd")
        (h / "AppData/Roaming/FreeCAD").mkdir(parents=True)
        self.assertEqual(ep.freecad_mod_dir(h, {"APPDATA": str(h / "AppData/Roaming")}, "Windows"),
                         h / "AppData/Roaming/FreeCAD/Mod/PolyKybd")
        (h / "Library/Application Support/FreeCAD").mkdir(parents=True)
        self.assertEqual(ep.freecad_mod_dir(h, {}, "Darwin"),
                         h / "Library/Application Support/FreeCAD/Mod/PolyKybd")

    def test_the_flatpak_folder_when_only_it_exists(self):
        flat = self.home / ".var/app/org.freecad.FreeCAD/data/FreeCAD"
        flat.mkdir(parents=True)
        self.assertEqual(ep.freecad_mod_dir(self.home, {}, "Linux"), flat / "Mod/PolyKybd")

    def test_not_present_until_freecad_ran_once(self):
        st = self.fstatus()
        self.assertEqual(st.state, ep.STATE_NOT_PRESENT)
        self.assertFalse(ep.default_selection(st))

    def test_install_refresh_and_remove(self):
        (self.home / ".local/share/FreeCAD/Mod").mkdir(parents=True)
        mod = self.home / ".local/share/FreeCAD/Mod/PolyKybd"
        st = self.fstatus()
        self.assertEqual(st.state, ep.STATE_NOT_INSTALLED)
        self.assertTrue(ep.default_selection(st))
        [r] = ep.install([ep.FREECAD], **self.fkw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertEqual((mod / "InitGui.py").read_text(), "# InitGui.py v1\n")
        self.assertEqual(self.fstatus().state, ep.STATE_INSTALLED)
        (self.fc_src / "polykybd_freecad_gui.py").write_text("# v2\n")
        self.assertEqual(self.fstatus().state, ep.STATE_OUTDATED)
        self.assertEqual(ep.refresh_installed(**self.fkw()), [ep.FREECAD])
        self.assertEqual((mod / "polykybd_freecad_gui.py").read_text(), "# v2\n")
        [r] = ep.remove([ep.FREECAD], **self.fkw())
        self.assertTrue(r.ok and r.changed)
        self.assertFalse(mod.exists())
        self.assertTrue((self.home / ".local/share/FreeCAD/Mod").is_dir())

    def test_a_copy_changed_by_hand_is_left_alone(self):
        (self.home / ".local/share/FreeCAD").mkdir(parents=True)
        ep.install([ep.FREECAD], **self.fkw())
        mod = self.home / ".local/share/FreeCAD/Mod/PolyKybd"
        (mod / "InitGui.py").write_text("# mine\n")
        self.assertEqual(self.fstatus().state, ep.STATE_MODIFIED)
        [r] = ep.install([ep.FREECAD], **self.fkw())
        self.assertFalse(r.ok)
        self.assertEqual((mod / "InitGui.py").read_text(), "# mine\n")

    def test_the_shipped_addon_is_complete(self):
        files = ep.shipped_files(ep.FREECAD)
        self.assertEqual(set(files), {"InitGui.py", "polykybd_freecad_core.py",
                                      "polykybd_freecad_gui.py"})


class TestHelpTags(unittest.TestCase):

    def test_tags_are_sorted_and_slashes_escaped(self):
        tags = ep.help_tags("x.txt", "*b* *a/b* text *a*\nnot*tag* |link|\n").decode()
        self.assertEqual(tags, "a\tx.txt\t/*a*\na/b\tx.txt\t/*a\\/b*\nb\tx.txt\t/*b*\n")

    @unittest.skipUnless(shutil.which("vim"), "needs vim")
    def test_the_shipped_help_file_gives_what_helptags_writes(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        shutil.copy(ep.VIM_SOURCE / "doc/polykybd.txt", tmp / "polykybd.txt")
        subprocess.run(["vim", "-u", "NONE", "-i", "NONE", "-Es", f"+helptags {tmp}", "+q"],
                       stdin=subprocess.DEVNULL, timeout=30, check=False)
        files = ep.shipped_files(ep.VIM)
        self.assertEqual(files["doc/tags"], (tmp / "tags").read_bytes())


class TestBinaryNinja(Fixture):

    def setUp(self):
        super().setUp()
        self.bn_src = self.tmp / "binaryninja-plugin"
        self.bn_src.mkdir()
        (self.bn_src / "__init__.py").write_text("# glue v1\n")
        (self.bn_src / "core.py").write_text("# core v1\n")
        (self.bn_src / "README.md").write_text("not copied\n")
        patcher = mock.patch.object(ep, "BINJA_SOURCE", self.bn_src)
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def bn_dir(self):
        return self.home / ".binaryninja/plugins/polykybd_mode_reporter"

    def test_user_folder_per_os_and_override(self):
        h = self.home
        self.assertEqual(ep.binaryninja_dir(h, {}, "Linux"), self.bn_dir)
        self.assertEqual(ep.binaryninja_dir(h, {"APPDATA": "C:/Users/u/AppData/Roaming"}, "Windows"),
                         Path("C:/Users/u/AppData/Roaming/Binary Ninja/plugins/polykybd_mode_reporter"))
        self.assertEqual(ep.binaryninja_dir(h, {}, "Darwin"),
                         h / "Library/Application Support/Binary Ninja/plugins/polykybd_mode_reporter")
        self.assertEqual(ep.binaryninja_dir(h, {"BN_USER_DIRECTORY": "/opt/bn-user"}, "Linux"),
                         Path("/opt/bn-user/plugins/polykybd_mode_reporter"))

    def test_not_present_without_a_user_folder(self):
        self.assertEqual(self.status(ep.BINARYNINJA).state, ep.STATE_NOT_PRESENT)

    def test_the_user_folder_makes_it_present_and_install_copies_the_package(self):
        (self.home / ".binaryninja").mkdir()
        st = self.status(ep.BINARYNINJA)
        self.assertEqual(st.state, ep.STATE_NOT_INSTALLED)
        self.assertTrue(ep.default_selection(st))
        [r] = ep.install([ep.BINARYNINJA], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertEqual((self.bn_dir / "core.py").read_text(), "# core v1\n")
        self.assertTrue((self.bn_dir / "__init__.py").is_file())
        self.assertFalse((self.bn_dir / "README.md").exists())
        self.assertEqual(self.status(ep.BINARYNINJA).state, ep.STATE_INSTALLED)

    def test_a_changed_source_is_refreshed(self):
        (self.home / ".binaryninja").mkdir()
        ep.install([ep.BINARYNINJA], **self.kw())
        (self.bn_src / "core.py").write_text("# core v2\n")
        self.assertEqual(self.status(ep.BINARYNINJA).state, ep.STATE_OUTDATED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [ep.BINARYNINJA])
        self.assertEqual((self.bn_dir / "core.py").read_text(), "# core v2\n")

    def test_remove_keeps_the_plugins_folder(self):
        (self.home / ".binaryninja").mkdir()
        ep.install([ep.BINARYNINJA], **self.kw())
        [r] = ep.remove([ep.BINARYNINJA], **self.kw())
        self.assertTrue(r.ok and r.changed)
        self.assertFalse(self.bn_dir.exists())
        self.assertTrue((self.home / ".binaryninja/plugins").is_dir())

    def test_a_hand_copy_is_set_aside_outside_the_plugins_folder(self):
        self.bn_dir.mkdir(parents=True)
        (self.bn_dir / "__init__.py").write_text("# hand copy\n")
        self.assertEqual(self.status(ep.BINARYNINJA).state, ep.STATE_MANUAL)
        [r] = ep.install([ep.BINARYNINJA], **self.kw())
        self.assertTrue(r.ok and r.changed)
        self.assertEqual(r.backup.parent, self.home / ".binaryninja")
        self.assertEqual(self.status(ep.BINARYNINJA).state, ep.STATE_INSTALLED)

    def test_the_real_package_is_shipped(self):
        files = ep.shipped_files(ep.BINARYNINJA, ep.REPO_ROOT / "binaryninja-plugin"
                                 / "polykybd_mode_reporter")
        self.assertEqual(sorted(files), ["__init__.py", "core.py"])


class TestSettings(unittest.TestCase):

    def test_only_a_changed_port_or_a_token_needs_settings(self):
        self.assertFalse(ep.needs_settings(50164, ""))
        self.assertFalse(ep.needs_settings(None, None))
        self.assertTrue(ep.needs_settings(50165, ""))
        self.assertTrue(ep.needs_settings(50164, "secret"))


class TestStamp(Fixture):

    def test_the_stamp_lists_every_written_file(self):
        ep.install([ep.VIM], **self.kw())
        stamp = json.loads((self.vim_dir / ep.STAMP_NAME).read_text())
        self.assertEqual(sorted(stamp["files"]),
                         ["doc/polykybd.txt", "doc/tags", "lua/polykybd.lua", "plugin/polykybd.vim"])


class TestHoudini(Fixture):
    """The Houdini package: <prefs>/packages/polykybd.json and polykybd/."""

    def setUp(self):
        super().setUp()
        self.h_src = self.tmp / "houdini-package"
        for rel, text in {"polykybd.json": '{"hpath": "x"}\n',
                          "README.md": "not copied\n",
                          "polykybd/python3.11libs/uiready.py": "# v1\n",
                          "polykybd/python/polykybd_houdini/core.py": "# core v1\n",
                          "polykybd/python/polykybd_houdini/__pycache__/core.cpython-311.pyc": "x"}.items():
            (self.h_src / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.h_src / rel).write_text(text)
        self.prefs = self.home / "houdini22.0"
        self.prefs.mkdir()
        (self.home / "houdini21.0").mkdir()      # an older version: left alone

    def kw(self, which=None, system="Linux"):
        return dict(super().kw(which), houdini_source=self.h_src, system=system)

    @property
    def pkg(self):
        return self.prefs / "packages"

    def test_newest_preferences_folder_on_each_os(self):
        (self.home / "houdini9.5").mkdir()
        (self.home / "houdini-tools").mkdir()
        self.assertEqual(ep.houdini_pref_dir(home=self.home, env={}, system="Linux"), self.prefs)
        docs = self.home / "Documents"
        (docs / "houdini20.5").mkdir(parents=True)
        self.assertEqual(ep.houdini_pref_dir(home=self.home, env={}, system="Windows"),
                         docs / "houdini20.5")
        self.assertEqual(ep.houdini_pref_dir(home=self.home, env={"HOME": str(self.home)},
                                             system="Windows"), self.prefs)
        mac = self.home / "Library/Preferences/houdini"
        (mac / "21.0").mkdir(parents=True)
        (mac / "20.5").mkdir()
        self.assertEqual(ep.houdini_pref_dir(home=self.home, env={}, system="Darwin"), mac / "21.0")

    def test_preferences_folder_from_the_environment(self):
        custom = self.tmp / "prefs"
        (custom / "hou_22.0").mkdir(parents=True)
        (custom / "hou_21.5").mkdir()
        env = {"HOUDINI_USER_PREF_DIR": str(custom / "hou___HVER__")}
        self.assertEqual(ep.houdini_pref_dir(home=self.home, env=env, system="Linux"),
                         custom / "hou_22.0")
        env = {"HOUDINI_USER_PREF_DIR": str(custom / "hou_21.5")}
        self.assertEqual(ep.houdini_pref_dir(home=self.home, env=env, system="Linux"),
                         custom / "hou_21.5")

    def test_no_preferences_folder_reads_not_present(self):
        shutil.rmtree(self.prefs)
        shutil.rmtree(self.home / "houdini21.0")
        st = self.status(ep.HOUDINI)
        self.assertEqual(st.state, ep.STATE_NOT_PRESENT)
        self.assertNotIn(ep.HOUDINI, [r.editor for r in ep.install(None, **self.kw())])

    def test_install_writes_the_package_file_and_folder_and_remove_undoes_both(self):
        st = self.status(ep.HOUDINI)
        self.assertEqual((st.state, st.target), (ep.STATE_NOT_INSTALLED, self.pkg / "polykybd"))
        self.assertTrue(ep.default_selection(st))
        [r] = ep.install([ep.HOUDINI], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertEqual((self.pkg / "polykybd.json").read_text(), '{"hpath": "x"}\n')
        self.assertEqual((self.pkg / "polykybd/python3.11libs/uiready.py").read_text(), "# v1\n")
        self.assertTrue((self.pkg / "polykybd/python/polykybd_houdini/core.py").is_file())
        self.assertFalse((self.pkg / "polykybd/python/polykybd_houdini/__pycache__").exists())
        self.assertFalse((self.pkg / "README.md").exists())
        self.assertFalse((self.home / "houdini21.0/packages").exists())
        self.assertEqual(self.status(ep.HOUDINI).state, ep.STATE_INSTALLED)
        [r] = ep.remove([ep.HOUDINI], **self.kw())
        self.assertTrue(r.ok and r.changed, r)
        self.assertFalse((self.pkg / "polykybd.json").exists())
        self.assertFalse((self.pkg / "polykybd").exists())
        self.assertTrue(self.pkg.is_dir())

    def test_a_changed_source_is_refreshed_and_a_hand_edit_is_kept(self):
        ep.install([ep.HOUDINI], **self.kw())
        (self.h_src / "polykybd.json").write_text('{"hpath": "y"}\n')
        self.assertEqual(self.status(ep.HOUDINI).state, ep.STATE_OUTDATED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [ep.HOUDINI])
        self.assertEqual((self.pkg / "polykybd.json").read_text(), '{"hpath": "y"}\n')
        (self.pkg / "polykybd.json").write_text('{"my": "token"}\n')
        (self.h_src / "polykybd.json").write_text('{"hpath": "z"}\n')
        self.assertEqual(self.status(ep.HOUDINI).state, ep.STATE_MODIFIED)
        self.assertEqual(ep.refresh_installed(**self.kw()), [])
        self.assertEqual((self.pkg / "polykybd.json").read_text(), '{"my": "token"}\n')

    def test_a_package_file_of_our_name_that_we_did_not_write_is_never_replaced(self):
        self.pkg.mkdir()
        (self.pkg / "polykybd.json").write_text("mine\n")
        st = self.status(ep.HOUDINI)
        self.assertEqual(st.state, ep.STATE_MANUAL)
        self.assertFalse(ep.default_selection(st))
        [r] = ep.install([ep.HOUDINI], **self.kw())
        self.assertFalse(r.ok)
        self.assertEqual((self.pkg / "polykybd.json").read_text(), "mine\n")

    def test_the_shipped_package_is_complete(self):
        files = ep.shipped_files(ep.HOUDINI)
        self.assertIn(ep.HOUDINI_PACKAGE_FILE, files)
        self.assertIn("python/polykybd_houdini/__init__.py", files)
        self.assertIn("python/polykybd_houdini/core.py", files)
        self.assertIn("python3.11libs/uiready.py", files)
        self.assertFalse([f for f in files if f.endswith(".pyc") or "__pycache__" in f])


if __name__ == "__main__":
    unittest.main()
