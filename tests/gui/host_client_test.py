"""GUI integration harness for the PolyHost tray app (H4a).

⚠️ `PolyHost` imports `pynput` (needs an X server) and allows one instance per
process, so each construction runs in a subprocess (entrypoints at the bottom,
Qt platform `offscreen`). Skipped without a display; run under xvfb:

xvfb-run -a .venv/bin/python -m unittest tests.gui.host_client_test

Covers default (in-process) mode and client mode (`--connect`, a `RemoteCore`
over the control socket).
"""
import json
import os
import subprocess
import sys
import unittest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _run_smoke(mode):
    env = dict(os.environ)
    env["PYTHONPATH"] = _REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
    env["QT_QPA_PLATFORM"] = "offscreen"
    return subprocess.run([sys.executable, os.path.abspath(__file__), mode],
                          capture_output=True, text=True, env=env, timeout=120)


def _grab(stdout, key):
    """The value of a `KEY value` line printed by a smoke subprocess."""
    for line in stdout.splitlines():
        if line.startswith(key + " "):
            return line[len(key) + 1:]
    raise AssertionError(f"{key} not printed by the smoke run:\n{stdout}")


@unittest.skipUnless(os.environ.get("DISPLAY"),
                     "GUI harness needs an X display — run under xvfb-run")
