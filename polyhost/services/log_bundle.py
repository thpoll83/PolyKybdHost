"""Collect PolyHost's log files into something a user can hand over.

Seven files (LOG_SOURCES): ``host_log.txt``, ``daemon_log.txt``,
``polykybd_console.txt``, ``startup_log.txt``, ``forwarder_log.txt`` and
``crash_log.txt`` in the app's working directory, plus the agent hook log in
the config folder. The rotating ones keep up to three ``.1``/``.2``/``.3``
backups; daemon-by-default splits the story between daemon and GUI logs.

**Qt-free**, shared by the tray GUI, ``polyctl`` and the headless daemon:

- :func:`build_bundle` writes a ``.zip`` (logs + diagnostics + redacted
  settings) sliced to a timeframe,
- :func:`collect_text` / :func:`recent_text` return the same as text,
- :func:`redact_text` strips window titles, the sensitive part of a log.
"""

from __future__ import annotations

import os
import platform
import re
import stat
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from polyhost.services.agents import hook_log
from polyhost.util import crash_log


class LogSource(NamedTuple):
    """One collectable log file.

    The label names the file in the bundle and the clipboard section; the
    filename is what the handlers (host.py, headless.py, main_app.py,
    forwarder.py) open. ``sliced`` is declared per source, not in a side table.
    """

    label: str
    filename: str
    sliced: bool = True
    title: str = ""      # tab name in the GUI log viewers; see viewer_files()
    # "config": the file is in the config folder, not the log folder (the agent
    # hook log: a hook runs in the agent's working folder). An explicit
    # `log_dir` (tests, `polyctl logs bundle --dir`) still holds every source.
    folder: str = ""


LOG_SOURCES: tuple[LogSource, ...] = (
    LogSource("host", "host_log.txt", title="PolyHost Log"),
    LogSource("daemon", "daemon_log.txt", title="Daemon Log"),
    LogSource("keyboard-console", "polykybd_console.txt", title="PolyKybd Console Log"),
    LogSource("startup", "startup_log.txt", title="Startup Log"),
    LogSource("forwarder", "forwarder_log.txt", title="Forwarder Log"),
    # ⚠️ NEVER time-sliced: `faulthandler` writes its dump with no marker line, so
    # slicing would tie it to an older `session start` and drop the crash. Small
    # and unrotated. The filename comes from crash_log so writer and collector
    # agree.
    LogSource("crash", crash_log.CRASH_LOG, sliced=False, title="Crash Log"),
    # The agent hook log has the same "[date time,ms]" line start, and moves to
    # `.1` like a RotatingFileHandler (services/agents/hook_log.py).
    LogSource("agent-hooks", hook_log.FILE_NAME, title="Agent Hook Log", folder="config"),
)


def _source_dir(source: LogSource, d: Path, explicit: bool) -> Path:
    """The folder of one source: `d`, or the config folder for a "config"
    source when no `log_dir` was given."""
    if source.folder == "config" and not explicit:
        from polyhost.server import protocol
        return Path(protocol.agent_hook_log_path()).parent
    return d

# Derived from the declaration above — never hand-maintained.
_SLICED: dict[str, bool] = {s.label: s.sliced for s in LOG_SOURCES}

# RotatingFileHandler(backupCount=3) — the highest suffix is the OLDEST.
MAX_BACKUPS = 9

DEFAULT_SINCE = "24h"

# Settings values that are secrets or identifiers rather than configuration.
# These are masked ALWAYS, independent of the window-title redaction flag: a
# shared token stays a secret whether or not the user ticked "redact".
_ALWAYS_MASKED_SETTINGS = ("browser_report_token", "telemetry_install_id")

# "[2026-08-17 12:34:56,789] INFO ..." — every handler formats with the default
# asctime, including MultiLineFormatter's continuation-line prefix.
_TIMESTAMP_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3})\]")


class LogBundleError(Exception):
    """Raised when a bundle cannot be produced at all (e.g. no logs found)."""


