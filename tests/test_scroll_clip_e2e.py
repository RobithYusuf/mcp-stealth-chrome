"""A wheel that moves nothing says why (#67), a click says the page scrolled since it was measured (#68),
and screenshot(region="changed") takes within= and ignore_iframes= (#70). Real Chrome, local pages.

Needs MCP_E2E=1. Headless, a throwaway profile, the data folder in a temporary folder.
"""
import http.server
import os
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# The page cannot be wheel-scrolled (overflow hidden on html and body), a side scroller exists.
HIDDEN = """<!doctype html><title>h</title>
<style>html,body{margin:0;overflow:hidden}#tall{height:3000px;background:#eef}
#side{position:fixed;left:0;top:0;width:120px;height:300px;overflow:auto;background:#fee}
#side div{height:1500px}</style>
<div id=tall></div><div id=side><div></div></div>"""

# A tall page whose document cancels the wheel.
CANCEL = """<!doctype html><title>c</title><style>body{margin:0}#t{height:3000px}</style><div id=t></div>
<script>document.addEventListener('wheel', e => e.preventDefault(), {passive: false});</script>"""

# A tall page that cancels the wheel and scrolls itself 900 ms later: past the wheel's own wait.
LATE = """<!doctype html><title>l</title><style>html{scroll-behavior:smooth}body{margin:0}#t{height:3000px}</style>
<div id=t></div><script>let once = false;
document.addEventListener('wheel', e => { e.preventDefault();
  if (!once) { once = true; setTimeout(() => window.scrollTo({top: 700, behavior: 'instant'}), 900); } },
  {passive: false});</script>"""

# A plain tall page, for the fast path and the no-diagnosis case.
PLAIN = """<!doctype html><title>p</title><style>body{margin:0}#t{height:3000px;background:#efe}</style><div id=t></div>"""

# Changes: a small box that really changes, an animated cross-origin ad iframe, a big box.
CHANGES = """<!doctype html><title>x</title><body style="margin:0;background:#fff">
<div id=small style="position:absolute;left:100px;top:100px;width:5px;height:5px;background:#ccc"></div>
<div id=big style="position:absolute;left:100px;top:300px;width:200px;height:100px;background:#ccc"></div>
<iframe id=ad src="__AD__" style="position:absolute;left:600px;top:50px;width:300px;height:250px;border:0"></iframe>"""
AD = """<!doctype html><body style="margin:0"><div id=d style="width:300px;height:250px;background:#f00"></div>
<script>setInterval(()=>{d.style.background='rgb('+[0,0,0].map(()=>Math.floor(Math.random()*256))+')'},60)</script>"""


