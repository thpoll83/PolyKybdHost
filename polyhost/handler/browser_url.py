"""Focused-browser active-tab URL tracking (Qt-free, import-safe everywhere).

The window title cannot tell which website a browser shows. This provider gives
the URL of the focused browser's active tab, so
`handler/common.find_matching_entry` can match `url` / `urls-contains` entries.

Sources, in preference order:

1. **Browser extension** (`browser-extension/`) -> `server/browser_report_server`
   -> :meth:`update`. Every OS and browser, including native-Wayland browsers.
2. **macOS AppleScript** (`services/browser_url_macos`), used by
   :meth:`current_url` when there is no fresh extension report.

**Context reporters** (Blender, on the allow-list below) POST ``{app, url,
focused}`` to the same receiver with a pseudo-URL (``blender://EDIT_MESH/VIEW_3D``).
The same freshness and focus gates apply: a report counts only while that app
is focused.

Reports are kept PER SOURCE. A context reporter cannot see OS focus and keeps
re-sending; with a single slot it would overwrite the browser's report and drop
website overlays at random.

:meth:`current_url` returns a URL only when the focused app is a browser (or
reporter) and the signal is fresh; otherwise ``None`` and matching falls back
to app name + title.
"""
import threading
import time

from polyhost.handler.common import OS, mapping_key
from polyhost.services import browser_url_macos

# Focused-app gate. `getAppName()` differs per OS ("chrome", "google-chrome",
# "Google Chrome"), so match distinctive substrings, plus whole-name-only tokens
# too generic for a substring test.
_BROWSER_SUBSTRINGS = (
    "chrome", "chromium", "firefox", "msedge", "microsoft edge",
    "microsoft-edge", "brave", "vivaldi", "safari", "opera",
)
_BROWSER_EXACT = ("arc",)


def _canonical_browser(name):
    """Collapse an OS app-name or an extension ``browser`` token to one brand
    key (``chrome``/``firefox``/``edge``/…), or ``None`` if unrecognised.

    Distinctive brands are checked before ``chrome``/``chromium`` so a
    Chromium-derived browser maps to its own brand."""
    if not isinstance(name, str):
        return None
    n = name.strip().lower()
    if not n:
        return None
    if "firefox" in n:
        return "firefox"
    if "brave" in n:
        return "brave"
    if "vivaldi" in n:
        return "vivaldi"
    if "opera" in n or "opr" in n:
        return "opera"
    if "edg" in n:  # msedge, microsoft edge, microsoft-edge, edge
        return "edge"
    if "safari" in n:
        return "safari"
    if n == "arc":
        return "arc"
    if "chrome" in n or "chromium" in n:
        return "chrome"
    return None

# How long an extension report stays usable. The extension pushes on every tab
# switch / focus change; past this a closed or crashed browser cannot pin a URL.
DEFAULT_MAX_AGE_S = 8.0

