"""polyctl agents hooks install/uninstall: the plans for Claude Code, Codex,
Copilot CLI, Gemini CLI, Qwen Code and OpenCode, on a temporary home directory."""
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock as mock

from polyhost.cli import polyctl
from polyhost.services.agents import hook_install as hi

ARGV = ["/opt/poly/polyctl"]



def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()

class HookInstallTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def _write(self, rel, text):
        path = os.path.join(self.home, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_claude_keeps_the_users_hooks_and_skips_pretooluse(self):
        own = {"type": "command", "command": "my-linter"}
        old_ours = {"type": "command", "command": "polyctl agents hook claude-code"}
        self._write(".claude/settings.json", json.dumps({
            "model": "x",
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [own, old_ours]}],
                      "Stop": [{"hooks": [old_ours]}]}}))
        changes = hi.plan("claude-code", self.home, argv=ARGV)
        self.assertEqual(len(changes), 1)
        hi.apply(changes)
        data = json.loads(_read(changes[0].path))
        self.assertEqual(data["model"], "x")
        # The user's own PreToolUse hook stays; ours is gone from PreToolUse.
        self.assertEqual(data["hooks"]["PreToolUse"], [{"matcher": "Bash", "hooks": [own]}])
        self.assertEqual(set(data["hooks"]), set(hi.CLAUDE_EVENTS) | {"PreToolUse"})
        stop = data["hooks"]["Stop"]
        self.assertEqual(len(stop), 1)                       # replaced, not doubled
        self.assertEqual(stop[0]["hooks"][0]["command"],
                         "/opt/poly/polyctl agents hook claude-code")
        self.assertEqual(data["hooks"]["PostToolUse"][0]["matcher"], "*")
        self.assertTrue(os.path.exists(changes[0].path + ".polykybd.bak"))
        # Installing again changes nothing.
        self.assertEqual(hi.plan("claude-code", self.home, argv=ARGV), [])
        # Uninstall leaves only the user's hook.
        hi.apply(hi.plan("claude-code", self.home, install=False, argv=ARGV))
        data = json.loads(_read(changes[0].path))
        self.assertEqual(data["hooks"], {"PreToolUse": [{"matcher": "Bash", "hooks": [own]}]})

    def test_claude_without_a_settings_file(self):
        changes = hi.plan("claude-code", self.home, argv=ARGV)
        self.assertEqual(changes[0].before, "")
        hi.apply(changes)
        self.assertIn("SessionStart", json.loads(_read(changes[0].path))["hooks"])

    def test_codex_adds_notify_and_respects_an_own_one(self):
        path = self._write(".codex/config.toml", 'model = "o3"\n\n[tui]\nx = 1\n')
        hi.apply(hi.plan("codex", self.home, argv=ARGV))
        text = _read(path)
        self.assertTrue(text.startswith('notify = ["/opt/poly/polyctl", "agents", "hook", "codex"]\n'))
        self.assertIn("[tui]", text)
        self.assertEqual(hi.plan("codex", self.home, argv=ARGV), [])
        hi.apply(hi.plan("codex", self.home, install=False, argv=ARGV))
        self.assertNotIn("notify", _read(path))
        self._write(".codex/config.toml", 'notify = ["my-notifier"]\n')
        self.assertEqual(hi.plan("codex", self.home, argv=ARGV), [])
        self.assertIn("own notify", hi.codex_conflict(self.home))

    def test_copilot_file(self):
        changes = hi.plan("copilot", self.home, argv=["C:\\venv\\Scripts\\polyctl.exe"])
        hi.apply(changes)
        data = json.loads(_read(changes[0].path))
        self.assertEqual(data["version"], 1)
        self.assertEqual(set(data["hooks"]), set(hi.COPILOT_EVENTS))
        entry = data["hooks"]["agentStop"][0]
        self.assertEqual(entry["powershell"],
                         '& "C:\\venv\\Scripts\\polyctl.exe" agents hook copilot --event agentStop')
        self.assertEqual(entry["bash"],
                         '"C:\\venv\\Scripts\\polyctl.exe" agents hook copilot --event agentStop')
        hi.apply(hi.plan("copilot", self.home, install=False))
        self.assertFalse(os.path.exists(changes[0].path))

    def test_cli_is_local_and_dry_run_writes_nothing(self):
        args = polyctl.build_parser().parse_args(["agents", "hooks", "install", "copilot",
                                                  "--dry-run"])
        self.assertTrue(polyctl._is_local_command(args))
        self.assertIs(args.func, polyctl._cmd_agents_hooks)
        hook_args = polyctl.build_parser().parse_args(["agents", "hook", "codex"])
        self.assertFalse(polyctl._is_local_command(hook_args))

    def test_unknown_vendor(self):
        with self.assertRaises(ValueError):
            hi.plan("cursor", self.home)


    def test_gemini_and_qwen_keep_the_users_hooks(self):
        for vendor, rel, events, timeout in (("gemini", ".gemini/settings.json", hi.GEMINI_EVENTS, 5000),
                                             ("qwen", ".qwen/settings.json", hi.QWEN_EVENTS, 5)):
            own = {"theme": "dark", "hooks": {"SessionStart": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "mine.sh"}]}]}}
            path = self._write(rel, json.dumps(own))
            hi.apply(hi.plan(vendor, self.home, argv=ARGV))
            data = json.loads(_read(path))
            self.assertEqual(data["theme"], "dark")
            self.assertEqual(set(data["hooks"]), set(events))
            ours = data["hooks"]["Notification"][0]["hooks"][0]
            self.assertEqual(ours["command"], f"/opt/poly/polyctl agents hook {vendor}")
            self.assertEqual(ours["timeout"], timeout)
            self.assertEqual(len(data["hooks"]["SessionStart"]), 2)      # mine kept
            self.assertEqual(hi.plan(vendor, self.home, argv=ARGV), [])  # idempotent
            hi.apply(hi.plan(vendor, self.home, install=False))
            self.assertEqual(json.loads(_read(path)), own)

    def test_opencode_plugin(self):
        hi.apply(hi.plan("opencode", self.home, argv=ARGV))
        path = os.path.join(self.home, ".config", "opencode", "plugins", "polykybd.js")
        text = _read(path)
        self.assertIn('const ARGV = ["/opt/poly/polyctl", "agents", "hook", "opencode"];', text)
        self.assertIn('"session.idle"', text)
        self.assertIn(hi.HOOK_MARK, text)
        hi.apply(hi.plan("opencode", self.home, install=False))
        self.assertFalse(os.path.exists(path))

    def test_opencode_status_events(self):
        from polyhost.services.agents import hooks
        from polyhost.services.agents.model import AgentState
        ev = lambda t, **p: hooks.interpret({"type": t, "properties": {"sessionID": "s", **p}})
        self.assertEqual(ev("session.status", status={"type": "busy"})["state"], AgentState.WORKING)
        self.assertEqual(ev("session.status", status={"type": "idle"})["state"], AgentState.DONE)
        self.assertEqual(ev("permission.updated")["state"], AgentState.WAITING)
        self.assertIsNone(ev("session.status", status={"type": "other"}))



