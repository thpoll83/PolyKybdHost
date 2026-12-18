#!/usr/bin/env python3
"""Render the tray menu to PNGs for the documentation.

The docs describe the tray menu in a table, which goes stale the moment someone
reorders a row. This renders the **real** menu — the same `QMenu` the app builds,
with the real labels, icons, separators and order — so a docs image can be
regenerated from the code instead of re-screenshotted by hand.

It runs the GUI in `--connect` client mode against a small fake core, because a
menu rendered with no keyboard attached is entirely greyed out and useless as
documentation. The fake reports a connected Split72 with both feature
capabilities, which is what a normal user's menu looks like.

Usage — on a headless box, xvfb + Qt's offscreen platform (the same pairing the
GUI tests use):

    xvfb-run -a env QT_QPA_PLATFORM=offscreen \
        .venv/bin/python tools/render_tray_menu.py --out-dir /tmp/menus

The X display is for **pynput**, which host.py imports at module load and which
refuses to import without an X connection; Qt itself renders offscreen, so the
xcb platform plugin (and its system libs) are not needed.

`--theme` sets the app theme of every render: `light` (the default, as on the
docs site), `dark`, or `auto`, which follows this machine's desktop and the
`ui_theme` in its settings.yaml.

Writes `tray-menu.png` (normal), `tray-menu-developer.png` (developer mode),
`tray-menu-forwarder.png` (the forwarder's own tray, which is a second
QApplication on a different machine and drifts from this one unnoticed) and one
`submenu-<name>.png` per top-level submenu.

⚠️ This is a Qt render on the machine that runs it, so it carries THAT platform's
menu style — on Linux it is not pixel-identical to what a Windows or macOS user
sees. The content (labels, order, icons, grouping) is what the image is for.
"""
import argparse
import logging
import os
import sys
import tempfile
import time

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)


def _prepare_language():
    """English for the docs images whatever this machine's language is;
    POLYHOST_LANG=de (or ar, pseudo, ...) renders another one. Each render
    runs in its own child process, which inherits the variable."""
    from polyhost.gui import i18n_qt
    i18n_qt.prepare("en")


class _FakeCore:
    """The subset of PolyCore the control server exposes, answering as a
    connected Split72. Mirrors the shape of a real status payload."""

    NAME = "Split72"

    def __init__(self):
        self._obs = []

    # -- observer seam -------------------------------------------------
    def subscribe(self, cb):
        self._obs.append(cb)

    def emit(self, name, payload):
        for cb in list(self._obs):
            cb(name, payload)

    # -- state ---------------------------------------------------------
    def get_status(self):
        # The newest protocol this host knows, and every feature it enables: an
        # older number greys out every newer submenu, which is not what a user
        # with current firmware sees.
        from polyhost._version import __protocol__
        from polyhost.device.poly_kybd import FEATURE_MIN_PROTOCOL
        return {
            "connected": True, "device_present": True, "paused": False,
            "name": self.NAME, "hw_version": "1.0", "protocol": __protocol__,
            "fw_version": "1.13.0", "current_lang": "enUS",
            "capabilities": {f: True for f in FEATURE_MIN_PROTOCOL},
        }

    def list_languages(self):
        return ["enUS", "deDE", "frFR", "esES", "jaJP"]

    def settings_list(self):
        return {"brightness_set_daylight_dependent": True, "agents_enabled": True}

    def settings_get(self, key):
        return self.settings_list().get(key)

    def fontpack_bundle_status(self):
        # One stale bundle, so the self-labelling Updates row shows its
        # interesting state rather than the "up to date" one.
        return (True, {"shipped": True, "bundles": [
            {"id": "symbol", "index": 0, "device_version": 4,
             "shipped_version": 5, "stale": True}]})

    def get_idle_style(self):
        return (True, 1)          # Jitter

    def get_glyph_script(self):
        return (True, 0)          # Standard

    def get_glyph_placement(self):
        return (True, 0)          # Centred

    def keymap_layer_count(self):
        return (True, 9)

    def get_glyph_size(self):
        return (True, 0)          # Small

    def get_idle_timeout(self):
        return (True, (2, 300))   # the third preset

    def get_turn_off(self):
        return (True, (2, 1200))  # 20 min, the default

    def get_rgb_matrix(self):
        # Without this read the Keyboard section shows "Some settings could not
        # be read" and greys out its Key lighting rows.
        return (True, {"enabled": True, "effect": 1, "brightness": 128,
                       "speed": 128, "hue": 0, "sat": 255})

    def get_tap_terms(self):
        return (True, {"tapping_term": 200, "flow_tap_term": 150,
                       "flow_tap_available": True, "auto_shift_available": True,
                       "auto_shift": False, "auto_shift_ms": 180})

    def agents_list(self):
        """Four sample agents from the real registry, so the AI Agents submenu
        shows its list rather than "No agents reported"."""
        from polyhost.services.agents.registry import AgentRegistry
        reg = AgentRegistry(clock=lambda: 0.0)
        for vendor, session, state, title in (
                ("claude-code", "a", "working", "Fix the login test"),
                ("codex", "b", "waiting", "Refactor the parser"),
                ("gemini", "c", "done", "Release notes"),
                ("opencode", "d", "idle", "docs")):
            reg.report(vendor, session, state, headline=title)
        return {"agents": reg.snapshot(), "page": 0, "pages": reg.page_count(),
                "enabled": True, "active": True, "last_press": None}


