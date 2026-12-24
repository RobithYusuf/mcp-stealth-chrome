"""A proxy that needs a login, on real Chrome: the relay carries http, https and SOCKS5 traffic.

Needs MCP_E2E=1. Headless, an ephemeral profile, local servers only. The stand-in proxies send
every connection to a local origin whatever host was asked for, and the resolver sends anything
else nowhere, so a page that loaded came through the proxy. The https origin uses a certificate
made for the run, accepted with --ignore-certificate-errors in this test only.
"""

import http.server
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading

import pytest

from _protocol import Client
from test_proxy_relay import (PASSWORD, USER, _HttpProxy, _HttpProxyHandler, _Origin,
                              _SocksProxyHandler, _serve)

pytestmark = [
    pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="real Chrome: set MCP_E2E=1"),
    pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl makes the test certificate"),
]

ARGS = ["--use-mock-keychain", "--ignore-certificate-errors",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"]


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        body = f"<!doctype html><title>origin</title><p id=p>{self.path}</p>".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Proxy(_HttpProxy):
    """CONNECT goes to the https origin, a plain request to the http one."""


class _ProxyHandler(_HttpProxyHandler):
    def origin_port(self, method):
        return self.server.tls_port if method == "CONNECT" else self.server.plain_port


@pytest.fixture(scope="module")
def origins(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cert")
    key, cert = folder / "k.pem", folder / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                    "-out", str(cert), "-days", "1", "-subj", "/CN=secure.test"],
                   check=True, capture_output=True)
    plain = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    tls = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    tls.socket = context.wrap_socket(tls.socket, server_side=True)
    for srv in (plain, tls):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield plain.server_address[1], tls.server_address[1]
    plain.shutdown()
    tls.shutdown()


@pytest.fixture(scope="module")
def proxy(origins):
    srv = _serve(_Proxy, _ProxyHandler, plain_port=origins[0], tls_port=origins[1])
    yield srv.server_address[1]
    srv.shutdown()


@pytest.fixture(scope="module")
def socks(origins):
    srv = _serve(_Origin, _SocksProxyHandler, origin_port=origins[0])
    yield srv.server_address[1]
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(tmp_path_factory):
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(tmp_path_factory.mktemp("relay-data"))})
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def launch(mcp, proxy_url, url):
    r = mcp.call("browser_launch", _timeout=90, headless=True, persistent=False, proxy=proxy_url,
                 url=url, extra_args=ARGS)
    assert PASSWORD not in r.text and "wrong" not in r.text, r.text
    return r


def page_text(mcp):
    r = mcp.call("evaluate", expression="document.title + ' ' + (document.getElementById('p') || {}).textContent")
    return r.text


def test_http_and_https_go_through_a_proxy_that_needs_a_login(mcp, proxy):
    _HttpProxy.seen = []
    r = launch(mcp, f"http://{USER}:{PASSWORD}@127.0.0.1:{proxy}", "http://site.test/plain")
    assert not r.failed, r.text
    assert "a relay on http://127.0.0.1:" in r.text, r.text
    assert page_text(mcp) == "origin /plain"
    assert not mcp.call("navigate", url="https://secure.test/tunnel").failed
    assert page_text(mcp) == "origin /tunnel"
    good = "Basic " + __import__("base64").b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    lines = [line for line, _auth in _HttpProxy.seen]
    assert "GET http://site.test/plain HTTP/1.1" in lines and "CONNECT secure.test:443 HTTP/1.1" in lines, lines
    assert all(auth == good for _line, auth in _HttpProxy.seen), _HttpProxy.seen
    relay_port = int(re.search(r"a relay on http://127\.0\.0\.1:(\d+)", r.text).group(1))
    assert not mcp.call("browser_close", _timeout=40).failed
    for _ in range(40):
        try:
            socket.create_connection(("127.0.0.1", relay_port), timeout=1).close()
        except OSError:
            break
        __import__("time").sleep(0.25)
    else:
        pytest.fail("the relay still listens after its browser closed")


def test_socks5_with_a_login(mcp, socks):
    _SocksProxyHandler.seen = []
    r = launch(mcp, f"socks5://{USER}:{PASSWORD}@127.0.0.1:{socks}", "http://site.test/socks")
    assert not r.failed, r.text
    assert page_text(mcp) == "origin /socks"
    assert (USER, PASSWORD) in _SocksProxyHandler.seen and ("connect", "site.test") in _SocksProxyHandler.seen
    assert not mcp.call("browser_close", _timeout=40).failed


def test_a_wrong_login_loads_nothing_and_asks_no_one(mcp, proxy):
    _HttpProxy.seen = []
    launch(mcp, f"http://{USER}:wrong@127.0.0.1:{proxy}", "about:blank")
    r = mcp.call("navigate", url="http://site.test/denied", _timeout=40)
    assert "origin" not in page_text(mcp), r.text
    assert _HttpProxy.seen, "nothing reached the proxy"
    assert not mcp.call("browser_close", _timeout=40).failed


