"""wait_for_pixel with duration_ms: one frame stream, every lane judged on every frame, the presses
scheduled on the server's clock, one row per press. See the tool's docstring for the contract.

read_lanes turns the arguments into lanes, StreamRun is the frame loop, pixel_press sends each press and
stream_reply builds the answer.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from . import held_input, presence, visual
from . import server as _srv
from .helpers import confined_output_path, ok, select_tab, ts_filename, write_private
from .pixel_press import LATE_BOUND_MS, finish_timing, hold_lane_key, key_params, plan_due, press_on_detection
from .visual import LIMITS, FrameSource, VisualError, check_int

STREAM_MAX_MS = 120_000
STREAM_REGION_KEYS = ("press_after_ms", "hold_ms", "cooldown_ms", "color", "tolerance", "min_pixels", "threshold",
                      "hit_y", "velocity_px_s", "velocity")
STREAM_LOG_LIMIT = 1000     # press rows in a reply with log="inline"; the counts are exact
STREAM_SLOWEST = 5          # rows of the press log kept in a summary reply (the slowest), and not-sent rows up to 10


# ── lanes ─────────────────────────────────────────────────────────────────

@dataclass
class Lane:
    """One box of a stream: what it looks for, what it does on an edge, and its counts."""
    index: int
    state: visual.LaneState
    key_name: Optional[str]
    params: Optional[dict]
    click: bool
    press_after: Optional[int]
    hold_ms: Optional[int]
    cooldown_ms: int
    rgb: Optional[tuple]
    tolerance: int
    threshold: int
    min_pixels: int
    hit_y: Optional[float]
    speed: Optional[float]
    rect: dict = field(default_factory=dict)        # the box clipped to the viewport, CSS px
    fall: Optional[asyncio.Event] = None            # set when the condition goes false after the last edge
    second: Optional[asyncio.Event] = None          # set when the note in view has a second point, or ends
    track: list = field(default_factory=list)       # (frame epoch, top, bottom, centre y) of the note in view
    speeds: list = field(default_factory=list)      # signed speeds measured from earlier notes, newest last
    sent: int = 0
    failed: int = 0
    past_line: int = 0

    @property
    def acts(self) -> bool:
        return bool(self.key_name or self.click)

    def follow_note(self, st: dict, was_met: bool, fell: bool, when: float) -> None:
        """A hit_y lane keeps where the note in view is, and its speed once the note has gone."""
        if self.state.met and "bbox" in st:
            if not was_met:
                self.track = []
            bb = st["bbox"]
            self.track.append((when, bb["y"], bb["y"] + bb["height"], st["y"]))
            if len(self.track) >= 2 and self.second is not None:
                self.second.set()
        elif fell:
            top, bottom = self.rect["y"], self.rect["y"] + self.rect["h"]
            v = visual.note_speed(self.track, top, bottom) if len(self.track) >= 3 else None
            if v is not None:
                self.speeds = (self.speeds + [v])[-5:]
            if self.second is not None:
                self.second.set()


def _lane_aim(own: dict, where: str, acts: bool) -> tuple[Optional[float], Optional[float]]:
    """(hit_y, the given speed, None when it is to be measured) of one box."""
    if own.get("hit_y") is None:
        if own.get("velocity_px_s") is not None or own.get("velocity") is not None:
            raise VisualError(f"{where}: velocity_px_s and velocity are for hit_y; give hit_y, the line to press at")
        return None, None
    hy = own["hit_y"]
    if isinstance(hy, bool) or not isinstance(hy, (int, float)) or not math.isfinite(hy):
        raise VisualError(f"{where}.hit_y must be a number of viewport CSS px, got {hy!r}")
    if not acts:
        raise VisualError(f"{where}: hit_y times a press, and this box has no then_key or then_click")
    if own.get("press_after_ms") is not None:
        raise VisualError(f"{where}: give hit_y or press_after_ms, not both (hit_y plans the delay from "
                          f"where the note is; shift hit_y to lead the press)")
    sp, vel = own.get("velocity_px_s"), own.get("velocity")
    if sp is not None and vel is not None:
        raise VisualError(f"{where}: give velocity_px_s or velocity 'measure', not both")
    if sp is None and vel is None:
        raise VisualError(f"{where}: hit_y needs velocity_px_s (the note's speed) or velocity 'measure'")
    if sp is not None:
        if isinstance(sp, bool) or not isinstance(sp, (int, float)) or not math.isfinite(sp) \
                or sp == 0 or abs(sp) > 100_000:
            raise VisualError(f"{where}.velocity_px_s must be a non-zero number of CSS px a second "
                              f"(negative for a note moving up), got {sp!r}")
        return float(hy), float(sp)
    if vel != "measure":
        raise VisualError(f"{where}.velocity must be 'measure', got {vel!r}")
    return float(hy), None


def _read_lane(index: int, own: dict, where: str, a: SimpleNamespace) -> Lane:
    """One box's settings: its own keys over the top-level arguments `a`."""
    unknown = sorted(set(own) - set(STREAM_REGION_KEYS) - {"then_key", "then_click"})
    if unknown:
        raise VisualError(f"{where} has unknown keys {unknown}; it takes x, y, width, height, then_key, "
                          f"then_click, press_after_ms, hold_ms, cooldown_ms, color, tolerance, "
                          f"min_pixels, threshold, hit_y, velocity_px_s and velocity")

    def number(key: str, default: Any, none_is_unset: bool = False) -> Any:
        unset = own.get(key) is None if none_is_unset else key not in own
        return default if unset else check_int(own[key], f"{where}.{key}", *LIMITS[key])

    key, click = visual.box_action(own.get("then_key", a.then_key), own.get("then_click", a.then_click), where)
    params = key_params(key, f"{where}.then_key")
    press_after = number("press_after_ms", a.press_after_ms, True)
    if press_after is not None and not (key or click):
        raise VisualError(f"{where}: press_after_ms times a press, and this box has no then_key or then_click")
    hit_y, speed = _lane_aim(own, where, bool(key or click))
    hold = number("hold_ms", None, True)
    if hold is not None and not key:
        raise VisualError(f"{where}: hold_ms holds a key down, so the box needs then_key (not then_click)")
    cooldown = number("cooldown_ms", a.cooldown_ms, True)
    tolerance, threshold = number("tolerance", a.tolerance), number("threshold", a.threshold)
    min_pixels = number("min_pixels", a.min_pixels)
    rgb, color = None, own.get("color", a.color)
    if a.condition == "color":
        if color is None:
            raise VisualError(f"{where}: condition 'color' needs color, as '#rrggbb'")
        rgb = visual.parse_color(color)
    elif "color" in own:
        raise VisualError(f"{where}: color is only for condition 'color', not {a.condition!r}")
    return Lane(index=index, state=visual.LaneState(cooldown, a.edge), key_name=key, params=params,
                click=click, press_after=press_after, hold_ms=hold, cooldown_ms=cooldown, rgb=rgb,
                tolerance=tolerance, threshold=threshold, min_pixels=min_pixels, hit_y=hit_y, speed=speed)


