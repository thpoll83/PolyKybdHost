"""Turn the keyboard displays off when macOS wakes in the background.

A macOS DarkWake (Power Nap, "Wake for network access", maintenance) wakes the
system with the display still asleep. It resumes USB, and the firmware's USB
resume lights every keycap at full brightness, so the keyboard shows its legends,
and after the idle timeout its screensaver, while the Mac looks asleep. A field log
from 2026-12-16 had 30 of these in one day, seven of them 2.5 to 15 minutes long.

The firmware cannot tell a DarkWake from a real wake; the host can. On every tick
``DarkWakeGuard`` sees whether the process was suspended since the last tick (the
wall clock jumped) and whether the main display is asleep. When the system has just
woken with the display asleep, it asks for "turn off now" (cmd 15 value 2, firmware
protocol v44). When the display wakes after that, it asks the keyboard to wake (cmd
15 value 0), so a mouse wake also lights the keycaps.

Qt-free; the decision class has no I/O so it is unit-testable on any platform.
"""

import sys

# The guard runs every second. A wall-clock step longer than this between two ticks
# means the process was not running: the system slept.
SLEEP_GAP_SECONDS = 5.0

OFF = "off"
WAKE = "wake"


class DarkWakeGuard:
    """Pure decision: what to send the keyboard on this tick.

    ``tick()`` returns ``OFF``, ``WAKE`` or None; the caller sends the command and
    reports the result with ``sent()``. A failed send is asked for again on the
    next tick, for as long as the display state still calls for it.
    """

    def __init__(self, gap_seconds: float = SLEEP_GAP_SECONDS):
        self._gap = gap_seconds
        self._last_tick = None
        self._off_pending = False   # woke with the display asleep, not yet sent
        self._off_by_us = False     # the keyboard is off because this guard said so

    def tick(self, now: float, display_asleep: bool | None) -> str | None:
        """``now`` is wall-clock seconds (``time.time()``: it keeps counting while
        the system sleeps, unlike macOS's monotonic clock). ``display_asleep`` is
        None when the platform cannot tell; the guard then does nothing."""
        woke = self._last_tick is not None and now - self._last_tick > self._gap
        self._last_tick = now
        if display_asleep is None:
            self._off_pending = False
            return None
        if display_asleep:
            if woke:
                self._off_pending = True
            return OFF if self._off_pending else None
        # The display is awake: nothing is pending any more.
        self._off_pending = False
        return WAKE if self._off_by_us else None

    def sent(self, action: str, ok: bool, refused: bool = False) -> None:
        """``refused``: the keyboard declined the OFF (a prompt or a game owns
        the displays). It is not asked again for this wake, and nothing is woken
        later, because nothing was turned off."""
        if action == OFF and refused:
            self._off_pending = False
        elif action == OFF and ok:
            self._off_pending = False
            self._off_by_us = True
        elif action == WAKE and ok:
            self._off_by_us = False


def main_display_asleep() -> bool | None:
    """True when the main display is asleep, None off macOS or when it cannot be
    read. ``CGDisplayIsAsleep`` asks the window server, in process, on any thread."""
    if sys.platform != "darwin":
        return None
    try:
        import Quartz  # noqa: PLC0415 - pyobjc exists only on macOS
        return bool(Quartz.CGDisplayIsAsleep(Quartz.CGMainDisplayID()))
    except Exception:   # noqa: BLE001 - no Quartz, no window server: cannot tell
        return None
