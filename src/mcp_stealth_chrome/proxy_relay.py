"""A local relay that logs in to a browser's proxy for it.

Chrome cannot use a proxy that needs a login: measured on Chrome 158, `--proxy-server` with
user:pass in it sent nothing to the proxy and the page failed, and without them the proxy's 407
failed it too (a visible browser would ask the person). SOCKS5 with a login it does not speak at
all. So a launch whose proxy carries a login gives Chrome a relay on 127.0.0.1 instead, with no
login, and the relay forwards every connection to the real proxy with the login added:
- an http(s):// proxy: the relay is an HTTP proxy. CONNECT (https, wss) becomes a CONNECT to the
  proxy with Proxy-Authorization; a plain http request is sent on with the header added and
  `Connection: close`, one request per connection, so no later request on it goes without the login.
- a socks5(h):// proxy: the relay is a SOCKS5 server (Chrome sends it host names, so DNS stays
  remote) that opens each connection through the proxy with the username/password method.

It fails closed: a relay that cannot reach the proxy, or is refused by it, answers an error, and
nothing is ever sent without the proxy. The relay runs on its own thread and event loop, so a busy
server loop does not stall the browser's traffic, and ends when its browser's process is gone (or
after ORPHAN_WAIT when no browser was ever bound to it, a launch refused after it started).

A browser kept alive (keep_alive) outlives this server, so its relay must too: `hand_over` gives the
listening socket, and with it the port Chrome was started with, to a process of its own. That process
reads the login and this file's source from stdin, so the login is in no command line and a reinstall
does not change what runs, and it ends when the browser does.

It listens on 127.0.0.1 only. Another account on the same machine could connect to it while it
runs; the proxy login itself never leaves this process except to the proxy.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlsplit

HEAD_LIMIT = 64 * 1024
CONNECT_TIMEOUT = 20.0
ORPHAN_WAIT = float(os.environ.get("MCP_STEALTH_PROXY_RELAY_ORPHAN_WAIT", "180"))
PID_POLL = 2.0
START_CHECK = 60.0  # seconds between two looks at the browser's start time, against a PID handed out again
HAND_OVER_WAIT = 10.0
# Read once at import, as quit_watch does: a server started before a reinstall hands over its own code.
_SOURCE = Path(__file__).read_text(encoding="utf-8") if "__file__" in globals() else ""
_BOOT = ("import sys; head = sys.stdin.buffer.readline(); "
         "exec(compile(sys.stdin.buffer.read(), 'proxy_relay', 'exec')); _serve_handed_over(head)")


@dataclass
class Upstream:
    scheme: str  # http, https, socks5
    host: str
    port: int
    username: str
    password: str
    masked: str


def parse(proxy: str) -> Optional[Upstream]:
    """The proxy as an Upstream when it carries a login the relay must add, else None (Chrome takes
    a proxy without a login as it is). Raises ValueError for a login on a scheme the relay cannot
    speak (socks4 has no password)."""
    from .helpers import mask_url  # not at the top: the handed-over process runs this file alone
    parts = urlsplit(proxy.strip())
    if parts.username is None and parts.password is None:
        return None
    scheme = (parts.scheme or "http").lower()
    if scheme in ("socks5", "socks5h"):
        scheme = "socks5"
    elif scheme not in ("http", "https"):
        raise ValueError(f"a {scheme}:// proxy cannot take a login; use http, https or socks5")
    if not parts.hostname:
        raise ValueError("the proxy has no host")
    port = parts.port or {"http": 80, "https": 443, "socks5": 1080}[scheme]
    return Upstream(scheme, parts.hostname, port, unquote(parts.username or ""),
                    unquote(parts.password or ""), mask_url(proxy))


@dataclass
class Stats:
    connections: int = 0
    failures: int = 0
    last_failure: str = ""
    started_at: float = field(default_factory=time.time)


class Relay:
    """One relay for one browser. start() returns the URL Chrome gets as --proxy-server."""

    def __init__(self, upstream: Upstream):
        self.upstream = upstream
        self.stats = Stats()
        self.local_url = ""
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._server: Optional[asyncio.AbstractServer] = None
        self._thread: Optional[threading.Thread] = None
        self._pid: Optional[int] = None
        self._stopped = threading.Event()
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None
        self.handed_to: Optional[int] = None

    # ── lifetime ──────────────────────────────────────────────────────
    def start(self) -> str:
        self._thread = threading.Thread(target=self._run, name="mcp-stealth-proxy-relay", daemon=True)
        self._thread.start()
        self._ready.wait(10)
        if self._error is not None or not self.local_url:
            raise RuntimeError(f"the proxy relay did not start: {self._error or 'timed out'}")
        return self.local_url

    def bind_pid(self, pid: Optional[int]) -> None:
        """The browser this relay serves: it ends when that process does."""
        self._pid = pid

    def stop(self) -> None:
        if self._stopped.is_set():
            return
        self._stopped.set()
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)

    def hand_over(self, pid: int, pid_start: str) -> int:
        """Give this relay's port to a process that stays until browser `pid` ends, and return that
        process's PID. This relay takes no new connection then, and carries the open ones on for as
        long as this server runs. Raises RuntimeError, and stays as it was, when that fails."""
        if self.handed_to is not None:
            return self.handed_to
        if not self.running or self._server is None:
            raise RuntimeError("the relay is not running")
        from . import quit_watch
        shared = os.dup(self._server.sockets[0].fileno())
        proc = None
        try:
            head = json.dumps({"fd": shared, "upstream": asdict(self.upstream), "pid": pid,
                               "pid_start": pid_start, "watcher": quit_watch._SCRIPT})
            proc = subprocess.Popen([quit_watch._interpreter(), "-I", "-c", _BOOT, "mcp-stealth-proxy-relay"],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    pass_fds=(shared,), start_new_session=True, cwd="/")
            if _first_line(proc, head.encode() + b"\n" + _SOURCE.encode("utf-8")) != b"ready":
                raise RuntimeError("the relay's own process did not start")
        except BaseException as e:
            if proc is not None:
                proc.kill()
                proc.wait()
            if isinstance(e, RuntimeError) or not isinstance(e, Exception):
                raise
            raise RuntimeError(f"the relay's own process did not start ({type(e).__name__})") from None
        finally:
            os.close(shared)
        self.handed_to = proc.pid
        # Both took connections until here, from one queue, so none was refused in between.
        self._loop.call_soon_threadsafe(self._server.close)
        threading.Thread(target=proc.wait, name="mcp-stealth-proxy-relay-reap", daemon=True).start()
        return proc.pid

    @property
    def running(self) -> bool:
        return not self._stopped.is_set() and bool(self._thread and self._thread.is_alive())

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            self._server = loop.run_until_complete(asyncio.start_server(self._handler(), "127.0.0.1", 0))
            port = self._server.sockets[0].getsockname()[1]
            kind = "socks5" if self.upstream.scheme == "socks5" else "http"
            self.local_url = f"{kind}://127.0.0.1:{port}"
        except BaseException as e:  # reported by start()
            self._error = e
            self._ready.set()
            loop.close()
            return
        self._ready.set()
        self._watch_task = loop.create_task(self._watch())  # held: a loop keeps only a weak one
        try:
            loop.run_forever()
        finally:
            self._stopped.set()
            self._server.close()
            for task in asyncio.all_tasks(loop):
                task.cancel()
            try:
                loop.run_until_complete(asyncio.sleep(0))
            except Exception:
                pass
            loop.close()

    def _handler(self):
        return self._serve_socks if self.upstream.scheme == "socks5" else self._serve_http

    async def _watch(self) -> None:
        started = time.monotonic()
        while not self._stopped.is_set():
            await asyncio.sleep(PID_POLL)
            pid = self._pid
            if pid is None:
                if time.monotonic() - started > ORPHAN_WAIT:
                    break
                continue
            if not _alive(pid):
                break
        self.stop()

    def _fail(self, why: str) -> None:
        self.stats.failures += 1
        self.stats.last_failure = why

    # ── upstream ──────────────────────────────────────────────────────
    async def _open_upstream(self):
        up = self.upstream
        context = ssl.create_default_context() if up.scheme == "https" else None
        return await asyncio.wait_for(
            asyncio.open_connection(up.host, up.port, ssl=context,
                                    server_hostname=up.host if context else None),
            CONNECT_TIMEOUT)

    def _basic(self) -> str:
        token = base64.b64encode(f"{self.upstream.username}:{self.upstream.password}".encode()).decode()
        return f"Basic {token}"

    # ── HTTP relay ────────────────────────────────────────────────────
    async def _serve_http(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.stats.connections += 1
        upstream_writer = None
        try:
            head = await _read_head(reader)
            if head is None:
                return
            lines = head.decode("latin-1").split("\r\n")
            method, target, _version = (lines[0].split(" ") + ["", ""])[:3]
            try:
                up_reader, upstream_writer = await self._open_upstream()
            except Exception as e:
                self._fail(f"the proxy {self.upstream.masked} could not be reached: {type(e).__name__}")
                await _answer(writer, 502, "the proxy could not be reached")
                return
            if method.upper() == "CONNECT":
                upstream_writer.write((f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
                                       f"Proxy-Authorization: {self._basic()}\r\n\r\n").encode("latin-1"))
                await upstream_writer.drain()
                reply = await _read_head(up_reader)
                status = _status(reply)
                if status != 200:
                    self._fail("the proxy refused the login (407)" if status == 407 else
                               f"the proxy answered CONNECT with {status or 'nothing'}")
                    # Never a 407 to Chrome: a visible browser would ask the person for the login.
                    await _answer(writer, 502, f"the proxy refused ({status or 'no answer'})")
                    return
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await _pipe(reader, writer, up_reader, upstream_writer)
                return
            kept = [line for line in lines[1:] if line and line.split(":", 1)[0].strip().lower()
                    not in ("proxy-authorization", "proxy-connection", "connection", "keep-alive")]
            out = "\r\n".join([lines[0], *kept, f"Proxy-Authorization: {self._basic()}",
                               "Connection: close"]) + "\r\n\r\n"
            upstream_writer.write(out.encode("latin-1"))
            await upstream_writer.drain()
            await _pipe(reader, writer, up_reader, upstream_writer,
                        on_407=lambda: self._fail("the proxy refused the login (407)"))
        except Exception as e:
            self._fail(f"{type(e).__name__}")
        finally:
            for w in (writer, upstream_writer):
                if w is not None:
                    w.close()

    # ── SOCKS5 relay ──────────────────────────────────────────────────
    async def _serve_socks(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.stats.connections += 1
        upstream_writer = None
        try:
            greeting = await reader.readexactly(2)
            if greeting[0] != 5:
                return
            await reader.readexactly(greeting[1])
            writer.write(b"\x05\x00")  # no login between Chrome and the relay
            await writer.drain()
            request = await reader.readexactly(4)
            atyp = request[3]
            if atyp == 1:
                address = await reader.readexactly(4)
            elif atyp == 3:
                size = await reader.readexactly(1)
                address = size + await reader.readexactly(size[0])
            elif atyp == 4:
                address = await reader.readexactly(16)
            else:
                return
            port = await reader.readexactly(2)
            if request[1] != 1:  # CONNECT only
                writer.write(b"\x05\x07\x00\x01" + b"\x00" * 6)
                await writer.drain()
                return
            up_reader = None
            try:
                up_reader, upstream_writer = await self._open_upstream()
                code = await self._socks_login_and_connect(up_reader, upstream_writer,
                                                           bytes([atyp]) + address + port)
            except Exception as e:
                self._fail(f"the proxy {self.upstream.masked} could not be reached: {type(e).__name__}")
                code = 1
            writer.write(bytes([5, code, 0, 1]) + b"\x00" * 6)
            await writer.drain()
            if code == 0 and up_reader is not None:
                await _pipe(reader, writer, up_reader, upstream_writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as e:
            self._fail(f"{type(e).__name__}")
        finally:
            for w in (writer, upstream_writer):
                if w is not None:
                    w.close()

    async def _socks_login_and_connect(self, reader, writer, destination: bytes) -> int:
        """SOCKS5 to the proxy with the username/password method (RFC 1929). Returns the reply code
        for Chrome: 0 connected, else the proxy's code, or 1 when the login was refused."""
        writer.write(b"\x05\x01\x02")
        await writer.drain()
        chosen = await asyncio.wait_for(reader.readexactly(2), CONNECT_TIMEOUT)
        if chosen != b"\x05\x02":
            self._fail("the proxy does not offer the username/password method")
            return 1
        user, password = self.upstream.username.encode(), self.upstream.password.encode()
        writer.write(bytes([1, len(user)]) + user + bytes([len(password)]) + password)
        await writer.drain()
        verdict = await asyncio.wait_for(reader.readexactly(2), CONNECT_TIMEOUT)
        if verdict[1] != 0:
            self._fail("the proxy refused the login")
            return 1
        writer.write(b"\x05\x01\x00" + destination)
        await writer.drain()
        reply = await asyncio.wait_for(reader.readexactly(4), CONNECT_TIMEOUT)
        skip = {1: 4, 4: 16}.get(reply[3])
        if skip is None:
            skip = (await reader.readexactly(1))[0]
        await reader.readexactly(skip + 2)
        if reply[1] != 0:
            self._fail(f"the proxy could not connect (SOCKS reply {reply[1]})")
        return reply[1]


