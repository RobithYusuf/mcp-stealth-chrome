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


SCROLLED = "clicked left (5,5); the page SCROLLED since evaluate measured it: scrollY 1000 then, 820 now (-180 px)."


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
    count = iter(range(100))

    async def dispatch(tool, args):
        return SCROLLED.replace("820", str(800 + next(count)))
    report = go([{"tool": "mouse_click_xy", "args": {}}] * 30, dispatch, output="failures")
    assert len(report["shown"]) == workflow.MAX_CAUTIONS and report["cautions_not_shown"] == 20


SHOOK = ("clicked (5,5) after hover, on button#go (read before the press); an animation started on <button#go> "
         "('shake', 250 ms), which got class 'wrong', as it was clicked")


def test_a_refused_buttons_shake_is_said_in_a_short_report_and_not_two_hundred_times():
    async def dispatch(tool, args):
        return "x" * 600 + SHOOK if args.get("x") == 1 else SHOOK
    report = go([{"tool": "mouse_click_xy", "args": {"x": 0, "y": 5}}], dispatch, output="failures")
    assert "'shake'" in report["shown"][0]["result"], report
    report = go([{"tool": "mouse_click_xy", "args": {"x": 1, "y": 5}}], dispatch, output="failures")
    assert "'shake'" in report["shown"][0]["caution"], report            # past the end of the preview
    report = go([{"tool": "mouse_click_xy", "args": {"x": 0, "y": 5}}] * 200, dispatch, output="failures")
    assert len(report["shown"]) == workflow.MAX_SAME_CAUTION and report["cautions_not_shown"] == 197


def test_a_long_saved_reply_keeps_its_end():
    async def dispatch(tool, args):
        return '{"keys": "' + "k" * 5000 + '", "press_log_file": "/tmp/log.jsonl"}'
    report = go([{"tool": "evaluate", "save_as": "r"}, {"tool": "evaluate"}], dispatch, output="failures")
    saved = report["saved"]["r"]
    assert saved["cut"] and "press_log_file" in saved["tail"] and len(saved["head"]) + len(saved["tail"]) <= 1500


DEAD = {"click": "click '#a': clicked but NO page change detected within 450ms - method=cdp_mouse",
        "drag_and_drop": "dragged (700,400) to (750,450) but NO page change detected within 450ms - 20 moves",
        "press_key": "pressed a but NO meaningful page change detected within 450ms - sent to body"}


def test_actions_the_page_did_not_react_to_are_counted_and_shown_in_short_reports():
    async def dispatch(tool, args):
        return SCROLLED if args.get("x") == 7 else DEAD[tool]
    steps = [{"tool": tool, "args": {}} for tool in DEAD for _ in range(20)]
    for output in ("failures", "summary"):
        report = go(steps + [{"tool": "click", "args": {"x": 7}}], dispatch, output=output)
        assert report["no_page_change"] == {tool: 20 for tool in DEAD}, report
        assert sum("NO page change" in e["result"] for e in report["shown"]) >= 3, report
        assert any("SCROLLED" in e["result"] for e in report["shown"]), report      # never crowded out
        assert len(report["shown"]) <= workflow.MAX_NO_CHANGE + 2 and "cautions_not_shown" not in report


def test_a_page_that_reacted_adds_nothing_to_the_report():
    async def dispatch(tool, args):
        return "clicked (5,5); DOM changed" if tool == "click" else "Our manual: NO page change detected means nothing"
    report = go([{"tool": "click", "args": {}}, {"tool": "get_text", "args": {}}], dispatch, output="failures")
    assert "no_page_change" not in report and report["shown"] == []


def test_the_named_cause_of_a_late_press_is_never_larger_than_the_delay():
    from mcp_stealth_chrome import pixel_press
    entry = {"sent": True}
    pixel_press.finish_timing(entry, {"entered": 9.90, "woke": 9.95, "sent": 10.08}, 9.8, 10.0)
    assert entry["over_plan_ms"] == 80.0 and "80.0 ms of the 80.0 ms" in entry["late_cause"], entry
