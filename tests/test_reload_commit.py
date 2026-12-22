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


def test_a_page_that_cannot_say_which_document_it_shows_is_still_reloaded():
    class Mute(Tab):
        async def send(self, _command):
            raise RuntimeError("target crashed")
    tab = Mute(late=0)
    go(tab, {})
    assert tab.reloaded
