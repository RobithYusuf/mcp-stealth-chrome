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

_OPEN: set[str] = set()              # tabs (target keys) with a screencast running, shared by every FrameSource on them
_HUBS: dict[str, "ScreencastHub"] = {}
_HUB_LOCKS: dict[str, tuple[Any, asyncio.Lock]] = {}


class VisualError(Exception):
    """A refusal or a failure with a sentence that says what was and was not measured."""


def check_int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise VisualError(f"{name} must be a whole number from {low} to {high}, got {value!r}")
    return value


# The ranges of the whole-number arguments of wait_for_pixel, also inside a box of `regions`.
LIMITS = {"tolerance": (0, 255), "threshold": (0, 255), "min_pixels": (1, 1_000_000), "stable_ms": (0, 600_000),
          "timeout_ms": (1, 600_000), "min_area": (1, 1_000_000), "cooldown_ms": (0, 60_000),
          "press_after_ms": (0, 60_000), "note_dwell_ms": (1, 60_000), "hold_ms": (1, 60_000)}


def check_args(args: Any, names: str) -> None:
    """Check the named arguments in the order given. press_after_ms and note_dwell_ms may be left out."""
    for name in names.split():
        value = getattr(args, name)
        if value is not None or name not in ("press_after_ms", "note_dwell_ms"):
            check_int(value, name, *((1, MAX_OBJECTS) if name == "max_objects" else LIMITS[name]))


def check_source(source: Any) -> None:
    if source not in ("auto", "screencast", "capture"):
        raise VisualError(f"source must be auto, screencast or capture, got {source!r}")


def box_action(key: Any, click: Any, where: str) -> tuple[Optional[str], bool]:
    """(then_key, then_click) of one box of `regions`; a box takes one action."""
    if key is not None and (not isinstance(key, str) or not key.strip()):
        raise VisualError(f"{where}.then_key must be a key name such as 'ArrowLeft', got {key!r}")
    if not isinstance(click, bool):
        raise VisualError(f"{where}.then_click must be true or false, got {click!r}")
    if key and click:
        raise VisualError(f"{where}: give then_key or then_click, not both")
    return key or None, click


# ── regions ───────────────────────────────────────────────────────────────

MAX_REGIONS = 16


def check_regions(regions: Any) -> None:
    if not isinstance(regions, list) or not regions:
        raise VisualError("regions must be a non-empty list of {x, y, width, height} in viewport CSS pixels")
    if len(regions) > MAX_REGIONS:
        raise VisualError(f"regions takes at most {MAX_REGIONS} boxes, got {len(regions)}")
    for i, r in enumerate(regions):
        if not isinstance(r, dict):
            raise VisualError(f"regions[{i}] must be an object {{x, y, width, height}}, got {r!r}")


def clip_boxes(boxes: list, geo: dict, numbered: bool) -> tuple[list[dict], list[str]]:
    """clip_region for each box. `numbered`: the boxes are `regions`, so errors and notes name the index."""
    rects, notes = [], []
    for i, box in enumerate(boxes):
        where = f"regions[{i}]: " if numbered else ""
        try:
            rect, n = clip_region(box, geo)
        except VisualError as e:
            raise VisualError(f"{where}{e}") from None
        rects.append(rect)
        notes += [where + m for m in n]
    return rects, notes


def union_rect(rects: list[dict]) -> dict:
    x0, y0 = min(r["x"] for r in rects), min(r["y"] for r in rects)
    x1, y1 = max(r["x"] + r["w"] for r in rects), max(r["y"] + r["h"] for r in rects)
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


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



# ── one screencast per tab, shared ────────────────────────────────────────

def _tab_key(tab: Any) -> str:
    from .helpers import target_key
    return target_key(tab)


