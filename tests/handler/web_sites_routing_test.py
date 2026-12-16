"""The SHIPPED routing of web sites added in one batch: the Slack, Discord and
Spotify web clients, YouTube Music, Wikipedia, Lichess, Facebook, Google Maps,
Feedly and Inoreader, and the Penpot, Onshape and Lucidchart editors. They
route through the browser entries by the tab's URL.
What it pins:

* each site's pages load its set in Chrome, Edge, Firefox and Safari, on
  Windows, Linux and macOS (a set with Ctrl keys has a macOS form);
* other pages of the site, and a search that names it, keep the browser set;
* every named file exists.
"""

import unittest
from pathlib import Path

import yaml

from polyhost.handler.common import find_matching_entry, mapping_key

RES = Path(__file__).resolve().parents[2] / "polyhost" / "res"
MAPPING = RES / "overlay-mapping.poly.yaml"

PC = (("chrome", "WINDOWS"), ("msedge", "WINDOWS"), ("google-chrome", "LINUX"),
      ("firefox", "WINDOWS"), ("firefox", "LINUX"))
MAC = (("google chrome", "MACOS"), ("safari", "MACOS"), ("firefox", "MACOS"))

# name -> (prefix of its set files, Windows/Linux files, macOS files,
#          URLs that load the set, URLs that keep the browser set)
SITES = {
    "slack": ("slack_",
              ["slack_web_template.mods.png", "slack_web_template.combo.mods.png"],
              ["slack_web_template_mac.mods.png", "slack_web_template_mac.combo.mods.png",
               "slack_web_template_mac.extra.mods.png"],
              ["https://app.slack.com/client/T0123/C0456",
               "https://app.slack.com/client/T0123/C0456/thread/C0456-1700000000.000100"],
              ["https://slack.com/intl/en-gb/", "https://app.slack.com/signin",
               "https://www.google.com/search?q=app.slack.com/client/"]),
    "discord": ("discord_",
                ["discord_template.mods.png", "discord_template.combo.mods.png",
                 "discord_template.extra.mods.png"],
                ["discord_template_mac.mods.png", "discord_template_mac.combo.mods.png",
                 "discord_template_mac.extra.mods.png", "discord_template_mac.gui.mods.png"],
                ["https://discord.com/channels/@me", "https://discord.com/channels/1/2",
                 "https://ptb.discord.com/channels/@me", "https://discord.com/app"],
                ["https://discord.com/", "https://discord.com/download",
                 "https://www.google.com/search?q=discord.com/channels"]),
    "spotify": ("spotify_",
                ["spotify_template.mods.png", "spotify_template.combo.mods.png"],
                ["spotify_template_mac.mods.png", "spotify_template_mac.combo.mods.png",
                 "spotify_template_mac.extra.mods.png"],
                ["https://open.spotify.com/", "https://open.spotify.com/playlist/37i9dQZF1DX"],
                ["https://www.spotify.com/us/premium/",
                 "https://www.google.com/search?q=open.spotify.com"]),
    "facebook": ("facebook_",
                 ["facebook_template.mods.png"], ["facebook_template.mods.png"],
                 ["https://www.facebook.com/", "https://web.facebook.com/",
                  "https://www.facebook.com/groups/123/", "https://www.facebook.com/?sk=h_chr"],
                 ["https://www.facebook.com/messages/t/123", "https://www.facebook.com/messages",
                  "https://m.facebook.com/", "https://www.messenger.com/",
                  "https://www.google.com/search?q=facebook.com"]),
    "youtube_music": ("youtube_music_",
                      ["youtube_music_template.mods.png", "youtube_music_template.combo.mods.png"],
                      ["youtube_music_template.mods.png", "youtube_music_template.combo.mods.png"],
                      ["https://music.youtube.com/", "https://music.youtube.com/watch?v=abc&list=x",
                       "https://music.youtube.com/library"],
                      ["https://www.youtube.com/results?search_query=music",
                       "https://studio.youtube.com/", "https://www.google.com/search?q=music.youtube.com"]),
    "googlemaps": ("googlemaps_",
                   ["googlemaps_template.mods.png"], ["googlemaps_template.mods.png"],
                   ["https://www.google.com/maps", "https://www.google.com/maps/@48.2,16.3,12z",
                    "https://www.google.de/maps/place/Wien", "https://www.google.co.uk/maps?q=x",
                    "https://maps.google.com/", "https://maps.google.de/?q=x"],
                   ["https://www.google.com/search?q=maps", "https://www.google.com/mapsearch",
                    "https://example.com/maps", "https://www.openstreetmap.org/#map=12/48.2/16.3"]),
    "lichess": ("lichess_template",
                ["lichess_template.mods.png"], ["lichess_template.mods.png"],
                ["https://lichess.org/analysis", "https://lichess.org/analysis/standard/x",
                 "https://lichess.org/analysis?fen=x"],
                ["https://lichess.org/", "https://lichess.org/abcdEFGH", "https://lichess.org/training",
                 "https://lichess.org/analysisx", "https://lichess.org/study"]),
    "lichess_study": ("lichess_study_",
                      ["lichess_study_template.mods.png", "lichess_study_template.combo.mods.png"],
                      ["lichess_study_template_mac.mods.png", "lichess_study_template_mac.combo.mods.png"],
                      ["https://lichess.org/study/abcdEFGH", "https://lichess.org/study/abcdEFGH/ijklMNOP",
                       "https://lichess.org/broadcast/some-event/round-1/abcdEFGH",
                       "https://lichess.org/broadcast/some-event/round-1/abcdEFGH/ijklMNOP#3"],
                      ["https://lichess.org/study", "https://lichess.org/study/all/hot",
                       "https://lichess.org/study/abcdEFGH.pgn", "https://lichess.org/study/abcdEFGH/clone",
                       "https://lichess.org/broadcast", "https://lichess.org/broadcast/abcdEFGH/players/x"]),
    "feedly": ("feedly_",
               ["feedly_template.mods.png"],
               ["feedly_template_mac.mods.png", "feedly_template_mac.combo.mods.png"],
               ["https://feedly.com/i/my", "https://feedly.com/i/subscription/feed%2Fx",
                "https://www.feedly.com/i/latest"],
               ["https://feedly.com/", "https://feedly.com/news-reader",
                "https://www.google.com/search?q=feedly.com/i/"]),
    "inoreader": ("inoreader_",
                  ["inoreader_template.mods.png"], ["inoreader_template.mods.png"],
                  ["https://www.inoreader.com/all_articles", "https://inoreader.com/",
                   "https://jp.inoreader.com/feed/x"],
                  ["https://example.com/inoreader.com/", "https://www.google.com/search?q=inoreader.com"]),
    "wikipedia": ("wikipedia_",
                  ["wikipedia_template.mods.png", "wikipedia_template.combo.mods.png"],
                  ["wikipedia_template_mac.mods.png", "wikipedia_template_mac.combo.mods.png"],
                  ["https://en.wikipedia.org/wiki/Keyboard", "https://de.wikipedia.org/wiki/Tastatur",
                   "https://ja.wikipedia.org/wiki/x",
                   "https://en.wikipedia.org/w/index.php?title=Keyboard&action=edit"],
                  ["https://www.wikipedia.org/", "https://en.m.wikipedia.org/wiki/Keyboard",
                   "https://commons.wikimedia.org/wiki/x",
                   "https://www.google.com/search?q=en.wikipedia.org/wiki/"]),
    "penpot": ("penpot_",
               ["penpot_template.mods.png", "penpot_template.combo.mods.png",
                "penpot_template.extra.mods.png"],
               ["penpot_template_mac.mods.png", "penpot_template_mac.combo.mods.png",
                "penpot_template_mac.extra.mods.png", "penpot_template_mac.gui.mods.png"],
               ["https://design.penpot.app/#/workspace?team-id=1&file-id=2&page-id=3",
                "https://design.penpot.app/#/workspace/1/2"],
               ["https://design.penpot.app/#/dashboard/recent?team-id=1",
                "https://penpot.app/", "https://www.google.com/search?q=design.penpot.app/#/workspace"]),
    "onshape": ("onshape_",
                ["onshape_template.mods.png", "onshape_template.combo.mods.png"],
                ["onshape_template_mac.mods.png", "onshape_template_mac.combo.mods.png",
                 "onshape_template_mac.extra.mods.png"],
                ["https://cad.onshape.com/documents/abc/w/def/e/123"],
                ["https://cad.onshape.com/documents?nodeId=1", "https://www.onshape.com/en/",
                 "https://www.google.com/search?q=cad.onshape.com/documents/"]),
    "lucidchart": ("lucidchart_",
                   ["lucidchart_template.mods.png", "lucidchart_template.combo.mods.png",
                    "lucidchart_template.extra.mods.png"],
                   ["lucidchart_template_mac.mods.png", "lucidchart_template_mac.combo.mods.png",
                    "lucidchart_template_mac.extra.mods.png"],
                   ["https://lucid.app/lucidchart/0a1b-2c3d/edit",
                    "https://lucid.app/lucidchart/0a1b-2c3d/edit?page=0_0#"],
                   ["https://lucid.app/documents#/home", "https://lucid.app/lucidchart/0a1b-2c3d/view",
                    "https://lucid.app/lucidspark/0a1b-2c3d/edit"]),
}

