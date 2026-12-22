"""Keep shared and service workers coherent with the page's launch identity.

Chrome's process-level ``--user-agent`` does not populate high-entropy UA hints in
shared and service workers.  This module owns a separate browser CDP connection and
holds those workers with ``waitForDebuggerOnStart`` long enough to apply the same
Network.setUserAgentOverride as the page sessions.  It fails open: every held target
is released on setup errors, timeouts, socket errors and shutdown.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import socket
import sys
import threading
import time
import types
from typing import Any, Callable, Optional

from . import process_pause, target_release
from .identity import chrome_version, ua_override_fields

_HELD_TYPES = {"service_worker", "shared_worker"}
# Extensions Chrome ships inside itself. Their service workers sleep after about 30 s idle, and an
# attached session keeps them awake: three processes, about 220 MB, for the life of every browser.
# No page reads their client hints, so they are run and let go. A person's own extension is not here.
_BUILT_IN_EXTENSIONS = ("nkeimhogjdpnpccoofpliimaahmaaome", "admccjkmockfdflocgggjfgdacdodkdf",
                        "fignfifoniblkonapihmkfakmlgkbkcf")


def _is_built_in(info: dict) -> bool:
    url = str(info.get("url") or "")
    return info.get("type") == "service_worker" and url.startswith(
        tuple(f"chrome-extension://{one}/" for one in _BUILT_IN_EXTENSIONS))


def _page_holder(ws_url: str) -> bool:
    """Whether block_ads or body saving runs on this browser: each holds every new page and
    runs it once its own setup is in place (and releases it on its own failure paths)."""
    from . import body_saver
    probe = types.SimpleNamespace(websocket_url=ws_url)
    with contextlib.suppress(Exception):
        if body_saver.saver_for(probe) is not None:
            return True
    # Imported only by a launch with block_ads: not loaded means no blocker.
    adblock = sys.modules.get(f"{__package__}.adblock")
    with contextlib.suppress(Exception):
        if adblock is not None and adblock.blocker_for(probe) is not None:
            return True
    return False
SETUP_DEADLINE = 2.0
START_DEADLINE = 5.0
SEND_DEADLINE = 2.0
SHUTDOWN_BUDGET = 4.0


class _Runner:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.lock = threading.Lock()
        self.beat = time.monotonic()
        self.broken: Optional[str] = None
        started = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(self.loop)
            self.loop.call_soon(started.set)
            self.loop.create_task(self._heartbeat())
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, name="mcp-stealth-worker-identity", daemon=True)
        self.thread.start()
        started.wait(5)

    async def _heartbeat(self) -> None:
        while True:
            with self.lock:
                self.beat = time.monotonic()
            await asyncio.sleep(0.2)

    def problem(self) -> Optional[str]:
        if not self.thread.is_alive():
            return "the worker identity thread ended"
        if not self.loop.is_running():
            return "the worker identity event loop stopped"
        with self.lock:
            beat = self.beat
        silent = process_pause.quiet_for(beat)  # a pause of the whole process is not this connection's
        if silent > 3.0:
            return f"the worker identity connection stopped answering for {silent:.1f} s"
        return None

    def usable(self) -> bool:
        with self.lock:
            broken = self.broken
        return broken is None and self.problem() is None


_RUNNER: Optional[_Runner] = None
_RUNNER_LOCK = threading.Lock()


def _runner() -> _Runner:
    global _RUNNER
    with _RUNNER_LOCK:
        if _RUNNER is None or not _RUNNER.usable():
            _RUNNER = _Runner()
        return _RUNNER


async def _on_runner(runner: _Runner, coro: Any, timeout: float) -> Any:
    future = asyncio.run_coroutine_threadsafe(coro, runner.loop)
    return await asyncio.wait_for(asyncio.wrap_future(future), timeout)


_LOCK = threading.Lock()
_LIVE: dict[str, "WorkerIdentity"] = {}
_ENDED: "collections.OrderedDict[str, dict]" = collections.OrderedDict()
_NOTICES: dict[str, list[str]] = {}
_WATCHDOG: Optional[threading.Thread] = None


def _ws_url(browser: Any) -> Optional[str]:
    with contextlib.suppress(Exception):
        value = browser.websocket_url
        return str(value) if value else None
    return None


def _browser_answers(ws_url: str, timeout: float) -> bool:
    return target_release.browser_answers(ws_url, timeout)


def _release_every_target(ws_url: str, budget: float) -> str:
    return target_release.release_every_target(ws_url, budget, thread_name="worker-identity-release")


def _ensure_watchdog() -> None:
    global _WATCHDOG
    process_pause.ensure_started()
    with _LOCK:
        if _WATCHDOG is not None and _WATCHDOG.is_alive():
            return
        _WATCHDOG = threading.Thread(target=_watchdog_loop, name="mcp-stealth-worker-identity-watchdog",
                                     daemon=True)
        _WATCHDOG.start()


def _watchdog_loop() -> None:
    while True:
        time.sleep(0.25)
        with _LOCK:
            workers = list(_LIVE.values())
        for worker in workers:
            with contextlib.suppress(Exception):
                problem = worker.stall_reason()
                if problem:
                    worker.fail_open(f"watchdog: {problem}")


def _metadata_params(hints: dict[str, Any]) -> dict[str, Any]:
    """Convert identity.py's snake-case fields to raw CDP JSON fields."""
    def brands(name: str) -> list[dict[str, str]]:
        return [{"brand": item["brand"], "version": item["version"]}
                for item in hints.get(name, [])]

    return {
        "brands": brands("brands"),
        "fullVersionList": brands("full_version_list"),
        "fullVersion": hints.get("full_version", ""),
        "platform": hints.get("platform", ""),
        "platformVersion": hints.get("platform_version", ""),
        "architecture": hints.get("architecture", ""),
        "model": hints.get("model", ""),
        "mobile": bool(hints.get("mobile", False)),
        "bitness": hints.get("bitness", ""),
        "wow64": bool(hints.get("wow64", False)),
        "formFactors": list(hints.get("form_factors") or []),
    }


