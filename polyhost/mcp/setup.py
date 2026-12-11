"""`polyctl mcp --setup`: the commands that register this MCP server with an AI client.

A client starts the server itself, outside the shell that activated a venv, so a
bare `polyctl` fails there when it is installed only in the venv: the start fails at
once and the client reports "Connection closed" (test round, 2026-12-02). These
lines name polyctl by its absolute path, or this Python with -m, the way the agent
hooks do (services/agents/hook_install.polyctl_argv). Stdlib only, like polyctl.
"""
from __future__ import annotations

import json
import os
import re
import shlex

from polyhost.services.agents.hook_install import polyctl_argv

SERVER_NAME = "polykybd"
_WINDOWS_SPECIAL = re.compile(r"[\s&|<>^()%!,;=]")


def server_argv() -> list[str]:
    """The absolute command that starts the MCP server."""
    return polyctl_argv() + ["mcp"]


def command_line(argv: list[str], windows: bool | None = None) -> str:
    """argv as one line to paste: Windows quoting (cmd, PowerShell) on Windows, POSIX
    shell quoting elsewhere, so a path with a space or an apostrophe stays one word."""
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.join(argv)
    # cmd.exe splits at & | < > ^ and expands %; a Windows path cannot contain ", so
    # double quotes around every argument with such a character keep it one word.
    return " ".join(f'"{a}"' if not a or _WINDOWS_SPECIAL.search(a) else a for a in argv)


INSTALL_HINT = ("polyctl mcp install <client> writes the entry for you (claude-code, "
                "claude-desktop, codex, copilot, gemini, qwen, opencode, cursor).")


def setup_text(windows: bool | None = None) -> str:
    argv = server_argv()
    entry = json.dumps({SERVER_NAME: {"command": argv[0], "args": argv[1:]}})
    return "\n".join([
        INSTALL_HINT,
        "",
        "Claude Code:",
        f"  claude mcp add {SERVER_NAME} -- {command_line(argv, windows)}",
        "",
        "Other MCP clients, as an entry in their list of servers:",
        f"  {entry}",
        "",
        "Both use the absolute path: a client does not start the command in this "
        "shell, so a polyctl that is only in a venv is not on its PATH.",
        "PolyKybdHost answers only while the setting is on: "
        "polyctl settings set mcp_enabled true",
    ])
