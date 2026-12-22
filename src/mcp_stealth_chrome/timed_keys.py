"""wait_for_function(then_key=, press_value=): keys sent when a page condition holds, with no round trip.

The page checks the condition itself, every frame, and says when it held on its own clock (Date.now(), the same
clock as this machine's). A key for "now" goes out as soon as that answer arrives; keys read ahead (a rhythm game's
chart) go out at their times, however long the answer took. Waiting with one tool and pressing with the next cost
20 to 489 ms between the two on a busy computer.
"""
from __future__ import annotations

import asyncio
import json
import math
import statistics
import time
from typing import Any, Optional

from . import held_input, presence
from . import server as _srv
from .helpers import err, ok
from .identity import key_event_params

MAX_KEYS = 200
MAX_AHEAD_MS = 60_000
MAX_HOLD_MS = 10_000
LATE_MS = 25.0
MAX_ROWS = 20

# The loop runs in the page: a frame where it draws, a timer where it does not (a hidden tab gets no frames).
_WAIT_JS = """(async () => {
  const until = Date.now() + %d;
  const next = () => new Promise(done => { const t = setTimeout(done, 50);
    requestAnimationFrame(() => { clearTimeout(t); done(); }); });
  for (;;) {
    const value = await (%s
    );
    if (value) return JSON.stringify({at: Date.now(), value});
    if (Date.now() >= until) return JSON.stringify({timeout: true});
    await next();
  }
})()"""


