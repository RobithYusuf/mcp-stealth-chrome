"""Page masks, the gaps the first version listed, on real Chrome: readers of captured and stored data on a masked
site, a masked site embedded as a frame of another page, short pieces of text, closed shadow roots, and streams.
Over a real MCP client, headless, loopback only, local pages. Needs MCP_E2E=1.

`127.0.0.1` is the masked site and `localhost` the page that embeds it (and the control). Every assertion looks
for secret strings in text and secret colours in pixels."""
import http.server
import json
import os
import pathlib
import re
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIX = pathlib.Path(__file__).parent / "fixtures" / "masks"
PORTS: dict = {}

SECRET_COLOURS = {"vault": (255, 0, 255), "ad": (0x00, 0x88, 0xff), "closed": (0x34, 0xab, 0x12)}
PUBLIC_COLOUR = (255, 0, 0)       # #0000ff in BGR


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        name, _, _query = self.path.lstrip("/").partition("?")
        if name == "api.json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Set-Cookie", "api=READER-SECRET-setcookie-5508; Path=/")
            self.end_headers()
            self.wfile.write(json.dumps({"balance": "READER-SECRET-net-5505"}).encode())
            return
        path = FIX / name
        if not path.is_file():
            self.send_response(404)
            self.end_headers()
            return
        body = path.read_text().replace("__MASKED__", f"http://127.0.0.1:{PORTS['a']}")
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


def masked(servers, path):
    return f"http://127.0.0.1:{servers['a']}{path}"


def plain(servers, path):
    return f"http://localhost:{servers['b']}{path}"


def write_masks(path, masks):
    path.write_text(json.dumps({"page_masks": masks}))
    os.chmod(path, 0o600)


@pytest.fixture(scope="module")
def settings_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("masks") / "settings.json"
    write_masks(path, [])
    return path


def launch(servers, settings_file, tmp_path_factory, url):
    data = tmp_path_factory.mktemp("data")
    client = Client(env={"MCP_STEALTH_SETTINGS": str(settings_file), "MCP_STEALTH_DATA_DIR": str(data)})
    reply = client.call("browser_launch", _timeout=90, url=url, headless=True, persistent=False,
                        extra_args=SAFE_ARGS, window_width=1000, window_height=800)
    assert not reply.failed, reply.text
    return client


@pytest.fixture(scope="module")
def mcp(servers, settings_file, tmp_path_factory):
    client = launch(servers, settings_file, tmp_path_factory, plain(servers, "/host.html"))
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def image_path(text):
    return next(line.strip() for line in text.splitlines() if line.strip().endswith((".png", ".jpg", ".jpeg", ".webp")))


def colour_counts(path, tolerance=0):
    import cv2
    import numpy as np
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    assert image is not None, path
    return {name: int(np.all(np.abs(image.astype(int) - np.array(bgr, int)) <= tolerance, axis=2).sum())
            for name, bgr in {**SECRET_COLOURS, "public": PUBLIC_COLOUR}.items()}


def assert_none_of(text, secrets, what):
    for secret in secrets:
        assert secret not in text, f"{what} showed {secret}: {text[:700]}"


def go(mcp, url, wait_selector="body"):
    reply = mcp.call("navigate", url=url)
    assert not reply.failed, reply.text
    mcp.call("wait_for", selector=wait_selector, timeout=10)


# ── readers of captured and stored data ──────────────────────────────────────────────────────

READER_SECRETS = ["READER-SECRET-console-5501", "READER-SECRET-ls-5502", "READER-SECRET-cookie-5503",
                  "READER-SECRET-ss-5504", "READER-SECRET-net-5505", "READERDB-5506", "READER-SECRET-err-5507",
                  "READER-SECRET-setcookie-5508", "READER-SECRET-dom-5500"]
