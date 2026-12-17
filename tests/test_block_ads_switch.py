"""block_ads switched mid-session: the parts that need no browser."""
import asyncio
import types

from mcp_stealth_chrome import adblock
from mcp_stealth_chrome.tools import capture


class _Tab:
    def __init__(self):
        self.sent = []

    async def send(self, command):
        self.sent.append(command)


def _event(url="http://x.test/a"):
    request = types.SimpleNamespace(method="GET", url=url, headers={}, post_data=None)
    return types.SimpleNamespace(request_id="r1", request=request)


def _state(broker=None):
    return {"counts": {"seen": 0, "passed": 0, "blocked": 0, "mocked": 0}, "log": [], "max_events": 10,
            "methods": None, "action": "observe", "mock": None, "broker": broker}


def test_the_own_handler_logs_and_answers_once_when_it_owns_the_request():
    tab, state = _Tab(), _state()
    asyncio.run(capture._own_handler(state, tab)(_event()))
    assert len(tab.sent) == 1 and len(state["log"]) == 1 and state["counts"]["passed"] == 1


def test_the_own_handler_only_lets_a_request_on_while_the_blocker_carries_the_rule():
    """Between the rule moving to the blocker and the own Fetch session going off, a request is
    logged by the rule alone: this handler continues it and writes nothing."""
    tab, state = _Tab(), _state(broker=object())
    asyncio.run(capture._own_handler(state, tab)(_event()))
    assert len(tab.sent) == 1 and state["log"] == [] and state["counts"]["seen"] == 0


def test_turn_off_without_a_live_blocker_does_nothing():
    assert adblock.turn_off(object()) is None


def _switch_off_note(monkeypatch, left):
    from mcp_stealth_chrome import _app, server
    live = types.SimpleNamespace(info={})
    monkeypatch.setattr(adblock, "blocker_for", lambda browser: live)
    monkeypatch.setattr(adblock, "turn_off", lambda browser: left)
    monkeypatch.setattr(server, "_adblock_if_loaded", lambda: adblock)

    async def to_own(blocker):
        return None, ""

    monkeypatch.setitem(_app.INTERCEPT_HANDOVER, "to_own", to_own)
    return asyncio.run(server._block_ads_on_running(False, object(), "i"))


def test_a_release_that_was_not_complete_still_says_blocking_is_off(monkeypatch):
    note = _switch_off_note(monkeypatch, "turned off by block_ads=False; could not release every held target "
                                         "(not finished within 5 s): 2 target(s) not released: A, B")
    assert "block_ads is OFF for this browser from now: new requests are not blocked, whatever the release did" in note
    assert "NOT complete" in note and "A, B" in note, note
    assert "every held tab and request let go" not in note, note


def test_a_complete_release_keeps_its_note(monkeypatch):
    note = _switch_off_note(monkeypatch, "turned off by block_ads=False")
    assert "every held tab and request let go" in note and "NOT complete" not in note, note
