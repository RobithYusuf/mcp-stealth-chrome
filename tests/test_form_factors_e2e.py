"""formFactors and the other high-entropy hints, on real Chrome, over a real client. Needs MCP_E2E=1.

A desktop Chrome answers getHighEntropyValues(['formFactors']) with ["Desktop"] and sends
Sec-CH-UA-Form-Factors: "Desktop" once a page asks for it with Accept-CH. A UA override built without
form_factors answered [] on the page and in every worker (measured 17 Dec 2026, Chrome 159, macOS).
"""
from __future__ import annotations

import http.server
import json
import os
import threading

import pytest

from _protocol import Client, SAFE_ARGS

pytestmark = pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="real Chrome: set MCP_E2E=1")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
ASK = ("Sec-CH-UA-Form-Factors, Sec-CH-UA-WoW64, Sec-CH-UA-Arch, Sec-CH-UA-Bitness, Sec-CH-UA-Model, "
       "Sec-CH-UA-Platform-Version, Sec-CH-UA-Full-Version-List, Sec-CH-UA-Mobile, Sec-CH-UA-Platform")
KEYS = ["formFactors", "wow64", "architecture", "bitness", "model", "platformVersion", "mobile"]

REPORT = r"""
async function me() {
  const d = {};
  const h = await navigator.userAgentData.getHighEntropyValues(
    ['formFactors','wow64','architecture','bitness','model','platformVersion','fullVersionList']);
  for (const k of ['formFactors','wow64','architecture','bitness','model','platformVersion'])
    d[k] = h[k];
  d.mobile = navigator.userAgentData.mobile;
  return d;
}
"""
PAGE = ("<!doctype html><script>" + REPORT + r"""
window.collect=async()=>{
 await fetch('/h');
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
SERVICE = REPORT + ("self.addEventListener('install',e=>self.skipWaiting());"
                    "self.addEventListener('activate',e=>e.waitUntil(clients.claim()));"
                    "self.addEventListener('message',async e=>e.ports[0].postMessage(await me()))")


def _serve():
    seen: list[dict] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/h":
                seen.append({k.lower(): v for k, v in self.headers.items()})
            body = {"/": PAGE, "/w.js": WORKER, "/s.js": SHARED, "/sw.js": SERVICE}.get(path, "ok").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html" if path == "/" else "text/javascript")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Accept-CH", ASK)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/", seen


def _client(tmp_path):
    return Client(env={
        "MCP_STEALTH_TEST_RUN": os.environ.get("MCP_STEALTH_TEST_RUN", ""),
        "MCP_STEALTH_DATA_DIR": str(tmp_path / "data"),
        "MCP_STEALTH_SETTINGS": str(tmp_path / "settings.json"),
    })


def _collect(client):
    result = client.call("evaluate", expression="collect()", _timeout=60)
    assert not result.failed, result.text
    return json.loads(json.loads(result.text) if result.text.startswith('"') else result.text)


def _launch(client, url, fingerprint):
    launch = client.call("browser_launch", url=url, headless=True, persistent=False,
                         extra_args=SAFE_ARGS, fingerprint=fingerprint, _timeout=120)
    assert not launch.failed, launch.text


@pytest.mark.parametrize("fingerprint", [None, {"user_agent": UA}, {"accept_language": "de-DE,de"}],
                         ids=["default", "fingerprint_ua", "fingerprint_language"])
def test_desktop_form_factors_in_page_workers_and_header(fingerprint, tmp_path):
    server, url, seen = _serve()
    client = _client(tmp_path)
    try:
        _launch(client, url, fingerprint)
        data = _collect(client)
        assert data["page"]["formFactors"] == ["Desktop"], data
        for scope in ("dedicated", "shared", "service"):
            assert data[scope] == data["page"], (scope, data)
        assert data["page"]["wow64"] is False and data["page"]["mobile"] is False, data
        assert seen, "the page's own fetch never reached the server"
        headers = seen[-1]
        assert headers.get("sec-ch-ua-form-factors") == '"Desktop"', headers
        assert headers.get("sec-ch-ua-wow64") == "?0", headers
        assert headers.get("sec-ch-ua-mobile") == "?0", headers
        assert headers.get("sec-ch-ua-bitness") == '"64"', headers
        assert headers.get("sec-ch-ua-model") == '""', headers
        print("headers", {k: v for k, v in headers.items() if k.startswith("sec-ch-ua")})
    finally:
        client.call("close_all_instances", _timeout=60)
        client.close()
        server.shutdown()


@pytest.mark.parametrize("preset,factor", [("pixel-8", "Mobile")])
def test_emulated_phone_form_factors(preset, factor, tmp_path):
    server, url, seen = _serve()
    client = _client(tmp_path)
    try:
        _launch(client, url, None)
        emulated = client.call("emulate_device", preset=preset, _timeout=60)
        assert not emulated.failed, emulated.text
        assert not client.call("navigate", url=url, _timeout=60).failed
        seen.clear()
        data = _collect(client)
        assert data["page"]["formFactors"] == [factor], data
        assert data["page"]["mobile"] is True, data
        headers = seen[-1]
        assert headers.get("sec-ch-ua-form-factors") == f'"{factor}"', headers
        assert headers.get("sec-ch-ua-mobile") == "?1", headers
        print("phone", data["page"], {k: v for k, v in headers.items() if k.startswith("sec-ch-ua")})
    finally:
        client.call("close_all_instances", _timeout=60)
        client.close()
        server.shutdown()
