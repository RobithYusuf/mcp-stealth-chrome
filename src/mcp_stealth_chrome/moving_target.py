"""A click on an element that moves by itself: where to press, and whether the press reached it.

The point of a click is chosen and hit-tested before the pointer travels. A human-like approach takes
300 ms and more, so a button moving at 300 px/s was gone by the press: 10 of 10 clicks missed it and
said "clicked; page changed", since a page that animates always changes (22 Dec 2026). So the place is
read again just before the press, a moving element is led by its own speed, and listeners in the
isolated world say which element received the press.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Optional

from .refs import apply_isolated

STILL_PX = 1.0           # under this between two readings, an element has not moved
SPEED_READ_S = 0.05      # between the two readings a speed is taken from: three frames at 60 Hz
DISPATCH_S = 0.012       # from the last calculation until the page has the press
MIN_HOLD_MS = 45.0       # the shortest press a person makes (humanize.hold_seconds)

# Closed shadow roots hide the element from a listener on window, which then sees the host: that
# answers "unknown" and never "missed". The record sits in the isolated world, out of the page's reach.
_WATCH_JS = """
function() {
  if (globalThis.__mcpLanded) globalThis.__mcpLanded.off();
  const el = this, hosts = [];
  for (let r = el.getRootNode(); r && r.host; r = r.host.getRootNode()) hosts.push(r.host);
  const got = {};
  const name = (n) => !n || !n.tagName ? String(n && n.nodeName || 'nothing').toLowerCase()
    : n.tagName.toLowerCase() + (n.id ? '#' + String(n.id).slice(0, 40) : '');
  const on = (e) => {
    if (!e.isTrusted && e.type !== 'click') return;
    const path = e.composedPath(), hit = path.includes(el) ? 'on' : hosts.includes(path[0]) ? 'unknown' : 'off';
    if (!got[e.type] || hit === 'on') got[e.type] = {hit, target: name(path[0])};
  };
  const types = ['mousedown', 'click'];
  for (const t of types) window.addEventListener(t, on, true);
  globalThis.__mcpLanded = {got, off() {
    for (const t of types) window.removeEventListener(t, on, true);
    globalThis.__mcpLanded = null;
  }};
  return true;
}
"""

_READ_JS = """
function() {
  const w = globalThis.__mcpLanded;
  if (!w) return null;
  w.off();
  return JSON.stringify(w.got);
}
"""


@dataclass
class Aim:
    """Where a moving element will be at the middle of the press, and how long to hold it."""
    x: float
    y: float
    hold_ms: Optional[float]
    speed: float


def mark_restless(pos: Any) -> Any:
    """`pos` of an element seen moving when it should have been still: aim() then never takes one equal
    reading for rest. A button swinging to and fro is back where it was at some moment."""
    try:
        pos.restless = True
    except AttributeError:
        pass
    return pos


async def left_its_place(el: Any, pos: Any) -> None:
    """One look between the approach and the press, marking `pos` when the element is no longer there."""
    now = await el.get_position()
    if now is not None and _moved(now, pos):
        mark_restless(pos)


def _moved(a: Any, b: Any) -> bool:
    return abs(a.left - b.left) >= STILL_PX or abs(a.top - b.top) >= STILL_PX


async def aim(el: Any, pos: Any, x: float, y: float, hold_ms: Optional[float] = None) -> Optional[Aim]:
    """None while the element is where `pos` said. Else the same spot of it, led by its speed."""
    first, at = await el.get_position(), time.monotonic()
    if first is None or not (_moved(first, pos) or getattr(pos, "restless", False)):
        return None
    await asyncio.sleep(SPEED_READ_S)
    second, now = await el.get_position(), time.monotonic()
    if second is None:
        return None
    vx, vy = (second.left - first.left) / (now - at), (second.top - first.top) / (now - at)
    if hold_ms:
        # The release has to find the element under the pointer too, or the page gets no click.
        crossing = min(second.width / abs(vx) if vx else 9.0, second.height / abs(vy) if vy else 9.0)
        hold_ms = max(MIN_HOLD_MS, min(hold_ms, crossing * 1000 * 0.4))
    lead = DISPATCH_S + (hold_ms or 0) / 2000
    return Aim(x + second.left - pos.left + vx * lead, y + second.top - pos.top + vy * lead,
               hold_ms, (vx * vx + vy * vy) ** 0.5)


async def watch(el: Any) -> bool:
    """Listen for where the press lands. False when the isolated world cannot be used."""
    try:
        return await asyncio.wait_for(apply_isolated(el, _WATCH_JS, allow_page_world=False), 2.0) is True
    except Exception:
        return False


async def landed(el: Any) -> dict:
    """{"hit": True | False | None, "why"}: None when it could not be told, never a guess."""
    try:
        raw = await asyncio.wait_for(apply_isolated(el, _READ_JS, allow_page_world=False), 2.0)
        got = json.loads(raw) if raw else {}
    except Exception:
        got = {}
    down, click = got.get("mousedown"), got.get("click")
    if "on" in ((click or {}).get("hit"), ):
        return {"hit": True, "why": ""}
    if not down or "unknown" in (down["hit"], (click or {}).get("hit")):
        return {"hit": None, "why": "whether the press reached it could not be read"}
    if down["hit"] == "on":
        return {"hit": False, "why": "the button went down on it, but it had moved away before the release, "
                                     "so it received no click"}
    return {"hit": False, "why": f"the press reached <{down['target']}> instead"}
