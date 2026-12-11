"""`polyctl mcp install|uninstall <client>` (polyhost/mcp/install.py)."""
import json
import os
import shutil
import tempfile
import unittest

try:
    import tomllib
except ImportError:          # Python 3.10: install.py refuses Codex edits there
    tomllib = None

from polyhost.mcp import install
from polyhost.services.agents import hook_install

ARGV = ["/opt/poly kybd/polyctl", "mcp"]
JSON_CLIENTS = ("claude-desktop", "copilot", "gemini", "qwen", "cursor")


class _Home(unittest.TestCase):

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="polykybd-mcp-install-")
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.env = {}

    def plan(self, client, install_=True):
        return install.plan(client, install=install_, home=self.home, argv=ARGV,
                            platform="linux", env=self.env)

    def run_plan(self, client, install_=True):
        changes = self.plan(client, install_).files
        hook_install.apply(changes)
        return changes

    def write(self, client, text):
        path = install.config_path(client, self.home, "linux", self.env)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def read(self, client):
        path = install.config_path(client, self.home, "linux", self.env)
        with open(path, encoding="utf-8") as fh:
            return fh.read()


class JsonClientsTest(_Home):

    def test_install_writes_the_documented_entry_and_keeps_the_rest(self):
        for client in JSON_CLIENTS:
            with self.subTest(client=client):
                self.write(client, json.dumps({"theme": "dark",
                                               "mcpServers": {"other": {"command": "x"}}}))
                self.run_plan(client)
                data = json.loads(self.read(client))
                self.assertEqual(data["theme"], "dark")
                self.assertEqual(data["mcpServers"]["other"], {"command": "x"})
                entry = data["mcpServers"]["polykybd"]
                self.assertEqual((entry["command"], entry["args"]), (ARGV[0], ARGV[1:]))
                if client == "copilot":
                    self.assertEqual((entry["type"], entry["tools"]), ("local", ["*"]))
                elif client == "cursor":
                    self.assertEqual(entry["type"], "stdio")
                else:
                    self.assertNotIn("type", entry)
                self.assertEqual(self.plan(client).files, [])   # nothing left to change

    def test_install_into_no_file_and_uninstall_takes_only_ours(self):
        for client in JSON_CLIENTS:
            with self.subTest(client=client):
                self.run_plan(client)
                self.assertIn("polykybd", json.loads(self.read(client))["mcpServers"])
                self.run_plan(client, install_=False)
                self.assertEqual(json.loads(self.read(client)), {})
                self.assertEqual(self.plan(client, install_=False).files, [])

    def test_a_backup_is_kept(self):
        path = self.write("gemini", '{"theme": "dark"}')
        self.run_plan("gemini")
        with open(path + ".polykybd.bak", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"theme": "dark"}')

    def test_a_file_that_is_not_plain_json_is_not_touched(self):
        for text in ('{"a": 1, // comment\n}', "[1, 2]", '{"mcpServers": []}'):
            with self.subTest(text=text):
                self.write("gemini", text)
                with self.assertRaises(install.InstallError):
                    self.plan("gemini")
                self.assertEqual(self.read("gemini"), text)


