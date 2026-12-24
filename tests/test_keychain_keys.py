"""keys.py: API keys and proxy logins in the Keychain. `security` is tests/_fake_security.py here; the
last test asks the real one, and only when MCP_TEST_REAL_KEYCHAIN=1."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from mcp_stealth_chrome import captcha, geo_match, keys, launcher, server
from mcp_stealth_chrome.tools import stealth, vision

pytestmark = pytest.mark.skipif(os.name != "posix", reason="the stand-in for `security` is a script")
SECRET = "sk-test-value-123"


@pytest.fixture(autouse=True)
def empty(monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_SECURITY_STORE", str(tmp_path / "items.json"))
    monkeypatch.setattr(server, "IDENTITIES_DIR", tmp_path / "identities")
    for name in (*keys.NAMES, "AI_VISION_API_KEY", "AI_VISION_BASE_URL", "AI_VISION_MODEL", "AI_VISION_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def run(monkeypatch, *argv, given=""):
    import io
    monkeypatch.setattr(sys, "stdin", io.StringIO(given))
    return launcher.cli(["keys", *argv])


def pin(iid):
    return json.loads((server.IDENTITIES_DIR / f"{iid}.json").read_text())


def test_a_key_is_kept_listed_and_removed_without_being_shown(monkeypatch, capsys, empty):
    assert run(monkeypatch, "set", "OPENAI_API_KEY", given=SECRET + "\n") == 0
    assert keys.get("OPENAI_API_KEY") == SECRET
    assert run(monkeypatch, "list") == 0 and run(monkeypatch, "list", "--json") == 0
    said = capsys.readouterr().out
    assert "Keychain" in said and SECRET not in said
    commands = (empty / "items.json.log").read_text()
    assert SECRET not in commands and SECRET.encode().hex() not in commands
    assert run(monkeypatch, "remove", "OPENAI_API_KEY") == 0
    assert keys.get("OPENAI_API_KEY") is None


def test_the_environment_wins(monkeypatch):
    keys._store("EXA_API_KEY", SECRET)
    monkeypatch.setenv("EXA_API_KEY", "from-env")
    assert keys.get("EXA_API_KEY") == "from-env"


@pytest.mark.parametrize("name, value", [
    ("OPENAI_API_KEY", ""), ("OPENAI_API_KEY", "two words"), ("OPENAI_API_KEY", 'a"\nrm'),
    ("OPENAI_API_KEY", "x" * 2000), ("PATH", "x"), ("OPENAI_BASE_URL", "ftp://x"),
    ("OPENAI_BASE_URL", "https://user:geheim@host/v1"),
])
def test_what_is_refused_is_not_kept_or_quoted(monkeypatch, capsys, empty, name, value):
    assert run(monkeypatch, "set", name, given=value) == 1
    said = capsys.readouterr().out
    assert "refused" in said and "geheim" not in said and "two words" not in said
    assert not (empty / "items.json").exists()


def test_a_write_the_keychain_did_not_take_is_an_error(monkeypatch):
    monkeypatch.setattr(keys, "_find", lambda *_a, **_kw: None)
    with pytest.raises(keys.KeychainError, match="did not keep"):
        keys._store("EXA_API_KEY", SECRET)


def test_another_data_folder_has_its_own_keys(monkeypatch, tmp_path):
    keys._store("EXA_API_KEY", SECRET)
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(tmp_path / "other"))
    assert keys.get("EXA_API_KEY") is None


def test_the_vision_key_goes_to_its_own_address_only(monkeypatch):
    keys._store("OPENAI_API_KEY", SECRET)
    assert vision._resolve_vision_provider() == ("openai", "https://api.openai.com/v1", SECRET, "gpt-4o")
    keys._store("OPENAI_BASE_URL", "https://gateway.test/v1")
    keys._store("OPENAI_MODEL", "m")
    assert vision._resolve_vision_provider() == ("openai", "https://gateway.test/v1", SECRET, "m")
    with pytest.raises(ValueError, match="its own address"):
        vision._resolve_vision_provider(base_url="https://evil.test/v1")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://other.test/v1")
    with pytest.raises(ValueError, match="without a key"):
        vision._resolve_vision_provider()


def test_a_provider_with_a_key_in_the_environment_is_not_replaced(monkeypatch):
    keys._store("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key")
    assert vision._resolve_vision_provider()[0::2] == ("anthropic", "env-key")
    assert vision._resolve_vision_provider("openai")[2] == SECRET
    monkeypatch.setattr(keys, "stored", lambda _n: pytest.fail("the Keychain was asked"))
    assert vision._resolve_vision_provider("openai", api_key="given")[2] == "given"


def test_a_locked_keychain_is_named_by_the_captcha_solver(monkeypatch):
    def locked(_name):
        raise keys.KeychainError("the Keychain did not answer (is it locked?)")
    monkeypatch.setattr(keys, "stored", locked)
    with pytest.raises(captcha.CapSolverError, match="locked"):
        asyncio.run(captcha.solve("AntiTurnstileTaskProxyLess", "https://x.test", "k"))


def test_a_proxy_login_reaches_the_launch_and_no_file(monkeypatch, capsys, empty):
    url = "socks5://us%40er:geheim@proxy.test:1080"
    assert run(monkeypatch, "set-proxy", "toko", given=url + "\n") == 0
    assert "geheim" not in capsys.readouterr().out
    assert pin("toko")["proxy"] == "socks5://proxy.test:1080" and pin("toko")["proxy_login"] == "keychain"
    assert "geheim" not in (server.IDENTITIES_DIR / "toko.json").read_text()
    launch = server._launch_identity("toko", proxy=None, user_agent=None, fingerprint=None, privacy=False)
    assert launch[0] == url
    shown = asyncio.run(stealth.identity_show("toko", reveal_values=True))
    assert "geheim" not in shown and "keychain" in shown
    assert run(monkeypatch, "remove-proxy", "toko") == 0
    assert pin("toko")["proxy"] is None and "proxy_login" not in pin("toko")
    assert server._launch_identity("toko", proxy=None, user_agent=None, fingerprint=None, privacy=False)[0] is None


def test_a_launch_without_its_login_is_refused():
    keys.set_proxy("toko", "http://u:geheim@proxy.test:80")
    keys._delete(keys.PROXY + "toko")
    with pytest.raises(ValueError, match="not in the Keychain"):
        server._launch_identity("toko", proxy=None, user_agent=None, fingerprint=None, privacy=False)


def test_the_login_never_goes_to_another_proxy():
    """identity_pin is the agent's: it must not be able to send the person's login elsewhere."""
    keys.set_proxy("toko", "http://u:geheim@proxy.test:80")
    said = asyncio.run(stealth.identity_pin("toko", fingerprint={"timezone": "Asia/Jakarta"}))
    assert pin("toko")["proxy_login"] == "keychain" and "geheim" not in said
    asyncio.run(stealth.identity_pin("toko", proxy="http://proxy.test:80"))
    assert pin("toko")["proxy_login"] == "keychain"
    said = asyncio.run(stealth.identity_pin("toko", proxy="http://evil.test:80"))
    assert "proxy_login" not in pin("toko") and "not used for this one" in said
    assert server._launch_identity("toko", proxy=None, user_agent=None, fingerprint=None,
                                   privacy=False)[0] == "http://evil.test:80"
    # A pin edited by hand to name another proxy is no way around it.
    with pytest.raises(ValueError, match="not for the proxy"):
        keys.pinned_proxy("toko", {"proxy": "http://evil.test:80", "proxy_login": "keychain"})


@pytest.mark.parametrize("bad", ["http://proxy.test:80", "u:geheim@h:1", "socks4://u:geheim@h:1",
                                 "http://u:geheim@a:1|http://u:geheim@b:1", "http://u:geheim{session}@h:1",
                                 "http://u:ge heim@h:1", "http://u:geheim@h:port",
                                 "http://u:geheim/x@h:1", "http://me@mail.test:1234/geheim@h:1"])
def test_a_proxy_that_cannot_be_used_is_refused_without_its_login(monkeypatch, capsys, empty, bad):
    assert run(monkeypatch, "set-proxy", "toko", given=bad) == 1
    assert "heim" not in capsys.readouterr().out and not (empty / "identities" / "toko.json").exists()


def test_the_exit_is_asked_through_the_proxy_with_its_login(monkeypatch, capsys):
    asked = []

    async def lookup(proxy):
        asked.append(proxy)
        if len(asked) > 1:
            raise geo_match.GeoLookupFailed("the request failed")
        return {"ip": "203.0.113.9", "country": "SG", "region": "", "city": "Singapore", "timezone": "Asia/Singapore"}

    monkeypatch.setattr(geo_match, "lookup", lookup)
    assert run(monkeypatch, "check-proxy", "shop1") == 1, "nothing is pinned, so nothing is asked"
    assert not asked
    assert run(monkeypatch, "set-proxy", "shop1", given="http://u:geheim@x.test:80") == 0
    capsys.readouterr()
    assert run(monkeypatch, "check-proxy", "shop1") == 0
    said = capsys.readouterr().out
    assert json.loads(said)["timezone"] == "Asia/Singapore" and "geheim" not in said
    assert run(monkeypatch, "check-proxy", "shop1") == 1
    assert asked == ["http://u:geheim@x.test:80"] * 2


def test_a_proxy_goes_only_after_its_login_did(monkeypatch, capsys):
    assert run(monkeypatch, "set-proxy", "toko", given="http://u:geheim@x.test:80") == 0
    with monkeypatch.context() as locked:
        locked.setattr(keys, "_delete", lambda account: (_ for _ in ()).throw(keys.KeychainError("locked")))
        assert run(locked, "remove-proxy", "toko") == 1
    assert pin("toko")["proxy"] == "http://x.test:80", "a launch must not go out directly after a refusal"
    capsys.readouterr()
    keys._delete("proxy:toko")
    assert run(monkeypatch, "remove-proxy", "toko") == 0
    assert "goes out directly" in capsys.readouterr().out, "also when only the pin was left"
    assert pin("toko")["proxy"] is None


def test_a_pin_changed_during_the_lookup_is_not_written_over(monkeypatch):
    async def lookup(proxy):
        keys.set_proxy("toko", "http://u:geheim@x.test:80")
        return {"ip": "203.0.113.9", "country": "SG", "region": "", "city": "Singapore",
                "timezone": "Asia/Singapore", "loc": ""}

    monkeypatch.setattr(geo_match, "lookup", lookup)
    said = asyncio.run(stealth.identity_pin(instance_id="toko", geo_match=True))
    assert "changed by someone else" in str(said)
    assert pin("toko")["proxy"] == "http://x.test:80" and pin("toko")["proxy_login"] == "keychain"


def test_a_running_browser_is_told_apart_from_the_pinned_proxy():
    gap = server._pinned_proxy_gap
    assert gap("toko", None, None) is None, "nothing is pinned"
    keys.set_proxy("toko", "http://u:geheim@x.test:80")
    for running, kept in ((None, None), ("http://lain.test:80", None), ("http://127.0.0.1:5", "http://lain.test:80")):
        said, strict = gap("toko", running, kept)
        assert strict and "geheim" not in said and "http://x.test:80" in said
    for running, kept in (("http://u:geheim@x.test:80", None), ("http://127.0.0.1:5", "http://x.test:80"),
                          ("http://127.0.0.1:5", None)):
        assert gap("toko", running, kept) is None
    server._save_identity("polos", {"instance_id": "polos", "proxy": "http://x.test:80", "fingerprint": {}})
    assert gap("polos", None, None)[1] is False, "a plain pin is only named"


def test_a_key_never_goes_to_another_provider_than_the_environment_names(monkeypatch):
    keys._store("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("OPENAI_BASE_URL", "http://gateway.test/v1")
    with pytest.raises(ValueError):
        vision._resolve_vision_provider()
    keys._store("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.openai.com/v1/")
    assert vision._resolve_vision_provider()[2] == SECRET


def test_no_tool_can_write_the_keychain():
    source = Path(keys.__file__).parent
    for path in (*source.glob("tools/*.py"), source / "server.py"):
        for name in ("keys._store", "keys._delete", "keys.set_proxy", "keys.remove_proxy", "keys.cli"):
            assert name not in path.read_text(encoding="utf-8"), f"{path.name} uses {name}"


@pytest.mark.skipif(os.environ.get("MCP_TEST_REAL_KEYCHAIN") != "1" or sys.platform != "darwin",
                    reason="writes one item of its own to the login Keychain, and removes it")
def test_the_real_security_command(monkeypatch, tmp_path):
    monkeypatch.delenv(keys.ENV_TOOL)
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(tmp_path / "keychain-test"))
    try:
        assert keys.stored("EXA_API_KEY") is None
        for value in (SECRET, "k" * keys.MAX_BYTES, "a'$`!\\\"%{}~"):
            keys._store("EXA_API_KEY", value)
            assert keys.stored("EXA_API_KEY") == value and keys.has("EXA_API_KEY")
    finally:
        keys._delete("EXA_API_KEY")
    assert keys.stored("EXA_API_KEY") is None and not keys._delete("EXA_API_KEY")
