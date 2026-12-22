"""Worker identity CDP lifecycle and fail-open target release."""
from __future__ import annotations

import asyncio
import json

from mcp_stealth_chrome import worker_identity


class _Ws:
    def __init__(self, messages=()):
        self.messages = list(messages)
        self.sent = []

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.messages:
            return self.messages.pop(0)
        raise StopAsyncIteration

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    async def close(self):
        return None


def _worker():
    pending = worker_identity.Pending(True, {}, "chrome")
    worker = worker_identity.WorkerIdentity("ws://worker", "main", "session", pending)
    worker.override = {"userAgent": "ua", "userAgentMetadata": {}}
    worker.ws = _Ws()
    return worker


def test_override_error_starts_waiting_target(monkeypatch):
    worker = _worker()
    calls = []

    async def send(method, params=None, sid=None, wait=True, timeout=10.0):
        calls.append((method, sid))
        return {}

    async def fail(sid):
        raise RuntimeError("override refused")

    worker._send = send
    worker._apply = fail
    asyncio.run(worker._on_attached({
        "sessionId": "S1", "waitingForDebugger": True,
        "targetInfo": {"type": "service_worker", "targetId": "T1"},
    }))
    assert ("Runtime.runIfWaitingForDebugger", "S1") in calls
    assert not any(method == "Target.detachFromTarget" for method, _sid in calls)
    assert worker.errors and "override refused" in worker.errors[0]


def test_override_timeout_starts_waiting_target(monkeypatch):
    worker = _worker()
    calls = []

    async def send(method, params=None, sid=None, wait=True, timeout=10.0):
        calls.append((method, sid))
        return {}

    async def timeout(sid):
        raise asyncio.TimeoutError()

    worker._send = send
    worker._apply = timeout
    asyncio.run(worker._on_attached({
        "sessionId": "S1", "waitingForDebugger": True,
        "targetInfo": {"type": "shared_worker", "targetId": "T1"},
    }))
    assert ("Runtime.runIfWaitingForDebugger", "S1") in calls
    assert not any(method == "Target.detachFromTarget" for method, _sid in calls)
    assert worker.errors and "TimeoutError" in worker.errors[0]


def test_connection_end_releases_held_targets(monkeypatch):
    worker = _worker()
    worker.ws = _Ws()
    released = []
    monkeypatch.setattr(worker_identity, "_browser_answers", lambda _url, _timeout: True)
    monkeypatch.setattr(worker_identity, "_release_every_target",
                        lambda url, budget: released.append((url, budget)) or "")
    asyncio.run(worker._read())
    assert released == [("ws://worker", 5.0)]


def test_clean_stop_uses_own_release_without_fresh_scan(monkeypatch):
    worker = _worker()
    fresh = []

    async def release():
        return None

    worker._release_all = release
    monkeypatch.setattr(worker_identity, "_release_every_target",
                        lambda *args: fresh.append(args) or "")
    asyncio.run(worker.stop("closed"))
    assert fresh == []


def test_stop_fallback_releases_after_own_release_fails(monkeypatch):
    worker = _worker()
    fresh = []

    async def release():
        raise RuntimeError("socket failed")

    worker._release_all = release
    monkeypatch.setattr(worker_identity, "_release_every_target",
                        lambda *args: fresh.append(args) or "")
    asyncio.run(worker.stop("closed"))
    assert fresh == [("ws://worker", 5.0)]


class _Browser:
    websocket_url = "ws://attach-test"


def _attach_with(monkeypatch, on_runner):
    released = []
    monkeypatch.setattr(worker_identity, "_runner", lambda: None)
    monkeypatch.setattr(worker_identity, "_ensure_watchdog", lambda: None)
    monkeypatch.setattr(worker_identity, "_on_runner", on_runner)
    monkeypatch.setattr(worker_identity, "_release_every_target",
                        lambda url, budget: released.append(url) or "")
    pending = worker_identity.Pending(True, {"userAgent": "ua"}, "chrome")
    return pending, released


