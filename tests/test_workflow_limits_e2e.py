"""workflow_run's step limit with a key held, contains on saved arrays, and key_down(if_not_held) in a
loop, on real Chrome over a real MCP client. The page counts the keys and buttons it received.
Headless, ephemeral profile, loopback page only."""
import http.server
import json
import os
import threading

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = ("<!doctype html><title>limits</title><body style='margin:0'><div style='width:300px;height:300px'>x</div>"
        "<script>window.L={kd:0,ku:0,md:0,mu:0,rep:0};"
        "addEventListener('keydown',e=>{if(e.repeat)L.rep++;else L.kd++});addEventListener('keyup',()=>L.ku++);"
        "addEventListener('mousedown',()=>L.md++);addEventListener('mouseup',()=>L.mu++);window.n=0;</script></body>")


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


def _doc(reply):
    text = reply.text.removeprefix("Error: ")
    return json.loads(text[:text.rindex("}") + 1])


def _reset(mcp):
    mcp.call("key_up", key="ArrowRight")
    mcp.call("mouse_up")
    r = mcp.call("evaluate", expression="window.L={kd:0,ku:0,md:0,mu:0,rep:0};window.n=0;0")
    assert not r.failed, r.text


def _read(mcp):
    r = mcp.call("evaluate", expression="JSON.stringify(window.L)")
    assert not r.failed, r.text
    text = r.text
    return json.loads(text[text.index("{"):text.rindex("}") + 1].replace('\\"', '"'))


@e2e
def test_step_limit_with_a_key_held_says_so_and_lists_what_is_held(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", _timeout=240, output="failures", steps=[
        {"tool": "key_down", "args": {"key": "ArrowRight", "repeat": False}},
        {"foreach": list(range(1000)), "as": "i", "steps": [
            {"tool": "evaluate", "args": {"expression": "window.n++"}},
            {"tool": "evaluate", "args": {"expression": "window.n++"}},
            {"tool": "evaluate", "args": {"expression": "window.n++"}}]}])
    assert reply.failed, reply.text[:400]
    doc = _doc(reply)
    assert doc["stopped_by"] == "step_limit" and "2000 executed steps" in doc["failure_context"]["error"], doc
    assert doc["failed_at"] == 1 and "resume_with" in doc
    assert "[held input, still held: ArrowRight]" in reply.text, reply.text[-300:]
    # 2000 tool steps ran: the key_down and 1999 evaluates
    page = _read(mcp)
    assert page["kd"] == 1 and page["ku"] == 0, page
    # nothing was let go for the caller; key_up does it, and the page then sees one keyup
    up = mcp.call("key_up", key="ArrowRight")
    assert not up.failed and "nothing is held" in up.text
    assert _read(mcp)["ku"] == 1


@e2e
def test_contains_on_a_saved_array_a_string_and_a_wrong_type(mcp):
    _reset(mcp)
    reply = mcp.call("workflow_run", output="full", steps=[
        {"tool": "evaluate", "args": {"expression": "JSON.stringify([3, 7, 9])"}, "save_as": "ids"},
        {"tool": "evaluate", "args": {"expression": "JSON.stringify(['a', 'bc'])"}, "save_as": "names"},
        {"tool": "evaluate", "args": {"expression": "'route 66'"}, "save_as": "text"},
        {"if": {"value": "${ids}", "contains": 7}, "then": [{"tool": "get_url", "label": "array hit"}]},
        {"if": {"value": "${ids}", "contains": "9"}, "then": [{"tool": "get_url", "label": "digit string hit"}]},
        {"if": {"value": "${ids}", "contains": 8}, "then": [{"tool": "get_url", "label": "WRONG"}]},
        {"if": {"value": "${names}", "contains": "b"}, "then": [{"tool": "get_url", "label": "WRONG substring"}]},
        {"if": {"value": "${text}", "contains": "66"}, "then": [{"tool": "get_url", "label": "string hit"}]}])
    assert not reply.failed, reply.text[:500]
    labels = [e.get("label") for e in reply.json()["completed"] if e.get("tool") == "get_url"]
    assert labels == ["array hit", "digit string hit", "string hit"], labels

    wrong = mcp.call("workflow_run", steps=[
        {"tool": "evaluate", "args": {"expression": "12345"}, "save_as": "num"},
        {"if": {"value": "${num}", "contains": 23}, "then": [{"tool": "get_url"}]}])
    assert wrong.failed
    doc = _doc(wrong)
    assert "number" in doc["failure_context"]["error"] and "contains" in doc["failure_context"]["error"], doc


@e2e
def test_key_down_if_not_held_in_a_loop_presses_once(mcp):
    _reset(mcp)
    # the default still refuses a key that is already down
    assert not mcp.call("key_down", key="ArrowRight", repeat=False).failed
    again = mcp.call("key_down", key="ArrowRight", repeat=False)
    assert again.failed and "already held" in again.text
    skipped = mcp.call("key_down", key="ArrowRight", repeat=False, if_not_held=True)
    assert not skipped.failed and "already held, nothing sent" in skipped.text, skipped.text
    mcp.call("key_up", key="ArrowRight")
    _reset(mcp)

    reply = mcp.call("workflow_run", steps=[
        {"repeat_until": {"value": "${n}", "gte": 4}, "max_iterations": 10, "steps": [
            {"tool": "key_down", "args": {"key": "ArrowRight", "repeat": False, "if_not_held": True}},
            {"tool": "evaluate", "args": {"expression": "++window.n"}, "save_as": "n"}]}])
    assert not reply.failed, reply.text[:500]
    assert "ArrowRight" in reply.text and "still held" in reply.text
    page = _read(mcp)
    assert page["kd"] == 1 and page["ku"] == 0, page
    assert not mcp.call("key_up", key="ArrowRight").failed
    assert _read(mcp)["ku"] == 1


@e2e
def test_mouse_down_if_not_held_is_a_no_op_that_says_so(mcp):
    _reset(mcp)
    assert not mcp.call("mouse_down", x=50, y=50).failed
    refused = mcp.call("mouse_down", x=80, y=80)
    assert refused.failed and "already held" in refused.text
    skipped = mcp.call("mouse_down", x=80, y=80, if_not_held=True)
    assert not skipped.failed and "already held, nothing sent" in skipped.text, skipped.text
    assert _read(mcp)["md"] == 1
    assert not mcp.call("mouse_up").failed
    assert _read(mcp)["mu"] == 1
