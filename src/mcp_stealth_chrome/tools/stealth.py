"""Identity and session tools: fingerprint_rotate, identity_pin and identity_show, human-like
click and typing, storage_state_save and storage_state_load, solve_captcha and verify_cf.

Moved out of server.py. _apply_storage_state stays there because launch paths and the
os-cursor solver share it; code here reaches shared helpers as _srv.<name> at call time.
"""
from __future__ import annotations

import json
import sys
import os
import time
from typing import Literal, Optional

from .. import geo_match as _geo
from .. import server as _srv
from .._app import mcp
from ..captcha import CapSolverError, solve as capsolver_solve
from ..helpers import confined_output_path, err, ok, ts_filename
from ..state import STORAGE_STATE_DIR, BrowserState, ensure_dirs


# ══════════════════════════════════════════════════════════════════════════
# 19. DIFFERENTIATORS (vs vibheksoni/patchright-mcp-lite/puppeteer-real)
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def storage_state_save(filename: Optional[str] = None, allow_on_masked_page: bool = False) -> str:
    """Save cookies + localStorage of current origin to JSON.

    DIFFERENTIATOR: Per research, session-reuse is THE most reliable way to
    bypass Cloudflare Turnstile — it never triggers if session valid.
    Login manually once → save state → reuse forever until expiry.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        if not BrowserState.browser:
            return err("browser not running")
        ensure_dirs()
        fname = filename or ts_filename("state", "json")
        path = confined_output_path(STORAGE_STATE_DIR, fname, make_parents=True)
        tab = BrowserState.active_tab()
        cookies = await BrowserState.browser.cookies.get_all()
        origins = {}
        storage_note = ""
        try:
            snapshot = await _srv.evaluate_isolated(tab, """(() => {
                if (!['http:', 'https:'].includes(location.protocol)) return null;
                return [location.origin, Object.fromEntries(Object.entries(localStorage))];
            })()""", allow_page_world=False)
            if snapshot is None:
                storage_note = "; localStorage NOT saved: this page has no web origin"
            else:
                origin, values = snapshot
                origins[origin] = values
        except Exception as exc:
            storage_note = f"; localStorage NOT saved: {exc}"
        state = {
            "cookies": [{
                "name": c.name, "value": c.value, "domain": c.domain,
                "path": c.path, "expires": c.expires,
                "secure": c.secure, "http_only": c.http_only,
            } for c in cookies],
            "origins": origins,
            "saved_at": time.time(),
        }
        # Real cookies and localStorage: the same credentials cookie_export protects.
        _srv._write_private(path, json.dumps(state, indent=2, default=str))
        return ok(f"saved {len(state['cookies'])} cookies to {path}{storage_note}")
    except Exception as e:
        return err(str(e))


def _storage_tab():
    """The page storage_state_load navigates to each origin and writes localStorage in.

    The first tab when the server opened it, as always (so a browser whose tabs are all the
    server's is unchanged); else the active tab if tools may act on it (a person's tab picked with
    tab_select); else the first tab the server opened; else None. Never a person's tab the agent
    did not pick, and never an adopted one the agent is not on.
    """
    BrowserState.own_untracked()
    tabs, owned = BrowserState.tabs, BrowserState.owned_targets
    if tabs and BrowserState.tab_key(tabs[0]) in owned:
        return tabs[0]
    index = BrowserState.active_tab_index
    if 0 <= index < len(tabs) and BrowserState.acts_on(tabs[index]):
        return tabs[index]
    return next((t for t in tabs if BrowserState.tab_key(t) in owned), None)


@mcp.tool()
async def storage_state_load(file_path: str) -> str:
    """Load cookies + localStorage from a saved JSON file.

    Call BEFORE navigating to protected site so session is ready.
    """
    try:
        if not BrowserState.browser:
            return err("browser not running — launch first")
        tab = _storage_tab()
        if tab is None:
            return err("storage_state_load: nothing was loaded. It navigates a tab to each saved origin, "
                       "and no tab here was opened by this server (they are a person's). tab_new opens "
                       "one of the agent's own; tab_select adopts one of theirs on purpose.")
        report = await _srv._apply_storage_state(BrowserState.browser, file_path, tab=tab)
        line = (f"storage state from {file_path}: {report['cookies_set']} cookies set, "
                f"{report['origins_set']} origins restored")
        if report["cookies_failed"] or report["origins_failed"]:
            line += (f"; NOT applied: {report['cookies_failed']} cookies, "
                     f"{report['origins_failed']} origins ({report['first_error']})")
        return ok(line)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def solve_captcha(
    kind: Literal["turnstile", "recaptcha_v2", "recaptcha_v3", "hcaptcha"],
    website_url: str,
    website_key: str,
    api_key: Optional[str] = None,
    inject_selector: Optional[str] = None,
    action: Optional[str] = None,
) -> str:
    """Solve a CAPTCHA via CapSolver HTTP API.

    kind: turnstile | recaptcha_v2 | recaptcha_v3 | hcaptcha
    Needs CAPSOLVER_KEY env var (or pass api_key). Returns solved token.
    If inject_selector given, also injects token into that form field
    (e.g. input[name='cf-turnstile-response']).
    """
    type_map = {
        "turnstile": "AntiTurnstileTaskProxyLess",
        "recaptcha_v2": "ReCaptchaV2TaskProxyLess",
        "recaptcha_v3": "ReCaptchaV3TaskProxyLess",
        "hcaptcha": "HCaptchaTaskProxyLess",
    }
    meta = {"action": action} if action else None
    try:
        token = await capsolver_solve(
            task_type=type_map[kind],
            website_url=website_url,
            website_key=website_key,
            api_key=api_key,
            metadata=meta,
        )
    except CapSolverError as e:
        return err(f"CapSolver: {e}")
    if not inject_selector:
        return ok(f"token: {token}")
    # A caller that asked for injection goes on to submit the form, so a token that never
    # reached it has to read as a failure. The token is kept: it was paid for.
    why_not = f"no element matches {inject_selector!r}"
    injected = False
    if not BrowserState.is_up():
        why_not = "no browser running"
    else:
        try:
            tab = BrowserState.active_tab()
            raw = await tab.evaluate(
                f'(() => {{ var el = document.querySelector({json.dumps(inject_selector)}); '
                f'if (el) {{ el.value = {json.dumps(token)}; '
                f'el.dispatchEvent(new Event("input",{{bubbles:true}})); '
                f'el.dispatchEvent(new Event("change",{{bubbles:true}})); return true; }} return false; }})()',
                return_by_value=True,
            )
            injected = (raw.value if hasattr(raw, "value") else raw) is True
        except Exception as exc:
            why_not = _srv._exc_text(exc)
    if injected:
        return ok(f"token: {token}\ninjected: true ({inject_selector})")
    return err(f"token: {token}\ninjected: false ({why_not})")


@mcp.tool()
async def verify_cf(template_image: Optional[str] = None) -> str:
    """Use nodriver's built-in Cloudflare challenge verification.

    Uses OpenCV template matching to find the Turnstile checkbox on a screenshot
    and click it. template_image is a path to a cropped image of the checkbox;
    without it, the bundled English default is used.

    Reports what the page shows after the click, and errors when no checkbox matched.
    Clicks go through CDP. A full-page "Just a moment..." challenge did not pass that way
    in our tests: use solve_turnstile_oscursor, or storage_state_load / solve_captcha.
    """
    try:
        tab = BrowserState.active_tab()
        clicked, what = await _srv._cf_template_click(tab, template_image)
        if not clicked:
            return err(f"verify_cf: nothing clicked, {what}")
        return ok(f"verify_cf: {what}; {await _srv._cf_after_click(tab)}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def identity_pin(
    instance_id: Optional[str] = None,
    fingerprint: Optional[dict] = None,
    proxy: Optional[str] = None,
    geo_match: bool = False,
    browser: Optional[str] = None,
) -> str:
    """Persist a stable identity + proxy for one browser instance, one per account.

    Future browser_launch/spawn_browser calls for that instance apply the pin
    automatically; a browser already running keeps its identity until it is launched
    again. Omitted fields preserve an existing pin. Fields never set follow the real
    browser, so pinning only a proxy leaves the identity as it is.

    fingerprint fields: user_agent, platform, timezone (IANA, "Asia/Jakarta"),
    accept_language ("id-ID,id,en-US,en"), geolocation ("lat,lon" or "lat,lon,accuracy_m";
    what navigator.geolocation answers once the person allows a site to ask, no
    permission is given), webrtc (Chrome's policy: "disable_non_proxied_udp" sends WebRTC
    only through the proxy, also "default", "default_public_interface_only",
    "default_public_and_private_interfaces"), dnt ("1" sends Do Not Track, "0" does not),
    screen ("1512x982", headless only: a visible browser shows the real display). The
    language, webrtc and dnt are written into the profile at launch, so pages and their
    workers read the same values.

    geo_match=True: looks up where the pin's proxy leaves the internet with one HTTPS
    request to ipinfo.io sent through that proxy (no proxy: this machine's own address),
    then pins the timezone, language and geolocation of that place, and webrtc
    "disable_non_proxied_udp" when there is a proxy. Fields passed in fingerprint win.
    A lookup that fails changes nothing. A rotating proxy (a|b, {session}) has no single
    exit and is refused; run it again after changing the proxy.

    browser: "chrome" or "brave", the browser browser_launch and spawn_browser use for this
    instance when their browser is left out (one passed there wins, and the result says so).
    Each keeps its own profile folder, so moving an account to the other browser starts it
    without that account's logins. "" removes it (Chrome again).
    """
    try:
        iid = instance_id or BrowserState.current_instance_id
        foreign = BrowserState.foreign_instance(iid)
        if foreign:
            return err(foreign)
        ensure_dirs()
        existing = _srv._load_identity(iid) or {}
        pinned_browser = existing.get("browser")
        if browser is not None:
            choice = browser.strip().lower()
            if choice and choice not in _srv.PIN_BROWSERS:
                return err(f"browser must be one of {', '.join(_srv.PIN_BROWSERS)} or \"\" to remove it, "
                           f"not {browser!r}; nothing was changed")
            pinned_browser = choice or None
        pinned_fingerprint = dict(existing.get("fingerprint") or {})
        explicit = _srv._normalize_fingerprint(fingerprint) if fingerprint is not None else {}
        pinned_fingerprint.update(explicit)
        pinned_proxy = proxy if proxy is not None else existing.get("proxy")
        geo = existing.get("geo")
        notes: list[str] = []
        if geo and proxy is not None and proxy != existing.get("proxy") and not geo_match:
            geo = None
            notes.append("the proxy changed, so the earlier location lookup no longer describes it; "
                         "its timezone, language and geolocation stay pinned until geo_match=True "
                         "runs again")
        report_geo = None
        if geo_match:
            why = _geo.single_exit(pinned_proxy)
            if why:
                return err(f"geo_match: {why}; nothing was changed. Pin one endpoint and run it again")
            try:
                geo = await _geo.lookup(pinned_proxy)
            except _geo.GeoLookupFailed as e:
                return err(f"geo_match: where the exit address is could not be told ({e}); the pin "
                           f"was not changed and no location was guessed")
            fields, geo_notes = _geo.fields_from(geo)
            applied = {k: v for k, v in fields.items() if k not in explicit}
            if pinned_proxy and "webrtc" not in explicit:
                applied["webrtc"] = "disable_non_proxied_udp"
            pinned_fingerprint.update(applied)
            notes += geo_notes
            if not pinned_proxy:
                notes.append("no proxy is pinned, so this is this machine's own address")
            report_geo = {
                "service": _geo.SERVICE,
                "sent_through": "the pinned proxy" if pinned_proxy else "this machine's own connection",
                "exit": {k: geo[k] for k in ("ip", "country", "region", "city", "timezone")},
                "set": applied,
            }
        payload = {
            "instance_id": iid,
            "fingerprint": pinned_fingerprint,
            "proxy": pinned_proxy,
            "updated_at": int(time.time()),
        }
        if geo:
            payload["geo"] = geo
        if pinned_browser:
            payload["browser"] = pinned_browser
        if browser is not None and pinned_browser != existing.get("browser"):
            notes.append(f"browser {pinned_browser or 'chrome'} has its own profile folder: this "
                         f"account's logins from {existing.get('browser') or 'chrome'} are not there")
        path = _srv._identity_path(iid)
        tmp = path.with_suffix(f".json.{os.getpid()}.tmp")
        # Private before the first byte: a pin can hold a proxy URL with credentials.
        _srv._write_private(tmp, json.dumps(payload, indent=2) + "\n")
        os.replace(tmp, path)
        report = _srv._identity_for_report(payload)
        if report_geo:
            report["geo_match"] = report_geo
        if notes:
            report["notes"] = notes
        return ok(json.dumps(report, indent=2))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def identity_show(instance_id: Optional[str] = None, reveal_values: bool = False,
                        all_instances: bool = False) -> str:
    """Show the persisted identity pin for an instance (the current one when instance_id is left
    out). Proxy userinfo reads as *** unless reveal_values=True.

    all_instances=True lists every pin instead, one entry per account: instance_id, browser,
    proxy, the pinned fields, where geo_match found the exit, when it was pinned, and whether
    that instance is running in this session. A pin that cannot be read is listed with why.
    Instances of another MCP session are counted, not shown."""
    try:
        if all_instances:
            if instance_id is not None:
                return err("pass instance_id or all_instances=True, not both")
            return ok(json.dumps(_all_pins(reveal_values), indent=2))
        iid = instance_id or BrowserState.current_instance_id
        foreign = BrowserState.foreign_instance(iid)
        if foreign:
            return err(foreign)
        identity = _srv._load_identity(iid)
        if identity is None:
            others = [p["instance_id"] for p in _all_pins(False)["pins"]]
            hint = (f"; pinned: {', '.join(others)} (identity_show(all_instances=True) lists them)"
                    if others else "")
            return err(f"no pinned identity for instance {iid!r}{hint}")
        return ok(json.dumps(_srv._identity_for_report(identity, reveal_values), indent=2))
    except Exception as e:
        return err(str(e))


def _all_pins(reveal: bool) -> dict:
    """Every identity pin this session may see, read-only: a file that cannot be read is listed
    with the reason, never skipped, so an empty list means there is no pin."""
    pins: list[dict] = []
    hidden = 0
    root = _srv.IDENTITIES_DIR
    paths = sorted(root.glob("*.json")) if root.is_dir() else []
    running = {iid for iid, snap in BrowserState.instances.items() if snap.is_running()}
    if BrowserState.is_up():
        running.add(BrowserState.current_instance_id)
    for path in paths:
        iid = path.stem
        try:
            _srv._validate_instance_id(iid)
        except ValueError:
            continue  # not a name identity_pin writes
        if BrowserState.foreign_instance(iid):
            hidden += 1
            continue
        try:
            identity = _srv._load_identity(iid)
        except Exception as e:
            pins.append({"instance_id": iid, "unreadable": str(e)})
            continue
        if identity is None:
            continue
        shown = _srv._identity_for_report(identity, reveal)
        entry = {
            "instance_id": iid,
            "browser": identity.get("browser") or "chrome",
            "proxy": shown.get("proxy"),
            "fingerprint": shown.get("fingerprint") or {},
            "updated_at": identity.get("updated_at"),
            "running_here": iid in running,
        }
        geo = identity.get("geo")
        if isinstance(geo, dict):
            entry["exit"] = {k: geo.get(k) for k in ("ip", "country", "city", "timezone")}
        pins.append(entry)
    out: dict = {"count": len(pins), "pins": pins, "folder": str(root)}
    if hidden:
        out["other_sessions"] = f"{hidden} pin(s) of instances another MCP session holds are not shown"
    return out


def _claimed_os(user_agent: Optional[str], platform: Optional[str]) -> Optional[str]:
    """The operating system a UA or navigator.platform claims, or None when it claims none."""
    text = f"{user_agent or ''} {platform or ''}"
    if "Windows" in text or (platform or "").startswith("Win"):
        return "windows"
    if "Mac" in text:
        return "macos"
    if "Android" in text:
        return "android"
    if "iPhone" in text or "iPad" in text:
        return "ios"
    if "Linux" in text or "X11" in text or "CrOS" in text:
        return "linux"
    return None


def _real_os() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def _os_mismatch_note(user_agent: Optional[str], platform: Optional[str]) -> str:
    """Words for an identity that claims another OS than the machine Chrome runs on.

    Only the strings change. WebGL still names the real GPU, and fonts, screen and audio stay
    this machine's: measured, a Windows UA on a Mac read "ANGLE Metal Renderer: Apple M4 Pro"
    beside platform "Win32", a pair no real computer shows, and the tool said only "applied".
    """
    claimed = _claimed_os(user_agent, platform)
    real = _real_os()
    if claimed is None or claimed == real:
        return ""
    return (f". WARNING: this tab now claims {claimed} while Chrome runs on {real}: only the "
            f"user agent, client hints and navigator.platform changed. WebGL still names this "
            f"machine's GPU, and fonts, screen and audio are still {real}'s, so a site that "
            f"compares them sees a combination no real computer has. fingerprint_audit lists "
            f"what disagrees. An identity of the machine's own OS does not have this problem")


@mcp.tool()
async def fingerprint_rotate(
    user_agent: Optional[str] = None,
    accept_language: Optional[str] = None,
    platform: Optional[str] = None,
    timezone: Optional[str] = None,
) -> str:
    """Override fingerprint vectors for active tab: user_agent, accept_language,
    platform (Win32/MacIntel/Linux x86_64), timezone (Asia/Jakarta, etc).
    Applied via CDP. Persists until next tab creation. Client hints
    (navigator.userAgentData) are derived from the UA so they agree with it, and a UA
    without a platform gets the matching navigator.platform. Only these strings change:
    an OS other than the machine's leaves its GPU, fonts and screen visible, and the result
    warns when that happens.
    """
    if not any((user_agent, accept_language, platform, timezone)):
        return err("fingerprint_rotate: pass at least one of user_agent, accept_language, "
                   "platform, timezone; nothing was changed")
    try:
        tab = BrowserState.active_tab()
        await _srv._apply_fingerprint_to_tab(tab, {
            "user_agent": user_agent or "",
            "accept_language": accept_language or "",
            "platform": platform or "",
            "timezone": timezone or "",
        })
        if timezone:
            seen = await _srv._eval_checked(tab, "Intl.DateTimeFormat().resolvedOptions().timeZone")
            if seen != timezone:
                return err(f"timezone {timezone!r} was not applied; the page reads {seen!r}")
        language_note = (
            ". The page reads the new language, but its workers keep the profile's own, which a "
            "page can compare: for one language everywhere pin it (identity_pin(fingerprint="
            "{'accept_language': ...})) and launch again, which writes it into the profile"
        ) if accept_language else ""
        timezone_note = (
            ". Cross-site frames keep the zone the browser started with: for one zone everywhere "
            "pin it (identity_pin(fingerprint={'timezone': ...})) and launch again"
        ) if timezone else ""
        return ok("fingerprint overrides applied" + _os_mismatch_note(user_agent, platform)
                  + language_note + timezone_note)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def humanize_type(text: str, mean_delay: float = 0.12) -> str:
    """Type with Gaussian-distributed keystroke delays. See type_text."""
    return await _srv.type_text(text=text, humanize=True, mean_delay=mean_delay)
