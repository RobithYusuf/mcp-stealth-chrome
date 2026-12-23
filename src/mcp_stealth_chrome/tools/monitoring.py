"""Console and network capture: console_start, console_get, network_start and network_get,
with the body keeping that goes with network capture, and network_save_status for the bodies
network_start(save_bodies=...) writes to files (body_saver.py).

Moved out of server.py unchanged. The capture state (armed tabs, the buffers, the set of kept
bodies, the document loaders) stays in server.py and is reached here as _srv.<name> at call time,
so a test that patches server.<name> still reaches the moved code. A body is masked on the way
out (helpers.mask_body) unless the caller asks with reveal_values="body".
"""

import asyncio
import contextlib
import json
import time
from typing import Any, Literal, Optional, Union

from nodriver.cdp import console as cdp_console
from nodriver.cdp import runtime as cdp_runtime

from .. import _app as _app_module
from .. import body_saver
from .. import console_quiet
from .. import workflow
from .._app import mcp
from ..helpers import cut_url, err, mask_body, mask_request_entry, reveal_mode, ok
from ..request_headers import PAGE_HEADERS_NOTE, RequestHeaders
from ..state import EXPORT_DIR, BrowserState
from .. import server as _srv

# The notice of a body saving that stopped by itself (watchdog, connection lost), once, on the
# session's next tool result.
if body_saver.result_notice not in _app_module.RESULT_FILTERS:
    _app_module.RESULT_FILTERS.append(body_saver.result_notice)


def _console_target_key(tab) -> str:
    """Deprecated alias for _target_key — kept so no call site silently diverges."""
    return _srv._target_key(tab)


# What console_start bound, per tab, so console_stop can remove exactly those closures: the tab,
# the browser it belongs to and the (event type, handler) pairs.
_CONSOLE_CAPTURES: dict[str, dict] = {}


async def _start_quiet(tab, tid: str) -> str:
    """console_start(mode="quiet"): the Console domain plus the document-start error listener."""
    from nodriver.cdp import page as cdp_page

    sink = BrowserState.console_logs
    error_sink = BrowserState.page_errors

    async def handle(event):
        try:
            m = event.message
            text = str(getattr(m, "text", "") or "")
            caught = console_quiet.parse_line(text)
            if caught is not None:
                sink.append({"type": "exception", "text": caught["text"]})
                _srv._trim_capture(sink)
                error_sink.append(caught)
                _srv._trim_capture(error_sink)
                return
            level = str(getattr(m, "level", "log"))
            row = {"type": level, "text": text[:500]}
            source = str(getattr(m, "source", "") or "")
            if source and source != "console-api":
                row["source"] = source
            sink.append(row)
            _srv._trim_capture(sink)
        except Exception:
            pass

    tab.add_handler(cdp_console.MessageAdded, handle)
    handlers = [(cdp_console.MessageAdded, handle)]
    script_id = None
    try:
        script_id = await tab.send(cdp_page.add_script_to_evaluate_on_new_document(console_quiet.script()))
        # The document that is open now has no listener yet: put it in, then enable, so the
        # messages Chrome replays on enable are not missed.
        with contextlib.suppress(Exception):
            await tab.send(cdp_runtime.evaluate(console_quiet.script(), silent=True))
        await tab.send(cdp_console.enable())
    except Exception as exc:
        _srv._drop_handlers(tab, handlers)
        if script_id is not None:
            with contextlib.suppress(Exception):
                await tab.send(cdp_page.remove_script_to_evaluate_on_new_document(script_id))
        BrowserState.capture_console = False
        return err(f"console capture NOT started, Console.enable failed: {_srv._exc_text(exc)}")
    _srv._CONSOLE_ARMED_TAB_IDS.add(tid)
    _CONSOLE_CAPTURES[tid] = {"tab": tab, "browser": BrowserState.browser, "mode": "quiet",
                              "handlers": handlers, "script_id": script_id}
    return ok("console capture started in quiet mode (Runtime is not enabled; console messages as "
              "text, uncaught errors and unhandled rejections with their message). It cannot see "
              "object contents, stack traces, errors thrown before this call on the open "
              "document, or a frame in another process; mode=\"full\" can.")


async def _disarm(tid: str, cap: dict) -> Optional[str]:
    """Turn one tab's capture off. None when the domain was confirmed off, else why not."""
    from nodriver.cdp import page as cdp_page

    tab = cap["tab"]
    # Handlers first: on nodriver 0.48 a handler for a Runtime event makes the next
    # command enable the domain again.
    _srv._drop_handlers(tab, cap["handlers"])
    _CONSOLE_CAPTURES.pop(tid, None)
    _srv._CONSOLE_ARMED_TAB_IDS.discard(tid)
    _srv._CONSOLE_STOPPED_TABS[tid] = _srv._now_iso()
    problem = None
    if cap.get("script_id") is not None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(tab.send(cdp_page.remove_script_to_evaluate_on_new_document(cap["script_id"])), timeout=5)
    try:
        await asyncio.wait_for(tab.send(cdp_console.disable() if cap.get("mode") == "quiet"
                                        else cdp_runtime.disable()), timeout=5)
    except Exception as exc:
        problem = f"{tid[:8]}: {_srv._exc_text(exc)}"
    return problem