def _override_params(fields: dict[str, Any]) -> dict[str, Any]:
    params: dict[str, Any] = {"userAgent": fields["user_agent"]}
    for source, target in (("accept_language", "acceptLanguage"), ("platform", "platform")):
        if fields.get(source):
            params[target] = fields[source]
    if fields.get("user_agent_metadata"):
        params["userAgentMetadata"] = _metadata_params(fields["user_agent_metadata"])
    return params


class Pending:
    def __init__(self, headless: bool, fingerprint: dict[str, Any], product: str) -> None:
        self.headless = headless
        self.fingerprint = dict(fingerprint or {})
        self.product = product


def needed(headless: bool, fingerprint: Optional[dict[str, Any]]) -> bool:
    """Whether this launch uses a process UA that needs worker setup."""
    return bool(headless or (fingerprint or {}).get("user_agent"))


def begin(headless: bool, fingerprint: Optional[dict[str, Any]], product: str) -> Optional[Pending]:
    if not needed(headless, fingerprint):
        return None
    return Pending(headless, fingerprint or {}, product)


class WorkerIdentity:
    SETUP_DEADLINE = SETUP_DEADLINE

    def __init__(self, ws_url: str, instance_id: str, session_key: str, pending: Pending,
                 runner: Optional[_Runner] = None) -> None:
        self.ws_url = ws_url
        self.instance_id = instance_id
        self.session_key = session_key
        self.pending = pending
        self.runner = runner
        self.ws: Any = None
        self._sock: Any = None
        self._reader: Optional[asyncio.Task] = None
        self._setups: set[asyncio.Task] = set()
        self._pending: dict[int, Callable[[dict], None]] = {}
        self._next_id = 0
        self.waiting_targets: dict[str, float] = {}
        self.sessions: set[str] = set()
        self.started_at = time.time()
        self.ended_at: Optional[float] = None
        self.end_reason: Optional[str] = None
        self.override: Optional[dict[str, Any]] = None
        self.seen = 0
        self.overridden = 0
        self.let_go = 0  # workers of Chrome's own extensions, run and detached
        self.errors: collections.deque[str] = collections.deque(maxlen=5)
        self._lock = threading.Lock()

    def ended(self) -> bool:
        with self._lock:
            return self.ended_at is not None

    def _end(self, reason: str) -> bool:
        with self._lock:
            if self.ended_at is not None:
                return False
            self.ended_at, self.end_reason = time.time(), reason
            return True

    def stall_reason(self) -> Optional[str]:
        if self.ended():
            return None
        if self.runner is not None:
            problem = self.runner.problem()
            if problem:
                return problem
        with self._lock:
            oldest = min(self.waiting_targets.values(), default=None)
        if oldest is not None and process_pause.quiet_for(oldest) > 3.0:
            return f"a shared or service worker waited {process_pause.quiet_for(oldest):.1f} s to start"
        return None

    async def _send(self, method: str, params: Optional[dict] = None,
                    sid: Optional[str] = None, wait: bool = True, timeout: float = 10.0) -> dict:
        self._next_id += 1
        msg_id = self._next_id
        message: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if sid:
            message["sessionId"] = sid
        future: Optional[asyncio.Future] = None
        if wait:
            future = asyncio.get_running_loop().create_future()

            def settle(reply: dict) -> None:
                if not future.done():
                    future.set_result(reply)
            self._pending[msg_id] = settle
        else:
            self._pending[msg_id] = lambda _reply: None
        await asyncio.wait_for(self.ws.send(json.dumps(message)), SEND_DEADLINE)
        if future is None:
            return {}
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(msg_id, None)

    async def start(self) -> None:
        if self.ended():
            raise RuntimeError(self.end_reason or "ended before it started")
        try:
            from websockets.asyncio.client import connect
        except ImportError:  # websockets < 13
            from websockets import connect  # type: ignore[no-redef]
        self.ws = await asyncio.wait_for(
            connect(self.ws_url, max_size=None, ping_interval=None, open_timeout=10), 15)
        with contextlib.suppress(Exception):
            self._sock = self.ws.transport.get_extra_info("socket")
        if self.ended():
            await self.ws.close()
            raise RuntimeError(self.end_reason or "ended while it was starting")
        self._reader = asyncio.ensure_future(self._read())
        version = await self._send("Browser.getVersion")
        result = version.get("result") or {}
        user_agent = str(result.get("userAgent") or "")
        product = str(result.get("product") or "")
        real_version = chrome_version(product) or chrome_version(user_agent)
        fields = ua_override_fields(user_agent, real_version, self.pending.fingerprint,
                                    product=("Brave" if self.pending.product == "brave" else "Google Chrome"),
                                    headless=self.pending.headless)
        if fields is None:
            raise RuntimeError("the launch identity did not produce a Chrome UA override")
        self.override = _override_params(fields)
        reply = await self._send("Target.setAutoAttach", {
            "autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True,
            "filter": [{"type": "service_worker", "exclude": False},
                       {"type": "shared_worker", "exclude": False},
                       # Pages too, only to let them go: a window.open popup waits for
                       # runIfWaitingForDebugger from every client holding targets, so with pages
                       # filtered out a popup and its opener froze (daily_driver's #pop click).
                       {"type": "page", "exclude": False}, {"exclude": True}],
        })
        if "error" in reply:
            raise RuntimeError(f"Target.setAutoAttach: {(reply['error'] or {}).get('message')}")
        deadline = time.monotonic() + START_DEADLINE
        while self._setups and time.monotonic() < deadline:
            await asyncio.wait(list(self._setups), timeout=max(0.0, deadline - time.monotonic()))
        if self._setups:
            for task in list(self._setups):
                task.cancel()
            await asyncio.gather(*self._setups, return_exceptions=True)

    async def _read(self) -> None:
        reason = "its connection to the browser ended"
        try:
            async for raw in self.ws:
                try:
                    message = json.loads(raw)
                except ValueError:
                    continue
                if "id" in message:
                    callback = self._pending.pop(message["id"], None)
                    if callback is not None:
                        with contextlib.suppress(Exception):
                            callback(message)
                    continue
                if message.get("method") == "Target.attachedToTarget":
                    task = asyncio.ensure_future(self._on_attached(message.get("params") or {}))
                    self._setups.add(task)
                    task.add_done_callback(self._setups.discard)
                elif message.get("method") == "Target.detachedFromTarget":
                    sid = str((message.get("params") or {}).get("sessionId") or "")
                    with self._lock:
                        self.sessions.discard(sid)
                        self.waiting_targets.pop(sid, None)
        except Exception as exc:
            reason = f"its connection to the browser failed ({type(exc).__name__}: {exc})"
        finally:
            for callback in list(self._pending.values()):
                with contextlib.suppress(Exception):
                    callback({"error": {"message": "connection closed"}})
            self._pending.clear()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.ws.close(), 2)
            if self._end(reason):
                alive = await asyncio.to_thread(_browser_answers, self.ws_url, 1.0)
                if alive:
                    self._note_release(await asyncio.to_thread(_release_every_target, self.ws_url, 5.0))
                else:
                    self._note_release("the browser is gone")
                _forget(self, notice=alive)

    async def _on_attached(self, params: dict) -> None:
        sid = str(params.get("sessionId") or "")
        info = params.get("targetInfo") or {}
        kind = str(info.get("type") or "")
        built_in = _is_built_in(info)
        held = kind in _HELD_TYPES and not built_in
        with self._lock:
            if held:
                self.seen += 1
                self.sessions.add(sid)
            self.let_go += built_in
            if params.get("waitingForDebugger"):
                self.waiting_targets[sid] = time.monotonic()
        try:
            if held:
                if self.override is None:
                    raise RuntimeError("worker identity override was not measured")
                await asyncio.wait_for(self._apply(sid), self.SETUP_DEADLINE)
                with self._lock:
                    self.overridden += 1
        except Exception as exc:
            with self._lock:
                self.errors.append(f"{kind}: {type(exc).__name__}: {exc}"[:180])
        finally:
            # How a new page waits (measured, Chrome 158). A popup that can script its opener is
            # paused while any client auto-attaches with waitForDebuggerOnStart, even one whose
            # filter leaves pages out, and goes on at the first run from any client: run here
            # first, a popup held by block_ads or body saving sent its requests before their
            # Fetch rules were in place, so it is run here only when neither runs on this browser.
            # Any other new page waits for this client's own run: detached without one, a
            # target=_blank tab never loaded. Those are always run.
            shares_opener = kind == "page" and bool(info.get("canAccessOpener"))
            if not shares_opener or not _page_holder(self.ws_url):
                with contextlib.suppress(Exception):
                    await self._send("Runtime.runIfWaitingForDebugger", {}, sid, wait=False)
            if not held:
                # A page and a built-in extension need nothing from this client; a worker keeps its session, since
                # detaching drops the override.
                with contextlib.suppress(Exception):
                    await self._send("Target.detachFromTarget", {"sessionId": sid}, wait=False)
            with self._lock:
                self.waiting_targets.pop(sid, None)

    async def _apply(self, sid: str) -> None:
        reply = await self._send("Network.setUserAgentOverride", self.override, sid,
                                 timeout=self.SETUP_DEADLINE)
        if "error" in reply:
            raise RuntimeError(f"Network.setUserAgentOverride: {(reply['error'] or {}).get('message')}")
        extra = self._extra_accept_language()
        if extra:
            reply = await self._send("Network.setExtraHTTPHeaders", {"headers": {"Accept-Language": extra}}, sid,
                                     timeout=self.SETUP_DEADLINE)
            if "error" in reply:
                raise RuntimeError(f"Network.setExtraHTTPHeaders: {(reply['error'] or {}).get('message')}")

    def _extra_accept_language(self) -> str:
        # ua_override_fields keeps this separate because Chrome itself generates weighted headers.
        language = self.pending.fingerprint.get("accept_language") or ""
        if not language:
            return ""
        from .identity import default_accept_language, navigator_languages
        tags = navigator_languages(language)
        wanted = ",".join(part.strip() for part in language.split(",") if part.strip())
        return wanted if wanted != default_accept_language(tags) else ""

    async def _release_all(self) -> None:
        with self._lock:
            waiting = list(self.waiting_targets)
            sessions = list(self.sessions)
        for sid in waiting:
            with contextlib.suppress(Exception):
                await self._send("Runtime.runIfWaitingForDebugger", {}, sid, wait=False)
        with contextlib.suppress(Exception):
            await self._send("Target.setAutoAttach", {"autoAttach": False,
                                                      "waitForDebuggerOnStart": False}, wait=False)
        for task in list(self._setups):
            task.cancel()
        for sid in sessions:
            with contextlib.suppress(Exception):
                await self._send("Target.detachFromTarget", {"sessionId": sid}, wait=False)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.ws.close(), 1)

    def _shut_socket(self) -> None:
        if self._sock is not None:
            with contextlib.suppress(Exception):
                self._sock.shutdown(socket.SHUT_RDWR)

    def _note_release(self, text: str) -> None:
        if text:
            with self._lock:
                self.end_reason = f"{self.end_reason}; {text}"

    def fail_open(self, reason: str, notice: bool = True) -> None:
        """Release everything this connection holds and forget it, from any thread but the
        runner's. `notice` False when the caller already says it (the launch note)."""
        if not self._end(reason):
            return
        runner = self.runner
        if runner is not None and runner.problem() is None:
            with contextlib.suppress(Exception):
                asyncio.run_coroutine_threadsafe(self._release_all(), runner.loop).result(2.0)
        self._shut_socket()
        self._note_release(_release_every_target(self.ws_url, 5.0))
        _forget(self, notice=notice)

    async def stop(self, reason: str) -> None:
        if not self._end(reason):
            return
        try:
            await self._release_all()
        except Exception as exc:
            self._shut_socket()
            self._note_release(await asyncio.to_thread(_release_every_target, self.ws_url, 5.0))
            self._note_release(f"clean release failed ({type(exc).__name__}: {exc})")
        else:
            self._shut_socket()
        _forget(self, notice=False)

    def report(self) -> dict:
        with self._lock:
            out = {
                "instance": self.instance_id,
                "active": self.ended_at is None,
                "state": "armed" if self.ended_at is None else "stopped",
                "workers_seen": self.seen,
                "workers_overridden": self.overridden,
                "built_in_let_go": self.let_go,
            }
            if self.errors:
                out["errors"] = list(self.errors)
            if self.end_reason:
                out["end_reason"] = self.end_reason
            if self.ended_at is not None:
                out["ended_at"] = time.strftime("%H:%M:%S", time.localtime(self.ended_at))
            return out


