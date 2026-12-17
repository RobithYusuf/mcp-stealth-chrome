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