@mcp.tool()
async def console_start(mode: Literal["quiet", "full"] = "quiet") -> str:
    """Capture console messages and uncaught errors of this tab (call again after switching tabs).

    mode: "quiet" (default, a page cannot tell; no object contents or stacks) or "full" (more detail, but a
    protected site can detect it). console_stop turns it off.

    More: tool_help("console_start")
    """
    try:
        tab = BrowserState.active_tab()
        BrowserState.console_logs.clear()
        BrowserState.page_errors.clear()
        BrowserState.capture_console = True
        _srv._CONSOLE_STARTED_AT = _srv._now_iso()
        tid = _srv._target_key(tab)
        _srv._CONSOLE_STOPPED_TABS.pop(tid, None)
        from nodriver.cdp import page as cdp_page

        if tid in _srv._CONSOLE_ARMED_TAB_IDS:
            held = _CONSOLE_CAPTURES.get(tid)
            if held is not None and held.get("mode", "full") != mode:
                # The other mode is on: end it first, so one tab never runs both.
                await _disarm(tid, held)
                _srv._CONSOLE_STOPPED_TABS.pop(tid, None)
            else:
                # Handler is still bound, but the domain can lapse: enabling again is
                # idempotent and cheap, and it is what makes a re-call actually help.
                try:
                    await tab.send(cdp_console.enable() if mode == "quiet" else cdp_runtime.enable())
                except Exception as exc:
                    BrowserState.capture_console = False
                    return err(f"console capture NOT re-armed, "
                               f"{'Console' if mode == 'quiet' else 'Runtime'}.enable failed: {_srv._exc_text(exc)}")
                return ok(f"console capture re-armed in {mode} mode (handler already bound to this tab)")

        if mode == "quiet":
            return await _start_quiet(tab, tid)

        # Bind the sink NOW, to the instance being armed. Reading
        # BrowserState.console_logs at event time would append to whichever
        # instance happens to be current, so a switch mid-capture would file this
        # browser's messages under another one — and stop filling this one.
        sink = BrowserState.console_logs
        error_sink = BrowserState.page_errors

        async def handle(event):
            try:
                # console.clear() is an instruction, not a message. Kept, console_clear
                # would leave its own "clear" behind in the buffer it just emptied.
                if str(getattr(event, "type_", "")) == "clear":
                    return
                args = []
                for a in (event.args or []):
                    val = getattr(a, "value", None)
                    # `or` would drop console.log(0)/false/'' — keep falsy-but-real
                    # values, fall back to description only when value is absent.
                    if val is not None:
                        args.append(val)
                    else:
                        args.append(getattr(a, "description", "") or "")
                sink.append({
                    "type": event.type_,
                    "text": " ".join(str(a) for a in args)[:500],
                })
                _srv._trim_capture(sink)
            except Exception:
                pass

        async def handle_exception(event):
            # A page can fail hard with zero console.log calls — without this,
            # console_get() would report "0 messages" on a page that threw.
            try:
                d = getattr(event, "exception_details", None)
                text = getattr(d, "text", "") or ""
                exc = getattr(d, "exception", None)
                desc = getattr(exc, "description", None) if exc else None
                message = (desc or text or "uncaught exception")[:500]
                sink.append({"type": "exception", "text": message})
                _srv._trim_capture(sink)
                error_sink.append({"text": message, "url": getattr(d, "url", None),
                                   "line": getattr(d, "line_number", None)})
                _srv._trim_capture(error_sink)
            except Exception:
                pass

        async def on_navigated(event):
            # Execution contexts are torn down on navigation; re-enable so the
            # listener keeps receiving events on the new document.
            try:
                await tab.send(cdp_runtime.enable())
            except Exception:
                pass

        tab.add_handler(cdp_runtime.ConsoleAPICalled, handle)
        tab.add_handler(cdp_runtime.ExceptionThrown, handle_exception)
        with contextlib.suppress(Exception):
            await tab.send(cdp_page.enable())
        tab.add_handler(cdp_page.FrameNavigated, on_navigated)
        # After the handlers, so the messages Chrome replays on enable are not missed.
        try:
            await tab.send(cdp_runtime.enable())
        except Exception as exc:
            # No events will come. Claiming attached here makes an empty list read as a
            # quiet page.
            _srv._drop_handlers(tab, [(cdp_runtime.ConsoleAPICalled, handle),
                                 (cdp_runtime.ExceptionThrown, handle_exception),
                                 (cdp_page.FrameNavigated, on_navigated)])
            BrowserState.capture_console = False
            return err(f"console capture NOT started, Runtime.enable failed: {_srv._exc_text(exc)}")
        _srv._CONSOLE_ARMED_TAB_IDS.add(tid)
        _CONSOLE_CAPTURES[tid] = {"tab": tab, "browser": BrowserState.browser, "mode": "full", "handlers": [
            (cdp_runtime.ConsoleAPICalled, handle), (cdp_runtime.ExceptionThrown, handle_exception),
            (cdp_page.FrameNavigated, on_navigated)]}
        return ok("console capture started in full mode (console + uncaught exceptions; Runtime is "
                  "enabled, which a protected site can detect: mode=\"quiet\" does not)")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def console_stop() -> str:
    """Turn console and error capture off for this browser: the domain disabled and the handlers removed.

    After it a page no longer sees an enabled Runtime domain, which is what a bot-protected site
    can check for. It does not undo what a page saw while capture was on. Capture is not
    re-enabled on navigation any more; console_start turns it on again. What was captured
    before stays readable with console_get and get_page_errors, which then say "not monitored
    since <time>", and an empty list from then on means nothing was watched, not a quiet page.
    """
    try:
        browser = BrowserState.browser
        mine = [(tid, c) for tid, c in list(_CONSOLE_CAPTURES.items()) if c["browser"] is browser]
        if not mine:
            return ok("console capture was not on for this browser; nothing to stop")
        when = _srv._now_iso()
        confirmed, unconfirmed = 0, []
        modes = sorted({c.get("mode", "full") for _t, c in mine})
        for tid, cap in mine:
            problem = await _disarm(tid, cap)
            _srv._CONSOLE_STOPPED_TABS[tid] = when
            if problem is None:
                confirmed += 1
            else:
                unconfirmed.append(problem)
        BrowserState.capture_console = False
        domain = "Console.disable" if modes == ["quiet"] else "Runtime.disable"
        text = (f"console capture stopped at {when} on {len(mine)} tab(s) ({'/'.join(modes)} mode); "
                f"{domain} confirmed on {confirmed}")
        if unconfirmed:
            text += ("; NOT confirmed on " + "; ".join(unconfirmed) + " (the handlers are removed, "
                     "the domain may still be enabled there, a closed tab has nothing to disable)")
        text += (". Earlier messages stay readable (console_get, get_page_errors). A page that "
                 "checked while capture was on has already seen it.")
        return ok(text)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def console_get(limit: int = 100, allow_on_masked_page: bool = False) -> str:
    """Captured console messages with capture status: {attached, capturing, since, total, returned, messages}.
    attached false and empty means NOT MONITORED, not quiet.

    limit: newest N, oldest first. allow_on_masked_page: refused for masked pages unless True.

    More: tool_help("console_get")
    """
    if limit < 0:
        return err("limit must be >= 0")
    tab = None
    try:
        tab = BrowserState.active_tab()
    except Exception:
        pass
    armed = tab is not None and _srv._target_key(tab) in _srv._CONSOLE_ARMED_TAB_IDS
    logs = BrowserState.console_logs[-limit:] if limit else []
    payload: dict[str, Any] = {
        "attached": armed,
        "capturing": bool(BrowserState.capture_console),
        "since": _srv._CONSOLE_STARTED_AT,
        "total": len(BrowserState.console_logs),
        "returned": len(logs),
        "messages": logs,
    }
    if armed:
        held = _CONSOLE_CAPTURES.get(_srv._target_key(tab))
        if held is not None:
            payload["mode"] = held.get("mode", "full")
            if payload["mode"] == "quiet":
                payload["mode_note"] = ("quiet: Runtime is off, so object arguments are their text "
                                        "and errors carry no stack; console_start(mode=\"full\") sees more "
                                        "but a protected site can detect it")
    stopped_at = _srv._CONSOLE_STOPPED_TABS.get(_srv._target_key(tab)) if tab is not None else None
    if stopped_at and not armed:
        payload["stopped_at"] = stopped_at
        payload["messages_are"] = "captured before console_stop"
        payload["note"] = (
            f"not monitored since {stopped_at} (console_stop). 'messages' are what was captured "
            "before that and stay readable; nothing after it was recorded, so no new entry "
            "means nothing was watched, not a quiet page. console_start() turns capture on again."
        )
    elif not (armed and BrowserState.capture_console):
        payload["note"] = (
            "NOT listening on the active tab — an empty 'messages' here means "
            "'nothing was monitored', not 'no errors'. Call console_start() "
            "(re-call it after switching or opening a tab)."
        )
    return ok(json.dumps(payload, indent=2, default=str))


