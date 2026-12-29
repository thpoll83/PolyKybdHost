"""polyctl — stdlib-only command-line client for the PolyKybd control socket.

Talks to a running PolyKybdHost (tray app or headless core) over
``multiprocessing.connection``. Runs **without PyQt5**: it uses only
argparse, json and the Qt-free ``polyhost.server.protocol``.

Wire protocol (see ``polyhost/server/protocol.py``):
  * the server first pushes a ``hello`` notification, checked with
    ``protocol.check_hello``;
  * the client sends ``make_request(id, method, params)`` and reads until the
    response with that ``id``, skipping event notifications;
  * ``watch`` sends ``events.subscribe`` and prints events until interrupted.
"""
import argparse
import json
import os
import sys
import time

from polyhost.device.command_ids import GlyphPlacement, GlyphScript, GlyphSize, IdleStyle, IdleTimeout, TapTerms, TurnOffTime  # stdlib-only (Enum), no Qt
from polyhost._version import __protocol__, __version__
from polyhost.server import protocol
from polyhost.services import screen_fx as _screen_fx  # stdlib-only
from polyhost.services.keycode_text import keycode_text as _keycode_text, parse_keycode as _parse_keycode  # Qt-free

# Default timeframe for `polyctl logs` — long enough for "it broke this
# morning", short enough that a bundle stays small (and carries less history).
LOGS_DEFAULT_SINCE = "24h"


class RpcError(Exception):
    """An ``{"error": {...}}`` response from the server (carries code+message)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class RpcClient:
    """Thin client over an already-connected Connection-like object.

    Any object with ``send_bytes`` / ``recv_bytes`` works (a fake in tests). The
    hello handshake is verified on construction.
    """

    def __init__(self, conn):
        self._conn = conn
        self._next_id = 1
        self._verify_hello()

    def _verify_hello(self):
        msg = protocol.recv_message(self._conn)
        if msg.get("method") != protocol.HELLO:
            raise RpcError(protocol.ERR_VERSION_MISMATCH,
                           "server did not send a hello handshake")
        ok, why = protocol.check_hello(msg.get("params") or {})
        if not ok:
            raise RpcError(protocol.ERR_VERSION_MISMATCH, why)

    def call(self, method, params=None, timeout=None):
        """Send a request and return its result, raising RpcError on error.

        `timeout` (seconds) bounds the wait; None waits for ever (the CLI). On
        timeout it raises RpcError(ERR_UNAVAILABLE). ⚠️ The server may still run the
        request, so do not repeat a command that is unsafe to apply twice. The next
        call skips the late reply (wrong id)."""
        req_id = self._next_id
        self._next_id += 1
        protocol.send_message(self._conn, protocol.make_request(req_id, method, params))
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if deadline is not None:
                left = deadline - time.monotonic()
                # poll(0) says only whether a message is ready, so queued events would
                # keep the loop going past the deadline: test the clock first.
                if left <= 0 or not self._conn.poll(left):
                    raise RpcError(protocol.ERR_UNAVAILABLE,
                                   f"the core did not answer {method!r} within {timeout:g} s")
            msg = protocol.recv_message(self._conn)
            if msg.get("id") != req_id:
                # Interleaved event notification (or stray) — skip it.
                continue
            if "error" in msg:
                err = msg["error"] or {}
                raise RpcError(err.get("code"), err.get("message", "unknown error"))
            return msg.get("result")

    def subscribe_events(self):
        """Register for server-pushed event notifications."""
        self.call(protocol.EVENTS_SUBSCRIBE)

    def events(self):
        """Yield (name, payload) from pushed notifications until EOF.

        Assumes :meth:`subscribe_events` was already called. A closed
        connection — clean EOF or a forced/reset close (OSError) when the host
        stops or restarts — ends the generator cleanly."""
        while True:
            try:
                msg = protocol.recv_message(self._conn)
            except (EOFError, OSError):
                return
            except TypeError:
                # close() from another thread during the read: the handle is None then.
                if self._conn.closed:
                    return
                raise
            if msg.get("method") == protocol.EVENT_NOTIFICATION:
                params = msg.get("params") or {}
                yield params.get("name"), params.get("payload")

    def watch(self):
        """Subscribe to events and yield (name, payload) tuples until the
        server closes the connection (EOF ends the generator cleanly)."""
        self.subscribe_events()
        yield from self.events()

    def close(self):
        try:
            self._conn.close()
        except Exception:
            pass


def connect(address=None, authkey=None):
    """Build a real RpcClient connected to the running host's control socket."""
    from multiprocessing.connection import Client

    if address is None:
        address = protocol.endpoint_address()
    if authkey is None:
        authkey = protocol.load_or_create_authkey()
    conn = Client(address, authkey=authkey)
    return RpcClient(conn)


# ---------------------------------------------------------------------------
# Subcommand handlers — each takes (client, args) and returns 0 on success.
# ---------------------------------------------------------------------------

def _print_result(result):
    if isinstance(result, dict):
        for key in sorted(result):
            print(f"{key}: {result[key]}")
    elif isinstance(result, (list, tuple)):
        for item in result:
            print(item)
    else:
        print(result)


def _cmd_status(client, args):
    result = client.call(protocol.M_STATUS_GET)
    caps = result.pop("capabilities", None) if isinstance(result, dict) else None
    _print_result(result)
    # One line per feature: the host gates each feature by its minimum protocol,
    # so this shows which features this firmware is too old (or new) for.
    if isinstance(caps, dict) and caps:
        supported = sorted(f for f, ok in caps.items() if ok)
        unsupported = sorted(f for f, ok in caps.items() if not ok)
        print(f"capabilities: {', '.join(supported) or '(none)'}")
        if unsupported:
            print(f"unsupported (update firmware): {', '.join(unsupported)}")
    return 0


def _positive_int(value):
    """argparse type for --lines.

    Non-positive values misbehave: `recent_text` slices `lines[-max_lines:]`, so
    0 gives the whole file and -1 drops the first line.
    """
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"{value!r} is not an integer") from None
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {n}")
    return n


def _format_size(num_bytes: int) -> str:
    """Size for `logs paths`, which must never call a non-empty file empty
    (integer KB division showed small files as "0 KB").
    """
    if num_bytes < 1024:
        return f"{num_bytes} B"
    return f"{num_bytes // 1024} KB"


_SHELL_STATE_TEXT = {
    "installed": "installed",
    "not-installed": "not installed",
    "stale": "stale: the line loads another copy",
    "not-present": "not found",
    "unknown": "profile path unknown",
    "blocked": "blocked by the execution policy",
    "no-setup": "shows the command without setup",
}


def _cmd_shell_integration(_client, args):
    """Add, remove or show the line that makes a shell put the running
    command into the terminal title (services/shell_title.py).

    Purely local: it edits the user's own shell startup files, so it never
    connects to the host (see _is_local_command)."""
    from polyhost.services import shell_title

    shells = args.shell or None
    if args.si_action == "status":
        for st in shell_title.status(shells):
            line = f"{st.shell:<15}{_SHELL_STATE_TEXT.get(st.state, st.state)}"
            if st.rc_path is not None:
                line += f"  ({st.rc_path})"
            if st.detail:
                line += f"\n{'':<15}{st.detail}"
            if st.codex:
                line += f"\n{'':<15}codex wrapper: on"
            print(line)
        return 0
    if args.si_action == "install":
        results = shell_title.install(shells, codex=args.codex)
    else:
        results = shell_title.remove(shells)
    if not results:
        print("nothing to do" if args.si_action == "remove"
              else "no shell to set up was found (name one with --shell)")
        return 0
    for r in results:
        print(f"{r.shell}: {r.message}")
        if r.backup is not None:
            print(f"{'':<{len(r.shell) + 2}}backup: {r.backup}")
    if args.si_action == "install" and any(r.changed for r in results):
        print("Open a new terminal window for the change to take effect.")
    return 0 if all(r.ok for r in results) else 1


_EDITOR_STATE_TEXT = {
    "installed": "set up",
    "not-installed": "not set up",
    "outdated": "set up with older plugin files (install copies the current ones)",
    "modified": "set up, then changed by hand (left alone)",
    "stale": "the init file loads another copy",
    "manual": "the plugin is loaded from somewhere else",
    "not-present": "not found",
    "no-source": "this installation has no plugin files",
    "no-project": "no project folder chosen (install with --project PATH)",
    "command": "install it yourself with the command below",
}


def _cmd_editor_plugins(_client, args):
    """Copy, remove or show the editor mode plugins (services/editor_plugins.py).

    Purely local, like shell-integration (see _is_local_command)."""
    from polyhost.services import editor_plugins
    from polyhost.settings import read_setting

    editors = args.editor or None
    projects = None
    if getattr(args, "project", None):
        named = [e for e in (editors or ()) if e in editor_plugins.PROJECT_EDITORS]
        if not named:
            print("--project needs --editor godot, unity or obsidian", file=sys.stderr)
            return 2
        projects = {e: [os.path.abspath(p) for p in args.project] for e in named}
    if args.ep_action == "status":
        for st in editor_plugins.status(editors):
            line = f"{st.editor:<13}{_EDITOR_STATE_TEXT.get(st.state, st.state)}"
            if st.target is not None:
                line += f"  ({st.target})"
            if st.detail:
                line += f"\n{'':<13}{st.detail}"
            print(line)
        port = read_setting("browser_report_port", 50164)
        token = read_setting("browser_report_token", "")
        if editor_plugins.needs_settings(port, token):
            print(f"note: the host listens on port {port}{' with a token' if token else ''}; "
                  "set g:polykybd_port/g:polykybd_token (Vim) or polykybd-port/"
                  "polykybd-token (Emacs) to match.")
        return 0
    kwargs = {"projects": projects} if projects else {}
    if args.ep_action == "install":
        results = editor_plugins.install(editors, **kwargs)
    else:
        results = editor_plugins.remove(editors, **kwargs)
    if not results:
        print("nothing to do" if args.ep_action == "remove"
              else "no editor to set up was found (name one with --editor)")
        return 0
    for r in results:
        print(f"{r.editor}: {r.message}")
        if r.backup is not None:
            print(f"{'':<{len(r.editor) + 2}}backup: {r.backup}")
    if args.ep_action == "install" and any(r.changed for r in results):
        print("Restart the editor for the change to take effect.")
    return 0 if all(r.ok for r in results) else 1


def _cmd_logs(client, args):
    """Collect log files — the one command that must work with no daemon.

    ``client`` is None when nothing is listening (``_is_offline_command``); a
    reachable daemon only adds diagnostics.
    """
    from polyhost.services import log_bundle

    log_dir = args.log_dir or None
    try:
        since = log_bundle.parse_since(args.since)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.logs_action == "paths":
        found = log_bundle.discover(log_dir)
        if not found:
            print(f"no log files found in {log_dir or log_bundle.default_log_dir()}")
            return 1
        for label, chain in found.items():
            print(f"{label}:")
            for path in chain:
                # discover() saw the file; a rotation can move it before we
                # stat it. Losing a size must not cost the whole listing.
                try:
                    size = _format_size(path.stat().st_size)
                except OSError:
                    size = "size unavailable"
                print(f"  {path}  ({size})")
        return 0

    if args.logs_action == "clear":
        if not args.yes:
            try:
                reply = input("Empty every log file, including the crash log? "
                              "[y/N] ")
            except EOFError:      # piped/non-interactive: never destroy by default
                reply = ""
            if reply.strip().lower() not in ("y", "yes"):
                print("cancelled")
                return 1
        result = log_bundle.clear_logs(log_dir)
        print(result.summary())
        for err in result.errors:
            print(f"warning: could not clear {err}", file=sys.stderr)
        return 1 if result.errors else 0

    if args.logs_action == "show":
        print(log_bundle.recent_text(log_dir, since=since, max_lines=args.lines,
                                     redact=args.redact))
        return 0

    # bundle
    dest = args.output or log_bundle.default_bundle_name()
    diagnostics = None
    if client is not None:
        try:  # best effort — a status read must never cost us the bundle
            status = client.call(protocol.M_STATUS_GET)
            if isinstance(status, dict):
                # The regional flag mask says which flags the location blocks: a hint
                # about where the user is. It stays out of a bundle that gets shared.
                status = {k: v for k, v in status.items() if k != "regional_mask"}
            diagnostics = "Daemon status\n-------------\n" + json.dumps(
                status, indent=2, default=str)
        except (RpcError, ConnectionError, OSError, EOFError):
            diagnostics = None
    try:
        result = log_bundle.build_bundle(dest, log_dir=log_dir, since=since,
                                         redact=args.redact, diagnostics=diagnostics)
    except log_bundle.LogBundleError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: could not write {dest}: {exc}", file=sys.stderr)
        return 1

    print(f"wrote {result.path.resolve()}")
    print(result.summary())
    if not result.redacted:
        print("note: window titles are included — check the contents before "
              "posting it publicly (re-run with --redact to mask them)")
    return 0


def _cmd_lang(client, args):
    if args.lang_action == "list":
        result = client.call(protocol.M_LANG_LIST)
        for code in (result or []):
            print(code)
    elif args.lang_action == "set":
        client.call(protocol.M_LANG_SET, {"lang": args.code})
        print(f"language set to {args.code}")
    elif args.lang_action == "slots":
        data = client.call(protocol.M_ULANG_GET, {"with_keys": bool(args.json)}) or {}
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        elif not data.get("available"):
            print("this firmware has no user language slots")
        else:
            for st in data.get("slots") or []:
                if not st.get("filled"):
                    print(f"slot {st['slot']}: empty")
                    continue
                how = "overrides the built-in" if st.get("override") else "new language"
                half = "" if st.get("other_half") else ", other half not confirmed yet"
                flag = f", flag of {st['flag']}" if st.get("flag") else ""
                if str(st.get("flag")).startswith("picture"):
                    flag = ", own flag picture"
                way = {"ltr": ", written left to right",
                       "rtl": ", written right to left"}.get(st.get("direction"), "")
                print(f"slot {st['slot']}: {st['tag']} as {st['code']} ({how}{flag}{way}{half})")
    elif args.lang_action == "define":
        try:
            with open(args.file, encoding="utf-8") as f:
                keys = json.load(f)
        except (OSError, ValueError) as e:
            print(f"cannot read {args.file}: {e}", file=sys.stderr)
            return 1
        flag = args.flag
        if args.picture:
            from polyhost.services import user_lang_picture
            from polyhost.services.user_languages import UserLanguageError
            try:
                flag = user_lang_picture.to_flag(user_lang_picture.convert_file(args.picture))
            except UserLanguageError as e:
                print(f"cannot read {args.picture}: {e}", file=sys.stderr)
                return 1
        if flag or args.direction:
            # An older PolyHost stores the language and drops what it does not know.
            now = client.call(protocol.M_ULANG_GET, {"with_keys": False}) or {}
            for wanted, field, what in ((flag, "flags", "a flag"),
                                        (args.direction, "choose_direction", "a writing direction")):
                if wanted and now.get("available") and field not in now:
                    print(f"the running PolyHost cannot set {what}: restart it and try again",
                          file=sys.stderr)
                    return 1
        res = client.call(protocol.M_ULANG_DEFINE, {
            "slot": args.slot, "tag": args.tag, "keys": keys, "override": args.override,
            **({"flag": flag} if flag else {}),
            **({"direction": args.direction} if args.direction else {})})
        print(f"stored {args.tag} in slot {args.slot}")
        if (res or {}).get("missing"):
            print("no glyph on the keyboard for: " + " ".join(res["missing"]))
        if (res or {}).get("outputs"):
            print(f"stored {res['outputs']} outputs on this computer; this version does not "
                  "type them yet")
    else:  # clear
        client.call(protocol.M_ULANG_CLEAR, {"slot": args.slot})
        print(f"cleared slot {args.slot}")
    return 0


