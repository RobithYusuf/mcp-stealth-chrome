"""Debug and meta tools: server_status, get_page_errors, fingerprint_audit and export_curl, with
the OS cursor check that server_status reports.

Moved out of server.py unchanged. The OS cursor probe thread and its lock stay in server.py,
where the server starts the probe; this module reads them as _srv.<name> at call time.
"""

import asyncio
import contextlib
import ipaddress
import json
import time
from typing import Any, Literal, Optional, Union

from .. import __version__
from .. import brave as brave_mode
from .. import fingerprint_probe as _probe
from .. import patches as _patches
from .. import presence
from .. import profile_gc
from .. import server_registry
from .._app import mcp
from ..helpers import (
    adblock_package_note,
    BODY_REVEAL_NOTE,
    err,
    mask_body,
    mask_headers,
    mask_url,
    masked_value,
    reveal_mode,
    ok,
)
from ..identity import chrome_version
from ..state import BrowserState
from . import capture as _capture
from .storage import _cookie_site_match
from .. import server as _srv


def _status_profile() -> str:
    """The profile the current browser really uses, not the default it would get."""
    if BrowserState.current_profile_dir:
        return str(BrowserState.current_profile_dir)
    browser = BrowserState.browser
    if browser is None:
        return str(_srv.PROFILE_DIR)  # through server: tests point that name at a temporary folder
    if getattr(browser, "_process", None) is None and not getattr(browser, "_process_pid", None):
        return "(attached Chrome: profile not known)"
    data_dir = getattr(getattr(browser, "config", None), "user_data_dir", None)
    return f"(ephemeral) {data_dir}" if data_dir else "(ephemeral)"


def _loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _cdp_endpoint(browser: Any) -> Optional[dict]:
    """The current browser's DevTools endpoint: host, port and the browser's own websocket URL, or
    None with no browser. A launch binds 127.0.0.1; attach_to_chrome(host=...) can name another
    machine, and then a note says so rather than leave it to be noticed."""
    if browser is None:
        return None
    config = getattr(browser, "config", None)
    host, port = getattr(config, "host", None), getattr(config, "port", None)
    ws = None
    with contextlib.suppress(Exception):
        ws = browser.websocket_url  # /json/version's webSocketDebuggerUrl, read at connect
    endpoint: dict[str, Any] = {"host": host, "port": port, "browser_ws": str(ws) if ws else None}
    if host is not None and not _loopback(str(host)):
        endpoint["note"] = (f"{host} is not a loopback address: this browser's DevTools port is "
                            "reached over the network (attach_to_chrome named that host)")
    return endpoint


@mcp.tool()
async def server_status() -> str:
    """Diagnostic info about the server, browser, and CDP compatibility patches.

    `compat_patches`: read it when captures come back empty. A nodriver patch that failed to apply crashes
    nothing but leaves console/network capture empty, which looks like a quiet page.

    `dock_icon`: whether visible browsers get their own Dock icon (macOS): off, beta-ready (they run from
    Chrome Beta with the project icon), beta-missing, icon-missing or unavailable, with the reason. Reading
    it changes nothing.

    `block_ads`: per browser launched with block_ads=True, the requests looked at, blocked and allowed by
    type and host, the targets covered and any that could not be, and the filter lists' age.

    `cdp`: the current browser's DevTools endpoint, {host, port, browser_ws} (its own websocket URL), or
    null with no browser. A host that is not a loopback address carries a note saying so.

    `profile_gc`: the startup pass over leftover privacy-profiles/* and profile-pid<N> folders: what it
    removed, kept because it holds data, found in use, and errors. It never removes a fallback with cookies,
    logins, storage, extensions or bookmarks; `fallback_profiles_left` counts those for profile_report and
    profile_cleanup.
    """
    if BrowserState.browser is not None:
        # A tab the page opened is unknown until asked, which reported one tab too few.
        with contextlib.suppress(Exception):
            await _srv._refresh_tabs()
    status = {
        "version": __version__,
        "session": BrowserState.session_key(),
        "browser_running": BrowserState.is_up(),
        "browser": brave_mode.product_of(BrowserState.browser) if BrowserState.browser is not None else None,
        "instance": BrowserState.current_instance_id,
        "cdp": _cdp_endpoint(BrowserState.browser),
        "tabs": len(BrowserState.tabs),
        "active_tab": BrowserState.active_tab_index,
        "console_capture": BrowserState.capture_console,
        "network_capture": BrowserState.capture_network,
        "console_logs": len(BrowserState.console_logs),
        "network_logs": len(BrowserState.network_logs),
        "network_indexed": len(BrowserState.network_index),
        "page_errors": len(BrowserState.page_errors),
        "intercepting": bool(_capture._INTERCEPT.get("active")),
        "profile_dir": _status_profile(),
        "compat_patches": _patches.status(),
        "remote_allow_origins": await asyncio.to_thread(_srv._allow_origins_by_instance),
        "os_cursor": await _os_cursor_status(),
        "dock_icon": await _srv._dock_icon_status(),
        "dock_icon_brave": await _srv._brave_beta_status(),
        # Each personal setting with where its value came from (env, the settings file, the default):
        # a setting that "does not change" is usually one an environment variable fixes.
        "settings": _srv._settings_report(),
        "tools": _srv._tool_groups_status(),
        "chrome_prompts": {"setting": _srv._settings_report().get("chrome_prompts"),
                           "running": _srv._chrome_prompts_running()},
        "brave": {**(await asyncio.to_thread(_srv._brave_status)), "lean_running": _srv._brave_lean_running()},
        "profile_gc": profile_gc.status(),
        "registry": server_registry.registry_state(),
        "other_servers": server_registry.other_servers(_srv.state_data_root()),
        "block_ads": (_srv._adblock_if_loaded().status([BrowserState.browser] + [
            snap.browser for snap in BrowserState.instances.values()]) if _srv._adblock_if_loaded()
            else {"browsers": [], "package": adblock_package_note(),
                  "note": "no launch in this process asked for block_ads"}),
        "worker_identity": _srv.worker_identity.status([BrowserState.browser] + [
            snap.browser for snap in BrowserState.instances.values()]),
        "agent_overlay": {
            "default": "on" if presence.wanted(None) else "off (the agent_overlay setting)",
            "available": presence.unavailable() or "yes",
            "style": presence.style(),
            "change": "the bar's ... menu, or mcp-stealth-chrome settings; see settings",
            "instances": {iid: presence.status(b) for iid, b in [
                (BrowserState.current_instance_id, BrowserState.browser)] + [
                (i, snap.browser) for i, snap in BrowserState.instances.items()] if b is not None},
        },
    }
    return ok(json.dumps(status, indent=2, default=str))


