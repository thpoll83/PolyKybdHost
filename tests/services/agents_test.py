"""The agent registry, the hook and title adapters, the card, and the controller
against the emulated firmware (cmd 45/46, protocol v31)."""
import os
import tempfile
import unicodedata
import unittest
import unittest.mock as mock

from polyhost.services.agents import hooks, registry as reg_mod
from polyhost.services.agents import card as card_mod
from polyhost.services.agents.card import (card_bytes, card_layout, fit_text, flow, paginate,
                                           render_card, render_dictation_card,
                                           render_next_waiting_card, render_page)
from polyhost.services.agents import dictation
from polyhost.services.agents.controller import (DICTATION_KEY, NEXT_WAITING_KEY, NO_SLOT,
                                                 PAGER_KEY, AgentKeysController)
from polyhost.services.agents.model import ENDED, AgentState
from polyhost.services.agents.raiser import raise_agent
from polyhost.services.agents.registry import AgentRegistry
from polyhost.services.agents.titles import TitleScanner, parse_title


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        self.r = AgentRegistry(clock=self.clock)

    def test_slots_are_stable_and_reused(self):
        self.r.report("claude-code", "a", "working")
        self.r.report("codex", "b", "working")
        self.r.report("gemini", "c", "idle")
        self.r.report("codex", "b", "done")           # a state change keeps the key
        self.assertEqual([a.slot for a in self.r.agents()], [0, 1, 2])
        self.r.report("codex", "b", ENDED)
        self.r.report("aider", "d", "working")        # takes the freed key 1
        slots = {a.session_id: a.slot for a in self.r.agents()}
        self.assertEqual(slots, {"a": 0, "d": 1, "c": 2})

    def _slots(self):
        return {a.session_id: a.slot for a in self.r.agents()}

    def test_the_last_agent_left_moves_to_the_first_key(self):
        for sid in "abc":
            self.r.report("codex", sid, "working")
        self.r.report("codex", "a", ENDED)
        self.assertEqual(self._slots(), {"b": 1, "c": 2})     # two left: both stay
        self.r.report("codex", "b", ENDED)
        self.assertEqual(self._slots(), {"c": 0})             # one left: key 1

    def test_a_removal_by_the_user_closes_the_gaps(self):
        for sid, state in (("a", "idle"), ("b", "working"), ("c", "done"), ("d", "waiting")):
            self.r.report("codex", sid, state)
        self.r.forget_inactive()                              # a and c go
        self.assertEqual(self._slots(), {"b": 0, "d": 1})     # order kept
        self.r.report("codex", "e", "working")
        self.r.forget("codex", "b")
        self.assertEqual(self._slots(), {"d": 0, "e": 1})

    def test_a_time_rule_removal_leaves_the_single_agent_on_the_first_key(self):
        for sid in "abc":
            self.r.report("codex", sid, "idle")
        self.r.report("codex", "c", "working")
        self.clock.t += 5 * 3600                              # a and b are forgotten
        self.r.report("codex", "c", "working")                # c reported meanwhile
        self.r.tick()
        self.assertEqual(self._slots(), {"c": 0})

    def test_a_gone_window_title_leaves_the_single_agent_on_the_first_key(self):
        self.r.report("codex", "title:1", "working", source="title")
        self.r.report("gemini", "title:2", "working", source="title")
        self.r.report("qwen", "title:3", "working", source="title")
        self.r.drop_missing_titles({"title:2", "title:3"})     # window 1 gone: two left
        self.assertEqual(self._slots(), {"title:2": 1, "title:3": 2})
        self.r.drop_missing_titles({"title:3"})
        self.assertEqual(self._slots(), {"title:3": 0})

    def test_a_freed_detached_key_leaves_the_single_agent_on_the_first_key(self):
        self.r.report("claude-code", "a", "working")
        self.r.report("claude-code", "b", "working")
        self.r.report("claude-code", "a", None, event="detach:other")
        self.assertTrue(self.r.forget_detached("claude-code", "a"))
        self.assertEqual(self._slots(), {"b": 0})

    def test_a_restore_closes_the_gaps(self):
        data = {"hook_vendors": ["codex"], "agents": [
            {"vendor": "codex", "session_id": "x", "state": "working", "slot": 9},
            {"vendor": "codex", "session_id": "y", "state": "idle", "slot": 4}]}
        self.assertEqual(self.r.restore(data, 0), 2)
        self.assertEqual(self._slots(), {"y": 0, "x": 1})

    def test_pages(self):
        for i in range(12):
            self.r.report("claude-code", f"s{i}", "working")
        self.assertEqual(self.r.page_count(), 2)
        page2 = self.r.page(1)
        self.assertEqual([a.session_id if a else None for a in page2[:3]], ["s10", "s11", None])
        self.r.report("claude-code", "s11", "waiting")
        self.assertTrue(self.r.waiting_elsewhere(0))
        self.assertFalse(self.r.waiting_elsewhere(1))

    def test_mark_seen_turns_done_into_idle(self):
        self.r.report("claude-code", "a", "done")
        self.r.mark_seen("claude-code", "a")
        self.assertEqual(self.r.agents()[0].state, AgentState.IDLE)
        # Claude Code's idle reminder after that changes nothing.
        self.r.report("claude-code", "a", "done", event="idle_prompt")
        self.assertEqual(self.r.agents()[0].state, AgentState.IDLE)

    def test_mark_seen_turns_waiting_into_idle(self):
        # A press stops the ring of a waiting session too (a cloud session that
        # ended while it waited never reports again). Its next report counts.
        self.r.report("claude-code", "a", "waiting")
        self.r.mark_seen("claude-code", "a")
        self.assertEqual(self.r.agents()[0].state, AgentState.IDLE)
        self.assertEqual(self.r.waiting(), [])
        self.r.report("claude-code", "a", "waiting")
        self.assertEqual(self.r.agents()[0].state, AgentState.WAITING)

    def test_mark_seen_where_only_done_or_waiting_in_front(self):
        self.r.report("claude-code", "a", "waiting")
        self.r.report("claude-code", "b", "done")
        self.r.report("claude-code", "c", "working")
        self.r.report("claude-code", "d", "waiting")
        changed = self.r.mark_seen_where(lambda a: a.session_id in ("a", "b", "c"))
        self.assertEqual(sorted(a.session_id for a in changed), ["a", "b"])
        states = {a.session_id: a.state for a in self.r.agents()}
        self.assertEqual(states, {"a": AgentState.IDLE, "b": AgentState.IDLE,
                                  "c": AgentState.WORKING, "d": AgentState.WAITING})
        # A check that raises leaves the blink as it was.
        self.assertEqual(self.r.mark_seen_where(lambda a: 1 / 0), [])
        self.assertEqual(self.r.agents()[3].state, AgentState.WAITING)

    def test_mark_seen_where_skips_an_agent_reported_during_the_check(self):
        self.r.report("claude-code", "a", "waiting", cwd="/ws/old")
        self.r.report("claude-code", "b", "waiting", cwd="/ws/b")

        def shows(agent):
            # A report moves "a" to another folder while the check runs.
            self.r.report("claude-code", "a", "waiting", cwd="/ws/new")
            return True

        changed = self.r.mark_seen_where(shows)
        self.assertEqual([a.session_id for a in changed], ["b"])
        states = {a.session_id: a.state for a in self.r.agents()}
        self.assertEqual(states, {"a": AgentState.WAITING, "b": AgentState.IDLE})

    def test_mark_seen_where_checks_the_values_it_will_compare(self):
        # The window moves A -> B -> A while the check runs. The check must see
        # the snapshot (A), not the live agent (B).
        self.r.report("claude-code", "a", "waiting", window="A")
        seen_windows = []

        def shows(agent):
            self.r.report("claude-code", "a", "waiting", window="B")
            seen_windows.append(agent.window)
            matched = agent.window == "B"
            self.r.report("claude-code", "a", "waiting", window="A")
            return matched

        self.assertEqual(self.r.mark_seen_where(shows), [])
        self.assertEqual(seen_windows, ["A"])
        self.assertEqual(self.r.agents()[0].state, AgentState.WAITING)

    def test_mark_seen_leaves_working_alone(self):
        self.r.report("claude-code", "a", "working")
        self.r.mark_seen("claude-code", "a")
        self.assertEqual(self.r.agents()[0].state, AgentState.WORKING)

    def test_inferred_waiting_for_vendors_without_a_permission_event(self):
        self.r.report("antigravity", "a", "working", event="pretool")
        self.r.report("claude-code", "b", "working", event="pretool")
        self.clock.t += reg_mod.PENDING_TOOL_WAIT_S + 0.1
        self.r.tick()
        states = {a.vendor: a for a in self.r.agents()}
        self.assertEqual(states["antigravity"].state, AgentState.WAITING)
        self.assertTrue(states["antigravity"].waiting_inferred)
        self.assertEqual(states["claude-code"].state, AgentState.WORKING)

    def test_post_tool_clears_the_inference(self):
        self.r.report("copilot", "a", "working", event="pretool")
        self.clock.t += 1
        self.r.report("copilot", "a", "working", event="posttool")
        self.clock.t += reg_mod.PENDING_TOOL_WAIT_S + 1
        self.r.tick()
        self.assertEqual(self.r.agents()[0].state, AgentState.WORKING)

    def test_forget_inactive_keeps_busy_agents(self):
        for sid, state in (("a", "working"), ("b", "waiting"), ("c", "done"), ("d", "idle")):
            self.r.report("codex", sid, state)
        version = self.r.version
        gone = self.r.forget_inactive()
        self.assertEqual(sorted(a.session_id for a in gone), ["c", "d"])
        self.assertEqual(sorted(a.session_id for a in self.r.agents()), ["a", "b"])
        self.assertGreater(self.r.version, version)
        version = self.r.version
        self.assertEqual(self.r.forget_inactive(), [])
        self.assertEqual(self.r.version, version)              # nothing changed

    def test_stale_and_forget(self):
        self.r.report("codex", "a", "working")
        self.clock.t += reg_mod.STALE_AFTER_S + 1
        self.r.tick()
        self.assertEqual(self.r.agents()[0].state, AgentState.STALE)
        self.clock.t += reg_mod.FORGET_AFTER_S
        self.r.tick()
        self.assertEqual(self.r.agents(), [])

    def test_a_hook_replaces_title_entries_of_its_vendor(self):
        self.r.report("claude-code", "title:1", "done", source="title")
        self.assertEqual(len(self.r.agents()), 1)
        self.r.report("claude-code", "real", "working")
        self.assertEqual([a.session_id for a in self.r.agents()], ["real"])
        self.assertIsNone(self.r.report("claude-code", "title:2", "done", source="title"))

    def test_headline_order(self):
        self.r.report("codex", "a", "working", cwd="/home/u/polykybd-docs/")
        self.assertEqual(self.r.agents()[0].display_headline, "polykybd-docs")
        self.r.report("codex", "a", None, headline="fix the build")
        self.assertEqual(self.r.agents()[0].display_headline, "fix the build")
        self.r.label("codex", "a", "docs")
        self.assertEqual(self.r.agents()[0].display_headline, "docs")

    def test_same_folder_is_numbered(self):
        # Two Claude Code sessions in C:\\ws\\agent (field, 2026-11-10): both showed
        # "agent". They are numbered in key order; a unique one stays plain.
        self.r.report("claude-code", "a", "working", cwd="C:\\ws\\team-core2")
        self.r.report("claude-code", "b", "idle", cwd="C:\\ws\\agent")
        self.r.report("claude-code", "c", "idle", cwd="C:\\ws\\agent")
        self.assertEqual([a.display_headline for a in self.r.agents()],
                         ["team-core2", "agent 1", "agent 2"])
        self.r.label("claude-code", "c", "review")
        self.assertEqual([a.display_headline for a in self.r.agents()],
                         ["team-core2", "agent", "review"])

    def test_an_anonymous_cloud_agent_is_agent_N(self):
        # POLYKYBD_CLOUD_ANONYMOUS: no title and no folder come from the cloud VM.
        self.r.report("claude-code", "a", "working", machine="cloud", headline="", cwd="")
        self.assertEqual([a.display_headline for a in self.r.agents()], ["Agent 1"])
        self.r.report("claude-code", "b", "idle", machine="cloud", headline="", cwd="")
        self.r.report("claude-code", "c", "idle", cwd="C:\\ws\\agent")   # local, folder "agent"
        self.r.report("claude-code", "d", "idle", machine="cloud", headline="Fix the build")
        self.assertEqual([a.display_headline for a in self.r.agents()],
                         ["Agent 1", "Agent 2", "agent", "Fix the build"])
        self.r.label("claude-code", "b", "review")            # the user's own label
        self.assertEqual([a.display_headline for a in self.r.agents()][:2], ["Agent 1", "review"])

    def test_a_local_agent_without_a_title_keeps_the_vendor_name(self):
        self.r.report("claude-code", "a", "working")
        self.assertEqual([a.display_headline for a in self.r.agents()], ["Claude Code"])

    def test_an_exited_agent_process_frees_its_key(self):
        alive = {100: True, 200: False}
        r = AgentRegistry(clock=self.clock, is_alive=lambda pid: alive.get(pid, False))
        r.report("claude-code", "a", "working", pid=100)
        r.report("claude-code", "b", "working", pid=200)   # never seen alive
        r.tick()
        alive[100] = False
        r.tick()
        # 'a' was seen alive and exited: gone. 'b' never was: kept (wrong pid).
        self.assertEqual([a.session_id for a in r.agents()], ["b"])

    def test_a_bad_state_or_pid_leaves_the_registry_unchanged(self):
        r = AgentRegistry(clock=self.clock)
        for kw in ({"state": "bogus"}, {"state": "working", "pid": "x"}):
            with self.assertRaises(ValueError):
                r.report("codex", "a", **kw)
        self.assertEqual(r.agents(), [])
        r.report("codex", "a", "working")
        self.assertEqual(r.agents()[0].slot, 0)          # no slot was taken

    def test_every_removal_is_logged_with_its_reason(self):
        alive = {100: True}
        r = AgentRegistry(clock=self.clock, is_alive=lambda pid: alive.get(pid, False))
        with self.assertLogs("polyhost.services.agents.registry", "INFO") as logs:
            r.report("claude-code", "a", "working", pid=100)
            r.tick()
            alive[100] = False
            r.tick()
            r.report("codex", "title:1", "working", source="title")
            r.drop_missing_titles(set())
            r.report("gemini", "g", "working")
            r.report("gemini", "g", "ended", event="end")
        text = "\n".join(logs.output)
        self.assertIn("added claude-code a (hook, local, pid 100)", text)
        self.assertIn("removed claude-code a (hook, local, pid 100): process 100 exited", text)
        self.assertIn("removed codex title:1 (title, local, pid -): its window title", text)
        self.assertIn("removed gemini g (hook, local, pid -): session ended (end)", text)

    def _walk(self, table, start):
        from polyhost.services.agents import procs
        with mock.patch.object(procs, "_parent_lookup", lambda: table.get):
            return procs.agent_pid(start)

    def test_limits_are_read_on_every_tick(self):
        now = [0.0]
        limits = [(60, 120)]
        r = AgentRegistry(clock=lambda: now[0], limits=lambda: limits[0])
        r.report("codex", "w", AgentState.WORKING)
        r.report("codex", "i", AgentState.IDLE)
        now[0] = 61
        r.tick()
        states = {a.session_id: a.state for a in r.agents()}
        self.assertEqual(states["w"], AgentState.STALE)
        limits[0] = (60, 0)                               # 0: never remove
        now[0] = 500
        r.tick()
        self.assertEqual(len(r.agents()), 2)
        limits[0] = (60, 120)
        r.tick()
        self.assertEqual(r.agents(), [])

    def test_agent_pid_skips_the_windows_launcher_chain_and_shells(self):
        # claude (node) -> bash -> polyctl.exe -> venv python.exe -> python.exe
        table = {50: (40, "python.exe"), 40: (30, "python.exe"), 30: (20, "polyctl.exe"),
                 20: (10, "bash.exe"), 10: (5, "node.exe"), 5: (1, "WindowsTerminal.exe")}
        self.assertEqual(self._walk(table, 50), 10)

    def test_agent_pid_on_linux(self):
        # claude -> sh -> python3.13 (the console script runs Python directly)
        table = {50: (20, "python3.13"), 20: (10, "sh"), 10: (5, "claude")}
        self.assertEqual(self._walk(table, 50), 10)

    def test_agent_pid_keeps_a_python_agent_above_the_shell(self):
        # aider (Python) -> bash -> polyctl: the launcher skip stops at the shell.
        table = {50: (20, "python3"), 20: (10, "bash"), 10: (5, "python3")}
        self.assertEqual(self._walk(table, 50), 10)

    def test_agent_pid_is_0_when_only_launchers_and_shells_are_found(self):
        table = {50: (40, "python.exe"), 40: (1, "cmd.exe")}
        self.assertEqual(self._walk(table, 50), 0)
        self.assertEqual(self._walk({}, 50), 0)

    def test_is_alive(self):
        from polyhost.services.agents import procs
        import os
        self.assertTrue(procs.is_alive(os.getpid()))
        self.assertFalse(procs.is_alive(0))

    def test_refuses_without_vendor_or_session(self):
        self.assertIsNone(self.r.report("", "a", "working"))
        self.assertIsNone(self.r.report("codex", "", "working"))
        with self.assertRaises(ValueError):
            self.r.report("codex", "a", "sleepy")


