"""wait_for_pixel and screenshot_burst: a closed loop on what the screen shows, on the server.

The engine is visual.py (the frame source, the searches). Both tools read frames of a region of
the viewport and say which source they used and how many ms a frame took.
"""
from __future__ import annotations

import asyncio
import contextlib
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
from ..state import EXPORT_DIR, SCREENSHOT_DIR
from ..visual import FrameSource, VisualError


def _int(value: Any, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise VisualError(f"{name} must be a whole number from {low} to {high}, got {value!r}")
    return value


# ── wait_for_pixel ────────────────────────────────────────────────────────

MAX_REGIONS = 16
STREAM_MAX_MS = 120_000
STREAM_REGION_KEYS = ("press_after_ms", "hold_ms", "cooldown_ms", "color", "tolerance", "min_pixels", "threshold",
                      "hit_y", "velocity_px_s", "velocity")
STREAM_LOG_LIMIT = 1000     # press rows in a reply with log="inline"; the counts are exact
LATE_BOUND_MS = 25.0        # a press sent more than this after its planned time is marked late
MEASURE_WAIT_S = 0.35       # a first note with no speed yet waits this long for a second frame to measure it
STREAM_SLOWEST = 5          # rows of the press log kept in a summary reply (the slowest), and not-sent rows up to 10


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
        stream_only = [k for k in STREAM_REGION_KEYS if k in r]
        if stream_only:
            raise VisualError(f"regions[{i}] has {stream_only}, which are for stream mode: give duration_ms; "
                              f"nothing was waited for")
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
    duration_ms: Optional[int] = None,
    edge: Literal["rising", "level"] = "rising",
    cooldown_ms: int = 80,
    note_dwell_ms: Optional[int] = None,
    log: Literal["summary", "inline"] = "summary",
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
    duration_ms: STREAM MODE (1 to 120000). Instead of waiting for one detection, run for this long on one
      frame stream and act on every detection: a rhythm game, a lane game. Give regions (or region) with
      condition "changed" (against the first frame) or "color". Each box is a lane and may carry then_key or
      then_click, press_after_ms, hold_ms, cooldown_ms, and its own color, tolerance, min_pixels, threshold.
      The loop, the debounce and the timing run on the server in this one call, with one screencast.
      edge "rising" (default) acts when a lane's condition goes from false to true, so a note in view over
      many frames is one press; "level" acts on every frame where it holds, at most once per cooldown_ms.
      cooldown_ms (default 80, per box too) is the least time between two acts of one lane; an edge inside
      it does nothing and is counted in `suppressed_by_cooldown`. press_after_ms (per box too) delays only
      that lane's press, on the server's clock, counted from the frame that met; other lanes are not
      blocked by it. hold_ms (a key only, per box): the key goes down at the edge and up when the condition
      goes false or after hold_ms from the key down, whichever is first (a long note). The stream ends at
      duration_ms (counted after the frame source opened), on a cancelled call or workflow, and when the
      person presses Take over; each of those lets go of the keys it holds. It does not end on a match.
      Where the note is: a press timed from the frame is late by the distance the note still had to fall.
      A box may carry hit_y (the line to press at, viewport CSS px) with velocity_px_s (the note's speed, signed:
      negative moves up) or velocity "measure" (the stream measures the lane's note speed from the successive
      frames of the same blob, the leading edge, and uses the median of the last notes' speeds; a first note
      with no speed yet waits for a second frame, up to 350 ms). The press is planned at the frame's time plus
      (hit_y - leading edge) / speed, at least 0; a note already past the line is pressed at once and marked
      late (past_line_px). Not with press_after_ms. Each press row then has detected_y, hit_y, speed_px_s,
      speed_source and planned_delay_ms. Without hit_y press_after_ms works as before.
      A press sent more than 25 ms after its planned time has late: true, over_plan_ms and late_cause (what
      took the time: the task start, the timer waking late, or the input path), and the lane and the summary
      count them.
      log "summary" (default): the reply has per-lane counts, suppressed, late, gaps and outliers, a timing
      summary, the slowest and the unsent rows, and the whole press log is written to a private file under the
      exports folder, named in press_log_file. log "inline": the whole log (at most 1000 rows) is in the reply.
      The reply (rows as with log "inline"): {stream, ended, ran_ms, setup_ms, lanes: per box edges, presses, suppressed_by_cooldown,
      frames_met; presses: one row per act with lane, frame time (frame_at_ms from the stream start,
      frame_epoch), frame_age_ms (when it was judged), sent_at (epoch) and sent_ms_after_frame, dispatch_ms,
      gap_before_ms (time since the frame before: a note that came and went in that gap was found up to that late,
      so a press timed from the frame is up to that late), pixels, x, y, and held_ms / released_by for a hold; frames: received, judged, dropped, longest_gap_ms
      (the longest time with no frame judged) and a note when that is over note_dwell_ms (how long a note
      stays in its box: a gap longer than that means a note may have come and gone unseen). A press is
      not checked against what the page did; the page's own score is the check. Not with condition "stable"
      or require "all".
    """
    try:
        if duration_ms is not None:
            return await _stream_wait(
                region=region, regions=regions, condition=condition, color=color, tolerance=tolerance,
                threshold=threshold, min_pixels=min_pixels, source=source, tab=tab, components=components,
                min_area=min_area, max_objects=max_objects, require=require, then_key=then_key,
                then_click=then_click, press_after_ms=press_after_ms, on_timeout=on_timeout,
                duration_ms=duration_ms, edge=edge, cooldown_ms=cooldown_ms, note_dwell_ms=note_dwell_ms,
                log=log)
        if edge != "rising" or cooldown_ms != 80 or note_dwell_ms is not None or log != "summary":
            raise VisualError("edge, cooldown_ms, note_dwell_ms and log are for stream mode: give duration_ms; "
                              "nothing was waited for")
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


# ── wait_for_pixel, stream mode ───────────────────────────────────────────

class _Lane:
    """One box of a stream: what it looks for, what it does on an edge, and its counts."""

    def __init__(self, index: int, cfg: dict, state: "visual.LaneState") -> None:
        self.index = index
        self.state = state
        self.key_name: Optional[str] = cfg["key"]
        self.params: Optional[dict] = cfg["params"]
        self.click: bool = cfg["click"]
        self.press_after: Optional[int] = cfg["press_after"]
        self.hold_ms: Optional[int] = cfg["hold"]
        self.cooldown_ms: int = cfg["cooldown"]
        self.rgb = cfg["rgb"]
        self.tolerance: int = cfg["tolerance"]
        self.threshold: int = cfg["threshold"]
        self.min_pixels: int = cfg["min_pixels"]
        self.fall: Optional[asyncio.Event] = None   # set when the condition goes false after the last edge
        self.sent = 0
        self.failed = 0
        self.hit_y: Optional[float] = cfg["hit_y"]
        self.speed: Optional[float] = cfg["speed"]
        self.measure: bool = cfg["measure"]
        self.track: list[tuple] = []          # (frame epoch, top, bottom, centre y) of the note in view, CSS px
        self.speeds: list[float] = []         # signed speeds measured from earlier notes, newest last
        self.second: Optional[asyncio.Event] = None   # set when the note in view has a second point, or ends
        self.late = 0
        self.past_line = 0

    @property
    def acts(self) -> bool:
        return bool(self.key_name or self.click)


def _stream_lane_configs(regions: Any, region: Any, *, condition: str, color: Any, tolerance: int,
                         threshold: int, min_pixels: int, press_after_ms: Optional[int], cooldown_ms: int,
                         then_key: Optional[str], then_click: bool) -> tuple[list, list[dict]]:
    """(the boxes as {x, y, width, height}, a config per lane). Every refusal names the box and nothing ran."""
    from ..identity import key_event_params
    if regions is not None:
        _check_regions(regions)
        raw = list(regions)
    else:
        raw = [region]
    per_box_action = any(isinstance(r, dict) and (r.get("then_key") or r.get("then_click")) for r in raw)
    if per_box_action and (then_key or then_click):
        raise VisualError("give the top-level then_key / then_click or the ones inside regions, not both")
    boxes, cfgs = [], []
    for i, r in enumerate(raw):
        where = f"regions[{i}]" if regions is not None else "region"
        r = dict(r) if isinstance(r, dict) else r
        if r is None:
            box, own = None, {}
        else:
            box = {k: r[k] for k in ("x", "y", "width", "height") if k in r}
            own = {k: v for k, v in r.items() if k not in box}
        boxes.append(box)
        unknown = sorted(set(own) - set(STREAM_REGION_KEYS) - {"then_key", "then_click"})
        if unknown:
            raise VisualError(f"{where} has unknown keys {unknown}; it takes x, y, width, height, then_key, "
                              f"then_click, press_after_ms, hold_ms, cooldown_ms, color, tolerance, "
                              f"min_pixels, threshold, hit_y, velocity_px_s and velocity")
        key = own.get("then_key", then_key)
        click = own.get("then_click", then_click)
        if key is not None and (not isinstance(key, str) or not key.strip()):
            raise VisualError(f"{where}.then_key must be a key name such as 'ArrowLeft', got {key!r}")
        if not isinstance(click, bool):
            raise VisualError(f"{where}.then_click must be true or false, got {click!r}")
        if key and click:
            raise VisualError(f"{where}: give then_key or then_click, not both")
        params = None
        if key:
            try:
                params = key_event_params(key)
            except ValueError as e:
                raise VisualError(f"{where}.then_key: {e}; nothing was waited for") from None
        cfg = {"key": key or None, "params": params, "click": click}
        cfg["press_after"] = _int(own["press_after_ms"], f"{where}.press_after_ms", 0, 60_000) \
            if own.get("press_after_ms") is not None else press_after_ms
        if cfg["press_after"] is not None and not (key or click):
            raise VisualError(f"{where}: press_after_ms times a press, and this box has no then_key or then_click")
        cfg["hit_y"], cfg["speed"], cfg["measure"] = None, None, False
        if own.get("hit_y") is not None:
            hy = own["hit_y"]
            if isinstance(hy, bool) or not isinstance(hy, (int, float)) or not math.isfinite(hy):
                raise VisualError(f"{where}.hit_y must be a number of viewport CSS px, got {hy!r}")
            if not (key or click):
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
                cfg["speed"] = float(sp)
            elif vel != "measure":
                raise VisualError(f"{where}.velocity must be 'measure', got {vel!r}")
            else:
                cfg["measure"] = True
            cfg["hit_y"] = float(hy)
        elif own.get("velocity_px_s") is not None or own.get("velocity") is not None:
            raise VisualError(f"{where}: velocity_px_s and velocity are for hit_y; give hit_y, the line to press at")
        cfg["hold"] = None
        if own.get("hold_ms") is not None:
            cfg["hold"] = _int(own["hold_ms"], f"{where}.hold_ms", 1, 60_000)
            if not key:
                raise VisualError(f"{where}: hold_ms holds a key down, so the box needs then_key (not then_click)")
        cfg["cooldown"] = _int(own["cooldown_ms"], f"{where}.cooldown_ms", 0, 60_000) \
            if own.get("cooldown_ms") is not None else cooldown_ms
        cfg["tolerance"] = _int(own["tolerance"], f"{where}.tolerance", 0, 255) if "tolerance" in own else tolerance
        cfg["threshold"] = _int(own["threshold"], f"{where}.threshold", 0, 255) if "threshold" in own else threshold
        cfg["min_pixels"] = _int(own["min_pixels"], f"{where}.min_pixels", 1, 1_000_000) \
            if "min_pixels" in own else min_pixels
        own_color = own.get("color", color)
        if condition == "color":
            if own_color is None:
                raise VisualError(f"{where}: condition 'color' needs color, as '#rrggbb'")
            cfg["rgb"] = visual.parse_color(own_color)
        else:
            if "color" in own:
                raise VisualError(f"{where}: color is only for condition 'color', not {condition!r}")
            cfg["rgb"] = None
        cfgs.append(cfg)
    return boxes, cfgs


async def _hold_lane_key(tab_obj: Any, lane: "_Lane", frame: Any, detected_at: float, fall: asyncio.Event,
                         held: list, entry: dict, due: Optional[float], tm: dict) -> None:
    """A lane's key goes down at the edge and up when its condition goes false or after hold_ms.
    `due` is the epoch time the key should go down (None: at once)."""
    from .. import held_input
    params = lane.params
    made = frame.when
    tm["entered"] = tm["woke"] = time.time()
    if due is not None:
        wait = due - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
            tm["woke"] = time.time()
        elif lane.hit_y is None:
            entry["late_by_ms"] = round(-wait * 1000, 1)
        entry["wanted_after_frame_ms"] = round((due - made) * 1000, 1)
    result: dict = {}
    sent_t = [0.0]

    async def down() -> None:
        sent_t[0] = time.time()
        result["new"] = await held_input.hold_key(tab_obj, params, repeat=False)
        result["done"] = time.time()

    held.append(params)
    await _srv._dispatch_input(tab_obj, down())
    if "new" not in result:
        entry.update(sent=False, reason="the key was not delivered (a dialog or a hand-over stopped it)")
        return
    if result["new"] is False:
        entry.update(sent=False, reason=f"{lane.key_name} was already held down (by key_down or this lane's "
                                        f"last note), so no second key down was sent")
        return
    tm["sent"] = sent_t[0]
    entry.update(sent=True, action=f"key {lane.key_name} held",
                 detect_ms_after_frame=round((detected_at - made) * 1000, 1),
                 sent_ms_after_frame=round((sent_t[0] - made) * 1000, 1),
                 dispatch_ms=round((result["done"] - sent_t[0]) * 1000, 1), effect_checked=False)
    by = "hold_ms"
    try:
        await asyncio.wait_for(fall.wait(), lane.hold_ms / 1000.0)
        by = "condition_false"
    except asyncio.TimeoutError:
        pass
    finally:
        rel = await asyncio.shield(held_input.release_key(tab_obj, params))
        entry["held_ms"] = round((time.time() - result["done"]) * 1000)
        entry["released_by"] = by if rel is not None else "released_elsewhere (Take over, close or key_up)"
        if rel is not None and rel.get("error"):
            entry["release_error"] = rel["error"]


async def _stream_wait(*, region: Any, regions: Any, condition: str, color: Any, tolerance: int, threshold: int,
                       min_pixels: int, source: str, tab: Optional[int], components: bool, min_area: int,
                       max_objects: int, require: str, then_key: Optional[str], then_click: bool,
                       press_after_ms: Optional[int], on_timeout: str, duration_ms: int, edge: str,
                       cooldown_ms: int, note_dwell_ms: Optional[int], log: str = "summary") -> str:
    """wait_for_pixel with duration_ms: one frame stream, every lane judged on every frame, the presses
    scheduled on the server's clock, one row per press. See the tool's docstring."""
    from .. import held_input, presence
    log_mode = log      # `log` becomes the press rows below
    _int(duration_ms, "duration_ms", 1, STREAM_MAX_MS)
    if condition not in ("changed", "color"):
        raise VisualError(f"stream mode (duration_ms) needs condition 'changed' or 'color', got {condition!r}")
    if source not in ("auto", "screencast", "capture"):
        raise VisualError(f"source must be auto, screencast or capture, got {source!r}")
    if edge not in ("rising", "level"):
        raise VisualError(f"edge must be rising or level, got {edge!r}")
    if log not in ("summary", "inline"):
        raise VisualError(f"log must be summary or inline, got {log!r}")
    if condition != "color" and color is not None:
        raise VisualError(f"color is only for condition 'color', not {condition!r}; nothing was waited for")
    if require != "any":
        raise VisualError("require does not apply to stream mode: every lane is judged on its own")
    if regions is not None and region is not None:
        raise VisualError("give region or regions, not both")
    _int(tolerance, "tolerance", 0, 255)
    _int(threshold, "threshold", 0, 255)
    _int(min_pixels, "min_pixels", 1, 1_000_000)
    _int(cooldown_ms, "cooldown_ms", 0, 60_000)
    _int(min_area, "min_area", 1, 1_000_000)
    _int(max_objects, "max_objects", 1, visual.MAX_OBJECTS)
    if press_after_ms is not None:
        _int(press_after_ms, "press_after_ms", 0, 60_000)
    if note_dwell_ms is not None:
        _int(note_dwell_ms, "note_dwell_ms", 1, 60_000)
    if not isinstance(components, bool) or not isinstance(then_click, bool):
        raise VisualError("components and then_click must be true or false")
    if then_key and then_click:
        raise VisualError("give then_key or then_click, not both")
    boxes, cfgs = _stream_lane_configs(
        regions, region, condition=condition, color=color, tolerance=tolerance, threshold=threshold,
        min_pixels=min_pixels, press_after_ms=press_after_ms, cooldown_ms=cooldown_ms, then_key=then_key,
        then_click=then_click)
    tab_obj = select_tab(tab)
    for c in cfgs:
        if c["params"]:
            c["params"] = held_input.with_modifiers(tab_obj, c["params"])
    geo = await visual.geometry(tab_obj)
    rects, notes = [], []
    for i, box in enumerate(boxes):
        try:
            rect, n = visual.clip_region(box, geo)
        except VisualError as e:
            raise VisualError(f"regions[{i}]: {e}" if regions is not None else str(e)) from None
        rects.append(rect)
        notes += [f"regions[{i}]: {m}" for m in n] if regions is not None else n
    lanes = [_Lane(i, c, visual.LaneState(c["cooldown"], edge)) for i, c in enumerate(cfgs)]
    union = _union(rects)

    opened = time.monotonic()
    log: list[dict] = []
    tasks: list[asyncio.Future] = []
    held: list = []
    taken = False
    ended = "duration"
    judged = 0
    max_age = 0.0
    sum_age = 0.0
    gaps: list[tuple[float, float]] = []
    t0 = t0_epoch = 0.0
    async with FrameSource(tab_obj, geo, union, source) as src:
        notes += src.notes
        first = await src.current()
        setup_ms = round((time.monotonic() - opened) * 1000)
        t0, t0_epoch = time.monotonic(), time.time()
        end = t0 + duration_ms / 1000.0
        ref = first.img
        slices = None
        frame, last_judged_t = first, None
        fresh = True
        next_check = 0.0

        def judge(img: Any) -> list[dict]:
            nonlocal slices
            if slices is None:
                slices = visual.region_slices(rects, src, img.shape)
            out = []
            for lane, (rows, cols, off) in zip(lanes, slices):
                if condition == "color":
                    mask = visual.color_mask(img[rows, cols], lane.rgb, lane.tolerance)
                else:
                    mask = visual.diff_mask(ref[rows, cols], img[rows, cols], lane.threshold)
                objs = None
                if components:
                    mask, objs, _n = visual.split_objects(mask, src, off, min_area, max_objects)
                st = visual.mask_stats(mask, src, off)
                if objs is not None:
                    st["objects"] = objs
                out.append(st)
            return out

        async def plan_due(lane: _Lane, entry: dict, fr: Any, pt: Optional[tuple]) -> tuple[Optional[float], bool]:
            """(the epoch time to press, planned): from where the note is when the lane has a hit_y, else from
            press_after_ms, else None (at once)."""
            made = fr.when
            if lane.hit_y is None:
                return (made + lane.press_after / 1000.0 if lane.press_after else None), False
            rect = rects[lane.index]
            top, bottom = rect["y"], rect["y"] + rect["h"]
            entry["hit_y"] = lane.hit_y
            v, source = lane.speed, "given"
            if v is None:
                if lane.speeds:
                    v, source = sorted(lane.speeds)[len(lane.speeds) // 2], "measured_prior_notes"
                else:
                    v, source = visual.note_speed(lane.track, top, bottom), "measured_this_note"
                    if v is None and lane.second is not None and not lane.second.is_set():
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(lane.second.wait(), MEASURE_WAIT_S)
                        v = visual.note_speed(lane.track, top, bottom)
                if v is None:
                    entry.update(speed_source="unmeasured", late=True, late_cause=(
                        "the speed could not be measured (the note was seen on fewer than two usable frames): "
                        "pressed at once, not at hit_y"))
                    return None, True
            base = pt
            if source == "measured_this_note" and lane.track:
                base = lane.track[-1]       # the newest frame: the speed came from the frames up to it
            if base is None:
                return None, True
            lead = base[2] if v > 0 else base[1]
            clipped = lead >= bottom - 1.5 if v > 0 else lead <= top + 1.5
            delay, past = visual.plan_press(lead, lane.hit_y, v)
            entry.update(detected_y=round(lead, 1), detected_edge="bottom" if v > 0 else "top",
                         speed_px_s=round(v, 1), speed_source=source, planned_delay_ms=round(delay * 1000, 1))
            if clipped:
                entry["detected_y_clipped"] = True
            if past:
                lane.past_line += 1
                entry.update(past_line_px=round(past, 1), late=True, late_cause=(
                    f"the note was already {round(past, 1)} px past hit_y when it was seen: pressed at once"))
            return base[0] + delay, True

        def finish_timing(entry: dict, tm: dict, made: float, detected_at: float, due: Optional[float]) -> None:
            """over_plan_ms, and late / late_cause when the press went out more than LATE_BOUND_MS after its plan."""
            if not entry.get("sent") or "sent" not in tm:
                return
            plan = due if due is not None else detected_at
            over = (tm["sent"] - plan) * 1000
            entry["over_plan_ms"] = round(over, 1)
            if over > LATE_BOUND_MS:
                parts = {"the press task started late (the event loop was busy)": max(0.0, tm["entered"] - plan),
                         "the wait woke late (the event loop was busy)": max(0.0, tm["woke"] - max(plan, tm["entered"])),
                         "the input path took long before sending (lock, dialog check, key dispatch queue)":
                             max(0.0, tm["sent"] - tm["woke"])}
                what, ms = max(parts.items(), key=lambda kv: kv[1])
                entry["late"] = True
                entry.setdefault("late_cause", f"{what}: {round(ms * 1000, 1)} ms of the {round(over, 1)} ms")

        async def fire(lane: _Lane, entry: dict, fr: Any, detected_at: float, target: tuple, fall: asyncio.Event,
                       pt: Optional[tuple]) -> None:
            nonlocal taken
            tm: dict = {}
            due = None
            try:
                due, planned = await plan_due(lane, entry, fr, pt)
                if lane.hold_ms:
                    await _hold_lane_key(tab_obj, lane, fr, detected_at, fall, held, entry, due, tm)
                elif lane.hit_y is not None:
                    entry.update(await _press_on_detection(tab_obj, lane.params, lane.key_name, lane.click,
                                                           target, fr, detected_at, None, due, tm, True))
                else:
                    entry.update(await _press_on_detection(tab_obj, lane.params, lane.key_name, lane.click,
                                                           target, fr, detected_at, lane.press_after, None, tm))
                finish_timing(entry, tm, fr.when, detected_at, due)
            except asyncio.CancelledError:
                entry.setdefault("sent", False)
                entry.setdefault("reason", "the stream ended before this press was sent")
                raise
            except Exception as e:
                if isinstance(e, presence.PersonHasBrowser):
                    taken = True
                entry.update(sent=False, reason=_srv._exc_text(e))

        gap_before = None

        def act_lane(lane: _Lane, st: dict, fr: Any, detected_at: float, repeated: bool) -> None:
            tgt = (st["objects"][0] if st.get("objects") else st)
            entry: dict = {"lane": lane.index, "n": lane.state.edges,
                           "frame_at_ms": round((fr.t - t0) * 1000, 1), "frame_epoch": round(fr.when, 3),
                           "frame_age_ms": round((detected_at - fr.when) * 1000, 1),
                           "gap_before_ms": gap_before, "pixels": st["pixels"], "x": tgt.get("x"), "y": tgt.get("y")}
            if repeated:
                entry["again_on_same_frame"] = True    # edge "level", a still screen: no newer frame came
            log.append(entry)
            if lane.acts:
                lane.fall = asyncio.Event()
                lane.second = asyncio.Event()
                if len(lane.track) >= 2:
                    lane.second.set()
                tasks.append(asyncio.ensure_future(
                    fire(lane, entry, fr, detected_at, (tgt.get("x"), tgt.get("y")), lane.fall,
                         lane.track[-1] if lane.track else None)))
            else:
                entry["sent"] = False
                entry["reason"] = "the box has no then_key or then_click: the edge was only counted"

        last_per = None
        try:
            while True:
                now = time.monotonic()
                if taken or (now >= next_check and presence.person_holds(getattr(tab_obj, "browser", None))):
                    taken, ended = True, "take_over"
                    break
                next_check = now + 0.1
                if now >= end:
                    break
                if fresh:
                    fresh = False
                    gap_before = None
                    if last_judged_t is not None:
                        gap_before = round((frame.t - last_judged_t) * 1000, 1)
                        if last_judged_t >= t0:
                            # the gap after the frame held at the start is a still screen sending none, not a stall
                            gaps.append((frame.t - last_judged_t, last_judged_t - t0))
                    last_judged_t = frame.t
                    judged += 1
                    max_age, sum_age = max(max_age, frame.age_ms), sum_age + frame.age_ms
                    detected_at = time.time()
                    per = judge(frame.img) if (condition == "color" or frame is not first) else None
                    last_per = per
                    for lane in lanes:
                        st = per[lane.index] if per is not None else {"pixels": 0}
                        was_met = lane.state.met
                        act, fell = lane.state.update(st["pixels"] >= lane.min_pixels, frame.t)
                        if fell and lane.fall is not None:
                            lane.fall.set()
                        if lane.hit_y is not None:
                            if lane.state.met and "bbox" in st:
                                if not was_met:
                                    lane.track = []
                                bb = st["bbox"]
                                lane.track.append((frame.when, bb["y"], bb["y"] + bb["height"], st["y"]))
                                if len(lane.track) >= 2 and lane.second is not None:
                                    lane.second.set()
                            elif fell:
                                r = rects[lane.index]
                                v = visual.note_speed(lane.track, r["y"], r["y"] + r["h"]) if len(lane.track) >= 3 else None
                                if v is not None:
                                    lane.speeds = (lane.speeds + [v])[-5:]
                                if lane.second is not None:
                                    lane.second.set()
                        if act:
                            act_lane(lane, st, frame, detected_at, False)
                    tasks[:] = [t for t in tasks if not t.done()]
                elif edge == "level" and last_per is not None:
                    # a still screen sends no frame: a lane that still holds acts again once its cooldown is over
                    for lane in lanes:
                        if lane.state.tick(now):
                            act_lane(lane, last_per[lane.index], frame, time.time(), True)
                wake = 0.1
                if edge == "level":
                    left = [lane.state.until_next(time.monotonic()) for lane in lanes if lane.state.met]
                    wake = min([wake] + [x for x in left if x is not None])
                nxt = await src.next(max(0.001, min(end - time.monotonic(), wake)))
                if nxt is not None:
                    frame, fresh = nxt, True
        finally:
            ran_ms = round((time.monotonic() - t0) * 1000)
            pending = [t for t in tasks if not t.done()]
            for t in pending:
                t.cancel()
            try:
                if tasks:
                    await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
                for params in held:
                    await asyncio.shield(held_input.release_key(tab_obj, params))
            except BaseException:
                for params in held:     # cancelled again while letting go: ask once more, without waiting for more
                    with contextlib.suppress(BaseException):
                        await asyncio.shield(held_input.release_key(tab_obj, params))
                raise
        if gaps:
            longest, at = max(gaps)
        else:
            longest, at = 0.0, 0.0
        facts = src.facts()
        if visual.masked_drop_note(facts):
            notes.append(visual.masked_drop_note(facts))
        received = src._arrived if src.kind == "screencast" else judged
        last_age = round((time.monotonic() - last_judged_t) * 1000) if last_judged_t is not None else None

    if facts.get("dropped_frames"):
        notes.append(f"{facts['dropped_frames']} screencast frame(s) of size {', '.join(facts['dropped_frame_sizes'])} "
                     f"were dropped: their pixels do not map to the viewport; the next frame was used")
    over = sum(1 for g, _a in gaps if note_dwell_ms is not None and g * 1000 > note_dwell_ms)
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
    for e in log:
        if "sent" not in e:
            e.update(sent=False, reason="the stream ended before this press was sent")
    for e in log:
        if lanes[e["lane"]].acts:
            if e["sent"]:
                lanes[e["lane"]].sent += 1
            else:
                lanes[e["lane"]].failed += 1
    body: dict = {
        "stream": True, "met": any(l.state.edges for l in lanes), "ended": ended, "condition": condition,
        "edge": edge, "duration_ms": duration_ms, "ran_ms": ran_ms, "setup_ms": setup_ms,
        "lanes": [{"index": l.index, "region": {k: round(v, 2) for k, v in rects[l.index].items()},
                   "key": l.key_name, "click": l.click or None, "hold_ms": l.hold_ms,
                   "press_after_ms": l.press_after, "cooldown_ms": l.cooldown_ms,
                   "edges": l.state.edges, "presses_sent": l.sent, "presses_failed": l.failed,
                   "suppressed_by_cooldown": l.state.suppressed, "frames_met": l.state.frames_met}
                  for l in lanes],
        "presses_total": sum(l.sent for l in lanes), "edges_total": sum(l.state.edges for l in lanes),
        "frames": {"received": received, "judged": judged, "not_judged": max(0, received - judged),
                   "dropped": facts.get("dropped_frames", 0), "longest_gap_ms": longest_ms,
                   "longest_gap_at_ms": round(at * 1000), "gaps_over_note_dwell": over if note_dwell_ms else None,
                   "longest_gaps": [{"ms": round(g * 1000, 1), "from_ms": round(a * 1000),
                                     **({"over_note_dwell": g * 1000 > note_dwell_ms} if note_dwell_ms else {})}
                                    for g, a in sorted(gaps, reverse=True)[:8]],
                   "ms_since_last_frame_at_end": last_age,
                   "max_frame_age_ms_when_judged": round(max_age, 1),
                   "mean_frame_age_ms_when_judged": round(sum_age / judged, 1) if judged else None},
        "gap_note": gap_note, "started_epoch": round(t0_epoch, 3), **facts,
    }
    for l, entry in zip(lanes, body["lanes"]):
        rows = [e for e in log if e["lane"] == l.index]
        entry["late"] = sum(1 for e in rows if e.get("late"))
        entry["past_line"] = sum(1 for e in rows if "past_line_px" in e)
        entry["not_sent"] = sum(1 for e in rows if l.acts and not e.get("sent"))
        entry["gaps_before_over_note_dwell"] = (sum(1 for e in rows if note_dwell_ms is not None
                                                    and (e.get("gap_before_ms") or 0) > note_dwell_ms)
                                                if note_dwell_ms is not None else None)
    body["late_total"] = sum(e["late"] for e in body["lanes"])
    if log_mode == "inline":
        body["presses"] = log[:STREAM_LOG_LIMIT]
        if len(log) > STREAM_LOG_LIMIT:
            body["presses_truncated"] = f"{len(log) - STREAM_LOG_LIMIT} later rows left out; the counts are exact"
    else:
        body.update(_press_summary(log))
        try:
            EXPORT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = confined_output_path(EXPORT_DIR, ts_filename("stream-presses", "json"))
            write_private(path, json.dumps({"stream_started_epoch": round(t0_epoch, 3), "lanes": body["lanes"],
                                            "frames": body["frames"], "presses": log}).encode())
            body["press_log_file"] = str(path)
            body["presses_logged"] = len(log)
        except Exception as e:
            body["presses"] = log[:STREAM_LOG_LIMIT]
            notes.append(f"the press log could not be written to a file ({_srv._exc_text(e)}), so it is in the "
                         f"reply (at most {STREAM_LOG_LIMIT} rows)")
    if ended == "take_over":
        notes.append("the person pressed Take over: the stream stopped there and let go of the keys it held. "
                     "Call wait_for_human to wait for Resume agent.")
    if any(l.hold_ms for l in lanes):
        notes.append("a held key is let go when the lane's condition goes false, after hold_ms, or when the "
                     "stream ends, is cancelled or the person takes over")
    if notes:
        body["notes"] = notes
    return ok(json.dumps(body))


def _pct(values: list, q: float) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(q * len(v)))], 1)


def _press_summary(log: list[dict]) -> dict:
    """What a reply holds instead of the press log: timing of the sent presses, the slowest rows and the ones
    not sent (the whole log is in the file)."""
    sent = [e for e in log if e.get("sent")]
    over = [e["over_plan_ms"] for e in sent if "over_plan_ms" in e]
    out: dict = {"press_summary": {
        "rows": len(log), "sent": len(sent), "not_sent": len(log) - len(sent),
        "late": sum(1 for e in log if e.get("late")), "late_bound_ms": LATE_BOUND_MS,
        "sent_ms_after_frame": {"median": _pct([e["sent_ms_after_frame"] for e in sent], 0.5),
                                "p95": _pct([e["sent_ms_after_frame"] for e in sent], 0.95),
                                "max": _pct([e["sent_ms_after_frame"] for e in sent], 1.0)},
        "over_plan_ms": {"median": _pct(over, 0.5), "p95": _pct(over, 0.95), "max": _pct(over, 1.0)},
        "dispatch_ms_median": _pct([e["dispatch_ms"] for e in sent if "dispatch_ms" in e], 0.5)}}
    slow = sorted((e for e in sent if "over_plan_ms" in e), key=lambda e: -e["over_plan_ms"])[:STREAM_SLOWEST]
    out["slowest_presses"] = [e for e in slow if e["over_plan_ms"] > LATE_BOUND_MS]
    out["not_sent_rows"] = [e for e in log if not e.get("sent")][:10]
    return out


async def _press_on_detection(tab_obj: Any, key_params: Optional[dict], key_name: Optional[str],
                              click: bool, point: tuple[int, int], frame: Any, detected_at: float,
                              press_after_ms: Optional[int], due: Optional[float] = None,
                              tm: Optional[dict] = None, planned: bool = False) -> dict:
    """The key or the click that wait_for_pixel was asked to send once its condition held, through the
    same input path press_key and mouse_click_xy use. Times are epoch seconds on this machine. `due` (epoch
    seconds), when given, replaces press_after_ms as the time to send; `tm` receives the times the stream's
    timing report uses (entered, woke, sent)."""
    made = frame.when
    late = None
    tm = tm if tm is not None else {}
    tm["entered"] = tm["woke"] = time.time()
    if click:
        outside = await _srv._outside_viewport(tab_obj, *point)
        if outside:
            return {"sent": False, "reason": f"NOT clicked: {outside}"}
        await _srv._dispatch_input(tab_obj, move_pointer(tab_obj, *point))  # hover first, as mouse_click_xy does
    if press_after_ms and due is None:
        due = made + press_after_ms / 1000.0
    if due is not None:
        wait = due - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
            tm["woke"] = time.time()
        elif not planned:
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
    tm["sent"] = sent["t"]
    out = {"sent": True, "action": (f"click at ({point[0]},{point[1]})" if click else f"key {key_name}"),
           "detect_ms_after_frame": round((detected_at - made) * 1000, 1),
           "sent_ms_after_frame": round((sent["t"] - made) * 1000, 1),
           "dispatch_ms": round((sent.get("done", sent["t"]) - sent["t"]) * 1000, 1),
           "effect_checked": False}
    if press_after_ms is not None:
        out["wanted_after_frame_ms"] = press_after_ms
    elif due is not None:
        out["wanted_after_frame_ms"] = round((due - made) * 1000, 1)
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
    The reply's burst facts say when it began (started_epoch), first_frame_after_ms (from the call's start to
    the first frame taken), source_open_ms (opening the frame source, part of that) and screencast_was_running
    (a screencast of the tab already had a frame, so the first frame was at hand). The first screencast of a tab
    takes about 90 to 160 ms to send its first frame (later ones 8 to 20 ms), and a note says so when the
    first frame was late for that reason; source="capture" gives a first frame in 30 to 50 ms.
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
    call_t0, call_epoch = time.monotonic(), time.time()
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
            source_open_ms = round((t0 - call_t0) * 1000, 1)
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
            if visual.masked_drop_note(facts):
                notes.append(visual.masked_drop_note(facts))
            src_was_running = src.hub_was_running if facts["source"] == "screencast" else None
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
                 "started_epoch": round(call_epoch, 3),
                 "first_frame_after_ms": round((stamps[0] - call_t0) * 1000, 1),
                 "source_open_ms": source_open_ms,
                 "screencast_was_running": src_was_running,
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
        first_ms = burst["first_frame_after_ms"]
        if first_ms > 60 and facts["source"] == "screencast" and src_was_running is False:
            notes.append(f"the first frame came {first_ms} ms after the call began ({source_open_ms} ms of it opening the "
                         f"frame source): no screencast of this tab was running, and Chrome sends the first frame of "
                         f"a tab's first screencast late (measured 94 to 160 ms headless; 8 to 20 ms for later ones). "
                         f"A look that must have its first frame early can use source='capture' (30 to 48 ms), or "
                         f"start from a tab where wait_for_pixel or another look already runs. started_epoch is "
                         f"the call's start, so a previous step's end can be compared with it")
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
