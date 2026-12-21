"""Carry a forwarded app's shortcuts across the machine boundary, as TEXT.

A forwarded app's accessibility tree can only be read on its own computer,
as with `AppIdentity`. This is the shortcut half of the relay.

⚠️ **THREE fields per shortcut, no pixels**: the folded QMK modifier nibble,
the HID usage, the label; exactly what `shortcut_overlays.plan_report()`
reads. Concept, catalog subset, height and corner are decided on the
keyboard machine.

⚠️ **Nothing here may fail a window report**: shortcuts travel in the main
report frame. `decode` is TOTAL (junk dropped, oversize clamped). It parses
attacker-shaped input on the network method, so every bound is explicit.
"""

from __future__ import annotations

from polyhost.device.device_settings import OVERLAY_POOL_CAPACITY
from polyhost.services.shortcut_source.model import Shortcut, displayable_hid

# Ceiling per frame (attacker-shaped input), reusing the overlay pool's value.
# ⚠️ Counts SHORTCUTS; the real limit, 600 distinct IMAGES per switch, is in
# the send path (overlay_cache.get_or_allocate). 600 shortcuts at MAX_LABEL is
# about 50 KB of JSON.
MAX_SHORTCUTS = OVERLAY_POOL_CAPACITY
# Labels are menu-item text. "Toggle Comment Line" is 20; 64 leaves room for a
# localized one without letting a frame carry prose.
MAX_LABEL = 64


