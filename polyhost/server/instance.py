"""Socket-as-single-instance-lock for the control endpoint.

A process already serving the endpoint (answers ``hello``) wins; a second
launch defers instead of fighting over the HID device. On POSIX a crashed run
can leave a stale socket file; ``clear_stale_endpoint`` removes it only once
nothing listens.

Probe, clear and bind are a check-then-act, so :func:`claim_instance` holds an
OS file lock for the host's life and raises :class:`EndpointBusy` so the
loser stands down cleanly.
"""
import os
import stat
import sys
import time

from multiprocessing.connection import AuthenticationError, Client

from polyhost.server import protocol
from polyhost.util import filelock

# probe_existing outcomes. Only STALE means "nothing is really there, safe to
# unlink the socket and bind"; the other three all mean a real process owns the
# endpoint and a second host must defer.
LIVE = "live"                  # a compatible control server answered hello
INCOMPATIBLE = "incompatible"  # a process answered but with a bad/absent hello
AUTH_MISMATCH = "auth"         # a process is listening but rejected our authkey
STALE = "stale"                # nothing listening (refused / not found / EOF pre-hello)

#: Not a probe outcome: `claim_instance` reports it when another process holds
#: the instance lock but has not bound the endpoint yet, so there is nothing for
#: a probe to answer. That window is exactly the one the probe-only check used
#: to read as STALE, which is how two hosts both concluded they were alone.
LOCKED = "locked"


def probe_existing(address=None, authkey=None, timeout=0.5) -> str:
    """Classify the control endpoint: LIVE, INCOMPATIBLE, AUTH_MISMATCH or STALE.

    Connects, reads the server's hello, and verifies the control-protocol
    version. Distinguishing the failure modes matters: a live-but-incompatible
    or auth-mismatched endpoint must NOT be treated as stale and unlinked
    (that would let a second host start and fight over the HID device)."""
    address = address or protocol.endpoint_address()
    authkey = authkey or protocol.load_or_create_authkey()
    try:
        conn = Client(address, authkey=authkey)
    except AuthenticationError:
        return AUTH_MISMATCH
    except (FileNotFoundError, ConnectionError, OSError):
        # Nothing accepted the connection — no listener / stale socket node.
        return STALE
    try:
        # Past Client(): something accepted, so the endpoint is in use. Any
        # failure from here on is INCOMPATIBLE, never STALE — we must not unlink
        # a socket a real process is bound to.
        if not conn.poll(timeout):
            return INCOMPATIBLE
        msg = protocol.recv_message(conn)
        if msg.get("method") != protocol.HELLO:
            return INCOMPATIBLE
        ok, _ = protocol.check_hello(msg.get("params") or {})
        return LIVE if ok else INCOMPATIBLE
    except (EOFError, OSError):
        return INCOMPATIBLE
    finally:
        try:
            conn.close()
        except OSError:
            pass


def clear_stale_endpoint(address=None) -> None:
    """Remove a stale POSIX socket file so a fresh Listener can bind.

    Only call when :func:`probe_existing` returned ``STALE``. No-op on Windows
    (named pipes don't persist as files). Guarded so it only ever unlinks an
    actual socket node — never a regular file that happens to share the path."""
    if sys.platform == "win32":
        return
    address = address or protocol.endpoint_address()
    try:
        if stat.S_ISSOCK(os.lstat(address).st_mode):
            os.unlink(address)
    except FileNotFoundError:
        pass
    except OSError:
        pass


class EndpointBusy(RuntimeError):
    """Another process already owns the control endpoint.

    Raised by :func:`claim_instance` instead of a failed bind (``EADDRINUSE``):
    losing the race is expected. ``outcome`` is the :func:`probe_existing`
    verdict (LIVE / INCOMPATIBLE / AUTH_MISMATCH), or :data:`LOCKED` when the
    holder has not bound yet."""

    def __init__(self, outcome):
        super().__init__(f"control endpoint is already in use ({outcome})")
        self.outcome = outcome


