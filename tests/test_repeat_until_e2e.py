"""workflow_run's repeat_until and screenshot(region, scale) on real Chrome over a real MCP client:
a page counter the loop clicks up to a value, a loop that hits max_iterations or the time limit and is
reported as not met, variables from inside the loop used after it, nesting, a held key reported when a
loop stops on an error, and a scaled region at twice the pixel size. Headless, ephemeral profile,
loopback page only."""
import http.server
import json
import os
import struct
import threading

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = (
    "<!doctype html><title>loop</title><body style='margin:0'>"
    "<button id=inc onclick=\"window.n=(window.n||0)+1;document.getElementById('c').textContent=window.n;"
    "if(window.n>=window.lim){document.getElementById('gone').remove()}\">inc</button>"
    "<span id=c>0</span><div id=gone>x</div>"
    "<div id=box style='width:120px;height:60px;background:#39c'>box</div>"
    "<script>window.n=0;window.lim=1e9</script></body>")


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


READ = {"tool": "evaluate", "args": {"expression": "window.n"}, "save_as": "n"}
CLICK = {"tool": "click", "args": {"selector": "#inc"}}


def _reset(mcp, lim=1e9):
    r = mcp.call("evaluate", expression=f"window.n=0;window.lim={lim};document.getElementById('c').textContent='0';"
                                         "if(!document.getElementById('gone'))"
                                         "document.body.insertAdjacentHTML('beforeend','<div id=gone>x</div>');0")
    assert not r.failed, r.text


def _loop(doc):
    return next(e for e in doc["shown"] if "repeat_until" in e)


@e2e
def test_loop_ends_when_the_page_counter_reaches_the_value(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", steps=[
        {"repeat_until": {"value": "${n}", "gte": 5}, "steps": [CLICK, READ], "save_as": "loop"},
        {"tool": "evaluate", "args": {"expression": "window.n"}, "save_as": "after"}])
    assert not reply.failed, reply.text
    doc = reply.json()
    entry = _loop(doc)
    assert (entry["repeat_until"], entry["rounds"], entry["ok"]) == ("condition met", 5, True), entry
    assert entry["ms"] >= 0
    # variables set inside the loop are there after it
    assert doc["vars"]["n"] == 5 and doc["vars"]["after"] == 5 and doc["vars"]["loop"]["rounds"] == 5, doc


@e2e
def test_loop_until_an_element_is_gone(mcp):
    _reset(mcp, lim=3)
    reply = mcp.call("workflow_run", output="full", steps=[
        {"repeat_until": {"value": "${gone}", "equals": 0},
         "steps": [CLICK, {"tool": "evaluate", "args": {"expression": "document.querySelectorAll('#gone').length"},
                           "save_as": "gone"}]}])
    assert not reply.failed, reply.text
    entry = next(e for e in reply.json()["completed"] if "repeat_until" in e)
    assert entry["rounds"] == 3 and entry["repeat_until"] == "condition met"


@e2e
def test_max_iterations_is_a_failure_not_a_success(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", steps=[
        {"repeat_until": {"value": "${n}", "gte": 99}, "max_iterations": 3, "steps": [CLICK, READ]}])
    assert reply.failed, reply.text  # the reply is an error: a bound stopped it
    doc = json.loads(reply.text.removeprefix("Error: "))
    entry = _loop(doc)
    assert (entry["repeat_until"], entry["rounds"], entry["ok"]) == ("max_iterations", 3, False), entry
    assert "never met" in entry["error"] and doc["failed_at"] == 0
    # exactly three clicks happened
    assert mcp.call("evaluate", expression="window.n").text.strip().endswith("3")


@e2e
def test_time_limit_stops_a_loop_and_is_reported(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", _timeout=60, steps=[
        {"repeat_until": {"value": "${n}", "gte": 99999}, "max_seconds": 1.2, "continue_on_error": True,
         "steps": [CLICK, READ, {"tool": "sleep", "args": {"seconds": 0.4}}]},
        {"tool": "get_url", "label": "went on"}])
    doc = reply.json() if not reply.failed else json.loads(reply.text.removeprefix("Error: "))
    entry = _loop(doc)
    assert entry["repeat_until"] == "time limit" and entry["ok"] is False and entry["ignored"] is True, entry
    assert 2 <= entry["rounds"] <= 6 and 1200 <= entry["ms"] < 4000, entry
    assert "never met" in entry["error"]


