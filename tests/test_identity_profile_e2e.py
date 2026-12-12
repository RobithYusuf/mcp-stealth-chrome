"""identity_pin as a per-account profile on real Chrome: geo_match, language, WebRTC, the audit.

Needs MCP_E2E=1. Headless, data under tmp_path, local servers only: a stand-in for the IP
geolocation service, reached through a stand-in HTTP proxy that records what it was sent, and a
page server on localhost and on *.test names mapped to 127.0.0.1.
"""

import base64
import http.server
import json
import os
import pathlib
import sys
import threading

import pytest

from _protocol import Client

pytestmark = pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="real Chrome: set MCP_E2E=1")

RESOLVER = "--host-resolver-rules=MAP *.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"
ARGS = ["--use-mock-keychain", RESOLVER]
BERLIN = {"ip": "203.0.113.7", "city": "Berlin", "region": "Berlin", "country": "DE",
          "loc": "52.5200,13.4050", "timezone": "Europe/Berlin"}
PROXY_USER, PROXY_PASS = "acct", "SENTINEL_PROXY_SECRET"

PAGE = b"""<!doctype html><title>id</title><iframe id=f></iframe><script>
document.getElementById('f').src = location.protocol + '//frame.test:' + location.port + '/frame';
window.workerRead = () => new Promise(r => {
  const w = new Worker(URL.createObjectURL(new Blob([`postMessage({langs: navigator.languages.join(','),
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone})`], {type: 'text/javascript'})));
  w.onmessage = e => r(JSON.stringify(e.data));
});
window.rtc = () => new Promise(async r => {
  const out = []; const pc = new RTCPeerConnection({iceServers: []}); pc.createDataChannel('x');
  pc.onicecandidate = e => { if (e.candidate && e.candidate.candidate) out.push(e.candidate.candidate); };
  await pc.setLocalDescription(await pc.createOffer());
  setTimeout(() => { pc.close(); r(JSON.stringify(out)); }, 2000);
});
window.geo = () => new Promise(r => navigator.geolocation.getCurrentPosition(
  p => r('position ' + p.coords.latitude + ',' + p.coords.longitude), e => r('error ' + e.code), {timeout: 3000}));
</script>"""
FRAME = b"""<!doctype html><title>f</title><script>
window.addEventListener('message', e => e.source.postMessage(JSON.stringify({
  langs: navigator.languages.join(','), tz: Intl.DateTimeFormat().resolvedOptions().timeZone}), '*'));
</script>"""
READ_FRAME = """new Promise(r => { window.addEventListener('message', e => r(e.data), {once: true});
  document.getElementById('f').contentWindow.postMessage('read', '*'); })"""


class _Pages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        body = FRAME if self.path.startswith("/frame") else PAGE
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)


class _GeoProxy(http.server.BaseHTTPRequestHandler):
    """Answers as the geolocation service, directly or as a proxy forwarding to it."""
    seen: list = []
    answer: dict = dict(BERLIN)
    status = 200

    def log_message(self, *_a):
        pass

    def do_GET(self):
        auth = self.headers.get("Proxy-Authorization") or ""
        user = ""
        if auth.startswith("Basic "):
            user = base64.b64decode(auth[6:]).decode()
        _GeoProxy.seen.append({"target": self.path, "proxy_user": user})
        body = json.dumps(_GeoProxy.answer).encode()
        self.send_response(_GeoProxy.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture(scope="module")
def pages():
    srv = _serve(_Pages)
    yield srv.server_port
    srv.shutdown()


@pytest.fixture(scope="module")
def geo():
    srv = _serve(_GeoProxy)
    yield srv.server_port
    srv.shutdown()


@pytest.fixture(scope="module")
def data_root(tmp_path_factory):
    return tmp_path_factory.mktemp("identity-data")


@pytest.fixture(scope="module")
def mcp(data_root, geo):
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(data_root),
                         # Never reached directly: every lookup in this file goes through the proxy,
                         # which answers in its place. A lookup that skipped it would fail.
                         "MCP_STEALTH_GEOIP_URL": "http://geo.invalid/json"})
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def ev(mcp, expr):
    r = mcp.call("evaluate", expression=expr, _timeout=30)
    assert not r.failed, r.text
    return r.text


