"""The turn detection of screenshot_burst(drag=) and the passes of a track, without a browser: synthetic
panoramas and synthetic tracks, each negative case with the reason it must give."""
import asyncio
import math

import cv2
import numpy as np
import pytest

from mcp_stealth_chrome import sweep, visual
from mcp_stealth_chrome.server import mcp

VIEW_W, VIEW_H, TURN = 900, 400, 2400
DRAG = -400.0          # a left drag


def world(seed=3, width=TURN, shapes=500):
    rng = np.random.RandomState(seed)
    img = np.full((VIEW_H, width, 3), 90, np.uint8)
    for _ in range(shapes):
        x, y = rng.randint(0, width), rng.randint(0, VIEW_H - 20)
        cv2.rectangle(img, (x, y), (x + rng.randint(12, 70), y + rng.randint(10, 60)),
                      tuple(int(v) for v in rng.randint(0, 256, 3)), -1)
    return img


def view(pano, at):
    return pano[:, (np.arange(VIEW_W) + int(round(at))) % pano.shape[1]].copy()


def run(pano, per_drag, n, axis="x", step=DRAG):
    """(the turn or None, the finder) after n drags, each moving the view per_drag px of the panorama."""
    turn_of = (lambda i: view(pano, i * per_drag).transpose(1, 0, 2)) if axis == "y" else \
        (lambda i: view(pano, i * per_drag))
    finder = sweep.TurnFinder(turn_of(0), axis, step)
    for i in range(1, n + 1):
        if finder.add(turn_of(i)):
            break
    return finder.found, finder


@pytest.mark.parametrize("per_drag", [400, 480, 470, 250, 90])
@pytest.mark.parametrize("axis", ["x", "y"])
def test_the_turn_is_the_first_frame_back_and_its_size_is_right(per_drag, axis):
    turn, finder = run(world(), per_drag, 40, axis=axis)
    frame = round(TURN / per_drag)
    assert turn and turn["frame"] == frame, (turn, finder.why())
    assert abs(turn["px_per_turn"] - abs(DRAG) * TURN / per_drag) < 6, turn
    assert abs(turn["degrees_per_frame"] - 360 * per_drag / TURN) < 0.3, turn


def test_a_viewer_that_turns_against_the_drag_is_measured_too():
    turn, finder = run(world(), -470, 12)
    assert turn and turn["frame"] == 5 and abs(turn["px_per_turn"] - 400 * TURN / 470) < 6, (turn, finder.why())


def test_a_flat_view_claims_nothing():
    turn, finder = run(np.full((VIEW_H, TURN, 3), 77, np.uint8), 480, 8)
    assert turn is None and "did not change" not in finder.why() and "flat" in finder.why(), finder.why()


def test_a_pattern_the_same_all_along_the_drag_claims_nothing():
    stripes = np.repeat(np.linspace(0, 255, VIEW_H).astype(np.uint8)[:, None], TURN, axis=1)
    pano = cv2.cvtColor(stripes, cv2.COLOR_GRAY2BGR)
    turn, finder = run(pano, 480, 8)
    assert turn is None and "another place of frame 0" in finder.why(), finder.why()


def test_a_tile_that_repeats_inside_one_view_claims_nothing():
    pano = np.tile(world(width=300, shapes=60), (1, 8, 1))
    turn, finder = run(pano, 470, 8)
    assert turn is None and "another place of frame 0" in finder.why(), finder.why()


def test_a_section_shown_twice_is_not_a_turn():
    pano = world()
    pano[:, 1342:1477] = pano[:, 382:517]            # what frame 0 has in its centre, again two drags on
    turn, finder = run(pano, 480, 2)
    assert turn is None and finder.unlike == 2 and "beside it" in finder.why(), (turn, finder.why())


def test_a_view_that_never_moved_says_so():
    turn, finder = run(world(), 0, 5)
    assert turn is None and finder.why() == "the view did not change after any drag", finder.why()


def test_a_drag_too_small_to_lose_the_strip_is_not_a_turn():
    turn, finder = run(world(), 10, 5)
    assert turn is None and "never left the view" in finder.why(), finder.why()


