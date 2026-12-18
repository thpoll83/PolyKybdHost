"""Close a multiprocessing connection so that a thread blocked reading it wakes.

On Linux and macOS, ``close()`` on a socket does not wake another thread that is
blocked in ``recv`` on it: the reader stays blocked, its thread never ends, and
the descriptor number can be reused under it. ``shutdown(SHUT_RDWR)`` first ends
the connection for both sides, so the blocked ``recv`` returns end-of-file at
once. The unit suite left 42 threads blocked like this from
``tests/client/remote_core_test`` alone (2026-12-18), which pushed the thread of
a segmentation fault out of faulthandler's 100-thread dump.

A Windows pipe connection has no socket to shut down; it is only closed.
"""
import os
import socket


def close_connection(conn) -> None:
    """Shut down, then close ``conn``. Never raises."""
    try:
        fd = conn.fileno()
    except Exception:  # noqa: BLE001 - closed already, or a Windows pipe
        fd = None
    if fd is not None:
        try:
            # A duplicate descriptor of the same socket: shutdown() acts on the
            # socket itself, and closing the duplicate leaves `conn` to close.
            sock = socket.socket(fileno=os.dup(fd))
            try:
                sock.shutdown(socket.SHUT_RDWR)
            finally:
                sock.close()
        except Exception:  # noqa: BLE001 - not a socket, or already shut down
            pass
    try:
        conn.close()
    except Exception:  # noqa: BLE001
        pass
