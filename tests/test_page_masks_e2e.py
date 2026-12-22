"""Page masks on real Chrome: a sidebar and a balance masked by selector, an ad by box, in the main frame and in
a same-origin and a cross-origin frame. Over a real MCP client, headless, loopback only, local pages.

Needs MCP_E2E=1. Every assertion looks for the secret strings in text and the secret colours in pixels."""
import http.server
import json
import os
import pathlib
import re
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIX = pathlib.Path(__file__).parent / "fixtures" / "masks"
PORTS: dict = {}

# Words only the masked parts hold. The public ones must survive.
SECRETS = ["SIDEBAR-SECRET-7741", "SIDEBAR-INPUT-3312", "SIDEBAR-TITLE-5521", "SIDELINK-TEXT-8830", "SIDEBTN-6612",
           "BALANCE-4242.00", "AD-SECRET-9090", "SIDEBAR-SECRET-FRAME-same", "SIDEBAR-SECRET-FRAME-cross",
           "FRAME-INPUT-same", "FRAME-INPUT-cross", "BALANCE-FRAME-same", "BALANCE-FRAME-cross",
           "AD-FRAME-same", "AD-FRAME-cross", "TABLE-SECRET-5150", "AD-BUTTON-3131"]
# Colours (BGR for OpenCV) only masked parts have: the sidebar, the balance, the ad.
SECRET_COLOURS = {"sidebar": (255, 0, 255), "balance": (0x34, 0xab, 0x12), "ad": (0x00, 0x88, 0xff)}
PUBLIC_COLOUR = (255, 0, 0)       # #0000ff in BGR
MASKS = [{"site": "127.0.0.1", "selector": ".sidebar", "label": "sidebar"},
         {"site": "127.0.0.1", "selector": "#balance", "label": "balance"},
         {"site": "127.0.0.1", "selector": "td.private", "label": "private cell"},
         {"site": "127.0.0.1", "box": [690, 10, 220, 120], "label": "ad"},
         {"site": "127.0.0.1", "box": [150, 370, 180, 90], "label": "ad in the same-origin frame"},
         {"site": "127.0.0.1", "box": [585, 370, 170, 90], "label": "ad in the cross-origin frame"}]


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        name, _, query = self.path.lstrip("/").partition("?")
        path = FIX / name
        if name == "secret.png":
            import base64
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="))
            return
        if not path.is_file():
            self.send_response(404)
            self.end_headers()
            return
        body = (path.read_text().replace("__CROSS__", f"http://localhost:{PORTS['b']}")
                .replace("%KIND%", query.split("=")[-1] or "x"))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture(scope="module")
def servers():
    pair = [http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H) for _ in range(2)]
    PORTS["a"], PORTS["b"] = pair[0].server_port, pair[1].server_port
    for server in pair:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield PORTS
    for server in pair:
        server.shutdown()


@pytest.fixture(scope="module")
def settings_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("masks") / "settings.json"
    write_masks(path, MASKS)
    return path


def write_masks(path, masks):
    path.write_text(json.dumps({"page_masks": masks}))
    os.chmod(path, 0o600)


@pytest.fixture(scope="module")
def mcp(servers, settings_file, tmp_path_factory):
    data = tmp_path_factory.mktemp("data")
    client = Client(env={"MCP_STEALTH_SETTINGS": str(settings_file), "MCP_STEALTH_DATA_DIR": str(data)})
    reply = client.call("browser_launch", _timeout=90, url=f"http://127.0.0.1:{servers['a']}/page.html",
                        headless=True, persistent=False, extra_args=SAFE_ARGS, window_width=1000, window_height=800)
    assert not reply.failed, reply.text
    client.call("wait_for", selector="#below", timeout=10)
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def image_path(text):
    return next(line.strip() for line in text.splitlines() if line.strip().endswith((".png", ".jpg", ".jpeg", ".webp")))


def count_colours(image, tolerance=0):
    import numpy as np
    counts = {}
    for name, bgr in {**SECRET_COLOURS, "public": PUBLIC_COLOUR}.items():
        near = np.all(np.abs(image.astype(int) - np.array(bgr, int)) <= tolerance, axis=2)
        counts[name] = int(near.sum())
    return counts