class TestPolyHostModes(unittest.TestCase):

    def test_default_mode_constructs(self):
        proc = _run_smoke("default")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("SMOKE OK", proc.stdout)
        self.assertIn("CORE_TYPE PolyCore", proc.stdout)
        self.assertIn("DAEMON_QUIT_ACTION absent", proc.stdout)
        # Switch to Forwarder… (services/start_mode.py): under Maintenance, and it asks,
        # sets the setting, then restarts; declining or a failed save changes nothing.
        self.assertIn("SWITCH_ITEM True Switch to Forwarder…", proc.stdout)
        self.assertIn("PAIR_ITEM True True Pair a Forwarder… True", proc.stdout)
        scenarios = json.loads(_grab(proc.stdout, "SWITCH_SCENARIOS"))
        self.assertEqual(scenarios["yes"]["calls"], [[True, "Switch to Forwarder"]])
        self.assertEqual((scenarios["yes"]["restart"], scenarios["yes"]["quit"]), (True, 1))
        # The relaunch must not repeat --connect (with its endpoint) or --no-forwarder,
        # which would start a keyboard client again. Other options stay.
        self.assertEqual(scenarios["yes"]["relaunch_args"], ["--dev"])
        self.assertEqual(scenarios["no"]["calls"], [])
        self.assertEqual((scenarios["no"]["restart"], scenarios["no"]["quit"]), (False, 0))
        self.assertEqual((scenarios["not_saved"]["restart"], scenarios["not_saved"]["quit"],
                          scenarios["not_saved"]["warned"]), (False, 0, 1))
        self.assertIn("SUPPORT_ACTION absent", proc.stdout)
        self.assertIn("ABOUT_OK True", proc.stdout)

    def test_normal_menu_is_the_simplified_structure(self):
        """The default tray shows only what normal operation needs: no Developer
        submenu and no diagnostic entries."""
        proc = _run_smoke("default")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        top = _grab(proc.stdout, "TOPLEVEL")
        self.assertEqual(
            top.split("|"),
            ["Waiting for PolyKybd...", "Pause", "AI Agents",
             "Configure Keymap", "Custom languages…", "Tutorials…",
             "Updates", "Maintenance",
             "Integrations\u2026", "Settings...", "Help && About", "Quit"])
        # The flat command dump is gone, and so is the demo overlay sender.
        self.assertNotIn("All PolyKybd Commands", top)
        self.assertNotIn("Send Shortcut Overlay", top)
        self.assertNotIn("Developer", top)
        # About + the log file moved into Help & About and are still reachable.
        self.assertIn("ABOUT_UNDER Help && About True True", proc.stdout)
        # "Collect logs..." stays clickable while disconnected: it reads files, and
        # that is when it is most needed.
        self.assertIn("COLLECT_LOGS True True", proc.stdout)
        # The row must actually open the dialog, and a second click must reuse it.
        self.assertIn("COLLECT_LOGS_DIALOG True LogBundleDialog", proc.stdout)
        self.assertIn("COLLECT_LOGS_REUSED True", proc.stdout)
        # The guided "Report a Problem..." row beside it.
        self.assertIn("REPORT_PROBLEM True True", proc.stdout)
        self.assertIn("REPORT_PROBLEM_DIALOG True ReportProblemDialog", proc.stdout)
        self.assertIn("REPORT_PROBLEM_GATED True", proc.stdout)
        self.assertIn("REPORT_PROBLEM_REDACTS True", proc.stdout)
        self.assertIn("REPORT_PROBLEM_REUSED True", proc.stdout)
        # The newer-firmware row must not clutter the normal menu.
        self.assertIn("NEWER_FW_ROW False", proc.stdout)

    def test_update_is_visible_without_a_balloon(self):
        """macOS never delivers `showMessage` (see `gui/tray_notify`): the dialog
        opens by itself once per version, and the top-level row names the version."""
        proc = _run_smoke("default")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertEqual(_grab(proc.stdout, "FALLBACK_PROMPTS"), "9.9.9")
        self.assertEqual(_grab(proc.stdout, "UPDATES_ROW"),
                         "Updates \u2014 host v9.9.9 available")
        self.assertEqual(_grab(proc.stdout, "UPDATES_TIP"),
                         "PolyKybd \u2014 host v9.9.9 available")
        # The tooltip has two writers; the flash borrows it and gives it back.
        # A bare setToolTip("") at the end of the flash used to wipe the marker.
        self.assertEqual(_grab(proc.stdout, "TIP_FLASHING"),
                         "PolyKybd \u2014 updating font pack (42%)")
        self.assertEqual(_grab(proc.stdout, "TIP_AFTER_FLASH"),
                         "PolyKybd \u2014 host v9.9.9 available")
        # A warning's expiry restores IconStateManager's stored tooltip, which must be
        # the marker.
        self.assertEqual(_grab(proc.stdout, "TIP_WARNING"), "something went wrong")
        self.assertEqual(_grab(proc.stdout, "TIP_AFTER_WARNING"),
                         "PolyKybd \u2014 host v9.9.9 available")
        # The firmware dialog must not stack on top of the open host one.
        self.assertEqual(_grab(proc.stdout, "PROMPT_ORDER"),
                         "host-open:9.9.9,host-close:9.9.9,fw:8.8.8")
        # Accepting the host update drops the queued firmware prompt; the release
        # stays on the Updates row.
        self.assertEqual(_grab(proc.stdout, "PROMPT_ORDER_ACCEPTED"), "host:9.9.9")
        self.assertEqual(_grab(proc.stdout, "QUEUE_DRAINED"), "True")
        # A manual check is the same hazard through a different door.
        self.assertEqual(_grab(proc.stdout, "MANUAL_PROMPT_ORDER"),
                         "host-open:9.9.9,host-close:9.9.9,fw:8.8.8")

    def test_a_withdrawn_release_stops_being_advertised(self):
        """A successful check that finds nothing drops the earlier release (its URL
        would 404); a check error does not."""
        proc = _run_smoke("default")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertEqual(_grab(proc.stdout, "CHECK_STARTED"), "True")
        self.assertEqual(_grab(proc.stdout, "PENDING_AFTER_WITHDRAWN"), "True")
        self.assertEqual(_grab(proc.stdout, "PENDING_FW_AFTER_WITHDRAWN"), "True")
        self.assertEqual(_grab(proc.stdout, "ROW_AFTER_WITHDRAWN"), "Updates")
        tip = _grab(proc.stdout, "TIP_AFTER_WITHDRAWN")
        self.assertTrue(tip.startswith("PolyKybdHost "), tip)
        self.assertNotIn("available", tip)
        self.assertEqual(_grab(proc.stdout, "PENDING_AFTER_ERROR"), "True")
        self.assertEqual(_grab(proc.stdout, "ROW_AFTER_ERROR"),
                         "Updates \u2014 host v9.9.9 available")

    def test_developer_mode_only_adds_a_submenu(self):
        """Developer mode must ADD, never rearrange — muscle memory has to survive
        the toggle, so the normal rows stay identical and in the same order."""
        normal = _grab(_run_smoke("default").stdout, "TOPLEVEL").split("|")
        proc = _run_smoke("developer")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        dev_top = _grab(proc.stdout, "TOPLEVEL").split("|")
        self.assertIn("Developer", dev_top)
        self.assertEqual([r for r in dev_top if r != "Developer"], normal)
        # And it carries the diagnostic half that left the normal menu.
        subs = _grab(proc.stdout, "DEV_SUBMENUS").split("|")
        for expected in ("Overlays", "Font Pack", "Firmware", "Idle"):
            self.assertIn(expected, subs)

    def test_forwarder_can_collect_logs_and_report(self):
        """The forwarder runs on another machine, so its logs never reach a host
        bundle; it has its own entries, labelled with the machine."""
        proc = _run_smoke("forwarder")
        if "SMOKE SKIP" in proc.stdout:
            self.skipTest("pywinctl not installed — forwarder cannot be imported")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        # Both live under Help & About now, the same group the tray app puts
        # them in — the whole point of the restructure.
        help_rows = _grab(proc.stdout, "FWD_HELP").split("|")
        self.assertIn("Report a Problem...", help_rows)
        self.assertIn("Collect logs...", help_rows)
        # A forwarder report must not read like one from the keyboard machine.
        self.assertIn("FWD_DIAG_MODE True", proc.stdout)
        self.assertIn("FWD_DIALOGS ReportProblemDialog LogBundleDialog", proc.stdout)
        self.assertIn("FWD_REUSED True", proc.stdout)

    def test_forwarder_menu_follows_the_tray_app_shape(self):
        """The forwarder tray has no device group, but shared rows sit in the same
        place and read the same way as the tray app's."""
        proc = _run_smoke("forwarder")
        if "SMOKE SKIP" in proc.stdout:
            self.skipTest("pywinctl not installed — forwarder cannot be imported")
        rows = _grab(proc.stdout, "FWD_MENU").split("|")
        self.assertEqual(rows[1], "Pause")
        self.assertEqual(rows[-1], "Quit")
        for expected in ("Updates", "Integrations\u2026", "Settings...", "Help && About"):
            self.assertIn(expected, rows)
        # The same Updates submenu as the tray app. The terminal and editor
        # setup moved to Integrations, as in the tray app.
        self.assertEqual(_grab(proc.stdout, "FWD_UPDATES").split("|"),
                         ["Check for host update\u2026"])
        self.assertLess(rows.index("Integrations\u2026"), rows.index("Settings..."))
        self.assertNotIn("Set Up Agent Hooks", rows)
        self.assertNotIn("Check for host update\u2026", rows)
        # The status row leads, and it names the target rather than the app.
        self.assertTrue(rows[0].endswith("192.168.1.50"), rows[0])
        self.assertIn("FWD_ICON_PREFIX f", proc.stdout)

    def test_forwarder_pause_stops_reporting_and_greys_the_icon(self):
        """Pause is the privacy switch, and must survive a resume: the window dedupe
        would swallow the first report after resuming."""
        proc = _run_smoke("forwarder")
        if "SMOKE SKIP" in proc.stdout:
            self.skipTest("pywinctl not installed — forwarder cannot be imported")
        self.assertIn("FWD_PAUSED Forwarding paused | Resume | sent=0", proc.stdout)
        self.assertIn("FWD_RESUMED_CLEARS_DEDUPE True", proc.stdout)
        # One tick with no window sends nothing, nor does the same window
        # coming back; a loss that outlasts the accept delay is sent.
        self.assertIn("FWD_BLIP blip=0 back=0 lasting=(0, '', '')", proc.stdout)
        # The mark tracks whether reports are LANDING, not whether the process
        # is up — it used to be set connected once at startup and never again.
        self.assertIn("FWD_ICON reach=connected fail=disconnected paused=disconnected",
                      proc.stdout)

    def test_client_mode_connects_and_renders(self):
        proc = _run_smoke("client")
        self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("SMOKE OK", proc.stdout)
        self.assertIn("CORE_TYPE RemoteCore", proc.stdout)
        self.assertIn("CONNECTED True", proc.stdout)
        self.assertIn("UPDATE_CHECK_OK", proc.stdout)
        # Synthesized from cached device info (no text in the steady-state event).
        self.assertIn("STATUS_TEXT PolyKybd Split72", proc.stdout)
        self.assertIn("FW 0.8.0", proc.stdout)
        self.assertIn("LANG_MENU_BUILT True", proc.stdout)
        self.assertEqual(_grab(proc.stdout, "LANG_MENU_AFTER_CHANGE"), "enUS,laVA")
        self.assertIn("LANG_MENU_ONLY_REGIONS True", proc.stdout)
        self.assertIn("CLIENT_SETTING True [('dev_win_layout_install', True)]", proc.stdout)
        self.assertIn("INSTALL_ON [(True, True), (False, False), (False, False)]", proc.stdout)
        self.assertEqual(_grab(proc.stdout, "LAYOUT_CHANGED"), "['la-VA']")
        self.assertEqual(_grab(proc.stdout, "OS_SWITCH"),
                         "['la-VA', 'haw-US', 'de-DE'] "
                         "[('hw', 'US'), ('de', 'DE'), ('de', 'DE')]")
        self.assertIn("LAYOUT_OK layers=9", proc.stdout)
        self.assertIn("DAEMON_QUIT_ACTION present", proc.stdout)
        top = _grab(proc.stdout, "CLIENT_TOPLEVEL").split("|")
        self.assertEqual(top[-1], "Quit && stop background daemon")
        self.assertNotIn("Quit", top)
        self.assertIn("CLIENT_MAINT_LAST Only quit GUI", proc.stdout)
        # In client mode the background daemon that owns the keyboard is stopped too,
        # but only when the switch is confirmed and saved.
        client = json.loads(_grab(proc.stdout, "CLIENT_SWITCH_SCENARIOS"))
        self.assertEqual(client["yes"]["daemon_stopped"], 1)
        self.assertEqual(client["no"]["daemon_stopped"], 0)
        self.assertEqual(client["not_saved"]["daemon_stopped"], 0)
        # A daemon that never answers must not freeze the tray: quit or restart goes
        # on after the wait (0.6 s here, DAEMON_SHUTDOWN_WAIT_S in the app), and a
        # second click adds nothing.
        stop = json.loads(_grab(proc.stdout, "CLIENT_DAEMON_STOP"))
        for label in ("quit_answered", "quit_stalled", "switch_answered", "switch_stalled"):
            self.assertEqual(stop[label]["requests"], 1, label)
        self.assertEqual(stop["switch_during_quit"], {"saved": 0, "quit": 1})
        for label in ("quit_answered", "switch_answered"):
            self.assertEqual(stop[label]["quit"], 1, label)
            self.assertLess(stop[label]["waited"], 0.4, label)
        for label in ("quit_stalled", "switch_stalled"):
            self.assertEqual(stop[label]["quit"], 1, label)
            self.assertGreaterEqual(stop[label]["waited"], 0.5, label)
            self.assertLess(stop[label]["waited"], 2.5, label)
        self.assertIn("CLIENT_QUIT_GUI_REACHABLE_OFFLINE True", proc.stdout)
        self.assertIn("CLIENT_USER_LANGUAGES_REACHABLE_OFFLINE True", proc.stdout)
        self.assertIn("UPDATE_ROUTED_TO_DAEMON True", proc.stdout)
        self.assertIn("CLIENT_ABOUT_OK True", proc.stdout)
        self.assertIn("SERVER_RUNNING True", proc.stdout)
        # One stale bundle -> the row says so and offers the flash, rather than
        # a bare "Sync" whose effect you cannot know before clicking it.
        self.assertIn("FONT_ROW Update keyboard fonts (1)", proc.stdout)
        # Failed-but-current-looking bundle: the row offers the retry and stays live.
        self.assertIn("FONT_ROW_RETRY Retry keyboard fonts (1 failed)", proc.stdout)
        self.assertIn("| enabled True", proc.stdout)
        # Genuinely current: the row answers the question and disables itself.
        self.assertIn("FONT_ROW_CURRENT Keyboard fonts: up to date", proc.stdout)
        self.assertIn("TAP_DIALOG True (200, 150)", proc.stdout)
        # Only the changed value is sent; None keeps the Flow Tap term.
        self.assertIn("TAP_SET (260, None)", proc.stdout)


