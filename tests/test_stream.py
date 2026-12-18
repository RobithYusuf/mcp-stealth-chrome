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
])
def test_what_is_refused_before_anything_runs(kw, text):
    out = call(**kw)
    assert out.startswith("Error") and text in out, out
