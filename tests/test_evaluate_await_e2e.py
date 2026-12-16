"""Top-level await in evaluate and frame_evaluate, the evaluate timeout text, and the named element in
screenshot / screenshot_element. Real Chrome over real MCP, headless, an ephemeral profile, loopback only.

Needs MCP_E2E=1.
"""
import http.server
import os
import re
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

MAIN = """<!doctype html><title>Await</title>
<style>body{margin:0}.wide{width:600px;height:40px;background:#c33;margin:4px 0}
#second.captcha-box{width:100px;height:60px;background:#39c}</style>
<div class="captcha-container wide" id="first">wide</div>
<div id="second" class="captcha-box other">small</div>
<iframe name="same" src="/child.html" style="width:200px;height:60px"></iframe>
<iframe name="cross" src="CROSS/child.html" style="width:200px;height:60px"></iframe>
<script>window.pageValue = 5</script>"""
CHILD = "<!doctype html><title>child</title><p id=p>child</p><script>window.childValue = 11</script>"


@pytest.fixture(scope="module")
def mcp():
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            body = (MAIN.replace("CROSS", f"http://127.0.0.1:{self.server.server_port}")
                    if self.path.startswith("/main") else CHILD).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = Client()
    base = f"http://localhost:{srv.server_port}"
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/main.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()
    srv.shutdown()


def ev(mcp, expression, **kw):
    return mcp.call("evaluate", expression=expression, **kw)


# ── evaluate: top-level await ──────────────────────────────────────────────


def test_top_level_await_returns_its_value(mcp):
    r = ev(mcp, "await new Promise(r => setTimeout(() => r(42), 50))")
    assert not r.failed and r.text == "42", r.text


def test_await_with_statements_keeps_the_last_expression(mcp):
    r = ev(mcp, "const x = await Promise.resolve(5); x * 2")
    assert r.text == "10", r.text
    r = ev(mcp, "await Promise.resolve({a: [1, 2]})")
    assert '"a"' in r.text and "[" in r.text, r.text


def test_await_then_a_promise_is_awaited_too(mcp):
    # replMode alone leaves a last-expression promise unawaited and prints {}.
    r = ev(mcp, "await 1; Promise.resolve({k: 'v'})")
    assert '"k": "v"' in r.text, r.text


def test_a_throw_after_await_is_reported_as_before(mcp):
    r = ev(mcp, "await Promise.reject(new Error('aboom'))")
    assert r.failed and r.text.startswith("Error: JavaScript threw") and "aboom" in r.text, r.text
    assert "await is only valid" not in r.text


def test_a_plain_expression_is_unchanged(mcp):
    assert ev(mcp, "1 + 1").text == "2"
    assert ev(mcp, "Promise.resolve(7)").text == "7"
    assert ev(mcp, "({a: 1})").text.replace(" ", "").replace("\n", "") == '{"a":1}'
    assert ev(mcp, "undefined").text == "undefined"
    r = ev(mcp, "throw new Error('sync boom')")
    assert r.failed and "sync boom" in r.text
    assert ev(mcp, "Promise.reject(new Error('rej'))").failed
    # let re-declaration across plain calls behaves as it always did
    assert ev(mcp, "let dup1 = 1; dup1").text == "1"
    assert ev(mcp, "let dup1 = 2; dup1").failed


def test_a_syntax_error_is_not_retried(mcp):
    r = ev(mcp, "var =")
    assert r.failed and "SyntaxError" in r.text and "REPL" not in r.text, r.text


def test_the_repl_limit_has_a_hint_when_it_still_fails(mcp):
    assert ev(mcp, "let rl = 1; rl").text == "1"  # plain evaluation declares it
    r = ev(mcp, "const v = await Promise.resolve(1); let rl = v; rl")
    assert r.failed and "already been declared" in r.text, r.text


def test_wait_for_function_accepts_await(mcp):
    r = mcp.call("wait_for_function", expression="await Promise.resolve(window.pageValue)",
                 timeout_ms=3000)
    assert r.text == "5", r.text


def test_wait_for_function_statements_get_a_hint(mcp):
    r = mcp.call("wait_for_function", expression="const a = 1; a", timeout_ms=2000)
    assert r.failed and "SyntaxError" in r.text and "(async () =>" in r.text, r.text


# ── frame_evaluate ─────────────────────────────────────────────────────────


def test_frame_evaluate_same_origin_await_uses_the_frames_own_context(mcp):
    r = mcp.call("frame_evaluate", frame_url_pattern="child.html$",
                 expression="await Promise.resolve(window.childValue)")
    assert not r.failed and r.text == "11", r.text


def test_frame_evaluate_statements_with_await_run_in_repl_mode(mcp):
    r = mcp.call("frame_evaluate", frame_url_pattern="child.html$",
                 expression="const q = await Promise.resolve(3); q + 1")
    assert not r.failed and r.text.startswith("4") and "isolated world" in r.text, r.text


def test_frame_evaluate_cross_origin_await(mcp):
    r = mcp.call("frame_evaluate", frame_url_pattern="127.0.0.1",
                 expression="await Promise.resolve(document.getElementById('p').textContent)")
    assert not r.failed and r.text.startswith('"child"') and "isolated world" in r.text, r.text


def test_frame_evaluate_plain_and_throw_unchanged(mcp):
    assert mcp.call("frame_evaluate", frame_url_pattern="child.html$", expression="1 + 1").text == "2"
    r = mcp.call("frame_evaluate", frame_url_pattern="127.0.0.1",
                 expression="await Promise.reject(new Error('xboom'))")
    assert r.failed and "xboom" in r.text, r.text


# ── the evaluate docstring states the limit ────────────────────────────────


def test_evaluate_timeout_error_states_the_limit(mcp):
    r = ev(mcp, "await new Promise(r => setTimeout(r, 6000))", timeout_ms=1000)
    assert r.failed and "timed out after 1.0s" in r.text, r.text
    assert "1000 ms" in r.text and "600000" in r.text and "not cancelled" in r.text, r.text


def test_evaluate_documents_its_limit():
    from mcp_stealth_chrome.tools.scripting import evaluate

    doc = evaluate.__doc__
    assert "600000" in doc and "120 s" in doc and "await" in doc


# ── screenshot / screenshot_element name the element ───────────────────────


def test_screenshot_region_selector_names_the_element_and_the_count(mcp):
    r = mcp.call("screenshot", region_selector=".captcha-container, [class*=captcha]",
                 output_mode="path")
    assert not r.failed, r.text
    assert "matched 2 elements" in r.text and "first in document order" in r.text, r.text
    assert "div#first.captcha-container.wide" in r.text and "600×40" in r.text, r.text


def test_screenshot_region_selector_single_match(mcp):
    r = mcp.call("screenshot", region_selector="#second", output_mode="path")
    assert not r.failed and "matched 1 element;" in r.text and "div#second.captcha-box.other" in r.text, r.text
    assert "first in document order" not in r.text


def test_screenshot_element_names_the_element_and_the_count(mcp):
    r = mcp.call("screenshot_element", selector=".captcha-container, [class*=captcha]", output="path")
    assert not r.failed, r.text
    assert "element=div#first.captcha-container.wide" in r.text and "matches=2" in r.text, r.text
    assert re.search(r"2 elements matched .*first in document order", r.text), r.text
    r = mcp.call("screenshot_element", selector="#second", output="path")
    assert "matches=1" in r.text and "first in document order" not in r.text, r.text
