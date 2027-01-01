# Tests — traps, recipes and post-mortems

Extracted from `CLAUDE.md` 2026-09-14. The prose is unchanged; only heading levels
and relative links were adjusted to suit a standalone file.

## Tests

- **RUN the real entry point once before believing a mocked suite — the output is
  where format bugs live.** Same instinct as rendering a widget or rasterising an
  icon above, applied to the CLI: a suite whose fixtures you wrote can only be as
  right as your idea of the real data. `crash_summary()` reported *"2 native fault
  dump(s)"* for a single crash, because a fatal signal prints **both** a
  `Fatal Python error` line and a `Current thread` line and the unit fixture had
  only the first. Every test passed; one `polyctl logs bundle` in a temp dir with
  a realistic file showed it immediately (2026-08-18). Cheap recipe: make a temp
  dir, write a realistic log, run the actual command, read the artifact —
  `cd /tmp/x && PYTHONPATH=<repo> <repo>/.venv/bin/python -m polyhost.cli.polyctl
  logs bundle --since 1h`, then unzip and look. It is ~30 s and it has now caught
  two bugs in one PR that the tests could not see.

- ⚠️ **A FAKE THAT IMPLEMENTS THE CONTRACT CANNOT TEST THE CONTRACT — and it is the
  mutation escape this repo's fixture idiom produces most.** Two of them in one
  session (2026-09-21), the same shape with different fixes:
  - Every test patched `frontmost_app` *itself*, so the mutation *"`frontmost_app`
    forgets the pid"* survived — nothing ever exercised the real function. Fake at
    the **boundary the function crosses**, not the function: inject a fake module
    into `sys.modules`, or patch `subprocess.run`, and let the real code run.
  - Every test then faked the subprocess **output**, so *"reverse the two values
    inside `_FRONTMOST_SCRIPT`"* survived too — the parser was exercised without the
    script that feeds it. When two artifacts must agree on an ORDER, no fixture can
    pin it, because the fixture asserts one side against itself. **Assert on the
    artifact**: `_FRONTMOST_SCRIPT`'s single `return` line must place `procID`
    before `procName`.

  The question that catches both: *what would this test still pass with if the code
  under test were deleted?* If the answer is "the fixture", the fixture is the thing
  being tested.

