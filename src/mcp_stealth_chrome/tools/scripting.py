"""JavaScript tools: evaluate, wait_for_function and inject_init_script, and the helper that turns a
page value into text.

Moved out of server.py. _js_exception_text stays there because _eval_checked and paste_text use it;
this module reaches it as _srv._js_exception_text at call time, so a test that patches
server.<name> still reaches the code.
"""

import asyncio
import contextlib
import json
import re
import time
from typing import Any, Optional

from nodriver.cdp import runtime as cdp_runtime

from .. import _app, scroll_track
from .. import server as _srv
from .._app import mcp
from ..helpers import err, ok, parse_json, select_tab
from ..state import BrowserState
from ..top_level_await import AWAIT_HINT, evaluate_repl, is_await_syntax_error, redeclared_hint


_SCROLLS = re.compile(r"scroll(To|By|IntoView\w*)?\s*\(|scroll(Top|Left)\s*[-+]?=[^=]")


def _remote_value_text(remote: Any) -> str:
    """The result of Runtime.evaluate as text. JSON for anything JSON can say."""
    value = getattr(remote, "value", None)
    if value is not None:
        return value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
    if getattr(remote, "unserializable_value", None) is not None:  # NaN, Infinity, 5n
        return str(remote.unserializable_value)
    kind = str(getattr(getattr(remote, "type_", None), "value", getattr(remote, "type_", "")))
    if kind == "undefined":
        return "undefined"
    if getattr(remote, "subtype", None) == "null" or kind in ("", "object") and not remote.description:
        return "null"
    return str(remote.description)  # a function or symbol has a description, not a value


# 1,234 of the evaluate calls in one person's sessions pressed something by script, 4 of them after a refused click:
# a habit, not a way out. Said only where there is no value a caller could parse, and never to a workflow step.
_PRESSES = re.compile(r"\.click\(\s*\)|new (?:Mouse|Pointer)Event\(")
PRESS_HINT = (" [this pressed by script: the event is untrusted (isTrusted=false), and whether the page reacted was not "
              "checked. click(selector=...) or click_text(...) presses for real and says what changed]")


def _called_directly(expression: str) -> bool:
    given = _app.CALL_ARGUMENTS.get()
    return isinstance(given, dict) and given.get("expression") == expression


@mcp.tool()
async def evaluate(
    expression: str,
    await_promise: bool = True,
    timeout_ms: int = 30000,
    survive_navigation: bool = False,
    tab: Optional[int] = None,
    allow_on_masked_page: bool = False,
) -> str:
    """Run JavaScript in the page and return the last expression's value. Top-level await works.
    To press something use click or click_text: a script's .click() is untrusted, which a site can see, and unchecked.

    expression. await_promise: await a returned promise. tab: tab index without switching.
    timeout_ms: 1-600000 (default 30000); on timeout the script keeps running in the page. A client may stop
    waiting sooner (some over about 120 s): for a long job, start it and poll.
    survive_navigation: retry once after a navigation interrupts; only for idempotent code.
    A repeated top-level let/const/class fails ("already declared"): wrap in (async () => {...})().
    allow_on_masked_page: a masked page refuses evaluate; True runs it unchecked.

    More: tool_help("evaluate")
    """
    if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or not 1 <= timeout_ms <= 600_000:
        return err("timeout_ms must be an integer between 1 and 600000")
    page = None
    try:
        page = select_tab(tab)
        with contextlib.suppress(Exception):
            await _srv._watch_dialogs(page)
        attempts = 2 if survive_navigation else 1
        for attempt in range(attempts):
            try:
                # Not Tab.evaluate: it also asks for deep serialization, and then Chrome
                # leaves `value` empty for any object or array, which read as null.
                remote, thrown = await _srv._wait(
                    page.send(cdp_runtime.evaluate(
                        expression=expression, user_gesture=True, await_promise=await_promise,
                        return_by_value=True, allow_unsafe_eval_blocked_by_csp=True,
                    )),
                    timeout=timeout_ms / 1000,
                    what="evaluate",
                )
                if thrown and is_await_syntax_error(thrown):
                    # Refused at compile time, so nothing ran and running it again repeats nothing.
                    remote, thrown = await _srv._wait(
                        evaluate_repl(page, expression, await_promise=await_promise),
                        timeout=timeout_ms / 1000, what="evaluate")
                    if thrown and is_await_syntax_error(thrown):
                        return err(f"JavaScript threw: {_srv._js_exception_text(thrown)}. {AWAIT_HINT}")
                if thrown:
                    said = _srv._js_exception_text(thrown)
                    return err(f"JavaScript threw: {said}{redeclared_hint(said)}")
                if _SCROLLS.search(expression):
                    # Measured here like scroll does, so a page that goes on scrolling is named by the next click.
                    await scroll_track.note(page, "evaluate")
                said = _remote_value_text(remote)
                if said in ("null", "undefined", "") and _PRESSES.search(expression) and _called_directly(expression):
                    said += PRESS_HINT
                return ok(said)
            except RuntimeError as exc:
                message = str(exc).lower()
                interrupted = "interrupted by target navigation" in message
                if not interrupted or attempt + 1 >= attempts:
                    raise
                await _srv._wait(
                    page.evaluate("document.readyState === 'complete' || document.readyState === 'interactive'", return_by_value=True),
                    timeout=min(timeout_ms / 1000, 30),
                    what="navigation recovery",
                )
        return err("evaluate did not produce a result")
    except TimeoutError as e:
        return err(
            f"{e} The server waited the {timeout_ms} ms asked for (timeout_ms accepts up to 600000). The script "
            "was not cancelled and may still be running in the page. For a longer job, start it in the page, "
            "keep the result in a window variable and poll with a short evaluate or wait_for_function."
            + (_srv._dialog_note(page) if page is not None else ""))
    except Exception as e:
        return err(str(e) + (_srv._dialog_note(page) if page is not None else ""))


