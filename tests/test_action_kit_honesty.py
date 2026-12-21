"""action_kit tools do not report a step that failed as done, or a look that never happened as a
finding. Fakes only."""
import asyncio

from mcp_stealth_chrome import server
from mcp_stealth_chrome.state import BrowserState
from mcp_stealth_chrome.tools import action_kit


class _Field:
    def __init__(self, form_submits):
        self.form_submits = form_submits

    async def apply(self, script):
        if "requestSubmit" in script:
            return self.form_submits
        return '{"ok": true, "value": "hi"}'


def _paste(monkeypatch, *, enter_fails, form_submits):
    class _Tab:
        async def query_selector(self, _selector):
            return _Field(form_submits)

    async def dispatch(_tab, press):
        press.close()
        if enter_fails:
            raise RuntimeError("no input")

    async def key(*_a):
        return None

    monkeypatch.setattr(BrowserState, "active_tab", classmethod(lambda cls: _Tab()))
    monkeypatch.setattr(server, "_dispatch_input", dispatch)
    monkeypatch.setattr(server, "_dispatch_key", key)
    return asyncio.run(action_kit.paste_text("hi", selector="input", submit=True))


def test_paste_text_does_not_claim_a_submit_that_did_not_happen(monkeypatch):
    out = _paste(monkeypatch, enter_fails=True, form_submits=False)
    assert out.startswith("Error: pasted 2 chars, but submit=True was not confirmed"), out
    assert "no input" in out and "do not paste it again" in out


def test_paste_text_submits_through_the_form_when_enter_fails(monkeypatch):
    out = _paste(monkeypatch, enter_fails=True, form_submits=True)
    assert out.startswith("pasted 2 chars; field value=hi"), out
    assert _paste(monkeypatch, enter_fails=False, form_submits=False).startswith("pasted 2 chars")


def test_auth_capture_that_cannot_listen_does_not_report_no_matches(monkeypatch):
    class _Tab:
        handlers: dict = {}

        async def send(self, command):
            command.close()
            raise RuntimeError("Network.enable refused")

        def add_handler(self, *_a):
            raise AssertionError("nothing is listened for once Network cannot be enabled")

    monkeypatch.setattr(BrowserState, "active_tab", classmethod(lambda cls: _Tab()))
    out = asyncio.run(action_kit.auth_capture("/api/", timeout=0.1))
    assert out.startswith("Error: auth_capture:") and "Network.enable refused" in out
    assert "no requests matched" not in out