- ⚠️ **A fake module in `sys.modules` must have every attribute the import line
  reads, and the test must assert that the faked call ran.** A `SimpleNamespace`
  has no `__name__`, so `from ctypes import wintypes` fails with `ImportError` when
  the fake has no `wintypes`. Under a broad `except`, the "error is swallowed" test
  then passes on that `ImportError` and never reaches the call it means to fail
  (`tests/util/process_priority_test.py`, found by Revix on #1156, 2026-12-16).
  Set `fake.wintypes = wintypes` and assert `fake.WinDLL.assert_called_once()`.

- ⚠️ **A MODAL's re-entrancy can only be MODELLED, never executed — and the
  model still earns its keep.** The suite cannot open a real dialog, so the thing
  `_fallback_prompt` exists to prevent (`QDialog.exec_()` spinning a nested event
  loop that dispatches the rest of the queued `job_done` batch — see
  `hid-worker-refactor.md`) cannot be reproduced directly. What works is to
  make a STUB prompt raise the other event from inside itself, then assert on the
  ORDERING rather than on any flag:

  ```python
  def _host_prompt(rel):
      order.append(f"host-open:{rel.version}")
      app._on_fw_up_available(_FwRel())     # arrives mid-dialog
      order.append(f"host-close:{rel.version}")
  # serialized  -> host-open, host-close, fw
  # re-entrant  -> host-open, fw, host-close
  ```

  Cover BOTH outcomes of the dialog, because they differ: a **declined** prompt
  starts nothing and the next queued prompt must still run; an **accepted** one
  starts work, and the queue must then be dropped (set `app._update_progress` to
  a sentinel to model that).
  ⚠️ **Read the limit honestly.** Across #257 this suite was green and
  mutation-checked at every round, and still shipped three successive versions of
  the same defect — each one at a call site the previous fix had not covered. The
  model tests the serializer you wrote; it cannot tell you which doors bypass it.
  For that, make the invariant **greppable** (one entry point, so
  `grep '_prompt_and_install('` finds only the definition) and check the grep.

- ⚠️ **`polyhost/forwarder.py` is UNTESTABLE in the documented environment — put
  any forwarder logic worth testing in a Qt-free module instead.** It imports
  `pywinctl` at module load (the backend selection at the top), and pywinctl is
  **not** in the full-suite dependency list above, so the module cannot even be
  imported in a normal test run — a `DISPLAY` is necessary but not sufficient.
  `PolyForwarder.__new__` (constructing the object without `QApplication.__init__`,
  to call one plain method) fails at the *import*, before Qt is reached. Hence the
  `--host-file` reconnect fix (2026-08-17) put the connection lifetime in
  `server/window_report_client.py` `WindowReportSession` — stdlib-only, 10 unit
  tests — and left only the two-line "no target ⇒ close" branch in the forwarder.
  A test gated on both `DISPLAY` and pywinctl would be permanently skipped, which
  is worse than none: it reads as coverage.

- ⚠️ **Run a baseline IN the checkout beside `qmk_firmware/`, never in a worktree
  elsewhere.** About 65 tests read `../qmk_firmware` and SKIP when it is absent. A
  `main` baseline in a worktree under the scratchpad (2026-09-23) reported
  `errors=3, skipped=104`; the same commit in place reported `failures=8,
  errors=23, skipped=39`. The worktree run looked greener, and diffing a branch
  against it reported 28 new failures that `main` had too. Check out the base
  in place (clear `__pycache__` both ways), and compare the `skipped=` counts
  before the failure sets.

- **Test discovery**: test files follow `*_test.py` naming under `tests/` mirroring `polyhost/` structure. pytest is disabled in VS Code config; use `unittest`. New test packages require an `__init__.py`.
  - ⚠️ **`patch.object(Class, "method")` does NOT reach a fixture that already
    BOUND that method** — and the repo's own fixture idiom is what creates the
    trap. Several suites deliberately bind the real implementation onto a
    `SimpleNamespace` stand-in (`functools.partial(PolyCore._x, core)`, or a
    lambda) so the shipped bookkeeping is what runs; that partial captures the
    function object at fixture-build time, so a later `patch.object` on the class
    rebinds the attribute the partial no longer consults. The patch is a silent
    no-op and the test fails for a reason that has nothing to do with the code
    (2026-09-08, the volatile-mode re-assert test). Either drive the real input —
    for a time-based rule, move the clock (`core._started_at = time.monotonic() -
    601`) — or override the attribute **on the instance**, which is what the code
    actually calls.
  - ⚠️ **Appending test methods after a file's trailing `if __name__ ==
    "__main__":` block registers NOTHING, and the suite stays green.** The
    indented `def`s become part of the `if` body, so they parse, never run, and
    never appear as failures. Hit while adding 5 CLI tests (2026-08-20); the
    only tell was that the run reported **44 tests before and 44 after**.
    Generalise: after adding tests, check the **count changed**, not just that
    the suite is green — `python3 -m unittest ... 2>&1 | tail -3` prints it.
    Same family as the mocked-suite traps above: green is not evidence your new
    code ran.

- ⚠️ **A stale `.pyc` can survive a CORRECT fix — clear `__pycache__` before you
  disbelieve your own change.** Python invalidates cached bytecode on
  **(mtime, size)**, so a **length-neutral edit landing in the same mtime second**
  as the existing `.pyc` is invisible to it and the *old* code keeps running. That
  is not exotic: it happened here renaming a format placeholder `stale` → `state`
  (5 chars → 5 chars) moments after the previous write, and the test kept failing
  with the *old* `TypeError` while the source on disk was already right — the
  traceback even quoted a line that no longer existed. Tell: a traceback whose
  quoted source doesn't match the file. Fix:
  `find . -name __pycache__ -path "*/polyhost/*" -exec rm -rf {} +`. Suspect it
  whenever a fix "doesn't take" — especially after a `cp`/restore, which sets a
  fresh mtime but can land in the same second.
  - ⚠️ **A mutation-test harness hits this on the RESTORE, where it corrupts the
    VERIFICATION rather than the fix** — the worse direction, because the natural
    reading is "my change broke something". Measured 2026-09-08: after three
    mutations of `macro_label.py`, `diff` reported the file byte-identical to the
    baseline while the suite still failed all three mutants' tests, the interpreter
    having loaded bytecode compiled from the last mutant. **Clear `__pycache__`
    after restoring, not only after editing**, then re-run — the confirmation run
    at the end of a mutation sweep is exactly where this lands.

- **Unit tests in CI**: `.github/workflows/host-tests.yml` runs
  `scripts/run_tests.py --timeout 600` on every pull request and every push to
  `main` that changes more than Markdown or `.claude/` (the `vscode-extension`
  READMEs still count), and by hand (Actions tab → *Host tests* → *Run workflow*), with Python 3.12
  on Linux, macOS and Windows. `tests/fuzz` is left out on all three because
  `host-fuzz.yml` runs it (see below). **`codeql.yml` analyses every PR** as well.
  - **A pull request that changes only files of one system runs on Linux and that
    system.** `scripts/ci_systems.py` has the list of those files. Linux always runs, and
    a file that is not in the list runs all three. Add a new file for one system to the
    list. A push to `main` and a run by hand test all three, so read the run on `main`
    after such a merge.
  - The macOS job runs on an Intel Mac (`macos-15-intel`). `app-installer.yml` tests the
    installer on an Apple chip (`macos-latest`).
  - **When GitHub has no macOS runner**, it cancels the job after about 15 minutes with
    the annotation *"The job was not acquired by Runner of type hosted"*. A PR that
    changes no macOS file (`SYSTEM_FILES`) can then be merged without that job. The run
    on `main` tests macOS; run the job again when it is cancelled there too, and fix a
    failure there before anything else. A macOS job that ran and failed still blocks the
    merge.
  - **Linux** runs every other package, under `xvfb-run -a` with
    `QT_QPA_PLATFORM=offscreen`. At a crash the job keeps a core file, and the step
    *Native stack at a crash (Linux)* prints the stack of every thread with `gdb`:
    faulthandler shows only the Python frames.
  - A GUI test that reads a dialog's widgets does not need the window on screen.
    Patch the dialog's `show()` and `bring_to_front` instead of showing it. Showing
    the real window crashed the suite inside `show()` in CI, on Linux and macOS
    (`split_link_dialog_test`, 2026-12-18 to 2026-12-20), and never locally.
  - **macOS** and **Windows** leave out the packages in the table, with
    `--exclude DIR`. A change to one of these packages is not tested on that system.
    The workflow file has the same list as comments. Remove a directory from the
    list when its tests pass there; never mark a single test as skipped to make a
    job pass.

    | not run on | package | reason |
    |---|---|---|
    | macOS | `tests/server` | `window_report_server_test.test_concurrent_clients`: one of five clients that connect at the same moment is refused |
    | macOS | `tests/services` | `shell_title_test.BashOnAPtyTest` runs `/bin/bash` 3.2 and sees no title escape; three `shortcut_source` tests expect a machine with no usable accessibility backend, and the runner has one |
    | Windows | `tests/server`, `tests/client`, `tests/headless`, `tests/mcp` | the fixtures give the control server a socket file path; on Windows the endpoint is a named pipe and `multiprocessing` refuses the path. A test that fails in `setUp` there leaves its patches active for later tests (`tests/settings_test.py` then failed 37 times) |
    | Windows | `tests/services` | `linux_udev_test` calls `os.getuid`; `updater_test`, `add_to_startup_test`, `editor_plugins_test`, `agent_remote_test`, `icon_library_test`, `session_peer_test` and the `shortcut_source` tests expect POSIX paths and file modes, or a machine with no accessibility backend |
    | Windows | `tests/cli` | three tests of the editor-plugin and shell-title commands compare POSIX paths |
    | Windows | `tests/core` | `unicode_mode_test` reads the real WinCompose state of the runner; `window_timing_test` compares a path written with `/` |
    | Windows | `tests/gui` | `label_fit_test` and `about_dialog_test` depend on the fonts and the Qt platform plugin of the runner; `file_dialogs_test` compares a path written with `/` |
    | Windows | `tests/res`, `tests/tools` | `cairosvg` finds no cairo library; two generator tests (kicad, thunderbird) do not find their block in the mapping file |
    | Windows | `tests/ableton_remote_script` | `Sender.flush` calls `select()` with three empty lists, which Windows refuses (WinError 10022) |

  - The runners have no `qmk_firmware` checkout beside the repository, so every
    test that reads `../qmk_firmware` skips there. `firmware-tests.yml` runs these files
    after each merge to `main`, with the current firmware. Before a merge, run them
    yourself for a change they cover, with both checkouts side by side (about a minute):
    `xvfb-run -a .venv/bin/python scripts/run_tests.py --firmware --timeout 600`. For a
    change to the layout editor or the macro keycaps write `--firmware all --jobs 4`, as
    the workflow does (about 2 minutes). `--jobs` runs each test file in its own process.
    Both runs fail when a test skips because a firmware file is missing.
  - The job has `timeout-minutes: 45` on Linux and macOS and 25 on Windows. In December
    2026 Linux took 16 to 25 minutes, the Intel Mac 34 to 44 and Windows 6 to 11. Raise
    it when a healthy run comes near it.
  - ⚠️ **A test must not depend on the machine it runs on.** The first run on the
    GitHub runners failed on four such tests on Linux alone: a sleep that took
    longer than its nominal time, a default font without CJK glyphs, a font where
    `elidedText()` and `horizontalAdvance()` disagree by a pixel, and a Node
    version with another default test reporter. Measure what a sleep really took,
    give a text-layout test fixed advances (`_FixedMetrics` in
    `tests/gui/menu_tiles_test.py`), name the output format of a tool you parse,
    and set the system a platform-dependent function is asked about
    (`system="Linux"`, `_IS_MACOS`, `_active_os`).
  - ⚠️ **Six CodeQL Python rules new code here keeps tripping, and the fix for
    each** (#301, 2026-10-01: ten alerts in one scan, then one more from the fix):
    - `import unittest` beside `from unittest import mock` → write
      `import unittest.mock as mock`.
    - A side-effect import such as `import polyhost.util.log_util  # noqa: F401`
      is still "unused" — **`noqa` silences pyflakes, not CodeQL.** Drop it when
      the module under test already loads it, and prove that by running the test
      FILE on its own (a whole-suite run has it loaded by some other module).
    - A module global that only keeps a `QApplication` alive is "unused" → create
      it in `setUpClass` and keep it on the class.
    - A subclass that skips `super().__init__()` is **error** severity and fails
      the check.
    - ⚠️ Calling `super().__init__()` and then reassigning an attribute the base
      set raises a SECOND alert ("overwriting attribute in super-class"), which is
      what the first fix for the rule above did. What settles both is a hook: the
      base class does its I/O through an overridable method, the subclass
      overrides the method, and the base constructor sets every attribute itself
      (`HidHelper._enumerate()` / `_open()`, overridden by `MockHidHelper`).
    - `os.chmod` to a group- or world-readable mode (0644, 0640, `0o600 | 0o040`)
      is "Overly permissive file permissions", **high** severity, and fails the
      check, also in a test fixture (#1128, 2026-12-11: two red runs). A fixture
      that only needs some mode other than 0600 uses 0700. A test that checks the
      group or world bits themselves keeps the mode it needs, such as 0o666 in
      `linux_udev_test.py` for a world-writable rule file: expect the alert on a
      PR that adds or changes that line, and say on the PR why the mode is needed.

- **GUI tests need a display**: `tests/gui/host_client_test.py` constructs the real `PolyHost` (default + `--connect` client mode) in a subprocess (one `QApplication`/process; `pynput` needs X) with Qt forced to `offscreen`. They **skip unless `DISPLAY` is set** — run them under a virtual X server: `xvfb-run -a .venv/bin/python -m unittest tests.gui.host_client_test`. `host.py` can't even be *imported* without an X server (pynput at module load), so plain `unittest discover` skips them. Installing `x11-xserver-utils` (xrandr) lets the in-process path construct under xvfb too (pywinctl/pymonctl `sys.exit(1)` without it). `tests/gui/forwarder_host_test.py` does the same for the real `PolyForwarder` (needs `pywinctl` too, else it skips): one subprocess runs the host setup scenarios (`--host`, `--host-file`, a found address, the unpaired and detection-off cases), the watcher calls on a window change and on a failed send, and the legacy relay against a fake socket. Nothing in it uses the network or the connection table.
  - ⚠️ **`tests/handler/active_window_test.py` needs a display too.** Without one
    every test in it SKIPS ("active_window needs a display: Bad display name") and
    the run still prints `OK`: 129 skips on 2026-10-24, including the app-name
    matching tests for a new overlay set. Run it under `xvfb-run -a` and check
    the skip count.
  - ⚠️ **Do not chain two `xvfb-run -a` invocations in one shell command** — the
    second one hangs (observed ~10 min at 0.7% CPU / 4 s CPU time, on a suite
    that had run green in 27 s moments earlier; both were auto-picking a display).
    Run them as separate commands.
  - **To RENDER a widget headless (screenshots for the docs), you need BOTH
    `xvfb-run` and `QT_QPA_PLATFORM=offscreen`** — and for opposite reasons. Qt's
    **xcb** plugin does not load in the container at all ("Could not load the Qt
    platform plugin xcb ... even though it was found"), so a real display does not
    help Qt; `offscreen` renders into pixmaps perfectly well. The X display is
    still required, but only for **pynput**, which `host.py` imports at module load
    and which refuses to import without an X connection. Hence
    `xvfb-run -a env QT_QPA_PLATFORM=offscreen .venv/bin/python …` —
    **`tools/render_tray_menu.py`** does exactly this to regenerate the tray-menu
    screenshots used by the docs site (real `QMenu`, real labels/icons/order, driven
    in `--connect` client mode against a fake connected core, since a menu with no
    keyboard attached renders entirely greyed out).
    - ⚠️ Size a menu with **`resize(sizeHint())`, never `adjustSize()`**:
      `adjustSize` clamps a window to **2/3 of the screen**, and the offscreen
      platform reports an 800×600 screen — so anything taller than 400 px is
      silently cropped. The developer-mode menu lost its last row that way, with no
      warning and no error; only looking at the PNG caught it.
    - **Does a dialog fit at its smallest size? Measure, then look.** Show it at its
      minimum size (offscreen), then compare
      `scroll.widget().minimumSizeHint().width()` with `scroll.viewport().width()`.
      When the first is larger, something forces a width the window cannot give:
      a sideways scroll bar if the policy allows one, otherwise clipped text on the
      right. To find it, loop over `page.findChildren(QWidget)` and print the ones
      with a large `minimumSizeHint().width()`. Then save `dlg.grab()` as a PNG and
      `Read` it. Three causes in the Integrations dialog (2026-11-21): a `QCheckBox`
      with a long text (a `QCheckBox` cannot wrap: use `ui_kit.wrapped_checkbox`),
      a line edit beside two buttons, and a long path label (give it
      `QSizePolicy.Ignored`).
    - **`tools/render_layout_editor.py` is the same trick for the LAYOUT EDITOR**,
      and the docs site's `using/keymap-editor` screenshots come out of it. It
      builds the real `KbLayoutDialog` against a fake core whose keymap is parsed
      from the FIRMWARE — the `LAYOUT_*` macro bodies zipped against
      `keyboard.json`'s matrix positions — so every key shows what the keyboard
      really has there. `--compare` additionally writes a Symbol/Preview/Real
      close-up.
      - ⚠️ **The layer TABS come from `layer_names.c`, not from `keys_com/layers.h`.** A
        real editor draws `DYNAMIC_KEYMAP_UPDATE_MAX_LAYER_COUNT` (8) tabs named
        `Qwerty`/`ColemkDH`/`Fn`; the enum has 12 entries named `_L0`/`_ADDLANG1`.
        Rendering from the enum therefore produces a screenshot with four tabs too
        many that **contradicts the docs page describing the real names** — which
        is what the first cut did.
      - ⚠️ **`show()` it before the first `fitInView`, even offscreen.** An unshown
        widget has not laid out, so the view still reports its pre-resize size and
        the FIRST mode captured renders a postage-stamp keyboard in a full-size
        panel while every later one is correct. That reads as a mode-specific bug
        rather than a layout race.
      - ⚠️ **At board scale Preview and Real are indistinguishable** — a keycap
        lands in ~50 px, far too small for the OLED simulation's bloom and pixel
        grid to survive. Only a magnified CROP shows the difference, which is why
        `--compare` exists and why the docs figure is a close-up rather than three
        whole boards.

- ⚠️ **`unittest discover -s ./tests` IS NOT THE SAME RUN as `scripts/run_tests.py`,
  and the difference is 25 failures that do not exist.** `-s ./tests` makes
  `tests/` the discovery start dir, so `unittest` PREPENDS it to `sys.path`.
  ⚠️ **The repo root is not removed** — it is still there, second — so the cause
  is not a missing root but a **package collision**: `tests/tools/` is a real
  package (it has `__init__.py`) while the repo's own `tools/` is a *namespace*
  package (it has none), so whichever directory is found first wins, and
  `import tools` resolves into the test tree:

  ```
  discover -s ./tests   sys.path[:2] = ['…/PolyKybdHost/tests', '…/PolyKybdHost']
                        tools.__path__ -> ['…/PolyKybdHost/tests/tools']
                        import tools.gfx_font -> ModuleNotFoundError
  run_tests.py          sys.path[:2] = ['…/PolyKybdHost', '…/PolyKybdHost/scripts']
                        tools.__path__ -> _NamespacePath(['…/PolyKybdHost/tools'])
                        import tools.gfx_font -> OK
  ```

  The runner passes the repo root as `top_level_dir`, which is what keeps the
  real `tools/` reachable. The casualties are the modules that reach it
  *indirectly* — `polyhost/services/macro_label.py` imports `tools.gfx_font` for
  the header parser — which is why the failures surface in the macro/keycap
  tests rather than anywhere near `tools/`.

  Measured on one unchanged tree, 2026-09-23:

  | invocation | tests | result |
  |---|---|---|
  | `unittest discover -s ./tests -p "*_test.py"` | 3418 | 5 failures, 21 errors |
  | `scripts/run_tests.py` | 3441 | **1 error** (`import cairosvg`, genuinely absent) |

  The 25 extras cluster in `macro_keycap_editor`, `macro_tab`, `macro_label` and
  `shortcut_source_macos`, which reads exactly like a real regression in the area
  you just touched. A whole baseline cycle went into attributing them to a branch
  that had not caused any of them. **Use the runner for a whole-suite run**; the
  `-m unittest tests.some.module` form is fine for one module.

- ⚠️ **Baseline a branch IN PLACE — a `git worktree` baseline is FAIL-OPEN.**
  Comparing your branch against its parent by checking the parent out into a
  worktree under `/tmp` looks careful and is not: every test gated on a sibling
  checkout (`../qmk_firmware` — the firmware fonts, the preview data) silently
  **skips** there, because the sibling is not beside the worktree. Measured:
  **129 skips in the worktree vs 44 in the real checkout**, which presents as
  your change un-skipping 85 tests. Instead, in the real checkout:

  ```bash
  git checkout HEAD~1 -- <the files your change touched>
  mv <any added asset dirs> /tmp/aside            # untracked adds, moved not deleted
  find . -name __pycache__ -type d -prune -exec rm -rf {} +
  xvfb-run -a .venv/bin/python scripts/run_tests.py > /tmp/before.log 2>&1
  # ...then restore, and diff the SORTED failure IDs, not just the counts
  grep -E "^(FAIL|ERROR):" /tmp/before.log | sort -u > /tmp/before.ids
  ```
  ⚠️ Clear `__pycache__` after **restoring** too, not only after checking out —
  see the stale-`.pyc` entry above.

- ⚠️ **A `skipUnless` guard that checks a SUBSET of what the code checks turns a
  missing dependency into an INFINITE HANG.** `tests/gui/fontpack_extend_dialog_test.py`
  set `_FONTGEN` by importing numpy + freetype, while the dialog's `_build()` asks
  `_missing_fontgen_deps()` — freetype, uharfbuzz, fontTools, numpy **and** PIL. On
  a machine carrying a partial set the guard said run, `_build()` found a dep
  missing, and took its non-`auto` error path: a **modal** `QMessageBox.warning`
  with nobody under xvfb to dismiss it. Measured 2026-09-23 with uharfbuzz absent:
  48 minutes, no output after the first two seconds, the process alive and idle.
  Fixed by deriving the guard from the dialog's own function.
  - **The failure mode is the lesson, not the mismatch.** A missing dep normally
    skips or errors; this class *hangs silently*. Any modal in a test does.
  - The two things that name it: `scripts/run_tests.py`'s watchdog, or
    `py-spy dump --pid <pid>` on the wedged process (`pip install py-spy`), which
    printed the exact frame in seconds.

- **Use `scripts/run_tests.py` when a run might hang — it has a stall watchdog.**
  Twice on 2026-08-03 the suite wedged past a 200 s timeout with **no output at
  all** — and a bare `timeout` kill discards exactly the information you need. The
  runner arms `faulthandler.dump_traceback_later(..., exit=True)`, so a stall
  prints every thread's stack and fails the command:
  `python scripts/run_tests.py [--timeout 120] [-s tests/device]`.
  ⚠️ **`--timeout` is PER TEST** — the watchdog re-arms as each test starts, so a
  stall means one test (with its fixtures) ran past it. The WHOLE run still has to
  finish before whatever kills the shell, or the dump is lost — under a 120 s tool
  timeout an outer kill lands first: SIGTERM, exit 143, **no traceback**. Run it
  backgrounded, or raise the Bash tool's own timeout well past the run.
  ⚠️ **In the cloud container the full suite needs `--timeout 600`.**
  `tests/services/icon_library_test` builds the icon library: its 19 tests took
  346 s there, and one of them runs past the default 120 s per test. The default
  then stops the run at that test with a stall dump that looks like a hang
  (2026-11-05):
  `xvfb-run -a .venv/bin/python scripts/run_tests.py --timeout 600 > /tmp/tr.log 2>&1`.
  Redirect to a file (`> /tmp/tr.log 2>&1`) and read the whole thing; do **not**
  pipe it through `tail`, which has eaten the dump before.
  - ⚠️ **Why the watchdog is per test (2026-10-01): every whole-run figure went
    stale.** This note said ~25 s, then 2354 tests and 65–90 s under xvfb
    (2026-09-08), and on 2026-10-01 the suite was 3755 tests and 125–131 s with
    offscreen Qt — past the old 180 s default's comfort and moving. Do not write a
    new figure down; the per-test window is what stays true. Worse than a wasted
    run, a whole-run budget below the real length fired with a misleading dump: at 60 s the dump
    lands wherever teardown happens to be, and on the run that produced this note
    that was the main thread in `PolyCore.shutdown` → `worker.run_sync` — i.e. an
    almost exact match for the `ControlServer.stop()` deadlock documented as FIXED
    below, complete with ~20 threads parked in `recv_message`. **A watchdog dump is
    only evidence of a stall if the run actually exceeded a realistic budget**;
    check the wall clock before reading the stack.

- **✅ The intermittent test-suite stall is FIXED (2026-08-11): it was a deadlock in
  `ControlServer.stop()`, not environment flakiness.** It had gone unexplained
  across ~3 sessions and 20+ non-reproducing runs; the watchdog dump (finally
  captured once `--timeout` sat under the shell limit) points at it exactly.
  The hang is on the **main thread**, in
  `tests/server/instance_test.py::test_probe_auth_mismatch_is_not_stale` →
  `ControlServer.stop()` → `mpc.Client(...)` → `answer_challenge` →
  `recv_bytes`, i.e. blocked forever in the authkey handshake.
  - **Mechanism.** `stop()` sets `_running = False` **first**, then connects a
    throwaway `mpc.Client` to unblock the blocking `accept()`. But
    `multiprocessing.connection.Client` with an `authkey` performs a **blocking,
    un-timeoutable** challenge/response, and only a thread sitting inside
    `Listener.accept()` answers it. If the accept loop has already observed
    `_running == False` and exited, nothing ever delivers the challenge: the OS
    backlog completes the connect, and `stop()` blocks forever on the main
    thread — wedging the whole run.
  - **Why THIS test.** The auth-mismatch case deliberately drives the accept
    loop through its `AuthenticationError` path immediately before `stop()`,
    which is exactly the window where the loop re-checks `_running` and leaves.
    That is why the stall is rare, un-reproducible on demand, and always lands
    near the end of the suite.
  - **This supersedes the earlier "unexplained environment flakiness" note.**
    Ruled out then and still not the cause: orphaned processes, stale control
    sockets, and the `daemon=True` `RemoteCore` event pump (the ~20 threads
    parked in `recv_message` in the dump are that pump and the per-connection
    readers — they are noise, not the hang; **read the `Current thread` /
    unittest-framed stack, not the thread count**).
  - **The fix: waking `accept()` never needed a handshake at all.** `stop()` now
    pokes the endpoint with a **bounded raw connect** (`_wake_accept()`: an
    `AF_UNIX` socket on POSIX, an `open()` of the named pipe on Windows) instead
    of an `mpc.Client`. A bare connect wakes the socket regardless of whether any
    thread is in `accept()`, and `_accept_loop` **already** exits on the raised
    handshake error — so the whole authenticated round-trip was doing nothing the
    teardown needed, while supplying the only way to block. Note this beats the
    three options this note used to suggest: closing the listener first does not
    reliably wake a blocked `accept()` on Linux (which is *why* the poke exists),
    and timing-out or threading the `mpc.Client` only bounds the hang instead of
    removing it.
  - ⚠️ **`WindowReportServer.stop()` already had this exact fix, comment and all**
    ("A bounded raw socket is used deliberately rather than an authed
    `mpc.Client`… would block `stop()` forever"). The lesson is about *search*,
    not design: the deadlock was diagnosed from a stack trace across three
    sessions while a sibling module in the same package carried the remedy and
    the rationale in prose. **When a bug is found in one of the servers, grep the
    other two (`control_server` / `window_report_server` / `browser_report_server`)
    for the same shape before designing anything.**
  - **Measured, so don't re-litigate the rate:** 5/5 clean runs on the fix vs a
    stall on run 3 of 3 on `main` (~35 s each, 1417 tests). The regression test is
    `tests/server/control_server_test.py::StopDoesNotDeadlockTest`, which forces
    the accept thread out *without* `stop()` and then asserts `stop()` returns —
    i.e. it pins the race, not the symptom, and it fails against the old
    implementation.

## Property and fuzz tests (`tests/fuzz`)

`tests/fuzz/*_fuzz_test.py` use Hypothesis on the code that reads bytes or text from
the keyboard, from files, from the network or from other processes: PRC images, mapping
bit packing, font packs, macro bodies, keycode text, crash-log markers, log-bundle line
parsers, the HID and serial reply parsers, the local control socket's request dispatch,
the network window-report endpoint and its shortcut list, accelerator strings from other applications' accessibility trees, agent
hook payloads and network agent reports, the cloud relay's WebSocket frames, sealed
reports, join codes and channel file, tutorial scripts, the Westwood and StarCraft game
file formats and the game key-binding files. Each test checks a round trip where an
encoder exists, that a decoder given arbitrary input raises nothing except its
documented exception, or that what a parser accepts matches a model of the format
written in the test.

`tests/fuzz/profile.py` defines four profiles: `default`, `fuzz`, `nightly` (200000
examples, the scheduled CI run) and `paths` (fixed seed, used by `scripts/fuzz_paths.py`).
The normal suite uses `default` (50
examples per test, 2 s deadline, no example database), so the runner needs nothing
extra. For a long run, select `fuzz` (20000 examples per test, no deadline):

```bash
POLYKYBD_HYPOTHESIS_PROFILE=fuzz .venv/bin/python -m unittest discover -s tests/fuzz -t . -p "*_fuzz_test.py"
POLYKYBD_HYPOTHESIS_PROFILE=fuzz .venv/bin/python -m unittest tests.fuzz.macro_body_fuzz_test
```

The whole long run takes about 30 minutes. Use `-m unittest` for it, not
`scripts/run_tests.py`: some tests take longer than the runner's 120 s per-test
watchdog. The `fuzz` profile keeps failing examples in `.hypothesis/` (ignored by git)
and replays them first on the next run. When a run finds a bug, fix it in its own
commit and add the shrunk example as an ordinary test next to the module's other tests.

### In CI (`.github/workflows/host-fuzz.yml`)

- **On a PR** that changes a `polyhost` module the fuzz tests import, `tests/fuzz/`, the
  requirements or the workflow: the whole package on the default profile (about 1 s),
  and `python scripts/fuzz_paths.py --check`, which fails when the workflow's `paths:`
  list no longer matches what `tests/fuzz` imports. After adding a fuzz module or an
  import, run `python scripts/fuzz_paths.py` and copy its list into `paths:`.
- **Every Wednesday and Sunday at 02:17 UTC** on `main`: one job per module on the
  `nightly` profile (200000 examples per test). Each job keeps its `.hypothesis/`
  example database in the Actions cache, so an example that failed once is tried first
  next time. A failed module opens an issue `Fuzz failure: <module>` with the label
  `fuzz-crash`; the job log shows the falsifying example.
- **From the Actions tab** (*Host fuzz* → *Run workflow*): the same long run, with the
  `nightly` or `fuzz` profile.

## Tests (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


`*_test.py` under `tests/` mirroring `polyhost/`; **unittest, not pytest**. Use
`scripts/run_tests.py` when a run might hang — it arms a stall watchdog that prints every
thread's stack. ⚠️ **`--timeout` bounds ONE test, not the run** (it re-arms per test),
so it needs no tuning as the suite grows. Do not write the suite's length or test count
down anywhere: every figure this file has carried went stale, and a whole-run budget set
from one fired on a healthy run. Run the full suite backgrounded, or under a tool timeout
well past it, since an outer kill throws the dump away.
GUI tests need `xvfb-run -a`; rendering a widget headless needs `xvfb-run` **and**
`QT_QPA_PLATFORM=offscreen`, for opposite reasons. The rest — the fixture traps, the
headless-render recipes, and the `ControlServer.stop()` deadlock post-mortem — is in
[`docs/testing.md`](testing.md).

- **No keyboard needed: `dev_mock_primary` (+ `dev_mock_protocol`) makes the mock the
  device**, and its overlay path is the real `PolyKybd` over `MockFirmware`, a Python
  copy of the firmware's side of the HID channel with a `FaultPlan` for the recovery
  paths. ⚠️ It copies the firmware's QUIRKS too, on purpose. What it models, what it
  does not, the board view and the sweeps: [`docs/mock-device.md`](mock-device.md).
- ⚠️ **HOW YOU INVOKE THE SUITE CHANGES THE ANSWER, and both wrong ways look
  like results.** `unittest discover -s ./tests` PREPENDS `tests/` to
  `sys.path`, and `tests/tools/` then SHADOWS the repo's own `tools/`, so
  anything reaching `tools.gfx_font` blows up: measured on one tree,
  **3418 tests / 5 failures + 21 errors** against
  `scripts/run_tests.py`'s **3441 / 1 error**. And a baseline taken in a
  `git worktree` under `/tmp` silently skips every test gated on
  `../qmk_firmware` (129 skips vs 44), so the comparison reads as your branch
  un-skipping 85 tests. **Run the runner, and baseline IN PLACE** — check the
  two commits' files back out in the real checkout. Both cost a full cycle in
  2026-09-23. Details in [`docs/testing.md`](testing.md).
- ⚠️ **A `skipUnless` guard that checks a SUBSET of what the code checks turns a
  missing dependency into an infinite HANG.** `_FONTGEN` imported numpy+freetype
  while `_build()` also needs uharfbuzz/fontTools/PIL, so on a partial set the
  guard said run, the dialog took its error path — a **modal** `QMessageBox`
  with nobody under xvfb to dismiss it — and the suite sat for 48 minutes with
  no output. Derive such a guard from the function the code itself calls. A
  missing dep normally skips or errors; this class hangs, and only
  `scripts/run_tests.py`'s watchdog (or `py-spy dump --pid`) names it.
- ⚠️ **A change to CONCURRENT FILE ACCESS is not done when the tests pass.** The
  per-key settings merge took four review rounds and produced two regressions
  *while fixing the previous one* — merging against `{}` on a read failure reset
  every untouched key, and degrading an unreadable file to defaults let the
  constructor's save destroy it. Its diff looked small. Before calling one done:
  mutation-sweep it (`mutation-test-suite`), and race it with REAL processes —
  six concurrent writers of six different keys lose 3–4 per run unlocked and none
  locked, which no single-process test would ever have shown.
- **RUN the real entry point once before believing a mocked suite.** A suite whose
  fixtures you wrote can only be as right as your idea of the real data; one
  `polyctl logs bundle` in a temp dir caught two format bugs every test passed over.
- ⚠️ **Appending test methods after a file's trailing `if __name__ == "__main__":`
  registers NOTHING** — the indented `def`s become part of the `if` body, parse fine and
  never run. **Check the test COUNT changed**, not just that the suite is green.
- ⚠️ **`patch.object(Class, "method")` does NOT reach a fixture that already BOUND that
  method**, which this repo's fixture idiom does constantly. Drive the real input, or
  override the attribute on the instance.
- ⚠️ **A `worker.run_sync()` barrier runs BEFORE a job the core already queued.**
  `run_sync` submits with `front=True` (`hid_worker.py`), so a test that calls
  `core.flash_firmware(...)` and then `run_sync("barrier", ...)` checks the result
  before the flash has run. Wait at the back of the queue instead:
  `core.worker.submit("barrier", lambda cancel: None).done.wait(60)`
  (`tests/core/core_mock_link_test.py`, #462).
- **A core test's keyboard is `spec_keyboard()` (`tests/core/spec_keyboard.py`), not
  a bare `MagicMock()`.** A bare MagicMock accepts any method name and any arguments,
  so a renamed `PolyKybd` method leaves the test green. The spec'd one is
  `create_autospec(PolyKybd, instance=True)` with `hid` set. Measured on #462:
  renaming `reset_overlays_and_usage` failed 4 tests with it and none with MagicMock.
- ⚠️ **A stale `.pyc` can survive a CORRECT fix** — invalidation is (mtime, size), so a
  length-neutral edit in the same mtime second is invisible. The tell is a traceback
  quoting source that no longer exists. Clear `__pycache__` after **restoring** too, not
  only after editing — a mutation sweep's confirmation run is exactly where this lands.
- ⚠️ **`polyhost/forwarder.py` is UNTESTABLE in the documented environment** (pywinctl at
  module load). Put forwarder logic worth testing in a Qt-free module; a test gated on
  both `DISPLAY` and pywinctl is permanently skipped, which reads as coverage.
- ⚠️ **The suite cannot execute the platform input paths** — Win32, Carbon and
  pynput keystrokes are mocked by necessity. All four field defects of
  2026-09-22 lived in that region while 2949 tests stayed green, so a green
  board says nothing about it: budget a hardware round.
- **`host-tests.yml` runs the unit suite on every PR that changes more than
  Markdown or `.claude/`**: the whole suite on Linux,
  and, unless the change is for another system only, on macOS and Windows without the packages listed under "Unit tests in CI"
  above. It runs without `tests/fuzz` and without the tests that read
  `../qmk_firmware`. `codeql.yml` analyses every PR.
