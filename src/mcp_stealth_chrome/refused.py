"""Requests of the page's own that were refused, said in one line after a navigation and by describe_page.

A page can answer 200 while one of its own files is refused (403 with `cf-mitigated: challenge` for a .wasm or a
model file), and then only looks empty or stuck. Two sources, both read without the page noticing:

* the tab's Network events (one synchronous handler that keeps only 401, 403, 429 and 503). They carry the response
  headers and every resource type, but never what a dedicated worker fetched;
* resource timing (`responseStatus`): of the page in its isolated world, and of each dedicated worker over DevTools
  sessions on a connection of its own, open only for the read. It has no headers, and keeps about 250 entries.

No Runtime.enable, no paused worker, nothing runs when a worker starts. A worker that has ended is gone with its list.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
from typing import Any, Optional
from urllib.parse import urlsplit

from nodriver.cdp import network as cdp_network, page as cdp_page, target as cdp_target

from .helpers import mask_url, target_key

STATUSES = (401, 403, 429, 503)
_PLAIN_STATUSES = (403, 429)  # named without cf-mitigated only for what a page cannot do without
_PLAIN_TYPES = ("xhr", "fetch", "script")
_KEPT = 100          # refusals remembered per tab
_WORKERS = 8         # workers read per call
_SHOWN = 3
_URL_CHARS = 150
_TIMING_FULL = 250   # Chrome's default resource timing buffer
_TOTAL_SECONDS = 3.0
_WORKER_SECONDS = 1.0

_SEEN: dict[str, dict[str, tuple[str, int, Optional[str], str]]] = {}  # tab -> url -> loader, status, mitigated, type
# tab -> worker script request (= worker target id) -> whether the current document asked for it
_SCRIPTS: dict[str, dict[str, bool]] = {}
_RESTORED: set[str] = set()  # tabs whose document came back from the back/forward cache

# Plain loops and no JSON: in a worker there is no isolated world, so as little of its own code as can be runs.
_TIMING_JS = """(() => {
  const all = performance.getEntriesByType('resource'), out = [];
  for (let i = 0; i < all.length; i++) {
    const e = all[i], s = e.responseStatus;
    if (s === 401 || s === 403 || s === 429 || s === 503) out[out.length] = [e.name, s, e.initiatorType];
  }
  return [performance.timeOrigin, all.length, out];
})()"""


def forget(keys: set[str]) -> None:
    for key in keys:
        _SEEN.pop(key, None)
        _SCRIPTS.pop(key, None)
        _RESTORED.discard(key)


def watch(tab: Any) -> None:
    """Remember this tab's refused responses from now on. Safe to call before every navigation: the handler is added
    once, and again when something dropped it (nodriver's remove_handler drops an event's whole list)."""
    handlers = getattr(tab, "_mcp_refused_handlers", None)
    if handlers is None:
        key = target_key(tab)
        handlers = tab._mcp_refused_handlers = ((cdp_network.ResponseReceived, _on_response(key)),
                                                (cdp_page.FrameNavigated, _on_navigated(key)),
                                                (cdp_network.RequestWillBeSent, _on_request(key)))
    for event, handler in handlers:
        if handler not in tab.handlers.get(event, ()):
            tab.add_handler(event, handler)


def _on_response(key: str):
    def on_response(event: Any, _tab: Any = None) -> None:
        with contextlib.suppress(Exception):
            response = event.response
            is_main = event.type_.value == "Document" and str(event.frame_id) == key
            if is_main:
                _SEEN.pop(key, None)  # a new document
                _SCRIPTS[key] = dict.fromkeys(_SCRIPTS.get(key, ()), False)
                _RESTORED.discard(key)
                return
            if response.status not in STATUSES:
                return
            mitigated = None
            for name, value in dict(response.headers or {}).items():
                if str(name).lower() == "cf-mitigated":
                    mitigated = str(value).strip().lower()
            kept = _SEEN.setdefault(key, {})
            url = str(response.url)
            if url in kept or len(kept) < _KEPT:
                kept[url] = (str(event.loader_id), int(response.status), mitigated, event.type_.value.lower())
    return on_response


def _on_request(key: str):
    def on_request(event: Any, _tab: Any = None) -> None:
        with contextlib.suppress(Exception):
            request = str(event.request_id)
            # A worker's script request (and a document's) is named by a target id, any other "process.number".
            if "." not in request and event.type_.value != "Document":
                kept = _SCRIPTS.setdefault(key, {})
                kept[request] = True  # the event carries no loader for a worker's script (Chrome 159)
                if len(kept) > _KEPT:
                    del kept[next(iter(kept))]
    return on_request


def _on_navigated(key: str):
    def on_navigated(event: Any, _tab: Any = None) -> None:
        with contextlib.suppress(Exception):
            if str(event.frame.id_) == key and event.type_.value == "BackForwardCacheRestore":
                _SEEN.pop(key, None)
                _RESTORED.add(key)
    return on_navigated


def _origin(url: str) -> Optional[tuple[str, str, int]]:
    with contextlib.suppress(ValueError):
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.hostname:
            return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    return None


def worth_naming(url: str, status: int, mitigated: Optional[str], kind: str, origin: Any) -> bool:
    """A same-origin refusal: any with cf-mitigated; without it a 403 or 429 on fetch, XHR, script or wasm.
    Never the favicon."""
    if origin is None or _origin(url) != origin or status not in STATUSES:
        return False
    path = urlsplit(url).path.lower()
    if path.endswith("/favicon.ico"):
        return False
    if mitigated is not None:
        return True
    return status in _PLAIN_STATUSES and (kind in _PLAIN_TYPES or path.endswith(".wasm"))


def _timing_rows(value: Any, origin: Any, *, worker: bool) -> tuple[list[dict], bool]:
    """The refusals in one resource timing list worth naming, and whether the list is full."""
    _, count, entries = value
    rows = []
    for url, status, initiator in entries:
        kind = {"xmlhttprequest": "xhr"}.get(initiator, initiator)
        if worker and kind == "other":
            kind = "script"  # importScripts and a nested worker's script
        if worth_naming(url, status, None, kind, origin):
            rows.append({"url": url, "status": status, "mitigated": None, "worker": worker})
    return rows, count >= _TIMING_FULL


async def _read_workers(ws_url: str, page_id: str, old: set[str]) -> tuple[list[Any], list[str]]:
    """(each answering worker's [timeOrigin, entry count, refused entries], the ids of those that did not). Those
    in `old` are left alone: one frozen with an earlier page never answers. Workers are
    reached through a second session of the page (one attached from the browser never answered, Chrome 159) with
    auto-attach that does not pause; the sessions end with this connection."""
    try:
        from websockets.asyncio.client import connect
    except ImportError:  # websockets < 13
        from websockets import connect  # type: ignore[no-redef]
    async with connect(ws_url, max_size=None, ping_interval=None, open_timeout=2, close_timeout=1) as ws:
        waiting: dict[int, asyncio.Future] = {}
        sessions: dict[str, str] = {}  # worker target -> session
        number = 0

        async def send(method: str, params: dict, session: Optional[str] = None) -> dict:
            nonlocal number
            number += 1
            message: dict[str, Any] = {"id": number, "method": method, "params": params}
            if session:
                message["sessionId"] = session
            future = waiting[number] = asyncio.get_running_loop().create_future()
            await ws.send(json.dumps(message))
            return await future

        async def reader() -> None:
            async for raw in ws:
                reply = json.loads(raw)
                if reply.get("method") == "Target.attachedToTarget":
                    params = reply["params"]
                    if params["targetInfo"]["type"] == "worker":
                        sessions.setdefault(params["targetInfo"]["targetId"], params["sessionId"])
                future = waiting.pop(reply.get("id"), None)
                if future is not None and not future.done():
                    future.set_result(reply)

        attach = {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True,
                  "filter": [{"type": "worker", "exclude": False}, {"exclude": True}]}

        async def nested(session: str) -> None:
            # A worker another worker started is listed only by auto-attach on its parent's session.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(send("Target.setAutoAttach", attach, session), _WORKER_SECONDS / 2)

        async def one(session: str) -> Any:
            with contextlib.suppress(Exception):
                reply = await asyncio.wait_for(send(
                    "Runtime.evaluate", {"expression": _TIMING_JS, "returnByValue": True}, session), _WORKER_SECONDS)
                return reply["result"]["result"]["value"]
            return None

        reading = asyncio.ensure_future(reader())
        try:
            attached = await send("Target.attachToTarget", {"targetId": page_id, "flatten": True})
            await send("Target.setAutoAttach", attach, attached["result"]["sessionId"])
            asked: set[str] = set()
            while len(asked) < _WORKERS:
                more = [i for i in sessions if i not in asked and i not in old][:_WORKERS - len(asked)]
                if not more:
                    break
                asked.update(more)
                await asyncio.gather(*(nested(sessions[i]) for i in more))
            ids = [i for i in sessions if i not in old][:_WORKERS]
            read = await asyncio.gather(*(one(sessions[i]) for i in ids))
            answered = [value for value in read if value is not None]
            unread = [i for i, value in zip(ids, read) if value is None]
            return answered, unread + [i for i in sessions if i not in old][_WORKERS:]
        finally:
            reading.cancel()


async def _page_timing(tab: Any) -> Any:
    from . import server as _srv
    with contextlib.suppress(Exception):
        return await _srv.evaluate_isolated(tab, _TIMING_JS, allow_page_world=False)
    return None


async def _workers_of(tab: Any) -> list[str]:
    """The ids of the dedicated workers Chrome lists for the tab. Empty also when that is not known: then nothing
    is said about workers."""
    key = target_key(tab)
    with contextlib.suppress(Exception):
        targets = await tab.send(cdp_target.get_targets())
        return [str(t.target_id) for t in targets if t.type_ == "worker" and str(t.parent_frame_id or "") == key]
    return []


async def _worker_rows(tab: Any, browser: Any, origin: Any, born: float, old: set[str]) -> tuple[list[dict], list[str]]:
    """Refusals the dedicated workers of the current document got, and what could not be read."""
    key = target_key(tab)
    try:
        read, silent = await _read_workers(browser.websocket_url, key, old)
    except Exception:
        return [], ["the page's workers could not be read, so refusals there were not measured"]
    rows: list[dict] = []
    full = False
    # A worker of an earlier document, kept with it in the back/forward cache, started before this one did.
    current = [value for value in read if value[0] >= born - 1]
    for value in current:
        found, was_full = _timing_rows(value, origin, worker=True)
        rows += found
        full = full or was_full
    notes = []
    # One that did not answer is said only when this document is known to have started it.
    unread = sum(_SCRIPTS.get(key, {}).get(i, False) for i in silent)
    if unread:
        notes.append(f"{unread} of the page's {unread + len(current)} worker(s) could not be read, so refusals "
                     f"there were not measured")
    if full:
        notes.append("a worker's list of requests is full, so later refusals there were not measured")
    return rows, notes


async def _gather(tab: Any, browser: Any, page_timing: bool) -> Optional[str]:
    reply, workers = await asyncio.gather(tab.send(cdp_page.get_frame_tree()), _workers_of(tab))
    frame = reply.frame
    origin = _origin(frame.url)
    if origin is None:
        return None
    loader = str(frame.loader_id)
    key = target_key(tab)
    seen = [{"url": url, "status": status, "mitigated": mitigated, "worker": False}
            for url, (at, status, mitigated, kind) in list(_SEEN.get(key, {}).items())
            if at == loader and worth_naming(url, status, mitigated, kind, origin)]
    # A restored document is older than the workers of the pages left since, so none is read there.
    old = {i for i, current in _SCRIPTS.get(key, {}).items() if not current}
    workers_there = bool(set(workers) - old) and key not in _RESTORED
    page, rows, notes = [], [], []
    if page_timing or workers_there:
        timing = await _page_timing(tab)
        if timing is not None:
            if page_timing:
                page = _timing_rows(timing, origin, worker=False)[0]
            if workers_there:
                rows, notes = await _worker_rows(tab, browser, origin, timing[0], old)
        elif workers_there:
            notes = ["the page's workers could not be read, so refusals there were not measured"]
    return sentence(seen + page + rows, notes)


def sentence(rows: list[dict], notes: list[str]) -> Optional[str]:
    """One line: each URL once (the first source wins, and the events come first), at most three of them."""
    unique: dict[str, dict] = {}
    for row in rows:
        unique.setdefault(row["url"], row)
    parts = []
    for row in list(unique.values())[:_SHOWN]:
        url = str(mask_url(row["url"]))
        if len(url) > _URL_CHARS:
            url = url[:_URL_CHARS] + "..."
        text = f"{url} {row['status']}"
        mitigated = row["mitigated"]
        if mitigated is not None:
            text += f" cf-mitigated={mitigated}" if re.fullmatch(r"[\w-]{1,32}", mitigated) else " with cf-mitigated"
        if row["worker"]:
            text += " (in a worker, response headers not read)"
        parts.append(text)
    out = []
    if unique:
        more = len(unique) - len(parts)
        head = ("1 same-origin request was refused" if len(unique) == 1
                else f"{len(unique)} same-origin requests were refused")
        out.append(f"{head}: " + "; ".join(parts) + (f"; and {more} more" if more else ""))
    out += notes
    return ". ".join(out) or None


async def line(tab: Any, browser: Any, *, page_timing: bool = True) -> Optional[str]:
    """What was refused on the tab's current document, or None. Never raises; bounded.

    page_timing: also read the page's resource timing, for a tab whose events were not watched from the start.
    A navigation tool watched them, and leaves it out."""
    with contextlib.suppress(Exception):
        return await asyncio.wait_for(_gather(tab, browser, page_timing), _TOTAL_SECONDS)
    return None
