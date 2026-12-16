"""wait_and_click on real Chrome, against pages that record what they received.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback only. A whack-a-mole page shows a target
for 600 ms; the comparison run uses batch_actions [wait_for, click], which lost most of them.
Measured numbers are printed (run with -s) and kept in MEASURED.
"""
import http.server
import json
import os
import statistics
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

MEASURED: dict = {}

MOLE = """<!doctype html><title>mole</title>
<style>body{margin:0}#grid{display:grid;grid-template-columns:repeat(3,100px);gap:10px;padding:20px}
.cell{width:100px;height:100px;background:#8a6;position:relative}
.mole{position:absolute;inset:10px;background:#321;display:none}.mole.up{display:block}</style>
<div id=grid></div>
<script>
const log = window.log = {rounds: [], events: []};
let cur = null;
const grid = document.getElementById('grid');
for (let i = 0; i < 9; i++) {
  const cell = document.createElement('div'); cell.className = 'cell';
  const mole = document.createElement('div'); mole.className = 'mole'; cell.appendChild(mole);
  grid.appendChild(cell);
  for (const type of ['pointerdown', 'mousedown', 'mouseup', 'click']) {
    mole.addEventListener(type, e => {
      log.events.push({type, trusted: e.isTrusted, button: e.button, buttons: e.buttons, t: e.timeStamp});
      if (type === 'mousedown' && cur && cur.hit === null) {
        cur.hit = e.timeStamp; cur.trusted = e.isTrusted;
      }
      if (type === 'click') mole.classList.remove('up');
    });
  }
}
window.start = (n, life, gap, first) => {
  let k = 0;
  const next = () => {
    if (k >= n) return;
    const mole = grid.children[Math.floor(Math.random() * 9)].firstChild;
    cur = {n: k, appear: performance.now(), hit: null, trusted: null};
    log.rounds.push(cur);
    mole.classList.add('up');
    k++;
    setTimeout(() => { mole.classList.remove('up'); setTimeout(next, gap); }, life);
  };
  setTimeout(next, first);
  return 'started';
};
</script>"""

MOVER = """<!doctype html><title>mover</title>
<style>body{margin:0}#m{position:absolute;top:60px;left:20px;width:60px;height:60px;background:#c33}</style>
<div id=m></div>
<script>
const downs = window.downs = [];
document.addEventListener('mousedown', e => downs.push({id: e.target.id || e.target.tagName, trusted: e.isTrusted}), true);
const m = document.getElementById('m');
setInterval(() => { m.style.left = (20 + Math.floor(Math.random() * 500)) + 'px'; }, 100);
</script>"""

COVER = """<!doctype html><title>cover</title>
<style>body{margin:0}button{position:absolute;width:120px;height:50px}
#t{left:50px;top:50px}#t2{left:50px;top:300px}#t3{left:400px;top:50px}
.ov{position:absolute;left:0;width:300px;height:200px;background:rgba(0,0,0,.1)}</style>
<button id=t>T</button><div class=ov id=ov style="top:0">cover</div>
<button id=t2>T2</button><div class=ov id=ov2 style="top:250px">cover two</div>
<button id=t3>T3</button>
<script>
window.downs = [];
const seen = e => window.downs.push({type: e.type, target: e.target.id, trusted: e.isTrusted,
  button: e.button, buttons: e.buttons});
for (const type of ['pointerdown', 'mousedown', 'mouseup', 'click', 'contextmenu'])
  document.addEventListener(type, seen, true);
window.target = null;
window.arm = ms => { setTimeout(() => document.getElementById('ov2').remove(), ms); return 'armed'; };
setTimeout(() => { window.target = document.getElementById('t3'); }, 300);
</script>"""

PAGES = {"/mole.html": MOLE, "/mover.html": MOVER, "/cover.html": COVER}


class _Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        page = PAGES.get(self.path.split("?", 1)[0])
        data = (page or "").encode()
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Fixture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/cover.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _open(mcp, base, page):
    reply = mcp.call("navigate", url=f"{base}/{page}")
    assert not reply.failed, reply.text


def _js(mcp, expression):
    return json.loads(mcp.evaluate(f"JSON.stringify({expression})"))


def _play(mcp, base, rounds=10):
    _open(mcp, base, "mole.html")
    assert "started" in mcp.evaluate(f"start({rounds}, 600, 700, 1500)")


def _rounds(mcp):
    return _js(mcp, "log.rounds")


