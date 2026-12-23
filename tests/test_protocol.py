"""What only shows over the protocol, needing no browser: FastMCP parses arguments and the
client validates results, and calling a tool function directly skips both."""
import http.server
import json
import threading
import time

import pytest

from _protocol import Client
from test_registry import EXPECTED_COUNT, LISTED_COUNT
from mcp_stealth_chrome import helpers


class _Echo(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *_args):
        pass

    def _send(self, body: str, ctype="application/json", extra=()):
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        for key, value in extra:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        _Echo.seen.append(body)
        self._send("{}")

    def do_GET(self):
        if self.path.startswith("/long-json"):
            body = json.dumps({"token": "fixture-marker", "public": "visible", "pad": "x" * 30000})
            return self._send(body[:-1] if self.path.endswith("broken") else body)
        if self.path.startswith("/hang"):
            import time
            time.sleep(2)
        if self.path.startswith("/go"):
            self.send_response(302)
            self.send_header("Location", "/tokens?access_token=SYNTHURLSECRET")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send(json.dumps({
            "ok": True, "token": "SYNTHBODYSECRET",
            "auth": {"value": "SYNTHNESTEDSECRET"},
            "session": {"user": "budi", "token": "SYNTHSESSIONSECRET"},
        }), extra=[("Set-Cookie", "s=SYNTHCOOKIESECRET; Path=/")])


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    yield client
    client.close()


@pytest.mark.parametrize("value", ['{"a":1}', "[1]", "null", "true", "123"])
def test_text_that_looks_like_json_reaches_the_tool_unchanged(mcp, base, value):
    """http_request(data=...) failed validation or lost the body: see patches.py."""
    reply = mcp.call("http_request", url=f"{base}/x", method="POST", data=value)
    assert not reply.failed, reply.text
    assert _Echo.seen[-1] == value


def test_export_curl_form_of_json_body_works_with_session_tool(mcp, base):
    reply = mcp.call("http_request_with_session", url=f"{base}/x", method="POST", data='{"a":1}')
    assert not reply.failed, reply.text
    assert _Echo.seen[-1] == '{"a":1}'


def _listed_tools(mcp):
    import asyncio
    return asyncio.run_coroutine_threadsafe(mcp.session.list_tools(), mcp._loop).result(30).tools


def test_tool_profile_filters_discovery_but_not_calls(base):
    """Profiles affect list_tools only: protocol calls can still reach hidden tools."""
    from mcp_stealth_chrome.tool_groups import GROUPS
    client = Client(env={"MCP_STEALTH_TOOLS": "core"})
    try:
        names = {tool.name for tool in _listed_tools(client)}
        assert names == GROUPS["core"]
        # Comparing with the mapping alone would miss a broken handoff in the mapping itself.
        assert {"request_human_help", "wait_for_human"} <= names
        assert {"click_and_wait", "describe_page", "wait_for", "smart_fill"} <= names
        assert {"dialog_handle", "fedcm_dialog", "tab_new", "browser_recover"} <= names
        from mcp_stealth_chrome import server
        assert "use wait_for, or navigate again" in server._nav_commit_timeout_message("navigate", {})
        source = __import__("inspect").getsource(server._launch_explicit_profile)
        assert "Correct or omit user_data_dir" in source
        hidden = client.call("http_request", url=f"{base}/x")
        assert not hidden.failed, hidden.text
        status = client.call("server_status").json()["tools"]
        assert status["listed"] == len(GROUPS["core"])
        assert status["hidden"] == LISTED_COUNT - len(GROUPS["core"])
        assert status["source"] == "env MCP_STEALTH_TOOLS"
    finally:
        client.close()


def test_bad_tool_profile_falls_back_to_all_with_note():
    client = Client(env={"MCP_STEALTH_TOOLS": "core,not-a-group"})
    try:
        listed = _listed_tools(client)
        assert len(listed) == LISTED_COUNT
        status = client.call("server_status").json()["tools"]
        assert status["listed"] == LISTED_COUNT
        assert status["hidden"] == 0
        assert "not valid, ignored" in status["note"]
    finally:
        client.close()


