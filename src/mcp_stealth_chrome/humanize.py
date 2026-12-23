"""Human-like behavior simulation — Bezier curves, parabolic speed, wheel events.

Layered on top of nodriver to add realistic timing/trajectory patterns that
fool behavioral ML (DataDome, PerimeterX). Key techniques (evidence-based):

1. Bezier curve paths — real cursors move in curves, not straight lines
2. Parabolic speed — slow start, fast middle, slow end (human acceleration)
3. Real wheel events via CDP — NOT window.scrollBy (detected)
4. Variable scroll chunks — uniform distance = bot signature
5. Occasional reading pauses — 20% probability 0.5-2s gaps
"""
from __future__ import annotations

import asyncio
import contextlib
import math
import random
import time
from contextvars import ContextVar
from typing import Any, Optional, Tuple

from nodriver import Tab, cdp

from .helpers import parse_json, target_key


class Gesture:
    """One piece of input run by server._dispatch_input, which may stop waiting for it."""
    __slots__ = ("stopped",)

    def __init__(self) -> None:
        self.stopped = False


class GestureStopped(Exception):
    """The caller gave up waiting for this gesture, so it must send no more input."""


# _dispatch_input stops waiting once a native dialog blocks a gesture, and returns while the
# gesture's task still runs: the step that opened the dialog only finishes once it is answered.
# Every later step then went out into whatever page was open by then. A humanized click whose
# path opened an alert sent the rest of its path and its click after dialog_handle, into the
# next page, and opened that page's alert while another tool was running. Bound in the task
# _dispatch_input starts, so it reaches that gesture and no other.
CURRENT_GESTURE: ContextVar[Optional[Gesture]] = ContextVar("current_gesture", default=None)


def check_gesture() -> None:
    """Raise GestureStopped when the gesture running this code was given up on."""
    gesture = CURRENT_GESTURE.get()
    if gesture is not None and gesture.stopped:
        raise GestureStopped("a dialog stopped this gesture; no more input is sent")


