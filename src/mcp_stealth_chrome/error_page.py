"""Chrome's own error page (chrome-error://): which address it stands for, and why, in words a caller can act on.

Chrome 159 does not open an unencrypted http:// site at once: it shows its "connection is not secure" warning, which CDP
reports as net::ERR_BLOCKED_BY_CLIENT, or as nothing at all when the site moved there from https by itself. The first
reads like an ad blocker, and the second was reported as a page that loaded. localhost and 127.0.0.1 are not affected.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from nodriver import cdp

SCHEME = "chrome-error:"
HTTP_SWITCH = "--disable-features=HttpsFirstBalancedModeAutoEnable"
HTTP_WARNING = (
    "Chrome does not open this unencrypted http:// site at once and shows its own warning instead (HTTPS-First; not an "
    "ad blocker). Try the https:// address, or read it without the browser with http_request. To open it in the browser, "
    f"close it and launch with extra_args=[\"{HTTP_SWITCH}\"]: that lifts the warning for every site until that browser "
    "closes, so type no password on an http:// page")


# [net error page, its code, the kind of warning]. The http warning is an empty document headless; its kind is
# HTTPS_ONLY where Chrome draws it. The page of a dead address and of a bad certificate have a code.
_LOOK_JS = """(() => { const d = typeof loadTimeDataRaw === 'undefined' ? {} : loadTimeDataRaw;
return JSON.stringify([!!document.getElementById('main-frame-error'), d.errorCode || '', d.type || '']); })()"""


def is_error_page(url: Any) -> bool:
    return str(url or "").startswith(SCHEME)


async def look(tab: Any) -> dict:
    """{"url": the address that did not open, "why": words} for a tab that shows the error page; {} when unreadable."""
    try:
        index, entries = await asyncio.wait_for(tab.send(cdp.page.get_navigation_history()), 3)
        url = str(entries[index].url or "")
        seen, _exc = await asyncio.wait_for(tab.send(cdp.runtime.evaluate(_LOOK_JS, return_by_value=True)), 3)
        dead, code, kind = json.loads(seen.value)
    except Exception:
        return {}
    if url.startswith("http://") and not dead and not code and kind in ("", "HTTPS_ONLY"):
        return {"url": url, "why": HTTP_WARNING}
    return {"url": url, "why": "Chrome shows its error page" + (f" ({code.removeprefix('net::')})" if code else "")}


def arrived(sig: dict) -> str:
    """Where a click or a key led, for the outcome line: the address, or that its page did not open."""
    seen = sig.get("error_page")
    if not is_error_page(sig.get("url")):
        return str(sig.get("url"))
    if not seen:
        return f"{sig.get('url')}, Chrome's error page: the page did not open"
    return f"{seen['url']}, which did NOT open: {seen['why']}"
