# The tray, its menus, and the OS around them

Extracted from `CLAUDE.md` 2026-09-14. The prose is unchanged; only heading levels
and relative links were adjusted to suit a standalone file.

## The tray, its menus, and the OS around them

- **A submenu that shows device state asks the core OFF the GUI thread**
  (`gui/menu_fetch.py`, `MenuFetcher`). Split the refresh into the core call, passed
  to `self._menu_fetch.fetch(key, fn, apply)`, and an `apply(result)` that touches
  the Qt objects. In client mode the call is an RPC. `RemoteCore` gives it 10 s (20 s for the update and
  cloud relay calls), then it raises `RpcError`; before that limit a stalled
  daemon froze the whole tray when a device submenu (Updates) opened. The menu keeps its last
  state until the answer arrives; one call per key is in flight at a time. Tests
  that read the result call `self._menu_fetch.wait_idle()` first
  (`tests/gui/menu_fetch_test.py`).
- **A menu CLICK sends its core call off the GUI thread too**, through
  `self._menu_fetch.call(fn, apply)`: `PolyHost._core_click(fn, done)` in `host.py`,
  `_report_async` / `_read_async` in `gui/cmd_menu.py`. Clicks run one at a time in
  click order on one thread, so two quick clicks reach the keyboard in
  that order; `done(ok, msg)` runs on the GUI thread. Still on the GUI thread: the
  settings dialog's settings.yaml read and write, the status rendering, and the in-process
  firmware flash dialog, which owns the device for its whole run.