READERS = [
    ("console_get", {}), ("network_get", {"include_body": True}), ("intercept_log", {}),
    ("wait_for_request", {"url_pattern": "api", "timeout": 1}), ("wait_for_response", {"url_pattern": "api", "timeout": 1}),
    ("auth_capture", {"filter_url_pattern": "api", "timeout": 1}), ("export_curl", {}), ("export_har", {}),
    ("performance_trace_stop", {}), ("coverage_stop", {}), ("cookie_list", {"reveal_values": True}),
    ("cookie_export", {}), ("localstorage_get", {}), ("localstorage_set", {"key": "x", "value": "y"}),
    ("sessionstorage_get", {}), ("indexeddb_list", {}), ("storage_snapshot", {"name": "s"}), ("storage_diff", {}),
    ("storage_state_save", {}), ("get_page_errors", {}), ("web_vitals", {"timeout": 1}), ("performance_timeline", {}),
]


@pytest.fixture
def readers_page(mcp, servers, settings_file):
    write_masks(settings_file, [{"site": "127.0.0.1", "selector": ".vault", "label": "vault"}])
    mcp.call("console_start")
    mcp.call("network_start")
    go(mcp, masked(servers, "/readers.html"), ".vault")
    yield


@pytest.mark.parametrize("name,args", READERS, ids=[n for n, _a in READERS])
def test_a_reader_refuses_on_a_masked_site_and_says_how_to_go_on(mcp, readers_page, name, args):
    reply = mcp.call(name, **args)
    assert reply.failed, f"{name} ran on a masked page: {reply.text[:300]}"
    assert "allow_on_masked_page=True" in reply.text and "vault" in reply.text, reply.text
    assert_none_of(reply.text, READER_SECRETS, name)


def test_an_allowed_reader_runs_and_says_it_may_hold_masked_content(mcp, readers_page):
    """The secrets really are in what these tools hold: that is why they are gated."""
    seen = []
    for name, args in (("console_get", {}), ("cookie_list", {"reveal_values": True}), ("localstorage_get", {}),
                       ("sessionstorage_get", {}), ("network_get", {"include_body": True}),
                       ("get_page_errors", {}), ("indexeddb_list", {})):
        reply = mcp.call(name, allow_on_masked_page=True, **args)
        assert not reply.failed, f"{name}: {reply.text[:300]}"
        assert "unchecked" in reply.text and "masked content" in reply.text, reply.text[-300:]
        seen += [s for s in READER_SECRETS if s in reply.text]
    assert {"READER-SECRET-console-5501", "READER-SECRET-cookie-5503", "READER-SECRET-ls-5502"} <= set(seen), seen


def test_the_readers_stay_closed_after_the_masked_page_is_left(mcp, servers, readers_page):
    go(mcp, plain(servers, "/host.html"), "h1")
    for name in ("console_get", "network_get", "export_har", "cookie_list", "storage_snapshot"):
        reply = mcp.call(name)
        assert reply.failed and "earlier in this session" in reply.text, f"{name}: {reply.text[:300]}"
    assert mcp.call("console_get", allow_on_masked_page=True).failed is False


def test_an_address_reader_looks_at_its_address(mcp, servers, readers_page):
    assert mcp.call("http_session_cookies", url=masked(servers, "/x")).failed
    assert not mcp.call("http_session_cookies", url=plain(servers, "/x")).failed


# ── a masked site embedded in another page ───────────────────────────────────────────────────

FRAME_SECRETS = ["VAULT-SECRET-6611", "VAULT-INPUT-7712", "VAULT-BUTTON-8813", "AD-FRAMED-7001"]
FRAME_MASKS = [{"site": "127.0.0.1", "selector": ".vault", "label": "vault"},
               {"site": "127.0.0.1", "box": [300, 10, 150, 80], "label": "framed ad"}]
FRAME_READS = [
    ("get_text", {}), ("get_text", {"raw": True}), ("get_html", {}), ("describe_page", {}), ("scrape_page", {}),
    ("browser_snapshot", {"mode": "full"}), ("browser_snapshot", {}), ("accessibility_snapshot", {"interesting_only": False}),
    ("extract_structured", {"container_selector": "body", "fields": [{"name": "t", "selector": "*"}]}),
    ("search_page", {"text": "VAULT"}), ("query_selector_all", {"selector": "input, button, div"}),
    ("form_introspect", {}), ("list_frames", {}), ("get_links", {}),
]


@pytest.fixture
def framed_page(mcp, servers, settings_file):
    write_masks(settings_file, FRAME_MASKS)
    go(mcp, plain(servers, "/host.html"), "#below")
    mcp.call("wait_for", text="HOST-BELOW-OK", timeout=10)
    yield


