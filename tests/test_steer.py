"""The parts of steer that need no browser: following a turned picture, and the glide it learns."""
import asyncio
import math
import time

import cv2
import numpy as np
import pytest

from mcp_stealth_chrome import steer
from mcp_stealth_chrome.likeness import Likeness, turn_between, wrap
from mcp_stealth_chrome.visual import VisualError


def scene(x, y, angle, scale=1.0):
    """A white car with a dark windshield among white lines of its own colour."""
    up = 4 * scale
    img = np.full((int(300 * up), int(300 * up), 3), (96, 92, 90), np.uint8)
    for at in range(30, 300, 60):
        cv2.line(img, (int(at * up), 0), (int(at * up), int(90 * up)), (253, 253, 253), int(3 * up))
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    for u0, v0, u1, v1, col in ((-45, -22, 45, 22, (252,) * 3), (-40, -18, 40, 18, (228,) * 3), (14, -17, 28, 17, (111, 87, 83))):
        pts = [((x + c * u - s * v) * up, (y + s * u + c * v) * up) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))]
        cv2.fillPoly(img, [np.int32(pts)], col)
    cv2.circle(img, (int(x * up), int(y * up)), int(9 * up), (0, 0, 0), -1)
    return cv2.resize(img, (int(300 * scale), int(300 * scale)), interpolation=cv2.INTER_AREA)


@pytest.mark.parametrize("scale", [1.0, 2.0], ids=["css", "retina"])
@pytest.mark.parametrize("x,y,angle", [(150, 150, 0), (90, 60, 137), (200, 190, 355), (61, 200, 271)])
def test_it_is_found_nearby_and_anywhere(scale, x, y, angle):
    car = Likeness(scene(150, 220, 270, scale), 150 * scale, 220 * scale, 270, 90 * scale, 44 * scale)
    img = scene(x, y, angle, scale)
    for got in (car.near(img, (x + 6) * scale, (y - 5) * scale, angle + 6, 12 * scale, 8), car.anywhere(img)):
        score, gx, gy, ga = got
        assert score > 0.9 and math.hypot(gx / scale - x, gy / scale - y) < 1.6 and abs(turn_between(angle, ga)) < 1.6, got


def test_it_is_not_found_where_it_is_not():
    car = Likeness(scene(150, 220, 270), 150, 220, 270, 90, 44)
    assert car.anywhere(scene(-300, -300, 0)) is None
    assert car.same_turned(180) < 0.9 and car.same_turned(90) < 0.9


def test_the_same_car_is_known_again_and_another_thing_is_not():
    car = Likeness(scene(150, 220, 270), 150, 220, 270, 90, 44)
    assert car.alike(Likeness(scene(92, 150, 200), 95, 149, 200, 92, 46))       # turned, moved, and the box a bit off
    assert not car.alike(Likeness(scene(150, 220, 270), 150, 220, 90, 90, 44))  # front and back exchanged
    assert not car.alike(Likeness(scene(150, 220, 270), 150, 45, 270, 90, 44))  # lines and tarmac
    assert not car.alike(Likeness(scene(150, 220, 270), 150, 220, 270, 60, 44))


def test_a_disc_looks_the_same_turned():
    img = np.zeros((100, 100, 3), np.uint8)
    cv2.circle(img, (50, 50), 18, (255, 255, 255), -1)
    assert Likeness(img, 50, 50, 0, 44, 44).same_turned(90) > 0.9


def test_turns_go_the_short_way():
    assert turn_between(350, 10) == 20 and turn_between(10, 350) == -20 and wrap(-30) == 330


def test_the_glide_is_the_measured_one_near_that_speed():
    known = steer.Known(pic=None, length=90, width=44)
    assert known.lead("path", 100) == pytest.approx(14) and known.lead("turn", 100) == pytest.approx(3)
    known.coasts["path"] = [(150.0, 30.0), (140.0, 28.0), (145.0, 29.0), (20.0, 1.0), (22.0, 1.1), (24.0, 1.2)]
    assert known.lead("path", 150) == 30 and known.lead("path", 20) == pytest.approx(1.0)


@pytest.mark.parametrize("bad,words", [
    ([], "1 to 40"), ([{"keys": ["a"]}], "must be"), ([{"keys": "a", "until": {"ms": 1}}], "keys must be a list"),
    ([{"keys": ["a"], "until": {"moved": 0}}], "over 0"), ([{"keys": ["a"], "until": {"angle": True}}], "a number"),
    ([{"keys": ["NoSuchKey"], "until": {"ms": 1}}], "segments[0]")])
def test_segments_are_checked_first(bad, words):
    with pytest.raises(VisualError, match=words.replace("[", r"\[").replace("]", r"\]")):
        steer.read_segments(bad, True)


