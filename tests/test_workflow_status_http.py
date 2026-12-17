"""workflow_status over --http: another call is answered while workflow_run is in flight, and a
cancellation (notifications/cancelled) ends the run there too. No browser: the steps only sleep."""
import asyncio
import datetime
import json
import time

import pytest
from mcp import ClientSession, types
from mcp.client.streamable_http import streamablehttp_client

from test_sessions_http import TOKEN, free_port, start_server, wait_ready


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port = free_port()
    proc = start_server(tmp_path_factory.mktemp("home"), port, env_extra={
        "MCP_STEALTH_PROFILE_GC": "0", "MCP_STEALTH_SERVER_REGISTRY": "0"})
    wait_ready(port, proc)
    yield f"http://127.0.0.1:{port}/mcp"
    proc.terminate()
    proc.wait(timeout=20)


def _text(result):
    return "".join(getattr(part, "text", "") for part in result.content)


def test_status_answers_during_a_run_and_a_cancel_stops_it_over_http(server):
    async def scenario():
        headers = {"Authorization": f"Bearer {TOKEN}"}
        async with streamablehttp_client(server, headers=headers) as (read, write, _id):
            async with ClientSession(read, write) as session:
                await session.initialize()
                request_id = session._request_id
                call = asyncio.ensure_future(session.call_tool(
                    "workflow_run", {"run_id": "h1", "steps": [
                        {"tool": "sleep", "args": {"seconds": 1}},
                        {"tool": "sleep", "args": {"seconds": 30}, "label": "long"},
                        {"tool": "sleep", "args": {"seconds": 1}}]},
                    read_timeout_seconds=datetime.timedelta(seconds=60)))
                await asyncio.sleep(2.0)
                started = time.monotonic()
                live = json.loads(_text(await session.call_tool("workflow_status", {"run_id": "h1"})))
                took = time.monotonic() - started
                assert live["state"] == "running" and live["running_step"]["label"] == "long"
                assert live["steps"]["executed"] == 1
                print(f"workflow_status over --http while workflow_run is in flight: {took * 1000:.0f} ms")
                await session.send_notification(types.ClientNotification(types.CancelledNotification(
                    method="notifications/cancelled",
                    params=types.CancelledNotificationParams(requestId=request_id, reason="test"))))
                with pytest.raises(Exception, match="Request cancelled"):
                    await asyncio.wait_for(call, 10)
                end = time.monotonic() + 5
                done = live
                while time.monotonic() < end and done["state"] != "cancelled":
                    await asyncio.sleep(0.2)
                    done = json.loads(_text(await session.call_tool("workflow_status", {"run_id": "h1"})))
                assert done["state"] == "cancelled"
                assert done["cut_off_step"] == {"path": "1", "tool": "sleep", "label": "long"}
                assert done["elapsed_s"] < 10   # the 30 s sleep did not run out
                listing = json.loads(_text(await session.call_tool("workflow_status", {})))
                assert [r["run_id"] for r in listing["runs"]] == ["h1"]
    asyncio.run(scenario())
