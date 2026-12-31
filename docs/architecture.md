# PolyKybdHost architecture

Extracted from `CLAUDE.md` 2026-09-14. The prose is unchanged; only heading levels
and relative links were adjusted to suit a standalone file.

## Architecture

**PolyKybdHost** is a PyQt5 system-tray application that bridges the PolyKybd HID keyboard device to the host OS. It tracks the active window and sends overlay/keymap/language commands to the device over HID.

### Entry & top-level classes
- `polyhost/__main__.py` → `polyhost/main_app.py` — CLI parsing, selects which class to start. **Daemon-by-default (H4b)**: when the `daemon_mode` setting is on (**default True** as of H4b-2) or `--daemon` is passed, a plain GUI launch runs the core in a separate `--headless` daemon and attaches this GUI to it as a `--connect` client — spawning the daemon (detached) if none is running, falling back to in-process if it can't come up. `--no-daemon` (or the setting) forces legacy in-process startup (use it for development, so code edits run in the same process as the GUI). Settings `load()` uses `setdefault`, so flipping the default is non-disruptive — existing configs keep their persisted value (use the settings dialog's "Daemon → Mode" toggle or `polyctl settings set daemon_mode true` to adopt it). The decision/spawn logic is Qt-free in `polyhost/server/daemon_launch.py` (`decide_startup_mode`/`spawn_headless_daemon`/`wait_until_live`); **host.py and the autostart `.bat`/`.vbs` chain are untouched** (autostart launches the GUI, which reads the setting and brings the daemon up). The GUI-spawned daemon runs with the internal `--no-autostart` so it never disturbs the GUI's autostart entry.
- `polyhost/core/poly_core.py` — `PolyCore`: the **Qt-free operational core** (headless-core plan H1). Owns the device stack (`PolyKybd`, `DeviceManager`, `HidWorker` + periodics), the reconnect probe + `apply_reconnect` decision/state, overlay send/cmd jobs, the window-tracking tick (`tick_window_tracking`), overlay mapping, `Sunlight`, MRU persistence and the sleep listener. Communicates results **only** through observer callbacks — `subscribe(cb)` / `emit(name, payload)` with JSON-serializable payloads (names/contracts in `polyhost/core/events.py`). Must stay importable without PyQt5 and without a display (pywinctl is lazy-imported; window tracking degrades to off). Guarded by `tests/core/import_guard_test.py`.
- `polyhost/core/decisions.py` — Qt-free `decide_probe_publish` / `decide_reconnect_apply` (re-exported from `gui/worker_bridge.py` for compatibility).
- `polyhost/host.py` — `PolyHost(QApplication)`: Normal-mode **Qt client**. Owns `PolyCore`, the tray icon, menus and dialogs; subscribes to core events and marshals them onto the Qt main thread via `WorkerBridge.job_done` (the event names match `_on_job_done`'s dispatch). Connection state (`connected`/`device_present`/`paused`/`last_applied_connected`/`kb_sw_version`/`mapping`) are **properties over the core** — the core is the single source of truth. The active-window QTimer stays on the main thread (pywinctl/macOS constraint) and just calls `core.tick_window_tracking()`.
- `polyhost/server/` — **control socket** (headless-core H2). `protocol.py`: stdlib `multiprocessing.connection` transport (UDS / Windows named pipe + authkey), UTF-8 JSON framing, JSON-RPC message shapes, the `hello` version gate, platformdirs endpoint+authkey (0600), and the canonical `M_*` method-name constants. `control_server.py`: `ControlServer` — accept loop + per-connection reader threads, a method registry dispatching to `PolyCore` (core `(ok,payload)` failures → JSON-RPC `ERR_DEVICE`), and core-event fan-out to subscribed clients. `instance.py`: the socket doubles as the single-instance lock. `PolyHost` embeds a `ControlServer` (M1); the CLI/headless server reuse it. `window_report_server.py`/`window_report_client.py` (H4d): a **separate, opt-in** `AF_INET` listener (`WindowReportServer`, port `WINDOW_REPORT_PORT=50163`) that serves **only** `window.report` — same `hello`+authkey gating, but a **separate authkey** (`window_report_authkey_path()`) and **no `PolyCore` reference** (only an injected `report_window` callback), so the network surface can never reach device control/flash/bootloader. `HeadlessHost` starts it only when `window_report_network_enabled` is set (default False); the forwarder pushes to it with `--report-rpc`. The legacy plaintext TCP relay (port 50162, `remote_window.receive_from_forwarder`) is **unauthenticated and binds all interfaces**, so it is now **off by default** — `RemoteHandler.listen_to_forwarder()` only binds it when the `dev_legacy_plaintext_relay` setting opts in (threaded `PolyCore.settings_get` → `OverlayHandler` → `RemoteHandler`); with remote entries mapped but the relay disabled it warns **once** pointing to the authenticated path (suppressed when `window_report_network_enabled` is already on, since reports then arrive over RPC — both transports funnel through the same `RemoteHandler.report_window` → `remote_changed`/`_match_remote`, so remote-entry matching is transport-agnostic). The `dev_` prefix hides the setting in the settings dialog unless developer mode is on (`settings_dialog.py` skips `dev_*` keys when `developer_mode` is False). The `window.report` control-socket path (authkey-gated) supersedes it.
- `polyhost/cli/polyctl.py` — **`polyctl`** console-script (stdlib-only, never imports Qt): `status`, `lang list|set`, `brightness`, `idle`, **`idle-style [pulse|jitter]`** (get/set the idle anti-burn-in style over HID cmd 28 — `M_IDLE_STYLE_GET/SET` → `PolyCore.get/set_idle_style` → `PolyKybd`, firmware v4+), `overlay …`, `keymap …`, `commands`, `fw version`, **`fw flash <bin> [--apply]`**, `pause|resume`, `mru save`, `settings get|set`, **`update check|install`**, **`window report`**, `watch`, `shutdown`. Long ops (`fw flash`, `update install`) subscribe to events and stream progress to a terminal event — `RpcClient` exposes `subscribe_events()`/`events()` (the latter ends on `EOFError`/`OSError`); `watch()` builds on them. Talks the `protocol.py` wire format to the control socket.
- `polyhost/mcp/` — **`polyctl mcp`** / `python -m polyhost.mcp`: the MCP server for AI assistants over stdio, stdlib JSON-RPC (`server.py`). `tools.py` holds the 12 tools, the frozen allow-list of control methods they reach (`TOOL_METHODS`, refused in `HostLink.call()` before sending) and the result fields; each call connects to the control socket like `polyctl` and names the connection with `client.identify`, after which `ControlServer` refuses it while the `mcp_enabled` setting (default off) is off and checks the allow-list again. Version 2a adds the user's overlay sets: `services/user_overlays.py` (store in `user_overlays/` in the config directory, PNG writer, `merged_mapping()` laid over the shipped mapping), `services/key_drawing.py` (shape list to a 72x40 mask), `services/overlay_preview.py`, the `user_overlay.*` control methods, `PolyCore._with_star_set()` in front of every overlay send, and the tray dialog `gui/user_overlays_dialog.py`. Keys are named `L:X.Y` / `R:X.Y` from the frozen `res/key_positions.yaml` (`services/key_names.py`). Plan and security model: `docs/mcp-server-plan.md`, HOST-9.
- `polyhost/headless.py` — **`--headless`** (M2, H3): `HeadlessHost` runs `PolyCore` + `ControlServer` + the core-owned window tick with **zero Qt import** in the process (`main_app` imports Qt/`PolyHost` lazily, only in the GUI branch — guarded by `tests/headless/headless_entry_test.py` and the import guard). The core auto-applies its own reconnect snapshots headless (`PolyCore(apply_reconnect_in_core=True)`). On a `polyctl update install`, the core only applies+emits; `HeadlessHost` re-execs (or hands off to the Windows relay) on `update_finished_ok`/`update_relay_needed`. Drive it with `polyctl`. Two headless gotchas fixed the hard way: the core-owned window-tick thread must **`pythoncom.CoInitialize()` on Windows** (pywinctl uses COM; a fresh thread without it fails every poll with "Invalid syntax"); and `poly_core` imports `polyhost.util.log_util` so `Logger.debug_detailed` (used by the device code) exists in the headless process too (the GUI got it via `host.py`). The daemon writes `daemon_log.txt`; `main_app` maps `--dev 2` → `DEBUG_DETAILED` for headless too (mirroring the GUI), so the daemon's `debug_detailed` lines — e.g. window-report receipts (`report_window` / `receive_from_forwarder`, level 8) — are only visible at `--dev 2`, not `--dev 1` (DEBUG=10). The tray GUI's log viewer adds a **"Daemon Log"** tab when `daemon_log.txt` exists (so daemon-mode reconnect/overlay/window activity is visible from the GUI side). ⚠️ **On macOS `run_headless` sets the accessory activation policy (`macos_ui.hide_dock_icon`) before it builds the host**, and it was the one entry point that did not — `host.py` and `forwarder.py` always have. A non-bundled Python process that calls the window-server APIs gets a Dock tile, and the daemon calls plenty of them: pywinctl's AppKit reads, the Quartz window list in `own_process`, and the Accessibility reads in `handler/active_window.py` and the shortcut harvest. The tile shows the interpreter's generic rocket icon, since the daemon has no bundle (the same root cause as the tray balloons that reach nobody). Reported from the field on 2026-10-16, right after the real-time accept timer made app switches reach the keyboard again: the switches had barely been accepted before, so the paths that register the process had barely run. Which call does the registering is not established and the fix does not depend on it. It is set **after** the endpoint claim, so a daemon that loses the race exits having created no `NSApplication` at all, and **before** `HeadlessHost`, so the policy is in place before any worker thread reaches AppKit (`tests/headless/headless_entry_test.py` pins both ends).
- `polyhost/client/remote_core.py` — **`RemoteCore`** (H4a): the GUI-as-socket-client adapter. `python -m polyhost --connect[=ENDPOINT]` runs the tray GUI as a pure client of a core in another process — `RemoteCore` mirrors the subset of the `PolyCore` API `host.py` consumes, over the control socket (two connections: one for request/response, one for the event subscription), and re-emits server events to the same `subscribe`/`emit` seam. Each request waits at most `RPC_TIMEOUT_S` (10 s; `RPC_LONG_TIMEOUT_S`, 20 s, for the update check and the cloud relay calls), then raises `RpcError(ERR_UNAVAILABLE)`. The daemon may still run a timed-out request, so nothing repeats it. State is cached from `status.get` + `status_changed`. `PolyHost(client_mode=, endpoint=)` builds it instead of a `PolyCore`, renders from `status_changed` (not `apply_reconnect`), does the **client-side** OS-language switch. ⚠️ **This note used to say it "guards every device-coupled menu (cmd menu / layout editor / keyboard-firmware release / MRU debug)" — that is STALE and was believed while designing a feature around it (2026-08-27).** Those were progressively moved onto RPC and now work in client mode: the cmd menu is built unconditionally and its flash/apply paths route through `_client_flash_firmware` / `_client_apply_staged`, the keyboard-firmware release check is an ordinary Updates row, the settings dialog + "Flash firmware .bin…" go over `fw.flash`, and the **layout editor runs on `core.keymap_*`** — its own comment says *"works in either mode (H4a-2)"*. The only things still `if not self.client_mode:` are the Developer tool that reads the in-process `device_mgr` directly (**Inspect MRU Cache**), plus the device-owning startup itself. (**Dump Mock Bitmaps** was the second one; the **Mock Keyboard** board view replaced it and reads `core.mock_keycaps` over RPC — see [`mock-device.md`](mock-device.md).) **The rule to carry forward: a new device-coupled GUI surface is expected to work in client mode over RPC** — client mode is the default under daemon-by-default, so anything gated off it is unreachable out of the box. Quitting the client closes its sockets only — the daemon keeps running.
- `polyhost/forwarder.py` — `PolyForwarder`: Forwarder mode; no device access, only TCP window reporting
  - How a computer becomes a forwarder: an option (`--host`, `--host-file`, `--detect-host`) or the setting `start_as_forwarder` (`services/start_mode.py`). The setting is only the default for a plain launch: `--host`, `--host-file`, `--detect-host`, `--headless` and `--connect` win, and `--no-forwarder` ignores it for one run. ⚠️ `--headless` must win, because the tray starts its background daemon with it. The tray's Maintenance → "Switch to Forwarder…" writes the setting, stops a daemon that owns a keyboard, and restarts; a forwarder started by the setting has "Switch to Keyboard Mode…" and offers to pair once after the switch (a one-shot marker file in the config folder). The autostart launchers are not changed.
  - Where it reports: `--host`, `--host-file` (priority), or `--detect-host` / the setting `forwarder_detect_host`, which read the NoMachine (4000) or Remote Desktop (3389) connection to this computer: `services/session_peer.py` (reads the connection table in Python, with no child process: `/proc/net/tcp` and `tcp6` on Linux, `GetExtendedTcpTable` through `ctypes` on Windows, `netstat -an -p tcp` on macOS only; IPv4 only; independent of the display language). A `ClientAddressWatcher` looks only while the computer is in use: `touch()` runs on each window change the forwarder reports (not on a heartbeat), a look happens at most every 5 s, every 60 s while an address is found, and not at all after 10 minutes without a window change. A failed send to a found address asks for a look at once (only while the computer is in use, so a relay that stays down does not keep the watcher awake), and a report that failed for lack of any host is sent again as soon as a host exists (the relay's backoff is cleared for it; a no-host failure is logged at INFO, not ERROR, while the detection is on and no client is connected, at the start or after the client left), and a look that fails keeps the last address (a warning after 3 in a row). ⚠️ A found address is used only over the authenticated connection (paired, or `--report-rpc`): a computer gets a TCP connection to port 3389 or 4000 before it authenticates, and the legacy plaintext relay would send it the window titles. The scripts in `autorun_forwarder/` do the same with a systemd timer and a file.

### Device communication (`polyhost/device/`)
- `poly_kybd.py` — `PolyKybd`: primary device interface; HID communication, command dispatch, state management. Uses 64-byte HID reports (protocol v0.7.0+). Long-running ops (`send_overlays`, `send_overlays_mru`, `execute_commands`, `press_and_release_key`) take an optional `threading.Event` cancel token.
- `hid_worker.py` — `HidWorker`: dedicated device thread + coalescing job queue (pure Python, no Qt). **All HID I/O runs here after `PolyHost.__init__`** — see "Threading model" below. Full contract in `docs/hid-worker-refactor.md`.
- `hid_helper.py` — device enumeration/access via `hid` (hidapi)
- `cmd_composer.py` / `command_ids.py` — command building and HID ID enums
- `bit_packing.py` — binary packing helpers for HID payloads
- `poly_kybd_mock.py` — drop-in mock device for running without hardware: the secondary beside a keyboard (`dev_mock_enabled`) or the only device (`dev_mock_primary`, at any `dev_mock_protocol`). Its overlay path and device commands are the real `PolyKybd` over…
- `mock_firmware.py` — …`MockFirmware`, the keyboard's side of the raw-HID channel in Python (per-protocol command set, the firmware's overlay decoders, the font-pack and firmware-update transports, a `FaultPlan`), under a real `HidHelper` (`MockHidHelper`). What it is for, what it copies from the firmware and the two protocol sweeps built on it: [`mock-device.md`](mock-device.md).

### Platform input abstraction (`polyhost/input/`)
Abstract base `unicode_input.py` with per-platform implementations.

⚠️ **`InputHelper.set_language` is a KEYSTROKE, not an API call** — it presses
the OS's "next input language" shortcut and re-reads the current language until
it matches, because neither Windows nor GNOME lets an unprivileged process
select a layout outright. Both inherit it; KDE and macOS override it entirely
(`qdbus … setLayout`, `TISSelectInputSource`) and never cycle. Two consequences:
a failed attempt is visible to the user as the language indicator flickering,
and anything added to that loop is paid for in keypresses.

⚠️ **Its two-character language fallback is NOT the compatibility map**, and
the two are easy to confuse: the fallback is what lands `de-AT` on an installed
`de-DE`, it has been there since the start, and it cannot cross languages.
Windows never consulted the compat map until 2026-09 — checked across every
commit, not assumed. So "layout switching works on Windows" is no evidence the
map is wired, and a report of one working says nothing about the other.

⚠️ **The forced-layout compatibility map is ONE FILE PER PLATFORM** —
`res/forced_country_match_{linux,macos,windows}.txt`, selected by `LangComp`'s
REQUIRED `platform` argument. Same question everywhere, different vocabulary:
Linux matches xkb layout codes (`ara`, `latam`, `gb`), macOS and Windows match
IETF tags (`ar-SA`, `en-GB`). The fallback runs only after the direct match
fails, and it is what makes ~60 of the 156 PolyKybd layouts work at all —
Tahitian, Filipino, Swahili, Quechua, Basque have no keyboard language on any
OS. Four rules around it:
- ⚠️ **Reading the wrong platform's file mostly WORKS**, which is the trap: a
  bare `pf=fr` is a valid language tag as well as an xkb code, so only `ara`,
  `latam` and the region-specific entries break. Hence no default argument, and
  hence `LangComp.platform` — the macOS and Windows maps hold identical values
  today, so nothing in the DATA distinguishes a mis-wired helper.
- ⚠️ **Order inside a line is load-bearing**: the country's own layout first,
  the folds after (`no=nb-NO,da-DK` puts Northern Sami on Norwegian, not the
  Danish fold).
- ⚠️ **The tag files carry keys Linux does not** — `es`, `gb`, `ch`, `us`.
  There a layout whose own country code is installed resolves without a fold;
  neither macOS nor Windows has a country concept to resolve through.
- ⚠️ **A fold added for Linux and not mirrored goes QUIET** — that language
  reports no compatible layout on a machine that has exactly the right one.
  `tests/input/input_helper_fold_test.py` asserts key-set parity across all
  three, and that no xkb code has been pasted into a tag file (or vice versa).

Per-platform implementations:
- `os_layouts.py` + `res/os_layouts.json` — the system's own layout for each built-in
  language on Windows, macOS and Linux. `scripts/gen_os_layouts.py` makes the file from
  the firmware's `lang/os_layouts.yaml`, the layouts the keycaps are drawn for. Never edit
  it by hand. `tests/input/os_layout_contract_test.py` compares the two, and checks that
  each helper selects that layout when several of one language are installed. When
  `set_language` fails, `gui/os_layout_offer.py` offers to turn that layout on
  (`turn_on_layout` of each helper). Only the user's click does it, no key and no MCP tool.
  The window takes the keyboard: Enter is "Use Unicode input", or "Not now" when that is not
  offered, and Esc is "Not now". Keys do nothing in the first 500 ms and after a letter. The
  second choice of that window lets the keyboard type the language itself
  (`core/language_typing.py`, keyboard protocol 52).
  It also opens when `set_language` selected a layout of another language that lacks letters
  of this one (`related_layout()`, Russian for Bashkir on macOS): install a layout, use
  Unicode input, or keep the related layout. `res/layout_letters.json` has the letters of
  each language and layout (`scripts/gen_layout_letters.py`). On a system without a layout
  for the language, the letters that the keycaps show with AltGr count too (é of oh-US on
  Windows). A related layout with all the
  letters (US English for Indonesian), or one the file does not know, is used without a
  question.
  Where the system has no layout (Windows: am-ET, sd-PK, ti-ER, ti-ET; macOS: ks-IN), the
  window offers to install one instead. `services/builtin_layout.py` makes it of the keycap legends, in the
  form of a user language. Its tag is `builtin-<tag>`, so it does not collide with a user
  language of the same tag, and the language switch takes it before a related system layout
  (`set_generated_language`). `INSTALLER` of a helper is the module that installs it.
  ⚠️ On Windows add only a layout, never a language: a language downloads its files. The
  added layout reports the language it was added to, so `foreign_klid` reads its KLID.
  A layout that is in the user's list already (`layout_active`) is never offered: then only
  the switch failed. The window waits while a modal window is open, which would block it.
- `win_helper.py` — Windows (pynput for the switch, Win32 for the read)
  - ⚠️ **The current-language READ is the fragile half of this loop, not the
    press — it has broken language switching TWICE.** `set_language` cycles
    with keystrokes and compares each read against its target to decide when
    to stop, so a read that is merely *wrong* makes every comparison fail:
    switching never works, and the symptom is identical both times.
    - 2026-06-19: PowerShell default-formatted the `InputLanguage` object as a
      TABLE and the parser matched the *header*, returning the literal
      `"Culture   Handle LayoutName"` as the current language.
      `win_helper_parse_test.py` exists for this.
    - 2026-09-22: `InputLanguage.CurrentInputLanguage` is per-THREAD, and it
      was read in a fresh PowerShell process — which reports the system
      default, not the foreground window's layout. It returned the same
      `ko-KR` on eight reads while eight Win+Space presses were landing, so a
      switch that visibly worked was reported as a failure.
    ⚠️ **A "could not switch" report is therefore about the read until proven
    otherwise.** The message now distinguishes the two: a current language
    that never moves across N presses names itself, rather than looking like
    a missing layout.
  - ⚠️ **The switch waits on the GUI thread, so a window of PolyHost with the focus cannot
    take Win+Space.** `activate_next_in_own_window` then selects the layout directly.
    Without that, en-US failed five times while the Settings window was open (2026-12-23).
    Handling only the waiting layout messages in the loop does not help (measured).
  - ⚠️ **`GetKeyboardLayout(0)` is the trap to avoid** — thread 0 means the
    CALLING thread, which is the useless question the PowerShell read was
    already asking. With no foreground window the read refuses and falls back
    to PowerShell rather than quietly asking it again.
  - ⚠️ **The keypress needs settle time before the re-read.** The PowerShell
    spawn's few hundred ms doubled as that wait; a Win32 read returns
    instantly and can beat the switch it is observing
    (`_SWITCH_SETTLE_S` in `input_helper.py`, which GNOME shares).
  - **`dev_win_native_set_language` avoids the whole loop** —
    `LoadKeyboardLayout` + `WM_INPUTLANGCHANGEREQUEST` switches directly, with
    no cycling and no read. Still gated as experimental; it is the obvious
    candidate for the Windows default if the cycling path keeps costing
    rounds.
- `macos_helper.py` — macOS (Text Input Source Services through `macos_input_source.py`)
  - ⚠️ **Selecting an input source and setting the SYSTEM LANGUAGE are different
    things, and this helper used to do the second one.** `set_language` ran
    `sudo languagesetup -langspec xx-YY` through osascript *"with administrator
    privileges"*: a password dialog per call, effective at the next login, and no
    effect at all on which layout types. It therefore never did what a language key
    on the keyboard asks for, and the per-launch dialog is what got the whole
    auto-switch disabled on macOS in 0.18.1 — so from then on a keyboard-side
    language press changed the tray menu and nothing else. `TISSelectInputSource`
    is the right call: no privileges, no dialog, immediate.
  - ⚠️ **`get_current_language` must answer in the SAME namespace `set_language`
    takes.** It used to return the HIToolbox *"KeyboardLayout Name"* (`German`),
    which can never equal the `de-DE` it is compared against, so the host believed
    the OS language differed on every probe and re-fired the switch — and, back
    when that meant osascript, the password dialog with it. ⚠️ **This binds every
    helper, not just this one**: Windows was bitten from the other end, parsing a
    PowerShell table HEADER as the current culture. The tell is a sync that never
    settles, not an error.
  - **`TISSelectInputSource` can only select a source the user has ENABLED** in
    System Settings. A miss is reported with the enabled list, because the fix is
    there and not in the app.
  - ⚠️ **Matching on the language alone leaves ~60 of the 156 layouts with no
    answer**, because macOS ships an input source for none of those languages —
    Tahitian, Filipino, Swahili, Quechua, Basque. `pick_input_source` therefore
    ends with the same compatible-layout fallback the KDE helper uses
    — but out of its OWN copy of that table.
    - ⚠️ **The compat map is ONE FILE PER PLATFORM**
      (`res/forced_country_match_<platform>.txt`, chosen by `LangComp`'s
      required `platform` argument). The question is identical on every
      platform; the answer is written in the vocabulary that platform matches
      on, and the two do not overlap. Linux names xkb layout codes (`ara`,
      `latam`, `gb`); macOS names the IETF language tags its input sources
      report (`ar-SA`, `es-MX`, `en-GB`), which go straight into
      `pick_input_source` with no translation step. Reading the other
      platform's file mostly *works*, which is the trap: a bare `pf=fr` is a
      valid language tag as well as an xkb code, so only `ara`, `latam` and
      the region-specific entries would break.
    - ⚠️ **The macOS file has keys the Linux one does not** — `es`, `gb`, `ch`,
      `us`. On Linux a layout whose own country code is installed resolves
      without any fold, so the file never needed them; macOS has no country
      concept to resolve through and has to state them. That is what gets
      Welsh onto British, Romansh onto Swiss German, Basque onto Spanish and
      Navajo onto U.S.
    - ⚠️ **Order inside a line is load-bearing**: the country's own layout
      first, the folds after. `no=nb-NO,da-DK` gets `se-NO` (Northern Sami)
      onto the Norwegian layout the user actually has rather than the Danish
      fold. The parity of the two files' key sets, and the vocabulary of the
      macOS values, are both asserted by `tests/input/macos_input_source_test.py`
      — a fold added for Linux and not mirrored goes quiet, it does not fail.
    - ⚠️ **It must stay BELOW the language match.** `zh-TW` is folded onto `us`
      for Linux (the xkb `tw` layout is not Latin), but macOS has a Zhuyin IME
      reporting `zh-Hant`; matching the language first picks the IME the user
      installed.
- `linux_gnome_helper.py` — GNOME/X11 (pynput + X11)
- `linux_kde_helper.py` — KDE Plasma (D-Bus)
- `win_keyboards.py` — layout handles and registry names, for `win_helper.py` and
  `win_install.py`.
- `win_install.py` — the same on Windows, only with the setting `dev_win_layout_install`.
  `services/win_layout.py` writes the layout DLL without a compiler.
  - ⚠️ Keep the setting off by default until the DLL is tested on a real Windows 11 x64
    computer: the Windows kernel reads it. CI installs one on a Windows runner and types with
    it. Not tested: memory integrity (HVCI), Smart App Control, the administrator prompt, a
    sign-out.
  - One elevated PowerShell command writes `System32`, `SysWOW64` and the registry key. It
    compares the SHA-256 of each file with the value in the command before it writes.
  - Each version has a new file name and a new layout number. Windows keeps the old
    contents for a number that it has loaded.
    An update deletes the old version, but on a computer with several user accounts it
    keeps it: another account can have it in its language list.
  - ⚠️ The elevated step ends `ctfmon.exe` of the session, which Windows starts again by
    itself; `install()` waits for it. `ctfmon.exe` reads the layout numbers once. Without a
    restart, the first new layout after a sign-in works, and a second, different one is on
    the list but Win+Space never selects it (Windows Server 2025 build 26100, 2026-12-25).
  - Windows on ARM is refused (`unsupported()`). PolyHost is an x64 program there: it cannot
    load our ARM64 file (error 193), and the installed layout is not in the list Windows gives
    it, so it cannot be selected (Windows 11 build 26200, 2026-12-25). Unicode input works.
  - Windows lists our layout under the language of its tag, which is what the taskbar shows
    (LAT for `la-VA`). `win_install._LIST` adds that language when it is not in the list
    (`pcm-NG` as `pcm-Latn-NG`; Windows refuses the short form) and records it in
    `HKCU\Software\PolyKybd\AddedLanguages`. A recorded language goes when no layout of ours
    is left in it. A tag that Windows refuses (`xx-YY`) goes under the first language.
  - So the language of the layout handle can be another one than the tag: `win_helper.py`
    asks `win_install.is_ours()` first.
- `win_layout_list.py` — reads the Windows layouts in the user's language list and takes some
  out, for Maintenance → Remove keyboard layouts… (`gui/installed_layouts_dialog.py`). That
  window also removes the layouts PolyHost installed, all of them with one permission of an
  administrator (`layout_installer.remove_all()`). On Linux and macOS it lists only those.
  - A language without a layout left goes from the list too. The display language keeps one.
  - A removed layout can stay loaded until the user signs out: the taskbar still offers it,
    but no list of Windows has it. After each removal and update
    `win_layout_list.unload_leftovers()` unloads such layouts, and the window lists the ones
    that are left. It touches only the numbers `win_install` gives (`0xC00` and up).
  - No MCP tool and no control-socket method removes a layout.
- `mac_install.py` — the same on macOS, without administrator rights: one bundle for each
  language in `~/Library/Keyboard Layouts`, written by `services/mac_layout.py`.
  `layout_installer.installer()` gives the module of the running system.
  - macOS asks the user to confirm a new layout. Until then the layout is installed but not
    enabled, and `install()` returns that step as text.
  - ⚠️ Text Input Source Services work on the main thread only (`IN_THREAD = False`).
  - `tests/input/mac_install_test.py` installs a layout on the runner of the macOS job and
    reads back what macOS makes of it.
- `xkb_install.py` — installs a user language as a keyboard layout in `~/.config/xkb`
  (Wayland, no root). `services/xkb_layout.py` writes the layout file and checks it with
  libxkbcommon. Each language is its own layout, `polykybd_<tag>`, so one can be removed
  without the others. The helpers' `set_user_language(tag)` selects it.
  - ⚠️ **A new layout can need one logout; a changed one does not** (measured on GNOME
    Shell 46 and KWin 5.27). GNOME reads the layout list once, when the shell starts. KWin
    finds a new layout only when `~/.config/xkb` existed when it started. `needs_login()`
    compares those times with the start of the desktop's process.
  - ⚠️ **Never send KDE's `reloadConfig` while `needs_login()` is true.** KWin then fails to
    load the whole keymap, and the user loses every other layout until the next login.
  - KDE holds all layouts in one keymap, so at most 4. The switch counts in KWin's own
    list (`getLayoutsList`), because the order in `kxkbrc` can differ until KWin reads it.
  - **One layout per language tag and computer.** Two keyboards with different legends for
    the same tag share it, and the last installation counts. `installed(tag)` returns the
    installed text, to compare with what `generate()` makes for the connected keyboard.
  - Only the user's click in the window may install. No MCP tool and no control-socket
    method calls it.

### Window/overlay handler (`polyhost/handler/`)
- `active_window.py` — `OverlayHandler`: active-window tracking, triggers keymap/language/overlay switches on the device based on which app is focused
- `remote_window.py` — TCP-based window title relay for remote machines
- `own_process.py` — tells PolyHost's own windows from other Python windows. Both run as the interpreter, so the tracker names them `python3`/`pythonw`/`Python`; `own_app_name()` reads the process command line (`/proc` on Linux, `NtQueryInformationProcess` on Windows, `KERN_PROCARGS2` on macOS) and renames a `-m polyhost` process to `polyhost`. The handler and the forwarder both call it, and `app_icons.program_overlay` draws the built-in PolyKybd mark for that name, ahead of the OS icon (which is Python's). ⚠️ The Windows and macOS readers are ctypes calls the suite cannot execute.
  - The command line is only ONE of three answers, because a tracker can name our window without a usable pid. The GNOME Wayland and KDE reporters have no pid and name a window by its WM class, so `own_app_name()` accepts the class `PolyHost` (set in `main_app`). The forwarder also passes Qt's own answer, `activeWindow() is not None`, which is exact and needs no pid; it counts only for a Python or empty name, so a focus change between the two reads cannot relabel another app. ⚠️ **Why the Qt check exists:** a GNOME forwarder reported its own Log Viewer as `python` with a pid that was neither its own nor a `-m polyhost` command line (field, 2026-09-23). The cause is still unknown. The forwarder now logs `Window '…' belongs to a Python process that is not PolyHost (pid …, this process …, interpreter …, runs …)` once per pid, so ask for that line when it recurs. It names the interpreter and the entry point only; another process's arguments can carry secrets and the log travels in support bundles.
