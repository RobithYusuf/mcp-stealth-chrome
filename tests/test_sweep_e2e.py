"""screenshot_burst(drag=) and track passes on real Chrome: a canvas panorama of known width turned by the mouse,
with glide, and cars that go by at known periods. The page records what it did and the assertions compare with that.
Local pages, a throwaway profile, headless. Needs MCP_E2E=1."""
import asyncio
import json
import os
import threading
import time

import pytest

from test_wait_pixel_fixes_e2e import (  # noqa: F401  (fixtures)
    _Handler, browser, js, jsonout, loop, page, run, shots)

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

W = 2400        # px of one full turn of the panorama

# A 900x500 window on a 2400 px wide world of random shapes. A left drag turns it; after the release it glides on.
PANO = """<!doctype html><body style="margin:0;background:#000"><canvas id=c width=900 height=500></canvas><script>
const W = %d, c = document.getElementById('c').getContext('2d');
const q = new URLSearchParams(location.search), decay = +(q.get('decay') || 0.8);
let seed = 7; const rnd = n => (seed = (seed * 16807) %% 2147483647) %% n;
const world = document.createElement('canvas'); world.width = W; world.height = 500;
const w = world.getContext('2d'); w.fillStyle = '#456'; w.fillRect(0, 0, W, 500);
for (let i = 0; i < 700; i++) { w.fillStyle = `rgb(${rnd(256)},${rnd(256)},${rnd(256)})`;
  w.fillRect(rnd(W - 80), rnd(470), 12 + rnd(70), 10 + rnd(60)); }
window.offset = 0; window.ups = 0; window.downs = 0; window.after = [];
let down = null, v = 0, gliding = false;
function paint() { const o = ((offset %% W) + W) %% W; c.drawImage(world, -o, 0); c.drawImage(world, W - o, 0); }
function glide() { if (Math.abs(v) < 0.3) { gliding = false; window.after.push(offset); return; }
  offset += v; v *= decay; paint(); requestAnimationFrame(glide); }
addEventListener('mousedown', e => { downs++; down = e.clientX; v = 0; gliding = false; });
addEventListener('mousemove', e => { if (down === null) return; v = down - e.clientX; offset += v; down = e.clientX; paint(); });
addEventListener('mouseup', () => { ups++; down = null; gliding = true; requestAnimationFrame(glide); });
paint();
</script></body>""" % W

# the same window with nothing in it but one flat colour, and a window that ignores the mouse
FLAT = """<!doctype html><body style="margin:0;background:#357"><div style="width:900px;height:500px"></div></body>"""

# Cars in two lanes: every 2000 ms to the right at y=100, every 1500 ms to the left at y=300, 300 px/s, on 800 px.
CARS = """<!doctype html><body style="margin:0;background:#222"><canvas id=c width=800 height=400></canvas><script>
const x = c.getContext('2d'), t0 = performance.now(); window.crossed = {right: [], left: []};
const lanes = [{dir: 'right', y: 100, every: 2000, first: 0}, {dir: 'left', y: 300, every: 1500, first: 400}];
const seen = new Set();
function f(t) { x.fillStyle = '#222'; x.fillRect(0, 0, 800, 400); x.fillStyle = '#ff0000';
  for (const l of lanes) for (let k = -2; k < 20; k++) { const s = t0 + l.first + k * l.every, age = (t - s) / 1000;
    const cx = l.dir === 'right' ? -40 + 300 * age : 840 - 300 * age;
    if (age < 0 || cx < -40 || cx > 840) continue; x.fillRect(cx - 20, l.y - 12, 40, 24);
    const key = l.dir + k; if (!seen.has(key) && (l.dir === 'right' ? cx >= 400 : cx <= 400)) {
      seen.add(key); window.crossed[l.dir].push(s + 1000 * (l.dir === 'right' ? 440 : 440) / 300); } }
  requestAnimationFrame(f); }
requestAnimationFrame(f);</script></body>"""

DRAG = {"from": [700, 250], "to": [300, 250]}


