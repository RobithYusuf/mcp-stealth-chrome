"""Closed loops on pixels, on real Chrome: a template that appears late, a blob followed on a canvas,
a key held until a pixel condition holds, a flashlight swept and composited, in one call each.

Every page records what it drew, so the assertions compare with the page's own positions, never with
what a tool said. Local pages, a throwaway profile, headless. Needs MCP_E2E=1.
"""
import asyncio
import base64
import http.server
import json
import math
import os
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


def _pattern(block=5):
    """A 40x40 template of coloured blocks (survives JPEG), as BGR."""
    import numpy as np
    rng = np.random.RandomState(11)
    small = rng.randint(0, 256, (8, 8, 3)).astype(np.uint8)
    return np.kron(small, np.ones((block, block, 1), np.uint8))


def _png(img) -> bytes:
    import cv2
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def tpl_page(left, top, delay):
    uri = "data:image/png;base64," + base64.b64encode(_png(_pattern())).decode()
    return f"""<!doctype html><body style="margin:0;background:#fff">
<script>
setTimeout(() => {{
  const i = new Image(); i.src = "{uri}";
  i.style.cssText = "position:absolute;left:{left}px;top:{top}px;width:40px;height:40px;image-rendering:pixelated";
  document.body.appendChild(i); window.shownAt = performance.now();
}}, {delay});
</script></body>"""


# A blob that moves on a canvas; the page keeps every position it drew with its time.
BLOB = """<!doctype html><body style="margin:0"><canvas id=c width=700 height=400></canvas><script>
const x = c.getContext('2d'); window.T = [];
function f(t) { const bx = 350 + 250 * Math.cos(t / 900), by = 200 + 120 * Math.sin(t / 900);
  x.fillStyle = '#222'; x.fillRect(0, 0, 700, 400); x.fillStyle = '#ff0000';
  x.beginPath(); x.arc(bx, by, 18, 0, 7); x.fill(); window.T.push([bx, by, performance.now()]);
  requestAnimationFrame(f); }
requestAnimationFrame(f);</script></body>"""

# A blob that appears after 400 ms and then stays, at a place the page states.
STILL = """<!doctype html><body style="margin:0;background:#222"><script>
setTimeout(() => { const d = document.createElement('div');
  d.style.cssText = 'position:absolute;left:402px;top:132px;width:36px;height:36px;border-radius:50%;background:#ff0000';
  document.body.appendChild(d); window.blob = [420, 150]; }, 400);</script></body>"""

# A box held right by ArrowRight; blue pixels show right of the green wall at x=400 once it is past.
HOLD = """<!doctype html><body style="margin:0"><canvas id=c width=700 height=200></canvas><script>
const x = c.getContext('2d'); let bx = 0, down = false; window.keyups = 0; window.clicks = [];
addEventListener('keydown', e => { if (e.key === 'ArrowRight') down = true; });
addEventListener('keyup', e => { if (e.key === 'ArrowRight') { down = false; window.keyups++; } });
addEventListener('mousedown', e => window.clicks.push([e.clientX, e.clientY, e.isTrusted]));
function f() { if (down) bx += 4; window.boxX = bx;
  x.fillStyle = '#111'; x.fillRect(0, 0, 700, 200); x.fillStyle = '#00ff00'; x.fillRect(400, 0, 4, 200);
  x.fillStyle = '#0000ff'; x.fillRect(bx, 90, 20, 20); requestAnimationFrame(f); }
requestAnimationFrame(f);</script></body>"""

