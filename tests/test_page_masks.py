"""Page masks, the parts that need no browser: the setting, matching a URL, the text filter, the pixel maths, the
refusals, and that nothing a tool can call removes a mask."""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

import numpy as np
import pytest

from mcp_stealth_chrome import page_masks, server, settings


@pytest.fixture
def masks_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setenv("MCP_STEALTH_SETTINGS", str(path))
    monkeypatch.delenv(page_masks.ENV, raising=False)
    page_masks._LOADED.key = None
    yield path
    page_masks._LOADED.key = None


def write(path, masks):
    path.write_text(json.dumps({"page_masks": masks}))


# ── the setting ──────────────────────────────────────────────────────────────────────────────

def test_a_mask_is_a_site_with_a_selector_or_a_box():
    ok, value = settings.parse_masks('[{"site": "https://www.Example.com:8080/x", "selector": "#a", "label": "Bal [x]"},'
                                     ' {"site": "127.0.0.1", "box": [1, 2, 3, 4], "path": "/a/*"}]')
    assert ok
    assert value[0] == {"site": "www.example.com", "selector": "#a", "label": "Bal x"}
    assert value[1] == {"site": "127.0.0.1", "box": [1.0, 2.0, 3.0, 4.0], "path": "/a/*"}


@pytest.mark.parametrize("bad", [
    [{"site": "a.com"}], [{"site": "a.com", "selector": "#a", "box": [1, 2, 3, 4]}], [{"selector": "#a"}],
    [{"site": "a b", "selector": "#a"}], [{"site": "a.com", "box": [1, 2, 0, 4]}],
    [{"site": "a.com", "box": [1, 2, 3]}], [{"site": "a.com", "box": [-1, 2, 3, 4]}],
    [{"site": "a.com", "box": [True, 2, 3, 4]}], [{"site": "a.com", "selector": ""}],
    [{"site": "a.com", "selector": "x" * 501}], [{"site": "a.com", "selector": "#a", "extra": 1}],
    [{"site": "a.com", "selector": "#a", "path": ""}], "nope", 5, {"site": "a.com"},
    [{"site": "a.com", "selector": "#a"}] * 201,
])
def test_a_wrong_mask_refuses_the_whole_value(bad):
    assert settings.parse_masks(bad) == (False, None)


def test_the_site_is_a_bare_lower_case_host():
    assert settings.normalize_site("*.Foo.com.") == "foo.com"
    assert settings.normalize_site("http://user:pw@Foo.com:81/p?q#f") == "foo.com"
    assert settings.normalize_site("[::1]:80") == "[::1]"
    assert settings.normalize_site("not a host") == ""
    assert settings.normalize_site("") == ""


def test_a_mask_matches_its_site_its_subdomains_and_its_path(masks_file):
    write(masks_file, [{"site": "example.com", "selector": "#a", "path": "/account/*"},
                       {"site": "shop.test", "box": [0, 0, 10, 10]}])
    match = page_masks.matching
    assert match("https://example.com/account/home")
    assert match("https://www.example.com/account/x/y")
    assert not match("https://example.com/other")
    assert not match("https://notexample.com/account/x")
    assert not match("https://example.com.evil.test/account/x")
    assert match("http://SHOP.test:8080/")
    assert not match("data:text/html,<p>x</p>") and not match("about:blank") and not match("")
    assert not match(None)


def test_masks_from_the_environment_and_the_file_both_apply(masks_file, monkeypatch):
    write(masks_file, [{"site": "a.test", "selector": "#a"}])
    monkeypatch.setenv(page_masks.ENV, json.dumps([{"site": "b.test", "selector": "#b"}]))
    assert {m.site for m in page_masks.load()} == {"a.test", "b.test"}


def test_a_value_that_does_not_parse_hides_its_whole_site_not_nothing(masks_file):
    write(masks_file, [{"site": "a.test", "selector": "#a"}, {"site": "b.test", "selector": ""}, {"nope": 1}])
    found = page_masks.load()
    assert [m.site for m in found] == ["a.test", "b.test", "*"]
    assert not found[0].problem and found[1].problem and found[2].problem
    assert page_masks.matching("https://b.test/x")[0].problem
    assert page_masks.matching("https://anything.else/x")[0].problem       # an entry with no site: every site
    write(masks_file, "not a list")
    assert page_masks.load()[0].site == "*" and page_masks.load()[0].problem


