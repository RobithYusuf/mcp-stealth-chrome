"""Sending the key or click a pixel wait asked for: once a box has met, at once or at a planned time.

Used by wait_for_pixel (one detection) and by its stream mode (pixel_stream.py), through the same input
path press_key and mouse_click_xy use. Times are epoch seconds on this machine.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Optional

from . import held_input, visual
from . import server as _srv
from .humanize import move_pointer
from .identity import key_event_params

LATE_BOUND_MS = 25.0        # a press sent more than this after its planned time is marked late
MEASURE_WAIT_S = 0.35       # a first note with no speed yet waits this long for a second frame to measure it


def key_params(key: Optional[str], name: str) -> Optional[dict]:
    """The events of a then_key, or None without one. `name` is the argument a refusal names."""
    if not key:
        return None
    try:
        return key_event_params(key)
    except ValueError as e:
        raise visual.VisualError(f"{name}: {e}; nothing was waited for") from None


async def _wait_until(due: float, tm: dict) -> float:
    """Sleep until `due`. Returns how late it already was, in seconds, or 0."""
    wait = due - time.time()
    if wait > 0:
        await asyncio.sleep(wait)
        tm["woke"] = time.time()
    return max(0.0, -wait)


async def press_on_detection(tab_obj: Any, events: Optional[dict], key_name: Optional[str],
                             click: bool, point: tuple[int, int], frame: Any, detected_at: float,
                             press_after_ms: Optional[int], due: Optional[float] = None,
                             tm: Optional[dict] = None, planned: bool = False) -> dict:
    """The key or the click for a condition that held on `frame`. `due`, when given, replaces press_after_ms
    as the time to send; `tm` receives the times the stream's timing report uses (entered, woke, sent)."""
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
        behind = await _wait_until(due, tm)
        if behind and not planned:
            late = round(behind * 1000, 1)
    sent: dict = {}

    async def send() -> None:
        sent["t"] = time.time()
        if click:
            from nodriver.cdp.input_ import MouseButton
            await tab_obj.mouse_click(point[0], point[1], button=MouseButton('left'))
        else:
            await _srv._dispatch_key(tab_obj, events)
        sent["done"] = time.time()

    await _srv._dispatch_input(tab_obj, send())
    if "t" not in sent:
        return {"sent": False, "reason": "the input was not delivered (a dialog or a hand-over stopped it)"}
    tm["sent"] = sent["t"]
    out = {"sent": True, "action": (f"click at ({point[0]},{point[1]})" if click else f"key {key_name}"),
           "detect_ms_after_frame": round((detected_at - made) * 1000, 1),
           "sent_ms_after_frame": round((sent["t"] - made) * 1000, 1),
           "dispatch_ms": round((sent.get("done", sent["t"]) - sent["t"]) * 1000, 1), "effect_checked": False}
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


async def hold_lane_key(tab_obj: Any, lane: Any, frame: Any, detected_at: float, fall: asyncio.Event,
                        held: list, entry: dict, due: Optional[float], tm: dict) -> None:
    """A lane's key goes down at the edge and up when its condition goes false or after hold_ms.
    `due` is the epoch time the key should go down (None: at once)."""
    params = lane.params
    made = frame.when
    tm["entered"] = tm["woke"] = time.time()
    if due is not None:
        behind = await _wait_until(due, tm)
        if behind and lane.hit_y is None:
            entry["late_by_ms"] = round(behind * 1000, 1)
        entry["wanted_after_frame_ms"] = round((due - made) * 1000, 1)
    result: dict = {}
    sent_t = [0.0]

    async def down() -> None:
        sent_t[0] = time.time()
        result["new"] = await held_input.hold_key(tab_obj, params, repeat=False)
        result["done"] = time.time()

    held.append(params)     # what the stream lets go of at its end: only keys it put down, or may still put down
    await _srv._dispatch_input(tab_obj, down())
    if "new" not in result:
        entry.update(sent=False, reason="the key was not delivered (a dialog or a hand-over stopped it)")
        return
    if result["new"] is False:
        held.remove(params)     # someone else's key_down, or this lane's last note: not ours to lift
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
    except asyncio.CancelledError:
        by = "stream_end"
        raise
    finally:
        rel = await asyncio.shield(held_input.release_key(tab_obj, params))
        held.remove(params)
        entry["held_ms"] = round((time.time() - result["done"]) * 1000)
        entry["released_by"] = by if rel is not None else "released_elsewhere (Take over, close or key_up)"
        if rel is not None and rel.get("error"):
            entry["release_error"] = rel["error"]


async def plan_due(lane: Any, entry: dict, frame: Any, point: Optional[tuple]) -> tuple[Optional[float], bool]:
    """(the epoch time to press, planned): from where the note is when the lane has a hit_y, else from
    press_after_ms, else None (at once). `point` is the track point of the frame that met."""
    made = frame.when
    if lane.hit_y is None:
        return (made + lane.press_after / 1000.0 if lane.press_after else None), False
    top, bottom = lane.rect["y"], lane.rect["y"] + lane.rect["h"]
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
    base = point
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


def finish_timing(entry: dict, tm: dict, detected_at: float, due: Optional[float]) -> None:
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
                     max(0.0, tm["sent"] - max(plan, tm["woke"]))}
        what, ms = max(parts.items(), key=lambda kv: kv[1])
        entry["late"] = True
        entry.setdefault("late_cause", f"{what}: {round(ms * 1000, 1)} ms of the {round(over, 1)} ms")
