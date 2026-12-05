"""The upload_file path policy, before any browser receives a local path."""
from pathlib import Path

import pytest

from mcp_stealth_chrome import settings
from mcp_stealth_chrome.tools import interaction


def _setup(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(interaction, "data_root", lambda: home / ".mcp-stealth")
    monkeypatch.setenv(settings.ENV_FILE, str(tmp_path / "settings.json"))
    monkeypatch.delenv("MCP_STEALTH_UPLOAD_FILES", raising=False)
    return home


@pytest.mark.parametrize("relative", [
    ".ssh/id_rsa", ".aws/config", "Library/Application Support/x", ".mcp-stealth/profile",
    "Desktop/.env", "Desktop/id_ed25519", "Desktop/cert.pem", "Desktop/credentials.json",
    "Desktop/Login Data",
])
def test_safe_rejects_secret_categories(monkeypatch, tmp_path, relative):
    home = _setup(monkeypatch, tmp_path)
    target = home / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"secret")
    _, refusal = interaction._upload_path(target)
    assert refusal


def test_safe_accepts_normal_file_and_symlink_to_secret_is_rejected(monkeypatch, tmp_path):
    home = _setup(monkeypatch, tmp_path)
    normal = home / "Desktop" / "notes.txt"
    normal.parent.mkdir()
    normal.write_bytes(b"ok")
    resolved, refusal = interaction._upload_path(normal)
    assert resolved == normal and refusal is None

    secret = home / ".ssh" / "id_rsa"
    secret.parent.mkdir()
    secret.write_bytes(b"secret")
    link = home / "Desktop" / "notes-link.txt"
    link.symlink_to(secret)
    _, refusal = interaction._upload_path(link)
    assert refusal


def test_anywhere_preserves_old_behavior(monkeypatch, tmp_path):
    home = _setup(monkeypatch, tmp_path)
    secret = home / ".ssh" / "id_rsa"
    secret.parent.mkdir()
    secret.write_bytes(b"secret")
    settings.write({"upload_files": "anywhere"})
    resolved, refusal = interaction._upload_path(secret)
    assert resolved == secret and refusal is None


def test_screenshot_in_a_hidden_data_folder_stays_uploadable(monkeypatch, tmp_path):
    """The real layout: the data folder is ~/.mcp-stealth, itself a hidden folder in home."""
    from mcp_stealth_chrome.tools import interaction
    home = tmp_path / "home"
    data = home / ".mcp-stealth"
    shot = data / "screenshots" / "shot.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"png")
    profile = data / "profile" / "Default" / "notes.txt"
    profile.parent.mkdir(parents=True)
    profile.write_text("x")
    monkeypatch.setattr(interaction.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(interaction, "data_root", lambda: data)
    monkeypatch.setattr(interaction.settings, "get", lambda name: "safe")
    assert interaction._upload_path(shot)[1] is None
    assert interaction._upload_path(profile)[1] is not None


def test_plain_tmp_is_allowed(monkeypatch, tmp_path):
    import os
    from pathlib import Path
    from mcp_stealth_chrome.tools import interaction
    if os.name == "nt" or not Path("/tmp").is_dir():
        import pytest
        pytest.skip("no /tmp on this system")
    import tempfile
    monkeypatch.setattr(interaction.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(interaction, "data_root", lambda: tmp_path / "home" / ".mcp-stealth")
    monkeypatch.setattr(interaction.settings, "get", lambda name: "safe")
    with tempfile.NamedTemporaryFile(dir="/tmp", suffix=".txt") as f:
        assert interaction._upload_path(Path(f.name))[1] is None