@pytest.fixture(scope="module")
def server():
    import http.server
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.pages = {"/pano": PANO, "/flat": FLAT, "/cars": CARS}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def burst(loop, **kw):
    kw.setdefault("region", {"x": 0, "y": 0, "width": 900, "height": 500})
    kw.setdefault("combine", "none")
    return jsonout(run(loop, "screenshot_burst", **kw))


def buttons(loop):
    return json.loads(js(loop, "JSON.stringify([window.downs, window.ups])"))


@pytest.mark.parametrize("source", ["screencast", "capture"])
def test_the_turn_is_found_where_the_page_says_it_completed(loop, page, source):
    page("/pano")
    time.sleep(0.3)
    r = burst(loop, drag={**DRAG, "settle_ms": 1500}, count=12, source=source)   # still ends the wait; 1500 is for a loaded machine
    sweep, turn = r["sweep"], r["sweep"]["turn"]
    offsets = json.loads(js(loop, "JSON.stringify(window.after)"))
    per_drag = offsets[0]                               # 400 px of drag and the glide, in world px
    assert per_drag > 430, offsets                      # it did glide
    frame = round(W / per_drag)
    assert turn["found"] and turn["frame"] == frame, (turn, offsets)
    assert abs(turn["degrees_per_frame"] - 360 * per_drag / W) < 0.6, (turn, per_drag)
    assert abs(turn["px_per_turn"] - 400 * W / per_drag) < 10, (turn, per_drag)
    assert r["frames"] == frame + 1 and sweep["drags"] == frame and len(offsets) == frame, r
    assert sweep["drag_px"] == 400.0 and [f["turned_px"] for f in sweep["frames"]] == [-400.0 * i for i in range(frame + 1)]
    assert sweep["frames"][1]["degrees"] == -round(turn["degrees_per_frame"], 1), sweep
    assert any("stopped after" in n and "back at frame 0" in n for n in r["notes"]), r["notes"]
    assert not any("still moving" in n for n in r["notes"]), r["notes"]
    assert "interval_mean_ms" not in r and len(r["files"]) == frame + 1, r
    assert buttons(loop) == [frame, frame], buttons(loop)


def test_the_default_is_a_numbered_sheet_with_the_sweep_in_the_reply(loop, page):
    import cv2
    page("/pano")
    time.sleep(0.3)
    out = run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 900, "height": 500}, 3, drag=DRAG)
    assert not out.startswith("Error"), out
    path = out.splitlines()[0]
    sweep = json.loads(out.split("sweep=", 1)[1].splitlines()[0])
    assert "combine=sheet" in out and sweep["drags"] == 2 and sweep["turn"]["found"] is False, out
    assert "degrees" not in sweep["frames"][1], sweep
    assert "not back" in sweep["turn"]["reason"] or "never left" in sweep["turn"]["reason"], sweep
    img = cv2.imread(path)
    assert img.shape[:2] == (1000, 1800), img.shape   # two cells a row, at the frames' own size


def test_a_flat_view_claims_no_turn_and_says_why(loop, page):
    page("/flat")
    r = burst(loop, drag=DRAG, count=4)
    turn = r["sweep"]["turn"]
    assert turn["found"] is False and "flat" in turn["reason"], turn
    assert "degrees" not in r["sweep"]["frames"][1], r
    assert r["frames"] == 4 and any("3 of 3 drags did not change" in n for n in r["notes"]), r


def test_a_view_that_glides_past_settle_ms_is_said_to_be_moving(loop, page):
    page("/pano?decay=0.985")
    time.sleep(0.3)
    r = burst(loop, drag={**DRAG, "settle_ms": 200}, count=3)
    assert any("2 of 3 frames were still moving" in n for n in r["notes"]), r["notes"]


