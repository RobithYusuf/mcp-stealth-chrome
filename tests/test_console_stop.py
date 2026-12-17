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
        await _tool("console_start")(mode="full")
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
        await _tool("console_start")(mode="full")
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
        await _tool("console_start")(mode="full")
        await _tool("console_stop")()
        await _tool("console_start")(mode="full")
        return first, json.loads(await _tool("console_get")())

    first, got = asyncio.run(scenario())
    assert "nothing to stop" in first
    assert got["attached"] is True and "stopped_at" not in got


def test_quiet_mode_is_the_default_and_never_touches_runtime(monkeypatch, srv):
    from nodriver.cdp import console as cdp_console
    from mcp_stealth_chrome import console_quiet

    tab = _Tab()
    _use(monkeypatch, srv, tab)

    def message(text, level="log", source="console-api"):
        return dict(message=SimpleNamespace(text=text, level=level, source=source))

    async def scenario():
        started = await _tool("console_start")()
        await tab.fire(cdp_console.MessageAdded, **message("hello 1"))
        await tab.fire(cdp_console.MessageAdded, **message("careful", level="warning"))
        await tab.fire(cdp_console.MessageAdded, **message(
            console_quiet.SEP.join([console_quiet.PREFIX, "error", "Uncaught Error: boom", "http://x/a.js", "7", "3"])))
        await tab.fire(cdp_console.MessageAdded, **message(
            console_quiet.SEP.join([console_quiet.PREFIX, "rejection", "nope", "", "", ""])))
        # A page cannot forge an error line without the prefix.
        await tab.fire(cdp_console.MessageAdded, **message("fake\x01error\x01spoof\x01\x01\x01"))
        got = json.loads(await _tool("console_get")())
        errs = json.loads(await _tool("get_page_errors")())
        stop = await _tool("console_stop")()
        return started, got, errs, stop

    started, got, errs, stop = asyncio.run(scenario())
    assert "quiet mode" in started
    assert "Runtime.enable" not in tab.sent and "Runtime.disable" not in tab.sent, tab.sent
    assert "Console.enable" in tab.sent and "Console.disable" in tab.sent
    assert "Page.addScriptToEvaluateOnNewDocument" in tab.sent
    assert got["mode"] == "quiet" and "mode_note" in got
    texts = [m["text"] for m in got["messages"]]
    assert texts[0] == "hello 1" and got["messages"][1]["type"] == "warning"
    assert "Uncaught Error: boom" in texts and any("nope" in t for t in texts)
    assert [e["text"] for e in errs["errors"]][0] == "Uncaught Error: boom"
    assert errs["errors"][0]["line"] == 7 and errs["errors"][1]["text"].startswith("Unhandled promise rejection")
    assert "fake\x01error\x01spoof\x01\x01\x01" in texts and len(errs["errors"]) == 2
    assert "Console.disable confirmed on 1" in stop and "quiet mode" in stop
    assert not any(tab.handlers.values())


def test_calling_start_with_the_other_mode_switches_and_leaves_one_domain(monkeypatch, srv):
    tab = _Tab()
    _use(monkeypatch, srv, tab)

    async def scenario():
        await _tool("console_start")()
        out = await _tool("console_start")(mode="full")
        return out, json.loads(await _tool("console_get")())

    out, got = asyncio.run(scenario())
    assert "full mode" in out and got["mode"] == "full"
    assert "Console.disable" in tab.sent and "Runtime.enable" in tab.sent
    from nodriver.cdp import console as cdp_console
    assert not tab.handlers.get(cdp_console.MessageAdded)


def test_quiet_start_says_when_console_could_not_be_enabled(monkeypatch, srv):
    tab = _Tab(fail=("Console.enable",))
    _use(monkeypatch, srv, tab)
    out = asyncio.run(_tool("console_start")())
    assert out.startswith("Error:") and "NOT started" in out
    got = json.loads(asyncio.run(_tool("console_get")()))
    assert got["attached"] is False and got["capturing"] is False
    assert not any(tab.handlers.values())