def _cmd_brightness(client, args):
    if args.auto:
        if args.value is not None:
            print("error: give a brightness value OR --auto, not both", file=sys.stderr)
            return 2
        # Re-assert automatic brightness: the firmware leaves auto mode on any manual
        # set and never re-engages by itself. The core queues it to its worker, so we
        # can only report "queued".
        client.call(protocol.M_DAYLIGHT_REFRESH)
        print("automatic (daylight) brightness queued")
        return 0
    if args.value is None:
        print("error: give a brightness value (0..50) or --auto", file=sys.stderr)
        return 2
    client.call(protocol.M_BRIGHTNESS_SET, {"value": args.value})
    print(f"brightness set to {args.value}")
    return 0


def _cmd_idle(client, args):
    idle = args.state == "on"
    client.call(protocol.M_IDLE_SET, {"idle": idle})
    print(f"idle {'on' if idle else 'off'}")
    return 0


# Derived from the shared IdleStyle enum so new styles appear automatically.
_IDLE_STYLE_NAMES = {s.value: s.name.lower() for s in IdleStyle}
_IDLE_STYLE_VALUES = {v: k for k, v in _IDLE_STYLE_NAMES.items()}


def _cmd_idle_style(client, args):
    if args.style is None:
        value = client.call(protocol.M_IDLE_STYLE_GET, {})
        print(f"idle style: {_IDLE_STYLE_NAMES.get(value, value)} ({value})")
    else:
        value = _IDLE_STYLE_VALUES[args.style]
        client.call(protocol.M_IDLE_STYLE_SET, {"value": value})
        print(f"idle style set to {args.style} ({value})")
    return 0


# Derived from the shared IdleTimeout enum so new presets appear automatically.
# The CLI name is the label with its space dropped ("15sec", "2min"), which keeps
# it typeable without quoting.
_IDLE_TIMEOUT_NAMES = {t.value: t.label.replace(" ", "") for t in IdleTimeout}
_IDLE_TIMEOUT_VALUES = {v: k for k, v in _IDLE_TIMEOUT_NAMES.items()}


def _cmd_idle_timeout(client, args):
    if args.preset is None:
        value, seconds = client.call(protocol.M_IDLE_TIMEOUT_GET, {})
        # Label from the seconds the KEYBOARD reported, not from this host's table:
        # a firmware newer than this host can carry a preset it has no name for.
        print(f"idle timeout: {IdleTimeout.label_for(value, seconds)} "
              f"(preset {value}, {seconds}s)")
    else:
        value = _IDLE_TIMEOUT_VALUES[args.preset]
        client.call(protocol.M_IDLE_TIMEOUT_SET, {"value": value})
        print(f"idle timeout set to {args.preset} (preset {value})")
    return 0


_TURN_OFF_NAMES = {t.value: t.label.replace(" ", "") for t in TurnOffTime}
_TURN_OFF_VALUES = {v: k for k, v in _TURN_OFF_NAMES.items()}


def _cmd_turn_off(client, args):
    if args.preset == "now":
        client.call(protocol.M_TURN_OFF_NOW, {})
        print("keyboard displays turned off (a key press wakes them)")
    elif args.preset is None:
        reply = client.call(protocol.M_TURN_OFF_GET, {})
        if reply is None:
            print("display turn-off: this keyboard's firmware has no such setting "
                  "(needs protocol 44); the displays turn off after 20 min")
            return 0
        value, seconds = reply
        print(f"display turn-off: {TurnOffTime.label_for(value, seconds)} "
              f"(preset {value}, {seconds}s)")
    else:
        value = _TURN_OFF_VALUES[args.preset]
        client.call(protocol.M_TURN_OFF_SET, {"value": value})
        print(f"display turn-off set to {args.preset} (preset {value})")
    return 0


def _cmd_regional_flags(client, args):
    from polyhost.services import regional_flags
    if args.action == "apply":
        client.call(protocol.M_REGIONAL_APPLY, {})
        print("regional flags: sending the mask your settings and location allow")
        return 0
    if args.action == "set":
        if args.mask is None:
            print("regional flags: 'set' needs a mask, for example 0x1fffffff")
            return 2
        try:
            value = int(args.mask, 0)
        except ValueError:
            print(f"regional flags: {args.mask!r} is not a number (use 0x... or decimal)")
            return 2
        if not 0 <= value < (1 << 64):
            print("regional flags: the mask must fit 64 bits")
            return 2
        mask = client.call(protocol.M_REGIONAL_SET, {"mask": value})
    else:
        mask = client.call(protocol.M_REGIONAL_GET, {})
    shown = [f.id for f in regional_flags.flags() if (int(mask) >> f.bit) & 1]
    print(f"regional flag mask {int(mask):#x}: {', '.join(shown) if shown else 'national flags only'}")
    return 0


def _print_tap_terms(prefix, terms):
    flow = terms["flow_tap_term"]
    flow_text = "off" if flow == 0 else f"{flow} ms"
    if not terms.get("flow_tap_available", True):
        flow_text += " (this firmware has no Flow Tap)"
    line = f"{prefix}tapping term {terms['tapping_term']} ms, flow tap term {flow_text}"
    if terms.get("auto_shift_available"):
        state = "on" if terms.get("auto_shift") else "off"
        line += f", auto shift {state} ({terms.get('auto_shift_ms')} ms)"
    print(line)


# ---- combo / tapdance (cmd 48, firmware protocol v33+) ------------------------------

def _combos_or_fail(client):
    data = client.call(protocol.M_COMBOS_GET, {})
    if not data.get("available"):
        print("polyctl: this firmware build has no runtime combos or tap dance "
              "(the DOOM developer build)", file=sys.stderr)
        return None
    return data


def _cmd_combo(client, args):
    from polyhost.device.command_ids import Combos
    if args.combo_action == "list":
        data = _combos_or_fail(client)
        if data is None:
            return 1
        print(f"combo term {data.get('combo_term_ms', 0)} ms")
        for c in data["combos"]:
            if c["keys"]:
                keys = " + ".join(_keycode_text(k) for k in c["keys"])
                print(f"{c['slot'] + 1:2d}: {keys} -> {_keycode_text(c['result'])}")
            else:
                print(f"{c['slot'] + 1:2d}: (empty)")
        return 0
    slot = args.slot - 1
    if not 0 <= slot < Combos.COMBO_SLOTS:
        print(f"polyctl: slot must be 1..{Combos.COMBO_SLOTS}", file=sys.stderr)
        return 2
    if args.combo_action == "clear":
        entry = {"slot": slot, "keys": [], "result": 0}
    else:
        try:
            keys = [_parse_keycode(k) for k in args.keys]
            result = _parse_keycode(args.result)
        except ValueError as e:
            print(f"polyctl: {e}", file=sys.stderr)
            return 2
        if not Combos.combo_valid(keys, result):
            print("polyctl: a combo needs 2 to 4 keys and a result", file=sys.stderr)
            return 2
        entry = {"slot": slot, "keys": keys, "result": result}
    res = client.call(protocol.M_COMBOS_SET, {"combos": [entry]})
    print(f"combo {args.slot} {'cleared' if args.combo_action == 'clear' else 'set'}"
          + ("" if res.get("other_half") else " (the other half did not take the copy)"))
    # 1 when only this half stored it, so a script can retry.
    return 0 if res.get("other_half") else 1


def _cmd_tapdance(client, args):
    from polyhost.device.command_ids import Combos
    if args.tapdance_action == "list":
        data = _combos_or_fail(client)
        if data is None:
            return 1
        for t in data["tap_dances"]:
            acts = [t["on_tap"], t["on_hold"], t["on_double_tap"], t["on_tap_hold"]]
            if not any(acts):
                print(f"{t['slot'] + 1:2d}: (empty)  TD({t['slot']})")
                continue
            term = f"{t['term_ms']} ms" if t["term_ms"] else "tapping term"
            print(f"{t['slot'] + 1:2d}: tap {_keycode_text(acts[0])}, hold {_keycode_text(acts[1])}, "
                  f"double {_keycode_text(acts[2])}, tap-hold {_keycode_text(acts[3])}, "
                  f"term {term}  TD({t['slot']})")
        return 0
    slot = args.slot - 1
    if not 0 <= slot < Combos.TAP_DANCE_SLOTS:
        print(f"polyctl: slot must be 1..{Combos.TAP_DANCE_SLOTS}", file=sys.stderr)
        return 2
    if args.tapdance_action == "clear":
        entry = {"slot": slot}
    else:
        try:
            entry = {"slot": slot,
                     "on_tap": _parse_keycode(args.tap),
                     "on_hold": _parse_keycode(args.hold) if args.hold else 0,
                     "on_double_tap": _parse_keycode(args.double) if args.double else 0,
                     "on_tap_hold": _parse_keycode(args.tap_hold) if args.tap_hold else 0,
                     "term_ms": args.term}
        except ValueError as e:
            print(f"polyctl: {e}", file=sys.stderr)
            return 2
        words = [entry[k] for k in ("on_tap", "on_hold", "on_double_tap", "on_tap_hold", "term_ms")]
        if not Combos.tap_dance_valid(*words):
            print("polyctl: actions must be plain or modified keys, MO(n), TO(n) or TG(n); "
                  f"the term 0 or {Combos.TERM_MIN_MS}..{Combos.TERM_MAX_MS} ms in "
                  f"{Combos.TERM_STEP_MS} ms steps", file=sys.stderr)
            return 2
    res = client.call(protocol.M_COMBOS_SET, {"tap_dances": [entry]})
    print(f"tap dance {args.slot} (TD({slot})) {'cleared' if args.tapdance_action == 'clear' else 'set'}"
          + ("" if res.get("other_half") else " (the other half did not take the copy)"))
    # 1 when only this half stored it, so a script can retry.
    return 0 if res.get("other_half") else 1


def _cmd_tap_terms(client, args):
    if args.tapping is None and args.flow_tap is None and args.auto_shift is None \
            and args.auto_shift_ms is None:
        _print_tap_terms("", client.call(protocol.M_TAP_TERMS_GET, {}))
        return 0
    for name, value, valid in (("--tapping", args.tapping, TapTerms.tapping_valid),
                               ("--flow-tap", args.flow_tap, TapTerms.flow_tap_valid),
                               ("--auto-shift-ms", args.auto_shift_ms, TapTerms.auto_shift_valid)):
        if value is not None and not valid(value):
            print(f"polyctl: {name} {value} is outside the allowed range "
                  f"(tapping {TapTerms.TAPPING_MIN_MS}..{TapTerms.TAPPING_MAX_MS} ms, "
                  f"flow tap {TapTerms.FLOW_TAP_MIN_MS}..{TapTerms.FLOW_TAP_MAX_MS} ms, "
                  f"auto shift {TapTerms.AUTO_SHIFT_MIN_MS}..{TapTerms.AUTO_SHIFT_MAX_MS} ms, "
                  f"{TapTerms.STEP_MS} ms steps)", file=sys.stderr)
            return 2
    auto_shift = None if args.auto_shift is None else args.auto_shift == "on"
    terms = client.call(protocol.M_TAP_TERMS_SET,
                        {"tapping_term": args.tapping, "flow_tap_term": args.flow_tap,
                         "auto_shift": auto_shift, "auto_shift_ms": args.auto_shift_ms})
    _print_tap_terms("set: ", terms)
    return 0


def _cmd_forwarder(_client, args):
    """Pair a forwarder with the keyboard computer (services/forwarder_pairing.py).
    Local file access: needs no running host."""
    from polyhost.services import forwarder_pairing as fp
    if args.forwarder_cmd == "pairing-code":
        from polyhost.cli.pairing_output import print_pairing_code
        print_pairing_code(fp.pairing_code())
        return 0
    if args.forwarder_cmd == "pair":
        key = fp.parse_code(args.code)
        if key is None:
            print("polyctl: not a pairing code (64 letters a-f and digits, in groups of 8)",
                  file=sys.stderr)
            return 2
        print(f"paired: key saved to {fp.save_paired_key(key)}; restart the forwarder")
        return 0
    if args.forwarder_cmd == "unpair":
        print("pairing removed" if fp.forget_pairing() else "no pairing to remove")
        return 0
    return 2


def _cmd_attention(client, args):
    """Run the focus ripple on a key (firmware v32+), or cancel it."""
    if args.cancel:
        client.call(protocol.M_KEY_ATTENTION, {"cancel": True})
        print("key attention cancelled")
        return 0
    if args.midi:
        client.call(protocol.M_MIDI_GUIDE, {"reset": args.reset})
        print("MIDI guide started" + (" (every MIDI program gets it again)" if args.reset else ""))
        return 0
    if args.row is None or args.col is None:
        print("polyctl: give ROW and COL, or --cancel", file=sys.stderr)
        return 2
    client.call(protocol.M_KEY_ATTENTION, {"row": args.row, "col": args.col,
                                           "count": args.count, "period_ms": args.period_ms})
    times = "until cancelled" if args.count == 0 else f"{args.count} time(s)"
    print(f"key attention on row {args.row}, col {args.col}: {times}, "
          f"every {args.period_ms} ms")
    return 0


def _cmd_fx(client, args):
    """Draw a particle effect over the keycaps (firmware v42+, split72), or stop it."""
    if args.effect == "list":
        for name in _screen_fx.preset_names():
            print(name)
        print("custom (needs --spec FILE, a JSON spec; see polyhost/services/screen_fx.py)")
        return 0
    if args.effect == "off":
        client.call(protocol.M_SCREEN_FX, {"effect": "off"})
        print("screen effect stopped")
        return 0
    params = {"effect": args.effect, "seconds": args.seconds}
    if args.effect == "custom":
        if not args.spec:
            print("custom needs --spec FILE", file=sys.stderr)
            return 2
        try:
            with open(args.spec, encoding="utf-8") as fh:
                params["spec"] = json.load(fh)
        except (OSError, ValueError) as exc:   # ValueError covers json.JSONDecodeError
            print(f"cannot read the spec {args.spec}: {exc}", file=sys.stderr)
            return 2
    elif args.spec:
        print("--spec goes with custom only", file=sys.stderr)
        return 2
    client.call(protocol.M_SCREEN_FX, params)
    print(f"{args.effect} for {args.seconds} s")
    return 0


def _print_tutorial_state(state):
    if not state:
        print("no tutorial is running")
        return
    if state.get("finished"):
        print(f"tutorial {state['id']}: {state['finished']}")
        return
    print(f"tutorial {state['id']}: step {state['step'] + 1} of {state['steps']}")
    for line in state.get("say") or ():
        print(f"  | {line}")
    text = (state.get("text") or {}).get("en")
    if text:
        print(f"  {text}")
    wait = state.get("wait") or {}
    if state.get("remaining_s") is not None:
        print(f"  ends in {state['remaining_s']} s")
    elif state.get("auto"):
        print(f"  ends when the keyboard reports: {wait.get('kind')} {wait.get('value')}")
    else:
        print(f"  ends with: polyctl tutorial next (waits for {wait.get('kind')})")
    if state.get("ring_error"):
        print(f"  no ring: {state['ring_error']}")


def _cmd_tutorial(client, args):
    """List, start, step through or stop a tutorial (services/tutorials)."""
    cmd = args.tutorial_cmd or "list"
    if cmd == "list":
        info = client.call(protocol.M_TUTORIALS_LIST, {})
        if getattr(args, "json", False):
            print(json.dumps(info, indent=2))
            return 0
        protocol_version = info.get("protocol") or 0
        for t in info.get("tutorials", []):
            title = t["title"].get("en") or next(iter(t["title"].values()), "")
            badge = "" if protocol_version >= t["min_protocol"] else \
                f"  (needs firmware protocol {t['min_protocol']})"
            print(f"  {t['category']:<10} {t['id']:<24} {title}{badge}")
        if not info.get("tutorials"):
            print("  (no tutorials)")
        for e in info.get("errors", []):
            print(f"  error: {e['path']}: {e['error']}")
        print(f"user folder: {info.get('user_dir')}")
        return 0
    if cmd == "status":
        _print_tutorial_state(client.call(protocol.M_TUTORIAL_STATE, {}))
        return 0
    if cmd == "start":
        _print_tutorial_state(client.call(protocol.M_TUTORIAL_START, {"id": args.id}))
        return 0
    _print_tutorial_state(client.call(protocol.M_TUTORIAL_ACTION, {"action": cmd}))
    return 0


