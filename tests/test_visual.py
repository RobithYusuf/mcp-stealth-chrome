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
    ({"condition": "changed", "color": "#f00"}, "only for conditions 'color' and 'gone'"),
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


# objects, regions, tracking ----------------------------------------------------------------------


def _two_boxes():
    import numpy as np
    m = np.zeros((60, 100), bool)
    m[10:20, 5:15] = True       # 100 px, left
    m[30:40, 80:95] = True      # 150 px, right
    m[50, 50] = True            # one pixel of noise
    return m


def test_objects_are_split_largest_first_and_the_noise_is_dropped_from_the_mask():
    mask, objs, found = visual.split_objects(_two_boxes(), _Src(), (0, 0), min_area=5, cap=20)
    assert found == 2 and [o["pixels"] for o in objs] == [150, 100]
    assert int(mask.sum()) == 250, "the one-pixel speck is out of the mask"
    big = objs[0]
    assert big["bbox"] == {"x": 140.0, "y": 65.0, "width": 7.5, "height": 5.0}
    assert big["area"] == 37.5 and big["x"] == 144 and big["y"] == 68
    # one bbox over everything is what mask_stats gives, and why components exist
    assert visual.mask_stats(_two_boxes(), _Src())["bbox"]["width"] > 40


def test_objects_that_touch_by_a_corner_are_one_and_the_cap_keeps_the_largest():
    import numpy as np
    m = np.zeros((20, 20), bool)
    m[0:4, 0:4] = True
    m[4:8, 4:8] = True
    assert visual.split_objects(m, _Src(), (0, 0), 1, 20)[2] == 1
    mask, objs, found = visual.split_objects(_two_boxes(), _Src(), (0, 0), 0.2, cap=1)
    assert found == 3 and len(objs) == 1 and objs[0]["pixels"] == 150


def test_an_offset_moves_the_objects_by_the_subregions_position():
    a = visual.split_objects(_two_boxes(), _Src(), (0, 0), 5, 20)[1][0]
    b = visual.split_objects(_two_boxes(), _Src(), (20, 10), 5, 20)[1][0]
    assert b["cx"] - a["cx"] == 10 and b["cy"] - a["cy"] == 5  # 20 and 10 px are 10 and 5 CSS px at 2 px per CSS px


def test_region_slices_map_viewport_boxes_into_the_unions_image():
    import numpy as np
    src = _Src()
    rects = [{"x": 100.0, "y": 50.0, "w": 10.0, "h": 10.0}, {"x": 120.0, "y": 60.0, "w": 5.0, "h": 5.0}]
    got = visual.region_slices(rects, src, (40, 50, 3))
    assert [(r.start, r.stop, c.start, c.stop, off) for r, c, off in got] == [
        (0, 20, 0, 20, (0, 0)), (20, 30, 40, 50, (40, 20))]


def _track(frames):
    t = visual.Tracker(max_jump=60)
    for when, objs in frames:
        t.update([{"cx": x, "cy": y, "area": 100.0} for x, y in objs], when)
    return t


def test_two_objects_keep_their_ids_and_get_their_own_velocity():
    t = _track([(i * 0.05, [(10 + 200 * i * 0.05, 30), (300 - 120 * i * 0.05, 90 + 45 * i * 0.05)])
                for i in range(12)])
    tracks, full, thinned = t.report(0.0)
    assert len(tracks) == 2 and not thinned
    by_vx = sorted(tracks, key=lambda k: k["vx"])
    assert abs(by_vx[0]["vx"] + 120) < 1 and abs(by_vx[0]["vy"] - 45) < 1
    assert abs(by_vx[1]["vx"] - 200) < 1 and abs(by_vx[1]["vy"]) < 1
    assert all(k["frames"] == 12 for k in tracks)


def test_an_object_that_jumps_too_far_is_a_new_track_and_a_single_sample_has_no_velocity():
    t = _track([(0.0, [(10, 10)]), (0.05, [(500, 10)])])
    tracks, _, _ = t.report(0.0)
    assert len(tracks) == 2 and all(k["vx"] is None for k in tracks)


def test_crossing_objects_swap_ids_the_documented_limit():
    # two objects passing each other 10 px apart, 50 px a frame: the nearest centroid after the pass
    # is the other one's, which is what the tool's text says it cannot tell apart
    frames = [(i * 0.05, [(100 + 50 * i, 50), (410 - 50 * i, 56)]) for i in range(7)]
    tracks, _, _ = _track(frames).report(0.0)
    started_left = next(k for k in tracks if k["first"][1] == 100.0)
    assert started_left["last"][1] < 300, "the id that started on the left was handed to the object that came from the right"


def test_a_long_track_is_thinned_in_the_reply_and_whole_in_the_file_copy():
    t = _track([(i * 0.01, [(i, 5)]) for i in range(1000)])
    reply, full, thinned = t.report(0.0, inline_points=100)
    assert thinned and len(reply[0]["positions"]) <= 101 and len(full[0]["positions"]) == 1000
    assert reply[0]["positions"][-1] == full[0]["positions"][-1]


@pytest.mark.parametrize("kw, words", [
    ({"components": True, "condition": "stable"}, "stable has no position"),
    ({"then_key": "ArrowLeft", "then_click": True}, "then_key or then_click, not both"),
    ({"then_key": "NoSuchKey"}, "then_key"),
    ({"press_after_ms": 50}, "give then_key or then_click"),
    ({"press_after_ms": -1, "then_click": True}, "press_after_ms must be"),
    ({"regions": [], "condition": "color", "color": "#f00"}, "non-empty list"),
    ({"regions": [{"x": 0, "y": 0, "width": 5, "height": 5}], "region": {"x": 0, "y": 0, "width": 5, "height": 5}},
     "not both"),
    ({"regions": [None]}, r"regions\[0\] must be an object"),
    ({"require": "some"}, "require must be"),
    ({"min_area": 0}, "min_area must be"),
    ({"max_objects": 0}, "max_objects must be"),
])
def test_wait_for_pixel_refuses_the_new_arguments_before_it_touches_a_browser(kw, words):
    out = call("wait_for_pixel", **kw)
    assert out.startswith("Error:") and "wait_for_pixel:" in out, out
    import re
    assert re.search(words, out), out


@pytest.mark.parametrize("kw, words", [
    ({"track": True}, "track needs color"),
    ({"color": "#f00"}, "color is for track=True"),
    ({"max_dimension": 5}, "max_dimension must be"),
    ({"max_dimension": 9000}, "max_dimension must be"),
    ({"track": True, "color": "#f00", "max_jump": -2}, "max_jump must be"),
])
def test_burst_refuses_the_new_arguments_before_it_touches_a_browser(kw, words):
    out = call("screenshot_burst", count=2, **kw)
    assert out.startswith("Error:") and words in out, out