def _forget(worker: WorkerIdentity, notice: bool = False) -> None:
    report = worker.report()
    with _LOCK:
        _LIVE.pop(worker.ws_url, None)
        _ENDED[worker.ws_url] = report
        while len(_ENDED) > 20:
            _ENDED.popitem(last=False)
        if notice:
            _NOTICES.setdefault(worker.session_key, []).append(
                "worker identity stopped; new shared and service workers may not match "
                f"({report.get('end_reason') or 'unknown reason'})")


def result_notice(session_key: str, result: str) -> str:
    with _LOCK:
        notes = _NOTICES.pop(session_key, [])
    if not notes:
        return result
    text = "; ".join(notes)
    if result.startswith("{"):
        with contextlib.suppress(Exception):
            data = json.loads(result)
            if isinstance(data, dict):
                data["worker_identity_stopped"] = text
                return json.dumps(data, indent=2)
    return f"{result}\n[{text}]"


def _worker_for(browser: Any) -> Optional[WorkerIdentity]:
    ws_url = _ws_url(browser) if browser is not None else None
    if not ws_url:
        return None
    with _LOCK:
        found = _LIVE.get(ws_url)
    return found if found is not None and not found.ended() else None


async def attach(pending: Optional[Pending], browser: Any, instance_id: str, session_key: str) -> str:
    if pending is None:
        return ""
    ws_url = _ws_url(browser)
    if not ws_url:
        return " [worker identity: NOT applied, the browser's debugging address is unknown]"
    runner = _runner()
    worker = WorkerIdentity(ws_url, instance_id, session_key, pending, runner)
    with _LOCK:
        _LIVE[ws_url] = worker
    _ensure_watchdog()
    started = asyncio.ensure_future(_on_runner(runner, worker.start(), START_DEADLINE + 3))
    try:
        while not started.done() and not worker.ended():
            await asyncio.wait({started}, timeout=0.25)
        if not started.done():
            started.cancel()
        if worker.ended():
            raise RuntimeError(worker.end_reason)
        started.result()
    except (Exception, asyncio.CancelledError) as exc:
        # Cancelled too (the launch was, or the setup on the runner): a worker left registered
        # here kept its socket and could keep targets held. Released in a thread, off this loop.
        cancelled = isinstance(exc, asyncio.CancelledError)
        why = "its setup was cancelled" if cancelled else (str(exc) or type(exc).__name__)
        started.cancel()
        await asyncio.to_thread(worker.fail_open, why, False)
        task = asyncio.current_task()
        if cancelled and task is not None and task.cancelling():
            raise  # the caller's own cancellation goes on
        return f" [worker identity: NOT applied, {why}; targets were released]"
    return (f" [worker identity: armed; {worker.seen} worker target(s) observed, "
            f"{worker.overridden} received the identity; failures remain possible]")