def read_lanes(a: SimpleNamespace) -> tuple[list, list[Lane]]:
    """(the boxes as {x, y, width, height}, a Lane per box). Every refusal names the box and nothing ran."""
    if a.regions is not None:
        visual.check_regions(a.regions)
        raw = list(a.regions)
    else:
        raw = [a.region]
    per_box_action = any(isinstance(r, dict) and (r.get("then_key") or r.get("then_click")) for r in raw)
    if per_box_action and (a.then_key or a.then_click):
        raise VisualError("give the top-level then_key / then_click or the ones inside regions, not both")
    boxes, lanes = [], []
    for i, r in enumerate(raw):
        where = f"regions[{i}]" if a.regions is not None else "region"
        if r is None:
            box, own = None, {}
        elif not isinstance(r, dict):
            raise VisualError("region must be an object {x, y, width, height} in viewport CSS pixels")
        else:
            box = {k: r[k] for k in ("x", "y", "width", "height") if k in r}
            own = {k: v for k, v in r.items() if k not in box}
        boxes.append(box)
        lanes.append(_read_lane(i, own, where, a))
    return boxes, lanes


# ── the frame loop ────────────────────────────────────────────────────────

class StreamRun:
    """One stream over one FrameSource: the lanes, the press tasks and the log they fill."""

    def __init__(self, tab_obj: Any, lanes: list[Lane], a: SimpleNamespace) -> None:
        self.tab, self.lanes, self.a = tab_obj, lanes, a
        self.log: list[dict] = []
        self.tasks: list[asyncio.Future] = []
        self.held: list = []
        self.taken, self.ended = False, "duration"
        self.judged, self.max_age, self.sum_age = 0, 0.0, 0.0
        self.gaps: list[tuple[float, float]] = []      # (seconds, seconds into the stream)
        self.t0 = self.t0_epoch = 0.0
        self.last_judged_t: Optional[float] = None
        self._src: Any = None
        self._first: Any = None                        # the reference frame of "changed"
        self._slices: Optional[list] = None
        self._gap_before: Optional[float] = None
        self._last_per: Optional[list] = None

    async def follow(self, src: Any, first: Any, duration_ms: int) -> None:
        """Judge each new frame until the duration is over or the person takes over."""
        self.t0, self.t0_epoch = time.monotonic(), time.time()
        end = self.t0 + duration_ms / 1000.0
        self._src, self._first = src, first
        frame, fresh = first, True
        next_check = 0.0
        while True:
            now = time.monotonic()
            if now >= next_check:      # every 0.1 s, also while frames keep arriving
                next_check = now + 0.1
                self.taken = self.taken or presence.person_holds(getattr(self.tab, "browser", None))
            if self.taken:
                self.ended = "take_over"
                break
            if now >= end:
                break
            if fresh:
                fresh = False
                self._take_frame(frame)
            elif self.a.edge == "level" and self._last_per is not None:
                # a still screen sends no frame: a lane that still holds acts again once its cooldown is over
                for lane in self.lanes:
                    if lane.state.tick(now):
                        self._act(lane, self._last_per[lane.index], frame, time.time(), True)
            wake = 0.1
            if self.a.edge == "level":
                left = [lane.state.until_next(time.monotonic()) for lane in self.lanes if lane.state.met]
                wake = min([wake] + [x for x in left if x is not None])
            nxt = await src.next(max(0.001, min(end - time.monotonic(), wake)))
            if nxt is not None:
                frame, fresh = nxt, True

    def _judge(self, img: Any) -> list[dict]:
        if self._slices is None:
            self._slices = visual.region_slices([lane.rect for lane in self.lanes], self._src, img.shape)
        return [visual.box_stats(self._src, img, self._first.img, part,
                                 rgb=lane.rgb, tolerance=lane.tolerance, threshold=lane.threshold,
                                 components=self.a.components, min_area=self.a.min_area, max_objects=self.a.max_objects)
                for lane, part in zip(self.lanes, self._slices)]

    def _take_frame(self, frame: Any) -> None:
        """Count a new frame, judge every lane on it and act on the edges."""
        self._gap_before = None
        last = self.last_judged_t
        if last is not None:
            self._gap_before = round((frame.t - last) * 1000, 1)
            if last >= self.t0:
                # the gap after the frame held at the start is a still screen sending none, not a stall
                self.gaps.append((frame.t - last, last - self.t0))
        self.last_judged_t = frame.t
        self.judged += 1
        self.max_age, self.sum_age = max(self.max_age, frame.age_ms), self.sum_age + frame.age_ms
        detected_at = time.time()
        per = self._judge(frame.img) if (self.a.condition == "color" or frame is not self._first) else None
        self._last_per = per
        for lane in self.lanes:
            st = per[lane.index] if per is not None else {"pixels": 0}
            was_met = lane.state.met
            act, fell = lane.state.update(st["pixels"] >= lane.min_pixels, frame.t)
            if fell and lane.fall is not None:
                lane.fall.set()
            if lane.hit_y is not None:
                lane.follow_note(st, was_met, fell, frame.when)
            if act:
                self._act(lane, st, frame, detected_at, False)
        self.tasks[:] = [t for t in self.tasks if not t.done()]

    def _act(self, lane: Lane, st: dict, frame: Any, detected_at: float, repeated: bool) -> None:
        """A row in the log for this edge, and the press task when the lane has one."""
        tgt = (st["objects"][0] if st.get("objects") else st)
        entry: dict = {"lane": lane.index, "n": lane.state.edges,
                       "frame_at_ms": round((frame.t - self.t0) * 1000, 1), "frame_epoch": round(frame.when, 3),
                       "frame_age_ms": round((detected_at - frame.when) * 1000, 1),
                       "gap_before_ms": self._gap_before, "pixels": st["pixels"], "x": tgt.get("x"), "y": tgt.get("y")}
        if repeated:
            entry["again_on_same_frame"] = True    # edge "level", a still screen: no newer frame came
        self.log.append(entry)
        if not lane.acts:
            entry["sent"] = False
            entry["reason"] = "the box has no then_key or then_click: the edge was only counted"
            return
        lane.fall = asyncio.Event()
        lane.second = asyncio.Event()
        if len(lane.track) >= 2:
            lane.second.set()
        self.tasks.append(asyncio.ensure_future(
            self._fire(lane, entry, frame, detected_at, (tgt.get("x"), tgt.get("y")), lane.fall,
                       lane.track[-1] if lane.track else None)))

    async def _fire(self, lane: Lane, entry: dict, frame: Any, detected_at: float, target: tuple,
                    fall: asyncio.Event, point: Optional[tuple]) -> None:
        tm: dict = {}
        due = None
        try:
            due, _planned = await plan_due(lane, entry, frame, point)
            if lane.hold_ms:
                await hold_lane_key(self.tab, lane, frame, detected_at, fall, self.held, entry, due, tm)
            elif lane.hit_y is not None:
                entry.update(await press_on_detection(self.tab, lane.params, lane.key_name, lane.click,
                                                      target, frame, detected_at, None, due, tm, True))
            else:
                entry.update(await press_on_detection(self.tab, lane.params, lane.key_name, lane.click,
                                                      target, frame, detected_at, lane.press_after, None, tm))
            finish_timing(entry, tm, detected_at, due)
        except asyncio.CancelledError:
            if not entry.setdefault("sent", False):
                entry.setdefault("reason", "the stream ended before this press was sent")
            raise
        except Exception as e:
            if isinstance(e, presence.PersonHasBrowser):
                self.taken = True
            entry.update(sent=False, reason=_srv._exc_text(e))

    async def let_go(self) -> None:
        """Cancel the presses still waiting and lift every key the stream put down."""
        for t in [t for t in self.tasks if not t.done()]:
            t.cancel()
        try:
            if self.tasks:
                await asyncio.shield(asyncio.gather(*self.tasks, return_exceptions=True))
            for params in self.held:
                await asyncio.shield(held_input.release_key(self.tab, params))
        except BaseException:
            for params in self.held:     # cancelled again while letting go: ask once more, without waiting for more
                with contextlib.suppress(BaseException):
                    await asyncio.shield(held_input.release_key(self.tab, params))
            raise

    def count_rows(self) -> None:
        """Close the rows of presses that never went out, and count sent and failed per lane."""
        for e in self.log:
            if "sent" not in e:
                e.update(sent=False, reason="the stream ended before this press was sent")
        for e in self.log:
            lane = self.lanes[e["lane"]]
            if lane.acts:
                if e["sent"]:
                    lane.sent += 1
                else:
                    lane.failed += 1


