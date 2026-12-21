"""Tests for the label -> keycap glyph lexicon.

test_every_codepoint_resolves is the key one: a glyph the keyboard cannot
draw renders as an unexplained blank keycap.
"""

import unittest

from polyhost.services import icon_catalog
from polyhost.services import shortcut_icons as si


def _fonts():
    """The union macro_look builds: resident headers where available, plus packs."""
    from polyhost.services import macro_look as ml
    return ml.load_render_fonts()


class NormalizeTest(unittest.TestCase):
    def test_strips_what_real_toolkits_emit(self):
        # Every one of these is a real label shape, not an invented one.
        self.assertEqual(si.normalize("New      "), "new")          # mousepad padding
        self.assertEqual(si.normalize("Save As..."), "save as")
        self.assertEqual(si.normalize("Find and Replace…"), "find and replace")
        self.assertEqual(si.normalize("_Open"), "open")             # GTK mnemonic
        self.assertEqual(si.normalize("&Save"), "save")             # Qt/Win32 mnemonic
        self.assertEqual(si.normalize("Zoom In (150%)"), "zoom in")

    def test_empty_label_is_empty(self):
        self.assertEqual(si.normalize("   ...  "), "")


class MatchTest(unittest.TestCase):
    def test_exact_phrase(self):
        m = si.match("Save")
        self.assertEqual((m.concept, m.rule, m.confidence), ("save", "exact", 1.0))

    def test_longer_phrase_beats_the_word_it_contains(self):
        # "Save As" must not resolve to the floppy for plain "save".
        self.assertEqual(si.match("Save As...").concept, "save as")
        self.assertEqual(si.match("Save").concept, "save")
        self.assertNotEqual(si.match("Save As...").codepoint,
                            si.match("Save").codepoint)

    def test_phrase_inside_a_longer_label(self):
        m = si.match("Find Next Occurrence")
        self.assertEqual(m.concept, "find next")
        self.assertEqual(m.rule, "phrase")

    def test_keyword_inside_a_label(self):
        m = si.match("Quick Save")
        self.assertEqual((m.concept, m.rule), ("save", "keyword"))

    def test_multi_word_labels_do_not_fuzzy_match(self):
        """Fuzzy matching is limited to single words: "Autosave Document" scored
        0.774 against "close document"."""
        self.assertIsNone(si.match("Autosave Document"))

    def test_spelling_folds_are_exact_not_fuzzy(self):
        """Plural s, British -our/-ise and singular/plural resolve by rule (the
        "spelling" rule), not by a similarity score."""
        for label, concept in (("Saves", "save"), ("Bookmarks", "bookmark"),
                               ("Favourites", "bookmark"), ("Option", "settings"),
                               ("Setting", "settings"), ("Preference", "settings")):
            m = si.match(label)
            self.assertIsNotNone(m, label)
            self.assertEqual(m.concept, concept, label)
            self.assertIn(m.rule, ("exact", "spelling"), label)

    def test_folding_is_symmetric(self):
        """Both the label and the table are folded, or the rules work in one
        direction only."""
        self.assertEqual(si.fold_spelling("preferences"),
                         si.fold_spelling("preference"))
        self.assertIsNotNone(si.match("Preference"))

    def test_folds_do_not_collide_two_concepts(self):
        """No two lexicon phrases may fold to the same string."""
        seen: dict[str, str] = {}
        for phrase, concept in si._FOLDED_PHRASES:
            if phrase in seen:
                self.assertEqual(seen[phrase], concept,
                                 f"{phrase!r} folds from two concepts")
            seen[phrase] = concept

    def test_short_words_keep_their_trailing_s(self):
        """"News" must not fold to "new" and take the new-document icon."""
        self.assertEqual(si.fold_spelling("news"), "news")
        self.assertIsNone(si.match("News"))

    def test_translation_is_not_reachable_by_any_english_rule(self):
        # Only the localized phrase files bridge a translation
        # (shortcut_lexicon_test.py); without them these stay unmatched.
        saved = si._LEXICON_CACHE
        si._LEXICON_CACHE = []
        try:
            for foreign in ("Speichern", "Enregistrer", "Guardar", "Salva"):
                self.assertIsNone(si.match(foreign, allow_fuzzy=True),
                                  f"{foreign} should not match")
        finally:
            si._LEXICON_CACHE = saved

    def test_unknown_label_returns_none(self):
        # "To Opposite Case" used to live here; the change-case concept closed it.
        self.assertIsNone(si.match("Transpose"))
        self.assertIsNone(si.match("Sensitivity"))
        self.assertIsNone(si.match(""))

    def test_confidence_is_ordered_by_rule(self):
        self.assertGreater(si.match("Save").confidence,
                           si.match("Quick Save").confidence)

    def test_the_fuzzy_floor_sits_in_a_measured_gap(self):
        """FUZZY_FLOOR must keep real morphology and reject near-miss words.

        Re-derives the separation, so a new word inside the gap fails here. Both
        false-friend pairs were real mousepad menu labels.
        """
        import difflib
        ratio = lambda a, b: difflib.SequenceMatcher(None, a, b).ratio()
        morphology = [("preference", "preferences"), ("maximise", "maximize"),
                      ("favourite", "favorite"), ("setting", "settings")]
        false_friends = [("edit", "exit"), ("document", "documentation"),
                         ("save", "safe"), ("find", "fine")]
        for a, b in morphology:
            self.assertGreaterEqual(ratio(a, b), si.FUZZY_FLOOR, f"{a}~{b}")
        for a, b in false_friends:
            self.assertLess(ratio(a, b), si.FUZZY_FLOOR, f"{a}~{b}")

    def test_short_near_miss_words_do_not_match(self):
        # The two that shipped wrong at the old 0.72 floor, plus News (0.857).
        # `hints={}`: the shipped hints answer "Edit", which would hide a lowered floor.
        for label in ("Edit", "Document", "News"):
            self.assertIsNone(si.match(label, hints={}), label)
            self.assertIsNone(si.match(label, hints={}, allow_fuzzy=True), label)

    def test_fuzzy_is_opt_in(self):
        """Off by default: it gave 0 correct and 3 wrong matches; the spelling folds
        cover its old cases."""
        self.assertIsNone(si.match("Maximiz", allow_fuzzy=False))
        self.assertIsNotNone(si.match("Maximiz", allow_fuzzy=True))
        self.assertIsNone(si.match("Maximiz", min_confidence=0.99, allow_fuzzy=True))


