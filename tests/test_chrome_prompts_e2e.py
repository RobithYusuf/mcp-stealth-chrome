"""The chrome_prompts caller-profile contract through the real MCP server."""
import json
import os
import pathlib

import pytest

from _protocol import LOOPBACK_ONLY, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real browser")


def _prefs(root: pathlib.Path) -> dict:
    return json.loads((root / "Default" / "Preferences").read_text())


def test_caller_user_data_dir_keeps_prompt_preferences_and_writes_no_marker(tmp_path):
    root = tmp_path / "caller-profile"
    (root / "Default").mkdir(parents=True)
    (root / "Default" / "Preferences").write_text(json.dumps({
        "credentials_enable_service": True,
        "profile": {"password_manager_enabled": True},
        "signin": {"interception_enabled": True},
    }))
    (root / "Local State").write_text(json.dumps({"profile": {"info_cache": {}}}))
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(json.dumps({"chrome_prompts": "off"}))

    client = Client(env={"MCP_STEALTH_SETTINGS": str(settings_file)})
    try:
        launched = client.call(
            "browser_launch", url="about:blank", headless=True,
            user_data_dir=str(root), extra_args=[LOOPBACK_ONLY], auto_verify=False,
        )
        assert not launched.failed, launched.text
        assert "chrome_prompts not applied" in launched.text
        assert "person's profile" in launched.text or "caller" in launched.text
        closed = client.call("browser_close")
        assert not closed.failed, closed.text
    finally:
        client.close()

    prefs = _prefs(root)
    assert prefs["credentials_enable_service"] is True
    assert prefs["profile"]["password_manager_enabled"] is True
    assert prefs["signin"]["interception_enabled"] is True
    assert not (root / ".mcp-stealth-chrome-prompts.json").exists()
