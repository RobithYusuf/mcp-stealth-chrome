"""The workflow_run engine: references, branching, loops and resume, without a browser."""
import asyncio
import json
import time

import pytest

from mcp_stealth_chrome.workflow import (
    WorkflowError,
    condition,
    interpolate,
    lookup,
    parse_start,
    run_workflow,
    step_value,
)


def run(steps, responses=None, **kwargs):
    calls = []

    async def dispatch(tool, args):
        calls.append((tool, args))
        answer = (responses or {}).get(tool, "ok")
        if isinstance(answer, Exception):
            raise answer
        return answer(args) if callable(answer) else answer

    kwargs.setdefault("allowed", lambda name: name != "forbidden")
    return asyncio.run(run_workflow(steps, dispatch, **kwargs)), calls


def test_references_keep_type_when_whole_and_stringify_when_embedded():
    data = {"rows": [{"name": "a", "n": 2}], "o": {"k": 1}}
    assert lookup("rows[0].name", data) == "a"
    assert interpolate("${rows[0].n}", data) == 2
    assert interpolate("n=${rows[0].n}", data) == "n=2"
    assert interpolate({"x": ["${o}"]}, data) == {"x": [{"k": 1}]}
    assert interpolate("o=${o}", data) == 'o={"k": 1}'


@pytest.mark.parametrize("path", ["missing", "rows[5]", "rows[0].nope", "rows.x"])
def test_bad_reference_is_an_error_naming_it(path):
    with pytest.raises(WorkflowError):
        lookup(path, {"rows": [{"name": "a"}]})


@pytest.mark.parametrize("spec,expected", [
    ({"value": 3, "equals": 3}, True),
    ({"value": 3, "not_equals": 3}, False),
    ({"value": "hello", "contains": "ell"}, True),
    ({"value": [1, 2], "contains": 2}, True),
    ({"value": "hello", "not_contains": "z"}, True),
    ({"value": "abc123", "matches": r"\d+$"}, True),
    ({"value": 5, "gt": 4}, True),
    ({"value": 5, "lte": 4}, False),
    ({"value": "${v}", "truthy": True}, True),
    ({"value": "", "falsy": True}, True),
    ({"exists": "${v}"}, True),
    ({"exists": "${nope}"}, False),
    ({"all": [{"value": 1, "equals": 1}, {"value": 2, "equals": 2}]}, True),
    ({"any": [{"value": 1, "equals": 2}, {"value": 2, "equals": 2}]}, True),
    ({"not": {"value": 1, "equals": 1}}, False),
])
def test_conditions(spec, expected):
    assert condition(spec, {"v": 1}) is expected


@pytest.mark.parametrize("spec", [
    {"value": 1, "bogus": 2},
    {"value": 1},
    {"value": 1, "equals": 1, "gt": 0},
    {"nothing": 1},
    "not a dict",
    {"value": "x", "gt": 1},
])
def test_bad_condition_raises_instead_of_reading_as_false(spec):
    with pytest.raises(WorkflowError):
        condition(spec, {})


@pytest.mark.parametrize("text,wanted,same", [
    ("0", "0", True), ("0", 0, True), ("5", "5", True), ("3.5", "3.5", True), ("true", "true", True),
    ("null", "null", True), ("[1, 2]", "[1, 2]", True), ("007", "007", True), ("ok", "ok", True),
    ("0", "1", False), ("0", "", False), ("0", "00", False), ("007", 7, False), ("0", "false", False),
    ("true", "1", False), ("", 0, False), ("ok", 0, False),
])
def test_a_saved_value_equals_the_text_the_tool_returned(text, wanted, same):
    """evaluate("String(0)") is saved as the number 0, and {"equals": "0"} was never true: a
    repeat_until waiting for it ran to its time limit."""
    variables = {"n": step_value(text)}
    assert condition({"value": "${n}", "equals": wanted}, variables) is same
    assert condition({"value": "${n}", "not_equals": wanted}, variables) is not same


def test_conditions_cannot_execute_code():
    """A condition string is only ever data."""
    assert condition({"value": "__import__('os').system('x')", "equals": "no"}, {}) is False


@pytest.mark.parametrize("text,expected", [
    ('[{"a": 1}]', [{"a": 1}]),
    ('"[1, 2]"', [1, 2]),
    ("True", True),
    ("None", None),
    ("3", 3),
    ("plain text", "plain text"),
    ("a ", "a "),
    (" two words ", " two words "),
    ("  ", "  "),
    (" 42 ", 42),
])
def test_step_value(text, expected):
    assert step_value(text) == expected


def test_straight_steps_report_like_before():
    result, calls = run([{"tool": "a"}, {"tool": "b", "args": {"x": 1}, "label": "L"}])
    assert result["total"] == 2 and "failed_at" not in result
    assert [e["index"] for e in result["completed"]] == [0, 1]
    assert result["completed"][1]["label"] == "L"
    assert calls == [("a", {}), ("b", {"x": 1})]


def test_save_as_feeds_later_steps():
    result, calls = run(
        [{"tool": "read", "save_as": "data"},
         {"tool": "use", "args": {"name": "${data.user}", "ok": "${last.ok}"}}],
        {"read": '{"user": "ann"}'},
    )
    assert calls[1] == ("use", {"name": "ann", "ok": True})
    assert result["vars"]["data"] == {"user": "ann"}


def test_save_as_keeps_the_spaces_at_the_ends_of_text():
    """A chunk saved from evaluate and typed with type_text("${rem}") lost its last space, so the next
    chunk was glued to the word before it."""
    result, calls = run(
        [{"tool": "read", "save_as": "rem"},
         {"tool": "type", "args": {"text": "${rem}"}},
         {"tool": "type", "args": {"text": "${rem}x"}}],
        {"read": "kata1 kata2 "},
    )
    assert calls[1] == ("type", {"text": "kata1 kata2 "})
    assert calls[2] == ("type", {"text": "kata1 kata2 x"})
    assert result["vars"]["rem"] == "kata1 kata2 "


def test_save_as_brackets_appends_parsed_results_in_nested_foreach():
    steps = [{"foreach": [[1, {"x": 2}], [3]], "as": "row", "steps": [
        {"foreach": "${row}", "as": "item", "steps": [
            {"tool": "read", "args": {"value": "${item}"}, "save_as": "pages[]"}
        ]}
    ]}]
    result, _ = run(steps, {"read": lambda args: json.dumps({"value": args["value"]})})
    assert result["vars"]["pages"] == [{"value": 1}, {"value": {"x": 2}}, {"value": 3}]


def test_summary_points_to_each_collected_item_and_keeps_full_unchanged():
    text = json.dumps({"article": "long paragraph " * 60})
    steps = [{"foreach": [1, 2], "steps": [{"tool": "read", "save_as": "pages[]"}]}]
    summary, _ = run(steps, {"read": text}, variables={"pages": ["earlier"]}, output="summary")
    assert [e["result"] for e in summary["shown"]] == ["pages[1]", "pages[2]"]
    assert summary["vars"]["pages"] == ["earlier", json.loads(text), json.loads(text)]
    assert summary["vars"]["last"] == {"ok": True}
    full, _ = run(steps, {"read": text}, variables={"pages": ["earlier"]}, output="full")
    assert all("long paragraph" in entry["result"] for entry in full["completed"])
    assert full["vars"]["last"] == {"ok": True, "value": json.loads(text), "text": text}


def test_summary_says_a_long_saved_value_once():
    """20 rows came back three times: the step's result, vars.rows and vars.last.value."""
    rows = [{"name": f"name {i}", "price": i} for i in range(20)]
    steps = [{"tool": "read", "save_as": "rows"}]
    summary, _ = run(steps, {"read": json.dumps(rows)}, output="summary")
    assert json.dumps(summary).count('"name 7"') == 1, summary
    assert summary["shown"][0]["result"] == "vars.rows" and summary["vars"] == {"rows": rows, "last": {"ok": True}}
    # Not where vars hold something else by the end, where the step carries a warning, or where a resume needs it.
    later, _ = run([*steps, {"tool": "other", "save_as": "rows"}], {"read": json.dumps(rows), "other": "[]"},
                   output="summary")
    assert "name 7" in later["shown"][0]["result"] and later["vars"]["rows"] == [], later
    dead = "clicked but NO page change detected within 450ms " + "x" * 300
    warned, _ = run([{"tool": "click", "save_as": "said"}], {"click": dead}, output="summary")
    assert "NO page change" in warned["shown"][0]["result"], warned
    failed, _ = run([*steps, {"tool": "bad"}], {"read": json.dumps(rows), "bad": "Error: no"}, output="summary")
    assert "name 7" in failed["shown"][0]["result"] and failed["vars"]["rows"] == rows, failed
    full, _ = run(steps, {"read": json.dumps(rows)}, output="full")
    assert "name 7" in full["completed"][0]["result"] and full["vars"]["last"]["value"] == rows


def test_wait_for_download_is_a_step_tool():
    """workflow_run's description lists wait_for*, and this one was refused."""
    from mcp_stealth_chrome import server
    assert "wait_for_download" in server._workflow_tool_names()


def test_summary_does_not_point_into_an_overwritten_collection():
    steps = [{"tool": "old", "save_as": "rows[]"}, {"tool": "reset", "save_as": "rows"},
             {"tool": "new", "save_as": "rows[]"}, {"tool": "end"}]
    result, _ = run(steps, {"old": "first", "reset": "[]", "new": "second", "end": "done"},
                    output="summary")
    assert [e["result"] for e in result["shown"]] == ["first", "[]", "rows[0]", "done"]
    assert result["vars"]["last"] == {"ok": True, "value": "done"}


@pytest.mark.parametrize("last,same", [('{"a": true}', True), ('{"a": 1}', False)])
def test_summary_drops_only_a_last_value_equal_as_json(last, same):
    steps = [{"tool": "collect", "save_as": "rows[]"}, {"tool": "read"}]
    result, _ = run(steps, {"collect": '{"a":true}', "read": last}, output="summary")
    expected = {"ok": True} if same else {"ok": True, "value": json.loads(last)}
    assert result["vars"]["last"] == expected


def test_save_as_brackets_rejects_an_existing_non_list():
    result, calls = run([{"tool": "read", "save_as": "pages[]"}], {"read": "ok"},
                        variables={"pages": {"old": True}})
    assert not calls or calls == [("read", {})]
    assert result["failed_at"] == 0
    assert "requires variable 'pages' to be a list" in result["failure_context"]["error"]
    assert result["vars"]["pages"] == {"old": True}