class HintTest(unittest.TestCase):
    def test_a_hint_beats_every_rule(self):
        hints = {"save": "quit"}
        self.assertEqual(si.match("Save").concept, "save")          # rule
        m = si.match("Save", hints=hints)
        self.assertEqual((m.concept, m.rule, m.confidence), ("quit", "hint", 1.0))

    def test_text_hint_suppresses_without_looking_like_a_miss(self):
        """suppressed() separates a label decided as text from an unknown one; only
        the unknown belongs in the review queue."""
        self.assertIsNone(si.match("System"))
        self.assertTrue(si.suppressed("System"))
        self.assertIsNone(si.match("Transpose"))
        self.assertFalse(si.suppressed("Transpose"))

    def test_hint_accepts_a_literal_codepoint(self):
        m = si.match("Whatever", hints={"whatever": "U+1F4BE"})
        self.assertEqual(m.codepoint, 0x1F4BE)

    def test_hints_are_matched_on_the_normalized_label(self):
        for spelling in ("System", "&System", "  system  ", "System..."):
            self.assertTrue(si.suppressed(spelling), spelling)

    def test_a_missing_hints_file_is_not_fatal(self):
        self.assertEqual(si.load_hints("/nonexistent/shortcut_hints.yaml"), {})

    def test_the_shipped_hints_file_is_valid(self):
        """Lint the data file: `resolve_hint` returns None for an unknown concept as
        for `text`, so a typo would silently suppress the label."""
        hints = si.load_hints()
        self.assertTrue(hints, "shipped hints file failed to load")
        for key, value in hints.items():
            self.assertEqual(key, si.normalize(key),
                             f"hint key {key!r} is not in normalized form")
            self.assertTrue(
                si.hint_is_valid(value),
                f"hint {key!r} -> {value!r} is not 'text', a known concept, a "
                f"parseable U+XXXX codepoint, or an icon:<name>")

    def test_every_menu_bar_TITLE_draws_something(self):
        """A desktop menu bar arrives as six shortcuts, and every one must draw (a
        7-Zip log showed Edit did not resolve)."""
        for label in ("File", "Edit", "View", "Favorites", "Tools", "Help"):
            with self.subTest(label=label):
                self.assertIsNotNone(si.match(label),
                                     f"{label} is a menu-bar title with no icon")

    def test_a_menu_TITLE_hint_does_not_reach_a_longer_label(self):
        """A hint answers one label exactly: "Tools", not "Developer Tools" or
        "Tool". Mnemonic markers and trailing ellipses normalise away."""
        self.assertIsNotNone(si.match("&Tools..."))
        for label in ("Developer Tools", "Tool", "Editor", "Edit Mode"):
            with self.subTest(label=label):
                self.assertIsNone(si.match(label), label)


