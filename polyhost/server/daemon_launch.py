"""Spawn-or-attach a headless daemon for daemon-by-default mode.

Qt-free (used from ``main_app``'s decision path and tests):

  - :func:`decide_startup_mode`: **pure** mapping from a
    :func:`polyhost.server.instance.probe_existing` outcome + ``daemon_mode``
    to ``CLIENT`` / ``SPAWN_CLIENT`` / ``IN_PROCESS`` / ``DEFER``.
  - :func:`spawn_headless_daemon`: launch ``python -m polyhost --headless``
    **detached**, so it outlives the GUI.
  - :func:`wait_until_live`: poll until the new daemon answers ``hello``.

The daemon is a child of the venv-activated GUI process, so it inherits
``PATH`` and the venv (unlike a cold ``pythonw -m polyhost`` from the
Windows scheduler; see docs/autostart.md).
"""
import subprocess
import sys
import time

from polyhost.server import instance as inst

# decide_startup_mode results.
CLIENT = "client"               # a daemon is LIVE — attach this GUI as a client
SPAWN_CLIENT = "spawn_client"   # nothing there — spawn a daemon, then attach
IN_PROCESS = "in_process"       # legacy: own the device in this process
DEFER = "defer"                 # endpoint in use but incompatible — exit


# decide_spawn_failure_fallback results.
FALLBACK_IN_PROCESS = "fallback_in_process"  # we own the endpoint — take the device
FALLBACK_CLIENT = "fallback_client"          # someone is serving — attach instead
FALLBACK_EXIT = "fallback_exit"              # a real owner we cannot talk to — stand down


def decide_spawn_failure_fallback(busy_outcome):
    """Pure decision: what a GUI does when its deferred daemon spawn FAILED.

    That path skipped the startup claim, so it must claim the endpoint before
    owning the device. ``busy_outcome`` is None when
    :func:`~polyhost.server.instance.claim_instance` succeeded, else the
    ``EndpointBusy.outcome``.

    LIVE means a core came up meanwhile: attach to it. Anything else is a real
    process we cannot talk to: never start a second host."""
    if busy_outcome is None:
        return FALLBACK_IN_PROCESS
    if busy_outcome == inst.LIVE:
        return FALLBACK_CLIENT
    return FALLBACK_EXIT


def decide_startup_mode(outcome, daemon_mode):
    """Pure decision: a ``probe_existing`` outcome + ``daemon_mode`` -> action.

    ``daemon_mode`` **off**: LIVE defers/exits, STALE becomes the in-process
    host, anything else defers.

    ``daemon_mode`` **on**: attach to LIVE, spawn + attach on STALE, defer when
    an incompatible process owns the endpoint."""
    if not daemon_mode:
        if outcome == inst.STALE:
            return IN_PROCESS
        return DEFER            # LIVE (duplicate) or INCOMPATIBLE / AUTH_MISMATCH
    if outcome == inst.LIVE:
        return CLIENT
    if outcome == inst.STALE:
        return SPAWN_CLIENT
    return DEFER                # INCOMPATIBLE / AUTH_MISMATCH


def build_daemon_argv(extra_args=None):
    """The argv to spawn a headless daemon with the current interpreter."""
    argv = [sys.executable, "-m", "polyhost", "--headless"]
    if extra_args:
        argv.extend(extra_args)
    return argv


def spawn_headless_daemon(extra_args=None, log=None):
    """Launch the headless daemon **detached** so it outlives this process.

    Returns the :class:`subprocess.Popen` handle (so the caller can terminate it
    if it never comes up) or ``None`` if the spawn itself failed. stdio is sent
    to ``DEVNULL`` — the daemon logs through its own facilities, and a detached
    process must not inherit the GUI's console handles."""
    argv = build_daemon_argv(extra_args)
    kwargs = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        # DETACHED_PROCESS: no console (no flash, no death with the GUI's console).
        # CREATE_NEW_PROCESS_GROUP: no Ctrl+C/Ctrl+Break from the GUI's group.
        #
        # Do NOT add CREATE_NO_WINDOW: combined with DETACHED_PROCESS, CreateProcess
        # fails with ERROR_INVALID_PARAMETER (87), which made daemon-by-default
        # silently fall back to in-process on Windows.
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        # setsid: the daemon leads its own session, so it survives the GUI
        # exiting / its controlling terminal closing.
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **kwargs)
    except Exception as e:  # noqa: BLE001 — spawn failure must degrade, not crash
        if log is not None:
            log.warning("Failed to spawn headless daemon: %s", e)
        return None
    if log is not None:
        log.info("Spawned headless daemon (pid %s).", proc.pid)
    return proc


def wait_until_live(timeout=8.0, poll_interval=0.15, address=None, authkey=None):
    """Poll the control endpoint until a daemon answers ``hello`` (LIVE).

    Returns True once LIVE, or False if ``timeout`` elapses first."""
    deadline = time.monotonic() + timeout
    while True:
        if inst.probe_existing(address, authkey) == inst.LIVE:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_interval)
