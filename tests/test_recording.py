"""record_start / record_stop.

The unit tests run always (the repeat logic, the coordinate map, caption text, the engine fed
synthetic frames). The browser tests need MCP_E2E=1: headless, an ephemeral profile, a form page
served from loopback, a data folder of their own. They read the file back with cv2.VideoCapture,
so they check what a person would see, not what the server says about it.
"""
import base64
import http.server
import json
import math
import os
import sys
import stat
import threading
import time
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import recording as rec

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


# ── the constant-rate repeat logic ──────────────────────────────────────────────────────────

def test_a_held_picture_owns_every_frame_time_before_the_next_arrival():
    assert rec.repeat_count(0, 10, 0.35) == 4          # 0.0 0.1 0.2 0.3 are before 0.35
    assert rec.repeat_count(4, 10, 0.40) == 0          # 0.4 is not before 0.4
    assert rec.repeat_count(4, 10, 0.41) == 1
    assert rec.repeat_count(7, 10, 0.2) == 0           # already past it: never negative
    assert rec.repeat_count(0, 30, 1.0) == 30


def is_private(path) -> bool:
    """0600 where the OS keeps POSIX modes. Windows reports 0o666 for every file, so it cannot be checked there
    (the 0.38.0 CI failed on that alone)."""
    return sys.platform == "win32" or stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_the_repeat_counts_add_up_to_the_duration_at_any_arrival_pattern():
    for fps in (1, 10, 24, 30):
        arrivals = [0.0, 0.013, 0.31, 0.3101, 1.9, 2.0, 4.77]
        end = 6.05
        written = 0
        for t in arrivals[1:] + [end]:
            written += rec.repeat_count(written, fps, t)
        assert written == math.ceil(end * fps - 1e-9), (fps, written)


# ── viewport pixels to frame pixels ─────────────────────────────────────────────────────────

def meta(**kw):
    base = dict(device_width=1280.0, device_height=720.0, offset_top=0.0, page_scale_factor=1.0)
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_point_maps_by_the_frame_scale():
    assert rec.map_point(100, 50, meta(), 1280, 720) == (100, 50)
    assert rec.map_point(100, 50, meta(), 640, 360) == (50, 25)               # a halved frame
    assert rec.map_point(100, 50, meta(device_width=756.0), 1512, 938) == (200, 100)


def test_the_top_offset_and_the_page_scale_come_from_the_frame_metadata():
    assert rec.map_point(100, 50, meta(offset_top=40.0), 1280, 720) == (100, 90)
    assert rec.map_point(100, 50, meta(page_scale_factor=2.0), 1280, 720) == (200, 100)
    assert rec.map_point(10, 10, SimpleNamespace(), 800, 600) == (10, 10)      # no metadata: as is


# ── caption text never carries a secret ─────────────────────────────────────────────────────

SECRET = "hunter2-correct-horse"


@pytest.mark.parametrize("field", [
    {"type": "password", "label": "Your key"},
    {"type": "text", "name": "password"},
    {"type": "text", "id": "user_passwd"},
    {"type": "text", "label": "API key"},
    {"type": "text", "label": "Confirm password"},
    {"type": "text", "autocomplete": "cc-number", "label": "Number"},
    {"type": "text", "label": "Card number"},
    {"type": "text", "label": "CVV"},
    {"type": "text", "autocomplete": "one-time-code"},
    {"type": "text", "placeholder": "Enter your PIN"},
    {"type": "hidden"},
    None,                                    # a field that could not be read
    {},
])
@pytest.mark.parametrize("tool", ["fill", "type_text", "humanize_type", "paste_text"])
def test_a_secret_or_unreadable_field_never_shows_its_value(tool, field):
    args = {"value": SECRET} if tool == "fill" else {"text": SECRET}
    text = rec.caption_text(tool, args, field)
    assert text and SECRET not in text and "hunter" not in text, text


def test_an_ordinary_field_shows_a_value_cut_to_forty_characters():
    field = {"type": "email", "name": "email", "label": "Email"}
    assert rec.caption_text("fill", {"value": "john@example.com"}, field) == "Type into Email: john@example.com"
    long = rec.caption_text("fill", {"value": "x" * 100}, field)
    assert long == "Type into Email: " + "x" * 37 + "..." and len(long.split(": ")[1]) == 40


def test_a_label_wins_over_a_ref_id_and_a_ref_never_appears():
    field = {"type": "text", "name": "q1", "label": "Full name"}
    for text in (rec.caption_text("fill", {"ref": "e12", "value": "Ann"}, field),
                 rec.caption_text("click", {"ref": "e12"}, {"tag": "button", "text": "Sign in"}),
                 rec.caption_text("hover", {"ref": "e12"}, field)):
        assert "e12" not in text


