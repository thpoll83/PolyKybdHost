import platform
import os
import plistlib
import shutil
import sys
import shlex
import subprocess
from pathlib import Path

from platformdirs import user_config_dir

# Name used for the autostart entry across all mechanisms (scheduled task,
# Startup-folder shortcut, .desktop file, launchd plist).
APP_NAME = "PolyHost"

# Generated launcher scripts, by platform. Written by this module, referenced by
# the registered autostart entry — never checked in.
_LAUNCHER_NAMES = ("start_polyhost.bat", "start_polyhost_hidden.vbs",
                   "start_polyhost.sh")


def launcher_dir():
    """Directory holding the generated launcher scripts.

    **NOT the checkout**: a ``git clean -xdf`` there deleted the file the logon
    task points at, and the task still read ``State: Ready`` but started nothing. The scripts use absolute paths, so they live beside
    ``settings.yaml``.
    """
    d = Path(user_config_dir(APP_NAME))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _legacy_launcher_paths(script_path=None):
    """The pre-``launcher_dir()`` in-checkout launcher locations.

    ``script_path`` is ``main_app.__file__``; without one, fall back to this
    module's own package dir — the same directory in every real install."""
    parent = (Path(script_path).resolve().parent if script_path
              else Path(__file__).resolve().parent.parent)
    return [parent / name for name in _LAUNCHER_NAMES]


def _remove_legacy_launchers(script_path):
    """Delete in-checkout launchers left by an older version.

    Only called once the new entry is registered and pointing at
    :func:`launcher_dir`, so this can never remove a launcher still in use.
    """
    for old in _legacy_launcher_paths(script_path):
        try:
            if old.exists():
                old.unlink()
                print(f"Removed legacy launcher: {old}")
        except OSError as e:
            print(f"Could not remove legacy launcher {old}: {e}")

def is_frozen():
    """Detect if running in PyInstaller bundle or similar."""
    return getattr(sys, 'frozen', False) or hasattr(sys, '_MEIPASS')

def is_venv():
    """Detect if we are running inside a virtual environment."""
    return (
        hasattr(sys, 'real_prefix') or
        (hasattr(sys, 'base_prefix') and sys.base_prefix != sys.prefix)
    )

def _icon_path():
    """Absolute path to the platform-appropriate tray/app icon."""
    icon_path = os.path.join(Path(__file__).parent.parent.resolve(), "res", "icons")
    if platform.system() == "Darwin":
        return os.path.join(icon_path, "pcolor.icns")
    if platform.system() == "Windows":
        return os.path.join(icon_path, "pcolor.ico")
    return os.path.join(icon_path, "pcolor.png")

# ---------------------------------------------------------------------------
# Windows helpers
# ---------------------------------------------------------------------------

def _win_quote_args(args):
    """Join CLI args into a single Windows command-line string.

    Note: ``shlex.quote`` always uses POSIX rules (single quotes), which is
    wrong on Windows, so we do our own minimal double-quote wrapping.
    """
    out = []
    for a in args:
        a = str(a)
        if a == "" or any(c in a for c in ' \t"'):
            out.append('"' + a.replace('"', '\\"') + '"')
        else:
            out.append(a)
    return " ".join(out)

def _win_user():
    """Return ``DOMAIN\\user`` (or bare user) for the current account."""
    domain = os.getenv("USERDOMAIN") or os.getenv("COMPUTERNAME") or ""
    user = os.getenv("USERNAME") or ""
    return f"{domain}\\{user}" if domain else user