def test_1_whack_a_mole_600ms_targets_through_a_workflow(mcp, base):
    _play(mcp, base)
    steps = [{"foreach": list(range(10)), "as": "n", "steps": [
        {"tool": "wait_and_click", "args": {"selector": ".mole.up", "timeout": 5},
         "continue_on_error": True}]}]
    reply = mcp.call("workflow_run", steps=steps, stop_on_error=False, output="full", _timeout=120)
    assert not reply.failed, reply.text
    report = json.loads(reply.text)
    results = [e for e in report["completed"] if e.get("tool") == "wait_and_click"]
    assert len(results) == 10 and all("ms" in e for e in results), report
    rounds = _rounds(mcp)
    caught = [r for r in rounds if r["hit"] is not None]
    latency = [r["hit"] - r["appear"] for r in caught]
    MEASURED["workflow_caught"] = f"{len(caught)} of {len(rounds)}"
    MEASURED["appear_to_press_ms"] = {
        "median": round(statistics.median(latency), 1), "max": round(max(latency), 1)}
    gaps = [int(e["result"].split("pressed ")[1].split("ms")[0]) for e in results if e["ok"]]
    MEASURED["poll_to_press_ms"] = {"median": statistics.median(gaps), "max": max(gaps)}
    print("\nwait_and_click moles:", MEASURED)
    assert len(caught) >= 9, (len(caught), rounds, [e["result"] for e in results])
    assert all(r["trusted"] is True for r in caught)
    first = next(e["result"] for e in results if e["ok"])
    assert "clicked (" in first and "ms after that poll's hit test" in first, first
    assert "page changed" in first, first


def test_2_the_page_saw_trusted_pointerdown_and_mousedown(mcp, base):
    events = _js(mcp, "log.events")
    types = {e["type"] for e in events}
    assert {"pointerdown", "mousedown", "mouseup", "click"} <= types, events
    assert all(e["trusted"] is True for e in events), events
    down = next(e for e in events if e["type"] == "mousedown")
    up = next(e for e in events if e["type"] == "mouseup")
    assert (down["button"], down["buttons"], up["buttons"]) == (0, 1, 0), (down, up)


def test_3_the_same_page_through_batch_wait_then_click(mcp, base):
    _play(mcp, base)
    actions = []
    for _ in range(10):
        actions += [{"type": "wait", "selector": ".mole.up", "timeout": 5},
                    {"type": "click", "selector": ".mole.up"}]
    reply = mcp.call("batch_actions", actions=actions, _timeout=180)
    rounds = _rounds(mcp)
    caught = [r for r in rounds if r["hit"] is not None]
    MEASURED["batch_wait_then_click_caught"] = f"{len(caught)} of {len(rounds)}"
    print("\nbatch wait+click moles:", MEASURED["batch_wait_then_click_caught"])
    print(reply.text[:900])
    assert "(" in reply.text and " ms)" in reply.text  # each line says how long it took


def test_4_a_target_that_moves_every_100ms(mcp, base):
    _open(mcp, base, "mover.html")
    for _ in range(10):
        reply = mcp.call("wait_and_click", selector="#m", timeout=3)
        assert not reply.failed, reply.text
    downs = _js(mcp, "downs")
    on_target = [d for d in downs if d["id"] == "m" and d["trusted"]]
    MEASURED["mover_hits"] = f"{len(on_target)} of {len(downs)}"
    print("\nmover:", MEASURED["mover_hits"])
    assert len(downs) == 10 and len(on_target) >= 8, downs


def test_5_a_covered_target_is_refused_and_nothing_is_pressed(mcp, base):
    _open(mcp, base, "cover.html")
    reply = mcp.call("wait_and_click", selector="#t", timeout=0.6)
    assert reply.text.startswith("Error:"), reply.text
    assert "covered by" in reply.text and "#ov" in reply.text, reply.text
    assert "Nothing was pressed" in reply.text, reply.text
    assert _js(mcp, "downs") == []


def test_6_a_cover_that_goes_away_lets_the_press_through(mcp, base):
    _open(mcp, base, "cover.html")
    assert "armed" in mcp.evaluate("arm(700)")
    reply = mcp.call("wait_and_click", selector="#t2", timeout=5)
    assert not reply.failed, reply.text
    downs = _js(mcp, "downs")
    assert [d["target"] for d in downs if d["type"] == "mousedown"] == ["t2"], downs
    waited = int(reply.text.split("clickable ")[1].split("ms")[0])
    assert 200 <= waited <= 2500, reply.text


def test_7_a_timeout_is_an_error_that_says_why(mcp, base):
    reply = mcp.call("wait_and_click", selector="#nope", timeout=0.5)
    assert reply.text.startswith("Error:"), reply.text
    assert "never became clickable" in reply.text and "no element matches" in reply.text, reply.text
    assert 0.4 <= reply.seconds <= 8, reply.seconds


def test_8_an_expression_and_the_right_button(mcp, base):
    _open(mcp, base, "cover.html")
    reply = mcp.call("wait_and_click", expression="window.target", button="right", timeout=5)
    assert not reply.failed, reply.text
    assert reply.text.startswith("right-clicked"), reply.text
    downs = _js(mcp, "downs")
    down = next(d for d in downs if d["type"] == "mousedown")
    assert (down["target"], down["button"], down["buttons"], down["trusted"]) == ("t3", 2, 2, True), downs
    assert any(d["type"] == "contextmenu" for d in downs), downs


def test_9_an_expression_that_returns_a_point(mcp, base):
    _open(mcp, base, "cover.html")
    reply = mcp.call("wait_and_click", expression="({x: 460, y: 75})", timeout=2)
    assert not reply.failed, reply.text
    assert "<button#t3>" in reply.text, reply.text
    bad = mcp.call("wait_and_click", expression="'text'", timeout=1)
    assert bad.text.startswith("Error:") and "not an element or {x, y}" in bad.text, bad.text
