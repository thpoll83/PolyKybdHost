"""Install a user language, or a built-in one that macOS has no layout for, as a keyboard
layout on macOS, without administrator rights.

⚠️ Only the user's own click in a PolyHost window installs a layout. No MCP tool and no
control-socket method calls this module (maintainer's decision, 2026-12-22).

install() writes one bundle for each language to ~/Library/Keyboard Layouts, tells macOS
about it (TISRegisterInputSource) and asks to enable it. No logout is needed. macOS asks the
user to confirm a new layout: a window with OK on macOS 13, System Settings > Keyboard on
macOS 15 (measured, polykybd-claude docs/investigations/cldr-keyboard/proposals/
route-b-feasibility.md). ⚠️ Do not enable it through the com.apple.HIToolbox preferences:
that skips the user's consent. A changed layout stays enabled.

⚠️ Text Input Source Services belong on the main thread: IN_THREAD is False.
"""
import ctypes
import logging
import os
import plistlib
import re
import shutil

from polyhost.i18n import M_
from polyhost.input import macos_input_source as tis
from polyhost.services import builtin_layout, mac_layout
from polyhost.services.mac_layout import MacLayoutError

log = logging.getLogger("PolyHost")

_CONFIRM = M_("macOS asks to add the keyboard layout; confirm that, then choose the language on "
              "the keyboard again")
_BY_HAND = M_("add the layout {name} in the keyboard settings of your desktop")

#: The names input_helper.InputHelper and gui/user_layout_dialog.py use, as in xkb_install.
ERROR = MacLayoutError
IN_THREAD = False
#: The user cannot name a layout: the name is a part of the id of the input source.
NAMES = False
layout_name = mac_layout.layout_name


def unsupported() -> str:
    return tis.bridge_error() or ""


def desktop():
    """The input sources can always be changed from here."""
    return tis


def needs_login(_tag) -> bool:
    return False


# ---- What a system layout types -----------------------------------------------------------

def _prepare(carbon):
    ptr, u32, u16 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint16
    carbon.UCKeyTranslate.argtypes = [ptr, u16, u16, u32, u32, u32, ctypes.POINTER(u32),
                                      ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                                      ctypes.POINTER(u16)]
    carbon.UCKeyTranslate.restype = ctypes.c_int32
    carbon.LMGetKbdType.restype = ctypes.c_uint8
    carbon.LMGetKbdType.argtypes = []


def _translate(carbon, data, code, mods):
    """What a key types; a dead key gives its accent (kUCKeyTranslateNoDeadKeysMask)."""
    dead, n = ctypes.c_uint32(0), ctypes.c_ulong(0)
    out = (ctypes.c_uint16 * 8)()
    if carbon.UCKeyTranslate(data, code, 0, mods, carbon.LMGetKbdType(), 1, ctypes.byref(dead), 8,
                             ctypes.byref(n), out):
        return ""
    text = bytes(out)[:n.value * 2].decode("utf-16-le", "replace")
    return text if text.isprintable() else ""


def read_layout(source_id) -> dict | None:
    """mac_layout.us_keys() of an input source, None when it has no layout data."""
    bridge = tis._load()
    if not bridge:
        return None
    cf, carbon = bridge
    _prepare(carbon)
    cf.CFDataGetBytePtr.argtypes, cf.CFDataGetBytePtr.restype = [ctypes.c_void_p], ctypes.c_void_p
    out = {}

    def read(src):
        data = tis._prop(carbon, src, "kTISPropertyUnicodeKeyLayoutData")
        if data:
            data = cf.CFDataGetBytePtr(ctypes.c_void_p(data))
            # modifierKeyState is EventModifiers >> 8: Shift 2, Caps Lock 4, Option 8.
            for code in set(mac_layout.CODES.values()):
                out[code] = tuple(_translate(carbon, data, code, m) for m in (0, 2, 4, 8, 10))
        return 0
    tis.with_source(source_id, read)
    return out or None


def generate(tag, keys, override=False):
    """The mac_layout.Layout of a language, on the base layout of this system."""
    def read(layout):
        return read_layout("com.apple.keylayout." + layout) or mac_layout.us_keys()
    return mac_layout.generate(tag, keys, override, read)


# ---- Install and remove -------------------------------------------------------------------

def folder() -> str:
    return os.path.expanduser("~/Library/Keyboard Layouts")


