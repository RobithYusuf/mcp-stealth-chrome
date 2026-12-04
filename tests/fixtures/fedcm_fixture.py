"""Local-only FedCM IdP and RP fixture used by run_poc.py."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse


class _Handler(BaseHTTPRequestHandler):
    server_version = "FedCMPoc/1"

    def log_message(self, format, *args):
        return

    def _send(self, status: int, payload: object, content_type: str = "application/json"):
        body = json.dumps(payload).encode() if content_type == "application/json" else str(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin", "*"))
        if self.headers.get("Origin"):
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        cfg = self.server.cfg  # type: ignore[attr-defined]
        if path == "/.well-known/web-identity":
            self._send(200, {"provider_urls": [cfg["config_url"]]})
        elif path == "/config.json":
            self._send(200, {
                "accounts_endpoint": cfg["accounts_url"],
                "client_metadata_endpoint": cfg["metadata_url"],
                "id_assertion_endpoint": cfg["assertion_url"],
                "login_url": cfg["login_url"],
            })
        elif path == "/accounts":
            self._send(200, {"accounts": [{
                "id": "fake-1", "name": "Fake One", "given_name": "Fake",
                "email": "fake.one@example.test", "picture": cfg["picture_url"],
                "approved_clients": ["other-client"],
            }, {
                "id": "fake-2", "name": "Fake Two", "given_name": "Fake",
                "email": "fake.two@example.test", "picture": cfg["picture_url"],
                "approved_clients": ["other-client"],
            }]})
        elif path == "/client_metadata":
            self._send(200, {"privacy_policy_url": cfg["privacy_url"], "terms_of_service_url": cfg["terms_url"]})
        elif path == "/rp-iframe.html":
            self._send(200, cfg["rp_iframe_html"], "text/html; charset=utf-8")
        elif path == "/iframe.html":
            self._send(200, cfg["iframe_html"], "text/html; charset=utf-8")
        elif path == "/rp.html":
            self._send(200, cfg["rp_html"], "text/html; charset=utf-8")
        elif path == "/login":
            self._send(200, "fake login", "text/plain")
        elif path == "/picture":
            self._send(200, "", "image/svg+xml")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        cfg = self.server.cfg  # type: ignore[attr-defined]
        if path == "/assertion":
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n)
            cfg["assertion_requests"].append(raw.decode(errors="replace"))
            self._send(200, {"token": "fake-token-for-poc"})
        else:
            self._send(404, {"error": "not found"})


class Fixture:
    def __init__(self):
        self.idp = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.rp = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        idp = f"http://127.0.0.1:{self.idp.server_port}"
        rp = f"http://127.0.0.1:{self.rp.server_port}"
        shared = {
            "rp_origin": rp,
            "config_url": idp + "/config.json",
            "accounts_url": idp + "/accounts",
            "metadata_url": idp + "/client_metadata",
            "assertion_url": idp + "/assertion",
            "login_url": idp + "/login",
            "picture_url": idp + "/picture",
            "privacy_url": idp + "/privacy",
            "terms_url": idp + "/terms",
            "assertion_requests": [],
            "rp_html": "",
            "rp_iframe_html": "",
            "iframe_html": "",
        }
        self.idp.cfg = dict(shared)  # type: ignore[attr-defined]
        self.rp.cfg = dict(shared)  # type: ignore[attr-defined]
        self.rp.cfg["rp_html"] = self._html(self.idp.cfg["config_url"])  # type: ignore[attr-defined]
        self.rp.cfg["iframe_html"] = self._html(self.idp.cfg["config_url"])  # type: ignore[attr-defined]
        self.rp.cfg["rp_iframe_html"] = self._iframe_page()  # type: ignore[attr-defined]
        self._threads = []

    @staticmethod
    def _html(config_url: str) -> str:
        return f'''<!doctype html><meta charset="utf-8"><title>FedCM POC</title>
<button id="go">request identity</button><button id="change" onclick="document.title='changed';out.textContent='changed'">change</button><button id="noop">noop</button><pre id="out">idle</pre>
<script>
const out = document.querySelector('#out');
window.result = null;
async function requestIdentity() {{
  const started = performance.now();
  try {{
    const cred = await navigator.credentials.get({{identity: {{providers: [{{configURL: {json.dumps(config_url)}, clientId: "poc-client"}}]}}}});
    window.result = {{ok:true, type:cred?.type, token:cred?.token, ms:performance.now()-started}};
    out.textContent = JSON.stringify(window.result);
  }} catch (e) {{
    window.result = {{ok:false, name:e?.name, message:e?.message, ms:performance.now()-started}};
    out.textContent = JSON.stringify(window.result);
  }}
}}
document.querySelector('#go').onclick = requestIdentity;
window.requestIdentity = requestIdentity;
</script>'''

    @staticmethod
    def _iframe_page() -> str:
        return '<!doctype html><meta charset="utf-8"><title>FedCM iframe RP</title><iframe id="idp-frame" src="/iframe.html" allow="identity-credentials-get"></iframe><pre id="parent-result">idle</pre>'

    def start(self):
        for server in (self.idp, self.rp):
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start(); self._threads.append(t)
        return self

    @property
    def rp_url(self):
        return f"http://127.0.0.1:{self.rp.server_port}/rp.html"

    @property
    def rp_iframe_url(self):
        return f"http://127.0.0.1:{self.rp.server_port}/rp-iframe.html"

    def close(self):
        for server in (self.idp, self.rp):
            server.shutdown(); server.server_close()
        for t in self._threads: t.join(timeout=1)