@dataclass
class SourceResult:
    """One log source after slicing: what went in, and what it cost."""
    label: str
    files: list[Path] = field(default_factory=list)
    lines: int = 0
    bytes: int = 0


@dataclass
class BundleResult:
    path: Path
    sources: list[SourceResult] = field(default_factory=list)
    redacted: bool = False
    since: datetime | None = None

    @property
    def total_lines(self) -> int:
        return sum(s.lines for s in self.sources)

    def summary(self) -> str:
        size_kb = max(1, self.path.stat().st_size // 1024) if self.path.exists() else 0
        parts = [f"{s.label} ({s.lines} line{'' if s.lines == 1 else 's'})"
                 for s in self.sources if s.lines]
        body = ", ".join(parts) if parts else "no log lines in range"
        return f"{self.path.name} — {size_kb} KB: {body}"


# --------------------------------------------------------------------------
# Locating the logs
# --------------------------------------------------------------------------

def default_log_dir() -> Path:
    """Best guess at where the logs are.

    Handlers open **relative** names, so it is the writer's cwd: the repo root
    for the GUI and its daemon (the launchers ``cd`` there). ``polyctl`` often
    runs elsewhere, so prefer a candidate that has logs, else the cwd.
    """
    candidates = [Path.cwd(), Path(__file__).resolve().parent.parent.parent]
    for cand in candidates:
        try:
            if any((cand / s.filename).exists() for s in LOG_SOURCES):
                return cand
        except OSError:
            continue
    return candidates[0]


def _rotation_chain(log_dir: Path, name: str) -> list[Path]:
    """Every existing file for one source, OLDEST first (``.3`` .. ``.1``, then
    the base name), so the concatenation is chronological.
    """
    chain: list[Path] = []
    for i in range(MAX_BACKUPS, 0, -1):
        p = log_dir / f"{name}.{i}"
        if p.exists():
            chain.append(p)
    base = log_dir / name
    if base.exists():
        chain.append(base)
    return chain


@dataclass
class ClearResult:
    """What clear_logs() actually managed to empty."""
    removed: list[Path] = field(default_factory=list)     # backups deleted
    truncated: list[Path] = field(default_factory=list)   # live files emptied
    bytes_freed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def files(self) -> int:
        return len(self.removed) + len(self.truncated)

    @property
    def freed_kb(self) -> int:
        # max(1, …) keeps a sub-KB clear from reading as "freed 0 KB", but it
        # must not invent a kilobyte when there was genuinely nothing to free
        # (clearing twice in a row, or a set of already-empty files).
        return max(1, self.bytes_freed // 1024) if self.bytes_freed else 0

    def summary(self) -> str:
        """English, for the log and polyctl. The log viewer builds its own
        translated sentence from ``files`` and ``freed_kb``."""
        if not self.files:
            return "no log files to clear"
        return "cleared %d file(s), freed %d KB" % (self.files, self.freed_kb)


def clear_logs(log_dir: Path | str | None = None) -> ClearResult:
    """Empty every log this app writes. Best effort, per file.

    ⚠️ Live files are TRUNCATED, not deleted: ``host_log.txt`` is open here,
    ``daemon_log.txt`` in another process, ``crash_log.txt`` in both plus
    ``faulthandler``'s raw fd.

    * Windows will not delete a file another process holds open.
    * A deleted crash log leaves ``faulthandler``'s fd on a dead inode, so the
      next crash dump is lost (see ``crash_log.trim_if_oversized``).

    Truncation is safe because every writer appends (O_APPEND). Rotated backups
    are not open, so they are removed. Driven off LOG_SOURCES, as
    :func:`viewer_files`.
    """
    d = Path(log_dir) if log_dir else default_log_dir()
    result = ClearResult()
    cleared_crash = False
    for source in LOG_SOURCES:
        for path in _rotation_chain(_source_dir(source, d, bool(log_dir)), source.filename):
            # lstat: a symlink must not make the truncate empty a file outside the log
            # directory. Only regular files. (A swap between check and truncate is not
            # guarded; the directory is the user's.)
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue  # a rotation moved it between listing and stat
            except OSError as exc:
                result.errors.append("%s: %s" % (path.name, exc))
                continue
            if not stat.S_ISREG(st.st_mode):
                result.errors.append("%s: not a regular file, left alone" % path.name)
                continue
            size = st.st_size
            try:
                if path.name == source.filename:      # the live file
                    os.truncate(path, 0)
                    result.truncated.append(path)
                    cleared_crash |= source.label == "crash"
                else:                                  # a rotated backup
                    path.unlink()
                    result.removed.append(path)
                result.bytes_freed += size
            except OSError as exc:
                # One unwritable file must not abandon the rest.
                result.errors.append("%s: %s" % (path.name, exc))
    # ⚠️ Report a lost marker: otherwise the emptied crash log reads as "0
    # session(s)" with no reason (see note_cleared()).
    if cleared_crash and not crash_log.note_cleared(str(d / crash_log.CRASH_LOG)):
        result.errors.append(
            "%s: could not record the clear marker or the new session start"
            % crash_log.CRASH_LOG)
    return result


def viewer_files(always: tuple[str, ...] = (),
                 log_dir: Path | str | None = None) -> dict[str, str]:
    """``{tab title: absolute path}`` for a GUI log viewer, from LOG_SOURCES.

    ``always`` names sources this app writes itself, which get a tab even before
    the file exists; others appear once they exist. Both tray apps use this, so
    their lists cannot drift.
    """
    d = Path(log_dir) if log_dir else default_log_dir()
    out: dict[str, str] = {}
    for source in LOG_SOURCES:
        if not source.title:
            continue
        path = _source_dir(source, d, bool(log_dir)) / source.filename
        if source.label in always or path.exists():
            # ⚠️ ABSOLUTE: LogViewerDialog opens the value directly, and a bare name would
            # resolve against the process cwd, not default_log_dir(). Also makes "open
            # containing folder" work.
            out[source.title] = str(path)
    return out


def discover(log_dir: Path | str | None = None) -> dict[str, list[Path]]:
    """Map each source label to its rotation chain (only sources that exist)."""
    d = Path(log_dir) if log_dir else default_log_dir()
    found = {}
    for source in LOG_SOURCES:
        chain = _rotation_chain(_source_dir(source, d, bool(log_dir)), source.filename)
        if chain:
            found[source.label] = chain
    return found


# --------------------------------------------------------------------------
# Time slicing
# --------------------------------------------------------------------------

def parse_timestamp(line: str) -> datetime | None:
    """The datetime a log line starts with, or None for a continuation line."""
    m = _TIMESTAMP_RE.match(line)
    if not m:
        return None
    try:
        stamp = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return stamp.replace(microsecond=int(m.group(2)) * 1000)


def crash_summary(log_dir: Path | str | None = None) -> str | None:
    """A factual one-liner about ``crash_log.txt``, or None when there is none.

    Not a verdict: the session writing the report (and a live daemon) is itself
    a ``session start`` without ``clean exit``, so "it crashed" would always
    fire. Counts only; the attached file has the pairing.
    """
    chain = _rotation_chain(Path(log_dir) if log_dir else default_log_dir(),
                            crash_log.CRASH_LOG)
    if not chain:
        return None
    counts = {"session start": 0, "clean exit": 0, "exception": 0}
    faults = 0
    newest = None
    # A native dump has no marker and spans lines: a fatal signal prints "Fatal
    # Python error: …" then "Current thread 0x…", a bare dump only the latter, so
    # a dump runs from its first such line to the next marker.
    # ⚠️ A Windows SEH dump starts "Windows fatal exception" and may have no
    # "Current thread" line.
    # A Windows process can survive its dump, so each header line starts a new
    # dump; only a bare "Current thread" line joins the header before it.
    in_dump = False
    # A deliberate clear is shown, or "0 session(s)" reads as "never crashed". A
    # trim is not shown (the counts stay meaningful).
    cleared = None
    for line in _read_chain(chain):
        if line.startswith(crash_log.DUMP_START_PREFIXES):
            if not in_dump or line.startswith("Windows fatal exception"):
                faults += 1
                in_dump = True
            continue
        marker = crash_log.parse_marker(line)
        if marker is None:
            continue
        in_dump = False
        what, _pid, newest = marker
        if what.startswith("session start"):
            counts["session start"] += 1
        elif what.startswith("clean exit"):
            counts["clean exit"] += 1
        elif "exception" in what:
            counts["exception"] += 1
        elif what.startswith("crash log cleared"):
            cleared = newest
    parts = [f"{counts['session start']} session(s)",
             f"{counts['clean exit']} clean exit(s)"]
    if counts["exception"]:
        parts.append(f"{counts['exception']} unhandled exception(s)")
    if faults:
        parts.append(f"{faults} native fault dump(s)")
    if cleared:
        parts.append(f"cleared {cleared} (nothing before that is on file)")
    if newest:
        parts.append(f"newest marker {newest}")
    return ", ".join(parts)


def parse_since(spec: str | None, now: datetime | None = None) -> datetime | None:
    """Turn ``30m`` / ``2h`` / ``7d`` / ``all`` into a cutoff datetime.

    ``all`` (or None/empty) means no filtering. A bare number is read as hours,
    since that is the unit people reach for when they omit one.
    """
    if spec is None:
        return None
    spec = str(spec).strip().lower()
    if not spec or spec in ("all", "everything", "0"):
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhdw]?)", spec)
    if not m:
        raise ValueError(
            f"Unrecognised timeframe {spec!r} — use e.g. 30m, 2h, 7d, or 'all'")
    value = float(m.group(1))
    unit = m.group(2) or "h"
    seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit] * value
    try:
        return (now or datetime.now()) - timedelta(seconds=seconds)
    except (OverflowError, OSError) as exc:
        # The regex accepts any number of digits, so both timedelta() and the
        # subtraction can overflow. Callers handle bad input as ValueError.
        raise ValueError(f"Timeframe {spec!r} is out of range") from exc