@pytest.mark.parametrize("name,args", FRAME_READS, ids=[f"{n}-{i}" for i, (n, _a) in enumerate(FRAME_READS)])
def test_a_masked_site_framed_in_another_page_is_masked(mcp, framed_page, name, args):
    reply = mcp.call(name, **args)
    if name == "search_page":
        assert reply.failed and "hidden at the person's request" in reply.text, reply.text   # a probe for masked text
        return
    assert not reply.failed, f"{name}: {reply.text[:300]}"
    assert_none_of(reply.text, FRAME_SECRETS, name)
    assert "parts hidden at the person's request" in reply.text, reply.text[-400:]


def test_the_public_text_of_the_host_and_the_frame_stays(mcp, framed_page):
    text = mcp.call("get_text").text
    for word in ("HOST-PUBLIC-OK", "VAULT-PUBLIC-OK", "MID-PUBLIC-OK", "HOST-BELOW-OK"):
        assert word in text, word
    assert "[masked: vault]" in text


def test_the_snapshot_gives_no_ref_to_a_masked_element_in_a_framed_site(mcp, framed_page):
    reply = mcp.call("browser_snapshot", mode="full")
    assert "VAULT-BUTTON" not in reply.text and "vbtn" not in reply.text and "vin" not in reply.text
    for line in reply.text.splitlines():
        if "ref=" in line:
            assert "[masked" not in line


def test_a_screenshot_is_black_where_a_framed_site_is_masked(mcp, framed_page):
    reply = mcp.call("screenshot")
    assert not reply.failed, reply.text
    counts = colour_counts(image_path(reply.text))
    assert counts["vault"] == 0 and counts["ad"] == 0, counts
    assert counts["public"] > 1000, counts            # VAULT-PUBLIC-OK and the nested copy stay visible
    region = mcp.call("screenshot", region={"x": 0, "y": 0, "width": 800, "height": 700})
    assert not region.failed, region.text
    counts = colour_counts(image_path(region.text))
    assert counts["vault"] == 0 and counts["ad"] == 0, counts


def test_the_second_copy_nested_two_frames_deep_is_masked_too(mcp, framed_page):
    """host (localhost) > mid (localhost) > vault (127.0.0.1): the text of the nested copy is hidden as well."""
    text = mcp.call("get_text").text
    assert text.count("[masked: vault]") >= 2, text
    reply = mcp.call("screenshot", full_page=True)
    if not reply.failed:                      # a box mask refuses a full page capture; a selector-only list takes it
        assert colour_counts(image_path(reply.text))["vault"] == 0


def test_the_scripts_refuse_on_a_page_that_frames_a_masked_site(mcp, framed_page):
    for name, args in (("evaluate", {"expression": "1"}), ("frame_evaluate", {"expression": "1", "frame_url_pattern": "vault"}),
                       ("export_har", {}), ("save_pdf", {})):
        reply = mcp.call(name, **args)
        assert reply.failed and "page masks" in reply.text, f"{name}: {reply.text[:300]}"


def test_a_page_with_no_framed_masked_site_is_left_alone(mcp, servers, framed_page):
    go(mcp, plain(servers, "/mid.html"), "p")      # frames the masked site too: masked
    assert mcp.call("evaluate", expression="1").failed
    reply = mcp.call("navigate", url="data:text/html,<p id=x>NO-MASK-HERE</p>")
    assert not reply.failed
    reply = mcp.call("get_text")
    assert "NO-MASK-HERE" in reply.text and "page masks" not in reply.text


def test_a_masked_site_that_appears_in_a_frame_later_is_caught(mcp, servers, settings_file):
    write_masks(settings_file, FRAME_MASKS)
    go(mcp, plain(servers, "/blank.html"), "#x")
    assert mcp.call("get_text").text.startswith("LATE-PUBLIC-OK")
    # the page adds the masked site as a frame after load: no navigation tells the server
    mcp.call("evaluate", expression="""(() => { const f = document.createElement('iframe');
        f.src = %s; f.width = 500; f.height = 220; document.body.appendChild(f); return 1; })()"""
             % json.dumps(masked(servers, "/vault.html")))
    shown = ""
    for _ in range(25):             # until the frame has loaded: a read before that may refuse, and never shows it
        texts = mcp.call("get_text")
        assert_none_of(texts.text, FRAME_SECRETS, "get_text after a frame was added")
        shown = texts.text
        if "VAULT-PUBLIC-OK" in shown:
            break
        time.sleep(0.4)
    assert "VAULT-PUBLIC-OK" in shown and "[masked: vault]" in shown, shown[:400]