def _invalid_other_argument(tool, keep: str) -> dict | None:
    """A wrong value for another argument, so validation stops the call before the tool runs."""
    for name, prop in tool.inputSchema.get("properties", {}).items():
        kinds = {prop.get("type")} | {a.get("type") for a in prop.get("anyOf", [])}
        if name != keep and "string" not in kinds and kinds & {"integer", "number", "boolean", "array", "object"}:
            return {name: "not-valid"}
    return None


def test_every_optional_text_parameter_takes_json_looking_text(mcp):
    """Validation only: each call is stopped by another bad argument, so nothing runs, and the
    one question is whether the text parameter was reported as invalid too."""
    from mcp_stealth_chrome.server import mcp as server
    checked = 0
    for tool in _listed_tools(mcp):
        # The tool's own schema: the listed one shows an optional text as plain text.
        for name, prop in server._tool_manager.get_tool(tool.name).parameters.get("properties", {}).items():
            if not any(a.get("type") == "string" for a in prop.get("anyOf", [])):
                continue
            stop = _invalid_other_argument(tool, name)
            if stop is None:
                continue
            reply = mcp.call(tool.name, _timeout=20, **{name: "[1]"}, **stop)
            assert reply.is_error, f"{tool.name} ran: {reply.text[:120]}"
            if any(a.get("type") == "object" for a in prop["anyOf"]):
                # words or an object (screenshot's region): a JSON object sent as text must still be
                # parsed, so "[1]" reaches validation as a list. It is refused either way.
                assert "input_value=[1]" in reply.text, f"{tool.name}.{name}: {reply.text[:300]}"
            elif any("enum" in a for a in prop["anyOf"]):
                # A fixed set of words refuses "[1]" either way: it must reach validation as the
                # text sent, not as a list ("null" became None and read as "left out").
                assert "input_value='[1]'" in reply.text, f"{tool.name}.{name}: {reply.text[:300]}"
            else:
                assert f"\n{name}\n" not in reply.text, f"{tool.name}.{name}: {reply.text[:200]}"
            checked += 1
    assert checked >= 100


def test_descriptions_are_clean_on_every_listed_tool(mcp):
    # The tool count is pinned in test_registry; here we only guard description hygiene.
    tools = _listed_tools(mcp)
    assert all("⭐" not in (t.description or "") for t in tools)
    assert not [t.name for t in tools if "removed v0.2.0" in (t.description or "")]


def test_compat_patch_is_reported(mcp):
    patches = mcp.call("server_status").json()["compat_patches"]
    assert "fastmcp_keeps_text" in patches["applied"] and patches["healthy"]


def test_file_url_is_refused(mcp, tmp_path):
    secret = tmp_path / "s.txt"
    secret.write_text("SYNTHLOCALFILE")
    for tool in ("http_request", "http_request_with_session"):
        reply = mcp.call(tool, url=f"file://{secret}")
        assert reply.failed and "SYNTHLOCALFILE" not in reply.text, reply.text


def test_http_request_hides_credentials_in_body_and_url(mcp, base):
    reply = mcp.call("http_request", url=f"{base}/go")
    assert not reply.failed, reply.text
    for secret in ("SYNTHURLSECRET", "SYNTHBODYSECRET", "SYNTHNESTEDSECRET", "SYNTHSESSIONSECRET", "SYNTHCOOKIESECRET"):
        assert secret not in reply.text, secret
    assert "budi" in reply.text
    shown = mcp.call("http_request", url=f"{base}/go", reveal_values=True)
    assert "SYNTHURLSECRET" in shown.text and "SYNTHBODYSECRET" in shown.text


@pytest.mark.parametrize("mode", ["text", "auto", "json"])
@pytest.mark.parametrize("broken", [False, True])
def test_long_json_is_masked_before_preview(mcp, base, mode, broken):
    url = f"{base}/long-json" + ("/broken" if broken else "")
    reply = mcp.call("http_request", url=url, return_mode=mode, use_browser_cookies=False)
    assert not reply.failed and "fixture-marker" not in reply.text
    if broken:
        assert "could not be safely masked" in reply.text and "chars" in reply.text
    else:
        assert "visible" in reply.text and "truncated" in reply.text