def test_not_far_enough_and_no_drag():
    turn, finder = run(world(), 480, 3)
    assert turn is None and "not back at frame 0 after 3 drags" in finder.why(), finder.why()
    assert sweep.TurnFinder(view(world(), 0), "x", DRAG).why() == "no drag was made"


def test_a_later_return_is_not_claimed_as_the_first():
    """1000 px a drag shares nothing between frames, so how far a drag moves the view cannot be measured and the
    first return (frame 5, 200 px off its place) cannot be placed. Frame 12 is exactly frame 0 again, five turns on:
    claimed, it would give a turn five times too large."""
    turn, finder = run(world(), 1000, 14, step=-1000.0)
    assert turn is None and "second turn" in finder.why(), (turn, finder.why())


def test_parse_refuses_what_would_move_nothing_or_something_else():
    assert sweep.parse({"from": [1, 2], "to": [3, 4]})["settle_ms"] == sweep.SETTLE_DEFAULT_MS
    for bad in (None, [], {}, {"from": [1, 2]}, {"from": [1, 2], "to": [1, 2]}, {"from": [1], "to": [3, 4]},
                {"from": [True, 2], "to": [3, 4]}, {"from": [math.nan, 2], "to": [3, 4]},
                {"from": [1, 2], "to": [3, 4], "settle_ms": 5}, {"from": [1, 2], "to": [3, 4], "x": 1}):
        with pytest.raises(visual.VisualError):
            sweep.parse(bad)


@pytest.mark.parametrize("args,words", [
    ({"drag": {"from": [1, 1], "to": [9, 1]}, "points": [[1, 1]]}, "points or track"),
    ({"drag": {"from": [1, 1], "to": [9, 1]}, "track": True, "color": "#f00"}, "points or track"),
    ({"drag": {"from": [1, 1], "to": [9, 1]}, "combine": "darken"}, "blend"),
    ({"drag": {"from": [1, 1], "to": [9, 1]}, "count": 101}, "at most 100"),
    ({"drag": {"from": [1, 1], "to": [1, 1]}}, "same point")])
def test_the_tool_refuses_before_a_browser_is_needed(args, words):
    out = asyncio.run(mcp._tool_manager._tools["screenshot_burst"].fn(**args))
    assert out.startswith("Error: screenshot_burst") and words in out, out


@pytest.mark.parametrize("n,w,h,want", [(7, 900, 500, 3), (3, 900, 500, 2), (1, 900, 500, 1)])
def test_the_sheet_keeps_cells_full_size_when_they_fit(n, w, h, want):
    cols, cw, ch, f = sweep.layout(n, w, h, 4096)
    assert (cols, cw, ch, f) == (want, w, h, 1.0)


def test_a_sheet_that_must_shrink_says_the_scale():
    pngs = [cv2.imencode(".png", np.zeros((1000, 1500, 3), np.uint8))[1].tobytes()] * 16
    img, notes = sweep.sheet(pngs, 4096)
    assert max(img.shape[:2]) <= 4096 and any("sheet cells are" in n for n in notes), (img.shape, notes)
    assert img[0:60, 0:60].max() == 255              # the number is drawn, white


# ── passes ─────────────────────────────────────────────────────────────────

def feed(tracker, objects, seconds, fps=20):
    """objects(t) -> [(cx, cy, w, h)] at time t."""
    for i in range(int(seconds * fps)):
        t = i / fps
        tracker.update([{"cx": x, "cy": y, "area": w * h, "bbox": {"x": x - w / 2, "y": y - h / 2, "width": w,
                                                                   "height": h}}
                        for x, y, w, h in objects(t)], 1000 + t)


def lane(y, speed, every, first=0.0, width=800):
    def at(t):
        out = []
        for k in range(-3, 30):
            age = t - first - k * every
            x = -40 + speed * age if speed > 0 else width + 40 + speed * age
            if age >= 0 and -40 <= x <= width + 40:
                out.append((x, y, 40, 24))
        return out
    return at