def slice_lines(lines, since: datetime | None) -> list[str]:
    """Keep lines at/after ``since``.

    Continuation lines (tracebacks) have no timestamp and **inherit their
    record's decision**, so a kept exception keeps its traceback. Lines before
    the first timestamp are dropped.
    """
    if since is None:
        return list(lines)
    out: list[str] = []
    keep = False
    for line in lines:
        stamp = parse_timestamp(line)
        if stamp is not None:
            keep = stamp >= since
        if keep:
            out.append(line)
    return out


def _read_chain(chain: list[Path]) -> list[str]:
    lines: list[str] = []
    for path in chain:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines.extend(f.read().splitlines())
        except OSError as e:  # a locked/removed rotation file must not abort
            lines.append(f"<could not read {path.name}: {e}>")
    return lines


# --------------------------------------------------------------------------
# Redaction
# --------------------------------------------------------------------------

def _mask(text: str) -> str:
    """Replace a value with a length hint; the length still shows whether a
    title changed.
    """
    return f"<redacted:{len(text)} chars>"


# Each pattern's group 1 is the window title to mask. They are anchored on the
# log message's own wording rather than on "anything in quotes", so an ordinary
# quoted value (a file path, an app name) is left readable.
_TITLE_PATTERNS = (
    # active_window.py / remote_window.py: '... Changed: "app", Title: "the title"'
    re.compile(r'(?<=Title: ")((?:[^"\\]|\\.)*)(?=")'),
    # active_window.py: "in mapping but title did not match (title='...')"
    re.compile(r"(?<=\(title=')((?:[^'\\]|\\.)*)(?=')"),
    # remote_window.py report_window: "... title=<title> os=..."
    re.compile(r"(?<= title=)(.*?)(?= os=)"),
    # remote_window.py remote_changed: "... stored_title=<a>-><b> os=..."
    re.compile(r"(?<=stored_title=)(.*?)(?= os=)"),
)