class CatalogIconTest(unittest.TestCase):
    def test_every_concept_names_a_catalog_icon(self):
        """A concept without an icon name can only draw from a bundle, which the
        on-demand catalog path cannot serve."""
        for concept, (_, icon, _) in si.LEXICON.items():
            self.assertTrue(icon, f"{concept} has no catalog icon name")
            self.assertRegex(icon, r"^[a-z0-9_]+$", concept)

    def test_the_formerly_impossible_concepts_are_catalog_only(self):
        """Bold and friends resolve without a codepoint: the shipped fonts have no
        such glyph and they come from the catalog."""
        for label, icon in (("Bold", "format_bold"), ("Italic", "format_italic"),
                            ("Underline", "format_underlined"),
                            ("Superscript", "superscript"),
                            ("Subscript", "subscript"),
                            ("Format Painter", "format_paint")):
            m = si.match(label)
            self.assertIsNotNone(m, label)
            self.assertEqual(m.icon, icon, label)
            self.assertIsNone(m.codepoint, label)

    def test_a_hint_can_name_a_catalog_icon(self):
        m = si.match("Whatever", hints={"whatever": "icon:rocket_launch"})
        self.assertEqual(m.icon, "rocket_launch")
        self.assertIsNone(m.codepoint)

    def test_the_lint_accepts_icon_values_and_rejects_typos(self):
        """`icon:` is explicit so a misspelled concept still fails the lint."""
        self.assertTrue(si.hint_is_valid("icon:rocket_launch"))
        self.assertTrue(si.hint_is_valid("save"))
        self.assertTrue(si.hint_is_valid("U+1F4BE"))
        self.assertTrue(si.hint_is_valid("text"))
        self.assertFalse(si.hint_is_valid("saev"))

    def test_char_is_empty_without_a_codepoint(self):
        self.assertEqual(si.match("Bold").char, "")
        self.assertEqual(si.match("Save").char, chr(0x1F4BE))


class GlyphAvailabilityTest(unittest.TestCase):
    def test_every_codepoint_resolves(self):
        """No lexicon entry may name a glyph the keyboard cannot draw."""
        from polyhost.services import macro_look as ml
        fonts, source = _fonts()
        if not fonts:
            self.skipTest("no fonts available")
        if source != "headers":
            # The shipped .plyf bundles are the pack half only, so resident glyphs read as
            # absent; hand-listed exemptions went stale. Needs a qmk_firmware checkout and
            # Pillow (tools/gfx_font parses the committed headers).
            self.skipTest("headers unavailable (need a qmk_firmware checkout + "
                          "Pillow); a packs-only load cannot see resident glyphs")
        missing = []
        # A catalog-only concept has no bundle glyph by design; nothing to check.
        targets = [(c, cp) for c, (cp, _, _) in si.LEXICON.items() if cp is not None]
        for key, value in si.load_hints().items():
            cp = si.resolve_hint(value)
            if cp is not None:
                targets.append((f"hint:{key}", cp))
        for concept, cp in sorted(targets):
            if ml.find_glyph(fonts, cp) is None:
                missing.append(f"{concept} U+{cp:04X}")
        self.assertEqual(missing, [], f"unrenderable glyphs ({source}): {missing}")