def test_captions_for_the_common_steps():
    assert rec.caption_text("click", {"ref": "e1"}, {"tag": "button", "text": "Sign in"}) == 'Click "Sign in"'
    assert rec.caption_text("click_text", {"text": "Next"}) == 'Click "Next"'
    assert rec.caption_text("press_key", {"key": "Enter"}) == "Press Enter"
    assert rec.caption_text("select_option", {"label": "United Kingdom"}) == 'Select "United Kingdom"'
    assert rec.caption_text("check", {"ref": "e3"}, {"label": "Remember me"}) == 'Tick "Remember me"'
    assert rec.caption_text("fill_form", {"fields": [{"value": SECRET}]}) == "Fill in the form"
    assert rec.caption_text("evaluate", {"expression": "document.cookie"}) is None
    assert rec.caption_text("cookie_list", {}) is None


def test_a_label_loses_its_trailing_colon_and_spaces():
    field = {"type": "email", "label": "E-mail address:"}
    assert rec.caption_text("fill", {"value": "budi@example.com"}, field) == "Type into E-mail address: budi@example.com"
    assert rec.field_name({"label": "Name : \u00a0"}) == "Name"
    assert rec.field_name({"label": ":", "placeholder": "Your name"}) == "Your name"      # nothing left: the next key


def test_a_caption_starts_with_its_action_and_stays_until_the_next_one_starts(monkeypatch):
    import asyncio
    browser = object()
    r = SimpleNamespace(annotate=True, caption_mode="below", closing=False, tab=None, captions=[],
                        ev_lock=threading.Lock())
    monkeypatch.setattr(rec.BrowserState, "browser", browser, raising=False)
    monkeypatch.setitem(rec._ACTIVE, id(browser), r)

    async def run():
        first = await rec.begin_call("press_key", {"key": "Enter"})
        second = await rec.begin_call("press_key", {"key": "Tab"})       # straight after, as agents do
        return first, second

    t0 = time.monotonic()
    first, second = asyncio.run(run())
    (c1, c2) = r.captions
    assert t0 <= c1.start <= c2.start <= time.monotonic()               # each starts when its action does
    assert c1.until == c2.start and c2.until == float("inf")            # the first is replaced when the next starts
    rec.end_call(second)
    assert c2.end == pytest.approx(max(c2.start + rec.CAPTION_MIN_SECONDS, time.monotonic() + rec.CAPTION_HOLD_SECONDS),
                                   abs=0.2)
    assert not hasattr(rec, "CAPTION_QUEUE_SECONDS") and not hasattr(rec, "CAPTION_MAX_LAG_SECONDS")


def kinds(plan):
    return [(k, round(a, 2), round(b, 2)) for k, a, b in plan]


def test_a_still_stretch_is_kept_for_max_idle_and_the_rest_is_cut():
    plan, kept = rec.plan_stretch(0.0, 8.0, [], 0.0, 2.0)
    assert kinds(plan) == [("keep", 0.0, 2.0), ("cut", 2.0, 8.0)] and kept == 2.0
    assert kinds(rec.plan_stretch(0.0, 8.0, [], 0.0, 0.0)[0]) == [("keep", 0.0, 8.0)]       # 0 keeps real time
    # An idle run spread over several frames keeps max_idle in all, not per frame.
    plan1, kept = rec.plan_stretch(0.0, 1.5, [], 0.0, 2.0)
    plan2, kept = rec.plan_stretch(1.5, 3.0, [], kept, 2.0)
    assert kinds(plan1) == [("keep", 0.0, 1.5)] and kinds(plan2) == [("keep", 1.5, 2.0), ("cut", 2.0, 3.0)]


def test_a_caption_or_ring_inside_a_long_gap_keeps_its_whole_window():
    # 10 s on one picture; a caption starts at 6 s (its window is 1.5 s) and a ring at 6.2 s (0.6 s).
    acts = [(6.0, 6.0 + rec.CAPTION_MIN_SECONDS), (6.2, 6.2 + rec.RING_SECONDS)]
    plan, _ = rec.plan_stretch(0.0, 10.0, acts, 0.0, 2.0)
    assert kinds(plan) == [("keep", 0.0, 2.0), ("cut", 2.0, 6.0), ("keep", 6.0, 9.5), ("cut", 9.5, 10.0)]
    kept = sum(b - a for k, a, b in plan if k == "keep")
    assert kept == pytest.approx(5.5)


