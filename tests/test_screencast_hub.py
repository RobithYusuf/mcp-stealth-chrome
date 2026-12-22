"""One screencast per tab shared by every look at it, and frames checked before they are used (#62, #65, #66). No browser."""
import asyncio
import base64
import types

import pytest

from mcp_stealth_chrome import patches, visual


def _jpeg(w, h, color=(10, 200, 30)):
    import cv2
    import numpy as np
    img = np.zeros((h, w, 3), np.uint8)
    img[:] = color
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


def _jpeg_split(w, h):
    """Left half dark, right half light: a frame with content."""
    import cv2
    import numpy as np
    img = np.zeros((h, w, 3), np.uint8)
    img[:, w // 2:] = 200
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


class FakeTab:
    """Records the CDP commands a screencast hub sends and lets a test deliver frames."""

    def __init__(self, tid="T1"):
        self.target = types.SimpleNamespace(target_id=tid)
        self.browser = None
        self.sent = []
        self.handlers = {}
        self.acked = []

    def add_handler(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def remove_handler(self, event, fn):
        self.handlers[event].remove(fn)

    async def send(self, cmd):
        step = next(cmd)
        self.sent.append(step["method"])
        if step["method"] == "Page.screencastFrameAck":
            self.acked.append(step["params"]["sessionId"])
        return None

    def deliver(self, data, session_id=1, ts=100.0, offset_top=0.0, scale=1.0):
        from nodriver import cdp
        ev = types.SimpleNamespace(data=data, session_id=session_id, metadata=types.SimpleNamespace(
            timestamp=ts, offset_top=offset_top, page_scale_factor=scale))
        for fn in list(self.handlers.get(cdp.page.ScreencastFrame, [])):
            fn(ev)


GEO = {"innerW": 400, "innerH": 300, "dpr": 1}


def _source(tab, rect=None, geo=GEO):
    rect = rect or {"x": 0.0, "y": 0.0, "w": 400.0, "h": 300.0}
    return visual.FrameSource(tab, geo, rect, "screencast")


@pytest.fixture(autouse=True)
def _clean():
    visual.forget_all()
    yield
    visual.forget_all()


def test_two_sources_on_one_tab_start_one_screencast_and_the_last_to_leave_stops_it():
    tab = FakeTab()

    async def go():
        a, b = _source(tab), _source(tab, {"x": 0.0, "y": 0.0, "w": 100.0, "h": 100.0})
        ta = asyncio.ensure_future(a.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(400, 300))
        await ta
        await b.open()                      # joins the running one and gets its newest frame at once
        starts = tab.sent.count("Page.startScreencast")
        assert (a.kind, b.kind) == ("screencast", "screencast") and starts == 1
        assert (await b.current()).img.shape[:2] == (100, 100)
        await a.close()
        assert "Page.stopScreencast" not in tab.sent and visual._HUBS      # b still reads from it
        tab.deliver(_jpeg_split(400, 300), ts=101.0)
        assert (await b.next(0.2)) is not None
        await b.close()
        assert tab.sent.count("Page.stopScreencast") == 1 and visual._HUBS == {} and visual._OPEN == set()
    asyncio.run(go())


def test_each_frame_is_acknowledged_once_however_many_sources_read_it():
    tab = FakeTab()

    async def go():
        a, b, c = _source(tab), _source(tab), _source(tab)
        t = asyncio.ensure_future(a.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(400, 300), session_id=7)
        await t
        await b.open()
        await c.open()
        tab.deliver(_jpeg_split(400, 300), session_id=8, ts=101.0)
        await asyncio.sleep(0.05)
        assert tab.acked == [7, 8], tab.acked
        for s in (a, b, c):
            await s.close()
    asyncio.run(go())


def test_the_frame_is_decoded_once_for_all_sources(monkeypatch):
    tab = FakeTab()
    calls = []
    real = visual._decode
    monkeypatch.setattr(visual, "_decode", lambda data: calls.append(1) or real(data))

    async def go():
        srcs = [_source(tab) for _ in range(3)]
        t = asyncio.ensure_future(srcs[0].open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(400, 300))
        await t
        for s in srcs[1:]:
            await s.open()
        for s in srcs:
            await s.current()
        for s in srcs:
            await s.close()
    asyncio.run(go())
    assert len(calls) == 1, len(calls)


def test_a_hub_per_tab_and_nothing_remembered_after_a_tab_is_forgotten():
    t1, t2 = FakeTab("A"), FakeTab("B")

    async def go():
        a, b = _source(t1), _source(t2)
        x = asyncio.ensure_future(a.open())
        y = asyncio.ensure_future(b.open())
        await asyncio.sleep(0.05)
        t1.deliver(_jpeg_split(400, 300))
        t2.deliver(_jpeg_split(400, 300))
        await asyncio.gather(x, y)
        assert set(visual._HUBS) == {"A", "B"}
        visual.forget_tabs(["A"])
        assert set(visual._HUBS) == {"B"} and visual._OPEN == {"B"}
        await b.close()
    asyncio.run(go())
    assert visual._HUBS == {}


# frames that do not fit are dropped, never used ---------------------------------------------------

@pytest.mark.parametrize("w,h", [(32, 32), (80, 80), (1662, 1626), (200, 150), (800, 450)])
def test_a_frame_of_another_size_than_the_viewport_is_not_taken_as_a_look(w, h):
    tab = FakeTab()

    async def go():
        src = _source(tab)
        t = asyncio.ensure_future(src.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg(w, h))
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(400, 300), ts=101.0)       # the next one fits: it is the first look
        await t
        assert src.kind == "screencast" and (await src.current()).img.shape[:2] == (300, 400)
        await src.close()
    asyncio.run(go())


def test_frames_that_never_fit_end_in_the_capture_with_the_sizes_named(monkeypatch):
    tab = FakeTab()
    monkeypatch.setattr(visual, "FIRST_FRAME_WAIT", 0.3)

    async def go():
        src = visual.FrameSource(tab, GEO, {"x": 0.0, "y": 0.0, "w": 400.0, "h": 300.0}, "auto")
        t = asyncio.ensure_future(src._try_screencast())
        for _ in range(4):
            await asyncio.sleep(0.05)
            tab.deliver(_jpeg(80, 80))
        return await t
    why = asyncio.run(go())
    assert why and "80x80" in why and "navigating the tab resets it" in why, why
    assert visual._HUBS == {}


def test_a_later_frame_of_another_size_is_dropped_and_counted_not_served():
    tab = FakeTab()

    async def go():
        src = _source(tab)
        t = asyncio.ensure_future(src.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(400, 300))
        await t
        await src.current()
        tab.deliver(_jpeg(80, 80), ts=101.0)                # a capture ran: the view was a clip's size for a moment
        assert await src.next(0.1) is None and src.dropped == 1
        tab.deliver(_jpeg_split(400, 300), ts=102.0)
        assert (await src.next(0.1)) is not None
        assert src.facts()["dropped_frame_sizes"] == ["80x80"]
        await src.close()
    asyncio.run(go())


def test_a_frame_in_proportion_but_at_a_scale_the_page_cannot_have_is_dropped():
    tab = FakeTab()

    async def go():
        src = _source(tab)
        t = asyncio.ensure_future(src.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(200, 150))         # half size for a dpr 1 viewport, in proportion
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg_split(400, 300), ts=101.0)
        await t
        assert (await src.current()).img.shape[:2] == (300, 400)
        await src.close()
    asyncio.run(go())


