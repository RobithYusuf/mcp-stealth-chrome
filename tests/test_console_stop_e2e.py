"""console_stop, and what a page can tell about console capture, on real Chrome.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback only. The probe page tries the known
detection of an enabled Runtime domain: an Error whose `stack` has a getter, and
Error.prepareStackTrace, both passed to console.debug. A getter that fires means Chrome
serialised the argument for a DevTools client, which only happens while Runtime is enabled.
Measured numbers are printed (run with -s) and kept in MEASURED.
"""
import http.server
import json
import os
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

MEASURED: dict = {}

PAGE = b"""<!doctype html><title>probe</title><button id=b onclick="window.clicked=(window.clicked||0)+1">go</button>
<script>
window.probe = async () => {
  const r = {};
  let a = 0; const e = new Error('p'); Object.defineProperty(e, 'stack', {get() { a++; return 'x'; }});
  console.debug(e);
  let b = 0; const prev = Error.prepareStackTrace; Error.prepareStackTrace = () => { b++; return ''; };
  const e2 = new Error('q'); console.debug(e2); Error.prepareStackTrace = prev;
  let c = 0; const o = {get x() { c++; return 1; }}; console.debug(o);
  await new Promise(res => setTimeout(res, 200));
  return {errorStackGetter: a, prepareStackTrace: b, plainObjectGetter: c};
};
window.boom = (msg) => setTimeout(() => { throw new Error(msg); }, 0);
</script>"""


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture()
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=base + "/", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _probe(mcp):
    reply = mcp.call("evaluate", expression="probe().then(JSON.stringify)")
    assert not reply.failed, reply.text
    return json.loads(reply.text)


def _detected(p):
    return p["errorStackGetter"] > 0 or p["prepareStackTrace"] > 0


def test_1_page_can_tell_runtime_is_enabled_before_during_and_after(mcp, base):
    before = _probe(mcp)
    assert mcp.call("console_start", mode="full").failed is False
    during = _probe(mcp)
    stop = mcp.call("console_stop")
    assert not stop.failed, stop.text
    after = _probe(mcp)
    mcp.call("navigate", url=base + "/?second")
    after_navigation = _probe(mcp)
    MEASURED["probe"] = {"before_console_start": before, "after_console_start": during,
                         "after_console_stop": after, "new_page_after_stop": after_navigation}
    print("MEASURED", json.dumps(MEASURED["probe"]))
    assert not _detected(before)
    assert _detected(during), "the claim in console_start's docstring does not hold on this Chrome"
    assert not _detected(after), "console_stop left Runtime enabled"
    assert not _detected(after_navigation), "a navigation after console_stop enabled Runtime again"


def test_2_stop_ends_capture_and_keeps_what_was_captured(mcp, base):
    assert not mcp.call("console_start", mode="full").failed
    mcp.evaluate("console.log('before-stop'); boom('err-before'); 1")
    time.sleep(0.6)
    got = mcp.call("console_get").json()
    assert got["attached"] is True and any("before-stop" in m["text"] for m in got["messages"])
    stop = mcp.call("console_stop")
    assert not stop.failed and "Runtime.disable confirmed on 1" in stop.text, stop.text
    mcp.evaluate("console.log('after-stop'); boom('err-after'); 1")
    time.sleep(0.6)
    got = mcp.call("console_get").json()
    texts = " ".join(m["text"] for m in got["messages"])
    assert got["attached"] is False and got["capturing"] is False
    assert "before-stop" in texts and "after-stop" not in texts
    assert got["stopped_at"] and got["messages_are"] == "captured before console_stop"
    assert "not monitored since " + got["stopped_at"] in got["note"]
    errs = mcp.call("get_page_errors").json()
    assert errs["attached"] is False and errs["stopped_at"] == got["stopped_at"]
    assert errs["errors"] and all("err-before" in e["text"] for e in errs["errors"])
    assert "not monitored since" in errs["note"]


def test_3_other_tools_still_work_after_stop(mcp, base):
    assert not mcp.call("console_start").failed
    assert not mcp.call("console_stop").failed
    assert "2" in mcp.call("evaluate", expression="1 + 1").text
    snap = mcp.call("browser_snapshot")
    assert not snap.failed and "go" in snap.text
    click = mcp.call("click", selector="#b")
    assert not click.failed, click.text
    assert mcp.evaluate("window.clicked").strip() == "1"
    assert not mcp.call("get_text").failed
    assert not mcp.call("screenshot").failed


def test_4_stop_without_start_and_start_again(mcp, base):
    first = mcp.call("console_stop")
    assert not first.failed and "nothing to stop" in first.text
    assert not mcp.call("console_start").failed
    assert not mcp.call("console_stop").failed
    again = mcp.call("console_start")
    assert not again.failed
    mcp.evaluate("console.log('second-run'); 1")
    time.sleep(0.4)
    got = mcp.call("console_get").json()
    assert got["attached"] is True and "stopped_at" not in got
    assert any("second-run" in m["text"] for m in got["messages"])