def _bundle(tag):
    return os.path.join(folder(), f"polykybd-{layout_name(tag)[len(mac_layout.BUNDLE_PREFIX):]}.bundle")


def installed(tag) -> str | None:
    """The .keylayout text of the installed layout, None without one."""
    try:
        with open(_find_file(_bundle(tag)), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _find_file(bundle):
    """The .keylayout in a bundle: its file name is the name of the layout."""
    resources = os.path.join(bundle, "Contents", "Resources")
    return next((os.path.join(resources, n) for n in sorted(os.listdir(resources))
                 if n.endswith(".keylayout")), resources)


def installed_tags() -> list[str]:
    tags = []
    try:
        names = sorted(os.listdir(folder()))
    except OSError:
        return []
    for name in names:
        if not (name.startswith("polykybd-") and name.endswith(".bundle")):
            continue
        try:
            with open(_find_file(os.path.join(folder(), name)), encoding="utf-8") as f:
                found = re.search(r"<!-- ([A-Za-z0-9-]+): written by PolyKybdHost", f.read(500))
        except OSError:
            continue
        if found and os.path.basename(_bundle(found.group(1))) == name:
            tags.append(found.group(1))
    return tags


def write_bundle(layout, bundle):
    """The layout as a bundle. Without a TISInputSourceID: with one, macOS 15 reported two
    ids for one layout."""
    resources = os.path.join(bundle, "Contents", "Resources")
    os.makedirs(resources)
    with open(os.path.join(resources, layout.name + ".keylayout"), "w", encoding="utf-8") as f:
        f.write(layout.text)
    with open(os.path.join(bundle, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump({"CFBundleIdentifier": layout_name(layout.tag),
                       "CFBundleName": layout.name, "CFBundleVersion": "1",
                       "CFBundlePackageType": "BNDL",
                       "KLInfo_" + layout.name: {
                           "TISIntendedLanguage": builtin_layout.language_tag(layout.tag),
                           "TICapsLockLanguageSwitchCapable": False}}, f)


def install(layout) -> str:
    """Install a mac_layout.Layout and ask macOS to enable it. Returns "" when it is enabled,
    else what the user has to do. Raises MacLayoutError when nothing was installed."""
    if (why := unsupported()):
        raise MacLayoutError(why)
    bundle = _bundle(layout.tag)
    new, old = bundle + ".new", bundle + ".old"
    try:
        for leftover in (new, old):
            shutil.rmtree(leftover, ignore_errors=True)
        write_bundle(layout, new)
        if os.path.isdir(bundle):
            os.rename(bundle, old)
        os.rename(new, bundle)
        shutil.rmtree(old, ignore_errors=True)
    except OSError as e:
        if os.path.isdir(old) and not os.path.exists(bundle):
            os.rename(old, bundle)
        shutil.rmtree(new, ignore_errors=True)
        raise MacLayoutError(f"cannot write {bundle}: {e}") from None
    error = tis.register_input_source(bundle)
    source = find_source(layout.tag, every=True)
    if source is None:
        log.warning("macOS does not list %s: %s", bundle, error)
        return _BY_HAND.format(name=layout.name)
    if find_source(layout.tag) is None:
        done, error = tis.enable_input_source(source["id"])
        if not done:
            log.warning("Enabling %s: %s", source["id"], error)
            return _BY_HAND.format(name=layout.name)
        if find_source(layout.tag) is None:
            return _CONFIRM
    return ""


def find_source(tag, every=False):
    """The input source of a language's layout among the enabled ones, or with `every` among
    all of them; None without one."""
    sources, _error = tis.list_input_sources(every=every)
    start = layout_name(tag) + ".keylayout."
    return next((s for s in sources if s["id"].startswith(start)), None)


def is_ours(source) -> bool:
    return (source.get("id") or "").startswith(mac_layout.BUNDLE_PREFIX)


def remove(tag) -> None:
    """Disable the layout of a language tag and delete its bundle."""
    source = find_source(tag)
    if source is not None:
        done, error = tis.disable_input_source(source["id"])
        if not done:
            log.warning("Disabling %s: %s", source["id"], error)
    try:
        shutil.rmtree(_bundle(tag))
    except FileNotFoundError:
        pass
    except OSError as e:
        raise MacLayoutError(f"cannot remove the layout: {e}") from None
