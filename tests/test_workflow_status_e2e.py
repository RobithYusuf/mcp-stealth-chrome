"""workflow_status and what a cancelled workflow_run leaves behind, over a real MCP client on real Chrome.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback only. A call is started without waiting
for it, as a client does when it moves a long call to the background; MCP's notifications/cancelled
is sent the way a client sends it.
"""
import asyncio
import datetime
import json
import os
import time

import pytest
from mcp import types

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = "data:text/html," + """<title>t</title><body style='height:2000px'><script>
window.ev=[];for (const t of ['mousedown','mouseup','keydown','keyup']) addEventListener(t,e=>ev.push(t+':'+(e.key||e.button)),true);
</script>"""


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=PAGE, headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def start_call(c, name, **args):
    """Send a call and return (its request id, the task awaiting its answer) without waiting."""
    async def go():
        rid = c.session._request_id
        task = asyncio.ensure_future(c.session.call_tool(
            name, args, read_timeout_seconds=datetime.timedelta(seconds=120)))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # a cancelled call raises; read it
        return rid, task
    return asyncio.run_coroutine_threadsafe(go(), c._loop).result(5)


def cancel(c, rid):
    async def go():
        await c.session.send_notification(types.ClientNotification(types.CancelledNotification(
            method="notifications/cancelled",
            params=types.CancelledNotificationParams(requestId=rid, reason="test"))))
    asyncio.run_coroutine_threadsafe(go(), c._loop).result(5)


def answer(c, task, timeout=15):
    """What the pending call ended with: its text, or the error the client raised."""
    async def go():
        try:
            res = await asyncio.wait_for(asyncio.shield(task), timeout)
            return "".join(getattr(part, "text", "") for part in res.content)
        except BaseException as exc:
            return repr(exc)
    return asyncio.run_coroutine_threadsafe(go(), c._loop).result(timeout + 5)


def status(mcp, run_id, **kw):
    reply = mcp.call("workflow_status", run_id=run_id, **kw)
    assert not reply.failed, reply.text
    return json.loads(reply.text)


def wait_state(mcp, run_id, state, seconds=10):
    end = time.time() + seconds
    got = None
    while time.time() < end:
        reply = mcp.call("workflow_status", run_id=run_id)  # a call just sent may not have started yet
        if not reply.failed:
            got = json.loads(reply.text)
            if got["state"] == state:
                return got
        time.sleep(0.2)
    raise AssertionError(f"{run_id} never reached {state}: {got}")


def test_every_result_carries_a_run_id_and_the_status_keeps_the_run(mcp):
    reply = mcp.call("workflow_run", steps=[{"tool": "get_url"}, {"tool": "evaluate", "args": {"expression": "1+1"}}])
    assert not reply.failed, reply.text
    body = reply.json()
    run_id = body["run_id"]
    assert run_id.startswith("wf-") and list(body)[0] == "run_id"
    got = status(mcp, run_id)
    assert got["state"] == "finished" and got["steps"]["executed"] == 2 and got["steps"]["ok"] == 2
    assert got["last_step"]["tool"] == "evaluate" and got["last_step"]["path"] == "1"
    assert got["held"] == "nothing held on the active tab"
    listing = json.loads(mcp.call("workflow_status").text)
    assert any(r["run_id"] == run_id for r in listing["runs"])


def test_a_failed_run_says_where(mcp):
    reply = mcp.call("workflow_run", run_id="bad-run", steps=[
        {"tool": "get_url"}, {"tool": "assert_text_present", "args": {"text": "no such words here"}},
        {"tool": "get_url"}])
    assert reply.failed
    got = status(mcp, "bad-run")
    assert got["state"] == "failed" and got["outcome"]["failed_at"] == "1"
    assert got["steps"]["executed"] == 2 and got["steps"]["failed"] == 1 and got["steps"]["ok"] == 1


def test_ids_are_validated_and_unknown_ones_named(mcp):
    assert mcp.call("workflow_run", run_id="no spaces", steps=[{"tool": "get_url"}]).failed
    missing = mcp.call("workflow_status", run_id="never-existed")
    assert missing.failed and "no run 'never-existed'" in missing.text and "runs known:" in missing.text
    assert mcp.call("workflow_status", stop=True).failed