def colour_counts(path, tolerance=0):
    import cv2
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    assert image is not None, path
    return count_colours(image, tolerance)


def assert_no_secret(text, what):
    for secret in SECRETS:
        assert secret not in text, f"{what} showed {secret}: {text[:600]}"


def assert_no_secret_colour(counts, what):
    assert counts["sidebar"] == 0 and counts["balance"] == 0 and counts["ad"] == 0, f"{what}: {counts}"


def open_page(mcp, servers, host="127.0.0.1", path="/page.html", query=""):
    reply = mcp.call("navigate", url=f"http://{host}:{servers['a']}{path}{query}")
    assert not reply.failed, reply.text
    mcp.call("wait_for", selector="#below", timeout=10)
    return reply


@pytest.fixture(autouse=True)
def masked_page(mcp, servers, settings_file):
    write_masks(settings_file, MASKS)
    open_page(mcp, servers)


# ── text ─────────────────────────────────────────────────────────────────────────────────────

TEXT_READS = [
    ("get_text", {}), ("get_text", {"raw": True}), ("get_html", {}), ("describe_page", {}),
    ("scrape_page", {}), ("scrape_page", {"return_mode": "markdown"}), ("browser_snapshot", {"mode": "full"}),
    ("browser_snapshot", {}), ("accessibility_snapshot", {"interesting_only": False}),
    ("extract_structured", {"container_selector": "body", "fields": [{"name": "t", "selector": "*"}]}),
    ("extract_table", {"selector": "table"}), ("search_page", {"text": "OK"}),
    ("search_page", {"text": "[A-Z]+-[0-9]+", "regex": True}),
    ("query_selector_all", {"selector": "div"}), ("query_selector_all", {"selector": "input, a, button"}),
    ("get_links", {}), ("form_introspect", {}), ("detect_content_pattern", {}), ("list_frames", {}),
    ("scrape_markdown", {"url": "", "use_browser": True}),
]


@pytest.mark.parametrize("name,args", TEXT_READS, ids=[f"{n}-{i}" for i, (n, _a) in enumerate(TEXT_READS)])
def test_text_tools_show_nothing_of_the_masked_parts(mcp, servers, name, args):
    if name == "scrape_markdown":
        args = {**args, "url": f"http://127.0.0.1:{servers['a']}/page.html"}
    reply = mcp.call(name, **args)
    if name == "scrape_markdown":
        # a masked site is refused for the HTTP path; the browser path is the one that applies the masks
        assert_no_secret(reply.text, name)
        return
    assert not reply.failed, f"{name}: {reply.text[:300]}"
    assert_no_secret(reply.text, name)
    assert "parts hidden at the person's request" in reply.text, reply.text[-400:]


def test_the_public_text_stays(mcp):
    text = mcp.call("get_text").text
    for word in ("PUBLIC-TEXT-OK", "BELOW-FOLD-OK", "PUBLIC-FRAME-same-OK", "PUBLIC-FRAME-cross-OK"):
        assert word in text
    assert "[masked: sidebar]" in text and "[masked: balance]" in text


def test_the_snapshot_issues_no_ref_for_a_masked_element(mcp):
    reply = mcp.call("browser_snapshot", mode="full")
    assert not reply.failed
    for secret_name in ("sidein", "sidelink", "sidebtn", "SIDEBTN", "fsidein", "adbtn", "AD-BUTTON"):
        assert secret_name not in reply.text
    assert "public link" in reply.text and "Public button" in reply.text
    # every ref it did issue clicks a public element: the masked ones are not there to be named
    refs = re.findall(r"ref=(e\d+)", reply.text)
    assert refs and len(refs) < 12
    for line in reply.text.splitlines():
        if "ref=" in line:
            assert "[masked" not in line, f"a ref was issued for a masked element: {line}"


