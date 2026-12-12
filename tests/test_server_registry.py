import json
import os
import stat
from pathlib import Path

from mcp_stealth_chrome import server_registry as registry
from mcp_stealth_chrome import state


def test_record_is_private_and_filters_sensitive_fields(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv(registry.ENV_START, "start-1")
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    assert registry.start(tmp_path, version="1", transport="stdio") is None
    try:
        path = registry.record_path(tmp_path, start="start-1")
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


def test_stale_server_by_pid_and_start_time(monkeypatch):
    record = {"pid": os.getpid(), "process_start": "wrong"}
    monkeypatch.setattr(registry._watcher, "process_start", lambda _pid: "right")
    assert registry.validate_server(record) == ("stale", "server PID start time changed")
    monkeypatch.setattr(state, "_pid_alive", lambda _pid: False)
    assert registry.validate_server({"pid": 99, "process_start": "right"})[0] == "stale"


def test_remove_ended_exact_files_only(tmp_path, monkeypatch):
    folder = tmp_path / "servers"
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    folder.mkdir()
    payload = {"pid": 999999, "process_start": "x", "instances": []}
    dead = folder / "999999-x.json"
    dead.write_text(json.dumps(payload))
    (folder / "odd.json").write_text("{}")
    (folder / "link.json").symlink_to(dead)
    (folder / "directory.json").mkdir()
    assert registry.remove_ended(tmp_path) == [str(dead)]
    assert (folder / "odd.json").exists()
    assert (folder / "link.json").is_symlink()
    assert (folder / "directory.json").is_dir()


def test_registry_refuses_real_data_root_under_pytest(monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test")
    assert registry._write_allowed(Path.home() / ".mcp-stealth") is False


def test_reader_rejects_stale_record_as_running(tmp_path, monkeypatch):
    folder = tmp_path / "servers"
    folder.mkdir()
    (folder / "123-x.json").write_text(json.dumps({"pid": 123, "process_start": "old", "instances": []}))
    monkeypatch.setattr(registry._state, "_pid_alive", lambda _pid: True)
    monkeypatch.setattr(registry._watcher, "process_start", lambda _pid: "new")
    record = registry.read_records(tmp_path)[0]
    assert record["_state"] == "stale"


def test_inventory_marks_stale_server_as_stale(tmp_path, monkeypatch):
    root = tmp_path / "data"
    profile = tmp_path / "temporary-profile"
    profile.mkdir()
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
    assert rows[0]["profile"] == str(profile)


def test_inventory_requires_root_argument(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (root / "profile").mkdir()
    assert registry.inventory(root)["profiles"] == [
        {"name": "profile", "profile": str(root / "profile"), "browser": "chrome",
         "kind": "main", "last_change": (root / "profile").stat().st_mtime, "state": "not_running"}
    ]


def test_allowed_field_cannot_carry_url(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.ENV_SWITCH, "1")
    monkeypatch.setenv(registry.ENV_START, "x")
    assert registry.start(tmp_path, version="https://bad", transport="stdio") is None
    try:
        path = registry.record_path(tmp_path, start="x")
        assert "https://" not in path.read_text()
    finally:
        registry.stop()
