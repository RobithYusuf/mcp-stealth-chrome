"""Page and worker UA metadata agree on real Chrome. Needs MCP_E2E=1."""
from __future__ import annotations

import http.server
import json
import os
import threading

import pytest

from _protocol import Client, SAFE_ARGS
import importlib.util

pytestmark = pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="real Chrome: set MCP_E2E=1")
needs_engine = pytest.mark.skipif(importlib.util.find_spec("adblock") is None,
                                  reason="needs the adblock extra: uv sync --extra adblock")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")

REPORT = r"""
async function me() {
  const d = {ua:navigator.userAgent,
    brands:(navigator.userAgentData?.brands||[]).map(x=>x.brand+'/'+x.version).join('; '),
    platformVersion:'', fullVersionList:''};
  if (navigator.userAgentData) {
    const h = await navigator.userAgentData.getHighEntropyValues(['fullVersionList','platformVersion']);
    d.platformVersion=h.platformVersion;
    d.fullVersionList=(h.fullVersionList||[]).map(x=>x.brand+'/'+x.version).join('; ');
  }
  return d;
}
"""
PAGE = ("<!doctype html><script>" + REPORT + r"""
window.collect=async()=>{
 const out={page:await me()};
 const ask=w=>new Promise(resolve=>{w.onmessage=e=>resolve(e.data);w.postMessage('go')});
 out.dedicated=await ask(new Worker('/w.js'));
 const sh=new SharedWorker('/s.js');sh.port.start();out.shared=await new Promise(resolve=>{sh.port.onmessage=e=>resolve(e.data);sh.port.postMessage('go')});
 const reg=await navigator.serviceWorker.register('/sw.js');await navigator.serviceWorker.ready;
 const sw=reg.active||reg.waiting||reg.installing;
 out.service=await new Promise(resolve=>{const c=new MessageChannel();c.port1.onmessage=e=>resolve(e.data);sw.postMessage('go',[c.port2])});
 return JSON.stringify(out);
};</script>""")
WORKER = REPORT + "onmessage=async()=>postMessage(await me())"
SHARED = REPORT + "onconnect=e=>{const p=e.ports[0];p.onmessage=async()=>p.postMessage(await me())}"
SERVICE = REPORT + "self.addEventListener('install',e=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil(clients.claim()));self.addEventListener('message',async e=>e.ports[0].postMessage(await me()))"


# block_ads gets its lists from this page's own server: no test reaches an outside host.
LIST = "[Adblock Plus 2.0]\n||ads.invalid^\n"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"/": PAGE, "/w.js": WORKER, "/s.js": SHARED, "/sw.js": SERVICE,
                "/lists/easylist.txt": LIST, "/lists/easyprivacy.txt": LIST}.get(self.path.split("?", 1)[0], "ok")
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if self.path == "/" else "text/javascript")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


def _page():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/"


def _run(label, tmp_path, fingerprint=None, block_ads=False):
    server, url = _page()
    lists = f"http://127.0.0.1:{server.server_port}/lists"
    client = Client(env={
        "MCP_STEALTH_TEST_RUN": os.environ.get("MCP_STEALTH_TEST_RUN", ""),
        "MCP_STEALTH_DATA_DIR": str(tmp_path / "data"),
        "MCP_STEALTH_SETTINGS": str(tmp_path / "settings.json"),
        "MCP_STEALTH_ADBLOCK_DIR": str(tmp_path / "adblock"),
        "MCP_STEALTH_ADBLOCK_LIST_URLS": f"easylist={lists}/easylist.txt,easyprivacy={lists}/easyprivacy.txt",
    })
    try:
        launch = client.call("browser_launch", url=url, headless=True, persistent=False,
                             extra_args=SAFE_ARGS, fingerprint=fingerprint, block_ads=block_ads,
                             _timeout=120)
        assert not launch.failed, launch.text
        result = client.call("evaluate", expression="collect()", _timeout=60)
        assert not result.failed, result.text
        data = json.loads(json.loads(result.text) if result.text.startswith('"') else result.text)
        keys = ("ua", "brands", "fullVersionList", "platformVersion")
        for scope in ("dedicated", "shared", "service"):
            assert all(data[scope][key] == data["page"][key] for key in keys), (label, data)
            # Equal is not enough: with the switch and no override both read empty.
            assert data[scope]["fullVersionList"] and data[scope]["platformVersion"], (label, scope, data)
            assert "HeadlessChrome" not in data[scope]["ua"] + data[scope]["brands"], (label, scope, data)
        if block_ads:
            blocker = json.loads(client.call("server_status").text).get("block_ads") or {}
            assert blocker, launch.text
            print(label, "block_ads status:", json.dumps(blocker)[:300])
        status = client.call("server_status")
        assert not status.failed
        return launch.text, data
    finally:
        client.call("close_all_instances", _timeout=60)
        client.close()
        server.shutdown()


@pytest.mark.parametrize("fingerprint", [None, {"user_agent": UA}], ids=["default", "fingerprint"])
def test_workers_match_page(fingerprint, tmp_path):
    _run("fingerprint" if fingerprint else "default", tmp_path, fingerprint=fingerprint)


@needs_engine
def test_workers_match_page_with_block_ads(tmp_path):
    _run("block_ads", tmp_path, block_ads=True)