def _hub_lock(key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    held = _HUB_LOCKS.get(key)
    if held is None or held[0] is not loop:
        held = _HUB_LOCKS[key] = (loop, asyncio.Lock())
    return held[1]


class ScreencastHub:
    """The one Page.startScreencast of a tab, and the FrameSources reading from it.

    Chrome keeps one screencast per tab, and a second look at the tab used to fall back to clipped captures.
    Clipped captures during a screencast make its frames the size of the clip while they run, and two of them
    at once left the tab's view at that size for good (measured, Chrome 159; see patches.capture_lock). So the
    sources of a tab share this one: each frame is acknowledged once, decoded once, and handed to every source,
    which crops its own region. The screencast starts with the first source and stops with the last. A source
    that joins late gets the newest frame already received (a still screen sends no more), which is the screen
    as it is, and its age is the time since it arrived.
    """

    def __init__(self, tab: Any, key: str):
        self.tab, self.key = tab, key
        self.subs: list["FrameSource"] = []
        self.refs = 0
        self.latest: Optional[tuple] = None      # (raw, hub seq, arrival monotonic, arrival epoch, stamp, metadata)
        self.seq = 0
        self.size_asked: Optional[tuple[int, int]] = None
        self._handler: Any = None
        self._decoded: tuple[int, Any] = (-1, None)
        self.frames = 0
        self._serving: Optional[asyncio.Future] = None   # the last masked frame being judged, to keep order
        self.masked_dropped = 0                # frames not served because their page masks could not be placed
        self.verified = False                  # a first frame that was flat has been checked against a capture

    def _serve(self, event: Any, now: float, data: str) -> None:
        """Hand a frame, with its page masks drawn, to every source."""
        event.data = data
        self.seq += 1
        self.frames += 1
        try:  # when Chrome made the frame, as epoch seconds; the arrival time if it says none
            stamp = float(event.metadata.timestamp) or time.time()
        except Exception:
            stamp = time.time()
        self.latest = (event.data, self.seq, now, time.time(), stamp, event.metadata)
        for sub in list(self.subs):
            sub._receive(self.latest)

    async def _serve_masked(self, event: Any, arrived: float, prior: Optional[asyncio.Future]) -> None:
        """A frame of a page with masks: placed after a look taken once it arrived, served in arrival order, or
        dropped and counted when the masks cannot be placed for certain."""
        from . import page_masks
        drawn = None
        with contextlib.suppress(Exception):
            drawn = await page_masks.strict_frame(self.tab, event.data, event.metadata, arrived)
        if prior is not None:
            with contextlib.suppress(BaseException):
                await asyncio.shield(prior)
        if drawn is None:
            self.masked_dropped += 1
            return
        self._serve(event, arrived, drawn)

    async def start(self, size: tuple[int, int]) -> Optional[str]:
        from nodriver import cdp
        self.size_asked = size

        def on_frame(event: Any, conn: Any = None) -> None:
            now = time.monotonic()
            from . import page_masks
            with contextlib.suppress(Exception):
                task = asyncio.ensure_future(self.tab.send(cdp.page.screencast_frame_ack(event.session_id)))
                task.add_done_callback(lambda t: t.cancelled() or t.exception())
            if page_masks.strict_needs_wait(self.tab):
                # Judged after a look taken once the frame has arrived; frames keep their order.
                prior = self._serving
                task = asyncio.ensure_future(self._serve_masked(event, now, prior))
                self._serving = task
                return
            self._serve(event, now, event.data)
            return
        self._handler = on_frame
        from . import page_masks
        await page_masks.prime(self.tab)         # measured before the first frame, for a page with masks
        try:
            self.tab.add_handler(cdp.page.ScreencastFrame, on_frame)
            await asyncio.wait_for(self.tab.send(cdp.page.start_screencast(
                format_="jpeg", quality=SCREENCAST_QUALITY, max_width=size[0], max_height=size[1])), 3.0)
        except Exception as exc:
            await self.stop()
            return f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        return None

    def decoded(self, raw: str, seq: int) -> Any:
        """The frame decoded once for all the sources: the same array goes to each, which only reads it."""
        if self._decoded[0] != seq:
            self._decoded = (seq, _decode(base64.b64decode(raw)))
        return self._decoded[1]

    async def stop(self) -> None:
        from nodriver import cdp
        if self._handler is not None:
            with contextlib.suppress(Exception):
                self.tab.handlers[cdp.page.ScreencastFrame].remove(self._handler)
            with contextlib.suppress(Exception):
                self.tab.remove_handler(cdp.page.ScreencastFrame, self._handler)
            self._handler = None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.tab.send(cdp.page.stop_screencast()), 2.0)
        self.latest = None
        self._decoded = (-1, None)


async def _acquire_hub(tab: Any, geo: dict, css_res: bool) -> tuple[Optional[ScreencastHub], Optional[str]]:
    """Join the tab's screencast, starting it when no source has it. (hub, None), or (None, why not)."""
    key = _tab_key(tab)
    iw, ih = float(geo["innerW"]), float(geo["innerH"])
    dpr = float(geo.get("dpr") or 1)
    size = (math.ceil(iw * (1.0 if css_res else dpr)), math.ceil(ih * (1.0 if css_res else dpr)))
    async with _hub_lock(key):
        hub = _HUBS.get(key)
        if hub is not None and hub.tab is not tab:      # a hub of a Tab object that is gone: its screencast is not ours to keep
            _HUBS.pop(key, None)
            _OPEN.discard(key)
            await hub.stop()
            hub = None
        if hub is not None and hub.size_asked != size and not hub.subs:
            await hub.stop()
            hub = None
        if hub is None:
            hub = ScreencastHub(tab, key)
            why = await hub.start(size)
            if why is not None:
                return None, why
            _HUBS[key] = hub
            _OPEN.add(key)
        hub.refs += 1
        return hub, None


async def _release_hub(hub: ScreencastHub) -> None:
    async with _hub_lock(hub.key):
        hub.refs -= 1
        if hub.refs <= 0 and _HUBS.get(hub.key) is hub:
            _HUBS.pop(hub.key, None)
            _OPEN.discard(hub.key)
            await hub.stop()


def forget_tabs(keys: Any) -> None:
    """A browser or tab went: drop what this module remembers about it. Nothing is sent to the browser."""
    for key in list(keys):
        key = str(key)
        hub = _HUBS.pop(key, None)
        _OPEN.discard(key)
        _HUB_LOCKS.pop(key, None)
        if hub is not None:
            hub.subs.clear()
            hub._handler = None


def forget_all() -> None:
    forget_tabs(list(_HUBS) + list(_OPEN))
    _HUB_LOCKS.clear()

def masked_drop_note(facts: dict) -> str:
    """The sentence for frames a stream did not use because their page masks could not be placed, or ""."""
    count = facts.get("masked_frames_dropped")
    if not count:
        return ""
    return (f"{count} screencast frame(s) were dropped because the page masks of this page could not be placed on "
            "them with certainty (a masked part was moving, or not measured in time); they were not used, and none "
            "was served unmasked")


# ── the frame source ──────────────────────────────────────────────────────

