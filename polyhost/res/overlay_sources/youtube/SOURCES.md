# YouTube overlays: sources

`bindings.yaml` (YouTube) and `youtube_music.yaml` (YouTube Music) are rendered
by `scripts/generate_app_overlays.py`; `fetch_icons.py` rebuilds `icons/` for
both.

| Spec | Set | Loads for |
|---|---|---|
| `bindings.yaml` | `youtube_template` (1 file), `_mac` (1 file) | a browser tab on a www.youtube.com or m.youtube.com page with a player (`/watch`, `/live/`, `/embed/`), or a window title ending in "- YouTube" when no URL is known |
| `youtube_music.yaml` | `youtube_music_template` (2 files: `.mods`, `.combo.mods`), all platforms | a browser tab on music.youtube.com |

The set is under the browser entries (Chrome and the other Chromium browsers,
Firefox and Safari, through the shared `&web_urls` maps). YouTube Studio has
other keys and keeps the browser set; YouTube Music has its own set (below). The title form
"<video> - YouTube" was not checked in a browser.

## Shortcut reference

YouTube Help, "Keyboard shortcuts for YouTube",
<https://support.google.com/youtube/answer/7631406>, read 2026-10-30. Every row
of its table is drawn except the media keys, which have no keycap cell. The
player keys act while no text field has focus; the page notes that on the new
layout the player must have been clicked once.

| Key | Action |
|---|---|
| K, Space | play or pause |
| J / L | back / forward 10 s |
| Left / Right | back / forward 5 s |
| Up / Down | volume up / down 5 % |
| M | mute |
| , / . | previous / next frame (while paused) |
| < / > (Shift+, / Shift+.) | slower / faster |
| Home / End | start / end of the video |
| Ctrl+Left / Ctrl+Right (Windows, Linux); Option+Left / Option+Right (macOS) | previous / next chapter |
| 0 … 9 | seek to 0 % … 90 % |
| / | search box |
| F | full screen |
| C | captions |
| Shift+N / Shift+P | next / previous video |
| I | miniplayer |
| ? (Shift+/) | shortcut list |

The page lists the chapter keys for Windows and macOS only; Linux is given the
Windows keys.

## Icons