# ---------------------------------------------------------------------------
# Subprocess entrypoints (each gets a fresh QApplication + isolated sockets)
# ---------------------------------------------------------------------------

def _toplevel(app):
    """The tray's visible top-level rows as a '|'-joined string (separators and
    hidden contextual actions dropped)."""
    return "|".join(a.text() for a in app.menu.actions()
                    if not a.isSeparator() and a.isVisible())


def _smoke_forwarder():
    import logging
    from unittest import mock
    from polyhost.gui.get_icon import get_icon
    try:
        import pywinctl  # noqa: F401 — forwarder.py imports it at module load
    except Exception:  # noqa: BLE001
        print("SMOKE SKIP no-pywinctl")
        return
    with mock.patch("polyhost.input.linux_gnome_helper.LinuxGnomeInputHelper"):
        import polyhost.forwarder as fwd_mod
        PolyForwarder = fwd_mod.PolyForwarder
        app = PolyForwarder(logging.CRITICAL, host="192.168.1.50",
                            report_rpc=True, report_port=50163)
        app.relay_ok = True
        app.refresh_status()
        print("FWD_MENU", "|".join(a.text() for a in app.menu.actions()
                                   if not a.isSeparator()))
        print("FWD_HELP", "|".join(a.text() for a in app.help_menu.actions()
                                   if not a.isSeparator()))
        print("FWD_UPDATES", "|".join(a.text() for a in app.updates_menu.actions()
                                      if not a.isSeparator()))
        # The forwarder wears the F mark, the tray app the P one.
        print("FWD_ICON_PREFIX",
              "f" if app.icon_manager.connected is get_icon("fcolor.png") else "p")

        # ⚠️ tray.icon() returns a copy, so compare cacheKey(), not identity.
        _KEYS = {get_icon("fcolor.png").cacheKey(): "connected",
                 get_icon("fgray.png").cacheKey(): "disconnected"}

        def _mark():
            app.refresh_status()
            return _KEYS.get(app.tray.icon().cacheKey(), "other")

        app.relay_ok, app.paused = True, False
        reach = _mark()
        app.relay_ok = False
        fail = _mark()
        app.relay_ok, app.paused = True, True
        paused_mark = _mark()
        print("FWD_ICON", f"reach={reach} fail={fail} paused={paused_mark}")
        app.paused, app.relay_ok = False, True
        app.refresh_status()

        # Pause: the reporter tick must send nothing, and resuming must clear
        # the window dedupe so the next tick re-sends.
        sent = []
        app.send_to_host = lambda *a, **kw: sent.append(a) or True
        app.win, app.title = object(), "something"
        app.toggle_pause()
        app.active_window_reporter()
        print("FWD_PAUSED", f"{app.status.text()} | {app.pause_action.text()} | "
                            f"sent={len(sent)}")
        app.toggle_pause()
        print("FWD_RESUMED_CLEARS_DEDUPE", app.win is None and app.title is None)

        # A lost window waits for the accept delay (#531): one tick sends nothing, a
        # loss that lasts is sent.
        held = mock.MagicMock()
        held.getHandle.return_value = 1234
        held.title = "Konsole"
        sent.clear()
        app.win, app.title, app.prev_win = held, "Konsole", held
        app.last_update_msec = fwd_mod.NEW_WINDOW_ACCEPT_TIME_MSEC * 2
        app.heartbeat_msec = 0
        with mock.patch.object(fwd_mod.pwc, "getActiveWindow", return_value=None):
            app.active_window_reporter()
        blip = len(sent)
        with mock.patch.object(fwd_mod.pwc, "getActiveWindow", return_value=held), \
             mock.patch.object(fwd_mod, "app_name_for", return_value="konsole"):
            for _ in range(3):
                app.active_window_reporter()
        back = len(sent)
        with mock.patch.object(fwd_mod.pwc, "getActiveWindow", return_value=None):
            for _ in range(3):
                app.active_window_reporter()
        print("FWD_BLIP", f"blip={blip} back={back} "
                          f"lasting={sent[-1] if len(sent) > back else None}")

        diag = app._diagnostics_text()
        print("FWD_DIAG_MODE", "FORWARDER" in diag and "192.168.1.50" in diag)
        app.report_problem_action.trigger()
        app.collect_logs_action.trigger()
        rdlg, ldlg = app.report_problem_dialog, app.log_bundle_dialog
        print("FWD_DIALOGS", type(rdlg).__name__, type(ldlg).__name__)
        app.report_problem_action.trigger()
        app.collect_logs_action.trigger()
        print("FWD_REUSED", app.report_problem_dialog is rdlg
              and app.log_bundle_dialog is ldlg)
        for d in (rdlg, ldlg):
            d.close()
        app.quit_app()
    print("SMOKE OK")


