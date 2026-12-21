import argparse
import logging
import sys
import time

# NOTE: PyQt5 and the Qt-dependent classes are imported LAZILY in the GUI
# branch of main(), so `--headless` never imports Qt. Keep the top level
# Qt-free (tests/headless/headless_entry_test.py).
from polyhost.services.add_to_startup import setup_autostart_for_app, remove_autostart, get_autostart_status


# `log_detail` setting value -> log verbosity (the --dev level it stands for).
LOG_DETAIL_LEVELS = {"normal": 0, "debug": 1, "detailed": 2}


def resolve_dev(dev, debug_legacy, setting, log_detail="normal"):
    """Resolve ``--dev`` / the deprecated ``--debug`` / the ``developer_mode``
    and ``log_detail`` settings into ``(verbosity, developer, source)``.

    ``dev``/``debug_legacy`` are the parsed flags (``None`` = absent),
    ``setting`` the persisted ``developer_mode``, ``log_detail`` the persisted
    log detail ("normal", "debug" or "detailed").

    The flag sets BOTH developer mode and log verbosity and overrides both
    settings **in both directions** (``--dev 0`` forces off and INFO), so
    "absent" must differ from ``--dev 0`` (``default=None``). Without a flag the
    two settings decide independently. An unknown log detail counts as normal.

    Pure; tested in tests/main_app_test.py.
    """
    level = dev if dev is not None else debug_legacy
    if level is None:
        return LOG_DETAIL_LEVELS.get(log_detail, 0), bool(setting), "setting"
    source = "--dev" if dev is not None else "--debug (deprecated)"
    return level, level > 0, source


def log_level_for(verbosity):
    """The logging level for a resolved verbosity: 2 DEBUG_DETAILED (it shows
    the debug_detailed lines, e.g. window-report receipts), 1 DEBUG, else INFO.
    The headless daemon and the forwarder use it; the tray app maps the same
    way inside PolyHost."""
    from polyhost.util.log_util import DEBUG_DETAILED  # Qt-free
    if verbosity > 1:
        return DEBUG_DETAILED
    return logging.DEBUG if verbosity > 0 else logging.INFO


def _setup_startup_logging(debug=0):
    """Configure a persistent diagnostic log for the **pre-GUI launch phase**.

    The phase before ``PolyHost``/``HeadlessHost`` set up logging (daemon
    spawn/attach, autostart, single-instance lock) used ``print()``, which is a
    no-op under ``pythonw.exe``. This writes it to ``startup_log.txt``.

    Own logger with ``propagate=False``: touching the root here would make the
    later ``logging.basicConfig`` a no-op and break ``host_log.txt``.

    Stdlib-only / Qt-free. Returns the configured logger.
    """
    from logging.handlers import RotatingFileHandler

    slog = logging.getLogger("PolyHostStartup")
    slog.setLevel(logging.DEBUG if debug else logging.INFO)
    slog.propagate = False
    if slog.handlers:  # idempotent if main() is ever re-entered (tests)
        return slog

    fmt = logging.Formatter("[%(asctime)s] %(levelname)-7s %(message)s")
    try:
        fh = RotatingFileHandler(
            filename="startup_log.txt", maxBytes=1 * 1024 * 1024, backupCount=2,
            encoding="utf-8")
        fh.setFormatter(fmt)
        slog.addHandler(fh)
    except OSError:
        # A read-only cwd shouldn't stop the app from launching.
        pass

    # Mirror to the console too, but only when there's a real stream to write to
    # — under pythonw.exe sys.stdout is None and a StreamHandler would raise.
    if getattr(sys, "stdout", None) is not None:
        sh = logging.StreamHandler(stream=sys.stdout)
        sh.setFormatter(fmt)
        slog.addHandler(sh)
    return slog

# The taskbar groups buttons by AppUserModelID; without one Windows uses the
# host executable (pythonw.exe), so the button shows the Python icon whatever
# setWindowIcon() says. Windows counterpart of setDesktopFileName() on Linux.
#
# STABLE: Windows keys pinned buttons and jump lists off this string; changing
# it orphans a pinned icon.
WINDOWS_APP_ID = "PolyTasten.PolyKybd.PolyHost.1"