def _cdp_raw(method: str, params: Optional[dict] = None):
    """A CDP command nodriver has no wrapper for (Network.configureDurableMessages is newer)."""
    response = yield {"method": method, "params": params or {}}
    return response


# Bumped by every network_start: a network_get still waiting on Chrome when the capture is
# restarted must not hand back a body from before the restart.
_NETWORK_GENERATION = [0]


def _network_restarted() -> None:
    _NETWORK_GENERATION[0] += 1


_KEPT_COST = (f"bodies stay in Chrome's memory for this tab until it closes, up to "
              f"{_srv.CAPTURE_BODY_BUFFER_BYTES // 2**20} MB in all (oldest dropped first, one body up "
              f"to {_srv.CAPTURE_BODY_MAX_BYTES // 2**20} MB); no command frees them earlier (measured, "
              "Chrome 157), and after a later network_start no call can look them up, though a "
              "network_get already running is stopped rather than finished. Loading 300 fetches "
              "measured no slower with them kept")


async def _configure_kept_bodies(tab: Any, keep: bool, tid: str) -> str:
    """Words for whether Chrome keeps response bodies past a navigation, after setting it.

    Opt-in (keep_bodies=True): a plain network_start sends what origin/main sent and keeps
    nothing. Measured on Chrome 157: Network.configureDurableMessages with sizes turns keeping
    on and answers, with no sizes it stops keeping new bodies, and no command drops bodies
    already kept (not configureDurableMessages({}), smaller sizes, nor Network.disable):
    Chrome holds them for this tab's DevTools session. Another session cannot read them.
    """
    from nodriver.cdp import network as cdp_network
    earlier = ""
    if tid in _srv._NETWORK_KEPT_BODIES:
        earlier = ("; bodies Chrome kept before this call stay in its memory until the tab "
                   "closes, and later calls cannot look up the earlier requests (their ids are "
                   "cleared)")
    not_kept = ("; response bodies are not kept past a navigation: read one before the page "
                "moves on, or call network_start(keep_bodies=True) to keep them")
    if not keep:
        if tid in _srv._NETWORK_KEPT_BODIES:
            # Stop keeping new ones; the old ones cannot be dropped (see above).
            with contextlib.suppress(Exception):
                await tab.send(_cdp_raw("Network.configureDurableMessages", {}))
            _srv._NETWORK_KEPT_BODIES.discard(tid)
        return not_kept + earlier
    try:
        await tab.send(_cdp_raw("Network.configureDurableMessages", {
            "maxTotalBufferSize": _srv.CAPTURE_BODY_BUFFER_BYTES,
            "maxResourceBufferSize": _srv.CAPTURE_BODY_MAX_BYTES}))
    except Exception as exc:
        try:
            await tab.send(cdp_network.enable(
                max_total_buffer_size=_srv.CAPTURE_BODY_BUFFER_BYTES,
                max_resource_buffer_size=_srv.CAPTURE_BODY_MAX_BYTES, enable_durable_messages=True))
        except Exception as exc2:
            return (f"; bodies are NOT kept past a navigation ({_srv._exc_text(exc2)}): read them "
                    f"before the page moves on{earlier}")
        _srv._NETWORK_KEPT_BODIES.add(tid)
        return (f"; asked Chrome to keep response bodies past a navigation, but this Chrome did "
                f"not confirm it ({_srv._exc_text(exc)}); if it does keep them, {_KEPT_COST}{earlier}")
    _srv._NETWORK_KEPT_BODIES.add(tid)
    return f"; Chrome keeps response bodies past a navigation: {_KEPT_COST}{earlier}"


