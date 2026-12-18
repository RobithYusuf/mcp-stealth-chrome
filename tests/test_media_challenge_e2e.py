"""A video that a Cloudflare challenge kept from loading is named, with the remedy (finding 79).

The local server answers /m.mp4 with a 403 "Just a moment" page and cf-mitigated: challenge until a cookie
is set; the cookie is set when the URL is opened as a document (Sec-Fetch-Dest: document), as opening it in a
tab does on the real site. Loopback only, headless, persistent=False. Needs MCP_E2E=1.
"""
import http.server
import json
import os
import threading
import time

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

CHALLENGE = b"<html><title>Just a moment...</title><div id=cf-chl-widget>challenge-platform</div></html>"
PAGE = b"<!doctype html><title>Game</title><body><h1>Game</h1><video id=v src='/m.mp4?token=SECRET123&n=1' autoplay muted></video></body>"
PLAIN = b"<!doctype html><title>Plain</title><body><h1>No media</h1><button>Go</button></body>"
BROKEN = b"<!doctype html><title>Broken</title><body><video src='/missing.mp4' muted></video></body>"
LOCK = threading.Lock()


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def _send(self, code, body, ctype="text/html", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        self.server.hits.append((path, self.headers.get("Sec-Fetch-Dest"), self.headers.get("Range")))
        if path == "/game":
            return self._send(200, PAGE)
        if path == "/plain":
            return self._send(200, PLAIN)
        if path == "/broken":
            return self._send(200, BROKEN)
        if path == "/m.mp4":
            cleared = "cleared=1" in (self.headers.get("Cookie") or "")
            if self.headers.get("Sec-Fetch-Dest") == "document":
                return self._send(200, b"<html>video opened</html>", extra=[("Set-Cookie", "cleared=1; Path=/")])
            if not cleared:
                return self._send(403, CHALLENGE, extra=[("cf-mitigated", "challenge")])
            return self._send(200, b"not really a video", "video/mp4")
        self._send(404, b"nope")


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    srv.hits = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", srv
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _settle(mcp, url, tries=20):
    """navigate, then describe_page until the media element has failed."""
    nav = mcp.call("navigate", url=url)
    assert not nav.failed, nav.text
    for _ in range(tries):
        d = json.loads(mcp.call("describe_page").text)
        if d.get("media_failed"):
            return nav, d
        time.sleep(0.25)
    return nav, d


def test_challenged_media_is_named_in_describe_page_with_the_remedy(mcp, base):
    url, srv = base
    d = _settle(mcp, url + "/game")[1]
    m = d["media_failed"][0]
    assert m["element"] == "video" and m["cloudflare_challenge"] is True and m["probe_status"] == 403, m
    assert m["cf_mitigated"] == "challenge"
    assert "SECRET123" not in json.dumps(d) and "/m.mp4" in m["url"], m  # masked, still the URL
    assert "tab_new" in d["media_note"] and "reload" in d["media_note"]


def test_navigate_says_it_too_when_the_element_has_already_failed(mcp, base):
    url, srv = base
    mcp.call("navigate", url=url + "/game")
    time.sleep(1.0)
    again = mcp.call("navigate", url=url + "/game")
    assert not again.failed, again.text
    assert "MEDIA: video" in again.text and "Cloudflare challenge" in again.text and "tab_new" in again.text, again.text
    assert "SECRET123" not in again.text


def test_after_the_url_is_opened_once_the_probe_no_longer_sees_a_challenge(mcp, base):
    url, srv = base
    opened = mcp.call("tab_new", url=url + "/m.mp4?token=SECRET123&n=1")
    assert not opened.failed, opened.text
    mcp.call("tab_close")
    d = _settle(mcp, url + "/game")[1]
    # the bytes are not a video, so the element still fails; but the cause is no longer a challenge
    m = d["media_failed"][0]
    assert m["cloudflare_challenge"] is False and m["probe_status"] == 200, m
    assert "no challenge signature" in d["media_note"] and "tab_new" not in d["media_note"]


def test_a_plain_page_carries_no_media_key_and_a_missing_file_is_not_called_a_challenge(mcp, base):
    url, srv = base
    nav = mcp.call("navigate", url=url + "/plain")
    assert "MEDIA" not in nav.text
    d = json.loads(mcp.call("describe_page").text)
    assert "media_failed" not in d and "media_note" not in d
    d = _settle(mcp, url + "/broken")[1]
    m = d["media_failed"][0]
    assert m["probe_status"] == 404 and m["cloudflare_challenge"] is False
    assert "Cloudflare" not in d["media_note"].replace("not a Cloudflare challenge", "")
