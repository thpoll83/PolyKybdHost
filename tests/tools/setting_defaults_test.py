"""The idle keys of the keycap preview show the value a new keyboard starts with.

`keycode_to_static_text()` builds these legends from the current setting, so
`lang_demo.STATIC_CALL_DEFAULTS` names the start value by hand. The first two tests
compare it with the firmware checkout beside this repo and skip without one. The last
one compares the shipped export with it and always runs.
"""
import os
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, os.path.join(ROOT, "tools"))

import lang_demo as ld  # noqa: E402
from polyhost.services import preview_data as pdata  # noqa: E402
from polyhost.util.fw_checkout import checkout_dir, fw_file  # noqa: E402


def _read(rel):
    path = pathlib.Path(fw_file(checkout_dir(), rel))
    if not path.exists():
        raise unittest.SkipTest(f"no firmware checkout with {rel}")
    return ld.strip_c_comments(path.read_text(encoding="utf-8"))


def _start_label(enum_prefix, default_macro, header, function):
    """The label the firmware's `function` draws for the start value."""
    text = _read(header)
    # The split72 is the keyboard of the preview; its branch comes first in state.h.
    name = re.search(rf"#\s*define\s+{default_macro}\s+({enum_prefix}\w+)", text).group(1)
    enum_text = _read(f"base/{enum_prefix.lower().rstrip('_')}.h")
    index = int(re.search(rf"\b{name}\s*=\s*(\d+)", enum_text).group(1))
    helper = _read("keys_com/keycode_helper.c")
    table = re.search(rf"{function}\(void\)\s*\{{.*?names\[\]\s*=\s*\{{(.*?)\}};",
                      helper, re.S).group(1)
    return re.findall(r"\w+_LBL\([^)]*\)", table)[index]


class StartValueTest(unittest.TestCase):

    def test_idle_timeout(self):
        self.assertEqual(
            ld.STATIC_CALL_DEFAULTS["idle_timeout_legend()"],
            _start_label("IDLE_TIMEOUT_", "POLY_DEFAULT_IDLE_TIMEOUT",
                         "base/idle_timeout.h", "idle_timeout_legend"))

    def test_idle_style(self):
        self.assertEqual(
            ld.STATIC_CALL_DEFAULTS["idle_style_legend()"],
            _start_label("IDLE_STYLE_", "POLY_DEFAULT_IDLE_STYLE",
                         "lib/system/state.h", "idle_style_legend"))

    def test_the_shipped_pictures_show_them(self):
        shipped = pdata.PreviewData()
        self.assertTrue(shipped.load(), shipped.reason)
        for key, call in (("KC_IDLE_TIMEOUT", "idle_timeout_legend()"),
                          ("KC_IDLE_STYLE", "idle_style_legend()")):
            value = re.findall(r'"([^"]*)"', ld.STATIC_CALL_DEFAULTS[call])[-1]
            drawn = "".join(map(chr, shipped.legends[key]))
            with self.subTest(key):
                self.assertIn(value, drawn)


if __name__ == "__main__":
    unittest.main()