def test_save_as_brackets_resume_keeps_previous_items_and_appends():
    steps = [{"foreach": [1, 2, 3], "as": "item", "steps": [
        {"tool": "read", "args": {"value": "${item}"}, "save_as": "pages[]"}
    ]}]

    def answer(args):
        return "Error: transient" if args["value"] == 2 else str(args["value"])

    failed, _ = run(steps, {"read": answer})
    assert failed["vars"]["pages"] == [1, "Error: transient"]
    resumed, calls = run(steps, {"read": lambda args: str(args["value"])},
                         start_at=failed["failed_path"], variables=failed["vars"])
    assert "failed_at" not in resumed
    assert resumed["vars"]["pages"] == [1, "Error: transient", 2, 3]
    assert calls == [("read", {"value": 2}), ("read", {"value": 3})]


@pytest.mark.parametrize("count,expect_omitted", [(100, False), (450, True)])
def test_collected_vars_size_guard_is_explicit(count, expect_omitted):
    item = "x" * 2500
    exporter = (lambda name, value: {"file": f"/tmp/{name}.json", "items": len(value),
                                     "chars": len(json.dumps(value))}) if expect_omitted else None
    result, _ = run(
        [{"foreach": list(range(count)), "as": "item", "steps": [
            {"tool": "read", "args": {"value": "${item}"}, "save_as": "pages[]"}
        ]}],
        {"read": lambda args: item}, output="summary", export_vars=exporter)
    assert "vars_warning" in result
    if expect_omitted:
        assert result["vars"]["pages"]["file"] == "/tmp/pages.json"
        assert result["vars"]["pages"]["items"] == count
        assert result["vars"]["pages"]["chars"] > 1_000_000
        assert "private export files" in result["vars_warning"]
    else:
        assert len(result["vars"]["pages"]) == count
        assert "vars_omitted" not in result


def test_failed_large_collection_is_retained_for_resume():
    item = "x" * 2500
    steps = [
        {"foreach": list(range(450)), "as": "item", "steps": [
            {"tool": "read", "args": {"value": "${item}"}, "save_as": "pages[]"}
        ]},
        {"tool": "fail"},
    ]
    result, _ = run(steps, {"read": lambda args: item, "fail": "Error: stop"}, output="summary")
    assert result["failed_at"] == 1
    assert len(result["vars"]["pages"]) == 450
    assert "retained whole" in result["vars_warning"]
    assert "vars_omitted" not in result


def test_foreach_with_if_fills_a_form_per_row():
    rows = [{"name": "a", "active": True}, {"name": "b", "active": False}]
    result, calls = run(
        [{"tool": "read", "save_as": "rows"},
         {"foreach": "${rows}", "as": "row", "steps": [
             {"tool": "fill", "args": {"value": "${row.name}", "pos": "${row_index}"}},
             {"if": {"value": "${row.active}", "truthy": True},
              "then": [{"tool": "check"}], "else": [{"tool": "uncheck"}]},
             {"tool": "save"},
         ]}],
        {"read": json.dumps(rows)},
    )
    assert "failed_at" not in result
    assert [c[0] for c in calls] == ["read", "fill", "check", "save", "fill", "uncheck", "save"]
    assert calls[1][1] == {"value": "a", "pos": 0}
    assert calls[4][1] == {"value": "b", "pos": 1}


def test_failure_names_the_nested_path_and_resumes_there():
    steps = [{"tool": "read", "save_as": "rows"},
             {"foreach": "${rows}", "as": "row", "steps": [
                 {"tool": "first"},
                 {"tool": "second", "args": {"v": "${row}"}}]}]

    def second(args):
        return "Error: boom" if args["v"] == 2 else "ok"

    result, _ = run(steps, {"read": "[1, 2, 3]", "second": second})
    assert result["failed_at"] == 1
    assert result["failed_path"] == "1.1.1"
    assert "1.1.1" in result["resume_with"] and "vars" in result["resume_with"]
    assert result["vars"]["rows"] == [1, 2, 3]

    resumed, calls = run(steps, {"second": "ok"},
                         start_at=result["failed_path"], variables=result["vars"])
    assert "failed_at" not in resumed
    # Retries the failed step of item 1, then finishes item 2. Nothing earlier re-runs.
    assert calls == [("second", {"v": 2}), ("first", {}), ("second", {"v": 3})]


def test_top_level_start_at_stays_an_integer_index():
    result, calls = run([{"tool": "a"}, {"tool": "b"}, {"tool": "c"}], start_at=1)
    assert [c[0] for c in calls] == ["b", "c"]
    failed, _ = run([{"tool": "a"}, {"tool": "b"}], {"b": "Error: no"})
    assert failed["failed_at"] == 1 and failed["failed_path"] == "1"
    assert "start_at=1" in failed["resume_with"]


def test_stop_on_error_false_runs_everything_and_reports_failures():
    result, calls = run([{"tool": "a"}, {"tool": "b"}], {"a": "Error: no"}, stop_on_error=False)
    assert len(calls) == 2 and "failed_at" not in result
    assert [e["ok"] for e in result["completed"]] == [False, True]


def test_continue_on_error_is_per_step():
    result, calls = run([{"tool": "a", "continue_on_error": True},
                         {"if": {"value": "${last.ok}", "falsy": True}, "then": [{"tool": "cleanup"}]}],
                        {"a": "Error: no"})
    assert "failed_at" not in result and calls[-1][0] == "cleanup"
    assert result["completed"][0]["ignored"] is True


@pytest.mark.parametrize("steps,fragment", [
    ([{"tool": "forbidden"}], "non-allowlisted"),
    (["nope"], "must be a dict"),
    ([{"neither": 1}], "'tool', 'if', 'foreach' or 'repeat_until'"),
    ([{"foreach": 5, "steps": []}], "needs a list"),
    ([{"tool": "a", "args": {"x": "${undefined}"}}], "unknown variable"),
    ([{"if": {"value": 1, "bogus": 1}, "then": []}], "unknown condition"),
])
def test_invalid_steps_fail_at_their_index(steps, fragment):
    result, calls = run(steps)
    assert result["failed_at"] == 0 and fragment in result["failure_context"]["error"]
    assert calls == []


def test_exception_from_a_tool_is_a_step_failure():
    result, _ = run([{"tool": "a"}], {"a": RuntimeError("cdp gone")})
    assert "cdp gone" in result["failure_context"]["error"]


def test_runaway_loops_are_bounded():
    result, _ = run([{"foreach": list(range(5000)), "steps": [{"tool": "a"}]}])
    assert "exceeds" in result["failure_context"]["error"]


@pytest.mark.parametrize("bad", [True, -1, "a.b", "", [], "1.-2"])
def test_invalid_start_at_is_refused(bad):
    with pytest.raises(WorkflowError):
        parse_start(bad)


def test_batch_actions_still_runs_the_legacy_shapes(monkeypatch):
    from mcp_stealth_chrome import server

    server._register_workflow_tools()
    seen = []

    def fake(name):
        async def _fn(**kw):
            seen.append((name, kw))
            return f"{name} done"
        return _fn

    for name in ("click", "fill", "type_text", "press_key", "wait_for", "navigate", "select_option"):
        monkeypatch.setitem(server._WORKFLOW_TOOLS, name, fake(name))
    out = asyncio.run(server.mcp._tool_manager._tools["batch_actions"].fn([
        {"type": "click", "ref": "e1"},
        {"type": "fill", "selector": "#a", "value": "x"},
        {"type": "type", "text": "hi"},
        {"type": "press"},
        {"type": "wait", "selector": "#b"},
        {"type": "navigate", "url": "http://x"},
        {"type": "select_option", "selector": "#c", "value": "v", "stop_on_error": True},
        {"type": "nonsense"},
    ]))
    assert out.startswith("8 actions, 1 failed")
    assert seen[0] == ("click", {"ref": "e1", "selector": None, "humanize": False})
    assert seen[3] == ("press_key", {"key": "Enter"})
    assert seen[6] == ("select_option", {"selector": "#c", "value": "v"})
    assert "unknown action type" in out


@pytest.mark.parametrize("bad_step", [
    {"if": {"value": "x", "matches": "("}, "then": []},
    {"if": {"value": {"a": 1}, "contains": {}}, "then": []},
    {"tool": ["not", "a", "name"]},
    {"if": {"all": 3}, "then": []},
])
def test_a_bad_step_after_real_work_keeps_the_record(bad_step):
    """Raising here lost the report of steps that had already acted on the page."""
    result, calls = run([{"tool": "acted"}, bad_step])
    assert calls[0][0] == "acted" and result["failed_at"] == 1
    assert result["completed"][0]["ok"] is True


@pytest.mark.parametrize("start_at", ["0.9", "0.5", "1.0"])
def test_a_start_at_that_does_not_exist_is_refused(start_at):
    steps = [{"foreach": [1], "steps": [{"tool": "a"}]}, {"tool": "b"}]
    result, calls = run(steps, start_at=start_at)
    assert "start_at" in result["failure_context"]["error"] and calls == []


def test_start_at_past_the_top_level_is_an_error_not_an_empty_success():
    with pytest.raises(WorkflowError):
        run([{"tool": "a"}], start_at=99)


def test_failures_past_the_report_cap_stay_visible():
    steps = [{"tool": "ok"}] * 200 + [{"tool": "bad"}]
    result, _ = run(steps, {"bad": "Error: no"}, stop_on_error=False)
    assert result["completed_omitted"] == 1
    assert result["failed_count"] == 1 and result["failed_paths"] == ["200"]


def test_resume_can_read_last():
    failed, _ = run([{"tool": "a"}, {"tool": "b"}], {"b": "Error: no"})
    assert failed["vars"]["last"]["ok"] is False
    resumed, calls = run(
        [{"tool": "a"}, {"if": {"value": "${last.ok}", "falsy": True}, "then": [{"tool": "c"}]}],
        start_at=1, variables=failed["vars"],
    )
    assert "failed_at" not in resumed and calls == [("c", {})]


def test_resume_inside_a_branch_stays_in_that_branch():
    """Its own failure changed the condition; re-evaluating ran the other branch."""
    steps = [
        {"tool": "prepare"},
        {"if": {"value": "${last.ok}", "truthy": True},
         "then": [{"tool": "retry_me"}],
         "else": [{"tool": "wrong_branch"}]},
    ]
    failed, _ = run(steps, {"retry_me": "Error: flaky"})
    assert failed["failed_path"] == "1.0"
    resumed, calls = run(steps, {"retry_me": "ok"},
                         start_at=failed["failed_path"], variables=failed["vars"])
    assert "failed_at" not in resumed
    assert calls == [("retry_me", {})]


def test_branch_record_only_appears_when_a_resume_may_need_it():
    steps = [{"if": {"value": True, "truthy": True}, "then": [{"tool": "a"}]}]
    assert "__branches__" not in run(steps)[0].get("vars", {})
    failed, _ = run(steps, {"a": "Error: no"})
    assert failed["vars"]["__branches__"] == {"0": "then"}


