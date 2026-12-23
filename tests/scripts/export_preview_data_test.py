"""The text format of the language table that `scripts/export_preview_data.py` writes."""
import copy
import importlib.util
import json
import pathlib
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
SHIPPED = REPO / "polyhost" / "res" / "preview" / "lang_lut.json"

try:
    _spec = importlib.util.spec_from_file_location(
        "export_preview_data", REPO / "scripts" / "export_preview_data.py")
    export = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(export)
    _IMPORT_ERR = ""
except ImportError as exc:                    # pragma: no cover - PyQt5 not installed
    _IMPORT_ERR = str(exc)


@unittest.skipIf(_IMPORT_ERR, _IMPORT_ERR)
class OneLinePerEntryTest(unittest.TestCase):

    def test_the_shipped_file_has_this_format(self):
        text = SHIPPED.read_text(encoding="utf-8")
        # Not assertEqual: a failure would print 700 KB.
        self.assertTrue(export.one_line_per_entry(json.loads(text)) == text,
                        "run scripts/export_preview_data.py")

    def test_a_changed_legend_changes_one_line(self):
        data = json.loads(SHIPPED.read_text(encoding="utf-8"))
        changed = copy.deepcopy(data)
        cell = sorted(data["grid"])[len(data["grid"]) // 2]
        changed["grid"][cell] = "a new legend\nwith a line break"
        old = export.one_line_per_entry(data).split("\n")
        new = export.one_line_per_entry(changed).split("\n")
        self.assertEqual(len(old), len(new))
        self.assertEqual(sum(a != b for a, b in zip(old, new)), 1)

    def test_empty_tables_and_plain_values_stay_valid_json(self):
        data = {"table": {}, "list": [], "version": "1.2.3", "one": {"ö": [1, "\""]}}
        self.assertEqual(json.loads(export.one_line_per_entry(data)), data)


if __name__ == "__main__":
    unittest.main()
