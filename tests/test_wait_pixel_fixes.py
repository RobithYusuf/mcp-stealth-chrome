"""Fast checks for the wait_for_pixel / workflow_run / track fixes from the neal.fun runs (#57 to #63)."""
import asyncio
import base64
import json

import pytest

from mcp_stealth_chrome import visual, workflow
from mcp_stealth_chrome.tools import visual as tv


def _jpeg(w, h, color=(10, 200, 30)):
    import cv2
    import numpy as np
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = color
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


def _src(iw=1440, ih=813, dpr=2.0, rect=None):
    geo = {"innerW": iw, "innerH": ih, "dpr": dpr}
    rect = rect or {"x": 0.0, "y": 0.0, "w": float(iw), "h": float(ih)}
    return visual.FrameSource(object(), geo, rect, "auto")


# #57 ----------------------------------------------------------------------------------------------

def test_a_whole_retina_viewport_is_searched_at_css_resolution_and_says_so():
    s = _src()
    assert s.css_res and any("CSS resolution" in n and "2880x1626" in n for n in s.notes)
    assert s.facts()["resolution"] == "css"


def test_a_small_region_or_dpr_one_keeps_full_resolution():
    assert not _src(rect={"x": 0.0, "y": 0.0, "w": 600.0, "h": 400.0}).css_res
    assert not _src(dpr=1.0).css_res
    big = _src(iw=4000, ih=3000, dpr=2.0)       # over the limit even at CSS size: still refused later
    assert not big.css_res


def test_a_device_size_frame_is_shrunk_to_css_size():
    s = _src()
    s._raw, s._seq, s._t = _jpeg(2880, 1626), 1, 1.0
    f = s._decode_latest()
    assert f.img.shape[:2] == (813, 1440) and s.px_per_css == 1.0


# #62 ----------------------------------------------------------------------------------------------

def test_a_frame_of_another_size_is_dropped_not_an_error_and_counted():
    s = _src(dpr=1.0)
    s._raw, s._seq, s._t = _jpeg(1440, 813), 1, 1.0
    assert s._decode_latest() is not None
    s._raw, s._seq = _jpeg(1662, 1626), 2
    assert s._decode_latest() is None and s.dropped == 1 and s._returned == 2
    s._raw, s._seq = _jpeg(1440, 813), 3
    assert s._decode_latest() is not None
    assert s.facts()["dropped_frames"] == 1 and s.facts()["dropped_frame_sizes"] == ["1662x1626"]


def test_the_first_frame_of_a_wrong_size_still_raises_so_the_capture_takes_over():
    s = _src(dpr=1.0)
    s._raw, s._seq, s._t = _jpeg(1662, 1626), 1, 1.0
    with pytest.raises(visual.VisualError, match="do not map"):
        s._decode_latest()


def test_wait_frame_skips_a_dropped_frame_and_takes_the_next():
    async def go():
        s = _src(dpr=1.0)
        s._raw, s._seq, s._t, s._stamp = _jpeg(1440, 813), 1, 1.0, 5.0
        s._decode_latest()
        s._raw, s._seq, s._stamp = _jpeg(900, 813), 2, 6.0
        task = asyncio.ensure_future(s._wait_frame(1.0))
        await asyncio.sleep(0.05)
        s._raw, s._seq, s._stamp = _jpeg(1440, 813, (1, 2, 3)), 3, 7.0
        s._event.set()
        return await task, s
    f, s = asyncio.run(go())
    assert f is not None and f.seq == 3 and s.dropped == 1


# #63 ----------------------------------------------------------------------------------------------

def _obj(x, y, w=20, h=20):
    return {"cx": x, "cy": y, "area": float(w * h), "bbox": {"x": x - w / 2, "y": y - h / 2, "width": w, "height": h}}


def test_two_tracks_that_touch_are_reported_as_a_crossing():
    t = visual.Tracker(max_jump=60)
    for i in range(6):
        t.update([_obj(100 + 30 * i, 50), _obj(280 - 30 * i, 52)], i * 0.05)
    cr = t.crossings(0.0)
    assert cr and cr[0]["kind"] == "touch" and cr[0]["tracks"] == [1, 2] and cr[0]["ids_may_be_swapped_after"]
    assert cr[0]["frames"][0] < cr[0]["frames"][1] + 1


def test_a_merge_is_reported_and_a_clean_run_reports_nothing():
    t = visual.Tracker(max_jump=60)
    t.update([_obj(100, 50), _obj(150, 50)], 0.0)
    t.update([_obj(125, 50, 70, 20)], 0.05)       # the two became one object
    kinds = {c["kind"] for c in t.crossings(0.0)}
    assert "merged" in kinds
    t.update([_obj(100, 50), _obj(150, 50)], 0.10)  # they come apart again
    assert any(c["kind"] == "reappeared" or c["kind"] == "merged" for c in t.crossings(0.0))
    clean = visual.Tracker(max_jump=60)
    for i in range(5):
        clean.update([_obj(50 + 10 * i, 50), _obj(50 + 10 * i, 300)], i * 0.05)
    assert clean.crossings(0.0) == []


