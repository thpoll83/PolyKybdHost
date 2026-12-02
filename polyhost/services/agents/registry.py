"""The agent registry: every agent session the adapters report, with a stable key.

Qt-free and thread-safe: hooks report through the control socket (server threads),
the title scanner from its own thread, the HID worker reads pages.

An agent keeps its key (slot) while it runs, so the user can learn positions.
Slot N is key N % page_size on page N // page_size. The gaps close only when nothing
is being watched: at a restore, after the user removes agents, and when one agent
is left (_close_gaps, _first_key_if_alone). A new agent takes the lowest free slot.
"""
from __future__ import annotations

import copy
import logging
import threading
import time
from dataclasses import dataclass, field

from polyhost.services.agents.model import ENDED, AgentState, card_words, no_brackets, vendor

log = logging.getLogger(__name__)

# ⚠️ Prototype values, not decided yet (docs/agent-registry-plan.md, open questions).
# A WORKING agent with no event for this long is shown as STALE.
STALE_AFTER_S = 30 * 60
# An IDLE or STALE agent with no event for this long is removed and frees its key.
FORGET_AFTER_S = 4 * 60 * 60
# A PreToolUse without a PostToolUse for this long reads as a permission prompt,
# for vendors whose hooks have no event for one (Vendor.infer_waiting).
PENDING_TOOL_WAIT_S = 5.0

PAGE_SIZE = 10


@dataclass
class Agent:
    vendor: str
    session_id: str
    state: AgentState = AgentState.IDLE
    since: float = 0.0
    last_event: float = 0.0
    slot: int = 0
    headline: str = ""
    label: str = ""
    cwd: str = ""
    surface: str = ""
    machine: str = "local"
    pid: int = 0
    window: str = ""            # an opaque window id the raiser understands
    url: str = ""               # a cloud session's page (cloud_relay.is_session_url)
    source: str = "hook"        # "hook" or "title"
    pending_tool_since: float = 0.0
    waiting_inferred: bool = False
    extra: dict = field(default_factory=dict)
    # 1, 2, ... when other agents would show the same headline (set by agents()),
    # 0 when this one is unique.
    dup_number: int = 0
    # The registry has seen `pid` alive. Only then does its exit remove the entry:
    # a pid that was never alive (a hook's short-lived shell) proves nothing.
    pid_seen_alive: bool = False
    # The session ended with a reason that also comes when an app restarts the
    # agent's process ("other"): the key is kept, without a process, until the
    # agent reports again.
    detached: bool = False

    @property
    def key(self) -> tuple:
        return (self.vendor, self.session_id)

    @property
    def anonymous(self) -> bool:
        """A cloud agent that sent no title and no folder (POLYKYBD_CLOUD_ANONYMOUS)
        and has no label of the user's: shown as "Agent 1", "Agent 2"."""
        return self.machine == "cloud" and not (self.label or self.headline or self.cwd)

    @property
    def base_headline(self) -> str:
        """The user's label, the session title, the directory, or the vendor."""
        if self.label:
            return self.label
        if self.headline:
            return self.headline
        return self._unnamed_headline()

    def _unnamed_headline(self) -> str:
        """base_headline without a label or title: the directory, or the vendor."""
        if self.anonymous:
            return "Agent"
        if self.cwd:
            # Either separator: a forwarder on another OS can report the path.
            path = self.cwd.replace("\\", "/").rstrip("/")
            return path.rsplit("/", 1)[-1] or self.cwd
        return vendor(self.vendor).name

    @property
    def display_headline(self) -> str:
        """What the keycap shows: base_headline, numbered when other agents would
        show the same text (two sessions in one folder: "agent 1", "agent 2")."""
        base = self.base_headline
        return f"{base} {self.dup_number}" if self.dup_number else base

    @property
    def card_base(self) -> str:
        """base_headline as the card shows it: without brackets
        (model.no_brackets), and a session title cut to its subject words
        (model.card_words). A label of the user's keeps its words."""
        # A title of brackets only ("[]") shows what an agent without a title
        # shows, and the vendor when the folder is brackets only too.
        unnamed = (no_brackets(self._unnamed_headline())
                   or no_brackets(vendor(self.vendor).name) or "Agent")
        if self.label or not self.headline:
            return no_brackets(self.base_headline) or unnamed
        return card_words(no_brackets(self.headline)) or unnamed

    @property
    def card_text(self) -> str:
        """What the number key's card shows: card_base, numbered like
        display_headline."""
        base = self.card_base
        return f"{base} {self.dup_number}" if self.dup_number else base

    def to_dict(self) -> dict:
        return {
            "vendor": self.vendor, "session_id": self.session_id,
            "state": self.state.name.lower(), "since": self.since,
            "last_event": self.last_event, "slot": self.slot,
            "page": self.slot // PAGE_SIZE, "key": self.slot % PAGE_SIZE,
            "headline": self.display_headline, "label": self.label, "cwd": self.cwd,
            "surface": self.surface, "machine": self.machine, "pid": self.pid,
            "source": self.source, "waiting_inferred": self.waiting_inferred,
            "url": self.url,
        }


