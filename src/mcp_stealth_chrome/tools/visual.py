"""wait_for_pixel and screenshot_burst: a closed loop on what the screen shows, on the server.

The engine is visual.py (the frame source, the searches). Both tools read frames of a region of
the viewport and say which source they used and how many ms a frame took. Stream mode is
pixel_stream.py, and sending the key or click is pixel_press.py.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Literal, Optional

from .. import server as _srv
from .. import sweep as sweeping
from .. import visual
from .._app import mcp
from .. import held_input, image_output as _image_output
from ..helpers import confined_output_path, err, ok, select_tab, ts_filename, write_private
from ..humanize import move_pointer
from ..pixel_press import key_params, press_on_detection
from ..pixel_stream import STREAM_REGION_KEYS, stream_wait
from ..state import EXPORT_DIR, SCREENSHOT_DIR
from ..visual import FrameSource, VisualError, check_int


# ── wait_for_pixel ────────────────────────────────────────────────────────

def _split_region_actions(regions: list) -> tuple[list, list[tuple[Optional[str], bool]]]:
    """regions without their action keys, and per box (then_key, then_click). A box takes one action."""
    clean, actions = [], []
    for i, r in enumerate(regions):
        stream_only = [k for k in STREAM_REGION_KEYS if k in r]
        if stream_only:
            raise VisualError(f"regions[{i}] has {stream_only}, which are for stream mode: give duration_ms; "
                              f"nothing was waited for")
        actions.append(visual.box_action(r.get("then_key"), r.get("then_click", False), f"regions[{i}]"))
        clean.append({k: v for k, v in r.items() if k not in ("then_key", "then_click")})
    return clean, actions


def _check_wait_args(a: SimpleNamespace) -> tuple[Any, list[tuple[Optional[str], bool]], Optional[tuple]]:
    """Refuse what cannot be done. Returns (regions without action keys, action per box, the colour as rgb)."""
    if a.condition not in ("changed", "color", "gone", "stable"):
        raise VisualError(f"condition must be changed, color, gone or stable, got {a.condition!r}")
    visual.check_source(a.source)
    if a.require not in ("any", "all"):
        raise VisualError(f"require must be any or all, got {a.require!r}")
    visual.check_args(a, "tolerance threshold min_pixels stable_ms timeout_ms min_area max_objects press_after_ms")
    if not isinstance(a.components, bool) or not isinstance(a.then_click, bool):
        raise VisualError("components and then_click must be true or false")
    if a.regions is not None and a.region is not None:
        raise VisualError("give region or regions, not both")
    if a.on_timeout not in ("error", "result"):
        raise VisualError(f"on_timeout must be error or result, got {a.on_timeout!r}")
    regions, actions = a.regions, []
    if regions is not None:
        visual.check_regions(regions)
        regions, actions = _split_region_actions(regions)
    per_region_action = any(k or c for k, c in actions)
    if per_region_action and (a.then_key or a.then_click):
        raise VisualError("give the top-level then_key / then_click or the ones inside regions, not both")
    if a.condition == "stable" and (a.components or regions is not None or a.then_key or a.then_click):
        raise VisualError("components, regions, then_key and then_click need a place to look at: "
                          "use condition 'changed' or 'color' (stable has no position)")
    if a.condition == "stable" and a.stable_ms < 1:
        raise VisualError("stable_ms must be at least 1 for condition 'stable'")
    if a.condition == "gone" and (a.then_click or any(c for _k, c in actions)):
        raise VisualError("then_click needs a place to click, and a colour that is gone has none: use then_key, "
                          "or a click step after this one")
    if a.condition == "gone" and a.press_after_ms is not None:
        raise VisualError("press_after_ms counts from the frame that met the condition; 'gone' is met by time "
                          "passing. Use stable_ms: how long the colour must stay away before the key")
    if a.then_key and a.then_click:
        raise VisualError("give then_key or then_click, not both")
    if a.press_after_ms is not None and not (a.then_key or a.then_click or per_region_action):
        raise VisualError("press_after_ms times a press: give then_key or then_click with it")
    rgb = None
    if a.condition in ("color", "gone"):
        if a.color is None:
            raise VisualError(f"condition {a.condition!r} needs color, as '#rrggbb'")
        rgb = visual.parse_color(a.color)
    elif a.color is not None:
        raise VisualError(f"color is only for conditions 'color' and 'gone', not {a.condition!r}; "
                          f"nothing was waited for")
    return regions, actions, rgb


@dataclass
class _Watch:
    """What the wait saw. `met` is the stats of the box that ended it, None on a miss."""
    frame: Any
    met: Optional[dict]
    per: list
    best: int
    frames: int
    held: bool              # the frame that was judged last had already arrived when it was looked at
    last_change: float
    hits: list = field(default_factory=list)    # per box, whether it met on the last judged frame
    seen: bool = False      # gone: the colour was there on some judged frame


def _gone_boxes(a: SimpleNamespace, w: _Watch, since: list) -> Optional[dict]:
    """Condition 'gone': each box counts from the first frame without the colour, and one frame with it
    starts that box again. Returns the stats of the box that ends the wait, or None. `since` is per box."""
    now = time.monotonic()
    for i, st in enumerate(w.per):
        if st["pixels"] >= a.min_pixels:
            since[i], w.seen = None, True
        elif since[i] is None:
            since[i] = now
    w.hits = [s is not None and now - s >= a.stable_ms / 1000.0 for s in since]
    if not (all(w.hits) if a.require == "all" else any(w.hits)):
        return None
    i = w.hits.index(True)
    return {"pixels": w.per[i]["pixels"], "gone_for_ms": round((now - since[i]) * 1000)}


async def _watch_pixels(a: SimpleNamespace, src: Any, first: Any, deadline: float, rects: list[dict],
                        rgb: Optional[tuple]) -> _Watch:
    """Judge frames until the condition holds or the deadline passes."""
    condition, threshold, min_pixels = a.condition, a.threshold, a.min_pixels
    w = _Watch(frame=first, met=None, per=[], best=0, frames=1, held=True, last_change=time.monotonic())
    extra, ref, slices = 0, first.img, None
    since: list = [None] * len(rects)       # gone: when each box lost the colour
    judged: Any = None
    while True:
        now = time.monotonic()
        if condition == "stable":
            if w.frame is not first:
                n = int(visual.diff_mask(ref, w.frame.img, threshold).sum())
                w.best = max(w.best, n)
                if n >= min_pixels:
                    ref, w.last_change = w.frame.img, time.monotonic()
            if time.monotonic() - w.last_change >= a.stable_ms / 1000.0:
                w.met = {"pixels": 0, "stable_for_ms": round((time.monotonic() - w.last_change) * 1000)}
                return w
        elif condition in ("color", "gone") or w.frame is not first:
            if slices is None:
                slices = visual.region_slices(rects, src, w.frame.img.shape)
            if judged is not w.frame:
                judged = w.frame
                w.per = [visual.box_stats(src, w.frame.img, ref, part, rgb=rgb, tolerance=a.tolerance,
                                          threshold=threshold, components=a.components, min_area=a.min_area,
                                          max_objects=a.max_objects) for part in slices]
                w.best = max(w.best, max(st["pixels"] for st in w.per))
            if condition == "gone":
                w.met = _gone_boxes(a, w, since)
            else:
                w.hits = [st["pixels"] >= min_pixels for st in w.per]
                if (all(w.hits) if a.require == "all" else any(w.hits)):
                    w.met = w.per[w.hits.index(True)] if a.require == "any" else w.per[0]
            if w.met is not None:
                return w
        if now >= deadline:
            if condition != "stable" and extra < 3 and src.has_unseen():
                # a frame that reached the server but was not looked at: judge it before giving up
                nxt = await src.next(0.0)
                if nxt is not None:
                    w.frame, w.frames, w.held, extra = nxt, w.frames + 1, True, extra + 1
                    continue
            return w
        wait = deadline - now
        if condition == "stable":
            wait = min(wait, max(0.001, w.last_change + a.stable_ms / 1000.0 - time.monotonic()))
        elif condition == "gone":
            # A screen that holds still sends no frame, so a running count has to end the wait itself.
            due = [s + a.stable_ms / 1000.0 - time.monotonic()
                   for s, hit in zip(since, w.hits) if s is not None and not hit]
            wait = min([wait] + [max(0.001, d) for d in due])
        asked = time.monotonic()
        nxt = await src.next(wait)
        if nxt is not None:
            w.frame, w.frames, w.held = nxt, w.frames + 1, nxt.t <= asked
        elif condition != "stable" and time.monotonic() >= deadline:
            return w


async def _press_after_met(a: SimpleNamespace, tab_obj: Any, watch: _Watch, top_key: Optional[dict],
                           region_keys: list, actions: list, detected_at: float) -> tuple[Optional[dict], list[dict]]:
    """(`pressed` for the top-level action, `pressed_regions` for the boxes' own actions)."""
    met = watch.met
    if met is None:
        return None, []

    def point(st: dict) -> tuple:
        target = (st["objects"][0] if st.get("objects") else st)
        return target["x"], target["y"]

    gone = a.condition == "gone"        # no place on the screen, and only keys to send
    if top_key is not None or a.then_click:
        return await press_on_detection(tab_obj, top_key, a.then_key, a.then_click,
                                        (0, 0) if gone else point(met), watch.frame,
                                        detected_at, a.press_after_ms), []
    out: list[dict] = []
    for i, st in enumerate(watch.per):
        key_name, click = actions[i] if actions else (None, False)
        if not watch.hits[i] or not (key_name or click):
            continue
        one = await press_on_detection(tab_obj, region_keys[i], key_name, click,
                                       (0, 0) if gone else point(st), watch.frame,
                                       detected_at, a.press_after_ms if not out else None)
        out.append({"index": i, **one})
    return None, out


def _region_rows(rects: list[dict], watch: _Watch) -> list[dict]:
    return [{"index": i, "region": {k: round(v, 2) for k, v in rects[i].items()},
             "met": watch.hits[i], **st} for i, st in enumerate(watch.per)]


def _never_there(a: SimpleNamespace, watch: _Watch) -> list[str]:
    """'gone' holds at once for a colour that was never on the screen: a wrong colour reads as a clear road."""
    if a.condition != "gone" or watch.seen:
        return []
    return [f"{a.color} was not in the region on any frame of this wait, so nothing was seen to go away: if it "
            f"should have been there, check color, tolerance ({a.tolerance}) and region"]


def _miss_reply(a: SimpleNamespace, watch: _Watch, facts: dict, notes: list[str], waited: int,
                rects: list[dict]) -> str:
    condition, timeout_ms, multi = a.condition, a.timeout_ms, a.regions is not None
    best, frame, frames = watch.best, watch.frame, watch.frames
    if condition == "changed":
        what = f"the region never differed by more than {a.threshold} in {a.min_pixels} pixels (most seen: {best})"
    elif condition == "color":
        what = f"{a.color} (tolerance {a.tolerance}) never covered {a.min_pixels} pixels (most seen: {best})"
    elif condition == "gone":
        now_px = max((st["pixels"] for st in watch.per), default=0)
        what = (f"{a.color} (tolerance {a.tolerance}) never stayed under {a.min_pixels} pixels for {a.stable_ms} ms "
                f"({now_px} pixels on the last frame, {best} at most)")
    else:
        what = (f"the region kept changing (a change of up to {best} pixels was seen; "
                f"{round((time.monotonic() - watch.last_change) * 1000)} ms since the last one)")
    if a.components and condition != "stable":
        what += f"; objects under {a.min_area} CSS px squared are ignored"
    if facts["source"] == "screencast" and frame.age_ms > 500:
        notes.append(f"frame_age_ms is {round(frame.age_ms)}: a screencast sends a frame only when the screen "
                     f"changes, so a still screen sends none and the newest frame is old but is what the "
                     f"screen shows now")
    if a.on_timeout == "result":
        body: dict = {"met": False, "timed_out": True, "condition": condition, "most_seen": best,
                      "timeout_ms": timeout_ms, "waited_ms": waited, "frames": frames, **facts,
                      "frame_age_ms": round(frame.age_ms, 1), "frame_age_from": "reached_the_server", "reason": what}
        if multi:
            body["regions"] = _region_rows(rects, watch)
            body["require"] = a.require
        if notes:
            body["notes"] = notes
        return ok(json.dumps(body))
    if multi:
        where = f" Searched {len(rects)} boxes, not the whole viewport."
    elif a.region is None:
        where = " The whole viewport was searched."
    else:
        where = (" Only the given region was searched: if the target may have moved out of it, "
                 "leave region out to search the whole viewport.")
    per_f = "" if facts["ms_per_frame"] is None else ", %s ms a frame" % facts["ms_per_frame"]
    return err(f"wait_for_pixel: condition {condition!r} not met within {timeout_ms} ms: {what}. "
               f"{frames} frame{'s' if frames != 1 else ''} sampled from the {facts['source']}{per_f}."
               + where + (" " + " ".join(notes) if notes else ""))


def _wait_notes(facts: dict, geo: dict, waited: int, timeout_ms: int, setup_ms: int) -> list[str]:
    notes = []
    if visual.masked_drop_note(facts):
        notes.append(visual.masked_drop_note(facts))
    if facts.get("dropped_frames"):
        notes.append(f"{facts['dropped_frames']} screencast frame(s) of size "
                     f"{', '.join(facts['dropped_frame_sizes'])} were dropped: their pixels do not map to the "
                     f"{round(float(geo['innerW']))}x{round(float(geo['innerH']))} viewport (a resize, a "
                     f"scrollbar or a frame from before an emulation change); the next frame was used")
    if waited > timeout_ms:
        notes.append(f"waited_ms is {waited - timeout_ms} ms over timeout_ms: opening the frame source and "
                     f"reading its first frame took {setup_ms} ms, which counts in timeout_ms")
    return notes


@mcp.tool()
async def wait_for_pixel(
    region: Optional[dict] = None,
    condition: Literal["changed", "color", "gone", "stable"] = "changed",
    color: Optional[str] = None,
    tolerance: int = 30,
    threshold: int = 30,
    min_pixels: int = 4,
    stable_ms: int = 300,
    timeout_ms: int = 10000,
    source: Literal["auto", "screencast", "capture"] = "auto",
    tab: Optional[int] = None,
    components: bool = False,
    min_area: int = 20,
    max_objects: int = 20,
    regions: Optional[list] = None,
    require: Literal["any", "all"] = "any",
    then_key: Optional[str] = None,
    then_click: bool = False,
    press_after_ms: Optional[int] = None,
    on_timeout: Literal["error", "result"] = "error",
    duration_ms: Optional[int] = None,
    edge: Literal["rising", "level"] = "rising",
    cooldown_ms: int = 80,
    note_dwell_ms: Optional[int] = None,
    log: Literal["summary", "inline"] = "summary",
) -> str:
    """Wait on the pixels of a region, on the server, with no round trip per frame. Reads the screen, not the page.

    region: {x, y, width, height} viewport CSS px; default the whole viewport. regions: up to 16 boxes instead,
    each may carry then_key or then_click. require: "any" (default) or "all" boxes. timeout_ms: default 10000.
    condition: "changed" (differs from the first frame by over threshold 0-255 in min_pixels pixels), "color"
    (min_pixels within tolerance of color "#rrggbb"), "gone" (fewer than min_pixels of color for stable_ms, 0 =
    the first such frame; was_seen says if it was there before), "stable" (unchanged for stable_ms, default 300).
    components: list connected objects (x, y, bbox), up to max_objects, dropping those under min_area (CSS px
    squared). Not for "stable".
    then_key / then_click: press a key, or click the found centre, on detection. press_after_ms: send it that long
    after the frame arrived. The effect on the page is not checked.
    on_timeout: "error" (default) or "result" ({met: false, ...} for workflow conditions).
    source: "auto" (screencast, else captures). tab: tab index.
    Returns {met, x, y, bbox, pixels, waited_ms, frame_age_ms, ...}; x, y fit mouse_click_xy. The screen is
    older than frame_age_ms (about 27 ms more), so lead timed presses.

    STREAM MODE, duration_ms (1-120000): act on every detection for that long (rhythm or lane games); it does not
    end on a match and lets go of held keys when it stops. Each box is a lane with then_key or then_click,
    hold_ms (key held until the condition ends), press_after_ms, cooldown_ms (default 80), hit_y (line to press
    at) with velocity_px_s (signed, or "measure"), and its own color, tolerance, min_pixels, threshold.
    edge: "rising" (default, one press per note) or "level". note_dwell_ms: how long a note stays in its box, to
    flag frame gaps. log: "summary" (default, full log in a file) or "inline". Presses over 25 ms late say
    late: true. Not with "stable" or require "all".

    More: tool_help("wait_for_pixel")
    """
    a = SimpleNamespace(**locals())      # every argument, for the helpers; before any other name is bound
    try:
        if duration_ms is not None:
            return await stream_wait(a, EXPORT_DIR)
        if edge != "rising" or cooldown_ms != 80 or note_dwell_ms is not None or log != "summary":
            raise VisualError("edge, cooldown_ms, note_dwell_ms and log are for stream mode: give duration_ms; "
                              "nothing was waited for")
        regions, actions, rgb = _check_wait_args(a)
        top_key = key_params(then_key, "then_key")
        region_keys = [key_params(k, f"regions[{i}].then_key") for i, (k, _c) in enumerate(actions)]
        tab_obj = select_tab(tab)
        if top_key is not None:
            top_key = held_input.with_modifiers(tab_obj, top_key)
        region_keys = [held_input.with_modifiers(tab_obj, k) if k else None for k in region_keys]
        geo = await visual.geometry(tab_obj)
        multi = regions is not None
        if multi:
            rects, notes = visual.clip_boxes(regions, geo, True)
            rect = visual.union_rect(rects)
        else:
            rect, notes = visual.clip_region(region, geo)
            rects = [rect]
        started = time.monotonic()
        async with FrameSource(tab_obj, geo, rect, source) as src:
            notes += src.notes
            first = await src.current()
            setup_ms = round((time.monotonic() - started) * 1000)
            watch = await _watch_pixels(a, src, first, started + timeout_ms / 1000.0, rects, rgb)
            detected_at = time.time()
            waited = round((time.monotonic() - started) * 1000)
            facts = src.facts()
            notes += _wait_notes(facts, geo, waited, timeout_ms, setup_ms)
            if watch.met is not None:
                notes += _never_there(a, watch)
            pressed, region_pressed = await _press_after_met(a, tab_obj, watch, top_key, region_keys, actions,
                                                             detected_at)
        frame = watch.frame
        if watch.met is None:
            return _miss_reply(a, watch, facts, notes, waited, rects)
        body: dict = {"met": True, "condition": condition, **watch.met,
                      **({"was_seen": watch.seen} if condition == "gone" else {}), "waited_ms": waited,
                      "frames": watch.frames, **facts, "frame_age_ms": round(frame.age_ms, 1),
                      "frame_age_from": "reached_the_server",
                      "answered_from": "held_frame" if watch.held else "new_frame"}
        if multi:
            body["regions"] = _region_rows(rects, watch)
            body["require"] = require
        if pressed is not None:
            body["pressed"] = pressed
        if region_pressed:
            body["pressed_regions"] = region_pressed
            for rp in region_pressed:
                body["regions"][rp["index"]]["pressed"] = {k: v for k, v in rp.items() if k != "index"}
        if notes:
            body["notes"] = notes
        return ok(json.dumps(body))
    except VisualError as e:
        return err(f"wait_for_pixel: {e}")
    except Exception as e:
        return err(f"wait_for_pixel: {_srv._exc_text(e)}")


# ── screenshot_burst ──────────────────────────────────────────────────────

MAX_BURST = 300             # frames: the flashlight level took 121 positions; 300 is 2.5 times that
MAX_BURST_SECONDS = 120.0   # count x interval, under the 150 s a tool call may run
MAX_SHEET_FRAMES = 100      # a 10 x 10 contact sheet
MAX_SHEET_SIDE = 4096       # px on the long side of a contact sheet
MAX_LOOSE_FILES = 60        # combine="none" writes one file a frame


def _sheet(frames: list, cols: int, cell: tuple[int, int]) -> Any:
    import numpy as np
    rows = (len(frames) + cols - 1) // cols
    sheet = np.full((rows * cell[1], cols * cell[0], 3), 32, np.uint8)
    for i, img in enumerate(frames):
        r, c = divmod(i, cols)
        sheet[r * cell[1]:r * cell[1] + img.shape[0], c * cell[0]:c * cell[0] + img.shape[1]] = img
    return sheet


def _check_burst_args(a: SimpleNamespace) -> tuple[Optional[tuple], list, int]:
    """(the colour to track or None, the pointer points, the number of frames)."""
    combine, interval_ms, max_dimension = a.combine, a.interval_ms, a.max_dimension
    color, max_jump, points, count = a.color, a.max_jump, a.points, a.count
    if combine not in ("lighten", "darken", "sheet", "none"):
        raise VisualError(f"combine must be lighten, darken, sheet or none, got {combine!r}")
    visual.check_source(a.source)
    if a.output_mode not in ("artifact", "inline_image", "path"):
        raise VisualError("output_mode must be artifact, inline_image or path")
    check_int(interval_ms, "interval_ms", 0, 60_000)
    if a.drag is not None:
        if points is not None or a.track:
            raise VisualError("drag turns the view between frames, so it cannot be used with points or track; "
                              "nothing was moved")
        if combine in ("lighten", "darken"):
            raise VisualError(f"combine={combine!r} would blend views turned by different amounts; with drag use "
                              f"sheet (the default) or none")
    if not isinstance(max_dimension, int) or isinstance(max_dimension, bool) or not (
            max_dimension == 0 or 16 <= max_dimension <= 8192):
        raise VisualError(f"max_dimension must be 0 (off) or a whole number from 16 to 8192, got {max_dimension!r}")
    rgb = None
    if a.track:
        if color is None:
            raise VisualError("track needs color, as '#rrggbb': the colour of the objects to follow")
        rgb = visual.parse_color(color)
        visual.check_args(a, "tolerance min_area")
        if max_jump is not None and (isinstance(max_jump, bool) or not isinstance(max_jump, (int, float))
                                     or not math.isfinite(max_jump) or max_jump <= 0):
            raise VisualError(f"max_jump must be a positive number of CSS px, got {max_jump!r}")
    elif color is not None:
        raise VisualError("color is for track=True; nothing was tracked")
    pts: list[tuple[float, float]] = []
    if points is not None:
        if not isinstance(points, list) or not points:
            raise VisualError("points must be a non-empty list of [x, y]")
        for p in points:
            if (not isinstance(p, (list, tuple)) or len(p) != 2 or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) for v in p)):
                raise VisualError(f"every point must be [x, y] numbers, got {p!r}")
            pts.append((float(p[0]), float(p[1])))
        if count is not None and count != len(pts):
            raise VisualError(f"count {count} does not match the {len(pts)} points; give one or the other")
        count = len(pts)
    elif count is None:
        count = 10
    check_int(count, "count", 1, MAX_BURST)
    if a.drag is None and count * interval_ms / 1000.0 > MAX_BURST_SECONDS:
        raise VisualError(f"{count} frames {interval_ms} ms apart take {count * interval_ms / 1000:.0f} s; "
                          f"the limit is {MAX_BURST_SECONDS:.0f} s")
    if combine == "sheet" and count > MAX_SHEET_FRAMES:
        raise VisualError(f"a contact sheet holds at most {MAX_SHEET_FRAMES} frames, got {count}; "
                          f"use lighten or darken, or fewer frames")
    if combine == "none" and count > MAX_LOOSE_FILES:
        raise VisualError(f"combine='none' writes a file a frame, at most {MAX_LOOSE_FILES}, got {count}")
    return rgb, pts, count


