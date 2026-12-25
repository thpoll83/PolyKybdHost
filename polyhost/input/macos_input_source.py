"""macOS input-source switching through Text Input Source Services (TIS).

⚠️ **Not `languagesetup`**: that sets the system UI language, needs a
password dialog every call and applies at next login. A language key means
"select the German input source": `TISSelectInputSource`, no privileges,
immediate.

**No new dependency and no pyobjc.** TIS lives in Carbon/HIToolbox, which
pyobjc does not wrap, so it and the CoreFoundation return values go through
`ctypes`.

⚠️ **UNMEASURED ON REAL HARDWARE.** `pick_input_source` and its table are
tested offline (`tests/input/macos_input_source_test.py`); the ctypes calls
have not run on a live Mac. Nothing raises: entry points return a reason
string.

`TISSelectInputSource` only selects a source the user has **enabled** in
System Settings → Keyboard → Input Sources; a miss logs the enabled list.
"""

from __future__ import annotations

import ctypes
import os

from polyhost.input.os_layouts import layout_of

_CF_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_CARBON_PATH = "/System/Library/Frameworks/Carbon.framework/Carbon"

_UTF8 = 0x08000100          # kCFStringEncodingUTF8
_KEYBOARD_CATEGORY = "TISCategoryKeyboardInputSource"

#: Disambiguation hints, keyed by the PolyKybd ``(lang, country)`` pair: input-source
#: ID suffixes (after ``com.apple.keylayout.``) in preference order.
#:
#: Used when the layout of res/os_layouts.json is not enabled, and ONLY to choose among
#: sources that already match the LANGUAGE: macOS reports
#: languages without a region ("U.S.", "British", "Dvorak" all answer ``("en",)``).
#: A wrong entry costs at worst the wrong regional variant, so a few common cases
#: are enough.
_ID_HINTS = {
    ("en", "US"): ("US", "USExtended", "ABC"),
    ("en", "GB"): ("British", "British-PC"),
    ("de", "DE"): ("German", "German-DIN-2137"),
    ("de", "AT"): ("Austrian", "German"),
    ("de", "CH"): ("SwissGerman",),
    ("fr", "FR"): ("French", "French-numerical", "AZERTY"),
    ("fr", "CH"): ("SwissFrench",),
    ("fr", "CA"): ("Canadian-CSA", "CanadianFrench"),
    ("fr", "BE"): ("Belgian",),
    ("nl", "BE"): ("Belgian",),
    ("nl", "NL"): ("Dutch",),
    ("it", "IT"): ("Italian-Pro", "Italian"),
    # Brazilian-ABNT2 first: the keycap legends follow its Option layer (qmk
    # lang/altgr_levels.yaml, dumped on a Mac; ₢ on Option+C, where Brazilian types ç).
    ("pt", "BR"): ("Brazilian-ABNT2", "Brazilian"),
    ("pt", "PT"): ("Portuguese",),
    ("es", "ES"): ("Spanish-ISO", "Spanish"),
    ("es", "MX"): ("LatinAmerican",),
    ("sv", "SE"): ("Swedish-Pro", "Swedish"),
    ("nb", "NO"): ("Norwegian",),
    ("no", "NO"): ("Norwegian",),
    # Polish (Programmers) is Apple "Polish Pro"; Polish (214) is Apple "Polish",
    # the QWERTZ one. pz-PL reaches the Polish sources through its fold onto pl-PL,
    # so its hint is looked up under the REQUESTED tag (see step 4).
    ("pl", "PL"): ("PolishPro",),
    ("pz", "PL"): ("Polish",),
    # The second layouts of Serbian, Turkish, Bulgarian and Greek work as pz-PL does.
    # Their first layouts need a hint too, or the first enabled source would be taken.
    ("sr", "RS"): ("Serbian",),
    ("rl", "RS"): ("Serbian-Latin",),
    ("tr", "TR"): ("Turkish-QWERTY-PC", "Turkish-QWERTY"),
    ("tf", "TR"): ("Turkish-Standard", "Turkish"),
    ("bg", "BG"): ("Bulgarian",),
    ("bp", "BG"): ("Bulgarian-Phonetic",),
    ("el", "GR"): ("Greek",),
    ("gp", "GR"): ("GreekPolytonic",),
}



# ----------------------------------------------------------------------
# Matching (pure — no macOS needed, and selftested)
# ----------------------------------------------------------------------