def _switch_to_forwarder_scenarios(app, shutdowns=None):
    """What "Switch to Forwarder…" does for a given answer and save result."""
    import unittest.mock as mock
    from polyhost.services import start_mode
    from polyhost import host as host_mod
    results = {}
    calls, quits, warned = [], [], []

    def run(label, answer, saved):
        calls.clear()
        quits.clear()
        warned.clear()
        app.wants_restart = False
        app._daemon_stop_pending = False
        saved_argv = list(sys.argv)
        sys.argv[1:] = ["--dev", "--connect", "/tmp/x.sock", "--no-forwarder"]

        def fake_set(settings, enabled, source):
            calls.append([enabled, source])
            return saved
        with mock.patch.object(start_mode, "set_start_as_forwarder", fake_set), \
                mock.patch.object(host_mod.QMessageBox, "question", return_value=answer), \
                mock.patch.object(host_mod.message_box, "warning",
                                  lambda *a, **k: warned.append(1)), \
                mock.patch.object(app, "quit_app", lambda: quits.append(1)):
            app._switch_to_forwarder()
            if shutdowns is not None:       # client mode: the daemon request runs off the
                app._menu_fetch.wait_idle()  # GUI thread. In-process has none, and pumping
                                             # events there lets a startup warning take the tip.
        relaunch_args = sys.argv[1:]
        sys.argv[:] = saved_argv
        results[label] = {"calls": [list(c) for c in calls], "restart": app.wants_restart,
                          "relaunch_args": relaunch_args,
                          "quit": len(quits), "warned": len(warned),
                          "daemon_stopped": len(shutdowns) if shutdowns is not None else None}
    yes_button, no_button = host_mod.QMessageBox.Yes, host_mod.QMessageBox.No
    if shutdowns is not None:
        shutdowns.clear()
    run("yes", yes_button, True)
    if shutdowns is not None:
        shutdowns.clear()
    run("no", no_button, True)
    run("not_saved", yes_button, False)
    return results


