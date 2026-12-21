"""Headless mode.

``python -m polyhost --headless`` runs the core + control socket with **no
Qt import** (no display, SSH, services). Drive it with ``polyctl``.

Must never import PyQt5 (``tests/core/import_guard_test.py``,
``tests/headless/*``). Owns:

- a :class:`~polyhost.core.poly_core.PolyCore` (device stack, worker,
  periodics, reconnect),
- a :class:`~polyhost.server.control_server.ControlServer` on the same
  socket the tray app uses,
- the active-window tick on the **core's own thread** (no main loop here).
"""
import logging
import threading

from polyhost._version import __version__
from polyhost.core.poly_core import PolyCore
from polyhost.server.control_server import ControlServer
from polyhost.server.instance import EndpointBusy, claim_instance


class HeadlessHost:
    """Qt-free host: core + control server + core-owned window tick."""

    def __init__(self, log, ignore_version=False, allow_key_injection=False,
                 claim=None):
        self.log = log
        self._stop = threading.Event()
        self._stopped = False
        # Set when a self-update lands so run() re-execs into the new version
        # after a clean stop (there is no GUI prompt to drive the restart).
        self._restart_after_stop = False
        self._relay_path = None
        # The instance claim, ONLY so the relaunch can drop it first -- see
        # `_restart_if_requested`. Ownership stays with whoever took it
        # (`main_app`, or `run_headless` on a direct call); this host never
        # releases it on an ordinary shutdown.
        self._claim = claim
        self.core = PolyCore(log=log, ignore_version=ignore_version,
                             start_worker=False, apply_reconnect_in_core=True,
                             allow_key_injection=allow_key_injection,
                             telemetry_mode="daemon", agent_store=True)
        # React to a core-driven self-update (`polyctl update install`): the
        # core only applies + emits; the host owns the restart.
        self.core.subscribe(self._on_update_event)
        # Persist the keyboard console (uprintf output: "Stop idle." etc.) to
        # its own file, like the GUI does — the daemon owns the device, so it's
        # the right writer. The handler is installed by run_headless; here we
        # just log to the named logger when a `console` event arrives.
        self.keeb_log = logging.getLogger("PolyKybdConsole")
        self.keeb_log.setLevel(logging.INFO)
        self.core.subscribe(self._on_console_event)
        self.control_server = ControlServer(
            self.core, __version__, log, on_shutdown=self.request_stop)
        # Optional network window-report listener, off by default: serves ONLY
        # `window.report` (auth + version gated). Built in start() so a bind failure
        # cannot break construction.
        self._winreport_server = None

    def _on_console_event(self, name, payload):
        """Mirror the GUI: route the keyboard's console output to its log file.
        Fires on the core/worker thread (logging is thread-safe)."""
        if name != "console":
            return
        kb_serial, kb_log = payload
        if kb_serial:
            self.log.info("Received serial communication: %s", kb_serial)
        if kb_log:
            self.keeb_log.info(kb_log)

    def _on_update_event(self, name, payload):
        """Restart (or hand off to the Windows relay) once an update applies.
        Fires on the installer thread — just flag + request stop; run()'s
        finally does the actual re-exec after server/core are down."""
        if name == "update_finished_ok":
            self.log.info("Self-update applied; restarting headless host.")
            self._restart_after_stop = True
            self.request_stop()
        elif name == "update_relay_needed":
            self._relay_path = (payload or {}).get("relay_path")
            self._restart_after_stop = True
            self.request_stop()

    def start(self):
        """Bind the control endpoint, then bring the device stack up.

        The endpoint is the single-instance lock, so it is claimed FIRST: a daemon
        that loses (``instance.EndpointBusy``, see :func:`run_headless`) has touched
        no hardware: on macOS the HID open is exclusive, and the winner would get
        ``kIOReturnExclusiveAccess`` until a replug."""
        self.control_server.start()
        self.core.worker.start()
        self.core.start_telemetry()
        # Core-owned active-window tracking (no-op without a display).
        self.core.start_window_tracking()
        self._maybe_start_window_report_server()
        # Refresh the editor plugin copies made from this installation, as the
        # tray app and the forwarder do (services/editor_plugins.py).
        from polyhost.services import editor_plugins
        editor_plugins.start_refresh_thread()
        self.log.info("PolyKybdHost running headless. Drive it with `polyctl`.")

    def _maybe_start_window_report_server(self):
        """Start the opt-in network window-report listener if enabled."""
        try:
            enabled = bool(self.core.settings_get("window_report_network_enabled"))
        except Exception:
            enabled = False
        if not enabled:
            return
        from polyhost.server.window_report_server import WindowReportServer
        try:
            self._winreport_server = WindowReportServer(
                self.core.report_window, __version__, self.log,
                on_agents_report=self.core.agents_report_remote)
            self._winreport_server.start()
        except Exception:
            self.log.exception("Could not start the window-report network listener")
            self._winreport_server = None

    def request_stop(self):
        """Signal the run loop to exit (called from a server thread)."""
        self._stop.set()

    def stop(self):
        # Idempotent: run() calls this in its finally, but a signal handler or
        # test may call it too. Stop accepting clients first, then the
        # operational shutdown.
        if self._stopped:
            return
        self._stopped = True
        try:
            if self._winreport_server is not None:
                try:
                    self._winreport_server.stop()
                except Exception:
                    pass
            self.control_server.stop()
        finally:
            self.core.shutdown()

    def run(self):
        """Start and block until a shutdown is requested (or KeyboardInterrupt).

        ``start()`` is INSIDE the try so a partial start still reaches ``stop()``
        (else a bound endpoint and accept thread are left running). ``stop()`` is
        idempotent and tolerates unstarted pieces.
        """
        try:
            self.start()
            while not self._stop.wait(0.5):
                pass
        except KeyboardInterrupt:
            self.log.info("Interrupted — shutting down.")
        finally:
            self.stop()
            self._restart_if_requested()

    def _restart_if_requested(self):
        """Re-exec into the freshly-installed version (or launch the Windows
        locked-file relay, which relaunches us). No-op unless a self-update
        completed."""
        if not self._restart_after_stop:
            return
        from polyhost.services import updater
        # ⚠️ DROP THE ENDPOINT CLAIM BEFORE THE REPLACEMENT STARTS (as `main_app`
        # does). `os.execv` releases it (close-on-exec), but Windows always spawns a
        # detached child, and POSIX does when execv raises (`ETXTBSY` after
        # `pip install -e .`). `claim_instance()` tries once and raises, so a held
        # claim would stop the new daemon.
        #
        # Only on the relaunch path; `run_headless`'s `finally` handles normal
        # shutdown. `release()` is idempotent.
        if self._claim is not None:
            self._claim.release()
        if self._relay_path:
            # The relay waits for this process to exit, copies the locked files and
            # relaunches. Detached, or Windows gives it a new console window that the
            # restarted daemon inherits (see updater.detached_creationflags).
            updater.spawn_detached([updater.relaunch_executable(), self._relay_path])
            return
        # restart_app() re-execs and never returns, so main_app's clean-exit
        # marker would never be written — record it here or every self-update
        # would read as a crash in crash_log.txt.
        from polyhost.util import crash_log
        crash_log.note_clean_exit(self.log, "headless daemon (self-update re-exec)")
        updater.restart_app()


