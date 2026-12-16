"""`overlay_sources/web_variant.py`: the browser forms of Slack, Discord and
Spotify. What it pins:

* Discord and Spotify bind no key the browser keeps, so the mapping may route
  discord.com and open.spotify.com to the desktop sets;
* Slack's web spec is the desktop spec without the keys the browser keeps,
  and the committed `slack/web.yaml` is what the script writes now;
* the reserved list covers the keys Chromium and Firefox keep.
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / "polyhost" / "res" / "overlay_sources"


def _load():
    spec = importlib.util.spec_from_file_location("web_variant", SOURCES / "web_variant.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WebVariantTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.wv = _load()
        cls.gen = cls.wv.gen

    def test_discord_and_spotify_bind_no_key_the_browser_keeps(self):
        for folder in ("discord", "spotify"):
            with self.subTest(folder=folder):
                self.assertEqual(self.wv.web_spec(folder)[1], [])
                self.assertFalse((SOURCES / folder / "web.yaml").exists())

    def test_slack_web_leaves_out_only_the_browsers_keys(self):
        spec, dropped = self.wv.web_spec("slack")
        self.assertEqual([d.split(" (")[0] for d in dropped],
                         ["CMDCTRL+N New message", "CMDCTRL+SHIFT+T Threads",
                          "CMDCTRL+W Close"])
        self.assertEqual(spec["output"], "slack_web_template")

    def test_committed_slack_web_spec_is_current(self):
        path = SOURCES / "slack" / "web.yaml"
        before = path.read_text(encoding="utf-8")
        try:
            self.wv.write("slack")
            self.assertEqual(path.read_text(encoding="utf-8"), before,
                             "run polyhost/res/overlay_sources/web_variant.py")
        finally:
            path.write_text(before, encoding="utf-8")

    def test_reserved_keys(self):
        g = self.gen
        pc, mac = self.wv.reserved(g.PLAT_WINDOWS), self.wv.reserved(g.PLAT_MACOS)

        def k(key, mods, plat):
            return (g.resolve_key(key), g.resolve_modifier(mods, platform=plat))

        for key, mods in (("T", ["CTRL"]), ("W", ["CTRL"]), ("N", ["CTRL"]),
                          ("T", ["CTRL", "SHIFT"]), ("P", ["CTRL", "SHIFT"]),
                          ("TAB", ["CTRL"]), ("PAGE_DOWN", ["CTRL"])):
            self.assertIn(k(key, mods, g.PLAT_WINDOWS), pc, (key, mods))
        for key, mods in (("T", ["GUI"]), ("W", ["GUI"]), ("Q", ["GUI"]),
                          ("RBRACKET", ["GUI", "SHIFT"])):
            self.assertIn(k(key, mods, g.PLAT_MACOS), mac, (key, mods))
        # Keys a page does receive stay drawable.
        for key, mods in (("K", ["CTRL"]), ("L", ["CTRL"]), ("R", ["CTRL"])):
            self.assertNotIn(k(key, mods, g.PLAT_WINDOWS), pc, (key, mods))


if __name__ == "__main__":
    unittest.main()
