"""screenshot(region="changed" / "content" / "mark") on real Chrome over a real MCP client.

Local pages the test controls, headless, a throwaway profile, the data folder in a temporary folder.
Needs MCP_E2E=1 (the unit tests at the top do not).
"""
import http.server
import json
import os
import re
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

# A white page: a button, a status box that turns green 40 ms after Verify is clicked, an input whose
# caret blinks, and a hand-made caret (2x18) that blinks every 80 ms.
CAPTCHA = """<!doctype html><title>cap</title><body style="margin:0;background:#fff;height:2400px">
<div id=verify style="position:absolute;left:100px;top:100px;width:120px;height:40px;background:#eee">Verify</div>
<div id=box style="position:absolute;left:600px;top:300px;width:200px;height:100px;background:#ddd">wait</div>
<div id=far style="position:absolute;left:100px;top:600px;width:60px;height:40px;background:#ddd"></div>
<input id=txt style="position:absolute;left:100px;top:200px;width:200px">
<div id=caret style="position:absolute;left:400px;top:200px;width:2px;height:18px;background:#000"></div>
<div id=clock style="position:absolute;left:100px;top:700px;width:3px;height:3px;background:#000"></div>
<script>
verify.onclick = () => setTimeout(() => { box.style.background = '#2a2'; box.textContent = 'ok'; }, 40);
window.both = () => setTimeout(() => { box.style.background = '#2a2'; far.style.background = '#a22'; }, 40);
setInterval(() => { caret.style.visibility = caret.style.visibility === 'hidden' ? 'visible' : 'hidden'; }, 80);
</script></body>"""

# A dark blue box 300x200 at (500, 250) on white, plus 1 px of noise far away.
MARGINS = """<!doctype html><title>m</title><body style="margin:0;background:#fff">
<div style="position:absolute;left:500px;top:250px;width:300px;height:200px;background:#124"></div></body>"""

CONTENT_DARK = """<!doctype html><title>m</title><body style="margin:0;background:#101820">
<div style="position:absolute;left:300px;top:150px;width:400px;height:120px;background:#e8e8e8"></div></body>"""

PLAIN = "<!doctype html><title>p</title><body style='margin:0;background:#fff'>"

TEXT = """<!doctype html><title>t</title><body style="margin:0;background:#fff;font:16px sans-serif">
<h1 style="margin:40px">Heading with some text in it</h1><p style="margin:40px">Some more text that has edges.</p>
<div style="margin:40px;width:300px;height:80px;background:linear-gradient(90deg,#f00,#00f)"></div></body>"""


