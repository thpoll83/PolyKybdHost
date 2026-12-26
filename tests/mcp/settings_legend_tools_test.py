"""MCP tools for reading the settings, the settings version 1 could not set, and the
legends a language shows (docs/mcp-server-plan.md -> Version 6)."""
import unittest
import unittest.mock

from polyhost.cli import polyctl
from polyhost.mcp import tools
from polyhost.server import protocol as p
from polyhost.services import lang_legends, user_languages
from tests.mcp.tools_test import FakeClient

KC_L, KC_Q, KC_Y = 0x0F, 0x14, 0x1C


def _link(replies):
    client = FakeClient(replies)
    return tools.HostLink(connect=lambda: client), client


def _refuse(message="firmware too old"):
    def reply(params):
        raise polyctl.RpcError(p.ERR_INTERNAL, message)
    return reply


class GetSettingsTest(unittest.TestCase):

    def test_values_are_named_and_a_refused_getter_reads_null(self):
        link, _client = _link({
            p.M_STATUS_GET: {"current_lang": "deDE", "brightness": {"level": 30, "daylight": False},
                             "host_os": "WINDOWS", "unicode_mode": "WINCOMPOSE"},
            p.M_IDLE_STYLE_GET: 1, p.M_IDLE_TIMEOUT_GET: [4, 120], p.M_GLYPH_SCRIPT_GET: 0,
            p.M_GLYPH_SIZE_GET: 2, p.M_GLYPH_PLACEMENT_GET: _refuse(),
            p.M_TAP_TERMS_GET: {"tapping_term": 200, "flow_tap_term": 150, "auto_shift": False,
                                "auto_shift_ms": 175, "flow_tap_available": True},
        })
        result, error = tools.call_tool(link, "get_settings", {})
        self.assertIsNone(error)
        self.assertLessEqual(set(result), tools.RESULT_FIELDS["get_settings"])
        self.assertEqual(result["brightness"], {"mode": "manual", "level": 30})
        self.assertEqual((result["idle_style"], result["idle_timeout_s"]), ("jitter", 120))
        self.assertEqual((result["glyph_script"], result["legend_size"]), ("standard", "large"))
        self.assertIsNone(result["legend_placement"])
        self.assertEqual(set(result["tap_terms"]), set(tools.TAP_TERM_FIELDS))
        self.assertEqual((result["host_os"], result["unicode_mode"]), ("windows", "wincompose"))

    def test_an_older_host_without_the_new_status_fields(self):
        link, _client = _link({p.M_STATUS_GET: {"current_lang": "enUS"},
                               p.M_IDLE_STYLE_GET: 0, p.M_IDLE_TIMEOUT_GET: [4, 120],
                               p.M_GLYPH_SCRIPT_GET: 0, p.M_GLYPH_SIZE_GET: 0,
                               p.M_GLYPH_PLACEMENT_GET: 0, p.M_TAP_TERMS_GET: {}})
        result, error = tools.call_tool(link, "get_settings", {})
        self.assertIsNone(error)
        self.assertEqual(result["brightness"], {"mode": "manual", "level": None})
        self.assertIsNone(result["host_os"])


