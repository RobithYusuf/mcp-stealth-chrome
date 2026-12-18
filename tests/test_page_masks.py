"""Page masks, the parts that need no browser: the setting, matching a URL, the text filter, the pixel maths, the
refusals, and that nothing a tool can call removes a mask."""
import asyncio
import json
import os
import re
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
