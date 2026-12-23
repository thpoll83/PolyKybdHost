"""Install a user language, or a built-in one that the system has no layout for, as a keyboard
layout on Linux (Wayland), without root.

⚠️ Only the user's own click in a PolyHost window installs a layout. No MCP tool and no
control-socket method calls this module (maintainer's decision, 2026-12-22).

install() writes two files, both in ~/.config/xkb, where libxkbcommon looks first:

  symbols/polykybd_la_va   the layout, services/xkb_layout.py
  rules/evdev.xml          the list the desktop's keyboard settings read. It can hold
                           layouts of the user: only our own entry is added or removed.

and adds the layout to the desktop's active input sources. An X11 session does not read
~/.config/xkb, so it is refused.

A CHANGED layout is read again without a logout: by GNOME when the layout is not among the
sources for a moment, by KDE on its reloadConfig signal. A NEW one can need one logout
(needs_login(), measured on GNOME Shell 46 and KWin 5.27):

  GNOME reads evdev.xml once, when the shell starts, and ignores a source it did not list.
  KDE   finds a new layout, but only when ~/.config/xkb existed when KWin started.
        ⚠️ Otherwise its whole keymap fails to load and the user loses every other layout
        until the next login, so the reload signal is not sent then.
"""

import ast
import configparser
import logging
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from polyhost.i18n import M_
from polyhost.input.os_layouts import LayoutError
from polyhost.services import builtin_layout, xkb_layout
from polyhost.services.xkb_layout import XkbError

log = logging.getLogger("PolyHost")

_GNOME_SCHEMA = "org.gnome.desktop.input-sources"
_SYSTEM_RULES = "/usr/share/X11/xkb/rules/evdev.xml"
_EMPTY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xkbConfigRegistry SYSTEM "xkb.dtd">
<xkbConfigRegistry version="1.1">
  <layoutList>
  </layoutList>
