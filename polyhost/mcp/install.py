"""`polyctl mcp install|uninstall <client>`: register this MCP server with an AI client.

The formats come from each client's own documentation (checked 2026-12-11; the
table is in docs/mcp-server-plan.md -> *Registering the server with a client*).
Two ways:

- **The client's own command** for Claude Code (`claude mcp add --scope user`) and
  opencode (`opencode mcp add --global`). Their docs do not say where in the file the
  entry goes (Claude Code), or the file format just changed (opencode V2). The plan
  is the command line; when the client is not on PATH, polyctl prints it to run.
- **An entry in the client's config file** for the others: a `polykybd` server in
  `mcpServers` (JSON) or a `[mcp_servers.polykybd]` table (Codex, TOML). The rest of
  the file is kept. A file that is not valid JSON is not touched.

Nothing here turns on `mcp_enabled`: that stays a separate step the user takes
(maintainer, 2026-12-11). Stdlib only, like polyctl.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field

from polyhost.mcp.setup import SERVER_NAME, server_argv
from polyhost.services.agents.hook_install import FileChange

# Client -> what it is called in messages. "copilot" is the GitHub Copilot CLI; VS
# Code's Copilot reads the same file (~/.copilot/mcp-config.json).
CLIENTS = {
    "claude-code": "Claude Code",
    "claude-desktop": "Claude Desktop",
    "codex": "Codex CLI",
    "copilot": "GitHub Copilot CLI and VS Code",
    "gemini": "Gemini CLI",
    "qwen": "Qwen Code",
    "opencode": "opencode",
    "cursor": "Cursor",
}
ALIASES = {"vscode": "copilot", "vs-code": "copilot", "claude": "claude-code"}
COMMAND_CLIENTS = ("claude-code", "opencode")

# What the client needs after a change, from its documentation.
AFTER = {
    "claude-code": "Start a new Claude Code session; /mcp lists the server.",
    "claude-desktop": "Quit Claude Desktop completely and start it again.",
    "codex": "Start a new Codex session.",
    "copilot": "Start a new Copilot CLI session, or reload VS Code.",
    "gemini": "Start a new Gemini CLI session; /mcp lists the server.",
    "qwen": "Restart Qwen Code.",
    "opencode": "Start a new opencode session.",
    "cursor": "Restart Cursor.",
}


class InstallError(Exception):
    pass


@dataclass
class Plan:
    client: str
    files: list[FileChange] = field(default_factory=list)
    command: list[str] | None = None      # the client's own command to run instead


def client_name(name: str) -> str:
    """The client key for a name the user typed, or InstallError."""
    key = ALIASES.get(str(name).lower(), str(name).lower())
    if key not in CLIENTS:
        raise InstallError(f"unknown client {name!r}; use one of: {', '.join(CLIENTS)}")
    return key


def claude_desktop_config(home: str, platform: str | None = None,
                          env: dict | None = None) -> str:
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "darwin":
        return os.path.join(home, "Library", "Application Support", "Claude",
                            "claude_desktop_config.json")
    if platform.startswith("win"):
        appdata = env.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
        return os.path.join(appdata, "Claude", "claude_desktop_config.json")
    return os.path.join(home, ".config", "Claude", "claude_desktop_config.json")


def config_path(client: str, home: str | None = None, platform: str | None = None,
                env: dict | None = None) -> str | None:
    """The file a client keeps its servers in; None for a command client."""
    home = home or os.path.expanduser("~")
    env = os.environ if env is None else env
    if client == "claude-desktop":
        return claude_desktop_config(home, platform, env)
    if client == "codex":
        return os.path.join(env.get("CODEX_HOME") or os.path.join(home, ".codex"),
                            "config.toml")
    if client == "copilot":
        return os.path.join(env.get("COPILOT_HOME") or os.path.join(home, ".copilot"),
                            "mcp-config.json")
    if client == "gemini":
        return os.path.join(home, ".gemini", "settings.json")
    if client == "qwen":
        return os.path.join(home, ".qwen", "settings.json")
    if client == "cursor":
        return os.path.join(home, ".cursor", "mcp.json")
    return None


def json_entry(client: str, argv: list[str]) -> dict:
    """The server entry, in the shape the client's documentation shows."""
    entry = {"command": argv[0], "args": list(argv[1:])}
    if client == "copilot":
        return {"type": "local", **entry, "tools": ["*"]}
    if client == "cursor":
        return {"type": "stdio", **entry}
    return entry


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise InstallError(f"cannot read {path}: {exc}") from None


def _plan_json(client: str, path: str, install: bool, argv: list[str]) -> list[FileChange]:
    before = _read(path)
    try:
        data = json.loads(before) if before.strip() else {}
    except ValueError as exc:
        raise InstallError(f"{path} is not plain JSON ({exc}); add the entry by hand "
                           "(polyctl mcp --setup prints it)") from None
    if not isinstance(data, dict):
        raise InstallError(f"{path} does not hold a JSON object; add the entry by hand")
    servers = data.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        raise InstallError(f"mcpServers in {path} is not an object; add the entry by hand")
    servers = dict(servers or {})
    if install:
        servers[SERVER_NAME] = json_entry(client, argv)
    elif SERVER_NAME in servers:
        del servers[SERVER_NAME]
    else:
        return []
    data = dict(data)
    data["mcpServers"] = servers
    if not install and not servers:
        del data["mcpServers"]
    after = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if after == before:
        return []
    return [FileChange(path, before, after)]


_TABLE = re.compile(r"^\s*\[(?P<name>[^\[\]]+)\]\s*(#.*)?$")


def _toml_string(text: str) -> str:
    """A TOML basic string: JSON's escapes are valid TOML escapes."""
    return json.dumps(text, ensure_ascii=False)


def _plan_codex(path: str, install: bool, argv: list[str]) -> list[FileChange]:
    """`[mcp_servers.polykybd]` (and its sub-tables) replaced or removed by line, so
    the user's comments and other tables stay as they are."""
    before = _read(path)
    lines = before.splitlines()
    ours = f"mcp_servers.{SERVER_NAME}"
    kept, skipping = [], False
    for line in lines:
        m = _TABLE.match(line)
        if m:
            name = m.group("name").strip().replace('"', "")
            skipping = name == ours or name.startswith(ours + ".")
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    if install:
        block = [f"[{ours}]", f"command = {_toml_string(argv[0])}",
                 "args = [" + ", ".join(_toml_string(a) for a in argv[1:]) + "]"]
        kept += ([""] if kept else []) + block
    after = "\n".join(kept) + "\n" if kept else ""
    if after == before or (not after and not before):
        return []
    return [FileChange(path, before, after)]


def plan(client: str, install: bool = True, home: str | None = None,
         argv: list[str] | None = None, platform: str | None = None,
         env: dict | None = None) -> Plan:
    client = client_name(client)
    argv = argv or server_argv()
    if client == "claude-code":
        cmd = (["claude", "mcp", "add", "--scope", "user", SERVER_NAME, "--"] + argv
               if install else ["claude", "mcp", "remove", "--scope", "user", SERVER_NAME])
        return Plan(client, command=cmd)
    if client == "opencode":
        cmd = (["opencode", "mcp", "add", SERVER_NAME, "--global", "--"] + argv
               if install else ["opencode", "mcp", "remove", SERVER_NAME, "--global"])
        return Plan(client, command=cmd)
    path = config_path(client, home, platform, env)
    if client == "codex":
        return Plan(client, files=_plan_codex(path, install, argv))
    return Plan(client, files=_plan_json(client, path, install, argv))