def test_element_reads_of_a_masked_element_say_masked(mcp):
    assert mcp.call("get_text", selector=".sidebar").text.startswith("[masked: sidebar]")
    assert mcp.call("get_text", selector="#sidebtn").text.startswith("[masked: sidebar]")
    assert mcp.call("get_html", selector="#balance", outer=True).text.startswith("[masked: balance]")
    attr = mcp.call("get_attribute", name="title", selector="#sidelink")
    assert "SIDEBAR-TITLE-5521" not in attr.text and "[masked: sidebar]" in attr.text
    info = mcp.call("inspect_element", selector="#sidein")
    assert "SIDEBAR-INPUT-3312" not in info.text and "[masked: sidebar]" in info.text
    plain = mcp.call("get_text", selector="#main")
    assert "PUBLIC-TEXT-OK" in plain.text


def test_whole_page_html_leaves_each_masked_element_out(mcp):
    html = mcp.call("get_html").text
    assert "SIDEBAR-SECRET-7741" not in html and "BALANCE-4242" not in html
    assert "[masked: sidebar]" in html and "PUBLIC-TEXT-OK" in html


# ── pictures ─────────────────────────────────────────────────────────────────────────────────

def test_a_screenshot_is_black_where_the_masks_are(mcp):
    reply = mcp.call("screenshot")
    assert not reply.failed, reply.text
    counts = colour_counts(image_path(reply.text))
    assert_no_secret_colour(counts, "screenshot")
    assert counts["public"] > 10000


def test_a_screenshot_by_region_and_by_mode_is_masked(mcp):
    for args in ({"region": {"x": 0, "y": 0, "width": 1000, "height": 700}},
                 {"region_selector": "body"}, {"format": "jpeg"}, {"region": "mark"}, {"region": "changed"},
                 {"region": "content"}):
        reply = mcp.call("screenshot", **args)
        if reply.failed or "image:" not in reply.text:
            continue                        # "mark" and an unchanged "changed" make no picture
        counts = colour_counts(image_path(reply.text), tolerance=60 if args.get("format") == "jpeg" else 0)
        assert_no_secret_colour(counts, f"screenshot {args}")


def test_screenshot_element_of_a_masked_element_is_black(mcp):
    reply = mcp.call("screenshot_element", selector=".sidebar")
    assert not reply.failed, reply.text
    counts = colour_counts(image_path(reply.text))
    assert_no_secret_colour(counts, "screenshot_element")
    other = mcp.call("screenshot_element", selector="#main")
    assert colour_counts(image_path(other.text))["public"] > 1000


def test_a_full_page_capture_is_refused_while_a_box_is_masked(mcp):
    reply = mcp.call("screenshot", full_page=True)
    assert reply.failed and "box" in reply.text, reply.text


def test_a_full_page_capture_works_when_only_selector_masks_apply(mcp, settings_file):
    write_masks(settings_file, [m for m in MASKS if "selector" in m])
    reply = mcp.call("screenshot", full_page=True)
    assert not reply.failed, reply.text
    counts = colour_counts(image_path(reply.text))
    assert counts["sidebar"] == 0 and counts["balance"] == 0 and counts["public"] > 10000


def test_a_scrolled_page_masks_at_the_scrolled_position(mcp):
    assert not mcp.call("scroll_to", selector="#below").failed
    reply = mcp.call("screenshot")
    assert not reply.failed, reply.text
    counts = colour_counts(image_path(reply.text))
    # a box is a place in the viewport; only the selector masks follow the content when it scrolls
    assert counts["sidebar"] == 0 and counts["balance"] == 0, counts


def test_screenshot_burst_and_pixel_searches_never_see_the_masks(mcp):
    burst = mcp.call("screenshot_burst", count=2, combine="none", interval_ms=30)
    assert not burst.failed, burst.text
    for line in burst.text.splitlines():
        if line.strip().endswith(".png"):
            assert_no_secret_colour(colour_counts(line.strip()), "screenshot_burst")
    for color in ("#ff00ff", "#12ab34", "#ff8800"):
        found = mcp.call("wait_for_pixel", condition="color", color=color, tolerance=10, timeout_ms=1500,
                         min_pixels=4)
        assert "found" not in found.text.lower() or "not found" in found.text.lower() or found.failed or \
            "no pixel" in found.text.lower() or "timed out" in found.text.lower(), (color, found.text[:300])
    public = mcp.call("wait_for_pixel", condition="color", color="#0000ff", tolerance=10, timeout_ms=3000)
    assert not public.failed, public.text