_OS_CURSOR_REMEASURE = 60.0


async def _os_cursor_status() -> dict:
    """Whether solve_turnstile_oscursor could run here, checked without any input.

    Missing the [os-cursor] extra otherwise shows only when the tool is called. Never waits
    long: an answer not ready yet is reported as still being measured, not as a failure.
    """
    if _srv._OS_CURSOR_PROBE["thread"] is None:
        _srv._start_os_cursor_probe()
    thread = _srv._OS_CURSOR_PROBE["thread"]
    if _srv._OS_CURSOR_PROBE["result"] is None and thread is not None:
        await asyncio.to_thread(thread.join, 0.5)  # a warm measurement takes milliseconds
    result, measured_at = _srv._OS_CURSOR_PROBE["result"], _srv._OS_CURSOR_PROBE["measured_at"]
    if result is None:
        waited = time.monotonic() - (_srv._OS_CURSOR_PROBE["started"] or time.monotonic())
        return {"available": None,
                "detail": f"still being measured (started {waited:.1f} s ago); ask again shortly"}
    if measured_at is not None and time.monotonic() - measured_at > _OS_CURSOR_REMEASURE:
        _srv._start_os_cursor_probe()  # permissions can change; this answer stands until the next one
    available, reason = result
    return {"available": bool(available), "detail": reason}