def _cmd_agents(client, args):
    """List, report, label or forget AI agent sessions (services/agents)."""
    if args.agents_cmd == "list":
        info = client.call(protocol.M_AGENTS_LIST, {})
        if args.json:
            print(json.dumps(info, indent=2))
            return 0
        state = "on" if info.get("enabled") else "off (polyctl settings set agents_enabled true)"
        print(f"agent keys: {state}; keyboard {'active' if info.get('active') else 'not active'}; "
              f"page {info.get('page', 0) + 1} of {info.get('pages', 1)}")
        for a in info.get("agents", []):
            wait = "?" if a.get("waiting_inferred") else ""
            print(f"  p{a['page'] + 1} key {(a['key'] + 1) % 10}  {a['state'] + wait:<9} "
                  f"{a['vendor']:<12} {a['headline'][:40]:<40} {a['session_id'][:24]}")
        if not info.get("agents"):
            print("  (no agents reported)")
        press = info.get("last_press")
        if press:
            names = {10: "ESC (next page)", 11: "- (dictation)", 12: "+ (next waiting)"}
            key = press.get("key")
            label = names.get(key, f"key {(key + 1) % 10}" if isinstance(key, int) else "?")
            when = time.strftime("%H:%M:%S", time.localtime(press.get("at", 0)))
            print(f"last AI-key press: {label} at {when}: {press.get('result')}"
                  + (f" ({press['agent']})" if press.get("agent") else ""))
        else:
            print("last AI-key press: none read since the host started")
        return 0
    if args.agents_cmd == "report":
        agent = client.call(protocol.M_AGENTS_REPORT, {
            "vendor": args.vendor, "session_id": args.session, "state": args.state,
            "headline": args.headline, "cwd": args.cwd, "pid": args.pid})
        print(json.dumps(agent) if agent else "removed")
        return 0
    if args.agents_cmd == "label":
        client.call(protocol.M_AGENTS_LABEL, {"vendor": args.vendor,
                                              "session_id": args.session, "text": args.text})
        return 0
    if args.agents_cmd == "forget":
        if args.inactive:
            n = client.call(protocol.M_AGENTS_FORGET_INACTIVE, {})
            print(f"removed {n} inactive agent(s)")
            return 0
        if not args.vendor or not args.session:
            print("polyctl: give VENDOR and SESSION, or --inactive", file=sys.stderr)
            return 2
        client.call(protocol.M_AGENTS_FORGET, {"vendor": args.vendor, "session_id": args.session})
        return 0
    if args.agents_cmd == "cloud":
        return _cmd_agents_cloud(client, args)
    return 2


def _read_join_code(args) -> str:
    """The join code: the argument, else stdin (a pipe), else typed without echo,
    so it does not land in the shell history."""
    if args.code:
        return args.code
    if not sys.stdin.isatty():
        return sys.stdin.read()
    import getpass
    return getpass.getpass("Join code (from the other computer): ")


def _cmd_agents_cloud(client, args):
    """`polyctl agents cloud [status|connect|join-code|join|leave|disconnect]`."""
    if args.cloud_cmd == "join-code":
        code = client.call(protocol.M_AGENTS_CLOUD_JOIN_CODE, {})
        print("Treat this code like a password: it reads and writes this channel's "
              "cloud sessions. On the other computer: polyctl agents cloud join",
              file=sys.stderr)
        print(code)
        return 0
    if args.cloud_cmd == "join":
        client.call(protocol.M_AGENTS_CLOUD_JOIN, {"code": _read_join_code(args).strip(),
                                                   "replace": bool(args.replace)})
        print("cloud sessions: joined the channel")
        return 0
    if args.cloud_cmd == "leave":
        result = client.call(protocol.M_AGENTS_CLOUD_LEAVE, {})
        print(f"cloud sessions: {result} on this computer; the channel stays on the relay "
              "for the other computers")
        return 0
    if args.cloud_cmd == "disconnect":
        result = client.call(protocol.M_AGENTS_CLOUD_DISCONNECT, {})
        if args.json:
            print(json.dumps({"disconnected": True, "relay": result}))
        else:
            print(f"cloud sessions disconnected (relay: {result})")
        return 0
    method = (protocol.M_AGENTS_CLOUD_CONNECT if args.cloud_cmd == "connect"
              else protocol.M_AGENTS_CLOUD_STATUS)
    info = client.call(method, {})
    if args.json:
        print(json.dumps(info, indent=2))
        return 0
    if not info.get("configured"):
        print("cloud sessions: not set up (polyctl agents cloud connect)")
        return 0
    conn = info.get("connection") or {}
    state = conn.get("state", "stopped")
    if state == "stopped" and not info.get("agents_enabled"):
        state = "stopped (agent keys off: polyctl settings set agents_enabled true)"
    print(f"cloud sessions: relay connection {state}"
          + (f" ({conn['error']})" if conn.get("error") else ""))
    setup = info.get("setup") or {}
    print("\nIn the claude.ai cloud environment's settings (use a personal environment):")
    print(f"  environment variable  {setup.get('variable')}={setup.get('config')}")
    print(f"  allowed host          {setup.get('host')}  (when network access is Limited)")
    print("  setup script:")
    for line in str(setup.get("script", "")).splitlines():
        print(f"    {line}")
    return 0


# `agents hooks check` gives a probe this long: a host that accepts the
# connection and never answers would otherwise hold the command (the hook itself
# is bounded by AGENT_HOOK_DEADLINE_S).
HOOK_PROBE_DEADLINE_S = 4.0


def _probe_hook_target(target, source="") -> tuple[str, bool, str]:
    """(where, reachable, detail) for the host a hook reports to: the same connect
    and authentication a hook does, without sending a report. Bounded by
    HOOK_PROBE_DEADLINE_S."""
    import threading
    if target:
        where = f"{target['host']}:{target['port']}" if target.get("port") else str(target["host"])
        where += f" ({source})" if source else ""
    else:
        where = "this computer's host"
    answer = {}

    def probe():
        try:
            if not target:
                connect().close()
            else:
                from polyhost.server.window_report_client import connect as connect_report
                authkey = None
                if target.get("authkey_file"):
                    with open(target["authkey_file"], "rb") as fh:
                        authkey = fh.read().strip()
                connect_report(target["host"], port=target.get("port"), authkey=authkey,
                               timeout=2.0).close()
            answer["ok"] = True
        except (FileNotFoundError, ConnectionRefusedError) as e:
            answer["detail"] = (f"{type(e).__name__}: PolyHost is not running here"
                                if not target else f"{type(e).__name__}: {e}")
        except Exception as e:  # noqa: BLE001 - every failure is the answer
            answer["detail"] = f"{type(e).__name__}: {e}"
    worker = threading.Thread(target=probe, name="hooks-check", daemon=True)
    worker.start()
    worker.join(HOOK_PROBE_DEADLINE_S)
    if worker.is_alive():
        return where, False, f"no answer within {HOOK_PROBE_DEADLINE_S:g} s"
    return where, bool(answer.get("ok")), answer.get("detail", "")


def _cmd_agents_hooks_check(args) -> int:
    """`polyctl agents hooks check [vendor]`: is each agent's hook installed, does
    the host it reports to answer, and the last lines of the hook log. 0 when the
    hosts answer and no installed hook is broken. Hooks installed with `--host`
    are probed at that host; the others at `--host` given here, the forwarder's
    target, or this computer's host."""
    from polyhost.services.agents import hook_install, hook_log
    source = "--host" if args.host else "the forwarder running on this computer"
    default = _probe_hook_target(_agent_hook_target(args), source)
    print(f"Hooks without --host report to {default[0]}: "
          + ("answers" if default[1] else f"NOT REACHED ({default[2]})"))
    probes = {None: default}
    failed = False
    used_default = False
    listed = 0
    vendors = [args.vendor] if args.vendor else list(hook_install.VENDORS)
    for vendor in vendors:
        status = hook_install.status(vendor)
        lines = hook_log.tail(3, vendor)
        if not args.vendor and status.state == hook_install.STATE_NOT_INSTALLED and not lines:
            continue    # an agent this computer does not use
        listed += 1
        failed |= status.state in (hook_install.STATE_ERROR, hook_install.STATE_CONFLICT)
        print(f"\n{vendor}: hooks {status.state} ({status.path})"
              + (f": {status.detail}" if status.detail else ""))
        pinned = None if args.host else hook_install.pinned_target(vendor)
        key = (pinned["host"], pinned.get("authkey_file")) if pinned else None
        if key not in probes:
            probes[key] = _probe_hook_target(pinned, "--host in its hooks")
        where, reachable, detail = probes[key]
        if pinned:
            print(f"  Reports to {where}: " + ("answers" if reachable
                                               else f"NOT REACHED ({detail})"))
            failed |= not reachable
        else:
            used_default = True
        if status.state == hook_install.STATE_OUTDATED:
            print("  Reinstall: polyctl agents hooks install " + vendor)
        print("  Last hook runs:" if lines else "  No hook run logged yet.")
        for line in lines:
            print("    " + line)
    print(f"\nHook log: {hook_log.default_path()}")
    # The default target counts when an agent reports there, or when no agent is
    # listed (nothing installed yet: that host must still answer).
    if used_default or not listed:
        failed |= not default[1]
    return 1 if failed else 0


def _cmd_agents_hooks(_client, args):
    """`polyctl agents hooks install|uninstall <vendor>`: edit the agent's own config.
    Local: needs no running host. Shows the diff and asks before writing.
    `polyctl agents hooks check [vendor]`: see _cmd_agents_hooks_check."""
    import difflib
    import os
    from polyhost.services.agents import hook_install
    if args.hooks_cmd == "check":
        return _cmd_agents_hooks_check(args)
    if not args.vendor:
        print("polyctl: give the agent: " + ", ".join(hook_install.VENDORS), file=sys.stderr)
        return 2
    extra = []
    if args.host:
        extra += ["--host", args.host]
    if args.authkey_file:
        extra += ["--authkey-file", os.path.abspath(args.authkey_file)]
    changes = hook_install.plan(args.vendor, install=args.hooks_cmd == "install",
                                extra_args=extra)
    if args.vendor == "codex" and args.hooks_cmd == "install" and not changes:
        conflict = hook_install.codex_conflict(os.path.expanduser("~"))
        if conflict:
            print(conflict, file=sys.stderr)
            return 1
    if not changes:
        print("Nothing to change: the hooks are already as they should be.")
        return 0
    for change in changes:
        diff = difflib.unified_diff(change.before.splitlines(), change.after.splitlines(),
                                    change.path + " (now)", change.path + " (new)",
                                    lineterm="")
        print("\n".join(diff) or f"(remove {change.path})")
    if args.dry_run:
        return 0
    if not args.yes:
        answer = input("Write these changes? A copy of each file is kept as "
                       "<file>.polykybd.bak. [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing written.")
            return 1
    for path in hook_install.apply(changes):
        print(f"wrote {path}")
    if args.vendor == "claude-code":
        print("Start a new Claude Code session (or run /hooks) to load the hooks.")
    return 0


def _read_hook_payload(args):
    """The hook's JSON: an argument (Codex `notify` passes it last) or stdin."""
    text = args.payload
    if not text and not sys.stdin.isatty():
        text = sys.stdin.read()
    try:
        payload = json.loads(text or "{}")
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _agent_hook_target(args):
    """Where a hook reports on a forwarder's machine: `--host` when given, else the
    target the running forwarder wrote (services/agents/remote.py), read on every
    call so a forwarder that moves to another computer takes the hooks along.
    None: report to this machine's own host."""
    if args.host:
        return {"host": args.host, "authkey_file": args.authkey_file}
    from polyhost.services.agents.remote import read_forwarder_target
    return read_forwarder_target()


# The whole report (stdin, connect, HELLO, the call) gets this long; then the hook
# exits 0 anyway. Below the 5 s the Gemini and Copilot hook configs allow.
AGENT_HOOK_DEADLINE_S = 4.0


def _agents_hook_main(args) -> int:
    """`polyctl agents hook <vendor>`: the command an agent's hook runs.

    ⚠️ Always exits 0 and prints nothing: a hook that fails or writes to stdout
    can block or steer the agent, and a keyboard light is not worth that.
    ⚠️ Bounded: a host that accepts the connection and never answers would hold
    the agent. The report runs on a daemon thread, which cannot keep the process
    alive, and is abandoned after AGENT_HOOK_DEADLINE_S.
    Each run writes one line to the hook log (services/agents/hook_log.py), here on
    the main thread, so an abandoned report is logged too, with how far it got."""
    import threading
    from polyhost.services.agents import hook_log
    progress = {"stage": "start", "result": "", "event": getattr(args, "event", None) or "",
                "state": "", "session": "", "target": "local"}
    started = time.monotonic()
    worker = threading.Thread(target=_agents_hook_report, args=(args, progress),
                              name="agents-hook", daemon=True)
    worker.start()
    worker.join(AGENT_HOOK_DEADLINE_S)
    result = (f"timeout in {progress['stage']}" if worker.is_alive()
              else progress["result"] or "ok")
    hook_log.write(getattr(args, "vendor", ""), progress["event"], progress["state"], progress["session"],
                   progress["target"], result, (time.monotonic() - started) * 1000)
    return 0


def _agents_hook_report(args, progress=None) -> None:
    """The report itself (see _agents_hook_main). Never raises. `progress` gets the
    fields of the hook log line, and the stage the report is in."""
    progress = progress if progress is not None else {}
    try:
        import os
        from polyhost.services.agents.hooks import event_name, interpret, transcript_title
        progress["stage"] = "read"
        payload = _read_hook_payload(args)
        progress["event"] = event_name(payload, args.event or "")
        report = interpret(payload, event=args.event or "")
        if report is None:
            progress["result"] = "ignored (no state for this event)"
            return
        progress["session"] = str(report.get("session_id") or "")
        from polyhost.services.agents.procs import agent_pid
        # The agent's own process, past the shell that runs this hook: the host
        # removes the key when it exits (a closed terminal sends no SessionEnd).
        report.update(vendor=args.vendor, pid=agent_pid(), surface="cli")
        # By name on the wire: the network endpoint accepts only state names
        # (remote.sanitize_report), and the local core parses names too.
        state = report.get("state")
        if hasattr(state, "name"):
            report["state"] = state.name.lower()
        progress["state"] = str(report.get("state") or "")
        # The session's own title (Claude Code), so two sessions in one folder are
        # told apart. Only the title is sent, never the transcript.
        title = transcript_title(payload.get("transcript_path"))
        if title:
            report["headline"] = title
        progress["stage"] = "target"
        target = _agent_hook_target(args)
        if target:
            # This machine runs a forwarder, the keyboard is on another: send the
            # report over the authenticated window-report endpoint, named with
            # this machine (the forwarder uses the same name, socket.gethostname).
            import socket
            from polyhost.server.window_report_client import connect as connect_report
            progress["target"] = (f"{target['host']}:{target['port']}" if target.get("port")
                                  else str(target["host"]))
            authkey = None
            if target.get("authkey_file"):
                progress["stage"] = "authkey"
                with open(target["authkey_file"], "rb") as fh:
                    authkey = fh.read().strip()
            report["machine"] = target.get("machine") or socket.gethostname()
            from polyhost.settings import read_setting
            if read_setting("agents_anonymize", False):
                from polyhost.services.agents.remote import anonymize_report
                report = anonymize_report(report)
            progress["stage"] = "connect"
            remote = connect_report(target["host"], port=target.get("port"),
                                    authkey=authkey, timeout=2.0)
            try:
                progress["stage"] = "report"
                remote.call(protocol.M_AGENTS_REPORT, report)
            finally:
                remote.close()
            return
        progress["stage"] = "connect"
        client = connect()
        try:
            progress["stage"] = "report"
            client.call(protocol.M_AGENTS_REPORT, report)
        finally:
            client.close()
    except Exception as e:  # noqa: BLE001 - see the docstring
        progress["result"] = f"failed in {progress.get('stage', '?')}: {type(e).__name__}: {e}"
    return