- `kde_win_reporter.py` — KDE D-Bus integration for window events. It loads
  `active_win.js` into KWin, runs it and reads its line back from the
  journal. The script always prints `polykybd-window:<class>;<caption>;<pid>`
  or `polykybd-window:none`. ⚠️ A read without that line is a failed read (the
  print is not always in the journal yet) and keeps the last window; only
  `none` reports no window. Treating a failed read as no window cleared the
  keycaps for about a second at a time during OpenRA games. Each of the four
  commands of a query (`dbus-send` three times, `journalctl` once) is an
  argument list with the GNOME reporter's timeout; a command that times out or
  does not start is a failed read too.
- `tiling_wm_reporter.py` — the focused window on Sway, Hyprland and niri, read over
  each compositor's IPC socket: the i3 IPC `GET_TREE` on `$SWAYSOCK`,
  `j/activewindow` on Hyprland's `.socket.sock`, `"FocusedWindow"` on `$NIRI_SOCKET`.
  0.5 s timeout, no subprocess. `EventHub` keeps one event connection per compositor
  (Sway/i3 `window` and `workspace` events, Hyprland `.socket2.sock`, niri
  `EventStream`); its thread only sets a `focus` and a `reload` flag. While it is
  connected, `getActiveWindow()` returns the window read last until a focus event
  sets the flag; while it is not, it asks on every window tick as before. The
  bindings watcher below reads the same hub's `reload` flag. The app name is
  `/proc/<pid>/comm`, the value pywinctl reports on X11, so mapping entries match on
  every backend. `detect()` also names i3, which runs on X11 and stays on pywinctl.
  `active_window.py` and `forwarder.py` pick it after KDE and before the GNOME
  Wayland reporter.
