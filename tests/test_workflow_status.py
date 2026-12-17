"""workflow_status's record of a run, driven through the engine with fake tools (no browser)."""
import asyncio
import time

import pytest

from mcp_stealth_chrome import workflow, workflow_status


@pytest.fixture(autouse=True)
def clean():
    workflow_status.forget_all()
    yield
    workflow_status.forget_all()


async def _ok(tool, args):
    return f"did {tool} {args.get('n', '')}"


def _run(steps, dispatch=_ok, **kw):
    progress = workflow_status.start(kw.pop("run_id", None), "s", len(steps), 0)
    result = asyncio.run(workflow.run_workflow(steps, dispatch, lambda name: True, output="full",
                                               progress=progress, **kw))
    return progress, result


def test_a_finished_run_counts_its_steps_and_keeps_the_last_line():
    p, _ = _run([{"tool": "a", "args": {"n": 1}}, {"tool": "b", "args": {"n": 2}}])
    d = p.as_dict()
    assert d["state"] == "finished" and d["steps"]["executed"] == 2 and d["steps"]["ok"] == 2
    assert d["last_step"] == {"path": "1", "tool": "b", "ok": True, "ms": d["last_step"]["ms"], "result": "did b 2"}
    assert "running_step" not in d


def test_a_failure_names_the_step_and_a_long_last_line_is_cut():
    async def dispatch(tool, args):
        return "Error: " + "x" * 500 if tool == "bad" else "fine"
    p, _ = _run([{"tool": "good"}, {"tool": "bad"}, {"tool": "never"}], dispatch)
    d = p.as_dict()
    assert d["state"] == "failed" and d["outcome"]["failed_at"] == "1"
    assert d["steps"]["failed"] == 1 and d["steps"]["executed"] == 2
    assert d["last_step"]["result"].endswith("chars]") and len(d["last_step"]["result"]) < 260


def test_continue_on_error_is_ignored_not_failed():
    async def dispatch(tool, args):
        return "Error: nope" if tool == "bad" else "fine"
    p, _ = _run([{"tool": "bad", "continue_on_error": True}, {"tool": "good"}], dispatch)
    d = p.as_dict()
    assert d["state"] == "finished" and d["steps"]["ignored"] == 1 and d["steps"]["failed"] == 0


def test_nested_steps_have_dotted_paths():
    p, _ = _run([{"foreach": [1, 2], "as": "x", "steps": [{"tool": "a"}, {"tool": "b"}]}])
    assert p.as_dict()["last_step"]["path"] == "0.1.1" and p.executed == 4


def test_a_cancelled_run_remembers_the_step_it_was_cut_off_at():
    seen = {}

    async def dispatch(tool, args):
        if tool == "slow":
            seen["running"] = workflow_status._RUNS[next(iter(workflow_status._RUNS))].as_dict()
            await asyncio.sleep(30)
        return "ok"

    async def go():
        progress = workflow_status.start("c1", "s", 3, 0)
        task = asyncio.ensure_future(workflow.run_workflow(
            [{"tool": "a"}, {"tool": "slow", "label": "wait here"}, {"tool": "c"}], dispatch,
            lambda name: True, output="full", progress=progress))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return progress
    p = asyncio.run(go())
    d = p.as_dict()
    assert seen["running"]["running_step"]["tool"] == "slow" and seen["running"]["state"] == "running"
    assert d["state"] == "cancelled" and d["steps"]["executed"] == 1
    assert d["cut_off_step"] == {"path": "1", "tool": "slow", "label": "wait here"}
    assert "running_step" not in d


def test_a_stop_request_ends_the_run_before_the_next_step_and_can_be_resumed():
    calls = []

    async def dispatch(tool, args):
        calls.append(tool)
        if tool == "second":
            progress.stop_requested = "at test"
        return "ok"
    steps = [{"tool": "first"}, {"tool": "second"}, {"tool": "third"}]
    progress = workflow_status.start("s1", "s", 3, 0)
    result = asyncio.run(workflow.run_workflow(steps, dispatch, lambda name: True, output="full", progress=progress))
    assert calls == ["first", "second"]
    assert result["stopped_by"] == "stop_requested" and result["failed_at"] == 2
    assert "start_at=2" in result["resume_with"]
    d = progress.as_dict()
    assert d["state"] == "stopped" and d["outcome"]["stopped_by"] == "stop_requested" and d["outcome"]["resume_at"] == "2"
    assert d["steps"]["executed"] == 2 and d["steps"]["failed"] == 0


def test_a_bad_start_at_is_an_errored_run():
    progress = workflow_status.start(None, "s", 1, 5)
    with pytest.raises(workflow.WorkflowError):
        asyncio.run(workflow.run_workflow([{"tool": "a"}], _ok, lambda name: True, start_at=5, progress=progress))
    assert progress.as_dict()["state"] == "errored"


def test_ids_sessions_and_the_memory_of_old_runs():
    with pytest.raises(ValueError):
        workflow_status.start("has space", "s", 1, 0)
    first = workflow_status.start("same", "s", 1, 0)
    with pytest.raises(ValueError, match="still going"):
        workflow_status.start("same", "s", 1, 0)
    first.finish("finished")
    second = workflow_status.start("same", "s", 1, 0)
    assert second is not first                                         # a finished name may be reused
    assert workflow_status.get("other", "same") is None                # another session cannot see it
    second.finish("finished")
    with pytest.raises(ValueError, match="another session"):
        workflow_status.start("same", "other", 1, 0)
    for i in range(workflow_status.MAX_KEPT + 5):
        workflow_status.start(f"r{i}", "s", 1, 0).finish("finished")
    assert len(workflow_status._RUNS) == workflow_status.MAX_KEPT
    live = workflow_status.start("live", "s", 1, 0)
    for i in range(workflow_status.MAX_KEPT + 5):
        workflow_status.start(f"q{i}", "s", 1, 0).finish("finished")
    assert workflow_status.get("s", "live") is live and live.state == "running"


def test_the_record_costs_next_to_nothing_per_step():
    steps = [{"tool": "get_url"} for _ in range(1500)]

    async def dispatch(tool, args):
        return "ok " + "x" * 300

    def per_step(with_progress):
        best = []
        for _ in range(5):
            p = workflow_status.start(None, "s", len(steps), 0) if with_progress else None
            t = time.perf_counter()
            asyncio.run(workflow.run_workflow(steps, dispatch, lambda n: True, output="full", progress=p))
            best.append((time.perf_counter() - t) / len(steps))
        return min(best)
    extra = per_step(True) - per_step(False)
    print(f"workflow_status adds {extra * 1e6:.1f} us a step")
    assert extra < 100e-6, extra  # a click takes milliseconds
