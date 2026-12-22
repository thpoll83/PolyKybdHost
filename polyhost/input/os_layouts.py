"""The keyboard layout of this computer's system that types a language's legends.

res/os_layouts.json names it for each built-in language and system. It is written by
scripts/gen_os_layouts.py from measured layouts. The helpers use it to select a layout and
to turn one on; the user starts that with a click in the offer window
(gui/os_layout_offer.py). ⚠️ No MCP tool and no control-socket method turns a layout on.
"""
import functools
import json
import logging
import pathlib

PATH = pathlib.Path(__file__).parent.parent / "res" / "os_layouts.json"


class LayoutError(Exception):
    """The layout could not be turned on. The text is for the user: an M_() template."""


@functools.lru_cache(maxsize=1)
def _table():
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logging.getLogger("PolyHost").warning("Cannot read %s: %s", PATH, e)
        return {}


def layout_of(lang, country, system):
    """The layout for "de", "DE" on "windows" (a KLID), "macos" (an input source ID without
    "com.apple.keylayout.") or "linux" ("ru+tt"); None without one."""
    return _table().get(f"{lang}{country}", {}).get(system)