def _daemon_stop_scenarios(app):
    """Quit-with-daemon and Switch to Forwarder when the daemon answers, when it never
    answers, and on a second click while the first still waits."""
    import threading
    import time
    import unittest.mock as mock
    from polyhost import host as host_mod
    from polyhost.services import start_mode
    results = {}
    quits = []
    app.DAEMON_SHUTDOWN_WAIT_S = 0.6         # instance override: keep the stall short

    def pump_until(done, limit=3.0):
        end = time.monotonic() + limit
        while not done() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.005)
        app.processEvents()

    def run(label, action, request):
        quits.clear()
        app._daemon_stop_pending = False
        started = time.monotonic()
        with mock.patch.object(app.core, "request_host_shutdown", request), \
                mock.patch.object(app, "quit_app", lambda: quits.append(1)), \
                mock.patch.object(start_mode, "set_start_as_forwarder",
                                  lambda *a, **k: True), \
                mock.patch.object(host_mod.QMessageBox, "question",
                                  return_value=host_mod.QMessageBox.Yes):
            action()
            action()        # a second click while the first still waits: no second request
            pump_until(lambda: quits)
            waited = time.monotonic() - started
            results[label] = {"quit": len(quits), "waited": round(waited, 2),
                              "requests": len(calls)}

    calls = []
    release = threading.Event()

    def answers():
        calls.append(1)
        return {"shutting_down": True}

    def never_answers():
        calls.append(1)
        release.wait(10)
        return {"shutting_down": True}
    saved_argv = list(sys.argv)
    try:
        run("quit_answered", app.quit_app_and_daemon, answers)
        calls.clear()
        run("quit_stalled", app.quit_app_and_daemon, never_answers)
        release.set()
        app._menu_fetch.wait_idle(timeout=3.0)  # the blocked request thread finishes
        release.clear()
        calls.clear()
        run("switch_answered", app._switch_to_forwarder, answers)
        calls.clear()
        run("switch_stalled", app._switch_to_forwarder, never_answers)
        release.set()
        app._menu_fetch.wait_idle(timeout=3.0)
        # A Switch click while a Quit that stops the daemon waits must not save the setting
        # (the restart would never follow, and the next launch would be a forwarder).
        release.clear()
        calls.clear()
        quits.clear()
        saved = []
        app._daemon_stop_pending = False
        with mock.patch.object(app.core, "request_host_shutdown", never_answers), \
                mock.patch.object(app, "quit_app", lambda: quits.append(1)), \
                mock.patch.object(start_mode, "set_start_as_forwarder",
                                  lambda *a, **k: saved.append(1) or True), \
                mock.patch.object(host_mod.QMessageBox, "question",
                                  return_value=host_mod.QMessageBox.Yes):
            app.quit_app_and_daemon()
            app._switch_to_forwarder()
            pump_until(lambda: quits)
        results["switch_during_quit"] = {"saved": len(saved), "quit": len(quits)}
    finally:
        release.set()
        sys.argv[:] = saved_argv
    app._menu_fetch.wait_idle(timeout=3.0)
    return results