class SettersTest(unittest.TestCase):

    def test_idle_timeout_takes_a_preset_and_returns_the_previous(self):
        link, client = _link({p.M_IDLE_TIMEOUT_GET: [4, 120], p.M_IDLE_TIMEOUT_SET: True})
        result, error = tools.call_tool(link, "set_idle_timeout", {"seconds": 30})
        self.assertIsNone(error)
        self.assertEqual(result, {"idle_timeout_s": 30, "previous": 120})
        self.assertIn((p.M_IDLE_TIMEOUT_SET, {"value": 1}), client.calls)
        for bad in (50, True, "30"):
            _result, error = tools.call_tool(link, "set_idle_timeout", {"seconds": bad})
            self.assertIn("seconds is one of", error)

    def test_legend_size_and_placement(self):
        link, client = _link({p.M_GLYPH_SIZE_GET: 0, p.M_GLYPH_SIZE_SET: True,
                              p.M_GLYPH_PLACEMENT_GET: 0, p.M_GLYPH_PLACEMENT_SET: True})
        result, _ = tools.call_tool(link, "set_legend_size", {"size": "Large"})
        self.assertEqual(result, {"legend_size": "large", "previous": "small"})
        result, _ = tools.call_tool(link, "set_legend_placement", {"placement": "top_left"})
        self.assertEqual(result, {"legend_placement": "top_left", "previous": "centre"})
        self.assertIn((p.M_GLYPH_SIZE_SET, {"value": 2}), client.calls)
        self.assertIn((p.M_GLYPH_PLACEMENT_SET, {"value": 1}), client.calls)
        _result, error = tools.call_tool(link, "set_legend_size", {"size": "huge"})
        self.assertIn("unknown legend size", error)

    def test_tap_terms_sends_only_what_was_given(self):
        before = {"tapping_term": 200, "flow_tap_term": 150, "auto_shift": False,
                  "auto_shift_ms": 175}
        link, client = _link({p.M_TAP_TERMS_GET: before,
                              p.M_TAP_TERMS_SET: lambda params: {**before, **params}})
        result, error = tools.call_tool(link, "set_tap_terms", {"auto_shift": True})
        self.assertIsNone(error)
        self.assertIn((p.M_TAP_TERMS_SET, {"auto_shift": True}), client.calls)
        self.assertEqual(result["previous"], before)
        self.assertIs(result["tap_terms"]["auto_shift"], True)
        for args, message in (({}, "give at least one"), ({"tapping_term": "200"}, "milliseconds"),
                              ({"tapping_term": True}, "milliseconds"),
                              ({"auto_shift": 1}, "true or false")):
            _result, error = tools.call_tool(link, "set_tap_terms", args)
            self.assertIn(message, error, args)