def test_the_video_follows_the_picture_with_the_cut_and_annotations_keep_their_place(tmp_path):
    r = engine(tmp_path, annotate=True)
    r.max_idle = 1.0
    base = 100.0
    r.started = base
    # A page that stays white for 10 s, then turns green. A caption starts at 5 s inside the gap, a
    # ring at 5.2 s.
    r.captions.append(rec._Caption(start=base + 5.0, text="Step", end=base + 6.5))
    r.clicks.append((base + 5.2, 160.0, 100.0))
    feed(r, [(base, (255, 255, 255)), (base + 10.0, (0, 200, 0))], end=base + 10.5)
    result = r._publish(base + 10.5)
    assert result["ok"] and result["session_s"] == pytest.approx(10.5, abs=0.01)
    frames = read_all(tmp_path / "out.mp4")
    # Kept: 0-1 (idle), 5.0-6.5 (the caption's window), 6.5-7.5 (idle again), 10.0-10.5 (after the
    # change). Cut: 1-5 and 7.5-10, which is 6.5 s in 2 places.
    assert result["idle_cuts"] == 2 and result["idle_cut_s"] == pytest.approx(6.5, abs=0.01)
    assert result["duration_s"] == pytest.approx(len(frames) / 10, abs=0.11) == pytest.approx(4.0, abs=0.11)
    bar = [caption_shown(f) for f in frames]
    ring = [ring_pixels(f, 160, 100) > 20 for f in frames]
    first_bar, first_ring = bar.index(True), ring.index(True)
    assert first_bar == 10 and first_ring == 12                 # 1.0 s of idle, then the caption, the ring 0.2 s later
    assert frames[first_bar][5, 5].min() > 235                  # still the white picture under the caption
    assert frames[first_bar][196, 5].min() > 235                # the page's last rows are not under the caption
    assert frames[-1][5, 5][1] > frames[-1][5, 5][0] + 100      # the last frames are the green page
    assert any("of idle time was cut in 2 place(s) (max_idle=1)" in n for n in result["notes"]), result["notes"]
    assert result["longest_gap_s"] == pytest.approx(10.0, abs=0.05)      # wall time between real changes


def test_zero_max_idle_keeps_real_time_and_says_nothing_was_cut(tmp_path):
    r = engine(tmp_path)
    feed(r, [(0.0, (255, 255, 255)), (6.0, (0, 200, 0))], end=6.5)
    result = r._publish(6.5)
    assert result["duration_s"] == pytest.approx(6.5, abs=0.11) and result["idle_cuts"] == 0
    assert result["idle_cut_s"] == 0 and not any("idle time" in n for n in result["notes"])


def grey_page(caret_x=None, glyph=False):
    import numpy as np
    img = np.full((633, 1280), 255, np.uint8)
    img[40:70, 20:320] = 235
    if caret_x is not None:
        img[45:65, caret_x:caret_x + 1] = 0                           # the blinking caret: 1 px by 20 px
    if glyph:
        img[48:62, 30:38] = 0                                         # one typed character: 8 px by 14 px
    return img


def test_a_blinking_caret_is_not_a_change_but_a_typed_character_is():
    off, on = grey_page(), grey_page(caret_x=300)
    assert not rec.is_real_change(on, off) and not rec.is_real_change(off, on)
    assert rec.is_real_change(grey_page(caret_x=40, glyph=True), off)
    assert not rec.is_real_change(off, off.copy())
    assert rec.is_real_change(off, off[:-1])                        # another size is always a change


def test_caret_frames_do_not_keep_an_idle_stretch_alive(tmp_path):
    import cv2
    import numpy as np
    r = engine(tmp_path)
    r.max_idle = 2.0

    def shot(caret):
        img = cv2.cvtColor(grey_page(caret_x=300 if caret else None), cv2.COLOR_GRAY2BGR)
        return base64.b64encode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()).decode()

    for i in range(20):                                              # 10 s of a caret blinking every 0.5 s
        t = i * 0.5
        r.received += 1
        r.last_arrival = t
        r.first_arrival = r.first_arrival if r.first_arrival is not None else t
        r._on_frame(t, shot(i % 2 == 0), meta(device_width=1280.0, device_height=633.0))
    r._finish_writing(10.0)
    r._release()
    result = r._publish(10.0)
    assert r.changes == 1, r.changes                                 # only the first frame counted
    assert result["idle_cut_s"] == pytest.approx(8.0, abs=0.3) and result["duration_s"] == pytest.approx(2.0, abs=0.2)
    assert result["longest_gap_s"] == pytest.approx(10.0, abs=0.01)


def test_a_single_key_is_not_named_because_it_may_land_in_a_password_field():
    assert rec.caption_text("press_key", {"key": "s"}) == "Press a key"
    assert rec.caption_text("press_key", {"key": "Control+a"}) == "Press Control+a"


def test_a_navigation_caption_drops_credentials_query_and_fragment():
    url = "https://user:pw@example.com/signup?token=abc123&x=1#access_token=zzz"
    text = rec.caption_text("navigate", {"url": url})
    assert text == "Open example.com/signup"
    assert "abc123" not in text and "pw" not in text and "zzz" not in text
    assert rec.caption_text("navigate", {"url": "example.com/a"}) == "Open example.com/a"


def test_caption_text_is_drawable_ascii():
    assert rec.ascii_text("Café 日本") == "Cafe ??"


# ── drawing ─────────────────────────────────────────────────────────────────────────────────

def ring_pixels(img, cx, cy, radius=45):
    import numpy as np
    x0, y0 = max(0, int(cx) - radius), max(0, int(cy) - radius)
    patch = img[y0:int(cy) + radius, x0:int(cx) + radius].astype(int)
    b, g, r = patch[..., 0], patch[..., 1], patch[..., 2]
    return int(np.count_nonzero((r >= 200) & (g >= 40) & (g <= 150) & (b <= 90)))