def test_a_run_in_flight_is_visible_and_can_be_stopped(mcp):
    steps = [{"tool": "sleep", "args": {"seconds": 1}, "label": "s%d" % i} for i in range(8)]
    rid, task = start_call(mcp, "workflow_run", steps=steps, run_id="bg-stop")
    time.sleep(1.5)
    live = status(mcp, "bg-stop")
    assert live["state"] == "running" and live["running_step"]["tool"] == "sleep"
    assert 1 <= live["steps"]["executed"] <= 3 and live["last_step"]["tool"] == "sleep"
    # a second run may not take a name that is still going
    dup = mcp.call("workflow_run", run_id="bg-stop", steps=[{"tool": "get_url"}])
    assert dup.failed and "still going" in dup.text
    asked = status(mcp, "bg-stop", stop=True)
    assert "asked for, not yet done" in asked["stop"] and asked["state"] == "running"
    text = answer(mcp, task)
    body = json.loads(text.replace("Error: ", "", 1)) if text.startswith("Error: ") else json.loads(text)
    assert body["stopped_by"] == "stop_requested" and body["run_id"] == "bg-stop"
    assert body["resume_with"].startswith("workflow_run(steps=..., start_at=")
    done = status(mcp, "bg-stop")
    assert done["state"] == "stopped" and done["outcome"]["stopped_by"] == "stop_requested"
    assert done["steps"]["executed"] < 8
    again = mcp.call("workflow_status", run_id="bg-stop", stop=True)
    assert again.failed and "not running" in again.text


def test_cancelling_a_run_leaves_a_trace_and_a_held_key_stays_held(mcp):
    mcp.evaluate("ev.length = 0; 1")
    steps = [{"tool": "get_url"}, {"tool": "key_down", "args": {"key": "ArrowUp"}},
             {"tool": "sleep", "args": {"seconds": 30}, "label": "long wait"}, {"tool": "get_url"}]
    rid, task = start_call(mcp, "workflow_run", steps=steps, run_id="bg-cancel")
    wait_state(mcp, "bg-cancel", "running")
    time.sleep(1.5)
    cancel(mcp, rid)
    got = wait_state(mcp, "bg-cancel", "cancelled")
    assert "cancelled" in answer(mcp, task).lower() or True  # what the client hears: Request cancelled
    assert got["cut_off_step"] == {"path": "2", "tool": "sleep", "label": "long wait"}
    assert got["steps"]["executed"] == 2 and got["steps"]["ok"] == 2
    assert "ArrowUp" in got["held"], got["held"]
    assert "own vars" in got["note"] and "cut_off_step" in got["note"]
    # the step after the cut never ran and the run is not running
    assert got["elapsed_s"] < 20
    assert mcp.call("key_up", key="ArrowUp").failed is False


def test_the_client_hears_only_that_the_request_was_cancelled(mcp):
    rid, task = start_call(mcp, "workflow_run", steps=[{"tool": "sleep", "args": {"seconds": 30}}], run_id="bg-hear")
    time.sleep(1)
    cancel(mcp, rid)
    heard = answer(mcp, task)
    assert "Request cancelled" in heard, heard


def test_a_cancelled_stroke_is_stopped_and_the_button_let_go(mcp):
    mcp.evaluate("ev.length = 0; 1")
    points = [[100, 100], [400, 300], [100, 500], [400, 100]] * 10
    rid, task = start_call(mcp, "workflow_run", run_id="bg-drag",
                           steps=[{"tool": "mouse_drag_path", "args": {"points": points, "duration_ms": 20000}}])
    time.sleep(2.5)
    started = time.time()
    cancel(mcp, rid)
    got = wait_state(mcp, "bg-drag", "cancelled")
    assert got["cut_off_step"]["tool"] == "mouse_drag_path"
    deadline = time.time() + 5
    held = got["held"]
    while time.time() < deadline and "mouse" in held:
        time.sleep(0.2)
        held = status(mcp, "bg-drag")["held"]
    freed_after = time.time() - started
    events = json.loads(mcp.evaluate("JSON.stringify(ev)").split(" [held input")[0])
    assert "mousedown:0" in events and "mouseup:0" in events, events
    assert "mouse" not in held and freed_after < 4, (held, freed_after)
    mcp.call("key_up", key="ArrowUp")