@mcp.tool()
async def network_start(capture_bodies: bool = True, keep_bodies: bool = False,
                        save_bodies: Optional[list[dict[str, Any]]] = None,
                        reveal_values: Union[bool, Literal["body"]] = False) -> str:
    """Begin capturing requests and responses with headers, on the current tab only (not out-of-process iframes or
    workers).

    capture_bodies: allow network_get(include_body=True) (default True). keep_bodies: keep bodies past
    navigation (uses up to 64 MB until the tab closes).
    save_bodies: write matching response bodies to JSONL files, all tabs, past navigations:
    [{"url_pattern": "*/api/item*", "name": "item", "extract": ["data.title"]}]; [] stops it; see
    network_save_status. extract paths: "a.b" a key at each dot, "a[]" each element of a list, "{x,y}" last
    keeps those keys; a path that finds nothing is null, named in meta.missing
    reveal_values: saved files are masked unless True ("body" shows values under a secret parent).

    More: tool_help("network_start")
    """
    entries = None
    if save_bodies is not None:
        try:
            entries = body_saver.parse_entries(save_bodies)
        except ValueError as exc:
            return err(f"network_start: {exc}; nothing was started")
    try:
        reveal = reveal_mode(reveal_values)
    except ValueError as exc:
        return err(f"network_start: {exc}; nothing was started")
    if reveal != "none" and not entries:
        return err("network_start: reveal_values applies to the files of save_bodies; the "
                   "capture itself is read unmasked with network_get(reveal_values=...). "
                   "Nothing was started")
    if entries:
        refusal = _save_refusal()
        if refusal:
            return err(f"network_start: {refusal}; nothing was started")
    result = await _start_capture(capture_bodies, keep_bodies)
    if save_bodies is None:
        running = body_saver.saver_for(BrowserState.browser)
        if running is not None:
            # Saving goes on: agents call network_start again out of habit, and a run that
            # stopped there unseen is what save_bodies exists to prevent.
            result += f"; body saving continues: {running.saved_total()} saved, network_save_status()"
        return result
    if entries and result.startswith("Error"):
        return result + "; body saving was not started either"
    return await _start_or_stop_saving(result, entries, reveal)


