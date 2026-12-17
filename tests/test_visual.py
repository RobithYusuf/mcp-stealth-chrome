"""The pixel tools' refusals and arithmetic, with no browser: regions, colours, masks, caps."""
import asyncio

import pytest

from mcp_stealth_chrome import visual

GEO = {"innerW": 1000, "innerH": 600, "dpr": 1}


def tool(name):
    from mcp_stealth_chrome.server import mcp
    return mcp._tool_manager._tools[name].fn


def call(name, **kw):
    return asyncio.run(tool(name)(**kw))


def test_no_region_is_the_whole_viewport():
    rect, notes = visual.clip_region(None, GEO)
    assert rect == {"x": 0.0, "y": 0.0, "w": 1000.0, "h": 600.0} and notes == []


def test_a_region_partly_outside_is_cut_and_says_so():
    rect, notes = visual.clip_region({"x": 900, "y": -50, "width": 300, "height": 100}, GEO)
    assert rect == {"x": 900.0, "y": 0.0, "w": 100.0, "h": 50.0}
    assert notes and "clipped to the viewport" in notes[0] and "x=900" in notes[0]


@pytest.mark.parametrize("region, words", [
    ({"x": 10, "y": 10, "width": 0, "height": 50}, "no area"),
    ({"x": 10, "y": 10, "width": 50, "height": -1}, "no area"),
    ({"x": 1200, "y": 10, "width": 50, "height": 50}, "outside the viewport"),
    ({"x": 10, "y": 700, "width": 50, "height": 50}, "outside the viewport"),
    ({"x": float("nan"), "y": 0, "width": 5, "height": 5}, "finite"),
    ({"x": "1", "y": 0, "width": 5, "height": 5}, "finite"),
    ({"x": 0, "y": 0, "width": 5}, "needs height"),
    ({"x": 0, "y": 0, "width": 5, "height": 5, "w": 3}, "unknown keys"),
    ([0, 0, 5, 5], "object"),
])
def test_a_bad_region_is_refused(region, words):
    with pytest.raises(visual.VisualError, match=words):
        visual.clip_region(region, GEO)


def test_colours():
    assert visual.parse_color("#ff8000") == (255, 128, 0)
    assert visual.parse_color("f00") == (255, 0, 0)
    assert visual.parse_color([1, 2, 3]) == (1, 2, 3)
    for bad in ("red", "#12", [1, 2], [1, 2, 300], None, True):
        with pytest.raises(visual.VisualError):
            visual.parse_color(bad)


class _Src:
    px_per_css = 2.0
    origin = (100.0, 50.0)

    def to_css(self, px, py):
        return self.origin[0] + px / self.px_per_css, self.origin[1] + py / self.px_per_css


def test_mask_stats_gives_centroid_and_box_in_css_pixels():
    import numpy as np
    img = np.zeros((60, 80, 3), np.uint8)
    img[10:20, 30:50] = (0, 0, 255)  # BGR red: x 30..49, y 10..19 in image pixels
    stats = visual.mask_stats(visual.color_mask(img, (255, 0, 0), 10), _Src())
    assert stats["pixels"] == 200
    assert stats["x"] == 120 and abs(stats["y"] - 57.5) <= 0.5  # centre (40, 15) px -> 20, 7.5 CSS px
    assert stats["bbox"] == {"x": 115.0, "y": 55.0, "width": 10.0, "height": 5.0}
    assert visual.mask_stats(visual.color_mask(img, (0, 255, 0), 10), _Src()) == {"pixels": 0}


def test_diff_mask_uses_the_largest_channel_difference():
    import numpy as np
    a = np.zeros((4, 4, 3), np.uint8)
    b = a.copy()
    b[1, 1] = (0, 31, 0)
    b[2, 2] = (0, 30, 0)
    assert int(visual.diff_mask(a, b, 30).sum()) == 1
    with pytest.raises(visual.VisualError, match="changed size"):
        visual.diff_mask(a, np.zeros((5, 4, 3), np.uint8), 30)


@pytest.mark.parametrize("kw, words", [
    ({"count": 301}, "count must be"),
    ({"count": 0}, "count must be"),
    ({"count": True}, "count must be"),
    ({"count": 200, "interval_ms": 1000}, "the limit is 120 s"),
    ({"interval_ms": 70000}, "interval_ms must be"),
    ({"count": 101, "combine": "sheet"}, "at most 100"),
    ({"count": 61, "combine": "none"}, "at most 60"),
    ({"combine": "median"}, "combine must be"),
    ({"points": [[1, 2], [3]]}, "every point"),
    ({"points": []}, "non-empty"),
    ({"points": [[1, 2]], "count": 4}, "does not match"),
    ({"filename": "x.jpg", "count": 2}, "browser|filename must end in .png"),
])
def test_burst_refuses_before_it_touches_a_browser(kw, words):
    out = call("screenshot_burst", **kw)
    assert out.startswith("Error:") and "screenshot_burst" in out, out
    import re
    assert re.search(words, out), out