async def ensure(browser: Any, headless: bool, fingerprint: Optional[dict[str, Any]], product: str,
                 instance_id: str, session_key: str) -> str:
    """Arm the worker connection only when this browser does not already have one."""
    if _worker_for(browser) is not None:
        return ""
    return await attach(begin(headless, fingerprint, product), browser, instance_id, session_key)


async def stop_for(browser: Any, reason: str) -> None:
    worker = _worker_for(browser)
    if worker is None or worker.runner is None:
        return
    with contextlib.suppress(Exception):
        await _on_runner(worker.runner, worker.stop(reason), 8.0)


def shutdown(reason: str = "the server is exiting") -> None:
    ends = time.monotonic() + SHUTDOWN_BUDGET
    with _LOCK:
        workers = list(_LIVE.values())
    running: list[tuple[WorkerIdentity, threading.Thread, dict[str, str]]] = []
    for worker in workers:
        if not worker._end(reason):
            continue
        worker._shut_socket()
        result: dict[str, str] = {}

        def release(w: WorkerIdentity = worker, out: dict[str, str] = result) -> None:
            out["left"] = _release_every_target(w.ws_url, max(0.5, SHUTDOWN_BUDGET - 1.0))

        thread = threading.Thread(target=release, name="worker-identity-exit-release", daemon=True)
        thread.start()
        running.append((worker, thread, result))
    for worker, thread, result in running:
        thread.join(max(0.0, ends - time.monotonic()))
        worker._note_release(result.get("left", "the release did not finish within the server's exit budget"))
        _forget(worker, notice=False)


def status(browsers: Optional[list[Any]] = None) -> dict:
    wanted = {_ws_url(browser) for browser in (browsers or []) if _ws_url(browser)}
    with _LOCK:
        live = [worker.report() for url, worker in _LIVE.items() if not wanted or url in wanted]
        ended = [report for url, report in _ENDED.items() if not wanted or url in wanted]
    return {"browsers": [*live, *ended]}