# Context reporters: normalised app name -> the `app` token its add-on sends.
# An allow-list: an unlisted `app` is dropped rather than given a slot. Names
# match the mapping's `blender` entry (Windows strips `.exe`; the Flatpak id is
# lowercased).
CONTEXT_REPORTERS = {
    "blender": "blender",
    "org.blender.blender": "blender",
    "freecad": "freecad", "org.freecad.freecad": "freecad",     # freecad-addon/
    # Editors with a mode plugin, in their own GUI window. Windows reports
    # gvim.exe / emacs.exe, Linux the WM_CLASS, macOS the display name.
    "gvim": "vim",
    "macvim": "vim",
    "neovide": "vim",
    "emacs": "emacs",
    # IDA Pro (ida-plugin/): the names of the mapping's `ida` entry.
    "ida": "ida", "ida64": "ida", "idaq": "ida", "idaq64": "ida", "ida pro": "ida",
    "ida professional": "ida", "ida home": "ida", "ida free": "ida", "ida classroom": "ida",
    # QGIS plugin (qgis-plugin/): exactly the names of the `qgis` mapping entry.
    **dict.fromkeys(("qgis", "qgis3", "qgis4", "org.qgis.qgis", "qgis-bin", "qgis-ltr-bin",
                     "qgis-dev-bin", "qgis-qt6-bin", "qgis-ltr"), "qgis"),
    # SideFX Houdini (houdini-package/): the names of the mapping's houdini
    # entry. macOS reports "Houdini FX 22.0.368"; context_reporter_for() drops
    # the version the way the matcher does.
    "houdini": "houdini", "houdinifx": "houdini", "houdinicore": "houdini",
    "happrentice": "houdini", "hindie": "houdini", "hescape": "houdini",
    "houdini-bin": "houdini", "houdini fx": "houdini", "houdini core": "houdini",
    "houdini apprentice": "houdini", "houdini indie": "houdini",
    # JetBrains IDEs (jetbrains-plugin/): exactly the names of the
    # `idea64,pycharm64,...` mapping entry (tests/handler/jetbrains_routing_test.py).
    **dict.fromkeys((
        "idea64", "pycharm64", "clion64", "webstorm64", "goland64", "rider64",
        "phpstorm64", "rubymine64", "datagrip64", "rustrover64", "studio64",
        "jetbrains_client", "idea", "pycharm", "clion", "webstorm", "goland", "rider",
        "phpstorm", "rubymine", "datagrip", "rustrover", "jetbrains-idea",
        "jetbrains-idea-ce", "jetbrains-pycharm", "jetbrains-pycharm-ce",
        "jetbrains-clion", "jetbrains-webstorm", "jetbrains-goland", "jetbrains-rider",
        "jetbrains-phpstorm", "jetbrains-rubymine", "jetbrains-datagrip",
        "jetbrains-rustrover", "jetbrains-studio", "intellij idea", "intellij idea ce",
        "intellij idea ultimate", "pycharm ce", "pycharm professional", "android studio",
    ), "jetbrains"),
    "obsidian": "obsidian",       # obsidian-plugin/: obsidian://<view>[/<vim mode>]
    # VS Code and forks (Insiders, VSCodium, Code - OSS) send `vscode`
    # (vscode-extension/). `com.microsoft.vscode` is the Wayland app id a GNOME
    # forwarder sends.
    **dict.fromkeys(("code", "com.microsoft.vscode", "code - insiders", "code-insiders",
                     "vscodium", "codium", "code-oss"), "vscode"),
    "cursor": "cursor",
    "windsurf": "windsurf", "devin": "windsurf", "devin-desktop": "windsurf",
    # Bitwig Studio's controller extension (bitwig-extension/): the names of the
    # mapping's `bitwig studio` entry.
    "bitwig studio": "bitwig", "bitwigstudio": "bitwig", "bitwig-studio": "bitwig",
    "com.bitwig.bitwigstudio": "bitwig",
    # Autodesk Maya (maya-plugin/): Windows maya.exe, macOS "Maya", Linux maya.bin.
    "maya": "maya",
    "maya.bin": "maya",
    "binaryninja": "binaryninja", "binary ninja": "binaryninja",  # binaryninja-plugin/
    # DaVinci Resolve page reporter (resolve-plugin/): Resolve.exe on Windows,
    # resolve on Linux, "DaVinci Resolve" on macOS -- the mapping entry's names.
    "resolve": "resolve",
    "davinci resolve": "resolve",
    # Ableton Live 12 (remote script in ableton-remote-script/): the names the
    # mapping's Ableton entry is keyed on, one per edition.
    **dict.fromkeys(("ableton live 12 suite", "ableton live 12 standard",
                     "ableton live 12 intro", "ableton live 12 lite",
                     "ableton live 12 trial"), "ableton"),
    # Godot editor 4.x (godot-plugin/): exactly the `godot` mapping entry's names.
    "godot": "godot", "godot_v4": "godot", "godot_mono": "godot", "godot4": "godot",
    "godot-bin": "godot", "org.godotengine.godot": "godot", "org.godotengine.editor": "godot",
    "unity": "unity",               # Unity Editor package (unity-package/)
    # JupyterLab Desktop (jupyterlab-extension/); names as its mapping entry.
    "jupyterlab": "jupyter",
    "jupyterlab-desktop": "jupyter",
    "jupyterlab desktop": "jupyter",
}

# Reporters that also run INSIDE a terminal (vim, emacs -nw). While a terminal
# is focused, the freshest focused report from one of them answers for it. The
# plugins send focused=false on focus-out and on exit.
HOSTED_REPORTERS = frozenset({"vim", "emacs"})
_REPORTER_TOKENS = frozenset(CONTEXT_REPORTERS.values()) | HOSTED_REPORTERS

# Reporters that also run as a web page INSIDE a browser (JupyterLab). The page
# sends focused=false when it loses focus, so a fresh focused report answers
# for the browser before its tab URL does.
PAGE_REPORTERS = frozenset({"jupyter"})