def test_a_pinned_proxy_with_a_login_works_for_spawn_browser(mcp, proxy):
    _HttpProxy.seen = []
    assert not mcp.call("identity_pin", instance_id="relayed",
                        proxy=f"http://{USER}:{PASSWORD}@127.0.0.1:{proxy}").failed
    r = mcp.call("spawn_browser", _timeout=90, instance_id="relayed", headless=True, persistent=False,
                 url="http://site.test/spawned", extra_args=ARGS)
    assert not r.failed and PASSWORD not in r.text, r.text
    assert "a relay on http://127.0.0.1:" in r.text, r.text
    assert not mcp.call("switch_instance", instance_id="relayed").failed
    assert page_text(mcp) == "origin /spawned"
    assert not mcp.call("close_instance", instance_id="relayed", _timeout=40).failed


@pytest.mark.skipif(os.name != "posix", reason="keep_alive is refused on Windows")
def test_a_kept_browser_keeps_its_proxy_after_the_server_went(proxy, tmp_path, monkeypatch):
    """The login from the Keychain stand-in, one server that leaves the browser running, and another
    that takes it back: the page loads through the proxy on the port Chrome was started with."""
    from mcp_stealth_chrome import keys, server
    env = {"MCP_STEALTH_DATA_DIR": str(tmp_path / "data"), "FAKE_SECURITY_STORE": str(tmp_path / "items.json"),
           "MCP_STEALTH_KEEP_ALIVE_DIR": str(tmp_path / "keep-alive")}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(server, "IDENTITIES_DIR", tmp_path / "data" / "identities")
    keys.set_proxy("main", f"http://{USER}:{PASSWORD}@127.0.0.1:{proxy}")
    first = Client(env=env)
    try:
        r = first.call("browser_launch", _timeout=90, headless=True, keep_alive=True,
                       url="http://site.test/before", extra_args=ARGS)
        assert not r.failed and "not armed" not in r.text and PASSWORD not in r.text, r.text
        relay_port = int(re.search(r"a relay on http://127\.0\.0\.1:(\d+)", r.text).group(1))
        assert page_text(first) == "origin /before"
    finally:
        first.close()
    _HttpProxy.seen = []
    second = Client(env=env)
    try:
        r = second.call("browser_launch", _timeout=90, headless=True, keep_alive=False,
                        url="http://site.test/after", extra_args=ARGS)
        assert not r.failed and PASSWORD not in r.text, r.text
        assert page_text(second) == "origin /after"
        assert any("/after" in line for line, _auth in _HttpProxy.seen), _HttpProxy.seen
        assert not second.call("browser_close", _timeout=40).failed
    finally:
        second.close()
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", relay_port), timeout=1).close()
        except OSError:
            break
        __import__("time").sleep(0.25)
    else:
        pytest.fail("the relay's process stayed after its browser closed")


@pytest.mark.skipif(os.name != "posix", reason="keep_alive is refused on Windows")
def test_a_kept_browser_without_the_pinned_proxy_loads_nothing(proxy, tmp_path, monkeypatch):
    """Pinned while the browser runs: neither a reattach nor a second launch loads a page in it directly."""
    from mcp_stealth_chrome import keys, server
    env = {"MCP_STEALTH_DATA_DIR": str(tmp_path / "data"), "FAKE_SECURITY_STORE": str(tmp_path / "items.json"),
           "MCP_STEALTH_KEEP_ALIVE_DIR": str(tmp_path / "keep-alive")}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(server, "IDENTITIES_DIR", tmp_path / "data" / "identities")
    first = Client(env=env)
    try:
        r = first.call("browser_launch", _timeout=90, headless=True, keep_alive=True)
        assert not r.failed and "not armed" not in r.text, r.text
        keys.set_proxy("main", f"http://{USER}:{PASSWORD}@127.0.0.1:{proxy}")
        r = first.call("browser_launch", _timeout=90, headless=True, url="http://site.test/reused")
        assert r.failed and "nothing was loaded" in r.text and PASSWORD not in r.text, r.text
    finally:
        first.close()
    second = Client(env=env)
    try:
        r = second.call("browser_launch", _timeout=90, headless=True, url="http://site.test/reattached")
        assert r.failed and "nothing was loaded" in r.text and PASSWORD not in r.text, r.text
        # Without a page to load it can still be taken over, which is how it is closed.
        r = second.call("browser_launch", _timeout=90, headless=True, keep_alive=False)
        assert not r.failed and "started without a proxy" in r.text, r.text
        assert not second.call("browser_close", _timeout=40).failed
        r = second.call("browser_launch", _timeout=90, headless=True, url="http://site.test/new", extra_args=ARGS)
        assert not r.failed, r.text
        assert page_text(second) == "origin /new"
        assert not second.call("browser_close", _timeout=40).failed
    finally:
        second.close()