# Firefox on Windows and Linux fires access keys on another modifier, so these
# sites load a Firefox set there: name -> (Firefox files, files it must not load).
FIREFOX_PC = {
    "wikipedia": (["wikipedia_firefox_template.mods.png", "wikipedia_firefox_template.combo.mods.png"],
                  ["wikipedia_template.mods.png", "wikipedia_template.combo.mods.png"]),
}


def _overlay_handler_class():
    """`OverlayHandler`, or SkipTest when the window backend cannot load here
    (the same tolerance as typing_test_sites_routing_test)."""
    try:
        from polyhost.handler.active_window import OverlayHandler
    except SystemExit as e:
        raise unittest.SkipTest(f"window backend exited at import: {e!r}") from e
    except Exception as e:
        if not ((isinstance(e, ModuleNotFoundError)
                 and not (e.name or "").startswith("polyhost"))
                or type(e).__module__.split(".")[0] == "Xlib"):
            raise
        raise unittest.SkipTest(f"active_window needs a display: {e}") from e
    return OverlayHandler


def _files(match):
    return [] if match is None else [str(f) for f in
                                     (match["overlay"] if isinstance(match["overlay"], list)
                                      else [match["overlay"]])]


class WebSitesRoutingTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from polyhost.device.command_ids import OsType
        cls.os = OsType
        cls.mapping = _overlay_handler_class()(
            yaml.safe_load(MAPPING.read_text(encoding="utf-8"))).mapping

    def _route(self, app, os_name, url, title="x"):
        key = mapping_key(app, self.mapping)
        self.assertIsNotNone(key, app)
        return _files(find_matching_entry(title, self.mapping[key], url,
                                          self.os[os_name], title_known=True))

    def test_each_site_loads_its_set(self):
        for name, (_, pc, mac, urls, _) in SITES.items():
            for (app, os_name), want in [(b, pc) for b in PC] + [(b, mac) for b in MAC]:
                unwanted = []
                if app == "firefox" and os_name != "MACOS" and name in FIREFOX_PC:
                    want, unwanted = FIREFOX_PC[name]
                for url in urls:
                    with self.subTest(site=name, app=app, os=os_name, url=url):
                        files = self._route(app, os_name, url)
                        for f in want:
                            self.assertIn(f, files)
                        for f in unwanted:
                            self.assertNotIn(f, files)

    def test_other_pages_keep_the_browser_set(self):
        # A page no entry names loads the browser's own set; every other page
        # of a site must load exactly that set, not another site's.
        for name, (prefix, _, _, _, others) in SITES.items():
            for app, os_name in PC + MAC:
                browser = self._route(app, os_name, "https://example.org/")
                self.assertTrue(browser, (app, os_name))
                self.assertFalse(any(f.startswith(prefix) for f in browser), browser)
                for url in others:
                    with self.subTest(site=name, app=app, os=os_name, url=url):
                        self.assertEqual(self._route(app, os_name, url), browser)

    def test_every_named_file_exists(self):
        named = [f for _, pc, mac, _, _ in SITES.values() for f in pc + mac]
        named += [f for ff, _ in FIREFOX_PC.values() for f in ff]
        missing = [f for f in named if not (RES / "overlays" / f).is_file()]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main()