class _Burst:
    """The frames of a burst as they arrive: combined or kept, and followed when tracking."""

    def __init__(self, a: SimpleNamespace, count: int, tracker: Any, rgb: Optional[tuple]) -> None:
        self.a, self.count, self.tracker, self.rgb = a, count, tracker, rgb
        self.acc: Any = None
        self.kept: list = []
        self.cell: Optional[tuple[int, int]] = None
        self.cols = 0
        self.shrink = 1.0
        self.t_first: Optional[float] = None
        self._last_seq = -1

    def add(self, frame: Any, src: Any) -> None:
        import cv2
        import numpy as np
        img, a = frame.img, self.a
        if self.tracker is not None and frame.seq != self._last_seq:
            self._last_seq = frame.seq
            if self.t_first is None:
                self.t_first = frame.when
            _m, objs, _n = visual.split_objects(visual.color_mask(img, self.rgb, a.tolerance), src,
                                                (0, 0), a.min_area, visual.MAX_OBJECTS)
            self.tracker.update(objs, frame.when)
        if a.max_dimension and max(img.shape[:2]) > a.max_dimension:
            self.shrink = a.max_dimension / max(img.shape[:2])
            img = cv2.resize(img, (max(1, round(img.shape[1] * self.shrink)),
                                   max(1, round(img.shape[0] * self.shrink))), interpolation=cv2.INTER_AREA)
        if a.combine in ("lighten", "darken"):
            if self.acc is None:
                self.acc = img.copy()
            elif self.acc.shape != img.shape:
                raise VisualError("the region changed size during the burst")
            else:
                (np.maximum if a.combine == "lighten" else np.minimum)(self.acc, img, out=self.acc)
        elif a.combine == "sheet" and a.drag is not None:
            # laid out and numbered at the end: how many frames there are is not known before
            self.kept.append(cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 1])[1].tobytes())
        elif a.combine == "sheet":
            if self.cell is None:
                self.cols = max(1, math.ceil(self.count ** 0.5))
                side = MAX_SHEET_SIDE // self.cols
                f = min(1.0, side / max(img.shape[:2]))
                self.cell = (max(1, round(img.shape[1] * f)), max(1, round(img.shape[0] * f)))
            self.kept.append(cv2.resize(img, self.cell, interpolation=cv2.INTER_AREA)
                             if self.cell != (img.shape[1], img.shape[0]) else img.copy())
        else:
            self.kept.append(img.copy())