@pytest.fixture(scope="module")
def mcp(tmp_path_factory):
    pages = {"/cap": CAPTCHA, "/margins": MARGINS, "/dark": CONTENT_DARK, "/plain": PLAIN, "/text": TEXT}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            body = pages.get(self.path.split("?")[0], "").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path_factory.mktemp("data"))})
    client.base = f"http://localhost:{srv.server_port}"
    reply = client.call("browser_launch", _timeout=90, url=client.base + "/cap", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()
    srv.shutdown()


def go(mcp, page):
    r = mcp.call("navigate", url=mcp.base + page)
    assert not r.failed, r.text
    time.sleep(0.2)


def shot(mcp, **kw):
    kw.setdefault("output_mode", "path")
    return mcp.call("screenshot", **kw)


def crop_box(text):
    m = re.search(r"crop x=(-?[\d.]+) y=(-?[\d.]+) ([\d.]+)x([\d.]+)", text)
    assert m, text
    return tuple(float(v) for v in m.groups())


def kept_box(text):
    m = re.search(r"kept x=(-?[\d.]+) y=(-?[\d.]+) ([\d.]+)x([\d.]+)", text)
    assert m, text
    return tuple(float(v) for v in m.groups())


def size_of(text):
    m = re.search(r"image: (\d+)×(\d+) px", text)
    assert m, text
    return int(m.group(1)), int(m.group(2))


def near(a, b, tol=1.5):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def verify_click(mcp):
    r = mcp.call("click", selector="#verify", verify=False)
    assert not r.failed, r.text
    time.sleep(0.4)


# ── no browser ─────────────────────────────────────────────────────────────

def test_groups_ignore_a_caret_and_keep_a_real_change():
    import numpy as np
    from mcp_stealth_chrome import shot_region as sr
    a = np.full((200, 300, 3), 255, np.uint8)
    b = a.copy()
    b[10:28, 50:52] = 0                    # a caret: 2 x 18
    b[100:140, 200:260] = (0, 160, 0)      # a real box
    res = sr.changed_groups(a, b, 1.0, sr.THRESHOLD)
    assert res["box"] == (200, 100, 260, 140), res
    assert res["ignored_groups"] == 1 and res["ignored_pixels"] == 36
    only_caret = a.copy()
    only_caret[10:28, 50:52] = 0
    res = sr.changed_groups(a, only_caret, 1.0, sr.THRESHOLD)
    assert res["box"] is None and res["ignored_groups"] == 1


def test_an_antialiased_caret_is_a_caret_and_a_same_size_flat_box_is_not():
    """At a phone's page scale (0.4 x DPR 3 = 1.2 image px per CSS px) a 2x18 CSS px caret is drawn
    4 px wide and 23 tall, its two edge columns about a fifth covered: 92 changed pixels against a
    limit of 58, though it covers 55. It was a real change one blink in two (measured: 69 of 58)."""
    import numpy as np
    from mcp_stealth_chrome import shot_region as sr
    a = np.full((200, 300, 3), 255, np.uint8)
    caret = a.copy()
    caret[10:33, 50] = 255 - 60
    caret[10:33, 51:53] = 0
    caret[10:33, 53] = 255 - 60
    res = sr.changed_groups(a, caret, 1.2, sr.THRESHOLD)
    assert res["box"] is None and res["ignored_groups"] == 1, res
    assert res["ignored_pixels"] == 92, res
    flat = a.copy()
    flat[10:33, 50:54] = 0                 # the same 4x23 box, every pixel fully changed: 92 of 58 needed
    assert sr.changed_groups(a, flat, 1.2, sr.THRESHOLD)["box"] == (50, 10, 54, 33)


def test_a_fading_scrollbar_is_left_out_and_named_but_a_box_at_the_edge_is_not():
    import numpy as np
    from mcp_stealth_chrome import shot_region as sr
    a = np.full((400, 300, 3), 255, np.uint8)
    b = a.copy()
    b[0:300, 294:299] = 180                # a scrollbar thumb
    b[100:140, 200:260] = 0                # a real change
    res = sr.changed_groups(a, b, 1.0, sr.THRESHOLD)
    assert res["box"] == (200, 100, 260, 140) and res["scrollbars"] == ["right"], res
    edge = a.copy()
    edge[100:200, 200:300] = 0             # a box that reaches the edge
    res = sr.changed_groups(a, edge, 1.0, sr.THRESHOLD)
    assert res["box"] == (200, 100, 300, 200) and res["scrollbars"] == [], res


def test_a_group_of_letters_one_word_apart_is_one_group():
    import numpy as np
    from mcp_stealth_chrome import shot_region as sr
    a = np.full((100, 300, 3), 255, np.uint8)
    b = a.copy()
    for i in range(8):                      # eight 4x10 strokes 6 px apart: each under MIN_AREA alone
        b[40:50, 20 + i * 10:24 + i * 10] = 0
    res = sr.changed_groups(a, b, 1.0, sr.THRESHOLD)
    assert res["box"] == (20, 40, 94, 50) and res["kept_groups"] == 1, res


def test_content_box_trims_any_single_colour_and_refuses_a_page_with_no_margin():
    import numpy as np
    from mcp_stealth_chrome import shot_region as sr
    img = np.full((300, 400, 3), (32, 24, 16), np.uint8)
    img[100:180, 150:300] = (230, 230, 230)
    res = sr.content_box(img)
    assert res["found"] and res["box"] == (150, 100, 300, 180) and res["colour"] == "#101820", res
    img[0:50, :] = (0, 0, 255)             # a banner across the top: the edge is not one colour any more
    img[:, 0:5] = (0, 0, 255)
    img[:, -5:] = (0, 255, 0)
    assert not sr.content_box(img)["found"]
    assert not sr.content_box(np.full((50, 50, 3), 255, np.uint8))["found"]


# ── S1: changed ────────────────────────────────────────────────────────────

@e2e
def test_changed_crops_to_the_box_that_changed_plus_padding(mcp):
    go(mcp, "/cap")
    first = shot(mcp, region="changed")        # no baseline yet: the whole viewport, said so
    assert not first.failed and "no baseline yet" in first.text and "<image>" not in first.text, first.text
    assert size_of(first.text)[0] > 800
    verify_click(mcp)
    r = shot(mcp, region="changed")
    assert not r.failed, r.text
    assert near(crop_box(r.text), (588, 288, 224, 124)), r.text
    assert size_of(r.text) == (224, 124), r.text
    assert "changed since" in r.text and "ago" in r.text and "threshold 24" in r.text
    # the coordinate note gives the offset, so a point in the picture maps to mouse_click_xy
    assert "mouse_click_xy(x=588" in r.text, r.text


@e2e
def test_no_change_answers_in_text_with_no_picture(mcp):
    go(mcp, "/cap")
    shot(mcp)
    r = shot(mcp, region="changed", output_mode="inline_image")
    assert not r.failed and r.kinds == ["text"], (r.kinds, r.text)
    assert r.text.startswith("no change since") and "baseline is unchanged" in r.text, r.text
    assert "shot-" in r.text      # names the baseline


@e2e
def test_a_blinking_caret_alone_is_no_change_and_is_counted(mcp):
    go(mcp, "/cap")
    mcp.call("click", selector="#txt", verify=False)
    shot(mcp)
    seen = []
    for _ in range(6):                         # the page's own caret flips every 80 ms
        time.sleep(0.17)
        r = shot(mcp, region="changed", output_mode="inline_image")
        seen.append(r.text)
        assert r.kinds == ["text"] and r.text.startswith("no change since"), r.text
    assert any("small change" in t for t in seen), seen   # the ignored flips are reported, not hidden


@e2e
def test_two_areas_are_one_box_and_each_is_listed(mcp):
    go(mcp, "/cap")
    shot(mcp)
    mcp.call("evaluate", expression="both()")
    time.sleep(0.4)
    r = shot(mcp, region="changed")
    assert near(crop_box(r.text), (588, 288, 224, 124 + 0)) is False   # one box around both areas, not the first
    x, y, w, h = crop_box(r.text)
    assert x <= 88 and y <= 288 and x + w >= 812 and y + h >= 652, r.text
    assert "2 separate areas changed" in r.text and "x=600 y=300 200x100" in r.text and "x=100 y=600 60x40" in r.text, r.text


@e2e
def test_a_scroll_in_between_says_so_and_returns_the_whole_viewport(mcp):
    go(mcp, "/cap")
    shot(mcp)
    mcp.evaluate("window.scrollTo(0, 120)")
    time.sleep(1.5)     # the overlay scrollbar fades after a scroll; a picture taken before it is gone holds it
    r = shot(mcp, region="changed")
    assert not r.failed and "the page scrolled since the baseline" in r.text and "0,120" in r.text, r.text
    assert size_of(r.text)[0] > 800, r.text
    again = shot(mcp, region="changed")        # the shot above is the new baseline
    assert again.text.startswith("no change since"), again.text
    mcp.evaluate("window.scrollTo(0, 0)")


@e2e
def test_a_viewport_or_dpr_change_is_no_diff_and_says_why(mcp):
    go(mcp, "/cap")
    shot(mcp)
    mcp.call("emulate_device", preset="iphone-15")
    try:
        time.sleep(0.4)
        r = shot(mcp, region="changed")
        assert "the viewport changed since the baseline" in r.text and "devicePixelRatio 1" in r.text, r.text
    finally:
        mcp.call("emulate_device", preset="desktop")
        time.sleep(0.3)


@e2e
def test_changed_at_device_pixel_ratio_3_is_in_css_pixels(mcp):
    go(mcp, "/cap")
    mcp.call("emulate_device", preset="iphone-15")
    try:
        time.sleep(0.4)
        go(mcp, "/cap")
        # The page scale is the same in every run (0.401, layout 980 wide); what varied was the
        # blink of the hand-made caret, 69 anti-aliased pixels against a limit of 58 whenever the
        # baseline and the later shot caught it in different states. The wait below is kept.
        probe = "JSON.stringify([visualViewport.scale, document.getElementById('box').getBoundingClientRect().x])"
        last, deadline = None, time.monotonic() + 5
        while time.monotonic() < deadline:
            now = mcp.evaluate(probe)
            if now == last:
                break
            last = now
            time.sleep(0.25)
        shot(mcp)
        mcp.evaluate("document.getElementById('box').style.background='#2a2'")
        time.sleep(0.3)
        r = shot(mcp, region="changed")
        x, y, w, h = crop_box(r.text)
        # a phone's page scale puts the box on fractions of a CSS pixel: a pixel or two either way
        assert near((x, y, w, h), (588, 288, 224, 124), 3.5), r.text
        iw, ih = size_of(r.text)
        assert abs(iw - 3 * w) <= 2 and abs(ih - 3 * h) <= 2, r.text   # 3 device px per CSS px
        assert "devicePixelRatio 3" in r.text
    finally:
        mcp.call("emulate_device", preset="desktop")
        time.sleep(0.3)


@e2e
def test_changed_with_scale_and_in_jpeg(mcp):
    go(mcp, "/cap")
    shot(mcp)
    verify_click(mcp)
    r = shot(mcp, region="changed", scale=2, filename="two.png")
    assert size_of(r.text) == (448, 248) and "mouse_click_xy(x=588 + image_x × 0.5" in r.text, r.text
    go(mcp, "/cap")
    shot(mcp, format="jpeg", filename="base.jpg")           # a JPEG baseline: noise must not read as change
    r = shot(mcp, region="changed")
    assert r.text.startswith("no change since") and "base.jpg" in r.text, r.text
    verify_click(mcp)
    r = shot(mcp, region="changed", format="jpeg", filename="crop.jpg")
    assert near(crop_box(r.text), (588, 288, 224, 124)), r.text


@e2e
def test_a_jpeg_baseline_of_sharp_text_is_not_a_change_and_a_real_change_still_is(mcp):
    go(mcp, "/text")      # black text on white and a red to blue gradient: JPEG moves these edges by up to 130
    for quality in (None, 60):
        kw = {} if quality is None else {"quality": quality}
        shot(mcp, format="jpeg", filename=f"t{quality}.jpg", **kw)
        r = shot(mcp, region="changed")
        assert r.text.startswith("no change since"), (quality, r.text)
    mcp.evaluate("document.querySelector('h1').textContent = 'Something else entirely, longer'")
    time.sleep(0.3)
    r = shot(mcp, region="changed")
    x, y, w, h = crop_box(r.text)
    assert "changed since" in r.text and y <= 60 and w > 200, r.text


@e2e
def test_changed_compares_only_the_baselines_area_and_says_so(mcp):
    go(mcp, "/cap")
    shot(mcp, region={"x": 80, "y": 80, "width": 200, "height": 100})   # a question area, away from the box
    verify_click(mcp)
    r = shot(mcp, region="changed")
    assert r.text.startswith("no change since") and "Only the baseline's area" in r.text, r.text
    assert "region='mark'" in r.text or 'region=\'mark\'' in r.text


@e2e
def test_mark_records_the_whole_viewport_and_returns_no_picture(mcp):
    go(mcp, "/cap")
    shot(mcp, region={"x": 80, "y": 80, "width": 200, "height": 100})
    m = shot(mcp, region="mark", output_mode="inline_image")
    assert m.kinds == ["text"] and m.text.startswith("baseline set"), (m.kinds, m.text)
    verify_click(mcp)
    r = shot(mcp, region="changed")
    assert near(crop_box(r.text), (588, 288, 224, 124)), r.text


@e2e
def test_burst_last_frame_is_a_baseline(mcp):
    go(mcp, "/cap")
    b = mcp.call("screenshot_burst", count=2, interval_ms=30, combine="lighten", output_mode="path")
    assert not b.failed, b.text
    verify_click(mcp)
    r = shot(mcp, region="changed")
    assert near(crop_box(r.text), (588, 288, 224, 124), 3), r.text
    assert "screenshot_burst" in r.text


@e2e
def test_changed_refuses_what_it_cannot_do(mcp):
    go(mcp, "/cap")
    for kw in ({"region": "nope"}, {"region": "changed", "full_page": True},
               {"region": "content", "region_selector": "#box"}):
        r = shot(mcp, **kw)
        assert r.failed and ("Nothing was captured" in r.text or "region" in r.text), (kw, r.text)
    # a step in workflow_run calls the function itself: its own refusal says what the words are
    w = mcp.call("workflow_run", steps=[{"tool": "screenshot", "args": {"region": "nope"}}], output="full")
    assert "region must be an object" in w.text and "'changed'" in w.text, w.text


@e2e
def test_a_full_page_shot_drops_the_baseline(mcp):
    go(mcp, "/cap")
    shot(mcp)
    shot(mcp, full_page=True)
    r = shot(mcp, region="changed")
    assert "no baseline yet" in r.text, r.text


@e2e
def test_navigating_to_another_page_is_changed_everywhere(mcp):
    go(mcp, "/cap")
    shot(mcp)
    go(mcp, "/margins")
    r = shot(mcp, region="changed")
    x, y, w, h = crop_box(r.text)
    assert x <= 488 and x + w >= 812 and y <= 238 and y + h >= 462, r.text   # the new dark box is inside the one big box


@e2e
def test_workflow_click_then_changed_step(mcp):
    go(mcp, "/cap")
    shot(mcp)
    steps = [{"tool": "click", "args": {"selector": "#verify", "verify": False}},
             {"tool": "wait_for_pixel", "args": {"region": {"x": 600, "y": 300, "width": 200, "height": 100},
                                                 "condition": "changed", "timeout_ms": 3000}},
             {"tool": "screenshot", "args": {"region": "changed", "output_mode": "inline_image"}},
             {"tool": "screenshot", "args": {"region": "changed", "output_mode": "inline_image"}}]
    r = mcp.call("workflow_run", steps=steps, output="full")
    assert not r.failed, r.text
    assert r.kinds == ["text", "image"], r.kinds        # the first changed step has a picture, the second none
    doc = json.loads(r._raw_content[0].text)
    texts = json.dumps(doc)
    assert "no change since" in texts and "changed since" in texts, texts


@e2e
def test_batch_actions_screenshot_step_changed(mcp):
    go(mcp, "/cap")
    shot(mcp)
    acts = [{"type": "click", "selector": "#verify"}, {"type": "wait", "ms": 400},
            {"type": "screenshot", "region": "changed", "output_mode": "inline_image"}]
    r = mcp.call("batch_actions", actions=acts)
    assert not r.failed, r.text
    assert r.kinds == ["text", "image"], (r.kinds, r.text)


# ── S2: content ────────────────────────────────────────────────────────────

@e2e
def test_content_trims_white_margins(mcp):
    go(mcp, "/margins")
    r = shot(mcp, region="content")
    assert not r.failed, r.text
    assert near(kept_box(r.text), (492, 242, 316, 216)), r.text
    assert size_of(r.text) == (316, 216), r.text
    assert "margin colour #ffffff" in r.text and "mouse_click_xy(x=492" in r.text, r.text


@e2e
def test_content_trims_a_dark_margin_and_works_with_scale_and_inline(mcp):
    go(mcp, "/dark")
    r = shot(mcp, region="content", scale=2, output_mode="inline_image")
    assert r.kinds == ["text", "image"], r.kinds
    assert near(kept_box(r.text), (292, 142, 416, 136)), r.text
    assert size_of(r.text) == (832, 272), r.text
    assert "margin colour #101820" in r.text


@e2e
def test_content_on_a_blank_page_says_nothing_was_trimmed(mcp):
    go(mcp, "/plain")
    r = shot(mcp, region="content")
    assert not r.failed and "nothing was trimmed" in r.text and "one colour" in r.text, r.text
    assert size_of(r.text)[0] > 800


@e2e
def test_content_does_not_cut_a_page_that_fills_the_viewport(mcp):
    go(mcp, "/text")
    r = shot(mcp, region="content")
    assert not r.failed, r.text
    x, y, w, h = kept_box(r.text) if "kept x=" in r.text else (0, 0, 0, 0)
    # the text page is white with content at 40 px: the crop keeps all the text and the gradient
    assert x <= 32 and y <= 40 and w > 300 and h > 200, r.text


@e2e
def test_content_is_a_baseline_too(mcp):
    go(mcp, "/cap")
    shot(mcp, region="content")
    verify_click(mcp)
    r = shot(mcp, region="changed")
    assert near(crop_box(r.text), (588, 288, 224, 124)), r.text
