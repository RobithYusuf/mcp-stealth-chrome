"""webmcp_tools / webmcp_call without a browser: schema check, masking, caps and frame choice."""
import json
from types import SimpleNamespace

from mcp_stealth_chrome import page_mask_tools, presence, server  # noqa: F401  -- registers the tools
from mcp_stealth_chrome.tools import webmcp

SCHEMA = {"type": "object", "required": ["n"], "additionalProperties": False,
          "properties": {"n": {"type": "integer"}, "c": {"type": "string", "enum": ["a", "b"]},
                         "l": {"type": "array", "items": {"type": "object", "required": ["x"]}},
                         "u": {"anyOf": [{"type": "string"}, {"type": "null"}]}}}


def test_arguments_are_checked_against_the_pages_schema():
    ok = {"n": 2, "c": "a", "l": [{"x": 1}], "u": None}
    assert webmcp._problems(SCHEMA, ok) is None
    for bad, said in (({}, "missing n"), ({"n": "2"}, "arguments.n must be integer"),
                      ({"n": True}, "must be integer"), ({"n": 1.5}, "must be integer"),
                      ({"n": 1, "c": "z"}, "one of"), ({"n": 1, "zz": 1}, "does not allow: zz"),
                      ({"n": 1, "l": [{}]}, "arguments.l[0] is missing x"), ({"n": 1, "u": 3}, "anyOf")):
        assert said in webmcp._problems(SCHEMA, bad), bad
    # Keywords it does not read are left to the page.
    assert webmcp._problems({"type": "string", "pattern": "(a+)+$"}, "aaaa!") is None


def test_secrets_are_hidden_also_inside_json_text():
    value = {"token": "sekret-token-123456", "content": [{"text": '{"password":"hunter2hunter2","ok":1}'}],
             "plain": "[3 items]"}
    shown = json.dumps(webmcp._masked(value))
    assert "sekret-token-123456" not in shown and "hunter2hunter2" not in shown
    assert webmcp._masked(value)["plain"] == "[3 items]"


def _page(tools):
    page = webmcp._Page(None)
    page.frames = {"f1": {"origin": "https://a.test"}, "f2": {"origin": "https://b.test"}}
    page.tools = {str(i): t for i, t in enumerate(tools)}
    return page


def test_page_text_is_capped_in_the_list():
    long = "y" * 50_000
    schema = {"type": "object", "properties": {"p": {"type": "string", "description": long}}}
    page = _page([{"name": long, "description": long, "inputSchema": schema, "frameId": "f1"}
                  for _ in range(webmcp.LIST_CAP + 5)])
    listed = webmcp._listed(page)
    assert len(listed) == webmcp.LIST_CAP and len(json.dumps(listed[0])) < 1500
    assert listed[0]["input_schema"]["properties"] == ["p"]
    assert len(webmcp._capped_result({"a": long})) < webmcp.RESULT_CAP + 60


def test_a_name_in_two_frames_needs_the_frame():
    page = _page([{"name": "t", "frameId": "f1"}, {"name": "t", "frameId": "f2"}])
    tool, why = webmcp._pick(page, "t", None)
    assert tool is None and "https://a.test" in why and "nothing was called" in why
    assert webmcp._pick(page, "t", "https://b.test/")[0]["frameId"] == "f2"
    assert webmcp._pick(page, "t", "f1")[0]["frameId"] == "f1"
    assert "frame_id" not in webmcp._listed(page)[0]  # two origins: the origin tells them apart
    page.frames["f2"] = {"origin": "https://a.test"}
    assert [e["frame_id"] for e in webmcp._listed(page)] == ["f1", "f2"]
    assert webmcp._pick(page, "nope", None)[0] is None


def test_the_call_is_gated_as_a_script_and_held_by_the_person(monkeypatch):
    assert "webmcp_call" in page_mask_tools.SCRIPT_TOOLS
    assert not {"webmcp_call", "webmcp_tools"} & set(presence.WHILE_PERSON_HOLDS)
    held = SimpleNamespace(alive=lambda: True, held=lambda: True, read_control=dict, write=lambda **_: None)
    monkeypatch.setattr(presence, "_handle", lambda _browser: held)
    assert "took over" in presence.refusal("webmcp_call", object())
