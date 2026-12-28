# Diagnostics: logs, crashes and problem reports

Everything behind *"send me your log"* — the log-bundle service and its three
front ends, the guided problem report, the firmware-crash dialog, and two
misdiagnoses that cost rounds. Moved out of `CLAUDE.md` on 2026-09-10: ~19 KB read
when you touch `services/log_bundle.py`, `problem_report.py` or `crash_report.py`,
or when a support round is actually happening.

**The one rule that reaches outside this file**: a new log file reaches nobody
unless `LOG_SOURCES` knows about it. That single declaration replaced FOUR
hand-kept lists, which had already drifted — `crash_log.txt`, the file whose whole
purpose is proving whether the app crashed, shipped into none of them.

---

## Log collection

- **Log collection is ONE Qt-free service with three front ends —
  `polyhost/services/log_bundle.py`.** "Send me your log" used to be a request
  nobody could satisfy: the logs are **six** files
  (`host_log.txt`, `daemon_log.txt`, `polykybd_console.txt`, `startup_log.txt`,
  `forwarder_log.txt`, `crash_log.txt`), the rotating ones × up to 3 backups
  each, written **relative to the process
  cwd**, and under daemon-by-default the half that matters is the *daemon's*, not
  the GUI's. `build_bundle()` writes a `.zip` (logs + `diagnostics.txt` + a
  redacted `settings.yaml` + a README stating the timeframe and redaction state);
  `recent_text()` returns the same content for the clipboard. Front ends: the tray's
  **Help & About → "Collect logs…"**, a **"Collect Logs…"** button in the log viewer,
  and **`polyctl logs bundle|show|paths`**. Nine things that are load-bearing:
  - ⚠️ **A NEW log file reaches nobody unless `LOG_SOURCES` knows about it** —
    that is now the single declaration (filename, viewer tab `title`, and
    whether it is time-`sliced`), and `viewer_files()` derives both tray apps'
    log-viewer tabs from it. It used to be **four** hand-maintained lists —
    `log_bundle.py`, the `log_files` dict in `host.py` *and* in `forwarder.py`
    (the forwarder is a second tray app with its own viewer), and the count in
    this paragraph — and they drifted exactly as you would expect: #172 shipped
    `crash_log.txt`, the file whose entire purpose is proving whether the app
    crashed, into **none** of them, so the one artifact a support round asks for
    first could be neither collected nor viewed. Worse, the note recording that
    said THREE, having itself missed the forwarder: the guard meant to prevent
    the drift was one of the drifting lists. Fixed 2026-08-18 (#178) by deriving
    instead of enumerating — same shape as the enumerating-guard trap in the
    review conventions above. The count in this paragraph is the one hand-kept
    number left; it is prose, so nothing can derive it.
  - ⚠️ **Registering a source is only half of it — check its lines carry a
    sliceable timestamp.** `slice_lines` starts `keep = False` and only flips on a
    `[YYYY-MM-DD HH:MM:SS,mmm]` prefix, so a file the logging handlers did not
    write is dropped **in full** and the section silently vanishes: registered,
    and still reaching nobody. `crash_log.txt` is exactly that — its markers are
    `=== session start | pid N | … ===` — and worse, `faulthandler` writes its
    native dump *on the fault* with no marker of its own, so even with the marker
    format taught to the slicer the dump would inherit the keep/drop decision of a
    `session start` that may be hours older, dropping precisely the crash being
    reported. Hence `LogSource.sliced=False` for it. The flag lives **on the
    entry**, not in a lookup table beside it, so a new source has to answer the
    question where it is declared. `_collect_source()` is the single place that
    honours it — `collect_text` and `build_bundle` had two copies of that loop,
    and the bundle is the copy that reaches a maintainer.
  - **`crash_summary()` puts the crash counts in the report BODY**, since the body
    is read long before the attachment is opened. It is deliberately **not** a
    verdict: a `session start` with no matching `clean exit` is the crash log's
    headline signal, but the process writing the report is itself such a session
    (as is a live daemon), so an "it crashed" claim derived here would fire on
    every healthy report and be learned to ignore.
  - ⚠️ **`polyctl logs` MUST work with no host running** — `main()` routes it
    through `_is_offline_command` *before* `connect()`, and a reachable daemon only
    enriches the diagnostics. The moment a user most needs the logs is the one where
    the app failed to start or the daemon died, i.e. exactly when `connect()` fails.
    Don't "simplify" it back onto the normal connect-first path.
  - **The rotation chain is read `.N` → `.1` → base, i.e. OLDEST first.**
    `RotatingFileHandler` moves the live file to `.1` and shifts the rest up, so
    reading base-first silently produces a backwards concatenation.
  - **Continuation lines inherit their record's keep/drop decision** in
    `slice_lines`. A traceback carries no timestamp of its own, so a naive
    per-line time filter keeps the `ERROR` line and drops the half that says what
    actually failed.
  - ⚠️ **`default_log_dir()` falls back to the REPO ROOT, so a "there are no
    logs" test passes for the wrong reason.** Logs are written relative to the
    process cwd, so a test that runs in a temp dir does not get an empty
    discovery — it finds the checkout's own `host_log.txt` and friends, and a
    test asserting the no-logs failure path then passes without ever reaching it.
    Force the failure at its source instead (make `build_bundle` raise), or the
    branch you think you covered is untested. Same shape as the stale-guard note
    in the review conventions above: a green test that pins the environment's
    accident rather than the contract.
    - ⚠️ **And do NOT reach for `mock.patch(default_log_dir)` to steady a test —
      patching the resolver a function depends on pins the coincidence, not the
      contract.** `build_bundle(log_dir=X)` bundles X's logs, but
      `environment_text()` called `crash_summary()` with no directory, so
      `diagnostics.txt` described `default_log_dir()`'s crash log instead — a
      report whose body and attachment can describe different machines. The test
      that was supposed to cover that line patched `default_log_dir` to point at
      its fixture, so the two agreed *only in the test* and the mismatch shipped
      (caught in review, #178). The test that actually holds it uses **two
      different directories** with deliberately different contents and asserts
      the diagnostics describe the one the zip ships. `log_dir` is now threaded
      `build_bundle` → `environment_text` → `crash_summary`; keep it threaded.
  - ⚠️ **If a helper resolves a directory to make a decision, what it RETURNS has
    to carry that resolution.** `viewer_files()` tested
    `(default_log_dir() / name).exists()` but returned the **bare** filename, and
    `LogViewerDialog` opens the value it is given relative to the process cwd — so
    the check and the open could resolve in different directories, showing the
    wrong file or none. Note the code it replaced was *worse in principle but
    self-consistent* (it checked and opened the same bare name), which is how the
    regression got written: centralising the check moved one half and not the
    other. It returns absolute paths now, which also makes the dialog's "open
    containing folder" work at all — `os.path.dirname` of a bare name is `""`.
  - ⚠️ **`crash_log.txt` is bounded by an in-place TRIM, and is the one log that
    must never be rotated or deleted — `faulthandler` holds the file
    DESCRIPTOR.** Three consequences that all follow from that one fact, and
    that will each look like an arbitrary choice to whoever reads the code next:
    - **Not a `RotatingFileHandler`.** Rotation renames the file; the fd follows
      the *inode*, so the live process keeps dumping into `crash_log.txt.1` and
      eventually into a deleted inode — silently. `faulthandler` also bypasses
      `logging` entirely, so a handler would never even see the ~6 KB dumps that
      cause the growth; it could only roll over on the marker lines.
      `trim_if_oversized()` therefore runs inside `install()` **before** the fd
      is created, which is the only moment with nothing to disturb.
    - **Rewritten in place, not via `os.replace`.** A replace swaps the inode out
      from under the *other* process's fd — the GUI and daemon share this file.
    - **Cleared by TRUNCATION, never `unlink`.** Deleting it would leave
      `faulthandler` writing to a deleted inode, so "clear my logs" would
      silently disable crash capture until restart. Truncation is safe only
      because every writer opens with mode `"a"` (**O_APPEND**), so a concurrent
      write lands at the new end rather than behind a NUL hole — verify that
      still holds before adding a handler. Rotated backups are nobody's open
      file and are most of the bytes, so those *are* unlinked.
    Size matters here beyond disk: this is the one source the bundle carries
    **whole** (`sliced=False`), so its size is *bundle* size, and a bundle is
    what gets attached to a public issue.
  - ⚠️ **A faulthandler dump carries NO timestamp, and on Windows it can be
    NON-FATAL.** `faulthandler` sees first-chance SEH exceptions, so a COM error
    the owning DLL then handles (`0x80010108`, RPC_E_DISCONNECTED) still writes a
    full `Windows fatal exception` dump, and the process lives on. Such a dump
    often has no `Current thread` line either: the faulting thread is a native
    one with no Python state. The 2026-09-23 bundle held 35 of them over 92
    minutes before the one real access violation, all undated. Two things follow:
    - **The dump watch dates them.** `crash_log.check_for_undated_dump()` runs
      every 60 s in both processes and appends one
      `=== fault dump(s) above were written before this time | pid N | … ===`
      marker after any dump no marker follows yet, once the file has not grown
      for one whole interval (faulthandler writes a dump in many small writes,
      and a marker must not split one), so a dump is dated to within ~2 minutes.
      It writes nothing while the file is quiet. A marker line is never answered, so the GUI and the daemon
      cannot ping-pong, and the surviving process dates the dump a fatal fault
      leaves behind.
    - ⚠️ **On Windows a dump covers the faulting thread only**
      (`crash_log.dump_all_threads()`). With `all_threads=True`, the dump for a
      handled `0x80010108` walked the other threads' stacks while they ran, and
      that walk killed the daemon (2026-09-25): the dump broke off mid-line in
      the window-polling thread's frame with `Windows fatal exception: access
      violation`, after three hours and ONE handled COM error. Do not turn the
      full census back on for Windows to get more context from a dump; the
      handled errors that trigger it are exactly the ones that must stay
      harmless. A dump from an older host that breaks off mid-line *during* a
      first-chance dump is this crash, not the COM error's.
    - **`crash_summary` counts each `Windows fatal exception` line as its own
      dump.** It used to count only `Fatal Python error` / `Current thread`, so
      those 36 dumps summarised as no faults at all.
  - **Redaction is anchored on the log message's own wording, not "anything in
    quotes"** (`_TITLE_PATTERNS`), and masks **window titles only** — app/exe names
    are kept, since that is what overlay-matching support rounds actually need.
    Titles can name documents ("Q3 layoffs.xlsx"), so the dialog says so in red when
    the box is unticked; default is OFF because a first support round with everything
    masked usually has to be repeated. `browser_report_token` / `telemetry_install_id`
    are masked **always**, independent of that flag.

---

## "Report a Problem"

- **"Report a Problem" is the guided sibling of log collection —
  `polyhost/services/problem_report.py` + `gui/report_problem_dialog.py`.** The
  tray's **Help & About → "Report a Problem…"** takes a description, builds a log
  bundle, puts the composed issue body on the clipboard and opens a **pre-filled
  GitHub issue** in the browser. "Collect logs…" beside it stays the manual half,
  for when the file is going somewhere else. Four things are deliberate:
  - ⚠️ **Redaction defaults ON here and OFF in "Collect logs…", and that
    asymmetry is the point.** A local bundle is a file you inspect before
    sending; a report is aimed at a **public** tracker. Same data, different
    destination, so the safe default flips.
  - **The issue body carries NO log lines** — only the description, the
    diagnostics and the bundle's *filename*, with an instruction to attach it.
    GitHub has no API to attach a file to an issue without a token, and shipping
    one in an open-source client is shipping a public credential; more
    importantly, an attachment is a file the reporter can look at before
    uploading, which pasted log text is not.
  - **Diagnostics are path-scrubbed** (`scrub_paths`): `_diagnostics_text` ends
    with `Config:`/`Logs:` lines, and on every platform those contain the account
    name (`C:\Users\tom\…`, `/home/tom/…`). Home → `~`, plus a regex for any
    *other* user directory (a daemon under another account, another drive).
  - **A pre-filled new-issue URL is a GET**, so an oversized body is truncated or
    refused somewhere between browser and GitHub. `issue_url_for()` falls back to
    the blank form above `MAX_URL_BYTES` (6000); the body is on the clipboard
    either way, so the fallback costs a paste rather than the report. A test
    pins that a *realistic* report still prefills — otherwise the fallback
    quietly becomes the normal path.

---

## The boot-loop test (cmd 43, protocol v22+)

**Developer > Firmware > "Boot-loop test…"**, `polyctl bootloop [--rounds N] |
--cancel` and `polyctl reboot`. It hunts the intermittent boot stall that the
firmware's late-boot watchdog guard recovers from: reboot (cmd 43), wait for the
GET_ID fresh-boot marker, read cmd 39 on both halves, repeat. It stops at the first
FRESH crash record, at a reboot that does not come back within 60 s, on cancel, on a
failed reboot request, or after 1..9999 rounds (default 50). Progress and the verdict are the
`boot_loop_progress` / `boot_loop_done` events, so the tray works the same as a
daemon client.

- ⚠️ **It runs on its own thread, not as a worker job.** The reconnect probe that
  notices the keyboard coming back runs on the worker, so one long job would block
  the very event it waits for. Each step is a short `_device_call`.
- **The signal is the fresh-boot marker, set in `apply_reconnect()`** (`_boot_seen`),
  not a disconnect: a fast reboot may never show as one. Both the tray and the
  daemon apply the probe through `core.apply_reconnect()`, so it fires in both modes.
- **A deliberate reboot never leaves a record** (`shutdown_user()` disarms the
  watchdog first), so any fresh record after a round is a boot that went wrong.
  The loop also listens for `crash_detected`, because another reader of the slave's
  record may report it first.
- **A timeout is the worse outcome**: the board wedged where the guard does not
  reach (before boot step 5) or a second stall in a row (the guard is one-shot).
  Read the status panel before replugging; the record, if any, survives the replug.
- `MockFirmware` models it: `FaultPlan.boot_crash_on_reboot` (the Nth reboot comes
  back with a fresh `phase=1:0x16e1` record) and `boot_hang_on_reboot` (it never
  comes back). `tests/core/boot_loop_test.py` drives the real core over them.

## The firmware-crash dialog

- **A firmware crash is ALERTED, not merely logged — `services/crash_report.py` +
  `gui/crash_alert_dialog.py` (firmware crash record, protocol 16+).** The keyboard
  prints `crash: side=… kind=… pc=… … fw=…` with its boot banner after a HardFault /
  unhandled exception / watchdog reboot (qmk `lib/drivers/crash_record.*`); the console
  read on the HID worker feeds `CrashScanner`, `PolyCore` emits **`crash_detected`**
  (a `CrashRecord.to_dict()`), and the tray shows one modeless dialog with two ways
  out: **Report on GitHub…** (opens Report-a-Problem with the crash pre-filled via
  `ReportProblemDialog.set_description(text, title)` — bundle, redaction and the
  issue URL all as before) or **Copy to Clipboard** (`compose_report_text`, the same
  text `polyctl crash show` prints). `polyctl crash show [--slave] [--json] | clear`
  is the CLI over **cmd 39** (`M_CRASH_GET/CLEAR`, `FEATURE_MIN_PROTOCOL["crash_record"]`
  = 16). Three things that are easy to get wrong:
  - ⚠️ **A console read is a report-sized FRAGMENT, not a line** — the scanner
    reassembles across the 250 ms reads and only classifies `\n`-terminated lines,
    and it **dedupes by `CrashRecord.key()`** because the boot banner re-emits for
    ~30 s. The key is rebuilt from the fields in the firmware's own
    `crash_record_format()` shape, so the console copy and the cmd 39 copy of one
    crash compare equal (a HID record has no console line to compare).
    `clear_crash_record()` calls `forget()` so the next boot's line is reported
    again. Same trap the rig's `ConsoleTap` documents.
  - ⚠️ **The console line alone MISSED a recovered boot stall, so the host now
    also asks the keyboard once per keyboard boot.** Field, 2026-10-02: fw 1.3.2
    wedged at "63%, 4 / 4", the late-boot guard reset it once
    (`phase=1:0x16e1`), and no dialog appeared. The line is printed only with the
    banner and its re-emits in the first ~30 s, and after a watchdog reset the
    keyboard re-enumerates while the host's probe is still debouncing. The record
    was on the keyboard the whole time. On the GET_ID **fresh-boot marker** (`*`,
    cleared by the first GET_ID after the keyboard boots), `PolyCore._arm_crash_autocheck()` queues
    cmd 39 reads of the master at 0, 4 and 10 s until it answers at all (right after
    a boot the keyboard can be deaf after the overlay resend, and one timeout used
    to lose the crash), and of the slave at 0, 8 and 20 s until a record arrives
    (the master pulls the slave's record over the split link three times, 2 s
    apart, after link-up). The 1 s `crash_autocheck` worker periodic drains them,
    and a read that falls due while the keyboard is paused or away WAITS rather
    than being dropped: no new marker will come to re-arm it. Only a **fresh**
    record alerts; `CrashScanner.note()` is the dedupe for both sources.
    ⚠️ **Arm it on the marker, never on a connect.** A record stays fresh for the
    whole keyboard boot, so a read on every connect re-alerts an old crash after a
    host restart, a pause/resume or a sleep/wake. The marker is seen by exactly one
    host connect per keyboard boot. The per-process dedupe cannot replace it: it
    dies with the process, and two stalls at the same breadcrumb are byte-identical.
    ⚠️ **Known gap, shared with the console path: a SLAVE record is fresh relative
    to the slave's boot, not the master's.** The master copies the slave's fresh
    flag (`crash_record_note_slave()`), so when the master alone reboots and the
    slave stays up, an old slave crash reads fresh again, on cmd 39 and in the
    `crash: side=slave` console line alike. The host cannot tell that apart from a
    new one. The fix is firmware-side: clear the slave's fresh flag once the master
    has pulled it.
  - **Maintenance → "Read keyboard crash record"** is the manual readout. It reads
    both halves over cmd 39, opens the same dialog with whatever is archived
    (fresh or older) and copies the report text to the clipboard. Gated on
    `connected`, not paused, and `supports("crash_record")` in
    `managed_connection_status`.
  - ⚠️ **The console is starved during a flash** (see the threading notes above),
    so a crash line printed while the host is flashing is lost to the scanner —
    the record is still on the keyboard: `polyctl crash show` reads it over HID,
    where `fresh` says whether it belongs to the boot before this one.
  - **`boot_breadcrumb_text()` decodes a `phase=boot` argument** into the summary
    (step, sub-step, which paint was in flight, the core1 flag). It mirrors the
    ranges in qmk `boot_diag.c` and `tools/hil_probes/crash_record.py`; a new
    range there needs a branch here, or the summary falls back to "breadcrumb 0x…".
  - `PHASE_NAMES` / `RECORD_STRUCT` mirror the firmware enum and struct
    (`_Static_assert(sizeof == 48)` on that side); a phase added there needs a
    name here or the summary reads `phase N`.
  - ⚠️ **The dialog is retained for the LIFE OF THE TRAY and only ever appends —
    "Dismiss" hides the window, it does not forget.** So a crash from an hour ago
    rides along in the report about the one that just happened; a test session
    that fired seven triggers left all seven in every later problem report
    (field, 2026-09-04, which is how this was found). Three places hold state and
    they had no single gesture that agreed: the dialog's `records` list (nothing
    cleared it — only quitting the GUI), `CrashScanner._seen` (the dedupe, cleared
    by `forget()`), and the keyboard's own 4 KB flash archive (HID cmd 39 sub-op
    2). **`Clear` on the dialog now does all three**, wired to
    `core.clear_crash_record()` — which is `forget()` plus the erase — so a record
    cannot come back from one layer after being dropped from another.
    - It is **confirmed** because the keyboard's archive is the only durable copy:
      after Clear there is nothing left but the console log.
    - ⚠️ **A device that refuses still drops the host-side list**, deliberately.
      Keeping it because the keyboard was paused or mid-flash is exactly the
      complaint — stale records in every later report — so the failure is
      reported in the status line instead.
    - The button is absent when there is no `clear_cb`, since clearing here while
      the keyboard still held the record is the out-of-step state it prevents.
      `polyctl crash clear` remains the CLI route and covers the same three.
    - ⚠️ **The `except` around the device call is broad because an exception
      escaping a Qt SLOT takes the TRAY DOWN, not just the action** — PyQt calls
      the excepthook and then `qFatal`. Measured while mutation-testing: narrowing
      it to `OSError` **aborts the interpreter mid-suite**. It is the same abort
      `util/crash_log.py` exists to capture, so this is not defensive style.
    - ⚠️ **That also breaks the mutation harness in a NEW way: a mutation that
      ABORTS the process reads exactly like one that was not caught.** The run
      dies before unittest prints anything, so a `grep '^(FAIL|ERROR): '` finds
      nothing and the harness reports an empty "caught-by" — the result that means
      *your tests are worthless*. Same family as the ANSI-escape and
      mutation-never-applied traps in `qmk_firmware/keyboards/polykybd/docs/build/unit-tests.md`, and the same
      remedy applies one level up: **judge the run by the `Ran N tests` summary
      line existing**, not by the absence of failures.

---

## The problem scan

`services/problem_scan.py` watches for failures that otherwise reach only a log file,
and the tray offers *Report a Problem* the first time one appears in a session. It was
added after the status OLED's `oled_render offset command failed` (an I2C write that
did not land) turned up once in a rig probe and was seen nowhere else. Nothing is sent
by itself: the dialog leads to the same GitHub issue flow as the crash dialog.

Two sources, each behind its own setting, and one level for both:

| Setting | Default | What it does |
|---|---|---|
| `problem_scan_keyboard_console` | on | Match whole firmware console lines against `CONSOLE_PATTERNS`. |
| `problem_scan_host_logs` | on | A root-logger handler passes on this app's WARNING/ERROR records. |
| `problem_scan_level` | `errors` | `errors_and_warnings` also reports warning-severity patterns and WARNING records. |

- ⚠️ **Firmware lines carry no severity, so the console side is a CURATED list,
  never a keyword match.** Healthy output contains the words: the split-link stats
  line prints `transport_fail=0 … giveup=0` every few seconds. Each entry has its own
  regex, severity and a sentence a user can read. A new firmware failure message
  needs an entry in `CONSOLE_PATTERNS`, and a pattern that fires on a healthy board
  trains people to dismiss the dialog, so `problem_scan_test` pins the healthy
  stats line as a non-match. Crash records stay with `crash_report.py`.
- **A pattern can ESCALATE** (`escalate_after`, `escalate_window_s`,
  `escalated_summary`): a warning becomes an error once it matches that many times
  in the window, and is published at once with the new sentence, whatever the update
  interval says. The status OLED uses it. One failed I2C write costs one frame, and
  the next frame repaints it, so a single `oled_render … failed` is a warning and 3
  in 60 s are an error. Through 1.12.0 one occurrence was an error, and its dialog
  took focus and ended the idle animation over a frame the board had already
  repainted (field report, 2026-10-02). Firmware with `oled_i2c.c` retries a failed
  write and prints `oled_i2c:` detail lines (`oled_i2c_retried`, 10 in 60 s
  escalate). It also prints a `status display not responding` line, which is an
  error at once (`oled_i2c_stuck`).
- **Both scanners share `services/console_lines.LineAssembler`**: a console read is
  a report-sized fragment, and the crash scanner already reassembled lines by hand.
- **Once per process and source key.** A console pattern is keyed by its id; a host
  record by logger + UNFORMATTED message, so one call site logging different values
  is one problem. A repeat raises its count, and the raised count is re-sent as an
  update of the same problem at most once per `UPDATE_INTERVAL_S` (10 s), which the
  dialog merges by key. So a stuck line costs one event per 10 s, not one per
  line, and the count shown can lag by the last interval's repeats.
- ⚠️ **The handler sits on the ROOT logger, and the process that owns it decides
  what it covers.** The core installs one (`PolyCore.__init__`, removed in
  `shutdown()`); in-process mode that covers the GUI too. A daemon CLIENT tray is a
  separate process, so `host.py` installs its own and reads the two settings from
  the file per record. The forwarder installs none.
- ⚠️ **The handler must never feed itself.** Its callback emits an event, and a
  failing event observer is logged at ERROR. A per-thread guard drops every record
  logged while the callback runs; `PolyKybdConsole` (relayed console chunks) is
  ignored outright.
- **The dialog pops up ONCE per session.** Later problems are appended without
  raising it, so a condition that repeats a line cannot keep stealing focus.
- A problem seen while no tray is attached to the daemon is not replayed when one
  connects; the line is still in the logs.

---

## Two things that read as a crash and are not

- ⚠️ **"The tray icon is gone" is NOT the same as "the app crashed" — check the
  process list before diagnosing anything else.** Field, 2026-08-18: the tray
  vanished, `startup_log.txt` and `daemon_log.txt` showed nothing wrong, the user
  relaunched, and it read as a silent crash. `Get-Process pythonw | Select Id,
  StartTime` settled it in one command — **the original GUI was still running**,
  minus its icon. ⚠️ **Read that list in PAIRS: each launch showed TWO
  `pythonw.exe` entries** with the same start time and command line (6 processes
  for 1 daemon + 2 GUIs). Cause unestablished — so do not explain it, just don't
  double-count it into "two daemons are fighting over the device". `Get-CimInstance
  Win32_Process -Filter "Name='pythonw.exe'" | Select ProcessId, ParentProcessId,
  CreationDate, CommandLine` settles it: one of each pair parenting the other is a
  launcher stub, a shared parent would be two real instances. Three things conspired, all now fixed on this branch:
  - **The logon race.** The autostart scheduled task starts the GUI before
    Explorer's notification area exists; `Shell_NotifyIcon` fails and the icon
    never appears. Qt re-adds only on Explorer's `TaskbarCreated` broadcast, which
    it sends when it **restarts**, not when it finishes starting — so losing that
    race is permanent for the session. `host.py` called `setVisible(True)`
    unconditionally and nothing anywhere in the app called
    `isSystemTrayAvailable()`. Now `gui/tray_wait.py` waits for the tray (1→15 s
    backoff, 5 min cap) and logs both the wait and the eventual show.
    ⚠️ That check only looks for the shell's tray window, so it can say "available"
    while the add still fails; if this recurs *with* "icon shown" in the log, the
    remaining lever is a forced `hide()`/`show()` re-add.
  - **Nothing could have recorded a crash if there had been one.** Under
    `pythonw.exe` stderr is a black hole, and the app had no `sys.excepthook`, no
    `threading.excepthook`, no `faulthandler` and no `qInstallMessageHandler` — so
    PyQt's abort-on-unhandled-exception-in-a-slot (it calls the excepthook, *then*
    `qFatal`) left zero trace. `util/crash_log.py` + `gui/qt_crash.py` now capture
    all four, into `crash_log.txt`; a `session start` line with no matching
    `clean exit` is itself the diagnosis.
  - **Losing the tray costs the menu, not the keyboard.** Under daemon-by-default
    the daemon owns the device, window tracking and overlays, so it kept switching
    overlays for 14 minutes with no GUI attached — which is *why* nothing looked
    broken. Also note the control server logs **nothing** when a client connects or
    disconnects, so the daemon log can never date a GUI's death.
  - ⚠️ **A tray "Quit" and a crash were previously indistinguishable in the logs** —
    `quit_app()` writes no line. Don't reason about whether the GUI exited on
    purpose from `startup_log.txt`; use the crash-log markers.

- ⚠️ **The self-updater copies release files over a git checkout — `git log -1` can
  be months behind what is actually running.** `apply_update()` is
  `copytree(dirs_exist_ok=True)`: it overwrites and never deletes, and `copy2`
  preserves the *tarball's* mtime, so on-disk timestamps show the release date, not
  the day it was installed. A field machine sat on a July feature branch (HEAD
  0.9.47) while running v0.11.10 from the release, with 354 files showing as
  modified and a reflog untouched for two weeks. When a report's version doesn't
  match the branch, that is the explanation — the running code is the release, and
  `_version.py` on disk is the only thing that says which.

## When something is reported broken

- **Logs, crash reporting and the guided problem report are
  [`docs/diagnostics.md`](diagnostics.md)** — the Qt-free `log_bundle` service
  and its three front ends (tray, log viewer, `polyctl logs`), the pre-filled GitHub
  issue, and the modeless dialog a firmware `crash:` console line raises. Five
  things stay here because they bind code outside that subsystem:
  - ⚠️ **A NEW LOG FILE reaches nobody unless `LOG_SOURCES` knows about it.** That
    one declaration (filename, viewer tab title, whether it is time-sliced) replaced
    **four** hand-kept lists — `log_bundle.py` plus a `log_files` dict in `host.py`
    *and* in `forwarder.py`, which is a second tray app with its own viewer — and
    they had already drifted: `crash_log.txt`, the file whose whole purpose is
    proving whether the app crashed, shipped into **none** of them. Registering is
    only half: check the file's lines carry a sliceable `[YYYY-MM-DD HH:MM:SS,mmm]`
    prefix, because `slice_lines` starts `keep = False` and silently drops a whole
    file that has none.
  - ⚠️ **Never rotate, delete or `os.replace` `crash_log.txt`** — `faulthandler`
    holds the file DESCRIPTOR, so a rename leaves the live process dumping into a
    file nobody reads and eventually into a deleted inode, silently. It is bounded
    by an in-place trim before the fd exists, and cleared by TRUNCATION, which is
    safe only because every writer opens with `"a"` (**O_APPEND**).
  - **Redaction defaults ON for a report and OFF for "Collect logs…", deliberately** —
    a local bundle is a file you inspect before sending, a report is aimed at a
    public tracker. Same data, different destination, so the safe default flips.
  - ⚠️ **`polyctl logs` must work with NO host running** — it is routed before
    `connect()`, because the moment a user most needs the logs is the one where the
    app failed to start or the daemon died.
  - ⚠️ **"The tray icon is gone" is NOT "the app crashed"** — check the process list
    first (and read it in PAIRS; each launch showed two `pythonw.exe`). Under
    daemon-by-default the daemon still owns the device and keeps switching overlays
    with no GUI attached, which is exactly why nothing looks broken.

- **Forwarding from a remote machine fails SILENTLY in three different ways, and NONE of
  them is diagnosable from the forwarder's own log.** All three were hit on one
  setup that had worked for weeks (field, 2026-08-17); the forwarder log showed
  nothing but a repeating error with no cause in it. Check these before reading
  any code:
  - ⚠️ **A disabled relay reads as `Connection timed out`, NOT "connection
    refused"** — so the log looks like a network problem rather than a host that
    isn't listening. A closed port would RST, but the keyboard machine's firewall
    silently drops SYNs to a port nothing has bound, and the old allow-rule went
    away with the listener. The *cause* is logged once, on the **other machine**,
    by `RemoteHandler.listen_to_forwarder` ("Remote overlay entries are configured
    but the legacy plaintext window relay (TCP 50162) is disabled") — and only
    when remote entries are mapped and `window_report_network_enabled` is off. In
    daemon mode that line is in `daemon_log.txt`, not the tray log.
  - ⚠️ **`WindowReportServer` is started ONLY by `HeadlessHost`** (`headless.py`
    `_maybe_start_window_report_server` is its one construction site — `host.py`
    has none). So under `--no-daemon`, `window_report_network_enabled` is a
    **silent no-op**: the setting reads back true and nothing listens.
  - ⚠️ **A forwarded window is used only while the keyboard machine's OWN focused
    window is a `remote: true` mapping entry** (`active_window.py`
    `is_remote_mapping_entry`, the `elif` in the window tick) — normally the
    remote-desktop client you are viewing the other machine through (the shipped
    entry is `nxplayer`/NoMachine). Without such an entry both logs look perfectly
    healthy — the forwarder reports windows, the daemon receives them — and the
    keycaps simply never change.
  - The user-facing version of all three is the docs site's
    [Remote Machines](https://www.polykybd.org/using/multi-machine/) page
    (rewritten 2026-08-17, docs#51). ⚠️ **The relay gate that caused this shipped
    in 0.10.5 and the docs kept recommending the dead path for six weeks** — when
    you flip a transport off by default, move that page in the same change.
  - **Browser-URL matching DOES cross machines — but only over the authenticated
    RPC path** (`--report-rpc`; the forwarder gained this in 0.12.x). Three things
    had to be true at once, so if a `url:` / `urls-contains:` entry is not firing
    for a forwarded window, check them in this order: the forwarder runs its own
    loopback receiver for the extension (`handler/browser_url_source.BrowserUrlSource`,
    shared with `PolyCore` so the two roles cannot drift — the extension itself is
    unchanged and always POSTed to `127.0.0.1` on its own machine); the report
    carries the optional `url` param (**RPC only**); and `RemoteHandler._match_remote`
    passes it to the matcher. ⚠️ **The legacy plaintext relay deliberately does NOT
    carry the URL**: its framing is positional `handle;name;title;os` with the
    free-text field in the *middle*, so a title containing `;` already truncates the
    title and kills the `os` field — a fifth field would deepen a live bug on a
    transport that is off by default. Two details that are easy to get backwards:
    a **None url is STORED** (unlike a None os, which is ignored — the OS belongs to
    the sending machine, a URL to the window in that report, so keeping the last one
    would pin a stale site's overlay onto the next non-browser window); and the URL
    is **part of the window's identity on both ends**, because an SPA route change
    moves neither handle nor title — the forwarder re-sends on a URL change rather
    than waiting out its 15 s heartbeat, and `remote_changed` re-matches.
  - ⚠️ **A feature drawn for a forwarded window has two halves on two machines,
    and each can be the old one.** The forwarder decides the NAME it reports; the
    keyboard machine decides what to DRAW for it. The PolyKybd mark for PolyHost's
    own windows needed both: the forwarder to report `polyhost`, and a keyboard-side
    host carrying 4b7866a4 + 7e6745f9, which v0.23.2 did not. Neither log shows the
    other machine's version, so establish both before blaming either. Check the
    forwarder side with the `Active App: '<title>' <name> <handle>` line (the name
    must be the one the receiver keys on). Check the receiving side with its
    `Program mark for <name>` / `Nothing drawn for '<name>'` lines.

- **Telemetry — the client, the Cloudflare collector and its traps — is
  [`docs/telemetry-internals.md`](telemetry-internals.md).** One small JSON POST
  per install per day, **on by default**, opt out in the settings dialog or
  `polyctl telemetry disable`; `TELEMETRY_ENDPOINT` empty disables sending entirely,
  which is how it ships before a collector exists. Four things stay here:
  - ⚠️ **The payload is an ALLOW-LIST at both ends — a privacy guarantee, not a
    style choice.** The host can see window titles and app names, because it reads
    them constantly for overlays. `build_payload()` copies named fields and **never
    spreads a status dict**; the Worker rebuilds the row it stores. The frozen
    `PAYLOAD_KEYS` test exists to make an accidental widening fail loudly.
  - ⚠️ **There is NO in-app consent step.** The first-run dialog was removed, so the
    **release notes are the disclosure** and the one INFO line
    `_log_telemetry_notice` prints at every start is all a headless daemon can say.
    Do not gate that line on an "already told them" flag, downgrade it to debug, or
    drop it in a logging cleanup — and write the release notes *before* shipping a
    release that sets the endpoint.
  - **The collector is WRITE-ONLY by design** — no read route, therefore no route
    that can leak the dataset. Read the data with `wrangler d1 execute` or
    `telemetry-collector/dashboard.py --open`.
  - ⚠️ **`workers.dev` is CLOUDFLARE's zone, not ours**, so every zone-scoped
    Cloudflare product is unavailable here — WAF rate limiting and Cloudflare Access
    both. Anything configured as a Worker **binding** works; anything Cloudflare
    describes as "protect a route/hostname" needs a zone you own. This has cost a
    round twice.

## When something is reported broken (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


Logs, crash reporting and the guided problem report are
[`docs/diagnostics.md`](diagnostics.md); the three silent failure modes of
remote-machine forwarding are in the same file; the telemetry client and its collector
are [`docs/telemetry-internals.md`](telemetry-internals.md). Eight rules bind code
outside those files:

- ⚠️ **A NEW LOG FILE reaches nobody unless `LOG_SOURCES` knows about it.** That one
  declaration replaced four hand-kept lists which had already drifted —
  `crash_log.txt`, the file whose whole purpose is proving whether the app crashed,
  shipped into **none** of them. Registering is half: check the lines carry a sliceable
  timestamp prefix, or `slice_lines` silently drops the whole file.
- ⚠️ **Never rotate, delete or `os.replace` `crash_log.txt`** — `faulthandler` holds the
  file descriptor, so a rename leaves the live process dumping into a deleted inode.
  Clear it by TRUNCATION, which is safe only because every writer opens with `"a"`.
- **Redaction defaults ON for a report and OFF for "Collect logs…"** — same data,
  different destination, so the safe default flips.
- ⚠️ **`polyctl logs` must work with NO host running** — the moment a user most needs
  the logs is the one where the app failed to start.
- ⚠️ **`Connected to PolyKybd.` does not mean a usable device** —
  `_open_interfaces()` returns True when `HidHelper` found no raw HID interface
  (it sets `self.interface = None` and does not raise), so the core logs a
  connect and every command afterwards returns `'No Interface'`. Nor is
  `exclusive access and device already open` proof of a second process: the same
  function reassigns `self.hid` without closing the previous helper, so one
  process collides with the handle it is replacing. **Reading a bundle is the
  `triage-log-bundle` skill**, which carries these and the rest of the lines
  that lie.
- ⚠️ **The problem scan matches firmware console lines against a CURATED list
  (`problem_scan.CONSOLE_PATTERNS`), never keywords** — healthy output says
  `transport_fail=0 giveup=0`. A new firmware failure message needs an entry there
  to reach the user. Its log handler is on the root logger of whichever process
  installs it (the core, or a daemon-client tray), and must not log from its own
  callback. Details: [`docs/diagnostics.md`](diagnostics.md) → *The problem scan*.
- ⚠️ **"The tray icon is gone" is NOT "the app crashed"** — under daemon-by-default the
  daemon still owns the device with no GUI attached. Check the process list, in PAIRS.
- ⚠️ **The telemetry payload is an ALLOW-LIST at both ends — a privacy guarantee.**
  `build_payload()` copies named fields and never spreads a status dict. **There is no
  in-app consent step**, so the release notes are the disclosure and the one INFO line
  printed at every start is all a headless daemon can say: do not gate it, downgrade it
  or drop it in a logging cleanup.