# A flashlight over hidden text: black, with the text lit only inside a radius round the pointer.
DARK = """<!doctype html><body style="margin:0;background:#000"><canvas id=c width=500 height=300></canvas><script>
const x = c.getContext('2d'); let mx = -999, my = -999, all = false;
addEventListener('mousemove', e => { mx = e.clientX; my = e.clientY; });
window.reveal = () => { all = true; };
function text() { x.fillStyle = '#fff'; x.font = 'bold 110px sans-serif'; x.textAlign = 'center';
  x.textBaseline = 'middle'; x.fillText('1H9II', 250, 150); }
function f() { x.fillStyle = '#000'; x.fillRect(0, 0, 500, 300); x.save(); x.beginPath();
  if (all) x.rect(0, 0, 500, 300); else x.arc(mx, my, 60, 0, 7); x.clip(); text(); x.restore();
  requestAnimationFrame(f); }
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
    srv.pages = {"/blob": BLOB, "/still": STILL, "/hold": HOLD, "/dark": DARK}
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
    """The screenshots folder of the tools under test, off the real ~/.mcp-stealth."""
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
    def open_(path, html=None):
        if html is not None:
            server.pages[path] = html
        out = run(loop, "navigate", f"http://localhost:{server.server_port}{path}",
                  auto_verify=False, focus=False)
        assert out.startswith("Navigated"), out
    yield open_
    from mcp_stealth_chrome import held_input
    for held in list(held_input._HELD.values()):
        loop.run_until_complete(held_input.release_all(held.tab, "test teardown"))


def jsonout(out):
    assert not out.startswith("Error"), out
    return json.loads(out)


# (1) find_by_image: a template that appears after a delay ----------------------------------------


def test_a_template_that_appears_late_is_found_in_wait_mode_within_two_pixels(loop, page, tmp_path):
    tpl = tmp_path / "t.png"
    tpl.write_bytes(_png(_pattern()))
    page("/tpl", tpl_page(left=313, top=207, delay=900))
    started = time.monotonic()
    r = jsonout(run(loop, "find_by_image", str(tpl), 0.85, {"x": 200, "y": 100, "width": 300, "height": 250},
                    timeout_ms=6000))
    took = (time.monotonic() - started) * 1000
    assert abs(r["x"] - (313 + 20)) <= 2 and abs(r["y"] - (207 + 20)) <= 2, r
    assert r["found"] and r["score"] >= 0.85 and r["source"] == "screencast", r
    assert r["frames"] >= 1 and r["waited_ms"] <= took + 50 and r["waited_ms"] < 2500, r
    assert r["ms_per_frame"] is None or r["ms_per_frame"] < 100, r
    # the page's own position of the image, not the test's arithmetic
    assert js(loop, "document.images[0].getBoundingClientRect().left") == "313"


def test_a_single_look_is_found_or_missed_with_the_best_score(loop, page, tmp_path):
    tpl = tmp_path / "t.png"
    tpl.write_bytes(_png(_pattern()))
    page("/tpl", tpl_page(left=50, top=60, delay=0))
    time.sleep(0.3)
    r = jsonout(run(loop, "find_by_image", str(tpl)))
    assert r["found"] and abs(r["x"] - 70) <= 2 and abs(r["y"] - 80) <= 2 and r["source"] == "capture", r
    # a search of an area that does not hold it is a miss, with the best score and no coordinates claimed
    miss = jsonout(run(loop, "find_by_image", str(tpl), 0.85, {"x": 400, "y": 300, "width": 200, "height": 150}))
    assert miss["found"] is False and "x" not in miss and miss["score"] < 0.85, miss


def test_a_miss_after_the_timeout_says_frames_searched_and_the_best_score(loop, page, tmp_path):
    tpl = tmp_path / "t.png"
    tpl.write_bytes(_png(_pattern()))
    page("/tpl", tpl_page(left=50, top=60, delay=60000))
    out = run(loop, "find_by_image", str(tpl), timeout_ms=700)
    assert out.startswith("Error:") and "not found within 700 ms" in out, out
    assert "frame" in out and "searched" in out and "best score" in out, out


def test_click_at_image_waits_for_the_image_and_clicks_its_centre(loop, page, tmp_path):
    tpl = tmp_path / "t.png"
    tpl.write_bytes(_png(_pattern()))
    html = tpl_page(left=140, top=90, delay=500).replace(
        "</script>", "addEventListener('mousedown', e => window.down = [e.clientX, e.clientY, e.isTrusted]);</script>")
    page("/tpl", html)
    out = run(loop, "click_at_image", str(tpl), timeout_ms=5000, humanize=False, verify=False)
    assert out.startswith("clicked image match"), out
    x, y, trusted = json.loads(js(loop, "JSON.stringify(window.down)"))
    assert abs(x - 160) <= 2 and abs(y - 110) <= 2 and trusted is True, (x, y, trusted)


def test_a_template_is_found_at_a_device_pixel_ratio_of_two(loop, page, tmp_path):
    import cv2
    from mcp_stealth_chrome.state import BrowserState
    from nodriver.cdp import emulation
    tpl = tmp_path / "t2.png"
    tpl.write_bytes(_png(cv2.resize(_pattern(), (80, 80), interpolation=cv2.INTER_NEAREST)))
    page("/tpl", tpl_page(left=213, top=77, delay=300))
    tab = BrowserState.active_tab()
    loop.run_until_complete(tab.send(emulation.set_device_metrics_override(
        width=900, height=600, device_scale_factor=2, mobile=False)))
    try:
        time.sleep(0.4)
        assert js(loop, "window.devicePixelRatio") == "2"
        r = jsonout(run(loop, "find_by_image", str(tpl), timeout_ms=5000))
        assert abs(r["x"] - 233) <= 2 and abs(r["y"] - 97) <= 2, r
        one = jsonout(run(loop, "find_by_image", str(tpl)))  # a capture is at two pixels per CSS pixel
        assert abs(one["x"] - 233) <= 2 and abs(one["y"] - 97) <= 2 and one["px_per_css"] == 2.0, one
        assert r["px_per_css"] in (1.0, 2.0), r
    finally:
        loop.run_until_complete(tab.send(emulation.clear_device_metrics_override()))


# (2) wait_for_pixel ----------------------------------------------------------------------------


def test_color_finds_a_blob_that_appears_and_its_centroid_is_where_the_page_put_it(loop, page):
    page("/still")
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=5000))
    assert r["met"] and abs(r["x"] - 420) <= 2 and abs(r["y"] - 150) <= 2, r
    assert js(loop, "JSON.stringify(window.blob)") == "[420,150]"
    box = r["bbox"]
    assert abs(box["x"] - 402) <= 2 and abs(box["width"] - 36) <= 3, r
    assert r["source"] == "screencast" and r["frames"] >= 1 and r["pixels"] > 900, r


def test_a_moving_blob_is_followed_and_the_centroid_is_one_the_page_drew(loop, page):
    page("/blob")
    hits = []
    for _ in range(6):
        r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=4000))
        now = float(js(loop, "performance.now()"))
        trail = json.loads(js(loop, "JSON.stringify(window.T.slice(-90))"))
        # the centroid is of a frame a few frames old: nearest drawn position in the last 250 ms
        near = min(math.hypot(r["x"] - bx, r["y"] - by) for bx, by, t in trail if now - t < 250)
        hits.append(near)
    assert max(hits) <= 4.0, hits


def test_the_capture_source_gives_the_same_answer_and_says_how_slow_it_is(loop, page):
    page("/still")
    time.sleep(0.6)
    cap = jsonout(run(loop, "wait_for_pixel", {"x": 300, "y": 50, "width": 250, "height": 200}, "color", "#f00",
                      timeout_ms=5000, source="capture"))
    sc = jsonout(run(loop, "wait_for_pixel", {"x": 300, "y": 50, "width": 250, "height": 200}, "color", "#f00",
                     timeout_ms=5000, source="screencast"))
    assert cap["source"] == "capture" and sc["source"] == "screencast", (cap, sc)
    assert abs(cap["x"] - sc["x"]) <= 1 and abs(cap["y"] - sc["y"]) <= 1, (cap, sc)
    assert abs(cap["x"] - 420) <= 2 and abs(cap["y"] - 150) <= 2, cap
    assert cap["ms_per_frame"] is not None and cap["ms_per_frame"] > 0, cap


def test_changed_returns_where_it_changed_and_stable_waits_out_the_motion(loop, page):
    page("/still")
    r = jsonout(run(loop, "wait_for_pixel", None, "changed", timeout_ms=5000))
    assert abs(r["x"] - 420) <= 4 and abs(r["y"] - 150) <= 4 and r["pixels"] >= 900, r
    page("/blob")
    out = run(loop, "wait_for_pixel", {"x": 0, "y": 0, "width": 700, "height": 400}, "stable", stable_ms=400,
              timeout_ms=1500)
    assert out.startswith("Error:") and "kept changing" in out and "frames sampled" in out, out
    page("/still")
    time.sleep(0.7)
    s = jsonout(run(loop, "wait_for_pixel", None, "stable", stable_ms=300, timeout_ms=4000))
    assert s["met"] and 280 <= s["waited_ms"] <= 1500 and s["stable_for_ms"] >= 300, s


def test_a_colour_that_never_comes_is_an_error_with_frames_and_the_most_seen(loop, page):
    page("/blob")
    out = run(loop, "wait_for_pixel", None, "color", "#00ff00", 20, timeout_ms=800)
    assert out.startswith("Error:") and "never covered 4 pixels (most seen: 0)" in out, out
    assert "frames sampled from the screencast" in out and "ms a frame" in out, out


def test_a_region_outside_the_viewport_or_without_area_is_refused_not_measured(loop, page):
    page("/still")
    for region, words in (({"x": 5000, "y": 0, "width": 50, "height": 50}, "outside the viewport"),
                          ({"x": 0, "y": 0, "width": 0, "height": 50}, "no area")):
        for name, kw in (("wait_for_pixel", {"condition": "changed"}), ("screenshot_burst", {"count": 2})):
            out = run(loop, name, region, **kw)
            assert out.startswith("Error:") and words in out, (name, out)
    out = run(loop, "wait_for_pixel", {"x": 0, "y": 0, "width": 99999, "height": 99999}, "color", "#222",
              timeout_ms=3000, tolerance=5)
    r = json.loads(out)
    assert r["notes"] and "clipped to the viewport" in r["notes"][0], r


def test_while_another_look_holds_the_screencast_a_second_look_shares_it(loop, page):
    from mcp_stealth_chrome import visual
    from mcp_stealth_chrome.state import BrowserState
    from mcp_stealth_chrome.helpers import target_key
    page("/still")
    time.sleep(0.6)
    tab = BrowserState.active_tab()
    geo = loop.run_until_complete(visual.geometry(tab))
    holder = visual.FrameSource(tab, geo, {"x": 0.0, "y": 0.0, "w": 100.0, "h": 100.0}, "screencast")
    loop.run_until_complete(holder.open())
    try:
        assert target_key(tab) in visual._OPEN
        r = jsonout(run(loop, "wait_for_pixel", None, "color", "#f00", 40, timeout_ms=3000))
        assert r["source"] == "screencast" and not any("screencast not used" in n for n in r.get("notes", [])), r
        assert target_key(tab) in visual._OPEN      # the holder still has it after the other look ended
    finally:
        loop.run_until_complete(holder.close())
    assert target_key(tab) not in visual._OPEN


# (3) a workflow that holds a key until a pixel condition holds ---------------------------------


def test_a_workflow_holds_a_key_until_a_pixel_shows_then_clicks_where_it_saw_it(loop, page):
    page("/hold")
    steps = [
        {"tool": "key_down", "args": {"key": "ArrowRight"}},
        {"tool": "wait_for_pixel", "save_as": "p",
         "args": {"region": {"x": 410, "y": 0, "width": 290, "height": 200}, "condition": "color",
                  "color": "#0000ff", "tolerance": 30, "min_pixels": 6, "timeout_ms": 10000}},
        {"tool": "key_up", "args": {"key": "ArrowRight"}},
        {"tool": "mouse_click_xy", "args": {"x": "${p.x}", "y": "${p.y}"}},
    ]
    result = json.loads(run(loop, "workflow_run", steps))
    assert not result.get("failed_at"), result
    time.sleep(0.3)
    bx = float(js(loop, "window.boxX"))
    # blue shows right of x=410 once the box's right edge passes it: box left is about 390 then.
    # The poll and key_up add at most a few frames at 4 px a frame.
    assert 386 <= bx <= 450, bx
    assert js(loop, "window.keyups") == "1"
    x, y, trusted = json.loads(js(loop, "JSON.stringify(window.clicks[0])"))
    assert trusted is True and abs(y - 100) <= 3 and 405 <= x <= 470, (x, y)
    time.sleep(0.3)
    assert float(js(loop, "window.boxX")) == bx, "the key must be up: the box stopped"


def test_the_new_tools_run_in_batch_actions_too(loop, page):
    page("/still")
    out = run(loop, "batch_actions", [
        {"type": "wait_for_pixel", "condition": "color", "color": "#f00", "timeout_ms": 5000},
        {"type": "screenshot_burst", "count": 2, "interval_ms": 10, "combine": "none",
         "region": {"x": 380, "y": 110, "width": 80, "height": 80}},
    ])
    assert "unknown action" not in out and "Error" not in out.split("\n")[0], out


# (4) the burst ---------------------------------------------------------------------------------


def _reference(loop):
    """What the whole canvas shows lit, taken by CDP directly (not by the tool under test)."""
    import cv2
    import numpy as np
    from mcp_stealth_chrome.state import BrowserState
    from nodriver.cdp import page as cdp_page
    js(loop, "window.reveal(); 1")
    time.sleep(0.3)
    tab = BrowserState.active_tab()
    data = loop.run_until_complete(tab.send(cdp_page.capture_screenshot(
        format_="png", clip=cdp_page.Viewport(x=0, y=0, width=500, height=300, scale=1.0))))
    return cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_GRAYSCALE)


GRID = [[x, y] for y in range(30, 300, 40) for x in range(30, 500, 40)]


def _composite(loop, combine="lighten", **kw):
    import cv2
    out = run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 500, "height": 300}, points=GRID,
              interval_ms=0, combine=combine, **kw)
    assert not out.startswith("Error"), out
    path = out.splitlines()[0]
    return out, cv2.imread(path, cv2.IMREAD_GRAYSCALE)


def test_a_flashlight_swept_in_one_call_and_lightened_shows_the_hidden_text_by_pixels(loop, page):
    page("/dark")
    time.sleep(0.3)
    started = time.monotonic()
    out, comp = _composite(loop, "lighten")
    took = time.monotonic() - started
    assert len(GRID) == 84
    ref = _reference(loop)
    assert comp.shape == ref.shape == (300, 500)
    text = ref > 128
    assert text.sum() > 2000
    recall = float((comp[text] > 128).mean())
    stray = float((comp[~text] > 128).mean())
    assert recall >= 0.97 and stray <= 0.01, (recall, stray, out)
    assert "interval_mean_ms=" in out and "stale_frames=0" in out and "source=screencast" in out, out
    # one call replaces 84 moves and 84 screenshots, which took 363 steps in the field
    assert took < 15, took


def test_the_capture_source_composites_the_same_flashlight(loop, page):
    page("/dark")
    time.sleep(0.3)
    out, comp = _composite(loop, "lighten", source="capture")
    ref = _reference(loop)
    assert float((comp[ref > 128] > 128).mean()) >= 0.97, out
    assert "source=capture" in out, out


def test_darken_and_sheet_and_none_write_what_they_say(loop, page, shots):
    import cv2
    page("/dark")
    time.sleep(0.3)
    out, comp = _composite(loop, "darken")
    assert int(comp.max()) < 40, "the minimum over frames that are mostly black is black"
    out = run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 500, "height": 300}, 9, 5, "sheet")
    sheet = cv2.imread(out.splitlines()[0])
    assert sheet.shape[1] == 3 * 500 and sheet.shape[0] == 3 * 300, sheet.shape
    out = jsonout(run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 100, "height": 80}, 4, 5, "none"))
    assert len(out["files"]) == 4 and all(os.path.getsize(f) > 0 for f in out["files"])
    assert all(oct(os.stat(f).st_mode & 0o777) == "0o600" for f in out["files"])
    assert out["interval_requested_ms"] == 5 and out["interval_min_ms"] is not None, out


def test_the_interval_reached_is_reported_against_the_one_asked_for(loop, page):
    page("/blob")
    out = run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 200, "height": 200}, 12, 100, "lighten")
    line = next(part for part in out.splitlines() if part.startswith("frames="))
    fields = dict(kv.split("=", 1) for kv in line.split(" · ")[2].replace("burst=", "").split(" ") if "=" in kv)
    mean = float(fields["interval_mean_ms"])
    assert 90 <= mean <= 140, line
    assert fields["interval_requested_ms"] == "100", line


def test_the_burst_says_when_its_first_frame_came_from_the_calls_start(loop, page):
    page("/blob")
    region = {"x": 0, "y": 0, "width": 100, "height": 80}
    before = time.time()
    out = jsonout(run(loop, "screenshot_burst", region, 3, 0, "none"))
    after = time.time()
    assert before - 0.05 <= out["started_epoch"] <= after
    assert out["screencast_was_running"] is False and out["source"] == "screencast", out
    assert 0 <= out["source_open_ms"] <= out["first_frame_after_ms"]
    assert out["first_frame_after_ms"] < (after - before) * 1000

    # a screencast already running on the tab: its newest frame is used at once
    async def go():
        wait = asyncio.ensure_future(tool_fn("wait_for_pixel")(
            region={"x": 300, "y": 300, "width": 20, "height": 20}, condition="color", color="#00ff00", timeout_ms=3000,
            on_timeout="result"))
        await asyncio.sleep(0.5)
        burst = await tool_fn("screenshot_burst")(region, 3, 0, "none")
        await wait
        return burst
    warm = jsonout(loop.run_until_complete(go()))
    assert warm["screencast_was_running"] is True and warm["first_frame_after_ms"] < 40, warm
    assert "first frame came" not in " ".join(warm.get("notes", []))


def test_a_late_first_frame_of_a_cold_screencast_is_named(loop, page, monkeypatch):
    from mcp_stealth_chrome import visual
    page("/blob")
    real = visual.FrameSource._first_valid_frame

    async def slow(self):
        await asyncio.sleep(0.12)       # what Chrome's first frame of a tab's first screencast costs
        return await real(self)
    monkeypatch.setattr(visual.FrameSource, "_first_valid_frame", slow)
    out = jsonout(run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 100, "height": 80}, 2, 0, "none"))
    assert out["first_frame_after_ms"] >= 120 and out["screencast_was_running"] is False
    note = next(n for n in out["notes"] if "first frame came" in n)
    assert "source='capture'" in note and "started_epoch" in note


def tool_fn(name):
    from mcp_stealth_chrome.server import mcp
    return mcp._tool_manager._tools[name].fn


def test_a_point_outside_the_viewport_stops_the_burst_before_anything_moves(loop, page):
    page("/dark")
    out = run(loop, "screenshot_burst", None, points=[[10, 10], [9000, 10]])
    assert out.startswith("Error:") and "point (9000,10)" in out and "nothing was moved" in out, out


# (5) over a real client ------------------------------------------------------------------------


def test_the_burst_image_reaches_a_real_client_inline(server, tmp_path):
    import re
    from _protocol import SAFE_ARGS, Client
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path)})
    try:
        r = client.call("browser_launch", _timeout=90, url=f"http://localhost:{server.server_port}/dark",
                        headless=True, persistent=False, extra_args=SAFE_ARGS)
        assert not r.failed, r.text
        time.sleep(0.4)
        pts = [[x, 150] for x in range(40, 480, 40)]
        reply = client.call("screenshot_burst", region={"x": 0, "y": 0, "width": 500, "height": 300},
                            points=pts, interval_ms=0, output_mode="inline_image")
        assert not reply.failed, reply.text
        assert "image" in reply.kinds and "inline_bytes=" in reply.text, (reply.kinds, reply.text)
        assert isinstance((reply.structured or {}).get("result"), str)
        image = next(c for c in reply._raw_content if c.type == "image")
        size = int(re.search(r"inline_bytes=(\d[\d,]*)", reply.text).group(1).replace(",", ""))
        assert size == len(base64.b64decode(image.data))
        assert str(tmp_path) in reply.text.splitlines()[0], reply.text
        # the same call as a workflow step, with the value of the next step read from its result
        flow = client.call("workflow_run", steps=[
            {"tool": "mouse_move", "args": {"x": 250, "y": 150}},
            {"tool": "wait_for_pixel", "save_as": "p",
             "args": {"condition": "color", "color": "#ffffff", "min_pixels": 10, "timeout_ms": 4000}},
            {"tool": "mouse_move", "args": {"x": "${p.x}", "y": "${p.y}"}}])
        assert not flow.failed, flow.text
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


def test_a_running_recording_keeps_the_screencast_for_itself(loop, page, monkeypatch):
    from mcp_stealth_chrome import recording
    page("/still")
    time.sleep(0.6)
    monkeypatch.setattr(recording, "active_for", lambda browser: object())
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#f00", 40, timeout_ms=3000))
    assert r["source"] == "capture" and "a recording is running" in " ".join(r["notes"]), r


def test_a_wait_over_a_moving_canvas_measures_the_screencast_per_frame(loop, page):
    page("/blob")
    out = run(loop, "wait_for_pixel", {"x": 0, "y": 0, "width": 700, "height": 400}, "color", "#00ff00", 20,
              timeout_ms=900)
    import re
    m = re.search(r"(\d+) frames sampled from the screencast, ([\d.]+) ms a frame", out)
    assert m and int(m.group(1)) > 30 and 8 <= float(m.group(2)) <= 40, out


# (5) objects, regions, tracking, frame age and a press on detection -------------------------------
# Two red squares move on a dark canvas at speeds the page states: A goes right at 200 px/s along y=60,
# B goes left at 120 px/s and down at 45 px/s from (600, 250), after a delay go() sets. A red speck of
# 4x4 px sits still at (350, 200). The page records every drawn position with its time, and the
# position of both squares at the moment of every mousedown and keydown, so the tests compare with the
# page's own record and not with the tool's arithmetic.

LANES = """<!doctype html><body style="margin:0"><canvas id=c width=700 height=400></canvas><script>
const x = c.getContext('2d'); let t0 = performance.now(), bDelay = 0;
window.T = []; window.downs = []; window.keys = [];
const P = (now) => { const t = now - t0, tb = t - bDelay;
  return {ax: 20 + 200 * t / 1000, ay: 60, bOn: tb >= 0, bx: 600 - 120 * tb / 1000, by: 250 + 45 * tb / 1000}; };