def test_no_angle_goal_for_a_thing_that_does_not_turn():
    with pytest.raises(VisualError, match="turns=false"):
        steer.read_segments([{"keys": ["a"], "until": {"turned": 5}}], False)


def test_a_closed_tab_is_forgotten():
    steer._KNOWN["gone"] = steer.Known(pic=None, length=1, width=1)
    steer.forget_tabs({"gone"})
    assert "gone" not in steer._KNOWN


def _unseen_run(monkeypatch, traces):
    """A drive to the right at 150 px/s that is out of sight, with ArrowUp down."""
    async def let_go(tab, params):
        return None
    monkeypatch.setattr(steer.held_input, "release_key", let_go)
    up = steer._srv.key_event_params("ArrowUp")
    keys = (steer.held_input.key_ident(up),)
    known = steer.Known(pic=None, length=90, width=44, traces={keys: traces} if traces else {})
    run = steer.Steering(None, None, known, True, 0.0)
    known.pic = type("Pic", (), {"turns": True})()
    now = time.time()
    run.down, run.keys, run.pressed_at = [up], keys, now - 1.0
    run.poses = [steer._Pose(now - 0.1 + i * 0.02, i * 3.0, 0.0, 0.0, i * 3.0, real=False) for i in range(5)]
    run._base = (now - 0.02, 147.0, 0.0, run.poses[-1])
    return run


def test_a_release_out_of_sight_counts_the_glide(monkeypatch):
    run = _unseen_run(monkeypatch, [(i * 0.02, i * 3.0, 0.0) for i in range(80)])
    asyncio.run(run._switch(None))
    t0, _path, _turn, at = run._base
    run._go_unseen(t0 + 0.6)
    assert run._base[1] == pytest.approx(21, abs=3)         # 150 px/s for the first guess of 0.14 s
    assert run.poses[-1].x - at.x == pytest.approx(run._base[1], abs=0.5)


def test_keys_not_measured_are_not_pressed_out_of_sight(monkeypatch):
    run = _unseen_run(monkeypatch, [(i * 0.02, i * 3.0, 0.0) for i in range(80)])
    seg = {"keys": ["ArrowLeft"], "params": [steer._srv.key_event_params("ArrowLeft")]}
    with pytest.raises(steer.Stop, match="ArrowLeft was not measured"):
        asyncio.run(run._switch(seg))


def test_a_late_frame_is_no_speed():
    """Seen and worked-out places are two series: the step between them is a correction."""
    run = steer.Steering(None, None, steer.Known(pic=None, length=90, width=44), True, 0.0)
    run.poses = [steer._Pose(10 + i * 0.02, i * 3.0, 0.0, 0.0, i * 3.0, real=False) for i in range(6)]
    run.poses.append(steer._Pose(10.09, 60.0, 0.0, 0.0, 60.0))
    assert run.rates()[0] == pytest.approx(150, abs=1)
    run.poses.append(steer._Pose(10.11, 63.0, 0.0, 0.0, 63.0))
    assert run.rates()[0] == pytest.approx(150, abs=1)


def test_a_frame_counts_from_when_it_was_drawn():
    from mcp_stealth_chrome.visual import Frame
    assert Frame(None, 0.0, 1, 1000.0, 999.95).drawn == pytest.approx(999.917)
    assert Frame(None, 0.0, 1, 1000.0).drawn == 1000.0 and Frame(None, 0.0, 1, 1000.0, 3.0).drawn == 1000.0


def test_a_still_screen_after_it_left_ends_the_run():
    """What left the region leaves a still picture, and that sends no frame to decide on."""
    class Still:
        kind, rect, px_per_css, origin = "screencast", {"x": 0, "y": 0, "w": 400, "h": 400}, 1.0, (0.0, 0.0)

        async def next(self, timeout):
            await asyncio.sleep(0.01)
    run = steer.Steering(None, Still(), steer.Known(pic=None, length=90, width=44), False, 0.0)
    run.poses = [steer._Pose(10.0, 5.0, 200.0, 0.0, 0.0)]
    run.unseen_since, run._edge = time.monotonic() - 0.2, True
    with pytest.raises(steer.Stop, match="edge of the region"):
        asyncio.run(run._next(0.05))


@pytest.mark.parametrize("shade", [0, 90, 127, 255])
def test_an_empty_frame_is_no_match(shade):
    """A flat window has no variance, and matchTemplate then answered 1.0."""
    car = Likeness(scene(150, 220, 270), 150, 220, 270, 90, 44)
    empty = np.full((300, 300, 3), shade, np.uint8)
    assert car.anywhere(empty) is None
    assert max(car.near(empty, x, 150, a, 40, 24)[0] for x in (20, 150, 280) for a in (0, 45, 180, 271)) < 0.4
