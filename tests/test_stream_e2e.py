"""wait_for_pixel stream mode (duration_ms) on real Chrome: a rhythm page, lanes, edges, cooldown, holds, stops.

Local pages, throwaway profile, headless. Needs MCP_E2E=1.
"""
import asyncio
import contextlib
import http.server
import json
import os
import threading
import time

import pytest

import _rhythm

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

LANES = """<!doctype html><body style="margin:0;background:#222"><script>
window.ev = [];
addEventListener('keydown', e => window.ev.push(['down', e.key, performance.now(), e.repeat, e.isTrusted]));
addEventListener('keyup', e => window.ev.push(['up', e.key, performance.now()]));
for (let i = 0; i < 4; i++) { const d = document.createElement('div'); d.id = 'l' + i;
  d.style.cssText = 'position:absolute;top:50px;width:80px;height:80px;background:#333;left:' + (i * 100) + 'px';
  document.body.appendChild(d); }
// a script: [[ms, lane, 'on'|'off'], ...] from now
window.play = (steps) => { const t0 = performance.now(); steps.forEach(([ms, lane, what]) =>
  setTimeout(() => { document.getElementById('l' + lane).style.background = what === 'on' ? '#ff0000' : '#333'; }, ms));
  return t0; };
window.downs = (k) => ev.filter(e => e[0] === 'down' && (!k || e[1] === k));
window.ups = (k) => ev.filter(e => e[0] === 'up' && (!k || e[1] === k));
</script></body>"""
SLOW = """<!doctype html><body style="margin:0;background:#222"><div id=a style="width:60px;height:60px;background:#333"></div>
<script>setInterval(() => { const a = document.getElementById('a'); a.style.background = a.style.background === 'rgb(255, 0, 0)' ? '#333' : '#ff0000'; }, 500);</script></body>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        body = self.server.pages.get(self.path.split("?")[0])
        if body is None:
            self.send_error(404)
            return
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def server():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    notes = _rhythm.schedule()
    srv.notes = notes
    srv.pages = {"/lanes": LANES, "/slow": SLOW, "/rhythm": _rhythm.page_html(notes)}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.fixture(scope="module")
def loop():
    lp = asyncio.new_event_loop()
    asyncio.set_event_loop(lp)
    try:
        yield lp
    finally:
        lp.run_until_complete(asyncio.sleep(0.4))
        pending = [t for t in asyncio.all_tasks(lp) if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            lp.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        lp.close()


def tool(name):
    from mcp_stealth_chrome.server import mcp
    return mcp._tool_manager._tools[name].fn


def run(lp, name, *args, **kwargs):
    return lp.run_until_complete(tool(name)(*args, **kwargs))


def js(lp, expression):
    return run(lp, "evaluate", expression)


def jsonout(out):
    assert not out.startswith("Error"), out
    return json.loads(out)


@pytest.fixture(scope="module")
def browser(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


@pytest.fixture()
def page(loop, browser, server):
    def open_(path):
        out = run(loop, "navigate", f"http://localhost:{server.server_port}{path}", auto_verify=False, focus=False)
        assert out.startswith("Navigated"), out
        time.sleep(0.25)
    yield open_


def box(i, **extra):
    return {"x": i * 100, "y": 50, "width": 80, "height": 80, **extra}


COLOR = {"condition": "color", "color": "#ff0000", "min_pixels": 300}


def stream_during(loop, steps, boxes, duration_ms, **kw):
    """Start the stream, then the page's script 0.4 s later, and return the stream's parsed reply."""
    async def go():
        task = asyncio.ensure_future(tool("wait_for_pixel")(regions=boxes, duration_ms=duration_ms, **{**COLOR, **kw}))
        await asyncio.sleep(0.4)
        await tool("evaluate")(f"play({json.dumps(steps)})")
        return await task
    return jsonout(loop.run_until_complete(go()))


def page_events(loop, name="downs", key=None):
    return json.loads(js(loop, f"JSON.stringify({name}({json.dumps(key)}))"))


# the rhythm page -----------------------------------------------------------------------------------

def _score(loop):
    data = json.loads(js(loop, "score()"))
    return json.loads(data) if isinstance(data, str) else data


def stream_rhythm(loop, server, page, hold=True, **kw):
    page("/rhythm")
    boxes = [{**b, "then_key": _rhythm.KEYS[i], **({"hold_ms": 2000} if hold else {})}
             for i, b in enumerate(_rhythm.lane_boxes())]
    js(loop, "start(900)")
    out = jsonout(run(loop, "wait_for_pixel", regions=boxes, duration_ms=server.notes[-1]["at"] + 2000,
                      condition="color", color="#ff0000", min_pixels=120, tolerance=40, note_dwell_ms=100, **kw))
    time.sleep(0.2)
    return out, _score(loop)


def test_the_stream_hits_the_notes_of_a_rhythm_page(loop, server, page):
    out, score = stream_rhythm(loop, server, page)
    assert out["stream"] and out["ended"] == "duration" and out["source"] == "screencast", out
    assert score["untrusted"] == 0
    assert score["counts"].get("double", 0) == 0, score["counts"]
    assert score["hits"] >= 0.9 * score["notes"], (score["counts"], score["strays"], [r for r in score["rows"] if r["result"] != "hit"], out["frames"])
    assert score["strays"] <= 2
    assert sum(l["edges"] for l in out["lanes"]) == out["edges_total"]
    row = out["presses"][0]
    for k in ("lane", "frame_epoch", "frame_age_ms", "sent_ms_after_frame", "dispatch_ms", "pixels"):
        assert k in row, row


# one lane at a time ----------------------------------------------------------------------------------

def pulses(lane, *spans):
    """[[ms, lane, on], [ms, lane, off], ...] for (start, stop) spans."""
    out = []
    for a, b in spans:
        out += [[a, lane, "on"], [b, lane, "off"]]
    return out


def test_cooldown_stops_a_double_press_and_zero_cooldown_does_not(loop, page):
    page("/lanes")
    steps = pulses(0, (0, 50), (100, 150), (200, 250), (300, 350))
    out = stream_during(loop, steps, [box(0, then_key="a")], 1500, cooldown_ms=500)
    lane = out["lanes"][0]
    assert lane["presses_sent"] == 1 and lane["suppressed_by_cooldown"] >= 2, lane
    assert len(page_events(loop, "downs", "a")) == 1
    js(loop, "ev.length = 0")
    out = stream_during(loop, steps, [box(0, then_key="a")], 1500, cooldown_ms=0)
    assert out["lanes"][0]["presses_sent"] >= 3 and out["lanes"][0]["suppressed_by_cooldown"] == 0
    assert len(page_events(loop, "downs", "a")) >= 3


def test_a_rising_edge_presses_once_for_a_note_in_view_over_many_frames(loop, page):
    page("/lanes")
    out = stream_during(loop, pulses(0, (0, 700)), [box(0, then_key="a")], 1500)
    assert out["lanes"][0]["frames_met"] >= 1
    assert out["lanes"][0]["edges"] == 1 and len(page_events(loop, "downs", "a")) == 1
    js(loop, "ev.length = 0")
    out = stream_during(loop, pulses(0, (0, 700)), [box(0, then_key="a")], 1500, edge="level", cooldown_ms=100)
    assert 4 <= out["lanes"][0]["presses_sent"] <= 8, out["lanes"][0]


def test_press_after_ms_delays_one_lane_and_blocks_no_other(loop, page):
    page("/lanes")
    steps = pulses(0, (0, 600)) + pulses(1, (0, 80), (150, 230), (300, 380))
    out = stream_during(loop, steps, [box(0, then_key="a", press_after_ms=300), box(1, then_key="b")], 1800)
    downs = page_events(loop, "downs")
    keys = [d[1] for d in downs]
    assert keys.count("a") == 1 and keys.count("b") == 3, keys
    t_a = next(d[2] for d in downs if d[1] == "a")
    t_b = [d[2] for d in downs if d[1] == "b"]
    assert 240 <= t_a - t_b[0] <= 400, (t_a - t_b[0])     # lane 0 waited about 300 ms from its frame
    assert t_b[1] < t_a and t_b[1] - t_b[0] < 250, (t_b, t_a)   # lane 1 went on pressing meanwhile
    row = next(p for p in out["presses"] if p["lane"] == 0)
    assert row["wanted_after_frame_ms"] == 300 and 295 <= row["sent_ms_after_frame"] <= 340, row


def test_hold_ms_holds_until_the_condition_ends_or_the_time_is_up(loop, page):
    page("/lanes")
    steps = pulses(0, (0, 500)) + pulses(1, (0, 1500)) + pulses(2, (0, 1200))
    out = stream_during(loop, steps, [box(0, then_key="a", hold_ms=2000), box(1, then_key="b", hold_ms=300),
                                      box(2, then_key="c", hold_ms=2000)], 2500)
    rows = {p["lane"]: p for p in out["presses"]}
    assert rows[0]["released_by"] == "condition_false" and 400 <= rows[0]["held_ms"] <= 700, rows[0]
    assert rows[1]["released_by"] == "hold_ms" and 280 <= rows[1]["held_ms"] <= 360, rows[1]
    assert rows[2]["released_by"] == "condition_false" and 1000 <= rows[2]["held_ms"] <= 1400, rows[2]
    for k in "abc":
        d, u = page_events(loop, "downs", k), page_events(loop, "ups", k)
        assert len(d) == 1 and len(u) == 1 and not d[0][3] and d[0][4], (k, d, u)   # one trusted keydown, no repeats
    d, u = page_events(loop, "downs", "a")[0][2], page_events(loop, "ups", "a")[0][2]
    assert 400 <= u - d <= 700
    from mcp_stealth_chrome import held_input
    from mcp_stealth_chrome.helpers import select_tab
    assert held_input.held_keys(select_tab(None)) == []


def test_a_hold_is_let_go_when_the_call_is_cancelled(loop, page):
    from mcp_stealth_chrome import held_input
    from mcp_stealth_chrome.helpers import select_tab
    page("/lanes")

    async def go():
        task = asyncio.ensure_future(tool("wait_for_pixel")(
            regions=[box(0, then_key="a", hold_ms=30000)], duration_ms=20000, **COLOR))
        await asyncio.sleep(0.4)
        await tool("evaluate")(f"play({json.dumps(pulses(0, (0, 60000)))})")
        await asyncio.sleep(0.8)
        assert held_input.held_keys(select_tab(None)) == ["a"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return held_input.held_keys(select_tab(None))
    assert loop.run_until_complete(go()) == []
    assert len(page_events(loop, "downs", "a")) == 1 and len(page_events(loop, "ups", "a")) == 1


def test_a_workflow_that_is_cancelled_ends_its_stream_and_lets_go(loop, page):
    from mcp_stealth_chrome import held_input
    from mcp_stealth_chrome.helpers import select_tab
    page("/lanes")
    steps = [{"tool": "wait_for_pixel", "args": {"regions": [box(0, then_key="a", hold_ms=30000)],
                                                  "duration_ms": 20000, **COLOR}}]

    async def go():
        task = asyncio.ensure_future(tool("workflow_run")(steps=steps))
        await asyncio.sleep(0.4)
        await tool("evaluate")(f"play({json.dumps(pulses(0, (0, 60000)))})")
        await asyncio.sleep(0.8)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.3)
        return held_input.held_keys(select_tab(None))
    assert loop.run_until_complete(go()) == []
    assert len(page_events(loop, "ups", "a")) == 1


def test_take_over_ends_the_stream_and_lets_go_of_the_keys(loop, page, monkeypatch):
    from mcp_stealth_chrome import held_input, presence
    from mcp_stealth_chrome.helpers import select_tab
    page("/lanes")
    flag = {"on": False}
    monkeypatch.setattr(presence, "person_holds", lambda browser: flag["on"])

    async def go():
        task = asyncio.ensure_future(tool("wait_for_pixel")(
            regions=[box(0, then_key="a", hold_ms=30000), box(1, then_key="b")], duration_ms=20000, **COLOR))
        await asyncio.sleep(0.4)
        await tool("evaluate")(f"play({json.dumps(pulses(0, (0, 60000)))})")
        await asyncio.sleep(0.7)
        flag["on"] = True
        out = await asyncio.wait_for(task, 5)
        await tool("evaluate")(f"play({json.dumps(pulses(1, (0, 400)))})")
        await asyncio.sleep(0.6)
        return json.loads(out), held_input.held_keys(select_tab(None))
    out, held = loop.run_until_complete(go())
    assert out["ended"] == "take_over" and out["ran_ms"] < 3000 and held == [], out
    assert len(page_events(loop, "ups", "a")) == 1
    assert page_events(loop, "downs", "b") == []        # nothing pressed after the person took over
    assert any("Take over" in n for n in out["notes"])


def test_a_gap_longer_than_the_notes_dwell_is_named(loop, page):
    page("/slow")
    region = [{"x": 0, "y": 0, "width": 60, "height": 60}]
    out = jsonout(run(loop, "wait_for_pixel", regions=region, duration_ms=2600, note_dwell_ms=100, **COLOR))
    assert out["frames"]["longest_gap_ms"] >= 400 and out["frames"]["gaps_over_note_dwell"] >= 2, out["frames"]
    assert "never seen" in out["gap_note"]
    out = jsonout(run(loop, "wait_for_pixel", regions=region, duration_ms=1500, note_dwell_ms=3000, **COLOR))
    assert out["frames"]["gaps_over_note_dwell"] == 0 and "no gap" in out["gap_note"]


def test_an_ordinary_wait_has_no_stream_fields(loop, page):
    page("/lanes")
    out = jsonout(run(loop, "wait_for_pixel", region=box(0), timeout_ms=300, on_timeout="result", **COLOR))
    assert "stream" not in out and out["timed_out"] is True