window.go = (delay) => { t0 = performance.now(); bDelay = delay || 0; window.T = []; window.downs = []; window.keys = []; };
addEventListener('mousedown', e => { const n = performance.now();
  window.downs.push([performance.timeOrigin + n, e.clientX, e.clientY, e.isTrusted, P(n)]); });
addEventListener('keydown', e => { const n = performance.now();
  window.keys.push([performance.timeOrigin + n, e.key, e.isTrusted, e.repeat, P(n)]); });
function f(now) { const p = P(now); x.fillStyle = '#222'; x.fillRect(0, 0, 700, 400);
  x.fillStyle = '#ff0000'; x.fillRect(p.ax, p.ay, 30, 30); x.fillRect(350, 200, 4, 4);
  if (p.bOn) x.fillRect(p.bx, p.by, 30, 30);
  window.T.push([performance.timeOrigin + now, p.ax, p.bOn ? p.bx : null, p.bOn ? p.by : null]);
  requestAnimationFrame(f); }
requestAnimationFrame(f);</script></body>"""

LANE_A = {"x": 0, "y": 30, "width": 700, "height": 80}
LANE_B = {"x": 0, "y": 230, "width": 700, "height": 160}


def lanes(loop, page, delay=0):
    page("/lanes", LANES)
    js(loop, f"go({delay}); 1")
    time.sleep(0.15)  # the first frames after a restart can show the state before it


def trail(loop):
    return json.loads(js(loop, "JSON.stringify(window.T)"))


def test_components_split_two_squares_the_bbox_joined_and_the_speck_is_noise(loop, page):
    lanes(loop, page)
    joined = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=5000))
    assert joined["bbox"]["width"] > 150 and "objects" not in joined, joined  # the old reading: one wide box
    lanes(loop, page)
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=5000, components=True))
    assert len(r["objects"]) == 2, r  # the 4x4 speck is under min_area=20
    tr = trail(loop)
    now = tr[-1][0]
    seen = set()
    for o in r["objects"]:
        assert 700 <= o["area"] <= 1000 and 26 <= o["bbox"]["width"] <= 34 and 26 <= o["bbox"]["height"] <= 34, o
        best = None
        for t, ax, bx, by in tr:
            if now - t > 400:
                continue
            for name, px, py in (("A", ax + 15, 75), ("B", None if bx is None else bx + 15,
                                                      None if by is None else by + 15)):
                if px is not None:
                    d = math.hypot(o["cx"] - px, o["cy"] - py)
                    if best is None or d < best[0]:
                        best = (d, name)
        assert best[0] <= 5.0, (o, best)
        seen.add(best[1])
    assert seen == {"A", "B"}, "one object per square: " + str(r["objects"])
    assert r["pixels"] == sum(o["pixels"] for o in r["objects"]), r  # the speck is out of the count too
    # the bbox and centroid of the top-level reading are still of all the objects together
    assert r["bbox"]["width"] > 150, r
    many = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 90, timeout_ms=5000, components=True,
                       min_area=5))
    assert len(many["objects"]) == 3, many  # the speck is an object once min_area lets it in
    assert many["objects"][-1]["area"] < 20 and many["pixels"] == sum(o["pixels"] for o in many["objects"]), many
    one = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=5000, components=True,
                      max_objects=1))
    assert len(one["objects"]) == 1, one


def test_regions_report_each_box_and_say_which_met(loop, page):
    lanes(loop, page, delay=1100)
    empty = {"x": 0, "y": 130, "width": 60, "height": 60}
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=5000, components=True,
                    regions=[LANE_A, LANE_B, empty]))
    got = {g["index"]: g for g in r["regions"]}
    assert got[0]["met"] is True and got[1]["met"] is False and got[2]["met"] is False, r
    assert got[1]["pixels"] == 0 and got[1]["objects"] == [], r
    assert r["x"] == got[0]["x"] and r["y"] == got[0]["y"] and len(got[0]["objects"]) == 1, r
    assert abs(got[0]["y"] - 75) <= 2 and r["require"] == "any", r
    assert js(loop, "performance.now() - window.T[0][0] + performance.timeOrigin") != "", "page alive"
    lanes(loop, page, delay=1100)
    t_go = float(js(loop, "performance.timeOrigin + performance.now()"))
    both = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=6000,
                       regions=[LANE_A, LANE_B], require="all"))
    assert all(g["met"] for g in both["regions"]), both
    tr = trail(loop)
    b_first = next(t for t, ax, bx, by in tr if bx is not None)
    assert both["waited_ms"] >= (b_first - t_go) - 150, (both["waited_ms"], b_first - t_go)  # waited for B
    by = [g for g in both["regions"] if g["index"] == 1][0]["y"]
    assert 255 <= by <= 330, both
    # a box that never meets: all times out, and says boxes, not the viewport
    out = run(loop, "wait_for_pixel", None, "color", "#ff0000", 40, timeout_ms=700, require="all",
              regions=[LANE_A, empty])
    assert out.startswith("Error:") and "Searched 2 boxes" in out, out


def _draw_time_of(trail_rows, cx):
    """The page time at which square A's centre was at cx (the frame the tool saw)."""
    t, ax, *_ = min(trail_rows, key=lambda row: abs(row[1] + 15 - cx))
    return t


