"""Real-time input on real Chrome: held keys, held buttons, a free path, and all of it as steps.

Every page logs what it received with isTrusted and a timestamp, so the tests assert what the page
saw, not what the tool said. Local pages only, a throwaway profile, headless. Needs MCP_E2E=1.
"""
import asyncio
import http.server
import json
import math
import os
import subprocess
import sys
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

LOG_PAGE = """<!doctype html><body style="margin:0">
<canvas id=c width=600 height=500 style="position:absolute;left:0;top:0;background:#eee"></canvas>
<script>
window.L = []; const t0 = performance.now();
const now = () => Math.round(performance.now() - t0);
for (const t of ['keydown', 'keyup'])
  addEventListener(t, e => L.push({t, key: e.key, repeat: e.repeat, trusted: e.isTrusted, at: now(),
                                    shift: e.shiftKey, ctrl: e.ctrlKey}));
for (const t of ['pointerdown', 'pointerup', 'pointermove', 'mousedown', 'mouseup', 'contextmenu'])
  addEventListener(t, e => L.push({t, button: e.button, buttons: e.buttons, trusted: e.isTrusted,
                                    at: now(), x: e.clientX, y: e.clientY, shift: e.shiftKey}));
</script></body>"""

# A box that moves right at 6 px a frame while ArrowRight is down. The loop of a real-time game.
GAME_PAGE = """<!doctype html><body style="margin:0">
<div id=box style="position:absolute;left:0;top:50px;width:20px;height:20px;background:#c00"></div>
<script>
let x = 0, down = false; window.keyups = 0;
addEventListener('keydown', e => { if (e.key === 'ArrowRight') down = true; });
addEventListener('keyup', e => { if (e.key === 'ArrowRight') { down = false; window.keyups++; } });
function tick() { if (down) x += 6; box.style.left = x + 'px'; window.boxX = x; requestAnimationFrame(tick); }
tick();
</script></body>"""