def test_a_setup_cancelled_on_the_runner_is_released_and_forgotten(monkeypatch):
    """The setup's own future cancelled (the runner's loop going away): a CancelledError is not
    an Exception, and it used to escape attach with the worker still registered."""
    async def cancelled(runner, coro, timeout):
        coro.close()
        raise asyncio.CancelledError()

    pending, released = _attach_with(monkeypatch, cancelled)
    note = asyncio.run(worker_identity.attach(pending, _Browser(), "main", "s-cancel"))
    assert "NOT applied, its setup was cancelled" in note, note
    assert released == ["ws://attach-test"]
    assert worker_identity._worker_for(_Browser()) is None
    assert "ws://attach-test" not in worker_identity._LIVE
    # The launch note says it already: no second notice on the next result.
    assert worker_identity.result_notice("s-cancel", "ok") == "ok"


def test_a_cancelled_launch_releases_the_worker_and_stays_cancelled(monkeypatch):
    async def hangs(runner, coro, timeout):
        coro.close()
        await asyncio.sleep(60)

    pending, released = _attach_with(monkeypatch, hangs)

    async def scenario():
        task = asyncio.ensure_future(worker_identity.attach(pending, _Browser(), "main", "s-launch"))
        await asyncio.sleep(0.3)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return "cancelled"
        return "returned"

    assert asyncio.run(scenario()) == "cancelled"
    assert released == ["ws://attach-test"]
    assert "ws://attach-test" not in worker_identity._LIVE


def test_a_worker_that_stopped_by_itself_is_said_on_the_next_result(monkeypatch):
    from mcp_stealth_chrome import _app, server  # noqa: F401  (server registers the filter)
    assert worker_identity.result_notice in _app.RESULT_FILTERS
    worker = _worker()
    worker.session_key = "s-notice"
    monkeypatch.setattr(worker_identity, "_release_every_target", lambda *args: "")
    worker.fail_open("watchdog: the runner stopped answering")
    text = worker_identity.result_notice("s-notice", "Navigated")
    assert "worker identity stopped" in text and "watchdog" in text, text
    assert worker_identity.result_notice("s-notice", "Navigated") == "Navigated"  # once


def test_chromes_own_extension_worker_is_run_and_let_go_once_started_and_any_other_is_kept(monkeypatch):
    """Held, it never slept: three processes and about 220 MB for the life of every browser. Let go
    in the moment it was run, it lost Chrome's Google voices in 4 of 7 launches (0.44.2)."""
    monkeypatch.setattr(worker_identity.target_release, "LET_GO_AFTER", 0)

    def attach(url, kind="service_worker"):
        worker, calls = _worker(), []

        async def send(method, params=None, sid=None, wait=True, timeout=10.0):
            calls.append((method, sid or (params or {}).get("sessionId")))
            return {}
        worker._send = send

        async def scenario():
            await worker._on_attached({"sessionId": "S1", "waitingForDebugger": True,
                                       "targetInfo": {"type": kind, "targetId": "T1", "url": url}})
            assert not worker.waiting_targets  # the watchdog has nothing to wait for meanwhile
            await asyncio.gather(*worker._letting_go)
        asyncio.run(scenario())
        return worker, calls
    built_in = worker_identity.target_release.BUILT_IN_EXTENSIONS[0]
    worker, calls = attach(f"chrome-extension://{built_in}/thunk.js")
    assert calls == [("Runtime.runIfWaitingForDebugger", "S1"), ("Runtime.evaluate", "S1"),
                     ("Target.detachFromTarget", "S1")]
    report = worker.report()
    assert (report["workers_seen"], report["built_in_let_go"]) == (0, 1) and not worker.sessions
    for url in ("https://site.test/sw.js", "chrome-extension://" + "a" * 32 + "/sw.js",
                f"https://site.test/chrome-extension://{built_in}/sw.js"):
        worker, calls = attach(url)
        assert ("Network.setUserAgentOverride", "S1") in calls, url
        assert not any(method == "Target.detachFromTarget" for method, _ in calls), url
        assert worker.report()["workers_overridden"] == 1 and worker.sessions == {"S1"}