def set_windows_app_id(log=None, app_id=WINDOWS_APP_ID):
    """Claim a taskbar identity on Windows. Returns True when it was set.

    Must run before the first window is created; a window already on screen keeps
    the identity it was born with. Never raises: this is cosmetic, and an exception
    here would take the tray down before it ever appeared."""
    if sys.platform != 'win32':
        return False
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
        return True
    except Exception as e:  # noqa: BLE001 - a wrong taskbar icon must not be fatal
        if log is not None:
            log.debug("Could not set the Windows AppUserModelID (%s): %s", app_id, e)
        return False


def main(launch_monotonic=None, post_bootstrap_monotonic=None):
    parser = argparse.ArgumentParser(
                    prog='PolyHost',
                    usage='%(prog)s [options]',
                    description='Communication with your PolyKybd')
    parser.add_argument('--portable', default=False, action='store_true',
                        help='Do not add an autorun entry to your system')
    parser.add_argument('--dev', nargs='?', type=int, const=1, default=None, choices=[0, 1, 2],
                        help='Developer mode + log verbosity: 0 (off), 1 (basic, the default when '
                             'the flag is given bare), 2 (detailed). Reveals the Developer submenu '
                             'and the dev_ settings, and turns on debug logging. Overrides the '
                             'developer_mode and log_detail settings in BOTH directions '
                             '(--dev 0 forces both off).')
    # Deprecated alias for --dev, kept so existing shortcuts / autostart entries /
    # scripts keep working. Same 0/1/2 shape; resolved together in resolve_dev().
    parser.add_argument('--debug', dest='debug_legacy', type=int, default=None, choices=[0, 1, 2],
                        help=argparse.SUPPRESS)
    parser.add_argument('--ignore-version', default=False, action='store_true',
                        help='Skip firmware version/protocol compatibility check (use as a last resort if the keyboard cannot connect due to a version mismatch)')
    parser.add_argument('--headless', default=False, action='store_true',
                        help='Run the operational core + control socket with no GUI (no Qt). Drive it with the polyctl CLI.')
    parser.add_argument('--connect', nargs='?', const='', default=None, metavar='ENDPOINT',
                        help='Run the tray GUI as a CLIENT of an already-running core over the '
                             'control socket (H4a), instead of owning the device in-process. '
                             'Optionally pass a socket path; omit for the default endpoint.')
    parser.add_argument('--daemon', dest='daemon', action='store_true', default=None,
                        help='Daemon-by-default (H4b): run the operational core in a separate '
                             'headless daemon and attach this GUI to it as a client (spawning the '
                             'daemon if none is running). Overrides the daemon_mode setting.')
    parser.add_argument('--no-daemon', dest='daemon', action='store_false',
                        help='Force the legacy in-process GUI even if the daemon_mode setting is on.')
    parser.add_argument('--no-autostart', default=False, action='store_true',
                        help='Internal: skip autostart registration/removal. Used for the '
                             'GUI-spawned headless daemon so it does not touch the GUI autostart entry.')
    parser.add_argument('--host', help='Specify a host where the PolyKybd is physically connected to')
    parser.add_argument('--host-file', help='Path to a file containing the host IP, written by a session hook (see folder autorun_forwarder for examples). This option has higher priority than `--host`.')
    parser.add_argument('--detect-host', default=False, action='store_true',
                        help='Forwarder: find the keyboard computer\'s address from the '
                             'NoMachine (port 4000) or Remote Desktop (port 3389) connection '
                             'to this computer. Use it instead of --host or --host-file; '
                             'with one of them, it only fills in when they name no host.')
    parser.add_argument('--no-forwarder', default=False, action='store_true',
                        help='Ignore the start_as_forwarder setting for this run and start in '
                             'keyboard mode. --host, --host-file and --detect-host still '
                             'start a forwarder.')
    parser.add_argument('--report-rpc', default=False, action='store_true',
                        help='Forwarder: push the active window over the authenticated, '
                             'version-gated window-report network endpoint (H4d) instead of the '
                             'legacy unauthenticated plaintext TCP relay. The target host must '
                             'have window_report_network_enabled set.')
    parser.add_argument('--report-port', type=int, default=None,
                        help='Forwarder (--report-rpc): port of the window-report endpoint '
                             '(default: the built-in WINDOW_REPORT_PORT).')
    parser.add_argument('--report-authkey-file',
                        help='Forwarder (--report-rpc): path to a file holding the target '
                             "daemon's window-report authkey (its polykybd-winreport.authkey, "
                             'copied from the keyboard machine). Required across machines; if '
                             "omitted, this machine's local key is used (same-machine only).")
    args=parser.parse_args()
    # Developer mode + log verbosity (see resolve_dev). A GUI-spawned daemon gets
    # no flag and reads the same settings file. read_setting, because
    # PolySettings() would rewrite the config before the launch path is known.
    from polyhost.settings import read_setting  # Qt-free
    # A forwarder: it reports to a keyboard computer named, or found, by one of these,
    # or because the start_as_forwarder setting is on and no option names a mode
    # (services/start_mode.py). ⚠️ Decided before anything reads forwarder_mode.
    from polyhost.services import start_mode
    forwarder_by_setting = start_mode.forwarder_from_setting(
        host=args.host, host_file=args.host_file, detect_host=args.detect_host,
        headless=args.headless, connect=args.connect, no_forwarder=args.no_forwarder,
        setting=read_setting(start_mode.SETTING, False))
    if forwarder_by_setting:
        args.detect_host = True
    forwarder_mode = bool(args.host or args.host_file or args.detect_host)
    verbosity, developer, dev_source = resolve_dev(
        args.dev, args.debug_legacy, read_setting("developer_mode", False),
        read_setting("log_detail", "normal"))

    # Pillow logs every PNG chunk at DEBUG, which floods the log under --dev.
    logging.getLogger("PIL").setLevel(logging.INFO)
    # comtypes logs every COM pointer release at DEBUG (~150 lines per harvest on
    # Windows); the shortcut fetcher logs the outcome itself.
    logging.getLogger("comtypes").setLevel(logging.INFO)

    # Diagnostic log for the pre-GUI launch phase (works under pythonw, where
    # print() is a silent no-op). Captures the daemon decision, autostart, and
    # single-instance handling that otherwise leave no trace when a launch fails.
    import platform as _platform
    slog = _setup_startup_logging(verbosity)
    from polyhost._version import __version__ as _ver  # Qt-free
    slog.info("PolyKybdHost %s launching | platform=%s %s | interpreter=%s | argv=%s",
              _ver, _platform.system(), _platform.release(), sys.executable, sys.argv[1:])
    slog.info("Developer mode=%s (source=%s), log verbosity=%d", developer, dev_source, verbosity)
    # Names the build, not just the version: every commit between two releases
    # reports the same number. Two short git calls when the install is a checkout.
    from polyhost.services.build_info import banner as _build_banner  # Qt-free
    slog.info("%s", _build_banner())
    if sys.version_info < (3, 11):
        # requirements.txt keeps Pillow on 12.x here: 13.x needs Python 3.11+.
        slog.warning("Python %s: Pillow 13 (CVE fixes up to 12.3.0) needs Python 3.11 or "
                     "newer, so this install stays on Pillow 12.x. Create the virtual "
                     "environment with Python 3.11+ to get the fixes.",
                     _platform.python_version())
    # Crash capture, as early as possible and for every launch path: under pythonw
    # an unhandled exception or hard fault leaves no trace.
    from polyhost.util import crash_log
    crash_log.install(slog)
    # Windows: run above NORMAL so the window tick and the tray still answer
    # while another program keeps every core busy (field report, 2026-12-16).
    from polyhost.util.process_priority import raise_priority
    raise_priority(slog)
    if args.debug_legacy is not None:
        slog.warning("--debug is deprecated; use --dev %d instead.", args.debug_legacy)
    # Pre-logging timing: bootstrap and import time. If both are small, the rest
    # of the "desktop -> tray" gap is the logon task and interpreter cold start.
    if launch_monotonic is not None:
        now = time.monotonic()
        boot_ms = ((post_bootstrap_monotonic or now) - launch_monotonic) * 1000
        imports_ms = (now - (post_bootstrap_monotonic or launch_monotonic)) * 1000
        slog.info("Startup timing: dependency-bootstrap %.0f ms, pre-logging imports %.0f ms "
                  "(process-start -> here %.0f ms)",
                  boot_ms, imports_ms, (now - launch_monotonic) * 1000)

    # --connect: an EXPLICIT client launch. `client_mode` is the runtime flag
    # (daemon-by-default may set it too); only `explicit_connect` suppresses
    # autostart registration.
    explicit_connect = args.connect is not None
    client_mode = explicit_connect
    endpoint = args.connect or None

    # Daemon-by-default: for a plain GUI launch (no --headless / --connect /
    # --host) run the core in a SEPARATE headless daemon (spawned if needed) and
    # attach as a client. Controlled by the daemon_mode setting
    # (--daemon/--no-daemon). Only flips client_mode and resolves the
    # single-instance lock like --connect.
    daemon_handled_instance = False
    # Connect the GUI to the daemon in the background (tray appears immediately,
    # fills in once the daemon is live) instead of blocking startup — set only
    # when we spawn a fresh daemon, which takes a moment to bind its socket.
    defer_connect = False
    # Flags for a daemon we will spawn AFTER the heavy GUI imports load (so the
    # daemon's cold import doesn't contend with PyQt5 for CPU/disk/AV). None
    # means "no spawn pending".
    pending_daemon_spawn = None
    is_plain_gui = not (args.headless or explicit_connect or forwarder_mode)
    # One tray icon per user, checked HERE, before the spawn decision. A client
    # GUI never owns the control endpoint, and the spawn waits for the PyQt imports
    # (~9 s cold) while `probe_existing` answers STALE, so a second launch in that
    # window also spawned and showed a tray.
    # `--connect` is excluded: extra client GUIs are supported.
    gui_claim = None
    # The forwarder gets the same one-per-user rule from a lock of its own (it
    # may run beside the tray app). Held in `gui_claim` so the post-update
    # relaunch below drops it before the replacement starts.
    if forwarder_mode and not args.headless:
        from polyhost.server.instance import claim_forwarder, EndpointBusy
        try:
            gui_claim = claim_forwarder()
        except EndpointBusy:
            slog.warning("Another PolyKybdHost forwarder is already running; exiting.")
            print("PolyKybdHost forwarder is already running. Exiting.")
            sys.exit(0)
    if is_plain_gui:
        from polyhost.server.instance import claim_gui, EndpointBusy
        try:
            gui_claim = claim_gui()
        except EndpointBusy:
            slog.warning("Another PolyKybdHost tray is already running; exiting.")
            print("PolyKybdHost is already running (tray). Exiting.")
            sys.exit(0)
        if args.daemon is None:
            from polyhost.settings import PolySettings  # Qt-free
            daemon_mode = bool(PolySettings().get("daemon_mode"))
        else:
            daemon_mode = args.daemon
        slog.info("Daemon-by-default: daemon_mode=%s (source=%s)", daemon_mode,
                  "--daemon/--no-daemon" if args.daemon is not None else "setting")
        if daemon_mode:
            from polyhost.server import daemon_launch as dl
            from polyhost.server.instance import probe_existing
            outcome = probe_existing()
            action = dl.decide_startup_mode(outcome, True)
            slog.info("Control-endpoint probe=%s -> startup action=%s", outcome, action)
            if action == dl.DEFER:
                slog.warning("Control endpoint is in use but not answering compatibly; "
                             "exiting rather than starting a second host.")
                print("PolyKybdHost control endpoint is in use but not answering "
                      "compatibly. Exiting rather than starting a second host. "
                      "Restart the running instance if this is unexpected.")
                sys.exit(0)
            elif action == dl.CLIENT:
                slog.info("A core daemon is already live; attaching this GUI as a client.")
                print("Attaching to the running PolyKybdHost core (daemon mode).")
                client_mode, endpoint, daemon_handled_instance = True, None, True
            elif action == dl.SPAWN_CLIENT:
                # Spawn after the GUI's heavy imports, so the daemon's cold import does not
                # compete with them; RemoteCore connects in the background once it binds.
                slog.info("No core daemon running; will spawn one after the GUI imports load.")
                print("Starting the PolyKybdHost core daemon...")
                client_mode, endpoint, daemon_handled_instance = True, None, True
                defer_connect = True
                pending_daemon_spawn = _spawned_daemon_flags(args, verbosity)

    # Autostart: --portable removes it; --connect and the GUI-spawned daemon
    # (--no-autostart) leave it alone; everything else registers. The GUI owns the
    # daemon's lifecycle, so the daemon must NOT register.
    if args.portable or explicit_connect or args.no_autostart:
        if args.portable:
            existing = get_autostart_status()
            if existing != "none":
                slog.info("Portable mode: removing existing autostart (%s).", existing)
                print(f"Portable mode: removing existing autostart ({existing}).")
                remove_autostart()
        else:
            slog.info("Autostart registration skipped (%s).",
                      "--connect client" if explicit_connect else "--no-autostart daemon")
    else:
        # Runs PowerShell on Windows (slow) and nothing waits for it: background
        # thread. Qt-free.
        import threading as _threading

        def _register_autostart():
            try:
                from polyhost.services import start_mode
                method = setup_autostart_for_app(
                    __file__, start_mode.strip_options(sys.argv[1:]))
                slog.info("Autostart registration: %s", method)
            except Exception:
                slog.exception("Autostart registration failed")

        _threading.Thread(target=_register_autostart, name="autostart-register",
                          daemon=True).start()

    # Single-instance lock: the control socket is the lock. If a PolyHost already
    # serves it, defer; otherwise clear a stale socket and become the host.
    # Excluded: forwarder (--host), client mode (--connect), and the
    # daemon-by-default block above (already resolved).
    #
    # `claim_instance` holds an OS file lock over probe -> clear-stale for the
    # life of the process. Taken before any device code: on macOS the keyboard
    # open is exclusive, and the loser of the old race took the device from the
    # winner. Passed to run_headless rather than re-taken (a
    # second claim would block on our own lock).
    instance_claim = None
    if not (forwarder_mode or client_mode or daemon_handled_instance):
        from polyhost.server.instance import claim_instance, EndpointBusy, LIVE, LOCKED
        try:
            instance_claim = claim_instance()
        except EndpointBusy as e:
            if e.outcome == LIVE:
                slog.warning("Another PolyKybdHost already serves the control socket; exiting.")
                print("PolyKybdHost is already running (control socket answered). Exiting.")
                sys.exit(0)
            if e.outcome == LOCKED:
                # A sibling host is mid-startup and has the lock but has not
                # bound yet. Nothing is wrong — it is simply not our turn.
                slog.info("Another PolyKybdHost is starting up (holds the instance "
                          "lock); exiting rather than starting a second host.")
                print("PolyKybdHost is already starting. Exiting.")
                sys.exit(0)
            # INCOMPATIBLE / AUTH_MISMATCH: a real process owns the endpoint but
            # we can't speak to it. Don't unlink its socket and fight over the
            # HID device — defer and let the user sort out the version/key.
            slog.warning("Control endpoint in use (%s) but not answering compatibly; exiting.",
                         e.outcome)
            print(f"PolyKybdHost control endpoint is in use ({e.outcome}) but not "
                  "answering compatibly. Exiting rather than starting a second "
                  "host. Restart the running instance if this is unexpected.")
            sys.exit(0)
        slog.info("Single-instance lock: claimed the control endpoint.")

    if args.headless:
        # No Qt in this process — import nothing Qt-dependent.
        slog.info("Launch path: headless daemon (no Qt).")
        print("Executing PolyHost (headless)...")
        from polyhost.headless import run_headless
        run_headless(log_level_for(verbosity), ignore_version=args.ignore_version, developer=developer,
                     claim=instance_claim)
        crash_log.note_clean_exit(slog, "headless daemon")
        sys.exit(0)

    # GUI / forwarder paths: import Qt lazily, only here.
    from PyQt5.QtWidgets import QApplication
    # Tell the desktop shell who this process is BEFORE the first window exists;
    # otherwise it falls back to the icon of pythonw.exe.
    if sys.platform.startswith('linux'):
        QApplication.setDesktopFileName('PolyHost')
        # ⚠️ X11 WM_CLASS comes from the application NAME, read at the first window.
        # Unset it is argv[0] (`__main__.py`), and GNOME (matching XWayland windows to
        # `.desktop` entries by WM_CLASS) showed a grey gear for forwarder dialogs; the
        # GNOME Wayland reporter passes it as the app name, so the ESC mark was lost
        # too. `PolyHost.__init__` sets the same name.
        QApplication.setApplicationName('PolyHost')
        # On KDE, route native file dialogs through xdg-desktop-portal so the
        # picker is the modern Plasma dialog (our pip Qt has no KDE plugin).
        # Must run before the QApplication instance below reads the env.
        from polyhost.gui import file_dialogs
        file_dialogs.maybe_set_portal_platformtheme()
    elif sys.platform == 'win32':
        set_windows_app_id(slog)

    # UI language for the tray app and the forwarder, resolved before the first
    # widget (layout direction is read at widget creation). Each machine follows
    # its own OS.
    from polyhost import i18n
    from polyhost.gui import i18n_qt
    i18n_qt.prepare(read_setting("ui_language", i18n.SETTING_AUTO))

    if forwarder_mode:
        from polyhost.forwarder import PolyForwarder
        addr = (args.host or (f"IP set in {args.host_file}" if args.host_file
                              else "the Remote Desktop or NoMachine client"))
        slog.info("Launch path: forwarder -> %s", addr)
        print(f"Executing Forwarder. Sending to {addr}.")
        # A forwarder paired with the keyboard computer (services/forwarder_pairing.py)
        # uses the authenticated RPC mode with the paired key, without flags; the
        # flags still take priority.
        from polyhost.services.forwarder_pairing import paired_key_file
        paired = paired_key_file()
        report_rpc = args.report_rpc or paired is not None
        authkey_file = args.report_authkey_file or (paired if report_rpc else None)
        if paired and not args.report_authkey_file:
            slog.info("Forwarder: paired with the keyboard computer, using RPC mode")
        app = PolyForwarder(log_level_for(verbosity), args.host, args.host_file,
                            report_rpc=report_rpc, report_port=args.report_port,
                            report_authkey_file=authkey_file,
                            detect_host=args.detect_host,
                            launched_by_setting=forwarder_by_setting)
    else:
        from polyhost.host import PolyHost
        # Spawn the deferred daemon now — AFTER the heavy GUI imports above, so
        # its cold import doesn't slow the tray's appearance. On spawn failure
        # fall back to owning the device in-process (mirrors the old behavior).
        if pending_daemon_spawn is not None:
            from polyhost.server import daemon_launch as dl
            spawned = dl.spawn_headless_daemon(extra_args=pending_daemon_spawn, log=slog)
            if spawned is not None:
                slog.info("Core daemon (pid %s) spawned; attaching as a client "
                          "(connecting in the background).", getattr(spawned, "pid", "?"))
                print("Core daemon starting; the tray will connect as soon as it's up.")
            else:
                slog.warning("Could not spawn the core daemon; running in-process instead.")
                print("Could not start the core daemon; running in-process instead.")
                # CLAIM the endpoint before owning the device: this path skipped the claim
                # block above, and a bare probe-then-clear lets two GUIs whose spawns failed
                # both open the keyboard. claim_instance probes and clears under the lock.
                from polyhost.server.instance import claim_instance, EndpointBusy
                busy_outcome = None
                try:
                    instance_claim = claim_instance()
                    # Keep the binding: the claim holds an OS file lock while alive. The log line
                    # also answers "why did my second instance exit".
                    slog.debug("Instance claim held (%s).", instance_claim.path)
                except EndpointBusy as e:
                    busy_outcome = e.outcome
                fallback = dl.decide_spawn_failure_fallback(busy_outcome)
                if fallback == dl.FALLBACK_IN_PROCESS:
                    client_mode, defer_connect = False, False
                elif fallback == dl.FALLBACK_CLIENT:
                    slog.info("A core daemon is serving the endpoint after all; "
                              "staying a client instead of going in-process.")
                else:
                    slog.warning("Control endpoint is in use (%s); exiting rather than "
                                 "starting a second host.", busy_outcome)
                    print("PolyKybdHost control endpoint is in use. Exiting.")
                    sys.exit(0)
        if client_mode:
            slog.info("Launch path: GUI as client of a running core (endpoint=%s).",
                      endpoint or "default")
            print("Executing PolyHost (client of a running core)...")
        else:
            slog.info("Launch path: GUI owning the device in-process.")
            print("Executing PolyHost...")
        try:
            app = PolyHost(logging.DEBUG if verbosity>0 else logging.INFO, verbosity, developer,
                           ignore_version=args.ignore_version, dev_source=dev_source,
                           client_mode=client_mode, endpoint=endpoint,
                           connect_retry=defer_connect)
        except Exception:
            # PolyHost configures its own host_log.txt; if it dies during
            # construction (e.g. the client can't reach the daemon) that file may
            # never be written, so record it in the startup log too.
            slog.exception("PolyHost construction failed")
            raise

    # Qt's own catalog needs the QApplication, which the constructor made.
    i18n_qt.install_qt_translator(app)
    slog.info("Handoff complete; entering the Qt event loop.")
    rc = app.exec_()
    # The counterpart to the crash_log session marker: a launch with no matching
    # clean-exit line was killed or crashed.
    crash_log.note_clean_exit(slog, "Qt event loop", rc)
    # Re-exec into a freshly installed version only after the event loop has
    # unwound, not via os.execv inside a Qt slot. A tray process relaunches as a
    # detached child with a new pid (`_relaunch_after_update`) and never returns.
    if getattr(app, "wants_restart", False):
        del app  # let the QApplication release its X/tray/D-Bus resources first
        _relaunch_after_update(gui_claim, instance_claim)
    sys.exit(rc)