def _cmd_handedness(client, args):
    """Assign which half is left. The side named is the CONNECTED (master) one.

    HID commands only reach the half with the USB cable, so `left` means "the
    half I am talking to is the left one". Backwards swaps both sides, hence the
    mandatory argument and the confirmation line naming both halves. No `--yes`:
    typing the side is already deliberate.

    Both halves reboot (~10 s, no replug). The keyboard resets right after cmd 25
    without a reliable reply, so {"queued": True} means sent, not applied.
    Confirm from the boot banner (`hand: LEFT (flash stamp)`).

    `--split-vbus on|off` (protocol 24) marks the CONNECTED half as a Rev.2 board
    or clears the mark. Rev.2 boards pass VBUS over the split cable, so both
    halves would become master; with the mark the master is the half that
    enumerates. Stored per half: run once per half, each plugged in alone. The
    banner's `board:` line shows it.
    """
    master_is_left = args.side == "left"
    other = "RIGHT" if master_is_left else "LEFT"
    if args.split_vbus is not None:
        # Its own method, so an older daemon refuses it instead of dropping the flag.
        print(f"setting the connected half to {args.side.upper()} and its Rev.2 "
              f"split-VBUS flag {args.split_vbus}…")
        client.call(protocol.M_SET_HANDEDNESS_BOARD,
                    {"master_is_left": master_is_left, "split_vbus": args.split_vbus == "on"})
    else:
        print(f"setting the connected half to {args.side.upper()} "
              f"(the other half becomes {other})…")
        client.call(protocol.M_SET_HANDEDNESS, {"master_is_left": master_is_left})
    print("sent; both halves save the new side and reboot onto it (about 10 s, "
          "no replug needed)")
    return 0


def _cmd_newer_policy(client, args):
    client.call(protocol.M_SET_NEWER_FW_POLICY, {"choice": args.choice})
    print(f"newer-firmware policy set to {args.choice}")
    return 0


# Derived from the shared GlyphScript enum so new scripts appear automatically.
_GLYPH_SCRIPT_VALUES = {s.name.lower(): s.value for s in GlyphScript}
_GLYPH_SCRIPT_NAMES = {v: k for k, v in _GLYPH_SCRIPT_VALUES.items()}


# A CLOSED set the firmware validates (cmd 30's placement byte, firmware v26+).
_GLYPH_PLACEMENT_VALUES = {s.name.lower().replace("_", "-"): s.value for s in GlyphPlacement}
_GLYPH_PLACEMENT_NAMES = {v: k for k, v in _GLYPH_PLACEMENT_VALUES.items()}


def _cmd_glyph_script(client, args):
    if args.script is None and args.placement is None:
        value = client.call(protocol.M_GLYPH_SCRIPT_GET, {})
        print(f"glyph script: {_GLYPH_SCRIPT_NAMES.get(value, value)} ({value})")
        try:
            place = client.call(protocol.M_GLYPH_PLACEMENT_GET, {})
            print(f"placement: {_GLYPH_PLACEMENT_NAMES.get(place, place)} ({place})")
        except RpcError as e:
            print(f"placement: not available ({e})")
        return 0
    if args.script is not None:
        value = _GLYPH_SCRIPT_VALUES[args.script]
        client.call(protocol.M_GLYPH_SCRIPT_SET, {"value": value})
        print(f"glyph script set to {args.script} ({value})")
    if args.placement is not None:
        place = _GLYPH_PLACEMENT_VALUES[args.placement]
        client.call(protocol.M_GLYPH_PLACEMENT_SET, {"value": place})
        print(f"placement set to {args.placement} ({place})")
    return 0


# Derived from the shared GlyphSize enum. ⚠️ Unlike the script list above, this one
# is a CLOSED set the firmware validates — do not let a user pass a raw integer.
_GLYPH_SIZE_VALUES = {s.name.lower(): s.value for s in GlyphSize}
_GLYPH_SIZE_NAMES = {v: k for k, v in _GLYPH_SIZE_VALUES.items()}


def _cmd_glyph_size(client, args):
    if args.size is None:
        value = client.call(protocol.M_GLYPH_SIZE_GET, {})
        print(f"glyph size: {_GLYPH_SIZE_NAMES.get(value, value)} ({value})")
    else:
        value = _GLYPH_SIZE_VALUES[args.size]
        client.call(protocol.M_GLYPH_SIZE_SET, {"value": value})
        print(f"glyph size set to {args.size} ({value})")
    return 0


# Order IS the wire value -- index 0 is POLY_MACRO_STYLE_INDEX. Kept as plain strings
# rather than importing the device enum, because polyctl never imports the device layer.
_STYLES = ["index", "icon", "text", "icononly"]


def _style_name(value):
    return _STYLES[value] if 0 <= value < len(_STYLES) else f"unknown({value})"


def _parse_codepoint(text):
    """Accept U+1F4E7, 0x1F4E7, 1F4E7 or a single literal character."""
    t = text.strip()
    if len(t) == 1 and not t.isdigit():
        return ord(t)
    body = t[2:] if t.upper().startswith(("U+", "0X")) else t
    try:
        return int(body, 16)
    except ValueError:
        raise ValueError(f"not a codepoint: {text!r} (try U+1F4E7, 0x1F4E7 or the "
                         f"character itself)") from None


def _macro_summary(m, label_len):
    """One line per macro: what it is called, what it types, what it costs."""
    label = m["label"] or "-"
    if m["text"] is not None:
        what = repr(m["text"]) if m["text"] else "(empty)"
    else:
        # Not expressible as text -- show the shape rather than pretending.
        kinds = ", ".join(f"{s['kind']}" for s in m["steps"][:4])
        more = "..." if len(m["steps"]) > 4 else ""
        what = f"<{len(m['steps'])} steps: {kinds}{more}>"
    return f"M{m['id']:<3} {label:<{label_len}}  {m['bytes']:>4}B  {what}"