</xkbConfigRegistry>
"""
#: GNOME Shell applies a changed source list within this time.
_SETTLE_S = 1.0
#: xkb keymaps hold four layouts; KDE loads all of its layouts into one keymap.
KDE_MAX_LAYOUTS = 4

# The window translates these with i18n.translate_message(). Module constants, see M_().
_ADD_BY_HAND = M_("add the layout {name} in the keyboard settings of your desktop")
_NOT_ADDED = M_("add the layout {name} in the keyboard settings of your desktop ({error})")
_NOT_REMOVED = M_("remove the layout {name} in the keyboard settings of your desktop ({error})")
_KDE_FULL = M_("KDE uses at most {n} layouts at a time; remove one in System Settings > Keyboard, "
               "then try again")
_LOGIN = M_("the layout is in the list of KDE; log out and in once to use it")


#: The names input_helper.InputHelper uses; the module of another system has them too.
ERROR = XkbError
IN_THREAD = True                 # the calls may run in a worker thread
#: The user can name a layout: generate(title=) and installed_title().
NAMES = True
generate = xkb_layout.generate
layout_name = xkb_layout.layout_name


def config_home() -> str:
    return os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")


def _symbols_path(name):
    return os.path.join(config_home(), "xkb", "symbols", name)


def _rules_path():
    return os.path.join(config_home(), "xkb", "rules", "evdev.xml")


def unsupported() -> str:
    """Why this session cannot take an installed layout, "" when it can."""
    if os.environ.get("XDG_SESSION_TYPE") == "x11":
        return ("an X11 session does not load keyboard layouts from the home folder; "
                "log in to a Wayland session")
    return ""


# ---- Files ------------------------------------------------------------------------------

def _session_start(process) -> float | None:
    """When the desktop's own process started, None when it is not found. The oldest of
    several (two sessions of one user): a login too many is asked for, never one too few."""
    # Not btime of /proc/stat: that is in whole seconds.
    try:
        boot = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except (AttributeError, OSError):
        return None
    starts = []
    for pid in pids:
        try:
            if os.stat(f"/proc/{pid}").st_uid != os.getuid():
                continue
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
                head, _, rest = f.read().rpartition(")")
        except OSError:
            continue                     # it ended meanwhile
        fields = rest.split()
        if head.partition("(")[2] == process and fields[0] != "Z":
            starts.append(boot + int(fields[19]) / os.sysconf("SC_CLK_TCK"))
    return min(starts, default=None)


def needs_login(tag) -> bool:
    """True while the running desktop cannot load the installed layout of this tag and
    the user has to log out and in once. Unknown counts as True."""
    found = desktop()
    return found is not None and not found.can_load(xkb_layout.layout_name(tag))


def _write(path, text):
    path = os.path.realpath(path)        # a linked file stays a link
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _entry_pattern(name):
    return re.compile(rf"[ \t]*<layout\s*>\s*<configItem[^>]*>\s*<name>\s*{re.escape(name)}\s*</name>"
                      r"(?:(?!</layout>).)*</layout>[ \t]*\n?", re.S)


def _layout_names(text):
    """The layouts an evdev.xml lists. XkbError when it is not well-formed."""
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except (ET.ParseError, ValueError) as e:
        raise XkbError(f"{_rules_path()} is not valid XML ({e}); correct or remove it first") \
            from None
    return [(n.text or "").strip() for n in root.findall("layoutList/layout/configItem/name")]


def _added(text, name) -> int | None:
    """When the entry for `name` was first added (its comment), None without one."""
    found = _entry_pattern(name).search(text or "")
    stamp = re.search(r"<!-- PolyKybdHost: added (\d+) -->", found.group()) if found else None
    return int(stamp.group(1)) if stamp else None


def rules_with(text, name, tag, title=""):
    """The text of an evdev.xml (None: no file) with an entry for layout `name`. An
    entry that was there keeps its time."""
    added = _added(text, name) or int(time.time())
    text = rules_without(text, name) if text else _EMPTY_XML
    others = _layout_names(text)
    language = builtin_layout.language_tag(tag).split("-")[0]
    codes = f"\n        <languageList><iso639Id>{language}</iso639Id></languageList>" \
        if len(language) == 3 else ""
    entry = (f"    <layout>\n      <configItem>\n        <name>{name}</name>\n"
             f"        <shortDescription>{escape(language)}</shortDescription>\n"
             f"        <description>{escape(title or xkb_layout.description(tag))}</description>{codes}\n"
             f"      </configItem>\n      <!-- PolyKybdHost: added {added} -->\n    </layout>\n")
    for end, new in ((r"[ \t]*</layoutList>", entry + "  </layoutList>"),
                     (r"[ \t]*<layoutList\s*/>", f"  <layoutList>\n{entry}  </layoutList>"),
                     (r"[ \t]*</xkbConfigRegistry>",
                      f"  <layoutList>\n{entry}  </layoutList>\n</xkbConfigRegistry>")):
        found = list(re.finditer(end, text))
        if found:
            at = found[-1]
            out = text[:at.start()] + new + text[at.end():]
            break
    else:
        raise XkbError(f"{_rules_path()} is not a layout list; correct or remove it first")
    if sorted(_layout_names(out)) != sorted([*others, name]):
        raise XkbError(f"cannot add a layout to {_rules_path()}; add it by hand or remove the file")
    return out


def rules_without(text, name):
    """The text of an evdev.xml without the entry for `name`."""
    before = _layout_names(text)
    if name not in before:
        return text
    out = _entry_pattern(name).sub("", text)
    if sorted(_layout_names(out)) != sorted(n for n in before if n != name):
        raise XkbError(f"cannot remove {name} from {_rules_path()}; remove its <layout> by hand")
    return out


def _squeeze(text):
    return "".join(text.split())


def installed(tag) -> str | None:
    """The text of the installed layout for a language tag, None without one. It differs
    from generate()'s text when the language has changed since the installation."""
    return _read(_symbols_path(xkb_layout.layout_name(tag)))


def installed_title(tag) -> str:
    """The user's own name of the installed layout, "" without one."""
    return xkb_layout.title_of(installed(tag) or "")


def installed_tags() -> list[str]:
    """The language tags of the installed layouts, read from their first lines."""
    folder, tags = os.path.dirname(_symbols_path("")), []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    for name in names:
        if name.startswith(xkb_layout.PREFIX) and not name.endswith(".tmp"):
            tag = xkb_layout.tag_of(_read(os.path.join(folder, name)) or "")
            if tag and xkb_layout.layout_name(tag) == name:
                tags.append(tag)
    return tags


# ---- The desktop's input sources ----------------------------------------------------------

def _run(*args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
                          timeout=10).stdout.decode("utf-8", "replace")


def _system_layouts():
    """[(layout, variant)] of the system: what a desktop uses while its own list is empty."""
    found = {}
    try:
        for line in _run("localectl", "status").splitlines():
            key, _, value = line.partition(":")
            found[key.strip()] = value.strip().split(",")
    except (OSError, subprocess.SubprocessError):
        pass                             # no systemd: "us" below
    layouts = [x for x in found.get("X11 Layout", []) if x and not x.startswith("(")]
    variants = found.get("X11 Variant", []) + [""] * len(layouts)
    return list(zip(layouts, variants)) or [("us", "")]