Microsoft Fluent UI System Icons (MIT,
<https://github.com/microsoft/fluentui-system-icons>) and Material Symbols
(Apache-2.0, <https://github.com/google/material-design-icons>), as named in
`fetch_icons.py`.

| File | Source | Licence |
|---|---|---|
| `playpause.png` | Material `play_pause` | Apache-2.0 |
| `back10.png`, `fwd10.png`, `back5.png`, `fwd5.png` | Material `replay_10`, `forward_10`, `replay_5`, `forward_5` | Apache-2.0 |
| `mute.png` | Fluent `Speaker Mute` | MIT |
| `volup.png`, `voldown.png` | Material `volume_up`, `volume_down` | Apache-2.0 |
| `prevframe.png`, `nextframe.png` | Material `chevron_left`, `chevron_right` | Apache-2.0 |
| `slower.png`, `faster.png` | Material `slow_motion_video`, `speed` | Apache-2.0 |
| `start.png`, `end.png` | Material `first_page`, `last_page` | Apache-2.0 |
| `prevchapter.png`, `nextchapter.png` | Material `keyboard_double_arrow_left`, `keyboard_double_arrow_right` | Apache-2.0 |
| `search.png` | Fluent `Search` | MIT |
| `fullscreen.png` | Fluent `Full Screen Maximize` | MIT |
| `captions.png` | Fluent `Closed Caption` | MIT |
| `nextvideo.png`, `prevvideo.png` | Material `skip_next`, `skip_previous` | Apache-2.0 |
| `miniplayer.png` | Material `picture_in_picture_alt` | Apache-2.0 |
| `shortcuts.png` | Fluent `Keyboard` | MIT |
| `seek_0.png` … `seek_9.png` | drawn by `fetch_icons.seek_icons()`: a bar filled to the digit × 10 %, between end caps at x 0 and x 39 that mark the ends of the video, 1-bit at 40×40 | (this repo) |
| `youtube.png` (ESC) | Simple Icons `youtube` | CC0-1.0 artwork; nominative use, see `../brand_marks.py` |

The seek icons are bound with `region: [40, 40]`. The generator scales the
whole 40×40 image into that region, so it places them 1:1 and all ten at the
same position.

## YouTube Music

### App name, URL and title

- **URL:** `^https?://music\.youtube\.com/`. The keys are registered by the
  app shell and the player bar, so they act on every page of the site.
- **Title:** the web app sets the tab title to "<song> | YouTube Music" while a
  song plays (`PLAYING_SONG_PAGE_TITLE`, "${song_title} | YouTube Music") and to
  the page title, or "YouTube Music" (`DEFAULT_PAGE_TITLE`), otherwise. The title
  was read from the page's script, not in a browser.

### Shortcut reference

YouTube Music's own "Keyboard shortcuts" dialog (press `?` on
music.youtube.com). The page <https://music.youtube.com/?hl=en> sends the
dialog's text as the `HOTKEY_DIALOG` config, and the web app's script
(`ytmusicweb.yt_music_web.en_US` from the same page) registers each key with
its shortcut manager (`register("ctrl+shift+right", ...)` and so on). Both were
read on 2026-12-15; a Windows Firefox and a macOS Chrome user agent got the
same dialog. A third-party list,
<https://blog.chaitanyashahare.com/posts/youtube-music-vim-keybindings/>
(2023-10-21), gives the same keys.

| Key | Action |
|---|---|
| Space, ; | play or pause |
| J, Shift+N / K, Shift+P | next / previous song |
| L, Shift+Right / H, Shift+Left | forward / back 10 s |
| Shift+L, Ctrl+Shift+Right / Shift+H, Ctrl+Shift+Left | forward / back 1 s |
| S | shuffle the queue |
| R | repeat mode |
| = / - | volume up / down |
| M | mute |
| Q, Esc | queue / expanded player |
| F | full screen |
| + (Shift+=) / _ (Shift+-) | like / dislike the song |
| / | search |
| ? (Shift+/) | this shortcut list (registered by the script; the dialog does not list itself) |
| g h, g e, g l, g , | go to Home, Explore, Library, Settings |

The script's shortcut manager refuses a key press with Cmd (metaKey) held unless
the key names `meta`, so Ctrl+Shift+Left/Right is Ctrl on macOS too, and one set
serves every platform. `+`, `_` and `?` are drawn on the US-layout keys.

Left out:
- **Esc** (queue / expanded player, the same action as Q): the ESC cell holds
  the program mark.
- **The second keys of "g then <key>"**: a cell shows what one key press does.
  G shows a "go to" prefix mark, as on x.com (`../social/x.yaml`).

### Icons

| File | Source | Licence |
|---|---|---|
| `playpause.png`, `fwd10.png`, `back10.png`, `volup.png`, `voldown.png`, `mute.png`, `fullscreen.png`, `search.png`, `shortcuts.png` | shared with the YouTube set (table above) | as above |
| `nextvideo.png`, `prevvideo.png` (next / previous song) | Material `skip_next`, `skip_previous` | Apache-2.0 |
| `ytm_fwd1.png`, `ytm_back1.png` | drawn by `fetch_icons.seek1_icons()`: Material `replay` (mirrored for forward) with the "1" cut from Material `replay_10`, centred on that icon's "10" and 1 source px to the right so its stem is 2 keycap px wide | Apache-2.0 |
| `ytm_shuffle.png`, `ytm_repeat.png` | Material `shuffle`, `repeat` | Apache-2.0 |
| `ytm_like.png`, `ytm_dislike.png` | Material `thumb_up`, `thumb_down` | Apache-2.0 |
| `ytm_queue.png` | Material `queue_music` | Apache-2.0 |
| `ytm_goprefix.png` | Material `more_horiz`, cropped to its ink | Apache-2.0 |
| `youtube_music.png` (ESC) | Simple Icons `youtubemusic` | CC0-1.0 artwork; nominative use, see `../brand_marks.py` |