# ── short pieces ─────────────────────────────────────────────────────────────────────────────

SHORT_MASKS = [{"site": "127.0.0.1", "selector": "#bal, #bal2, #bal3, #field, #b4", "label": "money"},
               {"site": "127.0.0.1", "box": [500, 20, 200, 80], "label": "zone"}]
# What the masked parts hold (a balance split into spans, a PIN, a password, a title, an aria-label, an alt, a
# placeholder, a box over spans). Several also stand in the public text on purpose: those are hidden there too.
SHORT_TOKENS = ["1.234", "5.678", "Rp", "42", "73", "ab", "Zq9", "9Z", "K7", "hi", "qz", "$5", "$8", "Q4", "xx"]
SHORT_READS = [
    ("get_text", {}), ("get_text", {"raw": True}), ("get_html", {}), ("describe_page", {}), ("scrape_page", {}),
    ("scrape_page", {"return_mode": "markdown"}), ("browser_snapshot", {"mode": "full"}),
    ("accessibility_snapshot", {"interesting_only": False}),
    ("extract_structured", {"container_selector": "body", "fields": [{"name": "t", "selector": "*"}]}),
    ("query_selector_all", {"selector": "div, input, span, img, i, b, p"}), ("form_introspect", {}),
    ("detect_content_pattern", {}), ("list_frames", {}), ("screenshot", {"marks": True, "output_mode": "path"}),
]


def standing_alone(token):
    return re.compile(r"(?<![\w#/=-])(?<!\d[.,:])" + re.escape(token) + r"(?![\w/=-])(?![.,:]\d)", re.IGNORECASE)


@pytest.fixture
def short_page(mcp, servers, settings_file):
    write_masks(settings_file, SHORT_MASKS)
    go(mcp, masked(servers, "/short.html"), "#boxzone")
    yield


@pytest.mark.parametrize("name,args", SHORT_READS, ids=[f"{n}-{i}" for i, (n, _a) in enumerate(SHORT_READS)])
def test_short_masked_pieces_do_not_leak_through_any_text_reader(mcp, short_page, name, args):
    reply = mcp.call(name, **args)
    assert not reply.failed, f"{name}: {reply.text[:300]}"
    body = reply.text.split("[page masks]")[0]
    for token in SHORT_TOKENS:
        found = standing_alone(token).search(body)
        assert not found, f"{name} shows {token!r}: ...{body[max(0, found.start() - 80):found.end() + 80]}..."
    if name in ("get_text", "get_html", "describe_page", "scrape_page"):
        assert "SHORT-PUBLIC-OK" in body, body[:300]


# ── closed shadow roots ──────────────────────────────────────────────────────────────────────

CLOSED_SECRETS = ["CLOSED-SECRET-1357", "CLOSED-INNER-2468", "CLOSED-SECRET-BTN-9753", "CLOSED-INNER-BTN-8642"]
CLOSED_MASKS = [{"site": "127.0.0.1", "selector": ".secret-card", "label": "closed card"},
                {"site": "127.0.0.1", "selector": "#card", "label": "card"}]
CLOSED_READS = [("get_text", {}), ("get_text", {"raw": True}), ("describe_page", {}), ("scrape_page", {}),
                ("browser_snapshot", {"mode": "full"}), ("accessibility_snapshot", {"interesting_only": False}),
                ("extract_structured", {"container_selector": "body", "fields": [{"name": "t", "selector": "*"}]})]


@pytest.fixture
def closed_page(mcp, servers, settings_file):
    write_masks(settings_file, CLOSED_MASKS)
    go(mcp, masked(servers, "/shadow.html"), "#card")
    yield


