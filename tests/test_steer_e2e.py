"""steer on real Chrome: a car on a canvas that gains speed, glides on after the release and turns only while it
moves, among white lines of its own colour. The page keeps the true pose. Headless. Needs MCP_E2E=1."""
import json
import math
import os
import time

import pytest

from test_wait_pixel_fixes_e2e import _Handler, browser, js, loop, page, run, shots  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# 452x452 at (100, 50); top speed 150 px/s, 500 px/s2 of gain, a glide that dies off, a turning radius of 58 px.
LOT = """<!doctype html><body style="margin:0;background:#888"><canvas id=c width=452 height=452
style="position:absolute;left:100px;top:50px"></canvas><script>
const q = new URLSearchParams(location.search), g = c.getContext('2d'), keys = {};
const LATE = +(q.get('late') || 0), born = performance.now(); const START = {x: +(q.get('x') || 226), y: +(q.get('y') || 380), a: +(q.get('a') || 270) * Math.PI / 180, v: 0};
let car = {...START}, last = performance.now(); window.log = [];
addEventListener('keydown', e => { if (!e.repeat) log.push([e.key, 'down']); keys[e.key] = true; });
addEventListener('keyup', e => { log.push([e.key, 'up']); keys[e.key] = false; });
window.pose = () => JSON.stringify({x: car.x + 100, y: car.y + 50, a: ((car.a * 180 / Math.PI) %% 360 + 360) %% 360, v: car.v});
const box = (x, y, w, h, col) => { g.fillStyle = col; g.fillRect(x, y, w, h); };
function draw() {
  box(0, 0, 452, 452, '#5a5c60'); for (let x = 60; x < 452; x += 75) box(x, 0, 3, 120, '#fcfcfc');
  box(300, 250, 45, 90, '#fa8c3c'); box(330, 20, 44, 90, '#fcfcfc');
  if (q.get('hide') && car.x < 0) return; if (performance.now() - born < LATE) return;
  g.save(); g.translate(car.x, car.y); g.rotate(car.a);
  box(-45, -22, 90, 44, '#fcfcfc'); box(-40, -18, 80, 36, '#e4e4e4'); box(14, -17, 14, 34, '#53576f'); box(-34, -14, 6, 28, '#53576f');
  g.fillStyle = '#000'; g.beginPath(); g.arc(0, 0, 9, 0, 7); g.fill(); g.restore();
}
function tick(now) {
  const dt = Math.min(.05, (now - last) / 1000); last = now;
  const gas = (keys.ArrowUp ? 1 : 0) - (keys.ArrowDown ? 1 : 0), st = (keys.ArrowRight ? 1 : 0) - (keys.ArrowLeft ? 1 : 0);
  if (gas) car.v = Math.max(-150, Math.min(150, car.v + gas * 500 * dt)); else { car.v *= Math.exp(-6 * dt); if (Math.abs(car.v) < 2) car.v = 0; }
  car.w = q.get('ease') ? (car.w || 0) + (st * car.v / 58 - (car.w || 0)) * Math.min(1, dt * 6) : st * car.v / 58;
  car.a += car.w * dt; car.x += Math.cos(car.a) * car.v * dt; car.y += Math.sin(car.a) * car.v * dt;
  if (q.get('rail') && car.x < -5) { car.x = -5; car.a = 240 * Math.PI / 180; }
  if (q.get('wall') && car.y < +q.get('wall')) car = {...START};
  draw(); window.ticks = (window.ticks || 0) + 1; requestAnimationFrame(tick);
}
requestAnimationFrame(tick);</script></body>""".replace("%%", "%")
BOX = {"x": 100, "y": 50, "width": 452, "height": 452}
CAR = {"x": 326, "y": 430, "length": 90, "width": 44, "angle": 270}


@pytest.fixture(scope="module")
def server():
    import http.server
    import threading

    class H(_Handler):
        def do_GET(self):
            self.path = self.path.split("?")[0]
            super().do_GET()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.pages = {"/lot": LOT}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


def drive(loop, *segments, **kw):
    out = run(loop, "steer", [{"keys": k, "until": u} for k, u in segments] or None, region=BOX, **kw)
    assert '{"status"' in out, out
    body = json.loads(out[out.index('{"status"'):])
    assert out.startswith("Error") == (body["status"] not in ("done", "seen")), out
    return body