- `services/wm_bindings.py` (not a window backend) — the key bindings of Sway, i3,
  Hyprland and niri as keycap images. It reads Sway/i3 `GET_CONFIG` (plus the files
  of its `include` lines), Hyprland `j/binds`, or niri's `config.kdl`; gives each
  known command an icon in the firmware's OS shortcut-hint style D (`ICONS`, bitmaps
  in `res/wm_hint_icons.json`, copied from the firmware's
  `dev/tools/hint_icons_stage.py` by `scripts/gen_wm_hint_icons.py`, which has
  `--check`); and draws them with the user overlay writer into `wm_overlays/` in the
  config directory. It reads at most `MAX_CONFIG_BYTES` (1 MiB) of config text, includes
  together. `ChangeWatcher` says when to read again: the `reload` flag of the shared
  `EventHub` (Sway/i3 `workspace` event "reload", Hyprland `configreloaded>>`); for
  niri the tick checks the `config.kdl` change time at most once a second. The core's tick reads when the flag
  is set, at start, after each reconnect, and every `FALLBACK_POLL_S` (60 s) while
  no event connection is up, and resends only when the images changed.
  `PolyCore._with_star_set()` puts these files LAST in every overlay send, so on the
  key and modifier combinations the window manager takes, its image replaces the
  focused app's. A keysym goes on the keycode of the same name on a US layout.