def test_pending_and_status_hide_the_url_token(mcp, base):
    reply = mcp.call("http_request", url=f"{base}/hang?access_token=SYNTHPENDING", timeout=10, wait_timeout=0.1)
    assert "SYNTHPENDING" not in reply.text and "still running" in reply.text
    assert reply.text.startswith("Error: Next: http_request_status(")
    assert "may still complete" in reply.text and "do not resend" in reply.text
    listing = mcp.call("http_request_status")
    assert "SYNTHPENDING" not in listing.text and "access_token=" in listing.text


def test_mask_url_leaves_ordinary_parameters_alone():
    assert helpers.mask_url("https://x.test/?q=%FF&access_token=S&b=c%20d") == \
        "https://x.test/?q=%FF&access_token=***&b=c%20d"
    assert helpers.mask_url("https://x.test/?q=%FF&b=1") == "https://x.test/?q=%FF&b=1"


def test_secret_key_hides_what_is_under_it_except_session():
    masked = json.loads(helpers.mask_body(json.dumps({
        "token": {"value": "S1"}, "credentials": ["S2", {"x": "S3"}],
        "session": {"user": "budi", "password": "S4"},
    })))
    text = json.dumps(masked)
    assert not any(s in text for s in ("S1", "S2", "S3", "S4"))
    assert masked["session"]["user"] == "budi"


def test_server_status_says_whether_the_os_cursor_backend_can_run(mcp):
    """A missing [os-cursor] extra showed only when solve_turnstile_oscursor was called."""
    from mcp_stealth_chrome import os_input

    seen = mcp.call("server_status").json()["os_cursor"]
    available, _reason = os_input.is_available()
    for _ in range(40):
        if seen["available"] is not None:
            break
        assert "still being measured" in seen["detail"], seen
        time.sleep(0.25)
        seen = mcp.call("server_status").json()["os_cursor"]
    assert seen["available"] is available and seen["detail"], seen


def test_first_server_status_is_fast_and_never_a_timeout():
    """Right after a start, a 3 s probe racing profile_gc and the Dock check answered
    "not measured (TimeoutError)". The first answer is a measurement or says it is under way."""
    client = Client()
    try:
        reply = client.call("server_status")
        cursor = reply.json()["os_cursor"]
        assert "not measured" not in cursor["detail"] and "Timeout" not in cursor["detail"], cursor
        assert cursor["available"] is not None or "still being measured" in cursor["detail"], cursor
        assert reply.seconds < 2.5, reply.seconds
    finally:
        client.close()


def test_form_introspect_uses_selector_and_refuses_conflicting_aliases(mcp):
    for arguments in ({"selector": "#f"}, {"form_selector": "#f"}, {"selector": "#f", "form_selector": "#f"}):
        reply = mcp.call("form_introspect", **arguments)
        assert "does not take 'selector'" not in reply.text
    for arguments in (
        {"selector": "#f", "form_selector": "#t"},
        {"selector": "", "form_selector": "#f"},
        {"selector": "#f", "form_selector": ""},
    ):
        reply = mcp.call("form_introspect", **arguments)
        assert reply.failed and "differ" in reply.text


def test_navigate_timeout_validation_and_batch_alias():
    import asyncio
    from mcp_stealth_chrome import server
    from mcp_stealth_chrome.tools import batch

    async def call_navigate(value):
        return await server.navigate("http://127.0.0.1:1/", timeout=value)

    for value in (0, -1, float("inf"), float("nan")):
        reply = asyncio.run(call_navigate(value))
        assert reply.startswith("Error: navigate: timeout must be") and "greater than 0" in reply
    reply = asyncio.run(call_navigate(301))
    assert reply == "Error: navigate: timeout must be at most 300 seconds"
    tool, args = batch._batch_action_call({"type": "navigate", "url": "http://127.0.0.1:1/", "timeout": 0})
    assert tool == "navigate" and args["timeout"] == 0
    reply = asyncio.run(server.navigate(**args))
    assert reply.startswith("Error: navigate: timeout must be")

def test_an_unknown_argument_is_refused_naming_it_and_the_valid_ones(mcp):
    """screenshot(path=..., quality=45) used to save shot-<ts>.png with no word about `path`:
    FastMCP's argument model ignores names it does not know, on every tool."""
    reply = mcp.call("screenshot", path="/tmp/x.jpg", quality=45)
    assert reply.failed, reply.text
    assert "'path'" in reply.text and "filename" in reply.text and "nothing was done" in reply.text
    # The check runs before the tool: a tool with a side effect does nothing.
    reply = mcp.call("http_request", url="http://127.0.0.1:9/x", methd="POST")
    assert reply.failed and "'methd'" in reply.text and "method" in reply.text, reply.text
    assert "server_reached" not in reply.text


