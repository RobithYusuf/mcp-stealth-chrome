"""workflow_run: fields= on a step (#71), the report's size bound (#71), literal values checked before a run (#72).
No browser."""
import asyncio
import json

import pytest

from mcp_stealth_chrome import workflow
from mcp_stealth_chrome import server as srv


def run(steps, responses=None, **kw):
    calls = []

    async def dispatch(tool, args):
        calls.append((tool, args))
        answer = (responses or {}).get(tool, "ok")
        return answer(args) if callable(answer) else answer

    kw.setdefault("allowed", lambda n: True)
    return asyncio.run(workflow.run_workflow(steps, dispatch, **kw)), calls


BIG = json.dumps({"met": True, "pressed_regions": "0+3", "frame_age_ms": 12.5,
                  "frame": "x" * 3000, "regions": [{"met": True, "pixels": 9, "blob": "y" * 2000},
                                                    {"met": False, "pixels": 0, "blob": "y" * 2000}]})


def test_fields_keep_only_the_named_paths_in_save_as_and_the_report():
    result, _ = run([{"tool": "w", "save_as": "gs[]",
                      "fields": ["met", "pressed_regions", "regions.met"]}], {"w": BIG}, output="full")
    assert result["vars"]["gs"] == [{"met": True, "pressed_regions": "0+3",
                                     "regions": [{"met": True}, {"met": False}]}]
    entry = result["completed"][0]
    assert "frame" not in entry["result"] and "blob" not in entry["result"]
    assert entry["fields"] == ["met", "pressed_regions", "regions.met"]
    assert entry["result_chars_before_fields"] > 6000
    assert "frame" not in json.dumps(result["vars"]["last"])


def test_fields_name_a_path_the_result_did_not_have_and_a_text_result_is_kept_whole():
    result, _ = run([{"tool": "w", "save_as": "a", "fields": ["met", "nope.deep"]},
                     {"tool": "t", "save_as": "b", "fields": ["met"]}],
                    {"w": BIG, "t": "plain words"}, output="full")
    assert result["completed"][0]["fields_not_found"] == ["nope.deep"]
    assert result["vars"]["b"] == "plain words"
    assert "text, not JSON" in result["completed"][1]["fields_not_applied"]


@pytest.mark.parametrize("bad", ["met", [], [""], ["a..b"], [3], [".a"]])
def test_a_malformed_fields_is_refused_before_anything_runs(bad):
    with pytest.raises(workflow.WorkflowError) as e:
        run([{"tool": "x"}, {"tool": "w", "fields": bad}])
    assert "fields must be a non-empty list of dotted paths" in str(e.value) and "step 1" in str(e.value)


def test_fields_is_a_key_of_a_tool_step_only():
    with pytest.raises(workflow.WorkflowError) as e:
        run([{"foreach": [1], "as": "i", "steps": [], "fields": ["a"]}])
    assert "does not read" in str(e.value)


def test_a_report_past_the_bound_cuts_the_largest_value_and_names_it(monkeypatch):
    monkeypatch.setattr(workflow, "REPORT_MAX_CHARS", 20_000)
    result, _ = run([{"foreach": list(range(40)), "as": "i", "steps": [
        {"tool": "w", "save_as": "gs[]"}]}, {"tool": "s", "save_as": "small"}],
        {"w": BIG, "s": json.dumps({"k": 1})}, output="full")
    assert result["vars"]["gs"]["cut"] is True and result["vars"]["gs"]["variable"] == "gs"
    assert result["vars"]["gs"]["characters"] > 20_000
    assert result["vars"]["small"] == {"k": 1}
    assert result["vars_cut"][0]["name"] == "gs"
    assert "fields=[...]" in result["vars"]["gs"]["note"] and "cut from the report" in result["vars_warning"]
    assert len(json.dumps(result["vars"])) <= 20_000


