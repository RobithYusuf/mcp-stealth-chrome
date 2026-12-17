"""Click points under a 3D perspective transform, and trace_events inside frames.

Real headless Chrome, a throwaway profile and local pages only. Needs MCP_E2E=1.
"""
import asyncio
import json
import os
from urllib.parse import quote

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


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
def browser(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


def open_page(lp, html):
    out = run(lp, "navigate", "data:text/html," + quote(html), auto_verify=False, focus=False)
    assert out.startswith("Navigated"), out


# Each card is a 200 x 120 box under its parent's perspective. The page computes where the box's own
# centre lands by projecting it with DOMMatrix (the transform chain Chrome applies), which is the
# answer the click is measured against: the projection of the box centre, not the mean of the corners.
CASES = {
    "rotY50": ("perspective:500px", "rotateY(50deg)"),
    "rotX60": ("perspective:400px", "rotateX(60deg)"),
    "rotXY": ("perspective:350px", "rotateX(35deg) rotateY(-40deg)"),
    "near": ("perspective:300px", "rotateY(70deg) translateZ(120px)"),
    "preserve": ("perspective:600px", "rotateY(30deg)"),
    "flat": ("perspective:500px", "none"),
}
# Cards that cannot be pressed at their centre: the back face of a flipped card, a card seen edge
# on, a card whose near edge is behind the viewer, a card wholly behind the viewer.
HARD = {
    "back": ("perspective:500px", "rotateY(160deg)", "back"),
    "back180": ("perspective:500px", "rotateY(180deg)", "back"),
    "edge": ("perspective:500px", "rotateY(90deg)", ""),
    "partly": ("perspective:200px", "rotateY(60deg) translateZ(140px)", ""),
    "behind": ("perspective:200px", "translateZ(260px)", ""),
    "frontface": ("perspective:500px", "rotateY(20deg)", "back"),
}
PERSP_PAGE = """<style>body{margin:0;height:900px}
.stage{position:absolute;width:300px;height:220px}
.card{position:absolute;left:50px;top:50px;width:200px;height:120px;background:#8bc;
 font:14px sans-serif;transform-origin:50% 50%}
.back{backface-visibility:hidden}
.dot{position:absolute;left:99px;top:59px;width:2px;height:2px;pointer-events:none}
.d25{left:49px;top:29px}.d75{left:79px;top:83px}
</style>@@
<script>window.hits=[];
for (const c of document.querySelectorAll('.card'))
  c.addEventListener('click', e => window.hits.push({id: c.id, x: e.clientX, y: e.clientY, trusted: e.isTrusted}));
</script>"""


def page(body):
    return PERSP_PAGE.replace("@@", body)


def stages(cases=None):
    out = []
    for i, (name, spec) in enumerate((cases or CASES).items()):
        persp, tf = spec[0], spec[1]
        cls = "card " + (spec[2] if len(spec) > 2 else "")
        left, top = 20 + (i % 3) * 330, 20 + (i // 3) * 260
        style = f"left:{left}px;top:{top}px;{persp}"
        if name == "preserve":
            style += ";transform-style:preserve-3d"
        out.append(f'<div class="stage" style="{style}"><div class="{cls}" id="{name}" '
                   f'style="transform:{tf}">{name}<i class="dot"></i><i class="dot d25"></i><i class="dot d75"></i></div></div>')
    return "".join(out)


def true_point(lp, ident, which="dot"):
    """Where the page puts a point of the box: a 2 px dot at the middle (or 25% / 25%, 75% / 80%) of
    the card, projected by the browser's own transform chain."""
    return json.loads(js(lp, """(() => {
      const r = document.querySelector('#%s > .%s').getBoundingClientRect();
      return JSON.stringify([r.x + r.width/2, r.y + r.height/2]);
    })()""" % (ident, which)))




@pytest.mark.parametrize("name", list(CASES))
def test_click_presses_the_projected_centre(loop, browser, name):
    open_page(loop, page(stages()))
    cx, cy = true_point(loop, name)
    out = run(loop, "click", selector=f"#{name}")
    assert "clicked" in out and "NOT clicked" not in out, out
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == [name] and hits[0]["trusted"] is True, (out, hits)
    assert abs(hits[0]["x"] - cx) <= 1.5 and abs(hits[0]["y"] - cy) <= 1.5, (hits, cx, cy)


@pytest.mark.parametrize("name", ["rotY50", "rotXY", "near", "preserve"])
@pytest.mark.parametrize("pct,which", [((25, 25), "d25"), ((40, 70), "d75")])
def test_click_element_offset_is_projective(loop, browser, name, pct, which):
    if (name, which) == ("near", "d75"):
        # Chrome's own hit test covers only part of this 18 px sliver; the tool says so (next test).
        pytest.skip("point outside Chrome's hit-test area of the sliver")
    open_page(loop, page(stages()))
    cx, cy = true_point(loop, name, "dot." + which)
    out = run(loop, "click_element_offset", x_percent=pct[0], y_percent=pct[1],
              selector=f"#{name}", humanize=False)
    assert "clicked" in out and "NOT clicked" not in out, out
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == [name], (out, hits)
    assert abs(hits[0]["x"] - cx) <= 1.5 and abs(hits[0]["y"] - cy) <= 1.5, (hits, cx, cy)


def test_humanized_click_under_perspective_stays_on_the_card(loop, browser):
    open_page(loop, page(stages()))
    for name in ("rotXY", "near"):
        out = run(loop, "click", selector=f"#{name}", humanize=True)
        assert "clicked" in out and "NOT clicked" not in out, out
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == ["rotXY", "near"], hits


@pytest.mark.parametrize("name", ["back", "back180", "edge", "partly", "behind"])
def test_a_card_that_cannot_be_pressed_is_refused_not_clicked_elsewhere(loop, browser, name):
    open_page(loop, page(stages(HARD)))
    js(loop, "window.stray=[]; document.addEventListener('mousedown', e => window.stray.push(e.target.className), true)")
    out = run(loop, "click", selector=f"#{name}")
    assert "NOT clicked" in out, out
    # Nothing was pressed at a point that hit something else.
    assert json.loads(js(loop, "JSON.stringify(window.stray)")) == [], out
    assert json.loads(js(loop, "JSON.stringify(window.hits)")) == []


def test_the_front_face_of_a_card_with_hidden_backface_is_clicked(loop, browser):
    open_page(loop, page(stages(HARD)))
    out = run(loop, "click", selector="#frontface")
    assert "clicked" in out and "NOT clicked" not in out, out
    assert [h["id"] for h in json.loads(js(loop, "JSON.stringify(window.hits)"))] == ["frontface"]


def test_a_flipped_card_shows_its_other_face(loop, browser):
    """The usual flip card: two faces in a preserve-3d card, each hiding its back."""
    face = ('<div class="stage" style="left:20px;top:20px;perspective:600px"><div id="flip" '
            'style="position:absolute;left:50px;top:50px;width:200px;height:120px;'
            'transform-style:preserve-3d;transform:rotateY(180deg)">'
            '<div class="card back" id="front" style="left:0;top:0">front<i class="dot"></i></div>'
            '<div class="card back" id="rear" style="left:0;top:0;transform:rotateY(180deg)">rear<i class="dot"></i></div>'
            '</div></div>')
    open_page(loop, page(face))
    out = run(loop, "click", selector="#front")
    assert "NOT clicked" in out, out
    cx, cy = true_point(loop, "rear")
    out = run(loop, "click", selector="#rear")
    assert "clicked" in out and "NOT clicked" not in out, out
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == ["rear"], (out, hits)
    assert abs(hits[0]["x"] - cx) <= 1.5 and abs(hits[0]["y"] - cy) <= 1.5, (hits, cx, cy)


def test_a_point_chrome_does_not_hit_test_to_the_card_is_refused(loop, browser):
    """Chrome's hit test under perspective can cover less than the painted card (measured: the
    preserve-3d card answers only over its left 100 px of 175). A point the page would not deliver to
    the card is refused, not pressed."""
    open_page(loop, page(stages()))
    js(loop, "window.stray=[]; document.addEventListener('mousedown', e => window.stray.push(e.target.id || e.target.className), true)")
    out = run(loop, "click_element_offset", x_percent=75, y_percent=80, selector="#preserve", humanize=False)
    assert "NOT clicked" in out and "something else covers" in out, out
    assert json.loads(js(loop, "JSON.stringify(window.stray)")) == []


# ── trace_events inside frames ───────────────────────────────────────────

import http.server
import time
import threading

CHILD_PAGE = """<!doctype html><body style="margin:0"><button id="inner" style="position:absolute;left:40px;top:30px;
width:120px;height:40px">inner button</button>
<script>for (const t of ['mousedown','click']) document.addEventListener(t, e => window.top !== window
 && (window.__seen = (window.__seen || []).concat([t + ':' + (e.target.id || e.target.tagName)])), true)</script></body>"""


def _parent_page(same_url, cross_url):
    return f"""<!doctype html><body style="margin:0;height:900px">
<button id="top" style="position:absolute;left:20px;top:20px;width:120px;height:40px">top button</button>
<iframe id="same" src="{same_url}" style="position:absolute;left:300px;top:100px;width:260px;height:120px;border:0"></iframe>
<iframe id="cross" src="{cross_url}" style="position:absolute;left:300px;top:300px;width:260px;height:120px;border:0"></iframe>
<script>window.parentHits = [];
document.addEventListener('mousedown', e => window.parentHits.push(e.target.id), true);</script></body>"""


class _Frames(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/child":
            body = CHILD_PAGE
        else:
            host = self.headers.get("Host", "")
            port = self.server.cross_port
            other = f"http://127.0.0.1:{port}" if host.startswith("localhost") else f"http://localhost:{port}"
            body = _parent_page("/child", other + "/child")
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def frame_site():
    first = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Frames)
    second = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Frames)
    first.cross_port = second.server_port
    second.cross_port = first.server_port
    for srv in (first, second):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{first.server_port}/"
    first.shutdown()
    second.shutdown()


def open_frames(lp, url):
    out = run(lp, "navigate", url, auto_verify=False, focus=False)
    assert out.startswith("Navigated"), out
    lp.run_until_complete(asyncio.sleep(0.8))


def ref_in_frame(lp, frame):
    import re
    snap = run(lp, "browser_snapshot")
    m = re.search(r"ref=(e\d+)\s+\[button\] frame=%s " % frame, snap)
    assert m, snap
    return m.group(1)


def trace_lines(out):
    return [ln.strip() for ln in out.splitlines() if ln.startswith("  ")]


def kinds(out):
    return [ln.split()[0] for ln in trace_lines(out)]


@pytest.mark.parametrize("frame,where", [("f1", "localhost"), ("f2", "127.0.0.1")])
def test_click_ref_in_a_frame_traces_the_frame(loop, browser, frame_site, frame, where):
    open_frames(loop, frame_site)
    ref = ref_in_frame(loop, frame)
    out = run(loop, "click", ref=ref, trace_events=True, verify=False)
    assert "clicked" in out and "NOT clicked" not in out, out
    assert f"(frame http://{where}" in out, out
    assert kinds(out) == ["pointerdown", "mousedown", "pointerup", "mouseup", "click"], out
    assert all("target=<button#inner>" in ln and "isTrusted=true" in ln for ln in trace_lines(out)), out


def test_click_ref_in_a_frame_leaves_nothing_behind(loop, browser, frame_site):
    open_frames(loop, frame_site)
    snap = run(loop, "browser_snapshot")
    import re
    refs = {f: re.search(r"ref=(e\d+)\s+\[button\] frame=%s " % f, snap).group(1) for f in ("f1", "f2")}
    for frame, ref in refs.items():
        run(loop, "click", ref=ref, trace_events=True, verify=False)
        # A second traced press lists only itself: the first one's listeners were removed.
        out = run(loop, "click", ref=ref, trace_events=True, verify=False)
        assert kinds(out) == ["pointerdown", "mousedown", "pointerup", "mouseup", "click"], out


@pytest.mark.parametrize("x,y,where", [(360, 150, "localhost"), (360, 350, "127.0.0.1")])
def test_mouse_click_xy_over_a_frame_traces_the_frame(loop, browser, frame_site, x, y, where):
    open_frames(loop, frame_site)
    out = run(loop, "mouse_click_xy", x=x, y=y, trace_events=True)
    assert f"(frame http://{where}" in out, out
    assert kinds(out) == ["pointerdown", "mousedown", "pointerup", "mouseup", "click"], out
    assert all("target=<button#inner>" in ln for ln in trace_lines(out)), out
    # The parent page received nothing of it: its window never sees events inside a frame.
    assert json.loads(js(loop, "JSON.stringify(window.parentHits)")) == []


def test_main_frame_trace_is_unchanged_on_a_page_with_frames(loop, browser, frame_site):
    open_frames(loop, frame_site)
    out = run(loop, "mouse_click_xy", x=60, y=40, trace_events=True)
    assert "(main frame)" in out and kinds(out) == ["pointerdown", "mousedown", "pointerup", "mouseup", "click"], out
    assert "target=<button#top>" in out
    run(loop, "browser_snapshot")
    out = run(loop, "click", ref="e0", trace_events=True, verify=False)
    assert "(main frame)" in out and "target=<button#top>" in out, out


def test_an_unreachable_frame_says_not_traced(loop, browser, frame_site, monkeypatch):
    from mcp_stealth_chrome import refs
    open_frames(loop, frame_site)

    async def broken(tab, x, y):
        raise RuntimeError("no connection to the frame's target")
    monkeypatch.setattr(refs, "frame_at_point", broken)
    out = run(loop, "mouse_click_xy", x=360, y=350, trace_events=True)
    assert out.startswith("clicked"), out
    assert "events were not traced" in out and "frame that could not be reached" in out, out
    assert "received no click events" not in out, out


def test_over_the_protocol_a_perspective_click_and_a_frame_trace(frame_site):
    """The same two things through a real MCP client: argument parsing and output validation run."""
    from _protocol import SAFE_ARGS, Client
    import re
    client = Client()
    try:
        launched = client.call("browser_launch", headless=True, persistent=False, extra_args=SAFE_ARGS)
        assert not launched.failed, launched.text
        nav = client.call("navigate", url="data:text/html," + quote(page(stages())), auto_verify=False, focus=False)
        assert not nav.failed, nav.text
        truth = json.loads(client.evaluate("""JSON.stringify((() => { const r = document.querySelector(
            '#rotXY > .dot').getBoundingClientRect(); return [r.x + r.width/2, r.y + r.height/2]; })())"""))
        out = client.call("click", selector="#rotXY", verify=False)
        assert not out.failed and "clicked" in out.text, out.text
        hit = json.loads(client.evaluate("JSON.stringify(window.hits)"))
        assert abs(hit[0]["x"] - truth[0]) <= 1.5 and abs(hit[0]["y"] - truth[1]) <= 1.5, (hit, truth)
        client.call("navigate", url=frame_site, auto_verify=False, focus=False)
        time.sleep(0.8)
        snap = client.call("browser_snapshot").text
        ref = re.search(r"ref=(e\d+)\s+\[button\] frame=f2 ", snap).group(1)
        traced = client.call("click", ref=ref, trace_events=True, verify=False)
        assert "(frame http://127.0.0.1" in traced.text and "click button=0" in traced.text, traced.text
        by_point = client.call("mouse_click_xy", x=360, y=150, trace_events=True)
        assert "(frame http://localhost" in by_point.text and "click button=0" in by_point.text, by_point.text
    finally:
        client.call("browser_close")
        client.close()