def normalize_tag(lang, country):
    """Build an IETF-ish tag from a PolyKybd ``lang``/``country`` pair.

    ⚠️ `get_lang_and_country` can return ``"-US"`` or ``""`` for debug-menu text,
    so non-letters are stripped (``"en--US"`` would match nothing)."""
    lang = "".join(c for c in (lang or "") if c.isalpha()).lower()
    country = "".join(c for c in (country or "") if c.isalpha()).upper()
    return f"{lang}-{country}" if lang and country else lang


def _source_id_suffix(source_id):
    return (source_id or "").rsplit(".", 1)[-1]


def pick_input_source(sources, lang, country, alternatives=None, hint_key=None):
    """Choose the enabled input source that best matches ``lang``/``country``.

    ``sources``: dicts from `list_input_sources` (``id``, ``name``,
    ``languages``, ``selectable``). Returns the chosen dict, or None when no
    enabled source speaks the language or a compatible layout.

    ``alternatives``: the compatible-layout IETF tags for this COUNTRY from
    `res/forced_country_match_macos.txt` (`LangComp("macos")`). About 60 of the
    156 layouts fold onto another country's layout (Tahitian on French, Swahili
    on US), and macOS has no source for those languages; step 4 handles them.

    ⚠️ The tags are in this matcher's vocabulary, hence the macOS copy of that
    file (the Linux one names xkb codes like `latam`).

    ⚠️ **A FALLBACK, below the language match**: `zh-TW` folds onto US, but a
    Zhuyin IME reporting `zh-Hant` should win."""
    lang = "".join(c for c in (lang or "") if c.isalpha()).lower()
    country = "".join(c for c in (country or "") if c.isalpha()).upper()
    if not lang:
        return None
    tag = f"{lang}-{country}" if country else lang

    usable = [s for s in sources if s.get("selectable", True)]

    # 0. The layout that the keycap legends are compared with (os_layouts.py).
    reference = layout_of(lang, country, "macos")
    for src in usable:
        if reference and src.get("id") == f"com.apple.keylayout.{reference}":
            return src

    # 1. A source naming the full region tag. Compared in lower case on BOTH
    #    sides: some sources' metadata uses a lower-case region.
    tag_lower = tag.lower()
    for src in usable:
        if any((l or "").lower() == tag_lower for l in src.get("languages") or ()):
            return src

    # 2. Sources whose PRIMARY language is the one asked for, ordered by the
    #    hint table when it has something to say about this country.
    primary = [s for s in usable
               if ((s.get("languages") or [""])[0] or "")[:2].lower() == lang]
    if primary:
        for suffix in _ID_HINTS.get(hint_key or (lang, country), ()):
            for src in primary:
                if _source_id_suffix(src.get("id")) == suffix:
                    return src
        return primary[0]

    # 3. A source that lists the language anywhere (a multi-language IME).
    for src in usable:
        if any((l or "")[:2].lower() == lang for l in src.get("languages") or ()):
            return src

    # 4. The compatible layouts the file lists for this country, in its order
    #    (own layout first, then folds). Each candidate recurses WITHOUT
    #    alternatives, so the walk is one level deep and symmetric pairs
    #    (`de=…,de-AT` / `at=…,de-DE`) cannot loop.
    for tag in alternatives or ():
        alt_lang, _, alt_country = (tag or "").partition("-")
        if not alt_lang or (alt_lang.lower() == lang
                            and alt_country.upper() == country):
            continue
        # A layout that exists only as a fold (pz-PL on the Polish sources) keeps
        # its own hint, so the fold picks its variant rather than the first one.
        own = (lang, country) if (lang, country) in _ID_HINTS else None
        found = pick_input_source(usable, alt_lang, alt_country, hint_key=own)
        if found is not None:
            return found
    return None


def tag_for_source(source):
    """The language tag a source reports, for comparison and for the menu."""
    if not source:
        return None
    langs = source.get("languages") or []
    return langs[0] if langs else None


# ----------------------------------------------------------------------
# The ctypes bridge (macOS only)
# ----------------------------------------------------------------------

_bridge = None          # (cf, carbon) once loaded
_bridge_error = None    # why it could not be loaded


