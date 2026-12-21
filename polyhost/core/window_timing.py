"""How long a newly focused window must stay in front before the keyboard
switches to it. One value for the core's window tick, the tray's tick and the
forwarder.

The check accepts once the timer REACHES this value (>=), and the timer
advances one 250 ms tick at a time (on macOS, the real time between ticks), so
500 means 500 ms of focus after the change is seen, 500 to 750 ms after the
real switch. The delay keeps a window that is only passed over (Alt+Tab, a
click through) from starting a switch. 500 ms is the maintainer's choice: the
delay was the largest part of a switch (the switch itself: about 45 ms median).
"""

NEW_WINDOW_ACCEPT_TIME_MSEC = 500
