"""Stream mode of wait_for_pixel, without a browser: the lane rules and what is refused before anything runs."""
import asyncio
import json

import pytest

from mcp_stealth_chrome import visual


def feed(state, pattern, step=0.016):
    """pattern is a string of 0 and 1, one per frame; returns the frame indexes that acted."""
    acts = []
    for i, c in enumerate(pattern):
        act, _fell = state.update(c == "1", i * step)
        if act:
            acts.append(i)
    return acts


def test_rising_acts_once_for_a_note_in_view_over_many_frames():
    assert feed(visual.LaneState(80), "0001111111100000") == [3]


def test_cooldown_refuses_a_second_edge_close_behind_and_counts_it():
    s = visual.LaneState(80)
    assert feed(s, "01010100000001") == [1, 13] and s.suppressed == 2     # 16 ms frames: 1, 3, 5 within 80 ms
    s = visual.LaneState(0)
    assert feed(s, "01010100000001") == [1, 3, 5, 13] and s.suppressed == 0


def test_a_lane_already_lit_on_the_first_frame_is_an_edge():
    assert feed(visual.LaneState(80), "1110") == [0]


def test_level_acts_on_frames_that_hold_once_per_cooldown():
    s = visual.LaneState(50, "level")
    acts = feed(s, "1" * 20)       # 16 ms frames: 0, then 4 (64 ms), 8, 12, 16
    assert acts == [0, 4, 8, 12, 16] and s.suppressed == 0


def test_level_ticks_on_a_still_screen():
    s = visual.LaneState(100, "level")
    assert s.update(True, 0.0) == (True, False)
    assert s.tick(0.05) is False and s.until_next(0.05) == pytest.approx(0.05)
    assert s.tick(0.11) is True and s.edges == 2
    s.update(False, 0.12)
    assert s.tick(1.0) is False and s.until_next(1.0) is None
    r = visual.LaneState(100)
    r.update(True, 0.0)
    assert r.tick(5.0) is False                   # rising never repeats without a new edge


def test_fell_is_reported_on_the_frame_the_condition_ends():
    s = visual.LaneState(80)
    fell = [s.update(c == "1", i * 0.016)[1] for i, c in enumerate("0110010")]
    assert fell == [False, False, False, True, False, False, True]


def call(**kw):
    from mcp_stealth_chrome.server import mcp
    return asyncio.run(mcp._tool_manager._tools["wait_for_pixel"].fn(**kw))


BOX = {"x": 0, "y": 0, "width": 50, "height": 50}


@pytest.mark.parametrize("kw, text", [
    ({"regions": [{**BOX, "hold_ms": 100}]}, "stream mode"),
    ({"regions": [BOX], "edge": "level"}, "stream mode"),
    ({"regions": [BOX], "note_dwell_ms": 50}, "stream mode"),
    ({"regions": [{**BOX, "then_click": True, "hold_ms": 100}], "duration_ms": 500, "condition": "color",
      "color": "#f00"}, "needs then_key"),
    ({"regions": [{**BOX, "press_after_ms": 10}], "duration_ms": 500, "condition": "color", "color": "#f00"},
     "no then_key"),
    ({"regions": [BOX], "duration_ms": 500, "condition": "stable"}, "needs condition"),
    ({"regions": [BOX], "duration_ms": 0, "condition": "color", "color": "#f00"}, "duration_ms must be"),
    ({"regions": [BOX], "duration_ms": 120_001, "condition": "color", "color": "#f00"}, "duration_ms must be"),
    ({"regions": [BOX], "duration_ms": 500, "condition": "color", "color": "#f00", "require": "all"}, "require"),
    ({"regions": [{**BOX, "bogus": 1}], "duration_ms": 500, "condition": "color", "color": "#f00"}, "unknown keys"),
    ({"regions": [{**BOX, "then_key": "a", "then_click": True}], "duration_ms": 500, "condition": "color",
      "color": "#f00"}, "not both"),
    ({"regions": [{**BOX, "then_key": "NoSuchKey"}], "duration_ms": 500, "condition": "color", "color": "#f00"},
     "then_key"),
    ({"regions": [BOX], "duration_ms": 500, "condition": "color"}, "needs color"),
    ({"regions": [{**BOX, "cooldown_ms": -1}], "duration_ms": 500, "condition": "color", "color": "#f00"},
     "cooldown_ms"),
    ({"regions": [BOX], "duration_ms": 500, "condition": "changed", "color": "#f00"}, "only for condition"),
    ({"regions": [BOX], "duration_ms": 500, "condition": "color", "color": "#f00", "log": "all"}, "log must be"),
    ({"regions": [BOX], "log": "inline"}, "stream mode"),
    ({"regions": [{**BOX, "then_key": "a", "hit_y": 100}], "duration_ms": 500, "condition": "color",
      "color": "#f00"}, "needs velocity_px_s"),
    ({"regions": [{**BOX, "then_key": "a", "velocity_px_s": 100}], "duration_ms": 500, "condition": "color",
      "color": "#f00"}, "give hit_y"),
    ({"regions": [{**BOX, "then_key": "a", "hit_y": 40, "velocity_px_s": 100, "velocity": "measure"}],
      "duration_ms": 500, "condition": "color", "color": "#f00"}, "not both"),
    ({"regions": [{**BOX, "then_key": "a", "hit_y": 40, "velocity": "fast"}], "duration_ms": 500,
      "condition": "color", "color": "#f00"}, "must be 'measure'"),
    ({"regions": [{**BOX, "then_key": "a", "hit_y": 40, "velocity_px_s": 0}], "duration_ms": 500,
      "condition": "color", "color": "#f00"}, "non-zero"),
    ({"regions": [{**BOX, "then_key": "a", "hit_y": "40", "velocity_px_s": 10}], "duration_ms": 500,
      "condition": "color", "color": "#f00"}, "hit_y must be a number"),
    ({"regions": [{**BOX, "hit_y": 40, "velocity_px_s": 10}], "duration_ms": 500, "condition": "color",
      "color": "#f00"}, "no then_key"),
    ({"regions": [{**BOX, "then_key": "a", "hit_y": 40, "velocity_px_s": 10, "press_after_ms": 5}],
      "duration_ms": 500, "condition": "color", "color": "#f00"}, "not both"),
    ({"regions": [{**BOX, "hit_y": 40, "velocity": "measure"}]}, "stream mode"),
])
def test_what_is_refused_before_anything_runs(kw, text):
    out = call(**kw)
    assert out.startswith("Error") and text in out, out


