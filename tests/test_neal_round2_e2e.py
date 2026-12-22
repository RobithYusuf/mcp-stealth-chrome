"""Findings from a run through neal.fun's "I'm Not a Robot" on 0.44.3, on real Chrome: a colour that goes away,
a click a page answers only by shaking the button. Local pages, throwaway profile, headless. Needs MCP_E2E=1."""
import json
import os
import time

import pytest

from test_wait_pixel_fixes_e2e import (  # noqa: F401  (fixtures)
    _Handler, browser, js, jsonout, loop, page, run, shots)

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# red at first; away for 150 ms (a gap too short to use), back, then away for good. The page notes when.
ROAD = """<!doctype html><body style="margin:0;background:#222"><div id=d style="position:absolute;left:100px;top:100px;
width:60px;height:60px;background:#ff0000"></div><script>
window.keys = []; addEventListener('keydown', e => keys.push([e.key, performance.now()]));
const show = on => { d.style.visibility = on ? 'visible' : 'hidden'; };
setTimeout(() => show(false), 500); setTimeout(() => show(true), 650);
setTimeout(() => { show(false); window.leftAt = performance.now(); }, 1100);</script></body>"""
RED = """<!doctype html><body style="margin:0;background:#222"><div style="position:absolute;left:100px;top:100px;
width:60px;height:60px;background:#ff0000"></div></body>"""

SHAKE = """<!doctype html><style>@keyframes shake { 25% { transform: translateX(-6px) } 75% { transform: translateX(6px) } }
@keyframes pulse { 50% { opacity: .6 } } .shake { animation: shake .3s } #busy { animation: pulse 1s infinite }
button { transition: background .2s; margin: 20px } button:active { background: #ccc }</style>
<button id=attr onclick="this.classList.remove('shake'); void this.offsetWidth; this.classList.add('shake')">Class</button>
<button id=api onclick="this.animate([{transform:'translateX(-5px)'},{transform:'translateX(5px)'}], {duration: 250, id: 'nope'})">Script</button>
<div id=box><button id=inner onclick="box.animate([{marginLeft:'0px'},{marginLeft:'9px'},{marginLeft:'0px'}], 200)">Inside</button></div>
<button id=late onclick="setTimeout(() => { this.classList.add('shake'); setTimeout(() => this.classList.remove('shake'), 400) }, 40)">Later</button>
<button id=busy>Always moving</button><button id=dead>Dead</button>"""
# While it shakes the button takes no pointer, so the point belongs to its parent.
REFUSED = """<!doctype html><style>@keyframes no { 25% { transform: translateX(-6px) } 75% { transform: translateX(6px) } }
.wrong { animation: no .7s; pointer-events: none }</style><p>Verify that you are a person</p>
<div id=controls style="width:300px"><button id=verify onclick="setTimeout(() => { this.classList.add('wrong');
setTimeout(() => this.classList.remove('wrong'), 750) }, 8)">Verify</button></div>"""


@pytest.fixture(scope="module")
def server():
    import http.server
    import threading
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.pages = {"/road": ROAD, "/red": RED, "/shake": SHAKE, "/refused": REFUSED}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()


@pytest.mark.parametrize("source", ["screencast", "capture"])
def test_gone_waits_until_the_colour_stayed_away_and_then_presses(loop, page, source):
    page("/road")
    r = jsonout(run(loop, "wait_for_pixel", {"x": 80, "y": 80, "width": 100, "height": 100}, "gone", "#ff0000",
                    60, stable_ms=300, timeout_ms=6000, then_key="z", source=source))
    assert r["met"] and r["was_seen"] and r["gone_for_ms"] >= 300 and r["pressed"]["sent"], r
    assert "x" not in r and "notes" not in r, r
    time.sleep(0.2)
    keys, left = json.loads(js(loop, "JSON.stringify([window.keys, window.leftAt])"))
    assert len(keys) == 1 and 280 <= keys[0][1] - left < 900, (keys, left)   # not in the 150 ms gap


def test_gone_at_once_takes_the_first_frame_without_it(loop, page):
    page("/road")
    r = jsonout(run(loop, "wait_for_pixel", {"x": 80, "y": 80, "width": 100, "height": 100}, "gone", "#ff0000",
                    60, stable_ms=0, timeout_ms=6000))
    assert r["met"] and r["was_seen"] and r["gone_for_ms"] < 100, r