def test_the_ring_is_drawn_in_its_colour_around_the_point_and_the_caption_on_the_bottom():
    import numpy as np
    img = np.full((400, 800, 3), 255, np.uint8)
    rec.draw_ring(img, 300, 200, 0.1)
    assert ring_pixels(img, 300, 200) > 100
    rec.draw_caption(img, 'Click "Sign in"')
    assert img[-5, 5].tolist() != [255, 255, 255] and img[-5:, :].mean() < 140
    assert ring_pixels(np.full((400, 800, 3), 255, np.uint8), 300, 200) == 0


# ── the engine, fed synthetic frames, no browser ────────────────────────────────────────────

def caption_shown(frame) -> bool:
    """White caption letters in the strip below the page."""
    strip = rec.caption_strip_height(frame.shape[1])
    return int((frame[-strip:, :] > 200).all(axis=2).sum()) > 30


def jpeg_b64(colour, size=(320, 200)):
    import cv2
    import numpy as np
    img = np.zeros((size[1], size[0], 3), np.uint8)
    img[:] = colour
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    assert ok
    return base64.b64encode(buf.tobytes()).decode()


def engine(tmp_path, annotate=False, fps=10, caption_mode="below"):
    from mcp_stealth_chrome.helpers import private_staging
    import contextlib
    path = tmp_path / "out.mp4"
    tab = SimpleNamespace(target=SimpleNamespace(target_id="T1"))
    r = rec.Recording(browser=object(), tab=tab, session_key="s", instance_id="main", path=path, fps=fps,
                      max_width=1280, annotate=annotate, max_seconds=60, caption_mode=caption_mode)
    stack = contextlib.ExitStack()
    r.tmp = stack.enter_context(private_staging(path))
    r.staging = stack
    return r


def feed(r, schedule, end):
    """Run the worker steps for (arrival, colour) pairs, then the end, on this thread."""
    for t, colour in schedule:
        r.received += 1
        r.last_arrival = t
        r.first_arrival = r.first_arrival if r.first_arrival is not None else t
        r._on_frame(t, jpeg_b64(colour), meta(device_width=320.0, device_height=200.0))
    r._finish_writing(end)
    r._release()


def feed_sizes(r, schedule, end):
    for t, colour, size in schedule:
        r.received += 1
        r.last_arrival = t
        r.first_arrival = r.first_arrival if r.first_arrival is not None else t
        r._on_frame(t, jpeg_b64(colour, size), meta(device_width=float(size[0]), device_height=float(size[1])))
    r._finish_writing(end)
    r._release()


def read_all(path):
    import cv2
    cap = cv2.VideoCapture(str(path))
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    return frames


def test_the_file_has_a_constant_rate_and_each_picture_holds_until_the_next_arrives(tmp_path):
    r = engine(tmp_path)
    red, blue = (0, 0, 255), (255, 0, 0)
    feed(r, [(100.0, red), (100.55, blue)], end=101.0)       # red 0.55 s, blue 0.45 s
    result = r._publish(101.0)
    assert result["ok"], result
    frames = read_all(tmp_path / "out.mp4")
    assert len(frames) == r.written == 10 and result["frames_written"] == 10
    assert result["duration_s"] == 1.0 and result["frames_received"] == 2 and result["frames_dropped"] == 0
    reds = [f[100, 160, 2] > 150 and f[100, 160, 0] < 100 for f in frames]
    assert reds == [True] * 6 + [False] * 4                  # indices 0..5 are before 0.55
    if sys.platform != "win32":  # Windows keeps no POSIX mode bits
        assert (tmp_path / "out.mp4").stat().st_mode & 0o777 == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name != "out.mp4"]    # no staging file left


def test_one_frame_and_an_immediate_stop_still_writes_a_frame(tmp_path):
    r = engine(tmp_path)
    feed(r, [(5.0, (0, 255, 0))], end=5.0)
    result = r._publish(5.0)
    assert result["ok"] and result["frames_written"] == 1


def test_no_frames_is_an_error_and_leaves_no_file(tmp_path):
    r = engine(tmp_path)
    r._finish_writing(10.0)
    result = r._publish(10.0)
    assert result["ok"] is False and "no frame arrived" in result["error"]
    assert list(tmp_path.iterdir()) == []                    # not even a staging file


def test_record_stop_reports_a_recording_with_no_frames_as_an_error(tmp_path, monkeypatch):
    """The tool, not only the engine: a result with no frame is an Error reply, not JSON."""
    import asyncio
    from mcp_stealth_chrome.tools import record as tool
    r = engine(tmp_path)

    async def finish(reason):
        r._finish_writing(1.0)
        return r._publish(1.0)
    r.finish = finish
    monkeypatch.setattr(tool._rec, "active_for", lambda browser: r)
    reply = asyncio.run(tool.record_stop())
    assert reply.startswith("Error: record_stop:") and "no frame arrived" in reply, reply
    assert list(tmp_path.iterdir()) == []


