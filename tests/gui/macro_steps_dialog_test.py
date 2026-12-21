"""MacroStepsDialog: the step table and the keystroke recorder.

Offscreen Qt, real widget; the recorder is driven with synthesised `QKeyEvent`s.
⚠️ The offscreen platform cannot grab the keyboard, so these tests only show
the grab is requested and released.
"""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QKeyEvent
    from PyQt5.QtWidgets import QApplication
    from polyhost.gui.layout_dialog.macro_steps_dialog import (
        COL_KIND, COL_VALUE, DEFAULT_SIZE, MIN_RECORDED_GAP_MS, RECORD_BUTTON_HEIGHT,
        ROW_BUTTON_HEIGHT, VIEW_SCRIPT, VIEW_TABLE, MacroStepsDialog,
    )
    from polyhost.services import macro_body as mb
    from polyhost.services import macro_keys as mk
    _APP = QApplication.instance() or QApplication([])
    _IMPORT_ERR = None
except Exception as e:  # pragma: no cover
    _IMPORT_ERR = e


def setUpModule():
    """Pin the QApplication for the life of the module -- see macro_tab_test."""
    if _IMPORT_ERR is None:
        assert _APP is not None


CHORD = [mb.Step("down", code=0xE0), mb.Step("down", code=0xE1),
         mb.Step("tap", code=0x13),
         mb.Step("up", code=0xE1), mb.Step("up", code=0xE0)]

TEXT = [mb.Step("char", code=ord(c)) for c in "ok"]


def _kind_index(box, kind):
    """The combo index whose data is `kind` -- the rows offer labels, not kinds."""
    return [box.itemData(i) for i in range(box.count())].index(kind)


def _set_kind(dlg, row, kind):
    box = dlg.table.cellWidget(row, COL_KIND)
    box.setCurrentIndex(_kind_index(box, kind))