class CardWordsTest(unittest.TestCase):
    def test_small_words_are_dropped_and_the_first_word_stays(self):
        from polyhost.services.agents.model import card_words
        self.assertEqual(card_words("Fix the HID reconnect after resume on Windows"),
                         "Fix HID reconnect resume Windows")
        self.assertEqual(card_words("Refactor: the overlay cache"), "Refactor: overlay cache")
        self.assertEqual(card_words("Add tests for the cloud relay"), "Add tests cloud relay")
        self.assertEqual(card_words("After the fix works"), "After fix works")  # first word stays
        # A title of small words only is kept as it is.
        self.assertEqual(card_words("on the"), "on the")
        self.assertEqual(card_words(""), "")
        # Without a marker word nothing goes: "on" is French, "in" German.
        self.assertEqual(card_words("Fix login in Firefox"), "Fix login in Firefox")
        # Not English: shown whole, also with a word that is an English small word.
        self.assertEqual(card_words("Mise à jour de la doc"), "Mise à jour de la doc")
        self.assertEqual(card_words("Fehler in der Anmeldung"), "Fehler in der Anmeldung")
        self.assertEqual(card_words("Update der Anmeldung"), "Update der Anmeldung")
        self.assertEqual(card_words("Arreglar a la base"), "Arreglar a la base")
        self.assertEqual(card_words("Fout in de aanmelding is zichtbaar"),
                         "Fout in de aanmelding is zichtbaar")
        self.assertEqual(card_words("Błąd to jest w logowaniu"), "Błąd to jest w logowaniu")
        self.assertEqual(card_words("로그인 테스트 수정"), "로그인 테스트 수정")

    def test_the_card_shows_the_short_title_but_a_label_as_set(self):
        r = AgentRegistry()
        r.report("codex", "a", "working", headline="Fix the login test")
        agent = r.agents()[0]
        self.assertEqual(agent.card_text, "Fix login test")
        self.assertEqual(agent.display_headline, "Fix the login test")   # the list keeps it
        self.assertTrue(r.label("codex", "a", "Fix the parser"))
        self.assertEqual(r.agents()[0].card_text, "Fix the parser")
        r.report("codex", "b", "working", cwd="/home/u/the-docs")
        self.assertEqual(r.agents()[1].card_text, "the-docs")          # a folder as it is

    def test_two_sessions_with_one_title_keep_their_numbers(self):
        r = AgentRegistry()
        r.report("codex", "a", "working", headline="Fix the build")
        r.report("codex", "b", "working", headline="Fix the build")
        self.assertEqual([a.card_text for a in r.agents()], ["Fix build 1", "Fix build 2"])

    def test_titles_that_show_the_same_card_are_numbered(self):
        r = AgentRegistry()
        r.report("codex", "a", "working", headline="Fix the login bug")
        r.report("codex", "b", "working", headline="Fix login bug")
        r.report("codex", "c", "working", headline="Fix the parser")
        self.assertEqual([a.card_text for a in r.agents()],
                         ["Fix login bug 1", "Fix login bug 2", "Fix parser"])

    def test_a_title_of_brackets_only_shows_the_folder(self):
        r = AgentRegistry()
        r.report("codex", "a", "working", headline="[]", cwd="/home/u/docs")
        r.report("codex", "b", "working", headline="()", cwd="/home/u/docs")
        self.assertEqual([a.card_text for a in r.agents()], ["docs 1", "docs 2"])
        self.assertEqual(r.agents()[0].display_headline, "[] 1")       # the list keeps it
        r.report("codex", "c", "working", headline="( )")
        self.assertEqual(r.agents()[2].card_text, "Codex")
        self.assertTrue(r.label("codex", "c", "[ ]"))                  # a label too
        self.assertEqual(r.agents()[2].card_text, "Codex")
        r.report("codex", "d", "working", headline="[]", cwd="/home/u/[]")
        self.assertEqual(r.agents()[3].card_text, "Codex 2")        # the folder too

    def test_a_number_never_repeats_another_agents_title(self):
        r = AgentRegistry()
        r.report("codex", "a", "working", headline="(IO)")
        r.report("codex", "b", "working", headline="IO")
        r.report("codex", "c", "working", headline="IO 1")
        self.assertEqual([a.card_text for a in r.agents()], ["IO 2", "IO 3", "IO 1"])

    def test_an_anonymous_agent_never_repeats_another_agents_title(self):
        r = AgentRegistry()
        r.report("claude-code", "a", "working", machine="cloud", headline="", cwd="")
        r.report("codex", "b", "working", headline="Agent")
        r.report("codex", "c", "working", headline="Agent")
        r.report("codex", "d", "working", headline="Fix it")
        self.assertTrue(r.label("codex", "d", "Agent 1"))
        texts = [a.card_text for a in r.agents()]
        self.assertEqual(len(set(t.casefold() for t in texts)), len(texts), texts)
        self.assertEqual(texts[3], "Agent 1")

    def test_a_vendor_name_of_brackets_only_shows_agent(self):
        r = AgentRegistry()
        r.report("tool(x)", "a", "working", headline="[]", cwd="/work/[]")
        r.report("tool(x)", "b", "working", headline="tool x")
        texts = [a.card_text for a in r.agents()]
        self.assertFalse(set("()[]") & set("".join(texts)), texts)
        self.assertEqual(len(set(texts)), 2, texts)

    def test_the_card_has_no_brackets_and_titles_that_differ_only_in_them_are_numbered(self):
        r = AgentRegistry()
        r.report("codex", "a", "working", headline="Fix (the) login [WIP]")
        r.report("codex", "b", "working", headline="Fix login WIP")
        self.assertEqual([a.card_text for a in r.agents()], ["Fix login WIP 1", "Fix login WIP 2"])
        self.assertEqual(r.agents()[0].display_headline, "Fix (the) login [WIP] 1")  # the list keeps them
        self.assertTrue(r.label("codex", "a", "Parser (v2)"))
        self.assertEqual(r.agents()[0].card_text, "Parser v2")