def encode(shortcuts) -> list[list]:
    """Harvested shortcuts -> the JSON-safe list the report frame carries.

    Drops anything the receiver could not use anyway (no keycap slot, no label,
    a modifier outside the nibble), so the frame does not pay to carry it.
    """
    out = []
    for sc in shortcuts or ():
        hid = getattr(sc, "hid", None)
        mods = getattr(sc, "mods", 0)
        label = (getattr(sc, "label", "") or "").strip()
        try:
            hid = int(hid)
            mods = int(mods or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if not label or not displayable_hid(hid) or not 0 <= mods <= 0x0F:
            continue
        out.append([mods, hid, label[:MAX_LABEL]])
        if len(out) >= MAX_SHORTCUTS:
            break
    return out


def decode(value) -> tuple[Shortcut, ...]:
    """The report frame's list -> `Shortcut` objects the planner can read.

    Never raises and never refuses the whole list over one bad entry: see the
    module docstring for why a cosmetic field may not fail a window report.
    """
    if not isinstance(value, (list, tuple)):
        return ()
    out = []
    for item in value[:MAX_SHORTCUTS]:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        mods, hid, label = item[0], item[1], item[2]
        try:
            mods, hid = int(mods), int(hid)
        except (TypeError, ValueError, OverflowError):
            # OverflowError: the frame is read by json.loads, which accepts
            # Infinity, and int(inf) raises it.
            continue
        if not 0 <= mods <= 0x0F or not displayable_hid(hid):
            continue
        label = str(label).strip()[:MAX_LABEL]
        if not label:
            continue
        # `accel`/`keysym`/`role` are the backend's raw material, used before the
        # wire and never downstream, so they are left empty. Refusal lines spell the
        # chord from mods+hid (`shortcut_overlays.describe`).
        out.append(Shortcut(label=label, role="", accel="", mods=mods,
                            keysym="", hid=hid, displayable=True))
    return tuple(out)


class RelaySource:
    """The forwarder's side: harvest THIS machine's shortcuts, off the poll.

    ⚠️ Here, not in `forwarder.py` (which imports pywinctl and cannot be
    tested), so the three-state answer, in-flight guard and privacy gate are
    testable.

    ⚠️ **`None` (not harvested yet; starts one) and `[]` (harvested, nothing
    exposed) must stay distinct**, or the receiver re-walks empty trees or
    records answers nobody gave.
    """

    def __init__(self, log, *, harvest=None, reason=None, allowed=None,
                 on_ready=None, spawn=None, clock=None):
        self.log = log
        self._cache = {}
        self._inflight = set()
        # app -> (interval, not_before) after a read that did not run.
        self._backoff = {}
        if clock is None:
            import time
            clock = time.monotonic
        self._clock = clock
        self._harvest = harvest
        self._reason = reason
        self._allowed = allowed
        self._on_ready = on_ready
        self._spawn = spawn or self._thread

    @staticmethod
    def _thread(fn, name):
        import threading
        threading.Thread(target=fn, name=name, daemon=True).start()

    def shortcuts_for(self, name):
        """The wire list for `name`, `[]`, or None while there is no answer yet.

        None while a harvest runs, and while a read that did not run (`_run`) waits
        out its backoff.

        ⚠️ Never harvests INLINE: the window poll calls this, and a tree walk takes
        seconds. Same contract as `ShortcutIconFetcher`.
        """
        key = str(name or "")
        if not key:
            return None
        # ⚠️ The SWITCH is read before the CACHE: a cached disabled answer meant
        # re-enabling `shortcut_icons_enabled` needed a restart (Greptile, #240). The
        # receiver gets the same [] either way.
        if not self._is_allowed():
            return []
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        _, not_before = self._backoff.get(key, (0.0, 0.0))
        if self._clock() < not_before:
            return None
        if key not in self._inflight:
            self._inflight.add(key)
            self._spawn(lambda: self._run(key), "poly-fwd-shortcuts")
        return None

    def _is_allowed(self):
        """The privacy switch, read on THIS machine because this is where the
        accessibility tree is read. The keyboard machine has its own copy and
        only asks while its own is on, so both have to agree before any
        application's tree is touched."""
        if self._allowed is not None:
            return bool(self._allowed())
        try:
            from polyhost.settings import read_setting
            return bool(read_setting("shortcut_icons_enabled", True))
        except Exception:
            return True

    def _run(self, name):
        """The slow half, on its own thread. Every failure costs an empty list.

        Caches the bounded WIRE form, keeping raw accelerator strings out of the
        cache and the frame.

        ⚠️ **A read that did not run is not cached** (`reason["retry"]`: the helper
        died, hung or could not start), or it would stand for the forwarder's life
        (CodeRabbit on #1179). Retries use the keyboard side's backoff
        (`shortcut_fetcher`, 5 s doubling to 2 min). A read that found nothing is
        cached as [].
        """
        wire = []
        why = {}
        try:
            reason, harvest = self._backend()
            unusable = reason()
            if unusable is not None:
                self.log.info("No shortcuts to relay for %r (%s)", name, unusable)
            else:
                # ⚠️ `cancel` re-reads the privacy switch before and during the read: it may
                # wait behind another app's read while the user turns reading off (CodeRabbit
                # on #1179). A cancelled read is "did not run".
                wire = encode(harvest(name, reason=why,
                                      cancel=lambda: not self._is_allowed()))
                if not why.get("retry"):
                    self.log.info("Shortcuts for %r: %d to relay", name, len(wire))
        except Exception as e:
            self.log.debug("Shortcut harvest for %r failed: %s", name, e)
        finally:
            if why.get("retry"):
                wire = []
                interval = self._back_off(name)
                self.log.info("Shortcuts for %r not read (%s); trying again "
                              "in %.0f s", name, why.get("why") or "no reason",
                              interval)
            else:
                self._cache[name] = wire
                self._backoff.pop(name, None)
            self._inflight.discard(name)
            self._release_backend()
        if wire and self._on_ready is not None:
            try:
                self._on_ready(name)
            except Exception:
                # An escape reaches threading.excepthook, which this app routes
                # into crash_log.txt -- a failing observer would then put a
                # spurious crash in every later problem report.
                self.log.debug("shortcut relay ready callback failed",
                               exc_info=True)

    def _back_off(self, name):
        """Double `name`'s wait before the next read, 5 s to 2 min; return it.

        The keyboard side's numbers, imported here and not at the top: this
        module is also imported by the receiver's network listener, where
        `shortcut_fetcher` and its imports are not wanted.
        """
        from polyhost.services.shortcut_fetcher import (
            REHARVEST_BACKOFF_FIRST, REHARVEST_BACKOFF_MAX)
        interval, _ = self._backoff.get(name, (0.0, 0.0))
        interval = min(max(REHARVEST_BACKOFF_FIRST, interval * 2),
                       REHARVEST_BACKOFF_MAX)
        self._backoff[name] = (interval, self._clock() + interval)
        return interval

    def _release_backend(self):
        """Free what the harvest backend built on THIS thread, before it ends.

        ⚠️ On Windows each harvest thread builds a COM apartment and an
        IUIAutomation object; left behind they crashed the keyboard-side daemon (see
        `shortcut_source.uia`). An injected `harvest` needs nothing freed.
        """
        if self._harvest is not None:
            return
        try:
            from polyhost.services import shortcut_source
            shortcut_source.release_thread()
        except Exception:
            # Never raises, for the reason `_run` swallows its own failures:
            # an escape here would reach threading.excepthook as a crash.
            self.log.debug("shortcut backend release failed", exc_info=True)

    def _backend(self):
        """(unavailable_reason, harvest), imported late.

        ⚠️ `shortcut_source` pulls in PyGObject / comtypes, and the RECEIVER's
        network listener also imports this module.
        """
        if self._harvest is not None:
            return (self._reason or (lambda: None)), self._harvest
        from polyhost.services import shortcut_source
        return shortcut_source.unavailable_reason, shortcut_source.harvest
