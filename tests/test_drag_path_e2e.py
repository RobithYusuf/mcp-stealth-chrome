"""mouse_drag_path on real Chrome: the moves it fills in, the time it takes, and what it says the page did.

A board with drag detectors (several pointermoves, a per-move distance, a dead zone around the press, a
requestAnimationFrame sample) ignored the sparse path of three points that the tool used to send. The pages
record what they received, so the tests assert what the page saw. Local pages, headless, a throwaway
profile. Needs MCP_E2E=1.
"""
import asyncio
import functools
import http.server
import json
import math
import os
import pathlib
import threading
import time

import pytest

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
E2E = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
THREE = [[525, 381], [525, 407], [525, 432]]  # the three points that did nothing on neal.fun level 36


def tool(name):
    from mcp_stealth_chrome.server import mcp
    return mcp._tool_manager._tools[name].fn


def run(lp, name, *args, **kwargs):
    return lp.run_until_complete(tool(name)(*args, **kwargs))


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def base_url():
    handler = functools.partial(_Quiet, directory=str(FIXTURES))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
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
        for t in pending:
            t.cancel()
        if pending:
            lp.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        lp.close()


@pytest.fixture(scope="module")
def chrome(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False)
    assert not out.startswith("Error:"), out
    yield loop
    run(loop, "browser_close")


def page(lp, base_url, name):
    out = run(lp, "navigate", f"{base_url}/{name}")
    assert not out.startswith("Error:"), out


def verdict(lp):
    return json.loads(run(lp, "evaluate", "JSON.stringify(window.V)"))


# ── the detectors ─────────────────────────────────────────────────────────


