"""set_permission: answer a page's permission request without the prompt bubble.

The bubble is browser UI that CDP input cannot click, so an agent could neither refuse nor grant.
Browser.setPermission sets the answer for an origin; the page reads it back with
navigator.permissions.query, which is how the result is verified.
"""
from __future__ import annotations

import asyncio
import json
from typing import Optional
from urllib.parse import urlsplit

from nodriver import cdp

from .. import server as _srv
from .._app import mcp
from ..helpers import err, ok
from ..state import BrowserState

# Names Chrome 159 accepted in Browser.setPermission and navigator.permissions.query (measured on
# a local page). Others fail in one place or both: push needs userVisibleOnly, fullscreen needs
# allowWithoutGesture, midi-sysex, storage-access and the rest are not names the page can query.
PERMISSION_NAMES = (
    "camera", "microphone", "geolocation", "notifications", "midi", "clipboard-read",
    "clipboard-write", "persistent-storage", "idle-detection", "local-fonts", "window-management",
    "screen-wake-lock", "display-capture", "accelerometer", "gyroscope", "magnetometer",
)
STATES = ("denied", "granted", "prompt")
ALL_ORIGINS = "*"
_OVERRIDES_ATTR = "_mcp_permission_overrides"
_MEDIA = ("camera", "microphone")


def normalize_origin(origin: str) -> Optional[str]:
    """scheme://host[:port] from what the caller gave, or None when it is not an http(s) or file origin."""
    parts = urlsplit(origin.strip())
    if parts.scheme in ("http", "https") and parts.hostname:
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        try:
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            return None
        return f"{parts.scheme}://{host}{port}"
    return None


def shared_refusal(shared: bool, state: str, origin: str, own: bool) -> str:
    """Why a setting is refused on a browser that is not this server's own, else "".

    Such a browser (attached, or the person's own from the launcher) is the person's: a setting
    is browser wide, so every tab of that origin follows it, theirs included. Only a refusal for
    one origin is allowed there, and putting back to "prompt" only what this server itself set.
    """
    if not shared:
        return ""
    if origin == ALL_ORIGINS:
        return ("refused: this browser is the person's (attached, or opened from the launcher), and a "
                "setting for all origins would change every site they use. Name one origin")
    if state == "granted":
        return ("refused: this browser is the person's, and granting would give a site their camera, "
                "location or notifications. Only denied is allowed here")
    if state == "prompt" and not own:
        return ("refused: this browser is the person's, and prompt would undo a choice that is theirs. "
                "On it prompt only takes back a denied this server set")
    return ""


def _is_shared(browser, instance_id) -> bool:
    return bool(_srv._persons_browser(browser) or instance_id in _srv._ATTACHED_BROWSERS)


async def _tab_origin(tab) -> str:
    raw = await asyncio.wait_for(tab.evaluate("location.origin", return_by_value=True), 5)
    return str(getattr(raw, "value", raw) or "")


async def _page_state(tab, name: str) -> str:
    raw = await asyncio.wait_for(tab.evaluate(
        "navigator.permissions.query({name: %s}).then(r => r.state, e => 'unreadable: ' + e.message)"
        % json.dumps(name), await_promise=True, return_by_value=True), 5)
    return str(getattr(raw, "value", raw))


