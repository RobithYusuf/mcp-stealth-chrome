"""What a page can tell about console capture, as a regression test, on real Chrome.

Needs MCP_E2E=1. Headless, an ephemeral profile, loopback only. The page runs the known probes
for an enabled Runtime domain: Error.prepareStackTrace and getters on `stack` or on a logged
object, with console.log, debug, table, info, warn, error and dir, and the same tricks on an
error the page throws and on an unhandled rejection. Public detectors (sannysoft, BrowserScan,
CreepJS) do not catch them on Chrome 159, so their "Normal" is not proof; this page is.

Three rules:
- at rest (no console_start) every variant is false. A future change that enables Runtime at launch
  fails here;
- console_start (quiet, the default) leaves every variant at its at-rest value and still captures
  the messages and the uncaught errors;
- console_start(mode="full") fires the Runtime variants, which is what its docstring says.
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

PAGE = b"""<!doctype html><title>probe</title>
<script>
window.probe = async () => {
  const r = {};
  const prev = Error.prepareStackTrace;
  const wait = (ms) => new Promise(res => setTimeout(res, ms));
  const count = async (name, f) => { let n = 0; try { await f(() => { n++; }); } catch (e) {} r[name] = n; };
  for (const m of ['log', 'debug', 'table', 'info', 'warn', 'error', 'dir']) {
    await count('pst_' + m, async (hit) => {
      Error.prepareStackTrace = () => { hit(); return ''; };
      console[m](new Error('q')); Error.prepareStackTrace = prev; });
  }
  await count('pst_getter', async (hit) => {
    Object.defineProperty(Error, 'prepareStackTrace', {configurable: true, get() { hit(); return undefined; }, set(v) {}});
    console.log(new Error('z')); delete Error.prepareStackTrace; Error.prepareStackTrace = prev; });
  await count('error_stack_getter', async (hit) => {
    const e = new Error('p'); Object.defineProperty(e, 'stack', {get() { hit(); return 'x'; }});
    console.log(e); console.debug(e); console.table(e); });
  await count('object_stack_getter', async (hit) => {
    const o = {}; Object.defineProperty(o, 'stack', {get() { hit(); return 'x'; }}); console.log(o); });
  await count('object_getter', async (hit) => {
    const o = {get x() { hit(); return 1; }}; console.log(o); console.debug(o); console.table([o]); });
  await count('thrown_pst', async (hit) => {
    Error.prepareStackTrace = () => { hit(); return ''; };
    setTimeout(() => { throw new Error('t1'); }, 0); await wait(80); Error.prepareStackTrace = prev; });
  await count('thrown_stack_getter', async (hit) => {
    const e = new Error('t2'); Object.defineProperty(e, 'stack', {get() { hit(); return 'x'; }});
    setTimeout(() => { throw e; }, 0); await wait(80); });
  await count('rejected_pst', async (hit) => {
    Error.prepareStackTrace = () => { hit(); return ''; };
    Promise.reject(new Error('t3')); await wait(80); Error.prepareStackTrace = prev; });
  await count('rejected_stack_getter', async (hit) => {
    const e = new Error('t4'); Object.defineProperty(e, 'stack', {get() { hit(); return 'x'; }});
    Promise.reject(e); await wait(80); });
  await wait(150);
  return r;
};
window.boom = (msg) => setTimeout(() => { throw new Error(msg); }, 0);
window.reject = (msg) => Promise.reject(new Error(msg));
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


def _fired(p):
    return sorted(k for k, v in p.items() if v)


def test_1_at_rest_nothing_fires(mcp):
    rest = _probe(mcp)
    MEASURED["rest"] = rest
    assert _fired(rest) == [], f"a probe fired with no console_start: Runtime is on by default now? {rest}"


def test_2_quiet_mode_fires_nothing_and_still_captures(mcp, base):
    reply = mcp.call("console_start")
    assert not reply.failed and "quiet mode" in reply.text, reply.text
    during = _probe(mcp)
    mcp.call("navigate", url=base + "/?again")
    after_navigation = _probe(mcp)
    MEASURED["quiet"] = {"first_page": during, "after_navigation": after_navigation}
    print("MEASURED", json.dumps(MEASURED))
    assert _fired(during) == [], f"quiet console_start is detectable: {during}"
    assert _fired(after_navigation) == [], f"quiet console_start after a navigation: {after_navigation}"

    mcp.evaluate("console.log('hello', 42); console.warn('careful'); console.error('bad'); "
                 "console.log({a: 1}); boom('uncaught-one'); reject('rejected-one'); 1")
    time.sleep(0.8)
    got = mcp.call("console_get").json()
    assert got["mode"] == "quiet" and got["attached"] is True
    by_text = {m["text"]: m["type"] for m in got["messages"]}
    assert by_text.get("hello 42") == "log" and by_text.get("careful") == "warning" and by_text.get("bad") == "error"
    assert any("uncaught-one" in t for t in by_text) and any("rejected-one" in t for t in by_text)
    assert not any("mcp-stealth-error" in t for t in by_text), "the capture's own line leaked into the messages"
    errs = mcp.call("get_page_errors").json()
    texts = [e["text"] for e in errs["errors"]]
    assert any("uncaught-one" in t for t in texts), texts
    assert any(t.startswith("Unhandled promise rejection") and "rejected-one" in t for t in texts), texts
    thrown = next(e for e in errs["errors"] if "uncaught-one" in e["text"])
    assert thrown["line"] and thrown["url"].startswith("http://127.0.0.1")


def test_3_full_mode_fires_the_runtime_variants_and_stop_clears_them(mcp, base):
    reply = mcp.call("console_start", mode="full")
    assert not reply.failed and "full mode" in reply.text, reply.text
    during = _probe(mcp)
    assert not mcp.call("console_stop").failed
    after = _probe(mcp)
    MEASURED["full"] = {"during": during, "after_stop": after}
    print("MEASURED", json.dumps(MEASURED))
    assert during["pst_log"] > 0, "full mode no longer enables Runtime: update the docstring"
    assert _fired(after) == [], f"console_stop left a probe firing: {after}"


def test_4_quiet_stop_leaves_nothing_and_survives_a_mode_switch(mcp, base):
    assert not mcp.call("console_start").failed
    stop = mcp.call("console_stop")
    assert not stop.failed and "Console.disable confirmed on 1" in stop.text, stop.text
    mcp.call("navigate", url=base + "/?after-stop")
    mcp.evaluate("console.log('after-stop'); boom('err-after-stop'); 1")
    time.sleep(0.6)
    got = mcp.call("console_get").json()
    assert got["attached"] is False and not any("after-stop" in m["text"] for m in got["messages"])
    assert _fired(_probe(mcp)) == []
    assert not mcp.call("console_start").failed
    assert "full mode" in mcp.call("console_start", mode="full").text
    switched = mcp.call("console_get").json()
    assert switched["mode"] == "full"
    assert not mcp.call("console_stop").failed
    assert _fired(_probe(mcp)) == []