def proxy_url(geo):
    return f"http://{PROXY_USER}:{PROXY_PASS}@127.0.0.1:{geo}"


def test_geo_match_looks_up_through_the_proxy_and_pins_the_place(mcp, geo):
    _GeoProxy.seen.clear()
    r = mcp.call("identity_pin", instance_id="acct1", proxy=proxy_url(geo), geo_match=True)
    assert not r.failed, r.text
    assert PROXY_PASS not in r.text
    out = json.loads(r.text)
    assert _GeoProxy.seen and _GeoProxy.seen[-1]["proxy_user"] == f"{PROXY_USER}:{PROXY_PASS}"
    assert _GeoProxy.seen[-1]["target"] == "http://geo.invalid/json"
    assert out["geo_match"]["service"] == "ipinfo.io"
    assert out["geo_match"]["exit"]["city"] == "Berlin"
    assert out["fingerprint"] == {"timezone": "Europe/Berlin", "accept_language": "de-DE,de,en-US,en",
                                  "geolocation": "52.52,13.405,100", "webrtc": "disable_non_proxied_udp"}


def test_a_failed_lookup_changes_nothing(mcp, geo):
    before = mcp.call("identity_show", instance_id="acct1").text
    _GeoProxy.status = 503
    try:
        r = mcp.call("identity_pin", instance_id="acct1", geo_match=True)
    finally:
        _GeoProxy.status = 200
    assert r.failed and "not changed" in r.text and PROXY_PASS not in r.text, r.text
    assert mcp.call("identity_show", instance_id="acct1").text == before
    _GeoProxy.answer = {**BERLIN, "timezone": "Not/AZone"}
    try:
        r = mcp.call("identity_pin", instance_id="acct1", geo_match=True)
    finally:
        _GeoProxy.answer = dict(BERLIN)
    assert r.failed and "no usable timezone" in r.text, r.text
    assert mcp.call("identity_show", instance_id="acct1").text == before


def test_a_rotating_proxy_is_refused(mcp, geo):
    r = mcp.call("identity_pin", instance_id="acct2", proxy=f"{proxy_url(geo)}|http://127.0.0.1:1",
                 geo_match=True)
    assert r.failed and "pool" in r.text and PROXY_PASS not in r.text, r.text


def test_a_pinned_identity_reaches_page_frame_and_worker(mcp, data_root, pages):
    # The proxy is the stand-in, which cannot carry pages: pin the place without it.
    r = mcp.call("identity_pin", instance_id="acct3", fingerprint={
        "timezone": "Europe/Berlin", "accept_language": "de-DE,de,en-US,en",
        "geolocation": "52.52,13.405", "webrtc": "disable_non_proxied_udp"})
    assert not r.failed, r.text
    r = mcp.call("spawn_browser", _timeout=90, instance_id="acct3", headless=True, persistent=True,
                 url=f"http://localhost:{pages}/", extra_args=ARGS)
    assert not r.failed, r.text
    assert not mcp.call("switch_instance", instance_id="acct3").failed
    assert "written to the profile: language de-DE,de,en-US,en; webrtc disable_non_proxied_udp" in r.text
    page = json.loads(ev(mcp, "JSON.stringify({langs: navigator.languages.join(','), "
                              "tz: Intl.DateTimeFormat().resolvedOptions().timeZone})"))
    worker = json.loads(ev(mcp, "workerRead()"))
    frame = json.loads(ev(mcp, READ_FRAME))
    if sys.platform == "win32":  # server._chrome_env: no TZ there, so a cross-site frame keeps the machine's zone
        frame["tz"] = page["tz"]
    assert page == worker == frame == {"langs": "de-DE,de,en-US,en", "tz": "Europe/Berlin"}, (page, worker, frame)
    assert json.loads(ev(mcp, "rtc()")) == []
    # No permission is given: the page that asks is refused in headless, as a person would be asked.
    assert ev(mcp, "geo()") == "error 1"
    prefs = json.loads(pathlib.Path(data_root, "profiles", "acct3", "Default", "Preferences").read_text())
    assert prefs["intl"]["accept_languages"] == "de-DE,de,en-US,en"
    assert prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    audit = json.loads(mcp.call("fingerprint_audit").text)
    worker = audit["fingerprint"]["contexts"]["dedicated"]
    assert worker["languages"] == page["langs"] and worker["timezone"] == page["tz"], audit
    assert "WebRTC local addresses" in audit["checked"], audit
    r = mcp.call("close_instance", instance_id="acct3", _timeout=40)
    assert not r.failed, r.text


