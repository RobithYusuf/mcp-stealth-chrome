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

        async def update_targets(self):
            raise AssertionError("nodriver could not update its targets")

    tab = asyncio.run(server._open_background_tab(Browser()))
    assert tab.target is info
