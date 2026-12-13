"""Telling a stalled component apart from a paused process, for the watchdogs.

The adblock, body saving and worker identity watchdogs end their component when its heartbeat stays
silent for about 3 s. A C call that holds the GIL stops every Python thread at once: the first `import cv2`
from freshly installed files took 4.4 s and held every other thread for 3.7 s (measured, macOS, opencv
5.1). On the first record_start after an update, the worker identity watchdog then saw 3.9 s of silence and
turned the identity off, although its connection was fine. A heartbeat is therefore judged only on the time
the rest of the process was running: a ticker thread notes the end of each pause, and a silence counts from
the later of the last beat and that end.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

TICK = 0.1          # how often the ticker wakes
PAUSE = 0.5         # a tick this much later than asked for means the process was paused

_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
_last_tick = 0.0
_pause_end = 0.0


def _run() -> None:
    global _last_tick, _pause_end
    while True:
        time.sleep(TICK)
        now = time.monotonic()
        with _lock:
            if _last_tick and now - _last_tick > TICK + PAUSE:
                _pause_end = now
            _last_tick = now


def ensure_started() -> None:
    """Start the ticker once; a watchdog calls this before it judges anything."""
    global _thread, _last_tick
    with _lock:
        if _thread is not None and _thread.is_alive():
            return
        _last_tick = time.monotonic()
        _thread = threading.Thread(target=_run, name="mcp-stealth-pause-ticker", daemon=True)
        _thread.start()


def quiet_for(since: float) -> float:
    """Seconds since `since` (a monotonic time) during which the rest of the process was running.

    A pause that ended after `since` restarts the count at its end. When the ticker has not run since a
    pause (this thread got the GIL back first), the pause is taken as ending now. Without a ticker the
    plain elapsed time is returned."""
    now = time.monotonic()
    with _lock:
        running = _thread is not None and _thread.is_alive()
        last_tick, pause_end = _last_tick, _pause_end
    if running and now - last_tick > TICK + PAUSE:
        pause_end = now
    return max(0.0, now - max(since, pause_end))