@mcp.tool()
async def wait_for_function(
    expression: str,
    timeout_ms: int = 120000,
    poll_ms: int = 500,
    then_key: Optional[str] = None,
    press_value: bool = False,
    tab: Optional[int] = None,
    allow_on_masked_page: bool = False,
) -> str:
    """Poll a JavaScript predicate until truthy and return its value. await works; statements need
    (async () => {...})().

    expression. timeout_ms. poll_ms: default 500 (20-50 for games). tab: tab index.
    then_key: press this key (real events) the moment it holds, with no round trip; the page is then checked
    every frame, whatever poll_ms says.
    press_value: the value is the keys to press, read ahead from the page: a list of {key, in_ms, hold_ms?},
    in_ms from the moment the page returned it. Up to 200 keys within 60 s; the result says how late each was.
    allow_on_masked_page: a masked page refuses this unless True.

    More: tool_help("wait_for_function")
    """
    if (isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int)
            or not 1 <= timeout_ms <= 600_000):
        return err("timeout_ms must be an integer between 1 and 600000")
    if (isinstance(poll_ms, bool) or not isinstance(poll_ms, int)
            or not 10 <= poll_ms <= 60_000):
        return err("poll_ms must be an integer between 10 and 60000")
    if then_key and press_value:
        return err("wait_for_function: give then_key or press_value, not both; nothing was waited for")
    if then_key or press_value:
        from .. import timed_keys
        try:
            return await timed_keys.wait_and_press(select_tab(tab), expression, timeout_ms / 1000, then_key)
        except Exception as e:
            return err(f"wait_for_function: {_srv._exc_text(e)}")
    try:
        page = select_tab(tab)
        deadline = time.monotonic() + timeout_ms / 1000
        wrapped = ("(async () => { const value = await (" + expression + "); "
                   "return JSON.stringify({truthy: Boolean(value), value: value ?? null}); })()")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return err(f"wait_for_function timed out after {timeout_ms}ms")
            try:
                raw = await _srv._wait(
                    page.evaluate(wrapped, await_promise=True, return_by_value=True),
                    timeout=min(remaining, max(0.1, poll_ms / 1000)),
                    what="wait_for_function",
                )
            except TimeoutError:
                continue
            if isinstance(raw, cdp_runtime.ExceptionDetails):
                text = _srv._js_exception_text(raw)
                hint = (" The expression is one JavaScript expression, so statements do not parse: wrap them "
                        "as (async () => { ...; return value; })()" if "SyntaxError" in text else "")
                return err(f"wait_for_function: the predicate threw: {text}{hint}")
            raw = raw.value if hasattr(raw, "value") and not isinstance(raw, (str, dict)) else raw
            state = parse_json(raw)
            if not isinstance(state, dict):
                return err("wait_for_function predicate returned an unserializable value")
            if state.get("truthy"):
                value = state.get("value")
                return ok(json.dumps(value, indent=2, default=str) if isinstance(value, (dict, list)) else str(value))
            await asyncio.sleep(min(poll_ms / 1000, max(0, deadline - time.monotonic())))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def inject_init_script(script: str, allow_on_masked_page: bool = False) -> str:
    """Register a script that runs before page scripts on every navigation of
    the CURRENT tab. Scope is the active tab/target only — it is NOT auto-applied
    to other open tabs or to tabs opened later; re-run per tab if needed.

    allow_on_masked_page: a page the person masked (see page_mask) refuses this tool, since a script can read what
        the masks hide. True runs it anyway, and the result says it is unchecked.
    """
    try:
        tab = BrowserState.active_tab()
        from nodriver.cdp import page as cdp_page
        # Without the Page domain the script registers and then never runs.
        await tab.send(cdp_page.enable())
        await tab.send(cdp_page.add_script_to_evaluate_on_new_document(source=script))
        return ok("init script registered")
    except Exception as e:
        return err(str(e))
