"""proxy_relay: Chrome's local relay to a proxy that needs a login. No browser here: the relay is
driven over sockets against stand-in proxies on 127.0.0.1 that require a login.
The real-Chrome side is tests/test_proxy_relay_e2e.py."""

import base64
import http.client
import os
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time

import pytest

from mcp_stealth_chrome import proxy_relay, quit_watch

USER, PASSWORD = "acct", "SENTINEL_PW"


class _Origin(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class _OriginHandler(socketserver.StreamRequestHandler):
    """A plain HTTP server that answers with the request line it got."""

    def handle(self):
        line = self.rfile.readline().decode().strip()
        while self.rfile.readline() not in (b"\r\n", b""):
            pass
        body = f"origin saw {line}".encode()
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)


class _HttpProxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    seen: list = []


class _HttpProxyHandler(socketserver.StreamRequestHandler):
    """An HTTP proxy that requires the login and forwards anything to the origin."""

    def origin_port(self, method):
        return self.server.origin_port

    def handle(self):
        head = []
        while True:
            line = self.rfile.readline()
            if line in (b"\r\n", b""):
                break
            head.append(line.decode().strip())
        auth = next((h.split(":", 1)[1].strip() for h in head[1:] if h.lower().startswith("proxy-authorization")), "")
        _HttpProxy.seen.append((head[0], auth))
        if auth != "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode():
            self.wfile.write(b"HTTP/1.1 407 Login\r\nProxy-Authenticate: Basic\r\nContent-Length: 0\r\n\r\n")
            return
        method, target, _ = head[0].split(" ")
        origin = socket.create_connection(("127.0.0.1", self.origin_port(method)))
        if method == "CONNECT":
            self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
        else:
            path = "/" + target.split("/", 3)[3]
            origin.sendall(f"{method} {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        _splice(self.connection, origin)


class _SocksProxyHandler(socketserver.StreamRequestHandler):
    """A SOCKS5 proxy that requires the username/password method."""
    seen: list = []

    def handle(self):
        n = self.rfile.read(2)[1]
        methods = self.rfile.read(n)
        if 2 not in methods:
            self.wfile.write(b"\x05\xff")
            return
        self.wfile.write(b"\x05\x02")
        ulen = self.rfile.read(2)[1]
        user = self.rfile.read(ulen).decode()
        plen = self.rfile.read(1)[0]
        password = self.rfile.read(plen).decode()
        _SocksProxyHandler.seen.append((user, password))
        if (user, password) != (USER, PASSWORD):
            self.wfile.write(b"\x01\x01")
            return
        self.wfile.write(b"\x01\x00")
        ver, cmd, _, atyp = self.rfile.read(4)
        host = self.rfile.read(self.rfile.read(1)[0]).decode() if atyp == 3 else socket.inet_ntoa(self.rfile.read(4))
        struct.unpack(">H", self.rfile.read(2))
        _SocksProxyHandler.seen.append(("connect", host))
        origin = socket.create_connection(("127.0.0.1", self.server.origin_port))
        self.wfile.write(b"\x05\x00\x00\x01" + b"\x00" * 6)
        _splice(self.connection, origin)


def _splice(a, b):
    def pump(src, dst):
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass
    t = threading.Thread(target=pump, args=(b, a), daemon=True)
    t.start()
    pump(a, b)
    t.join(5)


def _serve(server_cls, handler, **attrs):
    srv = server_cls(("127.0.0.1", 0), handler)
    for k, v in attrs.items():
        setattr(srv, k, v)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture(scope="module")
def origin():
    srv = _serve(_Origin, _OriginHandler)
    yield srv.server_address[1]
    srv.shutdown()


@pytest.fixture()
def http_proxy(origin):
    _HttpProxy.seen = []
    srv = _serve(_HttpProxy, _HttpProxyHandler, origin_port=origin)
    yield srv.server_address[1]
    srv.shutdown()


@pytest.fixture()
def socks_proxy(origin):
    _SocksProxyHandler.seen = []
    srv = _serve(_Origin, _SocksProxyHandler, origin_port=origin)
    yield srv.server_address[1]
    srv.shutdown()


def _relay(url):
    relay = proxy_relay.start_for(url)
    assert relay is not None and relay.local_url.startswith(("http://127.0.0.1:", "socks5://127.0.0.1:"))
    return relay


def _get_through(relay, path="/page"):
    port = int(relay.local_url.rsplit(":", 1)[1])
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", f"http://site.test{path}")
    response = conn.getresponse()
    return response.status, response.read().decode()


def test_only_a_proxy_with_a_login_gets_a_relay():
    assert proxy_relay.parse("http://h:1") is None and proxy_relay.start_for("socks5://h:1") is None
    up = proxy_relay.parse("socks5h://a%40b:p%3Aw@h:9")
    assert (up.scheme, up.username, up.password, up.port) == ("socks5", "a@b", "p:w", 9)
    assert "p%3Aw" not in up.masked and "p:w" not in up.masked
    with pytest.raises(ValueError, match="socks4"):
        proxy_relay.parse("socks4://u:p@h:1")


def test_a_plain_request_goes_through_with_the_login(http_proxy):
    relay = _relay(f"http://{USER}:{PASSWORD}@127.0.0.1:{http_proxy}")
    try:
        status, body = _get_through(relay)
        assert status == 200 and body == "origin saw GET /page HTTP/1.1", body
        assert _HttpProxy.seen[-1][0] == "GET http://site.test/page HTTP/1.1"
    finally:
        relay.stop()


def test_connect_goes_through_with_the_login(http_proxy):
    relay = _relay(f"http://{USER}:{PASSWORD}@127.0.0.1:{http_proxy}")
    try:
        port = int(relay.local_url.rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.set_tunnel("secure.test", 443)
        conn.request("GET", "/tunnel")
        response = conn.getresponse()
        assert response.status == 200 and response.read() == b"origin saw GET /tunnel HTTP/1.1"
        assert _HttpProxy.seen[-1][0] == "CONNECT secure.test:443 HTTP/1.1"
    finally:
        relay.stop()


def test_a_refused_login_is_an_error_never_a_407(http_proxy):
    relay = _relay(f"http://{USER}:wrong@127.0.0.1:{http_proxy}")
    try:
        status, _ = _get_through(relay)
        assert status == 502  # a 407 would make a visible Chrome ask the person for the login
        assert relay.stats.last_failure == "the proxy refused the login (407)"
        port = int(relay.local_url.rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.set_tunnel("secure.test", 443)
        with pytest.raises(OSError, match="502"):
            conn.request("GET", "/")
        assert "refused" in relay.stats.last_failure and "wrong" not in relay.stats.last_failure
    finally:
        relay.stop()


def test_an_unreachable_proxy_is_an_error(http_proxy):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    relay = _relay(f"http://{USER}:{PASSWORD}@127.0.0.1:{dead}")
    try:
        assert _get_through(relay)[0] == 502
        assert "could not be reached" in relay.stats.last_failure and PASSWORD not in relay.stats.last_failure
    finally:
        relay.stop()


def _socks_connect(relay, host):
    port = int(relay.local_url.rsplit(":", 1)[1])
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    s.sendall(b"\x05\x01\x00")
    assert s.recv(2) == b"\x05\x00"
    s.sendall(b"\x05\x01\x00\x03" + bytes([len(host)]) + host.encode() + struct.pack(">H", 80))
    return s, s.recv(10)


def test_socks5_goes_through_with_the_login_and_keeps_names_remote(socks_proxy):
    relay = _relay(f"socks5://{USER}:{PASSWORD}@127.0.0.1:{socks_proxy}")
    try:
        s, reply = _socks_connect(relay, "site.test")
        assert reply[1] == 0
        s.sendall(b"GET /s HTTP/1.1\r\nHost: site.test\r\n\r\n")
        data = b""
        while chunk := s.recv(4096):
            data += chunk
        s.close()
        assert data.endswith(b"origin saw GET /s HTTP/1.1")
        assert _SocksProxyHandler.seen == [(USER, PASSWORD), ("connect", "site.test")]
    finally:
        relay.stop()


def test_socks5_with_a_refused_login_fails(socks_proxy):
    relay = _relay(f"socks5://{USER}:wrong@127.0.0.1:{socks_proxy}")
    try:
        s, reply = _socks_connect(relay, "site.test")
        s.close()
        assert reply[1] != 0 and relay.stats.last_failure == "the proxy refused the login"
    finally:
        relay.stop()


def test_the_relay_ends_with_its_browser(http_proxy, monkeypatch):
    monkeypatch.setattr(proxy_relay, "PID_POLL", 0.05)
    relay = _relay(f"http://{USER}:{PASSWORD}@127.0.0.1:{http_proxy}")
    alive = {"yes": True}
    monkeypatch.setattr(proxy_relay, "_alive", lambda _pid: alive["yes"])
    relay.bind_pid(12345)
    time.sleep(0.3)
    assert relay.running
    alive["yes"] = False
    for _ in range(50):
        if not relay.running:
            break
        time.sleep(0.05)
    assert not relay.running


def test_an_unbound_relay_ends_after_the_orphan_wait(http_proxy, monkeypatch):
    monkeypatch.setattr(proxy_relay, "PID_POLL", 0.05)
    monkeypatch.setattr(proxy_relay, "ORPHAN_WAIT", 0.2)
    relay = _relay(f"http://{USER}:{PASSWORD}@127.0.0.1:{http_proxy}")
    for _ in range(60):
        if not relay.running:
            break
        time.sleep(0.05)
    assert not relay.running


def _gone(port, within=10):
    for _ in range(int(within / 0.1)):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except OSError:
            return True
        time.sleep(0.1)
    return False


@pytest.fixture
def browser():
    """A process standing in for the browser a relay belongs to."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield process
    process.kill()
    process.wait()


@pytest.mark.skipif(os.name != "posix", reason="keep_alive, and with it the hand-over, is POSIX only")
@pytest.mark.parametrize("scheme", ["http", "socks5"])
def test_a_handed_over_relay_outlives_this_one_and_ends_with_its_browser(http_proxy, socks_proxy, browser, scheme):
    upstream = http_proxy if scheme == "http" else socks_proxy
    relay = _relay(f"{scheme}://{USER}:{PASSWORD}@127.0.0.1:{upstream}")
    port = int(relay.local_url.rsplit(":", 1)[1])
    try:
        pid = relay.hand_over(browser.pid, quit_watch._watcher.process_start(browser.pid))
        assert relay.hand_over(browser.pid, "") == pid, "handed over once"
        command = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
        assert "mcp-stealth-proxy-relay" in command and PASSWORD not in command
    finally:
        relay.stop()
        relay._thread.join(5)
    if scheme == "http":
        assert _get_through(relay) == (200, "origin saw GET /page HTTP/1.1")
    else:
        s, reply = _socks_connect(relay, "site.test")
        s.close()
        assert reply[1] == 0
    os.kill(pid, 0)
    browser.kill()
    browser.wait()
    assert _gone(port), "the relay's process stayed after its browser"


@pytest.mark.skipif(os.name != "posix", reason="keep_alive, and with it the hand-over, is POSIX only")
def test_a_hand_over_that_fails_leaves_the_relay_as_it_was(http_proxy, browser, monkeypatch):
    monkeypatch.setattr(proxy_relay, "_BOOT", "raise SystemExit(1)")
    relay = _relay(f"http://{USER}:{PASSWORD}@127.0.0.1:{http_proxy}")
    try:
        with pytest.raises(RuntimeError, match="did not start") as failed:
            relay.hand_over(browser.pid, "x")
        assert PASSWORD not in str(failed.value) and failed.value.__cause__ is None
        assert relay.handed_to is None and _get_through(relay)[0] == 200
    finally:
        relay.stop()