def test_a_click_on_detection_lands_where_the_object_was_and_says_when_it_pressed(loop, page):
    lanes(loop, page)
    r = jsonout(run(loop, "wait_for_pixel", LANE_A, "color", "#ff0000", 40, timeout_ms=5000, components=True,
                    then_click=True))
    p = r["pressed"]
    assert p["sent"] is True and p["effect_checked"] is False and p["action"].startswith("click at"), r
    time.sleep(0.3)
    downs = json.loads(js(loop, "JSON.stringify(window.downs)"))
    assert len(downs) == 1, downs
    t_md, cx, cy, trusted, pos = downs[0]
    assert trusted is True
    obj = r["objects"][0]
    assert (cx, cy) == (obj["x"], obj["y"]), (downs, obj)
    t_draw = _draw_time_of(trail(loop), obj["cx"])
    # the page saw the press sent_ms_after_frame after the frame reached the server, and the frame was
    # drawn some ms before that (23 to 67 ms measured): the page's own clock says so
    lag = (t_md - t_draw) - p["sent_ms_after_frame"]
    assert -5 <= lag <= 90, (lag, t_md - t_draw, p)
    # by then the square had moved on by the speed times that time: the lead a caller has to give
    moved = (pos["ax"] + 15) - obj["cx"]
    assert abs(moved - 0.2 * (p["sent_ms_after_frame"] + lag)) <= 6, (moved, p)
    assert p["detect_ms_after_frame"] <= p["sent_ms_after_frame"] and p["dispatch_ms"] >= 0, p
    assert "wanted_after_frame_ms" not in p and "late_by_ms" not in p, p