def redact_text(text: str) -> str:
    """Mask window titles in log text.

    Titles often name documents ("Q3 layoffs.xlsx — Excel"). Application names
    are kept: support needs them.
    """
    for pattern in _TITLE_PATTERNS:
        text = pattern.sub(lambda m: _mask(m.group(1)), text)
    return text


def redact_settings(raw: str) -> str:
    """Mask secret-ish settings values in a settings.yaml dump."""
    for key in _ALWAYS_MASKED_SETTINGS:
        raw = re.sub(
            rf"^(\s*{re.escape(key)}\s*:\s*)(\S.*)$",
            lambda m: m.group(1) + ("<redacted>" if m.group(2).strip() not in ("''", '""') else m.group(2)),
            raw, flags=re.MULTILINE)
    return raw


# --------------------------------------------------------------------------
# Collecting
# --------------------------------------------------------------------------

def _collect_source(label: str, chain: list[Path], since: datetime | None,
                    redact: bool) -> tuple[list[str], str]:
    """Read one source's chain, honouring ITS slicing policy, and redact.

    Shared by :func:`collect_text` and :func:`build_bundle` so per-source rules
    apply to both.
    """
    lines = _read_chain(chain)
    if _SLICED.get(label, True):
        lines = slice_lines(lines, since)
    text = "\n".join(lines)
    return lines, redact_text(text) if redact else text


