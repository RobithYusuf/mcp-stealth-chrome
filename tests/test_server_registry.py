import json
import os
import sys
import stat
import threading
import time
from pathlib import Path

import pytest

from mcp_stealth_chrome import server_registry as registry
from mcp_stealth_chrome import state


def test_record_is_private_and_filters_sensitive_fields(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv(registry.ENV_START, "start-1")
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    assert registry.start(tmp_path, version="1", transport="stdio") is None
    try:
        path = registry.record_path(tmp_path, start="start-1")
        if os.name != "nt":  # Windows keeps only a read-only flag: every mode reads 0o777 or 0o666
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        registry.refresh([{"instance_id": "main", "profile": "https://secret.invalid",
                           "url": "https://secret.invalid", "port": 123, "websocket": "ws://x",
                           "cookie": "secret", "proxy": True}])
        data = json.loads(path.read_text())
        text = path.read_text()
        assert "https://" not in text and "websocket" not in text and "cookie" not in text
        assert "url" not in data["instances"][0]
        assert registry._safe_instance({"profile": "https://secret.invalid"})["profile"] == "unknown"
    finally:
        registry.stop()


def test_inventory_uses_given_root_not_default(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (root / "profile").mkdir()
    monkeypatch.setattr(state, "data_root", lambda: tmp_path / "default-empty")
    found = registry.inventory(root)
    assert [row["profile"] for row in found["profiles"]] == [str(root / "profile")]


def test_stale_server_by_pid(monkeypatch):
    monkeypatch.setattr(state, "_pid_alive", lambda _pid: False)
    assert registry.validate_server({"pid": 99, "process_start": "right"})[0] == "stale"


@pytest.mark.skipif(sys.platform == "win32", reason=(
    "server_registry._pid_identity reads no process start time on Windows and says unknown"))
def test_stale_server_by_start_time(monkeypatch):
    record = {"pid": os.getpid(), "process_start": "wrong"}
    monkeypatch.setattr(registry._watcher, "process_start", lambda _pid: "right")
    assert registry.validate_server(record) == ("stale", "server PID start time changed")


def test_windows_says_unknown_rather_than_live(monkeypatch):
    monkeypatch.setattr(registry.sys, "platform", "win32")
    monkeypatch.setattr(state, "_pid_alive", lambda _pid: True)
    assert registry.validate_server({"pid": 99, "process_start": "x"}) == (
        "unknown", "process start time is unavailable on Windows")


def test_stop_without_getuid_does_not_raise(tmp_path, monkeypatch):
    """Windows has no os.getuid: removing the record at exit raised AttributeError there."""
    folder = tmp_path / "servers"
    folder.mkdir()
    record = folder / "123-x.json"
    record.write_text("{}")
    monkeypatch.delattr(registry.os, "getuid", raising=False)
    assert registry._unlink_owned_single(record, tmp_path) is True
    assert not record.exists()


def test_remove_ended_exact_files_only(tmp_path, monkeypatch):
    folder = tmp_path / "servers"
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    folder.mkdir()
    payload = {"pid": 999999, "process_start": "x", "instances": []}
    dead = folder / "999999-x.json"
    dead.write_text(json.dumps(payload))
    outside = tmp_path / "outside-record.json"
    os.link(dead, outside)
    (folder / "odd.json").write_text("{}")
    (folder / "link.json").symlink_to(dead)
    (folder / "directory.json").mkdir()
    assert registry.remove_ended(tmp_path) == []
    assert dead.exists() and outside.exists()
    dead.unlink()
    assert registry.remove_ended(tmp_path) == []
    assert (folder / "odd.json").exists()
    assert (folder / "link.json").is_symlink()
    assert (folder / "directory.json").is_dir()


def test_servers_symlink_and_hardlink_are_not_written_or_removed(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "servers").symlink_to(target, target_is_directory=True)
    monkeypatch.setenv(registry.ENV_START, "x")
    assert registry.start(tmp_path, version="1", transport="stdio")
    registry.stop()
    assert not list(target.iterdir())
    (tmp_path / "servers").unlink()
    folder = tmp_path / "servers-real"
    folder.mkdir()
    path = folder / "123-x.json"
    path.write_text(json.dumps({"pid": 123, "process_start": "x", "instances": []}))
    outside = tmp_path / "outside.json"
    os.link(path, outside)
    (tmp_path / "servers").mkdir()
    linked = tmp_path / "servers" / "123-x.json"
    linked.write_text(json.dumps({"pid": 999999, "process_start": "x", "instances": []}))
    linked_outside = tmp_path / "linked-outside.json"
    os.link(linked, linked_outside)
    assert registry.remove_ended(tmp_path) == []
    assert linked.exists() and linked_outside.exists()
    assert registry._unlink_owned_single(path, tmp_path) is False
    assert path.exists() and outside.exists()


def test_registry_refuses_real_data_root_under_pytest(monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test")
    assert registry._write_allowed(Path.home() / ".mcp-stealth") is False


@pytest.mark.skipif(sys.platform == "win32", reason=(
    "server_registry._pid_identity reads no process start time on Windows and says unknown"))
def test_reader_rejects_stale_record_as_running(tmp_path, monkeypatch):
    folder = tmp_path / "servers"
    folder.mkdir()
    (folder / "123-x.json").write_text(json.dumps({"pid": 123, "process_start": "old", "instances": []}))
    monkeypatch.setattr(registry._state, "_pid_alive", lambda _pid: True)
    monkeypatch.setattr(registry._watcher, "process_start", lambda _pid: "new")
    record = registry.read_records(tmp_path)[0]
    assert record["_state"] == "stale"


@pytest.mark.skipif(sys.platform == "win32", reason=(
    "server_registry._pid_identity reads no process start time on Windows and says unknown"))
def test_inventory_marks_stale_server_as_stale(tmp_path, monkeypatch):
    root = tmp_path / "data"
    profile = root / "profile"
    profile.mkdir(parents=True)
    folder = root / "servers"
    folder.mkdir(parents=True)
    (folder / "123-x.json").write_text(json.dumps({
        "pid": 123, "process_start": "old", "cwd": str(tmp_path), "client": {"x": "1"},
        "instances": [{"instance_id": "main", "profile": str(profile), "browser_pid": 456,
                       "browser_start": "old", "tabs": 1}],
    }))
    monkeypatch.setattr(registry._state, "_pid_alive", lambda _pid: True)
    monkeypatch.setattr(registry._watcher, "process_start", lambda _pid: "new")
    rows = registry.inventory(root)["profiles"]
    assert rows[0]["state"] == "stale"
    assert rows[0]["reason"] == "server PID start time changed"
    assert rows[0]["server_pid"] == 123
    assert rows[0]["client"] == {"x": "1"}
    assert registry.inventory(root)["profiles"][0]["state"] == "stale"
    assert rows[0].get("instance") == "main"
    assert rows[0]["profile"] == str(profile)


def test_inventory_requires_root_argument(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (root / "profile").mkdir()
    assert registry.inventory(root)["profiles"] == [
        {"name": "profile", "profile": str(root / "profile"), "browser": "chrome",
         "kind": "main", "last_change": (root / "profile").stat().st_mtime, "state": "not_running"}
    ]


def test_refresh_provider_runs_off_tool_path(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    monkeypatch.setenv(registry.ENV_START, "refresh-test")
    assert registry.start(tmp_path, version="1", transport="stdio") is None
    try:
        def slow():
            import time
            time.sleep(2)
            return []
        registry.set_provider(slow)
        started = time.monotonic()
        registry.request_refresh()
        assert time.monotonic() - started < 0.1
    finally:
        registry.set_provider(None)
        registry.stop()


def test_tool_completion_signal_does_not_wait_for_provider(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    monkeypatch.setenv(registry.ENV_START, "hook-test")
    assert registry.start(tmp_path, version="1", transport="stdio") is None
    try:
        def slow():
            time.sleep(2)
            return []
        registry.set_provider(slow)
        from mcp_stealth_chrome import server
        started = time.perf_counter()
        server._registry_after_tool("synthetic_tool")
        elapsed = time.perf_counter() - started
        assert elapsed < 0.1
    finally:
        registry.set_provider(None)
        registry.stop()


def test_refresh_provider_and_clients_are_recorded(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    monkeypatch.setenv(registry.ENV_START, "client-test")
    assert registry.start(tmp_path, version="1", transport="http") is None
    try:
        first_session, second_session = object(), object()
        registry.observe_client("one", "1", session=first_session)
        registry.observe_client("two", "2", session=second_session)
        data = json.loads(registry.record_path(tmp_path, start="client-test").read_text())
        assert {row["name"] for row in data["client"]} == {"one", "two"}
    finally:
        registry.stop()

def test_allowed_field_cannot_carry_url(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    monkeypatch.setenv(registry.ENV_START, "x")
    assert registry.start(tmp_path, version="https://bad", transport="stdio") is None
    try:
        path = registry.record_path(tmp_path, start="x")
        assert "https://" not in path.read_text()
    finally:
        registry.stop()


class _StopWatch(Exception):
    pass


def _run_profiles_cli(tmp_path, monkeypatch, capsys, *args, snapshots=1):
    from mcp_stealth_chrome import launcher
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(tmp_path))
    (tmp_path / "profile").mkdir(exist_ok=True)
    taken = []
    real_sleep = launcher.time.sleep
    caller = threading.current_thread()

    def sleep(seconds):
        # launcher.time is the time module itself, so the registry's refresh thread, started by
        # an earlier test, sleeps through this too: counted, it ended the watch one look early.
        if threading.current_thread() is not caller:
            return real_sleep(seconds)
        taken.append(1)
        if len(taken) >= snapshots:
            raise _StopWatch

    monkeypatch.setattr(launcher.time, "sleep", sleep)
    try:
        assert launcher.cli(["profiles", *args]) == launcher.EXIT_OK
    except _StopWatch:
        pass
    return capsys.readouterr().out


def test_profiles_cli_prints_an_aligned_table_by_default(tmp_path, monkeypatch, capsys):
    out = _run_profiles_cli(tmp_path, monkeypatch, capsys)
    lines = out.splitlines()
    assert lines[0].split() == ["NAME", "STATE", "SERVER", "CLIENT", "BROWSER", "KIND"]
    assert lines[1].split()[0] == "profile"
    # Columns line up: each header word starts where its column does.
    assert lines[0].index("STATE") == lines[1].index(lines[1].split()[1])


def test_profiles_cli_json_is_one_document(tmp_path, monkeypatch, capsys):
    out = _run_profiles_cli(tmp_path, monkeypatch, capsys, "--json")
    assert {"profiles", "servers"} <= set(json.loads(out))


def test_profiles_cli_watch_json_is_one_object_per_line(tmp_path, monkeypatch, capsys):
    out = _run_profiles_cli(tmp_path, monkeypatch, capsys, "--watch", "--json", snapshots=2)
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 2
    assert all("profiles" in json.loads(line) for line in lines)


def test_profiles_cli_watch_writes_no_terminal_codes_when_redirected(tmp_path, monkeypatch, capsys):
    out = _run_profiles_cli(tmp_path, monkeypatch, capsys, "--watch", snapshots=2)
    assert "\033[" not in out
    assert out.count("NAME") == 2
