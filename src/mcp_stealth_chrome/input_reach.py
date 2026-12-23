"""Whether a press or a key reached the page at all.

A window of the browser itself (Chrome's "Change your password" after a login with a leaked password, a permission
prompt) takes every click and key while it is open, headless too, and the page shows nothing. The input is
acknowledged all the same, so a click read as "clicked but NO page change" and fill blamed an input mask.

A listener in the isolated world of the frame the input goes to counts what arrives. The page cannot see that world,
and nothing is put into the page's own: without an isolated world, or for a point on an iframe, there is no answer,
and no answer is never "it did not arrive". The count stays for the life of the document, so arming again costs
one read. It is read back only when nothing else showed a reaction.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

_HEARD_JS = """((point) => {
  const g = globalThis;
  if (!g.__mcpReach) {
    const n = g.__mcpReach = {id: String(Math.random()), press: 0, key: 0};
    const on = (kind) => (e) => { if (e.isTrusted) n[kind]++; };
    for (const t of ['pointerdown', 'mousedown', 'touchstart', 'pointerup', 'mouseup', 'click', 'auxclick', 'contextmenu'])
      addEventListener(t, on('press'), {capture: true, passive: true});
    for (const t of ['keydown', 'keypress', 'keyup', 'beforeinput', 'input'])
      addEventListener(t, on('key'), {capture: true, passive: true});
  }
  let el = point && document.elementFromPoint(point[0], point[1]);
  while (el && el.shadowRoot) {
    const inner = el.shadowRoot.elementFromPoint(point[0], point[1]);
    if (!inner || inner === el) break;
    el = inner;
  }
  return JSON.stringify({...g.__mcpReach, elsewhere: !!(el && el.matches('iframe, frame, object, embed, fencedframe'))});
})"""

NOWHERE = ("The page received NO {what} at all: something outside the page takes the input, such as a window of the "
           "browser itself (a warning about a leaked password, a permission or sign-in prompt), which no tool here "
           "can see or close. ")
WAY_ON = ("Open the page in a new tab (tab_new), or start the browser again; in a visible browser a person can close "
          "that window (request_human_help).")


async def _read(tab: Any, frame: Any, point: Optional[tuple]) -> dict:
    from . import refs, server as _srv      # at call time: tests patch server.evaluate_isolated
    js = f"{_HEARD_JS}({json.dumps(list(point) if point else None)})"
    if frame is not None:
        raw = await asyncio.wait_for(refs.evaluate_in_frame_world(*frame, js), timeout=2.0)
    else:
        raw = await asyncio.wait_for(_srv.evaluate_isolated(tab, js, allow_page_world=False), timeout=2.0)
    return json.loads(raw)


async def arm(tab: Any, el: Any = None, point: Optional[tuple] = None) -> Optional[dict]:
    """Start counting in the frame the input goes to, or None when that cannot be known."""
    try:
        from . import refs
        frame = None
        entry = getattr(el, "ref_entry", None) if el is not None else None
        if entry is not None and entry.frame_label:
            frame, point = refs._world_of(el), None
        elif el is not None and getattr(el, "tab", tab) is not tab:
            return None
        elif str(getattr(el, "node_name", "") or "").upper() in ("IFRAME", "FRAME", "OBJECT", "EMBED"):
            return None
        now = await _read(tab, frame, point)
        return None if now.get("elsewhere") or not now.get("id") else {**now, "frame": frame}
    except Exception:
        return None


async def silent(tab: Any, armed: Optional[dict], kind: str) -> bool:
    """True only when the same document counted nothing of this kind ('press' or 'key') since arm()."""
    if not armed:
        return False
    try:
        now = await _read(tab, armed["frame"], None)
        return now.get("id") == armed["id"] and now.get(kind) == armed[kind]
    except Exception:
        return False
