"""Put one page of agents on the keyboard's number row (HID cmd 45/46, v31+).

Runs on the HID worker thread (PolyCore's "agents" periodic). Pushes only what
changed: a card is uploaded when its (vendor, state, headline, mark) changes, and
the key states when any of them change. A reconnect forgets what the keyboard
holds (`forget_device()`), since the firmware keeps this state in RAM only.

Key presses come back as events: the firmware writes them to a ring, bumps the
GET_ID `G` counter and prints `ai ev <seq> <key>` on the console. Either signal
makes the next pass read the ring (cmd 45 op 2).
"""
from __future__ import annotations

import logging
import threading
import time

from polyhost.services.agents.card import (VendorMarks, card_bytes, card_layout, fonts_version,
                                           render_page, request_missing,
                                           render_dictation_card, render_next_waiting_card)
from polyhost.services.agents.model import AgentState

PAGER_KEY = 10
DICTATION_KEY = 11     # '-'
NEXT_WAITING_KEY = 12  # '+'
# Event code beside the key indexes (firmware AI_EVENT_LEAVE, v36): AI mode ended.
LEAVE_EVENT = 13
_BUSY = (AgentState.WORKING, AgentState.STALE)
_FINISHED = (AgentState.DONE, AgentState.IDLE)
NO_SLOT = 0xFFFF
NUMBER_KEYS = 10
CARD_COUNT = NUMBER_KEYS + 2
# Card indices after the 10 number keys (firmware AI_CARD_MINUS / AI_CARD_PLUS).
CARD_DICTATION = 10
CARD_NEXT_WAITING = 11
# Cmd 45 op 1 flags (firmware AI_FLAG_*).
FLAG_ESC_ATTENTION = 0x01
FLAG_MORE_PAGES = 0x02
FLAG_ANY_WAITING = 0x04
FLAG_EXTRA_CARDS = 0x08