# ── the reply ─────────────────────────────────────────────────────────────

def _pct(values: list, q: float) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(q * len(v)))], 1)


def press_summary(log: list[dict]) -> dict:
    """What a reply holds instead of the press log: timing of the sent presses, the slowest rows and the ones
    not sent (the whole log is in the file)."""
    sent = [e for e in log if e.get("sent")]
    over = [e["over_plan_ms"] for e in sent if "over_plan_ms" in e]
    after = [e["sent_ms_after_frame"] for e in sent]

    def spread(values: list) -> dict:
        return {"median": _pct(values, 0.5), "p95": _pct(values, 0.95), "max": _pct(values, 1.0)}

    out: dict = {"press_summary": {"rows": len(log), "sent": len(sent), "not_sent": len(log) - len(sent),
        "late": sum(1 for e in log if e.get("late")), "late_bound_ms": LATE_BOUND_MS,
        "sent_ms_after_frame": spread(after), "over_plan_ms": spread(over),
        "dispatch_ms_median": _pct([e["dispatch_ms"] for e in sent if "dispatch_ms" in e], 0.5)}}
    slow = sorted((e for e in sent if "over_plan_ms" in e), key=lambda e: -e["over_plan_ms"])[:STREAM_SLOWEST]
    out["slowest_presses"] = [e for e in slow if e["over_plan_ms"] > LATE_BOUND_MS]
    out["not_sent_rows"] = [e for e in log if not e.get("sent")][:10]
    return out