class HookTest(unittest.TestCase):
    def test_session_end_reasons(self):
        def end(reason):
            payload = {"session_id": "s1", "hook_event_name": "SessionEnd"}
            if reason is not None:
                payload["reason"] = reason
            r = hooks.interpret(payload)
            return r["state"], r["event"]
        self.assertEqual(end("prompt_input_exit"), (ENDED, "end:promptinputexit"))
        self.assertEqual(end("clear"), (ENDED, "end:clear"))
        self.assertEqual(end(None), (ENDED, "end:"))
        self.assertEqual(end("other"), (None, "detach:other"))

    def test_a_detached_session_keeps_its_key_and_resumes(self):
        alive = {10: True, 20: True}
        r = AgentRegistry(clock=_Clock(), is_alive=lambda pid: alive.get(pid, False))
        r.report("claude-code", "s", "working", pid=10)
        r.tick()
        r.report("claude-code", "s", None, event="detach:other", pid=10)
        alive[10] = False
        r.tick()
        (agent,) = r.agents()
        self.assertEqual((agent.state, agent.pid), (AgentState.IDLE, 0))
        r.report("claude-code", "s", "working", pid=20)   # resumed in a new process
        r.tick()
        (agent,) = r.agents()
        self.assertEqual((agent.state, agent.pid, agent.slot), (AgentState.WORKING, 20, 0))
        r.report("claude-code", "s", ENDED, event="end:promptinputexit")
        self.assertEqual(r.agents(), [])

    def test_claude_code(self):
        base = {"session_id": "s1", "cwd": "/w/repo"}
        cases = {
            "SessionStart": AgentState.IDLE, "UserPromptSubmit": AgentState.WORKING,
            "PreToolUse": AgentState.WORKING, "PermissionRequest": AgentState.WAITING,
            "Stop": AgentState.DONE, "SessionEnd": ENDED,
        }
        for event, state in cases.items():
            r = hooks.interpret({**base, "hook_event_name": event, "prompt": "secret"})
            self.assertEqual(r["state"], state, event)
            self.assertEqual(r["session_id"], "s1")
            self.assertNotIn("secret", repr(r))
        n = hooks.interpret({**base, "hook_event_name": "Notification",
                             "notification_type": "permission_prompt"})
        self.assertEqual(n["state"], AgentState.WAITING)
        n = hooks.interpret({**base, "hook_event_name": "Notification",
                             "notification_type": "idle_prompt"})
        self.assertEqual((n["state"], n["event"]), (AgentState.DONE, "idle_prompt"))
        self.assertIsNone(hooks.interpret({**base, "hook_event_name": "SubagentStop"}))

    def test_other_vendors(self):
        self.assertEqual(hooks.interpret({"type": "agent-turn-complete", "thread-id": "t"})["state"],
                         AgentState.DONE)                                   # Codex notify
        self.assertEqual(hooks.interpret({"hook_event_name": "BeforeTool", "session_id": "g",
                                          })["event"], "pretool")           # Gemini
        self.assertEqual(hooks.interpret({"hookEventName": "preToolUse", "sessionId": "c"})["event"],
                         "pretool")                                         # Copilot
        oc = hooks.interpret({"type": "permission.asked", "properties": {"sessionID": "o"}})
        self.assertEqual((oc["session_id"], oc["state"]), ("o", AgentState.WAITING))  # OpenCode

    def test_transcript_title(self):
        import json
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"type": "user", "message": "secret prompt"}) + "\n")
                fh.write(json.dumps({"type": "summary", "summary": "Old title"}) + "\n")
                fh.write("not json\n")
                fh.write(json.dumps({"type": "summary", "summary": "Fix  the\nbuild"}) + "\n")
                fh.write(json.dumps({"type": "assistant", "message": "x"}) + "\n")
            self.assertEqual(hooks.transcript_title(path), "Fix the build")   # newest
            self.assertEqual(hooks.transcript_title(os.path.join(tmp, "missing")), "")
        self.assertEqual(hooks.transcript_title(None), "")

    def test_copilot_with_the_event_on_the_command_line(self):
        # Copilot CLI's hook JSON may name neither the event nor a session.
        r = hooks.interpret({"cwd": "C:\\ws\\app", "toolName": "bash"}, event="preToolUse")
        self.assertEqual((r["session_id"], r["state"], r["event"]),
                         ("cwd:C:\\ws\\app", AgentState.WORKING, "pretool"))
        self.assertEqual(hooks.interpret({"cwd": "/w"}, event="agentStop")["state"],
                         AgentState.DONE)
        self.assertEqual(hooks.interpret({"cwd": "/w"}, event="errorOccurred")["state"],
                         AgentState.DONE)
        self.assertEqual(hooks.interpret({"cwd": "/w"}, event="sessionEnd")["state"], ENDED)
        # --event takes priority over a name in the payload.
        self.assertEqual(hooks.interpret({"session_id": "s", "hook_event_name": "Stop"},
                                         event="userPromptSubmitted")["state"],
                         AgentState.WORKING)
        self.assertIsNone(hooks.interpret({}, event="agentStop"))   # no session, no cwd

    def test_garbage(self):
        self.assertIsNone(hooks.interpret({"hook_event_name": "Stop"}))   # no session
        self.assertIsNone(hooks.interpret({"session_id": "a", "hook_event_name": "Whatever"}))
        self.assertIsNone(hooks.interpret([1, 2]))


class TitleTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_title("✳ Fix the build"),
                         ("claude-code", AgentState.DONE, "Fix the build"))
        self.assertEqual(parse_title("◐ Fix the build")[:2],
                         ("claude-code", AgentState.WORKING))
        self.assertEqual(parse_title("✳︎ qwen session")[0], "qwen")   # Qwen, not Claude
        self.assertEqual(parse_title("✋  Action Required (repo)")[:2],
                         ("gemini", AgentState.WAITING))
        self.assertEqual(parse_title("[ ! ] Action Required")[:2], ("codex", AgentState.WAITING))
        self.assertIsNone(parse_title("vim claude.md"))

    def test_parse_title_other_clis(self):
        W, I, B = AgentState.WAITING, AgentState.IDLE, AgentState.WORKING
        cases = {
            "\u2733\ufe0e Approve rm": ("qwen", W, "Approve rm"),
            "\u25d0\ufe0e Reading files": ("qwen", B, "Reading files"),
            "Qwen - polykybd" + " " * 60: ("qwen", I, "polykybd"),
            "⏲  Working… (repo)": ("gemini", B, "repo"),
            "Gemini CLI (repo)": ("gemini", I, "repo"),
            "● [ . ] Action Required": ("codex", W, ""),
            "OpenCode": ("opencode", I, ""),
            "OC | Fix the tests": ("opencode", I, "Fix the tests"),
            "GitHub Copilot": ("copilot", I, ""),
            "🤖 Refactor card": ("copilot", I, "Refactor card"),
            "Copilot: Refactor": ("copilot", I, "Refactor"),
            "Kimi Code": ("kimi", I, ""),
            "grok": ("grok", I, ""),
            "my session - grok": ("grok", I, "my session"),
            "⠋ - Thinking - my session - grok": ("grok", B, "my session"),
            "⚠ Action Required - my session - grok": ("grok", W, "my session"),
            "Vibe": ("vibe", I, ""),
            ">> Vibe": ("vibe", B, ""),
        }
        for title, want in cases.items():
            self.assertEqual(parse_title(title), want, title)
        for title in ("~/codex", "Vibe - Google Chrome", "man grok", "Qwen",
                      "OpenCode Docs - Firefox", "bash", "grok.py - Visual Studio Code"):
            self.assertIsNone(parse_title(title), title)
        self.assertIsNone(parse_title(""))

    def test_scanner_thread_starts_only_once_enabled(self):
        on = []
        scanner = TitleScanner(AgentRegistry(), log=None, lister=lambda: [],
                               enabled=lambda: bool(on))
        self.addCleanup(scanner.stop)
        scanner.start_if_enabled()
        self.assertIsNone(scanner._thread)
        on.append(True)
        scanner.start_if_enabled()
        self.assertIsNotNone(scanner._thread)
        first = scanner._thread
        scanner.start_if_enabled()
        self.assertIs(scanner._thread, first)

    def test_scanner_adds_and_drops(self):
        r = AgentRegistry()
        windows = [("1", "✳ topic"), ("2", "bash")]
        scanner = TitleScanner(r, log=None, lister=lambda: windows)
        scanner.scan_once()
        self.assertEqual([(a.session_id, a.window) for a in r.agents()], [("title:1", "1")])
        windows[:] = [("2", "bash")]
        scanner.scan_once()
        self.assertEqual(r.agents(), [])


DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"   # Hebrew and Arabic too


def setUpModule():
    # PolyCore sets the download hook; no test here may start a real download.
    from polyhost.services.agents import card
    card.MISSING_FONT_HOOK = None


class _FontCache:
    """font_downloader's cache in a temporary folder for one test, with stand-in
    files for the downloaded fallback fonts; card.fonts_changed() around it."""

    def __init__(self, test):
        from polyhost.services import font_downloader
        from polyhost.services.agents import card
        self.card = card
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        patch = mock.patch.object(font_downloader, "default_cache_dir", lambda: self.dir.name)
        patch.start()
        test.addCleanup(patch.stop)
        test.addCleanup(card.fonts_changed)
        test.addCleanup(card._REQUESTED.clear)
        test.addCleanup(card._MISSING.clear)
        card._REQUESTED.clear()
        card._MISSING.clear()
        card.fonts_changed()
        self.test = test

    def add(self, name, source):
        import shutil
        if not os.path.exists(source):
            self.test.skipTest(f"{source} is not installed")
        entry = next(e for e in self.card.FALLBACK_FONTS if e.name == name)
        spec = self.card.download_spec(entry)
        shutil.copy(source, os.path.join(self.dir.name, spec.filename))
        self.card.fonts_changed()