@e2e
def test_nested_in_foreach_and_if_and_a_flat_batch_refuses_it(mcp):
    _reset(mcp)
    inner = {"repeat_until": {"value": "${n}", "gte": "${target}"}, "steps": [CLICK, READ]}
    reply = mcp.call("workflow_run", output="full", steps=[
        {"foreach": [2, 4], "as": "target", "steps": [inner]},
        {"if": {"value": 1, "equals": 1}, "then": [{"set": 1}] if False else [
            {"tool": "evaluate", "args": {"expression": "window.lim=6;0"}},
            {"repeat_until": {"value": "${n}", "gte": 6}, "steps": [CLICK, READ]}]}])
    assert not reply.failed, reply.text
    loops = [e for e in reply.json()["completed"] if "repeat_until" in e]
    assert [(e["rounds"], e["repeat_until"]) for e in loops] == [(2, "condition met"), (2, "condition met"),
                                                                  (2, "condition met")], loops
    batch = mcp.call("batch_actions", actions=[{"type": "repeat_until", "steps": []}])
    assert "repeat_until" in batch.text and ("unknown" in batch.text.lower() or "ERR" in batch.text), batch.text


@e2e
def test_bounds_outside_the_range_are_refused_before_any_click(mcp):
    _reset(mcp)
    for bad in ({"max_iterations": 0}, {"max_iterations": 1001}, {"max_seconds": 601}):
        reply = mcp.call("workflow_run", steps=[
            {"repeat_until": {"value": "${n}", "gte": 1}, "steps": [CLICK, READ], **bad}])
        assert reply.failed and "repeat_until" in reply.text, reply.text
    assert mcp.call("evaluate", expression="window.n").text.strip().endswith("0")


@e2e
def test_a_key_held_when_the_loop_stops_on_an_error_is_reported(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", steps=[
        {"tool": "key_down", "args": {"key": "ArrowUp"}},
        {"repeat_until": {"value": "${n}", "gte": 99},
         "steps": [CLICK, READ, {"tool": "get_attribute", "args": {"selector": "#nope", "name": "x"}}]}])
    try:
        assert reply.failed
        assert "still held: ArrowUp" in reply.text, reply.text
    finally:
        mcp.call("key_up", key="ArrowUp")


def _png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24])


def _saved_path(text):
    import re
    m = re.search(r"(/[^\s'\"]+\.png)", text)
    assert m, text
    return m.group(1)


@e2e
def test_region_scale_two_doubles_the_image_and_says_so(mcp):
    one = mcp.call("screenshot", region_selector="#box", output_mode="path", filename="scale-test-1.png")
    two = mcp.call("screenshot", region_selector="#box", scale=2, output_mode="path", filename="scale-test-2.png")
    assert not one.failed and not two.failed, (one.text, two.text)
    w1, h1 = _png_size(_saved_path(one.text))
    w2, h2 = _png_size(_saved_path(two.text))
    assert (w2, h2) == (w1 * 2, h1 * 2), ((w1, h1), (w2, h2))
    assert f"scale 2: region 120×60 CSS px saved as {w2}×{h2} px" in two.text, two.text
    # an explicit region works the same, and max_dimension wins when it is smaller
    small = mcp.call("screenshot", region={"x": 0, "y": 0, "width": 100, "height": 50}, scale=3,
                     max_dimension=200, output_mode="path", filename="scale-test-3.png")
    assert not small.failed, small.text
    assert max(_png_size(_saved_path(small.text))) <= 200
    assert "max_dimension=200 shrank it" in small.text, small.text


@e2e
def test_scale_outside_the_bounds_or_without_a_region_is_refused(mcp):
    for scale in (0, -1, 4.5, 0.05):
        r = mcp.call("screenshot", region_selector="#box", scale=scale)
        assert r.failed and "scale must be from 0.1 to 4" in r.text, (scale, r.text)
    r = mcp.call("screenshot", scale=2)
    assert r.failed and "region" in r.text, r.text
    r = mcp.call("screenshot_element", selector="#box", scale=9)
    assert r.failed and "scale must be from 0.1 to 4" in r.text, r.text