def _frame_stats(run: StreamRun, facts: dict, received: int, last_age: Optional[int],
                 note_dwell_ms: Optional[int]) -> tuple[dict, str]:
    """(the reply's `frames`, its `gap_note`)."""
    longest, at = max(run.gaps) if run.gaps else (0.0, 0.0)
    over = sum(1 for g, _a in run.gaps if note_dwell_ms is not None and g * 1000 > note_dwell_ms)
    longest_ms = round(longest * 1000, 1)
    if note_dwell_ms is None:
        gap_note = (f"longest gap between frames judged: {longest_ms} ms. A screencast sends a frame only when "
                    f"the screen changes, so a gap on a still screen is not a stall; give note_dwell_ms (how long "
                    f"a note stays in its box) to have the gaps longer than that counted and named.")
    elif over:
        gap_note = (f"{over} gap(s) between frames were longer than note_dwell_ms {note_dwell_ms} ms (the longest "
                    f"{longest_ms} ms, starting {round(at * 1000)} ms into the stream): a note that came and "
                    f"went inside one of them was never seen, so the press log may be missing notes.")
    else:
        gap_note = (f"no gap between frames judged was longer than note_dwell_ms {note_dwell_ms} ms "
                    f"(longest {longest_ms} ms), so a note that stayed that long was seen on at least one frame.")
    frames = {"received": received, "judged": run.judged, "not_judged": max(0, received - run.judged),
              "dropped": facts.get("dropped_frames", 0), "longest_gap_ms": longest_ms,
              "longest_gap_at_ms": round(at * 1000), "gaps_over_note_dwell": over if note_dwell_ms else None,
              "longest_gaps": [{"ms": round(g * 1000, 1), "from_ms": round(a * 1000),
                                **({"over_note_dwell": g * 1000 > note_dwell_ms} if note_dwell_ms else {})}
                               for g, a in sorted(run.gaps, reverse=True)[:8]],
              "ms_since_last_frame_at_end": last_age, "max_frame_age_ms_when_judged": round(run.max_age, 1),
              "mean_frame_age_ms_when_judged": round(run.sum_age / run.judged, 1) if run.judged else None}
    return frames, gap_note


