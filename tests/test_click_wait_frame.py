"""click_and_wait(expect="frame"), the frames auto reports, and describe_page's iframes.

The case that started it: a Pay click, a token request a few hundred ms later, and seconds after
that a modal holding an <iframe> with no src whose document arrives by form POST from another site
(a 3-D Secure challenge). The unit tests run always; the browser tests need MCP_E2E=1 (headless,
ephemeral profile, loopback only: the challenge is served from 127.0.0.1, the page from localhost,
so the frame is out of process).
"""
import http.server
import json
import os
import threading
import time
import urllib.parse

import pytest

from mcp_stealth_chrome.tools import action_kit

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

LONG = "A" * 1100


def _frame(url, was=None):
    return {"url": url, "depth": 1, "out_of_process": True}


def test_a_new_frame_with_a_document_is_an_appeared_frame():
    before = {"a": _frame("https://x.test/old")}
    now = {"a": _frame("https://x.test/old"), "b": _frame("https://y.test/challenge?c=" + LONG)}
    rows = action_kit._appeared_frames(before, now)
    assert [r["frame_id"] for r in rows] == ["b"]
    assert rows[0]["url"].startswith("https://y.test/challenge") and "more chars" in rows[0]["url"]
    assert len(rows[0]["url"]) < 400


def test_a_frame_still_blank_has_not_appeared_and_an_old_one_does_not_count():
    before = {"a": _frame("https://x.test/old")}
    assert action_kit._appeared_frames(before, {"a": _frame("https://x.test/old"), "b": _frame("about:blank")}) == []
    assert action_kit._appeared_frames(before, {"a": _frame("https://x.test/old"), "c": _frame("")}) == []


def test_a_blank_frame_that_got_a_document_counts_and_says_so():
    rows = action_kit._appeared_frames({"a": _frame("about:blank")}, {"a": _frame("https://y.test/c")})
    assert len(rows) == 1 and "blank frame" in rows[0]["was"]


def _pages(cross: str) -> dict:
    return {
        "/shop.html": (
            "<!doctype html><title>Shop</title><body style='margin:0'>"
            "<button id=pay>Pay</button> <button id=nofx>Nothing</button> <button id=now>Open now</button>"
            "<iframe id=hidden style='display:none;width:200px;height:100px' src='/hidden.html'></iframe>"
            "<iframe id=zero style='width:0;height:0;border:0' src='/hidden.html'></iframe>"
            "<div id=slot></div><script>"
            "function open3ds() {"
            "  const d = document.createElement('div');"
            "  d.id = 'modal'; d.style.cssText = 'position:fixed;top:40px;left:40px;background:#fff';"
            "  d.innerHTML = '<iframe name=ch id=ch style=\"width:320px;height:240px;border:0\"></iframe>"
            f"<form id=f method=POST target=ch action=\"{cross}/challenge?config={LONG}\"></form>';"
            "  document.body.appendChild(d); document.getElementById('f').submit(); }"
            "document.getElementById('pay').onclick = async () => {"
            "  await fetch('/api/token', {method: 'POST', body: '{}'}); setTimeout(open3ds, 1500); };"
            "document.getElementById('now').onclick = () => open3ds();"
            "</script></body>"),
        "/hidden.html": "<!doctype html><title>Hidden</title><p>hidden</p>",
    }


class _Fixture(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        page = _pages(f"http://127.0.0.1:{self.server.server_port}").get(path)
        self._send(200 if page is not None else 404, page or "")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        path = urllib.parse.urlsplit(self.path).path
        if path == "/challenge":
            self._send(200, "<!doctype html><title>3DS</title><p>Enter the code</p><input name=otp>")
        else:
            self._send(200, "{}", "application/json")


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Fixture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    from _protocol import SAFE_ARGS, Client
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/shop.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _fresh(mcp, base):
    assert not mcp.call("navigate", url=f"{base}/shop.html").failed
    time.sleep(2.3)  # a page younger than 2 s proves nothing by a request (young-page rule)


@e2e
def test_expect_frame_reports_the_form_posted_frame_and_how_late_it_came(mcp, base):
    _fresh(mcp, base)
    reply = mcp.call("click_and_wait", selector="#pay", expect="frame", timeout=8)
    assert not reply.failed, reply.text
    seen = json.loads(reply.text)["observed"]
    assert seen["what"] == "frame", seen
    ev = seen["evidence"]
    assert ev["url"].startswith("http://127.0.0.1:") and "/challenge?config=" in ev["url"]
    assert "more chars" in ev["url"] and len(ev["url"]) < 400
    assert ev["out_of_process"] is True
    assert ev["ms_after_click"] >= 1500, ev
    print("EXPECT_FRAME", reply.text)


@e2e
def test_expect_frame_fails_when_no_frame_comes(mcp, base):
    _fresh(mcp, base)
    began = time.monotonic()
    reply = mcp.call("click_and_wait", selector="#nofx", expect="frame", timeout=2)
    took = time.monotonic() - began
    assert reply.failed, reply.text
    body = json.loads(reply.text.split("Error: ", 1)[1])
    assert body["observed"] == "no effect observed" and body["watched"] == "frame"
    assert "no new child frame" in body["frames"]
    assert took < 6, took
    print("EXPECT_FRAME_FAIL", reply.text)


@e2e
def test_expect_frame_is_checked_before_the_click(mcp, base):
    reply = mcp.call("click_and_wait", selector="#pay", expect="frames")
    assert reply.failed and "nothing was clicked" in reply.text


@e2e
def test_auto_returns_on_the_request_and_does_not_claim_a_frame_that_is_not_there_yet(mcp, base):
    _fresh(mcp, base)
    reply = mcp.call("click_and_wait", selector="#pay", timeout=8)
    assert not reply.failed, reply.text
    data = json.loads(reply.text)
    assert data["observed"]["what"] == "request", data
    assert "frames_appeared" not in data
    assert data["elapsed_ms"] < 1400, data
    print("AUTO_EARLY", reply.text)


@e2e
def test_auto_lists_a_frame_that_arrived_before_it_returned(mcp, base):
    _fresh(mcp, base)
    reply = mcp.call("click_and_wait", selector="#now", timeout=8)
    assert not reply.failed, reply.text
    data = json.loads(reply.text)
    # The frame's own form POST may be the request that counts first; the frame is evidence on top of it.
    assert data["observed"]["what"] in ("request", "dom_change"), data
    rows = data["frames_appeared"]
    assert len(rows) == 1 and "/challenge?config=" in rows[0]["url"], data
    print("AUTO_FRAME", reply.text)


@e2e
def test_describe_page_lists_the_visible_frame_and_no_hidden_one(mcp, base):
    _fresh(mcp, base)
    before = json.loads(mcp.call("describe_page").text)
    assert "iframes" not in before, before
    assert not mcp.call("click_and_wait", selector="#now", expect="frame", timeout=8).failed
    after = json.loads(mcp.call("describe_page").text)
    frames = after["iframes"]
    assert len(frames) == 1, frames
    assert frames[0]["width"] == 320 and frames[0]["height"] == 240
    assert frames[0]["url"] and "challenge" in frames[0]["url"] and len(frames[0]["url"]) < 100
    print("DESCRIBE", json.dumps(after["iframes"]))
