"""humanize=True on drag_and_drop and mouse_drag_path, and reaction_ms on wait_and_click, on real Chrome.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback pages that record every pointer event with its
timestamp. The default (fast) modes are measured beside the humanized ones; numbers are printed (run with
-s) and kept in MEASURED.
"""
import functools
import http.server
import json
import math
import os
import pathlib
import re
import statistics
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
MEASURED: dict = {}

REC = """<!doctype html><title>rec</title>
<style>body{margin:0}#b{position:absolute;left:0;top:0;width:900px;height:600px;background:#eef}
#t{position:absolute;left:300px;top:200px;width:120px;height:60px;display:none}</style>
<div id=b></div><button id=t>go</button>
<script>
const ev = window.ev = [];
for (const type of ['pointermove', 'pointerdown', 'pointerup', 'mousedown', 'click'])
  addEventListener(type, e => ev.push([type, e.clientX, e.clientY, e.timeStamp, e.buttons, e.isTrusted]), true);
window.show = ms => setTimeout(() => { document.getElementById('t').style.display = 'block'; }, ms);
window.hideAfter = ms => setTimeout(() => { document.getElementById('t').style.display = 'none'; }, ms);
window.aim = () => {
  document.body.insertAdjacentHTML('beforeend',
    '<div id=aim style="position:absolute;left:0;top:0;width:0;height:0;transform:matrix3d(1,0,0,0,0,1,0,0,0,0,1,0,600,350,0,1)">' +
    '<div style="position:absolute;left:-40px;top:-40px;width:80px;height:80px;border-radius:50%;background:#e33"></div>' +
    '<div style="position:absolute;left:-20px;top:-20px;width:40px;height:40px;border-radius:50%;background:#fff"></div></div>' +
    '<div id=empty style="position:absolute;left:100px;top:450px;width:0;height:0"></div>');
};
window.clicks = () => ev.filter(e => e[0] === 'mousedown').length;
</script>"""