class FluentPreferenceTest(unittest.TestCase):
    """Which catalog draws a concept, and why absence is the mechanism."""

    def test_a_concept_WITH_a_fluent_name_resolves_to_FACES_zero(self):
        # ⚠️ Tied to FACES rather than the literal "fluent", or that constant
        # is decorative: it declares the preference order and nothing reads it.
        for concept in ("save", "undo", "close"):
            with self.subTest(concept):
                face, _ = icon_catalog.split_face(si.icon_for(concept))
                self.assertEqual(face, icon_catalog.FACES[0])

    def test_a_concept_WITHOUT_one_falls_back_to_material(self):
        """Absence from FLUENT_ICONS IS the fall-back, so there is no second
        rule to keep in step with the first."""
        for concept in ("copy", "paste", "select all"):
            with self.subTest(concept):
                self.assertTrue(si.icon_for(concept).startswith(
                    icon_catalog.MATERIAL + ":"))

    def test_the_material_fallback_names_the_LEXICON_spelling(self):
        self.assertEqual(si.icon_for("copy"),
                         f"{icon_catalog.MATERIAL}:{si.LEXICON['copy'][1]}")

    def test_an_unknown_concept_resolves_to_NOTHING_not_a_bare_face(self):
        # `plan_report` tests this for falsiness; "fluent:" would be truthy and
        # would render `.notdef`, a filled box that wipes the legend.
        self.assertEqual(si.icon_for("no-such-concept"), "")

    def test_every_fluent_name_belongs_to_a_REAL_concept(self):
        """A typo'd key is silently inert — the concept keeps drawing Material
        and nothing reports it."""
        self.assertEqual(sorted(set(si.FLUENT_ICONS) - set(si.LEXICON)), [])

    def test_the_five_MATERIAL_OVERRIDES_are_deliberate_and_named(self):
        """⚠️ Pinned so a bulk edit cannot hand them to Fluent: each lost the 36 px
        1-bit render (reasons on FLUENT_ICONS). Re-render before changing it."""
        self.assertEqual(sorted(set(si.LEXICON) - set(si.FLUENT_ICONS)),
                         ["copy", "paste", "select all", "subscript",
                          "superscript"])




class CloseFamilyTest(unittest.TestCase):
    """⚠️ "Close Window" must draw an X like "Close Tab": it resolved to
    `window`, on Ctrl+W, and looked like "New Window"."""

    def test_every_CLOSE_something_label_draws_the_close_icon(self):
        for label in ("Close", "Close Tab", "Close Document", "Close Window"):
            with self.subTest(label=label):
                hit = si.match(label, allow_fuzzy=True)
                self.assertIsNotNone(hit, label)
                self.assertEqual(hit.concept, "close", label)

    def test_a_window_label_that_is_NOT_a_close_still_draws_a_window(self):
        for label in ("Window", "New Window"):
            with self.subTest(label=label):
                self.assertEqual(si.match(label, allow_fuzzy=True).concept, "window")

    def test_word_wrap_is_a_CATALOG_ONLY_concept(self):
        """No font-pack glyph exists for it and none will without a bundle
        reship — which is the wall the catalog route was added to remove."""
        hit = si.match("Word Wrap", allow_fuzzy=True)
        self.assertEqual(hit.concept, "wrap text")
        self.assertIsNone(hit.codepoint)
        self.assertEqual(hit.icon, "wrap_text")