def test_drag_refusals_move_nothing(loop, page):
    page("/pano")
    base = {"region": None, "count": 3}
    for kw, words in (
            ({"drag": DRAG, "points": [[1, 1]]}, "points or track"),
            ({"drag": DRAG, "track": True, "color": "#f00"}, "points or track"),
            ({"drag": DRAG, "combine": "lighten"}, "blend"),
            ({"drag": {"from": [700, 250], "to": [99999, 250]}}, "outside"),
            ({"drag": {"from": [700, 250], "to": [700, 250]}}, "same point"),
            ({"drag": {"from": [700, 250], "to": [300, 250], "steps": 3}}, "no key"),
            ({"drag": {"from": [700, 250]}}, "drag.to")):
        out = run(loop, "screenshot_burst", **{**base, **kw})
        assert out.startswith("Error:") and words in out, (kw, out)
    assert buttons(loop) == [0, 0]


def test_a_cancelled_sweep_lets_go_of_the_button(loop, page):
    from mcp_stealth_chrome.server import mcp
    page("/pano")
    fn = mcp._tool_manager._tools["screenshot_burst"].fn

    async def cancel_mid_drag():
        task = asyncio.ensure_future(fn(drag={"from": [890, 250], "to": [10, 250]}, count=20, combine="none"))
        for _ in range(200):
            await asyncio.sleep(0.02)
            if await state() == [1, 0]:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.8)
        return await state()

    async def state():
        return json.loads(await mcp._tool_manager._tools["evaluate"].fn("JSON.stringify([window.downs, window.ups])"))

    assert loop.run_until_complete(cancel_mid_drag()) == [1, 1]


def test_the_time_limit_stops_the_sweep_and_says_so(loop, page, monkeypatch):
    from mcp_stealth_chrome.tools import visual as tools_visual
    page("/pano")
    time.sleep(0.3)
    monkeypatch.setattr(tools_visual, "MAX_BURST_SECONDS", 2.0)
    r = burst(loop, drag=DRAG, count=50)
    assert r["frames"] < 10 and any("limit of a burst" in n for n in r["notes"]), r
    assert buttons(loop) == [r["frames"] - 1] * 2


def test_passes_give_the_period_of_each_lane(loop, page):
    page("/cars")
    time.sleep(2.0)
    out = run(loop, "screenshot_burst", {"x": 0, "y": 0, "width": 800, "height": 400}, 140, 60, "lighten",
              track=True, color="#ff0000", min_area=300)
    assert not out.startswith("Error"), out
    passes = json.loads(out.split("track=", 1)[1].splitlines()[0])["passes"]
    truth = json.loads(js(loop, "JSON.stringify(window.crossed)"))
    gaps = {d: [b - a for a, b in zip(v, v[1:])] for d, v in truth.items()}
    assert max(abs(g - 2000) for g in gaps["right"]) < 1 and max(abs(g - 1500) for g in gaps["left"]) < 1, gaps
    by = {p["direction"]: p for p in passes}
    assert sorted(by) == ["left", "right"] and len(passes) == 2, passes
    assert abs(by["right"]["lane"] - 100) <= 3 and abs(by["left"]["lane"] - 300) <= 3, passes
    for direction, every in (("right", 2000), ("left", 1500)):
        row = by[direction]
        assert row["count"] == len(row["at_ms"]) >= 3 and abs(row["every_ms"] - every) <= 120, row
        # times are when frames arrived: tens of ms of jitter, hundreds on a loaded machine; a lost pass is 1500
        assert row["spread_ms"] <= 500 and "ids_may_be_swapped" not in row, row


def test_a_held_button_refuses_the_sweep(loop, page):
    page("/pano")
    assert not run(loop, "mouse_down", 100, 100).startswith("Error")
    out = run(loop, "screenshot_burst", drag=DRAG, count=3)
    assert out.startswith("Error:") and "already held" in out, out
    run(loop, "mouse_up")


def test_a_dialog_opened_by_a_drag_stops_the_sweep_and_says_so(loop, page):
    page("/pano")
    js(loop, "addEventListener('mouseup', () => { if (ups === 2) setTimeout(() => alert('halt'), 0); })")
    r = burst(loop, drag=DRAG, count=6)
    assert r["frames"] < 6 and any("a dialog opened during drag" in n or "dialog" in n for n in r["notes"]), r
    run(loop, "dialog_handle", True)