def _lane_row(lane: Lane, log: list[dict], note_dwell_ms: Optional[int]) -> dict:
    rows = [e for e in log if e["lane"] == lane.index]
    return {"index": lane.index, "region": {k: round(v, 2) for k, v in lane.rect.items()},
            "key": lane.key_name, "click": lane.click or None, "hold_ms": lane.hold_ms,
            "press_after_ms": lane.press_after, "cooldown_ms": lane.cooldown_ms,
            "edges": lane.state.edges, "presses_sent": lane.sent, "presses_failed": lane.failed,
            "suppressed_by_cooldown": lane.state.suppressed, "frames_met": lane.state.frames_met,
            "late": sum(1 for e in rows if e.get("late")), "past_line": sum(1 for e in rows if "past_line_px" in e),
            "not_sent": sum(1 for e in rows if lane.acts and not e.get("sent")),
            "gaps_before_over_note_dwell": (sum(1 for e in rows if (e.get("gap_before_ms") or 0) > note_dwell_ms)
                                            if note_dwell_ms is not None else None)}


def _add_press_log(body: dict, run: StreamRun, log_mode: str, export_dir: Path, notes: list[str]) -> None:
    """The rows in the reply (log "inline"), or the summary with the whole log in a private file."""
    log = run.log
    if log_mode == "inline":
        body["presses"] = log[:STREAM_LOG_LIMIT]
        if len(log) > STREAM_LOG_LIMIT:
            body["presses_truncated"] = f"{len(log) - STREAM_LOG_LIMIT} later rows left out; the counts are exact"
        return
    body.update(press_summary(log))
    try:
        export_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = confined_output_path(export_dir, ts_filename("stream-presses", "json"))
        write_private(path, json.dumps({"stream_started_epoch": round(run.t0_epoch, 3), "lanes": body["lanes"],
                                        "frames": body["frames"], "presses": log}).encode())
        body["press_log_file"] = str(path)
        body["presses_logged"] = len(log)
    except Exception as e:
        body["presses"] = log[:STREAM_LOG_LIMIT]
        notes.append(f"the press log could not be written to a file ({_srv._exc_text(e)}), so it is in the "
                     f"reply (at most {STREAM_LOG_LIMIT} rows)")


# ── the call ──────────────────────────────────────────────────────────────