def test_press_after_ms_counts_from_the_frame_and_a_late_one_says_by_how_much(loop, page):
    lanes(loop, page)
    r = jsonout(run(loop, "wait_for_pixel", LANE_A, "color", "#ff0000", 40, timeout_ms=5000, components=True,
                    then_click=True, press_after_ms=250))
    p = r["pressed"]
    assert p["wanted_after_frame_ms"] == 250 and "late_by_ms" not in p, p
    assert 250 <= p["sent_ms_after_frame"] <= 275, p
    time.sleep(0.3)
    t_md, _cx, _cy, _tr, pos = json.loads(js(loop, "JSON.stringify(window.downs[0])"))
    t_draw = _draw_time_of(trail(loop), r["objects"][0]["cx"])
    assert 250 - 5 <= (t_md - t_draw) <= 250 + 100, (t_md - t_draw, p)
    # 250 ms at 200 px/s is 50 px, plus the 23 to 67 ms the picture was already old
    assert 50 <= (pos["ax"] + 15 - r["objects"][0]["cx"]) <= 50 + 20, (pos, r["objects"][0])
    lanes(loop, page)
    late = jsonout(run(loop, "wait_for_pixel", LANE_A, "color", "#ff0000", 40, timeout_ms=5000, then_click=True,
                       press_after_ms=1))
    lp = late["pressed"]
    assert lp["late_by_ms"] > 0 and lp["sent_ms_after_frame"] >= lp["detect_ms_after_frame"], lp