def _smoke_default():
    import logging
    from unittest import mock
    with mock.patch("polyhost.input.linux_gnome_helper.LinuxGnomeInputHelper") as H:
        inst = H.return_value
        inst.get_languages.return_value = []
        inst.get_current_language.return_value = (False, "n/a")
        from polyhost.host import PolyHost
        app = PolyHost(logging.CRITICAL, 0)
        print("CORE_TYPE", type(app.core).__name__)
        assert app.keeb is not None and app.worker is not None and app.cmdMenu is not None
        # In-process Quit already stops everything; no separate daemon-quit entry.
        print("DAEMON_QUIT_ACTION", "absent" if app.exit_with_daemon is None else "present")
        # "Get Support" was folded into the About dialog — no separate menu item.
        print("SUPPORT_ACTION", "absent" if not hasattr(app, "support") else "present")
        # About dialog: builds (without the modal exec_ blocking), shows the host
        # version, and links to homepage + support + all three repos.
        from PyQt5.QtWidgets import QLabel, QDialogButtonBox
        from polyhost._version import __version__ as _ver
        about = app._build_about_dialog()
        blob = " ".join(l.text() for l in about.findChildren(QLabel))
        has_links = all(u in blob for u in (
            "polykybd.org", "ko-fi.com/polykb", "Blog", "Discord", "discord.gg",
            "github.com/thpoll83/PolyKybdHost",
            "github.com/thpoll83/qmk_firmware", "github.com/thpoll83/PolyKybd"))
        # Status block renders either "No keyboard connected" or a "Connected
        # keyboard" line depending on whether HID enumeration finds a device.
        has_status = "eyboard" in blob
        # Environment metrics: uptime + config/log paths.
        has_env = ("Uptime" in blob) and ("Config" in blob) and ("Logs" in blob)
        bb = about.findChild(QDialogButtonBox)
        has_ok = bb.button(QDialogButtonBox.Ok) is not None
        has_copy = any(b.text().startswith("Copy diagnostics") for b in bb.buttons())
        # Diagnostics text (clipboard payload) carries the version + a Config line.
        diag = app._diagnostics_text(app._gather_about_info())
        has_diag = (_ver in diag) and ("Config:" in diag)
        print("ABOUT_OK", (_ver in blob) and has_links and has_status
              and has_env and has_ok and has_copy and has_diag)
        about.deleteLater()
        print("TOPLEVEL", _toplevel(app))
        maint_menu = next(a for a in app.menu.actions() if a.text() == "Maintenance").menu()
        print("SWITCH_ITEM", app.switch_to_forwarder_action in maint_menu.actions(),
              app.switch_to_forwarder_action.text())
        with mock.patch("polyhost.gui.forwarder_pairing.show_pairing_code") as show_code:
            app.pair_forwarder_action.trigger()
        print("PAIR_ITEM", app.pair_forwarder_action in maint_menu.actions(),
              app.pair_forwarder_action.isEnabled(),
              app.pair_forwarder_action.text(), show_code.call_count == 1)
        print("SWITCH_SCENARIOS", json.dumps(_switch_to_forwarder_scenarios(app)))
        # Contextual row: built, but invisible until the core reports safe mode.
        print("NEWER_FW_ROW", app.newer_fw_action.isVisible())
        about_parent = app.help_menu.title()
        print("ABOUT_UNDER", about_parent,
              app.about in app.help_menu.actions(), app.log_dialog in app.help_menu.actions())
        # Log collection reads files, so it must survive the disconnect disable.
        app.managed_connection_status()
        print("COLLECT_LOGS",
              app.collect_logs_action in app.help_menu.actions(),
              app.collect_logs_action.isEnabled())
        # Same for the guided report row; a second click reuses the dialog and its
        # half-written description.
        print("REPORT_PROBLEM",
              app.report_problem_action in app.help_menu.actions(),
              app.report_problem_action.isEnabled())
        app.report_problem_action.trigger()
        rdlg = app.report_problem_dialog
        print("REPORT_PROBLEM_DIALOG", rdlg is not None,
              type(rdlg).__name__ if rdlg else "-")
        # Empty description => nothing to report, so the button must be dead.
        print("REPORT_PROBLEM_GATED",
              rdlg is not None and not rdlg.create_btn.isEnabled())
        # Masking defaults ON here (unlike the local bundle) — a report is aimed
        # at a public tracker.
        print("REPORT_PROBLEM_REDACTS", rdlg is not None and rdlg.redact.isChecked())
        app.report_problem_action.trigger()
        print("REPORT_PROBLEM_REUSED", app.report_problem_dialog is rdlg)
        if rdlg is not None:
            rdlg.close()

        # Fire it: a broken signal or import would leave an enabled row that does
        # nothing.
        app.collect_logs_action.trigger()
        dlg = app.log_bundle_dialog
        print("COLLECT_LOGS_DIALOG", dlg is not None,
              type(dlg).__name__ if dlg else "-")
        # Must reuse the instance: its collection QThread is parented to it.
        app.collect_logs_action.trigger()
        print("COLLECT_LOGS_REUSED", app.log_bundle_dialog is dlg)
        if dlg is not None:
            dlg.close()

        # --- a new version where no balloon is delivered (macOS) ------------
        class _Rel:
            version = "9.9.9"
            notes = ""
            html_url = ""
            name = ""
            published_at = None

        prompted = []
        app._prompt_and_install = lambda rel: prompted.append(rel.version)
        app._balloons_reach_user = lambda: False
        app._on_update_available(_Rel())
        app._on_update_available(_Rel())   # the 24 h timer re-reports it
        print("FALLBACK_PROMPTS", ",".join(prompted))
        print("UPDATES_ROW", app.updates_menu.menuAction().text())
        print("UPDATES_TIP", app.tray.toolTip())
        # A font-pack flash owns the tooltip while it runs and must hand it back.
        app._on_fontpack_progress({"pct": 42})
        print("TIP_FLASHING", app.tray.toolTip())
        app._on_fontpack_done({"ok": True})
        print("TIP_AFTER_FLASH", app.tray.toolTip())
        # The marker is stored in IconStateManager, which restores its own text after
        # a warning.
        app.icon_manager.set_warning("something went wrong", 5000)
        print("TIP_WARNING", app.tray.toolTip())
        app.icon_manager.warning_timeout = -1
        app.icon_manager.update()
        print("TIP_AFTER_WARNING", app.tray.toolTip())

        # One check queues host then firmware; the host prompt fires the firmware
        # event from inside itself, as a modal dispatch does.
        class _FwRel:
            version = "8.8.8"

        order = []

        def _host_prompt(rel):
            order.append(f"host-open:{rel.version}")
            app._on_fw_up_available(_FwRel())     # arrives mid-dialog
            order.append(f"host-close:{rel.version}")

        app._prompt_and_install = _host_prompt
        app._prompt_and_flash = lambda rel: order.append(f"fw:{rel.version}")
        app._auto_prompted_host_version = None
        app._on_update_available(_Rel())
        print("PROMPT_ORDER", ",".join(order))

        # An accepted dialog starts work, so the queued firmware prompt must not run.
        accepted = []

        def _host_prompt_accepted(rel):
            accepted.append(f"host:{rel.version}")
            app._on_fw_up_available(_FwRel())      # arrives mid-dialog
            app._update_progress = object()        # the installer has started

        app._prompt_and_install = _host_prompt_accepted
        app._prompt_and_flash = lambda rel: accepted.append(f"fw:{rel.version}")
        app._auto_prompted_host_version = None
        app._auto_prompted_fw_version = None
        app._on_update_available(_Rel())
        print("PROMPT_ORDER_ACCEPTED", ",".join(accepted))
        print("QUEUE_DRAINED", len(app._fallback_prompt_queue) == 0)
        app._update_progress = None

        # The manual branch must be serialized too; `fw` after `host-close` proves
        # it queued.
        manual = []

        def _manual_host_prompt(rel):
            manual.append(f"host-open:{rel.version}")
            app._on_fw_up_available(_FwRel())
            manual.append(f"host-close:{rel.version}")

        app._prompt_and_install = _manual_host_prompt
        app._prompt_and_flash = lambda rel: manual.append(f"fw:{rel.version}")
        app._auto_prompted_host_version = None
        app._auto_prompted_fw_version = None
        app._await_manual_prompt = True
        app._on_update_available(_Rel())
        print("MANUAL_PROMPT_ORDER", ",".join(manual))

        # Install the real per-check closures (checker stubbed) and drive the
        # no-update result through them.
        with mock.patch("polyhost.host.UpdateChecker") as _UC:
            _UC.return_value.is_alive.return_value = False
            started = app._start_update_check(force=True)
        print("CHECK_STARTED", started)
        app._update_host_no_update()
        app._update_fw_no_update()     # the firmware side clears the same way
        print("PENDING_FW_AFTER_WITHDRAWN", app._pending_fw_release is None)
        print("ROW_AFTER_WITHDRAWN", app.updates_menu.menuAction().text())
        print("TIP_AFTER_WITHDRAWN", app.tray.toolTip())
        print("PENDING_AFTER_WITHDRAWN", app._pending_release is None)

        # A check that errored says nothing about the release; the pending release
        # survives. (Plain stub: clearing a withdrawn release also clears the
        # per-version guard, so it prompts again.)
        app._prompt_and_install = lambda rel: None
        app._on_update_available(_Rel())
        with mock.patch("polyhost.host.UpdateChecker") as _UC:
            _UC.return_value.is_alive.return_value = False
            app._start_update_check(force=True)
        app._update_check_error("GitHub is unreachable")
        app._update_host_no_update()
        print("PENDING_AFTER_ERROR", app._pending_release is not None)
        print("ROW_AFTER_ERROR", app.updates_menu.menuAction().text())
        app.quit_app()
    print("SMOKE OK")