def plan(value: Any) -> list[tuple[float, str, dict, Optional[float]]]:
    """The checked (in_ms, key name, events, hold_ms) of a press_value, soonest first. ValueError names what is wrong."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"press_value needs a non-empty list of {{key, in_ms}}, and the page returned "
                         f"{json.dumps(value)[:120]}")
    if len(value) > MAX_KEYS:
        raise ValueError(f"{len(value)} keys were returned, more than the {MAX_KEYS} one call presses")

    def number(item: dict, name: str, default: Any, most: float, i: int) -> Any:
        got = item.get(name, default)
        if got is None and default is None:
            return None
        if isinstance(got, bool) or not isinstance(got, (int, float)) or not math.isfinite(got) or not 0 <= got <= most:
            raise ValueError(f"key {i}: {name} must be a number from 0 to {most}, got {got!r}")
        return float(got)

    out = []
    for i, item in enumerate(value):
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"]:
            raise ValueError(f"key {i} must be {{key, in_ms, hold_ms?}}, got {json.dumps(item)[:120]}")
        unknown = sorted(set(item) - {"key", "in_ms", "hold_ms"})
        if unknown:
            raise ValueError(f"key {i} has unknown fields {unknown}; it takes key, in_ms and hold_ms")
        out.append((number(item, "in_ms", 0, MAX_AHEAD_MS, i), item["key"], key_event_params(item["key"]),
                    number(item, "hold_ms", None, MAX_HOLD_MS, i)))
    return sorted(out, key=lambda k: k[0])


async def _wait_for(tab: Any, expression: str, timeout_s: float) -> tuple[Optional[dict], str]:
    """({at, value}, "") once the condition held, or (None, why)."""
    from nodriver.cdp import runtime as cdp_runtime
    remote, thrown = await _srv._wait(tab.send(cdp_runtime.evaluate(
        expression=_WAIT_JS % (round(timeout_s * 1000), expression), user_gesture=True, await_promise=True,
        return_by_value=True, allow_unsafe_eval_blocked_by_csp=True)), timeout=timeout_s + 5, what="wait_for_function")
    if thrown:
        return None, f"the predicate threw: {_srv._js_exception_text(thrown)}"
    got = json.loads(remote.value)
    if got.get("timeout"):
        return None, f"timed out after {round(timeout_s * 1000)}ms"
    return got, ""


async def wait_and_press(tab: Any, expression: str, timeout_s: float, then_key: Optional[str]) -> str:
    events = key_event_params(then_key) if then_key else None      # refused before anything is waited for
    await presence.before_input(tab)
    got, why = await _wait_for(tab, expression, timeout_s)
    if got is None:
        return err(f"wait_for_function: {why}; no key was sent")
    if events is not None:
        assert then_key is not None
        keys: list = [(0.0, then_key, events, None)]
    else:
        try:
            keys = plan(got["value"])
        except ValueError as e:
            return err(f"wait_for_function: {e}. No key was sent")
    rows: list[dict] = [{"key": name, "in_ms": in_ms} for in_ms, name, _p, _h in keys]
    began = got["at"] / 1000

    async def press(row: dict, in_ms: float, params: dict, hold: Optional[float]) -> None:
        await asyncio.sleep(max(0.0, began + in_ms / 1000 - time.time()))
        if presence.person_holds(getattr(tab, "browser", None)):
            row["sent"] = False
            return
        params = held_input.with_modifiers(tab, params)
        if held_input.has_key(tab, params):
            row.update(sent=False, reason="this key was already held down")
            return
        row["late_ms"] = round((time.time() - began) * 1000 - in_ms, 1)
        if hold is None:
            await _srv._dispatch_key(tab, params)
        elif await held_input.hold_key(tab, params, repeat=False):
            try:
                await asyncio.sleep(hold / 1000)
            finally:
                await asyncio.shield(held_input.release_key(tab, params))
        row["sent"] = True

    async def all_of_them() -> None:
        # Side by side: a held key must not delay the next one. One that fails does not take the others with it.
        done = await asyncio.gather(*(press(row, in_ms, params, hold) for row, (in_ms, _n, params, hold)
                                      in zip(rows, keys)), return_exceptions=True)
        for row, result in zip(rows, done):
            if isinstance(result, BaseException):
                row.update(sent=False, reason=_srv._exc_text(result))

    sending = asyncio.ensure_future(all_of_them())
    try:
        # Not _dispatch_input: its limit is for one gesture, and a chart read ahead may take a minute.
        while not sending.done():
            await asyncio.wait({sending}, timeout=0.1)
            if _srv._dialog_note(tab):
                break
    finally:
        if not sending.done():
            sending.cancel()
            await asyncio.wait({sending}, timeout=2)
    sent = [row for row in rows if row.get("sent")]
    body: dict[str, Any] = {"pressed": len(sent), "effect_checked": False}
    for row in rows:
        row.setdefault("sent", False)
    if events is None:
        # A chart of 192 keys listed whole was a reply of many thousand characters that said "on time" 191 times.
        told = rows if len(rows) <= MAX_ROWS else [r for r in rows if not r["sent"] or r["late_ms"] > LATE_MS]
        body["keys"] = told[:MAX_ROWS]
        if len(body["keys"]) < len(rows):
            body["keys_note"] = (f"{len(body['keys'])} of {len(rows)} listed: only keys that were late or not sent, "
                                 f"the first {MAX_ROWS} at most")
        if sent:
            body["median_late_ms"] = round(statistics.median(row["late_ms"] for row in sent), 1)
    else:
        body.update(key=then_key, sent_ms_after_true=rows[0].get("late_ms"), value=got["value"])
    late = [row for row in sent if row["late_ms"] > LATE_MS]
    if late:
        body["late"] = f"{len(late)} of {len(sent)} went out more than {LATE_MS:g} ms late, the worst " \
                       f"{max(row['late_ms'] for row in late):g} ms"
    if len(sent) < len(rows):
        why = ("a dialog opened" if _srv._dialog_note(tab) else "the person took over this browser"
               if presence.person_holds(getattr(tab, "browser", None)) else "see keys")
        reason = rows[0].get("reason") if events is not None else None
        return err(f"wait_for_function: the condition held, and {len(rows) - len(sent)} of {len(rows)} keys were NOT "
                   f"sent ({reason or why}){_srv._dialog_note(tab)}. {json.dumps(body, default=str)}")
    return held_input.suffix(tab, ok(json.dumps(body, default=str)))