def test_a_later_launch_without_the_language_puts_the_profile_back(mcp, data_root, pages):
    """Continues the previous test's profile: the pin drops its language and WebRTC fields."""
    path = pathlib.Path(data_root, "identities", "acct3.json")
    pin = json.loads(path.read_text())
    pin["fingerprint"] = {"timezone": "Europe/Berlin"}
    path.write_text(json.dumps(pin))
    r = mcp.call("spawn_browser", _timeout=90, instance_id="acct3", headless=True, persistent=True,
                 url=f"http://localhost:{pages}/", extra_args=ARGS)
    assert not r.failed, r.text
    assert "put back the profile's own" in r.text, r.text
    assert not mcp.call("switch_instance", instance_id="acct3").failed
    prefs = json.loads(pathlib.Path(data_root, "profiles", "acct3", "Default", "Preferences").read_text())
    assert prefs.get("webrtc", {}).get("ip_handling_policy") in (None, "default"), prefs.get("webrtc")
    assert not pathlib.Path(data_root, "profiles", "acct3", "Default", ".mcp-stealth-identity.json").exists()
    worker = json.loads(ev(mcp, "workerRead()"))
    assert worker["langs"] != "de-DE,de,en-US,en", worker
    r = mcp.call("close_instance", instance_id="acct3", _timeout=40)
    assert not r.failed, r.text


@pytest.mark.skipif(not __import__("mcp_stealth_chrome.brave", fromlist=["find_brave"]).find_brave(),
                    reason="Brave is not installed")
def test_brave_takes_the_same_identity(mcp, data_root, pages):
    """Brave keeps its farbling, which reports only the first language: page, frame and worker
    still agree with each other and with the pin."""
    r = mcp.call("identity_pin", instance_id="bravea", fingerprint={
        "timezone": "Europe/Berlin", "accept_language": "de-DE,de,en-US,en", "webrtc": "disable_non_proxied_udp"})
    assert not r.failed, r.text
    r = mcp.call("spawn_browser", _timeout=90, instance_id="bravea", browser="brave", headless=True,
                 persistent=False, url=f"http://localhost:{pages}/", extra_args=ARGS)
    assert not r.failed, r.text
    assert not mcp.call("switch_instance", instance_id="bravea").failed
    page = json.loads(ev(mcp, "JSON.stringify({langs: navigator.languages.join(','), "
                              "tz: Intl.DateTimeFormat().resolvedOptions().timeZone})"))
    worker = json.loads(ev(mcp, "workerRead()"))
    frame = json.loads(ev(mcp, READ_FRAME))
    if sys.platform == "win32":  # server._chrome_env: no TZ there
        frame["tz"] = page["tz"]
    assert page == worker == frame, (page, worker, frame)
    assert page["tz"] == "Europe/Berlin" and page["langs"].startswith("de-DE"), page
    assert json.loads(ev(mcp, "rtc()")) == []
    r = mcp.call("close_instance", instance_id="bravea", _timeout=40)
    assert not r.failed, r.text