def test_a_settings_file_that_does_not_read_hides_every_site(masks_file):
    masks_file.write_text("{")
    assert page_masks.load()[0].problem
    masks_file.write_text("{}")
    assert not page_masks.load()
    masks_file.write_text("")
    assert not page_masks.load()


def test_no_mask_costs_nothing_to_find(masks_file):
    assert not page_masks.configured()
    assert asyncio.run(page_masks.before_call("evaluate", {"expression": "1"})) is None
    assert asyncio.run(page_masks.after_call("get_text", {}, "text")) == "text"


# ── adding is the agent's, removing is the person's ──────────────────────────────────────────

def test_adding_appends_and_keeps_the_file_private(masks_file):
    write(masks_file, [{"site": "a.test", "selector": "#a"}])
    number, where = settings.add_page_mask({"site": "b.test", "selector": "#b", "label": "bee"})
    assert number == 2 and where == str(masks_file)
    data = json.loads(masks_file.read_text())["page_masks"]
    assert data == [{"site": "a.test", "selector": "#a"}, {"site": "b.test", "selector": "#b", "label": "bee"}]
    if sys.platform != "win32":      # Windows keeps no POSIX mode bits
        assert oct(masks_file.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(ValueError):
        settings.add_page_mask({"site": "c.test"})


def test_adding_keeps_the_other_settings_and_refuses_a_broken_list(masks_file):
    masks_file.write_text(json.dumps({"overlay_bar": "compact", "page_masks": [{"site": "a.test", "selector": "#a"}]}))
    settings.add_page_mask({"site": "b.test", "box": [1, 2, 3, 4]})
    assert json.loads(masks_file.read_text())["overlay_bar"] == "compact"
    write(masks_file, "garbage")
    before = masks_file.read_bytes()
    with pytest.raises(ValueError):
        settings.add_page_mask({"site": "b.test", "selector": "#b"})
    assert masks_file.read_bytes() == before


def test_adding_never_writes_through_a_link(masks_file, tmp_path):
    target = tmp_path / "elsewhere.json"
    target.write_text("{}")
    masks_file.symlink_to(target)
    with pytest.raises(OSError):
        settings.add_page_mask({"site": "b.test", "selector": "#b"})
    assert target.read_text() == "{}"


def test_the_list_is_capped(masks_file):
    write(masks_file, [{"site": "a.test", "selector": f"#a{i}"} for i in range(settings.MASK_COUNT)])
    with pytest.raises(ValueError):
        settings.add_page_mask({"site": "b.test", "selector": "#b"})


def test_only_the_command_removes_a_mask(masks_file, capsys):
    write(masks_file, [{"site": "a.test", "selector": "#a"}, {"site": "b.test", "selector": "#b"}])
    assert settings.cli(["masks", "list"]) == 0
    assert "1. a.test: selector #a" in capsys.readouterr().out
    assert settings.cli(["masks", "remove", "9"]) == 2
    assert settings.cli(["masks", "remove", "1"]) == 0
    assert json.loads(masks_file.read_text())["page_masks"] == [{"site": "b.test", "selector": "#b"}]
    assert settings.cli(["masks", "remove", "1"]) == 0
    assert "page_masks" not in json.loads(masks_file.read_text())


def test_no_tool_can_remove_a_mask():
    """Every writer of the settings file in the package, and the one call a tool may make."""
    package = Path(server.__file__).parent
    callers = {}
    for path in sorted(package.rglob("*.py")):
        if path.name in ("settings.py", "_agent_overlay.py"):
            continue
        text = path.read_text(encoding="utf-8")
        found = re.findall(r"settings\.(write|set_value|_merge_and_replace|remove_page_mask|add_page_mask)\(", text)
        if found:
            callers[path.relative_to(package).as_posix()] = found
    assert callers == {"tools/page_mask.py": ["add_page_mask"]}
    tools = {t for t in server.mcp._tool_manager._tools}
    assert "page_mask" in tools and not [t for t in tools if "mask" in t and t != "page_mask"]
    parameters = server.mcp._tool_manager.get_tool("page_mask").parameters["properties"]
    assert set(parameters) == {"action", "site", "selector", "box", "path", "label"}
    assert parameters["action"]["enum"] == ["add", "list"]


# ── the text filter ──────────────────────────────────────────────────────────────────────────

def test_a_masked_piece_is_replaced_wherever_it_shows():
    pieces = {"BALANCE 4,242.00": "balance", "SECRET-7741": "side", "ab": "short"}
    text, count = page_masks.redact("Total BALANCE   4,242.00 and secret-7741.\nab ab, cab 1ab", pieces)
    assert "4,242" not in text and "7741" not in text
    assert text.startswith("Total [masked: balance] and [masked: side].")
    assert "cab 1ab" in text, "a short piece only where it stands alone"


def test_a_piece_in_json_or_html_is_found_too():
    pieces = {'a "quoted" <secret> & more\nsecond line': "x"}
    for shown in (json.dumps('a "quoted" <secret> & more\nsecond line'),
                  'a &quot;quoted&quot; &lt;secret&gt; &amp; more second line'):
        text, count = page_masks.redact(f"before {shown} after", pieces)
        assert count == 1 and "secret" not in text, shown


def test_nothing_to_hide_returns_the_text_itself():
    assert page_masks.redact("x", {}) == ("x", 0)
    assert page_masks.redact("", {"a": "b"}) == ("", 0)


def test_a_probe_for_masked_text_is_known():
    pieces = {"BALANCE 4,242.00": "balance"}
    assert page_masks.probe_hits("4,242.00", pieces) == "balance"
    assert page_masks.probe_hits("balance 4,242.00 total", pieces) == "balance"
    assert page_masks.probe_hits("hello", pieces) == ""
    assert page_masks.probe_hits("42", pieces) == ""


# ── the pictures ─────────────────────────────────────────────────────────────────────────────

def _png(width=200, height=100, colour=(255, 0, 255)):
    import cv2
    image = np.zeros((height, width, 3), np.uint8)
    image[:] = colour
    return cv2.imencode(".png", image)[1].tobytes()


def _look(rects, sx=0.0, sy=0.0, iw=200.0, ih=100.0, masks=None):
    masks = masks or (page_masks.Mask("a.test", "*", "#x", None, "x"),) * 8
    return page_masks.Measurement(url="http://a.test/", masks=masks, iw=iw, ih=ih, sx=sx, sy=sy, rects=rects)


def test_the_viewport_is_drawn_black_where_the_rectangles_are():
    import cv2
    drawn = page_masks.mask_picture(_png(), "png", None, [_look([(20, 10, 50, 30, 0)])], None)
    image = cv2.imdecode(np.frombuffer(drawn, np.uint8), cv2.IMREAD_COLOR)
    assert not image[10:40, 20:70].any()
    assert (image[60:90, 100:150] == (255, 0, 255)).all()


def test_a_picture_at_twice_the_size_is_drawn_at_twice_the_place():
    import cv2
    drawn = page_masks.mask_picture(_png(400, 200), "png", None, [_look([(20, 10, 50, 30, 0)])], None)
    image = cv2.imdecode(np.frombuffer(drawn, np.uint8), cv2.IMREAD_COLOR)
    assert not image[20:80, 40:140].any() and (image[100:180, 200:300] == (255, 0, 255)).all()


def test_a_clip_of_the_page_is_drawn_where_the_scrolled_page_puts_it():
    import cv2
    # the page is scrolled 300 px: a rectangle at viewport y=10 is at page y=310; the clip starts at page y=300
    drawn = page_masks.mask_picture(_png(200, 100), "png", None, [_look([(20, 10, 50, 30, 0)], sy=300.0)],
                                    {"x": 0, "y": 300, "width": 200, "height": 100})
    image = cv2.imdecode(np.frombuffer(drawn, np.uint8), cv2.IMREAD_COLOR)
    assert not image[10:40, 20:70].any()
    outside = page_masks.mask_picture(_png(200, 100), "png", None, [_look([(20, 10, 50, 30, 0)], sy=300.0)],
                                      {"x": 0, "y": 0, "width": 200, "height": 100})
    assert (cv2.imdecode(np.frombuffer(outside, np.uint8), cv2.IMREAD_COLOR) == (255, 0, 255)).all()


def test_a_full_page_picture_is_taken_from_the_page_origin():
    import cv2
    drawn = page_masks.mask_picture(_png(200, 400), "png", None, [_look([(20, 10, 50, 30, 0)], sy=300.0)], None,
                                    beyond=True)
    image = cv2.imdecode(np.frombuffer(drawn, np.uint8), cv2.IMREAD_COLOR)
    assert not image[310:340, 20:70].any() and (image[10:40, 20:70] == (255, 0, 255)).all()


def test_a_box_meets_no_capture_bigger_than_the_viewport():
    box_masks = (page_masks.Mask("a.test", "*", None, (10.0, 10.0, 20.0, 20.0), "ad"),)
    look = _look([(10, 10, 20, 20, 0)], masks=box_masks)
    with pytest.raises(page_masks.MaskRefused):
        page_masks.mask_picture(_png(200, 400), "png", None, [look], None, beyond=True)
    with pytest.raises(page_masks.MaskRefused):
        page_masks.mask_picture(_png(200, 100), "png", None, [look], {"x": 0, "y": 0, "width": 200, "height": 300})
    page_masks.mask_picture(_png(200, 100), "png", None, [look], {"x": 0, "y": 0, "width": 200, "height": 100})


def test_a_jpeg_stays_a_jpeg_and_nothing_survives_in_it():
    import cv2
    drawn = page_masks.mask_picture(_png(), "jpeg", 80, [_look([(0, 0, 200, 100, 0)])], None)
    assert drawn[:2] == b"\xff\xd8"
    assert not cv2.imdecode(np.frombuffer(drawn, np.uint8), cv2.IMREAD_COLOR).any()


def test_a_picture_that_cannot_be_read_is_refused_not_passed():
    with pytest.raises(page_masks.MaskRefused):
        page_masks.mask_picture(b"not a picture", "png", None, [_look([])], None)


def test_a_frame_with_no_look_is_black_and_one_with_a_look_is_drawn(masks_file, monkeypatch):
    import base64
    import cv2
    write(masks_file, [{"site": "a.test", "selector": "#x"}])

    class T:
        target = type("Target", (), {"target_id": "tab-1", "url": "http://a.test/p"})()

    tab = T()
    monkeypatch.setattr(page_masks, "_ensure_tracker", lambda *a: None)
    page_masks._TABS.clear()
    jpeg = base64.b64encode(cv2.imencode(".jpg", np.full((100, 200, 3), 255, np.uint8))[1].tobytes()).decode()

    def decode(data):
        return cv2.imdecode(np.frombuffer(base64.b64decode(data), np.uint8), cv2.IMREAD_COLOR)
    assert not decode(page_masks.screencast_data(tab, jpeg)).any()                 # never measured: all black
    page_masks._record(tab, page_masks.Measurement(url="http://a.test/p", masks=tuple(page_masks.load()),
                                                  iw=200.0, ih=100.0, rects=[(0, 0, 100, 100, 0)]))
    frame = decode(page_masks.screencast_data(tab, jpeg))
    assert frame[:, :100].max() < 30 and frame[:, 150:].min() > 220
    other = type("T2", (), {"target": type("Tg", (), {"target_id": "t2", "url": "http://b.test/"})()})()
    assert page_masks.screencast_data(other, jpeg) == jpeg                          # another site: untouched
    page_masks._TABS.clear()


def test_a_frame_shows_what_the_compositor_scrolled_to():
    look = _look([(0, 100, 50, 20, 0)], sy=0.0)
    meta = type("M", (), {"scroll_offset_x": 0.0, "scroll_offset_y": 60.0})()
    rects = [r for m in page_masks._with_scroll([look], meta) for r in m.rects]
    assert (0, 100, 50, 20, 0) in rects and (0, 40, 50, 20, 0) in rects


def test_a_part_that_moves_is_carried_ahead():
    first, second = _look([(0, 100, 50, 20, 0)]), _look([(0, 90, 50, 20, 0)])
    first.at, second.at = 10.0, 10.1
    ahead = page_masks._with_motion([first, second], 10.2)[-1]
    x, y, w, h, _i = ahead.rects[0]
    assert y < 80 and y + h >= 110      # carried past where it was last seen, and still covering it


# ── every tool has a rule ────────────────────────────────────────────────────────────────────

def _registered():
    return {t.name: t for t in server.mcp._tool_manager.list_tools()}


def test_every_tool_has_a_page_mask_rule():
    """A tool that returns page or site data must be gated, filtered or listed as returning none. This fails for a
    new tool until it is put in one of the sets of page_mask_tools.py, and for a name that is in two or in none."""
    from mcp_stealth_chrome import page_mask_tools as sets
    names = set(_registered())
    owners: dict = {}
    for kind, members in sets.CATEGORIES.items():
        for name in members:
            owners.setdefault(name, []).append(kind)
    unclassified = sorted(names - set(owners))
    assert not unclassified, (
        f"{unclassified} have no page-mask rule. If a tool returns page or site data (text, captured traffic, cookies, "
        "storage, a file of them) put it in READER_TOOLS (gated), FILTERED_TOOLS (masks applied inside it) or "
        "FETCH_TOOLS, in src/mcp_stealth_chrome/page_mask_tools.py; only a tool that returns none of that goes in "
        "NO_PAGE_CONTENT.")
    assert not sorted(n for n, k in owners.items() if len(k) > 1), "a tool is in two page-mask sets"
    assert not sorted(set(owners) - names), "page_mask_tools.py names a tool that is not registered"
    assert set(page_masks.WHOLE_PAGE_READS) | set(page_masks.PROBE_TOOLS) <= sets.FILTERED_TOOLS | sets.NO_PAGE_CONTENT


def test_every_gated_tool_can_be_told_to_go_ahead():
    from mcp_stealth_chrome import page_mask_tools as sets
    tools = _registered()
    gated = sets.SCRIPT_TOOLS | sets.HTTP_TOOLS | sets.READER_TOOLS | {"youtube_read", "github_read"}
    missing = sorted(n for n in gated if "allow_on_masked_page" not in tools[n].parameters["properties"])
    assert not missing, f"{missing} refuse on a masked page and cannot be allowed"


class _Tab:
    target = type("Target", (), {"target_id": "t1", "url": "http://a.test/x"})()


@pytest.fixture
def one_masked_tab(masks_file, monkeypatch):
    from mcp_stealth_chrome.state import BrowserState
    write(masks_file, [{"site": "a.test", "selector": ".v", "label": "vault"}])
    page_masks._TABS.clear()
    page_masks._VISITED.clear()

    async def nothing(*_a, **_k):
        return None
    monkeypatch.setattr(page_masks, "refresh_url", nothing)
    monkeypatch.setattr(page_masks, "refresh_frames", nothing)
    monkeypatch.setattr(BrowserState, "browser", object(), raising=False)
    monkeypatch.setattr(BrowserState, "tabs", [_Tab()], raising=False)
    yield
    page_masks._TABS.clear()
    page_masks._VISITED.clear()


@pytest.mark.parametrize("name", sorted(__import__("mcp_stealth_chrome.page_mask_tools", fromlist=["x"]).READER_TOOLS
                                        - page_masks.URL_READERS))
def test_a_reader_is_refused_on_a_masked_page_and_runs_when_allowed(one_masked_tab, name):
    refusal = asyncio.run(page_masks.before_call(name, {}))
    assert refusal and "allow_on_masked_page=True" in refusal and "vault" in refusal and "Nothing was read" in refusal
    assert asyncio.run(page_masks.before_call(name, {"allow_on_masked_page": True})) is None


def test_a_reader_runs_when_no_masked_page_is_open_or_was(masks_file, monkeypatch):
    from mcp_stealth_chrome.state import BrowserState
    write(masks_file, [{"site": "a.test", "selector": ".v"}])
    page_masks._VISITED.clear()
    other = type("T", (), {"target": type("Tg", (), {"target_id": "t2", "url": "http://b.test/"})()})()

    async def nothing(*_a, **_k):
        return None
    monkeypatch.setattr(page_masks, "refresh_url", nothing)
    monkeypatch.setattr(page_masks, "refresh_frames", nothing)
    monkeypatch.setattr(BrowserState, "browser", object(), raising=False)
    monkeypatch.setattr(BrowserState, "tabs", [other], raising=False)
    assert asyncio.run(page_masks.before_call("console_get", {})) is None


def test_a_masked_page_seen_earlier_still_refuses_the_readers(one_masked_tab, monkeypatch):
    from mcp_stealth_chrome.state import BrowserState
    page_masks.note_visit()
    other = type("T", (), {"target": type("Tg", (), {"target_id": "t3", "url": "http://b.test/"})()})()
    monkeypatch.setattr(BrowserState, "tabs", [other], raising=False)
    refusal = asyncio.run(page_masks.before_call("network_get", {}))
    assert refusal and "earlier in this session" in refusal


def test_the_readers_of_an_address_look_at_that_address(one_masked_tab):
    refusal = asyncio.run(page_masks.before_call("http_session_cookies", {"url": "http://a.test/p"}))
    assert refusal and "allow_on_masked_page=True" in refusal
    assert asyncio.run(page_masks.before_call("http_session_cookies", {"url": "http://b.test/p"})) is None
    assert asyncio.run(page_masks.before_call("http_session_cookies",
                                              {"url": "http://a.test/p", "allow_on_masked_page": True})) is None


def test_an_allowed_reader_says_its_answer_is_unchecked(one_masked_tab):
    out = asyncio.run(page_masks.after_call("console_get", {"allow_on_masked_page": True}, "[]"))
    assert "unchecked" in out and "masked content" in out
    assert asyncio.run(page_masks.after_call("console_get", {}, "[]")) .startswith("[]")


# ── fetches inside the server ───────────────────────────────────────────────────────────────

@pytest.fixture
def two_hosts(masks_file, monkeypatch):
    """A local server that answers on 127.0.0.1 (masked in these tests) and on localhost (not)."""
    import http.server
    import threading
    for var in ("RESEARCH_PROXY", "HTTPS_PROXY", "ALL_PROXY", "https_proxy", "all_proxy", "http_proxy", "HTTP_PROXY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            if self.path.startswith("/go"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/page")
                self.end_headers()
                return
            body = ("<html><body><article>" + ("FETCHED-SECRET-4410 " if "127.0.0.1" in self.headers.get("Host", "")
                                                else "FETCHED-PUBLIC-OK ") * 30 + "</article></body></html>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(body)
    server_ = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server_.serve_forever, daemon=True).start()
    write(masks_file, [{"site": "127.0.0.1", "selector": ".v", "label": "vault"}])
    yield server_.server_port
    server_.shutdown()


def _through_the_boundary(name, args, call):
    """What call_tool does around a tool: the gate, the tool, the net."""
    async def run():
        refused = await page_masks.before_call(name, args)
        if refused:
            return refused
        return await page_masks.after_call(name, args, await call())
    return asyncio.run(run())


def test_deep_research_leaves_out_a_source_whose_site_has_a_mask(two_hosts, monkeypatch):
    from mcp_stealth_chrome.tools import research
    port = two_hosts

    async def fake_search(*_a, **_k):
        return [{"title": "a", "url": f"http://127.0.0.1:{port}/p", "snippet": "s"},
                {"title": "b", "url": f"http://localhost:{port}/p", "snippet": "s"}], "bing"
    monkeypatch.setattr(research, "_search", fake_search)
    out = _through_the_boundary("deep_research", {"query": "q"}, lambda: research.deep_research("q"))
    assert "FETCHED-SECRET-4410" not in out and "127.0.0.1:" not in out.split("[page masks]")[0]
    assert "FETCHED-PUBLIC-OK" in out
    assert "left out" in out and "127.0.0.1" in out.split("[page masks]")[-1]


def test_web_search_leaves_out_a_result_on_a_masked_site(two_hosts, monkeypatch):
    from mcp_stealth_chrome.tools import research

    async def fake_search(*_a, **_k):
        return [{"title": "a", "url": "http://127.0.0.1:9/p", "snippet": "SNIPPET-SECRET-1"},
                {"title": "b", "url": "http://localhost:9/p", "snippet": "ok"}], "bing"
    monkeypatch.setattr(research, "_search", fake_search)
    out = _through_the_boundary("web_search", {"query": "q", "use_browser": "off"},
                                lambda: research.web_search("q", use_browser="off"))
    assert "SNIPPET-SECRET-1" not in out and "localhost:9" in out and "left out" in out


def test_a_redirect_into_a_masked_site_is_not_followed(two_hosts):
    from mcp_stealth_chrome.tools import research
    port = two_hosts
    out = _through_the_boundary("deep_research", {"query": "q"}, lambda: _redirect_source(research, port))
    assert "FETCHED-SECRET-4410" not in out and "left out" in out


async def _redirect_source(research, port):
    status, text, _ = await research._fetch_http(f"http://localhost:{port}/go")
    return f"{status!r} {text!r}"


def test_one_address_tools_refuse_a_masked_site(two_hosts):
    for name, args in (("youtube_read", {"video": "http://127.0.0.1:1/watch?v=x"}),
                       ("github_read", {"repo": "http://127.0.0.1:1/o/r"}),
                       ("http_request_retry", {"request_id": "nope"})):
        refusal = asyncio.run(page_masks.before_call(name, args))
        if name == "http_request_retry":
            assert refusal is None            # no stored request: the tool itself says so
        else:
            assert refusal and "allow_on_masked_page=True" in refusal, name
            assert asyncio.run(page_masks.before_call(name, {**args, "allow_on_masked_page": True})) is None


def test_a_stored_request_is_matched_by_its_own_address(two_hosts, monkeypatch):
    from mcp_stealth_chrome.tools import network_http
    rec = type("R", (), {"spec": {"url": "http://127.0.0.1:5/secret"}})()
    monkeypatch.setattr(network_http, "_tracked_for_caller", lambda rid: rec if rid == "r1" else None)
    for name in ("http_request_retry", "http_request_status"):
        refusal = asyncio.run(page_masks.before_call(name, {"request_id": "r1"}))
        assert refusal and "allow_on_masked_page=True" in refusal, name
    assert asyncio.run(page_masks.before_call("http_request_retry", {"request_id": "gone"})) is None


# ── streams: a frame is used only when its masks are placed for certain ─────────────────────

def _stream_tab(masks_file, monkeypatch, looks):
    import time
    write(masks_file, [{"site": "a.test", "selector": "#x"}])

    class T:
        target = type("Target", (), {"target_id": "tab-s", "url": "http://a.test/p"})()

    tab = T()
    monkeypatch.setattr(page_masks, "_ensure_tracker", lambda *a: None)
    page_masks._TABS.clear()
    now = time.monotonic()
    for index, rects in enumerate(looks):
        m = page_masks.Measurement(url="http://a.test/p", masks=tuple(page_masks.load()), iw=200.0, ih=100.0,
                                   rects=rects, at=now - 0.2 + index * 0.06)
        page_masks._record(tab, m)
    return tab, now


def _jpeg():
    import base64
    import cv2
    return base64.b64encode(cv2.imencode(".jpg", np.full((100, 200, 3), 255, np.uint8))[1].tobytes()).decode()


def test_a_stream_frame_is_used_when_the_looks_agree(masks_file, monkeypatch):
    still = [(0, 0, 100, 100, 0)]
    tab, _ = _stream_tab(masks_file, monkeypatch, [still, still, still, still])
    assert page_masks.screencast_frame(tab, _jpeg(), None, strict=True) is not None
    page_masks._TABS.clear()


def test_a_stream_frame_is_dropped_when_the_part_moved_between_looks(masks_file, monkeypatch):
    tab, _ = _stream_tab(masks_file, monkeypatch, [[(0, 0, 100, 100, 0)], [(30, 0, 100, 100, 0)],
                                                  [(60, 0, 100, 100, 0)], [(90, 0, 100, 100, 0)]])
    assert page_masks.screencast_frame(tab, _jpeg(), None, strict=True) is None
    page_masks._TABS.clear()


def test_a_stream_frame_is_dropped_with_too_few_looks_or_none_after_it(masks_file, monkeypatch):
    still = [(0, 0, 100, 100, 0)]
    tab, now = _stream_tab(masks_file, monkeypatch, [still, still])
    assert page_masks.screencast_frame(tab, _jpeg(), None, strict=True) is None            # two looks only
    tab, now = _stream_tab(masks_file, monkeypatch, [still, still, still, still])
    assert page_masks.screencast_frame(tab, _jpeg(), None, strict=True, after=now + 5) is None
    page_masks._TABS.clear()


def test_a_part_that_scrolls_with_the_page_agrees_across_looks(masks_file, monkeypatch):
    first = page_masks.Measurement(url="u", masks=(), iw=200.0, ih=100.0, sy=0.0, rects=[(0, 50, 10, 10, 0)])
    second = page_masks.Measurement(url="u", masks=(), iw=200.0, ih=100.0, sy=20.0, rects=[(0, 30, 10, 10, 0)])
    third = page_masks.Measurement(url="u", masks=(), iw=200.0, ih=100.0, sy=0.0, rects=[(0, 20, 10, 10, 0)])
    assert page_masks._same_places(first, second)
    assert not page_masks._same_places(first, third)


def test_a_drop_is_named_in_the_reply():
    from mcp_stealth_chrome import visual
    assert "dropped because the page masks" in visual.masked_drop_note({"masked_frames_dropped": 3})
    assert visual.masked_drop_note({}) == "" or visual.masked_drop_note({}) is None


def test_a_document_too_large_for_the_closed_root_search_is_incomplete():
    class Conn:
        target = type("Target", (), {"target_id": "t"})()

        async def send(self, command):
            return type("V", (), {"value": page_masks.CLOSED_LIMIT + 1})(), None

    frame = type("F", (), {"id_": "f"})()
    incomplete: list = []
    asyncio.run(page_masks._hand_closed_roots(Conn(), frame, 1, incomplete, False))
    assert incomplete and "too large" in incomplete[0]


@pytest.mark.parametrize("text, left", [
    ('{"text": "Total\\nPay now\\nEnd"}', '{"text": "Total\\n[masked: m]\\nEnd"}'),       # after a JSON new line
    ('{"context": "\u2026public Balance of account is 9876"}', '{"context": "\u2026public [masked: m]"}'),
    ("\u2026Kowalski-Brandt tail public", "\u2026[masked: m] tail public"),
    ('"Balance of the week"', '"Balance of the week"'),                                         # not a piece's start
    ('"Balance"', '"Balance"')])                                                                # short, no digit
def test_the_net_knows_a_masked_text_a_tool_cut_short(text, left):
    pieces = {"Pay now": "m", "Balance of account is 987654321012 rupiah for Jonathan Kowalski-Brandt": "m"}
    assert page_masks.redact(text, pieces)[0] == left


def test_a_mask_in_a_frame_covers_the_way_the_page_moved_between_two_reads():
    assert page_masks._spread((10, 92, 120, 120, 0), (0.0, 229.0)) == (10, 92, 120, 349.0, 0)
    assert page_masks._spread((10, 92, 120, 120, 0), (0.0, -50.0)) == (10, 42.0, 120, 170.0, 0)


def test_masks_that_follow_the_page_are_larger_just_after_a_scroll(monkeypatch):
    st = page_masks.TabState()
    assert page_masks._note_scroll(st, 0, 100) == 0            # nothing known before: not a scroll
    assert page_masks._note_scroll(st, 0, 0) == page_masks.BOUNCE_PX
    later = page_masks.time.monotonic() + page_masks.BOUNCE_SECONDS + 1
    monkeypatch.setattr(page_masks.time, "monotonic", lambda: later)
    assert page_masks._note_scroll(st, 0, 0) == 0
