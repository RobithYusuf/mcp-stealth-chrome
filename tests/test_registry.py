"""Refactor safety net — verify all tools stay registered after splits.

Run after every refactor commit:
    uv run python tests/test_registry.py

Baseline captured at v0.4.0 (pre-refactor): 133 tools.
v0.4.3 bumped to 134 (added tab_focus; also restored cookie_set's
@mcp.tool decorator that was lost during the v0.2.11 cookie_import work
and removed an erroneous decorator from the _active_tab_host helper —
both surfaced by the registry gate).
"""
import sys

EXPECTED_COUNT = 192
LISTED_COUNT = 191        # without the old names (tool_groups.OLD_NAMES), which stay callable
EXPECTED_TOOLS = {
    # Lifecycle
    "browser_launch", "browser_close", "browser_recover",
    "instance_release", "profile_report", "profile_cleanup",
    "request_human_help", "wait_for_human",
    # Attach / inspect external Chrome (v0.4.8)
    "attach_to_chrome", "detach", "list_external_chrome",
    # Navigation
    "navigate", "go_back", "go_forward", "reload",
    # DOM / content
    "browser_snapshot", "screenshot", "get_text", "get_html", "get_url",
    "screenshot_element", "inspect_image", "screenshot_burst",
    "save_pdf",
    # Interaction
    "click", "click_text", "click_role", "assert_clickable", "hover", "fill", "type_text",
    "press_key", "select_option", "check", "uncheck", "upload_file",
    "mouse_click_xy", "mouse_move", "drag_and_drop",
    "mouse_down", "mouse_up", "mouse_drag_path", "key_down", "key_up",
    # Wait
    "wait_for", "wait_for_change", "wait_for_navigation", "wait_for_url", "wait_for_response",
    "wait_for_request", "wait_for_function", "wait_and_click", "wait_for_pixel",
    # Page masks
    "page_mask",
    # Tool reference
    "tool_help",
    # WebMCP
    "webmcp_tools", "webmcp_call",
    # Tabs
    "tab_list", "tab_new", "tab_select", "tab_close",
    # Storage
    "cookie_list", "cookie_set", "cookie_delete", "cookie_import", "cookie_export",
    "localstorage_get", "localstorage_set",
    "sessionstorage_get",
    "cache_clear", "indexeddb_list", "indexeddb_delete",
    "storage_state_save", "storage_state_load",
    "storage_snapshot", "storage_diff",
    # Scripting / inspect
    "evaluate", "inject_init_script", "inspect_element", "get_attribute",
    "query_selector_all", "get_links", "list_frames", "frame_evaluate",
    "batch_actions", "fill_form", "navigate_and_snapshot", "workflow_status", "app_state",
    # Viewport
    "get_viewport_size", "set_viewport_size", "scroll", "scroll_to",
    # Dialog
    "dialog_handle", "dialog_auto_handle", "fedcm_dialog",
    # A11y / debug
    "accessibility_snapshot",
    "console_start", "console_stop", "console_get", "console_clear",
    "network_start", "network_get", "network_save_status",
    "intercept_start", "intercept_log", "intercept_stop", "dry_run",
    "server_status", "get_page_errors", "export_har", "export_curl",
    # Extraction
    "detect_content_pattern", "extract_structured", "extract_table", "scrape_page",
    # Stealth / captcha
    "solve_captcha", "verify_cf", "fingerprint_rotate", "fingerprint_audit",
    "identity_pin", "identity_show",
    "humanize_type",  # an old name: callable, not listed
    "click_turnstile", "click_element_offset", "click_at_corner",
    "find_by_image", "click_at_image",
    "mouse_drift", "mouse_record", "mouse_replay",
    "solve_recaptcha_ai",
    "solve_turnstile_oscursor",
    # HTTP / behavioral
    "http_request", "http_session_cookies", "session_warmup",
    "detect_anti_bot", "http_request_with_session", "http_request_status",
    "http_request_cancel", "http_request_retry",
    # Multi-instance
    "spawn_browser", "list_instances", "switch_instance", "instance_describe",
    "close_instance", "close_all_instances",
    # Chrome profile integration
    "list_chrome_profiles", "clone_chrome_profile",
    # DevTools / testing
    "performance_trace_start", "performance_trace_stop",
    "performance_metrics", "performance_timeline", "web_vitals",
    "emulate_network", "emulate_cpu", "emulate_device",
    "coverage_start", "coverage_stop",
    "memory_heap_snapshot", "wait_for_network_idle",
    # LLM-optimized kit
    "describe_page", "smart_fill",
    "assert_text_present", "assert_url_matches", "assert_element_visible",
    "vision_locate", "vision_describe", "vision_ocr", "vision_check",
    "workflow_run", "detect_and_bypass",
    # 0.4.0 additions
    "paste_text", "auth_capture", "click_and_wait", "form_introspect",
    "wait_for_download", "download_list", "set_permission",
    # Recording a tutorial
    "record_start", "record_stop",
    # 0.4.3 — focus + cookie_set decorator restoration
    "tab_focus",
    # Self-sufficient web-research kit (tools/research.py)
    "web_search", "site_search", "scrape_markdown", "smart_fetch", "deep_research", "search_page",
    "social_digest", "github_read", "youtube_read",
    # Social-media market/competitor research (who sells + how loud, OSINT + cookies)
    "social_research",
}