class InstanceClaim:
    """Proof that this process, and only this process, owns the endpoint.

    Held for the life of the host: the OS file lock underneath it is what makes
    the control socket a real single-instance lock instead of a check-then-act
    one. :meth:`release` exists for tests and for a host that shuts down without
    exiting; a process that simply dies releases it too."""

    def __init__(self, fd, path):
        self._fd = fd
        self.path = path

    def release(self) -> None:
        """Drop the lock. Idempotent, never raises."""
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        filelock.unlock(fd)
        try:
            os.close(fd)
        except OSError:
            # Already closed — a double release, or the interpreter tearing
            # down around us. The descriptor is gone, which is all release()
            # promises.
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


#: How long :func:`claim_gui` waits for a departing tray to drop its claim: the
#: post-update relaunch and a quick quit-and-restart overlap for well under a second.
#: Only a genuine duplicate launch waits the full time (and then exits silently).
GUI_CLAIM_WAIT_S = 3.0

#: Poll interval while waiting for the GUI claim.
_GUI_CLAIM_POLL_S = 0.05


def claim_gui(timeout=GUI_CLAIM_WAIT_S) -> InstanceClaim:
    """Claim the right to be the one tray icon, or raise :class:`EndpointBusy`.

    A client GUI never owns the endpoint, and the daemon spawn waits for the
    PyQt imports (~9 s cold) while ``probe_existing`` answers STALE, so a second
    launch in that window also showed a tray.

    Held for the tray's life, taken BEFORE the spawn decision. ``--connect``
    does not take it (extra client GUIs are supported)."""
    return _claim_waiting(protocol.gui_lock_path(), timeout)


def claim_forwarder(timeout=GUI_CLAIM_WAIT_S) -> InstanceClaim:
    """Claim the right to be the one forwarder, or raise :class:`EndpointBusy`.

    The forwarder is a tray app too, but :func:`claim_gui` skips it, so a
    second launch ran beside the first: two tray icons and every window report
    sent twice, ~100 ms apart (2026-10-13, Ubuntu GNOME). Same wait as the
    GUI claim, for the same post-update overlap."""
    return _claim_waiting(protocol.forwarder_lock_path(), timeout)


def _claim_waiting(path, timeout) -> InstanceClaim:
    """Take the file lock at ``path``, polling up to ``timeout`` seconds."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    # Same ownership rule as claim_instance: the claim takes the descriptor
    # straight away, so every exit closes it. This one waits, so an interrupt
    # landing in the sleep is one more way out of the loop.
    claim = InstanceClaim(fd, path)
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while not filelock.try_lock(fd):
            if time.monotonic() >= deadline:
                raise EndpointBusy(LOCKED)
            time.sleep(_GUI_CLAIM_POLL_S)
    except BaseException:
        claim.release()
        raise
    return claim


def claim_instance(address=None, authkey=None) -> InstanceClaim:
    """Become the one host that owns the control endpoint, or raise.

    Take this BEFORE building anything that touches the keyboard, and hold it
    for the process's life. Without it two hosts both read STALE and unlink the
    socket; the loser has already opened the keyboard, and on macOS (exclusive
    HID open) the winner gets ``kIOReturnExclusiveAccess`` until a replug.

    The lock serialises probe -> clear-stale -> the caller's bind. Raises
    :class:`EndpointBusy` when anything else owns it, including INCOMPATIBLE /
    AUTH_MISMATCH (unlinking a live process's socket would be worse)."""
    address = address or protocol.endpoint_address()
    path = protocol.instance_lock_path(address)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    # Hand the descriptor to the claim immediately, so every exit path from
    # here on closes it. Taking the lock first would leak the descriptor for
    # the life of the process if anything between the open and the assignment
    # raised.
    claim = InstanceClaim(fd, path)
    try:
        if not filelock.try_lock(fd):
            # Someone holds the lock. They may not have bound the endpoint yet,
            # so the probe is the better answer when it has one — LOCKED
            # otherwise.
            outcome = probe_existing(address, authkey)
            raise EndpointBusy(LOCKED if outcome == STALE else outcome)
        outcome = probe_existing(address, authkey)
        if outcome != STALE:
            raise EndpointBusy(outcome)
        clear_stale_endpoint(address)
    except BaseException:
        claim.release()
        raise
    return claim