def test_a_fresh_run_still_evaluates_its_conditions():
    steps = [{"if": {"value": "${x}", "truthy": True}, "then": [{"tool": "a"}], "else": [{"tool": "b"}]}]
    assert run(steps, variables={"x": True, "__branches__": {"0": "else"}})[1] == [("a", {})]
    assert run(steps, variables={"x": False})[1] == [("b", {})]


def test_last_describes_a_step_that_raised():
    """A raised failure left ${last.ok} true from the step before, so a guard passed."""
    steps = [{"tool": "first"}, {"tool": "boom"},
             {"if": {"value": "${last.ok}", "truthy": True},
              "then": [{"tool": "success_only"}], "else": [{"tool": "cleanup"}]}]
    _, calls = run(steps, {"boom": RuntimeError("no")}, stop_on_error=False)
    assert [c[0] for c in calls] == ["first", "boom", "cleanup"]


@pytest.mark.parametrize("bad_step", [
    {"tool": "forbidden"},          # the allowlist rejection
    "not a dict",
    {"neither": 1},
    {"tool": "a", "args": {"x": "${missing}"}},
    {"if": {"value": "${missing}", "truthy": True}, "then": []},
    {"foreach": 3, "steps": []},
])
def test_last_describes_a_step_that_was_rejected(bad_step):
    """A rejected step left ${last.ok} true from the success before it, so with
    stop_on_error=False the success branch ran."""
    steps = [{"tool": "first"}, bad_step,
             {"if": {"value": "${last.ok}", "truthy": True},
              "then": [{"tool": "success_only"}], "else": [{"tool": "cleanup"}]}]
    _, calls = run(steps, stop_on_error=False)
    names = [c[0] for c in calls]
    assert "success_only" not in names and names[-1] == "cleanup"


# ── output: summary (default of the tool), failures, full ──────────────────

import inspect  # noqa: E402
import re  # noqa: E402
import pathlib  # noqa: E402

from mcp_stealth_chrome import workflow  # noqa: E402
from mcp_stealth_chrome.workflow import (  # noqa: E402
    READERS,
    SLEEP_CAP_SECONDS,
    SLEEP_PARAMETERS,
    sleep_step,
)

_GOLDEN = pathlib.Path(__file__).parent / "fixtures" / "workflow_full.json"
_LONG_TEXT = "Price: 10. " + "Long product description without separators. " * 20
_CUT = re.compile(r" \.\.\. \[\+\d+ chars; the whole result is (?:in vars when the step has save_as|retained in vars or a private export file when the step has save_as)\]")
_GOLDEN_STEPS = [
    {"tool": "navigate", "args": {"url": "https://shop.test/${start}"}, "label": "open"},
    {"tool": "get_text", "args": {"selector": "#price"}, "save_as": "price"},
    {"tool": "scroll", "args": {"direction": "down"}, "continue_on_error": True},
    {"foreach": "${rows}", "as": "row", "steps": [
        {"tool": "fill", "args": {"selector": "#q", "value": "${row.name}"}},
        {"if": {"value": "${row.go}", "truthy": True}, "then": [
            {"tool": "click", "args": {"selector": "#go"}}]},
    ]},
]
_GOLDEN_VARS = {"start": "a", "rows": [{"name": "x", "go": False}, {"name": "y", "go": True}]}


def _fake(answer):
    async def _fn(**kw):
        return answer(kw) if callable(answer) else answer
    return _fn


def _install_fakes(monkeypatch, flaky_click):
    from mcp_stealth_chrome import server
    server._register_workflow_tools()
    for name, answer in {
        "navigate": lambda kw: json.dumps({"navigated": kw["url"], "status": 200}),
        "get_text": _LONG_TEXT,  # past RESULT_PREVIEW, no break near it: cut at the limit
        "fill": lambda kw: f"filled {kw['selector']} with {kw['value']}",
        "click": (lambda kw: "Error: boom") if flaky_click else "clicked",
        "scroll": "Error: nothing to scroll",
    }.items():
        monkeypatch.setitem(server._WORKFLOW_TOOLS, name, _fake(answer))


def _keeps_end_space(text: str) -> str:
    """Since 0.42 a saved text keeps the spaces at its ends (step_value): _LONG_TEXT ends in one, and
    the vars of the golden reports printed it stripped."""
    return text.replace('without separators.",', 'without separators. ",')


def test_full_output_is_the_old_report_but_for_the_cut_marker(monkeypatch):
    """output="full" through the tool, for a run that succeeds, the same run failing and the resume
    of that failure. Each text is pinned, and once the cut marker of a long result is removed it is
    byte for byte what 0.26.0 (5a6521b) printed: that marker is the only change to "full"."""
    from mcp_stealth_chrome.tools import action_kit
    golden = json.loads(_GOLDEN.read_text(encoding="utf-8"))
    _install_fakes(monkeypatch, flaky_click=False)
    succeeded = asyncio.run(action_kit.workflow_run(_GOLDEN_STEPS, vars=_GOLDEN_VARS, output="full"))
    _install_fakes(monkeypatch, flaky_click=True)
    failed = asyncio.run(action_kit.workflow_run(_GOLDEN_STEPS, vars=_GOLDEN_VARS, output="full"))
    report = json.loads(failed[len("Error: "):])
    _install_fakes(monkeypatch, flaky_click=False)
    resumed = asyncio.run(action_kit.workflow_run(
        _GOLDEN_STEPS, start_at=report["failed_path"], vars=report["vars"], output="full"))
    # Each step now also says how long it took ("ms"); the rest is the old report.
    unmeasured = re.compile(r',\n\s*"ms": \d+')
    # And a run_id first (workflow_status finds the run by it); the rest is the old report.
    unnamed = re.compile(r'(?<=\{\n)  "run_id": "wf-[0-9a-f]{6}",\n')
    texts = {"ok": unmeasured.sub("", unnamed.sub("", succeeded)), "fail": unmeasured.sub("", unnamed.sub("", failed)),
             "resume": unmeasured.sub("", unnamed.sub("", resumed))}
    assert all('"run_id"' in text for text in (succeeded, failed, resumed))
    for name, text in texts.items():
        expected = _keeps_end_space(golden["now"][name].replace(
            "the whole result is in vars when the step has save_as",
            "the whole result is retained in vars or a private export file when the step has save_as",
        ))
        assert text == expected, name
        expected_without_cut = _keeps_end_space(golden["at_5a6521b"][name].replace(
            "the whole result is in vars when the step has save_as",
            "the whole result is retained in vars or a private export file when the step has save_as",
        ))
        assert _CUT.sub("", text) == expected_without_cut, name
    assert len(_CUT.findall(succeeded)) == 1 and len(_CUT.findall(failed)) == 1  # not vacuous


def test_the_tool_answers_with_a_summary_unless_asked_for_more(monkeypatch):
    from mcp_stealth_chrome.tools import action_kit
    _install_fakes(monkeypatch, flaky_click=False)
    doc = json.loads(asyncio.run(action_kit.workflow_run(_GOLDEN_STEPS, vars=_GOLDEN_VARS)))
    assert doc["output"] == "summary" and "completed" not in doc
    assert inspect.signature(action_kit.workflow_run).parameters["output"].default == "summary"


_MIXED = [
    {"tool": "navigate"},                              # 0: plain success: not shown
    {"tool": "get_text"},                              # 1: a reader, no save_as: shown
    {"tool": "click", "save_as": "clicked"},           # 2: save_as: shown
    {"tool": "scroll", "continue_on_error": True},     # 3: ignored failure: shown
    {"tool": "press_key"},                             # 4: plain success: not shown
    {"tool": "fill"},                                  # 5: the last step: shown
]


def test_summary_keeps_reads_saved_results_failures_and_the_last_step():
    responses = {"get_text": "Price: 10", "scroll": "Error: no wheel"}
    full, _ = run(_MIXED, responses)
    summary, calls = run(_MIXED, responses, output="summary")
    assert len(calls) == 6
    assert summary["output"] == "summary" and summary["note"].startswith("a summary")
    assert [e["index"] for e in summary["shown"]] == [1, 2, 3, 5]
    assert summary["not_shown"] == 2
    # A shown step is exactly its entry in the full report.
    assert summary["shown"] == [full["completed"][i] for i in (1, 2, 3, 5)]
    assert summary["counts"] == {
        "steps": 6, "ok": 5, "failed": 0, "ignored": 1,
        "by_tool": {"navigate": {"ok": 1, "failed": 0}, "get_text": {"ok": 1, "failed": 0},
                    "click": {"ok": 1, "failed": 0}, "scroll": {"ok": 0, "failed": 0, "ignored": 1},
                    "press_key": {"ok": 1, "failed": 0}, "fill": {"ok": 1, "failed": 0}},
    }


@pytest.mark.parametrize("reader", READERS)
def test_summary_keeps_every_reader_without_save_as(reader):
    """Agents run "navigate, then read" without save_as: dropping the read would lose it unsaid."""
    summary, _ = run([{"tool": "navigate"}, {"tool": reader}, {"tool": "click"}], output="summary")
    assert [e["tool"] for e in summary["shown"]] == [reader, "click"]


def test_summary_vars_leave_out_input_the_run_did_not_change():
    rows = [{"sku": i} for i in range(20)]
    summary, _ = run(
        [{"tool": "read", "save_as": "price"},
         {"foreach": "${pages}", "as": "page", "steps": [{"tool": "navigate", "args": {"url": "${page}"}}]},
         {"tool": "count", "save_as": "seen"}],
        {"read": "10", "count": "3"},
        variables={"rows": rows, "pages": ["a", "b"], "seen": 0}, output="summary",
    )
    assert summary["vars"]["seen"] == 3  # an input var the run changed is kept
    assert set(summary["vars"]) == {"price", "page", "page_index", "last", "seen"}
    assert summary["vars_unchanged"] == ["rows", "pages"]  # named, not repeated


@pytest.mark.parametrize("output", ["summary", "failures"])
def test_a_failure_keeps_everything_a_resume_needs(output):
    steps = [{"tool": "read", "save_as": "items"},
             {"foreach": "${items}", "as": "item", "steps": [
                 {"tool": "first"}, {"tool": "second", "args": {"v": "${item}"}}]}]
    given = {"rows": [{"sku": i} for i in range(20)]}

    def second(args):
        return "Error: boom" if args["v"] == 2 else "ok"

    responses = {"read": "[1, 2, 3]", "second": second}
    full, _ = run(steps, responses, variables=given)
    short, _ = run(steps, responses, variables=given, output=output)
    for key in ("vars", "failed_at", "failed_path", "failure_context", "resume_with", "hint",
                "failed_count", "failed_paths"):
        assert short[key] == full[key], key
    assert short["vars"]["rows"] == given["rows"] and "vars_unchanged" not in short
    resumed, calls = run(steps, {"second": "ok"}, start_at=short["failed_path"],
                         variables=short["vars"], output=output)
    assert "failed_at" not in resumed
    assert calls == [("second", {"v": 2}), ("first", {}), ("second", {"v": 3})]