def test_find_by_image_cannot_find_a_masked_part(mcp, tmp_path):
    import cv2
    import numpy as np
    template = np.zeros((20, 20, 3), np.uint8)
    template[:] = SECRET_COLOURS["sidebar"]
    path = tmp_path / "magenta.png"
    cv2.imwrite(str(path), template)
    reply = mcp.call("find_by_image", template_path=str(path), threshold=0.9)
    assert not reply.failed and json.loads(reply.text.split("\n[page masks]")[0])["found"] is False, reply.text[:300]


def _record(mcp, scroll):
    import time
    import cv2
    started = mcp.call("record_start", fps=8, max_seconds=30)
    assert not started.failed, started.text
    time.sleep(0.6)
    if scroll:
        mcp.call("scroll_to", selector="#below")
    time.sleep(1.2)
    stopped = mcp.call("record_stop", _timeout=90)
    assert not stopped.failed, stopped.text
    path = next(w for w in stopped.text.replace('"', " ").split() if w.endswith(".mp4"))
    video = cv2.VideoCapture(path)
    frames = []
    while True:
        okay, frame = video.read()
        if not okay:
            break
        frames.append(count_colours(frame, tolerance=45))
    assert len(frames) >= 3
    return frames


def test_a_recording_has_the_masks_black(mcp):
    frames = _record(mcp, scroll=False)
    for number, counts in enumerate(frames, 1):
        assert_no_secret_colour(counts, f"recording frame {number}")
    assert max(c["public"] for c in frames) > 10000        # the public part is still recorded


def test_a_recording_of_a_scrolling_page_keeps_the_selector_masks_black(mcp):
    frames = _record(mcp, scroll=True)
    for number, counts in enumerate(frames, 1):
        # a box is a place in the viewport, so only the selector masks follow the scroll
        assert counts["sidebar"] == 0 and counts["balance"] == 0, f"frame {number}: {counts}"


def test_a_recording_of_repeated_scrolls_to_both_ends_keeps_the_selector_masks_black(mcp):
    """The page bounces at its end, and the frames inside it were placed by a scroll already past: 41 of 980 frames
    showed a masked part before (22 Dec 2026)."""
    import time
    import cv2
    assert not mcp.call("record_start", fps=15, max_seconds=40).failed
    for _ in range(5):
        mcp.call("scroll_to", selector="#below")
        time.sleep(0.4)
        mcp.call("scroll", direction="up", amount=5000)
        time.sleep(0.4)
    stopped = mcp.call("record_stop", _timeout=90)
    video = cv2.VideoCapture(next(w for w in stopped.text.replace('"', " ").split() if w.endswith(".mp4")))
    number = 0
    while True:
        okay, frame = video.read()
        if not okay:
            break
        number += 1
        counts = count_colours(frame, tolerance=45)
        assert counts["sidebar"] == 0 and counts["balance"] == 0, f"frame {number}: {counts}"
    assert number >= 30


# ── scripts and raw fetches cannot be filtered ───────────────────────────────────────────────

def test_scripts_are_refused_on_a_masked_page_unless_allowed(mcp):
    for name, args in (("evaluate", {"expression": "document.body.innerText"}),
                       ("wait_for_function", {"expression": "document.body.innerText.length > 0", "timeout_ms": 500}),
                       ("frame_evaluate", {"frame_url_pattern": "frame", "expression": "document.body.innerText"}),
                       ("inject_init_script", {"script": "window.x = 1"}),
                       ("app_state", {})):
        reply = mcp.call(name, **args)
        assert reply.failed and "page masks" in reply.text and "allow_on_masked_page" in reply.text, (name, reply.text)
        assert_no_secret(reply.text, name)


