"""Cookies, localStorage, sessionStorage, IndexedDB and the HTTP cache.

Moved out of server.py unchanged. Cookie values are credentials: every reader hides them
unless reveal_values=True, and files holding them are written mode 600.
"""
from __future__ import annotations

import contextlib
import json
import math
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Optional

from .._app import mcp
from ..helpers import confined_output_path, err, get_url, mask_url, ok, ts_filename
from .. import server as _srv
from ..state import STORAGE_STATE_DIR, BrowserState, ensure_dirs


# ══════════════════════════════════════════════════════════════════════════
# 8. COOKIES
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def cookie_list(url: Optional[str] = None, reveal_values: bool = False, allow_on_masked_page: bool = False) -> str:
    """List cookies, values hidden by default ("***" plus value_length): a session cookie is a credential.

    url: only cookies for this host or URL. reveal_values: real values, only when needed (cookie_export and
    http_request do not need it). allow_on_masked_page: refused for masked pages unless True.

    More: tool_help("cookie_list")
    """
    try:
        if not BrowserState.browser:
            return err(BrowserState.not_running())
        cookies = await BrowserState.browser.cookies.get_all()
        if url:
            cookies = [c for c in cookies if _cookie_domain_match(c.domain, url)]
        data = [{**_cookie_value_fields(c.value, reveal_values), "name": c.name,
                 "domain": c.domain, "path": c.path, "expires": c.expires,
                 "http_only": c.http_only, "secure": c.secure} for c in cookies]
        return ok(json.dumps(data, indent=2, default=str))
    except Exception as e:
        return err(str(e))


def _cookie_value_fields(value: Any, reveal: bool) -> dict[str, Any]:
    """The value itself, or only the fact of it."""
    if reveal:
        return {"value": value}
    return {"value": "***", "value_masked": True, "value_length": len(str(value or ""))}


def _cookie_domain_match(cookie_domain: Optional[str], url_or_host: str) -> bool:
    """Match a cookie domain against a host or URL without substring matches."""
    from urllib.parse import urlparse
    host = (urlparse(url_or_host).hostname or url_or_host).lower().strip().strip(".")
    cd = (cookie_domain or "").lower().strip().lstrip(".")
    if not cd or not host:
        return False
    return host == cd or host.endswith("." + cd)


def _cookie_hosts(url_or_host: str) -> tuple[str, str]:
    from urllib.parse import urlparse
    parsed = urlparse(url_or_host if "://" in url_or_host else "//" + url_or_host)
    host = (parsed.hostname or "").lower().strip().strip(".")
    return host, ".".join(host.split(".")[1:]) if host.count(".") else ""

def _cookie_site_match(cookie_domain: Optional[str], target_host: str) -> bool:
    cd = (cookie_domain or "").lower().strip().lstrip(".").strip(".")
    host = (target_host or "").lower().strip().lstrip(".").strip(".")
    if not cd or not host or cd in {"com", "net", "org", "co", "uk"}:
        return False
    return cd == host or cd.endswith("." + host) or host.endswith("." + cd)


def _urls_arg(url: Optional[str | list[str]]) -> list[str]:
    if isinstance(url, list):
        return [str(v).strip() for v in url if str(v).strip()]
    return [v.strip() for v in (url or "").split(",") if v.strip()]


def _active_tab_url() -> Optional[str]:
    try:
        index = BrowserState.active_tab_index
        if not BrowserState.browser or not 0 <= index < len(BrowserState.tabs):
            return None
        return getattr(BrowserState.tabs[index], "url", "") or None
    except Exception:
        return None


def _cookie_path_match(cookie_path: str, request_path: str) -> bool:
    path = cookie_path or "/"
    request = request_path or "/"
    return request == path or request.startswith(path.rstrip("/") + "/") or (path == "/" and request.startswith("/"))