def test_failures_output_keeps_counts_and_failed_or_ignored_steps_only():
    steps = [{"tool": "get_text", "save_as": "t"}, {"tool": "a", "continue_on_error": True},
             {"tool": "b"}, {"tool": "c"}]
    result, _ = run(steps, {"a": "Error: no", "b": "Error: also no"}, output="failures",
                    stop_on_error=False)
    assert result["output"] == "failures"
    assert [(e["index"], e.get("ignored", False)) for e in result["shown"]] == [(1, True), (2, False)]
    assert result["not_shown"] == 2 and result["failed_paths"] == ["2"]
    assert result["counts"]["ok"] == 2 and result["counts"]["failed"] == 1
    assert result["counts"]["ignored"] == 1
    assert "vars" not in result and "failed_at" not in result


def test_counts_and_the_last_step_outlive_the_report_cap():
    steps = [{"tool": "step"}] * 250 + [{"tool": "bad", "continue_on_error": True}, {"tool": "end"}]
    full, _ = run(steps, {"bad": "Error: no", "end": "done"})
    summary, _ = run(steps, {"bad": "Error: no", "end": "done"}, output="summary")
    assert full["completed_omitted"] == summary["completed_omitted"] == 52
    assert summary["counts"]["steps"] == 252 and summary["counts"]["by_tool"]["step"]["ok"] == 250
    assert summary["counts"]["ignored"] == 1
    # The last step ran past the cap, so even the full report leaves it out; a summary shows it.
    assert summary["shown"][-1]["index"] == 251 and summary["shown"][-1]["result"] == "done"
    assert summary["not_shown"] == 200


def test_an_unknown_output_mode_is_refused_before_anything_runs(monkeypatch):
    calls = []

    async def dispatch(tool, args):
        calls.append(tool)
        return "ok"

    with pytest.raises(WorkflowError, match="output must be one of summary, failures, full"):
        asyncio.run(run_workflow([{"tool": "a"}], dispatch, lambda name: True, output="brief"))
    assert calls == []
    from mcp_stealth_chrome.tools import action_kit
    _install_fakes(monkeypatch, flaky_click=False)
    out = asyncio.run(action_kit.workflow_run([{"tool": "navigate", "args": {"url": "x"}}], output="all"))
    assert out.startswith("Error: output must be one of") and "nothing ran" in out


# ── the sleep step ──────────────────────────────────────────────────────────


@pytest.fixture
def pauses(monkeypatch):
    seen = []

    async def pause(seconds):
        seen.append(seconds)

    monkeypatch.setattr(workflow, "_pause", pause)
    return seen


def test_sleep_pauses_a_uniform_random_time_inside_the_range(pauses):
    async def many():
        return [await sleep_step(min=6, max=11) for _ in range(200)]

    texts = asyncio.run(many())
    assert all(6 <= p <= 11 for p in pauses) and len(set(pauses)) > 100
    assert min(pauses) < 7 and max(pauses) > 10  # spread over the range, not one end of it
    assert json.loads(texts[0]) == {"slept_seconds": round(pauses[0], 3), "min": 6, "max": 11}


def test_sleep_seconds_pauses_exactly_that_long(pauses):
    assert json.loads(asyncio.run(sleep_step(seconds=3))) == {"slept_seconds": 3, "min": 3, "max": 3}
    assert json.loads(asyncio.run(sleep_step(seconds="1.5")))["slept_seconds"] == 1.5
    assert pauses == [3, 1.5]


def test_the_sleep_cap_is_300_seconds_and_300_is_allowed(pauses):
    assert SLEEP_CAP_SECONDS == 300
    assert not asyncio.run(sleep_step(seconds=300)).startswith("Error")
    assert not asyncio.run(sleep_step(min=0, max=300)).startswith("Error")
    assert pauses[0] == 300 and 0 <= pauses[1] <= 300


@pytest.mark.parametrize("args,reason", [
    ({"seconds": -1}, "seconds must not be negative"),
    ({"min": -2, "max": 5}, "min must not be negative"),
    ({"min": 9, "max": 6}, "min 9 is greater than max 6"),
    ({"seconds": 3, "min": 1, "max": 2}, "not both"),
    ({"seconds": 3, "max": 2}, "not both"),
    ({}, "got neither"),
    ({"min": 1}, "got only min"),
    ({"max": 1}, "got only max"),
    ({"seconds": 301}, "over the 300 s cap"),
    ({"min": 1, "max": 300.5}, "max=300.5 is over the 300 s cap"),
    ({"seconds": "soon"}, "must be a number of seconds"),
    ({"seconds": True}, "must be a number of seconds"),
    ({"seconds": float("nan")}, "must be a number of seconds"),
    ({"min": 0, "max": float("inf")}, "must be a number of seconds"),
])
def test_sleep_refuses_with_the_reason_and_does_not_pause(pauses, args, reason):
    text = asyncio.run(sleep_step(**args))
    assert text.startswith("Error: sleep") and reason in text and "nothing was done" in text, text
    assert pauses == []


def test_a_sleep_step_runs_in_a_workflow_and_a_refused_one_fails_there(pauses):
    from mcp_stealth_chrome.tools import action_kit
    doc = json.loads(asyncio.run(action_kit.workflow_run([{"tool": "sleep", "args": {"min": 1, "max": 2}}])))
    assert doc["counts"]["by_tool"] == {"sleep": {"ok": 1, "failed": 0}}
    slept = json.loads(doc["shown"][0]["result"])  # the last step, shown with its result
    assert 1 <= slept["slept_seconds"] <= 2 and (slept["min"], slept["max"]) == (1, 2)
    out = asyncio.run(action_kit.workflow_run([{"tool": "sleep", "args": {"min": 5, "max": 1}},
                                               {"tool": "sleep", "args": {"seconds": 1}}]))
    assert out.startswith("Error:")
    doc = json.loads(out[len("Error: "):])
    assert doc["failed_at"] == 0 and "greater than max" in doc["failure_context"]["error"]
    assert len(pauses) == 1  # the refused step and the one after it never paused


def test_a_sleep_argument_it_does_not_take_is_refused_by_name(pauses):
    """sleep is no MCP tool, so the check against an advertised schema found none and let any
    name through; the step then died on a TypeError instead of the refusal every tool gives."""
    from mcp_stealth_chrome.tools import action_kit, batch
    out = asyncio.run(action_kit.workflow_run([{"tool": "sleep", "args": {"secs": 3}}]))
    assert "sleep does not take 'secs'; nothing was done" in out and "did you mean 'seconds'" in out, out
    out = asyncio.run(batch.batch_actions([{"type": "sleep", "secs": 3}, {"type": "sleep", "seconds": 1}]))
    assert out.startswith("2 actions, 1 failed") and "sleep does not take 'secs'" in out, out
    assert pauses == [1]


def test_the_sleep_schema_is_the_sleep_steps_own_arguments():
    assert set(SLEEP_PARAMETERS["properties"]) == set(inspect.signature(sleep_step).parameters)


def test_every_step_name_has_its_arguments_checked():
    from mcp_stealth_chrome import server
    server._register_workflow_tools()
    unchecked = [name for name in server._WORKFLOW_TOOLS
                 if server._inner_arguments_error(name, {"no_such_argument": 1}) is None]
    assert not unchecked
    # sleep is a step, not a tool: the tool count does not change.
    assert "sleep" in server._WORKFLOW_TOOLS and server.mcp._tool_manager.get_tool("sleep") is None


def test_every_reader_a_summary_keeps_is_a_step():
    from mcp_stealth_chrome import server
    server._register_workflow_tools()
    assert set(READERS) <= set(server._WORKFLOW_TOOLS)


