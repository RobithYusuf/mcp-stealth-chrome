"""A picture leaves the page where it was: no resize events and no moved scroll position.

captureBeyondViewport lays the page out in another size for the capture. A page whose height follows the viewport was
shorter for a moment, so its scroll position was clamped (2300 became 2001) and the coordinates in the reply were
wrong when it arrived. Needs MCP_E2E=1."""
import asyncio
import base64
import json
import os
import re

import cv2
import numpy as np
import pytest

from mcp_stealth_chrome import server as srv
from mcp_stealth_chrome.state import BrowserState

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs MCP_E2E=1 (real Chrome)")

# 20 rows of 100 px, each its own colour, then a part twice as high as the viewport.
PAGE = """<!doctype html><meta charset=utf8><style>body{margin:0}.r{height:100px}#tall{height:200vh;background:#09f;overflow:hidden}</style><script>
for (let i = 0; i < 20; i++) document.write(`<div class=r id=r${i} style="background:rgb(${i * 12},${255 - i * 12},90)">row ${i}</div>`);
</script><div id=tall><div id=mark style="position:relative;top:320px;width:60px;height:40px;background:#f00"></div></div><script>
window.l = [];
for (const type of ['resize', 'scroll']) addEventListener(type, () => {
  document.documentElement.scrollHeight;       // a page that measures itself on resize, as many do: that is what clamps it
  l.push([type, innerWidth, Math.round(scrollY)]) }, true);
</script>"""


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def run(loop, name, *args, **kw):
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp._tool_manager.get_tool(name).fn(*args, **kw), 60))
    return out if isinstance(out, str) else "\n".join(getattr(c, "text", "") for c in out.content)


@pytest.fixture(scope="module")
def browser(loop, tmp_path_factory):
    from mcp_stealth_chrome import image_output
    from mcp_stealth_chrome.tools import page as page_tools
    folder = tmp_path_factory.mktemp("shots")
    before = page_tools.SCREENSHOT_DIR, image_output.SCREENSHOT_DIR
    page_tools.SCREENSHOT_DIR = image_output.SCREENSHOT_DIR = folder
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield folder
    run(loop, "browser_close")
    page_tools.SCREENSHOT_DIR, image_output.SCREENSHOT_DIR = before


@pytest.fixture
def at(loop, browser):
    run(loop, "navigate", "data:text/html;base64," + base64.b64encode(PAGE.encode()).decode())

    def scrolled(y):
        run(loop, "evaluate", f"window['scr' + 'ollTo'](0, {y}); 1")
        run(loop, "evaluate", "new Promise(r => setTimeout(() => { l.length = 0; r(1) }, 200))")
    return scrolled


def state(loop):
    run(loop, "evaluate", "new Promise(r => setTimeout(r, 200))")
    return json.loads(run(loop, "evaluate", "JSON.stringify([Math.round(scrollY), l])"))


def picture(browser, name):
    return cv2.imread(str(browser / name))


BOX = {"x": 0, "y": 0, "width": 400, "height": 300}


@pytest.mark.parametrize("y", [1130, 2300])
@pytest.mark.parametrize("scale", [1.0, 0.5, 2.0])
def test_a_region_is_the_right_picture_and_the_page_notices_nothing(loop, at, browser, y, scale):
    at(y)
    out = run(loop, "screenshot", filename="r.png", region=BOX, scale=scale, max_dimension=0)
    assert not out.startswith("Error") and state(loop) == [y, []], (out, state(loop))
    img = picture(browser, "r.png")
    assert img.shape[:2] == (int(300 * scale), int(400 * scale)), img.shape
    if y == 1130:       # 30 px into row 11: its colour at the top, row 12's from 70 px on
        assert img[int(60 * scale), -5][::-1].tolist() == [132, 123, 90], img[int(60 * scale), -5]
        assert img[int(80 * scale), -5][::-1].tolist() == [144, 111, 90], img[int(80 * scale), -5]
    else:               # the red mark is at 2320 on the page: 20 px down
        red = np.argwhere((img[:, :, 2] > 200) & (img[:, :, 0] < 60))
        assert abs(red[:, 0].min() - 20 * scale) <= 1 and abs(red[:, 0].max() - 60 * scale) <= 2, red.min(0)


def test_the_other_clipped_pictures_leave_it_alone_too(loop, at, browser):
    at(2300)
    for name, kw in (("screenshot", {"region": "content"}), ("screenshot", {"region": "changed"}),
                     ("screenshot", {"region_selector": "#mark"}), ("screenshot_element", {"selector": "#mark", "scroll_into_view": False}),
                     ("wait_for_pixel", {"region": BOX, "condition": "color", "color": "#ff0000", "source": "capture"}),
                     ("screenshot_burst", {"region": BOX, "count": 3, "source": "capture"})):
        out = run(loop, name, **kw)
        assert not out.startswith("Error"), (name, out)
        assert state(loop) == [2300, []], (name, kw, state(loop), out)


@pytest.mark.parametrize("name,kw", [("screenshot", {"full_page": True}),
                                     ("screenshot_element", {"selector": "#tall", "scroll_into_view": False}),
                                     ("screenshot_element", {"selector": "#r2", "scroll_into_view": False})])
def test_a_picture_larger_than_the_viewport_puts_the_page_back(loop, at, browser, name, kw):
    for y in (1100, 2300, 2300):
        at(y)
        out = run(loop, name, **kw)
        assert not out.startswith("Error") and "MOVED" not in out, out
        assert state(loop)[0] == y, state(loop)


def test_one_that_cannot_be_put_back_is_said(loop, at, browser):
    at(2300)
    run(loop, "evaluate", "onresize = () => { document.getElementById('tall').style.height = '10px' }; 1")
    out = run(loop, "screenshot", full_page=True)
    y = state(loop)[0]
    assert y < 2300 and re.search(rf"the capture MOVED the page: scrollY 2300 before, {y} now", out), (y, out)
    assert BrowserState.browser is not None
