---
name: triage-log-bundle
description: Diagnose a PolyHost log bundle (polyhost-logs-*.zip from "Collect logs…" or `polyctl logs bundle`) — reconstruct what actually happened from the five logs and diagnostics.txt, correlate the per-process timelines, and separate a real fault from the several states that only LOOK like one. Use when a user sends a log bundle or zip, reports "two tray icons", "it crashed", "the keyboard stopped responding", "it didn't start after the update", or when asked to check what a log says. NOT for a CI failure (that is the build job's log) and NOT for a preview/legend problem (that is tools/preview_doctor.py).
---

# Triage a PolyHost log bundle

The bundle is five logs plus `diagnostics.txt` and `settings.yaml`. The logs
interleave **several processes** — under daemon-by-default there are at least a
tray and a daemon, and a duplicate-launch fault means twice that. Most wrong
diagnoses come from reading interleaved lines as one process's story.

```bash
mkdir -p /tmp/b && unzip -o <bundle>.zip -d /tmp/b && ls -R /tmp/b
cat /tmp/b/README.txt /tmp/b/diagnostics.txt        # ALWAYS read these first
wc -l /tmp/b/logs/*
```

`README.txt` states the timeframe and whether window titles were redacted;
`diagnostics.txt` gives versions, OS, connection state, font-pack state and the
crash-log tally. Read both before opening a log — they answer half the questions
and they date the evidence.

## 0. Name the firmware BUILD, not just its version

⚠️ **`Firmware 1.7.14` in `diagnostics.txt` does not identify an image.** The
maintainer runs many test builds, and every build of one version reports the same
number (2026-10-09: two stalls in one morning were first blamed on "something
introduced yesterday" before anyone could say which builds had run). The boot
banner names the build:

```
== PolyKybd Split72 1.7.14 P22 HW0x0320 | left master | build <branch>@<hash>[*] <date> ==
```

```bash
grep -n '| build ' /tmp/b/logs/keyboard-console.txt
```

The firmware prints it for ~30 s after boot and again whenever a host starts
probing after a pause (a PolyHost restart, a woken PC, the reconnect after an
update). So a bundle that spans a host start carries it. `*` after the hash means
the image came from a dirty tree. If the line is missing, the firmware predates it,
or no host session started in the timeframe. Say so, and attribute nothing to a
specific change until the user confirms which image was flashed.

The host names its own build the same way, once per process in `startup.txt`, and
as `PolyHost build` in `diagnostics.txt`:

```
== PolyKybdHost 1.16.0 P22 | build git <branch>@<hash>[*] <commit date> ==
== PolyKybdHost 1.16.0 P22 | build release v1.16.0, published <date>, installed by update <date> ==
```

⚠️ **A cloned install's `.git` goes stale after the first in-app update** — the
updater copies the release over the files and never touches `.git`. So the
`release …` form wins while `.polyhost-release.json` (written by the updater)
matches the running version AND git HEAD is still the commit the updater found,
and the line adds `(git …@… predates the files)`. Any pull or checkout after the
update hands the line back to git. Each process computes the line once, at start.
`*` means tracked files differ from HEAD. A `launching` line with no
`== PolyKybdHost` line after it is a host older than this banner.

## 1. Count the processes before reading anything else

`crash.txt` is the census. Every process writes a `session start` line with its
pid, and a `clean exit` or an `unhandled exception` line when it goes:

```bash
grep -E 'session start|clean exit|unhandled exception' /tmp/b/logs/crash.txt
```

- **Pairs are normal** — one tray + one daemon per launch.
- **Duplicated INFO lines at the same millisecond in `startup.txt` mean two
  processes**, not a logging bug. Two `Handoff complete; entering the Qt event
  loop.` lines are two tray icons.
- ⚠️ A clean exit for every pid means nothing crashed, whatever the user
  reported. "The tray icon is gone" is not "the app crashed" (see `CLAUDE.md`).

## 2. Build one timeline, then read each process down its own column

The logs are per-role, not per-process: `startup.txt` and `host.txt` carry the
tray(s), `daemon.txt` the daemon(s), `keyboard-console.txt` whatever the
firmware printed. Correlate by timestamp across files rather than reading one
file end to end.

⚠️ **A gap is evidence.** An empty `keyboard-console.txt` before a given time
means the host held no working console handle until then — which dates the
moment the device actually became reachable, independently of what the host
logged about it.

## 3. Know which lines lie

These are the ones that have produced wrong diagnoses:

- ⚠️ **`Connected to PolyKybd.` does not mean a usable device.**
  `_open_interfaces()` returns True when `HidHelper` found no raw HID interface
  (`self.interface = None`, no exception), so `connect()` reports success and the
  core logs the line — after which every command returns `'No Interface'`. Read
  the lines *after* it before believing it.
- ⚠️ **`exclusive access and device already open` (`0xE00002C5`) is not proof of
  a second process.** `_open_interfaces()` assigns `self.hid = HidHelper(...)`
  without closing the previous helper, so the new open can collide with the
  handle it is about to replace — one process, same error. Count the pids (§1)
  before blaming a duplicate, and do not conclude "permissions" either: check
  whether the device works LATER in the same bundle.
- ⚠️ **Language keys show letters instead of flags: the flag font was not found.**
  On firmware before qmk#591 the font list held 255 fonts in all, so 24 resident plus
  more than 231 pack fonts dropped the flags font (global index 61440) without a
  message. Add the console's `FONTPACK_STATUS fonts=` (pack fonts only) to 24. A host
  branch can ship bigger bundles than the firmware's manifest (2026-12-25: `asia` v8
  with 74 fonts, 258 in all). A force reflash writes the host's own copy again; a
  bundle rebuilt at the same version on another host build needs
  `python -m polyhost.cli.polyctl fontpack flash <id>` from that checkout.
- ⚠️ **`Font pack: … stale: <seven bundles>` is usually a flash in PROGRESS**,
  not a fault. Each bundle's erase can take up to 90 s, so a full first-connect
  pass is ~10 minutes; a bundle collected during it lists the rest as stale.
  Only `FAILED:` names a real failure.
- ⚠️ **A NEWER protocol/version in `diagnostics.txt` than the user's complaint
  implies** means they have restarted or updated since. Date every claim.
- ⚠️ **`Windows fatal exception: code 0x80010108` is usually NOT a crash.**
  `faulthandler` also dumps first-chance SEH exceptions that the owning DLL then
  handles, so a COM error (RPC_E_DISCONNECTED) writes a full all-threads dump and
  the process lives on. Such a dump often has **no `Current thread` line**: the
  faulting thread is a native one with no Python state. The fatal one is a dump
  that reads `access violation` and **breaks off mid-line**, followed by no
  `clean exit` for that pid. A long run of `0x80010108` before it is the signature
  of a COM object used across threads (see `CLAUDE.md` → *Threading* and `docs/hid-worker-refactor.md`):
  35 of them in 92 minutes preceded the 2026-09-23 daemon death.
  ⚠️ **Check WHERE the `access violation` sits.** When it appears INSIDE a
  first-chance dump, cutting off a thread's `File "…"` line, the dump itself
  crashed: on hosts before the fix it walked the other threads' running stacks
  (2026-09-25, one handled COM error after three hours, broke off in
  `active_window.py`). Blame that thread's code only when the violation is its
  own dump. Current hosts dump only the faulting thread on Windows
  (`crash_log.dump_all_threads()`), so a Windows dump no longer lists the other
  threads.
- ⚠️ **A dead daemon logs nothing about its own death.** The evidence is on the
  TRAY side, in `host.txt`: `RPC call … lost connection: [WinError 232] The pipe
  is being closed`, then `RPC reconnect failed: [WinError 2]` (the endpoint is
  gone). `daemon.txt` may be empty for the whole timeframe, and `diagnostics.txt`
  then says `Keyboard: not connected` while the keyboard itself works fine.
- ⚠️ **"It did not start again after the update": a relaunch that died before
  its first log line.** `host.txt` ends the old process with
  `Update applied, restarting...` and `Restarting: [...]`, `crash.txt` has its
  `clean exit`, and then nothing: no `launching` line in `startup.txt` and no
  `session start` in `crash.txt` until the user starts the app by hand. The
  replacement was killed with the old process's process group. On macOS the
  usual cause is a login launch: the LaunchAgent runs `start_polyhost.sh`, which
  runs python as its child, and launchd kills every process left in the job's
  group when the job ends. A low pid and a slow `pre-logging imports` on the old
  process (6.4 s against 0.25 s on the manual start) point at a launch right
  after boot. Fixed in `spawn_detached()` by PolyKybdHost#623
  (`start_new_session`; `docs/autostart.md`), so on a host that has it, this
  signature means something else killed the group. The relaunch always runs the
  OLD version's code, so an update that starts in a host without the fix can
  still fail this way (2026-11-06, macOS 13, 1.17.48 -> 1.19.11).
- ⚠️ **macOS: keycaps lit while the Mac "sleeps" is a DarkWake.** A Mac wakes in the
  background with the display still asleep (Power Nap, "Wake for network access",
  maintenance), often 20 to 30 times a night. Each one resumes USB, and the
  firmware's USB resume lights the keycaps: `Wake: overlays back on` and a reprinted
  boot banner in `keyboard-console.txt`, then Eden after the idle timeout. Ask for
  `pmset -g log | grep -E 'DarkWake|Wake from'` (no `tail`: later wakes push the
  incident's lines out of a short tail) and match the times. In
  the 2026-12-16 bundle every `Wake: overlays back on` was a DarkWake within 1 to 2 s,
  and seven of them lasted 2.5 to 15 min with the keycaps lit. ⚠️ The console is
  recorded only while the host reads it, so nothing is logged while the Mac sleeps,
  and the gaps cannot show whether a half stayed lit. A manual sleep (Apple menu,
  Sleep) is the control test: there the keycaps go dark within seconds. Host 1.35.0
  with firmware 1.20.0 (protocol 44) turns the keycaps off on a DarkWake
  (`services/dark_wake.py`); an older pair shows this behaviour by design. Even then
  the keyboard refuses the turn-off while an ACCEPT/REJECT prompt is up or a DOOM game
  runs: look for `Turn off (host) refused` in the console and `The keyboard kept its
  displays on` in the host log before calling it a fault.
- **"Eden / idle keeps turning off"**: for each `Stop idle.` in
  `keyboard-console.txt`, look in `daemon.txt` at the same second for
  `Setting idle state to False...` (DEBUG, so the daemon must log at `--dev 1`
  or higher). That line is the host waking the keyboard. Every overlay send
  ends in it, even a resend of the same app from cache and a send that failed
  (`Failed to send …` warning). So does `idle_set` from `polyctl` or the
  developer menu. Then find what started the send. The 2026-11-04 case was
  `No active window` and the same app again ~270 ms later, about every 10 s,
  on KDE Wayland (fixed in 1.17.86, #531: a lost window now waits for the
  accept timer). A forwarder got the same delay later (#534), so before that
  release a forwarded app can still cause it: look for `Remote window
  changed` at those seconds. ⚠️ `Overlay flags 0x1 cleared` before a `Stop idle.` is a hint, not
  proof: a DISABLE on its own does not call `set_idle`. A `Stop idle.` with no
  host line at that second is a keypress, or `Wake by keypress` after the
  display turned off. Two lines that are not faults: `Turning off` is the
  firmware's display-off at `TURN_OFF_TIME` (20 min after the last activity,
  so ~19 min of `Eden idle` lines), and `Eden start … welcome said` followed
  by `Tutorial …` is a manual Eden run, not the idle path.
- ⚠️ **A fully dark board is more often a stuck USB suspend than a boot hang.** The
  firmware draws the boot splash first thing in `keyboard_pre_init_user()`, so a
  visible splash points at a boot hang. A dark board does not rule one out: the
  splash render clears the displays first, and a stall in that render leaves them
  dark. Dark keycaps with the power LEDs lit, `'No Interface'` in `daemon.txt`,
  an empty `keyboard-console.txt` and a replug that fixes it (`reset: cause=power-on`)
  point at a board stuck in USB suspend: a powered hub keeps VBUS up while the PC is
  off, so the board never reboots at PC start. Ask about the hub and what the keys
  showed before naming a cause (2026-11-25: first misread as a boot hang). Do not
  tell the user to read the crash record before replugging: the read needs the raw
  HID interface that is missing. Firmware with qmk#481 restarts such a board by
  itself and records `kind=halt phase=7:<seconds suspended>`, but only while the
  host sends USB frames (SOF). With no SOF the board stays dark with no restart and
  no record, so a missing record does not rule out a stuck suspend.
- ⚠️ **`Firmware restart detected` is usually the KEYBOARD rebooting, and an empty
  crash record does not make it harmless.** The host logs that line when GET_ID
  carries the fresh-boot marker `*`. A boot sets it, and so does leaving DOOM (the
  firmware re-raises it so the host re-pushes its overlays), so first check the
  console for a DOOM exit just before. Then ask for `polyctl crash show` on the master: an
  empty record rules out a HardFault and a firmware watchdog timeout, which leaves
  power loss, the RUN pin or a deliberate `mcu_reset()`, unless someone cleared the
  record since (`polyctl crash clear`, the crash dialog's Clear). The banner's
  `record=` field below survives a clear, so prefer it when there is a console. From fw 1.9.11 the
  console's boot banner names the cause in one line,
  `reset: cause=… reason=0x… ram=… record=…` (qmk `keyboards/polykybd/docs/debugging/crash-diagnostics.md` → *A reset
  with no record*), so look for that line just after the restart before asking for
  anything. ⚠️ `polyctl crash show --slave` can print an OLD record: check its
  `fw=` (2026-10-22: a `fw=0.26.0` HardFault, "archived (older)", beside a master
  reset on 1.9.9). The `boot: spans … 2=65535` on firmware built before 2026-10-22
  is a timing bug, not a slow boot.
- ⚠️ **A second boot banner in the console is not a reboot.** The firmware
  prints the banner again on the first GET_ID after 5 s without a GET_ID
  (`boot_banner_on_host_probe()`, qmk `boot_diag.c`, `BANNER_HOST_GAP_MS`): a
  restarted host, a woken PC, a reconnect. So a banner in the middle of a log
  marks a new host session. To tell the two apart, compare a counter that a boot
  resets across the two banners: the split-link `tx` count or the `oled_i2c #N`
  number. A count that kept rising means no reboot, and so does a host log with no
  `Firmware restart detected` at that second. On 2026-11-05 a console log with
  several banners was first read as reboots; the `tx` count rose across all of them.
- **Dating a dump.** A faulthandler dump carries no timestamp. From 1.2.5 each
  process appends `=== fault dump(s) above were written before this time | … ===`
  after a dump once the file has been steady for ~60 s, so a dump is dated to
  within ~2 minutes (often by the OTHER process, when the faulting one died).
  For an older host, the crash log's modification time is the time of its
  newest dump, since nothing else writes to it between session markers.
- **The `{file.py:NNN}` on every line identifies the code that wrote it** — use it
  when a pasted log has no `diagnostics.txt`, or when the user may be running a
  branch rather than a release. Print that line at each candidate ref and see which
  one holds the logging call:

  ```bash
  for ref in origin/main v0.23.2; do echo "== $ref"
    git show "$ref:polyhost/forwarder.py" | awk 'NR==953'; done
  ```

  Two or three lines from different files settle it. This proved a forwarder ran
  current `main` rather than the last release (2026-09-23), which moved the search
  from "old code" to the pid path in one step.

- ⚠️ **A segfault dump whose other thread is in `shortcut_source/atspi.py`
  (`walk`, `_safe`) is the AT-SPI harvest, not the window tracking.** In every
  release up to v1.34.0 the Linux walk ran on a thread of the tray, daemon or forwarder, so a
  native fault in libatspi ended that process with no log line about it
  (2026-12-17, forwarder on XFCE, reading xfce4-appfinder). The time is the
  `Active App:` line for the app with no `Shortcuts for` line after it. Later
  hosts run the walk in the helper process: the same fault reads
  `Shortcut harvest helper exited (code -11) while reading '<app>'`, and the
  host keeps running.
- ⚠️ **`'BadRRModeError' object has no attribute 'sequence_number'` followed by
  silence is a frozen X connection, not a display problem.** python-xlib 0.33
  registers its RandR errors at the raw codes 0-2, so a core `BadValue`
  (code 2) is parsed as `BadRRModeError` (and a `BadRequest` as
  `BadRRCrtcError`), a plain `Exception` without `sequence_number`. The
  `AttributeError` leaves Xlib's receive flag set, and every later X request in
  that process spins in `ReplyRequest.reply()`. When the window poll runs on
  the Qt main thread (the forwarder's `active_window_reporter`), the tray menu
  still opens on XFCE (the panel draws it) and no click does anything, and the
  log has no `Active App` line after the warning (2026-12-17, v1.30.3, 16 hours
  frozen). `py-spy dump --pid <pid>` shows the main thread in
  `ReplyRequest.reply` under `getActiveWindow`. Only a restart helps on a host
  without `polyhost/util/xlib_randr_errors.py`.
- **An app switch is slow** (the keycaps change seconds after the window):
  read the `Overlay switch stats:` line for that switch. It ends with
  `wall … ms = N rate-limit pause(s) … ms + device … ms (calls, median, max;
  write-only …; with reply …) + host … ms (… ms before the first report)`.
  Pauses are the host's rate limit (`docs/FUTURE_WORK.md` → *Shorten the
  overlay rate-limit pause*). "write-only" are the image and mapping reports:
  about 1 ms each until the keyboard's receive queue fills, the firmware's pace
  per report after that, and the only part a faster link could shorten. "with
  reply" are the icon fill reports (cmd 42) and prepare/enable, which wait for
  the keyboard to do the work and to process every report queued before them.
  "host" is decoding, the MRU claim pass and
  encoding on the PC, and "before the first report" is the part of it spent
  before any report went out. A warm switch is a few mapping reports; a cold
  one (the first after a host start or update, or after a reconnect) is where
  the pauses show. Check `max_hid_message_before_delay` in the bundle's
  `settings.yaml` before comparing pause counts: the default is 15.
- ⚠️ **"I opened the app again and it did not crash" is not a second shortcut read.**
  A forwarder keeps a COMPLETED read for the rest of the process: `ShortcutRelay`
  caches each answer by app name, with no limit. The keyboard computer's daemon also
  keeps it (`_forwarded_shortcuts` in `remote_window.py`) and asks again only while
  it has no answer for that app (`want_shortcuts`). The daemon keeps the 64
  answers that ARRIVED most recently (`MAX_FORWARDED_APPS`, in arrival order: using
  an app again does not keep its answer longer). So once more than 64 other apps
  have been read since, a forwarder restart alone can bring a new read; before
  that it does not. Quitting the tray on the keyboard computer does not help either: the daemon
  keeps running. To repeat a read for certain:
  1. Check that `shortcut_icons_enabled` is on in both computers' settings; off on
     either one means no read at all.
  2. Quit the forwarder, and on the keyboard computer run `polyctl shutdown` to stop
     the daemon.
  3. Start PolyHost on both computers, then switch to the app.

  Count COMPLETED reads by the forwarder's `Shortcuts for '<app>': N to relay`
  lines. The helper also logs one line per read: on Windows `Shortcut harvest for
  '<app>': window 0x… (pid N, class C) -> N UI element(s) read in T s`, and on Linux
  from 1.35.1 `Shortcut harvest for '<app>': the accessibility tree -> N accessible
  node(s) read in T s`. A read that did not complete (the helper
  crashed, timed out or was cancelled) is not cached and is not a completed read:
  the forwarder logs `Shortcuts for '<app>' not read (...); trying again in N s` and
  retries after 5 s, doubling to 2 min. On 2026-12-17 a user retested
  xfce4-appfinder across three forwarder restarts, and the bundle held one read.
- **Shortcut icons wrong, missing or slow** (keycaps keep one app's icons, the
  tray is slow to open): read the `Shortcut harvest for '<app>'` and `Generic
  overlays for '<app>'` lines against the table in `docs/generic-icons-plan.md`
  → *What the log shows* (under *A browser walked again on every tab switch*).
  The Windows helper writes `Shortcut harvest for` lines, and the Linux one
  too once a host runs the AT-SPI walk in the helper (not in any release up to
  v1.34.0). Their absence on macOS, or on an older Linux host, is not a failure. Each read logs its window, element count and
  seconds; a refused read names both process ids. On every platform, check the
  daemon's `Window-tracking tick took` warnings in the same minutes. Two bundles on 2026-10-16 were judged this way:
  reads of 0.001–0.44 s and no tick stall meant the helper process was working.

## 4. Check the settings for drift between runs

`settings.yaml` is the current state, but each process dumps its own view into
`host.txt` / `daemon.txt` at startup. Comparing those dumps across the bundle's
runs catches values that changed without the user changing them:

```bash
grep -n 'telemetry_install_id\|browser_report_port' /tmp/b/logs/*.txt
```

A `telemetry_install_id` that differs between two runs means the file was reset
or clobbered — worth reporting, since it also means that machine is
double-counted in telemetry.

## 5. Report

Lead with what happened, in timestamps, then the mechanism, then what the user
should do now. Separate **"this is the bug"** from **"this is a second thing I
noticed"**, and say plainly when something the user reported turns out not to be
a fault.

```
WHAT HAPPENED
  <hh:mm:ss>  <the first line that is actually wrong>
  …
MECHANISM: <file:function — why>
NOT A FAULT: <what looked broken and isn't>
FOR THE USER: <the one action>
STILL OPEN: <anything the bundle cannot answer>
```

## Pitfalls

- ⚠️ **A setting toggled mid-run is not an A/B test.** Switching a feature off
  stops NEW use of it but leaves an already loaded component in place: on
  2026-09-23 the UI Automation harvest was switched off 40 s into a run, the
  dumps kept coming (6 in 27 min), and the run proved nothing either way. The
  clean test was a restart with the setting off from the first second: 0 dumps
  in 49 minutes. Check the setting in each process's startup dump, not only in
  `settings.yaml`, which shows the value at collection time.
- **Read to the END of the bundle before diagnosing.** A device that looks dead
  for 50 minutes may be working in the last three; concluding "permission
  denied" from the middle of a log and being contradicted by its tail is the
  mistake this section exists to prevent (2026-09-19).
- **A first-time install is its own category.** Autostart registration, the
  font-pack first flash and the initial permission grants all happen once, and
  all three look alarming in a log.
- **Timestamps have milliseconds — use them.** Two events 3 ms apart are one
  cause; two events 700 ms apart are usually two processes.
- **Don't infer a macOS permission state from an error string.** The only proof
  is whether the raw interface (`usage_page 0xff61`) appears in `hid.enumerate`,
  which the bundle cannot show — ask the user to run it, or look for the device
  working later in the same log.