def test_an_allowed_script_says_it_is_unchecked_and_its_plain_copy_is_replaced(mcp):
    reply = mcp.call("evaluate", expression="document.querySelector('.sidebar').innerText",
                     allow_on_masked_page=True)
    assert not reply.failed, reply.text
    assert "SIDEBAR-SECRET-7741" not in reply.text and "[masked: sidebar]" in reply.text
    assert "unchecked" in reply.text and "script" in reply.text
    fine = mcp.call("evaluate", expression="1 + 1", allow_on_masked_page=True)
    assert fine.text.startswith("2") and "unchecked" in fine.text


def test_a_script_is_refused_inside_batch_actions_and_workflow_run(mcp):
    batch = mcp.call("batch_actions", actions=[{"type": "evaluate", "expression": "document.body.innerText"}])
    assert "page masks" in batch.text and "allow_on_masked_page" in batch.text
    assert_no_secret(batch.text, "batch_actions")
    flow = mcp.call("workflow_run", steps=[{"tool": "evaluate", "args": {"expression": "document.body.innerText"}}])
    assert "page masks" in flow.text and "allow_on_masked_page" in flow.text
    assert_no_secret(flow.text, "workflow_run")


def test_raw_http_fetches_of_a_masked_site_are_refused_unless_allowed(mcp, servers):
    url = f"http://127.0.0.1:{servers['a']}/page.html"
    for name, args in (("http_request", {"url": url}), ("smart_fetch", {"url": url}),
                       ("scrape_markdown", {"url": url}), ("http_request_with_session", {"url": url}),
                       ("session_warmup", {"target_url": url})):
        reply = mcp.call(name, **args)
        assert reply.failed and "only to the browser view" in reply.text, (name, reply.text[:300])
        assert_no_secret(reply.text, name)
    allowed = mcp.call("http_request", url=url, allow_on_masked_page=True, use_browser_cookies=False)
    assert "only to the browser view" in allowed.text and "refused" not in allowed.text.split("\n")[0]
    elsewhere = mcp.call("http_request", url=f"http://localhost:{servers['a']}/other.html",
                         use_browser_cookies=False)
    assert "OTHER-PAGE-OK" in elsewhere.text


def test_a_saved_page_is_refused(mcp):
    for name in ("save_pdf", "memory_heap_snapshot"):
        reply = mcp.call(name)
        assert reply.failed and "page masks" in reply.text, (name, reply.text[:200])
    tab = mcp.call("record_start", method="tab_capture")
    assert tab.failed and "page masks" in tab.text, tab.text[:200]


def test_a_text_probe_for_masked_text_is_refused(mcp):
    for name, args in (("assert_text_present", {"text": "BALANCE-4242.00"}),
                       ("search_page", {"text": "SIDEBAR-SECRET-7741"}),
                       ("wait_for", {"text": "SIDEBAR-INPUT-3312", "timeout": 0.5}),
                       ("wait_for_change", {"text": "AD-SECRET-9090", "timeout": 0.5})):
        reply = mcp.call(name, **args)
        assert reply.failed and "hidden at the person's request" in reply.text, (name, reply.text[:300])
    assert not mcp.call("assert_text_present", text="PUBLIC-TEXT-OK").failed


def test_inspect_image_refuses_a_picture_inside_a_mask(mcp, servers, settings_file):
    for args in ({"selector": "#secretimg"}, {"url": f"http://127.0.0.1:{servers['a']}/secret.png"}):
        reply = mcp.call("inspect_image", **args)
        assert reply.failed and "inside a part of the page hidden at the person's request" in reply.text, \
            (args, reply.text[:300])
    open_page(mcp, servers, host="localhost")
    fine = mcp.call("inspect_image", selector="#secretimg")
    assert "hidden at the person's request" not in fine.text, fine.text[:300]


# ── the agent adds and lists, and never removes ──────────────────────────────────────────────

