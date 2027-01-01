#!/usr/bin/env python3
"""Run the unit suite with a stall watchdog.

Twice, on 2026-08-03, the suite wedged past a 200 s timeout with no output —
and a bare `timeout` kill tells you *nothing* about where. This runner arms
`faulthandler.dump_traceback_later`, so a stall prints every thread's stack and
exits non-zero rather than dying silently.

The watchdog is re-armed at the START OF EACH TEST, so `--timeout` bounds one
test (plus the class/module fixtures around it), never the whole run. A
whole-run budget went stale as the suite grew: it was documented as ~25 s, then
65–90 s, then measured 125–131 s, and a budget below the real length fires on a
healthy run, landing its dump wherever teardown happens to be.

    python scripts/run_tests.py                 # whole suite, 120 s per test
    python scripts/run_tests.py --timeout 30
    python scripts/run_tests.py -s tests/device # one package
    python scripts/run_tests.py --exclude tests/fuzz   # all but one package
    python scripts/run_tests.py --firmware      # the files that name ../qmk_firmware
    python scripts/run_tests.py --firmware all  # and those that show its keycap preview
    python scripts/run_tests.py --firmware all --jobs 4   # four files at the same time
    xvfb-run -a python scripts/run_tests.py     # + the GUI-subprocess tests

Use it in place of `python -m unittest discover …` whenever a run might hang;
`-m unittest` remains perfectly fine for a quick targeted module.

Before it runs anything it checks `requirements-test.txt`. In a venv it installs
what is missing (`--no-install` only reports); outside one it stops with the
command, so it never installs into a system Python. A missing package used to
make dozens of tests ERROR as if they were regressions, in every fresh container.

A crash (SIGSEGV, SIGABRT) prints the stack of the CRASHING thread only, and the
runner keeps the id of the running test in `--current-file`. The suite leaves
more than 100 worker threads alive, and a dump of every thread stops at 100, the
oldest last: the crashing main thread was cut off on 2026-12-17, and the log did
not say which test ran (#1186, 2 of 4 Linux runs). After a crash:

    cat "$RUNNER_TEMP/run_tests_current.txt"    # in CI: the test that was running
    cat .run_tests_current.txt                  # locally, in the checkout

⚠️ Do not run two `xvfb-run -a` invocations at once — see CLAUDE.md; they race
for a display number and the loser hangs. That is separate from the stall above.
"""
from __future__ import annotations

import argparse
import faulthandler
import importlib
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
import importlib.metadata as metadata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_REQUIREMENTS = REPO_ROOT / "requirements-test.txt"