def _cmd_macro(client, args):
    action = args.macro_action or "list"

    if action == "list":
        info = client.call(protocol.M_MACRO_LIST, {})
        width = max([len(m["label"]) for m in info["macros"]] + [5])
        for m in info["macros"]:
            print(_macro_summary(m, width))
        pct = (100 * info["used"] // info["capacity"]) if info["capacity"] else 0
        print(f"\n{info['used']} of {info['capacity']} bytes used ({pct}%) "
              f"across {info['count']} macros; labels up to {info['label_len']} chars")
        return 0

    if action == "get":
        info = client.call(protocol.M_MACRO_LIST, {})
        for m in info["macros"]:
            if m["id"] == args.id:
                print(f"label: {m['label']!r}")
                print(f"style: {_style_name(m.get('style', 0))}")
                if m.get("icon"):
                    print(f"icon:  U+{m['icon']:04X}")
                if m["text"] is not None:
                    print(f"text:  {m['text']!r}")
                else:
                    # The script form as well as the rows: it is the one output that can
                    # be pasted straight back into `--script`, which the numbered list
                    # never could.
                    from polyhost.services import macro_body, macro_script
                    steps = [macro_body.Step(**st) for st in m["steps"]]
                    print(f"script: {macro_script.format(steps)}")
                    for i, s in enumerate(m["steps"]):
                        detail = f"{s['ms']} ms" if s["kind"] == "delay" else f"{s['code']:#04x}"
                        print(f"  {i:>3} {s['kind']:<6} {detail}")
                print(f"bytes: {m['bytes']}")
                return 0
        print(f"no macro {args.id}", file=sys.stderr)
        return 1

    if action == "set":
        params = {"id": args.id}
        if args.text is not None and args.script is not None:
            print("--text and --script both set the body; pass one", file=sys.stderr)
            return 1
        if args.text is not None:
            params["text"] = args.text
        if args.script is not None:
            # Parsed HERE rather than sent as text, so a typo is a message with the bad
            # token in it and nothing is written -- the daemon would otherwise refuse a
            # body it could not name a reason for.
            from polyhost.services import macro_body, macro_script
            try:
                steps = macro_script.parse(args.script)
            except (macro_script.ScriptError, macro_body.MacroError) as e:
                print(str(e), file=sys.stderr)
                return 1
            params["steps"] = [{"kind": st.kind, "code": st.code, "ms": st.ms}
                               for st in steps]
        if args.label is not None:
            params["label"] = args.label
        if args.style is not None:
            params["style"] = _STYLES.index(args.style)
        if args.icon is not None:
            try:
                params["icon"] = _parse_codepoint(args.icon)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 1
        if len(params) == 1:
            print("nothing to set: pass --text, --label, --style and/or --icon",
                  file=sys.stderr)
            return 1
        client.call(protocol.M_MACRO_SET, params)
        print(f"macro {args.id} updated")
        return 0

    if action == "clear":
        client.call(protocol.M_MACRO_CLEAR, {"id": args.id})
        print(f"macro {args.id} cleared")
        return 0

    print(f"unknown macro action {action!r}", file=sys.stderr)
    return 1


def _cmd_unicode_mode(client, args):
    """Re-detect the host's unicode input method and re-push it to the keyboard.

    The mode is normally sent once per connect, so installing (or quitting)
    WinCompose on Windows otherwise takes effect only after a replug."""
    result = client.call(protocol.M_UNICODE_MODE_REFRESH, {})
    mode = (result or {}).get("mode", "?")
    print(f"unicode mode re-applied: {mode}")
    return 0


def _cmd_crash(client, args):
    """Read (or clear) the firmware crash record over HID cmd 39 (firmware v16+)."""
    if args.crash_action == "clear":
        client.call(protocol.M_CRASH_CLEAR, {})
        print("crash record cleared")
        return 0
    which = 1 if args.slave else 0
    rec = client.call(protocol.M_CRASH_GET, {"which": which})
    side = "slave" if args.slave else "master"
    if not rec:
        print(f"no crash record on the {side} half")
        return 0
    if args.json:
        print(json.dumps(rec, indent=2))
        return 0
    from polyhost.services.crash_report import CrashRecord, freshness_text, summarize  # stdlib-only module
    r = CrashRecord.from_dict(rec)
    print(summarize(r))
    print(f"  {r.as_console_line()}")
    print(f"  reset reason: {r.reset_reason_text}; exception vector: {r.vector}; "
          f"{freshness_text(r)}")
    return 0


def _cmd_reboot(client, args):
    client.call(protocol.M_REBOOT, {})
    print("rebooting the keyboard (both halves)")
    return 0


def _cmd_bootloop(client, args):
    """Reboot repeatedly until a boot problem shows up (cmd 43 + cmd 39, v22+)."""
    if args.cancel:
        client.call(protocol.M_BOOT_LOOP_CANCEL, {})
        print("cancelling the boot-loop test")
        return 0
    # Subscribe BEFORE starting so no progress event is missed.
    client.subscribe_events()
    client.call(protocol.M_BOOT_LOOP_START, {"rounds": args.rounds})
    print(f"boot-loop test: up to {args.rounds} reboot(s); Ctrl+C leaves it running, "
          f"`polyctl bootloop --cancel` stops it")
    for name, payload in client.events():
        payload = payload or {}
        if name == "boot_loop_progress":
            print(f"  [{payload.get('round')}/{payload.get('rounds')}] {payload.get('msg')}")
        elif name == "boot_loop_done":
            print(payload.get("msg"))
            rec = payload.get("record")
            if rec:
                from polyhost.services.crash_report import CrashRecord, summarize  # stdlib-only module
                r = CrashRecord.from_dict(rec)
                print(summarize(r))
                print(f"  {r.as_console_line()}")
            return 0 if payload.get("result") in ("clean", "cancelled") else 1
    print("error: connection closed before the boot-loop test finished", file=sys.stderr)
    return 1


def _cmd_replay_anim(client, args):
    client.call(protocol.M_REPLAY_ANIM, {})
    print("replaying startup animation")
    return 0


def _cmd_overlay(client, args):
    if args.overlay_action == "send":
        client.call(protocol.M_OVERLAY_SEND, {"files": list(args.files)})
        print(f"queued {len(args.files)} overlay file(s)")
    elif args.overlay_action == "enable":
        client.call(protocol.M_OVERLAY_ENABLE)
        print("overlays enabled")
    elif args.overlay_action == "disable":
        client.call(protocol.M_OVERLAY_DISABLE)
        print("overlays disabled")
    else:  # reset
        client.call(protocol.M_OVERLAY_RESET)
        print("overlays reset")
    return 0


def _cmd_keymap(client, args):
    if args.keymap_action == "layer-count":
        _print_result(client.call(protocol.M_KEYMAP_LAYER_COUNT))
    elif args.keymap_action == "layer-names":
        ok, names = client.call(protocol.M_KEYMAP_LAYER_NAMES)
        if ok:
            for idx, name in enumerate(names):
                print(f"{idx}  {name}")
        else:
            _print_result((ok, names))
        return 0 if ok else 1
    elif args.keymap_action == "default-layer":
        _print_result(client.call(protocol.M_KEYMAP_DEFAULT_LAYER))
    elif args.keymap_action == "buffer":
        _print_result(client.call(protocol.M_KEYMAP_BUFFER))
    else:  # set
        client.call(protocol.M_KEYMAP_SET, {
            "layer": args.layer,
            "row": args.row,
            "col": args.col,
            "keycode": args.keycode,
        })
        print(f"keymap[{args.layer}][{args.row}][{args.col}] = {args.keycode}")
    return 0


def _cmd_commands(client, args):
    with open(args.file, encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    client.call(protocol.M_COMMANDS_EXECUTE, {"lines": lines})
    print(f"queued {len(lines)} command line(s)")
    return 0


def _flash_kind_label(payload):
    """The noun for a fontpack_flash_* payload ('font pack' / 'game data' /
    'engine pack'). Imported lazily so this module stays Qt-free and cheap."""
    from polyhost.core.events import flash_kind_label   # stdlib-only constants module
    return flash_kind_label(payload)


def _fmt_progress(label, payload):
    pct = (payload or {}).get("pct")
    msg = (payload or {}).get("msg", "")
    if isinstance(pct, int) and pct >= 0:
        return f"  {label} [{pct:3d}%] {msg}"
    return f"  {label}: {msg}"


def _cmd_fw(client, args):
    if getattr(args, "fw_action", None) == "flash":
        # Subscribe BEFORE issuing the flash so no progress event is missed,
        # then stream until the terminal done event.
        client.subscribe_events()
        # A bad file / absent device fails fast here as an RpcError.
        client.call(protocol.M_FW_FLASH, {"path": args.file, "apply": bool(args.apply)})
        print(f"flashing {args.file}{' (will apply on success)' if args.apply else ''}…")
        for name, payload in client.events():
            if name == "fw_flash_progress":
                print(_fmt_progress("flash", payload))
            elif name == "fw_apply_progress":
                print(_fmt_progress("apply", payload))
            elif name == "fw_flash_done":
                if not (payload or {}).get("ok"):
                    print(f"flash failed: {(payload or {}).get('msg')}", file=sys.stderr)
                    return 1
                print(f"flash complete: {(payload or {}).get('msg')}")
                if not args.apply:
                    return 0
            elif name == "fw_apply_done":
                ok = (payload or {}).get("ok")
                m = (payload or {}).get("msg")
                if ok:
                    print(f"applied: {m}")
                    return 0
                print(f"apply failed: {m}", file=sys.stderr)
                return 1
        print("error: connection closed before flash completed", file=sys.stderr)
        return 1
    # Default: a LIVE version read (HID cmd 0x43), not the cached handshake
    # string, so it is evidence right after a flash. Size + CRC come in the same
    # reply.
    res = client.call(protocol.M_FW_VERSION) or {}
    if isinstance(res, dict):
        print(res.get("version", "?"))
        size, crc = res.get("fw_size"), res.get("fw_crc")
        if size is not None and crc is not None:
            print(f"  image {size} bytes, crc32 0x{crc:08x}")
    else:                                   # older daemon: bare version string
        print(res)
    return 0


def _stream_fontpack_op(client, method, params, verb):
    """Issue a fontpack RPC and stream its fontpack_flash_* events. Returns exit code.

    The doom easter egg's game data (.whx) and engine pack (.plyx) ride the same
    transport and therefore the same events, so the progress label comes from the
    payload's "kind" — printing a hardcoded "fontpack" mislabelled those installs."""
    # Subscribe BEFORE issuing the op so no progress event is missed.
    client.subscribe_events()
    client.call(method, params)
    print(f"{verb}…")
    for name, payload in client.events():
        if name == "fontpack_flash_progress":
            print(_fmt_progress(_flash_kind_label(payload), payload))
        elif name == "fontpack_flash_done":
            ok = (payload or {}).get("ok")
            m = (payload or {}).get("msg")
            if ok:
                print(f"{verb}: complete — {m}")
                return 0
            print(f"{verb}: failed — {m}", file=sys.stderr)
            return 1
    print(f"error: connection closed before {verb} completed", file=sys.stderr)
    return 1


def _write_empty_pack() -> str:
    """Write a 32-byte 'empty' PlyF pack (font_count 0) to a temp file; returns its path.
    Flashing it to a slot wipes that bundle (resident-only rendering there). The pack
    bytes come from hid_fontpack.build_empty_pack() so the format stays in one place."""
    import tempfile, os
    from polyhost.device.hid_fontpack import build_empty_pack
    fd, path = tempfile.mkstemp(suffix=".plyf", prefix="polykybd_wipe_")
    with os.fdopen(fd, "wb") as f:
        f.write(build_empty_pack())
    return path


def _cmd_doom(client, args):
    """`doom install <whx>` — flash the easter egg's WHX game data to BOTH
    halves over HID (rides the font-pack transport; survives firmware updates)."""
    import os
    if getattr(args, "doom_action", None) == "install":
        path = os.path.abspath(args.file)
        return _stream_fontpack_op(client, protocol.M_DOOM_INSTALL, {"path": path},
                                   f"installing game data {path}")
    if getattr(args, "doom_action", None) == "install-pack":
        path = os.path.abspath(args.file)
        return _stream_fontpack_op(client, protocol.M_DOOM_INSTALL_PACK, {"path": path},
                                   f"installing engine pack {path}")
    return 2


def _cmd_emoji_dict(client, args):
    """The emoji search dictionary in font-pack slot 9: show, list, choose a
    shipped one or a hand-built file."""
    import os
    info = client.call(protocol.M_EMOJIDICT_STATUS)
    if not info.get("shipped"):
        print("emoji search: no dictionaries shipped with this host.")
        return 1
    dicts = {d["id"]: d for d in info["dictionaries"]}
    action = getattr(args, "emoji_dict_action", None) or "status"
    then = ("the keyboard gets it unless it already holds it." if info.get("supported") else
            "this keyboard's firmware has no dictionary slot, so nothing is flashed now.")
    if action == "list":
        for d in info["dictionaries"]:
            mark = "*" if d["id"] == info["selected"] else " "
            print(f"{mark} {d['id']:16} {d['label']}")
        return 0
    if action == "set":
        if args.dict_id not in dicts:
            print(f"error: unknown dictionary {args.dict_id!r}; `polyctl emoji-dict list` shows them",
                  file=sys.stderr)
            return 2
        # Also stops using a dictionary file; the core flashes it (RpcError on failure).
        client.call(protocol.M_EMOJIDICT_CHOOSE, {"id": args.dict_id, "source": "polyctl"})
        print(f"emoji search dictionary: {args.dict_id} ({dicts[args.dict_id]['label']}); {then}")
        return 0
    if action == "file":
        path = "" if args.clear else os.path.abspath(args.path or "")
        if not args.clear and not args.path:
            print("error: name a .plyd file, or pass --clear", file=sys.stderr)
            return 2
        client.call(protocol.M_EMOJIDICT_CHOOSE, {"path": path, "source": "polyctl"})
        print(f"emoji search dictionary file: {path}; "
              + ("writing it to the keyboard." if info.get("supported") else then) if path
              else f"emoji search dictionary file: none, using {info['selected']}; {then}")
        return 0
    dev = info.get("device")
    held = (dev["id"] + (" (a user build)" if dev.get("user") else f" (revision {dev['revision']})")
            if dev and dev.get("id")
            else ("an unknown dictionary" if dev else "none"))
    if info.get("file"):
        print(f"file:        {info['file']}"
              + (f" (NOT USED: {info['file_error']})" if info.get("file_error") else ""))
    else:
        print(f"selected:    {info['selected']} ({dicts.get(info['selected'], {}).get('label', '?')})")
    print(f"on keyboard: {held}" if info.get("supported")
          else "on keyboard: this firmware has no dictionary slot (font-pack layout v4 needed)")
    print(f"shipped:     {len(dicts)} dictionaries (polyctl emoji-dict list)")
    return 0


def _cmd_fontpack(client, args):
    action = getattr(args, "fontpack_action", None)

    if action == "sync":
        force = bool(getattr(args, "force", False))
        return _stream_fontpack_op(client, protocol.M_FONTPACK_SYNC, {"force": force},
                                   "re-flashing every font-pack bundle" if force
                                   else "syncing font-pack bundles")

    if action == "flash":
        if args.file:
            return _stream_fontpack_op(
                client, protocol.M_FONTPACK_FLASH,
                {"path": args.file, "bundle_id": args.bundle_id},
                f"flashing {args.file} to slot {args.bundle_id}")
        if not args.bundle:
            print("error: give a bundle id/index, or --file <path>", file=sys.stderr)
            return 2
        return _stream_fontpack_op(client, protocol.M_FONTPACK_FLASH,
                                   {"bundle": args.bundle}, f"flashing bundle {args.bundle}")

    if action == "wipe":
        import os
        info = client.call(protocol.M_FONTPACK_BUNDLES)
        bundles = info.get("bundles", []) if info.get("shipped") else []
        if args.bundle is not None:
            match = [b for b in bundles if b["id"] == args.bundle or str(b["index"]) == args.bundle]
            if not match:
                # No manifest to resolve against — fall back to the raw slot index.
                try:
                    targets = [{"id": args.bundle, "index": int(args.bundle)}]
                except ValueError:
                    print(f"error: unknown bundle {args.bundle!r}", file=sys.stderr)
                    return 2
            else:
                targets = match
        else:
            targets = bundles or [{"id": "0", "index": 0}]
        path = _write_empty_pack()
        try:
            for b in targets:
                rc = _stream_fontpack_op(
                    client, protocol.M_FONTPACK_FLASH,
                    {"path": path, "bundle_id": b["index"]},
                    f"wiping bundle {b['id']} (slot {b['index']})")
                if rc != 0:
                    return rc
            return 0
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    # default: status — per-bundle device vs shipped versions.
    info = client.call(protocol.M_FONTPACK_BUNDLES)
    if not info.get("shipped"):
        print("font pack: no bundles shipped with this host.")
        agg = client.call(protocol.M_FONTPACK_STATUS)
        if agg.get("present"):
            print(f"  keyboard has a pack loaded — {agg.get('font_count')} fonts, abi v{agg.get('abi')}")
        return 0
    print(f"{'bundle':10} {'slot':>4} {'device':>7} {'shipped':>8}  state")
    for b in info["bundles"]:
        if b["stale"]:
            state = "STALE -> flash"
        elif b.get("retry"):
            state = "RETRY (last flash failed)"
        else:
            state = "up to date"
        print(f"{b['id']:10} {b['index']:>4} {b['device_version']:>7} "
              f"{b['shipped_version']:>8}  {state}")
    stale = [b["id"] for b in info["bundles"] if b["stale"]]
    retry = [b["id"] for b in info["bundles"] if b.get("retry") and not b["stale"]]
    todo = stale + retry
    if todo:
        print(f"\n{len(todo)} to flash: {', '.join(todo)} — run `fontpack sync`")
        if info.get("auto_flash") is False:
            print("Auto Flash is off (fontpack_auto_flash), so a connect does not flash "
                  "them. Turn it on: `settings set fontpack_auto_flash true`")
    else:
        print("\n0 stale — all up to date")
    if retry:
        for b in info["bundles"]:
            if b.get("retry") and b.get("last_error"):
                print(f"  {b['id']}: last error — {b['last_error']}")
    print("(a bundle can read as up to date and still render wrong — "
          "`fontpack sync --force` re-flashes every bundle regardless of version)")
    return 0


def _cmd_update(client, args):
    if args.update_action == "check":
        res = client.call(protocol.M_UPDATE_CHECK) or {}
        if res.get("available"):
            print(f"update available: {res.get('version')}  {res.get('url', '')}".rstrip())
            if res.get("name"):
                print(f"  {res['name']}")
            notes = (res.get("notes") or "").strip()
            if notes:
                print("\nRelease notes:")
                for line in notes.splitlines():
                    print(f"  {line}")
        else:
            print(f"up to date (host {res.get('version')})")
        return 0
    # install
    client.subscribe_events()
    # No update / check failure surfaces here as an RpcError (non-zero exit).
    res = client.call(protocol.M_UPDATE_INSTALL) or {}
    print(f"installing host update {res.get('version', '')}…".rstrip())
    for name, payload in client.events():
        if name == "update_progress":
            print(_fmt_progress("update", payload))
        elif name == "update_finished_ok":
            print(f"update applied ({(payload or {}).get('version', '')}); "
                  "host is restarting.".rstrip())
            return 0
        elif name == "update_relay_needed":
            print("update staged; host will finish on restart (locked files relayed).")
            return 0
        elif name == "update_failed":
            print(f"update failed: {(payload or {}).get('msg')}", file=sys.stderr)
            return 1
    # EOF without an explicit terminal event: the host most likely restarted.
    print("connection closed (host may be restarting after the update).")
    return 0


def _cmd_pause(client, args):
    client.call(protocol.M_PAUSE_SET, {"paused": True})
    print("paused")
    return 0


def _cmd_resume(client, args):
    client.call(protocol.M_PAUSE_SET, {"paused": False})
    print("resumed")
    return 0


def _cmd_mru(client, args):
    client.call(protocol.M_MRU_SAVE)
    print("MRU saved")
    return 0


def _cmd_settings(client, args):
    if args.settings_action == "get":
        print(client.call(protocol.M_SETTINGS_GET, {"key": args.key}))
    else:  # set
        try:
            value = json.loads(args.value)
        except (ValueError, TypeError):
            value = args.value
        client.call(protocol.M_SETTINGS_SET, {"key": args.key, "value": value,
                                              "source": "polyctl"})
        print(f"{args.key} = {value!r}")
    return 0


def _cmd_telemetry(client, args):
    action = args.telemetry_action or "status"
    if action == "status":
        st = client.call(protocol.M_TELEMETRY_STATUS) or {}
        last = st.get("last_sent") or 0
        print(f"enabled:     {st.get('enabled')}")
        print(f"endpoint:    {st.get('endpoint') or '(none — nothing is sent)'}")
        print(f"install id:  {st.get('install_id')}")
        print(f"mode:        {st.get('mode')}  schema: {st.get('schema')}")
        print(f"last ping:   {_fmt_time(last)}  ({st.get('last_result') or 'never'})")
        if st.get("enabled") and st.get("endpoint"):
            print(f"next due in: {int(st.get('next_due_in_s') or 0)}s")
        pending = st.get("pending_counters") or {}
        if any(pending.values()):
            print("pending:     " + ", ".join(
                f"{k}={v}" for k, v in sorted(pending.items()) if v))
    elif action == "preview":
        # The point of this command is that a user can read the exact bytes
        # before deciding to leave telemetry on, so print it verbatim.
        print(json.dumps(client.call(protocol.M_TELEMETRY_PREVIEW), indent=2))
    elif action in ("enable", "disable"):
        client.call(protocol.M_TELEMETRY_SET, {"enabled": action == "enable"})
        print(f"telemetry {action}d")
    elif action == "send":
        _print_result(client.call(protocol.M_TELEMETRY_SEND))
    return 0


def _cmd_hwid(client, args):
    """Print the flash unique IDs of both halves (cmd 50, firmware v37+) and the
    hashes the telemetry ping sends for them."""
    from polyhost.services.telemetry import hash_hw_ids
    ids = client.call(protocol.M_HW_IDS_GET, {}) or {}
    own, other = ids.get("own"), ids.get("other")
    print(f"this half:   {own or '(none)'}")
    print(f"other half:  {other or '(none)'}")
    print("telemetry:   " + (", ".join(hash_hw_ids([v for v in (own, other) if v])) or "(none)"))
    return 0


def _cmd_rgb(client, args):
    """Read or change the RGB matrix (firmware v39+). A change lasts until the keyboard
    restarts; --save (firmware v57+) stores it."""
    action = args.rgb_action
    save = {"save": True} if args.save or action == "save" else {}
    if save and action in ("status", "indicate"):
        print(f"rgb {action}: --save goes with on, off or set", file=sys.stderr)
        return 2
    if action == "indicate":
        client.call(protocol.M_INDICATE, {})
        print("indicated")
        return 0
    if action in ("on", "off"):
        client.call(protocol.M_RGB_MATRIX_SET, {"enabled": action == "on", **save})
    elif action == "save":
        client.call(protocol.M_RGB_MATRIX_SET, save)
    elif action == "set":
        values = {k: getattr(args, k) for k in ("effect", "brightness", "speed", "hue", "sat")
                  if getattr(args, k) is not None}
        if not values:
            print("rgb set: give at least one of --effect --brightness --speed --hue/--sat",
                  file=sys.stderr)
            return 2
        if ("hue" in values) != ("sat" in values):
            # The firmware takes hue and saturation together: keep the other as it is.
            now = client.call(protocol.M_RGB_MATRIX_GET, {}) or {}
            values.setdefault("hue", now.get("hue", 0))
            values.setdefault("sat", now.get("sat", 0))
        client.call(protocol.M_RGB_MATRIX_SET, {**values, **save})
    state = client.call(protocol.M_RGB_MATRIX_GET, {}) or {}
    print(f"rgb:         {'on' if state.get('enabled') else 'off'}")
    for key in ("effect", "brightness", "speed", "hue", "sat"):
        print(f"{key + ':':<13}{state.get(key)}")
    return 0


def _cmd_uptime(client, args):
    """Print the keyboard's time since boot (firmware v39+)."""
    ms = int(client.call(protocol.M_UPTIME_GET, {}))
    s, rest = divmod(ms // 1000, 60)
    h, m = divmod(s, 60)
    print(f"uptime: {h}:{m:02d}:{rest:02d} ({ms} ms)")
    return 0


def _cmd_matrix(client, args):
    """Print which keys are down, one row per line (firmware v39+, only while the
    keyboard's debug mode is on: DB_TOGG or a POLYKYBD_DEBUG build)."""
    rows = client.call(protocol.M_SWITCH_MATRIX_GET, {}) or []
    for i, row in enumerate(rows):
        # Column 0 is the lowest bit; print it first so a column reads left to right.
        print(f"row {i:2d}: " + "".join("x" if row >> c & 1 else "." for c in range(8)))
    return 0


def _fmt_time(ts):
    if not ts:
        return "never"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts)))