class Frame:
    """One image. `t` is when it reached the server (monotonic); `when` is the same moment as epoch seconds,
    and what a frame's age is counted from. The picture is older than that by the time Chrome took to
    draw and send it: 23 to 67 ms (median 27) on a 60 Hz canvas, headless, measured against the page's
    own draw times, and a capture was taken a little before it returned. Chrome's own screencast
    timestamp is not used for it: it is the presentation time, a constant 33 ms after the page drew the
    frame there and up to 8 ms after the frame reached the server, so an age from it can be negative.
    `drawn` is that timestamp less the 33 ms, for the time between two frames: on a busy computer one frame
    arrives late and the next 3 ms after it, and a speed from the arrivals was thirty times the true one."""
    __slots__ = ("img", "t", "seq", "when", "drawn")

    def __init__(self, img: Any, t: float, seq: int, when: Optional[float] = None, stamp: Optional[float] = None):
        self.img, self.t, self.seq = img, t, seq
        self.when = time.time() if when is None else when
        self.drawn = self.when if stamp is None or abs(stamp - self.when) > 2.0 else min(self.when, stamp - 0.033)

    @property
    def age_ms(self) -> float:
        return max(0.0, (time.time() - self.when) * 1000.0)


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
        self._hub: Optional[ScreencastHub] = None
        self._hub_seq = -1
        self._first_size: Optional[str] = None
        self._first_flat: Optional[bool] = None
        self._raw: Optional[str] = None
        self._seq = 0
        self._returned = 0
        self._t = 0.0
        self._stamp = 0.0
        self._arrived_epoch = 0.0
        self._event = asyncio.Event()
        self._arrived = 0
        self._arrivals: list[float] = []
        self._gaps: list[float] = []
        self._cache: Optional[Frame] = None
        self._crop: Optional[tuple[int, int, int, int]] = None
        self.decoded = 0
        self._meta: Any = None
        self._capture_ms: list[float] = []
        # A whole viewport on a Retina screen is 2880x1626 device pixels, over the limit, while at one image
        # pixel per CSS pixel it is 1440x813. When only the device-pixel size is over, the frames are taken
        # (and, for a screencast frame that arrives larger, shrunk) to CSS size, and the result says so.
        dpr = float(geo.get("dpr") or 1)
        area_css = rect["w"] * rect["h"]
        self.css_res = dpr > 1.0001 and area_css * dpr * dpr > MAX_REGION_PIXELS >= area_css
        if self.css_res:
            self.notes.append(
                f"searched at CSS resolution (1 image px per CSS px): the region is {round(rect['w'] * dpr)}x"
                f"{round(rect['h'] * dpr)} device px at devicePixelRatio {dpr:g}, over the {MAX_REGION_PIXELS:,} px "
                f"limit, so details finer than one CSS px are not seen. Give a smaller region to search at full resolution.")
        self.hub_was_running: Optional[bool] = None   # a screencast of the tab already had a frame when this source joined
        self.dropped = 0                # screencast frames dropped for a size that does not map (see _decode_latest)
        self._masked_at_join = 0        # the hub's count of frames dropped for their page masks when this source joined
        self._size: Optional[tuple[int, int]] = None
        self._drop_sizes: list[str] = []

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
        from . import recording
        browser = getattr(self.tab, "browser", None)
        if recording.active_for(browser) is not None:
            return "a recording is running on this browser, and a tab has one screencast"
        hub, why = await _acquire_hub(self.tab, self.geo, self.css_res)
        if hub is None:
            return why
        self._hub = hub
        hub.subs.append(self)
        self._masked_at_join = hub.masked_dropped
        self.hub_was_running = hub.latest is not None
        if hub.latest is not None:      # the newest frame already received: a still screen sends no more
            self._receive(hub.latest)
        frame = await self._first_valid_frame()
        if isinstance(frame, str):
            await self._stop_screencast()
            return frame
        meta = self._meta
        if getattr(meta, "offset_top", 0) or abs(float(getattr(meta, "page_scale_factor", 1) or 1) - 1) > 1e-6:
            await self._stop_screencast()
            return "the page is zoomed or has browser chrome in the frame, so frame pixels do not map to the viewport"
        self.kind = "screencast"
        self._cache = frame
        self._returned = frame.seq
        blank = await self._blank_but_capture_is_not()
        if blank:
            self.kind = "capture"
            self._cache = None
            await self._stop_screencast()
            return blank
        return None

    async def _first_valid_frame(self) -> Any:
        """The first frame of the right size within FIRST_FRAME_WAIT, or why there was none. A frame of another
        size is dropped, not taken as the end of the screencast: another look at the tab may be capturing right
        now, and a capture makes the frames the clip's size while it runs. Only frames of the wrong size for the
        whole wait mean the tab's view is stuck at that size, and a navigation resets it."""
        deadline = time.monotonic() + FIRST_FRAME_WAIT
        wrong: list[str] = []
        while True:
            try:
                frame = await self._wait_frame(max(0.0, deadline - time.monotonic()))
            except VisualError as exc:
                self._returned = self._seq
                if self._first_size and self._first_size not in wrong and len(wrong) < 3:
                    wrong.append(self._first_size)
                if time.monotonic() >= deadline:
                    return (f"every screencast frame in {FIRST_FRAME_WAIT:g} s was {', '.join(wrong)}, not the viewport's "
                            f"size ({exc}): the tab's view is stuck at that size, or a capture was running; "
                            f"navigating the tab resets it")
                continue
            if frame is not None:
                return frame
            if wrong:
                return (f"every screencast frame in {FIRST_FRAME_WAIT:g} s was {', '.join(wrong)}, not the viewport's "
                        f"size: the tab's view is stuck at that size, or a capture was running; "
                        f"navigating the tab resets it")
            dropped = self._hub.masked_dropped - self._masked_at_join if self._hub is not None else 0
            if dropped:
                return (f"no frame within {FIRST_FRAME_WAIT:g} s: {dropped} were dropped because the page masks "
                        f"could not be placed for certain in them (a part that moves or scrolls)")
            return f"no frame within {FIRST_FRAME_WAIT:g} s (a hidden or covered tab sends none)"

    async def _blank_but_capture_is_not(self) -> Optional[str]:
        """A first screencast frame that is wholly one flat colour is checked against one capture of the same region:
        a screencast can send a blank frame for a page that is drawn (seen as white frames of a whole burst).
        When the capture shows something, the frames are not trusted, and the reply says so."""
        hub = self._hub
        if self._first_flat is not True or hub is None or hub.verified:
            return None     # the whole frame has content (the usual case), or an earlier source of the tab checked this
        saved = (self._seq, self._returned, self.decoded, list(self._capture_ms), self.px_per_css, self.origin)
        try:
            cap = await self._capture()
        except Exception:
            return None
        finally:
            self._seq, self._returned, self.decoded = saved[0], saved[1], saved[2]
            self._capture_ms[:] = saved[3]
            self.px_per_css, self.origin = saved[4], saved[5]
        if int(cap.img.max()) - int(cap.img.min()) <= 2:
            hub.verified = True
            return None     # the region really is one colour
        return ("the first screencast frame was one flat colour while a capture of the same region shows content, "
                "so the screencast is not trusted")

    async def _stop_screencast(self) -> None:
        """Leave the tab's screencast; the last source to leave stops it."""
        hub, self._hub = self._hub, None
        if hub is not None:
            with contextlib.suppress(ValueError):
                hub.subs.remove(self)
            await asyncio.shield(_release_hub(hub))

    def _receive(self, frame: tuple) -> None:
        """A frame from the tab's screencast hub: (raw, hub seq, arrival monotonic, arrival epoch, stamp, metadata)."""
        raw, hub_seq, now, epoch, stamp, meta = frame
        self._raw, self._seq, self._t = raw, self._seq + 1, now
        self._hub_seq = hub_seq
        self._arrived_epoch = epoch
        self._meta = meta
        self._stamp = stamp
        self._arrived += 1
        if self._arrivals and len(self._gaps) < 5000:
            self._gaps.append((now - self._arrivals[-1]) * 1000)
        self._arrivals[:] = [now]
        self._event.set()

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
                got = self._decode_latest()
                if got is not None:
                    return got
                continue    # a frame whose size does not map was dropped: look for the next one
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            self._event.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._event.wait(), left)

    def has_unseen(self) -> bool:
        """A screencast frame has reached the server that no call has returned yet."""
        return self.kind == "screencast" and self._seq != self._returned

    def _decode_latest(self) -> Optional[Frame]:
        """The newest raw frame as a Frame, or None when its size does not map to the viewport and it was
        dropped (counted in `dropped`). A frame of another size than the first one, or whose width and height
        scale by different amounts, is from before a resize or an emulation change, or has a scrollbar or
        browser chrome in it: cropping it with the first frame's numbers would read the wrong pixels, so it
        is not used, and the next frame is taken."""
        if self._hub is not None and self._hub_seq >= 0:
            full = self._hub.decoded(self._raw, self._hub_seq)     # decoded once for every source on the tab; only read here
        else:
            full = _decode(base64.b64decode(self._raw))
        h, w = full.shape[:2]
        iw, ih = float(self.geo["innerW"]), float(self.geo["innerH"])
        if self.css_res and w > iw * 1.01 and abs(w / iw - h / ih) <= 0.02 * (w / iw):
            import cv2
            full = cv2.resize(full, (max(1, round(iw)), max(1, round(ih))), interpolation=cv2.INTER_AREA)
            h, w = full.shape[:2]
        fx, fy = w / iw, h / ih
        dpr = float(self.geo.get("dpr") or 1)
        # A frame is at CSS size or at device size (a Retina screen, a 1x emulation); anything else is a view that
        # was resized under it (a clipped capture running, or stuck at its clip's size) or a frame from before an
        # emulation change, and its pixels would be read as the wrong place.
        scale_ok = any(abs(fx - r) <= 0.02 * r for r in {1.0, dpr})
        bad = (abs(fx - fy) > 0.02 * max(fx, fy) or not scale_ok
               or (self._size is not None and (w, h) != self._size))
        if bad:
            if self._size is None:
                self._first_size = f"{w}x{h}"
                raise VisualError(f"a screencast frame is {w}x{h} for a {iw:g}x{ih:g} viewport; "
                                  f"its pixels do not map to the viewport")
            self.dropped += 1
            self._returned = self._seq
            if len(self._drop_sizes) < 3 and f"{w}x{h}" not in self._drop_sizes:
                self._drop_sizes.append(f"{w}x{h}")
            return None
        if self._size is None:
            self._first_flat = int(full.max()) - int(full.min()) <= 2
        self._size = (w, h)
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
        return Frame(full[y0:y1, x0:x1].copy(), self._t, self._seq, self._arrived_epoch, self._stamp)

    async def _capture(self) -> Frame:
        from nodriver.cdp import page as cdp_page
        from . import image_output
        started = time.monotonic()
        ctx = await image_output.viewport_context(self.tab, timeout=3.0)
        clip = image_output.viewport_clip({"x": self.rect["x"], "y": self.rect["y"],
                                           "width": self.rect["w"], "height": self.rect["h"]}, ctx)
        data = await asyncio.wait_for(self.tab.send(cdp_page.capture_screenshot(
            format_="png", clip=cdp_page.Viewport(**clip, scale=(1.0 / float(ctx.get("dpr") or 1) if self.css_res else 1.0)),
            capture_beyond_viewport=True)),
            CAPTURE_TIMEOUT)
        img = _decode(base64.b64decode(data))
        want = (self.rect["w"] * float(ctx.get("dpr") or 1) * (1.0 / float(ctx.get("dpr") or 1) if self.css_res else 1.0),
                self.rect["h"] * float(ctx.get("dpr") or 1) * (1.0 / float(ctx.get("dpr") or 1) if self.css_res else 1.0))
        if abs(img.shape[1] - want[0]) > max(2.0, 0.02 * want[0]) or abs(img.shape[0] - want[1]) > max(2.0, 0.02 * want[1]):
            raise VisualError(f"a capture of {self.rect['w']:g}x{self.rect['h']:g} CSS px came out {img.shape[1]}x{img.shape[0]} px, "
                              f"not {want[0]:.0f}x{want[1]:.0f}: the tab's view is at another size than its viewport "
                              f"(navigating the tab resets it)")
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
        return Frame(img, now, self._seq, time.time())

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
            got = self._decode_latest()
            if got is not None:
                self._cache = got
            elif self._cache is None:
                raise VisualError("every screencast frame so far had a size that does not map to the viewport")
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
        if self.css_res:
            out["resolution"] = "css"
        if self.dropped:
            out["dropped_frames"] = self.dropped
            out["dropped_frame_sizes"] = list(self._drop_sizes)
        if self._hub is not None and self._hub.masked_dropped > self._masked_at_join:
            out["masked_frames_dropped"] = self._hub.masked_dropped - self._masked_at_join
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


