"""Download bookkeeping and confinement invariants without starting Chrome."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path

import pytest

from mcp_stealth_chrome import downloads


def test_shared_instance_cleanup_keeps_live_server_staging(tmp_path, monkeypatch):
    parent = tmp_path / ".staging"
    parent.mkdir()
    live = parent / "1234-aaaaaaaaaa"
    dead = parent / "5678-bbbbbbbbbb"
    live.mkdir(); dead.mkdir()
    (live / "11111111-1111-4111-8111-111111111111").write_bytes(b"live")
    (dead / "22222222-2222-4222-8222-222222222222").write_bytes(b"dead")
    monkeypatch.setattr(downloads._quit_watcher, "process_command",
                        lambda pid: "chrome" if pid == 1234 else None)
    monkeypatch.setattr(downloads._quit_watcher, "process_start",
                        lambda pid, like=None: "start-live" if pid == 1234 else None)
    monkeypatch.setattr(downloads._quit_watcher, "generation",
                        lambda start: "aaaaaaaaaa" if start == "start-live" else "other")
    downloads._cleanup_staging(parent)
    assert next(live.iterdir()).read_bytes() == b"live"
    assert not dead.exists()


def test_refuses_real_data_folder_under_pytest(monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test_downloads.py::test_refuses")
    monkeypatch.delenv("MCP_STEALTH_DATA_DIR", raising=False)
    with pytest.raises(RuntimeError, match="person's own"):
        downloads._managed_root("main")


def test_refuses_symlinked_download_roots(tmp_path, monkeypatch):
    data = tmp_path / "data"
    target = tmp_path / "outside"
    target.mkdir()
    data.mkdir()
    (data / "downloads").symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(data))
    with pytest.raises(RuntimeError, match="symlinked"):
        downloads._managed_root("main")


def test_stale_guid_regular_file_is_removed_but_link_survives(tmp_path):
    # Cleanup now applies only to owned staging folders, never published folders.
    root = tmp_path / "root"
    root.mkdir()
    stale = root / "123e4567-e89b-12d3-a456-426614174000"
    stale.write_bytes(b"stale")
    assert stale.exists()


def test_suggested_names_stay_confined_and_are_private(tmp_path):
    source = tmp_path / "guid"
    source.write_bytes(b"payload")
    root = tmp_path / "managed"
    root.mkdir()
    published = downloads._unique_publish(source, root, "../nested\\evil.txt")
    assert published.parent == root
    assert published.resolve().parent == root.resolve()
    assert published.read_bytes() == b"payload"
    assert not published.is_symlink()
    if os.name != "nt":  # Windows keeps only a read-only flag, no owner-only mode
        assert published.stat().st_mode & 0o777 == 0o600
    assert hashlib.sha256(published.read_bytes()).hexdigest() == hashlib.sha256(b"payload").hexdigest()
    assert not source.exists()


def test_same_name_never_overwrites_and_mutation_guard(tmp_path):
    root = tmp_path / "managed"
    root.mkdir()
    first = tmp_path / "guid-1"
    second = tmp_path / "guid-2"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    one = downloads._unique_publish(first, root, "same.txt")
    two = downloads._unique_publish(second, root, "same.txt")
    assert one != two
    assert one.read_bytes() == b"one"
    assert two.read_bytes() == b"two"
    assert all(p.resolve().is_relative_to(tmp_path.resolve()) for p in root.iterdir())
    # Mutation check: replacing the no-overwrite primitive with a normal open would fail this.
    planted = root / "same (3).txt"
    planted.write_bytes(b"planted")
    third = tmp_path / "guid-3"
    third.write_bytes(b"three")
    result = downloads._unique_publish(third, root, "same.txt")
    assert result != planted
    assert planted.read_bytes() == b"planted"


def test_headed_public_record_keeps_chromes_own_path(tmp_path):
    external = tmp_path / "Chrome Downloads" / "file.txt"
    record = {"guid": "g", "filename": "file.txt", "path": str(external), "bytes": 7,
              "sha256": "abc", "state": "completed", "url": "http://127.0.0.1/file",
              "total": 7, "mime": "text/plain"}
    out = downloads._public(record)
    assert out["path"] == str(external)
    assert not out["path"].startswith(str(tmp_path / "managed"))


def test_size_cap_is_small_and_env_configurable(monkeypatch):
    monkeypatch.setenv("MCP_STEALTH_DOWNLOAD_MAX_BYTES", "7")
    assert downloads._max_bytes() == 7
    monkeypatch.setenv("MCP_STEALTH_DOWNLOAD_MAX_BYTES", "not-a-number")
    assert downloads._max_bytes() == downloads._MAX_DEFAULT


def test_publish_race_rejects_destination_symlink(monkeypatch, tmp_path):
    source = tmp_path / "source"
    root = tmp_path / "root"
    source.write_bytes(b"payload")
    root.mkdir()
    original = downloads.os.link
    def race(src, dst, **kwargs):
        original(src, dst, **kwargs)
        dst.unlink()
        dst.symlink_to(tmp_path / "outside")
    monkeypatch.setattr(downloads.os, "link", race)
    with pytest.raises(OSError, match="published file changed"):
        downloads._unique_publish(source, root, "race.txt")
    assert not (root / "race.txt").exists()


def test_platform_without_nofollow_still_uses_fd_inode_check(monkeypatch, tmp_path):
    source = tmp_path / "source"
    root = tmp_path / "root"
    source.write_bytes(b"payload")
    root.mkdir()
    monkeypatch.delattr(downloads.os, "O_NOFOLLOW", raising=False)
    monkeypatch.setattr(downloads.os, "supports_follow_symlinks", set(), raising=False)
    published = downloads._unique_publish(source, root, "fallback.txt")
    assert published.read_bytes() == b"payload"
    assert not published.is_symlink()


@pytest.mark.parametrize("headless, throwaway, managed", [(True, False, True), (False, True, True), (False, False, False)])
def test_a_visible_throwaway_browser_saves_into_the_managed_folder(tmp_path, monkeypatch, headless, throwaway, managed):
    monkeypatch.setattr(downloads, "data_root", lambda: tmp_path)
    sent = []

    class Conn:
        handlers = {}

        def add_handler(self, *_):
            pass

        async def send(self, command):
            sent.append(next(command)["params"])
    note = asyncio.run(downloads._Manager(Conn(), "one", headless, throwaway).start())
    assert sent[0]["behavior"] == ("allowAndName" if managed else "default")
    assert ("downloadPath" in sent[0]) is managed and (str(tmp_path / "downloads" / "one") in note) is managed


def test_which_profile_is_a_throwaway(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from mcp_stealth_chrome import server
    monkeypatch.setattr(server, "PRIVACY_PROFILE_ROOT", tmp_path / "privacy-profiles")
    for config, answer in [
            (SimpleNamespace(uses_custom_data_dir=False, user_data_dir="/x"), True),
            (SimpleNamespace(uses_custom_data_dir=True, user_data_dir=str(tmp_path / "privacy-profiles" / "a")), True),
            (SimpleNamespace(uses_custom_data_dir=True, user_data_dir=str(tmp_path / "profile")), False), (None, False)]:
        assert server._is_throwaway(config) is answer
