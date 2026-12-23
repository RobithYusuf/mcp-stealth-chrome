"""Chrome prompt preference writer: only server-owned profiles are changed."""
import json
from pathlib import Path

import pytest

from mcp_stealth_chrome import brave, chrome_prompts, settings


@pytest.fixture
def sfile(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setenv(settings.ENV_FILE, str(path))
    monkeypatch.delenv("MCP_STEALTH_CHROME_PROMPTS", raising=False)
    return path


def _prefs(root: Path) -> dict:
    return json.loads((root / "Default" / "Preferences").read_text())


def _seed(root: Path, data=None) -> None:
    (root / "Default").mkdir(parents=True)
    (root / "Default" / "Preferences").write_text(json.dumps(data or {}))


def test_off_writes_all_prompt_preferences_and_on_restores(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    _seed(root, {"profile": {"name": "agent"}})
    monkeypatch.setattr(brave, "_refuse_unless_free", lambda _root: None)

    out = chrome_prompts.apply(root, [], True)
    assert out.not_written == []
    prefs = _prefs(root)
    for key, value in chrome_prompts.PREFERENCES.items():
        node = prefs
        for part in key.split("."):
            node = node[part]
        assert node is value or node == value
    assert out.written == {"Default/Preferences": sorted(chrome_prompts.PREFERENCES)}
    assert _prefs(root)["profile"]["name"] == "agent"

    out = chrome_prompts.apply(root, [], False)
    assert sorted(out.restored) == sorted(chrome_prompts.PREFERENCES)
    assert _prefs(root)["profile"] == {"name": "agent"}
    assert not (root / chrome_prompts.MARKER).exists()

def test_marker_keeps_each_subprofile_and_on_restores_both(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    _seed(root)
    monkeypatch.setattr(brave, "_refuse_unless_free", lambda _root: None)
    first = chrome_prompts.apply(root, [], True)
    assert first.written["Default/Preferences"]
    (root / "Profile 1").mkdir()
    (root / "Profile 1" / "Preferences").write_text(json.dumps({}))
    second = chrome_prompts.apply(root, ["--profile-directory=Profile 1"], True)
    marker = json.loads((root / chrome_prompts.MARKER).read_text())
    assert set(marker["files"]) == {"Default/Preferences", "Profile 1/Preferences"}
    assert second.written["Profile 1/Preferences"]
    restored = chrome_prompts.apply(root, ["--profile-directory=Profile 1"], False)
    assert len(restored.restored) == len(chrome_prompts.PREFERENCES) * 2
    assert not (root / chrome_prompts.MARKER).exists()
    assert not _prefs(root).get("credentials_enable_service")
    assert not _prefs(root).get("profile", {}).get("password_manager_enabled")
    assert not _prefs(root).get("signin", {}).get("interception_enabled")


def test_caller_profile_busy_or_protected_is_not_written(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    _seed(root)
    before = (root / "Default" / "Preferences").read_bytes()
    out = chrome_prompts.apply(root, [], True, owned=False)
    assert out.written == {} and (root / "Default" / "Preferences").read_bytes() == before
    assert "person's profile" in out.note()

    monkeypatch.setattr(brave, "_refuse_unless_free", lambda _root: (_ for _ in ()).throw(
        ValueError("profile is in use (its lock is held)")))
    out = chrome_prompts.apply(root, [], True)
    assert out.written == {} and (root / "Default" / "Preferences").read_bytes() == before
    assert "in use" in out.note()


def test_mac_protected_keys_are_reported(tmp_path, monkeypatch):
    root = tmp_path / "profile"
    _seed(root, {"protection": {"macs": {"credentials_enable_service": "mac"}}})
    monkeypatch.setattr(brave, "_refuse_unless_free", lambda _root: None)
    out = chrome_prompts.apply(root, [], True)
    assert ("credentials_enable_service", "Chrome protects it with a MAC and would reset it") in out.not_written
    assert _prefs(root)["profile"]["password_manager_enabled"] is False


def test_setting_has_off_default_and_environment(sfile, monkeypatch):
    assert settings.resolve("chrome_prompts")["value"] == "off"
    monkeypatch.setenv("MCP_STEALTH_CHROME_PROMPTS", "on")
    assert settings.resolve("chrome_prompts") == {
        "value": "on", "source": "env MCP_STEALTH_CHROME_PROMPTS"
    }


def test_a_folder_made_for_this_launch_reads_its_lock_and_not_the_process_list(tmp_path, monkeypatch):
    from mcp_stealth_chrome import state

    def no_scan(*_a):
        raise AssertionError("the process list was read")
    monkeypatch.setattr(state, "process_table", no_scan)
    out = chrome_prompts.apply(tmp_path / "fresh", [], True, temporary=True)
    assert out.written == {"Default/Preferences": sorted(chrome_prompts.PREFERENCES)}
    monkeypatch.setattr(state, "chrome_lock_state", lambda _root: ("held", 1))
    refused = chrome_prompts.apply(tmp_path / "held", [], True, temporary=True)
    assert not refused.written and "in use" in str(refused.not_written)


def test_only_a_launch_without_a_profile_of_its_own_counts_as_temporary(tmp_path, monkeypatch):
    from mcp_stealth_chrome import server
    seen = []
    monkeypatch.setattr(chrome_prompts, "apply", lambda *a, temporary=False, **k: seen.append(temporary)
                        or chrome_prompts.Outcome(enabled=True, mode="off"))
    server._apply_chrome_prompts(server.Config(headless=True), "chrome", owned=True)
    server._apply_chrome_prompts(server.Config(headless=True, user_data_dir=str(tmp_path)), "chrome", owned=True)
    assert seen == [True, False]
def test_the_leaked_password_window_is_switched_off_in_throwaway_profiles_only(tmp_path, monkeypatch):
    monkeypatch.setattr(brave, "_refuse_unless_free", lambda _root: None)
    for throwaway in (False, True):
        root = tmp_path / str(throwaway)
        _seed(root, {})
        chrome_prompts.apply(root, [], True, throwaway=throwaway)
        assert ("password_manager_leak_detection" in _prefs(root)["profile"]) is throwaway
    assert _prefs(root)["profile"]["password_manager_leak_detection"] is False