def test_documented_readers_have_workflow_coverage_or_reasons(monkeypatch):
    """README and workflow reader inventories cannot silently drift."""
    import pathlib
    import re
    from mcp_stealth_chrome import server, workflow

    readme = (pathlib.Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    line = next(line for line in readme.splitlines() if line.startswith("`browser_snapshot`, `accessibility_snapshot`"))
    documented = tuple(re.findall(r"`([^`]+)`", line))
    server._register_workflow_tools()
    excluded = workflow.READER_EXCLUSIONS
    assert set(documented) == set(workflow.README_READING_TOOLS)

    from mcp_stealth_chrome.tools import batch

    def assert_coverage():
        assert all(name in server._WORKFLOW_TOOLS or name in excluded for name in documented)
        assert all(name not in server._WORKFLOW_TOOLS for name in excluded)
        assert all(name not in batch._srv._WORKFLOW_TOOLS for name in excluded)

    assert_coverage()
    removed = documented[0]
    monkeypatch.delitem(server._WORKFLOW_TOOLS, removed)
    with pytest.raises(AssertionError):
        assert_coverage()
    assert all(excluded[name].strip() for name in excluded)
    assert set(READERS) <= set(server._WORKFLOW_TOOLS) | {removed}


def test_reader_exclusion_mutation_is_caught(monkeypatch):
    from mcp_stealth_chrome import server, workflow
    from mcp_stealth_chrome.tools import batch
    server._register_workflow_tools()
    name = next(iter(workflow.README_READING_TOOLS))
    monkeypatch.setitem(workflow.READER_EXCLUSIONS, name, "test exclusion")
    monkeypatch.setitem(server._WORKFLOW_TOOLS, name, lambda: "bad")

    def assert_exclusions_are_absent():
        assert all(item not in server._WORKFLOW_TOOLS for item in workflow.READER_EXCLUSIONS)
        assert all(item not in batch._srv._WORKFLOW_TOOLS for item in workflow.READER_EXCLUSIONS)

    with pytest.raises(AssertionError):
        assert_exclusions_are_absent()


def test_mouse_drift_is_a_workflow_and_batch_step(monkeypatch):
    from mcp_stealth_chrome import server
    from mcp_stealth_chrome.tools import action_kit, batch
    server._register_workflow_tools()
    assert server._WORKFLOW_TOOLS["mouse_drift"] is server.mcp._tool_manager.get_tool("mouse_drift").fn
    seen = []

    async def drift(**kw):
        seen.append(kw)
        return "drifted"

    monkeypatch.setitem(server._WORKFLOW_TOOLS, "mouse_drift", drift)
    out = asyncio.run(action_kit.workflow_run(
        [{"tool": "mouse_drift", "args": {"duration_seconds": 1.5, "segments": 3}}]))
    assert not out.startswith("Error:"), out
    out = asyncio.run(batch.batch_actions([{"type": "mouse_drift"}]))
    assert out.startswith("1 actions OK"), out
    assert seen == [{"duration_seconds": 1.5, "segments": 3}, {}]


# ── ${last} in a successful summary: the step's result once ────────────────


@pytest.mark.parametrize("answer,value", [
    ('[{"title": "a", "price": 1}]', [{"title": "a", "price": 1}]),  # parsed from the text
    ("True", True),
    ("clicked the button", "clicked the button"),                   # the text itself: kept once
])
def test_a_successful_summary_says_the_last_result_once(answer, value):
    summary, _ = run([{"tool": "navigate"}, {"tool": "extract"}], {"extract": answer}, output="summary")
    assert summary["vars"]["last"] == {"ok": True, "value": value}
    full, _ = run([{"tool": "navigate"}, {"tool": "extract"}], {"extract": answer})
    assert full["vars"]["last"] == {"ok": True, "value": value, "text": answer}  # full unchanged


def test_last_keeps_its_text_when_the_value_did_not_come_from_it():
    """A step refused before it ran leaves value None and the reason in text: dropping the text
    would lose the only words saying why."""
    summary, _ = run([{"tool": "a"}, {"tool": "forbidden"}], output="summary", stop_on_error=False)
    assert "failed_at" not in summary
    last = summary["vars"]["last"]
    assert last["value"] is None and "non-allowlisted" in last["text"]


@pytest.mark.parametrize("output", ["summary", "failures", "full"])
def test_a_failed_run_keeps_last_whole(output):
    steps = [{"tool": "extract"}, {"tool": "click"}]
    responses = {"extract": '{"rows": 2}', "click": "Error: covered"}
    full, _ = run(steps, responses)
    result, _ = run(steps, responses, output=output)
    assert result["failed_at"] == 1
    assert result["vars"]["last"] == full["vars"]["last"] == {
        "ok": False, "value": "Error: covered", "text": "Error: covered"}


def test_the_runs_own_last_is_not_trimmed_in_place():
    """_last_once builds a new dict: a later step or a caller holding ${last} sees it whole."""
    last = {"ok": True, "value": [1], "text": "[1]"}
    assert workflow._last_once(last) == {"ok": True, "value": [1]}
    assert last == {"ok": True, "value": [1], "text": "[1]"}


# ── a cut result preview says it was cut ───────────────────────────────────

from mcp_stealth_chrome.workflow import RESULT_PREVIEW, _preview  # noqa: E402


@pytest.mark.parametrize("length", [0, 10, RESULT_PREVIEW])
def test_a_result_that_fits_is_shown_whole(length):
    text = "x" * length
    assert _preview(text) == text


def _cut_at(preview, text):
    """Where the preview stopped, read back from it, and the count its marker gives."""
    found = _CUT.search(preview)
    assert found and preview.endswith(found.group(0)), preview[-120:]
    kept = preview[: found.start()]
    assert text.startswith(kept)
    left = int(re.search(r"\+(\d+) chars", found.group(0)).group(1))
    assert left == len(text) - len(kept)  # the marker counts exactly what was left out
    return len(kept)


def test_a_long_result_without_a_break_is_cut_at_the_limit_and_says_so():
    text = "y" * (RESULT_PREVIEW + 1)
    assert _cut_at(_preview(text), text) == RESULT_PREVIEW


@pytest.mark.parametrize("sep", ["\n", ", "])
def test_a_long_result_ends_at_the_last_break_near_the_limit(sep):
    text = "a" * 450 + sep + "b" * 30 + sep + "c" * 300
    assert _cut_at(_preview(text), text) == 450 + len(sep) + 30


def test_the_later_of_a_line_break_and_a_comma_wins():
    text = "a" * 430 + "\n" + "b" * 20 + ", " + "c" * 300
    assert _cut_at(_preview(text), text) == 451


def test_a_break_far_before_the_limit_is_not_used():
    text = "a" * 100 + "\n" + "b" * 600
    assert _cut_at(_preview(text), text) == RESULT_PREVIEW


def test_a_cut_navigate_report_ends_on_a_whole_line_not_mid_key():
    """The Shopee session saw 'redirect_c': cut at 500 in the middle of a JSON key."""
    report = json.dumps({"requested_url": "https://shop.test/p/" + "q" * 300, "final_url": "https://shop.test/",
                         "redirect_chain": ["https://a.test/" + "r" * 40], "redirected": True,
                         "status": 200, "ready_state": "complete"}, indent=2)
    text = "Navigated: https://shop.test/ [status 200]\n" + report
    kept = _cut_at(_preview(text), text)
    assert kept < RESULT_PREVIEW and text[kept] in "\n,"


def test_a_cut_step_keeps_its_whole_result_in_vars_with_save_as():
    long = "z" * 900
    result, _ = run([{"tool": "read", "save_as": "page"}], {"read": long})
    entry = result["completed"][0]
    assert _cut_at(entry["result"], long) == RESULT_PREVIEW
    assert result["vars"]["page"] == long and result["vars"]["last"]["text"] == long


# ── review of the branch: failed or ignored steps past the report cap ──────


@pytest.mark.parametrize("output", ["summary", "failures"])
def test_a_failure_past_the_cap_is_shown_not_only_counted(output):
    """Counted in failed_count, listed in failed_paths, but its entry (and error) was in no list."""
    steps = [{"tool": "step"}] * 200 + [{"tool": "bad"}, {"tool": "skip", "continue_on_error": True},
                                        {"tool": "end"}]
    responses = {"bad": "Error: failed here", "skip": "Error: ignored here", "end": "done"}
    full, _ = run(steps, responses, stop_on_error=False)
    short, _ = run(steps, responses, stop_on_error=False, output=output)
    assert full["completed_omitted"] == 3 and len(full["completed"]) == 200  # full as it was
    late = [(e["index"], e["result"]) for e in short["shown"] if e["index"] in (200, 201)]
    assert late == [(200, "Error: failed here"), (201, "Error: ignored here")]
    assert short["counts"]["failed"] == 1 and short["counts"]["ignored"] == 1
    assert [e["index"] for e in short["shown"]][-1] == (202 if output == "summary" else 201)
    assert "failed_or_ignored_not_shown" not in short


def test_late_failures_are_bounded_and_the_bound_says_so():
    steps = [{"tool": "step"}] * 200 + [{"tool": "bad"}] * 130 + [{"tool": "end"}]
    short, _ = run(steps, {"bad": "Error: no", "end": "done"}, stop_on_error=False, output="failures")
    late = [e for e in short["shown"] if e["index"] >= 200]
    assert len(late) == 100 and late[0]["index"] == 200 and late[-1]["index"] == 299
    assert short["failed_or_ignored_not_shown"] == 30 and short["failed_count"] == 130


def test_a_failed_last_step_cut_by_the_bound_is_still_shown():
    steps = [{"tool": "step"}] * 200 + [{"tool": "bad"}] * 101
    short, _ = run(steps, {"bad": "Error: no"}, stop_on_error=False, output="summary")
    assert short["shown"][-1]["index"] == 300
    assert "failed_or_ignored_not_shown" not in short  # the one the bound cut is the one shown
    assert sum(1 for e in short["shown"] if not e["ok"]) == 101


# ── review of the branch: a cut never splits a surrogate pair ──────────────

# A string can hold an emoji as its two UTF-16 code units (text read unit by unit from a page).
_SPLIT_PAIR = chr(0xD83D) + chr(0xDE00)


def test_a_cut_steps_back_rather_than_split_a_surrogate_pair():
    # A real pair: written out with surrogatepass it is exactly the emoji's UTF-16.
    assert len(_SPLIT_PAIR) == 2
    assert _SPLIT_PAIR.encode("utf-16-le", "surrogatepass") == chr(0x1F600).encode("utf-16-le")
    text = "x" * (RESULT_PREVIEW - 1) + _SPLIT_PAIR + "z"
    preview = _preview(text)
    kept = _cut_at(preview, text)  # also checks +N counts from the corrected cut
    assert kept == RESULT_PREVIEW - 1 and chr(0xD83D) not in preview
    assert "+3 chars" in preview
    # The pair just before the limit is whole; only the one across it moves the cut.
    text = "x" * (RESULT_PREVIEW - 2) + _SPLIT_PAIR + "z" * 10
    assert _cut_at(_preview(text), text) == RESULT_PREVIEW


# ── review of the branch: what "set or changed" compares against ───────────


def test_an_input_var_changed_in_place_by_a_step_is_reported_as_changed():
    """A whole ${input} hands the step the object itself; comparing the run's vars with the
    caller's dict compared that object with itself and called it unchanged."""
    async def dispatch(tool, args):
        args["obj"]["items"].append(2)
        return "ok"

    given = {"input": {"items": [1]}, "other": [5]}
    summary = asyncio.run(run_workflow([{"tool": "grow", "args": {"obj": "${input}"}}], dispatch,
                                       lambda name: True, variables=given, output="summary"))
    assert summary["vars"]["input"] == {"items": [1, 2]}
    assert summary["vars_unchanged"] == ["other"]


class _Weird:
    """The re-review's object: deepcopy works, and comparing it raises."""

    def __deepcopy__(self, memo):
        return _Weird()

    def __ne__(self, other):
        raise RuntimeError("bad eq")

    __eq__ = __ne__


def test_an_object_that_cannot_be_compared_is_shown_not_a_crash():
    """Comparing input objects with != raised out of the summary for this one."""
    summary, _ = run([{"tool": "a"}], variables={"odd": _Weird(), "plain": [1]}, output="summary")
    assert "odd" in summary["vars"] and summary["vars_unchanged"] == ["plain"]


@pytest.mark.parametrize("value", [
    {1: "a", "b": 2},          # json.dumps(sort_keys=True) cannot order these keys
    object(),                  # no JSON data: written only through repr, which proves nothing
])
def test_a_value_its_json_text_cannot_prove_is_never_called_unchanged(value):
    summary, _ = run([{"tool": "a"}], variables={"odd": value}, output="summary")
    assert "odd" in summary["vars"] and "vars_unchanged" not in summary


def test_the_input_text_is_taken_before_the_first_step():
    """Changed in place by the first step, and its text taken afterwards, a var reads unchanged."""
    async def dispatch(tool, args):
        args["rows"].append({"sku": 2})
        return "ok"

    summary = asyncio.run(run_workflow([{"tool": "grow", "args": {"rows": "${rows}"}}], dispatch,
                                       lambda name: True, variables={"rows": [{"sku": 1}]},
                                       output="summary"))
    assert summary["vars"]["rows"] == [{"sku": 1}, {"sku": 2}] and "vars_unchanged" not in summary


def test_branch_records_stay_internal_in_a_successful_summary_and_whole_after_a_failure():
    steps = [{"if": {"value": "${go}", "truthy": True}, "then": [{"tool": "a"}], "else": [{"tool": "b"}]},
             {"tool": "c"}]
    # A fresh run, and a resume that was handed the record: neither summary names it.
    for given in ({"go": True}, {"go": True, "__branches__": {"0": "then"}}):
        summary, _ = run(steps, variables=given, output="summary")
        assert "__branches__" not in summary.get("vars", {})
        assert "__branches__" not in summary.get("vars_unchanged", [])
    full, _ = run(steps, {"c": "Error: no"}, variables={"go": True})
    for output in ("summary", "failures"):
        short, _ = run(steps, {"c": "Error: no"}, variables={"go": True}, output=output)
        assert short["vars"]["__branches__"] == full["vars"]["__branches__"] == {"0": "then"}


# ── review of the branch: last stays whole after any failure ───────────────


@pytest.mark.parametrize("steps,responses", [
    ([{"tool": "bad"}], {"bad": "Error: failed"}),                                # failed, no stop
    ([{"tool": "skip", "continue_on_error": True}, {"tool": "read"}],
     {"skip": "Error: ignored", "read": "[1]"}),                                  # ignored, then fine
])
def test_last_stays_whole_when_a_step_failed_or_was_ignored_without_a_stop(steps, responses):
    """stop_on_error=False leaves no failed_at, and the summary shortened last anyway."""
    full, _ = run(steps, responses, stop_on_error=False)
    summary, _ = run(steps, responses, stop_on_error=False, output="summary")
    assert "failed_at" not in summary
    assert summary["vars"]["last"] == full["vars"]["last"] and "text" in summary["vars"]["last"]


# ── review of the branch: full keeps the cap, and the words say so ─────────


def test_no_text_says_full_lists_every_step():
    """full keeps the 200-entry cap and counts the rest in completed_omitted; README and the skill
    said it listed every step."""
    from mcp_stealth_chrome import skill_install
    from mcp_stealth_chrome.tools import action_kit
    readme = (pathlib.Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    row = next(line for line in readme.splitlines() if line.startswith("| `workflow_run` |"))
    skill = next(line for line in skill_install.bundled().read_text(encoding="utf-8").splitlines()
                 if 'output="full"' in line)
    texts = {"README row": row, "SKILL.md": skill, "docstring": action_kit.workflow_run.__doc__,
             **{f"note {mode}": note for mode, note in workflow._NOTES.items()}}
    for name, text in texts.items():
        assert "every step" not in text and "200" in text, name
    assert "completed_omitted" in row and "completed_omitted" in skill


# ── repeat_until ───────────────────────────────────────────────────────────

def _counter():
    state = {"n": 0}

    def bump(_args):
        state["n"] += 1
        return str(state["n"])
    return bump


def _entry(result):
    return next(e for e in result["completed"] if "repeat_until" in e)


def test_repeat_until_stops_when_the_condition_holds_and_keeps_inner_vars():
    steps = [{"repeat_until": {"value": "${n}", "gte": 3},
              "steps": [{"tool": "bump", "save_as": "n"}], "save_as": "loop"},
             {"tool": "after", "args": {"n": "${n}", "rounds": "${loop.rounds}"}}]
    result, calls = run(steps, {"bump": _counter()}, output="full")
    entry = _entry(result)
    assert (entry["repeat_until"], entry["rounds"], entry["ok"]) == ("condition met", 3, True)
    assert "ms" in entry
    assert calls[-1] == ("after", {"n": 3, "rounds": 3})
    assert result["vars"]["loop"]["stopped_by"] == "condition met"
    assert "failed_at" not in result


def test_repeat_until_runs_once_before_it_tests_unless_check_first():
    steps = [{"repeat_until": {"value": 1, "equals": 1}, "steps": [{"tool": "t"}]}]
    assert len(run(steps)[1]) == 1
    steps[0]["check_first"] = True
    result, calls = run(steps, output="full")
    assert calls == [] and _entry(result)["rounds"] == 0


def test_repeat_until_at_max_iterations_is_a_failure_saying_the_condition_was_never_met():
    steps = [{"repeat_until": {"value": "${n}", "gte": 99}, "max_iterations": 4,
              "steps": [{"tool": "bump", "save_as": "n"}], "save_as": "loop"}]
    result, calls = run(steps, {"bump": _counter()}, output="full")
    entry = _entry(result)
    assert len(calls) == 4
    assert (entry["repeat_until"], entry["rounds"], entry["ok"]) == ("max_iterations", 4, False)
    assert "never met" in entry["error"] and "max_iterations 4" in entry["error"]
    assert result["failed_at"] == 0 and result["failed_count"] == 1


def test_repeat_until_time_limit_is_a_failure_and_continue_on_error_goes_on():
    # 0.05 s was one round on the macOS CI machines, where a 20 ms sleep takes longer than that.
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "max_seconds": 1, "continue_on_error": True,
              "steps": [{"tool": "slow"}]},
             {"tool": "after"}]

    def slow(args):
        time.sleep(0.02)
        return "ok"
    result, calls = run(steps, {"slow": slow}, output="full")
    entry = _entry(result)
    assert entry["repeat_until"] == "time limit" and entry["ok"] is False and entry["ignored"] is True
    assert entry["rounds"] >= 2 and "never met" in entry["error"]
    assert calls[-1][0] == "after" and "failed_at" not in result