def collect_text(log_dir: Path | str | None = None, since: datetime | None = None,
                 redact: bool = False) -> dict[str, str]:
    """Return ``{label: sliced log text}`` for every source that has content."""
    out: dict[str, str] = {}
    for label, chain in discover(log_dir).items():
        lines, text = _collect_source(label, chain, since, redact)
        if lines:
            out[label] = text
    return out


def recent_text(log_dir: Path | str | None = None, since: datetime | None = None,
                max_lines: int = 500, redact: bool = False) -> str:
    """One pasteable blob: the tail of every log, newest source content last.

    Built for the clipboard, so it is capped per source — a chat message with
    20k lines in it helps nobody, and the bundle exists for the full picture.
    """
    chunks = []
    for label, text in collect_text(log_dir, since, redact).items():
        lines = text.splitlines()
        clipped = len(lines) > max_lines
        if clipped:
            lines = lines[-max_lines:]
        head = f"===== {label} " + (f"(last {max_lines} lines of {len(text.splitlines())}) " if clipped else "")
        chunks.append(head + "=" * max(0, 78 - len(head)) + "\n" + "\n".join(lines))
    if not chunks:
        return "(no log content in the selected timeframe)"
    return "\n\n".join(chunks)


def os_detail() -> str:
    """A version string that actually identifies the OS.

    ``platform.release()`` returns **"10" on Windows 11** (only the build in
    ``platform.version()``, >= 22000, differs) and the kernel version on Linux.
    """
    system = platform.system()
    try:
        if system == "Windows":
            version = platform.version()               # e.g. "10.0.22631"
            build = int(version.split(".")[2]) if version.count(".") >= 2 else 0
            name = "Windows 11" if build >= 22000 else f"Windows {platform.release()}"
            return f"{name} (build {version})"
        if system == "Darwin":
            mac = platform.mac_ver()[0]
            return f"macOS {mac}" if mac else f"macOS (Darwin {platform.release()})"
        if system == "Linux":
            pretty = ""
            try:
                for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
                    if line.startswith("PRETTY_NAME="):
                        pretty = line.split("=", 1)[1].strip().strip('"')
                        break
            except OSError:
                pass
            return (f"{pretty} (kernel {platform.release()})" if pretty
                    else f"Linux {platform.release()}")
    except Exception:  # noqa: BLE001 — never let a version string break the bundle
        pass
    return f"{system} {platform.release()}".strip()