class AgentRegistry:
    def __init__(self, clock=time.monotonic, page_size: int = PAGE_SIZE, is_alive=None,
                 limits=None):
        """`is_alive(pid)`: when given, tick() removes a hook-reported agent whose
        process has exited (closed terminal, no SessionEnd), once it has seen that
        process alive. `limits()`: when given, (stale after s, forget after s), read
        on every tick, so a settings change applies at once; 0 turns either off."""
        self._clock = clock
        self._limits = limits
        self._is_alive = is_alive
        self.page_size = page_size
        self._lock = threading.RLock()
        self._agents: dict[tuple, Agent] = {}
        self._hook_vendors: set[str] = set()   # vendors that reported through a hook
        self.version = 0                       # incremented on every visible change
        self.edits = 0                         # incremented on every report, for the store

    # ---- writers ---------------------------------------------------------------

    def report(self, vendor_id: str, session_id: str, state=None, *, event: str = "",
               headline: str | None = None, cwd: str | None = None,
               surface: str | None = None, machine: str | None = None,
               pid: int | None = None, window: str | None = None,
               url: str | None = None, source: str = "hook") -> dict | None:
        """Create or update one agent. `state` is an AgentState, a state word,
        ENDED (removes the entry) or None (fields only). `event` is the
        normalised hook event, used for the pending-tool inference. Returns the
        agent as a dict, or None when it was removed or refused."""
        vendor_id = (vendor_id or "").strip().lower()
        session_id = str(session_id or "").strip()
        if not vendor_id or not session_id:
            return None
        # Validated before anything changes: a bad state or pid raises and leaves the
        # registry as it was (no entry, no slot).
        if state is not None and state != ENDED:
            state = AgentState.parse(state)
        pid = int(pid) if pid else None
        now = self._clock()
        with self._lock:
            self.edits += 1
            key = (vendor_id, session_id)
            if state == ENDED:
                gone = self._agents.pop(key, None)
                if gone is not None:
                    self.version += 1
                    _log_removed(gone, f"session ended ({event or 'end'})")
                    self._first_key_if_alone()
                return None
            if source == "hook":
                self._hook_vendors.add(vendor_id)
                self._drop_title_entries(vendor_id)
            elif vendor_id in self._hook_vendors:
                # Hooks report this vendor already; a title entry would show the
                # same session twice.
                return None
            agent = self._agents.get(key)
            if agent is None:
                agent = Agent(vendor_id, session_id, since=now, last_event=now,
                              slot=self._free_slot(), source=source)
                self._agents[key] = agent
                self.version += 1
                log.info("Agents: added %s %s (%s, %s, pid %s)", vendor_id, session_id,
                         source, machine or "local", pid or "-")
            agent.last_event = now
            before = (agent.state, agent.headline, agent.label)
            if state is not None:
                new_state = AgentState.parse(state)
                if new_state == AgentState.DONE and agent.state == AgentState.IDLE \
                        and (event == "idle_prompt" or source == "title"):
                    # Already seen. Claude Code's idle reminder and a title that
                    # still reads "finished" are repeats, not a new finished turn.
                    new_state = AgentState.IDLE
                if new_state != agent.state:
                    agent.state = new_state
                    agent.since = now
                agent.waiting_inferred = False
            if event == "pretool" and vendor(vendor_id).infer_waiting:
                agent.pending_tool_since = now
            elif event in ("posttool", "stop", "prompt"):
                agent.pending_tool_since = 0.0
            for name, value in (("headline", headline), ("cwd", cwd), ("surface", surface),
                                ("machine", machine), ("window", window), ("url", url)):
                if value:
                    setattr(agent, name, str(value))
            agent.detached = event.startswith("detach")
            if agent.detached:
                # The agent's process ended but the session may resume in a new one
                # (an editor or the desktop app restarting it). Keep the key, drop
                # the pid so the process check does not remove it.
                _log_removed(agent, f"process ended, key kept ({event})", verb="detached")
                agent.pid, agent.pid_seen_alive, pid = 0, False, None
                agent.pending_tool_since = 0.0
                if agent.state in (AgentState.WORKING, AgentState.WAITING):
                    agent.state = AgentState.IDLE
                    agent.since = now
            if pid and int(pid) != agent.pid:
                if agent.pid:
                    log.info("Agents: %s %s now reports pid %s (was %s)", vendor_id,
                             session_id, pid, agent.pid)
                agent.pid = int(pid)
                agent.pid_seen_alive = False
            if (agent.state, agent.headline, agent.label) != before:
                self.version += 1
            return agent.to_dict()

    def label(self, vendor_id: str, session_id: str, text: str) -> bool:
        with self._lock:
            agent = self._agents.get((vendor_id, session_id))
            if agent is None:
                return False
            agent.label = (text or "").strip()
            self.version += 1
            return True

    def forget_inactive(self) -> list:
        """Remove every agent that is idle, done or stale, checked and removed
        under one lock, so a report that makes one busy in between keeps it.
        Returns the removed agents."""
        with self._lock:
            gone = [a for a in self._agents.values()
                    if a.state in (AgentState.IDLE, AgentState.DONE, AgentState.STALE)]
            for agent in gone:
                del self._agents[(agent.vendor, agent.session_id)]
                _log_removed(agent, "removed by the user (inactive)")
            if gone:
                self.version += 1
                self._close_gaps()
            return gone

    def forget(self, vendor_id: str, session_id: str) -> bool:
        with self._lock:
            gone = self._agents.pop((vendor_id, session_id), None)
            if gone is None:
                return False
            self.version += 1
            _log_removed(gone, "removed by the user")
            self._close_gaps()
            return True

    def forget_detached(self, vendor_id: str, session_id: str) -> bool:
        """Remove a detached agent (its process ended, no report since). The key
        press that found no window for it calls this. Returns whether it was
        removed."""
        with self._lock:
            agent = self._agents.get((vendor_id, session_id))
            if agent is None or not agent.detached:
                return False
            del self._agents[(vendor_id, session_id)]
            self.version += 1
            _log_removed(agent, "its process ended and no window was found for it")
            self._first_key_if_alone()
            return True

    def mark_seen(self, vendor_id: str, session_id: str) -> None:
        """The user looked at the agent: DONE and WAITING become IDLE, so its key
        stops ringing. A session that still waits rings again with its next
        report; one that never reports again (a cloud session that ended while
        it waited) no longer rings until the relay forgets it."""
        with self._lock:
            agent = self._agents.get((vendor_id, session_id))
            if agent is not None and agent.state in (AgentState.DONE, AgentState.WAITING):
                agent.state = AgentState.IDLE
                agent.since = self._clock()
                agent.waiting_inferred = False
                agent.pending_tool_since = 0.0
                self.version += 1

    def mark_seen_where(self, shows) -> list:
        """Every DONE or WAITING agent for which `shows(agent)` is True becomes
        IDLE: its window or tab is in front, so its key does not blink. Returns
        the agents changed. `shows` runs outside the lock (it can read processes).
        `shows` gets a copy taken under the lock. An agent whose state or matching
        fields changed during the check is left as it is: the check was made with
        the old values."""
        with self._lock:
            candidates = [(a, copy.copy(a)) for a in self._agents.values()
                          if a.state in (AgentState.DONE, AgentState.WAITING)]
        seen = []
        for agent, snapshot in candidates:
            try:
                if shows(snapshot):
                    seen.append((agent, _focus_fields(snapshot)))
            except Exception:   # noqa: BLE001 - a failed check leaves the blink
                continue
        changed = []
        with self._lock:
            for agent, fields in seen:
                current = self._agents.get(agent.key)
                if current is agent and _focus_fields(agent) == fields:
                    agent.state = AgentState.IDLE
                    agent.since = self._clock()
                    agent.waiting_inferred = False
                    agent.pending_tool_since = 0.0
                    changed.append(agent)
            if changed:
                self.version += 1
        return changed

    def drop_missing_titles(self, present_ids: set) -> None:
        """Remove title-scan entries whose window is gone."""
        with self._lock:
            gone = [k for k, a in self._agents.items()
                    if a.source == "title" and a.session_id not in present_ids]
            for k in gone:
                _log_removed(self._agents.pop(k), "its window title no longer matches")
            if gone:
                self.version += 1
                self._first_key_if_alone()

    def tick(self) -> None:
        """Time-based transitions: inferred waiting, stale, forget."""
        now = self._clock()
        stale_s, forget_s = self._limits() if self._limits else (STALE_AFTER_S, FORGET_AFTER_S)
        with self._lock:
            changed = False
            for key, agent in list(self._agents.items()):
                idle_for = now - agent.last_event
                if (agent.pending_tool_since and agent.state == AgentState.WORKING
                        and now - agent.pending_tool_since >= PENDING_TOOL_WAIT_S):
                    agent.state = AgentState.WAITING
                    agent.since = now
                    agent.waiting_inferred = True
                    agent.pending_tool_since = 0.0
                    changed = True
                if stale_s and agent.state == AgentState.WORKING and idle_for >= stale_s:
                    agent.state = AgentState.STALE
                    agent.since = now
                    changed = True
                if (forget_s and agent.state in (AgentState.IDLE, AgentState.STALE)
                        and idle_for >= forget_s):
                    del self._agents[key]
                    _log_removed(agent, f"no event for {idle_for / 60:.0f} min")
                    changed = True
                    continue
                if (self._is_alive is not None and agent.source == "hook" and agent.pid
                        and agent.machine == "local"):   # a remote pid means nothing here
                    if self._is_alive(agent.pid):
                        agent.pid_seen_alive = True
                    elif agent.pid_seen_alive:
                        del self._agents[key]     # its process exited: closed terminal
                        _log_removed(agent, f"process {agent.pid} exited")
                        changed = True
            if changed:
                self.version += 1
                self._first_key_if_alone()

    # ---- persistence (services/agents/store.py) -------------------------------

    def export(self) -> dict:
        """The hook-reported agents, for the store. Times are ages in seconds
        (the clock is monotonic and does not survive a restart). Title-scan
        entries are left out: the scan finds them again."""
        now = self._clock()
        with self._lock:
            agents = [{
                "vendor": a.vendor, "session_id": a.session_id,
                "state": a.state.name.lower(), "slot": a.slot,
                "since_age": max(0.0, now - a.since),
                "event_age": max(0.0, now - a.last_event),
                "headline": a.headline, "label": a.label, "cwd": a.cwd,
                "surface": a.surface, "machine": a.machine, "pid": a.pid,
                "detached": a.detached, "url": a.url,
            } for a in self._agents.values() if a.source == "hook"]
            return {"agents": agents, "hook_vendors": sorted(self._hook_vendors)}

    def restore(self, data: dict, offline_s: float) -> int:
        """Put the agents of export() back, `offline_s` seconds later. A local
        agent whose process has ended is dropped; the time rules (stale, forget)
        then apply as if the host had run all along. Entries already present win.
        Returns how many agents were restored."""
        now = self._clock()
        offline_s = max(0.0, float(offline_s))
        restored = 0
        vendors = data.get("hook_vendors", [])
        entries = data.get("agents", [])
        if not isinstance(vendors, list) or not isinstance(entries, list):
            log.warning("Agents: the saved agents have a wrong structure; nothing restored")
            return 0
        with self._lock:
            self._hook_vendors.update(str(v) for v in vendors if isinstance(v, str))
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                try:
                    key = (str(entry["vendor"]), str(entry["session_id"]))
                    state = AgentState.parse(entry.get("state") or "idle")
                    pid = int(entry.get("pid") or 0)
                    since = now - float(entry.get("since_age", 0)) - offline_s
                    last = now - float(entry.get("event_age", 0)) - offline_s
                except (KeyError, TypeError, ValueError):
                    continue
                if not key[0] or not key[1] or key in self._agents:
                    continue
                machine = str(entry.get("machine") or "local")
                alive = False
                if pid and machine == "local" and self._is_alive is not None:
                    alive = bool(self._is_alive(pid))
                    if not alive:
                        log.info("Agents: not restored %s %s (process %s ended)",
                                 key[0], key[1], pid)
                        continue
                slot = entry.get("slot")
                used = {a.slot for a in self._agents.values()}
                if not isinstance(slot, int) or slot < 0 or slot in used:
                    slot = self._free_slot()
                self._agents[key] = Agent(
                    key[0], key[1], state=state, since=since, last_event=last, slot=slot,
                    headline=str(entry.get("headline") or ""),
                    label=str(entry.get("label") or ""), cwd=str(entry.get("cwd") or ""),
                    surface=str(entry.get("surface") or ""), machine=machine, pid=pid,
                    url=str(entry.get("url") or ""),
                    source="hook", pid_seen_alive=alive,
                    detached=entry.get("detached") is True)
                restored += 1
            if restored:
                self.version += 1
                log.info("Agents: restored %d from the last run", restored)
            self._close_gaps()
        return restored

    # ---- readers ---------------------------------------------------------------

    def agents(self) -> list[Agent]:
        """Copies of the agents, by key, with dup_number set across all pages."""
        with self._lock:
            out = sorted((Agent(**vars(a)) for a in self._agents.values()),
                         key=lambda a: a.slot)
        groups: dict[str, list[Agent]] = {}
        for agent in out:
            agent.dup_number = 0
            # Its own group: a local agent in a folder named "agent" is not one of them.
            # By the card's text: "Fix login bug" and "Add login bug" show the same
            # card, so they are numbered too.
            group = "\0anonymous" if agent.anonymous else agent.card_base.casefold()
            groups.setdefault(group, []).append(agent)
        # A number never makes a card read like another agent's title, its own
        # or a numbered one: with "(IO)", "IO" and "IO 1", the first two are
        # "IO 2" and "IO 3". Anonymous agents too ("Agent 1" beside a label
        # "Agent 1").
        taken = {a.card_base.casefold() for a in out}
        for same in groups.values():
            if len(same) > 1 or same[0].anonymous:
                number = 0
                for agent in same:
                    number += 1
                    while f"{agent.card_base} {number}".casefold() in taken:
                        number += 1
                    agent.dup_number = number
                    taken.add(f"{agent.card_base} {number}".casefold())
        return out

    def snapshot(self) -> list[dict]:
        return [a.to_dict() for a in self.agents()]

    def page_count(self) -> int:
        with self._lock:
            if not self._agents:
                return 1
            return max(a.slot for a in self._agents.values()) // self.page_size + 1

    def page(self, index: int) -> list[Agent | None]:
        """The agents on keys 0..page_size-1 of page `index` (None = empty key)."""
        keys: list[Agent | None] = [None] * self.page_size
        base = index * self.page_size
        for agent in self.agents():
            if base <= agent.slot < base + self.page_size:
                keys[agent.slot - base] = agent
        return keys

    def waiting(self) -> list[Agent]:
        """The agents that wait for the user, by key."""
        return [a for a in self.agents() if a.state == AgentState.WAITING]

    def next_waiting(self, after_slot: int | None) -> Agent | None:
        """The waiting agent after `after_slot` in key order, wrapping round; the
        first one when `after_slot` is None. Pressing '+' again moves to the next."""
        waiting = self.waiting()
        if not waiting:
            return None
        if after_slot is not None:
            for agent in waiting:
                if agent.slot > after_slot:
                    return agent
        return waiting[0]

    def waiting_elsewhere(self, index: int) -> bool:
        """True when an agent on another page waits for the user."""
        base = index * self.page_size
        with self._lock:
            return any(a.state == AgentState.WAITING
                       and not base <= a.slot < base + self.page_size
                       for a in self._agents.values())

    # ---- internals -------------------------------------------------------------

    def _free_slot(self) -> int:
        used = {a.slot for a in self._agents.values()}
        slot = 0
        while slot in used:
            slot += 1
        return slot

    def _drop_title_entries(self, vendor_id: str) -> None:
        gone = [k for k, a in self._agents.items()
                if a.vendor == vendor_id and a.source == "title"]
        for k in gone:
            _log_removed(self._agents.pop(k), "hooks now report this vendor")
        if gone:
            self.version += 1
            self._first_key_if_alone()

    def _close_gaps(self) -> None:
        """Renumber the agents 0, 1, 2… in their key order, so the remaining agents
        move down into the freed keys. Under the lock; only at moments when the user
        is not watching a key (a restore, a removal the user asked for)."""
        moved = False
        for slot, agent in enumerate(sorted(self._agents.values(), key=lambda a: a.slot)):
            if agent.slot != slot:
                agent.slot = slot
                moved = True
        if moved:
            self.version += 1

    def _first_key_if_alone(self) -> None:
        """One agent left: it takes the first key. With more, every agent keeps its
        key, so positions the user learnt stay. Under the lock."""
        if len(self._agents) == 1:
            agent = next(iter(self._agents.values()))
            if agent.slot != 0:
                agent.slot = 0
                self.version += 1


def _focus_fields(agent) -> tuple:
    """What mark_seen_where's check reads. A change between the check and the
    commit means the check is out of date."""
    return (agent.state, agent.window, agent.pid, agent.url, agent.label,
            agent.headline, agent.cwd, agent.machine)


def _log_removed(agent, reason: str, verb: str = "removed") -> None:
    log.info("Agents: %s %s %s (%s, %s, pid %s): %s",
             verb, agent.vendor, agent.session_id, agent.source, agent.machine or "local",
             agent.pid or "-", reason)