def _descends_from(widget, ancestor):
    """True when `widget` sits anywhere under `ancestor` in the widget tree."""
    node = widget
    while node is not None:
        if node is ancestor:
            return True
        node = node.parentWidget()
    return False


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class LayoutTest(unittest.TestCase):
    """Where the controls LIVE, which is the thing the tabs changed."""

    def test_two_tabs_named_for_what_they_hold(self):
        dlg = MacroStepsDialog()
        self.assertEqual([dlg.tabs.tabText(i) for i in range(dlg.tabs.count())],
                         ["Table", "Script"])

    def test_the_table_tab_comes_first(self):
        """It is the one that needs no syntax, so it is what opens."""
        self.assertEqual(MacroStepsDialog().tabs.currentIndex(), VIEW_TABLE)

    def test_the_row_buttons_live_INSIDE_the_table_tab(self):
        """Row actions belong with the rows, checked on the widget tree: a disabled
        button still takes layout space."""
        dlg = MacroStepsDialog()
        page = dlg.tabs.widget(VIEW_TABLE)
        for btn in (dlg.add_btn, dlg.text_btn, dlg.remove_btn, dlg.up_btn, dlg.down_btn):
            self.assertTrue(_descends_from(btn, page), btn.text())

    def test_record_is_SHARED_not_on_either_tab(self):
        """Record means the same in both views, so it sits outside them."""
        dlg = MacroStepsDialog()
        for btn in (dlg.record_btn, dlg.timing_box):
            self.assertFalse(_descends_from(btn, dlg.tabs.widget(VIEW_TABLE)), btn)
            self.assertFalse(_descends_from(btn, dlg.tabs.widget(VIEW_SCRIPT)), btn)

    def test_the_script_box_advertises_its_syntax(self):
        """Nothing else on screen says what to type, and an empty text box with no
        placeholder is indistinguishable from a broken tab."""
        dlg = MacroStepsDialog()
        self.assertIn("{", dlg.script.placeholderText())
        self.assertIn("tap", dlg.script.toolTip())

    def test_the_record_button_has_an_icon_set(self):
        """Guards the icon being dropped, not the filename being wrong.

        ⚠️ `QIcon("...does_not_exist")` without `.svg` is non-null;
        `tests/gui/icon_assets_test.py` checks the file exists.
        """
        dlg = MacroStepsDialog()
        self.assertFalse(dlg.record_btn.icon().isNull())

    def test_record_is_bigger_than_the_row_buttons(self):
        """It is the control people look for, and the only one whose effect is a burst
        of rows appearing -- so it is deliberately not the same size as Add step."""
        dlg = MacroStepsDialog()
        self.assertGreater(dlg.record_btn.minimumHeight(), ROW_BUTTON_HEIGHT)
        self.assertGreaterEqual(dlg.record_btn.minimumHeight(), RECORD_BUTTON_HEIGHT)

    def test_record_does_not_resize_when_it_becomes_stop(self):
        """Without a minimum width the button shrinks under the cursor when its
        text changes from "Record" to "Stop"."""
        dlg = MacroStepsDialog()
        wide = dlg.record_btn.minimumWidth()
        dlg.record_btn.setChecked(True)
        try:
            self.assertEqual(dlg.record_btn.text(), "Stop")
            self.assertEqual(dlg.record_btn.minimumWidth(), wide)
        finally:
            dlg.record_btn.setChecked(False)

    def test_the_dialog_opens_at_the_declared_size(self):
        """Cheap guard on a value that is easy to revert by accident -- the old 560x420
        put the row buttons right under a short table."""
        dlg = MacroStepsDialog()
        self.assertEqual((dlg.width(), dlg.height()), DEFAULT_SIZE)

    def test_the_table_is_TWO_columns_an_action_and_its_value(self):
        """One value column, not Key plus ms: with two, each row showed an editor
        its kind cannot use, and the entry was dropped on save."""
        dlg = MacroStepsDialog()
        head = dlg.table.horizontalHeader()
        titles = [dlg.table.horizontalHeaderItem(i).text()
                  for i in range(dlg.table.columnCount())]
        self.assertEqual(titles, ["Action", "Value"])
        self.assertGreater(dlg.table.columnWidth(COL_KIND), 0)
        self.assertIsNotNone(head)


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class RowEditingTest(unittest.TestCase):
    """Adding, editing and reordering rows -- the gestures the Table tab exists for."""

    def test_add_with_nothing_selected_appends(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.clearSelection()
        dlg._on_add()
        self.assertEqual(dlg.table.rowCount(), 2)
        self.assertEqual(dlg._selected(), 1)

    def test_add_inserts_AFTER_the_selected_row(self):
        """Appending to the end would be wrong for the common case: you notice a missing
        Hold in the middle of a chord, select the row it belongs after, and add."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("tap", code=0x05)])
        dlg.table.selectRow(0)
        dlg._on_add()
        self.assertEqual(dlg.table.rowCount(), 3)
        self.assertEqual(dlg._selected(), 1)
        self.assertEqual([s.code for s in dlg.steps()],
                         [0x04, mk.value_for("KC_A"), 0x05])

    def test_a_new_row_is_a_tap_of_a_real_key(self):
        """An empty Key cell would read back as keycode 0, which is not a key -- so a
        fresh row has to start from something the keyboard can actually send."""
        dlg = MacroStepsDialog()
        dlg._on_add()
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_A"))])

    def test_typing_a_keycode_name_into_the_key_cell_changes_the_step(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.item(0, COL_VALUE).setText("KC_ENTER")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_ENTER"))])

    def test_a_short_alias_is_accepted_in_the_key_cell(self):
        """`KC_LSFT` is what a VIA user types and what the script view accepts; the
        table must not be the one place that rejects it."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.item(0, COL_VALUE).setText("KC_LSFT")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_LEFT_SHIFT"))])

    def test_a_raw_hex_keycode_is_accepted_in_the_value_cell(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.item(0, COL_VALUE).setText("0xFD")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=0xFD)])

    def test_changing_the_action_KEEPS_the_key(self):
        """Turning a Tap into a Hold is the commonest edit there is, and re-typing the
        keycode afterwards would make it the most annoying."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_LEFT_CTRL"))])
        _set_kind(dlg, 0, "down")
        self.assertEqual(dlg.steps(),
                         [mb.Step("down", code=mk.value_for("KC_LEFT_CTRL"))])

    def test_a_wait_rows_value_cell_is_not_editable(self):
        """A Wait has no key, so an entry there is one save discards silently."""
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        self.assertFalse(dlg.table.item(0, COL_VALUE).flags() & Qt.ItemIsEditable)

    def test_a_keycode_rows_value_cell_IS_editable(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        self.assertTrue(dlg.table.item(0, COL_VALUE).flags() & Qt.ItemIsEditable)

    def test_a_wait_row_offers_NO_PLACE_to_type_a_keycode(self):
        """A Wait row has no Key editor: the spin box is the cell, the item under
        it is blank."""
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        self.assertIsNotNone(dlg.table.cellWidget(0, COL_VALUE))     # the spin box
        self.assertEqual(dlg.table.item(0, COL_VALUE).text(), "")
        self.assertFalse(dlg.table.item(0, COL_VALUE).flags() & Qt.ItemIsEditable)

    def test_a_keycode_row_offers_NO_PLACE_to_type_a_duration(self):
        """A Tap row has no ms editor: an empty QTableWidget cell is still editable
        and the value went nowhere."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        self.assertIsNone(dlg.table.cellWidget(0, COL_VALUE))
        self.assertTrue(dlg.table.item(0, COL_VALUE).flags() & Qt.ItemIsEditable)

    def test_both_editors_live_in_the_SAME_column(self):
        """A duration and a keycode are the same thing -- what this action acts on --
        so they share one column, and that is what lets the header name it."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("delay", ms=10)])
        self.assertEqual(dlg.table.columnCount(), 2)
        self.assertIsNotNone(dlg.table.item(0, COL_VALUE).text())
        self.assertIsNotNone(dlg.table.cellWidget(1, COL_VALUE))

    def test_a_row_that_was_a_WAIT_can_be_typed_into_again(self):
        """The `|= ItemIsEditable` in `_sync_row` matters only when a former Wait row
        becomes a key row again (found by mutation)."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        _set_kind(dlg, 0, "delay")
        _set_kind(dlg, 0, "tap")
        self.assertTrue(dlg.table.item(0, COL_VALUE).flags() & Qt.ItemIsEditable)
        dlg.table.item(0, COL_VALUE).setText("KC_ENTER")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_ENTER"))])

    def test_a_keycode_SURVIVES_a_trip_through_wait(self):
        """Tap to Wait and back keeps the keycode, parked in the item under the spin
        box; `_table_steps` does not read it while the row is a Wait."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_ENTER"))])
        _set_kind(dlg, 0, "delay")
        self.assertEqual(dlg.steps(), [mb.Step("delay", ms=0)])   # parked, not used
        _set_kind(dlg, 0, "tap")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_ENTER"))])

    def test_the_parked_keycode_survives_a_REORDER_too(self):
        """`_move` rebuilds the table, so the parked key must be carried across."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_ENTER")),
                                mb.Step("tap", code=mk.value_for("KC_B"))])
        _set_kind(dlg, 0, "delay")
        dlg.table.selectRow(0)
        dlg._move(1)                       # the Wait is now row 1
        _set_kind(dlg, 1, "tap")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_B")),
                                       mb.Step("tap", code=mk.value_for("KC_ENTER"))])

    def test_the_SCRIPT_tab_deliberately_forgets_it(self):
        """`{250}` carries only a duration; a parked keycode is not smuggled through
        the script syntax."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_ENTER"))])
        _set_kind(dlg, 0, "delay")
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        self.assertEqual(dlg.script.toPlainText(), "{0}")
        dlg.tabs.setCurrentIndex(VIEW_TABLE)
        _set_kind(dlg, 0, "tap")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_A"))])

    def test_a_parked_keycode_SAYS_it_is_parked(self):
        """Otherwise the memory is invisible magic -- nothing on screen admits the key
        still exists, so the restore looks like the editor inventing a value."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_ENTER"))])
        _set_kind(dlg, 0, "delay")
        self.assertIn("KC_ENTER", dlg.table.cellWidget(0, COL_VALUE).toolTip())

    def test_the_tooltip_goes_on_the_SPIN_BOX_not_the_item(self):
        """The widget covers the cell, so an item tooltip can never be reached by a
        hover -- it would be a promise nobody can read."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_ENTER"))])
        _set_kind(dlg, 0, "delay")
        self.assertTrue(dlg.table.cellWidget(0, COL_VALUE).toolTip())
        self.assertEqual(dlg.table.item(0, COL_VALUE).toolTip(), "")

    def test_a_wait_with_NOTHING_parked_promises_nothing(self):
        """A row that was always a Wait has no key to restore, so a tooltip there would
        be a claim the switch-back cannot honour -- it comes back as KC_A."""
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        self.assertEqual(dlg.table.cellWidget(0, COL_VALUE).toolTip(), "")

    def test_a_parked_keycode_never_reaches_the_macro(self):
        """While the row is a Wait only the duration is saved; the parked key must
        not leak into `steps()`."""
        dlg = MacroStepsDialog([mb.Step("tap", code=mk.value_for("KC_ENTER"))])
        _set_kind(dlg, 0, "delay")
        dlg.table.cellWidget(0, COL_VALUE).setValue(120)
        self.assertEqual(dlg.steps(), [mb.Step("delay", ms=120)])
        self.assertEqual(mb.encode_steps(dlg.steps()), b"\x01\x04120")

    def test_changing_the_ms_box_changes_the_step(self):
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        dlg.table.cellWidget(0, COL_VALUE).setValue(400)
        self.assertEqual(dlg.steps(), [mb.Step("delay", ms=400)])

    def test_the_ms_box_is_bounded_to_what_the_format_holds(self):
        """The wire format stores the delay as ASCII digits the firmware caps at 65535,
        so a spin box that went higher would offer a value that silently truncates."""
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        spin = dlg.table.cellWidget(0, COL_VALUE)
        self.assertEqual((spin.minimum(), spin.maximum()), (0, 0xFFFF))

    def test_remove_with_nothing_selected_is_a_no_op(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.clearSelection()
        dlg._on_remove()
        self.assertEqual(dlg.table.rowCount(), 1)

    def test_the_row_buttons_are_dead_with_no_selection(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.clearSelection()
        dlg._refresh_buttons()
        for b in (dlg.remove_btn, dlg.up_btn, dlg.down_btn):
            self.assertFalse(b.isEnabled(), b.text())
        for b in (dlg.add_btn, dlg.text_btn):
            self.assertTrue(b.isEnabled(), b.text())

    def test_reordering_across_kinds_keeps_each_rows_own_editor(self):
        """A move rebuilds the table from the steps, so the ms box has to follow the
        Wait row rather than the position it used to be in."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("delay", ms=99)])
        dlg.table.selectRow(1)
        dlg._move(-1)
        self.assertIsNotNone(dlg.table.cellWidget(0, COL_VALUE))
        self.assertIsNone(dlg.table.cellWidget(1, COL_VALUE))
        self.assertEqual(dlg.steps(), [mb.Step("delay", ms=99), mb.Step("tap", code=0x04)])


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class AddTextTest(unittest.TestCase):
    """`Add text…` turns a typed run into one Type row per character."""

    @staticmethod
    def _answer(dlg, text, accepted=True):
        with patch("polyhost.gui.message_box.get_text",
                   return_value=(text, accepted)):
            dlg._on_add_text()

    def test_each_character_becomes_its_own_row(self):
        dlg = MacroStepsDialog()
        self._answer(dlg, "hi")
        self.assertEqual(dlg.steps(), [mb.Step("char", code=ord("h")),
                                       mb.Step("char", code=ord("i"))])

    def test_the_run_is_inserted_in_ORDER_after_the_selection(self):
        """Inserting each character at the same index would reverse the word -- the
        classic off-by-loop, and one a single-character fixture cannot catch."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("tap", code=0x05)])
        dlg.table.selectRow(0)
        self._answer(dlg, "abc")
        self.assertEqual([s.code for s in dlg.steps()],
                         [0x04, ord("a"), ord("b"), ord("c"), 0x05])

    def test_cancelling_adds_nothing(self):
        dlg = MacroStepsDialog()
        self._answer(dlg, "hi", accepted=False)
        self.assertEqual(dlg.table.rowCount(), 0)

    def test_an_empty_answer_adds_nothing(self):
        dlg = MacroStepsDialog()
        self._answer(dlg, "")
        self.assertEqual(dlg.table.rowCount(), 0)

    def test_text_the_keyboard_cannot_type_is_REFUSED_not_partly_added(self):
        """Refuse before any row is added, or a rejected word leaves half of itself
        behind."""
        dlg = MacroStepsDialog()
        self._answer(dlg, "café")
        self.assertEqual(dlg.table.rowCount(), 0)
        self.assertIn("macro", dlg.summary.text().lower())


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class StepTableTest(unittest.TestCase):
    def test_what_goes_in_comes_back_out(self):
        """The widgets ARE the model, so the round trip is the whole contract."""
        steps = CHORD + [mb.Step("delay", ms=250),
                         mb.Step("char", code=ord("o")), mb.Step("char", code=ord("k"))]
        dlg = MacroStepsDialog(steps)
        self.assertEqual(dlg.steps(), steps)

    def test_the_summary_describes_the_table(self):
        dlg = MacroStepsDialog(CHORD)
        self.assertEqual(dlg.summary.text(), "Ctrl+Shift+P")

    def test_an_empty_dialog_says_so_rather_than_showing_nothing(self):
        self.assertEqual(MacroStepsDialog().summary.text(), "No steps yet.")

    def test_only_a_wait_row_gets_a_ms_box(self):
        """⚠️ `setVisible(False)` does not stop a table drawing a cell widget, so the
        spin box must be removed from Tap rows."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("delay", ms=10)])
        self.assertIsNone(dlg.table.cellWidget(0, COL_VALUE))
        self.assertIsNotNone(dlg.table.cellWidget(1, COL_VALUE))

    def test_switching_a_row_to_wait_gives_it_the_ms_box(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        box = dlg.table.cellWidget(0, COL_KIND)
        box.setCurrentIndex([box.itemData(i) for i in range(box.count())].index("delay"))
        self.assertIsNotNone(dlg.table.cellWidget(0, COL_VALUE))
        self.assertEqual(dlg.steps(), [mb.Step("delay", ms=0)])

    def test_switching_a_wait_row_back_to_tap_takes_the_ms_box_away(self):
        """The removal direction, which a fresh row never reaches."""
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        box = dlg.table.cellWidget(0, COL_KIND)
        box.setCurrentIndex([box.itemData(i) for i in range(box.count())].index("tap"))
        self.assertIsNone(dlg.table.cellWidget(0, COL_VALUE))
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=mk.value_for("KC_A"))])

    def test_a_character_row_cannot_be_turned_into_a_keycode(self):
        """Its Key cell holds a character, not a keycode name, so letting the Action
        change would reinterpret the same cell as something else entirely."""
        dlg = MacroStepsDialog([mb.Step("char", code=ord("a"))])
        self.assertFalse(dlg.table.cellWidget(0, COL_KIND).isEnabled())

    def test_an_unnamed_keycode_survives_the_round_trip(self):
        """The firmware plays whatever byte it is handed, so a body written elsewhere
        must not be silently rewritten by opening it here."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0xFD)])
        self.assertEqual(dlg.table.item(0, COL_VALUE).text(), "0xFD")
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=0xFD)])

    def test_reordering_moves_the_row_and_the_selection_with_it(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("tap", code=0x05)])
        dlg.table.selectRow(1)
        dlg._move(-1)
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=0x05), mb.Step("tap", code=0x04)])
        self.assertEqual(dlg._selected(), 0)

    def test_a_move_off_either_end_is_a_no_op(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.selectRow(0)
        dlg._move(-1)
        dlg._move(1)
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=0x04)])

    def test_removing_takes_the_selected_row(self):
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04), mb.Step("tap", code=0x05)])
        dlg.table.selectRow(0)
        dlg._on_remove()
        self.assertEqual(dlg.steps(), [mb.Step("tap", code=0x05)])

    def test_accepting_publishes_the_steps(self):
        dlg = MacroStepsDialog(CHORD)
        dlg._on_accept()
        self.assertEqual(dlg.result_steps, CHORD)

    def test_the_longest_expressible_delay_survives(self):
        """65535 ms is the top of the wire range, where an off-by-one is likeliest.

        The `MacroError` guard in `_on_accept` is not reachable from the table and is
        not claimed as tested.
        """
        dlg = MacroStepsDialog([mb.Step("delay", ms=10)])
        dlg.table.cellWidget(0, COL_VALUE).setValue(0xFFFF)
        dlg._on_accept()
        self.assertEqual(dlg.result_steps, [mb.Step("delay", ms=0xFFFF)])
        self.assertEqual(mb.decode(mb.encode_steps(dlg.result_steps)),
                         [mb.Step("delay", ms=0xFFFF)])


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class ScriptViewTest(unittest.TestCase):
    """Two views over one macro. What matters is that switching cannot lose or change
    it -- the toggle converts through `macro_script` on every flip."""

    def test_the_table_converts_to_a_script(self):
        dlg = MacroStepsDialog(CHORD)
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        self.assertEqual(dlg.script.toPlainText(),
                         "{+KC_LEFT_CTRL}{+KC_LEFT_SHIFT}{KC_P}"
                         "{-KC_LEFT_SHIFT}{-KC_LEFT_CTRL}")

    def test_steps_answers_for_whichever_view_is_live(self):
        """Both views are readable through the same method, so nothing downstream --
        save, the summary, the accept check -- has to know which one is showing."""
        dlg = MacroStepsDialog(CHORD)
        self.assertEqual(dlg.steps(), CHORD)
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        self.assertEqual(dlg.steps(), CHORD)

    def test_a_script_typed_by_hand_becomes_rows(self):
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.script.setPlainText("{+KC_LCTL}{KC_A}{-KC_LCTL}{50}hi")
        dlg.tabs.setCurrentIndex(VIEW_TABLE)
        self.assertEqual(dlg.table.rowCount(), 6)
        self.assertEqual(mk.describe(dlg.steps()), 'Ctrl+A  ·  50 ms  ·  "hi"')

    def test_a_broken_script_KEEPS_THE_TEXT_and_stays_put(self):
        """An unparseable script refuses the switch and keeps the text; converting
        part or clearing would lose input."""
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.script.setPlainText("{KC_WAT}")
        dlg.tabs.setCurrentIndex(VIEW_TABLE)
        self.assertEqual(dlg.tabs.currentIndex(), VIEW_SCRIPT)
        self.assertEqual(dlg.tabs.currentIndex(), VIEW_SCRIPT)
        self.assertEqual(dlg.script.toPlainText(), "{KC_WAT}")
        self.assertIn("KC_WAT", dlg.summary.text())

    def test_accepting_a_broken_script_refuses_rather_than_saving_nothing(self):
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.script.setPlainText("{KC_WAT}")
        dlg._on_accept()
        self.assertEqual(dlg.result_steps, [])
        self.assertIn("KC_WAT", dlg.summary.text())

    def test_the_row_buttons_are_dead_in_the_script_view(self):
        """They act on the table; in the script view the equivalent gesture is typing."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.selectRow(0)
        self.assertTrue(dlg.add_btn.isEnabled())
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        for b in (dlg.add_btn, dlg.text_btn, dlg.remove_btn, dlg.up_btn, dlg.down_btn):
            self.assertFalse(b.isEnabled(), b)

    def test_a_round_trip_through_both_views_changes_nothing(self):
        steps = CHORD + [mb.Step("delay", ms=120)] + \
            [mb.Step("char", code=ord(c)) for c in "a{b"]
        dlg = MacroStepsDialog(steps)
        for _ in range(3):
            dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
            dlg.tabs.setCurrentIndex(VIEW_TABLE)
        self.assertEqual(dlg.steps(), steps)


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class RecorderTest(unittest.TestCase):
    @staticmethod
    def _send(dlg, key, text="", press=True, repeat=False):
        ev = QKeyEvent(QEvent.KeyPress if press else QEvent.KeyRelease,
                       key, Qt.NoModifier, text, repeat)
        QApplication.sendEvent(dlg, ev)

    def _record(self, dlg, keys):
        dlg.record_btn.setChecked(True)
        for key, text, press in keys:
            self._send(dlg, key, text, press)
        dlg.record_btn.setChecked(False)

    def test_a_recorded_chord_is_the_chord_that_was_pressed(self):
        dlg = MacroStepsDialog()
        self._record(dlg, [
            (Qt.Key_Control, "", True), (Qt.Key_Shift, "", True),
            (Qt.Key_P, "p", True),
            (Qt.Key_P, "p", False), (Qt.Key_Shift, "", False),
            (Qt.Key_Control, "", False),
        ])
        self.assertEqual(dlg.steps(), [
            mb.Step("down", code=mk.value_for("KC_LEFT_CTRL")),
            mb.Step("down", code=mk.value_for("KC_LEFT_SHIFT")),
            mb.Step("down", code=mk.value_for("KC_P")),
            mb.Step("up", code=mk.value_for("KC_P")),
            mb.Step("up", code=mk.value_for("KC_LEFT_SHIFT")),
            mb.Step("up", code=mk.value_for("KC_LEFT_CTRL")),
        ])
        self.assertEqual(mk.describe(dlg.steps()), "Ctrl+Shift+P")

    def test_auto_repeat_is_not_recorded(self):
        """Holding a key makes the OS report it over and over; recording that fills the
        list with hundreds of rows for one key the user simply held down."""
        dlg = MacroStepsDialog()
        dlg.record_btn.setChecked(True)
        self._send(dlg, Qt.Key_A, "a", True)
        for _ in range(20):
            self._send(dlg, Qt.Key_A, "a", True, repeat=True)
        self._send(dlg, Qt.Key_A, "a", False)
        dlg.record_btn.setChecked(False)
        self.assertEqual(dlg.steps(), [mb.Step("down", code=mk.value_for("KC_A")),
                                       mb.Step("up", code=mk.value_for("KC_A"))])

    def test_escape_stops_recording_and_is_not_itself_recorded(self):
        """Esc has to stop the recorder, and it must not close the dialog out from under
        it -- either would lose whatever had been captured."""
        dlg = MacroStepsDialog()
        dlg.record_btn.setChecked(True)
        self._send(dlg, Qt.Key_A, "a", True)
        self._send(dlg, Qt.Key_Escape, "", True)
        self.assertFalse(dlg._recording)
        self.assertFalse(dlg.record_btn.isChecked())
        self.assertEqual(dlg.steps(), [mb.Step("down", code=mk.value_for("KC_A"))])

    def test_a_key_with_no_keycode_is_skipped_and_said_so(self):
        """Silently recording nothing reads as the recorder dropping keys at random."""
        dlg = MacroStepsDialog()
        dlg.record_btn.setChecked(True)
        self._send(dlg, 0x0100002F, "", True)      # unassigned, just below F1
        self.assertEqual(dlg.table.rowCount(), 0)
        self.assertIn("No basic keycode", dlg.summary.text())
        dlg.record_btn.setChecked(False)

    def test_recording_appends_to_the_SCRIPT_view_when_that_is_showing(self):
        """Record works in both views through one append, so they agree on what was
        captured."""
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        self._record(dlg, [(Qt.Key_Control, "", True), (Qt.Key_X, "x", True),
                           (Qt.Key_X, "x", False), (Qt.Key_Control, "", False)])
        self.assertEqual(dlg.script.toPlainText(),
                         "{+KC_LEFT_CTRL}{+KC_X}{-KC_X}{-KC_LEFT_CTRL}")
        self.assertEqual(dlg.table.rowCount(), 0, "it also wrote into the hidden table")

    def test_the_view_cannot_be_switched_mid_recording(self):
        dlg = MacroStepsDialog()
        dlg.record_btn.setChecked(True)
        self.assertFalse(dlg.tabs.tabBar().isEnabled())
        dlg.record_btn.setChecked(False)
        self.assertTrue(dlg.tabs.tabBar().isEnabled())

    def test_nothing_is_captured_while_not_recording(self):
        """The dialog is an ordinary editor the rest of the time -- typing in a Key cell
        must not append steps."""
        dlg = MacroStepsDialog()
        self._send(dlg, Qt.Key_A, "a", True)
        self._send(dlg, Qt.Key_A, "a", False)
        self.assertEqual(dlg.table.rowCount(), 0)

    def test_timing_is_off_by_default(self):
        """Most macros want to run as fast as the keyboard can, and a Wait per keystroke
        is bytes on a shared buffer as well as noise in the list."""
        dlg = MacroStepsDialog()
        self.assertIs(dlg.timing_box.currentData(), False)
        self._record(dlg, [(Qt.Key_A, "a", True), (Qt.Key_A, "a", False)])
        self.assertFalse(any(s.kind == "delay" for s in dlg.steps()))

    def test_the_editing_buttons_are_dead_while_recording(self):
        """Every keystroke belongs to the macro while it is armed, so a button that
        opens a text prompt would be taking the keyboard back."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.table.selectRow(0)
        dlg.record_btn.setChecked(True)
        for b in (dlg.add_btn, dlg.text_btn, dlg.remove_btn, dlg.timing_box):
            self.assertFalse(b.isEnabled(), b)
        dlg.record_btn.setChecked(False)
        self.assertTrue(dlg.add_btn.isEnabled())

    def test_accepting_while_armed_stops_the_recorder_first(self):
        """Accepting must not leave the keyboard grabbed -- on a real desktop that is the app
        appearing to stop responding to the keyboard entirely."""
        dlg = MacroStepsDialog()
        dlg.record_btn.setChecked(True)
        dlg._on_accept()
        self.assertFalse(dlg._recording)

    def test_stopping_releases_the_keyboard(self):
        """Asserted as the call (offscreen has no grab); a grab never released makes
        the app ignore the keyboard."""
        dlg = MacroStepsDialog()
        released = []
        dlg.releaseKeyboard = lambda: released.append(True)
        dlg.record_btn.setChecked(True)
        dlg.record_btn.setChecked(False)
        self.assertEqual(len(released), 1)

    def test_closing_while_armed_releases_the_keyboard(self):
        dlg = MacroStepsDialog()
        released = []
        dlg.releaseKeyboard = lambda: released.append(True)
        dlg.record_btn.setChecked(True)
        dlg.close()
        self.assertFalse(dlg._recording)
        self.assertEqual(len(released), 1)


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class ScriptEditingTest(unittest.TestCase):
    """The Script tab as a live editor, not just a conversion target."""

    @staticmethod
    def _script(text=""):
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.script.setPlainText(text)
        return dlg

    def test_the_summary_follows_the_script_as_it_is_typed(self):
        """It follows the table already; the script view was the one place where the
        summary described something other than what was on screen."""
        dlg = self._script("{+KC_LCTL}{KC_A}{-KC_LCTL}")
        self.assertEqual(dlg.summary.text(), "Ctrl+A")

    def test_a_broken_script_reports_ITSELF_in_the_summary_line(self):
        """One line, doing both jobs: describing a good script and naming a bad one.
        A separate error label would be blank almost always."""
        dlg = self._script("{KC_WAT}")
        self.assertIn("KC_WAT", dlg.summary.text())

    def test_the_summary_recovers_when_the_script_is_fixed(self):
        """An error that sticks after the text is corrected trains people to ignore
        the line entirely."""
        dlg = self._script("{KC_WAT}")
        dlg.script.setPlainText("{KC_A}")
        self.assertEqual(dlg.summary.text(), "A")

    def test_an_empty_script_reads_as_empty_not_as_an_error(self):
        dlg = self._script("")
        self.assertEqual(dlg.summary.text(), "No steps yet.")

    def test_a_script_of_plain_text_needs_no_syntax_at_all(self):
        dlg = self._script("hello")
        self.assertEqual(dlg.steps(), [mb.Step("char", code=ord(c)) for c in "hello"])

    def test_a_pasted_VIA_script_with_short_names_converts_to_rows(self):
        """The point of borrowing VIA's syntax: text from the other app lands here."""
        dlg = self._script("{+KC_LSFT}{KC_1}{-KC_LSFT}")
        dlg.tabs.setCurrentIndex(VIEW_TABLE)
        self.assertEqual(dlg.steps(),
                         [mb.Step("down", code=mk.value_for("KC_LEFT_SHIFT")),
                          mb.Step("tap", code=mk.value_for("KC_1")),
                          mb.Step("up", code=mk.value_for("KC_LEFT_SHIFT"))])

    def test_switching_to_script_from_an_EMPTY_table_gives_empty_text(self):
        """Not the placeholder, and not a stale value from a previous macro."""
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        self.assertEqual(dlg.script.toPlainText(), "")

    def test_a_table_edit_reaches_the_script_on_the_next_switch(self):
        """The conversion runs on every flip, so the script cannot be a stale snapshot
        of the table as it was the first time it was shown."""
        dlg = MacroStepsDialog([mb.Step("tap", code=0x04)])
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.tabs.setCurrentIndex(VIEW_TABLE)
        dlg.table.item(0, COL_VALUE).setText("KC_ENTER")
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        self.assertEqual(dlg.script.toPlainText(), "{KC_ENTER}")


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class RecorderTimingTest(unittest.TestCase):
    """The `with timing` option, driven through a scripted clock.

    `QElapsedTimer.restart()` is replaced so the threshold is tested without
    sleeping.
    """

    class FakeClock:
        def __init__(self, gaps):
            self._gaps = list(gaps)

        def restart(self):
            return self._gaps.pop(0) if self._gaps else 0

    def _record(self, dlg, gaps, keys):
        dlg.record_btn.setChecked(True)
        # AFTER the toggle: arming calls `restart()` on whatever clock is installed, so
        # a fake set beforehand would lose its first gap to that call.
        dlg._clock = self.FakeClock(gaps)
        for key, text, press in keys:
            QApplication.sendEvent(dlg, QKeyEvent(
                QEvent.KeyPress if press else QEvent.KeyRelease,
                key, Qt.NoModifier, text, False))
        dlg.record_btn.setChecked(False)

    def test_a_long_gap_becomes_a_wait_step(self):
        dlg = MacroStepsDialog()
        dlg.timing_box.setCurrentIndex(1)                 # with timing
        self._record(dlg, [0, 500, 0], [
            (Qt.Key_A, "a", True), (Qt.Key_A, "a", False),
            (Qt.Key_B, "b", True)])
        kinds = [s.kind for s in dlg.steps()]
        self.assertIn("delay", kinds)
        delay = next(s for s in dlg.steps() if s.kind == "delay")
        self.assertEqual(delay.ms, 500)

    def test_a_short_gap_does_NOT(self):
        """Below the threshold a gap is typing, not a meant pause; no Wait step."""
        dlg = MacroStepsDialog()
        dlg.timing_box.setCurrentIndex(1)
        self._record(dlg, [0, MIN_RECORDED_GAP_MS - 1, 0], [
            (Qt.Key_A, "a", True), (Qt.Key_A, "a", False),
            (Qt.Key_B, "b", True)])
        self.assertFalse(any(s.kind == "delay" for s in dlg.steps()))

    def test_the_FIRST_key_never_gets_a_leading_wait(self):
        """The clock has been running since Record was pressed, so the first gap is how
        long the user took to start -- which is not part of the macro."""
        dlg = MacroStepsDialog()
        dlg.timing_box.setCurrentIndex(1)
        self._record(dlg, [9999], [(Qt.Key_A, "a", True)])
        self.assertEqual([s.kind for s in dlg.steps()], ["down"])

    def test_a_long_gap_is_ignored_with_timing_OFF(self):
        dlg = MacroStepsDialog()
        self.assertIs(dlg.timing_box.currentData(), False)
        self._record(dlg, [0, 5000, 0], [
            (Qt.Key_A, "a", True), (Qt.Key_A, "a", False),
            (Qt.Key_B, "b", True)])
        self.assertFalse(any(s.kind == "delay" for s in dlg.steps()))

    def test_a_gap_longer_than_the_format_holds_is_clamped(self):
        """65535 ms is the ceiling; a longer pause has to become the longest expressible
        wait rather than an encode failure at save time."""
        dlg = MacroStepsDialog()
        dlg.timing_box.setCurrentIndex(1)
        self._record(dlg, [0, 200000, 0], [
            (Qt.Key_A, "a", True), (Qt.Key_A, "a", False),
            (Qt.Key_B, "b", True)])
        delay = next(s for s in dlg.steps() if s.kind == "delay")
        self.assertEqual(delay.ms, 0xFFFF)

    def test_the_clamp_is_what_keeps_a_long_pause_out_of_the_SCRIPT_view(self):
        """⚠️ Only the script view shows the clamp: the table's spin box clamps on
        its own, and an unclamped `{200000}` would be refused by the parser.
        """
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.timing_box.setCurrentIndex(1)
        self._record(dlg, [0, 200000, 0], [
            (Qt.Key_A, "a", True), (Qt.Key_A, "a", False),
            (Qt.Key_B, "b", True)])
        self.assertIn("{65535}", dlg.script.toPlainText())
        dlg._on_accept()                       # the script must still be acceptable
        self.assertTrue(any(s.kind == "delay" for s in dlg.result_steps))


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class RecorderStateTest(unittest.TestCase):
    def test_the_button_says_what_it_will_do(self):
        dlg = MacroStepsDialog()
        self.assertEqual(dlg.record_btn.text(), "Record")
        dlg.record_btn.setChecked(True)
        self.assertEqual(dlg.record_btn.text(), "Stop")
        dlg.record_btn.setChecked(False)
        self.assertEqual(dlg.record_btn.text(), "Record")

    def test_the_step_count_restarts_with_each_session(self):
        """It counts THIS capture, not the macro -- a running total would read as "you
        recorded 40 steps" for a two-key chord appended to an existing macro."""
        dlg = MacroStepsDialog()
        for _ in range(2):
            dlg.record_btn.setChecked(True)
            QApplication.sendEvent(dlg, QKeyEvent(
                QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a", False))
            self.assertIn("1 step", dlg.summary.text())
            dlg.record_btn.setChecked(False)

    def test_stopping_restores_the_ordinary_summary(self):
        """The recording line is progress, not a result -- leaving it up would describe
        the macro as "Recording…" for as long as the dialog is open."""
        dlg = MacroStepsDialog()
        dlg.record_btn.setChecked(True)
        QApplication.sendEvent(dlg, QKeyEvent(
            QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a", False))
        dlg.record_btn.setChecked(False)
        self.assertNotIn("Recording", dlg.summary.text())
        self.assertEqual(dlg.summary.text(), "hold A")


@unittest.skipIf(_IMPORT_ERR, f"PyQt5/offscreen unavailable: {_IMPORT_ERR}")
class ResultTest(unittest.TestCase):
    """What leaves the dialog. `result_steps` is the entire output contract."""

    def test_cancelling_publishes_nothing(self):
        dlg = MacroStepsDialog(CHORD)
        dlg.reject()
        self.assertEqual(dlg.result_steps, [])

    def test_accepting_from_the_script_tab_publishes_the_parsed_steps(self):
        dlg = MacroStepsDialog()
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.script.setPlainText("{+KC_LCTL}{KC_A}{-KC_LCTL}")
        dlg._on_accept()
        self.assertEqual(dlg.result_steps,
                         [mb.Step("down", code=mk.value_for("KC_LEFT_CTRL")),
                          mb.Step("tap", code=mk.value_for("KC_A")),
                          mb.Step("up", code=mk.value_for("KC_LEFT_CTRL"))])

    def test_an_empty_macro_is_a_valid_result(self):
        """Clearing every step is how a macro is emptied from here; refusing it would
        leave no way to do that but Cancel, which keeps the old body."""
        dlg = MacroStepsDialog()
        dlg._on_accept()
        self.assertEqual(dlg.result_steps, [])

    def test_every_step_kind_survives_the_whole_dialog(self):
        """Open, flip both ways, accept -- then encode as the keyboard would. A view
        that round-trips through itself but loses a kind on the wire still loses it."""
        steps = (CHORD + [mb.Step("delay", ms=250)] + TEXT +
                 [mb.Step("char", code=ord("{")), mb.Step("tap", code=0xFD)])
        dlg = MacroStepsDialog(steps)
        dlg.tabs.setCurrentIndex(VIEW_SCRIPT)
        dlg.tabs.setCurrentIndex(VIEW_TABLE)
        dlg._on_accept()
        self.assertEqual(dlg.result_steps, steps)
        self.assertEqual(mb.decode(mb.encode_steps(dlg.result_steps)), steps)


if __name__ == "__main__":
    unittest.main()