# Local terminal apps that host those reporters (lowercased). An SSH session
# cannot reach the loopback receiver. No name was checked on an install
# (docs/architecture.md, "Terminal-hosted editors").
TERMINAL_APPS = frozenset({
    # Windows
    "windowsterminal", "wt", "openconsole", "conhost", "alacritty", "wezterm-gui",
    "mintty",                       # Git Bash, MSYS2, Cygwin
    "conemu", "conemu64",           # ConEmu, Cmder
    "fluentterminal.app",           # Fluent Terminal
    "mobaxterm",                    # MobaXterm (local terminal tabs)
    # Linux (WM_CLASS or Flatpak/app id)
    "gnome-terminal", "gnome-terminal-server", "org.gnome.terminal",
    "ptyxis", "org.gnome.ptyxis", "kgx", "org.gnome.console",
    "konsole", "org.kde.konsole", "kitty", "org.wezfurlong.wezterm", "wezterm",
    "foot", "footclient", "xterm", "uxterm", "urxvt", "rxvt", "st",
    "tilix", "com.gexperts.tilix",
    "terminator", "xfce4-terminal", "ghostty", "com.mitchellh.ghostty",
    "yakuake", "org.kde.yakuake", "guake", "tilda", "terminology",
    "deepin-terminal", "qterminal", "lxterminal", "mate-terminal", "sakura",
    "cool-retro-term", "contour", "org.contourterminal.contour",
    "com.raggesilver.blackbox", "io.elementary.terminal",
    "roxterm", "mlterm", "zutty", "eterm", "aterm",
    "com.system76.cosmicterm", "cosmic-term",
    # Cross-platform (process name, or the macOS display name lowercased)
    "warp", "dev.warp.warp", "tabby", "hyper", "wave", "waveterm", "rio",
    "extraterm", "extratermqt",
    # macOS (display names)
    "terminal", "iterm2", "iterm",
})


def _app_key(app_name):
    """``app_name`` lowercased and without a Windows ``.exe`` suffix, or None.
    The window handler passes names already normalised; the forwarder passes
    the raw Windows process name (``WindowsTerminal.exe``)."""
    if not isinstance(app_name, str):
        return None
    n = app_name.strip().lower()
    return n[:-4] if n.endswith(".exe") else n


def context_reporter_for(app_name):
    """The reporter token for a focused app with a context add-on, or None.
    A trailing release year or version is dropped as the mapping does ("maya 2026",
    macOS "IDA Professional 9.1", Godot's versioned Linux download)."""
    key = mapping_key(_app_key(app_name), CONTEXT_REPORTERS)
    return CONTEXT_REPORTERS.get(key) if key else None


def is_terminal_app(app_name) -> bool:
    """Whether ``app_name`` (a getAppName(), normalised or a raw Windows
    process name) is a terminal that can host a vim or emacs mode reporter."""
    return _app_key(app_name) in TERMINAL_APPS


def hosted_in_terminal(app_name, matched, mapping) -> bool:
    """Whether ``matched`` is a program running INSIDE the terminal ``app_name``
    (a route of the terminal's entry) rather than the terminal's own entry or
    one of its `os:` branches. Compared by identity."""
    if matched is None or not is_terminal_app(app_name):
        return False
    key = mapping_key(_app_key(app_name), mapping)
    if key is None:
        return False
    entry = mapping[key]
    branches = entry.get(OS) if isinstance(entry, dict) else None
    own = [entry, *(branches.values() if isinstance(branches, dict) else ())]
    return all(matched is not e for e in own)


def is_browser_app(app_name) -> bool:
    """Whether ``app_name`` (a normalised getAppName()) is a known browser."""
    if not isinstance(app_name, str):
        return False
    n = app_name.strip().lower()
    if not n:
        return False
    if n in _BROWSER_EXACT:
        return True
    return any(tok in n for tok in _BROWSER_SUBSTRINGS)