def mask_stats(mask: Any, src: FrameSource, offset: tuple[int, int] = (0, 0)) -> dict:
    """Count, centroid and bounding box of the true pixels, in viewport CSS pixels. `offset` is the
    mask's top left inside the source's image (a sub-region), in image pixels."""
    import numpy as np
    ys, xs = np.nonzero(mask)
    n = int(xs.size)
    if not n:
        return {"pixels": 0}
    ox, oy = offset
    cx, cy = src.to_css(float(xs.mean()) + 0.5 + ox, float(ys.mean()) + 0.5 + oy)
    x0, y0 = src.to_css(float(xs.min()) + ox, float(ys.min()) + oy)
    x1, y1 = src.to_css(float(xs.max()) + 1 + ox, float(ys.max()) + 1 + oy)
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


def box_stats(src: FrameSource, img: Any, ref: Any, part: tuple, *, rgb: Optional[tuple], tolerance: int,
              threshold: int, components: bool, min_area: int, max_objects: int) -> dict:
    """What one box of a frame holds: the pixels of `rgb`, or with no rgb the pixels that differ from `ref`.
    `part` is the box's entry of region_slices."""
    rows, cols, off = part
    mask = (color_mask(img[rows, cols], rgb, tolerance) if rgb is not None
            else diff_mask(ref[rows, cols], img[rows, cols], threshold))
    objs = None
    if components:
        mask, objs, _n = split_objects(mask, src, off, min_area, max_objects)
    st = mask_stats(mask, src, off)
    if objs is not None:
        st["objects"] = objs
    return st


