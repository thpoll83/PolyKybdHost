# Autostart and the relaunch chain

How the app registers itself to start at login on each platform, and every way the
post-update relaunch has been broken. Moved out of `CLAUDE.md` on 2026-09-10: ~7 KB
read when you touch `services/add_to_startup.py` or `services/updater.py`.

**The Windows chain is the fragile one and it is fragile for recorded reasons.** A
per-user non-elevated logon scheduled task runs a `.bat` wrapper through
`wscript.exe` + a hidden-launch `.vbs`. Every hop earns its place: the task avoids
UAC and Explorer's Startup-folder throttling, the `.bat` ACTIVATES the venv (running
the venv interpreter directly drops `Scripts` from `PATH` and the app dies silently
— regressed once), and the `.vbs` keeps a console from flashing.

⚠️ **Every relaunch must be spawned DETACHED**, and on Windows a plain `Popen` is
exactly how "it doesn't start up again after the update" happens — the child either
inherits the exiting parent's console (closing that window kills it) or is given a
brand-new console window it then dies with. Use
`updater.detached_popen_kwargs()` / `spawn_detached()`.

---

- **Autostart** (`polyhost/services/add_to_startup.py`): `setup_autostart_for_app()` registers the app to start at login (called from `main_app.py` unless `--portable`).
  - **Windows**: prefers a per-user, **non-elevated logon scheduled task** (`RunLevel Limited` / `LogonType Interactive`, via PowerShell `Register-ScheduledTask`) — needs no admin/UAC and starts earlier than the Startup folder, which Explorer throttles. The task launches the **proven venv-activating `.bat` wrapper** (`create_windows_bat_wrapper`); do **not** swap this for a direct `pythonw -m polyhost` call — running the venv interpreter without activation drops the `Scripts` dir from `PATH` and the app dies silently (regressed once, see git history). The `.bat` is run **windowless** through `wscript.exe` + a hidden-launch `.vbs` (`create_windows_hidden_vbs`, window style 0) so no console flashes. Falls back to a Startup-folder shortcut if task creation is refused (locked-down Task Scheduler). Gotchas learned the hard way: `New-ScheduledTaskAction -Argument ''` is rejected — only pass `-Argument` when non-empty; and f-strings with backslashes in the expression part break on Python < 3.12.
  - **Linux**: `.desktop` autostart entry; **macOS**: `launchd` plist.
  - ⚠️ **The generated launchers live in `add_to_startup.launcher_dir()` (the
    platformdirs user config dir, beside `settings.yaml`) — NOT in the checkout.**
    They used to be `polyhost/start_polyhost.{bat,vbs,sh}` under a `.gitignore`
    entry, so **`git clean -xdf` deleted the exact file the registered logon task
    points at** and autostart silently stopped working: the task still reads
    `State: Ready` / `LastTaskResult: 0` and starts nothing at the next logon
    (field, 2026-08-05, on a repo that gets cleaned and branch-switched a lot).
    Nothing can detect it after the fact either — the only process that could
    report the breakage regenerates the launcher on its way up, so the broken
    window is exactly "cleaned, and not started since". The scripts carry absolute
    paths to the venv and repo root, so their own location is irrelevant to how
    they work. A launch on the new code re-registers the entry at the new path and
    deletes the in-checkout leftovers (`_remove_legacy_launchers`).
  - ⚠️ **Every relaunch in the update chain must be spawned DETACHED — on Windows a
    plain `Popen` is how the app "doesn't start up again after the update".** Three
    sites relaunch after a self-update: `updater.restart_app()`, the generated
    locked-file relay script (`_write_relay_script`), and the daemon's relay spawn
    (`headless._restart_if_requested`) — all three used a bare
    `Popen(..., close_fds=False)` (fixed 2026-08-05; the GUI's own relay spawn and
    `daemon_launch.spawn_headless_daemon` were already correct). Without
    `DETACHED_PROCESS` Windows does one of two things, both fatal: it hands the child
    the **exiting parent's console** (closing that window sends CTRL_CLOSE and kills
    the freshly restarted app — the same "console opens, closing it drops the
    connection" failure `create_windows_bat_wrapper` avoids with `pythonw`), or —
    when the parent has *no* console, which the detached daemon does not — it
    allocates a **brand-new console window** for the child. In daemon mode that is
    the whole chain: daemon → relay (new console) → restarted daemon (inherits it),
    while the GUI's own relaunch inherits the old GUI's console. One closed window
    then takes down the daemon *and* the tray, and `probe_existing` reads `stale` at
    the next launch. Use `updater.detached_popen_kwargs()` /
    `detached_creationflags()` (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`, stdio
    on DEVNULL) for anything that must outlive the process spawning it.
  - **Detaching the console does NOT escape a job object — `spawn_detached()` also
    tries `CREATE_BREAKAWAY_FROM_JOB`.** A VS Code debug session (and some
    terminals) launch the app into a job and tear the whole job down when the
    session ends; job membership is inherited, so a detached child still dies with
    it. A job that forbids breakaway fails the spawn with `ERROR_ACCESS_DENIED`
    (WinError 5), so it falls back to the plain detached spawn — never "no relaunch
    at all". Outside a job the flag is ignored, so the ordinary autostart/tray path
    is unaffected.
  - ⚠️ **On macOS and Linux a relaunch through `spawn_detached()` gets its own session
    (`start_new_session`, in `detached_popen_kwargs()`).** That covers the tray's
    relaunch and the fallback after a failed `os.execv`. The daemon's normal
    `os.execv` keeps its pid, session and process group, which is safe because no
    process exits. This is the POSIX form of the job object. A
    macOS login launch runs the app inside the LaunchAgent job, and launchd kills
    every process left in the job's process group when the job ends. Without
    `setsid` the relaunch was killed as soon as the old process exited, before it
    wrote a log line: no `launching` line in `startup.txt` and no `session start`
    in `crash.txt` after `Restarting: [...]` (macOS 13, 1.17.48 -> 1.19.11,
    2026-11-06). A closing terminal (SIGHUP) kills the group the same way.
  - **A relaunch inherits `sys.executable` forever, so it must be normalised to
    `pythonw.exe`** (`updater.relaunch_executable()`): one session started from a
    terminal (`python -m polyhost`) used to make *every* subsequent post-update
    restart console-owning, long after the autostart `.bat` (which correctly calls
    `pythonw`) was out of the picture. The 2026-08-05 field log shows exactly that —
    `Restarting: ['…\\Scripts\\python.exe', '-m', 'polyhost', …]`.
  - **The relay script logs to `startup_log.txt`**: it runs detached with stdio on
    DEVNULL, so its old `print(..., file=sys.stderr)` on a failed DLL copy went
    nowhere. It is the last step of an update — a silent failure there reads as "the
    app never came back" with no evidence at all.
  - **The downloaded update archive is checked before anything is copied**: its
    length, when announced, and its gzip CRC-32. GitHub publishes no digest for the
    source archive, so this finds a damaged file and not a changed one. What each
    download is checked against: [`update-integrity.md`](update-integrity.md).
  - **`updater.preflight()` runs at the top of `UpdateInstaller.run()`** — the one
    choke point the tray, the daemon (`PolyCore.install_update`) and `polyctl update
    install` all pass through. It checks the *copy* (install dir + temp dir writable,
    both `blocking`) **and the restart** (the relaunch interpreter, the autostart
    entry, both warnings): an update that copies perfectly and then can't relaunch is
    indistinguishable from "the app never came back", except that by then the tree is
    already rewritten. A blocker aborts **before the download**, so nothing has
    changed; warnings are logged *and* emitted as `update_progress` lines so they
    reach the tray dialog and the CLI, not just the log.
  - `get_autostart_status()` reports which mechanism is in place (printed at startup); `remove_autostart()` tears all of them down. `--portable` removes any existing entry rather than just skipping registration.
  - ⚠️ **The Windows task is named `PolyHost` (`APP_NAME`), NOT `PolyKybdHost`** — so
    `Get-ScheduledTask -TaskName PolyKybdHost*` returns nothing on a perfectly healthy
    install and reads as "autostart is gone" (field, 2026-08-05). The check is
    `Get-ScheduledTask -TaskName PolyHost` / `schtasks /query /tn PolyHost`
    (`windows_task_exists`), with `Get-ScheduledTaskInfo -TaskName PolyHost` for
    `LastRunTime`/`LastTaskResult`. Same name for the Startup-folder `.lnk` and the
    Start-menu launcher.
  - `_install_windows_autostart` **verifies the task by querying it back** before
    reporting `"scheduled task (at logon)"`; that string is what the startup log
    prints, and a PowerShell exit code only says `Register-ScheduledTask` didn't
    raise. A "registered" task that isn't queryable now falls back to the
    Startup-folder shortcut instead of leaving no autostart at all.

## Updates, autostart and daemon mode

- **GUI self-update must be applied by the DAEMON, not the client (daemon-by-default).**
  In daemon mode the tray GUI is a `--connect` client and a separate `--headless`
  daemon owns `PolyCore` — and therefore the **protocol gate** (its loaded
  `_version.__protocol__`). So the tray's "Check for updates → install" routes the
  install through the daemon over RPC (`RemoteCore.install_update` → `M_UPDATE_INSTALL`
  → `PolyCore.install_update`), letting the daemon overwrite the files and **re-exec
  itself** (`headless.py` `_on_update_event`). It must **not** run `UpdateInstaller`
  in the GUI process: that refreshed only the client while the daemon kept running the
  pre-update code, so the daemon stayed on the OLD `__protocol__` and its `FEATURE_MIN_PROTOCOL`
  table (historically it *rejected* the keyboard with *"Protocol mismatch, please update"*;
  under the range-connect model it instead keeps the keyboard on the old capability set —
  newer features disabled, status stuck on "update the host app") until manually restarted
  (field 2026-07). After the daemon re-execs, `PolyHost._on_update_done` (client mode)
  waits for the control endpoint to go **down → back LIVE** (`_await_daemon_restart_then_relaunch`)
  before relaunching the GUI — relaunching immediately would re-attach to the still-up
  **old** daemon (the bug) or race the re-exec and spawn a second daemon. The daemon's
  `update_*` **core events are dicts** (`{"pct","msg"}` / `{"relay_path"}` / `{"msg"}`)
  while the legacy in-GUI `UpdateInstaller` emits tuples/strings — `_on_job_done`
  normalizes both. The `polyctl update install` path already restarted the daemon
  correctly; only the tray menu path was broken.

- **An update installs the release that is the latest at that moment** (field report,
  2026-12-22: the offer was found in the morning and accepted hours later, so a second
  update followed). Two checks do this:
  - A click on the host row, the firmware row or an update balloon always asks GitHub
    first, also when the session already knows a release. If GitHub does not answer, the
    known release is offered.
  - The confirm dialog can stay open for hours, so `UpdateInstaller(on_newer=…)` asks
    again before the download and changes the progress headline when it switches. In
    client mode `PolyCore.install_update` already resolves the release itself. `FwUpDownloader(on_newer=…)` asks again too, but it does not switch: the firmware
    dialog lists the keymap changes of one version, so the host shows the dialog again
    for the newer release and nothing is downloaded until the user accepts it.
- ⚠️ **The 6 h throttle stamps belong to the host version that wrote them**
  (`claim_automatic_check`, keys `checked_at_by` / `fw_checked_at_by`). A found firmware
  release is in memory only, so the restart after a host update loses it, and with the old
  stamp the new host did not offer the firmware for up to 6 h. In client mode
  `_check_updates_on_connect` starts the check when the daemon reports the keyboard.

- **Autostart registration and the post-update relaunch chain are
  [`docs/autostart.md`](autostart.md).** `setup_autostart_for_app()` is called
  from `main_app.py` unless `--portable`; Windows uses a non-elevated logon
  scheduled task driving a venv-activating `.bat` through a hidden-launch `.vbs`,
  Linux a `.desktop` entry, macOS a `launchd` plist. Six things stay here:
  - ⚠️ **Registering macOS autostart must NEVER run `launchctl`.** The plist carries
    `RunAtLoad`, so `launchctl load` starts the job *immediately* — and
    `add_to_startup()` only ever runs from an already-running PolyHost, so the load
    started a **second copy of the app**. That is the whole of the "suddenly two host
    icons" report from a first-time macOS install (2026-09-19): two trays 691 ms
    apart, two core daemons, and the daemon that lost the bind race dying on
    `EADDRINUSE` *after* it had already opened the keyboard — which, because the
    macOS HID open is exclusive, left the winner unable to talk to the board for the
    next 50 minutes. `launchctl unload` is the mirror hazard: when launchd is what
    started this process, unloading our own job kills us. Writing the plist is
    enough; launchd loads `~/Library/LaunchAgents` at the next login, which is the
    only moment autostart is meant to fire. **The tell that registration is
    self-starting: the second process appears a few ms BEFORE the first one logs
    "Autostart registration: ...", because that line is written after
    `subprocess.run` returns and launchd has already exec'd the child.**
  - ⚠️ **macOS also gets a manual `.app` launcher, and it carries an OWNERSHIP
    MARKER because teardown `rmtree`s it.** The LaunchAgent is not a launcher:
    Launchpad indexes `.app` bundles and a plist is not one, so a macOS user who
    quit the app had no way back short of a terminal or a logout — the only
    platform with that gap (Windows writes a Start-menu `.lnk`, Linux a second
    `.desktop` under `~/.local/share/applications`). `create_macos_app_bundle()`
    writes `~/Applications/<app>.app` by hand, which needs no packaging tool
    because a bundle is just a directory. ⚠️ **That path is a NAME, not a
    reservation** — a packaged build of this very project, or any unrelated app
    of the same name, can already be there, and adopting it would overwrite its
    `Info.plist` and its executable while `remove_autostart()` would later
    delete the whole directory, turning "disable autostart" into "delete an
    app". So the bundle we write stamps `MACOS_LAUNCHER_MARKER` into its
    `Info.plist` and **both** adoption and deletion are gated on
    `_macos_bundle_is_foreign()`, which fails **closed**: anything it cannot
    positively identify as ours is foreign. ⚠️ It reads the plist with
    `plistlib`, not `read_text()` — a real app's `Info.plist` is usually the
    **binary** format, where a text read raises `UnicodeDecodeError`, which is
    not an `OSError` and would propagate out of the one function whose job is
    to be cautious. ⚠️ The bundle is written **before** the plist's
    unchanged-content early return, or it is created once and can never
    self-heal after the user deletes it or an upgrade moves the wrapper.
  - ⚠️ **Every relaunch must be spawned DETACHED** — `updater.detached_popen_kwargs()`
    / `spawn_detached()`. A plain `Popen` on Windows is how *"it doesn't start up
    again after the update"* happens: the child inherits the exiting parent's console
    and dies when that window closes, or, when the parent has none, is handed a brand
    new console it then dies with. `sys.executable` must also be normalised to
    `pythonw.exe`, or one session started from a terminal makes **every** later
    restart console-owning.
  - ⚠️ **The generated launchers live in the platformdirs config dir, NOT the
    checkout** — they used to be in-tree under a `.gitignore` entry, so
    `git clean -xdf` deleted the exact file the registered task points at and
    autostart silently stopped working while the task still read `State: Ready`.
  - ⚠️ **The Windows task is named `PolyHost`, not `PolyKybdHost`** — so
    `Get-ScheduledTask -TaskName PolyKybdHost*` returns nothing on a perfectly
    healthy install and reads as "autostart is gone".
  - **`updater.preflight()` runs before the download**, at the one choke point the
    tray, the daemon and `polyctl update install` all pass through: it checks the
    copy *and* the relaunch, because an update that copies perfectly and then cannot
    relaunch is indistinguishable from "the app never came back".

## Updates, autostart and daemon mode (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


Autostart registration and the post-update relaunch chain are
[`docs/autostart.md`](autostart.md). Six rules bind code outside it:

- ⚠️ **There are TWO locks, and they are deliberately different files.**
  `claim_instance()` guards the control endpoint (the core daemon holds it);
  `claim_gui()` guards the tray icon (the GUI holds it). Under daemon-by-default the
  GUI is a *client* and never owns the endpoint, so only the GUI lock can stop a second
  tray — and one shared file would have the tray block the very daemon it just spawned.
  ⚠️ **`claim_gui()` waits ~3 s rather than refusing at once**, because the post-update
  relaunch spawns the replacement before this process exits; `main_app` also releases
  the claim explicitly before `restart_app()`. Refusing immediately there is *"it
  doesn't start up again after the update"*.
  The forwarder takes a third lock, `claim_forwarder()` (`polykybd.forwarder.lock`),
  with the same wait. A file of its own, because forwarding to your own keyboard
  machine runs a forwarder beside the tray app. Before it, a second forwarder ran
  beside the first and sent every window report twice (2026-10-13).
- ⚠️ **A tray process relaunches with a NEW pid, not `os.execv`.** Qt's D-Bus tray
  icon registers `org.kde.StatusNotifierItem-<pid>-<n>`, so an in-place exec
  re-registers the name the old image just dropped. On Ubuntu 24.04 GNOME (X11) the
  forwarder came back from an update forwarding windows with no tray icon at all; the
  user launched a second copy, which got an icon because its pid was new
  (2026-10-13). `main_app` calls `restart_app(new_process=True)` after releasing both its
  claims; only a failed spawn (`OSError`) falls back to execv and keeps the pid.
  The headless daemon has no tray and keeps execv.
- ⚠️ **Registering autostart must never START the app** — it always runs from an
  app that is already running. macOS made this concrete: the plist carries
  `RunAtLoad`, so the `launchctl load` in `add_to_startup()` launched a SECOND copy,
  and a first-time install came up with two tray icons, two core daemons and an
  `EADDRINUSE` crash from the loser — which had already opened the keyboard
  exclusively, locking the winner out of the device for 50 minutes. The tell is that
  the second process starts a few ms **before** the first logs "Autostart
  registration: …", since that line lands after `subprocess.run` returns.
- **GUI self-update must be applied by the DAEMON, not the client.** In daemon mode the
  tray is a `--connect` client and the daemon owns `PolyCore` — and therefore the
  protocol gate. Running `UpdateInstaller` in the GUI process refreshed only the client
  while the daemon kept running pre-update code, stuck on the old `__protocol__` until
  manually restarted. After the daemon re-execs, the GUI waits for the endpoint to go
  **down → back LIVE** before relaunching, or it re-attaches to the old daemon.
- ⚠️ **Every relaunch must be spawned DETACHED** (`spawn_detached()`), and
  `sys.executable` normalised to `pythonw.exe`. A plain `Popen` on Windows is how *"it
  doesn't start up again after the update"* happens.
- ⚠️ **The generated launchers live in the platformdirs config dir, NOT the checkout** —
  in-tree they were deleted by `git clean -xdf` while the task still read `State: Ready`.
  ⚠️ The Windows task is named **`PolyHost`**, not `PolyKybdHost`.
- **`updater.preflight()` runs before the download**, at the one choke point the tray,
  the daemon and `polyctl update install` all pass through — an update that copies
  perfectly and then cannot relaunch is indistinguishable from "the app never came back".