def _grab(menu, path, log):
    """Render one QMenu to a PNG.

    A QMenu that has never been shown has no laid-out geometry, so grab() would
    yield a 100x30 stub. show() + processEvents() forces the real layout; the
    menu is hidden again straight after so the next grab isn't overlapped.
    """
    from PyQt5.QtWidgets import QApplication
    # show() does not emit aboutToShow (popup() does), and the tiled submenus
    # (gui/menu_tiles.py) build their tiles on it.
    menu.aboutToShow.emit()
    QApplication.processEvents()
    # Some submenus are updated off the GUI thread by MenuFetcher
    # (gui/menu_fetch.py): AI Agents gets its agent rows a moment after
    # aboutToShow. Wait, at most 3 s, until the entries stop changing for 0.2 s.
    import time
    deadline = time.monotonic() + 3.0
    last, stable = None, 0
    while time.monotonic() < deadline and stable < 10:
        QApplication.processEvents()
        now = [a.text() for a in menu.actions()]
        stable = stable + 1 if now == last and now else 0
        last = now
        time.sleep(0.02)
    menu.ensurePolished()
    menu.show()
    QApplication.processEvents()
    # resize(sizeHint()), NOT adjustSize(): adjustSize clamps a window to 2/3 of
    # the screen, and the offscreen platform reports an 800x600 screen — so the
    # taller (developer) menu was silently capped at 400px and lost its last row.
    menu.resize(menu.sizeHint())
    QApplication.processEvents()
    pixmap = menu.grab()
    menu.hide()
    QApplication.processEvents()
    pixmap.save(path)
    log("wrote %s (%dx%d)", path, pixmap.width(), pixmap.height())
    return pixmap


def _pin_theme(module, theme):
    """Make `module` read `theme` as its `ui_theme` setting, so the render does
    not depend on this machine's desktop or settings.yaml. Returns the started
    patch (stop it when done), or None for 'auto'."""
    if theme == "auto":
        return None
    from unittest import mock
    original = module.read_setting

    def read_setting(name, default=None):
        return theme if name == "ui_theme" else original(name, default)

    patch = mock.patch.object(module, "read_setting", read_setting)
    patch.start()
    return patch


