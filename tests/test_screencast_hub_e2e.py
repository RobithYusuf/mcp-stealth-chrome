"""Several looks at one tab at once (#65), frames that carry over from an earlier state (#66, #62), on real Chrome.

Local pages, throwaway profile, headless. Needs MCP_E2E=1.

What Chrome does (measured, 159): two clipped Page.captureScreenshot calls on one tab that overlap leave the tab's
view at the size of one clip (80x80), for good: every screencast frame and capture of that tab after it is that size
until the page navigates. A capture that runs during a screencast makes its frames that size while it runs.
"""
import asyncio
import base64
import concurrent.futures
import http.server
import json
import os
import threading
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

LANES = """<!doctype html><body style="margin:0;background:#222"><script>
window.keys = [];
addEventListener('keydown', e => window.keys.push([e.key, e.isTrusted]));
for (let i = 0; i < 4; i++) { const d = document.createElement('div'); d.id = 'l' + i;
  d.style.cssText = 'position:absolute;top:50px;width:80px;height:80px;background:#333;left:' + (i * 100) + 'px';
  document.body.appendChild(d); }
window.light = (i) => { document.getElementById('l' + i).style.background = '#ff0000'; };
window.dark = () => { for (let i = 0; i < 4; i++) document.getElementById('l' + i).style.background = '#333'; };
</script></body>"""
WHITE = "<!doctype html><body style='margin:0;background:#fff'></body>"
ASPHALT = "<!doctype html><body style='margin:0;background:#3a3a3a'><div style='position:absolute;left:40px;top:40px;width:50px;height:50px;background:#f00'></div></body>"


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
    srv.pages = {"/lanes": LANES, "/white": WHITE, "/asphalt": ASPHALT}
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


def tool(name):
    from mcp_stealth_chrome.server import mcp
    return mcp._tool_manager._tools[name].fn


def run(lp, name, *args, **kwargs):
    return lp.run_until_complete(tool(name)(*args, **kwargs))


def js(lp, expression):
    return run(lp, "evaluate", expression)


def jsonout(out):
    assert not out.startswith("Error"), out
    return json.loads(out)


@pytest.fixture(scope="module")
def shots(tmp_path_factory):
    from mcp_stealth_chrome import image_output
    from mcp_stealth_chrome.tools import page as tools_page
    from mcp_stealth_chrome.tools import visual as tools_visual
    folder = tmp_path_factory.mktemp("shots")
    mp = pytest.MonkeyPatch()
    for module in (tools_visual, tools_page, image_output):
        mp.setattr(module, "SCREENSHOT_DIR", folder)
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
    def open_(path):
        out = run(loop, "navigate", f"http://localhost:{server.server_port}{path}", auto_verify=False, focus=False)
        assert out.startswith("Navigated"), out
        time.sleep(0.2)
    yield open_


def _lane_wait(i, **extra):
    return tool("wait_for_pixel")(condition="color", color="#ff0000", min_pixels=500, timeout_ms=6000,
                                  region={"x": i * 100, "y": 50, "width": 80, "height": 80}, **extra)


def _view_size_is_right(loop):
    """A fresh screencast of the tab sends frames of the viewport's size, and the first look uses it."""
    inner = json.loads(js(loop, "JSON.stringify([innerWidth, innerHeight])"))
    r = jsonout(run(loop, "wait_for_pixel", None, "changed", timeout_ms=300, on_timeout="result", source="screencast"))
    assert r["source"] == "screencast" and r["region"]["w"] == inner[0] and r["region"]["h"] == inner[1], r
    return r


# #65 ----------------------------------------------------------------------------------------------

def test_four_waits_on_one_tab_share_one_screencast_and_leave_the_tab_healthy(loop, page):
    from mcp_stealth_chrome import visual
    page("/lanes")

    async def go():
        async def trigger():
            await asyncio.sleep(0.6)
            await tool("evaluate")("for (const i of [0, 1, 2, 3]) light(i)")
        got = await asyncio.gather(trigger(), *[_lane_wait(i, then_key="abcd"[i]) for i in range(4)])
        return got[1:]
    outs = loop.run_until_complete(go())
    rs = [jsonout(o) for o in outs]
    assert all(r["met"] and r["source"] == "screencast" for r in rs), rs
    assert all(not r.get("dropped_frames") for r in rs), rs        # no capture ran: no frame of the wrong size
    assert [r["pressed"]["sent"] for r in rs] == [True] * 4, rs
    time.sleep(0.2)
    keys = json.loads(js(loop, "JSON.stringify(window.keys)"))
    assert sorted(k[0] for k in keys) == list("abcd") and all(k[1] for k in keys), keys
    assert visual._HUBS == {} and visual._OPEN == set()            # the last one out stopped it
    _view_size_is_right(loop)                                      # and the tab was not left at a clip's size
    assert js(loop, "1 + 1") == "2"


