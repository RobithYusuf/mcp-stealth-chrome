"""BOT-2: the window reaches its saved place before the first page loads.

The first document of a headed launch read outer 1280x800, screen 1728x1117, colorDepth 30; a
reload read 1100x890, 2560x1440, 24, because the saved window state (on a second display) was
applied after the first navigation. Unit tests run always (fake screens, fake tab). The Chrome
tests need MCP_E2E=1: headless, ephemeral profile, loopback, the saved-state folder in tmp_path.
"""
import asyncio
import json
import os
import pathlib
import subprocess
import threading
import time
import http.server
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import server

MAIN = {"left": 0, "top": 25, "width": 1728, "height": 1092}
SECOND = {"left": 1728, "top": 0, "width": 2560, "height": 1400}
BOTH = [MAIN, SECOND]


def _fit(left, top, width=1000, height=700, screens=BOTH):
    return server._fit_to_screens({"left": left, "top": top, "width": width, "height": height}, screens)


def test_a_window_fully_on_one_display_stays():
    rect, why = _fit(100, 100)
    assert why is None and (rect["left"], rect["top"]) == (100, 100)
    rect, why = _fit(1800, 50)  # fully on the second display
    assert why is None and rect["left"] == 1800


def test_a_window_across_two_displays_is_moved_onto_the_one_it_overlaps_most():
    # 1300..2300 wide: 428 on the main display, 572 on the second.
    rect, why = _fit(1300, 100)
    assert (rect["left"], rect["top"]) == (1728, 100), rect
    assert "more than one display" in why and "fully on one display" in why
    # More on the main display: it goes there.
    rect, why = _fit(900, 100)
    assert rect["left"] == 1728 - 1000 and why, rect
    assert rect["width"] == 1000 and rect["height"] == 700, "the size was asked for and is kept"


def test_a_window_on_no_display_is_moved_onto_one():
    rect, why = _fit(6000, -3000)
    assert why and "no connected display" in why
    inside = [s for s in BOTH if s["left"] <= rect["left"] and rect["left"] + 1000 <= s["left"] + s["width"]
              and s["top"] <= rect["top"] and rect["top"] + 700 <= s["top"] + s["height"]]
    assert inside, rect


def test_a_window_hanging_off_the_top_of_its_display_comes_down():
    rect, why = _fit(100, -200, screens=[MAIN])
    assert rect["top"] == 25 and why


def test_a_window_larger_than_its_display_is_pinned_to_its_corner_not_resized():
    rect, why = _fit(300, 300, width=5000, height=3000, screens=[MAIN])
    assert (rect["left"], rect["top"]) == (0, 25) and rect["width"] == 5000
    assert why


def test_displays_that_cannot_be_read_change_nothing():
    for screens in (None, []):
        rect, why = _fit(6000, -3000, screens=screens)
        assert why is None and rect["left"] == 6000


class _Tab:
    """Answers the Browser.* window commands and records the order of everything it is asked."""

    def __init__(self, events):
        self.events = events
        self.bounds = {"left": 0, "top": 0, "width": 500, "height": 400}
        from nodriver.cdp import target as cdp_target
        self.target = type("T", (), {"target_id": cdp_target.TargetID("T1")})()

    async def send(self, command):
        asked = next(command)
        method = asked["method"]
        self.events.append(method)
        if method == "Browser.setWindowBounds":
            self.bounds.update(asked["params"]["bounds"])
            reply = {}
        elif method == "Browser.getWindowForTarget":
            reply = {"windowId": 7, "bounds": dict(self.bounds)}
        else:
            reply = {"bounds": dict(self.bounds)}
        try:
            command.send(reply)
        except StopIteration as done:
            return done.value

    async def evaluate(self, expression, **_kw):
        self.events.append("evaluate")
        return json.dumps([self.bounds["width"], self.bounds["height"], 2560, 1440, 24, 1])


def _saved(tmp_path, monkeypatch, **over):
    path = tmp_path / "main.json"
    path.write_text(json.dumps({"left": 1300, "top": 100, "width": 1000, "height": 700,
                                "window_state": "normal", **over}))
    monkeypatch.setattr(server, "_window_state_path", lambda _id: path)


def test_restore_applies_the_fitted_position_and_says_so(tmp_path, monkeypatch):
    _saved(tmp_path, monkeypatch)
    tab = _Tab([])
    out = asyncio.run(server._restore_window_bounds("main", tab, screens=BOTH))
    assert out["restored"] and tab.bounds["left"] == 1728, (out, tab.bounds)
    assert "fully on one display" in out["fitted"] and out["reason"] == out["fitted"]


def test_the_window_is_placed_and_read_back_before_the_first_navigation(tmp_path, monkeypatch):
    """Reached through the real _launch_first_page order: placement, then the load."""
    _saved(tmp_path, monkeypatch, left=100, top=100)
    monkeypatch.setattr(server, "_connected_screens", lambda: None)
    events = []
    tab = _Tab(events)
    req = SimpleNamespace(headless=False, window_width=1280, window_height=800)
    plan = SimpleNamespace(merged_extra_args=[], launching=SimpleNamespace(instance_id="main"), place_note="")
    note = asyncio.run(server._launch_place_window(req, plan, tab))
    assert "before the first page loaded" in note and plan.place_note == note
    assert events.index("Browser.setWindowBounds") < events.index("evaluate"), events
    assert "Browser.getWindowBounds" in events


