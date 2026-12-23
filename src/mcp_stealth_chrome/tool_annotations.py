"""MCP tool annotations from one table, so a client can approve reads without asking.

A tool is in exactly one of three classes; tests/test_tool_budget.py fails for one in none. An unlisted tool
gets no annotations, which a client reads as the MCP defaults (not read-only, destructive).

READ_ONLY is narrow on purpose, since a client may run these with no prompt. A tool is left out when it
changes the page, browser, profile or a file (screenshot writes one, and `filename` can replace an earlier
one), runs JavaScript of the caller's, sends data to another service (the vision tools), turns a CDP domain
on (wait_for_response), can drop a record (intercept_log, http_request_status), or has a `reveal_values` or
`allow_on_masked_page` parameter: an unprompted call could put a credential or a part the person masked into
the transcript.
"""
from __future__ import annotations

from mcp.types import ToolAnnotations

READ_ONLY = frozenset({
    "tool_help", "server_status", "list_instances", "list_chrome_profiles", "list_external_chrome",
    "profile_report", "network_save_status", "download_list",
    "tab_list", "get_url", "get_viewport_size", "get_text", "get_html", "get_attribute", "get_links",
    "list_frames", "query_selector_all", "inspect_element", "accessibility_snapshot", "browser_snapshot",
    "describe_page", "search_page", "detect_content_pattern", "detect_anti_bot", "extract_structured",
    "extract_table", "scrape_page", "find_by_image",
    "assert_clickable", "assert_element_visible", "assert_text_present", "assert_url_matches",
    "wait_for", "wait_for_change", "wait_for_navigation", "wait_for_url", "form_introspect",
})

# Not read-only, and removes or replaces nothing on a site, in a profile or on disk: it moves the view, watches,
# or reads what the READ_ONLY rule keeps out (credentials, masked pages, data sent to a provider).
ADDITIVE = frozenset({
    "scroll", "scroll_to", "hover", "mouse_move", "mouse_drift", "tab_new", "tab_select", "tab_focus",
    "switch_instance", "wait_for_response", "wait_for_network_idle", "wait_for_human", "console_start",
    "app_state", "auth_capture", "console_get", "cookie_list", "export_curl", "get_page_errors",
    "identity_show", "indexeddb_list", "localstorage_get", "network_get", "performance_metrics",
    "performance_timeline",
    "sessionstorage_get", "storage_diff", "webmcp_tools", "vision_check", "vision_describe", "vision_ocr", "wait_for_request",
})

# Everything else: may delete or overwrite, or act on a site with any effect.
DESTRUCTIVE = frozenset({
    "attach_to_chrome", "batch_actions", "browser_close", "browser_launch", "browser_recover", "cache_clear",
    "check", "click", "click_and_wait", "click_at_corner", "click_at_image", "click_element_offset",
    "click_role", "click_text", "click_turnstile", "clone_chrome_profile", "close_all_instances",
    "close_instance", "console_clear", "console_stop", "cookie_delete", "cookie_export", "cookie_import",
    "cookie_set", "coverage_start", "coverage_stop", "deep_research", "detach", "detect_and_bypass",
    "dialog_auto_handle", "dialog_handle", "drag_and_drop", "dry_run", "emulate_cpu", "emulate_device",
    "emulate_network", "evaluate", "export_har", "fedcm_dialog", "fill", "fill_form", "fingerprint_audit",
    "fingerprint_rotate", "frame_evaluate", "github_read", "go_back", "go_forward", "http_request",
    "http_request_cancel", "http_request_retry", "http_request_status", "http_request_with_session",
    "http_session_cookies", "humanize_type", "identity_pin", "indexeddb_delete", "inject_init_script",
    "inspect_image", "instance_describe", "instance_release", "intercept_log", "intercept_start",
    "intercept_stop", "key_down", "key_up", "localstorage_set", "memory_heap_snapshot", "mouse_click_xy",
    "mouse_down", "mouse_drag_path", "mouse_record", "mouse_replay", "mouse_up", "navigate",
    "navigate_and_snapshot", "network_start", "page_mask", "paste_text", "performance_trace_start",
    "performance_trace_stop", "press_key", "profile_cleanup", "record_start", "record_stop", "reload",
    "request_human_help", "save_pdf", "scrape_markdown", "screenshot", "screenshot_burst", "screenshot_element",
    "select_option", "session_warmup", "set_permission", "set_viewport_size", "site_search", "smart_fetch",
    "smart_fill",
    "social_digest", "social_research", "solve_captcha", "solve_recaptcha_ai", "solve_turnstile_oscursor",
    "spawn_browser", "storage_snapshot", "storage_state_load", "storage_state_save", "tab_close", "type_text",
    "uncheck", "upload_file", "verify_cf", "vision_locate", "wait_and_click", "wait_for_download",
    "wait_for_function", "wait_for_pixel", "webmcp_call", "web_search", "web_vitals", "workflow_run", "workflow_status",
    "youtube_read",
})

# A second identical call changes nothing more.
IDEMPOTENT = frozenset({
    "tab_select", "tab_focus", "switch_instance", "set_viewport_size", "set_permission", "cookie_set",
    "cookie_delete", "localstorage_set", "indexeddb_delete", "cache_clear", "console_start", "console_stop",
    "console_clear", "intercept_stop", "browser_close", "close_all_instances",
})

# Works only on this machine's own state; every other tool reaches pages or services (openWorldHint).
LOCAL = frozenset({
    "tool_help", "server_status", "list_instances", "switch_instance", "instance_describe", "instance_release",
    "list_chrome_profiles", "list_external_chrome", "clone_chrome_profile", "profile_report", "profile_cleanup",
    "identity_show", "network_save_status", "download_list", "record_stop", "workflow_status", "console_clear",
    "close_instance", "close_all_instances", "browser_close", "tab_focus",
})


def for_tool(name: str) -> ToolAnnotations | None:
    if name in READ_ONLY:
        return ToolAnnotations(readOnlyHint=True, openWorldHint=name not in LOCAL)
    if name not in ADDITIVE and name not in DESTRUCTIVE:
        return None
    return ToolAnnotations(readOnlyHint=False, destructiveHint=name in DESTRUCTIVE,
                           idempotentHint=name in IDEMPOTENT, openWorldHint=name not in LOCAL)