@mcp.tool()
async def set_permission(name: str, state: str, origin: Optional[str] = None) -> str:
    """Answer a permission a page asks for (camera, microphone, geolocation, notifications...) without the prompt.

    name: camera, microphone, geolocation, notifications, midi, clipboard-read, clipboard-write,
    persistent-storage, idle-detection, local-fonts, window-management, screen-wake-lock,
    display-capture, accelerometer, gyroscope or magnetometer. state: denied, granted or prompt.
    origin: scheme://host[:port], default the active tab's; "*" is every origin.

    Use denied to refuse a prompt. Grant only when the person asked: camera and microphone then
    give the page the real devices, unless Chrome runs with --use-fake-device-for-media-stream
    (extra_args). On an attached browser or the person's own, "*" and granted are refused.
    The result says what the page reads after (navigator.permissions.query), or that it was not
    checked. Measured headless on Chrome 159: the setting is session only (gone after a relaunch
    of the same profile); a request made earlier was already rejected, as headless dismisses a
    prompt at once and Chrome keeps that as denied in the profile, so prompt lifts it for the
    session; a request waiting at a headed prompt was not measured.

    A camera test (measured, Chrome 159): launch with extra_args --use-fake-device-for-media-stream
    (a test camera and microphone instead of the real ones) and --use-file-for-fake-video-capture=
    <absolute path>.y4m (the camera plays that video), then grant one origin here; another origin
    stays denied. Never --use-fake-ui-for-media-stream: it grants EVERY page with no prompt. Chrome
    reads the y4m again on each getUserMedia call: replace the file with an atomic rename (write a
    new file next to it, then os.replace) and let the page ask again; a stream already open can show
    a torn frame. The track's label is the file's path.
    """
    name = (name or "").strip().lower()
    state = (state or "").strip().lower()
    if name not in PERMISSION_NAMES:
        return err(f"set_permission: unknown name {name!r}; valid: {', '.join(PERMISSION_NAMES)}. Nothing was set")
    if state not in STATES:
        return err(f"set_permission: unknown state {state!r}; valid: {', '.join(STATES)}. Nothing was set")
    try:
        browser = BrowserState.browser
        if browser is None or not BrowserState.is_up():
            return err("set_permission: no browser is running; call browser_launch first. Nothing was set")
        tab = None
        try:
            tab = BrowserState.active_tab()
        except Exception as exc:
            tab_problem = str(exc)
        else:
            tab_problem = ""
        if origin is None:
            if tab is None:
                return err(f"set_permission: no usable tab to take the origin from ({tab_problem}); "
                           "pass origin. Nothing was set")
            tab_origin = await _tab_origin(tab)
            target = normalize_origin(tab_origin)
            if target is None:
                return err(f"set_permission: the active tab's origin is {tab_origin or 'empty'!r} "
                           "(about:blank, data: and file pages have none); pass origin. Nothing was set")
        elif origin.strip() == ALL_ORIGINS:
            target = ALL_ORIGINS
        else:
            target = normalize_origin(origin)
            if target is None:
                return err(f"set_permission: origin {origin!r} is not scheme://host[:port] "
                           "(http or https), or '*' for every origin. Nothing was set")
        instance = BrowserState.current_instance_id
        overrides = getattr(browser, _OVERRIDES_ATTR, set())
        shared = _is_shared(browser, instance)
        refusal = shared_refusal(shared, state, target, (name, target) in overrides)
        if refusal:
            return err(f"set_permission: {refusal}. Nothing was set")
        connection = getattr(browser, "connection", None) or browser
        await asyncio.wait_for(connection.send(cdp.browser.set_permission(
            cdp.browser.PermissionDescriptor(name=name), cdp.browser.PermissionSetting(state),
            origin=None if target == ALL_ORIGINS else target)), 10)
        overrides = set(overrides)
        overrides.discard((name, target)) if state == "prompt" else overrides.add((name, target))
        try:
            setattr(browser, _OVERRIDES_ATTR, overrides)
        except Exception:
            pass
        head = (f"{name} set to {state} for "
                f"{'every origin' if target == ALL_ORIGINS else target} on this browser (session only: "
                "Chrome drops it when the browser closes)")
        seen = ""
        if tab is None:
            seen = f"; the page was not checked (no usable tab: {tab_problem})"
        else:
            tab_origin = await _tab_origin(tab)
            if target != ALL_ORIGINS and normalize_origin(tab_origin) != target:
                seen = f"; the page was not checked (the active tab is on {tab_origin or 'no origin'}, not {target})"
            else:
                read = await _page_state(tab, name)
                seen = (f"; the page now reads {read}" if read == state else
                        f"; the page reads {read}, not {state}: the setting did not take effect there")
        note = ""
        if state == "granted" and name in _MEDIA:
            note = (f"; the page can use the real {name} unless Chrome was started with "
                    "--use-fake-device-for-media-stream")
        if shared and state == "denied":
            note += "; on a browser that is the person's this applies to all their tabs of that origin"
        return ok(head + seen + note)
    except Exception as exc:
        return err(f"set_permission: {type(exc).__name__}: {exc}. The setting may not have been applied")