class _Fixture(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/rec.html":
            data = REC.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_Fixture, directory=str(FIXTURES)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/rec.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _open(mcp, base, page):
    reply = mcp.call("navigate", url=f"{base}/{page}")
    assert not reply.failed, reply.text


def _events(mcp):
    return json.loads(mcp.evaluate("JSON.stringify(window.ev)"))


def stroke_stats(events):
    """Numbers of one drag: moves made with the left button held, and the press before them."""
    down = next(e for e in events if e[0] == "pointerdown")
    moves = [e for e in events if e[0] == "pointermove" and e[4] == 1]
    hover = [e for e in events if e[0] == "pointermove" and e[4] == 0 and e[3] < down[3]]
    gaps = [b[3] - a[3] for a, b in zip(moves, moves[1:])]
    (x0, y0), (x1, y1) = (down[1], down[2]), (moves[-1][1], moves[-1][2])
    chord = math.hypot(x1 - x0, y1 - y0) or 1.0
    bow = max(abs((x1 - x0) * (y0 - m[2]) - (x0 - m[1]) * (y1 - y0)) / chord for m in moves)
    steps = [math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip([down] + moves, moves)]
    return {
        "moves": len(moves), "gap_mean_ms": statistics.mean(gaps), "gap_sd_ms": statistics.pstdev(gaps),
        "gap_cv": statistics.pstdev(gaps) / statistics.mean(gaps), "bow_px": bow, "bow_ratio": bow / chord,
        "press_to_first_move_ms": moves[0][3] - down[3], "hover_before_press_ms":
            (down[3] - hover[-1][3]) if hover else None, "max_step_px": max(steps), "end": (moves[-1][1], moves[-1][2]),
        "total_ms": moves[-1][3] - down[3],
    }


def _drag(mcp, base, **kw):
    _open(mcp, base, "rec.html")
    reply = mcp.call("drag_and_drop", _timeout=60, start_x=100, start_y=100, end_x=500, end_y=300, **kw)
    assert not reply.failed, reply.text
    return reply.text, stroke_stats(_events(mcp))


# ── drag_and_drop ─────────────────────────────────────────────────────────


def test_humanized_drag_is_curved_uneven_lands_on_the_end_and_says_so(mcp, base):
    fast_text, fast = _drag(mcp, base)
    texts, humans = [], []
    for _ in range(5):
        text, stats = _drag(mcp, base, humanize=True)
        texts.append(text)
        humans.append(stats)
    MEASURED["drag_fast"] = fast
    MEASURED["drag_human"] = humans
    print("\ndrag fast  ", {k: (round(v, 2) if isinstance(v, float) else v) for k, v in fast.items()})
    for h in humans:
        print("drag human ", {k: (round(v, 2) if isinstance(v, float) else v) for k, v in h.items()})
    assert "humanized" in texts[0] and re.search(r"\d+ ms from press", texts[0]), texts[0]
    for h in humans:
        assert h["end"] == (500, 300), h                      # still lands on the end point
        assert h["bow_px"] >= 3, h                             # a curved path, not a line
        assert h["gap_cv"] > 0.2, h                            # uneven timing
        assert h["max_step_px"] <= 12, h                       # a drag a page can still count
        assert h["hover_before_press_ms"] is not None and h["hover_before_press_ms"] >= 100, h
        assert h["press_to_first_move_ms"] >= 50, h
    assert fast["bow_px"] < 1.5 and "humanized" not in fast_text  # the default stays a straight line
    assert fast["press_to_first_move_ms"] < 50


def test_humanized_drag_duration_ms_is_the_target_of_the_pauses(mcp, base):
    _, slow = _drag(mcp, base, humanize=True, duration_ms=2000)
    _, quick = _drag(mcp, base, humanize=True, duration_ms=300)
    assert slow["total_ms"] > quick["total_ms"], (slow, quick)


# ── mouse_drag_path ───────────────────────────────────────────────────────

CIRCLE = [[round(400 + 150 * math.cos(a * math.pi / 24), 3), round(300 + 150 * math.sin(a * math.pi / 24), 3)]
          for a in range(0, 49, 4)]


def test_humanized_path_keeps_every_given_point_exact_and_the_timing_uneven(mcp, base):
    _open(mcp, base, "rec.html")
    fast = mcp.call("mouse_drag_path", _timeout=90, points=CIRCLE, verify=False)
    assert not fast.failed, fast.text
    fast_stats = stroke_stats(_events(mcp))
    _open(mcp, base, "rec.html")
    reply = mcp.call("mouse_drag_path", _timeout=90, points=CIRCLE, humanize=True, verify=False)
    assert not reply.failed and "humanized" in reply.text, reply.text
    events = _events(mcp)
    stats = stroke_stats(events)
    MEASURED["path_fast"], MEASURED["path_human"] = fast_stats, stats
    print("\npath fast  ", {k: (round(v, 2) if isinstance(v, float) else v) for k, v in fast_stats.items()})
    print("path human ", {k: (round(v, 2) if isinstance(v, float) else v) for k, v in stats.items()})
    seen = {(round(e[1], 2), round(e[2], 2)) for e in events if e[0] == "pointermove" and e[4] == 1}
    # Chrome reports integer clientX/Y for a move, so the given points are compared as it rounds them.
    for x, y in CIRCLE:
        assert any(abs(x - sx) <= 0.5 and abs(y - sy) <= 0.5 for sx, sy in seen), (x, y)
    assert stats["gap_cv"] > fast_stats["gap_cv"] + 0.08 and stats["gap_cv"] > 0.2, (fast_stats, stats)
    assert stats["max_step_px"] <= 7, stats
    assert stats["press_to_first_move_ms"] >= 40, stats


def test_humanized_path_still_passes_the_drag_detectors(mcp, base):
    _open(mcp, base, "drag_detectors.html")
    reply = mcp.call("mouse_drag_path", _timeout=60, points=[[525, 381], [525, 407], [525, 432]], humanize=True)
    assert not reply.failed, reply.text
    v = json.loads(mcp.evaluate("JSON.stringify(window.V)"))
    assert v["count5"] and v["step10"] and v["time100"] and v["deadzone"] and v["raf4"], (v, reply.text)


def test_the_nudge_never_moves_a_given_point(mcp):
    # Unit-level guard on the same code the tool runs: given points are returned unchanged.
    from mcp_stealth_chrome.humanize import fill_stroke, humanize_stroke
    pts = [(10.0, 10.0), (60.0, 10.0), (60.0, 80.0)]
    flags: list = []
    filled, _ = fill_stroke(pts, 5.0, flags)
    out, delays = humanize_stroke(filled, flags, 5.0)
    assert [p for p, g in zip(out, flags) if g] == pts
    assert any(a != b for a, b, g in zip(out, filled, flags) if not g)
    assert len(delays) == len(out) - 1 and len(set(round(d, 4) for d in delays)) > 5


# ── wait_and_click ────────────────────────────────────────────────────────


def _target(mcp, base, show_ms=100):
    _open(mcp, base, "rec.html")
    mcp.evaluate(f"show({show_ms})")


def test_reaction_ms_waits_inside_the_range_hovers_and_presses(mcp, base):
    _target(mcp, base)
    fast = mcp.call("wait_and_click", selector="#t", verify=False)
    assert not fast.failed, fast.text
    fast_ev = _events(mcp)
    _target(mcp, base)
    reply = mcp.call("wait_and_click", selector="#t", reaction_ms=[180, 320], verify=False)
    assert not reply.failed, reply.text
    # The delay is seeing the target plus moving to it (Fitts' law), so a far target may take longer
    # than the range; the range is a floor for it.
    m = re.search(r"reaction delay (\d+) ms \(asked 180 to 320;", reply.text)
    assert m and 180 <= int(m.group(1)) <= 2000, reply.text
    ev = _events(mcp)
    shown = [e for e in ev if e[0] == "pointermove"]
    down = next(e for e in ev if e[0] == "mousedown")
    assert shown and down[5] is True
    gap = down[3] - shown[0][3]                       # the hover to the press, measured by the page
    MEASURED["reaction"] = {"asked": [180, 320], "said_ms": int(m.group(1)), "hover_to_press_ms": gap}
    print("\nreaction", MEASURED["reaction"], "default: pointer moves before the press:",
          len([e for e in fast_ev if e[0] == "pointermove"]))
    assert 100 <= gap <= 2000, gap
    assert mcp.evaluate("clicks()") == "1"


def test_a_target_that_leaves_during_the_delay_is_not_pressed(mcp, base):
    _target(mcp, base)
    mcp.evaluate("hideAfter(250)")                      # present when found, gone before the press
    reply = mcp.call("wait_and_click", selector="#t", reaction_ms=[600, 700], verify=False)
    assert reply.failed and "went away during the" in reply.text and "Nothing was pressed" in reply.text, reply.text
    assert mcp.evaluate("clicks()") == "0"


def test_default_wait_and_click_is_unchanged_and_reaction_ms_is_validated(mcp, base):
    _target(mcp, base)
    reply = mcp.call("wait_and_click", selector="#t", verify=False)
    assert not reply.failed and "reaction delay" not in reply.text and "pressed " in reply.text, reply.text
    for bad in ([300, 100], [1], [-1, 5], ["a", "b"], [0, 99999]):
        out = mcp.call("wait_and_click", selector="#t", reaction_ms=bad)
        assert out.failed and "reaction_ms must be" in out.text, (bad, out.text)


def test_a_zero_size_target_is_pressed_at_the_centre_of_its_visible_children(mcp, base):
    _open(mcp, base, "rec.html")
    mcp.evaluate("aim()")
    reply = mcp.call("wait_and_click", selector="#aim", verify=False)
    assert not reply.failed, reply.text
    assert "descendant" in reply.text and "no size" in reply.text, reply.text
    down = next(e for e in _events(mcp) if e[0] == "mousedown")
    assert abs(down[1] - 600) <= 1 and abs(down[2] - 350) <= 1 and down[5] is True, down


def test_a_zero_size_target_with_nothing_visible_inside_is_still_refused(mcp, base):
    _open(mcp, base, "rec.html")
    mcp.evaluate("aim()")
    reply = mcp.call("wait_and_click", selector="#empty", timeout=0.5, verify=False)
    assert reply.failed and "no size" in reply.text and "Nothing was pressed" in reply.text, reply.text
    assert mcp.evaluate("clicks()") == "0"