def _save_refusal() -> Optional[str]:
    """Why save_bodies may not run in the current browser, or None. Saving holds and reads
    every tab of the browser, so it stays out of the person's own."""
    if _srv._persons_browser(BrowserState.browser):
        return ("save_bodies is refused in this browser: the person opened it from the launcher, "
                "and saving would read every one of their tabs. It works in a browser this server "
                "launched (browser_launch or spawn_browser)")
    if BrowserState.current_instance_id in _srv._ATTACHED_BROWSERS:
        return ("save_bodies is refused in a browser reached with attach_to_chrome: it is the "
                "person's own, with their tabs, and saving would read every one of them. It works "
                "in a browser this server launched (browser_launch or spawn_browser)")
    if _srv.CAPTURE_BODY_BUFFER_BYTES <= 0:
        return "save_bodies needs CAPTURE_BODY_BUFFER_BYTES above 0: Chrome keeps the bodies in it"
    return None


def _saved_summary(report: Optional[dict]) -> str:
    if not report:
        return "no counts were read"
    parts = []
    for name, item in (report.get("names") or {}).items():
        lost = sum((item.get("not_saved") or {}).values())
        parts.append(f"{name} {item.get('saved')} of {item.get('matched')} saved"
                     + (f", {lost} not saved" if lost else ""))
    return "; ".join(parts) or "nothing matched"


_MODE_TEXT = {
    "none": "masked as network_get shows them",
    "body": ("masked as network_get(reveal_values=\"body\") shows them: values under a "
             "secret-named parent are revealed at the caller's request"),
    "all": "written as they are (reveal_values=True): credentials in them are not hidden",
}


async def _start_or_stop_saving(result: str, entries: list, reveal: str) -> str:
    # What was stopped or replaced is what body_saver did under the browser's lock, not a
    # look taken before: another call may have started or stopped saving in between.
    browser = BrowserState.browser
    if not entries:
        report = await body_saver.stop_for(browser, "network_start(save_bodies=[])")
        if report is None:
            return f"{result}; no body saving was running"
        return (f"{result}; body saving stopped: {_saved_summary(report)}. "
                f"network_save_status() has the final counts")
    try:
        saver = await body_saver.start(
            browser, instance_id=BrowserState.current_instance_id,
            session_key=BrowserState.session_key(), entries=entries, mode=reveal,
            export_dir=EXPORT_DIR, max_body_bytes=_srv.CAPTURE_BODY_MAX_BYTES,
            buffer_bytes=_srv.CAPTURE_BODY_BUFFER_BYTES)
    except (OSError, ValueError) as exc:
        return err(f"{result}; body saving did NOT start, its folder is unusable "
                   f"({type(exc).__name__}: {exc}). Nothing is being saved")
    except Exception as exc:
        return err(f"{result}; body saving did NOT start ({exc}). Nothing is being saved")
    replaced, plan = saver.replaced, saver.plan
    lines = [result, f"saving response bodies to files, {_MODE_TEXT[reveal]}:"]
    for item in plan:
        entry = item["entry"]
        state = "new file" if item["bytes"] is None else f"appending to {item['bytes']} bytes"
        extract = f"; extract: {len(entry.paths)} path{'s' if len(entry.paths) != 1 else ''}" if entry.paths else ""
        lines.append(f"  {entry.name}: {entry.pattern} -> {item['path']} ({state}{extract})")
    buffer_mb = _srv.CAPTURE_BODY_BUFFER_BYTES // 2**20
    tail = ("in every tab and popup of this browser until network_start(save_bodies=[]) or the "
            "browser closes (a plain network_start() leaves it on); nothing of a body comes back "
            f"here. Chrome keeps the response bodies of each tab for this, up to {buffer_mb} MB a "
            "tab, until saving stops.")
    report = saver.report()
    if report.get("targets_not_covered"):
        tail += (f" {len(report['targets_not_covered'])} tab(s) could not be set up and are not "
                 "covered, see network_save_status().")
    if replaced is not None:
        tail += (f" The earlier saving run ended ({_saved_summary(replaced)}); its counts stay "
                 "under previous.")
    lines.append(tail + " Counts: network_save_status().")
    return ok("\n".join(lines))


