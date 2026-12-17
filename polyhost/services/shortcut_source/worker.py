"""The shortcut harvest, run in a helper process: UIA (Windows), AT-SPI (Linux).

`python -m polyhost.services.shortcut_source.worker` reads one JSON request per
line on stdin and answers one JSON line on stdout:

    request   {"id": 3, "app": "chrome", "pid": 1234, "hwnd": 198342}
    answer    {"id": 3, "shortcuts": [{...Shortcut fields...}], "elements": 81234,
               "seconds": 63.2, "why": null, "retry": false, "hwnd": 198342,
               "root_pid": 1234, "root_class": "Chrome_WidgetWin_1",
               "backend": "uia"}

`hwnd`, `root_pid` and `root_class` are Windows-only; on Linux they are null.

It exits when stdin closes, so a dead parent never leaves it behind.

Its stderr is forwarded into the host's log line by line, so a traceback or a
`faulthandler` dump from here is in the next log bundle; it writes nothing else
there.

Why a process and not the harvest thread it used to run on: see
`shortcut_source.out_of_process`.
"""

from __future__ import annotations

import dataclasses
import faulthandler
import json
import sys
import time
import traceback


def _backend() -> str:
    """The backend this helper runs: `shortcut_source.backend_name()`."""
    from polyhost.services import shortcut_source
    return shortcut_source.backend_name()


def _walk(name: str, request: dict, reason: dict) -> list:
    app = str(request.get("app") or "")
    if name == "uia":
        from polyhost.services.shortcut_source import uia
        return uia.shortcuts_for_app(app, reason=reason, pid=request.get("pid"),
                                     hwnd=request.get("hwnd"))
    from polyhost.services.shortcut_source import atspi
    # ⚠️ Checked here, in the helper, before every read: it calls
    # `Atspi.init()`, which the host must not (see `host_side_reason`). A bus
    # that is down is a fact about this session, not a failed read, so it is
    # not marked retry.
    why = atspi.unavailable_reason()
    if why:
        reason["why"] = why
        return []
    return atspi.shortcuts_for_app(app, reason=reason, pid=request.get("pid"))


def answer(request: dict) -> dict:
    """Run one harvest and describe it. Never raises."""
    name = _backend()
    reason: dict = {}
    started = time.monotonic()
    try:
        found = _walk(name, request, reason)
    except Exception as exc:  # the backend's own guard should catch this
        found = []
        reason["why"] = f"the {name} harvest raised: {type(exc).__name__}: {exc}"
        reason["retry"] = True
        traceback.print_exc(file=sys.stderr)
    return {
        "id": request.get("id"),
        "shortcuts": [dataclasses.asdict(sc) for sc in found],
        "elements": reason.get("elements"),
        "seconds": round(time.monotonic() - started, 3),
        "why": reason.get("why"),
        "retry": bool(reason.get("retry")),
        "hwnd": request.get("hwnd"),
        "root_pid": reason.get("root_pid"),
        "root_class": reason.get("root_class"),
        "backend": name,
    }


def main(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    try:
        # A native fault in UIA/COM or libatspi then leaves a stack in the host's log
        # (stderr is forwarded) instead of a helper that silently vanished.
        faulthandler.enable(file=sys.stderr)
    except Exception:
        # No usable stderr (no handle to write to): harvest without the dumps
        # rather than not at all.
        pass
    try:
        for line in iter(stdin.readline, b""):
            try:
                request = json.loads(line)
            except ValueError:
                print(f"unreadable request ignored: {line[:80]!r}", file=sys.stderr)
                continue
            if not isinstance(request, dict):
                continue
            stdout.write(json.dumps(answer(request)).encode("utf-8") + b"\n")
            stdout.flush()
    finally:
        if _backend() == "uia":
            from polyhost.services.shortcut_source import uia
            uia.release_thread()
    return 0


if __name__ == "__main__":
    sys.exit(main())
