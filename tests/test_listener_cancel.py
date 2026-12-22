"""nodriver's listener ends when it is cancelled, also when a message arrives in the same moment.

Python 3.11's asyncio.wait_for returned the message and dropped the cancellation. The listener then
ran for ever, and a server at stdin EOF waited for it until its client killed it."""
import asyncio
import types

import pytest
from nodriver.core import connection

from mcp_stealth_chrome import patches


class _Socket:
    def __init__(self):
        self.next = None

    async def recv(self, *_args, **_kw):
        self.next = asyncio.get_running_loop().create_future()
        return await self.next


def _cancel_as_a_message_arrives() -> bool:
    """Whether the listener ended within a second of its cancellation."""
    async def scenario():
        socket = _Socket()
        conn = types.SimpleNamespace(websocket=socket, _lock=asyncio.Lock(), mapper={}, handlers={})
        task = asyncio.ensure_future(connection.Connection._listener(conn))
        while socket.next is None:
            await asyncio.sleep(0)
        socket.next.set_result('{"method": "Not.anEvent", "params": {}}')
        await asyncio.sleep(0)      # recv has its message, the listener has not run yet
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=1)
        for _ in range(5):          # leave nothing behind for the loop's close
            if task.done():
                break
            task.cancel()
            await asyncio.wait({task}, timeout=0.2)
        return bool(done)
    return asyncio.run(scenario())


@pytest.mark.skipif("wait_for" not in connection.Connection._listener.__code__.co_names,
                    reason="nodriver 0.50 awaits recv itself")
def test_a_cancelled_listener_ends():
    patches._patch_listener_can_be_cancelled()
    assert patches._STATUS["listener_can_be_cancelled"] is True
    assert _cancel_as_a_message_arrives()
