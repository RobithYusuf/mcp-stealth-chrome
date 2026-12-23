"""The watcher beside the keys ends when it is told to, also when the cancel is swallowed.

On Python 3.11 asyncio.wait_for returns the answer instead of raising when the cancel arrives in the same turn of the
loop as the answer. The watcher then looped on and type_text waited for it for ever: 1 call in about 14 with a look
every 40 ms (require_focus), and stop_when has the same watcher.
"""
import asyncio

import pytest

from mcp_stealth_chrome.typing_support import StopWatcher


@pytest.mark.parametrize("answer", ["value", "error"])
def test_close_ends_a_watcher_whose_check_swallows_the_cancel(answer):
    async def go():
        started = asyncio.Event()

        async def check(_tab, _js):
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                if answer == "error":
                    raise RuntimeError("the page moved on") from None
            return False

        watcher = StopWatcher(None, "", 0.001, check)
        watcher.start()
        await started.wait()
        closing = asyncio.ensure_future(watcher.close())
        done, _ = await asyncio.wait({closing}, timeout=2)
        if not done:                 # let go of it, or the test itself never ends
            watcher.holds = True
            watcher._task.cancel()
        return bool(done)
    assert asyncio.run(go())