def test_a_writer_failure_is_an_error_and_keeps_no_file(tmp_path):
    r = engine(tmp_path)
    r.written = 3
    r.worker_error = "RuntimeError: boom"
    result = r._publish(1.0)
    assert result["ok"] is False and "boom" in result["error"] and "no file was kept" in result["error"]
    assert list(tmp_path.iterdir()) == []


def test_the_longest_gap_is_reported_with_a_note_when_long(tmp_path):
    r = engine(tmp_path)
    r.first_arrival, r.max_gap, r.max_gap_at = 0.0, 4.2, 1.5
    feed(r, [(0.0, (9, 9, 9)), (4.2, (200, 200, 200))], end=4.3)
    r.last_arrival = 4.2
    result = r._publish(4.3)
    assert result["longest_gap_s"] == 4.2 and result["longest_gap_at_s"] == 1.5
    assert any("picture did not change for 4.2 s" in n for n in result["notes"]), result["notes"]


def test_frames_of_another_size_are_scaled_and_said(tmp_path):
    r = engine(tmp_path)
    feed_sizes(r, [(1.0, (0, 0, 255), (320, 200)), (1.3, (0, 255, 0), (160, 100))], end=1.6)
    result = r._publish(1.6)
    assert result["ok"] and r.resized == 1 and (result["width"], result["height"]) == (320, 200)
    assert any("another size" in n for n in result["notes"]), result["notes"]
    assert all(f.shape[:2] == (200, 320) for f in read_all(tmp_path / "out.mp4"))


def test_captions_over_draw_a_bar_on_the_page_only_while_a_caption_shows(tmp_path):
    r = engine(tmp_path, annotate=True, caption_mode="over")
    base = 100.0
    r.captions.append(rec._Caption(start=base + 0.1, text='Click "Go"', end=base + 0.8))
    feed(r, [(base, (255, 255, 255))], end=base + 1.2)
    result = r._publish(base + 1.2)
    frames = read_all(tmp_path / "out.mp4")
    assert result["caption_strip_px"] == 0 and result["height"] == 200 == frames[0].shape[0]
    assert result["annotations"]["captions_mode"] == "over" and result["annotations"]["captions"] == 1
    assert caption_shown(frames[1]) and frames[1][-5:, :].mean() < 140      # the bar is over the page's last rows
    assert frames[0][-5:, :].mean() > 240 and frames[10][-5:, :].mean() > 240   # and gone before and after


def test_captions_off_add_no_caption_and_no_strip_but_keep_the_rings(tmp_path, monkeypatch):
    import asyncio
    r = engine(tmp_path, annotate=True, caption_mode="off")
    browser = object()
    monkeypatch.setattr(rec.BrowserState, "browser", browser, raising=False)
    monkeypatch.setitem(rec._ACTIVE, id(browser), r)
    assert asyncio.run(rec.begin_call("press_key", {"key": "Enter"})) is None and r.captions == []
    base = 100.0
    r.clicks.append((base + 0.3, 160.0, 100.0))
    feed(r, [(base, (255, 255, 255))], end=base + 1.2)
    result = r._publish(base + 1.2)
    frames = read_all(tmp_path / "out.mp4")
    assert result["caption_strip_px"] == 0 and result["height"] == 200 == frames[0].shape[0]
    assert result["annotations"]["captions_mode"] == "off" and result["annotations"]["click_rings"] == 1
    assert ring_pixels(frames[5], 160, 100) > 20 and all(f[-5:, :].mean() > 240 for f in frames)   # no bar


def test_record_start_refuses_an_unknown_caption_mode():
    import asyncio
    with pytest.raises(rec.RecordingError, match="captions must be one of below, over, off, not 'side'"):
        asyncio.run(rec.start(SimpleNamespace(), fps=10, max_width=1280, annotate=True, max_seconds=60,
                              filename=None, captions="side"))


def test_annotations_are_drawn_by_time_and_counted(tmp_path):
    r = engine(tmp_path, annotate=True)
    base = 100.0
    r.captions.append(rec._Caption(start=base + 0.1, text='Click "Go"', end=base + 0.8))
    r.clicks.append((base + 0.3, 160.0, 100.0))
    feed(r, [(base, (255, 255, 255))], end=base + 1.2)
    result = r._publish(base + 1.2)
    ann = result["annotations"]
    assert ann["click_rings"] == 1 and ann["captions"] == 1
    kinds = {e["kind"]: e for e in ann["log"]}
    assert kinds["click"]["frame_x"] == 160.0 and kinds["caption"]["text"] == 'Click "Go"'
    frames = read_all(tmp_path / "out.mp4")
    ring = [ring_pixels(f, 160, 100) for f in frames]
    assert ring[0] == 0 and ring[2] == 0                      # before the press (t 0.0, 0.2)
    assert ring[3] > 20 and ring[8] > 20                      # 0.3 .. 0.8 shows it
    assert ring[10] == 0                                      # 1.0 s: 0.6 s after the press is over
    assert caption_shown(frames[1]) and not caption_shown(frames[0])   # the caption from 0.1 s
    assert not caption_shown(frames[10])                      # and gone after 0.8 s
    # The strip is added below the page (200 rows), so the page is whole in every frame.
    assert frames[1].shape[0] == 200 + rec.caption_strip_height(320) == result["height"]
    assert result["caption_strip_px"] == rec.caption_strip_height(320)
    assert frames[1][197, 5].min() > 235