def _load():
    """Load CoreFoundation + Carbon and pin the signatures. Never raises."""
    global _bridge, _bridge_error
    if _bridge is not None or _bridge_error is not None:
        return _bridge
    try:
        cf = ctypes.cdll.LoadLibrary(_CF_PATH)
        carbon = ctypes.cdll.LoadLibrary(_CARBON_PATH)

        # Pinning argtypes/restype is not optional: on 64-bit a pointer
        # returned through the default `int` restype is truncated, which is a
        # crash rather than a wrong answer.
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
                                          ctypes.c_long, ctypes.c_uint32]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None

        carbon.TISCreateInputSourceList.argtypes = [ctypes.c_void_p, ctypes.c_bool]
        carbon.TISCreateInputSourceList.restype = ctypes.c_void_p
        carbon.TISCopyCurrentKeyboardInputSource.argtypes = []
        carbon.TISCopyCurrentKeyboardInputSource.restype = ctypes.c_void_p
        carbon.TISGetInputSourceProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        carbon.TISGetInputSourceProperty.restype = ctypes.c_void_p
        carbon.TISEnableInputSource.argtypes = [ctypes.c_void_p]
        carbon.TISEnableInputSource.restype = ctypes.c_int32
        carbon.TISDisableInputSource.argtypes = [ctypes.c_void_p]
        carbon.TISDisableInputSource.restype = ctypes.c_int32
        carbon.TISRegisterInputSource.argtypes = [ctypes.c_void_p]
        carbon.TISRegisterInputSource.restype = ctypes.c_int32
        cf.CFURLCreateFromFileSystemRepresentation.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool]
        cf.CFURLCreateFromFileSystemRepresentation.restype = ctypes.c_void_p
        carbon.TISSelectInputSource.argtypes = [ctypes.c_void_p]
        carbon.TISSelectInputSource.restype = ctypes.c_int32

        _bridge = (cf, carbon)
    except (OSError, AttributeError) as ex:
        _bridge_error = f"{type(ex).__name__}: {ex}"
        _bridge = None
    return _bridge


def bridge_error():
    """The reason the TIS bridge is unusable, or None once it has loaded."""
    _load()
    return _bridge_error


def _cfstr(cf, ptr):
    """CFStringRef -> str (None for NULL or an undecodable string)."""
    if not ptr:
        return None
    buf = ctypes.create_string_buffer(1024)
    if not cf.CFStringGetCString(ctypes.c_void_p(ptr), buf, len(buf), _UTF8):
        return None
    return buf.value.decode("utf-8", "replace")


def _cfstr_list(cf, ptr):
    """CFArrayRef of CFStringRef -> list[str] ([] for NULL)."""
    if not ptr:
        return []
    out = []
    for i in range(cf.CFArrayGetCount(ctypes.c_void_p(ptr))):
        text = _cfstr(cf, cf.CFArrayGetValueAtIndex(ctypes.c_void_p(ptr), i))
        if text:
            out.append(text)
    return out


def _prop(carbon, src, key_name):
    """Read one TIS property. The key is a CFStringRef exported as a global
    symbol by the framework, so it is read out of the loaded image rather than
    constructed. Properties follow the CF **get** rule: not owned, not
    released."""
    key = _global_string(carbon, key_name)
    if key is None:
        return None
    return carbon.TISGetInputSourceProperty(ctypes.c_void_p(src), ctypes.c_void_p(key))


def _describe(cf, carbon, src):
    """One input source as a plain dict (no pointers escape this module)."""
    return {
        "id": _cfstr(cf, _prop(carbon, src, "kTISPropertyInputSourceID")),
        "name": _cfstr(cf, _prop(carbon, src, "kTISPropertyLocalizedName")),
        "languages": _cfstr_list(
            cf, _prop(carbon, src, "kTISPropertyInputSourceLanguages")),
        "selectable": _is_true(
            cf, _prop(carbon, src, "kTISPropertyInputSourceIsSelectCapable")),
    }


def _keyboard_category(cf, carbon):
    """The value of `kTISCategoryKeyboardInputSource`.

    Read out of the framework rather than hardcoded, because the comparison it
    feeds DROPS every source that disagrees — a constant that ever changed
    would empty the list rather than merely mislabel it. The literal is the
    fallback for a build that does not export the symbol."""
    return _cfstr(cf, _global_string(carbon, "kTISCategoryKeyboardInputSource")) \
        or _KEYBOARD_CATEGORY


def _global_string(lib, name):
    """A CFStringRef exported as a global symbol, or None if absent."""
    try:
        return ctypes.c_void_p.in_dll(lib, name).value
    except ValueError:
        return None


def _is_true(cf, ptr):
    """CFBooleanRef -> bool by POINTER identity against `kCFBooleanTrue`.

    `bool()` is true for both values (non-NULL objects). A missing property
    counts as True: defaulting to False would empty the candidate list if macOS
    dropped the key."""
    if not ptr:
        return True
    true_ptr = _global_string(cf, "kCFBooleanTrue")
    if true_ptr is None:
        return True
    return ptr == true_ptr