@pytest.mark.parametrize("kw, words", [
    ({"condition": "colour"}, "condition must be"),
    ({"condition": "color"}, "needs color"),
    ({"condition": "changed", "color": "#f00"}, "only for condition 'color'"),
    ({"condition": "color", "color": "red"}, "color must be"),
    ({"tolerance": 300}, "tolerance must be"),
    ({"min_pixels": 0}, "min_pixels must be"),
    ({"timeout_ms": 0}, "timeout_ms must be"),
    ({"source": "gpu"}, "source must be"),
])
def test_wait_for_pixel_refuses_bad_arguments_before_it_looks(kw, words):
    out = call("wait_for_pixel", **kw)
    assert out.startswith("Error:") and words in out, out


def test_find_by_image_refuses_bad_arguments(tmp_path):
    for kw, words in (({"timeout_ms": -1}, "timeout_ms"), ({"poll_ms": 70000}, "poll_ms"),
                      ({"threshold": 0}, "threshold"), ({"threshold": 1.5}, "threshold")):
        out = call("find_by_image", template_path=str(tmp_path / "x.png"), **kw)
        assert out.startswith("Error:") and words in out, out
    out = call("find_by_image", template_path=str(tmp_path / "missing.png"))
    assert "could not read template" in out, out
    import cv2
    import numpy as np
    flat = tmp_path / "flat.png"
    cv2.imwrite(str(flat), np.full((20, 20, 3), 90, np.uint8))
    assert "one flat colour" in call("find_by_image", template_path=str(flat))


def test_the_new_tools_are_steps_of_workflow_run_and_batch_actions():
    from mcp_stealth_chrome import server
    server._register_workflow_tools()
    for name in ("wait_for_pixel", "screenshot_burst", "find_by_image", "click_at_image"):
        assert name in server._WORKFLOW_TOOLS, name
        assert server._inner_arguments_error(name, {"nonsense": 1}), name


def test_the_new_tools_are_not_in_the_core_profile():
    from mcp_stealth_chrome import tool_groups
    assert not {"wait_for_pixel", "screenshot_burst"} & tool_groups.GROUPS["core"]
    assert {"wait_for_pixel", "screenshot_burst"} <= tool_groups.GROUPS["browse"]


def _screencast_with_one_frame(stamp):
    """A FrameSource holding one screencast frame made at `stamp`, with no browser."""
    import base64

    import cv2
    import numpy as np
    ok, buf = cv2.imencode(".jpg", np.full((60, 100, 3), 200, np.uint8))
    assert ok
    src = visual.FrameSource(None, {"innerW": 100, "innerH": 60, "dpr": 1}, {"x": 0.0, "y": 0.0, "w": 100.0, "h": 60.0})
    src.kind = "screencast"
    src._raw, src._seq, src._stamp = base64.b64encode(buf.tobytes()).decode(), 1, stamp
    return src


def test_a_frame_made_before_the_input_is_not_taken_for_its_effect():
    src = _screencast_with_one_frame(stamp=100.0)
    async def go():
        return (await src.next(0.05, after=100.5),  # made before the move was handled
                await src.next(0.05, after=99.5),
                await src.next(0.05))  # a frame is returned once; a still screen sends no more
    early, later, again = asyncio.run(go())
    assert early is None and later is not None and again is None


def test_the_frame_ratio_is_read_off_the_frame_and_positions_come_back_in_css_pixels():
    import base64

    import cv2
    import numpy as np
    ok, buf = cv2.imencode(".jpg", np.full((120, 200, 3), 90, np.uint8))  # a 100x60 viewport at 2 px per CSS px
    src = visual.FrameSource(None, {"innerW": 100, "innerH": 60, "dpr": 2}, {"x": 10.0, "y": 20.0, "w": 40.0, "h": 20.0})
    src.kind = "screencast"
    src._raw, src._seq, src._stamp = base64.b64encode(buf.tobytes()).decode(), 1, 1.0
    frame = asyncio.run(src.next(0.05))
    assert frame.img.shape[:2] == (40, 80) and src.px_per_css == 2.0
    assert src.to_css(0, 0) == (10.0, 20.0) and src.to_css(80, 40) == (50.0, 40.0)


def test_a_frame_that_does_not_fit_the_viewport_is_refused():
    import base64

    import cv2
    import numpy as np
    ok, buf = cv2.imencode(".jpg", np.full((100, 100, 3), 90, np.uint8))
    src = visual.FrameSource(None, {"innerW": 100, "innerH": 60}, {"x": 0.0, "y": 0.0, "w": 100.0, "h": 60.0})
    src.kind = "screencast"
    src._raw, src._seq, src._stamp = base64.b64encode(buf.tobytes()).decode(), 1, 1.0
    with pytest.raises(visual.VisualError, match="do not map to the viewport"):
        asyncio.run(src.next(0.05))
