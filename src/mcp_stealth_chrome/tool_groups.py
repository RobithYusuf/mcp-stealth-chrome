"""Discovery-only tool profiles."""
from __future__ import annotations

# Each registered tool appears in exactly one group.  Profiles are discovery, not authorization:
# call_tool and batch/workflow retain the complete registry.
GROUPS: dict[str, frozenset[str]] = {
    "core": frozenset({
        "server_status", "browser_launch", "browser_close", "browser_recover", "navigate", "go_back",
        "go_forward", "reload", "tab_list", "tab_new", "tab_select", "tab_close", "browser_snapshot",
        "get_text", "describe_page", "get_url", "screenshot", "click", "click_text", "click_role", "fill",
        "type_text", "press_key", "select_option", "check", "uncheck", "scroll", "scroll_to", "hover",
        "wait_for", "wait_for_change",         "wait_for_navigation", "wait_for_url", "evaluate", "dialog_handle",
        "dialog_auto_handle", "fedcm_dialog", "request_human_help", "wait_for_human", "click_and_wait",
    }),
    "research": frozenset({
        "web_search", "scrape_markdown", "smart_fetch", "deep_research", "search_page", "social_digest",
        "social_research", "github_read", "youtube_read", "scrape_page", "detect_content_pattern",
        "extract_structured", "extract_table", "get_links", "batch_actions", "fill_form",
        "navigate_and_snapshot", "workflow_run", "http_request", "http_session_cookies",
        "http_request_with_session", "http_request_status", "http_request_cancel", "http_request_retry",
        "session_warmup",
    }),
    "stealth": frozenset({
        "identity_pin", "identity_show", "fingerprint_rotate", "fingerprint_audit", "detect_anti_bot",
        "detect_and_bypass", "solve_captcha", "solve_recaptcha_ai", "verify_cf", "click_turnstile",
        "solve_turnstile_oscursor", "humanize_type", "mouse_click_xy", "mouse_move", "mouse_drift",
        "mouse_record", "mouse_replay", "drag_and_drop", "click_at_image", "find_by_image",
        "vision_locate", "vision_describe", "vision_ocr", "vision_check", "paste_text", "click_at_corner",
        "click_element_offset",
    }),
    "debug": frozenset({
        "console_start", "console_get", "console_clear", "get_page_errors", "network_start", "network_get",
        "network_save_status", "intercept_start", "intercept_log", "intercept_stop", "dry_run", "export_har",
        "export_curl", "performance_trace_start", "performance_trace_stop", "performance_metrics",
        "performance_timeline", "web_vitals", "emulate_network", "emulate_cpu", "emulate_device",
        "coverage_start", "coverage_stop", "memory_heap_snapshot", "wait_for_network_idle",
        "accessibility_snapshot", "assert_clickable", "assert_text_present", "assert_url_matches",
        "assert_element_visible", "inspect_element", "inspect_image", "get_html", "get_attribute",
        "query_selector_all", "list_frames", "frame_evaluate", "form_introspect", "cache_clear",
    }),
    "profiles": frozenset({
        "attach_to_chrome", "detach", "list_external_chrome", "spawn_browser", "list_instances",
        "switch_instance", "instance_describe", "instance_release", "close_instance", "close_all_instances",
        "profile_report", "profile_cleanup", "list_chrome_profiles", "clone_chrome_profile", "cookie_list",
        "cookie_set", "cookie_delete", "cookie_import", "cookie_export", "localstorage_get", "localstorage_set",
        "sessionstorage_get", "indexeddb_list", "indexeddb_delete", "storage_state_save", "storage_state_load",
        "auth_capture", "smart_fill",
        "storage_snapshot", "storage_diff", "upload_file", "set_viewport_size", "get_viewport_size",
        "screenshot_element", "save_pdf", "inject_init_script", "wait_for_function", "wait_for_request",
        "wait_for_response", "tab_focus",
    }),
}
GROUP_NAMES = tuple(GROUPS)


def parse(raw: object) -> tuple[bool, str | tuple[str, ...]]:
    """Parse the setting's comma-separated groups, refusing the whole value on any error."""
    if raw == "all":
        return True, "all"
    if isinstance(raw, (tuple, list)):
        names = tuple(str(part).strip().lower() for part in raw)
    elif isinstance(raw, str):
        names = tuple(part.strip().lower() for part in raw.split(","))
    else:
        return False, "all"
    if not names or any(not name or name not in GROUPS for name in names):
        return False, "all"
    return True, tuple(dict.fromkeys(names))


def selected_groups(value: object) -> tuple[str, ...]:
    if value == "all" or value is None:
        return GROUP_NAMES
    names = tuple(value) if isinstance(value, (tuple, list)) else ()
    return tuple(dict.fromkeys(("core", *names)))


def selected_tools(value: object) -> frozenset[str]:
    return frozenset().union(*(GROUPS[name] for name in selected_groups(value)))


def summary(value: object) -> dict:
    groups = selected_groups(value)
    listed = selected_tools(value)
    hidden = {name: len(names) for name, names in GROUPS.items() if name not in groups}
    return {"value": value, "groups": list(groups), "listed": len(listed),
            "hidden": sum(hidden.values()), "hidden_groups": hidden}
