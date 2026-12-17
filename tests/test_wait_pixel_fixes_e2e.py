"""wait_for_pixel and friends on real Chrome: the whole viewport at a high device pixel ratio (#57), a miss that is
a result (#58), one key per box (#59), a frame already held (#60), a workflow refused whole before it starts (#61),
and a track that says where two objects touched (#63). Local pages, throwaway profile, headless. Needs MCP_E2E=1."""
import asyncio
import http.server
import json
import os
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# a red disc that shows after 400 ms at a place the page states
LATE = """<!doctype html><body style="margin:0;background:#222"><script>
setTimeout(() => { const d = document.createElement('div');
  d.style.cssText = 'position:absolute;left:802px;top:432px;width:36px;height:36px;border-radius:50%;background:#ff0000';
  document.body.appendChild(d); }, 400);</script></body>"""

# red from the start
RED = """<!doctype html><body style="margin:0;background:#222"><div style="position:absolute;left:100px;top:100px;
width:60px;height:60px;background:#ff0000"></div></body>"""

# nothing red, ever
NONE = """<!doctype html><body style="margin:0;background:#222"></body>"""

# four lanes; lanes 0 and 2 light red together after 900 ms, and the page records every key it gets
LANES = """<!doctype html><body style="margin:0;background:#222"><script>
window.keys = [];
addEventListener('keydown', e => window.keys.push([e.key, e.isTrusted, performance.now()]));
for (let i = 0; i < 4; i++) { const d = document.createElement('div'); d.id = 'l' + i;
  d.style.cssText = 'position:absolute;top:50px;width:80px;height:80px;background:#333;left:' + (i * 100) + 'px';
  document.body.appendChild(d); }
setTimeout(() => { for (const i of [0, 2]) document.getElementById('l' + i).style.background = '#ff0000';
  window.litAt = performance.now(); }, 900);</script></body>"""

# two red squares that move towards each other, pass and part, drawn on a canvas
CROSS = """<!doctype html><body style="margin:0"><canvas id=c width=700 height=200></canvas><script>
const x = c.getContext('2d'); const t0 = performance.now();
function f(t) { const k = Math.min(1, (t - t0) / 1500);
  x.fillStyle = '#111'; x.fillRect(0, 0, 700, 200); x.fillStyle = '#ff0000';
  x.fillRect(50 + 500 * k, 60, 30, 30); x.fillRect(620 - 500 * k, 66, 30, 30); requestAnimationFrame(f); }
requestAnimationFrame(f);</script></body>"""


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
    srv.pages = {"/late": LATE, "/red": RED, "/none": NONE, "/lanes": LANES, "/cross": CROSS}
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


def run(lp, name, *args, **kwargs):
    from mcp_stealth_chrome.server import mcp
    return lp.run_until_complete(mcp._tool_manager._tools[name].fn(*args, **kwargs))


def js(lp, expression):
    return run(lp, "evaluate", expression)


@pytest.fixture(scope="module")
def shots(tmp_path_factory):
    from mcp_stealth_chrome.tools import visual as tools_visual
    folder = tmp_path_factory.mktemp("shots")
    mp = pytest.MonkeyPatch()
    mp.setattr(tools_visual, "SCREENSHOT_DIR", folder)
    yield folder
    mp.undo()


@pytest.fixture(scope="module")
def browser(loop, shots):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


@pytest.fixture()
def page(loop, browser, server):
    def open_(path):
        out = run(loop, "navigate", f"http://localhost:{server.server_port}{path}", auto_verify=False, focus=False)
        assert out.startswith("Navigated"), out
    yield open_
    from mcp_stealth_chrome import held_input
    for held in list(held_input._HELD.values()):
        loop.run_until_complete(held_input.release_all(held.tab, "test teardown"))


def jsonout(out):
    assert not out.startswith("Error"), out
    return json.loads(out)


@pytest.fixture()
def dpr3(loop, browser):
    """A 1400x900 viewport at devicePixelRatio 3: 4200x2700 = 11.3 million device pixels."""
    from mcp_stealth_chrome.state import BrowserState
    from nodriver.cdp import emulation
    tab = BrowserState.active_tab()
    loop.run_until_complete(tab.send(emulation.set_device_metrics_override(
        width=1400, height=900, device_scale_factor=3, mobile=False)))
    time.sleep(0.4)
    yield
    loop.run_until_complete(tab.send(emulation.clear_device_metrics_override()))


# #57 ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("source", ["screencast", "capture", "auto"])
def test_the_whole_viewport_at_dpr_three_is_searched_at_css_size_and_says_so(loop, page, dpr3, source):
    page("/late")
    assert js(loop, "window.devicePixelRatio + 'x' + innerWidth") == "3x1400"
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=6000, source=source))
    assert r["met"] and abs(r["x"] - 820) <= 3 and abs(r["y"] - 450) <= 3, r
    assert r["px_per_css"] == 1.0 and r["resolution"] == "css", r
    assert any("CSS resolution" in n for n in r["notes"]), r
    if source != "auto":
        assert r["source"] == source, r


