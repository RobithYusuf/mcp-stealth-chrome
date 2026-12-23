"""Humanized pointer travel (Fitts' law), button hold time and the end of a scroll, on real Chrome.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback pages that record every pointer event with its
timestamp. The fast modes are measured beside the humanized ones. Numbers print with -s.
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

PAGE = """<!doctype html><title>rec</title>
<style>body{margin:0}#b{position:absolute;left:0;top:0;width:1000px;height:700px;background:#eef}
#t{position:absolute;left:300px;top:200px;width:120px;height:60px}</style>
<div id=b></div><button id=t>go</button>
<script>
const ev = window.ev = [];
for (const type of ['pointermove', 'pointerdown', 'pointerup', 'click'])
  addEventListener(type, e => ev.push([type, e.clientX, e.clientY, e.timeStamp, e.buttons, e.isTrusted]), true);
window.place = (x, y, w, h) => { const t = document.getElementById('t');
  t.style.left = x + 'px'; t.style.top = y + 'px'; t.style.width = w + 'px'; t.style.height = h + 'px'; };
window.clicks = () => ev.filter(e => e[0] === 'click').length;
window.reset = () => { ev.length = 0; };
</script>"""

# 2600 px tall and smooth: a scrollTo animates, as it does on many real sites.
TALL = """<!doctype html><title>tall</title>
<style>html{scroll-behavior:smooth}body{margin:0}#s{height:__H__}</style><div id=s></div>"""

# Grows 400 px on every scroll event, so the end keeps moving away.
GROWS = """<!doctype html><title>grows</title><style>body{margin:0}#s{height:2600px}</style><div id=s></div>
<script>let n=0;addEventListener('scroll',()=>{ if(n++<200) document.getElementById('s').style.height =
(document.getElementById('s').offsetHeight+400)+'px'; });</script>"""


class _Fixture(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        name = self.path.split("?", 1)[0]
        pages = {"/rec.html": PAGE, "/tall.html": TALL.replace("__H__", "2600px"),
                 "/tall_frac.html": TALL.replace("__H__", "2600.37px"),
                 "/tall_plain.html": TALL.replace("__H__", "2600px").replace("html{scroll-behavior:smooth}", ""), "/grows.html": GROWS}
        if name in pages:
            data = pages[name].encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Fixture, directory="."))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def _launch(base, *extra):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/rec.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS + list(extra))
    assert not reply.failed, reply.text
    return client


@pytest.fixture(scope="module")
def mcp(base):
    client = _launch(base)
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


@pytest.fixture(scope="module")
def mcp_dpr(base):
    client = _launch(base, "--force-device-scale-factor=1.25")
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _open(mcp, base, page):
    reply = mcp.call("navigate", url=f"{base}/{page}")
    assert not reply.failed, reply.text


def _events(mcp):
    return json.loads(mcp.evaluate("JSON.stringify(window.ev)"))


def _holds(events):
    """pointerdown to pointerup, in ms, as the page's own clock saw them."""
    downs = [e for e in events if e[0] == "pointerdown"]
    ups = [e for e in events if e[0] == "pointerup"]
    return [u[3] - d[3] for d, u in zip(downs, ups)]


def _rest(mcp, base, x=60, y=60):
    _open(mcp, base, "rec.html")
    reply = mcp.call("mouse_move", x=x, y=y)
    assert not reply.failed, reply.text


# ── hold time ─────────────────────────────────────────────────────────────


def test_a_humanized_click_holds_the_button_like_a_hand_and_a_plain_one_does_not(mcp, base):
    _open(mcp, base, "rec.html")
    mcp.evaluate("reset()")
    for _ in range(8):
        r = mcp.call("mouse_click_xy", x=350, y=230, humanize=True)
        assert not r.failed, r.text
    human = _holds(_events(mcp))
    mcp.evaluate("reset()")
    for _ in range(5):
        assert not mcp.call("mouse_click_xy", x=350, y=230).failed
    plain = _holds(_events(mcp))
    print("\nmouse_click_xy hold ms humanize:", [round(h) for h in human], " plain:", [round(h) for h in plain])
    assert len(human) == 8 and all(44 <= h <= 330 for h in human), human
    assert 70 <= statistics.mean(human) <= 170, human
    assert statistics.pstdev(human) > 5, human            # holds vary
    assert all(h < 40 for h in plain), plain               # the fast press is unchanged


def test_click_click_text_and_click_at_corner_paths_hold_with_humanize(mcp, base):
    _open(mcp, base, "rec.html")
    mcp.evaluate("reset()")
    for _ in range(3):
        r = mcp.call("click", selector="#t", humanize=True, verify=False)
        assert not r.failed, r.text
    clicked = _holds(_events(mcp))
    assert len(clicked) == 3 and all(44 <= h <= 330 for h in clicked), clicked
    mcp.evaluate("reset()")
    r = mcp.call("click", selector="#t", verify=False)
    assert not r.failed, r.text
    assert _holds(_events(mcp))[0] < 40


def test_wait_and_click_with_reaction_holds_the_button(mcp, base):
    _rest(mcp, base)
    mcp.evaluate("reset()")
    holds, said = [], []
    for _ in range(4):
        r = mcp.call("wait_and_click", selector="#t", reaction_ms=[180, 320], verify=False)
        assert not r.failed, r.text
        said.append(re.search(r"button is held (\d+) ms", r.text))
    holds = _holds(_events(mcp))
    print("\nwait_and_click hold ms:", [round(h) for h in holds], [m.group(1) for m in said if m])
    assert all(said) and len(holds) == 4 and all(44 <= h <= 330 for h in holds), (holds, said)
    mcp.evaluate("reset()")
    assert not mcp.call("wait_and_click", selector="#t", verify=False).failed
    assert _holds(_events(mcp))[0] < 40                  # the default stays a fast press


