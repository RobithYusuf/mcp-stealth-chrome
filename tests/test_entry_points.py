"""The ways into the server, and a tab-opening fallback that called a name it never imported."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import server


@pytest.mark.parametrize("module", ["mcp_stealth_chrome", "mcp_stealth_chrome.server"])
def test_python_dash_m_serves(module, tmp_path):
    """`-m mcp_stealth_chrome.server` died in a circular import, `-m mcp_stealth_chrome` did not exist."""
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"}}}
    env = {**os.environ, "MCP_STEALTH_DATA_DIR": str(tmp_path), "MCP_STEALTH_PROFILE_GC": "0"}
    done = subprocess.run([sys.executable, "-m", module], input=json.dumps(request) + "\n",
                          capture_output=True, text=True, timeout=60, env=env)
    assert '"serverInfo"' in done.stdout, done.stderr[-2000:]


def test_background_tab_when_the_target_list_cannot_be_updated():
    """nodriver's update_targets can raise; the fallback connects to the new target itself."""
    info = SimpleNamespace(target_id="T1", type_="page")

    class Connection:
        async def send(self, command):
            method = next(command)["method"]
            return "T1" if method == "Target.createTarget" else [info]

    class Browser:
        connection = Connection()
        config = SimpleNamespace(host="127.0.0.1", port=1)
        websocket_url = "ws://127.0.0.1:1/devtools/browser/x"      # nodriver 0.50's Tab reads it from its parent

        async def update_targets(self):
            raise AssertionError("nodriver could not update its targets")

    tab = asyncio.run(server._open_background_tab(Browser()))
    assert tab.target is info


def test_first_question_to_a_spawned_chrome_keeps_asking():
    """nodriver waited 0.5 s after a refused question; inside a spawn it now asks again at once."""
    import http.server
    import socket
    import threading
    import time

    from nodriver.core.browser import HTTPApi

    from mcp_stealth_chrome import patches

    class Version(http.server.BaseHTTPRequestHandler):
        def do_get(self):  # nodriver sends the method in lower case
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"Browser": "x"}')

        def log_message(self, *args):
            pass

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    started: list = []

    def serve_late():
        time.sleep(0.2)
        started.append(http.server.HTTPServer(("127.0.0.1", port), Version))
        started[0].serve_forever()

    async def ask(window):
        token = patches.SPAWN_POLL.set(window)
        try:
            return await HTTPApi(("127.0.0.1", port)).get("version")
        finally:
            patches.SPAWN_POLL.reset(token)

    with pytest.raises(OSError):
        asyncio.run(ask(None))  # a connect to a running Chrome asks once, as before
    threading.Thread(target=serve_late, daemon=True).start()
    try:
        assert asyncio.run(ask(5.0)) == {"Browser": "x"}
    finally:
        if started:
            started[0].shutdown()
            started[0].server_close()


@pytest.mark.parametrize("changes, at_least, at_most", [(0, 0.1, 0.4), (6, 0.25, 0.5), (999, 0.5, 0.8)])
def test_startup_wait_ends_when_the_pages_hold_still(changes, at_least, at_most):
    import time

    class Browser:
        calls = 0

        async def send(self, command):
            next(command)
            self.calls += 1
            return [SimpleNamespace(target_id=f"T{min(self.calls, changes)}", type_="page")]

    started = time.monotonic()
    asyncio.run(server._wait_startup_targets(Browser()))
    assert at_least <= time.monotonic() - started < at_most