def session_detail(include_slow: bool = False) -> str | None:
    """Linux desktop + session type, and the window backend they select.

    ``include_slow`` adds the GNOME extension's state (gsettings and gdbus, up
    to five calls with a 3 s timeout each), so only a worker thread asks for it
    (see :func:`environment_text`).

    ``XDG_CURRENT_DESKTOP``/``XDG_SESSION_TYPE`` choose between the KDE D-Bus
    reporter, the GNOME-Wayland extension and plain pywinctl.
    """
    import os
    if platform.system() != "Linux":
        return None
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "(unset)")
    session = os.environ.get("XDG_SESSION_TYPE", "(unset)")
    from polyhost.handler import tiling_wm_reporter
    wm = tiling_wm_reporter.detect()
    if desktop == "KDE":
        backend = "kde_win_reporter (KWin script)"
    elif tiling_wm_reporter.has_backend():
        backend = f"tiling_wm_reporter ({wm} IPC socket)"
    elif session == "wayland":
        backend = "gnome_wayland_reporter (needs the Window Reporter extension"
        backend += (": " + gnome_extension_detail() + ")") if include_slow else ")"
    else:
        backend = "pywinctl (X11)" + (f", {wm}" if wm else "")
    return f"{desktop} / {session} -> {backend}"


def gnome_extension_detail() -> str:
    """The Window Reporter extension's state, for the desktop line: whether its
    files are there, whether GNOME's settings enable it, whether user extensions
    are switched off, and whether its D-Bus object answers. A missing extension
    and user extensions switched off look the same in the logs (one warning),
    and only these two facts tell them apart (2026-11-25)."""
    try:
        from polyhost.services import gnome_extension as ge
        st = ge.status()
    except Exception as exc:  # noqa: BLE001 - a diagnostics line must not fail the bundle
        return f"state unknown: {exc}"
    files = {"missing": "not installed", "current": "installed",
             "other": "another version installed"}[st.files]
    parts = [files]
    if st.files != "missing":
        parts.append({True: "enabled", False: "not enabled", None: "enabled?"}[st.enabled])
    if st.user_off:
        parts.append("user extensions OFF" + (" (locked)" if st.user_off_writable is False
                                              else ""))
    parts.append({True: "active", False: "not active", None: "active?"}[st.active])
    if st.error:
        parts.append(f"gsettings: {st.error}")
    return ", ".join(parts)


def autostart_detail() -> str | None:
    """Which autostart mechanism is registered, if any.

    ⚠️ On Windows this queries the task scheduler (blocking), so only
    :func:`build_bundle` calls it, on a worker thread.
    """
    try:
        from polyhost.services.add_to_startup import get_autostart_status
        return get_autostart_status()
    except Exception:  # noqa: BLE001 — a probe failure is not a bundle failure
        return None


def environment_text(include_slow: bool = False,
                     log_dir: Path | str | None = None) -> str:
    """Environment block, available without Qt or a running daemon.

    ``include_slow`` adds probes that may shell out (autostart, GNOME extension
    state); GUI-thread callers leave it off.
    """
    from polyhost._version import __protocol__, __version__
    from polyhost.services import build_info
    lines = [
        f"PolyHost version : {__version__}",
        f"PolyHost build   : {build_info.describe()}",
        f"Host protocol    : {__protocol__}",
        f"Python           : {platform.python_version()} ({sys.executable})",
        f"OS               : {os_detail()} ({platform.machine()})",
    ]
    # ⚠️ `PyWinCtl` is UNPINNED, and its macOS behaviour (osascript calls per tick,
    # whether `getActiveWindow()` answers) depends on the version.
    # ⚠️ Read from DISTRIBUTION metadata, never by import: pywinctl needs a
    # display and can `sys.exit()` without one.
    try:
        import importlib.metadata
        lines.append("Window backend   : PyWinCtl "
                     + importlib.metadata.version("PyWinCtl"))
    except Exception:  # noqa: BLE001 — diagnostics must never break the bundle
        pass
    session = session_detail(include_slow=include_slow)
    if session:
        lines.append(f"Desktop session  : {session}")
    if include_slow:
        autostart = autostart_detail()
        if autostart:
            lines.append(f"Autostart        : {autostart}")
    # The crash markers are the first thing worth knowing on a "the app
    # vanished" report, and the body is read long before the attachment is
    # opened. Never fatal: diagnostics must not be able to break a bug report.
    try:
        crashes = crash_summary(log_dir)
        if crashes:
            lines.append(f"Crash log        : {crashes}")
    except Exception:  # noqa: BLE001 — diagnostics must never break the bundle
        pass
    lines.append(f"Collected        : {datetime.now().isoformat(timespec='seconds')}")
    try:
        import platformdirs
        lines.append(f"Config dir       : {platformdirs.user_config_dir('PolyHost')}")
    except Exception:  # noqa: BLE001 — diagnostics must never break the bundle
        pass
    return "\n".join(lines)