class CardTest(unittest.TestCase):
    def test_card_is_360_bytes_and_inside_the_panel(self):
        img = render_card("claude-code", "polykybd-docs", marks=None)
        self.assertEqual(img.shape, (40, 72))
        self.assertTrue(img.any())
        self.assertEqual(len(card_bytes(img)), 360)

    def test_extra_cards(self):
        for img in (render_dictation_card(), render_next_waiting_card(0),
                    render_next_waiting_card(3), render_next_waiting_card(250)):
            self.assertEqual(img.shape, (40, 72))
            self.assertTrue(img.any())
        self.assertFalse((render_next_waiting_card(0) == render_next_waiting_card(3)).all())

    def test_fit_text(self):
        self.assertEqual(fit_text("short"), "short")
        from polyhost.services.agents.card import _measure
        long = fit_text("a headline that is far too long for one key")
        self.assertTrue(long.endswith("."))
        # Measured as DRAWN (no anti-aliasing), which is wider than font.getbbox says.
        self.assertLessEqual(_measure(long)[2], 70)
        self.assertLessEqual(_measure(fit_text("polykybd-docs"))[2], 70)

    def test_shipped_agent_marks_load_without_network(self):
        from polyhost.services.agents.card import MARK_SHOWN, VendorMarks
        marks = VendorMarks()
        for vid in ("aider", "opencode", "qwen", "antigravity", "kimi", "grok"):
            mask = marks._load(vid, allow_network=False)
            self.assertIsNotNone(mask, vid)
            self.assertLessEqual(mask.shape[0], MARK_SHOWN)
            self.assertTrue(mask.any())

    def test_flow_fills_each_line_and_splits_at_any_letter(self):
        lines = flow("Fix the HID reconnect after resume", [46, 70, 70])
        self.assertEqual(lines[:3], ["Fix the", "HID recon", "nect after r"])
        widths = [46, 70, 70, 70]
        for k, line in enumerate(lines):
            self.assertLessEqual(card_mod._ink_width(line), widths[k])
            nxt = lines[k + 1][:1] if k + 1 < len(lines) else ""
            if nxt:                                       # the next letter did not fit
                self.assertGreater(card_mod._ink_width(line + nxt), widths[k])
        # Nothing lost, and no space at a line start or end.
        self.assertEqual("".join(lines).replace(" ", ""),
                         "Fix the HID reconnect after resume".replace(" ", ""))
        self.assertFalse(any(line != line.strip() for line in lines))

    def test_one_page_of_three_lines_cut_with_an_ellipsis(self):
        title = "Investigate the HIL failure in the split link soak on Windows"
        pages = paginate(title)
        self.assertEqual(len(pages), 1)
        self.assertEqual(len(pages[0]), card_mod.LINES)
        self.assertTrue(pages[0][-1].endswith("\u2026"))
        shown = "".join(pages[0]).rstrip("\u2026").replace(" ", "")
        self.assertTrue(title.replace(" ", "").startswith(shown))   # the start, in order
        self.assertEqual(paginate("Agent 1"), [["Agent 1"]])
        self.assertEqual(paginate("polykybd docs"), [["polykybd", "docs"]])   # no cut

    def test_a_cut_title_keeps_its_number_after_the_ellipsis(self):
        from polyhost.services.agents.card import ICON, ICON_CLEAR, state_icon
        icon = state_icon(AgentState.WAITING)
        title = "Investigate the HIL failure in the split link soak on Windows"
        pages = paginate(title, icon=icon, number=2)
        self.assertTrue(pages[0][-1].endswith("\u2026 2"), pages)
        self.assertLessEqual(card_mod._ink_width(pages[0][-1]), 72 - 1 - ICON - ICON_CLEAR)
        self.assertEqual(paginate("Fix build", number=2), [["Fix build 2"]])   # not cut
        self.assertEqual(paginate(title, icon=icon)[0][-1][-1], "\u2026")     # no number

    def test_pages_stop_at_the_limit_with_a_mark(self):
        pages = paginate("word " * 60)
        self.assertEqual(len(pages), card_mod.MAX_PAGES)
        self.assertTrue(pages[-1][-1].endswith("\u2026"))

    def test_a_cut_line_whose_ellipsis_does_not_fit_still_ends_with_it(self):
        from polyhost.services.agents.card import state_icon
        icon = state_icon(AgentState.DONE)
        # Line 3 full beside the icon: the ellipsis replaces letters, never '.'.
        for title in ("tests cloud relay join code coverage report",
                      "Windows Windows Windows Windows", "HID reconnect resume Windows",
                      "overlay cache eviction logic and more"):
            last = paginate(title, icon=icon)[0][-1]
            self.assertTrue(last.endswith("\u2026"), (title, last))
            self.assertFalse(last.rstrip("\u2026").endswith("."), (title, last))

    def test_no_mark_is_scaled(self):
        import numpy as np
        from polyhost.services.agents.card import MARK_SHOWN

        class Marks:
            def get(self, vid):
                return np.ones((MARK_SHOWN, 26), dtype=bool)    # a half-cut logo
        local = card_layout("x", "Investigate", Marks())
        self.assertEqual(local.mark.shape, (12, 26))
        # 12 rows sit beside line 1 only: line 1 is narrower, line 2 full width.
        self.assertEqual(local.pages[0], ["Investi", "gate"])

    def test_a_cloud_session_shows_a_browser_tab_in_place_of_the_logo(self):
        import numpy as np
        from polyhost.services.agents import icons

        class Marks:
            def get(self, vid):
                return np.ones((13, 29), dtype=bool)            # aider's wordmark
        tab = icons.browser_tab()
        self.assertEqual(tab.shape, (11, 20))
        self.assertTrue(tab[0].any() and tab[-1].any())         # no empty rows
        self.assertTrue(tab[:, 0].any() and tab[:, -1].any())   # no empty columns
        for vendor_id in ("aider", "codex", "unknown"):
            cloud = card_layout(vendor_id, "refactor", Marks(), cloud=True)
            self.assertTrue((cloud.mark == tab).all(), vendor_id)
        self.assertTrue((card_layout("x", "refactor", None, cloud=True).mark == tab).all())
        # Beside line 1 only, like a logo: line 2 is full width.
        layout = card_layout("aider", "refactor the overlay cache", Marks(), cloud=True)
        self.assertEqual(layout.pages[0][:2], ["refacto", "r the overla"])

    def test_korean_and_japanese_come_from_the_fallback_font(self):
        from polyhost.services.agents.card import _fallbacks, _font, _has, _runs
        self.assertTrue(_fallbacks(), "Galmuri11 not loaded")
        galmuri = _fallbacks()[0][0]
        for ch in "가힣あアン再接":
            self.assertFalse(_has(_font(), ch), ch)             # Aileron has none
            self.assertTrue(_has(galmuri, ch), ch)
        runs = _runs("HID 재연결 v1.2")
        self.assertEqual([(f is galmuri, part) for f, _dy, part in runs],
                         [(False, "HID "), (True, "재연결 "), (False, "v1.2")])  # a space stays

    def test_a_fallback_glyph_stands_no_higher_than_a_capital(self):
        from polyhost.services.agents.card import _measure
        cap_top = _measure("H")[1]
        for text in ("재", "再", "ア", "H재"):
            self.assertGreaterEqual(_measure(text)[1], cap_top, text)
        # Drawn on line 1 of a card without a mark: no ink is cut at the top edge,
        # so the glyph is drawn whole (its rows match the glyph alone).
        layout = card_layout("x", "재연결 버그", None)
        img = render_page(layout, 0)
        self.assertTrue(img[:13].any())
        self.assertFalse(img[0].all())

    def test_a_card_in_korean_draws_no_box(self):
        import numpy as np
        from PIL import Image
        from polyhost.services.agents.card import _draw, _draw_text, _font

        def drawn(text, fallback=True):
            img = Image.new("1", (72, 20))
            draw = _draw(img)
            if fallback:
                _draw_text(draw, (0, 0), text)
            else:
                draw.text((0, 0), text, font=_font(), fill=1)
            return np.array(img, dtype=bool)
        box = drawn("\U0010fffd", fallback=False)               # Aileron's .notdef
        self.assertFalse((drawn("가") == box).all())
        self.assertFalse((drawn("가") == drawn("\U0010fffd")).all())

    def test_a_letter_and_its_marks_are_never_split(self):
        from polyhost.services.agents.card import _clusters, _runs
        self.assertEqual(_clusters("रिले"), ["रि", "ले"])        # vowel signs stay
        self.assertEqual(_clusters("क्ल"), ["क्ल"])               # a conjunct stays
        self.assertEqual(_clusters("แก้ไข"), ["แ", "ก้", "ไ", "ข"])  # a Thai tone mark stays
        self.assertEqual(_clusters("e\u0301a"), ["e\u0301", "a"])  # a Latin accent stays
        self.assertEqual(_clusters("\u0e01\u0e33\u0e01"), ["\u0e01\u0e33", "\u0e01"])  # Sara Am
        # A mark goes into the run of its letter, whatever font has it.
        self.assertEqual([part for _f, _d, part in _runs("ab\u0301")], ["ab\u0301"])
        # A narrow line never starts with a mark or the second half of a conjunct.
        title = "क्लाउड रिले परीक्षण " * 3
        for widths in ([20], [33], [46, 70, 70]):
            for line in flow(title, widths):
                self.assertFalse(line and unicodedata.category(line[0]).startswith("M"),
                                 (widths, line))
                self.assertFalse(line.endswith("\u094d"), (widths, line))   # a virama
        cut = card_mod._cut_with_ellipsis("रिलेरिलेरिले", 20)
        self.assertTrue(cut.endswith("\u2026"))
        self.assertFalse(unicodedata.category(cut[0]).startswith("M"))
        self.assertNotIn("\u094d\u2026", cut)                  # no half conjunct

    def test_the_bundled_font_covers_european_korean_and_japanese(self):
        from polyhost.services.agents.card import _fallbacks, _font, _has
        bundled = [f for f, _dy, e in _fallbacks() if e.bundled]
        self.assertEqual(len(bundled), 1)
        fonts = [_font()] + bundled
        samples = {
            "German, French, Nordic": "ÄÖÜäöüßàâçéèêëîïôœùûÿåæøÅÆØ",
            "Polish, Czech, Hungarian": "ąćęłńśźżĄĆĘŁŃŚŹŻčďěňřšťůžČĎĚŇŘŠŤŮŽőűŐŰ",
            "Romanian, Turkish, Baltic, Maltese": "ăîșțĂÎȘȚğıİşĞŞėįųūģķļņċġħĊĠĦ",
            "Icelandic, Welsh, Sami": "ðþÐÞŵŷŋŧŊŦ",
            "Greek": "αβγδεζηθικλμνξοπρσςτυφχψωάέήίόύώΑΩΆΏ",
            "Cyrillic": "абвгдеёжзийклмнопрстуфхцчшщъыьэюяґєіїўђјљњћџѓѕќ",
            "Korean": "로그인테스트수정", "Japanese": "ログインテストを修正再接続",
        }
        for script, text in samples.items():
            for ch in text:
                self.assertTrue(any(_has(f, ch) for f in fonts), (script, ch))

    def test_every_other_script_has_a_font_to_download(self):
        from polyhost.services.agents.card import FALLBACK_FONTS, download_spec
        samples = {
            "Noto Sans Devanagari": "लॉगिनबगठीककरेंकैशसुधारेंक्लाउडरिलेपरीक्षण",
            "Noto Sans Thai": "แก้ไขข้อผิดพลาดการเข้าสู่ระบบปรับปรุงแคช",
            "Noto Sans Armenian": "ԱԲԳԴԵԶԷՕՖաբգդեզէօֆ",
            "Noto Sans Hebrew": "אבגדהוזחטיכךלמםנןסעפףצץקרשת",
            "Noto Sans Arabic": "ابتثجحخدذرزسشصضطظعغفقكلمنهويءأإآةىپچژگکیٹڈڑںھے",
            "WenQuanYi Zen Hei Mono (CJK)": "修复登录错误们这说时对过修復登入錯誤",
        }
        entries = {e.name: e for e in FALLBACK_FONTS}
        for name, text in samples.items():
            entry = entries[name]
            for ch in text:
                if unicodedata.category(ch).startswith("M"):
                    continue                      # drawn in its letter's run
                self.assertTrue(any(a <= ord(ch) <= b for a, b in entry.ranges), (name, ch))
            spec = download_spec(entry)           # in noto-fonts.yaml, or its own URL
            self.assertIsNotNone(spec, name)
            self.assertTrue(spec.url.startswith("https://"), name)
        self.assertTrue(entries["WenQuanYi Zen Hei Mono (CJK)"].url.startswith(
            "https://www.polykybd.org/fonts/agent-cards/"))
        # No font yet: Georgian (README "Not covered yet", added on demand).
        self.assertFalse(any(a <= ord("ა") <= b for e in FALLBACK_FONTS for a, b in e.ranges))

    def test_hebrew_and_arabic_read_right_to_left(self):
        from polyhost.services.agents.card import is_rtl
        self.assertTrue(is_rtl("תיקון באג"))
        self.assertTrue(is_rtl("  إصلاح v1.2"))
        self.assertTrue(is_rtl("2 إصلاح"))                     # a digit is not a letter
        self.assertFalse(is_rtl("Fix the עברית title"))
        self.assertFalse(is_rtl("修复登录"))
        self.assertFalse(is_rtl(""))

    def test_a_right_to_left_line_is_drawn_as_the_shaper_orders_it(self):
        import numpy as np
        from PIL import Image
        from polyhost.services.agents.card import _draw, _draw_text, _fallbacks, _runs
        from PIL import ImageFont
        _FontCache(self).add("Noto Sans Hebrew", DEJAVU)
        hebrew = next(f for f, _dy, e in _fallbacks() if e.name == "Noto Sans Hebrew")
        if hebrew.layout_engine != ImageFont.Layout.RAQM:
            self.skipTest("Pillow without raqm draws no right-to-left text")
        text = "תיקון באג"
        self.assertEqual(len(_runs(text)), 1)                 # one run, spaces included

        def drawn(fn):
            img = Image.new("1", (72, 20))
            fn(_draw(img))
            return np.array(img, dtype=bool)
        ours = drawn(lambda d: _draw_text(d, (0, 0), text))
        self.assertTrue(ours.any())
        # The same as the shaper draws the whole phrase right to left, at its dy.
        dy = dict((id(f), d) for f, d, _e in _fallbacks())[id(hebrew)]
        ascent = card_mod._font().getmetrics()[0]
        ref = drawn(lambda d: d.text((0, ascent + dy), text, font=hebrew, anchor="ls",
                                     fill=1, direction="rtl"))
        self.assertTrue((ours == ref).all())
        # A Latin word and a number in a right-to-left line: drawn without error, and
        # the Latin word left of the Hebrew one.
        mixed = drawn(lambda d: _draw_text(d, (0, 0), "בדיקה HID"))
        cols = mixed.any(axis=0).nonzero()[0]
        latin = drawn(lambda d: _draw_text(d, (0, 0), "HID"))
        self.assertTrue((mixed[:, :latin.any(axis=0).nonzero()[0].max() + 1] ==
                         latin[:, :latin.any(axis=0).nonzero()[0].max() + 1]).all())
        self.assertGreater(cols.max(), 40)

    def test_a_right_to_left_line_is_as_wide_as_measured(self):
        import numpy as np
        from PIL import Image, ImageFont
        from polyhost.services.agents.card import _draw, _draw_text, _fallbacks, _measure
        _FontCache(self).add("Noto Sans Hebrew", DEJAVU)
        hebrew = next(f for f, _dy, e in _fallbacks() if e.name == "Noto Sans Hebrew")
        if hebrew.layout_engine != ImageFont.Layout.RAQM:
            self.skipTest("Pillow without raqm draws no right-to-left text")

        def drawn(text):
            img = Image.new("1", (120, 20))
            _draw_text(_draw(img), (0, 0), text, rtl=True)
            return np.array(img, dtype=bool)
        for text in ("בדיקהHID", "בדיקה HID", "בדיקה 12"):
            cols = drawn(text).any(axis=0).nonzero()[0]
            self.assertLessEqual(cols.max(), _measure(text)[2] + 1, text)   # no extra space
        # No space in the title, none drawn: narrower than with a space.
        self.assertLess(drawn("בדיקהHID").any(axis=0).nonzero()[0].max(),
                        drawn("בדיקה HID").any(axis=0).nonzero()[0].max())

    def test_a_card_leaves_out_brackets(self):
        # Nested brackets in a right-to-left title would each need mirroring and
        # reverse order; the card has none (2026-11-18).
        from polyhost.services.agents.model import no_brackets
        self.assertEqual(no_brackets("([בדיקה])"), "בדיקה")
        self.assertEqual(no_brackets("fix(io) [wip] {a} <b>"), "fix io wip a b")
        self.assertEqual(no_brackets("\u300c\u30c6\u30b9\u30c8\u300d\uff08\u4fee\u6b63\uff09"),
                         "\u30c6\u30b9\u30c8 \u4fee\u6b63")
        self.assertEqual(no_brackets("\uff62\u30c6\u30b9\u30c8\uff63 \uff5fa\uff60"),
                         "\u30c6\u30b9\u30c8 a")
        self.assertEqual(no_brackets("\u00abFix\u00bb \u2018a\u2019 \u300ca\u300d"), "\u00abFix\u00bb \u2018a\u2019 a")
        self.assertEqual(no_brackets('Fix "HID" \u201ereconnect\u201c'),
                         'Fix "HID" \u201ereconnect\u201c')         # quotation marks stay
        shown = "".join(paginate("Fix (the) [HID] reconnect")[0])
        self.assertEqual(shown.replace(" ", ""), "FixtheHIDreconnect")

    def test_an_arabic_word_split_by_a_line_keeps_its_joined_forms(self):
        from polyhost.services.agents.card import _joins
        _FontCache(self).add("Noto Sans Arabic", DEJAVU)
        self.assertTrue(_joins("\u062e", "\u0637"))            # kha, tah
        self.assertTrue(_joins("\u0628\u064e", "\u0628"))       # a vowel mark in between
        self.assertFalse(_joins("\u0628", "\u0621"))           # hamza joins no letter
        self.assertFalse(_joins("\u0621", "\u0628"))
        self.assertFalse(_joins("\u0627", "\u0644"))           # alef joins no letter after it
        self.assertFalse(_joins("a", "\u0637"))
        # By the Unicode joining types, not a hand-picked list:
        self.assertFalse(_joins("\u0672", "\u0628"))     # alef with wavy hamza: right-joining
        self.assertTrue(_joins("\u0628", "\u0672"))
        self.assertTrue(_joins("\u0628\u061c", "\u0628"))   # ARABIC LETTER MARK is transparent
        self.assertTrue(_joins("\u0628", "\u064e\u0628"))
        self.assertTrue(_joins("\u0628", "\u0640"))     # tatweel joins both sides
        self.assertFalse(_joins("\u0628\u200c", "\u0628"))  # ZWNJ stops the join
        self.assertFalse(_joins("\u0628\u06dd", "\u0628"))  # END OF AYAH: Cf, but joining type U
        self.assertTrue(_joins("\u0628\u0897", "\u0628"))   # Unicode 16.0 mark, unknown to 15.1
        self.assertTrue(_joins("\u0628\u200d\u064e", "\u0628"))  # an explicit ZWJ joins at a wrap
        self.assertFalse(_joins("a\u200c", "\u0628"))
        self.assertFalse(_joins("\u0628", ""))
        lines = flow("\u062a\u0633\u062c\u064a\u0644" * 6, [30])
        self.assertGreater(len(lines), 1)
        for k, line in enumerate(lines[:-1]):
            if _joins(line.rstrip("\u200d")[-1], lines[k + 1].lstrip("\u200d")[:1]):
                self.assertTrue(line.endswith("\u200d"), line)
                self.assertTrue(lines[k + 1].startswith("\u200d"), lines[k + 1])
        self.assertEqual("".join(lines).replace("\u200d", ""),
                         "\u062a\u0633\u062c\u064a\u0644" * 6)

    def test_a_joiner_stays_in_the_run_of_the_letter_it_joins(self):
        from polyhost.services.agents.card import _runs
        _FontCache(self).add("Noto Sans Arabic", DEJAVU)
        for text in ("\u200d\u0628\u0628", "\u0628\u0628\u200d", "\u0628\u200c\u0628"):
            runs = _runs(text)
            self.assertEqual(len(runs), 1, (text, runs))
            self.assertEqual(runs[0][2], text)
        runs = _runs("HID \u200d\u0628")
        self.assertEqual(runs[-1][2], "\u200d\u0628")
        # A joiner before a space is not carried over it.
        self.assertEqual([r[2] for r in _runs("\u0628 \u200d \u0628")], ["\u0628 \u200d \u0628"])
        # After a space in the same font: the joiner stays before the letter.
        self.assertEqual([r[2] for r in _runs("\u0628 \u200d\u0628")], ["\u0628 \u200d\u0628"])
        self.assertEqual("".join(r[2] for r in _runs("\u200d")), "\u200d")

    def test_a_missing_bundled_font_is_left_out(self):
        from polyhost.services.agents import card
        missing = card.FallbackFont("missing.ttf.xz", 12, bundled=True)
        with mock.patch.object(card, "FALLBACK_FONTS", (missing,)), \
                mock.patch.object(card, "_FALLBACKS", None), \
                self.assertLogs("PolyHost", "WARNING"):
            self.assertEqual(card._fallbacks(), [])
            # The card still renders: the character is Aileron's box.
            self.assertTrue(render_page(card_layout("x", "재연결", None), 0).any())
        card.fonts_changed()

    def test_a_title_asks_once_for_the_font_it_needs_and_is_drawn_again(self):
        from polyhost.services.agents import card
        _FontCache(self)                                       # an empty cache
        asked = []
        with mock.patch.object(card, "MISSING_FONT_HOOK", lambda e: asked.append(e.name) or True):
            before = card.fonts_version()
            card.paginate("תיקון באג")
            card.paginate("בדיקה")                              # within RETRY_S: not again
            card.paginate("修复登录")                            # Galmuri has 修 and 登
            card.paginate("Prüfung")                            # bundled: nothing to download
            self.assertEqual(asked, ["Noto Sans Hebrew", "WenQuanYi Zen Hei Mono (CJK)"])
            with mock.patch.object(card, "RETRY_S", 0.0):
                card.paginate("בדיקה")
            self.assertEqual(asked[-1], "Noto Sans Hebrew")   # asked again after RETRY_S
            self.assertEqual(card.fonts_version(), before)
        # Downloads off (the hook says False): nothing is remembered, asked next time.
        card._REQUESTED.clear()
        card._MISSING.clear()
        refused = []
        with mock.patch.object(card, "MISSING_FONT_HOOK", lambda e: refused.append(e.name) and False):
            card.paginate("תיקון")
            first = len(refused)
            card.paginate("תיקון")
        self.assertGreater(first, 0)
        self.assertGreater(len(refused), first)                 # asked again
        self.assertEqual(set(refused), {"Noto Sans Hebrew"})

    def test_a_reload_forgets_what_the_old_fonts_had(self):
        # The glyph cache is keyed by id(font): a new font object can get the id of
        # a freed old one, and must not inherit its answers.
        from polyhost.services.agents import card
        _FontCache(self)
        card.paginate("Prüfung 재연결")                          # fills the cache
        old = {id(f) for f, _d, _e in card._fallbacks()}
        self.assertTrue(any(k[0] in old for k in card._HAS))
        card.fonts_changed()
        fresh = card._fallbacks()
        live = {id(f) for f, _d, _e in fresh} | {id(f) for f in card._FONTS.values()}
        self.assertTrue(all(k[0] in live for k in card._HAS), "a stale font id is cached")

    def test_a_downloaded_font_is_loaded_and_bumps_the_version(self):
        from polyhost.services.agents import card
        cache = _FontCache(self)
        before = card.fonts_version()
        self.assertNotIn("Noto Sans Hebrew", [e.name for _f, _d, e in card._fallbacks()])
        cache.add("Noto Sans Hebrew", DEJAVU)                   # fonts_changed() inside
        self.assertGreater(card.fonts_version(), before)
        self.assertIn("Noto Sans Hebrew", [e.name for _f, _d, e in card._fallbacks()])
        hebrew = [f for f, _d, e in card._fallbacks() if e.name == "Noto Sans Hebrew"][0]
        self.assertTrue(card._has(hebrew, "א"))

    def test_a_title_whose_font_is_not_there_still_renders(self):
        _FontCache(self)                                       # nothing downloaded
        layout = card_layout("x", "תיקון באג", None)
        self.assertEqual(layout.page_count, 1)
        self.assertTrue(render_page(layout, 0).any())

    def test_text_starts_right_of_the_mark(self):
        import numpy as np

        class Marks:
            def get(self, vid):
                return np.ones((16, 20), dtype=bool)
        layout = card_layout("x", "Fix the HID reconnect after resume on Windows", Marks())
        self.assertEqual(layout.page_count, 1)
        first = render_page(layout, 0)
        self.assertTrue(first[:16, :20].all())                # the mark, top left
        self.assertFalse(first[:16, 20].any())                # the 1 px gap
        self.assertTrue(first[:16, 21:].any())                # text right of it

    def test_the_state_icon_is_in_the_corner_with_a_cleared_margin(self):
        from polyhost.services.agents.card import ICON, ICON_CLEAR, _spans, state_icon
        import numpy as np
        self.assertIsNone(state_icon(AgentState.EMPTY))
        states = (AgentState.WORKING, AgentState.WAITING, AgentState.DONE,
                  AgentState.IDLE, AgentState.STALE)
        icons = [state_icon(st) for st in states]
        self.assertTrue(all(i is not None and i.shape == (ICON, ICON) and i.any()
                            for i in icons))
        self.assertEqual(len({i.tobytes() for i in icons}), len(states))   # all differ
        icon = icons[1]
        right = 72 - ICON - ICON_CLEAR
        # Only line 3 (rows 26..39) meets the icon (rows 28..39) and its margin.
        self.assertEqual(_spans(None, icon), [(1, 71), (1, 71), (1, right)])
        # Line 3 beside the icon is shorter: "comments" is cut there.
        self.assertEqual(paginate("Windows Windows comments", icon=icon),
                         [["Windows", "Windows", "comme\u2026"]])
        self.assertEqual(paginate("Windows Windows comments"),
                         [["Windows", "Windows", "comments"]])
        # The icon leaves line 1 alone.

        class Mark:
            def get(self, vid):
                return np.ones((16, 16), dtype=bool)
        self.assertEqual(card_layout("x", "firmware", Mark()).pages,
                         card_layout("x", "firmware", Mark(), AgentState.DONE).pages)
        # Drawn bottom right; nothing else in its margin.
        layout = card_layout("x", "Fix the HID reconnect after resume on Windows", None,
                             AgentState.WAITING)
        img = render_page(layout, 0)
        self.assertTrue((img[40 - ICON:, 72 - ICON:] == icon).all())
        self.assertFalse(img[40 - ICON - ICON_CLEAR:, right:72 - ICON].any())
        self.assertFalse(img[40 - ICON - ICON_CLEAR:40 - ICON, 72 - ICON:].any())

    @staticmethod
    def _cut_out(state):
        """The glyph cut out of a 12 px disc icon, after checking that the disc
        keeps at least 1 px around every cut pixel."""
        from polyhost.services.agents import icons
        from polyhost.services.agents.card import state_icon
        icon = state_icon(state)
        disc = icons._disc_12()
        assert icon.shape == (12, 12) and not (icon & ~disc).any()
        cut = disc & ~icon
        for y, x in zip(*cut.nonzero()):
            assert disc[y - 1:y + 2, x - 1:x + 2].all(), (state, y, x)
        return cut

    def test_the_12_px_check_is_cut_out_of_the_disc_with_2_px_strokes(self):
        check = self._cut_out(AgentState.DONE)
        rows = [r for r in range(12) if check[r].any()]
        self.assertGreaterEqual(len(rows), 6)
        for r in rows[:-1]:                                 # all but the tip
            self.assertGreaterEqual(len(check[r].nonzero()[0]), 2, r)
        cols = check.any(axis=0).nonzero()[0]
        self.assertGreaterEqual(cols.max() - cols.min() + 1, 8)   # 8 px wide

    def test_the_12_px_question_mark_is_cut_out_and_keeps_its_dot(self):
        q = self._cut_out(AgentState.STALE)
        rows = [r for r in range(12) if q[r].any()]
        gap = [r for r in range(rows[0], rows[-1]) if not q[r].any()]
        self.assertEqual(len(gap), 1)                          # stem, gap, dot
        dot = q[gap[0] + 1:]
        self.assertEqual(int(dot.sum()), 4)                    # a 2 x 2 dot
        self.assertEqual(sum(1 for r in dot if r.any()), 2)
        self.assertGreaterEqual(rows[-1] - rows[0] + 1, 8)     # 8 px tall

    def test_a_title_without_spaces_is_split_and_cut(self):
        from polyhost.services.agents.card import state_icon
        title = "a-" * 40                                     # no space anywhere
        pages = paginate(title, icon=state_icon(AgentState.WAITING))
        self.assertEqual(len(pages), 1)
        lines = pages[0]
        self.assertFalse(any(" " in line for line in lines))
        self.assertTrue(lines[-1].endswith("\u2026"))
        self.assertTrue(title.startswith("".join(lines).rstrip("\u2026").rstrip(".")))

    def test_the_cut_last_line_fits_beside_the_state_icon(self):
        from polyhost.services.agents.card import ICON, ICON_CLEAR, state_icon
        pages = paginate("firmware " * 40, icon=state_icon(AgentState.WAITING))
        self.assertEqual(len(pages), card_mod.MAX_PAGES)
        last = pages[-1][-1]
        self.assertTrue(last.endswith("\u2026"))
        self.assertLessEqual(card_mod._ink_width(last), 72 - 1 - ICON - ICON_CLEAR)

    def test_no_logo_yet_shows_the_short_name(self):
        layout = card_layout("claude-code", "polykybd-docs", None)
        self.assertIsNotNone(layout.mark)
        self.assertLessEqual(layout.mark.shape[0], 13)