def test_gone_for_a_colour_that_was_never_there_says_so(loop, page):
    page("/red")
    r = jsonout(run(loop, "wait_for_pixel", None, "gone", "#00ff00", 40, stable_ms=100, timeout_ms=3000))
    assert r["met"] and r["was_seen"] is False and "nothing was seen to go away" in r["notes"][0], r


def test_gone_on_boxes_and_a_miss(loop, page):
    page("/red")
    boxes = [{"x": 90, "y": 90, "width": 80, "height": 80, "then_key": "a"},
             {"x": 300, "y": 90, "width": 80, "height": 80, "then_key": "b"}]
    r = jsonout(run(loop, "wait_for_pixel", None, "gone", "#ff0000", 60, stable_ms=100, timeout_ms=3000, regions=boxes))
    assert [g["met"] for g in r["regions"]] == [False, True] and [p["index"] for p in r["pressed_regions"]] == [1], r
    miss = jsonout(run(loop, "wait_for_pixel", None, "gone", "#ff0000", 60, stable_ms=100, timeout_ms=500,
                       regions=[{k: v for k, v in b.items() if k != "then_key"} for b in boxes], require="all",
                       on_timeout="result"))
    assert miss["met"] is False and [g["met"] for g in miss["regions"]] == [False, True], miss
    assert "never stayed under" in miss["reason"], miss


def _press(loop, target, raw):
    if not raw:
        return run(loop, "click", selector=f"#{target}")
    x, y = json.loads(js(loop, f"(() => {{ const r = document.querySelector('#{target}').getBoundingClientRect(); "
                               f"return JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]) }})()"))
    return run(loop, "mouse_click_xy", round(x), round(y))


@pytest.mark.parametrize("raw", [False, True], ids=["ref", "point"])
@pytest.mark.parametrize("target,words", [
    ("attr", "<button#attr> ('shake', 300 ms)"), ("api", "<button#api> ('nope', 250 ms)"),
    ("late", "<button#late> ('shake', 300 ms), which got class 'shake',"), ("inner", "<div#box> (no name, 200 ms)")])
def test_a_click_answered_only_by_an_animation_names_it(loop, page, target, words, raw):
    page("/shake")
    for turn in range(2):      # the second time the class is taken off and put back
        out = _press(loop, target, raw)
        assert "an animation started on" in out and words in out, out
        assert ("got class 'shake'" in out) is (target == "late" or (target == "attr" and turn == 0)), out
        time.sleep(0.6)


@pytest.mark.parametrize("how", ["point", "exact text", "ref"])
def test_a_button_that_takes_no_pointer_while_it_shakes_is_still_the_one_read(loop, page, how):
    page("/refused")
    for _ in range(2):
        out = run(loop, "click_text", "Verify", exact=True) if how == "exact text" else _press(loop, "verify", how == "point")
        assert "an animation started on <button#verify> ('no', 700 ms), which got class 'wrong'" in out, out
        time.sleep(1.0)


def test_a_raw_click_in_a_workflow_is_read_once_and_does_not_wait(loop, page):
    page("/shake")
    spots = json.loads(js(loop, "JSON.stringify(['attr', 'late'].map(i => { const r = document.getElementById(i)"
                                ".getBoundingClientRect(); return [Math.round(r.x + 20), Math.round(r.y + 8)] }))"))
    steps = [{"tool": "mouse_click_xy", "args": {"x": x, "y": y}} for x, y in spots]
    done = json.loads(run(loop, "workflow_run", steps, output="full"))["completed"]
    assert "('shake', 300 ms)" in done[0]["result"] and "animation" not in done[1]["result"], done


@pytest.mark.parametrize("raw", [False, True], ids=["ref", "point"])
@pytest.mark.parametrize("target", ["busy", "dead"])
def test_no_animation_is_named_when_none_started(loop, page, target, raw):
    page("/shake")
    out = _press(loop, target, raw)
    assert "clicked" in out and (raw or "NO page change" in out), out
    assert "animation started" not in out, out