def _cmd_watch(client, args):
    for name, payload in client.watch():
        print(f"{name}: {json.dumps(payload)}")
    return 0


def _cmd_window_report(client, args):
    _print_result(client.call(protocol.M_WINDOW_REPORT, {
        "handle": args.handle, "name": args.name, "title": args.title,
        "url": args.url}))


def _cmd_mcp(client, args):
    """The MCP server for AI assistants, on stdin/stdout (docs/mcp-server-plan.md).

    Local: it connects to the host for each tool call itself, so it starts and
    lists its tools while no host runs. Imported only here: polyctl stays stdlib-only."""
    if getattr(args, "setup", False):
        from polyhost.mcp.setup import setup_text
        print(setup_text())
        return 0
    if getattr(args, "action", None):
        return _cmd_mcp_install(args)
    from polyhost.mcp.server import main as mcp_main
    return mcp_main()


def _cmd_mcp_install(args) -> int:
    """`polyctl mcp install|uninstall <client>`: register this MCP server with an AI
    client (polyhost/mcp/install.py). Local: needs no running host. Shows the change
    and asks before writing. Never turns on mcp_enabled."""
    import difflib
    import shutil
    import subprocess
    from polyhost.mcp import install
    from polyhost.mcp.setup import command_line
    from polyhost.services.agents import hook_install
    if not args.client:
        print("polyctl: give the client: " + ", ".join(install.CLIENTS), file=sys.stderr)
        return 2
    installing = args.action == "install"
    try:
        plan = install.plan(args.client, install=installing)
    except install.InstallError as exc:
        print(f"polyctl: {exc}", file=sys.stderr)
        return 1
    name = install.CLIENTS[plan.client]
    if plan.command is not None:
        line = command_line(plan.command)
        if args.dry_run or not shutil.which(plan.command[0]):
            if not args.dry_run:
                print(f"{plan.command[0]} is not on PATH. Run this where {name} is "
                      "installed:")
            print(line)
            return 0 if args.dry_run else 1
        print(line)
        if not args.yes and input(f"Run this {name} command? [y/N] ").strip().lower() \
                not in ("y", "yes"):
            print("Nothing changed.")
            return 1
        # The client's own CLI, by the fixed argv above; no shell.
        # nosemgrep
        done = subprocess.run(plan.command, check=False)
        if done.returncode:
            return done.returncode
    else:
        if not plan.files:
            print("Nothing to change: " + ("the server is already registered."
                                           if installing else "the server is not registered."))
            return 0
        for change in plan.files:
            diff = difflib.unified_diff(change.before.splitlines(), change.after.splitlines(),
                                        change.path + " (now)", change.path + " (new)",
                                        lineterm="")
            print("\n".join(diff))
        if args.dry_run:
            return 0
        if not args.yes and input("Write these changes? A copy of each file is kept as "
                                  "<file>.polykybd.bak. [y/N] ").strip().lower() \
                not in ("y", "yes"):
            print("Nothing written.")
            return 1
        # A file can change while the question waits (the client saved a server):
        # write only what was shown, against the file as it is now.
        try:
            again = install.plan(args.client, install=installing)
        except install.InstallError as exc:
            print(f"polyctl: {exc}", file=sys.stderr)
            return 1
        if [(c.path, c.before, c.after) for c in again.files] != \
                [(c.path, c.before, c.after) for c in plan.files]:
            print("polyctl: a file changed while the question was open; nothing written. "
                  "Run the command again to see the new change.", file=sys.stderr)
            return 1
        for path in hook_install.apply(plan.files):
            print(f"wrote {path}")
    print(install.AFTER[plan.client])
    if installing:
        print("PolyKybdHost answers AI assistants only while the setting is on; turn it "
              "on yourself: Settings > Connections > AI assistants, or "
              + command_line(hook_install.polyctl_argv()
                             + ["settings", "set", "mcp_enabled", "true"]))
    return 0


def _cmd_assistant(client, args):
    """The undo log of changes AI assistants made (docs/mcp-server-plan.md)."""
    if args.assistant_action == "changes":
        info = client.call(protocol.M_ASSISTANT_CHANGES) or {}
        changes = info.get("changes") or []
        if args.json:
            print(json.dumps(info, indent=2))
            return 0
        if not changes:
            print("no logged changes")
            return 0
        groups = {}
        for c in changes:
            groups.setdefault(c.get("group"), []).append(c)
        for group in sorted(groups, reverse=True):
            entries = groups[group]
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entries[0].get("time") or 0))
            kinds = ", ".join(sorted({str(e.get("kind")) for e in entries}))
            print(f"group {group}  {when}  {len(entries)} change(s): {kinds}")
        return 0
    if args.all == (args.group is not None):
        print("error: give a GROUP number or --all", file=sys.stderr)
        return 2
    result = client.call(protocol.M_ASSISTANT_FORGET,
                         {"group": None if args.all else args.group}) or {}
    print(f"forgot {int(result.get('forgotten', 0))} logged change(s); "
          "the keyboard is unchanged")
    return 0