class HideIsTheVerbNotTheApp(unittest.TestCase):
    """⚠️ Every macOS app puts "Hide <AppName>" on Cmd+H.

    With no `hide` concept the tail word, the app name, was drawn (Terminal drew
    a terminal), repeating the ESC mark on a key that means the verb.
    """

    def test_hide_APPNAME_resolves_to_hide_on_every_app_that_regressed(self):
        for label in ("Hide Terminal", "Hide Notes", "Hide Chess",
                      "Hide Maps", "Hide Photos", "Hide Finder",
                      "Hide Freeform", "Hide Safari"):
            hit = si.match(label, allow_fuzzy=True)
            self.assertIsNotNone(hit, label)
            self.assertEqual(hit.concept, "hide", label)

    def test_the_TAIL_WORD_no_longer_answers_for_these_labels(self):
        """`derive_names` drops every candidate naming the focused app (see
        `app_words`), so the tail word no longer answers with the app name."""
        known = {"terminal", "notes", "chess"}
        for label, app in (("Hide Terminal", "Terminal"),
                           ("Hide Notes", "Notes"),
                           ("Hide Chess", "Chess")):
            derived = next((n for n in si.derive_names(label, app)
                            if n in known), None)
            self.assertIsNone(derived, label)
            self.assertEqual(si.match(label, allow_fuzzy=True).concept, "hide")

    def test_it_also_rescues_the_ones_that_drew_NOTHING(self):
        """Hide Others and friends matched no concept at all before."""
        for label in ("Hide Others", "Hide Folders", "Hide Downloads",
                      "Hide Alternative Screen"):
            hit = si.match(label, allow_fuzzy=True)
            self.assertIsNotNone(hit, label)
            self.assertEqual(hit.concept, "hide", label)

    def test_HIDDEN_is_not_hide(self):
        """⚠️ The phrase is the word "hide". "Show Hidden Files" REVEALS, so a
        substring rule would put an eye-with-a-slash on its exact opposite."""
        self.assertNotEqual(
            getattr(si.match("Show Hidden Files", allow_fuzzy=True), "concept", None),
            "hide")

    def test_both_faces_carry_the_icon(self):
        face, name = icon_catalog.split_face(si.icon_for("hide"))
        self.assertEqual(face, icon_catalog.FLUENT)
        self.assertEqual(name, "eye_off")
        self.assertEqual(si.LEXICON["hide"][1], "visibility_off")


class TheKeywordRuleTakesTheLEADINGWord(unittest.TestCase):
    """⚠️ Among several one-word phrases in one label, the earliest is used.

    The verb leads a menu label; longest-first made "Hide App Store" match
    `store` -> SAVE.
    """

    def test_hide_app_store_is_a_HIDE_and_not_a_SAVE(self):
        self.assertEqual(si.match("Hide App Store", allow_fuzzy=True).concept,
                         "hide")

    def test_both_words_really_are_phrases_so_the_test_pins_a_CHOICE(self):
        """⚠️ Guards the premise: if "store" stops being a phrase, the test above
        tests nothing."""
        singles = {phrase: concept for phrase, concept in si._PHRASES
                   if " " not in phrase}
        self.assertEqual(singles.get("store"), "save")
        self.assertEqual(singles.get("hide"), "hide")

    def test_the_trailing_word_still_answers_when_it_is_the_ONLY_match(self):
        """The rule reorders; it does not narrow. A label whose only lexicon
        word is at the end resolves exactly as before."""
        self.assertEqual(si.match("Page Down", allow_fuzzy=True).concept,
                         si.match("Down", allow_fuzzy=True).concept)


