"""trace_events: the DOM events a page received during a press.

The listeners live in the tab's isolated world: capture-phase listeners on window, with their
record in that world's own globals. The page's scripts run in the main world and cannot see
them: a monkey-patched addEventListener is not called (the DOM is shared, the JavaScript
worlds are not), and nothing is added to the page's own objects. They are removed right
after the press.

A frame is its own document: an event inside it never reaches the main frame's window, so
listeners there see nothing. The press is traced in the frame that receives it: the frame of a
ref's element (`EventTrace(tab, el=...)`) or the frame under the point (`point=(x, y)`), same-origin
or cross-origin (its own CDP target). When that frame cannot be reached the result says it was not
traced, not that nothing happened.
"""
from __future__ import annotations

import asyncio
import json

_TYPES = ["pointerdown", "mousedown", "contextmenu", "pointerup", "mouseup", "click",
          "auxclick", "dblclick"]

_START_JS = """
(() => {
  if (globalThis.__mcpTrace) globalThis.__mcpTrace.off();
  const log = [];
  const d = (t) => {
    if (!t || !t.tagName) return t && t.nodeName ? String(t.nodeName).toLowerCase() : null;
    let s = t.tagName.toLowerCase();
    if (t.id) s += '#' + String(t.id).slice(0, 40);
    return s;
  };
  const types = %s;
  const on = (e) => {
    if (log.length >= 40) return;
    const path = e.composedPath ? e.composedPath() : [];
    log.push({type: e.type, button: e.button, buttons: e.buttons, isTrusted: e.isTrusted,
              pointerType: e.pointerType || null, target: d(path[0] || e.target)});
  };
  for (const t of types) window.addEventListener(t, on, true);
  globalThis.__mcpTrace = {log, off() {
    for (const t of types) window.removeEventListener(t, on, true);
    globalThis.__mcpTrace = null;
  }};
  return 'on';
})()
""" % json.dumps(_TYPES)

_STOP_JS = """
(() => {
  const t = globalThis.__mcpTrace;
  if (!t) return JSON.stringify({lost: true});
  const log = t.log;
  t.off();
  return JSON.stringify({events: log, url: location.href});
})()
"""


class EventTrace:
    """Start before the press, stop right after it. stop() always removes the listeners.

    `el` (a ref's element) or `point` (root-viewport x, y) says where the press goes, so the
    listeners are put in that frame. With neither, or when the target is in the main frame, they
    are in the main frame as before.
    """

    def __init__(self, tab, el=None, point=None) -> None:
        self.tab = tab
        self.el = el
        self.point = point
        self.armed = False
        self.note = ""
        self.frame = None  # (connection, frame id) when the press goes into a frame

    async def _frame_target(self):
        from . import refs
        entry = getattr(self.el, "ref_entry", None) if self.el is not None else None
        if entry is not None and entry.frame_label:
            return refs._world_of(self.el)
        if self.point is not None:
            return await refs.frame_at_point(self.tab, *self.point)
        return None

    async def start(self) -> None:
        from . import server as _srv  # at call time: tests patch server.evaluate_isolated
        from . import refs
        try:
            self.frame = await self._frame_target()
        except Exception as exc:
            self.note = (f"events were not traced: the press goes into a frame that could not be "
                         f"reached ({exc}); listeners in the main frame would see nothing of it")
            return
        try:
            if self.frame is not None:
                await refs.evaluate_in_frame_world(*self.frame, _START_JS)
            else:
                await _srv.evaluate_isolated(self.tab, _START_JS, allow_page_world=False)
            self.armed = True
        except Exception as exc:
            where = "the frame's" if self.frame is not None else "the"
            self.note = f"events were not traced: {where} isolated world could not be used ({exc})"

    async def _read(self) -> str:
        from . import server as _srv
        from . import refs
        if self.frame is not None:
            return await asyncio.wait_for(refs.evaluate_in_frame_world(*self.frame, _STOP_JS), timeout=3.0)
        return await asyncio.wait_for(
            _srv.evaluate_isolated(self.tab, _STOP_JS, allow_page_world=False), timeout=3.0)

    async def stop(self) -> str:
        """The text to add to the result; '' is never returned for a traced press."""
        if not self.armed:
            return self.note or "events were not traced"
        self.armed = False
        try:
            raw = await self._read()
            data = json.loads(raw) if raw else {}
        except Exception as exc:
            return f"events were not read back ({exc}); the listeners were not confirmed removed"
        if data.get("lost"):
            return ("events were lost: the page navigated or its isolated world was replaced "
                    "during the press, so what it received is unknown")
        events = data.get("events") or []
        if self.frame is not None:
            from .helpers import short_url
            where = f"frame {short_url(data.get('url') or '', 80)}"
        else:
            where = "main frame"
        if not events:
            return f"the {where} received no click events during the press"
        lines = [f"  {e['type']} button={e['button']} buttons={e['buttons']} "
                 f"isTrusted={str(e['isTrusted']).lower()} pointerType={e['pointerType'] or '-'} "
                 f"target=<{e['target']}>" for e in events]
        return f"events the page received during the press ({where}):\n" + "\n".join(lines)
