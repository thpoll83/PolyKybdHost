"""The log of keyboard changes an AI assistant made, for undo (docs/mcp-server-plan.md).

The MCP server writes keys, combos, tap dances and macros only through the host's
`assistant.*` control methods, and the host records each change here before it
returns: what was there before and what was written. `undo` restores the newest
group of changes, also in a later chat, because the log is a file in the config
folder. Qt-free and device-free; PolyCore does the device writes.

A group that exactly reverses the newest group (the same targets, each put back
to the value it had before that group) removes that group instead of being
added: a manual restore leaves nothing behind for `undo` to re-apply. Only the
user forgets entries (`forget`): the tray dialog and polyctl, never the MCP server.

An entry: {"seq", "group", "time", "kind", "target", "before", "after"}.
- kind "key": target {"layer", "row", "col"}, before/after a keycode.
- kind "combo" / "tap_dance": target {"slot"}, before/after the five words of the record.
- kind "macro": target {"id"}, before/after {"steps", "label", "style", "icon"}.
  A macro's steps are its typed text, so `public()` never returns them.
"""
from __future__ import annotations

import json
import os
import threading
import time

LOG_FILE = "assistant_changes.json"
# The newest 100 changes are kept (maintainer's choice, 2026-12-01); older ones drop off.
MAX_ENTRIES = 100
KINDS = ("key", "combo", "tap_dance", "macro")

_LOCK = threading.Lock()


def log_path() -> str:
    from polyhost.settings import settings_path
    return os.path.join(os.path.dirname(settings_path()), LOG_FILE)


def load(path: str | None = None) -> list:
    """The entries, oldest first. A missing or broken file is an empty log."""
    try:
        with open(path or log_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    return [e for e in entries if isinstance(e, dict) and e.get("kind") in KINDS]


def _trim(entries: list) -> list:
    """Drop whole oldest groups until at most MAX_ENTRIES remain, so undo always
    reverts a complete call. The newest group is kept even when it alone is larger."""
    while len(entries) > MAX_ENTRIES:
        oldest = entries[0].get("group")
        rest = [e for e in entries if e.get("group") != oldest]
        if not rest:
            break
        entries = rest
    return entries


def _save(entries: list, path: str | None = None):
    path = path or log_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    # Owner-only: a macro entry holds the text the macro typed.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"entries": _trim(entries)}, f, ensure_ascii=False)
    os.replace(tmp, path)


def _target_key(change: dict) -> str:
    return json.dumps([change.get("kind"), change.get("target")], sort_keys=True)


def _reverses(changes: list, group: list) -> bool:
    """True when `changes` touch exactly the targets of `group` and put each one
    back to the value it had before `group`."""
    if not changes or not group:
        return False
    before = {_target_key(e): e.get("before") for e in group}
    after = {}
    for c in changes:
        after[_target_key(c)] = c.get("after")
    return set(after) == set(before) and all(after[k] == before[k] for k in after)


def record(changes: list, path: str | None = None) -> int:
    """Append `changes` (dicts with kind, target, before, after) as one group.
    Returns the group number, or 0 when the changes reversed the newest group
    and removed it instead."""
    with _LOCK:
        entries = load(path)
        if entries:
            newest = entries[-1].get("group")
            group_entries = [e for e in entries if e.get("group") == newest]
            if _reverses(changes, group_entries):
                _save([e for e in entries if e.get("group") != newest], path)
                return 0
        seq = max((int(e.get("seq", 0)) for e in entries), default=0)
        group = max((int(e.get("group", 0)) for e in entries), default=0) + 1
        now = time.time()
        for c in changes:
            seq += 1
            entries.append({"seq": seq, "group": group, "time": round(now),
                            "kind": c["kind"], "target": c["target"],
                            "before": c["before"], "after": c["after"]})
        _save(entries, path)
        return group


def newest_group(path: str | None = None) -> list:
    """The entries of the newest group, newest first (the order to undo them in)."""
    entries = load(path)
    if not entries:
        return []
    group = entries[-1].get("group")
    return [e for e in reversed(entries) if e.get("group") == group]


def drop_entries(seqs, path: str | None = None):
    """Remove single entries, for an undo that stopped part-way through a group."""
    seqs = set(seqs)
    with _LOCK:
        _save([e for e in load(path) if e.get("seq") not in seqs], path)


def drop_group(group, path: str | None = None):
    with _LOCK:
        _save([e for e in load(path) if e.get("group") != group], path)


def forget(group=None, path: str | None = None) -> int:
    """For the user only: remove one group from the log, or every entry when
    `group` is None. Nothing on the keyboard changes. Returns the number of
    entries removed."""
    with _LOCK:
        entries = load(path)
        keep = [] if group is None else [e for e in entries if e.get("group") != group]
        if len(keep) != len(entries):
            _save(keep, path)
        return len(entries) - len(keep)


def public(entry: dict) -> dict:
    """An entry as a tool may return it: a macro's steps (its text) left out."""
    out = {k: entry.get(k) for k in ("seq", "group", "time", "kind", "target")}
    if entry.get("kind") == "macro":
        for side in ("before", "after"):
            value = entry.get(side) or {}
            out[side] = {"label": value.get("label", ""),
                         "empty": not value.get("steps")}
    else:
        out["before"], out["after"] = entry.get("before"), entry.get("after")
    return out