def test_dnt_and_screen_reach_the_page(mcp, pages):
    r = mcp.call("identity_pin", instance_id="acct5", fingerprint={"dnt": "1", "screen": "1512x982"})
    assert not r.failed, r.text
    r = mcp.call("spawn_browser", _timeout=90, instance_id="acct5", headless=True, persistent=False,
                 url=f"http://localhost:{pages}/", extra_args=ARGS, window_width=1280, window_height=800)
    assert not r.failed, r.text
    assert "Do Not Track on" in r.text and "[screen 1512x982]" in r.text, r.text
    assert not mcp.call("switch_instance", instance_id="acct5").failed
    seen = json.loads(ev(mcp, "JSON.stringify({dnt: navigator.doNotTrack, w: screen.width, h: screen.height, "
                              "ah: screen.availHeight})"))
    assert seen == {"dnt": "1", "w": 1512, "h": 982, "ah": 982 - (25 if sys.platform == "darwin" else 0)}, seen
    r = mcp.call("close_instance", instance_id="acct5", _timeout=40)
    assert not r.failed, r.text


def test_the_audit_compares_with_the_exit_address(mcp, pages):
    r = mcp.call("spawn_browser", _timeout=90, instance_id="acct1", headless=True, persistent=False,
                 url=f"http://localhost:{pages}/", extra_args=ARGS, proxy="")
    assert not r.failed, r.text
    assert not mcp.call("switch_instance", instance_id="acct1").failed
    audit = json.loads(mcp.call("fingerprint_audit").text)
    assert audit["fingerprint"]["exit_location"]["city"] == "Berlin"
    assert "timezone vs exit address" in audit["checked"], audit
    r = mcp.call("close_instance", instance_id="acct1", _timeout=40)
    assert not r.failed, r.text


@pytest.mark.skipif(not __import__("mcp_stealth_chrome.brave", fromlist=["find_brave"]).find_brave(),
                    reason="Brave is not installed")
def test_a_pinned_browser_starts_when_the_launch_leaves_it_out(mcp, pages):
    is_brave = "String(typeof navigator.brave !== 'undefined')"
    assert not mcp.call("identity_pin", instance_id="pinb", browser="brave").failed
    r = mcp.call("spawn_browser", _timeout=90, instance_id="pinb", headless=True, persistent=False,
                 url=f"http://localhost:{pages}/", extra_args=ARGS)
    assert not r.failed and "browser=brave from the identity pin of 'pinb'" in r.text, r.text
    assert not mcp.call("switch_instance", instance_id="pinb").failed
    assert ev(mcp, is_brave) == "true"
    assert not mcp.call("close_instance", instance_id="pinb", _timeout=40).failed

    r = mcp.call("spawn_browser", _timeout=90, instance_id="pinb", browser="chrome", headless=True,
                 persistent=False, url=f"http://localhost:{pages}/", extra_args=ARGS)
    assert not r.failed and "browser=chrome as passed" in r.text, r.text
    assert not mcp.call("switch_instance", instance_id="pinb").failed
    assert ev(mcp, is_brave) == "false"
    assert not mcp.call("close_instance", instance_id="pinb", _timeout=40).failed

    assert not mcp.call("switch_instance", instance_id="main").failed
    assert not mcp.call("identity_pin", instance_id="main", browser="brave").failed
    try:
        r = mcp.call("browser_launch", _timeout=90, headless=True, persistent=False,
                     url=f"http://localhost:{pages}/", extra_args=ARGS)
        assert not r.failed and "browser=brave from the identity pin of 'main'" in r.text, r.text
        assert ev(mcp, is_brave) == "true"
        assert not mcp.call("browser_close", _timeout=40).failed
    finally:
        mcp.call("identity_pin", instance_id="main", browser="")
    listed = json.loads(mcp.call("identity_show", all_instances=True).text)
    assert {p["instance_id"]: p["browser"] for p in listed["pins"]}["pinb"] == "brave"