@pytest.mark.parametrize("bound,reason", [({"max_iterations": 3}, "max_iterations"), ({"max_seconds": 0.2}, "time limit")])
def test_a_bound_the_caller_calls_a_normal_end_is_no_failure(bound, reason):
    """"Scroll for 60 s, or until the end" ended as a failed step."""
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "bound_ok": True, "save_as": "loop", "steps": [{"tool": "t"}],
              **bound}, {"tool": "after"}]

    def slow(args):
        time.sleep(0.02)
        return "ok"
    result, calls = run(steps, {"t": slow}, output="full")
    entry = _entry(result)
    assert entry["ok"] is True and entry["repeat_until"] == reason and "the condition never held" in entry["note"]
    assert calls[-1][0] == "after" and "failed_at" not in result and result["vars"]["loop"]["stopped_by"] == reason


def test_bound_ok_does_not_cover_a_step_that_failed_and_takes_only_a_bool():
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "bound_ok": True, "steps": [{"tool": "t"}]}]
    result, _calls = run(steps, {"t": lambda args: "Error: no"})
    assert result["failed_count"] == 1
    result, calls = run([{**steps[0], "bound_ok": "yes"}])
    assert not calls and "bound_ok must be true or false" in json.dumps(result)


def test_repeat_until_with_no_bound_given_still_stops_at_the_defaults():
    from mcp_stealth_chrome import workflow
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "steps": [{"tool": "t"}]}]
    result, calls = run(steps, output="full")
    assert len(calls) == workflow.REPEAT_DEFAULT_ITERATIONS
    assert _entry(result)["repeat_until"] == "max_iterations"


@pytest.mark.parametrize("bad", [
    {"max_iterations": 0}, {"max_iterations": 1001}, {"max_iterations": 2.5},
    {"max_iterations": True}, {"max_iterations": "9"}, {"max_seconds": 0}, {"max_seconds": 601},
    {"max_seconds": -1}, {"max_seconds": float("nan")},
])
def test_repeat_until_bounds_outside_the_range_are_refused_and_nothing_runs(bad):
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "steps": [{"tool": "t"}], **bad}]
    result, calls = run(steps)
    assert calls == [] and result["failed_at"] == 0


def test_repeat_until_an_inner_failure_stops_the_loop_and_is_counted_once():
    steps = [{"repeat_until": {"value": "${n}", "gte": 9},
              "steps": [{"tool": "bump", "save_as": "n"}, {"tool": "bad"}]}]
    result, calls = run(steps, {"bump": _counter(), "bad": "Error: nope"}, output="full")
    assert len(calls) == 2
    assert _entry(result)["repeat_until"] == "error"
    assert result["failed_count"] == 1 and result["failed_path"] == "0.0.1"


def test_repeat_until_a_bad_condition_is_an_error_not_an_endless_loop():
    steps = [{"repeat_until": {"value": "${missing}", "equals": 1}, "steps": [{"tool": "t"}]}]
    result, calls = run(steps, output="full")
    assert len(calls) == 1 and "failed_at" in result
    assert "after 1 rounds" in _entry(result)["error"]


def test_repeat_until_nests_in_foreach_and_if_and_resumes_inside():
    inner = {"repeat_until": {"value": "${c}", "gte": 2},
             "steps": [{"tool": "bump", "save_as": "c"}]}
    steps = [{"foreach": [1, 2], "steps": [{"tool": "reset", "save_as": "c"}, inner]},
             {"if": {"value": 1, "equals": 1}, "then": [inner]}]
    result, calls = run(steps, {"bump": _counter(), "reset": "0"}, output="full")
    assert [e["repeat_until"] for e in result["completed"] if "repeat_until" in e] == ["condition met"] * 3
    # c is already 2 or more on the third loop: it still ran once, then met
    result, calls = run([{"repeat_until": {"value": "${c}", "gte": 5},
                          "steps": [{"tool": "bump", "save_as": "c"}, {"tool": "x"}]}],
                        {"bump": _counter()}, start_at="0.2.1", variables={"c": 3}, output="full")
    assert calls[0][0] == "x" and _entry(result)["resumed_at_round"] == 2


def test_repeat_until_summary_shows_the_loop_entry():
    steps = [{"repeat_until": {"value": "${n}", "gte": 2}, "steps": [{"tool": "bump", "save_as": "n"}]}]
    result, _ = run(steps, {"bump": _counter()}, output="summary")
    assert any(e.get("repeat_until") == "condition met" for e in result["shown"])


@pytest.mark.parametrize("text,expected", [
    ("1", 1), ("3.5", 3.5), ("-7", -7),
    ("12345678901234567890", "12345678901234567890"),  # past 2^53: stays the tool's text
    ("9007199254740993", "9007199254740993"),
    ("007", "007"), ("1.50", "1.50"), ("1e3", "1e3"),
])
def test_step_value_keeps_a_number_only_when_it_round_trips(text, expected):
    assert step_value(text) == expected
    assert type(step_value(text)) is type(expected)


def test_a_number_reaches_a_text_parameter_as_digits():
    from mcp_stealth_chrome.workflow import coerce_to_schema
    params = {"properties": {"text": {"type": "string"}, "n": {"type": "integer"},
                             "o": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                             "m": {"anyOf": [{"type": "string"}, {"type": "number"}]}}}
    args = {"text": 5, "n": 5, "o": 7, "m": 9, "free": 3}
    assert coerce_to_schema(args, params) == {"text": "5", "n": 5, "o": "7", "m": 9, "free": 3}
    assert args["text"] == 5  # the caller's dict is not changed