class Gnome:
    """The input sources of GNOME Shell (gsettings)."""

    @staticmethod
    def can_load(name):
        start, added = _session_start("gnome-shell"), _added(_read(_rules_path()), name)
        return start is not None and added is not None and added < start

    def _sources(self):
        text = _run("gsettings", "get", _GNOME_SCHEMA, "sources").strip()
        return [tuple(s) for s in ast.literal_eval(text.removeprefix("@a(ss) "))]

    def _set(self, sources):
        value = "[" + ", ".join(f"('{kind}', '{name}')" for kind, name in sources) + "]"
        _run("gsettings", "set", _GNOME_SCHEMA, "sources", value if sources else "@a(ss) []")

    @staticmethod
    def _system_layouts():
        return [("xkb", f"{x}+{v}" if v else x) for x, v in _system_layouts()]

    def turn_on(self, layout):
        """Add a layout of the system, "ru+tt"."""
        ours, sources = ("xkb", layout), self._sources() or self._system_layouts()
        if ours not in sources:
            self._set([*sources, ours])
            time.sleep(_SETTLE_S)

    def add(self, name):
        ours, sources = ("xkb", name), self._sources() or self._system_layouts()
        if ours in sources:
            # The shell keeps the old file while the layout stays in its list.
            at = sources.index(ours)
            self._set([s for s in sources if s != ours] or [("xkb", "us")])
            time.sleep(_SETTLE_S)
            now = self._sources()        # the user can have changed the list meanwhile
            sources = [ours] if len(sources) == 1 and now == [("xkb", "us")] \
                else [*now[:at], ours, *now[at:]]
        else:
            sources.append(ours)
        self._set(sources)
        time.sleep(_SETTLE_S)

    def remove(self, name):
        sources = self._sources()
        if ("xkb", name) in sources:
            self._set([s for s in sources if s != ("xkb", name)])
            time.sleep(_SETTLE_S)


class Plasma:
    """The layouts of KDE Plasma (~/.config/kxkbrc, and a signal to read it again)."""

    _LISTS = ("LayoutList", "VariantList", "DisplayNames")

    @staticmethod
    def can_load(_name):
        # Writing a layout does not change the time of the folder itself, only creating
        # its subfolders does.
        start = _session_start("kwin_wayland")
        try:
            return start is not None and os.stat(os.path.join(config_home(), "xkb")).st_mtime < start
        except OSError:
            return False

    @staticmethod
    def _path():
        return os.path.join(config_home(), "kxkbrc")

    def _read(self):
        """(text, the [Layout] values)."""
        text = _read(self._path()) or ""
        rc = configparser.RawConfigParser(strict=False, delimiters=("=",), interpolation=None)
        rc.optionxform = str
        try:
            rc.read_string(text)
        except configparser.Error as e:
            raise XkbError(f"cannot read {self._path()}: {e}") from None
        return text, dict(rc["Layout"]) if rc.has_section("Layout") else {}

    @staticmethod
    def _rows(values):
        """[[layout, variant, display name], ...]"""
        lists = [values.get(k, "").split(",") for k in Plasma._LISTS]
        n = len(lists[0]) if lists[0] != [""] else 0
        return [[(part[i].strip() if i < len(part) else "") for part in lists] for i in range(n)]

    def _write(self, text, rows, **more):
        values = {k: ",".join(r[i] for r in rows) for i, k in enumerate(self._LISTS)} | more
        # A repeated [Layout] is valid and its last value counts: drop every old value.
        lines, section, at = [], "", None
        for line in text.splitlines():
            # The header pattern of _read(): "[Layout] # text" is a header too.
            header = configparser.RawConfigParser.SECTCRE.match(line.strip())
            if header:
                section = header.group("header")
            elif section == "Layout" and line.partition("=")[0].strip() in values:
                continue
            lines.append(line)
            if section == "Layout" and line.strip():
                at = len(lines)
        if at is None:
            lines.append("[Layout]")
            at = len(lines)
        lines[at:at] = [f"{k}={v}" for k, v in values.items()]
        _write(self._path(), "\n".join(lines) + "\n")

    @staticmethod
    def _can_reload_system_layouts():
        """A folder ~/.config/xkb that KWin does not know breaks its keymap on a reload,
        whichever layout it loads. Without the folder there is nothing to break, and an
        X11 session does not read it."""
        return (os.environ.get("XDG_SESSION_TYPE") == "x11"
                or not os.path.exists(os.path.join(config_home(), "xkb"))
                or Plasma.can_load(""))

    def _reload(self, allowed=None):
        if self.can_load("") if allowed is None else allowed:
            _run("dbus-send", "--session", "--type=signal", "/Layouts",
                 "org.kde.keyboard.reloadConfig")
            time.sleep(_SETTLE_S)        # a signal has no answer; the switch follows at once

    def add(self, name):
        self._add(name, "")
        self._reload()

    def turn_on(self, layout):
        """Add a layout of the system, "ru+tt"."""
        name, _, variant = layout.partition("+")
        self._add(name, variant)
        if not self._can_reload_system_layouts():
            raise XkbError(_LOGIN)
        self._reload(allowed=True)

    def _add(self, name, variant):
        text, values = self._read()
        rows = self._rows(values) or [[x, v, ""] for x, v in _system_layouts()]
        if not any(r[:2] == [name, variant] for r in rows):
            if len(rows) >= KDE_MAX_LAYOUTS:
                raise XkbError(_KDE_FULL.format(n=KDE_MAX_LAYOUTS))
            rows.append([name, variant, ""])
        self._write(text, rows, Use="true")

    def remove(self, name):
        text, values = self._read()
        rows = self._rows(values)
        if any(r[0] == name for r in rows):
            self._write(text, [r for r in rows if r[0] != name])
        self._reload()                   # also when an earlier try failed after the write


