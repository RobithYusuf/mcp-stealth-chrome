"""target_release.release_targets: each target has its own bound, so one that never answers does not
take the time of those after it. A local websocket server plays the browser."""
import json
import threading
import time

import pytest

from mcp_stealth_chrome import target_release


@pytest.fixture
def browser():
    from websockets.sync.server import serve
    calls = []
    state = {"stuck": {"B"}}

    def handler(ws):
        sessions = {}
        for raw in ws:
            msg = json.loads(raw)
            method, mid, params = msg["method"], msg["id"], msg.get("params") or {}
            calls.append((method, params.get("targetId") or msg.get("sessionId")))
            if method == "Target.getTargets":
                out = {"targetInfos": [{"targetId": t, "type": "iframe"} for t in ("A", "B", "C")]}
            elif method == "Target.attachToTarget":
                tid = params["targetId"]
                if tid in state["stuck"]:
                    continue  # never answers
                sessions["s" + tid] = tid
                out = {"sessionId": "s" + tid}
            else:
                out = {}
            ws.send(json.dumps({"id": mid, "result": out}))

    server = serve(handler, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"ws://127.0.0.1:{server.socket.getsockname()[1]}", calls, state
    server.shutdown()


def test_a_target_that_never_answers_does_not_take_the_others_time(browser, monkeypatch):
    url, calls, _ = browser
    monkeypatch.setattr(target_release, "PER_TARGET_SECONDS", 0.4)
    began = time.monotonic()
    left = target_release.release_every_target(url, 5.0)
    took = time.monotonic() - began
    assert took < 2.5, took  # not the whole 5 s budget
    assert "1 target(s) not released: B" in left, left
    assert [t for m, t in calls if m == "Target.attachToTarget"] == ["A", "B", "C"]
    assert ("Runtime.runIfWaitingForDebugger", "sC") in calls  # the target after the stuck one was released


def test_every_target_released_says_nothing(browser, monkeypatch):
    url, calls, state = browser
    state["stuck"].clear()
    assert target_release.release_every_target(url, 5.0) == ""


def test_chromes_own_extension_workers_are_left_asleep():
    """Attaching starts a sleeping one: three took up to 3.4 s of a server's exit."""
    from websockets.sync.server import serve
    own = f"chrome-extension://{target_release.BUILT_IN_EXTENSIONS[0]}/worker.js"
    infos = [{"targetId": "own", "type": "service_worker", "url": own},
             {"targetId": "site", "type": "service_worker", "url": "https://site.test/sw.js"},
             {"targetId": "other", "type": "service_worker", "url": "chrome-extension://" + "a" * 32 + "/w.js"},
             {"targetId": "page", "type": "page", "url": own}]
    attached = []

    def handler(ws):
        for raw in ws:
            msg = json.loads(raw)
            if msg["method"] == "Target.attachToTarget":
                attached.append(msg["params"]["targetId"])
            ws.send(json.dumps({"id": msg["id"], "result": {"targetInfos": infos, "sessionId": "s"}}))

    server = serve(handler, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}"
        assert target_release.release_every_target(url, 5.0) == ""
        assert attached == ["site", "other", "page"]
    finally:
        server.shutdown()
