"""Where a click lands on a transformed element, which events a click sends, and trace_events.

Real headless Chrome, a throwaway profile and data: pages only. Needs MCP_E2E=1.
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


TRANSFORMS = {
    "r45": "rotate(45deg)", "r90": "rotate(90deg)", "r180": "rotate(180deg)",
    "r270": "rotate(270deg)", "scale": "scale(0.5)", "skew": "skewX(20deg)",
    "flipx": "scaleX(-1)", "mixed": "rotate(30deg) scale(0.7, 1.2) skewY(10deg)",
}
TILES = "".join(
    f'<div class="tile" id="{name}" style="left:{40 + (i % 4) * 190}px;top:{40 + (i // 4) * 190}px;'
    f'transform:{tf}">{name}</div>' for i, (name, tf) in enumerate(TRANSFORMS.items()))
NESTED = ('<div id="outer" style="position:absolute;left:100px;top:450px;width:200px;height:200px;'
          'transform:rotate(90deg);background:#ddd"><div class="tile" id="inner" style="left:30px;'
          'top:20px;transform:rotate(45deg);position:absolute">inner</div></div>')
TILE_PAGE = f"""<style>body{{margin:0;height:900px}}
.tile{{position:absolute;width:145px;height:145px;background:#8bc;font:14px sans-serif}}</style>
{TILES}{NESTED}
<script>window.hits=[];
for (const t of document.querySelectorAll('.tile'))
  t.addEventListener('click', e => window.hits.push({{id: t.id, x: e.clientX, y: e.clientY, trusted: e.isTrusted}}));
</script>"""


def visual_centre(lp, ident):
    # The page's own answer: for an affine transform the bounding box centre is the visual centre.
    box = json.loads(js(lp, f"(() => {{ const r = document.getElementById({ident!r}).getBoundingClientRect();"
                            f" return JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]); }})()"))
    return box


@pytest.mark.parametrize("ident", list(TRANSFORMS) + ["inner"])
def test_click_presses_the_visual_centre_under_every_transform(loop, browser, ident):
    open_page(loop, TILE_PAGE)
    cx, cy = visual_centre(loop, ident)
    out = run(loop, "click", selector=f"#{ident}")
    assert "clicked" in out and "NOT clicked" not in out, out
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == [ident], (out, hits)
    assert hits[0]["trusted"] is True
    assert abs(hits[0]["x"] - cx) <= 1 and abs(hits[0]["y"] - cy) <= 1, (hits, cx, cy)


def test_humanized_click_on_a_rotated_tile(loop, browser):
    open_page(loop, TILE_PAGE)
    cx, cy = visual_centre(loop, "r270")
    run(loop, "click", selector="#r270", humanize=True)
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == ["r270"], hits
    # humanize presses a random spot inside the middle of the element, still inside its outline.
    assert abs(hits[0]["x"] - cx) < 60 and abs(hits[0]["y"] - cy) < 60


def test_click_element_offset_follows_the_elements_own_box(loop, browser):
    open_page(loop, TILE_PAGE)
    # rotate(90deg): the element's own top-left corner is on the top-right of its bounding box.
    r = json.loads(js(loop, "JSON.stringify(document.getElementById('r90').getBoundingClientRect())"))
    out = run(loop, "click_element_offset", x_percent=25, y_percent=25, selector="#r90", humanize=False)
    assert "clicked" in out, out
    hits = json.loads(js(loop, "JSON.stringify(window.hits)"))
    assert [h["id"] for h in hits] == ["r90"], (out, hits)
    # 25% along its own top edge and 25% down its own left edge: right of centre, above centre.
    assert abs(hits[0]["x"] - (r["x"] + r["width"] * 0.75)) <= 1.5, (hits, r)
    assert abs(hits[0]["y"] - (r["y"] + r["height"] * 0.25)) <= 1.5, (hits, r)


def test_edge_press_is_said_in_plain_words(loop, browser):
    open_page(loop, TILE_PAGE)
    out = run(loop, "click_element_offset", x_percent=0, y_percent=50, selector="#r45", humanize=False)
    # (0%, 50%) of a diamond is its left corner: on the outline.
    assert "EDGE CLICK" in out, out
    out = run(loop, "click", selector="#r90")
    assert "EDGE CLICK" not in out, out
    # mouse_click_xy at the first pixel of an upright element
    r = json.loads(js(loop, "JSON.stringify(document.getElementById('scale').getBoundingClientRect())"))
    out = run(loop, "mouse_click_xy", x=int(r["x"]) + 1, y=int(r["y"] + r["height"] / 2))
    assert "EDGE CLICK" in out, out
    out = run(loop, "mouse_click_xy", x=int(r["x"] + r["width"] / 2), y=int(r["y"] + r["height"] / 2))
    assert "EDGE CLICK" not in out, out


# What Chrome sends for a person's click, measured in headless Chrome 159 on macOS (17 Dec 2026):
# with the pressed button's bit in `buttons` on the press and 0 on the release. Fields are
# type:button:buttons:isTrusted:pointerType. The right click's contextmenu arrives on the press, as
# Chrome on macOS sends it; auxclick (not click) follows for right and middle.
EXPECTED = {
    "left": ["pointerdown:0:1:true:mouse", "mousedown:0:1:true:", "pointerup:0:0:true:mouse",
             "mouseup:0:0:true:", "click:0:0:true:mouse"],
    "right": ["pointerdown:2:2:true:mouse", "mousedown:2:2:true:", "contextmenu:2:2:true:mouse",
              "pointerup:2:0:true:mouse", "mouseup:2:0:true:", "auxclick:2:0:true:mouse"],
    "middle": ["pointerdown:1:4:true:mouse", "mousedown:1:4:true:", "pointerup:1:0:true:mouse",
               "mouseup:1:0:true:", "auxclick:1:0:true:mouse"],
}
EVENT_PAGE = """<body style="margin:0"><div id=t style="position:absolute;left:100px;top:100px;
width:100px;height:100px;background:#ccc"></div>
<script>window.log=[];
for (const ty of ['pointerdown','mousedown','contextmenu','pointerup','mouseup','click','auxclick'])
  document.addEventListener(ty, e => window.log.push([e.type, e.button, e.buttons, e.isTrusted,
    e.pointerType || ''].join(':')), true);
</script></body>"""


def log_of(lp):
    return json.loads(js(lp, "JSON.stringify(window.log)"))


@pytest.mark.parametrize("button", ["left", "right", "middle"])
@pytest.mark.parametrize("how", ["plain", "no_move", "humanize"])
def test_mouse_click_xy_sends_what_a_person_clicks_send(loop, browser, button, how):
    open_page(loop, EVENT_PAGE)
    kwargs = {"plain": {}, "no_move": {"move_first": False}, "humanize": {"humanize": True}}[how]
    out = run(loop, "mouse_click_xy", x=150, y=150, button=button, **kwargs)
    assert out.startswith("clicked"), out
    assert log_of(loop) == EXPECTED[button], out


def test_click_selector_sends_a_left_click_sequence(loop, browser):
    open_page(loop, EVENT_PAGE)
    run(loop, "click", selector="#t", verify=False)
    assert log_of(loop) == EXPECTED["left"]
    js(loop, "window.log = []")
    run(loop, "click", selector="#t", verify=False, humanize=True)
    assert log_of(loop) == EXPECTED["left"]


def test_the_humanized_press_helper_sends_the_left_sequence(loop, browser):
    from mcp_stealth_chrome.humanize import humanized_mouse_press
    from mcp_stealth_chrome.state import BrowserState
    open_page(loop, EVENT_PAGE)
    loop.run_until_complete(humanized_mouse_press(BrowserState.active_tab(), 150, 150))
    assert log_of(loop) == EXPECTED["left"]


# ── trace_events ──────────────────────────────────────────────────────────

SPY_PAGE = """<body style="margin:0"><div id=t style="position:absolute;left:100px;top:100px;
width:100px;height:100px;background:#ccc"></div>
<script>
window.spy = {added: 0, listeners: 0};
const add = EventTarget.prototype.addEventListener;
EventTarget.prototype.addEventListener = function(...a) { window.spy.added++; return add.apply(this, a); };
const remove = EventTarget.prototype.removeEventListener;
EventTarget.prototype.removeEventListener = function(...a) { window.spy.added--; return remove.apply(this, a); };
document.getElementById('t').addEventListener('click', () => window.spy.clicked = true);
window.spy.added = 0;
</script></body>"""


def window_listener_count(lp):
    from nodriver import cdp
    from mcp_stealth_chrome.state import BrowserState

    async def count():
        tab = BrowserState.active_tab()
        obj = await tab.send(cdp.runtime.evaluate("window"))
        listeners = await tab.send(cdp.dom_debugger.get_event_listeners(obj[0].object_id))
        return len(listeners)
    return lp.run_until_complete(count())


def isolated_listener_count(lp):
    """Listeners on window as the tracer's own (isolated) world sees them."""
    from nodriver import cdp
    from mcp_stealth_chrome import refs
    from mcp_stealth_chrome.state import BrowserState

    async def count():
        tab = BrowserState.active_tab()
        world = await refs._world_context(tab, str(tab.target.target_id), False)
        obj = await tab.send(cdp.runtime.evaluate("window", context_id=world.ctx))
        listeners = await tab.send(cdp.dom_debugger.get_event_listeners(obj[0].object_id))
        return len(listeners)
    return lp.run_until_complete(count())


@pytest.mark.parametrize("button", ["left", "right", "middle"])
def test_trace_events_lists_what_the_page_received(loop, browser, button):
    open_page(loop, EVENT_PAGE)
    out = run(loop, "mouse_click_xy", x=150, y=150, button=button, trace_events=True)
    assert "events the page received during the press" in out, out
    lines = [ln.strip() for ln in out.splitlines() if ln.startswith("  ")]
    got = [f"{ln.split()[0]}:{ln.split('button=')[1].split()[0]}:{ln.split('buttons=')[1].split()[0]}"
           f":{ln.split('isTrusted=')[1].split()[0]}:{ln.split('pointerType=')[1].split()[0].replace('-', '')}"
           for ln in lines]
    assert got == EXPECTED[button], (out, got)
    assert all("target=<div#t>" in ln for ln in lines)
    assert log_of(loop) == EXPECTED[button]


def test_trace_events_on_click_selector(loop, browser):
    open_page(loop, EVENT_PAGE)
    out = run(loop, "click", selector="#t", trace_events=True)
    assert "events the page received during the press" in out and "click button=0" in out, out
    assert "pointerType=mouse" in out and "isTrusted=true" in out, out


def test_trace_listeners_are_invisible_to_the_page_and_removed(loop, browser):
    open_page(loop, SPY_PAGE)
    before = window_listener_count(loop)
    out = run(loop, "mouse_click_xy", x=150, y=150, trace_events=True)
    assert "events the page received" in out, out
    counters = isolated_listener_count(loop)
    # The page's patched addEventListener / removeEventListener were never called by the tracer.
    assert json.loads(js(loop, "JSON.stringify(window.spy)")) == {"added": 0, "listeners": 0, "clicked": True}
    # And nothing is left behind on window (the debugger lists listeners of every world).
    assert window_listener_count(loop) == before
    # In our own world input_reach's 13 counters and self_changes' 8 input listeners stay, one per event type and never
    # a second set; the tracer's are gone.
    assert counters == 13 + 8
    run(loop, "mouse_click_xy", x=150, y=150, trace_events=True)
    assert isolated_listener_count(loop) == counters
    # No new globals in the page's own world.
    assert js(loop, "typeof __mcpTrace") == "undefined"
    out = run(loop, "click", selector="#t", trace_events=True)
    assert "click button=0" in out, out
    assert window_listener_count(loop) == before
    assert json.loads(js(loop, "JSON.stringify(window.spy)"))["added"] == 0
