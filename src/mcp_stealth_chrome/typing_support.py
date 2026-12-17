"""What type_text does around the keys: the stop_when condition, reading the field, the settle check.

The key timing is in typing_rhythm.py and key_schedule.py. This file reaches server.py as `_srv.<name>`
at call time, like the tools modules (tests patch names on `server`).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
from typing import Any, Optional

STOP_CHECK_SECONDS = 0.1   # how often stop_when is asked while keys go out
_KINDS = ("text", "selector", "js")


def parse_stop_when(spec: str) -> tuple[str, str]:
    """("text" | "selector" | "js", argument) from "text:Time is up", "selector:#result", "js:window.done".

    ValueError says what is wrong.
    """
    if not isinstance(spec, str) or ":" not in spec:
        raise ValueError(f"stop_when must start with text:, selector: or js: (got {spec!r})")
    kind, _, arg = spec.partition(":")
    kind = kind.strip().lower()
    if kind not in _KINDS or not arg.strip():
        raise ValueError(f"stop_when must start with text:, selector: or js: and name something (got {spec!r})")
    return kind, arg


def condition_js(kind: str, arg: str) -> str:
    quoted = json.dumps(arg)
    if kind == "text":
        return f"(() => {{ const b = document.body; return !!b && b.innerText.includes({quoted}); }})()"
    if kind == "selector":
        return f"(() => !!document.querySelector({quoted}))()"
    return f"(() => {{ return !!({arg}); }})()"


def _unwrap(raw: Any) -> Any:
    return raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw


async def evaluate_bool(tab, js: str) -> bool:
    """The condition's truth in the page's own world. A script error raises: it is not "false"."""
    from nodriver.cdp import runtime as cdp_runtime
    from . import server as _srv
    remote, exc = await _srv._wait(tab.send(cdp_runtime.evaluate(expression=js, return_by_value=True)),
                                   timeout=3.0, what="stop_when check")
    if exc is not None:
        raise RuntimeError(_srv._js_exception_text(exc))
    return getattr(remote, "value", None) is True


class StopWatcher:
    """Asks the page whether stop_when holds, every 100 ms, beside the key schedule.

    The schedule only reads `.holds` (a flag), so a slow answer never delays a key. A check that fails
    after typing started (the page navigated) is counted in `errors`; the schedule goes on.
    """

    def __init__(self, tab, js: str, interval: float = STOP_CHECK_SECONDS):
        self.tab, self.js, self.interval = tab, js, interval
        self.holds = False
        self.checks = 0
        self.errors = 0
        self.last_error = ""
        self._task: Optional[asyncio.Task] = None

    def __call__(self) -> bool:
        return self.holds

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._loop())

    async def _loop(self) -> None:
        while not self.holds:
            await asyncio.sleep(self.interval)
            try:
                self.holds = await evaluate_bool(self.tab, self.js)
                self.checks += 1
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.errors += 1
                self.last_error = str(e)

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task


FOCUSED_VALUE_JS = """
(() => {
  let a = document.activeElement;
  while (a && a.shadowRoot && a.shadowRoot.activeElement) a = a.shadowRoot.activeElement;
  if (!a) return null;
  const v = a.isContentEditable ? a.innerText : (typeof a.value === 'string' ? a.value : null);
  if (v === null) return null;
  return JSON.stringify({value: v, secret: a.type === 'password'});
})()
"""


async def read_field(tab) -> Optional[dict]:
    """{"value", "secret"} of the focused field, or None when it cannot be read."""
    from . import server as _srv
    try:
        raw = await _srv._wait(tab.evaluate(FOCUSED_VALUE_JS, return_by_value=True), timeout=3.0,
                               what="field read")
        raw = _unwrap(raw)
        return json.loads(raw) if isinstance(raw, str) else None
    except Exception:
        return None


def _norm(s: str) -> str:
    return re.sub(r"\n+", "\n", s.replace("\r\n", "\n").replace("\r", "\n"))


def compare_field(before: Optional[dict], after: Optional[dict], expected: str) -> str:
    """The field's state in words, and how it relates to what was typed.

    Returns "matches", "contains", "formatted" or "differs" as the first word, then the rest. A
    difference after every key was delivered is the page's doing, not an error: lost keys raise earlier.
    """
    if after is None:
        return "unread: the field could not be read back, so what it holds is not verified"
    value, secret = _norm(after["value"]), bool(after.get("secret"))
    wanted = _norm(expected)
    start = _norm(before["value"]) if before is not None else ""
    shown = f"{len(value)} chars" if secret else repr(value[-80:] if len(value) > 80 else value)
    if value == start + wanted or (not start and value.strip() == wanted.strip()):
        return f"matches: the field reads {shown}, as sent"
    if start and wanted and wanted in value:
        return f"contains: the field reads {shown}; it held text before, and what was typed is in it"
    from . import server as _srv
    if _srv._FORMAT_SEPARATORS.sub("", value) == _srv._FORMAT_SEPARATORS.sub("", start + wanted) != "":
        return f"formatted: the page reformatted it, the field reads {shown}"
    if value == "":
        what = "it is empty"
    elif wanted.endswith(value):
        what = f"it holds the last {len(value)} characters typed"
    else:
        what = f"it reads {shown}, not the {len(wanted)} characters sent"
    return (f"differs: the page changed the field while typing ({what}). Every key was delivered and "
            f"acknowledged, so this is the page's doing (a field cleared on each word, a mask), not a lost key")


FRAME_SECONDS = 1 / 60


async def settle_note(tab, fast: bool = False) -> str:
    """Whether the page stopped changing after the last key, with the click path's page fingerprint.

    Reads the fingerprint (_page_sig), waits _VERIFY_SETTLE, reads again, and judges the pair with
    _click_change; up to four rounds. A page that keeps changing (an animation, a live feed) says so.

    fast=True (the unhumanized path, which must not get slower) takes two readings one frame apart and
    waits no longer: it says what those two showed, and that nothing longer was waited for.
    """
    from . import server as _srv
    import time
    started = time.monotonic()
    prev = await _srv._page_sig(tab)
    if not prev:
        return "page settle not checked: the page could not be read (a dialog or a navigation)"
    if fast:
        await asyncio.sleep(FRAME_SECONDS)
        cur = await _srv._page_sig(tab)
        if not cur:
            return "page settle not checked: the page could not be read (a dialog or a navigation)"
        if _srv._click_change(prev, cur) is None:
            return "page showed no change over one frame after the last key (fast mode waits no longer)"
        return ("page was still changing one frame after the last key (fast mode waits no longer; "
                "use humanize or wait_for_change to wait it out)")
    for _ in range(4):
        await asyncio.sleep(_srv._VERIFY_SETTLE)
        cur = await _srv._page_sig(tab)
        if not cur:
            return "page settle not checked: the page could not be read (a dialog or a navigation)"
        if _srv._click_change(prev, cur) is None:
            ms = round((time.monotonic() - started) * 1000)
            return f"page settled: two readings of it just after the last key, {ms} ms in all, showed no change"
        prev = cur
    ms = round((time.monotonic() - started) * 1000)
    return f"page still changing: {ms} ms after the last key four readings in a row differed"