async def _burst_frame(tab_obj: Any, src: Any, due: float, point: Optional[tuple],
                       interval_ms: int) -> tuple[Any, bool]:
    """(the frame at `due`, whether it was taken before the screen redrew after the pointer moved)."""
    await asyncio.sleep(max(0.0, due - time.monotonic()))
    if point is None:
        return await src.current(), False
    await _srv._dispatch_input(tab_obj, move_pointer(tab_obj, *point))
    moved = time.time()  # the page has handled the move: a frame made later shows it
    frame = await src.next(max(0.25, interval_ms / 1000.0), after=moved)
    if frame is None:
        return await src.current(), True
    return frame, False


async def _remember_baseline(tab_obj: Any, frame: Any, kind: str, rect: dict) -> None:
    """The screen as the burst left it is the baseline for screenshot(region="changed"). A screencast
    frame is a JPEG, so one lossless capture of the region stands in for it (about 50 ms, once)."""
    try:
        from .. import shot_region
        ctx = await visual.geometry(tab_obj)
        if kind == "screencast":
            frame = await shot_region._capture(tab_obj, rect, ctx, 1.0)
        shot_region.remember(_srv._target_key(tab_obj), rect=rect, ctx=ctx,
                             label="the last frame of screenshot_burst", img=frame)
    except Exception:
        pass