def _no_window_kwargs():
    """Popen/run kwargs that suppress a console window for a child console
    program (powershell, schtasks) on Windows.

    The tray runs under ``pythonw.exe`` (no console), so Windows gives each
    console child a new visible window. CREATE_NO_WINDOW prevents that. No-op
    off Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}

def _run_powershell(ps_script):
    """Run a PowerShell snippet, returning the CompletedProcess.

    ``-WindowStyle Hidden`` / ``-NonInteractive`` in addition to
    CREATE_NO_WINDOW: under a pythonw parent powershell.exe can still flash a
    console (as WindowsInputHelper)."""
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
         "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True,
        text=True,
        **_no_window_kwargs(),
    )

def _ps_single_quote(value):
    """Escape a value for embedding inside a PowerShell single-quoted string."""
    return str(value).replace("'", "''")

def _appdata_dir():
    """Roaming AppData dir, falling back to ~/AppData/Roaming if %APPDATA%
    is unset (rare, but avoids constructing Path(None))."""
    appdata = os.getenv("APPDATA")
    return Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"

def _windows_startup_lnk():
    """Path to the per-user Startup-folder shortcut (the autostart fallback)."""
    startup_dir = _appdata_dir() / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return startup_dir / f"{APP_NAME}.lnk"

def _windows_startmenu_lnk():
    """Path to the Start-menu shortcut (the manual launcher, not autostart)."""
    programs_dir = _appdata_dir() / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    return programs_dir / f"{APP_NAME}.lnk"

def register_windows_logon_task(execute, arguments, working_dir, task_name=APP_NAME):
    """Register a per-user, non-elevated "at log on" scheduled task.

    Limited privilege: no admin rights, no UAC prompt. Logon tasks skip
    Explorer's Startup delay. Returns False if task creation was refused (e.g.
    Group Policy).
    """
    user = _ps_single_quote(_win_user())
    execute = _ps_single_quote(execute)
    working_dir = _ps_single_quote(working_dir)
    task_name_q = _ps_single_quote(task_name)
    # PowerShell rejects an empty string for -Argument, so only include it when
    # there actually are arguments (the .bat launcher has none).
    arg_param = f" -Argument '{_ps_single_quote(arguments)}'" if arguments else ""

    ps = f"""
