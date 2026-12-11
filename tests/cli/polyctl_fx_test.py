"""polyctl fx (firmware v42+): presets, a custom spec from a JSON file, off and list."""
import json
import os
import shutil
import tempfile
import unittest

from polyhost.server import protocol
from tests.cli.polyctl_test import run_main


class FxCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="polyctl-fx-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _file(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def test_a_preset(self):
        rc, _, _, server = run_main(["fx", "snow", "--for", "30"], {protocol.M_SCREEN_FX: "ok"})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SCREEN_FX],
                         {"effect": "snow", "seconds": 30})

    def test_off(self):
        rc, _, _, server = run_main(["fx", "off"], {protocol.M_SCREEN_FX: "ok"})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SCREEN_FX], {"effect": "off"})

    def test_custom_sends_the_spec_from_the_file(self):
        spec = {"sprites": [["#"]], "vy": 1}
        path = self._file("spec.json", json.dumps(spec))
        rc, _, _, server = run_main(["fx", "custom", "--spec", path],
                                    {protocol.M_SCREEN_FX: "ok"})
        self.assertEqual(rc, 0)
        self.assertEqual(dict(server.received)[protocol.M_SCREEN_FX],
                         {"effect": "custom", "seconds": 60, "spec": spec})

    def test_a_bad_spec_file_is_an_error_and_sends_nothing(self):
        for path in (self._file("bad.json", "{"), os.path.join(self.tmp, "missing.json")):
            rc, _, err, server = run_main(["fx", "custom", "--spec", path], {})
            self.assertEqual(rc, 2, path)
            self.assertIn("cannot read the spec", err)
            self.assertNotIn(protocol.M_SCREEN_FX, [m for m, _ in server.received])

    def test_custom_without_a_spec_and_a_preset_with_one_are_errors(self):
        path = self._file("spec.json", "{}")
        for argv in (["fx", "custom"], ["fx", "snow", "--spec", path]):
            rc, _, _, server = run_main(argv, {})
            self.assertEqual(rc, 2, argv)
            self.assertNotIn(protocol.M_SCREEN_FX, [m for m, _ in server.received])

    def test_list(self):
        rc, out, _, _ = run_main(["fx", "list"], {})
        self.assertEqual(rc, 0)
        for name in ("snow", "rain", "stars", "bubbles", "confetti", "custom"):
            self.assertIn(name, out)


if __name__ == "__main__":
    unittest.main()