def lot(loop, page, query=""):
    """Open the lot and wait until it has drawn itself twice."""
    page("/lot" + query)
    for _ in range(100):
        if js(loop, "String(window.ticks > 2)") == "true":
            return
        time.sleep(0.05)
    raise AssertionError("the lot never drew itself")


def true_pose(loop):
    return json.loads(js(loop, "window.pose()"))


def off(got, want):
    turn = abs((got["angle"] - want["a"] + 180) % 360 - 180) if "angle" in got else 0.0
    return math.hypot(got["x"] - want["x"], got["y"] - want["y"]), turn


def keys_up(loop):
    down = set()
    for key, what in json.loads(js(loop, "JSON.stringify(log)")):
        (down.add if what == "down" else down.discard)(key)
    return not down


def test_the_pose_alone_presses_nothing(loop, page):
    lot(loop, page, "?x=150&y=300&a=30")
    r = drive(loop, object={"x": 250, "y": 350, "length": 90, "width": 44, "angle": 30})
    px, deg = off(r["pose"], true_pose(loop))
    assert r["status"] == "seen" and px < 1.5 and deg < 1.5 and keys_up(loop) and js(loop, "log.length") == "0", r


@pytest.mark.parametrize("source", ["screencast", "capture"])
def test_segments_end_where_they_were_asked_to(loop, page, source):
    lot(loop, page)
    first = True
    for keys, until in [(["ArrowUp"], {"moved": 60}), (["ArrowUp", "ArrowRight"], {"angle": 330}),
                        (["ArrowDown", "ArrowRight"], {"turned": 40}), (["ArrowUp"], {"moved": 40}),
                        (["ArrowUp", "ArrowLeft"], {"angle": 200}), (["ArrowDown"], {"moved": 50}),
                        (["ArrowUp", "ArrowRight"], {"angle": 270}), (["ArrowUp"], {"moved": 45})]:
        r = drive(loop, (keys, until), source=source, **({"object": CAR} if first else {}))
        first = False
        assert r["status"] == "done", r
        row, truth = r["segments"][0], true_pose(loop)
        px, deg = off(r["pose"], truth)
        assert px < 2.5 and deg < 2.5 and abs(truth["v"]) < 3 and row["rested"], (r, truth)
        goal, want = next(iter(until.items()))
        miss = {"moved": abs(row["moved"]) - want, "turned": abs(row["turned"]) - want,
                "angle": (truth["a"] - want + 180) % 360 - 180, "y_lte": truth["y"] - want}[goal]
        # A frame of the game is 2.5 px and 2.5 degrees; a stall of the computer or slow captures are named.
        assert abs(miss) <= 10 + 0.2 * row.get("longest_gap_ms", 0), (goal, want, miss, row)
        print(goal, want, "miss", round(miss, 1), "coast", row["coast_px"], row["coast_deg"], "held", row["held_ms"], "gap", row.get("longest_gap_ms"))
    assert ("notes" in r) is (source == "capture"), r
    assert keys_up(loop)


def test_a_goal_already_met_presses_nothing(loop, page):
    lot(loop, page)
    r = drive(loop, (["ArrowUp"], {"y_lte": 500}), object=CAR)
    assert r["status"] == "done" and r["segments"][0]["already"] and js(loop, "log.length") == "0", r


def test_a_key_shared_with_the_next_segment_stays_down(loop, page):
    lot(loop, page)
    r = drive(loop, (["ArrowUp"], {"moved": 60}), (["ArrowUp", "ArrowRight"], {"angle": 330}),
              (["ArrowUp"], {"x_gte": 440}), object=CAR)
    assert r["status"] == "done" and len(r["segments"]) == 3, r
    log = json.loads(js(loop, "JSON.stringify(log)"))
    assert [e for e in log if e[0] == "ArrowUp"] == [["ArrowUp", "down"], ["ArrowUp", "up"]] and keys_up(loop), log
    px, deg = off(r["pose"], true_pose(loop))
    assert px < 2.5 and deg < 2.5 and "coast_px" not in r["segments"][0], r


