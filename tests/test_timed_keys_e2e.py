"""Keys sent by a page condition, a drag begun beside a canvas, and a page that scrolls on after a script.
Local pages, headless, throwaway profile. Needs MCP_E2E=1."""
import asyncio
import json
import os
import time

import pytest

from mcp_stealth_chrome import server as srv
from mcp_stealth_chrome.state import BrowserState

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs MCP_E2E=1 (real Chrome)")

PAGE = """<!doctype html><style>body{margin:0;height:4000px}canvas{position:absolute;left:100px;top:50px}</style>
<div id=side style="position:absolute;left:0;top:0;width:90px;height:400px">menu</div>
<canvas id=c width=300 height=200></canvas><script>
window.log = [];
for (const type of ['keydown', 'keyup'])
  addEventListener(type, e => log.push({type, key: e.key, at: Date.now(), trusted: e.isTrusted}));
</script>"""


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def run(loop, name, *args, **kw):
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp._tool_manager.get_tool(name).fn(*args, **kw), 60))
    return out if isinstance(out, str) else out.content[0].text


@pytest.fixture(scope="module")
def browser(loop):
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield
    run(loop, "browser_close")


@pytest.fixture
def page(loop, browser):
    import base64
    run(loop, "navigate", "data:text/html;base64," + base64.b64encode(PAGE.encode()).decode())
    return lambda js: run(loop, "evaluate", js)


def test_a_key_goes_out_when_the_condition_holds(loop, page):
    page("setTimeout(() => { window.hit = Date.now() }, 400); 1")
    out = json.loads(run(loop, "wait_for_function", "window.hit", timeout_ms=8000, then_key="ArrowLeft"))
    log = json.loads(page("JSON.stringify({log, hit})"))
    assert [(e["type"], e["key"], e["trusted"]) for e in log["log"]] == [
        ("keydown", "ArrowLeft", True), ("keyup", "ArrowLeft", True)]
    assert out["pressed"] == 1 and out["key"] == "ArrowLeft" and log["log"][0]["at"] >= log["hit"]


def test_keys_read_ahead_go_out_at_their_times(loop, page):
    chart = "[{key:'a', in_ms:900}, {key:'b', in_ms:300, hold_ms:400}, {key:'c', in_ms:500}]"
    out = json.loads(run(loop, "wait_for_function", f"(window.t0 = Date.now(), {chart})", press_value=True))
    assert out["pressed"] == 3 and [k["key"] for k in out["keys"]] == ["b", "c", "a"], out
    seen = json.loads(page("JSON.stringify(log.map(e => [e.type, e.key, e.at - t0]))"))
    assert [e[:2] for e in seen] == [["keydown", "b"], ["keydown", "c"], ["keyup", "c"], ["keyup", "b"],
                                     ["keydown", "a"], ["keyup", "a"]], seen
    for (kind, key, at) in seen:
        due = {"b": 300, "c": 500, "a": 900}[key]
        late = next(k["late_ms"] for k in out["keys"] if k["key"] == key)
        if kind == "keydown":
            assert due - 5 <= at <= due + late + 150, (key, at, late)


def test_nothing_is_pressed_when_it_never_holds_or_the_plan_is_wrong(loop, page):
    began = time.monotonic()
    out = run(loop, "wait_for_function", "false", timeout_ms=600, then_key="x")
    assert out.startswith("Error") and "timed out after 600ms; no key was sent" in out and time.monotonic() - began < 8
    out = run(loop, "wait_for_function", "[{key:'a'},{key:'nokey'}]", press_value=True)
    assert out.startswith("Error") and "No key was sent" in out, out
    out = run(loop, "wait_for_function", "nope.x", then_key="x")
    assert out.startswith("Error") and "threw" in out, out
    assert page("log.length") == "0"


def test_a_drag_begun_beside_the_canvas_says_where_the_canvas_is(loop, page):
    out = run(loop, "mouse_drag_path", [[50, 100], [60, 150]])
    assert "BEGAN OUTSIDE the page's canvas" in out and "<div#side>" in out and "x 100 to 400, y 50 to 250" in out, out
    out = run(loop, "mouse_drag_path", [[150, 100], [260, 150]])
    assert "BEGAN OUTSIDE" not in out, out


def test_a_drag_that_crosses_the_canvas_says_so_though_the_page_changed(loop, page):
    page("c.onpointermove = () => { c.style.cursor = c.style.cursor ? '' : 'default' }; "
         "side.onpointermove = () => { side.dataset.n = Math.random() }; 1")
    out = run(loop, "mouse_drag_path", [[50, 100], [160, 100], [260, 150]])
    assert "page changed" in out and "BEGAN OUTSIDE the page's canvas" in out and ".." not in out, out
    out = run(loop, "mouse_drag_path", [[50, 100], [60, 150]])      # changed the page and never came near the canvas
    assert "page changed" in out and "BEGAN OUTSIDE" not in out, out


def test_a_long_chart_lists_only_what_went_wrong(loop, page):
    chart = "Array.from({length: 40}, (_, i) => ({key: 'a', in_ms: 200 + i * 20}))"
    out = json.loads(run(loop, "wait_for_function", chart, press_value=True))
    assert out["pressed"] == 40 and len(out["keys"]) <= 20 and "of 40 listed" in out["keys_note"], out
    assert all(k["late_ms"] > 25 for k in out["keys"]) and out["median_late_ms"] >= 0, out
    assert json.loads(page("log.filter(e => e.type === 'keydown').length")) == 40


def test_a_screenshot_alone_is_enough_to_name_a_page_that_scrolled_by_itself(loop, page):
    run(loop, "tab_new", "about:blank")
    try:
        import base64
        run(loop, "navigate", "data:text/html;base64," + base64.b64encode(PAGE.encode()).decode())
        run(loop, "evaluate", "setTimeout(() => window['scr' + 'ollTo'](0, 500), 900); 1")
        run(loop, "screenshot")
        time.sleep(1.2)
        out = run(loop, "mouse_click_xy", 500, 300)
        assert "the page SCROLLED since the last screenshot measured it: scrollY 0 then, 500 now" in out, out
        assert "SCROLLED" not in run(loop, "mouse_click_xy", 500, 300)
    finally:
        run(loop, "tab_close", len(BrowserState.tabs) - 1)
        run(loop, "tab_select", 0)


def test_a_click_after_a_scripted_scroll_that_went_on_says_so_in_a_failures_report(loop, page):
    steps = [{"tool": "evaluate", "args": {"expression": "window.scrollTo(0, 1000); setTimeout(() => scrollTo(0, 820), 150); 1"}},
             {"tool": "sleep", "args": {"seconds": 0.8}},
             {"tool": "mouse_click_xy", "args": {"x": 500, "y": 300}}]
    out = run(loop, "workflow_run", steps, output="failures")
    assert "the page SCROLLED since evaluate measured it" in out, out
    assert BrowserState.browser is not None
