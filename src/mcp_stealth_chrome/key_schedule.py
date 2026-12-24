"""Send key events at planned times on a monotonic clock, without waiting for each reply.

A key press sent as "await keyDown, await keyUp, sleep" takes a round trip to Chrome per event, and that
trip varies, so the intervals a page sees are the plan plus an uneven overhead (17 keys a second where
mean_delay=0.02 asked for 50). Here every event is sent at its planned moment and the replies are
collected afterwards. CDP answers in the order it was asked and Chrome handles input events in order, so
the page sees the keys in the planned order. A reply that is an error, or that never comes, is counted
and reported: a key lost this way never reads as typed.
"""
from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

REPLY_TIMEOUT = 8.0   # seconds to wait for the replies still missing after the last event went out
MAX_OUTSTANDING = 48  # events sent without a reply yet; past this the sender waits for one


def split_key_events(params: dict, char_text: Optional[str] = None) -> tuple[dict, dict, dict]:
    """(rawKeyDown without text, char event with text, keyUp): a page then sees keydown earlier than
    beforeinput and input, as a real keyboard does. Not for Shift, Enter, Tab or Backspace, which never
    fire an input event. The char event carries only the character, no code or virtual key, as Chrome
    does for a lone char event."""
    down, up = key_events({**{k: v for k, v in params.items() if k != "text"}, "text": None})
    text = char_text if char_text is not None else params.get("text", "")
    mid = {"type_": "char", "key": text, "code": "", "windows_virtual_key_code": 0,
           "text": text, "unmodified_text": text, "modifiers": 0, "commands": None}
    return down, mid, up


def key_events(params: dict) -> tuple[dict, dict]:
    """(keyDown kwargs, keyUp kwargs) for Input.dispatchKeyEvent from key_event_params().

    The text goes on the down event so the key acts on the page. On macOS select-all is an editor
    command, not something Ctrl/Cmd+A does by itself.
    """
    fields = {k: v for k, v in params.items() if k != "text"}
    text = params.get("text")
    commands = None
    if (sys.platform == "darwin" and str(params.get("key", "")).lower() == "a"
            and params.get("modifiers", 0) & 6):
        commands = ["selectAll"]
    down = {"type_": "keyDown" if text else "rawKeyDown", "text": text, "unmodified_text": text,
            "commands": commands, **fields}
    up = {"type_": "keyUp", **fields}
    return down, up


@dataclass
class Step:
    """One key press: keyDown at `down`, keyUp at `up` (None for a lone char event).

    kind "shift" is a Shift press around typed keys: it counts as no typed character and never marks
    where the field is clean.
    """
    label: str
    down: float
    up: Optional[float]
    down_kwargs: dict
    up_kwargs: Optional[dict]
    clean: bool = True
    typed: int = 0
    kind: str = "text"
    mid: Optional[float] = None
    mid_kwargs: Optional[dict] = None


@dataclass
class Outcome:
    steps_planned: int = 0
    steps_sent: int = 0
    events_sent: int = 0
    events_ok: int = 0
    errors: list = field(default_factory=list)   # [(label, message)]
    lost: list = field(default_factory=list)      # labels of events with no reply
    late_ms: list = field(default_factory=list)   # actual minus planned send time, per event
    stopped: bool = False
    typed: int = 0                                # characters in the field when it ended (clean steps)
    typos: int = 0
    seconds: float = 0.0                          # first event sent to last event sent
    keydowns: int = 0                             # keys a page hears as a character, Enter or Tab (typing_focus)
    first_error: Optional[str] = None

    @property
    def failed(self) -> int:
        return len(self.errors) + len(self.lost)

    def late_p95_ms(self) -> float:
        if not self.late_ms:
            return 0.0
        ordered = sorted(self.late_ms)
        return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