def test_two_directions_in_two_lanes():
    a, b = lane(100, 300, 2.0), lane(300, -300, 1.5, first=0.4)
    tracker = visual.Tracker(100)
    feed(tracker, lambda t: a(t) + b(t), 9)
    rows = {r["direction"]: r for r in tracker.passes(1000, 400, 200)}
    assert sorted(rows) == ["left", "right"], rows
    assert rows["right"]["lane"] == 100 and abs(rows["right"]["every_ms"] - 2000) <= 5 and rows["right"]["count"] >= 3
    assert rows["left"]["lane"] == 300 and abs(rows["left"]["every_ms"] - 1500) <= 5, rows
    assert rows["right"]["spread_ms"] <= 5 and len(rows["right"]["at_ms"]) == rows["right"]["count"]
    assert abs(rows["right"]["at_ms"][1] - rows["right"]["at_ms"][0] - 2000) <= 5


def test_the_same_direction_in_two_lanes_stays_apart():
    a, b = lane(100, 300, 2.0), lane(200, 300, 3.0)
    tracker = visual.Tracker(100)
    feed(tracker, lambda t: a(t) + b(t), 9)
    rows = tracker.passes(1000, 400, 150)
    assert [r["lane"] for r in rows] == [100, 200] and [round(r["every_ms"], -2) for r in rows] == [2000, 3000], rows


def test_one_pass_has_no_period():
    tracker = visual.Tracker(100)
    feed(tracker, lane(100, 300, 1000.0), 4)
    assert tracker.passes(1000, 400, 200) == [{"lane": 100, "direction": "right", "count": 1,
                                               "at_ms": [1467], "every_ms": None}]


def test_vertical_motion():
    a = lane(100, 300, 2.0)
    tracker = visual.Tracker(100)
    feed(tracker, lambda t: [(y, x, h, w) for x, y, w, h in a(t)], 7)
    rows = tracker.passes(1000, 100, 400)
    assert [r["direction"] for r in rows] == ["down"] and rows[0]["lane"] == 100, rows


def test_nothing_that_did_not_cross_the_middle_counts():
    tracker = visual.Tracker(100)
    still = lambda t: [(199 + 2 * (round(t * 20) % 2), 100, 40, 24)]     # jitter across the middle, ends right
    feed(tracker, still, 3)
    assert tracker.passes(1000, 200, 100) == []
    short = visual.Tracker(100)
    feed(short, lambda t: [(50 + 100 * t, 100, 40, 24)], 3)          # never reaches the middle at 400
    assert short.passes(1000, 400, 100) == []
    diagonal = visual.Tracker(100)
    feed(diagonal, lambda t: [(100 + 200 * t, 100 + 190 * t, 30, 30)], 3)   # not mainly along one axis
    assert diagonal.passes(1000, 400, 400) == []


def test_swapped_ids_are_said():
    tracker = visual.Tracker(100)
    a, b = lane(100, 300, 2.0), lane(124, -300, 2.0, first=0.4)      # they pass each other touching, off the middle
    feed(tracker, lambda t: a(t) + b(t), 6)
    rows = tracker.passes(1000, 400, 100)
    assert rows and tracker.crossings(1000) and any(r.get("ids_may_be_swapped") for r in rows), rows


def test_a_track_id_that_passes_to_the_other_lane_is_cut_there():
    """A car leaves on the right and the next one of the other lane appears there, near enough to take its id."""
    a, b = lane(100, 300, 2.0), lane(300, -300, 1.5, first=0.5)
    tracker = visual.Tracker(400)
    feed(tracker, lambda t: a(t) + b(t), 9)
    assert any(len({p[2] for p in t["pts"]}) > 1 for t in tracker.tracks)          # it did happen
    rows = {r["direction"]: r for r in tracker.passes(1000, 400, 200)}
    assert rows["right"]["lane"] == 100 and abs(rows["right"]["every_ms"] - 2000) <= 5, rows
    assert rows["left"]["lane"] == 300 and abs(rows["left"]["every_ms"] - 1500) <= 5 and len(rows) == 2, rows


def test_an_object_that_bounces_counts_in_both_directions():
    tracker = visual.Tracker(100)
    feed(tracker, lambda t: [(400 - 300 * abs((t % 4) - 2) + 300, 100, 40, 24)], 8)
    rows = tracker.passes(1000, 400, 100)
    assert sorted(r["direction"] for r in rows) == ["left", "right"] and all(r["count"] == 2 for r in rows), rows