class ApplyTest(unittest.TestCase):
    """hook_install.apply, which polyctl agents hooks and polyctl mcp install use."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="polykybd-apply-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "config.json")

    def write(self, text, mode):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(self.path, mode)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_the_backup_keeps_the_permissions_of_a_private_file(self):
        self.write('{"token": "secret"}', 0o600)
        old = os.umask(0o022)
        try:
            hi.apply([hi.FileChange(self.path, '{"token": "secret"}', "{}\n")])
        finally:
            os.umask(old)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.path + ".polykybd.bak").st_mode & 0o777, 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_an_older_readable_backup_becomes_private(self):
        self.write('{"token": "secret"}', 0o600)
        with open(self.path + ".polykybd.bak", "w", encoding="utf-8") as fh:
            fh.write("old")
        os.chmod(self.path + ".polykybd.bak", 0o600 | 0o040)
        hi.apply([hi.FileChange(self.path, '{"token": "secret"}', "{}\n")])
        self.assertEqual(os.stat(self.path + ".polykybd.bak").st_mode & 0o777, 0o600)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_an_existing_file_is_written_in_place(self):
        """Same inode, so its mode, ACL and owner stay as the user set them."""
        self.write("{}", 0o640)
        inode = os.stat(self.path).st_ino
        hi.apply([hi.FileChange(self.path, "{}", '{"a": 1}\n')])
        self.assertEqual(os.stat(self.path).st_ino, inode)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o640)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_a_new_file_is_private(self):
        hi.apply([hi.FileChange(self.path, "", "{}\n")])
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_a_failed_write_leaves_the_file_whole(self):
        self.write("{}", 0o600)
        with self.assertRaises(UnicodeEncodeError):
            hi.apply([hi.FileChange(self.path, "", '{"command": "/opt/p\udcffx"}')])
        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "{}")
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".polykybd-")], [])

    def test_a_write_error_after_the_file_was_emptied_puts_the_old_text_back(self):
        self.write('{"old": 1}', 0o600)
        real = hi._write
        calls = []

        def write(path, text, mode=None):
            calls.append(path)
            if len(calls) == 2:            # the new text: fail after emptying the file
                with open(path, "w", encoding="utf-8"):
                    pass
                raise OSError(28, "No space left on device")
            return real(path, text, mode)
        with mock.patch.object(hi, "_write", write), self.assertRaises(OSError):
            hi.apply([hi.FileChange(self.path, '{"old": 1}', '{"new": 1}\n')])
        with open(self.path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"old": 1}')
        with open(self.path + ".polykybd.bak", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"old": 1}')

    @unittest.skipIf(os.name == "nt", "symlinks need extra rights on Windows")
    def test_a_symlinked_config_keeps_its_link(self):
        target = os.path.join(self.dir, "real.json")
        with open(target, "w", encoding="utf-8") as fh:
            fh.write("{}")
        os.symlink(target, self.path)
        hi.apply([hi.FileChange(self.path, "{}", '{"a": 1}\n')])
        self.assertTrue(os.path.islink(self.path))
        with open(target, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"a": 1}\n')

if __name__ == "__main__":
    unittest.main()