async def run(tab: Any, steps: list, send: Callable[[Any, dict], Awaitable[Any]],
              *, stop: Optional[Callable[[], bool]] = None,
              before_key: Optional[Callable[[], Awaitable[None]]] = None,
              clock: Callable[[], float] = time.monotonic) -> Outcome:
    """Send `steps` at their planned times; return what was sent and what came back.

    `send(tab, kwargs)` starts one Input.dispatchKeyEvent and returns its awaitable result.
    `stop()` is asked before each keyDown; when it says True the run ends at the next step boundary
    where the field is clean (no typo waiting to be deleted), after the keyUp of every key already down.
    `before_key()` runs before each keyDown and may raise (the person took the browser): keys down
    are let go, the replies are collected, and the exception goes on.
    """
    out = Outcome(steps_planned=sum(1 for st in steps if st.kind != "shift"))
    events: list = []  # (time, order, step index, "down" | "mid" | "up")
    for i, step in enumerate(steps):
        events.append((step.down, 3 * i, i, "down"))
        if step.mid is not None:
            events.append((step.mid, 3 * i + 1, i, "mid"))
        if step.up is not None:
            events.append((step.up, 3 * i + 2, i, "up"))
    events.sort(key=lambda e: (e[0], e[1]))
    pending: list = []     # (label, future)
    downed: set = set()
    upped: set = set()
    t0 = clock()
    first_sent: Optional[float] = None
    last_sent = 0.0
    raised: Optional[BaseException] = None
    halting = False        # no new key goes down; the keys that are down still come up
    clean_now = True       # the field holds no typo, as of the last typed key that went down

    def fire(label: str, kwargs: dict, planned: float) -> None:
        nonlocal first_sent, last_sent
        now = clock() - t0
        fut = asyncio.ensure_future(send(tab, kwargs))
        pending.append((label, fut))
        out.events_sent += 1
        out.late_ms.append(max(0.0, (now - planned) * 1000.0))
        if first_sent is None:
            first_sent = now
        last_sent = now

    def sweep() -> None:
        """Settle replies already in; a failed one halts the run."""
        nonlocal halting
        keep = []
        for label, fut in pending:
            if fut.done():
                _settle(out, label, fut)
                if fut.cancelled() or fut.exception() is not None:
                    halting = True
            else:
                keep.append((label, fut))
        pending[:] = keep

    try:
        for at, _order, i, what in events:
            step = steps[i]
            if what in ("mid", "up") and i not in downed:
                continue
            if what == "down" and halting:
                continue
            delay = at - (clock() - t0)
            if delay > 0:
                await asyncio.sleep(delay)
            if what == "down":
                sweep()
                if halting:
                    continue
                if stop is not None and stop() and clean_now:
                    out.stopped = True
                    halting = True
                    continue
            if what == "down":
                if before_key is not None:
                    try:
                        await before_key()
                    except BaseException as exc:
                        raised = exc
                        halting = True
                        continue
                downed.add(i)
                if step.kind != "shift":
                    out.steps_sent += 1
                    clean_now = step.clean
                if step.kind == "typo":
                    out.typos += 1
                if step.kind != "shift" and step.label != "Backspace" and step.down_kwargs.get("type_") != "char":
                    out.keydowns += 1
                fire(f"{step.label} down", step.down_kwargs, at)
                if step.up is None and step.mid is None:
                    upped.add(i)
            elif what == "mid":
                fire(f"{step.label} input", step.mid_kwargs or {}, at)
            else:
                upped.add(i)
                fire(f"{step.label} up", step.up_kwargs or {}, at)
            sweep()
            while len(pending) >= MAX_OUTSTANDING:
                await asyncio.wait([f for _l, f in pending], return_when=asyncio.FIRST_COMPLETED)
                sweep()
        # a halted run lets go of every key still down, at once
        for i in sorted(downed - upped):
            if steps[i].up_kwargs is not None:
                fire(f"{steps[i].label} up", steps[i].up_kwargs, steps[i].up or 0.0)
    finally:
        futures = [f for _l, f in pending]
        if futures:
            await asyncio.wait(futures, timeout=REPLY_TIMEOUT)
        for label, fut in pending:
            if fut.done():
                _settle(out, label, fut)
            else:
                fut.cancel()
                out.lost.append(label)
        pending.clear()
    out.seconds = last_sent - (first_sent or 0.0)
    done = [s for k, s in enumerate(steps) if k in downed and s.kind != "shift"]
    clean = [s for s in done if s.clean]
    out.typed = clean[-1].typed if clean else 0
    if out.errors:
        out.first_error = f"{out.errors[0][0]}: {out.errors[0][1]}"
    if raised is not None:
        raise raised
    return out


def _settle(out: Outcome, label: str, fut: "asyncio.Future") -> None:
    if fut.cancelled():
        out.errors.append((label, "cancelled"))
    elif fut.exception() is not None:
        out.errors.append((label, str(fut.exception()) or type(fut.exception()).__name__))
    else:
        out.events_ok += 1