class AgentKeysController:
    def __init__(self, registry, cache_for, raise_agent=None, log=None, marks=None,
                 dictate=None):
        """`cache_for()` returns the keyboard's overlay MRU cache (it is replaced at
        every connect). The cards take pool slots from it as "aside" entries, so no
        slot is reserved: a program switch evicts a card before any app image, and
        the next pass here uploads the card again into a new slot.
        `raise_agent(agent)` brings an agent's window forward and `dictate()` starts
        dictation; both run on their own thread, never on the HID worker."""
        self.registry = registry
        self.cache_for = cache_for
        self.raise_agent = raise_agent
        self.raise_remote = None   # set by PolyCore: queue a raise for a forwarder
        self.raise_viewer = None   # set by PolyCore: raise the viewer showing a machine
        self.raise_cloud = None    # set by PolyCore: bring a cloud session forward
        self.ask_open = None       # set by PolyCore: ask the tray to offer the page
        self.dictate = dictate
        self._last_waiting_slot = None   # the agent '+' raised last
        # The last AI-key press and what came of it, for `polyctl agents list`: a
        # press that "does nothing" is then one of: never read, no agent on the key,
        # no window found, or the OS refused the focus.
        self.last_press = None
        self.log = log or logging.getLogger("PolyHost")
        self.marks = marks or VendorMarks()
        self._layouts = {}               # (vendor, title, marks version) -> CardLayout
        self.page = 0
        # Increased (1..255, never 0 again) when an agent on a page that is not shown
        # finishes its turn; the keyboard (v36) then ripples the AI key. 0 until the
        # first such finish, so a restarted host rings nothing.
        self._done_elsewhere = 0
        self._last_states = None         # agent key -> state at the last pass
        self._lock = threading.Lock()
        self._read_events = False
        self.forget_device()

    # ---- signals ----------------------------------------------------------------

    def forget_device(self):
        """The keyboard lost or never had our state (connect, reboot)."""
        with self._lock:
            self._pushed_keys = None
            # cache key -> (what is drawn, pool slot). A number key's card is cached
            # under its AGENT, not the key: paging back to a page reuses the cards the
            # keyboard still holds instead of uploading every one again.
            self._cards = {}
            self._last_seq = None          # None: take the keyboard's newest as the start
            self._last_gen = None
            self._read_events = True
            self._console_tail = ""

    def note_console(self, text: str):
        """A console read. The line can arrive split over two reads, so the tail of
        the previous read is kept and searched together with this one."""
        if not text:
            return
        with self._lock:
            joined = self._console_tail + text
            self._console_tail = joined[-8:]
            if "ai ev" in joined:
                self._read_events = True

    def note_state_generation(self, generation):
        with self._lock:
            if generation is not None and generation != self._last_gen:
                self._last_gen = generation
                self._read_events = True

    def next_page(self):
        with self._lock:
            pages = self.registry.page_count()
            self.page = (self.page + 1) % max(1, pages)

    # ---- the worker pass ---------------------------------------------------------

    def sync(self, keeb, cancel=None, poll_events: bool = True):
        """One pass: read events, then push the shown page.

        ⚠️ `poll_events` reads the ring on EVERY pass (one report per second). The
        console line and the G counter only speed it up: in steady state the host's
        probe sends GET_LANG, not GET_ID, so G is not refreshed, and the console line
        can be lost (first hardware test, 2026-11-10: presses did nothing)."""
        with self._lock:
            read = self._read_events or poll_events
            self._read_events = False
        if read:
            self._poll_events(keeb)
        self.registry.tick()
        # A font a card needed and did not get (failed, or downloads were off):
        # asked again here, as an unchanged card is not drawn again.
        request_missing()
        with self._lock:
            pages = self.registry.page_count()
            self.page = min(self.page, pages - 1)
            page = self.page
        view = self.registry.page(page)
        self._count_finished_elsewhere(view)
        cache = self.cache_for()
        states, slots = [], []
        for agent in view[:NUMBER_KEYS]:
            if cancel is not None and cancel.is_set():
                return
            if agent is None:
                states.append(AgentState.EMPTY)
                slots.append(NO_SLOT)
                continue
            states.append(agent.state)
            # One page per card (card.MAX_PAGES): the state icon is on it, so a
            # state change uploads it again.
            # Read once: a mark fetched while the layout is built must not record
            # the new version for the old picture (the card would never redraw).
            version = self.marks.version
            # Read once for the layout and the record of what is drawn: a font
            # that arrives during this pass is drawn on the next one.
            fonts = fonts_version()
            layout = self._layout(agent, version, fonts)
            # fonts_version(): a title in a script whose font was downloaded since
            # showed boxes, and is drawn again.
            drawn = (agent.vendor, agent.card_text, version,
                     agent.state, agent.machine == "cloud", fonts)
            slots.append(self._card(keeb, cache, ("agentcard",) + agent.key, drawn,
                                    lambda lay=layout: render_page(lay, 0)))
        waiting = len(self.registry.waiting())
        extra = [self._card(keeb, cache, ("agentcard", CARD_DICTATION), ("dictation",),
                            render_dictation_card),
                 self._card(keeb, cache, ("agentcard", CARD_NEXT_WAITING), ("next", waiting),
                            lambda: render_next_waiting_card(waiting))]
        slots += extra
        extra_ok = NO_SLOT not in extra
        flags = 0
        if self.registry.waiting_elsewhere(page):
            flags |= FLAG_ESC_ATTENTION
        if self.registry.page_count() > 1:
            flags |= FLAG_MORE_PAGES
        if waiting:
            flags |= FLAG_ANY_WAITING
        if extra_ok:
            flags |= FLAG_EXTRA_CARDS
        keys = (tuple(int(s) for s in states), flags, tuple(slots))
        # Sent on EVERY pass, not only on a change: the keyboard clears them at USB
        # suspend (ai_reset_keys) without the host seeing a disconnect, and this is
        # what puts them back. The firmware redraws only when they differ.
        # v36: the page, the page count and the finished-elsewhere counter; an older
        # keyboard gets the v35 report (PolyKybd.ai_set_keys).
        ok, msg = keeb.ai_set_keys(list(keys[0]), keys[1], list(keys[2]),
                                   page=(page, pages, self._done_elsewhere))
        if ok:
            self._pushed_keys = keys         # only what the keyboard confirmed
        elif keys != self._pushed_keys:
            self.log.debug("Agent keys not pushed: %s", msg)

    def clear_keyboard(self, keeb) -> bool:
        """Turn every agent key off on the keyboard (host shutdown, feature turned
        off), so no light stays on that nothing updates. The cards stay in the pool;
        the next connect sends everything again."""
        ok, msg = keeb.ai_set_keys([int(AgentState.EMPTY)] * NUMBER_KEYS, 0,
                                   [NO_SLOT] * CARD_COUNT)
        if not ok:
            self.log.debug("Agent keys not cleared: %s", msg)
        self.forget_device()
        return ok

    def _layout(self, agent, version, fonts=None):
        """The card layout of an agent, measured once per title, mark version and
        state."""
        cloud = agent.machine == "cloud"
        fonts = fonts_version() if fonts is None else fonts
        key = (agent.vendor, agent.card_text, version, agent.state, cloud, fonts)
        layout = self._layouts.get(key)
        if layout is None:
            if len(self._layouts) > 64:
                self._layouts.clear()
            layout = self._layouts[key] = card_layout(agent.vendor, agent.card_base,
                                                      self.marks, agent.state, cloud,
                                                      number=agent.dup_number)
        return layout

    def _card(self, keeb, cache, key, drawn, render) -> int:
        """The pool slot of the card cached under `key` showing `drawn`, uploading it
        when the slot is new or the picture changed; NO_SLOT when the pool has no room
        for it."""
        if cache is None:
            return NO_SLOT
        slot = cache.holds(key)
        fresh = slot is None
        if fresh:
            slot = cache.allocate_aside(key)
            if slot is None:
                self._cards.pop(key, None)
                return NO_SLOT
        # A slot just allocated may be the old one after an eviction, with an app
        # image in it since: the old record does not prove the card is still there.
        if not fresh and self._cards.get(key) == (drawn, slot):
            return slot
        cache.mark_written(slot)     # an app image reusing it later must clear it
        ok, msg = keeb.ai_upload_card(slot, card_bytes(render()))
        if not ok:
            self.log.debug("Agent card %s not uploaded: %s", key[1:], msg)
            self._cards.pop(key, None)
            return NO_SLOT
        self._cards[key] = (drawn, slot)
        return slot

    def _count_finished_elsewhere(self, view):
        """Increase the finished-elsewhere counter for each agent NOT on the shown page
        that went from working (or stale) to done or idle since the last pass. An
        agent on the shown page needs nothing: the keyboard sees its own keys change."""
        shown = {agent.key for agent in view if agent is not None}
        now = {agent.key: agent.state for agent in self.registry.agents()}
        last = self._last_states
        self._last_states = now
        if last is None:
            return                      # the first pass is the start
        for key, state in now.items():
            if key not in shown and last.get(key) in _BUSY and state in _FINISHED:
                self._done_elsewhere = self._done_elsewhere % 255 + 1

    def _poll_events(self, keeb):
        start = self._last_seq
        ok, payload = keeb.ai_read_events(start or 0)
        if not ok:
            with self._lock:
                self._read_events = True     # try again next pass
            return
        newest, events = payload
        if start is None:
            # First read after a connect: presses from before we were listening
            # are not acted on.
            self._last_seq = newest
            return
        self._last_seq = newest
        for _seq, key in events:
            self._handle_key(key)

    def _note(self, key, result, agent=None):
        self.last_press = {"at": time.time(), "key": key, "result": result,
                           "agent": (f"{agent.vendor} {agent.display_headline}"
                                     if agent is not None else "")}

    def _handle_key(self, key: int):
        if key == LEAVE_EVENT:
            # AI mode ended (v36): show page 1 again, so an agent never seems gone
            # because a later page stayed selected.
            with self._lock:
                self.page = 0
            return
        self._note(key, "read")
        if key == PAGER_KEY:
            self.next_page()
            self.log.info("Agent keys: page %d", self.page + 1)
            return
        if key == DICTATION_KEY:
            self.log.info("Agent keys: dictation")
            if self.dictate is not None:
                threading.Thread(target=self._run_dictate, name="agent-dictate",
                                 daemon=True).start()
            return
        if key == NEXT_WAITING_KEY:
            agent = self.registry.next_waiting(self._last_waiting_slot)
            if agent is None:
                self.log.info("Agent keys: no agent waits")
                self._note(key, "no agent waits")
                return
            self._last_waiting_slot = agent.slot
            with self._lock:
                self.page = agent.slot // self.registry.page_size   # show where it is
            # Seen, as a number key's press makes it: the next '+' goes to the next
            # waiting agent, and this one stops blinking.
            self.registry.mark_seen(agent.vendor, agent.session_id)
            self.log.info("Agent keys: '+' raises %s %s", agent.vendor, agent.display_headline)
            self.raise_now(agent)
            return
        view = self.registry.page(self.page)
        agent = view[key] if 0 <= key < len(view) else None
        if agent is None:
            self._note(key, "no agent on this key")
            return
        self.registry.mark_seen(agent.vendor, agent.session_id)
        self.log.info("Agent keys: key %d raises %s %s", key + 1, agent.vendor,
                      agent.display_headline)
        self.raise_now(agent)

    def raise_now(self, agent):
        """Raise `agent`: here on its own thread, or, for an agent on a forwarder's
        machine, by handing it to `raise_remote(agent)`, which the forwarder picks
        up with its next window report (PolyCore.report_window)."""
        if agent.machine == "cloud":
            # A claude.ai cloud session (services/agents/cloud_relay.py): focus
            # its browser window or the desktop app; nothing is opened.
            threading.Thread(target=self._raise_cloud, args=(agent,),
                             name="agent-raise-cloud", daemon=True).start()
            return
        if agent.machine and agent.machine != "local":
            # The forwarder raises the agent's own window only when its
            # `agents_raise_here` is on; here the viewer that shows that
            # computer comes forward (services/agents/viewer.py).
            if self.raise_remote is not None:
                self.raise_remote(agent)
            if self.raise_viewer is not None:
                threading.Thread(target=self._raise_viewer, args=(agent,),
                                 name="agent-raise-viewer", daemon=True).start()
            else:
                self._note(self.last_press["key"] if self.last_press else None,
                           f"sent to {agent.machine}", agent)
            return
        if self.raise_agent is not None:
            threading.Thread(target=self._raise, args=(agent,), name="agent-raise",
                             daemon=True).start()

    def _run_dictate(self):
        try:
            if not self.dictate():
                self.log.info("Agent keys: no dictation shortcut for this system "
                              "(setting agents_dictation_shortcut)")
        except Exception as e:  # noqa: BLE001 - must not kill anything
            self.log.info("Agent keys: dictation failed: %s", e)

    def _raise_cloud(self, agent):
        key = self.last_press["key"] if self.last_press else None
        if self.raise_cloud is None:
            self._note(key, "cloud sessions cannot be raised here", agent)
            return
        try:
            result = self.raise_cloud(agent)
            if result is True:
                result = "raised"
            elif not result:
                result = "no window found (no browser tab shows the session)"
                from polyhost.services.agents.cloud_relay import is_session_url
                if self.ask_open is not None and is_session_url(agent.url):
                    # Nothing opens by itself: the tray asks first.
                    self.ask_open(agent)
                    result += "; asked whether to open its page"
        except Exception as e:  # noqa: BLE001 - a failed raise must not kill anything
            result = f"failed: {e}"
        self.log.info("Agent keys: %s %s: %s", agent.vendor, agent.display_headline, result)
        self._note(key, str(result), agent)

    def _raise_viewer(self, agent):
        key = self.last_press["key"] if self.last_press else None
        try:
            result = self.raise_viewer(agent.machine)
            if result is True:
                result = f"sent to {agent.machine}; its viewer raised"
            elif not result:
                result = f"sent to {agent.machine}; no viewer window for it found"
            self.log.info("Agent keys: %s %s: %s", agent.vendor, agent.display_headline,
                          result)
            self._note(key, str(result), agent)
        except Exception as e:  # noqa: BLE001 - a failed raise must not kill anything
            self.log.info("Agent keys: raising the viewer for %s failed: %s",
                          agent.machine, e)
            self._note(key, f"sent to {agent.machine}; viewer failed: {e}", agent)

    def _raise(self, agent):
        key = self.last_press["key"] if self.last_press else None
        try:
            result = self.raise_agent(agent)
            if result is True:
                result = "raised"
            elif not result:
                result = "no window found"
                # The session ended and nothing reported since: the key is freed
                # rather than staying on a session that is gone.
                if agent.detached and self.registry.forget_detached(agent.vendor,
                                                                    agent.session_id):
                    result += "; the session ended, key freed"
            self.log.info("Agent keys: %s %s: %s", agent.vendor, agent.display_headline, result)
            self._note(key, str(result), agent)
        except Exception as e:  # noqa: BLE001 - a failed raise must not kill anything
            self.log.info("Agent keys: raising %s failed: %s", agent.vendor, e)
            self._note(key, f"failed: {e}", agent)