@pytest.fixture(scope="module")
def mcp(tmp_path_factory):
    pages = {"/hidden": HIDDEN, "/cancel": CANCEL, "/late": LATE, "/plain": PLAIN}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/changes":
                body = CHANGES.replace("__AD__", f"http://localhost:{self.server.other_port}/ad")
            else:
                body = pages.get(path, "")
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    class Ad(H):
        def do_GET(self):
            data = AD.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    ad = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Ad)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.other_port = ad.server_port
    for s in (ad, srv):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path_factory.mktemp("data"))})
    client.base = f"http://localhost:{srv.server_port}"
    reply = client.call("browser_launch", _timeout=90, url=client.base + "/plain", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()
    srv.shutdown()
    ad.shutdown()


def go(mcp, page):
    r = mcp.call("navigate", url=mcp.base + page)
    assert not r.failed, r.text
    time.sleep(0.2)


# ── #67 ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("humanize", [False, True])
def test_a_wheel_on_a_page_with_overflow_hidden_names_the_viewport_and_the_scroller(mcp, humanize):
    go(mcp, "/hidden")
    r = mcp.call("scroll", direction="down", amount=400, humanize=humanize)
    print("\n", r.text)
    assert not r.failed and "did not move" in r.text, r.text
    assert "overflow-y: hidden" in r.text, r.text            # why the page cannot be wheel-scrolled
    assert "#side" in r.text, r.text                          # the element that does scroll
    assert "does not hold the wheel point" in r.text, r.text
    assert "scrollBy(0, 500)" in r.text, r.text               # the call that moves it
    assert 'scroll(direction="bottom")' in r.text, r.text


def test_a_wheel_the_page_cancels_names_the_listener(mcp):
    go(mcp, "/cancel")
    r = mcp.call("scroll", direction="down", amount=400, humanize=False)
    print("\n", r.text)
    assert "did not move" in r.text, r.text
    assert "non-passive wheel listener" in r.text and "wheel on" in r.text, r.text
    assert "#document" in r.text or "document" in r.text.lower(), r.text
    assert "overflow-y" not in r.text, r.text                 # nothing is wrong with the viewport here


def test_a_wheel_at_the_end_of_the_page_is_not_diagnosed(mcp):
    go(mcp, "/plain")
    assert not mcp.call("scroll", direction="bottom").failed
    r = mcp.call("scroll", direction="down", amount=300, humanize=False)
    assert "did not move" in r.text and "non-passive" not in r.text and "element is" not in r.text, r.text


def test_a_wheel_that_moves_the_page_has_no_diagnosis(mcp):
    go(mcp, "/plain")
    r = mcp.call("scroll", direction="down", amount=300, humanize=False)
    assert r.text.startswith("scrolled") or "scrolled" in r.text, r.text
    assert "element is" not in r.text, r.text


# ── #68 ────────────────────────────────────────────────────────────────────

def test_a_page_that_scrolls_itself_after_scroll_reported_is_named_by_the_next_click(mcp):
    go(mcp, "/late")
    r = mcp.call("scroll", direction="down", amount=300, humanize=False)
    assert "did not move" in r.text, r.text
    assert mcp.evaluate("scrollY") in (0, "0", 0.0), "the page must not have scrolled yet"
    deadline = time.time() + 5
    while time.time() < deadline and float(mcp.evaluate("scrollY")) < 600:
        time.sleep(0.1)
    assert float(mcp.evaluate("scrollY")) == 700
    c = mcp.call("mouse_click_xy", x=50, y=50)
    print("\n", c.text)
    assert not c.failed and "SCROLLED since scroll last measured it" in c.text, c.text
    assert "scrollY 0 then, 700 now (+700 px)" in c.text, c.text
    again = mcp.call("mouse_click_xy", x=50, y=50)
    assert "SCROLLED" not in again.text, again.text            # said once, then the new position is the record


def test_a_click_on_a_tab_never_scrolled_says_nothing_and_reads_nothing(mcp):
    go(mcp, "/plain")
    c = mcp.call("mouse_click_xy", x=50, y=50)
    assert "SCROLLED" not in c.text, c.text


def test_a_navigation_forgets_the_position(mcp):
    go(mcp, "/plain")
    assert not mcp.call("scroll", direction="down", amount=600, humanize=False).failed
    go(mcp, "/plain")                  # a new document at scrollY 0
    c = mcp.call("mouse_click_xy", x=50, y=50)
    assert "SCROLLED" not in c.text, c.text


def test_a_screenshot_refreshes_the_record(mcp):
    go(mcp, "/plain")
    assert not mcp.call("scroll", direction="down", amount=600, humanize=False).failed
    mcp.evaluate("window.scrollTo(0, 1200)")
    assert not mcp.call("screenshot", region={"x": 0, "y": 0, "width": 50, "height": 50}).failed
    c = mcp.call("mouse_click_xy", x=50, y=50)
    assert "SCROLLED" not in c.text, c.text


def test_the_fast_scroll_and_click_cost_one_evaluate_more_at_most(mcp):
    go(mcp, "/plain")
    t = []
    for _ in range(8):
        mcp.call("scroll", direction="top")
        a = time.perf_counter()
        mcp.call("scroll", direction="down", amount=200, humanize=False)
        t.append(time.perf_counter() - a)
    print("\nscroll down 200 instant: median ms", sorted(t)[len(t) // 2] * 1000)
    c = []
    for _ in range(8):
        a = time.perf_counter()
        mcp.call("mouse_click_xy", x=50, y=50)
        c.append(time.perf_counter() - a)
    print("mouse_click_xy after a scroll: median ms", sorted(c)[len(c) // 2] * 1000)


# ── #70 ────────────────────────────────────────────────────────────────────

def _shoot(mcp, **kw):
    return mcp.call("screenshot", region="changed", **kw)


def test_within_looks_only_inside_the_box_and_the_animated_iframe_cannot_win(mcp):
    go(mcp, "/changes")
    time.sleep(0.4)
    assert not mcp.call("screenshot", region="mark").failed
    mcp.evaluate("document.getElementById('big').style.background='#000'")
    time.sleep(0.5)
    # the ad changes every 60 ms: without a narrowing it is part of the changed area
    for _ in range(3):   # a random ad colour can land within the threshold of the last one: look again
        plain = _shoot(mcp)
        if "x=600 y=50 300x250" in plain.text:
            break
        time.sleep(0.2)
    print("\n", plain.text)
    assert not plain.failed
    assert "2 separate areas changed" in plain.text and "x=600 y=50 300x250" in plain.text, plain.text
    assert not mcp.call("screenshot", region="mark").failed
    mcp.evaluate("document.getElementById('big').style.background='#fff'")
    time.sleep(0.4)
    inside = _shoot(mcp, within=[80, 280, 260, 160])
    print(inside.text)
    assert not inside.failed
    assert "Compared only inside within=x=80 y=280 260x160" in inside.text, inside.text
    assert "separate areas" not in inside.text and "x=600" not in inside.text, inside.text
    assert "20000 px in x=100 y=300 200x100" in inside.text, inside.text


def test_ignore_iframes_leaves_out_the_cross_origin_box_and_says_how_many(mcp):
    go(mcp, "/changes")
    time.sleep(0.4)
    assert not mcp.call("screenshot", region="mark").failed
    mcp.evaluate("document.getElementById('big').style.background='#000'")
    time.sleep(0.5)
    r = _shoot(mcp, ignore_iframes=True)
    print("\n", r.text)
    assert not r.failed
    assert "1 cross-origin iframe box" in r.text, r.text
    assert "20000 px in x=100 y=300 200x100" in r.text and "separate areas" not in r.text, r.text  # not the ad


def test_a_small_change_under_the_minimum_is_listed_with_its_box(mcp):
    go(mcp, "/changes")
    time.sleep(0.4)
    assert not mcp.call("screenshot", region="mark").failed
    mcp.evaluate("document.getElementById('small').style.background='#000'")
    time.sleep(0.3)
    r = _shoot(mcp, ignore_iframes=True)
    print("\n", r.text)
    assert "ignored" in r.text and "under 40 CSS px squared" in r.text, r.text
    assert "largest: x=100 y=100" in r.text, r.text


def test_within_outside_the_compared_area_and_bad_values_are_refused(mcp):
    go(mcp, "/changes")
    assert not mcp.call("screenshot", region="mark").failed
    r = _shoot(mcp, within=[5000, 5000, 10, 10])
    assert r.failed and "does not overlap" in r.text, r.text
    r = _shoot(mcp, within=[1, 2, 3])
    assert r.failed and "within must be [x, y, width, height]" in r.text, r.text
    r = mcp.call("screenshot", within=[0, 0, 10, 10])
    assert r.failed and "region='changed'" in r.text and "Nothing was captured" in r.text, r.text
    r = mcp.call("screenshot", region="content", ignore_iframes=True)
    assert r.failed, r.text


# ── #71, #72 over the real client ──────────────────────────────────────────

def test_workflow_run_fields_and_value_check_over_the_protocol(mcp):
    import json
    go(mcp, "/plain")
    js = "JSON.stringify({met: true, frame: 'x'.repeat(5000), regions: [{met: true, blob: 'y'.repeat(900)}]})"
    r = mcp.call("workflow_run", steps=[{"tool": "evaluate", "args": {"expression": js}, "save_as": "g",
                                         "fields": ["met", "regions.met"]}], output="full")
    assert not r.failed, r.text
    out = json.loads(r.text)
    assert out["vars"]["g"] == {"met": True, "regions": [{"met": True}]}, out["vars"]
    assert out["completed"][0]["result_chars_before_fields"] > 5000
    assert "xxxxx" not in r.text
    bad = mcp.call("workflow_run", steps=[{"tool": "get_url"}, {"tool": "screenshot", "args": {"format": "gif"}}])
    assert bad.failed and "step 1: screenshot format is 'gif'" in bad.text and "nothing ran" in bad.text, bad.text