def test_the_ack_is_sent_for_every_frame_even_one_the_queue_drops():
    sent = []

    class Tab:
        target = SimpleNamespace(target_id="T")

        def send(self, cmd):
            sent.append(cmd)

            async def done():
                return None
            return done()

    import asyncio
    r = rec.Recording(browser=object(), tab=Tab(), session_key="s", instance_id="main",
                      path=None, fps=10, max_width=1280, annotate=False, max_seconds=60)

    async def go():
        for i in range(rec.QUEUE_FRAMES + 5):
            r.on_frame(SimpleNamespace(session_id=i, data="x", metadata=meta()))
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert len(sent) == rec.QUEUE_FRAMES + 5
    assert r.received == rec.QUEUE_FRAMES + 5 and r.dropped == 5


# ── the server surface, through a real client ───────────────────────────────────────────────

FORM = b"""<!doctype html><title>Sign up</title><body style="margin:0;font-family:sans-serif;background:#fff">
<h2 style="margin:20px">Create account</h2>
<form id=f style="margin:20px" onsubmit="event.preventDefault();document.body.style.background='#d8f5d8';
document.getElementById('msg').textContent='Thanks!'">
<p><label for=email>Email</label><br><input id=email name=email style="width:300px"></p>
<p><label for=pw>Password</label><br><input id=pw name=password type=password style="width:300px"></p>
<p><button id=go type=submit style="width:120px;height:40px;background:#2060c0;color:#fff;border:0">Sign up</button></p>
</form><div id=msg style="margin:20px;font-size:28px"></div></body>"""
MOVING = b"""<!doctype html><title>Moving</title><body style="margin:0;background:#fff">
<div id=b style="width:200px;height:120px;margin:30px"></div><script>
let n = 0; setInterval(() => { document.getElementById('b').style.background = 'hsl(' + (n += 17) % 360 + ',60%,60%)'; }, 40);
</script></body>"""


class Pages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        body = MOVING if self.path.startswith("/moving") else FORM
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port
    srv.shutdown()


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("recording-data")


@pytest.fixture
def mcp(site, data_dir):
    """A fresh headless browser per test: a recording is per browser, and a test that closes it must not
    leave the next one without."""
    from _protocol import SAFE_ARGS, Client
    env = {"MCP_STEALTH_DATA_DIR": str(data_dir), "MCP_STEALTH_SETTINGS": str(data_dir / "settings.json"),
           "MCP_STEALTH_ADBLOCK_DIR": str(data_dir / "adblock")}
    client = Client(env=env)
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def stop_json(reply):
    assert not reply.failed, reply.text
    return json.loads(reply.text)


def first_ring_frame(frames, fx, fy, start, stop):
    for i in range(max(0, start), min(len(frames), stop)):
        if ring_pixels(frames[i], fx, fy) > 20:
            return i
    return None


@e2e
def test_a_form_tutorial_is_a_playable_file_that_agrees_with_its_result(mcp, site, data_dir):
    import cv2
    base = f"http://localhost:{site}"
    started = json.loads(mcp.call("record_start", fps=10, filename="tutorial.mp4").text)
    assert started["recording"] and started["first_frame_arrived"] is True, started
    steps = [("navigate", dict(url=base + "/?utm=secretquery")),
             ("fill", dict(selector="#email", value="john@example.com")),
             ("fill", dict(selector="#pw", value=SECRET)),
             ("click", dict(selector="#go"))]
    for name, args in steps:
        assert not mcp.call(name, **args).failed
        time.sleep(0.7)                                      # an agent takes a moment between steps
    time.sleep(0.8)
    out = stop_json(mcp.call("record_stop"))
    path = out["path"]
    assert path == str(data_dir / "recordings" / "tutorial.mp4") and os.path.getsize(path) == out["bytes"] > 0
    if sys.platform != "win32":  # Windows keeps no POSIX mode bits
        assert is_private(path)
    assert out["codec"] in ("avc1", "mp4v") and out["readable"] is True
    assert out["start_url"] == "about:blank" and out["end_url"] == base + "/?utm=secretquery"
    # The numbers agree with the file.
    cap = cv2.VideoCapture(path)
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    assert fps == 10 and len(frames) == out["frames_written"] == out["frames_in_file"]
    assert abs(len(frames) - out["duration_s"] * out["fps"]) <= 1
    assert out["frames_received"] > 3 and out["frames_dropped"] == 0
    assert frames[0].shape[1] == out["width"] and frames[0].shape[0] == out["height"]
    # The page changed: a frame after the submit differs from one before it.
    before, after = frames[2], frames[-1]
    assert abs(int(before[100, 900, 2]) - int(after[100, 900, 2])) > 10, "the page's colour did not change"
    # Captions: shown, in plain words, and never the secret.
    log = out["annotations"]["log"]
    captions = [e["text"] for e in log if e["kind"] == "caption"]
    assert "Open localhost:%d" % site in captions
    assert "Type into Email: john@example.com" in captions
    assert "Type into Password (hidden)" in captions
    assert 'Click "Sign up"' in captions
    assert SECRET not in json.dumps(out) and "secretquery" not in json.dumps(out["annotations"])
    # The ring: absent just before the press, present at the mapped point just after.
    click = next(e for e in log if e["kind"] == "click")
    fx, fy = click["frame_x"], click["frame_y"]
    index = round(click["t_s"] * 10)
    assert ring_pixels(frames[max(0, index - 2)], fx, fy) == 0
    seen = first_ring_frame(frames, fx, fy, index, index + 3)
    assert seen is not None, "no ring at the mapped click point after the press"
    assert out["annotations"]["click_rings"] == 1 and out["annotations"]["captions"] >= 4
    # The caption bar is on the frames at the time of the click caption.
    c = next(e for e in log if e["kind"] == "caption" and e["text"].startswith("Click"))
    assert frames[round(c["t_s"] * 10)][-8:, 10:-10].mean() < 150
    # Stopped: nothing is left running, and a second stop is an error.
    assert mcp.call("record_stop").failed