async def _start_capture(capture_bodies: bool, keep_bodies: bool) -> str:
    """network_start's capture on the active tab, as it was before save_bodies."""
    if keep_bodies and not capture_bodies:
        return err("network_start: keep_bodies=True needs capture_bodies=True, which is what "
                   "lets network_get read a body; nothing was started")
    try:
        tab = BrowserState.active_tab()
        from nodriver.cdp import network as cdp_network
        tid = _srv._target_key(tab)
        keep = bool(keep_bodies) and _srv.CAPTURE_BODY_BUFFER_BYTES > 0
        # Network.enable so events arrive at all, and so getResponseBody works later. If it
        # fails nothing is captured, and an empty log must not read as a quiet page.
        try:
            if keep:
                await tab.send(cdp_network.enable(
                    max_total_buffer_size=_srv.CAPTURE_BODY_BUFFER_BYTES,
                    max_resource_buffer_size=_srv.CAPTURE_BODY_MAX_BYTES))
            else:
                await tab.send(cdp_network.enable())
            _srv._mark_network_enabled(tab)
        except Exception as exc:
            BrowserState.capture_network = False
            return err(f"network capture NOT started, Network.enable failed: {_srv._exc_text(exc)}")
        kept_note = (await _configure_kept_bodies(tab, keep, tid)) if capture_bodies else ""
        if keep_bodies and not keep:
            kept_note = "; keep_bodies=True not applied: CAPTURE_BODY_BUFFER_BYTES is 0" + kept_note
        _network_restarted()
        BrowserState.network_logs.clear()
        BrowserState.network_index.clear()
        BrowserState.capture_network = True
        started_at = time.time()
        tracker = RequestHeaders(_srv.CAPTURE_MAX_INDEXED) if capture_bodies else None

        # Bound now, to the instance being armed — see console_start for why
        # reading the class attribute at event time cross-files the capture.
        log_sink = BrowserState.network_logs
        index_sink = BrowserState.network_index
        # A restart clears the whole instance's sinks, including any previously armed tab.
        for key, old in tuple(_srv._NETWORK_CAPTURES.items()):
            if key == tid or old[0] is index_sink:
                del _srv._NETWORK_CAPTURES[key]
                _srv._drop_handlers(old[1], old[2])

        # Flat capture has no index: remember enough request IDs to reject completions
        # (and redirect hops) of requests that started before this generation.
        seen = index_sink if tracker is not None else {}

        async def on_req(event):
            try:
                rid = str(event.request_id)
                redirect = getattr(event, "redirect_response", None) is not None
                if (getattr(event, "wall_time", started_at) < started_at
                        or (redirect and rid not in seen)):
                    return
                req = event.request
                req_headers = dict(getattr(req, "headers", None) or {})
                entry = {
                    "request_id": rid,
                    "url": getattr(req, "url", ""),
                    "method": getattr(req, "method", ""),
                    "type": str(getattr(event, "type_", "") or getattr(event, "type", "")),
                    "resource_type": _srv._resource_type(event),
                    "_loader": str(getattr(event, "loader_id", "") or ""),
                    "request_headers": req_headers,
                    "headers_source": "page",
                    "headers_note": PAGE_HEADERS_NOTE,
                    "request_body": getattr(req, "post_data", None),
                    "status": None,
                    "response_headers": None,
                    "mime": None,
                    "size": None,
                    "timestamp": getattr(event, "timestamp", None),
                    "wall_time": getattr(event, "wall_time", None),
                }
                if (entry["resource_type"] == "Document" and entry["_loader"]
                        and str(getattr(event, "frame_id", "") or "") == tid):
                    _srv._NETWORK_DOC_LOADER[tid] = entry["_loader"]
                if tracker is None:
                    seen[rid] = None
                    if len(seen) > _srv.CAPTURE_MAX_EVENTS:
                        del seen[next(iter(seen))]
                else:
                    tracker.request(rid, entry, index_sink.get(rid),
                                    redirect,
                                    getattr(event, "redirect_has_extra_info", False))
                    index_sink[rid] = entry
                    _srv._trim_index(index_sink)
                log_sink.append({
                    "type": "request", "request_id": rid,
                    "url": entry["url"], "method": entry["method"],
                    "resource_type": entry["resource_type"],
                })
                _srv._trim_capture(log_sink)
            except Exception:
                pass

        async def on_res(event):
            try:
                rid = str(event.request_id)
                resp = event.response
                if rid not in seen:
                    return
                if tracker is None:
                    seen.pop(rid)
                resp_headers = dict(getattr(resp, "headers", None) or {})
                if rid in index_sink:
                    e = index_sink[rid]
                    e["status"] = getattr(resp, "status", None)
                    e["response_headers"] = resp_headers
                    e["mime"] = getattr(resp, "mime_type", None)
                    e["size"] = getattr(resp, "encoded_data_length", None)
                    if tracker is not None:
                        tracker.finish(rid, e, getattr(event, "has_extra_info", False))
                log_sink.append({
                    "type": "response", "request_id": rid,
                    "url": getattr(resp, "url", ""),
                    "status": getattr(resp, "status", None),
                    "mime": getattr(resp, "mime_type", None),
                    "resource_type": _srv._resource_type(event),
                })
                _srv._trim_capture(log_sink)
            except Exception:
                pass

        async def on_extra(event):
            if tracker is not None:
                tracker.extra(str(event.request_id), event.headers)

        async def on_failed(event):
            rid = str(event.request_id)
            if tracker is not None and rid in index_sink:
                tracker.finish(rid, index_sink[rid], True)
            elif tracker is None:
                seen.pop(rid, None)

        # nodriver may already have scheduled a removed callback. Bind the subscription
        # identity, tracker and sinks here; a stale callback cannot touch the new capture.
        def guarded(callback):
            async def deliver(event):
                if _srv._NETWORK_CAPTURES.get(tid) is subscription:
                    await callback(event)
            return deliver

        handlers = tuple((kind, guarded(callback)) for kind, callback in (
            (cdp_network.RequestWillBeSent, on_req), (cdp_network.ResponseReceived, on_res),
            (cdp_network.RequestWillBeSentExtraInfo, on_extra), (cdp_network.LoadingFailed, on_failed)))
        subscription = (index_sink, tab, handlers)
        for kind, handler in handlers:
            tab.add_handler(kind, handler)
        _srv._NETWORK_CAPTURES[tid] = subscription
        return ok(f"network capture started (capture_bodies={capture_bodies}){kept_note}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def network_get(
    limit: int = 100,
    filter_url: Optional[str] = None,
    include_body: bool = False,
    max_body_bytes: int = 10000,
    full: bool = False,
    reveal_values: Union[bool, Literal["body"]] = False,
    resource_type: Optional[str] = None,
    max_url_len: int = 200,
    allow_on_masked_page: bool = False,
    fields: Optional[list[str]] = None,
) -> str:
    """Read captured network events (after network_start). This tab only, not out-of-process iframes or workers.

    limit: the newest N, oldest first (1 = the latest). filter_url: substring. fields: only these, as dotted paths,
    into a JSON body too: ["status", "response_body.data.id"]. include_body: add response bodies (needs
    network_start(capture_bodies=True)), cut to max_body_bytes. full: full headers and bodies per request
    (default False: flat event list). reveal_values: credentials read "*** (N chars)" unless True ("body" shows
    body values under a secret parent). resource_type: e.g. "xhr,fetch". max_url_len: cut longer URLs (0 = whole).
    allow_on_masked_page: refused for masked pages unless True.

    More: tool_help("network_get")
    """
    if limit < 0:
        return err("limit must be >= 0")
    if max_body_bytes < 0:
        return err("max_body_bytes must be >= 0")
    if max_url_len < 0:
        return err("max_url_len must be >= 0 (0 = whole URLs)")
    if fields is not None:
        try:
            fields = workflow.check_field_paths(fields)
        except workflow.WorkflowError as exc:
            return err(f"network_get: {exc}; nothing was read")
        full = True  # the event list has no bodies and no headers to pick from
        include_body = include_body or any(path.split(".")[0] == "response_body" for path in fields)
    parsed_bodies = {path.split(".")[0] for path in fields or [] if "." in path} & set(_BODY_KEYS)
    try:
        reveal = reveal_mode(reveal_values)
    except ValueError as exc:
        return err(f"network_get: {exc}; nothing was read")
    body_mode = reveal == "body"
    extra = _srv._BODY_MODE_EXTRA if body_mode else None
    if not (BrowserState.capture_network or BrowserState.network_logs or BrowserState.network_index):
        return err("NOT listening: call network_start() before the traffic. An empty list "
                   "would read as a quiet page when nothing was monitored.")
    wanted = None
    if resource_type:
        wanted = {part.strip().lower() for part in str(resource_type).split(",") if part.strip()}

    def keep(entry: dict) -> bool:
        if filter_url and filter_url not in (entry.get("url") or ""):
            return False
        return wanted is None or str(entry.get("resource_type") or "").lower() in wanted

    if full or include_body:
        # Work on copies: response bodies are fetched on demand, and caching a
        # truncated/error sentinel in network_index made a later call with a
        # larger limit permanently unable to retrieve the real body.
        entries = [dict(entry) for entry in BrowserState.network_index.values() if keep(entry)]
        entries = entries[-limit:] if limit else []
        generation = _NETWORK_GENERATION[0]
        if include_body and entries:
            try:
                tab = BrowserState.active_tab()
            except Exception as e:
                return err(f"response body capture unavailable: {e}")
            from nodriver.cdp import network as cdp_network
            tid = _srv._target_key(tab)
            for e in entries:
                rid = e.get("request_id")
                if not rid:
                    e["response_body"] = "<missing request_id>"
                    continue
                try:
                    result = await asyncio.wait_for(
                        tab.send(cdp_network.get_response_body(
                            request_id=cdp_network.RequestId(rid)
                        )),
                        timeout=5.0,
                    )
                    body, encoded = getattr(result, "body", None), False
                    if body is None and isinstance(result, tuple):
                        body, encoded = result[0], len(result) > 1 and bool(result[1])
                    body_str = str(body) if body is not None else ""
                    if encoded:
                        body_str, binary = _decoded_body(body_str, str(e.get("mime") or ""))
                        if binary:
                            e["response_body"] = body_str
                            continue
                    if reveal != "all":
                        body_str = mask_body(body_str, own_keys_only=body_mode)
                    orig_len = len(body_str)
                    if orig_len > max_body_bytes and "response_body" not in parsed_bodies:
                        body_str = body_str[:max_body_bytes] + (
                            f"... [truncated, original {orig_len} chars]"
                        )
                    e["response_body"] = body_str
                except asyncio.TimeoutError:
                    e["response_body"] = "<getResponseBody timeout>"
                except Exception as ex:
                    e["response_body"] = _lost_body_text(ex, e, tid)
                if _NETWORK_GENERATION[0] != generation:
                    # network_start cleared the capture while this call waited on Chrome: a
                    # body read from before it is not handed back.
                    return err("network_get: network capture was restarted while this call ran; "
                               "nothing is returned, so no body from before the restart leaves. "
                               "Call network_get again")
        for e in entries:
            e.pop("_loader", None)
        if reveal != "all":
            entries = [mask_request_entry(e, body_mode=body_mode) for e in entries]
        entries = [cut_url(e, max_url_len) for e in entries]
        if fields and entries:
            entries, missing = _only_fields(entries, fields, parsed_bodies, max_body_bytes)
            if missing:
                extra = {**(extra or {}), "fields_not_found": missing}
        return ok(_srv._bounded_entries(entries, extra))
    # Legacy event-stream view
    logs = [e for e in BrowserState.network_logs if keep(e)]
    selected = logs[-limit:] if limit else []
    if reveal != "all":
        selected = [mask_request_entry(e, body_mode=body_mode) for e in selected]
    selected = [cut_url(e, max_url_len) for e in selected]
    return ok(_srv._bounded_entries(selected, extra))


