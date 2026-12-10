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