def test_a_collected_list_goes_to_a_file_before_anything_is_cut(monkeypatch):
    monkeypatch.setattr(workflow, "REPORT_MAX_CHARS", 20_000)
    result, _ = run([{"foreach": list(range(40)), "as": "i", "steps": [{"tool": "w", "save_as": "gs[]"}]}],
                    {"w": BIG}, output="full",
                    export_vars=lambda n, v: {"file": f"/tmp/{n}.json", "items": len(v), "chars": 1})
    assert result["vars"]["gs"]["file"] == "/tmp/gs.json" and "vars_cut" not in result


def test_a_run_that_needs_resume_is_never_cut(monkeypatch):
    monkeypatch.setattr(workflow, "REPORT_MAX_CHARS", 20_000)
    monkeypatch.setattr(workflow, "VAR_INLINE_LIMIT", 10 ** 9)
    result, _ = run([{"foreach": list(range(40)), "as": "i", "steps": [{"tool": "w", "save_as": "gs[]"}]},
                     {"tool": "bad"}], {"w": BIG, "bad": "Error: no"}, output="full")
    assert result["failed_at"] == 1 and len(result["vars"]["gs"]) == 40


# #72 ----------------------------------------------------------------------------------------------

def _check(steps):
    async def dispatch(tool, args):
        return "ok"
    return asyncio.run(workflow.run_workflow(steps, dispatch, lambda n: True,
                                             args_check=srv._inner_arguments_error,
                                             values_check=srv._inner_values_error,
                                             missing_check=srv._inner_missing_error))


def test_a_literal_value_the_schema_refuses_is_named_before_the_run():
    with pytest.raises(workflow.WorkflowError) as e:
        _check([{"tool": "sleep", "args": {"seconds": 0}},
                {"tool": "screenshot_burst", "args": {"combine": "bogus"}},
                {"tool": "scroll", "args": {"direction": "${d}", "humanize": "maybe"}},
                {"tool": "screenshot", "args": {"format": "gif"}}])
    msg = str(e.value)
    assert "3 steps refused" in msg, msg
    assert ("step 1: screenshot_burst combine is 'bogus', which is not one of "
            "'lighten', 'darken', 'sheet', 'none'") in msg
    assert "step 3: screenshot format is 'gif'" in msg
    assert "step 2: scroll humanize is 'maybe'" in msg and "direction" not in msg   # ${d} is left to the run
    assert "nothing ran" in msg


def test_values_the_server_accepts_pass_and_continue_on_error_stays_with_the_run():
    _check([{"tool": "scroll", "args": {"direction": "down", "amount": "300", "humanize": "yes"}},
            {"tool": "screenshot", "args": {"format": "png", "quality": 70, "region": "changed"}},
            {"tool": "type_text", "args": {"selector": "a", "text": 5}},
            {"tool": "screenshot_burst", "args": {"combine": "bogus"}, "continue_on_error": True}])


def test_a_wrong_type_is_named_too():
    with pytest.raises(workflow.WorkflowError) as e:
        _check([{"tool": "scroll", "args": {"amount": "lots"}}])
    assert "scroll amount is 'lots', which is not integer" in str(e.value)


def test_a_required_argument_left_out_is_named_before_the_run():
    with pytest.raises(workflow.WorkflowError) as e:
        _check([{"tool": "get_url"}, {"tool": "mouse_down"},
                {"repeat_until": {"value": "1", "equals": 1}, "steps": [{"tool": "mouse_click_xy", "args": {"x": 5}}]}])
    msg = str(e.value)
    assert "step 1: mouse_down needs 'x', 'y', which the step does not give" in msg and "nothing ran" in msg, msg
    assert "step 2.0: mouse_click_xy needs 'y'" in msg, msg


def test_a_name_filled_in_at_run_time_is_not_called_missing():
    _check([{"tool": "mouse_down", "args": {"${axis}": 1, "y": 2}, "continue_on_error": True},
            {"tool": "mouse_click_xy", "args": {"x": "${p.x}", "y": "${p.y}"}, "continue_on_error": True},
            {"tool": "sleep"}])