def test_every_registered_tool_has_exactly_one_profile():
    from mcp_stealth_chrome.server import mcp
    from mcp_stealth_chrome.tool_groups import GROUPS
    registered = set(mcp._tool_manager._tools)
    memberships = {name: 0 for name in registered}
    for names in GROUPS.values():
        for name in names:
            assert name in registered, f"profile names unregistered tool {name}"
            memberships[name] += 1
    from mcp_stealth_chrome.tool_groups import OLD_NAMES
    for name, now in OLD_NAMES.items():
        assert name in registered and memberships.pop(name) == 0 and memberships[now] == 1
        registered.discard(name)
    assert set(memberships) == registered
    assert all(count == 1 for count in memberships.values())


def test_all_profile_advertises_every_registered_tool():
    from mcp_stealth_chrome.server import mcp
    from mcp_stealth_chrome.tool_groups import selected_tools
    assert selected_tools("all") == set(mcp._tool_manager._tools) - {"humanize_type"}


def test_tool_count():
    from mcp_stealth_chrome.server import mcp
    tools = mcp._tool_manager._tools
    actual = len(tools)
    print(f"  registered tool count: {actual}  (expected {EXPECTED_COUNT})")
    if actual != EXPECTED_COUNT:
        names = sorted(tools.keys())
        missing = [t for t in EXPECTED_TOOLS if t not in tools]
        extra = [t for t in names if t not in EXPECTED_TOOLS]
        print(f"  MISSING ({len(missing)}): {missing}")
        print(f"  EXTRA  ({len(extra)}): {extra}")
        raise SystemExit(1)
    print(f"  OK — all {EXPECTED_COUNT} tools registered")


def test_critical_helpers():
    from mcp_stealth_chrome.server import (
        mcp, _wait, _safe_stop_browser,
        BrowserState, parse_json, ok, err,
    )
    print(f"  helpers importable: _wait, _safe_stop_browser, BrowserState, parse_json, ok, err")


def test_critical_tools_callable():
    """Each tool must be a FastMCP-wrapped callable with .fn attribute."""
    from mcp_stealth_chrome.server import mcp
    tools = mcp._tool_manager._tools
    sample = ["browser_launch", "navigate", "describe_page", "smart_fill",
              "solve_recaptcha_ai", "http_request_with_session", "paste_text"]
    for name in sample:
        if name not in tools:
            raise SystemExit(f"  MISSING: {name}")
        t = tools[name]
        # FastMCP Tool object has .fn attribute pointing to the underlying coroutine
        if not (hasattr(t, "fn") or callable(t)):
            raise SystemExit(f"  NOT CALLABLE: {name}")
    print(f"  {len(sample)} sample tools have callable .fn")


if __name__ == "__main__":
    print("test_tool_count:")
    test_tool_count()
    print("test_critical_helpers:")
    test_critical_helpers()
    print("test_critical_tools_callable:")
    test_critical_tools_callable()
    print("\nALL PASS")


def test_no_tool_is_registered_twice(caplog):
    """FastMCP keeps the FIRST definition and only logs a warning, so a stale duplicate
    silently wins over the new code: check() once lost its js_fallback parameter this way."""
    import ast
    import pathlib

    root = pathlib.Path(__file__).parent.parent / "src" / "mcp_stealth_chrome"
    seen: dict[str, str] = {}
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.AsyncFunctionDef) and any(
                isinstance(d, ast.Call) and ast.unparse(d.func) == "mcp.tool"
                for d in node.decorator_list
            ):
                assert node.name not in seen, f"{node.name}: {seen[node.name]} and {path.name}"
                seen[node.name] = path.name


def test_readme_lists_every_tool():
    """The README is the authoritative tool list, and its count drifted to 143 at 160 tools."""
    import pathlib
    import re

    from mcp_stealth_chrome.server import mcp
    from mcp_stealth_chrome.tool_groups import OLD_NAMES

    readme = (pathlib.Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8")
    table = readme[readme.index("## Tools"):readme.index("### What the main tools do")]
    listed = set(re.findall(r"`([a-z_]+)`", table))
    registered = set(mcp._tool_manager._tools) - set(OLD_NAMES)
    assert registered - listed == set(), "missing from the README"
    assert listed - registered == set(), "in the README but not registered"
    assert f"with {len(registered)} tools" in readme