def _smoke_client():
    import logging
    import tempfile
    import time
    from unittest import mock
    from polyhost._version import __version__
    from polyhost.server import protocol
    from polyhost.server.control_server import ControlServer

    class FakeCore:
        def __init__(self):
            self._o = []

        def subscribe(self, cb):
            self._o.append(cb)

        def emit(self, n, p):
            for cb in list(self._o):
                cb(n, p)

        def get_status(self):
            return {"connected": True, "device_present": True, "paused": False,
                    "name": "Split72", "hw_version": "1.0", "protocol": 3,
                    "fw_version": "0.8.0", "current_lang": "enUS"}

        def list_languages(self):
            return ["enUS", "deDE"]

        def keymap_layer_count(self):
            return (True, 9)

        def keymap_buffer(self):
            return (False, "no device")   # dialog takes the failed-read path

        def keymap_default_layer(self):
            return (True, 0)

        def settings_list(self):
            return {"brightness": 25}

        def install_update(self):
            self.install_update_called = True
            return (True, {"queued": True, "version": "9.9.9"})

        # Mutated between _refresh_fontpack_action() calls below to drive the row's
        # three states through the real RPC mirror.
        fontpack_state = "stale"

        tap_terms = {"tapping_term": 200, "flow_tap_term": 150, "flow_tap_available": True}
        tap_set = None

        def get_tap_terms(self):
            return (True, dict(self.tap_terms))

        def set_tap_terms(self, tapping_term=None, flow_tap_term=None,
                          auto_shift=None, auto_shift_ms=None):
            # Auto Shift values the dialog did not change arrive as None; a
            # 4-tuple here would show the dialog re-sending unchanged values.
            self.tap_set = (tapping_term, flow_tap_term)
            if auto_shift is not None or auto_shift_ms is not None:
                self.tap_set += (auto_shift, auto_shift_ms)
            return (True, dict(self.tap_terms, tapping_term=tapping_term))

        def fontpack_bundle_status(self):
            stale = self.fontpack_state == "stale"
            retry = self.fontpack_state == "retry"
            return (True, {"shipped": True, "bundles": [
                {"id": "symbol", "index": 0, "device_version": 4 if stale else 5,
                 "shipped_version": 5, "stale": stale,
                 "retry": retry, "last_error": "COMMIT incomplete" if retry else ""},
                {"id": "emoji", "index": 5, "device_version": 1,
                 "shipped_version": 1, "stale": False, "retry": False}],
                "failed": ["symbol"] if retry else []})

    addr = os.path.join(tempfile.mkdtemp(), "ctl.sock")
    key = protocol.load_or_create_authkey()
    lg = logging.getLogger("smoke")
    lg.addHandler(logging.NullHandler())
    core = FakeCore()
    srv = ControlServer(core, __version__, lg, address=addr, authkey=key)
    srv.start()
    time.sleep(0.2)
    try:
        with mock.patch("polyhost.input.linux_gnome_helper.LinuxGnomeInputHelper") as H:
            inst = H.return_value
            inst.get_languages.return_value = []
            inst.get_current_language.return_value = (False, "n/a")
            inst.set_language.return_value = (True, "")
            inst.set_generated_language.return_value = (False, "")
            from polyhost.host import PolyHost
            app = PolyHost(logging.CRITICAL, 0, client_mode=True, endpoint=addr)
            print("CORE_TYPE", type(app.core).__name__)
            print("CONNECTED", app.core.connected)
            # Update check must not reach self.keeb (None in client mode).
            app._start_update_check()
            print("UPDATE_CHECK_OK")
            # A late client gets a steady-state status_changed with no text/icon; it must
            # still render a status from cached device info and build the language menu.
            core.emit("status_changed", {"connected": True, "device_present": True,
                                         "state_changed": False, "lang": "enUS"})
            for _ in range(60):
                app.processEvents()
                time.sleep(0.02)
            print("STATUS_TEXT", app.status.text())
            print("LANG_MENU_BUILT", app.keeb_lang_menu is not None)
            # A user language takes its installed layout, else the OS layout of its code.
            inst.set_user_language.side_effect = lambda tag: (tag == "la-VA", tag)
            inst.set_language.reset_mock()
            # deDE again without a tag: its user language was cleared, the code stays.
            for code, tag in (("laVA", "la-VA"), ("hwUS", "haw-US"), ("deDE", "de-DE"),
                              ("deDE", None)):
                core.emit("status_changed", {"connected": True, "device_present": True,
                                             "state_changed": False, "lang": code,
                                             "user_lang_tag": tag})
                deadline = time.time() + 20
                while (app.current_lang, app._os_user_tag) != (code, tag):
                    if time.time() > deadline:
                        raise SystemExit(f"no OS switch for {code} {tag}")
                    app.processEvents()
                    time.sleep(0.02)
            print("OS_SWITCH", [c.args[0] for c in inst.set_user_language.call_args_list],
                  [c.args for c in inst.set_language.call_args_list])
            # An installed or removed layout: the active user language is selected again,
            # and nothing happens while a built-in language is active.
            inst.set_user_language.reset_mock()
            app._user_layout_changed()
            app.current_lang, app._os_user_tag = "laVA", "la-VA"
            app._user_layout_changed()
            app.current_lang, app._os_user_tag = "deDE", None
            print("LAYOUT_CHANGED", [c.args[0] for c in inst.set_user_language.call_args_list])
            # A setting saved in the dialog counts in this process too, not only in the
            # daemon: the input helper reads it here (dev_win_layout_install).
            from PyQt5.QtWidgets import QDialog
            app.poly_settings.mirror("dev_win_layout_install", False)
            now = dict(app.poly_settings.get_all())
            with mock.patch("polyhost.host.SettingsDialog") as D, \
                    mock.patch.object(app.core, "settings_list", return_value=now), \
                    mock.patch.object(app.core, "settings_set", return_value=(True, "")) as stored:
                D.return_value.exec_.return_value = QDialog.Accepted
                D.return_value.keyboard_changes.return_value = {}
                D.return_value.get_updated_settings.return_value = {
                    **now, "dev_win_layout_install": True}
                app.open_settings()
            print("CLIENT_SETTING", app.poly_settings.get("dev_win_layout_install"),
                  [c.args for c in stored.call_args_list])
            # Turned off by another client since: asked again before a layout changes.
            answers = []
            for value in (True, False, None):
                with mock.patch.object(app.core, "settings_get", return_value=value):
                    answers.append((app._layout_install_on(),
                                    app.poly_settings.get("dev_win_layout_install")))
            print("INSTALL_ON", answers)
            # The language menu lists only regions of languages; the emoji
            # search language is in Settings > Keyboard.
            print("LANG_MENU_ONLY_REGIONS", app.keeb_lang_menu is not None and all(
                a.menu() is not None for a in app.keeb_lang_menu.actions()))
            # A change in the User languages window rebuilds the menu from the core's list.
            core.list_languages = lambda: ["enUS", "laVA"]
            app._reload_language_menu()
            for _ in range(60):
                app.processEvents()
                time.sleep(0.02)
            print("LANG_MENU_AFTER_CHANGE", ",".join(sorted(
                a.data() for a in app._lang_actions())))
            # Layout editor over RPC (keymap_* via the daemon) — must construct.
            app.open_layout_editor()
            app.processEvents()
            print("LAYOUT_OK layers=%s" % app.keyboard_editor.keys.num_layers)
            app.keyboard_editor.close()
            # Client mode offers an explicit "stop the daemon too" entry.
            print("DAEMON_QUIT_ACTION", "present" if app.exit_with_daemon is not None else "absent")
            # Two quit rows: only the daemon one stays at the top level; the
            # GUI-only one is the last row under Maintenance.
            print("CLIENT_TOPLEVEL", _toplevel(app))
            maint = next(a for a in app.menu.actions() if a.text() == "Maintenance")
            print("CLIENT_MAINT_LAST", [a for a in maint.menu().actions()
                                        if not a.isSeparator()][-1].text())
            # Switching to forwarder stops the daemon that owns the keyboard.
            stops = []
            with mock.patch.object(app.core, "request_host_shutdown",
                                   lambda: stops.append(1) or {}):
                print("CLIENT_SWITCH_SCENARIOS",
                      json.dumps(_switch_to_forwarder_scenarios(app, stops)))
            print("CLIENT_DAEMON_STOP", json.dumps(_daemon_stop_scenarios(app)))
            # With no keyboard (unplugged: not connected, not present) the row
            # must stay reachable: parent and row enabled.
            app.connected = False
            app.device_present = False
            app.managed_connection_status()
            print("CLIENT_QUIT_GUI_REACHABLE_OFFLINE",
                  maint.isEnabled() and app.exit.isEnabled())
            print("CLIENT_USER_LANGUAGES_REACHABLE_OFFLINE",
                  app.user_languages_action.isEnabled())
            app.connected = True
            app.device_present = True
            app.managed_connection_status()
            # A client-mode self-update goes through the daemon over RPC, not a local
            # UpdateInstaller; update_finished_ok is not emitted, so no os.execv.
            core.install_update_called = False
            rel = type("Rel", (), {"version": "9.9.9", "published_at": ""})()
            app._run_update_installer(rel)
            for _ in range(20):
                app.processEvents()
                time.sleep(0.02)
            print("UPDATE_ROUTED_TO_DAEMON",
                  getattr(core, "install_update_called", False) and app._update_installer is None)
            if app._update_progress is not None:
                app._update_progress.close()
                app._update_progress = None
            # About dialog over the RemoteCore path; the standalone smoke covers the
            # in-process core.
            from PyQt5.QtWidgets import QLabel as _QLabel, QDialogButtonBox as _QBB
            about = app._build_about_dialog()
            cblob = " ".join(l.text() for l in about.findChildren(_QLabel))
            c_links = all(u in cblob for u in (
                "polykybd.org", "discord.gg", "github.com/thpoll83/PolyKybdHost"))
            c_bb = about.findChild(_QBB)
            c_copy = any(b.text().startswith("Copy diagnostics") for b in c_bb.buttons())
            c_diag = "Config:" in app._diagnostics_text(app._gather_about_info())
            print("CLIENT_ABOUT_OK",
                  (__version__ in cblob) and c_links and ("eyboard" in cblob)
                  and c_copy and c_diag)
            about.deleteLater()
            # The Updates menu labels the font row from the daemon's per-bundle
            # comparison (over the RPC mirror) instead of hiding it in a dialog.
            app._refresh_fontpack_action()
            app._menu_fetch.wait_idle()
            print("FONT_ROW", app.fontpack_update_action.text())
            # A bundle whose last flash failed must offer a retry, not "up to date".
            core.fontpack_state = "retry"
            app._refresh_fontpack_action()
            app._menu_fetch.wait_idle()
            print("FONT_ROW_RETRY", app.fontpack_update_action.text(),
                  "| enabled", app.fontpack_update_action.isEnabled())
            core.fontpack_state = "current"
            app._refresh_fontpack_action()
            app._menu_fetch.wait_idle()
            print("FONT_ROW_CURRENT", app.fontpack_update_action.text())
            # Settings > Keyboard: the read and the write both cross the RPC off
            # the GUI thread (MenuFetcher); the rows fill when the read returns.
            from polyhost.gui import keyboard_settings as kbd
            from polyhost.gui.settings_dialog import SettingsDialog
            dlg = SettingsDialog()
            dlg.setup({"ui_theme": "auto"}, keyboard=True)
            app._settings_dlg = dlg
            app._menu_fetch.fetch("keyboard_settings", lambda: kbd.read_all(app.core),
                                  app._apply_keyboard_reads)
            app._menu_fetch.wait_idle()
            tapping = dlg.keyboard_widgets[kbd.TAPPING_TERM]
            flow = dlg.keyboard_widgets[kbd.FLOW_TAP_TERM]
            print("TAP_DIALOG", tapping.isEnabled(), (tapping.value(), flow.value()))
            tapping.setValue(260)
            app._send_keyboard_changes(dlg.keyboard_changes())
            app._menu_fetch.wait_idle()
            print("TAP_SET", core.tap_set)
            dlg.close()
            app.quit_app()
        print("SERVER_RUNNING", srv._running)
    finally:
        srv.stop()
    print("SMOKE OK")


def _smoke_developer():
    """Developer mode: the same menu PLUS the Developer submenu — nothing moves."""
    import logging
    from unittest import mock
    with mock.patch("polyhost.input.linux_gnome_helper.LinuxGnomeInputHelper") as H:
        inst = H.return_value
        inst.get_languages.return_value = []
        inst.get_current_language.return_value = (False, "n/a")
        from polyhost.host import PolyHost
        app = PolyHost(logging.CRITICAL, 0, True)
        print("TOPLEVEL", _toplevel(app))
        dev = app._developer_menu
        print("DEV_SUBMENUS", "|".join(a.text() for a in dev.actions() if not a.isSeparator()))
        app.quit_app()
    print("SMOKE OK")


if __name__ == "__main__":
    {"default": _smoke_default, "client": _smoke_client,
     "forwarder": _smoke_forwarder,
     "developer": _smoke_developer}[sys.argv[1]]()