def test_a_turn_that_dies_out_after_its_key_went_up_is_counted(loop, page):
    """A car that goes on turning a little while the gas stays down: a real one turned 25 to 46 degrees too far."""
    lot(loop, page, "?ease=1&x=100")
    car = {**CAR, "x": 200}
    drive(loop, (["ArrowUp"], {"moved": 40}), (["ArrowUp", "ArrowRight"], {"angle": 320}), (["ArrowUp"], {"moved": 90}),
          (["ArrowDown"], {"moved": 90}), (["ArrowDown", "ArrowRight"], {"angle": 280}), (["ArrowDown"], {"moved": 60}),
          object=car)
    over = []
    for _ in range(3):      # the best of three: a stall of the computer adds to one, without the lead all were 21 over
        lot(loop, page, "?ease=1&x=100")
        r = drive(loop, (["ArrowUp"], {"moved": 40}), (["ArrowUp", "ArrowRight"], {"angle": 350}), (["ArrowUp"], {"moved": 80}),
                  object=car)
        px, deg = off(r["pose"], true_pose(loop))
        assert r["status"] == "done" and px < 2.5 and deg < 2.5, r
        over.append(abs((r["pose"]["angle"] - 350 + 180) % 360 - 180))
        if over[-1] < 9:
            return
    raise AssertionError((over, r))


def test_a_turn_out_of_sight_at_speed_is_reckoned_from_that_speed(loop, page):
    """The keys were measured from rest. Out of sight at full speed they were reckoned as a new start: 230 px off."""
    lot(loop, page, "?x=330&y=130&a=180&hide=1")
    car = {**CAR, "x": 430, "y": 180, "angle": 180}
    r = drive(loop, (["ArrowUp", "ArrowLeft"], {"turned": 50}), (["ArrowDown", "ArrowLeft"], {"turned": 50}),
              (["ArrowUp"], {"moved": 60}), (["ArrowDown"], {"moved": 60}),
              (["ArrowUp"], {"x_lte": 60}), (["ArrowUp", "ArrowLeft"], {"turned": 90}), (["ArrowUp"], {"moved": 60}),
              object=car, unseen="continue")
    time.sleep(0.4)
    print("unseen turn", r["pose"], true_pose(loop))
    px, deg = off(r["pose"], true_pose(loop))
    assert r["status"] == "done" and r["pose"]["estimated"] and px < 50 and deg < 25, (r, true_pose(loop))


def test_put_back_at_the_start_is_jumped_and_lets_go(loop, page):
    lot(loop, page, "?wall=250")
    r = drive(loop, (["ArrowUp"], {"moved": 300}), (["ArrowUp"], {"moved": 10}), object=CAR)
    assert r["status"] == "jumped" and r["segments_not_run"] == 1 and keys_up(loop), r
    assert abs(r["pose"]["y"] - 430) < 15, r
    time.sleep(0.5)
    assert drive(loop)["status"] == "seen"          # known still, found again


def test_keys_that_move_nothing_say_so(loop, page):
    lot(loop, page)
    r = drive(loop, (["w"], {"moved": 30}), object=CAR)
    assert r["status"] == "not_moving" and keys_up(loop) and r["segments"][0]["moved"] == 0, r


def test_time_runs_out_with_the_keys_up(loop, page):
    lot(loop, page)
    r = drive(loop, (["ArrowUp"], {"angle": 90, "ms": 9000}), object=CAR, timeout_ms=600)
    assert r["status"] == "timeout" and keys_up(loop), r


def test_past_the_edge_it_stops_or_goes_on_by_what_it_measured(loop, page):
    lot(loop, page, "?x=300&y=200&a=180&hide=1")
    car = {**CAR, "x": 400, "y": 250, "angle": 180}
    r = drive(loop, (["ArrowUp"], {"moved": 420}), object=car)
    assert r["status"] == "out_of_view" and keys_up(loop), r
    lot(loop, page, "?x=300&y=200&a=180&hide=1")
    back = (["ArrowDown"], {"moved": 60})
    r = drive(loop, (["ArrowUp"], {"moved": 60}), back, (["ArrowUp"], {"moved": 360}), object=car, unseen="continue")
    time.sleep(0.4)     # let it come to rest, out of sight
    print("unseen", r["pose"], true_pose(loop))
    assert r["status"] == "done" and r["pose"]["estimated"] and off(r["pose"], true_pose(loop))[0] < 45, r      # a stall while it is out of sight cannot be seen
    before = js(loop, "log.length")
    r = drive(loop, (["ArrowUp", "ArrowRight"], {"turned": 30}), unseen="continue")     # never measured: not pressed
    assert r["status"] == "out_of_view" and js(loop, "log.length") == before, r
    r = drive(loop, (["ArrowDown"], {"moved": 250}), unseen="continue")     # a later call goes on from there
    assert r["status"] == "done" and "estimated" not in r["pose"] and off(r["pose"], true_pose(loop))[0] < 2.5, r