@mcp.tool()
async def get_page_errors(allow_on_masked_page: bool = False) -> str:
    """Uncaught JS exceptions captured since console_start(), WITH the capture status.

    Returns {attached, total, errors}. `attached` false + empty means NOT MONITORED, not
    "no errors": exceptions are only seen on a tab console_start() has armed. After
    console_stop it says "not monitored since <time>" and keeps what was captured before.
    In console_start's quiet mode an error carries its message, file and line, not a stack.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        tab = BrowserState.active_tab()
    except Exception:
        tab = None
    attached = tab is not None and _srv._target_key(tab) in _srv._CONSOLE_ARMED_TAB_IDS
    payload: dict[str, Any] = {"attached": attached, "total": len(BrowserState.page_errors),
                               "errors": BrowserState.page_errors}
    stopped_at = _srv._CONSOLE_STOPPED_TABS.get(_srv._target_key(tab)) if tab is not None else None
    if stopped_at and not attached:
        payload["stopped_at"] = stopped_at
        payload["errors_are"] = "captured before console_stop"
        payload["note"] = (f"not monitored since {stopped_at} (console_stop). 'errors' are what was "
                           "captured before that and stay readable; an error after that time "
                           "was not recorded, so a short list is not 'no errors'. "
                           "console_start() turns capture on again.")
    elif not attached:
        payload["note"] = ("NOT listening on the active tab. An empty list here means nothing "
                           "was monitored. Call console_start().")
    return ok(json.dumps(payload, indent=2, default=str))


# Headers Chrome recomputes per connection. Replaying them verbatim is worse
# than omitting them: a stale :authority or a Content-Length that no longer
# matches the body is itself a bot signal.
_CURL_SKIP_HEADERS = {
    "content-length", "host", "connection", "keep-alive", "proxy-connection",
    "transfer-encoding", "upgrade", "te", "trailer", "expect",
}


def _shq(value: str) -> str:
    """POSIX single-quote a value so it survives the shell verbatim."""
    return "'" + str(value).replace("'", "'\\''") + "'"


# Runs in-page. Gathers the signals bot-detectors actually read, plus the
# cross-field pairs that expose a spoof: detectors flag INCONSISTENCY (a Windows
# UA on a MacIntel platform) far more reliably than any single "bot-like" value.
_FINGERPRINT_AUDIT_JS = r"""
(async () => {
  const out = {};
  const nav = navigator;
  out.webdriver = nav.webdriver === undefined ? "undefined" : String(nav.webdriver);
  out.language = nav.language;
  out.plugins = nav.plugins?.length ?? null;
  out.mime_types = nav.mimeTypes?.length ?? null;
  out.site_host = /^https?:$/.test(location.protocol) ? location.hostname : null;
  out.has_chrome_object = typeof window.chrome === "object" && window.chrome !== null;
  out.chrome_runtime = !!(window.chrome && window.chrome.runtime);
  out.timezone_offset_min = new Date().getTimezoneOffset();
  out.screen = screen.width + "x" + screen.height;
  out.avail = screen.availWidth + "x" + screen.availHeight;
  out.outer = window.outerWidth + "x" + window.outerHeight;
  out.inner = window.innerWidth + "x" + window.innerHeight;
  out.color_depth = screen.colorDepth;
  out.pixel_ratio = window.devicePixelRatio;
  out.touch_points = nav.maxTouchPoints;
  out.pdf_viewer = nav.pdfViewerEnabled === undefined ? null : nav.pdfViewerEnabled;
  out.notification_permission = typeof Notification === "undefined" ? null : Notification.permission;
  out.secure_context = window.isSecureContext;
  out.navigator_brave = typeof nav.brave === "object" && nav.brave !== null;
  out.mobile = nav.userAgentData?.mobile;

  try {
    const c = document.createElement("canvas");
    const gl = c.getContext("webgl") || c.getContext("experimental-webgl");
    if (gl) {
      const dbg = gl.getExtension("WEBGL_debug_renderer_info");
      out.webgl_vendor = dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) : null;
      out.webgl_renderer = dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : null;
    } else { out.webgl_vendor = null; out.webgl_renderer = null; }
  } catch (e) { out.webgl_vendor = null; out.webgl_renderer = null; }

  try {
    // Same input twice: a canvas that changes between draws is a randomiser,
    // which is itself detectable as non-human.
    const draw = () => {
      const c = document.createElement("canvas");
      c.width = 200; c.height = 40;
      const ctx = c.getContext("2d");
      ctx.textBaseline = "top";
      ctx.font = "14px Arial";
      ctx.fillStyle = "#f60"; ctx.fillRect(0, 0, 100, 20);
      ctx.fillStyle = "#069"; ctx.fillText("mcp-stealth-audit", 2, 15);
      return c.toDataURL();
    };
    const a = draw(), b = draw();
    out.canvas_stable = a === b;
    out.canvas_hash = a.length + ":" + a.slice(-24);
  } catch (e) { out.canvas_stable = null; }

  try {
    out.notification_state = (await nav.permissions.query({name:'notifications'})).state;
  } catch (e) {}

  // Classic automation leaks
  const leaks = [];
  for (const k of Object.keys(window)) {
    if (/^(cdc_|\$cdc|__webdriver|__selenium|__nightmare|__fxdriver|_phantom|callPhantom|domAutomation)/.test(k)) {
      leaks.push(k);
    }
  }
  out.automation_globals = leaks;
  out.error_stack_has_puppeteer = (() => {
    try { null.f(); } catch (e) {
      return /puppeteer|playwright|nodriver/i.test(String(e.stack || ""));
    }
    return false;
  })();
  return JSON.stringify(out);
})()
"""


_SPEECH_VOICES_JS = """
new Promise((resolve) => {
  const report = () => {
    const v = speechSynthesis.getVoices();
    return JSON.stringify({total: v.length, google: v.filter((x) => x.name.startsWith("Google")).length});
  };
  if (speechSynthesis.getVoices().length) return resolve(report());
  speechSynthesis.addEventListener("voiceschanged", () => resolve(report()), {once: true});
  setTimeout(() => resolve(report()), 2500);
})
"""

# ICE candidates a page gathers with no STUN server: only this machine's own interfaces. Chrome
# hides them behind .local names unless a policy or a permission exposes them.
_WEBRTC_PROBE_JS = """
(async () => {
  let pc, timer;
  try {
    const found = [];
    pc = new RTCPeerConnection({iceServers: []});
    pc.createDataChannel('audit');
    const done = new Promise(resolve => {
      pc.onicecandidate = e => {
        if (!e.candidate) resolve(true);
        else if (e.candidate.candidate) found.push(e.candidate.candidate.split(' ')[4]);
      };
      timer = setTimeout(() => resolve(false), 2000);
    });
    await pc.setLocalDescription(await pc.createOffer());
    return JSON.stringify({candidates:found, complete:await done});
  } catch (_) { return JSON.stringify({error:'could not gather candidates'}); }
  finally { clearTimeout(timer); if (pc) pc.close(); }
})()
"""


async def _eval_json(tab: Any, script: str, what: str) -> Optional[dict]:
    """A probe's JSON answer, or None when it could not be read."""
    with contextlib.suppress(Exception):
        raw = await _srv._wait(tab.evaluate(script, await_promise=True, return_by_value=True),
                               timeout=6, what=what)
        raw = raw.value if hasattr(raw, "value") and not isinstance(raw, str) else raw
        data = json.loads(raw) if raw else None
        return data if isinstance(data, dict) else None
    return None