def _track_report(a: SimpleNamespace, tracker: Any, rect: dict, t_first: Optional[float], shrink: float,
                  notes: list[str]) -> tuple[dict, list]:
    """(the reply's `track`, every sample for the tracks file). Adds what the tracks cannot be trusted on."""
    reply, full, thinned = tracker.report(t_first or 0.0)
    info = {"tracked_frames": tracker.frames, "max_jump": round(tracker.max_jump, 1),
            "tracks": reply, "positions": "[ms from the first frame, x, y], viewport CSS px"}
    crossings = tracker.crossings(t_first or 0.0)
    passes = tracker.passes(t_first or 0.0, rect["x"] + rect["w"] / 2.0, rect["y"] + rect["h"] / 2.0)
    if passes:
        info["passes"] = passes
    if crossings:
        info["crossings"] = crossings
        notes.append(f"{len(crossings)} crossing event(s) in `crossings`: tracks touched, merged into one object or "
                     f"began next to one that had; after such a frame the ids may be swapped, so do not read "
                     f"one id as one object across it")
    if tracker.frames < 2:
        notes.append(f"only {tracker.frames} distinct frame{'s' if tracker.frames != 1 else ''} arrived, "
                     f"so there is no velocity: the screen did not change between looks")
    if not reply:
        notes.append(f"no object of {a.color} (tolerance {a.tolerance}, at least {a.min_area} CSS px squared) "
                     f"was seen in the region")
    if thinned:
        notes.append("the reply holds a thinned copy of the positions; tracks_file has every sample")
    if shrink != 1.0:
        notes.append(f"frames were shrunk to {shrink:.3g} of their size for the image; "
                     f"positions come from the full frames")
    return info, full