def requirement_lines(path: Path, _seen=None) -> list[str]:
    """The requirement lines of ``path``, following ``-r`` includes. Other
    pip options (``--index-url``, ``-c``, ``-e``) name no package to check, so
    they are dropped; pip still reads them during the install."""
    seen = set() if _seen is None else _seen
    path = path.resolve()
    if path in seen:
        return []
    seen.add(path)
    lines = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split(" #", 1)[0].split("\t#", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        include = re.match(r"(?:-r|--requirement)(?:\s+|=)(.+)", line)
        if include:
            lines += requirement_lines(path.parent / include.group(1).strip(), seen)
        elif not line.startswith("-"):
            lines.append(line)
    return lines


def missing_requirements(path: Path = TEST_REQUIREMENTS) -> list[str]:
    """The lines of ``path`` this interpreter does not satisfy.

    Uses ``packaging`` for markers and versions when it is installed. A venv
    without it (``packaging`` is itself on the list) gets a name-only check and
    the one marker form the lists use, ``sys_platform == "…"``. A line that is
    not a plain requirement (a URL, a path to a wheel) is not checked."""
    try:
        from packaging.requirements import InvalidRequirement, Requirement
    except ImportError:
        Requirement = None
    missing = []
    for line in requirement_lines(path):
        if Requirement is not None:
            try:
                req = Requirement(line)
            except InvalidRequirement:
                continue
            if req.marker is not None and not req.marker.evaluate():
                continue
            name, spec = req.name, req.specifier
        else:
            m = re.search(r';\s*sys_platform\s*==\s*["\']([^"\']+)["\']', line)
            if m and m.group(1) != sys.platform:
                continue
            n = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*(?=\s*(?:[\[<>=!~;]|$))", line)
            if n is None:
                continue
            name, spec = n.group(0), None
        try:
            version = metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(line)
            continue
        if spec and not spec.contains(version, prereleases=True):
            missing.append(line)
    return list(dict.fromkeys(missing))   # both lists name Pillow and fonttools


def check_requirements(install: bool) -> bool:
    """True when the test requirements are met, installing them first when
    ``install`` and this is a venv. Prints what it found and did."""
    missing = missing_requirements()
    if not missing:
        return True
    command = [sys.executable, "-m", "pip", "install", "-r", str(TEST_REQUIREMENTS)]
    print("Missing test requirements: " + ", ".join(missing), flush=True)
    in_venv = sys.prefix != sys.base_prefix
    if not (install and in_venv):
        why = "--no-install" if in_venv else "not a venv (use .venv/bin/python)"
        print(f"Not installing ({why}). Install with:\n  {' '.join(command)}")
        return False
    print("Installing: " + " ".join(command), flush=True)
    # Audit: list form, no shell. Every element is fixed: this interpreter,
    # pip's own arguments, and TEST_REQUIREMENTS, a path built from __file__.
    # No user, environment or network input reaches the argv.
    if subprocess.run(command, check=False).returncode != 0:  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
        return False
    still = missing_requirements()
    if still:
        print("Still missing after the install: " + ", ".join(still))
    return not still


def check_system() -> None:
    """Warn about the system pieces pip cannot install."""
    try:
        # import_module, not `import hid`: the import loads the hidapi library,
        # and an unused name is a CodeQL finding that noqa does not silence.
        importlib.import_module("hid")
    except ImportError as exc:
        print(f"WARNING: the hid module does not load ({exc}). Install the hidapi "
              "system libraries: sudo apt-get install -y libhidapi-hidraw0 libhidapi-libusb0")
    # pywinctl imports pymonctl, which on Linux needs xrandr and xset: without
    # them every test that imports handler/active_window ERRORs (74 of them on
    # 2026-10-22, the same on main).
    if sys.platform.startswith("linux") and not (shutil.which("xrandr") and shutil.which("xset")):
        print("WARNING: xrandr or xset is missing, so pywinctl does not import and the "
              "window tests ERROR: sudo apt-get install -y x11-xserver-utils")
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        print("NOTE: no DISPLAY, so the GUI tests skip. Run under `xvfb-run -a` for them.")


def without_package(suite: unittest.TestSuite, package: str) -> unittest.TestSuite:
    """``suite`` without the tests of ``package``, a path such as ``tests/fuzz``.
    A module of the package that failed to import is dropped too."""
    parts = [p for p in package.replace("\\", "/").split("/") if p not in ("", ".")]
    marker = "." + ".".join(parts) + "."
    kept = unittest.TestSuite()
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            kept.addTest(without_package(item, package))
        elif marker not in "." + item.id():
            kept.addTest(item)
    return kept


#: The test files `--firmware` runs contain one of these words. The search takes too many
#: files on purpose: one that only names the firmware costs seconds, and one that is left
#: out is a test nobody runs with a firmware checkout.
FIRMWARE_WORDS = ("fw_checkout", "qmk_firmware")
#: `--firmware all` adds these: the layout editor and the macro keys draw their keycaps
#: from the checkout and do not name it. They take most of the time, so --jobs starts them
#: first.
#: Checked on 2026-12-24 by recording the files each test module opens: all that read the
#: checkout are in one of the two groups.
PREVIEW_WORDS = ("layout_dialog", "macro_label", "macro_look")
#: The one skip that is right with a firmware checkout: preview_data_test, until the
#: preview data is exported from that firmware.
EXPECTED_FIRMWARE_SKIP = "the export came from"


def firmware_modules(start_dir: str, pattern: str, words: tuple[str, ...]) -> list[str]:
    """The names of the test modules whose text contains one of ``words``."""
    files = sorted(Path(start_dir).resolve().rglob(pattern))
    return [".".join(f.relative_to(REPO_ROOT).with_suffix("").parts) for f in files
            if any(word in f.read_text(encoding="utf-8") for word in words)]


def firmware_skips(skipped) -> list[str]:
    """The skips of a result that say a firmware file is missing. In a run of the
    firmware tests they are failures: the test did not check anything."""
    return [f"{test.id()}: {why}" for test, why in skipped
            if re.search("firmware|checkout", why) and EXPECTED_FIRMWARE_SKIP not in why]


def longest_first(modules: list[str]) -> list[str]:
    """The order to start test files in: those that draw keycaps first, the largest before
    the others, so that no long file is left for the end."""
    def size(name):
        text = REPO_ROOT.joinpath(*name.split(".")).with_suffix(".py").read_text(encoding="utf-8")
        return any(word in text for word in PREVIEW_WORDS), len(text)
    return sorted(modules, key=size, reverse=True)


def run_in_processes(modules: list[str], jobs: int, timeout: float, current_file: Path) -> int:
    """Run each test file in its own process, ``jobs`` at a time. Prints the output of a file
    when it ends, and the files that failed at the end."""
    def run(name):
        current = current_file.with_name(f"{current_file.stem}_{name}.txt")
        started = time.monotonic()
        # Audit: list form, no shell. This interpreter, this file, and names of test files
        # found below the start folder.
        # nosemgrep
        done = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--no-install", "--module", name,
             "--timeout", str(timeout), "--current-file", str(current)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=REPO_ROOT, check=False)
        text = done.stdout.decode("utf-8", "replace")
        if current.exists():         # only a process that died leaves it
            text += f"\nIt stopped in: {current.read_text(encoding='utf-8')}"
            current.unlink()
        return name, done.returncode, text, time.monotonic() - started

    started, failed, tests = time.monotonic(), [], 0
    with ThreadPoolExecutor(jobs) as pool:
        for future in as_completed([pool.submit(run, name) for name in longest_first(modules)]):
            name, code, text, seconds = future.result()
            print(f"\n==== {name}: {'passed' if code == 0 else 'FAILED'}, {seconds:.1f}s\n"
                  f"{text.strip()}", flush=True)
            tests += sum(int(n) for n in re.findall(r"^Ran (\d+) tests? in", text, re.M))
            if code:
                failed.append(name)
    print(f"\n{len(modules)} files, {tests} tests, {jobs} at the same time: "
          f"elapsed {time.monotonic() - started:.1f}s")
    if failed:
        print("FAILED:\n  " + "\n  ".join(sorted(failed)))
    return 1 if failed else 0


class _WatchdogResult(unittest.TextTestResult):
    """Re-arms the stall watchdog as each test starts, and writes the test's id
    to `current_file` so a crash that kills the process still names it."""
    timeout = 0.0
    current_file: Path | None = None

    def startTest(self, test):
        if self.timeout > 0:
            faulthandler.dump_traceback_later(self.timeout, exit=True)
        if self.current_file is not None:
            self.current_file.write_text(test.id() + "\n", encoding="utf-8")
        super().startTest(test)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("-s", "--start-dir", default="./tests",
                    help="discovery root (default: ./tests)")
    ap.add_argument("-p", "--pattern", default="*_test.py")
    ap.add_argument("--exclude", action="append", default=[], metavar="DIR",
                    help="leave out the tests of this package, e.g. tests/fuzz "
                         "(may be given more than once)")
    ap.add_argument("--firmware", nargs="?", const="named", choices=("named", "all"),
                    help="run only the test files that name the qmk_firmware checkout "
                         "beside this repo (about a minute), or with `all` also those that "
                         "draw keycaps from it (about 6 minutes, 2 with --jobs 4); a test "
                         "that skips for a missing firmware file is a failure")
    ap.add_argument("--jobs", type=int, default=1, metavar="N",
                    help="with --firmware: run N test files at the same time, each in its "
                         "own process")
    ap.add_argument("--module", help=argparse.SUPPRESS)     # one file of a --jobs run
    ap.add_argument("-v", "--verbose", action="count", default=1)
    ap.add_argument("--no-install", action="store_true",
                    help="only report missing test requirements, do not install them")
    ap.add_argument("--current-file", type=Path,
                    default=(Path(os.environ["RUNNER_TEMP"]) / "run_tests_current.txt"
                             if os.environ.get("RUNNER_TEMP")
                             else REPO_ROOT / ".run_tests_current.txt"),
                    help="file that holds the id of the running test, for a crash "
                         "that kills the process (default: $RUNNER_TEMP in CI, else "
                         "the checkout: not a shared temp folder another account "
                         "could place a link in)")
    ap.add_argument("--timeout", type=float, default=120.0,
                    help="seconds ONE test may run before all thread stacks are "
                         "dumped and the run exits (0 disables the watchdog)")
    args = ap.parse_args()
    if args.jobs != 1 and not args.firmware:
        ap.error("--jobs needs --firmware: the other tests were not checked side by side")
    if args.jobs < 1:
        ap.error("--jobs needs a number from 1")

    firmware = REPO_ROOT.parent / "qmk_firmware" / "keyboards" / "polykybd"
    if args.firmware and not firmware.is_dir():
        print(f"No firmware checkout: {firmware} does not exist.")
        return 2
    if not check_requirements(install=not args.no_install):
        return 2
    if not args.module:
        check_system()
    words = FIRMWARE_WORDS + (PREVIEW_WORDS if args.firmware == "all" else ())
    if args.jobs > 1:
        return run_in_processes(firmware_modules(args.start_dir, args.pattern, words),
                                args.jobs, args.timeout, args.current_file)

    # all_threads=False: a crash prints the crashing thread only. With every
    # thread, the dump stops at 100 and the crashing thread, often the oldest
    # (main) one, is not printed. The stall watchdog below still dumps them all.
    faulthandler.enable(all_threads=False)
    _WatchdogResult.current_file = args.current_file
    if args.timeout > 0:
        # exit=True: a wedged run fails instead of hanging, with every thread's
        # stack dumped. The first window covers discovery; each test re-arms it.
        faulthandler.dump_traceback_later(args.timeout, exit=True)
    _WatchdogResult.timeout = args.timeout

    if args.firmware or args.module:
        sys.path.insert(0, str(REPO_ROOT))
        suite = unittest.TestLoader().loadTestsFromNames(
            [args.module] if args.module
            else firmware_modules(args.start_dir, args.pattern, words))
    else:
        suite = unittest.TestLoader().discover(
            args.start_dir, pattern=args.pattern, top_level_dir=str(REPO_ROOT))
    for package in args.exclude:
        suite = without_package(suite, package)
    started = time.monotonic()
    result = unittest.TextTestRunner(verbosity=args.verbose,
                                     resultclass=_WatchdogResult).run(suite)
    if args.timeout > 0:
        faulthandler.cancel_dump_traceback_later()

    args.current_file.unlink(missing_ok=True)
    print(f"\nelapsed {time.monotonic() - started:.1f}s")
    missing = firmware_skips(result.skipped) if args.firmware or args.module else []
    if missing:
        print("Skipped for a missing firmware file:\n  " + "\n  ".join(missing))
    return 0 if result.wasSuccessful() and not missing else 1


if __name__ == "__main__":
    sys.exit(main())