# #61 ----------------------------------------------------------------------------------------------

def _args_error(tool, args):
    known = {"click": {"selector"}, "wait_for_pixel": {"condition", "regions"}}[tool]
    bad = [k for k in args if k not in known]
    return f"Error: {tool} does not take {bad}" if bad else None


def test_every_bad_literal_step_is_named_before_the_first_step_runs():
    ran = []

    async def dispatch(tool, args):
        ran.append(tool)
        return "ok"

    steps = [
        {"tool": "click", "args": {"selector": "a"}},
        {"tool": "click", "args": {"selectr": "a"}},
        {"if": {"value": "1", "equals": "1"}, "then": [{"tool": "nope"}, {"tool": "wait_for_pixel", "args": {"cond": "x"}}]},
        {"tool": "click", "args": {"selector": "${s}", "${k}": 1}},
        {"tool": "${t}", "args": "${a}"},
    ]
    with pytest.raises(workflow.WorkflowError) as e:
        asyncio.run(workflow.run_workflow(steps, dispatch, lambda n: n in ("click", "wait_for_pixel"),
                                          args_check=_args_error))
    msg = str(e.value)
    assert ran == []
    assert "3 steps refused" in msg and "step 1: click does not take" in msg and "step 2.0: unknown or non-allowlisted tool: nope" in msg
    assert "step 2.1: wait_for_pixel does not take" in msg
    assert "non-allowlisted tool: nope" in msg and "nothing ran" in msg
    assert "step 3" not in msg and "step 4" not in msg


def test_without_args_check_a_bad_step_still_fails_at_its_turn():
    async def dispatch(tool, args):
        return "ok"
    r = asyncio.run(workflow.run_workflow([{"tool": "click"}, {"tool": "x"}], dispatch, lambda n: n == "click",
                                          stop_on_error=False))
    assert r["failed_count"] == 1


# #58 #59 argument checks ------------------------------------------------------------------------

@pytest.mark.parametrize("kw, words", [
    ({"on_timeout": "later"}, "on_timeout must be error or result"),
    ({"regions": [{"x": 0, "y": 0, "width": 5, "height": 5, "then_key": 3}]}, "regions[0].then_key"),
    ({"regions": [{"x": 0, "y": 0, "width": 5, "height": 5, "then_key": "a", "then_click": True}]}, "not both"),
    ({"regions": [{"x": 0, "y": 0, "width": 5, "height": 5, "then_key": "a"}], "then_key": "b"}, "not both"),
    ({"regions": [{"x": 0, "y": 0, "width": 5, "height": 5, "then_key": "NotAKey123"}]}, "regions[0].then_key"),
])
def test_wait_for_pixel_refuses_bad_new_arguments_before_looking(kw, words):
    out = asyncio.run(tv.wait_for_pixel(condition="color", color="#ff0000", **kw))
    assert out.startswith("Error:") and words in out, out


# #60 ----------------------------------------------------------------------------------------------

class _FakeSrc(visual.FrameSource):
    """A screencast that already holds a red frame the wait has not looked at when its time is up."""
    queue: list = []

    async def open(self):
        self.kind = "screencast"
        return self

    async def current(self):
        import numpy as np
        await asyncio.sleep(0.03)        # the opening and the first look use up the 1 ms timeout
        return visual.Frame(np.zeros((20, 20, 3), np.uint8), 0.0, 1)

    def has_unseen(self):
        return bool(self.queue)

    async def next(self, timeout, after=0.0):
        if self.queue:
            return self.queue.pop(0)
        await asyncio.sleep(timeout)
        return None


def test_a_frame_that_arrived_before_the_deadline_is_judged_before_the_wait_gives_up(monkeypatch):
    import numpy as np
    red = np.zeros((20, 20, 3), np.uint8)
    red[:, :] = (0, 0, 255)
    _FakeSrc.queue = [visual.Frame(red, 0.0, 2)]
    monkeypatch.setattr(tv, "FrameSource", _FakeSrc)
    monkeypatch.setattr(tv, "select_tab", lambda tab: object())

    async def geo(tab):
        return {"innerW": 20, "innerH": 20, "dpr": 1}
    monkeypatch.setattr(visual, "geometry", geo)
    out = asyncio.run(tv.wait_for_pixel(condition="color", color="#ff0000", timeout_ms=1))
    assert not out.startswith("Error"), out
    body = json.loads(out)
    assert body["met"] and body["answered_from"] == "held_frame" and body["frames"] == 2, body
    assert any("over timeout_ms" in n for n in body["notes"]), body
