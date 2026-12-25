"""Pump Tk without hanging in Misc.update() on macOS Tk 8.6."""
import sys
import time
import _tkinter

# Capture the real OS at import. GUI tests patch sys.platform to win32.
_DARWIN = sys.platform == "darwin"
_EVENT_FLAGS = _tkinter.ALL_EVENTS | _tkinter.DONT_WAIT


def pump_tk(widget, seconds=0.05):
    """Process pending Tk work and return.

    On macOS, Tk 8.6 can stay inside ``update()`` after earlier tests have
    mapped a window. Drain idle work and pending events for a short bounded
    time instead. Other platforms keep ``update()``. The real app uses
    ``mainloop()`` and does not call ``update()``.
    """
    if not _DARWIN:
        widget.update()
        return
    widget.update_idletasks()
    deadline = time.monotonic() + seconds
    processed = False
    while time.monotonic() < deadline:
        if widget.dooneevent(_EVENT_FLAGS):
            processed = True
            continue
        if processed:
            break
        time.sleep(0.001)
    widget.update_idletasks()
