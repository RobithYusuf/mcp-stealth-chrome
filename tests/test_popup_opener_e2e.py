"""A tab covered by the popup it opened keeps working at its usual speed (real Chrome, headless).

The page was hidden, Chrome held every mouse event on it for 5 s, and one click took up to 127 s. Needs MCP_E2E=1.
"""
import http.server
import os
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = b"""<!doctype html><body><button id=b onclick="window.n=(window.n||0)+1">b</button>
<a id=blank href=/b target=_blank>blank</a> <button id=open onclick="window.open('/b')">open</button><input id=i>"""


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


@pytest.fixture(scope="module")
def mcp():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    client.base = f"http://127.0.0.1:{server.server_port}/"
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()
    server.shutdown()


def timed(mcp, tool, **args):
    start = time.monotonic()
    reply = mcp.call(tool, _timeout=150, **args)
    assert not reply.failed, reply.text
    return time.monotonic() - start


@pytest.mark.parametrize("opener", ["#blank", "#open"])
def test_the_opener_is_not_slowed_by_its_popup(mcp, opener):
    assert not mcp.call("navigate", url=mcp.base).failed
    before = len(mcp.call("tab_list").text.splitlines())
    took = {"opening click": timed(mcp, "click", selector=opener)}
    assert len(mcp.call("tab_list").text.splitlines()) == before + 1
    took["click"] = timed(mcp, "click", selector="#b")
    took["hover"] = timed(mcp, "hover", selector="#b")
    took["screenshot"] = timed(mcp, "screenshot", output_mode="path")
    assert max(took.values()) < 4.5, took       # one held mouse event is 5 s
    assert int(mcp.evaluate("window.n")) == 1 and mcp.evaluate("document.visibilityState") == "visible"


def test_a_tab_left_behind_stops_animating(mcp):
    """Focus emulation moves with the active tab: left on, every tab the agent ever used would keep drawing."""
    assert not mcp.call("navigate", url=mcp.base).failed
    mcp.evaluate("window.last = performance.now(); window.gap = 0; (function t(now) { "
                 "gap = Math.max(gap, performance.now() - last); last = performance.now(); "
                 "requestAnimationFrame(t) })(); 0")
    index = next(line for line in mcp.call("tab_list").text.splitlines() if line.startswith("*")).split("]")[0][2:]
    assert not mcp.call("tab_new", url=mcp.base).failed
    mcp.evaluate("1")
    time.sleep(1.5)
    assert not mcp.call("tab_select", index=int(index)).failed
    mcp.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))).then(() => 0)")
    assert float(mcp.evaluate("gap")) > 1000
    assert mcp.evaluate("document.visibilityState") == "visible"
