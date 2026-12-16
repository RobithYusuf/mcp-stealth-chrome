"""wait_and_click and per-step elapsed time, without a browser (the real-Chrome side is in
test_wait_and_click_e2e.py)."""
import asyncio
import re

import pytest

from mcp_stealth_chrome import humanize, server
from mcp_stealth_chrome.state import BrowserState
from mcp_stealth_chrome.tools import batch, interaction
from mcp_stealth_chrome.workflow import run_workflow


def test_button_mask_is_what_cdp_wants():
    assert [humanize.button_mask(b) for b in ("left", "right", "middle")] == [1, 2, 4]
    assert [humanize.button_mask(b, released=True) for b in ("left", "right", "middle")] == [0, 0, 0]


@pytest.mark.parametrize("kwargs,word", [
    ({}, "exactly one"),
    ({"selector": "#a", "expression": "1"}, "exactly one"),
    ({"selector": "  "}, "empty"),
    ({"selector": "#a", "button": "back"}, "button"),
    ({"selector": "#a", "timeout": 0}, "timeout"),
    ({"selector": "#a", "timeout": True}, "timeout"),
    ({"selector": "#a", "poll_ms": 1}, "poll_ms"),
])
def test_arguments_are_checked_before_anything_runs(kwargs, word):
    out = asyncio.run(interaction.wait_and_click(**kwargs))
    assert out.startswith("Error: wait_and_click:") and word in out, out


def test_it_is_a_workflow_and_batch_step():
    assert "wait_and_click" in server._workflow_tool_names()


def test_every_workflow_step_reports_its_elapsed_ms():
    async def dispatch(tool, args):
        await asyncio.sleep(0.03)
        if tool == "bad":
            raise RuntimeError("boom")
        return "ok"

    result = asyncio.run(run_workflow(
        [{"tool": "a"}, {"tool": "bad", "continue_on_error": True}, {"tool": "b"}],
        dispatch, allowed=lambda name: True, stop_on_error=False))
    steps = result["completed"]
    assert [e["tool"] for e in steps] == ["a", "bad", "b"]
    assert all(isinstance(e["ms"], int) and e["ms"] >= 25 for e in steps), steps


def test_every_batch_line_ends_with_its_elapsed_ms(monkeypatch):
    async def slow(**_kw):
        await asyncio.sleep(0.03)
        return "clicked"

    async def broken(**_kw):
        raise RuntimeError("boom")

    async def no_tripwire(previous, tool):
        return None

    monkeypatch.setattr(server, "_register_workflow_tools", lambda: None)
    monkeypatch.setattr(server, "_WORKFLOW_TOOLS", {"click": slow, "hover": broken})
    monkeypatch.setattr(server, "_inner_arguments_error", lambda tool, args: None)
    monkeypatch.setattr(server, "_tripwire_step", no_tripwire)
    monkeypatch.setattr(BrowserState, "browser", None)
    out = asyncio.run(batch.batch_actions([{"type": "click"}, {"type": "hover"}]))
    lines = out.splitlines()
    assert re.fullmatch(r"\[0\] click: clicked \((\d+) ms\)", lines[1]) and int(
        re.search(r"\((\d+) ms\)", lines[1]).group(1)) >= 25, lines
    assert re.fullmatch(r"\[1\] hover: ERR boom \(\d+ ms\)", lines[2]), lines
    assert lines[0] == "2 actions, 1 failed", lines
