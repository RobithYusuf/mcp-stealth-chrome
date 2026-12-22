"""reload comes back once the new document is there: Chrome answers Page.reload before the old one has gone."""
import asyncio
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome.tools import navigation


class Tab:
    """Shows the old document for `late` more looks after reload()."""

    def __init__(self, late):
        self.late, self.reloaded, self.looks = late, False, 0

    async def reload(self):
        self.reloaded = True

    async def send(self, _command):
        if self.reloaded:
            self.looks += 1
        new = self.late is not None and self.reloaded and self.looks > self.late
        return SimpleNamespace(frame=SimpleNamespace(loader_id="new" if new else "old"))


def go(tab, doc_state, limit=2.0):
    asyncio.run(asyncio.wait_for(navigation._reload_until_committed(tab, doc_state), limit))


def test_it_waits_while_the_old_document_is_still_shown():
    tab = Tab(late=5)
    go(tab, {})
    assert tab.looks == 6


@pytest.mark.parametrize("state", [{"status": 204}, {"failure": "net::ERR_ABORTED"}])
def test_a_reload_that_brings_no_document_does_not_wait_for_one(state):
    go(Tab(late=None), state)


def test_one_that_never_commits_runs_into_the_caller_s_limit():
    with pytest.raises(asyncio.TimeoutError):
        go(Tab(late=None), {}, limit=0.3)


def test_a_cancel_that_meets_an_answer_is_not_lost():
    """Python 3.11's asyncio.wait_for drops a cancel that arrives in the step its inner call finishes: the look for
    the new document went on for ever, past reload's own limit (a Windows CI job stood still for 15 minutes)."""
    class Meets(Tab):
        async def send(self, command):
            if self.reloaded and self.looks == 1:
                asyncio.get_running_loop().call_soon(self.task.cancel)
            return await super().send(command)

    async def main():
        tab = Meets(late=60)        # ends by itself after about 2 s, so a lost cancel fails here instead of hanging
        tab.task = asyncio.ensure_future(navigation._reload_until_committed(tab, {}))
        await asyncio.wait({tab.task}, timeout=10)
        return tab
    tab = asyncio.run(main())
    assert tab.task.cancelled() and tab.looks == 2, tab.looks


def test_a_page_that_cannot_say_which_document_it_shows_is_still_reloaded():
    class Mute(Tab):
        async def send(self, _command):
            raise RuntimeError("target crashed")
    tab = Mute(late=0)
    go(tab, {})
    assert tab.reloaded