_BODY_KEYS = ("response_body", "request_body", "body")


def _only_fields(entries: list, fields: list, parsed: set, longest: int) -> tuple[list, list]:
    """Each entry reduced to `fields`, and the fields none of them had. A body a path goes into is read as JSON,
    whole and after the masking, so a value past max_body_bytes is found; each value is cut to that length instead.
    A body that is no JSON stays as it is, cut, under its own name."""
    def cut(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: cut(v) for k, v in value.items()}
        if isinstance(value, list):
            return [cut(v) for v in value]
        if isinstance(value, str) and len(value) > longest:
            return value[:longest] + f"... [truncated, original {len(value)} chars]"
        return value

    kept, found = [], set()
    for entry in entries:
        entry, as_text = dict(entry), {}
        for key in parsed & set(entry):
            try:
                entry[key] = json.loads(entry[key])
            except (TypeError, ValueError):
                as_text[key] = entry[key]
        entry, missing = workflow.project_fields(entry, fields)
        found |= set(fields) - set(missing)
        kept.append(cut({**entry, **as_text}))
    return kept, [path for path in fields if path not in found]


@mcp.tool()
async def network_save_status() -> str:
    """What network_start(save_bodies=...) saved in this instance: per name the responses
    matched, saved, pending and not saved by reason, each file and its size, and the last
    record in short (meta and the body's top-level keys, no values). Reads nothing from the
    page."""
    report = body_saver.status(BrowserState.session_key(), BrowserState.current_instance_id)
    return ok(json.dumps(report, ensure_ascii=False, default=str))