class _FakeKeeb:
    """Records what the controller sends; events are injected by tests."""
    def __init__(self):
        self.cards, self.keys, self.events, self.newest = {}, [], [], 0
        self.pages = []

    def ai_upload_card(self, slot, data):
        self.cards[slot] = data
        return True, "ok"

    def ai_set_keys(self, states, esc, slots, page=None):
        self.keys.append((states, esc, slots))
        self.pages.append(page)
        return True, "ok"

    def ai_read_events(self, last_seq):
        newer = [e for e in self.events if e[0] > last_seq]
        return True, (self.newest, newer)

    def press(self, key):
        self.newest += 1
        self.events.append((self.newest, key))


class _NoMarks:
    version = 0

    def get(self, vid, box=24):
        return None


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.r = AgentRegistry()
        self.raised = []
        self.dictated = []
        from polyhost.device.overlay_cache import OverlayMRUCache
        self.cache = OverlayMRUCache(600)
        self.c = AgentKeysController(self.r, lambda: self.cache,
                                     raise_agent=lambda a: self.raised.append(a.session_id) or True,
                                     marks=_NoMarks(),
                                     dictate=lambda: self.dictated.append(1) or True)
        self.c._raise = lambda agent: self.c.raise_agent(agent)   # no thread in tests
        self.c._run_dictate = lambda: self.c.dictate()
        self.kb = _FakeKeeb()

    def _fill(self, n, state="working"):
        for i in range(n):
            self.r.report("codex", f"s{i:02d}", state)

    def test_sends_the_page_and_the_page_count(self):
        self._fill(12)
        self.c.sync(self.kb)
        self.assertEqual(self.kb.pages[-1], (0, 2, 0))
        self.kb.press(10)                                # Esc: next page
        self.c.sync(self.kb)
        self.assertEqual(self.kb.pages[-1], (1, 2, 0))

    def test_leaving_ai_mode_shows_page_one_again(self):
        self._fill(12)
        self.c.sync(self.kb)
        self.kb.press(10)
        self.c.sync(self.kb)
        self.assertEqual(self.c.page, 1)
        self.kb.press(13)                                # AI_EVENT_LEAVE
        self.c.sync(self.kb)
        self.assertEqual(self.c.page, 0)
        self.assertEqual(self.kb.pages[-1][0], 0)
        self.assertNotEqual((self.c.last_press or {}).get("key"), 13)   # not a key press

    def test_a_finish_on_another_page_increases_the_counter(self):
        self._fill(12)
        self.c.sync(self.kb)                             # the start: nothing counted
        self.r.report("codex", "s11", "done")            # on page 2, page 1 is shown
        self.c.sync(self.kb)
        self.assertEqual(self.kb.pages[-1][2], 1)
        self.r.report("codex", "s01", "done")            # on the shown page: the keyboard
        self.c.sync(self.kb)                             # sees that one itself
        self.assertEqual(self.kb.pages[-1][2], 1)
        self.r.report("codex", "s10", "waiting")         # not a finish
        self.c.sync(self.kb)
        self.assertEqual(self.kb.pages[-1][2], 1)

    def test_the_counter_wraps_without_returning_to_zero(self):
        self.c._done_elsewhere = 255
        self._fill(12)
        self.c.sync(self.kb)
        self.r.report("codex", "s11", "done")
        self.c.sync(self.kb)
        self.assertEqual(self.kb.pages[-1][2], 1)

    def test_paging_back_reuses_the_cards_already_uploaded(self):
        self._fill(12)
        self.c.sync(self.kb)
        uploads = len(self.kb.cards)
        writes = []
        real = self.kb.ai_upload_card
        self.kb.ai_upload_card = lambda slot, data: (writes.append(slot), real(slot, data))[1]
        self.kb.press(10)
        self.c.sync(self.kb)                             # page 2: its two cards are new
        self.assertEqual(len(writes), 2)
        self.kb.press(10)
        self.c.sync(self.kb)                             # page 1 again: nothing uploaded
        self.assertEqual(len(writes), 2)
        self.assertGreater(uploads, 0)

    def test_pushes_every_pass_cards_only_on_change(self):
        self.r.report("claude-code", "a", "working")
        self.c.sync(self.kb)
        # Slots borrowed from the empty cache: key 1, '-', '+' in that order.
        self.assertEqual(sorted(self.kb.cards), [0, 1, 2])
        states, flags, slots = self.kb.keys[-1]
        self.assertEqual(states[:2], [AgentState.WORKING, AgentState.EMPTY])
        self.assertEqual(slots[:2], [0, NO_SLOT])
        self.assertEqual(slots[10:], [1, 2])
        self.assertEqual(flags, 0x08)                    # extra cards only: one page, none waits
        self.kb.cards.clear()
        self.c.sync(self.kb)
        # The keys go out again (a keyboard that cleared them at USB suspend gets
        # them back); the cards do not, they did not change.
        self.assertEqual(len(self.kb.keys), 2)
        self.assertEqual(self.kb.keys[-1], self.kb.keys[0])
        self.assertEqual(self.kb.cards, {})
        self.r.report("claude-code", "a", "waiting")
        self.c.sync(self.kb)
        # The card gets the '!' state mark, and '+' shows the waiting count.
        self.assertEqual(sorted(self.kb.cards), [0, 2])
        self.assertEqual(self.kb.keys[-1][1], 0x08 | 0x04)

    def test_clear_keyboard_turns_every_key_off(self):
        self.r.report("claude-code", "a", "working")
        self.c.sync(self.kb)
        self.assertTrue(self.c.clear_keyboard(self.kb))
        states, flags, slots = self.kb.keys[-1]
        self.assertEqual((states, flags, slots),
                         ([AgentState.EMPTY] * 10, 0, [NO_SLOT] * 12))
        self.kb.cards.clear()
        self.c.sync(self.kb)                             # the next connect: all again
        self.assertEqual(sorted(self.kb.cards), [0, 1, 2])

    def test_reconnect_resends(self):
        self.r.report("codex", "a", "working")
        self.c.sync(self.kb)
        self.c.forget_device()
        kb2 = _FakeKeeb()
        self.c.sync(kb2)
        self.assertEqual(sorted(kb2.cards), [0, 1, 2])
        self.assertEqual(len(kb2.keys), 1)

    def test_press_raises_and_marks_seen(self):
        self.r.report("codex", "a", "done")
        self.c.sync(self.kb)                    # first read sets the baseline
        self.kb.press(0)
        self.c.note_console("ai ev 1 0\n")
        self.c.sync(self.kb)
        self.assertEqual(self.raised, ["a"])
        self.assertEqual(self.r.agents()[0].state, AgentState.IDLE)

    def test_a_press_that_finds_no_window_frees_a_detached_key(self):
        # The session ended with reason "other" and nothing reported since: a key
        # press finds no window, so the key is freed instead of staying for hours.
        self.c.raise_agent = lambda a: False
        # In this thread, so the assertions see the finished raise.
        self.c.raise_now = lambda a: AgentKeysController._raise(self.c, a)
        self.r.report("claude-code", "a", "working", pid=10)
        self.r.report("claude-code", "a", None, event="detach:other")
        self.c.sync(self.kb)
        self.kb.press(0)
        self.c.sync(self.kb)
        self.assertEqual(self.r.agents(), [])
        self.assertIn("key freed", self.c.last_press["result"])

    def test_a_press_that_finds_no_window_keeps_a_live_key(self):
        calls = []
        self.c.raise_agent = lambda a: calls.append(a.session_id) or False
        self.c.raise_now = lambda a: AgentKeysController._raise(self.c, a)
        self.r.report("claude-code", "a", "working", pid=10)
        self.r.report("claude-code", "a", None, event="detach:other")
        self.r.report("claude-code", "a", "working", pid=20)   # resumed: not detached
        self.c.sync(self.kb)
        self.kb.press(0)
        self.c.sync(self.kb)
        self.assertEqual(calls, ["a"])                          # the raise did run
        self.assertEqual(len(self.r.agents()), 1)

    def test_a_system_that_cannot_list_windows_keeps_a_detached_key(self):
        env = {k: v for k, v in os.environ.items() if k != "DISPLAY"}
        env["WAYLAND_DISPLAY"] = "wayland-0"
        self.c.raise_agent = raise_agent
        self.c.raise_now = lambda a: AgentKeysController._raise(self.c, a)
        self.r.report("claude-code", "a", "working", pid=10)
        self.r.report("claude-code", "a", None, event="detach:other")
        self.c.sync(self.kb)
        with mock.patch.dict(os.environ, env, clear=True):
            self.kb.press(0)
            self.c.sync(self.kb)
        self.assertEqual(len(self.r.agents()), 1)
        self.assertIn("Wayland", self.c.last_press["result"])

    def test_press_is_read_without_a_console_line_or_G(self):
        # In steady state the host polls GET_LANG, not GET_ID, so G does not move,
        # and the console line can be lost: the ring is read on every pass.
        self.r.report("codex", "a", "done")
        self.c.sync(self.kb)
        self.kb.press(0)
        self.c.sync(self.kb)
        self.assertEqual(self.raised, ["a"])

    def test_console_line_split_over_two_reads(self):
        self.c.sync(self.kb)
        self.c.note_console("x ai e")
        self.c.note_console("v 3 1\n")
        self.assertTrue(self.c._read_events)

    def test_last_press_says_what_happened(self):
        # The real _raise (it records the result), still without a thread.
        self.c._raise = lambda agent: AgentKeysController._raise(self.c, agent)
        self.r.report("codex", "a", "done")
        self.c.sync(self.kb)
        self.kb.press(4)                       # key 5: nobody there
        self.c.sync(self.kb)
        self.assertEqual(self.c.last_press["result"], "no agent on this key")
        self.kb.press(0)
        self.c.sync(self.kb)
        self.assertEqual(self.c.last_press["result"], "raised")
        self.assertIn("codex", self.c.last_press["agent"])

    def test_presses_before_the_first_read_are_ignored(self):
        self.r.report("codex", "a", "done")
        self.kb.press(0)
        self.c.sync(self.kb)
        self.assertEqual(self.raised, [])

    def test_pager(self):
        for i in range(11):
            self.r.report("claude-code", f"s{i}", "working")
        self.c.sync(self.kb)
        self.kb.press(PAGER_KEY)
        self.c.note_state_generation(5)
        self.c.sync(self.kb)
        self.assertEqual(self.c.page, 1)
        states = self.kb.keys[-1][0]
        self.assertEqual(states[:2], [AgentState.WORKING, AgentState.EMPTY])
        self.kb.press(PAGER_KEY)
        self.c.note_state_generation(6)
        self.c.sync(self.kb)
        self.assertEqual(self.c.page, 0)

    def test_esc_attention_for_a_waiting_agent_on_another_page(self):
        for i in range(11):
            self.r.report("claude-code", f"s{i}", "working")
        self.r.report("claude-code", "s10", "waiting")
        self.c.sync(self.kb)
        self.assertEqual(self.kb.keys[-1][1], 0x01 | 0x02 | 0x04 | 0x08)

    def test_more_pages_flag_only_with_a_second_page(self):
        for i in range(10):
            self.r.report("claude-code", f"s{i}", "working")
        self.c.sync(self.kb)
        self.assertFalse(self.kb.keys[-1][1] & 0x02)
        self.r.report("claude-code", "s10", "working")
        self.c.sync(self.kb)
        self.assertTrue(self.kb.keys[-1][1] & 0x02)

    def test_plus_cycles_the_waiting_agents_across_pages(self):
        for i in range(12):
            self.r.report("claude-code", f"s{i}", "working")
        for sid in ("s3", "s11"):
            self.r.report("claude-code", sid, "waiting")
        self.c.sync(self.kb)
        for expected_page, expected in ((0, "s3"), (1, "s11")):
            self.kb.press(NEXT_WAITING_KEY)
            self.c.note_console("ai ev")
            self.c.sync(self.kb)
            self.assertEqual(self.raised[-1], expected)
            self.assertEqual(self.c.page, expected_page)
        # Each raised agent is seen, as a number key's press makes it: no one waits now.
        self.assertEqual(self.r.waiting(), [])
        self.kb.press(NEXT_WAITING_KEY)
        self.c.note_console("ai ev")
        self.c.sync(self.kb)
        self.assertEqual(self.raised, ["s3", "s11"])

    def test_minus_dictates(self):
        self.c.sync(self.kb)
        self.kb.press(DICTATION_KEY)
        self.c.note_console("ai ev")
        self.c.sync(self.kb)
        self.assertEqual(self.dictated, [1])

    def test_a_switch_evicts_a_card_and_the_next_pass_uploads_it_again(self):
        self.r.report("codex", "a", "working")
        self.c.sync(self.kb)
        first = self.kb.keys[-1][2][0]
        self.cache.forget_slot(first)            # what an eviction leaves behind
        self.kb.cards.clear()
        self.c.sync(self.kb)
        again = self.kb.keys[-1][2][0]
        self.assertIn(again, self.kb.cards)       # uploaded into its new slot
        self.assertEqual(self.cache.holds(("agentcard", "codex", "a")), again)

    def test_an_evicted_card_given_the_SAME_slot_again_is_uploaded_again(self):
        self.r.report("codex", "a", "working")
        self.c.sync(self.kb)
        first = self.kb.keys[-1][2][0]
        self.cache.forget_slot(first)            # an app image may now be in it
        self.kb.cards.clear()
        allocate = self.cache.allocate_aside
        self.cache.allocate_aside = lambda key: (allocate(key), first)[1]
        self.c.sync(self.kb)
        self.assertEqual(self.kb.keys[-1][2][0], first)
        self.assertIn(first, self.kb.cards)       # not skipped on the old record

    def test_a_long_title_is_one_page_with_its_subject_words(self):
        self.r.report("codex", "a", "working",
                      headline="Fix the HID reconnect after resume on Windows")
        self.c.sync(self.kb)
        agent = self.r.agents()[0]
        self.assertEqual(agent.card_text, "Fix HID reconnect resume Windows")
        layout = self.c._layout(agent, self.c.marks.version)
        self.assertEqual(layout.page_count, 1)
        sent = self.kb.cards[self.kb.keys[-1][2][0]]
        self.assertEqual(sent, card_bytes(render_page(layout, 0)))
        # Uploaded once: later passes send the same slot and no card.
        slot = self.kb.keys[-1][2][0]
        self.kb.cards.clear()
        for _ in range(4):
            self.c.sync(self.kb)
            self.assertEqual(self.kb.keys[-1][2][0], slot)
        self.assertEqual(self.kb.cards, {})

    def test_a_missing_font_is_asked_again_without_drawing_the_card_again(self):
        from polyhost.services.agents import card
        _FontCache(self)
        allow = [False]
        asked = []

        def hook(entry):
            asked.append(entry.name)
            return allow[0]
        with mock.patch.object(card, "MISSING_FONT_HOOK", hook):
            self.r.report("codex", "a", "working", headline="תיקון באג")
            self.c.sync(self.kb)                               # drawn; downloads off
            first = len(asked)
            self.assertGreater(first, 0)
            self.kb.cards.clear()
            self.c.sync(self.kb)                               # not drawn again ...
            self.assertEqual(self.kb.cards, {})
            self.assertGreater(len(asked), first)              # ... but asked again
            allow[0] = True                                    # downloads turned on
            self.c.sync(self.kb)
            n = len(asked)
            self.c.sync(self.kb)                               # started: not asked again
            self.assertEqual(len(asked), n)
        self.assertEqual(set(asked), {"Noto Sans Hebrew"})

    def test_a_card_is_drawn_again_when_a_font_was_downloaded(self):
        from polyhost.services.agents import card
        self.r.report("codex", "a", "working", headline="תיקון באג")
        self.c.sync(self.kb)
        self.kb.cards.clear()
        self.c.sync(self.kb)
        self.assertEqual(self.kb.cards, {})                    # nothing changed
        card.fonts_changed()                                   # a font arrived
        self.addCleanup(card.fonts_changed)
        self.c.sync(self.kb)
        self.assertEqual(len(self.kb.cards), 1)                # the card is sent again

    def test_a_state_change_uploads_the_page_shown(self):
        self.r.report("codex", "a", "working", headline="Fix the build")
        self.c.sync(self.kb)
        self.kb.cards.clear()
        self.c.sync(self.kb)
        self.assertEqual(self.kb.cards, {})              # nothing changed
        self.r.report("codex", "a", "idle")              # the icon changes
        self.c.sync(self.kb)
        self.assertEqual(len(self.kb.cards), 1)
        self.assertEqual(self.kb.keys[-1][0][0], AgentState.IDLE)

    def test_a_mark_fetched_while_the_layout_is_built_redraws_the_card(self):
        class Racing:
            version = 0

            def get(self, vid):
                if Racing.version == 0:
                    Racing.version = 1        # the fetch finishes during the layout
                return None                   # this layout uses the short name
        self.c.marks = Racing()
        self.r.report("codex", "a", "working", headline="Fix the build")
        self.c.sync(self.kb)
        self.kb.cards.clear()
        self.c.sync(self.kb)
        # Drawn with version 0, so version 1 draws it again.
        self.assertEqual(len(self.kb.cards), 1)

    def test_a_cloud_session_gets_the_browser_tab_on_its_card(self):
        self.r.report("codex", "remote", "working", headline="Fix the build", machine="cloud")
        self.c.sync(self.kb)
        sent = self.kb.cards[self.kb.keys[-1][2][0]]

        def drawn(cloud):
            return card_bytes(render_page(card_layout("codex", "Fix build", self.c.marks,
                                                      AgentState.WORKING, cloud), 0))
        self.assertEqual(sent, drawn(True))
        self.assertNotEqual(sent, drawn(False))

    def test_a_full_pool_shows_no_card_rather_than_evict_the_shown_app(self):
        from polyhost.device.overlay_cache import OverlayMRUCache
        self.cache = OverlayMRUCache(3)
        with self.cache.batch():
            for k in range(3):
                self.cache.get_or_allocate(("app.png", 0, k))   # one switch fills it
        self.r.report("codex", "a", "working")
        self.c.sync(self.kb)
        self.assertEqual(self.kb.keys[-1][2][0], NO_SLOT)
        self.assertFalse(self.kb.keys[-1][1] & 0x08)             # no extra cards either
        self.assertEqual(self.kb.cards, {})