async def _read_head(reader: asyncio.StreamReader) -> Optional[bytes]:
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), CONNECT_TIMEOUT)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
        return None
    return head[:-4] if len(head) <= HEAD_LIMIT else None


def _status(head: Optional[bytes]) -> Optional[int]:
    try:
        return int(head.split(b" ", 2)[1]) if head else None
    except (IndexError, ValueError):
        return None


async def _answer(writer: asyncio.StreamWriter, status: int, text: str) -> None:
    body = text.encode()
    writer.write(f"HTTP/1.1 {status} Proxy Relay\r\nContent-Type: text/plain\r\nContent-Length: "
                 f"{len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
    await writer.drain()


async def _pipe(client_reader, client_writer, up_reader, up_writer, on_407=None) -> None:
    async def copy(src, dst, first_check: bool) -> None:
        first = True
        try:
            while True:
                chunk = await src.read(65536)
                if not chunk:
                    break
                if first and first_check and chunk.startswith(b"HTTP/") and _status(chunk) == 407:
                    on_407()
                    # The proxy refused the login: a 407 to Chrome would make it ask the person.
                    chunk = (b"HTTP/1.1 502 Proxy Relay\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    dst.write(chunk)
                    await dst.drain()
                    break
                first = False
                dst.write(chunk)
                await dst.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            try:
                if dst.can_write_eof():
                    dst.write_eof()
            except (OSError, RuntimeError):
                pass

    await asyncio.gather(copy(client_reader, up_writer, False),
                         copy(up_reader, client_writer, on_407 is not None))


def _alive(pid: int) -> bool:
    # state._pid_alive: os.kill(pid, 0) on Windows ends the process instead of probing it.
    from .state import _pid_alive
    return _pid_alive(pid)


def start_for(proxy: str) -> Optional[Relay]:
    """A started relay when `proxy` carries a login, else None. Raises ValueError or RuntimeError."""
    upstream = parse(proxy)
    if upstream is None:
        return None
    relay = Relay(upstream)
    relay.start()
    return relay


# ── a relay in a process of its own, for a kept browser ──────────────────

def _first_line(proc: subprocess.Popen, feed: bytes) -> bytes:
    """Feed the process its stdin and return its first line, or b"" when none came in time."""
    said: list[bytes] = []

    def talk() -> None:
        try:
            proc.stdin.write(feed)
            proc.stdin.close()
            said.append(proc.stdout.readline().strip())
            proc.stdout.close()
        except (OSError, ValueError):
            pass

    thread = threading.Thread(target=talk, name="mcp-stealth-proxy-relay-start", daemon=True)
    thread.start()
    thread.join(HAND_OVER_WAIT)
    return said[0] if said else b""


def _serve_handed_over(head: bytes) -> None:
    """The relay process: serve the inherited socket until the browser is gone."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)  # the server ignores it, and children inherit that
    given = json.loads(head)
    relay = Relay(Upstream(**given["upstream"]))
    pid, start = given["pid"], given["pid_start"]
    watcher = {"__name__": "quit_watcher"}  # its own reader of start times, so both formats agree
    exec(compile(given["watcher"], "quit_watcher", "exec"), watcher)

    def there() -> bool:
        if sys.platform == "win32":
            return False  # never started there, and signal 0 would end the process
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True

    async def serve() -> None:
        server = await asyncio.start_server(relay._handler(), sock=socket.socket(fileno=given["fd"]))
        sys.stdout.write("ready\n")
        sys.stdout.flush()
        looked = time.monotonic()
        while there():
            await asyncio.sleep(PID_POLL)
            if time.monotonic() - looked > START_CHECK:
                looked = time.monotonic()
                now = await asyncio.to_thread(watcher["process_start"], pid, start)
                if now is not None and now != start:
                    break  # the PID is another program's now
        server.close()

    asyncio.run(serve())
    os._exit(0)  # an open connection of a browser that is gone holds nothing up
