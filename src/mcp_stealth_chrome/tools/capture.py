"""Request interception (CDP Fetch), HAR export and dry_run.

Moved out of server.py unchanged. Fetch.enable pauses every matching request until
something answers it, so every path through the handler ends in exactly one
continue, fail or fulfill, and interception switches itself off on a deadline.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import fnmatch
import json
import sys
import threading
import time
from typing import Any, Literal, Optional, Union

from .. import __version__
from .._app import INTERCEPT_HANDOVER, mcp
from ..helpers import (
    BODY_REVEAL_NOTE, cdp_glob, confined_output_path, err, mask_request_entry, ok, reveal_mode,
    target_key, ts_filename, write_private,
)
from ..request_headers import PAGE_HEADERS_NOTE
from .. import server as _srv
from ..state import EXPORT_DIR, BrowserState, ensure_dirs


# ══════════════════════════════════════════════════════════════════════════
# REQUEST INTERCEPTION (CDP Fetch)
# ══════════════════════════════════════════════════════════════════════════
#
# Fetch.enable pauses EVERY matching request until something answers it, so a
# handler that fails to respond does not raise — it hangs the page with no error
# at all. Two rules follow, and the whole design is built around them:
#   1. every path through the handler ends in exactly one continue/fail/fulfill,
#      including the exception path;
#   2. interception disables itself on a deadline, so a forgotten intercept
#      cannot leave the browser wedged.
_INTERCEPT: dict[str, Any] = {
    "active": False,
    "action": "observe",
    "url_pattern": "*",
    "methods": None,          # None = every method is a target
    "log": [],
    "max_events": 500,
    "handler": None,
    "handler_tab": None,      # where `handler` is installed; outlives `tab` on a failed disable
    "tab": None,
    "watchdog": None,
    "expires_at": 0.0,
    "mock": None,
    "counts": {"seen": 0, "passed": 0, "blocked": 0, "mocked": 0},
}

_MUTATING_METHODS = ("POST", "PUT", "PATCH", "DELETE")
# With block_ads on, intercept_start does not enable a Fetch domain of its own: the blocker owns
# the browser's only one, asks this module's rule (_broker_rule, on the adblock thread) and gives
# each request one answer. The log and counts are then written from that thread, so every read
# and write of them goes through this lock.
_INTERCEPT_LOCK = threading.Lock()
_ADS_NOTE = (" block_ads is on in this browser, so its Fetch session answers for both: a request "
             "it blocks is logged here as 'blocked by block_ads', and stopping interception "
             "leaves ad blocking on.")


# Fetch.RequestPattern.urlPattern as a regex; shared with body saving (helpers.cdp_glob).
_cdp_glob = cdp_glob


def _broker_rule(state: dict, token: object):
    """intercept_start's decision for the blocker to call, on the adblock thread, for each
    request of the intercepted tab. Returns the answer to give instead of letting it through,
    or None; a request block_ads fails is logged as blocked by block_ads and left to it."""
    pattern = _cdp_glob(state.get("url_pattern") or "*")

    def rule(request: dict, ads_kind: Optional[str]):
        with _INTERCEPT_LOCK:
            if not state.get("active") or state.get("broker_token") is not token:
                return None
            url, method = request.get("url") or "", (request.get("method") or "").upper()
            if not pattern.match(url):
                return None
            state["counts"]["seen"] += 1
            targeted = state["methods"] is None or method in state["methods"]
            chosen = state["action"] if targeted else "observe"
            answer = None
            if ads_kind is not None:
                state["counts"]["blocked_by_block_ads"] = state["counts"].get("blocked_by_block_ads", 0) + 1
                outcome = "blocked by block_ads"
            elif chosen == "cancel":
                state["counts"]["blocked"] += 1
                outcome, answer = "blocked", ("Fetch.failRequest", {"errorReason": "Aborted"})
            elif chosen == "mock":
                mock = state["mock"] or {}
                state["counts"]["mocked"] += 1
                outcome = "mocked"
                answer = ("Fetch.fulfillRequest", {
                    "responseCode": int(mock.get("status", 200)),
                    "responseHeaders": [{"name": "Content-Type",
                                         "value": mock.get("content_type", "application/json")}],
                    "body": base64.b64encode((mock.get("body") or "").encode("utf-8")).decode()})
            else:
                state["counts"]["passed"] += 1
                outcome = "passed"
            log = state["log"]
            log.append({"method": method, "url": url, "outcome": outcome, "targeted": targeted,
                        "headers": dict(request.get("headers") or {}),
                        "body": request.get("post_data")})
            if len(log) > state["max_events"]:
                del log[:-state["max_events"]]
            return answer

    return rule


def _intercept_drop_handler() -> None:
    """Take the RequestPaused handler off its tab, or a restart stacks a second one and one
    paused request gets two answers."""
    handler_tab, handler = _INTERCEPT.get("handler_tab"), _INTERCEPT.get("handler")
    if handler_tab is not None and handler is not None:
        from nodriver.cdp import fetch as cdp_fetch
        _srv._drop_handlers(handler_tab, [(cdp_fetch.RequestPaused, handler)])
    _INTERCEPT["handler_tab"] = None
    _INTERCEPT["handler"] = None


# Waits between retries when Fetch.disable failed on the deadline. Nothing else would try again.
_DISABLE_RETRY_DELAYS = (1.0, 2.0, 5.0, 10.0, 30.0)


async def _intercept_disable(reason: str = "stopped") -> Optional[str]:
    """Turn interception off and release the page. Safe to call twice.

    Returns None once it is off, or why Fetch.disable failed. Then Fetch may still be
    pausing requests and only this handler answers them, so the tab and the handler stay
    recorded, `active` stays true, and the handler lets every request through until a
    retry (intercept_stop again, the deadline's retries, or a restart) gets it off.
    Reporting it stopped there left a stop that could never be retried.
    """
    state = _INTERCEPT
    watchdog = state.get("watchdog")
    # On the deadline path this runs INSIDE the watchdog. Cancelling the current task makes
    # the next await raise CancelledError, so the state below was never updated: `active`
    # stayed true with no stop_reason, and other sessions were told it was in use forever.
    if watchdog is not None and not watchdog.done() and watchdog is not asyncio.current_task():
        watchdog.cancel()
    state["watchdog"] = None
    tab = state.get("tab")
    broker = state.get("broker")
    if broker is not None:
        # Interception rode on block_ads's Fetch session: taking the rule off is all there is.
        state["broker"] = None
        await broker.set_interceptor(None, None)
        if state.get("handler") is not None and tab is not None:
            # A hand-over to the blocker whose own Fetch.disable failed left the tab's session on.
            from nodriver.cdp import fetch as cdp_fetch
            with contextlib.suppress(Exception):
                await tab.send(cdp_fetch.disable())
            _intercept_drop_handler()
    elif tab is not None:
        from nodriver.cdp import fetch as cdp_fetch
        try:
            await tab.send(cdp_fetch.disable())
        except Exception as e:
            problem = f"Fetch.disable failed ({type(e).__name__}: {e})"
            state["action"] = "observe"
            state["methods"] = None
            state["disable_error"] = problem
            state["stop_reason"] = (f"{reason} requested, but {problem}: requests may still "
                                    "pause, and the handler now lets every one through")
            return problem
        _intercept_drop_handler()
    with _INTERCEPT_LOCK:
        state["active"] = False
        state["tab"] = None
        state["disable_error"] = None
        state["stop_reason"] = reason
    return None


def _intercept_matches(url: str, pattern: str) -> bool:
    """Glob-ish match used only for reporting; CDP does the real filtering."""
    if not pattern or pattern == "*":
        return True
    return fnmatch.fnmatch(url, pattern) or pattern.strip("*") in url


def _own_handler(state: dict, tab: Any):
    """intercept_start's RequestPaused handler on the tab's own Fetch session. Every path through
    it ends in exactly one continue, fail or fulfill."""
    from nodriver.cdp import fetch as cdp_fetch, network as cdp_network

    async def on_paused(event):
        request_id = getattr(event, "request_id", None)
        if state.get("broker") is not None:
            # The rule rides on the blocker now (a hand-over is under way): this session only
            # lets the request on, so one request is never logged and answered twice.
            with contextlib.suppress(Exception):
                await tab.send(cdp_fetch.continue_request(request_id=request_id))
            return
        responded = False
        try:
            request = event.request
            method = (getattr(request, "method", "") or "").upper()
            url = getattr(request, "url", "") or ""
            state["counts"]["seen"] += 1
            targeted = state["methods"] is None or method in state["methods"]
            chosen = state["action"] if targeted else "observe"

            if chosen == "cancel":
                await tab.send(cdp_fetch.fail_request(
                    request_id=request_id,
                    error_reason=cdp_network.ErrorReason.ABORTED))
                responded = True
                state["counts"]["blocked"] += 1
                outcome = "blocked"
            elif chosen == "mock":
                mock = state["mock"] or {}
                body_b64 = base64.b64encode(
                    (mock.get("body") or "").encode("utf-8")).decode()
                await tab.send(cdp_fetch.fulfill_request(
                    request_id=request_id,
                    response_code=int(mock.get("status", 200)),
                    response_headers=[cdp_fetch.HeaderEntry(
                        name="Content-Type",
                        value=mock.get("content_type", "application/json"))],
                    body=body_b64))
                responded = True
                state["counts"]["mocked"] += 1
                outcome = "mocked"
            else:
                await tab.send(cdp_fetch.continue_request(request_id=request_id))
                responded = True
                state["counts"]["passed"] += 1
                outcome = "passed"

            log = state["log"]
            log.append({
                "method": method,
                "url": url,
                "outcome": outcome,
                "targeted": targeted,
                "headers": dict(getattr(request, "headers", None) or {}),
                "body": getattr(request, "post_data", None),
            })
            if len(log) > state["max_events"]:
                del log[:-state["max_events"]]
        except Exception:
            pass
        finally:
            # The page is blocked until this request is resolved exactly once.
            # Anything that went wrong above must still end in a decision.
            if not responded:
                try:
                    await tab.send(cdp_fetch.continue_request(request_id=request_id))
                except Exception:
                    pass

    return on_paused


def _interception_on_this_browser() -> Optional[Any]:
    """The tab a running intercept_start works on when it is in the current browser, else None."""
    tab = _INTERCEPT.get("tab")
    if not _INTERCEPT.get("active") or tab is None:
        return None
    key = target_key(tab)
    return tab if any(target_key(t) == key for t in BrowserState.tabs) else None


async def _handover_to_blocker(blocker: Any) -> tuple[str, str]:
    """block_ads was just switched on while intercept_start runs on its own Fetch session: the
    rule moves to the blocker's, and the own session is switched off, so one owner answers each
    request from then on. Returns (problem, note); the log and counts carry on."""
    state = _INTERCEPT
    tab = _interception_on_this_browser()
    if tab is None or state.get("broker") is not None:
        return "", ""
    from nodriver.cdp import fetch as cdp_fetch
    token = object()
    with _INTERCEPT_LOCK:
        # From here the own handler only lets requests on; the rule logs and answers them.
        state["broker"], state["broker_token"] = blocker, token
    if not await blocker.set_interceptor(target_key(tab), _broker_rule(state, token)):
        with _INTERCEPT_LOCK:
            state["broker"] = None
        return ("block_ads did not take the rule of the running intercept_start; interception stays "
                "on its own Fetch session and block_ads has its own: call intercept_stop first"), ""
    try:
        await tab.send(cdp_fetch.disable())
    except Exception as e:
        return "", (f" [intercept_start: now answered through block_ads, but its own Fetch session "
                    f"did not switch off ({type(e).__name__}: {e}); it only lets requests on, and "
                    f"intercept_stop retries]")
    _intercept_drop_handler()
    return "", (" [intercept_start: carries on through block_ads's Fetch session, one answer per "
                "request; its log and counts continue]")


async def _handover_to_own(blocker: Any) -> tuple[str, str]:
    """block_ads is about to be switched off while its blocker carries intercept_start's rule:
    interception gets its own Fetch session back, then the rule leaves the blocker. A problem
    means interception could not move and block_ads must stay on."""
    state = _INTERCEPT
    tab = state.get("tab")
    if not state.get("active") or state.get("broker") is not blocker or tab is None:
        return "", ""
    from nodriver.cdp import fetch as cdp_fetch
    handler = _own_handler(state, tab)
    tab.add_handler(cdp_fetch.RequestPaused, handler)  # lets requests on while the rule still answers
    try:
        await tab.send(cdp_fetch.enable(patterns=[
            cdp_fetch.RequestPattern(url_pattern=state.get("url_pattern") or "*")]))
    except Exception as e:
        _srv._drop_handlers(tab, [(cdp_fetch.RequestPaused, handler)])
        return (f"intercept_start rides on block_ads and could not move to its own Fetch session "
                f"({type(e).__name__}: {e}); block_ads was left on. Call intercept_stop first"), ""
    with _INTERCEPT_LOCK:
        state["handler"], state["handler_tab"] = handler, tab
        state["broker"], state["broker_token"] = None, object()
    await blocker.set_interceptor(None, None)
    return "", " [intercept_start: back on its own Fetch session; its log and counts continue]"


INTERCEPT_HANDOVER.update(to_blocker=_handover_to_blocker, to_own=_handover_to_own)


@mcp.tool()
async def intercept_start(
    url_pattern: str = "*",
    action: Literal["observe", "cancel", "mock"] = "observe",
    methods: Optional[str] = None,
    mock_status: int = 200,
    mock_body: str = "",
    mock_content_type: str = "application/json",
    auto_disable_after: float = 180.0,
    max_events: int = 500,
) -> str:
    """See a request, and optionally stop it, BEFORE the server gets it: "what would this button actually
    send?" without sending it. A hand patch of window.fetch misses XHR and anything the page captured before
    your script ran, and cannot stop a request in flight; this works at the CDP layer and sees every request.

    Args:
        url_pattern: CDP glob, e.g. "*/api/*" or "*delete*". "*" matches all.
        action: "observe" lets matching requests through and records them; "cancel" aborts them (the page sees
            a network failure); "mock" answers them locally with mock_status/mock_body.
        methods: comma list to target, e.g. "POST,DELETE"; other methods pass untouched. Omit for all.
        mock_status / mock_body / mock_content_type: the canned response.
        auto_disable_after: seconds before interception turns itself off, since one left on with a dead
            handler wedges the page silently. 0 disables the timer.
        max_events: ring-buffer size for the log.

    Read what was seen with intercept_log(), end it early with intercept_stop(). dry_run() is the preset for
    exploring without mutating.
    """
    try:
        tab = BrowserState.active_tab()
        if _INTERCEPT["active"]:
            holder = _INTERCEPT.get("session")
            if holder not in (None, BrowserState.session_key()):
                return err(
                    f"request interception is in use by another MCP session ({holder}). "
                    "This server runs one interception at a time; wait for it to end."
                )
            old_tab = _INTERCEPT.get("tab")
            problem = await _intercept_disable("restarted")
            # On another tab the old handler is the only thing answering that tab's paused
            # requests: dropping it below left Fetch enabled there with nobody to answer, and
            # the next stop disabled only the new tab and said "stopped". On the same tab the
            # swap is safe: no await separates removing the old handler from adding the new
            # one, so every later pause reaches exactly one of them.
            if problem is not None and old_tab is not None and target_key(old_tab) != target_key(tab):
                return err(
                    f"interception NOT started: the previous one, on another tab, could not be "
                    f"stopped ({problem}). Its handler stays and lets every request there through. "
                    "Call intercept_stop() to retry, or select that tab and start again."
                )

        from nodriver.cdp import fetch as cdp_fetch, network as cdp_network

        wanted: Optional[tuple] = None
        if methods:
            wanted = tuple(m.strip().upper() for m in methods.split(",") if m.strip())
            if not wanted:
                wanted = None

        state = _INTERCEPT
        # Only a browser launched with block_ads has a blocker, and then the module is loaded;
        # without one, interception never imports it.
        adblock_module = sys.modules.get(f"{__package__.rsplit('.', 1)[0]}.adblock")
        ads = adblock_module.blocker_for(BrowserState.browser) if adblock_module else None
        token = object()
        fresh = {
            "active": True,
            "session": BrowserState.session_key(),
            "action": action,
            "url_pattern": url_pattern or "*",
            "methods": wanted,
            "log": [],
            "max_events": max(1, int(max_events)),
            "tab": tab,
            "counts": {"seen": 0, "passed": 0, "blocked": 0, "mocked": 0},
            "mock": {
                "status": int(mock_status),
                "body": mock_body or "",
                "content_type": mock_content_type,
            },
            "stop_reason": None,
            "disable_error": None,
            "broker": None,
            "broker_token": token,
        }
        with _INTERCEPT_LOCK:
            state.update(fresh)

        on_paused = _own_handler(state, tab)

        _intercept_drop_handler()
        if ads is not None:
            # One Fetch owner per request: block_ads already pauses every request of this
            # browser, so this rule rides on its session instead of enabling a second one.
            if not await ads.set_interceptor(target_key(tab), _broker_rule(state, token)):
                raise RuntimeError("block_ads is on in this browser and did not take the rule; "
                                   "server_status says why")
            state["broker"] = ads
        else:
            tab.add_handler(cdp_fetch.RequestPaused, on_paused)
            state["handler"] = on_paused
            state["handler_tab"] = tab
            await tab.send(cdp_fetch.enable(patterns=[
                cdp_fetch.RequestPattern(url_pattern=url_pattern or "*")
            ]))

        if auto_disable_after and auto_disable_after > 0:
            state["expires_at"] = time.time() + float(auto_disable_after)

            async def watchdog():
                try:
                    await asyncio.sleep(float(auto_disable_after))
                    for delay in (*_DISABLE_RETRY_DELAYS, None):
                        if not _INTERCEPT["active"] or _INTERCEPT.get("tab") is not tab:
                            return
                        if await _intercept_disable("auto-disabled on deadline") is None:
                            return
                        if delay is None:
                            return
                        # _intercept_disable cleared the slot; keep this task findable so
                        # intercept_stop or a restart cancels the retries.
                        _INTERCEPT["watchdog"] = asyncio.current_task()
                        await asyncio.sleep(delay)
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass

            state["watchdog"] = asyncio.create_task(watchdog())
        else:
            state["expires_at"] = 0.0

        return ok(json.dumps({
            "active": True,
            "action": action,
            "url_pattern": url_pattern or "*",
            "methods": list(wanted) if wanted else "all",
            "auto_disable_after_s": auto_disable_after or None,
            "note": (
                "Every matching request is paused until this handler answers it. "
                "Call intercept_stop() when done; it also disables itself after "
                "the deadline so a forgotten intercept cannot wedge the page."
            ) + (_ADS_NOTE if ads is not None else ""),
        }, indent=2))
    except Exception as e:
        try:
            # Only what this call set up. active_tab() raising before the owner check,
            # with another session's interception live, used to switch that one off.
            if _INTERCEPT.get("session") == BrowserState.session_key():
                await _intercept_disable("failed to start")
        except Exception:
            pass
        return err(str(e))


@mcp.tool()
async def intercept_log(limit: int = 50, clear: bool = False,
                        reveal_values: Union[bool, Literal["body"]] = False, allow_on_masked_page: bool = False) -> str:
    """Read what interception saw, with its status attached.

    Reports whether interception is still active and why it stopped, because an
    empty log means nothing on its own: it cannot otherwise be told apart from
    "never started" or "the deadline already fired".

    Credential headers, fields and query parameters read "*** (N chars)" because tool
    output lands in the transcript; reveal_values=True returns them. reveal_values="body"
    shows body values under a secret-named parent and keeps credential headers, URL secrets
    and body values whose own key is secret-named hidden. Bodies other than JSON or forms
    cannot be read field by field and pass through.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        reveal = reveal_mode(reveal_values)
    except ValueError as exc:
        return err(f"intercept_log: {exc}; nothing was read")
    state = _INTERCEPT
    holder = state.get("session")
    if holder not in (None, BrowserState.session_key()):
        # The log holds another session's request headers and bodies.
        return err(f"request interception belongs to another MCP session ({holder}).")
    broker = state.get("broker")
    if state["active"] and broker is not None and broker.ended():
        # It rode on block_ads's Fetch session, and that session is gone: nothing is intercepted.
        await _intercept_disable(f"the block_ads session it rode on ended ({broker.end_reason})")
    with _INTERCEPT_LOCK:
        entries = list(state["log"][-max(1, int(limit)):])
        payload = {
            "active": state["active"],
            "action": state["action"],
            "url_pattern": state["url_pattern"],
            "methods": list(state["methods"]) if state["methods"] else "all",
            "counts": dict(state["counts"]),
            "expires_in_s": (round(state["expires_at"] - time.time(), 1)
                             if state["active"] and state["expires_at"] else None),
            "stop_reason": state.get("stop_reason"),
            "disable_error": state.get("disable_error"),
            "returned": len(entries),
        }
        if clear:
            state["log"] = []
    payload["requests"] = (entries if reveal == "all" else
                           [mask_request_entry(e, body_mode=reveal == "body") for e in entries])
    if reveal == "body":
        payload["reveal_values"] = "body"
        payload["reveal_note"] = BODY_REVEAL_NOTE
    if state.get("broker") is not None:
        payload["block_ads"] = _ADS_NOTE.strip()
    if not state["active"]:
        payload["note"] = (
            "NOT intercepting — an empty list here means nothing was watched, "
            "not that the page sent nothing. Call intercept_start() or dry_run()."
        )
    return ok(json.dumps(payload, indent=2, default=str))


@mcp.tool()
async def intercept_stop() -> str:
    """Stop intercepting and let the page make requests normally again."""
    holder = _INTERCEPT.get("session")
    if _INTERCEPT["active"] and holder not in (None, BrowserState.session_key()):
        return err(f"request interception belongs to another MCP session ({holder}).")
    was_active = _INTERCEPT["active"]
    counts = dict(_INTERCEPT["counts"])
    problem = await _intercept_disable("stopped by caller")
    if problem is not None:
        return err(
            f"interception NOT stopped: {problem}. Fetch may still pause requests on that tab; "
            "the handler stays installed and now lets every request through. Call "
            "intercept_stop() again to retry; intercept_log() shows it as still active."
        )
    if not was_active:
        return ok("interception was not active")
    return ok(json.dumps({"stopped": True, "counts": counts}, indent=2))


@mcp.tool()
async def dry_run(
    enable: bool = True,
    url_pattern: str = "*",
    methods: str = "POST,PUT,PATCH,DELETE",
    auto_disable_after: float = 300.0,
) -> str:
    """Explore a logged-in account without changing anything.

    Blocks every mutating request (POST/PUT/PATCH/DELETE by default) and records what would have been sent:
    method, URL, headers, body. GET and HEAD are untouched, so the app stays navigable while nothing can be
    created, edited or deleted. To see which endpoint a delete button calls, click it and read the stopped
    request in intercept_log(). The page shows blocked calls as network errors: the intended signal, not a bug.

    Args:
        enable: False turns dry-run off (same as intercept_stop).
        url_pattern: narrow to one API surface, e.g. "*/api/*".
        methods: which methods to block.
        auto_disable_after: seconds before it lifts itself, so a forgotten dry-run does not silently break later
            work.
    """
    if not enable:
        return await intercept_stop()
    result = await intercept_start(
        url_pattern=url_pattern,
        action="cancel",
        methods=methods,
        auto_disable_after=auto_disable_after,
    )
    if result.startswith("Error"):
        return result
    return ok(json.dumps({
        "dry_run": True,
        "blocking": [m.strip().upper() for m in methods.split(",") if m.strip()],
        "url_pattern": url_pattern,
        "auto_disable_after_s": auto_disable_after,
        "how_to_read": (
            "Drive the UI as usual, then call intercept_log() to see the exact "
            "requests that were stopped, with headers and body. Blocked calls "
            "appear in the page as network errors — that is the mutation being "
            "prevented, working as intended."
        ),
    }, indent=2))


def _har_entry(entry: dict) -> dict:
    """One captured request in HAR 1.2 shape; sizes and times unknown here say so."""
    from datetime import datetime, timezone
    from urllib.parse import parse_qsl, urlsplit

    def pairs(headers: Optional[dict]) -> list[dict]:
        return [{"name": k, "value": str(v)} for k, v in (headers or {}).items()]

    entry = mask_request_entry(entry)
    url = entry.get("url") or ""
    body = entry.get("request_body")
    wall = entry.get("wall_time")
    timestamp_note = None
    if isinstance(wall, bool) or not isinstance(wall, (int, float)):
        started = datetime.now(timezone.utc).isoformat() if wall is not None else ""
        timestamp_note = ("wall_time was unusable; startedDateTime is the export time"
                          if wall is not None else None)
    else:
        try:
            started = datetime.fromtimestamp(wall, timezone.utc).isoformat()
        except (OSError, OverflowError, TypeError, ValueError):
            started = datetime.now(timezone.utc).isoformat()
            timestamp_note = "wall_time was unusable; startedDateTime is the export time"
    request: dict[str, Any] = {
        "method": entry.get("method") or "",
        "url": url,
        "httpVersion": "",
        "headers": pairs(entry.get("request_headers")),
        "_headersSource": entry.get("headers_source", "page"),
        "queryString": [{"name": k, "value": v} for k, v in
                        parse_qsl(urlsplit(url).query, keep_blank_values=True)],
        "cookies": [],
        "headersSize": -1,
        "bodySize": len(body) if body else 0,
    }
    if request["_headersSource"] == "page":
        request["_headersNote"] = PAGE_HEADERS_NOTE
    if body:
        kind = next((v for k, v in (entry.get("request_headers") or {}).items()
                     if k.lower() == "content-type"), "")
        request["postData"] = {"mimeType": kind, "text": body}
    out = {
        "startedDateTime": started,
        "time": -1,
        "request": request,
        "response": {
            "status": entry.get("status") or 0,
            "statusText": "",
            "httpVersion": "",
            "headers": pairs(entry.get("response_headers")),
            "cookies": [],
            "content": {"size": -1, "mimeType": entry.get("mime") or ""},
            "redirectURL": "",
            "headersSize": -1,
            "bodySize": entry.get("size") if entry.get("size") is not None else -1,
        },
        "cache": {},
        "timings": {"send": -1, "wait": -1, "receive": -1},
        "_resourceType": entry.get("type"),
        "_requestId": entry.get("request_id"),
    }
    if timestamp_note:
        out["_timestampNote"] = timestamp_note
    return out


@mcp.tool()
async def export_har(filename: Optional[str] = None, allow_on_masked_page: bool = False) -> str:
    """Export captured requests to a HAR file: URLs, headers, bodies sent, status, type.

    Needs network_start(capture_bodies=True), the default. Timings and response bodies are
    not captured. Credential fields are masked. request._headersSource says "wire" when Chrome
    supplied network headers for that hop, otherwise "page". Only the file path and count are returned.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        entries = list((BrowserState.network_index or {}).values())
        if not entries:
            return err(f"no indexed requests to export ({len(BrowserState.network_logs)} raw "
                       f"events). Call network_start(capture_bodies=True) before the traffic.")
        ensure_dirs()
        path = confined_output_path(EXPORT_DIR, filename or ts_filename("traffic", "har"), make_parents=True)
        document = json.dumps({
            "log": {
                "version": "1.2",
                "creator": {"name": "mcp-stealth-chrome", "version": __version__},
                "entries": [_har_entry(e) for e in entries],
            }
        }, indent=2, default=str)
        write_private(path, document)
        return ok(f"{path}\n{len(entries)} request(s), credential fields masked")
    except Exception as e:
        return err(str(e))