def list_input_sources(every=False):
    """Enumerate the ENABLED keyboard input sources, or with `every` all of them.

    Returns ``(sources, error)``; the list is ALWAYS a list, empty when `error`
    is set. ⚠️ Not ``(ok, value_or_reason)``: a type that depends on the flag
    lets a caller iterate a string (CodeQL alert 357).

    ``False`` as the second argument of `TISCreateInputSourceList` limits the
    list to enabled sources; selecting a non-enabled one does nothing."""
    bridge = _load()
    if not bridge:
        return [], f"Text Input Source Services unavailable ({_bridge_error})"
    cf, carbon = bridge
    arr = carbon.TISCreateInputSourceList(None, every)
    if not arr:
        return [], "TISCreateInputSourceList returned no input sources"
    try:
        sources = []
        for i in range(cf.CFArrayGetCount(ctypes.c_void_p(arr))):
            src = cf.CFArrayGetValueAtIndex(ctypes.c_void_p(arr), i)
            if not src:
                continue
            category = _cfstr(
                cf, _prop(carbon, src, "kTISPropertyInputSourceCategory"))
            if category and category != _keyboard_category(cf, carbon):
                continue
            info = _describe(cf, carbon, src)
            if info["id"]:
                sources.append(info)
        return sources, None
    finally:
        # TISCreateInputSourceList follows the CF **create** rule, so this call
        # owns the array. The per-source dicts above hold no pointers into it.
        cf.CFRelease(ctypes.c_void_p(arr))


def current_input_source():
    """The keyboard input source in effect right now.

    Returns ``(source, error)``: a dict, or None with the reason."""
    bridge = _load()
    if not bridge:
        return None, f"Text Input Source Services unavailable ({_bridge_error})"
    cf, carbon = bridge
    src = carbon.TISCopyCurrentKeyboardInputSource()
    if not src:
        return None, "TISCopyCurrentKeyboardInputSource returned nothing"
    try:
        return _describe(cf, carbon, src), None
    finally:
        cf.CFRelease(ctypes.c_void_p(src))


def select_input_source(source_id):
    """Select the enabled keyboard input source with this ID."""
    return _call_on_source("TISSelectInputSource", source_id, every=False)


def enable_input_source(source_id):
    """Add an input source to the enabled ones. macOS asks the user nothing for a layout
    of its own; a layout from elsewhere stays disabled until the user confirms it."""
    return _call_on_source("TISEnableInputSource", source_id, every=True)


def disable_input_source(source_id):
    """Take an input source out of the enabled ones."""
    return _call_on_source("TISDisableInputSource", source_id, every=False)


def register_input_source(path):
    """Tell macOS about a new or changed keyboard layout bundle. None, or the error."""
    bridge = _load()
    if not bridge:
        return _bridge_error
    cf, carbon = bridge
    raw = os.fsencode(path)
    url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), True)
    if not url:
        return f"no URL for {path}"
    try:
        status = carbon.TISRegisterInputSource(ctypes.c_void_p(url))
    finally:
        cf.CFRelease(ctypes.c_void_p(url))
    return f"TISRegisterInputSource failed with OSStatus {status}" if status else None


def _call_on_source(function, source_id, every):
    """Call a TIS function with the source of this ID. Returns ``(done, error)``."""
    status, error = with_source(
        source_id, lambda src: getattr(_load()[1], function)(ctypes.c_void_p(src)), every)
    if error is None and status != 0:
        error = f"{function}({source_id}) failed with OSStatus {status}"
    return error is None, error


def with_source(source_id, use, every=True):
    """``(use(source pointer), None)`` for the source with this ID, or ``(None, error)``.

    The source is re-found here rather than carried in from a previous
    enumeration, so no `TISInputSourceRef` ever outlives the CFArray that owns
    it."""
    bridge = _load()
    if not bridge:
        return None, f"Text Input Source Services unavailable ({_bridge_error})"
    cf, carbon = bridge
    arr = carbon.TISCreateInputSourceList(None, every)
    if not arr:
        return None, "TISCreateInputSourceList returned no input sources"
    try:
        for i in range(cf.CFArrayGetCount(ctypes.c_void_p(arr))):
            src = cf.CFArrayGetValueAtIndex(ctypes.c_void_p(arr), i)
            if not src:
                continue
            found = _cfstr(cf, _prop(carbon, src, "kTISPropertyInputSourceID"))
            if found != source_id:
                continue
            return use(src), None
        return None, (f"macOS has no input source {source_id}" if every
                       else f"Input source {source_id} is no longer enabled")
    finally:
        cf.CFRelease(ctypes.c_void_p(arr))
