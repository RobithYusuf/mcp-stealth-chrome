"""Frames of what the screen shows, and the searches that run on them, on the server.

A closed loop on pixels (wait until a template appears, follow a coloured blob, hold a key until
a pixel changes, composite a burst) needs a frame source that is fast and says what it measured.
Two exist, measured on a local page with an animated canvas, headless, median of 40:

  screencast  Page.startScreencast, one JPEG of the whole viewport per change of the screen:
              16.5 ms between frames (60 a second), 15 ms from start to the first frame, under
              1 ms to decode. A static page delivers one frame and then none, which is right:
              the newest frame is what the screen shows.
  capture     Page.captureScreenshot with a clip: 35 to 100 ms a frame (it waits for the next
              compositor frame, so the cost comes in steps of about 16 ms and varies), PNG and
              JPEG alike, with or without optimizeForSpeed. fromSurface=False was 300 ms.

The screencast is used when it can be: not while a recording runs on the browser (one screencast
per tab), not when the first frame does not come, not when the frame does not match the viewport.
The result names the source it used and the ms per frame it measured.

Pixels per CSS pixel: a capture with a clip is device pixels (a clip of 200x100 CSS px at a
devicePixelRatio of 2 is 400x200), but a screencast frame stays at CSS size whatever
max_width is asked (measured at devicePixelRatio 2: 1000x700). So the ratio is read off each
image (width over the region's CSS width), never assumed, and every position is returned in
viewport CSS pixels, what mouse_click_xy takes.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import math
import re
import time
from typing import Any, Optional

MAX_REGION_PIXELS = 4_000_000        # per frame, in the image's own pixels (2000 x 2000)
SCREENCAST_QUALITY = 90
FIRST_FRAME_WAIT = 1.0               # seconds for the screencast's first frame before falling back
CAPTURE_TIMEOUT = 5.0
FAST_GAP_MS = 100.0                  # a screencast gap above this is a still screen, not the source's speed

_OPEN: set[int] = set()              # tabs with one of our screencasts running


class VisualError(Exception):
    """A refusal or a failure with a sentence that says what was and was not measured."""


# ── regions ───────────────────────────────────────────────────────────────

def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise VisualError(f"region {what} must be a finite number, got {value!r}")
    return float(value)


def clip_region(region: Optional[dict], geo: dict) -> tuple[dict, list[str]]:
    """The part of a region {x, y, width, height} (viewport CSS px) that is in the viewport.

    No region is the whole viewport. Returns ({x, y, w, h}, notes). A region with no area, or
    one wholly outside the viewport, is refused: nothing is measured there.
    """
    iw, ih = float(geo.get("innerW") or 0), float(geo.get("innerH") or 0)
    if iw < 1 or ih < 1:
        raise VisualError("the viewport has no size, so there is nothing to look at")
    if region is None:
        return {"x": 0.0, "y": 0.0, "w": iw, "h": ih}, []
    if not isinstance(region, dict):
        raise VisualError("region must be an object {x, y, width, height} in viewport CSS pixels")
    unknown = sorted(set(region) - {"x", "y", "width", "height"})
    if unknown:
        raise VisualError(f"region has unknown keys {unknown}; it takes x, y, width and height")
    for key in ("x", "y", "width", "height"):
        if key not in region:
            raise VisualError(f"region needs {key}")
    x, y = _number(region["x"], "x"), _number(region["y"], "y")
    w, h = _number(region["width"], "width"), _number(region["height"], "height")
    if w <= 0 or h <= 0:
        raise VisualError(f"region has no area ({w:g} x {h:g} CSS px); nothing was captured")
    x0, y0, x1, y1 = max(0.0, x), max(0.0, y), min(iw, x + w), min(ih, y + h)
    if x1 - x0 < 1 or y1 - y0 < 1:
        raise VisualError(
            f"region x={x:g} y={y:g} {w:g}x{h:g} is outside the viewport ({iw:g}x{ih:g} CSS px, "
            f"(0,0) is its top left); nothing was captured. The region is in viewport coordinates, "
            f"not page coordinates")
    notes = []
    if (x0, y0, x1, y1) != (x, y, x + w, y + h):
        notes.append(f"region clipped to the viewport: asked x={x:g} y={y:g} {w:g}x{h:g}, "
                     f"looked at x={x0:g} y={y0:g} {x1 - x0:g}x{y1 - y0:g}")
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}, notes


async def geometry(tab: Any) -> dict:
    from . import image_output
    return await image_output.viewport_context(tab, timeout=3.0)


# ── the frame source ──────────────────────────────────────────────────────

class Frame:
    __slots__ = ("img", "t", "seq")

    def __init__(self, img: Any, t: float, seq: int):
        self.img, self.t, self.seq = img, t, seq


def _decode(data: bytes) -> Any:
    import cv2
    import numpy as np
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise VisualError("a frame could not be decoded")
    return img


class FrameSource:
    """Frames of one region of the viewport. `source` is auto, screencast or capture."""

    def __init__(self, tab: Any, geo: dict, rect: dict, source: str = "auto"):
        self.tab, self.geo, self.rect, self.want = tab, geo, rect, source
        self.kind = "capture"
        self.notes: list[str] = []
        self.px_per_css = 1.0           # of the images this source returns
        self.origin = (rect["x"], rect["y"])  # CSS position of the returned image's top left
        self._handler: Any = None
        self._raw: Optional[str] = None
        self._seq = 0
        self._returned = 0
        self._t = 0.0
        self._stamp = 0.0
        self._event = asyncio.Event()
        self._arrived = 0
        self._arrivals: list[float] = []
        self._gaps: list[float] = []
        self._cache: Optional[Frame] = None
        self._crop: Optional[tuple[int, int, int, int]] = None
        self.decoded = 0
        self._meta: Any = None
        self._owns = False
        self._capture_ms: list[float] = []

    # opening and closing -------------------------------------------------------------
    async def open(self) -> "FrameSource":
        if self.want in ("auto", "screencast"):
            why = await self._try_screencast()
            if why is None:
                return self
            if self.want == "screencast":
                raise VisualError(f"source=screencast is not available: {why}")
            self.notes.append(f"screencast not used ({why}); frames come from Page.captureScreenshot")
        self.kind = "capture"
        return self

    async def _try_screencast(self) -> Optional[str]:
        from nodriver import cdp
        from . import recording
        browser = getattr(self.tab, "browser", None)
        if recording.active_for(browser) is not None:
            return "a recording is running on this browser, and a tab has one screencast"
        key = id(self.tab)
        if key in _OPEN:
            return "another look at this tab is using its screencast"
        _OPEN.add(key)
        self._owns = True
        iw, ih = float(self.geo["innerW"]), float(self.geo["innerH"])
        dpr = float(self.geo.get("dpr") or 1)

        def on_frame(event: Any, conn: Any = None) -> None:
            now = time.monotonic()
            with contextlib.suppress(Exception):
                task = asyncio.ensure_future(self.tab.send(cdp.page.screencast_frame_ack(event.session_id)))
                task.add_done_callback(lambda t: t.cancelled() or t.exception())
            self._raw, self._seq, self._t = event.data, self._seq + 1, now
            self._meta = event.metadata
            try:  # when Chrome made the frame, as epoch seconds; the arrival time if it says none
                self._stamp = float(event.metadata.timestamp) or time.time()
            except Exception:
                self._stamp = time.time()
            self._arrived += 1
            if self._arrivals and len(self._arrivals) < 5000:
                self._gaps.append((now - self._arrivals[-1]) * 1000)
            self._arrivals[:] = [now]
            self._event.set()

        self._handler = on_frame
        try:
            self.tab.add_handler(cdp.page.ScreencastFrame, on_frame)
            await asyncio.wait_for(self.tab.send(cdp.page.start_screencast(
                format_="jpeg", quality=SCREENCAST_QUALITY, max_width=math.ceil(iw * dpr),
                max_height=math.ceil(ih * dpr))), 3.0)
            frame = await self._wait_frame(FIRST_FRAME_WAIT)
        except Exception as exc:
            await self._stop_screencast()
            return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        if frame is None:
            await self._stop_screencast()
            return f"no frame within {FIRST_FRAME_WAIT:g} s (a hidden or covered tab sends none)"
        meta = self._meta
        if getattr(meta, "offset_top", 0) or abs(float(getattr(meta, "page_scale_factor", 1) or 1) - 1) > 1e-6:
            await self._stop_screencast()
            return "the page is zoomed or has browser chrome in the frame, so frame pixels do not map to the viewport"
        self.kind = "screencast"
        self._cache = frame
        self._returned = frame.seq
        return None

    async def _stop_screencast(self) -> None:
        from nodriver import cdp
        if self._handler is not None:
            with contextlib.suppress(Exception):
                self.tab.handlers[cdp.page.ScreencastFrame].remove(self._handler)
            with contextlib.suppress(Exception):
                self.tab.remove_handler(cdp.page.ScreencastFrame, self._handler)
            self._handler = None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.tab.send(cdp.page.stop_screencast()), 2.0)
        if getattr(self, "_owns", False):
            _OPEN.discard(id(self.tab))
            self._owns = False

    async def close(self) -> None:
        await self._stop_screencast()

    async def __aenter__(self) -> "FrameSource":
        return await self.open()

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    # frames ---------------------------------------------------------------------------
    async def _wait_frame(self, timeout: float, after: float = 0.0) -> Optional[Frame]:
        """The newest screencast frame, once one newer than the last returned is there, and made
        after `after` (epoch seconds) when that is given: a frame made before an input was handled
        shows the screen before it."""
        deadline = time.monotonic() + timeout
        while True:
            if self._seq != self._returned and self._stamp > after:
                return self._decode_latest()
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self._event.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._event.wait(), left)

    def _decode_latest(self) -> Frame:
        full = _decode(base64.b64decode(self._raw))
        h, w = full.shape[:2]
        iw, ih = float(self.geo["innerW"]), float(self.geo["innerH"])
        fx, fy = w / iw, h / ih
        if abs(fx - fy) > 0.02 * max(fx, fy):
            raise VisualError(f"a screencast frame is {w}x{h} for a {iw:g}x{ih:g} viewport; "
                              f"its pixels do not map to the viewport")
        if self._crop is None:
            x0, y0 = int(round(self.rect["x"] * fx)), int(round(self.rect["y"] * fy))
            x1, y1 = int(round((self.rect["x"] + self.rect["w"]) * fx)), int(round((self.rect["y"] + self.rect["h"]) * fy))
            x0, y0 = min(max(0, x0), w - 1), min(max(0, y0), h - 1)
            x1, y1 = max(x0 + 1, min(w, x1)), max(y0 + 1, min(h, y1))
            self._crop = (x0, y0, x1, y1)
            self.px_per_css = fx
            self.origin = (x0 / fx, y0 / fy)
            if (x1 - x0) * (y1 - y0) > MAX_REGION_PIXELS:
                raise VisualError(f"the region is {x1 - x0}x{y1 - y0} px, over the {MAX_REGION_PIXELS:,} px limit; "
                                  f"ask for a smaller region")
        x0, y0, x1, y1 = self._crop
        self.decoded += 1
        self._returned = self._seq
        return Frame(full[y0:y1, x0:x1].copy(), self._t, self._seq)

    async def _capture(self) -> Frame:
        from nodriver.cdp import page as cdp_page
        from . import image_output
        started = time.monotonic()
        ctx = await image_output.viewport_context(self.tab, timeout=3.0)
        clip = image_output.viewport_clip({"x": self.rect["x"], "y": self.rect["y"],
                                           "width": self.rect["w"], "height": self.rect["h"]}, ctx)
        data = await asyncio.wait_for(self.tab.send(cdp_page.capture_screenshot(
            format_="png", clip=cdp_page.Viewport(**clip, scale=1.0), capture_beyond_viewport=True)),
            CAPTURE_TIMEOUT)
        img = _decode(base64.b64decode(data))
        self.px_per_css = img.shape[1] / self.rect["w"]
        self.origin = (self.rect["x"], self.rect["y"])
        if img.shape[0] * img.shape[1] > MAX_REGION_PIXELS:
            raise VisualError(f"the region is {img.shape[1]}x{img.shape[0]} px, over the "
                              f"{MAX_REGION_PIXELS:,} px limit; ask for a smaller region")
        now = time.monotonic()
        self._capture_ms.append((now - started) * 1000)
        self.decoded += 1
        self._seq += 1
        self._returned = self._seq
        return Frame(img, now, self._seq)

    async def next(self, timeout: float, after: float = 0.0) -> Optional[Frame]:
        """A frame newer than the last returned, made after `after` (epoch seconds). A screencast has none while the screen is
        unchanged: None after `timeout` then, which says "nothing changed", not a failure. A
        capture is taken at once."""
        if self.kind == "capture":
            return await self._capture()
        return await self._wait_frame(timeout, after)

    async def current(self) -> Frame:
        """What the screen shows now: the newest frame (a capture is taken afresh)."""
        if self.kind == "capture":
            return await self._capture()
        if self._seq != self._returned or self._cache is None or self._cache.seq != self._seq:
            self._cache = self._decode_latest()
        return self._cache

    def ms_per_frame(self) -> Optional[float]:
        """Measured. A capture: the mean time of a capture. A screencast sends a frame when the
        screen changes, so the gaps between frames of a still or slow screen say nothing about
        the source: the median of the gaps under 100 ms (the screen was changing), or None when
        fewer than two such gaps were seen."""
        if self.kind == "capture":
            return round(sum(self._capture_ms) / len(self._capture_ms), 1) if self._capture_ms else None
        fast = sorted(g for g in self._gaps if g < FAST_GAP_MS)
        if len(fast) < 2:
            return None
        return round(fast[len(fast) // 2], 1)

    def to_css(self, px: float, py: float) -> tuple[float, float]:
        """A pixel of a returned image to viewport CSS pixels."""
        return self.origin[0] + px / self.px_per_css, self.origin[1] + py / self.px_per_css

    def facts(self) -> dict:
        out = {"source": self.kind, "ms_per_frame": self.ms_per_frame(),
               "px_per_css": round(self.px_per_css, 4),
               "region": {k: round(v, 2) for k, v in self.rect.items()}}
        return out


# ── searches on frames ────────────────────────────────────────────────────

def parse_color(value: Any) -> tuple[int, int, int]:
    """'#rrggbb', '#rgb' or [r, g, b] as (r, g, b)."""
    if isinstance(value, (list, tuple)) and len(value) == 3 and all(
            isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 255 for v in value):
        return int(value[0]), int(value[1]), int(value[2])
    if isinstance(value, str):
        m = re.fullmatch(r"#?([0-9a-fA-F]{6})", value.strip())
        if m:
            h = m.group(1)
            return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        m = re.fullmatch(r"#?([0-9a-fA-F]{3})", value.strip())
        if m:
            return tuple(int(c * 2, 16) for c in m.group(1))  # type: ignore[return-value]
    raise VisualError(f"color must be '#rrggbb' or [r, g, b] with 0 to 255, got {value!r}")


def color_mask(img: Any, rgb: tuple[int, int, int], tolerance: int) -> Any:
    import numpy as np
    target = np.array([rgb[2], rgb[1], rgb[0]], dtype=np.int16)  # frames are BGR
    return (np.abs(img.astype(np.int16) - target).max(axis=2) <= tolerance)


def diff_mask(a: Any, b: Any, threshold: int) -> Any:
    import numpy as np
    if a.shape != b.shape:
        raise VisualError("the region changed size between two frames (the viewport was resized)")
    return (np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2) > threshold)


def mask_stats(mask: Any, src: FrameSource) -> dict:
    """Count, centroid and bounding box of the true pixels, in viewport CSS pixels."""
    import numpy as np
    ys, xs = np.nonzero(mask)
    n = int(xs.size)
    if not n:
        return {"pixels": 0}
    cx, cy = src.to_css(float(xs.mean()) + 0.5, float(ys.mean()) + 0.5)
    x0, y0 = src.to_css(float(xs.min()), float(ys.min()))
    x1, y1 = src.to_css(float(xs.max()) + 1, float(ys.max()) + 1)
    return {"pixels": n, "x": int(round(cx)), "y": int(round(cy)),
            "bbox": {"x": round(x0, 1), "y": round(y0, 1), "width": round(x1 - x0, 1), "height": round(y1 - y0, 1)}}


def match_template(img: Any, template: Any) -> tuple[float, tuple[int, int]]:
    """Best TM_CCOEFF_NORMED score and the top left of that match in `img`."""
    import cv2
    import numpy as np
    res = cv2.matchTemplate(img, template, cv2.TM_CCOEFF_NORMED)
    res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)
    _, best, _, loc = cv2.minMaxLoc(res)
    return float(best), (int(loc[0]), int(loc[1]))


def fit_template(template: Any, px_per_css: float, dpr: float) -> tuple[Any, Optional[float]]:
    """A template taken from a screenshot is in device pixels (dpr per CSS pixel). A frame at
    another ratio gets the template scaled to it. Returns (template, the scale or None)."""
    import cv2
    if dpr <= 0 or abs(px_per_css - dpr) / dpr < 0.01:
        return template, None
    f = px_per_css / dpr
    th, tw = template.shape[:2]
    return cv2.resize(template, (max(1, round(tw * f)), max(1, round(th * f))),
                      interpolation=cv2.INTER_AREA), f