def _cmd_shutdown(client, args):
    _print_result(client.call(protocol.M_HOST_SHUTDOWN))
    return 0


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="polyctl",
        description="Control a running PolyKybdHost over its local socket.")
    # Local: argparse prints and exits during parsing, so no host has to run.
    # This is the CLI's own install; the running host's version is the
    # host_version line of `polyctl status`, which can differ.
    parser.add_argument("--version", action="version",
                        version=f"polyctl {__version__} (protocol {__protocol__})")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="print device/host status").set_defaults(func=_cmd_status)
    p_mcp = sub.add_parser(
        "mcp", help="run the MCP server for AI assistants on stdin/stdout; "
                    "--setup prints the command to register it with a client")
    p_mcp.add_argument("--setup", action="store_true",
                       help="print the commands that register this server with an AI "
                            "client, with polyctl's absolute path, and exit")
    p_mcp.add_argument("action", nargs="?", choices=("install", "uninstall"),
                       help="register this server with an AI client, or remove it; "
                            "without it, run the server")
    p_mcp.add_argument("client", nargs="?",
                       help="claude-code, claude-desktop, codex, copilot (also VS Code), "
                            "gemini, qwen, opencode or cursor")
    p_mcp.add_argument("--dry-run", action="store_true",
                       help="install/uninstall: show the change and write nothing")
    p_mcp.add_argument("-y", "--yes", action="store_true",
                       help="install/uninstall: write without asking")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_asst = sub.add_parser(
        "assistant", help="list or forget the logged changes AI assistants made")
    asst_sub = p_asst.add_subparsers(dest="assistant_action", required=True)
    p_asst_changes = asst_sub.add_parser("changes", help="list the logged groups, newest first")
    p_asst_changes.add_argument("--json", action="store_true",
                                help="print the log as JSON (macro texts left out)")
    p_asst_forget = asst_sub.add_parser(
        "forget", help="remove one group, or --all, from the log; the keyboard is unchanged")
    p_asst_forget.add_argument("group", type=int, nargs="?", help="the group number")
    p_asst_forget.add_argument("--all", action="store_true", help="remove every entry")
    p_asst.set_defaults(func=_cmd_assistant)

    p_lang = sub.add_parser("lang", help="list or set the keyboard language")
    lang_sub = p_lang.add_subparsers(dest="lang_action", required=True)
    lang_sub.add_parser("list", help="list available language codes")
    p_lang_set = lang_sub.add_parser("set", help="set the active language")
    p_lang_set.add_argument("code", help="language code, e.g. deDE")
    p_lang_slots = lang_sub.add_parser("slots", help="show the user languages (firmware v48+: 3, v51+: 16)")
    p_lang_slots.add_argument("--json", action="store_true",
                              help="print the slots with their legends as JSON")
    p_lang_def = lang_sub.add_parser(
        "define", help="store a language in a user language from a JSON file of key legends")
    p_lang_def.add_argument("slot", type=int, choices=range(16), metavar="slot",
                            help="user language 0 to 15 (0 to 2 on firmware before protocol 51)")
    p_lang_def.add_argument("tag", help="language tag: language, optional script, country, "
                                        "e.g. la-VA, haw-US, sr-Latn-RS")
    p_lang_def.add_argument("file", help='JSON: {"KC_Q": "q", "KC_2": {"normal": "2", "shift": "\\""}}')
    p_lang_def.add_argument("--override", action="store_true",
                            help="replace the built-in language with this tag")
    p_lang_flag = p_lang_def.add_mutually_exclusive_group()
    p_lang_flag.add_argument("--flag", metavar="CODE",
                            help="show the flag of this built-in language, e.g. deDE "
                                 "(firmware protocol 53); default: the flag of the tag's country")
    p_lang_flag.add_argument("--picture", metavar="FILE",
                             help="show this picture as the flag, in the wave of the "
                                  "keyboard's flags (firmware protocol 54); a 56x40 black and "
                                  "white image is taken pixel by pixel")
    p_lang_def.add_argument("--direction", choices=("ltr", "rtl"),
                            help="how the language is written; the brackets of rtl are drawn "
                                 "mirrored (firmware protocol 56); default: the letters decide")
    p_lang_clear = lang_sub.add_parser("clear", help="empty a user language")
    p_lang_clear.add_argument("slot", type=int, choices=range(16), metavar="slot",
                              help="user language 0 to 15 (0 to 2 on firmware before protocol 51)")
    p_lang.set_defaults(func=_cmd_lang)

    p_bri = sub.add_parser("brightness", help="set keycap brightness")
    p_bri.add_argument("value", type=int, nargs="?", help="brightness value (0..50)")
    p_bri.add_argument("--auto", action="store_true",
                       help="re-apply automatic (daylight) brightness instead of a "
                            "fixed value — the way back from a manual level")
    p_bri.set_defaults(func=_cmd_brightness)

    p_idle = sub.add_parser("idle", help="enable or disable idle")
    p_idle.add_argument("state", choices=["on", "off"])
    p_idle.set_defaults(func=_cmd_idle)

    p_idle_style = sub.add_parser(
        "idle-style", help="get or set the idle anti-burn-in style (firmware v4+)")
    p_idle_style.add_argument(
        "style", nargs="?", choices=list(_IDLE_STYLE_VALUES.keys()), default=None,
        help="omit to print the current style; 'pulse' = legacy, 'jitter' = move the "
             "legend, 'iddqd' = attract-demo screensaver (doom-enabled firmware)")
    p_idle_style.set_defaults(func=_cmd_idle_style)

    p_idle_timeout = sub.add_parser(
        "idle-timeout",
        help="get or set how long before the keyboard goes idle (firmware v18+)")
    p_idle_timeout.add_argument(
        "preset", nargs="?", choices=list(_IDLE_TIMEOUT_VALUES.keys()), default=None,
        help="omit to print the current timeout; otherwise one of the fixed presets. "
             "This is the delay before the idle STYLE engages, not the display "
             "turn-off (see 'turn-off').")
    p_idle_timeout.set_defaults(func=_cmd_idle_timeout)

    p_turn_off = sub.add_parser(
        "turn-off",
        help="get or set when the keyboard turns its displays off, or turn them off "
             "now (firmware v44+)")
    p_turn_off.add_argument(
        "preset", nargs="?", choices=list(_TURN_OFF_VALUES.keys()) + ["now"], default=None,
        help="omit to print the current turn-off time; one of the fixed presets "
             "(counted from the last key press); or 'now'")
    p_turn_off.set_defaults(func=_cmd_turn_off)

    p_regional = sub.add_parser(
        "regional-flags",
        help="read or set which regional flags the language keys show (firmware v50+)")
    p_regional.add_argument(
        "action", nargs="?", choices=["get", "set", "apply"], default="get",
        help="get: print the mask; set MASK: set it by hand until the next connect; "
             "apply: send the mask the settings and the location allow")
    p_regional.add_argument("mask", nargs="?", default=None,
                            help="for set: the 64-bit mask, for example 0x1fffffff")
    p_regional.set_defaults(func=_cmd_regional_flags)

    p_fwd = sub.add_parser(
        "forwarder", help="pair a forwarder with the keyboard computer (local, no host needed)")
    fwd_sub = p_fwd.add_subparsers(dest="forwarder_cmd", required=True)
    fwd_sub.add_parser("pairing-code", help="on the keyboard computer: print the code")
    p_fwd_pair = fwd_sub.add_parser("pair", help="on the forwarder's computer: save the code")
    p_fwd_pair.add_argument("code")
    fwd_sub.add_parser("unpair", help="on the forwarder's computer: remove the pairing")
    p_fwd.set_defaults(func=_cmd_forwarder)

    p_attention = sub.add_parser(
        "attention", help="run the first-run tutorial's focus ripple on a key, by its "
                          "matrix position (firmware v32+, split72)")
    p_attention.add_argument("row", type=int, nargs="?", default=None)
    p_attention.add_argument("col", type=int, nargs="?", default=None)
    p_attention.add_argument("--count", type=int, default=3,
                             help="ripples to run, 0 = until --cancel (default 3)")
    p_attention.add_argument("--period-ms", type=int, default=4000,
                             help="time from one ripple to the next, 2300..10000 ms in "
                                  "100 ms steps (default 4000)")
    p_attention.add_argument("--cancel", action="store_true",
                             help="end the running request; a ripple already running finishes")
    p_attention.add_argument("--midi", action="store_true",
                             help="run the MIDI guide now: Fn, then the key that opens the "
                                  "MIDI layer (firmware v34+)")
    p_attention.add_argument("--reset", action="store_true",
                             help="with --midi: forget which programs had the guide, so "
                                  "each MIDI program shows it again")
    p_attention.set_defaults(func=_cmd_attention)

    p_fx = sub.add_parser(
        "fx", help="a particle effect over every keycap for a limited time, such as snow "
                   "(firmware v42+, split72)")
    p_fx.add_argument("effect", choices=[*_screen_fx.preset_names(), "custom", "off", "list"],
                      help="a preset, custom (with --spec), off to stop it, or list")
    p_fx.add_argument("--spec", metavar="FILE",
                      help="a JSON effect spec for custom (polyhost/services/screen_fx.py)")
    p_fx.add_argument("--for", dest="seconds", type=int, default=60, metavar="SECONDS",
                      help="how long it runs, 1..300 s (default 60)")
    p_fx.set_defaults(func=_cmd_fx)

    p_tutorial = sub.add_parser(
        "tutorial", help="list, start, step through or stop a tutorial (firmware v35+)")
    tut_sub = p_tutorial.add_subparsers(dest="tutorial_cmd")
    p_tut_list = tut_sub.add_parser("list", help="the tutorials, and script errors")
    p_tut_list.add_argument("--json", action="store_true")
    tut_sub.add_parser("status", help="the running tutorial's step")
    p_tut_start = tut_sub.add_parser("start", help="start a tutorial by its id")
    p_tut_start.add_argument("id")
    tut_sub.add_parser("next", help="the next step (ends the tutorial after the last)")
    tut_sub.add_parser("back", help="the step before")
    tut_sub.add_parser("stop", help="end the tutorial")
    p_tutorial.set_defaults(func=_cmd_tutorial)

    p_tap_terms = sub.add_parser(
        "tap-terms",
        help="get or set the tap-hold timing: tapping term and Flow Tap term (firmware v29+), "
             "Auto Shift (firmware v30+)")
    p_tap_terms.add_argument(
        "--tapping", type=int, default=None, metavar="MS",
        help=f"tapping term, {TapTerms.TAPPING_MIN_MS}..{TapTerms.TAPPING_MAX_MS} ms "
             f"in {TapTerms.STEP_MS} ms steps (default {TapTerms.DEFAULT_TAPPING_MS})")
    p_tap_terms.add_argument(
        "--flow-tap", type=int, default=None, metavar="MS",
        help=f"Flow Tap term, {TapTerms.FLOW_TAP_MIN_MS}..{TapTerms.FLOW_TAP_MAX_MS} ms "
             f"in {TapTerms.STEP_MS} ms steps, 0 = off (default {TapTerms.DEFAULT_FLOW_TAP_MS})")
    p_tap_terms.add_argument(
        "--auto-shift", choices=("on", "off"), default=None,
        help="turn Auto Shift on or off (firmware v30+, off by default)")
    p_tap_terms.add_argument(
        "--auto-shift-ms", type=int, default=None, metavar="MS",
        help=f"Auto Shift timeout, {TapTerms.AUTO_SHIFT_MIN_MS}..{TapTerms.AUTO_SHIFT_MAX_MS} ms "
             f"in {TapTerms.STEP_MS} ms steps (default {TapTerms.DEFAULT_AUTO_SHIFT_MS})")
    p_tap_terms.set_defaults(func=_cmd_tap_terms)

    p_combo = sub.add_parser(
        "combo", help="list or set the keyboard's runtime combos (firmware protocol 33+)")
    combo_sub = p_combo.add_subparsers(dest="combo_action", required=True)
    combo_sub.add_parser("list", help="show the 16 combo slots")
    p_combo_set = combo_sub.add_parser(
        "set", help="set a combo: 2 to 4 keys pressed together send RESULT")
    p_combo_set.add_argument("slot", type=int, help="slot 1..16")
    p_combo_set.add_argument("keys", nargs="+", metavar="KEY",
                             help="trigger keycodes: KC_J, J, 0x0D; a mod-tap key as its number (0x2204)")
    p_combo_set.add_argument("--result", required=True, metavar="KEY",
                             help="what the combo sends: a keycode, MO(n), TG(n), ...")
    p_combo_clear = combo_sub.add_parser("clear", help="empty a combo slot")
    p_combo_clear.add_argument("slot", type=int, help="slot 1..16")
    p_combo.set_defaults(func=_cmd_combo)

    p_td = sub.add_parser(
        "tapdance", help="list or set the keyboard's tap dances TD(0)..TD(15) "
                         "(firmware protocol 33+)")
    td_sub = p_td.add_subparsers(dest="tapdance_action", required=True)
    td_sub.add_parser("list", help="show the 16 tap-dance slots")
    p_td_set = td_sub.add_parser(
        "set", help="set a tap dance; assign its key TD(slot-1) in the layout editor")
    p_td_set.add_argument("slot", type=int, help="slot 1..16 (keycode TD(slot-1))")
    p_td_set.add_argument("--tap", required=True, metavar="KEY", help="on one tap")
    p_td_set.add_argument("--hold", metavar="KEY", help="while held (default: the tap key)")
    p_td_set.add_argument("--double", metavar="KEY", help="on two taps (default: tap twice)")
    p_td_set.add_argument("--tap-hold", metavar="KEY", help="on a tap then hold")
    p_td_set.add_argument("--term", type=int, default=0, metavar="MS",
                          help="own time limit, 100..500 ms in 10 ms steps (default 0: "
                               "the keyboard's tapping term)")
    p_td_clear = td_sub.add_parser("clear", help="empty a tap-dance slot")
    p_td_clear.add_argument("slot", type=int, help="slot 1..16")
    p_td.set_defaults(func=_cmd_tapdance)

    p_agents = sub.add_parser(
        "agents", help="AI agent sessions shown on the number row (firmware v31+)")
    agents_sub = p_agents.add_subparsers(dest="agents_cmd", required=True)
    p_al = agents_sub.add_parser("list", help="the agents the host knows, by page and key")
    p_al.add_argument("--json", action="store_true")
    p_ar = agents_sub.add_parser("report", help="report an agent's state by hand")
    p_ar.add_argument("vendor", help="claude-code, codex, gemini, antigravity, copilot, ...")
    p_ar.add_argument("session", help="a session id; the same id updates the same key")
    p_ar.add_argument("state", help="working, waiting, done, idle, stale or ended")
    p_ar.add_argument("--headline", default=None)
    p_ar.add_argument("--cwd", default=None)
    p_ar.add_argument("--pid", type=int, default=None)
    p_alb = agents_sub.add_parser("label", help="set the text an agent's key shows")
    p_alb.add_argument("vendor")
    p_alb.add_argument("session")
    p_alb.add_argument("text")
    p_af = agents_sub.add_parser(
        "forget", help="remove an agent and free its key (a cloud session: also on the relay)")
    p_af.add_argument("vendor", nargs="?")
    p_af.add_argument("session", nargs="?")
    p_af.add_argument("--inactive", action="store_true",
                      help="remove every idle, done or stale agent instead of one")
    p_ah = agents_sub.add_parser(
        "hook", help="run from an agent's hook: reads the hook JSON from stdin "
                     "(or as the last argument) and reports it; always exits 0")
    p_ah.add_argument("vendor")
    p_ah.add_argument("payload", nargs="?", default=None)
    p_ah.add_argument("--host", default=None,
                      help="report to this keyboard computer instead of the one the "
                           "running forwarder reports to (not needed with a forwarder "
                           "running)")
    p_ah.add_argument("--authkey-file", default=None,
                      help="that computer's polykybd-winreport.authkey (as for the "
                           "forwarder's --report-authkey-file)")
    p_ah.add_argument("--event", default=None,
                      help="the event name, for agents whose hook JSON does not name it "
                           "(Copilot CLI: --event agentStop)")
    p_ac = agents_sub.add_parser(
        "cloud", help="Claude Code cloud sessions (claude.ai/code) on the keys, through "
                      "the PolyKybd relay")
    p_ac.add_argument("cloud_cmd", nargs="?", default="status",
                      choices=("status", "connect", "join-code", "join", "leave", "disconnect"),
                      help="status (default): what to enter in the cloud environment; "
                           "connect: create the relay channel; join-code: print the code "
                           "that lets another computer show the same sessions; join [CODE]: "
                           "use another computer's channel (the code from stdin or a prompt "
                           "when not given); leave: disconnect this computer only; "
                           "disconnect: delete the channel on the relay, for every computer")
    p_ac.add_argument("code", nargs="?", default=None, help="join: the join code")
    p_ac.add_argument("--replace", action="store_true",
                      help="join: replace this computer's own channel")
    p_ac.add_argument("--json", action="store_true")
    p_agents.set_defaults(func=_cmd_agents)
    p_ahs = agents_sub.add_parser(
        "hooks", help="write or remove the PolyKybd hooks in an agent's own config "
                      "(claude-code, codex, copilot, gemini, qwen, opencode); shows the diff "
                      "first. check: is each hook installed, does its host answer, and the "
                      "last lines of the hook log")
    p_ahs.add_argument("hooks_cmd", choices=("install", "uninstall", "check"))
    p_ahs.add_argument("vendor", nargs="?", default=None,
                       choices=("claude-code", "codex", "copilot", "gemini", "qwen",
                                "opencode"))
    p_ahs.add_argument("--dry-run", action="store_true", help="only show the diff")
    p_ahs.add_argument("--yes", action="store_true", help="write without asking")
    p_ahs.add_argument("--host", default=None,
                       help="fix the hooks to the keyboard computer HOST; without it, "
                            "they follow the forwarder running on this computer")
    p_ahs.add_argument("--authkey-file", default=None,
                       help="that computer's polykybd-winreport.authkey")
    p_ahs.set_defaults(func=_cmd_agents_hooks)

    p_glyph_script = sub.add_parser(
        "glyph-script", help="get or set the glyph-script override (firmware v9+)")
    p_glyph_script.add_argument(
        "script", nargs="?", choices=sorted(_GLYPH_SCRIPT_VALUES), default=None,
        help="omit to print the current script; 'standard' = normal legends, "
             "any other = fantasy/retro override (needs the fantasy font-pack bundle)")
    p_glyph_script.add_argument(
        "--placement", choices=sorted(_GLYPH_PLACEMENT_VALUES), default=None,
        help="where the script's letters and digits sit on the keycap: 'centre' "
             "(the default) or 'top-left', which leaves room for an overlay icon "
             "on the right (firmware v26+)")
    p_glyph_script.set_defaults(func=_cmd_glyph_script)

    p_glyph_size = sub.add_parser(
        "glyph-size", help="get or set the keycap legend size (firmware v13+)")
    p_glyph_size.add_argument(
        "size", nargs="?", choices=sorted(_GLYPH_SIZE_VALUES), default=None,
        help="omit to print the current size; 'small' is the original face, "
             "'medium'/'large' draw a key's main legend bigger (latin only, and "
             "they need the latinbig font-pack bundle)")
    p_glyph_size.set_defaults(func=_cmd_glyph_size)

    p_macro = sub.add_parser(
        "macro", help="list, read, write or clear the keyboard's macros (firmware v15+)")
    p_macro.add_argument(
        "macro_action", nargs="?", choices=["list", "get", "set", "clear"], default="list",
        help="omit to list every macro with its label, size and contents")
    p_macro.add_argument("id", nargs="?", type=int, default=0,
                         help="which macro (0-based); unused by 'list'")
    p_macro.add_argument("--text", default=None,
                         help="what the macro types. Printable ASCII, tab and newline "
                              "only -- the keyboard sends keycodes, not Unicode")
    p_macro.add_argument("--script", default=None,
                         help="the macro as VIA-compatible script: plain text types "
                              "itself, {KC_A} taps, {+KC_A} holds, {-KC_A} releases, "
                              "{250} waits, \\{ is a literal brace. This is how chords "
                              "and pauses are written from the command line")
    p_macro.add_argument("--label", default=None,
                         help="the keycap legend. Truncated by pixel width, not by "
                              "character count, so a wide word fits fewer letters")
    p_macro.add_argument("--style", default=None, choices=_STYLES,
                         help="how the keycap draws itself: 'index' shows M0..M15 above "
                              "the label, 'icon' shows the --icon glyph instead, 'text' "
                              "drops both and draws the label as large as it fits, "
                              "'icononly' draws the --icon glyph alone over the whole key")
    p_macro.add_argument("--icon", default=None,
                         help="codepoint for --style icon (U+1F4E7, 0x1F4E7, or the "
                              "character itself). Needs a font pack that has the glyph; "
                              "one the keyboard cannot draw falls back to the index")
    p_macro.set_defaults(func=_cmd_macro)

    p_unicode = sub.add_parser(
        "unicode-mode",
        help="re-detect the host unicode input method (WinCompose vs native) and "
             "push it to the keyboard — otherwise only sent on connect")
    p_unicode.add_argument("unicode_action", nargs="?", choices=["refresh"],
                           default="refresh", help="refresh (the default)")
    p_unicode.set_defaults(func=_cmd_unicode_mode)

    p_hand = sub.add_parser(
        "handedness",
        help="assign which half is left — the side given is the CONNECTED half, "
             "the other becomes the opposite (both reboot onto it, ~10 s)")
    p_hand.add_argument("side", choices=["left", "right"],
                        help="the side of the half the USB cable is plugged into")
    p_hand.add_argument("--split-vbus", choices=["on", "off"], default=None,
                        help="also mark (on) or unmark (off) the CONNECTED half as a "
                             "Rev.2 board, which passes VBUS over the split cable; "
                             "run once per half, plugged in alone (protocol 24)")
    p_hand.set_defaults(func=_cmd_handedness)

    p_newer = sub.add_parser(
        "newer-policy",
        help="how to handle a keyboard whose firmware is newer than this host "
             "(ignore = connect fully, safe = restricted to update+debug)")
    p_newer.add_argument("choice", choices=["ignore", "safe"])
    p_newer.set_defaults(func=_cmd_newer_policy)

    sub.add_parser(
        "replay-anim", help="replay the one-time startup (Eden) animation on the keycaps"
    ).set_defaults(func=_cmd_replay_anim)
    sub.add_parser(
        "reboot", help="reboot both keyboard halves; nothing is saved (firmware v22+)"
    ).set_defaults(func=_cmd_reboot)
    p_bootloop = sub.add_parser(
        "bootloop", help="reboot repeatedly and stop at the first boot that left a crash "
                         "record, or a boot that never came back (firmware v22+)")
    p_bootloop.add_argument("--rounds", type=int, default=50,
                            help="reboots to try, 1..9999 (default 50)")
    p_bootloop.add_argument("--cancel", action="store_true",
                            help="stop a running boot-loop test")
    p_bootloop.set_defaults(func=_cmd_bootloop)

    p_crash = sub.add_parser(
        "crash", help="show or clear the keyboard's last firmware crash record (firmware v16+)")
    crash_sub = p_crash.add_subparsers(dest="crash_action", required=True)
    p_crash_show = crash_sub.add_parser(
        "show", help="print the record the keyboard holds (empty when it never crashed)")
    p_crash_show.add_argument("--slave", action="store_true",
                              help="the link-side half's record, as pulled by the master")
    p_crash_show.add_argument("--json", action="store_true", help="raw fields as JSON")
    crash_sub.add_parser("clear", help="discard the record so the next boot reports nothing")
    p_crash.set_defaults(func=_cmd_crash)

    p_ov = sub.add_parser("overlay", help="overlay control")
    ov_sub = p_ov.add_subparsers(dest="overlay_action", required=True)
    p_ov_send = ov_sub.add_parser("send", help="send overlay image file(s)")
    p_ov_send.add_argument("files", nargs="+", help="overlay image file path(s)")
    ov_sub.add_parser("enable", help="enable overlays")
    ov_sub.add_parser("disable", help="disable overlays")
    ov_sub.add_parser("reset", help="reset overlays")
    p_ov.set_defaults(func=_cmd_overlay)

    p_km = sub.add_parser("keymap", help="keymap inspection / single-key write")
    km_sub = p_km.add_subparsers(dest="keymap_action", required=True)
    km_sub.add_parser("layer-count", help="number of keymap layers")
    km_sub.add_parser("layer-names", help="layer names reported by the keyboard (firmware v14+)")
    km_sub.add_parser("default-layer", help="current default layer")
    km_sub.add_parser("buffer", help="raw keymap buffer")
    p_km_set = km_sub.add_parser("set", help="write a single keycode")
    p_km_set.add_argument("layer", type=int)
    p_km_set.add_argument("row", type=int)
    p_km_set.add_argument("col", type=int)
    p_km_set.add_argument("keycode", type=lambda x: int(x, 0),
                          help="keycode (decimal or 0x-prefixed hex)")
    p_km.set_defaults(func=_cmd_keymap)

    p_cmd = sub.add_parser("commands", help="execute device commands from a file")
    p_cmd.add_argument("file", help="file with one command per line")
    p_cmd.set_defaults(func=_cmd_commands)

    p_fw = sub.add_parser("fw", help="firmware operations")
    fw_sub = p_fw.add_subparsers(dest="fw_action", required=True)
    fw_sub.add_parser("version", help="print firmware version")
    p_fw_flash = fw_sub.add_parser(
        "flash", help="upload a firmware .bin (streams progress)")
    p_fw_flash.add_argument("file", help="path to the firmware .bin")
    p_fw_flash.add_argument(
        "--apply", action="store_true",
        help="apply (reboot into) the firmware after a successful upload")
    p_fw.set_defaults(func=_cmd_fw)

    p_fp = sub.add_parser("fontpack", help="external-flash font pack (per-bundle) operations")
    fp_sub = p_fp.add_subparsers(dest="fontpack_action", required=True)
    fp_sub.add_parser("status", help="per-bundle versions: device vs shipped (and which are stale)")
    p_fp_sync = fp_sub.add_parser(
        "sync", help="flash the bundles the keyboard is missing/behind on (or failed before)")
    p_fp_sync.add_argument(
        "--force", action="store_true",
        help="re-flash EVERY shipped bundle, ignoring the version comparison")
    p_fp_flash = fp_sub.add_parser(
        "flash", help="flash one bundle (streams progress; no reboot)")
    p_fp_flash.add_argument(
        "bundle", nargs="?",
        help="shipped bundle to flash by id (e.g. emoji) or slot index; "
             "omit when using --file")
    p_fp_flash.add_argument("--file", help="flash an arbitrary .plyf instead of a shipped bundle")
    p_fp_flash.add_argument("--bundle-id", type=int, default=0,
                            help="target slot index for --file (default 0)")
    p_fp_wipe = fp_sub.add_parser(
        "wipe", help="clear a bundle slot (flash an empty pack); omit BUNDLE to wipe all")
    p_fp_wipe.add_argument("bundle", nargs="?",
                           help="bundle id/index to wipe; omit to wipe every slot")
    p_fp.set_defaults(func=_cmd_fontpack)

    p_ed = sub.add_parser("emoji-dict", help="emoji search dictionary (font-pack slot 9): status, list, set, file")
    ed_sub = p_ed.add_subparsers(dest="emoji_dict_action")
    ed_sub.add_parser("status", help="selected dictionary and the one on the keyboard (default)")
    ed_sub.add_parser("list", help="the shipped dictionaries")
    p_ed_set = ed_sub.add_parser("set", help="choose a dictionary and flash it")
    p_ed_set.add_argument("dict_id", help="dictionary id, e.g. de, ru, zh-HK@cangjie")
    p_ed_file = ed_sub.add_parser(
        "file", help="use a hand-built dictionary (emoji_dict.py build <id> --user) and flash it; "
                     "naming the same file again flashes it again")
    p_ed_file.add_argument("path", nargs="?", help="the .plyd file")
    p_ed_file.add_argument("--clear", action="store_true",
                           help="stop using the file and flash the selected shipped dictionary")
    p_ed.set_defaults(func=_cmd_emoji_dict)

    p_doom = sub.add_parser("doom", help="doom easter egg operations")
    doom_sub = p_doom.add_subparsers(dest="doom_action", required=True)
    p_doom_inst = doom_sub.add_parser(
        "install", help="install the WHX game data to both halves (streams progress; no reboot)")
    p_doom_inst.add_argument("file", help="path to the doom1.whx game-data image")
    p_doom_pack = doom_sub.add_parser(
        "install-pack",
        help="install the executable engine pack to both halves (DoomPack firmware "
             "flavour; the .plyx must match the firmware build — see keyboards/polykybd/docs/design/doom-pack.md)")
    p_doom_pack.add_argument("file", help="path to the doom_pack_vN.plyx engine pack")
    p_doom.set_defaults(func=_cmd_doom)

    p_upd = sub.add_parser("update", help="host self-update")
    upd_sub = p_upd.add_subparsers(dest="update_action", required=True)
    upd_sub.add_parser("check", help="check for a newer host release")
    upd_sub.add_parser(
        "install", help="download and apply the latest host release (restarts the host)")
    p_upd.set_defaults(func=_cmd_update)

    sub.add_parser("pause", help="pause the host (suspend the worker)").set_defaults(func=_cmd_pause)
    sub.add_parser("resume", help="resume the host").set_defaults(func=_cmd_resume)

    p_mru = sub.add_parser("mru", help="MRU cache operations")
    mru_sub = p_mru.add_subparsers(dest="mru_action", required=True)
    mru_sub.add_parser("save", help="persist the MRU cache now")
    p_mru.set_defaults(func=_cmd_mru)

    p_tel = sub.add_parser(
        "telemetry",
        help="anonymous usage census: see exactly what is sent, or turn it off")
    p_tel.add_argument(
        "telemetry_action", nargs="?",
        choices=["status", "preview", "enable", "disable", "send"],
        default="status",
        help="status (default) | preview the exact payload | enable | disable | "
             "send now (ignores the once-a-day throttle)")
    p_tel.set_defaults(func=_cmd_telemetry)

    p_hwid = sub.add_parser(
        "hwid", help="show the flash unique IDs of both halves and their telemetry hashes "
                     "(firmware v37+)")
    p_hwid.set_defaults(func=_cmd_hwid)

    p_rgb = sub.add_parser(
        "rgb", help="show or change the RGB matrix (firmware v39+)")
    p_rgb.add_argument("rgb_action", nargs="?",
                       choices=["status", "on", "off", "set", "save", "indicate"],
                       default="status",
                       help="status (default) | on | off | set (with the options below) | "
                            "save (store the current lights) | "
                            "indicate (blink to find the keyboard)")
    p_rgb.add_argument("--save", action="store_true",
                       help="with on, off or set: store the change on the keyboard, so it stays "
                            "after a restart (firmware v57+)")
    for opt in ("effect", "brightness", "speed", "hue", "sat"):
        p_rgb.add_argument(f"--{opt}", type=int, default=None, metavar="0..255")
    p_rgb.set_defaults(func=_cmd_rgb)

    p_up = sub.add_parser("uptime", help="show the keyboard's time since boot (firmware v39+)")
    p_up.set_defaults(func=_cmd_uptime)

    p_mx = sub.add_parser(
        "matrix", help="show which keys are down (firmware v39+, keyboard debug mode only)")
    p_mx.set_defaults(func=_cmd_matrix)

    p_set = sub.add_parser("settings", help="get or set a settings key")
    set_sub = p_set.add_subparsers(dest="settings_action", required=True)
    p_set_get = set_sub.add_parser("get", help="get a settings value")
    p_set_get.add_argument("key")
    p_set_set = set_sub.add_parser("set", help="set a settings value")
    p_set_set.add_argument("key")
    p_set_set.add_argument("value", help="JSON value (falls back to string)")
    p_set.set_defaults(func=_cmd_settings)

    p_win = sub.add_parser("window", help="report an active window to the core (remote/forwarder)")
    win_sub = p_win.add_subparsers(dest="window_cmd", required=True)
    p_win_report = win_sub.add_parser(
        "report", help="inject an active-window report (handle/name/title) over the control socket")
    p_win_report.add_argument("--handle", default="0", help="window handle (any string/int)")
    p_win_report.add_argument("--name", required=True, help="application name, e.g. Code.exe")
    p_win_report.add_argument("--title", default="", help="window title")
    p_win_report.add_argument("--url", default=None,
                              help="focused browser tab URL (enables url/urls-contains matching)")
    p_win_report.set_defaults(func=_cmd_window_report)

    # --- logs ------------------------------------------------------------
    # Works without a running host (see _is_offline_command): the logs are on
    # disk, and a dead daemon is precisely when they are wanted.
    p_logs = sub.add_parser(
        "logs", help="collect log files (works with the host stopped)")
    logs_sub = p_logs.add_subparsers(dest="logs_action", required=True)
    p_logs_bundle = logs_sub.add_parser(
        "bundle", help="write a support .zip (logs + diagnostics + settings)")
    p_logs_bundle.add_argument(
        "-o", "--output", help="destination .zip (default: ./polyhost-logs-<stamp>.zip)")
    p_logs_clear = logs_sub.add_parser(
        "clear", help="empty every log file, including the crash log")
    p_logs_clear.add_argument(
        "-y", "--yes", action="store_true", help="skip the confirmation prompt")
    p_logs_clear.set_defaults(since=None, redact=False, lines=500, output=None)
    p_logs_show = logs_sub.add_parser(
        "show", help="print recent log lines to stdout (pipe it anywhere)")
    p_logs_show.add_argument("--lines", type=_positive_int, default=500,
                             help="max lines per log file (default 500)")
    p_logs_paths = logs_sub.add_parser(
        "paths", help="list the log files that were found")
    p_logs_paths.set_defaults(since=None, redact=False, lines=500)
    for p in (p_logs_bundle, p_logs_show):
        p.add_argument("--since", default=LOGS_DEFAULT_SINCE,
                       help="timeframe, e.g. 30m, 2h, 7d, or 'all' "
                            f"(default {LOGS_DEFAULT_SINCE})")
        p.add_argument("--redact", action="store_true",
                       help="mask window titles (they can name open documents)")
    for p in (p_logs_bundle, p_logs_show, p_logs_paths, p_logs_clear):
        p.add_argument("--log-dir", help="where the logs are (default: auto-detect)")
    p_logs.set_defaults(func=_cmd_logs)

    # --- shell-integration -----------------------------------------------
    # Local only (see _is_local_command): it edits the user's shell startup
    # files and needs neither the host nor the keyboard.
    p_si = sub.add_parser(
        "shell-integration",
        help="make bash, zsh and PowerShell show the running command in the "
             "terminal title (works with the host stopped)",
        description="The host recognises a program running in a terminal (nano, "
                    "for example) by the terminal's window title. This adds one "
                    "line, between marker comments, to ~/.bashrc, ~/.zshrc or "
                    "the PowerShell $PROFILE that loads a script shipped with "
                    "this installation; a copy of the file is saved next to it "
                    "first. fish, Nushell, xonsh, cmd.exe, Terminal.app and iTerm2 need no "
                    "setup; for fish the line (in conf.d/polykybd.fish) only adds "
                    "the --codex wrapper.")
    si_sub = p_si.add_subparsers(dest="si_action", required=True)
    si_install = si_sub.add_parser(
        "install", help="add the line (default: the shells with a startup file, and the login shell)")
    si_remove = si_sub.add_parser("remove", help="delete the marked lines")
    si_status = si_sub.add_parser("status", help="show what is set up, per shell")
    for p in (si_install, si_remove, si_status):
        p.add_argument("--shell", action="append",
                       choices=("bash", "zsh", "fish", "pwsh", "powershell"),
                       help="only this shell (repeat for more); pwsh is PowerShell 7, "
                            "powershell is Windows PowerShell 5.1; fish takes only "
                            "the --codex wrapper")
    codex = si_install.add_mutually_exclusive_group()
    codex.add_argument("--codex", dest="codex", action="store_true", default=None,
                       help="also wrap the codex command so that Codex's own title "
                            "starts with 'codex' (its default title does not name it)")
    codex.add_argument("--no-codex", dest="codex", action="store_false",
                       help="install without the codex wrapper (default: keep what "
                            "each shell has)")
    p_si.set_defaults(func=_cmd_shell_integration)

    # --- editor-plugins --------------------------------------------------
    # Local only, like shell-integration.
    p_ep = sub.add_parser(
        "editor-plugins",
        help="copy or install the plugins that report the program's mode: Vim, Neovim, "
             "Emacs, GDB, the JetBrains IDEs, Blender, VS Code, Godot and the others "
             "(works with the host stopped)",
        description="Copies the plugin shipped with this installation to "
                    "~/.vim/pack/polykybd/start/polykybd (Vim), the Neovim "
                    "site/pack folder, <emacs dir>/polykybd (Emacs) or "
                    "~/.config/gdb/polykybd (GDB), <IDAUSR>/plugins/polykybd "
                    "(IDA), <User Library>/Remote Scripts/PolyKybd (Ableton "
                    "Live), <Houdini preferences>/packages (Houdini), "
                    "<plugins folder>/polykybd-context-reporter in every JetBrains "
                    "IDE 2024.2 or newer (jetbrains) or <FreeCAD user data>/Mod/PolyKybd "
                    "(FreeCAD); for Emacs and GDB also a "
                    "marked block in the init file, saved first. Blender, Maya and "
                    "QGIS get a copy per version or profile found, Bitwig Studio "
                    "the .bwextension in its Extensions folder; VS Code, Cursor, "
                    "Windsurf and VSCodium get the .vsix through their command line program "
                    "(code --install-extension). Godot, Unity and Obsidian are per "
                    "project: name the project or vault folder with --project once, "
                    "it is remembered. JupyterLab is a pip install into the Python "
                    "that runs it: status prints the command. Copies made "
                    "this way are refreshed when the app starts after an update.")
    ep_sub = p_ep.add_subparsers(dest="ep_action", required=True)
    ep_install = ep_sub.add_parser(
        "install", help="copy the plugin (default: every editor found that is not set up, "
                        "except GDB, which needs --editor gdb)")
    ep_remove = ep_sub.add_parser("remove", help="delete this app's copies")
    ep_status = ep_sub.add_parser("status", help="show what is set up, per editor")
    for p in (ep_install, ep_remove, ep_status):
        p.add_argument("--editor", action="append",
                       choices=("vim", "neovim", "emacs", "gdb", "ida", "binaryninja", "resolve",
                                "ableton", "houdini", "jetbrains", "freecad", "blender", "maya",
                                "qgis", "bitwig", "vscode", "cursor", "windsurf", "vscodium",
                                "jupyterlab",
                                "godot", "unity", "obsidian"),
                       help="only this editor (repeat for more)")
    for p in (ep_install, ep_remove):
        p.add_argument("--project", action="append", metavar="PATH",
                       help="a Godot project, Unity project or Obsidian vault folder (with "
                            "--editor godot, unity or obsidian; repeat for more). Install "
                            "remembers it; without it, the remembered folders are used")
    p_ep.set_defaults(func=_cmd_editor_plugins)

    sub.add_parser("watch", help="stream events until Ctrl-C").set_defaults(func=_cmd_watch)
    sub.add_parser("shutdown", help="ask the host to shut down").set_defaults(func=_cmd_shutdown)

    return parser


