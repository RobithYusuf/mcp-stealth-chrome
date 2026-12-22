"""Follows one object on the screen by its own picture, turned: where it is and which way it points.

`steer` closes its loop on this. A colour does not do: a white car on white parking lines is one mask with
them, and a mask has no front. The picture is taken once, from a box the caller gives, and kept upright (its
heading along +x). To look for it, the frame around the expected place is turned back by the expected angle and
the upright picture is matched in that, so no mask and no turned template is needed.

Angles are degrees on the screen: 0 points right, 90 down, 180 left, 270 up (clockwise, since y grows down).
Positions here are pixels of the frame; the caller maps them to CSS pixels.
"""
from __future__ import annotations

import contextlib
import math
from typing import Any, Iterator, Optional

SEEN = 0.60         # a match this good is the object
LOST = 0.45         # under this it is not; between the two the last place decides
WORK_LENGTH = 96.0  # px of the object's length in the frames that are searched; larger ones are shrunk


def wrap(angle: float) -> float:
    """An angle in [0, 360)."""
    return angle % 360.0


def turn_between(a: float, b: float) -> float:
    """The signed turn from a to b, in (-180, 180]; positive is clockwise."""
    d = (b - a) % 360.0
    return d - 360.0 if d > 180.0 else d


def _upright(img: Any, cx: float, cy: float, angle: float, w: int, h: int) -> Any:
    """The w x h px around (cx, cy), turned so that `angle` points along +x."""
    import cv2
    import numpy as np
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    mu, mv = (w - 1) / 2.0, (h - 1) / 2.0
    m = np.float32([[c, -s, cx - c * mu + s * mv], [s, c, cy - s * mu - c * mv]])
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=(127, 127, 127))


_GRAIN: Any = None


@contextlib.contextmanager
def one_thread() -> Iterator[None]:
    """OpenCV on one thread meanwhile. Pictures this small are done sooner so: 2.8 ms a frame against 7.2 with ten
    threads on a busy computer, and 5 against 26 for the slowest tenth."""
    import cv2
    before = cv2.getNumThreads()
    cv2.setNumThreads(1)
    try:
        yield
    finally:
        cv2.setNumThreads(before)


def _match(img: Any, pic: Any) -> Any:
    """matchTemplate, with a faint fixed grain laid over the frame. A window of one flat colour has no variance, and
    OpenCV then divides rounding by rounding: it scored 1.0 on empty tarmac, so the car was "found" there."""
    import cv2
    import numpy as np
    global _GRAIN
    h, w = img.shape[:2]
    if _GRAIN is None or _GRAIN.shape[0] < h or _GRAIN.shape[1] < w:
        size = (max(h, 512), max(w, 512), 3)
        _GRAIN = np.random.default_rng(1).integers(0, 4, size, dtype=np.uint8)
    return cv2.matchTemplate(cv2.add(img, _GRAIN[:h, :w]), pic, cv2.TM_CCOEFF_NORMED)


def _peak(a: float, b: float, c: float) -> float:
    """Where a parabola through three samples at -1, 0, 1 has its top."""
    d = a - 2.0 * b + c
    return 0.0 if d >= -1e-9 else max(-0.5, min(0.5, 0.5 * (a - c) / d))