def _burst_timing_notes(burst: dict, count: int, stale: int, interval_ms: int, notes: list[str]) -> None:
    if stale:
        notes.append(f"{stale} of {count} frames were taken before the screen redrew after the "
                     f"pointer moved (nothing new arrived within the wait), so they show the previous state")
    first_ms = burst["first_frame_after_ms"]
    if first_ms > 60 and burst["source"] == "screencast" and burst["screencast_was_running"] is False:
        notes.append(f"the first frame came {first_ms} ms after the call began ({burst['source_open_ms']} ms of it "
                     f"opening the frame source): no screencast of this tab was running, and Chrome sends the first "
                     f"frame of a tab's first screencast late (measured 94 to 160 ms headless; 8 to 20 ms for later "
                     f"ones). A look that must have its first frame early can use source='capture' (30 to 48 ms), or "
                     f"start from a tab where wait_for_pixel or another look already runs. started_epoch is "
                     f"the call's start, so a previous step's end can be compared with it")
    mean = burst["interval_mean_ms"]
    if mean is not None and mean > interval_ms * 1.25 + 5:
        notes.append(f"the interval reached ({mean} ms) is longer than the {interval_ms} ms "
                     f"asked: a frame from the {burst['source']} takes about that long")


def _write_loose_frames(path: Any, frames: list) -> tuple[str, list[str]]:
    import cv2
    folder = confined_output_path(SCREENSHOT_DIR, path.stem)
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for i, img in enumerate(frames):
        okay, buf = cv2.imencode(".png", img)
        if not okay:
            raise VisualError("a frame could not be encoded")
        target = folder / f"frame-{i:03d}.png"
        write_private(target, buf.tobytes())
        files.append(str(target))
    return str(folder), files