def test_a_small_region_at_dpr_three_keeps_full_resolution(loop, page, dpr3):
    page("/late")
    r = jsonout(run(loop, "wait_for_pixel", {"x": 700, "y": 350, "width": 300, "height": 200}, "color", "#ff0000", 40,
                    timeout_ms=6000, source="capture"))
    assert r["px_per_css"] == 3.0 and "resolution" not in r and abs(r["x"] - 820) <= 2, r


# #58 ------------------------------------------------------------------------------------------------

def test_a_miss_can_be_a_result_and_a_workflow_branches_on_it(loop, page):
    page("/none")
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=400, on_timeout="result"))
    assert r["met"] is False and r["timed_out"] is True and r["most_seen"] == 0 and "waited_ms" in r, r
    assert run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=300).startswith("Error:")
    steps = [
        {"tool": "wait_for_pixel", "save_as": "g",
         "args": {"condition": "color", "color": "#ff0000", "timeout_ms": 400, "on_timeout": "result"}},
        {"if": {"value": "${g.met}", "falsy": True},
         "then": [{"tool": "evaluate", "args": {"expression": "window.branch = 'missed'"}}],
         "else": [{"tool": "evaluate", "args": {"expression": "window.branch = 'met'"}}]},
    ]
    out = json.loads(run(loop, "workflow_run", steps))
    assert not out.get("failed_at"), out
    assert js(loop, "window.branch") == "missed"
    assert run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=300, on_timeout="never").startswith("Error:")


# #59 ------------------------------------------------------------------------------------------------

def test_each_box_that_met_on_the_frame_presses_its_own_key_once(loop, page):
    page("/lanes")
    boxes = [{"x": i * 100 + 10, "y": 60, "width": 60, "height": 60, "then_key": k}
             for i, k in enumerate("abcd")]
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=6000, regions=boxes))
    assert [g["met"] for g in r["regions"]] == [True, False, True, False], r
    assert [p["index"] for p in r["pressed_regions"]] == [0, 2], r
    assert all(p["sent"] and p["sent_ms_after_frame"] < 400 for p in r["pressed_regions"]), r
    assert "pressed" in r["regions"][0] and "pressed" not in r["regions"][1], r
    time.sleep(0.2)
    keys = json.loads(js(loop, "JSON.stringify(window.keys)"))
    assert [k[0] for k in keys] == ["a", "c"] and all(k[1] is True for k in keys), keys


def test_a_top_level_then_key_still_presses_one_key(loop, page):
    page("/lanes")
    box = [{"x": 0, "y": 60, "width": 80, "height": 60}, {"x": 200, "y": 60, "width": 80, "height": 60}]
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=6000, regions=box, then_key="z"))
    assert r["pressed"]["sent"] and "pressed_regions" not in r, r
    time.sleep(0.2)
    assert [k[0] for k in json.loads(js(loop, "JSON.stringify(window.keys)"))] == ["z"]


# #60 ------------------------------------------------------------------------------------------------

def test_a_screen_that_already_matches_answers_from_the_held_frame_inside_a_short_timeout(loop, page):
    page("/red")
    time.sleep(0.3)
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=80))
    assert r["met"] and r["answered_from"] == "held_frame" and r["frame_age_ms"] >= 0, r
    assert r["waited_ms"] <= 80 + 120, r        # the source's own opening is in it, and said when it is over
    if r["waited_ms"] > 80:
        assert any("over timeout_ms" in n for n in r["notes"]), r


# #63 ------------------------------------------------------------------------------------------------

def test_two_squares_that_pass_each_other_are_reported_as_a_crossing(loop, page, shots):
    page("/cross")
    r = jsonout(run(loop, "screenshot_burst", None, 30, 40, "none", track=True, color="#ff0000", min_area=100,
                    max_jump=80))
    tr = r["track"]
    assert tr["crossings"], tr
    c = tr["crossings"][0]
    assert c["ids_may_be_swapped_after"] is True and len(c["tracks"]) == 2, c
    assert any("crossing" in n for n in r["notes"]), r


# #61 ------------------------------------------------------------------------------------------------

def test_a_workflow_with_two_bad_steps_runs_nothing_and_names_both(loop, page):
    page("/lanes")
    steps = [
        {"tool": "evaluate", "args": {"expression": "window.marker = 'ran'"}},
        {"tool": "screenshot_burst", "args": {"cout": 3}},
        {"tool": "wait_for_pixel", "args": {"condition": "color", "colour": "#f00"}},
        {"tool": "evaluate", "args": {"expression": "${x}"}},
    ]
    out = run(loop, "workflow_run", steps)
    assert out.startswith("Error:") and "2 steps refused before anything ran" in out, out
    assert "step 1: " in out and "cout" in out and "step 2: " in out and "colour" in out and "nothing ran" in out, out
    assert js(loop, "window.marker === undefined") in ("true", "True"), "step 0 must not have run"