$ErrorActionPreference = 'Stop'
try {{
    $action = New-ScheduledTaskAction -Execute '{execute}'{arg_param} -WorkingDirectory '{working_dir}'
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User '{user}'
    $principal = New-ScheduledTaskPrincipal -UserId '{user}' -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName '{task_name_q}' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
    exit 0
}} catch {{
    Write-Error $_
    exit 1
}}
"""
    completed = _run_powershell(ps)
    if completed.returncode == 0:
        print(f"Scheduled logon task '{task_name}' registered.")
        return True
    print("Could not register scheduled task (will fall back to Startup folder):\n"
          f"{(completed.stderr or completed.stdout).strip()}")
    return False

def windows_task_exists(task_name=APP_NAME):
    """Return True if a scheduled task with this name exists for the user."""
    completed = subprocess.run(
        ["schtasks", "/query", "/tn", task_name],
        capture_output=True, text=True,
        **_no_window_kwargs(),
    )
    return completed.returncode == 0

def unregister_windows_logon_task(task_name=APP_NAME):
    """Remove the scheduled task if present (no error if it doesn't exist)."""
    ps = (f"Unregister-ScheduledTask -TaskName '{_ps_single_quote(task_name)}' "
          "-Confirm:$false -ErrorAction SilentlyContinue")
    _run_powershell(ps)

def create_windows_shortcut_powershell(target_path, shortcut_path, working_dir, icon_path, arguments=""):
    """Create a .lnk shortcut via PowerShell (no pywin32 dependency).
    Returns True on success, False if PowerShell reported a failure.
    """
    if working_dir is None:
        working_dir = Path(target_path).parent
    else:
        working_dir = Path(working_dir)

    target_path = Path(target_path).resolve()
    shortcut_path = Path(shortcut_path).resolve()

    icon_line = f'$Shortcut.IconLocation = "{icon_path}"' if icon_path else ""

    ps_script = f'''
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut("{shortcut_path}")
$Shortcut.TargetPath = "{target_path}"
$Shortcut.Arguments = '{_ps_single_quote(arguments)}'
$Shortcut.WorkingDirectory = "{working_dir}"
{icon_line}
$Shortcut.WindowStyle = 7
$Shortcut.Save()
'''

    # Run the PowerShell script
    completed = _run_powershell(ps_script)
    if completed.returncode == 0:
        print(f"Shortcut created at: {shortcut_path}")
        return True
    print(f"Failed to create shortcut. PowerShell output:\n{completed.stderr}")
    return False

def create_windows_bat_wrapper(venv_path, script_path, args="", wrapper_path=None):
    """Create the venv-activating launcher.

    Activates the venv, cd's to the repo root and runs the app in the
    foreground. Autostart runs it through wscript + a hidden .vbs
    (``create_windows_hidden_vbs``), so there is no console flash. It does not
    use ``powershell -WindowStyle Hidden``, which flashes a conhost window.
    """
    venv_path = Path(venv_path)
    script_path = Path(script_path)
    if wrapper_path is None:
        wrapper_path = launcher_dir() / "start_polyhost.bat"

    activate_bat = venv_path / "Scripts" / "activate.bat"

    # pythonw for the tray GUI: `python.exe` allocates a console, and closing it
    # kills the app. `call activate.bat` above puts the venv Scripts dir on PATH,
    # so pythonw resolves.
    interp = "pythonw" if (venv_path / "Scripts" / "pythonw.exe").exists() else "python"

    bat_content = f"""@echo off
call "{activate_bat}"
cd "{script_path.parent.parent}"
{interp} -m polyhost {args}
"""

    wrapper_path.write_text(bat_content, encoding="utf-8")
    print(f"Windows wrapper script created at: {wrapper_path}")
    return wrapper_path

def _wscript_path():
    """Full path to wscript.exe (the windowless Windows Script Host)."""
    windir = os.getenv("WINDIR") or r"C:\Windows"
    return str(Path(windir) / "System32" / "wscript.exe")

def create_windows_hidden_vbs(bat_path, vbs_path=None):
    """Write a tiny VBScript that launches the .bat with a hidden window.

    ``wscript.exe`` has no console and window style 0 hides the .bat's.
    """
    bat_path = Path(bat_path)
    if vbs_path is None:
        vbs_path = bat_path.with_name("start_polyhost_hidden.vbs")
    # In a VBScript double-quoted literal, embedded quotes are doubled ("").
    vbs_content = (
        'CreateObject("Wscript.Shell").Run '
        f'"cmd /c ""{bat_path}""", 0, False\r\n'
    )
    Path(vbs_path).write_text(vbs_content, encoding="utf-8")
    print(f"Windows hidden-launch script created at: {vbs_path}")
    return str(vbs_path)

def _windows_hidden_invocation(execute, arguments):
    """Wrap a .bat launcher so it runs without a console window.

    Returns the (execute, arguments) to register: ``wscript.exe "<vbs>"`` for a
    .bat; a frozen exe is returned unchanged.
    """
    if str(execute).lower().endswith(".bat"):
        vbs = create_windows_hidden_vbs(execute)
        return _wscript_path(), f'"{vbs}"'
    return execute, arguments

def _windows_launch_target(script_path, args):
    """Resolve (executable, arguments, working_dir) for launching on Windows.

    The venv-activating ``.bat`` wrapper, or the PyInstaller exe when frozen;
    triggered by a logon scheduled task instead of a Startup-folder shortcut.
    """
    win_args = _win_quote_args(args)
    repo_root = str(script_path.parent.parent)

    if is_frozen():
        execute = str(Path(sys.executable).resolve())
        return execute, win_args, str(Path(execute).parent)

    if is_venv():
        venv_path = Path(sys.prefix).resolve()
        wrapper = create_windows_bat_wrapper(venv_path, script_path, win_args)
        return str(wrapper), "", repo_root

    # System Python (no venv): run the package as a module from the repo root
    # (`-m polyhost`, not the script by path — the latter breaks `polyhost.*`
    # imports because the package dir, not its parent, lands on sys.path).
    python_exe = Path(sys.executable).resolve()
    # Prefer pythonw.exe (no console window) for the tray GUI; fall back to
    # python.exe if it's somehow absent.
    launcher = python_exe.with_name("pythonw.exe")
    if not launcher.exists():
        launcher = python_exe
    wrapper = launcher_dir() / "start_polyhost.bat"
    content = f'@echo off\ncd "{repo_root}"\n"{launcher}" -m polyhost {win_args}\n'
    wrapper.write_text(content, encoding="utf-8")
    print(f"Windows simple wrapper created at: {wrapper}")
    return str(wrapper), "", repo_root

def _install_windows_autostart(execute, win_args, working_dir, icon_path):
    """Install Windows autostart, preferring a logon task, falling back to a
    Startup-folder shortcut. Always (re)creates the Start-menu launcher.
    Returns a short string naming the mechanism actually in place.
    """
    startup_lnk = _windows_startup_lnk()
    startup_lnk.parent.mkdir(parents=True, exist_ok=True)

    # Run the launcher windowless (wscript + hidden .vbs for a .bat) so no
    # console flashes — at logon or on a manual launch.
    run_exec, run_args = _windows_hidden_invocation(execute, win_args)

    # Convenience Start-menu entry for manual launching (not autostart).
    startmenu_lnk = _windows_startmenu_lnk()
    startmenu_lnk.parent.mkdir(parents=True, exist_ok=True)
    create_windows_shortcut_powershell(run_exec, startmenu_lnk, working_dir, icon_path, run_args)

    if register_windows_logon_task(run_exec, run_args, working_dir):
        # VERIFY: a PowerShell exit code only says Register-ScheduledTask did not
        # raise. Query the task back before reporting it; otherwise fall through to
        # the Startup-folder shortcut.
        if windows_task_exists():
            # Remove any stale Startup-folder shortcut to avoid a double launch.
            if startup_lnk.exists():
                startup_lnk.unlink()
            return "scheduled task (at logon)"
        print(f"Scheduled task '{APP_NAME}' reported success but does not exist; "
              "falling back to the Startup folder.")

    # Fallback: Startup-folder shortcut (needs no special rights).
    if create_windows_shortcut_powershell(run_exec, startup_lnk, working_dir, icon_path, run_args):
        return "Startup folder shortcut (fallback)"
    return "none"  # both the task and the fallback shortcut failed

# ---------------------------------------------------------------------------
# Unix / macOS helpers (wrapper-script based)
# ---------------------------------------------------------------------------

def _write_executable_if_changed(path, content):
    """Write `content` to `path` (mode 0755) only if it differs from what's
    already there: rewriting the file a macOS LaunchAgent points at re-fires
    "Background Items Added" on each launch.

    ⚠️ THE MODE IS REPAIRED EVEN WHEN THE CONTENT MATCHES: a restore or `cp -r`
    without `-p` can drop the executable bit, and nothing else would rewrite the
    file; the `.app` would then open nothing (Sourcery, #250).
    """
    path = Path(path)
    try:
        if path.read_text(encoding="utf-8") == content:
            try:
                if not path.stat().st_mode & 0o111:
                    path.chmod(0o755)
            except OSError:
                # Best effort: a mode we cannot read or set is not a reason to
                # rewrite a file whose contents are already correct.
                pass
            return False
    except OSError:
        pass
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return True


def create_unix_shell_wrapper(venv_path, script_path, args="", wrapper_path=None):
    """Create a shell launcher that activates the venv and runs the app."""
    venv_path = Path(venv_path)
    script_path = Path(script_path)
    if wrapper_path is None:
        wrapper_path = launcher_dir() / "start_polyhost.sh"

    activate_sh = venv_path / "bin" / "activate"

    shell_content = f"""#!/bin/bash
source "{activate_sh}"
cd "{script_path.parent.parent}"
python -m polyhost {args}
"""

    if _write_executable_if_changed(wrapper_path, shell_content):
        print(f"Unix shell wrapper script created at: {wrapper_path}")
    return wrapper_path

def create_linux_shortcut_desktop(app_name, autostart_dir, wrapper_path, icon_path):
    """Write a freedesktop .desktop entry pointing at the launcher wrapper."""
    desktop_file = autostart_dir / f"{app_name}.desktop"
    content = f"""[Desktop Entry]
Type=Application
Exec={shlex.quote(str(wrapper_path.resolve()))}
Hidden=false
NoDisplay=false
Icon={icon_path or ''}
X-GNOME-Autostart-enabled=true
Name={app_name}
StartupWMClass={app_name}
"""
    desktop_file.write_text(content)
    desktop_file.chmod(0o755)
    print(f"Startup desktop entry created at: {desktop_file}")

def _linux_autostart_files(app_name=APP_NAME):
    """The .desktop files this app writes (autostart dir + applications dir)."""
    return [
        Path.home() / ".config" / "autostart" / f"{app_name}.desktop",
        Path.home() / ".local" / "share" / "applications" / f"{app_name}.desktop",
    ]

def _macos_plist_path(app_name=APP_NAME):
    """Path to this app's launchd LaunchAgent plist."""
    return Path.home() / "Library" / "LaunchAgents" / f"com.{app_name}.plist"

def _macos_app_bundle(app_name=APP_NAME):
    """Path to this app's manual launcher — the thing Launchpad can show."""
    return Path.home() / "Applications" / f"{app_name}.app"

# ⚠️ THE OWNERSHIP STAMP. `~/Applications/PolyHost.app` may already be some
# other app of that name; without a stamp we would write into it and
# `remove_autostart` would `shutil.rmtree` it (Greptile, #250). Our bundle
# carries this private Info.plist key, and adoption and deletion both require
# it.
MACOS_LAUNCHER_MARKER = "PolyKybdHostManagedLauncher"

def _macos_bundle_is_foreign(bundle):
    """True when something at `bundle` is not a launcher this app wrote.

    Fails **CLOSED**: anything not positively ours is foreign, so an unreadable
    Info.plist stops refreshes but never causes an `rmtree`. A missing path is
    NOT foreign.

    ⚠️ Read with `plistlib`: real Info.plist files are often binary, and
    `read_text()` raises `UnicodeDecodeError` (not an `OSError`).
    """
    if not bundle.is_dir():
        return False
    try:
        with open(bundle / "Contents" / "Info.plist", "rb") as f:
            return plistlib.load(f).get(MACOS_LAUNCHER_MARKER) is not True
    except Exception:
        # Missing, unreadable, truncated, not a plist at all — all foreign.
        return True

def create_macos_app_bundle(app_name, wrapper_path, icon_path):
    """Write a minimal `.app` so the user can START the app again by hand.

    ⚠️ A LaunchAgent plist is not a launcher (Launchpad indexes `.app`
    bundles), so after quitting there was no way back without a terminal. Windows and Linux already write a Start-menu `.lnk` / a
    `.desktop` entry.

    A bundle is a directory, so no build step; `_icon_path()` returns the shipped
    `pcolor.icns` on Darwin.

    ⚠️ `LSUIElement` is true for a MENU-BAR app (no Dock tile or app menu).
    Launchpad should still list it; that is unverified off a Mac, and dropping
    the key is the fallback.
    """
    bundle = _macos_app_bundle(app_name)
    macos_dir = bundle / "Contents" / "MacOS"
    resources = bundle / "Contents" / "Resources"
    icon_name = Path(icon_path).name if icon_path else ""
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleName</key>
    <string>{app_name}</string>
    <key>CFBundleDisplayName</key>
    <string>{app_name}</string>
    <key>CFBundleIdentifier</key>
    <string>com.{app_name}</string>
    <key>CFBundleExecutable</key>
    <string>{app_name}</string>
    <key>CFBundleIconFile</key>
    <string>{icon_name}</string>
    <key>LSUIElement</key>
    <true/>
    <key>{MACOS_LAUNCHER_MARKER}</key>
    <true/>
</dict>
</plist>
"""
    if _macos_bundle_is_foreign(bundle):
        # Refuse to ADOPT as well as to delete: writing into a bundle we do not
        # own would overwrite its Info.plist and its executable, which is the
        # same destruction one step earlier.
        print(f"Not writing a launcher to {bundle}: it was not created by "
              f"{app_name}, so it is left untouched.")
        return None
    try:
        macos_dir.mkdir(parents=True, exist_ok=True)
        resources.mkdir(parents=True, exist_ok=True)
        # Same if-changed discipline as the wrapper and the plist: rewriting a
        # registered bundle on every launch is what re-fires macOS's
        # "Background Items Added" notification.
        info = bundle / "Contents" / "Info.plist"
        try:
            stale = info.read_text(encoding="utf-8") != plist
        except OSError:
            stale = True
        if stale:
            info.write_text(plist, encoding="utf-8")
        # ⚠️ A SHIM, not a copy: the wrapper is regenerated on upgrade, so pointing at
        # it keeps the bundle current, and `exec` keeps one process.
        # ⚠️ shlex.quote: `$`, a backtick or `"` are legal in a macOS home path
        # (Sourcery, #250).
        _write_executable_if_changed(
            macos_dir / app_name,
            f'#!/bin/sh\nexec {shlex.quote(str(Path(wrapper_path).resolve()))} "$@"\n')
        if icon_name and Path(icon_path).is_file():
            target = resources / icon_name
            data = Path(icon_path).read_bytes()
            if not target.is_file() or target.read_bytes() != data:
                target.write_bytes(data)
        print(f"Launcher installed at: {bundle}")
        return bundle
    except OSError as e:
        # The launcher is a convenience; autostart is the job. A failure here
        # must not stop the plist being written, so it is reported and swallowed
        # rather than raised.
        print(f"Could not create the app launcher at {bundle}: {e}")
        return None

def add_to_startup(wrapper_path, app_name, icon_path):
    """Register autostart on Linux/macOS (Windows is handled separately)."""
    system = platform.system()
    wrapper_path = Path(wrapper_path)

    if system == "Linux":
        autostart_dir = Path.home() / ".config" / "autostart"
        autostart_dir.mkdir(parents=True, exist_ok=True)
        create_linux_shortcut_desktop(app_name, autostart_dir, wrapper_path, icon_path)
        autostart_dir = Path.home() / ".local" / "share" / "applications"
        autostart_dir.mkdir(parents=True, exist_ok=True)
        create_linux_shortcut_desktop(app_name, autostart_dir, wrapper_path, icon_path)

    elif system == "Darwin":
        # ⚠️ BEFORE the plist's early return below (taken on almost every launch), so
        # the launcher self-heals if deleted or moved.
        create_macos_app_bundle(app_name, wrapper_path, icon_path)
        plist_path = _macos_plist_path(app_name)
        plist_content = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.{app_name}</string>
    <key>ProgramArguments</key>
    <array>
        <string>{str(wrapper_path.resolve())}</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>CFBundleIconFile</key>
    <string>{icon_path}</string>
</dict>
</plist>
"""
        # Idempotent: rewriting an identical plist makes macOS (Ventura+) show
        # "Background Items Added" every launch.
        try:
            already = plist_path.read_text()
        except OSError:
            already = None
        if already == plist_content:
            print(f"Startup plist already up to date: {plist_path}")
            return
        # ~/Library/LaunchAgents does not exist on a fresh macOS account until
        # the first LaunchAgent is installed; write_text() would raise
        # FileNotFoundError otherwise (seen in the field on a clean install).
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist_path.write_text(plist_content)
        # NO `launchctl load` HERE. The plist has RunAtLoad, so loading it from a
        # running PolyHost started a SECOND copy: two tray icons, two daemons, and the
        # loser of the daemon race kept the keyboard locked. `launchctl unload` would kill us when launchd started us.
        # launchd loads ~/Library/LaunchAgents at the next login, and
        # backgroundtaskmanagementd lists the item as soon as the file appears.
        print(f"Startup plist installed at: {plist_path} (active from next login)")

    else:
        print(f"Unsupported OS: {system}")

# ---------------------------------------------------------------------------
# Status / removal (cross-platform)
# ---------------------------------------------------------------------------

def get_autostart_status(app_name=APP_NAME):
    """Return a human-readable description of what autostart entry, if any, is
    currently registered for this app. Useful to verify which mechanism is in
    place after an upgrade.
    """
    system = platform.system()
    found = []
    if system == "Windows":
        # Reports autostart mechanisms only — the Start-menu shortcut is a
        # manual launcher, not autostart, so it is intentionally not listed.
        if windows_task_exists(app_name):
            found.append("scheduled task (at logon)")
        startup_lnk = _windows_startup_lnk()
        if startup_lnk.exists():
            found.append(f"Startup folder shortcut ({startup_lnk})")
    elif system == "Linux":
        for f in _linux_autostart_files(app_name):
            if f.exists():
                found.append(f"desktop entry ({f})")
    elif system == "Darwin":
        plist = _macos_plist_path(app_name)
        if plist.exists():
            found.append(f"launchd plist ({plist})")

    if not found:
        return "none"
    return ", ".join(found)

def remove_autostart(app_name=APP_NAME):
    """Remove any autostart entry this app may have registered (all mechanisms).
    Safe to call when nothing is installed.
    """
    system = platform.system()
    if system == "Windows":
        unregister_windows_logon_task(app_name)
        # Remove both the autostart Startup-folder shortcut and the manual
        # Start-menu launcher so teardown leaves nothing behind.
        for lnk in (_windows_startup_lnk(), _windows_startmenu_lnk()):
            if lnk.exists():
                lnk.unlink()
                print(f"Removed shortcut: {lnk}")
    elif system == "Linux":
        for f in _linux_autostart_files(app_name):
            if f.exists():
                f.unlink()
                print(f"Removed desktop entry: {f}")
    elif system == "Darwin":
        plist = _macos_plist_path(app_name)
        if plist.exists():
            subprocess.run(["launchctl", "unload", str(plist)], check=False)
            plist.unlink()
            print(f"Removed launchd plist: {plist}")
        # The manual launcher goes too, matching both other platforms --
        # Windows removes its Start-menu .lnk "so teardown leaves nothing
        # behind" and Linux removes its applications/.desktop.
        bundle = _macos_app_bundle(app_name)
        if _macos_bundle_is_foreign(bundle):
            print(f"Left {bundle} alone: it is not a launcher {app_name} wrote.")
        elif bundle.is_dir():
            try:
                shutil.rmtree(bundle)
                print(f"Removed launcher: {bundle}")
            except OSError as e:
                print(f"Could not remove launcher {bundle}: {e}")

    # The generated launchers are ours alone (nothing else references them once
    # the entry above is gone), in both the current and the legacy location.
    for script in [launcher_dir() / n for n in _LAUNCHER_NAMES] + _legacy_launcher_paths():
        try:
            if script.exists():
                script.unlink()
                print(f"Removed launcher: {script}")
        except OSError as e:
            print(f"Could not remove launcher {script}: {e}")

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def setup_autostart_for_app(script_path, args):
    """Register the app to start automatically at login.

    Windows: a non-elevated "at log on" scheduled task (fallback: Startup-folder
    shortcut) running the venv-activating launcher.
    Linux/macOS: a venv-activating wrapper script referenced from the autostart
    directory / launchd. Returns a string describing the mechanism in place.
    """
    script_path = Path(script_path).resolve()
    args = [a.strip() for a in args]
    icon_path = _icon_path()

    if platform.system() == "Windows":
        execute, win_args, working_dir = _windows_launch_target(script_path, args)
        if is_frozen():
            print(f"Detected PyInstaller bundle: {execute} {win_args}")
        method = _install_windows_autostart(execute, win_args, working_dir, icon_path)
        if method != "none":
            # The entry points at launcher_dir(); remove old in-checkout copies so they
            # are not registered again.
            _remove_legacy_launchers(script_path)
        print(f"Autostart in place: {method}")
        return method

    # Unix / macOS: wrapper-script based.
    joined_args = " ".join(shlex.quote(a) for a in args)
    if is_frozen():
        execute_this = Path(sys.executable).resolve()
        print(f"Detected PyInstaller bundle: {execute_this}")
    elif is_venv():
        venv_path = Path(sys.prefix).resolve()
        execute_this = create_unix_shell_wrapper(venv_path, script_path, joined_args)
        print(f"Unix venv wrapper created at: {execute_this}")
    else:
        # Run the package as a module from the repo root (`-m polyhost`, not
        # the script by path — the latter breaks `polyhost.*` imports).
        python_exe = Path(sys.executable).resolve()
        execute_this = launcher_dir() / "start_polyhost.sh"
        content = (f'#!/bin/bash\ncd "{script_path.parent.parent}"\n'
                   f'"{python_exe}" -m polyhost {joined_args}\n')
        if _write_executable_if_changed(execute_this, content):
            print(f"Unix simple wrapper created at: {execute_this}")

    add_to_startup(execute_this, APP_NAME, icon_path)
    status = get_autostart_status()
    if status != "none":
        _remove_legacy_launchers(script_path)
    print(f"Autostart in place: {status}")
    return status
