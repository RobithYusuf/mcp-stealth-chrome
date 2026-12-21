"""A test run never starts Chrome on the person's own profiles (server._test_run_profile_refusal)."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import run_marker, server


@pytest.mark.parametrize("sub", ["profile", "profile/Default", "profiles/work", "brave-profile",
                                 "brave-profiles/x"])
def test_a_marked_run_refuses_the_persons_profiles(monkeypatch, sub):
    monkeypatch.setenv(run_marker.ENV, "ab" * 8)
    config = SimpleNamespace(user_data_dir=str(Path.home() / ".mcp-stealth" / sub), host=None, port=None)
    reason = server._test_run_profile_refusal(config)
    assert reason and "person's own profile" in reason


def test_start_chrome_raises_before_any_chrome_starts(monkeypatch):
    monkeypatch.setenv(run_marker.ENV, "cd" * 8)
    started = []
    monkeypatch.setattr(server.nodriver, "start", lambda **kw: started.append(kw))
    config = SimpleNamespace(user_data_dir=str(Path.home() / ".mcp-stealth" / "profile"), host=None, port=None)
    with pytest.raises(RuntimeError, match="person's own profile"):
        asyncio.run(server._start_chrome(config))
    assert started == []


def test_a_reattach_refuses_the_persons_profile_before_it_connects(monkeypatch):
    monkeypatch.setenv(run_marker.ENV, "cd" * 8)
    connected = []
    monkeypatch.setattr(server.nodriver, "start", lambda **kw: connected.append(kw))
    monkeypatch.setattr(server._keep_alive, "release_lock", lambda verdict: None)
    profile = server._persons_home() / ".mcp-stealth" / "profile"
    verdict = {"record": {"pid": 1, "port": 9, "user_data_dir": str(profile)}}
    with pytest.raises(RuntimeError, match="person's own profile"):
        asyncio.run(server._reattach_kept("main", profile, verdict, url="", keep_alive=None, ignored=[]))
    assert connected == []


def test_the_suite_works_in_its_own_data_folder():
    from mcp_stealth_chrome import state
    persons = (server._persons_home() / ".mcp-stealth").resolve()
    for folder in (state.data_root(), state.PROFILE_DIR, state.PROFILES_ROOT, server.PROFILE_DIR,
                   state.SCREENSHOT_DIR, state.EXPORT_DIR):
        assert persons not in (folder.resolve(), *folder.resolve().parents), folder


@pytest.mark.parametrize("where", ["tmp", "privacy", "fallback"])
def test_other_folders_and_unmarked_runs_pass(monkeypatch, tmp_path, where):
    monkeypatch.setenv(run_marker.ENV, "ef" * 8)
    path = {"tmp": tmp_path / "profile",
            "privacy": Path.home() / ".mcp-stealth" / "privacy-profiles" / "p1",
            "fallback": Path.home() / ".mcp-stealth" / "profile-pid1"}[where]
    assert server._test_run_profile_refusal(SimpleNamespace(user_data_dir=str(path))) is None
    monkeypatch.delenv(run_marker.ENV)
    real = SimpleNamespace(user_data_dir=str(Path.home() / ".mcp-stealth" / "profile"))
    assert server._test_run_profile_refusal(real) is None


def test_a_temporary_home_is_not_the_persons(monkeypatch, tmp_path):
    """A server run under a temporary HOME keeps its profile there (test_sessions_http). That folder is
    the test's, so it passes; the account's own ~/.mcp-stealth is still refused under that HOME."""
    if not hasattr(__import__("os"), "getuid"):
        pytest.skip("POSIX only: the account's home comes from the password database")
    persons = server._persons_home()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(run_marker.ENV, "12" * 8)
    assert Path.home() == tmp_path and persons != tmp_path
    test_profile = SimpleNamespace(user_data_dir=str(tmp_path / ".mcp-stealth" / "profile"))
    assert server._test_run_profile_refusal(test_profile) is None
    real = SimpleNamespace(user_data_dir=str(persons / ".mcp-stealth" / "profile"))
    assert "person's own profile" in (server._test_run_profile_refusal(real) or "")