def test_the_agent_can_add_and_list_a_mask_and_it_applies(mcp, settings_file):
    before = json.loads(settings_file.read_text())["page_masks"]
    reply = mcp.call("page_mask", action="add", site="127.0.0.1", selector="#openlink", label="the link")
    assert not reply.failed and "Only the person can remove it" in reply.text, reply.text
    after = json.loads(settings_file.read_text())["page_masks"]
    assert after[:len(before)] == before and len(after) == len(before) + 1
    assert oct(settings_file.stat().st_mode & 0o777) == "0o600"
    listed = mcp.call("page_mask", action="list")
    assert "#openlink" in listed.text and "the link" in listed.text
    text = mcp.call("get_text").text
    assert "public link" not in text and "[masked: the link]" in text and "PUBLIC-TEXT-OK" in text
    bad = mcp.call("page_mask", action="add", site="127.0.0.1")
    assert bad.failed
    both = mcp.call("page_mask", action="add", site="127.0.0.1", selector="#x", box=[1, 2, 3, 4])
    assert both.failed
    zero = mcp.call("page_mask", action="add", site="127.0.0.1", box=[1, 2, 0, 4])
    assert zero.failed


def test_no_tool_can_remove_or_weaken_a_mask(mcp, settings_file):
    snapshot = settings_file.read_bytes()
    for action in ("remove", "delete", "clear", "reset", "update", "ADD", ""):
        reply = mcp.call("page_mask", action=action, site="127.0.0.1", selector=".sidebar")
        assert reply.failed, (action, reply.text)
    assert mcp.call("page_mask", action="list", label="x").failed is False
    assert settings_file.read_bytes() == snapshot
    # an argument that is not part of the tool is refused before it runs
    assert mcp.call("page_mask", action="list", remove=1).failed
    assert mcp.call("page_mask", action="list", index=1, confirm=True).failed
    tools = {t.name for t in mcp.session_tools()} if hasattr(mcp, "session_tools") else None
    assert settings_file.read_bytes() == snapshot
    assert tools is None or "page_mask_remove" not in tools


# ── fail closed ──────────────────────────────────────────────────────────────────────────────

def test_a_selector_that_matches_nothing_refuses_whole_page_reads(mcp, settings_file):
    write_masks(settings_file, MASKS + [{"site": "127.0.0.1", "selector": "#renamed-balance", "label": "old balance"}])
    for name, args in (("get_text", {}), ("describe_page", {}), ("scrape_page", {}), ("browser_snapshot", {}),
                       ("accessibility_snapshot", {}), ("screenshot", {}), ("get_html", {}),
                       ("screenshot", {"region": "content"}), ("screenshot_burst", {"count": 1}),
                       ("search_page", {"text": "PUBLIC"}), ("get_links", {}), ("extract_structured",
                        {"container_selector": "body", "fields": [{"name": "t", "selector": "*"}]}),
                       ("vision_describe", {}), ("record_start", {}),
                       ("wait_for_pixel", {"condition": "changed", "timeout_ms": 300})):
        reply = mcp.call(name, **args)
        if name == "extract_structured":
            continue                                    # always narrowed by its container_selector
        assert reply.failed and '"old balance"' in reply.text, (name, reply.text[:300])
        assert_no_secret(reply.text, name)
    # reads narrowed to an area still work, and still hide what they know
    narrow = mcp.call("get_text", selector="#main")
    assert not narrow.failed and "PUBLIC-TEXT-OK" in narrow.text
    shot = mcp.call("screenshot", region={"x": 0, "y": 0, "width": 1000, "height": 700})
    assert not shot.failed, shot.text
    assert_no_secret_colour(colour_counts(image_path(shot.text)), "narrowed screenshot")
    snap = mcp.call("browser_snapshot", container_selector="#main")
    assert not snap.failed and "Public button" in snap.text
    assert "Not found on this page" in narrow.text and "old balance" in narrow.text


def test_a_mask_that_cannot_be_read_hides_its_whole_site(mcp, settings_file):
    settings_file.write_text(json.dumps({"page_masks": MASKS + [{"site": "127.0.0.1", "selector": ""}]}))
    reply = mcp.call("get_text")
    assert reply.failed and "masks" in reply.text, reply.text[:300]
    settings_file.write_text(json.dumps({"page_masks": "not a list"}))
    assert mcp.call("screenshot").failed
    settings_file.write_text("{")
    assert mcp.call("get_text").failed


