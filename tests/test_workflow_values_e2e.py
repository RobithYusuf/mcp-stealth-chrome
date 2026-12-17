"""workflow_run values on real Chrome over a real MCP client: save_as keeps a digit string exactly and
type_text takes it through ${name}; output="failures" still returns what save_as saved; min_gap_ms
against a page that ignores clicks while a tile animates (Chrome delivers every click, the page drops
them). Headless, ephemeral profile, loopback page only."""
import http.server
import os
import threading

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = """<!doctype html><title>values</title><body style='margin:0'>
<input id=t style='width:300px'>
<div id=grid style='position:absolute;top:100px;left:0;display:grid;grid-template-columns:repeat(4,60px);gap:6px'></div>
<script>
window.hits=0;window.busy=false;window.busyMs=8;
// like a framework page: a click re-renders the grid and the page ignores input while a tile flips
function render(){const g=document.getElementById('grid');g.innerHTML='';
 for(let i=0;i<12;i++){const d=document.createElement('div');d.style.cssText='width:60px;height:60px;background:#444';
  d.onclick=()=>{if(window.busy)return;window.busy=true;window.hits++;render();setTimeout(()=>{window.busy=false},window.busyMs)};
  g.appendChild(d)}}
render();
</script></body>"""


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


def _typed_steps(value_js, typed_as):
    return [
        {"tool": "evaluate", "args": {"expression": "document.getElementById('t').value=''; 0"}},
        {"tool": "wait_for_function", "args": {"expression": value_js}, "save_as": "num"},
        {"tool": "click", "args": {"selector": "#t"}},
        {"tool": "type_text", "args": {"text": typed_as}},
        {"tool": "evaluate", "args": {"expression": "document.getElementById('t').value"}, "save_as": "seen"},
    ]


@e2e
def test_a_20_digit_string_keeps_its_digits_into_type_text(mcp):
    digits = "12345678901234567890"
    reply = mcp.call("workflow_run", output="full", steps=_typed_steps(f"'{digits}'", "${num}"))
    assert not reply.failed, reply.text
    assert reply.json()["vars"]["num"] == digits and reply.json()["vars"]["seen"] == digits


@e2e
def test_a_saved_one_reaches_type_text_as_text(mcp):
    reply = mcp.call("workflow_run", output="full", steps=_typed_steps("'1'", "${num}"))
    assert not reply.failed, reply.text
    doc = reply.json()
    assert doc["vars"]["num"] == 1 and doc["vars"]["seen"] == 1, doc  # a plain number is still a number


@e2e
def test_failures_mode_returns_what_save_as_saved(mcp):
    reply = mcp.call("workflow_run", output="failures", steps=[
        {"tool": "evaluate", "args": {"expression": "'score 42'"}, "save_as": "score"},
        {"tool": "get_url"}])
    assert not reply.failed, reply.text
    doc = reply.json()
    assert doc["shown"] == [] and doc["saved"] == {"score": "score 42"}, doc
    assert doc["last_result"]["tool"] == "get_url", doc


def _hits(mcp):
    return int(mcp.call("evaluate", expression="window.hits").text)


def _clicks(n):
    return [{"tool": "mouse_click_xy",
             "args": {"x": 30 + 66 * (i % 4), "y": 130 + 66 * (i // 4), "move_first": False}}
            for i in range(n)]


@e2e
def test_min_gap_ms_gives_a_page_that_drops_input_time(mcp):
    # 11 clicks about 5 ms apart at a page that ignores input for 8 ms after each click
    mcp.call("evaluate", expression="window.hits=0;window.busy=false;0")
    bare = mcp.call("workflow_run", steps=_clicks(11), output="failures")
    assert not bare.failed, bare.text
    lost = _hits(mcp)
    assert lost < 11, f"the page was meant to drop clicks without a gap, it took {lost}"
    mcp.call("evaluate", expression="window.hits=0;window.busy=false;0")
    gapped = mcp.call("workflow_run", steps=_clicks(11), output="failures", min_gap_ms=40)
    assert not gapped.failed, gapped.text
    assert _hits(mcp) == 11
    asked = gapped.json()["min_gap_ms"]
    assert asked["asked"] == 40 and asked["waited_ms"] > 0, asked


@e2e
def test_batch_actions_min_gap_ms(mcp):
    mcp.call("evaluate", expression="window.hits=0;window.busy=false;0")
    acts = [{"type": "mouse_click_xy", "x": 30 + 66 * (i % 4), "y": 130 + 66 * (i // 4), "move_first": False}
            for i in range(11)]
    reply = mcp.call("batch_actions", actions=acts, min_gap_ms=40)
    assert not reply.failed, reply.text
    assert _hits(mcp) == 11


@e2e
def test_min_gap_ms_out_of_range_runs_nothing(mcp):
    for tool, args in (("workflow_run", {"steps": [{"tool": "get_url"}]}),
                       ("batch_actions", {"actions": [{"type": "get_url"}]})):
        reply = mcp.call(tool, min_gap_ms=99999, **args)
        assert reply.failed and "nothing ran" in reply.text, reply.text
