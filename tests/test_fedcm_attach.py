import asyncio
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import server
from mcp_stealth_chrome.helpers import FEDCM_NOT_WATCHED
from mcp_stealth_chrome.state import BrowserState
from mcp_stealth_chrome.tools import attach, dialogs


class FakeTab:
    def __init__(self, key, opener=None):
        self.target = SimpleNamespace(target_id=key, opener_id=opener, url="about:blank")
        self.commands = []
        self.handlers = []
    async def send(self, command):
        self.commands.append(command)
        return None

    def add_handler(self, event, handler):
        self.handlers.append((event, handler))

class FakeBrowser:
    def __init__(self, tabs):
        self._process = object()
        self.stopped = False
        self.tabs = tabs

    async def update_targets(self):
        return None


@pytest.fixture(autouse=True)
def clean_state():
    old_attached = set(server._ATTACHED_BROWSERS)
    old = {name: getattr(BrowserState, name) for name in (
        "browser", "tabs", "owned_targets", "adopted_targets", "active_tab_index",
        "current_instance_id", "active_lost")}
    BrowserState.reset()
    FEDCM_NOT_WATCHED.clear()
    server._FEDCM_WATCHED.clear()
    yield
    FEDCM_NOT_WATCHED.clear()
    server._FEDCM_WATCHED.clear()
    server._ATTACHED_BROWSERS.clear()
    server._ATTACHED_BROWSERS.update(old_attached)
    BrowserState.reset()
    for name, value in old.items():
        setattr(BrowserState, name, value)


def test_attach_marks_existing_tabs_before_refresh_and_list_refuses(monkeypatch):
    old_tabs = [FakeTab("old-a"), FakeTab("old-b")]
    browser = FakeBrowser(old_tabs)
    watched = []

    class Response:
        def raise_for_status(self): pass
        def json(self): return {"Browser": "Chrome/157"}

    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url): return Response()

    monkeypatch.setattr(attach.httpx, "AsyncClient", Client)
    monkeypatch.setattr(attach.nodriver, "start", lambda config: asyncio.sleep(0, result=browser))
    monkeypatch.setattr(server, "_attached_product", lambda *args: asyncio.sleep(0, result="chrome"))
    monkeypatch.setattr(attach.brave_mode, "mark", lambda *args: None)
    monkeypatch.setattr(server, "_watch_fedcm", lambda tab: watched.append(tab))

    result = asyncio.run(attach.attach_to_chrome(port=9222))
    assert "Attached" in result and not watched
    asyncio.run(server._refresh_tabs())
    asyncio.run(server._refresh_tabs())
    assert not watched
    listed = asyncio.run(dialogs.fedcm_dialog(action="list"))
    assert "not watched" in listed
    assert FEDCM_NOT_WATCHED == {"old-a", "old-b"}


def test_server_tab_is_watched_but_popup_of_old_tab_is_not(monkeypatch):
    old = FakeTab("old")
    new = FakeTab("new")
    popup = FakeTab("popup", opener="old")
    browser = FakeBrowser([old])
    BrowserState.browser = browser
    BrowserState.tabs = [old]
    BrowserState.current_instance_id = "attached"
    BrowserState.owned_targets = {BrowserState.COUNTED, "old"}
    server._ATTACHED_BROWSERS.add("attached")
    FEDCM_NOT_WATCHED.add("old")
    watched = []
    monkeypatch.setattr(server, "_watch_fedcm", lambda tab: watched.append(tab))

    browser.tabs = [old, new]
    BrowserState.own([new])
    asyncio.run(server._refresh_tabs())
    assert watched == [new]

    watched.clear()
    browser.tabs = [old, new, popup]
    asyncio.run(server._refresh_tabs())
    assert popup not in watched
def test_navigate_never_enables_fedcm_on_old_attached_tab(monkeypatch):
    old = FakeTab("old-navigate")
    BrowserState.browser = FakeBrowser([old])
    BrowserState.tabs = [old]
    BrowserState.active_tab_index = 0
    BrowserState.current_instance_id = "attached"
    BrowserState.owned_targets = {"old-navigate"}
    FEDCM_NOT_WATCHED.add("old-navigate")
    monkeypatch.setattr(server, "_watch_dialogs", lambda tab: asyncio.sleep(0))
    monkeypatch.setattr(server, "_arm_document_watch", lambda tab: asyncio.sleep(0, result=({}, lambda: {})))
    monkeypatch.setattr(server, "_commit_navigation", lambda *args: asyncio.sleep(0, result=None))
    monkeypatch.setattr(server, "_wait_load_complete", lambda *args: asyncio.sleep(0))
    monkeypatch.setattr(server, "_observe_navigation", lambda *args, **kwargs: asyncio.sleep(0, result={"final_url": "about:blank", "ready_state": "complete"}))
    monkeypatch.setattr(server, "_nav_result", lambda *args, **kwargs: "ok")
    monkeypatch.setattr(server, "_tripwire_after_navigation", lambda *args, **kwargs: asyncio.sleep(0, result=None))
    monkeypatch.setattr(server, "_tripwire_render", lambda *args, **kwargs: "ok")
    asyncio.run(server.navigate("about:blank", auto_verify=False))
    assert not any("FedCm.enable" in str(command) for command in old.commands)

    fresh = FakeTab("fresh-navigate")
    BrowserState.tabs = [fresh]
    BrowserState.browser.tabs = [fresh]
    BrowserState.owned_targets = {"fresh-navigate"}
    asyncio.run(server.navigate("about:blank", auto_verify=False))
    assert fresh.commands, "FedCM watcher did not send an enable command"