@unittest.skipIf(tomllib is None, "editing the Codex TOML file needs Python 3.11")
class CodexTest(_Home):

    def test_the_table_is_added_replaced_and_removed_by_itself(self):
        self.write("codex", '# mine\nmodel = "o5"\n\n[mcp_servers.other]\ncommand = "x"\n\n'
                            '[mcp_servers.polykybd]\ncommand = "old"\n\n'
                            '[mcp_servers.polykybd.env]\nA = "1"\n\n[profiles.fast]\nmodel = "m"\n')
        self.run_plan("codex")
        text = self.read("codex")
        data = tomllib.loads(text)
        self.assertEqual(data["mcp_servers"]["polykybd"], {"command": ARGV[0], "args": ARGV[1:]})
        self.assertEqual(data["mcp_servers"]["other"], {"command": "x"})
        self.assertEqual(data["profiles"]["fast"], {"model": "m"})
        self.assertIn("# mine", text)
        self.assertEqual(self.plan("codex").files, [])
        self.run_plan("codex", install_=False)
        data = tomllib.loads(self.read("codex"))
        self.assertNotIn("polykybd", data["mcp_servers"])
        self.assertEqual(data["model"], "o5")

    def test_a_windows_path_is_a_valid_toml_string(self):
        changes = install.plan("codex", home=self.home, platform="win32", env={},
                               argv=["C:\\Program Files\\Poly\\polyctl.exe", "mcp"]).files
        data = tomllib.loads(changes[0].after)
        self.assertEqual(data["mcp_servers"]["polykybd"]["command"],
                         "C:\\Program Files\\Poly\\polyctl.exe")

    def test_an_array_of_tables_after_ours_is_kept(self):
        self.write("codex", '[mcp_servers.polykybd]\ncommand = "old"\n\n'
                            '[[skills.config]]\nname = "a"\n\n[[skills.config]]\nname = "b"\n')
        self.run_plan("codex", install_=False)
        data = tomllib.loads(self.read("codex"))
        self.assertEqual(data["skills"]["config"], [{"name": "a"}, {"name": "b"}])
        self.assertNotIn("mcp_servers", data)

    def test_a_header_inside_a_multiline_string_is_text(self):
        text = ('developer_instructions = """\n[mcp_servers.polykybd]\n"""\n'
                'model = "o5"\n')
        self.write("codex", text)
        self.run_plan("codex")
        data = tomllib.loads(self.read("codex"))
        self.assertEqual(data["developer_instructions"], "[mcp_servers.polykybd]\n")
        self.assertEqual(data["model"], "o5")
        self.assertEqual(data["mcp_servers"]["polykybd"]["args"], ["mcp"])
        self.assertEqual(self.plan("codex", install_=False).files[0].after.count('"""'), 2)

    def test_spaced_and_quoted_headers_are_the_same_table(self):
        for header in ('[mcp_servers . polykybd]', '[mcp_servers."polykybd"]',
                       "[ 'mcp_servers'.polykybd ]", '["mcp_servers"."poly\\u006bybd"]'):
            with self.subTest(header=header):
                self.write("codex", f'{header}\ncommand = "old"\n')
                self.run_plan("codex")
                text = self.read("codex")
                self.assertEqual(tomllib.loads(text)["mcp_servers"]["polykybd"]["command"],
                                 ARGV[0])
                self.assertNotIn("old", text)
                self.run_plan("codex", install_=False)
                self.assertFalse(os.path.exists(
                    install.config_path("codex", self.home, "linux", self.env)))

    def test_a_quoted_key_with_a_space_is_another_table(self):
        self.write("codex", '[mcp_servers." polykybd"]\ncommand = "other"\n')
        self.run_plan("codex")
        servers = tomllib.loads(self.read("codex"))["mcp_servers"]
        self.assertEqual(servers[" polykybd"]["command"], "other")
        self.assertEqual(servers["polykybd"]["command"], ARGV[0])

    def test_a_layout_it_cannot_edit_is_refused(self):
        # A dotted key defines our server outside a table header.
        self.write("codex", 'mcp_servers.polykybd.command = "old"\n')
        with self.assertRaises(install.InstallError):
            self.plan("codex")
        self.write("codex", "not = toml = at all\n")
        with self.assertRaises(install.InstallError):
            self.plan("codex")

    def test_dates_elsewhere_in_the_file_are_kept(self):
        self.write("codex", 'model = "o3"\nupdated = 2026-12-11T10:00:00Z\n\n[history]\nsince = 2026-01-01\n')
        self.run_plan("codex")
        data = tomllib.loads(self.read("codex"))
        self.assertEqual(str(data["history"]["since"]), "2026-01-01")
        self.assertIn("polykybd", data["mcp_servers"])
        self.run_plan("codex", install_=False)
        self.assertNotIn("mcp_servers", tomllib.loads(self.read("codex")))

    def test_codex_home_moves_the_file(self):
        self.env = {"CODEX_HOME": os.path.join(self.home, "elsewhere")}
        self.assertEqual(self.plan("codex").files[0].path,
                         os.path.join(self.home, "elsewhere", "config.toml"))