def _relaunch_after_update(*claims):
    """Release every claim this process holds, then relaunch with a new pid.

    `restart_app(new_process=True)` spawns a detached child before exiting, so
    a held claim would turn the replacement away. The endpoint claim matters
    most: `claim_instance()` tries once and does not wait (unlike
    `claim_gui()`). `headless._restart_if_requested` does the same for the
    daemon.

    A new pid, not os.execv: Qt's D-Bus tray icon name has the pid, and GNOME's
    AppIndicator showed no icon after an exec. Never
    returns.
    """
    from polyhost.services.updater import restart_app
    for claim in claims:
        if claim is not None:
            claim.release()
    restart_app(new_process=True)


def _spawned_daemon_flags(args, verbosity=0):
    """Flags to pass to a GUI-spawned headless daemon.

    Propagates --dev / --ignore-version and adds --no-autostart (the GUI owns
    autostart). ``verbosity`` is RESOLVED (see resolve_dev), so ``--debug``
    reaches the daemon as ``--dev``.

    ⚠️ The flag is passed whenever it was GIVEN, including ``--dev 0``:
    otherwise the daemon falls back to the persisted ``developer_mode`` and could
    re-enable ``allow_key_injection``. With no flag, nothing is passed.
    """
    flags = ["--no-autostart"]
    if args.dev is not None or args.debug_legacy is not None:
        flags += ["--dev", str(verbosity)]
    if args.ignore_version:
        flags.append("--ignore-version")
    return flags
