"""set_permission: the guards that need no browser."""
from mcp_stealth_chrome.tools import permissions as p


def test_origin_forms():
    assert p.normalize_origin("http://127.0.0.1:8080/a/b?c") == "http://127.0.0.1:8080"
    assert p.normalize_origin("https://Example.com") == "https://example.com"
    assert p.normalize_origin("http://[::1]:3000/x") == "http://[::1]:3000"
    for bad in ("null", "", "example.com", "data:text/html,x", "about:blank", "file:///etc/hosts", "javascript:1"):
        assert p.normalize_origin(bad) is None, bad


def test_shared_browser_allows_only_a_denial_for_one_origin():
    o = "https://a.test"
    assert p.shared_refusal(False, "granted", p.ALL_ORIGINS, False) == ""
    assert p.shared_refusal(True, "denied", o, False) == ""
    assert "all origins" in p.shared_refusal(True, "denied", p.ALL_ORIGINS, False)
    assert "granting" in p.shared_refusal(True, "granted", o, False)
    assert "undo a choice that is theirs" in p.shared_refusal(True, "prompt", o, False)
    assert p.shared_refusal(True, "prompt", o, True) == ""


def test_names_are_the_ones_chrome_accepted():
    assert {"camera", "microphone", "geolocation", "notifications"} <= set(p.PERMISSION_NAMES)
    assert not {"push", "fullscreen", "midi-sysex", "storage-access"} & set(p.PERMISSION_NAMES)