@E2E
def test_the_three_point_path_is_seen_as_a_drag_by_every_detector(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    out = run(chrome, "mouse_drag_path", THREE)
    assert not out.startswith("Error"), out
    v = verdict(chrome)
    assert v["count5"] and v["step10"] and v["time100"] and v["deadzone"] and v["raf4"], (v, out)
    # What the tool says it sent is what the page counted.
    assert f"{v['countMoves']} moves in " in out and "through 3 points" in out and "steps <= 5 px" in out, (v, out)
    assert v["countMoves"] >= 11


@E2E
def test_without_the_added_moves_the_same_path_is_ignored_by_the_move_detectors(chrome, base_url):
    # What mouse_drag_path sent before: two jumps of 25 px, 12 ms apart. Kept as max_step_px=0.
    page(chrome, base_url, "drag_detectors.html")
    out = run(chrome, "mouse_drag_path", THREE, max_step_px=0)
    v = verdict(chrome)
    assert v["countMoves"] == 2 and "2 moves in " in out and "steps <=" not in out, (v, out)
    # (the 150 ms floor on the duration still lets the time detector pass; the four others do not)
    assert not (v["count5"] or v["step10"] or v["deadzone"] or v["raf4"]), v


@E2E
def test_every_given_point_is_visited_and_no_move_jumps_further_than_the_step(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    pts = [[100, 100], [140, 100], [140, 160], [101, 161]]
    out = run(chrome, "mouse_drag_path", pts, max_step_px=7)
    assert not out.startswith("Error"), out
    moves = json.loads(run(chrome, "evaluate", "JSON.stringify(window.moves)"))
    seen = [(m[0], m[1]) for m in moves]
    for x, y in pts[1:]:
        assert any(abs(sx - x) < 0.51 and abs(sy - y) < 0.51 for sx, sy in seen), ((x, y), seen)
    path = [tuple(pts[0])] + seen
    assert max(math.dist(a, b) for a, b in zip(path, path[1:])) <= 7.8, path
    assert all(m[3] == 1 for m in moves)  # every move carries the held button


@E2E
def test_the_duration_is_spread_over_the_moves_and_reported(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    t0 = time.monotonic()
    out = run(chrome, "mouse_drag_path", THREE, duration_ms=600)
    took = time.monotonic() - t0
    moves = json.loads(run(chrome, "evaluate", "JSON.stringify(window.moves)"))
    span = moves[-1][2] - moves[0][2]
    assert 400 < span < 700, span
    assert 0.55 < took < 2.5, took
    spent = int(out.split(" moves in ")[1].split(" ms")[0])
    assert 520 < spent < 760, (spent, out)


@E2E
def test_a_short_stroke_takes_at_least_the_floor_by_default(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    run(chrome, "mouse_drag_path", [[100, 100], [112, 100]])
    assert verdict(chrome)["dur"] >= 140, verdict(chrome)


@E2E
def test_bad_arguments_and_too_many_moves_are_refused_before_anything_is_sent(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    for bad in (-1, 0.5, 5000, "5", True):
        out = run(chrome, "mouse_drag_path", THREE, max_step_px=bad)
        assert out.startswith("Error") and "max_step_px" in out, (bad, out)
    out = run(chrome, "mouse_drag_path", [[0, 0], [1000, 600]] * 40, max_step_px=1)
    assert out.startswith("Error") and "Nothing was sent" in out and "max_step_px" in out, out
    out = run(chrome, "mouse_drag_path", [[0, 0], [1000, 600]] * 2500, max_step_px=1)
    assert out.startswith("Error") and "Nothing was sent" in out, out
    assert run(chrome, "evaluate", "window.moves.length") in (0, "0")


# ── what the tool says the page did ───────────────────────────────────────


@E2E
def test_a_drag_on_a_dead_page_says_no_page_change(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    out = run(chrome, "mouse_drag_path", [[60, 560], [140, 560], [200, 580]])
    assert "NO page change detected" in out and "moves in " in out, out


@E2E
def test_a_drag_that_redraws_a_canvas_says_canvas_pixels_changed(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "mouse_drag_path", [[100, 100], [160, 110], [220, 100]])
    assert "canvas pixels changed" in out and "NO page change" not in out, out


@E2E
def test_a_drag_on_a_static_canvas_says_pixels_did_not_change(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "mouse_drag_path", [[400, 100], [460, 110], [520, 100]])
    assert "canvas pixels did not change" in out, out


@E2E
def test_verify_false_says_the_reaction_was_not_checked(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "mouse_drag_path", [[100, 100], [160, 110], [220, 100]], verify=False)
    assert "was not checked (verify=False)" in out and "canvas pixels" not in out, out


@E2E
def test_the_check_costs_little_off_a_canvas(chrome, base_url):
    page(chrome, base_url, "drag_detectors.html")
    pts = [[60, 560], [140, 560]]
    times = {}
    for verify in (False, True):
        samples = []
        for _ in range(3):
            t0 = time.monotonic()
            run(chrome, "mouse_drag_path", pts, duration_ms=0, verify=verify)
            samples.append(time.monotonic() - t0)
        times[verify] = sorted(samples)[1]
    print(f"\nmouse_drag_path off a canvas, median of 3: verify=False {times[False] * 1000:.0f} ms, "
          f"verify=True {times[True] * 1000:.0f} ms")
    assert times[True] - times[False] < 1.0, times


@E2E
def test_the_steps_run_in_batch_actions_and_workflow_run_with_the_same_check(chrome, base_url):
    page(chrome, base_url, "canvas_drag.html")
    out = run(chrome, "batch_actions", [
        {"type": "mouse_drag_path", "points": [[100, 100], [160, 110], [220, 100]]},
        {"type": "mouse_drag_path", "points": [[400, 100], [460, 110], [520, 100]], "verify": False},
    ])
    assert out.startswith("2 actions OK"), out
    assert "canvas pixels changed" in out and "was not checked (verify=False)" in out, out
    page(chrome, base_url, "canvas_drag.html")
    result = json.loads(run(chrome, "workflow_run", [
        {"tool": "mouse_drag_path", "args": {"points": [[100, 100], [160, 110], [220, 100]]}},
        {"tool": "mouse_drag_path", "args": {"points": [[400, 100], [460, 110], [520, 100]]}},
    ], output="full"))
    assert not result.get("failed_at"), result
    text = json.dumps(result)
    assert "canvas pixels changed" in text and "canvas pixels did not change" in text, text


# ── a page that drops a press while it loads (pannellum, finding 23) ──────


@E2E
def test_a_press_the_page_drops_while_loading_reads_as_no_change_and_works_after(chrome, base_url):
    page(chrome, base_url, "drag_gated.html")
    first = run(chrome, "drag_and_drop", 100, 100, 200, 100, steps=30, duration_ms=600)
    assert "canvas pixels did not change" in first and "NO page change" in first, first
    assert run(chrome, "evaluate", "window.seen") in (1, "1")  # the press did reach the page
    run(chrome, "evaluate", "window.loaded = true")
    second = run(chrome, "mouse_drag_path", [[100, 100], [150, 110], [200, 100]])
    assert "canvas pixels changed" in second, second