class Likeness:
    """The picture of the object. length runs along its heading, width across, both in frame px."""

    def __init__(self, img: Any, cx: float, cy: float, angle: float, length: float, width: float,
                 turns: bool = True):
        import cv2
        self.k = min(1.0, WORK_LENGTH / max(length, width))
        self.turns = bool(turns)
        self.w, self.h = max(6, round(length * self.k)), max(6, round(width * self.k))
        self.pic = cv2.GaussianBlur(_upright(self._work(img), cx * self.k, cy * self.k, angle, self.w, self.h), (3, 3), 0)
        self.contrast = float(self.pic.reshape(-1, 3).std(axis=0).max())

    def _work(self, img: Any) -> Any:
        import cv2
        if self.k >= 0.999:
            return img
        return cv2.resize(img, None, fx=self.k, fy=self.k, interpolation=cv2.INTER_AREA)

    def same_turned(self, by: float) -> float:
        """How alike the picture is to itself turned by `by` degrees: 1.0 for a disc."""
        import cv2
        side = min(self.w, self.h) if by % 180 else max(self.w, self.h)
        w, h = (self.w, self.h) if by % 180 == 0 else (side, side)
        mid = ((self.w - 1) / 2.0, (self.h - 1) / 2.0)
        a = _upright(self.pic, *mid, 0.0, w, h)
        b = _upright(self.pic, *mid, by, w, h)
        return float(cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0])

    def alike(self, other: "Likeness") -> bool:
        """Whether two pictures, both upright, show the same object at about the same size."""
        import cv2
        a, b = self.pic, other.pic
        if self.turns != other.turns or abs(self.w - other.w) > 0.15 * self.w or abs(self.h - other.h) > 0.15 * self.h:
            return False
        b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
        m = max(1, min(a.shape[:2]) // 6)       # the middle of one, with room to shift in the other
        return float(cv2.matchTemplate(b, a[m:-m, m:-m], cv2.TM_CCOEFF_NORMED).max()) >= 0.75

    def _at(self, img: Any, cx: float, cy: float, angle: float, r: int) -> tuple[float, float, float]:
        """(score, x, y) of the best place within r px of (cx, cy) at this angle. Work px."""
        import cv2
        patch = _upright(img, cx, cy, angle, self.w + 2 * r, self.h + 2 * r)
        res = _match(patch, self.pic)
        _lo, score, _p, (i, j) = cv2.minMaxLoc(res)
        if not math.isfinite(score):
            return -1.0, cx, cy
        du, dv = float(i - r), float(j - r)
        if 0 < i < res.shape[1] - 1:
            du += _peak(float(res[j, i - 1]), score, float(res[j, i + 1]))
        if 0 < j < res.shape[0] - 1:
            dv += _peak(float(res[j - 1, i]), score, float(res[j + 1, i]))
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        return score, cx + c * du - s * dv, cy + s * du + c * dv

    def near(self, img: Any, cx: float, cy: float, angle: float, r: float, span: float) -> tuple[float, float, float, float]:
        """(score, x, y, angle) of the best match within r px and `span` degrees of a place, frame px."""
        return self._near(self._work(img), cx * self.k, cy * self.k, angle, max(3, math.ceil(r * self.k)), span)

    def _near(self, img: Any, cx: float, cy: float, angle: float, r: int, span: float) -> tuple[float, float, float, float]:
        if not self.turns:
            score, x, y = self._at(img, cx, cy, angle, r)
            return score, x / self.k, y / self.k, angle
        step = 4.0
        n = max(1, math.ceil(span / step))
        best = max((self._at(img, cx, cy, angle + i * step, r) + (angle + i * step,) for i in range(-n, n + 1)),
                   key=lambda b: b[0])
        for fine in (2.0, 1.0):
            around = {0: best}
            for i in (-1, 1):
                a = best[3] + i * fine
                around[i] = self._at(img, best[1], best[2], a, 3) + (a,)
            top = max(around, key=lambda i: around[i][0])
            if fine == 1.0 and top == 0:
                shift = _peak(around[-1][0], best[0], around[1][0])
                best = (best[0], best[1], best[2], best[3] + shift)
            best = around[top] if top else best
        return best[0], best[1] / self.k, best[2] / self.k, wrap(best[3])

    def anywhere(self, img: Any, facing: Optional[float] = None) -> Optional[tuple[float, float, float, float]]:
        """The best match in the whole frame, or None when nothing in it is the object. At any angle, a third of a
        second for 450x450 px; with `facing` only within 32 degrees of that angle, a fifth of the time."""
        import cv2
        full = self._work(img)
        half = min(1.0, max(0.25, 11.0 / min(self.w, self.h)))     # small, but its marks still show
        small = cv2.resize(full, None, fx=half, fy=half, interpolation=cv2.INTER_AREA) if half < 1 else full
        pic = cv2.resize(self.pic, None, fx=half, fy=half, interpolation=cv2.INTER_AREA) if half < 1 else self.pic
        h, w = small.shape[:2]
        found: list = []
        for angle in ([facing + d for d in range(-32, 33, 8)] if self.turns and facing is not None
                      else range(0, 360, 8) if self.turns else (0,)):
            c, s = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
            tw, th = math.ceil(w * c + h * s) + 2, math.ceil(w * s + h * c) + 2
            turned = _upright(small, (w - 1) / 2.0, (h - 1) / 2.0, angle, max(tw, pic.shape[1]), max(th, pic.shape[0]))
            res = _match(turned, pic)
            _lo, score, _p, (i, j) = cv2.minMaxLoc(res)
            u = i + (pic.shape[1] - 1) / 2.0 - (turned.shape[1] - 1) / 2.0
            v = j + (pic.shape[0] - 1) / 2.0 - (turned.shape[0] - 1) / 2.0
            cc, ss = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            found.append((score, ((w - 1) / 2.0 + cc * u - ss * v) / half, ((h - 1) / 2.0 + ss * u + cc * v) / half,
                          float(angle)))
        found.sort(key=lambda f: -f[0])
        best = max((self._near(full, x, y, a, 6, 6.0) for _s, x, y, a in found[:6]), key=lambda b: b[0])
        return best if best[0] >= SEEN else None