def test_a_key_on_detection_is_a_trusted_keydown_at_the_stated_time(loop, page):
    lanes(loop, page)
    r = jsonout(run(loop, "wait_for_pixel", LANE_A, "color", "#ff0000", 40, timeout_ms=5000, components=True,
                    then_key="ArrowLeft", press_after_ms=100))
    p = r["pressed"]
    assert p["sent"] is True and p["action"] == "key ArrowLeft" and p["effect_checked"] is False, r
    time.sleep(0.3)
    keys = json.loads(js(loop, "JSON.stringify(window.keys)"))
    assert len(keys) == 1, keys
    t_kd, key, trusted, repeat, pos = keys[0]
    assert key == "ArrowLeft" and trusted is True and repeat is False, keys
    t_draw = _draw_time_of(trail(loop), r["objects"][0]["cx"])
    assert -5 <= (t_kd - t_draw) - p["sent_ms_after_frame"] <= 90, (t_kd - t_draw, p)
    assert 100 <= p["sent_ms_after_frame"] <= 125, p


def test_a_miss_sends_nothing(loop, page):
    lanes(loop, page)
    out = run(loop, "wait_for_pixel", LANE_A, "color", "#00ff00", 20, timeout_ms=500, then_key="ArrowLeft")
    assert out.startswith("Error:"), out
    time.sleep(0.2)
    assert js(loop, "window.keys.length") == "0" and js(loop, "window.downs.length") == "0"