@e2e
def test_without_annotate_the_frames_carry_no_ring_and_no_bar(mcp, site):
    base = f"http://localhost:{site}"
    assert not mcp.call("record_start", annotate=False).failed
    mcp.call("navigate", url=base + "/")
    time.sleep(0.5)
    mcp.call("click", selector="#go")
    time.sleep(0.8)
    out = stop_json(mcp.call("record_stop"))
    frames = read_all(out["path"])
    assert out["annotations"]["enabled"] is False and out["annotations"]["click_rings"] == 0
    # The first frames are Chrome's own dark start-up paint of the blank tab; the page comes after.
    means = [round(float(f[-8:, 10:-10].mean())) for f in frames[4:]]
    assert means and min(means) > 100, means
    assert max(ring_pixels(f, 80, 198) for f in frames) == 0


@e2e
def test_a_press_through_mouse_click_xy_is_ringed_at_the_viewport_point(mcp, site):
    base = f"http://localhost:{site}"
    mcp.call("navigate", url=base + "/")
    assert not mcp.call("record_start").failed
    time.sleep(0.6)
    assert not mcp.call("mouse_click_xy", x=600, y=300).failed
    time.sleep(0.9)
    out = stop_json(mcp.call("record_stop"))
    frames = read_all(out["path"])
    click = next(e for e in out["annotations"]["log"] if e["kind"] == "click")
    assert (click["viewport_x"], click["viewport_y"]) == (600.0, 300.0)
    index = round(click["t_s"] * 10)
    assert first_ring_frame(frames, click["frame_x"], click["frame_y"], index, index + 3) is not None