class ADerivationMustNotNameTheAppOrTheFile(unittest.TestCase):
    """⚠️ The "Hide <AppName>" fix: the planner is told which app is focused.

    The ESC mark already shows that app, so a key repeating it says nothing.
    Earlier attempts cost distinct icons (`Show Previous Tab`'s `tab`, `Mark as
    Bookmark`'s `bookmark`, asserted below). A quoted run (`Quick Look "Chess"`)
    is the selected file and is dropped too.
    """

    def test_a_derivation_never_names_the_focused_app(self):
        for app, label, named in (("Terminal", "Hide Terminal", "terminal"),
                                  ("App Store", "Hide App Store", "store"),
                                  ("Google Chrome", "Hide Google Chrome", "chrome"),
                                  ("Finder", "Hide Finder", "finder"),
                                  ("Chess", "Hide Chess", "chess")):
            self.assertNotIn(named, si.derive_names(label, app), label)

    def test_a_PREFIXED_form_of_the_app_name_goes_too(self):
        """`content_terminal` names the app exactly as much as `terminal`, so
        filtering only the bare word would leave the prefixed ones behind."""
        got = si.derive_names("Hide Terminal", "Terminal")
        self.assertEqual([n for n in got if n.endswith("terminal")
                          and "hide" not in n], [])

    def test_without_an_app_it_derives_exactly_as_before(self):
        """⚠️ The rejection is the ONLY thing `app` adds, so a caller that does
        not know the app plans unchanged -- which `plan_report` documents."""
        for app in (None, ""):
            self.assertIn("terminal", si.derive_names("Hide Terminal", app))
        self.assertIn("terminal", si.derive_names("Hide Terminal"))

    def test_a_MULTI_WORD_app_name_blocks_EACH_of_its_words(self):
        self.assertEqual(sorted(si.app_words("Google Chrome")),
                         ["chrome", "google"])
        self.assertNotIn("chrome",
                         si.derive_names("Close Chrome", "Google Chrome"))

    def test_the_head_is_offered_first_so_an_ordinary_label_loses_NOTHING(self):
        """"New Mail" in Mail derives `new`, which already outranked `mail` --
        the rejection only bites where the head had nothing to say."""
        self.assertIn("new", si.derive_names("New Mail", "Mail"))

    # --- the quoted object, i.e. the file the user happens to have selected --

    def test_a_QUOTED_run_is_the_users_FILE_not_the_command(self):
        for label in ('Quick Look “Chess”',
                      'Slideshow “Chess”',
                      'Open "chess"'):
            self.assertNotIn("chess", si.derive_names(label, "Finder"), label)

    def test_the_command_AROUND_the_quotes_still_derives(self):
        self.assertIn("slideshow",
                      si.derive_names('Slideshow “Holiday”', "Finder"))

    def test_an_APOSTROPHE_is_not_a_quote(self):
        """⚠️ macOS spells an apostrophe with the curly SINGLE quote, so pairing
        on it would eat every word between two ordinary contractions."""
        label = "Don’t Save, isn’t Ready"
        self.assertEqual(
            si.normalize(si._QUOTED_OBJECT.sub(" ", label)),
            "don t save isn t ready")
        # ⚠️ A regex that also opened on the curly apostrophe reduced this label to
        # "don t ready"; `derive_names` offers only head and tail, so no behavioural
        # check can see it.

    # --- what attempt two cost, restored ------------------------------------

    def test_the_TAIL_is_unconditional_again(self):
        """All three were drawing before attempt two, and are why it went."""
        self.assertIn("tab", si.derive_names("Show Previous Tab", "Terminal"))
        self.assertIn("bookmark", si.derive_names("Mark as Bookmark", "Terminal"))
        self.assertIn("bookmark", si.derive_names("Insert Bookmark", "Terminal"))

    def test_the_verb_and_the_tail_BOTH_answer_where_they_should(self):
        for label, want in (("Default Font Size", "format_size"),
                            ("Use Selection for Find", "search"),
                            ("Clear Scrollback", "clear"),
                            ("Select Next Tab", "navigate_next")):
            self.assertIn(want, si.derive_names(label, "Terminal"), label)

    # --- kept from attempt two, which got this half right -------------------

    def test_a_word_the_LEXICON_names_is_not_FILLER(self):
        """⚠️ "hide" was filler, so it was stripped and the app became the HEAD
        word -- `derive_names("Hide Terminal")` answered `terminal` outright."""
        singles = {phrase for phrase, _ in si._PHRASES if " " not in phrase}
        self.assertEqual(sorted(w for w in si.FILLER_WORDS if w in singles), [])

    def test_SHOW_stays_filler_because_it_is_not_a_concept(self):
        self.assertIn("show", si.FILLER_WORDS)
        self.assertIn("side_navigation", si.derive_names("Show Sidebar"))


if __name__ == "__main__":
    unittest.main()
