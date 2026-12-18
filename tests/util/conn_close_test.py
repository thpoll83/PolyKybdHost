"""close_connection wakes a thread blocked reading the connection."""
import multiprocessing.connection as mpc
import sys
import threading
import unittest

from polyhost.util.conn_close import close_connection


@unittest.skipIf(sys.platform == "win32", "a Windows pipe has no socket to shut down")
class CloseConnectionTest(unittest.TestCase):

    def test_a_blocked_reader_wakes(self):
        listener = mpc.Listener(("127.0.0.1", 0), authkey=b"k")
        self.addCleanup(listener.close)
        accepted = []
        t = threading.Thread(target=lambda: accepted.append(listener.accept()))
        t.start()
        client = mpc.Client(listener.address, authkey=b"k")
        t.join(5)
        server = accepted[0]
        self.addCleanup(server.close)
        ended = threading.Event()

        def reader():
            try:
                client.recv_bytes()
            except (EOFError, OSError):
                pass   # what the woken recv raises; the test only needs it to return
            ended.set()

        r = threading.Thread(target=reader, daemon=True)
        r.start()
        close_connection(client)
        self.assertTrue(ended.wait(5), "the blocked recv did not return")

    def test_closed_or_odd_connections_do_not_raise(self):
        class Odd:
            def fileno(self):
                raise OSError("closed")

            def close(self):
                raise OSError("closed")
        close_connection(Odd())


if __name__ == "__main__":
    unittest.main()
