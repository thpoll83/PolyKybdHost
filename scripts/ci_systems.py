#!/usr/bin/env python3
"""Which systems host-tests.yml runs the unit suite on, for a list of changed files.

    git diff --name-only --no-renames HEAD^1 HEAD | python scripts/ci_systems.py

prints a JSON list of runner names. A pull request that changes only files of one
system runs on Linux and that system. Linux always runs: only that job runs nearly the
whole suite. A file that is not in SYSTEM_FILES belongs to every system, so a missing
entry costs time and never skips a test. A push to main always runs on all systems.
"""
import json
import sys
from fnmatch import fnmatchcase

# An Intel Mac: jobs for macos-latest (Apple chip) waited 15 minutes for a free runner and
# were cancelled. app-installer.yml still runs on macos-latest.
LINUX, MACOS, WINDOWS = "ubuntu-latest", "macos-15-intel", "windows-latest"
ALL = [LINUX, MACOS, WINDOWS]

#: Files that do their work on one system only. The app imports some of them on every
#: system (host.py imports each input helper), so keep their top-level imports portable.
#: The run on main is the check for that.
SYSTEM_FILES = {
    LINUX: (
        "polyhost/gui/gnome_extension_page.py",
        "polyhost/handler/gnome_wayland_reporter.py",
        "polyhost/handler/kde_win_reporter.py",
        "polyhost/input/linux_*.py",
        "polyhost/input/xkb_*.py",
        "polyhost/res/forced_country_match_linux.txt",
        "polyhost/services/gnome_extension.py",
        "polyhost/services/linux_udev.py",
        "polyhost/services/xkb_layout.py",
        "tests/gui/gnome_extension_page_test.py",
        "tests/handler/gnome_wayland_reporter_test.py",
        "tests/handler/kde_win_reporter_test.py",
        "tests/input/data/xkb_*",
        "tests/input/linux_*_test.py",
        "tests/input/xkb_*_test.py",
        "tests/services/gnome_extension_test.py",
        "tests/services/linux_udev_test.py",
    ),
    MACOS: (
        "polyhost/input/mac_*.py",
        "polyhost/input/macos_*.py",
        "polyhost/res/forced_country_match_macos.txt",
        "polyhost/services/browser_url_macos.py",
        "polyhost/services/mac_layout.py",
        "polyhost/services/shortcut_source/macos.py",
        "polyhost/util/macos_ui.py",
        "tests/input/mac_*_test.py",
        "tests/input/macos_*_test.py",
        "tests/services/mac_layout_test.py",
        "tests/services/shortcut_source_macos_test.py",
    ),
    WINDOWS: (
        "polyhost/handler/win_*.py",
        "polyhost/input/win_*.py",
        "polyhost/res/forced_country_match_windows.txt",
        "polyhost/services/win_layout.py",
        "polyhost/services/wincompose_install.py",
        "scripts/win_layout_probe.py",
        "tests/handler/win_*_test.py",
        "tests/input/win_*_test.py",
        "tests/services/win_layout_test.py",
        "tests/services/wincompose_install_test.py",
    ),
}


def untested(path):
    """Files no test reads: the same ones that host-tests.yml does not start for."""
    return path.startswith(".claude/") or (
        path.endswith(".md") and not path.startswith("vscode-extension/"))


def system_of(path):
    """The one system a file belongs to, None for a shared file."""
    return next((system for system, patterns in SYSTEM_FILES.items()
                 if any(fnmatchcase(path, p) for p in patterns)), None)


def systems(changed):
    found = {system_of(path) for path in changed if not untested(path)}
    if not found or None in found:
        return ALL
    return [s for s in ALL if s == LINUX or s in found]


if __name__ == "__main__":
    print(json.dumps(systems([line for line in sys.stdin.read().splitlines() if line])))
