"""Map an application's shortcut LABEL to a keycap glyph, fuzzily.

The companion to ``tools/shortcut_probe.py``: the probe finds that Ctrl+S is
"Save"; this decides "Save" is drawn as a floppy disk.

Keyed on the label because AT-SPI on GTK exposes no icon name (attributes
are ``{'toolkit': 'gtk'}``, no Image interface).

EVERY CODEPOINT IS VERIFIED AGAINST THE SHIPPED FONTS: a glyph the keyboard
cannot draw renders blank. ``tests/services/shortcut_icons_test.py`` resolves
them through the same fonts as ``macro_look.load_render_fonts()``. Absent,
so replaced: U+21BA/U+21B6 (undo), U+2398/U+29C9 (copy) and most of
U+2190..U+21FF.

⚠️ FUZZY MATCHING DOES NOT SOLVE LOCALIZATION: "Speichern" never fuzzes to
"save". Translations come from `res/shortcut_lexicon/` (below); otherwise
the caller draws the label text.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

# Resident PolyKybd icons (gfx_icons.h, plane-16 PUA since firmware 1.0.0).
# Compiled into the firmware, so they render without any font pack.
ICON_UP, ICON_DOWN, ICON_LEFT, ICON_RIGHT = 0x100006, 0x100007, 0x100008, 0x100009

# concept -> (font-pack codepoint or None, catalog icon name, phrases).
#
# Two icon sources:
#   * the CODEPOINT draws from a `.plyf` bundle on the keyboard: offline, but
#     every glyph must be shipped in advance;
#   * the ICON NAME is fetched from the catalog on demand (icon_catalog.py).
# Prefer the codepoint when present and fall back to the name.
#
# Phrases are matched longest-first, so a compound ("save as") wins over the
# word it contains ("save").
LEXICON: dict[str, tuple[int | None, str, tuple[str, ...]]] = {
    # --- file ---------------------------------------------------------------
    "save":        (0x1F4BE, "save", ("save", "write", "store")),
    "save as":     (0x1F5AB, "save_as", ("save as", "save a copy", "save copy",
                                         "save all")),
    "open":        (0x1F4C2, "folder_open", ("open", "open file", "open recent",
                                             "load")),
    "new":         (0x1F5B9, "note_add", ("new", "new file", "new document",
                                          "new from template")),
    "print":       (0x2399,  "print", ("print", "print preview")),
    "reload":      (0x1F5D8, "refresh", ("reload", "refresh", "revert", "restore")),
    # --- edit ---------------------------------------------------------------
    "cut":         (0x2702,  "content_cut", ("cut",)),
    "copy":        (0x1F5D7, "content_copy", ("copy", "duplicate",
                                              "duplicate line")),
    "paste":       (0x1F4CB, "content_paste", ("paste", "paste special",
                                               "paste as column")),
    "undo":        (0x1F504, "undo", ("undo",)),
    "redo":        (0x1F503, "redo", ("redo", "repeat")),
    "delete":      (0x232B,  "delete", ("delete", "erase", "clear",
                                        "delete line")),
    "select all":  (0x2610,  "select_all", ("select all", "select")),
    # --- search -------------------------------------------------------------
    "find":        (0x1F50D, "search", ("find", "search", "incremental search",
                                        "highlight all")),
    "find next":   (0x1F50E, "find_in_page", ("find next", "find previous",
                                              "search next", "search again")),
    "replace":     (0x1F501, "find_replace", ("replace", "find and replace",
                                              "substitute")),
    "go to":       (0x1F4CD, "my_location", ("go to", "goto", "jump to",
                                             "go to line")),
    # --- view ---------------------------------------------------------------
    "fullscreen":  (0x1F5D6, "fullscreen", ("fullscreen", "full screen",
                                            "maximize", "maximise")),
    "minimize":    (0x1F5D5, "minimize", ("minimize", "minimise", "iconify")),
    # ⚠️ "hide" needs an entry: macOS apps put "Hide <AppName>" on Cmd+H, and
    # without it `derive_names` answered from the app name (Terminal drew a
    # terminal). The lexicon answers before derivation, so this
    # covers the whole "Hide ..." family.
    "hide":        (None,    "visibility_off", ("hide", "hide others",
                                                "hide all")),
    # ⚠️ "close window" is under `close`, not here: a window frame on Ctrl+W
    # cannot be told from "New Window" and disagreed with `close tab` /
    # `close document`.
    "window":      (0x1F5D4, "web_asset", ("window", "new window")),
    # U+1F5DA/DB are literally INCREASE/DECREASE FONT SIZE SYMBOL, so they serve
    # both the view-zoom and the text-size wording. Word spells them Grow/Shrink Font.
    "zoom in":     (0x1F5DA, "zoom_in", ("zoom in", "increase font", "larger",
                                         "bigger", "increase font size",
                                         "grow font", "larger font")),
    "zoom out":    (0x1F5DB, "zoom_out", ("zoom out", "decrease font", "smaller",
                                          "decrease font size", "shrink font",
                                          "smaller font")),
    # Ctrl+0 in GTK apps and browsers. Material has no "1:1" mark, so the
    # fallback is the magnifier with a reset arrow (`youtube_searched_for`).
    "zoom reset":  (None, "youtube_searched_for", ("zoom reset", "reset zoom",
                                                   "normal size", "actual size",
                                                   "original size", "reset size",
                                                   "default zoom", "restore zoom")),
    # --- navigation (the codepoints are RESIDENT -- no font pack needed) -----
    "up":          (ICON_UP,    "arrow_upward", ("up", "line up", "one line up",
                                                 "scroll up", "move up",
                                                 "previous line")),
    "down":        (ICON_DOWN,  "arrow_downward", ("down", "line down",
                                                   "one line down", "scroll down",
                                                   "move down", "next line")),
    "left":        (ICON_LEFT,  "arrow_back", ("left", "word left",
                                               "one word left", "back",
                                               "backward", "previous")),
    "right":       (ICON_RIGHT, "arrow_forward", ("right", "word right",
                                                  "one word right", "forward",
                                                  "next")),
    # --- misc ---------------------------------------------------------------
    "indent":      (0x2348,  "format_indent_increase", ("indent",
                                                        "increase indent")),
    "outdent":     (0x2347,  "format_indent_decrease", ("outdent", "unindent",
                                                        "decrease indent")),
    "settings":    (0x2699,  "settings", ("settings", "preferences", "options",
                                          "configure", "properties")),
    "help":        (0x2753,  "help", ("help", "about", "contents",
                                      "documentation", "keyboard shortcuts",
                                      # normalize() splits the apostrophe
                                      "what s this")),
    "close":       (0x1F5D9, "close", ("close", "cancel", "close tab",
                                       "close document", "close window")),
    "wrap text":   (None,    "wrap_text", ("wrap text", "word wrap",
                                           "line wrap", "soft wrap")),
    "quit":        (0x1F6AA, "logout", ("quit", "exit")),
    "bookmark":    (0x1F516, "bookmark", ("bookmark", "favorite", "favourite",
                                          "mark")),
    "lock":        (0x1F512, "lock", ("lock", "read only", "viewer mode")),
    "comment":     (0x0023,  "comment", ("comment", "uncomment",
                                         "toggle comment")),
    # --- text / document (Office wording) ------------------------------------
    "change case": (0x1F520, "match_case", ("change case", "to uppercase",
                                            "to lowercase", "to title case",
                                            "to opposite case",
                                            "to sentence case", "capitalize")),
    "paragraph":   (0x00B6,  "format_paragraph", ("paragraph",
                                                  "paragraph settings")),
    "alignment":   (0x2630,  "format_align_left", ("alignment", "align",
                                                   "align text")),
    "styles":      (0x1F3A8, "palette", ("styles", "cell styles", "style")),
    "share":       (0x1F517, "share", ("share", "link", "copy link")),
    "insert":      (0x271A,  "add", ("insert", "add", "insert row",
                                     "insert column")),
    # --- CATALOG-ONLY: no bundle glyph exists, and none is needed ------------
    # The shipped fonts have no bold, italic or paintbrush glyph; the catalog has.
    "bold":        (None, "format_bold", ("bold",)),
    "italic":      (None, "format_italic", ("italic",)),
    "underline":   (None, "format_underlined", ("underline", "underlined")),
    "superscript": (None, "superscript", ("superscript",)),
    "subscript":   (None, "subscript", ("subscript",)),
    "paint":       (None, "format_paint", ("format painter", "painter",
                                           "copy formatting")),
}

# Labels left to the TEXT fallback are listed with their reasons in
# res/shortcut_hints.yaml. Rule: a glyph gets an entry only when it beats the
# word, and only if it is drawable.

# --- the Fluent spelling of each concept ------------------------------------
#
# A separate dict: a concept with no entry here draws from Material.
#
# ⚠️ EXPLICIT, never derived: Fluent names differ (`undo` is `arrow_undo`,
# `close` is `dismiss`), and substring search finds false friends
# (`fireplace` for "replace"). Each name was checked at 36 px 1-bit.
#
# ⚠️ FIVE CONCEPTS ARE ABSENT on purpose; Fluent has them but they render worse
# at the shipped size:
#   copy / paste   Fluent's thin outlines merge into one shape at 36 px.
#   select all     Fluent draws a checkbox, which reads as "done".
#   subscript /    Fluent's thin crossing strokes read as scissors once
#   superscript    thresholded.
# Re-judge them by rendering, not by reading this list.
FLUENT_ICONS: dict[str, str] = {
    "alignment": "text_align_left", "bold": "text_bold", "bookmark": "bookmark",
    "change case": "text_change_case", "close": "dismiss", "comment": "comment",
    "cut": "cut", "delete": "delete", "down": "arrow_down", "find": "search",
    "find next": "search_square", "fullscreen": "full_screen_maximize",
    "go to": "location", "help": "question_circle",
    "indent": "text_indent_increase", "insert": "add", "italic": "text_italic",
    "hide": "eye_off",
    "left": "arrow_left", "lock": "lock_closed", "minimize": "arrow_minimize",
    "new": "document_add", "open": "folder_open",
    "outdent": "text_indent_decrease", "paint": "paint_brush",
    "paragraph": "text_paragraph", "print": "print", "quit": "sign_out",
    "redo": "arrow_redo", "reload": "arrow_sync", "replace": "arrow_swap",
    "right": "arrow_right", "save": "save", "save as": "save_edit",
    "settings": "settings", "share": "share", "styles": "color",
    "underline": "text_underline", "undo": "arrow_undo", "up": "arrow_up",
    "window": "window", "wrap text": "text_wrap", "zoom in": "zoom_in",
    "zoom out": "zoom_out", "zoom reset": "ratio_one_to_one",
}


def icon_for(concept: str) -> str:
    """The QUALIFIED catalog name for a concept — `fluent:copy`, `material:save`.

    Fluent first: hand-made templates use it, so generic and templated apps
    match. Material for what Fluent lacks and the five it loses (FLUENT_ICONS).

    Returns "" for a concept with no catalog icon (`plan_report` refuses it).
    """
    stem = FLUENT_ICONS.get(concept)
    if stem:
        return f"fluent:{stem}"
    entry = LEXICON.get(concept)
    material = entry[1] if entry else ""
    return f"material:{material}" if material else ""


# Longest phrase first so "save as" beats "save"; ties broken alphabetically so
# the table order cannot silently decide a match.
_PHRASES: list[tuple[str, str]] = sorted(
    ((phrase, concept) for concept, (_, _, phrases) in LEXICON.items()
     for phrase in phrases),
    key=lambda pc: (-len(pc[0].split()), -len(pc[0]), pc[0]),
)

# See the measurement in match(): the floor sits in the empty bin between real
# morphology (>= 0.875) and false friends (<= 0.762).
FUZZY_FLOOR = 0.85

# --- spelling folds ---------------------------------------------------------
#
# Rule-shaped variations (plural s, -our/-ise, "dialogue"/"dialog",
# "centre"/"center"). Folding and re-matching gives an EXACT hit, without the
# false positives of similarity scores ("edit" ~ "exit" at 0.75).
#
# ⚠️ A fold can break a word that already matched ("store" -> "stoer"), so
# folding runs AFTER the unfolded rules, never instead. Keep that ordering.
#
# ⚠️ Folds only PROBE the lexicon; wrong English ("four" -> "for") is harmless
# because it matches no entry.
_FOLDS = (
    (re.compile(r"our\b"), "or"),        # colour -> color, favourite -> favorite
    (re.compile(r"ise\b"), "ize"),       # maximise -> maximize
    (re.compile(r"isation\b"), "ization"),
    (re.compile(r"ue\b"), ""),           # dialogue -> dialog, catalogue -> catalog
    (re.compile(r"([^aeiou])re\b"), r"\1er"),   # centre -> center, metre -> meter
)

# Below this length a trailing "s" is more likely part of the word than a plural.
# "News" (4) must not fold to "new" and take the new-document icon; "Finds" (5) -> "find"
# is the case worth having.
_MIN_PLURAL_LEN = 5


def _fold_word(word: str) -> str:
    if len(word) >= _MIN_PLURAL_LEN and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for pattern, repl in _FOLDS:
        word = pattern.sub(repl, word)
    return word


def fold_spelling(text: str) -> str:
    """Canonicalise the small orthographic variants, word by word."""
    return " ".join(_fold_word(w) for w in text.split())


_STRIP_TRAILING = re.compile(r"(\.\.\.|…)\s*$")
# Full-width parentheses too: Chinese and Japanese menus write the mnemonic as
# "保存（S）" as often as "保存(S)".
_PARENTHETICAL = re.compile(r"\s*[(\uff08][^)\uff09]*[)\uff09]")
_NON_WORD = re.compile(r"[^\w\s]")
_SPACES = re.compile(r"\s+")


def normalize(label: str) -> str:
    """Reduce a menu label to comparable words.

    Removes mnemonic markers ('_' GTK, '&' Qt/Win32), a trailing ellipsis, a
    parenthetical, and alignment padding ('New      ').
    """
    # ⚠️ NFC, lower-case, then DROP the remaining combining marks, before
    # punctuation is removed: `_NON_WORD` treats a mark as punctuation and split
    # words ("İptal" -> "i ptal", "atrás" decomposed -> "atra s"). Precomposed
    # accents are kept. Labels and phrases go through the same steps.
    s = unicodedata.normalize("NFC", label).lower()
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("_", "").replace("&", "")
    s = _STRIP_TRAILING.sub("", s)
    s = _PARENTHETICAL.sub("", s)
    s = _NON_WORD.sub(" ", s)
    return _SPACES.sub(" ", s).strip()


# The lexicon folded like a label, so the comparison is symmetric ("Preference"
# meets "preferences"). Ordered like _PHRASES.
_FOLDED_PHRASES: list[tuple[str, str]] = sorted(
    ((fold_spelling(phrase), concept) for phrase, concept in _PHRASES),
    key=lambda pc: (-len(pc[0].split()), -len(pc[0]), pc[0]),
)


_HINTS_CACHE: dict[str, str] | None = None
SUPPRESS = "text"


def default_hints_path() -> str:
    import os
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "res", "shortcut_hints.yaml")


def load_hints(path: str | None = None) -> dict[str, str]:
    """The curated label -> glyph overrides, keyed on the NORMALIZED label.

    Cached (match() runs per shortcut per app). A missing or unparseable file
    gives {}: hints are optional.
    """
    global _HINTS_CACHE
    explicit = path is not None
    if not explicit and _HINTS_CACHE is not None:
        return _HINTS_CACHE
    out: dict[str, str] = {}
    try:
        import yaml
        with open(path or default_hints_path(), encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        for key, value in (raw.get("hints") or {}).items():
            out[normalize(str(key))] = str(value).strip()
    except Exception:
        out = {}
    if explicit:
        return out
    # ⚠️ Assign THEN return the global, like `_RENDER_SETTINGS_CACHE` and
    # `_LANG_FLAGS_CACHE`. CodeQL py/unused-global-variable flags the other form,
    # and "fixing" that disables the memo.
    _HINTS_CACHE = out
    return _HINTS_CACHE


# ---------------------------------------------------------------------------
# Labels in other languages
# ---------------------------------------------------------------------------
#
# `res/shortcut_lexicon/<lang>.yaml` lists, per language, the menu words for
# each LEXICON concept. Tried only AFTER every English rule fails.
#
# Every language is tried, not only the OS language (an English IDE on a
# German desktop). `tests/services/shortcut_lexicon_test.py` fails when one
# normalized phrase names two concepts in any two files.
#
# Four rules, weaker than their English counterparts:
#   exact    the whole label is a phrase                         0.95
#   phrase   a multi-word phrase appears as consecutive words    0.85
#   compact  a phrase in a script written without spaces (Chinese,
#            Japanese) appears as a SUBSTRING of the label       0.85
#   keyword  a one-word phrase is a word of the label            0.7
# The keyword rule skips Latin-script words shorter than _MIN_LATIN_KEYWORD
# (Vietnamese "in" = print would hit "Log In").

_LEXICON_CACHE: list[tuple[str, str, str]] | None = None
_MIN_LATIN_KEYWORD = 5

# Han and kana: scripts written without spaces between words.
_COMPACT_SCRIPT = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"^[a-z\u00c0-\u024f\u1e00-\u1eff\u0300-\u036f]+$")


def default_lexicon_dir() -> str:
    import os
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "res", "shortcut_lexicon")


def load_localized_lexicon(directory: str | None = None) -> list[tuple[str, str, str]]:
    """Every localized phrase as (normalized phrase, concept, language).

    Sorted longest first, like _PHRASES. Missing or unparseable files and
    concepts unknown to LEXICON are skipped (the test catches the latter).
    """
    global _LEXICON_CACHE
    explicit = directory is not None
    if not explicit and _LEXICON_CACHE is not None:
        return _LEXICON_CACHE
    import os
    out: list[tuple[str, str, str]] = []
    folder = directory or default_lexicon_dir()
    try:
        names = sorted(f for f in os.listdir(folder) if f.endswith(".yaml"))
    except OSError:
        names = []
    try:
        import yaml
    except ImportError:
        names = []
    for name in names:
        lang = name[:-len(".yaml")]
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                raw = yaml.safe_load(fh) or {}
        except Exception:
            continue
        for concept, phrases in (raw.get("concepts") or {}).items():
            if concept not in LEXICON or not isinstance(phrases, list):
                continue
            for phrase in phrases:
                text = normalize(str(phrase))
                if text:
                    out.append((text, concept, lang))
    out.sort(key=lambda pcl: (-len(pcl[0].split()), -len(pcl[0]), pcl[0], pcl[2]))
    if explicit:
        return out
    _LEXICON_CACHE = out
    return _LEXICON_CACHE


def _is_compact(phrase: str) -> bool:
    return " " not in phrase and bool(_COMPACT_SCRIPT.search(phrase))


def _keyword_allowed(word: str) -> bool:
    return not _LATIN.match(word) or len(word) >= _MIN_LATIN_KEYWORD


def _localized_rules(text: str, table=None) -> IconMatch | None:
    """The four localized rules described above, in that order."""
    table = load_localized_lexicon() if table is None else table
    if not table:
        return None
    for phrase, concept, _lang in table:
        if text == phrase:
            return _for(concept, 0.95, "localized exact")
    words = text.split()
    for phrase, concept, _lang in table:
        parts = phrase.split()
        if len(parts) > 1 and _contains_sequence(words, parts):
            return _for(concept, 0.85, "localized phrase")
    if _COMPACT_SCRIPT.search(text):
        for phrase, concept, _lang in table:
            if _is_compact(phrase) and len(phrase) >= 2 and phrase in text:
                return _for(concept, 0.85, "localized compact")
    positions: dict[str, int] = {}
    for index, word in enumerate(words):
        positions.setdefault(word, index)
    best_at, best_concept = None, None
    for phrase, concept, _lang in table:
        if " " in phrase or not _keyword_allowed(phrase):
            continue
        at = positions.get(phrase)
        if at is not None and (best_at is None or at < best_at):
            best_at, best_concept = at, concept
    if best_concept is not None:
        return _for(best_concept, 0.7, "localized keyword")
    return None


def resolve_hint(value: str) -> int | None:
    """A hint value to a font-pack codepoint, if it names one."""
    value = value.strip()
    if value == SUPPRESS or value.startswith(ICON_PREFIX):
        return None
    if value.upper().startswith("U+"):
        try:
            return int(value[2:], 16)
        except ValueError:
            return None
    entry = LEXICON.get(value)
    return entry[0] if entry else None


def resolve_hint_icon(value: str) -> str:
    """A hint value to a CATALOG icon name, if it names one.

    ``icon:<name>`` is explicit, so a typo'd concept name fails the test lint
    instead of being taken for a catalog icon.
    """
    value = value.strip()
    if value.startswith(ICON_PREFIX):
        return value[len(ICON_PREFIX):].strip()
    entry = LEXICON.get(value)
    return entry[1] if entry else ""


def hint_is_valid(value: str) -> bool:
    """Whether a hint file value names something -- the lint the tests apply."""
    value = value.strip()
    return (value == SUPPRESS or bool(resolve_hint_icon(value))
            or resolve_hint(value) is not None)


def suppressed(label: str, hints: dict[str, str] | None = None) -> bool:
    """True when a hint says this label should draw its text, deliberately.

    match() returns None for both "no icon found" and "no icon wanted"; only the
    first belongs in the review queue.
    """
    hints = load_hints() if hints is None else hints
    return hints.get(normalize(label), "").strip() == SUPPRESS


ICON_PREFIX = "icon:"


@dataclass(frozen=True)
class IconMatch:
    """A concept, and the two ways it can be drawn.

    `codepoint`: a glyph on the keyboard (None if none); `icon`: a catalog name
    to fetch. Prefer the codepoint (no network).
    """
    codepoint: int | None
    concept: str
    confidence: float
    rule: str
    icon: str = ""

    @property
    def char(self) -> str:
        return chr(self.codepoint) if self.codepoint is not None else ""


def match(label: str, min_confidence: float = 0.6, allow_fuzzy: bool = False,
          hints: dict[str, str] | None = None) -> IconMatch | None:
    """Best glyph for a label, or None when nothing clears `min_confidence`.

    Rules are tried in descending confidence; the confidence tells the caller
    whether to draw the icon (1.0) or the label text (0.62).
    """
    text = normalize(label)
    if not text:
        return None

    # 0. A curated hint always wins -- it exists precisely because the rules got
    #    this label wrong or missed it, so letting a rule override it would make
    #    the review loop unable to correct anything.
    hint = (load_hints() if hints is None else hints).get(text)
    if hint is not None:
        if hint.strip() == SUPPRESS:
            return None
        cp, icon = resolve_hint(hint), resolve_hint_icon(hint)
        if cp is None and not icon:
            return None                      # unknown value; the lint catches it
        return IconMatch(cp, hint, 1.0, "hint", icon)

    # 1-3. Exact phrase, contained phrase, then a single distinctive word.
    hit = _literal_rules(text)
    if hit is not None:
        return hit

    # 4. The same three rules again over the spelling-folded label, so a plural s
    #    or a British -our/-ise still lands on an EXACT entry rather than needing a
    #    similarity score. Deterministic, hence the high confidence.
    folded = fold_spelling(text)
    hit = _literal_rules(folded, _FOLDED_PHRASES)
    if hit is not None:
        return IconMatch(hit.codepoint, hit.concept,
                         0.95 if hit.rule == "exact" else 0.85, "spelling",
                         hit.icon)

    # 5. Labels in other languages, only once every English rule has failed --
    #    see the "Labels in other languages" section.
    hit = _localized_rules(text)
    if hit is not None:
        return hit

    words = set(text.split())

    # 6. Fuzzy, for MORPHOLOGY only ("preference"/"preferences"). Single-word
    #    labels vs single-word phrases only: across words it gave confident
    #    nonsense ("Autosave Document" ~ "close document" 0.774).
    #
    #    FUZZY_FLOOR is MEASURED: real pairs and false friends separate:
    #      morphology     preference/preferences .952, favourite/favorite .941,
    #                     setting/settings .933, colour/color .909,
    #                     maximise/maximize .875
    #      false friends  document/documentation .762, edit/exit .750,
    #                     save/safe .750, find/fine .750, case/close .667
    #    Nothing lands in 0.762..0.875. A new word inside that gap means the floor
    #    must be RE-DERIVED from data, not nudged.
    if not allow_fuzzy or len(words) != 1:
        return None
    best, best_ratio, best_concept = None, 0.0, ""
    for phrase, concept in _PHRASES:
        if " " in phrase:
            continue
        # The plural guard kept this short "s"; fuzzy must not undo it ("news" scores
        # 0.857 against "new").
        if (len(text) < _MIN_PLURAL_LEN and text.endswith("s")
                and text[:-1] == phrase):
            continue
        ratio = difflib.SequenceMatcher(None, text, phrase).ratio()
        if ratio > best_ratio:
            best, best_ratio, best_concept = phrase, ratio, concept
    if best is not None and best_ratio >= max(min_confidence, FUZZY_FLOOR):
        return _for(best_concept, round(best_ratio, 3), "fuzzy")
    return None


def _for(concept: str, confidence: float, rule: str) -> IconMatch:
    codepoint, icon, _ = LEXICON[concept]
    return IconMatch(codepoint, concept, confidence, rule, icon)


def _literal_rules(text: str, table=None) -> IconMatch | None:
    """Exact phrase, then contained phrase, then single keyword -- no scoring."""
    table = _PHRASES if table is None else table
    for phrase, concept in table:
        if text == phrase:
            return _for(concept, 1.0, "exact")
    for phrase, concept in table:
        parts = phrase.split()
        if len(parts) > 1 and _contains_sequence(text.split(), parts):
            return _for(concept, 0.9, "phrase")
    # ⚠️ The EARLIEST matching word in the label wins, not the first phrase in the
    # table: labels lead with the verb, so "Hide App Store" is a hide, not a save
    # ("store" sorts first by length). Two different one-word phrases cannot share
    # a position, so there is no tie.
    positions: dict[str, int] = {}
    for index, word in enumerate(text.split()):
        positions.setdefault(word, index)
    best_at, best_concept = None, None
    for phrase, concept in table:
        if " " in phrase:
            continue
        at = positions.get(phrase)
        if at is not None and (best_at is None or at < best_at):
            best_at, best_concept = at, concept
    if best_concept is not None:
        return _for(best_concept, 0.75, "keyword")
    return None


def _contains_sequence(haystack: list[str], needle: list[str]) -> bool:
    """True when `needle` appears as consecutive whole words in `haystack`."""
    n = len(needle)
    return any(haystack[i:i + n] == needle for i in range(len(haystack) - n + 1))


# ---------------------------------------------------------------------------
# Derived names: the no-config fall-back for a label the lexicon has never seen
# ---------------------------------------------------------------------------
#
# ⚠️ A FALL-BACK, not a replacement. Over 46 real labels the lexicon resolves
# 41 and derivation 46, but the lexicon is the precision layer: for "Add Layer"
# derivation answers `add`, a true but worse keycap. A wrong icon is worse
# than none.
#
# ⚠️ NOTHING HERE VALIDATES A NAME: the caller keeps the first candidate the
# fetched codepoint table carries (as `app_icons.candidates()` relies on the
# catalog's 404).

# Material Symbols hides many names behind a category prefix (`copy` is
# `content_copy`, `bold` is `format_bold`). These prefixes took direct lookups
# from 16 to 33 of the 46 labels.
NAME_PREFIXES = ("", "content_", "format_", "file_", "text_")

# ⚠️ A QUOTED run in a menu label is the user's OBJECT (macOS: `Quick Look
# "Chess"`), so it is removed before deriving. Only DOUBLE
# quotes, curly or straight: the curly single quote is macOS's apostrophe.
_QUOTED_OBJECT = re.compile(r'[\u201c"][^\u201c\u201d"]{0,80}[\u201d"]')

# Words that carry no icon of their own, dropped before the join ("Toggle":
# the icon belongs to what is toggled).
# ⚠️ "hide" must NOT be added back: a LEXICON concept is not filler, and
# dropping it made `derive_names("Hide Terminal")` answer `terminal`.
FILLER_WORDS = frozenset((
    "this", "page", "the", "a", "as", "to", "toggle", "show", "all",
))

# Where the catalog's word is simply a different word. Each target was checked
# against the shipped codepoint table rather than assumed -- these are the 13
# that closed the gap from 33 to 46.
NAME_SYNONYMS = {
    "find": "search",
    "replace": "find_replace",
    "quit": "logout",
    "preferences": "settings",
    "reload": "refresh",
    "duplicate": "content_copy",
    "rotate": "rotate_right",
    "import": "file_download",
    "about": "info",
    "underline": "format_underlined",
    "split": "splitscreen",
    "sidebar": "side_navigation",
    "next": "navigate_next",
    # From a Kate harvest on Plasma. Word-level, so each covers a
    # family ("Previous Document", "Previous Item"). Each target was rendered at
    # keycap size.
    "previous": "navigate_before",       # the mirror of `next`
    "sidebars": "side_navigation",       # "Show Sidebars" -- the plural missed
    "lookup": "search",
    "shrink": "compress",                # pairs with `expand` ("Expand Selection")
    "menubar": "menu",
    "handbook": "menu_book",             # KDE's "<App> Handbook" on F1
    "manual": "menu_book",
    "fix": "auto_fix_high",              # "Quick Fix": the wand
    "terminal": "terminal",              # "Focus/Defocus Terminal Panel"
    "rename": "drive_file_rename_outline",  # Material has no plain `rename`
    "configure": "settings",             # KDE's "Configure <App>..."
}


def app_words(app: str | None) -> frozenset:
    """The words of the focused application's own name.

    ⚠️ A derivation must never answer with one: the ESC mark already shows the
    app, and macOS's "Hide <AppName>" would make Terminal draw a terminal.
    """
    return frozenset(w for w in normalize(app or "").split() if w)


def derive_names(label: str, app: str | None = None) -> list[str]:
    """Candidate Material Symbols names for `label`, best guess first.

    Most specific first: the whole label, the label without filler, synonyms,
    then a single head or tail word (most generic, so last).

    Candidates naming `app` are dropped (see `app_words`), which lets the tail
    stay unconditional (`Show Previous Tab` keeps `tab`).
    """
    label = _QUOTED_OBJECT.sub(" ", label)
    words = [w for w in normalize(label).split() if w]
    if not words:
        return []
    out: list[str] = []

    def add(name):
        if name and name not in out:
            out.append(name)

    kept = [w for w in words if w not in FILLER_WORDS] or words
    for group in (words, kept):
        joined = "_".join(group)
        for prefix in NAME_PREFIXES:
            add(prefix + joined)
    add("".join(kept))                      # findnext, fullscreen
    for word in kept:
        if word in NAME_SYNONYMS:
            add(NAME_SYNONYMS[word])
    for prefix in NAME_PREFIXES:
        add(prefix + kept[0])
    if len(kept) > 1:
        for prefix in NAME_PREFIXES:
            add(prefix + kept[-1])
    # ⚠️ Filtered at the END, so prefixed forms of the app's name
    # (`content_terminal`) go too. The head comes before the tail, so ordinary
    # labels lose nothing.
    blocked = app_words(app)
    if blocked:
        out = [n for n in out
               if not any(n == prefix + word
                          for prefix in NAME_PREFIXES for word in blocked)]
    return out