def _render_forwarder(out_dir, log, host="192.168.1.100", theme="light"):
    """Render the FORWARDER's tray menu.

    It is a separate QApplication with its own menu, so nothing about the host
    render covers it — and the two are supposed to have the same shape, which
    only an eye on both images can confirm. No fake core and no control server:
    the forwarder owns neither.
    """
    from unittest import mock
    written = []
    helper = mock.patch("polyhost.input.linux_gnome_helper.LinuxGnomeInputHelper")
    helper.start()
    theme_patch = None
    try:
        from polyhost import forwarder
        from polyhost.forwarder import PolyForwarder
        theme_patch = _pin_theme(forwarder, theme)
        _prepare_language()
        app = PolyForwarder(logging.CRITICAL, host=host)
        # The steady state a user sees, not the first 250 ms of startup.
        app.relay_ok = True
        app.refresh_status()
        path = os.path.join(out_dir, "tray-menu-forwarder.png")
        _grab(app.menu, path, log)
        written.append(path)
        for action in app.menu.actions():
            sub_menu = action.menu()
            if sub_menu is None or not action.isVisible():
                continue
            slug = action.text().replace("&&", "and").replace("&", "")
            slug = "".join(c if c.isalnum() else "-" for c in slug).strip("-").lower()
            path = os.path.join(out_dir, f"submenu-{slug}-forwarder.png")
            _grab(sub_menu, path, log)
            written.append(path)
        app.quit_app()
    finally:
        if theme_patch is not None:
            theme_patch.stop()
        helper.stop()
    return written


def _render_keyboard_settings(app, out_dir, log):
    """Settings > Keyboard, filled from the fake core: the rows the tray menu's
    Idle Display, Keycap Script, Keycap Size and Tap-Hold Timing used to be."""
    from polyhost.gui import keyboard_settings
    from polyhost.gui.settings_dialog import SettingsDialog
    from PyQt5.QtWidgets import QApplication
    from polyhost.settings import DEFAULT_SETTINGS
    dlg = SettingsDialog()
    dlg.setup(dict(DEFAULT_SETTINGS), keyboard=True)
    dlg.set_keyboard_reads(keyboard_settings.read_all(app.core))
    dlg.resize(900, 1500)
    dlg.show()
    for i in range(dlg.nav.count()):
        if dlg.nav.item(i).text() == dlg._keyboard_section.title:
            dlg.nav.setCurrentRow(i)
    QApplication.processEvents()
    path = os.path.join(out_dir, "settings-keyboard.png")
    dlg.grab().save(path)
    log(f"wrote {path}")
    dlg.close()
    return path