def _pynput_usable():
    """pynput picks a backend at import and raises without a display (X11)."""
    try:
        from pynput import keyboard  # noqa: F401  (import is the check)
        return True
    except Exception:  # noqa: BLE001 - any backend failure means "not here"
        return False


class DictationTest(unittest.TestCase):
    def test_shortcut_choice(self):
        self.assertEqual(dictation.shortcut_for("", "win32"), "<cmd>+h")
        self.assertEqual(dictation.shortcut_for("", "darwin"), "")
        self.assertEqual(dictation.shortcut_for("", "linux"), "")
        self.assertEqual(dictation.shortcut_for(" <ctrl>+<alt>+d ", "linux"), "<ctrl>+<alt>+d")

    @unittest.skipUnless(_pynput_usable(), "pynput needs a display (run under xvfb-run)")
    def test_send_presses_and_releases_in_order(self):
        events = []

        class _Ctl:
            def press(self, k):
                events.append(("p", str(k)))

            def release(self, k):
                events.append(("r", str(k)))

        self.assertTrue(dictation.send_shortcut("<ctrl>+<alt>+d", controller=_Ctl(), delay_s=0))
        self.assertEqual([e[0] for e in events], ["p", "p", "p", "r", "r", "r"])
        self.assertEqual(events[0][1], events[-1][1])     # first pressed, last released
        self.assertFalse(dictation.send_shortcut("", controller=_Ctl(), delay_s=0))
        self.assertFalse(dictation.send_shortcut("<nosuchkey>+x", controller=_Ctl(), delay_s=0))


