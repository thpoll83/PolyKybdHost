"""`polyctl mcp install|uninstall <client>` (polyhost/mcp/install.py)."""
import json
import os
import shutil
import tempfile
import tomllib
import unittest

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

    def test_codex_home_moves_the_file(self):
        self.env = {"CODEX_HOME": os.path.join(self.home, "elsewhere")}
        self.assertEqual(self.plan("codex").files[0].path,
                         os.path.join(self.home, "elsewhere", "config.toml"))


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

    def test_every_client_has_an_after_line(self):
        self.assertEqual(set(install.AFTER), set(install.CLIENTS))


if __name__ == "__main__":
    unittest.main()