class BrowserUrlProvider:
    """Latest focused-browser URL (and context-reporter pseudo-URL), with
    freshness + focus gating.

    ``clock`` (monotonic seconds) and ``macos_lookup(app_name) -> Optional[str]``
    are injectable for tests."""

    def __init__(self, max_age_s=DEFAULT_MAX_AGE_S, clock=time.monotonic,
                 macos_lookup=browser_url_macos.frontmost_url):
        self._max_age_s = max_age_s
        self._clock = clock
        self._macos_lookup = macos_lookup
        # source key -> dict(url, title, focused, ts, input_ts). Keys:
        # ("browser", brand) (brand None if unrecognised) and ("app", token, pid)
        # (pid may be None). Bounded: browser keys are a closed set, and stale
        # app instances are pruned on every app report.
        self._reports = {}
        # update() runs on the report server's request threads and
        # current_url() on window tracking's: both walk _reports.
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Ingest (from the extension / add-on via browser_report_server)
    # ------------------------------------------------------------------

    def update(self, browser=None, url=None, title=None, focused=True, app=None,
               pid=None, input_age=None) -> bool:
        """Store one report. Returns True when that source's effective URL
        changed, so the caller can re-match: an SPA route change or a Blender
        mode switch changes no window title.

        ``focused`` false or no URL clears the effective URL. An ``app`` that
        is not a known context reporter is ignored (returns False)."""
        with self._lock:
            return self._update(browser, url, title, focused, app, pid, input_age)

    def _update(self, browser, url, title, focused, app, pid, input_age):
        now = self._clock()
        if app is not None:
            token = str(app).strip().lower()
            if token not in _REPORTER_TOKENS:
                return False
            prev = self._app_url(token)
            # A terminal answers with the newest input over every hosted
            # editor, so input to one can change that answer while its own
            # URL stays the same (vim stays in normal mode, emacs had input).
            prev_hosted = self._app_url(HOSTED_REPORTERS)
            # Drop instances that stopped reporting (Blender closed), so the
            # per-pid key space cannot grow without bound.
            for k in [k for k, r in self._reports.items()
                      if k[0] == "app" and now - r["ts"] > self._max_age_s]:
                del self._reports[k]
            self._reports[("app", token, pid)] = {
                "url": url or None,
                "title": title,
                "focused": bool(focused),
                "ts": now,
                # When this instance last saw user input; without input_age
                # (older add-on) the report itself counts as the input.
                "input_ts": now - (input_age or 0.0),
            }
            return (self._app_url(token) != prev
                    or self._app_url(HOSTED_REPORTERS) != prev_hosted)
        key = ("browser", _canonical_browser(browser))
        prev = self._effective_url(key)
        self._reports[key] = {
            "url": url or None,
            "title": title,
            "focused": bool(focused),
            "ts": now,
        }
        return self._effective_url(key) != prev

    def _fresh(self, key):
        """Whether that source has a report inside the freshness window,
        whatever it says (a cleared tab is still a fresh report)."""
        r = self._reports.get(key)
        return bool(r) and self._clock() - r["ts"] <= self._max_age_s

    def _app_url(self, token):
        """The context reporter's URL from the running instance with the most
        recent user input. Each instance re-sends on a keep-alive, so "newest
        report" would let a background instance win; newest INPUT cannot.

        The winner is picked BEFORE looking at its URL: an instance that
        withdrew its context answers None instead of handing over to another.

        ``token`` may be a set of tokens (terminal-hosted editors); the winner
        is the newest input over all of them."""
        tokens = token if isinstance(token, frozenset) else frozenset((token,))
        best = None
        for k, r in self._reports.items():
            if k[0] != "app" or k[1] not in tokens or not self._fresh(k):
                continue
            if best is None or r["input_ts"] > best[0]:
                best = (r["input_ts"], k)
        return self._effective_url(best[1]) if best else None

    def _effective_url(self, key):
        """That source's URL if its report is fresh AND focused, else None."""
        r = self._reports.get(key)
        if not r or not r["focused"] or not r["url"]:
            return None
        if self._clock() - r["ts"] > self._max_age_s:
            return None
        return r["url"]

    # ------------------------------------------------------------------
    # Lookup (from OverlayHandler)
    # ------------------------------------------------------------------

    def current_url(self, app_name):
        """URL for the focused window, or ``None``.

        * A **context reporter** (Blender) gets only its own fresh, focused
          pseudo-URL.
        * A **terminal** gets only the fresh, focused pseudo-URL of the vim or
          emacs in it with the newest input.
        * A **browser** gets a fresh page-reporter report first (JupyterLab),
          then a fresh, focused report from that same browser (a Chrome report
          never answers for Firefox; an anonymous report stays permissive),
          then the macOS AppleScript fallback.
        * Any other app gets ``None``."""
        token = context_reporter_for(app_name)
        if token is None and is_terminal_app(app_name):
            token = HOSTED_REPORTERS
        if token is None and not is_browser_app(app_name):
            return None
        with self._lock:
            url = self._report_url(token, app_name)
        if url or token is not None:
            return url
        # No fresh matching extension report — try the zero-install macOS path.
        try:
            return self._macos_lookup(app_name)
        except Exception:
            return None

    def _report_url(self, token, app_name):
        """The answer current_url() takes from stored reports (lock held)."""
        if token is not None:
            return self._app_url(token)
        page = self._app_url(PAGE_REPORTERS)
        if page:
            return page
        brand = _canonical_browser(app_name)
        # The anonymous slot (older extension) answers only when this browser
        # has no fresh report. A fresh one with no URL is a cleared tab and
        # must stay cleared.
        if brand is not None and self._fresh(("browser", brand)):
            url = self._effective_url(("browser", brand))
        else:
            url = self._effective_url(("browser", None))
        return url
