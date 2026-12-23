"""Where the keys of type_text went.

Keys go to whatever has the focus. A page that moves it in the middle of a text (an advertisement's iframe, a command
palette, a field that blurs itself) got the rest of the text, or nothing did, and type_text said "typed ... the page
changed the field while typing". A passive keydown listener in the isolated world counts the keys per element, so the
result says where they went. The page cannot see that world. Without one there is no count, and no count claims nothing.

`require_focus` (a CSS selector) refuses before the first key and stops the run when the focus leaves it. The page side
looks on every focus event and every 25 ms; the server asks every GUARD_SECONDS, so a key or two may still go astray at
high speed. They are counted too.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any, Optional

GUARD_SECONDS = 0.04
_SHOWN = 5

_ARM_JS = r"""((sel) => {
  const g = globalThis;
  if (g.__mcpTyped) g.__mcpTyped.end();
  const deep = () => {
    let a = document.activeElement;
    while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
    return a;
  };
  const isFrame = (e) => !!e && (e.tagName === 'IFRAME' || e.tagName === 'FRAME');
  const first = deep(), to = new Map(), off = new AbortController();
  const name = (e) => {
    if (!e || e === document || e === document.body || e === document.documentElement) return '';
    const tag = e.tagName.toLowerCase(), said = e.id ? '#' + e.id : e.getAttribute('name') ? '[name=' + e.getAttribute('name') + ']' : '';
    let host = '';
    if (isFrame(e) && !said && e.src) { try { host = ' ' + new URL(e.src).host; } catch {} }
    return (!said && e !== first && first && first.tagName === e.tagName ? 'another ' : '') + '<' + tag + said + host + '>';
  };
  const inside = (e) => {
    for (; e && e.closest; e = e.getRootNode() instanceof ShadowRoot ? e.getRootNode().host : null)
      if (e.closest(sel)) return true;
    return false;
  };
  let left = null, astray = 0;
  const look = () => { if (sel !== null && left === null && !inside(deep())) left = name(deep()); };
  const held = sel === null || inside(first);
  const opts = {capture: true, passive: true, signal: off.signal};
  addEventListener('keydown', (e) => {
    if (!e.isTrusted || !(e.key.length === 1 || e.key === 'Enter' || e.key === 'Tab')) return;
    const t = e.composedPath()[0];
    to.set(t, (to.get(t) || 0) + 1);
    if (sel !== null && !inside(t)) astray++;
  }, opts);
  if (sel !== null) for (const t of ['focusin', 'focusout', 'blur']) addEventListener(t, () => setTimeout(look, 0), opts);
  const timer = sel === null ? 0 : setInterval(look, 25);
  g.__mcpTyped = {
    gone: () => left !== null,
    end: () => { off.abort(); clearInterval(timer); delete g.__mcpTyped; },
    sum: () => {
      const now = deep(), got = {to: [...to].map(([e, n]) => [name(e), n]), first: name(first), now: name(now), left, astray,
                                 frame: isFrame(now) && now !== first};
      g.__mcpTyped.end();
      return JSON.stringify(got);
    },
  };
  return JSON.stringify({held, on: name(first)});
})"""
_SUM_JS = "globalThis.__mcpTyped ? globalThis.__mcpTyped.sum() : null"
# A new document has no count: the field is gone, and with it the focus that was asked for.
_GONE_JS = "!globalThis.__mcpTyped || globalThis.__mcpTyped.gone()"


async def _read(tab: Any, js: str) -> Any:
    from . import server as _srv      # at call time: tests patch server.evaluate_isolated
    return await asyncio.wait_for(_srv.evaluate_isolated(tab, js, allow_page_world=False), timeout=2.0)


async def arm(tab: Any, require: Optional[str] = None) -> Optional[dict]:
    """Start counting: {"held", "on"}, or None when the page cannot be read that way. With `require` the reason is
    raised instead (a selector that is not valid, no isolated world)."""
    try:
        return json.loads(await _read(tab, f"{_ARM_JS}({json.dumps(require)})"))
    except Exception:
        if require is not None:
            raise
        return None


async def gone(tab: Any, _js: str = "") -> bool:
    return await _read(tab, _GONE_JS) is True


async def read(tab: Any) -> Optional[dict]:
    """The count, which ends with this; None when there is none (another document by now, no isolated world)."""
    with contextlib.suppress(Exception):
        raw = await _read(tab, _SUM_JS)
        return json.loads(raw) if isinstance(raw, str) else None
    return None


def _place(name: str) -> str:
    return name or "no field (nothing had the focus)"


def told(seen: Optional[dict], sent: int) -> tuple[str, bool]:
    """(where the keys went, whether some reached no field of the page), or ("", False) when all went to one field.

    Keys the page did not hear are only called gone when the focus is in a frame now: a page can stop an event before
    any other listener sees it, and still take the key."""
    if not seen:
        return "", False
    counts: dict[str, int] = {}
    for name, n in seen["to"]:
        counts[name] = counts.get(name, 0) + n
    in_frame = max(0, sent - sum(counts.values())) if seen["frame"] else 0
    if not in_frame and set(counts) <= {seen["first"]}:
        return "", False
    parts = [f"{n} to {_place(name)}" for name, n in list(counts.items())[:_SHOWN]]
    if len(counts) > _SHOWN:
        parts.append(f"{sum(list(counts.values())[_SHOWN:])} to {len(counts) - _SHOWN} more")
    if in_frame:
        parts.append(f"{in_frame} into {seen['now']}")
    return f"the focus moved while typing: of {sent} keys, {', '.join(parts)}", bool(in_frame or counts.get(""))


def now_reads(seen: dict, field: Optional[dict]) -> str:
    """What the field that has the focus at the end holds, a password as its length."""
    if not seen["now"] or field is None:
        return f"{_place(seen['now'])} has the focus now" if seen["now"] else "nothing has the focus now"
    value = str(field["value"])
    shown = f"{len(value)} chars" if field.get("secret") else repr(value[-80:])
    return f"{seen['now']} has the focus now and reads {shown}"