# where the note is: speed and press time ------------------------------------------------------------

def _fall(speed, t0, lead0, n, step=0.016, length=30, clip=(0.0, 400.0)):
    """Frames of a note falling at `speed` px/s: (epoch, top, bottom, centre), the bottom edge cut by the box."""
    pts = []
    for i in range(n):
        bottom = min(lead0 + speed * step * i, clip[1])
        top = max(bottom - length, clip[0])
        pts.append((t0 + step * i, top, bottom, (top + bottom) / 2))
    return pts


def test_note_speed_follows_the_leading_edge_not_the_centre_of_a_growing_blob():
    # a long note entering the box from its top edge: the bottom edge moves at 400 px/s, the centre at 200 or less
    pts = [(0.016 * i, 100.0, 100.0 + 6.4 * i + 5, 100.0 + (6.4 * i + 5) / 2) for i in range(6)]
    assert visual.note_speed(pts, 100.0, 300.0, sign=1) == pytest.approx(400.0, rel=0.01)
    assert visual.note_speed(pts, 100.0, 300.0) == pytest.approx(400.0, rel=0.01)    # the direction read from the centre


def test_note_speed_leaves_out_frames_where_the_edge_is_cut_by_the_box():
    pts = _fall(400.0, 0.0, 250.0, 12, clip=(0.0, 300.0))      # from the 8th frame the bottom is at the box's edge
    assert visual.note_speed(pts, 0.0, 300.0, sign=1) == pytest.approx(400.0, rel=0.01)


def test_note_speed_up_and_unmeasurable():
    up = [(0.016 * i, 200.0 - 6.4 * i, 230.0 - 6.4 * i, 215.0 - 6.4 * i) for i in range(5)]
    assert visual.note_speed(up, 0.0, 400.0) == pytest.approx(-400.0, rel=0.01)
    assert visual.note_speed(up[:1], 0.0, 400.0) is None                      # one frame
    assert visual.note_speed(up, 0.0, 400.0, sign=1) is None                  # moving the other way than told
    still = [(0.016 * i, 100.0, 130.0, 115.0) for i in range(5)]
    assert visual.note_speed(still, 0.0, 400.0) is None                        # nothing moved


def test_plan_press_delay_is_the_distance_left_over_the_speed():
    assert visual.plan_press(200.0, 320.0, 400.0) == (pytest.approx(0.3), 0.0)
    assert visual.plan_press(300.0, 320.0, 400.0)[0] == pytest.approx(0.05)
    assert visual.plan_press(340.0, 320.0, 400.0) == (0.0, pytest.approx(20.0))   # already past the line: at once
    assert visual.plan_press(100.0, 20.0, -400.0)[0] == pytest.approx(0.2)         # a note moving up
    assert visual.plan_press(100.0, 320.0, -400.0) == (0.0, pytest.approx(220.0))  # moving away from the line


def test_the_reply_summary_has_timing_slowest_and_unsent_rows():
    from mcp_stealth_chrome import pixel_stream
    rows = [{"lane": 0, "sent": True, "sent_ms_after_frame": 2.0 + i, "dispatch_ms": 1.5, "over_plan_ms": float(i)}
            for i in range(10)]
    rows.append({"lane": 1, "sent": True, "sent_ms_after_frame": 300.0, "dispatch_ms": 1.0, "over_plan_ms": 140.0,
                 "late": True})
    rows.append({"lane": 2, "sent": False, "reason": "a dialog"})
    out = pixel_stream.press_summary(rows)
    ps = out["press_summary"]
    assert ps["rows"] == 12 and ps["sent"] == 11 and ps["not_sent"] == 1 and ps["late"] == 1
    assert ps["over_plan_ms"]["max"] == 140.0 and ps["sent_ms_after_frame"]["max"] == 300.0
    assert [r["over_plan_ms"] for r in out["slowest_presses"]] == [140.0]       # only rows over the late bound
    assert out["not_sent_rows"][0]["reason"] == "a dialog"