class LegendToolsTest(unittest.TestCase):

    def setUp(self):
        from polyhost.services.key_names import load_table
        self.keys = load_table("split72")
        self.y_key, self.q_key, self.l_key = "L:6.2", "L:2.2", "L:3.2"
        buffer = [0] * (4 * tools.MATRIX_ROWS * tools.MATRIX_COLUMNS)
        for name, code in ((self.y_key, KC_Y), (self.q_key, KC_Q), (self.l_key, KC_L)):
            row, col = self.keys.by_name[name]
            buffer[row * tools.MATRIX_COLUMNS + col] = code
        self.base = {p.M_KEYMAP_LAYER_COUNT: 4, p.M_KEYMAP_BUFFER: buffer}

    def _run(self, name, args, status, slots=None):
        replies = dict(self.base)
        replies[p.M_STATUS_GET] = {"name": "Split72", **status}
        replies[p.M_ULANG_GET] = slots if slots is not None else {"available": False, "slots": []}
        link, client = _link(replies)
        result, error = tools.call_tool(link, name, args)
        self.assertIsNone(error, error)
        self.assertLessEqual(set(result), tools.RESULT_FIELDS[name])
        return result, client

    def test_find_in_the_current_german_layout(self):
        """The @ of a German Mac is on Option + L, on Windows and Linux it is on AltGr + Q."""
        q_key = {"key": self.q_key, "keycode": "KC_Q", "hold": "altgr"}
        l_key = {"key": self.l_key, "keycode": "KC_L", "hold": "altgr"}
        for system, at_sign in (("windows", q_key), ("linux", q_key), ("macos", l_key)):
            with self.subTest(system), unittest.mock.patch.object(tools, "_LANG_TABLE", None), \
                    unittest.mock.patch.object(lang_legends, "SYSTEM", system):
                result, _ = self._run("find_character", {"text": "zZ@€"}, {"current_lang": "deDE"})
                self.assertEqual(result["language"], "deDE")
                self.assertIn("language table", result["source"])
                found = {c["char"]: c["keys"] for c in result["characters"]}
                self.assertEqual(found["z"], [{"key": self.y_key, "keycode": "KC_Y", "hold": "none"}])
                self.assertEqual(found["Z"], [{"key": self.y_key, "keycode": "KC_Y", "hold": "shift"}])
                self.assertEqual(found["@"], [at_sign])
                self.assertEqual(found["€"], [])      # KC_E is not on this test keymap

    def test_an_explicit_language_and_get_legends(self):
        result, _ = self._run("get_legends", {"language": "en-US"}, {"current_lang": "deDE"})
        self.assertEqual(result["language"], "enUS")
        self.assertEqual(result["keys"][self.y_key],
                         {"keycode": "KC_Y", "normal": "y", "shift": "Y", "altgr": None})

    def test_a_filled_user_slot_takes_priority(self):
        stored = user_languages.decode(user_languages.encode({"KC_Y": {"normal": "ŷ"}}))
        slots = {"available": True, "slots": [
            {"slot": 1, "filled": True, "code": "deDE", "override": True, "keys": stored}]}
        result, client = self._run("find_character", {"text": "ŷz"},
                                   {"current_lang": "deDE"}, slots)
        self.assertEqual(result["source"], "user language slot 1")
        found = {c["char"]: c["keys"] for c in result["characters"]}
        self.assertEqual(found["ŷ"], [{"key": self.y_key, "keycode": "KC_Y", "hold": "none"}])
        self.assertEqual(found["z"], [])      # the slot replaced de-DE's z on that key
        self.assertIn((p.M_ULANG_GET, {"with_keys": True}), client.calls)

    def test_a_mod_tap_key_is_found_by_its_tap_keycode(self):
        lctl_t_y = 0x2000 | (0x01 << 8) | KC_Y          # MT(MOD_LCTL, KC_Y)
        row, col = self.keys.by_name[self.y_key]
        self.base[p.M_KEYMAP_BUFFER][row * tools.MATRIX_COLUMNS + col] = lctl_t_y
        result, _ = self._run("find_character", {"text": "z"}, {"current_lang": "deDE"})
        keys = result["characters"][0]["keys"]
        self.assertEqual([k["key"] for k in keys], [self.y_key])
        self.assertNotEqual(keys[0]["keycode"], "KC_Y")   # the keycode on the key, MT(...)
        legends, _ = self._run("get_legends", {}, {"current_lang": "deDE"})
        self.assertEqual(legends["keys"][self.y_key]["normal"], "z")

    def test_a_sign_drawn_with_its_own_glyph_is_reported_as_its_character(self):
        """The font has the Hindi vowel sign on a dotted circle in the private-use area."""
        result, _ = self._run("get_legends", {"language": "hi-IN"}, {"current_lang": "enUS"})
        self.assertEqual(result["keys"][self.q_key]["normal"], "\u094c")
        found, _ = self._run("find_character", {"text": "\u094c"}, {"current_lang": "hiIN"})
        self.assertEqual(found["characters"][0]["keys"],
                         [{"key": self.q_key, "keycode": "KC_Q", "hold": "none"}])

    def test_unknown_language_and_bad_text(self):
        replies = dict(self.base)
        replies[p.M_STATUS_GET] = {"name": "Split72", "current_lang": "deDE"}
        replies[p.M_ULANG_GET] = {"available": False, "slots": []}
        link, _client = _link(replies)
        _r, error = tools.call_tool(link, "get_legends", {"language": "xxYY"})
        self.assertIn("not a known language", error)
        _r, error = tools.call_tool(link, "find_character", {"text": "x" * 33})
        self.assertIn("at most", error)
        _r, error = tools.call_tool(link, "find_character", {"text": ""})
        self.assertIn("characters to look for", error)


if __name__ == "__main__":
    unittest.main()
