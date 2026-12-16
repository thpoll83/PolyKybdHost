# Wikipedia overlay: sources and licences

Three specs, all written by `gen_specs.py` from one table:

| spec | output | modifier | browsers |
|---|---|---|---|
| `wikipedia.yaml` | `wikipedia_template*` | Alt (Alt+Shift for E and F) | Chrome, Edge and other Chromium browsers on Windows and Linux |
| `wikipedia_firefox.yaml` | `wikipedia_firefox_template*` | Alt+Shift | Firefox on Windows and Linux |
| `wikipedia_mac.yaml` | `wikipedia_template_mac*` | Ctrl+Option (Ctrl+Alt) | every browser on macOS |

All the drawn chords have two modifiers or Alt alone, so Alt is on the primary
PNG (G channel) and Alt+Shift and Ctrl+Alt are on the combo PNG (B and G).

## Shortcuts

Wikipedia's keys are MediaWiki access keys: the HTML `accesskey` attribute on
links and buttons. The letter is a MediaWiki message, `accesskey-<element id>`.

- **Letters.** MediaWiki core, commit
  `3fa4b90544da4199bf3b821651fc15becbb378aa` (master on 2026-12-15):
  <https://raw.githubusercontent.com/wikimedia/mediawiki/3fa4b90544da4199bf3b821651fc15becbb378aa/languages/i18n/nontranslatable/en.json>.
  At this commit the `accesskey-*` messages are no longer in
  `languages/i18n/en.json` (0 matches) but in `languages/i18n/nontranslatable/`,
  which has only `en.json` and `qqq.json`. `languages/i18n/de.json`, `fr.json`,
  `es.json`, `ja.json`, `ru.json` and `it.json` at the same commit have no
  `accesskey-*` key either, so core gives every language the English letters.
- **Live values per edition.** A wiki can still override a message locally
  (`MediaWiki:Accesskey-…`), and extensions add their own (VisualEditor
  `ca-ve-edit` V, Wikibase `t-wikibase` G). The effective values were read on
  2026-12-15 from each edition's API:
  `https://<lang>.wikipedia.org/w/api.php?action=query&meta=allmessages&amprefix=accesskey-&amlang=<lang>&format=json&formatversion=2`
  for en, de, fr, es, ja, ru and it. All seven return the same 96 messages with
  the same letters, except two:
  - `accesskey-pt-watchlist` is `L` on en and `l` elsewhere. Browsers match an
    access key without case, so it is the same key (not tested in a browser).
  - `accesskey-move` (the submit button of Special:MovePage) is `m` on en and
    `s` elsewhere. It is not drawn.
  So the English set is correct on all seven editions.
- **Modifiers.** MDN, "accesskey" global attribute:
  <https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Global_attributes/accesskey>,
  and MediaWiki's own label code, which picks the modifier it shows in tooltips:
  <https://raw.githubusercontent.com/wikimedia/mediawiki/3fa4b90544da4199bf3b821651fc15becbb378aa/resources/src/mediawiki.util/jquery.accessKeyLabel.js>
  (Chromium Windows/Linux `alt`, Firefox Windows/Linux `alt-shift`, Chromium,
  Firefox and Safari on macOS `ctrl-option`).

### Keys the browser takes first

- **Chromium, Windows and Linux: Alt+E and Alt+F** open the browser menu and
  **Alt+D** focuses the address bar. For these letters Chromium triggers the
  access key on Alt+Shift instead, and Alt+Shift works ONLY for a letter that
  collides (comment in `jquery.accessKeyLabel.js`). So `wikipedia.yaml` draws
  Search (F) and Edit source (E) on Alt+Shift. D (delete) is admin-only and not
  drawn.
- **Firefox, Windows and Linux:** Firefox has no Alt+Shift+letter keys of its
  own. On Windows, Alt+Shift alone switches the input language, but only when
  it is released without another key, so Alt+Shift+letter is not affected.
- **macOS:** Ctrl+Option is the VoiceOver modifier. With VoiceOver on,
  VoiceOver takes the chords first.

### Keys with two meanings

The overlay shows one icon per chord, and three letters change meaning with the
page. The label names both:

- **P**: Show preview in the source editor (`accesskey-preview`), Printable
  version on an article (`accesskey-t-print`). The icon is the preview eye.
- **V**: Edit with VisualEditor on an article (`accesskey-ca-ve-edit`), Show
  changes in the source editor (`accesskey-diff`), Compare selected revisions on
  a history page. The icon is the edit pencil.
- **S**: Publish changes in the editor; the submit button of several special
  pages (upload, export, preferences). The icon is the save disk.

### Left out

- Admin-only keys: D (delete, undelete) and = (protect, unprotect).
- Symbol keys whose character needs Shift on most layouts: + (add a new section
  on a talk page) and ) (WikiEditor live preview).
- Messages that are empty on Wikipedia (no key): log out, preferences,
  permanent link, page information, the feeds.
- The second meanings of a letter listed above, and the special-page submit
  buttons on S.
- The keyboard shortcuts of VisualEditor and of the source editor toolbar
  (Ctrl+B, Ctrl+K, …): they are not access keys and act only inside the editor
  text.

## Icons

| File(s) | Source | Licence |
|---|---|---|
| all 25 key icons (`search.png` … `summary.png`, see `fetch_icons.py`) | [Microsoft Fluent UI System Icons](https://github.com/microsoft/fluentui-system-icons), commit pinned in `../icon_fetch.py` | MIT |
| `wikipedia.png` (ESC program mark) | a serif "W" (DejaVu Serif Bold) in a 2 px frame, drawn 1:1 at 37x32 by `../rect_mark.py` | Bitstream Vera licence (font); drawing is this repository's |

The Wikipedia logo (the puzzle globe and the Wikipedia "W" wordmark) is a
registered trademark of the Wikimedia Foundation under its Trademark Policy
(<https://foundation.wikimedia.org/wiki/Policy:Trademark_policy>). The use of
the logo images on a third-party keyboard product is not clearly covered by the
policy's free uses, so the mark is a plain letter in a frame and not the logo.