# ── objects: connected pieces of a mask ───────────────────────────────────

MAX_OBJECTS = 200                    # an upper bound on what one frame may report


def region_slices(rects: list[dict], src: FrameSource, shape: tuple) -> list[tuple[slice, slice, tuple[int, int]]]:
    """For each viewport-CSS rect {x, y, w, h}: the rows and columns of the source's image it covers,
    and the offset of its top left in that image. The image is the union of the rects."""
    h, w = shape[:2]
    out = []
    for r in rects:
        x0 = int(round((r["x"] - src.origin[0]) * src.px_per_css))
        y0 = int(round((r["y"] - src.origin[1]) * src.px_per_css))
        x1 = int(round((r["x"] + r["w"] - src.origin[0]) * src.px_per_css))
        y1 = int(round((r["y"] + r["h"] - src.origin[1]) * src.px_per_css))
        x0, y0 = min(max(0, x0), w - 1), min(max(0, y0), h - 1)
        x1, y1 = max(x0 + 1, min(w, x1)), max(y0 + 1, min(h, y1))
        out.append((slice(y0, y1), slice(x0, x1), (x0, y0)))
    return out


def split_objects(mask: Any, src: FrameSource, offset: tuple[int, int] = (0, 0), min_area: float = 20.0,
                  cap: int = 20) -> tuple[Any, list[dict], int]:
    """Split a mask into 8-connected objects. Objects under `min_area` (CSS px squared) are noise: they are
    removed from the mask that is returned, so a count taken from it holds objects only. Returns
    (mask without the noise, the largest `cap` objects largest first, the number of objects found).
    Each object: x, y (centroid, whole CSS px, what mouse_click_xy takes), cx, cy (the same, to 0.1),
    bbox, pixels (image pixels), area (CSS px squared). Two objects that touch, even by a corner, are one."""
    import cv2
    import numpy as np
    n, labels, stats, cents = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    ppc2 = src.px_per_css ** 2
    min_px = max(1.0, min_area * ppc2)
    keep = [i for i in range(1, n) if stats[i, cv2.CC_STAT_AREA] >= min_px]
    if len(keep) != n - 1:
        good = np.zeros(n, dtype=bool)
        good[keep] = True
        mask = good[labels]
    keep.sort(key=lambda i: -int(stats[i, cv2.CC_STAT_AREA]))
    ox, oy = offset
    objs = []
    for i in keep[:max(1, cap)]:
        x, y, w, h, area = (int(stats[i, k]) for k in (cv2.CC_STAT_LEFT, cv2.CC_STAT_TOP, cv2.CC_STAT_WIDTH,
                                                       cv2.CC_STAT_HEIGHT, cv2.CC_STAT_AREA))
        cx, cy = src.to_css(float(cents[i][0]) + 0.5 + ox, float(cents[i][1]) + 0.5 + oy)
        bx0, by0 = src.to_css(x + ox, y + oy)
        bx1, by1 = src.to_css(x + w + ox, y + h + oy)
        objs.append({"x": int(round(cx)), "y": int(round(cy)), "cx": round(cx, 1), "cy": round(cy, 1),
                     "bbox": {"x": round(bx0, 1), "y": round(by0, 1), "width": round(bx1 - bx0, 1),
                              "height": round(by1 - by0, 1)},
                     "pixels": area, "area": round(area / ppc2, 1)})
    return mask, objs, len(keep)


