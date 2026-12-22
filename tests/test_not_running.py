"""A tool asked for a browser that is gone says how it went, when that is known."""
import asyncio

import pytest

from mcp_stealth_chrome import server as srv
from mcp_stealth_chrome.state import BrowserState

GONE = "instance 'main' was closed at 10:11:12 because its last window was closed (Quit, or closing every window)."


@pytest.mark.parametrize("tool,args", [
    ("navigate", ("https://example.com",)), ("reload", ()), ("go_back", ()), ("tab_new", ()), ("cookie_list", ()),
    ("storage_state_save", ()), ("click", ("e1",)), ("get_url", ())])
@pytest.mark.parametrize("known", [True, False])
def test_the_reason_is_said_by_every_tool(monkeypatch, tool, args, known):
    monkeypatch.setattr(BrowserState, "browser", None)
    monkeypatch.setattr(BrowserState, "window_closed", {BrowserState.current_instance_id: GONE} if known else {})
    fn = srv.mcp._tool_manager.get_tool(tool).fn
    try:
        out = asyncio.run(fn(*args))
    except RuntimeError as exc:
        out = str(exc)
    assert ("closed at 10:11:12" in out) is known and "Browser not running" in out, out