# a blank frame ----------------------------------------------------------------------------------

def test_a_flat_first_frame_is_not_trusted_when_a_capture_of_the_region_shows_content(monkeypatch):
    tab = FakeTab()

    async def fake_capture(self):
        import numpy as np
        return visual.Frame(np.arange(300 * 400 * 3, dtype=np.uint8).reshape(300, 400, 3), 0.0, 1)
    monkeypatch.setattr(visual.FrameSource, "_capture", fake_capture)

    async def go():
        src = visual.FrameSource(tab, GEO, {"x": 0.0, "y": 0.0, "w": 400.0, "h": 300.0}, "auto")
        t = asyncio.ensure_future(src.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg(400, 300, (255, 255, 255)))
        await t
        return src
    src = asyncio.run(go())
    assert src.kind == "capture" and any("one flat colour" in n for n in src.notes), src.notes
    assert visual._HUBS == {}


def test_a_flat_first_frame_is_believed_when_the_capture_is_flat_too(monkeypatch):
    tab = FakeTab()

    async def fake_capture(self):
        import numpy as np
        return visual.Frame(np.full((300, 400, 3), 255, np.uint8), 0.0, 1)
    monkeypatch.setattr(visual.FrameSource, "_capture", fake_capture)

    async def go():
        src = _source(tab)
        t = asyncio.ensure_future(src.open())
        await asyncio.sleep(0.05)
        tab.deliver(_jpeg(400, 300, (255, 255, 255)))
        await t
        kind, px = src.kind, src.px_per_css
        await src.close()
        return kind, px
    assert asyncio.run(go()) == ("screencast", 1.0)


