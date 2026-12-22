"""The loop behind the `steer` tool: hold keys until an object on the screen has moved or turned as asked.

A key held for a time is an open loop: the same eleven presses parked a car once and left it in the road the
second time. Here every frame says where the object is (`likeness`), and the keys go up when it is about to be
where the segment ends. "About to": the frame is already some tens of ms old, so the object is taken to have gone
on at its speed since then, and it glides on after the release. That glide is measured at the end of every segment
that comes to rest and used for the next one.
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from . import held_input, presence, visual
from . import server as _srv
from .likeness import LOST, SEEN, Likeness, turn_between, wrap
from .visual import FrameSource, VisualError

MAX_SEGMENTS = 40
MAX_TIMEOUT_MS = 110_000        # a tool call may run about 120 s before some clients give up
STILL_MS = 1500                 # keys down this long with no motion at all: they do nothing
SETTLE_S = 4.0                  # the longest wait for the object to come to rest
# The coast, in seconds at the present speed, before one was measured: a thing glides on, but stops turning with the key.
FIRST_LEAD_S = {"path": 0.14, "turn": 0.03, "held": 0.03}
MAX_AHEAD_S = 0.25              # the longest a speed is trusted after the frame it was read on
SURE = 0.8                      # below this a likeness far from the object's path may be another object
NO_FRAME_S = 1.0                # a capture that takes this long with keys down: the run is blind, so it stops
GOALS = ("angle", "turned", "moved", "x_gte", "x_lte", "y_gte", "y_lte", "ms")


@dataclass
class Known:
    """What steer keeps of an object between calls, per tab."""
    pic: Likeness
    length: float
    width: float
    x: float = 0.0
    y: float = 0.0
    angle: float = 0.0
    seen: bool = True
    page: str = ""      # the page it was pointed at on: on another one the same picture may drive otherwise
    # (speed at the decision, what it still did after it), for the path in px and the turn in degrees. "held": the turn
    # after a turning key went up while another key stayed down
    coasts: dict = field(default_factory=lambda: {"path": [], "turn": [], "held": []})
    # keys -> [(s since the press, signed path, turn)] of their last segment from rest, for driving unseen
    traces: dict = field(default_factory=dict)

    def lead(self, kind: str, rate: float) -> float:
        """What the object will still do at this rate once the keys go up."""
        past = self.coasts[kind] or (self.coasts["turn"] if kind == "held" else [])
        if not past:
            return rate * FIRST_LEAD_S[kind]
        near = sorted(past, key=lambda c: abs(c[0] - rate))[:3]
        return rate * statistics.median(c[1] / c[0] for c in near)


_KNOWN: dict[str, Known] = {}


def forget_tabs(keys: Any) -> None:
    for key in list(keys):
        _KNOWN.pop(key, None)


def forget_all() -> None:
    _KNOWN.clear()


# ── the arguments ─────────────────────────────────────────────────────────

def _num(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise VisualError(f"{name} must be a number, got {value!r}")
    return float(value)


def read_object(obj: Any) -> dict:
    if not isinstance(obj, dict):
        raise VisualError("object must be {x, y, length, width, angle}")
    extra = set(obj) - {"x", "y", "length", "width", "angle", "turns"}
    missing = {"x", "y", "length", "width"} - set(obj)
    if extra or missing:
        raise VisualError(f"object takes x, y (its centre), length (along its heading), width, angle and turns; "
                          f"unknown: {sorted(extra)}, missing: {sorted(missing)}")
    turns = obj.get("turns", True)
    if not isinstance(turns, bool):
        raise VisualError(f"object.turns must be true or false, got {turns!r}")
    out = {k: _num(obj.get(k, 0), f"object.{k}") for k in ("x", "y", "length", "width", "angle")}
    if out["length"] < 6 or out["width"] < 6:
        raise VisualError("object.length and object.width must be at least 6 CSS px")
    return {**out, "turns": turns}


def read_segments(segments: Any, turns: bool) -> list[dict]:
    if not isinstance(segments, list) or not segments or len(segments) > MAX_SEGMENTS:
        raise VisualError(f"segments must be a list of 1 to {MAX_SEGMENTS} {{keys, until}}")
    out = []
    for i, seg in enumerate(segments):
        where = f"segments[{i}]"
        if not isinstance(seg, dict) or set(seg) - {"keys", "until", "max_ms"} or not {"keys", "until"} <= set(seg):
            raise VisualError(f"{where} must be {{keys: [...], until: {{...}}, max_ms?}}, got {seg!r}")
        keys, until = seg["keys"], seg["until"]
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise VisualError(f"{where}.keys must be a list of key names such as ['ArrowUp', 'ArrowLeft']")
        if not isinstance(until, dict) or not until or set(until) - set(GOALS):
            raise VisualError(f"{where}.until takes one or more of {', '.join(GOALS)}, got {until!r}")
        until = {k: _num(v, f"{where}.until.{k}") for k, v in until.items()}
        if not turns and ({"angle", "turned"} & set(until)):
            raise VisualError(f"{where}.until: this object was given turns=false, so its angle is not measured")
        for k in ("turned", "moved", "ms"):
            if k in until and until[k] <= 0:
                raise VisualError(f"{where}.until.{k} must be over 0")
        out.append({"keys": keys, "until": until,
                    "max_ms": visual.check_int(seg.get("max_ms", 5000), f"{where}.max_ms", 1, 60_000)})
        try:
            out[-1]["params"] = [_srv.key_event_params(k) for k in keys]
        except ValueError as e:
            raise VisualError(f"{where}: {e}") from None
    return out


# ── the loop ──────────────────────────────────────────────────────────────

class Stop(Exception):
    """The run ends before its last segment is done. `status` names why, for the reply."""

    def __init__(self, status: str, why: str):
        super().__init__(why)
        self.status, self.why = status, why


@dataclass
class _Pose:
    t: float            # epoch seconds, when the page drew the frame
    x: float
    y: float
    turn: float         # the angle, unwrapped: it does not jump at 360
    path: float         # signed distance along the heading since the run began
    real: bool = True   # False: worked out from earlier motion, the object was not seen


class Steering:
    def __init__(self, tab: Any, src: FrameSource, known: Known, unseen_goes_on: bool, deadline: float):
        self.tab, self.src, self.known = tab, src, known
        self.goes_on, self.deadline = unseen_goes_on, deadline
        self.poses: list[_Pose] = []
        self.down: list[dict] = []          # keys this run holds
        self.keys: tuple = ()               # their names, for the traces
        self.pressed_at = 0.0               # epoch, when the present keys went down
        self._rolling = False               # they went down while it was moving: the trace from rest is entered later
        self._into = 0.0                    # s into that trace at pressed_at, for a stretch out of sight
        self._spin = (0.0, 0.0)             # (epoch, degrees) of turn still to come after a turning key went up
        self.from_rest = True
        self.unseen_since: Optional[float] = None
        self._base: Optional[tuple] = None  # (trace time, path, turn, pose) that an unseen stretch starts from
        self._from: Optional[tuple] = None  # where the present segment began, when from rest
        self._edge = False                  # it went out of sight at the edge of the region
        self._gone = 0.0                    # px it has gone out of sight, there and back
        self._inside_since: Optional[float] = None  # it should be in view by now and is not
        self._looked_wide = 0.0
        self._any_angle = False
        self._wide: Optional[tuple] = None  # (search, drawn, where it was reckoned to be then)
        self._person_checked = 0.0
        self._eased: Optional[tuple] = None     # (degrees/s, pose) when a turning key went up and another stayed down
        self.score = 0.0
        self.frames = 0
        self.estimated = False              # some pose of the present segment was worked out, not seen
        self._pending: Optional[asyncio.Future] = None  # a frame asked for and not here yet
        self._asked = 0.0

    # where it is ---------------------------------------------------------------------
    def _px(self, x: float, y: float) -> tuple[float, float]:
        k, (ox, oy) = self.src.px_per_css, self.src.origin
        return (x - ox) * k, (y - oy) * k

    def _css(self, x: float, y: float) -> tuple[float, float]:
        return self.src.to_css(x, y)

    def rates(self) -> tuple[float, float, float, float]:
        """(path px/s, turn deg/s, vx, vy) now: the end slope of a curve through the last 0.16 s. A straight line
        gives the speed in the middle of that time, which is 40 px/s short for a car that is still gaining."""
        # Seen and worked-out places are two series with two clocks: across the change the step is a correction, no speed.
        run = self._series(len(self.poses))
        if len(run) < 2:
            run = self._series(len(self.poses) - len(run)) or run
        last = run[-1]
        few = [p for p in run if last.t - p.t <= 0.16]
        if len(few) < 2:
            few = run[-2:]
        if len(few) < 2 or few[-1].t - few[0].t < 1e-3:
            return 0.0, 0.0, 0.0, 0.0
        import numpy as np
        ts = np.array([p.t - last.t for p in few])
        bend = 1 if not last.real else 2 if len(few) >= 4 or (len(few) == 3 and ts[0] < -0.08) else 1
        got = np.polyfit(ts, np.array([[p.path, p.turn, p.x, p.y] for p in few]), bend)[-2]
        return float(got[0]), float(got[1]), float(got[2]), float(got[3])

    def _series(self, end: int) -> list[_Pose]:
        """The last poses before `end` that are all seen, or all worked out."""
        out: list[_Pose] = []
        for p in reversed(self.poses[max(0, end - 16):end]):
            if out and p.real != out[-1].real:
                break
            out.append(p)
        return out[::-1]

    def _add(self, t: float, x: float, y: float, angle: float, real: bool = True) -> None:
        prev = self.poses[-1] if self.poses else None
        if prev is None:
            self.poses.append(_Pose(t, x, y, angle, 0.0, real))
            return
        turn = prev.turn + turn_between(prev.turn, angle)
        mid = math.radians((prev.turn + turn) / 2.0)
        dx, dy = x - prev.x, y - prev.y
        step = math.hypot(dx, dy) if not self.known.pic.turns else dx * math.cos(mid) + dy * math.sin(mid)
        self.poses.append(_Pose(t, x, y, turn, prev.path + step, real))
        k = self.known
        k.x, k.y, k.angle, k.seen = x, y, wrap(turn), real

    async def look(self, frame: Any) -> None:
        """Find the object on a new frame, near where it should be by now. Raises Stop when it is gone."""
        self.frames += 1
        k, img, scale = self.known, frame.img, self.src.px_per_css
        if self.poses:
            last = self.poses[-1]
            dt = min(0.3, max(0.0, frame.drawn - last.t))
            _p, w, vx, vy = self.rates()
            if last.real:
                x, y, a = last.x + vx * dt, last.y + vy * dt, last.turn + w * dt
                # after a hole in the frames it can have gained speed: 1000 px/s2, 800 degrees/s2
                reach, span = 8 + math.hypot(vx, vy) * dt * 0.7 + 500 * dt * dt, 6 + abs(w) * dt * 0.7 + 400 * dt * dt
            else:
                x, y, a = self._estimate(frame.drawn) or (last.x, last.y, last.turn)
                reach, span = 40.0, 24.0
        else:
            x, y, a, reach, span = k.x, k.y, k.angle, 12.0, 8.0
        px, py = self._px(x, y)
        score, fx, fy, fa = k.pic.near(img, px, py, a, min(60.0, reach) * scale, min(30.0, span))
        self.score = score
        if score >= (LOST if self.poses and self.poses[-1].real else SEEN):
            cx, cy = self._css(fx, fy)
            self._seen(frame.drawn, cx, cy, fa)
            return
        await self._look_everywhere(frame, (x, y, a))

    def _seen(self, t: float, x: float, y: float, angle: float) -> None:
        self.unseen_since, self._base, self._inside_since, self._wide = None, None, None, None
        self._add(t, x, y, angle)

    async def _look_everywhere(self, frame: Any, guess: tuple) -> None:
        now = time.monotonic()
        k = self.known
        found = None
        unseen = self._base is not None
        edge = False
        if self.poses:
            last = self.poses[-1]
            edge = self._at_edge(last.x, last.y) or self._at_edge(guess[0], guess[1])
        if self.goes_on and (unseen or edge):
            found = self._search_beside(frame, guess, now)
        elif self.unseen_since is None or now - self._looked_wide > 0.3:
            self._looked_wide = now
            search = asyncio.ensure_future(asyncio.to_thread(k.pic.anywhere, frame.img))
            await asyncio.wait({search}, timeout=0.25)
            slow = not search.done() and bool(self.down)
            if slow:
                await self.let_go()     # a busy computer: nothing is driven blind while the search goes on
            found = await search
            if slow and found is not None and not self._far(found, guess):
                self.score = found[0]
                self._seen(frame.drawn, *self._css(found[1], found[2]), found[3])
                raise Stop("lost", "the object was out of sight for a moment, and finding it again took too long to "
                                   "keep the keys down")
        if found is not None:
            self.score = found[0]
            x, y = self._css(found[1], found[2])
            far = self._far(found, guess)
            if far:
                raise self._elsewhere(frame.drawn, found, far)
            self._seen(frame.drawn, x, y, found[3])
            return
        if not self.poses and self.goes_on and not k.seen:      # the last call left it out of sight: go on from there
            self._add(frame.drawn, k.x, k.y, k.angle, real=False)
            self.estimated, self.unseen_since = True, now
            self._base = (frame.drawn, 0.0, 0.0, self.poses[-1])
            return
        if not self.poses:
            raise Stop("not_found", f"the object was not found (best match {self.score:.2f}, {SEEN} is needed): give "
                                    f"`object` again, where it is now")
        if self.unseen_since is None:
            self.unseen_since = now
        last = self.poses[-1]
        if self.goes_on and (edge or unseen):
            if edge:
                self._inside_since = None
            elif self._inside_since is None:
                self._inside_since = now
            if self._inside_since is None or now - self._inside_since < 1.5:    # what was worked out can be ahead of it
                self._go_unseen(frame.drawn)
                return
        self._edge = edge
        if now - self.unseen_since >= 0.15:     # less: something passed over it, or one bad frame
            raise self._gone_from_sight()

    def _elsewhere(self, t: float, found: tuple, far: float) -> Stop:
        """The object is `far` px from where it should be: take it from there, and say so."""
        last, unseen = self.poses[-1], self._base is not None
        x, y = self._css(found[1], found[2])
        self.poses, self._base, self.unseen_since, self._wide = [], None, None, None
        self._add(t, x, y, found[3])
        at = f"({last.x:.0f},{last.y:.0f})"
        if found[0] < SURE:
            return Stop("jumped", f"the object is not at {at} where its motion led, and the nearest likeness is at "
                                  f"({x:.0f},{y:.0f}), {far:.0f} px away. It is a weak one (match {found[0]:.2f}) and may "
                                  f"be something else: look at a screenshot before steering on")
        if unseen:
            return Stop("jumped", f"out of view it was worked out to be at {at}, and it is at ({x:.0f},{y:.0f}), "
                                  f"{far:.0f} px away: something out of view held it or turned it (the edge of the "
                                  f"field may be a wall), or the page put it there")
        return Stop("jumped", f"the object was at {at} and is now at ({x:.0f},{y:.0f}), {far:.0f} px from where its "
                              f"motion led: the page put it there (a game may do that after a crash)")

    async def confirm(self) -> None:
        """A drive that ends on a worked-out place is checked against the picture, at any angle and anywhere. A car
        that a wall out of view had turned stood in plain sight while the reply said it was 230 px away."""
        if not self.poses or self.poses[-1].real:
            return
        frame = await self.src.current()
        last = self.poses[-1]
        found = await asyncio.to_thread(self.known.pic.anywhere, frame.img)
        if found is not None:
            self.score = found[0]
            far = self._far(found, (last.x, last.y))
            if far:
                raise self._elsewhere(frame.drawn, found, far)
            self._seen(frame.drawn, *self._css(found[1], found[2]), found[3])
        elif not self._at_edge(last.x, last.y):
            self.known.seen = False
            raise Stop("lost", f"it was worked out to be at ({last.x:.0f},{last.y:.0f}), which is in view, and nothing "
                               f"there or elsewhere in the region looks like it")

    def _far(self, found: tuple, guess: tuple) -> float:
        """px between where it was found and where its motion led, or 0 when that is near enough to be one drive."""
        x, y = self._css(found[1], found[2])
        far = math.hypot(x - guess[0], y - guess[1])
        # What was worked out drifts from the truth, by about a tenth of the way gone unseen.
        slack = 60.0 + 0.35 * self._gone if self._base is not None else 0.0
        return far if self.poses and far > max(self.known.length, self.known.width, slack) else 0.0

    def _at_edge(self, x: float, y: float) -> bool:
        r = self.src.rect
        return min(x - r["x"], y - r["y"], r["x"] + r["w"] - x, r["y"] + r["h"] - y) < \
            max(self.known.length, self.known.width) / 2.0 + 12

    def _gone_from_sight(self) -> Stop:
        self.known.seen = False
        last = self.poses[-1]
        return Stop("out_of_view" if self._edge else "lost",
                    f"the object was last seen at ({last.x:.0f},{last.y:.0f}), "
                    + ("at the edge of the region" if self._edge else "and nothing in the region looks like it now")
                    + (": unseen='continue' would go on by the motion measured before" if self._edge else ""))

    def _search_beside(self, frame: Any, guess: tuple, now: float) -> Optional[tuple]:
        """The wide search while the drive goes on by reckoning: it runs beside it, since waiting for it kept the keys
        down up to a second too long on a busy computer. Where it found the object some frames ago is where to look
        in this one."""
        k, found = self.known, None
        if self._wide is not None and self._wide[0].done():
            (task, t, was), self._wide = self._wide, None
            old = task.result()
            if old is not None:
                scale, (gx, gy) = self.src.px_per_css, self._px(*guess[:2])
                x, y = old[1] + gx - was[0], old[2] + gy - was[1]       # it went on as reckoned since that frame
                reach = 30.0 + 200.0 * max(0.0, frame.drawn - t)
                got = k.pic.near(frame.img, x, y, old[3], min(80.0, reach) * scale, 16.0)
                found = got if got[0] >= SEEN else None
        if self._wide is None and found is None and now - self._looked_wide > 0.2:
            self._looked_wide = now
            # Every other search is at any angle: slower, and the only one that finds it when something turned it.
            self._any_angle = not self._any_angle and not self._at_edge(guess[0], guess[1])
            self._wide = (asyncio.ensure_future(asyncio.to_thread(
                k.pic.anywhere, frame.img, None if self._any_angle else guess[2])), frame.drawn, self._px(*guess[:2]))
        return found

    # driving unseen ------------------------------------------------------------------
    def _trace_at(self, t: float) -> Optional[tuple[float, float]]:
        """(path, turn) `t` seconds after the present keys went down, by their last segment that was seen."""
        trace = self.known.traces.get(self.keys)
        if not trace or len(trace) < 4:
            return None
        if t <= trace[-1][0]:
            before = [r for r in trace if r[0] <= t]
            return (before[-1][1], before[-1][2]) if before else (0.0, 0.0)
        end = trace[-1]
        back = 0.1 if end[0] < 0.7 else 0.25        # a long drive is at its top speed by then: measure it longer
        start = next((r for r in reversed(trace) if end[0] - r[0] >= back), trace[0])
        dt = max(1e-3, end[0] - start[0])
        over = t - end[0]
        spin = (end[2] - start[2]) / dt if abs(end[2]) > 3.0 else 0.0      # a straight drive: the rest is noise
        return end[1] + (end[1] - start[1]) / dt * over, end[2] + spin * over

    def _enter(self, rate: float) -> float:
        """How far into the trace of the present keys it goes at `rate` px/s. The traces begin at rest: a car that came
        at 150 px/s was reckoned as if it started again, and was 230 px from there."""
        trace = self.known.traces.get(self.keys) or []
        for i, (t, path, _turn) in enumerate(trace):
            back = next((r for r in reversed(trace[:i]) if t - r[0] >= 0.08), None)
            if back is not None:
                speed = (path - back[1]) / (t - back[0])
                if speed * rate > 0 and abs(speed) >= abs(rate):
                    return (t + back[0]) / 2.0
        return trace[-1][0] if trace and abs(rate) > 8.0 else 0.0

    def _estimate(self, when: float) -> Optional[tuple[float, float, float]]:
        """Where the object should be now, from how the same keys moved it before. None: never seen doing it."""
        if self._base is None:
            return None
        t0, path0, turn0, pose = self._base
        if self.down:
            now = self._trace_at(when - self.pressed_at + self._into)
            if now is None:
                return None
            path, turn = now[0] - path0, now[1] - turn0
            since, spin = self._spin
            if spin:
                turn += spin * (min(1.0, max(0.0, when - since) / 0.5) - min(1.0, max(0.0, t0 - since) / 0.5))
        else:       # gliding out
            path, turn = path0 * min(1.0, (when - t0) / 0.5), turn0 * min(1.0, (when - t0) / 0.5)
        a = math.radians(pose.turn + turn / 2.0)
        return pose.x + path * math.cos(a), pose.y + path * math.sin(a), pose.turn + turn

    def _glide(self) -> tuple[float, float]:
        """(path, turn) it will still go with no key down."""
        rate, w, _x, _y = self.rates()
        return math.copysign(self.known.lead("path", abs(rate)), rate), math.copysign(self.known.lead("turn", abs(w)), w)

    def _keep_trace(self) -> None:
        """Keep how the present keys moved it from rest, up to now: the longest, since that shows the top speed."""
        if self._from is None or self.estimated:
            return
        n0, t0, start = self._from
        trace = [(p.t - t0, p.path - start.path, p.turn - start.turn) for p in self.poses[n0:] if p.t >= t0]
        old = self.known.traces.get(self.keys)
        if len(trace) >= 4 and (not old or trace[-1][0] >= old[-1][0]):
            self.known.traces[self.keys] = trace

    def _unmeasured(self, keys: str) -> Stop:
        self.known.seen = False
        last = self.poses[-1]
        return Stop("out_of_view", f"the object is out of the region, past ({last.x:.0f},{last.y:.0f}), and {keys} was not "
                                   f"measured from rest before, so where it goes cannot be worked out: run a segment "
                                   f"with these keys in view first")

    def _go_unseen(self, when: float) -> None:
        last = self.poses[-1]
        if not last.real and when <= last.t:        # a frame drawn before the time already reckoned to
            return
        if self._base is None:
            self._gone = 0.0
            self._keep_trace()          # the drive that took it out of view is the best measure of these keys
            if self.down:
                if self._rolling:
                    self._into = self._enter(self.rates()[0]) - (last.t - self.pressed_at)
                at = self._trace_at(last.t - self.pressed_at + self._into)
                if at is None:
                    raise self._unmeasured("+".join(held_input.key_name(p) for p in self.down))
                self._base = (last.t, at[0], at[1], last)
            else:
                self._base = (last.t, *self._glide(), last)
        guess = self._estimate(when)
        if guess is not None:
            self.estimated = True
            self._gone += math.hypot(guess[0] - last.x, guess[1] - last.y)
            self._add(when, *guess[:2], wrap(guess[2]), real=False)

    # keys ----------------------------------------------------------------------------
    async def _switch(self, seg: Optional[dict]) -> None:
        """Hold exactly the keys of `seg` (none: let go of all). A key both have stays down."""
        want = {held_input.key_ident(p): p for p in (seg["params"] if seg else [])}
        if want and self._base is not None and not self.known.traces.get(tuple(sorted(want))):
            raise self._unmeasured("+".join(seg["keys"]))      # type: ignore[index]
        have = {held_input.key_ident(p): p for p in self.down}
        if self._base is not None:          # up to now it went by the keys that are down
            self._go_unseen(time.time())
        rate, w = self.rates()[:2] if self.poses and have else (0.0, 0.0)
        glide = self._glide() if self._base is not None else (0.0, 0.0)
        for ident, params in have.items():
            if ident not in want:
                await asyncio.shield(held_input.release_key(self.tab, params))
                self.down.remove(params)
        for ident, params in want.items():
            if ident in have:
                continue
            got: dict = {}

            async def press(params: dict = params, got: dict = got) -> None:
                got["new"] = await held_input.hold_key(self.tab, params)

            self.down.append(params)        # before it goes down: a cancelled call lets go of it too
            await _srv._dispatch_input(self.tab, press())
            if not got.get("new"):
                self.down.remove(params)
                raise Stop("not_pressed", f"{held_input.key_name(params)} was not pressed "
                           + ("(it is already held)" if "new" in got else "(a dialog or a hand-over stopped it)"))
        self.keys = tuple(sorted(want))
        self.pressed_at = time.time()
        self._rolling = bool(want and have and abs(rate) > 8.0)
        self._into, self._spin = 0.0, (0.0, 0.0)
        if self._rolling and set(want) < set(have):     # only a key let go of: its turn dies out
            self._spin = (self.pressed_at, math.copysign(self.known.lead("held", abs(w)), w))
        if self._base is not None and self.poses:       # unseen: the new keys, or the glide, start from here
            if self._rolling:
                self._into = self._enter(rate)
                glide = self._trace_at(self._into) or (0.0, 0.0)
            self._base = (self.pressed_at, *(glide if self._rolling or not want else (0.0, 0.0)), self.poses[-1])

    async def close(self) -> None:
        """Every key up, and no frame left being waited for."""
        await self.let_go()
        if self._pending is not None:
            self._pending.cancel()
            await asyncio.gather(self._pending, return_exceptions=True)
            self._pending = None

    async def let_go(self) -> None:
        for params in list(self.down):
            with contextlib.suppress(Exception):
                await asyncio.shield(held_input.release_key(self.tab, params))
        self.down.clear()

    # waiting -------------------------------------------------------------------------
    async def _next(self, wait: float) -> bool:
        """Look at the next frame, at most `wait` s away. False: none came (a still screen sends none)."""
        now = time.monotonic()
        if now - self._person_checked > 0.1:
            self._person_checked = now
            if presence.person_holds(getattr(self.tab, "browser", None)):
                raise Stop("take_over", "the person pressed Take over")
        if self._pending is None:
            self._pending, self._asked = asyncio.ensure_future(self.src.next(0.2)), now
        # A capture can take long: the keys must be able to go up meanwhile, so it is not waited for past `wait`.
        await asyncio.wait({self._pending}, timeout=max(0.001, wait))
        if self._pending.done():
            done, self._pending = self._pending, None
            frame = done.result()
            if frame is not None:
                await self.look(frame)
                return True
        elif self.down and self.src.kind == "capture" and now - self._asked > NO_FRAME_S:
            raise Stop("no_frames", f"no picture of the page came for {NO_FRAME_S:g} s while keys were down")
        if self._base is not None and self.goes_on:
            self._go_unseen(time.time())
        elif self.unseen_since is not None and time.monotonic() - self.unseen_since >= 0.15:
            raise self._gone_from_sight()       # it left, and a screen that is still now sends no frame to say so
        return False

    async def settle(self) -> bool:
        """Until the object rests. A still screen sends no frame, which is rest too, unless the page itself stood still:
        on a busy computer a car that still rolled was called at rest, so the page is asked to draw first."""
        end = time.monotonic() + SETTLE_S
        quiet = time.monotonic()
        await self._next(0.12)
        mark = self.poses[-1]
        while time.monotonic() < end:
            await self._next(0.06)
            last = self.poses[-1]
            if (math.hypot(last.x - mark.x, last.y - mark.y) > 0.7 or abs(last.turn - mark.turn) > 0.8):
                mark, quiet = last, time.monotonic()
            if time.monotonic() - quiet >= 0.25:
                if not await self._page_drew():
                    continue
                frames = self.frames
                await self._next(0.08)
                last = self.poses[-1]
                if self.frames == frames or math.hypot(last.x - mark.x, last.y - mark.y) <= 0.7 \
                        and abs(last.turn - mark.turn) <= 0.8:
                    return True
                mark, quiet = last, time.monotonic()
        return False

    async def _page_drew(self) -> bool:
        """Whether the page went through three animation frames just now, in at most 0.6 s."""
        js = ("new Promise(r => { let n = 0; const f = () => ++n > 2 ? r(true) : requestAnimationFrame(f); "
              "requestAnimationFrame(f); })")
        try:
            return bool(await asyncio.wait_for(self.tab.evaluate(js, await_promise=True, return_by_value=True), 0.6))
        except Exception:
            return False

    # one segment ---------------------------------------------------------------------
    def _left(self, goal: str, want: float, start: _Pose) -> tuple[Optional[float], float, str]:
        """(how much is left to the goal, how fast it is closing, "path" or "turn"). None: not known yet."""
        now = self.poses[-1]
        rate, w, vx, vy = self.rates()
        if goal == "moved":
            return want - abs(now.path - start.path), abs(rate), "path"
        if goal == "turned":
            return want - abs(now.turn - start.turn), abs(w), "turn"
        if goal == "angle":
            done = now.turn - start.turn
            if abs(turn_between(start.turn, want)) <= 1.0:
                return 0.0, 0.0, "turn"
            if abs(done) < 1.5 or abs(w) < 3.0:         # which way round is not known before it turns
                return None, 0.0, "turn"
            way = 1.0 if done > 0 else -1.0
            return ((want - start.turn) * way) % 360.0 - abs(done), max(0.0, w * way), "turn"
        axis, v = (now.x, vx) if goal[0] == "x" else (now.y, vy)
        sign = 1.0 if goal.endswith("gte") else -1.0
        return (want - axis) * sign, max(0.0, v * sign), "path"

    async def segment(self, seg: dict, follows: Optional[dict]) -> dict:
        start = self.poses[-1]
        n0, self.estimated = len(self.poses) - 1, False
        began_at_rest = not self.down
        for goal, want in seg["until"].items():
            if goal in ("angle", "x_gte", "x_lte", "y_gte", "y_lte") and (self._left(goal, want, start)[0] or 0) <= 0 \
                    and self._left(goal, want, start)[0] is not None:
                self._eased = None
                if self.down and follows is None:
                    await self._switch(None)
                    await self.settle()
                return {"keys": seg["keys"], "met": goal, "held_ms": 0, "already": True, **self.span(start)}
        await self._switch(seg)
        t0, mono0 = self.pressed_at, time.monotonic()
        self._from = (n0, t0, start) if began_at_rest and start.real else None
        until, met, at = seg["until"], None, None
        mine = {held_input.key_ident(p) for p in seg["params"]}
        after = {held_input.key_ident(p) for p in follows["params"]} if follows else set()
        glides = not (mine & after)
        eases = bool(after) and after < mine    # a key goes up and the rest stay down: a turn dies out, the drive goes on
        while met is None:
            now = time.monotonic()
            held = (now - mono0) * 1000
            if "ms" in until and held >= until["ms"]:
                met = "ms"
                break
            due = 0.05
            for goal, want in until.items():
                if goal == "ms":
                    due = min(due, (want - held) / 1000)
                    continue
                left, speed, kind = self._left(goal, want, start)
                if left is None:
                    continue
                last = self.poses[-1]
                ahead = speed * min(MAX_AHEAD_S, max(0.0, time.time() - last.t))    # gone since that frame was drawn
                # Keys that stay down for the next segment do not glide out.
                left -= ahead + (self.known.lead(kind, speed) if glides else
                                 self.known.lead("held", speed) if eases and kind == "turn" else 0.0)
                if left <= 0:
                    met, at = goal, (kind, speed, last, ahead)
                    break
                if speed > 1.0:
                    due = min(due, left / speed)
            if met is not None:
                break
            if held >= seg["max_ms"] or now >= self.deadline:
                raise Stop("timeout", f"{'max_ms' if held >= seg['max_ms'] else 'timeout_ms'} ran out: after "
                                      f"{held:.0f} ms {until} was not reached")
            last = self.poses[-1]
            if held > STILL_MS and abs(last.path - start.path) < 1.5 and abs(last.turn - start.turn) < 2.0 \
                    and math.hypot(last.x - start.x, last.y - start.y) < 1.5:
                raise Stop("not_moving", f"nothing moved in {STILL_MS} ms with {'+'.join(seg['keys'])} down: the page may "
                                         f"not have the keyboard focus (click it first), or something blocks the object")
            await self._next(due)
        row: dict = {"keys": seg["keys"], "met": met, "held_ms": round((time.monotonic() - mono0) * 1000)}
        self._keep_trace()
        self._learn_ease(n0)
        if eases and not self.estimated:
            self._eased = (self.rates()[1], self.poses[-1])
        self._from = None
        if glides:
            decided = self.poses[-1]
            await self._switch(None)
            rested = await self.settle()
            row["rested"] = rested
            end = self.poses[-1]
            row["coast_px"] = round(abs(end.path - decided.path), 1)
            if self.known.pic.turns:
                row["coast_deg"] = round(abs(end.turn - decided.turn), 1)
            if at is not None and rested and not self.estimated:
                kind, speed, then, ahead = at
                still = abs(end.path - then.path) if kind == "path" else abs(end.turn - then.turn)
                still = max(0.0, still - ahead)
                after = next((p.t - then.t for p in self.poses if p.t > then.t), 0.0)
                # a hole in the frames there says how long the hole was, not how it glides
                if after < 0.15 and speed > (8.0 if kind == "path" else 10.0):
                    self.known.coasts[kind] = (self.known.coasts[kind] + [(speed, still)])[-12:]
        gap = self._longest_gap(n0, t0 + row["held_ms"] / 1000)
        if gap > 0.05:
            row["longest_gap_ms"] = round(gap * 1000)
        return {**row, **self.span(start)}

    def _learn_ease(self, n0: int) -> None:
        """How much it still turned in this segment, after the turning key of the one before went up."""
        (w, then), self._eased = self._eased or (0.0, None), None
        run = [p for p in self.poses[n0:] if p.real]
        if then is None or self.estimated or not run or run[-1].t - then.t < 0.35 or abs(w) < 10.0:
            return
        first = next((p.t - then.t for p in run if p.t > then.t), 0.0)
        at = next((p for p in run if p.t - then.t >= 0.6), run[-1])
        if first < 0.15:
            ahead = abs(w) * max(0.0, self.pressed_at - then.t)     # turned before the key went up
            still = max(0.0, (at.turn - then.turn) * (1.0 if w > 0 else -1.0) - ahead)
            self.known.coasts["held"] = (self.known.coasts["held"] + [(abs(w), still)])[-12:]

    def _longest_gap(self, first: int, released: float) -> float:
        """The longest time between two pictures the object moved in, up to the release: it can miss by that."""
        some = [p for p in self.poses[first:] if p.real]
        return max((b.t - a.t for a, b in zip(some, some[1:])
                    if a.t <= released and (abs(b.path - a.path) > 1.0 or abs(b.turn - a.turn) > 1.0)), default=0.0)

    def span(self, start: _Pose) -> dict:
        end = self.poses[-1]
        out = {"moved": round(end.path - start.path, 1), "pose": self.pose()}
        if self.known.pic.turns:
            out["turned"] = round(end.turn - start.turn, 1)
        return out

    def pose(self) -> dict:
        p = self.poses[-1]
        out = {"x": round(p.x, 1), "y": round(p.y, 1)}
        if self.known.pic.turns:
            out["angle"] = round(wrap(p.turn), 1)
        if not p.real:
            out["estimated"] = True
        return out