def test_every_tool_still_takes_every_argument_it_advertises(mcp):
    """The check reads each tool's advertised schema, so no name a tool takes is refused."""
    import asyncio
    from mcp_stealth_chrome._app import unknown_arguments_error
    tools = asyncio.run_coroutine_threadsafe(mcp.session.list_tools(), mcp._loop).result(30).tools
    assert len(tools) == LISTED_COUNT  # every listed tool came over the protocol
    from mcp_stealth_chrome.server import mcp as server
    for listed in tools:
        tool = server._tool_manager.get_tool(listed.name)
        names = dict.fromkeys(listed.inputSchema.get("properties") or {}, 1)
        assert unknown_arguments_error(listed.name, tool, names) is None, listed.name
        assert unknown_arguments_error(listed.name, tool, {**names, "zz_unknown": 1})
    # Arguments 0.22.0 added reach their tools through the check.
    for name, arg in (("upload_file", "drop"), ("clone_chrome_profile", "keep_site_data")):
        tool = server._tool_manager.get_tool(name)
        assert unknown_arguments_error(name, tool, {arg: True}) is None, (name, arg)


def _schema_titles(node, path=""):
    """Every "title" annotation of a schema, by the same walk the server's own function makes."""
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        if key == "title" and isinstance(value, str):
            yield path or "/"
        elif key in ("properties", "$defs", "definitions", "patternProperties") and isinstance(value, dict):
            for name, child in value.items():
                yield from _schema_titles(child, f"{path}/{key}/{name}")
        elif key in ("anyOf", "oneOf", "allOf", "prefixItems") and isinstance(value, list):
            for index, child in enumerate(value):
                yield from _schema_titles(child, f"{path}/{key}/{index}")
        elif key in ("items", "additionalProperties", "not"):
            yield from _schema_titles(value, f"{path}/{key}")


def test_listed_schemas_carry_no_made_up_titles_and_lose_nothing_else(mcp):
    """pydantic titles every property after its own name ("Js Fallback"). A client hands the input
    schema to its model, and those titles were 30% of it. What a client lists has none, and is
    otherwise the tool's own schema: every name, type, default and required list."""
    from mcp_stealth_chrome._app import without_null_choice, without_titles
    from mcp_stealth_chrome.server import mcp as server
    listed = _listed_tools(mcp)
    with_title = {tool.name: where for tool in listed
                  for where in [list(_schema_titles(tool.inputSchema)) + list(_schema_titles(tool.outputSchema or {}))]
                  if where}
    assert with_title == {}
    for tool in listed:
        own = server._tool_manager.get_tool(tool.name)
        assert list(_schema_titles(own.parameters)), tool.name  # the tool's own schema is untouched
        assert tool.inputSchema == without_null_choice(without_titles(own.parameters)), tool.name
        assert list(tool.inputSchema.get("properties") or {}) == list(own.parameters.get("properties") or {})
        assert tool.inputSchema.get("required") == own.parameters.get("required"), tool.name
        assert tool.outputSchema["required"] == ["result"], tool.name
    # A call still passes the client's check of the reply against the listed output schema.
    assert "version" in mcp.call("server_status").text