def desktop():
    """The input sources of this desktop, None for one without a known way to set them."""
    names = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")
    if "KDE" in names:
        return Plasma()
    return Gnome() if "GNOME" in names else None


def turn_on(layout) -> None:
    """Add a layout of the system ("ru+tt") to the input sources. Raises LayoutError."""
    try:
        desktop().turn_on(layout)
    except (XkbError, OSError, subprocess.SubprocessError, ValueError, SyntaxError) as e:
        log.warning("Turning on layout %s: %s", layout, e)
        raise LayoutError(str(e)) from None


def layout_title(layout):
    """The name of a system layout in evdev.xml ("Tatar"); the layout itself without one."""
    name, _, variant = layout.partition("+")
    try:
        root = ET.parse(_SYSTEM_RULES).getroot()
    except (OSError, ET.ParseError):
        return layout
    for entry in root.iterfind("layoutList/layout"):
        if entry.findtext("configItem/name") == name:
            items = entry.iterfind("variantList/variant/configItem") if variant \
                else entry.iterfind("configItem")
            return next((i.findtext("description") for i in items
                         if i.findtext("name") == (variant or name)), None) or layout
    return layout


# ---- Install and remove -------------------------------------------------------------------

def install(layout) -> str:
    """Install a services/xkb_layout.Layout and add it to the input sources. Returns ""
    or, when the files are in place but the desktop's list could not be changed, what the
    user has to do; see also needs_login(). Raises XkbError when nothing was installed."""
    if (why := unsupported()):
        raise XkbError(why)
    xkb_layout.verify(layout)
    symbols, rules = _symbols_path(layout.name), _rules_path()
    old_symbols, old_rules = _read(symbols), _read(rules)
    new_rules = rules_with(old_rules, layout.name, layout.tag, layout.title)
    try:
        _write(symbols, layout.text)
        _write(rules, new_rules)
        # The same lookup as the desktop: the file in ~/.config, not the checked copy.
        xkb_layout.Keymap(layout.name).close()
    except (OSError, XkbError) as e:
        _restore(symbols, old_symbols)
        _restore(rules, old_rules)
        raise XkbError(f"cannot install the layout: {e}") from None
    try:
        return _sources("add", layout.name)
    except XkbError as e:
        return str(e)


def remove(tag) -> None:
    """Remove the layout of a language tag: from the input sources first, then its files.
    Raises XkbError with the files still there when the layout could not leave the list: a
    listed layout without its file can stop the desktop from loading any layout.
    ⚠️ On a desktop without a known list (desktop() is None) the user has to take it out
    of the list BEFORE this is called."""
    name = xkb_layout.layout_name(tag)
    rules = _read(_rules_path())
    left = rules_without(rules, name) if rules else None
    _sources("remove", name)
    try:
        if left is not None and _squeeze(left) == _squeeze(_EMPTY_XML):
            os.remove(os.path.realpath(_rules_path()))        # only our entry was in it
        elif left != rules:
            _write(_rules_path(), left)
        if os.path.exists(_symbols_path(name)):
            os.remove(_symbols_path(name))
    except OSError as e:
        raise XkbError(f"cannot remove the layout: {e}") from None


def _restore(path, text):
    try:
        if text is not None:
            _write(path, text)
        elif os.path.exists(path):
            os.remove(path)
    except OSError as e:
        log.warning("Cannot restore %s: %s", path, e)


def _sources(action, name):
    """add() or remove() on the desktop's list. "", or what the user has to do after an
    add() on a desktop without a known one. XkbError when the list could not be changed."""
    found = desktop()
    if found is None:
        return _ADD_BY_HAND.format(name=name) if action == "add" else ""
    try:
        getattr(found, action)(name)
    except (XkbError, OSError, subprocess.SubprocessError, ValueError, SyntaxError) as e:
        log.warning("Input sources, %s %s: %s", action, name, e)
        failed = _NOT_ADDED if action == "add" else _NOT_REMOVED
        raise XkbError(failed.format(name=name, error=e)) from None
    return ""