# the capture lock --------------------------------------------------------------------------------

def test_the_serial_capture_patch_is_applied_and_one_lock_serves_one_target():
    from nodriver.core.connection import Connection

    from mcp_stealth_chrome import server  # noqa: F401  (applies the patches on import)
    assert patches.status()["failed"] == {} and "serial_captures" in patches.status()["applied"]
    assert getattr(Connection.send, "_mcp_serial_capture", False)

    async def go():
        a = types.SimpleNamespace(target=types.SimpleNamespace(target_id="X"))
        b = types.SimpleNamespace(target=types.SimpleNamespace(target_id="X"))
        c = types.SimpleNamespace(target=types.SimpleNamespace(target_id="Y"))
        return patches.capture_lock(a) is patches.capture_lock(b), patches.capture_lock(a) is patches.capture_lock(c)
    assert asyncio.run(go()) == (True, False)


def test_the_lock_is_held_until_chrome_answers_when_the_caller_gives_up():
    async def go():
        conn = types.SimpleNamespace(target=types.SimpleNamespace(target_id="gives-up"))
        answers, order = [asyncio.Event(), asyncio.Event()], []

        def capture(i):
            async def run():
                order.append(f"start {i}")
                await answers[i].wait()
                order.append(f"answer {i}")
                return i
            return run
        first = asyncio.ensure_future(patches._capture_alone(conn, capture(0)))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        first.cancel()
        second = asyncio.ensure_future(patches._capture_alone(conn, capture(1)))
        await asyncio.sleep(0.02)
        assert first.cancelled() and order == ["start 0"], order     # gone for its caller, not for Chrome
        answers[0].set()
        answers[1].set()
        assert await asyncio.wait_for(second, 1) == 1
        assert order == ["start 0", "answer 0", "start 1", "answer 1"], order

        async def refused():
            raise RuntimeError("no")
        with pytest.raises(RuntimeError):
            await patches._capture_alone(conn, refused)
        assert not patches.capture_lock(conn).locked()
    asyncio.run(go())


def test_a_capture_never_answered_lets_the_lock_go_in_the_end(monkeypatch):
    monkeypatch.setattr(patches, "_CAPTURE_ANSWER_S", 0.05)

    async def go():
        conn = types.SimpleNamespace(target=types.SimpleNamespace(target_id="silent"))
        first = asyncio.ensure_future(patches._capture_alone(conn, asyncio.Event().wait))
        await asyncio.sleep(0.01)
        first.cancel()

        async def quick():
            return "ok"
        assert await asyncio.wait_for(patches._capture_alone(conn, quick), 1) == "ok"
    asyncio.run(go())


def test_a_capture_size_that_does_not_fit_its_clip_is_called_a_mismatch():
    from mcp_stealth_chrome import shot_region
    assert not shot_region.size_mismatch(160, 160, 160, 160)
    assert not shot_region.size_mismatch(161, 159, 160, 160)
    assert shot_region.size_mismatch(80, 80, 160, 160)
    assert shot_region.size_mismatch(1280, 713, 80, 80)
