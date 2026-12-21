"""Spot problems in the keyboard's console and the host's own log, and say so.

A failure that only reaches a log file is never reported. Such lines become a ``problem_detected`` event; the tray raises one dialog per
session offering *Report a Problem*. Nothing is sent by itself.

Two sources, each behind its own setting:

* **The keyboard console.** Firmware lines have no severity and "fail" also
  appears in healthy output (``transport_fail=0 giveup=0``), so matching uses
  the CURATED :data:`CONSOLE_PATTERNS`, each with a severity and a readable
  sentence. A new firmware message needs an entry here.
* **The host's own logging.** :class:`HostLogProblemHandler`, a root-logger
  handler for WARNING and ERROR records.

``problem_scan_level``: ``"errors"`` (default) or ``"errors_and_warnings"``.
A problem is NEW once per process and source key; repeats raise its count,
re-sent as an UPDATE at most once per :data:`UPDATE_INTERVAL_S`, so the shown
count can lag by one interval.

Qt-free: the console scanner runs on the HID worker thread, the handler on
whatever thread logged.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from polyhost.services.console_lines import LineAssembler

LEVEL_ERRORS = "errors"
LEVEL_ERRORS_AND_WARNINGS = "errors_and_warnings"
LEVELS = (LEVEL_ERRORS, LEVEL_ERRORS_AND_WARNINGS)

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"

SOURCE_KEYBOARD = "keyboard"
SOURCE_HOST = "host"

MAX_LINE = 300   # a payload carries one line, not a traceback
UPDATE_INTERVAL_S = 10.0   # min gap between two count updates of one problem


def severity_wanted(severity: str, level: str) -> bool:
    """Does ``level`` (a ``problem_scan_level`` value) include ``severity``?"""
    if severity == SEVERITY_ERROR:
        return True
    return severity == SEVERITY_WARNING and level == LEVEL_ERRORS_AND_WARNINGS


@dataclass(frozen=True)
class ConsolePattern:
    """One known-bad console line.

    ``escalate_after`` > 0 turns a WARNING into an ERROR after that many matches
    within ``escalate_window_s`` seconds (``escalated_summary`` as its sentence):
    one is a glitch, a burst is a fault.

    A named ``instance`` regex group counts each distinct value ONCE, for
    firmware lines printed several times for one event."""
    id: str
    regex: re.Pattern
    severity: str
    summary: str
    escalate_after: int = 0
    escalate_window_s: float = 0.0
    escalated_summary: str = ""


def _p(pid, regex, severity, summary, escalate_after=0, escalate_window_s=0.0,
       escalated_summary=""):
    return ConsolePattern(pid, re.compile(regex), severity, summary,
                          escalate_after, escalate_window_s, escalated_summary)


# ⚠️ Match the firmware's own wording, and keep each pattern narrow: a broad one
# fires on healthy boards and teaches people to dismiss the dialog. Crash
# records (`crash: side=…`) are NOT here; services/crash_report.py owns them.
CONSOLE_PATTERNS: tuple[ConsolePattern, ...] = (
    # The status OLED. One failed write costs one frame, so one is a warning and a burst an error. `oled_render …
    # failed` is stock QMK's line; with keyboards/polykybd/lib/display/oled_i2c.c
    # the write is retried first, so it means the retry failed too, plus its own
    # `oled_i2c:` lines (base/oled_i2c_diag.c).
    _p("oled_i2c", r"oled_render(90)? (offset command|data) failed", SEVERITY_WARNING,
       "The status display missed one update (I2C write failed).",
       escalate_after=3, escalate_window_s=60.0,
       escalated_summary="The status display keeps rejecting updates (repeated I2C write failures)."),
    _p("oled_i2c_retried", r"oled_i2c: \w+ write failed #\d+ .* - retry ok", SEVERITY_WARNING,
       "The status display rejected an update; the keyboard's retry landed.",
       escalate_after=10, escalate_window_s=60.0,
       escalated_summary="The status display keeps rejecting updates (the keyboard's retries land)."),
    _p("oled_i2c_stuck", r"oled_i2c: status display not responding", SEVERITY_ERROR,
       "The status display stopped responding (I2C writes fail even after a retry)."),
    # Not the `slave status (begin-pending)` snapshot: hid_fw_up.c prints it
    # every ~4 s while the slave is still erasing staging flash at the start of
    # a firmware update. A status read can miss mid-erase, the BEGIN poll goes
    # on, and the update completes (field report 2026-10-05).
    _p("slave_unresponsive", r"^(?!.*slave status \(begin-pending\)).*RPC FAILED .* slave unresponsive",
       SEVERITY_ERROR,
       "The second keyboard half stopped answering over the split link."),
    _p("slave_refused", r"slave REFUSED \(ack=", SEVERITY_ERROR,
       "The second keyboard half rejected data sent to it."),
    _p("slave_status_probe", r"the status probe failed too", SEVERITY_ERROR,
       "The second keyboard half did not answer a status check."),
    _p("fw_staging_write", r"master staging write FAILED", SEVERITY_ERROR,
       "Writing a firmware update to the keyboard's flash failed."),
    _p("fw_staging_offset", r"fw_staging_write_chunk: offset mismatch", SEVERITY_ERROR,
       "A firmware update arrived out of order."),
    _p("fw_apply_refused", r"FWAPPLY refused|APPLY: refusing to overwrite firmware",
       SEVERITY_ERROR, "The keyboard refused to install a staged firmware update."),
    _p("core1_relaunch", r"core1 relaunch timed out", SEVERITY_ERROR,
       "The keyboard's second processor core did not restart; keycap images "
       "may stop updating until the keyboard is unplugged."),
    # multicore_exec.c's stall recovery: core1 owed a decoded keycap image for
    # 500 ms and was reset; one image was lost. Printed up to three times;
    # "recovery <n> since boot at <uptime> ms" makes them count once.
    _p("core1_stall_failed",
       r"WARNING core1 stalled: .*core1 relaunch FAILED.*\(recovery (?P<instance>\d+ since boot at \d+) ms",
       SEVERITY_ERROR,
       "The keyboard's second processor core stopped and did not restart; keycap "
       "images may stop updating until the keyboard is unplugged."),
    _p("core1_stall",
       r"WARNING core1 stalled: .*core1 relaunched \(recovery (?P<instance>\d+ since boot at \d+) ms",
       SEVERITY_ERROR,
       "The keyboard's second processor core stopped and was restarted; one keycap "
       "image may look wrong until the next app switch."),
    _p("split_link_giveup", r"Split link: .*giveup=[1-9]", SEVERITY_WARNING,
       "Messages between the keyboard halves were lost after retries."),
    _p("eden_core1_timeout", r"Eden idle: core1 job for key \d+ timed out", SEVERITY_WARNING,
       "The idle animation fell back to the main processor core."),
    _p("tutorial_sync", r"Tutorial sync to slave failed", SEVERITY_WARNING,
       "The first-run tutorial could not reach the second keyboard half."),
    _p("overlay_side", r"Could not locate side for keycode", SEVERITY_WARNING,
       "A keycap image was sent for a key the keyboard could not place."),
)


@dataclass
class Problem:
    """One distinct problem, as reported in the event payload."""
    source: str          # SOURCE_KEYBOARD or SOURCE_HOST
    key: str             # dedupe key: pattern id, or logger + message template
    severity: str
    summary: str
    line: str
    count: int = 1
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"source": self.source, "key": self.key, "severity": self.severity,
                "summary": self.summary, "line": self.line, "count": self.count,
                **self.extra}

    @classmethod
    def from_dict(cls, d: dict) -> "Problem":
        known = {"source", "key", "severity", "summary", "line", "count"}
        return cls(source=str(d.get("source", "")), key=str(d.get("key", "")),
                   severity=str(d.get("severity", SEVERITY_ERROR)),
                   summary=str(d.get("summary", "")), line=str(d.get("line", "")),
                   count=int(d.get("count", 1) or 1),
                   extra={k: v for k, v in d.items() if k not in known})


def _clip(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= MAX_LINE else text[:MAX_LINE - 1] + "…"


# The firmware's own explicit markers, for a console line no curated pattern knows.
# Whole words only: healthy lines such as `transport_fail=0 giveup=0` contain the
# substrings, and a viewer that paints them teaches people to ignore the colour.
_CONSOLE_MARKER_RE = re.compile(r"\b(?:WARNING|REJECTED|ERROR)\b|\b(?:Warning|Error):")


def classify_console_line(line: str) -> str | None:
    """Severity to SHOW a keyboard console line with, or None for a normal line.

    For the log viewer's highlighting, not for the scan: a curated pattern gives
    its own severity (its base one; escalation needs a history a single line does
    not have), so the viewer and the problem dialog agree. A line no pattern knows
    is a warning only when the firmware marked it so itself."""
    for pat in CONSOLE_PATTERNS:
        if pat.regex.search(line):
            return pat.severity
    if _CONSOLE_MARKER_RE.search(line):
        return SEVERITY_WARNING
    return None


class ConsoleProblemScanner:
    """Reassemble console fragments and match whole lines against the patterns.

    ``feed`` returns the problems to publish: those seen for the FIRST time, and
    known ones whose count rose since their last publish, once that publish is
    at least ``update_interval`` seconds old, whether or not this chunk matched. Serialize them before the next ``feed``,
    which may raise the count again."""

    def __init__(self, patterns=CONSOLE_PATTERNS, update_interval=UPDATE_INTERVAL_S,
                 clock=time.monotonic):
        self._patterns = tuple(patterns)
        self._lines = LineAssembler()
        self._seen: dict[str, Problem] = {}
        self._update_interval = update_interval
        self._clock = clock
        self._sent: dict[str, tuple[int, float]] = {}   # id -> (count, when) last published
        self._totals: dict[str, int] = {}                # id -> matches, at any level
        self._hits: dict[str, deque] = {}                # id -> match times, escalating patterns only
        self._instances: dict[str, set] = {}             # id -> instance values counted

    def feed(self, chunk: str, level: str = LEVEL_ERRORS) -> list[Problem]:
        out: dict[str, Problem] = {}
        now = self._clock()
        for line in self._lines.feed(chunk):
            for pat in self._patterns:
                m = pat.regex.search(line)
                if not m:
                    continue
                instance = m.groupdict().get("instance")
                if instance is not None:
                    seen = self._instances.setdefault(pat.id, set())
                    if instance in seen:
                        break   # a repeat of an event already counted
                    seen.add(instance)
                self._totals[pat.id] = self._totals.get(pat.id, 0) + 1
                severity, summary = self._severity_for(pat, now)
                prior = self._seen.get(pat.id)
                if prior is not None:
                    prior.count += 1
                    if severity == SEVERITY_ERROR and prior.severity != SEVERITY_ERROR:
                        # Escalated: publish at once, whatever the interval says.
                        prior.severity, prior.summary = severity, summary
                        prior.line = _clip(line)
                        out[pat.id] = prior
                elif severity_wanted(severity, level):
                    # Counted from the first match, including the warnings the
                    # current level did not publish.
                    prob = Problem(SOURCE_KEYBOARD, pat.id, severity, summary,
                                   _clip(line), count=self._totals[pat.id])
                    self._seen[pat.id] = prob
                    out[pat.id] = prob
                break   # one line, one problem
        # A raised count goes out once the interval has passed, on ANY feed: a
        # count that rose inside the interval must not wait for another match,
        # which a repeat copy (skipped above) or a healthy line never brings.
        # Counted at any level, re-sent only at the CURRENT one: a warning first
        # seen under errors_and_warnings goes quiet once the level is narrowed.
        for pid, prior in self._seen.items():
            sent_count, sent_at = self._sent.get(pid, (0, now))
            if (pid not in out and prior.count != sent_count
                    and severity_wanted(prior.severity, level)
                    and now - sent_at >= self._update_interval):
                out[pid] = prior
        for pid, prob in out.items():
            self._sent[pid] = (prob.count, now)
        return list(out.values())

    def problems(self) -> list[Problem]:
        return list(self._seen.values())

    def _severity_for(self, pat: ConsolePattern, now: float) -> tuple[str, str]:
        """Record a match of ``pat`` at ``now``; (severity, summary) it counts as."""
        if pat.escalate_after <= 0:
            return pat.severity, pat.summary
        hits = self._hits.setdefault(pat.id, deque())
        hits.append(now)
        while hits and now - hits[0] > pat.escalate_window_s:
            hits.popleft()
        if len(hits) >= pat.escalate_after:
            return SEVERITY_ERROR, pat.escalated_summary or pat.summary
        return pat.severity, pat.summary


class HostLogProblemHandler(logging.Handler):
    """Pass the host's own WARNING/ERROR records to ``on_problem``, once each.

    ``level_cb`` (``problem_scan_level``) and ``enabled_cb``
    (``problem_scan_host_logs``) are read per record, so settings apply without
    reinstalling. Grouped by logger and UNFORMATTED message; repeats re-send the
    raised count at most once per ``update_interval`` seconds.

    ⚠️ A failing event observer logs at ERROR, which would come back here; a
    per-thread guard drops records logged during the callback.
    """

    # Loggers whose records are not problems in themselves: the console chunks
    # are relayed text (the console scanner owns them).
    IGNORED_LOGGERS = frozenset({"PolyKybdConsole"})

    def __init__(self, on_problem, level_cb=lambda: LEVEL_ERRORS,
                 enabled_cb=lambda: True, origin="",
                 update_interval=UPDATE_INTERVAL_S, clock=time.monotonic):
        super().__init__(level=logging.WARNING)
        self._update_interval = update_interval
        self._clock = clock
        self._sent_at: dict[str, float] = {}
        self._on_problem = on_problem
        self._level_cb = level_cb
        self._enabled_cb = enabled_cb
        self._origin = origin
        self._seen: dict[str, Problem] = {}
        self._seen_lock = threading.Lock()
        self._busy = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._busy, "on", False) or record.name in self.IGNORED_LOGGERS:
            return
        self._busy.on = True
        try:
            if not self._enabled_cb():
                return
            severity = SEVERITY_ERROR if record.levelno >= logging.ERROR else SEVERITY_WARNING
            if not severity_wanted(severity, self._level_cb()):
                return
            key = f"{record.name}:{record.msg}"
            now = self._clock()
            with self._seen_lock:
                prior = self._seen.get(key)
                if prior is not None:
                    prior.count += 1
                    if now - self._sent_at.get(key, now) < self._update_interval:
                        return
                    payload = prior
                else:
                    try:
                        text = record.getMessage()
                    except Exception:  # noqa: BLE001 — a bad format arg is not our problem to raise
                        text = str(record.msg)
                    payload = Problem(
                        SOURCE_HOST, key, severity,
                        f"The {self._origin or 'host'} app logged "
                        f"{'an error' if severity == SEVERITY_ERROR else 'a warning'}.",
                        _clip(text.splitlines()[0] if text else ""),
                        extra={"logger": record.name})
                    self._seen[key] = payload
                self._sent_at[key] = now
            self._on_problem(payload)
        except Exception:  # noqa: BLE001 — logging must never raise into the caller
            pass
        finally:
            self._busy.on = False


def describe_problems(problems) -> str:
    """One entry per problem: where, severity, the sentence, and the raw line."""
    lines = []
    for p in problems:
        where = "Keyboard" if p.source == SOURCE_KEYBOARD else "Host"
        times = f" (seen {p.count}×)" if p.count > 1 else ""
        lines.append(f"- [{where}, {p.severity}] {p.summary}{times}")
        if p.line:
            lines.append(f"    {p.line}")
    return "\n".join(lines)


def compose_report_text(problems) -> tuple[str, str]:
    """(description, title) for the Report-a-Problem dialog."""
    problems = list(problems)
    description = "\n".join([
        "PolyKybd Host noticed the following while running:", "",
        describe_problems(problems), "",
        "What were you doing when this happened?", ""])
    first = problems[0].summary if problems else "Problem detected"
    title = first if len(problems) == 1 else f"{first} (+{len(problems) - 1} more)"
    return description, title