def test_waits_that_start_and_end_at_different_times_keep_the_screencast_until_the_last_leaves(loop, page):
    from mcp_stealth_chrome import visual
    page("/lanes")

    async def go():
        short = asyncio.ensure_future(tool("wait_for_pixel")(
            condition="color", color="#00ff00", min_pixels=10, timeout_ms=500, on_timeout="result",
            region={"x": 0, "y": 0, "width": 50, "height": 50}))
        await asyncio.sleep(0.15)
        long = asyncio.ensure_future(_lane_wait(1))
        await asyncio.sleep(0.6)             # the short one is over; the long one still holds the screencast
        held = len(visual._HUBS)
        await tool("evaluate")("light(1)")
        return held, await short, await long
    held, short, long = loop.run_until_complete(go())
    assert held == 1, "the screencast stopped while a wait was still using it"
    assert json.loads(short)["timed_out"] and jsonout(long)["met"], (short, long)
    assert visual._HUBS == {}


def test_a_look_that_needs_a_capture_while_waits_run_does_not_leave_the_view_wrong(loop, page):
    page("/lanes")

    async def go():
        waits = [asyncio.ensure_future(_lane_wait(i)) for i in range(3)]
        await asyncio.sleep(0.3)
        shots = [tool("screenshot")(region={"x": i * 100, "y": 50, "width": 80, "height": 80}) for i in range(3)]
        burst = tool("screenshot_burst")(count=3, interval_ms=50, combine="none", source="capture")
        await asyncio.gather(*shots, burst)
        await tool("evaluate")("for (const i of [0, 1, 2]) light(i)")
        return await asyncio.gather(*waits)
    outs = loop.run_until_complete(go())
    assert all(jsonout(o)["met"] for o in outs), outs
    _view_size_is_right(loop)


def test_clipped_captures_of_one_tab_do_not_overlap(loop, page):
    """The cause: Chrome leaves a tab at one clip's size when two clipped captures overlap."""
    from mcp_stealth_chrome.state import BrowserState
    from nodriver import cdp
    page("/lanes")
    tab = BrowserState.active_tab()

    async def cap(i):
        for _ in range(5):
            await tab.send(cdp.page.capture_screenshot(
                format_="png", clip=cdp.page.Viewport(x=i * 100, y=50, width=80, height=80, scale=1),
                capture_beyond_viewport=True))
    loop.run_until_complete(asyncio.gather(*[cap(i) for i in range(3)]))
    _view_size_is_right(loop)


def test_a_capture_given_up_on_does_not_shift_the_view(loop, page):
    """Chrome goes on with a capture whose caller is gone. The next one overlapped it, and every later picture of the
    tab was off by the clip's corner, at its normal size: 8 of 8 tries before the lock waited for Chrome's answer."""
    import cv2
    import numpy as np
    from mcp_stealth_chrome.state import BrowserState
    from nodriver import cdp
    page("/lanes")
    tab = BrowserState.active_tab()

    def picture():
        data = loop.run_until_complete(tab.send(cdp.page.capture_screenshot(format_="png")))
        return cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), 1).astype(int)

    def clipped():
        return tab.send(cdp.page.capture_screenshot(
            format_="png", clip=cdp.page.Viewport(x=100, y=50, width=452, height=452, scale=1),
            capture_beyond_viewport=True))
    mark = ("(() => { const d = document.createElement('div'); d.style = 'position:fixed;left:200px;top:150px;width:40px;"
            "height:40px;background:#f0f;z-index:2147483647'; document.body.append(d); return 'ok'; })()")
    assert "ok" in run(loop, "evaluate", mark)

    async def give_up():
        for wait in (0.004, 0.008, 0.012, 0.02):
            task = asyncio.ensure_future(clipped())
            await asyncio.sleep(wait)
            task.cancel()
            await clipped()
    loop.run_until_complete(give_up())
    ys, xs = np.nonzero(np.abs(picture() - np.array([255, 0, 255])).sum(2) < 30)
    assert len(xs) and (xs.min(), ys.min()) == (200, 150), (xs.min() if len(xs) else None, ys.min() if len(ys) else None)