def test_a_wall_out_of_view_that_turned_it_is_found_out_at_the_end(loop, page):
    """A wall out of view stopped the car and turned it by 60 degrees: the reply gave the reckoned place, 200 px off,
    while the car stood in plain sight."""
    lot(loop, page, "?x=300&y=100&a=180&hide=1&rail=1")
    at = {**CAR, "x": 400, "y": 150, "angle": 180}
    r = drive(loop, (["ArrowDown"], {"moved": 40}), (["ArrowUp"], {"x_lte": -60}), (["ArrowDown"], {"x_gte": 200}),
              object=at, unseen="continue")
    assert "estimated" not in r["pose"] and off(r["pose"], true_pose(loop))[0] < 15, (r, true_pose(loop))
    assert r["status"] in ("jumped", "done") and keys_up(loop), r


def test_pointing_at_it_again_keeps_what_was_measured_on_this_page_only(loop, page):
    from mcp_stealth_chrome import steer
    lot(loop, page)
    drive(loop, (["ArrowUp"], {"moved": 60}), object=CAR)
    at = drive(loop)["pose"]
    known = next(iter(steer._KNOWN.values()))
    assert known.traces and known.coasts["path"]
    again = {**CAR, **{k: at[k] for k in ("x", "y", "angle")}}
    drive(loop, object=again)
    fresh = next(iter(steer._KNOWN.values()))
    assert fresh is not known and fresh.traces == known.traces and fresh.coasts == known.coasts
    lot(loop, page, "?ease=1")          # the same picture, another page
    drive(loop, object=CAR)
    assert not next(iter(steer._KNOWN.values())).traces


def test_out_of_sight_and_back_is_one_drive(loop, page):
    lot(loop, page, "?x=300&y=200&a=180&hide=1")
    r = drive(loop, (["ArrowUp"], {"moved": 60}), (["ArrowDown"], {"moved": 60}), (["ArrowUp"], {"moved": 350}),
              (["ArrowDown"], {"moved": 200}), object={**CAR, "x": 400, "y": 250, "angle": 180}, unseen="continue")
    print("back", r["pose"], true_pose(loop))
    assert r["status"] == "done" and "estimated" not in r["pose"] and off(r["pose"], true_pose(loop))[0] < 2.5, r


@pytest.mark.parametrize("bad,words", [
    ({"segments": [{"keys": [], "until": {"ms": 5}}]}, "keys must be a list"),
    ({"segments": [{"keys": ["ArrowUp"], "until": {"far": 5}}]}, "until takes"),
    ({"object": {"x": 1, "y": 2}}, "missing: ['length', 'width']"),
    ({"object": {"x": 180, "y": 330, "length": 20, "width": 20}}, "one flat colour")])
def test_bad_arguments_press_nothing(loop, page, bad, words):
    lot(loop, page)
    out = run(loop, "steer", region=BOX, **{"object": CAR, **bad})
    assert out.startswith("Error") and words in out and js(loop, "log.length") == "0", out


def test_take_over_lets_go_and_says_so(loop, page, monkeypatch):
    from mcp_stealth_chrome import presence
    lot(loop, page)
    t0 = time.monotonic()
    monkeypatch.setattr(presence, "person_holds", lambda b: time.monotonic() - t0 > 0.8)
    r = drive(loop, (["ArrowUp", "ArrowRight"], {"ms": 5000}), object=CAR)
    assert r["status"] == "take_over" and keys_up(loop), r


def test_a_cancelled_call_leaves_no_key_down(loop, page):
    import asyncio
    from mcp_stealth_chrome.tools.steer import steer
    lot(loop, page)

    async def cut():
        task = asyncio.ensure_future(steer(
            segments=[{"keys": ["ArrowUp", "ArrowRight"], "until": {"ms": 5000}}], object=CAR, region=BOX))
        await asyncio.sleep(0.8)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    loop.run_until_complete(cut())
    assert js(loop, "log.length") != "0" and keys_up(loop), js(loop, "JSON.stringify(log)")


def test_a_picture_from_before_the_object_was_drawn_is_taken_again(loop, page):
    page("/lot?late=900")
    r = drive(loop, object=CAR)
    assert r["status"] == "seen" and r["match"] > 0.9 and off(r["pose"], true_pose(loop))[0] < 1.5, r
    time.sleep(1)
    assert drive(loop)["match"] > 0.9
