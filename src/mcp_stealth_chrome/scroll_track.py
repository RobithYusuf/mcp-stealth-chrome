"""Where a tab's page was last known to be scrolled, so a click by coordinates can say it moved.

scroll and scroll_to report a position, and the next call that aims at a point (mouse_click_xy) is aimed
with a picture or a measurement taken at that position. A page that scrolls again by itself afterwards (a
smooth scroll still running, a wheel the page handles late) puts the point on another row, and nothing in
the click said so (neal.fun L46: scrollY went 1113.5 to 807 between two calls and 8 clicks landed 7 rows
too high). The record is per tab and dies with a navigation (the document's time origin changes).
"""
from __future__ import annotations

from typing import Any, Optional

from .helpers import target_key

_READ_JS = "JSON.stringify([window.scrollY, window.scrollX, performance.timeOrigin])"
_MAX_TABS = 64
# Smaller than this is rounding at a fractional device pixel ratio, not a scroll.
DRIFT_PX = 1.0

# target key -> (scrollY, scrollX, timeOrigin, what measured it)
_LAST: dict[str, tuple[float, float, float, str]] = {}


async def _read(tab: Any) -> Optional[tuple[float, float, float]]:
    import json
    try:
        raw = await tab.evaluate(_READ_JS, return_by_value=True)
        raw = getattr(raw, "value", raw)
        y, x, origin = json.loads(str(raw))
        return float(y), float(x), float(origin)
    except Exception:
        return None


async def note(tab: Any, source: str) -> None:
    """Record the scroll position as it is now, measured by `source` (a tool name)."""
    now = await _read(tab)
    if now is None:
        return
    key = target_key(tab)
    _LAST.pop(key, None)
    _LAST[key] = (*now, source)
    while len(_LAST) > _MAX_TABS:
        _LAST.pop(next(iter(_LAST)))


def known(tab: Any) -> bool:
    return target_key(tab) in _LAST


async def drift(tab: Any) -> str:
    """"" when nothing is known or the position is where it was last measured; else a sentence saying
    where it was, where it is, and what that does to a point aimed at the old picture. The record
    is updated, so the sentence comes once."""
    key = target_key(tab)
    before = _LAST.get(key)
    if before is None:
        return ""
    now = await _read(tab)
    if now is None:
        return ""
    if abs(now[2] - before[2]) > 0.5:
        _LAST.pop(key, None)  # a new document: the old position means nothing
        return ""
    dy, dx = now[0] - before[0], now[1] - before[1]
    if abs(dy) < DRIFT_PX and abs(dx) < DRIFT_PX:
        return ""
    _LAST[key] = (*now, "mouse_click_xy")
    moved = []
    if abs(dy) >= DRIFT_PX:
        moved.append(f"scrollY {before[0]:g} then, {now[0]:g} now ({dy:+g} px)")
    if abs(dx) >= DRIFT_PX:
        moved.append(f"scrollX {before[1]:g} then, {now[1]:g} now ({dx:+g} px)")
    return (f"; the page SCROLLED since {before[3]} last measured it: {', '.join(moved)}. "
            f"A point read from that earlier picture is {abs(dy):g} px "
            f"{'lower' if dy > 0 else 'higher'} on the page than it was meant to be, so check what was clicked")


def forget(tab_key: str) -> None:
    _LAST.pop(tab_key, None)