def _run_with_client(client, argv=None):
    """Dispatch a parsed command against an already-connected RpcClient.

    Split out from main() so tests can inject a client over a fake connection
    without monkeypatching connect(). Does NOT close the client.
    """
    args = build_parser().parse_args(argv)
    try:
        return args.func(client, args)
    except KeyboardInterrupt:
        return 0
    except RpcError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    except (ConnectionError, EOFError) as exc:
        print(f"error: lost connection to PolyKybdHost ({exc})", file=sys.stderr)
        return 1
    except OSError as exc:
        # A local file/system error (e.g. `commands` with a missing file) —
        # not a transport failure, so don't mislabel it as a lost connection.
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _is_offline_command(args) -> bool:
    """True for commands that read the disk rather than drive the device.

    Only ``logs``: the logs are needed most when the host failed to start and
    ``connect()`` fails.
    """
    return getattr(args, "command", None) == "logs"


def _is_local_command(args) -> bool:
    """True for commands that never talk to the host: ``shell-integration``,
    ``editor-plugins``, ``agents hooks`` and ``forwarder`` (pairing) edit the user's
    own files and have nothing to ask it. ``mcp`` opens its own connection for each
    tool call, so it starts while no host runs."""
    if getattr(args, "command", None) == "agents":
        return getattr(args, "agents_cmd", None) == "hooks"
    return getattr(args, "command", None) in ("shell-integration", "editor-plugins", "forwarder",
                                                    "mcp")


def main(argv=None):
    # Parse first so --help / bad args exit before we open a socket.
    args = build_parser().parse_args(argv)

    if getattr(args, "command", None) == "agents" and args.agents_cmd == "hook":
        return _agents_hook_main(args)

    if _is_local_command(args):
        try:
            return args.func(None, args)
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    if _is_offline_command(args):
        # Still try to attach, so a bundle picks up live daemon status — but a
        # failure here is not an error, it just means fewer diagnostics.
        try:
            client = connect()
        except Exception:  # noqa: BLE001 — any failure degrades to offline
            return args.func(None, args)
        try:
            return args.func(client, args)
        finally:
            client.close()

    try:
        client = connect()
    except RpcError as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    except (ConnectionError, FileNotFoundError, OSError, EOFError) as exc:
        # EOFError: the server accepted the connection then closed before
        # sending HELLO (RpcClient reads it on construction) — treat as
        # unreachable rather than letting it escape as a traceback.
        print(f"error: cannot reach PolyKybdHost ({exc}). Is PolyKybdHost running?",
              file=sys.stderr)
        return 1

    try:
        return _run_with_client(client, argv)
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
