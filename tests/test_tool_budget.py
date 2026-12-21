"""What a client lists is paid for on every request, so it has a budget; the long text lives in tool_help.

The size checks, the parameter check and the annotations run over a real stdio client, because that is what a
client receives.
"""
import asyncio
import inspect
import json
import re

import pytest

from _protocol import Client
from mcp_stealth_chrome import tool_annotations
from mcp_stealth_chrome.server import mcp
from mcp_stealth_chrome.tool_groups import GROUPS
from mcp_stealth_chrome.tools.tool_help import HELP_DIR

ALL_LIMIT, CORE_LIMIT, TOOL_LIMIT = 160_000, 45_000, 5_000
POINTER = re.compile(r'More: tool_help\("([a-z_]+)"\)$')
ADVICE = 'Keep the description to what a correct call needs and move the detail to assets/tool_help/<tool>.md (read by tool_help).'


@pytest.fixture(scope="module")
def client():
    c = Client(env={"MCP_STEALTH_TOOLS": "all"})
    yield c
    c.close()


@pytest.fixture(scope="module")
def listed(client):
    return asyncio.run_coroutine_threadsafe(client.session.list_tools(), client._loop).result(30).tools


def _size(tool) -> int:
    return len(json.dumps({"name": tool.name, "description": tool.description, "inputSchema": tool.inputSchema},
                          ensure_ascii=False))


def test_the_tool_list_stays_within_its_budget(listed):
    sizes = {tool.name: _size(tool) for tool in listed}
    total = sum(sizes.values())
    core = sum(size for name, size in sizes.items() if name in GROUPS["core"])
    assert total <= ALL_LIMIT, f"the whole list is {total:,} characters (limit {ALL_LIMIT:,}). {ADVICE}"
    assert core <= CORE_LIMIT, f"the core list is {core:,} characters (limit {CORE_LIMIT:,}). {ADVICE}"
    over = {name: size for name, size in sizes.items() if size > TOOL_LIMIT}
    assert not over, f"tools over {TOOL_LIMIT:,} characters: {over}. {ADVICE}"


def test_a_shortened_description_still_names_every_parameter(listed):
    short = [tool for tool in listed if POINTER.search(tool.description or "")]
    assert len(short) >= 70
    for tool in short:
        missing = [name for name in tool.inputSchema.get("properties", {})
                   if not re.search(rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", tool.description)]
        assert not missing, f"{tool.name}: its description no longer names {missing}"


def test_help_files_and_pointers_match(listed):
    pointed = {}
    for tool in listed:
        found = POINTER.search(tool.description or "")
        if found:
            assert found.group(1) == tool.name
            pointed[tool.name] = tool
    files = {path.stem for path in HELP_DIR.glob("*.md")}
    assert files == set(pointed), "every help file needs a `More: tool_help(...)` description and back"


def test_tool_help_over_the_protocol(client):
    full = client.call("tool_help", name="wait_for_pixel")
    assert not full.failed and full.text == (HELP_DIR / "wait_for_pixel.md").read_text(encoding="utf-8")
    plain = client.call("tool_help", name="get_url")
    own = inspect.cleandoc(mcp._tool_manager.get_tool("get_url").description)
    assert plain.text == f"{own}\n\nThat is all there is for get_url."
    typo = client.call("tool_help", name="navigat")
    assert typo.failed and "no tool named 'navigat'" in typo.text and "navigate" in typo.text
    outside = client.call("tool_help", name="../claude-skill/SKILL")
    assert outside.failed and "no tool named" in outside.text


def test_tool_help_runs_during_a_dialog_a_close_and_a_takeover():
    from mcp_stealth_chrome import _app, presence
    assert "tool_help" in _app._RUNS_DESPITE_DIALOG
    assert "tool_help" in _app.RUNS_DURING_A_CLOSE
    assert "tool_help" in presence.WHILE_PERSON_HOLDS
    assert "tool_help" in GROUPS["core"]


def test_every_tool_is_in_exactly_one_annotation_class():
    registered = set(mcp._tool_manager._tools)
    classes = (tool_annotations.READ_ONLY, tool_annotations.ADDITIVE, tool_annotations.DESTRUCTIVE)
    counts = {name: sum(name in group for group in classes) for name in registered | set().union(*classes)}
    assert set(counts) == registered, "an annotation class names a tool that is not registered"
    wrong = {name: n for name, n in counts.items() if n != 1}
    assert not wrong, f"put each tool in exactly one class of tool_annotations.py: {wrong}"
    assert tool_annotations.IDEMPOTENT | tool_annotations.LOCAL <= registered
    assert not tool_annotations.IDEMPOTENT & tool_annotations.READ_ONLY


def test_no_read_only_tool_can_reveal_run_code_or_write_a_named_file():
    for name in tool_annotations.READ_ONLY:
        params = set((mcp._tool_manager.get_tool(name).parameters or {}).get("properties") or ())
        risky = params & {"reveal_values", "allow_on_masked_page", "expression", "filename", "then_key"}
        assert not risky, f"{name} has {risky}: it must not be marked read-only"


def test_the_client_receives_the_annotations(listed):
    hints = {tool.name: tool.annotations for tool in listed}
    assert all(hints.values())
    assert hints["get_text"].readOnlyHint is True
    for name in ("evaluate", "http_request", "navigate", "click", "screenshot", "wait_for_pixel"):
        assert hints[name].readOnlyHint is False, name
    for name in ("profile_cleanup", "clone_chrome_profile", "cookie_delete", "indexeddb_delete", "cache_clear",
                 "browser_recover"):
        assert hints[name].destructiveHint is True and hints[name].readOnlyHint is False, name