- `browser_url.py` / `browser_url_source.py` — the URL the matcher's `url` / `urls-contains` keys see: the focused browser's active tab, reported by `browser-extension/` to the loopback `server/browser_report_server.py` (macOS AppleScript as a fallback), **or** a context pseudo-URL from an app on the `CONTEXT_REPORTERS` allow-list — the Blender add-on (`blender-addon/`) reports `blender://<mode>/<editor>`, and the IDA plugin (`ida-plugin/`) `ida://<view>` (the focused widget type: disassembly, pseudocode, hex, other), over the same endpoint (`{app, url, focused, pid, input_age}`, same token, loopback, JSON-only and size-cap). The Bitwig Studio controller extension (`bitwig-extension/`, Java) reports the panel layout as `bitwig://<layout>` the same way; only `bitwig://edit` has a route of its own. The JetBrains plugin (`jetbrains-plugin/`, Kotlin, one plugin for every IntelliJ Platform IDE) reports `jetbrains://<window>[/running|/paused]` the same way: the focused tool window (`editor`, `project`, `terminal`, ...) from `ToolWindowManager` and the debug session state from `XDebuggerManager`; the `idea64,pycharm64,...` mapping entry routes it to the terminal, debugger, Project, Commit, Git, Run, Services, Find, Problems, Bookmarks, Structure and editor sets. The plugin is built with Gradle (`gradle shipPlugin`) and its zip is committed as `polyhost/res/jetbrains/polykybd-context-reporter.zip`, because a host release ships only the tag's source tree; `.github/workflows/jetbrains-plugin.yml` rebuilds it and fails when the committed zip differs from what the sources build. The editor-plugins installer unpacks that zip as `polykybd-context-reporter/` into the plugins folder of every IDE that has a configuration or plugins folder named `<product><year>.<release>` for build 242 or newer (`editor_plugins.jetbrains_ides()`; `%APPDATA%/JetBrains/<product><version>/plugins`, `~/Library/Application Support/JetBrains/<product><version>/plugins`, `~/.local/share/JetBrains/<product><version>`), with one stamp per IDE. Reports are stored **per source** (one per browser brand, one per running reporter instance, keyed by pid; with several Blenders open the one with the most recent input wins, and a browser's own fresh report, even a cleared tab, keeps an anonymous older-extension report from answering for it), because the add-on cannot see OS focus and its 3 s keep-alive would otherwise overwrite the browser's report. A report counts only while it is fresh (`DEFAULT_MAX_AGE_S` 8 s) and its own app is the focused one, so a background Blender never steers the foreground app's overlay. Blender's mapping entry sets `layer: false` so a context replaces its fallback (`polyhost/res/overlay-mapping.md`). The FreeCAD add-on (`freecad-addon/`) reports the active workbench as `freecad://<workbench>` the same way (its entry also sets `layer: false`), and the editor-plugins installer copies it to FreeCAD's user `Mod` folder. The QGIS plugin (`qgis-plugin/`) reports `qgis://map/<tool>[/cad][/edit]` and `qgis://layout` the same way, and the `qgis` entry routes its digitizing, vertex and print layout sets with `layer: false`. The Obsidian plugin (`obsidian-plugin/`) is one too: it reports `obsidian://<view>[/vim-<mode>]` (editor, Reading view, Canvas, Graph view, and the Vim mode), sent with Obsidian's `requestUrl()` because `/report` grants no CORS. The VS Code extension (`vscode-extension/`, also for Cursor, Windsurf, VSCodium, VS Code Insiders and Code - OSS, which report as `vscode`) reports `<app>://edit`, `<app>://debug/running` or `<app>://debug/stopped` (apps `vscode`, `cursor`, `windsurf`) from the debug API and a Debug Adapter Protocol tracker, with `/diff` added while a text diff editor is the active tab (`vscode://debug/stopped/diff`); the three entries put that mode's debug set (`overlay_sources/vscode/debug_*.yaml`) on top of the app's set, and the diff set (`diff.yaml`) last for a `/diff` URL. In a Remote SSH, WSL or container window a second small extension (`vscode-extension/remote/`, `extensionKind: workspace`) runs the tracker in the remote extension host and passes the state to the UI part with a command; only the UI part sends the report. The Houdini package (`houdini-package/`, installed into `<prefs>/packages` by `services/editor_plugins.py`) reports the pane under the pointer as `houdini://<pane>[/<network type>]` the same way; macOS names Houdini with a version (`Houdini FX 22.0.368`), so `context_reporter_for()` drops a trailing version as `mapping_key()` does. The Ableton Live 12 remote script (`ableton-remote-script/`) reports `ableton://<session|arrangement>[/device|/clip[/midi|/audio][/full]]` the same way (the Live API does not say which view has the keyboard focus, so only an expanded Clip View, `/full`, gets the note or sample editor set), from Live's ~100 ms `update_display()` tick through a non-blocking socket (Live's main thread is its UI thread); the editor-plugins installer copies it to `<User Library>/Remote Scripts/PolyKybd/`. **Terminal-hosted editors**: vim and emacs (`HOSTED_REPORTERS`) report their mode (`vim://insert`, `emacs://org-mode`) from inside a terminal. While an app on `TERMINAL_APPS` is focused, the fresh, focused report with the newest input among them answers for it, as a tab's URL answers for a browser. The editor learns focus from the terminal's focus events and sends `focused: false` on focus-out and on exit, so another terminal window running a shell gets no URL. An editor that dies without that report (`kill -9`, a crash) leaves a report that expires after 8 s with no window or title change, so `OverlayHandler._recheck_context_url()` asks the provider again on every tick while a mode reporter's app (Blender, GUI Vim and Emacs, a terminal) is focused with a URL, and re-matches when the answer differs. Browsers are left out: their lookup can be an AppleScript call. GUI Vim (`gvim`, `macvim`, `neovide`) and Emacs are ordinary context reporters. The Vim and Neovim plugin is `vim-plugin/`; the mapping routes its `vim://<mode>` through the `&editor_urls` map on every terminal entry (Windows Terminal, WezTerm and kitty have an overlay set of their own, and WezTerm's and kitty's `os: macos` branches repeat the routes), and the terminals without an overlay set have an entry with no overlay of its own, which matches only through its sub-maps (`polyhost/res/overlay-mapping.md`). Only local terminals are listed: an editor in an SSH session cannot reach the loopback receiver. None of the terminal app names was checked on an install. GNU nano has no plugin and sets no title, so it is routed by the terminal's window title instead (`titles-contains: &editor_titles` with a `title` regex that requires nano at the command position); the shared terminal entry, which has no overlay of its own, routes it the same way and still matches nothing for any other title. The title formats are in `polyhost/res/overlay_sources/nano/SOURCES.md`. lazygit sets no title either and is routed the same way (`polyhost/res/overlay_sources/lazygit/SOURCES.md`). tmux is routed the same way: its `set-titles` option is off by default, so the terminal keeps the title the shell wrote when tmux started (`tmux new -s work`) for the whole session, and the tmux set (its prefix table) loads (`polyhost/res/overlay_sources/tmux/SOURCES.md`). Zellij writes the title itself (`Zellij (<session>) - ...` up to 0.42, `<session> | ...` since 0.43.1), so it has a `Zellij` route in `&editor_titles` and a `titles-match: &multiplexer_titles` route that matches a session name Zellij generated; both are chosen over a program in its pane (`polyhost/res/overlay_sources/zellij/SOURCES.md`). The terminal file managers yazi, ranger and lf are routed the same way; yazi writes `Yazi: <directory>` itself, ranger writes `ranger:<path>` only with `set update_title true` (one word, so a regex in the terminals' shared `titles-match` map, `&multiplexer_titles`, routes it, macOS and Linux only), and lf writes no title (`polyhost/res/overlay_sources/tui_file_managers/SOURCES.md`). Eight more terminal programs (htop, btop, Midnight Commander, micro, Helix, less and man, k9s, GDB) and Vim/Neovim with `set title` are routed the same way (`polyhost/res/overlay_sources/tui/SOURCES.md`). The GDB script `gdb-plugin/polykybd.py` writes `gdb ⏸ <program>` (prompt) or `gdb ▶ <program>` (running) into the title from `gdb.events.before_prompt` and `gdb.events.cont`; the editor-plugins installer copies it and adds a marked `python … end` block that sources it to the GDB init file, the way it does for Emacs (`INIT_EDITORS`). Terminal AI coding CLIs (Claude Code, Codex, OpenCode, Gemini CLI, Qwen Code, Copilot CLI, Kimi Code CLI, Grok Build, Mistral Vibe, Aider) are routed the same way, but most of them replace the shell's title with their own, so each route matches the CLI's own title format too (`polyhost/res/overlay_sources/aicli/SOURCES.md`). Codex's default title does not name it, so the shell integration has a Codex option (the Terminals page's checkbox, `polyctl shell-integration install --codex`): the installed line sets a flag and the script wraps `codex` with `-c tui.terminal_title=[...]`. fish takes only that wrapper (`conf.d/polykybd.fish`). After a command, the bash and zsh scripts write a neutral `user@host: ~/dir` title at the next prompt, so a program's title (and overlay) does not stay at an empty prompt. Nushell (`~/dir> nano`) and xonsh (`nano | user@host: ~ | xonsh`) show the command without setup; the routes accept `> ` and Nushell's `^` for that. The bash, zsh and PowerShell scripts that put the running command into the title are `polyhost/res/shell/polykybd-title.*`, installed into the user's startup files by `services/shell_title.py` (tray and forwarder: Integrations… → Terminals, `gui/integrations_dialog.py`; `polyctl shell-integration install|remove|status`, which never connects to the host). Its Editors page copies `vim-plugin/`, `emacs-package/`, `gdb-plugin/`, `freecad-addon/` and the JetBrains plugin zip to where the programs load them (`services/editor_plugins.py`, `polyctl editor-plugins install|remove|status`): each copy has a stamp of SHA-256 sums, and `editor_plugins.start_refresh_thread()` (tray, forwarder, daemon) copies the shipped files again at every start when they changed and the copy matches its stamp. The programs added later work three ways (folders in `services/editor_targets.py`): Blender, Maya and QGIS get one copy per version or profile found, as the JetBrains IDEs do, and Bitwig Studio the `.bwextension` in its Extensions folder; VS Code, Cursor, Windsurf and VSCodium get the `.vsix` committed in `polyhost/res/vscode/` through `code --install-extension` (their own command line program, started at refresh only where this app installed it); Godot, Unity and Obsidian are per project, so Install asks for the project or vault folder and the chosen folders are remembered in `editor_plugins.json` in the config folder, not in `settings.yaml`. JupyterLab is a `pip` package for the Python that runs JupyterLab, which the host cannot know, so its row shows the command with a Copy button. The built VS Code and Obsidian files are checked against their sources by `.github/workflows/built-plugins.yml`.
  - **Maya**: the plug-in `maya-plugin/` is a context reporter like the Blender add-on. It reports `maya://<panel>/<selection mode>` (`getPanel(underPointer=True)`, else `withFocus=True`, and `selectMode`, polled every 0.25 s on Maya's main thread), and the `maya,maya.bin` entry routes the Graph Editor, Time Editor, UV Editor, Node Editor and Hypershade to their own sets with `layer: false` (`polyhost/res/overlay_sources/maya/SOURCES.md`). Not tested in Maya.
  - **JupyterLab** (`jupyterlab-extension/`): a labextension reports `jupyter://notebook/command|edit`, `jupyter://editor|console|terminal|other` to its own Jupyter server, whose server extension forwards it to the loopback receiver (a page cannot post there: `/report` grants no CORS), so only a Jupyter server on the same computer works. JupyterLab Desktop is a context reporter; in a browser, `PAGE_REPORTERS` lets a fresh report of a page that has focus (`document.hasFocus()`) answer for the focused browser before its tab URL.
  - **Unity Editor**: the Editor package `unity-package/` (C#, UPM, installed per project from a git URL) reports `unity://<edit|play>/<window>` from `EditorWindow.focusedWindow` and `EditorApplication.isPlaying`, with the Blender add-on's payload, keep-alive and withdrawal; the `unity` entry routes the Game view in Play mode, the Scene view, the Animation window, the Timeline window, the Search window and the curve editor to their own sets (`polyhost/res/overlay_sources/unity/SOURCES.md`). Not run in Unity yet (`unity-package/README.md`).
  - **Binary Ninja** is a context reporter too: `binaryninja-plugin/` (a UI plugin, copied into the user plugins folder by `services/editor_plugins.py`) reports `binaryninja://<view>[/<il>]` for the focused pane from `UIContextNotification` and a 0.5 s timer, or `binaryninja://console` / `binaryninja://xrefs` while `QApplication.focusWidget()` is inside the scripting console's command line or a cross-references pane; the `binaryninja` entry routes `linear`, `hex`, `console` and `xrefs` to their own sets with `layer: false` (`polyhost/res/overlay_sources/binaryninja/SOURCES.md`).
  - **DaVinci Resolve**: the script `resolve-plugin/` is a context reporter too: it polls `resolve.GetCurrentPage()` every 0.5 s (the API has no page-change event) and reports `resolve://<page>` (`media`, `cut`, `edit`, `fusion`, `color`, `fairlight`, `deliver`); the free edition runs it only from Workspace > Scripts, and the editor-plugins installer copies it to `Fusion/Scripts/Utility/PolyKybd/`.
  - **Godot**: the editor plugin `godot-plugin/` (an EditorPlugin installed per project) is a context reporter too. It reports the editor's main screen as `godot://<screen>` (`2d`, `3d`, `script`, `game`, `assetlib`, `other`) from `EditorPlugin.main_screen_changed`; the `godot` entry draws that screen's set over the shared set with `layer: false`. It sends `focused: false` when Godot loses OS focus, because a project run from the editor is the same executable. `common.mapping_key` drops a version with a release tag and a build (`godot_v4.7.2-stable_linux.x86_64`), and `context_reporter_for` uses the same lookup.
- ⚠️ **macOS: THREE things the window backend does not tell you** — all found in the
  field (2026-09-21/22), each producing a confidently *wrong* keycap rather than a
  missing one, and none of them visible from the code.
  - ⚠️ **`NSWorkspace.frontmostApplication` is STALE off the main thread — ask
    System Events instead.** It is a KVO property published through the main run
    loop and the headless daemon has no NSApplication run loop, so it freezes on
    whatever was frontmost when the property was last published. **Measured twice**:
    earlier in this project a run of consecutive shortcut harvests all read
    `Safari`, and when the property was trusted again it froze on `QuickTime
    Player` — so Activity Monitor drew QuickTime's icon, and logged nothing wrong
    while doing it. `frontmost_app()` (`handler/active_window.py`) runs `osascript`
    against `System Events` (`first application process whose frontmost is true`)
    The SCRIPT emits **procID first, then procName** — a process name may
    contain anything including whitespace, while a pid is digits and ends at the
    first newline — and `frontmost_app()` parses that into its `(name, pid)`
    return. ⚠️ Those two orders are deliberately opposite; do not "align" them,
    and do not read the script's order as the function's. ⚠️ The first
    measurement was never written down, which is the whole reason it happened
    twice — the property reads correctly often enough that one good log line
    looks like evidence.
  - ⚠️ **"The title is EMPTY" and "there is NO title" need opposite answers.**
    `find_matching_entry` skips a declared `title:` regex when the title is
    falsy, on purpose: macOS without screen-recording permission and some
    Wayland setups report no titles at all, and gating on one would lose every
    entry there (`handler/win_shell.py`). With no WINDOW the same leniency is a
    false positive — the `kicad` entry declares a `title` gate (six window names
    in every KiCad language, written by `overlay_sources/kicad/gen_titles.py`)
    to tell those windows from the rest of KiCad — so the windowless path passes
    `title_known=False`, which makes a declared constraint FAIL rather than be
    skipped. The flag propagates through all five recursive calls, so an `os:`
    branch is judged by its own constraints. The word sub-maps
    (`titles-startswith` and friends) need no flag: they already match nothing
    without a title and fall through to the parent's own overlay, which is
    correct for a refinement rather than a constraint. ⚠️ **The windowless
    branch used to skip the template path wholesale**, on the premise that no
    window means no match — true only of title-matching entries. VS Code's own
    `os: macos:` branch carries three templates and deliberately no `title:`,
    because a macOS window title does not name the app, and it was never once
    evaluated: the keycaps stayed blank while the log read *"no template covers
    it"* (field, 2026-10-16). Verified against the shipped mapping rather than a
    fixture, in `tests/handler/matcher_test.py` →
    `TheShippedMappingResolvesWindowlessAppsTest`: `code`, `google chrome`,
    `claude`, `zed` and `cursor` all resolve their macOS templates with no
    window, and `kicad` correctly does not.
  - **An entry with no `overlay` is a router.** It matches only through its
    title, URL or `os:` sub-maps, and returns nothing when none of them match.
    The DOSBox entry uses this: it has no overlay of its own, and its
    `titles-contains: DUNE2` sub-map selects the Dune II overlay, so other DOS
    games in DOSBox get no overlay
    (`tests/handler/matcher_test.py` →
    `test_an_entry_without_an_overlay_routes_by_its_title_sub_map`).
  - ⚠️ **NO WINDOW IS NOT NO APPLICATION.** `pywinctl.getActiveWindow()` returns
    `None` intermittently on macOS, and **the failing SET changes between runs** —
    Photos/Notes/Freeform failed while Chess/Maps/Terminal/Finder answered in the
    same run; Chess had failed and Photos had worked earlier the same day;
    QuickTime had no window at 00:02 and a real one (`Title: "Open"`) at 00:12.
    That is what makes it a flaky call rather than a per-app property, and it
    decides the fix SHAPE: fall back to the app NAME and draw, never special-case
    apps. The path needs only the name and the pid, which the OS knows even when
    the window backend does not. It still returns `DISABLE` and clears
    `current_entry` first, because the overlays on the board belong to the app the
    user has left; what replaces them is then decided by the template match
    described above, which a TITLE-CONSTRAINED entry fails without a window and a
    title-independent one passes. ⚠️ This sentence used to end at *"a template
    entry cannot be evaluated"*, which was the premise the bullet above
    overturned, left standing two bullets later in the same file (CodeRabbit,
    #397). Nothing in CI reads Markdown.
  - ⚠️ **The macOS query costs two `osascript` processes per tick, and the accept
    timer used to count the NOMINAL cycle.** PyWinCtl 0.4.1 spends one `osascript`
    in `getActiveWindow()` and another in `MacOSWindow.__init__`
    (`getProcName`), and a changed tick added five more
    (`getHandle()`, `title`, `getPID()` and two that `log_win` spent re-reading
    the window it was logging). Measured in the field bundle of 2026-10-16:
    **tick 2.30 s median, of which 1.60 s is the query**, against a 250 ms cycle.
    Accepting a switch takes six ticks (reset to 0, then five 250 ms steps past
    `NEW_WINDOW_ACCEPT_TIME_MSEC`, 1000 then, 500 since 2026-10-22), so the 1 s debounce became **15.3 s of
    uninterrupted focus** — and every app the user left sooner never reached the
    keyboard, with nothing logged. That bundle has 132 slow-tick warnings across
    42 minutes with no app-identity line between them, and the board kept the
    icons of an app left 1 h 51 min earlier. Three fixes:
    `OverlayHandler._tick_elapsed_msec` counts real time floored at the nominal
    cycle (the floor is what keeps the tests, which tick with no delay, able to
    accept anything); `log_win` takes the title and handle it is given instead of
    re-reading them; and `_macos_can_skip_tick` skips the query altogether while
    the same application is still in front, from `focused_app_pid()` — one
    in-process `AXFocusedApplication` read, under the Accessibility grant the
    shortcut harvest already needs, and `None` without it (the tick then behaves
    as it did before the detector existed). ⚠️ **The Quartz window list was
    tried first and rejected**: `CGWindowListCopyWindowInfo`'s topmost layer-0
    window is cheaper still, but it answers about a WINDOW, so activating an app
    whose windows are all minimized would never move it and the switch would be
    skipped *indefinitely* — the symptom being fixed. ⚠️ **Not
    `NSWorkspace.frontmostApplication` either**, for the reason in the bullet
    above it. A pid does not move when a window retitles, so the skip is refused
    for an app whose mapping entry matches on a title or a URL
    (`Flags.HAS_TITLE`/`HAS_TITLES_*`/`HAS_URL`/`HAS_URLS_CONTAINS`, and
    `HAS_OS` conservatively — 14 of the 69 shipped entries), and refused until
    the full path has RESOLVED that pid — a changed pid clears the marker and
    the window branch sets it only once its accept timer matures, so the
    debounce ticks keep querying and a switch waiting to be accepted cannot be
    skipped into limbo. ⚠️ It must NOT cross-check against `focused_pid()`:
    `window_pid` is `MacOSWindow.getPID()`, one more `osascript` through a
    shell, which would have spent most of the saving. What it gives up: a
    retitle on a title-INDEPENDENT app is seen on the next tick that is not
    skipped, which can delay the shortcut harvest's re-harvest-on-retitle
    (Kate's menus). A change of APPLICATION is never delayed.
    ⚠️ `polyhost/forwarder.py`
    holds the **second copy** of that timer, on the other machine, and had the
    same inflation — there it also stretched `HEARTBEAT_MSEC` (15 s) to 150 s.
  - ⚠️ **A LOST window waits for the same accept timer as a new one** (#531,
    1.17.86). Before, the windowless branch of `_decide_active_window` acted on
    the first tick with no window. On KDE Wayland the backend reports no window
    for ONE tick (~270 ms) and then the same window again, about every 10 s in
    bursts, with nobody at the desk. Each blip sent a DISABLE, and the window
    coming back re-sent the whole overlay set. Every overlay send in
    `poly_core.py` ends in `set_idle(False)`, so each blip also took the
    keyboard out of Eden: 21 stops in 30 minutes (field bundle 2026-11-04).
    ⚠️ **A blip the timer absorbs logs nothing.** After a TRACKED window is
    lost, `No active window` appears only once the loss has lasted past
    `NEW_WINDOW_ACCEPT_TIME_MSEC`. (With no window tracked before, a change of
    windowless app is logged at once.) A bundle can therefore show that the
    fix holds (Eden runs to `Turning off`), but it cannot count the blips it
    swallowed. **The forwarder's copy of the timer does the same**
    (`active_window_reporter`, since #534): before that, it sent an empty
    report on the first tick with no window, so the keyboard machine saw a
    forwarded blip as two remote changes and re-sent the overlays.
  - ⚠️ **An untitled window identifies NOTHING.** `MacOSWindow.getHandle()` derives
    the handle **from the title** and returns `("", "")` when it is empty, so two
    untitled apps are byte-identical to a handle-plus-title change test — the switch
    was never noticed and never logged. Hence `_handle_identifies()`, and the
    app-name fallback applying only when the handle identifies nothing.
- ⚠️ **macOS: System Events cannot see PolyHost's OWN windows** (2026-09-23,
  #259). The bullet above sends the frontmost question to System Events, and for
  every other app that is right. For a bare `python -m polyhost` it fails twice:
  - **An accessory app (no Dock icon) is never frontmost at all**, so no source
    can report it. `gui/dialog_util.py` switches to the regular activation policy
    while a real PolyHost window is open, and back once the last one hides. The
    Dock icon and menu bar that appear then are the fix, not a bug.
  - **Even as a regular app, System Events answered `Terminal`** (the shell that
    launched it) or failed with `Can't get {loginwindow, 156} whose frontmost =
    true`. In the same second `lsappinfo front` and the Quartz window list
    (`CGWindowListCopyWindowInfo`, first window at layer 0) both named `Python`
    with our pid. `own_process.own_front_app()` asks those two and skips pywinctl
    for that tick.

  **When macOS names the wrong front app, put the three sources side by side**
  (pywinctl, `lsappinfo info -only pid $(lsappinfo front)`, Quartz) before
  changing code. Two hardware rounds went to guesses; the side-by-side printout
  settled it in one.

### GUI (`polyhost/gui/`)
PyQt5 widgets: main window (`host.py`), settings dialog, command menu, log viewer, layout editor (`layout_dialog/`), tutorials dialog and step panel (`tutorials_dialog.py`), tray icon state manager.

### Shared components (extracted duplication — reuse these, don't re-type them)

Five pieces of plumbing existed as two-or-more hand-written copies and are now
single implementations. Each was extracted because a copy had **already drifted**
or was one edit away from it, so reaching for the shared piece is the point:

- **`polyhost/server/mpc_listener.py` — `MpcListenerServer`.** The accept loop,
  per-connection reader thread, opening `hello` frame, JSON-RPC error mapping and
  the non-deadlocking `stop()` shared by `ControlServer` and `WindowReportServer`.
  Subclasses implement `dispatch(conn, req_id, method, params)` and may override
  `on_connection_added/_dropped`, `send` (the control server serializes writes per
  connection), `after_dispatch`, `secure_listener` and `wake_address`.
  ⚠️ **The surfaces stay separate — that separation is the security boundary.**
  The base carries no registry and no `PolyCore` reference; the network endpoint
  still serves only `window.report` (and `agents.report` behind the agent keys'
  opt-ins, HOST-6). This is the direct fix for the class of bug
  CLAUDE.md already documents ("grep the other two servers before designing
  anything"): the bounded-raw-connect `accept()` wake lived in one server and not
  the other, and its absence hung the suite intermittently for ~3 sessions.
  ⚠️ `wake_address()` exists because a wildcard `0.0.0.0` bind is **not
  connectable** — the window-report server overrides it to dial loopback, or
  `stop()` could never wake `accept()`.
- **`polyhost/gui/update_ui.py` — `UpdateProgressController`.** The self-update
  progress dialog handling shared by `PolyHost` and `PolyForwarder`
  (`on_progress` / `close` / `stage_relay`). It drives a **duck-typed** dialog, so
  each app keeps its own styling (the tray snaps to the tray corner) and the module
  stays Qt-free and unit-testable. `stage_relay` is the one correct relay spawn:
  `spawn_detached([relaunch_executable(), path])`. The forwarder's copy had drifted
  to a bare `Popen([sys.executable, …])` — both halves of that are the documented
  failure modes (an un-normalised interpreter leaves the restarted app owning a
  console; a bare `Popen` skips `CREATE_BREAKAWAY_FROM_JOB` and the DEVNULL stdio).
  `PolyHost._update_progress` is a **property** over the controller's dialog so the
  controller is the single owner and the two can't disagree about whether a dialog
  is up.
- **`polyhost/gui/theme.py` — `apply_theme(app, setting)` / `dark_palette()` /
  `light_palette()`.** The Fusion theme both `QApplication`s wear; they had a
  byte-identical 22-line `set_style`. It is an explicit palette (not a stylesheet)
  because the palette is what propagates into the stock
  `QMessageBox`/`QProgressDialog`/file pickers neither app styles by hand — and
  that is also why light is a second explicit palette rather than
  `standardPalette()`. `apply_dark_palette` survives for the dialogs' `main()` dev
  launchers; **an app calling it would ignore the desktop**, which is the bug the
  OS-theme note below replaced.
- **`polyhost/util/observable.py` — `Observable`.** The `subscribe`/`emit` seam
  `PolyCore` and `RemoteCore` both expose (and both duplicated). Two properties are
  load-bearing and easy to drop when re-typing: `emit` **snapshots under the lock
  and fires outside it** (an observer that subscribes another must not deadlock the
  core), and a **raising observer is caught, logged and left subscribed** — the
  emitting side is a worker thread, so an escaping exception doesn't fail an event,
  it kills the thread that owns the device.
- **`PolyCore._flash_resource` + `poly_core.flash_progress_relay`.** Every resource
  that rides the font-pack transport (`.plyf` bundle, doom `.whx`, doom `.plyx`)
  goes through `_flash_resource`; they differ only in the "cannot read" noun, the
  validator, how the engine is invoked and the event `kind`. `flash_progress_relay`
  builds the `(progress_cb, cancel_flag)` pair — ⚠️ `cancel_flag` is a **one-element
  list** because the engines poll it by reference between chunks, and the only thing
  that raises it is a progress callback observing the worker's cancel Event. Getting
  that wiring wrong fails **silently**: the flash just becomes uncancellable.
  ⚠️ The engines return **`(ok, msg, commit_status)`** and `_flash_resource` discards
  the status deliberately — only the multi-bundle pass (`_fontpack_flash_bundles_job`)
  acts on it, to tell a lost COMMIT acknowledgement apart from a real refusal and queue
  a retry; a single explicit flash has nothing to retry into. That arity is **mocked in
  every test**, so a change to it would leave the suite green while a real flash raises
  `ValueError` inside the worker job — `TestFlasherReturnArity` asserts it against the
  real functions for exactly that reason (it had to be corrected once already, when the
  engines grew the third element).

**Deliberately NOT extracted** (recorded so it isn't re-litigated): the
`FW_UP_BEGIN` / `FONTPACK_BEGIN` erase-poll loops in `hid_fw_up.py` and
`hid_fontpack.py` are structurally similar (~50 lines each, plus an identical
`_erasing` closure) but genuinely diverge — the font-pack side supports cancel and
returns a 3-tuple, the firmware side owns the `?`/`S` confirm-poll. That is the
most safety-critical path in the repo and cannot be verified without hardware, so
the duplication is the cheaper risk. Same for the two dialogs' `main()` dev
launchers.

### Configuration (`polyhost/settings.py`)
YAML config persisted to XDG config dir via `platformdirs`. Covers unicode composition mode, brightness/daylight settings (solar calculations via `pvlib`/`geocoder`), HID rate limits, and debug flags.

### Services (`polyhost/services/`)
- `unicode_cache.py` — pre-computed unicode character mappings
- `tutorials/` — host-driven tutorials ([`tutorials-plan.md`](tutorials-plan.md)).
  `loader.py` reads the YAML scripts (`res/tutorials/` and `<config dir>/tutorials/`);
  `runner.py` is one run, on the worker: it rings keys (cmd 47) and ends `seconds`
  steps from `PolyCore._tutorial_periodic`. The core emits `tutorial` with the run's
  state; `gui/tutorials_dialog.py` has the dialog and the step panel; `polyctl
  tutorial` drives it from a terminal.
- `sunlight_helper.py` — adaptive brightness via solar irradiance
- `add_to_startup.py` — OS autostart registration (see Key notes below)
- `keycap_face.py` — the per-application keycap face: an overlay-mapping entry's
  `glyph_script` / `glyph_script_position`. `PolyCore._track_keycap_face` queues it on
  the worker when the matched entry changes; the user's own face is restored when no
  entry asks for one, at shutdown, and on connect from `keycap_face_restore.json`
  (`polyhost/res/overlay-mapping.md` → *Keycap face per application*).
- `game_assets/` — overlay art read from games installed on this machine.
  An overlay-mapping entry opts in with `game_assets: <spec>` (a path under
  `res/overlay_sources`); the spec's `game_assets:` block names a reader and the
  recipe for each icon, keyed by variant (the faction) where they differ.
  The spec must be `<app>/<name>.yaml`, one level down: user installs have only
  those files of `res/overlay_sources` (`updater.is_build_only()`).
  - Shared, at the top of the package: `__init__.py` (below), `build.py`,
    `dither.py` and `picture.py`; `readers.py` (light, imported at start) holds
    the `Reader` and `Setting` declarations and the registry of readers.
    `picture.py` is the icon picker's renderer in Python (`tools/ICON_PICKER.md`):
    a reader whose recipes come from the picker draws with it, so the keyboard
    shows what the page showed. ⚠️ It mirrors the page's JavaScript step for step;
    change both together and regenerate the pins of
    `tests/services/game_assets_picture_test.py` from the page.
  - One subfolder per game reader (`westwood_td/` for Command & Conquer,
    `westwood_ra/` for Red Alert, which reuses the Tiberian Dawn drawing and adds
    the encrypted MIX format in `mix.py`; `westwood_d2/` for Dune II, which reads
    PAK archives, shape files, map tiles and fonts of Dune II 1.0 and 1.07 and
    draws the picker's recipes; `westwood_d2k/` for Dune 2000, which reads the
    R16 sprite file; `starcraft/` for the StarCraft 1.16.1 MPQ archives, drawing
    the StarCraft II control groups, with the MPQ format in `mpq.py`, PKWARE
    explode in `explode.py` and GRP sprites in `grp.py`; it was not run against
    real game files; `unreal2/` (reader `ut2004`) for Unreal Tournament 2004,
    drawing the weapon keys from the HUD texture in HudContent.utx at the
    IconCoords each weapon class in XWeapons.u declares, with the Unreal package
    format in `package.py` and DXT1/3/5 in `dxt.py`; run on the UT2004 3369
    files; it also reads the player's key bindings from User.ini
    (`bindings.py`), and `build.remap` moves each icon whose binding names a
    `command:` to the keys the player bound that command to; `warcraft3/`
    for Warcraft III, which reads no pictures, only the hotkeys of the installed
    language (EscMenuMainPanel.fdf, GlobalStrings.fdf, CommandStrings.txt in
    the MPQs) and of CustomKeys.txt, for `build.remap`; run on the German 1.22
    files; `generals/` for Command & Conquer Generals and Zero Hour, which also
    reads no pictures: CommandMap.ini and the command-card letters of
    Generals.csf of the installed language, from the BIG archives (`big.py`,
    `strings.py`) or the loose files that replace them; run on the English
    files of the Steam release of Zero Hour). `openra_keys.py` reads the
    player's OpenRA hotkeys from OpenRA's settings.yaml and `sc2_keys.py` the
    active StarCraft II hotkey profile (`.SC2Hotkeys`), and `cncr_keys.py` the
    C&C Remastered Tiberian Dawn bindings (`Player_TD_settings_<n>.bin`, the
    command numbers in `cncr_commands.json`); a spec names one with
    `bindings: openra`, `bindings: sc2`, `bindings: cncr` or `bindings: opend2k`
    (OpenD2K's control scheme from its settings.ini; `opend2k.py` has its
    folders, which the Dune 2000 art reader also searches), a bindings source kept apart from the
    art reader (`build.bindings_source`). When the art reader finds no game
    files, `build.keys_only` still remaps the shipped overlay to such a
    source's keys. The `keys` reader (`keys/`) finds no art and adds no
    settings, so a spec with `reader: keys` always takes that path: Team
    Fortress 2 (`tf2_keys.py`, tf/cfg/config.cfg), Apex Legends
    (`apex_keys.py`, local/settings.cfg) and Path of Exile 1 and 2
    (`poe_keys.py`, `poe2_keys.py`, the `[ACTION_KEYS]` of the config INI).
    `key_files.py` has their shared parts: the Steam libraries, the Windows
    user folders (also in Wine and Proton prefixes) and the Source engine
    bind format. `openra.py` lists the folders where OpenRA installs the
    original game files; the Red Alert, Tiberian Dawn and Dune 2000 readers
    search them. Its
    `__init__.py` declares `READER` (module, settings, folder and variant
    settings) and stays light; `reader.py` has `find(folder, hint)`,
    `fingerprint(files)`, `open_source(files)` and `draw(source, recipe, size)`;
    the game's file formats sit beside it (`westwood.py`, which refuses a frame
    larger than 640x400 px before decoding and decodes a shape file only up to
    the highest frame a recipe asks for). A new reader is a new
    subfolder plus one line in `readers._registry()`.
  - ⚠️ Before merging a reader, run it on real game files and compare each key
    it changes with the shipped icon, white on black: the
    `evaluate-game-asset-reader` skill. Synthetic test files prove the decoder,
    not the picture; readers for Factorio and Minecraft were dropped this way
    (`docs/FUTURE_WORK.md`).
  - `settings.py` merges the readers' defaults into `DEFAULT_SETTINGS`, and the
    settings dialog adds their labels, descriptions and dropdowns, so a reader
    brings its own settings.
  - `__init__.py`: `register_mapping()` at mapping load; `wants()` gates the
    window-system query for the hint; `request()` on the
    first OFF_ON send of an opted-in template builds the copy on a thread, with
    the focused window's executable folder (`win_process.process_dir()`) as the
    first place to look, and retries on the next send when it found nothing;
    `override_for()` serves the copy to `get_overlay_path()`; `take_changed()`
    makes the window tick `force_resend()`; `reset()` from
    `note_settings_changed()` rebuilds on the next send.
  - `build.py` (numpy, PIL): recipes per variant, fitting, the Ctrl plus and
    the modifier marks (`{plus: group4}`, `{mark: ring, of: group4}`), patching
    the shipped primary or `.combo` PNG (the GUI tiers keep the shipped art),
    cache name, temp files. The cache name keeps `.combo` right before
    `.mods.png`, because the converter picks the channel layout by it. A recipe
    that fails skips only its own key. `register_mapping()` also reads title, URL
    and OS sub-entries, so a sub-entry can opt in on its own.
  Game art is never committed; it stays in the user's cache.

### Transport probe (bulk pipe vs HID only)

A `POLYKYBD_BULK_PIPE` firmware enumerates a CDC serial interface next to raw HID
(qmk `keyboards/polykybd/docs/protocol/bulk-pipe.md`). The host treats it as optional: nothing
in the HID protocol announces it, so `PolyKybd.probe_bulk_pipe()`
(`device/bulk_pipe.py`) finds the port by VID/PID, opens it raw, PINGs it and
measures the rate (`measure_rate`: RESET, 128 KB of SINK frames, STAT; the
device-side first/last timestamps give the rate, about 0.2 s on the rig), on
the HID worker thread like all device I/O. An absent, busy or mute port is
"hid", and so is a port whose stream arrives with a bad CRC or a dropped frame. The core probes on every fresh connect (`state_changed` or `fresh_boot`)
and re-probes on the next `PIPE_PROBE_RETRIES` steady-state probes while HID
only, because on Linux the tty node can appear after the hidraw node. The
result is `transport` ("pipe" / "hid" / None) and `link_rate_mbps` on
`status_changed` and in `get_status()` (with the PING reply as `pipe`), so the
daemon-plus-client split, `RemoteCore` and `polyctl status` all see it. The tray
colours its mark by it (`IconStateManager.set_transport`) and shows the measured
rate in the resting tooltip and the About dialog ("0.6 MB/s link", or "HID
link, up to 64 KB/s"). The words "bulk pipe" never reach the user
(maintainer's rule, 2026-10-19): user-facing text states the rate. The
developer setting `dev_force_hid_link` (settings dialog, Developer section)
skips the probe and records HID only (`PolyKybd.use_hid_only()`), so the HID
path can be tested by hand on a keyboard that has the pipe; `note_settings_changed`
applies it to the live connection, in both directions, without a reconnect.

The firmware update's CHUNK phase runs on the pipe when the probe found one
(`PolyCore.flash_firmware` passes `pipe_port_for_update()` to
`hid_fw_up.flash_firmware(pipe_port=...)`; the in-process dialog gets it from
`cmd_menu`). Every resource flash does the same: `flash_fontpack`,
`install_doomwad`, `install_doompack`, the multi-bundle pass and the wipe hand
`pipe_port_for_update()` to the `hid_fontpack` flashers, whose `_stream_slot`
runs the chunks through `hid_fw_up.stream_over_pipe` after `FONTPACK_BEGIN`
and continues over HID from the keyboard's cursor when the pipe stops. The
firmware writes a `FW_CHUNK` frame into whatever target BEGIN selected, so no
resource needs a pipe command of its own. `pipe_port_for_update()` answers None
while `dev_force_hid_link` is on, which is how the HID path of every transfer
is forced by hand. `bulk_pipe.stream_firmware` sends `FW_CHUNK` frames of 236 bytes,
4 frames ahead of their replies (the firmware handles a frame inside its USB
drain, so an unpaced stream would keep its main loop there; `poly_pipe.h`), and
every reply carries the keyboard's cursor: an ACK advances, a NACK rewinds to
the cursor, a quiet window is resolved with an empty-frame cursor probe. BEGIN,
SIGNATURE, COMMIT and APPLY stay on HID. A port that is busy, a firmware whose
PING reports pipe protocol 1, or a pipe that stops mid-image hand the rest to the
HID chunk loop, which runs on offsets (not chunk indexes) and continues from the
cursor. Overlays still go over raw HID.

## Architecture (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


**PolyKybdHost** is a PyQt5 system-tray application bridging the PolyKybd HID keyboard
to the host OS: it tracks the active window and sends overlay/keymap/language commands
over HID. The full file-by-file map — entry points, `PolyCore`, the control socket and
its three servers, `polyctl`, headless mode, `RemoteCore`, the device layer, the
platform input abstraction, the window handlers and the settings/services — is
[`docs/architecture.md`](architecture.md). Read it before adding a module or a
control-socket method. Five rules bind code outside it:

- ⚠️ **`PolyCore.__init__` OPENS THE KEYBOARD** (`keeb.connect()`), so anything that
  decides whether this process should be the host must happen **before** the core is
  constructed, not in a `start()` afterwards. `instance.claim_instance()` is that
  gate: an OS file lock held for the life of the process, taken in `main_app` before
  any device code runs. Probing the socket alone is a check-then-act — two hosts
  starting in the same millisecond both read STALE and both open the device.
- **`PolyCore` is the Qt-free operational core** and must stay importable without
  PyQt5 and without a display. It communicates **only** through observer callbacks
  with JSON-serializable payloads; worker-side code must never touch a Qt object.
  Guarded by `tests/core/import_guard_test.py`.
- **A new device-coupled GUI surface is expected to work in client mode over RPC.**
  Client mode is the default under daemon-by-default, so anything gated off it is
  unreachable out of the box.
- ⚠️ **Six pieces of plumbing are shared implementations because a hand-written copy
  had already drifted** — `MpcListenerServer`, `UpdateProgressController`,
  `gui/theme.apply_theme`, `util/observable.Observable`, `util/filelock` (the
  endpoint claim and the settings save both need an OS file lock) and
  `PolyCore._flash_resource`. Reach for the shared piece; that is the point of it.
  ⚠️ **Extracting one drops the INLINE comments that made the original pass
  review** — `util/filelock` lost the comment on an `except … pass` that had been
  written for CodeQL's empty-except rule, because the extraction moved the
  rationale into the new module's docstring, where neither the linter nor the next
  reader looks. Re-run the checks on the extracted copy, not just on the callers.
  ⚠️ **When a bug is found in one of the three servers, grep the other two**
  (`control_server` / `window_report_server` / `browser_report_server`) for the same
  shape before designing anything — a deadlock was diagnosed across three sessions
  while a sibling module carried the remedy and its rationale in prose.
- ⚠️ **The network `WindowReportServer` serves `window.report` (and `agents.report`
  behind the agent keys' opt-ins, HOST-6) and holds no `PolyCore` reference.** That separation is the security boundary, not tidiness.

