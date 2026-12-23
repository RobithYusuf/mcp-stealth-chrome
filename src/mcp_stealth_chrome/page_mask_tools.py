"""Which page-mask rule each tool falls under (docs/agents/page-masks.md).

Every registered tool is in exactly one set below. `tests/test_page_masks.py::test_every_tool_has_a_page_mask_rule`
fails for a tool in none (or two), so a new tool that returns page or site data cannot slip past the masks: it must
be put in a set, and the set says what protects it.
"""
from __future__ import annotations

# A script the agent wrote: it can read, transform or encode masked content. Refused on a masked page.
SCRIPT_TOOLS = frozenset({"evaluate", "frame_evaluate", "wait_for_function", "inject_init_script", "app_state",
                          "webmcp_call"})
# Fetches a URL without the browser: the server's answer is the whole page, masked parts included.
HTTP_TOOLS = frozenset({"http_request", "http_request_with_session", "smart_fetch", "scrape_markdown",
                        "session_warmup", "http_request_retry"})
# Pages saved whole, which no mask can be drawn on.
OPAQUE_TOOLS = frozenset({"save_pdf", "memory_heap_snapshot"})
# Fetches inside the server, from a search or a named site: a result whose site has a mask is left out (several
# results) or refused (one address), and the reply says so.
FETCH_TOOLS = frozenset({"web_search", "deep_research", "social_research", "social_digest", "youtube_read",
                         "github_read", "site_search"})
# Readers of what the browser captured or stores (console, traffic, cookies, storage, traces): they hold values that
# cannot be traced to a masked element, so they are refused once a masked site is open (or was, in this session)
# unless allow_on_masked_page=True. The reply then says it may hold masked content.
READER_TOOLS = frozenset({
    "auth_capture", "console_get", "cookie_export", "cookie_list", "coverage_stop", "export_curl", "export_har",
    "get_page_errors", "http_request_status", "http_session_cookies", "indexeddb_list", "intercept_log",
    "localstorage_get", "localstorage_set", "network_get", "performance_timeline", "performance_trace_stop",
    "sessionstorage_get", "storage_diff", "storage_snapshot", "storage_state_save", "wait_for_request",
    "wait_for_response", "web_vitals",
})
# Tools that read or act on the page where the masks are applied inside the tool (structural removal, a picture
# drawn black, a probe refused) and on every string result (the net).
FILTERED_TOOLS = frozenset({
    "accessibility_snapshot", "assert_clickable", "assert_element_visible", "assert_text_present",
    "assert_url_matches", "batch_actions", "browser_snapshot", "check", "click", "click_and_wait", "click_at_corner",
    "click_at_image", "click_element_offset", "click_role", "click_text", "click_turnstile", "describe_page",
    "detect_anti_bot", "detect_content_pattern", "dialog_handle", "drag_and_drop", "extract_structured",
    "extract_table", "fill", "fill_form", "find_by_image", "form_introspect", "get_attribute", "get_html",
    "get_links", "get_text", "get_url", "go_back", "go_forward", "hover", "humanize_type", "inspect_element",
    "inspect_image", "list_frames", "navigate", "navigate_and_snapshot", "paste_text", "press_key",
    "query_selector_all", "record_start", "reload", "screenshot", "screenshot_burst", "screenshot_element",
    "scrape_page", "search_page", "select_option", "smart_fill", "solve_captcha", "solve_recaptcha_ai",
    "solve_turnstile_oscursor", "tab_list", "type_text", "uncheck", "upload_file", "verify_cf", "vision_check",
    "vision_describe", "vision_locate", "vision_ocr", "wait_and_click", "wait_for", "wait_for_change",
    "wait_for_navigation", "wait_for_network_idle", "wait_for_pixel", "wait_for_url", "workflow_run",
    "detect_and_bypass", "webmcp_tools",
})
# Tools that return nothing from a page or a site: starting and stopping, settings, input with no reply of page data,
# lists of the server's own things. Not a place for a tool that returns captured or stored page data.
NO_PAGE_CONTENT = frozenset({
    "attach_to_chrome", "browser_close", "browser_launch", "browser_recover", "cache_clear", "clone_chrome_profile",
    "tool_help",
    "close_all_instances", "close_instance", "console_clear", "console_start", "console_stop", "cookie_delete",
    "cookie_import", "cookie_set", "coverage_start", "detach", "download_list", "dry_run", "emulate_cpu",
    "emulate_device", "emulate_network", "fedcm_dialog", "fingerprint_audit", "fingerprint_rotate",
    "dialog_auto_handle", "get_viewport_size", "http_request_cancel", "identity_pin", "identity_show",
    "indexeddb_delete", "instance_describe", "instance_release", "intercept_start", "intercept_stop", "key_down",
    "key_up", "list_chrome_profiles", "list_external_chrome", "list_instances", "mouse_click_xy", "mouse_down",
    "mouse_drag_path", "mouse_drift", "mouse_move", "mouse_record", "mouse_replay", "mouse_up",
    "network_save_status", "network_start", "page_mask", "performance_metrics", "performance_trace_start",
    "profile_cleanup", "profile_report", "record_stop", "request_human_help", "scroll", "scroll_to",
    "server_status", "set_permission", "set_viewport_size", "spawn_browser", "storage_state_load", "switch_instance",
    "tab_close", "tab_focus", "tab_new", "tab_select", "wait_for_download", "wait_for_human", "workflow_status",
})

CATEGORIES = {
    "script": SCRIPT_TOOLS, "http": HTTP_TOOLS, "opaque": OPAQUE_TOOLS, "fetch": FETCH_TOOLS,
    "reader": READER_TOOLS, "filtered": FILTERED_TOOLS, "no_page_content": NO_PAGE_CONTENT,
}