class OpencodeTest(_Home):

    def _write(self, data):
        path = install.opencode_config(self.home, {})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        return path

    def test_uninstall_takes_ours_out_of_the_file_v2_and_older(self):
        for data, where in (({"mcp": {"servers": {"polykybd": {}, "x": {}}}, "theme": "t"},
                             lambda d: d["mcp"]["servers"]),
                            ({"mcp": {"polykybd": {}, "x": {}}}, lambda d: d["mcp"])):
            with self.subTest(data=data):
                path = self._write(data)
                plan = install.plan("opencode", install=False, home=self.home, env={})
                self.assertIsNone(plan.command)
                hook_install.apply(plan.files)
                with open(path, encoding="utf-8") as fh:
                    after = json.load(fh)
                self.assertEqual(set(where(after)), {"x"})
        self.assertEqual(install.plan("opencode", install=False, home=self.home,
                                      env={}).files, [])

    def test_a_jsonc_file_is_refused(self):
        path = install.opencode_config(self.home, {})
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('{ // comment\n "mcp": {} }')
        with self.assertRaises(install.InstallError):
            install.plan("opencode", install=False, home=self.home, env={})


class PathsAndCommandsTest(unittest.TestCase):

    def test_claude_desktop_per_os(self):
        home = os.path.join("h", "u")
        self.assertTrue(install.config_path("claude-desktop", home, "darwin", {}).endswith(
            os.path.join("Library", "Application Support", "Claude", "claude_desktop_config.json")))
        self.assertEqual(install.config_path("claude-desktop", home, "win32",
                                             {"APPDATA": os.path.join("C", "AppData")}),
                         os.path.join("C", "AppData", "Claude", "claude_desktop_config.json"))
        self.assertEqual(install.config_path("claude-desktop", home, "linux", {}),
                         os.path.join(home, ".config", "Claude", "claude_desktop_config.json"))

    def test_copilot_home_and_the_vscode_alias(self):
        env = {"COPILOT_HOME": os.path.join("x", "cop")}
        self.assertEqual(install.config_path("copilot", "h", "linux", env),
                         os.path.join("x", "cop", "mcp-config.json"))
        self.assertEqual(install.client_name("VSCode"), "copilot")
        with self.assertRaises(install.InstallError):
            install.client_name("emacs")

    def test_command_clients_get_their_own_cli(self):
        add = install.plan("claude-code", argv=ARGV)
        self.assertEqual(add.command, ["claude", "mcp", "add", "--scope", "user",
                                       "polykybd", "--"] + ARGV)
        self.assertEqual(add.files, [])
        self.assertEqual(install.plan("claude-code", install=False, argv=ARGV).command,
                         ["claude", "mcp", "remove", "--scope", "user", "polykybd"])
        self.assertEqual(install.plan("opencode", argv=ARGV).command,
                         ["opencode", "mcp", "add", "polykybd", "--global", "--"] + ARGV)

    def test_polyctl_writes_nothing_when_the_file_changed_during_the_question(self):
        import argparse
        import unittest.mock as mock
        from polyhost.cli import polyctl
        shown = install.Plan("gemini", files=[hook_install.FileChange("/x/s.json", "", "{}\n")])
        moved = install.Plan("gemini", files=[hook_install.FileChange("/x/s.json", "{}", "[]")])
        args = argparse.Namespace(action="install", client="gemini", dry_run=False, yes=False)
        with mock.patch.object(install, "plan", side_effect=[shown, moved]), \
                mock.patch("builtins.input", return_value="y"), \
                mock.patch.object(hook_install, "apply") as apply, \
                mock.patch("builtins.print"):
            self.assertEqual(polyctl._cmd_mcp_install(args), 1)
        apply.assert_not_called()

    def test_every_client_has_an_after_line(self):
        self.assertEqual(set(install.AFTER), set(install.CLIENTS))


if __name__ == "__main__":
    unittest.main()
