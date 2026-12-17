"""press_key inside workflow_run's repeat_until on real Chrome: what one press costs with and without the
page check, the loop default (not verified, and the result says so), and verify=True inside a loop.
Headless, ephemeral profile, loopback page only."""
import http.server
import json
import os
import threading

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# #hit counts keydowns the page received (trusted ones only); #shown changes the DOM on every key, #quiet
# changes nothing the tool can see.
PAGE = (
    "<!doctype html><title>keys</title><body><span id=shown>0</span><button id=go onclick=\"window.clicks=(window.clicks||0)+1;this.textContent='n'+window.clicks\">go</button>"
    "<script>window.keys=[];window.react=true;"
    "addEventListener('keydown',e=>{window.keys.push({k:e.key,t:e.isTrusted,at:performance.now()});"
    "if(window.react)document.getElementById('shown').textContent=window.keys.length;});</script></body>")


@pytest.fixture(scope="module")
def mcp():
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"http://localhost:{srv.server_port}/",
                        headless=True, persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()
    srv.shutdown()


def _reset(mcp, react=True):
    r = mcp.call("evaluate", expression=f"window.keys=[];window.react={str(react).lower()};"
                                         "document.getElementById('shown').textContent='0';0")
    assert not r.failed, r.text


def _press_ms(mcp, steps, n):
    reply = mcp.call("workflow_run", output="full", steps=steps)
    assert not reply.failed, reply.text
    done = [e for e in reply.json()["completed"] if e.get("tool") == "press_key"]
    assert len(done) == n
    return done


PRESS = {"tool": "press_key", "args": {"key": "ArrowLeft"}}


def _loop_presses(mcp, press, n=8):
    reply = mcp.call("workflow_run", output="full", steps=[
        {"repeat_until": {"value": "${iteration}", "gte": n - 1}, "max_iterations": n, "steps": [press]}])
    assert not reply.failed, reply.text
    done = [e for e in reply.json()["completed"] if e.get("tool") == "press_key"]
    assert len(done) == n
    return done


@e2e
def test_a_press_in_a_loop_costs_milliseconds_not_the_settle_wait_and_says_it_was_not_checked(mcp):
    _reset(mcp, react=False)  # a canvas game: the DOM does not change, so the check waits out settle_ms
    outside = _press_ms(mcp, [PRESS] * 3, 3)
    inside = _loop_presses(mcp, PRESS)
    out_ms = sorted(e["ms"] for e in outside)[1]
    in_ms = sorted(e["ms"] for e in inside)[len(inside) // 2]
    print(f"MEASURE press_key, page shows no change: outside a loop {out_ms} ms, in repeat_until {in_ms} ms")
    assert out_ms >= 900, outside  # the default outside a loop is unchanged: it watches for settle_ms
    assert in_ms < 150, inside
    assert all(e["result"].endswith("not verified: inside repeat_until (verify=True checks it)") for e in inside)
    assert all("effect not checked" in e["result"] for e in inside)
    # the page received every key, trusted
    read = mcp.call("workflow_run", steps=[{"tool": "evaluate", "args": {"expression": "window.keys"},
                                            "save_as": "keys"}])
    got = read.json()["vars"]["keys"]
    assert len(got) == 3 + len(inside) and all(k["t"] and k["k"] == "ArrowLeft" for k in got), got


@e2e
def test_verify_true_in_a_loop_checks_the_page_again(mcp):
    _reset(mcp, react=True)
    inside = _loop_presses(mcp, {"tool": "press_key", "args": {"key": "ArrowLeft", "verify": True}}, n=3)
    assert all("not verified" not in e["result"] and "effect not checked" not in e["result"] for e in inside)
    assert all("page" in e["result"] or "changed" in e["result"] or "change" in e["result"] for e in inside)


@e2e
def test_press_in_a_loop_on_a_reacting_page_before_and_after(mcp):
    _reset(mcp, react=True)
    before = _press_ms(mcp, [PRESS] * 5, 5)
    after = _loop_presses(mcp, PRESS, n=5)
    b = sorted(e["ms"] for e in before)[2]
    a = sorted(e["ms"] for e in after)[2]
    print(f"MEASURE press_key, page reacts: outside a loop {b} ms, in repeat_until {a} ms")
    assert a < b and a < 100


@e2e
def test_continue_on_error_and_unknown_keys_over_a_real_client(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", output="full", steps=[
        {"tool": "no_such_tool", "continue_on_error": True},
        {"tool": "evaluate", "args": {"expression": "'Error: x'"}, "save_as": "p", "continue_on_error": True},
        {"tool": "get_text", "args": {"selector": "${p.bbox.x}"}, "continue_on_error": True},
        {"foreach": [1, 2], "steps": [{"tool": "get_text", "args": {"selector": "#nope"}}],
         "continue_on_error": True},
        {"tool": "get_text", "args": {"selector": "#shown"}, "save_as": "after"}])
    assert not reply.failed, reply.text
    doc = reply.json()
    assert doc["vars"]["after"] is not None and "failed_at" not in doc
    ignored = [e for e in doc["completed"] if e.get("ignored")]
    assert len(ignored) >= 4, doc["completed"]
    refused = mcp.call("workflow_run", steps=[{"tool": "get_url"}, {"repeat_until": {"value": 1, "equals": 1},
                                              "steps": [{"tool": "get_url"}], "timeout_ms": 90000}])
    assert refused.failed and "timeout_ms" in refused.text and "max_seconds" in refused.text, refused.text
    assert "nothing ran" in refused.text


def _loop_clicks(mcp, args, n=8):
    reply = mcp.call("workflow_run", output="full", steps=[
        {"repeat_until": {"value": "${iteration}", "gte": n - 1}, "max_iterations": n,
         "steps": [{"tool": "wait_and_click", "args": args}]}])
    assert not reply.failed, reply.text
    done = [e for e in reply.json()["completed"] if e.get("tool") == "wait_and_click"]
    assert len(done) == n
    return done


@e2e
def test_wait_and_click_in_a_loop_skips_the_page_check_and_says_so(mcp):
    _reset(mcp)
    mcp.call("evaluate", expression="window.clicks=0;0")
    plain = mcp.call("workflow_run", output="full", steps=[
        {"tool": "wait_and_click", "args": {"selector": "#go"}}] * 3)
    assert not plain.failed, plain.text
    outside = [e for e in plain.json()["completed"] if e.get("tool") == "wait_and_click"]
    inside = _loop_clicks(mcp, {"selector": "#go"})
    checked = _loop_clicks(mcp, {"selector": "#go", "verify": True}, n=3)
    o = sorted(e["ms"] for e in outside)[1]
    i = sorted(e["ms"] for e in inside)[len(inside) // 2]
    c = sorted(e["ms"] for e in checked)[1]
    print(f"MEASURE wait_and_click: outside a loop {o} ms, in repeat_until {i} ms, verify=True in a loop {c} ms")
    assert i < o and i < c
    assert all(e["result"].endswith("not verified: inside repeat_until (verify=True checks it)") for e in inside)
    assert all("page was not read after the press" in e["result"] for e in inside)
    assert all("not verified" not in e["result"] and "page was not read" not in e["result"]
               for e in outside + checked), [e["result"] for e in outside + checked]
    n = mcp.call("evaluate", expression="window.clicks").text
    assert "14" in n, n  # 3 + 8 + 3: every click reached the page