# ── following objects between frames ──────────────────────────────────────

def _note_size(track: dict) -> None:
    box = track.get("bbox")
    if box:
        track.setdefault("sizes", []).append((box["width"], box["height"]))

class Tracker:
    """Follows objects from frame to frame by nearest centroid, and gives each a velocity.

    Each frame's objects are paired with the tracks' last positions, nearest pair first, when the
    distance is within `max_jump` (CSS px); an object left over starts a track, and a track with no
    object for more than `max_missed` frames ends. Time is the frames' own `when` (their arrival), so a slow frame
    does not bend a speed. The velocity is the least-squares slope of the track's last `window`
    samples, in CSS px per second, and is None under two samples.

    What it cannot do: objects that cross or touch swap or merge (two touching objects are one
    object to the mask, so one track follows the pair; `crossings()` lists those frames), an object hidden for more than `max_missed`
    frames comes back as a new track, and the positions are the centroids of the pixels seen, so a
    partly hidden object appears to move.
    """

    def __init__(self, max_jump: float, max_missed: int = 2, window: int = 6):
        self.max_jump, self.max_missed, self.window = float(max_jump), int(max_missed), int(window)
        self.tracks: list[dict] = []
        self._next = 1
        self.frames = 0
        self._events: dict[tuple, dict] = {}    # (kind, ids) -> a run of frames where tracks touched
        self._recent: dict[int, int] = {}       # track id -> the frame index of its last touch or merge

    def update(self, objs: list[dict], when: float) -> None:
        self.frames += 1
        live = [t for t in self.tracks if t["missed"] <= self.max_missed]
        pairs = sorted(((math.hypot(o["cx"] - t["pts"][-1][1], o["cy"] - t["pts"][-1][2]), ti, oi)
                        for ti, t in enumerate(live) for oi, o in enumerate(objs)), key=lambda p: p[0])
        used_t: set[int] = set()
        used_o: set[int] = set()
        for dist, ti, oi in pairs:
            if dist > self.max_jump:
                break
            if ti in used_t or oi in used_o:
                continue
            used_t.add(ti)
            used_o.add(oi)
            t = live[ti]
            t["pts"].append((when, objs[oi]["cx"], objs[oi]["cy"]))
            t["area"], t["missed"] = objs[oi]["area"], 0
            t["bbox"] = objs[oi].get("bbox")
            _note_size(t)
        self._note_crossings(live, objs, used_t, used_o, when=when)
        for ti, t in enumerate(live):
            if ti not in used_t:
                t["missed"] += 1
        for oi, o in enumerate(objs):
            if oi not in used_o:
                tid = self._next
                near = [i for i, f in self._recent.items() if self.frames - f <= self.max_missed + 3
                        and any(t["id"] == i and math.hypot(o["cx"] - t["pts"][-1][1], o["cy"] - t["pts"][-1][2])
                                <= self.max_jump for t in self.tracks)]
                if near:
                    self._event("reappeared", (tid, near[0]), when)
                self.tracks.append({"id": tid, "pts": [(when, o["cx"], o["cy"])], "area": o["area"],
                                    "missed": 0, "bbox": o.get("bbox")})
                _note_size(self.tracks[-1])
                self._next += 1

    def _event(self, kind: str, ids: tuple, when: float) -> None:
        key = (kind, tuple(sorted(ids)))
        ev = self._events.get(key)
        if ev is not None and ev["last_frame"] >= self.frames - 1:
            ev["last_frame"], ev["last_when"] = self.frames, when
        else:
            self._events[key] = {"kind": kind, "tracks": list(key[1]), "first_frame": self.frames,
                                 "last_frame": self.frames, "first_when": when, "last_when": when}
            if ev is not None:   # an earlier run of the same pair: keep it, under a numbered key
                self._events[key + (len(self._events),)] = ev
        for i in key[1]:
            self._recent[i] = self.frames

    def _note_crossings(self, live: list, objs: list, used_t: set, used_o: set, when: float) -> None:
        """Two tracks whose objects touch in this frame, or a track with no object that was last seen inside the
        box of an object another track took (the two became one object): their ids may be swapped after it."""
        matched = [t for ti, t in enumerate(live) if ti in used_t]
        for a in range(len(matched)):
            for b in range(a + 1, len(matched)):
                ba, bb = matched[a].get("bbox"), matched[b].get("bbox")
                if ba and bb and (ba["x"] <= bb["x"] + bb["width"] + 1 and bb["x"] <= ba["x"] + ba["width"] + 1
                                  and ba["y"] <= bb["y"] + bb["height"] + 1 and bb["y"] <= ba["y"] + ba["height"] + 1):
                    self._event("touch", (matched[a]["id"], matched[b]["id"]), when)
        for ti, t in enumerate(live):
            if ti in used_t:
                continue
            _w, lx, ly = t["pts"][-1]
            for other in matched:
                bx = other.get("bbox")
                if bx and bx["x"] - 1 <= lx <= bx["x"] + bx["width"] + 1 and bx["y"] - 1 <= ly <= bx["y"] + bx["height"] + 1:
                    self._event("merged", (t["id"], other["id"]), when)
                    break

    def crossings(self, t0: float) -> list[dict]:
        """The runs of frames where two tracks touched or merged, or a track began where one had just touched or merged.
        After one of these the ids may be swapped: the tracker does not know which object is which."""
        said = {"touch": "the two objects touched or overlapped", "merged": "one object took the place of the other "
                "(they were one object to the mask)", "reappeared": "a new id began next to a track that had touched or merged"}
        out = []
        for ev in sorted(self._events.values(), key=lambda e: (e["first_frame"], e["tracks"])):
            out.append({"kind": ev["kind"], "tracks": ev["tracks"], "what": said[ev["kind"]],
                        "frames": [ev["first_frame"], ev["last_frame"]],
                        "ms": [round((ev["first_when"] - t0) * 1000), round((ev["last_when"] - t0) * 1000)],
                        "ids_may_be_swapped_after": True})
        return out

    def passes(self, t0: float, mid_x: float, mid_y: float) -> list[dict]:
        """How often objects go by the middle of the watched region (viewport CSS px).

        Tracks that moved mainly along one axis (at least twice as far as across, and more than their own
        size) are grouped by direction and by lane: their mean position on the other axis, within about one
        object's size of each other. Each gives the moment it crossed the middle, between two samples; a track
        that did not cross it does not count. Nothing is predicted."""
        found = []      # (direction, lane position, size across, ms, track id)
        for t in self.tracks:
            if len(t["pts"]) < 2 or not t.get("sizes"):
                continue
            widths, heights = (sorted(s[k] for s in t["sizes"])[len(t["sizes"]) // 2] for k in (0, 1))
            steps = [(abs(b[1] - a[1]), abs(b[2] - a[2])) for a, b in zip(t["pts"], t["pts"][1:])]
            axis = 1 if sorted(s[0] for s in steps)[len(steps) // 2] >= sorted(s[1] for s in steps)[len(steps) // 2] else 2
            along, wide = (widths, heights) if axis == 1 else (heights, widths)
            for pts in _straight_runs(t["pts"], axis, along, wide):
                net, across = pts[-1][axis] - pts[0][axis], pts[-1][3 - axis] - pts[0][3 - axis]
                if abs(net) < along or abs(net) < 2 * abs(across):
                    continue
                mid, sign = (mid_x if axis == 1 else mid_y), (1 if net > 0 else -1)
                for a, b in zip(pts, pts[1:]):
                    before, after = (a[axis] - mid) * sign, (b[axis] - mid) * sign
                    if before < 0 <= after:
                        when = a[0] + (b[0] - a[0]) * (-before / (after - before))
                        direction = (("right" if sign > 0 else "left") if axis == 1 else ("down" if sign > 0 else "up"))
                        lane = sum(p[3 - axis] for p in pts) / len(pts)
                        found.append((direction, lane, wide, round((when - t0) * 1000), t["id"]))
                        break
        groups: list[list[tuple]] = []
        for item in sorted(found, key=lambda f: (f[0], f[1])):
            last = groups[-1] if groups else None
            if last and last[0][0] == item[0] and item[1] - sum(f[1] for f in last) / len(last) <= item[2]:
                last.append(item)
            else:
                groups.append([item])
        swapped = {i for ev in self._events.values() for i in ev["tracks"]}
        out = []
        for g in groups:
            times = sorted(f[3] for f in g)
            gaps = sorted(b - a for a, b in zip(times, times[1:]))
            row = {"lane": round(sum(f[1] for f in g) / len(g)), "direction": g[0][0], "count": len(g),
                   "at_ms": times, "every_ms": None}
            if gaps:
                n = len(gaps)
                row["every_ms"] = round((gaps[(n - 1) // 2] + gaps[n // 2]) / 2)
                row["spread_ms"] = gaps[-1] - gaps[0]
            if swapped.intersection(f[4] for f in g):
                row["ids_may_be_swapped"] = True
            out.append(row)
        return out

    def velocity(self, track: dict) -> Optional[tuple[float, float]]:
        pts = track["pts"][-self.window:]
        if len(pts) < 2 or pts[-1][0] <= pts[0][0]:
            return None
        ts = [p[0] for p in pts]
        return _slope(ts, [p[1] for p in pts]) or 0.0, _slope(ts, [p[2] for p in pts]) or 0.0

    def report(self, t0: float, max_tracks: int = 20, inline_points: int = 400) -> tuple[list[dict], list[dict], bool]:
        """(tracks for the reply, the full tracks for a file, whether the reply was thinned).
        Tracks are ordered by how many frames they were seen in, then by size; the reply holds at most
        `inline_points` positions in all, thinned evenly per track with the first and last kept."""
        ranked = sorted(self.tracks, key=lambda t: (-len(t["pts"]), -t["area"]))[:max(1, max_tracks)]
        total = sum(len(t["pts"]) for t in ranked)
        stride = max(1, math.ceil(total / max(1, inline_points)))
        reply, full = [], []
        for t in ranked:
            v = self.velocity(t)
            pts = [[round((w - t0) * 1000), round(x, 1), round(y, 1)] for w, x, y in t["pts"]]
            head = {"id": t["id"], "frames": len(pts), "area": t["area"],
                    "vx": None if v is None else round(v[0], 1), "vy": None if v is None else round(v[1], 1),
                    "speed": None if v is None else round(math.hypot(*v), 1),
                    "first": pts[0], "last": pts[-1]}
            thin = pts[::stride]
            if thin[-1] != pts[-1]:
                thin.append(pts[-1])
            reply.append({**head, "positions": thin})
            full.append({**head, "positions": pts})
        return reply, full, stride > 1


def _straight_runs(pts: list, axis: int, along: float, wide: float) -> list[list]:
    """A track's samples cut where it cannot be one object going one way: a step across the motion by more than
    the object's size (the id passed to an object in another lane), or a way back of more than half of it from
    the farthest point reached (a bounce, or the id passed to an object going the other way)."""
    runs: list[list] = []
    run, far, sign = [pts[0]], 0, 0          # far: the index in run of the farthest point reached
    for p in pts[1:]:
        if abs(p[3 - axis] - run[-1][3 - axis]) > wide:
            runs.append(run)
            run, far, sign = [p], 0, 0
            continue
        run.append(p)
        if not sign:
            if abs(p[axis] - run[0][axis]) > along / 2:
                sign, far = (1 if p[axis] > run[0][axis] else -1), len(run) - 1
        elif (p[axis] - run[far][axis]) * sign > 0:
            far = len(run) - 1
        elif (run[far][axis] - p[axis]) * sign > along / 2:
            runs.append(run[:far + 1])
            run, sign, far = run[far:], -sign, len(run) - far - 1
    runs.append(run)
    return [r for r in runs if len(r) > 1]


# ── lanes: the edge and cooldown rules of wait_for_pixel's stream mode ──────

class LaneState:
    """One lane of a stream: when its condition goes false to true (an edge) and when an edge may act.

    "rising": acts on a frame where the condition is true and the last frame judged had it false, so one
    note that stays in view over many frames acts once. "level": acts on every frame where it is true,
    at most once per cooldown. Either way an act closer than `cooldown_ms` (frame arrival times) to the
    last one is counted in `suppressed` and does nothing: a note whose pixels flicker for a frame is not
    a second note. `fell` is True on the frame where the condition went from true to false. The state
    before the first frame is false, so a lane already lit on the first frame is an edge."""

    def __init__(self, cooldown_ms: float, edge: str = "rising") -> None:
        self.cooldown = cooldown_ms / 1000.0
        self.edge = edge
        self.met = False
        self.last_act: Optional[float] = None
        self.edges = 0           # acts
        self.suppressed = 0      # edges the cooldown refused
        self.frames_met = 0

    def update(self, met: bool, t: float) -> tuple[bool, bool]:
        """(act, fell) for a frame judged at monotonic time t."""
        was, self.met = self.met, met
        if met:
            self.frames_met += 1
        wants = met and (not was if self.edge == "rising" else True)
        act = False
        if wants:
            if self.last_act is not None and t - self.last_act < self.cooldown:
                if self.edge == "rising":
                    self.suppressed += 1
            else:
                self.last_act, act = t, True
                self.edges += 1
        return act, (was and not met)

    def tick(self, t: float) -> bool:
        """edge "level" with no newer frame: acts when the lane still holds and its cooldown is over."""
        if self.edge != "level" or not self.met:
            return False
        if self.last_act is not None and t - self.last_act < self.cooldown:
            return False
        self.last_act = t
        self.edges += 1
        return True

    def until_next(self, t: float) -> Optional[float]:
        """Seconds until a lane that holds may act again (edge "level"), or None."""
        if self.edge != "level" or not self.met:
            return None
        return 0.0 if self.last_act is None else max(0.0, self.last_act + self.cooldown - t)


# ── where the note is: speed from successive frames and the press time ───────

def _slope(ts: list[float], vs: list[float]) -> Optional[float]:
    n = len(ts)
    if n < 2:
        return None
    mt, mv = sum(ts) / n, sum(vs) / n
    den = sum((t - mt) ** 2 for t in ts)
    if den <= 1e-12:
        return None
    return sum((t - mt) * (v - mv) for t, v in zip(ts, vs)) / den


def note_speed(points: list[tuple], clip_top: float, clip_bottom: float, sign: Optional[int] = None,
               clip_slack: float = 1.5) -> Optional[float]:
    """Signed speed (CSS px a second, positive is down) of the note whose frames are `points`, each
    (epoch time, top, bottom, centre y) of the matched pixels' bounding box in viewport CSS px.

    The leading edge is followed, not the centre: a note entering the box grows from its edge, which moves the
    centre at half the speed or less. A frame where the leading edge sits on the box's own edge (cut by
    it) is left out. `sign` is the direction when known; otherwise it is read from the centre's slope.
    None when fewer than two usable frames, or the edge went the other way."""
    if len(points) < 2:
        return None
    if sign is None:
        c = _slope([p[0] for p in points], [p[3] for p in points])
        if c is None or abs(c) < 1.0:
            return None
        sign = 1 if c > 0 else -1
    use = [(p[0], p[2] if sign > 0 else p[1]) for p in points
           if (p[2] < clip_bottom - clip_slack if sign > 0 else p[1] > clip_top + clip_slack)]
    v = _slope([t for t, _ in use], [y for _, y in use])
    if v is None or v * sign <= 0:
        return None
    return v


def plan_press(lead_y: float, hit_y: float, speed: float) -> tuple[float, float]:
    """(seconds from the frame to press, px past the line). A note already past hit_y, or moving away
    from it, is pressed at once (0.0) and the second number says how far past it is."""
    delay = (hit_y - lead_y) / speed
    if delay < 0:
        return 0.0, abs(hit_y - lead_y)
    return delay, 0.0