def test_a_stuck_view_is_said_and_the_next_navigation_clears_it(loop, page, monkeypatch):
    """Put the tab in the state two overlapping captures leave it in, and see what each tool says."""
    from mcp_stealth_chrome import patches
    from mcp_stealth_chrome.state import BrowserState
    from nodriver import cdp
    page("/lanes")
    tab = BrowserState.active_tab()

    class _NoLock:
        async def acquire(self):
            return True

        def release(self):
            return None
    monkeypatch.setattr(patches, "capture_lock", lambda conn: _NoLock())

    async def cap(i):
        for _ in range(6):
            await tab.send(cdp.page.capture_screenshot(
                format_="png", clip=cdp.page.Viewport(x=i * 100, y=50, width=80, height=80, scale=1),
                capture_beyond_viewport=True))
    loop.run_until_complete(asyncio.gather(*[cap(i) for i in range(3)]))
    monkeypatch.undo()
    r = jsonout(run(loop, "wait_for_pixel", None, "changed", timeout_ms=300, on_timeout="result"))
    stuck = r["source"] == "capture" and any("stuck" in n or "another size" in n for n in r["notes"])
    if r["source"] == "screencast":      # Chrome did not leave the view stuck this time: nothing to check
        pytest.skip("Chrome did not leave the view at a clip's size on this run")
    assert stuck, r
    assert "navigating the tab resets it" in " ".join(r["notes"]), r
    page("/lanes")                       # a navigation resets it
    _view_size_is_right(loop)


# #66 and #62 --------------------------------------------------------------------------------------

def test_a_launch_close_launch_carries_no_frame_or_screencast_over(loop, server):
    from mcp_stealth_chrome import visual
    base = f"http://localhost:{server.server_port}"

    def launch():
        out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
        assert not out.startswith("Error"), out
        assert run(loop, "navigate", base + "/white", auto_verify=False, focus=False).startswith("Navigated")
    launch()
    held = jsonout(run(loop, "wait_for_pixel", None, "color", "#ffffff", min_pixels=1000, timeout_ms=3000))
    assert held["pixels"] > 100000 and held["source"] == "screencast", held
    # a source that never gave its screencast back, as a task killed by the close would leave it
    from mcp_stealth_chrome.state import BrowserState
    tab = BrowserState.active_tab()
    geo = loop.run_until_complete(visual.geometry(tab))
    leaked = visual.FrameSource(tab, geo, {"x": 0.0, "y": 0.0, "w": 100.0, "h": 100.0}, "screencast")
    loop.run_until_complete(leaked.open())
    assert visual._HUBS and visual._OPEN
    run(loop, "browser_close")
    assert visual._HUBS == {} and visual._OPEN == set(), "the screencast of the closed browser was remembered"
    launch()
    assert run(loop, "navigate", base + "/asphalt", auto_verify=False, focus=False).startswith("Navigated")
    time.sleep(0.2)
    # the white of the first browser must not answer a question about the second one's page
    white = jsonout(run(loop, "wait_for_pixel", None, "color", "#ffffff", min_pixels=1000, timeout_ms=600, on_timeout="result"))
    assert white["timed_out"] and white["most_seen"] < 100, white
    red = jsonout(run(loop, "wait_for_pixel", None, "color", "#ff0000", min_pixels=1000, timeout_ms=3000))
    assert 2000 <= red["pixels"] <= 3000 and red["source"] == "screencast", red       # a 50x50 square
    _view_size_is_right(loop)      # the browser is left running for the next test; the module fixture closes it


def test_a_flat_white_page_is_not_mistaken_for_a_blank_screencast(loop, page):
    page("/white")
    r = jsonout(run(loop, "wait_for_pixel", None, "color", "#ffffff", min_pixels=1000, timeout_ms=3000))
    assert r["source"] == "screencast", r      # the capture is flat too, so the screencast is believed


# the same, over a real client ------------------------------------------------------------------

def test_four_waits_at_once_over_a_real_client_keep_the_browser(server):
    from _protocol import SAFE_ARGS, Client
    client = Client()
    try:
        url = f"http://localhost:{server.server_port}/lanes"
        reply = client.call("browser_launch", _timeout=90, url=url, headless=True, persistent=False, extra_args=SAFE_ARGS)
        assert not reply.failed, reply.text

        def lane(i):
            return client.call("wait_for_pixel", _timeout=40, condition="color", color="#ff0000", min_pixels=500,
                               timeout_ms=15000, region={"x": i * 100, "y": 50, "width": 80, "height": 80},
                               then_key="abcd"[i])

        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            futures = [pool.submit(lane, i) for i in range(4)]
            time.sleep(1.5)
            client.evaluate("for (const i of [0, 1, 2, 3]) light(i)")
            replies = [f.result() for f in futures]
        assert all(not r.failed for r in replies), [r.text[:300] for r in replies]
        assert all(r.json()["source"] == "screencast" and r.json()["pressed"]["sent"] for r in replies)
        assert client.evaluate("window.keys.length") == "4"
        assert client.call("server_status").json()["browser_running"] is True
        assert client.evaluate("1 + 1") == "2"
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()
