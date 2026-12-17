"""A note on the next result when the page's viewport size changed under the agent.

An agent caches coordinates from one look at the page. A window restored onto another screen,
a maximize, or a person dragging the window edge changes innerWidth x innerHeight with no
resize tool called, and the cached coordinates then point at the wrong thing (Human Benchmark:
launch said "window restored 1100x890", a few steps later the viewport read 2560x1323).

The size is read once per call of a tool that acts on the page (one evaluate, about a
millisecond) and kept per tab. The note appears only when the new size differs from the one
read at the previous such call. Tools that set or read the size on purpose, and the launch
tools, store the size without a note.
"""
from __future__ import annotations

import asyncio
from typing import Any, Optional

# Calls that act on the page or measure it for coordinates.
ACTING = frozenset({
    "navigate", "click", "click_text", "click_role", "click_and_wait", "click_at_corner",
    "click_element_offset", "wait_and_click", "fill", "type_text", "press_key", "paste_text",
    "mouse_click_xy", "mouse_move", "mouse_drift", "hover", "drag_and_drop", "mouse_drag_path",
    "scroll", "scroll_to", "select_option", "check", "uncheck", "upload_file", "wait_for",
    "screenshot", "browser_snapshot", "describe_page", "get_text", "click_turnstile",
    "key_down", "mouse_down",
})
# Calls that start a browser or choose the size: remember it, say nothing.
SEEDING = frozenset({
    "browser_launch", "spawn_browser", "attach_to_chrome", "tab_new", "tab_select", "tab_focus",
    "set_viewport_size", "get_viewport_size", "emulate_device", "switch_instance",
})

_LAST: dict[str, tuple[int, int]] = {}
READ_TIMEOUT = 1.0


async def _read(tab: Any) -> Optional[tuple[int, int]]:
    try:
        raw = await asyncio.wait_for(
            tab.evaluate("innerWidth + 'x' + innerHeight", return_by_value=True), READ_TIMEOUT)
    except Exception:
        return None
    raw = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
    w, _, h = str(raw).partition("x")
    return (int(w), int(h)) if w.isdigit() and h.isdigit() else None


async def after_tool(name: str) -> str:
    """The note to append to this tool's result, or ''. Never raises."""
    if name not in ACTING and name not in SEEDING:
        return ""
    try:
        from .helpers import dialog_note, target_key
        from .state import BrowserState
        if not BrowserState.is_up():
            return ""
        tab = BrowserState.active_tab()
        if dialog_note(tab):  # a page blocked by a dialog does not answer
            return ""
        key = target_key(tab)
        size = await _read(tab)
        if size is None:
            return ""
        before = _LAST.get(key)
        _LAST[key] = size
        if name in SEEDING or before is None or before == size:
            return ""
        return (f"[viewport changed: {before[0]}x{before[1]} -> {size[0]}x{size[1]} since the last "
                f"call that read it, and no resize tool was called here (a window restored on "
                f"another screen, a maximize, or the window dragged). Coordinates measured "
                f"before are stale: read them again with browser_snapshot or get_viewport_size]")
    except Exception:
        return ""


def forget(key: Optional[str] = None) -> None:
    """Drop one tab's size, or all of them (tests)."""
    if key is None:
        _LAST.clear()
    else:
        _LAST.pop(key, None)
