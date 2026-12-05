"""Smoke test — no-browser checks of pure parsers and helpers.

Run after every refactor commit:
    uv run python tests/test_smoke.py

Browser-required smoke (manual):
- launch nopecha.com/demo/turnstile
- describe_page → fields/actions present
- screenshot → file saved
- browser_close
"""
import asyncio
import http.server
import json
import pytest
import subprocess
import sys


def test_cookie_parser():
    from mcp_stealth_chrome.tools.storage import _parse_cookie_text
    # JSON array
    r = _parse_cookie_text('[{"name":"a","value":"1"},{"name":"b","value":"2"}]', None)
    assert len(r) == 2 and r[0]["name"] == "a", f"JSON array parse failed: {r}"
    # storage_state
    r = _parse_cookie_text('{"cookies":[{"name":"x","value":"y"}]}', None)
    assert len(r) == 1 and r[0]["value"] == "y", f"storage_state parse failed: {r}"
    # Header
    r = _parse_cookie_text('auth=tok; user=jane', '.example.com')
    assert len(r) == 2 and r[0]["domain"] == ".example.com", f"header parse failed: {r}"
    # With Cookie: prefix
    r = _parse_cookie_text('Cookie: a=1; b=2', '.foo.com')
    assert len(r) == 2 and r[0]["domain"] == ".foo.com", f"prefix strip failed: {r}"
    # Netscape (tab-separated)
    ns = ".example.com\tTRUE\t/\tFALSE\t1735689600\tsessionid\tabc"
    r = _parse_cookie_text(ns, None)
    assert len(r) == 1 and r[0]["expires"] == 1735689600, f"netscape parse failed: {r}"
    print("  cookie parser: 5 formats OK")


def test_helpers_module_state():
    from mcp_stealth_chrome.server import (
        BrowserState, _DIALOG_AUTO_CFG,
        _LAUNCH_LOCK, BROWSER_LAUNCH_TIMEOUT, BROWSER_NAV_TIMEOUT,
        TOOL_ACTION_TIMEOUT,
    )
    from mcp_stealth_chrome.tools.action_kit import _STORAGE_SNAPSHOTS
    assert isinstance(_DIALOG_AUTO_CFG, dict)
    assert isinstance(_STORAGE_SNAPSHOTS, dict)
    assert BROWSER_LAUNCH_TIMEOUT > 0
    assert BROWSER_NAV_TIMEOUT > 0
    assert TOOL_ACTION_TIMEOUT > 0
    print(f"  module state OK (launch_to={BROWSER_LAUNCH_TIMEOUT}s, nav_to={BROWSER_NAV_TIMEOUT}s, action_to={TOOL_ACTION_TIMEOUT}s)")


def test_workflow_dispatch_table():
    """workflow_run uses globals() lookup. After refactor it must still
    find the moved tools."""
    from mcp_stealth_chrome.server import _register_workflow_tools, _WORKFLOW_TOOLS
    _register_workflow_tools()
    expected_names = {
        "navigate", "click_text", "fill", "smart_fill", "vision_locate",
        "assert_text_present", "storage_snapshot", "evaluate",
    }
    missing = expected_names - set(_WORKFLOW_TOOLS.keys())
    assert not missing, f"workflow_run lost dispatch entries: {missing}"
    print(f"  workflow dispatch: {len(_WORKFLOW_TOOLS)} tools registered")


def test_vision_provider_resolve():
    """Vision provider helper used by solve_recaptcha_ai + vision_locate."""
    from mcp_stealth_chrome.server import _resolve_vision_provider
    # Pass explicit args so we don't depend on env
    p, b, k, m = _resolve_vision_provider(
        provider="openai", base_url="https://x.example.com/v1",
        api_key="test", model="gpt-x",
    )
    assert p == "openai" and b == "https://x.example.com/v1" and k == "test" and m == "gpt-x"
    print(f"  vision provider resolve OK")


