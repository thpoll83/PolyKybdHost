import argparse
import logging
import sys
import time

# NOTE: Qt (PyQt5) and the Qt-dependent classes (PolyHost / PolyForwarder)
# are imported LAZILY inside the GUI branch of main() so that
# `--headless` runs in a process that never imports Qt (M2). Keep the
# top level Qt-free — guarded by tests/headless/headless_entry_test.py.
from polyhost.services.add_to_startup import setup_autostart_for_app, remove_autostart, get_autostart_status


# `log_detail` setting value -> log verbosity (the --dev level it stands for).
LOG_DETAIL_LEVELS = {"normal": 0, "debug": 1, "detailed": 2}


def resolve_dev(dev, debug_legacy, setting, log_detail="normal"):
    """Resolve ``--dev`` / the deprecated ``--debug`` / the ``developer_mode``
    and ``log_detail`` settings into ``(verbosity, developer, source)``.

    ``dev``/``debug_legacy`` are the parsed flag values (``None`` = flag absent),
    ``setting`` the persisted ``developer_mode`` bool and ``log_detail`` the
    persisted log detail ("normal", "debug" or "detailed").

    The flag carries BOTH meanings (developer surface + log verbosity) and wins
    over both settings **in both directions**, so ``--dev 0`` forces developer
    mode off and the log to INFO for one run — that is why "flag absent" must
    stay distinguishable from ``--dev 0`` (hence ``default=None``). With no flag
    the two settings decide independently: developer mode is about the tools
    shown, log detail about log volume. An unknown log detail counts as normal.

    Pure — unit-tested in tests/main_app_test.py.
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

    Everything before ``PolyHost``/``HeadlessHost`` configures logging — the
    daemon spawn/attach decision, autostart registration, the single-instance
    lock — previously only used bare ``print()``. On Windows the tray GUI runs
    under ``pythonw.exe``, where ``sys.stdout``/``sys.stderr`` are ``None`` and
    ``print()`` is a silent no-op, so when a launch went wrong (daemon failed to
    come up, instance deferred, autostart errored) there was **no trace
    anywhere** to diagnose it from.

    This writes that phase to ``startup_log.txt`` (next to ``host_log.txt`` /
    ``daemon_log.txt``) regardless of console availability. It uses its own
    dedicated logger with ``propagate=False`` so it never collides with the
    root-logger ``logging.basicConfig`` that ``PolyHost``/``HeadlessHost`` run
    later (``basicConfig`` is a no-op once the root has handlers — touching the
    root here would silently break ``host_log.txt``).

    Stdlib-only / Qt-free so it stays usable from the top-level launch path.
    Returns the configured logger.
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

# The taskbar groups buttons by AppUserModelID, and a process that never sets one
# is identified by its host executable instead -- pythonw.exe -- so the button shows
# the PYTHON icon however good the window icon is. That is why this is not fixed by
# setWindowIcon(): IconStateManager already sets a real app icon at startup (its
# constructor runs update() with dirty_flag set), and the title bar is correct; only
# the taskbar button was wrong. The Linux half of the same question has been answered
# by setDesktopFileName() all along -- this is its Windows counterpart.
#
# Reverse-DNS-ish, four fields, and STABLE: Windows keys pinned buttons and jump
# lists off this string, so changing it later orphans a user's pinned icon.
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
    # Developer mode + log verbosity (see resolve_dev): the flag overrides the
    # persisted developer_mode and log_detail settings in both directions; with
    # no flag each setting decides its own half. A GUI-spawned daemon gets no
    # flag then and reads the same two settings from the same file. Read via
    # the file-only helper — PolySettings() would create/rewrite the config and
    # dump every key before we even know the launch path.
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

    # Pillow logs every PNG chunk at DEBUG ("STREAM b'IDAT' …", "Importing
    # PngImagePlugin"); under --dev that floods the host log (and interleaves
    # with our lines) since overlay decode moved to Pillow. Cap the PIL logger
    # so our DEBUG output stays readable. Harmless when not debugging.
    logging.getLogger("PIL").setLevel(logging.INFO)
    # comtypes logs every COM pointer it releases at DEBUG: one line per UI
    # Automation element, ~150 per shortcut harvest on Windows, and nothing
    # in them says what the harvest found. The shortcut fetcher logs the
    # outcome itself ("Shortcut icons for 'firefox': 8 shortcut(s) ...").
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
    # Crash capture, as early as possible: under pythonw an unhandled exception
    # (PyQt aborts after the hook) or a hard fault leaves NO trace at all, which
    # is why a vanished tray icon could not be told apart from a live process
    # until someone listed the running pids (field, 2026-08-18). Installed here
    # so it covers every launch path — GUI, headless daemon and forwarder alike.
    from polyhost.util import crash_log
    crash_log.install(slog)
    # Windows: run above NORMAL so the window tick and the tray still answer
    # while another program keeps every core busy (field report, 2026-12-16).
    from polyhost.util.process_priority import raise_priority
    raise_priority(slog)
    if args.debug_legacy is not None:
        slog.warning("--debug is deprecated; use --dev %d instead.", args.debug_legacy)
    # Pre-logging timing: how long the dependency bootstrap and the imports
    # before this point took. If both are small, the rest of the "desktop ->
    # tray" gap is Windows firing the logon task + cold-starting the interpreter
    # (outside our control), not our startup code.
    if launch_monotonic is not None:
        now = time.monotonic()
        boot_ms = ((post_bootstrap_monotonic or now) - launch_monotonic) * 1000
        imports_ms = (now - (post_bootstrap_monotonic or launch_monotonic)) * 1000
        slog.info("Startup timing: dependency-bootstrap %.0f ms, pre-logging imports %.0f ms "
                  "(process-start -> here %.0f ms)",
                  boot_ms, imports_ms, (now - launch_monotonic) * 1000)

    # --connect: the user EXPLICITLY asked to run the GUI as a client of an
    # already-running core. `client_mode` is the *runtime* flag (it may also be
    # turned on below by daemon-by-default); `explicit_connect` records the
    # explicit request, which alone suppresses autostart registration.
    explicit_connect = args.connect is not None
    client_mode = explicit_connect
    endpoint = args.connect or None

    # Daemon-by-default (H4b): for a plain GUI launch (no --headless / --connect /
    # --host) optionally run the operational core in a SEPARATE headless daemon
    # and attach this GUI to it as a client — spawning the daemon if none is
    # running. Opt-in via the daemon_mode setting (overridable with
    # --daemon/--no-daemon). When off, the block is skipped and behavior is
    # identical to before. host.py is untouched: this only flips client_mode and
    # resolves the single-instance lock the same way --connect already does.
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
    # One tray icon per user, and the check happens HERE — before the spawn
    # decision below, not around it. Under daemon-by-default the GUI is a client
    # and never owns the control endpoint, so the endpoint lock cannot see a
    # second tray at all; and the daemon spawn is deferred until after the PyQt
    # imports load (~9 s cold), during which `probe_existing` keeps answering
    # STALE, so every GUI started in that window also decides to spawn a daemon
    # and also shows an icon. That is what a first-time macOS install looked
    # like: two launches 691 ms apart, two trays (2026-09-19). `--connect` is
    # excluded — an extra client GUI against a running core is a supported ask.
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
                # Don't spawn yet: defer until after the GUI's heavy imports
                # (PyQt5 / polyhost.host) have loaded, so the daemon's own cold
                # import doesn't compete with them for CPU/disk/antivirus and the
                # tray appears sooner. The actual spawn happens in the GUI branch
                # below; RemoteCore then connects in the background once it binds.
                slog.info("No core daemon running; will spawn one after the GUI imports load.")
                print("Starting the PolyKybdHost core daemon...")
                client_mode, endpoint, daemon_handled_instance = True, None, True
                defer_connect = True
                pending_daemon_spawn = _spawned_daemon_flags(args, verbosity)

    # Autostart: a portable run removes any existing entry; an explicit --connect
    # client and the GUI-spawned daemon (--no-autostart) leave autostart alone;
    # everything else (incl. a daemon-mode GUI, which still autostarts and brings
    # the daemon up) registers. The daemon's lifecycle is owned by the GUI, so
    # the daemon must NOT register its own autostart entry.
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
        # Registering autostart shells out to PowerShell on Windows (slow cold
        # starts for the scheduled task + Start-menu shortcut) and nothing in
        # startup depends on it completing — run it on a background thread so it
        # never delays the tray appearing. Qt-free, so it's safe off-thread.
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

    # Single-instance lock: the control socket is the lock. Guards both the
    # GUI and headless paths — if a PolyHost already serves the socket, defer
    # to it instead of fighting over the HID device; otherwise clear any stale
    # socket and become the host. Forwarder mode (--host) has no device and no
    # socket, client mode (--connect) WANTS the existing instance, and the
    # daemon-by-default block above already resolved the endpoint, so all are
    # excluded here.
    #
    # `claim_instance` takes an OS file lock across probe -> clear-stale, and
    # HOLDS it for the life of this process, so a second host starting in the
    # same millisecond is turned away instead of racing us to the bind. It is
    # taken here, before any device code runs: PolyCore.__init__ opens the
    # keyboard, and on macOS that open is exclusive — the loser of the old race
    # took the device away from the winner on its way down (field, 2026-09-19).
    # The claim is passed to run_headless rather than re-taken there: one
    # process, one claim (a second would block on this process's own lock).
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
    # Tell the desktop shell who this process is, BEFORE the first window exists.
    # Both branches answer the same question -- "which application do these windows
    # belong to?" -- and the answer is not the window icon: a shell that cannot
    # identify the app falls back to the icon of the executable hosting it, which
    # for us is pythonw.exe.
    # Important for XWayland icon matching
    if sys.platform.startswith('linux'):
        QApplication.setDesktopFileName('PolyHost')
        # ⚠️ The X11 WM_CLASS is built from the application NAME, not from the
        # desktop file name, and Qt reads it when the first window is created.
        # Unset, it falls back to argv[0] -- `__main__.py` under `python -m
        # polyhost` -- and GNOME, which matches an XWayland window to its
        # `.desktop` entry by WM_CLASS, showed a grey gear for every forwarder
        # dialog. The GNOME Wayland reporter hands the same class to the window
        # tracker as the app name, so the keyboard lost the ESC mark too.
        # `PolyHost.__init__` sets the same name; the forwarder never did.
        QApplication.setApplicationName('PolyHost')
        # On KDE, route native file dialogs through xdg-desktop-portal so the
        # picker is the modern Plasma dialog (our pip Qt has no KDE plugin).
        # Must run before the QApplication instance below reads the env.
        from polyhost.gui import file_dialogs
        file_dialogs.maybe_set_portal_platformtheme()
    elif sys.platform == 'win32':
        set_windows_app_id(slog)

    # The UI language, for the tray app and the forwarder alike: resolved here
    # because this is the one place both pass through before their first
    # widget exists, and the layout direction is read at widget creation.
    # Each machine follows its own OS, so a forwarder can run in a different
    # language from the keyboard machine.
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
                # CLAIM the endpoint before owning the device. This path skipped
                # the claim block above (daemon_handled_instance was true), and a
                # bare probe-then-clear is the same check-then-act the claim
                # exists to remove: two GUIs whose daemon spawn both failed would
                # both read the endpoint as stale, both unlink it and both open
                # the keyboard. claim_instance does the probe and the clear
                # itself, under the lock.
                from polyhost.server.instance import claim_instance, EndpointBusy
                busy_outcome = None
                try:
                    instance_claim = claim_instance()
                    # The BINDING is the point, not the value: the claim holds
                    # an OS file lock for as long as it is alive, so letting it
                    # go here would hand the endpoint to the next process while
                    # this one still owns the device. Logging the path keeps
                    # that visible to a reader (and to static analysis) and
                    # answers "why did my second instance exit" in a log.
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
    # A self-update that lands mid-session asks for a re-exec into the freshly
    # installed version. Do it here — after the event loop has fully unwound —
    # rather than calling os.execv from inside a Qt slot with the tray/timer
    # still live (the forwarder used to, and a transient execv failure then
    # left it dead with no relaunch). This mirrors the headless daemon, which
    # re-execs only after its run loop ends. Unlike the daemon, a tray process
    # relaunches as a detached child with a new pid
    # (`_relaunch_after_update`) and never returns.
    if getattr(app, "wants_restart", False):
        del app  # let the QApplication release its X/tray/D-Bus resources first
        _relaunch_after_update(gui_claim, instance_claim)
    sys.exit(rc)


def _relaunch_after_update(*claims):
    """Release every claim this process holds, then relaunch with a new pid.

    `restart_app(new_process=True)` spawns a DETACHED child and only then
    exits, so the two processes overlap, and a still-held claim would turn the
    replacement away at startup: "it doesn't start up again after the update",
    the exact failure the detached spawn exists to prevent. The endpoint claim
    matters most: an in-process tray (no daemon) holds it, and
    `claim_instance()` tries once and does not wait, unlike `claim_gui()`.
    `headless._restart_if_requested` does the same for the daemon.

    A new pid, not os.execv: Qt's D-Bus tray icon name carries the pid, and
    GNOME's AppIndicator extension showed no icon for the same name
    re-registered by the exec'd image (forwarder, 2026-10-13). Never returns.
    """
    from polyhost.services.updater import restart_app
    for claim in claims:
        if claim is not None:
            claim.release()
    restart_app(new_process=True)


def _spawned_daemon_flags(args, verbosity=0):
    """Flags to pass to a GUI-spawned headless daemon.

    Propagates the operational flags (--dev / --ignore-version) and adds
    --no-autostart so the daemon never registers or removes the GUI's autostart
    entry (the GUI owns the autostart lifecycle in daemon mode).

    ``verbosity`` is the RESOLVED level (see resolve_dev), so a launch via the
    deprecated ``--debug`` still reaches the daemon as ``--dev``.

    ⚠️ The flag travels whenever it was GIVEN, including ``--dev 0`` — the
    daemon re-resolves developer mode from its own argv, so omitting a falsey
    level would let it fall back to the persisted ``developer_mode`` setting and
    re-enable developer behaviour (notably ``allow_key_injection``, which lives
    in the core) against an explicit "off" for this run. With no flag at all we
    deliberately pass nothing, so the daemon reads the same setting file we did.
    """
    flags = ["--no-autostart"]
    if args.dev is not None or args.debug_legacy is not None:
        flags += ["--dev", str(verbosity)]
    if args.ignore_version:
        flags.append("--ignore-version")
    return flags