# ── travel ────────────────────────────────────────────────────────────────


def _travel(events):
    """Moves before the first press: their count, largest step and the time they span."""
    down = next(e for e in events if e[0] == "pointerdown")
    moves = [e for e in events if e[0] == "pointermove" and e[3] < down[3]]
    steps = [math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(moves, moves[1:])]
    return {"moves": len(moves), "max_step": max(steps) if steps else 0,
            "span_ms": (moves[-1][3] - moves[0][3]) if moves else 0, "last": moves[-1][1:3] if moves else None,
            "gaps": [b[3] - a[3] for a, b in zip(moves, moves[1:])]}


def test_the_reaction_delay_moves_the_pointer_along_a_path_that_follows_distance(mcp, base):
    results = {}
    for name, (x, y) in {"near": (160, 90), "far": (880, 560)}.items():
        _rest(mcp, base)
        mcp.evaluate(f"place({x}, {y}, 80, 50); reset()")
        r = mcp.call("wait_and_click", selector="#t", reaction_ms=[180, 320], verify=False)
        assert not r.failed, r.text
        t = _travel(_events(mcp))
        results[name] = (t, r.text)
        print(f"\n{name}: {t['moves']} moves, max step {t['max_step']:.1f}, span {t['span_ms']:.0f} ms;", r.text[:260])
    near, far = results["near"][0], results["far"][0]
    for t in (near, far):
        assert t["moves"] >= 8, t                         # not one jump
        assert t["max_step"] <= 120, t                    # a path with small steps
    assert far["max_step"] < 300
    assert far["span_ms"] > near["span_ms"] + 150, (near["span_ms"], far["span_ms"])
    assert abs(far["last"][0] - 920) <= 41 and abs(far["last"][1] - 585) <= 26  # ended on the button
    assert "Fitts" in results["far"][1]


def test_a_humanized_drag_arrives_at_its_start_in_moves_not_in_one_jump(mcp, base):
    for tool, extra in (("drag_and_drop", dict(start_x=700, start_y=450, end_x=800, end_y=500)),
                        ("mouse_drag_path", dict(points=[[700, 450], [760, 470], [800, 500]]))):
        _rest(mcp, base)
        mcp.evaluate("reset()")
        r = mcp.call(tool, _timeout=90, humanize=True, verify=False, **extra) if tool == "mouse_drag_path" \
            else mcp.call(tool, _timeout=90, humanize=True, **extra)
        assert not r.failed, r.text
        t = _travel(_events(mcp))
        print(f"\n{tool}: arrival {t['moves']} moves, max step {t['max_step']:.1f}, span {t['span_ms']:.0f} ms")
        assert t["moves"] >= 8 and t["max_step"] <= 120 and t["span_ms"] >= 300, t
        assert "came to" in r.text, r.text
        # the fast drag is the same single move it was
        _rest(mcp, base)
        mcp.evaluate("reset()")
        kw = dict(extra, verify=False) if tool == "mouse_drag_path" else dict(extra)
        assert not mcp.call(tool, _timeout=60, **kw).failed
        assert _travel(_events(mcp))["moves"] <= 2


# ── the end of a scroll ───────────────────────────────────────────────────


def _gap(mcp):
    return float(mcp.evaluate("document.scrollingElement.scrollHeight - "
                              "(document.scrollingElement.scrollTop + document.scrollingElement.clientHeight)"))


@pytest.mark.parametrize("page,fixture", [("tall.html", "mcp"), ("tall_frac.html", "mcp_dpr")])
def test_scroll_bottom_reaches_the_exact_end_and_only_then_says_so(page, fixture, base, request):
    client = request.getfixturevalue(fixture)
    if fixture == "mcp_dpr":
        assert client.evaluate("devicePixelRatio") == "1.25"
    _open(client, base, page)
    r = client.call("scroll", direction="bottom")
    assert not r.failed, r.text
    print("\n", page, "dpr", client.evaluate("devicePixelRatio"), "scrollY", client.evaluate("scrollY"),
          "gap", _gap(client), "|", r.text)
    assert _gap(client) <= 1.0, (_gap(client), r.text)
    assert "at the end of the page" in r.text, r.text
    _open(client, base, page)
    r = client.call("scroll", direction="down", amount=300, humanize=False)
    assert "at the end of the page" not in r.text and _gap(client) > 1.0, r.text
    r = client.call("scroll", direction="top")
    assert not r.failed and float(client.evaluate("scrollY")) == 0, r.text


def test_scroll_down_far_past_the_end_stops_on_the_end(mcp, base):
    _open(mcp, base, "tall.html")
    r = mcp.call("scroll", direction="down", amount=4000, humanize=False)
    assert _gap(mcp) <= 1.0 and "at the end of the page" in r.text, (_gap(mcp), r.text)


def test_scroll_bottom_on_a_page_that_keeps_growing_does_not_claim_the_end(mcp, base):
    _open(mcp, base, "grows.html")
    r = mcp.call("scroll", direction="bottom")
    assert not r.failed, r.text
    assert _gap(mcp) > 1.0
    assert "NOT at the end" in r.text and "at the end of the page (" not in r.text, r.text