@mcp.tool()
async def screenshot_burst(
    region: Optional[dict] = None,
    count: Optional[int] = None,
    interval_ms: int = 50,
    combine: Optional[Literal["lighten", "darken", "sheet", "none"]] = None,
    points: Optional[list] = None,
    filename: Optional[str] = None,
    output_mode: Literal["artifact", "inline_image", "path"] = "artifact",
    source: Literal["auto", "screencast", "capture"] = "auto",
    tab: Optional[int] = None,
    max_dimension: int = 0,
    track: bool = False,
    color: Optional[str] = None,
    tolerance: int = 30,
    min_area: int = 20,
    max_jump: Optional[float] = None,
    drag: Optional[dict] = None,
) -> str:
    """Take a burst of frames of a region in one call and combine them on the server.

    region: {x, y, width, height} viewport CSS px (default the whole viewport). count: 1-300 (default 10).
    interval_ms: 0-60000, count x interval at most 120 s. points: [[x, y], ...] move the pointer to each and take
    a frame (count is len(points)).
    combine: "lighten" (default) / "darken" (per-pixel max / min), "sheet" (contact sheet, up to 100), "none"
    (PNGs, up to 60). filename: output name. output_mode: "inline_image" also returns it. max_dimension: shrink frames to
    this longest side (0 = keep). source: "auto" or "capture" (first frame sooner). tab: tab index.
    track: color "#rrggbb" to follow, within tolerance; returns tracks with positions and velocities. Objects under
    min_area (CSS px squared) are ignored; max_jump CSS px matches between frames. Crossing objects may swap ids
    (reported in `crossings`); `passes` says how often they go by the middle.
    drag: {"from": [x, y], "to": [x, y], "settle_ms": 400} turns a panorama: a left drag before each frame after
    the first, in a numbered sheet (default) or none. `sweep` says where the turn completed (it stops there) and
    the degrees of each frame. Not with points, track, lighten or darken.

    More: tool_help("screenshot_burst")
    """
    if combine is None:
        combine = "lighten" if drag is None else "sheet"
    a = SimpleNamespace(**locals())      # every argument, for the helpers; before any other name is bound
    call_t0, call_epoch = time.monotonic(), time.time()
    try:
        rgb, pts, count = _check_burst_args(a)
        spec = None if drag is None else sweeping.parse(drag)
        tab_obj = select_tab(tab)
        for x, y in pts + ([spec["from"], spec["to"]] if spec else []):
            outside = await _srv._outside_viewport(tab_obj, x, y)
            if outside:
                raise VisualError(f"point ({x:g},{y:g}): {outside}; nothing was moved")
        if spec and held_input.held_buttons(tab_obj):
            raise VisualError(f"a mouse button is already held ({', '.join(held_input.held_buttons(tab_obj))}); "
                              f"mouse_up it first. Nothing was moved")
        geo = await visual.geometry(tab_obj)
        rect, notes = visual.clip_region(region, geo)
        _srv.ensure_dirs()
        name = filename or ts_filename("burst", "png")
        if not name.lower().endswith(".png"):
            raise VisualError("filename must end in .png")
        path = confined_output_path(SCREENSHOT_DIR, name, make_parents=True)
        import cv2
        tracker = None
        if track:
            tracker = visual.Tracker(max_jump if max_jump is not None else max(20.0, max(rect["w"], rect["h"]) / 3.0))
        shots = _Burst(a, count, tracker, rgb)
        stamps: list[float] = []
        stale = 0
        async with FrameSource(tab_obj, geo, rect, source) as src:
            notes += src.notes
            t0 = time.monotonic()
            source_open_ms = round((t0 - call_t0) * 1000, 1)
            turner = None if spec is None else sweeping.Sweep(tab_obj, spec, count, MAX_BURST_SECONDS)
            for i in range(count):
                if turner is None:
                    frame, was_stale = await _burst_frame(tab_obj, src, t0 + i * interval_ms / 1000.0,
                                                          pts[i] if pts else None, interval_ms)
                else:
                    turned, was_stale = await turner.take(src), False
                    if turned is None:
                        break
                    frame = turned
                stale += was_stale
                stamps.append(time.monotonic())
                shots.add(frame, src)
                if turner is not None and turner.done:
                    break
            elapsed = time.monotonic() - t0
            facts = src.facts()
            if visual.masked_drop_note(facts):
                notes.append(visual.masked_drop_note(facts))
            src_was_running = src.hub_was_running if facts["source"] == "screencast" else None
            px_per_css = src.px_per_css * shots.shrink
            last_frame, last_kind, last_rect = frame.img.copy(), src.kind, dict(src.rect)
        count = len(stamps)
        await _remember_baseline(tab_obj, last_frame, last_kind, last_rect)
        gaps = [(b - a) * 1000 for a, b in zip(stamps, stamps[1:])]
        burst = {"frames": count, "combine": combine, "interval_requested_ms": interval_ms,
                 "interval_mean_ms": round(sum(gaps) / len(gaps), 1) if gaps else None,
                 "interval_min_ms": round(min(gaps), 1) if gaps else None,
                 "interval_max_ms": round(max(gaps), 1) if gaps else None,
                 "total_ms": round(elapsed * 1000), "source": facts["source"], "started_epoch": round(call_epoch, 3),
                 "first_frame_after_ms": round((stamps[0] - call_t0) * 1000, 1), "source_open_ms": source_open_ms,
                 "screencast_was_running": src_was_running,
                 "ms_per_frame": facts["ms_per_frame"], "px_per_css": round(px_per_css, 4)}
        sweep_info = None
        if spec is not None:
            for key in ("interval_requested_ms", "interval_mean_ms", "interval_min_ms", "interval_max_ms"):
                del burst[key]
            sweep_info, said = turner.report()
            notes += said
            if interval_ms != 50:
                notes.append("interval_ms does not apply with drag and was not used")
        track_info = full = None
        if tracker is not None:
            track_info, full = _track_report(a, tracker, rect, shots.t_first, shots.shrink, notes)
        if pts:
            burst["points"] = len(pts)
            burst["stale_frames"] = stale
        if spec is None:
            _burst_timing_notes(burst, count, stale, interval_ms, notes)
        if track_info is not None:
            tpath = confined_output_path(SCREENSHOT_DIR, path.stem + "-tracks.json")
            write_private(tpath, json.dumps({"color": color, "tolerance": tolerance, "tracks": full,
                                             "positions": track_info["positions"]}).encode())
            track_info["tracks_file"] = str(tpath)
        if combine == "none":
            folder, files = _write_loose_frames(path, shots.kept)
            return ok(json.dumps({**burst, "folder": folder, "files": files,
                                  **({"track": track_info} if track_info else {}),
                                  **({"sweep": sweep_info} if sweep_info else {}),
                                  **({"notes": notes} if notes else {})}, indent=2))
        if spec is not None:
            out, said = sweeping.sheet(shots.kept, MAX_SHEET_SIDE)
            notes += said
        elif combine == "sheet":
            out = _sheet(shots.kept, shots.cols, shots.cell)
            if shots.cell[0] < last_frame.shape[1] * shots.shrink - 1:
                notes.append(f"sheet cells are {shots.cell[0]}x{shots.cell[1]} px, smaller than the frames, to fit "
                             f"{MAX_SHEET_SIDE} px")
        else:
            out = shots.acc
        okay, buf = cv2.imencode(".png", out)
        if not okay:
            raise VisualError("the combined image could not be encoded")
        data = buf.tobytes()
        write_private(path, data)
        shown = " ".join(f"{k}={v}" for k, v in burst.items() if k not in ("combine", "frames"))
        return _image_output.image_response(path, data, mode=output_mode, mime="image/png",
            facts={"frames": count, "combine": combine, "burst": shown,
                   "region": f"x={rect['x']:g} y={rect['y']:g} {rect['w']:g}x{rect['h']:g} CSS px "
                             f"(viewport coordinates, origin at the viewport's top left)",
                   "px_per_css": round(px_per_css, 4),
                   **({"track": json.dumps(track_info, separators=(",", ":"))} if track_info else {}),
                   **({"sweep": json.dumps(sweep_info, separators=(",", ":"))} if sweep_info else {})},
            notes=notes or None)
    except VisualError as e:
        return err(f"screenshot_burst: {e}")
    except Exception as e:
        return err(f"screenshot_burst: {_srv._exc_text(e)}")