def _decoded_body(raw: str, mime: str) -> tuple[str, bool]:
    """A body Chrome sent as base64: its text when it is text (so credentials in it are masked like any other),
    else what it is. 10,000 characters of a picture's base64 are of no use to a reader. True: it is binary."""
    import base64
    try:
        data = base64.b64decode(raw, validate=True)
    except ValueError:
        return f"<body Chrome sent as base64 that does not decode, {len(raw)} characters>", True
    with contextlib.suppress(UnicodeDecodeError):
        text = data.decode("utf-8")
        if "\0" not in text:
            return text, False
    hint = "; inspect_image(url=...) saves it" if mime.startswith("image/") else ""
    return f"<binary body, {mime or 'type not given'}, {len(data)} bytes: left out{hint}>", True


def _lost_body_text(exc: Exception, entry: dict, tid: str) -> str:
    """What network_get says for a body Chrome could not give. A body whose document is gone
    says so, and how to keep one, instead of the raw "No resource with given identifier"."""
    text = str(exc)
    loader = entry.get("_loader")
    current = _srv._NETWORK_DOC_LOADER.get(tid)
    if "No resource with given identifier" in text and loader and current and loader != current:
        if tid in _srv._NETWORK_KEPT_BODIES:
            return ("<body lost although bodies are kept: the page navigated and Chrome no longer "
                    "has it (over CAPTURE_BODY_MAX_BYTES, or pushed out of CAPTURE_BODY_BUFFER_BYTES)>")
        return ("<body lost: the page navigated after this response and Chrome drops a body with "
                "its document; network_start(keep_bodies=True) keeps bodies past a navigation>")
    return f"<getResponseBody error: {text}>"
