"""The keyboard layout of this computer's system that types a language's legends.

res/os_layouts.json names it for each built-in language and system. It is written by
scripts/gen_os_layouts.py from measured layouts. The helpers use it to select a layout and
to turn one on; the user starts that with a click in the offer window
(gui/os_layout_offer.py). res/layout_letters.json has the letters of each language and of each
system layout (scripts/gen_layout_letters.py). ⚠️ No MCP tool and no control-socket method turns a layout on.
"""
import functools
import json
import logging
import pathlib
from typing import NamedTuple

PATH = pathlib.Path(__file__).parent.parent / "res" / "os_layouts.json"
LETTERS_PATH = PATH.with_name("layout_letters.json")


class LayoutError(Exception):
    """The layout could not be turned on. The text is for the user: an M_() template."""


class SystemLayout(NamedTuple):
    """A layout of the system that is active for the user (InputHelper.system_layouts())."""
    id: str
    language: str            # the name of the language the system lists it under
    title: str               # the name of the layout itself
    needed: bool = False     # the system must keep it
    gone: bool = False       # removed already, but still loaded until the user signs out


@functools.lru_cache(maxsize=2)
def _table(path=PATH):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logging.getLogger("PolyHost").warning("Cannot read %s: %s", path, e)
        return {}


def layout_of(lang, country, system):
    """The layout for "de", "DE" on "windows" (a KLID), "macos" (an input source ID without
    "com.apple.keylayout.") or "linux" ("ru+tt"); None without one."""
    return _table().get(f"{lang}{country}", {}).get(system)


def missing_letters(lang, country, system, layout) -> str:
    """The letters of a language that `layout`, a name as layout_of() returns it, types on no
    key: "ғҙҡ". "" when it types all of them, when nothing is known about the layout, and for
    the language's own layout (Bulgarian on macOS lacks the rare ѝ)."""
    data, code = _table(LETTERS_PATH), f"{lang}{country}"
    needed = data.get("languages", {}).get(code, "")
    if isinstance(needed, dict):
        needed = needed.get(system, "")
    typed = data.get("layouts", {}).get(system, {}).get(layout)
    if typed is None or (code in data["own"][system] and layout == layout_of(lang, country, system)):
        return ""
    return "".join(c for c in needed if c not in typed)