async def _cookies_for_page(tab: Any, url: str) -> list[Any]:
    """Ask Chrome for cookies sent to URL, augmenting partitioned cookies if needed."""
    from urllib.parse import urlparse
    from nodriver.cdp import network as cdp_network, storage as cdp_storage
    result = list(await tab.send(cdp_network.get_cookies(urls=[url])) or [])
    stored = list(await tab.send(cdp_storage.get_cookies()) or [])
    parsed = urlparse(url)
    origin_host = (parsed.hostname or "").lower()
    request_path = parsed.path or "/"
    existing = {(c.name, c.domain, c.path, str(getattr(c, "partition_key", None))) for c in result}
    for cookie in stored:
        partition = getattr(cookie, "partition_key", None)
        top_level = getattr(partition, "top_level_site", "").lower() if partition else ""
        if not partition or top_level not in {origin_host, f"{parsed.scheme}://{origin_host}"}:
            continue
        key = (cookie.name, cookie.domain, cookie.path, str(partition))
        if key in existing:
            continue
        domain = (cookie.domain or "").lstrip(".").lower()
        if (origin_host == domain or origin_host.endswith("." + domain)) and _cookie_path_match(cookie.path, request_path):
            if not cookie.secure or parsed.scheme == "https" or origin_host in {"localhost", "127.0.0.1", "::1"}:
                result.append(cookie)
                existing.add(key)
    return result


def _active_tab_host() -> Optional[str]:
    """Best-effort hostname of the active tab — used as default cookie domain
    when raw_text doesn't include one."""
    try:
        index = BrowserState.active_tab_index
        if not BrowserState.browser or not 0 <= index < len(BrowserState.tabs):
            return None
        url = getattr(BrowserState.tabs[index], "url", "")
        if not url:
            return None
        from urllib.parse import urlparse
        host = urlparse(url).hostname
        return f".{host}" if host and "." in host else host
    except Exception:
        return None


def _parse_cookie_text(text: str, default_domain: Optional[str]) -> list[dict]:
    """Auto-detect cookie text format and return list of cookie dicts.

    Handles:
      - JSON array: [{...}]
      - JSON object with cookies key: {"cookies": [...]} (storage_state)
      - Header string: "a=1; b=2" or "Cookie: a=1; b=2"
      - curl --cookie value (same as header)
      - Netscape cookies.txt (tab-separated, 7 columns)
    """
    text = text.strip()
    if not text:
        return []
    # 1. JSON
    if text.startswith("[") or text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "cookies" in data:
                data = data["cookies"]
            if isinstance(data, list):
                return [c for c in data if isinstance(c, dict)]
        except Exception:
            pass  # fall through to text parsing
    # 2. Netscape cookies.txt — tab-separated. The "#HttpOnly_" prefix is a real
    #    flag (curl/wget emit it), NOT a comment; every other "#" line is a comment.
    parsed_lines: list[tuple[str, bool]] = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith("#HttpOnly_"):
            parsed_lines.append((s[len("#HttpOnly_"):], True))
        elif s.startswith("#"):
            continue
        else:
            parsed_lines.append((s, False))
    if parsed_lines and "\t" in parsed_lines[0][0]:
        out: list[dict] = []
        for ln, http_only in parsed_lines:
            parts = ln.split("\t")
            if len(parts) < 7:
                continue
            domain, include_subdomains, path, secure, expires, name, value = parts[:7]
            exp = int(expires) if expires.strip().isdigit() else expires.strip()
            out.append({
                "name": name, "value": value, "domain": domain, "path": path,
                "secure": secure.lower() == "true", "httpOnly": http_only,
                "expirationDate": exp, "expires": exp,
                "hostOnly": include_subdomains.upper() != "TRUE", "session": exp in ("", 0),
            })
        if out:
            return out
    # 3. Header / curl format: "name=val; name=val2" (optional "Cookie:" prefix)
    s = text
    if ":" in s.split(";", 1)[0]:
        # "Cookie: a=1; b=2" → strip header name
        head, rest = s.split(":", 1)
        if head.strip().lower() in ("cookie", "set-cookie"):
            s = rest
    out = []
    for pair in s.split(";"):
        pair = pair.strip()
        if not pair or "=" not in pair:
            continue
        name, _, value = pair.partition("=")
        name = name.strip()
        value = value.strip().strip('"')
        if not name:
            continue
        c: dict = {"name": name, "value": value}
        if default_domain:
            c["domain"] = default_domain
        out.append(c)
    return out


