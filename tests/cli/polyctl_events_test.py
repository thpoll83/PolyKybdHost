"""The end of the event stream of the control client (polyhost/cli/polyctl.py)."""
import unittest
import unittest.mock as mock
from types import SimpleNamespace

from polyhost.cli import polyctl


class EventStreamEndTest(unittest.TestCase):

    def _events(self, closed):
        client = SimpleNamespace(_conn=SimpleNamespace(closed=closed))
        error = TypeError("'NoneType' object cannot be interpreted as an integer")
        with mock.patch.object(polyctl.protocol, "recv_message", side_effect=error):
            return list(polyctl.RpcClient.events(client))

    def test_close_during_the_read_ends_the_stream(self):
        self.assertEqual(self._events(True), [])

    def test_another_type_error_is_not_hidden(self):
        with self.assertRaises(TypeError):
            self._events(False)


if __name__ == "__main__":
    unittest.main()