def _check_args(a: SimpleNamespace) -> None:
    check_int(a.duration_ms, "duration_ms", 1, STREAM_MAX_MS)
    if a.condition not in ("changed", "color"):
        raise VisualError(f"stream mode (duration_ms) needs condition 'changed' or 'color', got {a.condition!r}")
    visual.check_source(a.source)
    if a.edge not in ("rising", "level"):
        raise VisualError(f"edge must be rising or level, got {a.edge!r}")
    if a.log not in ("summary", "inline"):
        raise VisualError(f"log must be summary or inline, got {a.log!r}")
    if a.condition != "color" and a.color is not None:
        raise VisualError(f"color is only for condition 'color', not {a.condition!r}; nothing was waited for")
    if a.require != "any":
        raise VisualError("require does not apply to stream mode: every lane is judged on its own")
    if a.regions is not None and a.region is not None:
        raise VisualError("give region or regions, not both")
    visual.check_args(a, "tolerance threshold min_pixels cooldown_ms min_area max_objects press_after_ms note_dwell_ms")
    if not isinstance(a.components, bool) or not isinstance(a.then_click, bool):
        raise VisualError("components and then_click must be true or false")
    if a.then_key and a.then_click:
        raise VisualError("give then_key or then_click, not both")


async def stream_wait(a: SimpleNamespace, export_dir: Path) -> str:
    """The stream-mode call of wait_for_pixel (`a` holds its arguments): checks, the run, the reply."""
    _check_args(a)
    boxes, lanes = read_lanes(a)
    tab_obj = select_tab(a.tab)
    for lane in lanes:
        if lane.params:
            lane.params = held_input.with_modifiers(tab_obj, lane.params)
    geo = await visual.geometry(tab_obj)
    rects, notes = visual.clip_boxes(boxes, geo, a.regions is not None)
    for lane, rect in zip(lanes, rects):
        lane.rect = rect
    run = StreamRun(tab_obj, lanes, a)
    opened = time.monotonic()
    async with FrameSource(tab_obj, geo, visual.union_rect(rects), a.source) as src:
        notes += src.notes
        first = await src.current()
        setup_ms = round((time.monotonic() - opened) * 1000)
        try:
            await run.follow(src, first, a.duration_ms)
        finally:
            ran_ms = round((time.monotonic() - run.t0) * 1000)
            await run.let_go()
        facts = src.facts()
        if visual.masked_drop_note(facts):
            notes.append(visual.masked_drop_note(facts))
        received = src._arrived if src.kind == "screencast" else run.judged
        last_age = round((time.monotonic() - run.last_judged_t) * 1000) if run.last_judged_t is not None else None

    if facts.get("dropped_frames"):
        notes.append(f"{facts['dropped_frames']} screencast frame(s) of size {', '.join(facts['dropped_frame_sizes'])} "
                     f"were dropped: their pixels do not map to the viewport; the next frame was used")
    frames, gap_note = _frame_stats(run, facts, received, last_age, a.note_dwell_ms)
    if facts["source"] == "capture":
        notes.append(f"the frames were captures ({facts['ms_per_frame']} ms each; a running recording holds the tab's screencast): "
                     "their age counts from when each arrived, not from when the screen showed it, so frame ages and "
                     "press times read shorter than they were and do not compare with a screencast's")
    run.count_rows()
    body: dict = {
        "stream": True, "met": any(lane.state.edges for lane in lanes), "ended": run.ended, "condition": a.condition,
        "edge": a.edge, "duration_ms": a.duration_ms, "ran_ms": ran_ms, "setup_ms": setup_ms,
        "lanes": [_lane_row(lane, run.log, a.note_dwell_ms) for lane in lanes],
        "presses_total": sum(lane.sent for lane in lanes), "edges_total": sum(lane.state.edges for lane in lanes),
        "frames": frames, "gap_note": gap_note, "started_epoch": round(run.t0_epoch, 3), **facts,}
    body["late_total"] = sum(row["late"] for row in body["lanes"])
    _add_press_log(body, run, a.log, export_dir, notes)
    if run.ended == "take_over":
        notes.append("the person pressed Take over: the stream stopped there and let go of the keys it held. "
                     "Call wait_for_human to wait for Resume agent.")
    if any(lane.hold_ms for lane in lanes):
        notes.append("a held key is let go when the lane's condition goes false, after hold_ms, or when the "
                     "stream ends, is cancelled or the person takes over")
    if notes:
        body["notes"] = notes
    return ok(json.dumps(body))