_BUTTON_MASKS = {"left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}


def button_mask(button: str) -> int:
    """The `buttons` bitmask of a held mouse button: left 1, right 2, middle 4, back 8, forward 16.

    A press sends this value and a release sends 0, as Chrome does for a person. nodriver's
    Tab.mouse_click sent buttons=1 for every button and on the release too: a right press then
    claimed the left button was held, and Chrome sent mousedown and mouseup but no pointerdown,
    pointerup or contextmenu for it. Accepts a MouseButton too. "none" and unknown names give 0.
    """
    name = str(getattr(button, "value", button) or "").lower()
    return _BUTTON_MASKS.get(name, 0)


def _bezier_point(t: float, p0: Tuple[float, float], p1: Tuple[float, float],
                  p2: Tuple[float, float], p3: Tuple[float, float]) -> Tuple[float, float]:
    """Cubic Bezier interpolation."""
    u = 1 - t
    x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
    y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
    return (x, y)


def human_delays(n: int, base_delay: Optional[float] = None, spread: float = 0.0) -> list:
    """n pauses (seconds) for n moves in a row: slower at both ends, quicker in the middle, with jitter.

    The same parabolic speed shape and micro-jitter humanized_move has always used, so a stroke of
    moves one after another is not evenly spaced. `spread` (0 to 0.7) multiplies each pause by a random
    factor from 1 - spread to 1 + 1.4 * spread: Chrome takes about 16 ms a move whatever the pause, so a
    stroke of many moves needs it for its timing to read as uneven.
    """
    if base_delay is None:
        base_delay = random.uniform(0.008, 0.015)
    out = []
    for i in range(1, n + 1):
        t = i / n
        speed_factor = 1 - 4 * (t - 0.5) ** 2  # 0 -> 1 -> 0
        delay = base_delay * (1.8 - speed_factor)  # inverse of speed: slower at the edges
        delay += random.uniform(-0.002, 0.003)
        if spread:
            delay *= random.uniform(1 - spread, 1 + 1.4 * spread)
        out.append(max(0.003, delay))
    return out


def bezier_plan(
    start_x: float, start_y: float, end_x: float, end_y: float,
    steps: Optional[int] = None, curve: Optional[float] = None, jitter_px: float = 0.0,
    spread: float = 0.0,
) -> list:
    """[(x, y, pause_after)] along a randomized Bezier path with ease in and out.

    The last point is exactly (end_x, end_y). `curve` is how far the control points may sit off the
    straight line (default 30% of the distance, at least 20 px: a sweep to a target). A drag passes a
    small one: a slight bow, always to one side by at least 40% of it, so the path is measurably
    curved. `jitter_px` moves every point but the last by up to that many pixels, as a hand shakes.
    """
    dx, dy = end_x - start_x, end_y - start_y
    dist = math.hypot(dx, dy)
    if steps is None:
        steps = max(15, min(50, int(dist / 20)))
    angle = math.atan2(dy, dx) + math.pi / 2
    if curve is None:
        curve = max(20, dist * 0.3)
        o1, o2 = random.uniform(-curve, curve), random.uniform(-curve, curve)
    else:
        side = random.choice((-1, 1))
        o1 = side * curve * random.uniform(0.4, 1.0)
        o2 = side * curve * random.uniform(0.4, 1.0)
    c1 = (start_x + dx * 0.3 + math.cos(angle) * o1, start_y + dy * 0.3 + math.sin(angle) * o1)
    c2 = (start_x + dx * 0.7 + math.cos(angle) * o2, start_y + dy * 0.7 + math.sin(angle) * o2)
    p0, p3 = (start_x, start_y), (end_x, end_y)
    delays = human_delays(steps, spread=spread)
    plan = []
    for i in range(1, steps + 1):
        t = i / steps
        t_smooth = t * t * (3 - 2 * t)  # smoothstep: ease in and out
        x, y = _bezier_point(t_smooth, p0, c1, c2, p3)
        if i < steps and jitter_px:
            x += random.uniform(-jitter_px, jitter_px)
            y += random.uniform(-jitter_px, jitter_px)
        if i == steps:
            x, y = end_x, end_y
        plan.append((x, y, delays[i - 1]))
    return plan


async def humanized_move(
    tab: Tab, start_x: float, start_y: float,
    end_x: float, end_y: float,
    steps: Optional[int] = None,
    last_pos_ref: Optional[dict] = None,
) -> Tuple[int, int]:
    """Move cursor along randomized Bezier path with PARABOLIC speed curve.

    Parabolic speed = slower at start/end, faster in middle (human physics).
    Auto-calculates steps based on distance (min 15, max 50).

    last_pos_ref: if passed dict, updates ["x"], ["y"] after move (for tracking).
    Returns final (x, y).
    """
    for x, y, delay in bezier_plan(start_x, start_y, end_x, end_y, steps):
        await move_pointer(tab, int(x), int(y))
        await asyncio.sleep(delay)

    if last_pos_ref is not None:
        last_pos_ref["x"] = int(end_x)
        last_pos_ref["y"] = int(end_y)
    return int(end_x), int(end_y)


_REST: dict[str, Any] = {}     # the tab the last move went to, and where


def resting_at(tab: Any) -> Optional[Tuple[float, float]]:
    """Where the pointer rests in this tab, or None when the last move went to another one."""
    return _REST["at"] if _REST.get("tab") == target_key(tab) else None


async def move_pointer(tab: Tab, x: float, y: float) -> None:
    """One mouseMoved to (x, y).

    Tab.mouse_move interpolates from (0,0) rather than the cursor, sweeping a diagonal
    across the page and firing hover handlers along it, and then sends a mouseReleased
    the page sees as a stray mouseup.

    Nothing is sent once the gesture this move belongs to was given up on (check_gesture).
    """
    check_gesture()
    from . import held_input, presence
    await presence.before_input(tab)
    # A button or modifier held with mouse_down or key_down belongs on every move: without the
    # buttons mask the page sees a hover, not a drag.
    await tab.send(cdp.input_.dispatch_mouse_event("mouseMoved", x=x, y=y, **held_input.move_fields(tab)))
    held_input.note_position(tab, x, y)
    presence.note_pointer(tab, x, y)
    _REST.update(tab=target_key(tab), at=(x, y))
    with contextlib.suppress(Exception):
        from .state import BrowserState
        BrowserState.last_mouse_xy.update(x=int(round(x)), y=int(round(y)))


# The longest jump one move of a drag may make by default. Measured on a local board with detectors
# a page or a library may use: a stroke of 2 moves 25 px apart (what mouse_drag_path sent for three
# points) was ignored by every one of them: "at least 5 pointermoves", "3 moves each within 10 px of the
# one before", "a move within 6 px of the press before the pointer is far away", and "4 positions seen by
# requestAnimationFrame". 8 moves of 6.4 px passed all four, 6 moves of 8.5 px failed the 6 px dead
# zone. 5 px stays under it; drag_and_drop's default of 20 steps over a 51 px drag moves 2.5 px.
MAX_STEP_PX = 5.0


def fill_stroke(points: list, max_step: Optional[float], given: Optional[list] = None) -> tuple[list, int]:
    """The caller's points with moves between them, so no move jumps more than max_step pixels.

    Every given point stays, in order, at its exact coordinates; the points added lie on the straight
    line to the next one (rounded to 0.01 px). A step of None or 0 adds nothing. Returns the list and
    how many points were added. `given`, an empty list passed in, is filled with one flag per returned
    point: True for a point the caller gave, False for one added here.
    """
    if not max_step or max_step <= 0 or len(points) < 2:
        if given is not None:
            given[:] = [True] * len(points)
        return list(points), 0
    out = [points[0]]
    flags = [True]
    added = 0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        n = math.ceil(math.hypot(x1 - x0, y1 - y0) / max_step)
        for k in range(1, n):
            out.append((round(x0 + (x1 - x0) * k / n, 2), round(y0 + (y1 - y0) * k / n, 2)))
            flags.append(False)
            added += 1
        out.append((x1, y1))
        flags.append(True)
    if given is not None:
        given[:] = flags
    return out, added


def humanize_stroke(points: list, given: list, max_step: Optional[float]) -> tuple[list, list]:
    """(points with the added ones nudged sideways, a pause in seconds after each move).

    A point the caller gave is never moved: a circle drawn for a game stays a circle. A point added
    by fill_stroke moves at most 12% of max_step (0.6 px at the default 5) at right angles to its
    segment, so no step grows past max_step by more than that and a page counting drag moves still
    counts them. The pauses have the parabolic shape and jitter of human_delays over the whole stroke.
    """
    nudge = 0.12 * (max_step if max_step else 0)
    out = list(points)
    if nudge > 0:
        for i in range(1, len(out) - 1):
            if given[i]:
                continue
            (x0, y0), (x1, y1) = out[i - 1], out[i + 1]
            length = math.hypot(x1 - x0, y1 - y0) or 1.0
            off = random.uniform(-nudge, nudge)
            out[i] = (round(out[i][0] - (y1 - y0) / length * off, 2),
                      round(out[i][1] + (x1 - x0) / length * off, 2))
    return out, human_delays(max(1, len(points) - 1), spread=0.5)


# ── Time a hand takes: moving to a target and holding a button ─────────────────────────────────
#
# Fitts' law, Shannon form (MacKenzie 1992): MT = a + b * log2(D / W + 1), D the distance to the
# target and W its width along the line of travel. The constants are the ones usually quoted for a
# mouse in ISO 9241-9 style pointing studies: a = 230 ms, b = 166 ms per bit. Measured against
# humanized_move's own pace: 500 px to a 40 px target gives 0.85 s here, about what 25 moves of
# 8 to 15 ms (x 0.8 to 1.8) pauses plus Chrome's 16 ms a move take.
FITTS_A_S = 0.230
FITTS_B_S = 0.166
FITTS_MIN_S = 0.12
FITTS_MAX_S = 1.8
DEFAULT_TARGET_PX = 24.0


def fitts_seconds(distance: float, width: Optional[float] = None) -> float:
    """Seconds a hand takes to move `distance` px onto a target `width` px wide (Fitts' law).

    A random factor of 0.85 to 1.15 is applied, so two moves of one distance are not the same
    length of time. Held to 0.12 to 1.8 s. A distance under 2 px takes no time.
    """
    if distance < 2:
        return 0.0
    w = max(4.0, float(width)) if width else DEFAULT_TARGET_PX
    mt = FITTS_A_S + FITTS_B_S * math.log2(distance / w + 1)
    return min(FITTS_MAX_S, max(FITTS_MIN_S, mt * random.uniform(0.85, 1.15)))


def hold_seconds() -> float:
    """How long a person holds a mouse button down for a click: log-normal, median 95 ms, almost
    always 55 to 190 ms (hard limits 45 ms and 260 ms, which a draw rarely reaches)."""
    return min(0.26, max(0.045, random.lognormvariate(math.log(0.095), 0.28)))


def last_pointer() -> Optional[Tuple[int, int]]:
    """Where the pointer was last put by this server, or None before any move."""
    try:
        from .state import BrowserState
        x, y = BrowserState.last_mouse_xy.get("x"), BrowserState.last_mouse_xy.get("y")
        return (int(x), int(y)) if x is not None and y is not None else None
    except Exception:
        return None


async def humanized_travel(
    tab: Tab, end_x: float, end_y: float, *,
    start: Optional[Tuple[float, float]] = None, width: Optional[float] = None,
    duration: Optional[float] = None,
) -> dict:
    """Move the pointer from where it was to (end_x, end_y) along the curved path click(humanize)
    uses (bezier_plan), taking the time Fitts' law gives for the distance and the target's width.

    The pointer starts at `start`, else where this server last put it, else a point 120 to 240 px
    away (a hand arriving from somewhere). Moves are paced against the clock, so the whole travel
    takes `duration` seconds whatever each move costs; the pauses keep human_delays' shape (slow at
    both ends). Returns {"seconds", "moves", "distance", "width"}; the last move lands exactly on
    the end point.
    """
    if start is None:
        start = last_pointer()
    if start is None:
        start = (end_x + random.choice((-1, 1)) * random.uniform(120, 240),
                 end_y + random.choice((-1, 1)) * random.uniform(60, 140))
    sx, sy = start
    dist = math.hypot(end_x - sx, end_y - sy)
    if dist < 2:
        await move_pointer(tab, int(round(end_x)), int(round(end_y)))
        return {"seconds": 0.0, "moves": 1, "distance": round(dist, 1), "width": width}
    secs = duration if duration is not None else fitts_seconds(dist, width)
    steps = max(8, min(70, int(secs / 0.028)))
    plan = bezier_plan(sx, sy, end_x, end_y, steps)
    weights = [d for _, _, d in plan]
    total_w = sum(weights) or 1.0
    began = time.monotonic()
    due = 0.0
    for (x, y, _), w in zip(plan, weights):
        await move_pointer(tab, int(round(x)), int(round(y)))
        due += secs * w / total_w
        await asyncio.sleep(max(0.0, began + due - time.monotonic()))
    return {"seconds": round(time.monotonic() - began, 3), "moves": len(plan),
            "distance": round(dist, 1), "width": width}


async def humanized_approach(
    tab: Tab, target_x: float, target_y: float,
    last_pos_ref: Optional[dict] = None,
) -> None:
    """A Bezier path to (target_x, target_y) from the last known cursor position, no press.

    The press is a separate piece of input: a path that opens a dialog must not be followed
    by one, and the caller has to be able to say which of the two the dialog came from.
    """
    # Start from last-known cursor position if available, else random nearby
    if last_pos_ref and last_pos_ref.get("x") is not None:
        start_x = last_pos_ref["x"]
        start_y = last_pos_ref["y"]
    else:
        start_x = target_x + random.uniform(-200, 200)
        start_y = target_y + random.uniform(-150, 150)

    await humanized_move(tab, start_x, start_y, target_x, target_y,
                          last_pos_ref=last_pos_ref)


async def humanized_mouse_press(
    tab: Tab, x: int, y: int,
    *, settle_moves: int = 3,
) -> None:
    """Press and release at (x, y) with human timing and an in-area settle.

    nodriver's Tab.mouse_click dispatches mousePressed and mouseReleased back to
    back with NO gap. An interactive Cloudflare Turnstile scores the
    press->release hold and the motion that precedes it: a 0 ms hold arriving
    after a teleport reads as synthetic, so its token comes back low-scored and
    the server re-issues the challenge (cf_chl_rc_ni). This nudges a few
    sub-pixel moves onto the point so the widget's own (cross-origin, closed
    shadow) iframe sees the cursor arrive and rest, dwells, holds the button for
    a human 60-150 ms, then releases.
    """
    for _ in range(max(0, settle_moves)):
        await move_pointer(tab, x + random.randint(-2, 2), y + random.randint(-2, 2))
        await asyncio.sleep(random.uniform(0.02, 0.06))
    await move_pointer(tab, x, y)
    await asyncio.sleep(random.uniform(0.04, 0.12))  # dwell before pressing
    from . import held_input, presence
    presence.note_pointer(tab, x, y, pressed=True)
    with contextlib.suppress(Exception):
        from . import recording
        recording.note_click(tab, x, y)
    await tab.send(cdp.input_.dispatch_mouse_event(
        "mousePressed", x=x, y=y,
        button=cdp.input_.MouseButton.LEFT, buttons=button_mask("left"), click_count=1,
        modifiers=held_input.modifiers(tab),
    ))
    await asyncio.sleep(hold_seconds())  # human hold duration
    await tab.send(cdp.input_.dispatch_mouse_event(
        "mouseReleased", x=x, y=y,
        button=cdp.input_.MouseButton.LEFT, buttons=0, click_count=1,
        modifiers=held_input.modifiers(tab),
    ))


async def humanized_scroll(
    tab: Tab, delta_y: int,
    position: Optional[Tuple[int, int]] = None,
    should_stop=None,
) -> int:
    """Scroll via REAL mouseWheel CDP events (not JS scrollBy).

    Breaks total delta into random 50-150px chunks with micro-pauses, plus
    occasional reading pauses (20% chance 0.5-2s) — mimics human scroll pattern
    that DataDome/PerimeterX behavioral ML expects.

    Args:
        delta_y: total pixels to scroll (positive=down, negative=up)
        position: (x, y) where wheel event originates (default = viewport center)

    should_stop: optional async callable, asked after each chunk's micro-pause; True ends the
    loop early (the caller saw nothing move or grow for a while); None means nothing has moved
    yet, which skips the reading pause.

    Returns the pixels of wheel sent (not what moved).
    """
    from nodriver.cdp import input_ as cdp_input

    # Default wheel origin to viewport center
    if position is None:
        position = (500, 400)
        try:
            vp = await tab.evaluate(
                "JSON.stringify([innerWidth/2, innerHeight/2])",
                return_by_value=True,
            )
            vp = vp.value if hasattr(vp, "value") else vp
            coords = parse_json(str(vp), None)
            if isinstance(coords, list) and len(coords) == 2:
                position = (int(coords[0]), int(coords[1]))
        except Exception:
            pass

    target = abs(delta_y)
    direction = 1 if delta_y > 0 else -1
    scrolled = 0

    while scrolled < target:
        remaining = target - scrolled
        # Variable chunk — DataDome detects uniform distances
        chunk = min(random.randint(50, 150), remaining)
        from . import presence
        await presence.before_input(tab)  # Take over stops the rest; outside the retry below
        try:
            await tab.send(cdp_input.dispatch_mouse_event(
                type_="mouseWheel",
                x=position[0], y=position[1],
                delta_x=0,
                delta_y=chunk * direction,
            ))
        except Exception:
            # Retry the real wheel event once — CDP wheel is the stealth path
            # (window.scrollBy is the detected pattern this module avoids, see
            # module docstring #3). Only fall back to scrollBy if CDP input is
            # persistently unavailable.
            try:
                await asyncio.sleep(0.05)
                await presence.before_input(tab)  # the person may have taken over meanwhile
                await tab.send(cdp_input.dispatch_mouse_event(
                    type_="mouseWheel",
                    x=position[0], y=position[1],
                    delta_x=0, delta_y=chunk * direction,
                ))
            except presence.PersonHasBrowser:
                raise
            except Exception:
                # LAST-RESORT, INTENTIONALLY NON-STEALTH fallback.
                await presence.before_input(tab)
                await tab.evaluate(
                    f"window.scrollBy(0, {chunk * direction})",
                    return_by_value=True,
                )
        scrolled += chunk
        # Micro-pause between chunks (scroll bursts, not continuous)
        await asyncio.sleep(random.uniform(0.05, 0.15))
        verdict = await should_stop() if should_stop is not None else False
        if verdict:
            break
        # 20% chance of longer reading pause (not while the caller sees nothing move: that wait
        # only delays the answer)
        if verdict is not None and random.random() < 0.2:
            await asyncio.sleep(random.uniform(0.5, 2.0))

    return scrolled