# Tells the server what it saw, so a page that is closing can still be heard.
BEACON_PAGE = """<!doctype html><body>
<script>
for (const t of ['keydown', 'keyup', 'pointerdown', 'pointerup'])
  addEventListener(t, e => fetch('/seen?type=' + t + '&key=' + (e.key || e.button) + '&trusted=' + e.isTrusted,
                                 {keepalive: true}));
</script></body>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/seen":
            self.server.seen.append(query)
            self.send_response(204)
            self.end_headers()
            return
        body = {"/log": LOG_PAGE, "/game": GAME_PAGE, "/beacon": BEACON_PAGE}.get(path)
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
    srv.seen = []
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


def log(lp):
    return json.loads(js(lp, "JSON.stringify(window.L)"))


@pytest.fixture(scope="module")
def browser(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


@pytest.fixture()
def page(loop, browser, server):
    def open_(path):
        out = run(loop, "navigate", f"http://localhost:{server.server_port}{path}",
                  auto_verify=False, focus=False)
        assert out.startswith("Navigated"), out
    yield open_
    # Whatever a test left held must not reach the next one.
    from mcp_stealth_chrome import held_input
    for held in list(held_input._HELD.values()):
        loop.run_until_complete(held_input.release_all(held.tab, "test teardown"))


# (1) a free path, trusted ---------------------------------------------------------------------


def test_drag_path_draws_a_circle_the_page_sees_as_a_trusted_stroke(loop, page):
    page("/log")
    pts = [[300 + 100 * math.cos(2 * math.pi * i / 60), 250 + 100 * math.sin(2 * math.pi * i / 60)]
           for i in range(61)]
    out = run(loop, "mouse_drag_path", pts, "left")
    assert not out.startswith("Error") and "left released" in out, out
    events = log(loop)
    kinds = [e["t"] for e in events]
    down = [e for e in events if e["t"] == "pointerdown"]
    up = [e for e in events if e["t"] == "pointerup"]
    drawn = [e for e in events if e["t"] == "pointermove" and e["buttons"] == 1]
    assert len(down) == 1 and len(up) == 1, kinds
    assert down[0]["buttons"] == 1 and up[0]["buttons"] == 0
    assert len(drawn) >= 55, f"only {len(drawn)} drag moves reached the page"
    assert all(e["trusted"] for e in events)
    # The moves went round the circle, not along a line: the farthest point is one diameter away.
    spread = max(math.dist((a["x"], a["y"]), (b["x"], b["y"])) for a in drawn for b in drawn)
    assert 180 < spread < 205, spread
    # Pressed before the first drag move, released after the last.
    assert events.index(down[0]) < events.index(drawn[0]) and events.index(up[0]) > events.index(drawn[-1])


def test_drag_path_takes_objects_and_a_json_string_and_refuses_bad_points(loop, page):
    page("/log")
    out = run(loop, "mouse_drag_path", json.dumps([{"x": 20, "y": 20}, {"x": 80, "y": 60}]))
    assert not out.startswith("Error"), out
    assert run(loop, "mouse_drag_path", [[1, 2]]).startswith("Error")
    assert run(loop, "mouse_drag_path", [[1, 2], ["a", 3]]).startswith("Error")
    out = run(loop, "mouse_drag_path", [[10, 10], [99999, 10]])
    assert out.startswith("Error") and "outside" in out and "nothing was pressed" in out, out


def test_mouse_move_with_a_button_held_is_a_drag_move(loop, page):
    page("/log")
    assert "buttons=1" in run(loop, "mouse_down", 100, 100)
    out = run(loop, "mouse_move", 140, 120)
    assert "left held" in out and "still held: mouse left" in out, out
    run(loop, "mouse_up")
    moves = [e for e in log(loop) if e["t"] == "pointermove"]
    assert any(e["buttons"] == 1 and e["x"] == 140 for e in moves), moves
    run(loop, "mouse_move", 200, 200)
    assert [e for e in log(loop) if e["t"] == "pointermove"][-1]["buttons"] == 0


def test_replay_with_a_button_presses_and_releases_and_without_sends_moves_only(loop, page):
    page("/log")
    path = json.dumps([{"t": 0, "x": 50, "y": 50}, {"t": 20, "x": 90, "y": 70}, {"t": 40, "x": 130, "y": 90}])
    out = run(loop, "mouse_replay", path)
    assert "moves only, no button pressed" in out, out
    assert not [e for e in log(loop) if e["t"] in ("pointerdown", "pointerup")]
    out = run(loop, "mouse_replay", path, button="left")
    assert "pressed at the first point and released at the last" in out, out
    events = log(loop)
    assert [e["t"] for e in events if e["t"] in ("pointerdown", "pointerup")] == ["pointerdown", "pointerup"]
    assert any(e["t"] == "pointermove" and e["buttons"] == 1 and e["x"] == 130 for e in events)


# (2) a key held for a time --------------------------------------------------------------------


def test_hold_ms_gives_keydown_then_keyup_about_that_far_apart(loop, page):
    page("/log")
    out = run(loop, "press_key", "a", verify=False, hold_ms=400)
    assert not out.startswith("Error") and "held" in out, out
    keys = [e for e in log(loop) if e["t"] in ("keydown", "keyup")]
    assert [e["t"] for e in keys] == ["keydown", "keyup"], keys
    assert all(e["trusted"] for e in keys)
    gap = keys[1]["at"] - keys[0]["at"]
    # asyncio.sleep(0.4) plus two CDP round trips on a loaded machine: 400 ms, never early, and
    # within 100 ms late (headless Chrome here measured 401).
    assert 395 <= gap <= 500, gap


def test_a_held_key_repeats_like_a_keyboard_and_repeat_false_sends_one_keydown(loop, page):
    page("/log")
    run(loop, "key_down", "ArrowRight")
    loop.run_until_complete(asyncio.sleep(0.9))  # the loop must run: the repeater lives on it
    out = run(loop, "key_up", "ArrowRight")
    downs = [e for e in log(loop) if e["t"] == "keydown"]
    assert downs[0]["repeat"] is False and len(downs) > 3, downs
    assert all(e["repeat"] for e in downs[1:])
    assert downs[1]["at"] - downs[0]["at"] >= 480, "the first repeat must wait about 500 ms"
    assert "repeat keydowns" in out, out
    page("/log")
    run(loop, "key_down", "ArrowRight", repeat=False)
    loop.run_until_complete(asyncio.sleep(0.9))  # the loop must run: the repeater lives on it
    run(loop, "key_up", "ArrowRight")
    assert len([e for e in log(loop) if e["t"] == "keydown"]) == 1, "Chrome repeats nothing by itself"


def test_key_up_of_a_key_not_held_says_so_and_results_list_what_is_held(loop, page):
    page("/log")
    out = run(loop, "key_up", "ArrowUp")
    assert "was not held" in out and "nothing is held" in out, out
    out = run(loop, "key_down", "ArrowUp", repeat=False)
    assert "still held: ArrowUp" in out, out
    out = run(loop, "key_down", "Shift")
    assert "still held: ArrowUp, Shift" in out, out
    assert "already held" in run(loop, "key_down", "ArrowUp")
    out = run(loop, "key_up", "ArrowUp")
    assert "still held: Shift" in out, out
    assert "nothing is held" in run(loop, "key_up", "Shift")


def test_a_held_modifier_is_set_on_later_key_and_mouse_events(loop, page):
    page("/log")
    run(loop, "key_down", "Shift")
    out = run(loop, "press_key", "a", verify=False)
    assert "still held: Shift" in out, out
    run(loop, "mouse_down", 60, 60)
    run(loop, "mouse_up")
    run(loop, "key_up", "Shift")
    events = log(loop)
    a = [e for e in events if e["t"] == "keydown" and e["key"] in ("a", "A")]
    assert a and a[0]["shift"] is True and a[0]["key"] == "A", a
    assert [e["shift"] for e in events if e["t"] in ("pointerdown", "pointerup")] == [True, True]


# (3) the closed loop ---------------------------------------------------------------------------


def test_one_workflow_steers_a_box_with_a_held_key_and_stops_it_past_a_line(loop, page):
    page("/game")
    steps = [
        {"tool": "key_down", "args": {"key": "ArrowRight"}},
        {"tool": "wait_for_function",
         "args": {"expression": "window.boxX > 300", "poll_ms": 20, "timeout_ms": 10000}},
        {"tool": "key_up", "args": {"key": "ArrowRight"}},
    ]
    out = run(loop, "workflow_run", steps)
    result = json.loads(out)
    assert result.get("status", "completed") in ("completed", "ok") and not result.get("failed_at"), out
    time.sleep(0.3)
    x = float(js(loop, "window.boxX"))
    # 6 px a frame at 60 Hz is 360 px/s. The poll (20 ms), its round trip and the keyup stay well
    # under 150 ms: 54 px at this speed. Without the held key the box would never pass 300.
    assert 300 < x < 300 + 54, x
    assert js(loop, "window.keyups") == "1"
    time.sleep(0.3)
    assert float(js(loop, "window.boxX")) == x, "the box kept moving after the keyup"


# (4) the right button --------------------------------------------------------------------------


def test_right_button_down_and_up_give_pointer_events_with_buttons_2_then_0(loop, page):
    page("/log")
    assert "buttons=2" in run(loop, "mouse_down", 120, 120, "right")
    out = run(loop, "mouse_up", button="right")
    assert "buttons=0" in out, out
    events = [e for e in log(loop) if e["t"] in ("pointerdown", "pointerup", "mousedown", "mouseup")]
    assert [(e["t"], e["button"], e["buttons"], e["trusted"]) for e in events] == [
        ("pointerdown", 2, 2, True), ("mousedown", 2, 2, True),
        ("pointerup", 2, 0, True), ("mouseup", 2, 0, True)], events
    run(loop, "mouse_down", 120, 120, "middle")
    run(loop, "mouse_up", button="middle")
    mid = [e for e in log(loop) if e["t"] in ("pointerdown", "pointerup") and e["button"] == 1]
    assert [(e["t"], e["buttons"]) for e in mid] == [("pointerdown", 4), ("pointerup", 0)], mid


def test_mouse_up_of_a_button_not_held_says_so(loop, page):
    page("/log")
    out = run(loop, "mouse_up", button="left")
    assert "was not held" in out, out
    assert not [e for e in log(loop) if e["t"] in ("pointerup", "mouseup")]


# (5) as steps ---------------------------------------------------------------------------------


def test_drag_and_the_new_tools_run_inside_batch_actions_and_workflow_run(loop, page):
    page("/log")
    actions = [
        {"type": "drag_and_drop", "start_x": 40, "start_y": 40, "end_x": 140, "end_y": 90, "steps": 5},
        {"type": "mouse_down", "x": 200, "y": 200, "button": "right"},
        {"type": "mouse_up", "button": "right"},
        {"type": "mouse_drag_path", "points": [[300, 300], [320, 330], [360, 340]]},
        {"type": "key_down", "key": "ArrowLeft", "repeat": False},
        {"type": "key_up", "key": "ArrowLeft"},
        {"type": "mouse_move", "x": 10, "y": 10},
    ]
    out = run(loop, "batch_actions", actions)
    assert out.startswith("7 actions OK"), out
    names = [e["t"] for e in log(loop)]
    assert names.count("pointerdown") == 3 and names.count("pointerup") == 3, names
    page("/log")
    steps = [
        {"tool": "drag_and_drop", "args": {"start_x": 40, "start_y": 40, "end_x": 140, "end_y": 90,
                                           "steps": 4, "duration_ms": 200}},
        {"tool": "mouse_down", "args": {"x": 200, "y": 200}},
        {"tool": "mouse_up", "args": {"button": "left"}},
        {"tool": "mouse_drag_path", "args": {"points": [[300, 300], [320, 330]], "button": "middle"}},
        {"tool": "key_down", "args": {"key": "b", "repeat": False}},
        {"tool": "key_up", "args": {"key": "b"}},
        {"tool": "mouse_replay", "args": {"path_json": "[{\"t\":0,\"x\":5,\"y\":5},{\"t\":10,\"x\":9,\"y\":9}]",
                                          "button": "left"}},
    ]
    result = json.loads(run(loop, "workflow_run", steps))
    assert not result.get("failed_at"), result
    names = [e["t"] for e in log(loop)]
    assert names.count("pointerdown") == 4 and names.count("pointerup") == 4, names


def test_batch_actions_refuses_an_unknown_argument_of_a_new_step(loop, page):
    page("/log")
    out = run(loop, "batch_actions", [{"type": "key_down", "key": "a", "hold": 3}])
    assert "does not take" in out and "hold" in out, out


# drag_and_drop options (16) ---------------------------------------------------------------------


def test_drag_and_drop_steps_and_duration_and_the_final_pointer(loop, page):
    page("/log")
    t0 = time.monotonic()
    out = run(loop, "drag_and_drop", 50, 50, 250, 150, steps=10, duration_ms=500)
    took = time.monotonic() - t0
    assert "pointer now at (250,150)" in out and "10 moves" in out, out
    # The call is the 500 ms of moves plus the outcome check after it (the DOM settle window and the
    # canvas samples), measured 1.34 to 1.40 s on Chrome 159; the moves' own timing is the span below.
    assert 0.45 < took < 2.0, took
    moves = [e for e in log(loop) if e["t"] == "pointermove" and e["buttons"] == 1]
    assert len(moves) == 10, len(moves)
    span = moves[-1]["at"] - moves[0]["at"]
    assert 380 < span < 560, span  # 9 gaps of 50 ms
    assert run(loop, "drag_and_drop", 1, 1, 2, 2, steps=0).startswith("Error")
    assert run(loop, "drag_and_drop", 1, 1, 2, 2, duration_ms=10**6).startswith("Error")


# (6) letting go --------------------------------------------------------------------------------


def _wait_seen(server, needle, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if any(needle in line for line in server.seen):
            return True
        time.sleep(0.05)
    return False


def test_closing_the_tab_lets_go_of_a_held_key_and_says_so(loop, browser, server):
    run(loop, "tab_new", f"http://localhost:{server.server_port}/beacon")
    run(loop, "wait_for", selector="body")
    server.seen.clear()
    assert "still held" in run(loop, "key_down", "ArrowUp", repeat=False)
    out = run(loop, "tab_close")
    assert "held input: released ArrowUp: the tab was closed" in out, out
    assert _wait_seen(server, "type=keyup&key=ArrowUp&trusted=true"), server.seen


def test_taking_over_lets_go_of_a_held_key_and_a_button(loop, page, tmp_path):
    from mcp_stealth_chrome import presence
    from mcp_stealth_chrome.state import BrowserState
    page("/log")
    browser_obj = BrowserState.browser
    folder = tmp_path / "overlay"
    folder.mkdir()
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    overlay = presence.Overlay(browser_obj, 4242, folder, proc, False)
    setattr(browser_obj, presence.ATTR, overlay)
    try:
        run(loop, "key_down", "ArrowRight", repeat=False)
        run(loop, "mouse_down", 90, 90)
        control = overlay.control_file
        tmp = control.with_name(control.name + ".tmp")
        tmp.write_text(json.dumps({"holder": "person", "since": time.time()}))
        os.replace(tmp, control)
        loop.run_until_complete(asyncio.sleep(0.6))  # the watcher looks every 150 ms
        events = log(loop)
        assert [e["t"] for e in events if e["t"] in ("keyup", "pointerup")] == ["keyup", "pointerup"], events
        # The next result says what happened, and nothing is left held.
        from mcp_stealth_chrome import held_input
        text = held_input.result_notice(BrowserState.session_key(), "ok")
        assert "released ArrowRight, mouse left: the person took over" in text, text
        assert not held_input._HELD
        # Input stays refused, as it was before this change, until the person resumes.
        with pytest.raises(presence.PersonHasBrowser):
            loop.run_until_complete(presence.before_input(BrowserState.active_tab()))
    finally:
        delattr(browser_obj, presence.ATTR)
        proc.kill()
        proc.wait()


def test_closing_the_browser_lets_go_of_a_held_key_and_names_it_in_the_result(loop, server):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    out = run(loop, "navigate", f"http://localhost:{server.server_port}/beacon", auto_verify=False,
              focus=False)
    assert out.startswith("Navigated"), out
    server.seen.clear()
    run(loop, "key_down", "ArrowDown", repeat=False)
    run(loop, "mouse_down", 40, 40, "right")
    out = run(loop, "browser_close")
    assert "held input: released" in out and "ArrowDown" in out and "mouse right" in out, out
    assert "the browser was closed" in out, out
    assert _wait_seen(server, "type=keyup&key=ArrowDown&trusted=true"), server.seen
    assert _wait_seen(server, "type=pointerup&key=2&trusted=true"), server.seen