def test_frame_age_is_how_long_ago_the_frame_reached_the_server(loop, page):
    for source in ("screencast", "capture"):
        lanes(loop, page)
        r = jsonout(run(loop, "wait_for_pixel", LANE_A, "color", "#ff0000", 40, timeout_ms=5000, components=True,
                        source=source))
        answered = time.time() * 1000
        assert r["frame_age_from"] == "reached_the_server" and r["source"] == source, r
        t_draw = _draw_time_of(trail(loop), r["objects"][0]["cx"])
        # the page drew it (answered - t_draw) ago: the age plus the time it took to reach the server
        assert 0 <= r["frame_age_ms"] <= (answered - t_draw), (r["frame_age_ms"], answered - t_draw)
        assert -5 <= (answered - t_draw) - r["frame_age_ms"] <= 100, (r["frame_age_ms"], answered - t_draw, source)


def test_a_miss_names_the_whole_viewport_or_the_box_and_suggests_widening(loop, page):
    lanes(loop, page)
    whole = run(loop, "wait_for_pixel", None, "color", "#00ff00", 20, timeout_ms=500)
    assert "The whole viewport was searched" in whole, whole
    boxed = run(loop, "wait_for_pixel", LANE_A, "color", "#00ff00", 20, timeout_ms=500)
    assert "leave region out to search the whole viewport" in boxed, boxed