@e2e
def test_frames_keep_coming_from_a_moving_page_across_a_cross_site_navigation(mcp, site):
    """Without the acknowledgement Chrome stops sending after a few frames."""
    assert not mcp.call("record_start", annotate=False).failed
    mcp.call("navigate", url=f"http://localhost:{site}/moving")
    time.sleep(1.5)
    mcp.call("navigate", url=f"http://127.0.0.1:{site}/moving")
    time.sleep(1.5)
    out = stop_json(mcp.call("record_stop"))
    assert out["frames_received"] > 25, out
    assert out["longest_gap_s"] < 1.0, out
    frames = read_all(out["path"])
    late = frames[len(frames) * 3 // 4: len(frames) * 3 // 4 + 6]
    assert any((late[0] != f).any() for f in late[1:]), "the last quarter of the video is frozen"


@e2e
def test_starting_twice_names_the_first_and_stopping_with_none_is_an_error(mcp):
    assert mcp.call("record_stop").failed
    first = json.loads(mcp.call("record_start", filename="first.mp4").text)
    again = mcp.call("record_start", filename="second.mp4")
    assert again.failed and first["path"] in again.text, again.text
    assert not mcp.call("record_stop").failed
    assert mcp.call("record_stop").failed


@e2e
def test_bad_arguments_are_refused_and_start_nothing(mcp, data_dir):
    for args in ({"fps": 61}, {"fps": 0}, {"max_seconds": 1801}, {"max_seconds": 0}, {"max_width": 100},
                 {"filename": "../x.mp4"}, {"filename": "a/b.mp4"}, {"filename": "x.gif"},
                 {"max_idle": 0.4}, {"max_idle": 61}, {"max_idle": -1}):
        reply = mcp.call("record_start", **args)
        assert reply.failed, (args, reply.text)
    assert mcp.call("record_stop").failed                    # none of them started


@e2e
def test_closing_the_browser_while_recording_finalizes_and_names_the_file(mcp, site):
    mcp.call("navigate", url=f"http://localhost:{site}/")
    started = json.loads(mcp.call("record_start", filename="closed.mp4").text)
    time.sleep(0.8)
    closed = mcp.call("browser_close", _timeout=40)
    assert not closed.failed and started["path"] in closed.text and "recording" in closed.text, closed.text
    assert os.path.getsize(started["path"]) > 0 and read_all(started["path"])
    out = stop_json(mcp.call("record_stop"))                 # the summary is still there, once
    assert out["stopped_by"] == "browser_closed" and out["path"] == started["path"]
    assert any("browser was closed" in n for n in out["notes"])


@e2e
def test_the_limit_stops_and_saves_by_itself_and_says_so_on_the_next_result(mcp, site):
    mcp.call("navigate", url=f"http://localhost:{site}/")
    started = json.loads(mcp.call("record_start", max_seconds=2, filename="limit.mp4").text)
    time.sleep(3.2)
    nxt = mcp.call("get_url")
    assert "stopped by itself at max_seconds=2" in nxt.text, nxt.text
    assert os.path.getsize(started["path"]) > 0
    out = stop_json(mcp.call("record_stop"))
    assert out["stopped_by"] == "max_seconds" and 1.5 <= out["duration_s"] <= 2.6, out
    assert any("max_seconds=2" in n for n in out["notes"])
    assert mcp.call("record_stop").failed



@e2e
def test_a_tab_closed_during_the_recording_is_said_and_the_video_stops_there(mcp, site):
    mcp.call("navigate", url=f"http://localhost:{site}/")
    assert not mcp.call("record_start", annotate=False).failed
    time.sleep(0.8)
    assert not mcp.call("tab_new", url=f"http://localhost:{site}/").failed
    assert not mcp.call("tab_close", index=0).failed
    time.sleep(2.0)
    out = stop_json(mcp.call("record_stop"))
    assert out["end_url"] is None and out["duration_s"] < 2.0, out
    assert any("closed or lost" in n for n in out["notes"]), out["notes"]


@e2e
def test_a_long_pause_is_cut_and_the_next_steps_ring_and_caption_sit_on_the_right_frames(mcp, site):
    base = f"http://localhost:{site}"
    assert not mcp.call("navigate", url=base + "/").failed
    assert not mcp.call("record_start", filename="pause.mp4", max_idle=1.0).failed
    assert not mcp.call("fill", selector="#email", value="john@example.com").failed
    time.sleep(6.0)                                           # an agent thinking
    assert not mcp.call("click", selector="#go").failed
    time.sleep(0.9)
    out = stop_json(mcp.call("record_stop"))
    frames = read_all(out["path"])
    assert out["max_idle"] == 1.0 and out["idle_cuts"] >= 1 and out["idle_cut_s"] >= 3.0, out
    assert out["session_s"] - out["duration_s"] == pytest.approx(out["idle_cut_s"], abs=0.5), out
    assert out["duration_s"] < out["session_s"] - 3.0 and out["duration_s"] == pytest.approx(len(frames) / 10, abs=0.15)
    assert out["longest_gap_s"] >= 5.0                        # wall time between real changes, not the video's
    assert any("of idle time was cut" in n and "max_idle=1" in n for n in out["notes"]), out["notes"]
    log = out["annotations"]["log"]
    click = next(e for e in log if e["kind"] == "click")
    caption = next(e for e in log if e["kind"] == "caption" and e["text"].startswith("Click"))
    index = round(click["t_s"] * 10)
    assert first_ring_frame(frames, click["frame_x"], click["frame_y"], index, index + 3) is not None
    assert frames[round(caption["t_s"] * 10)][-8:, 10:-10].mean() < 150
    # The page's change (green) comes only after the click, so it is in the last frames, not before.
    assert frames[0][100, 900, 1] > 200 and frames[0][100, 900, 0] > 200
    assert frames[-1][100, 900, 0] < frames[-1][100, 900, 1]
    assert frames[index - 1][100, 900, 0] > 200 or index < 1
    # And the same pause with max_idle=0 keeps real time.
    assert not mcp.call("navigate", url=base + "/").failed
    assert not mcp.call("record_start", filename="real.mp4", max_idle=0).failed
    time.sleep(3.0)
    real = stop_json(mcp.call("record_stop"))
    assert real["idle_cuts"] == 0 and real["duration_s"] == pytest.approx(real["session_s"], abs=0.5)


def test_a_row_more_or_less_from_rounding_is_no_window_resize(tmp_path):
    r = engine(tmp_path)
    feed_sizes(r, [(1.0, (0, 0, 255), (960, 609)), (1.3, (0, 255, 0), (960, 608)), (1.5, (255, 0, 0), (960, 610))], end=1.7)
    result = r._publish(1.7)
    assert result["ok"] and r.resized == 0 and not any("another size" in n for n in result["notes"]), result["notes"]