def test_launch_places_the_window_before_it_loads_the_caller_url():
    """The order in _launch_first_page itself: place, then navigate (mutation: swap them)."""
    import inspect
    body = inspect.getsource(server._launch_first_page)
    assert body.index("_launch_place_window(") < body.index("_commit_navigation("), body


# ---- real Chrome, headless ----

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = b"""<!doctype html><title>t</title><script>
const now = () => [outerWidth, outerHeight, screen.width, screen.height, screen.colorDepth];
// Headless Chrome hands a new document 0x0 for its first few ms on any navigation, not only the
// first, when the machine is busy (measured: 5 of 40 launches under load, and later navigations the
// same). So the page keeps its first read and the first read that is not 0x0.
if (!sessionStorage.first) {
  sessionStorage.at_parse = JSON.stringify(now());
  const t0 = performance.now();
  const poll = setInterval(() => {
    const n = now();
    if (n[0] > 0 || performance.now() - t0 > 3000) { clearInterval(poll); sessionStorage.first = JSON.stringify(n); }
  }, 5);
}
</script>"""


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)


@pytest.fixture()
def page_url():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


@e2e
def test_the_first_document_reads_the_window_a_reload_reads(tmp_path, monkeypatch, page_url):
    """New headless Chrome has window bounds, so the order is measurable without a screen: a
    document loaded before the placement reads 1280x800, one loaded after reads 900x640. What the
    document reads in its first milliseconds is Chrome's (0x0 on a busy machine), so the test
    compares the first read that is not 0x0 and says what the launch note claims."""
    from nodriver import Config
    from mcp_stealth_chrome.state import find_chrome_binary

    path = tmp_path / "main.json"
    path.write_text(json.dumps({"left": 60, "top": 80, "width": 900, "height": 640,
                                "window_state": "normal"}))
    monkeypatch.setattr(server, "_window_state_path", lambda _id: path)
    monkeypatch.setattr(server, "_connected_screens", lambda: None)
    profile = tmp_path / "profile"

    async def scenario():
        config = Config(browser_executable_path=find_chrome_binary(), user_data_dir=str(profile),
                        headless=True, browser_args=["--use-mock-keychain", "--window-size=1280,800"])
        browser = await server._start_chrome(config)
        try:
            # headless=False only so the placement step runs; the browser itself is headless.
            req = SimpleNamespace(headless=False, window_width=1280, window_height=800, url=page_url,
                                  profile_mode="normal", testing_mode=False, expect_url=None,
                                  expect_status=None)
            plan = SimpleNamespace(browser=browser, effective_fingerprint={}, merged_extra_args=[],
                                   launching=SimpleNamespace(instance_id="main"), place_note="")
            stop, main, _observed, _doc = await server._launch_first_page(req, plan)
            assert stop is None, stop
            probe = "JSON.stringify([outerWidth, outerHeight, screen.width, screen.height, screen.colorDepth])"
            first = None
            for _ in range(100):  # the page stores it once it has read a window that is not 0x0
                got = await main.evaluate("sessionStorage.first", return_by_value=True)
                if got:
                    first = json.loads(got)
                    break
                await asyncio.sleep(0.1)
            await main.reload()
            await asyncio.sleep(0.3)
            later = json.loads(await main.evaluate(probe, return_by_value=True))
            return first, later, plan.place_note
        finally:
            report = await server._ensure_browser_dead(browser, None)
            assert report["verified"], report

    first, later, note = asyncio.run(scenario())
    assert first == later == [900, 640] + later[2:], (first, later, note)
    assert "before the first page loaded" in note
    assert "what the first document itself reads is not measured" in note, note


@e2e
def test_over_the_protocol_the_first_document_reads_what_a_reload_reads(page_url):
    """A headless browser_launch through a real client: the first document's outer size, screen
    and colour depth equal a reload's, and the result carries no placement note (headless has no
    window to place, and the real window-state folder is not touched)."""
    import sys
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
    from _protocol import SAFE_ARGS, Client

    client = Client()
    try:
        reply = client.call("browser_launch", _timeout=90, url=page_url, headless=True,
                            persistent=False, extra_args=SAFE_ARGS)
        assert not reply.failed, reply.text
        assert "before the first page loaded" not in reply.text
        for _ in range(100):
            got = client.call("evaluate", expression="sessionStorage.first").text
            if got and got not in ("null", "None", "undefined"):
                break
            time.sleep(0.1)
        first = json.loads(got)
        assert not client.call("reload").failed
        later = json.loads(client.call(
            "evaluate", expression="JSON.stringify([outerWidth, outerHeight, screen.width, "
                                   "screen.height, screen.colorDepth])").text)
        assert first == later, (first, later)
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()