def _language_region(languages: str) -> str:
    """The region of the first language tag ("id-ID,id" gives "ID"), or ""."""
    first = (languages or "").split(",")[0].strip()
    parts = first.replace("_", "-").split("-")
    return parts[1].upper() if len(parts) > 1 and len(parts[1]) == 2 else ""


async def _local_contexts(browser, fingerprint, page, brave, missing):
    """Probe on a random loopback origin, then clear only that origin's service-worker data."""
    if BrowserState.current_instance_id in _srv._ATTACHED_BROWSERS:
        return {'error': 'attached browser: launch identity unknown'}
    connection = getattr(browser, 'connection', None) or browser
    tab = None
    try:
        async with _probe.loopback_page() as url, asyncio.timeout(8):
            tab = await _srv._open_background_tab(browser)
            await _srv._apply_fingerprint_to_tab(tab, fingerprint)
            await tab.get(url)
            await _srv._wait_load_complete(tab, 3)
            # Never run registration code on a redirected page. The only document
            # with collect() is served on the random loopback path for this call.
            guard = f'location.href.startsWith({json.dumps(url)}) && typeof collect === "function"'
            identity = await _eval_json(tab, f'({guard}) && readIdentity().then(JSON.stringify)', 'probe identity')
            different = [label for key, label in _probe.FIELDS.items()
                         if page.get(key) is not None and (identity or {}).get(key) != page[key]
                         and not (brave and key == 'hardware_concurrency')]
            if not identity or different:
                return {'error': 'probe tab identity not verified' + (': ' + ', '.join(different) if different else '')}
            result = await _eval_json(tab, f'({guard}) && collect()', 'local contexts') or {'error': 'no probe tab reply'}
            from urllib.parse import urlsplit
            from nodriver.cdp import storage as cdp_storage
            await asyncio.wait_for(tab.send(cdp_storage.clear_data_for_origin(
                f'{urlsplit(url).scheme}://{urlsplit(url).netloc}', 'service_workers,cache_storage')), 3)
            return result
    except Exception as exc:
        return {'error': f'probe tab unavailable ({type(exc).__name__})'}
    finally:
        if tab is not None:
            try:
                await asyncio.wait_for(tab.close(), 3)
            except Exception:
                missing.append('Probe tab: could not confirm closure')


def _profile_kind(attached):
    path = BrowserState.current_profile_dir
    if attached:
        return 'unknown'
    if BrowserState.current_privacy:
        return 'privacy'
    if path is None:
        return 'temporary'
    root = _srv.PROFILE_DIR.parent
    if path.parent == root:
        if profile_gc.FALLBACK_NAME.fullmatch(path.name):
            return 'fallback'
        if path.name in ('profile', 'brave-profile'):
            return 'main'
    if path.parent in (_srv.PROFILES_ROOT, root / 'brave-profiles'):
        return 'named'
    return 'custom'


async def _profile_report(browser, host, attached, missing):
    counts = {'site': None, 'overall': None}
    try:
        cookies = await asyncio.wait_for(browser.cookies.get_all(), 3)
        counts['overall'] = len(cookies)
        if host:
            counts['site'] = sum(_cookie_site_match(c.domain, host) for c in cookies)
        else:
            missing.append('Site cookie count: no HTTP(S) page')
    except Exception as exc:
        missing.append(f'Cookie counts not measured ({type(exc).__name__})')
    return {'kind': _profile_kind(attached), 'cookies': counts}


def _compare_contexts(contexts, brave, critical, checked, missing):
    page = contexts['page']
    for name in ('dedicated', 'shared', *_probe.LOCAL):
        data = contexts.get(name) or {}
        if not data or data.get('error'):
            missing.append(f"{name} not measured: {data.get('error') or 'no reply'}")
            continue
        absent, equal = [], []
        for key, label in _probe.FIELDS.items():
            if page.get(key) is None or data.get(key) is None:
                absent.append(label)
            elif page[key] == data[key]:
                equal.append(label)
            elif brave and key == 'hardware_concurrency' and name in _probe.LOCAL:
                missing.append(f'{name}: hardwareConcurrency differs across sites; Brave farbling is expected')
            else:
                critical.append(f'{name} {label}: page reads {page[key]!r}, {name} reads {data[key]!r}')
        if absent:
            missing.append(f"{name} not measured on both sides: {', '.join(absent)}")
        if equal:
            checked.append(f"page vs {name}: {', '.join(equal)}")


