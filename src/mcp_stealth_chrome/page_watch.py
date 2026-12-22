"""A tab whose page cannot answer: it crashed, or its own script never lets go.

Chrome holds every command that needs the page until the page answers, so a tool waited for ever: click and
navigate gave nothing after 250 s on a crashed tab. Page.navigate and Page.reload need no page and work on both.
Chrome reports a crash on the browser's connection; a stuck page is found by asking it while a tool runs.
A page is also silent while its tab waits for a server to answer (Chrome holds the commands for the next page): that
is a slow server, not a stuck page, and each tool's own timeout decides.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Optional

from nodriver import cdp

from .helpers import OPEN_DIALOGS, target_key

FREE_AFTER = 1.5    # navigate and the like: a page silent this long has its script ended first
ASK_AFTER = 3.0     # a tool still running this long after the page last answered: ask the page
STUCK_AFTER = 15.0  # the page left that question unanswered this long: stop the tool

# They open another page in the tab, which works on a crashed or stuck one.
OPENERS = frozenset({"navigate", "navigate_and_snapshot", "reload", "go_back", "go_forward"})
# Each of their steps is checked and watched as its own call.
_RUNNERS = frozenset({"workflow_run", "batch_actions"})
# They keep the page busy on purpose, or wait on something other than the page.
_OWN_PACE = frozenset({
    "evaluate", "frame_evaluate", "wait_for_function", "save_pdf", "memory_heap_snapshot",
    "performance_trace_stop", "coverage_stop", "wait_for_download",
})

_CRASHED: dict[str, float] = {}     # target key -> when Chrome said so
_FOLLOWED: set[str] = set()         # target keys whose navigations are listened to
_WAITING: set[str] = set()          # target keys that left for another page which has not arrived


async def install(browser: Any) -> None:
    """Listen for crashed tabs on the browser's own connection, once per browser."""
    connection = getattr(browser, "connection", None) or browser
    if browser is None or getattr(browser, "_mcp_crash_watch", False):
        return
    browser._mcp_crash_watch = True
    connection.add_handler(
        cdp.target.TargetCrashed, lambda event, *_: _CRASHED.__setitem__(str(event.target_id), time.monotonic()))
    with contextlib.suppress(Exception):
        await asyncio.wait_for(connection.send(cdp.target.set_discover_targets(True)), 2.0)


async def _follow(tab: Any) -> None:
    """Know from here on when this tab waits for a server, from Chrome's own navigation events."""
    key = target_key(tab)
    if tab is None or key in _FOLLOWED:
        return
    _FOLLOWED.add(key)
    page = cdp.page

    def left(event: Any, *_: Any) -> None:
        if str(event.frame_id) == key and "sameDocument" not in str(getattr(event, "navigation_type", "")):
            _WAITING.add(key)

    def arrived(event: Any, *_: Any) -> None:
        if str(getattr(event, "frame_id", None) or event.frame.id_) == key:
            _WAITING.discard(key)

    tab.add_handler(page.FrameStartedNavigating, left)
    tab.add_handler(page.FrameNavigated, arrived)
    tab.add_handler(page.FrameStoppedLoading, arrived)      # stopped, a download, or an empty answer
    try:
        await asyncio.wait_for(tab.send(page.enable()), 1.0)
    except asyncio.TimeoutError:
        # A tab just opened on a slow server: its empty first page has no script to be stuck in.
        if str(getattr(getattr(tab, "target", None), "url", "")) in ("", "about:blank"):
            _WAITING.add(key)
    except Exception:
        _FOLLOWED.discard(key)


def crashed(tab: Any) -> bool:
    return target_key(tab) in _CRASHED


async def _answers(tab: Any, timeout: float) -> bool:
    try:
        await asyncio.wait_for(tab.send(cdp.runtime.evaluate("1")), timeout)
    except asyncio.TimeoutError:
        return False
    except Exception:
        pass    # an error is an answer
    return True


async def refusal(name: str, tab: Any) -> Optional[str]:
    """Why a tool cannot run on this tab because it crashed; None when it can. A page opened there since clears it.

    Before a tool that opens another page, a page stuck in its own script has that script ended: a reload of it
    waits for ever otherwise.
    """
    if not crashed(tab):
        await _follow(tab)
        if name in OPENERS and target_key(tab) not in _WAITING | OPEN_DIALOGS.keys() and not await _answers(tab, FREE_AFTER):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(tab.send(cdp.runtime.terminate_execution()), 1.0)
        return None
    if await _answers(tab, 1.0):
        _CRASHED.pop(target_key(tab), None)
        return None
    if name in OPENERS or name in _RUNNERS:
        return None
    return f"Error: {name} did not run: this tab crashed. navigate or reload opens a page in it again."


class Watch:
    """Looks at the page while one tool runs on it. look() is None, or the error to answer with."""

    def __init__(self, name: str, tab: Any) -> None:
        self.name, self.tab = name, tab
        self.began = self.answered = time.monotonic()
        self.question: Optional[asyncio.Task] = None

    def look(self) -> Optional[str]:
        if self.name in _RUNNERS:
            return None
        now = time.monotonic()
        when = _CRASHED.get(target_key(self.tab))
        if when is not None and (self.name not in OPENERS or when > self.began):
            return (f"Error: {self.name} stopped: the page crashed while it ran. navigate (another page) or "
                    "reload opens a page in this tab again.")
        if self.name in _OWN_PACE:
            return None
        if target_key(self.tab) in _WAITING:
            self.answered = now
            return None
        if self.question is not None and self.question.done():
            self.question, self.answered = None, now
        if self.question is None:
            if now - self.answered >= ASK_AFTER:
                self.question = asyncio.ensure_future(_answers(self.tab, 600.0))
            return None
        if now - self.answered < ASK_AFTER + STUCK_AFTER:
            return None
        return (f"Error: {self.name} stopped: the page has not answered for {STUCK_AFTER:g} s. Its own script is "
                "busy, or a native dialog is open there. Whether the action took effect is unknown. "
                "navigate or reload opens a page in this tab again.")

    def close(self) -> None:
        if self.question is not None:
            self.question.cancel()
