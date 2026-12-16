"""trace_events: the DOM events a page received during a press.

The listeners live in the tab's isolated world: capture-phase listeners on window, with their
record in that world's own globals. The page's scripts run in the main world and cannot see
them: a monkey-patched addEventListener is not called (the DOM is shared, the JavaScript
worlds are not), and nothing is added to the page's own objects. They are removed right
after the press. Events inside a frame are not listed: the listeners are in the main frame.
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
  return JSON.stringify({events: log});
})()
"""


class EventTrace:
    """Start before the press, stop right after it. stop() always removes the listeners."""

    def __init__(self, tab) -> None:
        self.tab = tab
        self.armed = False
        self.note = ""

    async def start(self) -> None:
        from . import server as _srv  # at call time: tests patch server.evaluate_isolated
        try:
            await _srv.evaluate_isolated(self.tab, _START_JS, allow_page_world=False)
            self.armed = True
        except Exception as exc:
            self.note = f"events were not traced: the isolated world could not be used ({exc})"

    async def stop(self) -> str:
        """The text to add to the result; '' is never returned for a traced press."""
        from . import server as _srv
        if not self.armed:
            return self.note or "events were not traced"
        self.armed = False
        try:
            raw = await asyncio.wait_for(
                _srv.evaluate_isolated(self.tab, _STOP_JS, allow_page_world=False), timeout=3.0)
            data = json.loads(raw) if raw else {}
        except Exception as exc:
            return f"events were not read back ({exc}); the listeners were not confirmed removed"
        if data.get("lost"):
            return ("events were lost: the page navigated or its isolated world was replaced "
                    "during the press, so what it received is unknown")
        events = data.get("events") or []
        if not events:
            return ("the page received no click events in the main frame during the press "
                    "(events inside a frame are not listed)")
        lines = [f"  {e['type']} button={e['button']} buttons={e['buttons']} "
                 f"isTrusted={str(e['isTrusted']).lower()} pointerType={e['pointerType'] or '-'} "
                 f"target=<{e['target']}>" for e in events]
        return "events the page received during the press (main frame):\n" + "\n".join(lines)
