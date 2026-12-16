# RSS reader overlays: sources

`scripts/generate_app_overlays.py` renders each spec; `fetch_icons.py` rebuilds
`icons/`.

| Spec | Set | Loads for |
|---|---|---|
| `feedly.yaml` | `feedly_template` (1 file), `_mac` (2 files) | Feedly's web app, feedly.com/i/... |
| `inoreader.yaml` | `inoreader_template` (1 file) | Inoreader's web app, www.inoreader.com |

An action that both readers have uses one icon file, so both sets draw the same
cell: J, K, N, P, O, V, M, Shift+A, Shift+J, Shift+K, R, ?, G, read later
(Feedly S, Inoreader F), go to (Feedly Ctrl+K / Cmd+K, Inoreader .) and the
sidebar (Feedly [, Inoreader D). J, K, G and ? also draw the same cells as in
the X set.

## URLs

- **Feedly:** the reader is under `https://feedly.com/i/`. The pages outside
  it (the start page, docs, blog) have no reader keys.
- **Inoreader:** `www.inoreader.com` (`inoreader.com` and `innoreader.com`
  redirect to it) and the `jp.inoreader.com` mirror. `ru.inoreader.com` did
  not answer (2026-12-15).

## Shortcut references

### Feedly (official)

Feedly Help Center, "What are the keyboard shortcuts?",
https://help.feedly.com/article/81-what-are-the-keyboard-shortcuts
(docs.feedly.com/article/81 redirects there; "Last updated on April 12, 2026";
read 2026-12-15). It gives Ctrl+K on Windows and Linux and Cmd+K on macOS for
Go To; every other key is the same on all three.

Checked against TutorialTactic, "Feedly Keyboard Shortcuts: The Complete Cheat
Sheet", https://tutorialtactic.com/blog/feedly-shortcuts/ (last updated
2026-08-09), which lists the same keys for J, K, N, P, O, V, M, X, S, T, B, C,
Shift+A, Shift+J, Shift+K, R and ?. It does not list / (Ask AI), [ (sidebar)
or Ctrl+K; those three are from Feedly's page alone.

Left out: the second keys of the "g then <key>" sequences (G shows a prefix
mark, as in the X and Mastodon sets), and Shift+V (preview), which only the
third-party list has.

### Inoreader (official)

Inoreader Help Center, https://www.inoreader.com/help, read 2026-12-15:

- "Which keyboard shortcuts does Inoreader have?",
  https://www.inoreader.com/help/basic/navigation-shortcuts/which-keyboard-shortcuts-does-inoreader-have
  (last updated 2026-12-11): j / Space, k / Shift+Space, n, p, o / Enter, v,
  b, w, q, m, Shift+A, Shift+M, Ctrl+M, t, 1 to 5, Shift+1, Shift+2, = / +, -,
  0, Shift+J, Shift+K, Shift+N, Shift+P, Shift+O, Shift+X, ., a, /, r, h / ?.
- "What is the reading panel?",
  https://www.inoreader.com/help/basic/getting-started/what-is-the-reading-panel
  (last updated 2026-10-29): F is Read later, T Add tags, M mark as read or
  unread, W Load full content, Q Translate article, R Refresh list.
- "What can I find in the tab bar?",
  https://www.inoreader.com/help/basic/getting-started/what-can-i-find-in-the-tab-bar
  (last updated 2026-11-03): Alt+P Preferences, D pins or unpins the sidebar.
- "How do I save an article for later?",
  https://www.inoreader.com/help/basic/saved-read-later/how-do-i-save-an-article-for-later:
  Shift+3 shows saved articles only.

Checked against TutorialTactic, "57 Inoreader Keyboard Shortcuts",
https://tutorialtactic.com/blog/inoreader-shortcuts/ (last updated 2025-10-27),
which agrees on every key drawn except two: it gives \ for search (Inoreader's
page gives /) and calls F "Star article" (Inoreader's pages now call it Read
later). Inoreader's own blog, "Inoreader How-to: Save time with keyboard
shortcuts",
https://www.inoreader.com/blog/2015/05/inoreader-how-to-save-time-with.html
(2015-05-21), confirms Shift+A, B and H.

Ctrl+M is Ctrl on macOS too: the help page names Ctrl, and Cmd+M minimizes the
window on macOS. Not checked in the app on macOS. Alt+P was not checked on
macOS either, where Option+P types a character.

Left out: the second keys of the "g then <key>" sequences (G shows a prefix
mark); E, which the shortcut page calls "sends the article by email" and the
Read later and Archive pages call Archive; and S (Share with Team), which
works on Team plans only.

### Firefox

No key drawn is one Firefox keeps for itself (Ctrl+T, Ctrl+W, Ctrl+N,
Ctrl+Tab and the like). Ctrl+K (Firefox: web search) and Ctrl+M (Firefox: mute
tab) are Firefox shortcuts that a page can take over; Feedly and Inoreader
document them as their own. / opens Firefox's quick find only when the page
does not use the key.

## Icons

Fetched by `fetch_icons.py`:

- Fluent `<Name>`, pinned commit: Microsoft Fluent UI System Icons (MIT),
  `https://raw.githubusercontent.com/microsoft/fluentui-system-icons/67e6dec1ee956af3ab4c746a2b3bb6a2e5520a44/assets/<Name>/SVG/ic_fluent_<name>_<size>_regular.svg`
  (`../icon_fetch.py` takes the first size that exists).
- Material Symbols `<name>`, pinned commit: Google Material Symbols (Apache-2.0),
  `https://raw.githubusercontent.com/google/material-design-icons/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7/symbols/web/<name>/materialsymbolsoutlined/<name>_wght300_24px.svg`
  (`../icon_fetch.py` renders Material Symbols at weight 300).
- Variants (`../action_variants.py`) are drawn from the fetched icons only and
  have their licence.
- Simple Icons `<slug>`: `https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/<slug>.svg`,
  NOT pinned (`../brand_marks.py` reads the `develop` branch); the committed PNG
  is kept on a re-run, so it is the source of truth (artwork CC0-1.0; the marks
  are trademarks of their owners, used to name the app the set is for).

| File | Source | Licence |
|---|---|---|
| `nextpost.png` | Fluent `Arrow Down` | MIT |
| `prevpost.png` | Fluent `Arrow Up` | MIT |
| `selnext.png` | Material Symbols `keyboard_arrow_down` | Apache-2.0 |
| `selprev.png` | Material Symbols `keyboard_arrow_up` | Apache-2.0 |
| `inline.png` | Material Symbols `unfold_more` | Apache-2.0 |
| `original.png` | Fluent `Open` | MIT |
| `markread.png` | Fluent `Checkmark Circle` | MIT |
| `markallread.png` | Material Symbols `done_all` | Apache-2.0 |
| `readlater.png` | Fluent `Bookmark` | MIT |
| `refresh.png` | Fluent `Arrow Clockwise` | MIT |
| `jumpto.png` | Material Symbols `jump_to_element` | Apache-2.0 |
| `sidebar.png` | Fluent `Panel Left` | MIT |
| `help.png` | Fluent `Question Circle` | MIT |
| `nextfeed.png` | Fluent `Arrow Circle Down` | MIT |
| `prevfeed.png` | Fluent `Arrow Circle Up` | MIT |
| `askai.png` | Fluent `Sparkle` | MIT |
| `board.png` | Material Symbols `dashboard_customize` | Apache-2.0 |
| `buffer.png` | Material Symbols `layers` | Apache-2.0 |
| `clip.png` | Material Symbols `note_add` | Apache-2.0 |
| `readhide.png` | Material Symbols `visibility_off` | Apache-2.0 |
| `selnextfeed.png` | Material Symbols `expand_circle_down` | Apache-2.0 |
| `selprevfeed.png` | Material Symbols `expand_circle_up` | Apache-2.0 |
| `openfeed.png` | Material Symbols `rss_feed` | Apache-2.0 |
| `folder.png` | Fluent `Folder Open` | MIT |
| `bgtab.png` | Material Symbols `tab_move` | Apache-2.0 |
| `fullcontent.png` | Material Symbols `article` | Apache-2.0 |
| `translate.png` | Fluent `Translate` | MIT |
| `tags.png` | Fluent `Tag` | MIT |
| `search.png` | Fluent `Search` | MIT |
| `addfeed.png` | Material Symbols `add_circle` | Apache-2.0 |
| `prefs.png` | Fluent `Settings` | MIT |
| `textlarger.png` | Material Symbols `text_increase` | Apache-2.0 |
| `textsmaller.png` | Material Symbols `text_decrease` | Apache-2.0 |
| `textreset.png` | Material Symbols `format_size` | Apache-2.0 |
| `viewlist.png` | Material Symbols `view_list` | Apache-2.0 |
| `viewexpanded.png` | Material Symbols `view_agenda` | Apache-2.0 |
| `viewcolumn.png` | Material Symbols `view_column` | Apache-2.0 |
| `viewcard.png` | Material Symbols `view_module` | Apache-2.0 |
| `viewmagazine.png` | Material Symbols `newspaper` | Apache-2.0 |
| `_filter.png` | Material Symbols `filter_list` (base of the three below) | Apache-2.0 |
| `markbelow.png` | `markallread.png` with a down arrow (`action_variants.arrowed`) | Apache-2.0 |
| `markabove.png` | `markallread.png` with an up arrow (`action_variants.arrowed`) | Apache-2.0 |
| `showunread.png` | `_filter.png` with "NEW" (`action_variants.tagged`) | Apache-2.0 |
| `showall.png` | `_filter.png` with "ALL" (`action_variants.tagged`) | Apache-2.0 |
| `showsaved.png` | `_filter.png` with `readlater.png` (`action_variants.combined`) | Apache-2.0, MIT |
| `goprefix.png` | copied from `../social/icons/goprefix.png` (Material Symbols `more_horiz`, cropped) | Apache-2.0 |
| `feedly.png` | Simple Icons `feedly` (`../brand_marks.py`) | CC0-1.0 |
| `inoreader.png` | Simple Icons `inoreader` (`../brand_marks.py`) | CC0-1.0 |
