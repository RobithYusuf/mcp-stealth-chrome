"""screenshot_burst(drag=): turn a panorama between frames and say when the turn is complete.

A 360 degree viewer is turned by dragging the mouse. Before each frame after the first: one real left-button
drag (humanize.move_pointer and held_input, the same input drag_and_drop sends), then a wait until the region
holds still or settle_ms at most. A turn is complete when a central strip of frame 0 left the view and is back
at its place (cv2.matchTemplate, normalised). Nothing is claimed about a view that has no texture to follow,
and the degrees are worked out from the drag distance, so they exist only once a turn was seen.
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any, Optional

from . import held_input, visual
from .humanize import check_gesture, fill_stroke, move_pointer
from .visual import VisualError

SETTLE_DEFAULT_MS = 400
SETTLE_RANGE = (100, 10_000)
SAMPLE_S = 0.1               # between two looks while waiting for the view to hold still
STILL_THRESHOLD = 20         # grey levels a pixel must differ by to count as changed
STILL_SHARE = 0.0005         # of the pixels; less than this is "the same picture" (a text caret, JPEG noise)
STEP_PX = 12.0               # the longest jump of one move of a drag
MOVE_S = 0.016               # one move about every frame

MATCH = 0.85                 # normalised score at which the strip counts as seen
SHIFT_MATCH = 0.7            # the same for the shift between two successive frames, which only sizes a leftover
MIN_CONTRAST = 6.0           # standard deviation of the strip's grey levels
STRIP_W, STRIP_H = 0.15, 0.7
AT_PLACE = 0.03              # of the view's width: how far from its place counts as "back" when the shift is unknown


def parse(drag: Any) -> dict:
    """{from, to, settle_ms} checked. Nothing is moved by a call that fails here."""
    if not isinstance(drag, dict):
        raise VisualError("drag must be an object {\"from\": [x, y], \"to\": [x, y], \"settle_ms\": 400}")
    unknown = sorted(set(drag) - {"from", "to", "settle_ms"})
    if unknown:
        raise VisualError(f"drag has no key {', '.join(map(repr, unknown))}; its keys are from, to and settle_ms")
    out = {}
    for key in ("from", "to"):
        p = drag.get(key)
        if (not isinstance(p, (list, tuple)) or len(p) != 2 or any(
                isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in p)):
            raise VisualError(f"drag.{key} must be [x, y] numbers in viewport CSS pixels, got {p!r}")
        out[key] = (float(p[0]), float(p[1]))
    if math.dist(out["from"], out["to"]) < 2:
        raise VisualError("drag.from and drag.to are the same point, so nothing would turn")
    settle = drag.get("settle_ms", SETTLE_DEFAULT_MS)
    out["settle_ms"] = visual.check_int(settle, "drag.settle_ms", *SETTLE_RANGE)
    return out


def _gray(img: Any) -> Any:
    import cv2
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def _scores(area: Any, strip: Any) -> Any:
    import cv2
    import numpy as np
    out = cv2.matchTemplate(area, strip, cv2.TM_CCOEFF_NORMED)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


class TurnFinder:
    """Follows the central strip of the first frame. `axis` is the drag's main axis: the images are
    transposed for a vertical drag, so below everything moves sideways.

    add(frame) returns the turn once it is found, else None; why() says why there is none yet."""

    def __init__(self, first: Any, axis: str, step_px: float):
        self.axis, self.step = axis, float(step_px)          # step: signed drag px along the axis
        self.first = self._prep(first)
        h, w = self.first.shape
        self.w, self.h = w, h
        self.sw, self.sh = max(16, round(w * STRIP_W)), max(8, round(h * STRIP_H))
        self.x0, self.y0 = (w - self.sw) // 2, (h - self.sh) // 2
        self.slack = max(3, round(h * 0.05))
        self.unusable = self._unusable()
        self.frames = [self.first]
        self.offsets: list[Optional[int]] = [0]           # where the strip was seen in each frame, or None
        self.shifts: list[float] = []                     # screen px the view moved per drag px
        self.still_frames = 0                             # frames equal to the one before
        self.found: Optional[dict] = None
        self.seen_back: Optional[tuple[int, int]] = None  # (frame, offset) nearest its place, on the first return
        self.passed = False                               # the first return is over: a later one may be turn two
        self.unlike: Optional[int] = None                 # frame where the strip was back but not what is beside it

    def _prep(self, img: Any) -> Any:
        g = _gray(img)
        return g.T.copy() if self.axis == "y" else g.copy()

    def _strip(self, gray: Any) -> Any:
        return gray[self.y0:self.y0 + self.sh, self.x0:self.x0 + self.sw]

    def _search(self, gray: Any, strip: Any, at: int) -> tuple[float, int]:
        """(best score, how far from `at` it is) of `strip` along the drag's axis in `gray`."""
        top = max(0, self.y0 - self.slack)
        res = _scores(gray[top:self.y0 + self.sh + self.slack], strip).max(axis=0)
        x = int(res.argmax())
        return float(res[x]), x - at

    def _shift(self, prev: Any, gray: Any) -> Optional[int]:
        """How far the view moved between two successive frames, or None. One drag may move it more than half
        the view, so strips near both edges of the earlier frame are tried besides the central one."""
        import numpy as np
        best: tuple[float, int] = (SHIFT_MATCH, 0)
        sw = max(16, self.sw // 2)     # narrow: in a perspective view a wide strip changes shape as it moves
        for at in ((self.w - sw) // 2, self.w // 50, self.w - sw - self.w // 50):
            strip = prev[self.y0:self.y0 + self.sh, at:at + sw]
            if float(np.std(strip)) >= MIN_CONTRAST:
                best = max(best, self._search(gray, strip, at))
        return best[1] if abs(best[1]) >= 2 else None

    def _unusable(self) -> Optional[str]:
        import numpy as np
        if self.w < 64 or self.h < 16:
            return "the region is too small to follow a strip of it"
        strip = self._strip(self.first)
        if float(np.std(strip)) < MIN_CONTRAST:
            return "the centre of frame 0 is flat (no contrast), and a flat strip matches anywhere"
        res = _scores(self.first[self.y0:self.y0 + self.sh], strip)[0]
        away = [i for i in range(len(res)) if abs(i - self.x0) > self.sw // 2 and res[i] >= MATCH]
        if away:
            return ("the central strip of frame 0 looks the same at another place of frame 0 (a repeating or "
                    "featureless pattern along the drag), so seeing it again would not mean the view is back")
        return None

    def _surroundings(self, gray: Any, offset: int) -> bool:
        """Whether what lies on both sides of the strip in frame 0 is there too, near where the offset puts it.
        Without this a section a panorama shows twice reads as a turn. Narrow strips, searched near their place:
        a perspective view does not move as one flat picture."""
        import numpy as np
        sw, top = max(16, self.sw // 2), max(0, self.y0 - self.slack)
        checked = 0
        for side in (-1, 1):
            at = (self.w - sw) // 2 + side * round(1.5 * self.sw)
            strip = self.first[self.y0:self.y0 + self.sh, at:at + sw]
            lo, hi = max(0, at + offset - sw), min(self.w, at + offset + 2 * sw)
            if at < 0 or strip.shape[1] < sw or hi - lo < sw or float(np.std(strip)) < MIN_CONTRAST:
                continue
            if float(_scores(gray[top:self.y0 + self.sh + self.slack, lo:hi], strip).max()) < SHIFT_MATCH:
                return False
            checked += 1
        return checked > 0

    def ratio(self) -> Optional[float]:
        """Screen px the view moves per drag px, from successive frames; None when no two share the strip."""
        if not self.shifts:
            return None
        ordered = sorted(self.shifts)
        return ordered[len(ordered) // 2]

    def add(self, img: Any) -> Optional[dict]:
        import numpy as np
        gray, prev = self._prep(img), self.frames[-1]
        if gray.shape != self.first.shape:
            raise VisualError("the region changed size during the sweep")
        self.frames = [self.first, gray]
        k = len(self.offsets)
        same = float((np.abs(gray.astype(np.int16) - prev.astype(np.int16)) > STILL_THRESHOLD).mean()) <= STILL_SHARE
        self.still_frames += same
        if self.unusable:
            self.offsets.append(None)
            return None
        moved = None if same else self._shift(prev, gray)
        if moved is not None:
            self.shifts.append(moved / self.step)
        score, offset = self._search(gray, self._strip(self.first), self.x0)
        offset = offset if score >= MATCH else None
        left = any(o is None for o in self.offsets[1:])
        self.offsets.append(offset)
        if offset is None:
            self.passed = self.passed or self.seen_back is not None
            return None
        if not left or k < 2 or self.found or self.passed:
            return None
        r = self.ratio()
        half_step = abs(r * self.step) / 2 + 2 if r else 0.0
        if self.seen_back is None or abs(offset) < abs(self.seen_back[1]):
            self.seen_back = (k, offset)
        if abs(offset) > max(half_step, AT_PLACE * self.w):
            return None
        if not self._surroundings(gray, offset):
            self.unlike = k
            return None
        px_per_turn = k * abs(self.step) - (offset / math.copysign(r, r * self.step) if r else 0.0)
        if px_per_turn <= 0:
            return None
        self.found = {"found": True, "frame": k, "px_per_turn": round(px_per_turn, 1),
                      "degrees_per_frame": round(360.0 * abs(self.step) / px_per_turn, 2), "offset_px": offset}
        return self.found

    def why(self) -> str:
        n = len(self.offsets) - 1
        if self.unusable:
            return self.unusable
        if n == 0:
            return "no drag was made"
        if self.still_frames == n:
            return "the view did not change after any drag"
        if all(o is not None for o in self.offsets[1:]):
            return ("the strip of frame 0 never left the view, so a turn cannot be told from no movement: "
                    "raise count, drag farther, or one drag turns a full turn or more")
        if self.unlike is not None:
            return (f"the strip of frame 0 was back in frame {self.unlike}, but what lies beside it in frame 0 was not "
                    f"(a part of the view that repeats, or nothing beside it to compare), so no turn is claimed")
        if self.seen_back is not None:
            k, offset = self.seen_back
            return (f"the strip of frame 0 came back in frame {k}, {offset} px from its place"
                    + ("" if self.ratio() else ", and how far one drag moves the view could not be measured "
                       "(successive frames share too little): use a shorter drag")
                    + ("; it has left again, and a later return could be the second turn, so none is claimed"
                       if self.passed else ""))
        return (f"the view was not back at frame 0 after {n} drags: raise count or drag farther. If the frames do show a "
                "full turn, it was not recognised: zoomed far out, a panorama bends toward its edges, so zoom in")


def _same(a: Any, b: Any) -> bool:
    return a.seq == b.seq or (a.img.shape == b.img.shape and float(
        visual.diff_mask(a.img, b.img, STILL_THRESHOLD).mean()) <= STILL_SHARE)


async def settled(src: Any, settle_ms: int) -> tuple[Any, bool]:
    """(the newest frame, whether it was still moving). Still: two looks SAMPLE_S apart show the same picture.
    A screencast sends no frame for an unchanged screen, so the same frame twice is still too."""
    deadline = time.monotonic() + settle_ms / 1000.0
    await asyncio.sleep(SAMPLE_S)
    prev = await src.current()
    while True:
        await asyncio.sleep(max(0.05, min(SAMPLE_S, deadline - time.monotonic())))
        cur = await src.current()
        if _same(prev, cur):
            return cur, False
        if time.monotonic() >= deadline:
            # the two looks may straddle the moment the view stopped: one short look says whether it has
            await asyncio.sleep(0.05)
            last = await src.current()
            return last, not _same(cur, last)
        prev = cur


class Sweep:
    """The drags of one burst: take(i, src) gives frame i, or None when the sweep is over."""

    def __init__(self, tab: Any, spec: dict, count: int, max_seconds: float):
        self.tab, self.spec, self.count, self.max_seconds = tab, spec, count, max_seconds
        (x0, y0), (x1, y1) = spec["from"], spec["to"]
        self.axis = "x" if abs(x1 - x0) >= abs(y1 - y0) else "y"
        along = x1 - x0 if self.axis == "x" else y1 - y0
        self.length = math.dist(spec["from"], spec["to"])
        self.step = math.copysign(self.length, along)
        self.finder: Optional[TurnFinder] = None
        self.taken = 0
        self.moving = 0
        self.stopped: Optional[str] = None
        self._slowest = 0.0
        self._t0 = time.monotonic()

    async def _drag(self) -> Optional[str]:
        """One drag. None when it was sent and the button let go, else why the sweep cannot go on."""
        from . import server as _srv
        path, _filled = fill_stroke([self.spec["from"], self.spec["to"]], STEP_PX)
        released: dict = {}

        async def gesture():
            await move_pointer(self.tab, *path[0])
            check_gesture()
            last = path[0]
            try:
                await held_input.press_button(self.tab, *path[0], "left")
                started = time.monotonic()
                for i, (x, y) in enumerate(path[1:], start=1):
                    await move_pointer(self.tab, x, y)
                    last = (x, y)
                    await asyncio.sleep(max(0.0, started + MOVE_S * i - time.monotonic()))
            finally:
                # Always let go: a button left down turns every later move into a drag.
                released.update(await held_input.release_button(self.tab, *last, "left") or {})

        await _srv._dispatch_input(self.tab, gesture())
        if _srv._dialog_note(self.tab):
            return f"a dialog opened during drag {self.taken}{_srv._dialog_note(self.tab)}"
        if released.get("error"):
            return f"the release of drag {self.taken} could not be confirmed ({released['error']})"
        return None

    async def take(self, src: Any) -> Optional[Any]:
        if self.taken:
            if time.monotonic() - self._t0 + self._slowest >= self.max_seconds:
                self.stopped = (f"the next drag would pass the {self.max_seconds:g} s limit of a burst")
                return None
        began = time.monotonic()
        if self.taken:
            problem = await self._drag()
            if problem:
                self.stopped = f"{problem}; that frame was not taken"
                return None
        frame, moving = await settled(src, self.spec["settle_ms"])
        self.moving += moving
        self._slowest = max(self._slowest, time.monotonic() - began)
        if self.finder is None:
            self.finder = TurnFinder(frame.img, self.axis, self.step)
        elif self.finder.add(frame.img) and self.taken + 1 < self.count:
            self.stopped = "the view was back at frame 0, so the frames after it would repeat"
        self.taken += 1
        return frame

    @property
    def done(self) -> bool:
        return self.stopped is not None

    def report(self) -> tuple[dict, list[str]]:
        """(the reply's `sweep`, its notes)."""
        found = self.finder.found
        per_drag = found["degrees_per_frame"] if found else None
        sign = 1 if self.step >= 0 else -1
        frames = []
        for i in range(self.taken):
            row = {"i": i, "turned_px": round(sign * i * self.length, 1)}
            if per_drag is not None:
                row["degrees"] = round(sign * i * per_drag, 1)
            frames.append(row)
        info = {"drags": max(0, self.taken - 1), "drag_px": round(self.length, 1),
                "turn": found or {"found": False, "reason": self.finder.why()}, "frames": frames}
        notes = []
        if self.stopped and self.taken < self.count:
            notes.append(f"the sweep stopped after {self.taken} of {self.count} frames: {self.stopped}")
        elif self.stopped and not found:
            notes.append(self.stopped)
        if self.moving:
            notes.append(f"{self.moving} of {self.taken} frames were still moving when taken (the view did not hold "
                         f"still within settle_ms={self.spec['settle_ms']})")
        if self.finder.still_frames:
            notes.append(f"{self.finder.still_frames} of {info['drags']} drags did not change the view")
        if found:
            notes.append("degrees are worked out from the drag distance and the one turn seen, so they take every "
                         "drag to turn the view equally (they are not read from the page); a panorama that repeats "
                         "itself exactly reads as a shorter turn")
        return info, notes


def layout(n: int, w: int, h: int, side: int) -> tuple[int, int, int, float]:
    """(columns, cell width, cell height, scale) of a contact sheet of n frames within side x side:
    the columns that keep the cells largest, then the nearest to a square grid (as the other sheet has)."""
    best, grid = None, math.ceil(math.sqrt(n))
    for cols in range(1, n + 1):
        rows = math.ceil(n / cols)
        f = min(1.0, side / (cols * w), side / (rows * h))
        key = (round(f, 6), -abs(cols - grid))
        if best is None or key > best[0]:
            best = (key, cols, f)
    _key, cols, f = best
    return cols, max(1, int(w * f)), max(1, int(h * f)), f


def label(img: Any, i: int) -> None:
    """The frame's number in its top left corner, white on a black outline."""
    import cv2
    scale = max(0.6, img.shape[0] / 500.0)
    thick = max(1, round(scale * 2))
    at = (round(6 * scale), round(26 * scale))
    cv2.putText(img, str(i), at, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick * 3, cv2.LINE_AA)
    cv2.putText(img, str(i), at, cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), thick, cv2.LINE_AA)


def sheet(pngs: list, side: int) -> tuple[Any, list[str]]:
    """The numbered contact sheet of the frames (PNG bytes, so a long sweep does not hold them raw)."""
    import cv2
    import numpy as np
    first = cv2.imdecode(np.frombuffer(pngs[0], np.uint8), cv2.IMREAD_COLOR)
    h, w = first.shape[:2]
    cols, cw, ch, f = layout(len(pngs), w, h, side)
    out = np.full((math.ceil(len(pngs) / cols) * ch, cols * cw, 3), 32, np.uint8)
    for i, data in enumerate(pngs):
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if img.shape[:2] != (ch, cw):
            img = cv2.resize(img, (cw, ch), interpolation=cv2.INTER_AREA)
        label(img, i)
        r, c = divmod(i, cols)
        out[r * ch:r * ch + ch, c * cw:c * cw + cw] = img
    notes = [f"sheet: {cols} cells a row, numbered by frame"]
    if f < 1.0:
        notes.append(f"sheet cells are {cw}x{ch} px, {f:.3g} of the frames' size, to fit {side} px")
    return out, notes
