"""Fixed limits of values are checked before the first step of a workflow runs, and agree with the tools' own."""
import asyncio
import json

import pytest

from mcp_stealth_chrome import server as srv
from mcp_stealth_chrome import value_limits


def fn(tool):
    return srv.mcp._tool_manager.get_tool(tool).fn


NEEDED = {"evaluate": {"expression": "1"}, "wait_for_function": {"expression": "1"}, "press_key": {"key": "a"},
          "wait_and_click": {"selector": "#a"}, "find_by_image": {"template_path": "/nowhere.png"},
          "drag_and_drop": {"start_x": 1, "start_y": 1, "end_x": 2, "end_y": 2},
          "wait_for_pixel": {"region": {"x": 0, "y": 0, "width": 9, "height": 9}, "condition": "stable"}}


@pytest.mark.parametrize("tool,name", value_limits.RANGES)
def test_the_table_says_what_the_tool_says(tool, name):
    """Past the limit the tool itself refuses by the argument's name; at the limit it does not."""
    low, high = value_limits.RANGES[tool, name]
    for value, refused in ((low - 1, True), (high + 1, True), (low, False), (high, False)):
        args = {**NEEDED.get(tool, {}), name: value}
        if name in ("cooldown_ms", "note_dwell_ms"):
            args["duration_ms"] = 1000
            args["then_key"], args["condition"], args["color"] = "a", "color", "#ff0000"
        if (tool, name) == ("wait_for_pixel", "stable_ms"):
            args["condition"] = "changed"        # 0 is refused for 'stable' only
        if name == "press_after_ms":
            args.update(then_key="a", condition="color", color="#ff0000")
        said = value_limits.error(tool, args)
        assert (said is not None) == refused, (value, said)
        out = str(asyncio.run(asyncio.wait_for(fn(tool)(**args), 20)))
        assert out.startswith("Error"), out          # no browser runs here
        if tool == "press_key":      # looks for its browser first
            continue
        assert (f"{name} must be" in out) == refused, (value, out)


def test_the_longest_hold_is_press_keys_own():
    from mcp_stealth_chrome.tools import interaction
    assert value_limits.RANGES["press_key", "hold_ms"] == (0, interaction.MAX_HOLD_MS)


def go(steps):
    return asyncio.run(fn("workflow_run")(steps=steps))


def test_a_limit_in_a_late_step_stops_the_run_before_its_first():
    late = {"tool": "screenshot_burst", "args": {"count": 130, "combine": "sheet"}}
    for steps in ([{"sleep": 0.01}, late], [{"foreach": [1], "as": "i", "steps": [late]}]):
        out = go(steps)
        assert out.startswith("Error") and "at most 100 frames, got 130" in out, out
    out = go([{"tool": "press_key", "args": {"key": "a", "hold_ms": 999999}}])
    assert out.startswith("Error") and "hold_ms must be from 0 to 120000" in out, out


def test_what_is_not_known_yet_is_left_to_the_run():
    assert value_limits.whole_error("screenshot_burst", {"count": "${n}", "combine": "sheet"}, fn("screenshot_burst")) is None
    assert value_limits.whole_error("screenshot_burst", {"count": 130, "combine": "${how}"}, fn("screenshot_burst")) is None
    for args in ({"count": 100, "combine": "sheet"}, {"count": 9}, {"points": [[1, 2]]},
                 {"drag": {"from": [1, 1], "to": [9, 9]}, "count": 5}):
        assert value_limits.whole_error("screenshot_burst", args, fn("screenshot_burst")) is None, args
    assert value_limits.error("press_key", {"key": "a", "hold_ms": "${ms}"}) is None
    assert value_limits.error("get_text", {"timeout_ms": -1}) is None


def test_a_step_that_may_fail_is_not_a_reason_to_refuse_the_run():
    out = json.loads(go([{"tool": "press_key", "args": {"key": "a", "hold_ms": 999999}, "continue_on_error": True}]))
    assert out["counts"]["ignored"] == 1, out


def test_timeout_and_timeout_ms_stand_for_each_other():
    from types import SimpleNamespace
    from mcp_stealth_chrome._app import same_timeout
    in_ms, in_s = (SimpleNamespace(parameters={"properties": {name: {}}}) for name in ("timeout_ms", "timeout"))
    for tool, given, taken in [
            (in_ms, {"timeout": "115000"}, {"timeout_ms": 115000}), (in_ms, {"timeout": 8}, {"timeout_ms": 8000}),
            (in_ms, {"timeout": 1.5}, {"timeout_ms": 1500}), (in_ms, {"timeout": 800}, {"timeout": 800}),
            (in_ms, {"timeout": "${t}"}, {"timeout": "${t}"}), (in_ms, {"timeout": True}, {"timeout": True}),
            (in_ms, {"timeout": 5, "timeout_ms": 9}, {"timeout": 5, "timeout_ms": 9}),
            (in_s, {"timeout_ms": 4000}, {"timeout": 4.0}), (in_s, {"timeout_ms": "15000"}, {"timeout": 15.0}),
            (in_s, {"timeout": 5}, {"timeout": 5}), (in_s, {"timeout_ms": -1}, {"timeout_ms": -1})]:
        same_timeout(tool, given)
        assert given == taken