def _track_of(out):
    import re
    line = next(x for x in out.splitlines() if " track=" in x or x.startswith("track="))
    info = json.loads(re.search(r"track=(\{.*\})\s*$", line).group(1))
    return info


def test_tracks_give_each_object_its_own_velocity_that_matches_the_pages(loop, page, shots):
    import numpy as np
    lanes(loop, page)
    out = run(loop, "screenshot_burst", None, 30, 40, "lighten", track=True, color="#ff0000", tolerance=40,
              min_area=100)
    assert not out.startswith("Error"), out
    info = _track_of(out)
    assert len(info["tracks"]) == 2 and info["tracked_frames"] >= 15, info
    tr = np.array([[t, ax] for t, ax, bx, by in trail(loop)])
    a_page = np.polyfit(tr[:, 0] / 1000.0, tr[:, 1], 1)[0]
    b = np.array([[t, bx, by] for t, ax, bx, by in trail(loop) if bx is not None])
    bx_page = np.polyfit(b[:, 0] / 1000.0, b[:, 1], 1)[0]
    by_page = np.polyfit(b[:, 0] / 1000.0, b[:, 2], 1)[0]
    assert abs(a_page - 200) < 3 and abs(bx_page + 120) < 3 and abs(by_page - 45) < 3, (a_page, bx_page, by_page)
    ta = next(t for t in info["tracks"] if t["vx"] > 0)
    tb = next(t for t in info["tracks"] if t["vx"] < 0)
    assert abs(ta["vx"] - 200) <= 16 and abs(ta["vy"]) <= 6, (ta, a_page)
    assert abs(tb["vx"] + 120) <= 12 and abs(tb["vy"] - 45) <= 6, (tb, bx_page, by_page)
    assert ta["frames"] >= 15 and tb["frames"] >= 15 and ta["id"] != tb["id"], info
    # the positions listed run along the page's own line: x advances 200 px per second on track A
    (m0, x0, _y0), (m1, x1, _y1) = ta["positions"][0], ta["positions"][-1]
    assert abs((x1 - x0) / ((m1 - m0) / 1000.0) - 200) <= 16, ta["positions"][:3]
    saved = json.load(open(info["tracks_file"]))
    assert os.path.dirname(info["tracks_file"]) == str(shots) and oct(os.stat(info["tracks_file"]).st_mode & 0o777) == "0o600"
    assert sum(len(t["positions"]) for t in saved["tracks"]) == sum(t["frames"] for t in saved["tracks"])


def test_the_burst_with_none_returns_tracks_in_its_json(loop, page):
    lanes(loop, page)
    r = jsonout(run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 700, "height": 400}, 12, 40, "none",
                    track=True, color="#ff0000", tolerance=40, min_area=100))
    assert len(r["track"]["tracks"]) == 2 and r["track"]["tracks"][0]["vx"] is not None, r


def test_a_track_with_nothing_of_that_colour_says_so(loop, page):
    lanes(loop, page)
    out = run(loop, "screenshot_burst", None, 3, 20, "lighten", track=True, color="#00ff00")
    assert "no object of #00ff00" in out, out


def test_max_dimension_caps_the_frames_and_the_scale_is_reported_for_them(loop, page, shots):
    import cv2
    lanes(loop, page)
    inner = float(js(loop, "innerWidth"))
    out = run(loop, "screenshot_burst", None, 3, 20, "lighten", max_dimension=200)
    assert not out.startswith("Error"), out
    img = cv2.imread(out.splitlines()[0])
    assert max(img.shape[:2]) == 200, img.shape
    import re
    ppc = float(re.search(r"px_per_css=([0-9.]+)", out.splitlines()[2]).group(1))
    assert abs(ppc - 200 / max(inner, float(js(loop, "innerHeight")))) < 0.002, (ppc, out)
    assert "viewport coordinates, origin at the viewport's top left" in out, out
    full = run(loop, "screenshot_burst", None, 2, 20, "lighten")
    assert max(cv2.imread(full.splitlines()[0]).shape[:2]) > 400, "the default keeps the region's own size"
