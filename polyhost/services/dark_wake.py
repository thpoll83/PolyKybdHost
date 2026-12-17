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

# The guard runs every second. When the wall clock moved this much more than the
# monotonic clock between two ticks, the system slept: on macOS `time.monotonic()`
# (mach_absolute_time) stops during sleep and `time.time()` does not. A worker busy
# with a long HID job delays the tick but advances both clocks, so it is not a sleep.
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
        self._last_tick = None      # (wall, monotonic) of the previous tick
        self._off_pending = False   # woke with the display asleep, not yet sent
        # The keyboard is (or may be) off because this guard asked: an OFF that was
        # acknowledged, or one whose reply was lost (the transport writes before it
        # reads, so a timeout does not prove the OFF was not applied). Either way the
        # display waking sends a WAKE; waking an awake board does nothing.
        self._off_by_us = False

    @property
    def holds_off(self) -> bool:
        """True while the keyboard should stay off: the caller must not wake it
        for anything but the display waking (an overlay send ends in a wake)."""
        return self._off_by_us

    def tick(self, now: float, display_asleep: bool | None,
             mono: float | None = None) -> str | None:
        """``now`` is ``time.time()`` and ``mono`` ``time.monotonic()``, in seconds;
        ``mono`` None counts as a monotonic clock that stood still, so the whole
        wall-clock step is sleep (the tests' shorthand). ``display_asleep``
        is None when the platform cannot tell: the guard then sends nothing and
        keeps what it knows (a pending OFF stays pending) until it can tell again."""
        if mono is None:
            mono = self._last_tick[1] if self._last_tick is not None else 0.0
        woke = False
        if self._last_tick is not None:
            last_wall, last_mono = self._last_tick
            woke = (now - last_wall) - (mono - last_mono) > self._gap
        self._last_tick = (now, mono)
        if woke:
            self._off_pending = True   # decided below once the display state is known
        if display_asleep is None:
            return None
        if display_asleep:
            return OFF if self._off_pending else None
        # The display is awake: nothing is pending any more.
        self._off_pending = False
        return WAKE if self._off_by_us else None

    def sent(self, action: str, ok: bool, refused: bool = False) -> None:
        """``refused``: the keyboard declined the OFF (a prompt or a game owns
        the displays). It is not asked again for this wake, and nothing is woken
        later, because nothing was turned off. A failed OFF stays pending and
        counts as possibly applied."""
        if action == OFF and refused:
            # The keyboard is on and stays on, whatever an earlier wake did.
            self._off_pending = False
            self._off_by_us = False
        elif action == OFF:
            self._off_by_us = True
            if ok:
                self._off_pending = False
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
