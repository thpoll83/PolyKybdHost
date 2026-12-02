"""`polyctl mcp --setup`: the commands that register this MCP server with an AI client.

A client starts the server itself, outside the shell that activated a venv, so a
bare `polyctl` fails there when it is installed only in the venv: the start fails at
once and the client reports "Connection closed" (test round, 2026-12-02). These
lines name polyctl by its absolute path, or this Python with -m, the way the agent
hooks do (services/agents/hook_install.polyctl_argv). Stdlib only, like polyctl.
"""
from __future__ import annotations

import json

from polyhost.services.agents.hook_install import _shell_command, polyctl_argv

SERVER_NAME = "polykybd"


def server_argv() -> list[str]:
    """The absolute command that starts the MCP server."""
    return polyctl_argv() + ["mcp"]


def setup_text() -> str:
    argv = server_argv()
    entry = json.dumps({SERVER_NAME: {"command": argv[0], "args": argv[1:]}})
    return "\n".join([
        "Claude Code:",
        f"  claude mcp add {SERVER_NAME} -- {_shell_command(argv)}",
        "",
        "Other MCP clients, as an entry in their list of servers:",
        f"  {entry}",
        "",
        "Both use the absolute path: a client does not start the command in this "
        "shell, so a polyctl that is only in a venv is not on its PATH.",
        "PolyKybdHost answers only while the setting is on: "
        "polyctl settings set mcp_enabled true",
    ])