@mcp.tool()
async def cookie_set(name: str, value: str, domain: str, path: str = "/",
                     secure: bool = False, http_only: bool = False) -> str:
    """Set a cookie on the browser. domain: a bare host (example.com), with a leading dot for its subdomains too."""
    try:
        if not BrowserState.browser:
            return err(BrowserState.not_running())
        if not name:
            return err("cookie_set: name must not be empty")
        # Chrome takes "http://host" and stores the cookie for the domain "http".
        if "/" in domain or (":" in domain and not domain.startswith("[")):
            return err(f"cookie_set: domain is a bare host such as example.com, without a scheme, port or path; "
                       f"got {mask_url(domain)!r}. Nothing was set")
        from nodriver.cdp import network as cdp_network
        tab = BrowserState.active_tab()
        accepted = await tab.send(cdp_network.set_cookie(
            name=name, value=value, domain=domain, path=path,
            secure=secure, http_only=http_only,
        ))
        if accepted is False:
            return err(f"the browser refused cookie {name} on {domain}")
        return ok(f"cookie {name} set on {domain}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def cookie_delete(name: str, domain: Optional[str] = None) -> str:
    """Delete cookies by name, then read back to prove they are gone.

    domain: only this domain, with or without a leading dot. Omit it to delete what
    applies to the active tab's host, including its parent domains.
    """
    try:
        if not BrowserState.browser:
            return err(BrowserState.not_running())
        from nodriver.cdp import network as cdp_network
        from urllib.parse import urlsplit
        tab = BrowserState.active_tab()
        host = ""
        if not domain:
            host = (urlsplit(await get_url(tab, strict=True)).hostname or "").lower()
            if not host:
                return err("cookie_delete: the active tab has no host; pass domain=")

        def applies(cookie_domain: str) -> bool:
            bare = (cookie_domain or "").lstrip(".").lower()
            if domain:
                return bare == domain.lstrip(".").lower()
            return host == bare or host.endswith("." + bare)

        async def matching() -> list:
            found = await BrowserState.browser.cookies.get_all()
            return [c for c in found if c.name == name and applies(c.domain)]

        targets = await matching()
        if not targets:
            return err(f"no cookie named {name} on {domain or host}; nothing was deleted")
        for cookie in targets:
            # Network.deleteCookies matches the exact stored domain, path and partition, and
            # answers success whether or not anything matched.
            kwargs = {"name": name, "domain": cookie.domain, "path": cookie.path}
            partition = getattr(cookie, "partition_key", None)
            if partition is not None:
                kwargs["partition_key"] = partition
            await tab.send(cdp_network.delete_cookies(**kwargs))
        left = await matching()
        if left:
            where = ", ".join(sorted({f"{c.domain}{c.path}" for c in left}))
            return err(f"cookie {name} is still present on {where} after the delete")
        where = ", ".join(sorted({c.domain for c in targets}))
        return ok(f"cookie {name} deleted from {where} ({len(targets)})")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def cookie_import(
    cookies: Optional[list[dict]] = None,
    file_path: Optional[str] = None,
    raw_text: Optional[str] = None,
    default_domain: Optional[str] = None,
    clear_first: bool = False,
) -> str:
    """Import cookies from one of: cookies (array of dicts), file_path (JSON array or storage_state), raw_text
    (JSON, "a=1; b=2" or Cookie: header, Netscape cookies.txt, curl -b).

    default_domain: for header or Netscape forms, which lack a domain (else the current tab's host).
    clear_first: wipe all cookies first (default False).
    Cookie fields: name, value, domain, path, expires, secure, httpOnly, sameSite. For localStorage too use
    storage_state_load.

    More: tool_help("cookie_import")
    """
    try:
        if not BrowserState.browser:
            return err(BrowserState.not_running())
        if cookies is None and not file_path and not raw_text:
            return err("pass cookies=[...], file_path='...', or raw_text='...'")
        cookies, problem = _cookie_input(cookies, file_path, raw_text, default_domain)
        if problem:
            return err(problem)
        from nodriver.cdp import network as cdp_network
        tab = BrowserState.active_tab()
        cookies, expiry_note = _split_expired(cookies)
        params, skipped, partition_skipped = _cookie_params(cookies)
        if not params:
            return err(f"no valid cookies (skipped {skipped} entries){expiry_note}"
                       + ("; nothing was cleared" if clear_first else ""))
        # Only now: malformed input must not cost the caller every login in the browser.
        if clear_first:
            await tab.send(cdp_network.clear_browser_cookies())
        await tab.send(cdp_network.set_cookies(cookies=params))
        return await _cookie_import_report(tab, params, clear_first=clear_first, skipped=skipped,
                                           partition_skipped=partition_skipped, note=expiry_note)
    except Exception as e:
        return err(str(e))


def _cookie_input(cookies: Any, file_path: Optional[str], raw_text: Optional[str],
                  default_domain: Optional[str]) -> tuple[Any, str]:
    """(the cookie list cookie_import was given in any of its three forms, "") or (None, why not)."""
    # raw_text → cookies list (auto-detect)
    if raw_text and not cookies and not file_path:
        cookies = _parse_cookie_text(raw_text, default_domain or _active_tab_host())
        if not cookies:
            return None, "could not parse raw_text — got 0 cookies"
    if file_path:
        raw = Path(file_path).read_text(encoding="utf-8")
        parsed = json.loads(raw)
        # Accept either [...] or {"cookies": [...]}
        if isinstance(parsed, dict) and "cookies" in parsed:
            cookies = parsed["cookies"]
        elif isinstance(parsed, list):
            cookies = parsed
        else:
            return None, "file content must be a list or {cookies: [...]}"
    if not isinstance(cookies, list) or not cookies:
        return None, "no cookies to import"
    return cookies, ""


# CDP type coercion — required because CookieParam.to_json() iterates
# fields and calls .to_json() on each, which crashes for plain strings
# in enum-typed fields (sameSite) and ints where floats are expected.
def _coerce_same_site(v):
    from nodriver.cdp import network as cdp_network
    # JSON null (Cookie-Editor's "unspecified") is not the string "None": str(None) read as
    # SameSite=None, which Chrome silently refuses on a cookie that is not Secure.
    if v is None:
        return None
    canonical = {"strict": "Strict", "lax": "Lax", "none": "None",
                 "no_restriction": "None"}.get(str(v).strip().lower())
    if canonical is None:
        return None
    try:
        return cdp_network.CookieSameSite(canonical)
    except Exception:
        return None


def _cookie_target(c: dict, active_url: Optional[str]) -> Optional[dict]:
    """Where the cookie goes (url, domain, path), or None when a host-only one has nowhere."""
    kwargs: dict = {}
    if not bool(c.get("hostOnly", False)):
        for src, dst in (("domain", "domain"), ("path", "path"), ("url", "url")):
            if src in c and c[src] is not None:
                kwargs[dst] = str(c[src])
        return kwargs
    domain = c.get("domain")
    if c.get("url"):
        kwargs["url"] = str(c["url"])
    elif domain:
        # The cookie's own host. The scheme follows its Secure flag: an https URL made
        # Chrome store a non-secure cookie as Secure (and SameSite=None), so an http
        # site never got it back.
        host = str(domain).lstrip(".")
        scheme = "https" if bool(c.get("secure")) else "http"
        kwargs["url"] = f"{scheme}://{host}{c.get('path') or '/'}"
    elif active_url:
        kwargs["url"] = active_url
    else:
        return None
    if c.get("path"):
        # Without it Chrome derives the path from the URL: "/app" became "/".
        kwargs["path"] = str(c["path"])
    return kwargs


def _cookie_expiry(raw: Any) -> tuple[Optional[float], bool]:
    """(epoch seconds, or None for a session cookie; whether it could be read).

    Exports write seconds, milliseconds, microseconds, ISO 8601 and HTTP dates. Only seconds were read:
    a date became a session cookie, so a login imported "fine" was gone after the next close."""
    text = str(raw).strip() if raw is not None else ""
    if text.lower() in ("", "session", "none", "null"):
        return None, True
    try:
        value = float(text)
        if not math.isfinite(value):
            return None, False
        while value > 1e11:      # the year 5138 in seconds: these are ms or us
            value /= 1000
        return (value, True) if value > 0 else (None, True)
    except ValueError:
        pass
    for read in (datetime.fromisoformat, parsedate_to_datetime):
        with contextlib.suppress(TypeError, ValueError, IndexError):
            when = read(text)
            return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp(), True
    return None, False


def _cookie_attributes(c: dict) -> tuple[dict, bool]:
    """The flags, expiry, sameSite, partition and priority; True when a partition was lost."""
    from nodriver.cdp import network as cdp_network
    kwargs: dict = {}
    partition_lost = False
    for src, dst in (("secure", "secure"), ("httpOnly", "http_only"), ("http_only", "http_only")):
        if src in c and c[src] is not None:
            kwargs[dst] = bool(c[src])
    expires, _readable = _expiry_of(c)
    if expires is not None:
        kwargs["expires"] = cdp_network.TimeSinceEpoch(expires)
    if "sameSite" in c or "same_site" in c:
        ss = _coerce_same_site(c.get("sameSite", c.get("same_site")))
        if ss is not None:
            kwargs["same_site"] = ss
    partition = c.get("partitionKey", c.get("partition_key"))
    if partition:
        try:
            if isinstance(partition, dict):
                kwargs["partition_key"] = cdp_network.CookiePartitionKey(
                    top_level_site=str(partition.get("topLevelSite", partition.get("top_level_site", ""))),
                    has_cross_site_ancestor=bool(partition.get("hasCrossSiteAncestor", partition.get("has_cross_site_ancestor", False))),
                )
            else:
                kwargs["partition_key"] = partition
        except Exception:
            partition_lost = True
    for src, dst, enum_cls, mapping in (
        ("priority", "priority", cdp_network.CookiePriority, {"low": "Low", "medium": "Medium", "high": "High"}),
        ("sourceScheme", "source_scheme", cdp_network.CookieSourceScheme, {"unset": "Unset", "nonsecure": "NonSecure", "secure": "Secure"}),
    ):
        raw = c.get(src, c.get(dst))
        if raw:
            try:
                canonical = mapping.get(str(raw).strip().lower())
                if canonical:
                    kwargs[dst] = enum_cls(canonical)
            except Exception:
                pass
    return kwargs, partition_lost


def _expiry_of(c: dict) -> tuple[Optional[float], bool]:
    """_cookie_expiry of a cookie's own fields; one marked session has none."""
    return (None, True) if c.get("session") else _cookie_expiry(c.get("expirationDate", c.get("expires")))


def _split_expired(cookies: list) -> tuple[list, str]:
    """(the cookies still valid, a note naming the expired ones and those with an unreadable expiry).

    An expired cookie is not sent: Chrome answers one by deleting the live cookie of that name."""
    keep, expired, unread = [], [], []
    for c in cookies:
        expires, readable = _expiry_of(c) if isinstance(c, dict) else (None, True)
        if expires is not None and expires <= time.time():
            expired.append(str(c.get("name")))
            continue
        if not readable:
            unread.append(str(c.get("name")))
        keep.append(c)

    def named(names: list) -> str:
        return ", ".join(sorted(set(names))[:10])
    note = f"; {len(expired)} already expired, not imported ({named(expired)})" if expired else ""
    if unread:
        note += (f"; {len(unread)} with an expiry that could not be read, imported as session cookies that end "
                 f"with the browser ({named(unread)})")
    return keep, note


def _cookie_params(cookies: list) -> tuple[list, int, int]:
    """(CookieParam list, entries skipped as invalid, partitions that could not be restored)."""
    from nodriver.cdp import network as cdp_network
    params: list = []
    skipped = 0
    partition_skipped = 0
    active_url = _active_tab_url()
    for c in cookies:
        if not isinstance(c, dict) or "name" not in c or "value" not in c:
            skipped += 1
            continue
        kwargs: dict = {"name": str(c["name"]), "value": str(c["value"])}
        target = _cookie_target(c, active_url)
        if target is None:
            skipped += 1
            continue
        attributes, partition_lost = _cookie_attributes(c)
        partition_skipped += partition_lost
        try:
            params.append(cdp_network.CookieParam(**kwargs, **target, **attributes))
        except Exception:
            skipped += 1
    return params, skipped, partition_skipped


async def _cookie_import_report(tab: Any, params: list, *, clear_first: bool, skipped: int,
                                partition_skipped: int, note: str = "") -> str:
    from nodriver.cdp import storage as cdp_storage
    # Network.setCookies drops a cookie Chrome refuses (SameSite=None without Secure, a bad
    # domain) without an error, so count what the browser really holds afterwards.
    try:
        jar = await tab.send(cdp_storage.get_cookies())
    except Exception:
        jar = None
    if jar is None:
        msg = (f"imported {len(params)} cookies (clear_first={clear_first}); not verified: the"
               " browser's cookie jar could not be read back") + note
        if skipped:
            msg += f", skipped {skipped} invalid"
        return ok(msg)
    held = {(c.name, (c.domain or "").lstrip(".").lower(), c.path or "/") for c in jar}
    refused = []
    for p in params:
        host = (p.domain or "").lstrip(".").lower()
        if not host and p.url:
            from urllib.parse import urlparse
            host = (urlparse(p.url).hostname or "").lower()
        path = p.path or "/"
        if not any(n == p.name and h == host and (pa == path or not p.path) for n, h, pa in held):
            refused.append(p.name)
    stored = len(params) - len(refused)
    msg = f"imported {stored} of {len(params)} cookies (clear_first={clear_first})"
    if refused:
        names = ", ".join(sorted(set(refused))[:10])
        msg += (f"; Chrome refused {len(refused)} ({names}): check secure, sameSite (None needs"
                " secure) and domain")
    if skipped:
        msg += f", skipped {skipped} invalid"
    if partition_skipped:
        msg += f", {partition_skipped} partitions could not be restored"
    msg += note
    return err(msg) if not stored else ok(msg)


def _enum_value(value: Any) -> Any:
    return getattr(value, "value", value)


@mcp.tool()
async def cookie_export(filename: Optional[str] = None,
                         url: Optional[str | list[str]] = None,
                         reveal_values: bool = True,
                         scope: Optional[str] = None,
                         name: Optional[str] = None,
                         format: str = "cookie-editor", allow_on_masked_page: bool = False) -> str:
    """Export Cookie-Editor JSON by default, or Playwright JSON, Netscape, or a Cookie header.

    ``json`` aliases the legacy Playwright format. scope is page, site, host, or all; a URL
    makes site the default, otherwise page uses the active tab URL. Values remain in the file
    only when reveal_values=True; the response never includes values.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        if not BrowserState.browser:
            return err(BrowserState.not_running())
        fmt = {"json": "playwright", "extension": "cookie-editor"}.get(format.lower(), format.lower())
        if fmt not in {"cookie-editor", "playwright", "netscape", "header"}:
            return err("format must be cookie-editor, playwright, netscape, or header")
        urls = _urls_arg(url)
        active_url = _active_tab_url()
        selected_scope = scope or ("site" if urls else "page")
        if selected_scope not in {"site", "host", "page", "all"}:
            return err("scope must be site, host, page, or all")
        if fmt == "header" and len(urls) != 1:
            return err("format=header requires exactly one url")
        tab = None
        if selected_scope == "page" and active_url or fmt == "header":
            tab = BrowserState.active_tab()
        cookies = await BrowserState.browser.cookies.get_all()
        if selected_scope == "page" and active_url:
            cookies = await _cookies_for_page(tab, active_url)
        elif selected_scope == "page":
            selected_scope = "all"
        elif selected_scope in {"site", "host"}:
            targets = urls or ([active_url] if active_url else [])
            if not targets:
                return err(f"scope={selected_scope} needs url or an active tab")
            matched = []
            for target in targets:
                host, parent = _cookie_hosts(target)
                for c in cookies:
                    matches = (_cookie_domain_match(c.domain, host) if selected_scope == "host"
                               else _cookie_site_match(c.domain, host))
                    if matches and c not in matched:
                        matched.append(c)
            cookies = matched
        if name:
            needle = name.lower()
            cookies = [c for c in cookies if needle in (c.name or "").lower()]
        if fmt == "header":
            cookies = await _cookies_for_page(tab, urls[0])
            if name:
                cookies = [c for c in cookies if needle in (c.name or "").lower()]
            data = ";".join(f"{c.name}={c.value if reveal_values else '***'}" for c in cookies)
        elif fmt == "netscape":
            lines = ["# Netscape HTTP Cookie File", "# http://curl.haxx.se/rfc/cookie_spec.html", "# This file was generated by mcp-stealth-chrome"]
            for c in cookies:
                exp = int(c.expires or 0) if not c.session else int(time.time()) + 86400
                prefix = "#HttpOnly_" if c.http_only else ""
                value = c.value if reveal_values else "***"
                lines.append(f"{prefix}{c.domain}\t{'FALSE' if not c.domain.startswith('.') else 'TRUE'}\t{c.path}\t{'TRUE' if c.secure else 'FALSE'}\t{exp}\t{c.name}\t{value}")
            data = "\n".join(lines) + "\n"
        else:
            rows = []
            for c in cookies:
                partition = getattr(c, "partition_key", None)
                part = ({"topLevelSite": partition.top_level_site, "hasCrossSiteAncestor": partition.has_cross_site_ancestor} if partition else None)
                session = bool(getattr(c, "session", not bool(getattr(c, "expires", 0))))
                value = c.value if reveal_values else "***"
                if fmt == "playwright":
                    row = {"name": c.name, "value": value, "domain": c.domain, "path": c.path,
                           "expires": c.expires, "httpOnly": c.http_only, "secure": c.secure,
                           "sameSite": _enum_value(getattr(c, "same_site", None))}
                    if not reveal_values:
                        row["value_masked"] = True
                        row["value_length"] = len(str(c.value or ""))
                else:
                    ss = _enum_value(getattr(c, "same_site", None))
                    row = {"domain": c.domain}
                    if not session:
                        row["expirationDate"] = c.expires
                    row.update({"hostOnly": not c.domain.startswith("."), "httpOnly": c.http_only,
                                "name": c.name})
                    if part is not None:
                        row["partitionKey"] = part
                    row.update({"path": c.path, "sameSite": {"None": "no_restriction", "Lax": "lax", "Strict": "strict"}.get(ss),
                                "secure": c.secure, "session": session, "storeId": None, "value": value})
                    if not reveal_values:
                        row["value_masked"] = True
                        row["value_length"] = len(str(c.value or ""))
                rows.append(row)
            data = json.dumps(rows, indent=4, default=str)
        ensure_dirs()
        fname = filename or ts_filename("cookies", "txt" if fmt in {"netscape", "header"} else "json")
        path = confined_output_path(STORAGE_STATE_DIR, fname, make_parents=True)
        _srv._write_private(path, data)
        note = "" if reveal_values else " with values masked; this file cannot be imported"
        if fmt == "netscape":
            note += "; session cookies use now+86400 seconds"
        return ok(f"{path}\nexported {len(cookies)} cookies, scope={selected_scope}{note}")
    except Exception as e:
        return err(str(e))


# ══════════════════════════════════════════════════════════════════════════
# 9. STORAGE (local + session)
# ══════════════════════════════════════════════════════════════════════════


@mcp.tool()
async def localstorage_get(key: Optional[str] = None, allow_on_masked_page: bool = False) -> str:
    """Get localStorage — all keys or one specific key.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        tab = BrowserState.active_tab()
        if key:
            result = await _srv._eval_checked(tab, f"localStorage.getItem({json.dumps(key)})")
            return ok(str(result) if result is not None else "null")
        all_ls = await tab.get_local_storage()
        return ok(json.dumps(all_ls, indent=2))
    except Exception as e:
        return err(str(e))


_STORES = {"local": "localStorage", "session": "sessionStorage"}


@mcp.tool()
async def localstorage_set(key: Optional[str] = None, value: Optional[str] = None,
                           area: str = "local", clear: bool = False, allow_on_masked_page: bool = False) -> str:
    """Set or clear entries in localStorage, or sessionStorage with area="session", for the
    current origin.

    key and value set one entry. clear=True removes every entry of that store first; alone it
    only clears. The store is read back, so the result says what it holds now.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    store = _STORES.get(area)
    if store is None:
        return err(f"area must be \"local\" or \"session\", not {area!r}; nothing was changed")
    if key is None and not clear:
        return err("pass key and value, clear=True, or both; nothing was changed")
    if key is not None and value is None:
        return err(f"key {key!r} needs a value; nothing was changed")
    try:
        tab = BrowserState.active_tab()
        script = (("%s.clear();" % store) if clear else "") + (
            "%s.setItem(%s, %s);" % (store, json.dumps(key), json.dumps(value)) if key is not None else "")
        await _srv._eval_checked(tab, "(() => {%s return %s.length; })()" % (script, store))
        left = await _srv._eval_checked(tab, f"{store}.length")
        done = []
        if clear:
            done.append("cleared")
        if key is not None:
            done.append(f"set {key!r}")
        return ok(f"{store}: {' and '.join(done)}; it now holds {left} entr{'y' if left == 1 else 'ies'}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def sessionstorage_get(key: Optional[str] = None, allow_on_masked_page: bool = False) -> str:
    """Get sessionStorage — all keys or one.

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        tab = BrowserState.active_tab()
        if key:
            result = await _srv._eval_checked(tab, f"sessionStorage.getItem({json.dumps(key)})")
            return ok(str(result) if result is not None else "null")
        # Enumerate all keys
        result = await _srv._eval_checked(
            tab,
            "(() => {var o={}; for(var i=0;i<sessionStorage.length;i++){var k=sessionStorage.key(i); o[k]=sessionStorage.getItem(k);} return JSON.stringify(o);})()",
        )
        return ok(str(result or "{}"))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def cache_clear() -> str:
    """Clear the browser HTTP cache (CDP Network.clearBrowserCache).

    Mirrors DevTools → Application → Clear storage → Clear site data (cache).
    Does NOT touch cookies, localStorage, or IndexedDB — use dedicated tools
    or browser_launch(persistent=False) for a full wipe.
    """
    try:
        tab = BrowserState.active_tab()
        from nodriver.cdp import network as cdp_network
        await tab.send(cdp_network.clear_browser_cache())
        return ok("browser HTTP cache cleared")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def indexeddb_list(allow_on_masked_page: bool = False) -> str:
    """List IndexedDB databases for the current origin.

    Reads via CDP IndexedDB.requestDatabaseNames. Use indexeddb_delete(name)
    to drop one. Useful for clearing SPA state (many PWAs store auth / drafts
    in IndexedDB rather than localStorage).

    allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
        tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
        runs it anyway, and the answer may hold masked content.
    """
    try:
        tab = BrowserState.active_tab()
        url = await get_url(tab, strict=True)
        from urllib.parse import urlparse
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else None
        if not origin:
            return err(f"cannot derive origin from URL: {url}")
        from nodriver.cdp import indexed_db as cdp_idb
        await tab.send(cdp_idb.enable())
        names = await tab.send(cdp_idb.request_database_names(security_origin=origin))
        if not names:
            return ok(f"no IndexedDB databases for {origin}")
        lines = [f"IndexedDB databases for {origin}:"]
        for n in names:
            lines.append(f"  {n}")
        return ok("\n".join(lines))
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def indexeddb_delete(database_name: str) -> str:
    """Delete an IndexedDB database by name (scoped to current origin)."""
    try:
        tab = BrowserState.active_tab()
        url = await get_url(tab, strict=True)
        from urllib.parse import urlparse
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}" if p.scheme and p.netloc else None
        if not origin:
            return err(f"cannot derive origin from URL: {url}")
        from nodriver.cdp import indexed_db as cdp_idb
        await tab.send(cdp_idb.enable())
        names = await tab.send(cdp_idb.request_database_names(security_origin=origin))
        if database_name not in (names or []):
            return err(f"no IndexedDB database {database_name!r} for {origin}; nothing was deleted")
        await tab.send(cdp_idb.delete_database(
            database_name=database_name, security_origin=origin,
        ))
        return ok(f"deleted IndexedDB '{database_name}' for {origin}")
    except Exception as e:
        return err(str(e))