def _check_display(fp, brave, check, warnings, missing):
    headless = fp['mode'] == 'headless'

    def tell(normal, label, detail):
        fix = '; headed avoids this headless configuration' if headless else '; not proof of headless mode'
        check(normal, label, detail + fix, 'warning')

    for key, label in (('plugins', 'navigator.plugins'), ('mime_types', 'navigator.mimeTypes')):
        if fp.get(key) is None:
            missing.append(f'{label}: unavailable')
        elif not brave:
            tell(fp[key] > 0, label, 'empty list')
    state, permission = fp.get('notification_state'), fp.get('notification_permission')
    if state is None or permission is None:
        missing.append('Notification permission comparison unavailable')
    else:
        fp['permissions_consistent'] = state == ('prompt' if permission == 'default' else permission)
        tell(fp['permissions_consistent'], 'Notification.permission',
             f'{permission}, but permissions.query returned {state}')
    renderer = fp.get('webgl_renderer')
    if not renderer or not fp.get('webgl_vendor'):
        missing.append('WebGL renderer or vendor unavailable')
    if renderer:
        software = any(s in renderer.lower() for s in ('swiftshader', 'llvmpipe', 'softpipe'))
        tell(not software, 'WebGL renderer', f'software rendering ({renderer})')
        # ANGLE is cross-platform. Only an identifiable native backend implies an OS.
        if not software and ('Direct3D' in renderer or 'Apple' in renderer):
            platform = fp.get('platform', '')
            check(platform.startswith('Mac' if 'Apple' in renderer else 'Win'),
                  'WebGL renderer vs platform', f'{renderer!r} does not match {platform!r}')
    if fp.get('canvas_stable') is None:
        missing.append('Canvas stability: unavailable')
    elif not brave:
        check(fp['canvas_stable'], 'canvas stability', 'identical draws differ', 'warning')

    outer, inner, screen, avail = (tuple(map(int, fp[k].split('x'))) for k in ('outer', 'inner', 'screen', 'avail'))
    tell(min(outer) > 0, 'window.outer dimensions', f"outer size is {fp['outer']}")
    if min(outer + screen) > 0:
        tell(all(a <= b for a, b in zip(outer, screen)), 'window vs screen size',
             f"window {fp['outer']} is larger than its screen {fp['screen']}")
        tell(all(a <= b for a, b in zip(inner, outer)), 'inner vs outer size',
             f"viewport {fp['inner']} exceeds window {fp['outer']}")
        tell(all(a <= b for a, b in zip(avail, screen)), 'screen.avail vs screen size',
             f"available area {fp['avail']} exceeds screen {fp['screen']}")
        if headless:
            tell(outer != inner, 'inner vs outer dimensions', 'no space for browser controls')
            tell(screen != avail, 'available screen area', 'no reserved desktop area')
    if headless:
        warnings.append('Headless launch: headed avoids headless mode. Individual signals also occur on real desktops.')


