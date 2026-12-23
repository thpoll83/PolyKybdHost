"""A protocol change on a branch must merge with the patch increase of another PR."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_VERSION_FILE = os.path.join(_REPO, "polyhost", "_version.py")


def _raised(text, name):
    """The file with one of its numbers one higher, as bump-version.yml writes it."""
    return re.sub(rf"{name}\s*=\s*(\d+)", lambda m: f"{name} = {int(m.group(1)) + 1}", text)


@unittest.skipUnless(shutil.which("git"), "needs git")
class VersionFileMergeTest(unittest.TestCase):
    def test_a_protocol_change_merges_with_a_patch_increase(self):
        with open(_VERSION_FILE, encoding="utf-8") as f:
            base = f.read()
        main, branch = _raised(base, "__patch__"), _raised(base, "__protocol__")
        self.assertNotEqual(base, main)
        self.assertNotEqual(base, branch)
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, text in (("branch", branch), ("base", base), ("main", main)):
                paths.append(os.path.join(tmp, name))
                with open(paths[-1], "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
            merged = subprocess.run(["git", "merge-file", "-p", *paths],
                                    capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(0, merged.returncode, merged.stdout)
        self.assertEqual(_raised(main, "__protocol__"), merged.stdout)


if __name__ == "__main__":
    unittest.main()
