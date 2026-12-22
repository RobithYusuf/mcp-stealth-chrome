"""A repeat_until says how long its steps took, and a short report keeps what a step had to say."""
import asyncio

from mcp_stealth_chrome import workflow
from mcp_stealth_chrome.loop_timing import LoopTiming


def go(steps, dispatch, **kw):
    return asyncio.run(workflow.run_workflow(steps, dispatch, lambda _tool: True, **kw))


def test_a_loop_that_slows_down_says_so():
    t = LoopTiming()
    for i in range(40):
        t.add("0", "evaluate", 5, None)
        t.add("1", "press_key", 10 if i < 20 else 150, 2)
    out = t.report()
    assert out["slowed"] == ("step 1 (press_key) took 10 ms in the first 10 rounds and 150 ms in the last 10 (medians)")
    assert out["step_ms"][1] == {"step": "1", "tool": "press_key", "median_ms": 80.0, "longest_ms": 150}
    assert out["between_steps_ms"] == {"median": 2, "longest": 2}


def test_a_steady_loop_and_a_short_one_do_not():
    steady, short = LoopTiming(), LoopTiming()
    for i in range(40):
        steady.add("0", "press_key", 10 + i % 3, None)
    for i in range(6):
        short.add("0", "press_key", 10 if i < 3 else 200, None)
    assert "slowed" not in steady.report() and "slowed" not in short.report()
    one = LoopTiming()
    one.add("0", "press_key", 10, None)
    assert one.report() == {}


def test_nested_loops_keep_their_own_steps():
    count = {"get_url": 0, "evaluate": 0}

    async def dispatch(tool, args):
        count[tool] += 1
        return str(count[tool])
    inner = {"repeat_until": {"value": "${u}", "gte": 3}, "steps": [{"tool": "get_url", "save_as": "u"}]}
    outer = {"repeat_until": {"value": "${n}", "gte": 2}, "steps": [inner, {"tool": "evaluate", "save_as": "n"}]}
    report = go([outer, {"tool": "evaluate"}], dispatch)
    first, *_, last = [e for e in report["completed"] if "repeat_until" in e]
    assert [(r["step"], r["tool"]) for r in first["step_ms"]] == [("0", "get_url")]
    assert [(r["step"], r["tool"]) for r in last["step_ms"]] == [("1", "evaluate")]


SCROLLED = "clicked left (5,5); the page SCROLLED since evaluate last measured it: scrollY 1000 then, 820 now (-180 px)."


def test_a_page_that_scrolled_under_a_click_is_said_in_every_output():
    async def dispatch(tool, args):
        return SCROLLED if args.get("x") == 5 else "clicked"
    steps = [{"tool": "mouse_click_xy", "args": {"x": x, "y": 5}} for x in (1, 5, 2)]
    for output in ("failures", "summary", "full"):
        report = go(steps, dispatch, output=output)
        assert "SCROLLED" in str(report), output
        rows = report.get("shown") or report["completed"]
        assert [r for r in rows if r["index"] == 1 and "SCROLLED" in r["result"]], report
        assert sum("SCROLLED" in r["result"] for r in rows) == 1


def test_many_of_them_are_counted_not_listed():
    async def dispatch(tool, args):
        return SCROLLED
    report = go([{"tool": "mouse_click_xy", "args": {}}] * 30, dispatch, output="failures")
    assert len(report["shown"]) == workflow.MAX_CAUTIONS and report["cautions_not_shown"] == 20