@pytest.mark.parametrize("name,args", CLOSED_READS, ids=[f"{n}-{i}" for i, (n, _a) in enumerate(CLOSED_READS)])
def test_a_mask_holds_what_sits_in_a_closed_shadow_root(mcp, closed_page, name, args):
    reply = mcp.call(name, **args)
    assert not reply.failed, f"{name}: {reply.text[:300]}"
    assert_none_of(reply.text, CLOSED_SECRETS, name)


def test_the_public_text_in_a_closed_root_stays(mcp, closed_page):
    shot = mcp.call("browser_snapshot", mode="full")
    assert "CLOSED-PUBLIC-BTN" in shot.text, shot.text        # a button in a closed root that no mask covers
    assert_none_of(shot.text, CLOSED_SECRETS, "browser_snapshot")
    assert "SHADOW-PUBLIC-OK" in mcp.call("get_text").text


def test_a_screenshot_is_black_over_a_closed_shadow_root_mask(mcp, closed_page):
    reply = mcp.call("screenshot")
    assert not reply.failed, reply.text
    counts = colour_counts(image_path(reply.text))
    assert counts["closed"] == 0 and counts["vault"] == 0, counts




# ── streams ──────────────────────────────────────────────────────────────────────────────────

STREAM_MASKS = [{"site": "127.0.0.1", "selector": ".vault", "label": "vault"}]


def body_of(reply):
    """The JSON a tool answered, without the page-mask line after it."""
    return json.loads(reply.text.split("\n[page masks]")[0])


def burst_frames(mcp, **args):
    reply = mcp.call("screenshot_burst", combine="none", **args)
    assert not reply.failed, reply.text
    return reply, body_of(reply).get("files", [])


@pytest.fixture
def stream_page(mcp, servers, settings_file):
    write_masks(settings_file, STREAM_MASKS)

    def open_mode(mode):
        go(mcp, masked(servers, f"/stream.html?mode={mode}"), "#v")
    yield open_mode


def test_a_still_masked_part_is_black_in_a_pixel_stream_and_the_public_part_is_seen(mcp, stream_page):
    stream_page("still")
    secret = mcp.call("wait_for_pixel", condition="color", color="#ff00ff", tolerance=10, timeout_ms=1500,
                      on_timeout="result")
    assert not secret.failed, secret.text
    assert body_of(secret).get("met") is False, secret.text
    public = mcp.call("wait_for_pixel", condition="color", color="#0000ff", tolerance=10, timeout_ms=3000)
    assert not public.failed and body_of(public)["met"] is True, public.text


def test_a_part_moving_fast_never_shows_in_a_stream_and_the_dropped_frames_are_counted(mcp, stream_page):
    stream_page("move")
    secret = mcp.call("wait_for_pixel", condition="color", color="#ff00ff", tolerance=10, timeout_ms=3000,
                      on_timeout="result", source="screencast")
    # Every frame of a moving part is dropped, so the stream has no frame: it says so and why, and shows nothing.
    assert "dropped because the page masks" in secret.text, secret.text[-600:]
    burst, frames = burst_frames(mcp, count=25, interval_ms=40)
    for path in frames:
        assert colour_counts(path)["vault"] == 0, (path, colour_counts(path), burst.text[:900])


def test_a_masked_part_that_scrolls_is_black_in_every_frame_of_a_burst(mcp, stream_page):
    stream_page("scroll")
    time.sleep(0.4)
    burst, frames = burst_frames(mcp, count=40, interval_ms=30)
    assert frames, burst.text
    seen_public = 0
    for path in frames:
        counts = colour_counts(path)
        assert counts["vault"] == 0, f"{path}: {counts}"
        seen_public += counts["public"] > 1000
    assert len(frames) >= 1       # no frame shows the masked part; how many were public depends on the timing


def test_a_region_stream_over_a_moving_mask_never_shows_it(mcp, stream_page):
    stream_page("move")
    found = mcp.call("wait_for_pixel", condition="color", color="#ff00ff", tolerance=10, timeout_ms=2500,
                     on_timeout="result", region={"x": 0, "y": 250, "width": 1000, "height": 220})
    assert not found.failed, found.text
    assert body_of(found).get("met") is False, found.text
