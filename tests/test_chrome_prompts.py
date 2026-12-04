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