class _Win:
    def __init__(self, handle, pid, title):
        self.handle, self.pid, self.title, self.active = handle, pid, title, False

    def getHandle(self):
        return self.handle

    def getPID(self):
        return self.pid

    def activate(self):
        self.active = True


class RaiserTest(unittest.TestCase):
    def test_by_window_then_pid_then_title(self):
        r = AgentRegistry()
        wins = [_Win("1", 10, "bash"), _Win("2", 4242, "zsh"), _Win("3", 11, "repo - Code")]
        r.report("x", "a", "done", window="1", source="hook")
        self.assertTrue(raise_agent(r.agents()[0], windows=wins))
        self.assertTrue(wins[0].active)
        r.report("x", "b", "done", pid=4242)
        self.assertTrue(raise_agent(r.agents()[1], windows=wins))
        self.assertTrue(wins[1].active)
        r.report("x", "c", "done", headline="repo")
        self.assertTrue(raise_agent(r.agents()[2], windows=wins))
        self.assertTrue(wins[2].active)
        r.report("x", "d", "done", headline="nowhere")
        self.assertFalse(raise_agent(r.agents()[3], windows=wins))

    def test_shows_agent_for_the_window_in_front(self):
        import os
        from polyhost.services.agents.raiser import shows_agent
        r = AgentRegistry()
        r.report("claude-code", "w", "waiting", window="77")
        r.report("claude-code", "p", "waiting", pid=os.getpid(), cwd="/ws/qmk_firmware")
        r.report("claude-code", "f", "waiting", machine="laptop", window="77")
        by = {a.session_id: a for a in r.agents()}
        self.assertTrue(shows_agent(by["w"], handle="77"))
        self.assertFalse(shows_agent(by["w"], handle="78"))
        # The process owns the window; with several windows the title names the folder.
        self.assertTrue(shows_agent(by["p"], pid=os.getpid(), title="qmk_firmware - Code"))
        self.assertFalse(shows_agent(by["p"], pid=os.getpid(), title="other - Code"))
        self.assertFalse(shows_agent(by["p"], pid=1, title="qmk_firmware - Code"))
        # An agent on a forwarder's computer is never this computer's window.
        self.assertFalse(shows_agent(by["f"], handle="77"))

    def test_shows_agent_for_a_cloud_session_in_its_tab(self):
        from polyhost.services.agents.raiser import shows_agent
        url = "https://claude.ai/code/session_01abc"
        r = AgentRegistry()
        r.report("claude-code", "c" * 32, "waiting", machine="cloud", url=url,
                 headline="Polykybd debug keyboard")
        agent = r.agents()[0]
        self.assertTrue(shows_agent(agent, url=url))
        self.assertTrue(shows_agent(agent, title="Polykybd debug keyboard - Claude - Chrome",
                                    browser=True))
        # The Claude app's window (title "Claude") and other tabs are not the session.
        self.assertFalse(shows_agent(agent, title="Claude"))
        self.assertFalse(shows_agent(agent, url="https://claude.ai/code/session_02xyz",
                                     title="Something else - Chrome", browser=True))
        self.assertFalse(shows_agent(agent, title="Polykybd debug keyboard - notes.md"))
        # A tab whose address is another session's never counts, whatever its title.
        self.assertFalse(shows_agent(agent, url="https://claude.ai/code/session_02xyz",
                                     title="Polykybd debug keyboard - Chrome", browser=True))

    def test_shows_agent_tries_the_session_title_beside_a_label(self):
        from polyhost.services.agents.raiser import shows_agent
        r = AgentRegistry()
        r.report("claude-code", "c" * 32, "waiting", machine="cloud",
                 url="https://claude.ai/code/session_01abc", headline="Fix the relay")
        r.label("claude-code", "c" * 32, "relay")
        agent = r.agents()[0]
        self.assertTrue(shows_agent(agent, title="Fix the relay - Claude - Chrome", browser=True))
        self.assertTrue(shows_agent(agent, title="my relay notes - Chrome", browser=True))

    def test_one_process_with_several_windows_prefers_the_agents_folder(self):
        # VS Code: one main process owns every window; the folder picks the window.
        import os
        r = AgentRegistry()
        r.report("claude-code", "s", "working", cwd="C:\\ws\\qmk_firmware", pid=os.getpid())
        wins = [_Win("1", os.getpid(), "README.md - PolyKybdHost - Visual Studio Code"),
                _Win("2", os.getpid(), "config.h - qmk_firmware - Visual Studio Code")]
        self.assertTrue(raise_agent(r.agents()[0], windows=wins))
        self.assertTrue(wins[1].active)
        self.assertFalse(wins[0].active)

    def test_a_numbered_agent_is_found_by_its_title_without_the_number(self):
        # Their cards both show "Fix login bug", so they are numbered; a window
        # title shows the session's own title, without the number.
        import os
        from polyhost.services.agents.remote import RemoteAgent, agent_payload
        r = AgentRegistry()
        r.report("claude-code", "a", "working", headline="Fix the login bug", pid=os.getpid())
        r.report("claude-code", "b", "working", headline="Fix login bug", pid=os.getpid())
        a, b = r.agents()
        self.assertEqual((a.dup_number, b.dup_number), (1, 2))
        self.assertEqual(a.display_headline, "Fix the login bug 1")
        wins = [_Win("1", os.getpid(), "\u2733 Fix login bug"),
                _Win("2", os.getpid(), "\u2733 Fix the login bug")]
        self.assertTrue(raise_agent(a, windows=wins))
        self.assertTrue(wins[1].active)
        self.assertFalse(wins[0].active)
        # A forwarder gets the title without the number too.
        self.assertEqual(agent_payload(a)["headline"], "Fix the login bug")
        remote = RemoteAgent.from_payload(agent_payload(a))
        wins[1].active = False
        self.assertTrue(raise_agent(remote, windows=wins))
        self.assertTrue(wins[1].active)

    def test_by_the_vendors_own_title(self):
        # Windows Terminal is not an ancestor of the agent's process, so the window is
        # found by Claude Code's own title; the one naming the headline first.
        r = AgentRegistry()
        r.report("claude-code", "s", "waiting", cwd="/w/qmk_firmware", pid=99999)
        wins = [_Win("1", 1, "bash"), _Win("2", 2, "\u2733 polykybd docs"),
                _Win("3", 3, "\u2733 qmk_firmware build")]
        self.assertTrue(raise_agent(r.agents()[0], windows=wins))
        self.assertTrue(wins[2].active)
        r.report("claude-code", "t", "waiting", cwd="/w/elsewhere")
        wins = [_Win("2", 2, "\u25d0 something")]
        self.assertTrue(raise_agent(r.agents()[1], windows=wins))
        self.assertTrue(wins[0].active)


if __name__ == "__main__":
    unittest.main()