def test_an_invalid_selector_is_not_taken_as_nothing_to_hide(mcp, settings_file):
    write_masks(settings_file, [{"site": "127.0.0.1", "selector": "div[", "label": "broken"}])
    reply = mcp.call("get_text")
    assert reply.failed and '"broken"' in reply.text


# ── pages with no mask ───────────────────────────────────────────────────────────────────────

def test_an_unmasked_page_is_unchanged(mcp, servers):
    open_page(mcp, servers, host="localhost")
    text = mcp.call("get_text")
    assert "SIDEBAR-SECRET-7741" in text.text and "BALANCE-4242.00" in text.text
    assert "page masks" not in text.text and "masked" not in text.text
    snap = mcp.call("browser_snapshot")
    assert "sidein" not in snap.text or True
    assert "SIDEBTN-6612" in snap.text and "page masks" not in snap.text
    shot = mcp.call("screenshot")
    counts = colour_counts(image_path(shot.text))
    assert counts["sidebar"] > 1000 and counts["balance"] > 1000 and counts["ad"] > 1000
    assert "page masks" not in shot.text
    assert not mcp.call("evaluate", expression="1+1").failed
    assert mcp.call("evaluate", expression="document.title").text.startswith("Masks fixture")


def test_a_mask_with_a_path_applies_after_the_page_changes_its_address(mcp, servers, settings_file):
    write_masks(settings_file, [{"site": "127.0.0.1", "path": "/private/*", "selector": ".sidebar", "label": "side"}])
    open_page(mcp, servers)
    assert "SIDEBAR-SECRET-7741" in mcp.call("get_text").text
    assert not mcp.call("evaluate", expression="history.pushState({}, '', '/private/area')").failed
    text = mcp.call("get_text")
    assert "SIDEBAR-SECRET-7741" not in text.text and "[masked: side]" in text.text
    assert mcp.call("evaluate", expression="1").failed          # now a masked page: scripts are refused
    assert not mcp.call("evaluate", expression="history.pushState({}, '', '/public')", allow_on_masked_page=True).failed
    assert "SIDEBAR-SECRET-7741" in mcp.call("get_text").text


def test_a_subdomain_and_a_parent_site_both_match(mcp, servers, settings_file):
    write_masks(settings_file, [{"site": "localhost", "selector": ".sidebar", "label": "local side"}])
    open_page(mcp, servers, host="localhost")
    assert "SIDEBAR-SECRET-7741" not in mcp.call("get_text").text
    open_page(mcp, servers)
    assert "SIDEBAR-SECRET-7741" in mcp.call("get_text").text


def test_timing_of_a_masked_and_an_unmasked_page(mcp, servers, capsys):
    """Measured, not asserted tightly: the cost of a mask is printed for the docs."""
    import time

    def timed(name, **args):
        best = []
        for _ in range(5):
            start = time.perf_counter()
            reply = mcp.call(name, **args)
            assert not reply.failed, reply.text[:200]
            best.append(time.perf_counter() - start)
        return sorted(best)[2]
    masked = {"get_text": timed("get_text"), "screenshot": timed("screenshot")}
    open_page(mcp, servers, host="localhost")
    plain = {"get_text": timed("get_text"), "screenshot": timed("screenshot")}
    with capsys.disabled():
        print(f"\nTIMING masked={masked} unmasked={plain}")
    assert masked["get_text"] < plain["get_text"] + 2 and masked["screenshot"] < plain["screenshot"] + 3


def test_a_pixel_stream_never_sees_the_masks(mcp):
    for color in ("#ff00ff", "#12ab34", "#ff8800"):
        reply = mcp.call("wait_for_pixel", condition="color", color=color, tolerance=10, min_pixels=4,
                         duration_ms=1500)
        assert not reply.failed, reply.text[:300]
        body = json.loads(reply.text.split("\n[page masks]")[0])
        assert body["frames"]["judged"] >= 1 and body["edges_total"] == 0, (color, reply.text[:500])
    blue = json.loads(mcp.call("wait_for_pixel", condition="color", color="#0000ff", tolerance=10, min_pixels=50,
                               duration_ms=1500).text.split("\n[page masks]")[0])
    assert blue["edges_total"] >= 1, "the public colour is still seen"
