"""A tab that crashed, or whose own script never ends: every tool answers, and navigate, reload and go_back work.

Before, click and navigate gave no answer after 250 s on either (nodriver swallowed the cancellation, so no time
limit held), and only browser_recover, which ends the browser, got the tab back.
"""
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
PAGE = "data:text/html,<title>{0}</title><p>page {0}</p><button id=b>b</button>"
SPIN = "setTimeout(() => { while (true) {} }, 50); 1"


@pytest.fixture(scope="module")
def client():
    one = Client()
    assert not one.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS).failed
    yield one
    one.call("close_all_instances", _timeout=40)
    one.close()


@pytest.fixture
def two_pages(client):
    assert not client.call("tab_new", url=PAGE.format("one")).failed
    assert not client.call("navigate", url=PAGE.format("two")).failed


def _crash(client):
    said = client.call("navigate", url="chrome://crash", _timeout=30)
    assert said.failed and "crashed" in said.text, said.text


def _spin(client):
    client.evaluate(SPIN)
    time.sleep(0.3)


def test_a_crashed_tab_is_named_and_reload_brings_the_page_back(client, two_pages):
    _crash(client)
    for tool, args in (("click", {"selector": "#b"}), ("get_text", {}), ("hover", {"selector": "#b"})):
        said = client.call(tool, _timeout=15, **args)
        assert said.failed and "did not run: this tab crashed" in said.text and said.seconds < 5, said.text
    assert "this tab crashed" in client.call("tab_list", _timeout=15).text
    said = client.call("reload", _timeout=30)
    assert not said.failed and "page two" in client.call("get_text").text, said.text


def test_navigate_opens_a_page_in_a_crashed_tab(client, two_pages):
    _crash(client)
    said = client.call("navigate", url=PAGE.format("three"), _timeout=30)
    assert not said.failed and said.seconds < 10 and "page three" in client.call("get_text").text, said.text


@pytest.mark.parametrize("tool, args, shows", [
    ("navigate", {"url": PAGE.format("three")}, "page three"), ("reload", {}, "page two"), ("go_back", {}, "page one")])
def test_a_stuck_page_can_be_left(client, two_pages, tool, args, shows):
    _spin(client)
    said = client.call(tool, _timeout=30, **args)
    assert not said.failed and said.seconds < 10, said.text
    assert shows in client.call("get_text").text


def test_a_tool_on_a_stuck_page_stops_and_says_so(client, two_pages):
    _spin(client)
    said = client.call("click", selector="#b", _timeout=40)
    assert said.failed and "the page has not answered for 15 s" in said.text and said.seconds < 25, said.text


def test_a_workflow_step_on_a_crashed_tab_fails_and_the_next_one_can_open_a_page(client, two_pages):
    _crash(client)
    said = client.call("workflow_run", _timeout=60, steps=[
        {"tool": "click", "args": {"selector": "#b"}, "continue_on_error": True},
        {"tool": "navigate", "args": {"url": PAGE.format("three")}}, {"tool": "get_text", "args": {}}])
    assert "this tab crashed" in said.text and "page three" in said.text, said.text


def test_going_back_with_no_page_to_go_to_is_an_error(client):
    client.call("tab_new", url=PAGE.format("only"))
    client.call("go_back", _timeout=30)     # to the about:blank a new tab starts with
    said = client.call("go_back", _timeout=30)
    assert said.failed and "no page to go back to" in said.text, said.text


class _Slow(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(21)      # longer than a stuck page is given (page_watch: 3 s, then 15 s)
        body = b"<title>S</title><p>arrived</p>" if self.path == "/slow" else b"<title>A</title><a href=/slow>go</a>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture(scope="module")
def slow_server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.mark.parametrize("tool", ["navigate", "wait_for"])
def test_a_page_waiting_for_a_slow_server_is_not_a_stuck_page(client, slow_server, tool):
    client.call("navigate", url=slow_server + "/a")
    if tool == "navigate":
        said = client.call("navigate", url=slow_server + "/slow", _timeout=50)
    else:
        client.evaluate("setTimeout(() => document.querySelector('a').click(), 50), 1")
        said = client.call("wait_for", text="arrived", timeout=40, _timeout=50)
    assert not said.failed and "arrived" in client.call("get_text").text, said.text
