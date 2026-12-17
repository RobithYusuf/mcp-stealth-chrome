"""Top-level `await` for the tools that run caller JavaScript (evaluate, frame_evaluate).

Chrome's `Runtime.evaluate` has `replMode`, which is what the DevTools console uses for top-level await and
for the value of the last expression. Measured on Chrome 158 (see docs/agents/chrome-cdp-nodriver-facts.md),
it also changes things a caller relies on: a promise as the last expression is no longer awaited by
`awaitPromise`, `let`/`const`/`class` of a name an earlier plain evaluation declared is refused, and a thenable
comes back as an empty object. So it is never the default. A plain evaluation runs first, exactly as before.
Only when Chrome refuses it at compile time with the top-level await SyntaxError, which means nothing ran, the
same text runs again with replMode. A retry can therefore not repeat a side effect.
"""
from __future__ import annotations

import contextlib
from typing import Any, Optional

from nodriver.cdp import runtime as cdp_runtime

AWAIT_HINT = (
    "top-level await is run in Chrome's REPL mode: `let` and `const` of a name an earlier evaluate declared "
    "outside that mode are refused, and the value is the last expression. To avoid either, wrap the code: "
    "(async () => { ...; return value; })()"
)


REDECLARED_HINT = (
    "Chrome keeps a top-level `let`, `const` or `class` for the whole page, so the same name cannot be declared "
    "again by a later evaluate. Wrap the code as (async () => { ...; return value; })(), put it in a block "
    "{ ... }, or use another name."
)


def redeclared_hint(text: str) -> str:
    """The one line that says how to avoid "Identifier 'x' has already been declared", else ""."""
    return f" {REDECLARED_HINT}" if "has already been declared" in text else ""


def is_await_syntax_error(details: Any) -> bool:
    """True when Chrome refused the text only because it has `await` outside an async function."""
    if details is None:
        return False
    thrown = getattr(details, "exception", None)
    text = str(getattr(thrown, "description", None) or getattr(thrown, "value", None)
               or getattr(details, "text", "") or "")
    return "SyntaxError" in text and "await is only valid" in text


async def evaluate_repl(conn: Any, expression: str, *, await_promise: bool = True,
                        context_id: Optional[int] = None, user_gesture: bool = True,
                        allow_unsafe_eval_blocked_by_csp: bool = True):
    """Run `expression` in replMode on `conn` (a tab or connection); returns (remote, exception_details)
    with the value serialized by value, as the plain path returns it."""
    group = "mcp-stealth-repl"
    kwargs: dict[str, Any] = dict(
        expression=expression, user_gesture=user_gesture, await_promise=await_promise,
        return_by_value=False, repl_mode=True, object_group=group,
        allow_unsafe_eval_blocked_by_csp=allow_unsafe_eval_blocked_by_csp,
    )
    if context_id is not None:
        kwargs["context_id"] = cdp_runtime.ExecutionContextId(context_id)
    try:
        remote, thrown = await conn.send(cdp_runtime.evaluate(**kwargs))
        if thrown is not None:
            return remote, thrown
        oid = getattr(remote, "object_id", None)
        if oid is None:  # a primitive: Chrome sends its value as it is
            return remote, None
        # A last expression that is a promise (`await a; fetch(b)`) is not awaited by replMode.
        if getattr(remote, "subtype", None) == "promise" and await_promise:
            settled, thrown = await conn.send(cdp_runtime.await_promise(
                promise_object_id=oid, return_by_value=True))
            return settled, thrown
        try:
            by_value, thrown = await conn.send(cdp_runtime.call_function_on(
                "function() { return this; }", object_id=oid, return_by_value=True))
            if thrown is None and by_value is not None:
                return by_value, None
        except Exception:
            pass
        return remote, None  # not serializable (a DOM node, a function): its description
    finally:
        with contextlib.suppress(Exception):
            await conn.send(cdp_runtime.release_object_group(group))
