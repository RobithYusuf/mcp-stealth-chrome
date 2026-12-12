"""Cross-server registry inventory against real headless Chrome."""
from __future__ import annotations

import json
import os
import pathlib
import signal
import subprocess
import sys
import time

import pytest

from _protocol import Client, SAFE_ARGS
from mcp_stealth_chrome import state
from mcp import types

pytestmark = pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="real Chrome: set MCP_E2E=1")


def _env(root: pathlib.Path) -> dict[str, str]:
    return {
        "MCP_STEALTH_DATA_DIR": str(root),
        "MCP_STEALTH_SERVER_REGISTRY": "1",
        "MCP_STEALTH_KEEP_ALIVE_DIR": str(root / "keep-alive"),
        "MCP_STEALTH_TABS_DIR": str(root / "tabs"),
    }


def _records(root: pathlib.Path) -> list[dict]:
    folder = root / "servers"
    return [json.loads(path.read_text()) for path in sorted(folder.glob("*.json"))] if folder.exists() else []


def _wait(predicate, timeout: float = 15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    return predicate()


def _profiles(root: pathlib.Path) -> dict:
    env = dict(os.environ)
    env.update(_env(root))
    command = [sys.executable, "-c", "from mcp_stealth_chrome.launcher import cli; raise SystemExit(cli(['profiles', '--json']))"]
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _validated_end(pid: int, started: str) -> None:
    """End only the browser generation recorded by this test."""
    assert state._pid_alive(pid), f"browser {pid} already ended before cleanup"
    from mcp_stealth_chrome import _quit_watcher
    assert str(_quit_watcher.process_start(pid)) == str(started)
    os.kill(pid, signal.SIGTERM)
    assert _wait(lambda: not state._pid_alive(pid), 20), f"browser {pid} survived SIGTERM"


def test_inventory_lists_two_servers_and_stale_killed_server(tmp_path):
    first = Client(env=_env(tmp_path / "data"), client_info=types.Implementation(name="client-one", version="1"))
    second = Client(env=_env(tmp_path / "data"), client_info=types.Implementation(name="client-two", version="2"))
    root = tmp_path / "data"
    first_pid = second_pid = None
    first_chrome = second_chrome = None
    try:
        assert not first.call("browser_launch", _timeout=90, url="about:blank", headless=True,
                              persistent=False, extra_args=SAFE_ARGS).failed
        assert not second.call("browser_launch", _timeout=90, url="about:blank", headless=True,
                               persistent=False, extra_args=SAFE_ARGS).failed
        assert first.call("server_status").json()["registry"], first.call("server_status").text
        assert second.call("server_status").json()["registry"], second.call("server_status").text
        print("REGISTRY", first.call("server_status").json()["registry"], second.call("server_status").json()["registry"])
        assert _wait(lambda: len(_records(root)) == 2), _records(root)
        records = _records(root)
        assert all(record.get("client") for record in records), records
        assert {row["name"] for record in records for row in record["client"]} == {"client-one", "client-two"}
        assert all(record.get("instances") for record in records), records
        first_pid, second_pid = (record["pid"] for record in records)
        first_chrome = records[0]["instances"][0]["browser_pid"]
        second_chrome = records[1]["instances"][0]["browser_pid"]
        assert first_chrome and second_chrome
        listing = _profiles(root)
        live = [row for row in listing["profiles"] if row.get("state") == "in_use"]
        assert len(live) == 2, listing
        assert {row["server_pid"] for row in live} == {first_pid, second_pid}
        assert all(row.get("client") for row in live)
        status = second.call("server_status").json()
        assert any(row["pid"] == first_pid for row in status["other_servers"]), status

        assert not first.call("browser_close", _timeout=60).failed
        first.close()
        assert _wait(lambda: len(_records(root)) == 1)

        # Kill only the server generation recorded above; its Chrome remains and must be
        # represented by the stale registry row until this test ends it by validated PID.
        killed = _records(root)[0]
        assert killed["pid"] == second_pid
        assert str(killed["process_start"])
        os.kill(second_pid, signal.SIGKILL)
        assert _wait(lambda: not state._pid_alive(second_pid), 15)
        stale = _profiles(root)
        stale_rows = [row for row in stale["profiles"] if row.get("state") == "stale"]
        assert stale_rows, stale
        assert not any(row.get("state") == "in_use" and row.get("server_pid") == second_pid
                       for row in stale["profiles"]), stale
        _validated_end(second_chrome, killed["instances"][0]["browser_start"])
        second.close()
        assert not state._pid_alive(second_pid)
    finally:
        if first_pid and state._pid_alive(first_pid):
            first.close()
        if second_pid and state._pid_alive(second_pid):
            os.kill(second_pid, signal.SIGKILL)
        if second_chrome and state._pid_alive(second_chrome):
            os.kill(second_chrome, signal.SIGTERM)