def test_failures_mode_returns_saved_values_and_the_last_result():
    result, _ = run([{"tool": "a", "save_as": "score"}, {"tool": "b"}], output="failures")
    assert "saved" in result and "score" in result["saved"], result
    assert result["last_result"]["tool"] == "b", result


def test_failures_mode_is_short_when_nothing_failed_and_says_a_saved_last_result_once():
    result, _ = run([{"tool": "a"}, {"tool": "b", "save_as": "score"}], {"b": "42"}, output="failures")
    assert result == {"output": "failures", "total": 2, "shown": [], "not_shown": 2, "saved": {"score": 42},
                      "counts": {"steps": 2, "ok": 2, "failed": 0, "ignored": 0},
                      "last_result": {"index": 1, "tool": "b", "result": "saved.score"}}, result
    listed, _ = run([{"foreach": [1, 2], "as": "x", "steps": [{"tool": "b", "save_as": "all[]"}]}], {"b": "42"},
                    output="failures")
    assert listed["last_result"]["result"] == "saved.all[-1]" and listed["saved"]["all"] == [42, 42], listed


@pytest.mark.parametrize("steps", [
    [{"tool": "a", "continue_on_error": True}, {"tool": "b"}], [{"tool": "b"}, {"tool": "a"}]])
def test_failures_mode_explains_itself_when_something_failed_or_was_ignored(steps):
    result, _ = run(steps, {"a": "Error: no"}, output="failures")
    assert result["note"].startswith("failures only") and "by_tool" in result["counts"], result
    assert [e["tool"] for e in result["shown"]] == ["a"], result


def test_a_cut_saved_value_is_not_pointed_to():
    from mcp_stealth_chrome.workflow import SAVED_VAR_CHARS
    result, _ = run([{"tool": "a", "save_as": "big"}], {"a": "x" * (SAVED_VAR_CHARS * 3)}, output="failures")
    assert result["last_result"]["result"].startswith("xxx"), result


def test_failures_mode_cuts_a_long_saved_value_and_says_so():
    from mcp_stealth_chrome.workflow import SAVED_VAR_CHARS
    async def dispatch(tool, args):
        return "x" * (SAVED_VAR_CHARS * 3)
    result = asyncio.run(run_workflow([{"tool": "a", "save_as": "big"}], dispatch, lambda t: True,
                                      output="failures"))
    cut = result["saved"]["big"]
    assert cut["cut"] is True and cut["characters"] > SAVED_VAR_CHARS, cut


def test_min_gap_ms_waits_between_tool_steps(monkeypatch):
    waits = []

    async def fake_pause(seconds):
        waits.append(seconds)
    monkeypatch.setattr("mcp_stealth_chrome.workflow._pause", fake_pause)
    result, _ = run([{"tool": "a"}, {"tool": "b"}, {"tool": "c"}], min_gap_ms=500)
    assert len(waits) == 2 and all(0.4 < w <= 0.5 for w in waits), waits
    assert result["min_gap_ms"]["asked"] == 500


@pytest.mark.parametrize("bad", [-1, 5001, 1.5, "10", True])
def test_min_gap_ms_out_of_range_is_refused(bad):
    with pytest.raises(WorkflowError):
        run([{"tool": "a"}], min_gap_ms=bad)


# ── contains on arrays, strings and objects; the step limit ────────────────


@pytest.mark.parametrize("spec,expected", [
    ({"value": [1, 2, 3], "contains": 2}, True),
    ({"value": [1, 2, 3], "contains": "2"}, True),       # a number and its digits are one
    ({"value": ["1", "22"], "contains": 1}, True),
    ({"value": ["1", "22"], "contains": 2}, False),      # an element, not a substring of one
    ({"value": ["01"], "contains": 1}, False),
    ({"value": [True], "contains": 1}, False),           # true is not 1
    ({"value": [1], "contains": True}, False),
    ({"value": [[1, 2], {"a": 1}], "contains": [1, 2]}, True),
    ({"value": [None], "contains": None}, True),
    ({"value": [], "contains": 1}, False),
    ({"value": [1.5], "contains": "1.5"}, True),
    ({"value": "hello", "contains": "ell"}, True),
    ({"value": "route 66", "contains": 66}, True),
    ({"value": {"a": 1}, "contains": "a"}, True),
    ({"value": {"7": 1}, "contains": 7}, True),
    ({"value": {"a": 1}, "contains": "b"}, False),
    ({"value": ["x"], "not_contains": "y"}, True),
    ({"value": ["x"], "not_contains": "x"}, False),
])
def test_contains_by_the_type_of_the_value(spec, expected):
    assert condition(spec, {}) is expected


@pytest.mark.parametrize("spec,named", [
    ({"value": 12345, "contains": 23}, "number"),
    ({"value": True, "contains": "t"}, "boolean"),
    ({"value": None, "contains": "x"}, "null"),
    ({"value": "abc", "contains": [1]}, "array"),
    ({"value": {"a": 1}, "contains": {}}, "object"),
    ({"value": 7, "not_contains": 7}, "number"),
])
def test_contains_on_a_type_it_cannot_test_is_an_error_naming_it(spec, named):
    with pytest.raises(WorkflowError, match=named):
        condition(spec, {})


def test_contains_works_on_a_saved_array():
    result, calls = run([
        {"tool": "ids", "save_as": "ids"},
        {"if": {"value": "${ids}", "contains": 7}, "then": [{"tool": "yes"}], "else": [{"tool": "no"}]},
    ], {"ids": "[3, 7, 9]"})
    assert [c[0] for c in calls] == ["ids", "yes"]


def test_the_step_limit_stops_the_run_plainly_and_can_be_resumed():
    from mcp_stealth_chrome import workflow
    steps = [{"foreach": list(range(1000)), "as": "i",
              "steps": [{"tool": "t"}, {"tool": "t"}, {"tool": "t", "save_as": "last_i"}]}]
    result, calls = run(steps, stop_on_error=False)
    assert len(calls) == workflow.MAX_EXECUTED_STEPS
    assert result["stopped_by"] == "step_limit" and "failed_at" in result
    assert "2000 executed steps" in result["failure_context"]["error"]
    assert "resume_with" in result and "stay down" in result["hint"] and "still held" not in result["hint"]
    # the named step is item 666, step 2: a resume runs it and the 333 items after it (1000 steps)
    resumed, more = run(steps, start_at=result["failed_path"], variables=result["vars"])
    assert len(more) == 1000 and "stopped_by" not in resumed and "failed_at" not in resumed


def test_a_run_under_the_limit_has_no_stopped_by():
    result, calls = run([{"tool": "t"}] * 5)
    assert "stopped_by" not in result and len(calls) == 5


# ---- neal.fun round 4 findings #40 to #47 ----

def _ent(result, tool=None):
    return [e for e in result["completed"] if tool is None or e.get("tool") == tool]


def test_repeat_until_max_seconds_goes_up_to_600_and_the_error_names_it():
    from mcp_stealth_chrome import workflow
    assert workflow.REPEAT_MAX_SECONDS == 600
    ok_steps = [{"repeat_until": {"value": 1, "equals": 1}, "max_seconds": 600, "steps": [{"tool": "t"}]}]
    result, calls = run(ok_steps)
    assert len(calls) == 1 and "failed_at" not in result
    bad = [{"repeat_until": {"value": 1, "equals": 1}, "max_seconds": 601, "steps": [{"tool": "t"}]}]
    result, calls = run(bad)
    assert calls == []
    error = result["failure_context"]["error"]
    assert "max_seconds" in error and "600" in error and "601" in error


def test_the_time_limit_failure_names_max_seconds_and_its_cap():
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "max_seconds": 0.05,
              "steps": [{"tool": "slow"}]}]

    def slow(args):
        time.sleep(0.02)
        return "ok"
    result, _ = run(steps, {"slow": slow}, output="full")
    error = _entry(result)["error"]
    assert "max_seconds 0.05" in error and "max_seconds up to 600" in error and "never met" in error


def test_continue_on_error_covers_a_substitution_error():
    steps = [{"tool": "get", "save_as": "p", "continue_on_error": True},
             {"tool": "use", "args": {"x": "${p.bbox.x}"}, "continue_on_error": True},
             {"tool": "after"}]
    result, calls = run(steps, {"get": "Error: no region"}, output="full")
    assert [c[0] for c in calls] == ["get", "after"]
    use = _ent(result, "use")[0]
    assert use["ignored"] is True and use["ok"] is False and "bbox" in use["error"]
    assert "failed_at" not in result and "failed_count" not in result


def test_continue_on_error_covers_an_unknown_tool_and_a_raised_error():
    steps = [{"tool": "forbidden", "continue_on_error": True},
             {"tool": "boom", "continue_on_error": True},
             {"tool": "after"}]
    result, calls = run(steps, {"boom": RuntimeError("cdp gone")}, output="full")
    assert [c[0] for c in calls] == ["boom", "after"]
    assert all(e.get("ignored") for e in result["completed"][:2])
    assert "failed_at" not in result


def test_continue_on_error_on_a_block_covers_its_inner_steps():
    inner_fail = {"tool": "bad"}
    for block in (
        {"repeat_until": {"value": "${n}", "gte": 2}, "steps": [{"tool": "bump", "save_as": "n"}, inner_fail],
         "continue_on_error": True},
        {"foreach": [1, 2], "steps": [inner_fail], "continue_on_error": True},
        {"if": {"value": 1, "equals": 1}, "then": [inner_fail], "continue_on_error": True},
    ):
        result, calls = run([block, {"tool": "after"}], {"bump": _counter(), "bad": "Error: nope"}, output="full")
        assert calls[-1][0] == "after", block
        assert "failed_at" not in result and "failed_count" not in result, block
        assert any(e.get("tool") == "bad" and e.get("ignored") for e in result["completed"]), block


def test_without_continue_on_error_an_inner_failure_still_stops_the_run():
    result, calls = run([{"foreach": [1, 2], "steps": [{"tool": "bad"}]}, {"tool": "after"}],
                        {"bad": "Error: nope"})
    assert [c[0] for c in calls] == ["bad"] and result["failed_at"] == 0


def test_a_failure_inside_a_forgiving_block_is_counted_as_ignored_in_the_tally():
    result, _ = run([{"foreach": [1, 2], "steps": [{"tool": "bad"}], "continue_on_error": True}],
                    {"bad": "Error: nope"}, output="summary")
    assert result["counts"]["ignored"] == 2 and result["counts"]["failed"] == 0
    assert result["counts"]["by_tool"]["bad"]["ignored"] == 2
    assert "failed_at" not in result