def test_only_a_schemas_own_title_goes():
    from mcp_stealth_chrome._app import without_titles
    schema = {
        "title": "saveArguments", "type": "object", "required": ["title"],
        "properties": {
            "title": {"title": "Title", "type": "string"},                      # a property CALLED title
            "meta": {"title": "Meta", "type": "object", "default": {"title": "kept: a value"},
                     "examples": [{"title": "kept too"}]},
            "kind": {"title": "Kind", "enum": ["title", "body"], "const": "title"},
            "tags": {"title": "Tags", "type": "array", "items": {"title": "Tag", "type": "string"}},
            "when": {"title": "When", "anyOf": [{"title": "Seconds", "type": "number"}, {"type": "null"}]},
            "ref": {"$ref": "#/$defs/Step"},
            "free": {"type": "object", "additionalProperties": {"title": "Value", "type": "integer"}},
            "open": {"type": "object", "additionalProperties": True},
        },
        "$defs": {"Step": {"title": "Step", "type": "object", "properties": {"title": {"title": "Title", "type": "string"}}}},
    }
    before = repr(schema)
    assert without_titles(schema) == {
        "type": "object", "required": ["title"],
        "properties": {
            "title": {"type": "string"},
            "meta": {"type": "object", "default": {"title": "kept: a value"}, "examples": [{"title": "kept too"}]},
            "kind": {"enum": ["title", "body"], "const": "title"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "when": {"anyOf": [{"type": "number"}, {"type": "null"}]},
            "ref": {"$ref": "#/$defs/Step"},
            "free": {"type": "object", "additionalProperties": {"type": "integer"}},
            "open": {"type": "object", "additionalProperties": True},
        },
        "$defs": {"Step": {"type": "object", "properties": {"title": {"type": "string"}}}},
    }
    assert repr(schema) == before  # a new object: the tool's own schema is not changed
    assert without_titles(None) is None


def test_an_optional_parameter_is_listed_by_its_type_and_null_still_works(mcp):
    from mcp_stealth_chrome._app import without_null_choice
    null = {"type": "null"}
    schema = {"type": "object", "properties": {
        "one": {"anyOf": [{"type": "string", "enum": ["a"]}, null], "default": None, "description": "d"},
        "two": {"anyOf": [{"type": "boolean"}, {"type": "string"}, null], "default": None},
        "real_null": {"anyOf": [{"type": "integer"}, null], "default": 5},
        "needed": {"anyOf": [{"type": "integer"}, null]}, "plain": {"type": "string", "default": ""}}}
    before = repr(schema)
    out = without_null_choice(schema)["properties"]
    assert out["one"] == {"type": "string", "enum": ["a"], "description": "d"}
    assert out["two"] == {"anyOf": [{"type": "boolean"}, {"type": "string"}]}
    assert all(out[name] == schema["properties"][name] for name in ("real_null", "needed", "plain"))
    assert repr(schema) == before
    # Over a real client: an explicit null is the same as leaving the argument out.
    # (On a machine with no Chrome profile both say so, as an error of the tool's own.)
    reply, without = mcp.call("list_chrome_profiles", browser=None), mcp.call("list_chrome_profiles")
    assert "validation" not in reply.text.lower() and reply.failed == without.failed, reply.text[:300]


def test_listed_descriptions_carry_no_docstring_indentation(mcp):
    """FastMCP hands on the raw docstring, so every line after the first began with the four
    spaces of its function body (9% of all description text). What a client lists has the common
    indentation removed and nothing else: an argument's continuation lines stay indented under it."""
    import inspect
    from mcp_stealth_chrome.server import mcp as server
    listed = _listed_tools(mcp)
    indented_before = 0
    for tool in listed:
        own = server._tool_manager.get_tool(tool.name).description or ""
        assert tool.description == inspect.cleandoc(own), tool.name
        assert tool.description.split() == own.split(), tool.name  # the same words, in the same order
        later = [line for line in tool.description.splitlines()[1:] if line.strip()]
        assert not later or min(len(line) - len(line.lstrip(" ")) for line in later) == 0, tool.name
        indented_before += own != tool.description
    assert indented_before > 100  # the raw docstrings really were indented
    launch = next(tool for tool in listed if tool.name == "browser_launch").description
    assert "\nkeep_alive: " in launch and "\n    not Windows)." in launch


def test_workflow_run_takes_its_output_mode_and_a_sleep_step(mcp):
    """output is a Literal: over a real client "failures" reaches the tool and a mode it does not
    know is refused. A sleep step needs no browser, and is no tool of its own."""
    steps = [{"tool": "sleep", "args": {"seconds": 0}}]
    reply = mcp.call("workflow_run", steps=steps, output="failures")
    assert not reply.failed, reply.text
    doc = json.loads(reply.text)
    assert doc["output"] == "failures" and doc["counts"] == {"steps": 1, "ok": 1, "failed": 0, "ignored": 0}
    assert json.loads(mcp.call("workflow_run", steps=steps).text)["output"] == "summary"
    reply = mcp.call("workflow_run", steps=steps, output="brief")
    assert reply.failed and "output" in reply.text, reply.text
    assert mcp.call("sleep", seconds=0).failed
