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
