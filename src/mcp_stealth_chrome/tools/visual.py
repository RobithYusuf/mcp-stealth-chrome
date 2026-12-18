"""wait_for_pixel and screenshot_burst: a closed loop on what the screen shows, on the server.

The engine is visual.py (the frame source, the searches). Both tools read frames of a region of
the viewport and say which source they used and how many ms a frame took.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
from typing import Any, Literal, Optional

from .. import server as _srv
from .. import visual
from .._app import mcp
from .. import image_output as _image_output
from ..helpers import confined_output_path, err, ok, select_tab, ts_filename, write_private
from ..humanize import move_pointer
from ..state import SCREENSHOT_DIR
from ..visual import FrameSource, VisualError


def _int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise VisualError(f"{name} must be a whole number from {low} to {high}, got {value!r}")
    return value


# ── wait_for_pixel ────────────────────────────────────────────────────────

MAX_REGIONS = 16


def _check_regions(regions: Any) -> None:
    if not isinstance(regions, list) or not regions:
        raise VisualError("regions must be a non-empty list of {x, y, width, height} in viewport CSS pixels")
    if len(regions) > MAX_REGIONS:
        raise VisualError(f"regions takes at most {MAX_REGIONS} boxes, got {len(regions)}")
    for i, r in enumerate(regions):
        if not isinstance(r, dict):
            raise VisualError(f"regions[{i}] must be an object {{x, y, width, height}}, got {r!r}")


def _split_region_actions(regions: list) -> tuple[list, list[tuple[Optional[str], bool]]]:
    """regions without their action keys, and per box (then_key, then_click). A box takes one action."""
    clean, actions = [], []
    for i, r in enumerate(regions):
        key, click = r.get("then_key"), r.get("then_click", False)
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise VisualError(f"regions[{i}].then_key must be a key name such as 'ArrowLeft', got {key!r}")
        if not isinstance(click, bool):
            raise VisualError(f"regions[{i}].then_click must be true or false, got {click!r}")
        if key and click:
            raise VisualError(f"regions[{i}]: give then_key or then_click, not both")
        clean.append({k: v for k, v in r.items() if k not in ("then_key", "then_click")})
        actions.append((key or None, click))
    return clean, actions


def _region_list(regions: Any, geo: dict) -> tuple[list[dict], list[str]]:
    _check_regions(regions)
    rects, notes = [], []
    for i, r in enumerate(regions):
        try:
            rect, n = visual.clip_region(r, geo)
        except VisualError as e:
            raise VisualError(f"regions[{i}]: {e}") from None
        rects.append(rect)
        notes += [f"regions[{i}]: {m}" for m in n]
    return rects, notes


def _union(rects: list[dict]) -> dict:
    x0, y0 = min(r["x"] for r in rects), min(r["y"] for r in rects)
    x1, y1 = max(r["x"] + r["w"] for r in rects), max(r["y"] + r["h"] for r in rects)
    return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}


@mcp.tool()
async def wait_for_pixel(
    region: Optional[dict] = None,
    condition: Literal["changed", "color", "stable"] = "changed",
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
) -> str:
    """Wait on the pixels of a region, on the server, with no round trip per frame.

    region: {x, y, width, height} in viewport CSS pixels (origin: the viewport's top left, not the
    page's). Leave it out to search the whole viewport, which is the default and what to use when the
    target may have moved out of a smaller box. The part outside the viewport is cut and said, a region
    with no area or none inside is refused. timeout_ms (default 10000) ends the wait with an error.
    condition:
      "changed": more than `threshold` (0-255, the largest channel difference) away from the first
        frame in at least `min_pixels` pixels. x, y is the centroid of the changed pixels.
      "color": at least `min_pixels` pixels within `tolerance` (per channel) of `color`
        ("#rrggbb" or "#rgb"). x, y is the centroid of the matching pixels, bbox their box.
      "stable": no change (as in "changed", against the last frame that differed) for `stable_ms`.
    components: split the matched pixels into connected objects (8-connected, so objects that touch are
      one) and list them as `objects`, largest first, at most max_objects (default 20): each has x, y
      (centroid, whole CSS px for mouse_click_xy), cx, cy (to 0.1), bbox, pixels and area (CSS px
      squared). Objects under min_area (CSS px squared, default 20) are noise: they are dropped before
      the condition is judged, so pixels, x, y and bbox of the reply are of the objects kept. Without it
      one bbox joins every matched pixel, so two notes far apart read as one wide box. Not for "stable".
    regions: a list of boxes (up to 16, same form as region; region and regions are not both given),
      each judged on its own in one wait on one frame stream (the frames are of the box that holds them
      all, at most 4 million px). A box may carry its own then_key or then_click (one of them): on the
      frame that ends the wait, every box that met on that frame has its action sent, one press each, in
      box order, with no round trip (a 4-lane rhythm game: one key per lane). The reply has
      `regions[i].pressed` and `pressed_regions` (which boxes fired, with sent_ms_after_frame for each).
      The top-level then_key / then_click still work, and are not combined with per-box ones. The reply has `regions`: per box index, region, met, pixels, and x, y,
      bbox, objects when met; x, y, bbox and pixels at the top are of the first box that met. require
      "any" (default) ends at the first frame where one box met, and the other boxes are shown as that
      frame had them; "all" waits for a frame where every box met. Not for "stable".
    then_key / then_click: the action on detection, with no round trip. then_key sends a real key press
      ("ArrowLeft", "Space", "Shift+a"; the same names as press_key) at once; then_click moves the
      pointer to the found centroid (the largest object with components) and clicks. Neither checks what
      the page did. press_after_ms: send the press this long after the frame that met the condition was
      RECEIVED (not after it was noticed), so the frame's age is already spent; None presses at once. If the
      frame is already older than that, it presses at once and `late_by_ms` says by how much.
      `pressed` reports sent_ms_after_frame (frame received to just before the key or the press went to
      Chrome; a few ms over press_after_ms, the input path's own work), dispatch_ms (until Chrome
      acknowledged it) and detect_ms_after_frame (frame received to the condition found met). A click
      first moves the pointer to the point (hover), before the wait. Held keys and modifiers set with key_down apply as for press_key.
    Returns JSON {met, x, y, bbox, pixels, waited_ms, frames, ms_per_frame, source, frame_age_ms,
    frame_age_from}; x and y are viewport CSS pixels, so mouse_click_xy takes them, and save_as in
    workflow_run keeps them. frame_age_ms is how long ago the frame that met the condition reached the
    server, when the tool built its answer. The picture is older than that by the time Chrome took to
    draw and send it (23 to 67 ms, median 27, on a 60 Hz canvas, headless; not measured per call), so the
    screen has moved on by frame_age_ms plus about that: lead a timed press by both. A miss after timeout_ms is an error that says how many frames were
    sampled and the best count seen, and whether the whole viewport or a box was searched. Use it in
    workflow_run: key_down, wait_for_pixel, key_up. It reads the screen, not the page. source "auto"
    uses the screencast when it can (about 16 ms a frame), else clipped captures.
    A whole viewport whose device-pixel size is over 4 million px (1440x813 CSS px at devicePixelRatio 2 is
    2880x1626) is searched at 1 image px per CSS px, and the reply says so (`resolution: "css"` and a note).
    timeout_ms counts from the call, the opening of the frame source included; waited_ms is until the
    condition was found (a press that follows is in `pressed`), and the reply says when it is over timeout_ms
    and why (the first frame took that long). The newest frame already received is judged before the wait ends
    or a new one is awaited; `answered_from` says "held_frame" when the frame that met the condition had
    already arrived when it was looked at (its age is frame_age_ms) and "new_frame" when it was waited for.
    on_timeout: "error" (default) returns an error string on a miss; "result" returns a normal
    result {met: false, timed_out: true, most_seen, waited_ms, frames, ...}, so a workflow `if` or repeat_until
    can test ${name.met} instead of failing on a miss.
    """
    try:
        if condition not in ("changed", "color", "stable"):
            raise VisualError(f"condition must be changed, color or stable, got {condition!r}")
        if source not in ("auto", "screencast", "capture"):
            raise VisualError(f"source must be auto, screencast or capture, got {source!r}")
        if require not in ("any", "all"):
            raise VisualError(f"require must be any or all, got {require!r}")
        _int(tolerance, "tolerance", 0, 255)
        _int(threshold, "threshold", 0, 255)
        _int(min_pixels, "min_pixels", 1, 1_000_000)
        _int(stable_ms, "stable_ms", 1, 600_000)
        _int(timeout_ms, "timeout_ms", 1, 600_000)
        _int(min_area, "min_area", 1, 1_000_000)
        _int(max_objects, "max_objects", 1, visual.MAX_OBJECTS)
        if press_after_ms is not None:
            _int(press_after_ms, "press_after_ms", 0, 60_000)
        if not isinstance(components, bool) or not isinstance(then_click, bool):
            raise VisualError("components and then_click must be true or false")
        if regions is not None and region is not None:
            raise VisualError("give region or regions, not both")
        if on_timeout not in ("error", "result"):
            raise VisualError(f"on_timeout must be error or result, got {on_timeout!r}")
        region_actions: list[tuple[Optional[str], bool]] = []
        if regions is not None:
            _check_regions(regions)
            regions, region_actions = _split_region_actions(regions)
        per_region_action = any(k or c for k, c in region_actions)
        if per_region_action and (then_key or then_click):
            raise VisualError("give the top-level then_key / then_click or the ones inside regions, not both")
        if condition == "stable" and (components or regions is not None or then_key or then_click):
            raise VisualError("components, regions, then_key and then_click need a place to look at: "
                              "use condition 'changed' or 'color' (stable has no position)")
        if then_key and then_click:
            raise VisualError("give then_key or then_click, not both")
        if press_after_ms is not None and not (then_key or then_click or per_region_action):
            raise VisualError("press_after_ms times a press: give then_key or then_click with it")
        rgb = None
        if condition == "color":
            if color is None:
                raise VisualError("condition 'color' needs color, as '#rrggbb'")
            rgb = visual.parse_color(color)
        elif color is not None:
            raise VisualError(f"color is only for condition 'color', not {condition!r}; nothing was waited for")
        key_params = None
        if then_key:
            from ..identity import key_event_params
            try:
                key_params = key_event_params(then_key)
            except ValueError as e:
                raise VisualError(f"then_key: {e}; nothing was waited for") from None
        region_keys: list[Optional[dict]] = [None] * len(region_actions)
        for i, (rk, _rc) in enumerate(region_actions):
            if rk:
                from ..identity import key_event_params
                try:
                    region_keys[i] = key_event_params(rk)
                except ValueError as e:
                    raise VisualError(f"regions[{i}].then_key: {e}; nothing was waited for") from None
        tab_obj = select_tab(tab)
        if key_params is not None or any(region_keys):
            from .. import held_input
            if key_params is not None:
                key_params = held_input.with_modifiers(tab_obj, key_params)
            region_keys = [held_input.with_modifiers(tab_obj, k) if k else None for k in region_keys]
        geo = await visual.geometry(tab_obj)
        if regions is not None:
            rects, notes = _region_list(regions, geo)
            rect = _union(rects)
        else:
            rect, notes = visual.clip_region(region, geo)
            rects = [rect]
        started = time.monotonic()
        deadline = started + timeout_ms / 1000.0
        multi = regions is not None
        async with FrameSource(tab_obj, geo, rect, source) as src:
            notes += src.notes
            first = await src.current()
            setup_ms = round((time.monotonic() - started) * 1000)
            held = True
            extra = 0
            ref, frames, best = first.img, 1, 0
            last_change = time.monotonic()
            met: Optional[dict] = None
            per: list[dict] = []
            frame = first
            slices = None
            ppc2 = 1.0

            def judge(img: Any) -> list[dict]:
                nonlocal slices, ppc2
                if slices is None:
                    slices = visual.region_slices(rects, src, img.shape)
                out = []
                for rows, cols, off in slices:
                    if condition == "color":
                        mask = visual.color_mask(img[rows, cols], rgb, tolerance)
                    else:
                        mask = visual.diff_mask(ref[rows, cols], img[rows, cols], threshold)
                    objs = None
                    if components:
                        mask, objs, _n = visual.split_objects(mask, src, off, min_area, max_objects)
                    st = visual.mask_stats(mask, src, off)
                    if objs is not None:
                        st["objects"] = objs
                    out.append(st)
                return out

            while True:
                now = time.monotonic()
                if condition != "stable":
                    if condition == "color" or frame is not first:
                        per = judge(frame.img)
                        best = max(best, max(st["pixels"] for st in per))
                        hits = [st["pixels"] >= min_pixels for st in per]
                        if (all(hits) if require == "all" else any(hits)):
                            met = per[hits.index(True)] if require == "any" else per[0]
                            break
                else:  # stable
                    if frame is not first:
                        n = int(visual.diff_mask(ref, frame.img, threshold).sum())
                        best = max(best, n)
                        if n >= min_pixels:
                            ref, last_change = frame.img, time.monotonic()
                    if time.monotonic() - last_change >= stable_ms / 1000.0:
                        met = {"pixels": 0, "stable_for_ms": round((time.monotonic() - last_change) * 1000)}
                        break
                if now >= deadline:
                    if condition != "stable" and extra < 3 and src.has_unseen():
                        # a frame that reached the server but was not looked at: judge it before giving up
                        nxt = await src.next(0.0)
                        if nxt is not None:
                            frame, frames, held, extra = nxt, frames + 1, True, extra + 1
                            continue
                    break
                wait = deadline - now
                if condition == "stable":
                    wait = min(wait, max(0.001, last_change + stable_ms / 1000.0 - time.monotonic()))
                asked = time.monotonic()
                nxt = await src.next(wait)
                if nxt is not None:
                    frame, frames, held = nxt, frames + 1, nxt.t <= asked
                elif condition != "stable" and time.monotonic() >= deadline:
                    break
            detected_at = time.time()
            waited = round((time.monotonic() - started) * 1000)
            facts = src.facts()
            if facts.get("dropped_frames"):
                notes.append(f"{facts['dropped_frames']} screencast frame(s) of size "
                             f"{', '.join(facts['dropped_frame_sizes'])} were dropped: their pixels do not map to the "
                             f"{round(float(geo['innerW']))}x{round(float(geo['innerH']))} viewport (a resize, a "
                             f"scrollbar or a frame from before an emulation change); the next frame was used")
            if waited > timeout_ms:
                notes.append(f"waited_ms is {waited - timeout_ms} ms over timeout_ms: opening the frame source and "
                             f"reading its first frame took {setup_ms} ms, which counts in timeout_ms")
            pressed = None
            region_pressed: list[dict] = []
            if met is not None and (key_params is not None or then_click):
                target = (met["objects"][0] if met.get("objects") else met)
                pressed = await _press_on_detection(tab_obj, key_params, then_key, then_click,
                                                    (target["x"], target["y"]), frame, detected_at,
                                                    press_after_ms)
            elif met is not None and per_region_action:
                lead = True
                for i, st in enumerate(per):
                    key_name, click = region_actions[i]
                    if st["pixels"] < min_pixels or not (key_name or click):
                        continue
                    tgt = (st["objects"][0] if st.get("objects") else st)
                    one = await _press_on_detection(tab_obj, region_keys[i], key_name, click,
                                                    (tgt["x"], tgt["y"]), frame, detected_at,
                                                    press_after_ms if lead else None)
                    lead = False
                    region_pressed.append({"index": i, **one})
        if met is None:
            what = {"changed": f"the region never differed by more than {threshold} in {min_pixels} pixels "
                               f"(most seen: {best})",
                    "color": f"{color} (tolerance {tolerance}) never covered {min_pixels} pixels (most seen: {best})",
                    "stable": f"the region kept changing (a change of up to {best} pixels was seen; "
                              f"{round((time.monotonic() - last_change) * 1000)} ms since the last one)"}[condition]
            if components and condition != "stable":
                what += f"; objects under {min_area} CSS px squared are ignored"
            per_f = "" if facts["ms_per_frame"] is None else ", %s ms a frame" % facts["ms_per_frame"]
            if facts["source"] == "screencast" and frame.age_ms > 500:
                notes.append(f"frame_age_ms is {round(frame.age_ms)}: a screencast sends a frame only when the screen "
                             f"changes, so a still screen sends none and the newest frame is old but is what the "
                             f"screen shows now")
            if on_timeout == "result":
                out_body: dict = {"met": False, "timed_out": True, "condition": condition, "most_seen": best,
                                  "timeout_ms": timeout_ms, "waited_ms": waited, "frames": frames, **facts,
                                  "frame_age_ms": round(frame.age_ms, 1), "frame_age_from": "reached_the_server",
                                  "reason": what}
                if multi:
                    out_body["regions"] = [{"index": i, "region": {k: round(v, 2) for k, v in rects[i].items()},
                                            "met": st["pixels"] >= min_pixels, **st} for i, st in enumerate(per)]
                    out_body["require"] = require
                if notes:
                    out_body["notes"] = notes
                return ok(json.dumps(out_body))
            if multi:
                where = f" Searched {len(rects)} boxes, not the whole viewport."
            elif region is None:
                where = " The whole viewport was searched."
            else:
                where = (" Only the given region was searched: if the target may have moved out of it, "
                         "leave region out to search the whole viewport.")
            return err(f"wait_for_pixel: condition {condition!r} not met within {timeout_ms} ms: {what}. "
                       f"{frames} frame{'s' if frames != 1 else ''} sampled from the {facts['source']}{per_f}."
                       + where + (" " + " ".join(notes) if notes else ""))
        body: dict = {"met": True, "condition": condition, **met, "waited_ms": waited, "frames": frames, **facts,
                      "frame_age_ms": round(frame.age_ms, 1), "frame_age_from": "reached_the_server",
                      "answered_from": "held_frame" if held else "new_frame"}
        if multi:
            body["regions"] = [{"index": i, "region": {k: round(v, 2) for k, v in rects[i].items()},
                                "met": st["pixels"] >= min_pixels, **st} for i, st in enumerate(per)]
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


async def _press_on_detection(tab_obj: Any, key_params: Optional[dict], key_name: Optional[str],
                              click: bool, point: tuple[int, int], frame: Any, detected_at: float,
                              press_after_ms: Optional[int]) -> dict:
    """The key or the click that wait_for_pixel was asked to send once its condition held, through the
    same input path press_key and mouse_click_xy use. Times are epoch seconds on this machine."""
    made = frame.when
    late = None
    if click:
        outside = await _srv._outside_viewport(tab_obj, *point)
        if outside:
            return {"sent": False, "reason": f"NOT clicked: {outside}"}
        await _srv._dispatch_input(tab_obj, move_pointer(tab_obj, *point))  # hover first, as mouse_click_xy does
    if press_after_ms:
        due = made + press_after_ms / 1000.0
        wait = due - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        else:
            late = round(-wait * 1000, 1)
    sent: dict = {}

    async def key() -> None:
        sent["t"] = time.time()
        await _srv._dispatch_key(tab_obj, key_params)
        sent["done"] = time.time()

    async def press() -> None:
        sent["t"] = time.time()
        from nodriver.cdp.input_ import MouseButton
        await tab_obj.mouse_click(point[0], point[1], button=MouseButton('left'))
        sent["done"] = time.time()

    await _srv._dispatch_input(tab_obj, press() if click else key())
    if "t" not in sent:
        return {"sent": False, "reason": "the input was not delivered (a dialog or a hand-over stopped it)"}
    out = {"sent": True, "action": (f"click at ({point[0]},{point[1]})" if click else f"key {key_name}"),
           "detect_ms_after_frame": round((detected_at - made) * 1000, 1),
           "sent_ms_after_frame": round((sent["t"] - made) * 1000, 1),
           "dispatch_ms": round((sent.get("done", sent["t"]) - sent["t"]) * 1000, 1),
           "effect_checked": False}
    if press_after_ms is not None:
        out["wanted_after_frame_ms"] = press_after_ms
    if late is not None:
        out["late_by_ms"] = late
    note = _srv._dialog_note(tab_obj)
    if note:
        out["dialog"] = note.strip()
    return out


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


@mcp.tool()
async def screenshot_burst(
    region: Optional[dict] = None,
    count: Optional[int] = None,
    interval_ms: int = 50,
    combine: Literal["lighten", "darken", "sheet", "none"] = "lighten",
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
) -> str:
    """Take a burst of frames of a region in one call and combine them on the server.

    region: {x, y, width, height} in viewport CSS pixels (default: the whole viewport).
    count: frames, 1 to 300 (default 10); with points it is len(points).
    interval_ms: gap between frames, 0 to 60000; count x interval is at most 120 s. The result
      says the interval reached (mean, min, max), which is longer when a frame takes longer.
    combine: "lighten" per-pixel maximum, "darken" per-pixel minimum (a flashlight swept over
      hidden text, lighten shows it), "sheet" a contact sheet (up to 100 frames, row by row),
      "none" one PNG per frame (up to 60) in a folder.
    points: [[x, y], ...] viewport CSS pixels; the pointer is moved to each in turn and a frame
      is taken once the screen has redrawn (stale_frames counts those that had not).
    The image is saved in the screenshots folder (filename, default timestamped). output_mode
    "inline_image" also returns it to the client. The image is in device pixels of the region.
    max_dimension: shrink every frame so its longer side is at most this many px (16 to 8192; 0, the
      default, keeps the region's own size). The reply's px_per_css is for the shrunk frames. Tracking
      reads the full frames before they are shrunk.
    track: follow objects of `color` ("#rrggbb", within `tolerance` per channel) from frame to frame and
      return `tracks`: per object an id, the frames it was seen in, positions [ms from the first frame,
      x, y] in viewport CSS px, and a velocity vx, vy in CSS px per second (the slope over its last 6
      samples, from the times the frames reached the server). Objects are the 8-connected pieces of the colour, under
      min_area CSS px squared ignored, matched to the nearest earlier position within max_jump CSS px
      (default a third of the region's longer side). It reads each new frame once, so a still screen
      gives few samples; use interval_ms near the screen's rate. It cannot tell objects apart that cross
      or touch: they swap ids or become one object, and an object hidden for 3 frames comes back with a
      new id. It says where that may have happened: `crossings` lists the frames (and ms) where two tracks
      touched or merged, or a new id began beside a track that had, with ids_may_be_swapped_after. The reply holds at most 400 positions in all (thinned, and it says so); the whole record
      is written to a .json file named in `tracks_file`.
    """
    try:
        if combine not in ("lighten", "darken", "sheet", "none"):
            raise VisualError(f"combine must be lighten, darken, sheet or none, got {combine!r}")
        if source not in ("auto", "screencast", "capture"):
            raise VisualError(f"source must be auto, screencast or capture, got {source!r}")
        if output_mode not in ("artifact", "inline_image", "path"):
            raise VisualError("output_mode must be artifact, inline_image or path")
        _int(interval_ms, "interval_ms", 0, 60_000)
        if not isinstance(max_dimension, int) or isinstance(max_dimension, bool) or not (
                max_dimension == 0 or 16 <= max_dimension <= 8192):
            raise VisualError(f"max_dimension must be 0 (off) or a whole number from 16 to 8192, got {max_dimension!r}")
        trk_rgb = None
        if track:
            if color is None:
                raise VisualError("track needs color, as '#rrggbb': the colour of the objects to follow")
            trk_rgb = visual.parse_color(color)
            _int(tolerance, "tolerance", 0, 255)
            _int(min_area, "min_area", 1, 1_000_000)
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
        _int(count, "count", 1, MAX_BURST)
        if count * interval_ms / 1000.0 > MAX_BURST_SECONDS:
            raise VisualError(f"{count} frames {interval_ms} ms apart take {count * interval_ms / 1000:.0f} s; "
                              f"the limit is {MAX_BURST_SECONDS:.0f} s")
        if combine == "sheet" and count > MAX_SHEET_FRAMES:
            raise VisualError(f"a contact sheet holds at most {MAX_SHEET_FRAMES} frames, got {count}; "
                              f"use lighten or darken, or fewer frames")
        if combine == "none" and count > MAX_LOOSE_FILES:
            raise VisualError(f"combine='none' writes a file a frame, at most {MAX_LOOSE_FILES}, got {count}")
        tab_obj = select_tab(tab)
        for x, y in pts:
            outside = await _srv._outside_viewport(tab_obj, x, y)
            if outside:
                raise VisualError(f"point ({x:g},{y:g}): {outside}; nothing was moved")
        geo = await visual.geometry(tab_obj)
        rect, notes = visual.clip_region(region, geo)
        _srv.ensure_dirs()
        name = filename or ts_filename("burst", "png")
        if not name.lower().endswith(".png"):
            raise VisualError("filename must end in .png")
        path = confined_output_path(SCREENSHOT_DIR, name, make_parents=True)
        import cv2
        import numpy as np
        acc: Any = None
        kept: list = []
        stamps: list[float] = []
        stale = 0
        tracker = None
        last_seq = -1
        t_first: Optional[float] = None
        shrink = 1.0
        if track:
            tracker = visual.Tracker(max_jump if max_jump is not None else max(20.0, max(rect["w"], rect["h"]) / 3.0))
        async with FrameSource(tab_obj, geo, rect, source) as src:
            notes += src.notes
            cell = cols = None
            t0 = time.monotonic()
            for i in range(count):
                due = t0 + i * interval_ms / 1000.0
                if pts:
                    await asyncio.sleep(max(0.0, due - time.monotonic()))
                    await _srv._dispatch_input(tab_obj, move_pointer(tab_obj, *pts[i]))
                    moved = time.time()  # the page has handled the move: a frame made later shows it
                    frame = await src.next(max(0.25, interval_ms / 1000.0), after=moved)
                    if frame is None:
                        stale += 1
                        frame = await src.current()
                else:
                    await asyncio.sleep(max(0.0, due - time.monotonic()))
                    frame = await src.current()
                stamps.append(time.monotonic())
                img = frame.img
                if tracker is not None and frame.seq != last_seq:
                    last_seq = frame.seq
                    if t_first is None:
                        t_first = frame.when
                    _m, objs, _n = visual.split_objects(visual.color_mask(img, trk_rgb, tolerance), src,
                                                        (0, 0), min_area, visual.MAX_OBJECTS)
                    tracker.update(objs, frame.when)
                if max_dimension and max(img.shape[:2]) > max_dimension:
                    shrink = max_dimension / max(img.shape[:2])
                    img = cv2.resize(img, (max(1, round(img.shape[1] * shrink)), max(1, round(img.shape[0] * shrink))),
                                     interpolation=cv2.INTER_AREA)
                if combine in ("lighten", "darken"):
                    if acc is None:
                        acc = img.copy()
                    elif acc.shape != img.shape:
                        raise VisualError("the region changed size during the burst")
                    else:
                        (np.maximum if combine == "lighten" else np.minimum)(acc, img, out=acc)
                elif combine == "sheet":
                    if cell is None:
                        cols = max(1, math.ceil(count ** 0.5))
                        side = MAX_SHEET_SIDE // cols
                        f = min(1.0, side / max(img.shape[:2]))
                        cell = (max(1, round(img.shape[1] * f)), max(1, round(img.shape[0] * f)))
                    kept.append(cv2.resize(img, cell, interpolation=cv2.INTER_AREA)
                                if cell != (img.shape[1], img.shape[0]) else img.copy())
                else:
                    kept.append(img.copy())
            elapsed = time.monotonic() - t0
            facts = src.facts()
            px_per_css = src.px_per_css * shrink
            last_frame, last_kind, last_rect = frame.img.copy(), src.kind, dict(src.rect)
        # The screen as the burst left it is the baseline for screenshot(region="changed"). A screencast
        # frame is a JPEG, so one lossless capture of the region stands in for it (about 50 ms, once).
        try:
            from .. import shot_region
            ctx = await visual.geometry(tab_obj)
            if last_kind == "screencast":
                last_frame = await shot_region._capture(tab_obj, last_rect, ctx, 1.0)
            shot_region.remember(_srv._target_key(tab_obj), rect=last_rect, ctx=ctx,
                                 label="the last frame of screenshot_burst", img=last_frame)
        except Exception:
            pass
        gaps = [(b - a) * 1000 for a, b in zip(stamps, stamps[1:])]
        burst = {"frames": count, "combine": combine, "interval_requested_ms": interval_ms,
                 "interval_mean_ms": round(sum(gaps) / len(gaps), 1) if gaps else None,
                 "interval_min_ms": round(min(gaps), 1) if gaps else None,
                 "interval_max_ms": round(max(gaps), 1) if gaps else None,
                 "total_ms": round(elapsed * 1000), "source": facts["source"],
                 "ms_per_frame": facts["ms_per_frame"], "px_per_css": round(px_per_css, 4)}
        track_info = None
        if tracker is not None:
            reply, full, thinned = tracker.report(t_first or 0.0)
            track_info = {"tracked_frames": tracker.frames, "max_jump": round(tracker.max_jump, 1),
                          "tracks": reply, "positions": "[ms from the first frame, x, y], viewport CSS px"}
            crossings = tracker.crossings(t_first or 0.0)
            if crossings:
                track_info["crossings"] = crossings
                notes.append(f"{len(crossings)} crossing event(s) in `crossings`: tracks touched, merged into one object or "
                             f"began next to one that had; after such a frame the ids may be swapped, so do not read "
                             f"one id as one object across it")
            if tracker.frames < 2:
                notes.append(f"only {tracker.frames} distinct frame{'s' if tracker.frames != 1 else ''} arrived, "
                             f"so there is no velocity: the screen did not change between looks")
            if not reply:
                notes.append(f"no object of {color} (tolerance {tolerance}, at least {min_area} CSS px squared) "
                             f"was seen in the region")
            if thinned:
                notes.append("the reply holds a thinned copy of the positions; tracks_file has every sample")
            track_info["_full"] = full
            if shrink != 1.0:
                notes.append(f"frames were shrunk to {shrink:.3g} of their size for the image; "
                             f"positions come from the full frames")
        if pts:
            burst["points"] = len(pts)
            burst["stale_frames"] = stale
            if stale:
                notes.append(f"{stale} of {count} frames were taken before the screen redrew after the "
                             f"pointer moved (nothing new arrived within the wait), so they show the previous state")
        if gaps and (sum(gaps) / len(gaps)) > interval_ms * 1.25 + 5:
            notes.append(f"the interval reached ({burst['interval_mean_ms']} ms) is longer than the {interval_ms} ms "
                         f"asked: a frame from the {facts['source']} takes about that long")
        if track_info is not None:
            full = track_info.pop("_full")
            tpath = confined_output_path(SCREENSHOT_DIR, path.stem + "-tracks.json")
            write_private(tpath, json.dumps({"color": color, "tolerance": tolerance, "tracks": full,
                                             "positions": track_info["positions"]}).encode())
            track_info["tracks_file"] = str(tpath)
        if combine == "none":
            folder = confined_output_path(SCREENSHOT_DIR, path.stem)
            folder.mkdir(parents=True, exist_ok=True)
            files = []
            for i, img in enumerate(kept):
                okay, buf = cv2.imencode(".png", img)
                if not okay:
                    raise VisualError("a frame could not be encoded")
                target = folder / f"frame-{i:03d}.png"
                write_private(target, buf.tobytes())
                files.append(str(target))
            return ok(json.dumps({**burst, "folder": str(folder), "files": files,
                                  **({"track": track_info} if track_info else {}),
                                  **({"notes": notes} if notes else {})}, indent=2))
        out = acc if combine in ("lighten", "darken") else _sheet(kept, cols, cell)
        okay, buf = cv2.imencode(".png", out)
        if not okay:
            raise VisualError("the combined image could not be encoded")
        data = buf.tobytes()
        write_private(path, data)
        shown = " ".join(f"{k}={v}" for k, v in burst.items() if k not in ("combine", "frames"))
        return _image_output.image_response(
            path, data, mode=output_mode, mime="image/png",
            facts={"frames": count, "combine": combine, "burst": shown,
                   "region": f"x={rect['x']:g} y={rect['y']:g} {rect['w']:g}x{rect['h']:g} CSS px "
                             f"(viewport coordinates, origin at the viewport's top left)",
                   "px_per_css": round(px_per_css, 4),
                   **({"track": json.dumps(track_info, separators=(",", ":"))} if track_info else {})},
            notes=notes or None)
    except VisualError as e:
        return err(f"screenshot_burst: {e}")
    except Exception as e:
        return err(f"screenshot_burst: {_srv._exc_text(e)}")