def test_a_nested_index_resolves_one_level_and_only_as_data():
    data = {"a": [{"x": 5}, {"x": 7}], "i": 1, "s": "0"}
    assert interpolate("${a[${i}].x}", data) == 7
    assert interpolate("v=${a[${i}].x}!", data) == "v=7!"
    assert interpolate("${a[${s}].x}", data) == 5
    assert interpolate({"k": ["${a[${i}]}"]}, data) == {"k": [{"x": 7}]}


@pytest.mark.parametrize("ref,data", [
    ("${a[${i}].x}", {"a": [{"x": 1}], "i": "name"}),
    ("${a[${i}].x}", {"a": [{"x": 1}], "i": 1.5}),
    ("${a[${i}].x}", {"a": [{"x": 1}], "i": True}),
    ("${a[${i}].x}", {"a": [{"x": 1}]}),
    ("${a[${b[${c}]}]}", {"a": [1], "b": [0], "c": 0}),
])
def test_a_nested_index_that_cannot_be_read_is_a_clear_workflow_error(ref, data):
    with pytest.raises(WorkflowError) as caught:
        interpolate(ref, data)
    assert "Traceback" not in str(caught.value)
    assert any(word in str(caught.value) for word in ("whole number", "unknown variable", "one level"))


def test_a_nested_index_in_a_run_fails_the_step_with_a_message_not_a_python_error():
    result, calls = run([{"tool": "t", "args": {"x": "${a[${i}].x}"}}], variables={"a": [], "i": "no"})
    assert calls == []
    error = result["failure_context"]["error"]
    assert "whole number" in error and "TypeError" not in error and "Error:" not in error[:6]


@pytest.mark.parametrize("step,named", [
    ({"repeat_until": {"value": 1, "equals": 1}, "steps": [{"tool": "t"}], "timeout_ms": 5000}, "timeout_ms"),
    ({"repeat_until": {"value": 1, "equals": 1}, "steps": [{"tool": "t"}], "max_rounds": 5}, "max_rounds"),
    ({"tool": "t", "on_error": "continue"}, "on_error"),
    ({"foreach": [1], "steps": [{"tool": "t"}], "max_iterations": 3}, "max_iterations"),
    ({"if": {"value": 1, "equals": 1}, "then": [{"tool": "t", "arguments": {}}]}, "arguments"),
])
def test_an_unknown_step_key_is_refused_before_anything_runs(step, named):
    with pytest.raises(WorkflowError) as caught:
        run([{"tool": "first"}, step])
    assert named in str(caught.value) and "nothing ran" in str(caught.value)


def test_an_unknown_step_key_raises_naming_the_valid_keys_for_that_kind():
    with pytest.raises(WorkflowError) as caught:
        asyncio.run(run_workflow(
            [{"tool": "first"}, {"repeat_until": {"value": 1, "equals": 1}, "steps": [{"tool": "t"}],
                                 "timeout_ms": 5000}],
            lambda t, a: None, lambda n: True))
    message = str(caught.value)
    assert "timeout_ms" in message and "step 1 (repeat_until)" in message
    assert "max_iterations" in message and "max_seconds" in message and "continue_on_error" in message
    assert "nothing ran" in message and "in seconds" in message


def test_every_documented_step_key_is_accepted():
    steps = [
        {"tool": "t", "args": {}, "save_as": "x", "label": "l", "continue_on_error": True},
        {"foreach": [1], "as": "r", "steps": [{"tool": "t"}], "label": "l", "continue_on_error": False},
        {"repeat_until": {"value": 1, "equals": 1}, "steps": [{"tool": "t"}], "max_iterations": 3,
         "max_seconds": 5, "check_first": False, "save_as": "loop", "label": "l", "continue_on_error": True},
        {"if": {"value": 1, "equals": 1}, "then": [{"tool": "t"}], "else": [{"tool": "t"}], "label": "l"},
    ]
    result, _ = run(steps)
    assert "failed_at" not in result


def test_an_unknown_key_inside_a_branch_is_found_too():
    with pytest.raises(WorkflowError) as caught:
        asyncio.run(run_workflow(
            [{"if": {"value": 1, "equals": 2}, "then": [], "else": [{"tool": "t", "on_error": "x"}]}],
            lambda t, a: None, lambda n: True))
    assert "step 0.0" in str(caught.value)


@pytest.mark.parametrize("spec,words", [
    ({"js": "window.n >= 3"}, ['"gte": 3', "save_as"]),
    ({"value": "${n}"}, ['"gte": 3', "exactly one operator"]),
    ({"value": "${n}", "gte": 3, "lt": 9}, ['"gte": 3', "exactly one operator"]),
    ({"value": "${n}", "bigger": 3}, ['"gte": 3', "unknown condition operator"]),
])
def test_a_bad_condition_error_carries_a_working_example(spec, words):
    with pytest.raises(WorkflowError) as caught:
        condition(spec, {"n": 1})
    for word in words:
        assert word in str(caught.value), str(caught.value)
    assert condition({"value": "${n}", "gte": 3}, {"n": 3}) is True  # the example in the message works


def test_press_key_in_a_repeat_until_is_not_verified_and_says_so():
    steps = [{"repeat_until": {"value": "${n}", "gte": 2}, "steps": [
        {"tool": "bump", "save_as": "n"}, {"tool": "press_key", "args": {"key": "ArrowLeft"}}]}]
    seen = []

    def press(args):
        seen.append(args)
        return "pressed ArrowLeft - sent to <body>; effect not checked (verify=False)"
    result, calls = run(steps, {"bump": _counter(), "press_key": press}, output="full")
    assert seen and all(a["verify"] is False for a in seen)
    pressed = _ent(result, "press_key")[0]
    assert pressed["result"].endswith("not verified: inside repeat_until (verify=True checks it)")


def test_press_key_in_a_repeat_until_keeps_a_verify_the_step_names():
    steps = [{"repeat_until": {"value": 1, "equals": 1}, "steps": [
        {"tool": "press_key", "args": {"key": "a", "verify": True}}]}]
    seen = []
    result, _ = run(steps, {"press_key": lambda a: seen.append(a) or "pressed a"}, output="full")
    assert seen == [{"key": "a", "verify": True}]
    assert "not verified" not in _ent(result, "press_key")[0]["result"]


def test_press_key_outside_a_repeat_until_is_left_as_it_is():
    seen = []
    steps = [{"tool": "press_key", "args": {"key": "a"}},
             {"foreach": [1], "steps": [{"tool": "press_key", "args": {"key": "b"}}]},
             {"repeat_until": {"value": 1, "equals": 1}, "steps": [{"tool": "t"}]},
             {"tool": "press_key", "args": {"key": "c"}}]
    result, _ = run(steps, {"press_key": lambda a: seen.append(a) or "pressed"}, output="full")
    assert seen == [{"key": "a"}, {"key": "b"}, {"key": "c"}]
    assert all("not verified" not in e.get("result", "") for e in result["completed"])


def test_wait_and_click_in_a_repeat_until_is_not_verified_and_says_so():
    steps = [{"repeat_until": {"value": "${n}", "gte": 2}, "steps": [
        {"tool": "bump", "save_as": "n"}, {"tool": "wait_and_click", "args": {"selector": "#a"}}]},
        {"tool": "wait_and_click", "args": {"selector": "#b"}},
        {"repeat_until": {"value": 1, "equals": 1}, "steps": [
            {"tool": "wait_and_click", "args": {"selector": "#c", "verify": True}}]}]
    seen = []

    def click(args):
        seen.append(args)
        return "clicked (1,1)"
    result, _ = run(steps, {"bump": _counter(), "wait_and_click": click}, output="full")
    inside = [a for a in seen if a["selector"] == "#a"]
    assert inside and all(a["verify"] is False for a in inside)
    assert {"selector": "#b"} in seen  # outside a loop: untouched
    assert {"selector": "#c", "verify": True} in seen  # a verify the step names is kept
    ents = _ent(result, "wait_and_click")
    assert ents[0]["result"].endswith("not verified: inside repeat_until (verify=True checks it)")
    assert "not verified" not in ents[-2]["result"] and "not verified" not in ents[-1]["result"]


def test_a_loop_stopped_by_its_bound_names_both_bounds_and_their_most():
    """#50: a worker believed repeat_until stopped at 100 rounds and stacked seven loops."""
    steps = [{"repeat_until": {"value": 1, "equals": 2}, "max_iterations": 3, "steps": [{"tool": "t"}]}]
    error = _entry(run(steps, output="full")[0])["error"]
    assert "max_iterations up to 1000" in error and "max_seconds up to 600" in error


def test_many_checked_key_presses_outside_a_loop_get_a_timing_hint(monkeypatch):
    """#51: press_key's page check costs about 1 s a key where the page does not react; a foreach of
    them took minutes without saying why."""
    from mcp_stealth_chrome import workflow as wf
    clock = iter(range(0, 10_000_000, 700))
    monkeypatch.setattr(wf.time, "monotonic", lambda: next(clock) / 1000)
    steps = [{"foreach": [1, 2, 3, 4, 5, 6], "as": "i", "steps": [{"tool": "press_key", "args": {"key": "a"}}]}]
    result = run(steps)[0]
    assert "verify=false" in result["timing_hint"] and "6 press_key/wait_and_click calls" in result["timing_hint"]
    steps[0]["steps"][0]["args"]["verify"] = False
    assert "timing_hint" not in run(steps)[0]


def test_the_pre_run_check_leaves_continue_on_error_steps_to_the_run():
    """#61 refuses a bad step before anything runs, but a step or block with continue_on_error asked for
    its failures to be counted and ignored (#46), a refused tool too."""
    steps = [{"tool": "forbidden", "continue_on_error": True}, {"tool": "t"},
             {"foreach": [1], "as": "i", "continue_on_error": True, "steps": [{"tool": "forbidden"}]}]
    result, calls = run(steps, output="full", args_check=lambda tool, args: None)
    assert [c[0] for c in calls] == ["t"] and "failed_at" not in result
    assert sum(1 for e in result["completed"] if e.get("ignored")) == 2
def test_a_null_reference_fails_the_step_that_needs_a_value():
    async def dispatch(tool, args):
        return "Ok"

    def run(value, key="text"):
        return asyncio.run(run_workflow([{"tool": "type", "args": {key: value}}], dispatch, lambda t: True,
                                        variables={"n": None}, no_null=lambda tool, k: k == "text"))
    for value in ("${n}", "say ${n}"):
        out = run(value)
        assert "${n} is null" in json.dumps(out) and "failed_at" in out, out
    assert "failed_at" not in run("${n}", key="optional")      # a null default: left out, as in a direct call