def _settings_text() -> str | None:
    try:
        import platformdirs
        path = Path(platformdirs.user_config_dir("PolyHost")) / "settings.yaml"
        return redact_settings(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — a missing/unreadable config is not fatal
        return None


def default_bundle_name(now: datetime | None = None) -> str:
    return f"polyhost-logs-{(now or datetime.now()).strftime('%Y%m%d-%H%M%S')}.zip"


def _readme(since: datetime | None, redact: bool, sources: list[SourceResult]) -> str:
    span = (f"since {since.isoformat(sep=' ', timespec='seconds')}"
            if since else "everything on disk (no time filter)")
    body = [
        "PolyHost log bundle",
        "===================",
        "",
        f"Timeframe : {span}",
        f"Redaction : {'window titles masked' if redact else 'NONE — window titles are included'}",
        "",
        "Contents",
        "--------",
        "diagnostics.txt  versions, OS and keyboard/connection state",
        "settings.yaml    host configuration (tokens and the install id masked)",
        "logs/*.txt       the logs below, rotation backups concatenated oldest-first",
        "",
    ]
    for s in sources:
        files = ", ".join(p.name for p in s.files)
        body.append(f"  {s.label:<17} {s.lines:>7} lines   from: {files}")
    body += [
        "",
        "Note: with redaction off these logs contain the titles of the windows that",
        "were focused during the timeframe, which can name documents. Check the",
        "contents before posting the bundle somewhere public.",
    ]
    return "\n".join(body) + "\n"


def build_bundle(dest: Path | str, log_dir: Path | str | None = None,
                 since: datetime | None = None, redact: bool = False,
                 diagnostics: str | None = None) -> BundleResult:
    """Write a support bundle to ``dest`` and describe what went into it.

    ``diagnostics`` is the caller's status block (tray: About text, ``polyctl``:
    daemon status); the environment block is always appended.
    """
    dest = Path(dest)
    chains = discover(log_dir)
    if not chains:
        searched = Path(log_dir) if log_dir else default_log_dir()
        raise LogBundleError(f"No PolyHost log files found in {searched}")

    results: list[SourceResult] = []
    payloads: dict[str, str] = {}
    for label, chain in chains.items():
        lines, text = _collect_source(label, chain, since, redact)
        res = SourceResult(label=label, files=list(chain), lines=len(lines),
                           bytes=len(text.encode("utf-8")))
        results.append(res)
        if lines:
            payloads[label] = text

    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", _readme(since, redact, results))
        # log_dir, so diagnostics.txt describes the crash log this zip
        # actually ships — not whatever default_log_dir() happens to find.
        diag = environment_text(include_slow=True, log_dir=log_dir)
        if diagnostics:
            diag = f"{diagnostics.rstrip()}\n\n{diag}"
        zf.writestr("diagnostics.txt", diag + "\n")
        settings = _settings_text()
        if settings:
            zf.writestr("settings.yaml", settings)
        for label, text in payloads.items():
            zf.writestr(f"logs/{label}.txt", text + "\n")

    return BundleResult(path=dest, sources=results, redacted=redact, since=since)
