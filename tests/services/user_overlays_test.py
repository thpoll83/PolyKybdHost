"""The user's overlay sets (services/user_overlays.py): the store, the files the
real loader reads, and the mapping they are laid over."""
import os
import shutil
import tempfile
import unittest
import unittest.mock as mock

from polyhost.device.device_settings import DeviceSettings
from polyhost.device.im_converter import ImageConverter
from polyhost.device.keys import KeyCode, Modifier
from polyhost.services import overlay_preview
from polyhost.services import user_overlays as uo

BOX = [{"rect": [0, 0, 72, 40]}]


class StoreTest(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="polykybd-uo-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_save_list_load_remove(self):
        r = uo.save_set("Blender", [{"key": "F5", "drawing": BOX, "legend": False},
                                    {"key": "KC_A", "mods": ["ctrl"], "drawing": BOX}], self.root)
        self.assertEqual(r["placed"], [
            {"key": "KC_F5", "mods": [], "legend": False, "follow": "keycode"},
            {"key": "KC_A", "mods": ["CTRL"], "legend": True, "follow": "keycode"}])
        self.assertEqual(uo.list_sets(self.root), [{"app": "blender", "keys": 2}])
        self.assertEqual(len(uo.load_set("blender", self.root)["bindings"]), 2)
        self.assertTrue(uo.remove_set("blender", self.root))
        self.assertEqual(uo.list_sets(self.root), [])
        self.assertFalse(uo.remove_set("blender", self.root))

    def test_a_later_binding_for_the_same_key_replaces_the_earlier(self):
        uo.save_set("x", [{"key": "KC_Q", "drawing": BOX},
                          {"key": "KC_Q", "drawing": BOX, "legend": False}], self.root)
        bindings = uo.load_set("x", self.root)["bindings"]
        self.assertEqual(len(bindings), 1)
        self.assertFalse(bindings[0]["legend"])

    def test_the_limit_counts_the_set_that_results_from_a_merge(self):
        full = [{"key": k, "drawing": BOX} for k in ("KC_Q", "KC_W", "KC_E")]
        with mock.patch.object(uo, "MAX_BINDINGS", 3):
            uo.save_set("x", full, self.root)
            keep = uo.load_set("x", self.root)["bindings"]
            # A replacement in a full set leaves 3 bindings: accepted.
            uo.save_set("x", [{"key": "KC_W", "drawing": BOX, "legend": False}], self.root,
                        keep=keep)
            bindings = uo.load_set("x", self.root)["bindings"]
            self.assertEqual([b["key"] for b in bindings], ["KC_Q", "KC_W", "KC_E"])
            self.assertFalse(bindings[1]["legend"])
            # A 4th distinct binding is refused, and the stored set stays.
            with self.assertRaises(uo.UserOverlayError):
                uo.save_set("x", [{"key": "KC_R", "drawing": BOX}], self.root, keep=bindings)
        self.assertEqual(len(uo.load_set("x", self.root)["bindings"]), 3)

    def test_a_locked_file_is_replaced_on_a_later_try(self):
        # Windows: a send reading the PNG makes os.replace raise PermissionError.
        real, calls = os.replace, []
        def flaky(src, dst):
            calls.append(dst)
            if len(calls) <= 2:
                raise PermissionError(13, "in use", dst)
            return real(src, dst)
        with mock.patch.object(uo.os, "replace", side_effect=flaky), \
                mock.patch.object(uo.time, "sleep") as sleep:
            uo.save_set("x", [{"key": "KC_Q", "drawing": BOX}], self.root)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(len(uo.load_set("x", self.root)["bindings"]), 1)

    def test_a_file_that_stays_locked_fails_the_save(self):
        with mock.patch.object(uo.os, "replace", side_effect=PermissionError(13, "in use")), \
                mock.patch.object(uo.time, "sleep") as sleep:
            with self.assertRaises(PermissionError):
                uo.save_set("x", [{"key": "KC_Q", "drawing": BOX}], self.root)
        self.assertEqual(sleep.call_count, uo.REPLACE_TRIES - 1)
        self.assertIsNone(uo.load_set("x", self.root))

    def test_an_empty_set_is_removed(self):
        uo.save_set("x", [{"key": "KC_Q", "drawing": BOX}], self.root)
        uo.save_set("x", [], self.root)
        self.assertIsNone(uo.load_set("x", self.root))

    def test_the_files_carry_each_image_and_the_no_legend_keys(self):
        uo.save_set("x", [{"key": "KC_F5", "drawing": BOX, "legend": False},
                          {"key": "KC_A", "mods": ["CTRL"], "drawing": BOX},
                          {"key": "KC_Q", "mods": ["GUI", "SHIFT"], "drawing": BOX}], self.root)
        files = uo.files_for("x", self.root)
        self.assertEqual([os.path.basename(f) for f in files],
                         ["user_x.mods.png", "user_x.extra.mods.png"])
        conv = ImageConverter(DeviceSettings())
        self.assertTrue(conv.open(files[0]))
        self.assertEqual(set(conv.no_legend), {(0, KeyCode.KC_F5.value)})
        self.assertEqual(set(conv.extract_overlays(Modifier.NO_MOD)), {KeyCode.KC_F5.value})
        self.assertEqual(set(conv.extract_overlays(Modifier.CTRL)), {KeyCode.KC_A.value})
        conv = ImageConverter(DeviceSettings())
        self.assertTrue(conv.open(files[1]))
        self.assertEqual(set(conv.extract_overlays(Modifier.GUI_SHIFT)), {KeyCode.KC_Q.value})

    def test_the_star_set(self):
        uo.save_set("*", [{"key": "KC_ESC", "drawing": BOX}], self.root)
        self.assertEqual([os.path.basename(f) for f in uo.star_files(self.root)],
                         ["user__all.mods.png"])
        self.assertEqual(uo.list_sets(self.root)[0]["app"], "*")

    def test_refusals(self):
        for app in ("../evil", "a/b", "a,b", "", "x" * 70, None, "C:\\x", ".hidden"):
            with self.assertRaises(uo.UserOverlayError, msg=repr(app)):
                uo.save_set(app, [{"key": "KC_Q", "drawing": BOX}], self.root)
        for b in ({"key": "MO(1)", "drawing": BOX}, {"key": "KC_NOPE", "drawing": BOX},
                  {"key": "KC_Q", "drawing": []}, {"key": "KC_Q", "drawing": BOX, "mods": ["HYPER"]},
                  {"key": "KC_Q", "drawing": BOX, "legend": "no"},
                  {"key": "KC_Q", "drawing": BOX, "path": "/etc/passwd"}, "KC_Q"):
            with self.assertRaises(uo.UserOverlayError, msg=repr(b)):
                uo.save_set("x", [b], self.root)
        self.assertEqual(os.listdir(self.root), [])

    def test_names_that_differ_only_in_punctuation_get_their_own_sets(self):
        uo.save_set("my.tool", [{"key": "KC_Q", "drawing": BOX}], self.root)
        uo.save_set("my-tool", [{"key": "KC_W", "drawing": BOX}], self.root)
        self.assertEqual(uo.list_sets(self.root), [{"app": "my-tool", "keys": 1},
                                                   {"app": "my.tool", "keys": 1}])
        self.assertNotEqual(uo.slug("my.tool"), uo.slug("my-tool"))
        self.assertNotEqual(uo.slug("_all"[1:]), uo.slug("*"))

    def test_a_malformed_set_file_hides_no_other_set(self):
        uo.save_set("good", [{"key": "KC_Q", "drawing": BOX}], self.root)
        os.makedirs(os.path.join(self.root, "bad"))
        with open(os.path.join(self.root, "bad", uo.SET_FILE), "w", encoding="utf-8") as f:
            f.write("- just\n- a list\n")
        self.assertEqual(uo.list_sets(self.root), [{"app": "good", "keys": 1}])

    def test_a_failed_draw_leaves_the_previous_set(self):
        uo.save_set("x", [{"key": "KC_Q", "drawing": BOX}], self.root)
        with mock.patch.object(uo, "_write_files", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                uo.save_set("x", [{"key": "KC_W", "drawing": BOX}], self.root)
        self.assertEqual(uo.load_set("x", self.root)["bindings"][0]["key"], "KC_Q")

    def test_an_app_name_stays_inside_the_folder(self):
        uo.save_set("my tool.exe", [{"key": "KC_Q", "drawing": BOX}], self.root)
        for path in uo.files_for("my tool.exe", self.root):
            self.assertTrue(os.path.realpath(path).startswith(os.path.realpath(self.root)))


class ExpiryTest(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="polykybd-uo-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.lasting = [{"rect": [0, 0, 4, 4], "fill": True}]

    def _bindings(self, app="x"):
        return uo.load_set(app, self.root)["bindings"]

    def _merge(self, bindings, at, app="x"):
        keep = (uo.load_set(app, self.root) or {}).get("bindings") or []
        return uo.save_set(app, bindings, self.root, keep=keep, expires_at=at)

    def test_a_timed_binding_ends_and_the_lasting_one_comes_back(self):
        uo.save_set("x", [{"key": "KC_Q", "drawing": self.lasting}], self.root)
        placed = self._merge([{"key": "KC_Q", "drawing": BOX, "legend": False}], 100.0)
        self.assertEqual(placed["placed"][0]["expires_at"], 100.0)
        b = self._bindings()
        self.assertEqual(len(b), 1)
        self.assertEqual(b[0]["restore"]["drawing"], self.lasting)
        self.assertEqual(uo.next_expiry(self.root), 100.0)
        self.assertEqual(uo.expire(99.0, self.root), {"changed": [], "failed": [], "next_at": 100.0, "later_at": 100.0})
        self.assertEqual(uo.expire(100.0, self.root),
                         {"changed": ["x"], "failed": [], "next_at": None, "later_at": None})
        b = self._bindings()
        self.assertEqual(b, [{"key": "KC_Q", "mods": [], "drawing": self.lasting,
                              "legend": True}])
        self.assertIsNone(uo.next_expiry(self.root))

    def test_a_timed_binding_on_an_empty_key_is_removed(self):
        self._merge([{"key": "KC_Q", "drawing": BOX}], 50.0, app="*")
        self.assertTrue(uo.star_files(self.root))
        self.assertEqual(uo.expire(60.0, self.root)["changed"], ["*"])
        self.assertEqual(uo.list_sets(self.root), [])       # the empty set is removed

    def test_a_second_timed_binding_restores_the_lasting_one_not_the_first(self):
        uo.save_set("x", [{"key": "KC_Q", "drawing": self.lasting}], self.root)
        self._merge([{"key": "KC_Q", "drawing": BOX}], 100.0)
        self._merge([{"key": "KC_Q", "drawing": BOX, "legend": False}], 200.0)
        b = self._bindings()
        self.assertEqual(b[0]["expires_at"], 200.0)
        self.assertEqual(b[0]["restore"]["drawing"], self.lasting)
        self.assertNotIn("restore", b[0]["restore"])
        uo.expire(200.0, self.root)
        self.assertEqual(self._bindings()[0]["drawing"], self.lasting)

    def test_other_keys_and_timed_keys_not_due_stay(self):
        uo.save_set("x", [{"key": "KC_A", "drawing": BOX}], self.root)
        self._merge([{"key": "KC_Q", "drawing": BOX}], 100.0)
        self._merge([{"key": "KC_W", "drawing": BOX}], 300.0)
        self.assertEqual(uo.expire(150.0, self.root),
                         {"changed": ["x"], "failed": [], "next_at": 300.0, "later_at": 300.0})
        self.assertEqual([b["key"] for b in self._bindings()], ["KC_A", "KC_W"])

    def test_a_lasting_binding_replaces_a_timed_one(self):
        self._merge([{"key": "KC_Q", "drawing": BOX}], 100.0)
        uo.save_set("x", [{"key": "KC_Q", "drawing": self.lasting}], self.root,
                    keep=self._bindings())
        self.assertNotIn("expires_at", self._bindings()[0])
        self.assertEqual(uo.expire(1000.0, self.root)["changed"], [])

    def test_a_set_that_cannot_be_written_keeps_its_due_time(self):
        self._merge([{"key": "KC_Q", "drawing": BOX}], 100.0)
        self._merge([{"key": "KC_W", "drawing": BOX}], 300.0)
        with mock.patch.object(uo, "save_set", side_effect=PermissionError("in use")):
            self.assertEqual(uo.expire(150.0, self.root),
                             {"changed": [], "failed": ["x"], "next_at": 100.0,
                              "later_at": 300.0})
        self.assertEqual(len(self._bindings()), 2)          # nothing lost
        self.assertEqual(uo.expire(150.0, self.root),
                         {"changed": ["x"], "failed": [], "next_at": 300.0, "later_at": 300.0})

    def test_a_set_removed_before_its_folder_failed_counts_as_changed(self):
        self._merge([{"key": "KC_Q", "drawing": BOX}], 100.0)

        def half_remove(app, bindings, root=None, *a, **k):
            os.remove(os.path.join(uo.set_dir(app, root), uo.SET_FILE))
            raise PermissionError("folder in use")

        with mock.patch.object(uo, "save_set", half_remove):
            self.assertEqual(uo.expire(150.0, self.root),
                             {"changed": ["x"], "failed": [], "next_at": None,
                              "later_at": None})

    def test_images_left_without_set_yaml_are_not_sent(self):
        self._merge([{"key": "KC_Q", "drawing": BOX}], 100.0, app="*")
        self.assertTrue(uo.star_files(self.root))
        os.remove(os.path.join(uo.set_dir("*", self.root), uo.SET_FILE))
        self.assertTrue(any(f.endswith(".png") for f in os.listdir(uo.set_dir("*", self.root))))
        self.assertEqual(uo.star_files(self.root), [])
        self.assertEqual(uo.files_for("*", self.root), [])

    def test_stored_fields_are_checked(self):
        lasting = {"key": "KC_Q", "drawing": BOX}
        for b in ({**lasting, "expires_at": "soon"}, {**lasting, "expires_at": True},
                  {**lasting, "expires_at": 0},
                  {**lasting, "restore": lasting},                       # without expires_at
                  {**lasting, "expires_at": 5.0, "restore": {"key": "KC_W", "drawing": BOX}},
                  {**lasting, "expires_at": 5.0,
                   "restore": {**lasting, "expires_at": 4.0}}):
            with self.assertRaises(uo.UserOverlayError, msg=repr(b)):
                uo.check_binding(b)
        # A new binding cannot bring its own expiry or restore.
        with self.assertRaises(uo.UserOverlayError):
            uo.save_set("x", [{**lasting, "expires_at": 9.0}], self.root, expires_at=5.0)


class MergeTest(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="polykybd-uo-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.shipped = {
            "chrome,google chrome": {
                "overlay": ["chrome.mods.png"],
                "urls-contains": {"miro.com": {"overlay": "miro.mods.png"}},
                "os": {"macos": {"overlay": ["chrome_mac.mods.png"]}},
            },
            "term": {"titles-contains": {"nano": {"overlay": ["nano.mods.png"]}}},
        }

    def test_a_user_set_is_laid_over_every_route_of_the_shipped_entry(self):
        uo.save_set("google chrome", [{"key": "KC_Q", "drawing": BOX}], self.root)
        mine = uo.files_for("google chrome", self.root)
        merged = uo.merged_mapping(self.shipped, self.root)
        entry = merged["chrome,google chrome"]
        self.assertEqual(entry["overlay"], ["chrome.mods.png"] + mine)
        self.assertEqual(entry["urls-contains"]["miro.com"]["overlay"], ["miro.mods.png"] + mine)
        self.assertEqual(entry["os"]["macos"]["overlay"], ["chrome_mac.mods.png"] + mine)
        # The shipped dict is unchanged.
        self.assertEqual(self.shipped["chrome,google chrome"]["overlay"], ["chrome.mods.png"])

    def test_an_entry_without_its_own_overlay_gets_one(self):
        uo.save_set("term", [{"key": "KC_Q", "drawing": BOX}], self.root)
        entry = uo.merged_mapping(self.shipped, self.root)["term"]
        self.assertEqual(entry["overlay"], uo.files_for("term", self.root))
        self.assertEqual(entry["titles-contains"]["nano"]["overlay"][0], "nano.mods.png")

    def test_a_new_app_gets_its_own_entry_and_the_star_set_none(self):
        uo.save_set("mytool", [{"key": "KC_Q", "drawing": BOX}], self.root)
        uo.save_set("*", [{"key": "KC_ESC", "drawing": BOX}], self.root)
        merged = uo.merged_mapping(self.shipped, self.root)
        self.assertEqual(merged["mytool"], {"overlay": uo.files_for("mytool", self.root)})
        self.assertNotIn("*", merged)

    def test_the_preview_finds_the_entry_by_one_of_its_names(self):
        self.assertEqual(overlay_preview.entry_key("google chrome", self.shipped),
                         "chrome,google chrome")
        self.assertIsNone(overlay_preview.entry_key("nothing", self.shipped))


if __name__ == "__main__":
    unittest.main()