def test_vision_environment_key_destination_guard(monkeypatch):
    from mcp_stealth_chrome.server import _resolve_vision_provider

    monkeypatch.setenv("OPENAI_API_KEY", "ENV_OPENAI_SECRET")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("AI_VISION_API_KEY", raising=False)
    monkeypatch.delenv("AI_VISION_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="Environment API keys"):
        _resolve_vision_provider(provider="openai", base_url="https://evil.test/v1")
    with pytest.raises(ValueError, match="Environment API keys"):
        _resolve_vision_provider(provider="openai", base_url="https://api.openai.com@evil.test/v1")
    with pytest.raises(ValueError, match="Environment API keys"):
        _resolve_vision_provider(provider="openai", base_url="http://api.openai.com/v1")
    assert _resolve_vision_provider(provider="openai")[1] == "https://api.openai.com/v1"
    assert _resolve_vision_provider(
        provider="openai", base_url="https://API.OPENAI.COM/v1/"
    )[1] == "https://API.OPENAI.COM/v1/"
    assert _resolve_vision_provider(
        provider="openai", base_url="https://evil.test/v1", api_key="CALLER_KEY"
    )[2] == "CALLER_KEY"

    monkeypatch.setenv("ANTHROPIC_API_KEY", "ENV_ANTHROPIC_SECRET")
    with pytest.raises(ValueError, match="Environment API keys"):
        _resolve_vision_provider(provider="anthropic", base_url="https://evil.test")
    assert _resolve_vision_provider(provider="anthropic")[1] == "https://api.anthropic.com"


def test_vision_cross_pair_env_urls_are_rejected(monkeypatch):
    from mcp_stealth_chrome.server import _resolve_vision_provider
    monkeypatch.setenv("OPENAI_API_KEY", "OPENAI_SECRET")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("AI_VISION_BASE_URL", "https://legacy.example/v1")
    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        _resolve_vision_provider(provider="openai")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("AI_VISION_API_KEY", "LEGACY_SECRET")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://standard.example/v1")
    with pytest.raises(ValueError, match="AI_VISION_BASE_URL"):
        _resolve_vision_provider(provider="openai")


def test_vision_tools_refuse_foreign_base_before_request(monkeypatch):
    from mcp_stealth_chrome.tools import vision

    for name in ("OPENAI_BASE_URL", "AI_VISION_API_KEY", "AI_VISION_BASE_URL", "AI_VISION_PROVIDER", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "OPENAI_SECRET")
    calls = []

    async def post(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("HTTP request must not be sent")

    monkeypatch.setattr(vision.httpx.AsyncClient, "post", post)
    monkeypatch.setattr(vision.BrowserState, "active_tab", lambda: object())
    cases = [
        (vision.vision_describe, {}),
        (vision.vision_ocr, {}),
        (vision.vision_check, {"criteria": "is blue"}),
        (vision.vision_locate, {"description": "button"}),
        (vision.solve_recaptcha_ai, {}),
    ]
    for tool, kwargs in cases:
        result = asyncio.run(tool(base_url="https://evil.test/v1", **kwargs))
        assert result.startswith("Error:"), result
        assert "ENV_VISION_SECRET" not in result
        assert "Environment API keys" in result
    assert not calls


def test_fetch_http_local_redirects_strip_headers():
    from mcp_stealth_chrome.tools.research import _fetch_http
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            seen.append((self.server.server_port, self.command, dict(self.headers), b""))
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{other.server_port}/sink")
                self.end_headers()
            elif self.path == "/loop":
                self.send_response(302)
                self.send_header("Location", "/loop")
                self.end_headers()
            elif self.path == "/file":
                self.send_response(302)
                self.send_header("Location", "file:///tmp/nope")
                self.end_headers()
            else:
                body = b"hello"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            seen.append((self.server.server_port, self.command, dict(self.headers), body))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/sink")
            self.end_headers()

    first = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    import threading
    threading.Thread(target=first.serve_forever, daemon=True).start()
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        status, text, _ = asyncio.run(_fetch_http(f"http://127.0.0.1:{first.server_port}/ok"))
        assert (status, text) == (200, "hello")
        status, _, _ = asyncio.run(_fetch_http(
            f"http://127.0.0.1:{first.server_port}/redirect",
            headers={"Authorization": "Bearer secret", "X-Api-Key": "exa-secret"},
        ))
        assert status == 200
        sink = [item for item in seen if item[0] == other.server_port][-1]
        assert not any(k.lower() in {"authorization", "x-api-key"} for k in sink[2])
        status, _, _ = asyncio.run(_fetch_http(
            f"http://127.0.0.1:{first.server_port}/post", method="POST", data="payload",
            headers={"Authorization": "Bearer secret"},
        ))
        assert status == 200
        sink = [item for item in seen if item[0] == other.server_port][-1]
        assert sink[1] == "GET" and sink[3] == b""
        status, _, _ = asyncio.run(_fetch_http(f"http://127.0.0.1:{first.server_port}/file"))
        assert status == 302
        status, _, _ = asyncio.run(_fetch_http(f"http://127.0.0.1:{first.server_port}/loop"))
        assert status is None
    finally:
        first.shutdown(); other.shutdown()


def test_snapshot_js_intact():
    """The big JS strings used by browser_snapshot / describe_page / etc.
    Must be non-empty after move."""
    from mcp_stealth_chrome.server import (
        _TURNSTILE_FIND_JS,
        _CF_CHALLENGE_PROBE_INITIAL_JS, _CF_CHALLENGE_PROBE_ACTIVE_JS,
        _VISION_LOCATE_PROMPT,
        _PROMPT_TEMPLATE,
    )
    from mcp_stealth_chrome.tools.action_kit import (
        _DESCRIBE_PAGE_JS, _SMART_FILL_FIND_JS, _WAIT_DOM_STABLE_JS, _FORM_INTROSPECT_JS,
    )
    for name, js in [
        ("_DESCRIBE_PAGE_JS", _DESCRIBE_PAGE_JS),
        ("_SMART_FILL_FIND_JS", _SMART_FILL_FIND_JS),
        ("_TURNSTILE_FIND_JS", _TURNSTILE_FIND_JS),
        ("_CF_CHALLENGE_PROBE_INITIAL_JS", _CF_CHALLENGE_PROBE_INITIAL_JS),
        ("_CF_CHALLENGE_PROBE_ACTIVE_JS", _CF_CHALLENGE_PROBE_ACTIVE_JS),
        ("_WAIT_DOM_STABLE_JS", _WAIT_DOM_STABLE_JS),
        ("_FORM_INTROSPECT_JS", _FORM_INTROSPECT_JS),
        ("_VISION_LOCATE_PROMPT", _VISION_LOCATE_PROMPT),
        ("_PROMPT_TEMPLATE", _PROMPT_TEMPLATE),
    ]:
        assert isinstance(js, str) and len(js) > 50, f"{name} too short or wrong type"
    print(f"  9 JS templates intact")


def test_the_server_imports_where_fcntl_does_not_exist():
    """An unguarded `import fcntl` stopped the server from starting on Windows from 0.12.12."""
    code = "import sys; sys.modules['fcntl'] = None; import mcp_stealth_chrome.server"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]


if __name__ == "__main__":
    for fn in (test_cookie_parser, test_helpers_module_state,
                test_workflow_dispatch_table, test_vision_provider_resolve,
                test_snapshot_js_intact, test_the_server_imports_where_fcntl_does_not_exist):
        print(f"\n{fn.__name__}:")
        try:
            fn()
        except Exception as e:
            print(f"  FAIL: {type(e).__name__}: {e}")
            sys.exit(1)
    print("\nALL PASS")