@mcp.tool()
async def fingerprint_audit(url: Optional[str] = None) -> str:
    """Compare this page with its dedicated and shared workers, and with a service worker
    and two frames on a short-lived loopback page in a background tab. No service worker
    is registered on this site. Checks browser mode, profile kind and cookie counts, WebRTC
    and any saved exit-location lookup. Reports next steps and unmeasured signals, not a
    prediction of site access. Pass url to navigate there first, or omit for the current page.
    """
    try:
        started = time.monotonic()
        tab = BrowserState.active_tab()
        browser = BrowserState.browser
        attached = BrowserState.current_instance_id in _srv._ATTACHED_BROWSERS
        if url:
            await _srv._wait(tab.get(url), what="fingerprint_audit navigate")
            await _srv._wait_load_complete(tab, 3)
        fp, contexts, voices, rtc = await asyncio.gather(
            _eval_json(tab, _FINGERPRINT_AUDIT_JS, 'fingerprint_audit'),
            _eval_json(tab, _probe.WORKERS, 'fingerprint_audit workers'),
            _eval_json(tab, _SPEECH_VOICES_JS, 'fingerprint_audit voices'),
            _eval_json(tab, _WEBRTC_PROBE_JS, 'fingerprint_audit webrtc'))
        if not fp or not contexts or not contexts.get('page'):
            return err('fingerprint_audit: could not read the page identity')
        page = contexts['page']
        fp.update(page)
        fp['ua_data'] = (dict(brands=page['brands'], platform=page.get('hint_platform'), mobile=fp.pop('mobile', None),
                              fullVersionList=page.get('full_version_list'), platformVersion=page.get('platform_version'))
                         if 'brands' in page else None)
        critical: list[str] = []
        warnings: list[str] = []
        checked: list[str] = []
        not_checked_hints: list[str] = []
        next_steps: list[str] = []
        fp['mode'] = 'unknown' if attached else 'headless' if BrowserState.current_headless else 'headed'
        if attached:
            not_checked_hints.append('Attached browser: launch mode, profile kind and proxy unknown')

        def check(is_ok: bool, label: str, detail: str, severity: str = "critical"):
            if is_ok:
                checked.append(label)
            else:
                (critical if severity == "critical" else warnings).append(
                    f"{label}: {detail}")

        check(fp.get("webdriver") in ("undefined", "false"), "navigator.webdriver",
              f"exposed as {fp.get('webdriver')!r} — the single most-checked flag")
        check(not fp.get("automation_globals"), "automation globals",
              f"leaked {fp.get('automation_globals')}")
        check(not fp.get("error_stack_has_puppeteer"), "error stack",
              "stack traces name an automation library")
        check(bool(fp.get("has_chrome_object")), "window.chrome",
              "missing — real Chrome always defines it")
        check(bool(fp.get("languages")), "navigator.languages",
              "empty — real browsers always report at least one", "warning")

        ua = (fp.get("user_agent") or "")
        platform = (fp.get("platform") or "")
        ua_os = ("windows" if "Windows" in ua else
                 "mac" if "Macintosh" in ua or "Mac OS" in ua else
                 "linux" if "Linux" in ua or "X11" in ua else "unknown")
        plat_os = ("windows" if platform.startswith("Win") else
                   "mac" if platform.startswith("Mac") else
                   "linux" if "Linux" in platform else "unknown")
        check(ua_os == plat_os or "unknown" in (ua_os, plat_os),
              "UA vs navigator.platform",
              f"UA says {ua_os}, platform says {plat_os} ({platform!r}) — "
              f"detectors weight this mismatch heavily")

        check("HeadlessChrome" not in ua, "headless marker in UA",
              "the User-Agent announces HeadlessChrome; headed avoids it", "warning")
        # Brave is told apart by navigator.brave, which it defines on secure pages, and by the
        # executable this server started. Its farbling is Brave working as intended.
        on_brave = bool(fp.get("navigator_brave")) or brave_mode.product_of(tab) == brave_mode.BRAVE
        own_brand = brave_mode.brand(brave_mode.BRAVE if on_brave else brave_mode.CHROME)
        if on_brave:
            checked.append(
                "Brave farbling: expected, not a leak. Canvas, audio, hardwareConcurrency and "
                "plugins differ per site and per session by design, as in every Brave")
        ua_data = fp.get("ua_data")
        ua_version = chrome_version(ua)
        if ua_version and ua_data is None:
            # userAgentData only exists on secure contexts, so this is unmeasured
            # here rather than clean.
            not_checked_hints.append(
                "Client hints (navigator.userAgentData) unavailable on this page; check the secure context")
        elif ua_version:
            brands = ua_data.get("brands") or []
            check(bool(brands), "userAgentData.brands",
                  "empty on a Chrome UA — real Chrome always lists its brands")
            major = ua_version.split(".")[0]
            chrome_brand = next((b for b in brands if b.startswith(f"{own_brand}/")), None)
            if brands:
                check(chrome_brand == f"{own_brand}/{major}",
                      "UA version vs client hints",
                      f"UA says Chrome {major} on {own_brand}, brands say {brands}")
            if on_brave:
                check(not any(b.startswith("Google Chrome/") for b in brands),
                      "Brave vs client hints",
                      f"brands name Google Chrome ({brands}) while navigator.brave says Brave; "
                      f"no real browser reports both")
            hint_os = {"Windows": "windows", "macOS": "mac", "Linux": "linux"}.get(
                ua_data.get("platform") or "")
            if hint_os:
                check(hint_os == ua_os or ua_os == "unknown", "UA vs client hints platform",
                      f"UA says {ua_os}, userAgentData.platform says {ua_data.get('platform')!r}")

        _check_display(fp, on_brave, check, warnings, not_checked_hints)
        if fp['mode'] == 'headless':
            next_steps.append('Use a visible browser (headless=False) if a person needs to take over.')
        if not voices or not voices.get('total'):
            not_checked_hints.append('speechSynthesis voices: the list did not load, so it was not compared')
        else:
            fp['speech_voices'] = voices
            if not on_brave and ('Google Chrome' in json.dumps((ua_data or {}).get('brands') or []) or (
                    ua_data is None and 'Chrome/' in ua and 'Edg/' not in ua and 'OPR/' not in ua)):
                check(voices.get('google', 0) > 0, 'speechSynthesis voices',
                      f"{voices['total']} voices and none from Google (light mode turns them off)", 'warning')

        local, profile = await asyncio.gather(
            _local_contexts(browser, BrowserState.current_fingerprint, page, on_brave, not_checked_hints),
            _profile_report(browser, fp.pop('site_host'), attached, not_checked_hints))
        for name in _probe.LOCAL:
            contexts[name] = local if 'error' in local else local.get(name)
        _compare_contexts(contexts, on_brave, critical, checked, not_checked_hints)
        fp['contexts'] = contexts
        fp['profile'] = profile
        if profile['kind'] == 'unknown':
            warnings.append('Attached browser: profile warmth and launch mode are unknown; no cold-profile claim was made.')
        elif profile['kind'] in ('temporary', 'privacy'):
            warnings.append(f"Cold {profile['kind']} profile: no prior history at launch. Score-based checks "
                            'such as reCAPTCHA v3 may score it lower.')
            next_steps.append('Use the intended warm persistent profile if its history is needed.')
        elif profile['kind'] == 'fallback':
            warnings.append('Fallback profile: the intended profile and its logins are not in use.')
            next_steps.append('Do not sign in on the fallback. Reopen the intended profile with profile_conflict="fail".')

        # The exit address against what the page says, from the pin's last geo_match lookup.
        pin = None
        if not (attached or BrowserState.current_privacy):
            try:
                pin = _srv._load_identity(BrowserState.current_instance_id)
            except Exception:
                not_checked_hints.append('Could not read the saved identity')
        geo = (pin or {}).get("geo") if isinstance(pin, dict) else None
        if geo and geo.get("timezone"):
            fp["exit_location"] = {k: geo.get(k) for k in ("country", "city", "timezone", "service")}
            check(fp.get("timezone") == geo["timezone"], "timezone vs exit address",
                  f"the page says {fp.get('timezone')!r}, the exit address was in "
                  f"{geo['timezone']!r} ({geo.get('city')}, {geo.get('country')})")
            region = _language_region(fp.get("languages") or "")
            if region and geo.get("country"):
                check(region == geo["country"], "language vs exit address",
                      f"the first language is for {region}, the exit address is in "
                      f"{geo['country']}", "warning")
            fp['exit_location']['looked_up_at'] = geo.get('looked_up_at')
            fp['exit_location']['source'] = 'Saved pin, not a live measurement of the current exit'
            if not region or not geo.get('country'):
                not_checked_hints.append('Language vs exit address: no region or country to compare')
        if BrowserState.current_proxy and (not geo or pin.get('proxy') != BrowserState.current_proxy):
            not_checked_hints.append('Current proxy location not measured: no matching saved lookup')
            next_steps.append('For a single pinned proxy, identity_pin(geo_match=True) looks up its place and updates the pin.')
        elif not geo:
            not_checked_hints.append('Exit location not measured: no saved location lookup')

        if not rtc or rtc.get("error"):
            not_checked_hints.append(f"WebRTC: {(rtc or {}).get('error') or 'the probe did not answer'}")
        else:
            addresses = [a for a in rtc.get("candidates") or [] if a]
            raw = [a for a in addresses if not a.endswith(".local")]
            fp["webrtc_candidates"] = {"total": len(addresses), "raw_addresses": len(raw)}
            if raw or rtc.get('complete'):
                check(not raw, 'WebRTC local addresses',
                      f'{len(raw)} ICE candidate(s) carry a raw address instead of a .local name', 'warning')
            if not rtc.get('complete'):
                not_checked_hints.append('WebRTC: candidate gathering did not finish; counts are partial')

        if critical:
            next_steps.append('Pause before login. Use request_human_help in a visible browser for manual verification.')
        return ok(json.dumps({
            'next': next_steps,
            'verdict': 'disagreements found' if critical else 'warnings only' if warnings else 'no findings in checked signals',
            'critical': critical,
            'warnings': warnings,
            'checked': checked,
            'not_checked': [
                *not_checked_hints,
                "TLS fingerprint: Chrome's own for Chrome, the browser's own otherwise. This server does not "
                'change it; the local proxy relay tunnels HTTPS bytes. A network peer would have to measure it.',
                'IP reputation', 'TCP/IP passive fingerprint', 'Behaviour over time',
                'WebRTC public address: no STUN server contacted',
            ],
            'fingerprint': fp,
            'elapsed_ms': round((time.monotonic() - started) * 1000, 1),
        }, indent=2, default=str))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def export_curl(
    request_id: Optional[str] = None,
    url_contains: Optional[str] = None,
    method: Optional[str] = None,
    include_cookies: bool = True,
    reveal_values: Union[bool, Literal["body"]] = False,
    allow_on_masked_page: bool = False,
) -> str:
    """Turn a captured browser request into a runnable curl AND an http_request call.

    After network_start() and the action you care about, get the command that reproduces a request outside
    the browser. Use the `http_request` form: anti-bot systems key on plain curl's TLS fingerprint and block
    a request that passed in the browser; http_request(impersonate="chrome") keeps Chrome's JA3. Credentials
    are hidden unless reveal_values=True (tool output lands in the transcript); the http_request form still
    replays the session, since it takes the cookies from the browser.

    Args:
        request_id: id from network_get(). Omit to search by url_contains.
        url_contains: pick the most recent captured request whose URL contains this substring.
        method: also require this HTTP method (e.g. "POST") when searching.
        include_cookies: attach the browser's current cookies for that URL; off gives a shareable command with
            no session in it.
        reveal_values: real cookie and credential values in the output, so the curl string runs as shown.
            "body" shows the request body's values under a secret-named parent; headers, cookies, URL secrets
            and body values whose own key is secret-named stay hidden.

    Returns the matched request, a `curl` string, and an `http_request` call.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        body_mode = reveal_mode(reveal_values) == "body"
    except ValueError as exc:
        return err(f"export_curl: {exc}; nothing was built")
    # From here on reveal_values means "everything": "body" only changes the body's masking.
    reveal_values = reveal_values is True
    try:
        index = BrowserState.network_index or {}
        if not index:
            return err(
                "no captured requests — call network_start() first, then trigger "
                "the action you want to reproduce, then retry."
            )
        entry = None
        if request_id:
            entry = index.get(str(request_id))
            if entry is None:
                return err(f"request_id {request_id!r} not found among "
                           f"{len(index)} captured requests")
        else:
            if not url_contains:
                return err("pass request_id= or url_contains= to pick a request")
            matches = [
                e for e in index.values()
                if url_contains in (e.get("url") or "")
                and (method is None
                     or (e.get("method") or "").upper() == method.upper())
            ]
            if not matches:
                shown = method.upper() + " " if method else ""
                return err(f"no captured request matching {shown}{url_contains!r} "
                           f"(searched {len(index)})")
            entry = matches[-1]  # most recent wins

        target_url = entry.get("url") or ""
        http_method = (entry.get("method") or "GET").upper()
        headers = {
            k: v for k, v in (entry.get("request_headers") or {}).items()
            if k.lower() not in _CURL_SKIP_HEADERS and not k.startswith(":")
        }
        body = entry.get("request_body")

        cookie_header = None
        for header_name in list(headers):
            if header_name.lower() == "cookie":
                cookie_header = headers.pop(header_name)
                break
        cookie_status = "disabled" if not include_cookies else "captured_header"
        cookie_error = None
        if include_cookies and not cookie_header:
            # The captured headers often omit Cookie (Chrome attaches it later),
            # so ask Chrome for exactly the cookies applicable to this URL.
            # Filtering Storage.getCookies ourselves is unsafe: suffix matching
            # can leak an example.com cookie to notexample.com, and path/secure/
            # partition rules are easy to reproduce incorrectly.
            try:
                tab = BrowserState.active_tab()
                from nodriver.cdp import network as cdp_network
                jar = await tab.send(cdp_network.get_cookies(urls=[target_url]))
                pairs = [f"{c.name}={c.value}" for c in (jar or [])]
                if pairs:
                    cookie_header = "; ".join(pairs)
                    cookie_status = "live_url_jar"
                else:
                    cookie_status = "live_url_jar_empty"
            except Exception as e:
                cookie_status = "error"
                cookie_error = f"{type(e).__name__}: {e}"
        if not include_cookies:
            cookie_header = None

        shown_url = target_url if reveal_values else mask_url(target_url)
        shown_headers = headers if reveal_values else mask_headers(headers)
        shown_body = body if reveal_values else mask_body(body, own_keys_only=body_mode)
        shown_cookie = cookie_header
        if cookie_header and not reveal_values:
            shown_cookie = masked_value(cookie_header)

        parts = ["curl", "-X", http_method, _shq(shown_url)]
        for key, value in shown_headers.items():
            parts += ["-H", _shq(f"{key}: {value}")]
        if shown_cookie:
            parts += ["-H", _shq(f"Cookie: {shown_cookie}")]
        if shown_body:
            parts += ["--data-raw", _shq(shown_body)]
        parts += ["--compressed"]

        replay_headers = dict(shown_headers)
        if cookie_header and reveal_values:
            replay_headers["Cookie"] = cookie_header
        # With cookies hidden the browser supplies them. Otherwise they are in the headers
        # or were declined, and http_request's default would add the session regardless.
        browser_cookies = include_cookies and not reveal_values
        http_call = (
            "http_request(\n"
            f"  url={shown_url!r},\n"
            f"  method={http_method!r},\n"
            f"  headers={json.dumps(replay_headers)},\n"
            + (f"  data={shown_body!r},\n" if shown_body else "")
            + f"  use_browser_cookies={browser_cookies},\n"
            + "  impersonate='chrome',\n)"
        )
        hidden = [k for k, v in shown_headers.items() if v != headers.get(k)]
        if cookie_header and not reveal_values:
            hidden.append("Cookie")
        if shown_body != body:
            hidden.append("(body fields)")
        if shown_url != target_url:
            hidden.append("(query parameters)")

        return ok(json.dumps({
            **({"reveal_values": "body", "reveal_note": BODY_REVEAL_NOTE} if body_mode else {}),
            "request_id": entry.get("request_id"),
            "url": shown_url,
            "method": http_method,
            "status": entry.get("status"),
            "header_count": len(headers),
            "has_body": bool(body),
            "cookies_attached": bool(cookie_header),
            "cookie_status": cookie_status,
            **({"cookie_error": cookie_error} if cookie_error else {}),
            "curl": " ".join(parts),
            "http_request": http_call,
            **({"values_hidden": hidden,
                "hidden_note": ("These read *** here, so the curl string does not run as shown. "
                                "http_request takes the session cookies from the browser; "
                                "reveal_values=True returns every real value.")}
               if hidden else {}),
            "note": (
                "Prefer the http_request form: plain curl carries a curl TLS "
                "fingerprint, which anti-bot systems flag even when every header "
                "matches. impersonate='chrome' replays it with a real Chrome JA3."
            ),
        }, indent=2, default=str))
    except Exception as e:
        return err(str(e))
