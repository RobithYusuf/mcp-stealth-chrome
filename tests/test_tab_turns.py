"""Tools that type or press on one tab take turns; readers take turns among themselves (_app.tab_turn)."""
import asyncio
import datetime
import os
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import _app


@pytest.fixture
def tab(monkeypatch):
    one = SimpleNamespace(target=SimpleNamespace(target_id="T1"))
    monkeypatch.setattr(_app.BrowserState, "is_up", classmethod(lambda cls: True))
    monkeypatch.setattr(_app.BrowserState, "active_tab", classmethod(lambda cls: one))
    return one


def _run(*tools, hold=0.02):
    """Run the tools together; what each did, in order."""
    log = []

    async def one(name):
        async with _app.tab_turn(name) as refused:
            if refused:
                log.append(refused)
                return
            log.append(f"+{name}")
            await asyncio.sleep(hold)
            log.append(f"-{name}")

    async def main():
        await asyncio.gather(*(one(name) for name in tools))

    asyncio.run(main())
    return log


def test_two_tools_that_type_run_one_after_the_other(tab):
    assert _run("fill", "type_text", "click") == ["+fill", "-fill", "+type_text", "-type_text", "+click", "-click"]
    assert _app._TAB_QUEUES == {}


def test_a_reader_and_a_watcher_run_beside_a_tool_that_types(tab):
    log = _run("fill", "get_text", "wait_for_pixel", "dialog_handle")
    assert set(log[:4]) == {"+fill", "+get_text", "+wait_for_pixel", "+dialog_handle"}, log


def test_a_turn_that_never_comes_says_who_holds_the_tab(tab, monkeypatch):
    monkeypatch.setattr(_app, "_TURN_WAIT_S", 0.05)
    log = _run("type_text", "click", hold=0.2)
    assert log[0] == "+type_text" and log[-1] == "-type_text"
    assert "click did nothing: type_text was still running" in log[1]
    assert _app._TAB_QUEUES == {}


@pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
def test_calls_sent_together_each_do_their_own_work():
    """Two fills sent together typed "ABABAB" into one field, and five clicks pressed once."""
    from _protocol import SAFE_ARGS, Client

    client = Client()

    def together(*calls):
        async def go():
            return await asyncio.gather(*(client.session.call_tool(
                name, args, read_timeout_seconds=datetime.timedelta(seconds=60)) for name, args in calls))
        return [r.content[0].text for r in asyncio.run_coroutine_threadsafe(go(), client._loop).result(90)]

    try:
        assert not client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                               extra_args=SAFE_ARGS).failed
        assert not client.call("navigate", url="data:text/html,<input id=a><input id=b><button id=go "
                                               "onclick=\"this.value=+this.value+1\" value=0>go</button>").failed
        said = together(("fill", {"selector": "#a", "value": "A" * 20}), ("fill", {"selector": "#b", "value": "B" * 20}),
                        ("batch_actions", {"actions": [{"type": "click", "selector": "#go"}]}),
                        *[("click", {"selector": "#go"})] * 3)
        assert client.evaluate("a.value + ' ' + b.value") == "A" * 20 + " " + "B" * 20, said
        assert client.evaluate("go.value") == "4", said
        assert not any("Error" in text for text in said), said
        read = together(*[("get_text", {})] * 4)
        assert len(set(read)) == 1 and read[0].startswith("go\n") and "<input#b>: " + "B" * 20 in read[0], read
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()