- **The tray menu is TWO-TIER: a normal menu of ~9 rows, plus a Developer submenu
  that only ever ADDS.** The old menu had 16 top-level entries, one of which ("All
  PolyKybd Commands") held 15 more — mostly diagnostics, one click from a normal
  user. Now: status · Pause · [Language] · AI Agents · Configure Keymap ·
  Tutorials… · Updates · Maintenance · Integrations… · Settings… · Help & About · Quit,
  with **Developer** slotted in before Integrations when developer mode is on.
  The settings that are rarely changed and stored on the keyboard (idle display and
  idle timeout, keycap script and its placement, keycap size, tap-hold timing) are in
  **Settings → Keyboard**, and the keycap brightness (Automatic or a level) in
  **Settings → Brightness**, not the menu (`gui/keyboard_settings.py`). The keyboard
  does not report its brightness, so that row is a choice to send: no tile is
  ticked when the dialog opens, and Automatic calls `refresh_daylight_brightness`. The dialog reads
  them off the GUI thread when it opens (`read_all`, one `MenuFetcher` key); the rows
  stay disabled until the answer arrives, and a row the firmware does not have stays
  disabled with a tooltip. OK sends only the changed values, through `_core_click`,
  in order; the tap-hold values go in one `set_tap_terms` call. The emoji search
  language is only in Settings → Keyboard too. Maintenance ends with Read keyboard
  crash record and Open config folder, which keep the Maintenance parent enabled
  with no keyboard (`add_always_enabled_maintenance_action`). The invariant is
  that turning developer mode on **does not rearrange anything** (asserted by
  `tests/gui/host_client_test.py` `test_developer_mode_only_adds_a_submenu`), so muscle
  memory survives the toggle. `CommandsSubMenu` (`gui/cmd_menu.py`) builds
  Maintenance + the Developer submenus and gates them off **explicit action lists**
  (`_device_actions` follow `connected`, `_fw_actions` follow `fw_enabled`) — it can no
  longer walk one menu's actions, since they live under different parents. ⚠️
  `managed_connection_status` still blanket-disables every top-level action first, so a
  **new group parent must be re-enabled explicitly there** or its whole submenu goes
  unreachable on a disconnect (that is why Updates / Help & About / Pause are listed).
  **Tutorials…** is a top-level row (`gui/tutorials_dialog.py`,
  [`tutorials-plan.md`](tutorials-plan.md)), enabled when the keyboard is connected
  and supports key attention (protocol 32+).
  Three rows are **contextual** (built once, `setVisible` toggled): the newer-firmware
  entry (only while `safe_mode`), Install WinCompose (only while it isn't running) and,
  on Linux, the udev rule install (only while the installed rule is missing or stale).
  ⚠️ **In client mode the top level has ONE quit row, "Quit && stop background
  daemon".** The GUI-only quit (`self.exit`) is renamed "Only quit GUI" and is the
  last row of Maintenance (`add_always_enabled_maintenance_action`), because the
  maintainer misclicked it for the daemon quit several times. That call also keeps
  the Maintenance parent enabled with no keyboard, so the row stays reachable. The
  other Maintenance rows are gated by their own lists. In-process mode keeps plain
  Quit at the top level.
  The language menu is built lazily and inserts itself at `self._lang_anchor`
  (AI Agents), not at index 1.

- ⚠️ **A tray balloon reaches NOBODY on macOS as we ship today, and nothing said
  so.** `QSystemTrayIcon.showMessage` is Qt's Cocoa backend calling
  `NSUserNotificationCenter`, which drops a notification whose calling process has no
  bundle identifier of its own — no banner, no exception, and `messageClicked` never
  fires, so the click-to-install path dies with it. PolyHost is always a bare
  `python -m polyhost` there: the LaunchAgent's `ProgramArguments` is the shell wrapper,
  and even `~/Applications/PolyHost.app` is a `/bin/sh` shim that `exec`s that same
  wrapper, so `NSBundle.mainBundle` resolves to the Python framework. The user-visible
  cost was the whole new-version announcement: the check ran, the balloon vanished, and
  the only remaining signal was a row **inside** the Updates submenu. Two things replace
  it:
    - `PolyHost._balloons_reach_user()` (`host.py`) decides, over the Qt-free
      `balloons_are_delivered()` in `gui/tray_notify.py`, and it asks the question
      `NSBundle` asks — is the running executable inside
      `<name>.app/Contents/MacOS/`? — **not** `sys.platform == "darwin"`. Ship a real
      bundle one day and delivery is re-enabled with nothing here to revert, though the
      user must still grant notification permission: bundling buys the prompt, not the
      banner. When it is False the update flow opens its confirmation
      dialog directly, which is what `forwarder.py` has always done on every platform,
      and **once per version per session**: the 24 h timer re-reports the same release,
      and a modal that reopens by itself is worse than the silence it replaced.
      ⚠️ Both fallback dialogs go through `_fallback_prompt`, which runs one at a
      time. ONE check reports the host release and then the firmware release, both as
      events QUEUED to the main thread, and a modal spins a nested event loop — so the
      firmware dialog would open on top of the host one, the user would answer them in
      reverse, and accepting the host update could start an install-and-restart while a
      firmware flash was running (CodeRabbit, #257).
    - The top-level **Updates** row carries the version (`Updates — host v1.1.6
      available`), because the row that names it sits one submenu deeper than anyone
      looks. ⚠️ **`IconStateManager` owns the tray tooltip**, and
      `_refresh_tray_tooltip` is the one place that decides its resting text — a
      font-pack flash borrows it for a percentage, a pending update claims it next,
      and the idle version line is the floor. It hands that text to
      `set_base_tooltip` rather than calling `tray.setToolTip`, because
      `IconStateManager` restores its OWN stored tooltip when a warning expires: a
      direct write survives only until the next `set_warning`, after which the marker
      is gone for good and nothing puts it back (CodeRabbit, #257). The old bare
      `setToolTip("")` at the end of a flash wiped it outright. Pinned by
      `tests/gui/host_client_test.py` `test_update_is_visible_without_a_balloon`.

- **A menu row that can answer its own question should — the font-pack row is the
  pattern.** `PolyCore.fontpack_bundle_status()` is a **local** comparison (the cached
  `GET_ID` version block vs the shipped `bundles.json`, no device I/O on either side of
  the RPC), so the Updates row relabels itself on `aboutToShow` — *"Keyboard fonts: up
  to date"* (disabled) or *"Update keyboard fonts (N)…"* with the stale bundle ids in
  its tooltip — instead of hiding the answer behind a status dialog.
  Keep such refreshes to reads that are genuinely free; an `aboutToShow` that touches
  the device would stall the menu.

- **Settings sections and the Advanced switch.** The sidebar order is General,
  Brightness, Keyboard, Connections, Keycap icons, AI agents, Games, Privacy and
  diagnostics, Developer (`SECTIONS` in `gui/settings_dialog.py`). The colours follow
  that order through the rainbow (`SECTION_SLOTS` in `gui/section_colors.py`); a
  reorder moves the colours with it, and `SectionColorTest` fails otherwise. Rows in
  `ADVANCED_SETTINGS` are hidden until the Advanced switch in their section's title
  band is on. A section without such rows has no switch. A search shows advanced rows
  whatever the switch says. The switch state is kept for the life of the tray process
  (`SettingsDialog.advanced_sections`), not in the settings file.

- **Settings → Brightness → Keycap brightness has an "Automatic" tile because the
  firmware's auto mode is a ONE-WAY DOOR from the host's side.** Any manual
  `set_brightness` drops the keyboard out of auto mode (its own LTR-559 sensor then
  backs off too) and nothing re-engages it until the host deliberately re-asserts — so
  the old tray presets stranded the keyboard in manual until a replug. The tile calls `PolyCore.refresh_daylight_brightness()`
  (daylight on → `VOLATILE|AUTO_ON` + the current value; off → `AUTO_OFF`, i.e. back to
  the keyboard's stored manual level), which is now `M_DAYLIGHT_REFRESH` + a `RemoteCore`
  mirror + `polyctl brightness --auto`. It returns `(True, "queued")` like every other
  command-API method — it is a `submit`, not a `run_sync`.

- **Developer mode (`--dev`) is SEPARATE from log verbosity — and it is a persisted
  setting, not just a flag.** `--debug N` used to conflate three things: the log level,
  the developer/diagnostic UI surface, and `allow_key_injection`. It is now split:
  **`--dev [0|1|2]`** (bare = 1) carries the level *and* turns developer mode on, while
  the **`developer_mode`** setting (default False) governs the surface alone. `main_app.resolve_dev`
  is the one pure decision point (unit-tested): flag absent → the `developer_mode` setting
  decides the surface and the **`log_detail`** setting (normal / debug / detailed = level
  0 / 1 / 2) the log level, independently; flag present → it wins over both **in both
  directions**, so `--dev 0` forces developer mode off and the log to INFO (hence
  `default=None` — "flag absent" must stay distinguishable from `--dev 0`). Both settings
  are read once at startup; the Settings dialog says so, and shows "Set by --dev for this
  run" under both rows when the flag decided them (`SettingsDialog.setup(flag_source=)`). The setting exists because under daemon-by-default
  the tray GUI is launched by autostart **with no flags**, so a flag-only gate made every
  developer tool unreachable unless you started the app by hand. `--debug N` survives as a
  hidden deprecated alias (existing shortcuts / autostart entries) that logs a warning.
  `PolyHost(log_level, verbosity, developer, …)`, `run_headless(..., developer=)` and
  `SettingsDialog.setup(..., developer_mode=)` all take the two independently; the
  GUI-spawned daemon inherits only the **resolved level** as `--dev N` (`_spawned_daemon_flags`)
  and reads `developer_mode` from the same settings file itself. Read it at startup with
  `settings.read_setting("developer_mode", False)` — the file-only helper — **not**
  `PolySettings()`, which creates/rewrites the config and log-dumps every key before the
  launch path is even known.

- **Both tray apps FOLLOW THE OS light/dark setting (2026-09-07) —
  `services/os_theme.py` (Qt-free reader + rule) + `gui/theme.apply_theme`.**
  They wore the dark palette unconditionally, so a light Windows desktop got a
  dark tray menu and dark dialogs against light windows (field). `ui_theme`
  ('auto' default, or 'light'/'dark') overrides the desktop; the settings dialog
  renders it as a **dropdown** via `settings_dialog.CHOICES`, the one place a
  fixed value set gets a combo instead of the free-text fallback.
  - **Detection is per platform and never raises**: Windows reads
    `AppsUseLightTheme` (the APP one — `SystemUsesLightTheme` is the
    taskbar/Start colour and can differ) with `winreg`, macOS `defaults read -g
    AppleInterfaceStyle` (⚠️ the key only EXISTS in dark mode, so a failed read
    means light), Linux `gsettings` `color-scheme` then the gtk-theme name. A
    desktop that does not answer reports None and `resolve_theme` falls back to
    **dark** — the historical look, so a failed detection changes nothing rather
    than flipping somebody's tray.
  - ⚠️ **The STYLE stays Fusion in both themes; only the palette changes.** Qt 5's
    native Windows style has no dark mode, so dark must be Fusion, and switching
    style by theme would make the app look like two different programs depending
    on a system setting — with the Fusion-shaped bits (`cmd_menu`'s proxy style,
    the inspectors) only ever checked in one of them. This follows the OS's
    light/dark CHOICE, not the platform's native chrome.
  - **The tray re-follows on `menu.aboutToShow`** (`PolyHost._refresh_theme`), so
    switching the desktop needs no restart; the detection is cached 5 s because on
    macOS/Linux it is a subprocess. The **forwarder reads it once at startup** — it
    has no such hook, and its dialogs are short-lived.
  - ⚠️ **A rendered pixmap does NOT follow a palette change, so the glyph-script
    previews are dropped and rebuilt** — their ink is picked from the palette
    (`glyph_script_icon.preview_ink`: the OLED cool white on dark, the palette's
    own text colour on light), and near-white ink on a light menu is an invisible
    icon.
  - ⚠️ **Some developer dialogs hardcode dark colours** (`mru_inspector_dialog`,
    `fontpack_inspector_dialog`, `fontpack_extend_dialog`) — mostly around OLED
    previews, where a black ground is the content rather than chrome. Left alone
    deliberately; every surface a normal user sees draws from the palette.
  - **Verified by rendering the real menu in both themes**
    (`tools/render_tray_menu.py --theme light` and `--theme dark`), which is also
    what showed the Material menu icons read on white — they are mid-tone.
  - ⚠️ **A Linux tray menu can look light while the app palette is dark, and that
    is NOT evidence the palette applied** — reported from a Linux desktop while the
    apps were still unconditionally dark. The likely mechanism is that the menu is
    exported to the shell (StatusNotifier/DBusMenu) and drawn with the system
    theme rather than by Qt, but that is **unverified here**. The way to tell them
    apart is a real window: open Settings, which Qt certainly draws.

- **The brand mark and the menu icons are [`docs/icons.md`](icons.md).**
  Three rules bind code outside that file:
  - **The mark is GENERATED — edit `tools/gen_brand_icons.py`, never the PNGs**, and
    re-run the two downstream generators (`browser-extension/generate_icons.py`,
    `store/make_promo.py`) which read `pgray.png`.
  - ⚠️ **A wrong or missing icon NAME fails silently** — `QIcon()` on a nonexistent
    path returns an **empty** icon, nothing raises at import or at runtime, and the
    menu row simply renders without a picture. Icon names are plain string literals
    at ~50 `get_icon()` call sites, so `tests/gui/icon_assets_test.py` is the guard:
    it asserts every name resolves, that no shipped `.svg` is unreferenced, and that
    the opsz48 / single-fill format holds.
  - ⚠️ **Fetch Material Symbols at optical size 48, never 24, and check the tint on
    BOTH theme grounds.** The opsz axis changes the geometry, not just the header —
    measured on a 48px canvas an opsz24 file carries ~25% more ink (max +43%), so a
    mixed set renders visibly uneven. And since the apps follow the OS light/dark
    setting, a colour picked against one ground can vanish against the other:
    `#FFFF55` is 7.6:1 on the dark chrome and **1.07:1** on the light one. The test
    holds a 2.0 contrast floor on both.

- **WinCompose install from the tray (Windows)**: WinCompose is what gives the keyboard real
  unicode output on Windows (`polyhost/input/unicode_input.py` — `wincompose_running()` picks
  `InputMethod.WinCompose` over the far more limited native path), so a fresh Windows box has
  the host but no WinCompose. The tray shows **"Install WinCompose…"** exactly while it is
  *not* running (`host.py` `_refresh_wincompose_action`, re-probed on `menu.aboutToShow` — no
  background polling), downloading our fork's installer via `services/wincompose_install.py`
  (Qt-free; reuses the updater's **web**, non-API release lookup so it doesn't share
  api.github.com's 60/hour anonymous limit) and starting it with `os.startfile` so Windows
  raises the normal UAC prompt. When GitHub publishes a digest for the asset, the SHA-256
  of the downloaded bytes is compared with it before the installer is started; on a mismatch
  the file is deleted and nothing is started. When there is no digest, or the lookup fails,
  the installer is started without the comparison and the log has a WARNING line
  ([`update-integrity.md`](update-integrity.md)). **No release is published on `thpoll83/wincompose` yet** —
  `find_installer()` returns None then, and the menu falls back to opening the releases page,
  so the entry is useful before and after the first release. Because the unicode mode is only
  pushed on *connect*, a fresh install would otherwise not reach the keyboard until a replug:
  the same menu-open probe fires `PolyCore.refresh_unicode_mode()` on a not-running→running
  transition (`M_UNICODE_MODE_REFRESH` → `RemoteCore` mirror → `polyctl unicode-mode`).
  `process_exists()` runs TASKLIST with **`CREATE_NO_WINDOW`** (else a console flashes under
  the `pythonw`/`.vbs` autostart chain) and **never raises** — it sits on the post-connect
  path, where an exception would abort the whole connect flow over a cosmetic detection.

- **MacCompose (macOS, firmware protocol 38+)**: QMK's macOS unicode mode holds Option and
  types the hex code, which produces a character only while the "Unicode Hex Input" source is
  selected. The host's language switching selects the layout of the keyboard language
  (`input/macos_input_source.py`), so on a German source a 😀 typed `∂{¶∂∂€≠≠`. In MacCompose
  (`InputMethod.MacCompose`, cmd 20 value 6) the keyboard holds F20 instead, and the keyboard
  event tap in `polyhost/input/mac_compose.py` reads the hex digits between F20 down and F20
  up by virtual key code, drops them and posts the character with
  `CGEventKeyboardSetUnicodeString`. `PolyCore._unicode_mode_for_keyboard()` pushes
  MacCompose in place of Mac when the firmware is v38+ and the tap runs. The tap needs the
  Accessibility permission; without it, or without pyobjc, the host pushes plain Mac and logs
  `MacCompose is off: ...`. Like WinCompose, a host that quits or crashes leaves the keyboard
  in the mode: the digits then reach the application until the next push.
  ⚠️ While any app has Secure Event Input on (a password field, Terminal's Secure Keyboard
  Entry), macOS gives the tap no key events, and an emoji key types its hex digits
  (`d83dde00`) into that app. This is accepted: plain Mac mode would not type the character
  either without the Unicode Hex Input source.

- **udev rule install from the tray (Linux)**: `polyhost/device/99-hid.rules` grants the
  keyboard's raw HID interface and, since the fast link, its serial port (`tty`), and tells
  ModemManager to leave that port alone. Without the tty lines the pipe probe reads "no
  permission" as "no pipe" and every transfer goes over HID with no message. The tray shows
  **"Allow access to the keyboard (udev rule)…"** under Updates while
  `services/linux_udev.rule_status()` is not `ok` (the installed file is missing, or lacks a
  rule line of the shipped one), re-checked on `menu.aboutToShow` (two file reads). The click
  explains, then `install_rules()` runs `pkexec sh -c 'install … && udevadm control
  --reload-rules && udevadm trigger'` on a thread, the paths as `$1`/`$2`, so the desktop's
  PolicyKit prompt asks for the password. Exit 126 (prompt closed) is silent; any other
  failure shows the `M_()` message plus the manual commands. Success asks for a replug: udev
  applies the mode on the next add event. `scripts/install.sh` writes the same file with
  `sudo`; its old inline copy lacked the tty lines (1.17.28 and 1.17.29).

- **Integrations… (every OS)**: one top-level entry above Settings, in the tray app
  and in the forwarder, opens `gui/integrations_dialog.py`. It has the Settings layout
  (the same sidebar style and window size). Like Settings and Help & About, every
  category is a coloured section in one scrolling column with no sideways scroll bar: the
  sidebar scrolls to a section and follows the scroll position. A control must wrap or
  shrink to fit the smallest window (640 px), so a long checkbox text uses
  `ui_kit.wrapped_checkbox`. The categories: **AI agents**
  (the hooks in each agent's config file, `services/agents/hook_install.py`),
  **Terminals** and **Editors** (`gui/shell_editor_pages.py`) and **Browser** (the
  extension folder, `gui/browser_extension_page.py`). The forwarder shows all four
  pages for its own computer: it runs `BrowserUrlSource` and passes the URL on, and it
  refreshes a copied extension at start like the tray app. AI Agents → "Set Up Hooks…" opens the dialog at
  its AI agents page. Each row page (`RowsPage`) reads its status on a `QThread`, shows
  one row per program with a checkbox, the file that changes and the state under it, and
  has its own Install and Remove; Remove is enabled only for a row that has PolyKybd
  parts to remove. The AI agents page asks before writing, with the diff in the
  details, as the old menu did. Local files only, so the entry stays enabled with no
  keyboard. Modeless and kept like the log-bundle dialog; `reopen()` reads every page
  again when it is opened after being closed.

- **Shell title integration (every OS)**: the host sees a program inside a terminal
  (GNU nano) only through the window title, and plain bash, zsh and PowerShell show the
  prompt's title, not the command. Integrations → **Terminals** (tray app and forwarder;
  the forwarder reports its own machine's titles) lists one row per shell found (bash,
  zsh, PowerShell 7 `pwsh`, Windows PowerShell 5.1) with its startup file and state, a
  checkbox, and Install / Remove; fish, cmd.exe and Terminal.app/iTerm2 are listed as
  needing no setup. The
  status runs on a `QThread`, because the PowerShell `$PROFILE` path and execution
  policy come from running `pwsh -NoProfile -NonInteractive -Command …` (20 s timeout,
  cached per process, except an answer with a blocking policy, so a
  `Set-ExecutionPolicy` shows on the next refresh). zsh's startup directory comes from
  `zsh -c 'print -r -- ${ZDOTDIR:-$HOME}'` (10 s timeout), which reads `.zshenv`, so a
  `ZDOTDIR` set only there is found; without an answer `$ZDOTDIR` or the home is used.
  `services/shell_title.py` (Qt-free, also `polyctl shell-integration install|remove|status
  [--shell …]`, which never connects to the host) adds one line between
  `# >>> PolyKybd title integration >>>` / `# <<< … <<<` that sources
  `polyhost/res/shell/polykybd-title.{bash,zsh,ps1}` by this install's absolute path:
  - **The file is the user's.** It is changed as bytes: everything outside the block
    keeps its bytes, encoding and line ends (CRLF stays CRLF; a UTF-16 or UTF-8 BOM is
    kept). The new line is encoded in the platform default, UTF-8 for a BOM-less `pwsh`
    profile, and a NEW Windows PowerShell 5.1 profile is UTF-8 with a BOM. Each change
    first copies the file to `<name>.polykybd-<YYYYmmdd-HHMMSS>.bak` beside it; a
    symlinked dotfile is written through the link. A second install changes nothing.
  - **The path is the install's.** An update copies over the same directory, so it
    stays valid. A moved checkout or a new venv leaves a block that names a script
    that is gone or another copy: the line tests the file first (`[ -r … ]`,
    `Test-Path`), so the shell starts silently without the title, and the status
    reports `stale` until Install replaces the block.
  - **Defaults**: without `--shell`, install covers the shells whose startup file exists
    or that are `$SHELL` (no new `~/.zshrc` for an unused zsh). A PowerShell whose
    effective execution policy is Restricted, AllSigned or Undefined on Windows is
    refused with the `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` hint: a
    profile it cannot run prints an error at every start. On Windows a `bash` in
    System32 is the WSL launcher and is not counted.
  - **Editor plugins, in the same dialog** (`services/editor_plugins.py`, also
    `polyctl editor-plugins install|remove|status [--editor …]`): a second list with
    Vim, Neovim and Emacs, each found on `PATH` or by its folder. Install copies
    `vim-plugin/` (`plugin/`, `lua/`, `doc/` and a generated `doc/tags`, byte-identical
    to `:helptags`) to `~/.vim/pack/polykybd/start/polykybd` (`~/vimfiles` on Windows)
    or the Neovim `site/pack` folder, and `emacs-package/polykybd.el` to
    `<emacs dir>/polykybd/`, plus a block between `;; >>> PolyKybd editor integration >>>`
    markers in the init file Emacs reads (`~/.emacs`, `~/.emacs.el`,
    `~/.emacs.d/init.el`, `$XDG_CONFIG_HOME/emacs/init.el`, the first that exists),
    changed like a shell startup file. Each copy has a `.polykybd-host.json` stamp with
    the SHA-256 of every file. At every start the tray app, the forwarder and the daemon
    copy the shipped files again where the copy matches its stamp and the shipped files
    differ (an update); a copy changed by hand reads `modified` and is left alone. A
    folder with the plugin and no stamp (a copy made by hand from the README) reads
    `manual`; Install moves it to `pack/polykybd/polykybd-backup-<time>`, where Vim does
    not load it. A plugin manager's copy (`plugged/`, another `pack/`, lazy.nvim) or an
    init file that loads `polykybd` outside the block also reads `manual` and is not
    ticked. A host port other than 50164 or a token shows a note: the plugins read
    those from the editor's own settings.
    The later programs are in the same list (`services/editor_targets.py` has
    their folders). Blender, Maya, QGIS: one stamped copy per version or profile.
    Bitwig Studio: the `.bwextension` in the shared Extensions folder, with a stamp
    of its own name (`.polykybd-host-bitwig.json`). For all of these a copy with
    none of the shipped files is "not set up", so a settings file the program
    keeps beside the plugin (Obsidian's `data.json`) does not make it `manual`.
    VS Code, Cursor, Windsurf, VSCodium: `code --install-extension <vsix> --force`
    (`codium` for VSCodium; its Flatpak has no command line program outside the
    sandbox and reads "not found"); the
    content digest and the version of the `.vsix` it installed are recorded. An
    installed extension with another version (a Marketplace or Open VSX copy, for
    example) reads `manual` and is left alone; a store copy with the same version
    counts as this app's (the refresh may install the same build over it, Remove
    uninstalls it). The refresh at start runs `code` only where this app installed it. If the install fails and the command output, the user `settings.json` (`extensions.allowed`), the Windows registry (`AllowedExtensions`) or `/etc/vscode/policy.json` shows an allowed-extensions rule, the message adds `MSG_CLI_BLOCKED` ("restricted by a policy"); an administrator must allow `polykybd.polykybd-mode-reporter`. The command line program often prints no reason (`Failed Installing Extensions: file:///...`), so the rule is read from those places. Godot, Unity, Obsidian: `no-project` until a project or
    vault folder is chosen (a row button, or Install asks); the folders are
    remembered in `editor_plugins.json` in the config folder. JupyterLab: the row
    cannot be ticked; it shows the `pip install` command with a Copy button
    (`command` state). Every stamp entry must be a plain relative path that stays
    inside the stamped folder with symbolic links followed (`stamp_path_ok`; only
    Houdini's and Maya's file beside the folder are allowed): a project the user
    downloaded can hold a stamp of its own, and a stamp with another entry makes
    the copy `manual`, so nothing is written or deleted.

- **The unicode input method is WATCHED for the life of the core, and an
  ambiguous reading is applied WITHOUT being stored** (`PolyCore`
  `_start_wincompose_settle` / `_wincompose_settle_loop` / `_apply_unicode_mode`,
  firmware protocol 17). It used to be detected exactly once, in the post-connect
  flow — and at Windows logon autostart brings PolyKybdHost up **before**
  WinCompose, so `get_input_method()` found no `wincompose.exe`, pushed plain
  `Windows`, and the keyboard typed Alt+numpad sequences (which cannot produce an
  emoji) for the rest of the session. Nothing corrected it: the tray probe needs
  the user to open the menu and deliberately skipped its FIRST look, and a
  headless daemon has no tray at all. Field report 2026-09-08, and the firmware
  half of the same bug is in `polykybd-claude/docs/repos/qmk_firmware.md` (cmd 20 called QMK's
  notification callback rather than the setter, so the legend moved and the mode
  did not). What is load-bearing:
  - ⚠️ **A plain-`Windows` reading is an ABSENCE, not an observation.** Every other
    reading is positive — the process is running, or the platform is not Windows.
    Just after logon, "no wincompose.exe" is equally consistent with "it has not
    started yet", which is the whole reason the watcher exists. So ambiguity does
    **not** decide whether to push, it decides whether the push is **stored**:
    the mode is applied VOLATILE (cmd 20 `data[3]`, protocol 17) — while WinCompose
    is absent, `Windows` genuinely IS how the keyboard should type — and re-asserted
    persistently on the first pass after the window closes. If WinCompose turns up
    first, the stored mode was never disturbed, and the firmware's
    `eeprom_update_byte` skips the write for a value it already holds. On firmware
    older than 17 there is no way to apply without storing, so the reading is
    **held** instead: the alternatives are a wrong stored value and a delay, and
    the delay is recoverable.
  - ⚠️ **The window is measured from the PROCESS start, not the connect.**
    WinCompose races the logon; it does not race a replug three hours later, where
    treating the reading as ambiguous would only postpone the re-assert that exists
    to catch a *different* keyboard being plugged in.
  - ⚠️ **The push dedupe is over (mode, persist), not the mode alone.** Re-asserting
    the same mode to make a volatile one stick is the entire point of the window
    closing; a mode-only dedupe swallows it and the keyboard loses the setting at
    the next power cycle. Mutation-checked.
  - ⚠️ **The watcher thread must never touch the device.** `_apply_unicode_mode`
    reads the CACHED protocol via `protocol_supports(self.keeb.protocol_version, …)`
    rather than `keeb.supports()`, which lazily calls `query_version_info()` — HID
    I/O, which belongs on the worker. Same reason the TASKLIST probe is on its own
    thread rather than a worker periodic: ~50 ms must not sit between the reconnect
    probe and the console read.
  - **The watch is permanent and bidirectional, with no deadline.** Stopping when
    WinCompose appears would catch a late start and never notice it being *quit*,
    which leaves the keyboard emitting compose sequences that produce nothing —
    and only the tray covered that, which a daemon does not have. 10 s probes for
    the first 10 minutes after a connect, then one a minute. A cut-off would just
    be another guess at how slow a logon can be.
  - **A mode counts as pushed only when the device confirms it** — `worker.submit`
    only QUEUES the command, so recording at submit time records a mode the device
    may never have taken (paused, mid-flash, unplugged) and the dedupe then
    suppresses the retry, which is the very failure the watcher exists to fix.
  - ⚠️ **`shutdown()` and `_start_wincompose_settle` share a lock plus a one-way
    flag**, or a reconnect landing concurrently clears the stop Event and starts a
    fresh watcher holding the core after its worker has stopped.

- **A settings change applies its device side effects through ONE core hook —
  `PolyCore.note_settings_changed(keys=None)`.** There are exactly two settings
  writers: `settings_set` (polyctl and the client-mode dialog) and the in-process
  settings dialog, which writes the file directly. The dialog already carried a
  hand-written "nudge the core" line for the daylight brightness, so a second side
  effect meant a second copy — and that is how enabling
  `unicode_send_composition_mode` mid-session came to do nothing at all until the
  next reconnect (the watcher is armed only in the post-connect flow, and only when
  the setting was already on). `keys=None` means "anything in the dialog may have
  changed", which is all a whole-file write knows. Add the side effect to the hook,
  never to a caller.

- ⚠️ **A wrapped `QLabel` in a dialog must be sized from `heightForWidth()`, and
  that call never answers below the label's `minimumHeight()`** (#387, 2026-10-14).
  A top-level layout does not ask a label for its height-for-width, so a label that
  wraps keeps a one-line height and loses its last lines. The "release has no
  firmware file" warning showed a third of its text in the fixed 400×160 box. In
  `_WrapLabel.resizeEvent` (`gui/update_dialog.py`), reset the minimum to 0, measure,
  then set it. Setting the minimum straight from `heightForWidth()` only ratchets up,
  so a widened dialog keeps the narrow height (Greptile found it;
  `test_the_height_follows_a_live_resize` pins it at widths 540, 1200, 540).
  `gui/message_box.py` (which `host._msgbox` now calls) computes its height the
  same way, caps it at 80% of `availableGeometry()`, and moves the text into a
  `QScrollArea` above that cap.
  Pin any width a test depends on: the dialog's starting width comes from the screen.

- ⚠️ **A dialog of cards with `WrapLabel`s opens too short; call
  `ui_kit.fit_height(dialog)` after it is shown** (`QTimer.singleShot(0, …)` in
  `showEvent`, and after an `adjustSize()`). The dialog's height and its
  `minimumSizeHint()` are computed before the labels measured their wrapped text,
  and stay at that value. In German the step text of the browser extension dialog
  (now Integrations → Browser, in a scroll area that sizes it) ran under its button, and the setup-script box of "Connect Cloud Sessions…"
  covered the note below it. `fit_height` invalidates the layouts, takes
  `totalHeightForWidth(width)`, and sets it as the minimum height.
  `test_the_long_step_text_does_not_overlap_its_button` pins it. An offscreen
  test screen is 800×600, and `show()` caps a window at two thirds of it.

- **The tray menu has no picture tiles.** The choices drawn as keycap pictures
  (brightness, idle animation, keycap script, keycap size) are in Settings, as
  `TileChoice` rows (`gui/keyboard_settings.py`, pictures from `gui/keycap_tiles.py`,
  captions wrapped by `gui/menu_tiles.py`). A QWidget inside a tray menu shows only
  where Qt draws the menu itself: a KDE or AppIndicator menu is exported over
  DBusMenu, which drops widgets, and macOS embeds them unreliably (QTBUG-63578).

- **Buttons, fields, combo and spin boxes have rounded corners from one style
  sheet**, `theme.control_style(theme)`, set by `apply_theme()`. A sheet that
  sets a border replaces Fusion's drawing, so it draws every state and the combo
  and spin arrows (`expand_more.svg` / `expand_less.svg`). ⚠️ Its colours are per
  theme, not palette roles: the shared palettes leave Light/Midlight/Mid/Dark at
  Qt's light greys, so `palette(midlight)` turned a hovered dark-theme button light
  grey under light text. A control inside a table cell stays flat.
- **Buttons next to each other get one width** (`ui_kit.match_button_widths`, run
  by the app event filter on every dialog or main window shown). A stretch splits a
  row; a fixed gap and a neighbouring QDialogButtonBox do not. One-character
  buttons (arrows) keep their width.
- ⚠️ **One Python event filter on the application, never a second one**
  (`gui/app_events.py`). Qt passes it every event of every widget, and each call waits
  for Python's lock. With two filters (macOS) and one busy Python thread, a scroll step of the Settings
  dialog took about 300 ms in a measurement on Linux. Register a handler with
  `app_events.install(app, handler, kinds)`. The tray app and the forwarder also set
  Python's thread switch interval to 0.5 ms (`favour_gui_thread()`, default 5 ms).

- **A window that edits something says its state in a `StateBox`** (`gui/state_box.py`): icon, bold
  line and detail on a tint of green, blue, orange or red (`section_colors.named_color`).
  The tint is mixed with the palette's base colour, because on the dark theme's window
  colour the text has too little contrast. The icon is drawn in the hue of the box
  (`tests/gui/state_box_test.py` checks both contrasts in both themes).
- ⚠️ **A size set in pixels must go through `ui_kit.px()`.** The app does not turn
  on Qt's high-DPI scaling, so Qt 5 draws in device pixels and the style scales
  its own metrics from the logical DPI (Fusion's button icon: 16 px at 100 %,
  24 px at 150 %). A fixed 18 px icon looked smaller than the one it replaced.
  `ui_scale()` reads that factor from the style.

- ⚠️ **Show a message with `gui/message_box.py`, not `QMessageBox`.** Its
  `question` / `information` / `warning` / `critical` take QMessageBox's static
  arguments and return the same button codes, with the ui_kit icons on the box
  and on every button. A test that answers a box patches
  `polyhost.gui.message_box.question` (or the others): patching
  `QMessageBox.question` no longer reaches the call, and the box then waits under
  xvfb for a click that never comes.

- ⚠️ **The FORWARDER is a second tray app, and it is easy to forget.**
  `polyhost/forwarder.py` (`PolyForwarder`) has its own `QApplication`, its own
  menu and its own `forwarder_log.txt` — so a user-facing tray feature added to
  `host.py` is simply **absent** there until wired separately. It matters most
  for support features: the forwarder runs on a **different machine** from the
  keyboard, so its logs can never appear in a bundle collected host-side, and
  its failure domain (which window backend that desktop selects, the report
  transport, the authkey) is exactly the log-diagnosable kind. Both "Report a
  Problem…" and "Collect logs…" are wired in both places, and the forwarder
  supplies its **own** diagnostics text leading with `FORWARDER mode (no keyboard
  attached to this machine)` — the plain version line otherwise reads exactly
  like a report from the keyboard machine, which is a different failure domain
  entirely. `tests/gui/host_client_test.py` has a `forwarder` smoke mode; it
  **skips** without `pywinctl`, which `forwarder.py` imports at module load.

  - **Its menu follows the tray app's SHAPE, minus the device group** (2026-09-14):
    status · Pause · — · Updates · Settings… · Help & About · Quit, against the
    tray app's status · Pause · *device rows* · — · Updates · Maintenance ·
    Settings… · Help & About · Quit. It had been seven flat rows in no particular
    order, so the four support entries the two apps share sat in different places
    depending on which one you opened. The forwarder's **Updates** submenu holds
    "Check for host update…" and "Show the running command in the terminal
    title…"; it has no firmware, font-pack or udev rows because it owns no
    keyboard. Until 2026-11-04 those two were top-level rows, so the shell title
    entry sat at a different depth in each app.
    - **The status row and the tray mark now track whether reports are LANDING.**
      `send_to_host` is a wrapper that records the verdict in `relay_ok` and
      repaints; the transport is `_send_to_host`, so every exit path of it runs
      through the wrapper. Before this the forwarder called `set_connected()` once
      at startup and never revisited it, so a relay that had been refusing
      connections for hours still wore the connected mark.
    - **Pause is the privacy switch**, and it mirrors the tray app's Pause down to
      the clickable status row. The window poll keeps running (the local log still
      shows what is focused) but nothing leaves the machine, and the RPC session is
      dropped — a paused forwarder holding an open authenticated connection to the
      keyboard machine is not what pausing it looks like. ⚠️ `toggle_pause` clears
      `win`/`title` on resume, or the window dedupe swallows the first report after
      resuming, because the focused window did not change while forwarding was off.
    - ⚠️ **Settings is an ALLOW-LIST (`FORWARDER_SETTING_KEYS`), not the whole
      file.** `SettingsDialog` renders whatever dict it is handed, so passing all of
      `settings.yaml` puts brightness, unicode-mode and font-pack rows on a machine
      with no keyboard — every one a control that writes a value and changes
      nothing. The dialog therefore sees a slice, and the writer merges the changed
      keys back into the full dict (`set_all(updated)` alone would drop every key
      the dialog was never shown).
    - **About has two sections, in the Settings style: About and Basics.** About
      holds the version, the boxed and muted blocks and the links. Basics
      (`BASICS`) explains the words PolyKybd uses (legend, keyboard language,
      layer, overlay, font pack, firmware, forwarder), each with a picture. The
      keycap pictures in `res/basics/` are drawn by
      `scripts/render_basics_images.py` with the layout editor's keycap renderer
      and a shipped overlay; run it again when the renderer, the preview data or
      `gimp_template.mods.png` changes. Settings → Keycap icons points to Basics
      in its section note.
    - **About is `gui/about_dialog.build_about_dialog`, shared with `host.py`.**
      Each app supplies its own heading, description, boxed block and diagnostics;
      the forwarder's boxed block names the target, the transport and whether
      reports are landing. It used to be `webbrowser.open()` straight to ko-fi,
      which told a user on the forwarder machine none of the three things a
      forwarding problem always turns out to be about. The project links (including
      the Discord one that "Get Support" used to be) live there now, in both apps.
    - **`tools/render_tray_menu.py --mode forwarder`** renders it, and `--mode all`
      renders both apps' menus in one go. The two are supposed to have the same
      shape and nothing but an eye on both images says whether they still do.

## The tray, its menus, and the OS around them (the CLAUDE.md summary)

_Moved verbatim from `CLAUDE.md` on 2026-10-10. CLAUDE.md keeps a short pointer._


The tray menu is **two-tier**: ~9 normal rows plus a **Developer** submenu that only ever
ADDS — turning developer mode on **does not rearrange anything** (asserted by
`tests/gui/host_client_test.py`). Both apps follow the OS light/dark setting. The menu
construction, the theme reader, the brightness rows, the WinCompose install path, the
unicode-mode watcher and the icon rules are in [`docs/tray-ui.md`](tray-ui.md).

- ⚠️ **`managed_connection_status` blanket-disables every top-level action first**, so a
  **new group parent must be re-enabled explicitly there** or its whole submenu goes
  unreachable on a disconnect.
- ⚠️ **A tray balloon (`show_balloon` → `QSystemTrayIcon.showMessage`) reaches
  NOBODY on macOS** — Qt's Cocoa backend routes it through `NSUserNotificationCenter`,
  which silently drops a notification from a process with no bundle id of its own, and
  we always run as a bare `python -m polyhost`. `messageClicked` dies with it, so
  "click the tray icon to update" was an instruction to click something never shown.
  **Never make a balloon the only carrier of anything.** `PolyHost._balloons_reach_user()`
  (`host.py`) is the gate, over `balloons_are_delivered()` in `gui/tray_notify.py`: it
  asks whether the executable sits inside `<name>.app/Contents/MacOS/`, the rule
  `NSBundle` itself applies, so a real bundle re-enables delivery with nothing here to
  revert (the USER still has to grant notification permission — bundling buys the
  prompt, not the banner). The fallbacks are a directly-opened dialog (once per version
  per session, serialized through `_fallback_prompt` because ONE check reports host then
  firmware and a modal dispatches the second event while the first is open) plus the
  version on the **top-level** Updates row. ⚠️ **`IconStateManager` owns the tray
  tooltip** — it restores its OWN stored text when a warning expires, so a direct
  `tray.setToolTip` survives only until the next `set_warning`. Anything with a
  lifetime goes through `set_base_tooltip`, and `_refresh_tray_tooltip` is the one
  place that decides what that text is.
- **Developer mode (`--dev`) is SEPARATE from log verbosity**, and it is a persisted
  setting, not just a flag — under daemon-by-default the tray is launched by autostart
  with no flags, so a flag-only gate makes every developer tool unreachable.
- **A settings change applies its device side effects through ONE core hook**,
  `PolyCore.note_settings_changed(keys=None)`. Add the side effect to the hook, never to
  a caller; there are two settings writers and the second copy is how enabling a setting
  mid-session came to do nothing at all.
- ⚠️ **`PolySettings.save()` merges per KEY against the file, and must keep doing so** —
  the daemon and the tray both hold a `PolySettings`, so a whole-file rewrite from a
  stale in-memory copy silently reverts the other one. That is how the telemetry install
  id was lost: the GUI generated and saved it, the daemon saved 8 minutes later from the
  empty value it had loaded first, and the next run generated a new id, counting the
  machine as two installs. `save()` re-reads the file and imposes only the keys this
  process changed, through a temp file + `os.replace`, **under a cross-process lock** —
  read-merge-replace is itself a read-modify-write, and six concurrent writers of six
  different keys lose 3–4 of them per run without it. ⚠️ Two details are load-bearing:
  `_read_file()` returns **None, not `{}`**, when the file cannot be read (merging
  against `{}` fills every unchanged key with a DEFAULT and silently resets the user's
  settings), and the lock is **best effort** — a save that cannot take it still writes,
  because losing the write outright is worse than the rare interleaving.
  ⚠️ **`save()` never raises**: the constructor saves on every start, and on
  Windows `os.replace` fails with `WinError 5` while any process has the file open
  (Python's `open()` never shares delete). That killed the tray at startup twice
  in a row (2026-09-25). The replace is retried for ~1 s on Windows, and a save
  that still fails is logged and kept pending in memory. ⚠️ It **returns whether
  it wrote**, and a caller that tells the user a change was saved must check it:
  `read_setting()` readers (the shortcut harvest's privacy switch among them) see
  the file, not the in-memory value.
- ⚠️ **The FORWARDER is a second tray app** (`polyhost/forwarder.py`) with its own
  `QApplication`, menu and log file, **on a different machine from the keyboard**. A
  user-facing tray feature added to `host.py` is simply absent there until wired
  separately — which matters most for support features, since its logs can never appear
  in a bundle collected host-side. Its menu **follows the tray app's shape minus the
  device group** (status · Pause · — · update · Settings… · Help & About · Quit) and its
  About is the **shared** `gui/about_dialog.build_about_dialog`; render both with
  `tools/render_tray_menu.py --mode all`, since nothing but an eye on the two images says
  whether they still match. ⚠️ Its Settings is an **allow-list**
  (`FORWARDER_SETTING_KEYS`) — `SettingsDialog` renders whatever dict it is handed, so
  the whole `settings.yaml` would put brightness and font-pack rows on a machine with no
  keyboard, every one a control that writes a value and changes nothing.
  ⚠️ **Process-wide Qt identity is "wired separately" too.** `PolyHost.__init__` set
  the application name and the forwarder never did, so its windows carried the X11
  WM_CLASS `__main__.py` (Qt falls back to the script name). Two things read that one
  string: GNOME's `.desktop` matching, which drew a grey gear on every forwarder dialog,
  and the GNOME Wayland reporter, which uses the class as the app name, so the keyboard
  drew no ESC mark either (#265). `main_app` now sets it before either app is built.
  Put anything process-wide there, not in one app's constructor.
- ⚠️ **The forwarder's tray mark spells an F, not a P** (`IconStateManager(prefix=)`),
  because both apps can sit in one notification area. It tracks whether reports are
  **landing** (`relay_ok`, set by the `send_to_host` wrapper around `_send_to_host`) —
  it used to call `set_connected()` once at startup and never revisit it. ⚠️ `think`/
  `warn` are deliberately unprefixed: they clear every inner key, so no letter survives
  in them and an `f` twin would be a byte-identical copy with no `cmp` guarding it.
- ⚠️ **A wrong or missing icon NAME fails silently** — `QIcon()` on a nonexistent path
  returns an empty icon and the row renders without a picture. `tests/gui/icon_assets_test.py`
  is the guard.
- **The brand mark and the menu/tray icon rules are [`docs/icons.md`](icons.md);
  the ESC program mark — the per-application icon, its three sources and the
  rule that governs them — is
  [`docs/generic-icons-plan.md`](generic-icons-plan.md).** ⚠️ Read the
  second before adding any per-application anything: its rule is **no
  per-application configuration**, and it reverses an earlier 70-entry
  name→slug map. Both files were unreachable from this file until 2026-09-23
  even though the Key notes intro named "icons" as a pointer — the plan's rule
  was found by grep, one step from being broken.
- ⚠️ **A FLOOR MUST NOT DECIDE A CONTEST.** `MIN_SCORE` answers "may we draw
  this when there is nothing else"; clearing it used to END icon resolution, so
  every macOS `.icns` (measured 0.117 against a floor of 0.08) won outright and
  four newly shipped marks were inert on hardware — shipped, tested, changed
  nothing. Candidates are ranked now; the floor only gates usability.
- ⚠️ **A rendered pixmap does not follow a palette change** — the glyph-script previews
  are dropped and rebuilt on a theme switch, or near-white ink lands on a light menu.
- ⚠️ **Defaulting a platform path OFF because it is obnoxious can hide that it
  never worked.** macOS language switching was disabled in 0.18.1 to stop a
  password dialog, and for three months a language key repainted the tray menu
  and reported `True, "OS-language auto-switch disabled"`. The dialog came from
  `languagesetup`, which sets the system UI language and had never once switched
  an input source. **Check whether the path was doing its job before muting it.**
- **The input helpers — the keystroke-cycling `set_language` every platform
  inherits, the per-platform compat maps, and the four traps around them — are
  [`docs/architecture.md`](architecture.md) → *Platform input abstraction*.**
  Two rules bind code outside it: `LangComp(platform)` REQUIRES its argument
  (reading another platform's map mostly WORKS, which is the trap), and a
  helper's `get_current_language` and `set_language` must answer in ONE
  namespace or the sync re-fires on every probe forever.

