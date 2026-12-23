"""Fixed limits of argument values, checked for every step of a workflow before its first step runs.

A schema says `count` is an integer, not that a sheet holds 100 frames, so step 5 was refused after steps 1 to 4 had
clicked and submitted. The tools keep their own checks; tests/test_value_limits.py holds this table to them.
"""
from __future__ import annotations

import inspect
import json
from types import SimpleNamespace
from typing import Any, Callable, Optional

from . import visual

# (tool, argument) -> (lowest, highest). Only limits that no other argument changes.
RANGES: dict[tuple[str, str], tuple[float, float]] = {
    ("evaluate", "timeout_ms"): (1, 600_000),
    ("wait_for_function", "timeout_ms"): (1, 600_000),
    ("wait_for_function", "poll_ms"): (10, 60_000),
    ("wait_for_change", "stable_ms"): (50, 60_000),
    ("wait_and_click", "poll_ms"): (10, 60_000),
    ("press_key", "hold_ms"): (0, 120_000),
    ("drag_and_drop", "steps"): (1, 1000),
    ("find_by_image", "timeout_ms"): (0, 600_000),
    ("find_by_image", "poll_ms"): (0, 60_000),
    **{("wait_for_pixel", name): visual.LIMITS[name] for name in (
        "tolerance", "threshold", "min_pixels", "stable_ms", "timeout_ms", "min_area", "cooldown_ms", "press_after_ms",
        "note_dwell_ms")},
}


def _burst(a: SimpleNamespace) -> None:
    from .tools import visual as tools
    if a.combine is None:
        a.combine = "lighten" if a.drag is None else "sheet"
    tools._check_burst_args(a)


def _wait_for_pixel(a: SimpleNamespace) -> None:
    from .tools import visual as tools
    if a.duration_ms is None:       # stream mode has its own rules, checked by the tool
        tools._check_wait_args(a)


# Tools whose limits depend on several arguments, by the check the tool itself runs. Needs no browser.
WHOLE: dict[str, Callable[[SimpleNamespace], None]] = {"screenshot_burst": _burst, "wait_for_pixel": _wait_for_pixel}


def error(tool: str, args: dict) -> Optional[str]:
    """What the tool refuses about one of these values, or None."""
    for name, value in args.items():
        limits = RANGES.get((tool, name))
        if limits and isinstance(value, (int, float)) and not isinstance(value, bool) and not limits[0] <= value <= limits[1]:
            return f"{tool}: {name} must be from {limits[0]} to {limits[1]}, got {value}"
    return None


def whole_error(tool: str, args: dict, fn: Callable) -> Optional[str]:
    """What the tool refuses about these arguments together, or None. Left to the run while one of them holds ${...}.
    `fn` is the tool's function, for its defaults."""
    check = WHOLE.get(tool)
    if check is None or "${" in json.dumps(args, default=str) or error(tool, args):     # said by the other check
        return None
    known: dict[str, Any] = {name: p.default for name, p in inspect.signature(fn).parameters.items()}
    try:
        check(SimpleNamespace(**{**known, **args}))
    except visual.VisualError as exc:
        return f"{tool}: {exc}"
    except Exception:       # a wrong type: the schema check names it, or the tool does when the step runs
        return None
    return None