def run_headless(log_level=logging.INFO, ignore_version=False, developer=None, claim=None):
    """Entry point for ``--headless`` (see polyhost/main_app.py).

    Logs to a rotating ``daemon_log.txt`` (a GUI-spawned daemon's stdio goes to
    DEVNULL) **and** to the stream (manual terminal runs). Its own filename so a
    co-located ``--connect`` GUI never shares a file. Both handlers collapse
    repeats (reconnect spam while the keyboard is in the bootloader)."""
    from logging.handlers import RotatingFileHandler
    from polyhost.util.log_util import (
        make_stream_handler, make_collapse_handler, MultiLineFormatter)

    fmt = "[%(asctime)s] %(levelname)-7s %(message)s"
    file_handler = RotatingFileHandler(
        filename="daemon_log.txt", maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(fmt))
    logging.basicConfig(level=log_level, handlers=[
        make_collapse_handler(file_handler),
        make_collapse_handler(make_stream_handler(fmt)),
    ])

    # Keyboard console file (as the GUI's polykybd_console.txt). The daemon owns
    # the device, so it writes; a co-located --connect GUI only reads it (see
    # host.py).
    keeb_log = logging.getLogger("PolyKybdConsole")
    keeb_log.setLevel(logging.INFO)
    keeb_handler = RotatingFileHandler(
        filename="polykybd_console.txt", maxBytes=5 * 1024 * 1024, backupCount=3,
        encoding="utf-8")
    keeb_handler.setFormatter(MultiLineFormatter(fmt="[%(asctime)s] %(message)s"))
    keeb_log.addHandler(keeb_handler)
    keeb_log.propagate = False

    import os as _os
    import platform as _platform
    log = logging.getLogger("PolyHost")
    log.info("PolyKybdHost %s running headless.", __version__)
    log.info(
        "Platform: %s %s | Desktop: %s | Session: %s | "
        "DISPLAY: %s | WAYLAND_DISPLAY: %s",
        _platform.system(), _platform.release(),
        _os.getenv("XDG_CURRENT_DESKTOP", "n/a"),
        _os.getenv("XDG_SESSION_TYPE", "n/a"),
        _os.getenv("DISPLAY", "n/a"),
        _os.getenv("WAYLAND_DISPLAY", "n/a"),
    )
    # Only a DEVELOPER-mode daemon may honour press/release key-injection
    # commands. `developer` is resolved by main_app (--dev flag, else the
    # developer_mode setting); None means "caller didn't say", in which case fall
    # back to the log level as before (--dev 1/2 both map to <= DEBUG).
    if developer is None:
        developer = log_level <= logging.DEBUG
    log.info("Developer mode: %s", developer)
    # Claim the endpoint BEFORE the host is built: PolyCore.__init__ opens the
    # keyboard, and on macOS that open is exclusive. main_app normally passes the
    # claim in; direct calls (tests) take one here. Losing the race is normal
    # (two GUIs spawning daemons), so exit quietly.
    owned = claim is None
    if owned:
        try:
            claim = claim_instance()
        except EndpointBusy as e:
            log.info("Another PolyKybdHost already serves the control endpoint "
                     "(%s) — standing down.", e.outcome)
            return
    # numpy and Pillow load on the first overlay decode; load them now instead,
    # while the keyboard connects (util/preload.py). After the claim, so a
    # daemon that stands down never pays for them.
    from polyhost.util import preload
    preload.start(log)
    # Declare a macOS ACCESSORY app, as `host.py` and `forwarder.py` do.
    #
    # ⚠️ **A non-bundled Python process that calls window-server APIs gets a Dock
    # tile** (pywinctl, the Quartz window list in `own_process`, Accessibility
    # reads), showing the generic Python rocket.
    #
    # ⚠️ Which call registers it is unknown; the policy suppresses the tile
    # either way. Set BEFORE the host is built (before any worker reaches AppKit)
    # and AFTER the endpoint claim (a losing daemon creates no NSApplication).
    if _platform.system() == "Darwin":
        from polyhost.util.macos_ui import hide_dock_icon
        if not hide_dock_icon():
            # Cosmetic, so it never stops the daemon: a visible tile is better
            # than no keyboard. DEBUG because the commonest cause is a machine
            # without pyobjc, where there is no tile to hide either.
            log.debug("Could not make the daemon a macOS accessory app; a Dock "
                      "tile may appear.")
    try:
        host = HeadlessHost(log, ignore_version=ignore_version,
                            allow_key_injection=developer, claim=claim)
        host.run()
    finally:
        if owned:
            claim.release()