def _render(developer, out_dir, log, theme="light"):
    from polyhost.server import protocol
    from polyhost.server.control_server import ControlServer
    from polyhost._version import __version__

    addr = os.path.join(tempfile.mkdtemp(prefix="polymenu_"), "ctl.sock")
    key = protocol.load_or_create_authkey()
    quiet = logging.getLogger("render_tray_menu.server")
    quiet.addHandler(logging.NullHandler())
    core = _FakeCore()
    srv = ControlServer(core, __version__, quiet, address=addr, authkey=key)
    srv.start()
    time.sleep(0.2)
    written = []
    theme_patch = None
    try:
        from unittest import mock
        # Stub the OS input helper: rendering a menu must not try to switch the
        # host's system input language (which needs a real desktop session — it
        # throws on a bare container) and the menu does not depend on it.
        helper = mock.patch("polyhost.input.linux_gnome_helper.LinuxGnomeInputHelper")
        stub = helper.start()
        stub.return_value.get_languages.return_value = []
        stub.return_value.get_current_language.return_value = (False, "n/a")
        stub.return_value.set_language.return_value = (True, "")

        from polyhost import host
        from polyhost.host import PolyHost
        theme_patch = _pin_theme(host, theme)
        _prepare_language()
        app = PolyHost(logging.CRITICAL, 0, developer, client_mode=True, endpoint=addr)
        # Drive the status render so the language menu is built and everything
        # is enabled, exactly as on a real connect.
        core.emit("status_changed", {"connected": True, "device_present": True,
                                     "state_changed": True, "lang": "enUS"})
        for _ in range(60):
            app.processEvents()
            time.sleep(0.02)
        # The self-labelling font row normally updates on aboutToShow, which a
        # grab() does not trigger.
        app._refresh_fontpack_action()

        suffix = "-developer" if developer else ""
        if not developer:
            written.append(_render_keyboard_settings(app, out_dir, log))
        path = os.path.join(out_dir, f"tray-menu{suffix}.png")
        _grab(app.menu, path, log)
        written.append(path)

        for action in app.menu.actions():
            sub = action.menu()
            if sub is None or not action.isVisible():
                continue
            slug = action.text().replace("&&", "and").replace("&", "")
            slug = "".join(c if c.isalnum() else "-" for c in slug).strip("-").lower()
            path = os.path.join(out_dir, f"submenu-{slug}{suffix}.png")
            _grab(sub, path, log)
            written.append(path)

        app.quit_app()
    finally:
        if theme_patch is not None:
            theme_patch.stop()
        try:
            helper.stop()
        except (NameError, RuntimeError):
            pass
        srv.stop()
    return written


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out-dir", default="menu-renders")
    # The status row names the target, so the docs page and its screenshot have
    # to agree on the example address -- otherwise the image quietly contradicts
    # the command right above it.
    ap.add_argument("--forwarder-host", default="192.168.1.100",
                    help="address shown in the forwarder's status row")
    ap.add_argument("--mode",
                    choices=["normal", "developer", "forwarder", "both", "all"],
                    default="both",
                    help="'both' = normal + developer (the host menu); "
                         "'all' adds the forwarder's")
    ap.add_argument("--theme", choices=["light", "dark", "auto"], default="light",
                    help="app theme of the renders; 'auto' follows this machine's "
                         "desktop and its settings.yaml (default: light)")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    log = logging.getLogger("render_tray_menu")
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    # Qt renders into pixmaps fine on the offscreen platform (what the GUI tests
    # use), which avoids needing the xcb plugin's system libs. Default to it
    # unless the caller picked a platform.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if not os.environ.get("DISPLAY"):
        # Not for Qt — pynput (imported by host.py) refuses to load without one.
        print("error: no DISPLAY; run under `xvfb-run -a` (pynput needs an X "
              "connection even though Qt renders offscreen)", file=sys.stderr)
        return 2

    # One QApplication per process, and PolyHost / PolyForwarder ARE the
    # QApplication — so each mode needs its own process. Re-exec per mode.
    groups = {"both": ("normal", "developer"),
              "all": ("normal", "developer", "forwarder")}
    if args.mode in groups:
        import subprocess
        rc = 0
        for mode in groups[args.mode]:
            # Audited and accepted. This is an *audit* rule: it fires on any
            # non-literal argv and asks a human to check where the data came
            # from. Every element here is either fixed by this file
            # (sys.executable, this script's own path, the literal flags, a
            # `mode` drawn from the `groups` table above) or one of this
            # process's own argparse values, set by whoever is already running
            # the command. There is no network, file or database input on this
            # path. shell=False with a list means no shell parses it, so there
            # is nothing to inject through — and shlex.quote, the rule's
            # suggested remedy, escapes for a SHELL string and would only
            # corrupt an argv element here.
            #
            # ⚠️ The marker below must stay on the line IMMEDIATELY above the
            # call — semgrep only applies it to the next line, so putting it at
            # the top of this comment block (where it reads better) silently
            # does nothing.
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args
            rc |= subprocess.run([sys.executable, os.path.abspath(__file__),
                                  "--out-dir", args.out_dir, "--mode", mode,
                                  "--forwarder-host", args.forwarder_host,
                                  "--theme", args.theme]).returncode
        return rc

    if args.mode == "forwarder":
        _render_forwarder(args.out_dir, log.info, args.forwarder_host, args.theme)
    else:
        _render(args.mode == "developer", args.out_dir, log.info, args.theme)
    return 0


if __name__ == "__main__":
    sys.exit(main())
