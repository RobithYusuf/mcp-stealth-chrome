"""console_stop without a browser: the handlers it removes, the Runtime.disable it sends, and what
console_get and get_page_errors say afterwards. The real-Chrome side is test_console_stop_e2e.py."""
import asyncio
import json
from types import SimpleNamespace

import pytest


class _Tab:
    def __init__(self, fail=()):
        self.target = SimpleNamespace(target_id="TAB-STOP-1")
        self.handlers, self.sent, self.fail = {}, [], fail

    def add_handler(self, event_type, handler):
        self.handlers.setdefault(event_type, []).append(handler)

    async def send(self, command):
        request = next(command)
        await asyncio.sleep(0)
        if request["method"] in self.fail:
            raise RuntimeError(f"{request['method']} refused")
        self.sent.append(request["method"])

    async def fire(self, event_type, **fields):
        for handler in list(self.handlers.get(event_type, [])):
            await handler(SimpleNamespace(**fields))


@pytest.fixture()
def srv(monkeypatch):
    from mcp_stealth_chrome import server
    from mcp_stealth_chrome.tools import monitoring

    monkeypatch.setattr(server.BrowserState, "console_logs", [])
    monkeypatch.setattr(server.BrowserState, "page_errors", [])
    monkeypatch.setattr(server.BrowserState, "capture_console", False)
    monkeypatch.setattr(server, "_CONSOLE_ARMED_TAB_IDS", set())
    monkeypatch.setattr(server, "_CONSOLE_STOPPED_TABS", {})
    monkeypatch.setattr(monitoring, "_CONSOLE_CAPTURES", {})
    return server


def _tool(name):
    from mcp_stealth_chrome import server
    return server.mcp._tool_manager._tools[name].fn


def _use(monkeypatch, server, tab):
    monkeypatch.setattr(server.BrowserState, "active_tab", classmethod(lambda cls: tab))
    monkeypatch.setattr(server.BrowserState, "browser", object(), raising=False)


def _log(text):
    return dict(type_="log", args=[SimpleNamespace(value=text)])


def test_stop_removes_handlers_disables_runtime_and_keeps_the_buffer(monkeypatch, srv):
    from mcp_stealth_chrome.server import cdp_runtime

    tab = _Tab()
    _use(monkeypatch, srv, tab)

    async def scenario():
        await _tool("console_start")()
        await tab.fire(cdp_runtime.ConsoleAPICalled, **_log("before"))
        sent_before = len(tab.sent)
        stop = await _tool("console_stop")()
        await tab.fire(cdp_runtime.ConsoleAPICalled, **_log("after"))
        return stop, sent_before, json.loads(await _tool("console_get")()), json.loads(await _tool("get_page_errors")())

    stop, sent_before, got, errs = asyncio.run(scenario())
    assert "Runtime.disable" in tab.sent[sent_before:] and "confirmed on 1" in stop
    assert [m["text"] for m in got["messages"]] == ["before"]
    assert got["attached"] is False and got["capturing"] is False
    assert got["messages_are"] == "captured before console_stop"
    assert "not monitored since " + got["stopped_at"] in got["note"]
    assert errs["attached"] is False and errs["stopped_at"] == got["stopped_at"]
    assert "not monitored since" in errs["note"]
    assert not any(tab.handlers.values()), "a handler is still bound"


def test_stop_says_when_runtime_disable_was_not_confirmed(monkeypatch, srv):
    tab = _Tab()
    _use(monkeypatch, srv, tab)

    async def scenario():
        await _tool("console_start")()
        tab.fail = ("Runtime.disable",)
        return await _tool("console_stop")()

    out = asyncio.run(scenario())
    assert "NOT confirmed" in out and "confirmed on 0" in out
    assert "TAB-STOP" in out and not any(tab.handlers.values())


def test_stop_without_start_says_so_and_start_again_clears_the_stopped_state(monkeypatch, srv):
    tab = _Tab()
    _use(monkeypatch, srv, tab)

    async def scenario():
        first = await _tool("console_stop")()
        await _tool("console_start")()
        await _tool("console_stop")()
        await _tool("console_start")()
        return first, json.loads(await _tool("console_get")())

    first, got = asyncio.run(scenario())
    assert "nothing to stop" in first
    assert got["attached"] is True and "stopped_at" not in got
